"""Pure domain contracts, role routing, exclusions, cosine ranking, and timezone math."""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.domain.crawler import InvalidSourceURLError, normalize_source_url
from app.domain.enums import (
    EmployeeBand,
    LeadStatus,
    RuleCategory,
    SeniorityLevel,
    VerificationStatus,
    WorkspaceMode,
)
from app.domain.memory import UserProfileSchema

_GENERIC_COMPANY_LOCAL_PARTS = frozenset(
    {
        "careers",
        "career",
        "contact",
        "founder",
        "founders",
        "growth",
        "hello",
        "hi",
        "hiring",
        "info",
        "jobs",
        "partners",
        "partnerships",
        "press",
        "recruit",
        "recruiting",
        "sales",
        "support",
        "talent",
        "team",
    }
)

_EXCLUSION_STOPWORDS = frozenset(
    {
        "and",
        "any",
        "avoid",
        "companies",
        "company",
        "do",
        "dont",
        "don't",
        "exclude",
        "excluding",
        "industries",
        "industry",
        "mention",
        "never",
        "no",
        "not",
        "or",
        "outreach",
        "please",
        "skip",
        "startups",
        "startup",
        "to",
    }
)

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")


class DiscoverySignalSource(StrEnum):
    """Source feed or connector that surfaced a startup candidate."""

    EXA_SEARCH = "exa_search"
    EXA_MONITOR = "exa_monitor"
    YC_DIRECTORY = "yc_directory"
    PRODUCT_HUNT = "product_hunt"
    FUNDING_FEED = "funding_feed"
    MANUAL = "manual"


