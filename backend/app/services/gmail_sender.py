"""RFC 2822 compliant Gmail API v1 sender with encrypted OAuth2 token refresh."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from app.agents.profile_manager import AsyncSessionProvider
from app.core.config import Settings
from app.core.crypto import TokenCipher
from app.core.logging import get_logger
from app.db.repositories import DecryptedOAuthCredential, OAuthCredentialRepository
from app.domain.email_dispatch import (
    GmailSendResult,
    build_rfc2822_message,
    normalize_rfc_message_id,
)
from app.domain.enums import OAuthProvider
from app.services.gmail_oauth import GoogleOAuthError, GoogleOAuthService

logger = get_logger(__name__)

_TOKEN_REFRESH_LEEWAY = timedelta(seconds=60)


class GmailSenderError(RuntimeError):
    """Base error raised when sending or reading via the Gmail API fails."""


class GmailCredentialsMissingError(GmailSenderError):
    """Raised when the user has no active Gmail OAuth2 credential stored."""


class GmailAuthRevokedError(GmailSenderError):
    """Raised when the user's Gmail OAuth2 refresh token is revoked or invalid_grant."""


class MissingResumeAssetError(GmailSenderError):
    """Raised when resume attachment is enabled but no PDF is stored for the workspace."""


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _extract_header(headers_list: Any, target_name: str) -> str | None:
    if not isinstance(headers_list, list):
        return None
    lowered = target_name.lower()
    for item in headers_list:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip().lower()
        if name == lowered:
            val = str(item.get("value") or "").strip()
            if val:
                return val
    return None


