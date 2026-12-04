"""Google / Gmail OAuth2 authorization, callback, and token revocation routes."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import select

from app.agents.profile_manager import AsyncSessionProvider
from app.core.config import Settings, resolve_request_settings
from app.core.crypto import TokenCipher
from app.core.logging import bind_request_context, get_logger
from app.db.models import User
from app.db.repositories import OAuthCredentialRepository, TenantAccessError, WorkspaceRepository
from app.domain.enums import OAuthProvider
from app.services.gmail_oauth import (
    GoogleOAuthError,
    GoogleOAuthService,
    GoogleOAuthStateStore,
)
from app.services.web_auth import get_authenticated_context

router = APIRouter(tags=["google-oauth"])
logger = get_logger(__name__)


def get_google_oauth_service(request: Request) -> GoogleOAuthService:
    """Return configured GoogleOAuthService from app.state."""
    svc: GoogleOAuthService | None = getattr(request.app.state, "google_oauth_service", None)
    if svc is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Google OAuth service is not initialized.",
        )
    return svc


def get_google_oauth_state_store(request: Request) -> GoogleOAuthStateStore:
    """Return configured GoogleOAuthStateStore from app.state."""
    store: GoogleOAuthStateStore | None = getattr(
        request.app.state, "google_oauth_state_store", None
    )
    if store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Google OAuth state store is not initialized.",
        )
    return store


def get_session_provider(request: Request) -> AsyncSessionProvider:
    """Return configured AsyncSessionProvider from app.state."""
    provider: AsyncSessionProvider | None = getattr(request.app.state, "session_provider", None)
    if provider is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database session provider is not initialized.",
        )
    return provider


def get_token_cipher(request: Request) -> TokenCipher:
    """Return configured TokenCipher from app.state."""
    cipher: TokenCipher | None = getattr(request.app.state, "token_cipher", None)
    if cipher is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Token cipher is not initialized.",
        )
    return cipher


def _get_app_settings(request: Request) -> Settings:
    return resolve_request_settings(request.app.state)


async def _enforce_oauth_session_owner(
    request: Request,
    user_id: uuid.UUID = Query(...),
) -> None:
    """Require authenticated Web session whenever sessions are enabled or in staging/prod."""
    settings = resolve_request_settings(request.app.state)
    has_sessions = getattr(request.app.state, "web_session_service", None) is not None
    if not has_sessions and settings.app_env not in {"staging", "production"}:
        return
    ctx = await get_authenticated_context(request)
    if ctx.user_id != str(user_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot initiate or revoke OAuth for another user.",
        )


@router.get("/api/v1/oauth/google/authorize")
async def google_oauth_authorize(
    request: Request,
    user_id: uuid.UUID = Query(...),
    workspace_id: uuid.UUID | None = Query(default=None),
    login_hint: str | None = Query(default=None),
    include_calendar: bool = Query(default=False),
    redirect: bool = Query(default=False),
    _: None = Depends(_enforce_oauth_session_owner),
    oauth_service: GoogleOAuthService = Depends(get_google_oauth_service),
    state_store: GoogleOAuthStateStore = Depends(get_google_oauth_state_store),
    session_provider: AsyncSessionProvider = Depends(get_session_provider),
    settings: Settings = Depends(_get_app_settings),
) -> Response:
    """Generate a minimal-scope Google OAuth2 authorization URL with single-use CSRF state."""
    del request
    async with session_provider.acquire() as session:
        user = await session.scalar(
            select(User).where(User.id == user_id, User.is_active.is_(True))
        )
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Authenticated active user not found.",
            )
        if workspace_id is not None:
            try:
                await WorkspaceRepository(session).get_workspace(user_id, workspace_id)
            except TenantAccessError as exc:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Workspace does not belong to user.",
                ) from exc

    state = await state_store.create_state(
        user_id=str(user_id),
        workspace_id=str(workspace_id) if workspace_id is not None else None,
    )
    extra_scopes = list(oauth_service.scopes)
    if include_calendar:
        for scope in settings.google_calendar_scopes:
            if scope not in extra_scopes:
                extra_scopes.append(scope)
    try:
        authorize_url = oauth_service.build_authorization_url(
            state=state,
            login_hint=login_hint,
            scopes=extra_scopes if include_calendar else None,
        )
    except GoogleOAuthError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    if redirect:
        return RedirectResponse(url=authorize_url, status_code=status.HTTP_302_FOUND)
    return JSONResponse(
        content={
            "authorize_url": authorize_url,
            "state": state,
            "scopes": extra_scopes,
        }
    )


@router.get("/api/v1/oauth/google/callback")
async def google_oauth_callback(
    request: Request,
    state: str = Query(min_length=1),
    code: str | None = Query(default=None, min_length=1),
    error: str | None = Query(default=None),
    oauth_service: GoogleOAuthService = Depends(get_google_oauth_service),
    state_store: GoogleOAuthStateStore = Depends(get_google_oauth_state_store),
    session_provider: AsyncSessionProvider = Depends(get_session_provider),
    cipher: TokenCipher = Depends(get_token_cipher),
    settings: Settings = Depends(_get_app_settings),
) -> Response:
    """Complete Google OAuth2 callback and persist Fernet-encrypted Gmail tokens per user."""
    accept = request.headers.get("accept", "").lower()
    is_browser = "text/html" in accept and "application/json" not in accept

    consumed = await state_store.consume_state(state)
    if consumed is None:
        if is_browser:
            target = f"{settings.frontend_url.rstrip('/')}/?gmail=error"
            return RedirectResponse(url=target, status_code=status.HTTP_302_FOUND)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired Google OAuth state.",
        )

    if error or not code:
        if is_browser:
            target = f"{settings.frontend_url.rstrip('/')}/?gmail=cancelled"
            return RedirectResponse(url=target, status_code=status.HTTP_302_FOUND)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Google OAuth authorization failed: {error or 'missing_code'}.",
        )

    user_id_str, workspace_id_str = consumed
    user_uuid = uuid.UUID(user_id_str)
    bind_request_context(user_id=user_id_str, workspace_id=workspace_id_str)

    try:
        tokens = await oauth_service.exchange_code(code=code)
    except GoogleOAuthError as exc:
        if is_browser:
            target = f"{settings.frontend_url.rstrip('/')}/?gmail=error"
            return RedirectResponse(url=target, status_code=status.HTTP_302_FOUND)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    async with session_provider.acquire() as session:
        repo = OAuthCredentialRepository(session, cipher)
        refresh_token = tokens.refresh_token
        if not refresh_token:
            refresh_token = await repo.get_decrypted_refresh_token(
                user_id=user_uuid,
                provider=OAuthProvider.GOOGLE_GMAIL,
                account_email=tokens.account_email,
            )
        if not refresh_token:
            if is_browser:
                target = f"{settings.frontend_url.rstrip('/')}/?gmail=error"
                return RedirectResponse(url=target, status_code=status.HTTP_302_FOUND)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "Google did not return a refresh_token. Please re-authorize with "
                    "offline consent."
                ),
            )

        await repo.upsert_credential(
            user_id=user_uuid,
            provider=OAuthProvider.GOOGLE_GMAIL,
            account_email=tokens.account_email,
            refresh_token=refresh_token,
            access_token=tokens.access_token,
            scopes=tokens.scopes,
            token_expires_at=tokens.expires_at,
        )

    logger.info(
        "google_gmail_oauth_connected",
        user_id=user_id_str,
        account_email=tokens.account_email,
        scope_count=len(tokens.scopes),
    )
    accept = request.headers.get("accept", "").lower()
    if "text/html" in accept and "application/json" not in accept:
        target = f"{settings.frontend_url.rstrip('/')}/?gmail=connected"
        return RedirectResponse(url=target, status_code=status.HTTP_302_FOUND)
    return JSONResponse(
        content={
            "status": "connected",
            "provider": OAuthProvider.GOOGLE_GMAIL.value,
            "user_id": user_id_str,
            "workspace_id": workspace_id_str,
            "account_email": tokens.account_email,
            "scopes": tokens.scopes,
        }
    )


@router.post("/api/v1/oauth/google/revoke")
async def google_oauth_revoke(
    user_id: uuid.UUID = Query(...),
    account_email: str | None = Query(default=None),
    _: None = Depends(_enforce_oauth_session_owner),
    oauth_service: GoogleOAuthService = Depends(get_google_oauth_service),
    session_provider: AsyncSessionProvider = Depends(get_session_provider),
    cipher: TokenCipher = Depends(get_token_cipher),
) -> dict[str, Any]:
    """Revoke Gmail OAuth2 tokens upstream and mark stored credentials revoked locally."""
    bind_request_context(user_id=str(user_id))
    token_to_revoke: str | None = None
    revoked_locally = False

    async with session_provider.acquire() as session:
        repo = OAuthCredentialRepository(session, cipher)
        active = await repo.get_active_credential(
            user_id=user_id,
            provider=OAuthProvider.GOOGLE_GMAIL,
            account_email=account_email,
        )
        if active is not None:
            token_to_revoke = active.refresh_token or active.access_token
            revoked_locally = await repo.revoke_credential(
                user_id=user_id,
                provider=OAuthProvider.GOOGLE_GMAIL,
                account_email=active.account_email,
            )

    upstream_revoked = (
        await oauth_service.revoke_token(token_to_revoke) if token_to_revoke else False
    )
    return {
        "status": "revoked" if revoked_locally else "not_found",
        "revoked_locally": revoked_locally,
        "revoked_upstream": upstream_revoked,
    }
