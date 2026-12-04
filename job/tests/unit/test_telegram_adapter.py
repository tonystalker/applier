"""Unit tests for TelegramAdapter: webhook verification, HTML highlights, .ogg download."""

from __future__ import annotations

import json

import httpx
import pytest

from app.adapters.base import ChannelAdapterError
from app.adapters.telegram import TelegramAdapter
from app.domain.channels import (
    AttachmentType,
    CardActionButton,
    ChannelType,
    InboundAttachment,
    InboundEventKind,
    OutboundCard,
)


def test_telegram_webhook_secret_verification() -> None:
    """TelegramAdapter verifies X-Telegram-Bot-Api-Secret-Token in constant time."""
    adapter = TelegramAdapter(bot_token="123:abc", webhook_secret="tg-secret-token")
    assert (
        adapter.verify_signature({"X-Telegram-Bot-Api-Secret-Token": "tg-secret-token"}, b"{}")
        is True
    )
    assert (
        adapter.verify_signature({"x-telegram-bot-api-secret-token": "tg-secret-token"}, b"{}")
        is True
    )
    assert adapter.verify_signature({"X-Telegram-Bot-Api-Secret-Token": "wrong"}, b"{}") is False
    assert adapter.verify_signature({}, b"{}") is False


def test_telegram_parse_voice_pdf_and_callback_query() -> None:
    """TelegramAdapter parses .ogg voice notes, PDF documents, and callback_query taps."""
    adapter = TelegramAdapter(bot_token="123:abc", webhook_secret="sec")

    voice_update = {
        "update_id": 1001,
        "message": {
            "message_id": 55,
            "from": {"id": 999, "is_bot": False},
            "chat": {"id": 999, "type": "private"},
            "voice": {
                "file_id": "AwAC_voice_1",
                "file_unique_id": "u1",
                "mime_type": "audio/ogg",
                "duration": 14,
                "file_size": 12345,
            },
        },
    }
    evt_voice = adapter.parse_webhook(voice_update, tenant_id="t1", workspace_id="w1")
    assert evt_voice is not None
    assert evt_voice.channel == ChannelType.TELEGRAM
    assert evt_voice.attachments[0].type == AttachmentType.AUDIO
    assert evt_voice.attachments[0].file_id == "AwAC_voice_1"
    assert evt_voice.attachments[0].mime_type == "audio/ogg"

    pdf_update = {
        "update_id": 1002,
        "message": {
            "message_id": 56,
            "from": {"id": 999, "is_bot": False},
            "chat": {"id": 999, "type": "private"},
            "caption": "Here is my resume",
            "document": {
                "file_id": "BQAC_pdf_1",
                "file_name": "alice_resume.pdf",
                "mime_type": "application/pdf",
            },
        },
    }
    evt_pdf = adapter.parse_webhook(pdf_update, tenant_id="t1")
    assert evt_pdf is not None
    assert evt_pdf.text == "Here is my resume"
    assert evt_pdf.attachments[0].type == AttachmentType.PDF
    assert evt_pdf.attachments[0].filename == "alice_resume.pdf"

    cb_update = {
        "update_id": 1003,
        "callback_query": {
            "id": "cb_77",
            "from": {"id": 999},
            "data": "send_founder:lead_99",
            "message": {"message_id": 88, "chat": {"id": 999, "type": "private"}},
        },
    }
    evt_cb = adapter.parse_webhook(cb_update, tenant_id="t1", workspace_id="w1")
    assert evt_cb is not None
    assert evt_cb.kind == InboundEventKind.BUTTON_ACTION
    assert evt_cb.action_id == "send_founder"
    assert evt_cb.action_value == "lead_99"
    assert evt_cb.metadata["callback_query_id"] == "cb_77"


