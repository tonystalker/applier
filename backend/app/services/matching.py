"""Cosine startup ranker, hard-exclusion filter, 14-day anti-saturation & 7-day retry engine."""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from datetime import UTC, datetime, timedelta

import httpx
from pydantic import BaseModel, ConfigDict

from app.agents.profile_manager import AsyncSessionProvider
from app.agents.tools import EmbeddingClient, OpenAICompatibleEmbeddingClient
from app.core.config import Settings
from app.core.logging import get_logger
from app.db.models import SharedContact, SharedStartup
from app.db.repositories import (
    ApplicationLedgerRepository,
    SharedStartupRepository,
    UserRuleRepository,
    WorkspaceRepository,
)
from app.domain.discovery import (
    MorningDropUserSummary,
    RankedStartupMatch,
    cosine_similarity,
    evaluate_candidate_eligibility,
    lexical_similarity,
    local_day_start_utc,
    matches_hard_exclusions,
    resolve_zoneinfo,
)
from app.domain.enums import EmployeeBand, LeadStatus, RuleCategory, WorkspaceMode
from app.domain.memory import ProofCardSchema, UserProfileSchema
from app.memory.distiller import OpenAICompatibleJSONClient, StructuredJSONClient
from app.memory.store import TenantMemoryStore
from app.services.contact_waterfall import ContactWaterfallService
from app.services.discovery_connectors import SharedDiscoveryService
from app.services.query_generator import SynthesizedQueryGenerator

logger = get_logger(__name__)

_FIT_CHECK_SYSTEM_PROMPT = """You evaluate two-sided fit between a candidate \
(or B2B product) and a startup.
Return ONLY valid JSON matching:
{
  "eligible": true,
  "reason": "<concise 1-sentence reason>"
}
Reject (`eligible=false`) if there is a clear seniority/experience mismatch \
(e.g., early-career candidate vs Senior/Staff/5+ yrs role), location mismatch, \
or obvious role mismatch."""


class TwoSidedFitDecision(BaseModel):
    """Lightweight LLM two-sided eligibility and fit verdict."""

    model_config = ConfigDict(extra="forbid")

    eligible: bool
    reason: str = ""


def _strip_code_fences(raw: str) -> str:
    cleaned = raw.strip()
    match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", cleaned, flags=re.DOTALL | re.IGNORECASE)
    if match:
        return match.group(1).strip()
    return cleaned


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _startup_composite_text(startup: SharedStartup) -> str:
    industry = (
        str(startup.raw_metadata.get("industry") or "")
        if isinstance(startup.raw_metadata, dict)
        else ""
    )
    location = (
        str(startup.raw_metadata.get("location") or "")
        if isinstance(startup.raw_metadata, dict)
        else ""
    )
    parts = [
        startup.company_name,
        startup.domain,
        startup.description or "",
        startup.funding_summary or "",
        startup.funding_stage or "",
        industry,
        location,
        " ".join(startup.target_roles or []),
        startup.required_seniority or "",
    ]
    return " | ".join(p.strip() for p in parts if p and p.strip())


def _proof_card_text(card: ProofCardSchema) -> str:
    return f"{card.headline}. {card.concrete_details}. Tags: {', '.join(card.tags)}"


