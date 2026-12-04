"""Typed Playbook Zero-Slop Email Drafter with Programmatic Sign-Off & Highlight Filtering."""

from __future__ import annotations

import json
import re
import uuid

import httpx
from pydantic import ValidationError

from app.agents.profile_manager import AsyncSessionProvider
from app.core.config import Settings
from app.core.logging import get_logger
from app.db.repositories import (
    ApplicationLedgerRepository,
    EmailTypeRepository,
    UserRuleRepository,
    WorkspaceRepository,
)
from app.domain.discovery import lexical_similarity
from app.domain.drafting import (
    DraftLLMOutput,
    GeneratedDraft,
    MicroAuditHook,
    apply_programmatic_signoff,
    contains_slop_phrase,
    default_playbook_slug_for_mode,
    filter_highlighted_phrases,
    is_playbook_allowed_for_product,
    sanitize_plain_body,
)
from app.domain.enums import ProductLine, RuleCategory, WorkspaceMode
from app.domain.memory import EmailTypeConfig, ProofCardSchema, UserProfileSchema
from app.memory.distiller import OpenAICompatibleJSONClient, StructuredJSONClient
from app.memory.store import TenantMemoryStore
from app.services.micro_audit import MicroAuditService

logger = get_logger(__name__)

_DRAFTER_SYSTEM_PROMPT = """You write zero-slop, ultra-specific cold outreach emails.

Non-Negotiable Output Rules:
1. Return ONLY a valid JSON object matching:
   {{
     "subject": "<concise plain-text subject under 70 chars>",
     "plain_body": "<plain-text body ONLY: NO closing, NO sign-off, NO signature, NO em dashes>",
     "highlighted_phrases": ["<exact substring from plain_body>", ...],
     "proof_ids_used": ["<proof_id from provided Proof Cards>", ...]
   }}
2. `plain_body` MUST be 100% plain text: ZERO HTML tags (no <b>, <u>, <a>, <br>), ZERO Markdown \
formatting (no **bold**, *italics*, or [link](url); write bare URLs), and ZERO em dashes.
3. Do NOT include any closing or signature (no "Best,", "Thanks,", "Cheers,", or sender name); \
the system appends the user's saved sign-off programmatically.
4. Start directly with the concrete problem-first micro-audit observation. NEVER use generic \
slop ("hope this email finds you well", "congrats on your launch", "I came across your profile").
5. Ground claims strictly in the provided Proof Cards and include the exact `source_url` of the \
supporting Proof Card(s). Never invent metrics, employers, or URLs.
6. Respect the active playbook (`max_words`, `tone`, `structure`) and ALL Layer 1 writing rules, \
especially `exclusions`."""


class DuplicateOutreachError(RuntimeError):
    """Raised when Layer 3 Ledger shows prior outreach to the target startup or email."""


class MissingContactError(RuntimeError):
    """Raised when a lead has no verified non-bounced contact email to draft against."""


def _strip_code_fences(raw: str) -> str:
    cleaned = raw.strip()
    match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", cleaned, flags=re.DOTALL | re.IGNORECASE)
    if match:
        return match.group(1).strip()
    return cleaned


def _parse_bool_rule(raw_value: str | None) -> bool:
    if not raw_value:
        return False
    return raw_value.strip().lower() in {"1", "true", "yes", "on", "attach", "enabled"}


