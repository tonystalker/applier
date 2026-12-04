"""Pure domain contracts, 4-case inbox classifiers, OOO date parser, and brief/social builders."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from email.utils import getaddresses, parseaddr
from enum import StrEnum
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field

from app.domain.channels import CardActionButton, ChannelType, OutboundCard
from app.domain.drafting import sanitize_plain_body
from app.domain.email_dispatch import normalize_rfc_message_id

_BOUNCE_LOCAL_PARTS = frozenset(
    {
        "mailer-daemon",
        "postmaster",
        "mail-delivery-subsystem",
        "maildelivery",
        "bounce",
        "bounces",
    }
)

_BOUNCE_SUBJECT_RE = re.compile(
    r"(?:delivery\s+status\s+notification|undelivered\s+mail|mail\s+delivery\s+failed|"
    r"delivery\s+has\s+failed|returned\s+mail|failure\s+notice|address\s+not\s+found|"
    r"undeliverable)",
    re.IGNORECASE,
)

_BOUNCE_BODY_RE = re.compile(
    r"(?:550[\s\-]5\.1\.1|550\s+no\s+such\s+user|address\s+not\s+found|"
    r"user\s+unknown|recipient\s+address\s+rejected|mailbox\s+unavailable|"
    r"final-recipient\s*:|diagnostic-code\s*:|action\s*:\s*failed|"
    r"status\s*:\s*5\.\d+\.\d+|couldn't\s+be\s+delivered|message\s+not\s+delivered)",
    re.IGNORECASE,
)

_OOO_SUBJECT_RE = re.compile(
    r"(?:automatic\s+reply|auto[\-\s]?reply|out\s+of\s+(?:the\s+)?office|\booo\b|"
    r"away\s+from\s+(?:the\s+)?office|abwesenheitsnotiz|r[eé]ponse\s+automatique)",
    re.IGNORECASE,
)

_OOO_BODY_RE = re.compile(
    r"(?:out\s+of\s+(?:the\s+)?office|away\s+from\s+(?:my\s+)?desk|"
    r"on\s+(?:vacation|holiday|annual\s+leave|parental\s+leave|maternity\s+leave|"
    r"paternity\s+leave|pto|leave)|currently\s+(?:traveling|travelling|offline|away)|"
    r"limited\s+access\s+to\s+email|automatic\s+reply|"
    r"will\s+(?:respond|reply|get\s+back\s+to\s+you)\s+(?:when\s+i\s+return|upon\s+my\s+return))",
    re.IGNORECASE,
)

_EMAIL_EXTRACT_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")

_MONTH_MAP: dict[str, int] = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}

_WEEKDAY_MAP: dict[str, int] = {
    "monday": 0,
    "mon": 0,
    "tuesday": 1,
    "tue": 1,
    "tues": 1,
    "wednesday": 2,
    "wed": 2,
    "thursday": 3,
    "thu": 3,
    "thur": 3,
    "thurs": 3,
    "friday": 4,
    "fri": 4,
    "saturday": 5,
    "sat": 5,
    "sunday": 6,
    "sun": 6,
}

_MONTH_NAMES_RE = "|".join(sorted(_MONTH_MAP.keys(), key=len, reverse=True))
_WEEKDAY_NAMES_RE = "|".join(sorted(_WEEKDAY_MAP.keys(), key=len, reverse=True))

_ISO_DATE_RE = re.compile(r"\b(?P<year>20\d{2})[-/](?P<month>\d{1,2})[-/](?P<day>\d{1,2})\b")
_MONTH_DAY_RANGE_RE = re.compile(
    rf"\b(?P<month>{_MONTH_NAMES_RE})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?\s*[-\u2013\u2014]\s*"
    rf"(?P<end_day>\d{{1,2}})(?:st|nd|rd|th)?(?:\s*,?\s*(?P<year>20\d{{2}}))?\b",
    re.IGNORECASE,
)
_MONTH_DAY_RE = re.compile(
    rf"\b(?P<month>{_MONTH_NAMES_RE})\.?\s+(?P<day>\d{{1,2}})(?:st|nd|rd|th)?"
    rf"(?:\s*,?\s*(?P<year>20\d{{2}}))?\b",
    re.IGNORECASE,
)
_DAY_MONTH_RE = re.compile(
    rf"\b(?P<day>\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?(?P<month>{_MONTH_NAMES_RE})\.?"
    rf"(?:\s*,?\s*(?P<year>20\d{{2}}))?\b",
    re.IGNORECASE,
)
_NUMERIC_DATE_RE = re.compile(
    r"\b(?P<a>\d{1,2})(?P<sep>[./-])(?P<b>\d{1,2})(?:[./-](?P<year>20\d{2}|\d{2}))?\b"
)
_RETURN_CUE_RE = re.compile(
    r"(?:\bback(?:\s+in\s+(?:the\s+)?office)?|\breturn(?:ing)?|\buntil|\bthru|\bthrough|"
    r"\bto|\bresume|\bavailable|\brespond\s+on|\bstarting)\b",
    re.IGNORECASE,
)
_RELATIVE_DURATION_RE = re.compile(
    r"\b(?:for\s+(?:the\s+next\s+)?|in\s+)(?P<count>\d{1,2})\s+(?P<unit>day|days|week|weeks)\b",
    re.IGNORECASE,
)
_WEEKDAY_RETURN_RE = re.compile(
    rf"\b(?:(?P<cue>back|returning|return|available|until|through|thru|resume|on)\s+)?"
    rf"(?P<modifier>this|next)?\s*(?P<weekday>{_WEEKDAY_NAMES_RE})\b",
    re.IGNORECASE,
)
_QUOTED_ATTRIBUTION_RE = re.compile(r"^On\s+.+\bwrote:\s*$", re.IGNORECASE)
_ORIGINAL_MSG_RE = re.compile(r"^-{2,}\s*Original Message\s*-{2,}\s*$", re.IGNORECASE)


class InboxEventCase(StrEnum):
    """The 4 deterministic states of the Gmail Inbox Watcher state machine."""

    FOUNDER_REPLY = "FOUNDER_REPLY"
    USER_MANUAL_REPLY = "USER_MANUAL_REPLY"
    OOO_PAUSED = "OOO_PAUSED"
    BOUNCED = "BOUNCED"


class ReplySentiment(StrEnum):
    """Lightweight classification of a founder's reply."""

    POSITIVE = "POSITIVE"
    NEUTRAL = "NEUTRAL"
    REJECTION = "REJECTION"


