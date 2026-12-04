"""LangGraph durable HITL approval workflow for zero-slop email drafting (Part 7)."""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Awaitable, Callable
from typing import Any, Literal, TypedDict

import httpx
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore
from langgraph.types import Command, interrupt
from pydantic import ValidationError

from app.agents.context import (
    TenantRuntimeContext,
    build_tenant_runnable_config,
    extract_tenant_context,
)
from app.agents.profile_manager import AsyncSessionProvider, ProfilePersistenceService
from app.core.config import Settings
from app.core.logging import get_logger
from app.db.repositories import (
    ApplicationLedgerRepository,
    EmailTypeRepository,
    TenantAccessError,
    WorkspaceRepository,
)
from app.domain.agent import ProfilePatch
from app.domain.channels import ChannelType, OutboundCard
from app.domain.drafting import (
    ApprovedSendPayload,
    ClassifiedFeedback,
    GeneratedDraft,
    HITLActionId,
    HITLDecisionKind,
    HITLReviewOutcome,
    MicroAuditHook,
    build_draft_preview_card,
    default_playbook_slug_for_mode,
    filter_playbooks_for_product,
    is_playbook_allowed_for_product,
    sanitize_plain_body,
)
from app.domain.enums import LeadStatus, ProductLine, RuleCategory, WorkspaceMode
from app.memory.distiller import OpenAICompatibleJSONClient, StructuredJSONClient
from app.memory.store import TenantMemoryStore
from app.services.drafter import ZeroSlopDrafterService
from app.services.gmail_sender import GmailAuthRevokedError, GmailCredentialsMissingError
from app.services.send_queue import WarmupQuotaExceededError

logger = get_logger(__name__)

SendDispatcher = Callable[[ApprovedSendPayload], Awaitable[None]]


class ReviewSessionNotFoundError(LookupError):
    """Raised when attempting to resume or update a lead HITL session that was never started."""


def _assert_state_tenant(state: OutreachHITLState, ctx: TenantRuntimeContext) -> None:
    if state.get("user_id") != str(ctx.user_id) or state.get("workspace_id") != str(
        ctx.workspace_id
    ):
        raise TenantAccessError("RunnableConfig tenant context mismatch on HITL draft thread.")


_CLASSIFIER_SYSTEM_PROMPT = """You classify a user's plain-English or voice feedback on a cold \
email draft into one exact HITL action.

Allowed `intent` values:
- "SEND_FOUNDER": User approves sending to the primary/founder recipient (e.g., "send it", \
"looks good", "ship it", "send to founder").
- "SEND_COMPANY": User asks to send to the company/team fallback email instead.
- "EDIT_ONE_OFF": User wants to adjust ONLY THIS draft (e.g., "shorter and mention my Go \
project", "make the opener sharper", "change subject"). Put instruction in `edit_instruction`.
- "SAVE_GLOBAL_RULE": User states a persistent preference/rule for ALL future emails (e.g., \
"never say hope you're well", "always keep emails under 4 lines", "change my sign-off to ...", \
"from now on use a casual tone"). Populate `rule_category` ("tone" | "length" | "exclusions" | \
"cta_style" | "sign_off" | "attach_resume_pdf") and `rule_value`.
- "SWITCH_EMAIL_TYPE": User asks to switch to a different playbook (populate \
`target_email_type_slug` from the available slugs list).
- "TOGGLE_RESUME": User asks to attach, include, remove, or toggle the resume PDF attachment.
- "SKIP": User wants to skip/pass on this lead.

Return ONLY valid JSON matching:
{{
  "intent": "<allowed intent>",
  "edit_instruction": "<string or null>",
  "rule_category": "<rule category or null>",
  "rule_value": "<string or null>",
  "target_email_type_slug": "<slug or null>",
  "confidence": 0.95,
  "rationale": "<short reason>"
}}"""


class OutreachHITLState(TypedDict):
    """Durable LangGraph checkpoint state keyed by thread_id = f'lead_{lead_id}'."""

    user_id: str
    workspace_id: str
    lead_id: str
    channel: str
    chat_id: str
    channel_thread_id: str | None
    external_team_id: str | None
    target_message_id: str | None
    email_type_slug: str
    attach_resume_pdf: bool
    one_off_edit_instruction: str | None
    cached_hook: dict[str, Any] | None
    current_draft: dict[str, Any] | None
    preview_card: dict[str, Any] | None
    pending_feedback: Any
    classified_feedback: dict[str, Any] | None
    confirmation_echoes: list[str]
    notice: str | None
    approved_send: dict[str, Any] | None
    status: str
    revision_count: int


def _strip_code_fences(raw: str) -> str:
    cleaned = raw.strip()
    match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", cleaned, flags=re.DOTALL | re.IGNORECASE)
    if match:
        return match.group(1).strip()
    return cleaned


