"""Dual-mode link-driven query synthesis reading Layer 1 Profile + Layer 2 Proof Cards."""

from __future__ import annotations

import re

import httpx
from pydantic import ValidationError

from app.core.config import Settings
from app.core.logging import get_logger
from app.domain.discovery import SynthesizedQuery, SynthesizedQueryBatch
from app.domain.enums import WorkspaceMode
from app.domain.memory import ProofCardSchema, UserProfileSchema
from app.memory.distiller import OpenAICompatibleJSONClient, StructuredJSONClient

logger = get_logger(__name__)

_JOB_HUNT_SYSTEM_PROMPT = """You synthesize 3 to 5 narrow startup discovery search queries for a \
job candidate.

Rules:
1. NEVER output generic job-board queries like "software engineer jobs" or "backend developer".
2. Combine concrete technical achievements, stack, and domain keywords from the Proof Cards
   with startup discovery signals (seed-stage, Series A, YC batch, Product Hunt, funding).
3. Respect the candidate's target roles, preferred locations, and excluded industries/companies.
4. Generate between {min_queries} and {max_queries} distinct queries.
5. Return ONLY valid JSON matching:
   {{
     "queries": [
       {{
         "query": "<narrow startup discovery search query>",
         "rationale": "<which proof card or role this targets>",
         "target_signals": ["seed", "devtools"],
         "mode": "JOB_HUNT"
       }}
     ]
   }}"""

_PRODUCT_MARKETING_SYSTEM_PROMPT = """You synthesize 3 to 5 narrow B2B startup discovery queries \
for product marketing & outbound growth.

Rules:
1. Target startups showing fresh launch, funding, or growth/hiring intent triggers matching the
   user's product capabilities, case studies, and value proposition.
2. NEVER output generic directory queries. Focus on concrete buyer pain points and triggers
   (e.g., Product Hunt launch, YC batch, recent seed/Series A funding, hiring pain point).
3. Respect excluded industries and companies.
4. Generate between {min_queries} and {max_queries} distinct queries.
5. Return ONLY valid JSON matching:
   {{
     "queries": [
       {{
         "query": "<narrow startup trigger discovery query>",
         "rationale": "<which product capability or trigger this targets>",
         "target_signals": ["product_hunt", "series_a"],
         "mode": "PRODUCT_MARKETING"
       }}
     ]
   }}"""


def _strip_code_fences(raw_text: str) -> str:
    cleaned = raw_text.strip()
    match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", cleaned, flags=re.DOTALL | re.IGNORECASE)
    if match:
        return match.group(1).strip()
    return cleaned


