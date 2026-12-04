"""Async background worker triggering just-in-time Day +3/+7/+12 in-thread follow-ups."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from datetime import datetime

from app.core.logging import get_logger
from app.domain.email_dispatch import FollowUpRunSummary
from app.services.followup_engine import FollowUpEngineService

logger = get_logger(__name__)


class FollowUpWorker:
    """Polls due ACTIVE email threads and runs the 3 / 4 / 5-day follow-up engine."""

    def __init__(
        self,
        *,
        followup_engine: FollowUpEngineService,
        poll_interval_seconds: float = 300.0,
    ) -> None:
        self._engine = followup_engine
        self._poll_interval_seconds = poll_interval_seconds

    async def run_once(
        self, *, now: datetime | None = None, limit: int = 100
    ) -> FollowUpRunSummary:
        """Execute one due follow-up pass across ACTIVE threads."""
        summary = await self._engine.run_once(now=now, limit=limit)
        if summary.threads_checked > 0:
            logger.info(
                "followup_pass_completed",
                threads_checked=summary.threads_checked,
                followups_auto_queued=summary.followups_auto_queued,
                followups_sent_for_hitl=summary.followups_sent_for_hitl,
                skipped_quota=summary.skipped_quota,
                skipped_pending_hitl=summary.skipped_pending_hitl,
                errors=summary.errors,
            )
        return summary

    async def run_forever(self, stop_event: asyncio.Event | None = None) -> None:
        """Continuously check for due follow-ups until stop_event is set."""
        stopper = stop_event or asyncio.Event()
        logger.info("followup_worker_started", poll_interval_s=self._poll_interval_seconds)
        while not stopper.is_set():
            try:
                await self.run_once()
            except Exception as exc:
                logger.exception("followup_worker_loop_error", error_type=type(exc).__name__)
            with suppress(TimeoutError):
                await asyncio.wait_for(stopper.wait(), timeout=self._poll_interval_seconds)
        logger.info("followup_worker_stopped")
