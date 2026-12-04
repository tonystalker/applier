"""Part A2 Admin tenant search, quota overrides, suspension & safe impersonation routes."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from app.agents.profile_manager import AsyncSessionProvider
from app.api.admin.deps import get_admin_session_provider, require_admin_role
from app.core.config import resolve_request_settings
from app.db.admin_repositories import AdminTenantRepository
from app.db.models import SentEmail, TenantQuotaOverride, UserRule, Workspace
from app.domain.admin import (
    AdminContext,
    ImpersonationTokenView,
    TenantDetailView,
    TenantSearchHitView,
)
from app.domain.billing import is_plan_allowed_for_product
from app.domain.enums import AdminRole, ImpersonationMode, PlanTier, ProductLine, WorkspaceMode
from app.memory.store import TenantMemoryStore
from app.services.admin_audit import record_audit_log
from app.services.channel_identity import ChannelIdentityStore
from app.services.web_auth import IMPERSONATION_MAX_TTL_SECONDS, WebSessionService

router = APIRouter(prefix="/tenants", tags=["admin-tenants"])


class ExtendTrialRequest(BaseModel):
    """Payload extending a tenant's trial expiration date."""

    model_config = ConfigDict(extra="forbid")

    extend_days: int | None = Field(default=None, ge=1, le=365)
    trial_expires_at: datetime | None = None
    trial_plan_tier: PlanTier | None = None
    reason: str = Field(min_length=3, max_length=500)


class OverrideDailyCapRequest(BaseModel):
    """Payload overriding or clearing a tenant's daily email send cap."""

    model_config = ConfigDict(extra="forbid")

    daily_send_cap: int | None = Field(default=None, ge=0, le=50)
    reason: str = Field(min_length=3, max_length=500)


class ToggleWorkspaceModeRequest(BaseModel):
    """Payload toggling a tenant's active workspace mode."""

    model_config = ConfigDict(extra="forbid")

    mode: WorkspaceMode
    workspace_id: str | None = None
    reason: str = Field(min_length=3, max_length=500)


class ReasonRequest(BaseModel):
    """Audit reason required for tenant suspend/unsuspend mutations."""

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=3, max_length=500)


class ImpersonateTenantRequest(BaseModel):
    """Payload requesting a 15-minute scoped customer impersonation token."""

    model_config = ConfigDict(extra="forbid")

    mode: ImpersonationMode = ImpersonationMode.READ_ONLY
    workspace_id: str | None = None
    ttl_seconds: int = Field(default=IMPERSONATION_MAX_TTL_SECONDS, ge=60, le=900)
    reason: str = Field(min_length=3, max_length=500)


def _parse_uuid(raw: str, label: str = "tenant_id") -> uuid.UUID:
    try:
        return uuid.UUID(raw.strip())
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid {label} UUID.",
        ) from exc


