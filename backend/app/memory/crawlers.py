"""Pluggable multi-source link collectors (GitHub API, Jina Reader, Firecrawl, Crawl4AI, Exa)."""

from __future__ import annotations

import asyncio
import base64
from typing import Any, Protocol, runtime_checkable
from urllib.parse import urlparse

import httpx

from app.core.config import Settings
from app.core.logging import get_logger
from app.domain.crawler import (
    ExtractedDocument,
    LinkSourceKind,
    classify_source_url,
    is_linkedin_url,
    normalize_source_url,
    parse_github_url,
)

logger = get_logger(__name__)

_DEFAULT_MAX_README_CHARS = 12_000
_DEFAULT_MAX_PAGE_CHARS = 20_000

_JS_WALL_MARKERS = (
    "enable javascript",
    "please turn javascript on",
    "javascript is required",
    "just a moment...",
    "checking your browser",
    "attention required! | cloudflare",
    "cloudflare ray id",
    "verify you are human",
    "enable cookies",
)


class CrawlerError(RuntimeError):
    """Base error raised when a link source cannot be crawled."""


class CrawlerFallbackNeededError(CrawlerError):
    """Raised when a primary extractor fails or hits a JS/bot wall and fallback should run."""


class CrawlerConfigurationError(CrawlerError):
    """Raised when an extractor lacks required API credentials or endpoint configuration."""


@runtime_checkable
class LinkExtractor(Protocol):
    """Transport-agnostic link extractor contract."""

    @property
    def name(self) -> str:
        """Short identifier for the extractor (e.g., 'github_api', 'jina_reader')."""

    async def extract(
        self,
        url: str,
        *,
        multi_page: bool = False,
    ) -> list[ExtractedDocument]:
        """Extract one or more normalized documents from the given source URL."""


