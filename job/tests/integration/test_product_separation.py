"""Integration & unit verification for the standalone Job Outreach Copilot stack."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

import fakeredis.aioredis
import httpx
import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore
from pydantic import SecretStr, ValidationError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.agents.outreach_hitl import OutreachHITLService
from app.agents.profile_manager import AsyncSessionProvider
from app.core.config import Settings
from app.core.crypto import TokenCipher, generate_fernet_key
from app.db.base import Base
from app.db.repositories import (
    ApplicationLedgerRepository,
    OAuthCredentialRepository,
    SharedStartupRepository,
    WorkspaceRepository,
)
from app.domain.billing import (
    BillingProvider,
    BillingWebhookEvent,
    SubscriptionStatus,
    get_product_plan_entitlement,
)
from app.domain.channels import ChannelType, NormalizedInboundEvent
from app.domain.discovery import MorningDropUserSummary
from app.domain.drafting import ApprovedSendPayload, HITLActionId
from app.domain.enums import (
    LeadStatus,
    OAuthProvider,
    PlanTier,
    ProductLine,
    VerificationStatus,
    WorkspaceMode,
)
from app.main import (
    create_app,
    wire_admin_services,
    wire_messaging_services,
    wire_web_and_billing_services,
)
from app.memory.store import TenantMemoryStore
from app.services.channel_identity import RedisChannelIdentityStore, TenantBinding
from app.services.debouncer import RedisDebounceBuffer
from app.services.send_queue import JitteredSendQueueService
from app.workers.morning_drop_worker import MorningDropWorker
from tests.unit.test_stt_and_pdf import build_minimal_pdf


def _job_secret_kwargs() -> dict[str, object]:
    return {
        "app_env": "test",
        "debug": True,
        "log_level": "DEBUG",
        "log_json": False,
        "secret_key": SecretStr("job-test-secret-key-at-least-32-chars!!"),
        "oauth_encryption_key": SecretStr(generate_fernet_key()),
        "admin_jwt_secret": SecretStr("isolated-admin-jwt-secret-key-at-least-32"),
        "admin_encryption_key": SecretStr(generate_fernet_key()),
        "admin_allowed_emails": ["admin@outreach.internal"],
        "dodo_api_key": SecretStr("dodo_live_test"),
        "dodo_product_weekly_sprint": "prod_weekly",
        "dodo_product_job_pro": "prod_job_pro",
        "rate_limit_auth_requests_per_minute": 50,
        "trust_proxy_headers": True,
    }


async def _login_customer(
    client: httpx.AsyncClient,
    *,
    email: str,
    full_name: str = "Job Tester",
) -> httpx.Response:
    req = await client.post(
        "/api/v1/auth/magic-link",
        json={"email": email, "full_name": full_name},
    )
    assert req.status_code == 200, req.text
    code = req.json()["dev_code"]
    assert code
    ver = await client.post(
        "/api/v1/auth/verify",
        json={"email": email, "code": code},
    )
    assert ver.status_code == 200, ver.text
    return ver


def test_job_settings_enforce_product_line_ports_cookies_and_redis_keys() -> None:
    """Standalone Job Settings enforce port 8000, cookies, and job_seeker Redis keys."""
    job_settings = Settings(**_job_secret_kwargs(), _env_file=None)  # type: ignore[arg-type]

    assert job_settings.product_line == ProductLine.JOB_SEEKER
    assert job_settings.allowed_workspace_mode == WorkspaceMode.JOB_HUNT
    assert job_settings.api_port == 8000
    assert job_settings.frontend_url == "http://localhost:3000"
    assert job_settings.session_cookie_name == "job_outreach_session"
    assert job_settings.admin_cookie_name == "job_outreach_admin_session"
    assert job_settings.resume_tailoring_enabled is True
    assert job_settings.redis_key_prefix == "job_seeker:"
    assert job_settings.debounce_due_zset_key == "inbox:due:job_seeker"
    assert job_settings.send_queue_due_zset_key == "send_queue:due:job_seeker"

    with pytest.raises(ValidationError):
        Settings(
            product_line=ProductLine.PRODUCT_MARKETER,
            **_job_secret_kwargs(),  # type: ignore[arg-type]
            _env_file=None,
        )

    with pytest.raises(ValidationError):
        Settings(
            product_line=ProductLine.ALL,
            **_job_secret_kwargs(),  # type: ignore[arg-type]
            _env_file=None,
        )


@pytest.mark.asyncio
async def test_standalone_job_api_enforces_job_hunt_playbooks_billing_and_resume() -> None:
    """Job Outreach API locks JOB_HUNT mode, Job playbooks, Job billing, and resume tailoring."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    raw_store = InMemoryStore()
    job_settings = Settings(**_job_secret_kwargs(), _env_file=None)  # type: ignore[arg-type]
    job_app = create_app(job_settings)

    def _http_handler(request: httpx.Request) -> httpx.Response:
        if "live.dodopayments.com/checkouts" in str(request.url):
            payload = json.loads(request.content.decode("utf-8"))
            product_id = payload["product_cart"][0]["product_id"]
            return httpx.Response(
                200,
                json={
                    "checkout_url": f"https://checkout.dodopayments.com/{product_id}",
                    "session_id": f"sess_{product_id}",
                },
            )
        return httpx.Response(404)

    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(_http_handler)) as upstream:
            job_app.state.redis_client = fake_redis
            job_app.state.http_client = upstream
            wire_messaging_services(
                job_app,
                redis_client=fake_redis,
                settings=job_settings,
                http_client=upstream,
            )
            wire_web_and_billing_services(
                job_app,
                db_engine=engine,
                redis_client=fake_redis,
                settings=job_settings,
                raw_store=raw_store,
                http_client=upstream,
            )
            wire_admin_services(
                job_app,
                db_engine=engine,
                redis_client=fake_redis,
                settings=job_settings,
                http_client=upstream,
            )

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=job_app), base_url="http://job.test"
            ) as job_client:
                health = await job_client.get("/health")
                assert health.status_code == 200
                assert health.json()["product"] == "job_seeker"

                login = await _login_customer(job_client, email="engineer@jobtest.dev")
                assert "job_outreach_session" in login.cookies
                assert "gtm_outreach_session" not in login.cookies

                body = login.json()
                assert body["workspace"]["mode"] == "JOB_HUNT"
                headers = {"Authorization": f"Bearer {body['access_token']}"}

                # Cross-product workspace mode switching is rejected
                bad_switch = await job_client.patch(
                    "/api/v1/dashboard/workspace",
                    headers=headers,
                    json={"mode": "PRODUCT_MARKETING"},
                )
                assert bad_switch.status_code == 400

                admin_req = await job_client.post(
                    "/admin-api/auth/request-code",
                    json={"email": "admin@outreach.internal"},
                )
                assert admin_req.status_code == 200
                admin_ver = await job_client.post(
                    "/admin-api/auth/verify",
                    json={"email": "admin@outreach.internal", "code": admin_req.json()["dev_code"]},
                )
                assert admin_ver.status_code == 200
                admin_headers = {"Authorization": f"Bearer {admin_ver.json()['access_token']}"}
                bad_admin_toggle = await job_client.post(
                    f"/admin-api/tenants/{body['user']['id']}/workspace-mode",
                    headers=admin_headers,
                    json={"mode": "PRODUCT_MARKETING", "reason": "Cross-mode check"},
                )
                assert bad_admin_toggle.status_code == 400

                # Playbook separation: Job built-ins included, GTM built-ins excluded & blocked
                pb = await job_client.get("/api/v1/dashboard/playbooks", headers=headers)
                assert pb.status_code == 200
                slugs = {item["slug"] for item in pb.json()["playbooks"]}
                assert "founder_technical_pitch" in slugs
                assert "product_beta_invite" not in slugs

                cross_pb_put = await job_client.put(
                    "/api/v1/dashboard/playbooks/product_beta_invite?set_active=true",
                    headers=headers,
                    json={
                        "slug": "product_beta_invite",
                        "name": "Cross",
                        "description": "Blocked",
                        "max_words": 100,
                        "tone": "direct",
                        "structure": ["hook"],
                        "highlight_targets": ["metric"],
                    },
                )
                assert cross_pb_put.status_code == 400

                cross_profile_patch = await job_client.patch(
                    "/api/v1/dashboard/profile",
                    headers=headers,
                    json={"active_email_type_slug": "product_beta_invite"},
                )
                assert cross_profile_patch.status_code == 400

                # Billing plan & checkout separation
                bill = await job_client.get("/api/v1/dashboard/billing", headers=headers)
                assert bill.status_code == 200
                assert [p["tier"] for p in bill.json()["plans"]] == [
                    "FREE",
                    "WEEKLY_SPRINT",
                    "JOB_PRO",
                ]

                blocked_checkout = await job_client.post(
                    "/api/v1/dashboard/billing/checkout",
                    headers=headers,
                    json={"plan_tier": "GROWTH", "provider": "dodo"},
                )
                assert blocked_checkout.status_code == 400

                ok_checkout = await job_client.post(
                    "/api/v1/dashboard/billing/checkout",
                    headers=headers,
                    json={"plan_tier": "JOB_PRO", "provider": "dodo"},
                )
                assert ok_checkout.status_code == 200
                assert "prod_job_pro" in ok_checkout.json()["checkout_url"]

                # Resume PDF experience parsing + tailored resume preview enabled
                pdf_bytes = build_minimal_pdf(
                    ["Senior systems engineer with 7 years of experience building telemetry"]
                )
                upload = await job_client.post(
                    "/api/v1/dashboard/onboarding/resume",
                    headers=headers,
                    files={"file": ("resume.pdf", pdf_bytes, "application/pdf")},
                )
                assert upload.status_code == 200

                overview = await job_client.get("/api/v1/dashboard/overview", headers=headers)
                assert overview.json()["profile"]["years_of_experience"] == 7

                tailor = await job_client.get(
                    "/api/v1/dashboard/resume/tailor-preview",
                    headers=headers,
                )
                assert tailor.status_code == 200
                assert tailor.headers["content-type"].startswith("application/pdf")

                # Admin extend-trial rejects cross-product plan and defaults to JOB_PRO
                bad_trial = await job_client.post(
                    f"/admin-api/tenants/{body['user']['id']}/extend-trial",
                    headers=admin_headers,
                    json={"extend_days": 7, "trial_plan_tier": "GROWTH", "reason": "Blocked"},
                )
                assert bad_trial.status_code == 400

                ok_trial = await job_client.post(
                    f"/admin-api/tenants/{body['user']['id']}/extend-trial",
                    headers=admin_headers,
                    json={"extend_days": 7, "reason": "Job default trial upgrade"},
                )
                assert ok_trial.status_code == 200
                assert ok_trial.json()["plan_tier"] == "JOB_PRO"

                # Billing webhook rejects cross-product GROWTH tier
                wh_res = await job_app.state.billing_service.process_webhook(
                    BillingWebhookEvent(
                        provider=BillingProvider.DODO,
                        event_id="evt_wrong_mkt_on_job",
                        event_type="subscription.active",
                        user_id=body["user"]["id"],
                        plan_tier=PlanTier.GROWTH,
                        status=SubscriptionStatus.ACTIVE,
                    )
                )
                assert wh_res.status == "ignored_wrong_product"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_job_redis_queues_hitl_resume_button_and_worker_scope() -> None:
    """Job Redis queues, HITL Resume button, and MorningDropWorker stay scoped to JOB_HUNT."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    session_provider = AsyncSessionProvider(session_factory=session_factory)
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    raw_store = InMemoryStore()
    memory_store = TenantMemoryStore(raw_store)

    now_ms = 1_700_000_000_000
    job_settings = Settings(**_job_secret_kwargs(), _env_file=None)  # type: ignore[arg-type]
    cipher = TokenCipher.from_settings(job_settings)

    clamped = get_product_plan_entitlement(PlanTier.GROWTH, ProductLine.JOB_SEEKER)
    assert clamped.tier == PlanTier.FREE

    debouncer = RedisDebounceBuffer(
        fake_redis,
        due_zset_key=job_settings.debounce_due_zset_key,
        key_prefix=job_settings.redis_key_prefix,
        window_seconds=4.0,
        clock_ms=lambda: now_ms,
    )
    await debouncer.push_event(
        NormalizedInboundEvent(
            event_id="evt_job_1",
            channel=ChannelType.TELEGRAM,
            tenant_id="user_job",
            external_user_id="ext_job_1",
            workspace_id="ws_job",
            chat_id="chat_job",
            text="Apply to Acme",
            received_at=datetime(2026, 12, 3, 10, 0, tzinfo=UTC),
        )
    )
    debouncer._clock_ms = lambda: now_ms + 5000
    turns = await debouncer.pop_due_turns()
    assert len(turns) == 1
    assert turns[0].combined_text == "Apply to Acme"

    ids = RedisChannelIdentityStore(fake_redis, cipher, key_prefix=job_settings.redis_key_prefix)
    await ids.bind_channel_user(
        TenantBinding(
            tenant_id="tenant_job",
            workspace_id="ws_job",
            channel=ChannelType.TELEGRAM,
            external_user_id="tg_999",
            external_chat_id="chat_999",
        )
    )
    resolved = await ids.resolve_tenant(
        ChannelType.TELEGRAM, external_chat_id="chat_999", external_user_id="tg_999"
    )
    assert resolved is not None and resolved.tenant_id == "tenant_job"

    try:
        now = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
        async with session_provider.acquire() as db:
            ws_repo = WorkspaceRepository(db)
            job_user, job_ws = await ws_repo.create_user_with_default_workspace(
                email="job@worker.test",
                plan_tier=PlanTier.JOB_PRO,
                mode=WorkspaceMode.JOB_HUNT,
            )
            await ws_repo.create_user_with_default_workspace(
                email="other@worker.test",
                plan_tier=PlanTier.FREE,
                mode=WorkspaceMode.PRODUCT_MARKETING,
            )
            startup = await SharedStartupRepository(db).upsert_startup(
                company_name="SignalCorp",
                domain="signalcorp.dev",
                website_url="https://signalcorp.dev",
            )
            contact = await SharedStartupRepository(db).upsert_contact(
                startup_id=startup.id,
                full_name="Pat Leader",
                role_title="CTO",
                contact_email="pat@signalcorp.dev",
                email_source="https://signalcorp.dev/team",
                verification_status=VerificationStatus.VERIFIED,
            )
            lead = await ApplicationLedgerRepository(db).create_lead(
                user_id=job_user.id,
                workspace_id=job_ws.id,
                startup_id=startup.id,
                contact_id=contact.id,
                status=LeadStatus.DRAFT_READY,
                match_score=0.92,
            )
            await OAuthCredentialRepository(db, cipher).upsert_credential(
                user_id=job_user.id,
                provider=OAuthProvider.GOOGLE_GMAIL,
                account_email="job@gmail.com",
                refresh_token="ref_job",
                access_token="acc_job",
                token_expires_at=now + timedelta(days=1),
            )

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _req: httpx.Response(200, text="<html></html>"))
        ) as http_client:
            queue = JitteredSendQueueService.from_settings(
                job_settings,
                session_provider=session_provider,
                redis_client=fake_redis,
                memory_store=memory_store,
                http_client=http_client,
                clock=lambda: now,
            )
            enq = await queue.enqueue_approved_send(
                ApprovedSendPayload(
                    lead_id=str(lead.id),
                    user_id=str(job_user.id),
                    workspace_id=str(job_ws.id),
                    startup_id=str(startup.id),
                    company_name="SignalCorp",
                    recipient_email="pat@signalcorp.dev",
                    target_kind="founder",
                    email_source="https://signalcorp.dev/team",
                    email_type_slug="founder_technical_pitch",
                    subject="Job Pitch",
                    plain_body="Hi Pat,\n\nBuilt telemetry.\n\nBest,\nJob",
                ),
                now=now,
            )
            assert enq.status == "QUEUED"
            zset_items = await fake_redis.zrange(job_settings.send_queue_due_zset_key, 0, -1)
            assert len(zset_items) == 1

            hitl = OutreachHITLService.from_settings(
                job_settings,
                raw_store=raw_store,
                session_provider=session_provider,
                checkpointer=MemorySaver(),
                http_client=http_client,
            )
            outcome = await hitl.start_review(
                user_id=job_user.id,
                workspace_id=job_ws.id,
                lead_id=lead.id,
                channel=ChannelType.SLACK,
                chat_id="C_JOB_1",
            )
            assert outcome.status == "AWAITING_REVIEW"
            assert outcome.preview_card is not None
            action_ids = {b.action_id for b in outcome.preview_card.buttons}
            assert HITLActionId.TOGGLE_RESUME.value in action_ids
            assert "Resume PDF:" in outcome.preview_card.footer
            assert outcome.draft is not None
            assert outcome.draft.email_type_slug == "founder_technical_pitch"

        class _StubMatching:
            async def run_for_workspace(
                self, *, user_id: uuid.UUID, workspace_id: uuid.UUID, **_kwargs: object
            ) -> MorningDropUserSummary:
                return MorningDropUserSummary(
                    user_id=str(user_id),
                    workspace_id=str(workspace_id),
                    local_date="2026-12-03",
                )

        morning = MorningDropWorker(
            session_provider=session_provider,
            matching_service=_StubMatching(),  # type: ignore[arg-type]
            redis_client=fake_redis,
            refresh_feeds_on_run=False,
            run_discovery_queries=False,
            workspace_mode=WorkspaceMode.JOB_HUNT,
        )
        summary = await morning.run_once(now=datetime(2026, 12, 3, 8, 5, tzinfo=UTC))
        assert summary.errors == 0
        assert summary.workspaces_checked == 1
        assert [r.workspace_id for r in summary.per_workspace] == [str(job_ws.id)]
    finally:
        await engine.dispose()
