"""Isolated async SQLAlchemy repository for Admin Control Plane tables."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    AdminUser,
    AuditLog,
    BillingSubscription,
    BillingWebhookEventLog,
    EmailThread,
    FeatureFlag,
    Lead,
    OAuthCredential,
    ReferralLedger,
    ReferralRedemption,
    SentEmail,
    TenantQuotaOverride,
    User,
    UserRule,
    Workspace,
)
from app.db.repositories import WorkspaceRepository
from app.domain.admin import (
    AdminUserView,
    AuditLogView,
    BillingWebhookEventView,
    FeatureFlagView,
    TenantQuotaOverrideView,
    TenantUsageStatsView,
    TenantWorkspaceView,
    detect_referral_fraud_flags,
    redact_secrets,
)
from app.domain.enums import (
    AdminRole,
    EmailThreadStatus,
    FeatureFlagScope,
    LeadStatus,
    OAuthProvider,
    PlanTier,
    ReferralLedgerStatus,
    WorkspaceMode,
)


class AdminRepository:
    """Async repository strictly scoped to internal admin_users, audit_logs, and feature_flags."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @staticmethod
    def to_admin_user_view(row: AdminUser) -> AdminUserView:
        """Convert AdminUser ORM model into secret-free AdminUserView."""
        return AdminUserView(
            id=str(row.id),
            email=row.email,
            role=AdminRole(row.role),
            totp_enabled=bool(row.totp_secret_encrypted),
            is_active=row.is_active,
            created_at=row.created_at,
        )

    @staticmethod
    def to_audit_log_view(row: AuditLog) -> AuditLogView:
        """Convert AuditLog ORM row into AuditLogView."""
        return AuditLogView(
            id=str(row.id),
            actor_admin_id=str(row.actor_admin_id),
            action=row.action,
            target_type=row.target_type,
            target_id=row.target_id,
            before_state_json=row.before_state_json,
            after_state_json=row.after_state_json,
            reason=row.reason,
            ip_address=row.ip_address,
            user_agent=row.user_agent,
            created_at=row.created_at,
        )

    @staticmethod
    def to_feature_flag_view(row: FeatureFlag) -> FeatureFlagView:
        """Convert FeatureFlag ORM row into FeatureFlagView."""
        return FeatureFlagView(
            flag_key=row.flag_key,
            scope=FeatureFlagScope(row.scope),
            tenant_id=str(row.tenant_id) if row.tenant_id else None,
            enabled=row.enabled,
            config_json=row.config_json,
            updated_by=str(row.updated_by) if row.updated_by else None,
            updated_at=row.updated_at,
        )

    async def get_admin_by_id(self, admin_id: uuid.UUID) -> AdminUser | None:
        """Fetch an admin operator by UUID."""
        stmt = select(AdminUser).where(AdminUser.id == admin_id)
        return await self._session.scalar(stmt)

    async def get_admin_by_email(self, email: str) -> AdminUser | None:
        """Fetch an admin operator by normalized lowercase email."""
        normalized = email.strip().lower()
        stmt = select(AdminUser).where(AdminUser.email == normalized)
        return await self._session.scalar(stmt)

    async def list_admin_users(self, *, limit: int = 200) -> list[AdminUser]:
        """List internal operator accounts ordered by creation timestamp."""
        stmt = select(AdminUser).order_by(AdminUser.created_at.asc()).limit(max(1, min(limit, 500)))
        return list((await self._session.scalars(stmt)).all())

    async def upsert_admin_user(
        self,
        *,
        email: str,
        role: AdminRole,
        is_active: bool = True,
    ) -> tuple[AdminUser, dict[str, Any] | None]:
        """Create or update an internal operator account, returning (row, before_state)."""
        normalized = email.strip().lower()
        existing = await self.get_admin_by_email(normalized)
        if existing is not None:
            before = self.to_admin_user_view(existing).model_dump(mode="json")
            existing.role = role.value
            existing.is_active = is_active
            await self._session.flush()
            return existing, before

        created = AdminUser(
            email=normalized,
            role=role.value,
            is_active=is_active,
        )
        self._session.add(created)
        await self._session.flush()
        return created, None

    async def set_totp_secret_encrypted(
        self,
        *,
        admin_id: uuid.UUID,
        encrypted_secret: str | None,
    ) -> AdminUser | None:
        """Persist or clear the encrypted TOTP shared secret for an admin operator."""
        admin = await self.get_admin_by_id(admin_id)
        if admin is None:
            return None
        admin.totp_secret_encrypted = encrypted_secret
        await self._session.flush()
        return admin

    async def get_feature_flag(self, flag_key: str) -> FeatureFlag | None:
        """Fetch a feature flag or kill switch by primary key."""
        stmt = select(FeatureFlag).where(FeatureFlag.flag_key == flag_key.strip())
        return await self._session.scalar(stmt)

    async def list_feature_flags(
        self,
        *,
        scope: FeatureFlagScope | None = None,
        tenant_id: uuid.UUID | None = None,
    ) -> list[FeatureFlag]:
        """List feature flags optionally filtered by scope or tenant."""
        stmt = select(FeatureFlag).order_by(FeatureFlag.flag_key.asc())
        if scope is not None:
            stmt = stmt.where(FeatureFlag.scope == scope.value)
        if tenant_id is not None:
            stmt = stmt.where(FeatureFlag.tenant_id == tenant_id)
        return list((await self._session.scalars(stmt)).all())

    async def upsert_feature_flag(
        self,
        *,
        flag_key: str,
        scope: FeatureFlagScope,
        tenant_id: uuid.UUID | None,
        enabled: bool,
        config_json: dict[str, Any] | None,
        updated_by: uuid.UUID,
    ) -> tuple[FeatureFlag, dict[str, Any] | None]:
        """Create or update a feature flag, returning (row, before_state)."""
        cleaned_key = flag_key.strip()
        if scope == FeatureFlagScope.GLOBAL and tenant_id is not None:
            raise ValueError("GLOBAL feature flags cannot set tenant_id.")
        if scope == FeatureFlagScope.TENANT and tenant_id is None:
            raise ValueError("TENANT feature flags require a non-null tenant_id.")

        existing = await self.get_feature_flag(cleaned_key)
        now = datetime.now(UTC)
        if existing is not None:
            before = self.to_feature_flag_view(existing).model_dump(mode="json")
            existing.scope = scope.value
            existing.tenant_id = tenant_id
            existing.enabled = enabled
            existing.config_json = config_json
            existing.updated_by = updated_by
            existing.updated_at = now
            await self._session.flush()
            return existing, before

        created = FeatureFlag(
            flag_key=cleaned_key,
            scope=scope.value,
            tenant_id=tenant_id,
            enabled=enabled,
            config_json=config_json,
            updated_by=updated_by,
            updated_at=now,
        )
        self._session.add(created)
        await self._session.flush()
        return created, None

    async def list_audit_logs(
        self,
        *,
        action: str | None = None,
        actor_admin_id: uuid.UUID | None = None,
        target_type: str | None = None,
        target_id: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[AuditLog]:
        """Query append-only audit logs with optional filters, newest first."""
        stmt = select(AuditLog).order_by(AuditLog.created_at.desc())
        if action and action.strip():
            stmt = stmt.where(AuditLog.action == action.strip())
        if actor_admin_id is not None:
            stmt = stmt.where(AuditLog.actor_admin_id == actor_admin_id)
        if target_type and target_type.strip():
            stmt = stmt.where(AuditLog.target_type == target_type.strip())
        if target_id and target_id.strip():
            stmt = stmt.where(AuditLog.target_id == target_id.strip())
        stmt = stmt.offset(max(0, offset)).limit(max(1, min(limit, 500)))
        return list((await self._session.scalars(stmt)).all())


class AdminTenantRepository:
    """Operator repository for cross-tenant search, overrides, suspension & usage metrics."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @staticmethod
    def to_quota_override_view(row: TenantQuotaOverride) -> TenantQuotaOverrideView:
        return TenantQuotaOverrideView(
            tenant_id=str(row.tenant_id),
            daily_send_cap_override=row.daily_send_cap_override,
            trial_expires_at_override=row.trial_expires_at_override,
            workspace_mode_override=(
                WorkspaceMode(row.workspace_mode_override) if row.workspace_mode_override else None
            ),
            is_suspended=row.is_suspended,
            suspension_reason=row.suspension_reason,
            updated_at=row.updated_at,
        )

    @staticmethod
    def to_workspace_view(row: Workspace) -> TenantWorkspaceView:
        return TenantWorkspaceView(
            id=str(row.id),
            name=row.name,
            mode=WorkspaceMode(row.mode),
            timezone=row.timezone,
            daily_cap=row.daily_cap,
            warmup_enabled=row.warmup_enabled,
            warmup_started_at=row.warmup_started_at,
            is_default=row.is_default,
        )

    async def search_users(
        self,
        *,
        query: str | None = None,
        channel_matched_tenant_ids: set[str] | None = None,
        workspace_mode: WorkspaceMode | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[User]:
        """Search tenants by email, full_name, tenant_id, workspace_id, or channel tenant IDs."""
        stmt = select(User).order_by(User.created_at.desc())
        if workspace_mode is not None:
            mode_owner_ids = select(Workspace.user_id).where(Workspace.mode == workspace_mode.value)
            stmt = stmt.where(User.id.in_(mode_owner_ids))
        cleaned = (query or "").strip()
        extra_uuids: list[uuid.UUID] = []
        if channel_matched_tenant_ids:
            for raw_id in channel_matched_tenant_ids:
                try:
                    extra_uuids.append(uuid.UUID(str(raw_id)))
                except ValueError:
                    continue

        if cleaned:
            conditions: list[Any] = [
                func.lower(User.email).contains(cleaned.lower(), autoescape=True),
                func.lower(User.full_name).contains(cleaned.lower(), autoescape=True),
                func.lower(User.referral_code) == cleaned.lower(),
            ]
            try:
                parsed_uuid = uuid.UUID(cleaned)
                conditions.append(User.id == parsed_uuid)
                ws_owner_ids = select(Workspace.user_id).where(Workspace.id == parsed_uuid)
                conditions.append(User.id.in_(ws_owner_ids))
            except ValueError:
                pass
            if extra_uuids:
                conditions.append(User.id.in_(extra_uuids))
            stmt = stmt.where(or_(*conditions))
        elif extra_uuids:
            stmt = stmt.where(User.id.in_(extra_uuids))

        stmt = stmt.offset(max(0, offset)).limit(max(1, min(limit, 200)))
        return list((await self._session.scalars(stmt)).all())

    async def get_user(self, tenant_id: uuid.UUID) -> User | None:
        return await self._session.get(User, tenant_id)

    async def list_workspaces(
        self,
        tenant_id: uuid.UUID,
        *,
        mode: WorkspaceMode | None = None,
    ) -> list[Workspace]:
        stmt = select(Workspace).where(Workspace.user_id == tenant_id)
        if mode is not None:
            stmt = stmt.where(Workspace.mode == mode.value)
        stmt = stmt.order_by(Workspace.is_default.desc(), Workspace.created_at.asc())
        return list((await self._session.scalars(stmt)).all())

    async def get_quota_override(self, tenant_id: uuid.UUID) -> TenantQuotaOverride | None:
        return await self._session.get(TenantQuotaOverride, tenant_id)

    async def get_rule_categories(self, tenant_id: uuid.UUID) -> list[str]:
        stmt = select(UserRule.category).where(UserRule.user_id == tenant_id)
        return list((await self._session.scalars(stmt)).all())

    async def get_active_gmail_email(self, tenant_id: uuid.UUID) -> str | None:
        stmt = (
            select(OAuthCredential.account_email)
            .where(
                OAuthCredential.user_id == tenant_id,
                OAuthCredential.provider == OAuthProvider.GOOGLE_GMAIL.value,
                OAuthCredential.revoked_at.is_(None),
            )
            .order_by(OAuthCredential.updated_at.desc())
            .limit(1)
        )
        return await self._session.scalar(stmt)

    async def get_usage_stats(
        self,
        tenant_id: uuid.UUID,
        *,
        now: datetime | None = None,
    ) -> TenantUsageStatsView:
        anchor = now or datetime.now(UTC)
        cutoff_30d = anchor - timedelta(days=30)

        leads_total = int(
            (
                await self._session.scalar(
                    select(func.count(Lead.id)).where(Lead.user_id == tenant_id)
                )
            )
            or 0
        )
        leads_sent = int(
            (
                await self._session.scalar(
                    select(func.count(Lead.id)).where(
                        Lead.user_id == tenant_id,
                        Lead.status == LeadStatus.SENT.value,
                    )
                )
            )
            or 0
        )
        emails_sent_total = int(
            (
                await self._session.scalar(
                    select(func.count(SentEmail.id)).where(SentEmail.user_id == tenant_id)
                )
            )
            or 0
        )
        emails_sent_last_30d = int(
            (
                await self._session.scalar(
                    select(func.count(SentEmail.id)).where(
                        SentEmail.user_id == tenant_id,
                        SentEmail.sent_at >= cutoff_30d,
                    )
                )
            )
            or 0
        )
        active_threads = int(
            (
                await self._session.scalar(
                    select(func.count(EmailThread.id)).where(
                        EmailThread.user_id == tenant_id,
                        EmailThread.status == EmailThreadStatus.ACTIVE.value,
                    )
                )
            )
            or 0
        )
        replied_threads = int(
            (
                await self._session.scalar(
                    select(func.count(EmailThread.id)).where(
                        EmailThread.user_id == tenant_id,
                        EmailThread.status == EmailThreadStatus.REPLIED.value,
                    )
                )
            )
            or 0
        )
        bounced_threads = int(
            (
                await self._session.scalar(
                    select(func.count(EmailThread.id)).where(
                        EmailThread.user_id == tenant_id,
                        EmailThread.status == EmailThreadStatus.BOUNCED.value,
                    )
                )
            )
            or 0
        )
        return TenantUsageStatsView(
            leads_total=leads_total,
            leads_sent=leads_sent,
            emails_sent_total=emails_sent_total,
            emails_sent_last_30d=emails_sent_last_30d,
            active_threads=active_threads,
            replied_threads=replied_threads,
            bounced_threads=bounced_threads,
        )

    async def get_primary_billing_subscription(
        self, tenant_id: uuid.UUID
    ) -> BillingSubscription | None:
        stmt = (
            select(BillingSubscription)
            .where(BillingSubscription.user_id == tenant_id)
            .order_by(BillingSubscription.updated_at.desc(), BillingSubscription.created_at.desc())
            .limit(1)
        )
        return await self._session.scalar(stmt)

    async def _ensure_override_row(
        self, tenant_id: uuid.UUID
    ) -> tuple[TenantQuotaOverride, dict[str, Any] | None]:
        existing = await self.get_quota_override(tenant_id)
        if existing is not None:
            return existing, self.to_quota_override_view(existing).model_dump(mode="json")
        row = TenantQuotaOverride(tenant_id=tenant_id, is_suspended=False)
        self._session.add(row)
        await self._session.flush()
        return row, None

    async def extend_trial(
        self,
        *,
        tenant_id: uuid.UUID,
        trial_expires_at: datetime,
        trial_plan_tier: PlanTier | None = None,
        default_paid_tier: PlanTier = PlanTier.JOB_PRO,
    ) -> tuple[TenantQuotaOverride, User, dict[str, Any] | None, dict[str, Any]]:
        user = await self.get_user(tenant_id)
        if user is None:
            raise ValueError("Tenant not found.")
        row, before_override = await self._ensure_override_row(tenant_id)
        before_state = {
            "plan_tier": user.plan_tier,
            "quota_override": before_override,
        }
        row.trial_expires_at_override = trial_expires_at
        row.updated_at = datetime.now(UTC)
        target_tier = (
            trial_plan_tier
            if trial_plan_tier is not None
            else (
                default_paid_tier
                if PlanTier(user.plan_tier) == PlanTier.FREE
                else PlanTier(user.plan_tier)
            )
        )
        if target_tier.value != user.plan_tier:
            await WorkspaceRepository(self._session).update_user_plan_tier(
                tenant_id,
                target_tier,
                sync_workspace_cap=True,
            )
        await self._session.flush()
        after_state = {
            "plan_tier": user.plan_tier,
            "quota_override": self.to_quota_override_view(row).model_dump(mode="json"),
        }
        return row, user, before_state, after_state

    async def override_daily_cap(
        self,
        *,
        tenant_id: uuid.UUID,
        daily_send_cap: int | None,
    ) -> tuple[TenantQuotaOverride, dict[str, Any] | None, dict[str, Any]]:
        user = await self.get_user(tenant_id)
        if user is None:
            raise ValueError("Tenant not found.")
        row, before_override = await self._ensure_override_row(tenant_id)
        before_state = {"quota_override": before_override}
        row.daily_send_cap_override = daily_send_cap
        row.updated_at = datetime.now(UTC)
        await self._session.flush()
        after_state = {"quota_override": self.to_quota_override_view(row).model_dump(mode="json")}
        return row, before_state, after_state

    async def set_workspace_mode(
        self,
        *,
        tenant_id: uuid.UUID,
        mode: WorkspaceMode,
        workspace_id: uuid.UUID | None = None,
    ) -> tuple[Workspace, TenantQuotaOverride, dict[str, Any], dict[str, Any]]:
        user = await self.get_user(tenant_id)
        if user is None:
            raise ValueError("Tenant not found.")
        workspaces = await self.list_workspaces(tenant_id)
        if not workspaces:
            raise ValueError("Tenant has no workspaces.")
        target_ws: Workspace | None = None
        if workspace_id is not None:
            for ws in workspaces:
                if ws.id == workspace_id:
                    target_ws = ws
                    break
            if target_ws is None:
                raise ValueError("Workspace does not belong to tenant.")
        else:
            target_ws = workspaces[0]

        row, before_override = await self._ensure_override_row(tenant_id)
        before_state = {
            "workspace_id": str(target_ws.id),
            "workspace_mode": target_ws.mode,
            "quota_override": before_override,
        }
        target_ws.mode = mode.value
        row.workspace_mode_override = mode.value
        row.updated_at = datetime.now(UTC)
        await self._session.flush()
        after_state = {
            "workspace_id": str(target_ws.id),
            "workspace_mode": target_ws.mode,
            "quota_override": self.to_quota_override_view(row).model_dump(mode="json"),
        }
        return target_ws, row, before_state, after_state

    async def set_suspension(
        self,
        *,
        tenant_id: uuid.UUID,
        suspended: bool,
        reason: str | None,
    ) -> tuple[User, TenantQuotaOverride, dict[str, Any], dict[str, Any]]:
        user = await self.get_user(tenant_id)
        if user is None:
            raise ValueError("Tenant not found.")
        row, before_override = await self._ensure_override_row(tenant_id)
        before_state = {
            "is_active": user.is_active,
            "quota_override": before_override,
        }
        row.is_suspended = suspended
        row.suspension_reason = reason.strip()[:500] if (suspended and reason) else None
        row.updated_at = datetime.now(UTC)
        user.is_active = not suspended
        await self._session.flush()
        after_state = {
            "is_active": user.is_active,
            "quota_override": self.to_quota_override_view(row).model_dump(mode="json"),
        }
        return user, row, before_state, after_state


class AdminBillingRepository:
    """Operator repository for inspecting MoR webhook queues and tenant subscriptions."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @staticmethod
    def to_webhook_view(row: BillingWebhookEventLog) -> BillingWebhookEventView:
        sanitized_payload = (
            redact_secrets(row.payload_json) if row.payload_json is not None else None
        )
        return BillingWebhookEventView(
            id=str(row.id),
            provider=row.provider,
            event_id=row.event_id,
            event_type=row.event_type,
            tenant_id=str(row.user_id) if row.user_id else None,
            payload_json=sanitized_payload if isinstance(sanitized_payload, dict) else None,
            status=row.status,
            error_message=row.error_message,
            received_at=row.received_at,
            processed_at=row.processed_at,
        )

    async def list_webhook_events(
        self,
        *,
        provider: str | None = None,
        status: str | None = None,
        tenant_id: uuid.UUID | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[BillingWebhookEventLog]:
        stmt = select(BillingWebhookEventLog).order_by(
            BillingWebhookEventLog.processed_at.desc(),
            BillingWebhookEventLog.created_at.desc(),
        )
        if provider and provider.strip():
            stmt = stmt.where(
                func.lower(BillingWebhookEventLog.provider) == provider.strip().lower()
            )
        if status and status.strip():
            stmt = stmt.where(func.upper(BillingWebhookEventLog.status) == status.strip().upper())
        if tenant_id is not None:
            stmt = stmt.where(BillingWebhookEventLog.user_id == tenant_id)
        stmt = stmt.offset(max(0, offset)).limit(max(1, min(limit, 500)))
        return list((await self._session.scalars(stmt)).all())

    async def get_webhook_event_by_id(self, webhook_id: uuid.UUID) -> BillingWebhookEventLog | None:
        return await self._session.get(BillingWebhookEventLog, webhook_id)

    async def list_tenant_subscriptions(self, tenant_id: uuid.UUID) -> list[BillingSubscription]:
        stmt = (
            select(BillingSubscription)
            .where(BillingSubscription.user_id == tenant_id)
            .order_by(BillingSubscription.updated_at.desc())
        )
        return list((await self._session.scalars(stmt)).all())


class AdminReferralRepository:
    """Operator repository for referral ledger inspection, fraud scanning & voiding."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def sync_missing_ledger_entries(self) -> int:
        """Backfill ReferralLedger rows for any ReferralRedemption created outside A2."""
        redemptions = list((await self._session.scalars(select(ReferralRedemption))).all())
        if not redemptions:
            return 0
        existing_referred = set(
            (await self._session.scalars(select(ReferralLedger.referred_tenant_id))).all()
        )
        created = 0
        for red in redemptions:
            if red.referee_user_id in existing_referred:
                continue
            status_val = (
                ReferralLedgerStatus.VOIDED.value
                if red.status.lower() == "voided"
                else ReferralLedgerStatus.CREDITED.value
            )
            referee = await self._session.get(User, red.referee_user_id)
            entry = ReferralLedger(
                referrer_tenant_id=red.referrer_user_id,
                referred_tenant_id=red.referee_user_id,
                referral_code=red.referral_code,
                status=status_val,
                commission_cents=0,
                fraud_flags_json=[],
                ip_address=referee.last_ip_address if referee else None,
                created_at=red.created_at,
            )
            self._session.add(entry)
            created += 1
        if created:
            await self._session.flush()
        return created

    async def list_referrals(
        self,
        *,
        status: str | None = None,
        flagged_only: bool = False,
        referrer_tenant_id: uuid.UUID | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[ReferralLedger]:
        stmt = select(ReferralLedger).order_by(ReferralLedger.created_at.desc())
        if status and status.strip():
            stmt = stmt.where(func.upper(ReferralLedger.status) == status.strip().upper())
        if flagged_only:
            stmt = stmt.where(ReferralLedger.status == ReferralLedgerStatus.FLAGGED.value)
        if referrer_tenant_id is not None:
            stmt = stmt.where(ReferralLedger.referrer_tenant_id == referrer_tenant_id)
        stmt = stmt.offset(max(0, offset)).limit(max(1, min(limit, 500)))
        return list((await self._session.scalars(stmt)).all())

    async def get_referral_by_id(self, referral_id: uuid.UUID) -> ReferralLedger | None:
        return await self._session.get(ReferralLedger, referral_id)

    async def scan_all_referrals_for_fraud(self) -> tuple[int, int]:
        """Evaluate fraud rules across all referral_ledger entries, returning (scanned, flagged)."""
        await self.sync_missing_ledger_entries()
        entries = list((await self._session.scalars(select(ReferralLedger))).all())
        if not entries:
            return 0, 0

        ip_counts: dict[str, int] = {}
        user_ids: set[uuid.UUID] = set()
        for entry in entries:
            user_ids.add(entry.referrer_tenant_id)
            user_ids.add(entry.referred_tenant_id)
            if entry.ip_address and entry.ip_address.strip().lower() not in {"", "unknown"}:
                key = entry.ip_address.strip()
                ip_counts[key] = ip_counts.get(key, 0) + 1

        users_by_id: dict[uuid.UUID, User] = {}
        if user_ids:
            for user in (
                await self._session.scalars(select(User).where(User.id.in_(list(user_ids))))
            ).all():
                users_by_id[user.id] = user

        flagged_count = 0
        for entry in entries:
            referrer = users_by_id.get(entry.referrer_tenant_id)
            referred = users_by_id.get(entry.referred_tenant_id)
            effective_ip = entry.ip_address or (referred.last_ip_address if referred else None)
            cluster_n = ip_counts.get(effective_ip, 0) if effective_ip else 0
            flags = detect_referral_fraud_flags(
                referrer_tenant_id=str(entry.referrer_tenant_id),
                referred_tenant_id=str(entry.referred_tenant_id),
                referrer_email=referrer.email if referrer else None,
                referred_email=referred.email if referred else None,
                referrer_ip=referrer.last_ip_address if referrer else None,
                referred_ip=effective_ip,
                ip_cluster_count=cluster_n,
                referrer_referred_by_tenant_id=(
                    str(referrer.referred_by_user_id)
                    if referrer and referrer.referred_by_user_id
                    else None
                ),
            )
            entry.fraud_flags_json = flags
            if flags and entry.status not in {
                ReferralLedgerStatus.VOIDED.value,
                ReferralLedgerStatus.APPROVED.value,
            }:
                entry.status = ReferralLedgerStatus.FLAGGED.value
                flagged_count += 1
            elif entry.status == ReferralLedgerStatus.FLAGGED.value:
                flagged_count += 1

        await self._session.flush()
        return len(entries), flagged_count

    async def apply_referral_decision(
        self,
        *,
        referral_id: uuid.UUID,
        status: ReferralLedgerStatus,
        commission_cents: int | None = None,
    ) -> tuple[ReferralLedger, dict[str, Any], dict[str, Any]]:
        entry = await self.get_referral_by_id(referral_id)
        if entry is None:
            raise ValueError("Referral ledger entry not found.")

        before_status = entry.status
        before_state = {
            "status": before_status,
            "commission_cents": entry.commission_cents,
            "fraud_flags_json": entry.fraud_flags_json,
        }
        entry.status = status.value
        if commission_cents is not None:
            entry.commission_cents = max(0, commission_cents)

        if status == ReferralLedgerStatus.VOIDED:
            entry.commission_cents = 0
            red = await self._session.scalar(
                select(ReferralRedemption).where(
                    ReferralRedemption.referee_user_id == entry.referred_tenant_id
                )
            )
            if red is not None and red.status != "voided":
                red.status = "voided"
                referrer = await self._session.get(User, entry.referrer_tenant_id)
                referred = await self._session.get(User, entry.referred_tenant_id)
                if referrer is not None:
                    referrer.bonus_days_balance = max(
                        0, int(referrer.bonus_days_balance or 0) - red.referrer_bonus_days
                    )
                if referred is not None:
                    referred.bonus_days_balance = max(
                        0, int(referred.bonus_days_balance or 0) - red.referee_bonus_days
                    )
        elif before_status == ReferralLedgerStatus.VOIDED.value and status in {
            ReferralLedgerStatus.APPROVED,
            ReferralLedgerStatus.CREDITED,
        }:
            red = await self._session.scalar(
                select(ReferralRedemption).where(
                    ReferralRedemption.referee_user_id == entry.referred_tenant_id
                )
            )
            if red is not None and red.status == "voided":
                red.status = "credited"
                referrer = await self._session.get(User, entry.referrer_tenant_id)
                referred = await self._session.get(User, entry.referred_tenant_id)
                if referrer is not None:
                    referrer.bonus_days_balance = (
                        int(referrer.bonus_days_balance or 0) + red.referrer_bonus_days
                    )
                if referred is not None:
                    referred.bonus_days_balance = (
                        int(referred.bonus_days_balance or 0) + red.referee_bonus_days
                    )

        await self._session.flush()
        after_state = {
            "status": entry.status,
            "commission_cents": entry.commission_cents,
            "fraud_flags_json": entry.fraud_flags_json,
        }
        return entry, before_state, after_state
