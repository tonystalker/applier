"""Integration tests for backend production readiness and hardening."""

from __future__ import annotations

import io
import json
from typing import Any

import fakeredis.aioredis
import httpx
import pytest
from langgraph.store.memory import InMemoryStore
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import create_async_engine

from app.agents.profile_manager import AsyncSessionProvider
from app.core.config import Settings
from app.core.crypto import TokenCipher, generate_fernet_key
from app.db.base import Base
from app.db.repositories import WorkspaceRepository
from app.domain.enums import PlanTier
from app.main import (
    create_app,
    wire_gmail_oauth_services,
    wire_messaging_services,
    wire_web_and_billing_services,
)
from app.services.gmail_oauth import GoogleOAuthService, InMemoryGoogleOAuthStateStore
from tests.unit.test_stt_and_pdf import build_minimal_pdf


@pytest.mark.asyncio
async def test_production_hides_docs_and_wraps_unhandled_500_with_security_headers() -> None:
    """Production mode disables OpenAPI docs and protects unhandled 500s with security headers."""
    settings = Settings(
        app_env="production",
        debug=False,
        secret_key="prod-secret-key-with-at-least-32-characters!",
        oauth_encryption_key=generate_fernet_key(),
        admin_jwt_secret="admin-prod-secret-key-with-at-least-32-chars!",
        admin_encryption_key=generate_fernet_key(),
        _env_file=None,  # type: ignore[call-arg]
    )
    app = create_app(settings)

    @app.get("/_test/boom")
    async def _boom() -> dict[str, str]:
        raise RuntimeError("sensitive internal detail should never leak")

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="https://api.example.com") as client:
        for docs_path in ("/docs", "/redoc", "/openapi.json"):
            resp = await client.get(docs_path)
            assert resp.status_code == 404

        boom = await client.get("/_test/boom", headers={"X-Request-ID": "req-boom-1"})
        assert boom.status_code == 500
        assert boom.json() == {"detail": "Internal server error."}
        assert "sensitive internal detail" not in boom.text
        assert boom.headers["x-request-id"] == "req-boom-1"
        assert boom.headers["x-content-type-options"] == "nosniff"
        assert boom.headers["x-frame-options"] == "DENY"
        assert "strict-transport-security" in boom.headers


@pytest.mark.asyncio
async def test_magic_link_email_validation_and_resend_delivery(test_settings: Settings) -> None:
    """Magic-link validates email shape and sends OTP via Resend when configured."""
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    sent_emails: list[dict[str, Any]] = []

    def _resend_transport(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer re_test_123"
        sent_emails.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"id": "email_123"})

    prod_like = Settings(
        app_env="production",
        secret_key="prod-secret-key-with-at-least-32-characters!",
        oauth_encryption_key=generate_fernet_key(),
        admin_jwt_secret="admin-prod-secret-key-with-at-least-32-chars!",
        admin_encryption_key=generate_fernet_key(),
        resend_api_key=SecretStr("re_test_123"),
        auth_email_from="Outreach Copilot <login@outreach.dev>",
        _env_file=None,  # type: ignore[call-arg]
    )
    app = create_app(prod_like)
    app.state.redis_client = fake_redis

    async with httpx.AsyncClient(transport=httpx.MockTransport(_resend_transport)) as mock_http:
        app.state.http_client = mock_http
        from app.services.web_auth import WebSessionService

        app.state.web_session_service = WebSessionService.from_settings(
            prod_like, redis_client=fake_redis
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="https://api.example.com"
        ) as api:
            bad = await api.post("/api/v1/auth/magic-link", json={"email": "user@nodot"})
            assert bad.status_code == 400
            bad_dots = await api.post("/api/v1/auth/magic-link", json={"email": "user@bad..com"})
            assert bad_dots.status_code == 400

            ok = await api.post("/api/v1/auth/magic-link", json={"email": "founder@acme.ai"})
            assert ok.status_code == 200
            assert "dev_code" not in ok.json()

    assert len(sent_emails) == 1
    assert sent_emails[0]["to"] == ["founder@acme.ai"]
    assert "sign-in code:" in sent_emails[0]["subject"]

    # When Resend is configured and fails upstream, return 502 instead of false 200
    def _resend_fail(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"message": "upstream outage"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_resend_fail)) as fail_http:
        app.state.http_client = fail_http
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="https://api.example.com"
        ) as api:
            failed = await api.post("/api/v1/auth/magic-link", json={"email": "founder2@acme.ai"})
            assert failed.status_code == 502

    del test_settings


