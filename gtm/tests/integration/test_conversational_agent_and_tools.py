"""Integration tests for Part 5 conversational agent, Rules-That-Replace, recall, & isolation."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import fakeredis.aioredis
import httpx
import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, SystemMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable
from langchain_core.tools import BaseTool
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore
from pgvector.sqlalchemy import Vector
from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

from app.adapters.base import ChannelAdapter
from app.adapters.registry import AdapterRegistry
from app.agents.context import build_tenant_runnable_config
from app.agents.conversational import ConversationalMemoryAgent
from app.agents.profile_manager import (
    AsyncSessionProvider,
    LangMemProfileSync,
    ProfilePersistenceService,
)
from app.agents.tools import build_agent_tools
from app.db.base import Base
from app.db.models import UserRule
from app.db.repositories import (
    ApplicationLedgerRepository,
    SharedStartupRepository,
    TenantAccessError,
    UserRuleRepository,
    WorkspaceRepository,
)
from app.domain.channels import (
    AttachmentType,
    ChannelType,
    InboundAttachment,
    MergedTurn,
    NormalizedInboundEvent,
    OutboundCard,
    OutboundReceipt,
)
from app.domain.crawler import ExtractedDocument
from app.domain.enums import (
    EmailThreadStatus,
    ProofCategory,
    RuleCategory,
    WorkspaceMode,
)
from app.domain.memory import ProofCardSchema, UserProfileSchema, deterministic_proof_id
from app.memory.crawlers import (
    CrawlerRouter,
    ExaContentsExtractor,
    GitHubAPIExtractor,
    JinaReaderExtractor,
)
from app.memory.pipeline import LinkIngestionPipeline
from app.memory.store import TenantMemoryStore
from app.services.debouncer import RedisDebounceBuffer
from app.workers.debounce_worker import DebounceWorker


@compiles(Vector, "sqlite")
def _compile_pgvector_for_sqlite(_element: object, _compiler: object, **_kw: object) -> str:
    return "TEXT"


@pytest.fixture
async def db_session() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        yield session

    await engine.dispose()


class _ScriptedToolChatModel(BaseChatModel):
    """Deterministic BaseChatModel capturing system prompts and emitting scripted responses."""

    responses: list[AIMessage]
    captured_system_prompts: list[str] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "scripted-test-chat"

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type[Any] | Callable[..., Any] | BaseTool],
        *,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> Runnable[Any, BaseMessage]:
        del tools, tool_choice, kwargs
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        del stop, run_manager, kwargs
        for msg in messages:
            if isinstance(msg, SystemMessage):
                self.captured_system_prompts.append(str(msg.content))
                break
        next_msg = self.responses.pop(0) if self.responses else AIMessage(content="Done.")
        return ChatResult(generations=[ChatGeneration(message=next_msg)])

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        return self._generate(messages, stop=stop, run_manager=run_manager, **kwargs)


class _StubDistiller:
    async def distill(
        self,
        document: ExtractedDocument,
        *,
        user_note: str | None = None,
        max_cards: int = 5,
    ) -> list[ProofCardSchema]:
        del user_note, max_cards
        headline = f"Built {document.title or document.source_url}"
        return [
            ProofCardSchema(
                proof_id=deterministic_proof_id(document.source_url, headline),
                source_url=document.source_url,
                category=ProofCategory.PROJECT,
                headline=headline,
                concrete_details=document.markdown_content[:200],
                tags=["go", "storage"],
            )
        ]


class _FakeChannelAdapter(ChannelAdapter):
    channel = ChannelType.TELEGRAM

    def __init__(self) -> None:
        self.sent_cards: list[OutboundCard] = []

    def verify_signature(self, headers: Any, body: bytes) -> bool:
        del headers, body
        return True

    def parse_webhook(
        self,
        payload: dict[str, Any],
        *,
        tenant_id: str,
        workspace_id: str | None = None,
    ) -> NormalizedInboundEvent | None:
        del payload, tenant_id, workspace_id
        return None

    async def download_attachment(
        self,
        attachment: Any,
        *,
        bot_token: str | None = None,
    ) -> bytes:
        del attachment, bot_token
        return b""

    async def send_text(
        self,
        chat_id: str,
        text: str,
        *,
        thread_id: str | None = None,
        external_team_id: str | None = None,
        bot_token: str | None = None,
    ) -> OutboundReceipt:
        del thread_id, external_team_id, bot_token
        return OutboundReceipt(channel=self.channel, chat_id=chat_id, message_id="m_ack")

    def render_card(self, card: OutboundCard) -> dict[str, Any]:
        return {"chat_id": card.chat_id, "body": card.body}

    async def send_card(
        self,
        card: OutboundCard,
        *,
        bot_token: str | None = None,
    ) -> OutboundReceipt:
        del bot_token
        self.sent_cards.append(card)
        return OutboundReceipt(channel=self.channel, chat_id=card.chat_id, message_id="m_card")


@pytest.mark.asyncio
async def test_rule_replacement_without_prompt_bloat_and_mandatory_echo(
    db_session: AsyncSession,
) -> None:
    """Rule overwrites keep 1 SQL row per slot, avoid prompt bloat, and force 1-line echoes."""
    ws_repo = WorkspaceRepository(db_session)
    user, ws = await ws_repo.create_user_with_default_workspace(email="alice-rules@example.com")

    raw_store = InMemoryStore()
    checkpointer = MemorySaver()
    session_provider = AsyncSessionProvider(session=db_session)

    model = _ScriptedToolChatModel(
        responses=[
            # Turn 1: initial rules
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "tc_1",
                        "name": "update_profile_tool",
                        "args": {
                            "sign_off": "Best,\nAlice",
                            "daily_cap": 10,
                            "writing_rules": {
                                "length": "keep emails under 6 lines",
                                "exclusions": "never mention Meta",
                            },
                        },
                    }
                ],
            ),
            AIMessage(content="Saved your initial outreach preferences."),
            # Turn 2: overwrite rules; intentionally omit echoes from raw AIMessage to test finalize
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "tc_2",
                        "name": "update_profile_tool",
                        "args": {
                            "sign_off": "Cheers,\nAlice Dev",
                            "daily_cap": 15,
                            "writing_rules": {
                                "length": "keep emails under 4 lines",
                                "exclusions": "never mention BigCo",
                            },
                        },
                    }
                ],
            ),
            AIMessage(content="Got it, preferences updated."),
            # Turn 3: simple question inspecting the resulting system prompt
            AIMessage(content="Your current cap is 15/day."),
        ]
    )

    agent = ConversationalMemoryAgent(
        model=model,
        raw_store=raw_store,
        session_provider=session_provider,
        checkpointer=checkpointer,
    )

    turn_1 = await agent.chat(
        user_id=user.id,
        workspace_id=ws.id,
        text="Keep emails under 6 lines, never mention Meta, sign off Best, Alice.",
        thread_id="conv-rules",
    )
    assert (
        len(turn_1.confirmation_echoes) == 3
    )  # sign_off + length + exclusions (daily_cap unchanged at 10)
    for echo in turn_1.confirmation_echoes:
        assert "\n" not in echo
        assert echo in turn_1.reply_text

    turn_2 = await agent.chat(
        user_id=user.id,
        workspace_id=ws.id,
        text="Actually keep emails under 4 lines, never mention BigCo, 15/day, Cheers Alice Dev.",
        thread_id="conv-rules",
    )
    assert len(turn_2.confirmation_echoes) == 4
    assert any(
        "keep emails under 4 lines" in e and "keep emails under 6 lines" in e
        for e in turn_2.confirmation_echoes
    )
    assert any(
        "never mention BigCo" in e and "never mention Meta" in e for e in turn_2.confirmation_echoes
    )
    assert any("Cheers, | Alice Dev" in e for e in turn_2.confirmation_echoes)
    # Even though raw AIMessage didn't repeat the echoes, finalize_node injected them!
    for echo in turn_2.confirmation_echoes:
        assert echo in turn_2.reply_text
    # Onboarding follow-up should also appear concisely because roles/links/resume are still missing
    assert "?" in turn_2.reply_text

    # SQL user_rules must have exactly 4 rows (sign_off, daily_cap, length, exclusions), zero bloat
    row_count = await db_session.scalar(
        select(func.count(UserRule.id)).where(UserRule.workspace_id == ws.id)
    )
    assert row_count == 4
    sql_rules = await UserRuleRepository(db_session).get_rules(
        user_id=user.id,
        workspace_id=ws.id,
    )
    assert sql_rules == {
        RuleCategory.SIGN_OFF: "Cheers,\nAlice Dev",
        RuleCategory.DAILY_CAP: "15",
        RuleCategory.LENGTH: "keep emails under 4 lines",
        RuleCategory.EXCLUSIONS: "never mention BigCo",
    }

    # Turn 3: verify system prompt contains ONLY latest rules and ZERO stale overwritten rules!
    await agent.chat(
        user_id=user.id,
        workspace_id=ws.id,
        text="What is my current daily cap?",
        thread_id="conv-rules",
    )
    latest_system_prompt = model.captured_system_prompts[-1]
    assert "keep emails under 4 lines" in latest_system_prompt
    assert "never mention BigCo" in latest_system_prompt
    assert "Cheers,\nAlice Dev" in latest_system_prompt
    assert "keep emails under 6 lines" not in latest_system_prompt
    assert "never mention Meta" not in latest_system_prompt
    assert "Best,\nAlice" not in latest_system_prompt


@pytest.mark.asyncio
async def test_langmem_profile_pattern_updates_canonical_slot_in_place(
    db_session: AsyncSession,
) -> None:
    """LangMemProfileSync enforces enable_inserts=False, enable_updates=True in-place."""
    ws_repo = WorkspaceRepository(db_session)
    user, ws = await ws_repo.create_user_with_default_workspace(email="langmem@example.com")

    memory_store = TenantMemoryStore(InMemoryStore())
    persistence = ProfilePersistenceService(
        memory_store=memory_store,
        session_provider=AsyncSessionProvider(session=db_session),
    )

    # Seed an initial profile
    ctx_cfg = build_tenant_runnable_config(user_id=user.id, workspace_id=ws.id)
    from app.agents.context import extract_tenant_context
    from app.domain.agent import ProfilePatch

    ctx = extract_tenant_context(ctx_cfg)
    await persistence.apply_patch(
        ctx,
        ProfilePatch(
            target_roles=["Backend Engineer"],
            sign_off="Best, Sam",
            writing_rules={RuleCategory.LENGTH: "under 6 lines"},
        ),
    )

    # Script Trustcall Patch/Update call returned by BaseChatModel inside LangMem MemoryManager
    model = _ScriptedToolChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "patch_1",
                        "name": "PatchDoc",
                        "args": {
                            "json_doc_id": "canonical",
                            "planned_edits": "Update sign_off and length rule in-place.",
                            "patches": [
                                {"op": "replace", "path": "/sign_off", "value": "Best,\nSam Lee"},
                                {
                                    "op": "replace",
                                    "path": "/writing_rules/length",
                                    "value": "under 4 lines",
                                },
                            ],
                        },
                    }
                ],
            )
        ]
    )

    sync = LangMemProfileSync(model)
    assert sync.enable_inserts is False
    assert sync.enable_updates is True

    from langchain_core.messages import HumanMessage

    updated, echoes, _ = await sync.extract_and_sync(
        ctx=ctx,
        messages=[HumanMessage(content="Keep emails under 4 lines and sign off Best, Sam Lee.")],
        persistence=persistence,
    )
    assert updated.sign_off == "Best,\nSam Lee"
    assert updated.writing_rules[RuleCategory.LENGTH] == "under 4 lines"
    assert updated.target_roles == ["Backend Engineer"]
    assert any("under 4 lines" in e.confirmation_line for e in echoes)


@pytest.mark.asyncio
async def test_exact_historical_application_recall_and_semantic_topic_search(
    db_session: AsyncSession,
) -> None:
    """query_applications supports deterministic SQL filters + pgvector/lexical topic ranking."""
    ws_repo = WorkspaceRepository(db_session)
    startup_repo = SharedStartupRepository(db_session)
    ledger_repo = ApplicationLedgerRepository(db_session)

    user_a, ws_a = await ws_repo.create_user_with_default_workspace(email="recall-a@example.com")
    user_b, ws_b = await ws_repo.create_user_with_default_workspace(email="recall-b@example.com")

    s_acme = await startup_repo.upsert_startup(
        domain="acmestorage.dev",
        company_name="Acme Storage",
        website_url="https://acmestorage.dev",
        description="Distributed storage engine in Go",
    )
    s_vec = await startup_repo.upsert_startup(
        domain="vectordb.io",
        company_name="VectorDB",
        website_url="https://vectordb.io",
        description="Rust vector index for AI agents",
    )
    s_old = await startup_repo.upsert_startup(
        domain="legacycloud.com",
        company_name="LegacyCloud",
        website_url="https://legacycloud.com",
        description="Enterprise cloud billing",
    )
    s_secret = await startup_repo.upsert_startup(
        domain="secretb.ai",
        company_name="SecretB",
        website_url="https://secretb.ai",
    )

    lead_1 = await ledger_repo.create_lead(
        user_id=user_a.id, workspace_id=ws_a.id, startup_id=s_acme.id
    )
    lead_2 = await ledger_repo.create_lead(
        user_id=user_a.id, workspace_id=ws_a.id, startup_id=s_vec.id
    )
    lead_3 = await ledger_repo.create_lead(
        user_id=user_a.id, workspace_id=ws_a.id, startup_id=s_old.id
    )
    lead_b = await ledger_repo.create_lead(
        user_id=user_b.id, workspace_id=ws_b.id, startup_id=s_secret.id
    )

    now = datetime.now(UTC)
    t1, _ = await ledger_repo.record_sent_email(
        user_id=user_a.id,
        workspace_id=ws_a.id,
        lead_id=lead_1.id,
        startup_id=s_acme.id,
        contact_email="founder@acmestorage.dev",
        gmail_thread_id="g_t1",
        gmail_message_id="g_m1",
        rfc_message_id_header="<m1@gmail.com>",
        subject="Go storage engine benchmark",
        plain_body="Hi, I built a Bitcask KV engine in Go handling 90k writes/sec.",
        proof_points_used=["proof_go_kv"],
        sent_at=now - timedelta(days=2),
    )
    t1.pitch_summary_embedding = [1.0, 0.0, 0.0]

    t2, _ = await ledger_repo.record_sent_email(
        user_id=user_a.id,
        workspace_id=ws_a.id,
        lead_id=lead_2.id,
        startup_id=s_vec.id,
        contact_email="cto@vectordb.io",
        gmail_thread_id="g_t2",
        gmail_message_id="g_m2",
        rfc_message_id_header="<m2@gmail.com>",
        subject="Rust HNSW optimization",
        plain_body="Reduced p99 latency on HNSW vector retrieval by 38%.",
        proof_points_used=["proof_rust_hnsw"],
        sent_at=now - timedelta(days=3),
    )
    t2.status = EmailThreadStatus.REPLIED.value
    t2.pitch_summary_embedding = [0.0, 1.0, 0.0]

    t3, _ = await ledger_repo.record_sent_email(
        user_id=user_a.id,
        workspace_id=ws_a.id,
        lead_id=lead_3.id,
        startup_id=s_old.id,
        contact_email="ceo@legacycloud.com",
        gmail_thread_id="g_t3",
        gmail_message_id="g_m3",
        rfc_message_id_header="<m3@gmail.com>",
        subject="Cloud billing pitch",
        plain_body="Old outreach from last quarter.",
        proof_points_used=["proof_billing"],
        sent_at=now - timedelta(days=45),
    )
    t3.created_at = now - timedelta(days=45)
    t3.status = EmailThreadStatus.COMPLETED.value
    t3.pitch_summary_embedding = [0.0, 0.0, 1.0]

    await ledger_repo.record_sent_email(
        user_id=user_b.id,
        workspace_id=ws_b.id,
        lead_id=lead_b.id,
        startup_id=s_secret.id,
        contact_email="founder@secretb.ai",
        gmail_thread_id="g_tb",
        gmail_message_id="g_mb",
        rfc_message_id_header="<mb@gmail.com>",
        subject="Tenant B confidential pitch",
        plain_body="Should never appear in Tenant A queries.",
        proof_points_used=["proof_b"],
    )
    await db_session.flush()

    class _FakeEmbedder:
        async def embed_query(self, text: str) -> list[float] | None:
            if "storage" in text.lower() or "bitcask" in text.lower():
                return [1.0, 0.0, 0.0]
            if "vector" in text.lower():
                return [0.0, 1.0, 0.0]
            return None

    raw_store = InMemoryStore()
    memory_store = TenantMemoryStore(raw_store)
    session_provider = AsyncSessionProvider(session=db_session)
    persistence = ProfilePersistenceService(
        memory_store=memory_store,
        session_provider=session_provider,
    )
    tools = {
        t.name: t
        for t in build_agent_tools(
            raw_store=raw_store,
            memory_store=memory_store,
            session_provider=session_provider,
            persistence=persistence,
            embedding_client=_FakeEmbedder(),
        )
    }
    query_tool = tools["query_applications"]
    cfg_a = build_tenant_runnable_config(user_id=user_a.id, workspace_id=ws_a.id)

    # 1. Company substring filter
    res_acme = json.loads(await query_tool.ainvoke({"company": "acme"}, config=cfg_a))
    assert res_acme["count"] == 1
    assert res_acme["applications"][0]["company_name"] == "Acme Storage"
    assert res_acme["applications"][0]["proof_points_used"] == ["proof_go_kv"]

    # 2. Status filter
    res_replied = json.loads(
        await query_tool.ainvoke({"status": EmailThreadStatus.REPLIED.value}, config=cfg_a)
    )
    assert res_replied["count"] == 1
    assert res_replied["applications"][0]["company_name"] == "VectorDB"

    # 3. Lookback days_back=7 excludes the 45-day-old LegacyCloud application
    res_recent = json.loads(await query_tool.ainvoke({"days_back": 7}, config=cfg_a))
    assert res_recent["count"] == 2
    assert {app["company_name"] for app in res_recent["applications"]} == {
        "Acme Storage",
        "VectorDB",
    }

    # 4. Semantic vector + lexical topic_query search
    res_topic = json.loads(await query_tool.ainvoke({"topic_query": "bitcask"}, config=cfg_a))
    assert res_topic["count"] == 1
    assert res_topic["applications"][0]["company_name"] == "Acme Storage"
    assert res_topic["applications"][0]["relevance_score"] == 1.0

    res_vector = json.loads(
        await query_tool.ainvoke({"topic_query": "vector retrieval"}, config=cfg_a)
    )
    assert res_vector["count"] == 1
    assert res_vector["applications"][0]["company_name"] == "VectorDB"


@pytest.mark.asyncio
async def test_cross_tenant_isolation_across_all_4_tools(db_session: AsyncSession) -> None:
    """User B cannot read, modify, or delete User A's profile, Proof Cards, or applications."""
    ws_repo = WorkspaceRepository(db_session)
    startup_repo = SharedStartupRepository(db_session)
    ledger_repo = ApplicationLedgerRepository(db_session)

    user_a, ws_a = await ws_repo.create_user_with_default_workspace(email="iso-a@example.com")
    user_b, ws_b = await ws_repo.create_user_with_default_workspace(email="iso-b@example.com")

    startup = await startup_repo.upsert_startup(
        domain="alpha.dev", company_name="Alpha", website_url="https://alpha.dev"
    )
    lead_a = await ledger_repo.create_lead(
        user_id=user_a.id, workspace_id=ws_a.id, startup_id=startup.id
    )
    await ledger_repo.record_sent_email(
        user_id=user_a.id,
        workspace_id=ws_a.id,
        lead_id=lead_a.id,
        startup_id=startup.id,
        contact_email="founder@alpha.dev",
        gmail_thread_id="gt_a",
        gmail_message_id="gm_a",
        rfc_message_id_header="<a@gmail.com>",
        subject="Alpha Pitch",
        plain_body="User A only.",
        proof_points_used=["proof_a"],
    )

    raw_store = InMemoryStore()
    memory_store = TenantMemoryStore(raw_store)
    session_provider = AsyncSessionProvider(session=db_session)
    persistence = ProfilePersistenceService(
        memory_store=memory_store,
        session_provider=session_provider,
    )

    # Seed User A Proof Card & Layer 1 profile
    card_a = ProofCardSchema(
        proof_id="proof_secret_a",
        source_url="https://github.com/alice/secret",
        category=ProofCategory.PROJECT,
        headline="Secret Go Engine",
        concrete_details="95k writes/sec",
        tags=["go"],
    )
    await memory_store.upsert_proof_card(user_id=str(user_a.id), card=card_a)
    await memory_store.save_profile(
        user_id=str(user_a.id),
        workspace_id=str(ws_a.id),
        profile=UserProfileSchema(full_name="Alice A", sign_off="Alice"),
    )

    tools = {
        t.name: t
        for t in build_agent_tools(
            raw_store=raw_store,
            memory_store=memory_store,
            session_provider=session_provider,
            persistence=persistence,
        )
    }

    cfg_b = build_tenant_runnable_config(user_id=user_b.id, workspace_id=ws_b.id)
    # 1. User B querying own context sees 0 of User A's records or Proof Cards
    q_b = json.loads(await tools["query_applications"].ainvoke({}, config=cfg_b))
    assert q_b["count"] == 0

    s_b = json.loads(
        await tools["search_memory_tool"].ainvoke({"query": "Secret Go Engine"}, config=cfg_b)
    )
    assert s_b["count"] == 0

    # 2. User B attempting to prune User A's proof_id fails safely
    prune_b = json.loads(
        await tools["search_memory_tool"].ainvoke(
            {"query": "", "prune_proof_id": "proof_secret_a"},
            config=cfg_b,
        )
    )
    assert prune_b["status"] == "not_found"
    assert len(await memory_store.list_proof_cards(user_id=str(user_a.id))) == 1

    # 3. Spoofing User A's workspace_id with User B's user_id raises TenantAccessError everywhere
    hijack_cfg = build_tenant_runnable_config(user_id=user_b.id, workspace_id=ws_a.id)
    with pytest.raises(TenantAccessError):
        await tools["query_applications"].ainvoke({}, config=hijack_cfg)
    with pytest.raises(TenantAccessError):
        await tools["update_profile_tool"].ainvoke({"sign_off": "Hacked"}, config=hijack_cfg)
    with pytest.raises(TenantAccessError):
        await tools["ingest_user_link"].ainvoke({"url": "https://evil.com"}, config=hijack_cfg)
    with pytest.raises(TenantAccessError):
        await tools["search_memory_tool"].ainvoke({"query": "Secret"}, config=hijack_cfg)

    # 4. Missing RunnableConfig raises TenantAccessError
    with pytest.raises(TenantAccessError):
        await tools["query_applications"].ainvoke({})


