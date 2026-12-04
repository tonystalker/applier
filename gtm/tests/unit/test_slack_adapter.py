"""Unit tests for SlackAdapter: signatures, OAuth2, parsing, Block Kit, and edits."""

from __future__ import annotations

import hashlib
import hmac
import json

import httpx
import pytest

from app.adapters.base import ChannelAdapterError
from app.adapters.slack import SlackAdapter
from app.domain.channels import (
    AttachmentType,
    CardActionButton,
    ChannelType,
    InboundAttachment,
    InboundEventKind,
    OutboundCard,
)


def _sign_slack(secret: str, timestamp: int, body: bytes) -> dict[str, str]:
    basestring = f"v0:{timestamp}:".encode() + body
    sig = "v0=" + hmac.new(secret.encode("utf-8"), basestring, hashlib.sha256).hexdigest()
    return {
        "X-Slack-Request-Timestamp": str(timestamp),
        "X-Slack-Signature": sig,
    }


def test_slack_signature_verification_and_replay_protection() -> None:
    """SlackAdapter validates v0 HMAC-SHA256 signatures and rejects stale timestamps."""
    secret = "slack-signing-secret-xyz"
    now = 1_700_000_000.0
    adapter = SlackAdapter(signing_secret=secret, clock=lambda: now)
    body = b'{"type":"event_callback"}'

    valid_headers = _sign_slack(secret, int(now) - 30, body)
    assert adapter.verify_signature(valid_headers, body) is True

    # Case-insensitive header lookup
    lower_headers = {k.lower(): v for k, v in valid_headers.items()}
    assert adapter.verify_signature(lower_headers, body) is True

    # Tampered body
    assert adapter.verify_signature(valid_headers, b'{"type":"tampered"}') is False

    # Replay > 300 seconds old
    expired_headers = _sign_slack(secret, int(now) - 301, body)
    assert adapter.verify_signature(expired_headers, body) is False


