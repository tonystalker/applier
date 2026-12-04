"""Unit tests for URL normalization, SSRF guards, crawler routing, and extractors."""

from __future__ import annotations

import base64
import json

import httpx
import pytest

from app.domain.crawler import (
    InvalidSourceURLError,
    LinkSourceKind,
    classify_source_url,
    normalize_source_url,
    parse_github_url,
)
from app.memory.crawlers import (
    Crawl4AIExtractor,
    CrawlerError,
    CrawlerRouter,
    ExaContentsExtractor,
    FirecrawlExtractor,
    GitHubAPIExtractor,
    JinaReaderExtractor,
)


def test_url_normalization_and_ssrf_guards() -> None:
    """URLs canonicalize deterministically while unsafe/internal targets are rejected."""
    assert (
        normalize_source_url("  HTTPS://Alice.DEV:443/projects/?utm_source=x&b=2&a=1#top ")
        == "https://alice.dev/projects?a=1&b=2"
    )
    assert normalize_source_url("https://alice.dev/") == "https://alice.dev"
    assert normalize_source_url("http://example.com:8080/docs/") == "http://example.com:8080/docs"

    for unsafe in [
        "",
        "   ",
        "https://example.com/path\nHeader: evil",
        "ftp://example.com/file",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "https://user:pass@example.com",
        "http://localhost:8000/admin",
        "http://127.0.0.1/secret",
        "http://[::1]/secret",
        "http://[::ffff:127.0.0.1]/secret",
        "http://100.64.0.1/cgnat",
        "http://169.254.169.254/latest/meta-data",
        "http://10.0.0.5/internal",
        "https://db.internal/status",
    ]:
        with pytest.raises(InvalidSourceURLError):
            normalize_source_url(unsafe)


def test_source_classification_and_github_parsing() -> None:
    """Router classifies GitHub profiles/repos, LinkedIn/press, and generic web pages."""
    assert classify_source_url("https://github.com/alice") == LinkSourceKind.GITHUB_PROFILE
    assert (
        classify_source_url("https://github.com/alice/bitcask-go.git") == LinkSourceKind.GITHUB_REPO
    )
    gh_repo = parse_github_url("https://github.com/alice/bitcask-go/tree/main")
    assert gh_repo is not None
    assert gh_repo.owner == "alice"
    assert gh_repo.repo == "bitcask-go"
    assert gh_repo.is_profile is False
    assert gh_repo.canonical_url == "https://github.com/alice/bitcask-go"

    # Reserved GitHub marketing paths are treated as normal web pages, not user profiles.
    assert classify_source_url("https://github.com/pricing") == LinkSourceKind.WEB_PAGE
    assert (
        classify_source_url("https://www.linkedin.com/in/alice-dev")
        == LinkSourceKind.LINKEDIN_OR_PRESS
    )
    assert (
        classify_source_url("https://techcrunch.com/2026/11/01/startup-launch/")
        == LinkSourceKind.LINKEDIN_OR_PRESS
    )
    assert classify_source_url("https://alice.dev/changelog") == LinkSourceKind.WEB_PAGE


