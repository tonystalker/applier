"""Isolated Admin authentication endpoints (/admin-api/auth/*)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field

from app.agents.profile_manager import AsyncSessionProvider
from app.api.admin.deps import (
    extract_admin_bearer_or_cookie_token,
    get_admin_auth_service,
    get_admin_session_provider,
    get_authenticated_admin,
)
from app.core.config import Settings, resolve_request_settings
from app.core.hardening import resolve_client_identifier
from app.core.logging import get_logger
from app.db.admin_repositories import AdminRepository
from app.domain.admin import (
    AdminContext,
    build_totp_provisioning_uri,
    generate_totp_secret,
    verify_totp_code,
)
from app.domain.enums import AdminRole
from app.services.admin_audit import record_audit_log
from app.services.admin_auth import AdminAuthError, AdminAuthService, send_admin_login_code_email

router = APIRouter(prefix="/auth", tags=["admin-auth"])
logger = get_logger(__name__)


class AdminCodeRequest(BaseModel):
    """Payload requesting a short-lived admin OTP challenge for an allowlisted email."""

    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=5, max_length=320)


class AdminVerifyRequest(BaseModel):
    """Payload exchanging allowlisted email + OTP (+ optional TOTP) for an Admin JWT."""

    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=5, max_length=320)
    code: str = Field(min_length=4, max_length=16)
    totp_code: str | None = Field(default=None, min_length=6, max_length=12)


class AdminTotpConfirmRequest(BaseModel):
    """Payload confirming a TOTP 6-digit code to activate 2FA on an AdminUser."""

    model_config = ConfigDict(extra="forbid")

    totp_code: str = Field(min_length=6, max_length=12)


def _get_app_settings(request: Request) -> Settings:
    return resolve_request_settings(request.app.state)


@router.post("/request-code")
async def request_admin_login_code(
    body: AdminCodeRequest,
    request: Request,
    admin_auth: AdminAuthService = Depends(get_admin_auth_service),
    settings: Settings = Depends(_get_app_settings),
) -> dict[str, Any]:
    """Issue a single-use login code strictly for allowlisted operator emails."""
    normalized = body.email.strip().lower()
    if "@" not in normalized:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Valid operator email is required.",
        )
    if not admin_auth.is_email_allowlisted(normalized):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Email is not allowlisted for admin access.",
        )

    try:
        code = await admin_auth.create_login_code(email=normalized)
    except AdminAuthError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc

    http_client = getattr(request.app.state, "http_client", None)
    delivered = await send_admin_login_code_email(
        email=normalized,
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
            detail="Could not deliver operator verification email. Please try again shortly.",
        )

    logger.info("admin_login_code_issued", email=normalized)
    payload: dict[str, Any] = {
        "status": "sent",
        "expires_in_seconds": settings.admin_magic_code_ttl_seconds,
    }
    if settings.app_env in {"development", "test"}:
        payload["dev_code"] = code
    return payload


@router.post("/verify")
async def verify_admin_login_code(
    body: AdminVerifyRequest,
    request: Request,
    response: Response,
    admin_auth: AdminAuthService = Depends(get_admin_auth_service),
    sessions: AsyncSessionProvider = Depends(get_admin_session_provider),
    settings: Settings = Depends(_get_app_settings),
) -> dict[str, Any]:
    """Exchange OTP (+ optional TOTP when enrolled) for an isolated short-lived Admin JWT."""
    normalized = body.email.strip().lower()
    if not admin_auth.is_email_allowlisted(normalized):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Email is not allowlisted for admin access.",
        )

    consumed = await admin_auth.consume_login_code(email=normalized, code=body.code)
    if not consumed:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired admin login code.",
        )

    client_ip = resolve_client_identifier(request, settings=settings)
    user_agent = request.headers.get("User-Agent")

    async with sessions.acquire() as db_session:
        repo = AdminRepository(db_session)
        admin_row = await repo.get_admin_by_email(normalized)
        if admin_row is None:
            existing_admins = await repo.list_admin_users(limit=1)
            bootstrap_role = AdminRole.SUPER_ADMIN if not existing_admins else AdminRole.SUPPORT
            admin_row, _ = await repo.upsert_admin_user(
                email=normalized,
                role=bootstrap_role,
                is_active=True,
            )

        if not admin_row.is_active:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Admin operator account is disabled.",
            )

        if admin_row.totp_secret_encrypted:
            if not body.totp_code:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="TOTP verification code is required.",
                )
            decrypted_seed = admin_auth.cipher.decrypt(admin_row.totp_secret_encrypted)
            if not verify_totp_code(decrypted_seed, body.totp_code):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Invalid TOTP verification code.",
                )

        role = AdminRole(admin_row.role)
        await record_audit_log(
            db_session,
            actor_admin_id=admin_row.id,
            action="ADMIN_LOGIN",
            target_type="admin_user",
            target_id=str(admin_row.id),
            before_state=None,
            after_state={"email": admin_row.email, "role": role.value},
            reason="Operator authenticated via allowlisted OTP flow",
            ip_address=client_ip,
            user_agent=user_agent,
        )
        admin_view = repo.to_admin_user_view(admin_row)

    token, claims = admin_auth.issue_admin_jwt(
        admin_id=admin_row.id,
        email=admin_row.email,
        role=role,
    )
    response.set_cookie(
        key=settings.admin_cookie_name,
        value=token,
        max_age=settings.admin_jwt_ttl_seconds,
        httponly=True,
        samesite="lax",
        path="/admin-api",
        secure=settings.app_env in {"staging", "production"},
    )
    logger.info("admin_authenticated", admin_id=str(admin_row.id), role=role.value)
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_at": claims.exp,
        "admin": admin_view.model_dump(mode="json"),
    }


@router.post("/logout")
async def logout_admin_session(
    request: Request,
    response: Response,
    admin_auth: AdminAuthService = Depends(get_admin_auth_service),
    settings: Settings = Depends(_get_app_settings),
) -> dict[str, str]:
    """Revoke Admin JWT and clear the isolated admin HttpOnly cookie."""
    token = extract_admin_bearer_or_cookie_token(request, settings)
    if token:
        await admin_auth.revoke_token(token)
    response.delete_cookie(
        key=settings.admin_cookie_name,
        path="/admin-api",
        httponly=True,
        samesite="lax",
        secure=settings.app_env in {"staging", "production"},
    )
    return {"status": "logged_out"}


@router.get("/me")
async def get_current_admin(
    admin: AdminContext = Depends(get_authenticated_admin),
    sessions: AsyncSessionProvider = Depends(get_admin_session_provider),
) -> dict[str, Any]:
    """Return the authenticated operator's profile and RBAC role."""
    async with sessions.acquire() as db_session:
        repo = AdminRepository(db_session)
        row = await repo.get_admin_by_id(admin.admin_id)
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Admin operator not found.",
            )
        view = repo.to_admin_user_view(row)
    return view.model_dump(mode="json")