@pytest.mark.asyncio
async def test_end_to_end_debounce_worker_to_agent_link_ingestion_and_prune(
    db_session: AsyncSession,
) -> None:
    """MergedTurn burst flows through DebounceWorker -> agent -> link ingest -> card prune."""
    ws_repo = WorkspaceRepository(db_session)
    user, ws = await ws_repo.create_user_with_default_workspace(
        email="e2e-agent@example.com",
        mode=WorkspaceMode.JOB_HUNT,
    )

    def http_handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).startswith("https://r.jina.ai/https://alice.dev"):
            return httpx.Response(
                200,
                json={
                    "data": {
                        "title": "Alice Portfolio",
                        "content": "Built an append-only KV engine in Go handling 90k ops/s. " * 3,
                    }
                },
            )
        return httpx.Response(404)

    raw_store = InMemoryStore()
    memory_store = TenantMemoryStore(raw_store)
    checkpointer = MemorySaver()
    session_provider = AsyncSessionProvider(session=db_session)

    expected_card_id = deterministic_proof_id("https://alice.dev", "Built Alice Portfolio")

    model = _ScriptedToolChatModel(
        responses=[
            # Turn 1 (via DebounceWorker): ingest URL and update target_roles + resume_summary
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_ingest",
                        "name": "ingest_user_link",
                        "args": {"url": "https://alice.dev/?utm_source=tg"},
                    },
                    {
                        "id": "call_prof",
                        "name": "update_profile_tool",
                        "args": {
                            "target_roles": ["Founding Engineer"],
                            "resume_summary": "5 yrs Go distributed systems",
                        },
                    },
                ],
            ),
            AIMessage(
                content=(
                    "Ingested alice.dev (1 Proof Card saved). "
                    "Where do you want to work, and what email sign-off should I use?"
                )
            ),
            # Turn 2: search and prune proof card
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_search",
                        "name": "search_memory_tool",
                        "args": {"query": "Alice Portfolio", "limit": 5},
                    }
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_prune",
                        "name": "search_memory_tool",
                        "args": {"query": "", "prune_proof_id": expected_card_id},
                    }
                ],
            ),
            AIMessage(content="Pruned that Proof Card from your knowledge base."),
        ]
    )

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    clock_val = 1_700_000_000_000

    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(http_handler)) as client:
            pipeline = LinkIngestionPipeline(
                crawler=CrawlerRouter(
                    github=GitHubAPIExtractor(http_client=client),
                    jina=JinaReaderExtractor(http_client=client),
                    exa=ExaContentsExtractor(api_key=None, http_client=client),
                ),
                distiller=_StubDistiller(),
                memory_store=memory_store,
            )
            agent = ConversationalMemoryAgent(
                model=model,
                raw_store=raw_store,
                session_provider=session_provider,
                checkpointer=checkpointer,
                link_pipeline=pipeline,
            )

            debouncer = RedisDebounceBuffer(
                fake_redis,
                window_seconds=4.0,
                clock_ms=lambda: clock_val,
            )
            adapter = _FakeChannelAdapter()
            registry = AdapterRegistry()
            registry.register(adapter)
            worker = DebounceWorker(
                debouncer=debouncer,
                adapters=registry,
                turn_handler=agent.handle_turn,
            )

            # Push voice note + link burst into Redis debounce buffer
            await debouncer.push_event(
                NormalizedInboundEvent(
                    event_id="ev_1",
                    channel=ChannelType.TELEGRAM,
                    tenant_id=str(user.id),
                    workspace_id=str(ws.id),
                    external_user_id="tg_u1",
                    chat_id="chat_100",
                    text="Check out https://alice.dev/?utm_source=tg",
                    received_at=datetime.now(UTC),
                )
            )
            await debouncer.push_event(
                NormalizedInboundEvent(
                    event_id="ev_2",
                    channel=ChannelType.TELEGRAM,
                    tenant_id=str(user.id),
                    workspace_id=str(ws.id),
                    external_user_id="tg_u1",
                    chat_id="chat_100",
                    attachments=[
                        InboundAttachment(
                            type=AttachmentType.AUDIO,
                            extracted_text="Looking for Founding Engineer roles, 5 yrs Go systems.",
                        )
                    ],
                    received_at=datetime.now(UTC) + timedelta(seconds=1),
                )
            )

            # Before 4s elapses, nothing flushes
            assert await worker.run_once() == 0

            # Advance clock past 4s debounce window
            clock_val += 5_000
            assert await worker.run_once() == 1
            assert len(adapter.sent_cards) == 1
            dispatched = adapter.sent_cards[0]
            assert dispatched.chat_id == "chat_100"
            assert "alice.dev" in dispatched.body
            assert dispatched.metadata["ingested_urls"] == ["https://alice.dev"]

            # Verify Layer 1 active_links and Layer 2 Proof Card were persisted
            saved_profile = await memory_store.get_profile(
                user_id=str(user.id), workspace_id=str(ws.id)
            )
            assert "https://alice.dev" in [str(v) for v in saved_profile.active_links.values()]
            assert len(await memory_store.list_proof_cards(user_id=str(user.id))) == 1

            # Turn 2: inspect and prune the Proof Card using the same conversation thread
            prune_turn = await agent.handle_turn(
                MergedTurn(
                    tenant_id=str(user.id),
                    workspace_id=str(ws.id),
                    channel=ChannelType.TELEGRAM,
                    chat_id="chat_100",
                    external_user_id="tg_u1",
                    events=[
                        NormalizedInboundEvent(
                            event_id="ev_3",
                            channel=ChannelType.TELEGRAM,
                            tenant_id=str(user.id),
                            workspace_id=str(ws.id),
                            external_user_id="tg_u1",
                            chat_id="chat_100",
                            text="Remove my Alice Portfolio proof card.",
                        )
                    ],
                    combined_text="Remove my Alice Portfolio proof card.",
                    first_received_at=datetime.now(UTC),
                )
            )
            assert any(
                "Removed proof_card" in e for e in prune_turn.metadata["confirmation_echoes"]
            )
            assert "Removed proof_card" in prune_turn.body
            assert await memory_store.list_proof_cards(user_id=str(user.id)) == []
    finally:
        await fake_redis.aclose()


