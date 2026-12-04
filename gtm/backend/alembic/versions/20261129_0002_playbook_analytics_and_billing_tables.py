"""Add playbook analytics columns and durable SQL billing tables.

Revision ID: 20261129_0002
Revises: 20261128_0001
Create Date: 2026-11-29 19:30:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261129_0002"
down_revision: str | Sequence[str] | None = "20261128_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "email_threads",
        sa.Column("email_type_slug", sa.String(length=64), nullable=True),
    )
    op.create_index(
        op.f("ix_email_threads_email_type_slug"),
        "email_threads",
        ["email_type_slug"],
        unique=False,
    )
    op.add_column(
        "sent_emails",
        sa.Column("email_type_slug", sa.String(length=64), nullable=True),
    )

    op.create_table(
        "billing_subscriptions",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("customer_id", sa.String(length=160), nullable=True),
        sa.Column("subscription_id", sa.String(length=160), nullable=True),
        sa.Column("plan_tier", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("current_period_end", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancel_at_period_end", sa.Boolean(), nullable=False),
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
            name=op.f("fk_billing_subscriptions_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_billing_subscriptions")),
        sa.UniqueConstraint(
            "user_id",
            "provider",
            name="uq_billing_subscriptions_user_provider",
        ),
    )
    op.create_index(
        "ix_billing_subscriptions_provider_cust",
        "billing_subscriptions",
        ["provider", "customer_id"],
        unique=False,
    )
    op.create_index(
        "ix_billing_subscriptions_provider_sub",
        "billing_subscriptions",
        ["provider", "subscription_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_billing_subscriptions_user_id"),
        "billing_subscriptions",
        ["user_id"],
        unique=False,
    )

    op.create_table(
        "billing_webhook_events",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("event_id", sa.String(length=255), nullable=False),
        sa.Column("event_type", sa.String(length=120), nullable=False),
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=False),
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
            name=op.f("fk_billing_webhook_events_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_billing_webhook_events")),
        sa.UniqueConstraint(
            "provider",
            "event_id",
            name="uq_billing_webhook_events_provider_event",
        ),
    )
    op.create_index(
        op.f("ix_billing_webhook_events_user_id"),
        "billing_webhook_events",
        ["user_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_billing_webhook_events_user_id"), table_name="billing_webhook_events")
    op.drop_table("billing_webhook_events")
    op.drop_index(op.f("ix_billing_subscriptions_user_id"), table_name="billing_subscriptions")
    op.drop_index("ix_billing_subscriptions_provider_sub", table_name="billing_subscriptions")
    op.drop_index("ix_billing_subscriptions_provider_cust", table_name="billing_subscriptions")
    op.drop_table("billing_subscriptions")
    op.drop_column("sent_emails", "email_type_slug")
    op.drop_index(op.f("ix_email_threads_email_type_slug"), table_name="email_threads")
    op.drop_column("email_threads", "email_type_slug")