class ReplyBriefActionId(StrEnum):
    """Compact channel button action IDs for one-tap Reply Prep Brief drafts."""

    SEND_REPLY_1 = "rep_send_1"
    SEND_REPLY_2 = "rep_send_2"


class InboxMessageSnapshot(BaseModel):
    """Normalized representation of a Gmail message fetched via threads.get."""

    model_config = ConfigDict(extra="forbid")

    gmail_message_id: str = Field(min_length=1)
    gmail_thread_id: str = Field(min_length=1)
    internal_date: datetime | None = None
    sender_email: str = ""
    sender_name: str = ""
    recipient_emails: list[str] = Field(default_factory=list)
    subject: str = ""
    rfc_message_id: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    label_ids: list[str] = Field(default_factory=list)
    snippet: str = ""
    plain_body: str = ""
    dsn_failed_recipients: list[str] = Field(default_factory=list)


class InboxClassificationResult(BaseModel):
    """Result of classifying an unseen message on a monitored EmailThread."""

    model_config = ConfigDict(extra="forbid")

    case: InboxEventCase
    reason: str
    ooo_return_date: datetime | None = None
    failed_emails: list[str] = Field(default_factory=list)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    used_llm: bool = False


class CalendarSlot(BaseModel):
    """One proposed 30-minute meeting slot for a Reply Prep Brief."""

    model_config = ConfigDict(extra="forbid")

    start_at: datetime
    end_at: datetime
    timezone_name: str
    display_label: str


class ReplyDraftSuggestion(BaseModel):
    """One suggested reply draft pre-filled with free Google Calendar slots."""

    model_config = ConfigDict(extra="forbid")

    label: str
    subject: str
    plain_body: str
    highlighted_phrases: list[str] = Field(default_factory=list)


