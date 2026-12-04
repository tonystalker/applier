"""Integration tests for Part 11 persistence gaps: A/B playbook analytics & SQL billing."""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from datetime import UTC, datetime, timedelta

import fakeredis.aioredis
import httpx
import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore
from pgvector.sqlalchemy import Vector
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

from app.agents.outreach_hitl import OutreachHITLService
from app.agents.profile_manager import AsyncSessionProvider
from app.core.config import Settings
from app.core.crypto import TokenCipher, generate_fernet_key
from app.db.base import Base
from app.db.models import BillingSubscription, BillingWebhookEventLog, EmailThread, SentEmail
from app.db.repositories import (
    ApplicationLedgerRepository,
    BillingRepository,
    EmailTypeRepository,
    OAuthCredentialRepository,
    SharedStartupRepository,
    WorkspaceRepository,
)
from app.domain.billing import (
    BillingProvider,
    BillingSubscriptionRecord,
    BillingWebhookEvent,
    SubscriptionStatus,
)
from app.domain.channels import ChannelType
from app.domain.crawler import ExtractedDocument, LinkSourceKind
from app.domain.drafting import ApprovedSendPayload
from app.domain.enums import (
    LeadStatus,
    OAuthProvider,
    PlanTier,
    ProofCategory,
    VerificationStatus,
    WorkspaceMode,
)
from app.domain.memory import EmailTypeConfig, ProofCardSchema, UserProfileSchema
from app.main import create_app, wire_web_and_billing_services
from app.memory.store import TenantMemoryStore
from app.services.billing import BillingService, SqlRedisBillingStore
from app.services.drafter import ZeroSlopDrafterService
from app.services.followup_engine import FollowUpEngineService
from app.services.gmail_oauth import GoogleOAuthService
from app.services.gmail_sender import GmailAPIClient
from app.services.micro_audit import MicroAuditService
from app.services.send_queue import JitteredSendQueueService
from app.workers.send_queue_worker import SendQueueWorker


@compiles(Vector, "sqlite")
def _compile_pgvector_for_sqlite(_element: object, _compiler: object, **_kw: object) -> str:
    return "TEXT"


def _dodo_headers(secret: str, raw_body: bytes) -> dict[str, str]:
    sig = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return {"X-Dodo-Signature": sig}


