"""Telegram ChannelAdapter: webhook verification, HTML highlights, inline keyboards, .ogg voice."""

from __future__ import annotations

import hmac
import html
from collections.abc import Mapping
from typing import Any

import httpx

from app.adapters.base import ChannelAdapter, ChannelAdapterError
from app.core.config import Settings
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

_AUDIO_DOC_EXTS = (".ogg", ".oga", ".opus", ".mp3", ".m4a", ".wav", ".webm", ".flac")
_TG_MAX_TEXT_CHARS = 4096


def _get_header_ci(headers: Mapping[str, str], name: str) -> str | None:
    target = name.lower()
    for key, value in headers.items():
        if key.lower() == target:
            return value
    return None


def _escape_tg_html(text: str) -> str:
    return html.escape(text, quote=False)


def _truncate_utf8_bytes(value: str, max_bytes: int = 64) -> str:
    """Truncate a UTF-8 string so its encoded byte length never exceeds max_bytes."""
    encoded = value.encode("utf-8")
    if len(encoded) <= max_bytes:
        return value
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


class TelegramAdapter(ChannelAdapter):
    """Production Telegram Bot API adapter with HTML highlights and in-place edits."""

    channel = ChannelType.TELEGRAM

    def __init__(
        self,
        *,
        bot_token: str | None = None,
        webhook_secret: str | None = None,
        api_base_url: str = "https://api.telegram.org",
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._bot_token = (bot_token or "").strip()
        self._webhook_secret = (webhook_secret or "").strip()
        self._api_base_url = api_base_url.rstrip("/")
        self._http_client = http_client

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> TelegramAdapter:
        """Build TelegramAdapter from application Settings."""
        return cls(
            bot_token=(
                settings.telegram_bot_token.get_secret_value()
                if settings.telegram_bot_token
                else None
            ),
            webhook_secret=(
                settings.telegram_webhook_secret.get_secret_value()
                if settings.telegram_webhook_secret
                else None
            ),
            http_client=http_client,
        )

    def verify_signature(self, headers: Mapping[str, str], raw_body: bytes) -> bool:
        """Verify X-Telegram-Bot-Api-Secret-Token header in constant time."""
        del raw_body  # Telegram authenticates via the secret-token header.
        if not self._webhook_secret:
            return False
        token = _get_header_ci(headers, "X-Telegram-Bot-Api-Secret-Token")
        if not token:
            return False
        return hmac.compare_digest(self._webhook_secret, token)

    def parse_webhook(
        self,
        payload: dict[str, Any],
        *,
        tenant_id: str,
        workspace_id: str | None = None,
    ) -> NormalizedInboundEvent | None:
        """Normalize a Telegram Update (message or callback_query) into NormalizedInboundEvent."""
        if "callback_query" in payload and isinstance(payload["callback_query"], dict):
            return self._parse_callback_query(
                payload,
                payload["callback_query"],
                tenant_id=tenant_id,
                workspace_id=workspace_id,
            )

        message = payload.get("message")
        if not isinstance(message, dict):
            return None

        sender = message.get("from") or {}
        if sender.get("is_bot"):
            return None

        chat = message.get("chat") or {}
        chat_id = str(chat.get("id") or "").strip()
        external_user_id = str(sender.get("id") or chat_id).strip()
        if not chat_id or not external_user_id:
            return None

        attachments: list[InboundAttachment] = []
        voice = message.get("voice")
        if isinstance(voice, dict) and voice.get("file_id"):
            attachments.append(
                InboundAttachment(
                    attachment_id=str(voice.get("file_unique_id") or voice["file_id"]),
                    type=AttachmentType.AUDIO,
                    filename="voice.ogg",
                    mime_type=str(voice.get("mime_type") or "audio/ogg"),
                    file_id=str(voice["file_id"]),
                    size_bytes=(
                        int(voice["file_size"]) if isinstance(voice.get("file_size"), int) else None
                    ),
                    duration_seconds=(
                        float(voice["duration"])
                        if isinstance(voice.get("duration"), int | float)
                        else None
                    ),
                )
            )

        audio = message.get("audio")
        if isinstance(audio, dict) and audio.get("file_id"):
            attachments.append(
                InboundAttachment(
                    attachment_id=str(audio.get("file_unique_id") or audio["file_id"]),
                    type=AttachmentType.AUDIO,
                    filename=str(audio.get("file_name") or "audio.mp3"),
                    mime_type=str(audio.get("mime_type") or "audio/mpeg"),
                    file_id=str(audio["file_id"]),
                    size_bytes=(
                        int(audio["file_size"]) if isinstance(audio.get("file_size"), int) else None
                    ),
                    duration_seconds=(
                        float(audio["duration"])
                        if isinstance(audio.get("duration"), int | float)
                        else None
                    ),
                )
            )

        document = message.get("document")
        if isinstance(document, dict) and document.get("file_id"):
            doc_mime = str(document.get("mime_type") or "").lower()
            doc_name = str(document.get("file_name") or "document")
            doc_name_lower = doc_name.lower()
            if doc_mime == "application/pdf" or doc_name_lower.endswith(".pdf"):
                att_type = AttachmentType.PDF
            elif doc_mime.startswith("audio/") or doc_name_lower.endswith(_AUDIO_DOC_EXTS):
                att_type = AttachmentType.AUDIO
            else:
                att_type = AttachmentType.OTHER
            attachments.append(
                InboundAttachment(
                    attachment_id=str(document.get("file_unique_id") or document["file_id"]),
                    type=att_type,
                    filename=doc_name,
                    mime_type=doc_mime or None,
                    file_id=str(document["file_id"]),
                    size_bytes=(
                        int(document["file_size"])
                        if isinstance(document.get("file_size"), int)
                        else None
                    ),
                )
            )

        update_id = payload.get("update_id")
        message_id = str(message.get("message_id") or "") or None
        event_id = f"tg_upd_{update_id}" if update_id is not None else f"tg_msg_{message_id}"
        reply_to = message.get("reply_to_message") or {}
        thread_id = str(reply_to.get("message_id") or "") or None
        text = str(message.get("text") or message.get("caption") or "")

        return NormalizedInboundEvent(
            event_id=event_id,
            channel=ChannelType.TELEGRAM,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            external_user_id=external_user_id,
            chat_id=chat_id,
            thread_id=thread_id,
            message_id=message_id,
            kind=InboundEventKind.MESSAGE,
            text=text,
            attachments=attachments,
            metadata={"chat_type": chat.get("type")},
        )

    def _parse_callback_query(
        self,
        payload: dict[str, Any],
        callback: dict[str, Any],
        *,
        tenant_id: str,
        workspace_id: str | None,
    ) -> NormalizedInboundEvent | None:
        sender = callback.get("from") or {}
        message = callback.get("message") or {}
        chat = message.get("chat") or {}
        chat_id = str(chat.get("id") or "").strip()
        external_user_id = str(sender.get("id") or chat_id).strip()
        raw_data = str(callback.get("data") or "").strip()
        if not chat_id or not external_user_id or not raw_data:
            return None

        if ":" in raw_data:
            action_id, action_value = raw_data.split(":", 1)
        else:
            action_id, action_value = raw_data, ""

        update_id = payload.get("update_id")
        cb_id = str(callback.get("id") or "")
        event_id = f"tg_cb_{update_id}" if update_id is not None else f"tg_cb_{cb_id}"

        return NormalizedInboundEvent(
            event_id=event_id,
            channel=ChannelType.TELEGRAM,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            external_user_id=external_user_id,
            chat_id=chat_id,
            message_id=str(message.get("message_id") or "") or None,
            kind=InboundEventKind.BUTTON_ACTION,
            action_id=action_id,
            action_value=action_value,
            metadata={"callback_query_id": cb_id},
        )

    async def download_attachment(
        self,
        attachment: InboundAttachment,
        *,
        bot_token: str | None = None,
    ) -> bytes:
        """Download native .ogg voice notes or PDFs via Telegram getFile + file endpoint."""
        if attachment.raw_bytes is not None:
            return attachment.raw_bytes
        if not attachment.file_id:
            raise ChannelAdapterError("Telegram attachment is missing file_id.")

        token = (bot_token or self._bot_token).strip()
        if not token:
            raise ChannelAdapterError("TELEGRAM_BOT_TOKEN is not configured.")

        get_file_url = f"{self._api_base_url}/bot{token}/getFile"
        meta = await self._get_json(get_file_url, params={"file_id": attachment.file_id})
        if not meta.get("ok"):
            raise ChannelAdapterError(
                f"Telegram getFile failed: {meta.get('description', 'unknown')}"
            )

        file_path = str((meta.get("result") or {}).get("file_path") or "").lstrip("/")
        if not file_path:
            raise ChannelAdapterError("Telegram getFile did not return file_path.")

        file_url = f"{self._api_base_url}/file/bot{token}/{file_path}"
        return await self._get_bytes(file_url)

    def render_card(self, card: OutboundCard) -> dict[str, Any]:
        """Render OutboundCard as Telegram HTML text + InlineKeyboardMarkup."""
        prefix_sections: list[str] = []
        if card.title:
            prefix_sections.append(f"<b>{_escape_tg_html(card.title)}</b>")
        suffix_sections: list[str] = []
        if card.footer:
            suffix_sections.append(f"<i>{_escape_tg_html(card.footer)}</i>")

        def _assemble(body_text: str) -> str:
            highlighted = highlight_text_spans(
                body_text,
                card.highlighted_phrases,
                wrap_fn=lambda span: f"<b><u>{span}</u></b>",
                escape_fn=_escape_tg_html,
            )
            return "\n\n".join([*prefix_sections, highlighted, *suffix_sections])

        rendered_text = _assemble(card.body)
        if len(rendered_text) > _TG_MAX_TEXT_CHARS:
            overhead = len("\n\n".join([*prefix_sections, "", *suffix_sections]))
            budget = max(32, _TG_MAX_TEXT_CHARS - overhead - 256)
            candidate = card.body[:budget].rstrip() + "..."
            rendered_text = _assemble(candidate)
            while len(rendered_text) > _TG_MAX_TEXT_CHARS and len(candidate) > 16:
                excess = len(rendered_text) - _TG_MAX_TEXT_CHARS
                shrink = max(16, excess)
                candidate = candidate[: max(16, len(candidate) - shrink - 3)].rstrip() + "..."
                rendered_text = _assemble(candidate)

        payload: dict[str, Any] = {
            "chat_id": self._coerce_chat_id(card.chat_id),
            "text": rendered_text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if card.target_message_id:
            try:
                payload["message_id"] = int(card.target_message_id)
            except ValueError as exc:
                raise ChannelAdapterError(
                    "Telegram target_message_id must be a numeric message ID."
                ) from exc
        elif card.thread_id and card.thread_id.isdigit():
            payload["reply_to_message_id"] = int(card.thread_id)

        if card.buttons:
            payload["reply_markup"] = self._build_inline_keyboard(card.buttons)

        return payload

    def _build_inline_keyboard(self, buttons: list[CardActionButton]) -> dict[str, Any]:
        rows: list[list[dict[str, str]]] = []
        current_row: list[dict[str, str]] = []
        for btn in buttons:
            button_obj: dict[str, str] = {"text": btn.label[:64]}
            if btn.url:
                button_obj["url"] = btn.url
            else:
                cb_data = f"{btn.action_id}:{btn.value}" if btn.value else btn.action_id
                button_obj["callback_data"] = _truncate_utf8_bytes(cb_data, 64)
            current_row.append(button_obj)
            if len(current_row) == 2:
                rows.append(current_row)
                current_row = []
        if current_row:
            rows.append(current_row)
        return {"inline_keyboard": rows}

    async def send_card(
        self,
        card: OutboundCard,
        *,
        bot_token: str | None = None,
    ) -> OutboundReceipt:
        """Send via sendMessage or update in-place via editMessageText."""
        token = (bot_token or self._bot_token).strip()
        if not token:
            raise ChannelAdapterError("TELEGRAM_BOT_TOKEN is not configured.")

        method = "editMessageText" if card.target_message_id else "sendMessage"
        url = f"{self._api_base_url}/bot{token}/{method}"
        payload = self.render_card(card)

        data = await self._post_json(url, payload)
        if not data.get("ok"):
            raise ChannelAdapterError(
                f"Telegram {method} failed: {data.get('description', 'unknown')}"
            )

        result = data.get("result") or {}
        message_id = str(result.get("message_id") or card.target_message_id or "")
        return OutboundReceipt(
            channel=ChannelType.TELEGRAM,
            chat_id=str((result.get("chat") or {}).get("id") or card.chat_id),
            message_id=message_id,
            edited=bool(card.target_message_id),
            raw_response=data,
        )

    async def answer_callback_query(
        self,
        callback_query_id: str,
        *,
        text: str | None = None,
        bot_token: str | None = None,
    ) -> None:
        """Acknowledge an inline keyboard tap to dismiss the client loading spinner."""
        token = (bot_token or self._bot_token).strip()
        if not token or not callback_query_id:
            return
        url = f"{self._api_base_url}/bot{token}/answerCallbackQuery"
        payload: dict[str, Any] = {"callback_query_id": callback_query_id}
        if text:
            payload["text"] = text[:200]
        await self._post_json(url, payload)

    @staticmethod
    def _coerce_chat_id(chat_id: str) -> int | str:
        stripped = chat_id.strip()
        if stripped.lstrip("-").isdigit():
            return int(stripped)
        return stripped

    async def _post_json(self, url: str, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            if self._http_client is not None:
                resp = await self._http_client.post(url, json=payload, timeout=15.0)
            else:
                async with httpx.AsyncClient() as client:
                    resp = await client.post(url, json=payload, timeout=15.0)
        except httpx.HTTPError as exc:
            raise ChannelAdapterError(f"Telegram API request failed: {type(exc).__name__}") from exc

        if resp.status_code >= 400:
            raise ChannelAdapterError(f"Telegram API returned HTTP {resp.status_code}.")
        try:
            result: dict[str, Any] = resp.json()
            return result
        except ValueError as exc:
            raise ChannelAdapterError("Telegram API returned invalid JSON.") from exc

    async def _get_json(self, url: str, *, params: dict[str, str]) -> dict[str, Any]:
        try:
            if self._http_client is not None:
                resp = await self._http_client.get(url, params=params, timeout=15.0)
            else:
                async with httpx.AsyncClient() as client:
                    resp = await client.get(url, params=params, timeout=15.0)
        except httpx.HTTPError as exc:
            raise ChannelAdapterError(f"Telegram API request failed: {type(exc).__name__}") from exc

        if resp.status_code >= 400:
            raise ChannelAdapterError(f"Telegram API returned HTTP {resp.status_code}.")
        try:
            result: dict[str, Any] = resp.json()
            return result
        except ValueError as exc:
            raise ChannelAdapterError("Telegram API returned invalid JSON.") from exc

    async def _get_bytes(self, url: str) -> bytes:
        try:
            if self._http_client is not None:
                resp = await self._http_client.get(url, timeout=20.0)
            else:
                async with httpx.AsyncClient() as client:
                    resp = await client.get(url, timeout=20.0)
        except httpx.HTTPError as exc:
            raise ChannelAdapterError(
                f"Telegram file download failed: {type(exc).__name__}"
            ) from exc

        if resp.status_code >= 400:
            raise ChannelAdapterError(f"Telegram file download returned HTTP {resp.status_code}.")
        return resp.content