class ReplyPrepBrief(BaseModel):
    """60-second Reply Prep Brief delivered on FOUNDER_REPLY."""

    model_config = ConfigDict(extra="forbid")

    thread_id: str
    lead_id: str
    startup_id: str
    company_name: str
    founder_name: str
    founder_email: str
    gmail_thread_id: str
    reply_snippet: str
    sentiment: ReplySentiment = ReplySentiment.POSITIVE
    company_summary: str
    latest_news_or_funding: str
    founder_context: str
    likely_questions: list[str] = Field(default_factory=list, max_length=3)
    free_slots: list[CalendarSlot] = Field(default_factory=list)
    suggested_replies: list[ReplyDraftSuggestion] = Field(default_factory=list, max_length=2)


class SocialFallbackDM(BaseModel):
    """Ready-to-paste 2-line LinkedIn/X DM card for safe 1-tap human send."""

    model_config = ConfigDict(extra="forbid")

    thread_id: str
    lead_id: str
    company_name: str
    contact_name: str
    platform: Literal["linkedin", "x"]
    profile_url: str
    secondary_platform: Literal["linkedin", "x"] | None = None
    secondary_profile_url: str | None = None
    dm_text: str


class InboxWatcherRunSummary(BaseModel):
    """Telemetry summary returned by one poll pass of GmailInboxWatcherService."""

    model_config = ConfigDict(extra="forbid")

    threads_polled: int = 0
    history_syncs: int = 0
    founder_replies: int = 0
    manual_takeovers: int = 0
    ooo_paused: int = 0
    bounces_detected: int = 0
    bounces_recovered: int = 0
    ooo_resumed: int = 0
    social_fallbacks_sent: int = 0
    errors: int = 0


def _resolve_tz(timezone_name: str) -> ZoneInfo:
    try:
        return ZoneInfo((timezone_name or "UTC").strip() or "UTC")
    except ZoneInfoNotFoundError:
        return ZoneInfo("UTC")


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def extract_email_address_and_name(raw_header: str) -> tuple[str, str]:
    """Parse an RFC 2822 address header into `(lowercase_email, display_name)`."""
    name, addr = parseaddr(raw_header or "")
    cleaned_addr = addr.strip().lower()
    if not cleaned_addr and raw_header:
        match = _EMAIL_EXTRACT_RE.search(raw_header)
        if match:
            cleaned_addr = match.group(0).lower()
    return cleaned_addr, name.strip()


def extract_recipient_emails(raw_header: str) -> list[str]:
    """Extract normalized lowercase email addresses from To/Cc headers."""
    if not raw_header or not raw_header.strip():
        return []
    emails: list[str] = []
    seen: set[str] = set()
    for _name, addr in getaddresses([raw_header]):
        cleaned = addr.strip().lower()
        if cleaned and "@" in cleaned and cleaned not in seen:
            seen.add(cleaned)
            emails.append(cleaned)
    return emails


def _header_ci(headers: dict[str, str], name: str) -> str:
    lowered = name.lower()
    for key, val in headers.items():
        if key.lower() == lowered:
            return val.strip()
    return ""


def is_bounce_message(msg: InboxMessageSnapshot) -> tuple[bool, list[str], str]:
    """Detect delivery failure / DSN bounce messages and extract failed recipient emails."""
    sender_email = msg.sender_email.strip().lower()
    local_part = sender_email.split("@", 1)[0] if "@" in sender_email else ""
    content_type = _header_ci(msg.headers, "Content-Type").lower()
    failed_hdr = _header_ci(msg.headers, "X-Failed-Recipients")
    return_path = _header_ci(msg.headers, "Return-Path").strip().lower()

    failed_emails: list[str] = []
    seen: set[str] = set()
    for candidate in [*msg.dsn_failed_recipients, *extract_recipient_emails(failed_hdr)]:
        norm = candidate.strip().lower()
        if norm and "@" in norm and norm not in seen:
            seen.add(norm)
            failed_emails.append(norm)

    is_daemon_sender = any(
        local_part == token or local_part.startswith(f"{token}+") for token in _BOUNCE_LOCAL_PARTS
    )
    is_dsn_report = "multipart/report" in content_type and "delivery-status" in content_type
    has_null_return_path_bounce = return_path in {"<>", ""} and bool(failed_emails)
    subject_match = bool(_BOUNCE_SUBJECT_RE.search(msg.subject))
    body_text = f"{msg.snippet}\n{msg.plain_body}"
    body_match = bool(_BOUNCE_BODY_RE.search(body_text))

    if is_dsn_report or failed_emails:
        if not failed_emails:
            for found in _EMAIL_EXTRACT_RE.findall(body_text):
                norm = found.lower()
                if norm != sender_email and norm not in seen:
                    seen.add(norm)
                    failed_emails.append(norm)
        reason = "dsn_delivery_status" if is_dsn_report else "x_failed_recipients"
        return True, failed_emails, reason

    if is_daemon_sender and (subject_match or body_match or not sender_email.endswith("noreply")):
        for found in _EMAIL_EXTRACT_RE.findall(body_text):
            norm = found.lower()
            if norm != sender_email and norm not in seen:
                seen.add(norm)
                failed_emails.append(norm)
        return True, failed_emails, "mailer_daemon_bounce"

    if has_null_return_path_bounce or (subject_match and body_match):
        for found in _EMAIL_EXTRACT_RE.findall(body_text):
            norm = found.lower()
            if norm != sender_email and norm not in seen:
                seen.add(norm)
                failed_emails.append(norm)
        return True, failed_emails, "dsn_subject_body_match"

    return False, [], ""