@pytest.mark.asyncio
async def test_sql_redis_billing_store_survives_redis_wipe_and_audit_logs() -> None:
    """SqlRedisBillingStore persists to SQL, survives Redis flushes, and records audit logs."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    provider = AsyncSessionProvider(session_factory=factory)
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    store = SqlRedisBillingStore(session_provider=provider, redis_client=fake_redis)

    async with provider.acquire() as session:
        user, _ = await WorkspaceRepository(session).create_user_with_default_workspace(
            email="billing-durable@example.com",
            full_name="Durable User",
            mode=WorkspaceMode.JOB_HUNT,
        )

    period_end = datetime(2026, 12, 31, 0, 0, tzinfo=UTC)
    updated_at = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
    record = BillingSubscriptionRecord(
        user_id=str(user.id),
        provider=BillingProvider.DODO,
        customer_id="cus_durable_1",
        subscription_id="sub_durable_1",
        plan_tier=PlanTier.JOB_PRO,
        status=SubscriptionStatus.ACTIVE,
        current_period_end=period_end,
        cancel_at_period_end=False,
        updated_at=updated_at,
    )
    await store.save_subscription(record)

    # Confirm both SQL row and Redis keys exist.
    async with provider.acquire() as session:
        sql_row = await session.scalar(
            select(BillingSubscription).where(BillingSubscription.user_id == user.id)
        )
        assert sql_row is not None
        assert sql_row.plan_tier == PlanTier.JOB_PRO.value
        assert sql_row.customer_id == "cus_durable_1"

    assert await fake_redis.get(f"billing:sub:{user.id}") is not None

    # Wipe Redis completely and verify read-through SQL fallback + Redis repopulation.
    await fake_redis.flushall()
    assert await fake_redis.get(f"billing:sub:{user.id}") is None

    recovered = await store.get_subscription(str(user.id))
    assert recovered is not None
    assert recovered.plan_tier == PlanTier.JOB_PRO
    assert recovered.subscription_id == "sub_durable_1"
    assert recovered.current_period_end == period_end
    assert recovered.updated_at == updated_at
    # Cache repopulated on miss (subscription + customer + subscription indexes)
    assert await fake_redis.get(f"billing:sub:{user.id}") is not None
    assert await fake_redis.get("billing:cust:dodo:cus_durable_1") == str(user.id)
    assert await fake_redis.get("billing:sub_idx:dodo:sub_durable_1") == str(user.id)

    # Wipe Redis again and verify resolve_user_id falls back to SQL.
    await fake_redis.flushall()
    assert await store.resolve_user_id(BillingProvider.DODO, customer_id="cus_durable_1") == str(
        user.id
    )
    await fake_redis.flushall()
    assert await store.resolve_user_id(
        BillingProvider.DODO, subscription_id="sub_durable_1"
    ) == str(user.id)
    assert await store.get_subscription("not-a-valid-uuid") is None

    # Webhook idempotency survives Redis wipe + release_webhook_event cleans both stores.
    assert await store.claim_webhook_event(BillingProvider.DODO, "evt_wipe_1") is True
    await store.mark_webhook_event(
        BillingProvider.DODO,
        "evt_wipe_1",
        event_type="subscription.active",
        user_id=user.id,
        status="processed",
    )
    await fake_redis.flushall()
    # Replay after Redis wipe MUST still return False from SQL.
    assert await store.claim_webhook_event(BillingProvider.DODO, "evt_wipe_1") is False
    # And the Redis dedup key should stay warm so subsequent replays short-circuit in Redis.
    assert await fake_redis.get("billing:dedup:dodo:evt_wipe_1") == "1"

    # Releasing allows retry in both Redis and SQL.
    await store.release_webhook_event(BillingProvider.DODO, "evt_wipe_1")
    assert await store.claim_webhook_event(BillingProvider.DODO, "evt_wipe_1") is True

    # Upsert updates existing subscription row in place (no duplicate row).
    upgraded = record.model_copy(
        update={
            "plan_tier": PlanTier.GROWTH,
            "updated_at": updated_at + timedelta(hours=1),
        }
    )
    await store.save_subscription(upgraded)
    async with provider.acquire() as session:
        all_subs = list(
            (
                await session.scalars(
                    select(BillingSubscription).where(BillingSubscription.user_id == user.id)
                )
            ).all()
        )
        assert len(all_subs) == 1
        assert all_subs[0].plan_tier == PlanTier.GROWTH.value

        evt_row = await session.scalar(
            select(BillingWebhookEventLog).where(
                BillingWebhookEventLog.provider == BillingProvider.DODO.value,
                BillingWebhookEventLog.event_id == "evt_wipe_1",
            )
        )
        assert evt_row is not None

    await fake_redis.aclose()
    await engine.dispose()


@pytest.mark.asyncio
async def test_wire_web_and_billing_services_uses_sql_redis_store_across_redis_wipe(
    test_settings: Settings,
) -> None:
    """FastAPI billing wiring uses SqlRedisBillingStore so webhooks & lookups survive Redis wipe."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    raw_store = InMemoryStore()
    configured = test_settings.model_copy(
        update={
            "dodo_webhook_secret": SecretStr("dodo_part11_sec"),
            "dodo_product_growth": "prod_growth",
            "rate_limit_enabled": False,
        }
    )

    app = create_app(configured)
    app.state.redis_client = fake_redis
    wire_web_and_billing_services(
        app,
        db_engine=engine,
        redis_client=fake_redis,
        settings=configured,
        raw_store=raw_store,
    )
    assert isinstance(app.state.billing_store, SqlRedisBillingStore)
    assert isinstance(app.state.billing_service, BillingService)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as api:
        ml = await api.post("/api/v1/auth/magic-link", json={"email": "sqlbill@example.com"})
        verify = await api.post(
            "/api/v1/auth/verify",
            json={"email": "sqlbill@example.com", "code": ml.json()["dev_code"]},
        )
        assert verify.status_code == 200
        token = verify.json()["access_token"]
        user_id = verify.json()["user"]["id"]
        headers = {"Authorization": f"Bearer {token}"}

        # 1. Activate GROWTH via Dodo webhook
        wh_active = json.dumps(
            {
                "id": "evt_part11_active",
                "type": "subscription.active",
                "data": {
                    "subscription_id": "sub_p11_1",
                    "product_id": "prod_growth",
                    "status": "active",
                    "customer": {"customer_id": "cus_p11_1", "email": "sqlbill@example.com"},
                    "metadata": {"user_id": user_id},
                },
            }
        ).encode("utf-8")
        r1 = await api.post(
            "/api/v1/webhooks/billing/dodo",
            content=wh_active,
            headers=_dodo_headers("dodo_part11_sec", wh_active),
        )
        assert r1.status_code == 200
        assert r1.json()["effective_plan_tier"] == "GROWTH"

        # 2. Wipe Redis completely!
        await fake_redis.flushall()

        # Re-authenticate after Redis wipe (OTP sessions live in Redis, while billing lives in SQL)
        ml2 = await api.post("/api/v1/auth/magic-link", json={"email": "sqlbill@example.com"})
        verify2 = await api.post(
            "/api/v1/auth/verify",
            json={"email": "sqlbill@example.com", "code": ml2.json()["dev_code"]},
        )
        headers = {"Authorization": f"Bearer {verify2.json()['access_token']}"}

        # Billing summary still sees the SQL-backed subscription after Redis wipe
        bill = await api.get("/api/v1/dashboard/billing", headers=headers)
        assert bill.status_code == 200
        assert bill.json()["current_entitlement"]["tier"] == "GROWTH"
        assert bill.json()["subscription"]["subscription_id"] == "sub_p11_1"

        # Replaying the exact same Dodo webhook after Redis wipe is still blocked as duplicate
        r_dup = await api.post(
            "/api/v1/webhooks/billing/dodo",
            content=wh_active,
            headers=_dodo_headers("dodo_part11_sec", wh_active),
        )
        assert r_dup.status_code == 200
        assert r_dup.json()["status"] == "duplicate"

        # Cancellation webhook WITHOUT user_id/email resolves user_id from SQL index after wipe
        wh_cancel = json.dumps(
            {
                "id": "evt_part11_cancel",
                "type": "subscription.cancelled",
                "data": {
                    "subscription_id": "sub_p11_1",
                    "customer_id": "cus_p11_1",
                    "status": "cancelled",
                },
            }
        ).encode("utf-8")
        r_cancel = await api.post(
            "/api/v1/webhooks/billing/dodo",
            content=wh_cancel,
            headers=_dodo_headers("dodo_part11_sec", wh_cancel),
        )
        assert r_cancel.status_code == 200
        assert r_cancel.json()["status"] == "processed"
        assert r_cancel.json()["effective_plan_tier"] == "FREE"

    session_provider: AsyncSessionProvider = app.state.session_provider
    async with session_provider.acquire() as session:
        repo = BillingRepository(session)
        sub_after = await repo.get_subscription(uuid.UUID(user_id))
        assert sub_after is not None
        assert sub_after.plan_tier == PlanTier.FREE
        assert sub_after.status == SubscriptionStatus.CANCELLED
        evt_rows = list((await session.scalars(select(BillingWebhookEventLog))).all())
        assert {e.event_id: e.status for e in evt_rows} == {
            "evt_part11_active": "processed",
            "evt_part11_cancel": "processed",
        }

    await fake_redis.aclose()
    await engine.dispose()


