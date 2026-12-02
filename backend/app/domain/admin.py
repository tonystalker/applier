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

from app.domain.enums import (
    AdminRole,
    FeatureFlagScope,
    ImpersonationMode,
    PlanTier,
    ReferralLedgerStatus,
    WorkspaceMode,
)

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


# ---------------------------------------------------------------------------
# Part A2: Referral Fraud Detection & Tenant / Billing / Impersonation Views
# ---------------------------------------------------------------------------

DISPOSABLE_EMAIL_DOMAINS: frozenset[str] = frozenset(
    {
        "10minutemail.com",
        "10minutemail.net",
        "burnermail.io",
        "dispostable.com",
        "dropmail.me",
        "emailondeck.com",
        "fakeinbox.com",
        "getairmail.com",
        "getnada.com",
        "guerrillamail.com",
        "guerrillamail.org",
        "harakirimail.com",
        "inboxkitten.com",
        "mailcatch.com",
        "maildrop.cc",
        "mailinator.com",
        "mailnesia.com",
        "mintemail.com",
        "mohmal.com",
        "mytemp.email",
        "sharklasers.com",
        "spam4.me",
        "temp-mail.io",
        "temp-mail.org",
        "tempail.com",
        "tempmail.com",
        "tempmailo.com",
        "throwawaymail.com",
        "trashmail.com",
        "trashmail.net",
        "yopmail.com",
        "yopmail.fr",
    }
)


def canonicalize_email_identity(email: str | None) -> str:
    """Normalize email local-part (+aliases and Gmail dots) to catch self-referral aliases."""
    if not email or "@" not in email:
        return ""
    local_raw, domain_raw = email.strip().lower().rsplit("@", 1)
    domain = "gmail.com" if domain_raw == "googlemail.com" else domain_raw
    local = local_raw.split("+", 1)[0]
    if domain == "gmail.com":
        local = local.replace(".", "")
    return f"{local}@{domain}"


def is_disposable_email_domain(email: str | None) -> bool:
    """Return True if the email address uses a known disposable inbox domain."""
    if not email or "@" not in email:
        return False
    domain = email.strip().lower().rsplit("@", 1)[1]
    if domain in DISPOSABLE_EMAIL_DOMAINS:
        return True
    parts = domain.split(".")
    if len(parts) > 2:
        parent = ".".join(parts[-2:])
        if parent in DISPOSABLE_EMAIL_DOMAINS:
            return True
    return False


def detect_referral_fraud_flags(
    *,
    referrer_tenant_id: str,
    referred_tenant_id: str,
    referrer_email: str | None = None,
    referred_email: str | None = None,
    referrer_ip: str | None = None,
    referred_ip: str | None = None,
    ip_cluster_count: int = 0,
    referrer_referred_by_tenant_id: str | None = None,
) -> list[dict[str, Any]]:
    """Evaluate deterministic referral fraud heuristics and return structured flag records."""
    flags: list[dict[str, Any]] = []

    if referrer_tenant_id == referred_tenant_id:
        flags.append(
            {
                "code": "SELF_REFERRAL_USER_ID",
                "severity": "HIGH",
                "detail": "Referrer and referred tenant IDs are identical.",
            }
        )

    if (
        referrer_referred_by_tenant_id is not None
        and referrer_referred_by_tenant_id == referred_tenant_id
    ):
        flags.append(
            {
                "code": "CIRCULAR_REFERRAL",
                "severity": "HIGH",
                "detail": "Circular referral loop detected between referrer and referred tenant.",
            }
        )

    canon_referrer = canonicalize_email_identity(referrer_email)
    canon_referred = canonicalize_email_identity(referred_email)
    if canon_referrer and canon_referred and canon_referrer == canon_referred:
        flags.append(
            {
                "code": "SELF_REFERRAL_EMAIL_ALIAS",
                "severity": "HIGH",
                "detail": "Referrer and referred emails normalize to the same canonical mailbox.",
            }
        )

    clean_ref_ip = (referrer_ip or "").strip()
    clean_new_ip = (referred_ip or "").strip()
    if (
        clean_ref_ip
        and clean_new_ip
        and clean_ref_ip != "unknown"
        and clean_new_ip != "unknown"
        and clean_ref_ip == clean_new_ip
    ):
        flags.append(
            {
                "code": "SAME_IP_REFERRER_REFEREE",
                "severity": "HIGH",
                "detail": f"Referrer and referred tenant share IP {clean_new_ip}.",
            }
        )

    if clean_new_ip and clean_new_ip != "unknown" and ip_cluster_count >= 2:
        flags.append(
            {
                "code": "DUPLICATE_IP_CLUSTER",
                "severity": "MEDIUM",
                "detail": (
                    f"{ip_cluster_count} referral redemptions originated from IP {clean_new_ip}."
                ),
            }
        )

    if is_disposable_email_domain(referred_email):
        flags.append(
            {
                "code": "DISPOSABLE_EMAIL_DOMAIN",
                "severity": "HIGH",
                "detail": f"Referred email uses disposable domain ({referred_email}).",
            }
        )
    elif is_disposable_email_domain(referrer_email):
        flags.append(
            {
                "code": "DISPOSABLE_REFERRER_DOMAIN",
                "severity": "MEDIUM",
                "detail": f"Referrer email uses disposable domain ({referrer_email}).",
            }
        )

    return flags