@pytest.mark.asyncio
async def test_profile_edge_cases_multi_github_links_ssrf_and_langmem_deletes(
    db_session: AsyncSession,
) -> None:
    """Verify multi-repo active_links, SQL sign_off sync, SSRF guard, and LangMem clears."""
    ws_repo = WorkspaceRepository(db_session)
    user, ws = await ws_repo.create_user_with_default_workspace(email="edge-prof@example.com")

    raw_store = InMemoryStore()
    memory_store = TenantMemoryStore(raw_store)
    session_provider = AsyncSessionProvider(session=db_session)
    persistence = ProfilePersistenceService(
        memory_store=memory_store,
        session_provider=session_provider,
    )
    cfg = build_tenant_runnable_config(user_id=user.id, workspace_id=ws.id)
    from app.agents.context import extract_tenant_context
    from app.domain.agent import ProfilePatch

    ctx = extract_tenant_context(cfg)

    # 1. Multiple GitHub repos do not overwrite each other in register_active_link
    await persistence.register_active_link(ctx, url="https://github.com/alice/repo1")
    prof = await persistence.register_active_link(ctx, url="https://github.com/alice/repo2")
    assert set(prof.active_links.keys()) == {"github", "github_2"}

    # 2. SQL user_rules sign_off takes precedence in load_state when updated in SQL
    await UserRuleRepository(db_session).upsert_rule(
        user_id=user.id,
        workspace_id=ws.id,
        category=RuleCategory.SIGN_OFF,
        rule_value="Regards,\nAlice SQL",
    )
    hydrated, _, _ = await persistence.load_state(ctx)
    assert hydrated.sign_off == "Regards,\nAlice SQL"

    # 3. clear_fields + new sign_off in same patch does not echo stale pre-clear value
    updated, echoes, _ = await persistence.apply_patch(
        ctx,
        ProfilePatch(clear_fields=["sign_off"], sign_off="Best,\nAlice"),
    )
    assert updated.sign_off == "Best,\nAlice"
    assert any("Removed sign_off" in e.confirmation_line for e in echoes)
    assert any(e.confirmation_line == "Set sign_off: 'Best, | Alice'." for e in echoes)

    # 4. update_profile_tool rejects SSRF/invalid patches gracefully via JSON error
    tools = {
        t.name: t
        for t in build_agent_tools(
            raw_store=raw_store,
            memory_store=memory_store,
            session_provider=session_provider,
            persistence=persistence,
        )
    }
    err_payload = json.loads(
        await tools["update_profile_tool"].ainvoke(
            {"active_links": {"website": "http://169.254.169.254/latest/meta-data"}},
            config=cfg,
        )
    )
    assert err_payload["status"] == "error"

    # 5. Selective active_links deletion works
    del_payload = json.loads(
        await tools["update_profile_tool"].ainvoke(
            {"delete_active_links": ["github_2"]},
            config=cfg,
        )
    )
    assert del_payload["status"] == "updated"
    assert any("Removed active_links.github_2" in e for e in del_payload["confirmation_echoes"])

    # 6. LangMemProfileSync handles scalar clear + active_link removal
    from langchain_core.messages import HumanMessage

    await persistence.apply_patch(ctx, ProfilePatch(full_name="Alice Dev"))
    model = _ScriptedToolChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "patch_clear",
                        "name": "PatchDoc",
                        "args": {
                            "json_doc_id": "canonical",
                            "planned_edits": "Remove full_name and github link.",
                            "patches": [
                                {"op": "replace", "path": "/full_name", "value": None},
                                {"op": "remove", "path": "/active_links/github"},
                            ],
                        },
                    }
                ],
            )
        ]
    )
    sync = LangMemProfileSync(model)
    after_sync, sync_echoes, _ = await sync.extract_and_sync(
        ctx=ctx,
        messages=[HumanMessage(content="Remove my name and github link.")],
        persistence=persistence,
    )
    assert after_sync.full_name is None
    assert "github" not in after_sync.active_links
    assert any("Removed full_name" in e.confirmation_line for e in sync_echoes)
    assert any("Removed active_links.github" in e.confirmation_line for e in sync_echoes)