@router.get("")
async def search_tenants(
    request: Request,
    q: str | None = Query(default=None, max_length=320),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _admin: AdminContext = Depends(
        require_admin_role(AdminRole.SUPER_ADMIN, AdminRole.OPS, AdminRole.SUPPORT)
    ),
    sessions: AsyncSessionProvider = Depends(get_admin_session_provider),
) -> dict[str, Any]:
    """Unified search by email, tenant_id, Telegram ID, Slack ID, or phone number."""
    settings = resolve_request_settings(request.app.state)
    allowed_mode = settings.allowed_workspace_mode
    identity_store: ChannelIdentityStore | None = getattr(request.app.state, "identity_store", None)
    channel_matched_ids: set[str] = set()
    if q and q.strip() and identity_store is not None:
        channel_matched_ids = await identity_store.find_tenants_by_external_id(q.strip())

    async with sessions.acquire() as db_session:
        repo = AdminTenantRepository(db_session)
        users = await repo.search_users(
            query=q,
            channel_matched_tenant_ids=channel_matched_ids,
            workspace_mode=allowed_mode,
            limit=limit,
            offset=offset,
        )
        user_ids = [u.id for u in users]
        workspaces_by_user: dict[uuid.UUID, Workspace] = {}
        overrides_by_user: dict[uuid.UUID, TenantQuotaOverride] = {}
        rules_count_by_user: dict[uuid.UUID, int] = {}
        sent_count_by_user: dict[uuid.UUID, int] = {}

        if user_ids:
            ws_stmt = select(Workspace).where(Workspace.user_id.in_(user_ids))
            if allowed_mode is not None:
                ws_stmt = ws_stmt.where(Workspace.mode == allowed_mode.value)
            ws_stmt = ws_stmt.order_by(Workspace.is_default.desc(), Workspace.created_at.asc())
            for ws in (await db_session.scalars(ws_stmt)).all():
                workspaces_by_user.setdefault(ws.user_id, ws)

            ov_stmt = select(TenantQuotaOverride).where(TenantQuotaOverride.tenant_id.in_(user_ids))
            for ov in (await db_session.scalars(ov_stmt)).all():
                overrides_by_user[ov.tenant_id] = ov

            rule_counts = await db_session.execute(
                select(UserRule.user_id, func.count(UserRule.id))
                .where(UserRule.user_id.in_(user_ids))
                .group_by(UserRule.user_id)
            )
            for uid, cnt in rule_counts.all():
                rules_count_by_user[uid] = int(cnt)

            sent_counts = await db_session.execute(
                select(SentEmail.user_id, func.count(SentEmail.id))
                .where(SentEmail.user_id.in_(user_ids))
                .group_by(SentEmail.user_id)
            )
            for uid, cnt in sent_counts.all():
                sent_count_by_user[uid] = int(cnt)

    hits: list[dict[str, Any]] = []
    for u in users:
        connected: dict[str, str] = {}
        if identity_store is not None:
            raw_ch = await identity_store.list_connected_channels(str(u.id))
            connected = {ch.value: handle for ch, handle in raw_ch.items()}
        ws_hit = workspaces_by_user.get(u.id)
        ov_hit = overrides_by_user.get(u.id)
        hits.append(
            TenantSearchHitView(
                tenant_id=str(u.id),
                email=u.email,
                full_name=u.full_name,
                plan_tier=PlanTier(u.plan_tier),
                is_active=u.is_active,
                is_suspended=bool(ov_hit.is_suspended) if ov_hit is not None else False,
                active_workspace_mode=WorkspaceMode(ws_hit.mode) if ws_hit is not None else None,
                connected_channels=connected,
                memory_rules_count=rules_count_by_user.get(u.id, 0),
                emails_sent_total=sent_count_by_user.get(u.id, 0),
                created_at=u.created_at,
            ).model_dump(mode="json")
        )
    return {"tenants": hits, "count": len(hits)}