@router.post("/totp/setup")
async def setup_admin_totp(
    admin: AdminContext = Depends(get_authenticated_admin),
    admin_auth: AdminAuthService = Depends(get_admin_auth_service),
    settings: Settings = Depends(_get_app_settings),
) -> dict[str, str]:
    """Generate a new TOTP seed and encrypted pending challenge for authenticator enrollment."""
    secret = generate_totp_secret()
    await admin_auth.save_pending_totp_secret(admin_id=admin.admin_id, secret_b32=secret)
    uri = build_totp_provisioning_uri(
        email=admin.email,
        secret_b32=secret,
        issuer=settings.admin_totp_issuer,
    )
    return {
        "secret": secret,
        "otpauth_uri": uri,
    }


@router.post("/totp/enable")
async def enable_admin_totp(
    body: AdminTotpConfirmRequest,
    admin: AdminContext = Depends(get_authenticated_admin),
    admin_auth: AdminAuthService = Depends(get_admin_auth_service),
    sessions: AsyncSessionProvider = Depends(get_admin_session_provider),
) -> dict[str, Any]:
    """Verify TOTP code against pending setup seed and persist Fernet-encrypted secret."""
    seed = await admin_auth.consume_pending_totp_secret(admin_id=admin.admin_id)
    if not seed:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No pending TOTP setup found or setup expired.",
        )
    if not verify_totp_code(seed, body.totp_code):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid TOTP confirmation code.",
        )

    encrypted = admin_auth.cipher.encrypt(seed)
    async with sessions.acquire() as db_session:
        repo = AdminRepository(db_session)
        existing = await repo.get_admin_by_id(admin.admin_id)
        before_state = (
            repo.to_admin_user_view(existing).model_dump(mode="json") if existing else None
        )
        updated = await repo.set_totp_secret_encrypted(
            admin_id=admin.admin_id,
            encrypted_secret=encrypted,
        )
        if updated is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Admin operator not found.",
            )
        after_state = repo.to_admin_user_view(updated).model_dump(mode="json")
        await record_audit_log(
            db_session,
            actor_admin_id=admin.admin_id,
            action="ADMIN_TOTP_ENABLED",
            target_type="admin_user",
            target_id=str(admin.admin_id),
            before_state=before_state,
            after_state=after_state,
            reason="Operator activated encrypted 2FA TOTP verification",
            ip_address=admin.ip_address,
            user_agent=admin.user_agent,
        )
    return {"status": "enabled", "totp_enabled": True}
