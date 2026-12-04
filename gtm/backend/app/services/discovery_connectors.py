"""Discovery connectors (Exa Search/Monitors, YC, Product Hunt, funding feeds) & shared cache."""

from __future__ import annotations

import asyncio
import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Protocol, runtime_checkable
from urllib.parse import urlparse

import httpx

from app.agents.profile_manager import AsyncSessionProvider
from app.agents.tools import EmbeddingClient, OpenAICompatibleEmbeddingClient
from app.core.config import Settings
from app.core.logging import get_logger
from app.core.security import verify_hmac_sha256
from app.db.models import SharedStartup
from app.db.repositories import SharedStartupRepository
from app.domain.crawler import InvalidSourceURLError, normalize_source_url
from app.domain.discovery import (
    DiscoveredStartupCandidate,
    DiscoverySignalSource,
    SynthesizedQuery,
    infer_employee_band,
    normalize_startup_domain,
    parse_startup_hiring_requirements,
)
from app.domain.enums import EmployeeBand

logger = get_logger(__name__)

_AGGREGATOR_HOSTS = frozenset(
    {
        "crunchbase.com",
        "github.com",
        "linkedin.com",
        "medium.com",
        "news.ycombinator.com",
        "producthunt.com",
        "techcrunch.com",
        "twitter.com",
        "x.com",
        "ycombinator.com",
        "youtube.com",
    }
)


class DiscoveryConnectorError(RuntimeError):
    """Raised when an upstream startup discovery connector encounters a hard error."""


@runtime_checkable
class StartupDiscoveryConnector(Protocol):
    """Query-driven discovery connector (e.g., Exa Search)."""

    @property
    def name(self) -> str:
        """Identifier of the discovery connector."""

    async def search(
        self,
        query: str,
        *,
        limit: int = 10,
    ) -> list[DiscoveredStartupCandidate]:
        """Execute a discovery query and return normalized startup candidates."""


@runtime_checkable
class StartupFeedIngestor(Protocol):
    """Scheduled feed ingestor (e.g., YC Directory, Product Hunt, Funding RSS/JSON)."""

    @property
    def name(self) -> str:
        """Identifier of the feed ingestor."""

    async def fetch_recent(self, *, limit: int = 25) -> list[DiscoveredStartupCandidate]:
        """Fetch recent startup launches or funding announcements."""


def _root_homepage_from_url(raw_url: str) -> tuple[str, str] | None:
    """Return (domain, https://domain) when raw_url is a valid non-SSRF public URL."""
    try:
        domain = normalize_startup_domain(raw_url)
        parsed = urlparse(normalize_source_url(raw_url))
        scheme = parsed.scheme or "https"
        host = (parsed.hostname or "").lower()
        website = f"{scheme}://{host}"
        return domain, website
    except InvalidSourceURLError:
        return None


def _is_aggregator_domain(domain: str) -> bool:
    bare = domain.lower().removeprefix("www.")
    return bare in _AGGREGATOR_HOSTS or any(bare.endswith(f".{h}") for h in _AGGREGATOR_HOSTS)


def _extract_funding_stage(text: str | None) -> str | None:
    if not text:
        return None
    lowered = text.lower()
    patterns = (
        ("pre-seed", "Pre-Seed"),
        ("preseed", "Pre-Seed"),
        ("seed", "Seed"),
        ("series a", "Series A"),
        ("series b", "Series B"),
        ("series c", "Series C"),
        ("series d", "Series D"),
        ("yc ", "YC"),
        ("y combinator", "YC"),
    )
    for token, label in patterns:
        if token in lowered:
            return label
    return None


def _parse_datetime(raw: Any) -> datetime | None:
    if isinstance(raw, datetime):
        return raw.replace(tzinfo=UTC) if raw.tzinfo is None else raw.astimezone(UTC)
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(text)
        return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    except (TypeError, ValueError):
        return None


