"""Unit tests for onboarding completeness, 1-line echoes, and RunnableConfig isolation."""

from __future__ import annotations

import uuid

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from pydantic import ValidationError

from app.agents.context import build_tenant_runnable_config, extract_tenant_context
from app.agents.conversational import trim_conversation_history
from app.agents.tools import (
    IngestUserLinkInput,
    QueryApplicationsInput,
    SearchMemoryInput,
    UpdateProfileInput,
)
from app.db.repositories import TenantAccessError
from app.domain.agent import (
    OnboardingField,
    ProfilePatch,
    assess_onboarding_completeness,
    format_overwrite_confirmation,
)
from app.domain.enums import RuleCategory, WorkspaceMode
from app.domain.memory import UserProfileSchema


def test_onboarding_completeness_job_hunt_and_concise_prompts() -> None:
    """Empty Job Hunt profile flags all 5 missing fields and keeps prompt <= 3 lines."""
    empty_profile = UserProfileSchema(workspace_mode=WorkspaceMode.JOB_HUNT)
    assessment = assess_onboarding_completeness(empty_profile, proof_card_count=0)

    assert assessment.is_complete is False
    assert assessment.completion_ratio == 0.0
    assert assessment.missing_fields == [
        OnboardingField.TARGET_ROLES_OR_ICP,
        OnboardingField.ACTIVE_LINKS,
        OnboardingField.RESUME_OR_SUMMARY,
        OnboardingField.LOCATIONS_OR_EXCLUSIONS,
        OnboardingField.SIGN_OFF,
    ]
    assert assessment.next_prompt is not None
    assert 1 <= len(assessment.next_prompt.splitlines()) <= 3

    partial = empty_profile.model_copy(
        update={
            "target_roles": ["Founding Engineer"],
            "resume_summary": "Built distributed KV stores in Go.",
        }
    )
    partial_assessment = assess_onboarding_completeness(partial, proof_card_count=2)
    assert partial_assessment.is_complete is False
    assert OnboardingField.ACTIVE_LINKS in partial_assessment.completed_fields
    assert partial_assessment.missing_fields == [
        OnboardingField.LOCATIONS_OR_EXCLUSIONS,
        OnboardingField.SIGN_OFF,
    ]
    assert partial_assessment.next_prompt is not None
    assert len(partial_assessment.next_prompt.splitlines()) == 2

    complete = partial.model_copy(
        update={
            "preferred_locations": ["SF", "Remote"],
            "writing_rules": {RuleCategory.SIGN_OFF: "Best,\nAlice"},
        }
    )
    complete_assessment = assess_onboarding_completeness(complete, proof_card_count=2)
    assert complete_assessment.is_complete is True
    assert complete_assessment.completion_ratio == 1.0
    assert complete_assessment.missing_fields == []
    assert complete_assessment.next_prompt is None


def test_onboarding_completeness_product_marketing_mode() -> None:
    """Product Marketing mode accepts value_proposition and asks ICP-oriented follow-ups."""
    pm_profile = UserProfileSchema(
        workspace_mode=WorkspaceMode.PRODUCT_MARKETING,
        value_proposition="Zero-config SOC2 evidence automation for seed startups.",
        active_links={"website": "https://compliancekit.dev"},
    )
    assessment = assess_onboarding_completeness(pm_profile, proof_card_count=0)

    assert assessment.workspace_mode == WorkspaceMode.PRODUCT_MARKETING
    assert OnboardingField.ACTIVE_LINKS in assessment.completed_fields
    assert OnboardingField.RESUME_OR_SUMMARY in assessment.completed_fields
    assert OnboardingField.TARGET_ROLES_OR_ICP in assessment.missing_fields
    assert assessment.next_prompt is not None
    assert "buyer persona" in assessment.next_prompt.lower()
    assert len(assessment.next_prompt.splitlines()) <= 3


def test_format_overwrite_confirmation_produces_single_line() -> None:
    """Multiline values like sign_off collapse into a deterministic 1-line confirmation echo."""
    echo = format_overwrite_confirmation(
        "sign_off",
        previous_value="Best,\nAlice",
        new_value="Cheers,\nAlice Dev",
    )
    assert echo.was_overwrite is True
    assert "\n" not in echo.confirmation_line
    assert "Cheers, | Alice Dev" in echo.confirmation_line
    assert "Best, | Alice" in echo.confirmation_line

    deleted = format_overwrite_confirmation(
        "exclusions rule",
        previous_value="never mention Meta",
        new_value=None,
        deleted=True,
    )
    assert deleted.was_overwrite is True
    assert "\n" not in deleted.confirmation_line
    assert "Removed exclusions rule" in deleted.confirmation_line


