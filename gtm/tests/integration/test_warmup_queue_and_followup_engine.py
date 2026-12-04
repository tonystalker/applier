"""Integration tests for Part 8 Warm-Up Dispatcher, Jittered Queue & 3/4/5-Day Follow-Ups."""

from __future__ import annotations

import asyncio
import base64
import email
import json
import random
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import fakeredis.aioredis
import httpx
import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore
from pgvector.sqlalchemy import Vector
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

from app.adapters.registry import AdapterRegistry
from app.adapters.telegram import TelegramAdapter
from app.agents.context import build_tenant_runnable_config
from app.agents.outreach_hitl import HITLFeedbackClassifier, OutreachHITLService
from app.agents.profile_manager import AsyncSessionProvider, ProfilePersistenceService
from app.agents.tools import build_agent_tools
from app.core.crypto import TokenCipher, generate_fernet_key
from app.db.base import Base
from app.db.models import EmailThread, Lead, SentEmail
from app.db.repositories import (
    ApplicationLedgerRepository,
    EmailTypeRepository,
    OAuthCredentialRepository,
    SharedStartupRepository,
    UserRuleRepository,
    WorkspaceRepository,
)
from app.domain.channels import (
    AttachmentType,
    ChannelType,
    InboundAttachment,
    InboundEventKind,
    NormalizedInboundEvent,
)
from app.domain.crawler import ExtractedDocument, LinkSourceKind
from app.domain.drafting import ApprovedSendPayload
from app.domain.email_dispatch import FollowUpActionId
from app.domain.enums import (
    EmailThreadStatus,
    EmployeeBand,
    LeadStatus,
    OAuthProvider,
    PlanTier,
    ProofCategory,
    RuleCategory,
    VerificationStatus,
    WorkspaceMode,
)
from app.domain.memory import ProofCardSchema, UserProfileSchema, deterministic_proof_id
from app.memory.store import TenantMemoryStore
from app.services.channel_identity import InMemoryChannelIdentityStore, PreferredChat
from app.services.debouncer import MessageIntakeService, RedisDebounceBuffer
from app.services.drafter import ZeroSlopDrafterService
from app.services.followup_engine import FollowUpApprovalHandler, FollowUpEngineService
from app.services.gmail_oauth import GoogleOAuthService
from app.services.gmail_sender import GmailAPIClient, GmailCredentialsMissingError
from app.services.hitl_router import InMemoryHITLSessionRegistry, OutreachHITLChannelBridge
from app.services.micro_audit import MicroAuditService
from app.services.pdf_parser import PDFParserService
from app.services.send_queue import JitteredSendQueueService, WarmupRateLimiter
from app.services.stt import GroqWhisperSTTService
from app.workers.followup_worker import FollowUpWorker
from app.workers.send_queue_worker import SendQueueWorker
from tests.unit.test_stt_and_pdf import build_minimal_pdf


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
    async def extract(
        self, url: str, *, multi_page: bool = False
    ) -> tuple[str, list[ExtractedDocument]]:
        del multi_page
        return "fake", [
            ExtractedDocument(
                source_url=url,
                requested_url=url,
                extractor_name="jina_reader",
                source_kind=LinkSourceKind.WEB_PAGE,
                title="Startup",
                markdown_content="# Startup\nBuilt distributed systems and streaming pipelines.",
            )
        ]