def _build_candidate_from_search_item(
    item: dict[str, Any],
    *,
    signal_source: DiscoverySignalSource,
    query_used: str | None = None,
) -> DiscoveredStartupCandidate | None:
    raw_url = str(item.get("url") or item.get("website") or item.get("website_url") or "").strip()
    if not raw_url:
        return None
    resolved = _root_homepage_from_url(raw_url)
    if resolved is None:
        return None
    domain, website_url = resolved
    if _is_aggregator_domain(domain) and not item.get("website_url") and not item.get("website"):
        return None

    explicit_website = str(item.get("website_url") or item.get("website") or "").strip()
    if explicit_website:
        explicit_resolved = _root_homepage_from_url(explicit_website)
        if explicit_resolved is not None:
            domain, website_url = explicit_resolved

    title = str(item.get("title") or item.get("company_name") or item.get("name") or "").strip()
    company_name = title.split(" - ")[0].split(" | ")[0].strip()[:200] if title else domain
    if not company_name:
        company_name = domain

    text = str(
        item.get("description")
        or item.get("text")
        or item.get("extract")
        or item.get("summary")
        or ""
    ).strip()
    highlights = item.get("highlights")
    if not text and isinstance(highlights, list):
        text = " ".join(str(h).strip() for h in highlights if h)

    funding_summary = str(item.get("funding_summary") or "").strip() or None
    funding_stage = str(item.get("funding_stage") or "").strip() or _extract_funding_stage(
        f"{title} {text} {funding_summary or ''}"
    )

    raw_emp_count = item.get("employee_count")
    emp_count: int | None = None
    if isinstance(raw_emp_count, int) and raw_emp_count > 0:
        emp_count = raw_emp_count

    raw_band = item.get("employee_band")
    band: EmployeeBand | None = None
    if isinstance(raw_band, str) and raw_band.strip():
        try:
            band = EmployeeBand(raw_band.strip())
        except ValueError:
            band = None
    if band is None:
        band = infer_employee_band(employee_count=emp_count, funding_stage=funding_stage)

    metadata: dict[str, Any] = {}
    if query_used:
        metadata["query"] = query_used
    if item.get("id"):
        metadata["external_id"] = str(item["id"])
    if item.get("monitorId"):
        metadata["monitor_id"] = str(item["monitorId"])

    try:
        signal_url = normalize_source_url(raw_url)
    except InvalidSourceURLError:
        signal_url = website_url

    req_meta = dict(metadata)
    for key in ("required_seniority", "min_years_experience", "target_roles", "remote_ok"):
        if key in item and item[key] is not None:
            req_meta[key] = item[key]

    location_str = str(item.get("location") or "").strip() or None
    req_sen, min_yrs, target_roles, remote_ok = parse_startup_hiring_requirements(
        title=title,
        description=text,
        location=location_str,
        raw_metadata=req_meta,
    )

    return DiscoveredStartupCandidate(
        domain=domain,
        company_name=company_name,
        website_url=website_url,
        description=text[:4000] if text else None,
        funding_summary=funding_summary,
        funding_stage=funding_stage,
        employee_count=emp_count,
        employee_band=band,
        location=location_str,
        industry=str(item.get("industry") or "").strip() or None,
        required_seniority=req_sen,
        min_years_experience=min_yrs,
        target_roles=target_roles,
        remote_ok=remote_ok,
        signal_source=signal_source,
        signal_url=signal_url,
        published_at=_parse_datetime(item.get("publishedDate") or item.get("published_at")),
        raw_metadata=metadata,
    )


