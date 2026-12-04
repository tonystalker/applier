"""Unit tests for Phase 3 ChannelAdapters: WhatsApp Business API & SimplyRCS."""

from __future__ import annotations

import hashlib
import hmac
import json

import httpx
import pytest

from app.adapters.base import ChannelAdapterError
from app.adapters.rcs import SimplyRCSAdapter
from app.adapters.whatsapp import WhatsAppAdapter
from app.domain.channels import (
    AttachmentType,
    CardActionButton,
    ChannelType,
    InboundAttachment,
    InboundEventKind,
    OutboundCard,
)


def test_whatsapp_signature_challenge_and_webhook_parsing() -> None:
    adapter = WhatsAppAdapter(
        access_token="wa_tok",
        phone_number_id="12345",
        app_secret="wa_app_secret",
        verify_token="wa_verify_123",
    )
    assert adapter.verify_challenge("subscribe", "wa_verify_123") is True
    assert adapter.verify_challenge("subscribe", "wrong") is False
    assert adapter.verify_challenge("unsubscribe", "wa_verify_123") is False

    # Text message
    text_payload = {
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "messages": [
                                {
                                    "from": "447700900123",
                                    "id": "wamid.1",
                                    "type": "text",
                                    "text": {"body": "send it"},
                                }
                            ]
                        }
                    }
                ]
            }
        ]
    }
    raw = json.dumps(text_payload).encode("utf-8")
    sig = hmac.new(b"wa_app_secret", raw, hashlib.sha256).hexdigest()
    assert adapter.verify_signature({"X-Hub-Signature-256": f"sha256={sig}"}, raw) is True
    assert adapter.verify_signature({"X-Hub-Signature-256": "sha256=bad"}, raw) is False

    event = adapter.parse_webhook(text_payload, tenant_id="u1", workspace_id="w1")
    assert event is not None
    assert event.channel == ChannelType.WHATSAPP
    assert event.external_user_id == "+447700900123"
    assert event.text == "send it"
    assert event.kind == InboundEventKind.MESSAGE

    # Interactive button reply
    btn_payload = {
        "messages": [
            {
                "from": "+447700900123",
                "id": "wamid.2",
                "type": "interactive",
                "interactive": {
                    "type": "button_reply",
                    "button_reply": {"id": "hitl_send|lead_99", "title": "Send"},
                },
            }
        ]
    }
    btn_event = adapter.parse_webhook(btn_payload, tenant_id="u1")
    assert btn_event is not None
    assert btn_event.kind == InboundEventKind.BUTTON_ACTION
    assert btn_event.action_id == "hitl_send"
    assert btn_event.action_value == "lead_99"

    # Voice audio + PDF document
    audio_payload = {
        "messages": [
            {
                "from": "447700900123",
                "id": "wamid.3",
                "type": "audio",
                "audio": {"id": "media_ogg_1", "mime_type": "audio/ogg; codecs=opus"},
            }
        ]
    }
    audio_event = adapter.parse_webhook(audio_payload, tenant_id="u1")
    assert audio_event is not None
    assert audio_event.attachments[0].type == AttachmentType.AUDIO
    assert audio_event.attachments[0].file_id == "media_ogg_1"

    pdf_payload = {
        "messages": [
            {
                "from": "447700900123",
                "id": "wamid.4",
                "type": "document",
                "document": {
                    "id": "media_pdf_1",
                    "filename": "CV.pdf",
                    "mime_type": "application/pdf",
                },
            }
        ]
    }
    pdf_event = adapter.parse_webhook(pdf_payload, tenant_id="u1")
    assert pdf_event is not None
    assert pdf_event.attachments[0].type == AttachmentType.PDF
    assert pdf_event.attachments[0].filename == "CV.pdf"