class GitHubAPIExtractor:
    """Extracts pinned/top repos, READMEs, languages, and releases via GitHub REST/GraphQL API."""

    name = "github_api"

    def __init__(
        self,
        *,
        token: str | None = None,
        api_base_url: str = "https://api.github.com",
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 20.0,
        max_profile_repos: int = 5,
        max_readme_chars: int = _DEFAULT_MAX_README_CHARS,
    ) -> None:
        self._token = (token or "").strip() or None
        self._api_base_url = api_base_url.rstrip("/")
        self._http_client = http_client
        self._timeout_seconds = timeout_seconds
        self._max_profile_repos = max_profile_repos
        self._max_readme_chars = max_readme_chars

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> GitHubAPIExtractor:
        """Construct GitHubAPIExtractor from application Settings."""
        token = settings.github_token.get_secret_value() if settings.github_token else None
        return cls(
            token=token,
            api_base_url=settings.github_api_base_url,
            http_client=http_client,
        )

    def _headers(self, *, accept: str = "application/vnd.github+json") -> dict[str, str]:
        headers = {
            "Accept": accept,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "outreach-agent-saas/0.1",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        accept: str = "application/vnd.github+json",
    ) -> httpx.Response:
        url = f"{self._api_base_url}{path}"
        headers = self._headers(accept=accept)

        async def _send(client: httpx.AsyncClient) -> httpx.Response:
            return await client.request(
                method,
                url,
                headers=headers,
                json=json_body,
                timeout=self._timeout_seconds,
            )

        try:
            if self._http_client is not None:
                return await _send(self._http_client)
            async with httpx.AsyncClient() as client:
                return await _send(client)
        except httpx.HTTPError as exc:
            raise CrawlerError(f"GitHub API request failed: {type(exc).__name__}") from exc

    async def _fetch_pinned_repo_names(self, owner: str) -> list[tuple[str, str]]:
        """Fetch pinned `(owner, repo)` pairs via GitHub GraphQL when a token is configured."""
        if not self._token:
            return []
        query = (
            "query($login: String!) { "
            "user(login: $login) { "
            "pinnedItems(first: 6, types: REPOSITORY) { "
            "nodes { ... on Repository { name owner { login } } } "
            "} } }"
        )
        try:
            resp = await self._request(
                "POST",
                "/graphql",
                json_body={"query": query, "variables": {"login": owner}},
            )
            if resp.status_code != 200:
                return []
            payload = resp.json()
            if not isinstance(payload, dict):
                return []
            user_data = (payload.get("data") or {}).get("user") or {}
            nodes = (user_data.get("pinnedItems") or {}).get("nodes") or []
            pinned: list[tuple[str, str]] = []
            for node in nodes:
                if not isinstance(node, dict) or not node.get("name"):
                    continue
                owner_obj = node.get("owner")
                repo_owner = (
                    str(owner_obj.get("login") or "").strip() if isinstance(owner_obj, dict) else ""
                ) or owner
                pinned.append((repo_owner, str(node["name"])))
            return pinned
        except Exception:
            return []

    async def _fetch_repo_document(
        self,
        owner: str,
        repo: str,
        *,
        requested_url: str,
        repo_meta: dict[str, Any] | None = None,
        is_pinned: bool = False,
    ) -> ExtractedDocument:
        if repo_meta is None:
            meta_resp = await self._request("GET", f"/repos/{owner}/{repo}")
            if meta_resp.status_code == 404:
                raise CrawlerError(f"GitHub repository not found: {owner}/{repo}")
            if meta_resp.status_code in {403, 429}:
                raise CrawlerError(
                    f"GitHub API rate limit or access error ({meta_resp.status_code})."
                )
            if meta_resp.status_code >= 400:
                raise CrawlerError(f"GitHub repo fetch failed with HTTP {meta_resp.status_code}.")
            repo_meta = dict(meta_resp.json())

        langs_task = self._request("GET", f"/repos/{owner}/{repo}/languages")
        readme_task = self._request("GET", f"/repos/{owner}/{repo}/readme")
        releases_task = self._request("GET", f"/repos/{owner}/{repo}/releases?per_page=3")
        langs_resp, readme_resp, releases_resp = await asyncio.gather(
            langs_task, readme_task, releases_task
        )

        languages: list[str] = []
        if langs_resp.status_code == 200:
            raw_langs = langs_resp.json()
            if isinstance(raw_langs, dict):
                total_bytes = sum(int(v) for v in raw_langs.values() if isinstance(v, (int, float)))
                for lang_name, byte_count in raw_langs.items():
                    if total_bytes > 0 and isinstance(byte_count, (int, float)):
                        pct = (float(byte_count) / total_bytes) * 100.0
                        languages.append(f"{lang_name} ({pct:.1f}%)")
                    else:
                        languages.append(str(lang_name))

        readme_text = ""
        if readme_resp.status_code == 200:
            content_type = readme_resp.headers.get("content-type", "")
            if "json" in content_type or readme_resp.text.lstrip().startswith("{"):
                try:
                    readme_json = readme_resp.json()
                    encoded = str(readme_json.get("content") or "")
                    encoding = str(readme_json.get("encoding") or "").lower()
                    if encoded and encoding == "base64":
                        readme_text = base64.b64decode(encoded).decode("utf-8", errors="replace")
                    elif encoded:
                        readme_text = encoded
                except ValueError:
                    readme_text = readme_resp.text
            else:
                readme_text = readme_resp.text
            readme_text = readme_text.strip()[: self._max_readme_chars]

        releases_lines: list[str] = []
        if releases_resp.status_code == 200:
            raw_releases = releases_resp.json()
            if isinstance(raw_releases, list):
                for rel in raw_releases[:3]:
                    if not isinstance(rel, dict):
                        continue
                    tag = str(rel.get("tag_name") or "").strip()
                    rel_name = str(rel.get("name") or "").strip()
                    rel_body = str(rel.get("body") or "").strip().replace("\n", " ")[:240]
                    label = f"{tag} ({rel_name})" if rel_name and rel_name != tag else tag
                    if label:
                        releases_lines.append(
                            f"- {label}: {rel_body}" if rel_body else f"- {label}"
                        )

        canonical_repo_url = normalize_source_url(
            str(repo_meta.get("html_url") or f"https://github.com/{owner}/{repo}")
        )
        full_name = str(repo_meta.get("full_name") or f"{owner}/{repo}")
        description = str(repo_meta.get("description") or "").strip()
        stars = int(repo_meta.get("stargazers_count") or 0)
        forks = int(repo_meta.get("forks_count") or 0)
        topics = [str(t) for t in (repo_meta.get("topics") or []) if t]
        homepage = str(repo_meta.get("homepage") or "").strip()

        sections = [f"# GitHub Repository: {full_name}"]
        if is_pinned:
            sections.append("Pinned repository: Yes")
        if description:
            sections.append(f"Description: {description}")
        if homepage:
            sections.append(f"Homepage: {homepage}")
        sections.append(f"Stars: {stars} | Forks: {forks}")
        if languages:
            sections.append(f"Languages: {', '.join(languages)}")
        if topics:
            sections.append(f"Topics: {', '.join(topics)}")
        if releases_lines:
            sections.append("Recent Releases:\n" + "\n".join(releases_lines))
        if readme_text:
            sections.append("README:\n" + readme_text)

        return ExtractedDocument(
            source_url=canonical_repo_url,
            requested_url=requested_url,
            extractor_name=self.name,
            source_kind=LinkSourceKind.GITHUB_REPO,
            title=full_name,
            markdown_content="\n\n".join(sections),
            metadata={
                "owner": owner,
                "repo": repo,
                "stars": stars,
                "forks": forks,
                "languages": languages,
                "topics": topics,
                "is_pinned": is_pinned,
                "release_count": len(releases_lines),
            },
        )

    async def extract(
        self,
        url: str,
        *,
        multi_page: bool = False,
    ) -> list[ExtractedDocument]:
        """Extract a GitHub repository or a GitHub user's pinned/top repositories."""
        del multi_page
        normalized = normalize_source_url(url)
        target = parse_github_url(normalized)
        if target is None:
            raise CrawlerError(f"URL is not a valid GitHub profile or repository: {normalized}")

        if not target.is_profile and target.repo is not None:
            doc = await self._fetch_repo_document(
                target.owner,
                target.repo,
                requested_url=normalized,
            )
            return [doc]

        pinned_repos, repos_resp = await asyncio.gather(
            self._fetch_pinned_repo_names(target.owner),
            self._request("GET", f"/users/{target.owner}/repos?sort=pushed&per_page=20&type=owner"),
        )
        if repos_resp.status_code == 404:
            raise CrawlerError(f"GitHub profile not found: {target.owner}")
        if repos_resp.status_code in {403, 429}:
            raise CrawlerError(f"GitHub API rate limit or access error ({repos_resp.status_code}).")
        if repos_resp.status_code >= 400:
            raise CrawlerError(f"GitHub profile fetch failed with HTTP {repos_resp.status_code}.")

        raw_repos = repos_resp.json()
        if not isinstance(raw_repos, list) or (not raw_repos and not pinned_repos):
            raise CrawlerError(f"No public repositories found for GitHub user: {target.owner}")

        non_fork_repos = [r for r in raw_repos if isinstance(r, dict) and not r.get("fork", False)]
        candidate_repos = non_fork_repos or [r for r in raw_repos if isinstance(r, dict)]
        by_name = {str(r.get("name")): r for r in candidate_repos if r.get("name")}

        selected: list[tuple[str, str, dict[str, Any] | None, bool]] = []
        seen_full_names: set[str] = set()
        for pinned_owner, pinned_name in pinned_repos:
            key = f"{pinned_owner.lower()}/{pinned_name.lower()}"
            if key not in seen_full_names:
                seen_full_names.add(key)
                meta = (
                    by_name.get(pinned_name)
                    if pinned_owner.lower() == target.owner.lower()
                    else None
                )
                selected.append((pinned_owner, pinned_name, meta, True))

        ranked_rest = sorted(
            candidate_repos,
            key=lambda r: (int(r.get("stargazers_count") or 0), str(r.get("pushed_at") or "")),
            reverse=True,
        )
        for repo_item in ranked_rest:
            if len(selected) >= self._max_profile_repos:
                break
            name = str(repo_item.get("name") or "")
            key = f"{target.owner.lower()}/{name.lower()}"
            if name and key not in seen_full_names:
                seen_full_names.add(key)
                selected.append((target.owner, name, repo_item, False))

        semaphore = asyncio.Semaphore(4)

        async def _guarded_fetch(
            repo_owner: str,
            repo_name: str,
            meta: dict[str, Any] | None,
            is_pinned: bool,
        ) -> ExtractedDocument:
            async with semaphore:
                return await self._fetch_repo_document(
                    repo_owner,
                    repo_name,
                    requested_url=normalized,
                    repo_meta=meta,
                    is_pinned=is_pinned,
                )

        outcomes = await asyncio.gather(
            *(
                _guarded_fetch(repo_owner, repo_name, meta, is_pinned)
                for repo_owner, repo_name, meta, is_pinned in selected[: self._max_profile_repos]
            ),
            return_exceptions=True,
        )
        docs: list[ExtractedDocument] = []
        first_error: BaseException | None = None
        for outcome in outcomes:
            if isinstance(outcome, BaseException):
                if first_error is None:
                    first_error = outcome
                logger.warning(
                    "github_profile_repo_fetch_failed",
                    owner=target.owner,
                    error_type=type(outcome).__name__,
                )
                continue
            docs.append(outcome)

        if not docs and first_error is not None:
            if isinstance(first_error, CrawlerError):
                raise first_error
            raise CrawlerError(f"GitHub profile extraction failed: {first_error}") from first_error
        return docs


