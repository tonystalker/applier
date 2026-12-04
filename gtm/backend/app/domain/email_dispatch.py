"""Pure domain contracts, RFC 2822 MIME builder, warm-up math, and follow-up scheduling."""

from __future__ import annotations

import base64
import email.policy
import os
import re
import secrets
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import formataddr
from enum import StrEnum
from typing import Literal, Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field

from app.domain.channels import CardActionButton, ChannelType, OutboundCard
from app.domain.drafting import sanitize_plain_body
from app.domain.enums import PlanTier

PLAN_DAILY_SEND_CAPS: dict[PlanTier, int] = {
    PlanTier.FREE: 0,
    PlanTier.WEEKLY_SPRINT: 10,
    PlanTier.JOB_PRO: 15,
    PlanTier.GROWTH: 30,
}

WARMUP_PHASE_1_DAYS = 3
WARMUP_PHASE_1_CAP = 3
WARMUP_PHASE_2_DAYS = 7
WARMUP_PHASE_2_CAP = 7
MAX_FOLLOWUP_STEPS = 3

_HEADER_CTRL_RE = re.compile(r"[\r\n\x00]+")
_RE_PREFIX_RE = re.compile(r"^(?:re\s*:\s*)+", re.IGNORECASE)
_MSG_ID_TOKEN_RE = re.compile(r"<[^<>\s]+>")


class IntRangeRNG(Protocol):
    """Random integer generator protocol for deterministic send-jitter testing."""

    def randint(self, a: int, b: int) -> int: ...


class FollowUpActionId(StrEnum):
    """Compact channel button action IDs for follow-up HITL cards (<= 64-byte Telegram cap)."""

    SEND_FOLLOWUP = "fup_send"
    SKIP_FOLLOWUP = "fup_skip"


class SendJobKind(StrEnum):
    """Category of queued Gmail dispatch job."""

    INITIAL = "INITIAL"
    FOLLOWUP = "FOLLOWUP"


class SendJobStatus(StrEnum):
    """Lifecycle status of a queued Gmail dispatch job."""

    QUEUED = "QUEUED"
    DISPATCHING = "DISPATCHING"
    SENT = "SENT"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class WarmupStatus(BaseModel):
    """Computed daily warm-up and plan-tier send quota snapshot for a workspace."""

    model_config = ConfigDict(extra="forbid")

    plan_tier: PlanTier
    warmup_enabled: bool
    warmup_day: int = Field(ge=1)
    warmup_cap: int = Field(ge=0)
    plan_cap: int = Field(ge=0)
    workspace_daily_cap: int = Field(ge=0)
    effective_daily_limit: int = Field(ge=0)
    sent_today: int = Field(ge=0)
    queued_today: int = Field(ge=0)
    remaining_today: int = Field(ge=0)
    local_date: str


class QueuedEmailJob(BaseModel):
    """Serializable dispatch job stored in the jittered Redis send queue."""

    model_config = ConfigDict(extra="forbid")

    job_id: str = Field(min_length=1)
    idempotency_key: str = Field(min_length=1)
    kind: SendJobKind
    user_id: str
    workspace_id: str
    lead_id: str
    startup_id: str
    thread_id: str | None = None
    company_name: str
    recipient_email: str
    target_kind: Literal["founder", "company"] = "founder"
    email_type_slug: str | None = None
    subject: str
    plain_body: str
    proof_ids_used: list[str] = Field(default_factory=list)
    attach_resume_pdf: bool = False
    sequence_step: int = Field(default=0, ge=0, le=MAX_FOLLOWUP_STEPS)
    gmail_thread_id: str | None = None
    in_reply_to: str | None = None
    references_header: str | None = None
    local_date: str
    scheduled_for: datetime
    created_at: datetime
    status: SendJobStatus = SendJobStatus.QUEUED
    attempts: int = Field(default=0, ge=0)
    last_error: str | None = None