def test_whatsapp_card_rendering_and_template_mode() -> None:
    adapter = WhatsAppAdapter(access_token="wa_tok", phone_number_id="12345")
    card = OutboundCard(
        card_id="c1",
        channel=ChannelType.WHATSAPP,
        chat_id="+447700900123",
        title="Draft Ready: Acme AI",
        body="Jane, noticed your v0.9 release.",
        highlighted_phrases=["v0.9 release"],
        buttons=[
            CardActionButton(action_id="hitl_send", label="Send to Founder", value="lead_1"),
            CardActionButton(action_id="hitl_skip", label="Skip", value="lead_1"),
            CardActionButton(
                action_id="open",
                label="View Source",
                url="https://acme.ai/about",
            ),
        ],
    )
    rendered = adapter.render_card(card)
    assert rendered["type"] == "interactive"
    assert rendered["to"] == "447700900123"
    assert len(rendered["interactive"]["action"]["buttons"]) == 2
    assert "*v0.9 release*" in rendered["interactive"]["body"]["text"]
    assert "https://acme.ai/about" in rendered["interactive"]["body"]["text"]

    tpl_card = card.model_copy(
        update={"metadata": {"whatsapp_template_name": "outreach_morning_drop_v1"}}
    )
    tpl_rendered = adapter.render_card(tpl_card)
    assert tpl_rendered["type"] == "template"
    assert tpl_rendered["template"]["name"] == "outreach_morning_drop_v1"

    # use_template=True uses default_template_name and strips newlines from parameters
    auto_tpl_card = card.model_copy(
        update={
            "body": "Line 1\n\nLine 2\twith tabs",
            "metadata": {"use_template": True},
        }
    )
    auto_tpl = adapter.render_card(auto_tpl_card)
    assert auto_tpl["type"] == "template"
    assert auto_tpl["template"]["name"] == "outreach_morning_drop_v1"
    body_param = auto_tpl["template"]["components"][0]["parameters"][1]["text"]
    assert "\n" not in body_param and "\t" not in body_param

    # >3 non-URL reply buttons render interactive list so Skip is never silently dropped
    five_btn_card = OutboundCard(
        card_id="c_list",
        channel=ChannelType.WHATSAPP,
        chat_id="+447700900123",
        title="Draft Ready",
        body="Jane, saw your launch.",
        buttons=[
            CardActionButton(action_id="hitl_send", label="Send to Founder", value="l1"),
            CardActionButton(action_id="hitl_send_co", label="Send to Company", value="l1"),
            CardActionButton(action_id="hitl_switch", label="Switch Playbook", value="l1"),
            CardActionButton(action_id="hitl_resume", label="Resume PDF: OFF", value="l1"),
            CardActionButton(action_id="hitl_skip", label="Skip", value="l1"),
        ],
    )
    list_rendered = adapter.render_card(five_btn_card)
    assert list_rendered["interactive"]["type"] == "list"
    row_titles = [r["title"] for r in list_rendered["interactive"]["action"]["sections"][0]["rows"]]
    assert "Skip" in row_titles
    assert len(row_titles) == 5


@pytest.mark.asyncio
async def test_whatsapp_media_download_ssrf_and_send() -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path.endswith("/media_1"):
            return httpx.Response(200, json={"url": "https://cdn.whatsapp.example/voice.ogg"})
        if request.method == "GET" and "cdn.whatsapp.example" in str(request.url):
            return httpx.Response(200, content=b"OggS-audio-bytes")
        if request.method == "POST" and request.url.path.endswith("/12345/messages"):
            return httpx.Response(200, json={"messages": [{"id": "wamid.out.1"}]})
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        adapter = WhatsAppAdapter(
            access_token="wa_tok",
            phone_number_id="12345",
            http_client=client,
        )
        data = await adapter.download_attachment(
            InboundAttachment(type=AttachmentType.AUDIO, file_id="media_1")
        )
        assert data == b"OggS-audio-bytes"

        with pytest.raises(ChannelAdapterError):
            await adapter.download_attachment(
                InboundAttachment(
                    type=AttachmentType.AUDIO,
                    url="http://127.0.0.1:8080/internal.ogg",
                )
            )

        def _failing_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("network down", request=request)

        async with httpx.AsyncClient(transport=httpx.MockTransport(_failing_handler)) as bad_client:
            bad_adapter = WhatsAppAdapter(
                access_token="wa_tok",
                phone_number_id="12345",
                http_client=bad_client,
            )
            with pytest.raises(ChannelAdapterError):
                await bad_adapter.download_attachment(
                    InboundAttachment(type=AttachmentType.AUDIO, file_id="media_1")
                )

        receipt = await adapter.send_card(
            OutboundCard(
                channel=ChannelType.WHATSAPP,
                chat_id="+447700900123",
                body="Approved and queued.",
            )
        )
        assert receipt.message_id == "wamid.out.1"