class ZeroSlopDrafterService:
    """Drafts personalized, zero-slop emails grounded in Layer 1/2/3 + Micro-Audit hooks."""

    def __init__(
        self,
        *,
        session_provider: AsyncSessionProvider,
        memory_store: TenantMemoryStore,
        micro_audit: MicroAuditService,
        llm_client: StructuredJSONClient | None = None,
    ) -> None:
        self._sessions = session_provider
        self._memory = memory_store
        self._micro_audit = micro_audit
        self._llm = llm_client

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        session_provider: AsyncSessionProvider,
        memory_store: TenantMemoryStore,
        micro_audit: MicroAuditService | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> ZeroSlopDrafterService:
        """Build ZeroSlopDrafterService wired to the strong `drafter_model` tier."""
        api_key = settings.openai_api_key.get_secret_value() if settings.openai_api_key else None
        llm_client: StructuredJSONClient | None = None
        if api_key and api_key.strip():
            llm_client = OpenAICompatibleJSONClient(
                api_key=api_key,
                model=settings.drafter_model,
                base_url=settings.openai_base_url,
                http_client=http_client,
                timeout_seconds=45.0,
            )
        return cls(
            session_provider=session_provider,
            memory_store=memory_store,
            micro_audit=micro_audit
            or MicroAuditService.from_settings(settings, http_client=http_client),
            llm_client=llm_client,
        )

    async def _select_top_proof_cards(
        self,
        *,
        user_id: uuid.UUID,
        company_name: str,
        description: str | None,
        funding_summary: str | None,
        hook: MicroAuditHook,
        limit: int = 2,
    ) -> list[ProofCardSchema]:
        uid_str = str(user_id)
        query_text = " ".join(
            part
            for part in (
                company_name,
                description or "",
                funding_summary or "",
                hook.observation,
            )
            if part
        )

        # Combine semantic search (when pgvector index is active) with deterministic lexical rank.
        semantic_hits = await self._memory.search_proof_cards(
            user_id=uid_str,
            query=query_text or company_name,
            limit=max(limit, 5),
        )
        all_cards = await self._memory.list_all_proof_cards(user_id=uid_str)

        by_id: dict[str, ProofCardSchema] = {}
        for card in [*semantic_hits, *all_cards]:
            by_id.setdefault(card.proof_id, card)
        if not by_id:
            return []

        ranked: list[tuple[float, int, ProofCardSchema]] = []
        semantic_order = {c.proof_id: idx for idx, c in enumerate(semantic_hits)}
        for card in by_id.values():
            lex = lexical_similarity(
                [card.headline, *card.tags, card.concrete_details[:500]],
                query_text,
            )
            sem_bonus = 0.05 if card.proof_id in semantic_order else 0.0
            rank_pos = -semantic_order.get(card.proof_id, 999)
            ranked.append((lex + sem_bonus, rank_pos, card))

        ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [item[2] for item in ranked[:limit]]

    def _build_user_prompt(
        self,
        *,
        mode: WorkspaceMode,
        profile: UserProfileSchema,
        rules: dict[RuleCategory, str],
        playbook: EmailTypeConfig,
        company_name: str,
        website_url: str,
        description: str | None,
        funding_summary: str | None,
        funding_stage: str | None,
        recipient_name: str,
        recipient_role_title: str | None,
        hook: MicroAuditHook,
        proof_cards: list[ProofCardSchema],
        one_off_edit_instruction: str | None = None,
        previous_body: str | None = None,
    ) -> str:
        first_name = recipient_name.strip().split()[0] if recipient_name.strip() else "there"
        lines = [
            f"Workspace Mode: {mode.value}",
            f"Sender Name: {profile.full_name or 'Candidate'}",
            f"Target Startup: {company_name} ({website_url})",
            f"Recipient: {recipient_name} ({recipient_role_title or 'Decision Maker'}) "
            f"- first name: {first_name}",
            f"Startup Summary: {description or '(none)'}",
            f"Funding / Signal: {funding_summary or funding_stage or '(none)'}",
            "",
            f"Micro-Audit Hook (use as concrete opener from {hook.source_url}):",
            f"- Observation: {hook.observation}",
            f"- Suggested Opener: {hook.hook_sentence}",
            "",
            f"Active Playbook ({playbook.slug} / {playbook.name}):",
            f"- Max Words: {playbook.max_words}",
            f"- Tone: {playbook.tone}",
            f"- Structure: {' -> '.join(playbook.structure) or 'opener -> proof -> cta'}",
            f"- Highlight Targets: {', '.join(playbook.highlight_targets) or 'hook, proof, url'}",
            "",
            "Layer 1 Profile & Writing Rules (MUST follow strictly):",
            f"- Target Roles / ICP: {', '.join(profile.target_roles) or '(not set)'}",
        ]
        summary_val = profile.value_proposition or profile.resume_summary or "(none)"
        lines.append(f"- Value Proposition: {summary_val}")
        for cat in sorted(rules.keys(), key=lambda c: c.value):
            if cat in {
                RuleCategory.SIGN_OFF,
                RuleCategory.ATTACH_RESUME_PDF,
                RuleCategory.DAILY_CAP,
            }:
                continue
            lines.append(f"- Rule[{cat.value}]: {rules[cat]}")

        lines.append("")
        lines.append("Top Layer 2 Proof Cards (cite exact source_url & proof_id):")
        if not proof_cards:
            lines.append(
                "- (No proof cards stored; rely on value proposition/resume summary only.)"
            )
        else:
            for idx, card in enumerate(proof_cards, start=1):
                lines.append(
                    f"{idx}. proof_id={card.proof_id} | headline={card.headline} | "
                    f"details={card.concrete_details[:280]} | source_url={card.source_url}"
                )

        if one_off_edit_instruction and one_off_edit_instruction.strip():
            lines.extend(
                [
                    "",
                    "ONE-OFF EDIT REQUEST FOR THIS DRAFT ONLY:",
                    one_off_edit_instruction.strip(),
                ]
            )
            if previous_body and previous_body.strip():
                lines.append(f"Previous Draft Body:\n{previous_body.strip()}")

        return "\n".join(lines)

    def _deterministic_draft(
        self,
        *,
        mode: WorkspaceMode,
        profile: UserProfileSchema,
        rules: dict[RuleCategory, str],
        playbook: EmailTypeConfig,
        company_name: str,
        recipient_name: str,
        hook: MicroAuditHook,
        proof_cards: list[ProofCardSchema],
        one_off_edit_instruction: str | None = None,
    ) -> DraftLLMOutput:
        first_name = recipient_name.strip().split()[0] if recipient_name.strip() else "there"
        primary_proof = proof_cards[0] if proof_cards else None

        highlights: list[str] = [hook.observation]
        proof_ids: list[str] = []

        if primary_proof is not None:
            proof_ids = [card.proof_id for card in proof_cards[:2]]
            if mode == WorkspaceMode.PRODUCT_MARKETING:
                proof_sentence = (
                    f"We built {primary_proof.headline.rstrip('.')} "
                    f"({primary_proof.concrete_details[:110].rstrip('.')}). "
                    f"Details at {primary_proof.source_url}."
                )
            else:
                proof_sentence = (
                    f"I recently {primary_proof.headline.rstrip('.')} "
                    f"({primary_proof.concrete_details[:110].rstrip('.')}), "
                    f"documented at {primary_proof.source_url}."
                )
            highlights.append(primary_proof.headline.rstrip("."))
            highlights.append(primary_proof.source_url)
        else:
            summary = (
                profile.value_proposition
                or profile.resume_summary
                or "hands-on systems and product engineering"
            )
            proof_sentence = f"I focus on {summary[:140].rstrip('.')}."

        cta = rules.get(RuleCategory.CTA_STYLE) or (
            "Open to a 10-minute chat this week?"
            if playbook.slug != "short_referral"
            else "Worth a quick 10-min call this week?"
        )

        body_parts = [
            f"Hi {first_name},",
            hook.hook_sentence,
            proof_sentence,
        ]
        if len(proof_cards) > 1 and playbook.max_words >= 100:
            second = proof_cards[1]
            body_parts.append(
                f"Also relevant: {second.headline.rstrip('.')} ({second.source_url})."
            )
            highlights.append(second.headline.rstrip("."))

        if one_off_edit_instruction and "shorter" in one_off_edit_instruction.lower():
            body_parts = [f"Hi {first_name},", hook.hook_sentence, f"{proof_sentence} {cta}"]
        else:
            body_parts.append(cta)

        subject_prefix = (
            f"{company_name}: {hook.observation[:40]}"
            if len(hook.observation) <= 45
            else f"Quick note on {company_name}"
        )
        return DraftLLMOutput(
            subject=sanitize_plain_body(subject_prefix)[:120],
            plain_body="\n\n".join(part for part in body_parts if part.strip()),
            highlighted_phrases=highlights,
            proof_ids_used=proof_ids,
        )

    async def draft_for_lead(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        lead_id: uuid.UUID,
        email_type_slug: str | None = None,
        attach_resume_pdf: bool | None = None,
        one_off_edit_instruction: str | None = None,
        previous_body: str | None = None,
        cached_hook: MicroAuditHook | None = None,
    ) -> GeneratedDraft:
        """Generate a validated, sanitized, playbook-driven draft for a single lead."""
        async with self._sessions.acquire() as session:
            ws_repo = WorkspaceRepository(session)
            rule_repo = UserRuleRepository(session)
            ledger_repo = ApplicationLedgerRepository(session)
            playbook_repo = EmailTypeRepository(session)

            workspace = await ws_repo.get_workspace(user_id, workspace_id)
            sql_rules = await rule_repo.get_rules(user_id=user_id, workspace_id=workspace_id)
            (
                lead,
                startup,
                primary_contact,
                company_contact,
            ) = await ledger_repo.get_lead_with_context(
                user_id=user_id,
                workspace_id=workspace_id,
                lead_id=lead_id,
            )

            if primary_contact is None:
                raise MissingContactError(
                    f"Lead {lead_id} for {startup.company_name} has no verified contact."
                )

            already_contacted = await ledger_repo.has_existing_outreach(
                user_id=user_id,
                workspace_id=workspace_id,
                startup_id=startup.id,
                contact_email=primary_contact.contact_email,
            )
            if already_contacted:
                raise DuplicateOutreachError(
                    f"Duplicate outreach blocked: {startup.company_name} ({startup.domain}) "
                    "already exists in Layer 3 Ledger."
                )

            profile = await self._memory.get_profile(
                user_id=str(user_id),
                workspace_id=str(workspace_id),
            )
            merged_rules = dict(profile.writing_rules)
            merged_rules.update(sql_rules)
            resolved_sign_off = sql_rules.get(RuleCategory.SIGN_OFF) or profile.sign_off
            mode = WorkspaceMode(workspace.mode)
            mode_product = (
                ProductLine.PRODUCT_MARKETER
                if mode == WorkspaceMode.PRODUCT_MARKETING
                else ProductLine.JOB_SEEKER
            )
            default_slug = default_playbook_slug_for_mode(mode)
            candidate_slug = email_type_slug or profile.active_email_type_slug or default_slug
            resolved_slug = (
                candidate_slug
                if is_playbook_allowed_for_product(candidate_slug, mode_product)
                else default_slug
            )
            playbook = await playbook_repo.get_playbook(
                user_id=user_id,
                workspace_id=workspace_id,
                slug=resolved_slug,
            )

            # Detach scalar fields before releasing session
            lead_id_str = str(lead.id)
            startup_id_str = str(startup.id)
            company_name = startup.company_name
            recipient_name = primary_contact.full_name
            recipient_role_title = primary_contact.role_title
            recipient_email = primary_contact.contact_email
            email_source = primary_contact.email_source
            company_email = company_contact.contact_email if company_contact is not None else None
            startup_website = startup.website_url
            startup_desc = startup.description
            startup_funding = startup.funding_summary
            startup_funding_stage = startup.funding_stage
            startup_signal_url = startup.signal_url
            startup_meta = dict(startup.raw_metadata or {})

        hook = cached_hook
        if hook is None:
            hook = await self._micro_audit.generate_hook(
                company_name=company_name,
                website_url=startup_website,
                description=startup_desc,
                funding_summary=startup_funding,
                signal_url=startup_signal_url,
                raw_metadata=startup_meta,
            )

        top_proofs = await self._select_top_proof_cards(
            user_id=user_id,
            company_name=company_name,
            description=startup_desc,
            funding_summary=startup_funding,
            hook=hook,
            limit=2,
        )

        llm_output: DraftLLMOutput | None = None
        if self._llm is not None:
            user_prompt = self._build_user_prompt(
                mode=mode,
                profile=profile,
                rules=merged_rules,
                playbook=playbook,
                company_name=company_name,
                website_url=startup_website,
                description=startup_desc,
                funding_summary=startup_funding,
                funding_stage=startup_funding_stage,
                recipient_name=recipient_name,
                recipient_role_title=recipient_role_title,
                hook=hook,
                proof_cards=top_proofs,
                one_off_edit_instruction=one_off_edit_instruction,
                previous_body=previous_body,
            )
            try:
                raw_json = await self._llm.complete_json(
                    system_prompt=_DRAFTER_SYSTEM_PROMPT,
                    user_prompt=user_prompt,
                )
                candidate = DraftLLMOutput.model_validate(json.loads(_strip_code_fences(raw_json)))
                cand_subject = sanitize_plain_body(candidate.subject).replace("\n", " ").strip()
                cand_body_only, _ = apply_programmatic_signoff(
                    candidate.plain_body,
                    resolved_sign_off,
                )
                slop_hits = contains_slop_phrase(cand_body_only) + contains_slop_phrase(
                    cand_subject
                )
                if slop_hits:
                    logger.warning(
                        "drafter_slop_detected_falling_back",
                        lead_id=lead_id_str,
                        slop=slop_hits,
                    )
                elif len(cand_body_only) < 5 or len(cand_subject) < 3:
                    logger.warning(
                        "drafter_empty_after_sanitize_falling_back",
                        lead_id=lead_id_str,
                    )
                else:
                    llm_output = candidate
            except (ValueError, ValidationError, Exception) as exc:
                logger.warning(
                    "drafter_llm_fallback",
                    lead_id=lead_id_str,
                    error_type=type(exc).__name__,
                )

        if llm_output is None:
            llm_output = self._deterministic_draft(
                mode=mode,
                profile=profile,
                rules=merged_rules,
                playbook=playbook,
                company_name=company_name,
                recipient_name=recipient_name,
                hook=hook,
                proof_cards=top_proofs,
                one_off_edit_instruction=one_off_edit_instruction,
            )

        clean_subject = sanitize_plain_body(llm_output.subject).replace("\n", " ").strip()[:200]
        body_only, final_plain_body = apply_programmatic_signoff(
            llm_output.plain_body,
            resolved_sign_off,
        )

        valid_proof_map = {card.proof_id: card for card in top_proofs}
        proof_ids_used = [pid for pid in llm_output.proof_ids_used if pid in valid_proof_map]
        if not proof_ids_used and top_proofs:
            proof_ids_used = [
                card.proof_id
                for card in top_proofs
                if card.source_url in body_only or card.headline.lower() in body_only.lower()
            ] or [top_proofs[0].proof_id]
        proof_ids_used = list(dict.fromkeys(proof_ids_used))
        proof_source_urls = [valid_proof_map[pid].source_url for pid in proof_ids_used]

        candidate_highlights = list(llm_output.highlighted_phrases)
        candidate_highlights.extend([hook.observation, hook.hook_sentence])
        for pid in proof_ids_used:
            card = valid_proof_map[pid]
            candidate_highlights.extend([card.headline.rstrip("."), card.source_url])
        highlights = filter_highlighted_phrases(final_plain_body, candidate_highlights)

        resolved_attach = (
            attach_resume_pdf
            if attach_resume_pdf is not None
            else _parse_bool_rule(merged_rules.get(RuleCategory.ATTACH_RESUME_PDF))
        )

        return GeneratedDraft(
            lead_id=lead_id_str,
            startup_id=startup_id_str,
            company_name=company_name,
            recipient_name=recipient_name,
            recipient_email=recipient_email,
            company_email=company_email,
            email_source=email_source,
            email_type_slug=playbook.slug,
            subject=clean_subject or f"Note on {company_name}",
            body_without_signoff=body_only,
            plain_body=final_plain_body,
            highlighted_phrases=highlights,
            proof_ids_used=proof_ids_used,
            proof_source_urls=proof_source_urls,
            micro_audit_hook=hook,
            attach_resume_pdf=resolved_attach,
            sign_off_applied=resolved_sign_off.strip() if resolved_sign_off else None,
        )