def is_ooo_auto_reply(msg: InboxMessageSnapshot) -> tuple[bool, str]:
    """Detect Out-of-Office auto-replies via RFC 3834 headers and OOO phrase signals."""
    auto_submitted = _header_ci(msg.headers, "Auto-Submitted").lower()
    x_auto_suppress = _header_ci(msg.headers, "X-Auto-Response-Suppress").lower()
    precedence = _header_ci(msg.headers, "Precedence").lower()
    x_autoreply = _header_ci(msg.headers, "X-Autoreply").lower()
    x_autorespond = _header_ci(msg.headers, "X-Autorespond").lower()

    if auto_submitted in {"auto-replied", "auto-generated", "auto-notified"}:
        return True, f"header:auto-submitted={auto_submitted}"
    if x_auto_suppress:
        return True, "header:x-auto-response-suppress"
    if x_autoreply in {"yes", "true", "1"} or x_autorespond in {"yes", "true", "1"}:
        return True, "header:x-autoreply"
    if precedence == "auto_reply":
        return True, "header:precedence=auto_reply"

    text = f"{msg.subject}\n{msg.snippet}\n{msg.plain_body}"
    if precedence in {"bulk", "junk"} and (
        _OOO_SUBJECT_RE.search(text) or _OOO_BODY_RE.search(text)
    ):
        return True, f"header:precedence={precedence}_with_ooo_text"

    if _OOO_SUBJECT_RE.search(msg.subject):
        return True, "subject:ooo_phrase"
    if _OOO_BODY_RE.search(f"{msg.snippet}\n{msg.plain_body}"):
        return True, "body:ooo_phrase"

    return False, ""


def _safe_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _roll_year_forward(month: int, day: int, ref_date: date) -> date | None:
    candidate = _safe_date(ref_date.year, month, day)
    if candidate is None:
        # Handle Feb 29 rolling to next leap year if ever encountered.
        candidate = _safe_date(ref_date.year + 1, month, day)
        return candidate
    if candidate < (ref_date - timedelta(days=1)):
        rolled = _safe_date(ref_date.year + 1, month, day)
        if rolled is not None:
            return rolled
    return candidate


def _resolve_numeric_date(a: int, b: int, raw_year: str | None, ref_date: date) -> date | None:
    year: int | None = None
    if raw_year:
        y = int(raw_year)
        year = y + 2000 if y < 100 else y

    # Disambiguate MM/DD vs DD/MM cleanly.
    if a > 12 and 1 <= b <= 12:
        day, month = a, b
    elif (b > 12 and 1 <= a <= 12) or (1 <= a <= 12 and 1 <= b <= 31):
        month, day = a, b
    else:
        return None

    if year is not None:
        return _safe_date(year, month, day)
    return _roll_year_forward(month, day, ref_date)


def _to_return_datetime(resolved_date: date, tz: ZoneInfo) -> datetime:
    # Normalize to 09:00 in the workspace's local timezone converted to UTC so
    # `return_date + 1 day` lands cleanly in business hours rather than midnight.
    local_dt = datetime.combine(resolved_date, time(hour=9, minute=0), tzinfo=tz)
    return local_dt.astimezone(UTC)


