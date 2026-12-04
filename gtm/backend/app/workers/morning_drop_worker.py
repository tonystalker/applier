"""Timezone-aware Morning Drop cron worker orchestrating daily startup matches & retries."""

from __future__ import annotations

import asyncio
import uuid
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

from redis.asyncio import Redis

from app.agents.profile_manager import AsyncSessionProvider
from app.core.logging import bind_request_context, clear_request_context, get_logger
from app.db.models import Workspace
from app.db.repositories import WorkspaceRepository
from app.domain.channels import ChannelType
from app.domain.discovery import (
    MorningDropRunSummary,
    MorningDropUserSummary,
    is_within_morning_drop_window,
)
from app.domain.enums import LeadStatus, WorkspaceMode
from app.services.channel_identity import ChannelIdentityStore
from app.services.discovery_connectors import SharedDiscoveryService
from app.services.matching import StartupMatchingService

logger = get_logger(__name__)


@runtime_checkable
class DraftReadyPresenter(Protocol):
    """Presents newly matched DRAFT_READY leads into the user's active chat channel."""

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
    ) -> Any:
        """Draft an email for lead_id and send an approval preview card to chat_id."""


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class MorningDropWorker:
    """Delivers daily matched startup batches respecting user timezone and `daily_cap`."""

    def __init__(
        self,
        *,
        session_provider: AsyncSessionProvider,
        matching_service: StartupMatchingService,
        discovery_service: SharedDiscoveryService | None = None,
        redis_client: Redis | None = None,
        draft_presenter: DraftReadyPresenter | None = None,
        identity_store: ChannelIdentityStore | None = None,
        drop_hour_local: int = 8,
        drop_window_minutes: int = 60,
        poll_interval_seconds: float = 300.0,
        lock_ttl_seconds: int = 600,
        done_ttl_seconds: int = 48 * 3600,
        refresh_feeds_on_run: bool = True,
        run_discovery_queries: bool = True,
        workspace_mode: WorkspaceMode | None = None,
        key_prefix: str = "",
    ) -> None:
        self._session_provider = session_provider
        self._matching = matching_service
        self._discovery = discovery_service
        self._redis = redis_client
        self._draft_presenter = draft_presenter
        self._identity_store = identity_store
        self._drop_hour_local = drop_hour_local
        self._drop_window_minutes = drop_window_minutes
        self._poll_interval_seconds = poll_interval_seconds
        self._lock_ttl_seconds = lock_ttl_seconds
        self._done_ttl_seconds = done_ttl_seconds
        self._refresh_feeds_on_run = refresh_feeds_on_run
        self._run_discovery_queries = run_discovery_queries
        self._workspace_mode = workspace_mode
        self._prefix = key_prefix
        self._in_memory_done: set[tuple[str, str]] = set()

    async def _list_active_workspaces(self) -> list[Workspace]:
        page_size = 500
        offset = 0
        all_workspaces: list[Workspace] = []
        async with self._session_provider.acquire() as session:
            repo = WorkspaceRepository(session)
            while True:
                batch = await repo.list_active_workspace_models(
                    limit=page_size,
                    offset=offset,
                    mode=self._workspace_mode,
                )
                all_workspaces.extend(batch)
                if len(batch) < page_size:
                    break
                offset += len(batch)
        return all_workspaces

    async def _is_already_dropped(self, workspace_id: str, local_date: str) -> bool:
        if self._redis is None:
            return (workspace_id, local_date) in self._in_memory_done
        done_key = f"{self._prefix}morning_drop:done:{workspace_id}:{local_date}"
        return bool(await self._redis.exists(done_key))

    async def _try_acquire_lock(self, workspace_id: str, local_date: str) -> bool:
        if self._redis is None:
            return True
        lock_key = f"{self._prefix}morning_drop:lock:{workspace_id}:{local_date}"
        return bool(await self._redis.set(lock_key, "1", nx=True, ex=self._lock_ttl_seconds))

    async def _mark_dropped(self, workspace_id: str, local_date: str) -> None:
        if self._redis is None:
            self._in_memory_done.add((workspace_id, local_date))
            return
        done_key = f"{self._prefix}morning_drop:done:{workspace_id}:{local_date}"
        await self._redis.set(done_key, "1", ex=self._done_ttl_seconds)

    async def _release_lock(self, workspace_id: str, local_date: str) -> None:
        if self._redis is None:
            return
        lock_key = f"{self._prefix}morning_drop:lock:{workspace_id}:{local_date}"
        await self._redis.delete(lock_key)

    async def run_once(
        self,
        *,
        now: datetime | None = None,
        force_all_timezones: bool = False,
    ) -> MorningDropRunSummary:
        """Execute one timezone-aware Morning Drop & contact-retry pass across workspaces."""
        current_time = _ensure_utc(now or datetime.now(UTC))
        summary = MorningDropRunSummary()

        if self._refresh_feeds_on_run and self._discovery is not None:
            try:
                await self._discovery.refresh_feeds(limit_per_feed=25)
            except Exception as exc:
                summary.errors += 1
                logger.warning("morning_drop_feed_refresh_failed", error_type=type(exc).__name__)

        workspaces = await self._list_active_workspaces()
        for ws in workspaces:
            summary.workspaces_checked += 1
            uid_str = str(ws.user_id)
            ws_str = str(ws.id)
            in_window, local_date = is_within_morning_drop_window(
                ws.timezone,
                current_time,
                target_hour=self._drop_hour_local,
                window_minutes=self._drop_window_minutes,
            )

            if not in_window and not force_all_timezones:
                summary.workspaces_skipped_window += 1
                summary.per_workspace.append(
                    MorningDropUserSummary(
                        user_id=uid_str,
                        workspace_id=ws_str,
                        local_date=local_date,
                        skipped_reason="outside_morning_window",
                    )
                )
                continue

            if await self._is_already_dropped(ws_str, local_date):
                summary.workspaces_skipped_already_dropped += 1
                summary.per_workspace.append(
                    MorningDropUserSummary(
                        user_id=uid_str,
                        workspace_id=ws_str,
                        local_date=local_date,
                        skipped_reason="already_dropped_today",
                    )
                )
                continue

            if not await self._try_acquire_lock(ws_str, local_date):
                continue

            bind_request_context(user_id=uid_str, workspace_id=ws_str)
            try:
                ws_summary = await self._matching.run_for_workspace(
                    user_id=ws.user_id,
                    workspace_id=ws.id,
                    now=current_time,
                    run_discovery_queries=self._run_discovery_queries,
                )
                await self._present_draft_ready_matches(
                    user_id=ws.user_id,
                    workspace_id=ws.id,
                    ws_summary=ws_summary,
                )
                await self._mark_dropped(ws_str, local_date)
                summary.workspaces_dropped += 1
                summary.total_draft_ready += ws_summary.leads_created_draft_ready
                summary.total_retrying_contact += ws_summary.leads_retrying_contact
                summary.total_promoted_from_retry += ws_summary.leads_promoted_from_retry
                summary.total_expired_retry += ws_summary.leads_expired_retry
                summary.total_skipped_saturation += ws_summary.leads_skipped_saturation
                summary.per_workspace.append(ws_summary)
            except Exception as exc:
                summary.errors += 1
                logger.exception(
                    "morning_drop_workspace_failed",
                    user_id=uid_str,
                    workspace_id=ws_str,
                    error_type=type(exc).__name__,
                )
            finally:
                await self._release_lock(ws_str, local_date)
                clear_request_context()

        logger.info(
            "morning_drop_pass_completed",
            workspaces_checked=summary.workspaces_checked,
            workspaces_dropped=summary.workspaces_dropped,
            total_draft_ready=summary.total_draft_ready,
            total_retrying_contact=summary.total_retrying_contact,
            total_promoted_from_retry=summary.total_promoted_from_retry,
            total_skipped_saturation=summary.total_skipped_saturation,
            errors=summary.errors,
        )
        return summary

    async def _present_draft_ready_matches(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        ws_summary: MorningDropUserSummary,
    ) -> int:
        if self._draft_presenter is None or self._identity_store is None:
            return 0
        draft_ready = [
            match
            for match in ws_summary.matches
            if match.status == LeadStatus.DRAFT_READY and match.lead_id
        ]
        if not draft_ready:
            return 0

        preferred = await self._identity_store.get_preferred_chat(
            str(user_id),
            workspace_id=str(workspace_id),
        )
        if preferred is None:
            logger.info(
                "morning_drop_no_preferred_chat",
                user_id=str(user_id),
                workspace_id=str(workspace_id),
                pending_leads=len(draft_ready),
            )
            return 0

        presented = 0
        for match in draft_ready:
            assert match.lead_id is not None
            try:
                await self._draft_presenter.present_lead_for_review(
                    user_id=user_id,
                    workspace_id=workspace_id,
                    lead_id=match.lead_id,
                    channel=preferred.channel,
                    chat_id=preferred.chat_id,
                    external_team_id=preferred.external_team_id,
                )
                presented += 1
            except Exception as exc:
                logger.warning(
                    "morning_drop_card_present_failed",
                    user_id=str(user_id),
                    workspace_id=str(workspace_id),
                    lead_id=match.lead_id,
                    error_type=type(exc).__name__,
                )
        return presented

    async def run_forever(self, stop_event: asyncio.Event | None = None) -> None:
        """Continuously run Morning Drop passes on `poll_interval_seconds` until stopped."""
        stopper = stop_event or asyncio.Event()
        logger.info("morning_drop_worker_started", poll_interval_s=self._poll_interval_seconds)
        while not stopper.is_set():
            try:
                await self.run_once()
            except Exception as exc:
                logger.exception("morning_drop_worker_loop_error", error_type=type(exc).__name__)
            with suppress(TimeoutError):
                await asyncio.wait_for(stopper.wait(), timeout=self._poll_interval_seconds)
        logger.info("morning_drop_worker_stopped")