class ExaSearchConnector:
    """Executes synthesized discovery queries against Exa `/search`."""

    name = "exa_search"

    def __init__(
        self,
        *,
        api_key: str | None,
        base_url: str = "https://api.exa.ai",
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 20.0,
    ) -> None:
        self._api_key = (api_key or "").strip() or None
        self._base_url = base_url.rstrip("/")
        self._http_client = http_client
        self._timeout_seconds = timeout_seconds

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> ExaSearchConnector:
        """Build ExaSearchConnector from Settings."""
        api_key = settings.exa_api_key.get_secret_value() if settings.exa_api_key else None
        return cls(
            api_key=api_key,
            base_url=settings.exa_base_url,
            http_client=http_client,
        )

    async def search(
        self,
        query: str,
        *,
        limit: int = 10,
    ) -> list[DiscoveredStartupCandidate]:
        """Query Exa `/search` for startups matching the synthesized discovery query."""
        if not self._api_key or not query.strip():
            return []

        endpoint = f"{self._base_url}/search"
        headers = {
            "x-api-key": self._api_key,
            "Content-Type": "application/json",
        }
        payload = {
            "query": query.strip(),
            "numResults": max(1, min(limit, 25)),
            "type": "auto",
            "category": "company",
            "contents": {"text": {"maxCharacters": 1500}, "highlights": True},
        }

        async def _send(client: httpx.AsyncClient) -> httpx.Response:
            return await client.post(
                endpoint,
                headers=headers,
                json=payload,
                timeout=self._timeout_seconds,
            )

        try:
            if self._http_client is not None:
                resp = await _send(self._http_client)
            else:
                async with httpx.AsyncClient() as client:
                    resp = await _send(client)
        except httpx.HTTPError as exc:
            logger.warning("exa_search_http_error", error_type=type(exc).__name__)
            return []

        if resp.status_code >= 400:
            logger.warning("exa_search_api_error", status_code=resp.status_code)
            return []

        try:
            data = resp.json()
        except ValueError:
            return []

        raw_results = data.get("results") if isinstance(data, dict) else None
        if not isinstance(raw_results, list):
            return []

        candidates: list[DiscoveredStartupCandidate] = []
        for item in raw_results:
            if not isinstance(item, dict):
                continue
            candidate = _build_candidate_from_search_item(
                item,
                signal_source=DiscoverySignalSource.EXA_SEARCH,
                query_used=query.strip(),
            )
            if candidate is not None:
                candidates.append(candidate)
        return candidates


class YCDirectoryIngestor:
    """Pluggable YC company directory feed ingestor."""

    name = "yc_directory"

    def __init__(
        self,
        *,
        feed_url: str = "https://yc-oss.github.io/api/companies/all.json",
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 20.0,
    ) -> None:
        self._feed_url = feed_url.strip()
        self._http_client = http_client
        self._timeout_seconds = timeout_seconds

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> YCDirectoryIngestor:
        """Build YCDirectoryIngestor from Settings."""
        return cls(feed_url=settings.yc_feed_url, http_client=http_client)

    def parse_items(
        self, items: list[dict[str, Any]], *, limit: int = 25
    ) -> list[DiscoveredStartupCandidate]:
        """Convert raw YC directory JSON records into normalized DiscoveredStartupCandidates."""
        candidates: list[DiscoveredStartupCandidate] = []
        for row in items:
            if len(candidates) >= limit:
                break
            if not isinstance(row, dict):
                continue
            website = str(row.get("website") or row.get("website_url") or "").strip()
            if not website:
                continue
            resolved = _root_homepage_from_url(website)
            if resolved is None:
                continue
            domain, website_url = resolved
            if _is_aggregator_domain(domain):
                continue

            name = str(row.get("name") or row.get("company_name") or domain).strip()[:200]
            one_liner = str(row.get("one_liner") or "").strip()
            long_desc = str(row.get("long_description") or "").strip()
            description = " - ".join(p for p in (one_liner, long_desc) if p) or None
            batch = str(row.get("batch") or "").strip()
            team_size = row.get("team_size")
            emp_count = int(team_size) if isinstance(team_size, int) and team_size > 0 else None
            industries = row.get("industries") or row.get("tags") or []
            industry_str = (
                ", ".join(str(x).strip() for x in industries[:3] if x)
                if isinstance(industries, list)
                else str(industries or "").strip() or None
            )
            yc_url = str(row.get("url") or "").strip() or website_url
            try:
                signal_url = normalize_source_url(yc_url)
            except InvalidSourceURLError:
                signal_url = website_url

            stage = f"YC {batch}".strip() if batch else "YC"
            loc_str = str(row.get("all_locations") or row.get("location") or "").strip() or None
            yc_meta = {
                "yc_batch": batch,
                "is_hiring": bool(row.get("isHiring", False)),
            }
            for key in ("required_seniority", "min_years_experience", "target_roles", "remote_ok"):
                if key in row and row[key] is not None:
                    yc_meta[key] = row[key]
            req_sen, min_yrs, target_roles, remote_ok = parse_startup_hiring_requirements(
                title=name,
                description=description,
                location=loc_str,
                raw_metadata=yc_meta,
            )
            candidates.append(
                DiscoveredStartupCandidate(
                    domain=domain,
                    company_name=name,
                    website_url=website_url,
                    description=description[:4000] if description else None,
                    funding_summary=f"Y Combinator ({batch})" if batch else "Y Combinator startup",
                    funding_stage=stage,
                    employee_count=emp_count,
                    employee_band=infer_employee_band(
                        employee_count=emp_count,
                        funding_stage=stage,
                    ),
                    location=loc_str,
                    industry=industry_str,
                    required_seniority=req_sen,
                    min_years_experience=min_yrs,
                    target_roles=target_roles,
                    remote_ok=remote_ok,
                    signal_source=DiscoverySignalSource.YC_DIRECTORY,
                    signal_url=signal_url,
                    raw_metadata={
                        "yc_batch": batch,
                        "is_hiring": bool(row.get("isHiring", False)),
                    },
                )
            )
        return candidates

    async def fetch_recent(self, *, limit: int = 25) -> list[DiscoveredStartupCandidate]:
        """Fetch recent companies from the configured YC directory JSON feed."""
        if not self._feed_url:
            return []

        async def _send(client: httpx.AsyncClient) -> httpx.Response:
            return await client.get(self._feed_url, timeout=self._timeout_seconds)

        try:
            if self._http_client is not None:
                resp = await _send(self._http_client)
            else:
                async with httpx.AsyncClient() as client:
                    resp = await _send(client)
        except httpx.HTTPError as exc:
            logger.warning("yc_feed_http_error", error_type=type(exc).__name__)
            return []

        if resp.status_code >= 400:
            logger.warning("yc_feed_api_error", status_code=resp.status_code)
            return []

        try:
            payload = resp.json()
        except ValueError:
            return []
        if isinstance(payload, dict) and isinstance(payload.get("companies"), list):
            items = payload["companies"]
        elif isinstance(payload, list):
            items = payload
        else:
            return []
        return self.parse_items(items, limit=limit)


