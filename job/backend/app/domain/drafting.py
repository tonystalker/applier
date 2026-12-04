"""Pure domain models, playbook defaults, sanitizers, and preview-card builders for Part 7."""

from __future__ import annotations

import html
import re
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.domain.channels import (
    CardActionButton,
    ChannelType,
    OutboundCard,
)
from app.domain.enums import ProductLine, RuleCategory, WorkspaceMode
from app.domain.memory import EmailTypeConfig

_HTML_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_HTML_P_CLOSE_RE = re.compile(r"</p\s*>", re.IGNORECASE)
_AUTOLINK_RE = re.compile(r"<(https?://[^>\s|]+)(?:\|([^>]*))?>")
_MD_LINK_RE = re.compile(r"\[([^\]\n]+)\]\((https?://[^\s)]+)\)")
_URL_TOKEN_RE = re.compile(r"https?://[^\s<>()]+")
_HTML_TAG_RE = re.compile(r"<[a-zA-Z!/][^>]*>")
_MD_DOUBLE_STAR_RE = re.compile(r"\*\*(?!\s)([^\n*]+?)(?<!\s)\*\*")
_MD_DOUBLE_UNDER_RE = re.compile(r"(?<!\w)__(?!\s)([^\n_]+?)(?<!\s)__(?!\w)")
_MD_SINGLE_STAR_RE = re.compile(r"(?<!\w)\*(?!\s)([^\n*]+?)(?<!\s)\*(?!\w)")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")

_CLOSING_SALUTATION_RE = re.compile(
    r"^(?:best(?:\s+regards)?|warm(?:\s+regards|ly)?|kind\s+regards|"
    r"regards|thanks|thank\s+you|cheers|sincerely|talk\s+soon|"
    r"yours(?:\s+truly)?)[,!.]?\s*$",
    re.IGNORECASE,
)
_INLINE_CLOSING_RE = re.compile(
    r"^(?:best(?:\s+regards)?|warm(?:\s+regards|ly)?|kind\s+regards|"
    r"regards|thanks|thank\s+you|cheers|sincerely|talk\s+soon|"
    r"yours(?:\s+truly)?)\s*[,—-]\s*([A-Z][A-Za-z0-9._+\-\s]{1,40})$",
    re.IGNORECASE,
)
_DASH_SIGNOFF_RE = re.compile(r"^(?:--|—)\s*[A-Za-z0-9@._+\-\s]{1,50}$")

_BANNED_SLOP_PHRASES: tuple[str, ...] = (
    "hope this email finds you well",
    "hope you are doing well",
    "hope you're doing well",
    "hope you're well",
    "hope you are well",
    "congrats on your launch",
    "congratulations on your launch",
    "congrats on your recent funding",
    "i came across your profile",
    "reaching out to introduce myself",
    "pick your brain",
    "circle back",
    "synergy",
)


class HITLDecisionKind(StrEnum):
    """Supported human-in-the-loop review decisions for a drafted lead."""

    SEND_FOUNDER = "SEND_FOUNDER"
    SEND_COMPANY = "SEND_COMPANY"
    EDIT_ONE_OFF = "EDIT_ONE_OFF"
    SAVE_GLOBAL_RULE = "SAVE_GLOBAL_RULE"
    SWITCH_EMAIL_TYPE = "SWITCH_EMAIL_TYPE"
    TOGGLE_RESUME = "TOGGLE_RESUME"
    SKIP = "SKIP"


class HITLActionId(StrEnum):
    """Compact channel button action IDs (kept short so action_id:uuid <= 64 UTF-8 bytes)."""

    SEND_FOUNDER = "hitl_send"
    SEND_COMPANY = "hitl_co"
    SWITCH_PLAYBOOK = "hitl_pb"
    TOGGLE_RESUME = "hitl_res"
    SKIP = "hitl_skip"


