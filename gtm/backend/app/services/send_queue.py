"""Warm-up rate limiter, jittered Redis send queue (4-12 min), and Gmail dispatcher."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from redis.asyncio import Redis
from redis.exceptions import WatchError

from app.agents.profile_manager import AsyncSessionProvider
from app.core.config import Settings
from app.core.crypto import TokenCipher
from app.core.logging import get_logger
from app.db.repositories import (
    ApplicationLedgerRepository,
    OAuthCredentialRepository,
    SharedStartupRepository,
    WorkspaceRepository,
)
from app.domain.drafting import ApprovedSendPayload
from app.domain.email_dispatch import (
    EnqueueSendOutcome,
    GeneratedFollowUp,
    GmailSendResult,
    IntRangeRNG,
    QueuedEmailJob,
    SendJobKind,
    SendJobStatus,
    SendQueueRunSummary,
    WarmupStatus,
    compute_jittered_send_time,
    compute_next_followup_at,
    compute_warmup_status,
)
from app.domain.enums import EmailThreadStatus, LeadStatus, OAuthProvider, PlanTier, WorkspaceMode
from app.memory.store import TenantMemoryStore
from app.services.gmail_sender import (
    GmailAPIClient,
    GmailAuthRevokedError,
    GmailCredentialsMissingError,
    GmailSenderError,
    MissingResumeAssetError,
)
from app.services.resume_tailor import TailoredResumeService

logger = get_logger(__name__)

_DUE_ZSET_KEY = "send_queue:due"
_JOB_TTL_SECONDS = 30 * 24 * 3600
_RESERVED_TTL_SECONDS = 48 * 3600
_DEDUP_TTL_SECONDS = 7 * 24 * 3600
_MAX_ATTEMPTS = 3


class WarmupQuotaExceededError(RuntimeError):
    """Raised when a workspace has reached its daily warm-up or plan send limit."""

    def __init__(self, message: str, *, status: WarmupStatus) -> None:
        super().__init__(message)
        self.status = status


def _job_key(job_id: str, *, key_prefix: str = "") -> str:
    return f"{key_prefix}send_queue:job:{job_id}"


def _reserved_key(workspace_id: str, local_date: str, *, key_prefix: str = "") -> str:
    return f"{key_prefix}send_queue:reserved:{workspace_id}:{local_date}"


def _dedup_key(idempotency_key: str, *, key_prefix: str = "") -> str:
    return f"{key_prefix}send_queue:dedup:{idempotency_key}"


def _quota_lock_key(workspace_id: str, *, key_prefix: str = "") -> str:
    return f"{key_prefix}send_queue:quota_lock:{workspace_id}"


def _local_day_bounds_utc(timezone_name: str, now: datetime) -> tuple[datetime, datetime, str]:
    try:
        tz = ZoneInfo((timezone_name or "UTC").strip() or "UTC")
    except ZoneInfoNotFoundError:
        tz = ZoneInfo("UTC")

    utc_now = now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC)
    local_date = utc_now.astimezone(tz).date()
    start_local = datetime.combine(local_date, time.min, tzinfo=tz)
    end_local = datetime.combine(local_date + timedelta(days=1), time.min, tzinfo=tz)
    return start_local.astimezone(UTC), end_local.astimezone(UTC), local_date.isoformat()


class WarmupRateLimiter:
    """Enforces Day 1-3 (3/day), Day 4-7 (7/day), and Week 2+ (plan cap) send limits."""

    def __init__(
        self,
        *,
        session_provider: AsyncSessionProvider,
        redis_client: Redis,
        key_prefix: str = "",
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._sessions = session_provider
        self._redis = redis_client
        self._prefix = key_prefix
        self._clock = clock or (lambda: datetime.now(UTC))

    async def _count_active_reserved(self, workspace_id: str, local_date: str) -> int:
        res_key = _reserved_key(workspace_id, local_date, key_prefix=self._prefix)
        members = await self._redis.smembers(res_key)
        if not members:
            return 0
        active = 0
        stale: list[str] = []
        for raw_id in members:
            jid = raw_id.decode("utf-8") if isinstance(raw_id, bytes) else str(raw_id)
            raw_job = await self._redis.get(_job_key(jid, key_prefix=self._prefix))
            if not raw_job:
                stale.append(jid)
                continue
            job = QueuedEmailJob.model_validate_json(raw_job)
            if job.status in {SendJobStatus.QUEUED, SendJobStatus.DISPATCHING}:
                active += 1
            else:
                stale.append(jid)
        if stale:
            await self._redis.srem(res_key, *stale)
        return active

    async def get_status(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        now: datetime | None = None,
    ) -> WarmupStatus:
        """Compute current warm-up day, effective daily limit, and remaining quota."""
        current = now or self._clock()
        async with self._sessions.acquire() as session:
            ws_repo = WorkspaceRepository(session)
            workspace, user = await ws_repo.get_workspace_with_user(user_id, workspace_id)
            quota_override = await ws_repo.get_quota_override(user_id)
            start_utc, end_utc, local_date = _local_day_bounds_utc(workspace.timezone, current)
            sent_today = await ApplicationLedgerRepository(session).count_sent_emails_between(
                user_id=user_id,
                workspace_id=workspace_id,
                start_at=start_utc,
                end_at=end_utc,
            )
            plan_tier, _ = await ws_repo.resolve_effective_plan_tier(user_id, now=current)
            ws_daily_cap = workspace.daily_cap
            warmup_enabled = workspace.warmup_enabled
            warmup_started_at = workspace.warmup_started_at
            tz_name = workspace.timezone
            daily_cap_override = (
                quota_override.daily_send_cap_override if quota_override is not None else None
            )
            is_suspended = (not user.is_active) or bool(
                quota_override is not None and quota_override.is_suspended
            )

        queued_today = await self._count_active_reserved(str(workspace_id), local_date)
        return compute_warmup_status(
            plan_tier=plan_tier,
            workspace_daily_cap=ws_daily_cap,
            warmup_enabled=warmup_enabled,
            warmup_started_at=warmup_started_at,
            timezone_name=tz_name,
            sent_today=sent_today,
            queued_today=queued_today,
            now=current,
            daily_cap_override=daily_cap_override,
            is_suspended=is_suspended,
        )


class JitteredSendQueueService:
    """Queues approved emails with 4-12 min jitter and dispatches via GmailAPIClient."""

    def __init__(
        self,
        *,
        session_provider: AsyncSessionProvider,
        redis_client: Redis,
        gmail_client: GmailAPIClient,
        memory_store: TenantMemoryStore,
        cipher: TokenCipher,
        rate_limiter: WarmupRateLimiter | None = None,
        resume_tailor: TailoredResumeService | None = None,
        min_jitter_seconds: int = 240,
        max_jitter_seconds: int = 720,
        followup_step_1_days: int = 3,
        followup_step_2_days: int = 4,
        followup_step_3_days: int = 5,
        due_zset_key: str = _DUE_ZSET_KEY,
        key_prefix: str = "",
        clock: Callable[[], datetime] | None = None,
        rng: IntRangeRNG | None = None,
    ) -> None:
        self._sessions = session_provider
        self._redis = redis_client
        self._gmail = gmail_client
        self._memory = memory_store
        self._cipher = cipher
        self._prefix = key_prefix
        self._clock = clock or (lambda: datetime.now(UTC))
        self._limiter = rate_limiter or WarmupRateLimiter(
            session_provider=session_provider,
            redis_client=redis_client,
            key_prefix=key_prefix,
            clock=self._clock,
        )
        self._resume_tailor = resume_tailor
        self._min_jitter_seconds = min_jitter_seconds
        self._max_jitter_seconds = max_jitter_seconds
        self._step_1_days = followup_step_1_days
        self._step_2_days = followup_step_2_days
        self._step_3_days = followup_step_3_days
        self._due_zset_key = due_zset_key
        self._rng = rng

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        session_provider: AsyncSessionProvider,
        redis_client: Redis,
        memory_store: TenantMemoryStore,
        gmail_client: GmailAPIClient | None = None,
        http_client: httpx.AsyncClient | None = None,
        clock: Callable[[], datetime] | None = None,
        rng: IntRangeRNG | None = None,
    ) -> JitteredSendQueueService:
        """Build JitteredSendQueueService from application Settings."""
        cipher = TokenCipher.from_settings(settings)
        resolved_gmail = gmail_client or GmailAPIClient.from_settings(
            settings,
            session_provider=session_provider,
            http_client=http_client,
        )
        return cls(
            session_provider=session_provider,
            redis_client=redis_client,
            gmail_client=resolved_gmail,
            memory_store=memory_store,
            cipher=cipher,
            resume_tailor=TailoredResumeService() if settings.resume_tailoring_enabled else None,
            min_jitter_seconds=settings.send_jitter_min_seconds,
            max_jitter_seconds=settings.send_jitter_max_seconds,
            followup_step_1_days=settings.followup_step_1_days,
            followup_step_2_days=settings.followup_step_2_days,
            followup_step_3_days=settings.followup_step_3_days,
            due_zset_key=settings.send_queue_due_zset_key,
            key_prefix=settings.redis_key_prefix,
            clock=clock,
            rng=rng,
        )

    async def _require_gmail_credential(self, user_id: uuid.UUID) -> None:
        async with self._sessions.acquire() as session:
            cred = await OAuthCredentialRepository(session, self._cipher).get_active_credential(
                user_id=user_id,
                provider=OAuthProvider.GOOGLE_GMAIL,
            )
        if cred is None:
            raise GmailCredentialsMissingError(
                "No connected Gmail account found. Connect Gmail via OAuth before sending."
            )

    async def has_active_job(self, idempotency_key: str) -> bool:
        """Return True if a job for idempotency_key is currently QUEUED, DISPATCHING, or SENT."""
        existing_job_id = await self._redis.get(
            _dedup_key(idempotency_key, key_prefix=self._prefix)
        )
        if not existing_job_id:
            return False
        jid = (
            existing_job_id.decode("utf-8")
            if isinstance(existing_job_id, bytes)
            else str(existing_job_id)
        )
        raw_existing = await self._redis.get(_job_key(jid, key_prefix=self._prefix))
        if not raw_existing:
            return False
        existing_job = QueuedEmailJob.model_validate_json(raw_existing)
        return existing_job.status in {
            SendJobStatus.QUEUED,
            SendJobStatus.DISPATCHING,
            SendJobStatus.SENT,
        }

    async def _acquire_quota_lock(self, lock_key: str, *, retries: int = 10) -> str:
        token = uuid.uuid4().hex
        for attempt in range(retries):
            acquired = await self._redis.set(lock_key, token, nx=True, ex=30)
            if acquired:
                return token
            if attempt + 1 < retries:
                await asyncio.sleep(0.05)
        raise RuntimeError("Send queue quota lock contention; retry shortly.")

    async def _release_quota_lock(self, lock_key: str, token: str) -> None:
        current = await self._redis.get(lock_key)
        if current is None:
            return
        current_str = current.decode("utf-8") if isinstance(current, bytes) else str(current)
        if current_str == token:
            await self._redis.delete(lock_key)

    async def _enqueue_job(
        self,
        *,
        user_uuid: uuid.UUID,
        workspace_uuid: uuid.UUID,
        job_builder: Callable[[datetime, str, datetime], QueuedEmailJob],
        idempotency_key: str,
        check_initial_duplicate_for: tuple[uuid.UUID, str] | None = None,
        require_gmail_credential: bool = True,
        now: datetime | None = None,
    ) -> EnqueueSendOutcome:
        current = now or self._clock()
        if require_gmail_credential:
            await self._require_gmail_credential(user_uuid)

        lock_key = _quota_lock_key(str(workspace_uuid), key_prefix=self._prefix)
        lock_token = await self._acquire_quota_lock(lock_key)

        try:
            dedup_k = _dedup_key(idempotency_key, key_prefix=self._prefix)
            existing_job_id = await self._redis.get(dedup_k)
            if existing_job_id:
                jid = (
                    existing_job_id.decode("utf-8")
                    if isinstance(existing_job_id, bytes)
                    else str(existing_job_id)
                )
                raw_existing = await self._redis.get(_job_key(jid, key_prefix=self._prefix))
                existing_job = (
                    QueuedEmailJob.model_validate_json(raw_existing) if raw_existing else None
                )
                status_snap = await self._limiter.get_status(
                    user_id=user_uuid, workspace_id=workspace_uuid, now=current
                )
                return EnqueueSendOutcome(
                    status="ALREADY_QUEUED",
                    job=existing_job,
                    warmup=status_snap,
                    reason="Send job is already queued for this item.",
                )

            if check_initial_duplicate_for is not None:
                startup_uuid, recipient_email = check_initial_duplicate_for
                async with self._sessions.acquire() as session:
                    has_dup = await ApplicationLedgerRepository(session).has_existing_outreach(
                        user_id=user_uuid,
                        workspace_id=workspace_uuid,
                        startup_id=startup_uuid,
                        contact_email=recipient_email,
                    )
                if has_dup:
                    status_snap = await self._limiter.get_status(
                        user_id=user_uuid, workspace_id=workspace_uuid, now=current
                    )
                    return EnqueueSendOutcome(
                        status="DUPLICATE_OUTREACH",
                        warmup=status_snap,
                        reason="Startup or contact already exists in Layer 3 Ledger.",
                    )

            warmup_status = await self._limiter.get_status(
                user_id=user_uuid, workspace_id=workspace_uuid, now=current
            )
            if warmup_status.remaining_today <= 0:
                reason = (
                    "Free tier does not include Gmail sending; upgrade to unlock outreach."
                    if warmup_status.plan_tier == PlanTier.FREE
                    else (
                        f"Daily warm-up limit reached ({warmup_status.effective_daily_limit}/day "
                        f"on Day {warmup_status.warmup_day})."
                    )
                )
                return EnqueueSendOutcome(
                    status="QUOTA_EXCEEDED",
                    warmup=warmup_status,
                    reason=reason,
                )

            scheduled_for = compute_jittered_send_time(
                current,
                min_delay_seconds=self._min_jitter_seconds,
                max_delay_seconds=self._max_jitter_seconds,
                rng=self._rng,
            )
            job = job_builder(current, warmup_status.local_date, scheduled_for)
            score_ms = float(int(scheduled_for.timestamp() * 1000))
            res_key = _reserved_key(
                str(workspace_uuid), warmup_status.local_date, key_prefix=self._prefix
            )

            async with self._redis.pipeline(transaction=True) as pipe:
                pipe.set(
                    _job_key(job.job_id, key_prefix=self._prefix),
                    job.model_dump_json(),
                    ex=_JOB_TTL_SECONDS,
                )
                pipe.zadd(self._due_zset_key, {job.job_id: score_ms})
                pipe.sadd(res_key, job.job_id)
                pipe.expire(res_key, _RESERVED_TTL_SECONDS)
                pipe.set(dedup_k, job.job_id, nx=True, ex=_DEDUP_TTL_SECONDS)
                await pipe.execute()

            updated_status = warmup_status.model_copy(
                update={
                    "queued_today": warmup_status.queued_today + 1,
                    "remaining_today": max(0, warmup_status.remaining_today - 1),
                }
            )
            logger.info(
                "email_send_job_queued",
                job_id=job.job_id,
                kind=job.kind.value,
                user_id=job.user_id,
                workspace_id=job.workspace_id,
                scheduled_for=job.scheduled_for.isoformat(),
                warmup_day=updated_status.warmup_day,
                daily_limit=updated_status.effective_daily_limit,
            )
            return EnqueueSendOutcome(status="QUEUED", job=job, warmup=updated_status)
        finally:
            await self._release_quota_lock(lock_key, lock_token)

    async def enqueue_approved_send(
        self,
        payload: ApprovedSendPayload,
        *,
        require_gmail_credential: bool = True,
        now: datetime | None = None,
    ) -> EnqueueSendOutcome:
        """Validate warm-up quota and queue an HITL-approved initial email with 4-12m jitter."""
        user_uuid = uuid.UUID(payload.user_id)
        ws_uuid = uuid.UUID(payload.workspace_id)
        startup_uuid = uuid.UUID(payload.startup_id)
        idempotency_key = f"initial:{payload.lead_id}:{payload.recipient_email.strip().lower()}"

        def _build(current: datetime, local_date: str, scheduled_for: datetime) -> QueuedEmailJob:
            return QueuedEmailJob(
                job_id=uuid.uuid4().hex,
                idempotency_key=idempotency_key,
                kind=SendJobKind.INITIAL,
                user_id=payload.user_id,
                workspace_id=payload.workspace_id,
                lead_id=payload.lead_id,
                startup_id=payload.startup_id,
                company_name=payload.company_name,
                recipient_email=payload.recipient_email,
                target_kind=payload.target_kind,
                email_type_slug=payload.email_type_slug,
                subject=payload.subject,
                plain_body=payload.plain_body,
                proof_ids_used=list(payload.proof_ids_used),
                attach_resume_pdf=payload.attach_resume_pdf,
                sequence_step=0,
                local_date=local_date,
                scheduled_for=scheduled_for,
                created_at=current,
            )

        return await self._enqueue_job(
            user_uuid=user_uuid,
            workspace_uuid=ws_uuid,
            job_builder=_build,
            idempotency_key=idempotency_key,
            check_initial_duplicate_for=(startup_uuid, payload.recipient_email),
            require_gmail_credential=require_gmail_credential,
            now=now,
        )

    async def enqueue_followup(
        self,
        followup: GeneratedFollowUp,
        *,
        user_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        require_gmail_credential: bool = True,
        now: datetime | None = None,
    ) -> EnqueueSendOutcome:
        """Validate warm-up quota and queue a due Day +3/+7/+12 follow-up with 4-12m jitter."""
        user_uuid = uuid.UUID(str(user_id))
        ws_uuid = uuid.UUID(str(workspace_id))
        idempotency_key = f"followup:{followup.thread_id}:{followup.sequence_step}"

        def _build(current: datetime, local_date: str, scheduled_for: datetime) -> QueuedEmailJob:
            return QueuedEmailJob(
                job_id=uuid.uuid4().hex,
                idempotency_key=idempotency_key,
                kind=SendJobKind.FOLLOWUP,
                user_id=str(user_uuid),
                workspace_id=str(ws_uuid),
                lead_id=followup.lead_id,
                startup_id=followup.startup_id,
                thread_id=followup.thread_id,
                company_name=followup.company_name,
                recipient_email=followup.recipient_email,
                subject=followup.subject,
                plain_body=followup.plain_body,
                proof_ids_used=[followup.proof_id_used] if followup.proof_id_used else [],
                attach_resume_pdf=False,
                sequence_step=followup.sequence_step,
                gmail_thread_id=followup.gmail_thread_id,
                in_reply_to=followup.in_reply_to,
                references_header=followup.references_header,
                local_date=local_date,
                scheduled_for=scheduled_for,
                created_at=current,
            )

        return await self._enqueue_job(
            user_uuid=user_uuid,
            workspace_uuid=ws_uuid,
            job_builder=_build,
            idempotency_key=idempotency_key,
            require_gmail_credential=require_gmail_credential,
            now=now,
        )

    async def enqueue_from_hitl(self, payload: ApprovedSendPayload) -> None:
        """HITL `send_dispatcher` adapter enforcing warm-up quota and Gmail readiness."""
        outcome = await self.enqueue_approved_send(payload)
        if outcome.status == "QUOTA_EXCEEDED":
            raise WarmupQuotaExceededError(
                outcome.reason or "Daily warm-up quota reached.",
                status=outcome.warmup,
            )

    async def pop_due_jobs(
        self,
        *,
        now: datetime | None = None,
        limit: int = 50,
    ) -> list[QueuedEmailJob]:
        """Atomically claim due send jobs using Redis WATCH/MULTI/EXEC."""
        current = now or self._clock()
        now_ms = int(current.timestamp() * 1000)
        due_ids = await self._redis.zrangebyscore(
            self._due_zset_key,
            min="-inf",
            max=float(now_ms),
            start=0,
            num=limit,
        )
        claimed: list[QueuedEmailJob] = []
        for raw_id in due_ids:
            job_id = raw_id.decode("utf-8") if isinstance(raw_id, bytes) else str(raw_id)
            j_key = _job_key(job_id, key_prefix=self._prefix)
            async with self._redis.pipeline(transaction=True) as pipe:
                try:
                    await pipe.watch(j_key)
                    score = await pipe.zscore(self._due_zset_key, job_id)
                    if score is None or float(score) > float(now_ms):
                        await pipe.unwatch()  # type: ignore[no-untyped-call]
                        continue
                    raw_job = await pipe.get(j_key)
                    if not raw_job:
                        pipe.multi()  # type: ignore[no-untyped-call]
                        pipe.zrem(self._due_zset_key, job_id)
                        await pipe.execute()
                        continue
                    job = QueuedEmailJob.model_validate_json(raw_job)
                    updated = job.model_copy(
                        update={
                            "status": SendJobStatus.DISPATCHING,
                            "attempts": job.attempts + 1,
                        }
                    )
                    pipe.multi()  # type: ignore[no-untyped-call]
                    pipe.zrem(self._due_zset_key, job_id)
                    pipe.set(j_key, updated.model_dump_json(), ex=_JOB_TTL_SECONDS)
                    await pipe.execute()
                    claimed.append(updated)
                except WatchError:
                    continue
        return claimed

    async def _finalize_job_state(
        self,
        job: QueuedEmailJob,
        *,
        status: SendJobStatus,
        last_error: str | None = None,
        reschedule_at: datetime | None = None,
    ) -> None:
        updated = job.model_copy(update={"status": status, "last_error": last_error})
        res_key = _reserved_key(job.workspace_id, job.local_date, key_prefix=self._prefix)
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.set(
                _job_key(job.job_id, key_prefix=self._prefix),
                updated.model_dump_json(),
                ex=_JOB_TTL_SECONDS,
            )
            if reschedule_at is not None and status == SendJobStatus.QUEUED:
                pipe.zadd(
                    self._due_zset_key, {job.job_id: float(int(reschedule_at.timestamp() * 1000))}
                )
            else:
                pipe.srem(res_key, job.job_id)
            await pipe.execute()

    async def dispatch_job(
        self,
        job: QueuedEmailJob,
        *,
        now: datetime | None = None,
    ) -> GmailSendResult | None:
        """Dispatch one claimed job through GmailAPIClient and record Layer 3 Ledger."""
        user_uuid = uuid.UUID(job.user_id)
        ws_uuid = uuid.UUID(job.workspace_id)
        lead_uuid = uuid.UUID(job.lead_id)
        startup_uuid = uuid.UUID(job.startup_id)
        sent_at = now or self._clock()

        async with self._sessions.acquire() as session:
            ws_repo = WorkspaceRepository(session)
            tenant_user = await ws_repo.get_user_by_id(user_uuid)
            quota_override = await ws_repo.get_quota_override(user_uuid)
            if (
                tenant_user is None
                or not tenant_user.is_active
                or (quota_override is not None and quota_override.is_suspended)
            ):
                await self._finalize_job_state(
                    job,
                    status=SendJobStatus.CANCELLED,
                    last_error="tenant_suspended",
                )
                return None

            ledger = ApplicationLedgerRepository(session)
            if job.kind == SendJobKind.INITIAL:
                lead = await ledger.get_lead(
                    user_id=user_uuid,
                    workspace_id=ws_uuid,
                    lead_id=lead_uuid,
                )
                if lead is None or lead.status in {
                    LeadStatus.SKIPPED.value,
                    LeadStatus.SENT.value,
                    LeadStatus.BOUNCED.value,
                }:
                    await self._finalize_job_state(
                        job,
                        status=SendJobStatus.CANCELLED,
                        last_error=f"lead_inactive:{lead.status if lead else 'missing'}",
                    )
                    return None
                if await ledger.has_existing_outreach(
                    user_id=user_uuid,
                    workspace_id=ws_uuid,
                    startup_id=startup_uuid,
                    contact_email=job.recipient_email,
                ):
                    await self._finalize_job_state(
                        job, status=SendJobStatus.CANCELLED, last_error="duplicate_outreach"
                    )
                    return None
            else:
                if not job.thread_id:
                    await self._finalize_job_state(
                        job, status=SendJobStatus.FAILED, last_error="missing_thread_id"
                    )
                    return None
                thread, _, _ = await ledger.get_thread_with_history(
                    user_id=user_uuid,
                    workspace_id=ws_uuid,
                    thread_id=uuid.UUID(job.thread_id),
                )
                if (
                    thread.status != EmailThreadStatus.ACTIVE.value
                    or thread.followup_step >= job.sequence_step
                ):
                    await self._finalize_job_state(
                        job,
                        status=SendJobStatus.CANCELLED,
                        last_error=f"thread_not_active_or_step_sent:{thread.status}",
                    )
                    return None

        profile = await self._memory.get_profile(
            user_id=job.user_id,
            workspace_id=job.workspace_id,
        )
        attachment_filename: str | None = None
        attachment_bytes: bytes | None = None
        if job.attach_resume_pdf:
            loaded = await self._memory.get_resume_pdf(
                user_id=job.user_id,
                workspace_id=job.workspace_id,
            )
            if self._resume_tailor is not None and profile.workspace_mode == WorkspaceMode.JOB_HUNT:
                proof_cards = await self._memory.list_all_proof_cards(user_id=job.user_id)
                async with self._sessions.acquire() as session:
                    startup = await SharedStartupRepository(session).get_startup_by_id(startup_uuid)
                tailored = self._resume_tailor.build_tailored_attachment(
                    profile=profile,
                    proof_cards=proof_cards,
                    company_name=startup.company_name if startup else job.company_name,
                    startup_domain=startup.domain if startup else "",
                    startup_description=startup.description if startup else None,
                    funding_summary=startup.funding_summary if startup else None,
                    target_roles=list(startup.target_roles or []) if startup else [],
                    prioritized_proof_ids=list(job.proof_ids_used),
                    fallback_pdf_bytes=loaded[1] if loaded is not None else None,
                    fallback_filename=loaded[0].filename if loaded is not None else None,
                )
                if tailored is None:
                    await self._finalize_job_state(
                        job,
                        status=SendJobStatus.FAILED,
                        last_error="MissingResumeAssetError",
                    )
                    raise MissingResumeAssetError(
                        f"Resume PDF attachment requested for workspace {job.workspace_id} "
                        "but no resume PDF or proof cards are stored."
                    )
                attachment_filename, attachment_bytes = tailored
            else:
                if loaded is None:
                    await self._finalize_job_state(
                        job,
                        status=SendJobStatus.FAILED,
                        last_error="MissingResumeAssetError",
                    )
                    raise MissingResumeAssetError(
                        f"Resume PDF attachment requested for workspace {job.workspace_id} "
                        "but no resume PDF is stored."
                    )
                meta, attachment_bytes = loaded
                attachment_filename = meta.filename

        try:
            result = await self._gmail.send_message(
                user_id=user_uuid,
                to_email=job.recipient_email,
                subject=job.subject,
                plain_body=job.plain_body,
                from_name=profile.full_name,
                gmail_thread_id=job.gmail_thread_id,
                in_reply_to=job.in_reply_to,
                references_header=job.references_header,
                attachment_filename=attachment_filename,
                attachment_bytes=attachment_bytes,
                now=sent_at,
            )
        except (GmailCredentialsMissingError, GmailAuthRevokedError, ValueError) as exc:
            await self._finalize_job_state(
                job,
                status=SendJobStatus.FAILED,
                last_error=type(exc).__name__,
            )
            raise
        except GmailSenderError as exc:
            if job.attempts < _MAX_ATTEMPTS:
                backoff = sent_at + timedelta(seconds=60 * job.attempts)
                await self._finalize_job_state(
                    job,
                    status=SendJobStatus.QUEUED,
                    last_error=type(exc).__name__,
                    reschedule_at=backoff,
                )
            else:
                await self._finalize_job_state(
                    job,
                    status=SendJobStatus.FAILED,
                    last_error=type(exc).__name__,
                )
            raise

        next_followup_at = compute_next_followup_at(
            sent_at,
            completed_step=job.sequence_step,
            step_1_days=self._step_1_days,
            step_2_days=self._step_2_days,
            step_3_days=self._step_3_days,
        )

        async with self._sessions.acquire() as session:
            await WorkspaceRepository(session).ensure_warmup_started(
                user_uuid,
                ws_uuid,
                started_at=sent_at,
            )
            await ApplicationLedgerRepository(session).record_sent_email(
                user_id=user_uuid,
                workspace_id=ws_uuid,
                lead_id=lead_uuid,
                startup_id=startup_uuid,
                contact_email=job.recipient_email,
                gmail_thread_id=result.gmail_thread_id,
                gmail_message_id=result.gmail_message_id,
                rfc_message_id_header=result.rfc_message_id_header,
                subject=job.subject,
                plain_body=job.plain_body,
                proof_points_used=list(job.proof_ids_used),
                next_followup_at=next_followup_at,
                has_resume_attachment=attachment_bytes is not None,
                email_type_slug=job.email_type_slug,
                sent_at=sent_at,
            )

        await self._finalize_job_state(job, status=SendJobStatus.SENT)
        return result

    async def cancel_pending_followups_for_thread(
        self,
        thread_id: str,
        *,
        reason: str = "thread_state_changed",
    ) -> int:
        """Cancel any queued follow-up jobs and pending HITL proposals for `thread_id`."""
        cancelled = 0
        for step in (1, 2, 3):
            await self._redis.delete(f"{self._prefix}followup:hitl_pending:{thread_id}:{step}")
            idem_key = f"followup:{thread_id}:{step}"
            raw_job_id = await self._redis.get(_dedup_key(idem_key, key_prefix=self._prefix))
            if not raw_job_id:
                continue
            jid = raw_job_id.decode("utf-8") if isinstance(raw_job_id, bytes) else str(raw_job_id)
            raw_job = await self._redis.get(_job_key(jid, key_prefix=self._prefix))
            if not raw_job:
                continue
            job = QueuedEmailJob.model_validate_json(raw_job)
            if job.status in {SendJobStatus.QUEUED, SendJobStatus.DISPATCHING}:
                await self._redis.zrem(self._due_zset_key, job.job_id)
                await self._finalize_job_state(
                    job,
                    status=SendJobStatus.CANCELLED,
                    last_error=reason,
                )
                cancelled += 1
        return cancelled

    async def process_due_jobs(
        self,
        *,
        now: datetime | None = None,
        limit: int = 50,
    ) -> SendQueueRunSummary:
        """Pop and dispatch all due jittered email jobs."""
        current = now or self._clock()
        jobs = await self.pop_due_jobs(now=current, limit=limit)
        summary = SendQueueRunSummary(jobs_due=len(jobs))
        for job in jobs:
            try:
                res = await self.dispatch_job(job, now=current)
                if res is None:
                    summary.jobs_skipped_inactive += 1
                else:
                    summary.jobs_sent += 1
            except (GmailCredentialsMissingError, GmailAuthRevokedError, MissingResumeAssetError):
                summary.jobs_failed += 1
            except GmailSenderError:
                if job.attempts < _MAX_ATTEMPTS:
                    summary.jobs_retried += 1
                else:
                    summary.jobs_failed += 1
            except Exception as exc:
                logger.exception(
                    "send_queue_dispatch_unexpected_error",
                    job_id=job.job_id,
                    error_type=type(exc).__name__,
                )
                await self._finalize_job_state(
                    job,
                    status=SendJobStatus.FAILED,
                    last_error=type(exc).__name__,
                )
                summary.jobs_failed += 1
        return summary
