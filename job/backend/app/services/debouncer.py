"""Redis 4-second sliding debounce buffer, burst coalescing, and voice/PDF intake service."""

from __future__ import annotations

import json
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict
from redis.asyncio import Redis
from redis.exceptions import WatchError

from app.adapters.registry import AdapterRegistry
from app.core.logging import get_logger
from app.domain.channels import (
    AttachmentType,
    ChannelType,
    InboundAttachment,
    InboundEventKind,
    MergedTurn,
    NormalizedInboundEvent,
    OutboundCard,
    extract_urls,
)
from app.services.channel_identity import ChannelIdentityStore, PreferredChat
from app.services.pdf_parser import PDFExtractionError, PDFParserService
from app.services.stt import GroqWhisperSTTService, STTTranscriptionError

logger = get_logger(__name__)

_DUE_ZSET_KEY = "inbox:due"
_DEDUP_TTL_SECONDS = 3600
_FIRST_ACK_TTL_SECONDS = 60

TurnHandler = Callable[[MergedTurn], Awaitable[OutboundCard | None]]
ActionHandler = Callable[[NormalizedInboundEvent], Awaitable[OutboundCard | None]]
ResumeHandler = Callable[[str, str | None, str, bytes], Awaitable[None]]


class EnqueueResult(BaseModel):
    """Result of pushing an event into the Redis sliding debounce buffer."""

    model_config = ConfigDict(extra="forbid")

    buffer_key: str
    buffer_length: int
    flush_at_ms: int


