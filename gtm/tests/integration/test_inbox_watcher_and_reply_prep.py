"""Integration tests for Part 9 4-Case Gmail Inbox Watcher, Reply Briefs & Social Fallback."""

from __future__ import annotations

import base64
import email
import email.policy
import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import fakeredis.aioredis
import httpx
import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore
from pgvector.sqlalchemy import Vector
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

from app.adapters.registry import AdapterRegistry
from app.adapters.telegram import TelegramAdapter
from app.agents.outreach_hitl import OutreachHITLService
from app.agents.profile_manager import AsyncSessionProvider
from app.core.crypto import TokenCipher, generate_fernet_key
from app.db.base import Base
from app.db.repositories import (
    ApplicationLedgerRepository,
    OAuthCredentialRepository,
    SharedStartupRepository,
    TenantAccessError,
    WorkspaceRepository,
)
from app.domain.channels import ChannelType, InboundEventKind, NormalizedInboundEvent
from app.domain.crawler import ExtractedDocument, LinkSourceKind
from app.domain.discovery import ContactCandidate, EmailVerificationResult
from app.domain.drafting import ApprovedSendPayload
from app.domain.email_dispatch import QueuedEmailJob, SendJobKind, SendJobStatus
from app.domain.enums import (
    EmailThreadStatus,
    EmployeeBand,
    LeadStatus,
    OAuthProvider,
    PlanTier,
    ProofCategory,
    VerificationStatus,
    WorkspaceMode,
)
from app.domain.inbox_watcher import ReplyBriefActionId
from app.domain.memory import ProofCardSchema, UserProfileSchema
from app.memory.store import TenantMemoryStore
from app.services.calendar_service import GoogleCalendarService
from app.services.channel_identity import InMemoryChannelIdentityStore, TenantBinding
from app.services.contact_waterfall import ContactWaterfallService
from app.services.drafter import ZeroSlopDrafterService
from app.services.followup_engine import FollowUpEngineService
from app.services.gmail_oauth import GoogleOAuthService
from app.services.gmail_sender import GmailAPIClient, GmailHistoryExpiredError
from app.services.hitl_router import InMemoryHITLSessionRegistry, OutreachHITLChannelBridge
from app.services.inbox_watcher import GmailInboxWatcherService
from app.services.micro_audit import MicroAuditService
from app.services.reply_prep import ReplyBriefActionHandler, ReplyPrepService
from app.services.send_queue import JitteredSendQueueService
from app.workers.inbox_watcher_worker import InboxWatcherWorker


@compiles(Vector, "sqlite")
def _compile_pgvector_for_sqlite(_element: object, _compiler: object, **_kw: object) -> str:
    return "TEXT"


