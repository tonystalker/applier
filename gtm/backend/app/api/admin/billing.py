"""Part A2 Admin MoR billing webhook queue viewer, retry & subscription resync routes."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field

from app.agents.profile_manager import AsyncSessionProvider
from app.api.admin.deps import get_admin_session_provider, require_admin_role
from app.core.config import Settings, resolve_request_settings
from app.db.admin_repositories import AdminBillingRepository
from app.domain.admin import AdminContext
from app.domain.billing import BillingProvider
from app.domain.enums import AdminRole
from app.services.admin_billing import AdminBillingError, AdminBillingService
from app.services.billing import BillingStore

router = APIRouter(prefix="/billing", tags=["admin-billing"])


class BillingResyncRequest(BaseModel):
    """Payload triggering live MoR subscription reconciliation for a tenant."""

    model_config = ConfigDict(extra="forbid")

    provider: BillingProvider | None = None
    subscription_id: str | None = Field(default=None, max_length=160)
    reason: str = Field(min_length=3, max_length=500)


class BillingWebhookRetryRequest(BaseModel):
    """Payload retrying a stored billing webhook event."""

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=3, max_length=500)


def _get_admin_billing_service(
    request: Request,
    sessions: AsyncSessionProvider,
) -> AdminBillingService:
    svc: AdminBillingService | None = getattr(request.app.state, "admin_billing_service", None)
    if svc is not None:
        return svc
    settings: Settings = resolve_request_settings(request.app.state)
    billing_store: BillingStore | None = getattr(request.app.state, "billing_store", None)
    http_client = getattr(request.app.state, "http_client", None)
    return AdminBillingService(
        session_provider=sessions,
        settings=settings,
        billing_store=billing_store,
        http_client=http_client,
    )


@router.get("/webhooks")
async def list_billing_webhooks(
    provider: BillingProvider | None = Query(default=None),
    webhook_status: str | None = Query(default=None, alias="status"),
    tenant_id: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    _admin: AdminContext = Depends(
        require_admin_role(AdminRole.SUPER_ADMIN, AdminRole.OPS, AdminRole.SUPPORT)
    ),
    sessions: AsyncSessionProvider = Depends(get_admin_session_provider),
) -> dict[str, Any]:
    """Inspect MoR billing webhook queue with redacted payloads and error diagnostics."""
    tenant_uuid: uuid.UUID | None = None
    if tenant_id and tenant_id.strip():
        try:
            tenant_uuid = uuid.UUID(tenant_id.strip())
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid tenant_id UUID.",
            ) from exc

    async with sessions.acquire() as db_session:
        repo = AdminBillingRepository(db_session)
        rows = await repo.list_webhook_events(
            provider=provider.value if provider else None,
            status=webhook_status,
            tenant_id=tenant_uuid,
            limit=limit,
            offset=offset,
        )
        views = [repo.to_webhook_view(row).model_dump(mode="json") for row in rows]
    return {"webhooks": views, "count": len(views)}


@router.post("/webhooks/{webhook_id}/retry")
async def retry_billing_webhook(
    webhook_id: str,
    body: BillingWebhookRetryRequest,
    request: Request,
    actor: AdminContext = Depends(require_admin_role(AdminRole.SUPER_ADMIN, AdminRole.OPS)),
    sessions: AsyncSessionProvider = Depends(get_admin_session_provider),
) -> dict[str, Any]:
    """Replay a stored MoR billing webhook event inside an audited transaction."""
    try:
        webhook_uuid = uuid.UUID(webhook_id.strip())
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid webhook_id UUID.",
        ) from exc

    svc = _get_admin_billing_service(request, sessions)
    try:
        view = await svc.retry_webhook_event(
            webhook_id=webhook_uuid,
            actor=actor,
            reason=body.reason,
        )
    except AdminBillingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return {"webhook": view.model_dump(mode="json")}


@router.post("/resync/{tenant_id}")
async def resync_tenant_billing(
    tenant_id: str,
    body: BillingResyncRequest,
    request: Request,
    actor: AdminContext = Depends(require_admin_role(AdminRole.SUPER_ADMIN, AdminRole.OPS)),
    sessions: AsyncSessionProvider = Depends(get_admin_session_provider),
) -> dict[str, Any]:
    """Reconcile a tenant's subscription and PlanTier directly from the MoR API."""
    try:
        tenant_uuid = uuid.UUID(tenant_id.strip())
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid tenant_id UUID.",
        ) from exc

    svc = _get_admin_billing_service(request, sessions)
    try:
        result = await svc.resync_tenant_subscription(
            tenant_id=tenant_uuid,
            actor=actor,
            reason=body.reason,
            provider=body.provider,
            subscription_id=body.subscription_id,
        )
    except AdminBillingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return {"resync": result.model_dump(mode="json")}
