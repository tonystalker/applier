"""Unit tests for typed Pydantic settings and production security posture checks."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.core.crypto import generate_fernet_key


def test_development_defaults_allow_local_boot() -> None:
    """Development mode boots without external API keys and uses console logs."""
    settings = Settings(app_env="development", _env_file=None)  # type: ignore[call-arg]
    assert settings.app_env == "development"
    assert settings.use_json_logs is False
    assert len(settings.effective_oauth_keys) == 1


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
    """Production succeeds and defaults to JSON logging when valid secrets are supplied."""
    key = generate_fernet_key()
    settings = Settings(
        app_env="production",
        secret_key="a-very-strong-production-secret-key-32chars",
        oauth_encryption_key=key,
        _env_file=None,  # type: ignore[call-arg]
    )
    assert settings.use_json_logs is True
    assert settings.effective_oauth_keys == [key.encode("utf-8")]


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
            allowed_origins=["*"],
            _env_file=None,  # type: ignore[call-arg]
        )
