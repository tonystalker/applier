"""Integration tests for Part 12: guardrails, 1-page PDF tailoring, Phase 3 channels & growth."""

from __future__ import annotations

import base64
import email
import hashlib
import hmac
import io
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import fakeredis.aioredis
import httpx
import pytest
from langgraph.store.memory import InMemoryStore
from pydantic import SecretStr
from pypdf import PdfReader
from sqlalchemy.ext.asyncio import create_async_engine

from app.agents.profile_manager import AsyncSessionProvider
from app.core.config import Settings
from app.core.crypto import TokenCipher
from app.db.base import Base
from app.db.repositories import (
    OAuthCredentialRepository,
    SharedStartupRepository,
    WorkspaceRepository,
)
from app.domain.drafting import ApprovedSendPayload
from app.domain.enums import (
    OAuthProvider,
    PlanTier,
    ProofCategory,
    SeniorityLevel,
    VerificationStatus,
)
from app.domain.memory import ProofCardSchema, UserProfileSchema, deterministic_proof_id
from app.main import (
    create_app,
    wire_discovery_services,
    wire_messaging_services,
    wire_web_and_billing_services,
)
from app.memory.store import TenantMemoryStore
from app.services.contact_waterfall import ContactWaterfallService
from app.services.gmail_sender import GmailAPIClient
from app.services.matching import StartupMatchingService
from app.services.resume_tailor import TailoredResumeService
from app.services.send_queue import JitteredSendQueueService
from app.workers.send_queue_worker import SendQueueWorker
from tests.unit.test_stt_and_pdf import build_minimal_pdf


def _wa_headers(secret: str, raw_body: bytes) -> dict[str, str]:
    sig = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return {"X-Hub-Signature-256": f"sha256={sig}"}


def _rcs_headers(secret: str, raw_body: bytes) -> dict[str, str]:
    sig = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return {"X-SimplyRCS-Signature": f"sha256={sig}"}


class _FakeFitCheckerLLM:
    def __init__(self, *, eligible: bool, reason: str) -> None:
        self.eligible = eligible
        self.reason = reason
        self.prompts: list[str] = []

    async def complete_json(self, *, system_prompt: str, user_prompt: str) -> str:
        self.prompts.append(f"{system_prompt}\n{user_prompt}")
        return json.dumps({"eligible": self.eligible, "reason": self.reason})


