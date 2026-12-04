"""Pure domain contracts, URL normalization, and source classification for link ingestion."""

from __future__ import annotations

import ipaddress
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.domain.enums import ProofCategory
from app.domain.memory import ProofCardSchema

_TRACKING_QUERY_PARAMS = frozenset(
    {
        "fbclid",
        "gclid",
        "igshid",
        "mc_cid",
        "mc_eid",
        "ref",
        "ref_src",
        "si",
        "source",
    }
)

_GITHUB_RESERVED_PREFIXES = frozenset(
    {
        "about",
        "apps",
        "collections",
        "contact",
        "customer-stories",
        "enterprise",
        "events",
        "explore",
        "features",
        "issues",
        "login",
        "marketplace",
        "new",
        "notifications",
        "orgs",
        "pricing",
        "pulls",
        "search",
        "security",
        "settings",
        "signup",
        "solutions",
        "sponsors",
        "team",
        "topics",
        "trending",
    }
)

_LINKEDIN_HOSTS = frozenset({"linkedin.com", "www.linkedin.com"})

_PRESS_AND_PODCAST_HOSTS = frozenset(
    {
        "bloomberg.com",
        "businessinsider.com",
        "forbes.com",
        "ft.com",
        "open.spotify.com",
        "podcasts.apple.com",
        "techcrunch.com",
        "theinformation.com",
        "venturebeat.com",
        "wired.com",
        "wsj.com",
    }
)


class InvalidSourceURLError(ValueError):
    """Raised when a user-supplied URL is malformed, unsupported, or unsafe to crawl."""


class LinkSourceKind(StrEnum):
    """Classified route target for the pluggable crawler router."""

    GITHUB_PROFILE = "github_profile"
    GITHUB_REPO = "github_repo"
    LINKEDIN_OR_PRESS = "linkedin_or_press"
    WEB_PAGE = "web_page"


