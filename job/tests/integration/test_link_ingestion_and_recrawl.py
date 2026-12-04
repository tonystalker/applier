"""Integration tests for end-to-end link ingestion, deduplication, and weekly re-crawl."""

from __future__ import annotations

import base64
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

from app.db.base import Base
from app.db.repositories import WorkspaceRepository
from app.domain.crawler import ExtractedDocument
from app.domain.enums import ProofCategory
from app.domain.memory import ProofCardSchema, UserProfileSchema, deterministic_proof_id
from app.memory.crawlers import (
    CrawlerRouter,
    ExaContentsExtractor,
    GitHubAPIExtractor,
    JinaReaderExtractor,
)
from app.memory.distiller import LLMProofCardDistiller
from app.memory.pipeline import LinkIngestionPipeline
from app.memory.store import TenantMemoryStore
from app.workers.recrawl_worker import WeeklyRecrawlWorker


@compiles(Vector, "sqlite")
def _compile_pgvector_for_sqlite(_element: object, _compiler: object, **_kw: object) -> str:
    return "TEXT"


@pytest.fixture
async def db_session() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        yield session

    await engine.dispose()


class _DeterministicDistiller:
    """Deterministic test distiller producing Proof Cards keyed off document content."""

    def __init__(self, version: str = "v1") -> None:
        self.version = version

    async def distill(
        self,
        document: ExtractedDocument,
        *,
        user_note: str | None = None,
        max_cards: int = 5,
    ) -> list[ProofCardSchema]:
        del user_note, max_cards
        headline = f"{document.title or document.source_url} ({self.version})"
        return [
            ProofCardSchema(
                proof_id=deterministic_proof_id(document.source_url, headline),
                source_url=document.source_url,
                category=ProofCategory.PROJECT,
                headline=headline,
                concrete_details=document.markdown_content[:300],
                tags=["python", "systems"],
            )
        ]


@pytest.mark.asyncio
async def test_link_ingestion_pipeline_deduplicates_and_prunes_stale_cards() -> None:
    """Re-ingesting a URL updates Proof Cards, prunes stale ones, and isolates tenants."""
    readme_b64 = base64.b64encode(b"# KV Engine\nHandles 90k writes/sec.").decode("ascii")

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/users/alice/repos":
            return httpx.Response(
                200,
                json=[
                    {
                        "name": "kv-engine",
                        "full_name": "alice/kv-engine",
                        "html_url": "https://github.com/alice/kv-engine",
                        "description": "Fast KV engine",
                        "stargazers_count": 150,
                        "pushed_at": "2026-11-25T10:00:00Z",
                        "fork": False,
                    }
                ],
            )
        if path == "/repos/alice/kv-engine/languages":
            return httpx.Response(200, json={"Go": 10000})
        if path == "/repos/alice/kv-engine/readme":
            return httpx.Response(200, json={"content": readme_b64, "encoding": "base64"})
        if path == "/repos/alice/kv-engine/releases":
            return httpx.Response(404, json={"message": "Not Found"})
        if str(request.url).startswith("https://r.jina.ai/https://alice.dev"):
            return httpx.Response(
                200,
                json={
                    "data": {
                        "title": "Alice Portfolio",
                        "content": "Built distributed tracing pipelines handling 2B spans/day. "
                        * 3,
                    }
                },
            )
        return httpx.Response(404)

    memory = TenantMemoryStore(InMemoryStore())
    distiller = _DeterministicDistiller(version="v1")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        router = CrawlerRouter(
            github=GitHubAPIExtractor(http_client=client),
            jina=JinaReaderExtractor(http_client=client),
            exa=ExaContentsExtractor(api_key=None, http_client=client),
        )
        pipeline = LinkIngestionPipeline(
            crawler=router,
            distiller=distiller,
            memory_store=memory,
        )

        # Bulk ingestion deduplicates equivalent URLs (trailing slash + utm params).
        bulk_results = await pipeline.ingest_urls(
            user_id="user_a",
            urls=[
                "https://github.com/alice",
                "https://alice.dev/?utm_source=slack",
                "https://alice.dev/#projects",
            ],
        )
        assert len(bulk_results) == 2
        assert len(await memory.list_proof_cards(user_id="user_a")) == 2
        assert await memory.list_proof_cards(user_id="user_b") == []

        # Re-crawling alice.dev with a changed headline prunes the stale v1 card while
        # leaving the GitHub repo card untouched.
        distiller.version = "v2"
        recrawl_res = await pipeline.ingest_url(user_id="user_a", url="https://alice.dev")
        assert recrawl_res.cards_pruned == 1
        assert len(recrawl_res.cards_upserted) == 1

        cards = await memory.list_proof_cards(user_id="user_a")
        assert len(cards) == 2
        headlines = {c.headline for c in cards}
        assert "Alice Portfolio (v2)" in headlines
        assert "Alice Portfolio (v1)" not in headlines
        assert "alice/kv-engine (v1)" in headlines


