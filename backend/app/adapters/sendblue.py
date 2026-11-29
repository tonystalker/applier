"""Sendblue (iMessage / RCS / SMS) ChannelAdapter: webhook verify, audio media, card send."""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urlparse

import httpx

from app.adapters.base import ChannelAdapter, ChannelAdapterError
from app.core.config import Settings
from app.core.security import verify_hmac_sha256
from app.domain.channels import (
    AttachmentType,
    ChannelType,
    InboundAttachment,
    InboundEventKind,
    NormalizedInboundEvent,
    OutboundCard,
    OutboundReceipt,
)
from app.domain.crawler import InvalidSourceURLError, normalize_source_url
from app.domain.saas import SendblueServiceType, normalize_e164_phone

_AUDIO_EXTS = (".ogg", ".oga", ".opus", ".mp3", ".m4a", ".caf", ".wav", ".aac", ".amr", ".flac")
_SENDBLUE_MAX_CHARS = 1600

_AUDIO_MIME_MAP = {
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/opus",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".caf": "audio/x-caf",
    ".wav": "audio/wav",
    ".aac": "audio/aac",
    ".amr": "audio/amr",
    ".flac": "audio/flac",
}


def _get_header_ci(headers: Mapping[str, str], name: str) -> str | None:
    target = name.lower()
    for key, value in headers.items():
        if key.lower() == target:
            return value
    return None


def _normalize_service(raw: Any) -> str:
    text = str(raw or "").strip().lower()
    if text == "imessage":
        return SendblueServiceType.IMESSAGE.value
    if text == "rcs":
        return SendblueServiceType.RCS.value
    if text == "sms":
        return SendblueServiceType.SMS.value
    return SendblueServiceType.IMESSAGE.value


def _classify_media_url(media_url: str, mime_hint: str | None = None) -> InboundAttachment:
    parsed = urlparse(media_url)
    filename = PurePosixPath(parsed.path).name or "attachment"
    ext = PurePosixPath(filename).suffix.lower()
    mime_lower = (mime_hint or "").strip().lower()

    if ext in _AUDIO_EXTS or mime_lower.startswith("audio/"):
        att_type = AttachmentType.AUDIO
        mime_type: str | None = mime_hint or _AUDIO_MIME_MAP.get(ext, "audio/mp4")
    elif ext == ".pdf" or mime_lower == "application/pdf":
        att_type = AttachmentType.PDF
        mime_type = "application/pdf"
    else:
        att_type = AttachmentType.OTHER
        mime_type = mime_hint

    return InboundAttachment(
        attachment_id=filename,
        type=att_type,
        filename=filename,
        mime_type=mime_type,
        url=media_url,
    )


