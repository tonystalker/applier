"""Just-in-time 3 / 4 / 5-day in-thread follow-up engine with unused proof rotation."""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Callable
from datetime import UTC, datetime

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError
from redis.asyncio import Redis

from app.adapters.registry import AdapterRegistry
from app.agents.profile_manager import AsyncSessionProvider
from app.core.config import Settings
from app.core.logging import bind_request_context, clear_request_context, get_logger
from app.db.models import EmailThread, SentEmail, SharedStartup
from app.db.repositories import (
    ApplicationLedgerRepository,
    TenantAccessError,
    UserRuleRepository,
    WorkspaceRepository,
)
from app.domain.channels import ChannelType, NormalizedInboundEvent, OutboundCard
from app.domain.discovery import lexical_similarity
from app.domain.drafting import (
    apply_programmatic_signoff,
    contains_slop_phrase,
    filter_highlighted_phrases,
    sanitize_plain_body,
)
from app.domain.email_dispatch import (
    MAX_FOLLOWUP_STEPS,
    FollowUpActionId,
    FollowUpLLMOutput,
    FollowUpRunSummary,
    GeneratedFollowUp,
    build_followup_preview_card,
    build_references_header,
    compute_next_followup_at,
    format_reply_subject,
    generate_rfc_message_id,
)
from app.domain.enums import EmailThreadStatus, RuleCategory, WorkspaceMode
from app.domain.memory import ProofCardSchema, UserProfileSchema
from app.memory.distiller import OpenAICompatibleJSONClient, StructuredJSONClient
from app.memory.store import TenantMemoryStore
from app.services.channel_identity import ChannelIdentityStore
from app.services.gmail_sender import GmailAuthRevokedError, GmailCredentialsMissingError
from app.services.send_queue import JitteredSendQueueService

logger = get_logger(__name__)

_FOLLOWUP_LOCK_TTL_SECONDS = 300
_PENDING_HITL_TTL_SECONDS = 7 * 24 * 3600
_FOLLOWUP_ACTION_IDS = frozenset(item.value for item in FollowUpActionId)

_FOLLOWUP_SYSTEM_PROMPT = """You write ultra-concise, zero-slop 2-3 line in-thread email follow-ups.

Non-Negotiable Rules:
1. Return ONLY valid JSON:
   {{
     "plain_body": "<2-3 concise lines ONLY: NO greeting bloat, NO closing, NO em dashes>",
     "highlighted_phrases": ["<exact substring from plain_body>", ...],
     "proof_id_used": "<proof_id of the newly introduced proof card, or null>"
   }}
2. `plain_body` MUST be 100% plain text (ZERO HTML, Markdown, em dashes, or [text](url)).
3. Do NOT include any closing or sign-off ("Best,", "Thanks,", name); the system appends it.
4. NEVER repeat the Day 0 opener or any previously used Proof Card.
5. Introduce the single fresh, unused Proof Card with its exact `source_url` in 2-3 crisp lines.
6. Respect ALL Layer 1 writing rules, especially `exclusions`."""


class PendingFollowUpProposal(BaseModel):
    """Redis-persisted follow-up awaiting user HITL approval."""

    model_config = ConfigDict(extra="forbid")

    user_id: str
    workspace_id: str
    followup: GeneratedFollowUp


def _strip_code_fences(raw: str) -> str:
    cleaned = raw.strip()
    match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", cleaned, flags=re.DOTALL | re.IGNORECASE)
    if match:
        return match.group(1).strip()
    return cleaned


def _followup_lock_key(thread_id: str, *, key_prefix: str = "") -> str:
    return f"{key_prefix}followup:lock:{thread_id}"


def _pending_hitl_key(thread_id: str, step: int, *, key_prefix: str = "") -> str:
    return f"{key_prefix}followup:hitl_pending:{thread_id}:{step}"


