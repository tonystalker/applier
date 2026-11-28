"""Unit tests for dual-mode query synthesis and pluggable startup discovery connectors."""

from __future__ import annotations

import hashlib
import hmac
import json

import httpx
import pytest

from app.domain.discovery import DiscoverySignalSource
from app.domain.enums import EmployeeBand, ProofCategory, WorkspaceMode
from app.domain.memory import ProofCardSchema, UserProfileSchema
from app.services.discovery_connectors import (
    ExaSearchConnector,
    FundingFeedIngestor,
    ProductHuntIngestor,
    YCDirectoryIngestor,
    parse_exa_monitor_payload,
    verify_exa_webhook_signature,
)
from app.services.query_generator import SynthesizedQueryGenerator


class _FakeJSONClient:
    def __init__(self, response_text: str) -> None:
        self._response = response_text
        self.calls: list[tuple[str, str]] = []

    async def complete_json(self, *, system_prompt: str, user_prompt: str) -> str:
        self.calls.append((system_prompt, user_prompt))
        return self._response


@pytest.mark.asyncio
async def test_query_generator_dual_mode_llm_and_fallback() -> None:
    profile = UserProfileSchema(
        full_name="Alice",
        workspace_mode=WorkspaceMode.JOB_HUNT,
        target_roles=["Founding Engineer", "Systems Engineer"],
        preferred_locations=["San Francisco"],
        value_proposition="Cut cloud CI times by 60%",
    )
    cards = [
        ProofCardSchema(
            proof_id="proof_go_kv",
            source_url="https://github.com/alice/bitcask-go",
            category=ProofCategory.PROJECT,
            headline="Built a Bitcask-inspired KV engine in Go",
            concrete_details="80k ops/sec append-only log compaction",
            tags=["go", "storage", "distributed-systems"],
        ),
        ProofCardSchema(
            proof_id="proof_ci_cache",
            source_url="https://alice.dev/ci-cache",
            category=ProofCategory.CASE_STUDY,
            headline="Reduced CI build latency by 60% via remote Rust caching",
            concrete_details="Content-addressed CAS server",
            tags=["rust", "devtools", "ci"],
        ),
    ]

    llm = _FakeJSONClient(
        json.dumps(
            {
                "queries": [
                    {
                        "query": "seed-stage devtools startups building storage engines in Go",
                        "rationale": "Matches Go KV engine proof",
                        "target_signals": ["seed", "devtools"],
                        "mode": "JOB_HUNT",
                    },
                    {
                        "query": "YC startups building distributed databases in Rust or Go",
                        "rationale": "Matches systems engineering background",
                        "target_signals": ["yc"],
                        "mode": "JOB_HUNT",
                    },
                    {
                        "query": "Series A infrastructure startups remote build caching",
                        "rationale": "Matches CI build cache project",
                        "target_signals": ["series_a"],
                        "mode": "JOB_HUNT",
                    },
                ]
            }
        )
    )
    gen = SynthesizedQueryGenerator(llm_client=llm)
    queries = await gen.generate_queries(profile=profile, proof_cards=cards)
    assert 3 <= len(queries) <= 5
    assert all(q.mode == WorkspaceMode.JOB_HUNT for q in queries)
    assert "storage engines in Go" in queries[0].query

    # Fallback mode (no LLM) in PRODUCT_MARKETING generates 3-5 narrow trigger queries
    offline_gen = SynthesizedQueryGenerator(llm_client=None)
    mkt_queries = await offline_gen.generate_queries(
        profile=profile,
        proof_cards=cards,
        mode=WorkspaceMode.PRODUCT_MARKETING,
    )
    assert 3 <= len(mkt_queries) <= 5
    assert all(q.mode == WorkspaceMode.PRODUCT_MARKETING for q in mkt_queries)
    assert any("Product Hunt" in q.query or "seed" in q.query for q in mkt_queries)


@pytest.mark.asyncio
async def test_exa_search_connector_parses_results_and_filters_aggregators() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/search"
        assert request.headers["x-api-key"] == "exa_test_key"
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "id": "exa_1",
                        "url": "https://fastkv.dev/blog/seed-round",
                        "title": "FastKV - Embedded Storage Engine",
                        "text": "FastKV raised a $4M Seed round to build Go storage engines.",
                        "publishedDate": "2026-11-20T10:00:00Z",
                    },
                    {
                        "id": "exa_2",
                        "url": "https://www.linkedin.com/company/some-company",
                        "title": "LinkedIn page without explicit website",
                        "text": "Should be ignored",
                    },
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        connector = ExaSearchConnector(api_key="exa_test_key", http_client=client)
        results = await connector.search("seed storage engine Go")

    assert len(results) == 1
    assert results[0].domain == "fastkv.dev"
    assert results[0].website_url == "https://fastkv.dev"
    assert results[0].funding_stage == "Seed"
    assert results[0].employee_band == EmployeeBand.BAND_1_30
    assert results[0].signal_source == DiscoverySignalSource.EXA_SEARCH


