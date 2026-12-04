"""Branded Carrier RCS (SimplyRCS) ChannelAdapter with rich cards & quick-reply buttons."""

from __future__ import annotations

import contextlib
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
from app.domain.saas import normalize_e164_phone

_AUDIO_EXTS = (".ogg", ".oga", ".opus", ".mp3", ".m4a", ".caf", ".wav", ".aac", ".amr", ".flac")
_RCS_MAX_DESCRIPTION = 2000


def _get_header_ci(headers: Mapping[str, str], name: str) -> str | None:
    target = name.lower()
    for key, value in headers.items():
        if key.lower() == target:
            return value
    return None


def _decode_postback(raw: str) -> tuple[str, str]:
    cleaned = raw.strip()
    if "|" in cleaned:
        aid, val = cleaned.split("|", 1)
        return aid, val
    return cleaned, cleaned


def _classify_rcs_media(media_url: str, mime_hint: str | None = None) -> InboundAttachment:
    parsed = urlparse(media_url)
    filename = PurePosixPath(parsed.path).name or "attachment"
    ext = PurePosixPath(filename).suffix.lower()
    mime_lower = (mime_hint or "").strip().lower()

    if ext in _AUDIO_EXTS or mime_lower.startswith("audio/"):
        att_type = AttachmentType.AUDIO
        mime_type = mime_hint or "audio/mp4"
    elif ext == ".pdf" or mime_lower == "application/pdf":
        att_type = AttachmentType.PDF
        mime_type = "application/pdf"
    else:
        att_type = AttachmentType.OTHER
        mime_type = mime_hint or "application/octet-stream"

    return InboundAttachment(
        attachment_id=filename,
        type=att_type,
        filename=filename,
        mime_type=mime_type,
        url=media_url,
    )