def test_extract_tenant_context_enforces_strict_runnable_config() -> None:
    """Missing, empty, or malformed tenant IDs in RunnableConfig raise TenantAccessError."""
    uid = uuid.uuid4()
    wid = uuid.uuid4()

    valid_cfg = build_tenant_runnable_config(user_id=uid, workspace_id=wid, thread_id="t1")
    ctx = extract_tenant_context(valid_cfg)
    assert ctx.user_id == uid
    assert ctx.workspace_id == wid
    assert ctx.thread_id == "t1"

    for bad_cfg in (
        None,
        {},
        {"configurable": {}},
        {"configurable": {"user_id": str(uid)}},
        {"configurable": {"workspace_id": str(wid)}},
        {"configurable": {"user_id": "not-a-uuid", "workspace_id": str(wid)}},
        {"configurable": {"user_id": str(uid), "workspace_id": ""}},
    ):
        with pytest.raises(TenantAccessError):
            extract_tenant_context(bad_cfg)  # type: ignore[arg-type]


def test_tool_schemas_reject_llm_supplied_tenant_ids() -> None:
    """None of the 4 agent tools allow user_id or workspace_id in LLM arguments."""
    for schema_cls in (
        QueryApplicationsInput,
        IngestUserLinkInput,
        UpdateProfileInput,
        SearchMemoryInput,
    ):
        json_schema = schema_cls.model_json_schema()
        props = json_schema.get("properties", {})
        assert "user_id" not in props
        assert "workspace_id" not in props

    with pytest.raises(ValidationError):
        QueryApplicationsInput.model_validate({"user_id": str(uuid.uuid4())})
    with pytest.raises(ValidationError):
        UpdateProfileInput.model_validate({"workspace_id": str(uuid.uuid4())})
    with pytest.raises(ValidationError):
        ProfilePatch.model_validate({"clear_fields": ["daily_cap"]})


def test_trim_conversation_history_never_orphans_tool_messages() -> None:
    """History trimming skips leading ToolMessages so tool call sequences stay valid."""
    messages = [
        HumanMessage(content="turn 1"),
        AIMessage(
            content="",
            tool_calls=[{"id": "c1", "name": "query_applications", "args": {}}],
        ),
        ToolMessage(content="{}", tool_call_id="c1", name="query_applications"),
        AIMessage(content="answer 1"),
        HumanMessage(content="turn 2"),
        AIMessage(content="answer 2"),
    ]
    trimmed = trim_conversation_history(messages, max_messages=4)
    assert not isinstance(trimmed[0], ToolMessage)
    assert trimmed[0].content == "answer 1"
    assert len(trimmed) == 3


def test_trim_conversation_history_preserves_inflight_tool_turn_on_tail() -> None:
    """When tail ends in ToolMessages, trimming backs up to include the owning AIMessage."""
    messages = [
        HumanMessage(content="turn 1"),
        AIMessage(
            content="",
            tool_calls=[
                {"id": "c1", "name": "query_applications", "args": {}},
                {"id": "c2", "name": "search_memory_tool", "args": {}},
            ],
        ),
        ToolMessage(content="{}", tool_call_id="c1", name="query_applications"),
        ToolMessage(content="{}", tool_call_id="c2", name="search_memory_tool"),
    ]
    trimmed = trim_conversation_history(messages, max_messages=2)
    assert isinstance(trimmed[0], AIMessage)
    assert [type(m) for m in trimmed] == [AIMessage, ToolMessage, ToolMessage]

    orphan_only = [
        ToolMessage(content="{}", tool_call_id="c1", name="query_applications"),
        ToolMessage(content="{}", tool_call_id="c2", name="search_memory_tool"),
    ]
    assert trim_conversation_history(orphan_only, max_messages=1) == []


def test_profile_patch_validates_urls_and_daily_cap_rules() -> None:
    """ProfilePatch blocks SSRF URLs in active_links and out-of-range daily_cap rules."""
    with pytest.raises(ValidationError):
        ProfilePatch.model_validate({"active_links": {"website": "http://127.0.0.1:8080/secret"}})
    with pytest.raises(ValidationError):
        ProfilePatch.model_validate({"writing_rules": {RuleCategory.DAILY_CAP: "999"}})
    valid = ProfilePatch.model_validate(
        {
            "active_links": {"github": "https://github.com/alice/kv/?utm_source=x"},
            "delete_active_links": [" Website "],
        }
    )
    assert valid.active_links == {"github": "https://github.com/alice/kv"}
    assert valid.delete_active_links == ["website"]
