"""Integration tests for Part A1 Admin security boundary, RBAC & append-only audit logs."""

from __future__ import annotations

import uuid

import fakeredis.aioredis
import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import Settings
from app.core.crypto import generate_fernet_key
from app.db.admin_repositories import AdminRepository
from app.db.base import Base
from app.domain.admin import compute_totp_code
from app.domain.enums import FeatureFlagScope
from app.main import create_app, wire_admin_services, wire_web_and_billing_services
from app.services.admin_audit import record_audit_log


def _admin_settings(base: Settings) -> Settings:
    return base.model_copy(
        update={
            "secret_key": SecretStr("customer-session-secret-key-at-least-32-chars"),
            "oauth_encryption_key": SecretStr(generate_fernet_key()),
            "admin_jwt_secret": SecretStr("isolated-admin-jwt-secret-key-at-least-32"),
            "admin_encryption_key": SecretStr(generate_fernet_key()),
            "admin_allowed_emails": [
                "boss@outreach.internal",
                "support@outreach.internal",
                "ops@outreach.internal",
            ],
        }
    )


async def _login_admin(
    client: httpx.AsyncClient,
    *,
    email: str,
    totp_secret: str | None = None,
) -> tuple[str, dict[str, object]]:
    req_resp = await client.post("/admin-api/auth/request-code", json={"email": email})
    assert req_resp.status_code == 200, req_resp.text
    code = req_resp.json()["dev_code"]

    verify_payload: dict[str, object] = {"email": email, "code": code}
    if totp_secret is not None:
        verify_payload["totp_code"] = compute_totp_code(totp_secret)

    ver_resp = await client.post("/admin-api/auth/verify", json=verify_payload)
    assert ver_resp.status_code == 200, ver_resp.text
    body = ver_resp.json()
    return str(body["access_token"]), body


