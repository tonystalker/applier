"""Integration tests for Part A2 Tenant Ops, Billing Reconciliation, Referrals & Impersonation."""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from datetime import UTC, datetime, timedelta

import fakeredis.aioredis
import httpx
import pytest
from langgraph.store.memory import InMemoryStore
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import Settings
from app.core.crypto import TokenCipher, generate_fernet_key
from app.db.admin_repositories import AdminRepository
from app.db.base import Base
from app.db.models import (
    BillingSubscription,
    ReferralRedemption,
    SentEmail,
    TenantQuotaOverride,
    User,
    Workspace,
)
from app.db.repositories import (
    ApplicationLedgerRepository,
    OAuthCredentialRepository,
    SharedStartupRepository,
    UserRuleRepository,
    WorkspaceRepository,
)
from app.domain.channels import ChannelType
from app.domain.drafting import ApprovedSendPayload
from app.domain.enums import OAuthProvider, PlanTier, RuleCategory
from app.domain.memory import UserProfileSchema
from app.main import (
    create_app,
    wire_admin_services,
    wire_messaging_services,
    wire_web_and_billing_services,
)
from app.memory.store import TenantMemoryStore
from app.services.channel_identity import TenantBinding
from app.services.gmail_sender import GmailAPIClient
from app.services.send_queue import JitteredSendQueueService


def _part_a2_settings(base: Settings) -> Settings:
    return base.model_copy(
        update={
            "secret_key": SecretStr("customer-session-secret-key-at-least-32-chars"),
            "oauth_encryption_key": SecretStr(generate_fernet_key()),
            "admin_jwt_secret": SecretStr("isolated-admin-jwt-secret-key-at-least-32"),
            "admin_encryption_key": SecretStr(generate_fernet_key()),
            "admin_allowed_emails": [
                "boss@outreach.internal",
                "ops@outreach.internal",
                "support@outreach.internal",
            ],
            "dodo_api_key": SecretStr("dodo_live_api_key_test"),
            "dodo_webhook_secret": SecretStr("dodo_webhook_secret_test"),
            "dodo_product_weekly_sprint": "prod_dodo_weekly",
            "dodo_product_job_pro": "prod_dodo_job_pro",
            "paddle_api_key": SecretStr("paddle_live_api_key_test"),
            "paddle_price_weekly_sprint": "pri_paddle_weekly",
            "paddle_price_job_pro": "pri_paddle_job_pro",
            "trust_proxy_headers": True,
        }
    )


async def _login_admin(client: httpx.AsyncClient, email: str) -> tuple[str, dict[str, object]]:
    req = await client.post("/admin-api/auth/request-code", json={"email": email})
    assert req.status_code == 200, req.text
    ver = await client.post(
        "/admin-api/auth/verify",
        json={"email": email, "code": req.json()["dev_code"]},
    )
    assert ver.status_code == 200, ver.text
    return str(ver.json()["access_token"]), ver.json()


async def _login_customer(
    client: httpx.AsyncClient,
    *,
    email: str,
    full_name: str = "Customer User",
    referral_code: str | None = None,
    ip: str = "198.51.100.1",
) -> tuple[str, dict[str, object]]:
    headers = {"X-Forwarded-For": ip}
    ml = await client.post(
        "/api/v1/auth/magic-link",
        json={"email": email, "full_name": full_name},
        headers=headers,
    )
    assert ml.status_code == 200, ml.text
    payload: dict[str, object] = {"email": email, "code": ml.json()["dev_code"]}
    if referral_code is not None:
        payload["referral_code"] = referral_code
    ver = await client.post("/api/v1/auth/verify", json=payload, headers=headers)
    assert ver.status_code == 200, ver.text
    return str(ver.json()["access_token"]), ver.json()


