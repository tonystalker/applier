"""Pure domain contracts for Merchant of Record (Dodo / Paddle) billing and entitlements."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.domain.email_dispatch import PLAN_DAILY_SEND_CAPS
from app.domain.enums import PlanTier, ProductLine


class BillingProvider(StrEnum):
    """Supported Merchant of Record (MoR) payment processors."""

    DODO = "dodo"
    PADDLE = "paddle"


class SubscriptionStatus(StrEnum):
    """Normalized subscription lifecycle states across MoR providers."""

    ACTIVE = "active"
    TRIALING = "trialing"
    PAST_DUE = "past_due"
    PAUSED = "paused"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


class PlanEntitlement(BaseModel):
    """Feature gates and daily send quota entitlements for a PlanTier."""

    model_config = ConfigDict(extra="forbid")

    tier: PlanTier
    name: str
    price_display: str
    billing_interval: str
    daily_send_limit: int = Field(ge=0)
    max_workspaces: int = Field(ge=1)
    gmail_send_enabled: bool
    followups_enabled: bool
    custom_playbooks_enabled: bool
    reply_prep_enabled: bool
    ab_analytics_enabled: bool
    slack_enabled: bool
    sendblue_enabled: bool
    features: list[str] = Field(default_factory=list)


PLAN_ENTITLEMENTS: dict[PlanTier, PlanEntitlement] = {
    PlanTier.FREE: PlanEntitlement(
        tier=PlanTier.FREE,
        name="Free",
        price_display="$0",
        billing_interval="forever",
        daily_send_limit=PLAN_DAILY_SEND_CAPS[PlanTier.FREE],
        max_workspaces=1,
        gmail_send_enabled=False,
        followups_enabled=False,
        custom_playbooks_enabled=False,
        reply_prep_enabled=False,
        ab_analytics_enabled=False,
        slack_enabled=False,
        sendblue_enabled=False,
        features=[
            "Daily matched startups & verified founder names",
            "1 copy-paste personalized draft/day (no automated Gmail send)",
        ],
    ),
    PlanTier.WEEKLY_SPRINT: PlanEntitlement(
        tier=PlanTier.WEEKLY_SPRINT,
        name="Weekly Sprint",
        price_display="$7",
        billing_interval="week",
        daily_send_limit=PLAN_DAILY_SEND_CAPS[PlanTier.WEEKLY_SPRINT],
        max_workspaces=1,
        gmail_send_enabled=True,
        followups_enabled=True,
        custom_playbooks_enabled=False,
        reply_prep_enabled=True,
        ab_analytics_enabled=False,
        slack_enabled=True,
        sendblue_enabled=True,
        features=[
            "10 founder emails/day via your real Gmail",
            "3 / 4 / 5-day automated in-thread follow-ups",
            "Voice note edits & 1-tap approval cards",
        ],
    ),
    PlanTier.JOB_PRO: PlanEntitlement(
        tier=PlanTier.JOB_PRO,
        name="Job Seeker Pro",
        price_display="$19",
        billing_interval="month",
        daily_send_limit=PLAN_DAILY_SEND_CAPS[PlanTier.JOB_PRO],
        max_workspaces=2,
        gmail_send_enabled=True,
        followups_enabled=True,
        custom_playbooks_enabled=True,
        reply_prep_enabled=True,
        ab_analytics_enabled=False,
        slack_enabled=True,
        sendblue_enabled=True,
        features=[
            "Up to 15 founder emails/day with warm-up protection",
            "Custom outreach playbooks & auto-highlighted previews",
            "60-second Reply Prep Briefs & PDF resume attachments",
        ],
    ),
    PlanTier.GROWTH: PlanEntitlement(
        tier=PlanTier.GROWTH,
        name="Growth / Product Marketing",
        price_display="$39",
        billing_interval="month",
        daily_send_limit=PLAN_DAILY_SEND_CAPS[PlanTier.GROWTH],
        max_workspaces=5,
        gmail_send_enabled=True,
        followups_enabled=True,
        custom_playbooks_enabled=True,
        reply_prep_enabled=True,
        ab_analytics_enabled=True,
        slack_enabled=True,
        sendblue_enabled=True,
        features=[
            "Multi-campaign workspaces (Job Hunt + Product Marketing)",
            "Up to 30 emails/day with intent trigger feeds",
            "Playbook A/B reply analytics, Slack & iMessage/RCS copilot",
        ],
    ),
}


JOB_PLAN_TIERS: tuple[PlanTier, ...] = (
    PlanTier.FREE,
    PlanTier.WEEKLY_SPRINT,
    PlanTier.JOB_PRO,
)

MARKETING_PLAN_TIERS: tuple[PlanTier, ...] = (
    PlanTier.FREE,
    PlanTier.WEEKLY_SPRINT,
    PlanTier.GROWTH,
)

JOB_PLAN_ENTITLEMENTS: dict[PlanTier, PlanEntitlement] = {
    PlanTier.FREE: PlanEntitlement(
        tier=PlanTier.FREE,
        name="Free",
        price_display="$0",
        billing_interval="forever",
        daily_send_limit=PLAN_DAILY_SEND_CAPS[PlanTier.FREE],
        max_workspaces=1,
        gmail_send_enabled=False,
        followups_enabled=False,
        custom_playbooks_enabled=False,
        reply_prep_enabled=False,
        ab_analytics_enabled=False,
        slack_enabled=False,
        sendblue_enabled=False,
        features=[
            "Daily matched startups & verified founder names",
            "1 copy-paste personalized draft/day (no automated Gmail send)",
        ],
    ),
    PlanTier.WEEKLY_SPRINT: PlanEntitlement(
        tier=PlanTier.WEEKLY_SPRINT,
        name="Weekly Sprint",
        price_display="$7",
        billing_interval="week",
        daily_send_limit=PLAN_DAILY_SEND_CAPS[PlanTier.WEEKLY_SPRINT],
        max_workspaces=1,
        gmail_send_enabled=True,
        followups_enabled=True,
        custom_playbooks_enabled=False,
        reply_prep_enabled=True,
        ab_analytics_enabled=False,
        slack_enabled=True,
        sendblue_enabled=True,
        features=[
            "10 founder emails/day via your real Gmail",
            "3 / 4 / 5-day automated in-thread follow-ups",
            "Voice note edits & 1-tap approval cards",
        ],
    ),
    PlanTier.JOB_PRO: PlanEntitlement(
        tier=PlanTier.JOB_PRO,
        name="Job Seeker Pro",
        price_display="$19",
        billing_interval="month",
        daily_send_limit=PLAN_DAILY_SEND_CAPS[PlanTier.JOB_PRO],
        max_workspaces=2,
        gmail_send_enabled=True,
        followups_enabled=True,
        custom_playbooks_enabled=True,
        reply_prep_enabled=True,
        ab_analytics_enabled=False,
        slack_enabled=True,
        sendblue_enabled=True,
        features=[
            "Up to 15 founder emails/day with warm-up protection",
            "Custom outreach playbooks & auto-highlighted previews",
            "60-second Reply Prep Briefs & tailored PDF resume attachments",
        ],
    ),
}

MARKETING_PLAN_ENTITLEMENTS: dict[PlanTier, PlanEntitlement] = {
    PlanTier.FREE: PlanEntitlement(
        tier=PlanTier.FREE,
        name="Free",
        price_display="$0",
        billing_interval="forever",
        daily_send_limit=PLAN_DAILY_SEND_CAPS[PlanTier.FREE],
        max_workspaces=1,
        gmail_send_enabled=False,
        followups_enabled=False,
        custom_playbooks_enabled=False,
        reply_prep_enabled=False,
        ab_analytics_enabled=False,
        slack_enabled=False,
        sendblue_enabled=False,
        features=[
            "Daily buying-signal matches & verified buyer names",
            "1 copy-paste signal-led draft/day (no automated Gmail send)",
        ],
    ),
    PlanTier.WEEKLY_SPRINT: PlanEntitlement(
        tier=PlanTier.WEEKLY_SPRINT,
        name="Launch Sprint",
        price_display="$7",
        billing_interval="week",
        daily_send_limit=PLAN_DAILY_SEND_CAPS[PlanTier.WEEKLY_SPRINT],
        max_workspaces=1,
        gmail_send_enabled=True,
        followups_enabled=True,
        custom_playbooks_enabled=False,
        reply_prep_enabled=True,
        ab_analytics_enabled=False,
        slack_enabled=True,
        sendblue_enabled=True,
        features=[
            "10 buyer emails/day via your real Gmail",
            "3 / 4 / 5-day fresh case-study follow-ups",
            "Voice note edits & 1-tap approval cards",
        ],
    ),
    PlanTier.GROWTH: PlanEntitlement(
        tier=PlanTier.GROWTH,
        name="GTM Growth",
        price_display="$39",
        billing_interval="month",
        daily_send_limit=PLAN_DAILY_SEND_CAPS[PlanTier.GROWTH],
        max_workspaces=5,
        gmail_send_enabled=True,
        followups_enabled=True,
        custom_playbooks_enabled=True,
        reply_prep_enabled=True,
        ab_analytics_enabled=True,
        slack_enabled=True,
        sendblue_enabled=True,
        features=[
            "Up to 5 GTM campaign workspaces",
            "Up to 30 emails/day with launch & hiring intent feeds",
            "Playbook A/B reply analytics, Slack & iMessage/RCS copilot",
        ],
    ),
}


def get_product_plan_tiers(product_line: ProductLine) -> tuple[PlanTier, ...]:
    """Return allowed PlanTiers for a product line."""
    if product_line == ProductLine.JOB_SEEKER:
        return JOB_PLAN_TIERS
    if product_line == ProductLine.PRODUCT_MARKETER:
        return MARKETING_PLAN_TIERS
    return tuple(PlanTier)


def is_plan_allowed_for_product(tier: PlanTier, product_line: ProductLine) -> bool:
    """Return True if PlanTier is offered on the given product line."""
    return tier in get_product_plan_tiers(product_line)


def get_product_plan_entitlement(
    tier: PlanTier,
    product_line: ProductLine = ProductLine.ALL,
) -> PlanEntitlement:
    """Return product-scoped PlanEntitlement (clamping cross-product tiers to FREE)."""
    if product_line == ProductLine.JOB_SEEKER:
        return JOB_PLAN_ENTITLEMENTS.get(tier, JOB_PLAN_ENTITLEMENTS[PlanTier.FREE])
    if product_line == ProductLine.PRODUCT_MARKETER:
        return MARKETING_PLAN_ENTITLEMENTS.get(tier, MARKETING_PLAN_ENTITLEMENTS[PlanTier.FREE])
    return PLAN_ENTITLEMENTS[tier]


def get_product_plans(product_line: ProductLine = ProductLine.ALL) -> list[PlanEntitlement]:
    """Return ordered list of PlanEntitlements offered for a product line."""
    return [
        get_product_plan_entitlement(t, product_line) for t in get_product_plan_tiers(product_line)
    ]


def get_plan_entitlement(tier: PlanTier) -> PlanEntitlement:
    """Return immutable entitlement config for a PlanTier."""
    return PLAN_ENTITLEMENTS[tier]


def should_downgrade_to_free(status: SubscriptionStatus) -> bool:
    """Return True when a subscription status removes paid sending privileges."""
    return status in {
        SubscriptionStatus.CANCELLED,
        SubscriptionStatus.EXPIRED,
        SubscriptionStatus.PAUSED,
    }


def resolve_plan_tier_from_hint(
    raw_value: str | None,
    *,
    product_map: dict[str, PlanTier] | None = None,
) -> PlanTier | None:
    """Resolve a PlanTier from an explicit tier string or provider product/price ID."""
    if not raw_value or not raw_value.strip():
        return None
    cleaned = raw_value.strip()
    if product_map and cleaned in product_map:
        return product_map[cleaned]

    normalized = cleaned.upper().replace("-", "_").replace(" ", "_")
    alias_map: dict[str, PlanTier] = {
        "FREE": PlanTier.FREE,
        "WEEKLY": PlanTier.WEEKLY_SPRINT,
        "WEEKLY_SPRINT": PlanTier.WEEKLY_SPRINT,
        "SPRINT": PlanTier.WEEKLY_SPRINT,
        "JOB_PRO": PlanTier.JOB_PRO,
        "JOB_SEEKER_PRO": PlanTier.JOB_PRO,
        "PRO": PlanTier.JOB_PRO,
        "GROWTH": PlanTier.GROWTH,
        "PRODUCT_MARKETING": PlanTier.GROWTH,
    }
    return alias_map.get(normalized)


class BillingSubscriptionRecord(BaseModel):
    """Persisted tenant subscription state synchronized from MoR webhooks."""

    model_config = ConfigDict(extra="forbid")

    user_id: str = Field(min_length=1)
    provider: BillingProvider
    customer_id: str | None = None
    subscription_id: str | None = None
    plan_tier: PlanTier = PlanTier.FREE
    status: SubscriptionStatus = SubscriptionStatus.ACTIVE
    current_period_end: datetime | None = None
    cancel_at_period_end: bool = False
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class BillingWebhookEvent(BaseModel):
    """Normalized Merchant of Record webhook payload."""

    model_config = ConfigDict(extra="forbid")

    provider: BillingProvider
    event_id: str = Field(min_length=1)
    event_type: str = Field(min_length=1)
    user_id: str | None = None
    customer_email: str | None = None
    customer_id: str | None = None
    subscription_id: str | None = None
    plan_tier: PlanTier | None = None
    status: SubscriptionStatus
    current_period_end: datetime | None = None
    cancel_at_period_end: bool = False
    raw_payload: dict[str, Any] = Field(default_factory=dict)


class CheckoutSessionResult(BaseModel):
    """Checkout link returned to the Web App front-door."""

    model_config = ConfigDict(extra="forbid")

    provider: BillingProvider
    plan_tier: PlanTier
    session_id: str
    checkout_url: str
    ppp_applied: bool = False
