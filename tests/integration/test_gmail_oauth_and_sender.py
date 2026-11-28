"""Integration tests for Part 8 Google OAuth2 routes and RFC 2822 GmailAPIClient."""

from __future__ import annotations

import base64
import email
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from pgvector.sqlalchemy import Vector
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

from app.agents.profile_manager import AsyncSessionProvider
from app.core.config import Settings
from app.core.crypto import TokenCipher, generate_fernet_key
from app.db.base import Base
from app.db.models import OAuthCredential
from app.db.repositories import OAuthCredentialRepository, WorkspaceRepository
from app.domain.enums import OAuthProvider, PlanTier
from app.main import create_app
from app.services.gmail_oauth import (
    GoogleOAuthError,
    GoogleOAuthService,
    InMemoryGoogleOAuthStateStore,
)
from app.services.gmail_sender import (
    GmailAPIClient,
    GmailAuthRevokedError,
    GmailSenderError,
)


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


@pytest.mark.asyncio
async def test_google_oauth_authorize_callback_encrypts_tokens_and_revokes(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Google OAuth2 flow enforces single-use state, minimal scopes, and Fernet encryption."""
    provider = AsyncSessionProvider(session_factory=session_factory)
    cipher = TokenCipher([generate_fernet_key()])
    async with provider.acquire() as session:
        user, workspace = await WorkspaceRepository(session).create_user_with_default_workspace(
            email="alice@example.com",
            full_name="Alice Chen",
            plan_tier=PlanTier.JOB_PRO,
        )

    oauth_requests: list[tuple[str, str]] = []
    omit_refresh_on_second_exchange = False

    def _google_transport(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        oauth_requests.append((request.method, url))
        if url == "https://oauth2.googleapis.com/token":
            body = parse_qs(request.content.decode("utf-8"))
            assert body["code"] == ["auth_code_123"]
            payload: dict[str, Any] = {
                "access_token": "ya29.access-token-secret",
                "expires_in": 3600,
                "scope": (
                    "https://www.googleapis.com/auth/gmail.send "
                    "https://www.googleapis.com/auth/gmail.readonly"
                ),
                "token_type": "Bearer",
            }
            if not omit_refresh_on_second_exchange:
                payload["refresh_token"] = "1//0refresh-token-secret"
            return httpx.Response(200, json=payload)

        if url == "https://gmail.googleapis.com/gmail/v1/users/me/profile":
            assert request.headers["Authorization"] == "Bearer ya29.access-token-secret"
            return httpx.Response(200, json={"emailAddress": "Alice.Sender@gmail.com"})

        if url == "https://oauth2.googleapis.com/revoke":
            return httpx.Response(200, json={})

        return httpx.Response(404, json={"error": "not_found"})

    settings = Settings(
        app_env="test",
        google_client_id="client-id-123",
        google_client_secret="client-secret-xyz",
        google_redirect_uri="http://localhost:8000/api/v1/oauth/google/callback",
        _env_file=None,  # type: ignore[call-arg]
    )
    app = create_app(settings)
    state_store = InMemoryGoogleOAuthStateStore()

    async with httpx.AsyncClient(transport=httpx.MockTransport(_google_transport)) as http_client:
        app.state.session_provider = provider
        app.state.token_cipher = cipher
        app.state.google_oauth_state_store = state_store
        app.state.google_oauth_service = GoogleOAuthService.from_settings(
            settings, http_client=http_client
        )

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. Request authorize URL
            auth_resp = await client.get(
                "/api/v1/oauth/google/authorize",
                params={"user_id": str(user.id), "workspace_id": str(workspace.id)},
            )
            assert auth_resp.status_code == 200
            auth_data = auth_resp.json()
            state = auth_data["state"]
            parsed_url = urlparse(auth_data["authorize_url"])
            qs = parse_qs(parsed_url.query)
            assert qs["access_type"] == ["offline"]
            assert qs["prompt"] == ["consent"]
            assert qs["scope"] == [
                "https://www.googleapis.com/auth/gmail.send "
                "https://www.googleapis.com/auth/gmail.readonly"
            ]
            assert "mail.google.com" not in qs["scope"][0]

            # 2. Callback exchanges code and stores Fernet-encrypted tokens
            cb_resp = await client.get(
                "/api/v1/oauth/google/callback",
                params={"state": state, "code": "auth_code_123"},
            )
            assert cb_resp.status_code == 200
            cb_data = cb_resp.json()
            assert cb_data["status"] == "connected"
            assert cb_data["account_email"] == "alice.sender@gmail.com"
            assert "ya29.access-token-secret" not in cb_resp.text
            assert "1//0refresh-token-secret" not in cb_resp.text

            # 3. Replaying same single-use CSRF state fails with 400
            replay_resp = await client.get(
                "/api/v1/oauth/google/callback",
                params={"state": state, "code": "auth_code_123"},
            )
            assert replay_resp.status_code == 400

            # Verify ciphertext stored in DB does not contain raw secrets
            async with provider.acquire() as session:
                row = await session.scalar(
                    select(OAuthCredential).where(OAuthCredential.user_id == user.id)
                )
                assert row is not None
                assert "1//0refresh-token-secret" not in row.encrypted_refresh_token
                assert row.encrypted_access_token is not None
                assert "ya29.access-token-secret" not in row.encrypted_access_token

                decrypted = await OAuthCredentialRepository(session, cipher).get_active_credential(
                    user_id=user.id, provider=OAuthProvider.GOOGLE_GMAIL
                )
                assert decrypted is not None
                assert decrypted.refresh_token == "1//0refresh-token-secret"
                assert decrypted.access_token == "ya29.access-token-secret"

            # 4. Re-authorization without refresh_token preserves existing refresh_token
            omit_refresh_on_second_exchange = True
            auth_resp2 = await client.get(
                "/api/v1/oauth/google/authorize",
                params={"user_id": str(user.id)},
            )
            state2 = auth_resp2.json()["state"]
            cb_resp2 = await client.get(
                "/api/v1/oauth/google/callback",
                params={"state": state2, "code": "auth_code_123"},
            )
            assert cb_resp2.status_code == 200

            # 5. Revoke revokes upstream and locally
            rev_resp = await client.post(
                "/api/v1/oauth/google/revoke",
                params={"user_id": str(user.id)},
            )
            assert rev_resp.status_code == 200
            assert rev_resp.json()["revoked_locally"] is True
            assert rev_resp.json()["revoked_upstream"] is True

            async with provider.acquire() as session:
                active_after = await OAuthCredentialRepository(
                    session, cipher
                ).get_active_credential(user_id=user.id, provider=OAuthProvider.GOOGLE_GMAIL)
                assert active_after is None


@pytest.mark.asyncio
async def test_gmail_api_client_auto_refreshes_sends_mime_and_handles_revoked_grant(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """GmailAPIClient refreshes expired tokens, sends RFC 2822 + PDF, and catches invalid_grant."""
    provider = AsyncSessionProvider(session_factory=session_factory)
    cipher = TokenCipher([generate_fernet_key()])

    async with provider.acquire() as session:
        user, _ws = await WorkspaceRepository(session).create_user_with_default_workspace(
            email="alice@example.com",
            full_name="Alice Chen",
            plan_tier=PlanTier.JOB_PRO,
        )
        await OAuthCredentialRepository(session, cipher).upsert_credential(
            user_id=user.id,
            provider=OAuthProvider.GOOGLE_GMAIL,
            account_email="alice.sender@gmail.com",
            refresh_token="refresh-tok-1",
            access_token="expired-access-tok",
            scopes=["https://www.googleapis.com/auth/gmail.send"],
            token_expires_at=datetime.now(UTC) - timedelta(minutes=5),
        )

    sent_calls: list[dict[str, Any]] = []
    fail_with_invalid_grant = False

    def _gmail_transport(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://oauth2.googleapis.com/token":
            if fail_with_invalid_grant:
                return httpx.Response(400, json={"error": "invalid_grant"})
            return httpx.Response(
                200,
                json={"access_token": "fresh-access-tok", "expires_in": 3600},
            )
        if url.endswith("/users/me/messages/send"):
            assert request.headers["Authorization"] == "Bearer fresh-access-tok"
            payload = json.loads(request.content.decode("utf-8"))
            sent_calls.append(payload)
            return httpx.Response(
                200,
                json={
                    "id": f"gm_msg_{len(sent_calls)}",
                    "threadId": payload.get("threadId") or "gm_thread_new",
                    "labelIds": ["SENT"],
                },
            )
        if "/users/me/messages/gm_msg_" in url:
            return httpx.Response(
                200,
                json={
                    "id": "gm_msg_1",
                    "payload": {
                        "headers": [
                            {"name": "Message-ID", "value": "<gm_authoritative_1@mail.gmail.com>"}
                        ]
                    },
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(_gmail_transport)) as http_client:
        oauth = GoogleOAuthService(
            client_id="cid",
            client_secret="csec",
            redirect_uri="http://localhost:8000/api/v1/oauth/google/callback",
            http_client=http_client,
        )
        client = GmailAPIClient(
            session_provider=provider,
            cipher=cipher,
            oauth_service=oauth,
            http_client=http_client,
        )

        pdf_bytes = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF"
        result = await client.send_message(
            user_id=user.id,
            to_email="maya@acmedb.dev",
            subject="AcmeDB Raft WAL",
            plain_body="Hi Maya,\n\nNoticed AcmeDB uses Raft.\n\nBest,\nAlice",
            from_name="Alice Chen",
            attachment_filename="Alice_Chen_Resume.pdf",
            attachment_bytes=pdf_bytes,
        )
        assert result.gmail_message_id == "gm_msg_1"
        assert result.gmail_thread_id == "gm_thread_new"
        assert result.rfc_message_id_header == "<gm_authoritative_1@mail.gmail.com>"

        raw_mime = email.message_from_bytes(
            base64.urlsafe_b64decode(sent_calls[0]["raw"].encode("ascii"))
        )
        assert raw_mime["To"] == "maya@acmedb.dev"
        assert raw_mime["Subject"] == "AcmeDB Raft WAL"
        parts = list(raw_mime.walk())
        assert any(p.get_content_type() == "application/pdf" for p in parts)

        # In-thread follow-up reply passes threadId + In-Reply-To + References
        reply_res = await client.send_message(
            user_id=user.id,
            to_email="maya@acmedb.dev",
            subject="Re: AcmeDB Raft WAL",
            plain_body="Quick follow-up.\n\nBest,\nAlice",
            gmail_thread_id="gm_thread_new",
            in_reply_to=result.rfc_message_id_header,
            references_header=result.rfc_message_id_header,
        )
        assert sent_calls[1]["threadId"] == "gm_thread_new"
        assert reply_res.gmail_thread_id == "gm_thread_new"
        reply_mime = email.message_from_bytes(
            base64.urlsafe_b64decode(sent_calls[1]["raw"].encode("ascii"))
        )
        assert reply_mime["In-Reply-To"] == "<gm_authoritative_1@mail.gmail.com>"
        assert reply_mime["References"] == "<gm_authoritative_1@mail.gmail.com>"

        # Simulate revoked token -> invalid_grant revokes credential locally
        fail_with_invalid_grant = True
        async with provider.acquire() as session:
            await OAuthCredentialRepository(session, cipher).update_access_token(
                user_id=user.id,
                provider=OAuthProvider.GOOGLE_GMAIL,
                account_email="alice.sender@gmail.com",
                access_token="expired",
                token_expires_at=datetime.now(UTC) - timedelta(minutes=1),
            )
        with pytest.raises(GmailAuthRevokedError):
            await client.send_message(
                user_id=user.id,
                to_email="maya@acmedb.dev",
                subject="Should fail",
                plain_body="Body text",
            )
        async with provider.acquire() as session:
            cred_after = await OAuthCredentialRepository(session, cipher).get_active_credential(
                user_id=user.id, provider=OAuthProvider.GOOGLE_GMAIL
            )
            assert cred_after is None


@pytest.mark.asyncio
async def test_google_oauth_and_gmail_client_wrap_http_errors_and_401_retry(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Non-JSON 502s, httpx timeouts, and 401 refresh-retries map to typed domain errors."""
    provider = AsyncSessionProvider(session_factory=session_factory)
    cipher = TokenCipher([generate_fernet_key()])

    async with provider.acquire() as session:
        user, _ws = await WorkspaceRepository(session).create_user_with_default_workspace(
            email="retry@example.com",
            full_name="Retry User",
            plan_tier=PlanTier.JOB_PRO,
        )
        await OAuthCredentialRepository(session, cipher).upsert_credential(
            user_id=user.id,
            provider=OAuthProvider.GOOGLE_GMAIL,
            account_email="retry.sender@gmail.com",
            refresh_token="refresh-tok-retry",
            access_token="stale-not-expired-tok",
            scopes=["https://www.googleapis.com/auth/gmail.send"],
            token_expires_at=datetime.now(UTC) + timedelta(minutes=30),
        )

    # 1. GoogleOAuthService handles non-JSON 502 HTML and httpx.ReadTimeout as GoogleOAuthError
    def _bad_oauth_transport(request: httpx.Request) -> httpx.Response:
        if "timeout" in str(request.url):
            raise httpx.ReadTimeout("timed out", request=request)
        return httpx.Response(502, text="<html>Bad Gateway</html>")

    async with httpx.AsyncClient(transport=httpx.MockTransport(_bad_oauth_transport)) as bad_http:
        bad_oauth = GoogleOAuthService(
            client_id="cid",
            client_secret="csec",
            redirect_uri="http://localhost:8000/api/v1/oauth/google/callback",
            http_client=bad_http,
        )
        with pytest.raises(GoogleOAuthError, match="http_502"):
            await bad_oauth.exchange_code(code="code123")

        timeout_oauth = GoogleOAuthService(
            client_id="cid",
            client_secret="csec",
            redirect_uri="http://localhost:8000/api/v1/oauth/google/callback",
            token_url="https://oauth2.googleapis.com/timeout",
            http_client=bad_http,
        )
        with pytest.raises(GoogleOAuthError, match="ReadTimeout") as err_info:
            await timeout_oauth.refresh_access_token("ref")
        assert err_info.value.error_code == "http_transport_error"

    # 2. GmailAPIClient handles 401 -> refresh -> retry, and wraps httpx.ReadTimeout
    send_attempts = 0
    raise_timeout = False

    def _flaky_gmail_transport(request: httpx.Request) -> httpx.Response:
        nonlocal send_attempts
        url = str(request.url)
        if url == "https://oauth2.googleapis.com/token":
            return httpx.Response(
                200, json={"access_token": "refreshed-after-401", "expires_in": 3600}
            )
        if url.endswith("/users/me/messages/send"):
            if raise_timeout:
                raise httpx.ReadTimeout("socket read timeout", request=request)
            send_attempts += 1
            if send_attempts == 1:
                return httpx.Response(401, json={"error": {"code": 401}})
            assert request.headers["Authorization"] == "Bearer refreshed-after-401"
            return httpx.Response(200, json={"id": "gm_401_ok", "threadId": "th_401_ok"})
        if "/users/me/messages/gm_401_ok" in url:
            return httpx.Response(
                200,
                json={
                    "id": "gm_401_ok",
                    "payload": {"headers": [{"name": "Message-ID", "value": "<ok@gmail.com>"}]},
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_flaky_gmail_transport)
    ) as flaky_http:
        oauth = GoogleOAuthService(
            client_id="cid",
            client_secret="csec",
            redirect_uri="http://localhost:8000/api/v1/oauth/google/callback",
            http_client=flaky_http,
        )
        client = GmailAPIClient(
            session_provider=provider,
            cipher=cipher,
            oauth_service=oauth,
            http_client=flaky_http,
        )
        res = await client.send_message(
            user_id=user.id,
            to_email="maya@acmedb.dev",
            subject="Retry test",
            plain_body="Plain body text",
        )
        assert res.gmail_message_id == "gm_401_ok"
        assert send_attempts == 2

        raise_timeout = True
        with pytest.raises(GmailSenderError, match="ReadTimeout"):
            await client.send_message(
                user_id=user.id,
                to_email="maya@acmedb.dev",
                subject="Timeout test",
                plain_body="Plain body text",
            )