class GmailAPIClient:
    """Sends plain-text RFC 2822 emails (+ optional PDF) via the user's real Gmail account."""

    def __init__(
        self,
        *,
        session_provider: AsyncSessionProvider,
        cipher: TokenCipher,
        oauth_service: GoogleOAuthService,
        gmail_api_base_url: str = "https://gmail.googleapis.com/gmail/v1",
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._sessions = session_provider
        self._cipher = cipher
        self._oauth = oauth_service
        self._api_base = gmail_api_base_url.rstrip("/")
        self._http_client = http_client

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        session_provider: AsyncSessionProvider,
        oauth_service: GoogleOAuthService | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> GmailAPIClient:
        """Build GmailAPIClient from application Settings."""
        return cls(
            session_provider=session_provider,
            cipher=TokenCipher.from_settings(settings),
            oauth_service=oauth_service
            or GoogleOAuthService.from_settings(settings, http_client=http_client),
            gmail_api_base_url=settings.gmail_api_base_url,
            http_client=http_client,
        )

    async def _request(
        self,
        method: str,
        path: str,
        *,
        access_token: str,
        json_body: dict[str, Any] | None = None,
        params: list[tuple[str, str | int | float | bool | None]] | None = None,
    ) -> httpx.Response:
        url = f"{self._api_base}{path}"
        headers = {"Authorization": f"Bearer {access_token}"}
        try:
            if self._http_client is not None:
                return await self._http_client.request(
                    method, url, headers=headers, json=json_body, params=params
                )
            async with httpx.AsyncClient(timeout=20.0) as client:
                return await client.request(
                    method, url, headers=headers, json=json_body, params=params
                )
        except httpx.HTTPError as exc:
            raise GmailSenderError(f"Gmail API HTTP transport error: {type(exc).__name__}") from exc

    async def _load_and_ensure_access_token(
        self,
        *,
        user_id: uuid.UUID,
        account_email: str | None = None,
        force_refresh: bool = False,
        now: datetime | None = None,
    ) -> tuple[DecryptedOAuthCredential, str]:
        async with self._sessions.acquire() as session:
            repo = OAuthCredentialRepository(session, self._cipher)
            cred = await repo.get_active_credential(
                user_id=user_id,
                provider=OAuthProvider.GOOGLE_GMAIL,
                account_email=account_email,
            )
        if cred is None:
            raise GmailCredentialsMissingError(
                f"No active Gmail OAuth2 credential found for user {user_id}."
            )

        current = _ensure_utc(now or datetime.now(UTC))
        assert current is not None
        expires_at = _ensure_utc(cred.token_expires_at)
        needs_refresh = (
            force_refresh
            or not cred.access_token
            or expires_at is None
            or expires_at <= (current + _TOKEN_REFRESH_LEEWAY)
        )
        if not needs_refresh and cred.access_token:
            return cred, cred.access_token

        try:
            refreshed = await self._oauth.refresh_access_token(cred.refresh_token)
        except GoogleOAuthError as exc:
            if exc.error_code == "invalid_grant":
                async with self._sessions.acquire() as session:
                    await OAuthCredentialRepository(session, self._cipher).revoke_credential(
                        user_id=user_id,
                        provider=OAuthProvider.GOOGLE_GMAIL,
                        account_email=cred.account_email,
                    )
                raise GmailAuthRevokedError(
                    "Gmail OAuth2 refresh token was revoked (invalid_grant)."
                ) from exc
            raise GmailSenderError(f"Failed to refresh Gmail access token: {exc}") from exc

        async with self._sessions.acquire() as session:
            await OAuthCredentialRepository(session, self._cipher).update_access_token(
                user_id=user_id,
                provider=OAuthProvider.GOOGLE_GMAIL,
                account_email=cred.account_email,
                access_token=refreshed.access_token,
                token_expires_at=refreshed.expires_at,
            )
        return cred, refreshed.access_token

    async def _fetch_authoritative_message_id(
        self,
        *,
        gmail_message_id: str,
        access_token: str,
        fallback_message_id: str,
    ) -> str:
        try:
            resp = await self._request(
                "GET",
                f"/users/me/messages/{gmail_message_id}",
                access_token=access_token,
                params=[("format", "metadata"), ("metadataHeaders", "Message-ID")],
            )
        except GmailSenderError:
            return fallback_message_id

        if resp.status_code >= 400:
            return fallback_message_id

        try:
            data = resp.json() if resp.content else {}
        except ValueError:
            return fallback_message_id
        if not isinstance(data, dict):
            return fallback_message_id
        payload = data.get("payload")
        if not isinstance(payload, dict):
            return fallback_message_id
        raw_msg_id = _extract_header(payload.get("headers"), "Message-ID")
        if not raw_msg_id:
            return fallback_message_id
        try:
            return normalize_rfc_message_id(raw_msg_id)
        except ValueError:
            return fallback_message_id

    async def send_message(
        self,
        *,
        user_id: uuid.UUID,
        to_email: str,
        subject: str,
        plain_body: str,
        from_name: str | None = None,
        account_email: str | None = None,
        gmail_thread_id: str | None = None,
        in_reply_to: str | None = None,
        references_header: str | None = None,
        attachment_filename: str | None = None,
        attachment_bytes: bytes | None = None,
        now: datetime | None = None,
    ) -> GmailSendResult:
        """Build an RFC 2822 MIME message and dispatch it via Gmail API v1."""
        cred, access_token = await self._load_and_ensure_access_token(
            user_id=user_id,
            account_email=account_email,
            now=now,
        )

        raw_b64, fallback_msg_id = build_rfc2822_message(
            from_email=cred.account_email,
            from_name=from_name,
            to_email=to_email,
            subject=subject,
            plain_body=plain_body,
            in_reply_to=in_reply_to,
            references_header=references_header,
            attachment_filename=attachment_filename,
            attachment_bytes=attachment_bytes,
        )

        body: dict[str, Any] = {"raw": raw_b64}
        if gmail_thread_id and gmail_thread_id.strip():
            body["threadId"] = gmail_thread_id.strip()

        resp = await self._request(
            "POST",
            "/users/me/messages/send",
            access_token=access_token,
            json_body=body,
        )
        if resp.status_code == 401:
            cred, access_token = await self._load_and_ensure_access_token(
                user_id=user_id,
                account_email=cred.account_email,
                force_refresh=True,
                now=now,
            )
            resp = await self._request(
                "POST",
                "/users/me/messages/send",
                access_token=access_token,
                json_body=body,
            )

        if resp.status_code >= 400:
            raise GmailSenderError(f"Gmail messages.send failed (HTTP {resp.status_code}).")

        try:
            sent_data = resp.json() if resp.content else {}
        except ValueError as exc:
            raise GmailSenderError("Gmail messages.send returned non-JSON payload.") from exc
        if not isinstance(sent_data, dict):
            raise GmailSenderError("Unexpected Gmail messages.send response payload.")

        gm_msg_id = str(sent_data.get("id") or "").strip()
        gm_thread_id = str(sent_data.get("threadId") or gmail_thread_id or "").strip()
        if not gm_msg_id or not gm_thread_id:
            raise GmailSenderError("Gmail messages.send omitted id or threadId.")

        authoritative_rfc_id = await self._fetch_authoritative_message_id(
            gmail_message_id=gm_msg_id,
            access_token=access_token,
            fallback_message_id=fallback_msg_id,
        )
        label_ids = [str(lbl) for lbl in (sent_data.get("labelIds") or []) if lbl]

        logger.info(
            "gmail_message_sent",
            user_id=str(user_id),
            gmail_message_id=gm_msg_id,
            gmail_thread_id=gm_thread_id,
            has_attachment=attachment_bytes is not None,
            in_thread_reply=bool(gmail_thread_id),
        )
        return GmailSendResult(
            gmail_message_id=gm_msg_id,
            gmail_thread_id=gm_thread_id,
            rfc_message_id_header=authoritative_rfc_id,
            label_ids=label_ids,
        )

    async def get_thread(
        self,
        *,
        user_id: uuid.UUID,
        gmail_thread_id: str,
        account_email: str | None = None,
    ) -> dict[str, Any]:
        """Fetch Gmail thread metadata/messages for threading or watcher inspection."""
        cred, access_token = await self._load_and_ensure_access_token(
            user_id=user_id,
            account_email=account_email,
        )
        resp = await self._request(
            "GET",
            f"/users/me/threads/{gmail_thread_id}",
            access_token=access_token,
            params=[("format", "metadata")],
        )
        if resp.status_code == 401:
            _, access_token = await self._load_and_ensure_access_token(
                user_id=user_id,
                account_email=cred.account_email,
                force_refresh=True,
            )
            resp = await self._request(
                "GET",
                f"/users/me/threads/{gmail_thread_id}",
                access_token=access_token,
                params=[("format", "metadata")],
            )
        if resp.status_code >= 400:
            raise GmailSenderError(f"Gmail threads.get failed (HTTP {resp.status_code}).")
        try:
            data = resp.json() if resp.content else {}
        except ValueError as exc:
            raise GmailSenderError("Gmail threads.get returned non-JSON payload.") from exc
        if not isinstance(data, dict):
            raise GmailSenderError("Unexpected Gmail threads.get response payload.")
        return data
