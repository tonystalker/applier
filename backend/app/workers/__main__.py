"""Worker entrypoint (`python -m app.workers`) running debounce or weekly link recrawl."""

from __future__ import annotations

import argparse
import asyncio
import signal
from contextlib import suppress

import httpx
from langchain_openai import OpenAIEmbeddings
from langgraph.store.postgres.base import PostgresIndexConfig
from redis.asyncio import Redis

from app.adapters.rcs import SimplyRCSAdapter
from app.adapters.registry import AdapterRegistry
from app.adapters.sendblue import SendblueAdapter
from app.adapters.slack import SlackAdapter
from app.adapters.telegram import TelegramAdapter
from app.adapters.whatsapp import WhatsAppAdapter
from app.agents.conversational import ConversationalMemoryAgent
from app.agents.outreach_hitl import OutreachHITLService
from app.agents.profile_manager import AsyncSessionProvider
from app.core.config import Settings, get_settings
from app.core.crypto import TokenCipher
from app.core.logging import configure_logging, get_logger
from app.db.repositories import WorkspaceRepository
from app.db.session import DatabaseManager
from app.memory.pipeline import LinkIngestionPipeline
from app.memory.store import LangGraphPersistenceManager, TenantMemoryStore
from app.services.calendar_service import GoogleCalendarService
from app.services.channel_identity import RedisChannelIdentityStore
from app.services.debouncer import RedisDebounceBuffer, TurnHandler
from app.services.discovery_connectors import SharedDiscoveryService
from app.services.followup_engine import FollowUpApprovalHandler, FollowUpEngineService
from app.services.gmail_sender import GmailAPIClient
from app.services.hitl_router import OutreachHITLChannelBridge, RedisHITLSessionRegistry
from app.services.inbox_watcher import GmailInboxWatcherService
from app.services.matching import StartupMatchingService
from app.services.reply_prep import ReplyBriefActionHandler, ReplyPrepService
from app.services.send_queue import JitteredSendQueueService
from app.workers.debounce_worker import DebounceWorker
from app.workers.followup_worker import FollowUpWorker
from app.workers.inbox_watcher_worker import InboxWatcherWorker
from app.workers.morning_drop_worker import MorningDropWorker
from app.workers.recrawl_worker import WeeklyRecrawlWorker
from app.workers.send_queue_worker import SendQueueWorker

logger = get_logger(__name__)


def _install_signal_handlers(stop_event: asyncio.Event) -> None:
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with suppress(NotImplementedError):
            # Windows ProactorEventLoop does not support add_signal_handler.
            loop.add_signal_handler(sig, stop_event.set)


def _build_adapter_registry(settings: Settings, http_client: httpx.AsyncClient) -> AdapterRegistry:
    """Register Slack, Telegram, Sendblue, WhatsApp, and SimplyRCS adapters for workers."""
    adapters = AdapterRegistry()
    adapters.register(SlackAdapter.from_settings(settings, http_client=http_client))
    adapters.register(TelegramAdapter.from_settings(settings, http_client=http_client))
    adapters.register(SendblueAdapter.from_settings(settings, http_client=http_client))
    adapters.register(WhatsAppAdapter.from_settings(settings, http_client=http_client))
    adapters.register(SimplyRCSAdapter.from_settings(settings, http_client=http_client))
    return adapters


def _build_proof_index_config(
    settings: Settings,
    *,
    http_client: httpx.AsyncClient,
) -> PostgresIndexConfig | None:
    if not (settings.openai_api_key and settings.openai_api_key.get_secret_value().strip()):
        return None
    dims = 3072 if "large" in settings.embedding_model.lower() else 1536
    embed = OpenAIEmbeddings(
        model=settings.embedding_model,
        openai_api_key=settings.openai_api_key,
        openai_api_base=settings.openai_base_url,
        http_async_client=http_client,
    )
    return PostgresIndexConfig(
        dims=dims,
        embed=embed,
        fields=["headline", "concrete_details", "tags"],
        distance_type="cosine",
    )


