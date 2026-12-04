"""Growth loop API routes: public daily startup digest, 1-click unlock, referrals & receipts."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field

from app.agents.profile_manager import AsyncSessionProvider
from app.core.config import Settings, resolve_request_settings
from app.core.hardening import resolve_client_identifier
from app.core.security import RequestContext
from app.db.repositories import TenantAccessError
from app.domain.growth import render_reply_receipt_svg
from app.services.growth import GrowthService, GrowthServiceError
from app.services.web_auth import get_authenticated_context

router = APIRouter(prefix="/api/v1/growth", tags=["growth"])


class ReferralRedeemRequest(BaseModel):
    """Request payload redeeming a referral deep-link code."""

    model_config = ConfigDict(extra="forbid")

    referral_code: str = Field(min_length=4, max_length=32)


def _get_growth_service(request: Request) -> GrowthService:
    svc: GrowthService | None = getattr(request.app.state, "growth_service", None)
    if svc is not None:
        return svc
    session_provider: AsyncSessionProvider | None = getattr(
        request.app.state, "session_provider", None
    )
    if session_provider is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Growth service is not initialized.",
        )
    settings: Settings = resolve_request_settings(request.app.state)
    return GrowthService.from_settings(settings, session_provider=session_provider)


@router.get("/digest")
async def get_public_startup_digest(
    request: Request,
    limit: int = Query(default=12, ge=1, le=50),
) -> dict[str, Any]:
    """Public daily 'Hiring & Funded Startups Today' digest with blurred founder details."""
    svc = _get_growth_service(request)
    digest = await svc.get_public_digest(limit=limit)
    return digest.model_dump(mode="json")


@router.post("/digest/{startup_id}/unlock")
async def unlock_digest_startup(
    startup_id: str,
    request: Request,
    create_lead: bool = Query(default=True),
    ctx: RequestContext = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """1-click unlock a blurred founder contact inside the authenticated user's workspace."""
    assert ctx.user_id is not None and ctx.workspace_id is not None
    try:
        startup_uuid = uuid.UUID(startup_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid startup_id UUID.",
        ) from exc

    svc = _get_growth_service(request)
    try:
        unlocked = await svc.unlock_digest_startup(
            user_id=uuid.UUID(ctx.user_id),
            workspace_id=uuid.UUID(ctx.workspace_id),
            startup_id=startup_uuid,
            create_lead=create_lead,
        )
    except TenantAccessError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except GrowthServiceError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    return unlocked.model_dump(mode="json")


@router.get("/referrals")
async def get_user_referrals(
    request: Request,
    ctx: RequestContext = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Return authenticated user's referral deep link, bonus-day balance, and history."""
    assert ctx.user_id is not None
    svc = _get_growth_service(request)
    try:
        info = await svc.get_referral_info(user_id=uuid.UUID(ctx.user_id))
    except TenantAccessError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    return info.model_dump(mode="json")


@router.get("/referrals/offer/{code}")
async def get_public_referral_offer(
    code: str,
    request: Request,
) -> dict[str, Any]:
    """Public referral offer lookup for ?ref=CODE landing banners."""
    svc = _get_growth_service(request)
    offer = await svc.get_public_referral_offer(code)
    return offer.model_dump(mode="json")


@router.post("/referrals/redeem")
async def redeem_referral_code(
    body: ReferralRedeemRequest,
    request: Request,
    ctx: RequestContext = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Redeem a referral deep-link code to credit bonus days to referrer and referee."""
    assert ctx.user_id is not None
    settings: Settings = resolve_request_settings(request.app.state)
    client_ip = resolve_client_identifier(request, settings=settings)
    svc = _get_growth_service(request)
    try:
        res = await svc.redeem_referral(
            referee_user_id=uuid.UUID(ctx.user_id),
            referral_code=body.referral_code,
            ip_address=client_ip,
        )
    except TenantAccessError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except GrowthServiceError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return res.model_dump(mode="json")


@router.get("/reply-receipt")
async def get_reply_receipt(
    request: Request,
    window_days: int = Query(default=30, ge=1, le=365),
    ctx: RequestContext = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Return anonymized one-tap Reply Receipt metrics and share copy."""
    assert ctx.user_id is not None and ctx.workspace_id is not None
    svc = _get_growth_service(request)
    try:
        receipt = await svc.get_reply_receipt(
            user_id=uuid.UUID(ctx.user_id),
            workspace_id=uuid.UUID(ctx.workspace_id),
            window_days=window_days,
        )
    except TenantAccessError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc

    return {
        "receipt": receipt.model_dump(mode="json"),
        "card_svg_path": f"/api/v1/growth/reply-receipt/card.svg?window_days={window_days}",
    }


@router.get("/reply-receipt/card.svg")
async def download_reply_receipt_svg(
    request: Request,
    window_days: int = Query(default=30, ge=1, le=365),
    ctx: RequestContext = Depends(get_authenticated_context),
) -> Response:
    """Download anonymized Reply Receipt shareable card as an SVG image."""
    assert ctx.user_id is not None and ctx.workspace_id is not None
    svc = _get_growth_service(request)
    try:
        receipt = await svc.get_reply_receipt(
            user_id=uuid.UUID(ctx.user_id),
            workspace_id=uuid.UUID(ctx.workspace_id),
            window_days=window_days,
        )
    except TenantAccessError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc

    svg = render_reply_receipt_svg(receipt)
    return Response(
        content=svg,
        media_type="image/svg+xml",
        headers={"Content-Disposition": 'attachment; filename="reply-receipt.svg"'},
    )