def normalize_startup_domain(raw_value: str) -> str:
    """Extract and SSRF-validate a canonical bare domain from a URL or domain string."""
    candidate = raw_value.strip()
    if not candidate:
        raise InvalidSourceURLError("Startup domain or URL must not be empty.")
    if "://" not in candidate:
        candidate = f"https://{candidate}"
    normalized_url = normalize_source_url(candidate)
    host = (urlparse(normalized_url).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if not host:
        raise InvalidSourceURLError("Startup URL has no hostname.")
    return host


def normalize_startup_website(raw_url: str) -> str:
    """Validate and canonicalize a startup's homepage/website URL."""
    candidate = raw_url.strip()
    if not candidate:
        raise InvalidSourceURLError("Startup website URL must not be empty.")
    if "://" not in candidate:
        candidate = f"https://{candidate}"
    return normalize_source_url(candidate)


def is_valid_email_syntax(email: str) -> bool:
    """Validate basic RFC-style email syntax without whitespace."""
    return bool(_EMAIL_RE.match(email.strip()))


def is_generic_company_email(email: str) -> bool:
    """Return True if the email uses a generic role/team inbox like jobs@ or founders@."""
    cleaned = email.strip().lower()
    if "@" not in cleaned:
        return False
    local_part = cleaned.split("@", 1)[0].split("+", 1)[0]
    return local_part in _GENERIC_COMPANY_LOCAL_PARTS


def infer_employee_band(
    *,
    employee_count: int | None = None,
    funding_stage: str | None = None,
) -> EmployeeBand:
    """Infer company-size band from headcount or funding stage."""
    if employee_count is not None:
        if employee_count <= 30:
            return EmployeeBand.BAND_1_30
        if employee_count <= 200:
            return EmployeeBand.BAND_31_200
        return EmployeeBand.BAND_200_PLUS

    stage = (funding_stage or "").strip().lower()
    if any(
        token in stage
        for token in ("series c", "series d", "series e", "growth", "late", "ipo", "public")
    ):
        return EmployeeBand.BAND_200_PLUS
    if any(token in stage for token in ("series a", "series b")):
        return EmployeeBand.BAND_31_200
    return EmployeeBand.BAND_1_30


def route_target_roles(
    employee_band: EmployeeBand | None,
    mode: WorkspaceMode = WorkspaceMode.JOB_HUNT,
) -> list[str]:
    """Map company size band & workspace mode to ordered target decision-maker roles."""
    band = employee_band or EmployeeBand.BAND_1_30
    if band == EmployeeBand.BAND_1_30:
        if mode == WorkspaceMode.PRODUCT_MARKETING:
            return ["Founder", "Co-Founder", "CEO", "CTO", "Head of Growth"]
        return ["Founder", "Co-Founder", "CEO", "CTO"]

    if band == EmployeeBand.BAND_31_200:
        if mode == WorkspaceMode.PRODUCT_MARKETING:
            return [
                "Head of Growth",
                "VP Marketing",
                "VP Engineering",
                "Head of Product",
                "Hiring Manager",
            ]
        return [
            "Hiring Manager",
            "VP Engineering",
            "Head of Engineering",
            "Head of Growth",
            "Engineering Manager",
        ]

    # BAND_200_PLUS
    if mode == WorkspaceMode.PRODUCT_MARKETING:
        return [
            "Team Lead",
            "Champion",
            "Director of Growth",
            "Product Lead",
            "Partnership Lead",
        ]
    return ["Team Lead", "Champion", "Engineering Manager", "Staff Engineer", "Alumni"]


def score_role_fit(
    role_title: str | None,
    *,
    employee_band: EmployeeBand | None,
    mode: WorkspaceMode,
    is_generic: bool = False,
) -> float:
    """Score how well a contact's role matches the company-size role router (higher is better)."""
    if is_generic:
        return 0.05
    if not role_title or not role_title.strip():
        return 0.2
    lowered = role_title.strip().lower()
    target_roles = route_target_roles(employee_band, mode)
    total = len(target_roles)
    for idx, target in enumerate(target_roles):
        target_low = target.lower()
        if target_low in lowered or any(
            word in lowered for word in target_low.split() if len(word) >= 3
        ):
            return round(1.0 - (idx / max(total, 1)) * 0.4, 4)
    return 0.25


class SynthesizedQuery(BaseModel):
    """Single narrow link-driven search query generated from Layer 1 + Layer 2."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=5, max_length=300)
    rationale: str = Field(default="", max_length=300)
    target_signals: list[str] = Field(default_factory=list, max_length=8)
    mode: WorkspaceMode


class SynthesizedQueryBatch(BaseModel):
    """Validated batch of 1-5 narrow discovery queries."""

    model_config = ConfigDict(extra="forbid")

    queries: list[SynthesizedQuery] = Field(default_factory=list, max_length=5)


class DiscoveredStartupCandidate(BaseModel):
    """Normalized startup payload produced by any discovery connector or webhook."""

    model_config = ConfigDict(extra="forbid")

    domain: str = Field(min_length=3, max_length=255)
    company_name: str = Field(min_length=1, max_length=200)
    website_url: str = Field(min_length=1, max_length=500)
    description: str | None = Field(default=None, max_length=4000)
    funding_summary: str | None = Field(default=None, max_length=1000)
    funding_stage: str | None = Field(default=None, max_length=64)
    employee_count: int | None = Field(default=None, ge=1)
    employee_band: EmployeeBand | None = None
    location: str | None = Field(default=None, max_length=200)
    industry: str | None = Field(default=None, max_length=200)
    required_seniority: SeniorityLevel | None = None
    min_years_experience: float | None = Field(default=None, ge=0.0, le=50.0)
    target_roles: list[str] = Field(default_factory=list)
    remote_ok: bool | None = None
    signal_source: DiscoverySignalSource = DiscoverySignalSource.EXA_SEARCH
    signal_url: str | None = Field(default=None, max_length=500)
    published_at: datetime | None = None
    raw_metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("domain")
    @classmethod
    def _validate_domain(cls, value: str) -> str:
        return normalize_startup_domain(value)

    @field_validator("website_url")
    @classmethod
    def _validate_website(cls, value: str) -> str:
        return normalize_startup_website(value)

    def resolved_employee_band(self) -> EmployeeBand:
        """Return explicit employee_band or infer one from headcount / funding stage."""
        if self.employee_band is not None:
            return self.employee_band
        return infer_employee_band(
            employee_count=self.employee_count,
            funding_stage=self.funding_stage,
        )

    def startup_text_for_embedding(self) -> str:
        """Build clean composite text for embedding & lexical similarity matching."""
        parts = [
            self.company_name,
            self.domain,
            self.description or "",
            self.funding_summary or "",
            self.funding_stage or "",
            self.industry or "",
            self.location or "",
            " ".join(self.target_roles),
            self.required_seniority.value if self.required_seniority else "",
        ]
        return " | ".join(part.strip() for part in parts if part and part.strip())


class ContactCandidate(BaseModel):
    """Enriched contact returned by a waterfall provider with mandatory source transparency."""

    model_config = ConfigDict(extra="forbid")

    full_name: str = Field(min_length=1, max_length=200)
    role_title: str | None = Field(default=None, max_length=160)
    contact_email: str = Field(min_length=3, max_length=320)
    email_source: str = Field(min_length=1, max_length=500)
    provider_name: str = Field(min_length=1, max_length=64)
    verification_status: VerificationStatus = VerificationStatus.UNVERIFIED
    is_generic_company_email: bool = False
    linkedin_url: str | None = Field(default=None, max_length=500)
    x_handle: str | None = Field(default=None, max_length=100)

    @field_validator("contact_email")
    @classmethod
    def _normalize_email(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if not is_valid_email_syntax(cleaned):
            raise ValueError(f"Invalid contact email address: {value}")
        return cleaned

    @field_validator("email_source")
    @classmethod
    def _validate_email_source(cls, value: str) -> str:
        return normalize_source_url(value)


class EmailVerificationResult(BaseModel):
    """Deliverability verification result for a candidate contact email."""

    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    status: VerificationStatus
    provider: str = Field(min_length=1, max_length=64)
    is_deliverable: bool = False
    reason: str | None = Field(default=None, max_length=300)


class ContactResolutionOutcome(BaseModel):
    """Outcome of running the verified-only contact waterfall for a startup."""

    model_config = ConfigDict(extra="forbid")

    resolved: bool
    contact: ContactCandidate | None = None
    providers_tried: list[str] = Field(default_factory=list)
    rejections: list[str] = Field(default_factory=list)
    retry_until: datetime | None = None


def cosine_similarity(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    """Compute cosine similarity between two dense float vectors."""
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(float(a) * float(b) for a, b in zip(vec_a, vec_b, strict=True))
    norm_a = math.sqrt(sum(float(a) * float(a) for a in vec_a))
    norm_b = math.sqrt(sum(float(b) * float(b) for b in vec_b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def lexical_similarity(query_terms: Sequence[str], target_text: str) -> float:
    """Compute bounded [0.0, 1.0] lexical overlap score when vector embeddings are absent."""
    haystack = target_text.lower()
    if not haystack.strip():
        return 0.0
    tokens: list[str] = []
    seen: set[str] = set()
    for term in query_terms:
        for tok in re.findall(r"[a-z0-9]{2,}", term.lower()):
            if tok not in seen:
                seen.add(tok)
                tokens.append(tok)
    if not tokens:
        return 0.0
    hits = sum(
        1 for tok in tokens if re.search(rf"\b{re.escape(tok)}\b", haystack) or tok in haystack
    )
    return round(hits / len(tokens), 4)


def _parse_exclusion_terms(raw_rule: str | None) -> list[str]:
    if not raw_rule or not raw_rule.strip():
        return []
    parts = re.split(r"[,;/\n]+|\band\b|\bor\b", raw_rule, flags=re.IGNORECASE)
    terms: list[str] = []
    for part in parts:
        cleaned = re.sub(r"[^A-Za-z0-9.\- ]+", " ", part).strip().lower()
        words = [w for w in cleaned.split() if w and w not in _EXCLUSION_STOPWORDS]
        if not words:
            continue
        phrase = " ".join(words)
        if len(phrase) >= 2:
            terms.append(phrase)
    return terms


def matches_hard_exclusions(
    *,
    company_name: str,
    domain: str,
    description: str | None = None,
    industry: str | None = None,
    profile: UserProfileSchema,
    extra_exclusions_rule: str | None = None,
) -> tuple[bool, str | None]:
    """Return (is_excluded, reason) if a startup violates Layer 1 hard exclusions."""
    company_low = company_name.strip().lower()
    domain_low = domain.strip().lower()
    industry_low = (industry or "").strip().lower()
    haystack = " ".join(
        p for p in (company_low, domain_low, industry_low, (description or "").lower()) if p
    )

    for excluded_co in profile.excluded_companies:
        term = excluded_co.strip().lower()
        if not term:
            continue
        if term in (company_low, domain_low) or (
            len(term) >= 3 and (term in company_low or term in domain_low)
        ):
            return True, f"excluded_company:{excluded_co.strip()}"

    for excluded_ind in profile.excluded_industries:
        term = excluded_ind.strip().lower()
        if term and (term in industry_low or re.search(rf"\b{re.escape(term)}\b", haystack)):
            return True, f"excluded_industry:{excluded_ind.strip()}"

    rule_sources = [
        profile.writing_rules.get(RuleCategory.EXCLUSIONS),
        extra_exclusions_rule,
    ]
    for raw_rule in rule_sources:
        for term in _parse_exclusion_terms(raw_rule):
            if " " in term:
                if term in haystack:
                    return True, f"exclusion_rule:{term}"
            elif re.search(rf"\b{re.escape(term)}\b", haystack):
                return True, f"exclusion_rule:{term}"

    return False, None


class RankedStartupMatch(BaseModel):
    """Ranked startup candidate paired with similarity score, match reason, and lead outcome."""

    model_config = ConfigDict(extra="forbid")

    lead_id: str | None = None
    startup_id: str
    domain: str
    company_name: str
    similarity_score: float
    match_reason: str
    contact_id: str | None = None
    contact_email: str | None = None
    email_source: str | None = None
    status: LeadStatus


class MorningDropUserSummary(BaseModel):
    """Per-workspace execution summary emitted by a Morning Drop pass."""

    model_config = ConfigDict(extra="forbid")

    user_id: str
    workspace_id: str
    local_date: str
    skipped_reason: str | None = None
    leads_created_draft_ready: int = 0
    leads_retrying_contact: int = 0
    leads_skipped_saturation: int = 0
    leads_skipped_exclusions: int = 0
    leads_skipped_eligibility: int = 0
    leads_skipped_low_fit: int = 0
    leads_promoted_from_retry: int = 0
    leads_expired_retry: int = 0
    matches: list[RankedStartupMatch] = Field(default_factory=list)


class MorningDropRunSummary(BaseModel):
    """Aggregate summary across all active workspaces for one Morning Drop cron pass."""

    model_config = ConfigDict(extra="forbid")

    workspaces_checked: int = 0
    workspaces_dropped: int = 0
    workspaces_skipped_window: int = 0
    workspaces_skipped_already_dropped: int = 0
    total_draft_ready: int = 0
    total_retrying_contact: int = 0
    total_promoted_from_retry: int = 0
    total_expired_retry: int = 0
    total_skipped_saturation: int = 0
    errors: int = 0
    per_workspace: list[MorningDropUserSummary] = Field(default_factory=list)


def resolve_zoneinfo(timezone_name: str) -> ZoneInfo:
    """Resolve an IANA timezone name, falling back safely to UTC when invalid."""
    try:
        return ZoneInfo(timezone_name.strip() or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def is_within_morning_drop_window(
    timezone_name: str,
    now_utc: datetime,
    *,
    target_hour: int = 8,
    window_minutes: int = 60,
) -> tuple[bool, str]:
    """Return (is_due, local_YYYY_MM_DD) checking whether local time is in the morning window."""
    aware_utc = now_utc.replace(tzinfo=UTC) if now_utc.tzinfo is None else now_utc.astimezone(UTC)
    tz = resolve_zoneinfo(timezone_name)
    local_dt = aware_utc.astimezone(tz)
    local_date = local_dt.date().isoformat()

    minutes_since_midnight = local_dt.hour * 60 + local_dt.minute
    start_minute = target_hour * 60
    end_minute = start_minute + window_minutes

    if end_minute <= 1440:
        in_window = start_minute <= minutes_since_midnight < end_minute
    else:
        wrapped_end = end_minute - 1440
        in_window = minutes_since_midnight >= start_minute or minutes_since_midnight < wrapped_end
        if minutes_since_midnight < wrapped_end:
            local_date = (local_dt.date() - timedelta(days=1)).isoformat()

    return in_window, local_date


def local_day_start_utc(timezone_name: str, now_utc: datetime) -> datetime:
    """Return the UTC timestamp corresponding to 00:00 of the current local day."""
    aware_utc = now_utc.replace(tzinfo=UTC) if now_utc.tzinfo is None else now_utc.astimezone(UTC)
    tz = resolve_zoneinfo(timezone_name)
    local_dt = aware_utc.astimezone(tz)
    local_midnight = local_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    return local_midnight.astimezone(UTC)


SENIORITY_RANK: dict[SeniorityLevel, int] = {
    SeniorityLevel.INTERN: 0,
    SeniorityLevel.NEW_GRAD: 1,
    SeniorityLevel.EARLY_CAREER: 2,
    SeniorityLevel.MID: 3,
    SeniorityLevel.SENIOR: 4,
    SeniorityLevel.STAFF_PLUS: 5,
}

_YEARS_EXP_RE = re.compile(
    r"(?<!\d)(\d{1,2}(?:\.\d+)?)(?:\s*(?:-|\u2013|\u2014|\bto\b)\s*\d{1,2}(?:\.\d+)?)?\s*\+?\s*(?:years?|yrs?)\s+(?:of\s+)?"
    r"(?:relevant\s+|industry\s+|professional\s+|software\s+|engineering\s+|"
    r"product\s+|hands-on\s+|full-time\s+)?(?:experience|exp\b)",
    re.IGNORECASE,
)
_REQ_YEARS_RE = re.compile(
    r"(?:minimum|min|at least|requires?|requiring|seeking|looking for|with)\s+"
    r"(\d{1,2}(?:\.\d+)?)(?:\s*(?:-|\u2013|\u2014|\bto\b)\s*\d{1,2}(?:\.\d+)?)?\s*\+?\s*(?:years?|yrs?)(?:\s+(?:of\s+)?(?:experience|exp))?",
    re.IGNORECASE,
)
_ROLE_SPAN_RE = re.compile(
    r"\b(founding\s+engineer|software\s+engineer|backend\s+engineer|frontend\s+engineer|"
    r"full[- ]?stack\s+engineer|ml\s+engineer|machine\s+learning\s+engineer|"
    r"ai\s+engineer|systems\s+engineer|platform\s+engineer|data\s+engineer|"
    r"devops\s+engineer|infrastructure\s+engineer|product\s+engineer|"
    r"mobile\s+engineer|security\s+engineer|product\s+manager|product\s+designer|"
    r"growth\s+lead|sales\s+engineer)\b",
    re.IGNORECASE,
)
_LOCATION_ALIASES: dict[str, tuple[str, ...]] = {
    "sf": ("san francisco", "bay area", "sf", "silicon valley"),
    "san francisco": ("san francisco", "sf", "bay area"),
    "nyc": ("new york", "nyc", "manhattan", "brooklyn"),
    "new york": ("new york", "nyc"),
    "la": ("los angeles", "la"),
    "los angeles": ("los angeles", "la"),
    "uk": ("uk", "united kingdom", "london", "england"),
    "london": ("london", "uk", "united kingdom"),
    "eu": ("eu", "europe", "berlin", "paris", "amsterdam", "london", "dublin"),
    "europe": ("europe", "eu", "berlin", "paris", "amsterdam", "dublin"),
    "us": (
        "us",
        "usa",
        "united states",
        "san francisco",
        "new york",
        "austin",
        "seattle",
        "boston",
        "chicago",
        "los angeles",
    ),
    "usa": (
        "usa",
        "us",
        "united states",
        "san francisco",
        "new york",
        "austin",
        "seattle",
        "boston",
        "chicago",
        "los angeles",
    ),
    "united states": (
        "united states",
        "usa",
        "us",
        "san francisco",
        "new york",
        "austin",
        "seattle",
        "boston",
        "chicago",
        "los angeles",
    ),
    "remote": ("remote", "distributed", "anywhere", "work from anywhere"),
}


def seniority_from_years(years: float) -> SeniorityLevel:
    """Map numeric years of experience onto canonical SeniorityLevel."""
    if years <= 0.0:
        return SeniorityLevel.NEW_GRAD
    if years < 1.0:
        return SeniorityLevel.NEW_GRAD
    if years < 3.0:
        return SeniorityLevel.EARLY_CAREER
    if years < 5.0:
        return SeniorityLevel.MID
    if years < 8.0:
        return SeniorityLevel.SENIOR
    return SeniorityLevel.STAFF_PLUS


def infer_candidate_experience_from_text(
    text: str | None,
) -> tuple[float | None, SeniorityLevel | None]:
    """Deterministically infer years_of_experience and seniority_level from resume/bio text."""
    if not text or not text.strip():
        return None, None
    cleaned = text.strip()
    lowered = cleaned.lower()

    years_matches = [float(m.group(1)) for m in _YEARS_EXP_RE.finditer(cleaned)]
    years_matches.extend(float(m.group(1)) for m in _REQ_YEARS_RE.finditer(cleaned))
    bounded_years = [y for y in years_matches if 0.0 <= y <= 45.0]
    inferred_years = max(bounded_years) if bounded_years else None

    if inferred_years is None:
        # Approximate experience from explicit work-history year spans when present.
        year_ranges = re.findall(
            r"\b(20[0-2]\d|199\d)\s*(?:-|\u2013|\u2014|to)\s*(20[0-2]\d|present|current|now)\b",
            lowered,
        )
        if year_ranges:
            current_year = datetime.now(UTC).year
            starts: list[int] = []
            ends: list[int] = []
            for start_str, end_str in year_ranges:
                s_yr = int(start_str)
                e_yr = current_year if end_str in {"present", "current", "now"} else int(end_str)
                if 1990 <= s_yr <= e_yr <= current_year + 1:
                    starts.append(s_yr)
                    ends.append(e_yr)
            if starts and ends:
                span = float(max(ends) - min(starts))
                if 0.0 <= span <= 45.0:
                    inferred_years = span

    inferred_seniority: SeniorityLevel | None = None
    if re.search(
        r"\b(?:staff|principal|distinguished)\s+(?:software\s+|backend\s+|frontend\s+|ml\s+|"
        r"ai\s+|systems\s+|platform\s+|data\s+)?engineer\b|\bvp\s+(?:of\s+)?engineering\b",
        lowered,
    ):
        inferred_seniority = SeniorityLevel.STAFF_PLUS
    elif re.search(
        r"\b(?:senior|sr\.?)\s+(?:[a-z0-9+.#/-]+\s+){0,2}(?:engineer|developer|architect|scientist)\b",
        lowered,
    ):
        inferred_seniority = SeniorityLevel.SENIOR
    elif re.search(r"\b(?:new grad|recent graduate|entry[- ]level)\b", lowered):
        inferred_seniority = SeniorityLevel.NEW_GRAD
    elif re.search(r"\bintern(?:ship)?\b", lowered) and (
        inferred_years is None or inferred_years < 1.0
    ):
        inferred_seniority = SeniorityLevel.INTERN
    elif re.search(r"\b(?:early career|junior)\b", lowered):
        inferred_seniority = SeniorityLevel.EARLY_CAREER
    elif inferred_years is not None:
        inferred_seniority = seniority_from_years(inferred_years)

    return inferred_years, inferred_seniority


def parse_startup_hiring_requirements(
    *,
    title: str | None = None,
    description: str | None = None,
    location: str | None = None,
    raw_metadata: dict[str, Any] | None = None,
) -> tuple[SeniorityLevel | None, float | None, list[str], bool | None]:
    """Extract required_seniority, min_years_experience, target_roles, and remote_ok."""
    meta = raw_metadata if isinstance(raw_metadata, dict) else {}
    composite = " ".join(
        p.strip() for p in (title or "", description or "", location or "") if p and p.strip()
    )
    lowered = composite.lower()

    # 1. min_years_experience
    min_years: float | None = None
    raw_min = meta.get("min_years_experience")
    if isinstance(raw_min, int | float) and 0 <= float(raw_min) <= 40:
        min_years = float(raw_min)
    else:
        parsed_years: list[float] = []
        for pattern in (_REQ_YEARS_RE, _YEARS_EXP_RE):
            for match in pattern.finditer(composite):
                val = float(match.group(1))
                if 0.0 <= val <= 40.0:
                    parsed_years.append(val)
        if parsed_years:
            min_years = min(parsed_years)

    # 2. required_seniority
    req_seniority: SeniorityLevel | None = None
    raw_sen = meta.get("required_seniority")
    if isinstance(raw_sen, str) and raw_sen.strip():
        try:
            req_seniority = SeniorityLevel(raw_sen.strip().lower())
        except ValueError:
            req_seniority = None

    if req_seniority is None:
        if re.search(
            r"\b(?:staff\+?|principal|distinguished)\b(?:\s+(?:[a-z0-9+.#/-]+\s+){0,2}"
            r"(?:engineer|developer|architect|scientist))?|\b(?:vp|head)\s+of\s+engineering\b",
            lowered,
        ):
            req_seniority = SeniorityLevel.STAFF_PLUS
        elif re.search(
            r"\b(?:senior|sr\.?|lead)\s+(?:[a-z0-9+.#/-]+\s+){0,2}"
            r"(?:engineer|developer|architect|scientist|designer|manager|pm)\b",
            lowered,
        ) or re.search(r"\b(?:hiring|seeking|looking for)\s+(?:a\s+)?senior\b", lowered):
            req_seniority = SeniorityLevel.SENIOR
        elif "mid-level" in lowered or "mid level" in lowered:
            req_seniority = SeniorityLevel.MID
        elif "new grad" in lowered or "entry-level" in lowered or "entry level" in lowered:
            req_seniority = SeniorityLevel.NEW_GRAD
        elif "early career" in lowered or "junior" in lowered:
            req_seniority = SeniorityLevel.EARLY_CAREER
        elif re.search(r"\bintern(?:ship)?\b", lowered):
            req_seniority = SeniorityLevel.INTERN
        elif min_years is not None:
            req_seniority = seniority_from_years(min_years)

    # 3. target_roles
    roles: list[str] = []
    raw_roles = meta.get("target_roles")
    if isinstance(raw_roles, list):
        for r in raw_roles:
            cleaned = str(r).strip()
            if cleaned and cleaned not in roles:
                roles.append(cleaned[:100])
    for match in _ROLE_SPAN_RE.finditer(composite):
        role_text = match.group(1).strip().title()
        if role_text not in roles:
            roles.append(role_text)
    roles = roles[:8]

    # 4. remote_ok (check explicit non-remote / onsite-only disqualifiers BEFORE positive remote)
    remote_ok: bool | None = None
    if isinstance(meta.get("remote_ok"), bool):
        remote_ok = bool(meta["remote_ok"])
    else:
        loc_low = (location or "").lower()
        non_remote_explicit = bool(
            re.search(
                r"\b(?:onsite\s+only|on-site\s+only|in-person\s+only|in\s+office\s+only|"
                r"no\s+remote|not\s+remote|non-remote)\b",
                lowered,
            )
        )
        if non_remote_explicit and "remote" not in loc_low:
            remote_ok = False
        elif (
            any(
                tok in lowered
                for tok in (
                    "remote",
                    "work from anywhere",
                    "distributed team",
                    "fully distributed",
                )
            )
            or "remote" in loc_low
        ):
            remote_ok = True

    return req_seniority, min_years, roles, remote_ok


def matches_preferred_locations(
    *,
    preferred_locations: Sequence[str],
    startup_location: str | None,
    startup_remote_ok: bool | None = None,
    startup_description: str | None = None,
) -> tuple[bool, str | None]:
    """Enforce preferred_locations when set by the user."""
    cleaned_prefs = [loc.strip().lower() for loc in preferred_locations if loc and loc.strip()]
    if not cleaned_prefs:
        return True, None

    wants_remote = any(
        pref in {"remote", "anywhere", "distributed", "global"} or "remote" in pref
        for pref in cleaned_prefs
    )
    desc_low = (startup_description or "").lower()
    loc_low = (startup_location or "").strip().lower()
    desc_rejects_remote = bool(
        re.search(
            r"\b(?:onsite\s+only|on-site\s+only|in-person\s+only|in\s+office\s+only|"
            r"no\s+remote|not\s+remote|non-remote)\b",
            desc_low,
        )
    )
    effective_remote = startup_remote_ok is True or (
        startup_remote_ok is not False
        and (
            "remote" in loc_low
            or (
                not desc_rejects_remote
                and any(
                    tok in desc_low
                    for tok in ("remote-first", "fully remote", "remote ok", "remote")
                )
            )
        )
    )

    if wants_remote and effective_remote:
        return True, None

    if not loc_low:
        if startup_remote_ok is False and not [p for p in cleaned_prefs if "remote" not in p]:
            return False, "location_mismatch:onsite_only"
        return True, None

    expanded_targets: set[str] = set()
    for pref in cleaned_prefs:
        expanded_targets.add(pref)
        for alias in _LOCATION_ALIASES.get(pref, ()):
            expanded_targets.add(alias)

    for target in expanded_targets:
        if target in {"remote", "anywhere", "distributed", "global"}:
            continue
        if len(target) <= 3:
            if re.search(rf"\b{re.escape(target)}\b", loc_low):
                return True, None
        elif target in loc_low:
            return True, None

    return False, f"location_mismatch:{startup_location or 'unspecified'}"


def evaluate_candidate_eligibility(
    *,
    profile: UserProfileSchema,
    startup_required_seniority: SeniorityLevel | str | None = None,
    startup_min_years: float | None = None,
    startup_target_roles: Sequence[str] = (),
    startup_location: str | None = None,
    startup_remote_ok: bool | None = None,
    startup_description: str | None = None,
    workspace_mode: WorkspaceMode = WorkspaceMode.JOB_HUNT,
) -> tuple[bool, str | None]:
    """Deterministic Candidate Eligibility, Seniority & Location Gate before DRAFT_READY."""
    loc_ok, loc_reason = matches_preferred_locations(
        preferred_locations=profile.preferred_locations,
        startup_location=startup_location,
        startup_remote_ok=startup_remote_ok,
        startup_description=startup_description,
    )
    if not loc_ok:
        return False, loc_reason

    if workspace_mode != WorkspaceMode.JOB_HUNT:
        return True, None

    # Resolve startup requirements (falling back to target_roles & description parsing).
    req_sen: SeniorityLevel | None = None
    if isinstance(startup_required_seniority, SeniorityLevel):
        req_sen = startup_required_seniority
    elif isinstance(startup_required_seniority, str) and startup_required_seniority.strip():
        try:
            req_sen = SeniorityLevel(startup_required_seniority.strip().lower())
        except ValueError:
            req_sen = None

    req_years = startup_min_years
    if req_sen is None or req_years is None:
        parsed_sen, parsed_years, _, _ = parse_startup_hiring_requirements(
            title=" ".join(startup_target_roles) if startup_target_roles else None,
            description=startup_description,
            location=startup_location,
        )
        if req_sen is None:
            req_sen = parsed_sen
        if req_years is None:
            req_years = parsed_years

    cand_years = profile.years_of_experience
    cand_sen = profile.seniority_level
    if cand_sen is None and cand_years is not None:
        cand_sen = seniority_from_years(cand_years)

    if cand_sen is not None and req_sen is not None:
        cand_rank = SENIORITY_RANK[cand_sen]
        req_rank = SENIORITY_RANK[req_sen]
        # Hard-block early-career users (intern / new_grad / early_career) from Senior / Staff+
        if (
            cand_rank <= SENIORITY_RANK[SeniorityLevel.EARLY_CAREER]
            and req_rank >= SENIORITY_RANK[SeniorityLevel.SENIOR]
        ):
            return False, f"seniority_mismatch:candidate={cand_sen.value}:requires={req_sen.value}"
        # Block any jump of >= 2 seniority tiers (e.g., intern -> mid, mid -> staff_plus)
        if req_rank - cand_rank >= 2:
            return False, f"seniority_mismatch:candidate={cand_sen.value}:requires={req_sen.value}"

    if cand_years is not None and req_years is not None:
        if req_years >= 5.0 and cand_years < 3.0:
            return False, f"experience_mismatch:candidate={cand_years}y:requires={req_years}y"
        if cand_years + 1.5 < req_years:
            return False, f"experience_mismatch:candidate={cand_years}y:requires={req_years}y"

    return True, None