def _b64url(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


@pytest.fixture
async def session_factory() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    yield factory
    await engine.dispose()


class _MutableClock:
    def __init__(self, initial: datetime) -> None:
        self.now = initial

    def __call__(self) -> datetime:
        return self.now


class _FakeCrawler:
    async def extract(
        self, url: str, *, multi_page: bool = False
    ) -> tuple[str, list[ExtractedDocument]]:
        del multi_page
        return "fake", [
            ExtractedDocument(
                source_url=url,
                kind=LinkSourceKind.WEB_PAGE,
                title="AcmeDB",
                markdown="Built distributed storage engine in Rust with sub-ms reads.",
            )
        ]


class _FakeContactProvider:
    name = "fake_enrichment"

    def __init__(self, candidates: list[ContactCandidate]) -> None:
        self._candidates = candidates
        self.calls = 0

    async def find_contacts(
        self,
        *,
        domain: str,
        company_name: str,
        target_roles: list[str],
        website_url: str,
    ) -> list[ContactCandidate]:
        del domain, company_name, target_roles, website_url
        self.calls += 1
        return list(self._candidates)


class _AlwaysVerifiedVerifier:
    name = "fake_verifier"

    async def verify_email(self, email: str) -> EmailVerificationResult:
        return EmailVerificationResult(
            email=email,
            status=VerificationStatus.VERIFIED,
            provider=self.name,
            is_deliverable=True,
        )


async def _seed_active_thread(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    now: datetime,
    with_calendar_scope: bool = True,
    with_social_links: bool = True,
) -> dict[str, Any]:
    provider = AsyncSessionProvider(session_factory=session_factory)
    cipher = TokenCipher([generate_fernet_key()])
    raw_store = InMemoryStore()
    memory = TenantMemoryStore(raw_store)

    async with provider.acquire() as session:
        user, ws = await WorkspaceRepository(session).create_user_with_default_workspace(
            email="candidate@gmail.com",
            full_name="Candidate Dev",
            plan_tier=PlanTier.JOB_PRO,
            mode=WorkspaceMode.JOB_HUNT,
            timezone="America/New_York",
            daily_cap=15,
        )
        oauth_repo = OAuthCredentialRepository(session, cipher)
        scopes = [
            "https://www.googleapis.com/auth/gmail.send",
            "https://www.googleapis.com/auth/gmail.readonly",
        ]
        if with_calendar_scope:
            scopes.append("https://www.googleapis.com/auth/calendar.readonly")
        await oauth_repo.upsert_credential(
            user_id=user.id,
            provider=OAuthProvider.GOOGLE_GMAIL,
            account_email="candidate@gmail.com",
            refresh_token="refresh_tok",
            access_token="access_tok",
            scopes=scopes,
            token_expires_at=now + timedelta(days=1),
        )

        startup_repo = SharedStartupRepository(session)
        startup = await startup_repo.upsert_startup(
            domain="acmedb.dev",
            company_name="AcmeDB",
            website_url="https://acmedb.dev",
            description="Distributed vector database in Rust.",
            funding_summary="Raised $4M Seed led by Sequoia",
            funding_stage="Seed",
            employee_band=EmployeeBand.BAND_1_30,
            raw_metadata={"founder_posts": ["Shipping Raft snapshots in Rust"]},
        )
        alice = await startup_repo.upsert_contact(
            startup_id=startup.id,
            full_name="Alice Founder",
            role_title="CEO",
            contact_email="alice@acmedb.dev",
            email_source="https://acmedb.dev/team",
            verification_status=VerificationStatus.VERIFIED,
            linkedin_url="https://linkedin.com/in/alice-founder" if with_social_links else None,
            x_handle="@alice_acmedb" if with_social_links else None,
        )
        ledger = ApplicationLedgerRepository(session)
        lead = await ledger.create_lead(
            user_id=user.id,
            workspace_id=ws.id,
            startup_id=startup.id,
            contact_id=alice.id,
            match_score=0.92,
            match_reason="Rust storage fit",
            status=LeadStatus.SENT,
            langgraph_thread_id=None,
        )
        thread, sent_email = await ledger.record_sent_email(
            user_id=user.id,
            workspace_id=ws.id,
            lead_id=lead.id,
            startup_id=startup.id,
            contact_email="alice@acmedb.dev",
            gmail_thread_id="gm_th_1",
            gmail_message_id="gm_sent_0",
            rfc_message_id_header="<sent-0@gmail.com>",
            subject="Rust storage engine for AcmeDB",
            plain_body="Hi Alice,\n\nBuilt a Bitcask storage engine.\n\nBest,\nCandidate Dev",
            proof_points_used=["gh_bitcask"],
            next_followup_at=now + timedelta(days=3),
            sent_at=now,
        )

    await memory.save_profile(
        user_id=str(user.id),
        workspace_id=str(ws.id),
        profile=UserProfileSchema(
            full_name="Candidate Dev",
            target_roles=["Systems Engineer"],
            value_proposition="shipping low-latency storage engines in Rust and Go",
            sign_off="Best,\nCandidate Dev",
        ),
    )
    await memory.upsert_proof_card(
        user_id=str(user.id),
        card=ProofCardSchema(
            proof_id="gh_bitcask",
            source_url="https://github.com/candidate/bitcask-rs",
            category=ProofCategory.PROJECT,
            headline="Built a Bitcask storage engine in Rust",
            concrete_details="Zero-copy segment reads and crash-safe WAL compaction.",
            tags=["rust", "storage"],
        ),
    )
    await memory.upsert_proof_card(
        user_id=str(user.id),
        card=ProofCardSchema(
            proof_id="gh_raft",
            source_url="https://github.com/candidate/raft-kv",
            category=ProofCategory.PROJECT,
            headline="Implemented Raft consensus in Go",
            concrete_details="Leader election, snapshotting, and linearizable reads.",
            tags=["go", "raft", "distributed-systems"],
        ),
    )

    return {
        "provider": provider,
        "cipher": cipher,
        "raw_store": raw_store,
        "memory": memory,
        "user": user,
        "workspace": ws,
        "startup": startup,
        "alice": alice,
        "lead": lead,
        "thread": thread,
        "sent_email": sent_email,
    }


async def _queue_followup_job_in_redis(
    redis_client: fakeredis.aioredis.FakeRedis,
    *,
    user_id: uuid.UUID,
    workspace_id: uuid.UUID,
    lead_id: uuid.UUID,
    startup_id: uuid.UUID,
    thread_id: uuid.UUID,
    now: datetime,
) -> str:
    job_id = uuid.uuid4().hex
    idem = f"followup:{thread_id}:1"
    job = QueuedEmailJob(
        job_id=job_id,
        idempotency_key=idem,
        kind=SendJobKind.FOLLOWUP,
        user_id=str(user_id),
        workspace_id=str(workspace_id),
        lead_id=str(lead_id),
        startup_id=str(startup_id),
        thread_id=str(thread_id),
        company_name="AcmeDB",
        recipient_email="alice@acmedb.dev",
        subject="Re: Rust storage engine for AcmeDB",
        plain_body="Quick bump",
        sequence_step=1,
        gmail_thread_id="gm_th_1",
        in_reply_to="<sent-0@gmail.com>",
        references_header="<sent-0@gmail.com>",
        local_date=now.date().isoformat(),
        scheduled_for=now + timedelta(days=3),
        created_at=now,
        status=SendJobStatus.QUEUED,
    )
    await redis_client.set(f"send_queue:job:{job_id}", job.model_dump_json())
    await redis_client.set(f"send_queue:dedup:{idem}", job_id)
    await redis_client.zadd(
        "send_queue:due", {job_id: float(int((now + timedelta(days=3)).timestamp() * 1000))}
    )
    await redis_client.sadd(f"send_queue:reserved:{workspace_id}:{now.date().isoformat()}", job_id)
    return job_id


@pytest.mark.asyncio
async def test_case1_founder_reply_cancels_followups_prep_brief_calendar_and_one_tap_send(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    now = datetime(2026, 12, 4, 18, 0, tzinfo=UTC)  # Friday 1 PM ET
    clock = _MutableClock(now)
    seeded = await _seed_active_thread(session_factory, now=now, with_calendar_scope=True)
    provider: AsyncSessionProvider = seeded["provider"]
    cipher: TokenCipher = seeded["cipher"]
    memory: TenantMemoryStore = seeded["memory"]
    raw_store: InMemoryStore = seeded["raw_store"]
    user = seeded["user"]
    ws = seeded["workspace"]
    startup = seeded["startup"]
    lead = seeded["lead"]
    thread = seeded["thread"]

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    queued_job_id = await _queue_followup_job_in_redis(
        fake_redis,
        user_id=user.id,
        workspace_id=ws.id,
        lead_id=lead.id,
        startup_id=startup.id,
        thread_id=thread.id,
        now=now,
    )

    identity_store = InMemoryChannelIdentityStore(cipher)
    await identity_store.bind_channel_user(
        TenantBinding(
            channel=ChannelType.TELEGRAM,
            external_chat_id="777",
            external_user_id="777",
            tenant_id=str(user.id),
            workspace_id=str(ws.id),
        )
    )

    sent_tg_cards: list[dict[str, Any]] = []
    sent_gmail_payloads: list[dict[str, Any]] = []
    history_calls = 0

    def _transport(request: httpx.Request) -> httpx.Response:
        nonlocal history_calls
        url = str(request.url)
        if "api.telegram.org" in url:
            sent_tg_cards.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 501}})
        if "/calendar/v3/freeBusy" in url:
            # Block Monday Dec 7 10:00-11:00 ET (15:00-16:00 UTC)
            return httpx.Response(
                200,
                json={
                    "calendars": {
                        "primary": {
                            "busy": [
                                {
                                    "start": "2026-12-07T15:00:00Z",
                                    "end": "2026-12-07T16:00:00Z",
                                }
                            ]
                        }
                    }
                },
            )
        if "/gmail/v1/users/me/profile" in url:
            return httpx.Response(
                200, json={"emailAddress": "candidate@gmail.com", "historyId": "100"}
            )
        if "/gmail/v1/users/me/history" in url:
            history_calls += 1
            return httpx.Response(
                200,
                json={
                    "historyId": "105",
                    "history": [
                        {"messagesAdded": [{"message": {"id": "gm_rep_1", "threadId": "gm_th_1"}}]}
                    ],
                },
            )
        if "/gmail/v1/users/me/threads/gm_th_1" in url:
            return httpx.Response(
                200,
                json={
                    "id": "gm_th_1",
                    "messages": [
                        {
                            "id": "gm_sent_0",
                            "threadId": "gm_th_1",
                            "payload": {
                                "headers": [{"name": "From", "value": "candidate@gmail.com"}]
                            },
                        },
                        {
                            "id": "gm_rep_1",
                            "threadId": "gm_th_1",
                            "internalDate": str(int((now + timedelta(hours=1)).timestamp() * 1000)),
                            "snippet": "Love the Bitcask project! Free to chat Monday?",
                            "payload": {
                                "mimeType": "text/plain",
                                "headers": [
                                    {"name": "From", "value": "Alice Founder <alice@acmedb.dev>"},
                                    {
                                        "name": "Subject",
                                        "value": "Re: Rust storage engine for AcmeDB",
                                    },
                                    {"name": "Message-ID", "value": "<founder-reply-1@acmedb.dev>"},
                                ],
                                "body": {
                                    "data": _b64url(
                                        "Love the Bitcask project! Are you free to chat Monday?"
                                    )
                                },
                            },
                        },
                    ],
                },
            )
        if "/gmail/v1/users/me/messages/send" in url:
            sent_gmail_payloads.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"id": "gm_reply_sent_1", "threadId": "gm_th_1"})
        if "/gmail/v1/users/me/messages/gm_reply_sent_1" in url:
            return httpx.Response(
                200,
                json={
                    "id": "gm_reply_sent_1",
                    "payload": {
                        "headers": [{"name": "Message-ID", "value": "<cand-rep-1@gmail.com>"}]
                    },
                },
            )
        raise AssertionError(f"Unexpected HTTP call: {request.method} {url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(_transport)) as http_client:
        oauth_svc = GoogleOAuthService(
            client_id="cid",
            client_secret="csec",
            redirect_uri="http://localhost:8000/cb",
            http_client=http_client,
        )
        gmail_client = GmailAPIClient(
            session_provider=provider,
            cipher=cipher,
            oauth_service=oauth_svc,
            http_client=http_client,
            clock=clock,
        )
        send_queue = JitteredSendQueueService(
            session_provider=provider,
            redis_client=fake_redis,
            gmail_client=gmail_client,
            memory_store=memory,
            cipher=cipher,
            clock=clock,
        )
        calendar_svc = GoogleCalendarService(
            session_provider=provider,
            cipher=cipher,
            oauth_service=oauth_svc,
            http_client=http_client,
            clock=clock,
        )
        reply_prep = ReplyPrepService(calendar_service=calendar_svc)
        reply_handler = ReplyBriefActionHandler(
            gmail_client=gmail_client,
            memory_store=memory,
            session_provider=provider,
            redis_client=fake_redis,
            clock=clock,
        )
        adapters = AdapterRegistry()
        adapters.register(
            TelegramAdapter(bot_token="tg_tok", webhook_secret="tg_sec", http_client=http_client)
        )

        watcher = GmailInboxWatcherService(
            session_provider=provider,
            memory_store=memory,
            gmail_client=gmail_client,
            send_queue=send_queue,
            reply_prep=reply_prep,
            contact_waterfall=ContactWaterfallService(),
            cipher=cipher,
            redis_client=fake_redis,
            adapters=adapters,
            identity_store=identity_store,
            reply_brief_handler=reply_handler,
            clock=clock,
        )
        worker = InboxWatcherWorker(watcher=watcher)

        # First poll: cold start seeds historyId=100 AND checks active thread -> catches reply!
        summary = await worker.run_once(now=now + timedelta(hours=1))
        assert summary.founder_replies == 1
        assert summary.threads_polled == 1
        assert history_calls == 0

        # Verify thread marked REPLIED & pending follow-ups cancelled in both SQL and Redis!
        async with provider.acquire() as session:
            reloaded, _, _ = await ApplicationLedgerRepository(session).get_thread_with_history(
                user_id=user.id, workspace_id=ws.id, thread_id=thread.id
            )
            assert reloaded.status == EmailThreadStatus.REPLIED.value
            assert reloaded.next_followup_at is None
            assert reloaded.last_checked_msg_id == "gm_rep_1"

        assert await fake_redis.zscore("send_queue:due", queued_job_id) is None
        cancelled_job = QueuedEmailJob.model_validate_json(
            await fake_redis.get(f"send_queue:job:{queued_job_id}")
        )
        assert cancelled_job.status == SendJobStatus.CANCELLED

        # Verify Telegram Reply Prep Brief alert pushed with busy 10 AM slot excluded & 2 buttons!
        assert len(sent_tg_cards) == 1
        tg_text = sent_tg_cards[0]["text"]
        assert "60-Second Reply Prep Brief" in tg_text
        assert "Raised $4M Seed" in tg_text
        assert "3 Likely Questions" in tg_text
        assert "10:00 AM" not in tg_text
        assert "2:00 PM" in tg_text
        assert "<b>" in tg_text  # adapter-level highlighting only

        # Cross-tenant guard: User B cannot send User A's one-tap reply draft!
        hitl_service = OutreachHITLService(
            drafter=ZeroSlopDrafterService(
                session_provider=provider,
                memory_store=memory,
                micro_audit=MicroAuditService(crawler=_FakeCrawler()),  # type: ignore[arg-type]
            ),
            raw_store=raw_store,
            session_provider=provider,
            checkpointer=MemorySaver(),
        )
        bridge = OutreachHITLChannelBridge(
            hitl_service=hitl_service,
            session_registry=InMemoryHITLSessionRegistry(),
            session_provider=provider,
            adapters=adapters,
            identity_store=identity_store,
            reply_brief_handler=reply_handler,
        )
        with pytest.raises(TenantAccessError):
            await bridge.handle_button_action(
                NormalizedInboundEvent(
                    event_id="evt_bad_rep",
                    channel=ChannelType.TELEGRAM,
                    tenant_id=str(uuid.uuid4()),
                    external_user_id="999",
                    chat_id="999",
                    kind=InboundEventKind.BUTTON_ACTION,
                    action_id=ReplyBriefActionId.SEND_REPLY_1.value,
                    action_value=f"{thread.id}:1",
                )
            )
        assert len(sent_gmail_payloads) == 0

        # Legitimate user taps Send Reply #1 -> sends in-thread via Gmail!
        reply_card = await bridge.handle_button_action(
            NormalizedInboundEvent(
                event_id="evt_ok_rep",
                channel=ChannelType.TELEGRAM,
                tenant_id=str(user.id),
                workspace_id=str(ws.id),
                external_user_id="777",
                chat_id="777",
                message_id="501",
                kind=InboundEventKind.BUTTON_ACTION,
                action_id=ReplyBriefActionId.SEND_REPLY_1.value,
                action_value=f"{thread.id}:1",
            )
        )
        assert reply_card is not None
        assert "Reply Sent" in reply_card.title
        assert reply_card.target_message_id is None
        assert reply_card.thread_id == "501"
        assert len(sent_gmail_payloads) == 1
        assert sent_gmail_payloads[0]["threadId"] == "gm_th_1"
        raw_bytes = base64.urlsafe_b64decode(sent_gmail_payloads[0]["raw"] + "==")
        parsed_mime = email.message_from_bytes(raw_bytes, policy=email.policy.default)
        assert parsed_mime["In-Reply-To"] == "<founder-reply-1@acmedb.dev>"
        decoded_body = parsed_mime.get_content()
        assert "2:00 PM" in decoded_body


@pytest.mark.asyncio
async def test_case2_user_manual_reply_takeover_cancels_automated_followups(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    now = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    clock = _MutableClock(now)
    seeded = await _seed_active_thread(session_factory, now=now, with_calendar_scope=False)
    provider: AsyncSessionProvider = seeded["provider"]
    cipher: TokenCipher = seeded["cipher"]
    memory: TenantMemoryStore = seeded["memory"]
    user = seeded["user"]
    ws = seeded["workspace"]
    startup = seeded["startup"]
    lead = seeded["lead"]
    thread = seeded["thread"]

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    queued_job_id = await _queue_followup_job_in_redis(
        fake_redis,
        user_id=user.id,
        workspace_id=ws.id,
        lead_id=lead.id,
        startup_id=startup.id,
        thread_id=thread.id,
        now=now,
    )

    def _transport(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "oauth2.googleapis.com/token" in url:
            return httpx.Response(
                200,
                json={"access_token": "acc_refreshed", "expires_in": 3600, "token_type": "Bearer"},
            )
        if "/gmail/v1/users/me/profile" in url:
            return httpx.Response(
                200, json={"emailAddress": "candidate@gmail.com", "historyId": "200"}
            )
        if "/gmail/v1/users/me/threads/gm_th_1" in url:
            return httpx.Response(
                200,
                json={
                    "id": "gm_th_1",
                    "messages": [
                        {
                            "id": "gm_sent_0",
                            "threadId": "gm_th_1",
                            "payload": {
                                "headers": [{"name": "From", "value": "candidate@gmail.com"}]
                            },
                        },
                        {
                            "id": "gm_user_manual_77",
                            "threadId": "gm_th_1",
                            "labelIds": ["SENT"],
                            "payload": {
                                "mimeType": "text/plain",
                                "headers": [
                                    {
                                        "name": "From",
                                        "value": "Candidate Dev <candidate@gmail.com>",
                                    },
                                    {
                                        "name": "Subject",
                                        "value": "Re: Rust storage engine for AcmeDB",
                                    },
                                    {
                                        "name": "Message-ID",
                                        "value": "<manual-gmail-77@mail.gmail.com>",
                                    },
                                ],
                                "body": {
                                    "data": _b64url(
                                        "Hey Alice, quick personal follow-up from my phone!"
                                    )
                                },
                            },
                        },
                    ],
                },
            )
        raise AssertionError(f"Unexpected HTTP call: {request.method} {url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(_transport)) as http_client:
        oauth_svc = GoogleOAuthService(
            client_id="cid",
            client_secret="csec",
            redirect_uri="http://localhost:8000/cb",
            http_client=http_client,
        )
        gmail_client = GmailAPIClient(
            session_provider=provider,
            cipher=cipher,
            oauth_service=oauth_svc,
            http_client=http_client,
            clock=clock,
        )
        send_queue = JitteredSendQueueService(
            session_provider=provider,
            redis_client=fake_redis,
            gmail_client=gmail_client,
            memory_store=memory,
            cipher=cipher,
            clock=clock,
        )
        watcher = GmailInboxWatcherService(
            session_provider=provider,
            memory_store=memory,
            gmail_client=gmail_client,
            send_queue=send_queue,
            reply_prep=ReplyPrepService(
                calendar_service=GoogleCalendarService(
                    session_provider=provider,
                    cipher=cipher,
                    oauth_service=oauth_svc,
                    http_client=http_client,
                    clock=clock,
                )
            ),
            contact_waterfall=ContactWaterfallService(),
            cipher=cipher,
            redis_client=fake_redis,
            clock=clock,
        )

        summary = await watcher.run_once(now=now + timedelta(hours=2))
        assert summary.manual_takeovers == 1

        async with provider.acquire() as session:
            reloaded, _, _ = await ApplicationLedgerRepository(session).get_thread_with_history(
                user_id=user.id, workspace_id=ws.id, thread_id=thread.id
            )
            assert reloaded.status == EmailThreadStatus.USER_HANDLING.value
            assert reloaded.next_followup_at is None

            due = await ApplicationLedgerRepository(session).list_due_followup_threads(
                now=now + timedelta(days=10)
            )
            assert due == []

        assert await fake_redis.zscore("send_queue:due", queued_job_id) is None


@pytest.mark.asyncio
async def test_case3_ooo_paused_reschedules_and_resumes_after_return_date_plus_one(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    now = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    clock = _MutableClock(now)
    seeded = await _seed_active_thread(session_factory, now=now, with_calendar_scope=False)
    provider: AsyncSessionProvider = seeded["provider"]
    cipher: TokenCipher = seeded["cipher"]
    memory: TenantMemoryStore = seeded["memory"]
    user = seeded["user"]
    ws = seeded["workspace"]
    thread = seeded["thread"]

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)

    def _transport(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "oauth2.googleapis.com/token" in url:
            return httpx.Response(
                200,
                json={"access_token": "acc_refreshed", "expires_in": 3600, "token_type": "Bearer"},
            )
        if "/gmail/v1/users/me/profile" in url:
            return httpx.Response(
                200, json={"emailAddress": "candidate@gmail.com", "historyId": "300"}
            )
        if "/gmail/v1/users/me/history" in url:
            return httpx.Response(200, json={"historyId": "301", "history": []})
        if "/gmail/v1/users/me/threads/gm_th_1" in url:
            return httpx.Response(
                200,
                json={
                    "id": "gm_th_1",
                    "messages": [
                        {
                            "id": "gm_sent_0",
                            "threadId": "gm_th_1",
                            "payload": {
                                "headers": [{"name": "From", "value": "candidate@gmail.com"}]
                            },
                        },
                        {
                            "id": "gm_ooo_1",
                            "threadId": "gm_th_1",
                            "internalDate": str(
                                int((now + timedelta(minutes=5)).timestamp() * 1000)
                            ),
                            "payload": {
                                "mimeType": "text/plain",
                                "headers": [
                                    {"name": "From", "value": "alice@acmedb.dev"},
                                    {
                                        "name": "Subject",
                                        "value": "Automatic reply: Rust storage engine",
                                    },
                                    {"name": "Auto-Submitted", "value": "auto-replied"},
                                ],
                                "body": {
                                    "data": _b64url(
                                        "Thanks for your email! I am out of the office "
                                        "from Dec 10 to Dec 17 and will respond when I return."
                                    )
                                },
                            },
                        },
                    ],
                },
            )
        raise AssertionError(f"Unexpected HTTP call: {request.method} {url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(_transport)) as http_client:
        oauth_svc = GoogleOAuthService(
            client_id="cid",
            client_secret="csec",
            redirect_uri="http://localhost:8000/cb",
            http_client=http_client,
        )
        gmail_client = GmailAPIClient(
            session_provider=provider,
            cipher=cipher,
            oauth_service=oauth_svc,
            http_client=http_client,
            clock=clock,
        )
        send_queue = JitteredSendQueueService(
            session_provider=provider,
            redis_client=fake_redis,
            gmail_client=gmail_client,
            memory_store=memory,
            cipher=cipher,
            clock=clock,
        )
        watcher = GmailInboxWatcherService(
            session_provider=provider,
            memory_store=memory,
            gmail_client=gmail_client,
            send_queue=send_queue,
            reply_prep=ReplyPrepService(
                calendar_service=GoogleCalendarService(
                    session_provider=provider,
                    cipher=cipher,
                    oauth_service=oauth_svc,
                    http_client=http_client,
                    clock=clock,
                )
            ),
            contact_waterfall=ContactWaterfallService(),
            cipher=cipher,
            redis_client=fake_redis,
            clock=clock,
        )

        summary = await watcher.run_once(now=now + timedelta(minutes=10))
        assert summary.ooo_paused == 1

        async with provider.acquire() as session:
            reloaded, _, _ = await ApplicationLedgerRepository(session).get_thread_with_history(
                user_id=user.id, workspace_id=ws.id, thread_id=thread.id
            )
            assert reloaded.status == EmailThreadStatus.OOO_PAUSED.value
            assert reloaded.ooo_return_date is not None
            assert reloaded.ooo_return_date.date().isoformat() == "2026-12-17"
            assert reloaded.next_followup_at is not None
            assert reloaded.next_followup_at.date().isoformat() == "2026-12-18"

            # Before Dec 18, no follow-up is due
            assert (
                await ApplicationLedgerRepository(session).list_due_followup_threads(
                    now=datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
                )
                == []
            )

        # Once Dec 18 arrives (return_date + 1 day), FollowUpEngine resumes OOO_PAUSED -> ACTIVE!
        dec_18 = datetime(2026, 12, 18, 16, 0, tzinfo=UTC)
        clock.now = dec_18
        summary_resume = await watcher.run_once(now=dec_18)
        assert summary_resume.history_syncs == 1
        assert summary_resume.ooo_resumed == 1

        followup_engine = FollowUpEngineService(
            session_provider=provider,
            memory_store=memory,
            send_queue=send_queue,
            redis_client=fake_redis,
            clock=clock,
        )
        followup_draft = await followup_engine.generate_for_thread(
            user_id=user.id,
            workspace_id=ws.id,
            thread_id=thread.id,
        )
        assert followup_draft.sequence_step == 1
        assert followup_draft.proof_id_used == "gh_raft"


@pytest.mark.asyncio
async def test_case4_bounce_global_invalidation_cofounder_lookup_and_replacement_hitl(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    now = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    clock = _MutableClock(now)
    seeded = await _seed_active_thread(session_factory, now=now, with_calendar_scope=False)
    provider: AsyncSessionProvider = seeded["provider"]
    cipher: TokenCipher = seeded["cipher"]
    memory: TenantMemoryStore = seeded["memory"]
    raw_store: InMemoryStore = seeded["raw_store"]
    user = seeded["user"]
    ws = seeded["workspace"]
    lead = seeded["lead"]
    thread = seeded["thread"]

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    identity_store = InMemoryChannelIdentityStore(cipher)
    await identity_store.bind_channel_user(
        TenantBinding(
            channel=ChannelType.TELEGRAM,
            external_chat_id="888",
            external_user_id="888",
            tenant_id=str(user.id),
            workspace_id=str(ws.id),
        )
    )

    tg_cards: list[dict[str, Any]] = []
    sent_gmail_payloads: list[dict[str, Any]] = []

    def _transport(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "api.telegram.org" in url:
            tg_cards.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 601}})
        if "/gmail/v1/users/me/profile" in url:
            return httpx.Response(
                200, json={"emailAddress": "candidate@gmail.com", "historyId": "400"}
            )
        if "/gmail/v1/users/me/threads/gm_th_1" in url:
            return httpx.Response(
                200,
                json={
                    "id": "gm_th_1",
                    "messages": [
                        {
                            "id": "gm_sent_0",
                            "threadId": "gm_th_1",
                            "payload": {
                                "headers": [{"name": "From", "value": "candidate@gmail.com"}]
                            },
                        },
                        {
                            "id": "gm_bounce_1",
                            "threadId": "gm_th_1",
                            "payload": {
                                "mimeType": "multipart/report",
                                "headers": [
                                    {
                                        "name": "From",
                                        "value": (
                                            "Mail Delivery Subsystem <mailer-daemon@googlemail.com>"
                                        ),
                                    },
                                    {
                                        "name": "Subject",
                                        "value": "Delivery Status Notification (Failure)",
                                    },
                                    {
                                        "name": "Content-Type",
                                        "value": "multipart/report; report-type=delivery-status",
                                    },
                                    {"name": "X-Failed-Recipients", "value": "alice@acmedb.dev"},
                                ],
                                "parts": [
                                    {
                                        "mimeType": "message/delivery-status",
                                        "body": {
                                            "data": _b64url(
                                                "Final-Recipient: rfc822; alice@acmedb.dev\n"
                                                "Status: 5.1.1"
                                            )
                                        },
                                    }
                                ],
                            },
                        },
                    ],
                },
            )
        if "/gmail/v1/users/me/messages/send" in url:
            sent_gmail_payloads.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(
                200, json={"id": "gm_recovered_1", "threadId": "gm_th_recovered_2"}
            )
        if "/gmail/v1/users/me/messages/gm_recovered_1" in url:
            return httpx.Response(
                200,
                json={
                    "id": "gm_recovered_1",
                    "payload": {"headers": [{"name": "Message-ID", "value": "<rec-1@gmail.com>"}]},
                },
            )
        raise AssertionError(f"Unexpected HTTP call: {request.method} {url}")

    cofounder_provider = _FakeContactProvider(
        [
            ContactCandidate(
                full_name="Bob CoFounder",
                role_title="CTO",
                contact_email="bob@acmedb.dev",
                email_source="https://acmedb.dev/about",
                provider_name="fake_enrichment",
                verification_status=VerificationStatus.VERIFIED,
            )
        ]
    )
    waterfall = ContactWaterfallService(
        providers=[cofounder_provider],
        verifier=_AlwaysVerifiedVerifier(),
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_transport)) as http_client:
        oauth_svc = GoogleOAuthService(
            client_id="cid",
            client_secret="csec",
            redirect_uri="http://localhost:8000/cb",
            http_client=http_client,
        )
        gmail_client = GmailAPIClient(
            session_provider=provider,
            cipher=cipher,
            oauth_service=oauth_svc,
            http_client=http_client,
            clock=clock,
        )
        send_queue = JitteredSendQueueService(
            session_provider=provider,
            redis_client=fake_redis,
            gmail_client=gmail_client,
            memory_store=memory,
            cipher=cipher,
            min_jitter_seconds=0,
            max_jitter_seconds=0,
            clock=clock,
        )
        adapters = AdapterRegistry()
        adapters.register(
            TelegramAdapter(bot_token="tg_tok", webhook_secret="tg_sec", http_client=http_client)
        )

        hitl_service = OutreachHITLService(
            drafter=ZeroSlopDrafterService(
                session_provider=provider,
                memory_store=memory,
                micro_audit=MicroAuditService(crawler=_FakeCrawler()),  # type: ignore[arg-type]
            ),
            raw_store=raw_store,
            session_provider=provider,
            checkpointer=MemorySaver(),
            send_dispatcher=send_queue.enqueue_from_hitl,
        )
        bridge = OutreachHITLChannelBridge(
            hitl_service=hitl_service,
            session_registry=InMemoryHITLSessionRegistry(),
            session_provider=provider,
            adapters=adapters,
            identity_store=identity_store,
        )

        watcher = GmailInboxWatcherService(
            session_provider=provider,
            memory_store=memory,
            gmail_client=gmail_client,
            send_queue=send_queue,
            reply_prep=ReplyPrepService(
                calendar_service=GoogleCalendarService(
                    session_provider=provider,
                    cipher=cipher,
                    oauth_service=oauth_svc,
                    http_client=http_client,
                    clock=clock,
                )
            ),
            contact_waterfall=waterfall,
            cipher=cipher,
            redis_client=fake_redis,
            adapters=adapters,
            identity_store=identity_store,
            draft_presenter=bridge,
            clock=clock,
        )

        summary = await watcher.run_once(now=now + timedelta(minutes=20))
        assert summary.bounces_detected == 1
        assert summary.bounces_recovered == 1
        assert cofounder_provider.calls == 1

        # Verify alice@acmedb.dev is globally bounced & lead switched to bob@acmedb.dev
        async with provider.acquire() as session:
            startup_repo = SharedStartupRepository(session)
            assert await startup_repo.is_email_bounced("alice@acmedb.dev") is True
            reloaded_lead = await ApplicationLedgerRepository(session).get_lead(
                user_id=user.id, workspace_id=ws.id, lead_id=lead.id
            )
            assert reloaded_lead is not None
            assert reloaded_lead.status == LeadStatus.DRAFT_READY.value
            assert reloaded_lead.langgraph_thread_id is not None
            assert reloaded_lead.langgraph_thread_id.startswith(f"lead_{lead.id}:bounce:")

        # Replacement approval card was pushed to Telegram for Bob CoFounder!
        assert len(tg_cards) == 1
        assert "bob@acmedb.dev" in tg_cards[0]["text"]

        # User approves replacement card -> enqueues & dispatches to bob@acmedb.dev!
        approved = await hitl_service.resume_review(
            user_id=user.id,
            workspace_id=ws.id,
            lead_id=lead.id,
            decision="send it",
        )
        assert approved.status == "APPROVED_FOR_SEND"
        assert isinstance(approved.approved_send, ApprovedSendPayload)
        assert approved.approved_send.recipient_email == "bob@acmedb.dev"

        send_res = await send_queue.process_due_jobs(now=now + timedelta(minutes=25))
        assert send_res.jobs_sent == 1
        assert len(sent_gmail_payloads) == 1

        async with provider.acquire() as session:
            recovered_thread, _, history = await ApplicationLedgerRepository(
                session
            ).get_thread_with_history(user_id=user.id, workspace_id=ws.id, thread_id=thread.id)
            assert recovered_thread.status == EmailThreadStatus.ACTIVE.value
            assert recovered_thread.contact_email == "bob@acmedb.dev"
            assert recovered_thread.gmail_thread_id == "gm_th_recovered_2"
            assert len(history) == 2


@pytest.mark.asyncio
async def test_history_404_fallback_and_manual_send_social_fallback_after_followup_1(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    now = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    clock = _MutableClock(now)
    seeded = await _seed_active_thread(
        session_factory, now=now, with_calendar_scope=False, with_social_links=True
    )
    provider: AsyncSessionProvider = seeded["provider"]
    cipher: TokenCipher = seeded["cipher"]
    memory: TenantMemoryStore = seeded["memory"]
    user = seeded["user"]
    ws = seeded["workspace"]
    startup = seeded["startup"]
    lead = seeded["lead"]

    # Record Follow-Up #1 sent at Day +3
    fup1_at = now + timedelta(days=3)
    async with provider.acquire() as session:
        await ApplicationLedgerRepository(session).record_sent_email(
            user_id=user.id,
            workspace_id=ws.id,
            lead_id=lead.id,
            startup_id=startup.id,
            contact_email="alice@acmedb.dev",
            gmail_thread_id="gm_th_1",
            gmail_message_id="gm_fup_1",
            rfc_message_id_header="<fup-1@gmail.com>",
            subject="Re: Rust storage engine for AcmeDB",
            plain_body="Bump with Raft project",
            proof_points_used=["gh_raft"],
            next_followup_at=fup1_at + timedelta(days=4),
            sent_at=fup1_at,
        )

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    # Seed stale historyId to verify 404 fallback
    await fake_redis.set(f"inbox_watcher:history_id:{user.id}:candidate@gmail.com", "old_999")

    identity_store = InMemoryChannelIdentityStore(cipher)
    await identity_store.bind_channel_user(
        TenantBinding(
            channel=ChannelType.TELEGRAM,
            external_chat_id="555",
            external_user_id="555",
            tenant_id=str(user.id),
            workspace_id=str(ws.id),
        )
    )

    tg_cards: list[dict[str, Any]] = []

    def _transport(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "api.telegram.org" in url:
            tg_cards.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 701}})
        if "/gmail/v1/users/me/history" in url:
            return httpx.Response(404, json={"error": {"code": 404, "message": "History expired"}})
        if "/gmail/v1/users/me/profile" in url:
            return httpx.Response(
                200, json={"emailAddress": "candidate@gmail.com", "historyId": "950"}
            )
        if "/gmail/v1/users/me/threads/gm_th_1" in url:
            return httpx.Response(
                200,
                json={
                    "id": "gm_th_1",
                    "messages": [
                        {
                            "id": "gm_sent_0",
                            "threadId": "gm_th_1",
                            "payload": {
                                "headers": [{"name": "From", "value": "candidate@gmail.com"}]
                            },
                        },
                        {
                            "id": "gm_fup_1",
                            "threadId": "gm_th_1",
                            "payload": {
                                "headers": [{"name": "From", "value": "candidate@gmail.com"}]
                            },
                        },
                    ],
                },
            )
        raise AssertionError(f"Unexpected HTTP call: {request.method} {url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(_transport)) as http_client:
        oauth_svc = GoogleOAuthService(
            client_id="cid",
            client_secret="csec",
            redirect_uri="http://localhost:8000/cb",
            http_client=http_client,
        )
        gmail_client = GmailAPIClient(
            session_provider=provider,
            cipher=cipher,
            oauth_service=oauth_svc,
            http_client=http_client,
            clock=clock,
        )
        send_queue = JitteredSendQueueService(
            session_provider=provider,
            redis_client=fake_redis,
            gmail_client=gmail_client,
            memory_store=memory,
            cipher=cipher,
            clock=clock,
        )
        adapters = AdapterRegistry()
        adapters.register(
            TelegramAdapter(bot_token="tg_tok", webhook_secret="tg_sec", http_client=http_client)
        )
        watcher = GmailInboxWatcherService(
            session_provider=provider,
            memory_store=memory,
            gmail_client=gmail_client,
            send_queue=send_queue,
            reply_prep=ReplyPrepService(
                calendar_service=GoogleCalendarService(
                    session_provider=provider,
                    cipher=cipher,
                    oauth_service=oauth_svc,
                    http_client=http_client,
                    clock=clock,
                )
            ),
            contact_waterfall=ContactWaterfallService(),
            cipher=cipher,
            redis_client=fake_redis,
            adapters=adapters,
            identity_store=identity_store,
            social_fallback_delay_days=2,
            clock=clock,
        )

        # Day +5 (2 days after Follow-Up #1): 404 history recovers & Social Fallback triggers!
        day5 = fup1_at + timedelta(days=2)
        summary = await watcher.run_once(now=day5)
        assert summary.threads_polled == 1
        assert summary.social_fallbacks_sent == 1
        assert (
            await fake_redis.get(f"inbox_watcher:history_id:{user.id}:candidate@gmail.com") == "950"
        )

        assert len(tg_cards) == 1
        assert "Social Fallback DM" in tg_cards[0]["text"]
        keyboard = tg_cards[0]["reply_markup"]["inline_keyboard"]
        urls = [btn["url"] for row in keyboard for btn in row]
        assert "https://linkedin.com/in/alice-founder" in urls
        assert "https://x.com/alice_acmedb" in urls

        # Second poll does NOT duplicate Social Fallback DM
        summary2 = await watcher.run_once(now=day5 + timedelta(hours=1))
        assert summary2.social_fallbacks_sent == 0
        assert len(tg_cards) == 1


@pytest.mark.asyncio
async def test_ooo_missing_date_fallback_and_bounce_no_secondary_contact(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    now = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    clock = _MutableClock(now)
    seeded = await _seed_active_thread(session_factory, now=now, with_calendar_scope=False)
    provider: AsyncSessionProvider = seeded["provider"]
    cipher: TokenCipher = seeded["cipher"]
    memory: TenantMemoryStore = seeded["memory"]
    user = seeded["user"]
    ws = seeded["workspace"]
    thread = seeded["thread"]

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    identity_store = InMemoryChannelIdentityStore(cipher)
    await identity_store.bind_channel_user(
        TenantBinding(
            channel=ChannelType.TELEGRAM,
            external_chat_id="666",
            external_user_id="666",
            tenant_id=str(user.id),
            workspace_id=str(ws.id),
        )
    )

    tg_cards: list[dict[str, Any]] = []
    mode_flag = {"bounce": False}

    def _transport(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "api.telegram.org" in url:
            tg_cards.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 801}})
        if "/gmail/v1/users/me/profile" in url:
            return httpx.Response(
                200, json={"emailAddress": "candidate@gmail.com", "historyId": "600"}
            )
        if "/gmail/v1/users/me/history" in url:
            return httpx.Response(
                200,
                json={
                    "historyId": "602",
                    "history": [
                        {"messagesAdded": [{"message": {"id": "gm_x", "threadId": "gm_th_1"}}]}
                    ],
                },
            )
        if "/gmail/v1/users/me/threads/gm_th_1" in url:
            if not mode_flag["bounce"]:
                return httpx.Response(
                    200,
                    json={
                        "id": "gm_th_1",
                        "messages": [
                            {
                                "id": "gm_sent_0",
                                "threadId": "gm_th_1",
                                "payload": {
                                    "headers": [{"name": "From", "value": "candidate@gmail.com"}]
                                },
                            },
                            {
                                "id": "gm_ooo_nodate",
                                "threadId": "gm_th_1",
                                "internalDate": str(int(now.timestamp() * 1000)),
                                "payload": {
                                    "mimeType": "text/plain",
                                    "headers": [
                                        {"name": "From", "value": "alice@acmedb.dev"},
                                        {"name": "Auto-Submitted", "value": "auto-replied"},
                                    ],
                                    "body": {
                                        "data": _b64url(
                                            "I am currently out of office with limited email."
                                        )
                                    },
                                },
                            },
                        ],
                    },
                )
            return httpx.Response(
                200,
                json={
                    "id": "gm_th_1",
                    "messages": [
                        {
                            "id": "gm_sent_0",
                            "threadId": "gm_th_1",
                            "payload": {
                                "headers": [{"name": "From", "value": "candidate@gmail.com"}]
                            },
                        },
                        {
                            "id": "gm_bounce_none",
                            "threadId": "gm_th_1",
                            "payload": {
                                "mimeType": "text/plain",
                                "headers": [
                                    {"name": "From", "value": "mailer-daemon@googlemail.com"},
                                    {"name": "Subject", "value": "Address not found"},
                                    {"name": "X-Failed-Recipients", "value": "alice@acmedb.dev"},
                                ],
                                "body": {"data": _b64url("550 5.1.1 Address not found")},
                            },
                        },
                    ],
                },
            )
        raise AssertionError(f"Unexpected HTTP call: {request.method} {url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(_transport)) as http_client:
        oauth_svc = GoogleOAuthService(
            client_id="cid",
            client_secret="csec",
            redirect_uri="http://localhost:8000/cb",
            http_client=http_client,
        )
        gmail_client = GmailAPIClient(
            session_provider=provider,
            cipher=cipher,
            oauth_service=oauth_svc,
            http_client=http_client,
            clock=clock,
        )
        send_queue = JitteredSendQueueService(
            session_provider=provider,
            redis_client=fake_redis,
            gmail_client=gmail_client,
            memory_store=memory,
            cipher=cipher,
            clock=clock,
        )
        adapters = AdapterRegistry()
        adapters.register(
            TelegramAdapter(bot_token="tg_tok", webhook_secret="tg_sec", http_client=http_client)
        )
        watcher = GmailInboxWatcherService(
            session_provider=provider,
            memory_store=memory,
            gmail_client=gmail_client,
            send_queue=send_queue,
            reply_prep=ReplyPrepService(
                calendar_service=GoogleCalendarService(
                    session_provider=provider,
                    cipher=cipher,
                    oauth_service=oauth_svc,
                    http_client=http_client,
                    clock=clock,
                )
            ),
            contact_waterfall=ContactWaterfallService(),
            cipher=cipher,
            redis_client=fake_redis,
            adapters=adapters,
            identity_store=identity_store,
            ooo_default_pause_days=7,
            clock=clock,
        )

        # 1. OOO with NO return date defaults to +7 days return + 1 day follow-up (+8 days)
        s1 = await watcher.run_once(now=now + timedelta(minutes=5))
        assert s1.ooo_paused == 1
        async with provider.acquire() as session:
            reloaded, _, _ = await ApplicationLedgerRepository(session).get_thread_with_history(
                user_id=user.id, workspace_id=ws.id, thread_id=thread.id
            )
            assert reloaded.status == EmailThreadStatus.OOO_PAUSED.value
            assert reloaded.ooo_return_date is not None
            assert reloaded.ooo_return_date.date().isoformat() == "2026-12-08"
            assert reloaded.next_followup_at is not None
            assert reloaded.next_followup_at.date().isoformat() == "2026-12-09"

        # 2. Bounce while OOO_PAUSED with NO secondary contact sends Bounce Alert card
        mode_flag["bounce"] = True
        s2 = await watcher.run_once(now=now + timedelta(minutes=15))
        assert s2.bounces_detected == 1
        assert s2.bounces_recovered == 0
        assert len(tg_cards) == 1
        assert "Bounce Alert" in tg_cards[0]["text"]
        assert "alice@acmedb.dev" in tg_cards[0]["text"]


class _StubJSONClient:
    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[str, str]] = []

    async def complete_json(self, *, system_prompt: str, user_prompt: str) -> str:
        self.calls.append((system_prompt, user_prompt))
        if not self._responses:
            return "{}"
        return self._responses.pop(0)


@pytest.mark.asyncio
async def test_llm_reply_prep_brief_and_ambiguous_ooo_classifier(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    now = datetime(2026, 12, 4, 18, 0, tzinfo=UTC)
    clock = _MutableClock(now)
    seeded = await _seed_active_thread(session_factory, now=now, with_calendar_scope=False)
    provider: AsyncSessionProvider = seeded["provider"]
    cipher: TokenCipher = seeded["cipher"]
    memory: TenantMemoryStore = seeded["memory"]
    user = seeded["user"]
    ws = seeded["workspace"]
    thread = seeded["thread"]

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    identity_store = InMemoryChannelIdentityStore(cipher)
    await identity_store.bind_channel_user(
        TenantBinding(
            channel=ChannelType.TELEGRAM,
            external_chat_id="321",
            external_user_id="321",
            tenant_id=str(user.id),
            workspace_id=str(ws.id),
        )
    )
    tg_cards: list[dict[str, Any]] = []
    mode_flag = {"step": "ooo"}

    def _transport(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "api.telegram.org" in url:
            tg_cards.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 901}})
        if "/gmail/v1/users/me/profile" in url:
            return httpx.Response(
                200, json={"emailAddress": "candidate@gmail.com", "historyId": "700"}
            )
        if "/gmail/v1/users/me/history" in url:
            return httpx.Response(
                200,
                json={
                    "historyId": "702",
                    "history": [
                        {"messagesAdded": [{"message": {"id": "gm_msg_2", "threadId": "gm_th_1"}}]}
                    ],
                },
            )
        if "/gmail/v1/users/me/threads/gm_th_1" in url:
            if mode_flag["step"] == "ooo":
                return httpx.Response(
                    200,
                    json={
                        "id": "gm_th_1",
                        "messages": [
                            {
                                "id": "gm_sent_0",
                                "threadId": "gm_th_1",
                                "payload": {
                                    "headers": [{"name": "From", "value": "candidate@gmail.com"}]
                                },
                            },
                            {
                                "id": "gm_ambig_ooo",
                                "threadId": "gm_th_1",
                                "internalDate": str(int(now.timestamp() * 1000)),
                                "payload": {
                                    "mimeType": "text/plain",
                                    "headers": [
                                        {"name": "From", "value": "alice@acmedb.dev"},
                                        {"name": "Subject", "value": "Re: AcmeDB"},
                                    ],
                                    "body": {
                                        "data": _b64url(
                                            "Traveling off-grid in Patagonia, slow to check inbox."
                                        )
                                    },
                                },
                            },
                        ],
                    },
                )
            return httpx.Response(
                200,
                json={
                    "id": "gm_th_1",
                    "messages": [
                        {
                            "id": "gm_sent_0",
                            "threadId": "gm_th_1",
                            "payload": {
                                "headers": [{"name": "From", "value": "candidate@gmail.com"}]
                            },
                        },
                        {
                            "id": "gm_ambig_ooo",
                            "threadId": "gm_th_1",
                            "payload": {"headers": [{"name": "From", "value": "alice@acmedb.dev"}]},
                        },
                        {
                            "id": "gm_real_rep",
                            "threadId": "gm_th_1",
                            "internalDate": str(int((now + timedelta(days=15)).timestamp() * 1000)),
                            "payload": {
                                "mimeType": "text/plain",
                                "headers": [
                                    {"name": "From", "value": "alice@acmedb.dev"},
                                    {"name": "Subject", "value": "Re: AcmeDB"},
                                    {"name": "Message-ID", "value": "<real-rep@acmedb.dev>"},
                                ],
                                "body": {
                                    "data": _b64url(
                                        "Back now — really liked your Bitcask repo. Free to chat?"
                                    )
                                },
                            },
                        },
                    ],
                },
            )
        raise AssertionError(f"Unexpected HTTP call: {request.method} {url}")

    # LLM responses:
    # 1) Ambiguous OOO without RFC headers -> OOO_PAUSED with ISO return date 2026-12-18
    # 2) Real reply classifier -> FOUNDER_REPLY
    # 3) ReplyPrepService LLM JSON matching _REPLY_PREP_SYSTEM_PROMPT (NO `subject` field!)
    watcher_llm = _StubJSONClient(
        [
            json.dumps(
                {
                    "case": "OOO_PAUSED",
                    "ooo_return_date_iso": "2026-12-18",
                    "reason": "traveling_off_grid",
                }
            ),
            json.dumps({"case": "FOUNDER_REPLY", "ooo_return_date_iso": None, "reason": "reply"}),
        ]
    )
    reply_llm = _StubJSONClient(
        [
            json.dumps(
                {
                    "sentiment": "POSITIVE",
                    "company_summary": "AcmeDB builds a distributed Rust vector database.",
                    "latest_news_or_funding": "Closed $4M Seed led by Sequoia.",
                    "founder_context": "Alice Founder (CEO) recently wrote about Raft snapshots.",
                    "likely_questions": [
                        "How did you handle crash recovery in Bitcask?",
                        "What Rust async runtime are you most comfortable with?",
                        "When can you start?",
                    ],
                    "suggested_replies": [
                        {
                            "label": "LLM Slot Pitch",
                            "plain_body": (
                                "Hi Alice,\n\n"
                                "Glad to connect! Does Mon Dec 7, 10:00 AM EST work "
                                "for a 15-min call?"
                            ),
                        }
                    ],
                }
            )
        ]
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_transport)) as http_client:
        oauth_svc = GoogleOAuthService(
            client_id="cid",
            client_secret="csec",
            redirect_uri="http://localhost:8000/cb",
            http_client=http_client,
        )
        gmail_client = GmailAPIClient(
            session_provider=provider,
            cipher=cipher,
            oauth_service=oauth_svc,
            http_client=http_client,
            clock=clock,
        )
        send_queue = JitteredSendQueueService(
            session_provider=provider,
            redis_client=fake_redis,
            gmail_client=gmail_client,
            memory_store=memory,
            cipher=cipher,
            clock=clock,
        )
        adapters = AdapterRegistry()
        adapters.register(
            TelegramAdapter(bot_token="tg_tok", webhook_secret="tg_sec", http_client=http_client)
        )
        reply_prep = ReplyPrepService(
            calendar_service=GoogleCalendarService(
                session_provider=provider,
                cipher=cipher,
                oauth_service=oauth_svc,
                http_client=http_client,
                clock=clock,
            ),
            llm_client=reply_llm,
        )
        watcher = GmailInboxWatcherService(
            session_provider=provider,
            memory_store=memory,
            gmail_client=gmail_client,
            send_queue=send_queue,
            reply_prep=reply_prep,
            contact_waterfall=ContactWaterfallService(),
            cipher=cipher,
            redis_client=fake_redis,
            adapters=adapters,
            identity_store=identity_store,
            llm_client=watcher_llm,
            clock=clock,
        )

        # 1. Ambiguous OOO caught by LLM -> paused until Dec 19
        s1 = await watcher.run_once(now=now + timedelta(minutes=5))
        assert s1.ooo_paused == 1
        async with provider.acquire() as session:
            reloaded, _, _ = await ApplicationLedgerRepository(session).get_thread_with_history(
                user_id=user.id, workspace_id=ws.id, thread_id=thread.id
            )
            assert reloaded.status == EmailThreadStatus.OOO_PAUSED.value
            assert reloaded.next_followup_at is not None
            assert reloaded.next_followup_at.date().isoformat() == "2026-12-19"

        # 2. Real reply arrives -> LLM brief JSON validates WITHOUT `subject` & appends sign-off
        mode_flag["step"] = "reply"
        s2 = await watcher.run_once(now=now + timedelta(days=15))
        assert s2.founder_replies == 1
        assert len(tg_cards) == 1
        assert "LLM Slot Pitch" in tg_cards[0]["text"]
        assert "How did you handle crash recovery in Bitcask?" in tg_cards[0]["text"]
        assert "Candidate Dev" in tg_cards[0]["text"]


@pytest.mark.asyncio
async def test_deferred_history_id_on_error_and_trashed_msg_and_manual_after_reply(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    now = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    clock = _MutableClock(now)
    seeded = await _seed_active_thread(session_factory, now=now, with_calendar_scope=False)
    provider: AsyncSessionProvider = seeded["provider"]
    cipher: TokenCipher = seeded["cipher"]
    memory: TenantMemoryStore = seeded["memory"]
    user = seeded["user"]
    ws = seeded["workspace"]
    thread = seeded["thread"]

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    hkey = f"inbox_watcher:history_id:{user.id}:candidate@gmail.com"
    await fake_redis.set(hkey, "100")

    state = {"fail_thread": True}

    def _transport(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/gmail/v1/users/me/history" in url:
            return httpx.Response(
                200,
                json={
                    "historyId": "105",
                    "history": [
                        {"messagesAdded": [{"message": {"id": "gm_rep_1", "threadId": "gm_th_1"}}]}
                    ],
                },
            )
        if "/gmail/v1/users/me/threads/gm_th_1" in url:
            if state["fail_thread"]:
                return httpx.Response(503, json={"error": {"message": "temporary error"}})
            return httpx.Response(
                200,
                json={
                    "id": "gm_th_1",
                    "messages": [
                        # Trashed last_checked_msg_id ("gm_sent_0"): must still slice past it.
                        {
                            "id": "gm_sent_0",
                            "threadId": "gm_th_1",
                            "labelIds": ["TRASH"],
                            "payload": {
                                "headers": [{"name": "From", "value": "candidate@gmail.com"}]
                            },
                        },
                        # Founder replied, then user manually replied right after in same window.
                        {
                            "id": "gm_rep_1",
                            "threadId": "gm_th_1",
                            "payload": {
                                "mimeType": "text/plain",
                                "headers": [{"name": "From", "value": "alice@acmedb.dev"}],
                                "body": {"data": _b64url("Sounds good, let's chat!")},
                            },
                        },
                        {
                            "id": "gm_manual_after",
                            "threadId": "gm_th_1",
                            "payload": {
                                "mimeType": "text/plain",
                                "headers": [
                                    {"name": "From", "value": "candidate@gmail.com"},
                                    {"name": "Message-ID", "value": "<manual-after@gmail.com>"},
                                ],
                                "body": {"data": _b64url("Great! Just sent a calendar invite.")},
                            },
                        },
                    ],
                },
            )
        raise AssertionError(f"Unexpected HTTP call: {request.method} {url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(_transport)) as http_client:
        oauth_svc = GoogleOAuthService(
            client_id="cid",
            client_secret="csec",
            redirect_uri="http://localhost:8000/cb",
            http_client=http_client,
        )
        gmail_client = GmailAPIClient(
            session_provider=provider,
            cipher=cipher,
            oauth_service=oauth_svc,
            http_client=http_client,
            clock=clock,
        )
        send_queue = JitteredSendQueueService(
            session_provider=provider,
            redis_client=fake_redis,
            gmail_client=gmail_client,
            memory_store=memory,
            cipher=cipher,
            clock=clock,
        )
        watcher = GmailInboxWatcherService(
            session_provider=provider,
            memory_store=memory,
            gmail_client=gmail_client,
            send_queue=send_queue,
            reply_prep=ReplyPrepService(
                calendar_service=GoogleCalendarService(
                    session_provider=provider,
                    cipher=cipher,
                    oauth_service=oauth_svc,
                    http_client=http_client,
                    clock=clock,
                )
            ),
            contact_waterfall=ContactWaterfallService(),
            cipher=cipher,
            redis_client=fake_redis,
            clock=clock,
        )

        # Poll 1 fails with 503 -> historyId MUST NOT advance past "100"!
        s1 = await watcher.run_once(now=now + timedelta(minutes=5))
        assert s1.errors == 1
        assert await fake_redis.get(hkey) == "100"

        # Poll 2 succeeds -> advances historyId to "105" and detects manual takeover after reply
        state["fail_thread"] = False
        s2 = await watcher.run_once(now=now + timedelta(minutes=10))
        assert s2.errors == 0
        assert s2.manual_takeovers == 1
        assert s2.founder_replies == 0
        assert await fake_redis.get(hkey) == "105"
        async with provider.acquire() as session:
            reloaded, _, _ = await ApplicationLedgerRepository(session).get_thread_with_history(
                user_id=user.id, workspace_id=ws.id, thread_id=thread.id
            )
            assert reloaded.status == EmailThreadStatus.USER_HANDLING.value
            assert reloaded.last_checked_msg_id == "gm_manual_after"


@pytest.mark.asyncio
async def test_bounce_recovery_isolates_followup_references_and_social_fallback(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    now = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    clock = _MutableClock(now)
    seeded = await _seed_active_thread(session_factory, now=now, with_calendar_scope=False)
    provider: AsyncSessionProvider = seeded["provider"]
    cipher: TokenCipher = seeded["cipher"]
    memory: TenantMemoryStore = seeded["memory"]
    user = seeded["user"]
    ws = seeded["workspace"]
    startup = seeded["startup"]
    lead = seeded["lead"]
    thread = seeded["thread"]

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)

    # Simulate Alice receiving Follow-Up #1 at Day +3, THEN bouncing, then recovering to Bob.
    async with provider.acquire() as session:
        ledger = ApplicationLedgerRepository(session)
        startup_repo = SharedStartupRepository(session)
        await ledger.record_sent_email(
            user_id=user.id,
            workspace_id=ws.id,
            lead_id=lead.id,
            startup_id=startup.id,
            contact_email="alice@acmedb.dev",
            gmail_thread_id="gm_th_1",
            gmail_message_id="gm_alice_fup1",
            rfc_message_id_header="<alice-fup1@gmail.com>",
            subject="Re: Rust storage engine",
            plain_body="Alice bump",
            proof_points_used=["gh_raft"],
            next_followup_at=now + timedelta(days=7),
            sent_at=now + timedelta(days=3),
        )
        await ledger.mark_thread_bounced(
            user_id=user.id,
            workspace_id=ws.id,
            thread_id=thread.id,
            last_checked_msg_id="gm_bounce_alice",
        )
        await startup_repo.mark_contact_bounced("alice@acmedb.dev")
        bob = await startup_repo.upsert_contact(
            startup_id=startup.id,
            full_name="Bob CoFounder",
            role_title="CTO",
            contact_email="bob@acmedb.dev",
            email_source="https://acmedb.dev/team",
            verification_status=VerificationStatus.VERIFIED,
            linkedin_url="https://linkedin.com/in/bob-cofounder",
        )
        await ledger.prepare_lead_for_bounce_recovery(
            user_id=user.id,
            workspace_id=ws.id,
            lead_id=lead.id,
            new_contact_id=bob.id,
            new_langgraph_thread_id=f"lead_{lead.id}:bounce:test",
        )
        bob_init_at = now + timedelta(days=6)
        await ledger.record_sent_email(
            user_id=user.id,
            workspace_id=ws.id,
            lead_id=lead.id,
            startup_id=startup.id,
            contact_email="bob@acmedb.dev",
            gmail_thread_id="gm_th_bob",
            gmail_message_id="gm_bob_0",
            rfc_message_id_header="<bob-0@gmail.com>",
            subject="Rust storage for AcmeDB",
            plain_body="Hi Bob, initial note",
            proof_points_used=["gh_bitcask"],
            next_followup_at=bob_init_at + timedelta(days=3),
            sent_at=bob_init_at,
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={}))
    ) as http_client:
        oauth_svc = GoogleOAuthService(
            client_id="cid",
            client_secret="csec",
            redirect_uri="http://localhost:8000/cb",
            http_client=http_client,
        )
        gmail_client = GmailAPIClient(
            session_provider=provider,
            cipher=cipher,
            oauth_service=oauth_svc,
            http_client=http_client,
            clock=clock,
        )
        send_queue = JitteredSendQueueService(
            session_provider=provider,
            redis_client=fake_redis,
            gmail_client=gmail_client,
            memory_store=memory,
            cipher=cipher,
            clock=clock,
        )
        fup_engine = FollowUpEngineService(
            session_provider=provider,
            memory_store=memory,
            send_queue=send_queue,
            redis_client=fake_redis,
            clock=clock,
        )

        # Follow-Up #1 for Bob must NOT include Alice's <sent-0@gmail.com> in References!
        bob_fup1 = await fup_engine.generate_for_thread(
            user_id=user.id,
            workspace_id=ws.id,
            thread_id=thread.id,
        )
        assert bob_fup1.recipient_email == "bob@acmedb.dev"
        assert "<bob-0@gmail.com>" in bob_fup1.references_header
        assert "<sent-0@gmail.com>" not in bob_fup1.references_header
        assert "<alice-fup1@gmail.com>" not in bob_fup1.references_header

        # Record Bob's Follow-Up #1 at Day +9 -> Social Fallback MUST NOT trigger on Day +9
        # (even though Alice's Step 1 was at Day +3 <= Day +7)!
        bob_fup1_at = bob_init_at + timedelta(days=3)
        async with provider.acquire() as session:
            ledger = ApplicationLedgerRepository(session)
            await ledger.record_sent_email(
                user_id=user.id,
                workspace_id=ws.id,
                lead_id=lead.id,
                startup_id=startup.id,
                contact_email="bob@acmedb.dev",
                gmail_thread_id="gm_th_bob",
                gmail_message_id="gm_bob_1",
                rfc_message_id_header="<bob-1@gmail.com>",
                subject=bob_fup1.subject,
                plain_body=bob_fup1.plain_body,
                proof_points_used=["gh_raft"],
                next_followup_at=bob_fup1_at + timedelta(days=4),
                sent_at=bob_fup1_at,
            )
            assert await ledger.list_social_fallback_candidates(now=bob_fup1_at, delay_days=2) == []
            due_later = await ledger.list_social_fallback_candidates(
                now=bob_fup1_at + timedelta(days=2),
                delay_days=2,
            )
            assert len(due_later) == 1
            assert due_later[0][0].contact_email == "bob@acmedb.dev"


@pytest.mark.asyncio
async def test_list_history_pagination_overflow_raises_history_expired(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    now = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    seeded = await _seed_active_thread(session_factory, now=now, with_calendar_scope=False)
    provider: AsyncSessionProvider = seeded["provider"]
    cipher: TokenCipher = seeded["cipher"]
    user = seeded["user"]

    def _transport(request: httpx.Request) -> httpx.Response:
        if "/gmail/v1/users/me/history" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "historyId": "999",
                    "nextPageToken": "page_next",
                    "history": [],
                },
            )
        raise AssertionError(f"Unexpected HTTP call: {request.method} {request.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(_transport)) as http_client:
        oauth_svc = GoogleOAuthService(
            client_id="cid",
            client_secret="csec",
            redirect_uri="http://localhost:8000/cb",
            http_client=http_client,
        )
        gmail_client = GmailAPIClient(
            session_provider=provider,
            cipher=cipher,
            oauth_service=oauth_svc,
            http_client=http_client,
            clock=lambda: now,
        )
        with pytest.raises(GmailHistoryExpiredError):
            await gmail_client.list_history(
                user_id=user.id,
                start_history_id="100",
                max_pages=2,
            )
