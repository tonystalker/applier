"""Google OAuth2 authorization, token exchange, refresh, and CASA-ready revocation."""

from __future__ import annotations

import json
import secrets
from abc import ABC, abstractmethod
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import httpx
from pydantic import BaseModel, ConfigDict, Field
from redis.asyncio import Redis

from app.core.config import Settings
from app.core.logging import get_logger

logger = get_logger(__name__)


class GoogleOAuthError(RuntimeError):
    """Raised when Google OAuth2 authorization, exchange, or refresh fails."""

    def __init__(self, message: str, *, error_code: str | None = None) -> None:
        super().__init__(message)
        self.error_code = error_code


class GoogleOAuthTokens(BaseModel):
    """Validated tokens and Gmail profile address returned by Google OAuth2 exchange."""

    model_config = ConfigDict(extra="forbid")

    account_email: str
    access_token: str
    refresh_token: str | None = None
    expires_at: datetime | None = None
    scopes: list[str] = Field(default_factory=list)


class RefreshedAccessToken(BaseModel):
    """Refreshed Google OAuth2 access token payload."""

    model_config = ConfigDict(extra="forbid")

    access_token: str
    expires_at: datetime | None = None
    scopes: list[str] = Field(default_factory=list)


class GoogleOAuthStateStore(ABC):
    """Single-use CSRF state store dedicated to Google OAuth2 authorization flows."""

    @abstractmethod
    async def create_state(
        self,
        *,
        user_id: str,
        workspace_id: str | None = None,
        ttl_seconds: int = 600,
    ) -> str:
        """Issue a single-use CSRF state token bound to user_id and optional workspace_id."""

    @abstractmethod
    async def consume_state(self, state: str) -> tuple[str, str | None] | None:
        """Atomically consume a CSRF state token, returning (user_id, workspace_id) or None."""


class RedisGoogleOAuthStateStore(GoogleOAuthStateStore):
    """Redis-backed single-use CSRF state store using atomic GETDEL."""

    def __init__(self, redis_client: Redis, *, key_prefix: str = "") -> None:
        self._redis = redis_client
        self._prefix = key_prefix

    def _k(self, key: str) -> str:
        return f"{self._prefix}{key}"

    async def create_state(
        self,
        *,
        user_id: str,
        workspace_id: str | None = None,
        ttl_seconds: int = 600,
    ) -> str:
        state = secrets.token_urlsafe(24)
        payload = json.dumps(
            {"user_id": user_id, "workspace_id": workspace_id, "provider": "google_gmail"}
        )
        await self._redis.set(self._k(f"oauth:google:state:{state}"), payload, ex=ttl_seconds)
        return state

    async def consume_state(self, state: str) -> tuple[str, str | None] | None:
        raw = await self._redis.getdel(self._k(f"oauth:google:state:{state}"))
        if not raw:
            return None
        data: dict[str, Any] = json.loads(raw)
        if data.get("provider") != "google_gmail":
            return None
        user_id = str(data["user_id"])
        ws_raw = data.get("workspace_id")
        return user_id, (str(ws_raw) if ws_raw is not None else None)


class InMemoryGoogleOAuthStateStore(GoogleOAuthStateStore):
    """In-memory single-use CSRF state store for isolated tests."""

    def __init__(self) -> None:
        self._states: dict[str, tuple[str, str | None]] = {}

    async def create_state(
        self,
        *,
        user_id: str,
        workspace_id: str | None = None,
        ttl_seconds: int = 600,
    ) -> str:
        del ttl_seconds
        state = secrets.token_urlsafe(24)
        self._states[state] = (user_id, workspace_id)
        return state

    async def consume_state(self, state: str) -> tuple[str, str | None] | None:
        return self._states.pop(state, None)