@pytest.mark.asyncio
async def test_send_queue_propagates_email_type_slug_and_playbook_analytics_breakdown(
    test_settings: Settings,
) -> None:
    """Approved sends tag EmailThread/SentEmail with email_type_slug and populate analytics."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    session_provider = AsyncSessionProvider(session_factory=factory)
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    raw_store = InMemoryStore()
    memory_store = TenantMemoryStore(raw_store)
    cipher = TokenCipher([generate_fernet_key()])

    t0 = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)

    async with session_provider.acquire() as session:
        ws_repo = WorkspaceRepository(session)
        user, workspace = await ws_repo.create_user_with_default_workspace(
            email="ab-test@example.com",
            full_name="Alice Playbook",
            mode=WorkspaceMode.PRODUCT_MARKETING,
        )
        await ws_repo.update_user_plan_tier(user.id, PlanTier.GROWTH, sync_workspace_cap=True)
        await OAuthCredentialRepository(session, cipher).upsert_credential(
            user_id=user.id,
            provider=OAuthProvider.GOOGLE_GMAIL,
            account_email="alice@gmail.com",
            access_token="tok_access",
            refresh_token="tok_refresh",
            scopes=["https://www.googleapis.com/auth/gmail.send"],
            token_expires_at=t0 + timedelta(hours=1),
        )
        await EmailTypeRepository(session).upsert_workspace_playbook(
            user_id=user.id,
            workspace_id=workspace.id,
            config=EmailTypeConfig(
                slug="custom_audit_v2",
                name="Custom Audit V2",
                description="Concise technical teardown",
                max_words=90,
                tone="direct",
                structure=["hook", "proof", "cta"],
                highlight_targets=["metric"],
            ),
        )

        startup_repo = SharedStartupRepository(session)
        ledger_repo = ApplicationLedgerRepository(session)
        leads = []
        for idx in range(5):
            st = await startup_repo.upsert_startup(
                domain=f"co{idx}.dev",
                company_name=f"Company {idx}",
                website_url=f"https://co{idx}.dev",
            )
            ct = await startup_repo.upsert_contact(
                startup_id=st.id,
                full_name=f"Founder {idx}",
                contact_email=f"founder{idx}@co{idx}.dev",
                email_source=f"https://co{idx}.dev/about",
                verification_status=VerificationStatus.VERIFIED,
            )
            ld = await ledger_repo.create_lead(
                user_id=user.id,
                workspace_id=workspace.id,
                startup_id=st.id,
                contact_id=ct.id,
                match_score=0.9,
                match_reason="Relevant stack",
                status=LeadStatus.DRAFT_READY,
            )
            leads.append((ld, st))

    def gmail_transport(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith("/users/me/messages/send"):
            return httpx.Response(
                200,
                json={"id": "gm_msg_0", "threadId": "gm_thr_0", "labelIds": ["SENT"]},
            )
        if str(request.url).endswith("/users/me/messages/gm_msg_0"):
            return httpx.Response(
                200,
                json={
                    "id": "gm_msg_0",
                    "threadId": "gm_thr_0",
                    "payload": {
                        "headers": [{"name": "Message-ID", "value": "<rfc_0@mail.gmail.com>"}]
                    },
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(gmail_transport)) as http_client:
        send_queue = JitteredSendQueueService(
            session_provider=session_provider,
            redis_client=fake_redis,
            gmail_client=GmailAPIClient(
                session_provider=session_provider,
                cipher=cipher,
                oauth_service=GoogleOAuthService(
                    client_id="cid",
                    client_secret="csec",
                    redirect_uri="http://localhost:8000/api/v1/oauth/google/callback",
                    http_client=http_client,
                ),
                http_client=http_client,
            ),
            memory_store=memory_store,
            cipher=cipher,
            min_jitter_seconds=240,
            max_jitter_seconds=240,
            clock=lambda: t0,
        )

        # 1. Enqueue & dispatch lead 0 with email_type_slug="product_beta_invite"
        outcome = await send_queue.enqueue_approved_send(
            ApprovedSendPayload(
                lead_id=str(leads[0][0].id),
                user_id=str(user.id),
                workspace_id=str(workspace.id),
                startup_id=str(leads[0][1].id),
                company_name="Company 0",
                recipient_email="founder0@co0.dev",
                target_kind="founder",
                email_source="https://co0.dev/about",
                subject="Quick audit on co0.dev",
                plain_body="Noticed latency on /search.",
                proof_ids_used=["proof_0"],
                email_type_slug="product_beta_invite",
            ),
            now=t0,
        )
        assert outcome.status == "QUEUED"
        assert outcome.job is not None
        assert outcome.job.email_type_slug == "product_beta_invite"

        due_jobs = await send_queue.pop_due_jobs(now=t0 + timedelta(seconds=241))
        assert len(due_jobs) == 1
        assert due_jobs[0].email_type_slug == "product_beta_invite"
        await send_queue.dispatch_job(due_jobs[0], now=t0 + timedelta(seconds=241))

    async with session_provider.acquire() as session:
        ledger_repo = ApplicationLedgerRepository(session)
        th0 = await session.scalar(select(EmailThread).where(EmailThread.lead_id == leads[0][0].id))
        assert th0 is not None
        assert th0.email_type_slug == "product_beta_invite"

        se0 = await session.scalar(select(SentEmail).where(SentEmail.thread_id == th0.id))
        assert se0 is not None
        assert se0.email_type_slug == "product_beta_invite"

        # Follow-up send without explicit slug inherits thread's email_type_slug
        _, se_fup = await ledger_repo.record_sent_email(
            user_id=user.id,
            workspace_id=workspace.id,
            lead_id=leads[0][0].id,
            startup_id=leads[0][1].id,
            contact_email="founder0@co0.dev",
            gmail_thread_id="gm_thr_0",
            gmail_message_id="gm_msg_0_fup",
            rfc_message_id_header="<rfc_0_fup@mail.gmail.com>",
            subject="Re: Quick audit on co0.dev",
            plain_body="Bumping this with one more benchmark.",
            proof_points_used=["proof_1"],
            sent_at=t0 + timedelta(days=3),
        )
        assert se_fup.sequence_step == 1
        assert se_fup.email_type_slug == "product_beta_invite"

        # Lead 1: 2nd "product_beta_invite" thread -> REPLIED (1 of 2 = 50.0%)
        th1, _ = await ledger_repo.record_sent_email(
            user_id=user.id,
            workspace_id=workspace.id,
            lead_id=leads[1][0].id,
            startup_id=leads[1][1].id,
            contact_email="founder1@co1.dev",
            gmail_thread_id="gm_thr_1",
            gmail_message_id="gm_msg_1",
            rfc_message_id_header="<rfc_1@mail.gmail.com>",
            subject="Audit 1",
            plain_body="Body 1",
            proof_points_used=[],
            email_type_slug="product_beta_invite",
            sent_at=t0,
        )
        await ledger_repo.mark_thread_replied(
            user_id=user.id, workspace_id=workspace.id, thread_id=th1.id
        )

        # Lead 2: "custom_audit_v2" -> REPLIED (1 of 1 = 100.0%, custom name resolved)
        th2, _ = await ledger_repo.record_sent_email(
            user_id=user.id,
            workspace_id=workspace.id,
            lead_id=leads[2][0].id,
            startup_id=leads[2][1].id,
            contact_email="founder2@co2.dev",
            gmail_thread_id="gm_thr_2",
            gmail_message_id="gm_msg_2",
            rfc_message_id_header="<rfc_2@mail.gmail.com>",
            subject="Custom Audit",
            plain_body="Body 2",
            proof_points_used=[],
            email_type_slug="custom_audit_v2",
            sent_at=t0,
        )
        await ledger_repo.mark_thread_replied(
            user_id=user.id, workspace_id=workspace.id, thread_id=th2.id
        )

        # Lead 3: "b2b_partnership" -> ACTIVE (0 of 1 = 0.0%)
        await ledger_repo.record_sent_email(
            user_id=user.id,
            workspace_id=workspace.id,
            lead_id=leads[3][0].id,
            startup_id=leads[3][1].id,
            contact_email="founder3@co3.dev",
            gmail_thread_id="gm_thr_3",
            gmail_message_id="gm_msg_3",
            rfc_message_id_header="<rfc_3@mail.gmail.com>",
            subject="Pitch 3",
            plain_body="Body 3",
            proof_points_used=[],
            email_type_slug="b2b_partnership",
            sent_at=t0,
        )

        # Lead 4: legacy untagged thread (email_type_slug=None) -> "unspecified"
        await ledger_repo.record_sent_email(
            user_id=user.id,
            workspace_id=workspace.id,
            lead_id=leads[4][0].id,
            startup_id=leads[4][1].id,
            contact_email="founder4@co4.dev",
            gmail_thread_id="gm_thr_4",
            gmail_message_id="gm_msg_4",
            rfc_message_id_header="<rfc_4@mail.gmail.com>",
            subject="Legacy 4",
            plain_body="Body 4",
            proof_points_used=[],
            email_type_slug=None,
            sent_at=t0,
        )

        rows, analytics = await ledger_repo.get_dashboard_ledger_and_analytics(
            user_id=user.id,
            workspace_id=workspace.id,
        )

        assert analytics.sent_count == 5
        assert analytics.replied_count == 2
        assert analytics.reply_rate_pct == 40.0
        assert [
            (r.slug, r.name, r.sent_count, r.reply_count, r.reply_rate_pct)
            for r in analytics.playbook_breakdown
        ] == [
            ("custom_audit_v2", "Custom Audit V2", 1, 1, 100.0),
            ("product_beta_invite", "Product Beta / Outbound", 2, 1, 50.0),
            ("b2b_partnership", "B2B Partnership", 1, 0, 0.0),
            ("unspecified", "Unspecified / Legacy", 1, 0, 0.0),
        ]
        by_company = {row.company_name: row.email_type_slug for row in rows}
        assert by_company["Company 0"] == "product_beta_invite"
        assert by_company["Company 2"] == "custom_audit_v2"
        assert by_company["Company 4"] is None

    # Verify /api/v1/dashboard/ledger exposes playbook_breakdown over HTTP
    app = create_app(test_settings.model_copy(update={"rate_limit_enabled": False}))
    app.state.redis_client = fake_redis
    wire_web_and_billing_services(
        app,
        db_engine=engine,
        redis_client=fake_redis,
        settings=test_settings,
        raw_store=raw_store,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as api:
        ml = await api.post("/api/v1/auth/magic-link", json={"email": "ab-test@example.com"})
        verify = await api.post(
            "/api/v1/auth/verify",
            json={"email": "ab-test@example.com", "code": ml.json()["dev_code"]},
        )
        headers = {"Authorization": f"Bearer {verify.json()['access_token']}"}
        resp = await api.get("/api/v1/dashboard/ledger", headers=headers)
        assert resp.status_code == 200
        payload = resp.json()
        assert len(payload["analytics"]["playbook_breakdown"]) == 4
        assert payload["analytics"]["playbook_breakdown"][0]["slug"] == "custom_audit_v2"

    await fake_redis.aclose()
    await engine.dispose()


@pytest.mark.asyncio
async def test_billing_provider_switch_stale_cancel_upsert_race_and_retry_release(
    test_settings: Settings,
) -> None:
    """Verify multi-provider switch isolation, IntegrityError recovery, and failure release."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    provider = AsyncSessionProvider(session_factory=factory)
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    store = SqlRedisBillingStore(session_provider=provider, redis_client=fake_redis)

    t0 = datetime(2026, 11, 29, 10, 0, tzinfo=UTC)
    now_ref = [t0]

    async with provider.acquire() as session:
        user, ws = await WorkspaceRepository(session).create_user_with_default_workspace(
            email="multi-mor@example.com",
            full_name="Multi MoR",
            mode=WorkspaceMode.PRODUCT_MARKETING,
        )
        user_id = user.id
        ws_id = ws.id

    service = BillingService(
        session_provider=provider,
        store=store,
        settings=test_settings,
        clock=lambda: now_ref[0],
    )

    # 1. Activate Dodo WEEKLY_SPRINT
    res_dodo = await service.process_webhook(
        BillingWebhookEvent(
            provider=BillingProvider.DODO,
            event_id="evt_dodo_1",
            event_type="subscription.active",
            user_id=str(user_id),
            customer_id="cus_dodo_1",
            subscription_id="sub_dodo_1",
            plan_tier=PlanTier.WEEKLY_SPRINT,
            status=SubscriptionStatus.ACTIVE,
        )
    )
    assert res_dodo.effective_plan_tier == PlanTier.WEEKLY_SPRINT

    # 2. Switch to Paddle GROWTH (webhook omits customer_id -> must NOT inherit Dodo's cus_dodo_1!)
    now_ref[0] = t0 + timedelta(minutes=5)
    res_paddle = await service.process_webhook(
        BillingWebhookEvent(
            provider=BillingProvider.PADDLE,
            event_id="evt_paddle_1",
            event_type="subscription.activated",
            user_id=str(user_id),
            customer_id=None,
            subscription_id="sub_paddle_1",
            plan_tier=PlanTier.GROWTH,
            status=SubscriptionStatus.ACTIVE,
        )
    )
    assert res_paddle.effective_plan_tier == PlanTier.GROWTH

    async with provider.acquire() as session:
        paddle_sql = await BillingRepository(session).get_subscription(
            user_id, provider=BillingProvider.PADDLE
        )
        assert paddle_sql is not None
        assert paddle_sql.customer_id is None
        assert paddle_sql.subscription_id == "sub_paddle_1"

    # 3. Stale Dodo cancellation arrives AFTER Paddle activation -> must NOT downgrade user to FREE!
    now_ref[0] = t0 + timedelta(minutes=10)
    res_stale = await service.process_webhook(
        BillingWebhookEvent(
            provider=BillingProvider.DODO,
            event_id="evt_dodo_cancel_stale",
            event_type="subscription.cancelled",
            user_id=str(user_id),
            customer_id="cus_dodo_1",
            subscription_id="sub_dodo_1",
            status=SubscriptionStatus.CANCELLED,
        )
    )
    assert res_stale.status == "processed"
    assert res_stale.effective_plan_tier == PlanTier.GROWTH

    # Wipe Redis completely: SQL fallback must still return active Paddle GROWTH (not Dodo)
    await fake_redis.flushall()
    entitlement, primary_sub = await service.get_user_entitlement(user_id)
    assert entitlement.tier == PlanTier.GROWTH
    assert primary_sub is not None
    assert primary_sub.provider == BillingProvider.PADDLE
    assert primary_sub.status == SubscriptionStatus.ACTIVE

    async with provider.acquire() as session:
        ws_row = await WorkspaceRepository(session).get_workspace(user_id, ws_id)
        assert ws_row.daily_cap == 30

    # 4. Simulate concurrent INSERT IntegrityError in BillingRepository.upsert_subscription()
    async with provider.acquire() as session:
        repo = BillingRepository(session)
        existing_paddle = await repo.get_subscription(user_id, provider=BillingProvider.PADDLE)
        assert existing_paddle is not None

        # Create a second user and force an IntegrityError on first flush to exercise recovery path
        user2, _ = await WorkspaceRepository(session).create_user_with_default_workspace(
            email="race@example.com",
            full_name="Race User",
            mode=WorkspaceMode.JOB_HUNT,
        )
        first_rec = BillingSubscriptionRecord(
            user_id=str(user2.id),
            provider=BillingProvider.DODO,
            customer_id="cus_race_1",
            subscription_id="sub_race_1",
            plan_tier=PlanTier.WEEKLY_SPRINT,
            status=SubscriptionStatus.ACTIVE,
            updated_at=t0,
        )
        await repo.upsert_subscription(first_rec)

        orig_scalar = session.scalar
        call_count = 0

        async def _stale_first_select(stmt: object, *args: object, **kwargs: object) -> object:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return None  # Simulate concurrent transaction not yet visible at initial SELECT
            return await orig_scalar(stmt, *args, **kwargs)  # type: ignore[arg-type]

        session.scalar = _stale_first_select  # type: ignore[method-assign]
        try:
            recovered_row = await repo.upsert_subscription(
                first_rec.model_copy(
                    update={"plan_tier": PlanTier.GROWTH, "updated_at": t0 + timedelta(minutes=1)}
                )
            )
            assert recovered_row.plan_tier == PlanTier.GROWTH.value
        finally:
            session.scalar = orig_scalar  # type: ignore[method-assign]

    # 5. If save_subscription fails transiently inside process_webhook(), claim must be released
    # so the next webhook retry succeeds instead of returning "duplicate".
    orig_save = store.save_subscription
    fail_once = [True]

    async def _flaky_save(rec: BillingSubscriptionRecord) -> None:
        if fail_once[0]:
            fail_once[0] = False
            raise RuntimeError("transient sql write failure")
        await orig_save(rec)

    store.save_subscription = _flaky_save  # type: ignore[method-assign]
    retry_event = BillingWebhookEvent(
        provider=BillingProvider.PADDLE,
        event_id="evt_paddle_retry_1",
        event_type="subscription.updated",
        user_id=str(user_id),
        customer_id="cus_paddle_1",
        subscription_id="sub_paddle_1",
        plan_tier=PlanTier.GROWTH,
        status=SubscriptionStatus.ACTIVE,
    )
    with pytest.raises(RuntimeError, match="transient sql write failure"):
        await service.process_webhook(retry_event)

    # Retry with exact same event_id MUST process cleanly (not "duplicate")
    retry_ok = await service.process_webhook(retry_event)
    assert retry_ok.status == "processed"
    assert retry_ok.effective_plan_tier == PlanTier.GROWTH

    await fake_redis.aclose()
    await engine.dispose()


