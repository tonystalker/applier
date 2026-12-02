"""Pure domain models, secret redaction, and TOTP helpers for the Admin Control Plane."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import struct
import time
import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import AdminRole, FeatureFlagScope

_SECRET_KEY_FRAGMENTS = (
    "secret",
    "token",
    "password",
    "passwd",
    "api_key",
    "apikey",
    "authorization",
    "auth_header",
    "cookie",
    "private_key",
    "fernet",
    "credential",
    "totp",
)

_SAFE_NON_SECRET_KEYS = frozenset(
    {
        "token_ttl",
        "session_ttl_seconds",
        "token_count",
    }
)

_INLINE_SECRET_RE = re.compile(
    r"(Bearer\s+[A-Za-z0-9._\-]+|whsec_[A-Za-z0-9+/=]+|gAAAAA[A-Za-z0-9_\-=]{16,}|xox[bp]-[A-Za-z0-9\-]+)",
    flags=re.IGNORECASE,
)


def _is_sensitive_key(key: str) -> bool:
    low = key.strip().lower()
    if low in _SAFE_NON_SECRET_KEYS:
        return False
    return any(frag in low for frag in _SECRET_KEY_FRAGMENTS)


def _to_json_safe(value: Any, *, depth: int = 0) -> Any:
    if depth > 24:
        return "[TRUNCATED]"
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, StrEnum):
        return value.value
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, bytes):
        return "[REDACTED_BYTES]"
    if isinstance(value, BaseModel):
        return _to_json_safe(value.model_dump(mode="json"), depth=depth + 1)
    if isinstance(value, str):
        return _INLINE_SECRET_RE.sub("[REDACTED]", value)
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for raw_k, raw_v in value.items():
            key_str = str(raw_k)
            if _is_sensitive_key(key_str):
                sanitized[key_str] = "[REDACTED]" if raw_v is not None else None
            else:
                sanitized[key_str] = _to_json_safe(raw_v, depth=depth + 1)
        return sanitized
    if isinstance(value, list | tuple | set | frozenset):
        return [_to_json_safe(item, depth=depth + 1) for item in value]
    return str(value)


def redact_secrets(payload: Any) -> Any:
    """Recursively redact sensitive keys and inline credentials from audit payloads."""
    return _to_json_safe(payload, depth=0)


# ---------------------------------------------------------------------------
# Pure RFC 6238 TOTP helpers (zero external dependencies)
# ---------------------------------------------------------------------------


def generate_totp_secret(num_bytes: int = 20) -> str:
    """Generate a Base32-encoded TOTP shared secret (unpadded)."""
    raw = secrets.token_bytes(num_bytes)
    return base64.b32encode(raw).decode("ascii").rstrip("=")


def compute_totp_code(
    secret_b32: str,
    *,
    for_time: int | None = None,
    step_seconds: int = 30,
    digits: int = 6,
) -> str:
    """Compute the RFC 6238 HMAC-SHA1 TOTP code for a Base32 secret."""
    cleaned = secret_b32.strip().replace(" ", "").upper()
    padded = cleaned + ("=" * (-len(cleaned) % 8))
    key = base64.b32decode(padded, casefold=True)
    ts = int(time.time()) if for_time is None else int(for_time)
    counter = ts // step_seconds
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = (struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % (10**digits)
    return f"{code_int:0{digits}d}"


def verify_totp_code(
    secret_b32: str,
    candidate_code: str,
    *,
    now: int | None = None,
    step_seconds: int = 30,
    valid_window: int = 1,
) -> bool:
    """Verify a 6-digit TOTP code in constant time within +-valid_window steps."""
    cleaned = candidate_code.strip().replace(" ", "")
    if len(cleaned) != 6 or not cleaned.isdigit():
        return False
    base_ts = int(time.time()) if now is None else int(now)
    matched = False
    for step_offset in range(-valid_window, valid_window + 1):
        expected = compute_totp_code(
            secret_b32,
            for_time=base_ts + (step_offset * step_seconds),
            step_seconds=step_seconds,
        )
        if hmac.compare_digest(expected, cleaned):
            matched = True
    return matched


def build_totp_provisioning_uri(*, email: str, secret_b32: str, issuer: str) -> str:
    """Build standard otpauth://totp URI for authenticator apps."""
    label = quote(f"{issuer}:{email.strip().lower()}")
    q_issuer = quote(issuer)
    return f"otpauth://totp/{label}?secret={secret_b32}&issuer={q_issuer}&digits=6&period=30"


# ---------------------------------------------------------------------------
# Pure Admin Security Context, Token Claims & View Models
# ---------------------------------------------------------------------------


class AdminTokenClaims(BaseModel):
    """Verified short-lived Admin JWT claims strictly isolated from customer sessions."""

    model_config = ConfigDict(extra="forbid")

    jti: str = Field(min_length=8)
    sub: str = Field(min_length=1)  # admin_user_id UUID
    email: str = Field(min_length=3)
    role: AdminRole
    iss: str = "outreach-admin"
    aud: str = "outreach-admin-api"
    iat: int
    exp: int


class AdminContext(BaseModel):
    """Immutable authenticated operator context injected into Admin routes."""

    model_config = ConfigDict(frozen=True)

    admin_id: uuid.UUID
    email: str
    role: AdminRole
    totp_enabled: bool = False
    ip_address: str | None = None
    user_agent: str | None = None
    request_id: str | None = None


class AdminUserView(BaseModel):
    """Sanitized representation of an internal operator account (never exposes TOTP secret)."""

    model_config = ConfigDict(extra="forbid")

    id: str
    email: str
    role: AdminRole
    totp_enabled: bool
    is_active: bool
    created_at: datetime


class AuditLogView(BaseModel):
    """Immutable audit log entry returned by /admin-api/audit-logs."""

    model_config = ConfigDict(extra="forbid")

    id: str
    actor_admin_id: str
    action: str
    target_type: str
    target_id: str
    before_state_json: dict[str, Any] | list[Any] | None = None
    after_state_json: dict[str, Any] | list[Any] | None = None
    reason: str
    ip_address: str | None = None
    user_agent: str | None = None
    created_at: datetime


class FeatureFlagView(BaseModel):
    """Persistent operational feature flag or kill switch."""

    model_config = ConfigDict(extra="forbid")

    flag_key: str
    scope: FeatureFlagScope
    tenant_id: str | None = None
    enabled: bool
    config_json: dict[str, Any] | None = None
    updated_by: str | None = None
    updated_at: datetime