@pytest.mark.asyncio
async def test_weekly_recrawl_worker_refreshes_stale_links_and_isolates_errors(
    db_session: AsyncSession,
) -> None:
    """WeeklyRecrawlWorker crawls only stale URLs, skips locked/fresh ones, and isolates errors."""
    ws_repo = WorkspaceRepository(db_session)
    user_1, ws_1 = await ws_repo.create_user_with_default_workspace(email="recrawl1@example.com")
    user_2, ws_2 = await ws_repo.create_user_with_default_workspace(email="recrawl2@example.com")
    active_pairs = await ws_repo.list_active_workspaces()
    assert len(active_pairs) == 2

    memory = TenantMemoryStore(InMemoryStore())
    now = datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC)
    stale_time = now - timedelta(days=9)
    fresh_time = now - timedelta(days=2)

    # User 1 has a stale GitHub profile in active_links + stale child repo + fresh blog.
    await memory.save_profile(
        user_id=str(user_1.id),
        workspace_id=str(ws_1.id),
        profile=UserProfileSchema(
            active_links={
                "github": "https://github.com/alice",
                "blog": "https://alice.dev",
            }
        ),
    )
    await memory.upsert_proof_card(
        user_id=str(user_1.id),
        card=ProofCardSchema(
            proof_id=deterministic_proof_id("https://github.com/alice/kv", "Old KV"),
            source_url="https://github.com/alice/kv",
            category=ProofCategory.PROJECT,
            headline="Old KV",
            concrete_details="Initial details",
            tags=["go"],
            last_crawled_at=stale_time,
        ),
    )
    await memory.upsert_proof_card(
        user_id=str(user_1.id),
        card=ProofCardSchema(
            proof_id=deterministic_proof_id("https://alice.dev", "Fresh Blog"),
            source_url="https://alice.dev",
            category=ProofCategory.PUBLICATION,
            headline="Fresh Blog",
            concrete_details="Still fresh within 7 days",
            tags=["writing"],
            last_crawled_at=fresh_time,
        ),
    )

    # User 2 has one failing stale URL and one healthy stale URL.
    await memory.save_profile(
        user_id=str(user_2.id),
        workspace_id=str(ws_2.id),
        profile=UserProfileSchema(
            active_links={
                "broken": "https://broken.example.com",
                "healthy": "https://healthy.example.com",
            }
        ),
    )

    crawled_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url_str = str(request.url)
        crawled_urls.append(url_str)
        if request.url.path == "/users/alice/repos":
            return httpx.Response(
                200,
                json=[
                    {
                        "name": "kv",
                        "full_name": "alice/kv",
                        "html_url": "https://github.com/alice/kv",
                        "description": "Updated KV",
                        "stargazers_count": 200,
                        "pushed_at": "2026-11-27T10:00:00Z",
                        "fork": False,
                    }
                ],
            )
        if request.url.path == "/repos/alice/kv/languages":
            return httpx.Response(200, json={"Go": 5000})
        if request.url.path == "/repos/alice/kv/readme":
            return httpx.Response(200, text="# Updated KV\nNow supports Raft.")
        if request.url.path == "/repos/alice/kv/releases":
            return httpx.Response(404, json={"message": "Not Found"})
        if url_str.startswith("https://r.jina.ai/https://healthy.example.com"):
            return httpx.Response(
                200,
                json={
                    "data": {
                        "title": "Healthy Product",
                        "content": "Automated SOC2 evidence collector used by 120 startups. " * 3,
                    }
                },
            )
        if url_str.startswith("https://r.jina.ai/https://broken.example.com"):
            return httpx.Response(503, text="Service Unavailable")
        if url_str == "https://llm.local/v1/chat/completions":
            body = json.loads(request.content.decode("utf-8"))
            user_prompt = body["messages"][1]["content"]
            headline = (
                "Updated KV in Go"
                if "github.com/alice/kv" in user_prompt
                else "Automated SOC2 evidence collector"
            )
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "cards": [
                                            {
                                                "category": "project",
                                                "headline": headline,
                                                "concrete_details": "Verified details from recrawl",
                                                "tags": ["go", "infra"],
                                            }
                                        ]
                                    }
                                )
                            }
                        }
                    ]
                },
            )
        return httpx.Response(404)

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)

    async def _list_workspaces() -> list[tuple[str, str]]:
        return [(str(uid), str(wid)) for uid, wid in await ws_repo.list_active_workspaces()]

    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            from app.memory.distiller import OpenAICompatibleJSONClient

            pipeline = LinkIngestionPipeline(
                crawler=CrawlerRouter(
                    github=GitHubAPIExtractor(http_client=client),
                    jina=JinaReaderExtractor(http_client=client),
                    exa=ExaContentsExtractor(api_key=None, http_client=client),
                ),
                distiller=LLMProofCardDistiller(
                    OpenAICompatibleJSONClient(
                        api_key="sk-test",
                        base_url="https://llm.local/v1",
                        http_client=client,
                    )
                ),
                memory_store=memory,
            )

            worker = WeeklyRecrawlWorker(
                workspace_lister=_list_workspaces,
                memory_store=memory,
                pipeline=pipeline,
                redis_client=fake_redis,
                recrawl_interval_days=7,
            )

            summary = await worker.run_once(now=now)

            # User 1 crawled github.com/alice (skipping fresh alice.dev AND avoiding duplicate
            # crawl of github.com/alice/kv); User 2 errored on broken.example.com and succeeded
            # on healthy.example.com.
            assert summary.tenants_checked == 2
            assert summary.urls_recrawled == 2
            assert summary.cards_upserted == 2
            assert summary.cards_pruned == 1
            assert summary.errors == 1

            assert not any("alice.dev" in u for u in crawled_urls)
            u1_cards = await memory.list_proof_cards(user_id=str(user_1.id))
            assert {c.headline for c in u1_cards} == {"Updated KV in Go", "Fresh Blog"}

            u2_cards = await memory.list_proof_cards(user_id=str(user_2.id))
            assert [c.headline for c in u2_cards] == ["Automated SOC2 evidence collector"]

            # Running again immediately skips everything because links are now fresh & locked.
            summary_2 = await worker.run_once(now=now + timedelta(minutes=5))
            assert summary_2.urls_recrawled == 0
            assert summary_2.errors == 0
    finally:
        await fake_redis.aclose()


