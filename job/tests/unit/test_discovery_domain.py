"""Unit tests for Part 6 pure domain logic (domains, role routing, exclusions, cosine, TZ)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.domain.crawler import InvalidSourceURLError
from app.domain.discovery import (
    cosine_similarity,
    infer_employee_band,
    is_generic_company_email,
    is_within_morning_drop_window,
    lexical_similarity,
    local_day_start_utc,
    matches_hard_exclusions,
    normalize_startup_domain,
    normalize_startup_website,
    route_target_roles,
    score_role_fit,
)
from app.domain.enums import EmployeeBand, RuleCategory, WorkspaceMode
from app.domain.memory import UserProfileSchema


def test_normalize_startup_domain_and_ssrf_guards() -> None:
    assert normalize_startup_domain("https://www.Acme.AI/about?utm_source=x") == "acme.ai"
    assert normalize_startup_domain("storage.dev") == "storage.dev"
    assert normalize_startup_website("acme.ai/pricing/") == "https://acme.ai/pricing"

    for bad in ("", "localhost", "http://127.0.0.1:8000", "https://169.254.169.254", "intranet"):
        with pytest.raises(InvalidSourceURLError):
            normalize_startup_domain(bad)


def test_infer_employee_band_and_role_routing() -> None:
    assert infer_employee_band(employee_count=12) == EmployeeBand.BAND_1_30
    assert infer_employee_band(employee_count=30) == EmployeeBand.BAND_1_30
    assert infer_employee_band(employee_count=31) == EmployeeBand.BAND_31_200
    assert infer_employee_band(employee_count=200) == EmployeeBand.BAND_31_200
    assert infer_employee_band(employee_count=250) == EmployeeBand.BAND_200_PLUS

    assert infer_employee_band(funding_stage="Seed") == EmployeeBand.BAND_1_30
    assert infer_employee_band(funding_stage="Series B") == EmployeeBand.BAND_31_200
    assert infer_employee_band(funding_stage="Series D Growth") == EmployeeBand.BAND_200_PLUS

    roles_small = route_target_roles(EmployeeBand.BAND_1_30, WorkspaceMode.JOB_HUNT)
    assert "Founder" in roles_small and "CTO" in roles_small

    roles_mid_mkt = route_target_roles(EmployeeBand.BAND_31_200, WorkspaceMode.PRODUCT_MARKETING)
    assert roles_mid_mkt[0] == "Head of Growth"

    roles_large = route_target_roles(EmployeeBand.BAND_200_PLUS, WorkspaceMode.JOB_HUNT)
    assert "Team Lead" in roles_large and "Champion" in roles_large

    founder_score = score_role_fit(
        "Co-Founder & CTO",
        employee_band=EmployeeBand.BAND_1_30,
        mode=WorkspaceMode.JOB_HUNT,
    )
    generic_score = score_role_fit(
        "Company Contact",
        employee_band=EmployeeBand.BAND_1_30,
        mode=WorkspaceMode.JOB_HUNT,
        is_generic=True,
    )
    assert founder_score > generic_score
    assert is_generic_company_email("jobs+backend@acme.dev") is True
    assert is_generic_company_email("alice@acme.dev") is False


def test_matches_hard_exclusions() -> None:
    profile = UserProfileSchema(
        excluded_companies=["BigCo", "evil.io"],
        excluded_industries=["Crypto"],
        writing_rules={RuleCategory.EXCLUSIONS: "never mention Meta or Gambling"},
    )

    assert matches_hard_exclusions(
        company_name="BigCo Labs",
        domain="bigcolabs.com",
        profile=profile,
    ) == (True, "excluded_company:BigCo")

    assert matches_hard_exclusions(
        company_name="ChainFlow",
        domain="chainflow.xyz",
        industry="Crypto Infrastructure",
        profile=profile,
    ) == (True, "excluded_industry:Crypto")

    assert matches_hard_exclusions(
        company_name="MetaScale",
        domain="metascale.ai",
        description="Building tools for Meta advertisers",
        profile=profile,
    ) == (True, "exclusion_rule:meta")

    assert matches_hard_exclusions(
        company_name="FastDB",
        domain="fastdb.dev",
        description="Distributed storage engine in Go",
        industry="Developer Tools",
        profile=profile,
    ) == (False, None)


def test_cosine_and_lexical_similarity() -> None:
    assert cosine_similarity([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    assert cosine_similarity([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)
    assert cosine_similarity([], [1.0]) == 0.0
    assert cosine_similarity([0.0, 0.0], [1.0, 1.0]) == 0.0

    score = lexical_similarity(["go", "bitcask", "storage"], "Built a fast Go storage engine")
    assert score > 0.6


def test_morning_drop_timezone_window_and_day_start() -> None:
    # 2026-01-15 13:15 UTC == 08:15 America/New_York (EST, UTC-5), 14:15 Europe/Berlin (CET, UTC+1)
    now_utc = datetime(2026, 1, 15, 13, 15, tzinfo=UTC)

    ny_due, ny_date = is_within_morning_drop_window(
        "America/New_York",
        now_utc,
        target_hour=8,
        window_minutes=60,
    )
    assert ny_due is True
    assert ny_date == "2026-01-15"

    berlin_due, berlin_date = is_within_morning_drop_window(
        "Europe/Berlin",
        now_utc,
        target_hour=8,
        window_minutes=60,
    )
    assert berlin_due is False
    assert berlin_date == "2026-01-15"

    # Boundary check at 07:59 and 09:00 EST
    before_utc = datetime(2026, 1, 15, 12, 59, tzinfo=UTC)
    after_utc = datetime(2026, 1, 15, 14, 0, tzinfo=UTC)
    assert is_within_morning_drop_window("America/New_York", before_utc)[0] is False
    assert is_within_morning_drop_window("America/New_York", after_utc)[0] is False

    # Invalid timezone falls back safely to UTC
    utc_due, _ = is_within_morning_drop_window(
        "Mars/Olympus",
        datetime(2026, 1, 15, 8, 30, tzinfo=UTC),
    )
    assert utc_due is True

    day_start = local_day_start_utc("America/New_York", now_utc)
    assert day_start == datetime(2026, 1, 15, 5, 0, tzinfo=UTC)
