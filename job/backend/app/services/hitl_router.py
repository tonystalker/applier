"""Channel bridge routing HITL button actions & voice/text replies to OutreachHITLService."""

from __future__ import annotations

import uuid
from abc import ABC, abstractmethod

from pydantic import BaseModel, ConfigDict
from redis.asyncio import Redis

from app.adapters.registry import AdapterRegistry
from app.agents.conversational import ConversationalMemoryAgent
from app.agents.outreach_hitl import OutreachHITLService, ReviewSessionNotFoundError
from app.agents.profile_manager import AsyncSessionProvider
from app.core.logging import get_logger
from app.db.repositories import TenantAccessError, WorkspaceRepository
from app.domain.channels import (
    ChannelType,
    MergedTurn,
    NormalizedInboundEvent,
    OutboundCard,
)
from app.domain.drafting import HITLActionId, HITLReviewOutcome
from app.domain.email_dispatch import FollowUpActionId
from app.domain.enums import WorkspaceMode
from app.domain.inbox_watcher import ReplyBriefActionId
from app.services.channel_identity import ChannelIdentityStore
from app.services.followup_engine import FollowUpApprovalHandler
from app.services.reply_prep import ReplyBriefActionHandler

logger = get_logger(__name__)

_HITL_ACTION_IDS = frozenset(item.value for item in HITLActionId)
_FOLLOWUP_ACTION_IDS = frozenset(item.value for item in FollowUpActionId)
_REPLY_BRIEF_ACTION_IDS = frozenset(item.value for item in ReplyBriefActionId)
_ACTIVE_REVIEW_TTL_SECONDS = 7 * 24 * 3600

_GENERAL_CHAT_PREFIXES = (
    "which ",
    "what ",
    "who ",
    "when ",
    "where ",
    "how many",
    "how about",
    "how's my",
    "hows my",
    "did i ",
    "have i ",
    "show my",
    "list my",
    "check my",
    "search my",
    "find my",
    "tell me",
    "status of",
)


class ActiveReviewPointer(BaseModel):
    """Tracks the currently active HITL draft card for a tenant chat."""

    model_config = ConfigDict(extra="forbid")

    tenant_id: str
    workspace_id: str
    lead_id: str
    channel: ChannelType
    chat_id: str
    message_id: str | None = None


class HITLSessionRegistry(ABC):
    """Abstract store mapping (tenant_id, chat_id) to an active HITL lead review."""

    @abstractmethod
    async def set_active(self, pointer: ActiveReviewPointer) -> None:
        """Record the active HITL lead review for a chat."""

    @abstractmethod
    async def get_active(self, tenant_id: str, chat_id: str) -> ActiveReviewPointer | None:
        """Return the currently active HITL lead review for a chat, if any."""

    @abstractmethod
    async def clear_active(
        self, tenant_id: str, chat_id: str, *, lead_id: str | None = None
    ) -> None:
        """Clear the active HITL pointer (optionally only if lead_id matches)."""


def _active_key(tenant_id: str, chat_id: str) -> str:
    return f"hitl:active:{tenant_id}:{chat_id}"


class RedisHITLSessionRegistry(HITLSessionRegistry):
    """Redis-backed registry for active per-chat HITL draft reviews."""

    def __init__(
        self,
        redis_client: Redis,
        *,
        ttl_seconds: int = _ACTIVE_REVIEW_TTL_SECONDS,
        key_prefix: str = "",
    ) -> None:
        self._redis = redis_client
        self._ttl_seconds = ttl_seconds
        self._prefix = key_prefix

    def _k(self, tenant_id: str, chat_id: str) -> str:
        return f"{self._prefix}{_active_key(tenant_id, chat_id)}"

    async def set_active(self, pointer: ActiveReviewPointer) -> None:
        key = self._k(pointer.tenant_id, pointer.chat_id)
        await self._redis.set(key, pointer.model_dump_json(), ex=self._ttl_seconds)

    async def get_active(self, tenant_id: str, chat_id: str) -> ActiveReviewPointer | None:
        raw = await self._redis.get(self._k(tenant_id, chat_id))
        if not raw:
            return None
        return ActiveReviewPointer.model_validate_json(raw)

    async def clear_active(
        self, tenant_id: str, chat_id: str, *, lead_id: str | None = None
    ) -> None:
        key = self._k(tenant_id, chat_id)
        if lead_id is not None:
            current = await self.get_active(tenant_id, chat_id)
            if current is None or current.lead_id != lead_id:
                return
        await self._redis.delete(key)


