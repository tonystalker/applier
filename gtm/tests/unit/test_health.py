"""Unit tests for FastAPI /health and /ready probes without external containers."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from app.api.health import ReadinessProbes
from app.core.config import Settings
from app.main import create_app


async def _ok_probe() -> None:
    return None


@pytest.mark.asyncio
async def test_health_endpoint_returns_ok_and_request_id(test_settings: Settings) -> None:
    """GET /health returns liveness metadata and propagates X-Request-ID."""
    app = create_app(test_settings)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.get("/health", headers={"X-Request-ID": "req-123"})

    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "req-123"
    body = response.json()
    assert body == {
        "status": "ok",
        "service": test_settings.app_name,
        "version": test_settings.app_version,
        "environment": "test",
        "product": "product_marketer",
    }


@pytest.mark.asyncio
async def test_ready_endpoint_returns_200_when_probes_succeed(test_settings: Settings) -> None:
    """GET /ready reports ready when PostgreSQL and Redis probes succeed."""
    app = create_app(test_settings)
    app.state.readiness_probes = ReadinessProbes(
        postgres=_ok_probe,
        redis=_ok_probe,
        timeout_seconds=0.5,
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.get("/ready")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ready"
    assert body["checks"]["postgres"]["status"] == "ok"
    assert body["checks"]["redis"]["status"] == "ok"


@pytest.mark.asyncio
async def test_ready_endpoint_returns_503_without_leaking_credentials(
    test_settings: Settings,
) -> None:
    """GET /ready returns 503 degraded and strips raw exception messages/DSNs."""

    async def failing_postgres() -> None:
        raise ConnectionRefusedError("postgresql://outreach:super_secret_pw@db:5432/outreach")

    app = create_app(test_settings)
    app.state.readiness_probes = ReadinessProbes(
        postgres=failing_postgres,
        redis=_ok_probe,
        timeout_seconds=0.5,
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.get("/ready")

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["checks"]["postgres"]["status"] == "error"
    assert "ConnectionRefusedError" in body["checks"]["postgres"]["detail"]
    assert "super_secret_pw" not in response.text
    assert body["checks"]["redis"]["status"] == "ok"


@pytest.mark.asyncio
async def test_ready_endpoint_handles_probe_timeout(test_settings: Settings) -> None:
    """GET /ready enforces strict timeout bounds on hung dependency probes."""

    async def slow_redis() -> None:
        await asyncio.sleep(1.0)

    app = create_app(test_settings)
    app.state.readiness_probes = ReadinessProbes(
        postgres=_ok_probe,
        redis=slow_redis,
        timeout_seconds=0.05,
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.get("/ready")

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["checks"]["redis"]["status"] == "error"
    assert "timed out" in body["checks"]["redis"]["detail"]


@pytest.mark.asyncio
async def test_ready_endpoint_when_probes_uninitialized(test_settings: Settings) -> None:
    """GET /ready returns 503 if lifespan has not attached readiness probes."""
    app = create_app(test_settings)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.get("/ready")

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["checks"]["postgres"]["detail"] == "probes not initialized"
