"""Slack ChannelAdapter: OAuth 2.0 multi-workspace install, Events API, and Block Kit cards."""

from __future__ import annotations

import hashlib
import hmac
import re
import time
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import urlencode

import httpx

from app.adapters.base import ChannelAdapter, ChannelAdapterError
from app.core.config import Settings
from app.core.logging import get_logger
from app.domain.channels import (
    AttachmentType,
    CardActionButton,
    ChannelType,
    InboundAttachment,
    InboundEventKind,
    NormalizedInboundEvent,
    OutboundCard,
    OutboundReceipt,
    highlight_text_spans,
)

logger = get_logger(__name__)

_DEFAULT_SLACK_SCOPES = [
    "chat:write",
    "im:history",
    "im:read",
    "im:write",
    "files:read",
    "commands",
    "users:read",
]


_SLACK_URL_RE = re.compile(r"<(https?://[^|>]+)(?:\|[^>]*)?>")
_SLACK_MAILTO_RE = re.compile(r"<mailto:([^|>]+)(?:\|[^>]*)?>")
_ALLOWED_SLACK_SUBTYPES = {None, "file_share", "thread_broadcast"}
_SLACK_SECTION_TEXT_LIMIT = 3000


def _get_header_ci(headers: Mapping[str, str], name: str) -> str | None:
    target = name.lower()
    for key, value in headers.items():
        if key.lower() == target:
            return value
    return None


