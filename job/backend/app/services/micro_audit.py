"""Problem-First Micro-Audit Hook Generator inspecting startup sites, changelogs, and repos."""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urljoin

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core.config import Settings
from app.core.logging import get_logger
from app.domain.crawler import ExtractedDocument, InvalidSourceURLError, normalize_source_url
from app.domain.drafting import MicroAuditHook, contains_slop_phrase, sanitize_plain_body
from app.memory.crawlers import CrawlerError, CrawlerRouter
from app.memory.distiller import OpenAICompatibleJSONClient, StructuredJSONClient

logger = get_logger(__name__)

_MAX_HOOK_CONTEXT_CHARS = 8_000

_MICRO_AUDIT_SYSTEM_PROMPT = """You are a sharp technical/growth researcher extracting ONE \
concrete, verifiable "problem-first" micro-audit observation for the opening line of a cold email.

Strict Rules:
1. NEVER write generic fluff like "congrats on your launch", "hope you're well", or \
"loved seeing your funding announcement".
2. Base your observation STRICTLY on concrete facts in the crawled homepage, changelog, docs, \
GitHub repo, or startup summary provided (e.g., an API latency pattern, SDK setup friction, \
recent release, architecture choice, or onboarding step).
3. Keep `observation` under 180 characters and `hook_sentence` under 240 characters (1 crisp \
plain-text sentence with zero HTML or Markdown).
4. Return ONLY valid JSON matching:
   {{
     "source_url": "<URL where this fact was observed>",
     "observation": "<short noun-phrase observation>",
     "hook_sentence": "<1 concrete opening sentence for the email>",
     "evidence_excerpt": "<brief quote/fact from the source>"
   }}"""


class _MicroAuditLLMResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_url: str = Field(min_length=1, max_length=500)
    observation: str = Field(min_length=5, max_length=320)
    hook_sentence: str = Field(min_length=5, max_length=400)
    evidence_excerpt: str = Field(default="", max_length=600)


def _strip_code_fences(raw: str) -> str:
    cleaned = raw.strip()
    match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", cleaned, flags=re.DOTALL | re.IGNORECASE)
    if match:
        return match.group(1).strip()
    return cleaned


