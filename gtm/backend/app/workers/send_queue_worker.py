"""Async background worker dispatching due 4-12 minute jittered Gmail send jobs."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from datetime import datetime

from app.core.logging import get_logger
from app.domain.email_dispatch import SendQueueRunSummary
from app.services.send_queue import JitteredSendQueueService

logger = get_logger(__name__)


class SendQueueWorker:
    """Polls JitteredSendQueueService for due jobs and dispatches via GmailAPIClient."""

    def __init__(
        self,
        *,
        send_queue: JitteredSendQueueService,
        poll_interval_seconds: float = 15.0,
    ) -> None:
        self._send_queue = send_queue
        self._poll_interval_seconds = poll_interval_seconds

    async def run_once(
        self, *, now: datetime | None = None, limit: int = 50
    ) -> SendQueueRunSummary:
        """Process one batch of due jittered send jobs."""
        summary = await self._send_queue.process_due_jobs(now=now, limit=limit)
        if summary.jobs_due > 0:
            logger.info(
                "send_queue_pass_completed",
                jobs_due=summary.jobs_due,
                jobs_sent=summary.jobs_sent,
                jobs_retried=summary.jobs_retried,
                jobs_failed=summary.jobs_failed,
                jobs_skipped_inactive=summary.jobs_skipped_inactive,
            )
        return summary

    async def run_forever(self, stop_event: asyncio.Event | None = None) -> None:
        """Continuously poll for due send jobs until stop_event is set."""
        stopper = stop_event or asyncio.Event()
        logger.info("send_queue_worker_started", poll_interval_s=self._poll_interval_seconds)
        while not stopper.is_set():
            try:
                await self.run_once()
            except Exception as exc:
                logger.exception("send_queue_worker_loop_error", error_type=type(exc).__name__)
            with suppress(TimeoutError):
                await asyncio.wait_for(stopper.wait(), timeout=self._poll_interval_seconds)
        logger.info("send_queue_worker_stopped")