class JinaReaderExtractor:
    """Primary fast web page extractor powered by Jina Reader (`r.jina.ai`)."""

    name = "jina_reader"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str = "https://r.jina.ai",
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 20.0,
        min_content_chars: int = 80,
        max_content_chars: int = _DEFAULT_MAX_PAGE_CHARS,
    ) -> None:
        self._api_key = (api_key or "").strip() or None
        self._base_url = base_url.rstrip("/")
        self._http_client = http_client
        self._timeout_seconds = timeout_seconds
        self._min_content_chars = min_content_chars
        self._max_content_chars = max_content_chars

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> JinaReaderExtractor:
        """Construct JinaReaderExtractor from application Settings."""
        api_key = settings.jina_api_key.get_secret_value() if settings.jina_api_key else None
        return cls(
            api_key=api_key,
            base_url=settings.jina_reader_base_url,
            http_client=http_client,
        )

    @staticmethod
    def _looks_like_js_or_bot_wall(markdown: str) -> bool:
        lowered = markdown.lower()
        if len(markdown) < 1500 and any(marker in lowered for marker in _JS_WALL_MARKERS):
            return True
        return len(markdown) < 600 and any(
            marker in lowered
            for marker in (
                "access denied",
                "target url returned error",
                "403 forbidden",
                "401 unauthorized",
            )
        )

    async def extract(
        self,
        url: str,
        *,
        multi_page: bool = False,
    ) -> list[ExtractedDocument]:
        """Fetch clean Markdown for a web page using Jina Reader."""
        del multi_page
        normalized = normalize_source_url(url)
        target_url = f"{self._base_url}/{normalized}"
        headers = {
            "Accept": "application/json",
            "X-Return-Format": "markdown",
        }
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        async def _send(client: httpx.AsyncClient) -> httpx.Response:
            return await client.get(target_url, headers=headers, timeout=self._timeout_seconds)

        try:
            if self._http_client is not None:
                response = await _send(self._http_client)
            else:
                async with httpx.AsyncClient() as client:
                    response = await _send(client)
        except httpx.HTTPError as exc:
            raise CrawlerFallbackNeededError(
                f"Jina Reader network error: {type(exc).__name__}"
            ) from exc

        if response.status_code >= 400:
            raise CrawlerFallbackNeededError(f"Jina Reader returned HTTP {response.status_code}.")

        title: str | None = None
        content = ""
        content_type = response.headers.get("content-type", "")
        if "json" in content_type or response.text.lstrip().startswith("{"):
            try:
                payload = response.json()
                if isinstance(payload, dict):
                    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
                    if isinstance(data, dict):
                        raw_title = data.get("title")
                        title = str(raw_title).strip() if raw_title else None
                        content = str(data.get("content") or data.get("markdown") or "").strip()
            except ValueError:
                content = response.text.strip()
        else:
            content = response.text.strip()

        if len(content) < self._min_content_chars or self._looks_like_js_or_bot_wall(content):
            raise CrawlerFallbackNeededError(
                "Jina Reader returned thin or JS-blocked content requiring fallback."
            )

        return [
            ExtractedDocument(
                source_url=normalized,
                requested_url=normalized,
                extractor_name=self.name,
                source_kind=classify_source_url(normalized),
                title=title[:300] if title else None,
                markdown_content=content[: self._max_content_chars],
            )
        ]


