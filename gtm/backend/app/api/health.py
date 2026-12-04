"""Health (liveness) and readiness endpoints for container orchestration and uptime checks."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.core.config import Environment, Settings, get_settings
from app.core.logging import get_logger
from app.domain.enums import ProductLine

router = APIRouter(tags=["health"])
logger = get_logger(__name__)

ProbeFn = Callable[[], Awaitable[None]]


class HealthResponse(BaseModel):
    """Liveness payload indicating the API process is responsive."""

    status: Literal["ok"]
    service: str
    version: str
    environment: Environment
    product: str | None = None


class DependencyStatus(BaseModel):
    """Status and latency of a single infrastructure dependency."""

    status: Literal["ok", "error"]
    latency_ms: float
    detail: str | None = None


class ReadinessResponse(BaseModel):
    """Readiness payload reporting PostgreSQL and Redis connectivity."""

    status: Literal["ready", "degraded"]
    checks: dict[str, DependencyStatus]


@dataclass(slots=True)
class ReadinessProbes:
    """Injectable probe callables bound to application lifespan resources."""

    postgres: ProbeFn
    redis: ProbeFn
    timeout_seconds: float = 2.0


async def _run_probe(name: str, probe: ProbeFn, timeout_seconds: float) -> DependencyStatus:
    """Execute a dependency probe within a strict timeout without leaking credentials."""
    started = time.perf_counter()
    try:
        await asyncio.wait_for(probe(), timeout=timeout_seconds)
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return DependencyStatus(status="ok", latency_ms=elapsed_ms)
    except TimeoutError:
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        logger.warning("readiness_probe_timeout", dependency=name, timeout_s=timeout_seconds)
        return DependencyStatus(
            status="error",
            latency_ms=elapsed_ms,
            detail=f"{name} probe timed out after {timeout_seconds}s",
        )
    except Exception as exc:
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        logger.warning("readiness_probe_failed", dependency=name, error_type=type(exc).__name__)
        return DependencyStatus(
            status="error",
            latency_ms=elapsed_ms,
            detail=f"{name} unavailable ({type(exc).__name__})",
        )


@router.get("/health", response_model=HealthResponse, status_code=status.HTTP_200_OK)
async def health_check(request: Request) -> JSONResponse:
    """Liveness probe verifying the FastAPI event loop is alive."""
    settings: Settings = getattr(request.app.state, "settings", get_settings())
    payload = HealthResponse(
        status="ok",
        service=settings.app_name,
        version=settings.app_version,
        environment=settings.app_env,
        product=(settings.product_line.value if settings.product_line != ProductLine.ALL else None),
    )
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=payload.model_dump(exclude_none=True),
    )


@router.get(
    "/ready",
    response_model=ReadinessResponse,
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ReadinessResponse}},
)
async def readiness_check(request: Request) -> JSONResponse:
    """Readiness probe verifying PostgreSQL and Redis respond within timeout."""
    probes: ReadinessProbes | None = getattr(request.app.state, "readiness_probes", None)
    if probes is None:
        payload = ReadinessResponse(
            status="degraded",
            checks={
                "postgres": DependencyStatus(
                    status="error", latency_ms=0.0, detail="probes not initialized"
                ),
                "redis": DependencyStatus(
                    status="error", latency_ms=0.0, detail="probes not initialized"
                ),
            },
        )
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content=payload.model_dump(),
        )

    pg_status, redis_status = await asyncio.gather(
        _run_probe("postgres", probes.postgres, probes.timeout_seconds),
        _run_probe("redis", probes.redis, probes.timeout_seconds),
    )

    all_ok = pg_status.status == "ok" and redis_status.status == "ok"
    payload = ReadinessResponse(
        status="ready" if all_ok else "degraded",
        checks={"postgres": pg_status, "redis": redis_status},
    )
    http_status = status.HTTP_200_OK if all_ok else status.HTTP_503_SERVICE_UNAVAILABLE
    return JSONResponse(status_code=http_status, content=payload.model_dump())
