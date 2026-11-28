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


def test_all_part2_tables_registered_on_metadata() -> None:
    """SQLAlchemy Base.metadata includes every required multi-tenant table."""
    assert EXPECTED_TABLES.issubset(set(Base.metadata.tables.keys()))


def test_alembic_initial_migration_is_discoverable() -> None:
    """Alembic script directory resolves cleanly with a single head revision."""
    repo_root = Path(__file__).resolve().parents[2]
    cfg = Config(str(repo_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(repo_root / "backend" / "alembic"))

    scripts = ScriptDirectory.from_config(cfg)
    heads = scripts.get_heads()
    assert heads == ["20261128_0001"]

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
