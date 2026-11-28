"""Exa Monitors webhook receiver ingesting high-signal startups into `shared_startups`."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.api.webhooks.deps import get_discovery_service
from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.services.discovery_connectors import (
    SharedDiscoveryService,
    verify_exa_webhook_signature,
)

router = APIRouter(tags=["exa"])
logger = get_logger(__name__)


def _get_request_settings(request: Request) -> Settings:
    settings: Settings | None = getattr(request.app.state, "settings", None)
    return settings or get_settings()


@router.post("/api/v1/webhooks/exa/monitors")
async def exa_monitors_webhook(
    request: Request,
    discovery_service: SharedDiscoveryService = Depends(get_discovery_service),
) -> dict[str, Any]:
    """Verify HMAC signature and ingest Exa Monitors startup triggers centrally."""
    settings = _get_request_settings(request)
    secret = (
        settings.exa_webhook_secret.get_secret_value()
        if settings.exa_webhook_secret is not None
        else None
    )
    raw_body = await request.body()

    if not verify_exa_webhook_signature(secret=secret, headers=request.headers, raw_body=raw_body):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Exa webhook signature.",
        )

    try:
        payload: dict[str, Any] = json.loads(raw_body.decode("utf-8"))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Malformed Exa webhook JSON payload.",
        ) from exc

    if not isinstance(payload, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Exa webhook payload must be a JSON object.",
        )

    saved = await discovery_service.ingest_exa_monitor_payload(payload)
    logger.info(
        "exa_monitor_webhook_ingested",
        startups_upserted=len(saved),
        domains=[s.domain for s in saved],
    )
    return {
        "status": "ingested",
        "startups_upserted": len(saved),
        "domains": [s.domain for s in saved],
    }