@pytest.mark.asyncio
async def test_telegram_html_render_send_edit_and_ogg_download() -> None:
    """TelegramAdapter renders HTML highlights, edits in-place, and downloads .ogg voice."""
    requests_seen: list[tuple[str, dict[str, object] | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/getFile" in url:
            return httpx.Response(200, json={"ok": True, "result": {"file_path": "voice/v1.ogg"}})
        if "/file/bot123:abc/voice/v1.ogg" in url:
            return httpx.Response(200, content=b"OggS-native-telegram-voice")
        payload = json.loads(request.content.decode("utf-8"))
        requests_seen.append((url, payload))
        return httpx.Response(
            200,
            json={"ok": True, "result": {"message_id": 777, "chat": {"id": 999}}},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = TelegramAdapter(
            bot_token="123:abc",
            webhook_secret="sec",
            http_client=client,
        )
        card = OutboundCard(
            channel=ChannelType.TELEGRAM,
            chat_id="999",
            title="Draft <1/3>",
            body="Saw your post on VectorDB & built a 80k ops/sec storage engine.",
            highlighted_phrases=["VectorDB", "80k ops/sec storage engine"],
            footer="Source: https://vector.dev/team",
            buttons=[
                CardActionButton(action_id="send_founder", label="Send", value="lead_1"),
                CardActionButton(action_id="toggle_resume", label="Resume: ON", value="lead_1"),
                CardActionButton(action_id="skip", label="Skip", value="lead_1"),
            ],
        )

        rendered = adapter.render_card(card)
        assert rendered["parse_mode"] == "HTML"
        assert "<b>Draft &lt;1/3&gt;</b>" in rendered["text"]
        assert "<b><u>VectorDB</u></b>" in rendered["text"]
        assert "<b><u>80k ops/sec storage engine</u></b>" in rendered["text"]
        assert "&amp;" in rendered["text"]
        assert "<b>" not in card.body  # plain body untouched
        assert len(rendered["reply_markup"]["inline_keyboard"]) == 2  # 2 buttons row + 1 button row

        sent = await adapter.send_card(card)
        assert sent.edited is False
        assert sent.message_id == "777"

        edited_card = card.model_copy(update={"target_message_id": "777"})
        edited = await adapter.send_card(edited_card)
        assert edited.edited is True

        ogg_bytes = await adapter.download_attachment(
            InboundAttachment(type=AttachmentType.AUDIO, file_id="AwAC_voice_1", filename="v.ogg")
        )
        assert ogg_bytes == b"OggS-native-telegram-voice"

    assert requests_seen[0][0].endswith("/bot123:abc/sendMessage")
    assert requests_seen[1][0].endswith("/bot123:abc/editMessageText")
    assert requests_seen[1][1]["message_id"] == 777  # type: ignore[index]


def test_telegram_forwarded_audio_doc_byte_limit_long_html_and_bad_msg_id() -> None:
    """TelegramAdapter classifies audio docs, caps callback_data bytes, and guards HTML length."""
    adapter = TelegramAdapter(bot_token="123:abc", webhook_secret="sec")

    forwarded_audio = {
        "update_id": 2001,
        "message": {
            "message_id": 91,
            "from": {"id": 999, "is_bot": False},
            "chat": {"id": 999, "type": "private"},
            "document": {
                "file_id": "DOC_OGG_1",
                "file_name": "memo.ogg",
                "mime_type": "audio/ogg",
            },
        },
    }
    evt = adapter.parse_webhook(forwarded_audio, tenant_id="t1")
    assert evt is not None
    assert evt.attachments[0].type == AttachmentType.AUDIO

    long_body = ("HighlightMe & more details about distributed storage. " * 120).strip()
    long_card = OutboundCard(
        channel=ChannelType.TELEGRAM,
        chat_id="999",
        title="Long Brief",
        body=long_body,
        highlighted_phrases=["HighlightMe"],
        footer="Footer",
        buttons=[
            CardActionButton(
                action_id="act",
                label="Go",
                value="🔥" * 30,  # >64 UTF-8 bytes
            )
        ],
    )
    rendered = adapter.render_card(long_card)
    assert len(rendered["text"]) <= 4096
    assert rendered["text"].count("<b><u>") == rendered["text"].count("</u></b>")
    cb_data = rendered["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    assert len(cb_data.encode("utf-8")) <= 64

    bad_edit_card = OutboundCard(
        channel=ChannelType.TELEGRAM,
        chat_id="999",
        target_message_id="not-an-int",
        body="Hello",
    )
    with pytest.raises(ChannelAdapterError, match="numeric"):
        adapter.render_card(bad_edit_card)
