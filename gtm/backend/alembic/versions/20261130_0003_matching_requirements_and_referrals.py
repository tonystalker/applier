"""Add startup hiring requirement columns and referral tracking schema.

Revision ID: 20261130_0003
Revises: 20261129_0002
Create Date: 2026-11-30 17:30:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "20261130_0003"
down_revision: str | Sequence[str] | None = "20261129_0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "shared_startups",
        sa.Column("required_seniority", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "shared_startups",
        sa.Column("min_years_experience", sa.Float(), nullable=True),
    )
    op.add_column(
        "shared_startups",
        sa.Column(
            "target_roles",
            sa.JSON().with_variant(postgresql.ARRAY(sa.String()), "postgresql"),
            nullable=True,
        ),
    )
    op.add_column(
        "shared_startups",
        sa.Column("remote_ok", sa.Boolean(), nullable=True),
    )

    op.add_column(
        "users",
        sa.Column("referral_code", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column("referred_by_user_id", sa.Uuid(as_uuid=True), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column(
            "bonus_days_balance",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
    )
    op.create_index(op.f("ix_users_referral_code"), "users", ["referral_code"], unique=True)
    op.create_index(
        op.f("ix_users_referred_by_user_id"),
        "users",
        ["referred_by_user_id"],
        unique=False,
    )
    op.create_foreign_key(
        op.f("fk_users_referred_by_user_id_users"),
        "users",
        "users",
        ["referred_by_user_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.create_table(
        "referral_redemptions",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("referrer_user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("referee_user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("referral_code", sa.String(length=32), nullable=False),
        sa.Column("referrer_bonus_days", sa.Integer(), nullable=False),
        sa.Column("referee_bonus_days", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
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
            ["referee_user_id"],
            ["users.id"],
            name=op.f("fk_referral_redemptions_referee_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["referrer_user_id"],
            ["users.id"],
            name=op.f("fk_referral_redemptions_referrer_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_referral_redemptions")),
        sa.UniqueConstraint(
            "referee_user_id",
            name="uq_referral_redemptions_referee_user_id",
        ),
    )
    op.create_index(
        op.f("ix_referral_redemptions_referral_code"),
        "referral_redemptions",
        ["referral_code"],
        unique=False,
    )
    op.create_index(
        op.f("ix_referral_redemptions_referee_user_id"),
        "referral_redemptions",
        ["referee_user_id"],
        unique=False,
    )
    op.create_index(
        "ix_referral_redemptions_referrer",
        "referral_redemptions",
        ["referrer_user_id", "created_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_referral_redemptions_referrer_user_id"),
        "referral_redemptions",
        ["referrer_user_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_referral_redemptions_referrer_user_id"),
        table_name="referral_redemptions",
    )
    op.drop_index("ix_referral_redemptions_referrer", table_name="referral_redemptions")
    op.drop_index(
        op.f("ix_referral_redemptions_referee_user_id"),
        table_name="referral_redemptions",
    )
    op.drop_index(
        op.f("ix_referral_redemptions_referral_code"),
        table_name="referral_redemptions",
    )
    op.drop_table("referral_redemptions")

    op.drop_constraint(
        op.f("fk_users_referred_by_user_id_users"),
        "users",
        type_="foreignkey",
    )
    op.drop_index(op.f("ix_users_referred_by_user_id"), table_name="users")
    op.drop_index(op.f("ix_users_referral_code"), table_name="users")
    op.drop_column("users", "bonus_days_balance")
    op.drop_column("users", "referred_by_user_id")
    op.drop_column("users", "referral_code")

    op.drop_column("shared_startups", "remote_ok")
    op.drop_column("shared_startups", "target_roles")
    op.drop_column("shared_startups", "min_years_experience")
    op.drop_column("shared_startups", "required_seniority")
