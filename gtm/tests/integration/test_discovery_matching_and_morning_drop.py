"""Integration tests for Exa webhook, cosine ranking, anti-saturation, retries, and drop."""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import fakeredis.aioredis
import httpx
import pytest
from langgraph.store.memory import InMemoryStore
from pgvector.sqlalchemy import Vector
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

from app.agents.profile_manager import AsyncSessionProvider
from app.core.config import Settings
from app.db.base import Base
from app.db.repositories import (
    ApplicationLedgerRepository,
    SharedStartupRepository,
    WorkspaceRepository,
)
from app.domain.discovery import ContactCandidate, DiscoveredStartupCandidate
from app.domain.enums import (
    EmployeeBand,
    LeadStatus,
    ProofCategory,
    VerificationStatus,
    WorkspaceMode,
)
from app.domain.memory import ProofCardSchema, UserProfileSchema
from app.main import create_app
from app.memory.store import TenantMemoryStore
from app.services.contact_waterfall import ContactWaterfallService
from app.services.discovery_connectors import SharedDiscoveryService
from app.services.matching import StartupMatchingService
from app.workers.morning_drop_worker import MorningDropWorker


@compiles(Vector, "sqlite")
def _compile_pgvector_for_sqlite(_element: object, _compiler: object, **_kw: object) -> str:
    return "TEXT"


class _FakeEmbeddingClient:
    def __init__(self, vectors_by_keyword: dict[str, list[float]]) -> None:
        self._vectors = vectors_by_keyword

    async def embed_query(self, text: str) -> list[float] | None:
        low = text.lower()
        for kw, vec in self._vectors.items():
            if kw.lower() in low:
                return list(vec)
        return [0.0, 0.0, 1.0]


class _DynamicProvider:
    name = "dynamic_provider"

    def __init__(self, contacts_by_domain: dict[str, list[ContactCandidate]]) -> None:
        self.contacts_by_domain = contacts_by_domain

    async def find_contacts(
        self,
        *,
        domain: str,
        company_name: str,
        target_roles: list[str],
        website_url: str,
    ) -> list[ContactCandidate]:
        del company_name, target_roles, website_url
        return list(self.contacts_by_domain.get(domain, []))


@pytest.fixture
async def db_factory() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    yield factory
    await engine.dispose()


@pytest.mark.asyncio
async def test_exa_monitor_webhook_verifies_signature_and_persists_startups(
    db_factory: async_sessionmaker[AsyncSession],
) -> None:
    secret = "exa_test_secret_abc"
    settings = Settings(app_env="test", exa_webhook_secret=secret)
    app = create_app(settings)
    app.state.discovery_service = SharedDiscoveryService(
        session_provider=AsyncSessionProvider(session_factory=db_factory),
        embedding_client=_FakeEmbeddingClient({"storage": [1.0, 0.0, 0.0]}),
    )

    payload = {
        "monitorId": "mon_yc_go",
        "results": [
            {
                "id": "res_1",
                "url": "https://bitvault.dev/launch",
                "title": "BitVault - Embedded Storage Engine",
                "text": "BitVault raised a $3M Seed round for Go storage infrastructure.",
            }
        ],
    }
    raw_body = json.dumps(payload).encode("utf-8")
    good_sig = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        bad_resp = await client.post(
            "/api/v1/webhooks/exa/monitors",
            content=raw_body,
            headers={"X-Exa-Signature": "bad_sig"},
        )
        assert bad_resp.status_code == 401

        ok_resp = await client.post(
            "/api/v1/webhooks/exa/monitors",
            content=raw_body,
            headers={"X-Exa-Signature": f"sha256={good_sig}"},
        )
        assert ok_resp.status_code == 200
        body = ok_resp.json()
        assert body["startups_upserted"] == 1
        assert body["domains"] == ["bitvault.dev"]

    async with db_factory() as session:
        repo = SharedStartupRepository(session)
        startup = await repo.get_startup_by_domain("bitvault.dev")
        assert startup is not None
        assert startup.funding_stage == "Seed"
        assert startup.summary_embedding == [1.0, 0.0, 0.0]