@pytest.mark.asyncio
async def test_query_applications_sent_at_days_back_and_search_memory_pagination(
    db_session: AsyncSession,
) -> None:
    """Verify sent_at days_back filtering and search_memory_tool >100 cards & vectors."""
    ws_repo = WorkspaceRepository(db_session)
    startup_repo = SharedStartupRepository(db_session)
    ledger_repo = ApplicationLedgerRepository(db_session)
    user, ws = await ws_repo.create_user_with_default_workspace(email="daysback@example.com")

    startup = await startup_repo.upsert_startup(
        domain="oldfollowup.dev",
        company_name="OldFollowUp 100%",
        website_url="https://oldfollowup.dev",
    )
    lead = await ledger_repo.create_lead(user_id=user.id, workspace_id=ws.id, startup_id=startup.id)
    now = datetime.now(UTC)
    # Initial email sent 45 days ago (without touching thread.created_at)
    await ledger_repo.record_sent_email(
        user_id=user.id,
        workspace_id=ws.id,
        lead_id=lead.id,
        startup_id=startup.id,
        contact_email="founder@oldfollowup.dev",
        gmail_thread_id="gt_old",
        gmail_message_id="gm_old_0",
        rfc_message_id_header="<old0@gmail.com>",
        subject="Old pitch",
        plain_body="Initial outreach",
        proof_points_used=["p1"],
        sent_at=now - timedelta(days=45),
    )
    # Should NOT appear in days_back=7 even though thread.created_at is today
    recent = await ledger_repo.query_applications_detailed(
        user_id=user.id, workspace_id=ws.id, days_back=7
    )
    assert recent == []

    # Follow-up sent 2 days ago on the same thread SHOULD appear in days_back=7
    await ledger_repo.record_sent_email(
        user_id=user.id,
        workspace_id=ws.id,
        lead_id=lead.id,
        startup_id=startup.id,
        contact_email="founder@oldfollowup.dev",
        gmail_thread_id="gt_old",
        gmail_message_id="gm_old_1",
        rfc_message_id_header="<old1@gmail.com>",
        subject="Re: Old pitch",
        plain_body="Follow-up",
        proof_points_used=["p2"],
        sent_at=now - timedelta(days=2),
    )
    recent_after_followup = await ledger_repo.query_applications_detailed(
        user_id=user.id, workspace_id=ws.id, days_back=7, company="100%"
    )
    assert len(recent_after_followup) == 1
    assert recent_after_followup[0].followup_step == 1

    # Domain match works too
    by_domain = await ledger_repo.query_applications_detailed(
        user_id=user.id, workspace_id=ws.id, company="oldfollowup.dev"
    )
    assert len(by_domain) == 1

    # Test search_memory_tool with >100 cards on non-indexed store
    raw_store = InMemoryStore()
    memory_store = TenantMemoryStore(raw_store)
    session_provider = AsyncSessionProvider(session=db_session)
    persistence = ProfilePersistenceService(
        memory_store=memory_store,
        session_provider=session_provider,
    )
    for idx in range(105):
        await memory_store.upsert_proof_card(
            user_id=str(user.id),
            card=ProofCardSchema(
                proof_id=f"card_{idx:03d}",
                source_url=f"https://example.com/{idx}",
                category=ProofCategory.PROJECT,
                headline=(
                    "Built Raft consensus engine" if idx == 104 else f"Standard Project {idx}"
                ),
                concrete_details="Details",
                tags=["raft"] if idx == 104 else ["misc"],
            ),
        )
    tools = {
        t.name: t
        for t in build_agent_tools(
            raw_store=raw_store,
            memory_store=memory_store,
            session_provider=session_provider,
            persistence=persistence,
        )
    }
    cfg = build_tenant_runnable_config(user_id=user.id, workspace_id=ws.id)
    found_105 = json.loads(
        await tools["search_memory_tool"].ainvoke(
            {"query": "Raft consensus", "limit": 3}, config=cfg
        )
    )
    assert found_105["count"] == 1
    assert found_105["proof_cards"][0]["proof_id"] == "card_104"

    # Test search_memory_tool with vector-indexed store
    def _fake_embed(texts: list[str]) -> list[list[float]]:
        return [[1.0, 0.0] if "rust" in t.lower() else [0.0, 1.0] for t in texts]

    vec_store = InMemoryStore(
        index={
            "dims": 2,
            "embed": _fake_embed,
            "fields": ["headline", "concrete_details", "tags"],
        }
    )
    vec_memory = TenantMemoryStore(vec_store)
    await vec_memory.upsert_proof_card(
        user_id=str(user.id),
        card=ProofCardSchema(
            proof_id="p_rust",
            source_url="https://github.com/u/rust-db",
            category=ProofCategory.PROJECT,
            headline="Rust HNSW Index",
            concrete_details="SIMD distance kernels",
            tags=["rust"],
        ),
    )
    await vec_memory.upsert_proof_card(
        user_id=str(user.id),
        card=ProofCardSchema(
            proof_id="p_ui",
            source_url="https://github.com/u/ui",
            category=ProofCategory.PROJECT,
            headline="React Dashboard",
            concrete_details="Charts and tables",
            tags=["react"],
        ),
    )
    vec_tools = {
        t.name: t
        for t in build_agent_tools(
            raw_store=vec_store,
            memory_store=vec_memory,
            session_provider=session_provider,
            persistence=ProfilePersistenceService(
                memory_store=vec_memory,
                session_provider=session_provider,
            ),
        )
    }
    vec_res = json.loads(
        await vec_tools["search_memory_tool"].ainvoke({"query": "rust", "limit": 1}, config=cfg)
    )
    assert vec_res["count"] == 1
    assert vec_res["proof_cards"][0]["proof_id"] == "p_rust"
    assert vec_res["proof_cards"][0]["score"] is not None