DEFAULT_EMAIL_PLAYBOOKS: dict[str, EmailTypeConfig] = {
    "founder_technical_pitch": EmailTypeConfig(
        slug="founder_technical_pitch",
        name="Founder Technical Pitch",
        description=(
            "Problem-first micro-audit opener + 1-2 technical Proof Cards + low-friction CTA."
        ),
        max_words=115,
        tone="direct, technical, peer-level, concise",
        structure=[
            "problem_first_micro_audit_opener",
            "relevant_proof_card_with_exact_url",
            "concise_specific_cta",
        ],
        highlight_targets=[
            "company_specific_observation",
            "proof_card_metric_or_project",
            "proof_source_url",
        ],
    ),
    "short_audit": EmailTypeConfig(
        slug="short_audit",
        name="Short Audit",
        description="Crisp 3-4 sentence micro-audit highlighting one concrete observation and fix.",
        max_words=85,
        tone="sharp, analytical, concise",
        structure=[
            "concrete_audit_observation",
            "how_user_solved_similar_problem_with_url",
            "10_min_chat_cta",
        ],
        highlight_targets=[
            "audit_observation",
            "proof_card_metric_or_project",
        ],
    ),
    "short_referral": EmailTypeConfig(
        slug="short_referral",
        name="Short Referral / Warm Note",
        description="Ultra-brief high-signal note for rapid mobile reading.",
        max_words=75,
        tone="warm, crisp, zero-fluff",
        structure=[
            "micro_audit_hook",
            "one_line_proof_with_url",
            "low_friction_ask",
        ],
        highlight_targets=[
            "company_specific_observation",
            "proof_source_url",
        ],
    ),
    "product_beta_invite": EmailTypeConfig(
        slug="product_beta_invite",
        name="Product Beta / Outbound",
        description=(
            "Trigger-driven B2B product marketing pitch tied to recent launch or hiring signal."
        ),
        max_words=115,
        tone="helpful, specific, outcome-focused",
        structure=[
            "launch_or_product_observation",
            "customer_proof_or_capability_with_url",
            "quick_walkthrough_cta",
        ],
        highlight_targets=[
            "trigger_observation",
            "product_capability_or_metric",
            "proof_source_url",
        ],
    ),
    "b2b_partnership": EmailTypeConfig(
        slug="b2b_partnership",
        name="B2B Partnership",
        description=(
            "Mutual integration or co-marketing proposal backed by concrete case study proof."
        ),
        max_words=120,
        tone="collaborative, peer-to-peer, concise",
        structure=[
            "mutual_product_observation",
            "relevant_case_study_with_url",
            "quick_sync_cta",
        ],
        highlight_targets=[
            "mutual_observation",
            "case_study_proof",
        ],
    ),
}


JOB_SYSTEM_PLAYBOOK_SLUGS: frozenset[str] = frozenset(
    {
        "founder_technical_pitch",
        "short_audit",
        "short_referral",
    }
)

MARKETING_SYSTEM_PLAYBOOK_SLUGS: frozenset[str] = frozenset(
    {
        "product_beta_invite",
        "b2b_partnership",
    }
)

ALL_SYSTEM_PLAYBOOK_SLUGS: frozenset[str] = (
    JOB_SYSTEM_PLAYBOOK_SLUGS | MARKETING_SYSTEM_PLAYBOOK_SLUGS
)


def default_playbook_slug_for_mode(mode: WorkspaceMode) -> str:
    """Return the default system playbook slug for a WorkspaceMode."""
    if mode == WorkspaceMode.PRODUCT_MARKETING:
        return "product_beta_invite"
    return "founder_technical_pitch"


def filter_playbooks_for_product(
    playbooks: list[EmailTypeConfig],
    product_line: ProductLine,
) -> list[EmailTypeConfig]:
    """Filter system playbooks to the active product_line while keeping custom playbooks."""
    if product_line == ProductLine.ALL:
        return playbooks
    allowed_system = (
        JOB_SYSTEM_PLAYBOOK_SLUGS
        if product_line == ProductLine.JOB_SEEKER
        else MARKETING_SYSTEM_PLAYBOOK_SLUGS
    )
    return [
        pb
        for pb in playbooks
        if pb.slug not in ALL_SYSTEM_PLAYBOOK_SLUGS or pb.slug in allowed_system
    ]


def is_playbook_allowed_for_product(slug: str, product_line: ProductLine) -> bool:
    """Return False when `slug` is a built-in playbook belonging to another product line."""
    if product_line == ProductLine.ALL:
        return True
    cleaned = slug.strip().lower()
    if cleaned not in ALL_SYSTEM_PLAYBOOK_SLUGS:
        return True
    allowed_system = (
        JOB_SYSTEM_PLAYBOOK_SLUGS
        if product_line == ProductLine.JOB_SEEKER
        else MARKETING_SYSTEM_PLAYBOOK_SLUGS
    )
    return cleaned in allowed_system