class StartupMatchingService:
    """Matches shared startups against user Layer 2 Proof Cards with anti-saturation caps."""

    def __init__(
        self,
        *,
        session_provider: AsyncSessionProvider,
        memory_store: TenantMemoryStore,
        contact_waterfall: ContactWaterfallService,
        embedding_client: EmbeddingClient | None = None,
        query_generator: SynthesizedQueryGenerator | None = None,
        discovery_service: SharedDiscoveryService | None = None,
        fit_checker_llm: StructuredJSONClient | None = None,
        saturation_cap: int = 3,
        saturation_window_days: int = 14,
        contact_retry_days: int = 7,
        min_similarity_score: float = 0.0,
    ) -> None:
        self._session_provider = session_provider
        self._memory = memory_store
        self._waterfall = contact_waterfall
        self._embedding_client = embedding_client
        self._query_generator = query_generator
        self._discovery_service = discovery_service
        self._fit_checker_llm = fit_checker_llm
        self._saturation_cap = saturation_cap
        self._saturation_window_days = saturation_window_days
        self._contact_retry_days = contact_retry_days
        self._min_similarity_score = max(0.0, min(1.0, float(min_similarity_score)))

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        session_provider: AsyncSessionProvider,
        memory_store: TenantMemoryStore,
        contact_waterfall: ContactWaterfallService | None = None,
        discovery_service: SharedDiscoveryService | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> StartupMatchingService:
        """Build StartupMatchingService configured from application Settings."""
        fit_checker_llm: StructuredJSONClient | None = None
        api_key = settings.openai_api_key.get_secret_value() if settings.openai_api_key else None
        if settings.matching_llm_fit_check_enabled and api_key and api_key.strip():
            fit_checker_llm = OpenAICompatibleJSONClient(
                api_key=api_key,
                model=settings.router_model,
                base_url=settings.openai_base_url,
                http_client=http_client,
                timeout_seconds=15.0,
            )
        return cls(
            session_provider=session_provider,
            memory_store=memory_store,
            contact_waterfall=contact_waterfall or ContactWaterfallService.from_settings(settings),
            embedding_client=OpenAICompatibleEmbeddingClient.from_settings(
                settings, http_client=http_client
            ),
            query_generator=SynthesizedQueryGenerator.from_settings(
                settings, http_client=http_client
            ),
            discovery_service=discovery_service,
            fit_checker_llm=fit_checker_llm,
            saturation_cap=settings.founder_saturation_cap,
            saturation_window_days=settings.founder_saturation_window_days,
            contact_retry_days=settings.contact_retry_days,
            min_similarity_score=settings.matching_min_similarity_score,
        )

    async def _embed_proof_cards(
        self,
        proof_cards: list[ProofCardSchema],
    ) -> list[tuple[ProofCardSchema, list[float]]]:
        if self._embedding_client is None or not proof_cards:
            return []
        top_cards = proof_cards[:8]
        sem = asyncio.Semaphore(4)

        async def _embed_one(card: ProofCardSchema) -> tuple[ProofCardSchema, list[float] | None]:
            async with sem:
                assert self._embedding_client is not None
                vec = await self._embedding_client.embed_query(_proof_card_text(card))
                return card, vec

        pairs = await asyncio.gather(*(_embed_one(card) for card in top_cards))
        return [(card, vec) for card, vec in pairs if vec]

    def _score_startup(
        self,
        *,
        startup: SharedStartup,
        profile: UserProfileSchema,
        proof_cards: list[ProofCardSchema],
        proof_embeddings: list[tuple[ProofCardSchema, list[float]]],
    ) -> tuple[float, str]:
        startup_vec = (
            [float(x) for x in startup.summary_embedding]
            if startup.summary_embedding is not None
            else None
        )
        best_card: ProofCardSchema | None = None
        best_score = 0.0

        if startup_vec is not None and proof_embeddings:
            for card, card_vec in proof_embeddings:
                sim = cosine_similarity(card_vec, startup_vec)
                if sim > best_score:
                    best_score = sim
                    best_card = card
        else:
            startup_text = _startup_composite_text(startup)
            for card in proof_cards:
                terms = [card.headline, *card.tags, card.concrete_details[:160]]
                sim = lexical_similarity(terms, startup_text)
                if sim > best_score:
                    best_score = sim
                    best_card = card

            if best_card is None:
                profile_terms = [
                    *profile.target_roles,
                    profile.headline or "",
                    profile.value_proposition or "",
                ]
                best_score = lexical_similarity(profile_terms, startup_text)

        score = round(max(0.0, min(1.0, best_score)), 4)
        reasons: list[str] = []
        if best_card is not None:
            reasons.append(f"Proof fit: {best_card.headline[:80]}")
        elif profile.target_roles:
            reasons.append(f"Role fit: {profile.target_roles[0]}")
        if startup.funding_summary:
            reasons.append(startup.funding_summary[:80])
        elif startup.funding_stage:
            reasons.append(startup.funding_stage)
        elif startup.signal_source:
            reasons.append(f"Signal: {startup.signal_source}")

        match_reason = " | ".join(reasons) or f"Discovered startup {startup.company_name}"
        return score, match_reason[:500]

    @staticmethod
    def _is_startup_eligible(
        *,
        startup: SharedStartup,
        profile: UserProfileSchema,
        mode: WorkspaceMode,
    ) -> tuple[bool, str | None]:
        location = (
            str(startup.raw_metadata.get("location") or "")
            if isinstance(startup.raw_metadata, dict)
            else ""
        )
        return evaluate_candidate_eligibility(
            profile=profile,
            startup_required_seniority=startup.required_seniority,
            startup_min_years=startup.min_years_experience,
            startup_target_roles=list(startup.target_roles or []),
            startup_location=location or None,
            startup_remote_ok=startup.remote_ok,
            startup_description=startup.description,
            workspace_mode=mode,
        )

    async def _check_two_sided_fit(
        self,
        *,
        startup: SharedStartup,
        profile: UserProfileSchema,
        proof_cards: list[ProofCardSchema],
        mode: WorkspaceMode,
    ) -> tuple[bool, str | None]:
        if self._fit_checker_llm is None:
            return True, None

        location = (
            str(startup.raw_metadata.get("location") or "")
            if isinstance(startup.raw_metadata, dict)
            else ""
        )
        sen_label = profile.seniority_level.value if profile.seniority_level else "unspecified"
        proof_snippet = (
            proof_cards[0].headline if proof_cards else (profile.resume_summary or "")[:200]
        )
        req_sen_label = startup.required_seniority or "unspecified"
        user_prompt = "\n".join(
            [
                f"Workspace Mode: {mode.value}",
                f"Candidate Years: {profile.years_of_experience}",
                f"Candidate Seniority: {sen_label}",
                f"Target Roles: {', '.join(profile.target_roles) or '(unspecified)'}",
                f"Preferred Locations: {', '.join(profile.preferred_locations) or '(any)'}",
                f"Top Proof: {proof_snippet}",
                f"Startup: {startup.company_name} ({startup.domain})",
                f"Startup Description: {(startup.description or '')[:400]}",
                f"Startup Location: {location or 'unspecified'} | Remote OK: {startup.remote_ok}",
                (
                    f"Startup Required Seniority: {req_sen_label} | "
                    f"Min Years: {startup.min_years_experience}"
                ),
                f"Startup Target Roles: {', '.join(startup.target_roles or []) or '(unspecified)'}",
            ]
        )
        try:
            raw = await self._fit_checker_llm.complete_json(
                system_prompt=_FIT_CHECK_SYSTEM_PROMPT,
                user_prompt=user_prompt,
            )
            decision = TwoSidedFitDecision.model_validate(json.loads(_strip_code_fences(raw)))
            return decision.eligible, decision.reason.strip() or None
        except Exception as exc:
            logger.warning(
                "two_sided_fit_check_failed",
                startup=startup.domain,
                error_type=type(exc).__name__,
            )
            return True, None

    async def _resolve_unsaturated_contact(
        self,
        *,
        startup_repo: SharedStartupRepository,
        startup: SharedStartup,
        mode: WorkspaceMode,
        now: datetime,
    ) -> tuple[SharedContact | None, bool, datetime | None]:
        """Return (contact, saw_saturation_cap, retry_until) checking 14-day founder cap."""
        band = EmployeeBand(startup.employee_band) if startup.employee_band else None
        saturated_emails: set[str] = set()
        saw_saturation = False
        last_retry_until: datetime | None = None

        for _ in range(5):
            outcome, contact = await self._waterfall.resolve_contact_for_startup(
                startup_repo=startup_repo,
                startup_id=startup.id,
                domain=startup.domain,
                company_name=startup.company_name,
                website_url=startup.website_url,
                employee_band=band,
                mode=mode,
                excluded_emails=saturated_emails,
                now=now,
            )
            if not outcome.resolved or contact is None:
                last_retry_until = outcome.retry_until
                break

            recent_matches = await startup_repo.count_recent_founder_matches(
                contact.contact_email,
                window_days=self._saturation_window_days,
                now=now,
            )
            if recent_matches < self._saturation_cap:
                return contact, saw_saturation, None

            saw_saturation = True
            saturated_emails.add(contact.contact_email.lower())

        return None, saw_saturation, last_retry_until

    async def run_for_workspace(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        now: datetime | None = None,
        run_discovery_queries: bool = True,
        max_candidates: int = 200,
    ) -> MorningDropUserSummary:
        """Process 7-day contact retries and rank/create daily matches for one workspace."""
        current_time = _ensure_utc(now or datetime.now(UTC))
        uid_str = str(user_id)
        ws_str = str(workspace_id)

        profile = await self._memory.get_profile(user_id=uid_str, workspace_id=ws_str)
        proof_cards = await self._memory.list_all_proof_cards(user_id=uid_str)

        async with self._session_provider.acquire() as session:
            ws_repo = WorkspaceRepository(session)
            rule_repo = UserRuleRepository(session)
            workspace = await ws_repo.get_workspace(user_id, workspace_id)
            user_row = await ws_repo.get_user_by_id(user_id)
            quota_override = await ws_repo.get_quota_override(user_id)
            sql_rules = await rule_repo.get_rules(user_id=user_id, workspace_id=workspace_id)
            mode = WorkspaceMode(workspace.mode)
            tz_name = workspace.timezone
            daily_cap = workspace.daily_cap
            is_suspended = (
                user_row is None
                or not user_row.is_active
                or bool(quota_override is not None and quota_override.is_suspended)
            )
            if (
                not is_suspended
                and quota_override is not None
                and quota_override.daily_send_cap_override is not None
            ):
                daily_cap = max(0, min(int(quota_override.daily_send_cap_override), 50))

        local_dt = current_time.astimezone(resolve_zoneinfo(tz_name))
        local_date = local_dt.date().isoformat()
        day_start = local_day_start_utc(tz_name, current_time)
        summary = MorningDropUserSummary(
            user_id=uid_str,
            workspace_id=ws_str,
            local_date=local_date,
        )
        if is_suspended:
            return summary

        # Phase A: Check remaining daily cap & process 7-day RETRYING_CONTACT queue.
        async with self._session_provider.acquire() as session:
            startup_repo = SharedStartupRepository(session)
            ledger_repo = ApplicationLedgerRepository(session)

            delivered_today = await ledger_repo.count_leads_created_since(
                user_id=user_id,
                workspace_id=workspace_id,
                since=day_start,
                statuses=(LeadStatus.DRAFT_READY, LeadStatus.SENT),
            )
            remaining_cap = max(0, daily_cap - delivered_today)

            retrying_rows = await ledger_repo.list_retrying_leads(
                user_id=user_id,
                workspace_id=workspace_id,
            )
            for lead, startup in retrying_rows:
                if lead.retry_until is not None and _ensure_utc(lead.retry_until) <= current_time:
                    await ledger_repo.expire_retrying_lead(
                        user_id=user_id,
                        workspace_id=workspace_id,
                        lead_id=lead.id,
                    )
                    summary.leads_expired_retry += 1
                    continue

                if remaining_cap <= 0:
                    continue

                eligible, _elig_reason = self._is_startup_eligible(
                    startup=startup,
                    profile=profile,
                    mode=mode,
                )
                if not eligible:
                    summary.leads_skipped_eligibility += 1
                    continue

                contact, saw_sat, _ = await self._resolve_unsaturated_contact(
                    startup_repo=startup_repo,
                    startup=startup,
                    mode=mode,
                    now=current_time,
                )
                if contact is None:
                    if saw_sat:
                        summary.leads_skipped_saturation += 1
                    continue

                reserved, _ = await startup_repo.try_reserve_founder_match(
                    contact_id=contact.id,
                    contact_email=contact.contact_email,
                    user_id=user_id,
                    lead_id=lead.id,
                    max_matches=self._saturation_cap,
                    window_days=self._saturation_window_days,
                    matched_at=current_time,
                )
                if not reserved:
                    summary.leads_skipped_saturation += 1
                    continue

                await ledger_repo.promote_retrying_lead(
                    user_id=user_id,
                    workspace_id=workspace_id,
                    lead_id=lead.id,
                    contact_id=contact.id,
                )
                remaining_cap -= 1
                summary.leads_promoted_from_retry += 1
                summary.leads_created_draft_ready += 1
                summary.matches.append(
                    RankedStartupMatch(
                        lead_id=str(lead.id),
                        startup_id=str(startup.id),
                        domain=startup.domain,
                        company_name=startup.company_name,
                        similarity_score=lead.match_score,
                        match_reason=lead.match_reason,
                        contact_id=str(contact.id),
                        contact_email=contact.contact_email,
                        email_source=contact.email_source,
                        status=LeadStatus.DRAFT_READY,
                    )
                )

        if remaining_cap <= 0:
            return summary

        # Phase B: Run link-driven synthesized query discovery when configured.
        if (
            run_discovery_queries
            and self._query_generator is not None
            and self._discovery_service is not None
        ):
            try:
                queries = await self._query_generator.generate_queries(
                    profile=profile,
                    proof_cards=proof_cards,
                    mode=mode,
                )
                await self._discovery_service.run_query_discovery(queries, limit_per_query=10)
            except Exception as exc:
                logger.warning(
                    "workspace_query_discovery_failed",
                    user_id=uid_str,
                    workspace_id=ws_str,
                    error_type=type(exc).__name__,
                )

        # Phase C: Rank shared startups, filter hard exclusions, resolve verified contacts,
        # and enforce the 14-day founder saturation cap.
        proof_embeddings = await self._embed_proof_cards(proof_cards)
        primary_query_vec = proof_embeddings[0][1] if proof_embeddings else None
        extra_exclusion_rule = sql_rules.get(RuleCategory.EXCLUSIONS)

        async with self._session_provider.acquire() as session:
            startup_repo = SharedStartupRepository(session)
            ledger_repo = ApplicationLedgerRepository(session)

            existing_startup_ids = await ledger_repo.list_workspace_startup_ids(
                user_id=user_id,
                workspace_id=workspace_id,
            )
            candidates = await startup_repo.list_startups_for_matching(
                limit=max_candidates,
                query_embedding=primary_query_vec,
            )

            scored_candidates: list[tuple[float, SharedStartup, str]] = []
            for startup in candidates:
                if startup.id in existing_startup_ids:
                    continue

                industry = (
                    str(startup.raw_metadata.get("industry") or "")
                    if isinstance(startup.raw_metadata, dict)
                    else ""
                )
                excluded, _reason = matches_hard_exclusions(
                    company_name=startup.company_name,
                    domain=startup.domain,
                    description=startup.description,
                    industry=industry or None,
                    profile=profile,
                    extra_exclusions_rule=extra_exclusion_rule,
                )
                if excluded:
                    summary.leads_skipped_exclusions += 1
                    continue

                eligible, _elig_reason = self._is_startup_eligible(
                    startup=startup,
                    profile=profile,
                    mode=mode,
                )
                if not eligible:
                    summary.leads_skipped_eligibility += 1
                    continue

                score, reason = self._score_startup(
                    startup=startup,
                    profile=profile,
                    proof_cards=proof_cards,
                    proof_embeddings=proof_embeddings,
                )
                if score < self._min_similarity_score:
                    summary.leads_skipped_low_fit += 1
                    continue

                scored_candidates.append((score, startup, reason))

            scored_candidates.sort(
                key=lambda item: (
                    item[0],
                    _ensure_utc(item[1].last_enriched_at or item[1].created_at),
                ),
                reverse=True,
            )

            retrying_created = 0
            for score, startup, match_reason in scored_candidates:
                if remaining_cap <= 0:
                    break

                llm_ok, _llm_reason = await self._check_two_sided_fit(
                    startup=startup,
                    profile=profile,
                    proof_cards=proof_cards,
                    mode=mode,
                )
                if not llm_ok:
                    summary.leads_skipped_low_fit += 1
                    continue

                contact, saw_sat, retry_until = await self._resolve_unsaturated_contact(
                    startup_repo=startup_repo,
                    startup=startup,
                    mode=mode,
                    now=current_time,
                )

                if contact is not None:
                    lead = await ledger_repo.create_lead(
                        user_id=user_id,
                        workspace_id=workspace_id,
                        startup_id=startup.id,
                        contact_id=contact.id,
                        match_score=score,
                        match_reason=match_reason,
                        status=LeadStatus.DRAFT_READY,
                    )
                    lead.langgraph_thread_id = f"lead_{lead.id}"
                    await session.flush()

                    reserved, _ = await startup_repo.try_reserve_founder_match(
                        contact_id=contact.id,
                        contact_email=contact.contact_email,
                        user_id=user_id,
                        lead_id=lead.id,
                        max_matches=self._saturation_cap,
                        window_days=self._saturation_window_days,
                        matched_at=current_time,
                    )
                    if not reserved:
                        await session.delete(lead)
                        await session.flush()
                        summary.leads_skipped_saturation += 1
                        continue

                    remaining_cap -= 1
                    summary.leads_created_draft_ready += 1
                    summary.matches.append(
                        RankedStartupMatch(
                            lead_id=str(lead.id),
                            startup_id=str(startup.id),
                            domain=startup.domain,
                            company_name=startup.company_name,
                            similarity_score=score,
                            match_reason=match_reason,
                            contact_id=str(contact.id),
                            contact_email=contact.contact_email,
                            email_source=contact.email_source,
                            status=LeadStatus.DRAFT_READY,
                        )
                    )
                elif saw_sat:
                    summary.leads_skipped_saturation += 1
                elif retrying_created < daily_cap:
                    resolved_retry_until = retry_until or (
                        current_time + timedelta(days=self._contact_retry_days)
                    )
                    lead = await ledger_repo.create_lead(
                        user_id=user_id,
                        workspace_id=workspace_id,
                        startup_id=startup.id,
                        contact_id=None,
                        match_score=score,
                        match_reason=match_reason,
                        status=LeadStatus.RETRYING_CONTACT,
                        retry_until=resolved_retry_until,
                    )
                    retrying_created += 1
                    summary.leads_retrying_contact += 1
                    summary.matches.append(
                        RankedStartupMatch(
                            lead_id=str(lead.id),
                            startup_id=str(startup.id),
                            domain=startup.domain,
                            company_name=startup.company_name,
                            similarity_score=score,
                            match_reason=match_reason,
                            status=LeadStatus.RETRYING_CONTACT,
                        )
                    )

        return summary