class InMemoryHITLSessionRegistry(HITLSessionRegistry):
    """In-memory HITL review registry for unit & integration tests."""

    def __init__(self) -> None:
        self._items: dict[tuple[str, str], ActiveReviewPointer] = {}

    async def set_active(self, pointer: ActiveReviewPointer) -> None:
        self._items[(pointer.tenant_id, pointer.chat_id)] = pointer

    async def get_active(self, tenant_id: str, chat_id: str) -> ActiveReviewPointer | None:
        return self._items.get((tenant_id, chat_id))

    async def clear_active(
        self, tenant_id: str, chat_id: str, *, lead_id: str | None = None
    ) -> None:
        key = (tenant_id, chat_id)
        if lead_id is not None:
            current = self._items.get(key)
            if current is None or current.lead_id != lead_id:
                return
        self._items.pop(key, None)


def _should_route_turn_to_hitl(
    turn: MergedTurn,
    pointer: ActiveReviewPointer | None,
) -> bool:
    if pointer is None:
        return False
    # If the user replied directly to the draft card thread, route to HITL unless sharing links.
    if turn.thread_id and pointer.message_id and turn.thread_id == pointer.message_id:
        return not bool(turn.urls)
    if turn.urls:
        return False
    lowered = turn.combined_text.strip().lower()
    if not lowered:
        return False
    return not lowered.startswith(_GENERAL_CHAT_PREFIXES)