@pytest.mark.asyncio
async def test_partial_distillation_failure_preserves_cards_and_pagination_beyond_1000() -> None:
    """Partial doc distillation failure never prunes failed doc cards; store paginates >1000."""
    memory = TenantMemoryStore(InMemoryStore())

    # Seed 1050 cards across 2 sources (1049 on other.dev + 1 stale card on github.com/alice/r2)
    for i in range(1049):
        await memory.upsert_proof_card(
            user_id="user_p",
            card=ProofCardSchema(
                proof_id=f"proof_bulk_{i:04d}",
                source_url="https://other.dev",
                category=ProofCategory.PROJECT,
                headline=f"Bulk project {i}",
                concrete_details="Bulk details",
                tags=["bulk"],
            ),
        )
    stale_r1 = ProofCardSchema(
        proof_id=deterministic_proof_id("https://github.com/alice/r1", "Old R1"),
        source_url="https://github.com/alice/r1",
        category=ProofCategory.PROJECT,
        headline="Old R1",
        concrete_details="Old R1 details",
        tags=["go"],
    )
    stale_r2 = ProofCardSchema(
        proof_id=deterministic_proof_id("https://github.com/alice/r2", "Old R2"),
        source_url="https://github.com/alice/r2",
        category=ProofCategory.PROJECT,
        headline="Old R2",
        concrete_details="Should NOT be pruned when r2 distillation fails",
        tags=["rust"],
    )
    await memory.upsert_proof_card(user_id="user_p", card=stale_r1)
    await memory.upsert_proof_card(user_id="user_p", card=stale_r2)
    assert len(await memory.list_all_proof_cards(user_id="user_p")) == 1051

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/users/alice/repos":
            return httpx.Response(
                200,
                json=[
                    {
                        "name": "r1",
                        "full_name": "alice/r1",
                        "html_url": "https://github.com/alice/r1",
                        "stargazers_count": 50,
                        "pushed_at": "2026-11-26T10:00:00Z",
                        "fork": False,
                    },
                    {
                        "name": "r2",
                        "full_name": "alice/r2",
                        "html_url": "https://github.com/alice/r2",
                        "stargazers_count": 40,
                        "pushed_at": "2026-11-25T10:00:00Z",
                        "fork": False,
                    },
                ],
            )
        if path.endswith("/languages"):
            return httpx.Response(200, json={"Go": 1000})
        if path.endswith("/readme"):
            return httpx.Response(200, text="# Repo README\nDetails here.")
        if path.endswith("/releases"):
            return httpx.Response(404)
        return httpx.Response(404)

    class _PartialFailDistiller:
        async def distill(
            self,
            document: ExtractedDocument,
            *,
            user_note: str | None = None,
            max_cards: int = 5,
        ) -> list[ProofCardSchema]:
            del user_note, max_cards
            if document.source_url.endswith("/r2"):
                raise RuntimeError("Transient LLM 429 on r2")
            headline = "New R1"
            return [
                ProofCardSchema(
                    proof_id=deterministic_proof_id(document.source_url, headline),
                    source_url=document.source_url,
                    category=ProofCategory.PROJECT,
                    headline=headline,
                    concrete_details="Updated R1 details",
                    tags=["go"],
                )
            ]

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        pipeline = LinkIngestionPipeline(
            crawler=CrawlerRouter(
                github=GitHubAPIExtractor(http_client=client),
                jina=JinaReaderExtractor(http_client=client),
                exa=ExaContentsExtractor(api_key=None, http_client=client),
            ),
            distiller=_PartialFailDistiller(),
            memory_store=memory,
        )
        res = await pipeline.ingest_url(user_id="user_p", url="https://github.com/alice")
        assert len(res.cards_upserted) == 1
        assert res.cards_pruned == 1  # Old R1 pruned

        all_cards = await memory.list_all_proof_cards(user_id="user_p")
        assert len(all_cards) == 1051
        headlines = {c.headline for c in all_cards}
        assert "New R1" in headlines
        assert "Old R1" not in headlines
        assert "Old R2" in headlines  # Preserved despite r2 distillation failure!


