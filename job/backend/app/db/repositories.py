"""Strictly tenant-scoped async repositories for relational & Layer 3 ledger operations."""

from __future__ import annotations

import math
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, case, delete, func, or_, select, text
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.crypto import TokenCipher
from app.db.models import (
    BillingSubscription,
    BillingWebhookEventLog,
    EmailThread,
    EmailType,
    FounderSaturationLog,
    Lead,
    OAuthCredential,
    ReferralLedger,
    ReferralRedemption,
    SentEmail,
    SharedContact,
    SharedStartup,
    TenantQuotaOverride,
    User,
    UserRule,
    Workspace,
)
from app.domain.admin import detect_referral_fraud_flags
from app.domain.agent import ApplicationRecordSummary
from app.domain.billing import (
    BillingProvider,
    BillingSubscriptionRecord,
    SubscriptionStatus,
)
from app.domain.discovery import is_generic_company_email
from app.domain.drafting import DEFAULT_EMAIL_PLAYBOOKS, resolve_default_playbook
from app.domain.email_dispatch import PLAN_DAILY_SEND_CAPS
from app.domain.enums import (
    EmailThreadStatus,
    EmployeeBand,
    LeadStatus,
    OAuthProvider,
    PlanTier,
    ReferralLedgerStatus,
    RuleCategory,
    SeniorityLevel,
    VerificationStatus,
    WorkspaceMode,
)
from app.domain.growth import generate_referral_code
from app.domain.memory import EmailTypeConfig
from app.domain.saas import (
    DashboardAnalyticsSummary,
    LedgerRowView,
    PlaybookAnalyticsRow,
    SentEmailRecordView,
    ThreadDetailView,
)


class TenantAccessError(PermissionError):
    """Raised when a workspace or resource does not belong to the authenticated user."""


class WorkspaceRepository:
    """Manages users and tenant workspaces with strict ownership checks."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create_user_with_default_workspace(
        self,
        *,
        email: str | None = None,
        full_name: str | None = None,
        plan_tier: PlanTier = PlanTier.FREE,
        mode: WorkspaceMode = WorkspaceMode.JOB_HUNT,
        timezone: str = "UTC",
        daily_cap: int = 10,
        workspace_name: str = "Default",
    ) -> tuple[User, Workspace]:
        """Create a new user and default workspace atomically."""
        user = User(email=email, full_name=full_name, plan_tier=plan_tier.value)
        self._session.add(user)
        await self._session.flush()

        workspace = Workspace(
            user_id=user.id,
            name=workspace_name,
            mode=mode.value,
            timezone=timezone,
            daily_cap=daily_cap,
            is_default=True,
        )
        self._session.add(workspace)
        await self._session.flush()
        return user, workspace

    async def get_workspace(self, user_id: uuid.UUID, workspace_id: uuid.UUID) -> Workspace:
        """Fetch a workspace strictly scoped to user_id, raising TenantAccessError otherwise."""
        stmt = select(Workspace).where(
            Workspace.id == workspace_id,
            Workspace.user_id == user_id,
        )
        workspace = await self._session.scalar(stmt)
        if workspace is None:
            raise TenantAccessError("Workspace not found for authenticated user.")
        return workspace

    async def list_user_workspaces(self, user_id: uuid.UUID) -> list[Workspace]:
        """List all workspaces owned by user_id."""
        stmt = (
            select(Workspace)
            .where(Workspace.user_id == user_id)
            .order_by(Workspace.created_at.asc())
        )
        return list((await self._session.scalars(stmt)).all())

    async def list_active_workspaces(
        self,
        *,
        limit: int = 500,
        offset: int = 0,
        mode: WorkspaceMode | None = None,
    ) -> list[tuple[uuid.UUID, uuid.UUID]]:
        """List (user_id, workspace_id) pairs for active tenants for background workers."""
        stmt = (
            select(Workspace.user_id, Workspace.id)
            .join(User, Workspace.user_id == User.id)
            .where(User.is_active.is_(True))
        )
        if mode is not None:
            stmt = stmt.where(Workspace.mode == mode.value)
        stmt = (
            stmt.order_by(Workspace.created_at.asc(), Workspace.id.asc())
            .offset(offset)
            .limit(limit)
        )
        rows = (await self._session.execute(stmt)).all()
        return [(row[0], row[1]) for row in rows]

    async def list_active_workspace_models(
        self,
        *,
        limit: int = 500,
        offset: int = 0,
        mode: WorkspaceMode | None = None,
    ) -> list[Workspace]:
        """List active Workspace ORM rows for scheduled workers (morning drop, retries)."""
        stmt = (
            select(Workspace)
            .join(User, Workspace.user_id == User.id)
            .where(User.is_active.is_(True))
        )
        if mode is not None:
            stmt = stmt.where(Workspace.mode == mode.value)
        stmt = (
            stmt.order_by(Workspace.created_at.asc(), Workspace.id.asc())
            .offset(offset)
            .limit(limit)
        )
        return list((await self._session.scalars(stmt)).all())

    async def get_default_workspace(
        self,
        user_id: uuid.UUID,
        *,
        mode: WorkspaceMode | None = None,
    ) -> Workspace:
        """Return the user's default workspace (optionally filtered by mode)."""
        stmt = select(Workspace).where(Workspace.user_id == user_id)
        if mode is not None:
            stmt = stmt.where(Workspace.mode == mode.value)
        stmt = stmt.order_by(Workspace.is_default.desc(), Workspace.created_at.asc()).limit(1)
        workspace = await self._session.scalar(stmt)
        if workspace is None:
            raise TenantAccessError("No workspace found for authenticated user.")
        return workspace

    async def update_workspace_mode(
        self,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        mode: WorkspaceMode,
    ) -> Workspace:
        """Switch workspace between JOB_HUNT and PRODUCT_MARKETING safely."""
        workspace = await self.get_workspace(user_id, workspace_id)
        workspace.mode = mode.value
        await self._session.flush()
        return workspace

    async def update_workspace_settings(
        self,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        *,
        mode: WorkspaceMode | None = None,
        daily_cap: int | None = None,
        timezone: str | None = None,
        warmup_enabled: bool | None = None,
        name: str | None = None,
    ) -> Workspace:
        """Update workspace mode, daily_cap, timezone, warmup_enabled, or name for owner."""
        workspace = await self.get_workspace(user_id, workspace_id)
        if mode is not None:
            workspace.mode = mode.value
        if daily_cap is not None:
            workspace.daily_cap = daily_cap
        if timezone is not None:
            workspace.timezone = timezone
        if warmup_enabled is not None:
            workspace.warmup_enabled = warmup_enabled
        if name is not None and name.strip():
            workspace.name = name.strip()[:120]
        await self._session.flush()
        return workspace

    async def get_user_by_id(self, user_id: uuid.UUID) -> User | None:
        """Return active or inactive User by primary key."""
        return await self._session.scalar(select(User).where(User.id == user_id))

    async def get_user_by_email(self, email: str) -> User | None:
        """Return User by normalized email address."""
        normalized = email.strip().lower()
        return await self._session.scalar(select(User).where(func.lower(User.email) == normalized))

    async def get_or_create_workspace_for_mode(
        self,
        user_id: uuid.UUID,
        *,
        mode: WorkspaceMode,
        workspace_name: str | None = None,
        timezone: str = "UTC",
        daily_cap: int = 10,
    ) -> Workspace:
        """Return user's workspace matching `mode`, creating one if absent."""
        stmt = (
            select(Workspace)
            .where(
                Workspace.user_id == user_id,
                Workspace.mode == mode.value,
            )
            .order_by(Workspace.is_default.desc(), Workspace.created_at.asc())
            .limit(1)
        )
        existing = await self._session.scalar(stmt)
        if existing is not None:
            return existing

        has_any = await self._session.scalar(
            select(Workspace.id).where(Workspace.user_id == user_id).limit(1)
        )
        default_name = workspace_name or (
            "Job Search" if mode == WorkspaceMode.JOB_HUNT else "GTM Campaigns"
        )
        workspace = Workspace(
            user_id=user_id,
            name=default_name[:120],
            mode=mode.value,
            timezone=timezone,
            daily_cap=daily_cap,
            is_default=has_any is None,
        )
        self._session.add(workspace)
        await self._session.flush()
        return workspace

    async def get_or_create_user_by_email(
        self,
        *,
        email: str,
        full_name: str | None = None,
        plan_tier: PlanTier = PlanTier.FREE,
        mode: WorkspaceMode = WorkspaceMode.JOB_HUNT,
        timezone: str = "UTC",
        workspace_name: str = "Default",
        enforce_mode_workspace: bool = False,
    ) -> tuple[User, Workspace, bool]:
        """Look up existing user+workspace by email or create them atomically."""
        normalized = email.strip().lower()
        existing_user = await self.get_user_by_email(normalized)
        if existing_user is not None:
            if full_name and not existing_user.full_name:
                existing_user.full_name = full_name.strip()[:200]
                await self._session.flush()
            if enforce_mode_workspace:
                workspace = await self.get_or_create_workspace_for_mode(
                    existing_user.id,
                    mode=mode,
                    workspace_name=workspace_name if workspace_name != "Default" else None,
                    timezone=timezone,
                )
            else:
                workspace = await self.get_default_workspace(existing_user.id)
            return existing_user, workspace, False

        user, workspace = await self.create_user_with_default_workspace(
            email=normalized,
            full_name=full_name.strip()[:200] if full_name else None,
            plan_tier=plan_tier,
            mode=mode,
            timezone=timezone,
            workspace_name=workspace_name,
        )
        return user, workspace, True

    async def update_user_plan_tier(
        self,
        user_id: uuid.UUID,
        plan_tier: PlanTier,
        *,
        sync_workspace_cap: bool = True,
    ) -> User:
        """Update user's PlanTier entitlement and optionally sync workspace daily_cap."""
        user = await self.get_user_by_id(user_id)
        if user is None:
            raise TenantAccessError("Authenticated user not found.")
        previous_cap = PLAN_DAILY_SEND_CAPS.get(PlanTier(user.plan_tier), 0)
        user.plan_tier = plan_tier.value
        if sync_workspace_cap:
            tier_cap = PLAN_DAILY_SEND_CAPS[plan_tier]
            workspaces = await self.list_user_workspaces(user_id)
            for ws in workspaces:
                if tier_cap == 0:
                    ws.daily_cap = 0
                elif (
                    previous_cap == 0
                    or ws.daily_cap <= 0
                    or ws.daily_cap == previous_cap
                    or ws.daily_cap > tier_cap
                ):
                    ws.daily_cap = tier_cap
        await self._session.flush()
        return user

    async def get_workspace_with_user(
        self,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
    ) -> tuple[Workspace, User]:
        """Fetch a workspace and owning User strictly scoped to user_id."""
        stmt = (
            select(Workspace, User)
            .join(User, Workspace.user_id == User.id)
            .where(
                Workspace.id == workspace_id,
                Workspace.user_id == user_id,
            )
        )
        row = (await self._session.execute(stmt)).first()
        if row is None:
            raise TenantAccessError("Workspace not found for authenticated user.")
        return row[0], row[1]

    async def ensure_warmup_started(
        self,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        *,
        started_at: datetime | None = None,
    ) -> datetime:
        """Initialize warmup_started_at on first outbound send if not yet set."""
        workspace = await self.get_workspace(user_id, workspace_id)
        if workspace.warmup_started_at is None:
            workspace.warmup_started_at = started_at or datetime.now(UTC)
            await self._session.flush()
        return workspace.warmup_started_at

    async def get_quota_override(self, user_id: uuid.UUID) -> TenantQuotaOverride | None:
        """Fetch operator quota override / suspension record for a tenant if present."""
        return await self._session.get(TenantQuotaOverride, user_id)

    async def resolve_effective_plan_tier(
        self,
        user_id: uuid.UUID,
        *,
        now: datetime | None = None,
    ) -> tuple[PlanTier, datetime | None]:
        """Resolve effective PlanTier enforcing operator trial_expires_at_override expiry."""
        user = await self.get_user_by_id(user_id)
        if user is None:
            return PlanTier.FREE, None
        base_tier = PlanTier(user.plan_tier)
        quota_override = await self.get_quota_override(user_id)
        if quota_override is None or quota_override.trial_expires_at_override is None:
            return base_tier, None
        raw_exp = quota_override.trial_expires_at_override
        trial_exp = (
            raw_exp.replace(tzinfo=UTC) if raw_exp.tzinfo is None else raw_exp.astimezone(UTC)
        )
        current = now or datetime.now(UTC)
        if trial_exp > current:
            return base_tier, trial_exp

        # Operator trial expired: keep paid tier only if an active/trialing MoR subscription exists.
        active_sub = await self._session.scalar(
            select(BillingSubscription.id)
            .where(
                BillingSubscription.user_id == user_id,
                BillingSubscription.status.in_(
                    [SubscriptionStatus.ACTIVE.value, SubscriptionStatus.TRIALING.value]
                ),
            )
            .limit(1)
        )
        if active_sub is not None:
            return base_tier, trial_exp
        return PlanTier.FREE, trial_exp

    async def update_last_ip(self, user_id: uuid.UUID, ip_address: str | None) -> None:
        """Record latest verified client IP address for fraud heuristics."""
        if not ip_address or ip_address.strip().lower() in {"", "unknown"}:
            return
        user = await self.get_user_by_id(user_id)
        if user is None:
            return
        user.last_ip_address = ip_address.strip()[:64]
        await self._session.flush()