def resolve_default_playbook(slug: str) -> EmailTypeConfig:
    """Return a built-in EmailTypeConfig by slug, defaulting to founder_technical_pitch."""
    cleaned = slug.strip().lower()
    if cleaned in DEFAULT_EMAIL_PLAYBOOKS:
        return DEFAULT_EMAIL_PLAYBOOKS[cleaned]
    return DEFAULT_EMAIL_PLAYBOOKS["founder_technical_pitch"]


class MicroAuditHook(BaseModel):
    """Concrete, verifiable opening observation grounded in startup homepage/docs/GitHub."""

    model_config = ConfigDict(extra="forbid")

    company_name: str = Field(min_length=1, max_length=200)
    source_url: str = Field(min_length=1, max_length=500)
    observation: str = Field(min_length=5, max_length=320)
    hook_sentence: str = Field(min_length=5, max_length=400)
    evidence_excerpt: str = Field(default="", max_length=600)
    is_fallback: bool = False


class DraftLLMOutput(BaseModel):
    """Strict JSON schema returned by the zero-slop drafting LLM (body only, no sign-off)."""

    model_config = ConfigDict(extra="forbid")

    subject: str = Field(min_length=3, max_length=200)
    plain_body: str = Field(min_length=10, max_length=6000)
    highlighted_phrases: list[str] = Field(default_factory=list)
    proof_ids_used: list[str] = Field(default_factory=list)


class GeneratedDraft(BaseModel):
    """Validated, sanitized outreach draft ready for channel preview and Gmail dispatch."""

    model_config = ConfigDict(extra="forbid")

    lead_id: str = Field(min_length=1)
    startup_id: str = Field(min_length=1)
    company_name: str = Field(min_length=1)
    recipient_name: str | None = None
    recipient_email: str = Field(min_length=3)
    company_email: str | None = None
    email_source: str = Field(min_length=1)
    email_type_slug: str = Field(min_length=2)
    subject: str = Field(min_length=3, max_length=200)
    body_without_signoff: str = Field(min_length=5)
    plain_body: str = Field(min_length=5)
    highlighted_phrases: list[str] = Field(default_factory=list)
    proof_ids_used: list[str] = Field(default_factory=list)
    proof_source_urls: list[str] = Field(default_factory=list)
    micro_audit_hook: MicroAuditHook | None = None
    attach_resume_pdf: bool = False
    sign_off_applied: str | None = None


class ClassifiedFeedback(BaseModel):
    """Structured intent classification for button taps, voice transcripts, or text replies."""

    model_config = ConfigDict(extra="forbid")

    intent: HITLDecisionKind
    raw_input: str = ""
    edit_instruction: str | None = None
    rule_category: RuleCategory | None = None
    rule_value: str | None = None
    target_email_type_slug: str | None = None
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    rationale: str = ""


class ApprovedSendPayload(BaseModel):
    """Clean, HTML-free dispatch payload handed to the Part 8 Gmail sender."""

    model_config = ConfigDict(extra="forbid")

    lead_id: str
    user_id: str
    workspace_id: str
    startup_id: str
    company_name: str
    recipient_email: str
    target_kind: Literal["founder", "company"]
    email_source: str
    subject: str
    plain_body: str
    proof_ids_used: list[str] = Field(default_factory=list)
    attach_resume_pdf: bool = False
    email_type_slug: str


class HITLReviewOutcome(BaseModel):
    """Result emitted when starting or resuming a LangGraph HITL lead review."""

    model_config = ConfigDict(extra="forbid")

    thread_id: str
    lead_id: str
    status: Literal["AWAITING_REVIEW", "APPROVED_FOR_SEND", "SKIPPED"]
    draft: GeneratedDraft | None = None
    preview_card: OutboundCard | None = None
    approved_send: ApprovedSendPayload | None = None
    confirmation_echoes: list[str] = Field(default_factory=list)
    last_intent: HITLDecisionKind | None = None
    already_terminal: bool = False


def _unwrap_autolinks(text: str) -> str:
    def _replace(match: re.Match[str]) -> str:
        url = match.group(1)
        label = (match.group(2) or "").strip()
        if not label or label.rstrip("/") == url.rstrip("/"):
            return url
        return f"{label} ({url})"

    return _AUTOLINK_RE.sub(_replace, text)


