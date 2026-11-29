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


def test_all_part2_tables_registered_on_metadata() -> None:
    """SQLAlchemy Base.metadata includes every required multi-tenant table."""
    assert EXPECTED_TABLES.issubset(set(Base.metadata.tables.keys()))


def test_all_part11_tables_registered_on_metadata() -> None:
    """SQLAlchemy Base.metadata includes the Part 11 billing tables and analytics columns."""
    assert EXPECTED_PART11_TABLES.issubset(set(Base.metadata.tables.keys()))
    assert "email_type_slug" in Base.metadata.tables["email_threads"].columns
    assert "email_type_slug" in Base.metadata.tables["sent_emails"].columns


def test_alembic_initial_migration_is_discoverable() -> None:
    """Alembic script directory resolves cleanly with a single head revision."""
    repo_root = Path(__file__).resolve().parents[2]
    cfg = Config(str(repo_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(repo_root / "backend" / "alembic"))

    scripts = ScriptDirectory.from_config(cfg)
    heads = scripts.get_heads()
    # Migration 20261129_0002 adds playbook analytics columns and billing tables.
    assert heads == ["20261129_0002"]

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