async def _run_debounce_worker() -> None:
    settings = get_settings()
    configure_logging(log_level=settings.log_level, json_logs=settings.use_json_logs)

    redis_client = Redis.from_url(
        settings.redis_url,
        encoding="utf-8",
        decode_responses=True,
    )
    http_client = httpx.AsyncClient(timeout=30.0)
    cipher = TokenCipher.from_settings(settings)
    identity_store = RedisChannelIdentityStore(redis_client, cipher)

    adapters = _build_adapter_registry(settings, http_client)

    debouncer = RedisDebounceBuffer(
        redis_client,
        window_seconds=settings.debounce_window_seconds,
    )

    db: DatabaseManager | None = None
    persistence: LangGraphPersistenceManager | None = None
    turn_handler: TurnHandler | None = None

    has_openai_key = bool(
        settings.openai_api_key and settings.openai_api_key.get_secret_value().strip()
    )
    if has_openai_key:
        db = DatabaseManager.from_settings(settings)
        persistence = LangGraphPersistenceManager.from_settings(
            settings,
            index_config=_build_proof_index_config(settings, http_client=http_client),
        )
        await persistence.open(setup_tables=True)
        if persistence.store is None or persistence.checkpointer is None:
            raise RuntimeError("LangGraph Postgres persistence failed to initialize.")
        memory_store = TenantMemoryStore(persistence.store)
        pipeline = LinkIngestionPipeline.from_settings(
            settings,
            memory_store=memory_store,
            http_client=http_client,
        )
        session_provider = AsyncSessionProvider(session_factory=db.session_factory)
        gmail_client = GmailAPIClient.from_settings(
            settings,
            session_provider=session_provider,
            http_client=http_client,
        )
        send_queue = JitteredSendQueueService.from_settings(
            settings,
            session_provider=session_provider,
            redis_client=redis_client,
            memory_store=memory_store,
            gmail_client=gmail_client,
            http_client=http_client,
        )
        reply_brief_handler = ReplyBriefActionHandler(
            gmail_client=gmail_client,
            memory_store=memory_store,
            session_provider=session_provider,
            redis_client=redis_client,
        )
        followup_engine = FollowUpEngineService.from_settings(
            settings,
            session_provider=session_provider,
            memory_store=memory_store,
            send_queue=send_queue,
            redis_client=redis_client,
            adapters=adapters,
            identity_store=identity_store,
            http_client=http_client,
        )
        followup_handler = FollowUpApprovalHandler(
            followup_engine=followup_engine,
            send_queue=send_queue,
            session_provider=session_provider,
            redis_client=redis_client,
            step_1_days=settings.followup_step_1_days,
            step_2_days=settings.followup_step_2_days,
            step_3_days=settings.followup_step_3_days,
        )
        agent = ConversationalMemoryAgent.from_settings(
            settings,
            raw_store=persistence.store,
            session_provider=session_provider,
            checkpointer=persistence.checkpointer,
            link_pipeline=pipeline,
            http_client=http_client,
        )
        hitl_service = OutreachHITLService.from_settings(
            settings,
            raw_store=persistence.store,
            session_provider=session_provider,
            checkpointer=persistence.checkpointer,
            send_dispatcher=send_queue.enqueue_from_hitl,
            http_client=http_client,
        )
        bridge = OutreachHITLChannelBridge(
            hitl_service=hitl_service,
            session_registry=RedisHITLSessionRegistry(redis_client),
            session_provider=session_provider,
            adapters=adapters,
            identity_store=identity_store,
            conversational_agent=agent,
            followup_handler=followup_handler,
            reply_brief_handler=reply_brief_handler,
        )
        turn_handler = bridge.handle_turn
    else:
        logger.warning(
            "debounce_worker_using_default_handler",
            reason="OPENAI_API_KEY is not configured",
        )

    worker = DebounceWorker(
        debouncer=debouncer,
        adapters=adapters,
        turn_handler=turn_handler,
        identity_store=identity_store,
    )

    stop_event = asyncio.Event()
    _install_signal_handlers(stop_event)

    try:
        await worker.run_forever(stop_event)
    finally:
        await http_client.aclose()
        await redis_client.aclose()
        if persistence is not None:
            await persistence.close()
        if db is not None:
            await db.dispose()