class GoogleOAuthService:
    """Handles minimal-scope Google OAuth2 authorization, token exchange, and refresh."""

    def __init__(
        self,
        *,
        client_id: str | None,
        client_secret: str | None,
        redirect_uri: str,
        scopes: list[str] | None = None,
        auth_url: str = "https://accounts.google.com/o/oauth2/v2/auth",
        token_url: str = "https://oauth2.googleapis.com/token",
        revoke_url: str = "https://oauth2.googleapis.com/revoke",
        gmail_api_base_url: str = "https://gmail.googleapis.com/gmail/v1",
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._client_id = (client_id or "").strip()
        self._client_secret = (client_secret or "").strip()
        self._redirect_uri = redirect_uri.strip()
        self._scopes = list(
            scopes
            or [
                "https://www.googleapis.com/auth/gmail.send",
                "https://www.googleapis.com/auth/gmail.readonly",
            ]
        )
        self._auth_url = auth_url.rstrip("?")
        self._token_url = token_url
        self._revoke_url = revoke_url
        self._gmail_api_base_url = gmail_api_base_url.rstrip("/")
        self._http_client = http_client

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> GoogleOAuthService:
        """Build GoogleOAuthService from application Settings."""
        return cls(
            client_id=settings.google_client_id,
            client_secret=(
                settings.google_client_secret.get_secret_value()
                if settings.google_client_secret
                else None
            ),
            redirect_uri=settings.google_redirect_uri,
            scopes=settings.gmail_oauth_scopes,
            auth_url=settings.google_oauth_auth_url,
            token_url=settings.google_oauth_token_url,
            revoke_url=settings.google_oauth_revoke_url,
            gmail_api_base_url=settings.gmail_api_base_url,
            http_client=http_client,
        )

    @property
    def scopes(self) -> list[str]:
        return list(self._scopes)

    def _assert_configured(self) -> None:
        if not self._client_id or not self._client_secret or not self._redirect_uri:
            raise GoogleOAuthError(
                "Google OAuth2 credentials (GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET / "
                "GOOGLE_REDIRECT_URI) are not configured."
            )

    def build_authorization_url(
        self,
        *,
        state: str,
        login_hint: str | None = None,
        scopes: Sequence[str] | None = None,
    ) -> str:
        """Construct the minimal-scope Google OAuth2 consent URL with offline access."""
        self._assert_configured()
        effective_scopes = list(scopes) if scopes is not None else self._scopes
        params: dict[str, str] = {
            "client_id": self._client_id,
            "redirect_uri": self._redirect_uri,
            "response_type": "code",
            "scope": " ".join(effective_scopes),
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "true",
            "state": state,
        }
        if login_hint and login_hint.strip():
            params["login_hint"] = login_hint.strip()
        return f"{self._auth_url}?{urlencode(params)}"

    async def _post_form(self, url: str, data: dict[str, str]) -> httpx.Response:
        try:
            if self._http_client is not None:
                return await self._http_client.post(url, data=data)
            async with httpx.AsyncClient(timeout=15.0) as client:
                return await client.post(url, data=data)
        except httpx.HTTPError as exc:
            raise GoogleOAuthError(
                f"Google OAuth HTTP request failed ({type(exc).__name__}).",
                error_code="http_transport_error",
            ) from exc

    async def _get_json(self, url: str, *, access_token: str) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {access_token}"}
        try:
            if self._http_client is not None:
                resp = await self._http_client.get(url, headers=headers)
            else:
                async with httpx.AsyncClient(timeout=15.0) as client:
                    resp = await client.get(url, headers=headers)
        except httpx.HTTPError as exc:
            raise GoogleOAuthError(
                f"Failed to fetch Gmail profile ({type(exc).__name__}).",
                error_code="profile_fetch_failed",
            ) from exc
        if resp.status_code >= 400:
            raise GoogleOAuthError(
                f"Failed to fetch Gmail profile (HTTP {resp.status_code}).",
                error_code="profile_fetch_failed",
            )
        try:
            parsed = resp.json()
        except ValueError as exc:
            raise GoogleOAuthError(
                "Unexpected non-JSON Gmail profile payload.",
                error_code="profile_fetch_failed",
            ) from exc
        if not isinstance(parsed, dict):
            raise GoogleOAuthError("Unexpected Gmail profile payload.")
        return parsed

    @staticmethod
    def _safe_json_dict(resp: httpx.Response) -> dict[str, Any]:
        if not resp.content:
            return {}
        try:
            parsed = resp.json()
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}

    @staticmethod
    def _parse_expires_at(expires_in_raw: Any) -> datetime | None:
        if expires_in_raw is None:
            return None
        try:
            seconds = int(expires_in_raw)
        except (TypeError, ValueError):
            return None
        return datetime.now(UTC) + timedelta(seconds=max(0, seconds))

    async def exchange_code(self, *, code: str) -> GoogleOAuthTokens:
        """Exchange an authorization code for encrypted-ready tokens and Gmail emailAddress."""
        self._assert_configured()
        resp = await self._post_form(
            self._token_url,
            {
                "code": code,
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "redirect_uri": self._redirect_uri,
                "grant_type": "authorization_code",
            },
        )
        payload = self._safe_json_dict(resp)
        if resp.status_code >= 400 or not payload or payload.get("error"):
            err_code = str(payload.get("error") or f"http_{resp.status_code}")
            raise GoogleOAuthError(
                f"Google OAuth token exchange failed ({err_code}).",
                error_code=err_code,
            )

        access_token = str(payload.get("access_token") or "").strip()
        if not access_token:
            raise GoogleOAuthError("Google OAuth response omitted access_token.")

        refresh_raw = payload.get("refresh_token")
        refresh_token = str(refresh_raw).strip() if refresh_raw else None
        raw_scope = str(payload.get("scope") or "").strip()
        scopes = raw_scope.split() if raw_scope else list(self._scopes)
        expires_at = self._parse_expires_at(payload.get("expires_in"))

        profile = await self._get_json(
            f"{self._gmail_api_base_url}/users/me/profile",
            access_token=access_token,
        )
        account_email = str(profile.get("emailAddress") or "").strip().lower()
        if not account_email or "@" not in account_email:
            raise GoogleOAuthError("Gmail profile response omitted emailAddress.")

        return GoogleOAuthTokens(
            account_email=account_email,
            access_token=access_token,
            refresh_token=refresh_token,
            expires_at=expires_at,
            scopes=scopes,
        )

    async def refresh_access_token(self, refresh_token: str) -> RefreshedAccessToken:
        """Refresh an expired Gmail OAuth2 access token using the stored refresh token."""
        self._assert_configured()
        resp = await self._post_form(
            self._token_url,
            {
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
        )
        payload = self._safe_json_dict(resp)
        if resp.status_code >= 400 or not payload or payload.get("error"):
            err_code = str(payload.get("error") or f"http_{resp.status_code}")
            raise GoogleOAuthError(
                f"Google OAuth token refresh failed ({err_code}).",
                error_code=err_code,
            )

        access_token = str(payload.get("access_token") or "").strip()
        if not access_token:
            raise GoogleOAuthError("Google OAuth refresh response omitted access_token.")

        raw_scope = str(payload.get("scope") or "").strip()
        scopes = raw_scope.split() if raw_scope else list(self._scopes)
        return RefreshedAccessToken(
            access_token=access_token,
            expires_at=self._parse_expires_at(payload.get("expires_in")),
            scopes=scopes,
        )

    async def revoke_token(self, token: str) -> bool:
        """Revoke an OAuth2 refresh or access token at Google's revocation endpoint."""
        if not token or not token.strip():
            return False
        resp = await self._post_form(self._revoke_url, {"token": token.strip()})
        if resp.status_code in (200, 204):
            return True
        logger.warning("google_oauth_revoke_non_200", status_code=resp.status_code)
        return False