class ProductHuntIngestor:
    """Pluggable Product Hunt GraphQL v2 daily launch ingestor."""

    name = "product_hunt"

    def __init__(
        self,
        *,
        api_token: str | None,
        graphql_url: str = "https://api.producthunt.com/v2/api/graphql",
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 20.0,
    ) -> None:
        self._api_token = (api_token or "").strip() or None
        self._graphql_url = graphql_url.strip()
        self._http_client = http_client
        self._timeout_seconds = timeout_seconds

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> ProductHuntIngestor:
        """Build ProductHuntIngestor from Settings."""
        token = (
            settings.product_hunt_api_token.get_secret_value()
            if settings.product_hunt_api_token
            else None
        )
        return cls(
            api_token=token,
            graphql_url=settings.product_hunt_graphql_url,
            http_client=http_client,
        )

    def parse_posts(
        self, posts: list[dict[str, Any]], *, limit: int = 25
    ) -> list[DiscoveredStartupCandidate]:
        """Convert Product Hunt post nodes into normalized DiscoveredStartupCandidates."""
        candidates: list[DiscoveredStartupCandidate] = []
        for post in posts:
            if len(candidates) >= limit:
                break
            if not isinstance(post, dict):
                continue
            website = str(post.get("website") or post.get("website_url") or "").strip()
            if not website:
                continue
            resolved = _root_homepage_from_url(website)
            if resolved is None:
                continue
            domain, website_url = resolved
            if _is_aggregator_domain(domain):
                continue

            name = str(post.get("name") or domain).strip()[:200]
            tagline = str(post.get("tagline") or "").strip()
            description_raw = str(post.get("description") or "").strip()
            description = " - ".join(p for p in (tagline, description_raw) if p) or None
            ph_url = str(post.get("url") or "").strip() or website_url
            try:
                signal_url = normalize_source_url(ph_url)
            except InvalidSourceURLError:
                signal_url = website_url

            topics_list: list[str] = []
            topics_obj = post.get("topics")
            if isinstance(topics_obj, dict):
                for edge in topics_obj.get("edges") or []:
                    if isinstance(edge, dict) and isinstance(edge.get("node"), dict):
                        t_name = str(edge["node"].get("name") or "").strip()
                        if t_name:
                            topics_list.append(t_name)

            req_sen, min_yrs, target_roles, remote_ok = parse_startup_hiring_requirements(
                title=name,
                description=description,
            )
            candidates.append(
                DiscoveredStartupCandidate(
                    domain=domain,
                    company_name=name,
                    website_url=website_url,
                    description=description[:4000] if description else None,
                    funding_summary="Product Hunt launch",
                    employee_band=EmployeeBand.BAND_1_30,
                    industry=", ".join(topics_list[:3]) if topics_list else None,
                    required_seniority=req_sen,
                    min_years_experience=min_yrs,
                    target_roles=target_roles,
                    remote_ok=remote_ok,
                    signal_source=DiscoverySignalSource.PRODUCT_HUNT,
                    signal_url=signal_url,
                    published_at=_parse_datetime(post.get("createdAt")),
                    raw_metadata={
                        "votes_count": int(post.get("votesCount") or 0),
                        "topics": topics_list,
                    },
                )
            )
        return candidates

    async def fetch_recent(self, *, limit: int = 25) -> list[DiscoveredStartupCandidate]:
        """Fetch recent launches via Product Hunt GraphQL v2 API."""
        if not self._api_token or not self._graphql_url:
            return []

        query = (
            "query($first: Int!) { "
            "posts(first: $first, order: VOTES) { "
            "edges { node { id name tagline description website url votesCount createdAt "
            "topics(first: 3) { edges { node { name } } } } } "
            "} }"
        )
        headers = {
            "Authorization": f"Bearer {self._api_token}",
            "Content-Type": "application/json",
        }
        body = {"query": query, "variables": {"first": max(1, min(limit, 50))}}

        async def _send(client: httpx.AsyncClient) -> httpx.Response:
            return await client.post(
                self._graphql_url,
                headers=headers,
                json=body,
                timeout=self._timeout_seconds,
            )

        try:
            if self._http_client is not None:
                resp = await _send(self._http_client)
            else:
                async with httpx.AsyncClient() as client:
                    resp = await _send(client)
        except httpx.HTTPError as exc:
            logger.warning("product_hunt_http_error", error_type=type(exc).__name__)
            return []

        if resp.status_code >= 400:
            logger.warning("product_hunt_api_error", status_code=resp.status_code)
            return []

        try:
            payload = resp.json()
        except ValueError:
            return []
        edges = (
            ((payload.get("data") or {}).get("posts") or {}).get("edges") or []
            if isinstance(payload, dict)
            else []
        )
        posts = [
            e["node"] for e in edges if isinstance(e, dict) and isinstance(e.get("node"), dict)
        ]
        return self.parse_posts(posts, limit=limit)


