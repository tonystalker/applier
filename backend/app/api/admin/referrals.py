"""Part A2 Admin referral ledger viewer, fraud detector scan & moderation endpoints."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.agents.profile_manager import AsyncSessionProvider
from app.api.admin.deps import get_admin_session_provider, require_admin_role
from app.db.admin_repositories import AdminReferralRepository
from app.db.models import User
from app.domain.admin import AdminContext, ReferralLedgerView
from app.domain.enums import AdminRole, ReferralLedgerStatus
from app.services.admin_audit import record_audit_log

router = APIRouter(prefix="/referrals", tags=["admin-referrals"])


class ReferralScanRequest(BaseModel):
    """Payload triggering an audited referral fraud detection scan."""

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(
        default="Operator-initiated referral fraud scan",
        min_length=3,
        max_length=500,
    )


class ReferralDecisionRequest(BaseModel):
    """Payload approving, flagging, or voiding a referral ledger entry."""

    model_config = ConfigDict(extra="forbid")

    decision: Literal["APPROVE", "FLAG", "VOID"]
    commission_cents: int | None = Field(default=None, ge=0, le=1_000_000)
    reason: str = Field(min_length=3, max_length=500)


@router.get("")
async def list_referrals(
    referral_status: str | None = Query(default=None, alias="status"),
    flagged_only: bool = Query(default=False),
    referrer_tenant_id: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    _admin: AdminContext = Depends(
        require_admin_role(AdminRole.SUPER_ADMIN, AdminRole.OPS, AdminRole.SUPPORT)
    ),
    sessions: AsyncSessionProvider = Depends(get_admin_session_provider),
) -> dict[str, Any]:
    """List referral ledger entries with fraud flags and participant emails."""
    referrer_uuid: uuid.UUID | None = None
    if referrer_tenant_id and referrer_tenant_id.strip():
        try:
            referrer_uuid = uuid.UUID(referrer_tenant_id.strip())
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid referrer_tenant_id UUID.",
            ) from exc

    async with sessions.acquire() as db_session:
        repo = AdminReferralRepository(db_session)
        await repo.sync_missing_ledger_entries()
        rows = await repo.list_referrals(
            status=referral_status,
            flagged_only=flagged_only,
            referrer_tenant_id=referrer_uuid,
            limit=limit,
            offset=offset,
        )
        user_ids: set[uuid.UUID] = set()
        for r in rows:
            user_ids.add(r.referrer_tenant_id)
            user_ids.add(r.referred_tenant_id)
        emails_by_id: dict[uuid.UUID, str | None] = {}
        if user_ids:
            for u in (
                await db_session.scalars(select(User).where(User.id.in_(list(user_ids))))
            ).all():
                emails_by_id[u.id] = u.email

        views = [
            ReferralLedgerView(
                id=str(r.id),
                referrer_tenant_id=str(r.referrer_tenant_id),
                referrer_email=emails_by_id.get(r.referrer_tenant_id),
                referred_tenant_id=str(r.referred_tenant_id),
                referred_email=emails_by_id.get(r.referred_tenant_id),
                referral_code=r.referral_code,
                status=ReferralLedgerStatus(r.status),
                commission_cents=r.commission_cents,
                fraud_flags_json=list(r.fraud_flags_json or []),
                ip_address=r.ip_address,
                created_at=r.created_at,
            ).model_dump(mode="json")
            for r in rows
        ]
    return {"referrals": views, "count": len(views)}


@router.post("/scan")
async def scan_referral_fraud(
    body: ReferralScanRequest | None = None,
    actor: AdminContext = Depends(require_admin_role(AdminRole.SUPER_ADMIN, AdminRole.OPS)),
    sessions: AsyncSessionProvider = Depends(get_admin_session_provider),
) -> dict[str, Any]:
    """Run fraud heuristics (IP clusters, alias self-referrals, disposable domains)."""
    reason = body.reason if body is not None else "Operator-initiated referral fraud scan"
    async with sessions.acquire() as db_session:
        repo = AdminReferralRepository(db_session)
        scanned, flagged = await repo.scan_all_referrals_for_fraud()
        await record_audit_log(
            db_session,
            actor_admin_id=actor.admin_id,
            action="REFERRAL_FRAUD_SCANNED",
            target_type="referral_ledger",
            target_id="all",
            before_state=None,
            after_state={"scanned": scanned, "flagged": flagged},
            reason=reason,
            ip_address=actor.ip_address,
            user_agent=actor.user_agent,
        )
    return {"scanned": scanned, "flagged": flagged}


@router.post("/{referral_id}/decision")
async def decide_referral_entry(
    referral_id: str,
    body: ReferralDecisionRequest,
    actor: AdminContext = Depends(require_admin_role(AdminRole.SUPER_ADMIN, AdminRole.OPS)),
    sessions: AsyncSessionProvider = Depends(get_admin_session_provider),
) -> dict[str, Any]:
    """Approve, flag, or void (clawing back bonus days) a referral ledger entry."""
    try:
        referral_uuid = uuid.UUID(referral_id.strip())
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid referral_id UUID.",
        ) from exc

    status_map = {
        "APPROVE": ReferralLedgerStatus.APPROVED,
        "FLAG": ReferralLedgerStatus.FLAGGED,
        "VOID": ReferralLedgerStatus.VOIDED,
    }
    target_status = status_map[body.decision]

    async with sessions.acquire() as db_session:
        repo = AdminReferralRepository(db_session)
        try:
            entry, before_state, after_state = await repo.apply_referral_decision(
                referral_id=referral_uuid,
                status=target_status,
                commission_cents=body.commission_cents,
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

        action_map = {
            "APPROVE": "REFERRAL_APPROVED",
            "FLAG": "REFERRAL_FLAGGED",
            "VOID": "REFERRAL_VOIDED",
        }
        await record_audit_log(
            db_session,
            actor_admin_id=actor.admin_id,
            action=action_map[body.decision],
            target_type="referral_ledger",
            target_id=str(entry.id),
            before_state=before_state,
            after_state=after_state,
            reason=body.reason,
            ip_address=actor.ip_address,
            user_agent=actor.user_agent,
        )
        referrer = await db_session.get(User, entry.referrer_tenant_id)
        referred = await db_session.get(User, entry.referred_tenant_id)
        view = ReferralLedgerView(
            id=str(entry.id),
            referrer_tenant_id=str(entry.referrer_tenant_id),
            referrer_email=referrer.email if referrer else None,
            referred_tenant_id=str(entry.referred_tenant_id),
            referred_email=referred.email if referred else None,
            referral_code=entry.referral_code,
            status=ReferralLedgerStatus(entry.status),
            commission_cents=entry.commission_cents,
            fraud_flags_json=list(entry.fraud_flags_json or []),
            ip_address=entry.ip_address,
            created_at=entry.created_at,
        )
    return {"referral": view.model_dump(mode="json")}
