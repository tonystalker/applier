"""Unit tests for Layer 1 & Layer 2 domain schemas and playbook configs."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.domain.enums import ProofCategory, RuleCategory, WorkspaceMode
from app.domain.memory import (
    EmailTypeConfig,
    ProofCardSchema,
    UserProfileSchema,
    deterministic_proof_id,
)


def test_user_profile_schema_defaults_and_validation() -> None:
    """UserProfileSchema enforces strict bounds and forbids extra fields."""
    profile = UserProfileSchema(
        full_name="Ada Lovelace",
        workspace_mode=WorkspaceMode.JOB_HUNT,
        target_roles=["Founding Engineer", "Systems Engineer"],
        writing_rules={RuleCategory.LENGTH: "under 4 lines"},
    )
    assert profile.daily_cap == 10
    assert profile.timezone == "UTC"

    with pytest.raises(ValidationError):
        UserProfileSchema(daily_cap=100)

    with pytest.raises(ValidationError):
        UserProfileSchema(timezone="   ")

    with pytest.raises(ValidationError):
        UserProfileSchema.model_validate({"unknown_field": "nope"})


def test_proof_card_tag_normalization_and_deterministic_id() -> None:
    """ProofCardSchema normalizes/deduplicates tags and generates stable IDs."""
    id_a = deterministic_proof_id(
        "https://github.com/user/bitcask-go",
        "Built a Bitcask-inspired KV engine in Go",
    )
    id_b = deterministic_proof_id(
        "  HTTPS://GITHUB.COM/USER/BITCASK-GO ",
        "built a bitcask-inspired kv engine in go",
    )
    assert id_a == id_b
    assert id_a.startswith("proof_")

    card = ProofCardSchema(
        proof_id=id_a,
        source_url="https://github.com/user/bitcask-go",
        category=ProofCategory.PROJECT,
        headline="Built a Bitcask-inspired KV engine in Go",
        concrete_details="Append-only log, in-memory hash index, segment compaction",
        tags=[" Go ", "distributed-systems", "GO", "Storage"],
    )
    assert card.tags == ["go", "distributed-systems", "storage"]


def test_email_type_config_slug_validation() -> None:
    """EmailTypeConfig enforces snake_case slugs and word-count limits."""
    playbook = EmailTypeConfig(
        slug="founder_technical_pitch",
        name="Founder Technical Pitch",
        max_words=110,
        structure=["micro_audit_hook", "proof_card", "single_cta"],
        highlight_targets=["company_signal", "metric"],
    )
    assert playbook.slug == "founder_technical_pitch"

    with pytest.raises(ValidationError):
        EmailTypeConfig(slug="Invalid-Slug!", name="Bad")
