"""LLM structured Proof-Card distiller converting crawled Markdown into atomic Proof Cards."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Protocol, runtime_checkable
from urllib.parse import urlparse

import httpx
from pydantic import ValidationError

from app.core.config import Settings
from app.core.logging import get_logger
from app.domain.crawler import (
    DistilledProofBatch,
    ExtractedDocument,
    InvalidSourceURLError,
    normalize_source_url,
    parse_github_url,
)
from app.domain.memory import ProofCardSchema, deterministic_proof_id

logger = get_logger(__name__)

_DEFAULT_MAX_DISTILL_INPUT_CHARS = 16_000

_SYSTEM_PROMPT = """You extract atomic, verifiable Proof Cards for personalized cold outreach.

Rules:
1. Extract 1 to {max_cards} atomic Proof Cards from the source content.
2. Each card MUST represent ONE distinct project, engineering achievement, metric, case study,
   product capability, or publication grounded strictly in the provided text.
3. Never invent numbers, benchmarks, employers, customers, or URLs not present in the source.
4. Keep `headline` concise (under 140 chars) and concrete.
5. Put specific stack, architecture, metrics, and outcomes in `concrete_details`.
6. Provide 2-8 lowercase technical/domain keywords in `tags`.
7. Allowed `category` values:
   "project", "experience", "metric", "case_study", "product_capability", "publication".
