"""Pure domain enumerations for workspaces, plans, rules, leads, and email threads."""

from __future__ import annotations

from enum import StrEnum


class WorkspaceMode(StrEnum):
    """Operating mode of a tenant workspace."""

    JOB_HUNT = "JOB_HUNT"
    PRODUCT_MARKETING = "PRODUCT_MARKETING"


class ProductLine(StrEnum):
    """Product deployment specialization isolating Job Seekers vs Product Marketers."""

    ALL = "all"
    JOB_SEEKER = "job_seeker"
    PRODUCT_MARKETER = "product_marketer"

    @property
    def workspace_mode(self) -> WorkspaceMode | None:
        """Return the enforced WorkspaceMode for single-product stacks, or None for ALL."""
        if self == ProductLine.JOB_SEEKER:
            return WorkspaceMode.JOB_HUNT
        if self == ProductLine.PRODUCT_MARKETER:
            return WorkspaceMode.PRODUCT_MARKETING
        return None


class PlanTier(StrEnum):
    """Subscription entitlement tiers."""

    FREE = "FREE"
    WEEKLY_SPRINT = "WEEKLY_SPRINT"
    JOB_PRO = "JOB_PRO"
    GROWTH = "GROWTH"


class RuleCategory(StrEnum):
    """Overwrite-only preference slots ('Rules That Replace')."""

    TONE = "tone"
    LENGTH = "length"
    EXCLUSIONS = "exclusions"
    CTA_STYLE = "cta_style"
    SIGN_OFF = "sign_off"
    ATTACH_RESUME_PDF = "attach_resume_pdf"
    DAILY_CAP = "daily_cap"


class EmployeeBand(StrEnum):
    """Target company size bands for role routing."""

    BAND_1_30 = "1-30"
    BAND_31_200 = "31-200"
    BAND_200_PLUS = "200+"


class VerificationStatus(StrEnum):
    """Email deliverability verification state for shared contacts."""

    VERIFIED = "VERIFIED"
    CATCH_ALL = "CATCH_ALL"
    INVALID = "INVALID"
    UNVERIFIED = "UNVERIFIED"


class LeadStatus(StrEnum):
    """Lifecycle status of a tenant-to-startup match."""

    RETRYING_CONTACT = "RETRYING_CONTACT"
    DRAFT_READY = "DRAFT_READY"
    SENT = "SENT"
    SKIPPED = "SKIPPED"
    BOUNCED = "BOUNCED"


class EmailThreadStatus(StrEnum):
    """Layer 3 Gmail thread monitoring state machine."""

    ACTIVE = "ACTIVE"
    REPLIED = "REPLIED"
    USER_HANDLING = "USER_HANDLING"
    OOO_PAUSED = "OOO_PAUSED"
    BOUNCED = "BOUNCED"
    COMPLETED = "COMPLETED"


class OAuthProvider(StrEnum):
    """Supported OAuth providers stored encrypted at rest."""

    GOOGLE_GMAIL = "GOOGLE_GMAIL"
    GOOGLE_CALENDAR = "GOOGLE_CALENDAR"


class ProofCategory(StrEnum):
    """Category of an atomic Layer 2 Proof Card."""

    PROJECT = "project"
    EXPERIENCE = "experience"
    METRIC = "metric"
    CASE_STUDY = "case_study"
    PRODUCT_CAPABILITY = "product_capability"
    PUBLICATION = "publication"


class SeniorityLevel(StrEnum):
    """Normalized candidate and role seniority tiers for eligibility gating."""

    INTERN = "intern"
    NEW_GRAD = "new_grad"
    EARLY_CAREER = "early_career"
    MID = "mid"
    SENIOR = "senior"
    STAFF_PLUS = "staff_plus"


class AdminRole(StrEnum):
    """Role-based access control roles for the isolated Admin Control Plane."""

    SUPER_ADMIN = "SUPER_ADMIN"
    SUPPORT = "SUPPORT"
    OPS = "OPS"


class FeatureFlagScope(StrEnum):
    """Scope of a persistent kill switch or feature flag."""

    GLOBAL = "GLOBAL"
    TENANT = "TENANT"


class BillingWebhookStatus(StrEnum):
    """Lifecycle states for MoR billing webhook events."""

    CLAIMED = "CLAIMED"
    PROCESSED = "PROCESSED"
    FAILED = "FAILED"
    RETRYING = "RETRYING"
    IGNORED_UNMATCHED_USER = "IGNORED_UNMATCHED_USER"
    IGNORED_USER_MISSING = "IGNORED_USER_MISSING"


class ReferralLedgerStatus(StrEnum):
    """Moderation and payout lifecycle states for referral ledger entries."""

    PENDING = "PENDING"
    CREDITED = "CREDITED"
    APPROVED = "APPROVED"
    FLAGGED = "FLAGGED"
    VOIDED = "VOIDED"
    PAID = "PAID"


class ImpersonationMode(StrEnum):
    """Scoped customer impersonation access levels."""

    READ_ONLY = "READ_ONLY"
    ELEVATED = "ELEVATED"
