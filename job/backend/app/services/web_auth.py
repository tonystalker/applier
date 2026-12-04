"""Signed stateless + revocable Web App session tokens & magic-link auth."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
import uuid
from collections.abc import Callable
from typing import Any, Literal

import httpx
from fastapi import HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field
from redis.asyncio import Redis

from app.core.config import Settings, resolve_request_settings
from app.core.logging import bind_request_context, get_logger
from app.core.security import RequestContext
from app.domain.enums import ImpersonationMode, ProductLine

logger = get_logger(__name__)
_EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")
IMPERSONATION_MAX_TTL_SECONDS = 900


class SessionTokenClaims(BaseModel):
    """Verified session claims extracted from Bearer header or HttpOnly cookie."""

    model_config = ConfigDict(extra="forbid")

    jti: str = Field(min_length=8)
    user_id: str = Field(min_length=1)
    workspace_id: str = Field(min_length=1)
    email: str = Field(min_length=3)
    iat: int
    exp: int
    impersonated_by: str | None = None
    impersonator_email: str | None = None
    impersonation_mode: Literal["READ_ONLY", "ELEVATED"] | None = None


class WebAuthError(RuntimeError):
    """Raised when magic-link verification or session validation fails."""


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(encoded: str) -> bytes:
    padding = "=" * (-len(encoded) % 4)
    return base64.urlsafe_b64decode((encoded + padding).encode("ascii"))


class WebSessionService:
    """Issues and verifies HMAC-SHA256 signed session tokens with Redis revocation & OTPs."""

    def __init__(
        self,
        *,
        secret_key: str,
        redis_client: Redis | None = None,
        session_ttl_seconds: int = 604800,
        magic_link_ttl_seconds: int = 900,
        key_prefix: str = "",
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._secret = secret_key.encode("utf-8")
        self._redis = redis_client
        self._session_ttl = session_ttl_seconds
        self._magic_ttl = magic_link_ttl_seconds
        self._prefix = key_prefix
        self._clock = clock or time.time
        self._local_magic_codes: dict[str, tuple[str, str | None, int]] = {}
        self._local_magic_attempts: dict[str, tuple[int, int]] = {}
        self._local_revoked: set[str] = set()
        self._max_magic_attempts = 5

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        redis_client: Redis | None = None,
    ) -> WebSessionService:
        """Build WebSessionService from application Settings."""
        return cls(
            secret_key=settings.secret_key.get_secret_value(),
            redis_client=redis_client,
            session_ttl_seconds=settings.session_ttl_seconds,
            magic_link_ttl_seconds=settings.magic_link_ttl_seconds,
            key_prefix=settings.redis_key_prefix,
        )

    async def create_magic_code(self, *, email: str, full_name: str | None = None) -> str:
        """Issue a single-use 6-digit login code / magic token bound to email."""
        normalized_email = email.strip().lower()
        if not _EMAIL_RE.match(normalized_email) or len(normalized_email) > 320:
            raise WebAuthError("Valid email address is required.")
        code = f"{secrets.randbelow(900000) + 100000}"
        payload = json.dumps({"email": normalized_email, "full_name": full_name})
        key = f"{self._prefix}auth:magic:{normalized_email}:{code}"
        attempts_key = f"{self._prefix}auth:magic_attempts:{normalized_email}"
        if self._redis is not None:
            await self._redis.set(key, payload, ex=self._magic_ttl)
            await self._redis.delete(attempts_key)
        else:
            self._local_magic_codes[key] = (
                normalized_email,
                full_name,
                int(self._clock()) + self._magic_ttl,
            )
            self._local_magic_attempts.pop(normalized_email, None)
        return code

    async def consume_magic_code(
        self,
        *,
        email: str,
        code: str,
    ) -> tuple[str, str | None] | None:
        """Consume a single-use magic login code for email with brute-force lockout."""
        normalized_email = email.strip().lower()
        cleaned_code = code.strip()
        if not normalized_email or not cleaned_code:
            return None
        key = f"{self._prefix}auth:magic:{normalized_email}:{cleaned_code}"
        attempts_key = f"{self._prefix}auth:magic_attempts:{normalized_email}"

        if self._redis is not None:
            raw_attempts = await self._redis.get(attempts_key)
            if raw_attempts and int(raw_attempts) >= self._max_magic_attempts:
                return None
            raw = await self._redis.getdel(key)
            if not raw:
                count = int(await self._redis.incr(attempts_key))
                if count == 1:
                    await self._redis.expire(attempts_key, self._magic_ttl)
                return None
            await self._redis.delete(attempts_key)
            data: dict[str, Any] = json.loads(raw)
            return str(data["email"]), data.get("full_name")

        now_sec = int(self._clock())
        attempts, lock_exp = self._local_magic_attempts.get(normalized_email, (0, 0))
        if now_sec <= lock_exp and attempts >= self._max_magic_attempts:
            return None
        entry = self._local_magic_codes.pop(key, None)
        if entry is None:
            next_attempts = (attempts + 1) if now_sec <= lock_exp else 1
            self._local_magic_attempts[normalized_email] = (
                next_attempts,
                now_sec + self._magic_ttl,
            )
            return None
        stored_email, full_name, exp = entry
        if now_sec > exp:
            return None
        self._local_magic_attempts.pop(normalized_email, None)
        return stored_email, full_name

    def issue_session_token(
        self,
        *,
        user_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        email: str,
    ) -> tuple[str, SessionTokenClaims]:
        """Sign an immutable session token carrying user_id and workspace_id."""
        now = int(self._clock())
        claims = SessionTokenClaims(
            jti=uuid.uuid4().hex,
            user_id=str(user_id),
            workspace_id=str(workspace_id),
            email=email.strip().lower(),
            iat=now,
            exp=now + self._session_ttl,
        )
        payload_b64 = _b64url_encode(claims.model_dump_json().encode("utf-8"))
        sig = hmac.new(self._secret, payload_b64.encode("ascii"), hashlib.sha256).digest()
        sig_b64 = _b64url_encode(sig)
        return f"{payload_b64}.{sig_b64}", claims

    def issue_impersonation_token(
        self,
        *,
        user_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        email: str,
        impersonated_by: uuid.UUID | str,
        impersonator_email: str | None = None,
        mode: ImpersonationMode = ImpersonationMode.READ_ONLY,
        ttl_seconds: int = IMPERSONATION_MAX_TTL_SECONDS,
    ) -> tuple[str, SessionTokenClaims]:
        """Issue a 15-minute max scoped customer impersonation token (READ_ONLY by default)."""
        bounded_ttl = max(60, min(int(ttl_seconds), IMPERSONATION_MAX_TTL_SECONDS))
        now = int(self._clock())
        resolved_mode: Literal["READ_ONLY", "ELEVATED"] = (
            "ELEVATED" if mode == ImpersonationMode.ELEVATED else "READ_ONLY"
        )
        claims = SessionTokenClaims(
            jti=uuid.uuid4().hex,
            user_id=str(user_id),
            workspace_id=str(workspace_id),
            email=email.strip().lower(),
            iat=now,
            exp=now + bounded_ttl,
            impersonated_by=str(impersonated_by),
            impersonator_email=impersonator_email.strip().lower() if impersonator_email else None,
            impersonation_mode=resolved_mode,
        )
        payload_b64 = _b64url_encode(claims.model_dump_json().encode("utf-8"))
        sig = hmac.new(self._secret, payload_b64.encode("ascii"), hashlib.sha256).digest()
        sig_b64 = _b64url_encode(sig)
        return f"{payload_b64}.{sig_b64}", claims

    async def verify_session_token(self, token: str) -> SessionTokenClaims:
        """Verify token signature, expiration, and Redis revocation list."""
        cleaned = (token or "").strip()
        if "." not in cleaned:
            raise WebAuthError("Malformed session token.")
        payload_b64, sig_b64 = cleaned.split(".", 1)
        expected_sig = _b64url_encode(
            hmac.new(self._secret, payload_b64.encode("ascii"), hashlib.sha256).digest()
        )
        if not hmac.compare_digest(expected_sig, sig_b64):
            raise WebAuthError("Invalid session token signature.")

        try:
            claims = SessionTokenClaims.model_validate_json(_b64url_decode(payload_b64))
        except Exception as exc:
            raise WebAuthError("Invalid session token claims.") from exc

        if int(self._clock()) >= claims.exp:
            raise WebAuthError("Session token has expired.")

        if self._redis is not None:
            revoked = await self._redis.get(f"{self._prefix}auth:revoked:{claims.jti}")
            if revoked:
                raise WebAuthError("Session token has been revoked.")
        elif claims.jti in self._local_revoked:
            raise WebAuthError("Session token has been revoked.")

        return claims

    async def revoke_token(self, token: str) -> None:
        """Revoke a session token until its natural expiration."""
        try:
            claims = await self.verify_session_token(token)
        except WebAuthError:
            return
        ttl = max(60, claims.exp - int(self._clock()))
        if self._redis is not None:
            await self._redis.set(f"{self._prefix}auth:revoked:{claims.jti}", "1", ex=ttl)
        else:
            self._local_revoked.add(claims.jti)


def get_web_session_service(request: Request) -> WebSessionService:
    """Return configured WebSessionService from app.state."""
    svc: WebSessionService | None = getattr(request.app.state, "web_session_service", None)
    if svc is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Web session service is not initialized.",
        )
    return svc


def extract_bearer_or_cookie_token(request: Request, settings: Settings) -> str | None:
    """Extract session token from Authorization: Bearer header or HttpOnly session cookie."""
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if token:
            return token
    cookie_val = request.cookies.get(settings.session_cookie_name)
    if cookie_val and cookie_val.strip():
        return cookie_val.strip()
    return None


def is_impersonation_mutation_blocked(
    *,
    method: str,
    path: str,
    claims: SessionTokenClaims,
) -> bool:
    """Block destructive/mutating customer requests during READ_ONLY impersonation."""
    if not claims.impersonated_by:
        return False
    if claims.impersonation_mode == ImpersonationMode.ELEVATED.value:
        return False
    if path == "/api/v1/auth/logout":
        return False
    upper_method = method.strip().upper()
    if upper_method in {"POST", "PUT", "PATCH", "DELETE"}:
        return True
    return path.startswith("/api/v1/oauth/") or path in {
        "/api/v1/dashboard/gmail/authorize",
        "/api/v1/dashboard/channels/slack/install",
    }


async def get_authenticated_context(
    request: Request,
) -> RequestContext:
    """Verify Web App session token and return strict tenant-isolated RequestContext."""
    settings = resolve_request_settings(request.app.state)
    token = extract_bearer_or_cookie_token(request, settings)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    sessions = get_web_session_service(request)
    try:
        claims = await sessions.verify_session_token(token)
    except WebAuthError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    if is_impersonation_mutation_blocked(
        method=request.method,
        path=request.url.path,
        claims=claims,
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Action blocked: active impersonation session is READ_ONLY. "
                "Elevate impersonation mode to perform mutations."
            ),
        )

    request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
    bind_request_context(
        user_id=claims.user_id,
        workspace_id=claims.workspace_id,
        impersonated_by=claims.impersonated_by,
        impersonation_mode=claims.impersonation_mode,
    )
    return RequestContext(
        request_id=request_id,
        user_id=claims.user_id,
        workspace_id=claims.workspace_id,
        impersonated_by=claims.impersonated_by,
        impersonation_mode=claims.impersonation_mode,
    )


async def send_magic_code_email(
    *,
    email: str,
    code: str,
    settings: Settings,
    http_client: httpx.AsyncClient | None = None,
) -> bool:
    """Deliver a 6-digit sign-in code via Resend API when configured in staging/production."""
    api_key = (
        settings.resend_api_key.get_secret_value().strip()
        if settings.resend_api_key is not None
        else ""
    )
    if not api_key:
        if settings.app_env in {"staging", "production"}:
            logger.warning(
                "magic_link_email_provider_unconfigured",
                app_env=settings.app_env,
                recipient=email.strip().lower(),
            )
        return False

    ttl_minutes = max(1, settings.magic_link_ttl_seconds // 60)
    brand_name = (
        settings.app_name if settings.product_line != ProductLine.ALL else "Outreach Copilot"
    )
    payload = {
        "from": settings.auth_email_from,
        "to": [email.strip().lower()],
        "subject": f"Your {brand_name} sign-in code: {code}",
        "text": (
            f"Use this single-use code to sign in to {brand_name}:\n\n"
            f"{code}\n\n"
            f"This code expires in {ttl_minutes} minutes. "
            "If you did not request this code, you can safely ignore this email."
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
                "magic_link_email_delivery_failed",
                status_code=resp.status_code,
            )
            return False
        return True
    except httpx.HTTPError as exc:
        logger.error(
            "magic_link_email_transport_error",
            error_type=type(exc).__name__,
        )
        return False
    finally:
        if owns_client:
            await client.aclose()
