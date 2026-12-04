"""FastAPI application entrypoint, lifespan resource management, and request middleware."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from langchain_openai import OpenAIEmbeddings
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.store.base import BaseStore
from langgraph.store.postgres.base import PostgresIndexConfig
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.adapters.rcs import SimplyRCSAdapter
from app.adapters.registry import AdapterRegistry
from app.adapters.sendblue import SendblueAdapter
from app.adapters.slack import SlackAdapter
from app.adapters.telegram import TelegramAdapter
from app.adapters.whatsapp import WhatsAppAdapter
from app.agents.outreach_hitl import OutreachHITLService
from app.agents.profile_manager import AsyncSessionProvider
from app.api import (
    admin_router,
    auth_router,
    dashboard_router,
    google_oauth_router,
    growth_router,
)
from app.api.health import ReadinessProbes
from app.api.health import router as health_router
from app.api.webhooks import webhooks_router
from app.core.config import Settings, get_settings
from app.core.crypto import TokenCipher
from app.core.hardening import (
    FixedWindowRateLimiter,
    apply_security_headers,
    check_webhook_content_length,
    resolve_client_identifier,
    resolve_rate_limit_bucket,
)
from app.core.logging import (
    bind_request_context,
    clear_request_context,
    configure_logging,
    get_logger,
)
from app.db.repositories import WorkspaceRepository
from app.domain.discovery import infer_candidate_experience_from_text
from app.domain.enums import ProductLine
from app.memory.pipeline import LinkIngestionPipeline
from app.memory.store import LangGraphPersistenceManager, TenantMemoryStore
from app.services.admin_auth import AdminAuthService
from app.services.admin_billing import AdminBillingService
from app.services.billing import BillingService, SqlRedisBillingStore
from app.services.calendar_service import GoogleCalendarService
from app.services.channel_identity import RedisChannelIdentityStore
from app.services.contact_waterfall import ContactWaterfallService
from app.services.debouncer import ActionHandler, MessageIntakeService, RedisDebounceBuffer
from app.services.discovery_connectors import SharedDiscoveryService
from app.services.followup_engine import FollowUpApprovalHandler, FollowUpEngineService
from app.services.gmail_oauth import GoogleOAuthService, RedisGoogleOAuthStateStore
from app.services.gmail_sender import GmailAPIClient
from app.services.growth import GrowthService
from app.services.hitl_router import OutreachHITLChannelBridge, RedisHITLSessionRegistry
from app.services.inbox_watcher import GmailInboxWatcherService
from app.services.pdf_parser import PDFExtractionError, PDFParserService
from app.services.reply_prep import ReplyBriefActionHandler, ReplyPrepService
from app.services.resume_tailor import TailoredResumeService
from app.services.send_queue import JitteredSendQueueService
from app.services.stt import GroqWhisperSTTService
from app.services.web_auth import (
    WebAuthError,
    WebSessionService,
    extract_bearer_or_cookie_token,
    is_impersonation_mutation_blocked,
)

logger = get_logger(__name__)


def _build_default_probes(
    engine: AsyncEngine,
    redis_client: Redis,
    timeout_seconds: float,
) -> ReadinessProbes:
    """Create default async PostgreSQL and Redis probes from managed clients."""

    async def probe_postgres() -> None:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

    async def probe_redis() -> None:
        pong = await redis_client.ping()
        if not pong:
            raise RuntimeError("Redis PING returned falsy response")

    return ReadinessProbes(
        postgres=probe_postgres,
        redis=probe_redis,
        timeout_seconds=timeout_seconds,
    )


def wire_messaging_services(
    app: FastAPI,
    *,
    redis_client: Redis,
    settings: Settings,
    http_client: httpx.AsyncClient | None = None,
    action_handler: ActionHandler | None = None,
) -> None:
    """Attach Part 3 messaging adapters, identity store, and 4s debouncer to app.state."""
    if getattr(app.state, "adapter_registry", None) is None:
        registry = AdapterRegistry()
        registry.register(SlackAdapter.from_settings(settings, http_client=http_client))
        registry.register(TelegramAdapter.from_settings(settings, http_client=http_client))
        registry.register(SendblueAdapter.from_settings(settings, http_client=http_client))
        registry.register(WhatsAppAdapter.from_settings(settings, http_client=http_client))
        registry.register(SimplyRCSAdapter.from_settings(settings, http_client=http_client))
        app.state.adapter_registry = registry

    if getattr(app.state, "identity_store", None) is None:
        cipher = TokenCipher.from_settings(settings)
        app.state.identity_store = RedisChannelIdentityStore(
            redis_client,
            cipher,
            key_prefix=settings.redis_key_prefix,
        )

    if getattr(app.state, "debounce_buffer", None) is None:
        app.state.debounce_buffer = RedisDebounceBuffer(
            redis_client,
            window_seconds=settings.debounce_window_seconds,
            due_zset_key=settings.debounce_due_zset_key,
            key_prefix=settings.redis_key_prefix,
        )

    if getattr(app.state, "intake_service", None) is None:
        app.state.intake_service = MessageIntakeService(
            debouncer=app.state.debounce_buffer,
            adapters=app.state.adapter_registry,
            stt_service=GroqWhisperSTTService.from_settings(settings, http_client=http_client),
            pdf_parser=PDFParserService(),
            identity_store=app.state.identity_store,
            action_handler=action_handler,
        )


def wire_discovery_services(
    app: FastAPI,
    *,
    db_engine: AsyncEngine,
    settings: Settings,
    http_client: httpx.AsyncClient | None = None,
) -> None:
    """Attach Part 6 SharedDiscoveryService to app.state for Exa Monitor webhooks."""
    if getattr(app.state, "discovery_service", None) is None:
        session_factory = async_sessionmaker(
            db_engine,
            class_=AsyncSession,
            expire_on_commit=False,
        )
        app.state.discovery_service = SharedDiscoveryService.from_settings(
            settings,
            session_provider=AsyncSessionProvider(session_factory=session_factory),
            http_client=http_client,
        )


def wire_gmail_oauth_services(
    app: FastAPI,
    *,
    db_engine: AsyncEngine,
    redis_client: Redis,
    settings: Settings,
    http_client: httpx.AsyncClient | None = None,
) -> None:
    """Attach Part 8 Google OAuth2, TokenCipher, and AsyncSessionProvider to app.state."""
    if getattr(app.state, "session_provider", None) is None:
        session_factory = async_sessionmaker(
            db_engine,
            class_=AsyncSession,
            expire_on_commit=False,
        )
        app.state.session_provider = AsyncSessionProvider(session_factory=session_factory)
    if getattr(app.state, "token_cipher", None) is None:
        app.state.token_cipher = TokenCipher.from_settings(settings)
    if getattr(app.state, "google_oauth_state_store", None) is None:
        app.state.google_oauth_state_store = RedisGoogleOAuthStateStore(
            redis_client,
            key_prefix=settings.redis_key_prefix,
        )
    if getattr(app.state, "google_oauth_service", None) is None:
        app.state.google_oauth_service = GoogleOAuthService.from_settings(
            settings, http_client=http_client
        )


def wire_web_and_billing_services(
    app: FastAPI,
    *,
    db_engine: AsyncEngine,
    redis_client: Redis,
    settings: Settings,
    raw_store: BaseStore | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> None:
    """Attach Part 10 WebSessionService, BillingService, and TenantMemoryStore to app.state."""
    wire_gmail_oauth_services(
        app,
        db_engine=db_engine,
        redis_client=redis_client,
        settings=settings,
        http_client=http_client,
    )
    session_provider: AsyncSessionProvider = app.state.session_provider

    if getattr(app.state, "web_session_service", None) is None:
        app.state.web_session_service = WebSessionService.from_settings(
            settings,
            redis_client=redis_client,
        )
    if getattr(app.state, "billing_store", None) is None:
        app.state.billing_store = SqlRedisBillingStore(
            session_provider=session_provider,
            redis_client=redis_client,
            key_prefix=settings.redis_key_prefix,
        )
    if getattr(app.state, "billing_service", None) is None:
        app.state.billing_service = BillingService(
            session_provider=session_provider,
            store=app.state.billing_store,
            settings=settings,
            http_client=http_client,
        )
    if getattr(app.state, "growth_service", None) is None:
        app.state.growth_service = GrowthService.from_settings(
            settings,
            session_provider=session_provider,
            contact_waterfall=ContactWaterfallService.from_settings(
                settings, http_client=http_client
            ),
        )
    if raw_store is not None and getattr(app.state, "tenant_memory_store", None) is None:
        memory_store = TenantMemoryStore(raw_store)
        app.state.tenant_memory_store = memory_store
        if getattr(app.state, "link_ingestion_pipeline", None) is None:
            app.state.link_ingestion_pipeline = LinkIngestionPipeline.from_settings(
                settings,
                memory_store=memory_store,
                http_client=http_client,
            )


def wire_admin_services(
    app: FastAPI,
    *,
    db_engine: AsyncEngine,
    redis_client: Redis,
    settings: Settings,
    http_client: httpx.AsyncClient | None = None,
) -> None:
    """Attach isolated Part A1/A2 Admin services and DB session provider to app.state."""
    if getattr(app.state, "session_provider", None) is None:
        session_factory = async_sessionmaker(
            db_engine,
            class_=AsyncSession,
            expire_on_commit=False,
        )
        app.state.session_provider = AsyncSessionProvider(session_factory=session_factory)
    if getattr(app.state, "admin_auth_service", None) is None:
        app.state.admin_auth_service = AdminAuthService.from_settings(
            settings,
            redis_client=redis_client,
        )
    if getattr(app.state, "admin_billing_service", None) is None:
        app.state.admin_billing_service = AdminBillingService(
            session_provider=app.state.session_provider,
            settings=settings,
            billing_store=getattr(app.state, "billing_store", None),
            http_client=http_client or getattr(app.state, "http_client", None),
        )


def wire_gmail_dispatch_services(
    app: FastAPI,
    *,
    db_engine: AsyncEngine,
    redis_client: Redis,
    settings: Settings,
    raw_store: BaseStore,
    http_client: httpx.AsyncClient | None = None,
) -> JitteredSendQueueService:
    """Attach Part 8 GmailAPIClient, JitteredSendQueueService, and FollowUpEngine to app.state."""
    wire_gmail_oauth_services(
        app,
        db_engine=db_engine,
        redis_client=redis_client,
        settings=settings,
        http_client=http_client,
    )
    session_provider: AsyncSessionProvider = app.state.session_provider
    oauth_service: GoogleOAuthService = app.state.google_oauth_service
    cipher: TokenCipher = app.state.token_cipher
    memory_store = TenantMemoryStore(raw_store)

    gmail_client = GmailAPIClient(
        session_provider=session_provider,
        cipher=cipher,
        oauth_service=oauth_service,
        gmail_api_base_url=settings.gmail_api_base_url,
        http_client=http_client,
    )
    send_queue = JitteredSendQueueService(
        session_provider=session_provider,
        redis_client=redis_client,
        gmail_client=gmail_client,
        memory_store=memory_store,
        cipher=cipher,
        resume_tailor=TailoredResumeService() if settings.resume_tailoring_enabled else None,
        min_jitter_seconds=settings.send_jitter_min_seconds,
        max_jitter_seconds=settings.send_jitter_max_seconds,
        followup_step_1_days=settings.followup_step_1_days,
        followup_step_2_days=settings.followup_step_2_days,
        followup_step_3_days=settings.followup_step_3_days,
        due_zset_key=settings.send_queue_due_zset_key,
        key_prefix=settings.redis_key_prefix,
    )
    followup_engine = FollowUpEngineService.from_settings(
        settings,
        session_provider=session_provider,
        memory_store=memory_store,
        send_queue=send_queue,
        redis_client=redis_client,
        adapters=getattr(app.state, "adapter_registry", None),
        identity_store=getattr(app.state, "identity_store", None),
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
        key_prefix=settings.redis_key_prefix,
    )
    calendar_service = GoogleCalendarService.from_settings(
        settings,
        session_provider=session_provider,
        oauth_service=oauth_service,
        http_client=http_client,
    )
    reply_prep_service = ReplyPrepService.from_settings(
        settings,
        calendar_service=calendar_service,
        http_client=http_client,
    )
    reply_brief_handler = ReplyBriefActionHandler(
        gmail_client=gmail_client,
        memory_store=memory_store,
        session_provider=session_provider,
        redis_client=redis_client,
        key_prefix=settings.redis_key_prefix,
    )

    app.state.gmail_client = gmail_client
    app.state.send_queue_service = send_queue
    app.state.followup_engine = followup_engine
    app.state.followup_approval_handler = followup_handler
    app.state.calendar_service = calendar_service
    app.state.reply_prep_service = reply_prep_service
    app.state.reply_brief_handler = reply_brief_handler
    app.state.tenant_memory_store = memory_store

    intake: MessageIntakeService | None = getattr(app.state, "intake_service", None)
    if intake is not None:

        async def _save_resume(
            tenant_id: str,
            workspace_id: str | None,
            filename: str,
            pdf_bytes: bytes,
        ) -> None:
            user_uuid = uuid.UUID(tenant_id)
            if workspace_id:
                ws_id = workspace_id
            else:
                async with session_provider.acquire() as session:
                    ws = await WorkspaceRepository(session).get_default_workspace(
                        user_uuid,
                        mode=settings.allowed_workspace_mode,
                    )
                    ws_id = str(ws.id)
            await memory_store.save_resume_pdf(
                user_id=tenant_id,
                workspace_id=ws_id,
                filename=filename,
                pdf_bytes=pdf_bytes,
            )
            try:
                extracted_text = await PDFParserService().extract_text(pdf_bytes)
            except PDFExtractionError:
                extracted_text = ""
            if extracted_text:
                profile = await memory_store.get_profile(user_id=tenant_id, workspace_id=ws_id)
                updates: dict[str, Any] = {"resume_summary": extracted_text[:1500].strip()}
                if settings.product_line != ProductLine.PRODUCT_MARKETER:
                    inferred_years, inferred_sen = infer_candidate_experience_from_text(
                        extracted_text
                    )
                    if profile.years_of_experience is None and inferred_years is not None:
                        updates["years_of_experience"] = inferred_years
                    if profile.seniority_level is None and inferred_sen is not None:
                        updates["seniority_level"] = inferred_sen
                await memory_store.save_profile(
                    user_id=tenant_id,
                    workspace_id=ws_id,
                    profile=profile.model_copy(update=updates),
                )

        intake.set_resume_handler(_save_resume)

    return send_queue


def wire_hitl_services(
    app: FastAPI,
    *,
    db_engine: AsyncEngine,
    redis_client: Redis,
    settings: Settings,
    raw_store: BaseStore,
    checkpointer: BaseCheckpointSaver[Any],
    http_client: httpx.AsyncClient | None = None,
) -> OutreachHITLChannelBridge:
    """Attach Part 7 OutreachHITLService & channel bridge to app.state and intake_service."""
    send_queue = wire_gmail_dispatch_services(
        app,
        db_engine=db_engine,
        redis_client=redis_client,
        settings=settings,
        raw_store=raw_store,
        http_client=http_client,
    )
    session_provider: AsyncSessionProvider = app.state.session_provider
    hitl_service = OutreachHITLService.from_settings(
        settings,
        raw_store=raw_store,
        session_provider=session_provider,
        checkpointer=checkpointer,
        send_dispatcher=send_queue.enqueue_from_hitl,
        http_client=http_client,
    )
    bridge = OutreachHITLChannelBridge(
        hitl_service=hitl_service,
        session_registry=RedisHITLSessionRegistry(
            redis_client,
            key_prefix=settings.redis_key_prefix,
        ),
        session_provider=session_provider,
        adapters=getattr(app.state, "adapter_registry", None),
        identity_store=getattr(app.state, "identity_store", None),
        followup_handler=getattr(app.state, "followup_approval_handler", None),
        reply_brief_handler=getattr(app.state, "reply_brief_handler", None),
        allowed_workspace_mode=settings.allowed_workspace_mode,
    )
    inbox_watcher = GmailInboxWatcherService.from_settings(
        settings,
        session_provider=session_provider,
        memory_store=TenantMemoryStore(raw_store),
        gmail_client=app.state.gmail_client,
        send_queue=send_queue,
        reply_prep=app.state.reply_prep_service,
        redis_client=redis_client,
        adapters=getattr(app.state, "adapter_registry", None),
        identity_store=getattr(app.state, "identity_store", None),
        reply_brief_handler=getattr(app.state, "reply_brief_handler", None),
        draft_presenter=bridge,
        http_client=http_client,
    )
    app.state.hitl_service = hitl_service
    app.state.hitl_bridge = bridge
    app.state.inbox_watcher_service = inbox_watcher
    intake: MessageIntakeService | None = getattr(app.state, "intake_service", None)
    if intake is not None:
        intake.set_action_handler(bridge.handle_button_action)
    return bridge


def _build_hitl_index_config(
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


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Initialize and gracefully dispose infrastructure pools on startup/shutdown."""
    settings: Settings = getattr(app.state, "settings", None) or get_settings()
    app.state.settings = settings

    configure_logging(log_level=settings.log_level, json_logs=settings.use_json_logs)

    if settings.app_env in {"staging", "production"} and (
        "job_dev_password" in settings.database_url
        or "gtm_dev_password" in settings.database_url
        or "outreach_dev_password" in settings.database_url
    ):
        logger.warning("insecure_default_database_password", app_env=settings.app_env)
    if settings.app_env in {"staging", "production"} and not (
        settings.resend_api_key and settings.resend_api_key.get_secret_value().strip()
    ):
        logger.warning("resend_api_key_unconfigured", app_env=settings.app_env)

    engine = create_async_engine(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_pre_ping=True,
        echo=settings.db_echo,
    )
    redis_client = Redis.from_url(
        settings.redis_url,
        encoding="utf-8",
        decode_responses=True,
        socket_connect_timeout=settings.healthcheck_timeout_seconds,
        socket_timeout=settings.healthcheck_timeout_seconds,
    )
    shared_http = httpx.AsyncClient(timeout=30.0)

    app.state.db_engine = engine
    app.state.redis_client = redis_client
    app.state.http_client = shared_http
    if getattr(app.state, "readiness_probes", None) is None:
        app.state.readiness_probes = _build_default_probes(
            engine=engine,
            redis_client=redis_client,
            timeout_seconds=settings.healthcheck_timeout_seconds,
        )
    wire_messaging_services(
        app,
        redis_client=redis_client,
        settings=settings,
        http_client=shared_http,
    )
    wire_discovery_services(
        app,
        db_engine=engine,
        settings=settings,
        http_client=shared_http,
    )
    wire_gmail_oauth_services(
        app,
        db_engine=engine,
        redis_client=redis_client,
        settings=settings,
        http_client=shared_http,
    )
    wire_web_and_billing_services(
        app,
        db_engine=engine,
        redis_client=redis_client,
        settings=settings,
        http_client=shared_http,
    )
    wire_admin_services(
        app,
        db_engine=engine,
        redis_client=redis_client,
        settings=settings,
        http_client=shared_http,
    )

    lg_persistence: LangGraphPersistenceManager | None = None
    if settings.app_env != "test":
        try:
            lg_persistence = LangGraphPersistenceManager.from_settings(
                settings,
                index_config=_build_hitl_index_config(settings, http_client=shared_http),
            )
            await lg_persistence.open(setup_tables=True)
            if lg_persistence.store is not None and lg_persistence.checkpointer is not None:
                wire_web_and_billing_services(
                    app,
                    db_engine=engine,
                    redis_client=redis_client,
                    settings=settings,
                    raw_store=lg_persistence.store,
                    http_client=shared_http,
                )
                wire_hitl_services(
                    app,
                    db_engine=engine,
                    redis_client=redis_client,
                    settings=settings,
                    raw_store=lg_persistence.store,
                    checkpointer=lg_persistence.checkpointer,
                    http_client=shared_http,
                )
        except Exception as exc:
            logger.warning("hitl_persistence_unavailable", error_type=type(exc).__name__)
            if lg_persistence is not None:
                await lg_persistence.close()
                lg_persistence = None

    logger.info("app_started", env=settings.app_env, version=settings.app_version)
    try:
        yield
    finally:
        if lg_persistence is not None:
            await lg_persistence.close()
        await shared_http.aclose()
        await redis_client.aclose()
        await engine.dispose()
        logger.info("app_stopped")