class _FakeGmailHarness:
    """In-memory mock Gmail HTTP server capturing sent MIME messages & returning thread/msg IDs."""

    def __init__(self) -> None:
        self.sent_requests: list[dict[str, Any]] = []
        self.parsed_mimes: list[email.message.Message] = []
        self._msg_counter = 0

    def transport(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/users/me/messages/send"):
            self._msg_counter += 1
            body = json.loads(request.content.decode("utf-8"))
            raw_bytes = base64.urlsafe_b64decode(body["raw"].encode("ascii"))
            mime_msg = email.message_from_bytes(raw_bytes)
            self.sent_requests.append(body)
            self.parsed_mimes.append(mime_msg)
            msg_id = f"gm_msg_{self._msg_counter}"
            thread_id = body.get("threadId") or f"gm_thread_{self._msg_counter}"
            return httpx.Response(
                200,
                json={"id": msg_id, "threadId": thread_id, "labelIds": ["SENT"]},
            )
        if "/users/me/messages/gm_msg_" in url:
            idx = url.rsplit("gm_msg_", 1)[-1].split("?", 1)[0]
            return httpx.Response(
                200,
                json={
                    "id": f"gm_msg_{idx}",
                    "payload": {
                        "headers": [
                            {"name": "Message-ID", "value": f"<rfc_msg_{idx}@mail.gmail.com>"}
                        ]
                    },
                },
            )
        return httpx.Response(404)


class _MutableClock:
    def __init__(self, initial: datetime) -> None:
        self.now = initial

    def __call__(self) -> datetime:
        return self.now


async def _seed_workspace_with_leads(
    session_factory: async_sessionmaker[AsyncSession],
    raw_store: InMemoryStore,
    cipher: TokenCipher,
    *,
    num_leads: int = 5,
    plan_tier: PlanTier = PlanTier.JOB_PRO,
    followup_auto_send: bool = True,
) -> dict[str, Any]:
    provider = AsyncSessionProvider(session_factory=session_factory)
    memory = TenantMemoryStore(raw_store)

    async with provider.acquire() as session:
        ws_repo = WorkspaceRepository(session)
        rule_repo = UserRuleRepository(session)
        startup_repo = SharedStartupRepository(session)
        ledger_repo = ApplicationLedgerRepository(session)
        await EmailTypeRepository(session).ensure_system_playbooks()

        user, workspace = await ws_repo.create_user_with_default_workspace(
            email="alice@example.com",
            full_name="Alice Chen",
            plan_tier=plan_tier,
            mode=WorkspaceMode.JOB_HUNT,
            timezone="UTC",
            daily_cap=20,
        )
        await rule_repo.upsert_rule(
            user_id=user.id,
            workspace_id=workspace.id,
            category=RuleCategory.SIGN_OFF,
            rule_value="Best,\nAlice Chen",
        )
        await OAuthCredentialRepository(session, cipher).upsert_credential(
            user_id=user.id,
            provider=OAuthProvider.GOOGLE_GMAIL,
            account_email="alice@gmail.com",
            refresh_token="ref-tok",
            access_token="acc-tok",
            scopes=["https://www.googleapis.com/auth/gmail.send"],
            token_expires_at=datetime(2030, 1, 1, tzinfo=UTC),
        )

        leads: list[Lead] = []
        for idx in range(num_leads):
            startup = await startup_repo.upsert_startup(
                domain=f"startup{idx}.dev",
                company_name=f"Startup{idx}",
                website_url=f"https://startup{idx}.dev",
                description="Distributed Go storage and streaming SQL pipelines.",
                employee_band=EmployeeBand.BAND_1_30,
            )
            contact = await startup_repo.upsert_contact(
                startup_id=startup.id,
                full_name=f"Founder {idx}",
                role_title="CTO",
                contact_email=f"founder{idx}@startup{idx}.dev",
                email_source=f"https://startup{idx}.dev/team",
                verification_status=VerificationStatus.VERIFIED,
            )
            lead = await ledger_repo.create_lead(
                user_id=user.id,
                workspace_id=workspace.id,
                startup_id=startup.id,
                contact_id=contact.id,
                match_score=0.9,
                match_reason="Strong Go systems fit",
                status=LeadStatus.DRAFT_READY,
            )
            leads.append(lead)

    await memory.save_profile(
        user_id=str(user.id),
        workspace_id=str(workspace.id),
        profile=UserProfileSchema(
            full_name="Alice Chen",
            workspace_mode=WorkspaceMode.JOB_HUNT,
            target_roles=["Systems Engineer"],
            sign_off="Best,\nAlice Chen",
            followup_auto_send=followup_auto_send,
            writing_rules={RuleCategory.SIGN_OFF: "Best,\nAlice Chen"},
        ),
    )

    cards = [
        ProofCardSchema(
            proof_id=deterministic_proof_id(f"https://github.com/alice/proj{i}", f"Project {i}"),
            source_url=f"https://github.com/alice/proj{i}",
            category=ProofCategory.PROJECT,
            headline=f"Built distributed Go storage engine v{i}",
            concrete_details=f"Cut p99 latency by {30 + i}% using Raft WAL and Arrow Flight",
            tags=["go", "storage", "distributed", "raft", "arrow"],
        )
        for i in range(4)
    ]
    for card in cards:
        await memory.upsert_proof_card(user_id=str(user.id), card=card)

    resume_bytes = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF"
    await memory.save_resume_pdf(
        user_id=str(user.id),
        workspace_id=str(workspace.id),
        filename="Alice_Chen_Resume.pdf",
        pdf_bytes=resume_bytes,
    )

    return {
        "provider": provider,
        "memory": memory,
        "user": user,
        "workspace": workspace,
        "leads": leads,
        "cards": cards,
        "resume_bytes": resume_bytes,
    }


@pytest.mark.asyncio
async def test_warmup_caps_jitter_delay_resume_pdf_and_hitl_integration(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Enforces Day 1-3 (3/day), Day 4-7 (7/day), 4-12m jitter, PDF attachment, and HITL."""
    raw_store = InMemoryStore()
    checkpointer = MemorySaver()
    cipher = TokenCipher([generate_fernet_key()])
    seeded = await _seed_workspace_with_leads(
        session_factory,
        raw_store,
        cipher,
        num_leads=5,
        plan_tier=PlanTier.JOB_PRO,
    )
    provider: AsyncSessionProvider = seeded["provider"]
    memory: TenantMemoryStore = seeded["memory"]
    user = seeded["user"]
    workspace = seeded["workspace"]
    leads: list[Lead] = seeded["leads"]
    resume_bytes: bytes = seeded["resume_bytes"]

    clock = _MutableClock(datetime(2026, 11, 10, 10, 0, tzinfo=UTC))
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    gmail_harness = _FakeGmailHarness()

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(gmail_harness.transport)
    ) as http_client:
        oauth = GoogleOAuthService(
            client_id="cid",
            client_secret="csec",
            redirect_uri="http://localhost:8000/api/v1/oauth/google/callback",
            http_client=http_client,
        )
        gmail_client = GmailAPIClient(
            session_provider=provider,
            cipher=cipher,
            oauth_service=oauth,
            http_client=http_client,
        )
        send_queue = JitteredSendQueueService(
            session_provider=provider,
            redis_client=fake_redis,
            gmail_client=gmail_client,
            memory_store=memory,
            cipher=cipher,
            min_jitter_seconds=240,
            max_jitter_seconds=720,
            clock=clock,
            rng=random.Random(7),
        )
        send_worker = SendQueueWorker(send_queue=send_queue)

        drafter = ZeroSlopDrafterService(
            session_provider=provider,
            memory_store=memory,
            micro_audit=MicroAuditService(crawler=_FakeCrawler(), llm_client=None),  # type: ignore[arg-type]
            llm_client=None,
        )
        hitl = OutreachHITLService(
            drafter=drafter,
            raw_store=raw_store,
            session_provider=provider,
            checkpointer=checkpointer,
            classifier=HITLFeedbackClassifier(),
            send_dispatcher=send_queue.enqueue_from_hitl,
        )

        # Approve leads 0, 1, 2 on Day 1 (cap = 3/day); attach resume on lead 0
        for idx in range(3):
            await hitl.start_review(
                user_id=user.id,
                workspace_id=workspace.id,
                lead_id=leads[idx].id,
                channel=ChannelType.TELEGRAM,
                chat_id="999",
                attach_resume_pdf=(idx == 0),
            )
            outcome = await hitl.resume_review(
                user_id=user.id,
                workspace_id=workspace.id,
                lead_id=leads[idx].id,
                decision="send it",
            )
            assert outcome.status == "APPROVED_FOR_SEND"

        # 4th approval on Day 1 MUST be blocked by Day 1-3 warm-up limit (3/day)
        await hitl.start_review(
            user_id=user.id,
            workspace_id=workspace.id,
            lead_id=leads[3].id,
            channel=ChannelType.TELEGRAM,
            chat_id="999",
        )
        blocked_outcome = await hitl.resume_review(
            user_id=user.id,
            workspace_id=workspace.id,
            lead_id=leads[3].id,
            decision="send it",
        )
        assert blocked_outcome.status == "AWAITING_REVIEW"
        assert blocked_outcome.preview_card is not None
        assert "3/day" in (blocked_outcome.preview_card.footer or "")

        # Premature worker run at t + 60s sends NOTHING (all jobs jittered 4-12 min)
        clock.now += timedelta(seconds=60)
        early_summary = await send_worker.run_once()
        assert early_summary.jobs_due == 0
        assert len(gmail_harness.sent_requests) == 0

        # Advance past 12 minutes -> all 3 Day-1 emails dispatch cleanly
        clock.now += timedelta(minutes=12)
        day1_summary = await send_worker.run_once()
        assert day1_summary.jobs_sent == 3
        assert len(gmail_harness.sent_requests) == 3

        # Lead 0 had resume PDF attached; Lead 1 did not (dispatch order varies with 4-12m jitter)
        mime_by_to = {m["To"]: m for m in gmail_harness.parsed_mimes}
        mime0_parts = [p.get_content_type() for p in mime_by_to["founder0@startup0.dev"].walk()]
        assert "application/pdf" in mime0_parts
        pdf_part = next(
            p
            for p in mime_by_to["founder0@startup0.dev"].walk()
            if p.get_content_type() == "application/pdf"
        )
        assert pdf_part.get_payload(decode=True) == resume_bytes

        mime1_parts = [p.get_content_type() for p in mime_by_to["founder1@startup1.dev"].walk()]
        assert "application/pdf" not in mime1_parts

        # Verify Layer 3 Ledger recorded gmail_thread_id, rfc_message_id_header & Day +3 follow-up
        async with provider.acquire() as session:
            threads = list((await session.scalars(select(EmailThread))).all())
            assert len(threads) == 3
            for th in threads:
                assert th.status == EmailThreadStatus.ACTIVE.value
                assert th.followup_step == 0
                assert th.last_message_id_header is not None
                assert th.next_followup_at is not None

        # Advance to Day 4 (warmup cap unlocks to 7/day) -> lead 3 can now be approved & queued!
        clock.now = datetime(2026, 11, 13, 10, 0, tzinfo=UTC)
        limiter = WarmupRateLimiter(session_provider=provider, redis_client=fake_redis, clock=clock)
        day4_status = await limiter.get_status(user_id=user.id, workspace_id=workspace.id)
        assert day4_status.warmup_day == 4
        assert day4_status.effective_daily_limit == 7

        day4_outcome = await hitl.resume_review(
            user_id=user.id,
            workspace_id=workspace.id,
            lead_id=leads[3].id,
            decision="send it",
        )
        assert day4_outcome.status == "APPROVED_FOR_SEND"


@pytest.mark.asyncio
async def test_3_4_5_day_followup_engine_rotates_proofs_threads_and_stops_on_reply(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """FollowUpWorker triggers at +3d/+7d/+12d with unused proofs, In-Reply-To, & ACTIVE guard."""
    raw_store = InMemoryStore()
    cipher = TokenCipher([generate_fernet_key()])
    seeded = await _seed_workspace_with_leads(
        session_factory,
        raw_store,
        cipher,
        num_leads=2,
        plan_tier=PlanTier.JOB_PRO,
        followup_auto_send=True,
    )
    provider: AsyncSessionProvider = seeded["provider"]
    memory: TenantMemoryStore = seeded["memory"]
    user = seeded["user"]
    workspace = seeded["workspace"]
    leads: list[Lead] = seeded["leads"]
    cards: list[ProofCardSchema] = seeded["cards"]

    t0 = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)
    clock = _MutableClock(t0)
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    gmail_harness = _FakeGmailHarness()

    # Seed Day 0 sent email for Lead 0 (used cards[0]) and Lead 1 (used cards[0])
    async with provider.acquire() as session:
        await WorkspaceRepository(session).ensure_warmup_started(
            user.id, workspace.id, started_at=t0 - timedelta(days=10)
        )
        ledger = ApplicationLedgerRepository(session)
        th0, _ = await ledger.record_sent_email(
            user_id=user.id,
            workspace_id=workspace.id,
            lead_id=leads[0].id,
            startup_id=leads[0].startup_id,
            contact_email="founder0@startup0.dev",
            gmail_thread_id="gm_th_0",
            gmail_message_id="gm_day0_0",
            rfc_message_id_header="<day0_0@mail.gmail.com>",
            subject="Startup0: Distributed Go",
            plain_body="Hi Founder 0,\n\nInitial pitch.\n\nBest,\nAlice Chen",
            proof_points_used=[cards[0].proof_id],
            next_followup_at=t0 + timedelta(days=3),
            sent_at=t0,
        )
        th1, _ = await ledger.record_sent_email(
            user_id=user.id,
            workspace_id=workspace.id,
            lead_id=leads[1].id,
            startup_id=leads[1].startup_id,
            contact_email="founder1@startup1.dev",
            gmail_thread_id="gm_th_1",
            gmail_message_id="gm_day0_1",
            rfc_message_id_header="<day0_1@mail.gmail.com>",
            subject="Startup1: Distributed Go",
            plain_body="Hi Founder 1,\n\nInitial pitch.\n\nBest,\nAlice Chen",
            proof_points_used=[cards[0].proof_id],
            next_followup_at=t0 + timedelta(days=3),
            sent_at=t0,
        )
        # Mark thread 1 as REPLIED -> must NEVER receive follow-ups!
        th1.status = EmailThreadStatus.REPLIED.value

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(gmail_harness.transport)
    ) as http_client:
        oauth = GoogleOAuthService(
            client_id="cid",
            client_secret="csec",
            redirect_uri="http://localhost:8000/api/v1/oauth/google/callback",
            http_client=http_client,
        )
        gmail_client = GmailAPIClient(
            session_provider=provider,
            cipher=cipher,
            oauth_service=oauth,
            http_client=http_client,
        )
        send_queue = JitteredSendQueueService(
            session_provider=provider,
            redis_client=fake_redis,
            gmail_client=gmail_client,
            memory_store=memory,
            cipher=cipher,
            min_jitter_seconds=240,
            max_jitter_seconds=720,
            clock=clock,
            rng=random.Random(1),
        )
        followup_engine = FollowUpEngineService(
            session_provider=provider,
            memory_store=memory,
            send_queue=send_queue,
            redis_client=fake_redis,
            llm_client=None,
            clock=clock,
        )
        followup_worker = FollowUpWorker(followup_engine=followup_engine)
        send_worker = SendQueueWorker(send_queue=send_queue)

        # Day +2: nothing due
        clock.now = t0 + timedelta(days=2)
        assert (await followup_worker.run_once()).threads_checked == 0

        # Step 1 at Day +3
        clock.now = t0 + timedelta(days=3)
        f1 = await followup_worker.run_once()
        assert f1.threads_checked == 1  # Thread 1 (REPLIED) ignored
        assert f1.followups_auto_queued == 1
        clock.now += timedelta(minutes=13)
        assert (await send_worker.run_once()).jobs_sent == 1

        # Step 2 at Day +7 (+4 days after Step 1)
        clock.now = clock.now + timedelta(days=4)
        f2 = await followup_worker.run_once()
        assert f2.followups_auto_queued == 1
        clock.now += timedelta(minutes=13)
        assert (await send_worker.run_once()).jobs_sent == 1

        # Step 3 at Day +12 (+5 days after Step 2)
        clock.now = clock.now + timedelta(days=5)
        f3 = await followup_worker.run_once()
        assert f3.followups_auto_queued == 1
        clock.now += timedelta(minutes=13)
        assert (await send_worker.run_once()).jobs_sent == 1

        # Day +20: sequence finished -> zero Step 4 follow-ups
        clock.now = clock.now + timedelta(days=8)
        f4 = await followup_worker.run_once()
        assert f4.threads_checked == 0
        assert len(gmail_harness.sent_requests) == 3

        # Verify distinct proof rotation across Day 0 + Step 1 + Step 2 + Step 3
        async with provider.acquire() as session:
            refreshed = await session.scalar(select(EmailThread).where(EmailThread.id == th0.id))
            assert refreshed is not None
            assert refreshed.followup_step == 3
            assert refreshed.next_followup_at is None
            assert len(refreshed.proof_points_used) == 4
            assert len(set(refreshed.proof_points_used)) == 4

            sent_rows = list(
                (
                    await session.scalars(
                        select(SentEmail)
                        .where(SentEmail.thread_id == th0.id)
                        .order_by(SentEmail.sequence_step.asc())
                    )
                ).all()
            )
            assert [row.sequence_step for row in sent_rows] == [0, 1, 2, 3]

        # Verify Gmail threadId, Subject: Re:, In-Reply-To, and References chaining
        for idx, mime in enumerate(gmail_harness.parsed_mimes, start=1):
            assert gmail_harness.sent_requests[idx - 1]["threadId"] == "gm_th_0"
            assert mime["Subject"] == "Re: Startup0: Distributed Go"
            assert mime["In-Reply-To"] == (
                "<day0_0@mail.gmail.com>" if idx == 1 else f"<rfc_msg_{idx - 1}@mail.gmail.com>"
            )
            assert "<day0_0@mail.gmail.com>" in mime["References"]
            if idx >= 2:
                assert "<rfc_msg_1@mail.gmail.com>" in mime["References"]
            if idx == 3:
                assert "<rfc_msg_2@mail.gmail.com>" in mime["References"]


@pytest.mark.asyncio
async def test_followup_hitl_approval_mode_and_active_guard_during_jitter(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """HITL follow-up mode pushes Telegram card, handles fup_send/fup_skip, and cancels on reply."""
    raw_store = InMemoryStore()
    cipher = TokenCipher([generate_fernet_key()])
    seeded = await _seed_workspace_with_leads(
        session_factory,
        raw_store,
        cipher,
        num_leads=2,
        plan_tier=PlanTier.JOB_PRO,
        followup_auto_send=False,
    )
    provider: AsyncSessionProvider = seeded["provider"]
    memory: TenantMemoryStore = seeded["memory"]
    user = seeded["user"]
    workspace = seeded["workspace"]
    leads: list[Lead] = seeded["leads"]
    cards: list[ProofCardSchema] = seeded["cards"]

    t0 = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)
    clock = _MutableClock(t0)
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    gmail_harness = _FakeGmailHarness()

    async with provider.acquire() as session:
        await WorkspaceRepository(session).ensure_warmup_started(
            user.id, workspace.id, started_at=t0 - timedelta(days=10)
        )
        ledger = ApplicationLedgerRepository(session)
        th0, _ = await ledger.record_sent_email(
            user_id=user.id,
            workspace_id=workspace.id,
            lead_id=leads[0].id,
            startup_id=leads[0].startup_id,
            contact_email="founder0@startup0.dev",
            gmail_thread_id="gm_th_0",
            gmail_message_id="gm_day0_0",
            rfc_message_id_header="<day0_0@mail.gmail.com>",
            subject="Startup0: Distributed Go",
            plain_body="Initial pitch.",
            proof_points_used=[cards[0].proof_id],
            next_followup_at=t0 + timedelta(days=3),
            sent_at=t0,
        )

    tg_calls: list[dict[str, Any]] = []

    def _tg_and_gmail_transport(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "api.telegram.org" in url:
            body = json.loads(request.content.decode("utf-8"))
            tg_calls.append(body)
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": {"message_id": 500 + len(tg_calls), "chat": {"id": 999}},
                },
            )
        return gmail_harness.transport(request)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_tg_and_gmail_transport)
    ) as http_client:
        tg = TelegramAdapter(bot_token="tg_tok", webhook_secret="tg_sec", http_client=http_client)
        adapters = AdapterRegistry()
        adapters.register(tg)
        identity_store = InMemoryChannelIdentityStore(cipher)
        await identity_store.set_preferred_chat(
            PreferredChat(
                tenant_id=str(user.id),
                workspace_id=str(workspace.id),
                channel=ChannelType.TELEGRAM,
                chat_id="999",
            )
        )

        oauth = GoogleOAuthService(
            client_id="cid",
            client_secret="csec",
            redirect_uri="http://localhost:8000/api/v1/oauth/google/callback",
            http_client=http_client,
        )
        gmail_client = GmailAPIClient(
            session_provider=provider,
            cipher=cipher,
            oauth_service=oauth,
            http_client=http_client,
        )
        send_queue = JitteredSendQueueService(
            session_provider=provider,
            redis_client=fake_redis,
            gmail_client=gmail_client,
            memory_store=memory,
            cipher=cipher,
            min_jitter_seconds=240,
            max_jitter_seconds=720,
            clock=clock,
            rng=random.Random(3),
        )
        followup_engine = FollowUpEngineService(
            session_provider=provider,
            memory_store=memory,
            send_queue=send_queue,
            redis_client=fake_redis,
            adapters=adapters,
            identity_store=identity_store,
            llm_client=None,
            clock=clock,
        )
        followup_handler = FollowUpApprovalHandler(
            followup_engine=followup_engine,
            send_queue=send_queue,
            session_provider=provider,
            redis_client=fake_redis,
            clock=clock,
        )
        hitl_svc = OutreachHITLService(
            drafter=ZeroSlopDrafterService(
                session_provider=provider,
                memory_store=memory,
                micro_audit=MicroAuditService(crawler=_FakeCrawler(), llm_client=None),  # type: ignore[arg-type]
                llm_client=None,
            ),
            raw_store=raw_store,
            session_provider=provider,
            checkpointer=MemorySaver(),
        )
        bridge = OutreachHITLChannelBridge(
            hitl_service=hitl_svc,
            session_registry=InMemoryHITLSessionRegistry(),
            session_provider=provider,
            adapters=adapters,
            identity_store=identity_store,
            followup_handler=followup_handler,
        )

        # Day +3: pushes HITL approval card to Telegram once
        clock.now = t0 + timedelta(days=3)
        summary1 = await followup_engine.run_once()
        assert summary1.followups_sent_for_hitl == 1
        assert len(tg_calls) == 1
        assert "<b><u>" in tg_calls[0]["text"]

        # Polling again before user responds does NOT spam duplicate cards
        summary2 = await followup_engine.run_once()
        assert summary2.skipped_pending_hitl == 1
        assert len(tg_calls) == 1

        # User taps Send Follow-Up button -> queues jittered follow-up
        approve_card = await bridge.handle_button_action(
            NormalizedInboundEvent(
                event_id="cb_fup_1",
                channel=ChannelType.TELEGRAM,
                tenant_id=str(user.id),
                workspace_id=str(workspace.id),
                external_user_id="999",
                chat_id="999",
                message_id="501",
                kind=InboundEventKind.BUTTON_ACTION,
                action_id=FollowUpActionId.SEND_FOLLOWUP.value,
                action_value=f"{th0.id}:1",
            )
        )
        assert approve_card is not None
        assert "Queued Follow-Up #1" in (approve_card.title or "")

        # Simulate founder replying during the 4-12 min jitter window -> SendQueue cancels send!
        async with provider.acquire() as session:
            row = await session.scalar(select(EmailThread).where(EmailThread.id == th0.id))
            assert row is not None
            row.status = EmailThreadStatus.REPLIED.value

        clock.now += timedelta(minutes=13)
        dispatch_res = await send_queue.process_due_jobs()
        assert dispatch_res.jobs_due == 1
        assert dispatch_res.jobs_skipped_inactive == 1
        assert len(gmail_harness.sent_requests) == 0


@pytest.mark.asyncio
async def test_approved_send_payload_and_resume_pdf_tenant_isolation(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Tenant B cannot read Tenant A's resume PDF or send with Tenant A's OAuth credentials."""
    raw_store = InMemoryStore()
    memory = TenantMemoryStore(raw_store)
    cipher = TokenCipher([generate_fernet_key()])
    seeded = await _seed_workspace_with_leads(
        session_factory,
        raw_store,
        cipher,
        num_leads=1,
        plan_tier=PlanTier.JOB_PRO,
    )
    provider: AsyncSessionProvider = seeded["provider"]
    user_a = seeded["user"]
    ws_a = seeded["workspace"]
    lead_a = seeded["leads"][0]

    async with provider.acquire() as session:
        user_b, ws_b = await WorkspaceRepository(session).create_user_with_default_workspace(
            email="bob@example.com",
            full_name="Bob",
            plan_tier=PlanTier.JOB_PRO,
        )

    assert (
        await memory.get_resume_pdf(user_id=str(user_a.id), workspace_id=str(ws_a.id)) is not None
    )
    assert await memory.get_resume_pdf(user_id=str(user_b.id), workspace_id=str(ws_b.id)) is None

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    gmail_harness = _FakeGmailHarness()
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(gmail_harness.transport)
    ) as http_client:
        send_queue = JitteredSendQueueService(
            session_provider=provider,
            redis_client=fake_redis,
            gmail_client=GmailAPIClient(
                session_provider=provider,
                cipher=cipher,
                oauth_service=GoogleOAuthService(
                    client_id="cid",
                    client_secret="csec",
                    redirect_uri="http://localhost:8000/api/v1/oauth/google/callback",
                    http_client=http_client,
                ),
                http_client=http_client,
            ),
            memory_store=memory,
            cipher=cipher,
        )
        # Tenant B has no Gmail credential, even if attempting to spoof Tenant A's lead
        with pytest.raises(GmailCredentialsMissingError):
            await send_queue.enqueue_approved_send(
                ApprovedSendPayload(
                    lead_id=str(lead_a.id),
                    user_id=str(user_b.id),
                    workspace_id=str(ws_b.id),
                    startup_id=str(lead_a.startup_id),
                    company_name="Startup0",
                    recipient_email="founder0@startup0.dev",
                    target_kind="founder",
                    email_source="https://startup0.dev/team",
                    subject="Hello",
                    plain_body="Plain body text",
                    email_type_slug="founder_technical_pitch",
                )
            )


class _StubJSONClient:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload
        self.prompts: list[str] = []

    async def complete_json(self, *, system_prompt: str, user_prompt: str) -> str:
        del system_prompt
        self.prompts.append(user_prompt)
        return json.dumps(self._payload)


@pytest.mark.asyncio
async def test_followup_skip_button_free_plan_block_and_llm_sanitization(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Verifies fup_skip, FREE plan blocking, and LLM follow-up history + HTML sanitization."""
    raw_store = InMemoryStore()
    cipher = TokenCipher([generate_fernet_key()])
    seeded = await _seed_workspace_with_leads(
        session_factory,
        raw_store,
        cipher,
        num_leads=2,
        plan_tier=PlanTier.FREE,
        followup_auto_send=False,
    )
    provider: AsyncSessionProvider = seeded["provider"]
    memory: TenantMemoryStore = seeded["memory"]
    user = seeded["user"]
    workspace = seeded["workspace"]
    leads: list[Lead] = seeded["leads"]
    cards: list[ProofCardSchema] = seeded["cards"]

    t0 = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)
    clock = _MutableClock(t0)
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    gmail_harness = _FakeGmailHarness()

    async with provider.acquire() as session:
        th0, _ = await ApplicationLedgerRepository(session).record_sent_email(
            user_id=user.id,
            workspace_id=workspace.id,
            lead_id=leads[0].id,
            startup_id=leads[0].startup_id,
            contact_email="founder0@startup0.dev",
            gmail_thread_id="gm_th_0",
            gmail_message_id="gm_day0_0",
            rfc_message_id_header="<day0_0@mail.gmail.com>",
            subject="Startup0: Distributed Go",
            plain_body="Day 0 unique observation about Raft.",
            proof_points_used=[cards[0].proof_id],
            next_followup_at=t0 + timedelta(days=3),
            sent_at=t0,
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(gmail_harness.transport)
    ) as http_client:
        send_queue = JitteredSendQueueService(
            session_provider=provider,
            redis_client=fake_redis,
            gmail_client=GmailAPIClient(
                session_provider=provider,
                cipher=cipher,
                oauth_service=GoogleOAuthService(
                    client_id="cid",
                    client_secret="csec",
                    redirect_uri="http://localhost:8000/api/v1/oauth/google/callback",
                    http_client=http_client,
                ),
                http_client=http_client,
            ),
            memory_store=memory,
            cipher=cipher,
            clock=clock,
        )

        # FREE tier blocks Gmail sends at 0/day
        free_outcome = await send_queue.enqueue_approved_send(
            ApprovedSendPayload(
                lead_id=str(leads[1].id),
                user_id=str(user.id),
                workspace_id=str(workspace.id),
                startup_id=str(leads[1].startup_id),
                company_name="Startup1",
                recipient_email="founder1@startup1.dev",
                target_kind="founder",
                email_source="https://startup1.dev/team",
                subject="Hello",
                plain_body="Plain body text",
                email_type_slug="founder_technical_pitch",
            )
        )
        assert free_outcome.status == "QUOTA_EXCEEDED"
        assert free_outcome.warmup.effective_daily_limit == 0

        # LLM follow-up receives thread history + unused card and strips accidental HTML/closing
        unused_card = cards[1]
        stub_llm = _StubJSONClient(
            {
                "plain_body": (
                    f"<b>Quick bump</b> — also built {unused_card.headline} "
                    f"({unused_card.source_url}).\n\nBest,\nAlice"
                ),
                "highlighted_phrases": [unused_card.headline, unused_card.source_url],
                "proof_id_used": unused_card.proof_id,
            }
        )
        engine = FollowUpEngineService(
            session_provider=provider,
            memory_store=memory,
            send_queue=send_queue,
            redis_client=fake_redis,
            llm_client=stub_llm,
            clock=clock,
        )
        generated = await engine.generate_for_thread(
            user_id=user.id,
            workspace_id=workspace.id,
            thread_id=th0.id,
        )
        assert len(stub_llm.prompts) == 1
        assert "Day 0 unique observation about Raft." in stub_llm.prompts[0]
        assert cards[0].proof_id in stub_llm.prompts[0]
        assert "<b>" not in generated.plain_body
        assert generated.plain_body.count("Best,") == 1
        assert generated.plain_body.endswith("Best,\nAlice Chen")
        assert generated.proof_id_used != cards[0].proof_id

        # fup_skip advances thread schedule without sending any email
        handler = FollowUpApprovalHandler(
            followup_engine=engine,
            send_queue=send_queue,
            session_provider=provider,
            redis_client=fake_redis,
            clock=clock,
        )
        clock.now = t0 + timedelta(days=3)
        skip_card = await handler.handle_button_action(
            NormalizedInboundEvent(
                event_id="cb_skip_1",
                channel=ChannelType.TELEGRAM,
                tenant_id=str(user.id),
                workspace_id=str(workspace.id),
                external_user_id="999",
                chat_id="999",
                message_id="502",
                kind=InboundEventKind.BUTTON_ACTION,
                action_id=FollowUpActionId.SKIP_FOLLOWUP.value,
                action_value=f"{th0.id}:1",
            )
        )
        assert skip_card is not None
        assert "Skipped Follow-Up #1" in (skip_card.title or "")
        async with provider.acquire() as session:
            refreshed = await session.scalar(select(EmailThread).where(EmailThread.id == th0.id))
            assert refreshed is not None
            assert refreshed.followup_step == 1
            assert refreshed.next_followup_at is not None
            actual_next = (
                refreshed.next_followup_at.replace(tzinfo=UTC)
                if refreshed.next_followup_at.tzinfo is None
                else refreshed.next_followup_at
            )
            assert actual_next == clock.now + timedelta(days=4)
        assert len(gmail_harness.sent_requests) == 0


@pytest.mark.asyncio
async def test_send_queue_retries_transient_503_cancels_skipped_lead_and_serializes_lock(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Transient 503s retry with backoff, SKIPPED leads cancel, and concurrent enqueues work."""
    raw_store = InMemoryStore()
    cipher = TokenCipher([generate_fernet_key()])
    seeded = await _seed_workspace_with_leads(
        session_factory,
        raw_store,
        cipher,
        num_leads=3,
        plan_tier=PlanTier.JOB_PRO,
    )
    provider: AsyncSessionProvider = seeded["provider"]
    memory: TenantMemoryStore = seeded["memory"]
    user = seeded["user"]
    workspace = seeded["workspace"]
    leads: list[Lead] = seeded["leads"]

    t0 = datetime(2026, 11, 10, 10, 0, tzinfo=UTC)
    clock = _MutableClock(t0)
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)

    # First Gmail POST returns 503 transient error; second succeeds.
    gmail_harness = _FakeGmailHarness()
    fail_once = True

    def _flaky_transport(request: httpx.Request) -> httpx.Response:
        nonlocal fail_once
        if str(request.url).endswith("/users/me/messages/send") and fail_once:
            fail_once = False
            return httpx.Response(503, json={"error": {"code": 503}})
        return gmail_harness.transport(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(_flaky_transport)) as http_client:
        send_queue = JitteredSendQueueService(
            session_provider=provider,
            redis_client=fake_redis,
            gmail_client=GmailAPIClient(
                session_provider=provider,
                cipher=cipher,
                oauth_service=GoogleOAuthService(
                    client_id="cid",
                    client_secret="csec",
                    redirect_uri="http://localhost:8000/api/v1/oauth/google/callback",
                    http_client=http_client,
                ),
                http_client=http_client,
            ),
            memory_store=memory,
            cipher=cipher,
            min_jitter_seconds=240,
            max_jitter_seconds=240,
            clock=clock,
        )
        send_worker = SendQueueWorker(send_queue=send_queue)

        payloads = [
            ApprovedSendPayload(
                lead_id=str(leads[i].id),
                user_id=str(user.id),
                workspace_id=str(workspace.id),
                startup_id=str(leads[i].startup_id),
                company_name=f"Startup{i}",
                recipient_email=f"founder{i}@startup{i}.dev",
                target_kind="founder",
                email_source=f"https://startup{i}.dev/team",
                subject=f"Hello {i}",
                plain_body=f"Plain body {i}",
                email_type_slug="founder_technical_pitch",
            )
            for i in range(2)
        ]

        # Concurrent enqueue for the same workspace serializes cleanly via lock retry
        out0, out1 = await asyncio.gather(
            send_queue.enqueue_approved_send(payloads[0]),
            send_queue.enqueue_approved_send(payloads[1]),
        )
        assert out0.status == "QUEUED"
        assert out1.status == "QUEUED"

        # Mark lead 1 SKIPPED during the 4-minute jitter window
        async with provider.acquire() as session:
            await ApplicationLedgerRepository(session).update_lead_status(
                user_id=user.id,
                workspace_id=workspace.id,
                lead_id=leads[1].id,
                status=LeadStatus.SKIPPED,
            )

        # At t + 240s: lead 0 hits 503 -> retried (+60s backoff); lead 1 skipped -> cancelled!
        clock.now = t0 + timedelta(seconds=240)
        res1 = await send_worker.run_once()
        assert res1.jobs_due == 2
        assert res1.jobs_retried == 1
        assert res1.jobs_skipped_inactive == 1
        assert len(gmail_harness.sent_requests) == 0

        # At t + 301s: lead 0 retries and succeeds
        clock.now = t0 + timedelta(seconds=301)
        res2 = await send_worker.run_once()
        assert res2.jobs_due == 1
        assert res2.jobs_sent == 1
        assert len(gmail_harness.sent_requests) == 1


@pytest.mark.asyncio
async def test_followup_jitter_dedup_quota_preserves_buttons_and_pdf_intake_flow(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """FollowUpWorker avoids duplicate cards during jitter, keeps buttons, and saves PDFs."""
    raw_store = InMemoryStore()
    cipher = TokenCipher([generate_fernet_key()])
    seeded = await _seed_workspace_with_leads(
        session_factory,
        raw_store,
        cipher,
        num_leads=2,
        plan_tier=PlanTier.JOB_PRO,
        followup_auto_send=False,
    )
    provider: AsyncSessionProvider = seeded["provider"]
    memory: TenantMemoryStore = seeded["memory"]
    user = seeded["user"]
    workspace = seeded["workspace"]
    leads: list[Lead] = seeded["leads"]
    cards: list[ProofCardSchema] = seeded["cards"]

    t0 = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)
    clock = _MutableClock(t0)
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    gmail_harness = _FakeGmailHarness()
    tg_calls: list[dict[str, Any]] = []

    async with provider.acquire() as session:
        # Day 1 -> warm-up cap = 3/day
        await WorkspaceRepository(session).ensure_warmup_started(
            user.id, workspace.id, started_at=t0
        )
        th0, _ = await ApplicationLedgerRepository(session).record_sent_email(
            user_id=user.id,
            workspace_id=workspace.id,
            lead_id=leads[0].id,
            startup_id=leads[0].startup_id,
            contact_email="founder0@startup0.dev",
            gmail_thread_id="gm_th_0",
            gmail_message_id="gm_day0_0",
            rfc_message_id_header="<day0_0@mail.gmail.com>",
            subject="Startup0: Distributed Go",
            plain_body="Initial pitch.",
            proof_points_used=[cards[0].proof_id],
            next_followup_at=t0 + timedelta(days=3),
            sent_at=t0,
        )

    # Verify update_profile_tool can toggle followup_auto_send via RunnableConfig
    persistence = ProfilePersistenceService(memory_store=memory, session_provider=provider)
    tools = build_agent_tools(
        raw_store=raw_store,
        memory_store=memory,
        session_provider=provider,
        persistence=persistence,
    )
    update_tool = next(t for t in tools if t.name == "update_profile_tool")
    cfg = build_tenant_runnable_config(user_id=user.id, workspace_id=workspace.id)
    tool_res = json.loads(await update_tool.ainvoke({"followup_auto_send": True}, config=cfg))
    assert tool_res["status"] == "updated"
    assert tool_res["profile_summary"]["followup_auto_send"] is True
    # Flip back to HITL mode for the button test below
    await update_tool.ainvoke({"followup_auto_send": False}, config=cfg)

    def _tg_and_gmail_transport(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "api.telegram.org" in url:
            body = json.loads(request.content.decode("utf-8"))
            tg_calls.append(body)
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": {"message_id": 700 + len(tg_calls), "chat": {"id": 999}},
                },
            )
        return gmail_harness.transport(request)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_tg_and_gmail_transport)
    ) as http_client:
        tg = TelegramAdapter(bot_token="tg_tok", webhook_secret="tg_sec", http_client=http_client)
        adapters = AdapterRegistry()
        adapters.register(tg)
        identity_store = InMemoryChannelIdentityStore(cipher)
        await identity_store.set_preferred_chat(
            PreferredChat(
                tenant_id=str(user.id),
                workspace_id=str(workspace.id),
                channel=ChannelType.TELEGRAM,
                chat_id="999",
            )
        )

        # Verify PDF upload via MessageIntakeService saves resume_pdf into TenantMemoryStore
        await memory.delete_resume_pdf(user_id=str(user.id), workspace_id=str(workspace.id))
        uploaded_pdf = build_minimal_pdf(["Alice Chen - Systems Engineer Resume"])

        async def _save_resume(
            tenant_id: str,
            ws_id: str | None,
            filename: str,
            pdf_bytes: bytes,
        ) -> None:
            await memory.save_resume_pdf(
                user_id=tenant_id,
                workspace_id=ws_id or str(workspace.id),
                filename=filename,
                pdf_bytes=pdf_bytes,
            )

        intake = MessageIntakeService(
            debouncer=RedisDebounceBuffer(fake_redis, window_seconds=4.0),
            adapters=adapters,
            stt_service=GroqWhisperSTTService(api_key=None),
            pdf_parser=PDFParserService(),
            identity_store=identity_store,
            resume_handler=_save_resume,
        )
        await intake.ingest(
            NormalizedInboundEvent(
                event_id="tg_pdf_upload_1",
                channel=ChannelType.TELEGRAM,
                tenant_id=str(user.id),
                workspace_id=str(workspace.id),
                external_user_id="999",
                chat_id="999",
                kind=InboundEventKind.MESSAGE,
                attachments=[
                    InboundAttachment(
                        attachment_id="att1",
                        type=AttachmentType.PDF,
                        filename="Updated_Resume.pdf",
                        mime_type="application/pdf",
                        raw_bytes=uploaded_pdf,
                    )
                ],
            )
        )
        stored_resume = await memory.get_resume_pdf(
            user_id=str(user.id), workspace_id=str(workspace.id)
        )
        assert stored_resume is not None
        assert stored_resume[0].filename == "Updated_Resume.pdf"
        assert len(tg_calls) == 1
        assert tg_calls[0]["text"] == "reading it now 👀"
        tg_calls.clear()

        send_queue = JitteredSendQueueService(
            session_provider=provider,
            redis_client=fake_redis,
            gmail_client=GmailAPIClient(
                session_provider=provider,
                cipher=cipher,
                oauth_service=GoogleOAuthService(
                    client_id="cid",
                    client_secret="csec",
                    redirect_uri="http://localhost:8000/api/v1/oauth/google/callback",
                    http_client=http_client,
                ),
                http_client=http_client,
            ),
            memory_store=memory,
            cipher=cipher,
            min_jitter_seconds=240,
            max_jitter_seconds=720,
            clock=clock,
        )

        # Day +3: saturate Day 3 quota (3/day) with 3 SentEmails so fup_send hits QUOTA_EXCEEDED
        clock.now = t0 + timedelta(days=3)
        stub_llm = _StubJSONClient(
            {
                "plain_body": f"Quick bump — built {cards[1].headline} ({cards[1].source_url}).",
                "highlighted_phrases": [cards[1].headline],
                "proof_id_used": cards[1].proof_id,
            }
        )
        followup_engine = FollowUpEngineService(
            session_provider=provider,
            memory_store=memory,
            send_queue=send_queue,
            redis_client=fake_redis,
            adapters=adapters,
            identity_store=identity_store,
            llm_client=stub_llm,
            clock=clock,
        )
        handler = FollowUpApprovalHandler(
            followup_engine=followup_engine,
            send_queue=send_queue,
            session_provider=provider,
            redis_client=fake_redis,
            clock=clock,
        )

        # FollowUpWorker pushes 1 Telegram HITL card
        s1 = await followup_engine.run_once()
        assert s1.followups_sent_for_hitl == 1
        assert len(tg_calls) == 1
        assert len(stub_llm.prompts) == 1

        # Simulate daily quota full (7 sends already done today on Day 4)
        async with provider.acquire() as session:
            for k in range(7):
                session.add(
                    SentEmail(
                        user_id=user.id,
                        workspace_id=workspace.id,
                        thread_id=th0.id,
                        gmail_message_id=f"quota_fill_{k}",
                        rfc_message_id_header=f"<qf_{k}@mail.gmail.com>",
                        recipient_email="other@startup.dev",
                        subject="Quota fill",
                        plain_body="Body",
                        proof_points_used=[],
                        sequence_step=0,
                        sent_at=clock.now - timedelta(minutes=30),
                    )
                )

        # User clicks fup_send while quota is full -> buttons MUST remain intact!
        quota_card = await handler.handle_button_action(
            NormalizedInboundEvent(
                event_id="cb_fup_quota",
                channel=ChannelType.TELEGRAM,
                tenant_id=str(user.id),
                workspace_id=str(workspace.id),
                external_user_id="999",
                chat_id="999",
                message_id="701",
                kind=InboundEventKind.BUTTON_ACTION,
                action_id=FollowUpActionId.SEND_FOLLOWUP.value,
                action_value=f"{th0.id}:1",
            )
        )
        assert quota_card is not None
        assert [b.action_id for b in quota_card.buttons] == [
            FollowUpActionId.SEND_FOLLOWUP.value,
            FollowUpActionId.SKIP_FOLLOWUP.value,
        ]
        assert "Daily warm-up limit reached" in (quota_card.footer or "")

        # Advance to Day 4 (cap = 7/day) -> user taps fup_send -> queues with 4-12m jitter
        clock.now = t0 + timedelta(days=4)
        queued_card = await handler.handle_button_action(
            NormalizedInboundEvent(
                event_id="cb_fup_ok",
                channel=ChannelType.TELEGRAM,
                tenant_id=str(user.id),
                workspace_id=str(workspace.id),
                external_user_id="999",
                chat_id="999",
                message_id="701",
                kind=InboundEventKind.BUTTON_ACTION,
                action_id=FollowUpActionId.SEND_FOLLOWUP.value,
                action_value=f"{th0.id}:1",
            )
        )
        assert queued_card is not None
        assert "Queued Follow-Up #1" in (queued_card.title or "")

        # Polling FollowUpWorker during 4-12m jitter MUST NOT send duplicate card or call LLM!
        s2 = await followup_engine.run_once()
        assert s2.skipped_already_queued == 1
        assert s2.followups_sent_for_hitl == 0
        assert len(tg_calls) == 1
        assert len(stub_llm.prompts) == 1
