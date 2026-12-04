"""Merchant of Record (Dodo Payments & Paddle) billing webhook routes."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.core.config import Settings, resolve_request_settings
from app.core.logging import bind_request_context, get_logger
from app.domain.billing import BillingProvider
from app.services.billing import (
    BillingService,
    parse_dodo_webhook_event,
    parse_paddle_webhook_event,
    verify_dodo_webhook_signature,
    verify_paddle_webhook_signature,
)

router = APIRouter(tags=["billing-webhooks"])
logger = get_logger(__name__)


def _get_app_settings(request: Request) -> Settings:
    return resolve_request_settings(request.app.state)


def get_billing_service(request: Request) -> BillingService:
    """Return configured BillingService from app.state."""
    svc: BillingService | None = getattr(request.app.state, "billing_service", None)
    if svc is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Billing service is not initialized.",
        )
    return svc


@router.post("/api/v1/webhooks/billing/dodo")
async def dodo_billing_webhook(
    request: Request,
    billing: BillingService = Depends(get_billing_service),
    settings: Settings = Depends(_get_app_settings),
) -> dict[str, Any]:
    """Verify and process Dodo Payments MoR subscription lifecycle webhooks."""
    secret = settings.dodo_webhook_secret.get_secret_value() if settings.dodo_webhook_secret else ""
    raw_body = await request.body()
    if not verify_dodo_webhook_signature(secret, request.headers, raw_body):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Dodo Payments webhook signature.",
        )

    try:
        payload: dict[str, Any] = json.loads(raw_body.decode("utf-8"))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Malformed JSON payload.",
        ) from exc

    event = parse_dodo_webhook_event(
        payload,
        headers=request.headers,
        product_map=billing.product_map(BillingProvider.DODO),
    )
    result = await billing.process_webhook(event)
    if result.user_id:
        bind_request_context(user_id=result.user_id)
    return result.model_dump(mode="json")


@router.post("/api/v1/webhooks/billing/paddle")
async def paddle_billing_webhook(
    request: Request,
    billing: BillingService = Depends(get_billing_service),
    settings: Settings = Depends(_get_app_settings),
) -> dict[str, Any]:
    """Verify and process Paddle Billing MoR subscription lifecycle webhooks."""
    secret = (
        settings.paddle_webhook_secret.get_secret_value() if settings.paddle_webhook_secret else ""
    )
    raw_body = await request.body()
    if not verify_paddle_webhook_signature(secret, request.headers, raw_body):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Paddle webhook signature.",
        )

    try:
        payload: dict[str, Any] = json.loads(raw_body.decode("utf-8"))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Malformed JSON payload.",
        ) from exc

    event = parse_paddle_webhook_event(
        payload,
        product_map=billing.product_map(BillingProvider.PADDLE),
    )
    result = await billing.process_webhook(event)
    if result.user_id:
        bind_request_context(user_id=result.user_id)
    return result.model_dump(mode="json")
