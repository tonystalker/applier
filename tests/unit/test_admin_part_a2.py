"""Unit tests for Part A2 referral fraud heuristics, cap overrides & impersonation."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.domain.admin import (
    canonicalize_email_identity,
    detect_referral_fraud_flags,
    is_disposable_email_domain,
)
from app.domain.email_dispatch import compute_warmup_status
from app.domain.enums import ImpersonationMode, PlanTier
from app.services.web_auth import (
    IMPERSONATION_MAX_TTL_SECONDS,
    WebSessionService,
    is_impersonation_mutation_blocked,
)


def test_canonicalize_email_and_disposable_domains() -> None:
    """Gmail dot/plus aliases normalize cleanly and disposable domains are detected."""
    assert canonicalize_email_identity("Alice.Builder+test1@gmail.com") == "alicebuilder@gmail.com"
    assert (
        canonicalize_email_identity("alicebuilder+alt@googlemail.com") == "alicebuilder@gmail.com"
    )
    assert canonicalize_email_identity("Jane.Doe+promo@company.io") == "jane.doe@company.io"
    assert canonicalize_email_identity("not-an-email") == ""

    assert is_disposable_email_domain("burner@mailinator.com") is True
    assert is_disposable_email_domain("spam@sub.yopmail.com") is True
    assert is_disposable_email_domain("founder@acme.ai") is False


def test_detect_referral_fraud_flags() -> None:
    """Referral fraud detector flags self, alias, circular, same-IP, cluster & disposable."""
    clean = detect_referral_fraud_flags(
        referrer_tenant_id="u1",
        referred_tenant_id="u2",
        referrer_email="alice@acme.io",
        referred_email="bob@startup.dev",
        referrer_ip="198.51.100.10",
        referred_ip="203.0.113.20",
        ip_cluster_count=1,
    )
    assert clean == []

    flags = detect_referral_fraud_flags(
        referrer_tenant_id="u1",
        referred_tenant_id="u1",
        referrer_email="alice.founder@gmail.com",
        referred_email="alicefounder+2@gmail.com",
        referrer_ip="203.0.113.50",
        referred_ip="203.0.113.50",
        ip_cluster_count=3,
        referrer_referred_by_tenant_id="u1",
    )
    codes = {f["code"] for f in flags}
    assert {
        "SELF_REFERRAL_USER_ID",
        "CIRCULAR_REFERRAL",
        "SELF_REFERRAL_EMAIL_ALIAS",
        "SAME_IP_REFERRER_REFEREE",
        "DUPLICATE_IP_CLUSTER",
    }.issubset(codes)

    disp = detect_referral_fraud_flags(
        referrer_tenant_id="u1",
        referred_tenant_id="u3",
        referrer_email="alice@acme.io",
        referred_email="throwaway@10minutemail.com",
    )
    assert {f["code"] for f in disp} == {"DISPOSABLE_EMAIL_DOMAIN"}


def test_warmup_status_respects_daily_cap_override_and_suspension() -> None:
    """Operator cap overrides and suspension take precedence in compute_warmup_status."""
    now = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    raised = compute_warmup_status(
        plan_tier=PlanTier.WEEKLY_SPRINT,
        workspace_daily_cap=10,
        warmup_enabled=True,
        warmup_started_at=now,
        sent_today=2,
        now=now,
        daily_cap_override=25,
    )
    assert raised.effective_daily_limit == 25
    assert raised.remaining_today == 23

    ceiling_clamped = compute_warmup_status(
        plan_tier=PlanTier.GROWTH,
        workspace_daily_cap=30,
        warmup_enabled=False,
        warmup_started_at=None,
        now=now,
        daily_cap_override=999,
    )
    assert ceiling_clamped.effective_daily_limit == 50

    suspended = compute_warmup_status(
        plan_tier=PlanTier.GROWTH,
        workspace_daily_cap=30,
        warmup_enabled=False,
        warmup_started_at=None,
        now=now,
        daily_cap_override=25,
        is_suspended=True,
    )
    assert suspended.effective_daily_limit == 0
    assert suspended.remaining_today == 0


@pytest.mark.asyncio
async def test_impersonation_token_ttl_cap_and_read_only_guard() -> None:
    """Impersonation tokens cap at 15 minutes and READ_ONLY blocks customer mutations."""
    svc = WebSessionService(secret_key="unit-test-secret-key-at-least-32-chars", clock=lambda: 1000)
    token, claims = svc.issue_impersonation_token(
        user_id="11111111-1111-1111-1111-111111111111",
        workspace_id="22222222-2222-2222-2222-222222222222",
        email="alice@acme.io",
        impersonated_by="99999999-9999-9999-9999-999999999999",
        mode=ImpersonationMode.READ_ONLY,
        ttl_seconds=99999,
    )
    assert claims.exp - claims.iat == IMPERSONATION_MAX_TTL_SECONDS
    assert claims.impersonation_mode == "READ_ONLY"
    verified = await svc.verify_session_token(token)
    assert verified.impersonated_by == "99999999-9999-9999-9999-999999999999"

    assert (
        is_impersonation_mutation_blocked(
            method="GET", path="/api/v1/dashboard/overview", claims=verified
        )
        is False
    )
    assert (
        is_impersonation_mutation_blocked(
            method="POST", path="/api/v1/auth/logout", claims=verified
        )
        is False
    )
    assert (
        is_impersonation_mutation_blocked(
            method="PATCH", path="/api/v1/dashboard/workspace", claims=verified
        )
        is True
    )
    assert (
        is_impersonation_mutation_blocked(
            method="GET", path="/api/v1/dashboard/gmail/authorize", claims=verified
        )
        is True
    )

    _, elevated = svc.issue_impersonation_token(
        user_id="11111111-1111-1111-1111-111111111111",
        workspace_id="22222222-2222-2222-2222-222222222222",
        email="alice@acme.io",
        impersonated_by="99999999-9999-9999-9999-999999999999",
        mode=ImpersonationMode.ELEVATED,
    )
    assert (
        is_impersonation_mutation_blocked(
            method="PATCH", path="/api/v1/dashboard/workspace", claims=elevated
        )
        is False
    )
