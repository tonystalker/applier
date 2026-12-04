"""Shared pytest fixtures for Part 1+ tests."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from app.core.config import Settings, clear_settings_cache
from app.core.crypto import generate_fernet_key


@pytest.fixture(autouse=True)
def _reset_settings_cache() -> Iterator[None]:
    """Ensure cached settings never leak across tests."""
    clear_settings_cache()
    yield
    clear_settings_cache()


@pytest.fixture
def test_settings() -> Settings:
    """Return isolated test Settings with a generated Fernet key."""
    return Settings(
        app_env="test",
        debug=True,
        log_level="DEBUG",
        log_json=False,
        secret_key="test-only-secret-key-at-least-32-characters-long",
        oauth_encryption_key=generate_fernet_key(),
        healthcheck_timeout_seconds=0.5,
    )