@pytest.mark.asyncio
async def test_cosine_ranking_exclusions_saturation_cap_and_7_day_retry(
    db_factory: async_sessionmaker[AsyncSession],
) -> None:
    memory = TenantMemoryStore(InMemoryStore())
    embedder = _FakeEmbeddingClient(
        {
            "storage": [1.0, 0.0, 0.0],
            "rust": [0.8, 0.6, 0.0],
            "analytics": [0.7, 0.71, 0.0],
            "crm": [0.1, 0.99, 0.0],
        }
    )
    provider = _DynamicProvider(
        {
            "hotstorage.dev": [
                ContactCandidate(
                    full_name="Alice Founder",
                    role_title="Founder & CEO",
                    contact_email="alice@hotstorage.dev",
                    email_source="https://hotstorage.dev/about",
                    provider_name="dynamic_provider",
                    verification_status=VerificationStatus.VERIFIED,
                )
            ],
            "dualcofounder.dev": [
                ContactCandidate(
                    full_name="First Founder",
                    role_title="CEO",
                    contact_email="first@dualcofounder.dev",
                    email_source="https://dualcofounder.dev/team",
                    provider_name="dynamic_provider",
                    verification_status=VerificationStatus.VERIFIED,
                ),
                ContactCandidate(
                    full_name="Second CoFounder",
                    role_title="CTO",
                    contact_email="cto@dualcofounder.dev",
                    email_source="https://dualcofounder.dev/team",
                    provider_name="dynamic_provider",
                    verification_status=VerificationStatus.VERIFIED,
                ),
            ],
            "crmco.io": [
                ContactCandidate(
                    full_name="Bob Growth",
                    role_title="Founder",
                    contact_email="bob@crmco.io",
                    email_source="https://crmco.io/team",
                    provider_name="dynamic_provider",
                    verification_status=VerificationStatus.VERIFIED,
                )
            ],
        }
    )

    session_provider = AsyncSessionProvider(session_factory=db_factory)
    discovery = SharedDiscoveryService(
        session_provider=session_provider,
        embedding_client=embedder,
    )
    await discovery.ingest_candidates(
        [
            DiscoveredStartupCandidate(
                domain="hotstorage.dev",
                company_name="HotStorage",
                website_url="https://hotstorage.dev",
                description="Distributed storage engine in Go",
                funding_stage="Seed",
                employee_band=EmployeeBand.BAND_1_30,
            ),
            DiscoveredStartupCandidate(
                domain="dualcofounder.dev",
                company_name="DualCoFounder",
                website_url="https://dualcofounder.dev",
                description="Rust database kernel",
                funding_stage="Seed",
                employee_band=EmployeeBand.BAND_1_30,
            ),
            DiscoveredStartupCandidate(
                domain="missingemail.dev",
                company_name="MissingEmail",
                website_url="https://missingemail.dev",
                description="Go analytics pipeline",
                funding_stage="Seed",
                employee_band=EmployeeBand.BAND_1_30,
            ),
            DiscoveredStartupCandidate(
                domain="excludedbigco.com",
                company_name="BigCo Storage",
                website_url="https://excludedbigco.com",
                description="Go storage at BigCo",
                employee_band=EmployeeBand.BAND_1_30,
            ),
            DiscoveredStartupCandidate(
                domain="crmco.io",
                company_name="CRMCo",
                website_url="https://crmco.io",
                description="Enterprise CRM workflows",
                employee_band=EmployeeBand.BAND_1_30,
            ),
        ]
    )

    # Create 4 users sharing the central startup cache.
    users_and_ws = []
    async with db_factory() as session:
        ws_repo = WorkspaceRepository(session)
        for idx in range(1, 5):
            u, ws = await ws_repo.create_user_with_default_workspace(
                email=f"cand{idx}@example.com",
                mode=WorkspaceMode.JOB_HUNT,
                daily_cap=5,
                timezone="UTC",
            )
            users_and_ws.append((u, ws))
        await session.commit()

    for u, ws in users_and_ws:
        await memory.save_profile(
            user_id=str(u.id),
            workspace_id=str(ws.id),
            profile=UserProfileSchema(
                full_name="Candidate",
                excluded_companies=["BigCo"],
                target_roles=["Founding Engineer"],
            ),
        )
        await memory.upsert_proof_card(
            user_id=str(u.id),
            card=ProofCardSchema(
                proof_id="proof_storage",
                source_url="https://github.com/u/storage",
                category=ProofCategory.PROJECT,
                headline="Built Go storage engine",
                concrete_details="Append-only storage engine",
                tags=["go", "storage"],
            ),
        )

    waterfall = ContactWaterfallService(providers=[provider], retry_days=7)
    matching = StartupMatchingService(
        session_provider=session_provider,
        memory_store=memory,
        contact_waterfall=waterfall,
        embedding_client=embedder,
        saturation_cap=3,
        saturation_window_days=14,
        contact_retry_days=7,
    )

    t0 = datetime(2026, 11, 20, 8, 0, tzinfo=UTC)

    # Users 1, 2, 3 match hotstorage.dev -> fills 3-user cap for alice@hotstorage.dev.
    for u, ws in users_and_ws[:3]:
        res = await matching.run_for_workspace(
            user_id=u.id,
            workspace_id=ws.id,
            now=t0,
            run_discovery_queries=False,
        )
        assert res.leads_skipped_exclusions == 1
        assert res.matches[0].domain == "hotstorage.dev"
        assert res.matches[0].status == LeadStatus.DRAFT_READY
        assert any(
            m.domain == "missingemail.dev" and m.status == LeadStatus.RETRYING_CONTACT
            for m in res.matches
        )

    # User 4 MUST NOT match alice@hotstorage.dev (saturated at 3 users/14d) -> skips hotstorage.dev!
    u4, ws4 = users_and_ws[3]
    res4 = await matching.run_for_workspace(
        user_id=u4.id,
        workspace_id=ws4.id,
        now=t0,
        run_discovery_queries=False,
    )
    assert all(m.domain != "hotstorage.dev" for m in res4.matches)
    assert res4.leads_skipped_saturation >= 1

    # Verify DualCoFounder routes User 4 to secondary unsaturated CTO if first founder is saturated.
    # For users 1-3, first@dualcofounder.dev hit 3 matches; User 4 gets cto@dualcofounder.dev.
    dual_match_u4 = next(m for m in res4.matches if m.domain == "dualcofounder.dev")
    assert dual_match_u4.contact_email == "cto@dualcofounder.dev"

    # Day +2: missingemail.dev gains a verified contact -> promoted from RETRYING_CONTACT!
    provider.contacts_by_domain["missingemail.dev"] = [
        ContactCandidate(
            full_name="Mia CTO",
            role_title="CTO",
            contact_email="mia@missingemail.dev",
            email_source="https://missingemail.dev/team",
            provider_name="dynamic_provider",
            verification_status=VerificationStatus.VERIFIED,
        )
    ]
    u1, ws1 = users_and_ws[0]
    t_day2 = t0 + timedelta(days=2)
    res1_day2 = await matching.run_for_workspace(
        user_id=u1.id,
        workspace_id=ws1.id,
        now=t_day2,
        run_discovery_queries=False,
    )
    assert res1_day2.leads_promoted_from_retry == 1
    assert any(
        m.domain == "missingemail.dev" and m.status == LeadStatus.DRAFT_READY
        for m in res1_day2.matches
    )

    # Day +8 (> 7 days): User 2's missingemail.dev was still retrying if we remove provider again
    # before User 2 runs -> wait, shared_contacts now has Mia for User 2 too!
    # So test expiry directly with a second missing-email startup for User 1.
    await discovery.ingest_candidates(
        [
            DiscoveredStartupCandidate(
                domain="neverfound.dev",
                company_name="NeverFound",
                website_url="https://neverfound.dev",
                description="Go storage startup",
                employee_band=EmployeeBand.BAND_1_30,
            )
        ]
    )
    await matching.run_for_workspace(
        user_id=u1.id,
        workspace_id=ws1.id,
        now=t_day2,
        run_discovery_queries=False,
    )
    t_day10 = t_day2 + timedelta(days=8)
    res1_day10 = await matching.run_for_workspace(
        user_id=u1.id,
        workspace_id=ws1.id,
        now=t_day10,
        run_discovery_queries=False,
    )
    assert res1_day10.leads_expired_retry == 1
    async with db_factory() as session:
        startup_repo = SharedStartupRepository(session)
        ledger_repo = ApplicationLedgerRepository(session)
        never_s = await startup_repo.get_startup_by_domain("neverfound.dev")
        assert never_s is not None
        retrying_left = await ledger_repo.list_retrying_leads(user_id=u1.id, workspace_id=ws1.id)
        assert all(st.id != never_s.id for _, st in retrying_left)