class FollowUpEngineService:
    """Generates just-in-time Day +3/+7/+12 follow-ups using unused Layer 2 Proof Cards."""

    def __init__(
        self,
        *,
        session_provider: AsyncSessionProvider,
        memory_store: TenantMemoryStore,
        send_queue: JitteredSendQueueService,
        redis_client: Redis | None = None,
        adapters: AdapterRegistry | None = None,
        identity_store: ChannelIdentityStore | None = None,
        llm_client: StructuredJSONClient | None = None,
        step_1_days: int = 3,
        step_2_days: int = 4,
        step_3_days: int = 5,
        workspace_mode: WorkspaceMode | None = None,
        key_prefix: str = "",
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._sessions = session_provider
        self._memory = memory_store
        self._send_queue = send_queue
        self._redis = redis_client
        self._adapters = adapters
        self._identity_store = identity_store
        self._llm = llm_client
        self._step_1_days = step_1_days
        self._step_2_days = step_2_days
        self._step_3_days = step_3_days
        self._workspace_mode = workspace_mode
        self._prefix = key_prefix
        self._clock = clock or (lambda: datetime.now(UTC))

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        session_provider: AsyncSessionProvider,
        memory_store: TenantMemoryStore,
        send_queue: JitteredSendQueueService,
        redis_client: Redis | None = None,
        adapters: AdapterRegistry | None = None,
        identity_store: ChannelIdentityStore | None = None,
        http_client: httpx.AsyncClient | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> FollowUpEngineService:
        """Build FollowUpEngineService wired to `drafter_model` from Settings."""
        api_key = settings.openai_api_key.get_secret_value() if settings.openai_api_key else None
        llm_client: StructuredJSONClient | None = None
        if api_key and api_key.strip():
            llm_client = OpenAICompatibleJSONClient(
                api_key=api_key,
                model=settings.drafter_model,
                base_url=settings.openai_base_url,
                http_client=http_client,
                timeout_seconds=30.0,
            )
        return cls(
            session_provider=session_provider,
            memory_store=memory_store,
            send_queue=send_queue,
            redis_client=redis_client,
            adapters=adapters,
            identity_store=identity_store,
            llm_client=llm_client,
            step_1_days=settings.followup_step_1_days,
            step_2_days=settings.followup_step_2_days,
            step_3_days=settings.followup_step_3_days,
            workspace_mode=settings.allowed_workspace_mode,
            key_prefix=settings.redis_key_prefix,
            clock=clock,
        )

    def _select_unused_proof_card(
        self,
        *,
        all_cards: list[ProofCardSchema],
        used_proof_ids: set[str],
        startup: SharedStartup,
    ) -> ProofCardSchema | None:
        unused = [card for card in all_cards if card.proof_id not in used_proof_ids]
        if not unused:
            return None
        query = " ".join(
            part
            for part in (
                startup.company_name,
                startup.description or "",
                startup.funding_summary or "",
            )
            if part
        )
        ranked = sorted(
            unused,
            key=lambda card: (
                lexical_similarity(
                    [card.headline, *card.tags, card.concrete_details[:400]],
                    query,
                ),
                card.proof_id,
            ),
            reverse=True,
        )
        return ranked[0]

    def _build_user_prompt(
        self,
        *,
        thread: EmailThread,
        startup: SharedStartup,
        history: list[SentEmail],
        profile: UserProfileSchema,
        rules: dict[RuleCategory, str],
        next_step: int,
        unused_card: ProofCardSchema | None,
    ) -> str:
        lines = [
            f"Target Startup: {startup.company_name} ({startup.website_url})",
            f"Startup Description: {startup.description or '(none)'}",
            f"Follow-Up Step: #{next_step} of {MAX_FOLLOWUP_STEPS}",
            (
                f"Already Used Proof IDs (DO NOT REPEAT): "
                f"{', '.join(thread.proof_points_used) or 'none'}"
            ),
            "",
            "Previous Messages Sent In This Thread:",
        ]
        for sent in history:
            excerpt = sanitize_plain_body(sent.plain_body)[:400]
            lines.append(
                f"- Step {sent.sequence_step} ({sent.sent_at.date().isoformat()}): "
                f"Subject={sent.subject} | Body={excerpt}"
            )

        lines.append("")
        lines.append("Layer 1 Writing Rules (MUST obey):")
        for cat in sorted(rules.keys(), key=lambda c: c.value):
            if cat in {
                RuleCategory.SIGN_OFF,
                RuleCategory.ATTACH_RESUME_PDF,
                RuleCategory.DAILY_CAP,
            }:
                continue
            lines.append(f"- Rule[{cat.value}]: {rules[cat]}")

        lines.append("")
        if unused_card is not None:
            lines.append("Fresh UNUSED Proof Card To Highlight:")
            lines.append(
                f"- proof_id={unused_card.proof_id} | headline={unused_card.headline} | "
                f"details={unused_card.concrete_details[:240]} | "
                f"source_url={unused_card.source_url}"
            )
        else:
            summary = profile.value_proposition or profile.resume_summary or "(none)"
            lines.append(
                "All Layer 2 proof cards were already used. Write a crisp 2-line bump "
                f"referencing this core summary without inventing new URLs: {summary[:220]}"
            )
        return "\n".join(lines)

    def _deterministic_followup(
        self,
        *,
        startup: SharedStartup,
        profile: UserProfileSchema,
        rules: dict[RuleCategory, str],
        next_step: int,
        unused_card: ProofCardSchema | None,
    ) -> FollowUpLLMOutput:
        highlights: list[str] = []
        if unused_card is not None:
            headline = unused_card.headline.rstrip(".")
            details = unused_card.concrete_details[:110].rstrip(".")
            if next_step == 1:
                line1 = (
                    f"Quick bump on {startup.company_name}. Also relevant to your team: "
                    f"{headline} ({details})."
                )
            elif next_step == 2:
                line1 = (
                    f"One more concrete data point for {startup.company_name}: "
                    f"{headline} ({details})."
                )
            else:
                line1 = (
                    f"Last note from me on {startup.company_name}: sharing {headline} "
                    f"({details}) in case it's useful."
                )
            line2 = f"Details here: {unused_card.source_url}"
            cta = rules.get(RuleCategory.CTA_STYLE) or "Open to a quick 10-minute chat?"
            body = f"{line1}\n\n{line2}\n\n{cta}"
            highlights = [headline, unused_card.source_url]
            proof_id = unused_card.proof_id
        else:
            summary = (
                profile.value_proposition
                or profile.resume_summary
                or "shipping production backend and AI systems"
            )
            cta = rules.get(RuleCategory.CTA_STYLE) or "Worth a quick 10-minute chat this week?"
            if next_step >= MAX_FOLLOWUP_STEPS:
                body = (
                    f"Closing the loop on {startup.company_name}. Still happy to help with "
                    f"{summary[:110].rstrip('.')}.\n\n{cta}"
                )
            else:
                body = (
                    f"Floating this back up for {startup.company_name}. Happy to share more on "
                    f"{summary[:110].rstrip('.')}.\n\n{cta}"
                )
            proof_id = None

        return FollowUpLLMOutput(
            plain_body=body,
            highlighted_phrases=highlights,
            proof_id_used=proof_id,
        )

    async def generate_for_thread(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        thread_id: uuid.UUID,
    ) -> GeneratedFollowUp:
        """Pull full thread history + unused Layer 2 proof card and draft a 2-3 line reply."""
        async with self._sessions.acquire() as session:
            ledger = ApplicationLedgerRepository(session)
            rule_repo = UserRuleRepository(session)
            thread, startup, history = await ledger.get_thread_with_history(
                user_id=user_id,
                workspace_id=workspace_id,
                thread_id=thread_id,
            )
            if thread.status == EmailThreadStatus.OOO_PAUSED.value:
                now_utc = self._clock()
                due_at = thread.next_followup_at
                if due_at is not None and (
                    due_at.replace(tzinfo=UTC) if due_at.tzinfo is None else due_at.astimezone(UTC)
                ) <= (
                    now_utc.replace(tzinfo=UTC)
                    if now_utc.tzinfo is None
                    else now_utc.astimezone(UTC)
                ):
                    thread = await ledger.resume_ooo_thread(
                        user_id=user_id,
                        workspace_id=workspace_id,
                        thread_id=thread_id,
                    )
            if thread.status != EmailThreadStatus.ACTIVE.value:
                raise RuntimeError(
                    f"Thread {thread_id} is {thread.status}; follow-up only runs on ACTIVE threads."
                )
            if thread.followup_step >= MAX_FOLLOWUP_STEPS:
                raise RuntimeError(f"Thread {thread_id} already completed all follow-up steps.")

            sql_rules = await rule_repo.get_rules(user_id=user_id, workspace_id=workspace_id)

        profile = await self._memory.get_profile(
            user_id=str(user_id),
            workspace_id=str(workspace_id),
        )
        merged_rules = dict(profile.writing_rules)
        merged_rules.update(sql_rules)
        resolved_sign_off = sql_rules.get(RuleCategory.SIGN_OFF) or profile.sign_off

        all_cards = await self._memory.list_all_proof_cards(user_id=str(user_id))
        used_ids = set(thread.proof_points_used)
        unused_card = self._select_unused_proof_card(
            all_cards=all_cards,
            used_proof_ids=used_ids,
            startup=startup,
        )

        active_contact = thread.contact_email.strip().lower()
        contact_history = [
            item for item in history if item.recipient_email.strip().lower() == active_contact
        ] or history

        next_step = thread.followup_step + 1
        last_msg_id = thread.last_message_id_header or (
            contact_history[-1].rfc_message_id_header if contact_history else None
        )
        if not last_msg_id:
            last_msg_id = generate_rfc_message_id(thread.contact_email)

        prior_msg_ids = [
            item.rfc_message_id_header for item in contact_history if item.rfc_message_id_header
        ]
        references = build_references_header(prior_msg_ids, last_msg_id) or last_msg_id
        reply_subject = format_reply_subject(thread.subject)

        llm_output: FollowUpLLMOutput | None = None
        if self._llm is not None:
            user_prompt = self._build_user_prompt(
                thread=thread,
                startup=startup,
                history=contact_history,
                profile=profile,
                rules=merged_rules,
                next_step=next_step,
                unused_card=unused_card,
            )
            try:
                raw_json = await self._llm.complete_json(
                    system_prompt=_FOLLOWUP_SYSTEM_PROMPT,
                    user_prompt=user_prompt,
                )
                candidate = FollowUpLLMOutput.model_validate(
                    json.loads(_strip_code_fences(raw_json))
                )
                body_only, _ = apply_programmatic_signoff(candidate.plain_body, resolved_sign_off)
                if contains_slop_phrase(body_only) or len(body_only) < 8:
                    logger.warning("followup_llm_slop_or_empty_fallback", thread_id=str(thread_id))
                elif (
                    unused_card is not None
                    and candidate.proof_id_used
                    and candidate.proof_id_used in used_ids
                ):
                    logger.warning("followup_llm_reused_proof_fallback", thread_id=str(thread_id))
                else:
                    llm_output = candidate
            except (ValueError, ValidationError, Exception) as exc:
                logger.warning(
                    "followup_llm_fallback",
                    thread_id=str(thread_id),
                    error_type=type(exc).__name__,
                )

        if llm_output is None:
            llm_output = self._deterministic_followup(
                startup=startup,
                profile=profile,
                rules=merged_rules,
                next_step=next_step,
                unused_card=unused_card,
            )

        body_only, final_plain_body = apply_programmatic_signoff(
            llm_output.plain_body,
            resolved_sign_off,
        )

        selected_proof_id: str | None = None
        selected_proof_url: str | None = None
        if unused_card is not None and (
            llm_output.proof_id_used == unused_card.proof_id
            or unused_card.source_url in final_plain_body
            or llm_output.proof_id_used is None
        ):
            selected_proof_id = unused_card.proof_id
            selected_proof_url = unused_card.source_url

        candidate_highlights = list(llm_output.highlighted_phrases)
        if unused_card is not None:
            candidate_highlights.extend([unused_card.headline.rstrip("."), unused_card.source_url])
        highlights = filter_highlighted_phrases(final_plain_body, candidate_highlights)

        return GeneratedFollowUp(
            thread_id=str(thread.id),
            lead_id=str(thread.lead_id),
            startup_id=str(thread.startup_id),
            company_name=startup.company_name,
            recipient_email=thread.contact_email,
            gmail_thread_id=thread.gmail_thread_id,
            subject=reply_subject,
            in_reply_to=last_msg_id,
            references_header=references,
            sequence_step=next_step,
            body_without_signoff=body_only,
            plain_body=final_plain_body,
            highlighted_phrases=highlights,
            proof_id_used=selected_proof_id,
            proof_source_url=selected_proof_url,
        )

    async def _send_hitl_approval_card(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        followup: GeneratedFollowUp,
    ) -> bool:
        if self._identity_store is None or self._adapters is None:
            return False

        preferred = await self._identity_store.get_preferred_chat(
            str(user_id),
            workspace_id=str(workspace_id),
        )
        if preferred is None or not self._adapters.has(preferred.channel):
            logger.warning(
                "followup_hitl_no_linked_channel",
                user_id=str(user_id),
                workspace_id=str(workspace_id),
                thread_id=followup.thread_id,
            )
            return False

        if self._redis is not None:
            proposal = PendingFollowUpProposal(
                user_id=str(user_id),
                workspace_id=str(workspace_id),
                followup=followup,
            )
            await self._redis.set(
                _pending_hitl_key(
                    followup.thread_id, followup.sequence_step, key_prefix=self._prefix
                ),
                proposal.model_dump_json(),
                ex=_PENDING_HITL_TTL_SECONDS,
            )

        card = build_followup_preview_card(
            followup,
            channel=preferred.channel,
            chat_id=preferred.chat_id,
            external_team_id=preferred.external_team_id,
        )
        bot_token: str | None = None
        if preferred.channel == ChannelType.SLACK and preferred.external_team_id:
            bot_token = await self._identity_store.get_slack_bot_token(preferred.external_team_id)
        adapter = self._adapters.get(preferred.channel)
        await adapter.send_card(card, bot_token=bot_token)
        return True

    async def run_once(
        self,
        *,
        now: datetime | None = None,
        limit: int = 100,
    ) -> FollowUpRunSummary:
        """Scan due ACTIVE threads and either auto-queue or request HITL approval."""
        current = now or self._clock()
        async with self._sessions.acquire() as session:
            due_rows = await ApplicationLedgerRepository(session).list_due_followup_threads(
                now=current,
                limit=limit,
                mode=self._workspace_mode,
            )

        summary = FollowUpRunSummary(threads_checked=len(due_rows))
        for thread, _startup, _ws, _user in due_rows:
            tid_str = str(thread.id)
            next_step = thread.followup_step + 1
            lock_key = _followup_lock_key(tid_str, key_prefix=self._prefix)
            if self._redis is not None:
                acquired = await self._redis.set(
                    lock_key, "1", nx=True, ex=_FOLLOWUP_LOCK_TTL_SECONDS
                )
                if not acquired:
                    summary.skipped_locked += 1
                    continue

            bind_request_context(user_id=str(thread.user_id), workspace_id=str(thread.workspace_id))
            try:
                if self._redis is not None and await self._redis.exists(
                    _pending_hitl_key(tid_str, next_step, key_prefix=self._prefix)
                ):
                    summary.skipped_pending_hitl += 1
                    continue
                if await self._send_queue.has_active_job(f"followup:{tid_str}:{next_step}"):
                    summary.skipped_already_queued += 1
                    continue

                profile = await self._memory.get_profile(
                    user_id=str(thread.user_id),
                    workspace_id=str(thread.workspace_id),
                )
                followup = await self.generate_for_thread(
                    user_id=thread.user_id,
                    workspace_id=thread.workspace_id,
                    thread_id=thread.id,
                )

                if profile.followup_auto_send:
                    try:
                        outcome = await self._send_queue.enqueue_followup(
                            followup,
                            user_id=thread.user_id,
                            workspace_id=thread.workspace_id,
                            now=current,
                        )
                    except GmailCredentialsMissingError:
                        summary.errors += 1
                        continue
                    if outcome.status == "QUEUED":
                        summary.followups_auto_queued += 1
                    elif outcome.status == "ALREADY_QUEUED":
                        summary.skipped_already_queued += 1
                    elif outcome.status == "QUOTA_EXCEEDED":
                        summary.skipped_quota += 1
                else:
                    sent = await self._send_hitl_approval_card(
                        user_id=thread.user_id,
                        workspace_id=thread.workspace_id,
                        followup=followup,
                    )
                    if sent:
                        summary.followups_sent_for_hitl += 1
            except Exception as exc:
                summary.errors += 1
                logger.exception(
                    "followup_thread_processing_failed",
                    thread_id=tid_str,
                    error_type=type(exc).__name__,
                )
            finally:
                if self._redis is not None:
                    await self._redis.delete(lock_key)
                clear_request_context()

        return summary


class FollowUpApprovalHandler:
    """Handles Slack/Telegram button actions (fup_send / fup_skip) for follow-up HITL cards."""

    def __init__(
        self,
        *,
        followup_engine: FollowUpEngineService,
        send_queue: JitteredSendQueueService,
        session_provider: AsyncSessionProvider,
        redis_client: Redis,
        step_1_days: int = 3,
        step_2_days: int = 4,
        step_3_days: int = 5,
        key_prefix: str = "",
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._engine = followup_engine
        self._send_queue = send_queue
        self._sessions = session_provider
        self._redis = redis_client
        self._step_1_days = step_1_days
        self._step_2_days = step_2_days
        self._step_3_days = step_3_days
        self._prefix = key_prefix
        self._clock = clock or (lambda: datetime.now(UTC))

    async def handle_button_action(self, event: NormalizedInboundEvent) -> OutboundCard | None:
        """Process `fup_send` or `fup_skip` button taps and return updated OutboundCard."""
        action_id = (event.action_id or "").strip().lower()
        if action_id not in _FOLLOWUP_ACTION_IDS:
            return None

        raw_value = (event.action_value or "").strip()
        if ":" not in raw_value:
            return None
        thread_id_str, step_str = raw_value.split(":", 1)
        try:
            thread_uuid = uuid.UUID(thread_id_str.strip())
            step = int(step_str.strip())
            user_uuid = uuid.UUID(event.tenant_id)
        except ValueError:
            return None

        pending_key = _pending_hitl_key(str(thread_uuid), step, key_prefix=self._prefix)
        raw_pending = await self._redis.get(pending_key)
        proposal = PendingFollowUpProposal.model_validate_json(raw_pending) if raw_pending else None

        if event.workspace_id:
            ws_uuid = uuid.UUID(event.workspace_id)
        elif proposal is not None and proposal.user_id == str(user_uuid):
            ws_uuid = uuid.UUID(proposal.workspace_id)
        else:
            async with self._sessions.acquire() as session:
                ws = await WorkspaceRepository(session).get_default_workspace(user_uuid)
                ws_uuid = ws.id

        try:
            async with self._sessions.acquire() as session:
                thread, startup, _ = await ApplicationLedgerRepository(
                    session
                ).get_thread_with_history(
                    user_id=user_uuid,
                    workspace_id=ws_uuid,
                    thread_id=thread_uuid,
                )
                company_name = startup.company_name
                thread_status = thread.status
                current_step = thread.followup_step
        except TenantAccessError:
            return None

        if thread_status != EmailThreadStatus.ACTIVE.value or current_step >= step:
            await self._redis.delete(pending_key)
            return OutboundCard(
                card_id=f"fup_closed_{thread_uuid}_{step}",
                channel=event.channel,
                chat_id=event.chat_id,
                thread_id=event.thread_id,
                target_message_id=event.message_id,
                external_team_id=event.external_team_id,
                title=f"Follow-Up Closed: {company_name}",
                body=f"Thread for {company_name} is already {thread_status} (step {current_step}).",
            )

        now = self._clock()
        if action_id == FollowUpActionId.SKIP_FOLLOWUP.value:
            next_at = compute_next_followup_at(
                now,
                completed_step=step,
                step_1_days=self._step_1_days,
                step_2_days=self._step_2_days,
                step_3_days=self._step_3_days,
            )
            async with self._sessions.acquire() as session:
                await ApplicationLedgerRepository(session).advance_thread_without_send(
                    user_id=user_uuid,
                    workspace_id=ws_uuid,
                    thread_id=thread_uuid,
                    next_followup_at=next_at,
                )
            await self._redis.delete(pending_key)
            return OutboundCard(
                card_id=f"fup_skipped_{thread_uuid}_{step}",
                channel=event.channel,
                chat_id=event.chat_id,
                thread_id=event.thread_id,
                target_message_id=event.message_id,
                external_team_id=event.external_team_id,
                title=f"Skipped Follow-Up #{step}: {company_name}",
                body=f"Skipped Follow-Up #{step} for {company_name}.",
            )

        followup = (
            proposal.followup
            if proposal is not None and proposal.user_id == str(user_uuid)
            else await self._engine.generate_for_thread(
                user_id=user_uuid,
                workspace_id=ws_uuid,
                thread_id=thread_uuid,
            )
        )
        try:
            outcome = await self._send_queue.enqueue_followup(
                followup,
                user_id=user_uuid,
                workspace_id=ws_uuid,
                now=now,
            )
        except (GmailCredentialsMissingError, GmailAuthRevokedError):
            return build_followup_preview_card(
                followup,
                channel=event.channel,
                chat_id=event.chat_id,
                thread_id=event.thread_id,
                external_team_id=event.external_team_id,
                target_message_id=event.message_id,
                notice="Connect your Gmail account via OAuth before queuing this follow-up.",
            )

        if outcome.status == "QUOTA_EXCEEDED":
            return build_followup_preview_card(
                followup,
                channel=event.channel,
                chat_id=event.chat_id,
                thread_id=event.thread_id,
                external_team_id=event.external_team_id,
                target_message_id=event.message_id,
                notice=outcome.reason or "Daily warm-up limit reached. Try again tomorrow.",
            )

        await self._redis.delete(pending_key)
        return OutboundCard(
            card_id=f"fup_queued_{thread_uuid}_{step}",
            channel=event.channel,
            chat_id=event.chat_id,
            thread_id=event.thread_id,
            target_message_id=event.message_id,
            external_team_id=event.external_team_id,
            title=f"Queued Follow-Up #{step}: {company_name}",
            body=(
                f"Queued Follow-Up #{step} to {followup.recipient_email} in-thread.\n"
                f"Subject: {followup.subject}"
            ),
            footer=f"Thread: {followup.gmail_thread_id}",
        )
