"""WhatsApp Business Cloud API ChannelAdapter (strictly scoped task notifications & approvals)."""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Mapping
from typing import Any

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
    highlight_text_spans,
)
from app.domain.crawler import InvalidSourceURLError, normalize_source_url
from app.domain.saas import normalize_e164_phone

_WHATSAPP_MAX_TEXT = 4096
_WHATSAPP_MAX_BUTTON_TITLE = 20
_WHATSAPP_MAX_REPLY_BUTTONS = 3


def _get_header_ci(headers: Mapping[str, str], name: str) -> str | None:
    target = name.lower()
    for key, value in headers.items():
        if key.lower() == target:
            return value
    return None


def _decode_action_payload(raw_id: str) -> tuple[str, str]:
    cleaned = raw_id.strip()
    if "|" in cleaned:
        aid, val = cleaned.split("|", 1)
        return aid, val
    return cleaned, cleaned


class WhatsAppAdapter(ChannelAdapter):
    """Production WhatsApp Business Cloud API adapter scoped to structured SaaS workflows."""

    channel = ChannelType.WHATSAPP

    def __init__(
        self,
        *,
        access_token: str | None = None,
        phone_number_id: str | None = None,
        business_account_id: str | None = None,
        app_secret: str | None = None,
        verify_token: str | None = None,
        business_number: str | None = None,
        default_template_name: str = "outreach_morning_drop_v1",
        api_base_url: str = "https://graph.facebook.com/v21.0",
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._access_token = (access_token or "").strip()
        self._phone_number_id = (phone_number_id or "").strip()
        self._business_account_id = (business_account_id or "").strip() or None
        self._app_secret = (app_secret or "").strip()
        self._verify_token = (verify_token or "").strip()
        self._business_number = (business_number or "").strip() or None
        self._default_template_name = default_template_name.strip() or "outreach_morning_drop_v1"
        self._api_base_url = api_base_url.rstrip("/")
        self._http_client = http_client

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> WhatsAppAdapter:
        """Build WhatsAppAdapter from application Settings."""
        return cls(
            access_token=(
                settings.whatsapp_access_token.get_secret_value()
                if settings.whatsapp_access_token
                else None
            ),
            phone_number_id=settings.whatsapp_phone_number_id,
            business_account_id=settings.whatsapp_business_account_id,
            app_secret=(
                settings.whatsapp_app_secret.get_secret_value()
                if settings.whatsapp_app_secret
                else None
            ),
            verify_token=(
                settings.whatsapp_verify_token.get_secret_value()
                if settings.whatsapp_verify_token
                else None
            ),
            business_number=settings.whatsapp_business_number,
            default_template_name=settings.whatsapp_template_name,
            api_base_url=settings.whatsapp_base_url,
            http_client=http_client,
        )

    @property
    def business_number(self) -> str | None:
        """Return the configured WhatsApp Business phone number if set."""
        return self._business_number

    def verify_challenge(self, mode: str | None, token: str | None) -> bool:
        """Verify Meta Cloud API GET webhook subscription handshake."""
        if not self._verify_token:
            return False
        if (mode or "").strip() != "subscribe":
            return False
        return hmac.compare_digest(self._verify_token, (token or "").strip())

    def verify_signature(self, headers: Mapping[str, str], raw_body: bytes) -> bool:
        """Verify Meta Cloud API X-Hub-Signature-256 HMAC-SHA256 in constant time."""
        if not self._app_secret:
            return False
        sig = _get_header_ci(headers, "X-Hub-Signature-256") or _get_header_ci(
            headers, "X-WhatsApp-Signature"
        )
        if not sig:
            return False
        cleaned = sig.strip().lower()
        prefix = "sha256=" if cleaned.startswith("sha256=") else ""
        return verify_hmac_sha256(self._app_secret, raw_body, cleaned, prefix=prefix)

    @staticmethod
    def extract_inbound_messages(payload: dict[str, Any]) -> list[dict[str, Any]]:
        """Extract normalized message dicts from a Meta Cloud API webhook payload."""
        messages: list[dict[str, Any]] = []
        entries = payload.get("entry")
        if isinstance(entries, list):
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                for change in entry.get("changes") or []:
                    if not isinstance(change, dict):
                        continue
                    value = change.get("value")
                    if not isinstance(value, dict):
                        continue
                    for msg in value.get("messages") or []:
                        if isinstance(msg, dict):
                            messages.append(msg)
        elif isinstance(payload.get("messages"), list):
            for msg in payload["messages"]:
                if isinstance(msg, dict):
                    messages.append(msg)
        return messages

    @staticmethod
    def extract_sender_phone(message: dict[str, Any]) -> str | None:
        """Extract and normalize the WhatsApp sender's E.164 phone number."""
        raw = str(message.get("from") or "").strip()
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
        """Normalize an inbound WhatsApp Cloud API message or interactive reply."""
        messages = self.extract_inbound_messages(payload)
        if not messages:
            return None
        msg = messages[0]

        sender_phone = self.extract_sender_phone(msg)
        if not sender_phone:
            return None

        msg_id = str(msg.get("id") or "").strip() or None
        msg_type = str(msg.get("type") or "text").strip().lower()
        text = ""
        kind = InboundEventKind.MESSAGE
        action_id: str | None = None
        action_value: str | None = None
        attachments: list[InboundAttachment] = []

        if msg_type == "text":
            text_obj = msg.get("text")
            if isinstance(text_obj, dict):
                text = str(text_obj.get("body") or "").strip()
        elif msg_type == "interactive":
            interactive = msg.get("interactive")
            if isinstance(interactive, dict):
                reply = interactive.get("button_reply") or interactive.get("list_reply")
                if isinstance(reply, dict):
                    raw_id = str(reply.get("id") or "").strip()
                    title = str(reply.get("title") or "").strip()
                    if raw_id:
                        kind = InboundEventKind.BUTTON_ACTION
                        action_id, action_value = _decode_action_payload(raw_id)
                        text = title
        elif msg_type == "button":
            btn = msg.get("button")
            if isinstance(btn, dict):
                raw_payload = str(btn.get("payload") or btn.get("text") or "").strip()
                if raw_payload:
                    kind = InboundEventKind.BUTTON_ACTION
                    action_id, action_value = _decode_action_payload(raw_payload)
                    text = str(btn.get("text") or "")
        elif msg_type == "audio":
            audio = msg.get("audio")
            if isinstance(audio, dict) and audio.get("id"):
                attachments.append(
                    InboundAttachment(
                        attachment_id=str(audio["id"]),
                        file_id=str(audio["id"]),
                        type=AttachmentType.AUDIO,
                        filename="voice.ogg",
                        mime_type=str(audio.get("mime_type") or "audio/ogg"),
                    )
                )
        elif msg_type == "document":
            doc = msg.get("document")
            if isinstance(doc, dict) and doc.get("id"):
                mime = str(doc.get("mime_type") or "").lower()
                filename = str(doc.get("filename") or "document.pdf")
                att_type = (
                    AttachmentType.PDF
                    if mime == "application/pdf" or filename.lower().endswith(".pdf")
                    else AttachmentType.OTHER
                )
                attachments.append(
                    InboundAttachment(
                        attachment_id=str(doc["id"]),
                        file_id=str(doc["id"]),
                        type=att_type,
                        filename=filename,
                        mime_type=mime or "application/pdf",
                    )
                )
                text = str(doc.get("caption") or "").strip()

        if not text and not attachments and kind != InboundEventKind.BUTTON_ACTION:
            return None

        if msg_id:
            event_id = f"wa_{msg_id}"
        else:
            digest = hashlib.sha256(f"{sender_phone}:{msg_type}:{text}".encode()).hexdigest()[:16]
            event_id = f"wa_{sender_phone}_{digest}"

        context_obj = msg.get("context")
        thread_id = (
            str(context_obj.get("id") or "").strip() or None
            if isinstance(context_obj, dict)
            else None
        )

        return NormalizedInboundEvent(
            event_id=event_id,
            channel=ChannelType.WHATSAPP,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            external_user_id=sender_phone,
            chat_id=sender_phone,
            thread_id=thread_id,
            message_id=msg_id,
            kind=kind,
            text=text,
            attachments=attachments,
            action_id=action_id,
            action_value=action_value,
            metadata={
                "msg_type": msg_type,
                "policy_scope": "structured_saas_workflow",
            },
        )

    async def download_attachment(
        self,
        attachment: InboundAttachment,
        *,
        bot_token: str | None = None,
    ) -> bytes:
        """Resolve Graph API media URL and download voice/PDF bytes with SSRF guards."""
        del bot_token
        if attachment.raw_bytes is not None:
            return attachment.raw_bytes
        if not self._access_token:
            raise ChannelAdapterError("WHATSAPP_ACCESS_TOKEN must be configured for media fetch.")

        media_url = attachment.url
        headers = {"Authorization": f"Bearer {self._access_token}"}

        async def _get(url: str) -> httpx.Response:
            if self._http_client is not None:
                return await self._http_client.get(url, headers=headers, timeout=20.0)
            async with httpx.AsyncClient() as client:
                return await client.get(url, headers=headers, timeout=20.0)

        if not media_url:
            if not attachment.file_id:
                raise ChannelAdapterError("WhatsApp attachment missing file_id and url.")
            try:
                meta_resp = await _get(f"{self._api_base_url}/{attachment.file_id}")
            except httpx.HTTPError as exc:
                raise ChannelAdapterError(
                    f"WhatsApp media metadata request failed: {type(exc).__name__}"
                ) from exc
            if meta_resp.status_code >= 400:
                raise ChannelAdapterError(
                    f"WhatsApp media metadata lookup returned HTTP {meta_resp.status_code}."
                )
            media_url = str((meta_resp.json() or {}).get("url") or "").strip()

        try:
            safe_url = normalize_source_url(media_url)
        except InvalidSourceURLError as exc:
            raise ChannelAdapterError(f"Blocked unsafe WhatsApp media URL: {exc}") from exc

        try:
            resp = await _get(safe_url)
        except httpx.HTTPError as exc:
            raise ChannelAdapterError(
                f"WhatsApp media download failed: {type(exc).__name__}"
            ) from exc
        if resp.status_code >= 400:
            raise ChannelAdapterError(f"WhatsApp media download returned HTTP {resp.status_code}.")
        return resp.content

    def render_card(self, card: OutboundCard) -> dict[str, Any]:
        """Render OutboundCard into a task-oriented WhatsApp Cloud API payload."""
        recipient = card.chat_id.strip()
        if recipient.startswith("+") or recipient.isdigit():
            try:
                recipient = normalize_e164_phone(recipient).lstrip("+")
            except ValueError:
                recipient = recipient.lstrip("+")

        template_name = str(card.metadata.get("whatsapp_template_name") or "").strip()
        if not template_name and card.metadata.get("use_template"):
            template_name = self._default_template_name
        if template_name:
            safe_title = re.sub(r"\s+", " ", (card.title or "Outreach Drop")).strip()[:120]
            safe_body = re.sub(r"\s+", " ", card.body).strip()[:900]
            return {
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                "to": recipient,
                "type": "template",
                "template": {
                    "name": template_name,
                    "language": {"code": str(card.metadata.get("template_lang") or "en_US")},
                    "components": [
                        {
                            "type": "body",
                            "parameters": [
                                {"type": "text", "text": safe_title},
                                {"type": "text", "text": safe_body},
                            ],
                        }
                    ],
                },
            }

        body_formatted = highlight_text_spans(
            card.body.strip(),
            card.highlighted_phrases,
            wrap_fn=lambda span: f"*{span}*",
        )
        sections: list[str] = []
        if card.title:
            sections.append(f"*{card.title.strip()}*")
        sections.append(body_formatted)

        url_buttons = [btn for btn in card.buttons if btn.url]
        for btn in url_buttons:
            sections.append(f"{btn.label}: {btn.url}")

        if card.footer:
            sections.append(f"_{card.footer.strip()}_")

        full_text = "\n\n".join(part for part in sections if part)
        if len(full_text) > _WHATSAPP_MAX_TEXT:
            full_text = full_text[: _WHATSAPP_MAX_TEXT - 3].rstrip() + "..."

        all_reply_buttons = [btn for btn in card.buttons if not btn.url]
        if len(all_reply_buttons) > _WHATSAPP_MAX_REPLY_BUTTONS:
            rows = []
            for btn in all_reply_buttons[:10]:
                btn_id = (
                    f"{btn.action_id}|{btn.value}"
                    if btn.value and btn.value != btn.action_id
                    else btn.action_id
                )
                rows.append(
                    {
                        "id": btn_id[:200],
                        "title": btn.label.strip()[:24],
                    }
                )
            return {
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                "to": recipient,
                "type": "interactive",
                "interactive": {
                    "type": "list",
                    "body": {"text": full_text[:1024]},
                    "action": {
                        "button": "Actions",
                        "sections": [
                            {
                                "title": "Approval Actions",
                                "rows": rows,
                            }
                        ],
                    },
                },
            }

        reply_buttons = all_reply_buttons[:_WHATSAPP_MAX_REPLY_BUTTONS]
        if reply_buttons:
            interactive_buttons = []
            for btn in reply_buttons:
                btn_id = (
                    f"{btn.action_id}|{btn.value}"
                    if btn.value and btn.value != btn.action_id
                    else btn.action_id
                )
                interactive_buttons.append(
                    {
                        "type": "reply",
                        "reply": {
                            "id": btn_id[:256],
                            "title": btn.label.strip()[:_WHATSAPP_MAX_BUTTON_TITLE],
                        },
                    }
                )
            return {
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                "to": recipient,
                "type": "interactive",
                "interactive": {
                    "type": "button",
                    "body": {"text": full_text[:1024]},
                    "action": {"buttons": interactive_buttons},
                },
            }

        return {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": recipient,
            "type": "text",
            "text": {"preview_url": False, "body": full_text},
        }

    async def send_card(
        self,
        card: OutboundCard,
        *,
        bot_token: str | None = None,
    ) -> OutboundReceipt:
        """Dispatch a structured notification/approval card via WhatsApp Business Cloud API."""
        del bot_token
        if not self._access_token or not self._phone_number_id:
            raise ChannelAdapterError(
                "WHATSAPP_ACCESS_TOKEN and WHATSAPP_PHONE_NUMBER_ID must be configured."
            )

        payload = self.render_card(card)
        endpoint = f"{self._api_base_url}/{self._phone_number_id}/messages"
        headers = {
            "Authorization": f"Bearer {self._access_token}",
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
            raise ChannelAdapterError(f"WhatsApp API request failed: {type(exc).__name__}") from exc

        if resp.status_code >= 400:
            raise ChannelAdapterError(f"WhatsApp API returned HTTP {resp.status_code}.")

        try:
            data: dict[str, Any] = resp.json()
        except ValueError as exc:
            raise ChannelAdapterError("WhatsApp API returned invalid JSON.") from exc

        msgs = data.get("messages")
        msg_id = (
            str(msgs[0].get("id") or "")
            if isinstance(msgs, list) and msgs and isinstance(msgs[0], dict)
            else str(card.card_id or "")
        )
        return OutboundReceipt(
            channel=ChannelType.WHATSAPP,
            chat_id=card.chat_id,
            message_id=msg_id,
            edited=False,
            raw_response=data,
        )