class SimplyRCSAdapter(ChannelAdapter):
    """Production SimplyRCS Branded Carrier RCS adapter (rich cards + quick replies)."""

    channel = ChannelType.RCS

    def __init__(
        self,
        *,
        api_key: str | None = None,
        webhook_secret: str | None = None,
        agent_id: str | None = None,
        brand_name: str = "Outreach Copilot",
        api_base_url: str = "https://api.simplyrcs.com/v1",
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._api_key = (api_key or "").strip()
        self._webhook_secret = (webhook_secret or "").strip()
        self._agent_id = (agent_id or "").strip() or None
        self._brand_name = brand_name.strip() or "Outreach Copilot"
        self._api_base_url = api_base_url.rstrip("/")
        self._http_client = http_client

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> SimplyRCSAdapter:
        """Build SimplyRCSAdapter from application Settings."""
        return cls(
            api_key=(
                settings.simplyrcs_api_key.get_secret_value()
                if settings.simplyrcs_api_key
                else None
            ),
            webhook_secret=(
                settings.simplyrcs_webhook_secret.get_secret_value()
                if settings.simplyrcs_webhook_secret
                else None
            ),
            agent_id=settings.simplyrcs_agent_id,
            brand_name=settings.simplyrcs_brand_name,
            api_base_url=settings.simplyrcs_base_url,
            http_client=http_client,
        )

    @property
    def agent_id(self) -> str | None:
        """Return configured Branded RCS agent ID."""
        return self._agent_id

    @property
    def brand_name(self) -> str:
        """Return configured verified carrier brand name."""
        return self._brand_name

    def verify_signature(self, headers: Mapping[str, str], raw_body: bytes) -> bool:
        """Verify SimplyRCS webhook HMAC-SHA256 signature or shared secret."""
        if not self._webhook_secret:
            return False

        hmac_sig = _get_header_ci(headers, "X-SimplyRCS-Signature") or _get_header_ci(
            headers, "X-RCS-Signature"
        )
        if hmac_sig:
            cleaned = hmac_sig.strip().lower()
            prefix = "sha256=" if cleaned.startswith("sha256=") else ""
            return verify_hmac_sha256(self._webhook_secret, raw_body, cleaned, prefix=prefix)

        secret_hdr = _get_header_ci(headers, "X-SimplyRCS-Secret")
        if secret_hdr:
            return hmac.compare_digest(self._webhook_secret, secret_hdr.strip())

        return False

    @staticmethod
    def extract_sender_phone(payload: dict[str, Any]) -> str | None:
        """Extract and normalize the sender's E.164 phone number."""
        raw = str(
            payload.get("from") or payload.get("from_number") or payload.get("sender") or ""
        ).strip()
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
        """Normalize an inbound SimplyRCS message, quick-reply suggestion, or media file."""
        if payload.get("direction") == "outbound":
            return None
        sender_phone = self.extract_sender_phone(payload)
        if not sender_phone:
            return None

        text = str(payload.get("text") or payload.get("content") or "").strip()
        kind = InboundEventKind.MESSAGE
        action_id: str | None = None
        action_value: str | None = None

        suggestion = payload.get("suggestion_response") or payload.get("quick_reply")
        postback = (
            str(suggestion.get("postback_data") or "").strip()
            if isinstance(suggestion, dict)
            else str(payload.get("postback_data") or "").strip()
        )
        if postback:
            kind = InboundEventKind.BUTTON_ACTION
            action_id, action_value = _decode_postback(postback)
            if isinstance(suggestion, dict) and suggestion.get("text"):
                text = str(suggestion["text"]).strip()

        attachments: list[InboundAttachment] = []
        media_url = str(payload.get("media_url") or "").strip()
        if media_url:
            mime_hint = str(payload.get("media_mime_type") or "").strip() or None
            attachments.append(_classify_rcs_media(media_url, mime_hint))

        if not text and not attachments and kind != InboundEventKind.BUTTON_ACTION:
            return None

        msg_id = str(payload.get("message_id") or payload.get("id") or "").strip() or None
        if msg_id:
            event_id = f"rcs_{msg_id}"
        else:
            digest = hashlib.sha256(
                f"{sender_phone}:{text}:{postback}:{media_url}".encode()
            ).hexdigest()[:16]
            event_id = f"rcs_{sender_phone}_{digest}"

        return NormalizedInboundEvent(
            event_id=event_id,
            channel=ChannelType.RCS,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            external_user_id=sender_phone,
            chat_id=sender_phone,
            message_id=msg_id,
            kind=kind,
            text=text,
            attachments=attachments,
            action_id=action_id,
            action_value=action_value,
            metadata={
                "agent_id": payload.get("agent_id") or self._agent_id,
                "carrier_verified": True,
            },
        )

    async def download_attachment(
        self,
        attachment: InboundAttachment,
        *,
        bot_token: str | None = None,
    ) -> bytes:
        """Download inbound RCS audio/PDF attachment with SSRF guards."""
        del bot_token
        if attachment.raw_bytes is not None:
            return attachment.raw_bytes
        if not attachment.url:
            raise ChannelAdapterError("RCS attachment is missing media_url.")

        try:
            safe_url = normalize_source_url(attachment.url)
        except InvalidSourceURLError as exc:
            raise ChannelAdapterError(f"Blocked unsafe RCS media URL: {exc}") from exc

        headers: dict[str, str] = {}
        host = (urlparse(safe_url).hostname or "").lower()
        if host.endswith("simplyrcs.com") and self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        try:
            if self._http_client is not None:
                resp = await self._http_client.get(safe_url, headers=headers, timeout=20.0)
            else:
                async with httpx.AsyncClient() as client:
                    resp = await client.get(safe_url, headers=headers, timeout=20.0)
        except httpx.HTTPError as exc:
            raise ChannelAdapterError(f"RCS media download failed: {type(exc).__name__}") from exc

        if resp.status_code >= 400:
            raise ChannelAdapterError(f"RCS media download returned HTTP {resp.status_code}.")
        return resp.content

    def render_card(self, card: OutboundCard) -> dict[str, Any]:
        """Render OutboundCard into a SimplyRCS rich card with quick-reply suggestions."""
        target = card.chat_id.strip()
        with contextlib.suppress(ValueError):
            target = normalize_e164_phone(target)

        sections: list[str] = [card.body.strip()]
        if card.highlighted_phrases:
            unique_spans = list(
                dict.fromkeys(p.strip() for p in card.highlighted_phrases if p and p.strip())
            )
            if unique_spans:
                sections.append("Key highlights: " + " | ".join(unique_spans[:4]))
        if card.footer:
            sections.append(card.footer.strip())

        description = "\n\n".join(part for part in sections if part)
        if len(description) > _RCS_MAX_DESCRIPTION:
            description = description[: _RCS_MAX_DESCRIPTION - 3].rstrip() + "..."

        suggestions: list[dict[str, Any]] = []
        for btn in card.buttons[:11]:
            if btn.url:
                suggestions.append(
                    {
                        "type": "open_url",
                        "text": btn.label.strip()[:25],
                        "url": btn.url,
                    }
                )
            else:
                postback = (
                    f"{btn.action_id}|{btn.value}"
                    if btn.value and btn.value != btn.action_id
                    else btn.action_id
                )
                suggestions.append(
                    {
                        "type": "reply",
                        "text": btn.label.strip()[:25],
                        "postback_data": postback[:256],
                    }
                )

        payload: dict[str, Any] = {
            "to": target,
            "rich_card": {
                "title": (card.title or self._brand_name).strip()[:200],
                "description": description,
            },
        }
        if self._agent_id:
            payload["agent_id"] = self._agent_id
        if suggestions:
            payload["suggestions"] = suggestions
        return payload

    async def send_card(
        self,
        card: OutboundCard,
        *,
        bot_token: str | None = None,
    ) -> OutboundReceipt:
        """Send a Branded Carrier RCS rich card via SimplyRCS."""
        del bot_token
        if not self._api_key:
            raise ChannelAdapterError("SIMPLYRCS_API_KEY must be configured.")

        payload = self.render_card(card)
        endpoint = f"{self._api_base_url}/messages"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

        try:
            if self._http_client is not None:
                resp = await self._http_client.post(
                    endpoint, json=payload, headers=headers, timeout=15.0
                )
            else:
                async with httpx.AsyncClient() as client:
                    resp = await client.post(endpoint, json=payload, headers=headers, timeout=15.0)
        except httpx.HTTPError as exc:
            raise ChannelAdapterError(
                f"SimplyRCS API request failed: {type(exc).__name__}"
            ) from exc

        if resp.status_code >= 400:
            raise ChannelAdapterError(f"SimplyRCS API returned HTTP {resp.status_code}.")

        try:
            data: dict[str, Any] = resp.json()
        except ValueError as exc:
            raise ChannelAdapterError("SimplyRCS API returned invalid JSON.") from exc

        msg_id = str(data.get("message_id") or data.get("id") or card.card_id or "")
        return OutboundReceipt(
            channel=ChannelType.RCS,
            chat_id=card.chat_id,
            message_id=msg_id,
            edited=False,
            raw_response=data,
        )