async def _run_recrawl_worker() -> None:
    settings = get_settings()
    configure_logging(log_level=settings.log_level, json_logs=settings.use_json_logs)

    db = DatabaseManager.from_settings(settings)
    redis_client = Redis.from_url(
        settings.redis_url,
        encoding="utf-8",
        decode_responses=True,
    )
    http_client = httpx.AsyncClient(timeout=30.0)
    persistence = LangGraphPersistenceManager.from_settings(
        settings,
        index_config=_build_proof_index_config(settings, http_client=http_client),
    )

    try:
        await persistence.open(setup_tables=True)
        if persistence.store is None:
            raise RuntimeError("LangGraph AsyncPostgresStore failed to initialize.")

        memory_store = TenantMemoryStore(persistence.store)
        pipeline = LinkIngestionPipeline.from_settings(
            settings,
            memory_store=memory_store,
            http_client=http_client,
        )

        async def _list_workspaces() -> list[tuple[str, str]]:
            page_size = 500
            offset = 0
            all_pairs: list[tuple[str, str]] = []
            async with db.session() as session:
                repo = WorkspaceRepository(session)
                while True:
                    batch = await repo.list_active_workspaces(limit=page_size, offset=offset)
                    all_pairs.extend((str(user_id), str(ws_id)) for user_id, ws_id in batch)
                    if len(batch) < page_size:
                        break
                    offset += len(batch)
            return all_pairs

        worker = WeeklyRecrawlWorker(
            workspace_lister=_list_workspaces,
            memory_store=memory_store,
            pipeline=pipeline,
            redis_client=redis_client,
            recrawl_interval_days=settings.recrawl_interval_days,
            poll_interval_seconds=settings.recrawl_poll_interval_seconds,
        )

        stop_event = asyncio.Event()
        _install_signal_handlers(stop_event)
        await worker.run_forever(stop_event)
    finally:
        await http_client.aclose()
        await redis_client.aclose()
        await persistence.close()
        await db.dispose()


async def _run_morning_drop_worker() -> None:
    settings = get_settings()
    configure_logging(log_level=settings.log_level, json_logs=settings.use_json_logs)

    db = DatabaseManager.from_settings(settings)
    redis_client = Redis.from_url(
        settings.redis_url,
        encoding="utf-8",
        decode_responses=True,
    )
    http_client = httpx.AsyncClient(timeout=30.0)
    persistence = LangGraphPersistenceManager.from_settings(
        settings,
        index_config=_build_proof_index_config(settings, http_client=http_client),
    )

    try:
        await persistence.open(setup_tables=True)
        if persistence.store is None or persistence.checkpointer is None:
            raise RuntimeError("LangGraph Postgres persistence failed to initialize.")

        cipher = TokenCipher.from_settings(settings)
        identity_store = RedisChannelIdentityStore(redis_client, cipher)
        adapters = _build_adapter_registry(settings, http_client)

        session_provider = AsyncSessionProvider(session_factory=db.session_factory)
        memory_store = TenantMemoryStore(persistence.store)
        send_queue = JitteredSendQueueService.from_settings(
            settings,
            session_provider=session_provider,
            redis_client=redis_client,
            memory_store=memory_store,
            http_client=http_client,
        )
        hitl_service = OutreachHITLService.from_settings(
            settings,
            raw_store=persistence.store,
            session_provider=session_provider,
            checkpointer=persistence.checkpointer,
            send_dispatcher=send_queue.enqueue_from_hitl,
            http_client=http_client,
        )
        bridge = OutreachHITLChannelBridge(
            hitl_service=hitl_service,
            session_registry=RedisHITLSessionRegistry(redis_client),
            session_provider=session_provider,
            adapters=adapters,
            identity_store=identity_store,
        )
        discovery_service = SharedDiscoveryService.from_settings(
            settings,
            session_provider=session_provider,
            http_client=http_client,
        )
        matching_service = StartupMatchingService.from_settings(
            settings,
            session_provider=session_provider,
            memory_store=memory_store,
            discovery_service=discovery_service,
            http_client=http_client,
        )
        worker = MorningDropWorker(
            session_provider=session_provider,
            matching_service=matching_service,
            discovery_service=discovery_service,
            redis_client=redis_client,
            draft_presenter=bridge,
            identity_store=identity_store,
            drop_hour_local=settings.morning_drop_hour_local,
            drop_window_minutes=settings.morning_drop_window_minutes,
            poll_interval_seconds=settings.morning_drop_poll_interval_seconds,
        )

        stop_event = asyncio.Event()
        _install_signal_handlers(stop_event)
        await worker.run_forever(stop_event)
    finally:
        await http_client.aclose()
        await redis_client.aclose()
        await persistence.close()
        await db.dispose()


