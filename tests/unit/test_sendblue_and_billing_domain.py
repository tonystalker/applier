"""Unit tests for Part 10 Sendblue (iMessage/RCS/SMS) adapter and MoR billing contracts."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime

import httpx
import pytest

from app.adapters.base import ChannelAdapterError
from app.adapters.sendblue import SendblueAdapter
from app.domain.billing import (
    PLAN_ENTITLEMENTS,
    BillingProvider,
    SubscriptionStatus,
    resolve_plan_tier_from_hint,
    should_downgrade_to_free,
)
from app.domain.channels import AttachmentType, CardActionButton, ChannelType, OutboundCard
from app.domain.enums import PlanTier
from app.domain.saas import (
    extract_verify_code,
    generate_verification_code,
    normalize_e164_phone,
)
from app.services.billing import (
    parse_dodo_webhook_event,
    parse_paddle_webhook_event,
    verify_dodo_webhook_signature,
    verify_paddle_webhook_signature,
)


def test_phone_normalization_and_verify_code_helpers() -> None:
    """E.164 normalization handles US/global numbers and rejects invalid strings."""
    assert normalize_e164_phone("(415) 555-0199") == "+14155550199"
    assert normalize_e164_phone("1-415-555-0199") == "+14155550199"
    assert normalize_e164_phone("+44 20 7946 0958") == "+442079460958"
    with pytest.raises(ValueError):
        normalize_e164_phone("not-a-phone")
    with pytest.raises(ValueError):
        normalize_e164_phone("123")

    code = generate_verification_code(6)
    assert len(code) == 6
    assert extract_verify_code(f"Hey! verify {code.lower()}") == code
    assert extract_verify_code(code) == code
    assert extract_verify_code("no code here") is None


def test_sendblue_signature_parse_and_render_card() -> None:
    """SendblueAdapter verifies HMAC, parses iMessage/RCS/SMS payloads, and renders clean cards."""
    secret = "sb_webhook_secret_123"
    adapter = SendblueAdapter(
        api_key="sb_key",
        api_secret="sb_api_sec",
        webhook_secret=secret,
        from_number="+15550001111",
    )

    body_dict = {
        "message_handle": "msg_abc123",
        "from_number": "(415) 555-0142",
        "to_number": "+15550001111",
        "is_outbound": False,
        "service": "iMessage",
        "content": "Make it shorter and mention my Go repo",
        "media_url": "https://storage.googleapis.com/sendblue-media/voice_note.m4a",
    }
    raw_body = json.dumps(body_dict).encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()

    assert adapter.verify_signature({"X-Sendblue-Signature": sig}, raw_body) is True
    assert adapter.verify_signature({"X-Sendblue-Signature": f"sha256={sig}"}, raw_body) is True
    assert adapter.verify_signature({"sb-signing-secret": secret}, raw_body) is True
    assert adapter.verify_signature({"X-Sendblue-Signature": "bad"}, raw_body) is False

    event = adapter.parse_webhook(body_dict, tenant_id="user_1", workspace_id="ws_1")
    assert event is not None
    assert event.channel == ChannelType.SENDBLUE
    assert event.chat_id == "+14155550142"
    assert event.external_user_id == "+14155550142"
    assert event.metadata["service"] == "iMessage"
    assert len(event.attachments) == 1
    assert event.attachments[0].type == AttachmentType.AUDIO
    assert event.attachments[0].filename == "voice_note.m4a"

    # Outbound echoes are ignored cleanly
    assert adapter.parse_webhook({**body_dict, "is_outbound": True}, tenant_id="user_1") is None

    # Render card stays clean plain text (zero HTML/Markdown tags) and fits 1600-char ceiling
    card = OutboundCard(
        channel=ChannelType.SENDBLUE,
        chat_id="+14155550142",
        title="Draft for Acme AI",
        body="Hi Jane,\n\nSaw your new Go WAL PR.\n\nBest,\nAlex",
        highlighted_phrases=["Go WAL PR"],
        footer="To: jane@acme.ai",
        buttons=[
            CardActionButton(action_id="hitl_send", label="Send to Founder", value="lead_1"),
            CardActionButton(
                action_id="social_url",
                label="Open LinkedIn",
                url="https://linkedin.com/in/jane",
            ),
        ],
    )
    rendered = adapter.render_card(card)
    assert rendered["number"] == "+14155550142"
    assert rendered["from_number"] == "+15550001111"
    assert "<b>" not in rendered["content"]
    assert "Key personalization: Go WAL PR" in rendered["content"]
    assert "Open LinkedIn: https://linkedin.com/in/jane" in rendered["content"]


@pytest.mark.asyncio
async def test_sendblue_ssrf_media_block_and_send_card() -> None:
    """SendblueAdapter blocks SSRF media URLs and posts outbound messages with API headers."""
    captured: list[tuple[str, dict[str, object], str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/send-message":
            captured.append(
                (
                    str(request.url),
                    json.loads(request.content.decode("utf-8")),
                    request.headers.get("sb-api-key-id"),
                )
            )
            return httpx.Response(200, json={"message_handle": "sb_out_99", "status": "QUEUED"})
        return httpx.Response(200, content=b"audio-bytes")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = SendblueAdapter(
            api_key="sb_k",
            api_secret="sb_s",
            webhook_secret="sb_wh",
            from_number="+15550001111",
            http_client=client,
        )
        receipt = await adapter.send_card(
            OutboundCard(
                channel=ChannelType.SENDBLUE,
                chat_id="4155550199",
                body="Hello from iMessage copilot!",
            )
        )
        assert receipt.message_id == "sb_out_99"
        assert captured[0][1]["number"] == "+14155550199"
        assert captured[0][2] == "sb_k"

        # SSRF guard blocks metadata IP media URL
        from app.domain.channels import InboundAttachment

        with pytest.raises(ChannelAdapterError, match="Blocked unsafe Sendblue media URL"):
            await adapter.download_attachment(
                InboundAttachment(
                    type=AttachmentType.AUDIO,
                    url="http://169.254.169.254/latest/meta-data/",
                )
            )


def test_dodo_and_paddle_webhook_signatures_and_parsing() -> None:
    """Dodo Standard Webhooks and Paddle HMAC signatures verify accurately and block replays."""
    now = datetime(2026, 11, 29, 12, 0, 0, tzinfo=UTC)
    raw_secret_bytes = b"dodo_super_secret_key_32bytes!!"
    whsec_secret = "whsec_" + base64.b64encode(raw_secret_bytes).decode("ascii")
    wh_id = "msg_dodo_1"
    wh_ts = str(int(now.timestamp()))
    dodo_payload = {
        "id": "evt_dodo_1",
        "type": "subscription.active",
        "data": {
            "subscription_id": "sub_dodo_9",
            "product_id": "prod_job_pro",
            "status": "active",
            "customer": {"customer_id": "cus_1", "email": "alice@example.com"},
            "metadata": {"user_id": "11111111-1111-1111-1111-111111111111"},
        },
    }
    dodo_raw = json.dumps(dodo_payload).encode("utf-8")
    signed_msg = f"{wh_id}.{wh_ts}.".encode() + dodo_raw
    dodo_sig = "v1," + base64.b64encode(
        hmac.new(raw_secret_bytes, signed_msg, hashlib.sha256).digest()
    ).decode("ascii")
    dodo_headers = {
        "webhook-id": wh_id,
        "webhook-timestamp": wh_ts,
        "webhook-signature": dodo_sig,
    }
    assert verify_dodo_webhook_signature(whsec_secret, dodo_headers, dodo_raw, now=now) is True
    # Replay older than 5 minutes fails
    stale_headers = {**dodo_headers, "webhook-timestamp": str(int(now.timestamp()) - 600)}
    assert verify_dodo_webhook_signature(whsec_secret, stale_headers, dodo_raw, now=now) is False

    parsed_dodo = parse_dodo_webhook_event(
        dodo_payload,
        headers=dodo_headers,
        product_map={"prod_job_pro": PlanTier.JOB_PRO},
    )
    assert parsed_dodo.provider == BillingProvider.DODO
    assert parsed_dodo.plan_tier == PlanTier.JOB_PRO
    assert parsed_dodo.status == SubscriptionStatus.ACTIVE
    assert parsed_dodo.customer_email == "alice@example.com"

    # Paddle signature verification + parsing
    paddle_secret = "pdl_ntfset_secret_123"
    paddle_payload = {
        "event_id": "evt_pdl_1",
        "event_type": "subscription.canceled",
        "data": {
            "id": "sub_pdl_5",
            "customer_id": "ctm_5",
            "status": "canceled",
            "custom_data": {"user_id": "11111111-1111-1111-1111-111111111111"},
            "items": [{"price": {"id": "pri_growth"}}],
        },
    }
    paddle_raw = json.dumps(paddle_payload).encode("utf-8")
    paddle_ts = str(int(now.timestamp()))
    h1 = hmac.new(
        paddle_secret.encode("utf-8"),
        f"{paddle_ts}:".encode() + paddle_raw,
        hashlib.sha256,
    ).hexdigest()
    paddle_headers = {"Paddle-Signature": f"ts={paddle_ts};h1={h1}"}
    assert verify_paddle_webhook_signature(paddle_secret, paddle_headers, paddle_raw, now=now)
    parsed_paddle = parse_paddle_webhook_event(
        paddle_payload, product_map={"pri_growth": PlanTier.GROWTH}
    )
    assert parsed_paddle.plan_tier == PlanTier.GROWTH
    assert parsed_paddle.status == SubscriptionStatus.CANCELLED
    assert should_downgrade_to_free(parsed_paddle.status) is True
    assert PLAN_ENTITLEMENTS[PlanTier.FREE].daily_send_limit == 0
    assert PLAN_ENTITLEMENTS[PlanTier.GROWTH].daily_send_limit == 30
    assert resolve_plan_tier_from_hint("weekly_sprint") == PlanTier.WEEKLY_SPRINT


def test_dodo_missing_event_id_paddle_price_precedence_and_worker_registry(
    test_settings: object,
) -> None:
    """Dodo events without id never collide on subscription_id, and workers register Sendblue."""
    from app.core.config import Settings
    from app.workers.__main__ import _build_adapter_registry

    assert isinstance(test_settings, Settings)
    registry = _build_adapter_registry(test_settings, httpx.AsyncClient())
    assert registry.has(ChannelType.SLACK)
    assert registry.has(ChannelType.TELEGRAM)
    assert registry.has(ChannelType.SENDBLUE)

    ev_active = parse_dodo_webhook_event(
        {
            "type": "subscription.active",
            "data": {"subscription_id": "sub_same", "status": "active"},
        }
    )
    ev_cancel = parse_dodo_webhook_event(
        {
            "type": "subscription.cancelled",
            "data": {"subscription_id": "sub_same", "status": "cancelled"},
        }
    )
    assert ev_active.event_id != ev_cancel.event_id

    # Authoritative Paddle price_id wins over stale checkout custom_data.plan_tier
    upgraded = parse_paddle_webhook_event(
        {
            "event_id": "evt_up_99",
            "event_type": "subscription.updated",
            "data": {
                "id": "sub_pdl_99",
                "status": "active",
                "custom_data": {"plan_tier": "JOB_PRO"},
                "items": [{"price": {"id": "pri_growth"}}],
            },
        },
        product_map={"pri_growth": PlanTier.GROWTH},
    )
    assert upgraded.plan_tier == PlanTier.GROWTH
