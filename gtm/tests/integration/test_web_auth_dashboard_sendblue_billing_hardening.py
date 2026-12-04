"""Integration tests for Part 10 Web Trust Front-Door, Sendblue Verify, Billing & Hardening."""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from datetime import UTC, datetime

import fakeredis.aioredis
import httpx
import pytest
from langgraph.store.memory import InMemoryStore
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import create_async_engine

from app.agents.profile_manager import AsyncSessionProvider
from app.core.config import Settings
from app.core.crypto import TokenCipher
from app.db.base import Base
from app.db.repositories import (
    ApplicationLedgerRepository,
    SharedStartupRepository,
)
from app.domain.enums import LeadStatus, VerificationStatus
from app.main import (
    create_app,
    wire_discovery_services,
    wire_messaging_services,
    wire_web_and_billing_services,
)
from app.memory.crawlers import CrawlerRouter
from app.memory.pipeline import LinkIngestionPipeline
from app.memory.store import TenantMemoryStore
from app.services.gmail_sender import GmailAPIClient
from app.services.send_queue import JitteredSendQueueService
from tests.unit.test_stt_and_pdf import build_minimal_pdf


def _dodo_hex_headers(secret: str, raw_body: bytes) -> dict[str, str]:
    sig = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return {"X-Dodo-Signature": sig}


def _paddle_headers(secret: str, raw_body: bytes, ts: int) -> dict[str, str]:
    h1 = hmac.new(
        secret.encode("utf-8"),
        f"{ts}:".encode() + raw_body,
        hashlib.sha256,
    ).hexdigest()
    return {"Paddle-Signature": f"ts={ts};h1={h1}"}


def _sendblue_headers(secret: str, raw_body: bytes) -> dict[str, str]:
    sig = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return {"X-Sendblue-Signature": sig}


