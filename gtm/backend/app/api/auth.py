"""Web App Trust Front-Door authentication routes (magic-link / OTP + signed session)."""

from __future__ import annotations

import contextlib
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field

from app.agents.profile_manager import AsyncSessionProvider
from app.core.config import Settings, resolve_request_settings
from app.core.hardening import resolve_client_identifier
from app.core.logging import bind_request_context, get_logger
from app.core.security import RequestContext
from app.db.repositories import EmailTypeRepository, GrowthRepository, WorkspaceRepository
from app.domain.billing import get_product_plan_entitlement
from app.domain.enums import PlanTier, ProductLine, WorkspaceMode
from app.services.web_auth import (
    WebAuthError,
    WebSessionService,
    extract_bearer_or_cookie_token,
    get_authenticated_context,
    get_web_session_service,
    send_magic_code_email,
)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])
logger = get_logger(__name__)


class MagicLinkRequest(BaseModel):
    """Request payload to issue a 6-digit single-use sign-in code."""

    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=5, max_length=320)
    full_name: str | None = Field(default=None, max_length=200)


class VerifyCodeRequest(BaseModel):
    """Request payload exchanging an email + 6-digit magic code for a session."""

    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=5, max_length=320)
    code: str = Field(min_length=4, max_length=16)
    referral_code: str | None = Field(default=None, max_length=32)


def _get_app_settings(request: Request) -> Settings:
    return resolve_request_settings(request.app.state)


def _get_session_provider(request: Request) -> AsyncSessionProvider:
    provider: AsyncSessionProvider | None = getattr(request.app.state, "session_provider", None)
    if provider is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database session provider is not initialized.",
        )
    return provider


@router.post("/magic-link")
async def request_magic_link(
    body: MagicLinkRequest,
    request: Request,
    sessions: WebSessionService = Depends(get_web_session_service),
    settings: Settings = Depends(_get_app_settings),
) -> dict[str, Any]:
    """Issue a single-use 6-digit sign-in code (returning dev_code only in dev/test)."""
    try:
        code = await sessions.create_magic_code(email=body.email, full_name=body.full_name)
    except WebAuthError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    http_client = getattr(request.app.state, "http_client", None)
    delivered = await send_magic_code_email(
        email=body.email,
        code=code,
        settings=settings,
        http_client=http_client,
    )
    resend_configured = bool(
        settings.resend_api_key and settings.resend_api_key.get_secret_value().strip()
    )
    if resend_configured and not delivered:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Could not deliver verification email. Please try again shortly.",
        )

    logger.info("auth_magic_code_issued", email=body.email.strip().lower())
    resp: dict[str, Any] = {
        "status": "sent",
        "expires_in_seconds": settings.magic_link_ttl_seconds,
    }
    if settings.app_env in {"development", "test"}:
        resp["dev_code"] = code
    return resp