@pytest.mark.asyncio
async def test_weekly_recrawl_dedups_same_user_across_multiple_workspaces() -> None:
    """A user with two workspaces does not double-crawl or double-count errors without Redis."""
    memory = TenantMemoryStore(InMemoryStore())
    await memory.save_profile(
        user_id="multi_ws_user",
        workspace_id="ws_1",
        profile=UserProfileSchema(active_links={"site": "https://broken.example.com"}),
    )
    await memory.save_profile(
        user_id="multi_ws_user",
        workspace_id="ws_2",
        profile=UserProfileSchema(active_links={"site": "https://broken.example.com"}),
    )

    attempts = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(503, text="Service Unavailable")

    async def _list_workspaces() -> list[tuple[str, str]]:
        return [("multi_ws_user", "ws_1"), ("multi_ws_user", "ws_2")]

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        pipeline = LinkIngestionPipeline(
            crawler=CrawlerRouter(
                github=GitHubAPIExtractor(http_client=client),
                jina=JinaReaderExtractor(http_client=client),
                exa=ExaContentsExtractor(api_key=None, http_client=client),
            ),
            distiller=_DeterministicDistiller(),
            memory_store=memory,
        )
        worker = WeeklyRecrawlWorker(
            workspace_lister=_list_workspaces,
            memory_store=memory,
            pipeline=pipeline,
            redis_client=None,
        )
        summary = await worker.run_once()
        assert summary.tenants_checked == 2
        assert summary.errors == 1
        assert attempts == 1
