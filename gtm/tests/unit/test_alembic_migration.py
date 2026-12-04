"""Unit tests validating ORM metadata and Alembic migration graph."""

from __future__ import annotations

from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

import app.db.models  # noqa: F401
from app.db.base import Base

EXPECTED_TABLES = {
    "users",
    "workspaces",
    "oauth_credentials",
    "user_rules",
    "email_types",
    "shared_startups",
    "shared_contacts",
    "leads",
    "email_threads",
    "sent_emails",
    "founder_saturation_log",
}

# Tables added in migration 20261129_0002
EXPECTED_PART11_TABLES = {
    "billing_subscriptions",
    "billing_webhook_events",
}

# Tables added in migration 20261130_0003
EXPECTED_PART12_TABLES = {
    "referral_redemptions",
}

# Tables added in Admin Part A1 migration 20261202_0004
EXPECTED_ADMIN_A1_TABLES = {
    "admin_users",
    "audit_logs",
    "feature_flags",
}

# Tables added in Admin Part A2 migration 20261202_0005
EXPECTED_ADMIN_A2_TABLES = {
    "tenant_quota_overrides",
    "referral_ledger",
}


def test_all_part2_tables_registered_on_metadata() -> None:
    """SQLAlchemy Base.metadata includes every required multi-tenant table."""
    assert EXPECTED_TABLES.issubset(set(Base.metadata.tables.keys()))


def test_all_part11_tables_registered_on_metadata() -> None:
    """SQLAlchemy Base.metadata includes the Part 11 billing tables and analytics columns."""
    assert EXPECTED_PART11_TABLES.issubset(set(Base.metadata.tables.keys()))
    assert "email_type_slug" in Base.metadata.tables["email_threads"].columns
    assert "email_type_slug" in Base.metadata.tables["sent_emails"].columns


def test_all_part12_tables_and_columns_registered_on_metadata() -> None:
    """SQLAlchemy Base.metadata includes startup hiring requirements and referral columns."""
    assert EXPECTED_PART12_TABLES.issubset(set(Base.metadata.tables.keys()))
    startups_cols = Base.metadata.tables["shared_startups"].columns
    for col in ("required_seniority", "min_years_experience", "target_roles", "remote_ok"):
        assert col in startups_cols
    users_cols = Base.metadata.tables["users"].columns
    for col in ("referral_code", "referred_by_user_id", "bonus_days_balance"):
        assert col in users_cols


def test_alembic_initial_migration_is_discoverable() -> None:
    """Alembic script directory resolves cleanly with a single head revision."""
    repo_root = Path(__file__).resolve().parents[2]
    cfg = Config(str(repo_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(repo_root / "backend" / "alembic"))

    scripts = ScriptDirectory.from_config(cfg)
    heads = scripts.get_heads()
    # Migration 20261202_0005 adds Admin Part A2 tenant overrides, referral_ledger & billing queue.
    assert heads == ["20261202_0005"]

    migration_file = (
        repo_root
        / "backend"
        / "alembic"
        / "versions"
        / "20261128_0001_initial_multi_tenant_schema.py"
    )
    source = migration_file.read_text(encoding="utf-8")
    assert "CREATE EXTENSION IF NOT EXISTS vector" in source
    for table_name in EXPECTED_TABLES:
        assert f'"{table_name}"' in source


def test_alembic_part11_migration_is_discoverable() -> None:
    """Migration 20261129_0002 adds email_type_slug columns and durable billing tables."""
    repo_root = Path(__file__).resolve().parents[2]
    migration_file = (
        repo_root
        / "backend"
        / "alembic"
        / "versions"
        / "20261129_0002_playbook_analytics_and_billing_tables.py"
    )
    assert migration_file.exists(), "Part 11 migration file must exist"
    source = migration_file.read_text(encoding="utf-8")
    # Additive columns for A/B playbook analytics
    assert "email_type_slug" in source
    assert "email_threads" in source
    assert "sent_emails" in source
    # Durable billing tables
    assert "billing_subscriptions" in source
    assert "billing_webhook_events" in source
    assert 'down_revision: str | Sequence[str] | None = "20261128_0001"' in source


def test_alembic_part12_migration_is_discoverable() -> None:
    """Migration 20261130_0003 adds startup requirements and referral tables."""
    repo_root = Path(__file__).resolve().parents[2]
    migration_file = (
        repo_root
        / "backend"
        / "alembic"
        / "versions"
        / "20261130_0003_matching_requirements_and_referrals.py"
    )
    assert migration_file.exists(), "Part 12 migration file must exist"
    source = migration_file.read_text(encoding="utf-8")
    assert "required_seniority" in source
    assert "referral_redemptions" in source
    assert 'down_revision: str | Sequence[str] | None = "20261129_0002"' in source


def test_alembic_admin_a1_migration_is_discoverable() -> None:
    """Migration 20261202_0004 adds admin_users, append-only audit_logs trigger & feature_flags."""
    repo_root = Path(__file__).resolve().parents[2]
    assert EXPECTED_ADMIN_A1_TABLES.issubset(set(Base.metadata.tables.keys()))
    migration_file = (
        repo_root
        / "backend"
        / "alembic"
        / "versions"
        / "20261202_0004_admin_security_and_audit_foundation.py"
    )
    assert migration_file.exists(), "Admin Part A1 migration file must exist"
    source = migration_file.read_text(encoding="utf-8")
    for table_name in EXPECTED_ADMIN_A1_TABLES:
        assert f'"{table_name}"' in source
    assert "trg_audit_logs_immutable" in source
    assert 'down_revision: str | Sequence[str] | None = "20261130_0003"' in source


def test_alembic_admin_a2_migration_is_discoverable() -> None:
    """Migration 20261202_0005 adds tenant_quota_overrides, referral_ledger & billing queue."""
    repo_root = Path(__file__).resolve().parents[2]
    assert EXPECTED_ADMIN_A2_TABLES.issubset(set(Base.metadata.tables.keys()))
    assert "last_ip_address" in Base.metadata.tables["users"].columns
    webhook_cols = Base.metadata.tables["billing_webhook_events"].columns
    for col in ("payload_json", "error_message", "received_at"):
        assert col in webhook_cols

    migration_file = (
        repo_root
        / "backend"
        / "alembic"
        / "versions"
        / "20261202_0005_admin_tenant_ops_billing_referrals.py"
    )
    assert migration_file.exists(), "Admin Part A2 migration file must exist"
    source = migration_file.read_text(encoding="utf-8")
    for table_name in EXPECTED_ADMIN_A2_TABLES:
        assert f'"{table_name}"' in source
    for col in ("payload_json", "error_message", "received_at", "last_ip_address"):
        assert col in source
    assert 'down_revision: str | Sequence[str] | None = "20261202_0004"' in source
