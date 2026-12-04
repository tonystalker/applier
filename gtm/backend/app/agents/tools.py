"""Four tenant-isolated conversational agent tools powered strictly by RunnableConfig."""

from __future__ import annotations

import json
import re
from typing import Any, Protocol, runtime_checkable

import httpx
import langmem
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import StructuredTool
from langgraph.store.base import BaseStore
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.agents.context import extract_tenant_context
from app.agents.profile_manager import AsyncSessionProvider, ProfilePersistenceService
from app.core.config import Settings
from app.core.logging import get_logger
from app.db.repositories import ApplicationLedgerRepository, WorkspaceRepository
from app.domain.agent import ProfilePatch, format_overwrite_confirmation
from app.domain.crawler import InvalidSourceURLError
from app.domain.enums import EmailThreadStatus, RuleCategory, SeniorityLevel, WorkspaceMode
from app.memory.crawlers import CrawlerError
from app.memory.distiller import ProofDistillationError
from app.memory.pipeline import LinkIngestionPipeline
from app.memory.store import TenantMemoryStore, proof_points_namespace

logger = get_logger(__name__)


@runtime_checkable
class EmbeddingClient(Protocol):
    """Minimal async query embedding interface for optional pgvector search."""

    async def embed_query(self, text: str) -> list[float] | None:
        """Return a dense vector embedding for text, or None if unavailable."""


class OpenAICompatibleEmbeddingClient:
    """Async embeddings client over OpenAI-compatible `/embeddings` endpoint."""

    def __init__(
        self,
        *,
        api_key: str | None,
        model: str = "text-embedding-3-small",
        base_url: str = "https://api.openai.com/v1",
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 15.0,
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
    ) -> OpenAICompatibleEmbeddingClient:
        """Construct OpenAICompatibleEmbeddingClient from Settings."""
        api_key = settings.openai_api_key.get_secret_value() if settings.openai_api_key else None
        return cls(
            api_key=api_key,
            model=settings.embedding_model,
            base_url=settings.openai_base_url,
            http_client=http_client,
        )

    async def embed_query(self, text: str) -> list[float] | None:
        """Compute an embedding vector for query text, returning None if unconfigured."""
        if not self._api_key or not text.strip():
            return None

        endpoint = f"{self._base_url}/embeddings"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        payload = {"model": self._model, "input": text.strip()}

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
            if resp.status_code >= 400:
                logger.warning("query_embedding_api_error", status_code=resp.status_code)
                return None
            data = resp.json()
            vector = data["data"][0]["embedding"]
            if isinstance(vector, list) and vector:
                return [float(x) for x in vector]
        except Exception as exc:
            logger.warning("query_embedding_failed", error_type=type(exc).__name__)
        return None


# ---------------------------------------------------------------------------
# Strict LLM tool argument schemas (ZERO user_id or workspace_id fields)
# ---------------------------------------------------------------------------


class QueryApplicationsInput(BaseModel):
    """Arguments for querying Layer 3 historical applications & email threads."""

    model_config = ConfigDict(extra="forbid")

    company: str | None = Field(default=None, description="Optional company name substring filter.")
    status: EmailThreadStatus | None = Field(
        default=None,
        description=(
            "Optional thread status filter (ACTIVE, REPLIED, USER_HANDLING, "
            "OOO_PAUSED, BOUNCED, COMPLETED)."
        ),
    )
    days_back: int | None = Field(
        default=None,
        ge=1,
        le=3650,
        description="Optional lookback window in days.",
    )
    topic_query: str | None = Field(
        default=None,
        description="Optional semantic/topic query (e.g., 'YC developer tools', 'Go storage').",
    )
    limit: int = Field(default=20, ge=1, le=100)


class IngestUserLinkInput(BaseModel):
    """Arguments for crawling and distilling a user link into Layer 2 Proof Cards."""

    model_config = ConfigDict(extra="forbid")

    url: str = Field(
        min_length=1,
        description="HTTP/HTTPS URL (GitHub, portfolio, product site, docs, or LinkedIn).",
    )
    user_note: str | None = Field(
        default=None,
        description="Optional user context or focus note for distilling proof points.",
    )
    multi_page: bool = Field(
        default=False,
        description="Crawl subpages when supported (e.g., product docs or portfolios).",
    )