@pytest.mark.asyncio
async def test_admin_boundary_isolation_rbac_totp_redaction_and_immutability(
    test_settings: Settings,
) -> None:
    """Verify full Part A1 isolation, RBAC, TOTP 2FA, rollback & SQL trigger immutability."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    configured = _admin_settings(test_settings)
    app = create_app(configured)
    app.state.redis_client = fake_redis
    wire_web_and_billing_services(
        app,
        db_engine=engine,
        redis_client=fake_redis,
        settings=configured,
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
            # 1. Fail closed on unauthenticated requests + Cache-Control: no-store
            for path in (
                "/admin-api/auth/me",
                "/admin-api/admin-users",
                "/admin-api/audit-logs",
                "/admin-api/flags",
            ):
                resp = await client.get(path)
                assert resp.status_code == 401
                assert "no-store" in resp.headers.get("cache-control", "")

            # 2. Customer session token MUST NEVER grant access to /admin-api/*
            cust_req = await client.post(
                "/api/v1/auth/magic-link",
                json={"email": "boss@outreach.internal"},
            )
            assert cust_req.status_code == 200
            cust_verify = await client.post(
                "/api/v1/auth/verify",
                json={"email": "boss@outreach.internal", "code": cust_req.json()["dev_code"]},
            )
            assert cust_verify.status_code == 200
            customer_token = cust_verify.json()["access_token"]

            cross_bearer = await client.get(
                "/admin-api/auth/me",
                headers={"Authorization": f"Bearer {customer_token}"},
            )
            assert cross_bearer.status_code == 401

            cross_cookie = await client.get(
                "/admin-api/admin-users",
                headers={"Cookie": f"{configured.admin_cookie_name}={customer_token}"},
            )
            assert cross_cookie.status_code == 401

            # 3. Non-allowlisted email rejected even if format is valid
            denied_req = await client.post(
                "/admin-api/auth/request-code",
                json={"email": "intruder@gmail.com"},
            )
            assert denied_req.status_code == 403

            # 4. First allowlisted operator bootstraps as SUPER_ADMIN with isolated cookie
            super_token, super_body = await _login_admin(
                client,
                email="boss@outreach.internal",
            )
            assert super_body["admin"]["role"] == "SUPER_ADMIN"  # type: ignore[index]
            assert configured.admin_cookie_name in client.cookies

            me_resp = await client.get(
                "/admin-api/auth/me",
                headers={"Authorization": f"Bearer {super_token}"},
            )
            assert me_resp.status_code == 200
            assert me_resp.json()["email"] == "boss@outreach.internal"

            # 5. Enroll TOTP 2FA and require it on next login
            setup_resp = await client.post(
                "/admin-api/auth/totp/setup",
                headers={"Authorization": f"Bearer {super_token}"},
            )
            assert setup_resp.status_code == 200
            totp_secret = setup_resp.json()["secret"]

            enable_resp = await client.post(
                "/admin-api/auth/totp/enable",
                json={"totp_code": compute_totp_code(totp_secret)},
                headers={"Authorization": f"Bearer {super_token}"},
            )
            assert enable_resp.status_code == 200
            assert enable_resp.json()["totp_enabled"] is True

            # Verify login fails without totp_code now that TOTP is enabled
            code2_resp = await client.post(
                "/admin-api/auth/request-code",
                json={"email": "boss@outreach.internal"},
            )
            missing_totp = await client.post(
                "/admin-api/auth/verify",
                json={"email": "boss@outreach.internal", "code": code2_resp.json()["dev_code"]},
            )
            assert missing_totp.status_code == 401

            super_token, _ = await _login_admin(
                client,
                email="boss@outreach.internal",
                totp_secret=totp_secret,
            )

            # 6. Second allowlisted operator defaults to SUPPORT (read-only audit/flags)
            support_token, support_body = await _login_admin(
                client,
                email="support@outreach.internal",
            )
            assert support_body["admin"]["role"] == "SUPPORT"  # type: ignore[index]

            assert (
                await client.get(
                    "/admin-api/audit-logs",
                    headers={"Authorization": f"Bearer {support_token}"},
                )
            ).status_code == 200
            assert (
                await client.get(
                    "/admin-api/admin-users",
                    headers={"Authorization": f"Bearer {support_token}"},
                )
            ).status_code == 403
            assert (
                await client.post(
                    "/admin-api/admin-users",
                    json={
                        "email": "ops@outreach.internal",
                        "role": "OPS",
                        "is_active": True,
                        "reason": "Trying privilege escalation",
                    },
                    headers={"Authorization": f"Bearer {support_token}"},
                )
            ).status_code == 403
            assert (
                await client.put(
                    "/admin-api/flags/global_send_pause",
                    json={
                        "scope": "GLOBAL",
                        "enabled": True,
                        "reason": "Support cannot flip flags",
                    },
                    headers={"Authorization": f"Bearer {support_token}"},
                )
            ).status_code == 403

            # 7. SUPER_ADMIN provisions OPS operator (requires reason >= 3 chars)
            bad_reason = await client.post(
                "/admin-api/admin-users",
                json={
                    "email": "ops@outreach.internal",
                    "role": "OPS",
                    "is_active": True,
                    "reason": "x",
                },
                headers={"Authorization": f"Bearer {super_token}"},
            )
            assert bad_reason.status_code == 422

            ops_provision = await client.post(
                "/admin-api/admin-users",
                json={
                    "email": "ops@outreach.internal",
                    "role": "OPS",
                    "is_active": True,
                    "reason": "Onboard primary operations engineer",
                },
                headers={"Authorization": f"Bearer {super_token}"},
            )
            assert ops_provision.status_code == 200

            ops_token, ops_body = await _login_admin(
                client,
                email="ops@outreach.internal",
            )
            assert ops_body["admin"]["role"] == "OPS"  # type: ignore[index]

            # OPS can toggle flags & list admins, but cannot mutate admin RBAC roles
            assert (
                await client.get(
                    "/admin-api/admin-users",
                    headers={"Authorization": f"Bearer {ops_token}"},
                )
            ).status_code == 200
            assert (
                await client.post(
                    "/admin-api/admin-users",
                    json={
                        "email": "support@outreach.internal",
                        "role": "SUPER_ADMIN",
                        "is_active": True,
                        "reason": "Unauthorized escalation",
                    },
                    headers={"Authorization": f"Bearer {ops_token}"},
                )
            ).status_code == 403

            flag_resp = await client.put(
                "/admin-api/flags/global_send_pause",
                json={
                    "scope": "GLOBAL",
                    "enabled": True,
                    "config_json": {
                        "api_key": "sensitive-should-be-redacted",
                        "token_ttl": 120,
                        "note": "Bearer secret-jwt-in-note",
                    },
                    "reason": "Pause global outreach during SMTP maintenance",
                },
                headers={"Authorization": f"Bearer {ops_token}"},
            )
            assert flag_resp.status_code == 200
            assert flag_resp.json()["feature_flag"]["enabled"] is True

            # 8. Audit log entry exists and redacted secrets inside persisted JSON
            audits_resp = await client.get(
                "/admin-api/audit-logs",
                params={"action": "FEATURE_FLAG_UPDATED", "target_id": "global_send_pause"},
                headers={"Authorization": f"Bearer {ops_token}"},
            )
            assert audits_resp.status_code == 200
            entries = audits_resp.json()["audit_logs"]
            assert len(entries) == 1
            after_json = entries[0]["after_state_json"]
            assert after_json["config_json"]["api_key"] == "[REDACTED]"
            assert after_json["config_json"]["token_ttl"] == 120
            assert "secret-jwt-in-note" not in after_json["config_json"]["note"]
            assert entries[0]["reason"] == "Pause global outreach during SMTP maintenance"

            # 9. Logout revokes token immediately even when submitted via Bearer header
            logout_resp = await client.post(
                "/admin-api/auth/logout",
                headers={"Authorization": f"Bearer {ops_token}"},
            )
            assert logout_resp.status_code == 200
            after_logout = await client.get(
                "/admin-api/auth/me",
                headers={"Authorization": f"Bearer {ops_token}"},
            )
            assert after_logout.status_code == 401

        # 10. Transactional safety: invalid audit reason rolls back flag write atomically
        session_provider = app.state.session_provider
        super_id = uuid.UUID(str(super_body["admin"]["id"]))  # type: ignore[index]
        with pytest.raises(ValueError, match="reason"):
            async with session_provider.acquire() as db_session:
                repo = AdminRepository(db_session)
                await repo.upsert_feature_flag(
                    flag_key="should_roll_back_flag",
                    scope=FeatureFlagScope.GLOBAL,
                    tenant_id=None,
                    enabled=True,
                    config_json=None,
                    updated_by=super_id,
                )
                await record_audit_log(
                    db_session,
                    actor_admin_id=super_id,
                    action="FLAG_ROLLBACK_TEST",
                    target_type="feature_flag",
                    target_id="should_roll_back_flag",
                    before_state=None,
                    after_state={"enabled": True},
                    reason="no",
                )

        async with session_provider.acquire() as verify_session:
            rolled_back = await AdminRepository(verify_session).get_feature_flag(
                "should_roll_back_flag"
            )
            assert rolled_back is None

        # 11. Database trigger enforces append-only audit_logs (blocks UPDATE & DELETE)
        async with engine.begin() as conn:
            count_before = (
                await conn.execute(text("SELECT COUNT(*) FROM audit_logs"))
            ).scalar_one()
            assert count_before >= 4

            with pytest.raises(DBAPIError, match="append-only"):
                await conn.execute(text("UPDATE audit_logs SET reason = 'tampered'"))

            with pytest.raises(DBAPIError, match="append-only"):
                await conn.execute(text("DELETE FROM audit_logs"))

            count_after = (await conn.execute(text("SELECT COUNT(*) FROM audit_logs"))).scalar_one()
            assert count_after == count_before
    finally:
        await fake_redis.aclose()
        await engine.dispose()