@router.get("/{tenant_id}")
async def get_tenant_detail(
    tenant_id: str,
    request: Request,
    _admin: AdminContext = Depends(
        require_admin_role(AdminRole.SUPER_ADMIN, AdminRole.OPS, AdminRole.SUPPORT)
    ),
    sessions: AsyncSessionProvider = Depends(get_admin_session_provider),
) -> dict[str, Any]:
    """Return full tenant profile summary, channels, rules count, usage stats & billing."""
    settings = resolve_request_settings(request.app.state)
    allowed_mode = settings.allowed_workspace_mode
    tenant_uuid = _parse_uuid(tenant_id, "tenant_id")
    identity_store: ChannelIdentityStore | None = getattr(request.app.state, "identity_store", None)
    memory_store: TenantMemoryStore | None = getattr(request.app.state, "tenant_memory_store", None)

    async with sessions.acquire() as db_session:
        repo = AdminTenantRepository(db_session)
        user = await repo.get_user(tenant_uuid)
        if user is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tenant not found.")
        workspaces = await repo.list_workspaces(tenant_uuid, mode=allowed_mode)
        if allowed_mode is not None and not workspaces:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Tenant not found on {settings.app_name}.",
            )
        quota_override = await repo.get_quota_override(tenant_uuid)
        rule_categories = await repo.get_rule_categories(tenant_uuid)
        gmail_email = await repo.get_active_gmail_email(tenant_uuid)
        usage_stats = await repo.get_usage_stats(tenant_uuid)
        primary_sub = await repo.get_primary_billing_subscription(tenant_uuid)

        ws_views = [repo.to_workspace_view(ws) for ws in workspaces]
        ov_view = repo.to_quota_override_view(quota_override) if quota_override else None
        sub_summary: dict[str, Any] | None = None
        if primary_sub is not None:
            sub_summary = {
                "provider": primary_sub.provider,
                "customer_id": primary_sub.customer_id,
                "subscription_id": primary_sub.subscription_id,
                "plan_tier": primary_sub.plan_tier,
                "status": primary_sub.status,
                "current_period_end": (
                    primary_sub.current_period_end.isoformat()
                    if primary_sub.current_period_end
                    else None
                ),
                "cancel_at_period_end": primary_sub.cancel_at_period_end,
            }

    connected: dict[str, str] = {}
    preferred_channel: str | None = None
    default_ws_id = ws_views[0].id if ws_views else None
    if identity_store is not None:
        raw_ch = await identity_store.list_connected_channels(str(tenant_uuid))
        connected = {ch.value: handle for ch, handle in raw_ch.items()}
        pref = await identity_store.get_preferred_chat(str(tenant_uuid), workspace_id=default_ws_id)
        preferred_channel = pref.channel.value if pref is not None else None

    profile_summary: dict[str, Any] = {}
    if memory_store is not None and default_ws_id is not None:
        profile = await memory_store.get_profile(
            user_id=str(tenant_uuid),
            workspace_id=default_ws_id,
        )
        cards = await memory_store.list_all_proof_cards(user_id=str(tenant_uuid))
        profile_summary = {
            "headline": profile.headline,
            "seniority_level": (profile.seniority_level.value if profile.seniority_level else None),
            "target_roles": list(profile.target_roles),
            "active_links_count": len(profile.active_links),
            "proof_cards_count": len(cards),
        }

    detail = TenantDetailView(
        tenant_id=str(user.id),
        email=user.email,
        full_name=user.full_name,
        plan_tier=PlanTier(user.plan_tier),
        is_active=user.is_active,
        referral_code=user.referral_code,
        bonus_days_balance=int(user.bonus_days_balance or 0),
        last_ip_address=user.last_ip_address,
        created_at=user.created_at,
        active_workspace_mode=ws_views[0].mode if ws_views else None,
        workspaces=ws_views,
        quota_override=ov_view,
        connected_channels=connected,
        preferred_channel=preferred_channel,
        gmail_connected=gmail_email is not None,
        gmail_account_email=gmail_email,
        memory_rules_count=len(rule_categories),
        memory_rule_categories=rule_categories,
        profile_summary=profile_summary,
        usage_stats=usage_stats,
        billing_subscription=sub_summary,
    )
    return {"tenant": detail.model_dump(mode="json")}