@pytest.mark.asyncio
async def test_oauth_callbacks_redirect_browsers_and_resume_upload_sanitizes_filename(
    test_settings: Settings,
) -> None:
    """Browser OAuth callbacks redirect to frontend_url; resume upload strips path traversal."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    raw_store = InMemoryStore()
    configured = test_settings.model_copy(
        update={
            "frontend_url": "https://app.outreach.example",
            "google_client_id": "cid",
            "google_client_secret": SecretStr("csec"),
            "slack_client_id": "scid",
            "slack_client_secret": SecretStr("scsec"),
        }
    )

    def _oauth_transport(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://oauth2.googleapis.com/token":
            return httpx.Response(
                200,
                json={
                    "access_token": "ya29.tok",
                    "refresh_token": "1//ref",
                    "expires_in": 3600,
                    "scope": "https://www.googleapis.com/auth/gmail.send",
                },
            )
        if url == "https://gmail.googleapis.com/gmail/v1/users/me/profile":
            return httpx.Response(200, json={"emailAddress": "alice@gmail.com"})
        if "slack.com/api/oauth.v2.access" in url:
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "team": {"id": "T123", "name": "Acme"},
                    "bot_user_id": "U_BOT",
                    "access_token": "xoxb-secret",
                    "scope": "chat:write",
                    "authed_user": {"id": "U_ALICE"},
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(_oauth_transport)) as mock_http:
        app = create_app(configured)
        app.state.redis_client = fake_redis
        wire_messaging_services(
            app, redis_client=fake_redis, settings=configured, http_client=mock_http
        )
        wire_gmail_oauth_services(
            app,
            db_engine=engine,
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
        app.state.token_cipher = TokenCipher([generate_fernet_key()])
        app.state.google_oauth_state_store = InMemoryGoogleOAuthStateStore()
        app.state.google_oauth_service = GoogleOAuthService.from_settings(
            configured, http_client=mock_http
        )

        provider: AsyncSessionProvider = app.state.session_provider
        async with provider.acquire() as session:
            user, workspace = await WorkspaceRepository(session).create_user_with_default_workspace(
                email="alice@example.com",
                full_name="Alice",
                plan_tier=PlanTier.JOB_PRO,
            )

        g_state = await app.state.google_oauth_state_store.create_state(
            user_id=str(user.id), workspace_id=str(workspace.id)
        )
        s_state = await app.state.identity_store.create_oauth_state(
            tenant_id=str(user.id), workspace_id=str(workspace.id)
        )

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver", follow_redirects=False
        ) as api:
            g_cb = await api.get(
                "/api/v1/oauth/google/callback",
                params={"state": g_state, "code": "code_1"},
                headers={"Accept": "text/html,application/xhtml+xml"},
            )
            assert g_cb.status_code == 302
            assert g_cb.headers["location"] == "https://app.outreach.example/?gmail=connected"

            s_cb = await api.get(
                "/api/v1/oauth/slack/callback",
                params={"state": s_state, "code": "code_2"},
                headers={"Accept": "text/html,application/xhtml+xml"},
            )
            assert s_cb.status_code == 302
            assert s_cb.headers["location"] == "https://app.outreach.example/?slack=installed"

            # Browser OAuth cancellation redirects cleanly instead of raw JSON 400
            g_cancel_state = await app.state.google_oauth_state_store.create_state(
                user_id=str(user.id), workspace_id=str(workspace.id)
            )
            g_cancel = await api.get(
                "/api/v1/oauth/google/callback",
                params={"state": g_cancel_state, "error": "access_denied"},
                headers={"Accept": "text/html,application/xhtml+xml"},
            )
            assert g_cancel.status_code == 302
            assert g_cancel.headers["location"] == "https://app.outreach.example/?gmail=cancelled"

            s_cancel_state = await app.state.identity_store.create_oauth_state(
                tenant_id=str(user.id), workspace_id=str(workspace.id)
            )
            s_cancel = await api.get(
                "/api/v1/oauth/slack/callback",
                params={"state": s_cancel_state, "error": "access_denied"},
                headers={"Accept": "text/html,application/xhtml+xml"},
            )
            assert s_cancel.status_code == 302
            assert s_cancel.headers["location"] == "https://app.outreach.example/?slack=cancelled"

            # Expired/unknown OAuth state in browser redirects cleanly instead of raw JSON 400
            g_expired = await api.get(
                "/api/v1/oauth/google/callback",
                params={"state": "expired-state", "code": "abc"},
                headers={"Accept": "text/html,application/xhtml+xml"},
            )
            assert g_expired.status_code == 302
            assert g_expired.headers["location"] == "https://app.outreach.example/?gmail=error"

            s_expired = await api.get(
                "/api/v1/oauth/slack/callback",
                params={"state": "expired-state", "code": "abc"},
                headers={"Accept": "text/html,application/xhtml+xml"},
            )
            assert s_expired.status_code == 302
            assert s_expired.headers["location"] == "https://app.outreach.example/?slack=error"

            ml = await api.post("/api/v1/auth/magic-link", json={"email": "alice@example.com"})
            verify = await api.post(
                "/api/v1/auth/verify",
                json={"email": "alice@example.com", "code": ml.json()["dev_code"]},
            )
            token = verify.json()["access_token"]

            channels_resp = await api.get(
                "/api/v1/dashboard/channels",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert channels_resp.status_code == 200
            channels_blob = json.dumps(channels_resp.json())
            assert "Block Kit" not in channels_blob
            assert "API cost" not in channels_blob

            billing_resp = await api.get(
                "/api/v1/dashboard/billing",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert billing_resp.status_code == 200
            billing_blob = json.dumps(billing_resp.json())
            assert "email_types" not in billing_blob
            assert "HITL" not in billing_blob

            pdf_bytes = build_minimal_pdf("Alice Systems Engineer")
            upload = await api.post(
                "/api/v1/dashboard/onboarding/resume",
                headers={"Authorization": f"Bearer {token}"},
                files={"file": ("../../etc/passwd.pdf", io.BytesIO(pdf_bytes), "application/pdf")},
            )
            assert upload.status_code == 200
            assert upload.json()["resume"]["filename"] == "passwd.pdf"

            # Profile PATCH supports setting and clearing sign_off and value_proposition
            set_prof = await api.patch(
                "/api/v1/dashboard/profile",
                headers={"Authorization": f"Bearer {token}"},
                json={"sign_off": "Best,\nAlice", "value_proposition": "Fast CI"},
            )
            assert set_prof.status_code == 200
            assert set_prof.json()["profile"]["sign_off"] == "Best,\nAlice"
            assert set_prof.json()["profile"]["value_proposition"] == "Fast CI"

            clear_prof = await api.patch(
                "/api/v1/dashboard/profile",
                headers={"Authorization": f"Bearer {token}"},
                json={"sign_off": "", "value_proposition": ""},
            )
            assert clear_prof.status_code == 200
            assert clear_prof.json()["profile"]["sign_off"] is None
            assert clear_prof.json()["profile"]["value_proposition"] is None

    # Browser Google OAuth callback missing refresh_token redirects to ?gmail=error
    def _no_refresh_transport(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://oauth2.googleapis.com/token":
            return httpx.Response(
                200,
                json={
                    "access_token": "ya29.tok",
                    "expires_in": 3600,
                    "scope": "https://www.googleapis.com/auth/gmail.send",
                },
            )
        if url == "https://gmail.googleapis.com/gmail/v1/users/me/profile":
            return httpx.Response(200, json={"emailAddress": "norefresh@gmail.com"})
        return httpx.Response(404)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_no_refresh_transport)
    ) as no_ref_http:
        app.state.google_oauth_service = GoogleOAuthService.from_settings(
            configured, http_client=no_ref_http
        )
        nr_state = await app.state.google_oauth_state_store.create_state(
            user_id=str(user.id), workspace_id=str(workspace.id)
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver", follow_redirects=False
        ) as api:
            g_no_ref = await api.get(
                "/api/v1/oauth/google/callback",
                params={"state": nr_state, "code": "code_no_refresh"},
                headers={"Accept": "text/html,application/xhtml+xml"},
            )
            assert g_no_ref.status_code == 302
            assert g_no_ref.headers["location"] == "https://app.outreach.example/?gmail=error"

    await engine.dispose()