def _unwrap_markdown_links(text: str) -> str:
    def _replace(match: re.Match[str]) -> str:
        label = match.group(1).strip()
        url = match.group(2).strip()
        if not label or label.rstrip("/") == url.rstrip("/"):
            return url
        return f"{label} ({url})"

    return _MD_LINK_RE.sub(_replace, text)


def sanitize_plain_body(raw_body: str) -> str:
    """Strip accidental HTML tags and Markdown emphasis while preserving URLs and clean text."""
    text = raw_body.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    text = _unwrap_autolinks(text)
    text = _HTML_BR_RE.sub("\n", text)
    text = _HTML_P_CLOSE_RE.sub("\n\n", text)
    text = _HTML_TAG_RE.sub("", text)
    text = html.unescape(text)
    text = _unwrap_autolinks(text)
    text = _HTML_BR_RE.sub("\n", text)
    text = _HTML_P_CLOSE_RE.sub("\n\n", text)
    text = _HTML_TAG_RE.sub("", text)
    text = _unwrap_markdown_links(text)

    # Protect bare URLs so Markdown emphasis stripping never alters URLs like __init__.
    saved_urls: list[str] = []

    def _stash_url(match: re.Match[str]) -> str:
        idx = len(saved_urls)
        saved_urls.append(match.group(0))
        return f"\x01URL{idx}\x01"

    text = _URL_TOKEN_RE.sub(_stash_url, text)
    text = _MD_DOUBLE_STAR_RE.sub(r"\1", text)
    text = _MD_DOUBLE_UNDER_RE.sub(r"\1", text)
    text = _MD_SINGLE_STAR_RE.sub(r"\1", text)
    for idx, url in enumerate(saved_urls):
        text = text.replace(f"\x01URL{idx}\x01", url)

    text = _MULTI_NEWLINE_RE.sub("\n\n", text)
    lines = [line.rstrip() for line in text.split("\n")]
    return "\n".join(lines).strip()


def strip_trailing_signoff(body: str) -> str:
    """Remove an accidental trailing closing/signature block so Python appends sign_off once."""
    lines = body.rstrip().splitlines()
    if not lines:
        return ""

    # Handle single-line trailing closings like "Best, Alice" on the final non-empty line.
    last_non_empty_idx = len(lines) - 1
    while last_non_empty_idx >= 0 and not lines[last_non_empty_idx].strip():
        last_non_empty_idx -= 1
    if last_non_empty_idx >= 0:
        last_line = lines[last_non_empty_idx].strip()
        if _INLINE_CLOSING_RE.match(last_line) and not any(
            word in last_line.lower() for word in (" for ", " in advance")
        ):
            return "\n".join(lines[:last_non_empty_idx]).rstrip()

    # Look back across the final few lines for a standalone closing salutation.
    search_floor = max(0, len(lines) - 5)
    for idx in range(len(lines) - 1, search_floor - 1, -1):
        candidate = lines[idx].strip()
        if not candidate:
            continue
        if _CLOSING_SALUTATION_RE.match(candidate) or _DASH_SIGNOFF_RE.match(candidate):
            trailing = [line.strip() for line in lines[idx + 1 :] if line.strip()]
            # Only treat as a sign-off if trailing lines are short name/handle/URL lines (<= 3).
            if len(trailing) <= 3 and all(len(t) <= 60 for t in trailing):
                body_lines = lines[:idx]
                return "\n".join(body_lines).rstrip()
    return "\n".join(lines).rstrip()


def apply_programmatic_signoff(raw_body: str, sign_off: str | None) -> tuple[str, str]:
    """Sanitize plain_body, strip accidental closing, and append saved sign_off deterministically.

    Returns ``(body_without_signoff, final_plain_body)``.
    """
    cleaned = sanitize_plain_body(raw_body)
    clean_sign_off = sanitize_plain_body(sign_off) if sign_off and sign_off.strip() else ""
    body_only = strip_trailing_signoff(cleaned)
    if clean_sign_off and body_only.endswith(clean_sign_off):
        stripped = body_only[: -len(clean_sign_off)].rstrip()
        if stripped:
            body_only = stripped
    if not body_only:
        body_only = cleaned

    final_body = f"{body_only}\n\n{clean_sign_off}" if clean_sign_off else body_only
    return body_only, final_body


