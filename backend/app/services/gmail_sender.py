"""RFC 2822 compliant Gmail API v1 sender with encrypted OAuth2 token refresh."""

from __future__ import annotations

import base64
import re
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from app.agents.profile_manager import AsyncSessionProvider
from app.core.config import Settings
from app.core.crypto import TokenCipher
from app.core.logging import get_logger
from app.db.repositories import DecryptedOAuthCredential, OAuthCredentialRepository
from app.domain.drafting import sanitize_plain_body
from app.domain.email_dispatch import (
    GmailSendResult,
    build_rfc2822_message,
    normalize_rfc_message_id,
)
from app.domain.enums import OAuthProvider
from app.domain.inbox_watcher import (
    InboxMessageSnapshot,
    extract_email_address_and_name,
    extract_recipient_emails,
)
from app.services.gmail_oauth import GoogleOAuthError, GoogleOAuthService

logger = get_logger(__name__)

_TOKEN_REFRESH_LEEWAY = timedelta(seconds=60)
_DSN_RECIPIENT_RE = re.compile(
    r"(?:final-recipient|original-recipient)\s*:\s*(?:rfc822\s*;\s*)?([^\s,;<>]+@[^\s,;<>]+)",
    re.IGNORECASE,
)


class GmailSenderError(RuntimeError):
    """Base error raised when sending or reading via the Gmail API fails."""


class GmailCredentialsMissingError(GmailSenderError):
    """Raised when the user has no active Gmail OAuth2 credential stored."""


class GmailAuthRevokedError(GmailSenderError):
    """Raised when the user's Gmail OAuth2 refresh token is revoked or invalid_grant."""


class MissingResumeAssetError(GmailSenderError):
    """Raised when resume attachment is enabled but no PDF is stored for the workspace."""


class GmailHistoryExpiredError(GmailSenderError):
    """Raised when Gmail historyId is too old (HTTP 404) and requires full thread sync."""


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


def _decode_gmail_b64(data: Any) -> str:
    if not isinstance(data, str) or not data.strip():
        return ""
    raw = data.strip()
    padded = raw + ("=" * (-len(raw) % 4))
    try:
        decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
    except Exception:
        return ""
    return decoded.decode("utf-8", errors="replace")


def _collect_mime_bodies(
    payload: dict[str, Any],
    *,
    plain_parts: list[str],
    html_parts: list[str],
    dsn_parts: list[str],
) -> None:
    mime_type = str(payload.get("mimeType") or "").strip().lower()
    body = payload.get("body")
    if isinstance(body, dict) and body.get("data"):
        decoded = _decode_gmail_b64(body.get("data"))
        if decoded:
            if mime_type == "message/delivery-status":
                dsn_parts.append(decoded)
            elif mime_type == "text/html":
                html_parts.append(decoded)
            else:
                plain_parts.append(decoded)

    parts = payload.get("parts")
    if isinstance(parts, list):
        for child in parts:
            if isinstance(child, dict):
                _collect_mime_bodies(
                    child,
                    plain_parts=plain_parts,
                    html_parts=html_parts,
                    dsn_parts=dsn_parts,
                )