8. Return ONLY a valid JSON object matching:
   {{
     "cards": [
       {{
         "source_url": "<canonical URL from source>",
         "category": "<allowed category>",
         "headline": "<concise achievement>",
         "concrete_details": "<verifiable technical/metric details>",
         "tags": ["tag1", "tag2"]
       }}
     ]
   }}"""


class ProofDistillationError(RuntimeError):
    """Raised when crawled content cannot be distilled into valid Proof Cards."""


@runtime_checkable
class StructuredJSONClient(Protocol):
    """Minimal async JSON completion interface for LLM providers."""

    async def complete_json(self, *, system_prompt: str, user_prompt: str) -> str:
        """Return a JSON string response for the given system and user prompts."""


@runtime_checkable
class ProofCardDistiller(Protocol):
    """Distills an ExtractedDocument into validated atomic ProofCardSchema records."""

    async def distill(
        self,
        document: ExtractedDocument,
        *,
        user_note: str | None = None,
        max_cards: int = 5,
    ) -> list[ProofCardSchema]:
        """Distill a single ExtractedDocument into deduplicated ProofCardSchema objects."""


class OpenAICompatibleJSONClient:
    """Lightweight async JSON completion client over OpenAI-compatible `/chat/completions`."""

    def __init__(
        self,
        *,
        api_key: str | None,
        model: str = "gpt-4o-mini",
        base_url: str = "https://api.openai.com/v1",
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 30.0,
    ) -> None:
        self._api_key = (api_key or "").strip() or None
        self._model = model
        self._base_url = base_url.rstrip("/")
        self._http_client = http_client
        self._timeout_seconds = timeout_seconds

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> OpenAICompatibleJSONClient:
        """Build OpenAICompatibleJSONClient from application Settings."""
        api_key = settings.openai_api_key.get_secret_value() if settings.openai_api_key else None
        return cls(
            api_key=api_key,
            model=settings.proof_distiller_model,
            base_url=settings.openai_base_url,
            http_client=http_client,
        )

    async def complete_json(self, *, system_prompt: str, user_prompt: str) -> str:
        """Invoke `/chat/completions` requesting strict JSON object output."""
        if not self._api_key:
            raise ProofDistillationError(
                "OPENAI_API_KEY is not configured for Proof Card distillation."
            )

        endpoint = f"{self._base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        body = {
            "model": self._model,
            "temperature": 0.1,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }

        async def _send(client: httpx.AsyncClient) -> httpx.Response:
            return await client.post(
                endpoint,
                headers=headers,
                json=body,
                timeout=self._timeout_seconds,
            )

        try:
            if self._http_client is not None:
                response = await _send(self._http_client)
            else:
                async with httpx.AsyncClient() as client:
                    response = await _send(client)
        except httpx.HTTPError as exc:
            logger.warning("proof_distiller_http_error", error_type=type(exc).__name__)
            raise ProofDistillationError(f"LLM distiller HTTP error: {type(exc).__name__}") from exc

        if response.status_code >= 400:
            logger.warning("proof_distiller_api_error", status_code=response.status_code)
            raise ProofDistillationError(f"LLM distiller returned HTTP {response.status_code}.")

        try:
            payload = response.json()
            choices = payload.get("choices") or []
            raw_content = choices[0]["message"].get("content")
            if not isinstance(raw_content, str):
                raise ProofDistillationError(
                    "LLM distiller returned non-string completion content."
                )
            content = raw_content.strip()
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
            raise ProofDistillationError(
                "LLM distiller returned malformed completion payload."
            ) from exc

        if not content:
            raise ProofDistillationError("LLM distiller returned empty completion content.")
        return content


def _strip_markdown_fences(raw_text: str) -> str:
    """Remove optional ```json ... ``` wrappers from model JSON responses."""
    cleaned = raw_text.strip()
    match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", cleaned, flags=re.DOTALL | re.IGNORECASE)
    if match:
        return match.group(1).strip()
    return cleaned


class LLMProofCardDistiller:
    """Distills crawled Markdown into validated, deduplicated `ProofCardSchema` objects."""

    def __init__(
        self,
        llm_client: StructuredJSONClient,
        *,
        max_input_chars: int = _DEFAULT_MAX_DISTILL_INPUT_CHARS,
    ) -> None:
        self._llm = llm_client
        self._max_input_chars = max_input_chars

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> LLMProofCardDistiller:
        """Create an LLMProofCardDistiller backed by OpenAICompatibleJSONClient."""
        client = OpenAICompatibleJSONClient.from_settings(settings, http_client=http_client)
        return cls(client)

    @staticmethod
    def _resolve_card_source_url(draft_url: str | None, fallback_url: str) -> str:
        canonical_fallback = normalize_source_url(fallback_url)
        if not draft_url or not draft_url.strip():
            return canonical_fallback
        try:
            candidate = normalize_source_url(draft_url)
        except InvalidSourceURLError:
            return canonical_fallback

        fallback_host = (urlparse(canonical_fallback).hostname or "").lower().removeprefix("www.")
        candidate_host = (urlparse(candidate).hostname or "").lower().removeprefix("www.")
        if candidate_host != fallback_host:
            return canonical_fallback

        fallback_gh = parse_github_url(canonical_fallback)
        if fallback_gh is not None and not fallback_gh.is_profile:
            candidate_gh = parse_github_url(candidate)
            if (
                candidate_gh is None
                or candidate_gh.owner.lower() != fallback_gh.owner.lower()
                or (candidate_gh.repo or "").lower() != (fallback_gh.repo or "").lower()
            ):
                return canonical_fallback
        return candidate

    async def distill(
        self,
        document: ExtractedDocument,
        *,
        user_note: str | None = None,
        max_cards: int = 5,
    ) -> list[ProofCardSchema]:
        """Distill an ExtractedDocument into atomic ProofCardSchema records."""
        bounded_max = max(1, min(max_cards, 12))
        system_prompt = _SYSTEM_PROMPT.format(max_cards=bounded_max)

        user_parts = [
            f"Source URL: {document.source_url}",
            f"Source Kind: {document.source_kind.value}",
        ]
        if document.title:
            user_parts.append(f"Title: {document.title}")
        if user_note and user_note.strip():
            user_parts.append(f"User Context Note: {user_note.strip()}")
        user_parts.append(
            "Extracted Content:\n" + document.markdown_content[: self._max_input_chars]
        )

        raw_json = await self._llm.complete_json(
            system_prompt=system_prompt,
            user_prompt="\n\n".join(user_parts),
        )
        cleaned_json = _strip_markdown_fences(raw_json)

        try:
            batch = DistilledProofBatch.model_validate_json(cleaned_json)
        except ValidationError as exc:
            raise ProofDistillationError(
                f"LLM output failed ProofCard schema validation: {exc}"
            ) from exc

        now = datetime.now(UTC)
        seen_ids: set[str] = set()
        cards: list[ProofCardSchema] = []

        for draft in batch.cards[:bounded_max]:
            resolved_url = self._resolve_card_source_url(draft.source_url, document.source_url)
            proof_id = deterministic_proof_id(resolved_url, draft.headline)
            if proof_id in seen_ids:
                continue
            seen_ids.add(proof_id)

            cards.append(
                ProofCardSchema(
                    proof_id=proof_id,
                    source_url=resolved_url,
                    category=draft.category,
                    headline=draft.headline,
                    concrete_details=draft.concrete_details,
                    tags=draft.tags,
                    last_crawled_at=now,
                )
            )

        return cards
