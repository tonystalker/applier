"""Add Part A2 tenant quota overrides, referral ledger, and billing webhook queue columns.

Revision ID: 20261202_0005
Revises: 20261202_0004
Create Date: 2026-12-02 15:00:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "20261202_0005"
down_revision: str | Sequence[str] | None = "20261202_0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON_TYPE = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("last_ip_address", sa.String(length=64), nullable=True),
    )

    op.add_column(
        "billing_webhook_events",
        sa.Column("payload_json", _JSON_TYPE, nullable=True),
    )
    op.add_column(
        "billing_webhook_events",
        sa.Column("error_message", sa.Text(), nullable=True),
    )
    op.add_column(
        "billing_webhook_events",
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=True,
        ),
    )
    op.create_index(
        "ix_billing_webhook_events_status_received",
        "billing_webhook_events",
        ["status", "received_at"],
        unique=False,
    )

    op.create_table(
        "tenant_quota_overrides",
        sa.Column("tenant_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("daily_send_cap_override", sa.Integer(), nullable=True),
        sa.Column("trial_expires_at_override", sa.DateTime(timezone=True), nullable=True),
        sa.Column("workspace_mode_override", sa.String(length=32), nullable=True),
        sa.Column("is_suspended", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("suspension_reason", sa.String(length=500), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["users.id"],
            name=op.f("fk_tenant_quota_overrides_tenant_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("tenant_id", name=op.f("pk_tenant_quota_overrides")),
    )

    op.create_table(
        "referral_ledger",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("referrer_tenant_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("referred_tenant_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("referral_code", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), server_default="CREDITED", nullable=False),
        sa.Column("commission_cents", sa.Integer(), server_default="0", nullable=False),
        sa.Column("fraud_flags_json", _JSON_TYPE, nullable=False),
        sa.Column("ip_address", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["referred_tenant_id"],
            ["users.id"],
            name=op.f("fk_referral_ledger_referred_tenant_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["referrer_tenant_id"],
            ["users.id"],
            name=op.f("fk_referral_ledger_referrer_tenant_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_referral_ledger")),
    )
    op.create_index(
        op.f("ix_referral_ledger_created_at"), "referral_ledger", ["created_at"], unique=False
    )
    op.create_index(
        op.f("ix_referral_ledger_ip_address"), "referral_ledger", ["ip_address"], unique=False
    )
    op.create_index(
        op.f("ix_referral_ledger_referral_code"),
        "referral_ledger",
        ["referral_code"],
        unique=False,
    )
    op.create_index(
        op.f("ix_referral_ledger_referred_tenant_id"),
        "referral_ledger",
        ["referred_tenant_id"],
        unique=True,
    )
    op.create_index(
        "ix_referral_ledger_referrer_created",
        "referral_ledger",
        ["referrer_tenant_id", "created_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_referral_ledger_referrer_tenant_id"),
        "referral_ledger",
        ["referrer_tenant_id"],
        unique=False,
    )
    op.create_index(op.f("ix_referral_ledger_status"), "referral_ledger", ["status"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_referral_ledger_status"), table_name="referral_ledger")
    op.drop_index(op.f("ix_referral_ledger_referrer_tenant_id"), table_name="referral_ledger")
    op.drop_index("ix_referral_ledger_referrer_created", table_name="referral_ledger")
    op.drop_index(op.f("ix_referral_ledger_referred_tenant_id"), table_name="referral_ledger")
    op.drop_index(op.f("ix_referral_ledger_referral_code"), table_name="referral_ledger")
    op.drop_index(op.f("ix_referral_ledger_ip_address"), table_name="referral_ledger")
    op.drop_index(op.f("ix_referral_ledger_created_at"), table_name="referral_ledger")
    op.drop_table("referral_ledger")

    op.drop_table("tenant_quota_overrides")

    op.drop_index(
        "ix_billing_webhook_events_status_received",
        table_name="billing_webhook_events",
    )
    op.drop_column("billing_webhook_events", "received_at")
    op.drop_column("billing_webhook_events", "error_message")
    op.drop_column("billing_webhook_events", "payload_json")

    op.drop_column("users", "last_ip_address")
