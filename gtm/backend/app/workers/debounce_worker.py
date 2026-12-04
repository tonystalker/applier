"""Async background worker flushing expired 4-second Redis debounce bursts."""

from __future__ import annotations

import asyncio
from contextlib import suppress

from app.adapters.registry import AdapterRegistry
from app.core.logging import bind_request_context, clear_request_context, get_logger
from app.domain.channels import ChannelType, MergedTurn
from app.services.channel_identity import ChannelIdentityStore
from app.services.debouncer import RedisDebounceBuffer, TurnHandler

logger = get_logger(__name__)


async def default_turn_handler(turn: MergedTurn) -> None:
    """Default Part 3 turn sink logging coalesced bursts before Part 5 LangGraph wiring."""
    logger.info(
        "merged_turn_flushed",
        tenant_id=turn.tenant_id,
        workspace_id=turn.workspace_id,
        channel=turn.channel.value,
        event_count=len(turn.events),
        has_voice=turn.has_voice,
        has_pdf=turn.has_pdf,
        url_count=len(turn.urls),
    )
    return None


class DebounceWorker:
    """Polls RedisDebounceBuffer for quiet chats and dispatches coalesced turns."""

    def __init__(
        self,
        *,
        debouncer: RedisDebounceBuffer,
        adapters: AdapterRegistry,
        turn_handler: TurnHandler | None = None,
        identity_store: ChannelIdentityStore | None = None,
        poll_interval_seconds: float = 0.2,
    ) -> None:
        self._debouncer = debouncer
        self._adapters = adapters
        self._turn_handler = turn_handler or default_turn_handler
        self._identity_store = identity_store
        self._poll_interval_seconds = poll_interval_seconds

    async def run_once(self) -> int:
        """Pop and process all due chat bursts once, returning count of processed turns."""
        turns = await self._debouncer.pop_due_turns()
        processed = 0
        for turn in turns:
            bind_request_context(
                user_id=turn.tenant_id,
                workspace_id=turn.workspace_id,
                channel=turn.channel.value,
            )
            try:
                card = await self._turn_handler(turn)
                if card is not None and self._adapters.has(card.channel):
                    bot_token: str | None = None
                    team_id = card.external_team_id or turn.external_team_id
                    if (
                        card.channel == ChannelType.SLACK
                        and team_id
                        and self._identity_store is not None
                    ):
                        bot_token = await self._identity_store.get_slack_bot_token(team_id)
                    adapter = self._adapters.get(card.channel)
                    await adapter.send_card(card, bot_token=bot_token)
                processed += 1
            except Exception as exc:
                logger.exception(
                    "debounce_turn_dispatch_failed",
                    channel=turn.channel.value,
                    tenant_id=turn.tenant_id,
                    error_type=type(exc).__name__,
                )
            finally:
                clear_request_context()
        return processed

    async def run_forever(self, stop_event: asyncio.Event | None = None) -> None:
        """Continuously flush expired debounce buffers until stop_event is set."""
        stopper = stop_event or asyncio.Event()
        logger.info("debounce_worker_started", poll_interval_s=self._poll_interval_seconds)
        while not stopper.is_set():
            try:
                await self.run_once()
            except Exception as exc:
                logger.exception("debounce_worker_loop_error", error_type=type(exc).__name__)
            with suppress(TimeoutError):
                await asyncio.wait_for(stopper.wait(), timeout=self._poll_interval_seconds)
        logger.info("debounce_worker_stopped")
