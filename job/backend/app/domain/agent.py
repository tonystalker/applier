"""Pure domain contracts for the conversational memory agent, onboarding, and rule echoes."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.domain.channels import OutboundCard
from app.domain.crawler import normalize_source_url
from app.domain.enums import EmailThreadStatus, RuleCategory, SeniorityLevel, WorkspaceMode
from app.domain.memory import UserProfileSchema

_CLEARABLE_PROFILE_FIELDS = frozenset(
    {
        "full_name",
        "headline",
        "years_of_experience",
        "seniority_level",
        "target_roles",
        "preferred_locations",
        "excluded_companies",
        "excluded_industries",
        "active_links",
        "resume_summary",
        "value_proposition",
        "sign_off",
    }
)


class OnboardingField(StrEnum):
    """Required Layer 1 profile dimensions checked during conversational onboarding."""

    TARGET_ROLES_OR_ICP = "target_roles_or_icp"
    ACTIVE_LINKS = "active_links"
    RESUME_OR_SUMMARY = "resume_or_summary"
    LOCATIONS_OR_EXCLUSIONS = "locations_or_exclusions"
    SIGN_OFF = "sign_off"


class OnboardingAssessment(BaseModel):
    """Completeness snapshot and concise 1-3 line conversational follow-up prompt."""

    model_config = ConfigDict(extra="forbid")

    workspace_mode: WorkspaceMode
    is_complete: bool
    completed_fields: list[OnboardingField] = Field(default_factory=list)
    missing_fields: list[OnboardingField] = Field(default_factory=list)
    completion_ratio: float = Field(ge=0.0, le=1.0)
    next_prompt: str | None = None


def _build_onboarding_prompt(
    mode: WorkspaceMode,
    missing: list[OnboardingField],
) -> str | None:
    if not missing:
        return None

    is_marketing = mode == WorkspaceMode.PRODUCT_MARKETING
    prompts: dict[OnboardingField, str] = {
        OnboardingField.TARGET_ROLES_OR_ICP: (
            "Who is your ideal customer/buyer persona (e.g., DevTools founders, VP Eng)?"
            if is_marketing
            else "What target roles should I pitch you for (e.g., Founding Engineer, Backend)?"
        ),
        OnboardingField.ACTIVE_LINKS: (
            "Drop your product website, docs, or changelog link so I can extract proof points."
            if is_marketing
            else "Drop your GitHub, portfolio, or LinkedIn URL so I can extract proof points."
        ),
        OnboardingField.RESUME_OR_SUMMARY: (
            "Share a 1-2 line summary of your product's core value proposition "
            "(or upload a deck/PDF)."
            if is_marketing
            else "Send your resume PDF or a quick voice/text summary of your background."
        ),
        OnboardingField.LOCATIONS_OR_EXCLUSIONS: (
            "Any target regions or companies/industries to exclude?"
            if is_marketing
            else "Any preferred locations (e.g., SF/NYC/Remote) or companies to exclude?"
        ),
        OnboardingField.SIGN_OFF: (
            "What email sign-off should I append to drafts (e.g., 'Best,\\nAlex')?"
        ),
    }

    # Ask at most 2 concise items per turn so the follow-up stays within 1-3 lines.
    lines = [prompts[field] for field in missing[:2]]
    return "\n".join(lines)


def assess_onboarding_completeness(
    profile: UserProfileSchema,
    *,
    proof_card_count: int = 0,
) -> OnboardingAssessment:
    """Evaluate which essential Layer 1 onboarding fields exist and craft a 1-3 line prompt."""
    has_roles = bool(profile.target_roles)
    has_links = bool(profile.active_links) or proof_card_count > 0

    if profile.workspace_mode == WorkspaceMode.PRODUCT_MARKETING:
        has_summary = bool(
            (profile.value_proposition and profile.value_proposition.strip())
            or (profile.resume_summary and profile.resume_summary.strip())
        )
    else:
        has_summary = bool(profile.resume_summary and profile.resume_summary.strip())

    has_geo_or_exclusions = bool(
        profile.preferred_locations
        or profile.excluded_companies
        or profile.excluded_industries
        or (profile.writing_rules.get(RuleCategory.EXCLUSIONS) or "").strip()
    )
    has_sign_off = bool(
        (profile.sign_off and profile.sign_off.strip())
        or (profile.writing_rules.get(RuleCategory.SIGN_OFF) or "").strip()
    )

    checks: list[tuple[OnboardingField, bool]] = [
        (OnboardingField.TARGET_ROLES_OR_ICP, has_roles),
        (OnboardingField.ACTIVE_LINKS, has_links),
        (OnboardingField.RESUME_OR_SUMMARY, has_summary),
        (OnboardingField.LOCATIONS_OR_EXCLUSIONS, has_geo_or_exclusions),
        (OnboardingField.SIGN_OFF, has_sign_off),
    ]

    completed = [field for field, ok in checks if ok]
    missing = [field for field, ok in checks if not ok]
    ratio = round(len(completed) / len(checks), 2)

    return OnboardingAssessment(
        workspace_mode=profile.workspace_mode,
        is_complete=not missing,
        completed_fields=completed,
        missing_fields=missing,
        completion_ratio=ratio,
        next_prompt=_build_onboarding_prompt(profile.workspace_mode, missing),
    )


def _single_line_preview(value: str, *, max_len: int = 120) -> str:
    collapsed = " | ".join(part.strip() for part in value.splitlines() if part.strip())
    if not collapsed:
        collapsed = value.strip()
    if len(collapsed) > max_len:
        return collapsed[: max_len - 3].rstrip() + "..."
    return collapsed


class RuleUpdateEcho(BaseModel):
    """Mandatory 1-line confirmation echo emitted on destructive profile/rule overwrites."""

    model_config = ConfigDict(extra="forbid")

    field_or_slot: str
    previous_value: str | None = None
    new_value: str | None = None
    was_overwrite: bool = False
    confirmation_line: str


def format_overwrite_confirmation(
    field_or_slot: str,
    *,
    previous_value: str | None,
    new_value: str | None,
    deleted: bool = False,
) -> RuleUpdateEcho:
    """Build a crisp 1-line confirmation echo describing an overwrite or rule removal."""
    prev_clean = _single_line_preview(previous_value) if previous_value else None
    new_clean = _single_line_preview(new_value) if new_value else None

    if deleted:
        line = (
            f"Removed {field_or_slot} (was: {prev_clean!r})."
            if prev_clean
            else f"Removed {field_or_slot}."
        )
        return RuleUpdateEcho(
            field_or_slot=field_or_slot,
            previous_value=previous_value,
            new_value=None,
            was_overwrite=prev_clean is not None,
            confirmation_line=line,
        )

    if prev_clean and prev_clean != new_clean:
        line = f"Updated {field_or_slot}: {new_clean!r} (replaced {prev_clean!r})."
        was_overwrite = True
    else:
        line = f"Set {field_or_slot}: {new_clean!r}."
        was_overwrite = False

    return RuleUpdateEcho(
        field_or_slot=field_or_slot,
        previous_value=previous_value,
        new_value=new_value,
        was_overwrite=was_overwrite,
        confirmation_line=line,
    )


class ProfilePatch(BaseModel):
    """Validated overwrite-in-place patch applied to Layer 1 profile and SQL user_rules."""

    model_config = ConfigDict(extra="forbid")

    full_name: str | None = None
    headline: str | None = None
    workspace_mode: WorkspaceMode | None = None
    years_of_experience: float | None = Field(default=None, ge=0.0, le=60.0)
    seniority_level: SeniorityLevel | None = None
    target_roles: list[str] | None = None
    preferred_locations: list[str] | None = None
    excluded_companies: list[str] | None = None
    excluded_industries: list[str] | None = None
    active_links: dict[str, str] | None = None
    resume_summary: str | None = None
    value_proposition: str | None = None
    sign_off: str | None = None
    daily_cap: int | None = Field(default=None, ge=1, le=30)
    timezone: str | None = None
    active_email_type_slug: str | None = None
    followup_auto_send: bool | None = None
    writing_rules: dict[RuleCategory, str] = Field(default_factory=dict)
    delete_rule_categories: list[RuleCategory] = Field(default_factory=list)
    delete_active_links: list[str] = Field(default_factory=list)
    clear_fields: list[str] = Field(default_factory=list)

    @field_validator("active_links")
    @classmethod
    def _validate_active_links(cls, value: dict[str, str] | None) -> dict[str, str] | None:
        if value is None:
            return None
        normalized: dict[str, str] = {}
        for raw_key, raw_url in value.items():
            slot = raw_key.strip().lower()
            if not slot:
                raise ValueError("active_links slot key must not be empty")
            normalized[slot] = normalize_source_url(raw_url)
        return normalized

    @field_validator("writing_rules")
    @classmethod
    def _validate_writing_rules(cls, value: dict[RuleCategory, str]) -> dict[RuleCategory, str]:
        if RuleCategory.DAILY_CAP in value:
            raw_cap = value[RuleCategory.DAILY_CAP].strip()
            if not raw_cap.isdigit() or not (1 <= int(raw_cap) <= 30):
                raise ValueError("daily_cap rule must be an integer between 1 and 30")
        return value

    @field_validator("delete_active_links")
    @classmethod
    def _validate_delete_active_links(cls, values: list[str]) -> list[str]:
        cleaned = [item.strip().lower() for item in values if item and item.strip()]
        return list(dict.fromkeys(cleaned))

    @field_validator("clear_fields")
    @classmethod
    def _validate_clearable_fields(cls, values: list[str]) -> list[str]:
        invalid = [item for item in values if item not in _CLEARABLE_PROFILE_FIELDS]
        if invalid:
            raise ValueError(f"Unsupported clear_fields: {', '.join(invalid)}")
        return list(dict.fromkeys(values))

    @field_validator("timezone")
    @classmethod
    def _validate_timezone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("timezone must not be empty")
        return cleaned


class ApplicationRecordSummary(BaseModel):
    """Serializable Layer 3 application record returned by query_applications."""

    model_config = ConfigDict(extra="forbid")

    thread_id: str
    lead_id: str
    company_name: str
    domain: str
    contact_email: str
    status: EmailThreadStatus
    subject: str
    followup_step: int = Field(ge=0)
    proof_points_used: list[str] = Field(default_factory=list)
    last_sent_at: datetime | None = None
    latest_body_preview: str | None = None
    relevance_score: float | None = None


class AgentTurnResult(BaseModel):
    """Structured result emitted by ConversationalMemoryAgent for a single user turn."""

    model_config = ConfigDict(extra="forbid")

    reply_text: str
    confirmation_echoes: list[str] = Field(default_factory=list)
    onboarding: OnboardingAssessment | None = None
    ingested_urls: list[str] = Field(default_factory=list)
    outbound_card: OutboundCard | None = None