def _strip_quoted_reply_sections(text: str) -> str:
    """Drop quoted original message threads so attribution dates don't pollute OOO parsing."""
    kept: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if _QUOTED_ATTRIBUTION_RE.match(stripped) or _ORIGINAL_MSG_RE.match(stripped):
            break
        if stripped.startswith(">"):
            continue
        kept.append(line)
    return "\n".join(kept).strip()


def extract_ooo_return_date(
    text: str,
    *,
    reference_dt: datetime,
    timezone_name: str = "UTC",
) -> datetime | None:
    """Extract a recipient's OOO return date from email text, handling year rollover & ranges."""
    cleaned_raw = sanitize_plain_body(text or "")
    if not cleaned_raw:
        return None
    cleaned = _strip_quoted_reply_sections(cleaned_raw) or cleaned_raw

    tz = _resolve_tz(timezone_name)
    ref_utc = _ensure_utc(reference_dt)
    ref_local_date = ref_utc.astimezone(tz).date()

    if re.search(r"\b(?:back|returning|until|through|thru)\s+tomorrow\b", cleaned, re.IGNORECASE):
        return _to_return_datetime(ref_local_date + timedelta(days=1), tz)

    candidates: list[tuple[int, int, date]] = []
    month_range_spans: list[tuple[int, int]] = []

    def _add_candidate(start_idx: int, parsed: date | None, *, bonus: int = 0) -> None:
        if parsed is None:
            return
        prefix = cleaned[max(0, start_idx - 40) : start_idx]
        score = (1 if _RETURN_CUE_RE.search(prefix) else 0) + bonus
        # For ranges like "from Dec 10 to Dec 17", the later match with a cue wins.
        candidates.append((score, start_idx, parsed))

    for match in _ISO_DATE_RE.finditer(cleaned):
        d = _safe_date(int(match.group("year")), int(match.group("month")), int(match.group("day")))
        _add_candidate(match.start(), d)

    for match in _MONTH_DAY_RANGE_RE.finditer(cleaned):
        month_range_spans.append((match.start(), match.end()))
        month = _MONTH_MAP[match.group("month").lower()]
        end_day = int(match.group("end_day"))
        raw_year = match.group("year")
        if raw_year:
            d = _safe_date(int(raw_year), month, end_day)
        else:
            d = _roll_year_forward(month, end_day, ref_local_date)
        _add_candidate(match.end(), d, bonus=1)

    for match in _MONTH_DAY_RE.finditer(cleaned):
        if any(s <= match.start() < e for s, e in month_range_spans):
            continue
        month = _MONTH_MAP[match.group("month").lower()]
        day = int(match.group("day"))
        raw_year = match.group("year")
        if raw_year:
            d = _safe_date(int(raw_year), month, day)
        else:
            d = _roll_year_forward(month, day, ref_local_date)
        _add_candidate(match.start(), d)

    for match in _DAY_MONTH_RE.finditer(cleaned):
        if any(s <= match.start() < e for s, e in month_range_spans):
            continue
        month = _MONTH_MAP[match.group("month").lower()]
        day = int(match.group("day"))
        raw_year = match.group("year")
        if raw_year:
            d = _safe_date(int(raw_year), month, day)
        else:
            d = _roll_year_forward(month, day, ref_local_date)
        _add_candidate(match.start(), d)

    for match in _NUMERIC_DATE_RE.finditer(cleaned):
        # Avoid matching inside an already-matched ISO date (2026-12-14) or month range (Dec 10-17).
        if match.start() >= 2 and cleaned[match.start() - 1] in {"-", "/"}:
            continue
        if any(s <= match.start() < e for s, e in month_range_spans):
            continue
        # Avoid false positives like "9-5" or "1-2 weeks" when hyphenated without a year.
        if match.group("sep") == "-" and not match.group("year"):
            continue
        d = _resolve_numeric_date(
            int(match.group("a")),
            int(match.group("b")),
            match.group("year"),
            ref_local_date,
        )
        _add_candidate(match.start(), d)

    if candidates:
        # Prefer explicit return cues, then latest position in text (end of date range).
        candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return _to_return_datetime(candidates[0][2], tz)

    dur_match = _RELATIVE_DURATION_RE.search(cleaned)
    if dur_match:
        count = int(dur_match.group("count"))
        unit = dur_match.group("unit").lower()
        days = count * 7 if unit.startswith("week") else count
        return _to_return_datetime(ref_local_date + timedelta(days=days), tz)

    wk_candidates: list[tuple[int, int, date]] = []
    for wk_match in _WEEKDAY_RETURN_RE.finditer(cleaned):
        has_cue = bool(wk_match.group("cue") or wk_match.group("modifier"))
        if not has_cue:
            continue
        target_wd = _WEEKDAY_MAP[wk_match.group("weekday").lower()]
        modifier = (wk_match.group("modifier") or "").lower()
        delta = (target_wd - ref_local_date.weekday()) % 7
        if delta == 0:
            delta = 7
        elif modifier == "next" and delta <= 3:
            delta += 7
        cue_word = (wk_match.group("cue") or "").lower()
        score = (
            2
            if cue_word
            in {"back", "returning", "return", "until", "through", "thru", "resume", "available"}
            else 1
        )
        wk_candidates.append((score, wk_match.start(), ref_local_date + timedelta(days=delta)))

    if wk_candidates:
        wk_candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return _to_return_datetime(wk_candidates[0][2], tz)

    return None