class MicroAuditService:
    """Fetches startup homepage/changelog/GitHub to extract a verifiable problem-first hook."""

    def __init__(
        self,
        *,
        crawler: CrawlerRouter | None = None,
        llm_client: StructuredJSONClient | None = None,
        max_pages: int = 3,
    ) -> None:
        self._crawler = crawler
        self._llm = llm_client
        self._max_pages = max(1, min(max_pages, 5))

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        crawler: CrawlerRouter | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> MicroAuditService:
        """Build MicroAuditService using the budget router_model tier and CrawlerRouter."""
        api_key = settings.openai_api_key.get_secret_value() if settings.openai_api_key else None
        llm_client: StructuredJSONClient | None = None
        if api_key and api_key.strip():
            llm_client = OpenAICompatibleJSONClient(
                api_key=api_key,
                model=settings.router_model,
                base_url=settings.openai_base_url,
                http_client=http_client,
                timeout_seconds=settings.micro_audit_timeout_seconds,
            )
        return cls(
            crawler=crawler or CrawlerRouter.from_settings(settings, http_client=http_client),
            llm_client=llm_client,
            max_pages=settings.micro_audit_max_pages,
        )

    def _collect_candidate_urls(
        self,
        *,
        website_url: str,
        signal_url: str | None = None,
        raw_metadata: dict[str, Any] | None = None,
    ) -> list[str]:
        candidates: list[str] = []
        seen: set[str] = set()

        def _add(raw_url: str | None) -> None:
            if not raw_url or not raw_url.strip():
                return
            try:
                norm = normalize_source_url(raw_url)
            except InvalidSourceURLError:
                return
            if norm not in seen:
                seen.add(norm)
                candidates.append(norm)

        _add(website_url)
        meta = raw_metadata if isinstance(raw_metadata, dict) else {}
        for key in ("changelog_url", "docs_url", "github_url"):
            val = meta.get(key)
            if isinstance(val, str):
                _add(val)

        if signal_url and "github.com" in signal_url.lower():
            _add(signal_url)

        # Also try /changelog on the startup's primary origin if room remains.
        if candidates:
            base = website_url.rstrip("/") + "/"
            _add(urljoin(base, "changelog"))

        return candidates[: self._max_pages]

    async def _fetch_documents(self, urls: list[str]) -> list[ExtractedDocument]:
        if self._crawler is None or not urls:
            return []

        docs: list[ExtractedDocument] = []
        for url in urls:
            try:
                _extractor_name, extracted = await self._crawler.extract(url)
                for doc in extracted:
                    if doc.markdown_content.strip():
                        docs.append(doc)
                        if len(docs) >= self._max_pages:
                            return docs
            except (CrawlerError, InvalidSourceURLError, Exception) as exc:
                logger.debug(
                    "micro_audit_crawl_skipped",
                    url=url,
                    error_type=type(exc).__name__,
                )
        return docs

    @staticmethod
    def _extract_concrete_line(markdown: str) -> str:
        for raw_line in markdown.splitlines():
            line = sanitize_plain_body(raw_line).lstrip("#-*• ").strip()
            if len(line) < 24 or len(line) > 220:
                continue
            lowered = line.lower()
            if lowered.startswith(("cookie", "privacy", "terms", "sign in", "log in", "copyright")):
                continue
            if contains_slop_phrase(line):
                continue
            return line
        return ""

    def _deterministic_hook(
        self,
        *,
        company_name: str,
        website_url: str,
        description: str | None,
        funding_summary: str | None,
        docs: list[ExtractedDocument],
    ) -> MicroAuditHook:
        for doc in docs:
            excerpt = self._extract_concrete_line(doc.markdown_content)
            if excerpt:
                trimmed = excerpt[:175].rstrip(".")
                return MicroAuditHook(
                    company_name=company_name,
                    source_url=doc.source_url,
                    observation=trimmed,
                    hook_sentence=(
                        f"Looking through {company_name}'s page ({doc.source_url}), "
                        f"I noticed: {trimmed}."
                    ),
                    evidence_excerpt=excerpt[:260],
                    is_fallback=False,
                )

        fact = sanitize_plain_body(description or funding_summary or "").strip()
        if fact:
            snippet = fact.split(".")[0][:170].strip()
            return MicroAuditHook(
                company_name=company_name,
                source_url=website_url,
                observation=snippet,
                hook_sentence=f"Saw how {company_name} is tackling {snippet}.",
                evidence_excerpt=fact[:260],
                is_fallback=True,
            )

        return MicroAuditHook(
            company_name=company_name,
            source_url=website_url,
            observation=f"{company_name}'s product surface at {website_url}",
            hook_sentence=f"Took a close look at {company_name}'s product at {website_url}.",
            evidence_excerpt="",
            is_fallback=True,
        )

    async def generate_hook(
        self,
        *,
        company_name: str,
        website_url: str,
        description: str | None = None,
        funding_summary: str | None = None,
        signal_url: str | None = None,
        raw_metadata: dict[str, Any] | None = None,
    ) -> MicroAuditHook:
        """Inspect target startup links and produce one concrete, zero-slop opening hook."""
        urls = self._collect_candidate_urls(
            website_url=website_url,
            signal_url=signal_url,
            raw_metadata=raw_metadata,
        )
        docs = await self._fetch_documents(urls)

        if self._llm is not None and (docs or description or funding_summary):
            context_sections = [
                f"Startup: {company_name}",
                f"Website: {website_url}",
            ]
            if description:
                context_sections.append(f"Summary: {description[:500]}")
            if funding_summary:
                context_sections.append(f"Signal/Funding: {funding_summary[:300]}")
            for idx, doc in enumerate(docs, start=1):
                context_sections.append(
                    f"--- Source {idx}: {doc.source_url} ({doc.source_kind.value}) ---\n"
                    + doc.markdown_content[: _MAX_HOOK_CONTEXT_CHARS // max(1, len(docs))]
                )

            try:
                raw_json = await self._llm.complete_json(
                    system_prompt=_MICRO_AUDIT_SYSTEM_PROMPT,
                    user_prompt="\n\n".join(context_sections),
                )
                parsed = _MicroAuditLLMResponse.model_validate(
                    json.loads(_strip_code_fences(raw_json))
                )
                clean_obs = sanitize_plain_body(parsed.observation)
                clean_hook = sanitize_plain_body(parsed.hook_sentence)
                if (
                    clean_obs
                    and clean_hook
                    and not contains_slop_phrase(clean_hook)
                    and not contains_slop_phrase(clean_obs)
                ):
                    fallback_source = docs[0].source_url if docs else website_url
                    try:
                        resolved_source = normalize_source_url(parsed.source_url.strip())
                    except InvalidSourceURLError:
                        resolved_source = fallback_source
                    return MicroAuditHook(
                        company_name=company_name,
                        source_url=resolved_source,
                        observation=clean_obs[:320],
                        hook_sentence=clean_hook[:400],
                        evidence_excerpt=sanitize_plain_body(parsed.evidence_excerpt)[:600],
                        is_fallback=not bool(docs),
                    )
            except (ValueError, ValidationError, Exception) as exc:
                logger.warning(
                    "micro_audit_llm_fallback",
                    company=company_name,
                    error_type=type(exc).__name__,
                )

        return self._deterministic_hook(
            company_name=company_name,
            website_url=website_url,
            description=description,
            funding_summary=funding_summary,
            docs=docs,
        )