class OutreachHITLChannelBridge:
    """Connects channel adapters, active review pointers, HITL graph, and conversational agent."""

    def __init__(
        self,
        *,
        hitl_service: OutreachHITLService,
        session_registry: HITLSessionRegistry,
        session_provider: AsyncSessionProvider,
        adapters: AdapterRegistry | None = None,
        identity_store: ChannelIdentityStore | None = None,
        conversational_agent: ConversationalMemoryAgent | None = None,
        followup_handler: FollowUpApprovalHandler | None = None,
        reply_brief_handler: ReplyBriefActionHandler | None = None,
        allowed_workspace_mode: WorkspaceMode | None = None,
    ) -> None:
        self._hitl = hitl_service
        self._registry = session_registry
        self._sessions = session_provider
        self._adapters = adapters
        self._identity_store = identity_store
        self._conversational = conversational_agent
        self._followup_handler = followup_handler
        self._reply_brief_handler = reply_brief_handler
        self._allowed_workspace_mode = allowed_workspace_mode

    async def _resolve_workspace_id(
        self,
        *,
        user_id: str,
        workspace_id: str | None,
    ) -> str:
        if workspace_id:
            return workspace_id
        user_uuid = uuid.UUID(user_id)
        async with self._sessions.acquire() as session:
            ws = await WorkspaceRepository(session).get_default_workspace(
                user_uuid, mode=self._allowed_workspace_mode
            )
            return str(ws.id)

    async def _resolve_bot_token(
        self,
        channel: ChannelType,
        external_team_id: str | None,
    ) -> str | None:
        if channel == ChannelType.SLACK and external_team_id and self._identity_store is not None:
            return await self._identity_store.get_slack_bot_token(external_team_id)
        return None

    async def present_lead_for_review(
        self,
        *,
        user_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        lead_id: uuid.UUID | str,
        channel: ChannelType,
        chat_id: str,
        channel_thread_id: str | None = None,
        external_team_id: str | None = None,
        email_type_slug: str | None = None,
    ) -> HITLReviewOutcome:
        """Draft an email for `lead_id`, dispatch the preview card, and track active review."""
        outcome = await self._hitl.start_review(
            user_id=user_id,
            workspace_id=workspace_id,
            lead_id=lead_id,
            channel=channel,
            chat_id=chat_id,
            channel_thread_id=channel_thread_id,
            external_team_id=external_team_id,
            email_type_slug=email_type_slug,
        )

        sent_msg_id: str | None = None
        if (
            outcome.preview_card is not None
            and self._adapters is not None
            and self._adapters.has(channel)
        ):
            adapter = self._adapters.get(channel)
            bot_token = await self._resolve_bot_token(channel, external_team_id)
            receipt = await adapter.send_card(outcome.preview_card, bot_token=bot_token)
            sent_msg_id = receipt.message_id
            if sent_msg_id:
                await self._hitl.set_preview_message_id(
                    user_id=user_id,
                    workspace_id=workspace_id,
                    lead_id=lead_id,
                    message_id=sent_msg_id,
                )

        if outcome.status == "AWAITING_REVIEW":
            await self._registry.set_active(
                ActiveReviewPointer(
                    tenant_id=str(user_id),
                    workspace_id=str(workspace_id),
                    lead_id=str(lead_id),
                    channel=channel,
                    chat_id=chat_id,
                    message_id=sent_msg_id,
                )
            )
        return outcome

    def _build_terminal_card(
        self,
        *,
        outcome: HITLReviewOutcome,
        channel: ChannelType,
        chat_id: str,
        thread_id: str | None = None,
        external_team_id: str | None = None,
        target_message_id: str | None = None,
    ) -> OutboundCard:
        if outcome.status == "APPROVED_FOR_SEND" and outcome.approved_send is not None:
            send = outcome.approved_send
            resume_note = " + Resume PDF" if send.attach_resume_pdf else ""
            return OutboundCard(
                card_id=f"sent_{send.lead_id}",
                channel=channel,
                chat_id=chat_id,
                thread_id=thread_id,
                target_message_id=target_message_id,
                external_team_id=external_team_id,
                title=f"Approved: {send.company_name}",
                body=(
                    f"Queued email to {send.recipient_email}{resume_note}.\nSubject: {send.subject}"
                ),
                footer=f"Playbook: {send.email_type_slug} | Source: {send.email_source}",
                metadata={"lead_id": send.lead_id, "status": "APPROVED_FOR_SEND"},
            )

        company = outcome.draft.company_name if outcome.draft else outcome.lead_id
        return OutboundCard(
            card_id=f"skipped_{outcome.lead_id}",
            channel=channel,
            chat_id=chat_id,
            thread_id=thread_id,
            target_message_id=target_message_id,
            external_team_id=external_team_id,
            title=f"Skipped: {company}",
            body=f"Skipped outreach for {company}.",
            metadata={"lead_id": outcome.lead_id, "status": "SKIPPED"},
        )

    async def handle_button_action(self, event: NormalizedInboundEvent) -> OutboundCard | None:
        """Handle immediate HITL button taps (Send, Switch Playbook, Toggle Resume, Skip)."""
        action_id = (event.action_id or "").strip().lower()
        if action_id in _FOLLOWUP_ACTION_IDS and self._followup_handler is not None:
            return await self._followup_handler.handle_button_action(event)
        if action_id in _REPLY_BRIEF_ACTION_IDS and self._reply_brief_handler is not None:
            return await self._reply_brief_handler.handle_button_action(event)
        if action_id not in _HITL_ACTION_IDS:
            return None

        raw_value = (event.action_value or "").strip()
        lead_id = raw_value.split(":", 1)[0].strip()
        if not lead_id:
            pointer = await self._registry.get_active(event.tenant_id, event.chat_id)
            if pointer is None:
                return None
            lead_id = pointer.lead_id
            ws_id = pointer.workspace_id
        else:
            try:
                uuid.UUID(lead_id)
            except ValueError:
                logger.warning(
                    "hitl_button_invalid_lead_id",
                    tenant_id=event.tenant_id,
                    action_id=action_id,
                )
                return None
            ws_id = await self._resolve_workspace_id(
                user_id=event.tenant_id,
                workspace_id=event.workspace_id,
            )

        try:
            if event.message_id:
                await self._hitl.set_preview_message_id(
                    user_id=event.tenant_id,
                    workspace_id=ws_id,
                    lead_id=lead_id,
                    message_id=event.message_id,
                )

            outcome = await self._hitl.resume_review(
                user_id=event.tenant_id,
                workspace_id=ws_id,
                lead_id=lead_id,
                decision={
                    "kind": "button",
                    "action_id": action_id,
                    "action_value": raw_value,
                },
            )
        except (ReviewSessionNotFoundError, TenantAccessError) as exc:
            logger.warning(
                "hitl_button_session_rejected",
                tenant_id=event.tenant_id,
                lead_id=lead_id,
                error_type=type(exc).__name__,
            )
            return None

        if outcome.already_terminal:
            await self._registry.clear_active(
                event.tenant_id, event.chat_id, lead_id=outcome.lead_id
            )
            return None

        return await self._finalize_outcome_card(
            outcome=outcome,
            tenant_id=event.tenant_id,
            workspace_id=ws_id,
            channel=event.channel,
            chat_id=event.chat_id,
            thread_id=event.thread_id,
            external_team_id=event.external_team_id,
            target_message_id=event.message_id,
        )

    async def handle_turn(self, turn: MergedTurn) -> OutboundCard | None:
        """Route debounced voice/text turns either to active HITL review or conversational brain."""
        pointer = await self._registry.get_active(turn.tenant_id, turn.chat_id)
        if _should_route_turn_to_hitl(turn, pointer) and pointer is not None:
            try:
                if pointer.message_id:
                    await self._hitl.set_preview_message_id(
                        user_id=turn.tenant_id,
                        workspace_id=pointer.workspace_id,
                        lead_id=pointer.lead_id,
                        message_id=pointer.message_id,
                    )
                outcome = await self._hitl.resume_review(
                    user_id=turn.tenant_id,
                    workspace_id=pointer.workspace_id,
                    lead_id=pointer.lead_id,
                    decision=turn.combined_text,
                )
            except (ReviewSessionNotFoundError, TenantAccessError) as exc:
                logger.warning(
                    "hitl_turn_stale_pointer_cleared",
                    tenant_id=turn.tenant_id,
                    lead_id=pointer.lead_id,
                    error_type=type(exc).__name__,
                )
                await self._registry.clear_active(
                    turn.tenant_id, turn.chat_id, lead_id=pointer.lead_id
                )
                outcome = None

            if outcome is not None:
                if outcome.already_terminal:
                    await self._registry.clear_active(
                        turn.tenant_id, turn.chat_id, lead_id=outcome.lead_id
                    )
                else:
                    return await self._finalize_outcome_card(
                        outcome=outcome,
                        tenant_id=turn.tenant_id,
                        workspace_id=pointer.workspace_id,
                        channel=turn.channel,
                        chat_id=turn.chat_id,
                        thread_id=turn.thread_id,
                        external_team_id=turn.external_team_id,
                        target_message_id=pointer.message_id,
                    )

        if self._conversational is not None:
            return await self._conversational.handle_turn(turn)
        return None

    async def _finalize_outcome_card(
        self,
        *,
        outcome: HITLReviewOutcome,
        tenant_id: str,
        workspace_id: str,
        channel: ChannelType,
        chat_id: str,
        thread_id: str | None,
        external_team_id: str | None,
        target_message_id: str | None,
    ) -> OutboundCard | None:
        if outcome.status == "AWAITING_REVIEW":
            await self._registry.set_active(
                ActiveReviewPointer(
                    tenant_id=tenant_id,
                    workspace_id=workspace_id,
                    lead_id=outcome.lead_id,
                    channel=channel,
                    chat_id=chat_id,
                    message_id=target_message_id,
                )
            )
            if outcome.preview_card is not None and target_message_id:
                return outcome.preview_card.model_copy(
                    update={"target_message_id": target_message_id}
                )
            return outcome.preview_card

        await self._registry.clear_active(tenant_id, chat_id, lead_id=outcome.lead_id)
        return self._build_terminal_card(
            outcome=outcome,
            channel=channel,
            chat_id=chat_id,
            thread_id=thread_id,
            external_team_id=external_team_id,
            target_message_id=target_message_id,
        )