def _infer_rule_category_and_value(text: str) -> tuple[RuleCategory, str]:
    lowered = text.lower().strip()

    signoff_match = re.search(
        r"(?:sign[\s-]?off|signature)\s*(?:to\s*[:=]?|as\s*[:=]?|=|:)\s*(.+)$",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if signoff_match:
        return RuleCategory.SIGN_OFF, signoff_match.group(1).strip().strip("\"'")

    if any(kw in lowered for kw in ("never ", "don't say", "do not say", "avoid ", "exclude ")):
        return RuleCategory.EXCLUSIONS, text.strip()

    if any(
        kw in lowered for kw in ("under ", "max ", "lines", "words", "shorter", "concise", "brief")
    ):
        return RuleCategory.LENGTH, text.strip()

    if any(kw in lowered for kw in ("cta", "call to action", "ask for", "ending question")):
        return RuleCategory.CTA_STYLE, text.strip()

    if "resume" in lowered and any(kw in lowered for kw in ("always", "never", "default")):
        val = "false" if any(neg in lowered for neg in ("never", "don't", "no ")) else "true"
        return RuleCategory.ATTACH_RESUME_PDF, val

    return RuleCategory.TONE, text.strip()


class HITLFeedbackClassifier:
    """Routes channel button taps and voice/text replies into structured HITL decisions."""

    def __init__(self, llm_client: StructuredJSONClient | None = None) -> None:
        self._llm = llm_client

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> HITLFeedbackClassifier:
        """Build HITLFeedbackClassifier wired to the budget `router_model` tier."""
        api_key = settings.openai_api_key.get_secret_value() if settings.openai_api_key else None
        client: StructuredJSONClient | None = None
        if api_key and api_key.strip():
            client = OpenAICompatibleJSONClient(
                api_key=api_key,
                model=settings.router_model,
                base_url=settings.openai_base_url,
                http_client=http_client,
                timeout_seconds=15.0,
            )
        return cls(llm_client=client)

    def _classify_button(
        self,
        action_id: str,
        action_value: str,
    ) -> ClassifiedFeedback | None:
        normalized_id = action_id.strip().lower()
        if normalized_id == HITLActionId.SEND_FOUNDER.value:
            return ClassifiedFeedback(
                intent=HITLDecisionKind.SEND_FOUNDER,
                raw_input=f"button:{action_id}",
                rationale="User clicked Send to Founder.",
            )
        if normalized_id == HITLActionId.SEND_COMPANY.value:
            return ClassifiedFeedback(
                intent=HITLDecisionKind.SEND_COMPANY,
                raw_input=f"button:{action_id}",
                rationale="User clicked Send to Company.",
            )
        if normalized_id == HITLActionId.TOGGLE_RESUME.value:
            return ClassifiedFeedback(
                intent=HITLDecisionKind.TOGGLE_RESUME,
                raw_input=f"button:{action_id}",
                rationale="User clicked Toggle Resume PDF.",
            )
        if normalized_id == HITLActionId.SKIP.value:
            return ClassifiedFeedback(
                intent=HITLDecisionKind.SKIP,
                raw_input=f"button:{action_id}",
                rationale="User clicked Skip.",
            )
        if normalized_id == HITLActionId.SWITCH_PLAYBOOK.value:
            target_slug: str | None = None
            if ":" in action_value:
                _, maybe_slug = action_value.split(":", 1)
                target_slug = maybe_slug.strip().lower() or None
            return ClassifiedFeedback(
                intent=HITLDecisionKind.SWITCH_EMAIL_TYPE,
                raw_input=f"button:{action_id}",
                target_email_type_slug=target_slug,
                rationale="User clicked Switch Playbook.",
            )
        return None

    def _deterministic_classify_text(
        self,
        text: str,
        *,
        available_slugs: list[str],
    ) -> ClassifiedFeedback:
        cleaned = text.strip()
        lowered = re.sub(r"[.!?\s]+$", "", cleaned.lower())

        # 1. Explicit company-email send (guarded against negations like "don't send to company")
        if not lowered.startswith(("don't ", "do not ", "never ")) and any(
            phrase in lowered for phrase in ("send to company", "use company email", "send company")
        ):
            return ClassifiedFeedback(
                intent=HITLDecisionKind.SEND_COMPANY,
                raw_input=cleaned,
                rationale="Matched company send directive.",
            )

        # 2. Explicit founder send approval
        if lowered in {
            "send",
            "send it",
            "send now",
            "send to founder",
            "looks good",
            "looks great",
            "lgtm",
            "approve",
            "approved",
            "ship it",
            "go ahead",
            "yes send",
            "yes",
        } or lowered.startswith(("send it", "send to founder", "approve and send")):
            return ClassifiedFeedback(
                intent=HITLDecisionKind.SEND_FOUNDER,
                raw_input=cleaned,
                rationale="Matched send approval phrase.",
            )

        # 3. Skip
        if lowered in {"skip", "skip it", "pass", "ignore", "next", "don't send", "do not send"}:
            return ClassifiedFeedback(
                intent=HITLDecisionKind.SKIP,
                raw_input=cleaned,
                rationale="Matched skip phrase.",
            )

        # 4. Global rule ("Rules That Replace") BEFORE one-off edits
        global_prefixes = (
            "never ",
            "always ",
            "from now on",
            "keep all emails",
            "for all emails",
            "for future emails",
            "change my sign-off",
            "change my signoff",
            "set my sign-off",
            "set my signoff",
            "update my sign-off",
            "set tone to",
            "global rule:",
        )
        if lowered.startswith(global_prefixes) or any(
            kw in lowered
            for kw in (
                "for all future",
                "from now on",
                "always keep emails",
                "never say ",
                "never mention ",
                "change my sign-off",
                "change my signoff",
            )
        ):
            category, value = _infer_rule_category_and_value(cleaned)
            return ClassifiedFeedback(
                intent=HITLDecisionKind.SAVE_GLOBAL_RULE,
                raw_input=cleaned,
                rule_category=category,
                rule_value=value,
                rationale=f"Matched global rule directive ({category.value}).",
            )

        # 5. Toggle resume PDF
        if "resume" in lowered and any(
            kw in lowered
            for kw in ("attach", "include", "toggle", "remove", "without", "drop", "add")
        ):
            return ClassifiedFeedback(
                intent=HITLDecisionKind.TOGGLE_RESUME,
                raw_input=cleaned,
                rationale="Matched resume toggle request.",
            )

        # 6. Switch email playbook
        if any(
            kw in lowered
            for kw in (
                "switch to",
                "switch playbook",
                "change playbook",
                "use playbook",
                "email type",
            )
        ):
            matched_slug: str | None = None
            norm_lower = lowered.replace("-", " ").replace("_", " ")
            for slug in available_slugs:
                slug_phrase = slug.replace("_", " ")
                if slug in lowered or slug_phrase in norm_lower:
                    matched_slug = slug
                    break
            return ClassifiedFeedback(
                intent=HITLDecisionKind.SWITCH_EMAIL_TYPE,
                raw_input=cleaned,
                target_email_type_slug=matched_slug,
                rationale="Matched playbook switch request.",
            )

        # 7. Default: one-off draft edit instruction
        return ClassifiedFeedback(
            intent=HITLDecisionKind.EDIT_ONE_OFF,
            raw_input=cleaned,
            edit_instruction=cleaned,
            rationale="Treated as one-off draft revision instruction.",
        )

    async def classify(
        self,
        feedback: Any,
        *,
        available_slugs: list[str],
    ) -> ClassifiedFeedback:
        """Classify a button payload, ClassifiedFeedback dict, or voice/text string."""
        if isinstance(feedback, ClassifiedFeedback):
            return feedback

        if isinstance(feedback, dict):
            if feedback.get("kind") == "button" or "action_id" in feedback:
                btn_result = self._classify_button(
                    str(feedback.get("action_id") or ""),
                    str(feedback.get("action_value") or ""),
                )
                if btn_result is not None:
                    return btn_result
            if "intent" in feedback:
                return ClassifiedFeedback.model_validate(feedback)
            text = str(feedback.get("text") or feedback.get("raw_input") or "").strip()
        else:
            text = str(feedback or "").strip()

        if not text:
            return ClassifiedFeedback(
                intent=HITLDecisionKind.EDIT_ONE_OFF,
                raw_input="",
                edit_instruction="Make it slightly tighter.",
                rationale="Empty feedback fallback.",
            )

        deterministic = self._deterministic_classify_text(text, available_slugs=available_slugs)
        # Fast-path unambiguous single-word or exact button/send/skip/global commands
        if self._llm is None or deterministic.intent in {
            HITLDecisionKind.SEND_FOUNDER,
            HITLDecisionKind.SEND_COMPANY,
            HITLDecisionKind.SKIP,
            HITLDecisionKind.TOGGLE_RESUME,
        }:
            return deterministic

        try:
            user_prompt = (
                f"Available playbook slugs: {', '.join(available_slugs)}\nUser feedback: {text}"
            )
            raw_json = await self._llm.complete_json(
                system_prompt=_CLASSIFIER_SYSTEM_PROMPT,
                user_prompt=user_prompt,
            )
            parsed = ClassifiedFeedback.model_validate(
                {**json.loads(_strip_code_fences(raw_json)), "raw_input": text}
            )
            if parsed.intent == HITLDecisionKind.SAVE_GLOBAL_RULE and (
                parsed.rule_category is None or not parsed.rule_value
            ):
                cat, val = _infer_rule_category_and_value(text)
                parsed = parsed.model_copy(update={"rule_category": cat, "rule_value": val})
            if parsed.intent == HITLDecisionKind.EDIT_ONE_OFF and not parsed.edit_instruction:
                parsed = parsed.model_copy(update={"edit_instruction": text})
            return parsed
        except (ValueError, ValidationError, Exception) as exc:
            logger.warning("hitl_classifier_llm_fallback", error_type=type(exc).__name__)
            return deterministic


def _next_playbook_slug(current_slug: str, available_slugs: list[str]) -> str:
    if not available_slugs:
        return current_slug
    if current_slug not in available_slugs:
        return available_slugs[0]
    idx = available_slugs.index(current_slug)
    return available_slugs[(idx + 1) % len(available_slugs)]


def build_outreach_hitl_graph(
    *,
    drafter: ZeroSlopDrafterService,
    persistence: ProfilePersistenceService,
    session_provider: AsyncSessionProvider,
    classifier: HITLFeedbackClassifier,
    send_dispatcher: SendDispatcher | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    store: BaseStore | None = None,
    product_line: ProductLine = ProductLine.ALL,
    resume_tailoring_enabled: bool = True,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """Compile the durable HITL outreach approval graph (zero `while True` around `interrupt()`)."""

    async def draft_node(
        state: OutreachHITLState,
        config: RunnableConfig,
    ) -> dict[str, Any]:
        ctx = extract_tenant_context(config)
        _assert_state_tenant(state, ctx)

        lead_uuid = uuid.UUID(state["lead_id"])
        cached_hook_raw = state.get("cached_hook")
        cached_hook = (
            MicroAuditHook.model_validate(cached_hook_raw)
            if isinstance(cached_hook_raw, dict)
            else None
        )
        prev_draft_raw = state.get("current_draft")
        prev_body = (
            str(prev_draft_raw.get("body_without_signoff") or "")
            if isinstance(prev_draft_raw, dict)
            else None
        )

        attach_resume = bool(state.get("attach_resume_pdf")) if resume_tailoring_enabled else False
        draft = await drafter.draft_for_lead(
            user_id=ctx.user_id,
            workspace_id=ctx.workspace_id,
            lead_id=lead_uuid,
            email_type_slug=state.get("email_type_slug") or None,
            attach_resume_pdf=attach_resume,
            one_off_edit_instruction=state.get("one_off_edit_instruction"),
            previous_body=prev_body,
            cached_hook=cached_hook,
        )

        preview_card = build_draft_preview_card(
            draft,
            channel=ChannelType(state["channel"]),
            chat_id=state["chat_id"],
            thread_id=state.get("channel_thread_id"),
            external_team_id=state.get("external_team_id"),
            target_message_id=state.get("target_message_id"),
            confirmation_echoes=list(state.get("confirmation_echoes") or []),
            notice=state.get("notice"),
            include_resume_toggle=resume_tailoring_enabled,
        )

        return {
            "email_type_slug": draft.email_type_slug,
            "attach_resume_pdf": draft.attach_resume_pdf,
            "one_off_edit_instruction": None,
            "cached_hook": (
                draft.micro_audit_hook.model_dump(mode="json")
                if draft.micro_audit_hook is not None
                else None
            ),
            "current_draft": draft.model_dump(mode="json"),
            "preview_card": preview_card.model_dump(mode="json"),
            "notice": None,
            "status": "AWAITING_REVIEW",
            "revision_count": int(state.get("revision_count") or 0) + 1,
        }

    async def review_interrupt_node(
        state: OutreachHITLState,
        config: RunnableConfig,
    ) -> dict[str, Any]:
        ctx = extract_tenant_context(config)
        _assert_state_tenant(state, ctx)
        # Pure side-effect-free node: replays cleanly from the top on Command(resume=...).
        decision = interrupt(
            {
                "lead_id": state["lead_id"],
                "draft": state.get("current_draft"),
                "preview_card": state.get("preview_card"),
                "confirmation_echoes": list(state.get("confirmation_echoes") or []),
                "revision_count": state.get("revision_count", 1),
            }
        )
        return {"pending_feedback": decision}

    async def classify_feedback_node(
        state: OutreachHITLState,
        config: RunnableConfig,
    ) -> dict[str, Any]:
        ctx = extract_tenant_context(config)
        _assert_state_tenant(state, ctx)
        async with session_provider.acquire() as session:
            playbooks = await EmailTypeRepository(session).list_playbooks(
                user_id=ctx.user_id,
                workspace_id=ctx.workspace_id,
            )
        filtered = filter_playbooks_for_product(playbooks, product_line)
        available_slugs = [pb.slug for pb in filtered]
        classified = await classifier.classify(
            state.get("pending_feedback"),
            available_slugs=available_slugs,
        )
        if not resume_tailoring_enabled and classified.intent == HITLDecisionKind.TOGGLE_RESUME:
            classified = ClassifiedFeedback(
                intent=HITLDecisionKind.EDIT_ONE_OFF,
                raw_input=classified.raw_input,
                edit_instruction="Keep the draft focused on concrete product proof.",
                rationale="Resume PDF toggle is disabled on this product.",
            )
        return {"classified_feedback": classified.model_dump(mode="json")}

    def route_feedback(state: OutreachHITLState) -> str:
        raw = state.get("classified_feedback") or {}
        intent = HITLDecisionKind(raw.get("intent", HITLDecisionKind.EDIT_ONE_OFF.value))
        mapping = {
            HITLDecisionKind.EDIT_ONE_OFF: "apply_one_off_edit_node",
            HITLDecisionKind.SAVE_GLOBAL_RULE: "update_global_rule_node",
            HITLDecisionKind.SWITCH_EMAIL_TYPE: "switch_email_type_node",
            HITLDecisionKind.TOGGLE_RESUME: "toggle_resume_node",
            HITLDecisionKind.SEND_FOUNDER: "dispatch_send_node",
            HITLDecisionKind.SEND_COMPANY: "dispatch_send_node",
            HITLDecisionKind.SKIP: "skip_lead_node",
        }
        return mapping[intent]

    async def apply_one_off_edit_node(
        state: OutreachHITLState,
        config: RunnableConfig,
    ) -> dict[str, Any]:
        ctx = extract_tenant_context(config)
        _assert_state_tenant(state, ctx)
        classified = ClassifiedFeedback.model_validate(state["classified_feedback"])
        instruction = (classified.edit_instruction or classified.raw_input).strip()
        return {
            "one_off_edit_instruction": instruction or "Refine the draft concisely.",
            "confirmation_echoes": [],
            "notice": None,
        }

    async def update_global_rule_node(
        state: OutreachHITLState,
        config: RunnableConfig,
    ) -> dict[str, Any]:
        ctx = extract_tenant_context(config)
        _assert_state_tenant(state, ctx)
        classified = ClassifiedFeedback.model_validate(state["classified_feedback"])
        category = classified.rule_category or RuleCategory.TONE
        value = (classified.rule_value or classified.raw_input).strip()

        patch: ProfilePatch
        if category == RuleCategory.SIGN_OFF:
            patch = ProfilePatch(sign_off=value)
        elif category == RuleCategory.ATTACH_RESUME_PDF:
            attach = value.lower() in {"1", "true", "yes", "on", "attach", "enabled"}
            patch = ProfilePatch(
                writing_rules={RuleCategory.ATTACH_RESUME_PDF: str(attach).lower()}
            )
        else:
            patch = ProfilePatch(writing_rules={category: value})

        _, echoes, _ = await persistence.apply_patch(ctx, patch)
        echo_lines = [echo.confirmation_line for echo in echoes]
        updates: dict[str, Any] = {
            "confirmation_echoes": echo_lines,
            "notice": None,
        }
        if category == RuleCategory.ATTACH_RESUME_PDF:
            updates["attach_resume_pdf"] = value.lower() in {
                "1",
                "true",
                "yes",
                "on",
                "attach",
                "enabled",
            }
        return updates

    async def switch_email_type_node(
        state: OutreachHITLState,
        config: RunnableConfig,
    ) -> dict[str, Any]:
        ctx = extract_tenant_context(config)
        _assert_state_tenant(state, ctx)
        classified = ClassifiedFeedback.model_validate(state["classified_feedback"])
        async with session_provider.acquire() as session:
            playbooks = await EmailTypeRepository(session).list_playbooks(
                user_id=ctx.user_id,
                workspace_id=ctx.workspace_id,
            )
        filtered = filter_playbooks_for_product(playbooks, product_line)
        available_slugs = [pb.slug for pb in filtered]
        target = classified.target_email_type_slug
        if target and target in available_slugs:
            new_slug = target
        else:
            new_slug = _next_playbook_slug(state.get("email_type_slug") or "", available_slugs)

        return {
            "email_type_slug": new_slug,
            "confirmation_echoes": [f"Switched playbook for this draft to '{new_slug}'."],
            "notice": None,
        }

    async def toggle_resume_node(
        state: OutreachHITLState,
        config: RunnableConfig,
    ) -> dict[str, Any]:
        ctx = extract_tenant_context(config)
        _assert_state_tenant(state, ctx)
        classified = ClassifiedFeedback.model_validate(state["classified_feedback"])
        lowered = classified.raw_input.lower()
        current_attach = bool(state.get("attach_resume_pdf"))
        if any(kw in lowered for kw in ("without", "remove", "drop", "no resume", "off")):
            new_attach = False
        elif (
            any(kw in lowered for kw in ("attach", "include", "add", "on"))
            and "toggle" not in lowered
        ):
            new_attach = True
        else:
            new_attach = not current_attach

        draft = GeneratedDraft.model_validate(state["current_draft"])
        updated_draft = draft.model_copy(update={"attach_resume_pdf": new_attach})
        echo = f"Resume PDF attachment {'enabled' if new_attach else 'disabled'} for this draft."
        updated_card = build_draft_preview_card(
            updated_draft,
            channel=ChannelType(state["channel"]),
            chat_id=state["chat_id"],
            thread_id=state.get("channel_thread_id"),
            external_team_id=state.get("external_team_id"),
            target_message_id=state.get("target_message_id"),
            confirmation_echoes=[echo],
        )
        return {
            "attach_resume_pdf": new_attach,
            "current_draft": updated_draft.model_dump(mode="json"),
            "preview_card": updated_card.model_dump(mode="json"),
            "confirmation_echoes": [echo],
            "notice": None,
        }

    async def dispatch_send_node(
        state: OutreachHITLState,
        config: RunnableConfig,
    ) -> dict[str, Any]:
        ctx = extract_tenant_context(config)
        _assert_state_tenant(state, ctx)
        classified = ClassifiedFeedback.model_validate(state["classified_feedback"])
        draft = GeneratedDraft.model_validate(state["current_draft"])

        target_kind: Literal["founder", "company"] = "founder"
        recipient_email = draft.recipient_email
        if classified.intent == HITLDecisionKind.SEND_COMPANY:
            if not draft.company_email:
                notice = (
                    "No verified company fallback email is on file for this startup; "
                    "draft remains paused for review."
                )
                updated_card = build_draft_preview_card(
                    draft,
                    channel=ChannelType(state["channel"]),
                    chat_id=state["chat_id"],
                    thread_id=state.get("channel_thread_id"),
                    external_team_id=state.get("external_team_id"),
                    target_message_id=state.get("target_message_id"),
                    notice=notice,
                    include_resume_toggle=resume_tailoring_enabled,
                )
                return {
                    "preview_card": updated_card.model_dump(mode="json"),
                    "notice": notice,
                    "status": "AWAITING_REVIEW",
                }
            target_kind = "company"
            recipient_email = draft.company_email

        clean_plain_body = sanitize_plain_body(draft.plain_body)
        payload = ApprovedSendPayload(
            lead_id=draft.lead_id,
            user_id=str(ctx.user_id),
            workspace_id=str(ctx.workspace_id),
            startup_id=draft.startup_id,
            company_name=draft.company_name,
            recipient_email=recipient_email,
            target_kind=target_kind,
            email_source=draft.email_source,
            subject=draft.subject,
            plain_body=clean_plain_body,
            proof_ids_used=list(draft.proof_ids_used),
            attach_resume_pdf=(
                bool(state.get("attach_resume_pdf")) if resume_tailoring_enabled else False
            ),
            email_type_slug=draft.email_type_slug,
        )
        if send_dispatcher is not None:
            try:
                await send_dispatcher(payload)
            except (
                WarmupQuotaExceededError,
                GmailCredentialsMissingError,
                GmailAuthRevokedError,
            ) as exc:
                notice = str(exc)
                updated_card = build_draft_preview_card(
                    draft,
                    channel=ChannelType(state["channel"]),
                    chat_id=state["chat_id"],
                    thread_id=state.get("channel_thread_id"),
                    external_team_id=state.get("external_team_id"),
                    target_message_id=state.get("target_message_id"),
                    notice=notice,
                    include_resume_toggle=resume_tailoring_enabled,
                )
                return {
                    "preview_card": updated_card.model_dump(mode="json"),
                    "notice": notice,
                    "status": "AWAITING_REVIEW",
                }

        return {
            "approved_send": payload.model_dump(mode="json"),
            "status": "APPROVED_FOR_SEND",
            "notice": None,
        }

    def route_after_dispatch(state: OutreachHITLState) -> str:
        if state.get("status") == "APPROVED_FOR_SEND":
            return END
        return "review_interrupt_node"

    async def skip_lead_node(
        state: OutreachHITLState,
        config: RunnableConfig,
    ) -> dict[str, Any]:
        ctx = extract_tenant_context(config)
        _assert_state_tenant(state, ctx)
        async with session_provider.acquire() as session:
            await ApplicationLedgerRepository(session).update_lead_status(
                user_id=ctx.user_id,
                workspace_id=ctx.workspace_id,
                lead_id=uuid.UUID(state["lead_id"]),
                status=LeadStatus.SKIPPED,
            )
        return {
            "status": "SKIPPED",
            "approved_send": None,
            "notice": None,
        }

    graph = StateGraph(OutreachHITLState)
    graph.add_node("draft_node", draft_node)
    graph.add_node("review_interrupt_node", review_interrupt_node)
    graph.add_node("classify_feedback_node", classify_feedback_node)
    graph.add_node("apply_one_off_edit_node", apply_one_off_edit_node)
    graph.add_node("update_global_rule_node", update_global_rule_node)
    graph.add_node("switch_email_type_node", switch_email_type_node)
    graph.add_node("toggle_resume_node", toggle_resume_node)
    graph.add_node("dispatch_send_node", dispatch_send_node)
    graph.add_node("skip_lead_node", skip_lead_node)

    graph.add_edge(START, "draft_node")
    graph.add_edge("draft_node", "review_interrupt_node")
    graph.add_edge("review_interrupt_node", "classify_feedback_node")
    graph.add_conditional_edges(
        "classify_feedback_node",
        route_feedback,
        {
            "apply_one_off_edit_node": "apply_one_off_edit_node",
            "update_global_rule_node": "update_global_rule_node",
            "switch_email_type_node": "switch_email_type_node",
            "toggle_resume_node": "toggle_resume_node",
            "dispatch_send_node": "dispatch_send_node",
            "skip_lead_node": "skip_lead_node",
        },
    )
    graph.add_edge("apply_one_off_edit_node", "draft_node")
    graph.add_edge("update_global_rule_node", "draft_node")
    graph.add_edge("switch_email_type_node", "draft_node")
    graph.add_edge("toggle_resume_node", "review_interrupt_node")
    graph.add_conditional_edges(
        "dispatch_send_node",
        route_after_dispatch,
        {END: END, "review_interrupt_node": "review_interrupt_node"},
    )
    graph.add_edge("skip_lead_node", END)

    return graph.compile(checkpointer=checkpointer, store=store)


class OutreachHITLService:
    """Application orchestrator starting and resuming durable LangGraph HITL draft reviews."""

    def __init__(
        self,
        *,
        drafter: ZeroSlopDrafterService,
        raw_store: BaseStore,
        session_provider: AsyncSessionProvider,
        checkpointer: BaseCheckpointSaver[Any],
        classifier: HITLFeedbackClassifier | None = None,
        send_dispatcher: SendDispatcher | None = None,
        product_line: ProductLine = ProductLine.ALL,
        resume_tailoring_enabled: bool = True,
        allowed_workspace_mode: WorkspaceMode | None = None,
    ) -> None:
        self._drafter = drafter
        self._store = raw_store
        self._memory = TenantMemoryStore(raw_store)
        self._sessions = session_provider
        self._product_line = product_line
        self._resume_tailoring_enabled = resume_tailoring_enabled
        self._allowed_workspace_mode = allowed_workspace_mode
        self._persistence = ProfilePersistenceService(
            memory_store=self._memory,
            session_provider=session_provider,
            allowed_workspace_mode=allowed_workspace_mode,
        )
        self._classifier = classifier or HITLFeedbackClassifier()
        self._graph = build_outreach_hitl_graph(
            drafter=drafter,
            persistence=self._persistence,
            session_provider=session_provider,
            classifier=self._classifier,
            send_dispatcher=send_dispatcher,
            checkpointer=checkpointer,
            store=raw_store,
            product_line=product_line,
            resume_tailoring_enabled=resume_tailoring_enabled,
        )

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        raw_store: BaseStore,
        session_provider: AsyncSessionProvider,
        checkpointer: BaseCheckpointSaver[Any],
        send_dispatcher: SendDispatcher | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> OutreachHITLService:
        """Build OutreachHITLService with model-tier routing from Settings."""
        memory_store = TenantMemoryStore(raw_store)
        drafter = ZeroSlopDrafterService.from_settings(
            settings,
            session_provider=session_provider,
            memory_store=memory_store,
            http_client=http_client,
        )
        classifier = HITLFeedbackClassifier.from_settings(settings, http_client=http_client)
        return cls(
            drafter=drafter,
            raw_store=raw_store,
            session_provider=session_provider,
            checkpointer=checkpointer,
            classifier=classifier,
            send_dispatcher=send_dispatcher,
            product_line=settings.product_line,
            resume_tailoring_enabled=(
                settings.resume_tailoring_enabled
                and settings.product_line != ProductLine.PRODUCT_MARKETER
            ),
            allowed_workspace_mode=settings.allowed_workspace_mode,
        )

    @staticmethod
    def thread_id_for_lead(lead_id: uuid.UUID | str) -> str:
        """Canonical LangGraph checkpoint thread ID for a lead review."""
        return f"lead_{lead_id}"

    async def start_review(
        self,
        *,
        user_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str | None = None,
        lead_id: uuid.UUID | str,
        channel: ChannelType = ChannelType.SLACK,
        chat_id: str,
        channel_thread_id: str | None = None,
        external_team_id: str | None = None,
        email_type_slug: str | None = None,
        attach_resume_pdf: bool | None = None,
    ) -> HITLReviewOutcome:
        """Generate initial zero-slop draft and pause durably at review_interrupt_node."""
        user_uuid = uuid.UUID(str(user_id))
        lead_uuid = uuid.UUID(str(lead_id))
        if workspace_id is not None:
            ws_uuid = uuid.UUID(str(workspace_id))
        else:
            async with self._sessions.acquire() as session:
                ws = await WorkspaceRepository(session).get_default_workspace(
                    user_uuid, mode=self._allowed_workspace_mode
                )
                ws_uuid = ws.id

        default_thread_id = self.thread_id_for_lead(lead_uuid)
        async with self._sessions.acquire() as session:
            ledger = ApplicationLedgerRepository(session)
            lead = await ledger.get_lead(
                user_id=user_uuid,
                workspace_id=ws_uuid,
                lead_id=lead_uuid,
            )
            if lead is None:
                raise TenantAccessError("Lead not found for authenticated user/workspace.")
            thread_id = lead.langgraph_thread_id or default_thread_id
            if lead.langgraph_thread_id != thread_id:
                await ledger.update_lead_status(
                    user_id=user_uuid,
                    workspace_id=ws_uuid,
                    lead_id=lead_uuid,
                    status=LeadStatus(lead.status),
                    langgraph_thread_id=thread_id,
                )

        config = build_tenant_runnable_config(
            user_id=user_uuid,
            workspace_id=ws_uuid,
            thread_id=thread_id,
        )
        existing_snapshot = await self._graph.aget_state(config)
        if existing_snapshot.values:
            existing_vals = dict(existing_snapshot.values)
            if existing_vals.get("user_id") != str(user_uuid) or existing_vals.get(
                "workspace_id"
            ) != str(ws_uuid):
                raise TenantAccessError("Lead review does not belong to authenticated workspace.")
            if existing_snapshot.next or existing_vals.get("status") in {
                "APPROVED_FOR_SEND",
                "SKIPPED",
            }:
                return self._outcome_from_state(
                    thread_id=thread_id,
                    lead_id=str(lead_uuid),
                    state=existing_vals,
                )

        profile = await self._memory.get_profile(
            user_id=str(user_uuid),
            workspace_id=str(ws_uuid),
        )
        default_slug = default_playbook_slug_for_mode(
            self._allowed_workspace_mode or profile.workspace_mode
        )
        candidate_slug = email_type_slug or profile.active_email_type_slug or default_slug
        resolved_slug = (
            candidate_slug
            if is_playbook_allowed_for_product(candidate_slug, self._product_line)
            else default_slug
        )
        resolved_attach = (
            (
                attach_resume_pdf
                if attach_resume_pdf is not None
                else str(profile.writing_rules.get(RuleCategory.ATTACH_RESUME_PDF, "")).lower()
                in {"1", "true", "yes", "on"}
            )
            if self._resume_tailoring_enabled
            else False
        )

        initial_state: OutreachHITLState = {
            "user_id": str(user_uuid),
            "workspace_id": str(ws_uuid),
            "lead_id": str(lead_uuid),
            "channel": channel.value,
            "chat_id": chat_id,
            "channel_thread_id": channel_thread_id,
            "external_team_id": external_team_id,
            "target_message_id": None,
            "email_type_slug": resolved_slug,
            "attach_resume_pdf": resolved_attach,
            "one_off_edit_instruction": None,
            "cached_hook": None,
            "current_draft": None,
            "preview_card": None,
            "pending_feedback": None,
            "classified_feedback": None,
            "confirmation_echoes": [],
            "notice": None,
            "approved_send": None,
            "status": "AWAITING_REVIEW",
            "revision_count": 0,
        }
        result_state = await self._graph.ainvoke(initial_state, config=config)
        return self._outcome_from_state(
            thread_id=thread_id, lead_id=str(lead_uuid), state=result_state
        )

    async def _get_verified_snapshot(
        self,
        *,
        user_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        lead_id: uuid.UUID | str,
    ) -> tuple[RunnableConfig, str, str, Any]:
        user_uuid = uuid.UUID(str(user_id))
        ws_uuid = uuid.UUID(str(workspace_id))
        lead_uuid = uuid.UUID(str(lead_id))
        async with self._sessions.acquire() as session:
            lead = await ApplicationLedgerRepository(session).get_lead(
                user_id=user_uuid,
                workspace_id=ws_uuid,
                lead_id=lead_uuid,
            )
        thread_id = (
            lead.langgraph_thread_id
            if lead is not None and lead.langgraph_thread_id
            else self.thread_id_for_lead(lead_uuid)
        )
        config = build_tenant_runnable_config(
            user_id=user_uuid,
            workspace_id=ws_uuid,
            thread_id=thread_id,
        )
        snapshot = await self._graph.aget_state(config)
        if not snapshot.values:
            raise ReviewSessionNotFoundError(
                f"No active HITL review session found for lead {lead_uuid}."
            )
        if snapshot.values.get("user_id") != str(user_uuid) or snapshot.values.get(
            "workspace_id"
        ) != str(ws_uuid):
            raise TenantAccessError(
                "Lead review thread does not belong to authenticated user/workspace."
            )
        return config, thread_id, str(lead_uuid), snapshot

    async def resume_review(
        self,
        *,
        user_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        lead_id: uuid.UUID | str,
        decision: Any,
    ) -> HITLReviewOutcome:
        """Resume a paused `lead_{lead_id}` checkpoint via Command(resume=decision)."""
        config, thread_id, lead_str, snapshot = await self._get_verified_snapshot(
            user_id=user_id,
            workspace_id=workspace_id,
            lead_id=lead_id,
        )
        if not snapshot.next:
            return self._outcome_from_state(
                thread_id=thread_id,
                lead_id=lead_str,
                state=dict(snapshot.values),
                already_terminal=True,
            )

        result_state = await self._graph.ainvoke(Command(resume=decision), config=config)
        return self._outcome_from_state(thread_id=thread_id, lead_id=lead_str, state=result_state)

    async def set_preview_message_id(
        self,
        *,
        user_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        lead_id: uuid.UUID | str,
        message_id: str,
    ) -> None:
        """Persist outbound channel message_id on checkpoint state for in-place card edits."""
        config, _thread_id, _lead_str, snapshot = await self._get_verified_snapshot(
            user_id=user_id,
            workspace_id=workspace_id,
            lead_id=lead_id,
        )
        if not snapshot.next:
            return
        await self._graph.aupdate_state(config, {"target_message_id": message_id})

    @staticmethod
    def _outcome_from_state(
        *,
        thread_id: str,
        lead_id: str,
        state: dict[str, Any],
        already_terminal: bool = False,
    ) -> HITLReviewOutcome:
        raw_draft = state.get("current_draft")
        raw_card = state.get("preview_card")
        raw_send = state.get("approved_send")
        raw_classified = state.get("classified_feedback")

        status_raw = str(state.get("status") or "AWAITING_REVIEW")
        resolved_status: Literal["AWAITING_REVIEW", "APPROVED_FOR_SEND", "SKIPPED"]
        if status_raw == "APPROVED_FOR_SEND":
            resolved_status = "APPROVED_FOR_SEND"
        elif status_raw == "SKIPPED":
            resolved_status = "SKIPPED"
        else:
            resolved_status = "AWAITING_REVIEW"

        last_intent: HITLDecisionKind | None = None
        if isinstance(raw_classified, dict) and raw_classified.get("intent"):
            last_intent = HITLDecisionKind(str(raw_classified["intent"]))

        return HITLReviewOutcome(
            thread_id=thread_id,
            lead_id=lead_id,
            status=resolved_status,
            draft=GeneratedDraft.model_validate(raw_draft) if isinstance(raw_draft, dict) else None,
            preview_card=(
                OutboundCard.model_validate(raw_card) if isinstance(raw_card, dict) else None
            ),
            approved_send=(
                ApprovedSendPayload.model_validate(raw_send) if isinstance(raw_send, dict) else None
            ),
            confirmation_echoes=list(state.get("confirmation_echoes") or []),
            last_intent=last_intent,
            already_terminal=already_terminal,
        )