@pytest.mark.asyncio
async def test_slack_oauth_install_and_code_exchange() -> None:
    """SlackAdapter generates OAuth install URLs and exchanges codes for workspace tokens."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://slack.com/api/oauth.v2.access"
        return httpx.Response(
            200,
            json={
                "ok": True,
                "access_token": "xoxb-multi-workspace-token",
                "bot_user_id": "U_BOT_1",
                "scope": "chat:write,im:read,files:read",
                "team": {"id": "T_ACME", "name": "Acme Corp"},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = SlackAdapter(
            client_id="client_123",
            client_secret="secret_456",
            redirect_uri="http://localhost:8001/api/v1/oauth/slack/callback",
            http_client=client,
        )
        url = adapter.build_oauth_install_url(state="csrf_state_1")
        assert "client_id=client_123" in url
        assert "state=csrf_state_1" in url

        result = await adapter.exchange_oauth_code(code="temp_code")
        assert result == {
            "team_id": "T_ACME",
            "team_name": "Acme Corp",
            "bot_user_id": "U_BOT_1",
            "access_token": "xoxb-multi-workspace-token",
            "scopes": ["chat:write", "im:read", "files:read"],
        }


def test_slack_parse_events_and_block_actions() -> None:
    """SlackAdapter normalizes messages with files, ignores bots, and parses button taps."""
    adapter = SlackAdapter(signing_secret="sec")

    msg_payload = {
        "type": "event_callback",
        "event_id": "Ev123",
        "team_id": "T_1",
        "event": {
            "type": "message",
            "user": "U_ALICE",
            "channel": "D_DM1",
            "ts": "1700000000.0001",
            "text": "Check my resume and voice note",
            "files": [
                {
                    "id": "F_PDF",
                    "name": "resume.pdf",
                    "mimetype": "application/pdf",
                    "url_private_download": "https://files.slack.com/files-pri/T1/resume.pdf",
                    "size": 2048,
                },
                {
                    "id": "F_AUD",
                    "name": "clip.m4a",
                    "mimetype": "audio/mp4",
                    "url_private_download": "https://files.slack.com/files-pri/T1/clip.m4a",
                },
            ],
        },
    }
    event = adapter.parse_webhook(msg_payload, tenant_id="tenant-1", workspace_id="ws-1")
    assert event is not None
    assert event.channel == ChannelType.SLACK
    assert event.kind == InboundEventKind.MESSAGE
    assert event.tenant_id == "tenant-1"
    assert [a.type for a in event.attachments] == [AttachmentType.PDF, AttachmentType.AUDIO]

    bot_echo = {
        "type": "event_callback",
        "event_id": "EvBot",
        "event": {"type": "message", "bot_id": "B_1", "channel": "D_DM1", "text": "echo"},
    }
    assert adapter.parse_webhook(bot_echo, tenant_id="tenant-1") is None

    action_payload = {
        "type": "block_actions",
        "team": {"id": "T_1"},
        "user": {"id": "U_ALICE"},
        "channel": {"id": "D_DM1"},
        "message": {"ts": "1700000005.0002"},
        "actions": [{"action_id": "send_founder", "value": "lead_42", "action_ts": "1700000009"}],
    }
    action_evt = adapter.parse_webhook(action_payload, tenant_id="tenant-1", workspace_id="ws-1")
    assert action_evt is not None
    assert action_evt.kind == InboundEventKind.BUTTON_ACTION
    assert action_evt.action_id == "send_founder"
    assert action_evt.action_value == "lead_42"
    assert action_evt.message_id == "1700000005.0002"


@pytest.mark.asyncio
async def test_slack_block_kit_render_send_update_and_download() -> None:
    """SlackAdapter renders Block Kit highlights, posts/updates cards, and downloads files."""
    calls: list[tuple[str, str, dict[str, object] | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "files.slack.com" in str(request.url):
            assert request.headers.get("Authorization") == "Bearer xoxb-workspace"
            return httpx.Response(200, content=b"%PDF-private-bytes")
        body = json.loads(request.content.decode("utf-8"))
        calls.append((request.method, str(request.url), body))
        return httpx.Response(200, json={"ok": True, "channel": "D_1", "ts": "1700000010.0001"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = SlackAdapter(http_client=client)
        card = OutboundCard(
            channel=ChannelType.SLACK,
            chat_id="D_1",
            title="Draft for Acme <AI>",
            body="Saw Acme AI shipped v2 & built a Bitcask Go engine.",
            highlighted_phrases=["shipped v2", "Bitcask Go"],
            footer="Source: https://acme.ai/about",
            buttons=[
                CardActionButton(
                    action_id="send_founder",
                    label="Send Email",
                    value="lead_1",
                    style="primary",
                ),
                CardActionButton(
                    action_id="skip_lead",
                    label="Skip",
                    value="lead_1",
                    style="danger",
                ),
            ],
        )
        rendered = adapter.render_card(card)
        section_text = rendered["blocks"][1]["text"]["text"]
        assert "*shipped v2*" in section_text
        assert "*Bitcask Go*" in section_text
        assert "&amp;" in section_text
        assert "*" not in card.body  # plain body untouched

        receipt_new = await adapter.send_card(card, bot_token="xoxb-workspace")
        assert receipt_new.edited is False
        assert receipt_new.message_id == "1700000010.0001"

        updated_card = card.model_copy(update={"target_message_id": "1700000010.0001"})
        receipt_edit = await adapter.send_card(updated_card, bot_token="xoxb-workspace")
        assert receipt_edit.edited is True

        downloaded = await adapter.download_attachment(
            InboundAttachment(
                type=AttachmentType.PDF,
                url="https://files.slack.com/files-pri/T1/resume.pdf",
            ),
            bot_token="xoxb-workspace",
        )
        assert downloaded == b"%PDF-private-bytes"

        with pytest.raises(ChannelAdapterError):
            await adapter.send_card(card, bot_token=None)

    assert calls[0][1].endswith("/chat.postMessage")
    assert calls[1][1].endswith("/chat.update")


@pytest.mark.asyncio
async def test_slack_mrkdwn_url_unescape_subtype_guard_and_long_card_chunking() -> None:
    """SlackAdapter unescapes <url|label>, ignores message_changed, and chunks >3000 chars."""
    adapter = SlackAdapter(signing_secret="sec")

    link_msg = {
        "type": "event_callback",
        "event_id": "EvLink1",
        "team_id": "T_1",
        "event": {
            "type": "message",
            "user": "U_ALICE",
            "channel": "D_1",
            "ts": "1700.5",
            "text": "See <https://github.com/alice/repo|repo> &amp; <https://alice.dev>",
        },
    }
    evt = adapter.parse_webhook(link_msg, tenant_id="t1")
    assert evt is not None
    assert evt.text == "See https://github.com/alice/repo & https://alice.dev"

    changed_msg = {
        "type": "event_callback",
        "event_id": "EvEdit",
        "team_id": "T_1",
        "event": {
            "type": "message",
            "subtype": "message_changed",
            "channel": "D_1",
            "ts": "1700.6",
        },
    }
    assert adapter.parse_webhook(changed_msg, tenant_id="t1") is None

    long_body = ("Line with concrete details about Bitcask Go engine.\n" * 90).strip()
    long_card = OutboundCard(
        channel=ChannelType.SLACK,
        chat_id="D_1",
        body=long_body,
        highlighted_phrases=["Bitcask Go"],
    )
    rendered = adapter.render_card(long_card)
    section_blocks = [b for b in rendered["blocks"] if b["type"] == "section"]
    assert len(section_blocks) >= 2
    assert all(len(b["text"]["text"]) <= 3000 for b in section_blocks)

    # authed_user.id is returned when Slack includes it in oauth.v2.access
    def oauth_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "ok": True,
                "access_token": "xoxb-1",
                "bot_user_id": "U_BOT",
                "scope": "chat:write",
                "team": {"id": "T_1", "name": "Acme"},
                "authed_user": {"id": "U_INSTALLER"},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(oauth_handler)) as client:
        oauth_adapter = SlackAdapter(client_id="cid", client_secret="csec", http_client=client)
        exchanged = await oauth_adapter.exchange_oauth_code(code="c1")
        assert exchanged["authed_user_id"] == "U_INSTALLER"