class SendblueAdapter(ChannelAdapter):
    """Production Sendblue adapter supporting iMessage, RCS, and SMS."""

    channel = ChannelType.SENDBLUE

    def __init__(
        self,
        *,
        api_key: str | None = None,
        api_secret: str | None = None,
        webhook_secret: str | None = None,
        from_number: str | None = None,
        api_base_url: str = "https://api.sendblue.co",
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._api_key = (api_key or "").strip()
        self._api_secret = (api_secret or "").strip()
        self._webhook_secret = (webhook_secret or api_secret or "").strip()
        self._from_number = (from_number or "").strip() or None
        self._api_base_url = api_base_url.rstrip("/")
        self._http_client = http_client

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> SendblueAdapter:
        """Build SendblueAdapter from application Settings."""
        return cls(
            api_key=(
                settings.sendblue_api_key.get_secret_value() if settings.sendblue_api_key else None
            ),
            api_secret=(
                settings.sendblue_api_secret.get_secret_value()
                if settings.sendblue_api_secret
                else None
            ),
            webhook_secret=(
                settings.sendblue_webhook_secret.get_secret_value()
                if settings.sendblue_webhook_secret
                else None
            ),
            from_number=settings.sendblue_from_number,
            api_base_url=settings.sendblue_base_url,
            http_client=http_client,
        )

    @property
    def from_number(self) -> str | None:
        """Return configured dedicated Sendblue AI agent line."""
        return self._from_number

    def verify_signature(self, headers: Mapping[str, str], raw_body: bytes) -> bool:
        """Verify Sendblue webhook HMAC-SHA256 signature or shared secret header."""
        if not self._webhook_secret:
            return False

        hmac_sig = _get_header_ci(headers, "X-Sendblue-Signature") or _get_header_ci(
            headers, "Sendblue-Signature"
        )
        if hmac_sig:
            cleaned = hmac_sig.strip().lower()
            prefix = "sha256=" if cleaned.startswith("sha256=") else ""
            return verify_hmac_sha256(self._webhook_secret, raw_body, cleaned, prefix=prefix)

        secret_hdr = _get_header_ci(headers, "sb-signing-secret") or _get_header_ci(
            headers, "X-Sendblue-Secret"
        )
        if secret_hdr:
            return hmac.compare_digest(self._webhook_secret, secret_hdr.strip())

        return False

    @staticmethod
    def extract_sender_phone(payload: dict[str, Any]) -> str | None:
        """Extract and normalize the sender's E.164 phone number from a webhook payload."""
        if payload.get("is_outbound") is True:
            return None
        raw = str(payload.get("from_number") or payload.get("number") or "").strip()
        if not raw:
            return None
        try:
            return normalize_e164_phone(raw)
        except ValueError:
            return None

    def parse_webhook(
        self,
        payload: dict[str, Any],
        *,
        tenant_id: str,
        workspace_id: str | None = None,
    ) -> NormalizedInboundEvent | None:
        """Normalize a Sendblue inbound iMessage/RCS/SMS webhook into NormalizedInboundEvent."""
        if payload.get("is_outbound") is True or payload.get("opted_out") is True:
            return None

        sender_phone = self.extract_sender_phone(payload)
        if not sender_phone:
            return None

        text = str(payload.get("content") or "").strip()
        media_url = str(payload.get("media_url") or "").strip()
        if not text and not media_url:
            return None

        attachments: list[InboundAttachment] = []
        if media_url:
            mime_hint = str(payload.get("media_mime_type") or "").strip() or None
            attachments.append(_classify_media_url(media_url, mime_hint))

        group_id = str(payload.get("group_id") or "").strip() or None
        chat_id = group_id or sender_phone
        msg_handle = str(payload.get("message_handle") or "").strip() or None
        if msg_handle:
            event_id = f"sb_{msg_handle}"
        else:
            ts_part = str(payload.get("date_sent") or payload.get("date_updated") or "")
            digest = hashlib.sha256(
                f"{sender_phone}:{ts_part}:{text}:{media_url}".encode()
            ).hexdigest()[:16]
            event_id = f"sb_{sender_phone}_{digest}"
        service = _normalize_service(payload.get("service"))

        return NormalizedInboundEvent(
            event_id=event_id,
            channel=ChannelType.SENDBLUE,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            external_user_id=sender_phone,
            chat_id=chat_id,
            message_id=msg_handle,
            kind=InboundEventKind.MESSAGE,
            text=text,
            attachments=attachments,
            metadata={
                "service": service,
                "to_number": payload.get("to_number"),
                "was_downgraded": bool(payload.get("was_downgraded", False)),
                "group_id": group_id,
            },
        )

    async def download_attachment(
        self,
        attachment: InboundAttachment,
        *,
        bot_token: str | None = None,
    ) -> bytes:
        """Download audio/PDF attachment bytes from Sendblue media_url with SSRF checks."""
        del bot_token
        if attachment.raw_bytes is not None:
            return attachment.raw_bytes
        if not attachment.url:
            raise ChannelAdapterError("Sendblue attachment is missing media_url.")

        try:
            safe_url = normalize_source_url(attachment.url)
        except InvalidSourceURLError as exc:
            raise ChannelAdapterError(f"Blocked unsafe Sendblue media URL: {exc}") from exc

        headers: dict[str, str] = {}
        host = (urlparse(safe_url).hostname or "").lower()
        if host.endswith("sendblue.co") and self._api_key and self._api_secret:
            headers["sb-api-key-id"] = self._api_key
            headers["sb-api-secret-key"] = self._api_secret

        try:
            if self._http_client is not None:
                resp = await self._http_client.get(safe_url, headers=headers, timeout=20.0)
            else:
                async with httpx.AsyncClient() as client:
                    resp = await client.get(safe_url, headers=headers, timeout=20.0)
        except httpx.HTTPError as exc:
            raise ChannelAdapterError(
                f"Sendblue media download failed: {type(exc).__name__}"
            ) from exc

        if resp.status_code >= 400:
            raise ChannelAdapterError(f"Sendblue media download returned HTTP {resp.status_code}.")
        return resp.content

    def render_card(self, card: OutboundCard) -> dict[str, Any]:
        """Format OutboundCard into clean iMessage/RCS/SMS plain-text payload."""
        sections: list[str] = []
        if card.title:
            sections.append(card.title.strip())

        sections.append(card.body.strip())

        if card.highlighted_phrases:
            unique_spans = list(
                dict.fromkeys(p.strip() for p in card.highlighted_phrases if p and p.strip())
            )
            if unique_spans:
                sections.append("Key personalization: " + " | ".join(unique_spans[:4]))

        if card.footer:
            sections.append(card.footer.strip())

        if card.buttons:
            action_lines: list[str] = []
            for btn in card.buttons:
                if btn.url:
                    action_lines.append(f"- {btn.label}: {btn.url}")
                else:
                    action_lines.append(f"- {btn.label}")
            sections.append("Reply with your choice or edit:\n" + "\n".join(action_lines))

        content = "\n\n".join(part for part in sections if part)
        if len(content) > _SENDBLUE_MAX_CHARS:
            content = content[: _SENDBLUE_MAX_CHARS - 3].rstrip() + "..."

        payload: dict[str, Any] = {"content": content}
        target = card.chat_id.strip()
        if target.startswith("+") or target.lstrip("+").isdigit():
            try:
                payload["number"] = normalize_e164_phone(target)
            except ValueError:
                payload["number"] = target
        else:
            payload["group_id"] = target

        if self._from_number:
            payload["from_number"] = self._from_number
        return payload

    async def send_card(
        self,
        card: OutboundCard,
        *,
        bot_token: str | None = None,
    ) -> OutboundReceipt:
        """Send an iMessage/RCS/SMS message via Sendblue POST /api/send-message."""
        del bot_token
        if not self._api_key or not self._api_secret:
            raise ChannelAdapterError(
                "SENDBLUE_API_KEY and SENDBLUE_API_SECRET must be configured."
            )

        payload = self.render_card(card)
        endpoint = f"{self._api_base_url}/api/send-message"
        headers = {
            "sb-api-key-id": self._api_key,
            "sb-api-secret-key": self._api_secret,
            "Content-Type": "application/json",
        }

        try:
            if self._http_client is not None:
                resp = await self._http_client.post(
                    endpoint,
                    json=payload,
                    headers=headers,
                    timeout=15.0,
                )
            else:
                async with httpx.AsyncClient() as client:
                    resp = await client.post(
                        endpoint,
                        json=payload,
                        headers=headers,
                        timeout=15.0,
                    )
        except httpx.HTTPError as exc:
            raise ChannelAdapterError(f"Sendblue API request failed: {type(exc).__name__}") from exc

        if resp.status_code >= 400:
            raise ChannelAdapterError(f"Sendblue API returned HTTP {resp.status_code}.")

        try:
            data: dict[str, Any] = resp.json()
        except ValueError as exc:
            raise ChannelAdapterError("Sendblue API returned invalid JSON.") from exc

        message_id = str(data.get("message_handle") or card.card_id or "")
        return OutboundReceipt(
            channel=ChannelType.SENDBLUE,
            chat_id=card.chat_id,
            message_id=message_id,
            edited=False,
            raw_response=data,
        )