class FundingFeedIngestor:
    """Pluggable JSON or RSS/Atom funding-news feed ingestor."""

    name = "funding_feed"

    def __init__(
        self,
        *,
        feed_urls: Sequence[str] = (),
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 20.0,
    ) -> None:
        self._feed_urls = [u.strip() for u in feed_urls if u and u.strip()]
        self._http_client = http_client
        self._timeout_seconds = timeout_seconds

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> FundingFeedIngestor:
        """Build FundingFeedIngestor from Settings."""
        return cls(feed_urls=settings.funding_feed_urls, http_client=http_client)

    @staticmethod
    def _extract_domain_from_text(text: str) -> str | None:
        match = re.search(r"https?://([A-Za-z0-9.\-]+\.[A-Za-z]{2,})", text)
        if not match:
            return None
        candidate = match.group(0)
        resolved = _root_homepage_from_url(candidate)
        if resolved is None or _is_aggregator_domain(resolved[0]):
            return None
        return resolved[0]

    def parse_json_feed(self, payload: Any, *, limit: int = 25) -> list[DiscoveredStartupCandidate]:
        """Parse JSON funding items into normalized DiscoveredStartupCandidates."""
        if isinstance(payload, dict):
            raw_items = payload.get("items") or payload.get("results") or payload.get("articles")
        elif isinstance(payload, list):
            raw_items = payload
        else:
            raw_items = []
        if not isinstance(raw_items, list):
            return []

        candidates: list[DiscoveredStartupCandidate] = []
        for item in raw_items:
            if len(candidates) >= limit:
                break
            if not isinstance(item, dict):
                continue
            cand = _build_candidate_from_search_item(
                item,
                signal_source=DiscoverySignalSource.FUNDING_FEED,
            )
            if cand is not None:
                candidates.append(cand)
        return candidates

    def parse_rss_xml(self, xml_text: str, *, limit: int = 25) -> list[DiscoveredStartupCandidate]:
        """Parse RSS 2.0 or Atom XML funding feeds safely."""
        if not xml_text.strip() or "<!ENTITY" in xml_text.upper():
            return []
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError:
            return []

        candidates: list[DiscoveredStartupCandidate] = []
        # Support both RSS <item> and Atom <entry>.
        entries = root.findall(".//item") or root.findall(".//{http://www.w3.org/2005/Atom}entry")
        for entry in entries:
            if len(candidates) >= limit:
                break
            title = (
                entry.findtext("title")
                or entry.findtext("{http://www.w3.org/2005/Atom}title")
                or ""
            ).strip()
            link = (entry.findtext("link") or "").strip()
            if not link:
                atom_link = entry.find("{http://www.w3.org/2005/Atom}link")
                if atom_link is not None:
                    link = str(atom_link.attrib.get("href") or "").strip()
            desc = (
                entry.findtext("description")
                or entry.findtext("{http://www.w3.org/2005/Atom}summary")
                or ""
            ).strip()
            pub_raw = (
                entry.findtext("pubDate")
                or entry.findtext("{http://www.w3.org/2005/Atom}updated")
                or ""
            ).strip()

            embedded_domain = self._extract_domain_from_text(f"{title} {desc}")
            website_candidate = f"https://{embedded_domain}" if embedded_domain else link
            if not website_candidate:
                continue
            resolved = _root_homepage_from_url(website_candidate)
            if resolved is None or _is_aggregator_domain(resolved[0]):
                continue

            domain, website_url = resolved
            company_name = title.split(" raises ")[0].split(" - ")[0].strip()[:200] or domain
            funding_stage = _extract_funding_stage(f"{title} {desc}")
            try:
                signal_url = normalize_source_url(link) if link else website_url
            except InvalidSourceURLError:
                signal_url = website_url

            req_sen, min_yrs, target_roles, remote_ok = parse_startup_hiring_requirements(
                title=title,
                description=desc,
            )
            candidates.append(
                DiscoveredStartupCandidate(
                    domain=domain,
                    company_name=company_name,
                    website_url=website_url,
                    description=desc[:4000] if desc else title[:4000] or None,
                    funding_summary=title[:500] or None,
                    funding_stage=funding_stage,
                    employee_band=infer_employee_band(funding_stage=funding_stage),
                    required_seniority=req_sen,
                    min_years_experience=min_yrs,
                    target_roles=target_roles,
                    remote_ok=remote_ok,
                    signal_source=DiscoverySignalSource.FUNDING_FEED,
                    signal_url=signal_url,
                    published_at=_parse_datetime(pub_raw),
                )
            )
        return candidates

    async def fetch_recent(self, *, limit: int = 25) -> list[DiscoveredStartupCandidate]:
        """Fetch and parse all configured funding feed URLs."""
        if not self._feed_urls:
            return []

        async def _fetch_one(url: str) -> list[DiscoveredStartupCandidate]:
            try:
                normalized = normalize_source_url(url)
            except InvalidSourceURLError:
                return []

            async def _send(client: httpx.AsyncClient) -> httpx.Response:
                return await client.get(normalized, timeout=self._timeout_seconds)

            try:
                if self._http_client is not None:
                    resp = await _send(self._http_client)
                else:
                    async with httpx.AsyncClient() as client:
                        resp = await _send(client)
            except httpx.HTTPError:
                return []

            if resp.status_code >= 400:
                return []

            content_type = resp.headers.get("content-type", "").lower()
            text = resp.text.lstrip()
            if "json" in content_type or text.startswith(("{", "[")):
                try:
                    return self.parse_json_feed(resp.json(), limit=limit)
                except ValueError:
                    return []
            return self.parse_rss_xml(text, limit=limit)

        batches = await asyncio.gather(*(_fetch_one(url) for url in self._feed_urls))
        merged: list[DiscoveredStartupCandidate] = []
        for batch in batches:
            merged.extend(batch)
            if len(merged) >= limit:
                break
        return merged[:limit]