def parse_gmail_message(raw_msg: dict[str, Any]) -> InboxMessageSnapshot:
    """Normalize a raw Gmail API message payload into an InboxMessageSnapshot."""
    msg_id = str(raw_msg.get("id") or "").strip()
    thread_id = str(raw_msg.get("threadId") or "").strip()
    if not msg_id or not thread_id:
        raise ValueError("Gmail message payload must contain id and threadId.")

    internal_dt: datetime | None = None
    raw_internal = raw_msg.get("internalDate")
    if raw_internal is not None:
        try:
            internal_dt = datetime.fromtimestamp(int(raw_internal) / 1000.0, tz=UTC)
        except (TypeError, ValueError, OSError):
            internal_dt = None

    payload = raw_msg.get("payload")
    headers: dict[str, str] = {}
    plain_parts: list[str] = []
    html_parts: list[str] = []
    dsn_parts: list[str] = []

    if isinstance(payload, dict):
        raw_headers = payload.get("headers")
        if isinstance(raw_headers, list):
            for item in raw_headers:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or "").strip()
                value = str(item.get("value") or "").strip()
                if name:
                    headers[name] = value
        _collect_mime_bodies(
            payload,
            plain_parts=plain_parts,
            html_parts=html_parts,
            dsn_parts=dsn_parts,
        )

    from_header = ""
    to_header = ""
    subject = ""
    rfc_msg_id: str | None = None
    for k, v in headers.items():
        lk = k.lower()
        if lk == "from":
            from_header = v
        elif lk == "to":
            to_header = v
        elif lk == "subject":
            subject = v
        elif lk == "message-id":
            rfc_msg_id = v

    sender_email, sender_name = extract_email_address_and_name(from_header)
    recipient_emails = extract_recipient_emails(to_header)
    snippet = str(raw_msg.get("snippet") or "").strip()

    body_text = "\n\n".join(p.strip() for p in plain_parts if p.strip())
    if not body_text and html_parts:
        body_text = sanitize_plain_body("\n\n".join(html_parts))
    if dsn_parts:
        dsn_blob = "\n".join(dsn_parts)
        body_text = f"{body_text}\n\n{dsn_blob}".strip() if body_text else dsn_blob
    if not body_text:
        body_text = snippet

    dsn_failed: list[str] = []
    seen_failed: set[str] = set()
    for dsn_block in [*dsn_parts, body_text]:
        for match in _DSN_RECIPIENT_RE.findall(dsn_block):
            norm = match.strip().lower()
            if norm and norm not in seen_failed:
                seen_failed.add(norm)
                dsn_failed.append(norm)

    label_ids = [str(lbl) for lbl in (raw_msg.get("labelIds") or []) if lbl]
    return InboxMessageSnapshot(
        gmail_message_id=msg_id,
        gmail_thread_id=thread_id,
        internal_date=internal_dt,
        sender_email=sender_email,
        sender_name=sender_name,
        recipient_emails=recipient_emails,
        subject=subject,
        rfc_message_id=rfc_msg_id,
        headers=headers,
        label_ids=label_ids,
        snippet=snippet,
        plain_body=body_text,
        dsn_failed_recipients=dsn_failed,
    )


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
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._sessions = session_provider
        self._cipher = cipher
        self._oauth = oauth_service
        self._api_base = gmail_api_base_url.rstrip("/")
        self._http_client = http_client
        self._clock = clock or (lambda: datetime.now(UTC))

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        session_provider: AsyncSessionProvider,
        oauth_service: GoogleOAuthService | None = None,
        http_client: httpx.AsyncClient | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> GmailAPIClient:
        """Build GmailAPIClient from application Settings."""
        return cls(
            session_provider=session_provider,
            cipher=TokenCipher.from_settings(settings),
            oauth_service=oauth_service
            or GoogleOAuthService.from_settings(settings, http_client=http_client),
            gmail_api_base_url=settings.gmail_api_base_url,
            http_client=http_client,
            clock=clock,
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

        current = _ensure_utc(now or self._clock())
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

    async def get_profile(
        self,
        *,
        user_id: uuid.UUID,
        account_email: str | None = None,
    ) -> tuple[str, str | None]:
        """Fetch the authenticated user's Gmail emailAddress and current historyId."""
        cred, access_token = await self._load_and_ensure_access_token(
            user_id=user_id,
            account_email=account_email,
        )
        resp = await self._request(
            "GET",
            "/users/me/profile",
            access_token=access_token,
        )
        if resp.status_code == 401:
            _, access_token = await self._load_and_ensure_access_token(
                user_id=user_id,
                account_email=cred.account_email,
                force_refresh=True,
            )
            resp = await self._request(
                "GET",
                "/users/me/profile",
                access_token=access_token,
            )
        if resp.status_code >= 400:
            raise GmailSenderError(f"Gmail profile lookup failed (HTTP {resp.status_code}).")
        try:
            data = resp.json() if resp.content else {}
        except ValueError as exc:
            raise GmailSenderError("Gmail profile returned non-JSON payload.") from exc
        if not isinstance(data, dict):
            raise GmailSenderError("Unexpected Gmail profile response payload.")
        email_addr = str(data.get("emailAddress") or cred.account_email).strip().lower()
        history_raw = data.get("historyId")
        history_id = str(history_raw).strip() if history_raw is not None else None
        return email_addr, (history_id or None)

    async def list_history(
        self,
        *,
        user_id: uuid.UUID,
        start_history_id: str,
        account_email: str | None = None,
        history_types: Sequence[str] = ("messageAdded",),
        max_pages: int = 25,
    ) -> tuple[set[str], str | None]:
        """Poll Gmail history.list since `start_history_id`, returning touched threadIds."""
        cred, access_token = await self._load_and_ensure_access_token(
            user_id=user_id,
            account_email=account_email,
        )
        touched_threads: set[str] = set()
        latest_history_id: str | None = start_history_id
        page_token: str | None = None
        truncated = False

        page_cap = max(1, max_pages)
        for page_idx in range(page_cap):
            params: list[tuple[str, str | int | float | bool | None]] = [
                ("startHistoryId", start_history_id),
                ("maxResults", 100),
            ]
            for ht in history_types:
                params.append(("historyTypes", ht))
            if page_token:
                params.append(("pageToken", page_token))

            resp = await self._request(
                "GET",
                "/users/me/history",
                access_token=access_token,
                params=params,
            )
            if resp.status_code == 401:
                _, access_token = await self._load_and_ensure_access_token(
                    user_id=user_id,
                    account_email=cred.account_email,
                    force_refresh=True,
                )
                resp = await self._request(
                    "GET",
                    "/users/me/history",
                    access_token=access_token,
                    params=params,
                )
            if resp.status_code == 404:
                raise GmailHistoryExpiredError(
                    f"Gmail historyId {start_history_id} expired (HTTP 404)."
                )
            if resp.status_code >= 400:
                raise GmailSenderError(f"Gmail history.list failed (HTTP {resp.status_code}).")
            try:
                data = resp.json() if resp.content else {}
            except ValueError as exc:
                raise GmailSenderError("Gmail history.list returned non-JSON payload.") from exc
            if not isinstance(data, dict):
                raise GmailSenderError("Unexpected Gmail history.list response payload.")

            if data.get("historyId") is not None:
                latest_history_id = str(data["historyId"]).strip() or latest_history_id

            for record in data.get("history") or []:
                if not isinstance(record, dict):
                    continue
                for added in record.get("messagesAdded") or []:
                    if not isinstance(added, dict):
                        continue
                    msg = added.get("message")
                    if isinstance(msg, dict) and msg.get("threadId"):
                        touched_threads.add(str(msg["threadId"]).strip())
                for msg in record.get("messages") or []:
                    if isinstance(msg, dict) and msg.get("threadId"):
                        touched_threads.add(str(msg["threadId"]).strip())

            next_token = data.get("nextPageToken")
            if not next_token:
                break
            if page_idx + 1 >= page_cap:
                truncated = True
                break
            page_token = str(next_token)

        if truncated:
            raise GmailHistoryExpiredError(
                "Gmail history.list exceeded max_pages; falling back to full thread sync."
            )

        return touched_threads, latest_history_id

    async def get_thread(
        self,
        *,
        user_id: uuid.UUID,
        gmail_thread_id: str,
        account_email: str | None = None,
        fmt: str = "metadata",
    ) -> dict[str, Any]:
        """Fetch Gmail thread metadata or full messages for threading or watcher inspection."""
        cred, access_token = await self._load_and_ensure_access_token(
            user_id=user_id,
            account_email=account_email,
        )
        resp = await self._request(
            "GET",
            f"/users/me/threads/{gmail_thread_id}",
            access_token=access_token,
            params=[("format", fmt)],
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
                params=[("format", fmt)],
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
