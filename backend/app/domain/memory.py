"""Pure Pydantic v2 domain schemas for 3-layer memory and reusable email playbooks."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator

from app.domain.enums import ProofCategory, RuleCategory, SeniorityLevel, WorkspaceMode


class UserProfileSchema(BaseModel):
    """Layer 1: Canonical Profile & Rules stored via overwrite-in-place semantics."""

    model_config = ConfigDict(extra="forbid")

    full_name: str | None = None
    headline: str | None = None
    workspace_mode: WorkspaceMode = WorkspaceMode.JOB_HUNT
    years_of_experience: float | None = Field(default=None, ge=0.0, le=60.0)
    seniority_level: SeniorityLevel | None = None
    target_roles: list[str] = Field(default_factory=list)
    preferred_locations: list[str] = Field(default_factory=list)
    excluded_companies: list[str] = Field(default_factory=list)
    excluded_industries: list[str] = Field(default_factory=list)
    active_links: dict[str, HttpUrl | str] = Field(default_factory=dict)
    resume_summary: str | None = None
    value_proposition: str | None = None
    sign_off: str | None = None
    daily_cap: int = Field(default=10, ge=1, le=30)
    timezone: str = "UTC"
    active_email_type_slug: str = "founder_technical_pitch"
    followup_auto_send: bool = False
    writing_rules: dict[RuleCategory, str] = Field(default_factory=dict)

    @field_validator("timezone")
    @classmethod
    def _validate_non_empty_timezone(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("timezone must not be empty")
        return cleaned


def deterministic_proof_id(source_url: str, headline: str) -> str:
    """Compute a stable deterministic proof_id from source_url and headline for upserts."""
    normalized = f"{source_url.strip().lower()}::{headline.strip().lower()}"
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
    return f"proof_{digest}"


class ProofCardSchema(BaseModel):
    """Layer 2: Atomic Proof Card distilled from a user URL, repo, or resume."""

    model_config = ConfigDict(extra="forbid")

    proof_id: str = Field(min_length=3, max_length=128)
    source_url: str = Field(min_length=1)
    category: ProofCategory
    headline: str = Field(min_length=3, max_length=240)
    concrete_details: str = Field(min_length=3, max_length=2000)
    tags: list[str] = Field(default_factory=list)
    last_crawled_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_validator("tags")
    @classmethod
    def _normalize_tags(cls, values: list[str]) -> list[str]:
        seen: set[str] = set()
        normalized: list[str] = []
        for raw in values:
            tag = raw.strip().lower()
            if tag and tag not in seen:
                seen.add(tag)
                normalized.append(tag)
        return normalized


class EmailTypeConfig(BaseModel):
    """Structured JSON configuration for a reusable outreach playbook."""

    model_config = ConfigDict(extra="forbid")

    slug: str = Field(min_length=2, max_length=64, pattern=r"^[a-z0-9_]+$")
    name: str = Field(min_length=2, max_length=120)
    description: str = Field(default="", max_length=500)
    max_words: int = Field(default=120, ge=30, le=500)
    tone: str = Field(default="direct, technical, concise", max_length=200)
    structure: list[str] = Field(default_factory=list)
    highlight_targets: list[str] = Field(default_factory=list)
