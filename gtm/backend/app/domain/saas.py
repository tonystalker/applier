"""Pure domain contracts for Web App Trust Front-Door, Sendblue Verify, and Analytics."""

from __future__ import annotations

import re
import secrets
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from app.domain.channels import ChannelType

_PHONE_CLEAN_RE = re.compile(r"[^\d+]")
_VERIFY_CODE_RE = re.compile(r"\b([A-HJ-NP-Z2-9]{6})\b")
_VERIFY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


class SendblueServiceType(StrEnum):
    """Transport service reported by Sendblue webhooks."""

    IMESSAGE = "iMessage"
    RCS = "RCS"
    SMS = "SMS"


def normalize_e164_phone(raw_phone: str) -> str:
    """Normalize a phone number into E.164 format (defaulting 10-digit US numbers to +1)."""
    stripped = _PHONE_CLEAN_RE.sub("", (raw_phone or "").strip())
    if not stripped:
        raise ValueError("Phone number must not be empty.")
    if stripped.startswith("+"):
        digits = stripped[1:]
        if not digits.isdigit() or not (7 <= len(digits) <= 15):
            raise ValueError("Invalid E.164 phone number.")
        return f"+{digits}"
    if not stripped.isdigit():
        raise ValueError("Invalid phone number characters.")
    if len(stripped) == 10:
        return f"+1{stripped}"
    if len(stripped) == 11 and stripped.startswith("1"):
        return f"+{stripped}"
    if 7 <= len(stripped) <= 15:
        return f"+{stripped}"
    raise ValueError("Phone number length must be 7-15 digits.")


def generate_verification_code(length: int = 6) -> str:
    """Generate a cryptographically random, human-readable verification code."""
    if length < 4 or length > 12:
        raise ValueError("Verification code length must be between 4 and 12.")
    return "".join(secrets.choice(_VERIFY_ALPHABET) for _ in range(length))


def extract_verify_code(text: str) -> str | None:
    """Extract a 6-character Sendblue Verify code from an inbound text message."""
    if not text or not text.strip():
        return None
    upper = text.strip().upper()
    match = _VERIFY_CODE_RE.search(upper)
    if match:
        return match.group(1)
    return None


class SendblueVerifyChallenge(BaseModel):
    """Inbound-first Sendblue Verify linking code issued by the Web App."""

    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=4, max_length=12)
    dedicated_number: str
    sms_uri: str | None = None
    expires_in_seconds: int = Field(ge=60)
    instructions: str


class ChannelOptionStatus(BaseModel):
    """Web App 'Pick Your Daily Copilot Channel' selector card model."""

    model_config = ConfigDict(extra="forbid")

    channel: ChannelType
    label: str
    region_note: str
    cost_note: str
    status: str
    connected: bool = False
    is_preferred: bool = False
    detail: str | None = None
    recommended: bool = False


class LedgerRowView(BaseModel):
    """Single row in the Web App live Application & Outreach Ledger."""

    model_config = ConfigDict(extra="forbid")

    lead_id: str
    thread_id: str | None = None
    startup_id: str
    company_name: str
    domain: str
    website_url: str
    contact_name: str | None = None
    contact_role: str | None = None
    contact_email: str | None = None
    email_source: str | None = None
    signal_source: str | None = None
    signal_url: str | None = None
    funding_summary: str | None = None
    lead_status: str
    thread_status: str | None = None
    email_type_slug: str | None = None
    subject: str | None = None
    followup_step: int = 0
    next_followup_at: datetime | None = None
    ooo_return_date: datetime | None = None
    sent_at: datetime | None = None
    latest_sent_at: datetime | None = None
    sent_emails_count: int = 0
    updated_at: datetime
    match_score: float = 0.0
    match_reason: str = ""


class SentEmailRecordView(BaseModel):
    """Single dispatched email in an outreach thread for full CRM inspection."""

    model_config = ConfigDict(extra="forbid")

    id: str
    sequence_step: int = Field(ge=0)
    recipient_email: str
    email_type_slug: str | None = None
    subject: str
    plain_body: str
    proof_points_used: list[str] = Field(default_factory=list)
    has_resume_attachment: bool = False
    sent_at: datetime


class ThreadDetailView(BaseModel):
    """Full CRM thread detail including company context and sent email history."""

    model_config = ConfigDict(extra="forbid")

    thread_id: str
    lead_id: str
    startup_id: str
    company_name: str
    domain: str
    website_url: str
    signal_source: str | None = None
    signal_url: str | None = None
    funding_summary: str | None = None
    contact_name: str | None = None
    contact_role: str | None = None
    contact_email: str
    email_source: str | None = None
    status: str
    email_type_slug: str | None = None
    subject: str
    followup_step: int = 0
    next_followup_at: datetime | None = None
    ooo_return_date: datetime | None = None
    match_score: float = 0.0
    match_reason: str = ""
    proof_points_used: list[str] = Field(default_factory=list)
    sent_emails: list[SentEmailRecordView] = Field(default_factory=list)


class PlaybookAnalyticsRow(BaseModel):
    """Reply-rate analytics row per email playbook."""

    model_config = ConfigDict(extra="forbid")

    slug: str
    name: str
    sent_count: int = 0
    reply_count: int = 0
    reply_rate_pct: float = 0.0


class DashboardAnalyticsSummary(BaseModel):
    """Aggregated outreach and reply metrics for the Web App dashboard."""

    model_config = ConfigDict(extra="forbid")

    total_leads: int = 0
    draft_ready_count: int = 0
    retrying_contact_count: int = 0
    sent_count: int = 0
    active_threads: int = 0
    followups_due_count: int = 0
    replied_count: int = 0
    user_handling_count: int = 0
    ooo_paused_count: int = 0
    bounced_count: int = 0
    completed_count: int = 0
    reply_rate_pct: float = 0.0
    playbook_breakdown: list[PlaybookAnalyticsRow] = Field(default_factory=list)