@router.post("/{tenant_id}/extend-trial")
async def extend_tenant_trial(
    tenant_id: str,
    body: ExtendTrialRequest,
    request: Request,
    actor: AdminContext = Depends(require_admin_role(AdminRole.SUPER_ADMIN, AdminRole.OPS)),
    sessions: AsyncSessionProvider = Depends(get_admin_session_provider),
) -> dict[str, Any]:
    """Extend a tenant's trial expiration date inside an audited transaction."""
    settings = resolve_request_settings(request.app.state)
    if body.trial_plan_tier is not None and not is_plan_allowed_for_product(
        body.trial_plan_tier, settings.product_line
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Plan tier {body.trial_plan_tier.value} is not available on {settings.app_name}."
            ),
        )
    default_paid_tier = (
        PlanTier.GROWTH
        if settings.product_line == ProductLine.PRODUCT_MARKETER
        else PlanTier.JOB_PRO
    )
    tenant_uuid = _parse_uuid(tenant_id, "tenant_id")
    if body.extend_days is None and body.trial_expires_at is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Provide either extend_days or trial_expires_at.",
        )

    async with sessions.acquire() as db_session:
        repo = AdminTenantRepository(db_session)
        existing_ov = await repo.get_quota_override(tenant_uuid)
        now = datetime.now(UTC)
        if body.trial_expires_at is not None:
            target_dt = (
                body.trial_expires_at.replace(tzinfo=UTC)
                if body.trial_expires_at.tzinfo is None
                else body.trial_expires_at.astimezone(UTC)
            )
            if target_dt <= now:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="trial_expires_at must be in the future.",
                )
        else:
            assert body.extend_days is not None
            base_dt = now
            if existing_ov is not None and existing_ov.trial_expires_at_override is not None:
                prev_dt = (
                    existing_ov.trial_expires_at_override.replace(tzinfo=UTC)
                    if existing_ov.trial_expires_at_override.tzinfo is None
                    else existing_ov.trial_expires_at_override.astimezone(UTC)
                )
                if prev_dt > now:
                    base_dt = prev_dt
            target_dt = base_dt + timedelta(days=body.extend_days)

        try:
            row, user, before_state, after_state = await repo.extend_trial(
                tenant_id=tenant_uuid,
                trial_expires_at=target_dt,
                trial_plan_tier=body.trial_plan_tier,
                default_paid_tier=default_paid_tier,
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

        await record_audit_log(
            db_session,
            actor_admin_id=actor.admin_id,
            action="TENANT_TRIAL_EXTENDED",
            target_type="tenant",
            target_id=str(tenant_uuid),
            before_state=before_state,
            after_state=after_state,
            reason=body.reason,
            ip_address=actor.ip_address,
            user_agent=actor.user_agent,
        )
        ov_view = repo.to_quota_override_view(row)
        plan_val = user.plan_tier

    return {
        "tenant_id": str(tenant_uuid),
        "plan_tier": plan_val,
        "quota_override": ov_view.model_dump(mode="json"),
    }


@router.post("/{tenant_id}/override-cap")
async def override_tenant_daily_cap(
    tenant_id: str,
    body: OverrideDailyCapRequest,
    actor: AdminContext = Depends(require_admin_role(AdminRole.SUPER_ADMIN, AdminRole.OPS)),
    sessions: AsyncSessionProvider = Depends(get_admin_session_provider),
) -> dict[str, Any]:
    """Override (or clear with null) a tenant's daily email send cap."""
    tenant_uuid = _parse_uuid(tenant_id, "tenant_id")
    async with sessions.acquire() as db_session:
        repo = AdminTenantRepository(db_session)
        try:
            row, before_state, after_state = await repo.override_daily_cap(
                tenant_id=tenant_uuid,
                daily_send_cap=body.daily_send_cap,
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

        await record_audit_log(
            db_session,
            actor_admin_id=actor.admin_id,
            action="TENANT_CAP_OVERRIDDEN",
            target_type="tenant",
            target_id=str(tenant_uuid),
            before_state=before_state,
            after_state=after_state,
            reason=body.reason,
            ip_address=actor.ip_address,
            user_agent=actor.user_agent,
        )
        ov_view = repo.to_quota_override_view(row)

    return {"tenant_id": str(tenant_uuid), "quota_override": ov_view.model_dump(mode="json")}


@router.post("/{tenant_id}/workspace-mode")
async def toggle_tenant_workspace_mode(
    tenant_id: str,
    body: ToggleWorkspaceModeRequest,
    request: Request,
    actor: AdminContext = Depends(require_admin_role(AdminRole.SUPER_ADMIN, AdminRole.OPS)),
    sessions: AsyncSessionProvider = Depends(get_admin_session_provider),
) -> dict[str, Any]:
    """Toggle a tenant's workspace mode (JOB_HUNT / PRODUCT_MARKETING) with audit log."""
    settings = resolve_request_settings(request.app.state)
    if settings.allowed_workspace_mode is not None and body.mode != settings.allowed_workspace_mode:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Workspace mode {body.mode.value} is not enabled on {settings.app_name}.",
        )
    tenant_uuid = _parse_uuid(tenant_id, "tenant_id")
    ws_uuid: uuid.UUID | None = None
    if body.workspace_id and body.workspace_id.strip():
        ws_uuid = _parse_uuid(body.workspace_id, "workspace_id")

    async with sessions.acquire() as db_session:
        repo = AdminTenantRepository(db_session)
        try:
            ws, ov, before_state, after_state = await repo.set_workspace_mode(
                tenant_id=tenant_uuid,
                mode=body.mode,
                workspace_id=ws_uuid,
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

        await record_audit_log(
            db_session,
            actor_admin_id=actor.admin_id,
            action="TENANT_WORKSPACE_MODE_UPDATED",
            target_type="tenant",
            target_id=str(tenant_uuid),
            before_state=before_state,
            after_state=after_state,
            reason=body.reason,
            ip_address=actor.ip_address,
            user_agent=actor.user_agent,
        )
        ws_view = repo.to_workspace_view(ws)
        ov_view = repo.to_quota_override_view(ov)

    memory_store: TenantMemoryStore | None = getattr(request.app.state, "tenant_memory_store", None)
    if memory_store is not None:
        profile = await memory_store.get_profile(
            user_id=str(tenant_uuid),
            workspace_id=ws_view.id,
        )
        await memory_store.save_profile(
            user_id=str(tenant_uuid),
            workspace_id=ws_view.id,
            profile=profile.model_copy(update={"workspace_mode": body.mode}),
        )

    return {
        "tenant_id": str(tenant_uuid),
        "workspace": ws_view.model_dump(mode="json"),
        "quota_override": ov_view.model_dump(mode="json"),
    }


@router.post("/{tenant_id}/suspend")
async def suspend_tenant(
    tenant_id: str,
    body: ReasonRequest,
    actor: AdminContext = Depends(require_admin_role(AdminRole.SUPER_ADMIN, AdminRole.OPS)),
    sessions: AsyncSessionProvider = Depends(get_admin_session_provider),
) -> dict[str, Any]:
    """Suspend a tenant account, blocking customer logins, sends, and background workers."""
    tenant_uuid = _parse_uuid(tenant_id, "tenant_id")
    async with sessions.acquire() as db_session:
        repo = AdminTenantRepository(db_session)
        try:
            user, ov, before_state, after_state = await repo.set_suspension(
                tenant_id=tenant_uuid,
                suspended=True,
                reason=body.reason,
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

        await record_audit_log(
            db_session,
            actor_admin_id=actor.admin_id,
            action="TENANT_SUSPENDED",
            target_type="tenant",
            target_id=str(tenant_uuid),
            before_state=before_state,
            after_state=after_state,
            reason=body.reason,
            ip_address=actor.ip_address,
            user_agent=actor.user_agent,
        )
        ov_view = repo.to_quota_override_view(ov)
        active_val = user.is_active

    return {
        "tenant_id": str(tenant_uuid),
        "is_active": active_val,
        "quota_override": ov_view.model_dump(mode="json"),
    }


@router.post("/{tenant_id}/unsuspend")
async def unsuspend_tenant(
    tenant_id: str,
    body: ReasonRequest,
    actor: AdminContext = Depends(require_admin_role(AdminRole.SUPER_ADMIN, AdminRole.OPS)),
    sessions: AsyncSessionProvider = Depends(get_admin_session_provider),
) -> dict[str, Any]:
    """Restore a suspended tenant account inside an audited transaction."""
    tenant_uuid = _parse_uuid(tenant_id, "tenant_id")
    async with sessions.acquire() as db_session:
        repo = AdminTenantRepository(db_session)
        try:
            user, ov, before_state, after_state = await repo.set_suspension(
                tenant_id=tenant_uuid,
                suspended=False,
                reason=None,
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

        await record_audit_log(
            db_session,
            actor_admin_id=actor.admin_id,
            action="TENANT_UNSUSPENDED",
            target_type="tenant",
            target_id=str(tenant_uuid),
            before_state=before_state,
            after_state=after_state,
            reason=body.reason,
            ip_address=actor.ip_address,
            user_agent=actor.user_agent,
        )
        ov_view = repo.to_quota_override_view(ov)
        active_val = user.is_active

    return {
        "tenant_id": str(tenant_uuid),
        "is_active": active_val,
        "quota_override": ov_view.model_dump(mode="json"),
    }


@router.post("/{tenant_id}/impersonate")
async def impersonate_tenant(
    tenant_id: str,
    body: ImpersonateTenantRequest,
    request: Request,
    actor: AdminContext = Depends(
        require_admin_role(AdminRole.SUPER_ADMIN, AdminRole.OPS, AdminRole.SUPPORT)
    ),
    sessions: AsyncSessionProvider = Depends(get_admin_session_provider),
) -> dict[str, Any]:
    """Issue a 15-minute scoped customer impersonation token (READ_ONLY by default)."""
    if body.mode == ImpersonationMode.ELEVATED and actor.role != AdminRole.SUPER_ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only SUPER_ADMIN operators may issue ELEVATED impersonation tokens.",
        )

    web_sessions: WebSessionService | None = getattr(request.app.state, "web_session_service", None)
    if web_sessions is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Web session service is not initialized.",
        )

    tenant_uuid = _parse_uuid(tenant_id, "tenant_id")
    requested_ws_uuid: uuid.UUID | None = None
    if body.workspace_id and body.workspace_id.strip():
        requested_ws_uuid = _parse_uuid(body.workspace_id, "workspace_id")

    settings = resolve_request_settings(request.app.state)
    allowed_mode = settings.allowed_workspace_mode
    async with sessions.acquire() as db_session:
        repo = AdminTenantRepository(db_session)
        user = await repo.get_user(tenant_uuid)
        if user is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tenant not found.")
        workspaces = await repo.list_workspaces(tenant_uuid, mode=allowed_mode)
        if not workspaces:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Tenant has no workspaces to impersonate on this service.",
            )
        target_ws = workspaces[0]
        if requested_ws_uuid is not None:
            matched = [w for w in workspaces if w.id == requested_ws_uuid]
            if not matched:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Requested workspace does not belong to tenant.",
                )
            target_ws = matched[0]

        quota_override = await repo.get_quota_override(tenant_uuid)
        if body.mode == ImpersonationMode.ELEVATED and (
            not user.is_active or (quota_override is not None and quota_override.is_suspended)
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Cannot issue ELEVATED impersonation for a suspended tenant.",
            )

        token, claims = web_sessions.issue_impersonation_token(
            user_id=user.id,
            workspace_id=target_ws.id,
            email=user.email or f"tenant-{user.id}@local",
            impersonated_by=actor.admin_id,
            impersonator_email=actor.email,
            mode=body.mode,
            ttl_seconds=body.ttl_seconds,
        )

        # Note: NEVER store the raw JWT/session token in audit_logs (only metadata & jti).
        await record_audit_log(
            db_session,
            actor_admin_id=actor.admin_id,
            action="TENANT_IMPERSONATION_STARTED",
            target_type="tenant",
            target_id=str(tenant_uuid),
            before_state=None,
            after_state={
                "impersonation_mode": body.mode.value,
                "impersonated_by": str(actor.admin_id),
                "workspace_id": str(target_ws.id),
                "session_jti": claims.jti,
                "expires_at": claims.exp,
            },
            reason=body.reason,
            ip_address=actor.ip_address,
            user_agent=actor.user_agent,
        )
        user_email = user.email

    resp = ImpersonationTokenView(
        access_token=token,
        expires_at=claims.exp,
        ttl_seconds=claims.exp - claims.iat,
        impersonation_mode=body.mode,
        impersonated_by=str(actor.admin_id),
        tenant_id=str(tenant_uuid),
        workspace_id=str(target_ws.id),
        user_email=user_email,
    )
    return resp.model_dump(mode="json")