@pytest.mark.asyncio
async def test_web_front_door_auth_onboarding_playbooks_ledger_and_isolation(
    test_settings: Settings,
) -> None:
    """End-to-end Web App auth, onboarding, mode switch, playbooks, ledger & tenant isolation."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    raw_store = InMemoryStore()
    memory_store = TenantMemoryStore(raw_store)

    configured = test_settings.model_copy(
        update={
            "sendblue_api_key": SecretStr("sb_key"),
            "sendblue_api_secret": SecretStr("sb_sec"),
            "sendblue_webhook_secret": SecretStr("sb_wh_sec"),
            "sendblue_from_number": "+15551234567",
            "dodo_api_key": SecretStr("dodo_api_123"),
            "dodo_webhook_secret": SecretStr("dodo_wh_secret"),
            "dodo_product_growth": "prod_growth",
            "paddle_webhook_secret": SecretStr("paddle_wh_secret"),
            "paddle_price_weekly_sprint": "pri_weekly_sprint",
            "rate_limit_auth_requests_per_minute": 30,
        }
    )

    outbound_sendblue: list[dict[str, object]] = []

    def http_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "api.sendblue.co/api/send-message" in url:
            outbound_sendblue.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"message_handle": "sb_welcome_1", "status": "QUEUED"})
        if "media.sendblue.test/voice.m4a" in url:
            return httpx.Response(200, content=b"m4a-voice-bytes")
        if "api.groq.com" in url:
            return httpx.Response(200, json={"text": "Send it to the founder now"})
        if "live.dodopayments.com/checkouts" in url:
            return httpx.Response(
                200,
                json={
                    "session_id": "chk_123",
                    "checkout_url": "https://checkout.dodopayments.com/chk_123",
                },
            )
        if "r.jina.ai" in url:
            return httpx.Response(
                200,
                text=(
                    "# Alice Portfolio\n"
                    "Built a Bitcask-inspired key-value storage engine in Go with an append-only "
                    "write-ahead log, in-memory hash index, segment compaction, and HTTP + CLI "
                    "interfaces benchmarked at 100k ops/sec across concurrent workloads."
                ),
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(http_handler)) as mock_http:
        app = create_app(configured)
        app.state.redis_client = fake_redis
        wire_messaging_services(
            app, redis_client=fake_redis, settings=configured, http_client=mock_http
        )
        wire_discovery_services(app, db_engine=engine, settings=configured, http_client=mock_http)
        wire_web_and_billing_services(
            app,
            db_engine=engine,
            redis_client=fake_redis,
            settings=configured,
            raw_store=raw_store,
            http_client=mock_http,
        )
        # Attach a deterministic ProofCard distiller pipeline so link ingestion works offline
        from app.domain.crawler import ExtractedDocument
        from app.domain.enums import ProofCategory
        from app.domain.memory import ProofCardSchema, deterministic_proof_id

        class _StubDistiller:
            async def distill(
                self,
                document: ExtractedDocument,
                *,
                user_note: str | None = None,
                max_cards: int = 5,
            ) -> list[ProofCardSchema]:
                del user_note, max_cards
                headline = "Built Bitcask Go KV storage engine"
                return [
                    ProofCardSchema(
                        proof_id=deterministic_proof_id(document.source_url, headline),
                        source_url=document.source_url,
                        category=ProofCategory.PROJECT,
                        headline=headline,
                        concrete_details="Append-only log + HTTP API reaching 100k ops/sec",
                        tags=["go", "storage"],
                    )
                ]

        app.state.link_ingestion_pipeline = LinkIngestionPipeline(
            crawler=CrawlerRouter.from_settings(configured, http_client=mock_http),
            memory_store=memory_store,
            distiller=_StubDistiller(),
        )
        session_provider: AsyncSessionProvider = app.state.session_provider
        app.state.send_queue_service = JitteredSendQueueService(
            session_provider=session_provider,
            redis_client=fake_redis,
            gmail_client=GmailAPIClient.from_settings(
                configured, session_provider=session_provider, http_client=mock_http
            ),
            memory_store=memory_store,
            cipher=TokenCipher.from_settings(configured),
        )

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as api:
            # 1. Magic-link auth + security headers
            ml_resp = await api.post(
                "/api/v1/auth/magic-link",
                json={"email": "alice@example.com", "full_name": "Alice Dev"},
            )
            assert ml_resp.status_code == 200
            assert "no-store" in ml_resp.headers["cache-control"]
            assert ml_resp.headers["x-content-type-options"] == "nosniff"
            assert ml_resp.headers["x-frame-options"] == "DENY"
            dev_code = ml_resp.json()["dev_code"]

            verify_resp = await api.post(
                "/api/v1/auth/verify",
                json={"email": "alice@example.com", "code": dev_code},
            )
            assert verify_resp.status_code == 200
            alice_data = verify_resp.json()
            alice_token = alice_data["access_token"]
            alice_id = alice_data["user"]["id"]
            alice_ws_id = alice_data["workspace"]["id"]
            alice_headers = {"Authorization": f"Bearer {alice_token}"}

            # Replay same code fails
            replay = await api.post(
                "/api/v1/auth/verify",
                json={"email": "alice@example.com", "code": dev_code},
            )
            assert replay.status_code == 401

            # 2. Dashboard overview & workspace settings update (cross-product mode blocked)
            ov1 = await api.get("/api/v1/dashboard/overview", headers=alice_headers)
            assert ov1.status_code == 200
            assert ov1.json()["workspace"]["mode"] == "PRODUCT_MARKETING"
            assert ov1.json()["onboarding"]["is_complete"] is False

            blocked_sw = await api.patch(
                "/api/v1/dashboard/workspace",
                headers=alice_headers,
                json={"mode": "JOB_HUNT"},
            )
            assert blocked_sw.status_code == 400

            sw_resp = await api.patch(
                "/api/v1/dashboard/workspace",
                headers=alice_headers,
                json={"mode": "PRODUCT_MARKETING", "daily_cap": 12, "timezone": "America/New_York"},
            )
            assert sw_resp.status_code == 200
            assert sw_resp.json()["workspace"]["mode"] == "PRODUCT_MARKETING"
            assert sw_resp.json()["workspace"]["daily_cap"] == 12

            # 3. Profile update + link ingestion (with SSRF guard) + PDF resume upload
            ssrf_resp = await api.post(
                "/api/v1/dashboard/onboarding/links",
                headers=alice_headers,
                json={"url": "http://127.0.0.1:8000/secret"},
            )
            assert ssrf_resp.status_code == 400

            link_resp = await api.post(
                "/api/v1/dashboard/onboarding/links",
                headers=alice_headers,
                json={"url": "https://alice.dev/?utm_source=x", "label": "portfolio"},
            )
            assert link_resp.status_code == 200
            assert link_resp.json()["status"] == "ingested"

            cards_resp = await api.get("/api/v1/dashboard/proof-cards", headers=alice_headers)
            assert cards_resp.status_code == 200
            assert len(cards_resp.json()["proof_cards"]) == 1

            pdf_bytes = build_minimal_pdf(["Alice Dev Resume - Go Systems Engineer"])
            bad_pdf = await api.post(
                "/api/v1/dashboard/onboarding/resume",
                headers=alice_headers,
                files={"file": ("bad.txt", b"not-a-pdf", "text/plain")},
            )
            assert bad_pdf.status_code == 400

            ok_pdf = await api.post(
                "/api/v1/dashboard/onboarding/resume",
                headers=alice_headers,
                files={"file": ("alice_resume.pdf", pdf_bytes, "application/pdf")},
            )
            assert ok_pdf.status_code == 200
            assert ok_pdf.json()["resume"]["filename"] == "alice_resume.pdf"

            # 4. Custom email_types playbook editor
            pb_put = await api.put(
                "/api/v1/dashboard/playbooks/founder_custom_pitch?set_active=true",
                headers=alice_headers,
                json={
                    "slug": "founder_custom_pitch",
                    "name": "Founder Custom Pitch",
                    "description": "Sharp 4-line founder outreach",
                    "max_words": 95,
                    "tone": "direct, peer-to-peer",
                    "structure": ["micro-audit", "proof", "cta"],
                    "highlight_targets": ["metric"],
                },
            )
            assert pb_put.status_code == 200
            pb_list = await api.get("/api/v1/dashboard/playbooks", headers=alice_headers)
            assert pb_list.status_code == 200
            assert pb_list.json()["active_slug"] == "founder_custom_pitch"
            assert any(p["slug"] == "founder_custom_pitch" for p in pb_list.json()["playbooks"])

            # 5. Seed a lead + sent email thread and verify Application Ledger & Analytics
            async with session_provider.acquire() as db_session:
                startup_repo = SharedStartupRepository(db_session)
                ledger_repo = ApplicationLedgerRepository(db_session)
                startup = await startup_repo.upsert_startup(
                    domain="acme.ai",
                    company_name="Acme AI",
                    website_url="https://acme.ai",
                )
                contact = await startup_repo.upsert_contact(
                    startup_id=startup.id,
                    full_name="Jane Founder",
                    contact_email="jane@acme.ai",
                    email_source="https://acme.ai/about",
                    verification_status=VerificationStatus.VERIFIED,
                )
                lead = await ledger_repo.create_lead(
                    user_id=uuid.UUID(alice_id),
                    workspace_id=uuid.UUID(alice_ws_id),
                    startup_id=startup.id,
                    contact_id=contact.id,
                    match_score=0.92,
                    match_reason="Strong Go storage overlap",
                    status=LeadStatus.DRAFT_READY,
                )
                thread, _ = await ledger_repo.record_sent_email(
                    user_id=uuid.UUID(alice_id),
                    workspace_id=uuid.UUID(alice_ws_id),
                    lead_id=lead.id,
                    startup_id=startup.id,
                    contact_email="jane@acme.ai",
                    gmail_thread_id="g_thr_1",
                    gmail_message_id="g_msg_1",
                    rfc_message_id_header="<m1@gmail.com>",
                    subject="Go storage benchmark",
                    plain_body="Hi Jane...",
                    proof_points_used=["proof_1"],
                )
                await ledger_repo.mark_thread_replied(
                    user_id=uuid.UUID(alice_id),
                    workspace_id=uuid.UUID(alice_ws_id),
                    thread_id=thread.id,
                )

            ledger_resp = await api.get("/api/v1/dashboard/ledger", headers=alice_headers)
            assert ledger_resp.status_code == 200
            ledger_json = ledger_resp.json()
            assert ledger_json["analytics"]["replied_count"] == 1
            assert ledger_json["analytics"]["reply_rate_pct"] == 100.0
            assert ledger_json["rows"][0]["company_name"] == "Acme AI"
            assert ledger_json["rows"][0]["email_source"] == "https://acme.ai/about"
            assert ledger_json["rows"][0]["sent_emails_count"] == 1

            # Thread CRM detail returns exact dispatched email body & metadata
            thr_resp = await api.get(
                f"/api/v1/dashboard/ledger/threads/{thread.id}",
                headers=alice_headers,
            )
            assert thr_resp.status_code == 200
            thr_json = thr_resp.json()
            assert thr_json["company_name"] == "Acme AI"
            assert thr_json["sent_emails"][0]["plain_body"] == "Hi Jane..."
            assert thr_json["sent_emails"][0]["sequence_step"] == 0

            # 6. Cross-tenant isolation: Bob cannot see Alice's ledger/threads/cards
            bob_ml = await api.post(
                "/api/v1/auth/magic-link",
                json={"email": "bob@example.com"},
            )
            bob_verify = await api.post(
                "/api/v1/auth/verify",
                json={"email": "bob@example.com", "code": bob_ml.json()["dev_code"]},
            )
            bob_headers = {"Authorization": f"Bearer {bob_verify.json()['access_token']}"}
            bob_ledger = await api.get("/api/v1/dashboard/ledger", headers=bob_headers)
            assert bob_ledger.status_code == 200
            assert bob_ledger.json()["rows"] == []
            bob_thread = await api.get(
                f"/api/v1/dashboard/ledger/threads/{thread.id}",
                headers=bob_headers,
            )
            assert bob_thread.status_code == 404
            bob_complete = await api.post(
                f"/api/v1/dashboard/ledger/threads/{thread.id}/complete",
                headers=bob_headers,
            )
            assert bob_complete.status_code == 404
            bob_cards = await api.get("/api/v1/dashboard/proof-cards", headers=bob_headers)
            assert bob_cards.json()["proof_cards"] == []

            # 7. Sendblue inbound-first Verify onboarding + audio voice intake
            sb_challenge = await api.post(
                "/api/v1/dashboard/channels/sendblue/verify-code",
                headers=alice_headers,
            )
            assert sb_challenge.status_code == 200
            sb_code = sb_challenge.json()["code"]
            assert sb_challenge.json()["dedicated_number"] == "+15551234567"

            # Invalid signature rejected
            bad_sb = await api.post("/api/v1/webhooks/sendblue/webhook", content=b"{}")
            assert bad_sb.status_code == 401

            verify_sb_body = json.dumps(
                {
                    "message_handle": "sb_msg_verify",
                    "from_number": "+14155550177",
                    "to_number": "+15551234567",
                    "is_outbound": False,
                    "service": "iMessage",
                    "content": f"Verify {sb_code}",
                }
            ).encode("utf-8")
            ok_sb = await api.post(
                "/api/v1/webhooks/sendblue/webhook",
                content=verify_sb_body,
                headers=_sendblue_headers("sb_wh_sec", verify_sb_body),
            )
            assert ok_sb.status_code == 200
            assert ok_sb.json()["status"] == "verified"
            assert len(outbound_sendblue) == 1
            assert "Connected!" in str(outbound_sendblue[0]["content"])

            channels_resp = await api.get("/api/v1/dashboard/channels", headers=alice_headers)
            assert channels_resp.status_code == 200
            assert channels_resp.json()["preferred_channel"] == "sendblue"

            # Subsequent voice memo via iMessage buffers cleanly & sends first-look ack
            voice_sb_body = json.dumps(
                {
                    "message_handle": "sb_msg_voice_1",
                    "from_number": "+14155550177",
                    "is_outbound": False,
                    "service": "iMessage",
                    "content": "",
                    "media_url": "https://media.sendblue.test/voice.m4a",
                }
            ).encode("utf-8")
            voice_sb = await api.post(
                "/api/v1/webhooks/sendblue/webhook",
                content=voice_sb_body,
                headers=_sendblue_headers("sb_wh_sec", voice_sb_body),
            )
            assert voice_sb.status_code == 200
            assert voice_sb.json()["status"] == "buffered"
            assert voice_sb.json()["first_look_sent"] is True

            # 8. MoR Billing (Dodo + Paddle) + Daily Send Quota Enforcement
            # Initially FREE -> 0 daily sends allowed
            free_bill = await api.get("/api/v1/dashboard/billing", headers=alice_headers)
            assert free_bill.json()["current_entitlement"]["tier"] == "FREE"
            assert free_bill.json()["current_entitlement"]["daily_send_limit"] == 0

            # Checkout creates Dodo link
            chk = await api.post(
                "/api/v1/dashboard/billing/checkout",
                headers=alice_headers,
                json={"plan_tier": "GROWTH", "provider": "dodo", "country_code": "US"},
            )
            assert chk.status_code == 200
            assert "checkout.dodopayments.com" in chk.json()["checkout_url"]

            # Dodo subscription.active webhook upgrades Alice -> GROWTH (30/day plan cap)
            dodo_wh = json.dumps(
                {
                    "id": "evt_dodo_upgrade_1",
                    "type": "subscription.active",
                    "data": {
                        "subscription_id": "sub_dodo_alice",
                        "product_id": "prod_growth",
                        "status": "active",
                        "customer": {"customer_id": "cus_alice", "email": "alice@example.com"},
                        "metadata": {"user_id": alice_id},
                    },
                }
            ).encode("utf-8")
            dodo_resp = await api.post(
                "/api/v1/webhooks/billing/dodo",
                content=dodo_wh,
                headers=_dodo_hex_headers("dodo_wh_secret", dodo_wh),
            )
            assert dodo_resp.status_code == 200
            assert dodo_resp.json()["effective_plan_tier"] == "GROWTH"

            # Duplicate Dodo delivery is idempotent
            dodo_dup = await api.post(
                "/api/v1/webhooks/billing/dodo",
                content=dodo_wh,
                headers=_dodo_hex_headers("dodo_wh_secret", dodo_wh),
            )
            assert dodo_dup.json()["status"] == "duplicate"

            pro_ov = await api.get("/api/v1/dashboard/overview", headers=alice_headers)
            assert pro_ov.json()["user"]["plan_tier"] == "GROWTH"
            assert pro_ov.json()["warmup"]["plan_cap"] == 30
            assert pro_ov.json()["warmup"]["effective_daily_limit"] == 3  # Day 1 warm-up ramp

            # Paddle switch -> WEEKLY_SPRINT, then cancel -> FREE (0/day quota)
            now_ts = int(datetime.now(UTC).timestamp())
            pdl_up = json.dumps(
                {
                    "event_id": "evt_pdl_up_1",
                    "event_type": "subscription.activated",
                    "data": {
                        "id": "sub_pdl_alice",
                        "customer_id": "ctm_alice",
                        "status": "active",
                        "custom_data": {"user_id": alice_id},
                        "items": [{"price": {"id": "pri_weekly_sprint"}}],
                    },
                }
            ).encode("utf-8")
            pdl_up_resp = await api.post(
                "/api/v1/webhooks/billing/paddle",
                content=pdl_up,
                headers=_paddle_headers("paddle_wh_secret", pdl_up, now_ts),
            )
            assert pdl_up_resp.status_code == 200
            assert pdl_up_resp.json()["effective_plan_tier"] == "WEEKLY_SPRINT"

            pdl_cancel = json.dumps(
                {
                    "event_id": "evt_pdl_cancel_1",
                    "event_type": "subscription.canceled",
                    "data": {
                        "id": "sub_pdl_alice",
                        "customer_id": "ctm_alice",
                        "status": "canceled",
                    },
                }
            ).encode("utf-8")
            pdl_cancel_resp = await api.post(
                "/api/v1/webhooks/billing/paddle",
                content=pdl_cancel,
                headers=_paddle_headers("paddle_wh_secret", pdl_cancel, now_ts),
            )
            assert pdl_cancel_resp.status_code == 200
            assert pdl_cancel_resp.json()["effective_plan_tier"] == "FREE"

            free_ov = await api.get("/api/v1/dashboard/overview", headers=alice_headers)
            assert free_ov.json()["warmup"]["effective_daily_limit"] == 0

            # 9. Logout revokes session token
            out_resp = await api.post("/api/v1/auth/logout", headers=alice_headers)
            assert out_resp.status_code == 200
            revoked_me = await api.get("/api/v1/auth/me", headers=alice_headers)
            assert revoked_me.status_code == 401

    await fake_redis.aclose()
    await engine.dispose()


@pytest.mark.asyncio
async def test_production_hardening_rate_limit_payload_guard_and_no_dev_code_in_prod(
    test_settings: Settings,
) -> None:
    """Rate limiter enforces 429, oversized webhooks return 413, and prod hides dev_code."""
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    prod_settings = test_settings.model_copy(
        update={
            "app_env": "production",
            "secret_key": SecretStr("prod-secret-key-at-least-32-chars-long!!"),
            "oauth_encryption_key": SecretStr("AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="),
            "rate_limit_enabled": True,
            "rate_limit_auth_requests_per_minute": 5,
            "max_webhook_body_bytes": 4096,
        }
    )
    app = create_app(prod_settings)
    app.state.redis_client = fake_redis
    from app.services.web_auth import WebSessionService

    app.state.web_session_service = WebSessionService.from_settings(
        prod_settings, redis_client=fake_redis
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://api.example.com"
    ) as api:
        # Production magic-link NEVER leaks dev_code in HTTP response
        resp = await api.post("/api/v1/auth/magic-link", json={"email": "ceo@acme.ai"})
        assert resp.status_code == 200
        assert "dev_code" not in resp.json()
        assert "strict-transport-security" in resp.headers
        assert "no-store" in resp.headers["cache-control"]

        # Exhaust remaining 4 auth rate-limit tokens -> 6th hits 429
        for _ in range(4):
            r = await api.post("/api/v1/auth/magic-link", json={"email": "ceo@acme.ai"})
            assert r.status_code == 200
        blocked = await api.post("/api/v1/auth/magic-link", json={"email": "ceo@acme.ai"})
        assert blocked.status_code == 429
        assert int(blocked.headers["retry-after"]) >= 1
        assert blocked.headers["x-frame-options"] == "DENY"

        # /health is exempt from rate limits
        health = await api.get("/health")
        assert health.status_code == 200

        # Spoofing X-Forwarded-For does NOT bypass rate limiter when trust_proxy_headers=False
        spoofed = await api.post(
            "/api/v1/auth/magic-link",
            json={"email": "ceo@acme.ai"},
            headers={"X-Forwarded-For": "203.0.113.99"},
        )
        assert spoofed.status_code == 429

        # Oversized webhook Content-Length -> 413, negative Content-Length -> 400
        big_wh = await api.post(
            "/api/v1/webhooks/sendblue/webhook",
            content=b"x" * 5000,
        )
        assert big_wh.status_code == 413

        neg_wh = await api.post(
            "/api/v1/webhooks/sendblue/webhook",
            content=b"{}",
            headers={"Content-Length": "-5"},
        )
        assert neg_wh.status_code == 400

        # OAuth authorize/revoke/install fail closed (401) without session in production
        unauth_google = await api.get(
            "/api/v1/oauth/google/authorize",
            params={"user_id": str(uuid.uuid4())},
        )
        assert unauth_google.status_code == 401
        unauth_revoke = await api.post(
            "/api/v1/oauth/google/revoke",
            params={"user_id": str(uuid.uuid4())},
        )
        assert unauth_revoke.status_code == 401
        unauth_slack = await api.get(
            "/api/v1/oauth/slack/install",
            params={"user_id": str(uuid.uuid4())},
        )
        assert unauth_slack.status_code == 401

    await fake_redis.aclose()


@pytest.mark.asyncio
async def test_otp_lockout_oauth_idor_playbook_reset_and_custom_cap_preservation(
    test_settings: Settings,
) -> None:
    """Verify OTP brute-force lockout, authenticated OAuth IDOR blocks, playbook delete, & cap."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    raw_store = InMemoryStore()
    configured = test_settings.model_copy(
        update={
            "google_client_id": "g_client",
            "google_client_secret": SecretStr("g_secret"),
            "slack_client_id": "s_client",
            "slack_client_secret": SecretStr("s_secret"),
            "dodo_webhook_secret": SecretStr("dodo_sec"),
            "dodo_product_growth": "prod_growth",
            "rate_limit_auth_requests_per_minute": 50,
        }
    )

    app = create_app(configured)
    app.state.redis_client = fake_redis
    wire_messaging_services(app, redis_client=fake_redis, settings=configured)
    wire_web_and_billing_services(
        app,
        db_engine=engine,
        redis_client=fake_redis,
        settings=configured,
        raw_store=raw_store,
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as api:
        # 1. OTP lockout after 5 bad attempts blocks even the real code
        ml = await api.post("/api/v1/auth/magic-link", json={"email": "lock@example.com"})
        real_code = ml.json()["dev_code"]
        for i in range(5):
            bad = await api.post(
                "/api/v1/auth/verify",
                json={"email": "lock@example.com", "code": f"00000{i}"},
            )
            assert bad.status_code == 401
        locked = await api.post(
            "/api/v1/auth/verify",
            json={"email": "lock@example.com", "code": real_code},
        )
        assert locked.status_code == 401

        # Re-issuing magic link resets attempt counter
        ml2 = await api.post("/api/v1/auth/magic-link", json={"email": "lock@example.com"})
        ok = await api.post(
            "/api/v1/auth/verify",
            json={"email": "lock@example.com", "code": ml2.json()["dev_code"]},
        )
        assert ok.status_code == 200
        tok = ok.json()["access_token"]
        uid = ok.json()["user"]["id"]
        headers = {"Authorization": f"Bearer {tok}"}

        # 2. Authenticated dashboard Gmail & Slack OAuth start succeed, while IDOR returns 403
        g_auth = await api.get("/api/v1/dashboard/gmail/authorize", headers=headers)
        assert g_auth.status_code == 200
        assert "accounts.google.com" in g_auth.json()["authorize_url"]

        s_auth = await api.get("/api/v1/dashboard/channels/slack/install", headers=headers)
        assert s_auth.status_code == 200
        assert "slack.com/oauth" in s_auth.json()["install_url"]

        other_uid = str(uuid.uuid4())
        idor_revoke = await api.post(
            "/api/v1/oauth/google/revoke",
            params={"user_id": other_uid},
            headers=headers,
        )
        assert idor_revoke.status_code == 403
        idor_slack = await api.get(
            "/api/v1/oauth/slack/install",
            params={"user_id": other_uid},
            headers=headers,
        )
        assert idor_slack.status_code == 403

        # 3. Invalid timezone rejected with 400
        bad_tz = await api.patch(
            "/api/v1/dashboard/workspace",
            headers=headers,
            json={"timezone": "Mars/Olympus"},
        )
        assert bad_tz.status_code == 400

        # 4. Deleting active custom playbook resets active_email_type_slug & 2nd delete returns 404
        put_pb = await api.put(
            "/api/v1/dashboard/playbooks/temp_pb?set_active=true",
            headers=headers,
            json={
                "slug": "temp_pb",
                "name": "Temp Playbook",
                "description": "Short test",
                "max_words": 80,
                "tone": "direct",
                "structure": ["hook", "cta"],
                "highlight_targets": ["metric"],
            },
        )
        assert put_pb.status_code == 200
        del1 = await api.delete("/api/v1/dashboard/playbooks/temp_pb", headers=headers)
        assert del1.status_code == 200
        del2 = await api.delete("/api/v1/dashboard/playbooks/temp_pb", headers=headers)
        assert del2.status_code == 404
        pbs = await api.get("/api/v1/dashboard/playbooks", headers=headers)
        assert pbs.json()["active_slug"] == "product_beta_invite"

        # 5. Custom lower workspace daily_cap is preserved across renewal webhooks
        wh1 = json.dumps(
            {
                "id": "evt_cap_1",
                "type": "subscription.active",
                "data": {
                    "subscription_id": "sub_cap_1",
                    "product_id": "prod_growth",
                    "status": "active",
                    "metadata": {"user_id": uid},
                },
            }
        ).encode("utf-8")
        await api.post(
            "/api/v1/webhooks/billing/dodo",
            content=wh1,
            headers=_dodo_hex_headers("dodo_sec", wh1),
        )
        await api.patch(
            "/api/v1/dashboard/workspace",
            headers=headers,
            json={"daily_cap": 8},
        )
        wh2 = json.dumps(
            {
                "id": "evt_cap_2",
                "type": "subscription.renewed",
                "data": {
                    "subscription_id": "sub_cap_1",
                    "product_id": "prod_growth",
                    "status": "active",
                    "metadata": {"user_id": uid},
                },
            }
        ).encode("utf-8")
        await api.post(
            "/api/v1/webhooks/billing/dodo",
            content=wh2,
            headers=_dodo_hex_headers("dodo_sec", wh2),
        )
        ov_after = await api.get("/api/v1/dashboard/overview", headers=headers)
        assert ov_after.json()["workspace"]["daily_cap"] == 8
        ws_id = ov_after.json()["workspace"]["id"]

        # 6. CRM thread detail, followups_due_count, invalid UUID, and mark completed
        from datetime import timedelta

        sp: AsyncSessionProvider = app.state.session_provider
        async with sp.acquire() as db_session:
            startup_repo = SharedStartupRepository(db_session)
            ledger_repo = ApplicationLedgerRepository(db_session)
            s2 = await startup_repo.upsert_startup(
                domain="vektor.dev",
                company_name="Vektor Labs",
                website_url="https://vektor.dev",
                signal_source="YC W25",
                funding_summary="$4.2M Seed",
            )
            c2 = await startup_repo.upsert_contact(
                startup_id=s2.id,
                full_name="Sam CTO",
                role_title="CTO",
                contact_email="sam@vektor.dev",
                email_source="https://vektor.dev/team",
                verification_status=VerificationStatus.VERIFIED,
            )
            l2 = await ledger_repo.create_lead(
                user_id=uuid.UUID(uid),
                workspace_id=uuid.UUID(ws_id),
                startup_id=s2.id,
                contact_id=c2.id,
                match_score=0.95,
                match_reason="Distributed systems overlap",
                status=LeadStatus.DRAFT_READY,
            )
            past_due = datetime.now(UTC) - timedelta(hours=6)
            t2, _ = await ledger_repo.record_sent_email(
                user_id=uuid.UUID(uid),
                workspace_id=uuid.UUID(ws_id),
                lead_id=l2.id,
                startup_id=s2.id,
                contact_email="sam@vektor.dev",
                gmail_thread_id="g_thr_vektor",
                gmail_message_id="g_msg_vektor_0",
                rfc_message_id_header="<v0@gmail.com>",
                subject="Vektor WAL recovery",
                plain_body="Hi Sam — saw your WAL notes...",
                proof_points_used=["proof_go"],
                has_resume_attachment=True,
                sent_at=datetime.now(UTC) - timedelta(days=4),
                next_followup_at=past_due,
            )
            s3 = await startup_repo.upsert_startup(
                domain="future.dev",
                company_name="Future Labs",
                website_url="https://future.dev",
                signal_source="PH Launch",
                funding_summary="$2M Pre-Seed",
            )
            c3 = await startup_repo.upsert_contact(
                startup_id=s3.id,
                full_name="Mia CEO",
                role_title="CEO",
                contact_email="mia@future.dev",
                email_source="https://future.dev/about",
                verification_status=VerificationStatus.VERIFIED,
            )
            l3 = await ledger_repo.create_lead(
                user_id=uuid.UUID(uid),
                workspace_id=uuid.UUID(ws_id),
                startup_id=s3.id,
                contact_id=c3.id,
                match_score=0.91,
                match_reason="Launch overlap",
                status=LeadStatus.DRAFT_READY,
            )
            await ledger_repo.record_sent_email(
                user_id=uuid.UUID(uid),
                workspace_id=uuid.UUID(ws_id),
                lead_id=l3.id,
                startup_id=s3.id,
                contact_email="mia@future.dev",
                gmail_thread_id="g_thr_future",
                gmail_message_id="g_msg_future_0",
                rfc_message_id_header="<f0@gmail.com>",
                subject="Future launch note",
                plain_body="Hi Mia...",
                proof_points_used=["proof_go"],
                has_resume_attachment=False,
                sent_at=datetime.now(UTC) - timedelta(days=1),
                next_followup_at=datetime.now(UTC) + timedelta(days=2),
            )

        bad_uuid = await api.get("/api/v1/dashboard/ledger/threads/not-a-uuid", headers=headers)
        assert bad_uuid.status_code == 400

        led_due = await api.get("/api/v1/dashboard/ledger", headers=headers)
        assert led_due.status_code == 200
        due_json = led_due.json()
        assert due_json["analytics"]["followups_due_count"] == 1
        assert len(due_json["rows"]) == 2
        vektor_row = next(r for r in due_json["rows"] if r["domain"] == "vektor.dev")
        assert vektor_row["signal_source"] == "YC W25"
        assert vektor_row["contact_role"] == "CTO"
        assert vektor_row["funding_summary"] == "$4.2M Seed"

        due_only_resp = await api.get(
            "/api/v1/dashboard/ledger?due_now=true",
            headers=headers,
        )
        assert due_only_resp.status_code == 200
        due_only_json = due_only_resp.json()
        assert due_only_json["analytics"]["total_leads"] == 2
        assert len(due_only_json["rows"]) == 1
        assert due_only_json["rows"][0]["domain"] == "vektor.dev"

        email_search = await api.get(
            "/api/v1/dashboard/ledger?search=sam@vektor.dev",
            headers=headers,
        )
        assert email_search.status_code == 200
        assert len(email_search.json()["rows"]) == 1
        assert email_search.json()["rows"][0]["domain"] == "vektor.dev"

        detail_resp = await api.get(
            f"/api/v1/dashboard/ledger/threads/{t2.id}",
            headers=headers,
        )
        assert detail_resp.status_code == 200
        detail_json = detail_resp.json()
        assert detail_json["sent_emails"][0]["has_resume_attachment"] is True
        assert detail_json["sent_emails"][0]["plain_body"] == "Hi Sam — saw your WAL notes..."
        assert detail_json["contact_role"] == "CTO"

        comp_resp = await api.post(
            f"/api/v1/dashboard/ledger/threads/{t2.id}/complete",
            headers=headers,
        )
        assert comp_resp.status_code == 200
        assert comp_resp.json()["thread_status"] == "COMPLETED"

        led_after_complete = await api.get("/api/v1/dashboard/ledger", headers=headers)
        assert led_after_complete.json()["analytics"]["followups_due_count"] == 0
        assert led_after_complete.json()["analytics"]["completed_count"] == 1

    await fake_redis.aclose()
    await engine.dispose()