def filter_highlighted_phrases(plain_body: str, candidates: list[str]) -> list[str]:
    """Keep clean, non-empty phrases that actually exist verbatim inside plain_body."""
    seen_lower: set[str] = set()
    matched: list[str] = []
    lower_body = plain_body.lower()

    for raw in candidates:
        cleaned = sanitize_plain_body(raw).strip(" \"'")
        if len(cleaned) < 3:
            continue
        key = cleaned.lower()
        if key in seen_lower:
            continue

        if cleaned in plain_body:
            seen_lower.add(key)
            matched.append(cleaned)
            continue

        idx = lower_body.find(key)
        if idx != -1:
            exact_slice = plain_body[idx : idx + len(cleaned)]
            seen_lower.add(key)
            matched.append(exact_slice)

    return matched


def contains_slop_phrase(text: str) -> list[str]:
    """Detect banned generic cold-email slop phrases (case-insensitive)."""
    lowered = text.lower()
    return [phrase for phrase in _BANNED_SLOP_PHRASES if phrase in lowered]


def build_draft_preview_card(
    draft: GeneratedDraft,
    *,
    channel: ChannelType,
    chat_id: str,
    thread_id: str | None = None,
    external_team_id: str | None = None,
    target_message_id: str | None = None,
    confirmation_echoes: list[str] | None = None,
    notice: str | None = None,
    include_resume_toggle: bool = True,
) -> OutboundCard:
    """Build a channel-agnostic OutboundCard keeping `body` strictly plain text."""
    title = f"{draft.company_name} | {draft.subject}"[:150]

    footer_parts = [
        f"To: {draft.recipient_email}",
        f"Source: {draft.email_source}",
        f"Playbook: {draft.email_type_slug}",
    ]
    if include_resume_toggle:
        footer_parts.append(f"Resume PDF: {'ON' if draft.attach_resume_pdf else 'OFF'}")
    if draft.company_email and draft.company_email.lower() != draft.recipient_email.lower():
        footer_parts.append(f"Company fallback: {draft.company_email}")
    if confirmation_echoes:
        footer_parts.append(" | ".join(confirmation_echoes))
    if notice:
        footer_parts.append(notice)
    footer = " | ".join(footer_parts)[:500]

    buttons: list[CardActionButton] = [
        CardActionButton(
            action_id=HITLActionId.SEND_FOUNDER.value,
            label="Send to Founder",
            value=draft.lead_id,
            style="primary",
        )
    ]
    if draft.company_email and draft.company_email.lower() != draft.recipient_email.lower():
        buttons.append(
            CardActionButton(
                action_id=HITLActionId.SEND_COMPANY.value,
                label="Send to Company",
                value=draft.lead_id,
                style="default",
            )
        )
    buttons.append(
        CardActionButton(
            action_id=HITLActionId.SWITCH_PLAYBOOK.value,
            label="Switch Playbook",
            value=draft.lead_id,
            style="default",
        )
    )
    if include_resume_toggle:
        buttons.append(
            CardActionButton(
                action_id=HITLActionId.TOGGLE_RESUME.value,
                label=f"Resume PDF: {'ON' if draft.attach_resume_pdf else 'OFF'}",
                value=draft.lead_id,
                style="default",
            )
        )
    buttons.append(
        CardActionButton(
            action_id=HITLActionId.SKIP.value,
            label="Skip",
            value=draft.lead_id,
            style="danger",
        )
    )

    return OutboundCard(
        card_id=f"draft_{draft.lead_id}",
        channel=channel,
        chat_id=chat_id,
        thread_id=thread_id,
        target_message_id=target_message_id,
        external_team_id=external_team_id,
        title=title,
        body=draft.plain_body,
        highlighted_phrases=list(draft.highlighted_phrases),
        footer=footer,
        buttons=buttons,
        metadata={
            "lead_id": draft.lead_id,
            "startup_id": draft.startup_id,
            "subject": draft.subject,
            "plain_body": draft.plain_body,
            "recipient_email": draft.recipient_email,
            "company_email": draft.company_email,
            "email_source": draft.email_source,
            "email_type_slug": draft.email_type_slug,
            "proof_ids_used": list(draft.proof_ids_used),
            "proof_source_urls": list(draft.proof_source_urls),
            "attach_resume_pdf": draft.attach_resume_pdf,
            "confirmation_echoes": list(confirmation_echoes or []),
        },
    )