@pytest.mark.asyncio
async def test_handle_turn_unreadable_pdf_surfaces_context(db_session: AsyncSession) -> None:
    """An unreadable PDF with empty text does not collapse silently into 'Hello'."""
    ws_repo = WorkspaceRepository(db_session)
    user, ws = await ws_repo.create_user_with_default_workspace(email="pdf-fail@example.com")

    model = _ScriptedToolChatModel(
        responses=[AIMessage(content="I couldn't read that PDF—could you paste your summary?")]
    )
    agent = ConversationalMemoryAgent(
        model=model,
        raw_store=InMemoryStore(),
        session_provider=AsyncSessionProvider(session=db_session),
        checkpointer=MemorySaver(),
    )
    captured_inputs: list[str] = []
    orig_chat = agent.chat

    async def _spy_chat(**kwargs: Any) -> Any:
        captured_inputs.append(str(kwargs["text"]))
        return await orig_chat(**kwargs)

    agent.chat = _spy_chat  # type: ignore[method-assign]

    card = await agent.handle_turn(
        MergedTurn(
            tenant_id=str(user.id),
            workspace_id=str(ws.id),
            channel=ChannelType.SLACK,
            chat_id="C123",
            external_user_id="U123",
            events=[
                NormalizedInboundEvent(
                    event_id="ev_pdf_empty",
                    channel=ChannelType.SLACK,
                    tenant_id=str(user.id),
                    workspace_id=str(ws.id),
                    external_user_id="U123",
                    chat_id="C123",
                    attachments=[
                        InboundAttachment(
                            type=AttachmentType.PDF,
                            filename="scanned_resume.pdf",
                            extracted_text=None,
                        )
                    ],
                )
            ],
            combined_text="",
            has_pdf=True,
            first_received_at=datetime.now(UTC),
        )
    )
    assert "PDF" in captured_inputs[0]
    assert "paste" in card.body.lower()
