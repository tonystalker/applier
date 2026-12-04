"""Part A1 Admin governance endpoints: RBAC operator management, flags & audit logs."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field

from app.agents.profile_manager import AsyncSessionProvider
from app.api.admin.deps import get_admin_session_provider, require_admin_role
from app.db.admin_repositories import AdminRepository
from app.domain.admin import AdminContext
from app.domain.enums import AdminRole, FeatureFlagScope
from app.services.admin_audit import record_audit_log

router = APIRouter(tags=["admin-governance"])


class AdminUserUpsertRequest(BaseModel):
    """Payload creating or updating an internal operator role/activation state."""

    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=5, max_length=320)
    role: AdminRole
    is_active: bool = True
    reason: str = Field(min_length=3, max_length=500)


class FeatureFlagUpsertRequest(BaseModel):
    """Payload updating an operational kill switch or feature flag with audit reason."""

    model_config = ConfigDict(extra="forbid")

    scope: FeatureFlagScope = FeatureFlagScope.GLOBAL
    tenant_id: str | None = None
    enabled: bool
    config_json: dict[str, Any] | None = None
    reason: str = Field(min_length=3, max_length=500)


@router.get("/admin-users")
async def list_admin_users(
    _admin: AdminContext = Depends(require_admin_role(AdminRole.SUPER_ADMIN, AdminRole.OPS)),
    sessions: AsyncSessionProvider = Depends(get_admin_session_provider),
) -> dict[str, Any]:
    """List internal operator accounts without exposing encrypted TOTP secrets."""
    async with sessions.acquire() as db_session:
        repo = AdminRepository(db_session)
        rows = await repo.list_admin_users()
        views = [repo.to_admin_user_view(row).model_dump(mode="json") for row in rows]
    return {"admin_users": views}


@router.post("/admin-users")
async def upsert_admin_user(
    body: AdminUserUpsertRequest,
    actor: AdminContext = Depends(require_admin_role(AdminRole.SUPER_ADMIN)),
    sessions: AsyncSessionProvider = Depends(get_admin_session_provider),
) -> dict[str, Any]:
    """Create or modify an operator account inside a single audited transaction."""
    normalized = body.email.strip().lower()
    if "@" not in normalized:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Valid operator email is required.",
        )

    async with sessions.acquire() as db_session:
        repo = AdminRepository(db_session)
        row, before_state = await repo.upsert_admin_user(
            email=normalized,
            role=body.role,
            is_active=body.is_active,
        )
        after_view = repo.to_admin_user_view(row)
        after_state = after_view.model_dump(mode="json")
        await record_audit_log(
            db_session,
            actor_admin_id=actor.admin_id,
            action="ADMIN_USER_UPSERTED",
            target_type="admin_user",
            target_id=str(row.id),
            before_state=before_state,
            after_state=after_state,
            reason=body.reason,
            ip_address=actor.ip_address,
            user_agent=actor.user_agent,
        )
    return {"admin_user": after_view.model_dump(mode="json")}


@router.get("/audit-logs")
async def list_audit_logs(
    action: str | None = Query(default=None),
    actor_admin_id: str | None = Query(default=None),
    target_type: str | None = Query(default=None),
    target_id: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    _admin: AdminContext = Depends(
        require_admin_role(AdminRole.SUPER_ADMIN, AdminRole.OPS, AdminRole.SUPPORT)
    ),
    sessions: AsyncSessionProvider = Depends(get_admin_session_provider),
) -> dict[str, Any]:
    """Query immutable append-only audit logs with optional filters."""
    actor_uuid: uuid.UUID | None = None
    if actor_admin_id and actor_admin_id.strip():
        try:
            actor_uuid = uuid.UUID(actor_admin_id.strip())
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid actor_admin_id UUID.",
            ) from exc

    async with sessions.acquire() as db_session:
        repo = AdminRepository(db_session)
        rows = await repo.list_audit_logs(
            action=action,
            actor_admin_id=actor_uuid,
            target_type=target_type,
            target_id=target_id,
            limit=limit,
            offset=offset,
        )
        views = [repo.to_audit_log_view(row).model_dump(mode="json") for row in rows]
    return {"audit_logs": views}


@router.get("/flags")
async def list_feature_flags(
    scope: FeatureFlagScope | None = Query(default=None),
    tenant_id: str | None = Query(default=None),
    _admin: AdminContext = Depends(
        require_admin_role(AdminRole.SUPER_ADMIN, AdminRole.OPS, AdminRole.SUPPORT)
    ),
    sessions: AsyncSessionProvider = Depends(get_admin_session_provider),
) -> dict[str, Any]:
    """List persistent global and tenant-scoped feature flags / kill switches."""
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
        repo = AdminRepository(db_session)
        rows = await repo.list_feature_flags(scope=scope, tenant_id=tenant_uuid)
        views = [repo.to_feature_flag_view(row).model_dump(mode="json") for row in rows]
    return {"feature_flags": views}


@router.put("/flags/{flag_key}")
async def upsert_feature_flag(
    flag_key: str,
    body: FeatureFlagUpsertRequest,
    actor: AdminContext = Depends(require_admin_role(AdminRole.SUPER_ADMIN, AdminRole.OPS)),
    sessions: AsyncSessionProvider = Depends(get_admin_session_provider),
) -> dict[str, Any]:
    """Create or toggle a global/tenant feature flag inside an audited transaction."""
    cleaned_key = flag_key.strip()
    if not cleaned_key or len(cleaned_key) > 120:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid feature flag key.",
        )

    tenant_uuid: uuid.UUID | None = None
    if body.tenant_id and body.tenant_id.strip():
        try:
            tenant_uuid = uuid.UUID(body.tenant_id.strip())
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid tenant_id UUID.",
            ) from exc

    if body.scope == FeatureFlagScope.GLOBAL and tenant_uuid is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="GLOBAL feature flags must omit tenant_id.",
        )
    if body.scope == FeatureFlagScope.TENANT and tenant_uuid is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="TENANT feature flags require a tenant_id.",
        )

    async with sessions.acquire() as db_session:
        repo = AdminRepository(db_session)
        row, before_state = await repo.upsert_feature_flag(
            flag_key=cleaned_key,
            scope=body.scope,
            tenant_id=tenant_uuid,
            enabled=body.enabled,
            config_json=body.config_json,
            updated_by=actor.admin_id,
        )
        after_view = repo.to_feature_flag_view(row)
        after_state = after_view.model_dump(mode="json")
        await record_audit_log(
            db_session,
            actor_admin_id=actor.admin_id,
            action="FEATURE_FLAG_UPDATED",
            target_type="feature_flag",
            target_id=row.flag_key,
            before_state=before_state,
            after_state=after_state,
            reason=body.reason,
            ip_address=actor.ip_address,
            user_agent=actor.user_agent,
        )
    return {"feature_flag": after_view.model_dump(mode="json")}
