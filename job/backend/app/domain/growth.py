"""Pure domain contracts and renderers for built-in growth loops (digest, referrals, receipts)."""

from __future__ import annotations

import html
import secrets
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import WorkspaceMode

_REFERRAL_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def generate_referral_code(length: int = 8) -> str:
    """Generate a readable, high-entropy referral code."""
    bounded = max(6, min(length, 16))
    return "".join(secrets.choice(_REFERRAL_ALPHABET) for _ in range(bounded))


def blur_person_name(full_name: str | None) -> str:
    """Blur a founder's name for the public digest while preserving initials."""
    cleaned = (full_name or "").strip()
    if not cleaned:
        return "Founder (Verified)"
    parts = [p for p in cleaned.split() if p]
    masked: list[str] = []
    for part in parts[:3]:
        first = part[0]
        stars = "*" * max(2, min(5, len(part) - 1))
        masked.append(f"{first}{stars}")
    return " ".join(masked)


def blur_email_address(email: str | None) -> str:
    """Blur a contact email address while showing its company domain."""
    cleaned = (email or "").strip().lower()
    if "@" not in cleaned:
        return "v***@company"
    local, domain = cleaned.split("@", 1)
    first = local[0] if local else "f"
    return f"{first}***@{domain}"


class PublicDigestStartup(BaseModel):
    """Single startup entry in the public 'Hiring & Funded Startups Today' digest."""

    model_config = ConfigDict(extra="forbid")

    startup_id: str
    company_name: str
    domain: str
    website_url: str
    funding_summary: str | None = None
    funding_stage: str | None = None
    signal_source: str | None = None
    signal_url: str | None = None
    location: str | None = None
    target_roles: list[str] = Field(default_factory=list)
    remote_ok: bool | None = None
    founder_blurred_name: str
    founder_role: str | None = None
    email_preview: str
    unlocked: bool = False
    contact_name: str | None = None
    contact_email: str | None = None
    email_source: str | None = None
    discovered_at: datetime


class PublicDigestResponse(BaseModel):
    """Public daily digest payload for acquisition and 1-click workspace unlocking."""

    model_config = ConfigDict(extra="forbid")

    date_label: str
    total_count: int = 0
    items: list[PublicDigestStartup] = Field(default_factory=list)


class UnlockedStartupContact(BaseModel):
    """Result of 1-click unlocking a blurred founder contact inside an authenticated workspace."""

    model_config = ConfigDict(extra="forbid")

    startup_id: str
    company_name: str
    domain: str
    unlocked: bool = True
    contact_name: str | None = None
    contact_role: str | None = None
    contact_email: str | None = None
    email_source: str | None = None
    lead_id: str | None = None
    lead_status: str | None = None


class PublicReferralOffer(BaseModel):
    """Publicly viewable referral offer shown when landing via ?ref=CODE."""

    model_config = ConfigDict(extra="forbid")

    code: str
    valid: bool
    referee_bonus_days: int = Field(ge=0)
    referrer_bonus_days: int = Field(ge=0)
    headline: str


class ReferralRedemptionItem(BaseModel):
    """Anonymized referral redemption item for the dashboard referral tracker."""

    model_config = ConfigDict(extra="forbid")

    referral_code: str
    bonus_days_earned: int = Field(ge=0)
    status: str
    redeemed_at: datetime


class ReferralInfoResponse(BaseModel):
    """Authenticated user's referral deep-link state and bonus-day ledger."""

    model_config = ConfigDict(extra="forbid")

    referral_code: str
    referral_url: str
    bonus_days_balance: int = Field(ge=0)
    referrer_bonus_days: int = Field(ge=1)
    referee_bonus_days: int = Field(ge=1)
    affiliate_commission_pct: int = Field(ge=0, le=100)
    referrals_count: int = Field(ge=0)
    has_redeemed_referral: bool = False
    recent_referrals: list[ReferralRedemptionItem] = Field(default_factory=list)


class ReferralRedeemResult(BaseModel):
    """Outcome of redeeming a referral code."""

    model_config = ConfigDict(extra="forbid")

    status: str
    referral_code: str
    referee_bonus_days: int = Field(ge=0)
    referrer_bonus_days: int = Field(ge=0)
    bonus_days_balance: int = Field(ge=0)


class ReplyReceiptCard(BaseModel):
    """Anonymized one-tap shareable Reply Receipt summary card."""

    model_config = ConfigDict(extra="forbid")

    headline: str
    emails_sent: int = Field(ge=0)
    replies_received: int = Field(ge=0)
    reply_rate_pct: float = Field(ge=0.0, le=100.0)
    window_days: int = Field(ge=1)
    workspace_mode: WorkspaceMode
    top_playbook_name: str | None = None
    generated_at: datetime
    share_text: str