class _StaticCrawler:
    async def extract(
        self, url: str, *, multi_page: bool = False
    ) -> tuple[str, list[ExtractedDocument]]:
        del multi_page
        return (
            "fake",
            [
                ExtractedDocument(
                    source_url=url,
                    link_kind=LinkSourceKind.WEBSITE,
                    title="FastStartup",
                    markdown="Built zero-latency edge storage with Rust and Go.",
                )
            ],
        )


@pytest.mark.asyncio
async def test_e2e_hitl_switch_playbook_send_worker_followup_and_ledger_analytics(
    test_settings: Settings,
) -> None:
    """Full chain: HITL start -> switch playbook -> send -> SendQueueWorker -> FollowUp."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    session_provider = AsyncSessionProvider(session_factory=factory)
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    raw_store = InMemoryStore()
    memory_store = TenantMemoryStore(raw_store)
    cipher = TokenCipher([generate_fernet_key()])

    t0 = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)
    now_ref = [t0]

    async with session_provider.acquire() as session:
        ws_repo = WorkspaceRepository(session)
        user, workspace = await ws_repo.create_user_with_default_workspace(
            email="e2e-hitl@example.com",
            full_name="Jordan Builder",
            mode=WorkspaceMode.PRODUCT_MARKETING,
        )
        await ws_repo.update_user_plan_tier(user.id, PlanTier.GROWTH, sync_workspace_cap=True)
        await OAuthCredentialRepository(session, cipher).upsert_credential(
            user_id=user.id,
            provider=OAuthProvider.GOOGLE_GMAIL,
            account_email="jordan@gmail.com",
            access_token="tok_access",
            refresh_token="tok_refresh",
            scopes=["https://www.googleapis.com/auth/gmail.send"],
            token_expires_at=t0 + timedelta(days=30),
        )
        st = await SharedStartupRepository(session).upsert_startup(
            domain="edgefast.dev",
            company_name="EdgeFast",
            website_url="https://edgefast.dev",
            description="Edge storage engine",
        )
        ct = await SharedStartupRepository(session).upsert_contact(
            startup_id=st.id,
            full_name="Sam Founder",
            contact_email="sam@edgefast.dev",
            email_source="https://edgefast.dev/team",
            verification_status=VerificationStatus.VERIFIED,
        )
        lead = await ApplicationLedgerRepository(session).create_lead(
            user_id=user.id,
            workspace_id=workspace.id,
            startup_id=st.id,
            contact_id=ct.id,
            match_score=0.95,
            match_reason="Storage systems match",
            status=LeadStatus.DRAFT_READY,
        )

    await memory_store.save_profile(
        user_id=str(user.id),
        workspace_id=str(workspace.id),
        profile=UserProfileSchema(
            full_name="Jordan Builder",
            workspace_mode=WorkspaceMode.PRODUCT_MARKETING,
            target_roles=["Head of Engineering"],
            sign_off="Best,\nJordan",
            active_email_type_slug="product_beta_invite",
            followup_auto_send=True,
        ),
    )
    await memory_store.upsert_proof_card(
        user_id=str(user.id),
        card=ProofCardSchema(
            proof_id="proof_kv",
            source_url="https://github.com/jordan/kv",
            category=ProofCategory.PROJECT,
            headline="Built distributed Bitcask KV engine",
            concrete_details="100k ops/sec with WAL compaction",
            tags=["go", "storage"],
        ),
    )
    await memory_store.upsert_proof_card(
        user_id=str(user.id),
        card=ProofCardSchema(
            proof_id="proof_raft",
            source_url="https://github.com/jordan/raft",
            category=ProofCategory.PROJECT,
            headline="Implemented Raft consensus in Go",
            concrete_details="Sub-5ms leader election in 5-node cluster",
            tags=["go", "raft"],
        ),
    )

    send_seq = [0]

    def gmail_transport(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith("/users/me/messages/send"):
            idx = send_seq[0]
            send_seq[0] += 1
            return httpx.Response(
                200,
                json={"id": f"gm_e2e_{idx}", "threadId": "gm_thr_e2e", "labelIds": ["SENT"]},
            )
        if "/users/me/messages/gm_e2e_" in str(request.url):
            msg_id = str(request.url).rsplit("/", 1)[-1].split("?", 1)[0]
            return httpx.Response(
                200,
                json={
                    "id": msg_id,
                    "threadId": "gm_thr_e2e",
                    "payload": {
                        "headers": [{"name": "Message-ID", "value": f"<{msg_id}@mail.gmail.com>"}]
                    },
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(gmail_transport)) as http_client:
        gmail_client = GmailAPIClient(
            session_provider=session_provider,
            cipher=cipher,
            oauth_service=GoogleOAuthService(
                client_id="cid",
                client_secret="csec",
                redirect_uri="http://localhost:8000/api/v1/oauth/google/callback",
                http_client=http_client,
            ),
            http_client=http_client,
        )
        send_queue = JitteredSendQueueService(
            session_provider=session_provider,
            redis_client=fake_redis,
            gmail_client=gmail_client,
            memory_store=memory_store,
            cipher=cipher,
            min_jitter_seconds=240,
            max_jitter_seconds=240,
            clock=lambda: now_ref[0],
        )
        send_worker = SendQueueWorker(send_queue=send_queue)
        drafter = ZeroSlopDrafterService(
            session_provider=session_provider,
            memory_store=memory_store,
            micro_audit=MicroAuditService(crawler=_StaticCrawler()),
        )
        hitl = OutreachHITLService(
            drafter=drafter,
            raw_store=raw_store,
            session_provider=session_provider,
            checkpointer=MemorySaver(),
            send_dispatcher=send_queue.enqueue_from_hitl,
        )
        followup_engine = FollowUpEngineService(
            session_provider=session_provider,
            memory_store=memory_store,
            send_queue=send_queue,
            redis_client=fake_redis,
            clock=lambda: now_ref[0],
        )

        # 1. Start HITL review (defaults to product_beta_invite)
        outcome1 = await hitl.start_review(
            user_id=user.id,
            workspace_id=workspace.id,
            lead_id=lead.id,
            channel=ChannelType.SLACK,
            chat_id="C123",
        )
        assert outcome1.draft is not None
        assert outcome1.draft.email_type_slug == "product_beta_invite"

        # 2. User switches playbook via voice/text -> b2b_partnership
        outcome2 = await hitl.resume_review(
            user_id=user.id,
            workspace_id=workspace.id,
            lead_id=lead.id,
            decision="switch playbook to b2b_partnership",
        )
        assert outcome2.draft is not None
        assert outcome2.draft.email_type_slug == "b2b_partnership"

        # 3. User approves send -> queues through JitteredSendQueueService without manual stubbing
        outcome3 = await hitl.resume_review(
            user_id=user.id,
            workspace_id=workspace.id,
            lead_id=lead.id,
            decision="send it",
        )
        assert outcome3.status == "APPROVED_FOR_SEND"
        assert outcome3.approved_send is not None
        assert outcome3.approved_send.email_type_slug == "b2b_partnership"

        # 4. SendQueueWorker dispatches initial email after 240s jitter
        now_ref[0] = t0 + timedelta(seconds=241)
        run1 = await send_worker.run_once(now=now_ref[0])
        assert run1.jobs_sent == 1

        # 5. FollowUpEngine triggers at Day +3 and SendQueueWorker dispatches Follow-Up #1
        now_ref[0] = t0 + timedelta(days=3, minutes=10)
        fup_summary = await followup_engine.run_once(now=now_ref[0])
        assert fup_summary.followups_auto_queued == 1

        now_ref[0] = now_ref[0] + timedelta(seconds=241)
        run2 = await send_worker.run_once(now=now_ref[0])
        assert run2.jobs_sent == 1

    # Verify SQL persistence & /api/v1/dashboard/ledger output
    async with session_provider.acquire() as session:
        th = await session.scalar(select(EmailThread).where(EmailThread.lead_id == lead.id))
        assert th is not None
        assert th.email_type_slug == "b2b_partnership"
        sent_rows = list(
            (
                await session.scalars(
                    select(SentEmail)
                    .where(SentEmail.thread_id == th.id)
                    .order_by(SentEmail.sequence_step.asc())
                )
            ).all()
        )
        assert len(sent_rows) == 2
        assert [s.email_type_slug for s in sent_rows] == ["b2b_partnership", "b2b_partnership"]

        _, analytics = await ApplicationLedgerRepository(
            session
        ).get_dashboard_ledger_and_analytics(
            user_id=user.id,
            workspace_id=workspace.id,
        )
        assert len(analytics.playbook_breakdown) == 1
        assert analytics.playbook_breakdown[0].slug == "b2b_partnership"
        assert analytics.playbook_breakdown[0].sent_count == 1

    await fake_redis.aclose()
    await engine.dispose()
