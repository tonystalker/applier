"""Weekly background worker keeping user Layer 2 Proof Cards fresh automatically."""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import UTC, datetime, timedelta

from redis.asyncio import Redis

from app.core.logging import bind_request_context, clear_request_context, get_logger
from app.domain.crawler import (
    InvalidSourceURLError,
    RecrawlSummary,
    normalize_source_url,
    parse_github_url,
)
from app.domain.memory import ProofCardSchema
from app.memory.pipeline import LinkIngestionPipeline
from app.memory.store import TenantMemoryStore

logger = get_logger(__name__)

WorkspaceLister = Callable[[], Awaitable[list[tuple[str, str]]]]


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _latest_crawl_for_url(
    normalized_url: str,
    cards: list[ProofCardSchema],
) -> datetime | None:
    """Return the most recent `last_crawled_at` matching a URL or its GitHub owner profile."""
    latest: datetime | None = None
    gh_target = parse_github_url(normalized_url)
    gh_profile_owner = gh_target.owner.lower() if (gh_target and gh_target.is_profile) else None

    for card in cards:
        try:
            card_url = normalize_source_url(card.source_url)
        except InvalidSourceURLError:
            continue

        matched = card_url == normalized_url
        if not matched and gh_profile_owner is not None:
            card_gh = parse_github_url(card_url)
            if card_gh is not None and card_gh.owner.lower() == gh_profile_owner:
                matched = True

        if matched:
            crawled_at = _ensure_utc(card.last_crawled_at)
            if latest is None or crawled_at > latest:
                latest = crawled_at

    return latest


class WeeklyRecrawlWorker:
    """Re-crawls stale user links across Layer 1 `active_links` and Layer 2 Proof Cards."""

    def __init__(
        self,
        *,
        workspace_lister: WorkspaceLister,
        memory_store: TenantMemoryStore,
        pipeline: LinkIngestionPipeline,
        redis_client: Redis | None = None,
        recrawl_interval_days: int = 7,
        poll_interval_seconds: float = 3600.0,
        lock_ttl_seconds: int = 300,
    ) -> None:
        self._workspace_lister = workspace_lister
        self._memory = memory_store
        self._pipeline = pipeline
        self._redis = redis_client
        self._interval = timedelta(days=recrawl_interval_days)
        self._poll_interval_seconds = poll_interval_seconds
        self._lock_ttl_seconds = lock_ttl_seconds

    async def _try_acquire_lock(self, *, user_id: str, normalized_url: str) -> bool:
        if self._redis is None:
            return True
        url_hash = hashlib.sha256(normalized_url.encode("utf-8")).hexdigest()[:16]
        lock_key = f"recrawl:lock:{user_id}:{url_hash}"
        acquired = await self._redis.set(lock_key, "1", nx=True, ex=self._lock_ttl_seconds)
        return bool(acquired)

    async def _candidate_urls_for_workspace(
        self,
        *,
        user_id: str,
        workspace_id: str,
    ) -> tuple[list[str], list[ProofCardSchema]]:
        profile = await self._memory.get_profile(user_id=user_id, workspace_id=workspace_id)
        cards = await self._memory.list_proof_cards(user_id=user_id, limit=1000)

        ordered_urls: list[str] = []
        seen: set[str] = set()

        # Prioritize Layer 1 active_links first (e.g., GitHub profile URL refreshes child repos).
        for raw_link in profile.active_links.values():
            try:
                normalized = normalize_source_url(str(raw_link))
            except InvalidSourceURLError:
                continue
            if normalized not in seen:
                seen.add(normalized)
                ordered_urls.append(normalized)

        for card in cards:
            try:
                normalized = normalize_source_url(card.source_url)
            except InvalidSourceURLError:
                continue
            if normalized not in seen:
                seen.add(normalized)
                ordered_urls.append(normalized)

        return ordered_urls, cards

    def _is_stale(
        self,
        normalized_url: str,
        cards: list[ProofCardSchema],
        *,
        now: datetime,
    ) -> bool:
        latest = _latest_crawl_for_url(normalized_url, cards)
        if latest is None:
            return True
        return (now - latest) >= self._interval

    async def run_once(self, *, now: datetime | None = None) -> RecrawlSummary:
        """Scan active workspaces once and re-crawl any links older than `recrawl_interval_days`."""
        current_time = _ensure_utc(now or datetime.now(UTC))
        summary = RecrawlSummary()
        workspaces = await self._workspace_lister()
        checked_users: set[str] = set()

        for user_id, workspace_id in workspaces:
            summary.tenants_checked += 1
            bind_request_context(user_id=user_id, workspace_id=workspace_id)
            try:
                candidates, cards = await self._candidate_urls_for_workspace(
                    user_id=user_id,
                    workspace_id=workspace_id,
                )
                # Refresh active_links for each workspace, but avoid re-crawling Layer 2
                # cards twice in the same pass if a user owns multiple workspaces.
                user_already_checked = user_id in checked_users
                checked_users.add(user_id)

                for url in candidates:
                    if user_already_checked and not self._is_stale(url, cards, now=current_time):
                        continue
                    if not self._is_stale(url, cards, now=current_time):
                        continue
                    if not await self._try_acquire_lock(user_id=user_id, normalized_url=url):
                        continue

                    try:
                        result = await self._pipeline.ingest_url(user_id=user_id, url=url)
                        summary.urls_recrawled += 1
                        summary.cards_upserted += len(result.cards_upserted)
                        summary.cards_pruned += result.cards_pruned
                        # Refresh card snapshot so child repo URLs aren't re-crawled redundantly.
                        cards = await self._memory.list_proof_cards(user_id=user_id, limit=1000)
                    except Exception as exc:
                        summary.errors += 1
                        logger.warning(
                            "weekly_recrawl_url_failed",
                            user_id=user_id,
                            url=url,
                            error_type=type(exc).__name__,
                        )
            except Exception as exc:
                summary.errors += 1
                logger.exception(
                    "weekly_recrawl_tenant_failed",
                    user_id=user_id,
                    workspace_id=workspace_id,
                    error_type=type(exc).__name__,
                )
            finally:
                clear_request_context()

        logger.info(
            "weekly_recrawl_pass_completed",
            tenants_checked=summary.tenants_checked,
            urls_recrawled=summary.urls_recrawled,
            cards_upserted=summary.cards_upserted,
            cards_pruned=summary.cards_pruned,
            errors=summary.errors,
        )
        return summary

    async def run_forever(self, stop_event: asyncio.Event | None = None) -> None:
        """Continuously run periodic re-crawl passes until stop_event is set."""
        stopper = stop_event or asyncio.Event()
        logger.info("weekly_recrawl_worker_started", poll_interval_s=self._poll_interval_seconds)
        while not stopper.is_set():
            try:
                await self.run_once()
            except Exception as exc:
                logger.exception("weekly_recrawl_worker_loop_error", error_type=type(exc).__name__)
            with suppress(TimeoutError):
                await asyncio.wait_for(stopper.wait(), timeout=self._poll_interval_seconds)
        logger.info("weekly_recrawl_worker_stopped")