class EnqueueSendOutcome(BaseModel):
    """Result of validating warm-up quota and enqueuing a jittered send job."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["QUEUED", "QUOTA_EXCEEDED", "ALREADY_QUEUED", "DUPLICATE_OUTREACH"]
    job: QueuedEmailJob | None = None
    warmup: WarmupStatus
    reason: str | None = None


class GmailSendResult(BaseModel):
    """Authoritative Gmail API response recorded in Layer 3 Ledger after send."""

    model_config = ConfigDict(extra="forbid")

    gmail_message_id: str = Field(min_length=1)
    gmail_thread_id: str = Field(min_length=1)
    rfc_message_id_header: str = Field(min_length=3)
    label_ids: list[str] = Field(default_factory=list)


class FollowUpLLMOutput(BaseModel):
    """Strict JSON schema returned by the follow-up generator LLM (body only, no sign-off)."""

    model_config = ConfigDict(extra="forbid")

    plain_body: str = Field(min_length=8, max_length=2500)
    highlighted_phrases: list[str] = Field(default_factory=list)
    proof_id_used: str | None = None


class GeneratedFollowUp(BaseModel):
    """Just-in-time 2-3 line in-thread follow-up grounded in an unused Layer 2 Proof Card."""

    model_config = ConfigDict(extra="forbid")

    thread_id: str
    lead_id: str
    startup_id: str
    company_name: str
    recipient_email: str
    gmail_thread_id: str
    subject: str
    in_reply_to: str
    references_header: str
    sequence_step: int = Field(ge=1, le=MAX_FOLLOWUP_STEPS)
    body_without_signoff: str
    plain_body: str
    highlighted_phrases: list[str] = Field(default_factory=list)
    proof_id_used: str | None = None
    proof_source_url: str | None = None


class FollowUpRunSummary(BaseModel):
    """Telemetry summary returned by one pass of FollowUpWorker."""

    model_config = ConfigDict(extra="forbid")

    threads_checked: int = 0
    followups_auto_queued: int = 0
    followups_sent_for_hitl: int = 0
    threads_completed: int = 0
    skipped_quota: int = 0
    skipped_locked: int = 0
    skipped_pending_hitl: int = 0
    skipped_already_queued: int = 0
    errors: int = 0


class SendQueueRunSummary(BaseModel):
    """Telemetry summary returned by one pass of SendQueueWorker."""

    model_config = ConfigDict(extra="forbid")

    jobs_due: int = 0
    jobs_sent: int = 0
    jobs_retried: int = 0
    jobs_failed: int = 0
    jobs_skipped_inactive: int = 0


class ResumeAssetMetadata(BaseModel):
    """Metadata describing a tenant's stored resume PDF in Layer 1/assets."""

    model_config = ConfigDict(extra="forbid")

    filename: str
    content_type: str = "application/pdf"
    size_bytes: int = Field(ge=1)
    sha256: str = Field(min_length=64, max_length=64)
    uploaded_at: datetime


def _resolve_tz(timezone_name: str) -> ZoneInfo:
    try:
        return ZoneInfo((timezone_name or "UTC").strip() or "UTC")
    except ZoneInfoNotFoundError:
        return ZoneInfo("UTC")


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def compute_warmup_day(
    warmup_started_at: datetime | None,
    *,
    timezone_name: str = "UTC",
    now: datetime | None = None,
) -> int:
    """Compute the 1-indexed local calendar day since warm-up started."""
    if warmup_started_at is None:
        return 1
    tz = _resolve_tz(timezone_name)
    now_local = _ensure_utc(now or datetime.now(UTC)).astimezone(tz).date()
    start_local = _ensure_utc(warmup_started_at).astimezone(tz).date()
    delta_days = (now_local - start_local).days
    return max(1, delta_days + 1)


def plan_daily_send_cap(plan_tier: PlanTier) -> int:
    """Return maximum daily Gmail sends allowed by subscription tier."""
    return PLAN_DAILY_SEND_CAPS[plan_tier]


def compute_warmup_status(
    *,
    plan_tier: PlanTier,
    workspace_daily_cap: int,
    warmup_enabled: bool,
    warmup_started_at: datetime | None,
    timezone_name: str = "UTC",
    sent_today: int = 0,
    queued_today: int = 0,
    now: datetime | None = None,
    daily_cap_override: int | None = None,
    is_suspended: bool = False,
) -> WarmupStatus:
    """Compute effective daily send limit enforcing Day 1-3 (3), Day 4-7 (7), Week 2+ (plan)."""
    current = _ensure_utc(now or datetime.now(UTC))
    tz = _resolve_tz(timezone_name)
    local_date = current.astimezone(tz).date().isoformat()
    plan_cap = plan_daily_send_cap(plan_tier)
    safe_ws_cap = max(0, workspace_daily_cap)
    warmup_day = compute_warmup_day(
        warmup_started_at,
        timezone_name=timezone_name,
        now=current,
    )

    if not warmup_enabled:
        warmup_cap = plan_cap
    elif warmup_day <= WARMUP_PHASE_1_DAYS:
        warmup_cap = WARMUP_PHASE_1_CAP
    elif warmup_day <= WARMUP_PHASE_2_DAYS:
        warmup_cap = WARMUP_PHASE_2_CAP
    else:
        warmup_cap = plan_cap

    if is_suspended:
        effective_limit = 0
    elif daily_cap_override is not None:
        effective_limit = max(0, min(int(daily_cap_override), 50))
    else:
        effective_limit = min(plan_cap, safe_ws_cap, warmup_cap)
    used = max(0, sent_today) + max(0, queued_today)
    remaining = max(0, effective_limit - used)

    return WarmupStatus(
        plan_tier=plan_tier,
        warmup_enabled=warmup_enabled,
        warmup_day=warmup_day,
        warmup_cap=warmup_cap,
        plan_cap=plan_cap,
        workspace_daily_cap=safe_ws_cap,
        effective_daily_limit=effective_limit,
        sent_today=max(0, sent_today),
        queued_today=max(0, queued_today),
        remaining_today=remaining,
        local_date=local_date,
    )