def test_simplyrcs_signature_webhook_and_rich_card_rendering() -> None:
    adapter = SimplyRCSAdapter(
        api_key="rcs_key",
        webhook_secret="rcs_secret",
        agent_id="agent_outreach",
        brand_name="Outreach Copilot",
    )
    payload = {
        "id": "rcs_m1",
        "from": "(415) 555-0142",
        "suggestion_response": {
            "text": "Send",
            "postback_data": "hitl_send|lead_7",
        },
        "media_url": "https://media.simplyrcs.com/voice.m4a",
    }
    raw = json.dumps(payload).encode("utf-8")
    sig = hmac.new(b"rcs_secret", raw, hashlib.sha256).hexdigest()
    assert adapter.verify_signature({"X-SimplyRCS-Signature": f"sha256={sig}"}, raw) is True
    assert adapter.verify_signature({"X-SimplyRCS-Secret": "rcs_secret"}, raw) is True
    assert adapter.verify_signature({"X-SimplyRCS-Signature": "bad"}, raw) is False

    event = adapter.parse_webhook(payload, tenant_id="u1", workspace_id="w1")
    assert event is not None
    assert event.channel == ChannelType.RCS
    assert event.external_user_id == "+14155550142"
    assert event.kind == InboundEventKind.BUTTON_ACTION
    assert event.action_id == "hitl_send"
    assert event.action_value == "lead_7"
    assert event.attachments[0].type == AttachmentType.AUDIO

    rendered = adapter.render_card(
        OutboundCard(
            channel=ChannelType.RCS,
            chat_id="+14155550142",
            title="Draft Ready: Acme AI",
            body="Jane, saw your v0.9 release.",
            buttons=[
                CardActionButton(action_id="hitl_send", label="Send to Founder", value="lead_7"),
                CardActionButton(action_id="open", label="Company", url="https://acme.ai"),
            ],
        )
    )
    assert rendered["to"] == "+14155550142"
    assert rendered["agent_id"] == "agent_outreach"
    assert rendered["rich_card"]["title"] == "Draft Ready: Acme AI"
    assert rendered["suggestions"][0]["type"] == "reply"
    assert rendered["suggestions"][0]["postback_data"] == "hitl_send|lead_7"
    assert rendered["suggestions"][1]["type"] == "open_url"


@pytest.mark.asyncio
async def test_simplyrcs_send_and_ssrf_guard() -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/messages"):
            return httpx.Response(200, json={"message_id": "rcs_out_1"})
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        adapter = SimplyRCSAdapter(api_key="rcs_key", http_client=client)
        with pytest.raises(ChannelAdapterError):
            await adapter.download_attachment(
                InboundAttachment(type=AttachmentType.PDF, url="http://169.254.169.254/a.pdf")
            )
        receipt = await adapter.send_card(
            OutboundCard(
                channel=ChannelType.RCS,
                chat_id="+14155550142",
                body="Morning drop ready.",
            )
        )
        assert receipt.message_id == "rcs_out_1"