@pytest.mark.asyncio
async def test_part_a2_tenant_ops_billing_referrals_and_impersonation(
    test_settings: Settings,
) -> None:
    """Verify Part A2 unified search, overrides, MoR resync, referral fraud & impersonation."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    raw_store = InMemoryStore()
    configured = _part_a2_settings(test_settings)

    def _mor_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/subscriptions/sub_dodo_alice":
            assert request.headers.get("Authorization") == "Bearer dodo_live_api_key_test"
            return httpx.Response(
                200,
                json={
                    "subscription_id": "sub_dodo_alice",
                    "customer": {"customer_id": "cust_dodo_alice"},
                    "product_id": "prod_dodo_job_pro",
                    "status": "active",
                    "next_billing_date": "2026-12-31T00:00:00Z",
                    "cancel_at_next_billing_date": False,
                },
            )
        if request.url.path == "/subscriptions/sub_paddle_bob":
            assert request.headers.get("Authorization") == "Bearer paddle_live_api_key_test"
            return httpx.Response(
                200,
                json={
                    "data": {
                        "id": "sub_paddle_bob",
                        "customer_id": "ctm_paddle_bob",
                        "status": "canceled",
                        "items": [{"price": {"id": "pri_paddle_job_pro"}}],
                    }
                },
            )
        return httpx.Response(404, json={"error": "not found"})

    mock_http = httpx.AsyncClient(transport=httpx.MockTransport(_mor_handler))
    app = create_app(configured)
    app.state.redis_client = fake_redis
    app.state.http_client = mock_http
    wire_messaging_services(
        app,
        redis_client=fake_redis,
        settings=configured,
        http_client=mock_http,
    )
    wire_web_and_billing_services(
        app,
        db_engine=engine,
        redis_client=fake_redis,
        settings=configured,
        raw_store=raw_store,
        http_client=mock_http,
    )
    wire_admin_services(
        app,
        db_engine=engine,
        redis_client=fake_redis,
        settings=configured,
        http_client=mock_http,
    )

    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="https://api.test") as client:
            # Bootstrap SUPER_ADMIN, OPS, SUPPORT operators
            super_token, _ = await _login_admin(client, "boss@outreach.internal")
            ops_req = await client.post(
                "/admin-api/admin-users",
                json={
                    "email": "ops@outreach.internal",
                    "role": "OPS",
                    "is_active": True,
                    "reason": "Provision OPS operator for Part A2",
                },
                headers={"Authorization": f"Bearer {super_token}"},
            )
            assert ops_req.status_code == 200
            ops_token, _ = await _login_admin(client, "ops@outreach.internal")
            support_token, _ = await _login_admin(client, "support@outreach.internal")

            # Provision customer Alice + bind Telegram, Slack, Sendblue phone, Gmail & rules
            alice_token, alice_auth = await _login_customer(
                client,
                email="alice.founder@gmail.com",
                full_name="Alice Founder",
                ip="198.51.100.10",
            )
            alice_id = str(alice_auth["user"]["id"])  # type: ignore[index]
            alice_ws_id = str(alice_auth["workspace"]["id"])  # type: ignore[index]

            identity_store = app.state.identity_store
            await identity_store.bind_channel_user(
                TenantBinding(
                    tenant_id=alice_id,
                    workspace_id=alice_ws_id,
                    channel=ChannelType.TELEGRAM,
                    external_user_id="tg_user_998811",
                    external_chat_id="99881122",
                )
            )
            await identity_store.bind_team_user(
                channel=ChannelType.SLACK,
                external_team_id="T09SLACK123",
                external_user_id="U09ALICE",
                tenant_id=alice_id,
                workspace_id=alice_ws_id,
            )
            await identity_store.bind_channel_user(
                TenantBinding(
                    tenant_id=alice_id,
                    workspace_id=alice_ws_id,
                    channel=ChannelType.SENDBLUE,
                    external_user_id="+14155550199",
                    external_chat_id="+14155550199",
                )
            )

            cipher = TokenCipher.from_settings(configured)
            async with app.state.session_provider.acquire() as db_session:
                alice_uuid = uuid.UUID(alice_id)
                ws_uuid = uuid.UUID(alice_ws_id)
                await UserRuleRepository(db_session).upsert_rule(
                    user_id=alice_uuid,
                    workspace_id=ws_uuid,
                    category=RuleCategory.TONE,
                    rule_value="concise",
                )
                await OAuthCredentialRepository(db_session, cipher).upsert_credential(
                    user_id=alice_uuid,
                    provider=OAuthProvider.GOOGLE_GMAIL,
                    account_email="alice@gmail.com",
                    refresh_token="super-secret-oauth-refresh-token",
                    access_token="super-secret-oauth-access-token",
                    scopes=["https://www.googleapis.com/auth/gmail.send"],
                )
                startup = await SharedStartupRepository(db_session).upsert_startup(
                    domain="acme-ai.dev",
                    company_name="Acme AI",
                    website_url="https://acme-ai.dev",
                )
                lead = await ApplicationLedgerRepository(db_session).create_lead(
                    user_id=alice_uuid,
                    workspace_id=ws_uuid,
                    startup_id=startup.id,
                )
                db_session.add(
                    SentEmail(
                        user_id=alice_uuid,
                        workspace_id=ws_uuid,
                        thread_id=uuid.uuid4(),
                        gmail_message_id="msg_1",
                        rfc_message_id_header="<msg1@test>",
                        recipient_email="founder@acme-ai.dev",
                        subject="Hello",
                        plain_body="Pitch body",
                        proof_points_used=[],
                        sequence_step=0,
                        has_resume_attachment=False,
                        sent_at=datetime.now(UTC),
                    )
                )

            await app.state.tenant_memory_store.save_profile(
                user_id=alice_id,
                workspace_id=alice_ws_id,
                profile=UserProfileSchema(
                    full_name="Alice Founder",
                    headline="Distributed Systems Engineer",
                    target_roles=["Founding Engineer"],
                ),
            )

            # 1. Unified search by email, tenant_id, workspace_id, Telegram, Slack, phone
            for query_val in (
                "alice.founder@gmail.com",
                alice_id,
                alice_ws_id,
                "99881122",
                "T09SLACK123",
                "4155550199",
            ):
                sr = await client.get(
                    "/admin-api/tenants",
                    params={"q": query_val},
                    headers={"Authorization": f"Bearer {support_token}"},
                )
                assert sr.status_code == 200, (query_val, sr.text)
                hits = sr.json()["tenants"]
                assert len(hits) == 1, (query_val, hits)
                assert hits[0]["tenant_id"] == alice_id
                assert hits[0]["memory_rules_count"] == 1
                assert hits[0]["emails_sent_total"] == 1

            # 2. Tenant detail view (must NEVER leak raw OAuth refresh/access tokens)
            detail_resp = await client.get(
                f"/admin-api/tenants/{alice_id}",
                headers={"Authorization": f"Bearer {support_token}"},
            )
            assert detail_resp.status_code == 200
            assert "super-secret-oauth" not in detail_resp.text
            detail = detail_resp.json()["tenant"]
            assert detail["gmail_connected"] is True
            assert detail["gmail_account_email"] == "alice@gmail.com"
            assert detail["memory_rules_count"] == 1
            assert detail["profile_summary"]["headline"] == "Distributed Systems Engineer"
            assert detail["usage_stats"]["leads_total"] == 1
            assert detail["usage_stats"]["emails_sent_total"] == 1

            # 3. RBAC check: SUPPORT cannot mutate tenant quota/mode/suspension
            for path, payload in (
                (
                    f"/admin-api/tenants/{alice_id}/extend-trial",
                    {"extend_days": 14, "reason": "Support test"},
                ),
                (
                    f"/admin-api/tenants/{alice_id}/override-cap",
                    {"daily_send_cap": 20, "reason": "Support test"},
                ),
                (
                    f"/admin-api/tenants/{alice_id}/workspace-mode",
                    {"mode": "PRODUCT_MARKETING", "reason": "Support test"},
                ),
                (f"/admin-api/tenants/{alice_id}/suspend", {"reason": "Support test"}),
            ):
                deny = await client.post(
                    path,
                    json=payload,
                    headers={"Authorization": f"Bearer {support_token}"},
                )
                assert deny.status_code == 403

            # 4. Audited tenant actions by OPS: extend trial, override cap, toggle mode, suspend
            bad_reason = await client.post(
                f"/admin-api/tenants/{alice_id}/override-cap",
                json={"daily_send_cap": 20, "reason": "no"},
                headers={"Authorization": f"Bearer {ops_token}"},
            )
            assert bad_reason.status_code == 422

            trial_resp = await client.post(
                f"/admin-api/tenants/{alice_id}/extend-trial",
                json={"extend_days": 14, "reason": "VIP founder beta trial extension"},
                headers={"Authorization": f"Bearer {ops_token}"},
            )
            assert trial_resp.status_code == 200
            assert trial_resp.json()["plan_tier"] == "JOB_PRO"
            assert trial_resp.json()["quota_override"]["trial_expires_at_override"] is not None

            cap_resp = await client.post(
                f"/admin-api/tenants/{alice_id}/override-cap",
                json={"daily_send_cap": 22, "reason": "Verified warm domain override"},
                headers={"Authorization": f"Bearer {ops_token}"},
            )
            assert cap_resp.status_code == 200
            assert cap_resp.json()["quota_override"]["daily_send_cap_override"] == 22

            # Customer dashboard overview immediately reflects daily_cap_override=22
            cust_ov = await client.get(
                "/api/v1/dashboard/overview",
                headers={"Authorization": f"Bearer {alice_token}"},
            )
            assert cust_ov.status_code == 200
            assert cust_ov.json()["warmup"]["effective_daily_limit"] == 22

            blocked_mode_resp = await client.post(
                f"/admin-api/tenants/{alice_id}/workspace-mode",
                json={"mode": "PRODUCT_MARKETING", "reason": "Blocked cross-product toggle"},
                headers={"Authorization": f"Bearer {ops_token}"},
            )
            assert blocked_mode_resp.status_code == 400

            mode_resp = await client.post(
                f"/admin-api/tenants/{alice_id}/workspace-mode",
                json={"mode": "JOB_HUNT", "reason": "Confirmed JOB_HUNT mode for tenant"},
                headers={"Authorization": f"Bearer {ops_token}"},
            )
            assert mode_resp.status_code == 200
            assert mode_resp.json()["workspace"]["mode"] == "JOB_HUNT"

            # Suspend tenant -> customer API rejects with 403 -> unsuspend restores access
            susp_resp = await client.post(
                f"/admin-api/tenants/{alice_id}/suspend",
                json={"reason": "Suspected spam blast pending review"},
                headers={"Authorization": f"Bearer {ops_token}"},
            )
            assert susp_resp.status_code == 200
            assert susp_resp.json()["is_active"] is False
            assert susp_resp.json()["quota_override"]["is_suspended"] is True

            blocked_me = await client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {alice_token}"},
            )
            assert blocked_me.status_code == 403

            unsusp_resp = await client.post(
                f"/admin-api/tenants/{alice_id}/unsuspend",
                json={"reason": "Verified false positive with customer"},
                headers={"Authorization": f"Bearer {ops_token}"},
            )
            assert unsusp_resp.status_code == 200
            assert unsusp_resp.json()["is_active"] is True
            assert unsusp_resp.json()["quota_override"]["is_suspended"] is False

            # 5. MoR Billing webhook queue + retry + live resync
            # Send an unmatched Dodo webhook (email doesn't exist yet), then provision user & retry
            raw_dodo_evt = {
                "id": "evt_dodo_unmatched_1",
                "type": "subscription.active",
                "data": {
                    "subscription_id": "sub_dodo_late",
                    "customer": {"customer_id": "cust_late", "email": "lateuser@acme.dev"},
                    "product_id": "prod_dodo_job_pro",
                    "status": "active",
                    "metadata": {"api_key": "should-be-redacted"},
                },
            }
            raw_bytes = json.dumps(raw_dodo_evt).encode("utf-8")
            dodo_sig = hmac.new(
                b"dodo_webhook_secret_test",
                raw_bytes,
                hashlib.sha256,
            ).hexdigest()
            wh_resp = await client.post(
                "/api/v1/webhooks/billing/dodo",
                content=raw_bytes,
                headers={"X-Dodo-Signature": dodo_sig, "Content-Type": "application/json"},
            )
            assert wh_resp.status_code == 200
            assert wh_resp.json()["status"] == "ignored_unmatched_user"

            queue_resp = await client.get(
                "/admin-api/billing/webhooks",
                params={"provider": "dodo"},
                headers={"Authorization": f"Bearer {support_token}"},
            )
            assert queue_resp.status_code == 200
            webhooks = queue_resp.json()["webhooks"]
            assert len(webhooks) == 1
            wh_id = webhooks[0]["id"]
            assert webhooks[0]["payload_json"]["data"]["metadata"]["api_key"] == "[REDACTED]"

            # Provision lateuser@acme.dev and retry the webhook
            _, late_auth = await _login_customer(
                client,
                email="lateuser@acme.dev",
                full_name="Late User",
                ip="198.51.100.77",
            )
            late_id = str(late_auth["user"]["id"])  # type: ignore[index]

            retry_resp = await client.post(
                f"/admin-api/billing/webhooks/{wh_id}/retry",
                json={"reason": "User signed up after webhook arrived"},
                headers={"Authorization": f"Bearer {ops_token}"},
            )
            assert retry_resp.status_code == 200
            assert retry_resp.json()["webhook"]["status"] == "PROCESSED"
            assert retry_resp.json()["webhook"]["tenant_id"] == late_id

            # Live MoR API resync for Alice (Dodo) & Bob (Paddle cancellation)
            resync_alice = await client.post(
                f"/admin-api/billing/resync/{alice_id}",
                json={
                    "provider": "dodo",
                    "subscription_id": "sub_dodo_alice",
                    "reason": "Reconcile Job Pro upgrade after webhook timeout",
                },
                headers={"Authorization": f"Bearer {ops_token}"},
            )
            assert resync_alice.status_code == 200
            assert resync_alice.json()["resync"]["plan_tier"] == "JOB_PRO"
            assert resync_alice.json()["resync"]["subscription_status"] == "active"

            _, bob_auth = await _login_customer(
                client,
                email="bob@builder.io",
                full_name="Bob Builder",
                ip="203.0.113.10",
            )
            bob_id = str(bob_auth["user"]["id"])  # type: ignore[index]
            async with app.state.session_provider.acquire() as db_session:
                db_session.add(
                    BillingSubscription(
                        user_id=uuid.UUID(bob_id),
                        provider="paddle",
                        customer_id="ctm_paddle_bob",
                        subscription_id="sub_paddle_bob",
                        plan_tier=PlanTier.JOB_PRO.value,
                        status="active",
                    )
                )
                bob_u = await db_session.get(User, uuid.UUID(bob_id))
                assert bob_u is not None
                bob_u.plan_tier = PlanTier.JOB_PRO.value

            resync_bob = await client.post(
                f"/admin-api/billing/resync/{bob_id}",
                json={"reason": "Verify Paddle cancellation state"},
                headers={"Authorization": f"Bearer {ops_token}"},
            )
            assert resync_bob.status_code == 200
            assert resync_bob.json()["resync"]["plan_tier"] == "FREE"
            assert resync_bob.json()["resync"]["subscription_status"] == "cancelled"

            # 6. Referral fraud detector & VOID clawback
            alice_ref_info = await client.get(
                "/api/v1/growth/referrals",
                headers={"Authorization": f"Bearer {alice_token}"},
            )
            alice_ref_code = alice_ref_info.json()["referral_code"]

            # Clean referral from distinct IP and corporate domain
            await _login_customer(
                client,
                email="clean.friend@startup.io",
                referral_code=alice_ref_code,
                ip="203.0.113.88",
            )
            # Fraudulent referral 1: same IP as Alice + Gmail dot/plus alias self-referral
            await _login_customer(
                client,
                email="alicefounder+promo@gmail.com",
                referral_code=alice_ref_code,
                ip="198.51.100.10",
            )
            # Fraudulent referral 2: disposable email domain + duplicate cluster IP
            await _login_customer(
                client,
                email="burner1@mailinator.com",
                referral_code=alice_ref_code,
                ip="198.51.100.10",
            )

            scan_resp = await client.post(
                "/admin-api/referrals/scan",
                json={"reason": "Scheduled anti-fraud sweep"},
                headers={"Authorization": f"Bearer {ops_token}"},
            )
            assert scan_resp.status_code == 200
            assert scan_resp.json()["scanned"] == 3
            assert scan_resp.json()["flagged"] == 2

            flagged_resp = await client.get(
                "/admin-api/referrals",
                params={"flagged_only": "true"},
                headers={"Authorization": f"Bearer {support_token}"},
            )
            assert flagged_resp.status_code == 200
            flagged_items = flagged_resp.json()["referrals"]
            assert len(flagged_items) == 2
            all_codes = {
                flag["code"] for item in flagged_items for flag in item["fraud_flags_json"]
            }
            assert "SELF_REFERRAL_EMAIL_ALIAS" in all_codes
            assert "SAME_IP_REFERRER_REFEREE" in all_codes
            assert "DISPOSABLE_EMAIL_DOMAIN" in all_codes
            assert "DUPLICATE_IP_CLUSTER" in all_codes

            # Void one flagged referral and verify bonus days clawed back
            async with app.state.session_provider.acquire() as db_session:
                alice_before_void = await db_session.get(User, uuid.UUID(alice_id))
                assert alice_before_void is not None
                alice_days_before = alice_before_void.bonus_days_balance
            assert alice_days_before == 42  # 3 * 14 days

            void_target_id = flagged_items[0]["id"]
            void_resp = await client.post(
                f"/admin-api/referrals/{void_target_id}/decision",
                json={"decision": "VOID", "reason": "Confirmed self-referral alias abuse"},
                headers={"Authorization": f"Bearer {ops_token}"},
            )
            assert void_resp.status_code == 200
            assert void_resp.json()["referral"]["status"] == "VOIDED"

            async with app.state.session_provider.acquire() as db_session:
                alice_after_void = await db_session.get(User, uuid.UUID(alice_id))
                assert alice_after_void is not None
                assert alice_after_void.bonus_days_balance == 28

            # 7. Safe Impersonation (15-min READ_ONLY default + middleware guard + ELEVATED)
            # SUPPORT cannot request ELEVATED mode
            deny_elev = await client.post(
                f"/admin-api/tenants/{alice_id}/impersonate",
                json={"mode": "ELEVATED", "reason": "Support trying elevation"},
                headers={"Authorization": f"Bearer {support_token}"},
            )
            assert deny_elev.status_code == 403

            imp_resp = await client.post(
                f"/admin-api/tenants/{alice_id}/impersonate",
                json={"reason": "Investigate customer ledger discrepancy"},
                headers={"Authorization": f"Bearer {support_token}"},
            )
            assert imp_resp.status_code == 200
            imp_data = imp_resp.json()
            assert imp_data["impersonation_mode"] == "READ_ONLY"
            assert imp_data["ttl_seconds"] == 900
            imp_token = imp_data["access_token"]

            # Impersonation token MUST NEVER access /admin-api/*
            admin_via_imp = await client.get(
                "/admin-api/tenants",
                headers={"Authorization": f"Bearer {imp_token}"},
            )
            assert admin_via_imp.status_code == 401

            # READ_ONLY allows GET /me and GET /overview with impersonation metadata
            imp_me = await client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {imp_token}"},
            )
            assert imp_me.status_code == 200
            assert imp_me.json()["impersonation"]["active"] is True
            assert imp_me.json()["impersonation"]["mode"] == "READ_ONLY"

            imp_ov = await client.get(
                "/api/v1/dashboard/overview",
                headers={"Authorization": f"Bearer {imp_token}"},
            )
            assert imp_ov.status_code == 200

            # READ_ONLY middleware blocks destructive customer mutations & OAuth init
            blocked_ws = await client.patch(
                "/api/v1/dashboard/workspace",
                json={"daily_cap": 1},
                headers={"Authorization": f"Bearer {imp_token}"},
            )
            assert blocked_ws.status_code == 403
            assert blocked_ws.json()["code"] == "IMPERSONATION_READ_ONLY"

            blocked_oauth = await client.get(
                "/api/v1/dashboard/gmail/authorize",
                headers={"Authorization": f"Bearer {imp_token}"},
            )
            assert blocked_oauth.status_code == 403

            # Logout still works to terminate impersonation session
            imp_logout = await client.post(
                "/api/v1/auth/logout",
                headers={"Authorization": f"Bearer {imp_token}"},
            )
            assert imp_logout.status_code == 200
            assert (
                await client.get(
                    "/api/v1/auth/me",
                    headers={"Authorization": f"Bearer {imp_token}"},
                )
            ).status_code == 401

            # SUPER_ADMIN can issue ELEVATED impersonation when explicitly requested
            elev_resp = await client.post(
                f"/admin-api/tenants/{alice_id}/impersonate",
                json={"mode": "ELEVATED", "reason": "Emergency workspace fix with consent"},
                headers={"Authorization": f"Bearer {super_token}"},
            )
            assert elev_resp.status_code == 200
            elev_token = elev_resp.json()["access_token"]
            elev_patch = await client.patch(
                "/api/v1/dashboard/workspace",
                json={"name": "Elevated Support Fix"},
                headers={"Authorization": f"Bearer {elev_token}"},
            )
            assert elev_patch.status_code == 200
            assert elev_patch.json()["workspace"]["name"] == "Elevated Support Fix"

            # Verify audit_logs recorded every action and NEVER persisted raw impersonation JWT
            async with app.state.session_provider.acquire() as db_session:
                logs = await AdminRepository(db_session).list_audit_logs(limit=50)
                actions = {entry.action for entry in logs}
                assert {
                    "TENANT_TRIAL_EXTENDED",
                    "TENANT_CAP_OVERRIDDEN",
                    "TENANT_WORKSPACE_MODE_UPDATED",
                    "TENANT_SUSPENDED",
                    "TENANT_UNSUSPENDED",
                    "BILLING_WEBHOOK_RETRIED",
                    "BILLING_RESYNCED",
                    "REFERRAL_FRAUD_SCANNED",
                    "REFERRAL_VOIDED",
                    "TENANT_IMPERSONATION_STARTED",
                }.issubset(actions)
                for entry in logs:
                    serialized = json.dumps(entry.after_state_json or {})
                    assert imp_token not in serialized
                    assert elev_token not in serialized

            # Keep lead reference used so ruff doesn't complain
            assert lead.id is not None
    finally:
        await mock_http.aclose()
        await fake_redis.aclose()
        await engine.dispose()


@pytest.mark.asyncio
async def test_suspended_tenant_cancels_queued_send_and_error_paths(
    test_settings: Settings,
) -> None:
    """Verify suspended tenants cannot dispatch queued emails and invalid IDs fail cleanly."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    raw_store = InMemoryStore()
    configured = _part_a2_settings(test_settings)
    app = create_app(configured)
    app.state.redis_client = fake_redis
    wire_web_and_billing_services(
        app,
        db_engine=engine,
        redis_client=fake_redis,
        settings=configured,
        raw_store=raw_store,
    )
    wire_admin_services(
        app,
        db_engine=engine,
        redis_client=fake_redis,
        settings=configured,
    )

    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="https://api.test") as client:
            super_token, _ = await _login_admin(client, "boss@outreach.internal")
            _, cust_auth = await _login_customer(client, email="queued@acme.io")
            cust_id = uuid.UUID(str(cust_auth["user"]["id"]))  # type: ignore[index]
            ws_id = uuid.UUID(str(cust_auth["workspace"]["id"]))  # type: ignore[index]

            cipher = TokenCipher.from_settings(configured)
            async with app.state.session_provider.acquire() as db_session:
                await WorkspaceRepository(db_session).update_user_plan_tier(
                    cust_id, PlanTier.GROWTH, sync_workspace_cap=True
                )
                await OAuthCredentialRepository(db_session, cipher).upsert_credential(
                    user_id=cust_id,
                    provider=OAuthProvider.GOOGLE_GMAIL,
                    account_email="queued@acme.io",
                    refresh_token="refresh_tok",
                    access_token="access_tok",
                    scopes=["https://www.googleapis.com/auth/gmail.send"],
                )
                startup = await SharedStartupRepository(db_session).upsert_startup(
                    domain="target-co.ai",
                    company_name="Target Co",
                    website_url="https://target-co.ai",
                )
                lead = await ApplicationLedgerRepository(db_session).create_lead(
                    user_id=cust_id,
                    workspace_id=ws_id,
                    startup_id=startup.id,
                )

            send_queue = JitteredSendQueueService(
                session_provider=app.state.session_provider,
                redis_client=fake_redis,
                gmail_client=GmailAPIClient.from_settings(
                    configured,
                    session_provider=app.state.session_provider,
                ),
                memory_store=TenantMemoryStore(raw_store),
                cipher=cipher,
                min_jitter_seconds=0,
                max_jitter_seconds=0,
            )
            now = datetime.now(UTC)
            outcome = await send_queue.enqueue_approved_send(
                ApprovedSendPayload(
                    user_id=str(cust_id),
                    workspace_id=str(ws_id),
                    lead_id=str(lead.id),
                    startup_id=str(startup.id),
                    company_name="Target Co",
                    recipient_email="founder@target-co.ai",
                    target_kind="founder",
                    email_source="https://target-co.ai/team",
                    email_type_slug="founder_technical_pitch",
                    subject="Quick note",
                    plain_body="Hi there, saw your recent launch.",
                    proof_ids_used=[],
                    attach_resume_pdf=False,
                ),
                now=now,
            )
            assert outcome.status == "QUEUED"
            assert outcome.job is not None

            # Suspend tenant before send-queue dispatch fires
            susp = await client.post(
                f"/admin-api/tenants/{cust_id}/suspend",
                json={"reason": "Abuse hold before queued dispatch"},
                headers={"Authorization": f"Bearer {super_token}"},
            )
            assert susp.status_code == 200

            summary = await send_queue.process_due_jobs(now=now + timedelta(seconds=5))
            assert summary.jobs_sent == 0
            assert summary.jobs_skipped_inactive == 1

            # Clearing daily_cap_override via null works cleanly
            clr_cap = await client.post(
                f"/admin-api/tenants/{cust_id}/override-cap",
                json={"daily_send_cap": None, "reason": "Reset to plan default"},
                headers={"Authorization": f"Bearer {super_token}"},
            )
            assert clr_cap.status_code == 200
            assert clr_cap.json()["quota_override"]["daily_send_cap_override"] is None

            # Error paths: invalid UUIDs, missing tenant, missing subscription_id
            assert (
                await client.get(
                    "/admin-api/tenants/not-a-uuid",
                    headers={"Authorization": f"Bearer {super_token}"},
                )
            ).status_code == 400
            assert (
                await client.get(
                    f"/admin-api/tenants/{uuid.uuid4()}",
                    headers={"Authorization": f"Bearer {super_token}"},
                )
            ).status_code == 404
            assert (
                await client.post(
                    f"/admin-api/billing/resync/{cust_id}",
                    json={"reason": "No subscription yet"},
                    headers={"Authorization": f"Bearer {super_token}"},
                )
            ).status_code == 400
    finally:
        await fake_redis.aclose()
        await engine.dispose()