@pytest.mark.asyncio
async def test_github_extractor_repo_and_profile_with_pinned_repos() -> None:
    """GitHubAPIExtractor extracts pinned repos, READMEs, languages, and releases."""
    readme_b64 = base64.b64encode(
        b"# Bitcask Go\nAppend-only log storage engine achieving 80k ops/sec."
    ).decode("ascii")

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/graphql":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "user": {
                            "pinnedItems": {
                                "nodes": [{"name": "bitcask-go"}],
                            }
                        }
                    }
                },
            )
        if path == "/users/alice/repos":
            return httpx.Response(
                200,
                json=[
                    {
                        "name": "bitcask-go",
                        "full_name": "alice/bitcask-go",
                        "html_url": "https://github.com/alice/bitcask-go",
                        "description": "Bitcask KV engine in Go",
                        "stargazers_count": 420,
                        "forks_count": 30,
                        "topics": ["go", "storage"],
                        "pushed_at": "2026-11-20T10:00:00Z",
                        "fork": False,
                    },
                    {
                        "name": "raft-sim",
                        "full_name": "alice/raft-sim",
                        "html_url": "https://github.com/alice/raft-sim",
                        "description": "Deterministic Raft consensus simulator",
                        "stargazers_count": 90,
                        "forks_count": 5,
                        "topics": ["distributed-systems"],
                        "pushed_at": "2026-10-01T10:00:00Z",
                        "fork": False,
                    },
                    {
                        "name": "forked-lib",
                        "full_name": "alice/forked-lib",
                        "html_url": "https://github.com/alice/forked-lib",
                        "fork": True,
                    },
                ],
            )
        if path == "/repos/alice/bitcask-go":
            return httpx.Response(
                200,
                json={
                    "full_name": "alice/bitcask-go",
                    "html_url": "https://github.com/alice/bitcask-go",
                    "description": "Bitcask KV engine in Go",
                    "stargazers_count": 420,
                    "forks_count": 30,
                    "topics": ["go", "storage"],
                },
            )
        if path == "/repos/alice/bitcask-go/languages":
            return httpx.Response(200, json={"Go": 9000, "Shell": 1000})
        if path == "/repos/alice/bitcask-go/readme":
            return httpx.Response(200, json={"content": readme_b64, "encoding": "base64"})
        if path == "/repos/alice/bitcask-go/releases":
            return httpx.Response(
                200,
                json=[{"tag_name": "v1.2.0", "name": "Compaction release", "body": "3x faster"}],
            )
        if path == "/repos/alice/raft-sim/languages":
            return httpx.Response(200, json={"Rust": 5000})
        if path == "/repos/alice/raft-sim/readme":
            return httpx.Response(200, text="# Raft Sim\nChaos-tested consensus.")
        if path == "/repos/alice/raft-sim/releases":
            return httpx.Response(404, json={"message": "Not Found"})
        return httpx.Response(404, json={"message": "Unexpected path"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        extractor = GitHubAPIExtractor(token="ghp_test", http_client=client, max_profile_repos=3)
        profile_docs = await extractor.extract("https://github.com/alice")
        assert len(profile_docs) == 2
        assert profile_docs[0].source_url == "https://github.com/alice/bitcask-go"
        assert profile_docs[0].metadata["is_pinned"] is True
        assert "Go (90.0%)" in profile_docs[0].markdown_content
        assert "v1.2.0 (Compaction release)" in profile_docs[0].markdown_content
        assert "80k ops/sec" in profile_docs[0].markdown_content
        assert profile_docs[1].source_url == "https://github.com/alice/raft-sim"
        assert "Chaos-tested consensus." in profile_docs[1].markdown_content

        single_docs = await extractor.extract("https://github.com/alice/bitcask-go")
        assert len(single_docs) == 1
        assert single_docs[0].source_kind == LinkSourceKind.GITHUB_REPO


@pytest.mark.asyncio
async def test_crawler_router_cascades_from_jina_to_firecrawl_and_crawl4ai() -> None:
    """JS-blocked Jina pages cascade to Firecrawl, and Firecrawl errors cascade to Crawl4AI."""
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url_str = str(request.url)
        calls.append(url_str)

        # Jina returns Cloudflare JS challenge for app.example.com and clean markdown for blog
        if url_str.startswith("https://r.jina.ai/https://blog.example.com"):
            return httpx.Response(
                200,
                json={
                    "data": {
                        "title": "Latency Engineering",
                        "content": (
                            "We reduced p99 query latency from 420ms to 18ms using batching. " * 4
                        ),
                    }
                },
            )
        if url_str.startswith("https://r.jina.ai/https://spa.example.com"):
            return httpx.Response(200, text="Just a moment... Please enable JavaScript to view.")

        # Firecrawl fails on spa.example.com if /v1/scrape returns 500, succeeded for multi.example
        if url_str == "https://api.firecrawl.dev/v1/scrape":
            body = json.loads(request.content.decode("utf-8"))
            if body["url"] == "https://spa.example.com":
                return httpx.Response(502, json={"error": "upstream timeout"})
            return httpx.Response(
                200,
                json={
                    "data": {
                        "markdown": f"# Page for {body['url']}\nBuilt real-time billing.",
                        "metadata": {"title": "Product Docs"},
                    }
                },
            )
        if url_str == "https://api.firecrawl.dev/v1/map":
            return httpx.Response(
                200,
                json={
                    "links": [
                        "https://multi.example.com/changelog",
                        "https://external.other.com/ignore-me",
                    ]
                },
            )
        if url_str == "https://crawl4ai.local.test/crawl":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "markdown": "# SPA Rendered\nZero-copy Arrow IPC pipeline.",
                            "metadata": {"title": "SPA Product"},
                        }
                    ]
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        router = CrawlerRouter(
            github=GitHubAPIExtractor(http_client=client),
            jina=JinaReaderExtractor(http_client=client),
            exa=ExaContentsExtractor(api_key="exa_test", http_client=client),
            fallbacks=[
                FirecrawlExtractor(api_key="fc_test", http_client=client),
                Crawl4AIExtractor(base_url="https://crawl4ai.local.test", http_client=client),
            ],
        )

        ext_blog, blog_docs = await router.extract("https://blog.example.com")
        assert ext_blog == "jina_reader"
        assert blog_docs[0].title == "Latency Engineering"

        # Jina JS wall -> Firecrawl 502 -> Crawl4AI succeeds!
        ext_spa, spa_docs = await router.extract("https://spa.example.com")
        assert ext_spa == "crawl4ai"
        assert "Arrow IPC" in spa_docs[0].markdown_content

        # Multi-page Firecrawl maps same-host subpages and excludes external hosts.
        ext_multi, multi_docs = await router.extract("https://multi.example.com", multi_page=True)
        assert ext_multi == "firecrawl"
        assert [d.source_url for d in multi_docs] == [
            "https://multi.example.com",
            "https://multi.example.com/changelog",
        ]


