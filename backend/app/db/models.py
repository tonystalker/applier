"""Multi-tenant relational + pgvector ORM models covering all 3 memory layers."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    event,
    func,
)
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, JSONBCompat, StringArrayCompat, TimestampMixin
from app.domain.enums import (
    AdminRole,
    EmailThreadStatus,
    FeatureFlagScope,
    LeadStatus,
    PlanTier,
    ReferralLedgerStatus,
    VerificationStatus,
    WorkspaceMode,
)

EMBEDDING_DIMENSIONS = 1536


class User(TimestampMixin, Base):
    """Registered SaaS user account (tenant root)."""

    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email: Mapped[str | None] = mapped_column(String(320), unique=True, nullable=True, index=True)
    full_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    plan_tier: Mapped[str] = mapped_column(String(32), default=PlanTier.FREE.value, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    referral_code: Mapped[str | None] = mapped_column(
        String(32), unique=True, nullable=True, index=True
    )
    referred_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    bonus_days_balance: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    last_ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)

    workspaces: Mapped[list[Workspace]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    oauth_credentials: Mapped[list[OAuthCredential]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    billing_subscriptions: Mapped[list[BillingSubscription]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )


class Workspace(TimestampMixin, Base):
    """Tenant workspace configured for Job Hunt or Product Marketing outreach."""

    __tablename__ = "workspaces"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    mode: Mapped[str] = mapped_column(
        String(32), default=WorkspaceMode.JOB_HUNT.value, nullable=False
    )
    timezone: Mapped[str] = mapped_column(String(64), default="UTC", nullable=False)
    daily_cap: Mapped[int] = mapped_column(Integer, default=10, nullable=False)
    warmup_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    warmup_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    user: Mapped[User] = relationship(back_populates="workspaces")
    rules: Mapped[list[UserRule]] = relationship(
        back_populates="workspace", cascade="all, delete-orphan"
    )


class OAuthCredential(TimestampMixin, Base):
    """Encrypted OAuth2 credentials (Gmail & Google Calendar) per user."""

    __tablename__ = "oauth_credentials"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "provider",
            "account_email",
            name="uq_oauth_credentials_user_provider_email",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    account_email: Mapped[str] = mapped_column(String(320), nullable=False)
    encrypted_access_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    encrypted_refresh_token: Mapped[str] = mapped_column(Text, nullable=False)
    scopes: Mapped[list[str]] = mapped_column(StringArrayCompat, default=list, nullable=False)
    token_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    user: Mapped[User] = relationship(back_populates="oauth_credentials")


class UserRule(TimestampMixin, Base):
    """Categorized rule slot enforcing overwrite-in-place semantics ('Rules That Replace')."""

    __tablename__ = "user_rules"
    __table_args__ = (
        UniqueConstraint("workspace_id", "category", name="uq_user_rules_workspace_category"),
        Index("ix_user_rules_user_workspace", "user_id", "workspace_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    category: Mapped[str] = mapped_column(String(64), nullable=False)
    rule_value: Mapped[str] = mapped_column(Text, nullable=False)

    workspace: Mapped[Workspace] = relationship(back_populates="rules")


class EmailType(TimestampMixin, Base):
    """Reusable custom outreach playbook definition (JSON config)."""

    __tablename__ = "email_types"
    __table_args__ = (
        UniqueConstraint("workspace_id", "slug", name="uq_email_types_workspace_slug"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    config_json: Mapped[dict[str, Any]] = mapped_column(JSONBCompat, default=dict, nullable=False)
    is_system: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class SharedStartup(TimestampMixin, Base):
    """Global centrally enriched startup cache shared across tenants."""

    __tablename__ = "shared_startups"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    domain: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    company_name: Mapped[str] = mapped_column(String(200), nullable=False)
    website_url: Mapped[str] = mapped_column(String(500), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    funding_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    funding_stage: Mapped[str | None] = mapped_column(String(64), nullable=True)
    employee_band: Mapped[str | None] = mapped_column(String(16), nullable=True)
    required_seniority: Mapped[str | None] = mapped_column(String(32), nullable=True)
    min_years_experience: Mapped[float | None] = mapped_column(Float, nullable=True)
    target_roles: Mapped[list[str] | None] = mapped_column(
        StringArrayCompat, default=list, nullable=True
    )
    remote_ok: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    signal_source: Mapped[str | None] = mapped_column(String(64), nullable=True)
    signal_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    raw_metadata: Mapped[dict[str, Any]] = mapped_column(JSONBCompat, default=dict, nullable=False)
    summary_embedding: Mapped[list[float] | None] = mapped_column(
        Vector(EMBEDDING_DIMENSIONS), nullable=True
    )
    last_enriched_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    contacts: Mapped[list[SharedContact]] = relationship(
        back_populates="startup", cascade="all, delete-orphan"
    )


class SharedContact(TimestampMixin, Base):
    """Verified decision-maker contact tied to a shared startup with mandatory source URL."""

    __tablename__ = "shared_contacts"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    startup_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("shared_startups.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    full_name: Mapped[str] = mapped_column(String(200), nullable=False)
    role_title: Mapped[str | None] = mapped_column(String(160), nullable=True)
    contact_email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False, index=True)
    email_source: Mapped[str] = mapped_column(String(500), nullable=False)
    verification_status: Mapped[str] = mapped_column(
        String(32), default=VerificationStatus.UNVERIFIED.value, nullable=False
    )
    is_bounced: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    linkedin_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    x_handle: Mapped[str | None] = mapped_column(String(100), nullable=True)
    last_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    startup: Mapped[SharedStartup] = relationship(back_populates="contacts")


class Lead(TimestampMixin, Base):
    """Tenant-to-startup match record driving discovery, contact retry, and HITL approval."""

    __tablename__ = "leads"
    __table_args__ = (
        UniqueConstraint("workspace_id", "startup_id", name="uq_leads_workspace_startup"),
        Index("ix_leads_user_workspace_status", "user_id", "workspace_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    startup_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("shared_startups.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    contact_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("shared_contacts.id", ondelete="SET NULL"), nullable=True
    )
    match_score: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    match_reason: Mapped[str] = mapped_column(Text, default="", nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), default=LeadStatus.RETRYING_CONTACT.value, nullable=False, index=True
    )
    retry_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    langgraph_thread_id: Mapped[str | None] = mapped_column(String(128), unique=True, nullable=True)


class EmailThread(TimestampMixin, Base):
    """Layer 3 Application & Outreach Ledger tracking active Gmail threads."""

    __tablename__ = "email_threads"
    __table_args__ = (
        Index(
            "ix_email_threads_workspace_status_followup",
            "workspace_id",
            "status",
            "next_followup_at",
        ),
        Index("ix_email_threads_user_workspace", "user_id", "workspace_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    lead_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("leads.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    startup_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("shared_startups.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    contact_email: Mapped[str] = mapped_column(String(320), nullable=False, index=True)
    gmail_thread_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    last_message_id_header: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_checked_msg_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    email_type_slug: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    subject: Mapped[str] = mapped_column(String(500), nullable=False)
    proof_points_used: Mapped[list[str]] = mapped_column(
        StringArrayCompat, default=list, nullable=False
    )
    followup_step: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    next_followup_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    ooo_return_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(
        String(32), default=EmailThreadStatus.ACTIVE.value, nullable=False, index=True
    )
    pitch_summary_embedding: Mapped[list[float] | None] = mapped_column(
        Vector(EMBEDDING_DIMENSIONS), nullable=True
    )

    sent_emails: Mapped[list[SentEmail]] = relationship(
        back_populates="thread", cascade="all, delete-orphan"
    )


class SentEmail(TimestampMixin, Base):
    """Immutable Layer 3 audit log of every email dispatched through Gmail."""

    __tablename__ = "sent_emails"
    __table_args__ = (Index("ix_sent_emails_thread_step", "thread_id", "sequence_step"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    thread_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("email_threads.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    gmail_message_id: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    rfc_message_id_header: Mapped[str] = mapped_column(String(255), nullable=False)
    recipient_email: Mapped[str] = mapped_column(String(320), nullable=False)
    email_type_slug: Mapped[str | None] = mapped_column(String(64), nullable=True)
    subject: Mapped[str] = mapped_column(String(500), nullable=False)
    plain_body: Mapped[str] = mapped_column(Text, nullable=False)
    proof_points_used: Mapped[list[str]] = mapped_column(
        StringArrayCompat, default=list, nullable=False
    )
    sequence_step: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    has_resume_attachment: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    thread: Mapped[EmailThread] = relationship(back_populates="sent_emails")


class FounderSaturationLog(TimestampMixin, Base):
    """Tracks per-founder outreach matches to enforce the 14-day anti-spam saturation cap."""

    __tablename__ = "founder_saturation_log"
    __table_args__ = (
        UniqueConstraint("contact_id", "user_id", name="uq_founder_saturation_contact_user"),
        Index("ix_founder_saturation_email_matched", "contact_email", "matched_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    contact_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("shared_contacts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    contact_email: Mapped[str] = mapped_column(String(320), nullable=False, index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    lead_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("leads.id", ondelete="CASCADE"), nullable=False
    )
    matched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class BillingSubscription(TimestampMixin, Base):
    """Durable Merchant of Record (Dodo / Paddle) subscription state per user and provider."""

    __tablename__ = "billing_subscriptions"
    __table_args__ = (
        UniqueConstraint("user_id", "provider", name="uq_billing_subscriptions_user_provider"),
        Index("ix_billing_subscriptions_provider_sub", "provider", "subscription_id"),
        Index("ix_billing_subscriptions_provider_cust", "provider", "customer_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    customer_id: Mapped[str | None] = mapped_column(String(160), nullable=True)
    subscription_id: Mapped[str | None] = mapped_column(String(160), nullable=True)
    plan_tier: Mapped[str] = mapped_column(String(32), default=PlanTier.FREE.value, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    current_period_end: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    cancel_at_period_end: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    user: Mapped[User] = relationship(back_populates="billing_subscriptions")


class BillingWebhookEventLog(TimestampMixin, Base):
    """Durable idempotency and audit log for processed MoR billing webhooks."""

    __tablename__ = "billing_webhook_events"
    __table_args__ = (
        UniqueConstraint(
            "provider",
            "event_id",
            name="uq_billing_webhook_events_provider_event",
        ),
        Index("ix_billing_webhook_events_status_received", "status", "received_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    event_id: Mapped[str] = mapped_column(String(255), nullable=False)
    event_type: Mapped[str] = mapped_column(String(120), default="webhook", nullable=False)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    payload_json: Mapped[dict[str, Any] | None] = mapped_column(JSONBCompat, nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="claimed", nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    received_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
        nullable=True,
    )
    processed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ReferralRedemption(TimestampMixin, Base):
    """Tracks referral deep-link redemptions and bonus free days credited to both parties."""

    __tablename__ = "referral_redemptions"
    __table_args__ = (
        UniqueConstraint("referee_user_id", name="uq_referral_redemptions_referee_user_id"),
        Index("ix_referral_redemptions_referrer", "referrer_user_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    referrer_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    referee_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    referral_code: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    referrer_bonus_days: Mapped[int] = mapped_column(Integer, nullable=False)
    referee_bonus_days: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="credited", nullable=False)


class AdminUser(Base):
    """Isolated internal operator account for Admin Control Plane & RBAC."""

    __tablename__ = "admin_users"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False, index=True)
    role: Mapped[str] = mapped_column(String(32), default=AdminRole.SUPPORT.value, nullable=False)
    totp_secret_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
        nullable=False,
    )


class AuditLog(Base):
    """Append-only immutable audit log of every mutating admin operation."""

    __tablename__ = "audit_logs"
    __table_args__ = (Index("ix_audit_logs_target", "target_type", "target_id"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    actor_admin_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("admin_users.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    action: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    target_type: Mapped[str] = mapped_column(String(64), nullable=False)
    target_id: Mapped[str] = mapped_column(String(160), nullable=False)
    before_state_json: Mapped[Any | None] = mapped_column(JSONBCompat, nullable=True)
    after_state_json: Mapped[Any | None] = mapped_column(JSONBCompat, nullable=True)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
        nullable=False,
        index=True,
    )


class FeatureFlag(Base):
    """Operational feature flags and global/tenant emergency kill switches."""

    __tablename__ = "feature_flags"
    __table_args__ = (
        CheckConstraint(
            "(scope = 'GLOBAL' AND tenant_id IS NULL) OR "
            "(scope = 'TENANT' AND tenant_id IS NOT NULL)",
            name="scope_tenant_consistency",
        ),
    )

    flag_key: Mapped[str] = mapped_column(String(120), primary_key=True)
    scope: Mapped[str] = mapped_column(
        String(16), default=FeatureFlagScope.GLOBAL.value, nullable=False
    )
    tenant_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    config_json: Mapped[dict[str, Any] | None] = mapped_column(JSONBCompat, nullable=True)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("admin_users.id", ondelete="SET NULL"),
        nullable=True,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        server_default=func.now(),
        nullable=False,
    )


class TenantQuotaOverride(Base):
    """Operator overrides for tenant daily send cap, trial expiry, mode & suspension."""

    __tablename__ = "tenant_quota_overrides"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    daily_send_cap_override: Mapped[int | None] = mapped_column(Integer, nullable=True)
    trial_expires_at_override: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    workspace_mode_override: Mapped[str | None] = mapped_column(String(32), nullable=True)
    is_suspended: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    suspension_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        server_default=func.now(),
        nullable=False,
    )


class ReferralLedger(Base):
    """Admin-auditable referral commission and fraud-detection ledger."""

    __tablename__ = "referral_ledger"
    __table_args__ = (
        Index("ix_referral_ledger_referrer_created", "referrer_tenant_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    referrer_tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    referred_tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    referral_code: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    status: Mapped[str] = mapped_column(
        String(32),
        default=ReferralLedgerStatus.CREDITED.value,
        server_default=ReferralLedgerStatus.CREDITED.value,
        nullable=False,
        index=True,
    )
    commission_cents: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    fraud_flags_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONBCompat, default=list, nullable=False
    )
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
        nullable=False,
        index=True,
    )


def _install_audit_log_immutability_triggers(
    target: Any,
    connection: Connection,
    **_: Any,
) -> None:
    """Install database-level append-only triggers blocking UPDATE and DELETE on audit_logs."""
    _ = target
    dialect_name = connection.dialect.name
    if dialect_name == "sqlite":
        connection.exec_driver_sql(
            """
            CREATE TRIGGER IF NOT EXISTS trg_audit_logs_no_update
            BEFORE UPDATE ON audit_logs
            BEGIN
                SELECT RAISE(ABORT, 'audit_logs is append-only: UPDATE is forbidden');
            END;
            """
        )
        connection.exec_driver_sql(
            """
            CREATE TRIGGER IF NOT EXISTS trg_audit_logs_no_delete
            BEFORE DELETE ON audit_logs
            BEGIN
                SELECT RAISE(ABORT, 'audit_logs is append-only: DELETE is forbidden');
            END;
            """
        )
    elif dialect_name == "postgresql":
        connection.exec_driver_sql(
            """
            CREATE OR REPLACE FUNCTION prevent_audit_logs_mutation()
            RETURNS trigger AS $$
            BEGIN
                RAISE EXCEPTION 'audit_logs is append-only: % operations are forbidden', TG_OP;
            END;
            $$ LANGUAGE plpgsql;
            """
        )
        connection.exec_driver_sql("DROP TRIGGER IF EXISTS trg_audit_logs_immutable ON audit_logs;")
        connection.exec_driver_sql(
            """
            CREATE TRIGGER trg_audit_logs_immutable
            BEFORE UPDATE OR DELETE ON audit_logs
            FOR EACH ROW EXECUTE FUNCTION prevent_audit_logs_mutation();
            """
        )


event.listen(AuditLog.__table__, "after_create", _install_audit_log_immutability_triggers)