def build_reply_receipt_card(
    *,
    emails_sent: int,
    replies_received: int,
    window_days: int,
    workspace_mode: WorkspaceMode,
    top_playbook_name: str | None = None,
    now: datetime | None = None,
) -> ReplyReceiptCard:
    """Construct an anonymized Reply Receipt summary with zero PII and zero em dashes."""
    safe_sent = max(0, emails_sent)
    safe_replies = max(0, replies_received)
    safe_days = max(1, window_days)
    rate = min(100.0, round((safe_replies / safe_sent) * 100.0, 1)) if safe_sent > 0 else 0.0

    audience = "buyer" if workspace_mode == WorkspaceMode.PRODUCT_MARKETING else "founder"
    reply_word = "reply" if safe_replies == 1 else "replies"
    day_word = "day" if safe_days == 1 else "days"
    email_word = "email" if safe_sent == 1 else "emails"

    headline = (
        f"{safe_sent} {email_word} sent -> {safe_replies} {audience} {reply_word} "
        f"in {safe_days} {day_word}"
    )
    playbook_note = f" Top style: {top_playbook_name}." if top_playbook_name else ""
    share_text = (
        f"Outreach Reply Receipt: {headline} ({rate:.1f}% reply rate).{playbook_note} "
        "Sent directly from my real Gmail after 1-tap approval."
    )
    return ReplyReceiptCard(
        headline=headline,
        emails_sent=safe_sent,
        replies_received=safe_replies,
        reply_rate_pct=rate,
        window_days=safe_days,
        workspace_mode=workspace_mode,
        top_playbook_name=top_playbook_name,
        generated_at=now or datetime.now(UTC),
        share_text=share_text,
    )


def render_reply_receipt_svg(receipt: ReplyReceiptCard) -> str:
    """Render a crisp, anonymized Obsidian + Cobalt Reply Receipt SVG card."""
    headline_esc = html.escape(receipt.headline)
    mode_label = (
        "PRODUCT MARKETING RECEIPT"
        if receipt.workspace_mode == WorkspaceMode.PRODUCT_MARKETING
        else "JOB HUNT REPLY RECEIPT"
    )
    playbook_line = (
        f"Top style: {html.escape(receipt.top_playbook_name)}"
        if receipt.top_playbook_name
        else "Verified direct outreach"
    )
    date_label = receipt.generated_at.strftime("%b %d, %Y")
    reply_word = "Reply" if receipt.replies_received == 1 else "Replies"

    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="840" height="440" '
        'viewBox="0 0 840 440" role="img" aria-label="Outreach Reply Receipt">\n'
        "  <defs>\n"
        '    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">\n'
        '      <stop offset="0%" stop-color="#0B0F1A"/>\n'
        '      <stop offset="100%" stop-color="#131B2E"/>\n'
        "    </linearGradient>\n"
        '    <linearGradient id="accent" x1="0" y1="0" x2="1" y2="0">\n'
        '      <stop offset="0%" stop-color="#3B82F6"/>\n'
        '      <stop offset="100%" stop-color="#F59E0B"/>\n'
        "    </linearGradient>\n"
        "  </defs>\n"
        '  <rect width="840" height="440" rx="28" fill="url(#bg)"/>\n'
        '  <rect x="20" y="20" width="800" height="400" rx="22" fill="none" '
        'stroke="#25324D" stroke-width="1.5"/>\n'
        '  <rect x="48" y="48" width="230" height="32" rx="16" fill="#18233C" '
        'stroke="#3B82F6" stroke-opacity="0.45"/>\n'
        f'  <text x="66" y="69" fill="#93C5FD" font-family="ui-monospace, monospace" '
        f'font-size="12" font-weight="700" letter-spacing="1.2">{mode_label}</text>\n'
        f'  <text x="792" y="69" text-anchor="end" fill="#94A3B8" '
        f'font-family="system-ui, sans-serif" font-size="13">{html.escape(date_label)}</text>\n'
        f'  <text x="48" y="146" fill="#FFFFFF" font-family="system-ui, sans-serif" '
        f'font-size="31" font-weight="700">{headline_esc}</text>\n'
        '  <rect x="48" y="172" width="160" height="4" rx="2" fill="url(#accent)"/>\n'
        '  <rect x="48" y="212" width="225" height="118" rx="18" fill="#101828" '
        'stroke="#25324D"/>\n'
        '  <text x="70" y="246" fill="#94A3B8" font-family="system-ui, sans-serif" '
        'font-size="12" font-weight="600">EMAILS SENT</text>\n'
        f'  <text x="70" y="298" fill="#FFFFFF" font-family="system-ui, sans-serif" '
        f'font-size="38" font-weight="700">{receipt.emails_sent}</text>\n'
        '  <rect x="307" y="212" width="225" height="118" rx="18" fill="#101828" '
        'stroke="#25324D"/>\n'
        f'  <text x="329" y="246" fill="#94A3B8" font-family="system-ui, sans-serif" '
        f'font-size="12" font-weight="600">{reply_word.upper()} RECEIVED</text>\n'
        f'  <text x="329" y="298" fill="#34D399" font-family="system-ui, sans-serif" '
        f'font-size="38" font-weight="700">{receipt.replies_received}</text>\n'
        '  <rect x="566" y="212" width="226" height="118" rx="18" fill="#101828" '
        'stroke="#25324D"/>\n'
        '  <text x="588" y="246" fill="#94A3B8" font-family="system-ui, sans-serif" '
        'font-size="12" font-weight="600">REPLY RATE</text>\n'
        f'  <text x="588" y="298" fill="#FBBF24" font-family="system-ui, sans-serif" '
        f'font-size="38" font-weight="700">{receipt.reply_rate_pct:.1f}%</text>\n'
        f'  <text x="48" y="382" fill="#CBD5E1" font-family="system-ui, sans-serif" '
        f'font-size="14">{playbook_line}</text>\n'
        '  <text x="792" y="382" text-anchor="end" fill="#64748B" '
        'font-family="system-ui, sans-serif" font-size="13">'
        "Anonymized Outreach Copilot Receipt</text>\n"
        "</svg>"
    )