class UpdateProfileInput(BaseModel):
    """Arguments for overwriting Layer 1 canonical profile fields or writing_rules slots."""

    model_config = ConfigDict(extra="forbid")

    full_name: str | None = None
    headline: str | None = None
    workspace_mode: WorkspaceMode | None = None
    years_of_experience: float | None = Field(
        default=None,
        ge=0.0,
        le=60.0,
        description="Total years of professional experience (e.g., 1.5, 4.0).",
    )
    seniority_level: SeniorityLevel | None = Field(
        default=None,
        description="Seniority tier: intern, new_grad, early_career, mid, senior, or staff_plus.",
    )
    target_roles: list[str] | None = None
    preferred_locations: list[str] | None = None
    excluded_companies: list[str] | None = None
    excluded_industries: list[str] | None = None
    active_links: dict[str, str] | None = None
    resume_summary: str | None = None
    value_proposition: str | None = None
    sign_off: str | None = None
    daily_cap: int | None = Field(default=None, ge=1, le=30)
    timezone: str | None = None
    active_email_type_slug: str | None = None
    followup_auto_send: bool | None = Field(
        default=None,
        description=(
            "Whether due Day +3/+7/+12 follow-ups auto-queue (true) or request HITL (false)."
        ),
    )
    writing_rules: dict[RuleCategory, str] = Field(
        default_factory=dict,
        description=(
            "Categorized rule slots that overwrite prior rules in-place "
            "(tone, length, exclusions, cta_style, sign_off, attach_resume_pdf, daily_cap)."
        ),
    )
    delete_rule_categories: list[RuleCategory] = Field(
        default_factory=list,
        description="Rule categories to remove.",
    )
    delete_active_links: list[str] = Field(
        default_factory=list,
        description="Active link slot keys to remove (e.g. 'website', 'github_2').",
    )
    clear_fields: list[str] = Field(
        default_factory=list,
        description="Layer 1 profile field names to clear.",
    )