@dataclass(frozen=True, slots=True)
class DecryptedOAuthCredential:
    """In-memory decrypted OAuth credential bundle (never serialized to logs/responses)."""

    id: uuid.UUID
    user_id: uuid.UUID
    provider: OAuthProvider
    account_email: str
    access_token: str | None
    refresh_token: str
    scopes: list[str]
    token_expires_at: datetime | None


class OAuthCredentialRepository:
    """Stores and retrieves Fernet-encrypted OAuth credentials scoped by user_id."""

    def __init__(self, session: AsyncSession, cipher: TokenCipher) -> None:
        self._session = session
        self._cipher = cipher

    async def upsert_credential(
        self,
        *,
        user_id: uuid.UUID,
        provider: OAuthProvider,
        account_email: str,
        refresh_token: str,
        access_token: str | None = None,
        scopes: list[str] | None = None,
        token_expires_at: datetime | None = None,
    ) -> OAuthCredential:
        """Encrypt tokens at rest and insert or update the user's credential record."""
        normalized_email = account_email.strip().lower()
        stmt = select(OAuthCredential).where(
            OAuthCredential.user_id == user_id,
            OAuthCredential.provider == provider.value,
            OAuthCredential.account_email == normalized_email,
        )
        existing = await self._session.scalar(stmt)

        encrypted_refresh = self._cipher.encrypt(refresh_token)
        encrypted_access = self._cipher.encrypt(access_token) if access_token else None

        if existing is not None:
            existing.encrypted_refresh_token = encrypted_refresh
            existing.encrypted_access_token = encrypted_access
            existing.scopes = scopes or []
            existing.token_expires_at = token_expires_at
            existing.revoked_at = None
            await self._session.flush()
            return existing

        cred = OAuthCredential(
            user_id=user_id,
            provider=provider.value,
            account_email=normalized_email,
            encrypted_access_token=encrypted_access,
            encrypted_refresh_token=encrypted_refresh,
            scopes=scopes or [],
            token_expires_at=token_expires_at,
        )
        self._session.add(cred)
        await self._session.flush()
        return cred

    async def get_decrypted_refresh_token(
        self,
        *,
        user_id: uuid.UUID,
        provider: OAuthProvider,
        account_email: str | None = None,
    ) -> str | None:
        """Return decrypted refresh token for an active credential owned by user_id."""
        stmt = select(OAuthCredential).where(
            OAuthCredential.user_id == user_id,
            OAuthCredential.provider == provider.value,
            OAuthCredential.revoked_at.is_(None),
        )
        if account_email is not None:
            stmt = stmt.where(OAuthCredential.account_email == account_email.strip().lower())

        cred = await self._session.scalar(stmt)
        if cred is None:
            return None
        return self._cipher.decrypt(cred.encrypted_refresh_token)

    async def get_active_credential(
        self,
        *,
        user_id: uuid.UUID,
        provider: OAuthProvider,
        account_email: str | None = None,
    ) -> DecryptedOAuthCredential | None:
        """Return decrypted active OAuth credential scoped strictly to user_id."""
        stmt = (
            select(OAuthCredential)
            .where(
                OAuthCredential.user_id == user_id,
                OAuthCredential.provider == provider.value,
                OAuthCredential.revoked_at.is_(None),
            )
            .order_by(OAuthCredential.updated_at.desc())
        )
        if account_email is not None:
            stmt = stmt.where(OAuthCredential.account_email == account_email.strip().lower())

        cred = await self._session.scalar(stmt)
        if cred is None:
            return None

        return DecryptedOAuthCredential(
            id=cred.id,
            user_id=cred.user_id,
            provider=OAuthProvider(cred.provider),
            account_email=cred.account_email,
            access_token=(
                self._cipher.decrypt(cred.encrypted_access_token)
                if cred.encrypted_access_token
                else None
            ),
            refresh_token=self._cipher.decrypt(cred.encrypted_refresh_token),
            scopes=list(cred.scopes or []),
            token_expires_at=cred.token_expires_at,
        )

    async def update_access_token(
        self,
        *,
        user_id: uuid.UUID,
        provider: OAuthProvider,
        account_email: str,
        access_token: str,
        token_expires_at: datetime | None,
    ) -> bool:
        """Encrypt and persist a refreshed OAuth2 access token."""
        stmt = select(OAuthCredential).where(
            OAuthCredential.user_id == user_id,
            OAuthCredential.provider == provider.value,
            OAuthCredential.account_email == account_email.strip().lower(),
            OAuthCredential.revoked_at.is_(None),
        )
        cred = await self._session.scalar(stmt)
        if cred is None:
            return False
        cred.encrypted_access_token = self._cipher.encrypt(access_token)
        cred.token_expires_at = token_expires_at
        await self._session.flush()
        return True

    async def revoke_credential(
        self,
        *,
        user_id: uuid.UUID,
        provider: OAuthProvider,
        account_email: str | None = None,
    ) -> bool:
        """Soft-revoke matching active credentials owned by user_id."""
        stmt = select(OAuthCredential).where(
            OAuthCredential.user_id == user_id,
            OAuthCredential.provider == provider.value,
            OAuthCredential.revoked_at.is_(None),
        )
        if account_email is not None:
            stmt = stmt.where(OAuthCredential.account_email == account_email.strip().lower())
        creds = list((await self._session.scalars(stmt)).all())
        if not creds:
            return False
        now = datetime.now(UTC)
        for cred in creds:
            cred.revoked_at = now
        await self._session.flush()
        return True


class UserRuleRepository:
    """Enforces 'Rules That Replace' slot-overwrite semantics per workspace."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def _assert_workspace_owner(
        self, user_id: uuid.UUID, workspace_id: uuid.UUID
    ) -> Workspace:
        stmt = select(Workspace).where(
            Workspace.id == workspace_id,
            Workspace.user_id == user_id,
        )
        workspace = await self._session.scalar(stmt)
        if workspace is None:
            raise TenantAccessError("Workspace not found for authenticated user.")
        return workspace

    async def upsert_rule(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        category: RuleCategory,
        rule_value: str,
    ) -> UserRule:
        """Overwrite an existing rule category slot in-place or create it if absent."""
        await self._assert_workspace_owner(user_id, workspace_id)

        stmt = select(UserRule).where(
            UserRule.user_id == user_id,
            UserRule.workspace_id == workspace_id,
            UserRule.category == category.value,
        )
        existing = await self._session.scalar(stmt)
        if existing is not None:
            existing.rule_value = rule_value
            await self._session.flush()
            return existing

        rule = UserRule(
            user_id=user_id,
            workspace_id=workspace_id,
            category=category.value,
            rule_value=rule_value,
        )
        self._session.add(rule)
        await self._session.flush()
        return rule

    async def get_rules(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
    ) -> dict[RuleCategory, str]:
        """Return all active rule slots for a tenant workspace."""
        stmt = select(UserRule).where(
            UserRule.user_id == user_id,
            UserRule.workspace_id == workspace_id,
        )
        rows = (await self._session.scalars(stmt)).all()
        return {RuleCategory(row.category): row.rule_value for row in rows}

    async def delete_rule(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        category: RuleCategory,
    ) -> bool:
        """Delete a single rule slot scoped to user_id and workspace_id."""
        stmt = delete(UserRule).where(
            UserRule.user_id == user_id,
            UserRule.workspace_id == workspace_id,
            UserRule.category == category.value,
        )
        result = await self._session.execute(stmt)
        await self._session.flush()
        if isinstance(result, CursorResult):
            return (result.rowcount or 0) > 0
        return False


class EmailTypeRepository:
    """Manages reusable custom outreach playbooks scoped by workspace plus system defaults."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def _assert_workspace_owner(
        self, user_id: uuid.UUID, workspace_id: uuid.UUID
    ) -> Workspace:
        stmt = select(Workspace).where(
            Workspace.id == workspace_id,
            Workspace.user_id == user_id,
        )
        workspace = await self._session.scalar(stmt)
        if workspace is None:
            raise TenantAccessError("Workspace not found for authenticated user.")
        return workspace

    async def ensure_system_playbooks(self) -> list[EmailType]:
        """Idempotently seed built-in system playbooks into email_types (workspace_id=NULL)."""
        rows: list[EmailType] = []
        for slug, cfg in DEFAULT_EMAIL_PLAYBOOKS.items():
            stmt = select(EmailType).where(
                EmailType.workspace_id.is_(None),
                EmailType.slug == slug,
            )
            existing = await self._session.scalar(stmt)
            payload = cfg.model_dump(mode="json")
            if existing is not None:
                rows.append(existing)
                continue
            row = EmailType(
                workspace_id=None,
                slug=cfg.slug,
                name=cfg.name,
                config_json=payload,
                is_system=True,
                is_active=True,
            )
            self._session.add(row)
            rows.append(row)
        await self._session.flush()
        return rows

    async def upsert_workspace_playbook(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        config: EmailTypeConfig,
        is_active: bool = True,
    ) -> EmailType:
        """Create or update a workspace-specific custom playbook."""
        await self._assert_workspace_owner(user_id, workspace_id)
        stmt = select(EmailType).where(
            EmailType.workspace_id == workspace_id,
            EmailType.slug == config.slug,
        )
        existing = await self._session.scalar(stmt)
        payload = config.model_dump(mode="json")
        if existing is not None:
            existing.name = config.name
            existing.config_json = payload
            existing.is_active = is_active
            await self._session.flush()
            return existing

        row = EmailType(
            workspace_id=workspace_id,
            slug=config.slug,
            name=config.name,
            config_json=payload,
            is_system=False,
            is_active=is_active,
        )
        self._session.add(row)
        await self._session.flush()
        return row

    async def get_playbook(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        slug: str,
    ) -> EmailTypeConfig:
        """Load workspace playbook by slug, falling back to system DB or built-in defaults."""
        await self._assert_workspace_owner(user_id, workspace_id)
        cleaned_slug = slug.strip().lower()
        ws_stmt = select(EmailType).where(
            EmailType.workspace_id == workspace_id,
            EmailType.slug == cleaned_slug,
            EmailType.is_active.is_(True),
        )
        row = await self._session.scalar(ws_stmt)
        if row is None:
            sys_stmt = select(EmailType).where(
                EmailType.workspace_id.is_(None),
                EmailType.slug == cleaned_slug,
                EmailType.is_active.is_(True),
            )
            row = await self._session.scalar(sys_stmt)
        if row is not None and isinstance(row.config_json, dict) and row.config_json:
            return EmailTypeConfig.model_validate(row.config_json)
        return resolve_default_playbook(cleaned_slug)

    async def list_playbooks(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
    ) -> list[EmailTypeConfig]:
        """List all active playbooks available to a workspace (workspace overrides system)."""
        await self._assert_workspace_owner(user_id, workspace_id)
        merged: dict[str, EmailTypeConfig] = dict(DEFAULT_EMAIL_PLAYBOOKS)

        sys_stmt = (
            select(EmailType)
            .where(
                EmailType.workspace_id.is_(None),
                EmailType.is_active.is_(True),
            )
            .order_by(EmailType.created_at.asc(), EmailType.slug.asc())
        )
        for row in (await self._session.scalars(sys_stmt)).all():
            if isinstance(row.config_json, dict) and row.config_json:
                cfg = EmailTypeConfig.model_validate(row.config_json)
                merged[cfg.slug] = cfg

        ws_stmt = (
            select(EmailType)
            .where(
                EmailType.workspace_id == workspace_id,
                EmailType.is_active.is_(True),
            )
            .order_by(EmailType.created_at.asc(), EmailType.slug.asc())
        )
        for row in (await self._session.scalars(ws_stmt)).all():
            if isinstance(row.config_json, dict) and row.config_json:
                cfg = EmailTypeConfig.model_validate(row.config_json)
                merged[cfg.slug] = cfg

        return list(merged.values())

    async def deactivate_workspace_playbook(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        slug: str,
    ) -> bool:
        """Deactivate a workspace-specific custom playbook (system playbooks remain intact)."""
        await self._assert_workspace_owner(user_id, workspace_id)
        cleaned = slug.strip().lower()
        stmt = select(EmailType).where(
            EmailType.workspace_id == workspace_id,
            EmailType.slug == cleaned,
            EmailType.is_system.is_(False),
            EmailType.is_active.is_(True),
        )
        row = await self._session.scalar(stmt)
        if row is None:
            return False
        row.is_active = False
        await self._session.flush()
        return True