@pytest.mark.asyncio
async def test_morning_drop_worker_respects_timezone_daily_cap_and_idempotency(
    db_factory: async_sessionmaker[AsyncSession],
) -> None:
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    memory = TenantMemoryStore(InMemoryStore())
    session_provider = AsyncSessionProvider(session_factory=db_factory)

    async with db_factory() as session:
        ws_repo = WorkspaceRepository(session)
        u_ny, ws_ny = await ws_repo.create_user_with_default_workspace(
            email="ny@example.com",
            timezone="America/New_York",
            daily_cap=2,
        )
        u_berlin, ws_berlin = await ws_repo.create_user_with_default_workspace(
            email="berlin@example.com",
            timezone="Europe/Berlin",
            daily_cap=2,
        )
        await session.commit()

    for u, ws in ((u_ny, ws_ny), (u_berlin, ws_berlin)):
        await memory.save_profile(
            user_id=str(u.id),
            workspace_id=str(ws.id),
            profile=UserProfileSchema(full_name="Dev", target_roles=["Founding Engineer"]),
        )
        await memory.upsert_proof_card(
            user_id=str(u.id),
            card=ProofCardSchema(
                proof_id="proof_1",
                source_url="https://github.com/dev/fast",
                category=ProofCategory.PROJECT,
                headline="Built Go distributed queue",
                concrete_details="High-throughput Go broker",
                tags=["go", "queue"],
            ),
        )

    provider = _DynamicProvider(
        {
            f"startup{i}.dev": [
                ContactCandidate(
                    full_name=f"Founder {i}",
                    role_title="Founder",
                    contact_email=f"founder{i}@startup{i}.dev",
                    email_source=f"https://startup{i}.dev/about",
                    provider_name="dynamic_provider",
                    verification_status=VerificationStatus.VERIFIED,
                )
            ]
            for i in range(1, 5)
        }
    )
    discovery = SharedDiscoveryService(session_provider=session_provider)
    await discovery.ingest_candidates(
        [
            DiscoveredStartupCandidate(
                domain=f"startup{i}.dev",
                company_name=f"Startup {i}",
                website_url=f"https://startup{i}.dev",
                description="Go distributed queue startup",
                employee_band=EmployeeBand.BAND_1_30,
            )
            for i in range(1, 5)
        ]
    )

    matching = StartupMatchingService(
        session_provider=session_provider,
        memory_store=memory,
        contact_waterfall=ContactWaterfallService(providers=[provider]),
    )
    worker = MorningDropWorker(
        session_provider=session_provider,
        matching_service=matching,
        discovery_service=discovery,
        redis_client=redis,
        drop_hour_local=8,
        drop_window_minutes=60,
        refresh_feeds_on_run=False,
        run_discovery_queries=False,
    )

    # 13:15 UTC = 08:15 EST (NY due), 14:15 CET (Berlin outside window).
    t_ny = datetime(2026, 1, 15, 13, 15, tzinfo=UTC)
    run1 = await worker.run_once(now=t_ny)
    assert run1.workspaces_checked == 2
    assert run1.workspaces_dropped == 1
    assert run1.workspaces_skipped_window == 1
    assert run1.total_draft_ready == 2  # NY daily_cap=2 enforced!

    # Second run 15 minutes later skips NY because already dropped today.
    run2 = await worker.run_once(now=datetime(2026, 1, 15, 13, 30, tzinfo=UTC))
    assert run2.workspaces_dropped == 0
    assert run2.workspaces_skipped_already_dropped == 1
    assert run2.workspaces_skipped_window == 1

    await redis.aclose()