class TenantQuotaOverrideView(BaseModel):
    """Persisted operator overrides and suspension state for a tenant."""

    model_config = ConfigDict(extra="forbid")

    tenant_id: str
    daily_send_cap_override: int | None = None
    trial_expires_at_override: datetime | None = None
    workspace_mode_override: WorkspaceMode | None = None
    is_suspended: bool = False
    suspension_reason: str | None = None
    updated_at: datetime


class TenantWorkspaceView(BaseModel):
    """Sanitized summary of a customer workspace."""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    mode: WorkspaceMode
    timezone: str
    daily_cap: int
    warmup_enabled: bool
    warmup_started_at: datetime | None = None
    is_default: bool


class TenantUsageStatsView(BaseModel):
    """Aggregated outreach and ledger counters for a tenant."""

    model_config = ConfigDict(extra="forbid")

    leads_total: int = 0
    leads_sent: int = 0
    emails_sent_total: int = 0
    emails_sent_last_30d: int = 0
    active_threads: int = 0
    replied_threads: int = 0
    bounced_threads: int = 0


class TenantSearchHitView(BaseModel):
    """Row returned by GET /admin-api/tenants unified search."""

    model_config = ConfigDict(extra="forbid")

    tenant_id: str
    email: str | None = None
    full_name: str | None = None
    plan_tier: PlanTier
    is_active: bool
    is_suspended: bool = False
    active_workspace_mode: WorkspaceMode | None = None
    connected_channels: dict[str, str] = Field(default_factory=dict)
    memory_rules_count: int = 0
    emails_sent_total: int = 0
    created_at: datetime


class TenantDetailView(BaseModel):
    """Full operator view of a customer tenant, channels, rules, usage, and billing."""

    model_config = ConfigDict(extra="forbid")

    tenant_id: str
    email: str | None = None
    full_name: str | None = None
    plan_tier: PlanTier
    is_active: bool
    referral_code: str | None = None
    bonus_days_balance: int = 0
    last_ip_address: str | None = None
    created_at: datetime
    active_workspace_mode: WorkspaceMode | None = None
    workspaces: list[TenantWorkspaceView] = Field(default_factory=list)
    quota_override: TenantQuotaOverrideView | None = None
    connected_channels: dict[str, str] = Field(default_factory=dict)
    preferred_channel: str | None = None
    gmail_connected: bool = False
    gmail_account_email: str | None = None
    memory_rules_count: int = 0
    memory_rule_categories: list[str] = Field(default_factory=list)
    profile_summary: dict[str, Any] = Field(default_factory=dict)
    usage_stats: TenantUsageStatsView
    billing_subscription: dict[str, Any] | None = None


class BillingWebhookEventView(BaseModel):
    """Sanitized MoR billing webhook event returned by /admin-api/billing/webhooks."""

    model_config = ConfigDict(extra="forbid")

    id: str
    provider: str
    event_id: str
    event_type: str
    tenant_id: str | None = None
    payload_json: dict[str, Any] | None = None
    status: str
    error_message: str | None = None
    received_at: datetime | None = None
    processed_at: datetime


class BillingResyncResultView(BaseModel):
    """Outcome of reconciling a tenant subscription against the MoR API."""

    model_config = ConfigDict(extra="forbid")

    tenant_id: str
    provider: str
    subscription_id: str | None = None
    plan_tier: PlanTier
    subscription_status: str
    source: str
    synced_at: datetime


class ReferralLedgerView(BaseModel):
    """Admin view of a referral ledger entry with fraud signals."""

    model_config = ConfigDict(extra="forbid")

    id: str
    referrer_tenant_id: str
    referrer_email: str | None = None
    referred_tenant_id: str
    referred_email: str | None = None
    referral_code: str
    status: ReferralLedgerStatus
    commission_cents: int
    fraud_flags_json: list[dict[str, Any]] = Field(default_factory=list)
    ip_address: str | None = None
    created_at: datetime


class ImpersonationTokenView(BaseModel):
    """Response returned when an operator starts a scoped customer impersonation session."""

    model_config = ConfigDict(extra="forbid")

    access_token: str
    token_type: str = "bearer"
    expires_at: int
    ttl_seconds: int
    impersonation_mode: ImpersonationMode
    impersonated_by: str
    tenant_id: str
    workspace_id: str
    user_email: str | None = None