async def _run_send_queue_worker() -> None:
    settings = get_settings()
    configure_logging(log_level=settings.log_level, json_logs=settings.use_json_logs)

    db = DatabaseManager.from_settings(settings)
    redis_client = Redis.from_url(
        settings.redis_url,
        encoding="utf-8",
        decode_responses=True,
    )
    http_client = httpx.AsyncClient(timeout=30.0)
    persistence = LangGraphPersistenceManager.from_settings(
        settings,
        index_config=_build_proof_index_config(settings, http_client=http_client),
    )

    try:
        await persistence.open(setup_tables=True)
        if persistence.store is None:
            raise RuntimeError("LangGraph AsyncPostgresStore failed to initialize.")

        session_provider = AsyncSessionProvider(session_factory=db.session_factory)
        memory_store = TenantMemoryStore(persistence.store)
        send_queue = JitteredSendQueueService.from_settings(
            settings,
            session_provider=session_provider,
            redis_client=redis_client,
            memory_store=memory_store,
            http_client=http_client,
        )
        worker = SendQueueWorker(
            send_queue=send_queue,
            poll_interval_seconds=settings.send_queue_poll_interval_seconds,
        )
        stop_event = asyncio.Event()
        _install_signal_handlers(stop_event)
        await worker.run_forever(stop_event)
    finally:
        await http_client.aclose()
        await redis_client.aclose()
        await persistence.close()
        await db.dispose()


async def _run_followup_worker() -> None:
    settings = get_settings()
    configure_logging(log_level=settings.log_level, json_logs=settings.use_json_logs)

    db = DatabaseManager.from_settings(settings)
    redis_client = Redis.from_url(
        settings.redis_url,
        encoding="utf-8",
        decode_responses=True,
    )
    http_client = httpx.AsyncClient(timeout=30.0)
    cipher = TokenCipher.from_settings(settings)
    identity_store = RedisChannelIdentityStore(redis_client, cipher)
    adapters = _build_adapter_registry(settings, http_client)
    persistence = LangGraphPersistenceManager.from_settings(
        settings,
        index_config=_build_proof_index_config(settings, http_client=http_client),
    )

    try:
        await persistence.open(setup_tables=True)
        if persistence.store is None:
            raise RuntimeError("LangGraph AsyncPostgresStore failed to initialize.")

        session_provider = AsyncSessionProvider(session_factory=db.session_factory)
        memory_store = TenantMemoryStore(persistence.store)
        send_queue = JitteredSendQueueService.from_settings(
            settings,
            session_provider=session_provider,
            redis_client=redis_client,
            memory_store=memory_store,
            http_client=http_client,
        )
        followup_engine = FollowUpEngineService.from_settings(
            settings,
            session_provider=session_provider,
            memory_store=memory_store,
            send_queue=send_queue,
            redis_client=redis_client,
            adapters=adapters,
            identity_store=identity_store,
            http_client=http_client,
        )
        worker = FollowUpWorker(
            followup_engine=followup_engine,
            poll_interval_seconds=settings.followup_poll_interval_seconds,
        )
        stop_event = asyncio.Event()
        _install_signal_handlers(stop_event)
        await worker.run_forever(stop_event)
    finally:
        await http_client.aclose()
        await redis_client.aclose()
        await persistence.close()
        await db.dispose()