class SearchMemoryInput(BaseModel):
    """Arguments for inspecting or pruning Layer 2 Proof Cards."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(
        default="",
        description="Semantic or keyword query to search the user's Layer 2 Proof Cards.",
    )
    limit: int = Field(default=5, ge=1, le=50)
    prune_proof_id: str | None = Field(
        default=None,
        description="Optional proof_id to delete/prune from Layer 2 knowledge base.",
    )


def _lexical_card_score(query: str, card_dict: dict[str, Any]) -> float:
    cleaned = query.strip().lower()
    if not cleaned:
        return 1.0
    haystack = " ".join(
        [
            str(card_dict.get("headline") or ""),
            str(card_dict.get("concrete_details") or ""),
            str(card_dict.get("source_url") or ""),
            str(card_dict.get("category") or ""),
            " ".join(str(t) for t in (card_dict.get("tags") or [])),
        ]
    ).lower()
    if cleaned in haystack:
        return 1.0
    tokens = [tok for tok in re.findall(r"[a-z0-9]{2,}", cleaned)]
    if not tokens:
        return 0.0
    hits = sum(1 for tok in tokens if tok in haystack)
    return hits / len(tokens)


def build_agent_tools(
    *,
    raw_store: BaseStore,
    memory_store: TenantMemoryStore,
    session_provider: AsyncSessionProvider,
    persistence: ProfilePersistenceService,
    link_pipeline: LinkIngestionPipeline | None = None,
    embedding_client: EmbeddingClient | None = None,
) -> list[StructuredTool]:
    """Build the 4 tenant-isolated LangGraph agent tools bound strictly to RunnableConfig."""

    langmem_search = langmem.create_search_memory_tool(
        namespace=("users", "{user_id}", "proof_points"),
        store=raw_store,
        response_format="content_and_artifact",
        name="langmem_proof_search",
    )

    async def query_applications_fn(
        company: str | None = None,
        status: EmailThreadStatus | None = None,
        days_back: int | None = None,
        topic_query: str | None = None,
        limit: int = 20,
        *,
        config: RunnableConfig,
    ) -> str:
        ctx = extract_tenant_context(config)
        topic_embedding: list[float] | None = None
        if topic_query and topic_query.strip() and embedding_client is not None:
            topic_embedding = await embedding_client.embed_query(topic_query)

        async with session_provider.acquire() as session:
            # Verify workspace ownership before querying ledger rows.
            await WorkspaceRepository(session).get_workspace(ctx.user_id, ctx.workspace_id)
            ledger = ApplicationLedgerRepository(session)
            records = await ledger.query_applications_detailed(
                user_id=ctx.user_id,
                workspace_id=ctx.workspace_id,
                company=company,
                status=status,
                days_back=days_back,
                topic_query=topic_query,
                topic_embedding=topic_embedding,
                limit=limit,
            )

        return json.dumps(
            {
                "count": len(records),
                "applications": [record.model_dump(mode="json") for record in records],
            }
        )

    async def ingest_user_link_fn(
        url: str,
        user_note: str | None = None,
        multi_page: bool = False,
        *,
        config: RunnableConfig,
    ) -> str:
        ctx = extract_tenant_context(config)
        async with session_provider.acquire() as session:
            await WorkspaceRepository(session).get_workspace(ctx.user_id, ctx.workspace_id)

        if link_pipeline is None:
            return json.dumps(
                {
                    "status": "unavailable",
                    "error": "Link ingestion pipeline is not configured.",
                }
            )

        try:
            result = await link_pipeline.ingest_url(
                user_id=str(ctx.user_id),
                url=url,
                user_note=user_note,
                multi_page=multi_page,
            )
        except (InvalidSourceURLError, CrawlerError, ProofDistillationError) as exc:
            logger.warning(
                "agent_link_ingestion_failed",
                user_id=str(ctx.user_id),
                url=url,
                error_type=type(exc).__name__,
            )
            return json.dumps(
                {
                    "status": "error",
                    "url": url,
                    "error": str(exc),
                }
            )

        await persistence.register_active_link(ctx, url=result.normalized_url)
        return json.dumps(
            {
                "status": "ingested",
                "normalized_url": result.normalized_url,
                "extractor_used": result.extractor_used,
                "documents_extracted": result.documents_extracted,
                "cards_upserted": len(result.cards_upserted),
                "cards_pruned": result.cards_pruned,
                "proof_cards": [
                    {
                        "proof_id": card.proof_id,
                        "category": card.category.value,
                        "headline": card.headline,
                        "source_url": card.source_url,
                        "tags": card.tags,
                    }
                    for card in result.cards_upserted
                ],
            }
        )

    async def update_profile_tool_fn(
        full_name: str | None = None,
        headline: str | None = None,
        workspace_mode: WorkspaceMode | None = None,
        years_of_experience: float | None = None,
        seniority_level: SeniorityLevel | None = None,
        target_roles: list[str] | None = None,
        preferred_locations: list[str] | None = None,
        excluded_companies: list[str] | None = None,
        excluded_industries: list[str] | None = None,
        active_links: dict[str, str] | None = None,
        resume_summary: str | None = None,
        value_proposition: str | None = None,
        sign_off: str | None = None,
        daily_cap: int | None = None,
        timezone: str | None = None,
        active_email_type_slug: str | None = None,
        followup_auto_send: bool | None = None,
        writing_rules: dict[RuleCategory, str] | None = None,
        delete_rule_categories: list[RuleCategory] | None = None,
        delete_active_links: list[str] | None = None,
        clear_fields: list[str] | None = None,
        *,
        config: RunnableConfig,
    ) -> str:
        ctx = extract_tenant_context(config)
        try:
            patch = ProfilePatch(
                full_name=full_name,
                headline=headline,
                workspace_mode=workspace_mode,
                years_of_experience=years_of_experience,
                seniority_level=seniority_level,
                target_roles=target_roles,
                preferred_locations=preferred_locations,
                excluded_companies=excluded_companies,
                excluded_industries=excluded_industries,
                active_links=active_links,
                resume_summary=resume_summary,
                value_proposition=value_proposition,
                sign_off=sign_off,
                daily_cap=daily_cap,
                timezone=timezone,
                active_email_type_slug=active_email_type_slug,
                followup_auto_send=followup_auto_send,
                writing_rules=writing_rules or {},
                delete_rule_categories=delete_rule_categories or [],
                delete_active_links=delete_active_links or [],
                clear_fields=clear_fields or [],
            )
            updated_profile, echoes, onboarding = await persistence.apply_patch(ctx, patch)
        except (ValidationError, ValueError) as exc:
            return json.dumps(
                {
                    "status": "error",
                    "error": str(exc),
                    "confirmation_echoes": [],
                }
            )
        return json.dumps(
            {
                "status": "updated",
                "confirmation_echoes": [echo.confirmation_line for echo in echoes],
                "onboarding": onboarding.model_dump(mode="json"),
                "profile_summary": {
                    "workspace_mode": updated_profile.workspace_mode.value,
                    "years_of_experience": updated_profile.years_of_experience,
                    "seniority_level": (
                        updated_profile.seniority_level.value
                        if updated_profile.seniority_level
                        else None
                    ),
                    "target_roles": updated_profile.target_roles,
                    "preferred_locations": updated_profile.preferred_locations,
                    "sign_off": updated_profile.sign_off,
                    "daily_cap": updated_profile.daily_cap,
                    "followup_auto_send": updated_profile.followup_auto_send,
                    "writing_rules": {k.value: v for k, v in updated_profile.writing_rules.items()},
                },
            }
        )

    async def search_memory_tool_fn(
        query: str = "",
        limit: int = 5,
        prune_proof_id: str | None = None,
        *,
        config: RunnableConfig,
    ) -> str:
        ctx = extract_tenant_context(config)
        async with session_provider.acquire() as session:
            await WorkspaceRepository(session).get_workspace(ctx.user_id, ctx.workspace_id)

        user_id_str = str(ctx.user_id)
        if prune_proof_id and prune_proof_id.strip():
            pid = prune_proof_id.strip()
            existing_item = await raw_store.aget(proof_points_namespace(user_id_str), pid)
            prev_headline: str | None = None
            if existing_item is not None and isinstance(existing_item.value, dict):
                prev_headline = str(existing_item.value.get("headline") or pid)
            deleted = await memory_store.delete_proof_card(user_id=user_id_str, proof_id=pid)
            if not deleted:
                return json.dumps(
                    {
                        "status": "not_found",
                        "proof_id": pid,
                        "confirmation_echoes": [],
                    }
                )
            echo = format_overwrite_confirmation(
                f"proof_card {pid}",
                previous_value=prev_headline,
                new_value=None,
                deleted=True,
            )
            return json.dumps(
                {
                    "status": "pruned",
                    "proof_id": pid,
                    "confirmation_echoes": [echo.confirmation_line],
                }
            )

        # Delegate search to LangMem's search memory tool strictly scoped via RunnableConfig.
        # Fetch up to 100 items when query is non-empty so non-indexed stores still rank properly.
        fetch_limit = max(limit, 100) if query.strip() else limit
        langmem_config: RunnableConfig = {"configurable": {"user_id": user_id_str}}
        search_msg = await langmem_search.ainvoke(
            {
                "name": langmem_search.name,
                "args": {
                    "query": query.strip() or "proof card project metric",
                    "limit": fetch_limit,
                },
                "id": "langmem_search",
                "type": "tool_call",
            },
            config=langmem_config,
        )
        raw_items = getattr(search_msg, "artifact", None)
        items = list(raw_items or [])
        has_vector_scores = any(getattr(item, "score", None) is not None for item in items)

        results: list[dict[str, Any]] = []
        if has_vector_scores or not query.strip():
            for item in items[:limit]:
                val = dict(item.value) if isinstance(item.value, dict) else {"raw": item.value}
                results.append(
                    {
                        "proof_id": item.key,
                        "score": getattr(item, "score", None),
                        **val,
                    }
                )
        else:
            candidate_dicts: list[tuple[str, dict[str, Any]]] = []
            if len(items) >= fetch_limit:
                all_cards = await memory_store.list_all_proof_cards(user_id=user_id_str)
                candidate_dicts = [
                    (card.proof_id, card.model_dump(mode="json")) for card in all_cards
                ]
            else:
                for item in items:
                    val = dict(item.value) if isinstance(item.value, dict) else {"raw": item.value}
                    candidate_dicts.append((item.key, val))

            scored_items: list[tuple[float, dict[str, Any]]] = []
            for key, val in candidate_dicts:
                score = _lexical_card_score(query, val)
                if score > 0.0:
                    scored_items.append(
                        (
                            score,
                            {
                                "proof_id": key,
                                "score": round(score, 4),
                                **val,
                            },
                        )
                    )
            scored_items.sort(key=lambda pair: pair[0], reverse=True)
            results = [pair[1] for pair in scored_items[:limit]]

        return json.dumps({"count": len(results), "proof_cards": results})

    return [
        StructuredTool.from_function(
            coroutine=query_applications_fn,
            name="query_applications",
            description=(
                "Query the user's Layer 3 historical applications and email threads using "
                "deterministic SQL filters (company, status, days_back) and optional semantic "
                "topic search."
            ),
            args_schema=QueryApplicationsInput,
        ),
        StructuredTool.from_function(
            coroutine=ingest_user_link_fn,
            name="ingest_user_link",
            description=(
                "Crawl a user-supplied URL (GitHub, portfolio, product site, docs, LinkedIn), "
                "distill atomic Layer 2 Proof Cards, and register the link in active_links."
            ),
            args_schema=IngestUserLinkInput,
        ),
        StructuredTool.from_function(
            coroutine=update_profile_tool_fn,
            name="update_profile_tool",
            description=(
                "Overwrite Layer 1 user profile fields or writing_rules slots in-place "
                "(Rules That Replace). Always returns 1-line confirmation echoes."
            ),
            args_schema=UpdateProfileInput,
        ),
        StructuredTool.from_function(
            coroutine=search_memory_tool_fn,
            name="search_memory_tool",
            description=(
                "Search Layer 2 Proof Cards to inspect stored projects/metrics, or prune an "
                "outdated proof card by passing prune_proof_id."
            ),
            args_schema=SearchMemoryInput,
        ),
    ]
