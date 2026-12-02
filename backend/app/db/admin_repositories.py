"""Isolated async SQLAlchemy repository for Admin Control Plane tables."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AdminUser, AuditLog, FeatureFlag
from app.domain.admin import AdminUserView, AuditLogView, FeatureFlagView
from app.domain.enums import AdminRole, FeatureFlagScope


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