class FirecrawlExtractor:
    """JS-heavy and multi-page fallback extractor using Firecrawl `/v1/scrape` and `/v1/map`."""

    name = "firecrawl"

    def __init__(
        self,
        *,
        api_key: str | None,
        base_url: str = "https://api.firecrawl.dev",
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 30.0,
        max_multi_pages: int = 4,
        max_content_chars: int = _DEFAULT_MAX_PAGE_CHARS,
    ) -> None:
        self._api_key = (api_key or "").strip() or None
        self._base_url = base_url.rstrip("/")
        self._http_client = http_client
        self._timeout_seconds = timeout_seconds
        self._max_multi_pages = max_multi_pages
        self._max_content_chars = max_content_chars

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> FirecrawlExtractor:
        """Construct FirecrawlExtractor from application Settings."""
        api_key = (
            settings.firecrawl_api_key.get_secret_value() if settings.firecrawl_api_key else None
        )
        return cls(
            api_key=api_key,
            base_url=settings.firecrawl_base_url,
            http_client=http_client,
        )

    async def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        if not self._api_key:
            raise CrawlerConfigurationError("FIRECRAWL_API_KEY is not configured.")

        url = f"{self._base_url}{path}"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

        async def _send(client: httpx.AsyncClient) -> httpx.Response:
            return await client.post(url, headers=headers, json=body, timeout=self._timeout_seconds)

        try:
            if self._http_client is not None:
                response = await _send(self._http_client)
            else:
                async with httpx.AsyncClient() as client:
                    response = await _send(client)
        except httpx.HTTPError as exc:
            raise CrawlerFallbackNeededError(
                f"Firecrawl request failed: {type(exc).__name__}"
            ) from exc

        if response.status_code >= 400:
            raise CrawlerFallbackNeededError(f"Firecrawl returned HTTP {response.status_code}.")

        try:
            payload = response.json()
        except ValueError as exc:
            raise CrawlerFallbackNeededError("Firecrawl returned invalid JSON.") from exc
        if not isinstance(payload, dict):
            raise CrawlerFallbackNeededError("Firecrawl returned unexpected payload type.")
        return payload

    async def _scrape_single(self, target_url: str, *, requested_url: str) -> ExtractedDocument:
        payload = await self._post("/v1/scrape", {"url": target_url, "formats": ["markdown"]})
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        if not isinstance(data, dict):
            raise CrawlerFallbackNeededError("Firecrawl scrape payload missing data object.")

        markdown = str(data.get("markdown") or "").strip()
        if not markdown:
            raise CrawlerFallbackNeededError("Firecrawl scrape returned empty markdown.")

        meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
        title_raw = meta.get("title") if isinstance(meta, dict) else None
        title = str(title_raw).strip() if title_raw else None

        return ExtractedDocument(
            source_url=normalize_source_url(target_url),
            requested_url=requested_url,
            extractor_name=self.name,
            source_kind=classify_source_url(target_url),
            title=title[:300] if title else None,
            markdown_content=markdown[: self._max_content_chars],
        )

    async def extract(
        self,
        url: str,
        *,
        multi_page: bool = False,
    ) -> list[ExtractedDocument]:
        """Scrape a JS-heavy page or map+scrape key sub-pages via Firecrawl."""
        normalized = normalize_source_url(url)
        if not multi_page or self._max_multi_pages <= 1:
            return [await self._scrape_single(normalized, requested_url=normalized)]

        urls_to_scrape = [normalized]
        try:
            map_payload = await self._post("/v1/map", {"url": normalized})
            raw_links = map_payload.get("links") or []
            root_host = (urlparse(normalized).hostname or "").lower()
            if isinstance(raw_links, list):
                for raw_link in raw_links:
                    if len(urls_to_scrape) >= self._max_multi_pages:
                        break
                    try:
                        candidate = normalize_source_url(str(raw_link))
                    except ValueError:
                        continue
                    if (
                        urlparse(candidate).hostname or ""
                    ).lower() == root_host and candidate not in urls_to_scrape:
                        urls_to_scrape.append(candidate)
        except CrawlerError:
            pass

        docs: list[ExtractedDocument] = []
        for target_url in urls_to_scrape:
            try:
                docs.append(await self._scrape_single(target_url, requested_url=normalized))
            except CrawlerError as exc:
                logger.warning(
                    "firecrawl_subpage_failed",
                    target_url=target_url,
                    error_type=type(exc).__name__,
                )

        if not docs:
            raise CrawlerFallbackNeededError("Firecrawl failed to extract any pages.")
        return docs