@pytest.mark.asyncio
async def test_part12_guardrails_tailor_phase3_channels_and_growth(
    test_settings: Settings,
) -> None:
    """Exercise matching guardrails, dynamic PDF tailoring, WhatsApp/RCS, and growth loops."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    raw_store = InMemoryStore()
    memory_store = TenantMemoryStore(raw_store)

    configured = test_settings.model_copy(
        update={
            "whatsapp_access_token": SecretStr("wa_tok_123"),
            "whatsapp_phone_number_id": "99887766",
            "whatsapp_app_secret": SecretStr("wa_app_sec"),
            "whatsapp_verify_token": SecretStr("wa_verify_tok"),
            "whatsapp_business_number": "+15550001111",
            "simplyrcs_api_key": SecretStr("rcs_key_123"),
            "simplyrcs_webhook_secret": SecretStr("rcs_wh_sec"),
            "simplyrcs_agent_id": "agent_outreach_1",
            "simplyrcs_brand_name": "Outreach Copilot",
            "referral_bonus_days_referrer": 14,
            "referral_bonus_days_referee": 14,
            "matching_min_similarity_score": 0.15,
            "resume_tailoring_enabled": True,
        }
    )

    outbound_whatsapp: list[dict[str, Any]] = []
    outbound_rcs: list[dict[str, Any]] = []
    sent_gmail_raws: list[bytes] = []
    received_events: list[Any] = []

    def http_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "graph.facebook.com" in url and "/messages" in url:
            outbound_whatsapp.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"messages": [{"id": "wamid.out_1"}]})
        if "api.simplyrcs.com" in url and "/messages" in url:
            outbound_rcs.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"message_id": "rcs_out_1", "status": "sent"})
        if "gmail.googleapis.com" in url and "/messages/send" in url:
            payload = json.loads(request.content.decode("utf-8"))
            raw_b64 = str(payload["raw"])
            padded = raw_b64 + "=" * (-len(raw_b64) % 4)
            sent_gmail_raws.append(base64.urlsafe_b64decode(padded))
            return httpx.Response(200, json={"id": "gmail_msg_tailor_1", "threadId": "g_thr_1"})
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

        # Capture non-verify inbound interactive events while still exercising real intake
        orig_intake = app.state.intake_service

        class _RecordingIntake:
            async def ingest(self, event: Any) -> Any:
                received_events.append(event)
                return await orig_intake.ingest(event)

        app.state.intake_service = _RecordingIntake()
        session_provider: AsyncSessionProvider = app.state.session_provider

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as api:
            # 1. Authenticate Alice
            ml = await api.post(
                "/api/v1/auth/magic-link",
                json={"email": "alice@builder.dev", "full_name": "Alice Builder"},
            )
            assert ml.status_code == 200
            ver = await api.post(
                "/api/v1/auth/verify",
                json={"email": "alice@builder.dev", "code": ml.json()["dev_code"]},
            )
            assert ver.status_code == 200
            alice_token = ver.json()["access_token"]
            alice_id = uuid.UUID(ver.json()["user"]["id"])
            alice_ws_id = uuid.UUID(ver.json()["workspace"]["id"])
            alice_headers = {"Authorization": f"Bearer {alice_token}"}

            # 2. Upload resume PDF -> auto-infers years_of_experience & seniority_level
            sample_pdf = build_minimal_pdf(
                [
                    "Alice Builder Software Engineer with 2 years of experience "
                    "building Go KV storage"
                ]
            )
            res_up = await api.post(
                "/api/v1/dashboard/onboarding/resume",
                headers=alice_headers,
                files={"file": ("alice_resume.pdf", sample_pdf, "application/pdf")},
            )
            assert res_up.status_code == 200
            ov = await api.get("/api/v1/dashboard/overview", headers=alice_headers)
            assert ov.status_code == 200
            assert ov.json()["profile"]["years_of_experience"] == 2
            assert ov.json()["profile"]["seniority_level"] == "early_career"

            # Add preferred_locations + proof cards (Go card vs React card)
            upd = await api.patch(
                "/api/v1/dashboard/profile",
                headers=alice_headers,
                json={
                    "target_roles": ["Backend Engineer"],
                    "preferred_locations": ["San Francisco"],
                    "sign_off": "Best,\nAlice",
                },
            )
            assert upd.status_code == 200

            go_card = ProofCardSchema(
                proof_id=deterministic_proof_id("https://github.com/alice/kv", "Go KV Engine"),
                source_url="https://github.com/alice/kv",
                category=ProofCategory.PROJECT,
                headline="Built Go Bitcask Distributed KV Engine",
                concrete_details="Append-only WAL reaching 120k ops/sec in Go and Raft",
                tags=["go", "distributed", "kv", "storage"],
            )
            react_card = ProofCardSchema(
                proof_id=deterministic_proof_id(
                    "https://github.com/alice/ui", "React Dashboard UI"
                ),
                source_url="https://github.com/alice/ui",
                category=ProofCategory.PROJECT,
                headline="Built React Telemetry Portal",
                concrete_details="Tailwind charts dashboard with live updates",
                tags=["react", "tailwind", "css"],
            )
            await memory_store.upsert_proof_card(user_id=str(alice_id), card=go_card)
            await memory_store.upsert_proof_card(user_id=str(alice_id), card=react_card)

            # Preview tailored 1-page PDF endpoint
            preview_resp = await api.get(
                "/api/v1/dashboard/resume/tailor-preview?company_name=AlphaGo",
                headers=alice_headers,
            )
            assert preview_resp.status_code == 200
            assert preview_resp.headers["content-type"] == "application/pdf"
            preview_reader = PdfReader(io.BytesIO(preview_resp.content))
            assert len(preview_reader.pages) == 1
            preview_text = preview_reader.pages[0].extract_text()
            assert "SELECTED HIGHLIGHTS FOR ALPHAGO" in preview_text

            # 3. Matching Guardrails: seniority/years, location, min_similarity, LLM gate
            async with session_provider.acquire() as session:
                s_repo = SharedStartupRepository(session)
                senior_blocked = await s_repo.upsert_startup(
                    domain="senioronly.ai",
                    company_name="SeniorOnly AI",
                    website_url="https://senioronly.ai",
                    signal_source="yc",
                    remote_ok=False,
                    required_seniority=SeniorityLevel.SENIOR,
                    min_years_experience=6,
                    target_roles=["Staff Systems Engineer"],
                    description="Hiring Senior Go distributed storage engineer 6+ years.",
                    raw_metadata={"location": "San Francisco"},
                )
                await s_repo.upsert_contact(
                    startup_id=senior_blocked.id,
                    full_name="Sam Senior",
                    contact_email="sam@senioronly.ai",
                    email_source="https://senioronly.ai/about",
                    verification_status=VerificationStatus.VERIFIED,
                )

                loc_blocked = await s_repo.upsert_startup(
                    domain="berlinonly.dev",
                    company_name="BerlinOnly Dev",
                    website_url="https://berlinonly.dev",
                    signal_source="yc",
                    remote_ok=False,
                    required_seniority=SeniorityLevel.EARLY_CAREER,
                    min_years_experience=1,
                    target_roles=["Backend Engineer"],
                    description="Hiring onsite Berlin Go distributed storage engineer.",
                    raw_metadata={"location": "Berlin, Germany"},
                )
                await s_repo.upsert_contact(
                    startup_id=loc_blocked.id,
                    full_name="Max Berlin",
                    contact_email="max@berlinonly.dev",
                    email_source="https://berlinonly.dev/team",
                    verification_status=VerificationStatus.VERIFIED,
                )

                low_fit = await s_repo.upsert_startup(
                    domain="bakerybooks.co",
                    company_name="BakeryBooks",
                    website_url="https://bakerybooks.co",
                    signal_source="producthunt",
                    remote_ok=True,
                    required_seniority=SeniorityLevel.EARLY_CAREER,
                    min_years_experience=1,
                    target_roles=["Operations"],
                    description="Retail pastry bookkeeping spreadsheets and cupcake catering.",
                    raw_metadata={"location": "San Francisco"},
                )
                await s_repo.upsert_contact(
                    startup_id=low_fit.id,
                    full_name="Cara Baker",
                    contact_email="cara@bakerybooks.co",
                    email_source="https://bakerybooks.co/about",
                    verification_status=VerificationStatus.VERIFIED,
                )

                good_match = await s_repo.upsert_startup(
                    domain="gostore.io",
                    company_name="GoStore IO",
                    website_url="https://gostore.io",
                    signal_source="rss",
                    funding_stage="Seed",
                    funding_summary="$4M Seed",
                    remote_ok=True,
                    required_seniority=SeniorityLevel.EARLY_CAREER,
                    min_years_experience=1,
                    target_roles=["Backend Engineer"],
                    description="Seed startup building Go distributed KV storage engine.",
                    raw_metadata={"location": "San Francisco"},
                )
                await s_repo.upsert_contact(
                    startup_id=good_match.id,
                    full_name="Jane Founder",
                    contact_email="jane@gostore.io",
                    email_source="https://gostore.io/team",
                    verification_status=VerificationStatus.VERIFIED,
                )

            # LLM gate rejection test first -> GoStore gets filtered when LLM says NO
            waterfall = ContactWaterfallService.from_settings(configured, http_client=mock_http)
            reject_llm = _FakeFitCheckerLLM(eligible=False, reason="role focus mismatch")
            matcher_reject = StartupMatchingService(
                session_provider=session_provider,
                memory_store=memory_store,
                contact_waterfall=waterfall,
                min_similarity_score=0.15,
                fit_checker_llm=reject_llm,
            )
            rej_summary = await matcher_reject.run_for_workspace(
                user_id=alice_id, workspace_id=alice_ws_id, run_discovery_queries=False
            )
            assert rej_summary.leads_skipped_eligibility == 2
            assert rej_summary.leads_skipped_low_fit == 2  # BakeryBooks lexical + GoStore LLM NO
            assert rej_summary.leads_created_draft_ready == 0
            assert len(reject_llm.prompts) == 1

            # Now LLM gate approval -> GoStore creates DRAFT_READY lead
            approve_llm = _FakeFitCheckerLLM(
                eligible=True, reason="candidate built Go distributed KV engine"
            )
            matcher_ok = StartupMatchingService(
                session_provider=session_provider,
                memory_store=memory_store,
                contact_waterfall=waterfall,
                min_similarity_score=0.15,
                fit_checker_llm=approve_llm,
            )
            ok_summary = await matcher_ok.run_for_workspace(
                user_id=alice_id, workspace_id=alice_ws_id, run_discovery_queries=False
            )
            assert ok_summary.leads_created_draft_ready == 1
            assert ok_summary.leads_skipped_eligibility == 2
            assert ok_summary.leads_skipped_low_fit == 1
            assert len(ok_summary.matches) == 1
            gostore_lead_id = ok_summary.matches[0].lead_id

            # 4. Dynamic 1-page tailored PDF attachment through SendQueueWorker -> Gmail MIME
            cipher = TokenCipher.from_settings(configured)
            async with session_provider.acquire() as session:
                await WorkspaceRepository(session).update_user_plan_tier(alice_id, PlanTier.JOB_PRO)
                o_repo = OAuthCredentialRepository(session, cipher)
                await o_repo.upsert_credential(
                    user_id=alice_id,
                    provider=OAuthProvider.GOOGLE_GMAIL,
                    account_email="alice@builder.dev",
                    access_token="g_acc_1",
                    refresh_token="g_ref_1",
                    token_expires_at=datetime.now(UTC) + timedelta(hours=1),
                )

            send_queue = JitteredSendQueueService(
                session_provider=session_provider,
                redis_client=fake_redis,
                gmail_client=GmailAPIClient.from_settings(
                    configured, session_provider=session_provider, http_client=mock_http
                ),
                memory_store=memory_store,
                cipher=cipher,
                resume_tailor=TailoredResumeService(),
            )
            now = datetime.now(UTC)
            outcome = await send_queue.enqueue_approved_send(
                ApprovedSendPayload(
                    lead_id=str(gostore_lead_id),
                    user_id=str(alice_id),
                    workspace_id=str(alice_ws_id),
                    startup_id=str(good_match.id),
                    company_name="GoStore IO",
                    recipient_email="jane@gostore.io",
                    target_kind="founder",
                    email_source="https://gostore.io/team",
                    email_type_slug="founder_technical_pitch",
                    subject="Go KV engine at GoStore IO",
                    plain_body=(
                        "Saw your Go distributed KV seed news. "
                        "Built 120k ops/sec Go KV.\n\nBest,\nAlice"
                    ),
                    proof_ids_used=[go_card.proof_id],
                    attach_resume_pdf=True,
                ),
                require_gmail_credential=True,
                now=now,
            )
            assert outcome.status == "QUEUED"

            worker_run = await SendQueueWorker(send_queue=send_queue).run_once(
                now=now + timedelta(minutes=20)
            )
            assert worker_run.jobs_sent == 1

            assert len(sent_gmail_raws) == 1
            parsed_msg = email.message_from_bytes(sent_gmail_raws[0])
            pdf_parts = [
                part for part in parsed_msg.walk() if part.get_content_type() == "application/pdf"
            ]
            assert len(pdf_parts) == 1
            assert "GoStore_IO" in str(pdf_parts[0].get_filename())
            tailored_bytes = pdf_parts[0].get_payload(decode=True)
            assert isinstance(tailored_bytes, bytes)
            reader = PdfReader(io.BytesIO(tailored_bytes))
            assert len(reader.pages) == 1
            page_text = reader.pages[0].extract_text()
            assert "SELECTED HIGHLIGHTS FOR GOSTORE IO" in page_text
            assert page_text.index("Bitcask") < page_text.index("Telemetry Portal")

            # 5. Phase 3 Channels: WhatsApp Cloud API + Branded Carrier SimplyRCS
            # 5a. WhatsApp GET verification challenge
            wa_get_bad = await api.get(
                "/api/v1/webhooks/whatsapp/webhook",
                params={
                    "hub.mode": "subscribe",
                    "hub.verify_token": "wrong",
                    "hub.challenge": "c1",
                },
            )
            assert wa_get_bad.status_code == 403
            wa_get_ok = await api.get(
                "/api/v1/webhooks/whatsapp/webhook",
                params={
                    "hub.mode": "subscribe",
                    "hub.verify_token": "wa_verify_tok",
                    "hub.challenge": "991122",
                },
            )
            assert wa_get_ok.status_code == 200
            assert wa_get_ok.text == "991122"

            # 5b. WhatsApp verify-code + inbound binding + interactive approval click
            wa_ch = await api.post(
                "/api/v1/dashboard/channels/whatsapp/verify-code",
                headers=alice_headers,
            )
            assert wa_ch.status_code == 200
            wa_code = wa_ch.json()["code"]

            wa_verify_body = json.dumps(
                {
                    "entry": [
                        {
                            "changes": [
                                {
                                    "value": {
                                        "messages": [
                                            {
                                                "id": "wamid.v1",
                                                "from": "14155550199",
                                                "type": "text",
                                                "text": {"body": f"Verify {wa_code}"},
                                            }
                                        ]
                                    }
                                }
                            ]
                        }
                    ]
                }
            ).encode("utf-8")
            wa_post_v = await api.post(
                "/api/v1/webhooks/whatsapp/webhook",
                content=wa_verify_body,
                headers=_wa_headers("wa_app_sec", wa_verify_body),
            )
            assert wa_post_v.status_code == 200
            assert wa_post_v.json()["status"] == "verified"
            assert len(outbound_whatsapp) == 1

            wa_btn_body = json.dumps(
                {
                    "entry": [
                        {
                            "changes": [
                                {
                                    "value": {
                                        "messages": [
                                            {
                                                "id": "wamid.btn1",
                                                "from": "14155550199",
                                                "type": "interactive",
                                                "interactive": {
                                                    "button_reply": {
                                                        "id": f"approve|{gostore_lead_id}",
                                                        "title": "Approve",
                                                    }
                                                },
                                            }
                                        ]
                                    }
                                }
                            ]
                        }
                    ]
                }
            ).encode("utf-8")
            wa_post_btn = await api.post(
                "/api/v1/webhooks/whatsapp/webhook",
                content=wa_btn_body,
                headers=_wa_headers("wa_app_sec", wa_btn_body),
            )
            assert wa_post_btn.status_code == 200
            assert wa_post_btn.json()["status"] == "action_handled"
            assert received_events[-1].action_id == "approve"

            # 5c. SimplyRCS verify-code + inbound binding + quick-reply postback + channel select
            rcs_ch = await api.post(
                "/api/v1/dashboard/channels/rcs/verify-code",
                headers=alice_headers,
            )
            assert rcs_ch.status_code == 200
            rcs_code = rcs_ch.json()["code"]

            rcs_verify_body = json.dumps(
                {
                    "message_id": "rcs_v1",
                    "from": "+14155550198",
                    "text": f"Verify {rcs_code}",
                }
            ).encode("utf-8")
            rcs_post_v = await api.post(
                "/api/v1/webhooks/rcs/webhook",
                content=rcs_verify_body,
                headers=_rcs_headers("rcs_wh_sec", rcs_verify_body),
            )
            assert rcs_post_v.status_code == 200
            assert rcs_post_v.json()["status"] == "verified"
            assert len(outbound_rcs) == 1

            rcs_qr_body = json.dumps(
                {
                    "message_id": "rcs_qr1",
                    "from": "+14155550198",
                    "suggestion_response": {
                        "text": "Send It",
                        "postback_data": f"approve|{gostore_lead_id}",
                    },
                }
            ).encode("utf-8")
            rcs_post_qr = await api.post(
                "/api/v1/webhooks/rcs/webhook",
                content=rcs_qr_body,
                headers=_rcs_headers("rcs_wh_sec", rcs_qr_body),
            )
            assert rcs_post_qr.status_code == 200
            assert rcs_post_qr.json()["status"] == "action_handled"
            assert received_events[-1].channel.value == "rcs"

            sel_rcs = await api.post(
                "/api/v1/dashboard/channels/select",
                headers=alice_headers,
                json={"channel": "rcs"},
            )
            assert sel_rcs.status_code == 200
            assert sel_rcs.json()["preferred_channel"] == "rcs"

            # 6. Growth Loops: Public Digest (blurred) -> 1-Click Unlock, Referrals, Reply Receipt
            digest_resp = await api.get("/api/v1/growth/digest?limit=10")
            assert digest_resp.status_code == 200
            digest_items = digest_resp.json()["items"]
            gostore_dig = next(i for i in digest_items if i["domain"] == "gostore.io")
            assert gostore_dig["unlocked"] is False
            assert gostore_dig["contact_email"] is None
            assert gostore_dig["founder_blurred_name"] != "Jane Founder"

            # Unlock SeniorOnly for Alice via 1-click unlock (creates DRAFT_READY lead)
            unlock_resp = await api.post(
                f"/api/v1/growth/digest/{senior_blocked.id}/unlock?create_lead=true",
                headers=alice_headers,
            )
            assert unlock_resp.status_code == 200
            assert unlock_resp.json()["contact_email"] == "sam@senioronly.ai"
            assert unlock_resp.json()["lead_status"] == "DRAFT_READY"

            # Referrals: Alice shares code -> Bob signs up via ?ref=CODE on /auth/verify
            alice_ref = await api.get("/api/v1/growth/referrals", headers=alice_headers)
            assert alice_ref.status_code == 200
            alice_code = alice_ref.json()["referral_code"]

            offer_resp = await api.get(f"/api/v1/growth/referrals/offer/{alice_code}")
            assert offer_resp.status_code == 200
            assert offer_resp.json()["valid"] is True
            assert offer_resp.json()["referee_bonus_days"] == 14

            ml_bob = await api.post(
                "/api/v1/auth/magic-link",
                json={"email": "bob@builder.dev", "full_name": "Bob Builder"},
            )
            ver_bob = await api.post(
                "/api/v1/auth/verify",
                json={
                    "email": "bob@builder.dev",
                    "code": ml_bob.json()["dev_code"],
                    "referral_code": alice_code,
                },
            )
            assert ver_bob.status_code == 200
            bob_headers = {"Authorization": f"Bearer {ver_bob.json()['access_token']}"}

            alice_ref_after = await api.get("/api/v1/growth/referrals", headers=alice_headers)
            bob_ref_after = await api.get("/api/v1/growth/referrals", headers=bob_headers)
            assert alice_ref_after.json()["bonus_days_balance"] == 14
            assert bob_ref_after.json()["bonus_days_balance"] == 14

            # Duplicate, self-referral, and circular referral protections
            self_red = await api.post(
                "/api/v1/growth/referrals/redeem",
                headers=alice_headers,
                json={"referral_code": alice_code},
            )
            assert self_red.status_code == 400
            dup_red = await api.post(
                "/api/v1/growth/referrals/redeem",
                headers=bob_headers,
                json={"referral_code": alice_code},
            )
            assert dup_red.status_code == 200
            assert dup_red.json()["status"] == "already_redeemed"

            bob_code = bob_ref_after.json()["referral_code"]
            circ_red = await api.post(
                "/api/v1/growth/referrals/redeem",
                headers=alice_headers,
                json={"referral_code": bob_code},
            )
            assert circ_red.status_code == 400

            # Clearing years_of_experience / seniority_level via explicit null works
            clr_resp = await api.patch(
                "/api/v1/dashboard/profile",
                headers=alice_headers,
                json={"years_of_experience": None, "seniority_level": None},
            )
            assert clr_resp.status_code == 200
            assert clr_resp.json()["profile"]["years_of_experience"] is None
            assert clr_resp.json()["profile"]["seniority_level"] is None

            # Reply Receipt JSON + downloadable SVG card (anonymized, no recipient leaked)
            rec_resp = await api.get("/api/v1/growth/reply-receipt", headers=alice_headers)
            assert rec_resp.status_code == 200
            rec_json = rec_resp.json()["receipt"]
            assert rec_json["emails_sent"] == 1
            assert "GoStore IO" not in rec_json["headline"]
            assert "gostore.io" not in rec_json["share_text"]

            svg_resp = await api.get("/api/v1/growth/reply-receipt/card.svg", headers=alice_headers)
            assert svg_resp.status_code == 200
            assert "image/svg+xml" in svg_resp.headers["content-type"]
            assert "<svg" in svg_resp.text
            assert "GoStore IO" not in svg_resp.text

            # Sanity check WorkspaceRepository & UserProfileSchema defaults
            async with session_provider.acquire() as session:
                ws_repo = WorkspaceRepository(session)
                assert await ws_repo.get_workspace(alice_id, alice_ws_id) is not None

            assert UserProfileSchema(full_name="Test").seniority_level is None