@pytest.mark.asyncio
async def test_linkedin_uses_exa_exclusively_without_raw_scraping_fallback() -> None:
    """LinkedIn URLs route to Exa Contents and never fall back to Jina/Firecrawl."""
    called_hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        called_hosts.append(request.url.host)
        if request.url.host == "api.exa.ai":
            body = json.loads(request.content.decode("utf-8"))
            if "fail-profile" in body["urls"][0]:
                return httpx.Response(500, json={"error": "exa outage"})
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "title": "Alice Smith - Staff Systems Engineer",
                            "text": "Led distributed storage team scaling to 10B events/day.",
                            "author": "Alice Smith",
                        }
                    ]
                },
            )
        return httpx.Response(200, text="Should never be called for LinkedIn")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        router = CrawlerRouter(
            github=GitHubAPIExtractor(http_client=client),
            jina=JinaReaderExtractor(http_client=client),
            exa=ExaContentsExtractor(api_key="exa_test", http_client=client),
        )

        ext_name, docs = await router.extract("https://www.linkedin.com/in/alice-smith")
        assert ext_name == "exa_contents"
        assert "10B events/day" in docs[0].markdown_content

        called_hosts.clear()
        with pytest.raises(CrawlerError):
            await router.extract("https://www.linkedin.com/in/fail-profile")
        assert called_hosts == ["api.exa.ai"]


@pytest.mark.asyncio
async def test_github_pinned_org_repo_and_partial_repo_failure_resilience() -> None:
    """Pinned org repos use owner.login and one missing pinned repo does not abort the profile."""

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/graphql":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "user": {
                            "pinnedItems": {
                                "nodes": [
                                    {"name": "org-engine", "owner": {"login": "acme-org"}},
                                    {"name": "deleted-repo", "owner": {"login": "alice"}},
                                ]
                            }
                        }
                    }
                },
            )
        if path == "/users/alice/repos":
            return httpx.Response(200, json=[])
        if path == "/repos/acme-org/org-engine":
            return httpx.Response(
                200,
                json={
                    "full_name": "acme-org/org-engine",
                    "html_url": "https://github.com/acme-org/org-engine",
                    "description": "Org-owned pinned repo",
                    "stargazers_count": 310,
                },
            )
        if path == "/repos/acme-org/org-engine/languages":
            return httpx.Response(200, json={"Python": 4000})
        if path == "/repos/acme-org/org-engine/readme":
            return httpx.Response(200, text="# Org Engine\nPinned from org.")
        if path == "/repos/acme-org/org-engine/releases":
            return httpx.Response(404)
        return httpx.Response(404, json={"message": "Not Found"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        extractor = GitHubAPIExtractor(token="ghp_test", http_client=client)
        docs = await extractor.extract("https://github.com/alice")
        assert len(docs) == 1
        assert docs[0].source_url == "https://github.com/acme-org/org-engine"
        assert docs[0].metadata["is_pinned"] is True
        assert "Pinned from org." in docs[0].markdown_content


@pytest.mark.asyncio
async def test_jina_target_error_wrapper_and_non_dict_json_cascade_to_fallback() -> None:
    """Jina 200 error banners and non-dict JSON trigger fallback instead of returning garbage."""

    def handler(request: httpx.Request) -> httpx.Response:
        url_str = str(request.url)
        if url_str.startswith("https://r.jina.ai/https://blocked.example.com"):
            return httpx.Response(
                200,
                text=(
                    "Warning: Target URL returned error 403: Forbidden\n\n"
                    "URL Source: https://blocked.example.com/about"
                ),
            )
        if url_str.startswith("https://r.jina.ai/https://weirdjson.example.com"):
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                json=["unexpected", "list"],
            )
        if url_str == "https://crawl4ai.local.test/crawl":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "markdown": "# Clean Fallback\nExtracted via Playwright Crawl4AI.",
                            "metadata": {"title": "Clean Fallback"},
                        }
                    ]
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        router = CrawlerRouter(
            github=GitHubAPIExtractor(http_client=client),
            jina=JinaReaderExtractor(http_client=client),
            exa=ExaContentsExtractor(api_key=None, http_client=client),
            fallbacks=[
                Crawl4AIExtractor(base_url="https://crawl4ai.local.test", http_client=client)
            ],
        )

        ext1, docs1 = await router.extract("https://blocked.example.com")
        assert ext1 == "crawl4ai"
        assert "Playwright Crawl4AI" in docs1[0].markdown_content

        ext2, docs2 = await router.extract("https://weirdjson.example.com")
        assert ext2 == "crawl4ai"
        assert "Playwright Crawl4AI" in docs2[0].markdown_content