@pytest.mark.asyncio
async def test_part_a2_edge_cases_trial_expiry_cap_restore_superseded_downgrade_and_void_reversal(
    test_settings: Settings,
) -> None:
    """Verify trial cap sync + expiry, override restoration, MoR path safety & void reversal."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    raw_store = InMemoryStore()
    configured = _part_a2_settings(test_settings)

    def _mor_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/subscriptions/sub_paddle_old":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "id": "sub_paddle_old",
                        "customer_id": "ctm_old",
                        "status": "canceled",
                        "items": [{"price": {"id": "pri_paddle_weekly"}}],
                    }
                },
            )
        return httpx.Response(404, json={"error": "not found"})

    mock_http = httpx.AsyncClient(transport=httpx.MockTransport(_mor_handler))
    app = create_app(configured)
    app.state.redis_client = fake_redis
    app.state.http_client = mock_http
    wire_messaging_services(
        app,
        redis_client=fake_redis,
        settings=configured,
        http_client=mock_http,
    )
    wire_web_and_billing_services(
        app,
        db_engine=engine,
        redis_client=fake_redis,
        settings=configured,
        raw_store=raw_store,
        http_client=mock_http,
    )
    wire_admin_services(
        app,
        db_engine=engine,
        redis_client=fake_redis,
        settings=configured,
        http_client=mock_http,
    )

    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="https://api.test") as client:
            super_token, _ = await _login_admin(client, "boss@outreach.internal")

            # 1. Downgraded FREE tenant (ws.daily_cap=0) gets trial extension -> unlocks sends
            t1_token, t1_auth = await _login_customer(client, email="trialuser@acme.io")
            t1_id = str(t1_auth["user"]["id"])  # type: ignore[index]
            t1_ws_id = str(t1_auth["workspace"]["id"])  # type: ignore[index]
            t1_uuid = uuid.UUID(t1_id)

            async with app.state.session_provider.acquire() as db_session:
                await WorkspaceRepository(db_session).update_user_plan_tier(
                    t1_uuid, PlanTier.FREE, sync_workspace_cap=True
                )
                ws_row = await db_session.get(Workspace, uuid.UUID(t1_ws_id))
                assert ws_row is not None and ws_row.daily_cap == 0

            # Past trial_expires_at is rejected with 400
            past_trial = await client.post(
                f"/admin-api/tenants/{t1_id}/extend-trial",
                json={
                    "trial_expires_at": (datetime.now(UTC) - timedelta(days=1)).isoformat(),
                    "reason": "Invalid past date",
                },
                headers={"Authorization": f"Bearer {super_token}"},
            )
            assert past_trial.status_code == 400

            ext = await client.post(
                f"/admin-api/tenants/{t1_id}/extend-trial",
                json={"extend_days": 14, "reason": "Unlock trial for downgraded user"},
                headers={"Authorization": f"Bearer {super_token}"},
            )
            assert ext.status_code == 200
            assert ext.json()["plan_tier"] == "JOB_PRO"

            me_trial = await client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {t1_token}"},
            )
            assert me_trial.status_code == 200
            assert me_trial.json()["user"]["plan_tier"] == "JOB_PRO"
            assert me_trial.json()["user"]["trial_expires_at"] is not None

            ov_trial = await client.get(
                "/api/v1/dashboard/overview",
                headers={"Authorization": f"Bearer {t1_token}"},
            )
            assert ov_trial.status_code == 200
            assert ov_trial.json()["workspace"]["daily_cap"] == 15
            assert ov_trial.json()["warmup"]["effective_daily_limit"] > 0

            # 2. Lowering cap via override-cap and clearing it restores original plan cap
            async with app.state.session_provider.acquire() as db_session:
                ws_row = await db_session.get(Workspace, uuid.UUID(t1_ws_id))
                assert ws_row is not None
                ws_row.warmup_enabled = False

            low_cap = await client.post(
                f"/admin-api/tenants/{t1_id}/override-cap",
                json={"daily_send_cap": 3, "reason": "Temporary safety throttle"},
                headers={"Authorization": f"Bearer {super_token}"},
            )
            assert low_cap.status_code == 200
            ov_low = await client.get(
                "/api/v1/dashboard/overview",
                headers={"Authorization": f"Bearer {t1_token}"},
            )
            assert ov_low.json()["warmup"]["effective_daily_limit"] == 3

            clear_cap = await client.post(
                f"/admin-api/tenants/{t1_id}/override-cap",
                json={"daily_send_cap": None, "reason": "Lift temporary throttle"},
                headers={"Authorization": f"Bearer {super_token}"},
            )
            assert clear_cap.status_code == 200
            ov_restored = await client.get(
                "/api/v1/dashboard/overview",
                headers={"Authorization": f"Bearer {t1_token}"},
            )
            assert ov_restored.json()["warmup"]["effective_daily_limit"] == 15

            # 3. Once trial_expires_at_override passes without paid sub, tier reverts to FREE
            async with app.state.session_provider.acquire() as db_session:
                ov_row = await db_session.get(TenantQuotaOverride, t1_uuid)
                assert ov_row is not None
                ov_row.trial_expires_at_override = datetime.now(UTC) - timedelta(minutes=5)

            me_expired = await client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {t1_token}"},
            )
            assert me_expired.status_code == 200
            assert me_expired.json()["user"]["plan_tier"] == "FREE"
            ov_expired = await client.get(
                "/api/v1/dashboard/overview",
                headers={"Authorization": f"Bearer {t1_token}"},
            )
            assert ov_expired.json()["warmup"]["effective_daily_limit"] == 0

            # 4. Billing resync rejects path traversal and preserves active cross-provider plan
            bad_sub = await client.post(
                f"/admin-api/billing/resync/{t1_id}",
                json={
                    "provider": "paddle",
                    "subscription_id": "sub_123/../../customers",
                    "reason": "Path injection attempt",
                },
                headers={"Authorization": f"Bearer {super_token}"},
            )
            assert bad_sub.status_code == 400

            async with app.state.session_provider.acquire() as db_session:
                await WorkspaceRepository(db_session).update_user_plan_tier(
                    t1_uuid, PlanTier.JOB_PRO, sync_workspace_cap=True
                )
                db_session.add(
                    BillingSubscription(
                        user_id=t1_uuid,
                        provider="dodo",
                        customer_id="cust_dodo_active",
                        subscription_id="sub_dodo_active",
                        plan_tier=PlanTier.JOB_PRO.value,
                        status="active",
                    )
                )
                db_session.add(
                    BillingSubscription(
                        user_id=t1_uuid,
                        provider="paddle",
                        customer_id="ctm_old",
                        subscription_id="sub_paddle_old",
                        plan_tier=PlanTier.WEEKLY_SPRINT.value,
                        status="active",
                    )
                )

            resync_old = await client.post(
                f"/admin-api/billing/resync/{t1_id}",
                json={
                    "provider": "paddle",
                    "subscription_id": "sub_paddle_old",
                    "reason": "Sync old Paddle sub while Dodo is active",
                },
                headers={"Authorization": f"Bearer {super_token}"},
            )
            assert resync_old.status_code == 200
            assert resync_old.json()["resync"]["plan_tier"] == "JOB_PRO"

            # 5. Slack OAuth install indexes team_id for search & SQL LIKE wildcards are escaped
            await app.state.identity_store.save_slack_installation(
                team_id="T99INSTALL",
                team_name="Install Co",
                bot_user_id="B99",
                bot_token="xoxb-secret-slack-bot-token",
                tenant_id=t1_id,
                workspace_id=t1_ws_id,
            )
            slack_search = await client.get(
                "/admin-api/tenants",
                params={"q": "T99INSTALL"},
                headers={"Authorization": f"Bearer {super_token}"},
            )
            assert slack_search.status_code == 200
            assert len(slack_search.json()["tenants"]) == 1
            assert "xoxb-secret" not in slack_search.text

            wildcard_search = await client.get(
                "/admin-api/tenants",
                params={"q": "%"},
                headers={"Authorization": f"Bearer {super_token}"},
            )
            assert wildcard_search.status_code == 200
            assert wildcard_search.json()["count"] == 0

            # 6. Referral VOID -> APPROVE restores bonus_days_balance and ReferralRedemption
            ref_info = await client.get(
                "/api/v1/growth/referrals",
                headers={"Authorization": f"Bearer {t1_token}"},
            )
            ref_code = ref_info.json()["referral_code"]
            _, friend_auth = await _login_customer(
                client,
                email="legit.friend@company.dev",
                referral_code=ref_code,
                ip="203.0.113.44",
            )
            friend_uuid = uuid.UUID(str(friend_auth["user"]["id"]))  # type: ignore[index]

            ref_list = await client.get(
                "/admin-api/referrals",
                params={"referrer_tenant_id": t1_id},
                headers={"Authorization": f"Bearer {super_token}"},
            )
            assert ref_list.status_code == 200
            ledger_id = ref_list.json()["referrals"][0]["id"]

            void_res = await client.post(
                f"/admin-api/referrals/{ledger_id}/decision",
                json={"decision": "VOID", "reason": "Temporary review hold"},
                headers={"Authorization": f"Bearer {super_token}"},
            )
            assert void_res.status_code == 200

            approve_res = await client.post(
                f"/admin-api/referrals/{ledger_id}/decision",
                json={"decision": "APPROVE", "reason": "Verified legitimate referral"},
                headers={"Authorization": f"Bearer {super_token}"},
            )
            assert approve_res.status_code == 200
            assert approve_res.json()["referral"]["status"] == "APPROVED"

            async with app.state.session_provider.acquire() as db_session:
                ref_u = await db_session.get(User, t1_uuid)
                fr_u = await db_session.get(User, friend_uuid)
                red_row = await db_session.scalar(
                    select(ReferralRedemption).where(
                        ReferralRedemption.referee_user_id == friend_uuid
                    )
                )
                assert ref_u is not None and ref_u.bonus_days_balance == 14
                assert fr_u is not None and fr_u.bonus_days_balance == 14
                assert red_row is not None and red_row.status == "credited"
    finally:
        await mock_http.aclose()
        await fake_redis.aclose()
        await engine.dispose()
