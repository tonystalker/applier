"""Integration & unit verification for the standalone GTM Outreach Copilot stack."""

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


def _gtm_secret_kwargs() -> dict[str, object]:
    return {
        "app_env": "test",
        "debug": True,
        "log_level": "DEBUG",
        "log_json": False,
        "secret_key": SecretStr("gtm-test-secret-key-at-least-32-chars!!"),
        "oauth_encryption_key": SecretStr(generate_fernet_key()),
        "admin_jwt_secret": SecretStr("isolated-admin-jwt-secret-key-at-least-32"),
        "admin_encryption_key": SecretStr(generate_fernet_key()),
        "admin_allowed_emails": ["admin@outreach.internal"],
        "dodo_api_key": SecretStr("dodo_live_test"),
        "dodo_product_weekly_sprint": "prod_weekly",
        "dodo_product_growth": "prod_growth",
        "rate_limit_auth_requests_per_minute": 50,
        "trust_proxy_headers": True,
    }


async def _login_customer(
    client: httpx.AsyncClient,
    *,
    email: str,
    full_name: str = "GTM Tester",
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


def test_gtm_settings_enforce_product_line_ports_cookies_and_redis_keys() -> None:
    """Standalone GTM Settings enforce port 8001, cookies, and product_marketer Redis keys."""
    mkt_settings = Settings(**_gtm_secret_kwargs(), _env_file=None)  # type: ignore[arg-type]

    assert mkt_settings.product_line == ProductLine.PRODUCT_MARKETER
    assert mkt_settings.allowed_workspace_mode == WorkspaceMode.PRODUCT_MARKETING
    assert mkt_settings.api_port == 8001
    assert mkt_settings.frontend_url == "http://localhost:3001"
    assert mkt_settings.session_cookie_name == "gtm_outreach_session"
    assert mkt_settings.admin_cookie_name == "gtm_outreach_admin_session"
    assert mkt_settings.resume_tailoring_enabled is False
    assert mkt_settings.redis_key_prefix == "product_marketer:"
    assert mkt_settings.debounce_due_zset_key == "inbox:due:product_marketer"
    assert mkt_settings.send_queue_due_zset_key == "send_queue:due:product_marketer"

    with pytest.raises(ValidationError):
        Settings(
            product_line=ProductLine.JOB_SEEKER,
            **_gtm_secret_kwargs(),  # type: ignore[arg-type]
            _env_file=None,
        )

    with pytest.raises(ValidationError):
        Settings(
            product_line=ProductLine.ALL,
            **_gtm_secret_kwargs(),  # type: ignore[arg-type]
            _env_file=None,
        )


@pytest.mark.asyncio
async def test_standalone_gtm_api_enforces_marketing_playbooks_billing_and_no_resume() -> None:
    """GTM API locks PRODUCT_MARKETING mode, GTM playbooks, GTM billing, and hides resume PDF."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    raw_store = InMemoryStore()
    mkt_settings = Settings(**_gtm_secret_kwargs(), _env_file=None)  # type: ignore[arg-type]
    mkt_app = create_app(mkt_settings)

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
            mkt_app.state.redis_client = fake_redis
            mkt_app.state.http_client = upstream
            wire_messaging_services(
                mkt_app,
                redis_client=fake_redis,
                settings=mkt_settings,
                http_client=upstream,
            )
            wire_web_and_billing_services(
                mkt_app,
                db_engine=engine,
                redis_client=fake_redis,
                settings=mkt_settings,
                raw_store=raw_store,
                http_client=upstream,
            )
            wire_admin_services(
                mkt_app,
                db_engine=engine,
                redis_client=fake_redis,
                settings=mkt_settings,
                http_client=upstream,
            )

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=mkt_app), base_url="http://mkt.test"
            ) as mkt_client:
                health = await mkt_client.get("/health")
                assert health.status_code == 200
                assert health.json()["product"] == "product_marketer"

                login = await _login_customer(mkt_client, email="founder@gtmtest.dev")
                assert "gtm_outreach_session" in login.cookies
                assert "job_outreach_session" not in login.cookies

                body = login.json()
                assert body["workspace"]["mode"] == "PRODUCT_MARKETING"
                headers = {"Authorization": f"Bearer {body['access_token']}"}

                # Cross-product workspace mode switching is rejected
                bad_switch = await mkt_client.patch(
                    "/api/v1/dashboard/workspace",
                    headers=headers,
                    json={"mode": "JOB_HUNT"},
                )
                assert bad_switch.status_code == 400

                admin_req = await mkt_client.post(
                    "/admin-api/auth/request-code",
                    json={"email": "admin@outreach.internal"},
                )
                assert admin_req.status_code == 200
                admin_ver = await mkt_client.post(
                    "/admin-api/auth/verify",
                    json={"email": "admin@outreach.internal", "code": admin_req.json()["dev_code"]},
                )
                assert admin_ver.status_code == 200
                admin_headers = {"Authorization": f"Bearer {admin_ver.json()['access_token']}"}
                bad_admin_toggle = await mkt_client.post(
                    f"/admin-api/tenants/{body['user']['id']}/workspace-mode",
                    headers=admin_headers,
                    json={"mode": "JOB_HUNT", "reason": "Cross-mode check"},
                )
                assert bad_admin_toggle.status_code == 400

                # Playbook separation: GTM built-ins included, Job built-ins excluded & blocked
                pb = await mkt_client.get("/api/v1/dashboard/playbooks", headers=headers)
                assert pb.status_code == 200
                slugs = {item["slug"] for item in pb.json()["playbooks"]}
                assert "product_beta_invite" in slugs
                assert "founder_technical_pitch" not in slugs

                cross_pb_put = await mkt_client.put(
                    "/api/v1/dashboard/playbooks/founder_technical_pitch?set_active=true",
                    headers=headers,
                    json={
                        "slug": "founder_technical_pitch",
                        "name": "Cross",
                        "description": "Blocked",
                        "max_words": 100,
                        "tone": "direct",
                        "structure": ["hook"],
                        "highlight_targets": ["metric"],
                    },
                )
                assert cross_pb_put.status_code == 400

                cross_profile_patch = await mkt_client.patch(
                    "/api/v1/dashboard/profile",
                    headers=headers,
                    json={"active_email_type_slug": "founder_technical_pitch"},
                )
                assert cross_profile_patch.status_code == 400

                # Custom playbooks still succeed
                custom_put = await mkt_client.put(
                    "/api/v1/dashboard/playbooks/custom_launch_pitch?set_active=true",
                    headers=headers,
                    json={
                        "slug": "custom_launch_pitch",
                        "name": "Custom Launch Pitch",
                        "description": "Custom GTM playbook",
                        "max_words": 110,
                        "tone": "direct",
                        "structure": ["signal_hook", "proof"],
                        "highlight_targets": ["metric"],
                    },
                )
                assert custom_put.status_code == 200

                # Billing plan & checkout separation
                bill = await mkt_client.get("/api/v1/dashboard/billing", headers=headers)
                assert bill.status_code == 200
                assert [p["tier"] for p in bill.json()["plans"]] == [
                    "FREE",
                    "WEEKLY_SPRINT",
                    "GROWTH",
                ]

                blocked_checkout = await mkt_client.post(
                    "/api/v1/dashboard/billing/checkout",
                    headers=headers,
                    json={"plan_tier": "JOB_PRO", "provider": "dodo"},
                )
                assert blocked_checkout.status_code == 400

                ok_checkout = await mkt_client.post(
                    "/api/v1/dashboard/billing/checkout",
                    headers=headers,
                    json={"plan_tier": "GROWTH", "provider": "dodo"},
                )
                assert ok_checkout.status_code == 200
                assert "prod_growth" in ok_checkout.json()["checkout_url"]

                # PDF deck upload does NOT infer years_of_experience; tailor-preview returns 404
                pdf_bytes = build_minimal_pdf(
                    ["Senior systems engineer with 7 years of experience building telemetry"]
                )
                upload = await mkt_client.post(
                    "/api/v1/dashboard/onboarding/resume",
                    headers=headers,
                    files={"file": ("product_deck.pdf", pdf_bytes, "application/pdf")},
                )
                assert upload.status_code == 200

                overview = await mkt_client.get("/api/v1/dashboard/overview", headers=headers)
                assert overview.json()["profile"]["years_of_experience"] is None

                tailor = await mkt_client.get(
                    "/api/v1/dashboard/resume/tailor-preview",
                    headers=headers,
                )
                assert tailor.status_code == 404

                # Admin extend-trial rejects cross-product plan and defaults to GROWTH
                bad_trial = await mkt_client.post(
                    f"/admin-api/tenants/{body['user']['id']}/extend-trial",
                    headers=admin_headers,
                    json={"extend_days": 7, "trial_plan_tier": "JOB_PRO", "reason": "Blocked"},
                )
                assert bad_trial.status_code == 400

                ok_trial = await mkt_client.post(
                    f"/admin-api/tenants/{body['user']['id']}/extend-trial",
                    headers=admin_headers,
                    json={"extend_days": 7, "reason": "GTM default trial upgrade"},
                )
                assert ok_trial.status_code == 200
                assert ok_trial.json()["plan_tier"] == "GROWTH"

                # Billing webhook rejects cross-product JOB_PRO tier
                wh_res = await mkt_app.state.billing_service.process_webhook(
                    BillingWebhookEvent(
                        provider=BillingProvider.DODO,
                        event_id="evt_wrong_job_on_mkt",
                        event_type="subscription.active",
                        user_id=body["user"]["id"],
                        plan_tier=PlanTier.JOB_PRO,
                        status=SubscriptionStatus.ACTIVE,
                    )
                )
                assert wh_res.status == "ignored_wrong_product"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_gtm_redis_queues_hitl_card_omits_resume_and_worker_scope() -> None:
    """GTM Redis queues, HITL card omitting Resume PDF, and MorningDropWorker stay scoped."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    session_provider = AsyncSessionProvider(session_factory=session_factory)
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    raw_store = InMemoryStore()
    memory_store = TenantMemoryStore(raw_store)

    now_ms = 1_700_000_000_000
    mkt_settings = Settings(**_gtm_secret_kwargs(), _env_file=None)  # type: ignore[arg-type]
    cipher = TokenCipher.from_settings(mkt_settings)

    clamped = get_product_plan_entitlement(PlanTier.JOB_PRO, ProductLine.PRODUCT_MARKETER)
    assert clamped.tier == PlanTier.FREE

    debouncer = RedisDebounceBuffer(
        fake_redis,
        due_zset_key=mkt_settings.debounce_due_zset_key,
        key_prefix=mkt_settings.redis_key_prefix,
        window_seconds=4.0,
        clock_ms=lambda: now_ms,
    )
    await debouncer.push_event(
        NormalizedInboundEvent(
            event_id="evt_mkt_1",
            channel=ChannelType.SLACK,
            tenant_id="user_mkt",
            external_user_id="ext_mkt_1",
            workspace_id="ws_mkt",
            chat_id="chat_mkt",
            text="Pitch Northstar",
            received_at=datetime(2026, 12, 3, 10, 0, tzinfo=UTC),
        )
    )
    debouncer._clock_ms = lambda: now_ms + 5000
    turns = await debouncer.pop_due_turns()
    assert len(turns) == 1
    assert turns[0].combined_text == "Pitch Northstar"

    ids = RedisChannelIdentityStore(fake_redis, cipher, key_prefix=mkt_settings.redis_key_prefix)
    await ids.bind_channel_user(
        TenantBinding(
            tenant_id="tenant_mkt",
            workspace_id="ws_mkt",
            channel=ChannelType.TELEGRAM,
            external_user_id="tg_999",
            external_chat_id="chat_999",
        )
    )
    resolved = await ids.resolve_tenant(
        ChannelType.TELEGRAM, external_chat_id="chat_999", external_user_id="tg_999"
    )
    assert resolved is not None and resolved.tenant_id == "tenant_mkt"

    try:
        now = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
        async with session_provider.acquire() as db:
            ws_repo = WorkspaceRepository(db)
            mkt_user, mkt_ws = await ws_repo.create_user_with_default_workspace(
                email="mkt@worker.test",
                plan_tier=PlanTier.GROWTH,
                mode=WorkspaceMode.PRODUCT_MARKETING,
            )
            await ws_repo.create_user_with_default_workspace(
                email="other@worker.test",
                plan_tier=PlanTier.FREE,
                mode=WorkspaceMode.JOB_HUNT,
            )
            startup = await SharedStartupRepository(db).upsert_startup(
                company_name="Vektor AI",
                domain="vektor.ai",
                website_url="https://vektor.ai",
            )
            contact = await SharedStartupRepository(db).upsert_contact(
                startup_id=startup.id,
                full_name="Dana Buyer",
                role_title="VP Engineering",
                contact_email="dana@vektor.ai",
                email_source="https://vektor.ai/team",
                verification_status=VerificationStatus.VERIFIED,
            )
            lead = await ApplicationLedgerRepository(db).create_lead(
                user_id=mkt_user.id,
                workspace_id=mkt_ws.id,
                startup_id=startup.id,
                contact_id=contact.id,
                status=LeadStatus.DRAFT_READY,
                match_score=0.91,
            )
            await OAuthCredentialRepository(db, cipher).upsert_credential(
                user_id=mkt_user.id,
                provider=OAuthProvider.GOOGLE_GMAIL,
                account_email="mkt@gmail.com",
                refresh_token="ref_mkt",
                access_token="acc_mkt",
                token_expires_at=now + timedelta(days=1),
            )

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _req: httpx.Response(200, text="<html></html>"))
        ) as http_client:
            queue = JitteredSendQueueService.from_settings(
                mkt_settings,
                session_provider=session_provider,
                redis_client=fake_redis,
                memory_store=memory_store,
                http_client=http_client,
                clock=lambda: now,
            )
            enq = await queue.enqueue_approved_send(
                ApprovedSendPayload(
                    lead_id=str(lead.id),
                    user_id=str(mkt_user.id),
                    workspace_id=str(mkt_ws.id),
                    startup_id=str(startup.id),
                    company_name="Vektor AI",
                    recipient_email="dana@vektor.ai",
                    target_kind="founder",
                    email_source="https://vektor.ai/team",
                    email_type_slug="product_beta_invite",
                    subject="GTM Pitch",
                    plain_body="Hi Dana,\n\nSaw launch.\n\nBest,\nMkt",
                ),
                now=now,
            )
            assert enq.status == "QUEUED"
            zset_items = await fake_redis.zrange(mkt_settings.send_queue_due_zset_key, 0, -1)
            assert len(zset_items) == 1

            hitl = OutreachHITLService.from_settings(
                mkt_settings,
                raw_store=raw_store,
                session_provider=session_provider,
                checkpointer=MemorySaver(),
                http_client=http_client,
            )
            outcome = await hitl.start_review(
                user_id=mkt_user.id,
                workspace_id=mkt_ws.id,
                lead_id=lead.id,
                channel=ChannelType.SLACK,
                chat_id="C_GTM_1",
            )
            assert outcome.status == "AWAITING_REVIEW"
            assert outcome.preview_card is not None
            action_ids = {b.action_id for b in outcome.preview_card.buttons}
            assert HITLActionId.TOGGLE_RESUME.value not in action_ids
            assert "Resume PDF:" not in outcome.preview_card.footer
            assert outcome.draft is not None
            assert outcome.draft.attach_resume_pdf is False
            assert outcome.draft.email_type_slug == "product_beta_invite"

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
            workspace_mode=WorkspaceMode.PRODUCT_MARKETING,
        )
        summary = await morning.run_once(now=datetime(2026, 12, 3, 8, 5, tzinfo=UTC))
        assert summary.errors == 0
        assert summary.workspaces_checked == 1
        assert [r.workspace_id for r in summary.per_workspace] == [str(mkt_ws.id)]
    finally:
        await engine.dispose()