class IntakeOutcome(BaseModel):
    """Result returned by MessageIntakeService.ingest()."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["buffered", "duplicate", "action_handled"]
    is_first_in_burst: bool = False
    first_look_sent: bool = False
    buffer_length: int = 0
    event: NormalizedInboundEvent | None = None


def _inbox_list_key(tenant_id: str, chat_id: str) -> str:
    return f"inbox:{tenant_id}:{chat_id}"


def _first_ack_key(tenant_id: str, chat_id: str) -> str:
    return f"inbox:first_ack:{tenant_id}:{chat_id}"


def _dedup_key(channel: ChannelType, event_id: str) -> str:
    return f"inbox:dedup:{channel.value}:{event_id}"


def _due_member(tenant_id: str, chat_id: str) -> str:
    return json.dumps([tenant_id, chat_id], separators=(",", ":"))


def _parse_due_member(member: str) -> tuple[str, str]:
    parsed = json.loads(member)
    return str(parsed[0]), str(parsed[1])


def coalesce_events(
    events: list[NormalizedInboundEvent],
    *,
    flushed_at: datetime | None = None,
) -> MergedTurn:
    """Merge a burst of inbound events into one coherent MergedTurn."""
    if not events:
        raise ValueError("Cannot coalesce an empty list of inbound events.")

    ordered_events = sorted(events, key=lambda item: item.received_at)
    first = ordered_events[0]
    text_blocks: list[str] = []
    has_voice = False
    has_pdf = False

    for event in ordered_events:
        if event.text.strip():
            text_blocks.append(event.text.strip())
        for attachment in event.attachments:
            if attachment.type == AttachmentType.AUDIO:
                has_voice = True
                if attachment.extracted_text and attachment.extracted_text.strip():
                    text_blocks.append(f"[Voice note]: {attachment.extracted_text.strip()}")
            elif attachment.type == AttachmentType.PDF:
                has_pdf = True
                if attachment.extracted_text and attachment.extracted_text.strip():
                    label = attachment.filename or "document.pdf"
                    text_blocks.append(f"[PDF ({label})]: {attachment.extracted_text.strip()}")

    combined_text = "\n\n".join(text_blocks).strip()
    urls = extract_urls(combined_text)

    thread_id = next((e.thread_id for e in ordered_events if e.thread_id), None)
    workspace_id = next((e.workspace_id for e in ordered_events if e.workspace_id), None)
    external_team_id = next(
        (e.external_team_id for e in ordered_events if e.external_team_id), None
    )

    return MergedTurn(
        tenant_id=first.tenant_id,
        workspace_id=workspace_id,
        channel=first.channel,
        chat_id=first.chat_id,
        thread_id=thread_id,
        external_user_id=first.external_user_id,
        external_team_id=external_team_id,
        events=ordered_events,
        combined_text=combined_text,
        urls=urls,
        has_voice=has_voice,
        has_pdf=has_pdf,
        first_received_at=first.received_at,
        flushed_at=flushed_at or datetime.now(UTC),
    )


class RedisDebounceBuffer:
    """Redis 4-second sliding debounce buffer using atomic WATCH/MULTI/EXEC flushing."""

    def __init__(
        self,
        redis_client: Redis,
        *,
        window_seconds: float = 4.0,
        due_zset_key: str | None = None,
        key_prefix: str = "",
        clock_ms: Callable[[], int] | None = None,
    ) -> None:
        self._redis = redis_client
        self._window_ms = max(1, round(window_seconds * 1000))
        self._key_prefix = key_prefix
        self._due_zset_key = due_zset_key or (f"{key_prefix}{_DUE_ZSET_KEY}")
        self._clock_ms = clock_ms or (lambda: int(time.time() * 1000))

    async def claim_dedup(self, channel: ChannelType, event_id: str) -> bool:
        """Return True if event_id has not been seen before (idempotency guard)."""
        key = f"{self._key_prefix}{_dedup_key(channel, event_id)}"
        acquired = await self._redis.set(key, "1", nx=True, ex=_DEDUP_TTL_SECONDS)
        return bool(acquired)

    async def claim_first_look(self, tenant_id: str, chat_id: str) -> bool:
        """Return True exactly once for the first message of an active burst."""
        key = f"{self._key_prefix}{_first_ack_key(tenant_id, chat_id)}"
        acquired = await self._redis.set(key, "1", nx=True, ex=_FIRST_ACK_TTL_SECONDS)
        return bool(acquired)

    async def push_event(self, event: NormalizedInboundEvent) -> EnqueueResult:
        """Append event to inbox:{tenant_id}:{chat_id} and slide the debounce deadline."""
        list_key = f"{self._key_prefix}{_inbox_list_key(event.tenant_id, event.chat_id)}"
        ack_key = f"{self._key_prefix}{_first_ack_key(event.tenant_id, event.chat_id)}"
        member = _due_member(event.tenant_id, event.chat_id)
        flush_at_ms = self._clock_ms() + self._window_ms
        serialized = event.model_dump_json()

        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.rpush(list_key, serialized)
            pipe.zadd(self._due_zset_key, {member: float(flush_at_ms)})
            pipe.llen(list_key)
            pipe.expire(ack_key, _FIRST_ACK_TTL_SECONDS)
            results = await pipe.execute()

        buffer_length = int(results[2])
        return EnqueueResult(
            buffer_key=list_key,
            buffer_length=buffer_length,
            flush_at_ms=flush_at_ms,
        )

    async def pop_due_turns(self, *, limit: int = 50) -> list[MergedTurn]:
        """Atomically pop all chat buffers whose sliding debounce timer has expired."""
        now_ms = self._clock_ms()
        due_members = await self._redis.zrangebyscore(
            self._due_zset_key,
            min="-inf",
            max=float(now_ms),
            start=0,
            num=limit,
        )
        turns: list[MergedTurn] = []
        for raw_member in due_members:
            member = (
                raw_member.decode("utf-8") if isinstance(raw_member, bytes) else str(raw_member)
            )
            tenant_id, chat_id = _parse_due_member(member)
            turn = await self._pop_member_if_due(
                member=member,
                tenant_id=tenant_id,
                chat_id=chat_id,
                enforce_deadline=True,
            )
            if turn is not None:
                turns.append(turn)
        return turns

    async def flush_chat(self, tenant_id: str, chat_id: str) -> MergedTurn | None:
        """Force-flush a specific chat buffer immediately regardless of remaining timer."""
        member = _due_member(tenant_id, chat_id)
        return await self._pop_member_if_due(
            member=member,
            tenant_id=tenant_id,
            chat_id=chat_id,
            enforce_deadline=False,
        )

    async def _pop_member_if_due(
        self,
        *,
        member: str,
        tenant_id: str,
        chat_id: str,
        enforce_deadline: bool,
    ) -> MergedTurn | None:
        list_key = f"{self._key_prefix}{_inbox_list_key(tenant_id, chat_id)}"
        ack_key = f"{self._key_prefix}{_first_ack_key(tenant_id, chat_id)}"

        async with self._redis.pipeline(transaction=True) as pipe:
            try:
                # Watch only this chat's list_key so unrelated chats never cause WatchError,
                # while any concurrent push_event() for this chat (RPUSH + ZADD) aborts EXEC.
                await pipe.watch(list_key)
                if enforce_deadline:
                    score = await pipe.zscore(self._due_zset_key, member)
                    if score is None or float(score) > float(self._clock_ms()):
                        await pipe.unwatch()  # type: ignore[no-untyped-call]
                        return None

                raw_items = await pipe.lrange(list_key, 0, -1)
                pipe.multi()  # type: ignore[no-untyped-call]
                pipe.delete(list_key)
                pipe.zrem(self._due_zset_key, member)
                pipe.delete(ack_key)
                await pipe.execute()
            except WatchError:
                # A concurrent message extended the sliding window; let the new timer finish.
                return None

        if not raw_items:
            return None

        events = [
            NormalizedInboundEvent.model_validate_json(
                item.decode("utf-8") if isinstance(item, bytes) else item
            )
            for item in raw_items
        ]
        now_dt = datetime.fromtimestamp(self._clock_ms() / 1000.0, tz=UTC)
        return coalesce_events(events, flushed_at=now_dt)


class MessageIntakeService:
    """Orchestrates dedup, instant 'first look', voice/PDF extraction, and 4s debouncing."""

    def __init__(
        self,
        *,
        debouncer: RedisDebounceBuffer,
        adapters: AdapterRegistry,
        stt_service: GroqWhisperSTTService,
        pdf_parser: PDFParserService,
        identity_store: ChannelIdentityStore | None = None,
        action_handler: ActionHandler | None = None,
        resume_handler: ResumeHandler | None = None,
        first_look_text: str = "reading it now 👀",
    ) -> None:
        self._debouncer = debouncer
        self._adapters = adapters
        self._stt = stt_service
        self._pdf = pdf_parser
        self._identity_store = identity_store
        self._action_handler = action_handler
        self._resume_handler = resume_handler
        self._first_look_text = first_look_text

    def set_action_handler(self, handler: ActionHandler | None) -> None:
        """Register or replace the synchronous BUTTON_ACTION callback handler."""
        self._action_handler = handler

    def set_resume_handler(self, handler: ResumeHandler | None) -> None:
        """Register or replace the async PDF resume persistence callback."""
        self._resume_handler = handler

    async def ingest(self, event: NormalizedInboundEvent) -> IntakeOutcome:
        """Process an inbound event through dedup, first-look ack, attachment intake, and buffer."""
        is_new = await self._debouncer.claim_dedup(event.channel, event.event_id)
        if not is_new:
            logger.info(
                "inbound_event_deduplicated",
                channel=event.channel.value,
                event_id=event.event_id,
            )
            return IntakeOutcome(status="duplicate")

        bot_token = await self._resolve_bot_token(event.channel, event.external_team_id)
        if self._identity_store is not None:
            await self._identity_store.set_preferred_chat(
                PreferredChat(
                    tenant_id=event.tenant_id,
                    workspace_id=event.workspace_id,
                    channel=event.channel,
                    chat_id=event.chat_id,
                    external_team_id=event.external_team_id,
                )
            )

        if event.kind == InboundEventKind.BUTTON_ACTION:
            if self._action_handler is not None:
                card = await self._action_handler(event)
                if card is not None and self._adapters.has(card.channel):
                    adapter = self._adapters.get(card.channel)
                    card_token = await self._resolve_bot_token(
                        card.channel, card.external_team_id or event.external_team_id
                    )
                    await adapter.send_card(card, bot_token=card_token)
            return IntakeOutcome(status="action_handled", event=event)

        is_first = await self._debouncer.claim_first_look(event.tenant_id, event.chat_id)
        first_look_sent = False
        if is_first and self._adapters.has(event.channel):
            first_look_sent = await self._send_first_look_ack(event, bot_token=bot_token)

        enriched_event = await self._enrich_attachments(event, bot_token=bot_token)
        enqueue = await self._debouncer.push_event(enriched_event)

        return IntakeOutcome(
            status="buffered",
            is_first_in_burst=is_first,
            first_look_sent=first_look_sent,
            buffer_length=enqueue.buffer_length,
            event=enriched_event,
        )

    async def _resolve_bot_token(
        self,
        channel: ChannelType,
        external_team_id: str | None,
    ) -> str | None:
        if channel == ChannelType.SLACK and external_team_id and self._identity_store is not None:
            return await self._identity_store.get_slack_bot_token(external_team_id)
        return None

    async def _send_first_look_ack(
        self,
        event: NormalizedInboundEvent,
        *,
        bot_token: str | None,
    ) -> bool:
        try:
            adapter = self._adapters.get(event.channel)
            await adapter.send_text(
                event.chat_id,
                self._first_look_text,
                thread_id=event.thread_id,
                external_team_id=event.external_team_id,
                bot_token=bot_token,
            )
            return True
        except Exception as exc:
            logger.warning(
                "first_look_ack_failed",
                channel=event.channel.value,
                tenant_id=event.tenant_id,
                error_type=type(exc).__name__,
            )
            return False

    async def _enrich_attachments(
        self,
        event: NormalizedInboundEvent,
        *,
        bot_token: str | None,
    ) -> NormalizedInboundEvent:
        if not event.attachments:
            return event

        updated_attachments: list[InboundAttachment] = []
        for attachment in event.attachments:
            if attachment.extracted_text is not None:
                updated_attachments.append(attachment)
                continue

            if attachment.type not in {AttachmentType.AUDIO, AttachmentType.PDF}:
                updated_attachments.append(attachment)
                continue

            raw_bytes = attachment.raw_bytes
            if raw_bytes is None and self._adapters.has(event.channel):
                try:
                    adapter = self._adapters.get(event.channel)
                    raw_bytes = await adapter.download_attachment(attachment, bot_token=bot_token)
                except Exception as exc:
                    logger.warning(
                        "attachment_download_failed",
                        channel=event.channel.value,
                        attachment_type=attachment.type.value,
                        error_type=type(exc).__name__,
                    )
                    updated_attachments.append(attachment)
                    continue

            if raw_bytes is None:
                updated_attachments.append(attachment)
                continue

            extracted: str | None = None
            if attachment.type == AttachmentType.AUDIO:
                try:
                    extracted = await self._stt.transcribe(
                        raw_bytes,
                        filename=attachment.filename or "voice.ogg",
                        mime_type=attachment.mime_type or "audio/ogg",
                    )
                except STTTranscriptionError as exc:
                    logger.warning(
                        "voice_stt_failed",
                        channel=event.channel.value,
                        error_type=type(exc).__name__,
                    )
            elif attachment.type == AttachmentType.PDF:
                try:
                    extracted = await self._pdf.extract_text(raw_bytes)
                    if self._resume_handler is not None:
                        await self._resume_handler(
                            event.tenant_id,
                            event.workspace_id,
                            attachment.filename or "resume.pdf",
                            raw_bytes,
                        )
                except PDFExtractionError as exc:
                    logger.warning(
                        "pdf_parse_failed",
                        channel=event.channel.value,
                        error_type=type(exc).__name__,
                    )
                except Exception as exc:
                    logger.warning(
                        "resume_persist_failed",
                        channel=event.channel.value,
                        error_type=type(exc).__name__,
                    )

            updated_attachments.append(
                attachment.model_copy(
                    update={"extracted_text": extracted, "raw_bytes": None},
                )
            )

        return event.model_copy(update={"attachments": updated_attachments})