@router.post("/verify")
async def verify_magic_code(
    body: VerifyCodeRequest,
    request: Request,
    response: Response,
    sessions: WebSessionService = Depends(get_web_session_service),
    session_provider: AsyncSessionProvider = Depends(_get_session_provider),
    settings: Settings = Depends(_get_app_settings),
) -> dict[str, Any]:
    """Verify 6-digit code, provision/load user + workspace, and set signed session."""
    consumed = await sessions.consume_magic_code(email=body.email, code=body.code)
    if consumed is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired verification code.",
        )

    verified_email, full_name = consumed
    client_ip = resolve_client_identifier(request, settings=settings)
    target_mode = settings.default_workspace_mode
    enforce_mode = settings.allowed_workspace_mode is not None
    default_ws_name = (
        "Default"
        if settings.product_line == ProductLine.ALL
        else ("Job Search" if target_mode == WorkspaceMode.JOB_HUNT else "GTM Campaigns")
    )
    async with session_provider.acquire() as db_session:
        ws_repo = WorkspaceRepository(db_session)
        user, workspace, created = await ws_repo.get_or_create_user_by_email(
            email=verified_email,
            full_name=full_name,
            mode=target_mode,
            workspace_name=default_ws_name,
            enforce_mode_workspace=enforce_mode,
        )
        if not user.is_active:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Account is deactivated.",
            )
        await ws_repo.update_last_ip(user.id, client_ip)
        await EmailTypeRepository(db_session).ensure_system_playbooks()
        growth_repo = GrowthRepository(db_session)
        await growth_repo.ensure_user_referral_code(user.id)
        if body.referral_code and body.referral_code.strip():
            with contextlib.suppress(ValueError):
                await growth_repo.redeem_referral_code(
                    referee_user_id=user.id,
                    referral_code=body.referral_code.strip(),
                    referrer_bonus_days=settings.referral_bonus_days_referrer,
                    referee_bonus_days=settings.referral_bonus_days_referee,
                    ip_address=client_ip,
                )
        user_id_str = str(user.id)
        ws_id_str = str(workspace.id)
        user_email = user.email or verified_email
        user_name = user.full_name
        plan_tier = PlanTier(user.plan_tier)
        ws_name = workspace.name
        ws_mode = workspace.mode

    token, claims = sessions.issue_session_token(
        user_id=user_id_str,
        workspace_id=ws_id_str,
        email=user_email,
    )
    bind_request_context(user_id=user_id_str, workspace_id=ws_id_str)
    response.set_cookie(
        key=settings.session_cookie_name,
        value=token,
        max_age=settings.session_ttl_seconds,
        httponly=True,
        samesite="lax",
        secure=settings.app_env in {"staging", "production"},
        path="/",
    )
    logger.info("auth_session_created", user_id=user_id_str, created=created)
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_at": claims.exp,
        "created_account": created,
        "user": {
            "id": user_id_str,
            "email": user_email,
            "full_name": user_name,
            "plan_tier": plan_tier.value,
        },
        "workspace": {
            "id": ws_id_str,
            "name": ws_name,
            "mode": ws_mode,
        },
    }


@router.post("/logout")
async def logout(
    request: Request,
    response: Response,
    sessions: WebSessionService = Depends(get_web_session_service),
    settings: Settings = Depends(_get_app_settings),
) -> dict[str, str]:
    """Revoke active session token and clear session cookie."""
    token = extract_bearer_or_cookie_token(request, settings)
    if token:
        await sessions.revoke_token(token)
    response.delete_cookie(
        key=settings.session_cookie_name,
        path="/",
        httponly=True,
        samesite="lax",
        secure=settings.app_env in {"staging", "production"},
    )
    return {"status": "logged_out"}


@router.get("/me")
async def get_me(
    ctx: RequestContext = Depends(get_authenticated_context),
    session_provider: AsyncSessionProvider = Depends(_get_session_provider),
    settings: Settings = Depends(_get_app_settings),
) -> dict[str, Any]:
    """Return authenticated user, active workspace, and plan entitlement."""
    assert ctx.user_id is not None and ctx.workspace_id is not None
    user_uuid = uuid.UUID(ctx.user_id)
    ws_uuid = uuid.UUID(ctx.workspace_id)
    async with session_provider.acquire() as db_session:
        ws_repo = WorkspaceRepository(db_session)
        workspace, user = await ws_repo.get_workspace_with_user(user_uuid, ws_uuid)
        quota_override = await ws_repo.get_quota_override(user_uuid)
        if not user.is_active or (quota_override is not None and quota_override.is_suspended):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Account is deactivated or suspended.",
            )
        tier, trial_expires_at = await ws_repo.resolve_effective_plan_tier(user_uuid)
        entitlement = get_product_plan_entitlement(tier, settings.product_line)
        return {
            "user": {
                "id": str(user.id),
                "email": user.email,
                "full_name": user.full_name,
                "plan_tier": tier.value,
                "trial_expires_at": (
                    trial_expires_at.isoformat() if trial_expires_at is not None else None
                ),
            },
            "workspace": {
                "id": str(workspace.id),
                "name": workspace.name,
                "mode": workspace.mode,
                "timezone": workspace.timezone,
                "daily_cap": workspace.daily_cap,
                "warmup_enabled": workspace.warmup_enabled,
                "warmup_started_at": (
                    workspace.warmup_started_at.isoformat() if workspace.warmup_started_at else None
                ),
            },
            "entitlement": entitlement.model_dump(mode="json"),
            "impersonation": {
                "active": bool(ctx.impersonated_by),
                "impersonated_by": ctx.impersonated_by,
                "mode": ctx.impersonation_mode,
            },
        }
