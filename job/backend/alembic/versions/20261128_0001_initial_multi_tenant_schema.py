"""Initial multi-tenant schema for 3-layer memory, shared startups, and outreach ledger.

Revision ID: 20261128_0001
Revises:
Create Date: 2026-11-28 18:10:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import pgvector.sqlalchemy
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "20261128_0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=True),
        sa.Column("full_name", sa.String(length=200), nullable=True),
        sa.Column("plan_tier", sa.String(length=32), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
    )
    op.create_index(op.f("ix_users_email"), "users", ["email"], unique=True)

    op.create_table(
        "shared_startups",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("domain", sa.String(length=255), nullable=False),
        sa.Column("company_name", sa.String(length=200), nullable=False),
        sa.Column("website_url", sa.String(length=500), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("funding_summary", sa.Text(), nullable=True),
        sa.Column("funding_stage", sa.String(length=64), nullable=True),
        sa.Column("employee_band", sa.String(length=16), nullable=True),
        sa.Column("signal_source", sa.String(length=64), nullable=True),
        sa.Column("signal_url", sa.String(length=500), nullable=True),
        sa.Column(
            "raw_metadata",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.Column(
            "summary_embedding",
            pgvector.sqlalchemy.vector.VECTOR(dim=1536),
            nullable=True,
        ),
        sa.Column("last_enriched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_shared_startups")),
    )
    op.create_index(op.f("ix_shared_startups_domain"), "shared_startups", ["domain"], unique=True)

    op.create_table(
        "workspaces",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("mode", sa.String(length=32), nullable=False),
        sa.Column("timezone", sa.String(length=64), nullable=False),
        sa.Column("daily_cap", sa.Integer(), nullable=False),
        sa.Column("warmup_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("warmup_enabled", sa.Boolean(), nullable=False),
        sa.Column("is_default", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_workspaces_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workspaces")),
    )
    op.create_index(op.f("ix_workspaces_user_id"), "workspaces", ["user_id"], unique=False)

    op.create_table(
        "oauth_credentials",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("account_email", sa.String(length=320), nullable=False),
        sa.Column("encrypted_access_token", sa.Text(), nullable=True),
        sa.Column("encrypted_refresh_token", sa.Text(), nullable=False),
        sa.Column(
            "scopes",
            sa.JSON().with_variant(postgresql.ARRAY(sa.String()), "postgresql"),
            nullable=False,
        ),
        sa.Column("token_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_oauth_credentials_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_oauth_credentials")),
        sa.UniqueConstraint(
            "user_id",
            "provider",
            "account_email",
            name="uq_oauth_credentials_user_provider_email",
        ),
    )
    op.create_index(
        op.f("ix_oauth_credentials_user_id"),
        "oauth_credentials",
        ["user_id"],
        unique=False,
    )

    op.create_table(
        "shared_contacts",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("startup_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("full_name", sa.String(length=200), nullable=False),
        sa.Column("role_title", sa.String(length=160), nullable=True),
        sa.Column("contact_email", sa.String(length=320), nullable=False),
        sa.Column("email_source", sa.String(length=500), nullable=False),
        sa.Column("verification_status", sa.String(length=32), nullable=False),
        sa.Column("is_bounced", sa.Boolean(), nullable=False),
        sa.Column("linkedin_url", sa.String(length=500), nullable=True),
        sa.Column("x_handle", sa.String(length=100), nullable=True),
        sa.Column("last_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["startup_id"],
            ["shared_startups.id"],
            name=op.f("fk_shared_contacts_startup_id_shared_startups"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_shared_contacts")),
    )
    op.create_index(
        op.f("ix_shared_contacts_contact_email"),
        "shared_contacts",
        ["contact_email"],
        unique=True,
    )
    op.create_index(
        op.f("ix_shared_contacts_is_bounced"),
        "shared_contacts",
        ["is_bounced"],
        unique=False,
    )
    op.create_index(
        op.f("ix_shared_contacts_startup_id"),
        "shared_contacts",
        ["startup_id"],
        unique=False,
    )

    op.create_table(
        "user_rules",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("category", sa.String(length=64), nullable=False),
        sa.Column("rule_value", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_user_rules_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_user_rules_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_rules")),
        sa.UniqueConstraint("workspace_id", "category", name="uq_user_rules_workspace_category"),
    )
    op.create_index(op.f("ix_user_rules_user_id"), "user_rules", ["user_id"], unique=False)
    op.create_index(
        "ix_user_rules_user_workspace", "user_rules", ["user_id", "workspace_id"], unique=False
    )
    op.create_index(
        op.f("ix_user_rules_workspace_id"), "user_rules", ["workspace_id"], unique=False
    )

    op.create_table(
        "email_types",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("slug", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column(
            "config_json",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.Column("is_system", sa.Boolean(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_email_types_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_email_types")),
        sa.UniqueConstraint("workspace_id", "slug", name="uq_email_types_workspace_slug"),
    )
    op.create_index(
        op.f("ix_email_types_workspace_id"), "email_types", ["workspace_id"], unique=False
    )

    op.create_table(
        "leads",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("startup_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("contact_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("match_score", sa.Float(), nullable=False),
        sa.Column("match_reason", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("retry_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("langgraph_thread_id", sa.String(length=128), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["contact_id"],
            ["shared_contacts.id"],
            name=op.f("fk_leads_contact_id_shared_contacts"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["startup_id"],
            ["shared_startups.id"],
            name=op.f("fk_leads_startup_id_shared_startups"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_leads_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_leads_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_leads")),
        sa.UniqueConstraint("langgraph_thread_id", name=op.f("uq_leads_langgraph_thread_id")),
        sa.UniqueConstraint("workspace_id", "startup_id", name="uq_leads_workspace_startup"),
    )
    op.create_index(op.f("ix_leads_startup_id"), "leads", ["startup_id"], unique=False)
    op.create_index(op.f("ix_leads_status"), "leads", ["status"], unique=False)
    op.create_index(op.f("ix_leads_user_id"), "leads", ["user_id"], unique=False)
    op.create_index(
        "ix_leads_user_workspace_status", "leads", ["user_id", "workspace_id", "status"]
    )
    op.create_index(op.f("ix_leads_workspace_id"), "leads", ["workspace_id"], unique=False)

    op.create_table(
        "email_threads",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("lead_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("startup_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("contact_email", sa.String(length=320), nullable=False),
        sa.Column("gmail_thread_id", sa.String(length=128), nullable=False),
        sa.Column("last_message_id_header", sa.String(length=255), nullable=True),
        sa.Column("last_checked_msg_id", sa.String(length=128), nullable=True),
        sa.Column("subject", sa.String(length=500), nullable=False),
        sa.Column(
            "proof_points_used",
            sa.JSON().with_variant(postgresql.ARRAY(sa.String()), "postgresql"),
            nullable=False,
        ),
        sa.Column("followup_step", sa.Integer(), nullable=False),
        sa.Column("next_followup_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ooo_return_date", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column(
            "pitch_summary_embedding",
            pgvector.sqlalchemy.vector.VECTOR(dim=1536),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["lead_id"],
            ["leads.id"],
            name=op.f("fk_email_threads_lead_id_leads"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["startup_id"],
            ["shared_startups.id"],
            name=op.f("fk_email_threads_startup_id_shared_startups"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_email_threads_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_email_threads_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_email_threads")),
        sa.UniqueConstraint("lead_id", name=op.f("uq_email_threads_lead_id")),
    )
    op.create_index(
        op.f("ix_email_threads_contact_email"), "email_threads", ["contact_email"], unique=False
    )
    op.create_index(
        op.f("ix_email_threads_gmail_thread_id"),
        "email_threads",
        ["gmail_thread_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_email_threads_next_followup_at"),
        "email_threads",
        ["next_followup_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_email_threads_startup_id"), "email_threads", ["startup_id"], unique=False
    )
    op.create_index(op.f("ix_email_threads_status"), "email_threads", ["status"], unique=False)
    op.create_index(op.f("ix_email_threads_user_id"), "email_threads", ["user_id"], unique=False)
    op.create_index("ix_email_threads_user_workspace", "email_threads", ["user_id", "workspace_id"])
    op.create_index(
        op.f("ix_email_threads_workspace_id"), "email_threads", ["workspace_id"], unique=False
    )
    op.create_index(
        "ix_email_threads_workspace_status_followup",
        "email_threads",
        ["workspace_id", "status", "next_followup_at"],
    )

    op.create_table(
        "founder_saturation_log",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("contact_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("contact_email", sa.String(length=320), nullable=False),
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("lead_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("matched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["contact_id"],
            ["shared_contacts.id"],
            name=op.f("fk_founder_saturation_log_contact_id_shared_contacts"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["lead_id"],
            ["leads.id"],
            name=op.f("fk_founder_saturation_log_lead_id_leads"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_founder_saturation_log_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_founder_saturation_log")),
        sa.UniqueConstraint("contact_id", "user_id", name="uq_founder_saturation_contact_user"),
    )
    op.create_index(
        op.f("ix_founder_saturation_log_contact_email"),
        "founder_saturation_log",
        ["contact_email"],
        unique=False,
    )
    op.create_index(
        op.f("ix_founder_saturation_log_contact_id"),
        "founder_saturation_log",
        ["contact_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_founder_saturation_log_user_id"),
        "founder_saturation_log",
        ["user_id"],
        unique=False,
    )
    op.create_index(
        "ix_founder_saturation_email_matched",
        "founder_saturation_log",
        ["contact_email", "matched_at"],
    )

    op.create_table(
        "sent_emails",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("thread_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("gmail_message_id", sa.String(length=128), nullable=False),
        sa.Column("rfc_message_id_header", sa.String(length=255), nullable=False),
        sa.Column("recipient_email", sa.String(length=320), nullable=False),
        sa.Column("subject", sa.String(length=500), nullable=False),
        sa.Column("plain_body", sa.Text(), nullable=False),
        sa.Column(
            "proof_points_used",
            sa.JSON().with_variant(postgresql.ARRAY(sa.String()), "postgresql"),
            nullable=False,
        ),
        sa.Column("sequence_step", sa.Integer(), nullable=False),
        sa.Column("has_resume_attachment", sa.Boolean(), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["thread_id"],
            ["email_threads.id"],
            name=op.f("fk_sent_emails_thread_id_email_threads"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_sent_emails_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_sent_emails_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sent_emails")),
        sa.UniqueConstraint("gmail_message_id", name=op.f("uq_sent_emails_gmail_message_id")),
    )
    op.create_index("ix_sent_emails_thread_step", "sent_emails", ["thread_id", "sequence_step"])
    op.create_index(op.f("ix_sent_emails_thread_id"), "sent_emails", ["thread_id"], unique=False)
    op.create_index(op.f("ix_sent_emails_user_id"), "sent_emails", ["user_id"], unique=False)
    op.create_index(
        op.f("ix_sent_emails_workspace_id"), "sent_emails", ["workspace_id"], unique=False
    )


def downgrade() -> None:
    op.drop_table("sent_emails")
    op.drop_table("founder_saturation_log")
    op.drop_table("email_threads")
    op.drop_table("leads")
    op.drop_table("email_types")
    op.drop_table("user_rules")
    op.drop_table("shared_contacts")
    op.drop_table("oauth_credentials")
    op.drop_table("workspaces")
    op.drop_table("shared_startups")
    op.drop_table("users")