@pytest.mark.asyncio
async def test_morning_drop_presents_draft_ready_leads_to_preferred_chat(
    db_factory: async_sessionmaker[AsyncSession],
) -> None:
    from app.core.crypto import TokenCipher, generate_fernet_key
    from app.domain.channels import ChannelType
    from app.services.channel_identity import InMemoryChannelIdentityStore, PreferredChat

    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    memory = TenantMemoryStore(InMemoryStore())
    session_provider = AsyncSessionProvider(session_factory=db_factory)
    identity_store = InMemoryChannelIdentityStore(TokenCipher([generate_fernet_key()]))

    async with db_factory() as session:
        ws_repo = WorkspaceRepository(session)
        user, ws = await ws_repo.create_user_with_default_workspace(
            email="drop_presenter@example.com",
            timezone="UTC",
            daily_cap=2,
        )
        await session.commit()

    await identity_store.set_preferred_chat(
        PreferredChat(
            tenant_id=str(user.id),
            workspace_id=str(ws.id),
            channel=ChannelType.SLACK,
            chat_id="D_DROP_CHAT",
            external_team_id="T_DROP",
        )
    )
    await memory.save_profile(
        user_id=str(user.id),
        workspace_id=str(ws.id),
        profile=UserProfileSchema(full_name="Dev", target_roles=["Founding Engineer"]),
    )

    provider = _DynamicProvider(
        {
            "present1.dev": [
                ContactCandidate(
                    full_name="Founder One",
                    role_title="Founder",
                    contact_email="f1@present1.dev",
                    email_source="https://present1.dev/about",
                    provider_name="dynamic_provider",
                    verification_status=VerificationStatus.VERIFIED,
                )
            ],
            "present2.dev": [
                ContactCandidate(
                    full_name="Founder Two",
                    role_title="Founder",
                    contact_email="f2@present2.dev",
                    email_source="https://present2.dev/about",
                    provider_name="dynamic_provider",
                    verification_status=VerificationStatus.VERIFIED,
                )
            ],
        }
    )
    discovery = SharedDiscoveryService(session_provider=session_provider)
    await discovery.ingest_candidates(
        [
            DiscoveredStartupCandidate(
                domain="present1.dev",
                company_name="Present One",
                website_url="https://present1.dev",
                employee_band=EmployeeBand.BAND_1_30,
            ),
            DiscoveredStartupCandidate(
                domain="present2.dev",
                company_name="Present Two",
                website_url="https://present2.dev",
                employee_band=EmployeeBand.BAND_1_30,
            ),
        ]
    )

    presented: list[tuple[str, ChannelType, str, str | None]] = []

    class _FakePresenter:
        async def present_lead_for_review(
            self,
            *,
            user_id: object,
            workspace_id: object,
            lead_id: object,
            channel: ChannelType,
            chat_id: str,
            channel_thread_id: str | None = None,
            external_team_id: str | None = None,
            email_type_slug: str | None = None,
        ) -> None:
            del user_id, workspace_id, channel_thread_id, email_type_slug
            if len(presented) == 0:
                presented.append((str(lead_id), channel, chat_id, external_team_id))
                raise RuntimeError("transient_slack_error")
            presented.append((str(lead_id), channel, chat_id, external_team_id))

    matching = StartupMatchingService(
        session_provider=session_provider,
        memory_store=memory,
        contact_waterfall=ContactWaterfallService(providers=[provider]),
    )
    worker = MorningDropWorker(
        session_provider=session_provider,
        matching_service=matching,
        discovery_service=discovery,
        redis_client=redis,
        draft_presenter=_FakePresenter(),
        identity_store=identity_store,
        drop_hour_local=8,
        drop_window_minutes=60,
        refresh_feeds_on_run=False,
        run_discovery_queries=False,
    )

    summary = await worker.run_once(now=datetime(2026, 1, 15, 8, 15, tzinfo=UTC))
    assert summary.workspaces_dropped == 1
    assert summary.total_draft_ready == 2
    assert len(presented) == 2
    assert all(ch == ChannelType.SLACK and cid == "D_DROP_CHAT" for _, ch, cid, _ in presented)
    await redis.aclose()