def compute_ooo_followup_at(return_date: datetime, *, offset_days: int = 1) -> datetime:
    """Schedule follow-up resumption at `return_date + offset_days` (default +1 day)."""
    return _ensure_utc(return_date) + timedelta(days=max(1, offset_days))


def is_known_sent_message(
    msg: InboxMessageSnapshot,
    *,
    known_sent_message_ids: set[str],
    known_sent_rfc_ids: set[str],
) -> bool:
    """Return True if a Gmail message belongs to our SentEmail ledger."""
    if msg.gmail_message_id in known_sent_message_ids:
        return True
    if msg.rfc_message_id:
        try:
            normalized = normalize_rfc_message_id(msg.rfc_message_id)
        except ValueError:
            normalized = msg.rfc_message_id.strip()
        if normalized in known_sent_rfc_ids or msg.rfc_message_id.strip() in known_sent_rfc_ids:
            return True
    return False


def classify_inbox_message_deterministic(
    msg: InboxMessageSnapshot,
    *,
    user_gmail_address: str,
    known_sent_message_ids: set[str],
    known_sent_rfc_ids: set[str],
    reference_dt: datetime | None = None,
    timezone_name: str = "UTC",
) -> InboxClassificationResult | None:
    """Run deterministic 4-case classification; returns None only if ambiguous for LLM."""
    user_addr = user_gmail_address.strip().lower()
    bounced, failed_emails, bounce_reason = is_bounce_message(msg)
    if bounced:
        filtered_failed = [e for e in failed_emails if e != user_addr]
        return InboxClassificationResult(
            case=InboxEventCase.BOUNCED,
            reason=bounce_reason,
            failed_emails=filtered_failed,
            confidence=0.99,
            used_llm=False,
        )

    sender = msg.sender_email.strip().lower()
    if (
        user_addr
        and sender == user_addr
        and not is_known_sent_message(
            msg,
            known_sent_message_ids=known_sent_message_ids,
            known_sent_rfc_ids=known_sent_rfc_ids,
        )
    ):
        return InboxClassificationResult(
            case=InboxEventCase.USER_MANUAL_REPLY,
            reason="sender_matches_user_not_in_sent_ledger",
            confidence=1.0,
            used_llm=False,
        )

    ooo, ooo_reason = is_ooo_auto_reply(msg)
    if ooo:
        ref = msg.internal_date or reference_dt or datetime.now(UTC)
        return_dt = extract_ooo_return_date(
            f"{msg.subject}\n{msg.plain_body or msg.snippet}",
            reference_dt=ref,
            timezone_name=timezone_name,
        )
        return InboxClassificationResult(
            case=InboxEventCase.OOO_PAUSED,
            reason=ooo_reason,
            ooo_return_date=return_dt,
            confidence=0.97,
            used_llm=False,
        )

    # If the message is from an external non-system sender with real reply content,
    # it is a candidate founder reply (unless short/ambiguous where LLM can double-check OOO).
    body_text = (msg.plain_body or msg.snippet or "").strip()
    if sender and sender != user_addr and len(body_text) > 0:
        return None
    return InboxClassificationResult(
        case=InboxEventCase.FOUNDER_REPLY,
        reason="external_sender_reply",
        confidence=0.9,
        used_llm=False,
    )