def verify_exa_webhook_signature(
    *,
    secret: str | None,
    headers: Mapping[str, str],
    raw_body: bytes,
) -> bool:
    """Verify Exa Monitor HMAC-SHA256 webhook signature in constant time."""
    if not secret or not secret.strip():
        return False

    lower_headers = {k.lower(): v for k, v in headers.items()}
    sig = (
        lower_headers.get("x-exa-signature")
        or lower_headers.get("exa-signature")
        or lower_headers.get("x-webhook-signature")
        or ""
    ).strip()
    if not sig:
        return False
    prefix = "sha256=" if sig.startswith("sha256=") else ""
    return verify_hmac_sha256(secret.strip(), raw_body, sig, prefix=prefix)


def parse_exa_monitor_payload(payload: dict[str, Any]) -> list[DiscoveredStartupCandidate]:
    """Parse an Exa Monitors webhook JSON payload into DiscoveredStartupCandidates."""
    raw_items: list[Any] = []
    for key in ("results", "items", "events"):
        val = payload.get(key)
        if isinstance(val, list):
            raw_items.extend(val)

    data = payload.get("data")
    if isinstance(data, dict):
        if isinstance(data.get("results"), list):
            raw_items.extend(data["results"])
        elif data.get("url") or data.get("website"):
            raw_items.append(data)
    elif isinstance(data, list):
        raw_items.extend(data)

    if not raw_items and (payload.get("url") or payload.get("website")):
        raw_items.append(payload)

    monitor_id = payload.get("monitorId") or payload.get("monitor_id")
    candidates: list[DiscoveredStartupCandidate] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        enriched_item = dict(item)
        if monitor_id and not enriched_item.get("monitorId"):
            enriched_item["monitorId"] = monitor_id
        cand = _build_candidate_from_search_item(
            enriched_item,
            signal_source=DiscoverySignalSource.EXA_MONITOR,
        )
        if cand is not None:
            candidates.append(cand)
    return candidates


