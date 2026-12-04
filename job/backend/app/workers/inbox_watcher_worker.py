"""Async background worker polling Gmail inbox every 5-10 min for 4-case events."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from datetime import datetime

from app.core.logging import get_logger
from app.domain.inbox_watcher import InboxWatcherRunSummary
from app.services.inbox_watcher import GmailInboxWatcherService

logger = get_logger(__name__)


class InboxWatcherWorker:
    """Polls ACTIVE/OOO_PAUSED threads and dispatches Reply Briefs & Social Fallback DMs."""

    def __init__(
        self,
        *,
        watcher: GmailInboxWatcherService,
        poll_interval_seconds: float = 300.0,
    ) -> None:
        self._watcher = watcher
        self._poll_interval_seconds = poll_interval_seconds

    async def run_once(
        self, *, now: datetime | None = None, limit: int = 200
    ) -> InboxWatcherRunSummary:
        """Execute one inbox watcher poll & social fallback pass."""
        summary = await self._watcher.run_once(now=now, limit=limit)
        if summary.threads_polled > 0 or summary.social_fallbacks_sent > 0 or summary.errors > 0:
            logger.info(
                "inbox_watcher_pass_completed",
                threads_polled=summary.threads_polled,
                history_syncs=summary.history_syncs,
                founder_replies=summary.founder_replies,
                manual_takeovers=summary.manual_takeovers,
                ooo_paused=summary.ooo_paused,
                bounces_detected=summary.bounces_detected,
                bounces_recovered=summary.bounces_recovered,
                ooo_resumed=summary.ooo_resumed,
                social_fallbacks_sent=summary.social_fallbacks_sent,
                errors=summary.errors,
            )
        return summary

    async def run_forever(self, stop_event: asyncio.Event | None = None) -> None:
        """Continuously poll monitored Gmail threads until stop_event is set."""
        stopper = stop_event or asyncio.Event()
        logger.info("inbox_watcher_worker_started", poll_interval_s=self._poll_interval_seconds)
        while not stopper.is_set():
            try:
                await self.run_once()
            except Exception as exc:
                logger.exception("inbox_watcher_worker_loop_error", error_type=type(exc).__name__)
            with suppress(TimeoutError):
                await asyncio.wait_for(stopper.wait(), timeout=self._poll_interval_seconds)
        logger.info("inbox_watcher_worker_stopped")