def compute_free_calendar_slots(
    busy_intervals: Sequence[tuple[datetime, datetime]],
    *,
    now: datetime,
    timezone_name: str = "UTC",
    slot_count: int = 3,
    lookahead_days: int = 5,
    slot_minutes: int = 30,
) -> list[CalendarSlot]:
    """Find open business-hour 30-min slots avoiding Google Calendar busy intervals."""
    tz = _resolve_tz(timezone_name)
    anchor_utc = _ensure_utc(now) + timedelta(hours=2)
    normalized_busy = [
        (_ensure_utc(start), _ensure_utc(end)) for start, end in busy_intervals if end > start
    ]

    slots: list[CalendarSlot] = []
    start_date = anchor_utc.astimezone(tz).date()
    candidate_hours = (10, 14, 16, 11, 15)

    for day_offset in range(lookahead_days + 3):
        if len(slots) >= slot_count:
            break
        day = start_date + timedelta(days=day_offset)
        if day.weekday() >= 5:  # Skip Saturday/Sunday
            continue
        for hour in candidate_hours:
            if len(slots) >= slot_count:
                break
            local_start = datetime.combine(day, time(hour=hour, minute=0), tzinfo=tz)
            local_end = local_start + timedelta(minutes=slot_minutes)
            utc_start = local_start.astimezone(UTC)
            utc_end = local_end.astimezone(UTC)
            if utc_start < anchor_utc:
                continue
            overlaps = any(
                utc_start < busy_end and utc_end > busy_start
                for busy_start, busy_end in normalized_busy
            )
            if overlaps:
                continue
            tz_abbr = local_start.tzname() or timezone_name
            label = f"{local_start.strftime('%a %b %d, %I:%M %p').replace(' 0', ' ')} {tz_abbr}"
            slots.append(
                CalendarSlot(
                    start_at=utc_start,
                    end_at=utc_end,
                    timezone_name=timezone_name,
                    display_label=label,
                )
            )
    return slots


def normalize_linkedin_profile_url(url: str | None) -> str | None:
    """Normalize a LinkedIn profile URL if valid."""
    if not url or not url.strip():
        return None
    cleaned = url.strip()
    if not cleaned.startswith(("http://", "https://")):
        cleaned = f"https://{cleaned.lstrip('/')}"
    if "linkedin.com/" not in cleaned.lower():
        return None
    return cleaned


def normalize_x_profile_url(handle_or_url: str | None) -> str | None:
    """Convert an X/Twitter handle (`@alice`) or URL into a canonical `https://x.com/...` URL."""
    if not handle_or_url or not handle_or_url.strip():
        return None
    raw = handle_or_url.strip()
    if raw.startswith(("http://", "https://")):
        if "x.com/" in raw.lower() or "twitter.com/" in raw.lower():
            return raw
        return None
    handle = raw.lstrip("@").strip("/")
    if not handle or " " in handle:
        return None
    return f"https://x.com/{handle}"


