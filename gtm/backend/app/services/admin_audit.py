"""Transactional append-only audit logger with recursive secret redaction."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AuditLog
from app.domain.admin import redact_secrets


async def record_audit_log(
    session: AsyncSession,
    *,
    actor_admin_id: uuid.UUID,
    action: str,
    target_type: str,
    target_id: str,
    before_state: Any,
    after_state: Any,
    reason: str,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> AuditLog:
    """Record an immutable audit entry inside the caller's active SQLAlchemy transaction."""
    cleaned_reason = (reason or "").strip()
    if len(cleaned_reason) < 3:
        raise ValueError("Audited admin mutations require a reason of at least 3 characters.")

    cleaned_action = action.strip()
    cleaned_target_type = target_type.strip()
    cleaned_target_id = str(target_id).strip()
    if not cleaned_action or not cleaned_target_type or not cleaned_target_id:
        raise ValueError("action, target_type, and target_id must not be empty.")

    sanitized_before = redact_secrets(before_state) if before_state is not None else None
    sanitized_after = redact_secrets(after_state) if after_state is not None else None

    entry = AuditLog(
        actor_admin_id=actor_admin_id,
        action=cleaned_action[:120],
        target_type=cleaned_target_type[:64],
        target_id=cleaned_target_id[:160],
        before_state_json=sanitized_before,
        after_state_json=sanitized_after,
        reason=cleaned_reason[:500],
        ip_address=ip_address[:64] if ip_address else None,
        user_agent=user_agent[:512] if user_agent else None,
    )
    session.add(entry)
    await session.flush()
    return entry
