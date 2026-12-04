"""Unit tests for typed Pydantic settings and production security posture checks."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.adapters.slack import SlackAdapter
from app.core.config import Settings
from app.core.crypto import generate_fernet_key
from app.domain.enums import ProductLine


def test_development_defaults_allow_local_boot() -> None:
    """Development mode boots without external API keys and uses console logs."""
    settings = Settings(app_env="development", _env_file=None)  # type: ignore[call-arg]
    assert settings.app_env == "development"
    assert settings.product_line == ProductLine.PRODUCT_MARKETER
    assert settings.api_port == 8001
    assert settings.frontend_url == "http://localhost:3001"
    assert settings.resume_tailoring_enabled is False
    assert settings.use_json_logs is False
    assert len(settings.effective_oauth_keys) == 1


def test_gtm_settings_reject_other_product_lines() -> None:
    """Standalone GTM backend rejects non-GTM product lines."""
    with pytest.raises(ValidationError, match="product_marketer"):
        Settings(
            app_env="development",
            product_line=ProductLine.JOB_SEEKER,
            _env_file=None,  # type: ignore[call-arg]
        )


def test_production_requires_strong_secret_and_oauth_key() -> None:
    """Production rejects default secret_key and missing oauth_encryption_key."""
    with pytest.raises(ValidationError, match="SECRET_KEY"):
        Settings(
            app_env="production",
            oauth_encryption_key=generate_fernet_key(),
            _env_file=None,  # type: ignore[call-arg]
        )

    with pytest.raises(ValidationError, match="OAUTH_ENCRYPTION_KEY"):
        Settings(
            app_env="production",
            secret_key="a-very-strong-production-secret-key-32chars",
            oauth_encryption_key="",
            _env_file=None,  # type: ignore[call-arg]
        )


def test_production_validates_with_proper_secrets() -> None:
    """Production succeeds and defaults to JSON logging when valid isolated secrets are supplied."""
    key = generate_fernet_key()
    admin_key = generate_fernet_key()
    settings = Settings(
        app_env="production",
        secret_key="a-very-strong-production-secret-key-32chars",
        oauth_encryption_key=key,
        admin_jwt_secret="an-isolated-admin-jwt-secret-key-32chars",
        admin_encryption_key=admin_key,
        _env_file=None,  # type: ignore[call-arg]
    )
    assert settings.use_json_logs is True
    assert settings.effective_oauth_keys == [key.encode("utf-8")]
    assert settings.effective_admin_encryption_keys == [admin_key.encode("utf-8")]


def test_invalid_fernet_key_fails_fast() -> None:
    """Malformed Fernet keys fail validation at startup."""
    with pytest.raises(ValidationError, match="Invalid Fernet key"):
        Settings(
            app_env="development",
            oauth_encryption_key="not-a-valid-fernet-key",
            _env_file=None,  # type: ignore[call-arg]
        )


def test_comma_separated_rotation_keys_are_parsed() -> None:
    """Multiple comma-separated keys preserve primary-first rotation order."""
    newest = generate_fernet_key()
    older = generate_fernet_key()
    settings = Settings(
        app_env="test",
        oauth_encryption_key=f" {newest} , {older} ",
        _env_file=None,  # type: ignore[call-arg]
    )
    assert settings.effective_oauth_keys == [
        newest.encode("utf-8"),
        older.encode("utf-8"),
    ]


def test_production_rejects_wildcard_cors_origins() -> None:
    """Production/staging reject wildcard '*' in ALLOWED_ORIGINS when credentials are enabled."""
    with pytest.raises(ValidationError, match="ALLOWED_ORIGINS"):
        Settings(
            app_env="production",
            secret_key="a-very-strong-production-secret-key-32chars",
            oauth_encryption_key=generate_fernet_key(),
            admin_jwt_secret="an-isolated-admin-jwt-secret-key-32chars",
            admin_encryption_key=generate_fernet_key(),
            allowed_origins=["*"],
            _env_file=None,  # type: ignore[call-arg]
        )


def test_production_enforces_isolated_admin_secrets_and_cookie() -> None:
    """Admin JWT secret, Fernet key, and session cookie must be isolated from customer auth."""
    shared_secret = "shared-secret-key-must-be-rejected-32chars"
    shared_key = generate_fernet_key()
    with pytest.raises(ValidationError, match="ADMIN_JWT_SECRET"):
        Settings(
            app_env="production",
            secret_key=shared_secret,
            oauth_encryption_key=shared_key,
            admin_jwt_secret=shared_secret,
            admin_encryption_key=generate_fernet_key(),
            _env_file=None,  # type: ignore[call-arg]
        )

    with pytest.raises(ValidationError, match="ADMIN_ENCRYPTION_KEY"):
        Settings(
            app_env="production",
            secret_key=shared_secret,
            oauth_encryption_key=shared_key,
            admin_jwt_secret="isolated-admin-jwt-secret-at-least-32chars",
            admin_encryption_key=shared_key,
            _env_file=None,  # type: ignore[call-arg]
        )

    with pytest.raises(ValidationError, match="ADMIN_COOKIE_NAME"):
        Settings(
            app_env="development",
            admin_cookie_name="gtm_outreach_session",
            _env_file=None,  # type: ignore[call-arg]
        )


def test_standalone_gtm_dockerfile_and_adapter_defaults() -> None:
    """GTM Dockerfiles pin uv.lock/standalone Next.js and defaults align with 8001/3001."""
    repo_root = Path(__file__).resolve().parents[2]
    dockerfile = (repo_root / "Dockerfile").read_text(encoding="utf-8")
    assert "README.md" in dockerfile
    assert "uv.lock" in dockerfile
    assert "uv export --frozen" in dockerfile
    fe_dockerfile = (repo_root / "frontend" / "Dockerfile").read_text(encoding="utf-8")
    assert 'CMD ["node", "server.js"]' in fe_dockerfile
    next_cfg = (repo_root / "frontend" / "next.config.ts").read_text(encoding="utf-8")
    assert 'output: "standalone"' in next_cfg
    adapter = SlackAdapter()
    assert adapter._redirect_uri == "http://localhost:8001/api/v1/oauth/slack/callback"
