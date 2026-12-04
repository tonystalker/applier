"""Isolated Admin Auth Service (short-lived HS256 Admin JWT, OTP + TOTP, RBAC)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
import uuid
from collections.abc import Callable
from typing import Any

import httpx
from cryptography.fernet import MultiFernet
from redis.asyncio import Redis

from app.core.config import Settings
from app.core.logging import get_logger
from app.domain.admin import AdminTokenClaims
from app.domain.enums import AdminRole

logger = get_logger(__name__)


class AdminAuthError(RuntimeError):
    """Raised when Admin JWT verification, allowlist check, OTP, or TOTP fails."""


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(encoded: str) -> bytes:
    padding = "=" * (-len(encoded) % 4)
    return base64.urlsafe_b64decode((encoded + padding).encode("ascii"))


class AdminSecretCipher:
    """Isolated Fernet key ring for admin TOTP secrets (never shares OAuth keys)."""

    def __init__(self, keys: list[bytes]) -> None:
        if not keys:
            raise ValueError("At least one admin encryption key is required.")
        self._fernet = MultiFernet([self._make_fernet(k) for k in keys])

    @staticmethod
    def _make_fernet(key: bytes) -> Any:
        from cryptography.fernet import Fernet

        return Fernet(key)

    @classmethod
    def from_settings(cls, settings: Settings) -> AdminSecretCipher:
        """Build AdminSecretCipher from isolated Settings keys."""
        return cls(settings.effective_admin_encryption_keys)

    def encrypt(self, plaintext: str) -> str:
        """Encrypt a plaintext secret (e.g. Base32 TOTP seed)."""
        if not plaintext:
            raise ValueError("Cannot encrypt empty admin secret.")
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")

    def decrypt(self, ciphertext: str) -> str:
        """Decrypt an encrypted admin secret."""
        return self._fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")


class AdminAuthService:
    """Issues and verifies isolated HS256 Admin JWTs with allowlist, OTP, and TOTP."""

    _JWT_HEADER_B64 = _b64url_encode(
        json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8")
    )

    def __init__(
        self,
        *,
        jwt_secret: str,
        encryption_keys: list[bytes],
        allowed_emails: set[str],
        redis_client: Redis | None = None,
        jwt_ttl_seconds: int = 3600,
        magic_code_ttl_seconds: int = 300,
        key_prefix: str = "",
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._secret = jwt_secret.encode("utf-8")
        self._cipher = AdminSecretCipher(encryption_keys)
        self._allowed_emails = {e.strip().lower() for e in allowed_emails if e and e.strip()}
        self._redis = redis_client
        self._jwt_ttl = jwt_ttl_seconds
        self._magic_ttl = magic_code_ttl_seconds
        self._prefix = key_prefix
        self._clock = clock or time.time
        self._local_codes: dict[str, tuple[str, int]] = {}
        self._local_attempts: dict[str, tuple[int, int]] = {}
        self._local_pending_totp: dict[str, tuple[str, int]] = {}
        self._local_revoked: set[str] = set()
        self._max_attempts = 5

    def _k(self, key: str) -> str:
        return f"{self._prefix}{key}"

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        redis_client: Redis | None = None,
    ) -> AdminAuthService:
        """Build AdminAuthService from Settings using strictly isolated secrets."""
        return cls(
            jwt_secret=settings.admin_jwt_secret.get_secret_value(),
            encryption_keys=settings.effective_admin_encryption_keys,
            allowed_emails=settings.normalized_admin_allowed_emails,
            redis_client=redis_client,
            jwt_ttl_seconds=settings.admin_jwt_ttl_seconds,
            magic_code_ttl_seconds=settings.admin_magic_code_ttl_seconds,
            key_prefix=settings.redis_key_prefix,
        )

    @property
    def cipher(self) -> AdminSecretCipher:
        """Return isolated AdminSecretCipher for encrypting/decrypting TOTP secrets."""
        return self._cipher

    def is_email_allowlisted(self, email: str) -> bool:
        """Return True iff email is in the explicit admin operator allowlist."""
        normalized = email.strip().lower()
        return bool(normalized and normalized in self._allowed_emails)

    async def create_login_code(self, *, email: str) -> str:
        """Issue a single-use 6-digit login challenge for an allowlisted operator email."""
        normalized = email.strip().lower()
        if "@" not in normalized or not self.is_email_allowlisted(normalized):
            raise AdminAuthError("Email is not allowlisted for admin access.")

        code = f"{secrets.randbelow(900000) + 100000}"
        key = self._k(f"admin_auth:magic:{normalized}:{code}")
        attempts_key = self._k(f"admin_auth:magic_attempts:{normalized}")
        if self._redis is not None:
            await self._redis.set(key, normalized, ex=self._magic_ttl)
            await self._redis.delete(attempts_key)
        else:
            self._local_codes[key] = (normalized, int(self._clock()) + self._magic_ttl)
            self._local_attempts.pop(normalized, None)
        return code

    async def consume_login_code(self, *, email: str, code: str) -> bool:
        """Consume a single-use admin OTP challenge with 5-attempt lockout."""
        normalized = email.strip().lower()
        cleaned = code.strip()
        if not normalized or not cleaned or not self.is_email_allowlisted(normalized):
            return False

        key = self._k(f"admin_auth:magic:{normalized}:{cleaned}")
        attempts_key = self._k(f"admin_auth:magic_attempts:{normalized}")

        if self._redis is not None:
            raw_attempts = await self._redis.get(attempts_key)
            if raw_attempts and int(raw_attempts) >= self._max_attempts:
                return False
            matched = await self._redis.getdel(key)
            if not matched:
                count = int(await self._redis.incr(attempts_key))
                if count == 1:
                    await self._redis.expire(attempts_key, self._magic_ttl)
                return False
            await self._redis.delete(attempts_key)
            return True

        now_sec = int(self._clock())
        attempts, lock_exp = self._local_attempts.get(normalized, (0, 0))
        if now_sec <= lock_exp and attempts >= self._max_attempts:
            return False
        entry = self._local_codes.pop(key, None)
        if entry is None:
            next_attempts = (attempts + 1) if now_sec <= lock_exp else 1
            self._local_attempts[normalized] = (next_attempts, now_sec + self._magic_ttl)
            return False
        _, exp = entry
        if now_sec > exp:
            return False
        self._local_attempts.pop(normalized, None)
        return True

    async def save_pending_totp_secret(self, *, admin_id: uuid.UUID, secret_b32: str) -> None:
        """Store an unverified TOTP enrollment seed for 10 minutes until confirmed."""
        encrypted = self._cipher.encrypt(secret_b32)
        key = self._k(f"admin_auth:totp_setup:{admin_id}")
        if self._redis is not None:
            await self._redis.set(key, encrypted, ex=600)
        else:
            self._local_pending_totp[str(admin_id)] = (encrypted, int(self._clock()) + 600)

    async def consume_pending_totp_secret(self, *, admin_id: uuid.UUID) -> str | None:
        """Consume pending TOTP setup seed and return decrypted Base32 secret."""
        key = self._k(f"admin_auth:totp_setup:{admin_id}")
        if self._redis is not None:
            encrypted = await self._redis.getdel(key)
            if not encrypted:
                return None
            enc_str = encrypted.decode("utf-8") if isinstance(encrypted, bytes) else str(encrypted)
            return self._cipher.decrypt(enc_str)

        entry = self._local_pending_totp.pop(str(admin_id), None)
        if entry is None:
            return None
        enc_str, exp = entry
        if int(self._clock()) > exp:
            return None
        return self._cipher.decrypt(enc_str)

    def issue_admin_jwt(
        self,
        *,
        admin_id: uuid.UUID | str,
        email: str,
        role: AdminRole,
    ) -> tuple[str, AdminTokenClaims]:
        """Sign an isolated short-lived HS256 Admin JWT (`header.payload.signature`)."""
        now = int(self._clock())
        claims = AdminTokenClaims(
            jti=uuid.uuid4().hex,
            sub=str(admin_id),
            email=email.strip().lower(),
            role=role,
            iss="outreach-admin",
            aud="outreach-admin-api",
            iat=now,
            exp=now + self._jwt_ttl,
        )
        payload_b64 = _b64url_encode(claims.model_dump_json().encode("utf-8"))
        signing_input = f"{self._JWT_HEADER_B64}.{payload_b64}"
        sig = hmac.new(self._secret, signing_input.encode("ascii"), hashlib.sha256).digest()
        sig_b64 = _b64url_encode(sig)
        return f"{signing_input}.{sig_b64}", claims

    async def verify_admin_jwt(self, token: str) -> AdminTokenClaims:
        """Verify HS256 Admin JWT signature, header, issuer/audience, expiry, and revocation."""
        cleaned = (token or "").strip()
        parts = cleaned.split(".")
        if len(parts) != 3:
            raise AdminAuthError("Invalid Admin JWT format.")

        header_b64, payload_b64, sig_b64 = parts
        try:
            header = json.loads(_b64url_decode(header_b64))
        except Exception as exc:
            raise AdminAuthError("Malformed Admin JWT header.") from exc
        if header.get("alg") != "HS256" or header.get("typ") != "JWT":
            raise AdminAuthError("Unsupported Admin JWT header.")

        signing_input = f"{header_b64}.{payload_b64}"
        expected_sig = _b64url_encode(
            hmac.new(self._secret, signing_input.encode("ascii"), hashlib.sha256).digest()
        )
        if not hmac.compare_digest(expected_sig, sig_b64):
            raise AdminAuthError("Invalid Admin JWT signature.")

        try:
            claims = AdminTokenClaims.model_validate_json(_b64url_decode(payload_b64))
        except Exception as exc:
            raise AdminAuthError("Invalid Admin JWT claims.") from exc

        if claims.iss != "outreach-admin" or claims.aud != "outreach-admin-api":
            raise AdminAuthError("Invalid Admin JWT issuer or audience.")
        if int(self._clock()) >= claims.exp:
            raise AdminAuthError("Admin JWT has expired.")

        if self._redis is not None:
            revoked = await self._redis.get(self._k(f"admin_auth:revoked:{claims.jti}"))
            if revoked:
                raise AdminAuthError("Admin JWT has been revoked.")
        elif claims.jti in self._local_revoked:
            raise AdminAuthError("Admin JWT has been revoked.")

        return claims

    async def revoke_token(self, token: str) -> None:
        """Revoke an Admin JWT until its natural expiration."""
        try:
            claims = await self.verify_admin_jwt(token)
        except AdminAuthError:
            return
        ttl = max(60, claims.exp - int(self._clock()))
        if self._redis is not None:
            await self._redis.set(self._k(f"admin_auth:revoked:{claims.jti}"), "1", ex=ttl)
        else:
            self._local_revoked.add(claims.jti)


async def send_admin_login_code_email(
    *,
    email: str,
    code: str,
    settings: Settings,
    http_client: httpx.AsyncClient | None = None,
) -> bool:
    """Deliver a 6-digit operator login code via Resend API when configured."""
    api_key = (
        settings.resend_api_key.get_secret_value().strip()
        if settings.resend_api_key is not None
        else ""
    )
    if not api_key:
        if settings.app_env in {"staging", "production"}:
            logger.warning(
                "admin_login_email_provider_unconfigured",
                app_env=settings.app_env,
                recipient=email.strip().lower(),
            )
        return False

    ttl_minutes = max(1, settings.admin_magic_code_ttl_seconds // 60)
    payload = {
        "from": settings.auth_email_from,
        "to": [email.strip().lower()],
        "subject": f"[{settings.admin_totp_issuer}] Operator sign-in code: {code}",
        "text": (
            f"Use this single-use code to sign in to {settings.admin_totp_issuer}:\n\n"
            f"{code}\n\n"
            f"This code expires in {ttl_minutes} minutes. "
            "If you did not request operator access, rotate credentials immediately."
        ),
    }
    base_url = settings.resend_base_url.rstrip("/")
    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=10.0)
    try:
        resp = await client.post(
            f"{base_url}/emails",
            json=payload,
            headers={"Authorization": f"Bearer {api_key}"},
        )
        if resp.status_code >= 400:
            logger.error(
                "admin_login_email_delivery_failed",
                status_code=resp.status_code,
            )
            return False
        return True
    except httpx.HTTPError as exc:
        logger.error(
            "admin_login_email_transport_error",
            error_type=type(exc).__name__,
        )
        return False
    finally:
        if owns_client:
            await client.aclose()