class SharedStartupRepository:
    """Manages global shared startup/contact cache and 14-day founder saturation caps."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def upsert_startup(
        self,
        *,
        domain: str,
        company_name: str,
        website_url: str,
        description: str | None = None,
        funding_summary: str | None = None,
        funding_stage: str | None = None,
        employee_band: EmployeeBand | None = None,
        required_seniority: SeniorityLevel | None = None,
        min_years_experience: float | None = None,
        target_roles: list[str] | None = None,
        remote_ok: bool | None = None,
        signal_source: str | None = None,
        signal_url: str | None = None,
        raw_metadata: dict[str, Any] | None = None,
        summary_embedding: list[float] | None = None,
    ) -> SharedStartup:
        """Insert or refresh a shared startup keyed by normalized domain."""
        normalized_domain = domain.strip().lower()
        stmt = select(SharedStartup).where(SharedStartup.domain == normalized_domain)
        existing = await self._session.scalar(stmt)
        now = datetime.now(UTC)

        if existing is not None:
            existing.company_name = company_name
            existing.website_url = website_url
            if description is not None:
                existing.description = description
            if funding_summary is not None:
                existing.funding_summary = funding_summary
            if funding_stage is not None:
                existing.funding_stage = funding_stage
            if employee_band is not None:
                existing.employee_band = employee_band.value
            if required_seniority is not None:
                existing.required_seniority = required_seniority.value
            if min_years_experience is not None:
                existing.min_years_experience = min_years_experience
            if target_roles is not None and target_roles:
                existing.target_roles = list(dict.fromkeys(target_roles))
            if remote_ok is not None:
                existing.remote_ok = remote_ok
            if signal_source is not None:
                existing.signal_source = signal_source
            if signal_url is not None:
                existing.signal_url = signal_url
            if raw_metadata is not None:
                existing.raw_metadata = {**existing.raw_metadata, **raw_metadata}
            if summary_embedding is not None:
                existing.summary_embedding = summary_embedding
            existing.last_enriched_at = now
            await self._session.flush()
            return existing

        startup = SharedStartup(
            domain=normalized_domain,
            company_name=company_name,
            website_url=website_url,
            description=description,
            funding_summary=funding_summary,
            funding_stage=funding_stage,
            employee_band=employee_band.value if employee_band else None,
            required_seniority=required_seniority.value if required_seniority else None,
            min_years_experience=min_years_experience,
            target_roles=list(dict.fromkeys(target_roles)) if target_roles else [],
            remote_ok=remote_ok,
            signal_source=signal_source,
            signal_url=signal_url,
            raw_metadata=raw_metadata or {},
            summary_embedding=summary_embedding,
            last_enriched_at=now,
        )
        self._session.add(startup)
        await self._session.flush()
        return startup

    async def get_startup_by_domain(self, domain: str) -> SharedStartup | None:
        """Fetch a shared startup by normalized domain."""
        stmt = (
            select(SharedStartup)
            .options(selectinload(SharedStartup.contacts))
            .where(SharedStartup.domain == domain.strip().lower())
        )
        return await self._session.scalar(stmt)

    async def get_startup_by_id(self, startup_id: uuid.UUID) -> SharedStartup | None:
        """Fetch a shared startup by primary key with contacts eager-loaded."""
        stmt = (
            select(SharedStartup)
            .options(selectinload(SharedStartup.contacts))
            .where(SharedStartup.id == startup_id)
        )
        return await self._session.scalar(stmt)

    async def list_startups_for_matching(
        self,
        *,
        limit: int = 200,
        query_embedding: list[float] | None = None,
    ) -> list[SharedStartup]:
        """Return candidate shared startups (using pgvector ordering on PostgreSQL)."""
        bounded = max(1, min(limit, 1000))
        stmt = select(SharedStartup).options(selectinload(SharedStartup.contacts))
        bind = self._session.get_bind()
        is_postgres = bind is not None and bind.dialect.name == "postgresql"
        if query_embedding is not None and is_postgres:
            stmt = stmt.order_by(
                SharedStartup.summary_embedding.is_(None).asc(),
                SharedStartup.summary_embedding.cosine_distance(query_embedding).asc(),
                SharedStartup.last_enriched_at.desc(),
            ).limit(bounded)
        else:
            stmt = stmt.order_by(
                SharedStartup.last_enriched_at.desc(),
                SharedStartup.created_at.desc(),
            ).limit(bounded)
        return list((await self._session.scalars(stmt)).all())

    async def list_recent_for_digest(self, *, limit: int = 20) -> list[SharedStartup]:
        """Return recently enriched startups with verified contacts for the daily public digest."""
        bounded = max(1, min(limit, 50))
        stmt = (
            select(SharedStartup)
            .options(selectinload(SharedStartup.contacts))
            .order_by(SharedStartup.last_enriched_at.desc(), SharedStartup.created_at.desc())
            .limit(bounded)
        )
        return list((await self._session.scalars(stmt)).all())

    async def upsert_contact(
        self,
        *,
        startup_id: uuid.UUID,
        full_name: str,
        contact_email: str,
        email_source: str,
        role_title: str | None = None,
        verification_status: VerificationStatus = VerificationStatus.VERIFIED,
        linkedin_url: str | None = None,
        x_handle: str | None = None,
    ) -> SharedContact:
        """Store or refresh a verified contact with mandatory source transparency URL."""
        normalized_email = contact_email.strip().lower()
        stmt = select(SharedContact).where(SharedContact.contact_email == normalized_email)
        existing = await self._session.scalar(stmt)
        now = datetime.now(UTC)

        if existing is not None:
            existing.startup_id = startup_id
            existing.full_name = full_name
            if role_title is not None:
                existing.role_title = role_title
            existing.email_source = email_source
            if existing.is_bounced:
                # Never revive a globally bounced contact email.
                existing.verification_status = VerificationStatus.INVALID.value
            else:
                existing.verification_status = verification_status.value
            if linkedin_url is not None:
                existing.linkedin_url = linkedin_url
            if x_handle is not None:
                existing.x_handle = x_handle
            existing.last_verified_at = now
            await self._session.flush()
            return existing

        contact = SharedContact(
            startup_id=startup_id,
            full_name=full_name,
            role_title=role_title,
            contact_email=normalized_email,
            email_source=email_source,
            verification_status=verification_status.value,
            linkedin_url=linkedin_url,
            x_handle=x_handle,
            last_verified_at=now,
        )
        self._session.add(contact)
        await self._session.flush()
        return contact

    async def get_valid_contacts_for_startup(self, startup_id: uuid.UUID) -> list[SharedContact]:
        """Return non-bounced, VERIFIED contacts cached for a startup."""
        stmt = (
            select(SharedContact)
            .where(
                SharedContact.startup_id == startup_id,
                SharedContact.is_bounced.is_(False),
                SharedContact.verification_status == VerificationStatus.VERIFIED.value,
            )
            .order_by(SharedContact.last_verified_at.desc(), SharedContact.created_at.desc())
        )
        return list((await self._session.scalars(stmt)).all())

    async def is_email_bounced(self, contact_email: str) -> bool:
        """Return True if contact_email is globally flagged as bounced or INVALID."""
        normalized_email = contact_email.strip().lower()
        stmt = select(SharedContact).where(SharedContact.contact_email == normalized_email)
        contact = await self._session.scalar(stmt)
        if contact is None:
            return False
        return bool(
            contact.is_bounced or contact.verification_status == VerificationStatus.INVALID.value
        )

    async def mark_contact_bounced(self, contact_email: str) -> bool:
        """Globally mark a bounced contact email invalid across all tenants."""
        normalized_email = contact_email.strip().lower()
        stmt = select(SharedContact).where(SharedContact.contact_email == normalized_email)
        contact = await self._session.scalar(stmt)
        if contact is None:
            return False
        contact.is_bounced = True
        contact.verification_status = VerificationStatus.INVALID.value
        await self._session.flush()
        return True

    async def count_recent_founder_matches(
        self,
        contact_email: str,
        *,
        window_days: int = 14,
        now: datetime | None = None,
    ) -> int:
        """Count distinct users matched to this founder within the sliding window."""
        anchor = now or datetime.now(UTC)
        cutoff = anchor - timedelta(days=window_days)
        stmt = select(func.count(func.distinct(FounderSaturationLog.user_id))).where(
            FounderSaturationLog.contact_email == contact_email.strip().lower(),
            FounderSaturationLog.matched_at >= cutoff,
        )
        count = await self._session.scalar(stmt)
        return int(count or 0)

    async def record_founder_match(
        self,
        *,
        contact_id: uuid.UUID,
        contact_email: str,
        user_id: uuid.UUID,
        lead_id: uuid.UUID,
        matched_at: datetime | None = None,
    ) -> FounderSaturationLog:
        """Record a founder match in the anti-saturation log."""
        entry = FounderSaturationLog(
            contact_id=contact_id,
            contact_email=contact_email.strip().lower(),
            user_id=user_id,
            lead_id=lead_id,
            matched_at=matched_at or datetime.now(UTC),
        )
        self._session.add(entry)
        await self._session.flush()
        return entry

    async def try_reserve_founder_match(
        self,
        *,
        contact_id: uuid.UUID,
        contact_email: str,
        user_id: uuid.UUID,
        lead_id: uuid.UUID,
        max_matches: int = 3,
        window_days: int = 14,
        matched_at: datetime | None = None,
    ) -> tuple[bool, FounderSaturationLog | None]:
        """Atomically reserve a founder saturation slot if below the 14-day cap."""
        normalized_email = contact_email.strip().lower()
        bind = self._session.get_bind()
        if bind is not None and bind.dialect.name == "postgresql":
            await self._session.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:email))"),
                {"email": normalized_email},
            )
        existing_stmt = select(FounderSaturationLog).where(
            FounderSaturationLog.contact_id == contact_id,
            FounderSaturationLog.user_id == user_id,
        )
        existing = await self._session.scalar(existing_stmt)
        if existing is not None:
            return True, existing

        anchor = matched_at or datetime.now(UTC)
        recent_count = await self.count_recent_founder_matches(
            normalized_email,
            window_days=window_days,
            now=anchor,
        )
        if recent_count >= max_matches:
            return False, None

        entry = await self.record_founder_match(
            contact_id=contact_id,
            contact_email=normalized_email,
            user_id=user_id,
            lead_id=lead_id,
            matched_at=anchor,
        )
        return True, entry


class ApplicationLedgerRepository:
    """Layer 3 deterministic Application & Outreach Ledger scoped by user_id & workspace_id."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create_lead(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        startup_id: uuid.UUID,
        contact_id: uuid.UUID | None = None,
        match_score: float = 0.0,
        match_reason: str = "",
        status: LeadStatus = LeadStatus.DRAFT_READY,
        retry_until: datetime | None = None,
        langgraph_thread_id: str | None = None,
    ) -> Lead:
        """Create a tenant-scoped startup lead."""
        lead = Lead(
            user_id=user_id,
            workspace_id=workspace_id,
            startup_id=startup_id,
            contact_id=contact_id,
            match_score=match_score,
            match_reason=match_reason,
            status=status.value,
            retry_until=retry_until,
            langgraph_thread_id=langgraph_thread_id,
        )
        self._session.add(lead)
        await self._session.flush()
        return lead

    async def get_lead(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        lead_id: uuid.UUID,
    ) -> Lead | None:
        """Fetch a lead strictly scoped to user_id and workspace_id."""
        stmt = select(Lead).where(
            Lead.id == lead_id,
            Lead.user_id == user_id,
            Lead.workspace_id == workspace_id,
        )
        return await self._session.scalar(stmt)

    async def get_lead_with_context(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        lead_id: uuid.UUID,
    ) -> tuple[Lead, SharedStartup, SharedContact | None, SharedContact | None]:
        """Load lead, startup, primary contact, and optional verified company fallback contact."""
        stmt = (
            select(Lead, SharedStartup)
            .join(SharedStartup, Lead.startup_id == SharedStartup.id)
            .options(selectinload(SharedStartup.contacts))
            .where(
                Lead.id == lead_id,
                Lead.user_id == user_id,
                Lead.workspace_id == workspace_id,
            )
        )
        row = (await self._session.execute(stmt)).first()
        if row is None:
            raise TenantAccessError("Lead not found for authenticated user/workspace.")

        lead: Lead = row[0]
        startup: SharedStartup = row[1]

        primary_contact: SharedContact | None = None
        company_contact: SharedContact | None = None

        valid_contacts = [
            c
            for c in startup.contacts
            if not c.is_bounced and c.verification_status == VerificationStatus.VERIFIED.value
        ]
        if lead.contact_id is not None:
            for c in valid_contacts:
                if c.id == lead.contact_id:
                    primary_contact = c
                    break
        if primary_contact is None and valid_contacts:
            non_generic = [
                c for c in valid_contacts if not is_generic_company_email(c.contact_email)
            ]
            primary_contact = non_generic[0] if non_generic else valid_contacts[0]

        for c in valid_contacts:
            if primary_contact is not None and c.id == primary_contact.id:
                continue
            if is_generic_company_email(c.contact_email):
                company_contact = c
                break

        return lead, startup, primary_contact, company_contact

    async def has_existing_outreach(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        startup_id: uuid.UUID,
        contact_email: str | None = None,
    ) -> bool:
        """Check Layer 3 Ledger to guarantee zero duplicate outreach to the same startup."""
        thread_stmt = select(EmailThread.id).where(
            EmailThread.user_id == user_id,
            EmailThread.workspace_id == workspace_id,
            EmailThread.startup_id == startup_id,
            EmailThread.status != EmailThreadStatus.BOUNCED.value,
        )
        if await self._session.scalar(thread_stmt) is not None:
            return True

        sent_lead_stmt = select(Lead.id).where(
            Lead.user_id == user_id,
            Lead.workspace_id == workspace_id,
            Lead.startup_id == startup_id,
            Lead.status == LeadStatus.SENT.value,
        )
        if await self._session.scalar(sent_lead_stmt) is not None:
            return True

        if contact_email and contact_email.strip():
            normalized_email = contact_email.strip().lower()
            sent_email_stmt = select(SentEmail.id).where(
                SentEmail.user_id == user_id,
                SentEmail.workspace_id == workspace_id,
                SentEmail.recipient_email == normalized_email,
            )
            if await self._session.scalar(sent_email_stmt) is not None:
                return True

        return False

    async def update_lead_status(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        lead_id: uuid.UUID,
        status: LeadStatus,
        langgraph_thread_id: str | None = None,
    ) -> Lead:
        """Update Lead status (and optional thread ID) scoped strictly to tenant workspace."""
        lead = await self.get_lead(user_id=user_id, workspace_id=workspace_id, lead_id=lead_id)
        if lead is None:
            raise TenantAccessError("Lead not found for authenticated user/workspace.")
        lead.status = status.value
        if langgraph_thread_id is not None:
            lead.langgraph_thread_id = langgraph_thread_id
        await self._session.flush()
        return lead

    async def list_workspace_startup_ids(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
    ) -> set[uuid.UUID]:
        """Return startup IDs already matched or skipped inside this workspace."""
        stmt = select(Lead.startup_id).where(
            Lead.user_id == user_id,
            Lead.workspace_id == workspace_id,
        )
        rows = (await self._session.scalars(stmt)).all()
        return set(rows)

    async def count_leads_created_since(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        since: datetime,
        statuses: tuple[LeadStatus, ...] | None = None,
    ) -> int:
        """Count leads created for this workspace since `since` (for daily_cap enforcement)."""
        stmt = select(func.count(Lead.id)).where(
            Lead.user_id == user_id,
            Lead.workspace_id == workspace_id,
            Lead.created_at >= since,
        )
        if statuses:
            stmt = stmt.where(Lead.status.in_([s.value for s in statuses]))
        count = await self._session.scalar(stmt)
        return int(count or 0)

    async def list_retrying_leads(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        limit: int = 100,
    ) -> list[tuple[Lead, SharedStartup]]:
        """List workspace leads currently waiting in the 7-day RETRYING_CONTACT queue."""
        stmt = (
            select(Lead, SharedStartup)
            .join(SharedStartup, Lead.startup_id == SharedStartup.id)
            .options(selectinload(SharedStartup.contacts))
            .where(
                Lead.user_id == user_id,
                Lead.workspace_id == workspace_id,
                Lead.status == LeadStatus.RETRYING_CONTACT.value,
            )
            .order_by(Lead.match_score.desc(), Lead.created_at.asc())
            .limit(max(1, min(limit, 500)))
        )
        rows = (await self._session.execute(stmt)).all()
        return [(row[0], row[1]) for row in rows]

    async def promote_retrying_lead(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        lead_id: uuid.UUID,
        contact_id: uuid.UUID,
        match_score: float | None = None,
        match_reason: str | None = None,
    ) -> Lead:
        """Promote a RETRYING_CONTACT lead to DRAFT_READY once a verified contact is found."""
        lead = await self.get_lead(user_id=user_id, workspace_id=workspace_id, lead_id=lead_id)
        if lead is None:
            raise TenantAccessError("Lead not found for authenticated user/workspace.")
        lead.contact_id = contact_id
        lead.status = LeadStatus.DRAFT_READY.value
        lead.retry_until = None
        if not lead.langgraph_thread_id:
            lead.langgraph_thread_id = f"lead_{lead.id}"
        if match_score is not None:
            lead.match_score = match_score
        if match_reason is not None:
            lead.match_reason = match_reason
        await self._session.flush()
        return lead

    async def expire_retrying_lead(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        lead_id: uuid.UUID,
    ) -> Lead:
        """Expire a 7-day RETRYING_CONTACT lead to SKIPPED when no verified email is found."""
        lead = await self.get_lead(user_id=user_id, workspace_id=workspace_id, lead_id=lead_id)
        if lead is None:
            raise TenantAccessError("Lead not found for authenticated user/workspace.")
        lead.status = LeadStatus.SKIPPED.value
        await self._session.flush()
        return lead

    async def record_sent_email(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        lead_id: uuid.UUID,
        startup_id: uuid.UUID,
        contact_email: str,
        gmail_thread_id: str,
        gmail_message_id: str,
        rfc_message_id_header: str,
        subject: str,
        plain_body: str,
        proof_points_used: list[str],
        next_followup_at: datetime | None = None,
        has_resume_attachment: bool = False,
        email_type_slug: str | None = None,
        sent_at: datetime | None = None,
    ) -> tuple[EmailThread, SentEmail]:
        """Create or update an EmailThread and append an immutable SentEmail ledger entry."""
        lead = await self.get_lead(user_id=user_id, workspace_id=workspace_id, lead_id=lead_id)
        if lead is None:
            raise TenantAccessError("Lead not found for authenticated user/workspace.")

        now = sent_at or datetime.now(UTC)
        thread_stmt = select(EmailThread).where(
            EmailThread.lead_id == lead_id,
            EmailThread.user_id == user_id,
            EmailThread.workspace_id == workspace_id,
        )
        thread = await self._session.scalar(thread_stmt)

        normalized_contact_email = contact_email.strip().lower()
        normalized_slug = (
            email_type_slug.strip().lower()[:64]
            if email_type_slug and email_type_slug.strip()
            else None
        )
        if thread is None:
            thread = EmailThread(
                user_id=user_id,
                workspace_id=workspace_id,
                lead_id=lead_id,
                startup_id=startup_id,
                contact_email=normalized_contact_email,
                gmail_thread_id=gmail_thread_id,
                last_message_id_header=rfc_message_id_header,
                last_checked_msg_id=gmail_message_id,
                email_type_slug=normalized_slug,
                subject=subject,
                proof_points_used=list(proof_points_used),
                followup_step=0,
                next_followup_at=next_followup_at,
                status=EmailThreadStatus.ACTIVE.value,
            )
            self._session.add(thread)
            await self._session.flush()
            sequence_step = 0
        elif (
            thread.status == EmailThreadStatus.BOUNCED.value
            and thread.contact_email != normalized_contact_email
        ):
            # Bounce recovery onto a verified secondary/co-founder contact.
            sequence_step = 0
            thread.contact_email = normalized_contact_email
            thread.gmail_thread_id = gmail_thread_id
            thread.last_message_id_header = rfc_message_id_header
            thread.last_checked_msg_id = gmail_message_id
            if normalized_slug is not None:
                thread.email_type_slug = normalized_slug
            thread.subject = subject
            thread.proof_points_used = list(proof_points_used)
            thread.followup_step = 0
            thread.next_followup_at = next_followup_at
            thread.ooo_return_date = None
            thread.status = EmailThreadStatus.ACTIVE.value
        else:
            sequence_step = thread.followup_step + 1
            thread.followup_step = sequence_step
            thread.last_message_id_header = rfc_message_id_header
            thread.last_checked_msg_id = gmail_message_id
            thread.next_followup_at = next_followup_at
            if thread.email_type_slug is None and normalized_slug is not None:
                thread.email_type_slug = normalized_slug
            combined_proofs = list(dict.fromkeys([*thread.proof_points_used, *proof_points_used]))
            thread.proof_points_used = combined_proofs

        lead.status = LeadStatus.SENT.value
        sent_email = SentEmail(
            user_id=user_id,
            workspace_id=workspace_id,
            thread_id=thread.id,
            gmail_message_id=gmail_message_id,
            rfc_message_id_header=rfc_message_id_header,
            recipient_email=contact_email.strip().lower(),
            email_type_slug=normalized_slug or thread.email_type_slug,
            subject=subject,
            plain_body=plain_body,
            proof_points_used=list(proof_points_used),
            sequence_step=sequence_step,
            has_resume_attachment=has_resume_attachment,
            sent_at=now,
        )
        self._session.add(sent_email)
        await self._session.flush()
        return thread, sent_email

    async def count_sent_emails_between(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        start_at: datetime,
        end_at: datetime,
    ) -> int:
        """Count SentEmail rows for a workspace within [start_at, end_at) for warm-up limits."""
        stmt = select(func.count(SentEmail.id)).where(
            SentEmail.user_id == user_id,
            SentEmail.workspace_id == workspace_id,
            SentEmail.sent_at >= start_at,
            SentEmail.sent_at < end_at,
        )
        count = await self._session.scalar(stmt)
        return int(count or 0)

    async def list_due_followup_threads(
        self,
        *,
        now: datetime | None = None,
        limit: int = 100,
        mode: WorkspaceMode | None = None,
    ) -> list[tuple[EmailThread, SharedStartup, Workspace, User]]:
        """Return ACTIVE or OOO-resumable threads due for Day +3/+7/+12 follow-up (step < 3)."""
        anchor = now or datetime.now(UTC)
        stmt = (
            select(EmailThread, SharedStartup, Workspace, User)
            .join(SharedStartup, EmailThread.startup_id == SharedStartup.id)
            .join(Workspace, EmailThread.workspace_id == Workspace.id)
            .join(User, EmailThread.user_id == User.id)
            .where(
                EmailThread.status.in_(
                    [EmailThreadStatus.ACTIVE.value, EmailThreadStatus.OOO_PAUSED.value]
                ),
                EmailThread.followup_step < 3,
                EmailThread.next_followup_at.is_not(None),
                EmailThread.next_followup_at <= anchor,
                User.is_active.is_(True),
            )
        )
        if mode is not None:
            stmt = stmt.where(Workspace.mode == mode.value)
        stmt = stmt.order_by(EmailThread.next_followup_at.asc()).limit(max(1, min(limit, 500)))
        rows = (await self._session.execute(stmt)).all()
        return [(row[0], row[1], row[2], row[3]) for row in rows]

    async def list_monitored_threads(
        self,
        *,
        limit: int = 200,
        mode: WorkspaceMode | None = None,
    ) -> list[tuple[EmailThread, Lead, SharedStartup, Workspace, User]]:
        """List ACTIVE and OOO_PAUSED threads monitored by the 4-case Gmail Inbox Watcher."""
        stmt = (
            select(EmailThread, Lead, SharedStartup, Workspace, User)
            .join(Lead, EmailThread.lead_id == Lead.id)
            .join(SharedStartup, EmailThread.startup_id == SharedStartup.id)
            .join(Workspace, EmailThread.workspace_id == Workspace.id)
            .join(User, EmailThread.user_id == User.id)
            .options(
                selectinload(EmailThread.sent_emails),
                selectinload(SharedStartup.contacts),
            )
            .where(
                EmailThread.status.in_(
                    [EmailThreadStatus.ACTIVE.value, EmailThreadStatus.OOO_PAUSED.value]
                ),
                User.is_active.is_(True),
            )
        )
        if mode is not None:
            stmt = stmt.where(Workspace.mode == mode.value)
        stmt = stmt.order_by(EmailThread.updated_at.asc(), EmailThread.created_at.asc()).limit(
            max(1, min(limit, 500))
        )
        rows = (await self._session.execute(stmt)).all()
        return [(row[0], row[1], row[2], row[3], row[4]) for row in rows]

    async def _get_owned_thread(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        thread_id: uuid.UUID,
    ) -> EmailThread:
        stmt = select(EmailThread).where(
            EmailThread.id == thread_id,
            EmailThread.user_id == user_id,
            EmailThread.workspace_id == workspace_id,
        )
        thread = await self._session.scalar(stmt)
        if thread is None:
            raise TenantAccessError("Email thread not found for authenticated user/workspace.")
        return thread

    async def mark_thread_replied(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        thread_id: uuid.UUID,
        last_checked_msg_id: str | None = None,
    ) -> EmailThread:
        """Transition thread to REPLIED and clear pending follow-ups."""
        thread = await self._get_owned_thread(
            user_id=user_id, workspace_id=workspace_id, thread_id=thread_id
        )
        thread.status = EmailThreadStatus.REPLIED.value
        thread.next_followup_at = None
        if last_checked_msg_id:
            thread.last_checked_msg_id = last_checked_msg_id
        await self._session.flush()
        return thread

    async def mark_thread_user_handling(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        thread_id: uuid.UUID,
        last_checked_msg_id: str | None = None,
    ) -> EmailThread:
        """Transition thread to USER_HANDLING on manual reply and stop automated follow-ups."""
        thread = await self._get_owned_thread(
            user_id=user_id, workspace_id=workspace_id, thread_id=thread_id
        )
        thread.status = EmailThreadStatus.USER_HANDLING.value
        thread.next_followup_at = None
        if last_checked_msg_id:
            thread.last_checked_msg_id = last_checked_msg_id
        await self._session.flush()
        return thread

    async def mark_thread_ooo_paused(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        thread_id: uuid.UUID,
        return_date: datetime,
        next_followup_at: datetime,
        last_checked_msg_id: str | None = None,
    ) -> EmailThread:
        """Transition thread to OOO_PAUSED and reschedule follow-up to return_date + 1 day."""
        thread = await self._get_owned_thread(
            user_id=user_id, workspace_id=workspace_id, thread_id=thread_id
        )
        thread.status = EmailThreadStatus.OOO_PAUSED.value
        thread.ooo_return_date = return_date
        thread.next_followup_at = next_followup_at
        if last_checked_msg_id:
            thread.last_checked_msg_id = last_checked_msg_id
        await self._session.flush()
        return thread

    async def resume_ooo_thread(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        thread_id: uuid.UUID,
    ) -> EmailThread:
        """Transition an OOO_PAUSED thread back to ACTIVE once return_date + 1d has arrived."""
        thread = await self._get_owned_thread(
            user_id=user_id, workspace_id=workspace_id, thread_id=thread_id
        )
        if thread.status == EmailThreadStatus.OOO_PAUSED.value:
            thread.status = EmailThreadStatus.ACTIVE.value
            if thread.followup_step >= 3:
                thread.next_followup_at = None
            await self._session.flush()
        return thread

    async def mark_thread_bounced(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        thread_id: uuid.UUID,
        last_checked_msg_id: str | None = None,
    ) -> EmailThread:
        """Transition thread and linked lead to BOUNCED and clear pending follow-ups."""
        thread = await self._get_owned_thread(
            user_id=user_id, workspace_id=workspace_id, thread_id=thread_id
        )
        thread.status = EmailThreadStatus.BOUNCED.value
        thread.next_followup_at = None
        if last_checked_msg_id:
            thread.last_checked_msg_id = last_checked_msg_id
        lead = await self.get_lead(
            user_id=user_id,
            workspace_id=workspace_id,
            lead_id=thread.lead_id,
        )
        if lead is not None:
            lead.status = LeadStatus.BOUNCED.value
        await self._session.flush()
        return thread

    async def update_thread_last_checked(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        thread_id: uuid.UUID,
        last_checked_msg_id: str,
    ) -> EmailThread:
        """Persist the latest inspected Gmail message ID on a monitored thread."""
        thread = await self._get_owned_thread(
            user_id=user_id, workspace_id=workspace_id, thread_id=thread_id
        )
        thread.last_checked_msg_id = last_checked_msg_id
        await self._session.flush()
        return thread

    async def prepare_lead_for_bounce_recovery(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        lead_id: uuid.UUID,
        new_contact_id: uuid.UUID,
        new_langgraph_thread_id: str,
    ) -> Lead:
        """Switch a bounced Lead onto a verified secondary/co-founder contact for re-drafting."""
        lead = await self.get_lead(user_id=user_id, workspace_id=workspace_id, lead_id=lead_id)
        if lead is None:
            raise TenantAccessError("Lead not found for authenticated user/workspace.")
        lead.contact_id = new_contact_id
        lead.status = LeadStatus.DRAFT_READY.value
        lead.langgraph_thread_id = new_langgraph_thread_id
        await self._session.flush()
        return lead

    async def list_social_fallback_candidates(
        self,
        *,
        now: datetime | None = None,
        delay_days: int = 2,
        limit: int = 100,
        mode: WorkspaceMode | None = None,
    ) -> list[tuple[EmailThread, Lead, SharedStartup, Workspace, User]]:
        """List ACTIVE threads with >=1 follow-up sent and no reply after `delay_days`."""
        anchor = now or datetime.now(UTC)
        cutoff = anchor - timedelta(days=max(0, delay_days))
        stmt = (
            select(EmailThread, Lead, SharedStartup, Workspace, User)
            .join(Lead, EmailThread.lead_id == Lead.id)
            .join(SharedStartup, EmailThread.startup_id == SharedStartup.id)
            .join(Workspace, EmailThread.workspace_id == Workspace.id)
            .join(User, EmailThread.user_id == User.id)
            .options(
                selectinload(EmailThread.sent_emails),
                selectinload(SharedStartup.contacts),
            )
            .where(
                EmailThread.status == EmailThreadStatus.ACTIVE.value,
                EmailThread.followup_step >= 1,
                User.is_active.is_(True),
                EmailThread.sent_emails.any(
                    and_(
                        SentEmail.sequence_step == 1,
                        SentEmail.sent_at <= cutoff,
                        SentEmail.recipient_email == EmailThread.contact_email,
                    )
                ),
            )
        )
        if mode is not None:
            stmt = stmt.where(Workspace.mode == mode.value)
        stmt = stmt.order_by(EmailThread.updated_at.asc()).limit(max(1, min(limit, 500)))
        rows = (await self._session.execute(stmt)).all()
        return [(row[0], row[1], row[2], row[3], row[4]) for row in rows]

    async def get_thread_with_history(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        thread_id: uuid.UUID,
    ) -> tuple[EmailThread, SharedStartup, list[SentEmail]]:
        """Load an EmailThread, target startup, and chronological SentEmail history."""
        stmt = (
            select(EmailThread, SharedStartup)
            .join(SharedStartup, EmailThread.startup_id == SharedStartup.id)
            .options(selectinload(EmailThread.sent_emails))
            .where(
                EmailThread.id == thread_id,
                EmailThread.user_id == user_id,
                EmailThread.workspace_id == workspace_id,
            )
        )
        row = (await self._session.execute(stmt)).first()
        if row is None:
            raise TenantAccessError("Email thread not found for authenticated user/workspace.")
        thread: EmailThread = row[0]
        startup: SharedStartup = row[1]
        history = sorted(
            thread.sent_emails,
            key=lambda item: (item.sequence_step, item.sent_at),
        )
        return thread, startup, history

    async def get_thread_crm_detail(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        thread_id: uuid.UUID,
    ) -> ThreadDetailView:
        """Load full CRM thread details and chronological SentEmail records for tenant."""
        stmt = (
            select(EmailThread, SharedStartup, Lead, SharedContact)
            .join(SharedStartup, EmailThread.startup_id == SharedStartup.id)
            .join(Lead, EmailThread.lead_id == Lead.id)
            .outerjoin(SharedContact, Lead.contact_id == SharedContact.id)
            .options(selectinload(EmailThread.sent_emails))
            .where(
                EmailThread.id == thread_id,
                EmailThread.user_id == user_id,
                EmailThread.workspace_id == workspace_id,
            )
        )
        row = (await self._session.execute(stmt)).first()
        if row is None:
            raise TenantAccessError("Email thread not found for authenticated user/workspace.")

        thread: EmailThread = row[0]
        startup: SharedStartup = row[1]
        lead: Lead = row[2]
        contact: SharedContact | None = row[3]

        history = sorted(
            thread.sent_emails,
            key=lambda item: (item.sequence_step, item.sent_at),
        )
        sent_views = [
            SentEmailRecordView(
                id=str(item.id),
                sequence_step=item.sequence_step,
                recipient_email=item.recipient_email,
                email_type_slug=item.email_type_slug,
                subject=item.subject,
                plain_body=item.plain_body,
                proof_points_used=list(item.proof_points_used or []),
                has_resume_attachment=item.has_resume_attachment,
                sent_at=item.sent_at,
            )
            for item in history
        ]
        return ThreadDetailView(
            thread_id=str(thread.id),
            lead_id=str(thread.lead_id),
            startup_id=str(startup.id),
            company_name=startup.company_name,
            domain=startup.domain,
            website_url=startup.website_url,
            signal_source=startup.signal_source,
            signal_url=startup.signal_url,
            funding_summary=startup.funding_summary,
            contact_name=contact.full_name if contact else None,
            contact_role=contact.role_title if contact else None,
            contact_email=thread.contact_email,
            email_source=contact.email_source if contact else None,
            status=thread.status,
            email_type_slug=thread.email_type_slug,
            subject=thread.subject,
            followup_step=thread.followup_step,
            next_followup_at=thread.next_followup_at,
            ooo_return_date=thread.ooo_return_date,
            match_score=round(float(lead.match_score), 4),
            match_reason=lead.match_reason,
            proof_points_used=list(thread.proof_points_used or []),
            sent_emails=sent_views,
        )

    async def advance_thread_without_send(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        thread_id: uuid.UUID,
        next_followup_at: datetime | None,
    ) -> EmailThread:
        """Advance or clear a thread's follow-up schedule when the user skips a follow-up step."""
        stmt = select(EmailThread).where(
            EmailThread.id == thread_id,
            EmailThread.user_id == user_id,
            EmailThread.workspace_id == workspace_id,
        )
        thread = await self._session.scalar(stmt)
        if thread is None:
            raise TenantAccessError("Email thread not found for authenticated user/workspace.")
        if thread.followup_step < 3:
            thread.followup_step += 1
        thread.next_followup_at = next_followup_at
        if thread.followup_step >= 3 and next_followup_at is None:
            thread.status = EmailThreadStatus.COMPLETED.value
        await self._session.flush()
        return thread

    async def mark_thread_completed(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        thread_id: uuid.UUID,
    ) -> EmailThread:
        """Transition a thread to COMPLETED and clear any pending follow-up schedule."""
        stmt = select(EmailThread).where(
            EmailThread.id == thread_id,
            EmailThread.user_id == user_id,
            EmailThread.workspace_id == workspace_id,
        )
        thread = await self._session.scalar(stmt)
        if thread is None:
            raise TenantAccessError("Email thread not found for authenticated user/workspace.")
        thread.status = EmailThreadStatus.COMPLETED.value
        thread.next_followup_at = None
        await self._session.flush()
        return thread

    async def query_applications(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        company: str | None = None,
        status: EmailThreadStatus | None = None,
        days_back: int | None = None,
        limit: int = 20,
    ) -> list[tuple[EmailThread, SharedStartup]]:
        """Deterministic SQL query over Layer 3 applications scoped strictly to tenant."""
        stmt = (
            select(EmailThread, SharedStartup)
            .join(SharedStartup, EmailThread.startup_id == SharedStartup.id)
            .where(
                EmailThread.user_id == user_id,
                EmailThread.workspace_id == workspace_id,
            )
        )
        if company and company.strip():
            escaped = (
                company.strip()
                .lower()
                .replace("\\", "\\\\")
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            pattern = f"%{escaped}%"
            stmt = stmt.where(
                or_(
                    func.lower(SharedStartup.company_name).like(pattern, escape="\\"),
                    func.lower(SharedStartup.domain).like(pattern, escape="\\"),
                )
            )
        if status is not None:
            stmt = stmt.where(EmailThread.status == status.value)
        if days_back is not None:
            cutoff = datetime.now(UTC) - timedelta(days=days_back)
            stmt = stmt.where(
                or_(
                    EmailThread.sent_emails.any(SentEmail.sent_at >= cutoff),
                    and_(
                        ~EmailThread.sent_emails.any(),
                        EmailThread.created_at >= cutoff,
                    ),
                )
            )

        stmt = stmt.order_by(EmailThread.created_at.desc()).limit(limit)
        rows = (await self._session.execute(stmt)).all()
        return [(row[0], row[1]) for row in rows]

    async def list_active_workspace_models(
        self,
        *,
        limit: int = 500,
        offset: int = 0,
    ) -> list[Workspace]:
        """List active Workspace ORM rows for scheduled workers (morning drop, retries)."""
        stmt = (
            select(Workspace)
            .join(User, Workspace.user_id == User.id)
            .where(User.is_active.is_(True))
            .order_by(Workspace.created_at.asc(), Workspace.id.asc())
            .offset(offset)
            .limit(limit)
        )
        return list((await self._session.scalars(stmt)).all())

    async def list_recent_for_digest(self, *, limit: int = 20) -> list[SharedStartup]:
        """Return recently enriched startups with verified contacts for the daily public digest."""
        bounded = max(1, min(limit, 50))
        stmt = (
            select(SharedStartup)
            .options(selectinload(SharedStartup.contacts))
            .order_by(SharedStartup.last_enriched_at.desc(), SharedStartup.created_at.desc())
            .limit(bounded)
        )
        return list((await self._session.scalars(stmt)).all())

    @staticmethod
    def _cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
        if not vec_a or not vec_b or len(vec_a) != len(vec_b):
            return 0.0
        dot = sum(a * b for a, b in zip(vec_a, vec_b, strict=True))
        norm_a = math.sqrt(sum(a * a for a in vec_a))
        norm_b = math.sqrt(sum(b * b for b in vec_b))
        if norm_a == 0.0 or norm_b == 0.0:
            return 0.0
        return dot / (norm_a * norm_b)

    @staticmethod
    def _lexical_topic_score(
        query: str,
        *,
        thread: EmailThread,
        startup: SharedStartup,
        latest_body: str | None,
    ) -> float:
        cleaned = query.strip().lower()
        if not cleaned:
            return 0.0
        haystack = " ".join(
            part
            for part in (
                startup.company_name,
                startup.domain,
                startup.description or "",
                startup.funding_summary or "",
                startup.funding_stage or "",
                thread.subject,
                latest_body or "",
                " ".join(thread.proof_points_used),
            )
            if part
        ).lower()
        if cleaned in haystack:
            return 1.0
        tokens = [tok for tok in re.findall(r"[a-z0-9]{2,}", cleaned)]
        if not tokens:
            return 0.0
        hits = sum(1 for tok in tokens if tok in haystack)
        return hits / len(tokens)

    async def query_applications_detailed(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        company: str | None = None,
        status: EmailThreadStatus | None = None,
        days_back: int | None = None,
        topic_query: str | None = None,
        topic_embedding: list[float] | None = None,
        limit: int = 20,
    ) -> list[ApplicationRecordSummary]:
        """Query Layer 3 applications with SQL filters plus optional pgvector/lexical ranking."""
        bounded_limit = max(1, min(limit, 100))
        stmt = (
            select(EmailThread, SharedStartup)
            .join(SharedStartup, EmailThread.startup_id == SharedStartup.id)
            .options(selectinload(EmailThread.sent_emails))
            .where(
                EmailThread.user_id == user_id,
                EmailThread.workspace_id == workspace_id,
            )
        )
        if company and company.strip():
            escaped = (
                company.strip()
                .lower()
                .replace("\\", "\\\\")
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            pattern = f"%{escaped}%"
            stmt = stmt.where(
                or_(
                    func.lower(SharedStartup.company_name).like(pattern, escape="\\"),
                    func.lower(SharedStartup.domain).like(pattern, escape="\\"),
                )
            )
        if status is not None:
            stmt = stmt.where(EmailThread.status == status.value)
        if days_back is not None:
            cutoff = datetime.now(UTC) - timedelta(days=days_back)
            stmt = stmt.where(
                or_(
                    EmailThread.sent_emails.any(SentEmail.sent_at >= cutoff),
                    and_(
                        ~EmailThread.sent_emails.any(),
                        EmailThread.created_at >= cutoff,
                    ),
                )
            )

        has_topic_filter = bool(
            (topic_query and topic_query.strip()) or topic_embedding is not None
        )
        candidate_limit = max(bounded_limit * 5, 100) if has_topic_filter else bounded_limit

        bind = self._session.get_bind()
        is_postgres = bind is not None and bind.dialect.name == "postgresql"
        if topic_embedding is not None and is_postgres:
            stmt = stmt.order_by(
                EmailThread.pitch_summary_embedding.is_(None).asc(),
                EmailThread.pitch_summary_embedding.cosine_distance(topic_embedding).asc(),
                EmailThread.created_at.desc(),
            ).limit(candidate_limit)
        else:
            stmt = stmt.order_by(EmailThread.created_at.desc()).limit(candidate_limit)

        rows = (await self._session.execute(stmt)).all()

        scored: list[tuple[float, ApplicationRecordSummary]] = []
        for thread, startup in rows:
            ordered_sent = sorted(
                thread.sent_emails,
                key=lambda item: (item.sequence_step, item.sent_at),
            )
            latest_sent = ordered_sent[-1] if ordered_sent else None
            latest_body = latest_sent.plain_body if latest_sent is not None else None
            preview = (
                latest_body[:240].strip() + ("..." if len(latest_body) > 240 else "")
                if latest_body
                else None
            )

            score: float | None = None
            if has_topic_filter:
                vec_score = (
                    self._cosine_similarity(
                        topic_embedding,
                        [float(x) for x in thread.pitch_summary_embedding],
                    )
                    if topic_embedding is not None and thread.pitch_summary_embedding is not None
                    else 0.0
                )
                lex_score = (
                    self._lexical_topic_score(
                        topic_query,
                        thread=thread,
                        startup=startup,
                        latest_body=latest_body,
                    )
                    if topic_query and topic_query.strip()
                    else 0.0
                )
                score = round(max(vec_score, lex_score), 4)
                if score <= 0.0:
                    continue

            summary = ApplicationRecordSummary(
                thread_id=str(thread.id),
                lead_id=str(thread.lead_id),
                company_name=startup.company_name,
                domain=startup.domain,
                contact_email=thread.contact_email,
                status=EmailThreadStatus(thread.status),
                subject=thread.subject,
                followup_step=thread.followup_step,
                proof_points_used=list(thread.proof_points_used),
                last_sent_at=latest_sent.sent_at if latest_sent is not None else None,
                latest_body_preview=preview,
                relevance_score=score,
            )
            scored.append((score if score is not None else 0.0, summary))

        if has_topic_filter:
            scored.sort(key=lambda item: item[0], reverse=True)

        return [item[1] for item in scored[:bounded_limit]]

    async def get_dashboard_ledger_and_analytics(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        status_filter: str | None = None,
        search: str | None = None,
        due_now_only: bool = False,
        limit: int = 100,
    ) -> tuple[list[LedgerRowView], DashboardAnalyticsSummary]:
        """Return live tenant-scoped Application Ledger rows and reply analytics."""
        bounded_limit = max(1, min(limit, 500))
        leads_stmt = (
            select(Lead, SharedStartup, SharedContact)
            .join(SharedStartup, Lead.startup_id == SharedStartup.id)
            .outerjoin(SharedContact, Lead.contact_id == SharedContact.id)
            .where(
                Lead.user_id == user_id,
                Lead.workspace_id == workspace_id,
            )
            .order_by(Lead.updated_at.desc(), Lead.created_at.desc())
        )
        lead_rows = (await self._session.execute(leads_stmt)).all()

        threads_stmt = (
            select(EmailThread)
            .options(selectinload(EmailThread.sent_emails))
            .where(
                EmailThread.user_id == user_id,
                EmailThread.workspace_id == workspace_id,
            )
        )
        thread_list = list((await self._session.scalars(threads_stmt)).all())
        threads_by_lead: dict[uuid.UUID, EmailThread] = {t.lead_id: t for t in thread_list}

        total_leads = len(lead_rows)
        draft_ready_count = 0
        retrying_contact_count = 0
        sent_count = 0
        active_threads = 0
        followups_due_count = 0
        replied_count = 0
        user_handling_count = 0
        ooo_paused_count = 0
        bounced_count = 0
        completed_count = 0
        now_utc = datetime.now(UTC)

        for t in thread_list:
            if t.status == EmailThreadStatus.ACTIVE.value:
                active_threads += 1
                if t.next_followup_at is not None:
                    due_at = (
                        t.next_followup_at.replace(tzinfo=UTC)
                        if t.next_followup_at.tzinfo is None
                        else t.next_followup_at.astimezone(UTC)
                    )
                    if due_at <= now_utc:
                        followups_due_count += 1
            elif t.status == EmailThreadStatus.REPLIED.value:
                replied_count += 1
            elif t.status == EmailThreadStatus.USER_HANDLING.value:
                user_handling_count += 1
            elif t.status == EmailThreadStatus.OOO_PAUSED.value:
                ooo_paused_count += 1
            elif t.status == EmailThreadStatus.BOUNCED.value:
                bounced_count += 1
            elif t.status == EmailThreadStatus.COMPLETED.value:
                completed_count += 1

        playbook_names: dict[str, str] = {
            slug: cfg.name for slug, cfg in DEFAULT_EMAIL_PLAYBOOKS.items()
        }
        pb_stmt = select(EmailType).where(
            or_(
                EmailType.workspace_id == workspace_id,
                EmailType.workspace_id.is_(None),
            )
        )
        pb_rows = list((await self._session.scalars(pb_stmt)).all())
        for pb_row in pb_rows:
            if pb_row.workspace_id is None:
                playbook_names[pb_row.slug] = pb_row.name
        for pb_row in pb_rows:
            if pb_row.workspace_id == workspace_id:
                playbook_names[pb_row.slug] = pb_row.name

        playbook_counts: dict[str, tuple[int, int]] = {}
        for t in thread_list:
            slug = (t.email_type_slug or "").strip().lower() or "unspecified"
            prev_sent, prev_replied = playbook_counts.get(slug, (0, 0))
            is_replied = 1 if t.status == EmailThreadStatus.REPLIED.value else 0
            playbook_counts[slug] = (prev_sent + 1, prev_replied + is_replied)

        playbook_breakdown: list[PlaybookAnalyticsRow] = []
        for slug, (pb_sent, pb_replied) in playbook_counts.items():
            if slug == "unspecified":
                pb_name = "Unspecified / Legacy"
            else:
                pb_name = playbook_names.get(slug) or slug.replace("_", " ").title()
            pb_rate = round((pb_replied / pb_sent) * 100.0, 1) if pb_sent > 0 else 0.0
            playbook_breakdown.append(
                PlaybookAnalyticsRow(
                    slug=slug,
                    name=pb_name,
                    sent_count=pb_sent,
                    reply_count=pb_replied,
                    reply_rate_pct=pb_rate,
                )
            )
        playbook_breakdown.sort(key=lambda row: (-row.reply_rate_pct, -row.sent_count, row.slug))

        normalized_status = status_filter.strip().upper() if status_filter else None
        normalized_search = search.strip().lower() if search and search.strip() else None

        views: list[LedgerRowView] = []
        for lead, startup, contact in lead_rows:
            if lead.status == LeadStatus.DRAFT_READY.value:
                draft_ready_count += 1
            elif lead.status == LeadStatus.RETRYING_CONTACT.value:
                retrying_contact_count += 1
            elif lead.status == LeadStatus.SENT.value:
                sent_count += 1

            thread = threads_by_lead.get(lead.id)
            ordered_sent = (
                sorted(thread.sent_emails, key=lambda item: (item.sequence_step, item.sent_at))
                if thread is not None
                else []
            )
            first_sent = ordered_sent[0] if ordered_sent else None
            latest_sent = ordered_sent[-1] if ordered_sent else None

            if due_now_only:
                if (
                    thread is None
                    or thread.status != EmailThreadStatus.ACTIVE.value
                    or thread.next_followup_at is None
                ):
                    continue
                due_at = (
                    thread.next_followup_at.replace(tzinfo=UTC)
                    if thread.next_followup_at.tzinfo is None
                    else thread.next_followup_at.astimezone(UTC)
                )
                if due_at > now_utc:
                    continue

            if normalized_status:
                thread_match = thread is not None and thread.status == normalized_status
                lead_match = lead.status == normalized_status
                if not (thread_match or lead_match):
                    continue

            if normalized_search:
                haystack = " ".join(
                    part
                    for part in (
                        startup.company_name,
                        startup.domain,
                        startup.signal_source or "",
                        contact.full_name if contact else "",
                        contact.role_title if contact else "",
                        contact.contact_email if contact else "",
                        thread.contact_email if thread else "",
                        thread.subject if thread else "",
                    )
                    if part
                ).lower()
                if normalized_search not in haystack:
                    continue

            if due_now_only or len(views) < bounded_limit:
                views.append(
                    LedgerRowView(
                        lead_id=str(lead.id),
                        thread_id=str(thread.id) if thread else None,
                        startup_id=str(startup.id),
                        company_name=startup.company_name,
                        domain=startup.domain,
                        website_url=startup.website_url,
                        contact_name=contact.full_name if contact else None,
                        contact_role=contact.role_title if contact else None,
                        contact_email=(
                            thread.contact_email
                            if thread is not None
                            else (contact.contact_email if contact else None)
                        ),
                        email_source=contact.email_source if contact else None,
                        signal_source=startup.signal_source,
                        signal_url=startup.signal_url,
                        funding_summary=startup.funding_summary,
                        lead_status=lead.status,
                        thread_status=thread.status if thread else None,
                        email_type_slug=thread.email_type_slug if thread else None,
                        subject=thread.subject if thread else None,
                        followup_step=thread.followup_step if thread else 0,
                        next_followup_at=thread.next_followup_at if thread else None,
                        ooo_return_date=thread.ooo_return_date if thread else None,
                        sent_at=first_sent.sent_at if first_sent else None,
                        latest_sent_at=latest_sent.sent_at if latest_sent else None,
                        sent_emails_count=len(ordered_sent),
                        updated_at=thread.updated_at if thread else lead.updated_at,
                        match_score=round(float(lead.match_score), 4),
                        match_reason=lead.match_reason,
                    )
                )

        if due_now_only and views:
            views.sort(
                key=lambda row: (
                    row.next_followup_at.replace(tzinfo=UTC)
                    if row.next_followup_at and row.next_followup_at.tzinfo is None
                    else (row.next_followup_at.astimezone(UTC) if row.next_followup_at else now_utc)
                )
            )
            views = views[:bounded_limit]

        engaged_denominator = len(thread_list)
        reply_rate_pct = (
            round((replied_count / engaged_denominator) * 100.0, 1)
            if engaged_denominator > 0
            else 0.0
        )
        analytics = DashboardAnalyticsSummary(
            total_leads=total_leads,
            draft_ready_count=draft_ready_count,
            retrying_contact_count=retrying_contact_count,
            sent_count=sent_count,
            active_threads=active_threads,
            followups_due_count=followups_due_count,
            replied_count=replied_count,
            user_handling_count=user_handling_count,
            ooo_paused_count=ooo_paused_count,
            bounced_count=bounced_count,
            completed_count=completed_count,
            reply_rate_pct=reply_rate_pct,
            playbook_breakdown=playbook_breakdown,
        )
        return views, analytics


class BillingRepository:
    """Durable PostgreSQL persistence for MoR billing subscriptions and webhook dedup."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def claim_webhook_event(
        self,
        provider: BillingProvider,
        event_id: str,
        *,
        event_type: str = "webhook",
        payload_json: dict[str, Any] | None = None,
        now: datetime | None = None,
    ) -> bool:
        """Atomically claim (provider, event_id); return False when already processed."""
        existing_stmt = select(BillingWebhookEventLog.id).where(
            BillingWebhookEventLog.provider == provider.value,
            BillingWebhookEventLog.event_id == event_id,
        )
        if await self._session.scalar(existing_stmt) is not None:
            return False

        ts = now or datetime.now(UTC)
        row = BillingWebhookEventLog(
            provider=provider.value,
            event_id=event_id,
            event_type=event_type[:120],
            payload_json=payload_json,
            status="claimed",
            received_at=ts,
            processed_at=ts,
        )
        try:
            async with self._session.begin_nested():
                self._session.add(row)
                await self._session.flush()
            return True
        except IntegrityError:
            return False

    async def release_webhook_event(
        self,
        provider: BillingProvider,
        event_id: str,
    ) -> None:
        """Delete a claimed webhook event row after transient failure so retry is allowed."""
        stmt = delete(BillingWebhookEventLog).where(
            BillingWebhookEventLog.provider == provider.value,
            BillingWebhookEventLog.event_id == event_id,
        )
        await self._session.execute(stmt)
        await self._session.flush()

    async def mark_webhook_event(
        self,
        provider: BillingProvider,
        event_id: str,
        *,
        event_type: str,
        user_id: uuid.UUID | None,
        status: str,
        payload_json: dict[str, Any] | None = None,
        error_message: str | None = None,
        now: datetime | None = None,
    ) -> None:
        """Update audit metadata on a claimed webhook event row."""
        stmt = select(BillingWebhookEventLog).where(
            BillingWebhookEventLog.provider == provider.value,
            BillingWebhookEventLog.event_id == event_id,
        )
        row = await self._session.scalar(stmt)
        if row is None:
            return
        row.event_type = event_type[:120]
        row.user_id = user_id
        row.status = status[:32]
        if payload_json is not None:
            row.payload_json = payload_json
        row.error_message = error_message[:2000] if error_message else None
        row.processed_at = now or datetime.now(UTC)
        await self._session.flush()

    async def upsert_subscription(
        self,
        record: BillingSubscriptionRecord,
    ) -> BillingSubscription:
        """Insert or update the durable subscription record for (user_id, provider)."""
        user_uuid = uuid.UUID(record.user_id)
        stmt = select(BillingSubscription).where(
            BillingSubscription.user_id == user_uuid,
            BillingSubscription.provider == record.provider.value,
        )
        existing = await self._session.scalar(stmt)
        if existing is not None:
            existing.customer_id = record.customer_id
            existing.subscription_id = record.subscription_id
            existing.plan_tier = record.plan_tier.value
            existing.status = record.status.value
            existing.current_period_end = record.current_period_end
            existing.cancel_at_period_end = record.cancel_at_period_end
            existing.updated_at = record.updated_at
            await self._session.flush()
            return existing

        row = BillingSubscription(
            user_id=user_uuid,
            provider=record.provider.value,
            customer_id=record.customer_id,
            subscription_id=record.subscription_id,
            plan_tier=record.plan_tier.value,
            status=record.status.value,
            current_period_end=record.current_period_end,
            cancel_at_period_end=record.cancel_at_period_end,
            updated_at=record.updated_at,
        )
        try:
            async with self._session.begin_nested():
                self._session.add(row)
                await self._session.flush()
            return row
        except IntegrityError:
            existing_after = await self._session.scalar(stmt)
            if existing_after is None:
                raise
            existing_after.customer_id = record.customer_id
            existing_after.subscription_id = record.subscription_id
            existing_after.plan_tier = record.plan_tier.value
            existing_after.status = record.status.value
            existing_after.current_period_end = record.current_period_end
            existing_after.cancel_at_period_end = record.cancel_at_period_end
            existing_after.updated_at = record.updated_at
            await self._session.flush()
            return existing_after

    @staticmethod
    def _normalize_utc(dt: datetime | None) -> datetime | None:
        if dt is None:
            return None
        return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)

    @classmethod
    def _to_record(cls, row: BillingSubscription) -> BillingSubscriptionRecord:
        updated_at = cls._normalize_utc(row.updated_at) or datetime.now(UTC)
        return BillingSubscriptionRecord(
            user_id=str(row.user_id),
            provider=BillingProvider(row.provider),
            customer_id=row.customer_id,
            subscription_id=row.subscription_id,
            plan_tier=PlanTier(row.plan_tier),
            status=SubscriptionStatus(row.status),
            current_period_end=cls._normalize_utc(row.current_period_end),
            cancel_at_period_end=row.cancel_at_period_end,
            updated_at=updated_at,
        )

    async def get_subscription(
        self,
        user_id: uuid.UUID,
        *,
        provider: BillingProvider | None = None,
    ) -> BillingSubscriptionRecord | None:
        """Load the primary durable subscription record for user_id (optionally by provider)."""
        if provider is not None:
            stmt = (
                select(BillingSubscription)
                .where(
                    BillingSubscription.user_id == user_id,
                    BillingSubscription.provider == provider.value,
                )
                .limit(1)
            )
            row = await self._session.scalar(stmt)
            return self._to_record(row) if row is not None else None

        user_tier = await self._session.scalar(select(User.plan_tier).where(User.id == user_id))
        stmt = select(BillingSubscription).where(BillingSubscription.user_id == user_id)
        if user_tier and user_tier != PlanTier.FREE.value:
            active_first = case(
                (
                    BillingSubscription.status.in_(
                        [SubscriptionStatus.ACTIVE.value, SubscriptionStatus.TRIALING.value]
                    ),
                    0,
                ),
                else_=1,
            )
            stmt = stmt.order_by(
                active_first.asc(),
                BillingSubscription.updated_at.desc(),
                BillingSubscription.created_at.desc(),
            )
        else:
            stmt = stmt.order_by(
                BillingSubscription.updated_at.desc(),
                BillingSubscription.created_at.desc(),
            )
        row = await self._session.scalar(stmt.limit(1))
        if row is None:
            return None
        return self._to_record(row)

    async def resolve_user_id(
        self,
        provider: BillingProvider,
        *,
        customer_id: str | None = None,
        subscription_id: str | None = None,
    ) -> uuid.UUID | None:
        """Resolve owning user_id from provider subscription_id or customer_id."""
        if subscription_id:
            sub_stmt = (
                select(BillingSubscription.user_id)
                .where(
                    BillingSubscription.provider == provider.value,
                    BillingSubscription.subscription_id == subscription_id,
                )
                .order_by(BillingSubscription.updated_at.desc())
                .limit(1)
            )
            matched = await self._session.scalar(sub_stmt)
            if matched is not None:
                return matched
        if customer_id:
            cust_stmt = (
                select(BillingSubscription.user_id)
                .where(
                    BillingSubscription.provider == provider.value,
                    BillingSubscription.customer_id == customer_id,
                )
                .order_by(BillingSubscription.updated_at.desc())
                .limit(1)
            )
            matched = await self._session.scalar(cust_stmt)
            if matched is not None:
                return matched
        return None


class GrowthRepository:
    """Manages referral deep links, bonus-day balances, and anonymized Reply Receipt metrics."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def ensure_user_referral_code(self, user_id: uuid.UUID) -> User:
        """Ensure the user has a unique persistent referral_code."""
        user = await self._session.get(User, user_id)
        if user is None:
            raise TenantAccessError("Authenticated user not found.")
        if user.referral_code:
            return user

        for _ in range(10):
            candidate = generate_referral_code(8)
            exists = await self._session.scalar(
                select(User.id).where(User.referral_code == candidate)
            )
            if exists is None:
                user.referral_code = candidate
                await self._session.flush()
                return user
        raise RuntimeError("Could not allocate a unique referral code.")

    async def get_user_by_referral_code(self, code: str) -> User | None:
        """Look up the owning active user for a referral code."""
        cleaned = code.strip().upper()
        if not cleaned:
            return None
        stmt = select(User).where(User.referral_code == cleaned, User.is_active.is_(True))
        return await self._session.scalar(stmt)

    async def redeem_referral_code(
        self,
        *,
        referee_user_id: uuid.UUID,
        referral_code: str,
        referrer_bonus_days: int,
        referee_bonus_days: int,
        ip_address: str | None = None,
    ) -> tuple[str, int, int, int]:
        """Credit referrer and referee bonus days atomically (blocks self/duplicate claims)."""
        cleaned = referral_code.strip().upper()
        if not cleaned:
            raise ValueError("Referral code is required.")

        referee = await self._session.get(User, referee_user_id)
        if referee is None:
            raise TenantAccessError("Authenticated user not found.")

        existing = await self._session.scalar(
            select(ReferralRedemption).where(ReferralRedemption.referee_user_id == referee_user_id)
        )
        if existing is not None:
            return (
                "already_redeemed",
                0,
                0,
                referee.bonus_days_balance,
            )

        referrer = await self.get_user_by_referral_code(cleaned)
        if referrer is None:
            raise ValueError("Referral code not found.")
        if referrer.id == referee.id:
            raise ValueError("You cannot redeem your own referral code.")
        if referrer.referred_by_user_id == referee.id:
            raise ValueError("Circular referral redemption is not allowed.")

        clean_ip = (
            ip_address.strip()[:64]
            if ip_address and ip_address.strip().lower() not in {"", "unknown"}
            else referee.last_ip_address
        )
        ip_cluster_count = 0
        if clean_ip:
            ip_cluster_count = (
                int(
                    (
                        await self._session.scalar(
                            select(func.count(ReferralLedger.id)).where(
                                ReferralLedger.ip_address == clean_ip
                            )
                        )
                    )
                    or 0
                )
                + 1
            )

        fraud_flags = detect_referral_fraud_flags(
            referrer_tenant_id=str(referrer.id),
            referred_tenant_id=str(referee.id),
            referrer_email=referrer.email,
            referred_email=referee.email,
            referrer_ip=referrer.last_ip_address,
            referred_ip=clean_ip,
            ip_cluster_count=ip_cluster_count,
            referrer_referred_by_tenant_id=(
                str(referrer.referred_by_user_id) if referrer.referred_by_user_id else None
            ),
        )
        ledger_status = (
            ReferralLedgerStatus.FLAGGED.value
            if fraud_flags
            else ReferralLedgerStatus.CREDITED.value
        )

        try:
            async with self._session.begin_nested():
                redemption = ReferralRedemption(
                    referrer_user_id=referrer.id,
                    referee_user_id=referee.id,
                    referral_code=cleaned,
                    referrer_bonus_days=referrer_bonus_days,
                    referee_bonus_days=referee_bonus_days,
                    status="credited",
                )
                self._session.add(redemption)
                ledger_entry = ReferralLedger(
                    referrer_tenant_id=referrer.id,
                    referred_tenant_id=referee.id,
                    referral_code=cleaned,
                    status=ledger_status,
                    commission_cents=0,
                    fraud_flags_json=fraud_flags,
                    ip_address=clean_ip,
                )
                self._session.add(ledger_entry)
                await self._session.flush()
        except IntegrityError:
            await self._session.refresh(referee)
            return ("already_redeemed", 0, 0, referee.bonus_days_balance)

        referee.referred_by_user_id = referrer.id
        referee.bonus_days_balance = int(referee.bonus_days_balance or 0) + referee_bonus_days
        referrer.bonus_days_balance = int(referrer.bonus_days_balance or 0) + referrer_bonus_days
        await self._session.flush()
        return (
            "credited",
            referrer_bonus_days,
            referee_bonus_days,
            referee.bonus_days_balance,
        )

    async def get_referral_summary(
        self,
        user_id: uuid.UUID,
    ) -> tuple[User, list[ReferralRedemption], bool]:
        """Return user, outbound referral redemptions earned, and whether user used a code."""
        user = await self.ensure_user_referral_code(user_id)
        stmt = (
            select(ReferralRedemption)
            .where(ReferralRedemption.referrer_user_id == user_id)
            .order_by(ReferralRedemption.created_at.desc())
            .limit(25)
        )
        redemptions = list((await self._session.scalars(stmt)).all())
        redeemed_own = (
            await self._session.scalar(
                select(ReferralRedemption.id).where(ReferralRedemption.referee_user_id == user_id)
            )
            is not None
        )
        return user, redemptions, redeemed_own

    async def get_reply_receipt_metrics(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        window_days: int = 30,
        now: datetime | None = None,
    ) -> tuple[int, int, int, str | None]:
        """Compute anonymized sent count, reply count, active window days, and top playbook slug."""
        anchor = now or datetime.now(UTC)
        cutoff = anchor - timedelta(days=max(1, window_days))

        sent_stmt = select(SentEmail).where(
            SentEmail.user_id == user_id,
            SentEmail.workspace_id == workspace_id,
            SentEmail.sent_at >= cutoff,
        )
        sent_rows = list((await self._session.scalars(sent_stmt)).all())
        emails_sent = len(sent_rows)

        thread_stmt = select(EmailThread).where(
            EmailThread.user_id == user_id,
            EmailThread.workspace_id == workspace_id,
            EmailThread.updated_at >= cutoff,
        )
        threads = list((await self._session.scalars(thread_stmt)).all())
        replies_received = sum(1 for th in threads if th.status == EmailThreadStatus.REPLIED.value)

        # Calculate actual elapsed days from earliest sent email (at least 1 day).
        actual_days = 1
        if sent_rows:
            earliest = min(
                (r.sent_at.replace(tzinfo=UTC) if r.sent_at.tzinfo is None else r.sent_at)
                for r in sent_rows
            )
            actual_days = max(1, (anchor - earliest).days + 1)

        slug_counts: dict[str, tuple[int, int]] = {}
        for th in threads:
            slug = th.email_type_slug or "founder_technical_pitch"
            sent_c, rep_c = slug_counts.get(slug, (0, 0))
            slug_counts[slug] = (
                sent_c + 1,
                rep_c + (1 if th.status == EmailThreadStatus.REPLIED.value else 0),
            )
        top_slug: str | None = None
        if slug_counts:
            top_slug = max(
                slug_counts.items(),
                key=lambda item: (item[1][1] / max(item[1][0], 1), item[1][0]),
            )[0]

        return emails_sent, replies_received, actual_days, top_slug