@pytest.mark.asyncio
async def test_yc_product_hunt_and_funding_feed_ingestors() -> None:
    def yc_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=[
                {
                    "name": "VectorForge",
                    "website": "https://www.vectorforge.ai",
                    "one_liner": "GPU-accelerated vector indexing",
                    "batch": "W25",
                    "team_size": 14,
                    "industries": ["Developer Tools", "AI"],
                    "url": "https://www.ycombinator.com/companies/vectorforge",
                    "isHiring": True,
                }
            ],
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(yc_handler)) as client:
        yc = YCDirectoryIngestor(feed_url="https://yc.example.test/all.json", http_client=client)
        yc_items = await yc.fetch_recent(limit=10)
    assert len(yc_items) == 1
    assert yc_items[0].domain == "vectorforge.ai"
    assert yc_items[0].funding_stage == "YC W25"
    assert yc_items[0].employee_band == EmployeeBand.BAND_1_30
    assert yc_items[0].signal_source == DiscoverySignalSource.YC_DIRECTORY

    def ph_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer ph_tok"
        return httpx.Response(
            200,
            json={
                "data": {
                    "posts": {
                        "edges": [
                            {
                                "node": {
                                    "id": "ph_1",
                                    "name": "TracePulse",
                                    "tagline": "Zero-overhead eBPF tracing",
                                    "website": "https://tracepulse.io",
                                    "url": "https://www.producthunt.com/posts/tracepulse",
                                    "votesCount": 412,
                                    "createdAt": "2026-11-27T08:00:00Z",
                                    "topics": {"edges": [{"node": {"name": "Developer Tools"}}]},
                                }
                            }
                        ]
                    }
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(ph_handler)) as client:
        ph = ProductHuntIngestor(
            api_token="ph_tok",
            graphql_url="https://ph.example.test/graphql",
            http_client=client,
        )
        ph_items = await ph.fetch_recent(limit=10)
    assert len(ph_items) == 1
    assert ph_items[0].domain == "tracepulse.io"
    assert ph_items[0].signal_source == DiscoverySignalSource.PRODUCT_HUNT

    rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><item>
      <title>NovaCompute raises $18M Series A for inference clusters</title>
      <link>https://techcrunch.com/2026/11/25/novacompute</link>
      <description>Startup https://novacompute.ai launched distributed inference.</description>
      <pubDate>Wed, 25 Nov 2026 12:00:00 GMT</pubDate>
    </item></channel></rss>"""

    def feed_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=rss_xml, headers={"content-type": "application/rss+xml"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(feed_handler)) as client:
        feed = FundingFeedIngestor(
            feed_urls=["https://feeds.example.test/funding.xml"],
            http_client=client,
        )
        feed_items = await feed.fetch_recent(limit=10)
    assert len(feed_items) == 1
    assert feed_items[0].domain == "novacompute.ai"
    assert feed_items[0].funding_stage == "Series A"
    assert feed_items[0].employee_band == EmployeeBand.BAND_31_200


def test_exa_monitor_signature_verification_and_payload_parsing() -> None:
    secret = "exa_monitor_secret_123"
    body = json.dumps(
        {
            "monitorId": "mon_99",
            "results": [
                {
                    "url": "https://shipfast.dev",
                    "title": "ShipFast - Cloud CI",
                    "text": "Raised Pre-Seed round to speed up Rust builds.",
                }
            ],
        }
    ).encode("utf-8")

    sig = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    assert verify_exa_webhook_signature(
        secret=secret,
        headers={"X-Exa-Signature": f"sha256={sig}"},
        raw_body=body,
    )
    assert not verify_exa_webhook_signature(
        secret=secret,
        headers={"X-Exa-Signature": "sha256=deadbeef"},
        raw_body=body,
    )
    assert not verify_exa_webhook_signature(
        secret=None,
        headers={"X-Exa-Signature": sig},
        raw_body=body,
    )

    parsed = parse_exa_monitor_payload(json.loads(body.decode("utf-8")))
    assert len(parsed) == 1
    assert parsed[0].domain == "shipfast.dev"
    assert parsed[0].signal_source == DiscoverySignalSource.EXA_MONITOR
    assert parsed[0].raw_metadata["monitor_id"] == "mon_99"