class Crawl4AIExtractor:
    """Self-hosted Playwright Crawl4AI interface for JS-rendered pages at scale."""

    name = "crawl4ai"

    def __init__(
        self,
        *,
        base_url: str | None,
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 30.0,
        max_content_chars: int = _DEFAULT_MAX_PAGE_CHARS,
    ) -> None:
        self._base_url = base_url.rstrip("/") if base_url else None
        self._http_client = http_client
        self._timeout_seconds = timeout_seconds
        self._max_content_chars = max_content_chars

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> Crawl4AIExtractor:
        """Construct Crawl4AIExtractor from application Settings."""
        return cls(base_url=settings.crawl4ai_base_url, http_client=http_client)

    async def extract(
        self,
        url: str,
        *,
        multi_page: bool = False,
    ) -> list[ExtractedDocument]:
        """Crawl a JS-heavy page through a self-hosted Crawl4AI server."""
        del multi_page
        if not self._base_url:
            raise CrawlerConfigurationError("CRAWL4AI_BASE_URL is not configured.")

        normalized = normalize_source_url(url)
        endpoint = f"{self._base_url}/crawl"
        body = {"urls": [normalized], "word_count_threshold": 10}

        async def _send(client: httpx.AsyncClient) -> httpx.Response:
            return await client.post(endpoint, json=body, timeout=self._timeout_seconds)

        try:
            if self._http_client is not None:
                response = await _send(self._http_client)
            else:
                async with httpx.AsyncClient() as client:
                    response = await _send(client)
        except httpx.HTTPError as exc:
            raise CrawlerError(f"Crawl4AI request failed: {type(exc).__name__}") from exc

        if response.status_code >= 400:
            raise CrawlerError(f"Crawl4AI returned HTTP {response.status_code}.")

        try:
            payload = response.json()
        except ValueError as exc:
            raise CrawlerError("Crawl4AI returned invalid JSON.") from exc

        results = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(results, list) or not results:
            raise CrawlerError("Crawl4AI returned no results.")

        first = results[0] if isinstance(results[0], dict) else {}
        markdown = str(first.get("markdown") or "").strip()
        if not markdown and isinstance(first.get("markdown_v2"), dict):
            markdown = str(first["markdown_v2"].get("raw_markdown") or "").strip()
        if not markdown:
            raise CrawlerError("Crawl4AI returned empty markdown.")

        metadata = first.get("metadata") if isinstance(first.get("metadata"), dict) else {}
        title_raw = metadata.get("title") if isinstance(metadata, dict) else None
        title = str(title_raw).strip() if title_raw else None

        return [
            ExtractedDocument(
                source_url=normalized,
                requested_url=normalized,
                extractor_name=self.name,
                source_kind=classify_source_url(normalized),
                title=title[:300] if title else None,
                markdown_content=markdown[: self._max_content_chars],
            )
        ]