def compute_jittered_send_time(
    now: datetime | None = None,
    *,
    min_delay_seconds: int = 240,
    max_delay_seconds: int = 720,
    rng: IntRangeRNG | None = None,
) -> datetime:
    """Randomize send timestamp by [min_delay_seconds, max_delay_seconds] (default 4-12 min)."""
    if min_delay_seconds < 0:
        raise ValueError("min_delay_seconds must be >= 0")
    if max_delay_seconds < min_delay_seconds:
        raise ValueError("max_delay_seconds must be >= min_delay_seconds")

    anchor = _ensure_utc(now or datetime.now(UTC))
    generator: IntRangeRNG = rng or secrets.SystemRandom()
    delay = (
        min_delay_seconds
        if min_delay_seconds == max_delay_seconds
        else generator.randint(min_delay_seconds, max_delay_seconds)
    )
    return anchor + timedelta(seconds=delay)


def compute_next_followup_at(
    sent_at: datetime,
    *,
    completed_step: int,
    step_1_days: int = 3,
    step_2_days: int = 4,
    step_3_days: int = 5,
) -> datetime | None:
    """Return the due timestamp for the next 3 / 4 / 5-day follow-up, or None when complete."""
    anchor = _ensure_utc(sent_at)
    if completed_step == 0:
        return anchor + timedelta(days=step_1_days)
    if completed_step == 1:
        return anchor + timedelta(days=step_2_days)
    if completed_step == 2:
        return anchor + timedelta(days=step_3_days)
    return None


def sanitize_header_value(value: str) -> str:
    """Strip CR/LF/NUL characters to prevent RFC 2822 header injection."""
    return _HEADER_CTRL_RE.sub(" ", value).strip()


def format_reply_subject(original_subject: str) -> str:
    """Normalize an email subject into a single-prefixed 'Re: <subject>' reply header."""
    cleaned = sanitize_header_value(sanitize_plain_body(original_subject))
    stripped = _RE_PREFIX_RE.sub("", cleaned).strip()
    if not stripped:
        return "Re: Quick follow-up"
    return f"Re: {stripped}"


def normalize_rfc_message_id(raw_id: str) -> str:
    """Normalize an RFC 2822 Message-ID into bracketed '<local@domain>' form."""
    cleaned = sanitize_header_value(raw_id)
    if not cleaned:
        raise ValueError("Message-ID must not be empty.")
    match = _MSG_ID_TOKEN_RE.search(cleaned)
    if match:
        return match.group(0)
    token = cleaned.strip("<> ")
    if not token:
        raise ValueError("Message-ID must not be empty.")
    return f"<{token}>"


def generate_rfc_message_id(sender_email: str) -> str:
    """Generate a globally unique RFC 2822 Message-ID matching the sender domain."""
    domain = "outreach.local"
    if "@" in sender_email:
        candidate = sanitize_header_value(sender_email.rsplit("@", 1)[1]).strip().lower()
        if candidate and "." in candidate and " " not in candidate:
            domain = candidate
    return f"<{uuid.uuid4().hex}.{int(datetime.now(UTC).timestamp())}@{domain}>"


def build_references_header(
    prior_message_ids: Sequence[str],
    in_reply_to: str | None = None,
) -> str | None:
    """Build an ordered, deduplicated RFC 2822 References header string."""
    ordered: list[str] = []
    seen: set[str] = set()
    for raw in [*prior_message_ids, *([in_reply_to] if in_reply_to else [])]:
        if not raw or not raw.strip():
            continue
        try:
            normalized = normalize_rfc_message_id(raw)
        except ValueError:
            continue
        if normalized not in seen:
            seen.add(normalized)
            ordered.append(normalized)
    if not ordered:
        return None
    return " ".join(ordered)


