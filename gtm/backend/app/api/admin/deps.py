"""FastAPI dependencies and RBAC enforcement for the isolated Admin Control Plane."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable

from fastapi import Depends, HTTPException, Request, status

from app.agents.profile_manager import AsyncSessionProvider
from app.core.config import Settings, resolve_request_settings
from app.core.hardening import resolve_client_identifier
from app.core.logging import bind_request_context
from app.db.admin_repositories import AdminRepository
from app.domain.admin import AdminContext
from app.domain.enums import AdminRole
from app.services.admin_auth import AdminAuthError, AdminAuthService


def get_admin_auth_service(request: Request) -> AdminAuthService:
    """Return configured AdminAuthService from app.state."""
    svc: AdminAuthService | None = getattr(request.app.state, "admin_auth_service", None)
    if svc is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Admin authentication service is not initialized.",
        )
    return svc


def get_admin_session_provider(request: Request) -> AsyncSessionProvider:
    """Return configured AsyncSessionProvider from app.state."""
    provider: AsyncSessionProvider | None = getattr(request.app.state, "session_provider", None)
    if provider is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database session provider is not initialized.",
        )
    return provider


def extract_admin_bearer_or_cookie_token(request: Request, settings: Settings) -> str | None:
    """Extract Admin JWT from Authorization: Bearer or isolated admin HttpOnly cookie."""
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if token:
            return token
    # Strict isolation: NEVER inspect customer settings.session_cookie_name here.
    cookie_val = request.cookies.get(settings.admin_cookie_name)
    if cookie_val and cookie_val.strip():
        return cookie_val.strip()
    return None


async def get_authenticated_admin(request: Request) -> AdminContext:
    """Verify Admin JWT, allowlist membership, and active AdminUser DB record."""
    settings = resolve_request_settings(request.app.state)
    token = extract_admin_bearer_or_cookie_token(request, settings)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Admin authentication required.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    admin_auth = get_admin_auth_service(request)
    try:
        claims = await admin_auth.verify_admin_jwt(token)
    except AdminAuthError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    if not admin_auth.is_email_allowlisted(claims.email):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Operator email is no longer allowlisted.",
        )

    try:
        admin_uuid = uuid.UUID(claims.sub)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Malformed operator ID in Admin JWT.",
        ) from exc

    sessions = get_admin_session_provider(request)
    async with sessions.acquire() as db_session:
        admin_row = await AdminRepository(db_session).get_admin_by_id(admin_uuid)
        if admin_row is None or not admin_row.is_active:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Admin operator account is disabled or missing.",
            )
        if admin_row.email.lower() != claims.email.lower():
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Admin JWT identity mismatch.",
            )
        db_role = AdminRole(admin_row.role)
        totp_enabled = bool(admin_row.totp_secret_encrypted)

    request_id = getattr(request.state, "request_id", None) or request.headers.get("X-Request-ID")
    client_ip = resolve_client_identifier(request, settings=settings)
    user_agent = request.headers.get("User-Agent")
    bind_request_context(user_id=f"admin:{admin_uuid}")

    return AdminContext(
        admin_id=admin_uuid,
        email=admin_row.email,
        role=db_role,
        totp_enabled=totp_enabled,
        ip_address=client_ip,
        user_agent=user_agent[:512] if user_agent else None,
        request_id=request_id,
    )


def require_admin_role(
    *allowed_roles: AdminRole,
) -> Callable[[AdminContext], Awaitable[AdminContext]]:
    """RBAC dependency factory enforcing one of the allowed AdminRoles."""
    allowed_set = frozenset(allowed_roles)

    async def _enforce_role(
        admin: AdminContext = Depends(get_authenticated_admin),
    ) -> AdminContext:
        if allowed_set and admin.role not in allowed_set:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Role '{admin.role.value}' is not permitted for this operation.",
            )
        return admin

    return _enforce_role