async def _run_inbox_watcher_worker() -> None:
    settings = get_settings()
    configure_logging(log_level=settings.log_level, json_logs=settings.use_json_logs)

    db = DatabaseManager.from_settings(settings)
    redis_client = Redis.from_url(
        settings.redis_url,
        encoding="utf-8",
        decode_responses=True,
    )
    http_client = httpx.AsyncClient(timeout=30.0)
    cipher = TokenCipher.from_settings(settings)
    identity_store = RedisChannelIdentityStore(redis_client, cipher)
    adapters = _build_adapter_registry(settings, http_client)
    persistence = LangGraphPersistenceManager.from_settings(
        settings,
        index_config=_build_proof_index_config(settings, http_client=http_client),
    )

    try:
        await persistence.open(setup_tables=True)
        if persistence.store is None or persistence.checkpointer is None:
            raise RuntimeError("LangGraph Postgres persistence failed to initialize.")

        session_provider = AsyncSessionProvider(session_factory=db.session_factory)
        memory_store = TenantMemoryStore(persistence.store)
        gmail_client = GmailAPIClient.from_settings(
            settings,
            session_provider=session_provider,
            http_client=http_client,
        )
        send_queue = JitteredSendQueueService.from_settings(
            settings,
            session_provider=session_provider,
            redis_client=redis_client,
            memory_store=memory_store,
            gmail_client=gmail_client,
            http_client=http_client,
        )
        calendar_service = GoogleCalendarService.from_settings(
            settings,
            session_provider=session_provider,
            http_client=http_client,
        )
        reply_prep = ReplyPrepService.from_settings(
            settings,
            calendar_service=calendar_service,
            http_client=http_client,
        )
        reply_brief_handler = ReplyBriefActionHandler(
            gmail_client=gmail_client,
            memory_store=memory_store,
            session_provider=session_provider,
            redis_client=redis_client,
        )
        hitl_service = OutreachHITLService.from_settings(
            settings,
            raw_store=persistence.store,
            session_provider=session_provider,
            checkpointer=persistence.checkpointer,
            send_dispatcher=send_queue.enqueue_from_hitl,
            http_client=http_client,
        )
        bridge = OutreachHITLChannelBridge(
            hitl_service=hitl_service,
            session_registry=RedisHITLSessionRegistry(redis_client),
            session_provider=session_provider,
            adapters=adapters,
            identity_store=identity_store,
            reply_brief_handler=reply_brief_handler,
        )
        watcher = GmailInboxWatcherService.from_settings(
            settings,
            session_provider=session_provider,
            memory_store=memory_store,
            gmail_client=gmail_client,
            send_queue=send_queue,
            reply_prep=reply_prep,
            redis_client=redis_client,
            adapters=adapters,
            identity_store=identity_store,
            reply_brief_handler=reply_brief_handler,
            draft_presenter=bridge,
            http_client=http_client,
        )
        worker = InboxWatcherWorker(
            watcher=watcher,
            poll_interval_seconds=settings.inbox_watcher_poll_interval_seconds,
        )
        stop_event = asyncio.Event()
        _install_signal_handlers(stop_event)
        await worker.run_forever(stop_event)
    finally:
        await http_client.aclose()
        await redis_client.aclose()
        await persistence.close()
        await db.dispose()


def main() -> None:
    """CLI entrypoint for `python -m app.workers`."""
    parser = argparse.ArgumentParser(description="Outreach Agent background worker runner")
    parser.add_argument(
        "--mode",
        choices=(
            "debounce",
            "recrawl",
            "morning-drop",
            "send-queue",
            "followup",
            "inbox-watcher",
        ),
        default="debounce",
        help="Worker loop to execute (default: debounce)",
    )
    args = parser.parse_args()
    if args.mode == "recrawl":
        asyncio.run(_run_recrawl_worker())
    elif args.mode == "morning-drop":
        asyncio.run(_run_morning_drop_worker())
    elif args.mode == "send-queue":
        asyncio.run(_run_send_queue_worker())
    elif args.mode == "followup":
        asyncio.run(_run_followup_worker())
    elif args.mode == "inbox-watcher":
        asyncio.run(_run_inbox_watcher_worker())
    else:
        asyncio.run(_run_debounce_worker())


if __name__ == "__main__":
    main()