def _safe_pdf_filename(filename: str | None) -> str:
    base = os.path.basename(sanitize_header_value(filename or "resume.pdf"))
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._")
    if not cleaned:
        cleaned = "resume.pdf"
    if not cleaned.lower().endswith(".pdf"):
        cleaned = f"{cleaned}.pdf"
    return cleaned[:120]


def build_rfc2822_message(
    *,
    from_email: str,
    to_email: str,
    subject: str,
    plain_body: str,
    from_name: str | None = None,
    message_id: str | None = None,
    in_reply_to: str | None = None,
    references_header: str | None = None,
    attachment_filename: str | None = None,
    attachment_bytes: bytes | None = None,
) -> tuple[str, str]:
    """Construct a strict plain-text RFC 2822 MIME email encoded as Gmail base64url.

    Returns ``(raw_base64url, effective_message_id)``.
    """
    clean_from_email = sanitize_header_value(from_email)
    clean_to_email = sanitize_header_value(to_email)
    if "@" not in clean_from_email or "@" not in clean_to_email:
        raise ValueError("Both from_email and to_email must be valid email addresses.")

    clean_subject = sanitize_header_value(sanitize_plain_body(subject))
    if not clean_subject:
        raise ValueError("Email subject must not be empty.")

    clean_body = sanitize_plain_body(plain_body)
    if not clean_body:
        raise ValueError("Email plain_body must not be empty.")

    effective_msg_id = (
        normalize_rfc_message_id(message_id)
        if message_id
        else generate_rfc_message_id(clean_from_email)
    )

    msg = EmailMessage(policy=email.policy.SMTP)
    msg["From"] = (
        formataddr((sanitize_header_value(from_name), clean_from_email))
        if from_name and sanitize_header_value(from_name)
        else clean_from_email
    )
    msg["To"] = clean_to_email
    msg["Subject"] = clean_subject
    msg["Message-ID"] = effective_msg_id

    if in_reply_to:
        msg["In-Reply-To"] = normalize_rfc_message_id(in_reply_to)
    if references_header:
        refs = build_references_header(references_header.split())
        if refs:
            msg["References"] = refs

    msg.set_content(clean_body, subtype="plain", charset="utf-8")

    if attachment_bytes is not None:
        if not attachment_bytes.startswith(b"%PDF-"):
            raise ValueError("Attached resume must be a valid PDF payload (%PDF- header missing).")
        safe_name = _safe_pdf_filename(attachment_filename)
        msg.add_attachment(
            attachment_bytes,
            maintype="application",
            subtype="pdf",
            filename=safe_name,
        )

    raw_b64 = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
    return raw_b64, effective_msg_id


def build_followup_preview_card(
    followup: GeneratedFollowUp,
    *,
    channel: ChannelType,
    chat_id: str,
    thread_id: str | None = None,
    external_team_id: str | None = None,
    target_message_id: str | None = None,
    notice: str | None = None,
) -> OutboundCard:
    """Build a channel-agnostic HITL approval card for a due follow-up bump."""
    action_value = f"{followup.thread_id}:{followup.sequence_step}"
    footer_parts = [
        f"To: {followup.recipient_email}",
        f"Follow-Up #{followup.sequence_step}",
        f"Thread: {followup.gmail_thread_id}",
    ]
    if followup.proof_source_url:
        footer_parts.append(f"New Proof: {followup.proof_source_url}")
    if notice:
        footer_parts.append(notice)

    return OutboundCard(
        card_id=f"fup_{followup.thread_id}_{followup.sequence_step}",
        channel=channel,
        chat_id=chat_id,
        thread_id=thread_id,
        target_message_id=target_message_id,
        external_team_id=external_team_id,
        title=f"Follow-Up #{followup.sequence_step}: {followup.company_name} | {followup.subject}"[
            :150
        ],
        body=followup.plain_body,
        highlighted_phrases=list(followup.highlighted_phrases),
        footer=" | ".join(footer_parts)[:500],
        buttons=[
            CardActionButton(
                action_id=FollowUpActionId.SEND_FOLLOWUP.value,
                label="Send Follow-Up",
                value=action_value,
                style="primary",
            ),
            CardActionButton(
                action_id=FollowUpActionId.SKIP_FOLLOWUP.value,
                label="Skip Follow-Up",
                value=action_value,
                style="danger",
            ),
        ],
        metadata={
            "thread_id": followup.thread_id,
            "lead_id": followup.lead_id,
            "sequence_step": followup.sequence_step,
            "subject": followup.subject,
            "plain_body": followup.plain_body,
            "proof_id_used": followup.proof_id_used,
            "proof_source_url": followup.proof_source_url,
        },
    )