def _escape_slack_mrkdwn(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _unescape_slack_text(text: str) -> str:
    """Convert Slack mrkdwn URL wrappers and HTML entities into clean plain text."""
    unwrapped = _SLACK_URL_RE.sub(r"\1", text)
    unwrapped = _SLACK_MAILTO_RE.sub(r"\1", unwrapped)
    return unwrapped.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")


def _split_slack_section_chunks(text: str, limit: int = _SLACK_SECTION_TEXT_LIMIT) -> list[str]:
    """Split text into <=3000-char chunks at newline/space boundaries for Block Kit sections."""
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    remaining = text
    while len(remaining) > limit:
        split_at = remaining.rfind("\n", 0, limit)
        if split_at <= 0:
            split_at = remaining.rfind(" ", 0, limit)
        if split_at <= 0:
            split_at = limit
        chunks.append(remaining[:split_at].rstrip())
        remaining = remaining[split_at:].lstrip()
    if remaining:
        chunks.append(remaining)
    return chunks


def _classify_slack_file(file_obj: dict[str, Any]) -> AttachmentType:
    mime = str(file_obj.get("mimetype") or "").lower()
    filetype = str(file_obj.get("filetype") or "").lower()
    name = str(file_obj.get("name") or "").lower()

    audio_exts = (".ogg", ".oga", ".opus", ".mp3", ".m4a", ".wav", ".webm", ".flac")
    if (
        mime.startswith("audio/")
        or filetype in {"ogg", "oga", "opus", "mp3", "m4a", "wav", "webm", "flac"}
        or name.endswith(audio_exts)
    ):
        return AttachmentType.AUDIO
    if mime == "application/pdf" or filetype == "pdf" or name.endswith(".pdf"):
        return AttachmentType.PDF
    if mime.startswith("image/"):
        return AttachmentType.IMAGE
    return AttachmentType.OTHER


class SlackAdapter(ChannelAdapter):
    """Production Slack adapter supporting multi-workspace OAuth 2.0 and Block Kit."""

    channel = ChannelType.SLACK

    def __init__(
        self,
        *,
        signing_secret: str | None = None,
        client_id: str | None = None,
        client_secret: str | None = None,
        redirect_uri: str = "http://localhost:8000/api/v1/oauth/slack/callback",
        default_bot_token: str | None = None,
        api_base_url: str = "https://slack.com/api",
        http_client: httpx.AsyncClient | None = None,
        clock: Callable[[], float] | None = None,
        max_signature_age_seconds: int = 300,
    ) -> None:
        self._signing_secret = (signing_secret or "").strip()
        self._client_id = (client_id or "").strip()
        self._client_secret = (client_secret or "").strip()
        self._redirect_uri = redirect_uri
        self._default_bot_token = (default_bot_token or "").strip() or None
        self._api_base_url = api_base_url.rstrip("/")
        self._http_client = http_client
        self._clock = clock or time.time
        self._max_signature_age_seconds = max_signature_age_seconds

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> SlackAdapter:
        """Build SlackAdapter from application Settings."""
        return cls(
            signing_secret=(
                settings.slack_signing_secret.get_secret_value()
                if settings.slack_signing_secret
                else None
            ),
            client_id=settings.slack_client_id,
            client_secret=(
                settings.slack_client_secret.get_secret_value()
                if settings.slack_client_secret
                else None
            ),
            redirect_uri=settings.slack_redirect_uri,
            http_client=http_client,
        )

    def verify_signature(self, headers: Mapping[str, str], raw_body: bytes) -> bool:
        """Verify X-Slack-Signature (v0 HMAC-SHA256) and timestamp replay window."""
        if not self._signing_secret:
            return False

        signature = _get_header_ci(headers, "X-Slack-Signature")
        timestamp_raw = _get_header_ci(headers, "X-Slack-Request-Timestamp")
        if not signature or not timestamp_raw:
            return False

        try:
            timestamp = int(timestamp_raw)
        except ValueError:
            return False

        if abs(self._clock() - timestamp) > self._max_signature_age_seconds:
            return False

        basestring = f"v0:{timestamp}:".encode() + raw_body
        digest = hmac.new(
            self._signing_secret.encode("utf-8"),
            basestring,
            hashlib.sha256,
        ).hexdigest()
        expected = f"v0={digest}"
        return hmac.compare_digest(expected, signature)

    def build_oauth_install_url(
        self,
        *,
        state: str,
        redirect_uri: str | None = None,
        scopes: list[str] | None = None,
    ) -> str:
        """Generate the Slack OAuth v2 workspace installation URL."""
        if not self._client_id:
            raise ChannelAdapterError("SLACK_CLIENT_ID is not configured.")
        params = {
            "client_id": self._client_id,
            "scope": ",".join(scopes or _DEFAULT_SLACK_SCOPES),
            "redirect_uri": redirect_uri or self._redirect_uri,
            "state": state,
        }
        return f"https://slack.com/oauth/v2/authorize?{urlencode(params)}"

    async def exchange_oauth_code(
        self,
        *,
        code: str,
        redirect_uri: str | None = None,
    ) -> dict[str, Any]:
        """Exchange a Slack OAuth v2 temporary authorization code for workspace tokens."""
        if not self._client_id or not self._client_secret:
            raise ChannelAdapterError("SLACK_CLIENT_ID and SLACK_CLIENT_SECRET must be set.")

        url = f"{self._api_base_url}/oauth.v2.access"
        form_data = {
            "client_id": self._client_id,
            "client_secret": self._client_secret,
            "code": code,
            "redirect_uri": redirect_uri or self._redirect_uri,
        }

        data = await self._post_form(url, form_data)
        if not data.get("ok"):
            err = data.get("error", "unknown")
            raise ChannelAdapterError(f"Slack OAuth exchange failed: {err}")

        team = data.get("team") or {}
        result: dict[str, Any] = {
            "team_id": str(team.get("id") or ""),
            "team_name": str(team.get("name") or ""),
            "bot_user_id": str(data.get("bot_user_id") or ""),
            "access_token": str(data.get("access_token") or ""),
            "scopes": [s.strip() for s in str(data.get("scope") or "").split(",") if s.strip()],
        }
        authed_user_id = str((data.get("authed_user") or {}).get("id") or "").strip()
        if authed_user_id:
            result["authed_user_id"] = authed_user_id
        return result

    def parse_webhook(
        self,
        payload: dict[str, Any],
        *,
        tenant_id: str,
        workspace_id: str | None = None,
    ) -> NormalizedInboundEvent | None:
        """Normalize Slack Events API or Interactive block_actions payloads."""
        payload_type = payload.get("type")

        if payload_type == "block_actions":
            return self._parse_block_action(payload, tenant_id=tenant_id, workspace_id=workspace_id)

        if payload_type != "event_callback":
            return None

        event = payload.get("event")
        if not isinstance(event, dict):
            return None

        # Prevent feedback loops from bot echoes or non-user message subtypes.
        subtype = event.get("subtype")
        if event.get("bot_id") or subtype not in _ALLOWED_SLACK_SUBTYPES:
            return None

        event_type = event.get("type")
        if event_type not in {"message", "app_mention"}:
            return None

        external_user_id = str(event.get("user") or "").strip()
        chat_id = str(event.get("channel") or "").strip()
        if not external_user_id or not chat_id:
            return None

        files_raw = event.get("files") or []
        attachments: list[InboundAttachment] = []
        for file_obj in files_raw:
            if not isinstance(file_obj, dict):
                continue
            attachments.append(
                InboundAttachment(
                    attachment_id=str(file_obj.get("id") or "") or None,
                    type=_classify_slack_file(file_obj),
                    filename=str(file_obj.get("name") or "") or None,
                    mime_type=str(file_obj.get("mimetype") or "") or None,
                    url=str(
                        file_obj.get("url_private_download") or file_obj.get("url_private") or ""
                    )
                    or None,
                    file_id=str(file_obj.get("id") or "") or None,
                    size_bytes=(
                        int(file_obj["size"]) if isinstance(file_obj.get("size"), int) else None
                    ),
                )
            )

        event_id = str(
            payload.get("event_id") or event.get("client_msg_id") or event.get("ts") or ""
        )
        if not event_id:
            return None

        ts = str(event.get("ts") or "") or None
        thread_ts = str(event.get("thread_ts") or "") or None

        return NormalizedInboundEvent(
            event_id=event_id,
            channel=ChannelType.SLACK,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            external_user_id=external_user_id,
            external_team_id=str(payload.get("team_id") or "") or None,
            chat_id=chat_id,
            thread_id=thread_ts,
            message_id=ts,
            kind=InboundEventKind.MESSAGE,
            text=_unescape_slack_text(str(event.get("text") or "")),
            attachments=attachments,
            metadata={"slack_event_type": event_type},
        )

    def _parse_block_action(
        self,
        payload: dict[str, Any],
        *,
        tenant_id: str,
        workspace_id: str | None,
    ) -> NormalizedInboundEvent | None:
        actions = payload.get("actions") or []
        if not actions or not isinstance(actions[0], dict):
            return None

        action = actions[0]
        user = payload.get("user") or {}
        team = payload.get("team") or {}
        channel = payload.get("channel") or {}
        container = payload.get("container") or {}
        message = payload.get("message") or {}

        external_user_id = str(user.get("id") or "").strip()
        chat_id = str(channel.get("id") or container.get("channel_id") or "").strip()
        action_id = str(action.get("action_id") or "").strip()
        if not external_user_id or not chat_id or not action_id:
            return None

        action_value = str(
            action.get("value") or (action.get("selected_option") or {}).get("value") or ""
        )
        message_ts = str(message.get("ts") or container.get("message_ts") or "") or None
        thread_ts = str(message.get("thread_ts") or container.get("thread_ts") or "") or None
        action_ts = str(action.get("action_ts") or message_ts or "action")

        return NormalizedInboundEvent(
            event_id=f"slack_act_{chat_id}_{action_id}_{action_ts}",
            channel=ChannelType.SLACK,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            external_user_id=external_user_id,
            external_team_id=str(team.get("id") or "") or None,
            chat_id=chat_id,
            thread_id=thread_ts,
            message_id=message_ts,
            kind=InboundEventKind.BUTTON_ACTION,
            action_id=action_id,
            action_value=action_value,
            metadata={"response_url": payload.get("response_url")},
        )

    async def download_attachment(
        self,
        attachment: InboundAttachment,
        *,
        bot_token: str | None = None,
    ) -> bytes:
        """Download a private Slack file attachment using the workspace Bearer bot token."""
        if attachment.raw_bytes is not None:
            return attachment.raw_bytes
        if not attachment.url:
            raise ChannelAdapterError("Slack attachment is missing a download URL.")

        token = (bot_token or self._default_bot_token or "").strip()
        if not token:
            raise ChannelAdapterError("Slack bot_token is required to download private files.")

        headers = {"Authorization": f"Bearer {token}"}
        try:
            if self._http_client is not None:
                resp = await self._http_client.get(attachment.url, headers=headers, timeout=20.0)
            else:
                async with httpx.AsyncClient() as client:
                    resp = await client.get(attachment.url, headers=headers, timeout=20.0)
        except httpx.HTTPError as exc:
            raise ChannelAdapterError(f"Slack file download failed: {type(exc).__name__}") from exc

        if resp.status_code >= 400:
            raise ChannelAdapterError(f"Slack file download returned HTTP {resp.status_code}.")
        return resp.content

    def render_card(self, card: OutboundCard) -> dict[str, Any]:
        """Render OutboundCard into Slack Block Kit payload without mutating card.body."""
        blocks: list[dict[str, Any]] = []
        if card.title:
            blocks.append(
                {
                    "type": "header",
                    "text": {"type": "plain_text", "text": card.title[:150], "emoji": True},
                }
            )

        mrkdwn_body = highlight_text_spans(
            card.body,
            card.highlighted_phrases,
            wrap_fn=lambda span: f"*{span}*",
            escape_fn=_escape_slack_mrkdwn,
        )
        for chunk in _split_slack_section_chunks(mrkdwn_body):
            blocks.append(
                {
                    "type": "section",
                    "text": {"type": "mrkdwn", "text": chunk},
                }
            )

        if card.footer:
            blocks.append(
                {
                    "type": "context",
                    "elements": [{"type": "mrkdwn", "text": _escape_slack_mrkdwn(card.footer)}],
                }
            )

        if card.buttons:
            blocks.extend(self._build_action_blocks(card.buttons))

        fallback_text = f"{card.title}\n{card.body}" if card.title else card.body
        payload: dict[str, Any] = {
            "channel": card.chat_id,
            "text": fallback_text,
            "blocks": blocks,
        }
        if card.thread_id:
            payload["thread_ts"] = card.thread_id
        if card.target_message_id:
            payload["ts"] = card.target_message_id
        return payload

    def _build_action_blocks(self, buttons: list[CardActionButton]) -> list[dict[str, Any]]:
        elements: list[dict[str, Any]] = []
        for btn in buttons:
            element: dict[str, Any] = {
                "type": "button",
                "action_id": btn.action_id,
                "text": {"type": "plain_text", "text": btn.label[:75], "emoji": True},
            }
            if btn.url:
                element["url"] = btn.url
            else:
                element["value"] = btn.value
            if btn.style in {"primary", "danger"}:
                element["style"] = btn.style
            elements.append(element)

        # Slack allows at most 25 elements per actions block (keep 5 per row for clean mobile UX).
        return [
            {"type": "actions", "elements": elements[i : i + 5]} for i in range(0, len(elements), 5)
        ]

    async def send_card(
        self,
        card: OutboundCard,
        *,
        bot_token: str | None = None,
    ) -> OutboundReceipt:
        """Post a Block Kit card via chat.postMessage or edit in-place via chat.update."""
        token = (bot_token or self._default_bot_token or "").strip()
        if not token:
            raise ChannelAdapterError("Slack bot_token is required to send messages.")

        method = "chat.update" if card.target_message_id else "chat.postMessage"
        url = f"{self._api_base_url}/{method}"
        payload = self.render_card(card)

        data = await self._post_json(url, payload, token=token)
        if not data.get("ok"):
            raise ChannelAdapterError(f"Slack {method} failed: {data.get('error', 'unknown')}")

        message_ts = str(data.get("ts") or card.target_message_id or "")
        return OutboundReceipt(
            channel=ChannelType.SLACK,
            chat_id=str(data.get("channel") or card.chat_id),
            message_id=message_ts,
            edited=bool(card.target_message_id),
            raw_response=data,
        )

    async def _post_json(
        self,
        url: str,
        payload: dict[str, Any],
        *,
        token: str,
    ) -> dict[str, Any]:
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=utf-8",
        }
        try:
            if self._http_client is not None:
                resp = await self._http_client.post(
                    url, json=payload, headers=headers, timeout=15.0
                )
            else:
                async with httpx.AsyncClient() as client:
                    resp = await client.post(url, json=payload, headers=headers, timeout=15.0)
        except httpx.HTTPError as exc:
            raise ChannelAdapterError(f"Slack API request failed: {type(exc).__name__}") from exc

        if resp.status_code >= 400:
            raise ChannelAdapterError(f"Slack API returned HTTP {resp.status_code}.")
        try:
            result: dict[str, Any] = resp.json()
            return result
        except ValueError as exc:
            raise ChannelAdapterError("Slack API returned invalid JSON.") from exc

    async def _post_form(self, url: str, form_data: dict[str, str]) -> dict[str, Any]:
        try:
            if self._http_client is not None:
                resp = await self._http_client.post(url, data=form_data, timeout=15.0)
            else:
                async with httpx.AsyncClient() as client:
                    resp = await client.post(url, data=form_data, timeout=15.0)
        except httpx.HTTPError as exc:
            raise ChannelAdapterError(f"Slack OAuth request failed: {type(exc).__name__}") from exc

        if resp.status_code >= 400:
            raise ChannelAdapterError(f"Slack OAuth returned HTTP {resp.status_code}.")
        try:
            result: dict[str, Any] = resp.json()
            return result
        except ValueError as exc:
            raise ChannelAdapterError("Slack OAuth returned invalid JSON.") from exc