class SharedDiscoveryService:
    """Populates `shared_startups` centrally across connectors, feeds, and Exa webhooks."""

    def __init__(
        self,
        *,
        session_provider: AsyncSessionProvider,
        connectors: Sequence[StartupDiscoveryConnector] = (),
        feed_ingestors: Sequence[StartupFeedIngestor] = (),
        embedding_client: EmbeddingClient | None = None,
    ) -> None:
        self._session_provider = session_provider
        self._connectors = list(connectors)
        self._feed_ingestors = list(feed_ingestors)
        self._embedding_client = embedding_client

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        session_provider: AsyncSessionProvider,
        http_client: httpx.AsyncClient | None = None,
    ) -> SharedDiscoveryService:
        """Build SharedDiscoveryService with Exa, YC, Product Hunt, and Funding feeds."""
        connectors: list[StartupDiscoveryConnector] = [
            ExaSearchConnector.from_settings(settings, http_client=http_client),
        ]
        feed_ingestors: list[StartupFeedIngestor] = [
            YCDirectoryIngestor.from_settings(settings, http_client=http_client),
            ProductHuntIngestor.from_settings(settings, http_client=http_client),
            FundingFeedIngestor.from_settings(settings, http_client=http_client),
        ]
        embedding_client = OpenAICompatibleEmbeddingClient.from_settings(
            settings,
            http_client=http_client,
        )
        return cls(
            session_provider=session_provider,
            connectors=connectors,
            feed_ingestors=feed_ingestors,
            embedding_client=embedding_client,
        )

    @staticmethod
    def _deduplicate_candidates(
        candidates: Sequence[DiscoveredStartupCandidate],
    ) -> list[DiscoveredStartupCandidate]:
        by_domain: dict[str, DiscoveredStartupCandidate] = {}
        for cand in candidates:
            existing = by_domain.get(cand.domain)
            if existing is None:
                by_domain[cand.domain] = cand
                continue
            by_domain[cand.domain] = existing.model_copy(
                update={
                    "description": existing.description or cand.description,
                    "funding_summary": existing.funding_summary or cand.funding_summary,
                    "funding_stage": existing.funding_stage or cand.funding_stage,
                    "employee_count": existing.employee_count or cand.employee_count,
                    "employee_band": existing.employee_band or cand.employee_band,
                    "location": existing.location or cand.location,
                    "industry": existing.industry or cand.industry,
                    "required_seniority": existing.required_seniority or cand.required_seniority,
                    "min_years_experience": (
                        existing.min_years_experience
                        if existing.min_years_experience is not None
                        else cand.min_years_experience
                    ),
                    "target_roles": list(
                        dict.fromkeys([*existing.target_roles, *cand.target_roles])
                    ),
                    "remote_ok": (
                        existing.remote_ok if existing.remote_ok is not None else cand.remote_ok
                    ),
                    "signal_url": existing.signal_url or cand.signal_url,
                    "raw_metadata": {**existing.raw_metadata, **cand.raw_metadata},
                }
            )
        return list(by_domain.values())

    async def ingest_candidates(
        self,
        candidates: Sequence[DiscoveredStartupCandidate],
    ) -> list[SharedStartup]:
        """Deduplicate, optionally embed, and upsert candidates into `shared_startups`."""
        deduped = self._deduplicate_candidates(candidates)
        if not deduped:
            return []

        embeddings_by_domain: dict[str, list[float] | None] = {}
        if self._embedding_client is not None:
            sem = asyncio.Semaphore(4)

            async def _embed(cand: DiscoveredStartupCandidate) -> tuple[str, list[float] | None]:
                async with sem:
                    assert self._embedding_client is not None
                    vec = await self._embedding_client.embed_query(
                        cand.startup_text_for_embedding()
                    )
                    return cand.domain, vec

            pairs = await asyncio.gather(*(_embed(cand) for cand in deduped))
            embeddings_by_domain = dict(pairs)

        saved: list[SharedStartup] = []
        async with self._session_provider.acquire() as session:
            repo = SharedStartupRepository(session)
            for cand in deduped:
                startup = await repo.upsert_startup(
                    domain=cand.domain,
                    company_name=cand.company_name,
                    website_url=cand.website_url,
                    description=cand.description,
                    funding_summary=cand.funding_summary,
                    funding_stage=cand.funding_stage,
                    employee_band=cand.resolved_employee_band(),
                    required_seniority=cand.required_seniority,
                    min_years_experience=cand.min_years_experience,
                    target_roles=cand.target_roles,
                    remote_ok=cand.remote_ok,
                    signal_source=cand.signal_source.value,
                    signal_url=cand.signal_url,
                    raw_metadata={
                        **cand.raw_metadata,
                        **({"location": cand.location} if cand.location else {}),
                        **({"industry": cand.industry} if cand.industry else {}),
                    },
                    summary_embedding=embeddings_by_domain.get(cand.domain),
                )
                saved.append(startup)
        return saved

    async def run_query_discovery(
        self,
        queries: Sequence[SynthesizedQuery],
        *,
        limit_per_query: int = 10,
    ) -> list[SharedStartup]:
        """Execute synthesized queries across all query connectors and persist results."""
        if not self._connectors or not queries:
            return []
        tasks = [
            connector.search(q.query, limit=limit_per_query)
            for connector in self._connectors
            for q in queries
        ]
        batches = await asyncio.gather(*tasks, return_exceptions=True)
        all_candidates: list[DiscoveredStartupCandidate] = []
        for batch in batches:
            if isinstance(batch, BaseException):
                logger.warning("discovery_connector_failed", error_type=type(batch).__name__)
                continue
            all_candidates.extend(batch)
        return await self.ingest_candidates(all_candidates)

    async def refresh_feeds(self, *, limit_per_feed: int = 25) -> list[SharedStartup]:
        """Poll all configured feed ingestors (YC, Product Hunt, funding feeds) centrally."""
        if not self._feed_ingestors:
            return []
        batches = await asyncio.gather(
            *(ingestor.fetch_recent(limit=limit_per_feed) for ingestor in self._feed_ingestors),
            return_exceptions=True,
        )
        all_candidates: list[DiscoveredStartupCandidate] = []
        for batch in batches:
            if isinstance(batch, BaseException):
                logger.warning("discovery_feed_failed", error_type=type(batch).__name__)
                continue
            all_candidates.extend(batch)
        return await self.ingest_candidates(all_candidates)

    async def ingest_exa_monitor_payload(self, payload: dict[str, Any]) -> list[SharedStartup]:
        """Parse and persist startups from an Exa Monitors webhook payload."""
        candidates = parse_exa_monitor_payload(payload)
        return await self.ingest_candidates(candidates)