def _is_disallowed_host(hostname: str) -> bool:
    """Block loopback, link-local, private-network, and internal hostnames (SSRF guard)."""
    lowered = hostname.strip().lower().rstrip(".")
    if (
        not lowered
        or lowered == "localhost"
        or lowered.endswith((".local", ".internal", ".localhost"))
    ):
        return True

    try:
        ip = ipaddress.ip_address(lowered)
    except ValueError:
        # Must look like a public domain name with at least one dot.
        return "." not in lowered

    return (
        not ip.is_global
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def normalize_source_url(raw_url: str) -> str:
    """Validate and canonicalize an HTTP(S) source URL for deduplication & safe crawling."""
    candidate = raw_url.strip()
    if not candidate:
        raise InvalidSourceURLError("Source URL must not be empty.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in candidate):
        raise InvalidSourceURLError("Source URL must not contain control characters.")

    parsed = urlparse(candidate)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise InvalidSourceURLError(f"Unsupported URL scheme: {parsed.scheme or '<empty>'}")

    if parsed.username or parsed.password:
        raise InvalidSourceURLError("Credentials inside source URLs are not allowed.")

    hostname = (parsed.hostname or "").lower()
    if _is_disallowed_host(hostname):
        raise InvalidSourceURLError(f"Host is not crawlable: {hostname or '<empty>'}")

    port = parsed.port
    formatted_host = f"[{hostname}]" if ":" in hostname else hostname
    netloc = formatted_host
    if port is not None and not (
        (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    ):
        netloc = f"{formatted_host}:{port}"

    path = parsed.path.rstrip("/")
    filtered_params = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_QUERY_PARAMS
    ]
    filtered_params.sort()
    query = urlencode(filtered_params)

    return urlunparse((scheme, netloc, path, "", query, ""))


class GitHubTarget(BaseModel):
    """Parsed GitHub owner or owner/repo target."""

    model_config = ConfigDict(extra="forbid")

    owner: str = Field(min_length=1, max_length=100)
    repo: str | None = Field(default=None, max_length=200)
    canonical_url: str
    is_profile: bool


def parse_github_url(url: str) -> GitHubTarget | None:
    """Extract GitHub owner/repo details if url points to a GitHub profile or repository."""
    normalized = normalize_source_url(url)
    parsed = urlparse(normalized)
    host = (parsed.hostname or "").lower()
    if host not in {"github.com", "www.github.com"}:
        return None

    segments = [seg for seg in parsed.path.split("/") if seg]
    if not segments:
        return None

    owner = segments[0]
    if owner.lower() in _GITHUB_RESERVED_PREFIXES:
        return None

    if len(segments) == 1:
        return GitHubTarget(
            owner=owner,
            repo=None,
            canonical_url=f"https://github.com/{owner}",
            is_profile=True,
        )

    repo = segments[1]
    if repo.endswith(".git"):
        repo = repo[:-4]
    if not repo:
        return None

    return GitHubTarget(
        owner=owner,
        repo=repo,
        canonical_url=f"https://github.com/{owner}/{repo}",
        is_profile=False,
    )


def is_linkedin_url(url: str) -> bool:
    """Return True when the URL belongs to LinkedIn."""
    parsed = urlparse(normalize_source_url(url))
    host = (parsed.hostname or "").lower()
    return host in _LINKEDIN_HOSTS or host.endswith(".linkedin.com")


def classify_source_url(url: str) -> LinkSourceKind:
    """Classify a normalized URL into its primary extraction route."""
    normalized = normalize_source_url(url)
    gh = parse_github_url(normalized)
    if gh is not None:
        return LinkSourceKind.GITHUB_PROFILE if gh.is_profile else LinkSourceKind.GITHUB_REPO

    parsed = urlparse(normalized)
    host = (parsed.hostname or "").lower()
    bare_host = host[4:] if host.startswith("www.") else host
    if (
        host in _LINKEDIN_HOSTS
        or host.endswith(".linkedin.com")
        or host in _PRESS_AND_PODCAST_HOSTS
        or bare_host in _PRESS_AND_PODCAST_HOSTS
    ):
        return LinkSourceKind.LINKEDIN_OR_PRESS

    return LinkSourceKind.WEB_PAGE


class ExtractedDocument(BaseModel):
    """Normalized clean Markdown/text payload emitted by any pluggable crawler."""

    model_config = ConfigDict(extra="forbid")

    source_url: str = Field(min_length=1)
    requested_url: str = Field(min_length=1)
    extractor_name: str = Field(min_length=1, max_length=64)
    source_kind: LinkSourceKind
    title: str | None = Field(default=None, max_length=300)
    markdown_content: str = Field(min_length=1)
    metadata: dict[str, Any] = Field(default_factory=dict)
    crawled_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class DistilledProofDraft(BaseModel):
    """Single atomic Proof Card draft returned by the structured LLM distiller."""

    model_config = ConfigDict(extra="forbid")

    source_url: str | None = None
    category: ProofCategory
    headline: str = Field(min_length=3, max_length=240)
    concrete_details: str = Field(min_length=3, max_length=2000)
    tags: list[str] = Field(default_factory=list, max_length=12)

    @field_validator("headline", "concrete_details")
    @classmethod
    def _strip_text(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 3:
            raise ValueError("Field must contain at least 3 non-whitespace characters.")
        return cleaned


class DistilledProofBatch(BaseModel):
    """Structured JSON container output by the Proof-Card LLM distiller."""

    model_config = ConfigDict(extra="forbid")

    cards: list[DistilledProofDraft] = Field(default_factory=list, max_length=12)


class LinkIngestionResult(BaseModel):
    """Outcome summary returned after crawling, distilling, and upserting a user URL."""

    model_config = ConfigDict(extra="forbid")

    requested_url: str
    normalized_url: str
    extractor_used: str
    documents_extracted: int = Field(ge=0)
    cards_upserted: list[ProofCardSchema] = Field(default_factory=list)
    cards_pruned: int = Field(default=0, ge=0)
    crawled_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class RecrawlSummary(BaseModel):
    """Batch metrics emitted by one pass of the weekly link re-crawl worker."""

    model_config = ConfigDict(extra="forbid")

    tenants_checked: int = Field(default=0, ge=0)
    urls_recrawled: int = Field(default=0, ge=0)
    cards_upserted: int = Field(default=0, ge=0)
    cards_pruned: int = Field(default=0, ge=0)
    errors: int = Field(default=0, ge=0)