class SynthesizedQueryGenerator:
    """Generates 3-5 narrow startup discovery queries from Layer 1 Profile + Layer 2 Proof Cards."""

    def __init__(
        self,
        llm_client: StructuredJSONClient | None = None,
        *,
        min_queries: int = 3,
        max_queries: int = 5,
    ) -> None:
        self._llm = llm_client
        self._min_queries = max(1, min(min_queries, 5))
        self._max_queries = max(self._min_queries, min(max_queries, 5))

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> SynthesizedQueryGenerator:
        """Build a SynthesizedQueryGenerator using configured OpenAI-compatible JSON client."""
        api_key = settings.openai_api_key.get_secret_value() if settings.openai_api_key else None
        client: StructuredJSONClient | None = None
        if api_key and api_key.strip():
            client = OpenAICompatibleJSONClient(
                api_key=api_key,
                model=settings.discovery_query_model,
                base_url=settings.openai_base_url,
                http_client=http_client,
            )
        return cls(llm_client=client)

    def _build_user_prompt(
        self,
        *,
        profile: UserProfileSchema,
        proof_cards: list[ProofCardSchema],
        mode: WorkspaceMode,
    ) -> str:
        lines = [
            f"Workspace Mode: {mode.value}",
            f"Target Roles / ICP: {', '.join(profile.target_roles) or 'Not specified'}",
            f"Preferred Locations: {', '.join(profile.preferred_locations) or 'Global / Remote'}",
            f"Excluded Companies: {', '.join(profile.excluded_companies) or 'None'}",
            f"Excluded Industries: {', '.join(profile.excluded_industries) or 'None'}",
        ]
        if profile.headline:
            lines.append(f"Headline: {profile.headline}")
        if profile.value_proposition:
            lines.append(f"Value Proposition: {profile.value_proposition}")
        if profile.resume_summary:
            lines.append(f"Summary: {profile.resume_summary[:600]}")

        lines.append("\nLayer 2 Proof Cards:")
        if not proof_cards:
            lines.append("- (No proof cards ingested yet; rely on headline/roles/value prop)")
        else:
            for idx, card in enumerate(proof_cards[:10], start=1):
                tag_str = ", ".join(card.tags[:6]) if card.tags else "general"
                lines.append(
                    f"{idx}. [{card.category.value}] {card.headline} "
                    f"| Details: {card.concrete_details[:240]} "
                    f"| Tags: {tag_str} | URL: {card.source_url}"
                )
        return "\n".join(lines)

    def _deterministic_fallback_queries(
        self,
        *,
        profile: UserProfileSchema,
        proof_cards: list[ProofCardSchema],
        mode: WorkspaceMode,
    ) -> list[SynthesizedQuery]:
        """Generate 3-5 narrow deterministic queries when LLM synthesis is unavailable."""
        location_suffix = (
            f" {profile.preferred_locations[0]}" if profile.preferred_locations else ""
        )
        candidates: list[SynthesizedQuery] = []

        if mode == WorkspaceMode.JOB_HUNT:
            role_hint = profile.target_roles[0] if profile.target_roles else "founding engineer"
            signal_templates = [
                ("seed-stage startups building", ["seed", "hiring"]),
                ("YC startups building", ["yc", "early_stage"]),
                ("Series A startups hiring for", ["series_a", "hiring"]),
                ("recently funded startups launching", ["funding", "launch"]),
                ("developer startups working on", ["product_launch"]),
            ]
            for idx, card in enumerate(proof_cards[: self._max_queries]):
                prefix, signals = signal_templates[idx % len(signal_templates)]
                topic_tags = " ".join(card.tags[:3]) if card.tags else card.headline[:60]
                query_text = (f"{prefix} {topic_tags} {role_hint}{location_suffix}").strip()
                candidates.append(
                    SynthesizedQuery(
                        query=query_text[:280],
                        rationale=f"Matched to proof card: {card.headline[:120]}",
                        target_signals=signals,
                        mode=mode,
                    )
                )

            all_tags: list[str] = []
            for card in proof_cards:
                for tag in card.tags:
                    if tag not in all_tags:
                        all_tags.append(tag)
            top_stack = " ".join(all_tags[:4]) or (profile.headline or "software infrastructure")
            padding_templates = [
                f"recently funded seed startups {top_stack} {role_hint}{location_suffix}",
                f"YC W25 S25 startups {top_stack} {role_hint}",
                f"fast growing Series A startups {top_stack}{location_suffix}",
                f"Product Hunt launched startups {top_stack} engineering team",
            ]
            for template in padding_templates:
                if len(candidates) >= self._min_queries:
                    break
                candidates.append(
                    SynthesizedQuery(
                        query=template.strip()[:280],
                        rationale="Synthesized from Layer 1 profile + Layer 2 skill tags",
                        target_signals=["seed", "yc"],
                        mode=mode,
                    )
                )
        else:
            value_prop = (
                profile.value_proposition
                or profile.headline
                or (proof_cards[0].headline if proof_cards else "B2B developer workflow")
            )
            icp = profile.target_roles[0] if profile.target_roles else "B2B SaaS founders"
            for idx, card in enumerate(proof_cards[: self._max_queries]):
                topic_tags = " ".join(card.tags[:3]) if card.tags else card.headline[:60]
                trigger = (
                    "Product Hunt launched startups"
                    if idx % 2 == 0
                    else "newly funded seed Series A startups"
                )
                query_text = f"{trigger} needing {topic_tags} for {icp}{location_suffix}"
                candidates.append(
                    SynthesizedQuery(
                        query=query_text.strip()[:280],
                        rationale=f"Outbound fit from proof card: {card.headline[:120]}",
                        target_signals=["launch", "funding"],
                        mode=mode,
                    )
                )
            padding_templates = [
                f"Product Hunt startups launching this month {value_prop[:80]}{location_suffix}",
                f"newly funded seed startups {icp} {value_prop[:80]}",
                f"YC startups hiring growth or marketing {value_prop[:80]}",
                f"Series A B2B SaaS startups scaling {icp}",
            ]
            for template in padding_templates:
                if len(candidates) >= self._min_queries:
                    break
                candidates.append(
                    SynthesizedQuery(
                        query=template.strip()[:280],
                        rationale="Synthesized outbound trigger query from Layer 1 value prop",
                        target_signals=["product_hunt", "funding"],
                        mode=mode,
                    )
                )

        deduped: list[SynthesizedQuery] = []
        seen_queries: set[str] = set()
        for item in candidates:
            key = item.query.strip().lower()
            if key and key not in seen_queries:
                seen_queries.add(key)
                deduped.append(item)
            if len(deduped) >= self._max_queries:
                break
        return deduped

    async def generate_queries(
        self,
        *,
        profile: UserProfileSchema,
        proof_cards: list[ProofCardSchema],
        mode: WorkspaceMode | None = None,
    ) -> list[SynthesizedQuery]:
        """Generate 3-5 narrow search queries tailored to the active WorkspaceMode."""
        effective_mode = mode or profile.workspace_mode
        results: list[SynthesizedQuery] = []

        if self._llm is not None:
            system_template = (
                _JOB_HUNT_SYSTEM_PROMPT
                if effective_mode == WorkspaceMode.JOB_HUNT
                else _PRODUCT_MARKETING_SYSTEM_PROMPT
            )
            system_prompt = system_template.format(
                min_queries=self._min_queries,
                max_queries=self._max_queries,
            )
            user_prompt = self._build_user_prompt(
                profile=profile,
                proof_cards=proof_cards,
                mode=effective_mode,
            )
            try:
                raw = await self._llm.complete_json(
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                )
                batch = SynthesizedQueryBatch.model_validate_json(_strip_code_fences(raw))
                seen: set[str] = set()
                for item in batch.queries:
                    key = item.query.strip().lower()
                    if key and key not in seen:
                        seen.add(key)
                        results.append(
                            SynthesizedQuery(
                                query=item.query.strip(),
                                rationale=item.rationale,
                                target_signals=item.target_signals,
                                mode=effective_mode,
                            )
                        )
                    if len(results) >= self._max_queries:
                        break
            except (ValidationError, Exception) as exc:
                logger.warning(
                    "synthesized_query_llm_fallback",
                    mode=effective_mode.value,
                    error_type=type(exc).__name__,
                )

        if len(results) < self._min_queries:
            fallback = self._deterministic_fallback_queries(
                profile=profile,
                proof_cards=proof_cards,
                mode=effective_mode,
            )
            seen_existing = {item.query.strip().lower() for item in results}
            for item in fallback:
                key = item.query.strip().lower()
                if key not in seen_existing:
                    seen_existing.add(key)
                    results.append(item)
                if len(results) >= self._max_queries:
                    break

        return results[: self._max_queries]
