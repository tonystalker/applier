"""Integration tests for Part 7 Zero-Slop Drafter, Channel Bridge, & Durable HITL Loop."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from typing import Any

import fakeredis.aioredis
import httpx
import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable
from langchain_core.tools import BaseTool
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore
from pgvector.sqlalchemy import Vector
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

from app.adapters.registry import AdapterRegistry
from app.adapters.slack import SlackAdapter
from app.adapters.telegram import TelegramAdapter
from app.agents.conversational import ConversationalMemoryAgent
from app.agents.outreach_hitl import (
    HITLFeedbackClassifier,
    OutreachHITLService,
    ReviewSessionNotFoundError,
)
from app.agents.profile_manager import AsyncSessionProvider
from app.core.crypto import TokenCipher, generate_fernet_key
from app.db.base import Base
from app.db.repositories import (
    ApplicationLedgerRepository,
    EmailTypeRepository,
    SharedStartupRepository,
    TenantAccessError,
    UserRuleRepository,
    WorkspaceRepository,
)
from app.domain.channels import ChannelType, InboundEventKind, NormalizedInboundEvent
from app.domain.crawler import ExtractedDocument, LinkSourceKind
from app.domain.drafting import ApprovedSendPayload, HITLActionId, HITLDecisionKind
from app.domain.enums import (
    EmployeeBand,
    LeadStatus,
    ProofCategory,
    RuleCategory,
    VerificationStatus,
    WorkspaceMode,
)
from app.domain.memory import (
    EmailTypeConfig,
    ProofCardSchema,
    UserProfileSchema,
    deterministic_proof_id,
)
from app.memory.store import TenantMemoryStore
from app.services.channel_identity import InMemoryChannelIdentityStore
from app.services.debouncer import MessageIntakeService, RedisDebounceBuffer
from app.services.drafter import DuplicateOutreachError, ZeroSlopDrafterService
from app.services.hitl_router import InMemoryHITLSessionRegistry, OutreachHITLChannelBridge
from app.services.micro_audit import MicroAuditService
from app.workers.debounce_worker import DebounceWorker


@compiles(Vector, "sqlite")
def _compile_pgvector_for_sqlite(_element: object, _compiler: object, **_kw: object) -> str:
    return "TEXT"


@pytest.fixture
async def session_factory() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    yield factory
    await engine.dispose()


class _FakeCrawler:
    def __init__(self, docs_by_url: dict[str, list[ExtractedDocument]]) -> None:
        self._docs = docs_by_url
        self.calls: list[str] = []

    async def extract(
        self, url: str, *, multi_page: bool = False
    ) -> tuple[str, list[ExtractedDocument]]:
        del multi_page
        self.calls.append(url)
        return "fake", self._docs.get(url, [])


class _RecordingJSONClient:
    """Stub StructuredJSONClient capturing user prompts and returning scripted JSON responses."""

    def __init__(self, handler: Callable[[str, str, int], str]) -> None:
        self._handler = handler
        self.prompts: list[str] = []

    async def complete_json(self, *, system_prompt: str, user_prompt: str) -> str:
        idx = len(self.prompts)
        self.prompts.append(user_prompt)
        return self._handler(system_prompt, user_prompt, idx)


class _SimpleChatModel(BaseChatModel):
    responses: list[AIMessage] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "simple-test-chat"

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
        del messages, stop, run_manager, kwargs
        msg = self.responses.pop(0) if self.responses else AIMessage(content="Here is your info.")
        return ChatResult(generations=[ChatGeneration(message=msg)])

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        return self._generate(messages, stop=stop, run_manager=run_manager, **kwargs)


async def _seed_tenant_and_lead(
    session_factory: async_sessionmaker[AsyncSession],
    raw_store: InMemoryStore,
    *,
    with_company_email: bool = True,
) -> dict[str, Any]:
    provider = AsyncSessionProvider(session_factory=session_factory)
    memory = TenantMemoryStore(raw_store)

    async with provider.acquire() as session:
        ws_repo = WorkspaceRepository(session)
        rule_repo = UserRuleRepository(session)
        startup_repo = SharedStartupRepository(session)
        ledger_repo = ApplicationLedgerRepository(session)
        playbook_repo = EmailTypeRepository(session)

        await playbook_repo.ensure_system_playbooks()

        user, workspace = await ws_repo.create_user_with_default_workspace(
            email="alice@example.com",
            full_name="Alice Chen",
            mode=WorkspaceMode.JOB_HUNT,
            timezone="America/Los_Angeles",
            daily_cap=10,
        )
        await rule_repo.upsert_rule(
            user_id=user.id,
            workspace_id=workspace.id,
            category=RuleCategory.SIGN_OFF,
            rule_value="Best,\nAlice Chen",
        )
        await rule_repo.upsert_rule(
            user_id=user.id,
            workspace_id=workspace.id,
            category=RuleCategory.TONE,
            rule_value="technical, concise",
        )

        startup = await startup_repo.upsert_startup(
            domain="acmedb.dev",
            company_name="AcmeDB",
            website_url="https://acmedb.dev",
            description="Distributed Go storage engine using Raft WAL and Arrow Flight.",
            funding_summary="Raised $4M Seed",
            employee_band=EmployeeBand.BAND_1_30,
            signal_source="yc",
        )
        founder = await startup_repo.upsert_contact(
            startup_id=startup.id,
            full_name="Maya Patel",
            role_title="Co-founder & CTO",
            contact_email="maya@acmedb.dev",
            email_source="https://acmedb.dev/team",
            verification_status=VerificationStatus.VERIFIED,
        )
        company_contact = None
        if with_company_email:
            company_contact = await startup_repo.upsert_contact(
                startup_id=startup.id,
                full_name="AcmeDB Hiring",
                role_title="Careers",
                contact_email="careers@acmedb.dev",
                email_source="https://acmedb.dev/careers",
                verification_status=VerificationStatus.VERIFIED,
            )

        lead = await ledger_repo.create_lead(
            user_id=user.id,
            workspace_id=workspace.id,
            startup_id=startup.id,
            contact_id=founder.id,
            match_score=0.92,
            match_reason="Proof fit: Bitcask Go KV",
            status=LeadStatus.DRAFT_READY,
        )

    await memory.save_profile(
        user_id=str(user.id),
        workspace_id=str(workspace.id),
        profile=UserProfileSchema(
            full_name="Alice Chen",
            workspace_mode=WorkspaceMode.JOB_HUNT,
            target_roles=["Systems Engineer", "Founding Backend Engineer"],
            sign_off="Best,\nAlice Chen",
            active_email_type_slug="founder_technical_pitch",
            writing_rules={
                RuleCategory.SIGN_OFF: "Best,\nAlice Chen",
                RuleCategory.TONE: "technical, concise",
            },
        ),
    )

    go_card = ProofCardSchema(
        proof_id=deterministic_proof_id(
            "https://github.com/alice/bitcask-go", "Built Bitcask KV in Go"
        ),
        source_url="https://github.com/alice/bitcask-go",
        category=ProofCategory.PROJECT,
        headline="Built a Bitcask key-value storage engine in Go",
        concrete_details="Raft WAL compaction, zero-copy reads, cut p99 latency by 42%",
        tags=["go", "storage", "raft", "wal", "distributed"],
    )
    flight_card = ProofCardSchema(
        proof_id=deterministic_proof_id("https://alice.dev/arrow-bench", "Arrow Flight gRPC proxy"),
        source_url="https://alice.dev/arrow-bench",
        category=ProofCategory.METRIC,
        headline="Shipped Arrow Flight gRPC ingestion proxy handling 120k rows/sec",
        concrete_details="Streaming Go gRPC worker with bounded memory buffers",
        tags=["go", "arrow", "grpc", "ingestion"],
    )
    css_card = ProofCardSchema(
        proof_id=deterministic_proof_id("https://alice.dev/css-grid", "Built CSS design tokens"),
        source_url="https://alice.dev/css-grid",
        category=ProofCategory.PROJECT,
        headline="Created accessible Tailwind component theme",
        concrete_details="WCAG AA color contrast tokens for marketing landing pages",
        tags=["css", "tailwind", "design"],
    )
    for card in (go_card, flight_card, css_card):
        await memory.upsert_proof_card(user_id=str(user.id), card=card)

    return {
        "provider": provider,
        "memory": memory,
        "user": user,
        "workspace": workspace,
        "startup": startup,
        "founder": founder,
        "company_contact": company_contact,
        "lead": lead,
        "go_card": go_card,
        "flight_card": flight_card,
    }


@pytest.mark.asyncio
async def test_drafter_enforces_top2_proofs_clean_plain_body_programmatic_signoff_and_no_duplicates(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    raw_store = InMemoryStore()
    seeded = await _seed_tenant_and_lead(session_factory, raw_store)
    provider: AsyncSessionProvider = seeded["provider"]
    memory: TenantMemoryStore = seeded["memory"]
    user = seeded["user"]
    workspace = seeded["workspace"]
    startup = seeded["startup"]
    founder = seeded["founder"]
    lead = seeded["lead"]
    go_card: ProofCardSchema = seeded["go_card"]
    flight_card: ProofCardSchema = seeded["flight_card"]

    crawler = _FakeCrawler(
        {
            "https://acmedb.dev": [
                ExtractedDocument(
                    source_url="https://acmedb.dev",
                    requested_url="https://acmedb.dev",
                    extractor_name="jina_reader",
                    source_kind=LinkSourceKind.WEB_PAGE,
                    title="AcmeDB",
                    markdown_content=(
                        "# AcmeDB\nDistributed Go Raft WAL and Arrow Flight ingestion."
                    ),
                )
            ]
        }
    )
    hook_llm = _RecordingJSONClient(
        lambda _s, _u, _i: json.dumps(
            {
                "source_url": "https://acmedb.dev",
                "observation": "Raft WAL compaction paired with Arrow Flight ingestion",
                "hook_sentence": (
                    "Noticed AcmeDB pairs Raft WAL compaction with Arrow Flight ingestion."
                ),
                "evidence_excerpt": "Distributed Go Raft WAL and Arrow Flight ingestion.",
            }
        )
    )
    # Intentionally emit HTML highlight tags, markdown, and an accidental closing.
    drafter_llm = _RecordingJSONClient(
        lambda _s, _u, _i: json.dumps(
            {
                "subject": "<b>AcmeDB</b> Raft WAL &amp; Go storage",
                "plain_body": (
                    "Hi Maya,\n\n"
                    "Noticed <b><u>AcmeDB pairs Raft WAL compaction with "
                    "Arrow Flight ingestion</u></b>.\n\n"
                    f"I **cut p99 latency by 42%** in Go ({go_card.source_url}) and shipped "
                    f"Arrow Flight streaming ({flight_card.source_url}).\n\n"
                    "Open to a 10-min chat this week?\n\n"
                    "Best,\nAlice"
                ),
                "highlighted_phrases": [
                    "<b>AcmeDB pairs Raft WAL compaction with Arrow Flight ingestion</b>",
                    "cut p99 latency by 42%",
                    "nonexistent phrase",
                ],
                "proof_ids_used": [go_card.proof_id, flight_card.proof_id],
            }
        )
    )

    drafter = ZeroSlopDrafterService(
        session_provider=provider,
        memory_store=memory,
        micro_audit=MicroAuditService(crawler=crawler, llm_client=hook_llm),  # type: ignore[arg-type]
        llm_client=drafter_llm,
    )

    draft = await drafter.draft_for_lead(
        user_id=user.id,
        workspace_id=workspace.id,
        lead_id=lead.id,
    )

    # Top-2 relevant proof cards selected with exact source URLs
    assert draft.proof_ids_used == [go_card.proof_id, flight_card.proof_id]
    assert draft.proof_source_urls == [go_card.source_url, flight_card.source_url]

    # Zero HTML or Markdown leakage in subject or plain_body
    assert "<b>" not in draft.subject
    assert "&amp;" not in draft.subject
    assert "<b>" not in draft.plain_body
    assert "<u>" not in draft.plain_body
    assert "**" not in draft.plain_body

    # Accidental LLM closing stripped; saved sign-off appended once deterministically
    assert draft.plain_body.count("Best,") == 1
    assert draft.plain_body.endswith("Best,\nAlice Chen")

    # Highlights cleaned and verified against final plain_body
    assert (
        "AcmeDB pairs Raft WAL compaction with Arrow Flight ingestion" in draft.highlighted_phrases
    )
    assert "cut p99 latency by 42%" in draft.highlighted_phrases
    assert "nonexistent phrase" not in draft.highlighted_phrases

    # Layer 3 Duplicate Check: once an EmailThread exists for this startup, drafting MUST block
    async with provider.acquire() as session:
        await ApplicationLedgerRepository(session).record_sent_email(
            user_id=user.id,
            workspace_id=workspace.id,
            lead_id=lead.id,
            startup_id=startup.id,
            contact_email=founder.contact_email,
            gmail_thread_id="gm_thread_1",
            gmail_message_id="gm_msg_1",
            rfc_message_id_header="<msg1@mail.gmail.com>",
            subject=draft.subject,
            plain_body=draft.plain_body,
            proof_points_used=draft.proof_ids_used,
        )

    with pytest.raises(DuplicateOutreachError):
        await drafter.draft_for_lead(
            user_id=user.id,
            workspace_id=workspace.id,
            lead_id=lead.id,
        )


@pytest.mark.asyncio
async def test_hitl_graph_pause_resume_across_simulated_restarts_and_rule_vs_edit_routing(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    raw_store = InMemoryStore()
    checkpointer = MemorySaver()
    seeded = await _seed_tenant_and_lead(session_factory, raw_store)
    provider: AsyncSessionProvider = seeded["provider"]
    memory: TenantMemoryStore = seeded["memory"]
    user = seeded["user"]
    workspace = seeded["workspace"]
    lead = seeded["lead"]
    go_card: ProofCardSchema = seeded["go_card"]

    crawler = _FakeCrawler(
        {
            "https://acmedb.dev": [
                ExtractedDocument(
                    source_url="https://acmedb.dev",
                    requested_url="https://acmedb.dev",
                    extractor_name="jina_reader",
                    source_kind=LinkSourceKind.WEB_PAGE,
                    title="AcmeDB",
                    markdown_content=(
                        "# AcmeDB\nDistributed Go Raft WAL and Arrow Flight ingestion."
                    ),
                )
            ]
        }
    )

    drafter_calls: list[str] = []
    dispatched_sends: list[ApprovedSendPayload] = []

    def _build_hitl_service() -> OutreachHITLService:
        """Construct a fresh service instance sharing only DB, store, and checkpointer."""

        def _draft_handler(_sys: str, user_prompt: str, _idx: int) -> str:
            drafter_calls.append(user_prompt)
            is_short = "Active Playbook (short_audit" in user_prompt
            has_go_edit = "mention my Go project" in user_prompt
            has_excl = "never say hope you're well" in user_prompt

            parts = [
                "Hi Maya,",
                "Noticed AcmeDB uses Raft WAL compaction with Arrow Flight.",
            ]
            if has_go_edit:
                parts.append(f"Built Bitcask KV in Go ({go_card.source_url}).")
            else:
                parts.append(f"Shipped Go storage benchmarks ({go_card.source_url}).")
            if has_excl:
                parts.append("Zero fluff — happy to share benchmarks.")
            if not is_short:
                parts.append("Open to a 10-min chat this week?")

            return json.dumps(
                {
                    "subject": "AcmeDB Raft WAL + Go storage",
                    "plain_body": "\n\n".join(parts),
                    "highlighted_phrases": [
                        "Raft WAL compaction with Arrow Flight",
                        go_card.source_url,
                    ],
                    "proof_ids_used": [go_card.proof_id],
                }
            )

        drafter_llm = _RecordingJSONClient(_draft_handler)
        drafter = ZeroSlopDrafterService(
            session_provider=provider,
            memory_store=memory,
            micro_audit=MicroAuditService(crawler=crawler, llm_client=None),
            llm_client=drafter_llm,
        )

        async def _on_send(payload: ApprovedSendPayload) -> None:
            dispatched_sends.append(payload)

        return OutreachHITLService(
            drafter=drafter,
            raw_store=raw_store,
            session_provider=provider,
            checkpointer=checkpointer,
            classifier=HITLFeedbackClassifier(),
            send_dispatcher=_on_send,
        )

    # 1. Start review -> pauses at review_interrupt_node on thread_id = f"lead_{lead.id}"
    svc_boot1 = _build_hitl_service()
    start_outcome = await svc_boot1.start_review(
        user_id=user.id,
        workspace_id=workspace.id,
        lead_id=lead.id,
        channel=ChannelType.SLACK,
        chat_id="C_ALICE",
    )
    assert start_outcome.thread_id == f"lead_{lead.id}"
    assert start_outcome.status == "AWAITING_REVIEW"
    assert start_outcome.draft is not None
    assert start_outcome.draft.email_type_slug == "founder_technical_pitch"
    assert start_outcome.preview_card is not None
    assert len(drafter_calls) == 1
    assert len(crawler.calls) >= 1
    crawler_count_after_start = len(crawler.calls)

    # 2. Simulate process restart #1: ONE-OFF EDIT ("shorter and mention my Go project")
    svc_boot2 = _build_hitl_service()
    edit_outcome = await svc_boot2.resume_review(
        user_id=user.id,
        workspace_id=workspace.id,
        lead_id=lead.id,
        decision="shorter and mention my Go project",
    )
    assert edit_outcome.status == "AWAITING_REVIEW"
    assert edit_outcome.last_intent == HITLDecisionKind.EDIT_ONE_OFF
    assert edit_outcome.draft is not None
    assert "Built Bitcask KV in Go" in edit_outcome.draft.plain_body
    # Cached hook reused -> no redundant website crawl on revision!
    assert len(crawler.calls) == crawler_count_after_start
    # Verify one-off edit did NOT mutate global user_rules
    async with provider.acquire() as session:
        rules_after_one_off = await UserRuleRepository(session).get_rules(
            user_id=user.id, workspace_id=workspace.id
        )
    assert RuleCategory.EXCLUSIONS not in rules_after_one_off

    # 3. Simulate process restart #2: SAVE GLOBAL RULE ("never say hope you're well")
    svc_boot3 = _build_hitl_service()
    rule_outcome = await svc_boot3.resume_review(
        user_id=user.id,
        workspace_id=workspace.id,
        lead_id=lead.id,
        decision="never say hope you're well",
    )
    assert rule_outcome.status == "AWAITING_REVIEW"
    assert rule_outcome.last_intent == HITLDecisionKind.SAVE_GLOBAL_RULE
    assert rule_outcome.confirmation_echoes
    assert "exclusions rule" in rule_outcome.confirmation_echoes[0].lower()
    assert rule_outcome.draft is not None
    assert "Zero fluff" in rule_outcome.draft.plain_body

    async with provider.acquire() as session:
        rules_after_global = await UserRuleRepository(session).get_rules(
            user_id=user.id, workspace_id=workspace.id
        )
    assert rules_after_global[RuleCategory.EXCLUSIONS] == "never say hope you're well"

    # 4. Simulate process restart #3: SWITCH EMAIL TYPE ("Switch to Short Audit")
    svc_boot4 = _build_hitl_service()
    pb_outcome = await svc_boot4.resume_review(
        user_id=user.id,
        workspace_id=workspace.id,
        lead_id=lead.id,
        decision="Switch to Short Audit for this one",
    )
    assert pb_outcome.status == "AWAITING_REVIEW"
    assert pb_outcome.last_intent == HITLDecisionKind.SWITCH_EMAIL_TYPE
    assert pb_outcome.draft is not None
    assert pb_outcome.draft.email_type_slug == "short_audit"
    assert "Open to a 10-min chat this week?" not in pb_outcome.draft.plain_body

    # 5. Simulate process restart #4: TOGGLE RESUME ("attach resume") -> skips drafter LLM!
    calls_before_toggle = len(drafter_calls)
    svc_boot5 = _build_hitl_service()
    toggle_outcome = await svc_boot5.resume_review(
        user_id=user.id,
        workspace_id=workspace.id,
        lead_id=lead.id,
        decision="attach resume",
    )
    assert toggle_outcome.status == "AWAITING_REVIEW"
    assert toggle_outcome.last_intent == HITLDecisionKind.TOGGLE_RESUME
    assert toggle_outcome.draft is not None
    assert toggle_outcome.draft.attach_resume_pdf is True
    assert len(drafter_calls) == calls_before_toggle

    # 6. Simulate process restart #5: SEND FOUNDER ("send it") -> dispatch_send_node -> END
    svc_boot6 = _build_hitl_service()
    send_outcome = await svc_boot6.resume_review(
        user_id=user.id,
        workspace_id=workspace.id,
        lead_id=lead.id,
        decision="send it",
    )
    assert send_outcome.status == "APPROVED_FOR_SEND"
    assert send_outcome.approved_send is not None
    assert send_outcome.approved_send.recipient_email == "maya@acmedb.dev"
    assert send_outcome.approved_send.target_kind == "founder"
    assert send_outcome.approved_send.attach_resume_pdf is True
    assert send_outcome.approved_send.email_type_slug == "short_audit"
    assert send_outcome.approved_send.plain_body.endswith("Best,\nAlice Chen")
    assert "<b>" not in send_outcome.approved_send.plain_body
    assert len(dispatched_sends) == 1


@pytest.mark.asyncio
async def test_send_company_fallback_missing_company_guard_and_skip_lead(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    raw_store = InMemoryStore()
    checkpointer = MemorySaver()
    seeded = await _seed_tenant_and_lead(session_factory, raw_store, with_company_email=False)
    provider: AsyncSessionProvider = seeded["provider"]
    memory: TenantMemoryStore = seeded["memory"]
    user = seeded["user"]
    workspace = seeded["workspace"]
    lead = seeded["lead"]

    drafter = ZeroSlopDrafterService(
        session_provider=provider,
        memory_store=memory,
        micro_audit=MicroAuditService(crawler=_FakeCrawler({}), llm_client=None),  # type: ignore[arg-type]
        llm_client=None,
    )
    svc = OutreachHITLService(
        drafter=drafter,
        raw_store=raw_store,
        session_provider=provider,
        checkpointer=checkpointer,
    )

    await svc.start_review(
        user_id=user.id,
        workspace_id=workspace.id,
        lead_id=lead.id,
        channel=ChannelType.TELEGRAM,
        chat_id="999",
    )

    # Request SEND_COMPANY when no company_email exists -> stays paused with clear notice!
    co_attempt = await svc.resume_review(
        user_id=user.id,
        workspace_id=workspace.id,
        lead_id=lead.id,
        decision="send to company email",
    )
    assert co_attempt.status == "AWAITING_REVIEW"
    assert co_attempt.preview_card is not None
    assert "No verified company fallback email" in (co_attempt.preview_card.footer or "")

    # Skip lead -> updates Lead.status = SKIPPED in PostgreSQL/SQLite
    skip_outcome = await svc.resume_review(
        user_id=user.id,
        workspace_id=workspace.id,
        lead_id=lead.id,
        decision="skip",
    )
    assert skip_outcome.status == "SKIPPED"
    async with provider.acquire() as session:
        refreshed = await ApplicationLedgerRepository(session).get_lead(
            user_id=user.id,
            workspace_id=workspace.id,
            lead_id=lead.id,
        )
    assert refreshed is not None
    assert refreshed.status == LeadStatus.SKIPPED.value


@pytest.mark.asyncio
async def test_cross_tenant_isolation_and_channel_bridge_with_slack_telegram_and_debounce(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    raw_store = InMemoryStore()
    checkpointer = MemorySaver()
    seeded = await _seed_tenant_and_lead(session_factory, raw_store, with_company_email=True)
    provider: AsyncSessionProvider = seeded["provider"]
    memory: TenantMemoryStore = seeded["memory"]
    user_a = seeded["user"]
    ws_a = seeded["workspace"]
    lead_a = seeded["lead"]

    # Create Tenant B + custom workspace playbook for Tenant A
    async with provider.acquire() as session:
        ws_repo = WorkspaceRepository(session)
        user_b, ws_b = await ws_repo.create_user_with_default_workspace(
            email="bob@example.com",
            full_name="Bob",
        )
        await EmailTypeRepository(session).upsert_workspace_playbook(
            user_id=user_a.id,
            workspace_id=ws_a.id,
            config=EmailTypeConfig(
                slug="custom_founder_note",
                name="Custom Founder Note",
                max_words=90,
                tone="punchy",
                structure=["hook", "proof"],
                highlight_targets=["hook"],
            ),
        )

    drafter = ZeroSlopDrafterService(
        session_provider=provider,
        memory_store=memory,
        micro_audit=MicroAuditService(crawler=_FakeCrawler({}), llm_client=None),  # type: ignore[arg-type]
        llm_client=None,
    )
    dispatched: list[ApprovedSendPayload] = []

    async def _on_send(payload: ApprovedSendPayload) -> None:
        dispatched.append(payload)

    hitl_svc = OutreachHITLService(
        drafter=drafter,
        raw_store=raw_store,
        session_provider=provider,
        checkpointer=checkpointer,
        send_dispatcher=_on_send,
    )

    # Tenant B cannot start Tenant A's lead review
    with pytest.raises(TenantAccessError):
        await hitl_svc.start_review(
            user_id=user_b.id,
            workspace_id=ws_b.id,
            lead_id=lead_a.id,
            channel=ChannelType.TELEGRAM,
            chat_id="888",
        )

    # End-to-end channel bridge with Telegram + DebounceWorker + Conversational fallback
    sent_tg_payloads: list[tuple[str, dict[str, Any]]] = []

    def _tg_transport(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        body = json.loads(request.content.decode("utf-8"))
        sent_tg_payloads.append((url.rsplit("/", 1)[-1], body))
        return httpx.Response(
            200,
            json={
                "ok": True,
                "result": {
                    "message_id": body.get("message_id") or 701,
                    "chat": {"id": 999},
                },
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_tg_transport)) as http_client:
        tg_adapter = TelegramAdapter(
            bot_token="tg_tok",
            webhook_secret="tg_sec",
            http_client=http_client,
        )
        slack_adapter = SlackAdapter(signing_secret="slack_sec", http_client=http_client)
        adapters = AdapterRegistry()
        adapters.register(tg_adapter)
        adapters.register(slack_adapter)

        conv_agent = ConversationalMemoryAgent(
            model=_SimpleChatModel(
                responses=[
                    AIMessage(content="You have emailed 0 startups."),
                    AIMessage(content="No, you have not emailed AcmeDB yet."),
                ]
            ),
            raw_store=raw_store,
            session_provider=provider,
            checkpointer=checkpointer,
        )
        registry = InMemoryHITLSessionRegistry()
        bridge = OutreachHITLChannelBridge(
            hitl_service=hitl_svc,
            session_registry=registry,
            session_provider=provider,
            adapters=adapters,
            identity_store=InMemoryChannelIdentityStore(TokenCipher([generate_fernet_key()])),
            conversational_agent=conv_agent,
        )

        # 1. Present lead card on Telegram
        await bridge.present_lead_for_review(
            user_id=user_a.id,
            workspace_id=ws_a.id,
            lead_id=lead_a.id,
            channel=ChannelType.TELEGRAM,
            chat_id="999",
        )
        assert sent_tg_payloads[0][0] == "sendMessage"
        assert "<b><u>" in sent_tg_payloads[0][1]["text"]

        # 2. Button tap (TOGGLE_RESUME) edits the Telegram message in-place via editMessageText
        fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        now_ms = 1_700_000_000_000
        debouncer = RedisDebounceBuffer(fake_redis, window_seconds=4.0, clock_ms=lambda: now_ms)
        from app.services.pdf_parser import PDFParserService
        from app.services.stt import GroqWhisperSTTService

        intake = MessageIntakeService(
            debouncer=debouncer,
            adapters=adapters,
            stt_service=GroqWhisperSTTService(api_key=None),
            pdf_parser=PDFParserService(),
            action_handler=bridge.handle_button_action,
        )
        btn_event = NormalizedInboundEvent(
            event_id=f"act_{uuid.uuid4()}",
            channel=ChannelType.TELEGRAM,
            tenant_id=str(user_a.id),
            workspace_id=str(ws_a.id),
            external_user_id="999",
            chat_id="999",
            message_id="701",
            kind=InboundEventKind.BUTTON_ACTION,
            action_id=HITLActionId.TOGGLE_RESUME.value,
            action_value=str(lead_a.id),
        )
        btn_outcome = await intake.ingest(btn_event)
        assert btn_outcome.status == "action_handled"
        assert sent_tg_payloads[-1][0] == "editMessageText"
        assert sent_tg_payloads[-1][1]["message_id"] == 701

        # 3. General conversational query falls through to ConversationalMemoryAgent
        worker = DebounceWorker(
            debouncer=debouncer, adapters=adapters, turn_handler=bridge.handle_turn
        )
        await debouncer.push_event(
            NormalizedInboundEvent(
                event_id="msg_q",
                channel=ChannelType.TELEGRAM,
                tenant_id=str(user_a.id),
                workspace_id=str(ws_a.id),
                external_user_id="999",
                chat_id="999",
                text="which startups did I email?",
            )
        )
        now_ms += 5000
        assert await worker.run_once() == 1
        assert "0 startups" in sent_tg_payloads[-1][1]["text"]

        # 4. General conversational query ("did I email ...") also falls through to agent
        await debouncer.push_event(
            NormalizedInboundEvent(
                event_id="msg_q2",
                channel=ChannelType.TELEGRAM,
                tenant_id=str(user_a.id),
                workspace_id=str(ws_a.id),
                external_user_id="999",
                chat_id="999",
                text="did I email AcmeDB yet?",
            )
        )
        now_ms += 5000
        assert await worker.run_once() == 1
        assert "not emailed AcmeDB" in sent_tg_payloads[-1][1]["text"]

        # 5. Malformed button action_value safely no-ops instead of crashing
        bad_btn_outcome = await intake.ingest(
            NormalizedInboundEvent(
                event_id=f"act_{uuid.uuid4()}",
                channel=ChannelType.TELEGRAM,
                tenant_id=str(user_a.id),
                workspace_id=str(ws_a.id),
                external_user_id="999",
                chat_id="999",
                message_id="701",
                kind=InboundEventKind.BUTTON_ACTION,
                action_id=HITLActionId.SEND_FOUNDER.value,
                action_value="not-a-uuid",
            )
        )
        assert bad_btn_outcome.status == "action_handled"

        # 6. Voice/text approval ("send to company") routes to active HITL review
        await debouncer.push_event(
            NormalizedInboundEvent(
                event_id="msg_send_co",
                channel=ChannelType.TELEGRAM,
                tenant_id=str(user_a.id),
                workspace_id=str(ws_a.id),
                external_user_id="999",
                chat_id="999",
                text="send to company email",
            )
        )
        now_ms += 5000
        assert await worker.run_once() == 1
        assert len(dispatched) == 1
        assert dispatched[0].recipient_email == "careers@acmedb.dev"
        assert dispatched[0].target_kind == "company"
        assert await registry.get_active(str(user_a.id), "999") is None

        # 7. Duplicate button click after terminal approval does not re-dispatch or re-edit
        dup_btn = await intake.ingest(
            NormalizedInboundEvent(
                event_id=f"act_{uuid.uuid4()}",
                channel=ChannelType.TELEGRAM,
                tenant_id=str(user_a.id),
                workspace_id=str(ws_a.id),
                external_user_id="999",
                chat_id="999",
                message_id="701",
                kind=InboundEventKind.BUTTON_ACTION,
                action_id=HITLActionId.SEND_FOUNDER.value,
                action_value=str(lead_a.id),
            )
        )
        assert dup_btn.status == "action_handled"
        assert len(dispatched) == 1


@pytest.mark.asyncio
async def test_hitl_resume_tenant_isolation_never_started_and_bounced_contact_fallback(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    raw_store = InMemoryStore()
    checkpointer = MemorySaver()
    seeded = await _seed_tenant_and_lead(session_factory, raw_store, with_company_email=True)
    provider: AsyncSessionProvider = seeded["provider"]
    memory: TenantMemoryStore = seeded["memory"]
    user_a = seeded["user"]
    ws_a = seeded["workspace"]
    founder = seeded["founder"]
    lead_a = seeded["lead"]

    async with provider.acquire() as session:
        user_b, ws_b = await WorkspaceRepository(session).create_user_with_default_workspace(
            email="eve@example.com",
            full_name="Eve",
        )

    # LLM returns empty-after-sanitization HTML body -> must fall back instead of ValidationError
    bad_llm = _RecordingJSONClient(
        lambda _s, _u, _i: json.dumps(
            {
                "subject": "Congrats on your launch!",
                "plain_body": "<p>Hi</p>\n\nBest,\nAlice",
                "highlighted_phrases": [],
                "proof_ids_used": [],
            }
        )
    )
    drafter = ZeroSlopDrafterService(
        session_provider=provider,
        memory_store=memory,
        micro_audit=MicroAuditService(crawler=_FakeCrawler({}), llm_client=None),  # type: ignore[arg-type]
        llm_client=bad_llm,
    )
    dispatched: list[ApprovedSendPayload] = []

    async def _on_send(payload: ApprovedSendPayload) -> None:
        dispatched.append(payload)

    hitl = OutreachHITLService(
        drafter=drafter,
        raw_store=raw_store,
        session_provider=provider,
        checkpointer=checkpointer,
        send_dispatcher=_on_send,
    )

    # 1. Resuming a never-started lead raises ReviewSessionNotFoundError (not KeyError)
    with pytest.raises(ReviewSessionNotFoundError):
        await hitl.resume_review(
            user_id=user_a.id,
            workspace_id=ws_a.id,
            lead_id=uuid.uuid4(),
            decision="send it",
        )

    # 2. If lead.contact_id becomes bounced, get_lead_with_context falls back to valid contact
    async with provider.acquire() as session:
        await SharedStartupRepository(session).mark_contact_bounced(founder.contact_email)

    outcome = await hitl.start_review(
        user_id=user_a.id,
        workspace_id=ws_a.id,
        lead_id=lead_a.id,
        channel=ChannelType.SLACK,
        chat_id="C_ALICE",
    )
    assert outcome.draft is not None
    assert outcome.draft.recipient_email == "careers@acmedb.dev"
    assert "Congrats on your launch" not in outcome.draft.subject

    # 3. Cross-tenant resume_review & set_preview_message_id MUST raise TenantAccessError
    with pytest.raises(TenantAccessError):
        await hitl.set_preview_message_id(
            user_id=user_b.id,
            workspace_id=ws_b.id,
            lead_id=lead_a.id,
            message_id="999",
        )
    with pytest.raises(TenantAccessError):
        await hitl.resume_review(
            user_id=user_b.id,
            workspace_id=ws_b.id,
            lead_id=lead_a.id,
            decision="send it",
        )
    assert len(dispatched) == 0

    # 4. Legitimate tenant sends once; subsequent resume_review is idempotent & does not re-dispatch
    approved = await hitl.resume_review(
        user_id=user_a.id,
        workspace_id=ws_a.id,
        lead_id=lead_a.id,
        decision="send it",
    )
    assert approved.status == "APPROVED_FOR_SEND"
    assert approved.already_terminal is False
    assert len(dispatched) == 1

    re_resumed = await hitl.resume_review(
        user_id=user_a.id,
        workspace_id=ws_a.id,
        lead_id=lead_a.id,
        decision="skip",
    )
    assert re_resumed.status == "APPROVED_FOR_SEND"
    assert re_resumed.already_terminal is True
    assert len(dispatched) == 1
