"""Unit tests for Admin Part A1 domain helpers, TOTP, cipher & HS256 Admin JWT."""

from __future__ import annotations

import pytest
from cryptography.fernet import InvalidToken

from app.core.crypto import TokenCipher, TokenDecryptionError, generate_fernet_key
from app.domain.admin import (
    build_totp_provisioning_uri,
    compute_totp_code,
    generate_totp_secret,
    redact_secrets,
    verify_totp_code,
)
from app.domain.enums import AdminRole
from app.services.admin_auth import AdminAuthError, AdminAuthService, AdminSecretCipher
from app.services.web_auth import WebSessionService


def test_redact_secrets_masks_nested_keys_and_inline_tokens() -> None:
    """Recursive redaction strips secrets while keeping safe telemetry fields."""
    payload = {
        "api_key": "sk_live_secret_123",
        "token_ttl": 3600,
        "session_ttl_seconds": 604800,
        "token_count": 42,
        "nested": [
            {
                "access_token": "tok_abc",
                "note": "Authorization header Bearer eyJhbGciOi.fake.sig",
                "webhook_secret": "whsec_9988776655==",
                "encrypted": "gAAAAABnTestCiphertextPayload123456",
            }
        ],
    }

    redacted = redact_secrets(payload)

    assert redacted["api_key"] == "[REDACTED]"
    assert redacted["token_ttl"] == 3600
    assert redacted["session_ttl_seconds"] == 604800
    assert redacted["token_count"] == 42
    nested = redacted["nested"][0]
    assert nested["access_token"] == "[REDACTED]"
    assert nested["webhook_secret"] == "[REDACTED]"
    assert "eyJhbGciOi" not in nested["note"]
    assert "[REDACTED]" in nested["note"]
    assert "gAAAAABnTest" not in nested["encrypted"]


def test_totp_generation_verification_and_provisioning_uri() -> None:
    """RFC 6238 TOTP validates exact step, +/-1 window drift, and rejects wrong codes."""
    secret = generate_totp_secret()
    assert len(secret) >= 16

    now = 1_700_000_000
    code_now = compute_totp_code(secret, for_time=now)
    assert len(code_now) == 6
    assert code_now.isdigit()
    assert verify_totp_code(secret, code_now, now=now) is True
    assert verify_totp_code(secret, code_now, now=now + 30) is True
    assert verify_totp_code(secret, code_now, now=now + 120) is False
    assert (
        verify_totp_code(
            secret,
            "000000" if code_now != "000000" else "999999",
            now=now,
        )
        is False
    )

    uri = build_totp_provisioning_uri(
        email="ops@example.com",
        secret_b32=secret,
        issuer="Outreach Copilot Admin",
    )
    assert uri.startswith("otpauth://totp/")
    assert "secret=" in uri
    assert "issuer=Outreach%20Copilot%20Admin" in uri


def test_admin_cipher_isolated_from_customer_oauth_cipher() -> None:
    """AdminSecretCipher rejects ciphertexts produced with customer TokenCipher keys."""
    admin_key = generate_fernet_key()
    customer_key = generate_fernet_key()

    admin_cipher = AdminSecretCipher([admin_key.encode("utf-8")])
    customer_cipher = TokenCipher([customer_key.encode("utf-8")])

    encrypted_by_admin = admin_cipher.encrypt("JBSWY3DPEHPK3PXP")
    assert admin_cipher.decrypt(encrypted_by_admin) == "JBSWY3DPEHPK3PXP"

    with pytest.raises(TokenDecryptionError):
        customer_cipher.decrypt(encrypted_by_admin)

    encrypted_by_customer = customer_cipher.encrypt("customer-oauth-token")
    with pytest.raises(InvalidToken):
        admin_cipher.decrypt(encrypted_by_customer)


@pytest.mark.asyncio
async def test_admin_auth_service_jwt_isolation_otp_lockout_and_revocation() -> None:
    """AdminAuthService isolates Admin JWT from customer tokens and enforces lockout/expiry."""
    clock_now = [1_700_000_000.0]

    def fake_clock() -> float:
        return clock_now[0]

    admin_auth = AdminAuthService(
        jwt_secret="isolated-admin-jwt-secret-key-at-least-32",
        encryption_keys=[generate_fernet_key().encode("utf-8")],
        allowed_emails={"founder@example.com"},
        jwt_ttl_seconds=600,
        magic_code_ttl_seconds=300,
        clock=fake_clock,
    )
    customer_sessions = WebSessionService(
        secret_key="customer-web-session-secret-key-different-32",
    )

    with pytest.raises(AdminAuthError, match="allowlisted"):
        await admin_auth.create_login_code(email="outsider@example.com")

    code = await admin_auth.create_login_code(email="Founder@Example.com")
    # 5 failed attempts trigger lockout even if correct code is supplied on 6th try
    for _ in range(5):
        assert (
            await admin_auth.consume_login_code(email="founder@example.com", code="123456") is False
        )
    assert await admin_auth.consume_login_code(email="founder@example.com", code=code) is False

    # Issuing a fresh code clears attempts and succeeds once (no replay)
    fresh = await admin_auth.create_login_code(email="founder@example.com")
    assert await admin_auth.consume_login_code(email="founder@example.com", code=fresh) is True
    assert await admin_auth.consume_login_code(email="founder@example.com", code=fresh) is False

    # Pending TOTP seed encryption & single-use consume
    await admin_auth.save_pending_totp_secret(
        admin_id="11111111-1111-1111-1111-111111111111",  # type: ignore[arg-type]
        secret_b32="JBSWY3DPEHPK3PXP",
    )
    assert (
        await admin_auth.consume_pending_totp_secret(
            admin_id="11111111-1111-1111-1111-111111111111",  # type: ignore[arg-type]
        )
        == "JBSWY3DPEHPK3PXP"
    )
    assert (
        await admin_auth.consume_pending_totp_secret(
            admin_id="11111111-1111-1111-1111-111111111111",  # type: ignore[arg-type]
        )
        is None
    )

    token, claims = admin_auth.issue_admin_jwt(
        admin_id="11111111-1111-1111-1111-111111111111",
        email="founder@example.com",
        role=AdminRole.SUPER_ADMIN,
    )
    verified = await admin_auth.verify_admin_jwt(token)
    assert verified.sub == claims.sub
    assert verified.role == AdminRole.SUPER_ADMIN
    assert verified.iss == "outreach-admin"
    assert verified.aud == "outreach-admin-api"

    # Reject customer HMAC session token on Admin plane
    customer_token, _ = customer_sessions.issue_session_token(
        user_id="11111111-1111-1111-1111-111111111111",
        workspace_id="22222222-2222-2222-2222-222222222222",
        email="founder@example.com",
    )
    with pytest.raises(AdminAuthError):
        await admin_auth.verify_admin_jwt(customer_token)

    # Revocation invalidates immediately
    await admin_auth.revoke_token(token)
    with pytest.raises(AdminAuthError, match="revoked"):
        await admin_auth.verify_admin_jwt(token)

    # Expiry check via clock advance
    fresh_token, _ = admin_auth.issue_admin_jwt(
        admin_id="11111111-1111-1111-1111-111111111111",
        email="founder@example.com",
        role=AdminRole.OPS,
    )
    clock_now[0] += 700.0
    with pytest.raises(AdminAuthError, match="expired"):
        await admin_auth.verify_admin_jwt(fresh_token)