def create_app(settings: Settings | None = None) -> FastAPI:
    """Application factory creating a configured FastAPI instance."""
    resolved_settings = settings or get_settings()
    expose_docs = not (resolved_settings.app_env == "production" and not resolved_settings.debug)

    application = FastAPI(
        title=resolved_settings.app_name,
        version=resolved_settings.app_version,
        debug=resolved_settings.debug,
        docs_url="/docs" if expose_docs else None,
        redoc_url="/redoc" if expose_docs else None,
        openapi_url="/openapi.json" if expose_docs else None,
        lifespan=lifespan,
    )
    application.state.settings = resolved_settings
    rate_limiter = FixedWindowRateLimiter(
        redis_getter=lambda: getattr(application.state, "redis_client", None),
        key_prefix=resolved_settings.redis_key_prefix,
    )
    application.state.rate_limiter = rate_limiter

    application.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )

    @application.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        request_id = (
            getattr(request.state, "request_id", None)
            or request.headers.get("X-Request-ID")
            or uuid.uuid4().hex
        )
        logger.exception(
            "unhandled_api_exception",
            request_id=request_id,
            path=request.url.path,
            method=request.method,
            error_type=type(exc).__name__,
        )
        resp = JSONResponse(
            status_code=500,
            content={"detail": "Internal server error."},
            headers={"X-Request-ID": request_id},
        )
        apply_security_headers(resp, request=request, settings=resolved_settings)
        return resp

    @application.middleware("http")
    async def request_context_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
        request.state.request_id = request_id
        clear_request_context()
        bind_request_context(
            request_id=request_id,
            method=request.method,
            path=request.url.path,
        )
        try:
            oversized = check_webhook_content_length(request, resolved_settings)
            if oversized is not None:
                oversized.headers["X-Request-ID"] = request_id
                apply_security_headers(oversized, request=request, settings=resolved_settings)
                return oversized

            if request.url.path.startswith("/api/v1/") and not request.url.path.startswith(
                "/api/v1/webhooks/"
            ):
                web_sessions: WebSessionService | None = getattr(
                    request.app.state, "web_session_service", None
                )
                if web_sessions is not None:
                    cust_token = extract_bearer_or_cookie_token(request, resolved_settings)
                    if cust_token:
                        try:
                            claims = await web_sessions.verify_session_token(cust_token)
                        except WebAuthError:
                            claims = None
                        if claims is not None and is_impersonation_mutation_blocked(
                            method=request.method,
                            path=request.url.path,
                            claims=claims,
                        ):
                            blocked_imp = JSONResponse(
                                status_code=403,
                                content={
                                    "detail": (
                                        "Action blocked: active impersonation session is "
                                        "READ_ONLY. Elevate impersonation mode to perform "
                                        "mutations."
                                    ),
                                    "code": "IMPERSONATION_READ_ONLY",
                                },
                                headers={"X-Request-ID": request_id},
                            )
                            apply_security_headers(
                                blocked_imp,
                                request=request,
                                settings=resolved_settings,
                            )
                            return blocked_imp

            rate_headers: dict[str, str] = {}
            if resolved_settings.rate_limit_enabled:
                bucket_info = resolve_rate_limit_bucket(request.url.path, resolved_settings)
                if bucket_info is not None:
                    bucket, limit = bucket_info
                    client_id = resolve_client_identifier(request, settings=resolved_settings)
                    rl = await rate_limiter.check(bucket, client_id, limit=limit)
                    rate_headers["X-RateLimit-Limit"] = str(rl.limit)
                    rate_headers["X-RateLimit-Remaining"] = str(rl.remaining)
                    if not rl.allowed:
                        blocked = JSONResponse(
                            status_code=429,
                            content={"detail": "Rate limit exceeded. Please retry shortly."},
                            headers={
                                **rate_headers,
                                "Retry-After": str(rl.retry_after_seconds),
                                "X-Request-ID": request_id,
                            },
                        )
                        apply_security_headers(blocked, request=request, settings=resolved_settings)
                        return blocked

            response = await call_next(request)
            for hdr_key, hdr_val in rate_headers.items():
                response.headers.setdefault(hdr_key, hdr_val)
        finally:
            clear_request_context()
        response.headers["X-Request-ID"] = request_id
        apply_security_headers(response, request=request, settings=resolved_settings)
        return response

    application.include_router(health_router)
    application.include_router(auth_router)
    application.include_router(dashboard_router)
    application.include_router(growth_router)
    application.include_router(google_oauth_router)
    application.include_router(webhooks_router)
    application.include_router(admin_router)
    return application


app = create_app()