class ExaContentsExtractor:
    """Extracts LinkedIn profiles, press coverage, and podcasts via Exa `/contents`."""

    name = "exa_contents"

    def __init__(
        self,
        *,
        api_key: str | None,
        base_url: str = "https://api.exa.ai",
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 20.0,
        max_content_chars: int = _DEFAULT_MAX_PAGE_CHARS,
    ) -> None:
        self._api_key = (api_key or "").strip() or None
        self._base_url = base_url.rstrip("/")
        self._http_client = http_client
        self._timeout_seconds = timeout_seconds
        self._max_content_chars = max_content_chars

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> ExaContentsExtractor:
        """Construct ExaContentsExtractor from application Settings."""
        api_key = settings.exa_api_key.get_secret_value() if settings.exa_api_key else None
        return cls(
            api_key=api_key,
            base_url=settings.exa_base_url,
            http_client=http_client,
        )

    async def extract(
        self,
        url: str,
        *,
        multi_page: bool = False,
    ) -> list[ExtractedDocument]:
        """Fetch clean text content from Exa Contents API without fragile login scrapers."""
        del multi_page
        if not self._api_key:
            raise CrawlerConfigurationError("EXA_API_KEY is not configured.")

        normalized = normalize_source_url(url)
        endpoint = f"{self._base_url}/contents"
        headers = {
            "x-api-key": self._api_key,
            "Content-Type": "application/json",
        }
        body = {"urls": [normalized], "text": True}

        async def _send(client: httpx.AsyncClient) -> httpx.Response:
            return await client.post(
                endpoint, headers=headers, json=body, timeout=self._timeout_seconds
            )

        try:
            if self._http_client is not None:
                response = await _send(self._http_client)
            else:
                async with httpx.AsyncClient() as client:
                    response = await _send(client)
        except httpx.HTTPError as exc:
            raise CrawlerError(f"Exa Contents request failed: {type(exc).__name__}") from exc

        if response.status_code >= 400:
            raise CrawlerError(f"Exa Contents returned HTTP {response.status_code}.")

        try:
            payload = response.json()
        except ValueError as exc:
            raise CrawlerError("Exa Contents returned invalid JSON.") from exc

        results = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(results, list) or not results:
            raise CrawlerError("Exa Contents returned no results.")

        first = results[0] if isinstance(results[0], dict) else {}
        text = str(first.get("text") or "").strip()
        if not text:
            raise CrawlerError("Exa Contents returned empty text.")

        title_raw = first.get("title")
        title = str(title_raw).strip() if title_raw else None

        return [
            ExtractedDocument(
                source_url=normalized,
                requested_url=normalized,
                extractor_name=self.name,
                source_kind=classify_source_url(normalized),
                title=title[:300] if title else None,
                markdown_content=text[: self._max_content_chars],
                metadata={
                    "author": first.get("author"),
                    "published_date": first.get("publishedDate"),
                },
            )
        ]


