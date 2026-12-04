"""Integration tests for Redis 4s sliding debounce, voice/PDF intake, and FastAPI webhooks."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import fakeredis.aioredis
import httpx
import pytest
from pydantic import SecretStr

from app.adapters.registry import AdapterRegistry
from app.adapters.slack import SlackAdapter
from app.adapters.telegram import TelegramAdapter
from app.core.config import Settings
from app.core.crypto import TokenCipher
from app.domain.channels import (
    ChannelType,
    MergedTurn,
    OutboundCard,
)
from app.main import create_app, wire_messaging_services
from app.services.channel_identity import RedisChannelIdentityStore, TenantBinding
from app.services.debouncer import MessageIntakeService, RedisDebounceBuffer
from app.services.pdf_parser import PDFParserService
from app.services.stt import GroqWhisperSTTService
from app.workers.debounce_worker import DebounceWorker
from tests.unit.test_stt_and_pdf import build_minimal_pdf


def _slack_headers(secret: str, timestamp: int, body: bytes) -> dict[str, str]:
    basestring = f"v0:{timestamp}:".encode() + body
    sig = "v0=" + hmac.new(secret.encode("utf-8"), basestring, hashlib.sha256).hexdigest()
    return {
        "X-Slack-Request-Timestamp": str(timestamp),
        "X-Slack-Signature": sig,
    }


@pytest.mark.asyncio
async def test_sliding_4s_debounce_merges_text_voice_pdf_and_fires_first_look_once() -> None:
    """Multi-message burst slides the 4s timer, sends 'reading it now' once, and merges cleanly."""
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    now_ms = 1_700_000_000_000
    pdf_bytes = build_minimal_pdf(["Alice Resume - Built Bitcask Go KV"])

    sent_payloads: list[tuple[str, dict[str, object]]] = []
    delivered_turns: list[MergedTurn] = []

    # Track getFile calls accurately for distinguishing voice vs PDF downloads.
    file_downloads = {"count": 0}

    def ordered_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "api.groq.com" in url:
            return httpx.Response(200, json={"text": "Also target seed devtools startups in SF."})
        if "/getFile" in url:
            file_downloads["count"] += 1
            file_id = request.url.params.get("file_id")
            return httpx.Response(
                200, json={"ok": True, "result": {"file_path": f"files/{file_id}.bin"}}
            )
        if "/file/bot" in url:
            if "voice_1" in url:
                return httpx.Response(200, content=b"OggS-voice-bytes")
            return httpx.Response(200, content=pdf_bytes)
        if "sendMessage" in url:
            body = json.loads(request.content.decode("utf-8"))
            sent_payloads.append((url, body))
            return httpx.Response(
                200,
                json={"ok": True, "result": {"message_id": len(sent_payloads), "chat": {"id": 42}}},
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(ordered_handler)) as client:
        tg = TelegramAdapter(bot_token="tg-bot", webhook_secret="tg-sec", http_client=client)
        registry = AdapterRegistry()
        registry.register(tg)

        debouncer = RedisDebounceBuffer(
            fake_redis,
            window_seconds=4.0,
            clock_ms=lambda: now_ms,
        )
        intake = MessageIntakeService(
            debouncer=debouncer,
            adapters=registry,
            stt_service=GroqWhisperSTTService(api_key="gsk_test", http_client=client),
            pdf_parser=PDFParserService(),
        )

        async def on_turn(turn: MergedTurn) -> OutboundCard:
            delivered_turns.append(turn)
            return OutboundCard(
                channel=turn.channel,
                chat_id=turn.chat_id,
                title="Got your info!",
                body=f"Captured {len(turn.urls)} link(s) and {len(turn.events)} message(s).",
                highlighted_phrases=["Captured 1 link(s)"],
            )

        worker = DebounceWorker(debouncer=debouncer, adapters=registry, turn_handler=on_turn)

        # t = 0s: Message 1 (text + URL)
        ev1 = tg.parse_webhook(
            {
                "update_id": 1,
                "message": {
                    "message_id": 10,
                    "from": {"id": 42},
                    "chat": {"id": 42},
                    "text": "Here is my GitHub https://github.com/alice/bitcask-go",
                },
            },
            tenant_id="user_a",
            workspace_id="ws_a",
        )
        assert ev1 is not None
        out1 = await intake.ingest(ev1)
        assert out1.status == "buffered"
        assert out1.is_first_in_burst is True
        assert out1.first_look_sent is True
        assert len(sent_payloads) == 1
        assert sent_payloads[0][1]["text"] == "reading it now 👀"

        # Duplicate retry of update_id=1 is ignored idempotently.
        dup = await intake.ingest(ev1)
        assert dup.status == "duplicate"

        # t = 2s: Message 2 (.ogg voice note) -> slides timer to t=6s, NO duplicate first-look!
        now_ms += 2000
        ev2 = tg.parse_webhook(
            {
                "update_id": 2,
                "message": {
                    "message_id": 11,
                    "from": {"id": 42},
                    "chat": {"id": 42},
                    "voice": {"file_id": "voice_1", "mime_type": "audio/ogg", "duration": 9},
                },
            },
            tenant_id="user_a",
            workspace_id="ws_a",
        )
        assert ev2 is not None
        out2 = await intake.ingest(ev2)
        assert out2.is_first_in_burst is False
        assert out2.first_look_sent is False
        assert out2.buffer_length == 2
        assert len(sent_payloads) == 1  # Still only 1 first-look ack

        # t = 4.5s: Not due yet because message 2 slid timer to t=6s
        now_ms += 2500
        assert await worker.run_once() == 0

        # t = 5s: Message 3 (PDF resume) -> slides timer to t=9s
        now_ms += 500
        ev3 = tg.parse_webhook(
            {
                "update_id": 3,
                "message": {
                    "message_id": 12,
                    "from": {"id": 42},
                    "chat": {"id": 42},
                    "document": {
                        "file_id": "pdf_1",
                        "file_name": "resume.pdf",
                        "mime_type": "application/pdf",
                    },
                },
            },
            tenant_id="user_a",
            workspace_id="ws_a",
        )
        assert ev3 is not None
        out3 = await intake.ingest(ev3)
        assert out3.buffer_length == 3

        # t = 8.999s: Still quiet window not reached
        now_ms += 3999
        assert await worker.run_once() == 0

        # t = 9.000s: Window expires -> flushes 1 MergedTurn and sends OutboundCard
        now_ms += 1
        assert await worker.run_once() == 1
        assert len(delivered_turns) == 1
        turn = delivered_turns[0]
        assert turn.tenant_id == "user_a"
        assert turn.workspace_id == "ws_a"
        assert turn.has_voice is True
        assert turn.has_pdf is True
        assert turn.urls == ["https://github.com/alice/bitcask-go"]
        assert "Here is my GitHub https://github.com/alice/bitcask-go" in turn.combined_text
        assert "[Voice note]: Also target seed devtools startups in SF." in turn.combined_text
        assert "[PDF (resume.pdf)]: Alice Resume - Built Bitcask Go KV" in turn.combined_text
        assert len(sent_payloads) == 2
        assert "<b>Got your info!</b>" in str(sent_payloads[1][1]["text"])

        # Redis buffer list is now empty; a later message starts a fresh burst with new first-look.
        assert await fake_redis.llen("inbox:user_a:42") == 0
        now_ms += 1000
        ev4 = tg.parse_webhook(
            {
                "update_id": 4,
                "message": {
                    "message_id": 13,
                    "from": {"id": 42},
                    "chat": {"id": 42},
                    "text": "Next",
                },
            },
            tenant_id="user_a",
        )
        assert ev4 is not None
        out4 = await intake.ingest(ev4)
        assert out4.is_first_in_burst is True
        assert out4.first_look_sent is True

    await fake_redis.aclose()


@pytest.mark.asyncio
async def test_fastapi_slack_oauth_events_and_interactions_end_to_end(
    test_settings: Settings,
) -> None:
    """FastAPI Slack routes verify signatures, encrypt OAuth tokens, and handle actions."""
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    now_sec = 1_700_000_000
    slack_secret = "slack-test-secret"
    outbound_calls: list[tuple[str, dict[str, object]]] = []
    actions_handled: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/oauth.v2.access"):
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "access_token": "xoxb-secret-workspace-token",
                    "bot_user_id": "U_BOT",
                    "scope": "chat:write,im:read",
                    "team": {"id": "T_99", "name": "Foundry"},
                },
            )
        if url.endswith("/chat.postMessage") or url.endswith("/chat.update"):
            assert request.headers.get("Authorization") == "Bearer xoxb-secret-workspace-token"
            payload = json.loads(request.content.decode("utf-8"))
            outbound_calls.append((url, payload))
            return httpx.Response(200, json={"ok": True, "channel": "D_99", "ts": "1700.1"})
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock_http:
        app = create_app(test_settings)
        cipher = TokenCipher.from_settings(test_settings)
        identity_store = RedisChannelIdentityStore(fake_redis, cipher)
        slack = SlackAdapter(
            signing_secret=slack_secret,
            client_id="cid",
            client_secret="csec",
            http_client=mock_http,
            clock=lambda: float(now_sec),
        )
        registry = AdapterRegistry()
        registry.register(slack)
        debouncer = RedisDebounceBuffer(fake_redis, window_seconds=4.0)

        async def handle_action(event: object) -> OutboundCard:
            from app.domain.channels import NormalizedInboundEvent

            assert isinstance(event, NormalizedInboundEvent)
            actions_handled.append(f"{event.action_id}:{event.action_value}")
            return OutboundCard(
                channel=ChannelType.SLACK,
                chat_id=event.chat_id,
                target_message_id=event.message_id,
                external_team_id=event.external_team_id,
                body="Approved & queued for Gmail send!",
            )

        app.state.adapter_registry = registry
        app.state.identity_store = identity_store
        app.state.intake_service = MessageIntakeService(
            debouncer=debouncer,
            adapters=registry,
            stt_service=GroqWhisperSTTService(api_key="gsk_test", http_client=mock_http),
            pdf_parser=PDFParserService(),
            identity_store=identity_store,
            action_handler=handle_action,
        )

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as api:
            # 1. Slack OAuth install & callback
            install_resp = await api.get(
                "/api/v1/oauth/slack/install",
                params={"user_id": "user_99", "workspace_id": "ws_99"},
            )
            assert install_resp.status_code == 200
            state = install_resp.json()["state"]

            cb_resp = await api.get(
                "/api/v1/oauth/slack/callback",
                params={"code": "oauth_code_1", "state": state},
            )
            assert cb_resp.status_code == 200
            assert cb_resp.json()["team_id"] == "T_99"
            assert "xoxb-" not in cb_resp.text  # Never leak raw bot token in HTTP response

            # Replay same state -> 400
            replay_resp = await api.get(
                "/api/v1/oauth/slack/callback",
                params={"code": "oauth_code_1", "state": state},
            )
            assert replay_resp.status_code == 400

            # Verify bot token is encrypted at rest in Redis
            raw_stored = await fake_redis.get("slack:install:T_99")
            assert raw_stored is not None
            assert "xoxb-secret-workspace-token" not in raw_stored
            assert await identity_store.get_slack_bot_token("T_99") == "xoxb-secret-workspace-token"

            # Bind Slack user to tenant
            await identity_store.bind_channel_user(
                TenantBinding(
                    tenant_id="user_99",
                    workspace_id="ws_99",
                    channel=ChannelType.SLACK,
                    external_team_id="T_99",
                    external_user_id="U_FOUNDER",
                    external_chat_id="D_99",
                )
            )

            # 2. Invalid signature -> 401
            bad_resp = await api.post("/api/v1/webhooks/slack/events", content=b"{}")
            assert bad_resp.status_code == 401

            # 3. Valid url_verification challenge
            challenge_body = json.dumps({"type": "url_verification", "challenge": "abc"}).encode()
            chal_resp = await api.post(
                "/api/v1/webhooks/slack/events",
                content=challenge_body,
                headers=_slack_headers(slack_secret, now_sec, challenge_body),
            )
            assert chal_resp.status_code == 200
            assert chal_resp.json() == {"challenge": "abc"}

            # 4. Valid Slack message triggers instant first look & buffers
            event_body = json.dumps(
                {
                    "type": "event_callback",
                    "event_id": "Ev_slack_1",
                    "team_id": "T_99",
                    "event": {
                        "type": "message",
                        "user": "U_FOUNDER",
                        "channel": "D_99",
                        "ts": "1700.1",
                        "text": "Target Series A AI devtools companies",
                    },
                }
            ).encode()
            ev_resp = await api.post(
                "/api/v1/webhooks/slack/events",
                content=event_body,
                headers=_slack_headers(slack_secret, now_sec, event_body),
            )
            assert ev_resp.status_code == 200
            assert ev_resp.json()["is_first_in_burst"] is True
            assert ev_resp.json()["first_look_sent"] is True

            # 5. Interactive Block Kit button tap bypasses 4s debounce & updates card in-place
            interaction_payload = json.dumps(
                {
                    "type": "block_actions",
                    "team": {"id": "T_99"},
                    "user": {"id": "U_FOUNDER"},
                    "channel": {"id": "D_99"},
                    "message": {"ts": "1700.1"},
                    "actions": [
                        {"action_id": "send_founder", "value": "lead_7", "action_ts": "1700.2"}
                    ],
                }
            )
            form_bytes = urlencode({"payload": interaction_payload}).encode("utf-8")
            act_resp = await api.post(
                "/api/v1/webhooks/slack/interactions",
                content=form_bytes,
                headers={
                    **_slack_headers(slack_secret, now_sec, form_bytes),
                    "Content-Type": "application/x-www-form-urlencoded",
                },
            )
            assert act_resp.status_code == 200
            assert act_resp.json()["status"] == "action_handled"

    assert actions_handled == ["send_founder:lead_7"]
    assert outbound_calls[0][0].endswith("/chat.postMessage")
    assert outbound_calls[0][1]["text"] == "reading it now 👀"
    assert outbound_calls[1][0].endswith("/chat.update")
    assert outbound_calls[1][1]["ts"] == "1700.1"
    await fake_redis.aclose()


@pytest.mark.asyncio
async def test_fastapi_telegram_webhook_security_and_voice_intake(
    test_settings: Settings,
) -> None:
    """FastAPI Telegram webhook rejects invalid secret, answers callbacks, and buffers voice."""
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    tg_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        tg_calls.append(url)
        if "api.groq.com" in url:
            return httpx.Response(200, json={"text": "Voice command: send it"})
        if "/getFile" in url:
            return httpx.Response(200, json={"ok": True, "result": {"file_path": "voice/v.ogg"}})
        if "/file/bot" in url:
            return httpx.Response(200, content=b"OggS-audio-stream")
        if "answerCallbackQuery" in url:
            return httpx.Response(200, json={"ok": True, "result": True})
        if "sendMessage" in url or "editMessageText" in url:
            return httpx.Response(
                200, json={"ok": True, "result": {"message_id": 88, "chat": {"id": 555}}}
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock_http:
        app = create_app(test_settings)
        cipher = TokenCipher.from_settings(test_settings)
        identity_store = RedisChannelIdentityStore(fake_redis, cipher)
        await identity_store.bind_channel_user(
            TenantBinding(
                tenant_id="user_tg",
                workspace_id="ws_tg",
                channel=ChannelType.TELEGRAM,
                external_user_id="555",
                external_chat_id="555",
            )
        )

        tg = TelegramAdapter(
            bot_token="tg-bot-token",
            webhook_secret="tg-webhook-sec",
            http_client=mock_http,
        )
        registry = AdapterRegistry()
        registry.register(tg)

        app.state.adapter_registry = registry
        app.state.identity_store = identity_store
        app.state.intake_service = MessageIntakeService(
            debouncer=RedisDebounceBuffer(fake_redis, window_seconds=4.0),
            adapters=registry,
            stt_service=GroqWhisperSTTService(api_key="gsk_test", http_client=mock_http),
            pdf_parser=PDFParserService(),
            identity_store=identity_store,
        )

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as api:
            # Unauthorized without secret token
            unauth = await api.post("/api/v1/webhooks/telegram/webhook", json={"update_id": 1})
            assert unauth.status_code == 401

            # Authorized .ogg voice message
            voice_resp = await api.post(
                "/api/v1/webhooks/telegram/webhook",
                headers={"X-Telegram-Bot-Api-Secret-Token": "tg-webhook-sec"},
                json={
                    "update_id": 500,
                    "message": {
                        "message_id": 10,
                        "from": {"id": 555},
                        "chat": {"id": 555, "type": "private"},
                        "voice": {"file_id": "voice_f1", "mime_type": "audio/ogg"},
                    },
                },
            )
            assert voice_resp.status_code == 200
            assert voice_resp.json()["status"] == "buffered"
            assert voice_resp.json()["first_look_sent"] is True

            # Authorized callback_query answers spinner & handles action immediately
            cb_resp = await api.post(
                "/api/v1/webhooks/telegram/webhook",
                headers={"X-Telegram-Bot-Api-Secret-Token": "tg-webhook-sec"},
                json={
                    "update_id": 501,
                    "callback_query": {
                        "id": "cb_1",
                        "from": {"id": 555},
                        "data": "skip:lead_2",
                        "message": {"message_id": 88, "chat": {"id": 555}},
                    },
                },
            )
            assert cb_resp.status_code == 200
            assert cb_resp.json()["status"] == "action_handled"

    assert any("answerCallbackQuery" in c for c in tg_calls)
    assert any("api.groq.com" in c for c in tg_calls)
    await fake_redis.aclose()


@pytest.mark.asyncio
async def test_wire_messaging_services_unlinked_tenant_and_corrupt_attachment_resilience(
    test_settings: Settings,
) -> None:
    """Default wiring works, unlinked tenants return 200 ignored, and corrupt PDFs degrade."""
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    configured = test_settings.model_copy(
        update={
            "slack_signing_secret": SecretStr("wire-slack-secret"),
            "telegram_webhook_secret": SecretStr("wire-tg-secret"),
        }
    )
    app = create_app(configured)
    wire_messaging_services(app, redis_client=fake_redis, settings=configured)

    # Corrupt PDF attachment attached inline still buffers the accompanying text turn.
    from app.domain.channels import AttachmentType, InboundAttachment, NormalizedInboundEvent

    intake: MessageIntakeService = app.state.intake_service
    debouncer: RedisDebounceBuffer = app.state.debounce_buffer

    event = NormalizedInboundEvent(
        event_id="evt_corrupt_pdf",
        channel=ChannelType.SLACK,
        tenant_id="tenant_resilient",
        external_user_id="U1",
        chat_id="D1",
        text="Please review my profile https://github.com/alice/repo",
        attachments=[
            InboundAttachment(
                type=AttachmentType.PDF,
                filename="broken.pdf",
                raw_bytes=b"not-a-valid-pdf",
            )
        ],
    )
    outcome = await intake.ingest(event)
    assert outcome.status == "buffered"
    flushed = await debouncer.flush_chat("tenant_resilient", "D1")
    assert flushed is not None
    assert flushed.urls == ["https://github.com/alice/repo"]
    assert flushed.has_pdf is True
    assert flushed.events[0].attachments[0].extracted_text is None

    # Unlinked tenant webhook returns 200 ignored instead of 500 retry storm.
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as api:
        tg_resp = await api.post(
            "/api/v1/webhooks/telegram/webhook",
            headers={"X-Telegram-Bot-Api-Secret-Token": "wire-tg-secret"},
            json={
                "update_id": 900,
                "message": {
                    "message_id": 1,
                    "from": {"id": 99999},
                    "chat": {"id": 99999},
                    "text": "Hello before linking",
                },
            },
        )
        assert tg_resp.status_code == 200
        assert tg_resp.json() == {"status": "ignored", "reason": "unlinked_tenant"}

    await fake_redis.aclose()


@pytest.mark.asyncio
async def test_channel_identity_prevents_impersonation_and_binds_slack_oauth_installer(
    test_settings: Settings,
) -> None:
    """Unbound users in shared chats cannot impersonate bound tenants; OAuth binds installer."""
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    cipher = TokenCipher.from_settings(test_settings)
    identity_store = RedisChannelIdentityStore(fake_redis, cipher)

    await identity_store.bind_channel_user(
        TenantBinding(
            tenant_id="tenant_alice",
            workspace_id="ws_alice",
            channel=ChannelType.SLACK,
            external_team_id="T_SHARED",
            external_user_id="U_ALICE",
            external_chat_id="C_SHARED",
        )
    )

    # Bound user Alice resolves
    alice = await identity_store.resolve_tenant(
        ChannelType.SLACK,
        external_chat_id="C_SHARED",
        external_user_id="U_ALICE",
        external_team_id="T_SHARED",
    )
    assert alice is not None
    assert alice.tenant_id == "tenant_alice"

    # Unbound user Bob in the SAME shared channel MUST NOT impersonate Alice
    bob = await identity_store.resolve_tenant(
        ChannelType.SLACK,
        external_chat_id="C_SHARED",
        external_user_id="U_BOB",
        external_team_id="T_SHARED",
    )
    assert bob is None

    # Slack OAuth callback with authed_user.id binds installer for future DMs
    now_sec = 1_700_000_000
    slack_secret = "slack-oauth-sec"

    def oauth_handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith("/oauth.v2.access"):
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "access_token": "xoxb-installer-token",
                    "bot_user_id": "U_BOT",
                    "scope": "chat:write,im:read",
                    "team": {"id": "T_NEW", "name": "NewCo"},
                    "authed_user": {"id": "U_INSTALLER"},
                },
            )
        return httpx.Response(200, json={"ok": True, "channel": "D_DM_NEW", "ts": "1.1"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(oauth_handler)) as mock_http:
        app = create_app(test_settings)
        slack = SlackAdapter(
            signing_secret=slack_secret,
            client_id="cid",
            client_secret="csec",
            http_client=mock_http,
            clock=lambda: float(now_sec),
        )
        registry = AdapterRegistry()
        registry.register(slack)
        app.state.adapter_registry = registry
        app.state.identity_store = identity_store
        app.state.intake_service = MessageIntakeService(
            debouncer=RedisDebounceBuffer(fake_redis, window_seconds=4.0),
            adapters=registry,
            stt_service=GroqWhisperSTTService(api_key="gsk_test", http_client=mock_http),
            pdf_parser=PDFParserService(),
            identity_store=identity_store,
        )

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as api:
            # Denied OAuth flow consumes state and returns 400 cleanly
            deny_install = await api.get("/api/v1/oauth/slack/install", params={"user_id": "u_x"})
            deny_state = deny_install.json()["state"]
            deny_cb = await api.get(
                "/api/v1/oauth/slack/callback",
                params={"error": "access_denied", "state": deny_state},
            )
            assert deny_cb.status_code == 400
            # State was consumed
            deny_replay = await api.get(
                "/api/v1/oauth/slack/callback",
                params={"code": "c1", "state": deny_state},
            )
            assert deny_replay.status_code == 400

            # Successful OAuth flow binds (T_NEW, U_INSTALLER)
            ok_install = await api.get(
                "/api/v1/oauth/slack/install",
                params={"user_id": "tenant_installer", "workspace_id": "ws_inst"},
            )
            ok_state = ok_install.json()["state"]
            ok_cb = await api.get(
                "/api/v1/oauth/slack/callback",
                params={"code": "good_code", "state": ok_state},
            )
            assert ok_cb.status_code == 200

            # Subsequent DM from U_INSTALLER on any DM channel D_DM_NEW resolves immediately
            dm_body = json.dumps(
                {
                    "type": "event_callback",
                    "event_id": "Ev_dm_auto",
                    "team_id": "T_NEW",
                    "event": {
                        "type": "message",
                        "user": "U_INSTALLER",
                        "channel": "D_DM_NEW",
                        "ts": "1700.9",
                        "text": "Onboard me <https://github.com/installer/app|my app>",
                    },
                }
            ).encode()
            dm_resp = await api.post(
                "/api/v1/webhooks/slack/events",
                content=dm_body,
                headers=_slack_headers(slack_secret, now_sec, dm_body),
            )
            assert dm_resp.status_code == 200
            assert dm_resp.json()["status"] == "buffered"
            assert dm_resp.json()["first_look_sent"] is True

    await fake_redis.aclose()


@pytest.mark.asyncio
async def test_debounce_watch_error_isolation_chronological_sort_and_worker_loop() -> None:
    """WatchError aborts same-chat flush safely, ignores other chats, and run_forever works."""
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    now_ms = 1_700_000_000_000
    debouncer = RedisDebounceBuffer(fake_redis, window_seconds=4.0, clock_ms=lambda: now_ms)

    from app.domain.channels import NormalizedInboundEvent

    t0 = datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC)
    ev1 = NormalizedInboundEvent(
        event_id="e_1",
        channel=ChannelType.TELEGRAM,
        tenant_id="tenant_a",
        external_user_id="u_a",
        chat_id="chat_a",
        text="First message",
        received_at=t0,
    )
    ev2 = NormalizedInboundEvent(
        event_id="e_2",
        channel=ChannelType.TELEGRAM,
        tenant_id="tenant_a",
        external_user_id="u_a",
        chat_id="chat_a",
        text="Second message",
        received_at=t0 + timedelta(seconds=1),
    )
    # Push out of order (simulating slow STT on ev1 finishing after ev2)
    await debouncer.push_event(ev2)
    await debouncer.push_event(ev1)

    now_ms += 4000

    # Concurrent push on tenant_b MUST NOT trigger WatchError on tenant_a's WATCH
    ev_other = NormalizedInboundEvent(
        event_id="e_other",
        channel=ChannelType.TELEGRAM,
        tenant_id="tenant_b",
        external_user_id="u_b",
        chat_id="chat_b",
        text="Unrelated tenant",
        received_at=t0,
    )

    # Intercept zscore on debouncer's underlying pipeline via manual WATCH verification:
    async with fake_redis.pipeline(transaction=True) as pipe:
        await pipe.watch("inbox:tenant_a:chat_a")
        await debouncer.push_event(ev_other)
        pipe.multi()
        pipe.llen("inbox:tenant_a:chat_a")
        res = await pipe.execute()
        assert res == [2]

    # Now test explicit WatchError when SAME chat pushes between WATCH and EXEC:
    original_zscore = fake_redis.zscore
    injected = {"done": False}

    class _RaceRedisProxy:
        def __init__(self, inner: fakeredis.aioredis.FakeRedis) -> None:
            self._inner = inner

        def __getattr__(self, name: str) -> object:
            return getattr(self._inner, name)

        def pipeline(self, transaction: bool = True) -> object:
            pipe = self._inner.pipeline(transaction=transaction)
            orig_lrange = pipe.lrange

            async def racing_lrange(name: str, start: int, end: int) -> list[str]:
                items = await orig_lrange(name, start, end)
                if not injected["done"]:
                    injected["done"] = True
                    ev3 = NormalizedInboundEvent(
                        event_id="e_3_race",
                        channel=ChannelType.TELEGRAM,
                        tenant_id="tenant_a",
                        external_user_id="u_a",
                        chat_id="chat_a",
                        text="Arrived mid-flush!",
                        received_at=t0 + timedelta(seconds=4),
                    )
                    await debouncer.push_event(ev3)
                return list(items)

            pipe.lrange = racing_lrange  # type: ignore[method-assign]
            return pipe

    del original_zscore
    racing_debouncer = RedisDebounceBuffer(
        _RaceRedisProxy(fake_redis),  # type: ignore[arg-type]
        window_seconds=4.0,
        clock_ms=lambda: now_ms,
    )
    # Flush aborts cleanly on WatchError without deleting any message!
    aborted = await racing_debouncer.pop_due_turns()
    assert aborted == []
    assert await fake_redis.llen("inbox:tenant_a:chat_a") == 3

    # Advance clock past new 4s window and run DebounceWorker.run_forever()
    now_ms += 4000
    delivered: list[MergedTurn] = []
    stop_event = asyncio.Event()

    async def on_turn(turn: MergedTurn) -> None:
        delivered.append(turn)
        stop_event.set()
        return None

    worker = DebounceWorker(
        debouncer=debouncer,
        adapters=AdapterRegistry(),
        turn_handler=on_turn,
        poll_interval_seconds=0.01,
    )
    await asyncio.wait_for(worker.run_forever(stop_event), timeout=2.0)

    assert len(delivered) == 2
    by_tenant = {t.tenant_id: t for t in delivered}
    assert set(by_tenant.keys()) == {"tenant_a", "tenant_b"}
    turn_a = by_tenant["tenant_a"]
    assert [e.event_id for e in turn_a.events] == ["e_1", "e_2", "e_3_race"]
    assert turn_a.combined_text == "First message\n\nSecond message\n\nArrived mid-flush!"
    await fake_redis.aclose()


@pytest.mark.asyncio
async def test_telegram_expired_callback_query_does_not_fail_webhook(
    test_settings: Settings,
) -> None:
    """If Telegram answerCallbackQuery returns 400 (expired query), action still succeeds."""
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    actions: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "answerCallbackQuery" in str(request.url):
            return httpx.Response(400, json={"ok": False, "description": "query is too old"})
        return httpx.Response(200, json={"ok": True, "result": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock_http:
        app = create_app(test_settings)
        cipher = TokenCipher.from_settings(test_settings)
        identity_store = RedisChannelIdentityStore(fake_redis, cipher)
        await identity_store.bind_channel_user(
            TenantBinding(
                tenant_id="u_tg",
                channel=ChannelType.TELEGRAM,
                external_user_id="777",
                external_chat_id="777",
            )
        )
        tg = TelegramAdapter(bot_token="tg-tok", webhook_secret="tg-sec", http_client=mock_http)
        registry = AdapterRegistry()
        registry.register(tg)

        async def handle_action(event: object) -> None:
            from app.domain.channels import NormalizedInboundEvent

            assert isinstance(event, NormalizedInboundEvent)
            actions.append(f"{event.action_id}:{event.action_value}")
            return None

        app.state.adapter_registry = registry
        app.state.identity_store = identity_store
        app.state.intake_service = MessageIntakeService(
            debouncer=RedisDebounceBuffer(fake_redis, window_seconds=4.0),
            adapters=registry,
            stt_service=GroqWhisperSTTService(api_key="gsk_test", http_client=mock_http),
            pdf_parser=PDFParserService(),
            identity_store=identity_store,
            action_handler=handle_action,
        )

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as api:
            resp = await api.post(
                "/api/v1/webhooks/telegram/webhook",
                headers={"X-Telegram-Bot-Api-Secret-Token": "tg-sec"},
                json={
                    "update_id": 800,
                    "callback_query": {
                        "id": "old_cb",
                        "from": {"id": 777},
                        "data": "send_founder:lead_8",
                        "message": {"message_id": 5, "chat": {"id": 777}},
                    },
                },
            )
            assert resp.status_code == 200
            assert resp.json()["status"] == "action_handled"

    assert actions == ["send_founder:lead_8"]
    await fake_redis.aclose()


@pytest.mark.asyncio
async def test_intake_updates_preferred_chat_on_inbound_event(test_settings: Settings) -> None:
    """MessageIntakeService refreshes preferred_chat whenever a user messages from a channel."""
    from app.domain.channels import NormalizedInboundEvent

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    cipher = TokenCipher.from_settings(test_settings)
    identity_store = RedisChannelIdentityStore(fake_redis, cipher)
    intake = MessageIntakeService(
        debouncer=RedisDebounceBuffer(fake_redis, window_seconds=4.0),
        adapters=AdapterRegistry(),
        stt_service=GroqWhisperSTTService(api_key="gsk_test"),
        pdf_parser=PDFParserService(),
        identity_store=identity_store,
    )

    event = NormalizedInboundEvent(
        event_id="ev_pref_1",
        channel=ChannelType.SLACK,
        tenant_id="tenant_pref",
        workspace_id="ws_pref",
        external_user_id="U_PREF",
        external_team_id="T_PREF",
        chat_id="D_PREF_CHAT",
        text="hello",
    )
    outcome = await intake.ingest(event)
    assert outcome.status == "buffered"

    preferred = await identity_store.get_preferred_chat("tenant_pref", workspace_id="ws_pref")
    assert preferred is not None
    assert preferred.channel == ChannelType.SLACK
    assert preferred.chat_id == "D_PREF_CHAT"
    assert preferred.external_team_id == "T_PREF"
    await fake_redis.aclose()