def build_reply_prep_card(
    brief: ReplyPrepBrief,
    *,
    channel: ChannelType,
    chat_id: str,
    thread_id: str | None = None,
    external_team_id: str | None = None,
) -> OutboundCard:
    """Build a channel-agnostic 60-Second Reply Prep Brief card with 2 one-tap reply drafts."""
    lines: list[str] = [
        f'Reply Snippet: "{brief.reply_snippet.strip()}"',
        f"Sentiment: {brief.sentiment.value}",
        "",
        "60-Second Reply Prep Brief:",
        f"- Company: {brief.company_summary}",
        f"- Funding / News: {brief.latest_news_or_funding}",
        f"- Founder Context: {brief.founder_context}",
    ]
    if brief.likely_questions:
        lines.append("")
        lines.append("3 Likely Questions:")
        for idx, q in enumerate(brief.likely_questions[:3], start=1):
            lines.append(f"{idx}. {q}")

    if brief.free_slots:
        lines.append("")
        lines.append(
            "Free Calendar Slots: "
            + " | ".join(slot.display_label for slot in brief.free_slots[:3])
        )

    buttons: list[CardActionButton] = []
    for idx, suggestion in enumerate(brief.suggested_replies[:2], start=1):
        lines.append("")
        lines.append(f"Suggested Reply #{idx} ({suggestion.label}):")
        lines.append(suggestion.plain_body)
        action_id = (
            ReplyBriefActionId.SEND_REPLY_1.value
            if idx == 1
            else ReplyBriefActionId.SEND_REPLY_2.value
        )
        buttons.append(
            CardActionButton(
                action_id=action_id,
                label=f"Send Reply #{idx}",
                value=f"{brief.thread_id}:{idx}",
                style="primary" if idx == 1 else "default",
            )
        )

    highlights = [
        brief.company_name,
        brief.sentiment.value,
        *(slot.display_label for slot in brief.free_slots[:3]),
    ]
    return OutboundCard(
        card_id=f"reply_brief_{brief.thread_id}",
        channel=channel,
        chat_id=chat_id,
        thread_id=thread_id,
        external_team_id=external_team_id,
        title=f"Reply from {brief.founder_name} ({brief.company_name})"[:150],
        body="\n".join(lines),
        highlighted_phrases=[h for h in highlights if h],
        footer=(
            f"From: {brief.founder_email} | Thread: {brief.gmail_thread_id} | Follow-ups stopped"
        ),
        buttons=buttons,
        metadata={
            "thread_id": brief.thread_id,
            "lead_id": brief.lead_id,
            "sentiment": brief.sentiment.value,
        },
    )


def build_social_fallback_card(
    dm: SocialFallbackDM,
    *,
    channel: ChannelType,
    chat_id: str,
    thread_id: str | None = None,
    external_team_id: str | None = None,
) -> OutboundCard:
    """Build a 2-line Manual-Send Social Fallback card with direct 1-tap profile link."""
    primary_label = "Open LinkedIn" if dm.platform == "linkedin" else "Open X"
    buttons = [
        CardActionButton(
            action_id="social_open_primary",
            label=primary_label,
            value=dm.thread_id,
            url=dm.profile_url,
            style="primary",
        )
    ]
    if dm.secondary_platform and dm.secondary_profile_url:
        sec_label = "Open LinkedIn" if dm.secondary_platform == "linkedin" else "Open X"
        buttons.append(
            CardActionButton(
                action_id="social_open_secondary",
                label=sec_label,
                value=dm.thread_id,
                url=dm.secondary_profile_url,
                style="default",
            )
        )

    footer_parts = ["Manual 1-tap send (zero bot risk)", f"Profile: {dm.profile_url}"]
    if dm.secondary_profile_url:
        footer_parts.append(f"Alt: {dm.secondary_profile_url}")

    return OutboundCard(
        card_id=f"social_fallback_{dm.thread_id}",
        channel=channel,
        chat_id=chat_id,
        thread_id=thread_id,
        external_team_id=external_team_id,
        title=f"Social Fallback DM: {dm.contact_name} ({dm.company_name})"[:150],
        body=dm.dm_text,
        highlighted_phrases=[dm.contact_name, dm.company_name],
        footer=" | ".join(footer_parts)[:500],
        buttons=buttons,
        metadata={
            "thread_id": dm.thread_id,
            "lead_id": dm.lead_id,
            "platform": dm.platform,
            "profile_url": dm.profile_url,
        },
    )


def build_bounce_no_replacement_card(
    *,
    thread_id: str,
    lead_id: str,
    company_name: str,
    bounced_email: str,
    channel: ChannelType,
    chat_id: str,
    thread_ts: str | None = None,
    external_team_id: str | None = None,
) -> OutboundCard:
    """Inform the user when an email bounced and no verified secondary contact was found."""
    return OutboundCard(
        card_id=f"bounce_alert_{thread_id}",
        channel=channel,
        chat_id=chat_id,
        thread_id=thread_ts,
        external_team_id=external_team_id,
        title=f"Bounce Alert: {company_name}"[:150],
        body=(
            f"Delivery to {bounced_email} at {company_name} bounced. "
            "The address has been marked globally invalid and automated follow-ups were "
            "stopped.\n\nNo verified co-founder or secondary lead was found yet."
        ),
        highlighted_phrases=[bounced_email, company_name],
        footer="Bounce protection active",
        metadata={"thread_id": thread_id, "lead_id": lead_id, "bounced_email": bounced_email},
    )