class CrawlerRouter:
    """Routes user URLs to the right extractor with deterministic JS-heavy fallbacks."""

    def __init__(
        self,
        *,
        github: LinkExtractor,
        jina: LinkExtractor,
        exa: LinkExtractor,
        fallbacks: list[LinkExtractor] | None = None,
    ) -> None:
        self._github = github
        self._jina = jina
        self._exa = exa
        self._fallbacks = list(fallbacks or [])

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> CrawlerRouter:
        """Build default pluggable crawler router from application Settings."""
        fallbacks: list[LinkExtractor] = []
        if settings.firecrawl_api_key and settings.firecrawl_api_key.get_secret_value().strip():
            fallbacks.append(FirecrawlExtractor.from_settings(settings, http_client=http_client))
        if settings.crawl4ai_base_url and settings.crawl4ai_base_url.strip():
            fallbacks.append(Crawl4AIExtractor.from_settings(settings, http_client=http_client))

        return cls(
            github=GitHubAPIExtractor.from_settings(settings, http_client=http_client),
            jina=JinaReaderExtractor.from_settings(settings, http_client=http_client),
            exa=ExaContentsExtractor.from_settings(settings, http_client=http_client),
            fallbacks=fallbacks,
        )

    async def _run_web_cascade(
        self,
        normalized_url: str,
        *,
        multi_page: bool,
    ) -> tuple[str, list[ExtractedDocument]]:
        """Run Jina primary extractor (unless multi-page requested) and cascade on JS/thin pages."""
        chain: list[LinkExtractor] = (
            [*self._fallbacks, self._jina]
            if multi_page and self._fallbacks
            else [self._jina, *self._fallbacks]
        )
        errors: list[str] = []

        for extractor in chain:
            try:
                docs = await extractor.extract(normalized_url, multi_page=multi_page)
                if docs:
                    return extractor.name, docs
            except CrawlerConfigurationError as exc:
                errors.append(f"{extractor.name}: {exc}")
                continue
            except CrawlerFallbackNeededError as exc:
                logger.info(
                    "crawler_cascade_fallback",
                    from_extractor=extractor.name,
                    url=normalized_url,
                    reason=str(exc),
                )
                errors.append(f"{extractor.name}: {exc}")
                continue
            except CrawlerError as exc:
                errors.append(f"{extractor.name}: {exc}")
                continue

        detail = "; ".join(errors) or "no extractors"
        raise CrawlerError(f"All web extractors failed for {normalized_url}: {detail}")

    async def extract(
        self,
        url: str,
        *,
        multi_page: bool = False,
    ) -> tuple[str, list[ExtractedDocument]]:
        """Normalize URL, pick optimal extractor route, and return (extractor_name, docs)."""
        normalized = normalize_source_url(url)
        kind = classify_source_url(normalized)

        if kind in {LinkSourceKind.GITHUB_PROFILE, LinkSourceKind.GITHUB_REPO}:
            docs = await self._github.extract(normalized, multi_page=multi_page)
            return self._github.name, docs

        if kind == LinkSourceKind.LINKEDIN_OR_PRESS:
            try:
                docs = await self._exa.extract(normalized, multi_page=multi_page)
                return self._exa.name, docs
            except CrawlerError:
                # Never scrape LinkedIn directly; only non-LinkedIn press can cascade to web.
                if is_linkedin_url(normalized):
                    raise
                return await self._run_web_cascade(normalized, multi_page=multi_page)

        return await self._run_web_cascade(normalized, multi_page=multi_page)
