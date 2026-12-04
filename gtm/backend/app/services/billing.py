"""Merchant of Record (Dodo Payments & Paddle) billing service, webhook verifier, and store."""

from __future__ import annotations

import base64
import hashlib
import hmac
import uuid
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict
from redis.asyncio import Redis

from app.agents.profile_manager import AsyncSessionProvider
from app.core.config import Settings
from app.core.logging import get_logger
from app.core.security import verify_hmac_sha256
from app.db.repositories import BillingRepository, WorkspaceRepository
from app.domain.admin import redact_secrets
from app.domain.billing import (
    BillingProvider,
    BillingSubscriptionRecord,
    BillingWebhookEvent,
    CheckoutSessionResult,
    PlanEntitlement,
    SubscriptionStatus,
    get_product_plan_entitlement,
    is_plan_allowed_for_product,
    resolve_plan_tier_from_hint,
    should_downgrade_to_free,
)
from app.domain.enums import PlanTier, ProductLine

logger = get_logger(__name__)

_DEFAULT_WEBHOOK_TOLERANCE_SECONDS = 300
_DEDUP_TTL_SECONDS = 7 * 24 * 3600


class BillingError(RuntimeError):
    """Raised when MoR billing checkout or webhook processing fails."""


class BillingWebhookResult(BaseModel):
    """Outcome of processing a Dodo or Paddle billing webhook."""

    model_config = ConfigDict(extra="forbid")

    status: str
    provider: BillingProvider
    event_id: str
    user_id: str | None = None
    effective_plan_tier: PlanTier | None = None


def _get_header_ci(headers: Mapping[str, str], name: str) -> str | None:
    target = name.lower()
    for key, value in headers.items():
        if key.lower() == target:
            return value
    return None


def _parse_datetime(raw: Any) -> datetime | None:
    if isinstance(raw, datetime):
        return raw.replace(tzinfo=UTC) if raw.tzinfo is None else raw.astimezone(UTC)
    if not isinstance(raw, str) or not raw.strip():
        return None
    cleaned = raw.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(cleaned)
        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
    except ValueError:
        return None


def _decode_standard_webhook_secret(secret: str) -> bytes:
    cleaned = secret.strip()
    if cleaned.startswith("whsec_"):
        raw_b64 = cleaned.removeprefix("whsec_")
        try:
            return base64.b64decode(raw_b64)
        except Exception:
            return cleaned.encode("utf-8")
    return cleaned.encode("utf-8")


def verify_dodo_webhook_signature(
    secret: str,
    headers: Mapping[str, str],
    raw_body: bytes,
    *,
    now: datetime | None = None,
    tolerance_seconds: int = _DEFAULT_WEBHOOK_TOLERANCE_SECONDS,
) -> bool:
    """Verify Dodo Payments Standard Webhooks or X-Dodo-Signature HMAC in constant time."""
    if not secret or not secret.strip():
        return False

    wh_id = _get_header_ci(headers, "webhook-id")
    wh_ts = _get_header_ci(headers, "webhook-timestamp")
    wh_sig = _get_header_ci(headers, "webhook-signature")

    if wh_id and wh_ts and wh_sig:
        try:
            ts_int = int(wh_ts.strip())
        except ValueError:
            return False
        current_ts = int((now or datetime.now(UTC)).timestamp())
        if abs(current_ts - ts_int) > tolerance_seconds:
            return False

        signed_payload = f"{wh_id.strip()}.{wh_ts.strip()}.".encode() + raw_body
        key_bytes = _decode_standard_webhook_secret(secret)
        digest_b64 = base64.b64encode(
            hmac.new(key_bytes, signed_payload, hashlib.sha256).digest()
        ).decode("ascii")
        expected = f"v1,{digest_b64}"
        return any(hmac.compare_digest(expected, token.strip()) for token in wh_sig.strip().split())

    hex_sig = _get_header_ci(headers, "X-Dodo-Signature") or _get_header_ci(
        headers, "Dodo-Signature"
    )
    if hex_sig:
        cleaned = hex_sig.strip()
        prefix = "sha256=" if cleaned.startswith("sha256=") else ""
        return verify_hmac_sha256(secret.strip(), raw_body, cleaned, prefix=prefix)

    return False


def verify_paddle_webhook_signature(
    secret: str,
    headers: Mapping[str, str],
    raw_body: bytes,
    *,
    now: datetime | None = None,
    tolerance_seconds: int = _DEFAULT_WEBHOOK_TOLERANCE_SECONDS,
) -> bool:
    """Verify Paddle-Signature (ts=<epoch>;h1=<hex>) HMAC-SHA256 header in constant time."""
    if not secret or not secret.strip():
        return False

    sig_header = _get_header_ci(headers, "Paddle-Signature")
    if not sig_header:
        return False

    parts: dict[str, str] = {}
    for segment in sig_header.split(";"):
        if "=" not in segment:
            continue
        k, v = segment.split("=", 1)
        parts[k.strip()] = v.strip()

    ts_raw = parts.get("ts")
    h1_raw = parts.get("h1")
    if not ts_raw or not h1_raw:
        return False

    try:
        ts_int = int(ts_raw)
    except ValueError:
        return False

    current_ts = int((now or datetime.now(UTC)).timestamp())
    if abs(current_ts - ts_int) > tolerance_seconds:
        return False

    signed_payload = f"{ts_raw}:".encode() + raw_body
    expected = hmac.new(secret.strip().encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, h1_raw.lower())


def _map_status(raw_status: str | None, event_type: str) -> SubscriptionStatus:
    evt = event_type.strip().lower()
    st = (raw_status or "").strip().lower()

    if "expired" in evt or st == "expired":
        return SubscriptionStatus.EXPIRED
    if "cancel" in evt or st in {"cancelled", "canceled"}:
        return SubscriptionStatus.CANCELLED
    if "pause" in evt or st == "paused":
        return SubscriptionStatus.PAUSED
    if "past_due" in evt or "on_hold" in evt or "failed" in evt or st in {"past_due", "on_hold"}:
        return SubscriptionStatus.PAST_DUE
    if "trial" in evt or st == "trialing":
        return SubscriptionStatus.TRIALING
    return SubscriptionStatus.ACTIVE


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def parse_dodo_webhook_event(
    payload: dict[str, Any],
    *,
    headers: Mapping[str, str] | None = None,
    product_map: dict[str, PlanTier] | None = None,
) -> BillingWebhookEvent:
    """Normalize a Dodo Payments webhook payload into BillingWebhookEvent."""
    raw_data = payload.get("data")
    data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else payload
    metadata = _as_dict(data.get("metadata"))
    customer = _as_dict(data.get("customer"))

    event_type = str(payload.get("type") or payload.get("event_type") or "subscription.updated")
    hdr_id = _get_header_ci(headers, "webhook-id") if headers else None
    raw_event_id = payload.get("id") or payload.get("event_id") or hdr_id
    if raw_event_id:
        event_id = str(raw_event_id)
    else:
        digest = hashlib.sha256(
            f"{event_type}:{data.get('subscription_id')}:{data.get('status')}:{raw_data}".encode()
        ).hexdigest()[:24]
        event_id = f"dodo_{digest}"

    user_id = metadata.get("user_id") or data.get("user_id")
    customer_email = customer.get("email") or data.get("customer_email") or metadata.get("email")
    customer_id = customer.get("customer_id") or data.get("customer_id")
    subscription_id = data.get("subscription_id") or data.get("id")
    product_id = data.get("product_id") or metadata.get("product_id")

    plan_tier = resolve_plan_tier_from_hint(
        str(product_id) if product_id else None,
        product_map=product_map,
    ) or resolve_plan_tier_from_hint(
        str(metadata.get("plan_tier") or ""),
        product_map=product_map,
    )
    raw_status = data.get("status")
    status = _map_status(str(raw_status) if raw_status is not None else None, event_type)
    period_end = _parse_datetime(
        data.get("next_billing_date") or data.get("current_period_end") or data.get("expires_at")
    )

    return BillingWebhookEvent(
        provider=BillingProvider.DODO,
        event_id=event_id,
        event_type=event_type,
        user_id=str(user_id) if user_id else None,
        customer_email=str(customer_email).strip().lower() if customer_email else None,
        customer_id=str(customer_id) if customer_id else None,
        subscription_id=str(subscription_id) if subscription_id else None,
        plan_tier=plan_tier,
        status=status,
        current_period_end=period_end,
        cancel_at_period_end=bool(data.get("cancel_at_next_billing_date", False)),
        raw_payload=payload,
    )


def parse_paddle_webhook_event(
    payload: dict[str, Any],
    *,
    product_map: dict[str, PlanTier] | None = None,
) -> BillingWebhookEvent:
    """Normalize a Paddle Billing webhook payload into BillingWebhookEvent."""
    raw_data = payload.get("data")
    data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else payload
    custom_data = _as_dict(data.get("custom_data"))
    raw_items = data.get("items")
    items: list[Any] = raw_items if isinstance(raw_items, list) else []

    price_id: str | None = None
    if items and isinstance(items[0], dict):
        first_item: dict[str, Any] = items[0]
        price_obj = first_item.get("price")
        if isinstance(price_obj, dict) and price_obj.get("id"):
            price_id = str(price_obj["id"])
        elif first_item.get("price_id"):
            price_id = str(first_item["price_id"])

    event_type = str(payload.get("event_type") or "subscription.updated")
    event_id = str(payload.get("event_id") or payload.get("notification_id") or uuid.uuid4().hex)
    user_id = custom_data.get("user_id")
    customer_id = data.get("customer_id")
    subscription_id = data.get("id") or data.get("subscription_id")
    customer_email = custom_data.get("email") or data.get("customer_email")

    plan_tier = resolve_plan_tier_from_hint(
        str(price_id) if price_id else None,
        product_map=product_map,
    ) or resolve_plan_tier_from_hint(
        str(custom_data.get("plan_tier") or ""),
        product_map=product_map,
    )
    raw_status = data.get("status")
    status = _map_status(str(raw_status) if raw_status is not None else None, event_type)
    billing_period = _as_dict(data.get("current_billing_period"))
    period_end = _parse_datetime(billing_period.get("ends_at") or data.get("next_billed_at"))
    sched_change = _as_dict(data.get("scheduled_change"))
    cancel_at_end = sched_change.get("action") == "cancel"

    return BillingWebhookEvent(
        provider=BillingProvider.PADDLE,
        event_id=event_id,
        event_type=event_type,
        user_id=str(user_id) if user_id else None,
        customer_email=str(customer_email).strip().lower() if customer_email else None,
        customer_id=str(customer_id) if customer_id else None,
        subscription_id=str(subscription_id) if subscription_id else None,
        plan_tier=plan_tier,
        status=status,
        current_period_end=period_end,
        cancel_at_period_end=cancel_at_end,
        raw_payload=payload,
    )


class BillingStore(ABC):
    """Abstract store persisting subscription records and webhook idempotency keys."""

    @abstractmethod
    async def claim_webhook_event(self, provider: BillingProvider, event_id: str) -> bool:
        """Return True if this webhook event_id has not been processed yet."""

    async def release_webhook_event(self, provider: BillingProvider, event_id: str) -> None:
        """Release a claimed webhook event_id if transient processing failed."""
        del provider, event_id
        return None

    async def mark_webhook_event(
        self,
        provider: BillingProvider,
        event_id: str,
        *,
        event_type: str,
        user_id: uuid.UUID | None,
        status: str,
        payload_json: dict[str, Any] | None = None,
        error_message: str | None = None,
        received_at: datetime | None = None,
    ) -> None:
        """Update durable audit metadata on a claimed webhook event."""
        del (
            provider,
            event_id,
            event_type,
            user_id,
            status,
            payload_json,
            error_message,
            received_at,
        )
        return None

    @abstractmethod
    async def save_subscription(self, record: BillingSubscriptionRecord) -> None:
        """Persist subscription record and customer/subscription lookup indexes."""

    @abstractmethod
    async def get_subscription(
        self,
        user_id: str,
        *,
        provider: BillingProvider | None = None,
    ) -> BillingSubscriptionRecord | None:
        """Load the latest subscription record for user_id (optionally filtered by provider)."""

    @abstractmethod
    async def resolve_user_id(
        self,
        provider: BillingProvider,
        *,
        customer_id: str | None = None,
        subscription_id: str | None = None,
    ) -> str | None:
        """Resolve owning user_id from provider customer_id or subscription_id."""


class RedisBillingStore(BillingStore):
    """Redis-backed subscription store with atomic webhook deduplication."""

    def __init__(self, redis_client: Redis, *, key_prefix: str = "") -> None:
        self._redis = redis_client
        self._prefix = key_prefix

    def _k(self, key: str) -> str:
        return f"{self._prefix}{key}"

    async def claim_webhook_event(self, provider: BillingProvider, event_id: str) -> bool:
        key = self._k(f"billing:dedup:{provider.value}:{event_id}")
        acquired = await self._redis.set(key, "1", nx=True, ex=_DEDUP_TTL_SECONDS)
        return bool(acquired)

    async def release_webhook_event(self, provider: BillingProvider, event_id: str) -> None:
        await self._redis.delete(self._k(f"billing:dedup:{provider.value}:{event_id}"))

    async def save_subscription(self, record: BillingSubscriptionRecord) -> None:
        payload = record.model_dump_json()
        await self._redis.set(
            self._k(f"billing:sub:{record.user_id}:{record.provider.value}"), payload
        )
        # Keep primary cache pointing to an active subscription if switching/stale-cancelling
        existing_primary = await self.get_subscription(record.user_id)
        if not (
            should_downgrade_to_free(record.status)
            and existing_primary is not None
            and existing_primary.provider != record.provider
            and existing_primary.status in {SubscriptionStatus.ACTIVE, SubscriptionStatus.TRIALING}
        ):
            await self._redis.set(self._k(f"billing:sub:{record.user_id}"), payload)
        if record.customer_id:
            await self._redis.set(
                self._k(f"billing:cust:{record.provider.value}:{record.customer_id}"),
                record.user_id,
            )
        if record.subscription_id:
            await self._redis.set(
                self._k(f"billing:sub_idx:{record.provider.value}:{record.subscription_id}"),
                record.user_id,
            )

    async def get_subscription(
        self,
        user_id: str,
        *,
        provider: BillingProvider | None = None,
    ) -> BillingSubscriptionRecord | None:
        if provider is not None:
            raw_prov = await self._redis.get(self._k(f"billing:sub:{user_id}:{provider.value}"))
            if raw_prov:
                return BillingSubscriptionRecord.model_validate_json(raw_prov)
            raw_primary = await self._redis.get(self._k(f"billing:sub:{user_id}"))
            if raw_primary:
                parsed = BillingSubscriptionRecord.model_validate_json(raw_primary)
                if parsed.provider == provider:
                    return parsed
            return None
        raw = await self._redis.get(self._k(f"billing:sub:{user_id}"))
        if not raw:
            return None
        return BillingSubscriptionRecord.model_validate_json(raw)

    async def resolve_user_id(
        self,
        provider: BillingProvider,
        *,
        customer_id: str | None = None,
        subscription_id: str | None = None,
    ) -> str | None:
        if subscription_id:
            raw = await self._redis.get(
                self._k(f"billing:sub_idx:{provider.value}:{subscription_id}")
            )
            if raw:
                return raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
        if customer_id:
            raw = await self._redis.get(self._k(f"billing:cust:{provider.value}:{customer_id}"))
            if raw:
                return raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
        return None


class SqlRedisBillingStore(BillingStore):
    """SQL-primary durable billing store with Redis as a fast read-through cache.

    Writes subscription records to PostgreSQL first (durable), then mirrors them
    to Redis for low-latency reads.  On cache miss, falls back to SQL so records
    survive a Redis wipe.  Webhook deduplication uses Redis for speed with SQL as
    the authoritative idempotency log.
    """

    def __init__(
        self,
        session_provider: AsyncSessionProvider,
        redis_client: Redis,
        *,
        key_prefix: str = "",
    ) -> None:
        self._sessions = session_provider
        self._redis = redis_client
        self._prefix = key_prefix

    def _k(self, key: str) -> str:
        return f"{self._prefix}{key}"

    # ------------------------------------------------------------------
    # Webhook deduplication — Redis for atomic speed, SQL for durability
    # ------------------------------------------------------------------

    async def claim_webhook_event(self, provider: BillingProvider, event_id: str) -> bool:
        """Atomically claim via Redis SET NX; also persist claim to SQL for durability."""
        key = self._k(f"billing:dedup:{provider.value}:{event_id}")
        acquired = await self._redis.set(key, "1", nx=True, ex=_DEDUP_TTL_SECONDS)
        if not acquired:
            return False
        # Mirror claim to SQL for durable dedup (survives Redis wipe).
        try:
            async with self._sessions.acquire() as session:
                repo = BillingRepository(session)
                claimed = await repo.claim_webhook_event(provider, event_id)
        except Exception:
            await self._redis.delete(key)
            raise
        # If SQL already processed this event (e.g., after a Redis wipe),
        # keep the Redis dedup key populated so subsequent replays short-circuit in Redis.
        return claimed

    async def release_webhook_event(self, provider: BillingProvider, event_id: str) -> None:
        """Release Redis dedup key and SQL row on transient failure."""
        await self._redis.delete(self._k(f"billing:dedup:{provider.value}:{event_id}"))
        async with self._sessions.acquire() as session:
            await BillingRepository(session).release_webhook_event(provider, event_id)

    async def mark_webhook_event(
        self,
        provider: BillingProvider,
        event_id: str,
        *,
        event_type: str,
        user_id: uuid.UUID | None,
        status: str,
        payload_json: dict[str, Any] | None = None,
        error_message: str | None = None,
        received_at: datetime | None = None,
    ) -> None:
        """Persist webhook outcome metadata on the SQL audit row."""
        del received_at
        async with self._sessions.acquire() as session:
            await BillingRepository(session).mark_webhook_event(
                provider,
                event_id,
                event_type=event_type,
                user_id=user_id,
                status=status,
                payload_json=payload_json,
                error_message=error_message,
            )

    # ------------------------------------------------------------------
    # Subscription persistence — SQL primary, Redis cache
    # ------------------------------------------------------------------

    async def _cache_provider_record(self, record: BillingSubscriptionRecord) -> None:
        await self._redis.set(
            self._k(f"billing:sub:{record.user_id}:{record.provider.value}"),
            record.model_dump_json(),
        )
        if record.customer_id:
            await self._redis.set(
                self._k(f"billing:cust:{record.provider.value}:{record.customer_id}"),
                record.user_id,
            )
        if record.subscription_id:
            await self._redis.set(
                self._k(f"billing:sub_idx:{record.provider.value}:{record.subscription_id}"),
                record.user_id,
            )

    async def save_subscription(self, record: BillingSubscriptionRecord) -> None:
        """Write subscription to PostgreSQL (durable) then populate Redis cache."""
        user_uuid = uuid.UUID(record.user_id)
        async with self._sessions.acquire() as session:
            repo = BillingRepository(session)
            await repo.upsert_subscription(record)
            primary = await repo.get_subscription(user_uuid)
        await self._cache_provider_record(record)
        if primary is not None:
            await self._redis.set(
                self._k(f"billing:sub:{record.user_id}"),
                primary.model_dump_json(),
            )

    async def get_subscription(
        self,
        user_id: str,
        *,
        provider: BillingProvider | None = None,
    ) -> BillingSubscriptionRecord | None:
        """Read from Redis cache; fall through to SQL on cache miss."""
        cache_key = self._k(
            f"billing:sub:{user_id}:{provider.value}"
            if provider is not None
            else f"billing:sub:{user_id}"
        )
        raw = await self._redis.get(cache_key)
        if raw:
            return BillingSubscriptionRecord.model_validate_json(raw)
        # Cache miss — query SQL and repopulate cache.
        try:
            user_uuid = uuid.UUID(user_id)
        except ValueError:
            return None
        async with self._sessions.acquire() as session:
            record = await BillingRepository(session).get_subscription(
                user_uuid,
                provider=provider,
            )
        if record is not None:
            await self._cache_provider_record(record)
            if provider is None:
                await self._redis.set(
                    self._k(f"billing:sub:{user_id}"),
                    record.model_dump_json(),
                )
        return record

    async def resolve_user_id(
        self,
        provider: BillingProvider,
        *,
        customer_id: str | None = None,
        subscription_id: str | None = None,
    ) -> str | None:
        """Resolve user_id from Redis indexes; fall through to SQL on miss."""
        if subscription_id:
            raw = await self._redis.get(
                self._k(f"billing:sub_idx:{provider.value}:{subscription_id}")
            )
            if raw:
                return raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
        if customer_id:
            raw = await self._redis.get(self._k(f"billing:cust:{provider.value}:{customer_id}"))
            if raw:
                return raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
        # Fall through to SQL.
        async with self._sessions.acquire() as session:
            matched = await BillingRepository(session).resolve_user_id(
                provider,
                customer_id=customer_id,
                subscription_id=subscription_id,
            )
        if matched is not None:
            uid_str = str(matched)
            # Repopulate Redis indexes.
            if subscription_id:
                await self._redis.set(
                    self._k(f"billing:sub_idx:{provider.value}:{subscription_id}"), uid_str
                )
            if customer_id:
                await self._redis.set(
                    self._k(f"billing:cust:{provider.value}:{customer_id}"), uid_str
                )
            return uid_str
        return None


class BillingService:
    """Orchestrates MoR checkouts, webhook verification, and daily quota entitlement sync."""

    def __init__(
        self,
        *,
        session_provider: AsyncSessionProvider,
        store: BillingStore,
        settings: Settings,
        http_client: httpx.AsyncClient | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._sessions = session_provider
        self._store = store
        self._settings = settings
        self._http_client = http_client
        self._clock = clock or (lambda: datetime.now(UTC))

    def product_map(self, provider: BillingProvider) -> dict[str, PlanTier]:
        """Build provider-specific product/price ID -> PlanTier lookup map from Settings."""
        mapping: dict[str, PlanTier] = {}
        if provider == BillingProvider.DODO:
            pairs = [
                (self._settings.dodo_product_weekly_sprint, PlanTier.WEEKLY_SPRINT),
                (self._settings.dodo_product_job_pro, PlanTier.JOB_PRO),
                (self._settings.dodo_product_growth, PlanTier.GROWTH),
            ]
        else:
            pairs = [
                (self._settings.paddle_price_weekly_sprint, PlanTier.WEEKLY_SPRINT),
                (self._settings.paddle_price_job_pro, PlanTier.JOB_PRO),
                (self._settings.paddle_price_growth, PlanTier.GROWTH),
            ]
        for pid, tier in pairs:
            if (
                pid
                and pid.strip()
                and is_plan_allowed_for_product(tier, self._settings.product_line)
            ):
                mapping[pid.strip()] = tier
        return mapping

    async def process_webhook(self, event: BillingWebhookEvent) -> BillingWebhookResult:
        """Idempotently apply a verified MoR webhook to User.plan_tier and Workspace caps."""
        is_new = await self._store.claim_webhook_event(event.provider, event.event_id)
        if not is_new:
            return BillingWebhookResult(
                status="duplicate",
                provider=event.provider,
                event_id=event.event_id,
            )

        user_id = event.user_id
        if not user_id:
            user_id = await self._store.resolve_user_id(
                event.provider,
                customer_id=event.customer_id,
                subscription_id=event.subscription_id,
            )

        user_uuid: uuid.UUID | None = None
        if user_id:
            try:
                user_uuid = uuid.UUID(user_id)
            except ValueError:
                user_uuid = None

        sanitized_payload: dict[str, Any] | None = (
            redact_secrets(event.raw_payload) if event.raw_payload else None
        )
        try:
            existing_user_tier: PlanTier | None = None
            async with self._sessions.acquire() as session:
                repo = WorkspaceRepository(session)
                if user_uuid is None and event.customer_email:
                    by_email = await repo.get_user_by_email(event.customer_email)
                    if by_email is not None:
                        user_uuid = by_email.id
                        user_id = str(by_email.id)

                if user_uuid is not None:
                    existing_user = await repo.get_user_by_id(user_uuid)
                    if existing_user is not None:
                        existing_user_tier = PlanTier(existing_user.plan_tier)

            if user_uuid is None:
                logger.warning(
                    "billing_webhook_unmatched_user",
                    provider=event.provider.value,
                    event_id=event.event_id,
                )
                await self._store.mark_webhook_event(
                    event.provider,
                    event.event_id,
                    event_type=event.event_type,
                    user_id=None,
                    status="ignored_unmatched_user",
                    payload_json=sanitized_payload,
                    error_message=(
                        "No matching tenant found for webhook user/customer/subscription."
                    ),
                )
                return BillingWebhookResult(
                    status="ignored_unmatched_user",
                    provider=event.provider,
                    event_id=event.event_id,
                )

            if existing_user_tier is None:
                await self._store.mark_webhook_event(
                    event.provider,
                    event.event_id,
                    event_type=event.event_type,
                    user_id=None,
                    status="ignored_user_missing",
                    payload_json=sanitized_payload,
                    error_message="Referenced tenant user_id does not exist.",
                )
                return BillingWebhookResult(
                    status="ignored_user_missing",
                    provider=event.provider,
                    event_id=event.event_id,
                )

            if (
                self._settings.product_line != ProductLine.ALL
                and event.plan_tier is not None
                and not is_plan_allowed_for_product(event.plan_tier, self._settings.product_line)
            ):
                await self._store.mark_webhook_event(
                    event.provider,
                    event.event_id,
                    event_type=event.event_type,
                    user_id=user_uuid,
                    status="ignored_wrong_product",
                    payload_json=sanitized_payload,
                    error_message=(
                        f"Plan tier {event.plan_tier.value} is not offered on "
                        f"{self._settings.app_name}."
                    ),
                )
                return BillingWebhookResult(
                    status="ignored_wrong_product",
                    provider=event.provider,
                    event_id=event.event_id,
                    user_id=str(user_uuid),
                )

            existing_for_provider = await self._store.get_subscription(
                str(user_uuid),
                provider=event.provider,
            )
            current_primary = await self._store.get_subscription(str(user_uuid))

            superseded_downgrade = (
                should_downgrade_to_free(event.status)
                and current_primary is not None
                and current_primary.provider != event.provider
                and current_primary.status
                in {SubscriptionStatus.ACTIVE, SubscriptionStatus.TRIALING}
            )
            if superseded_downgrade:
                effective_tier = existing_user_tier
                stored_record_tier = (
                    event.plan_tier
                    or (existing_for_provider.plan_tier if existing_for_provider else None)
                    or PlanTier.FREE
                )
            elif should_downgrade_to_free(event.status):
                effective_tier = PlanTier.FREE
                stored_record_tier = PlanTier.FREE
            else:
                effective_tier = (
                    event.plan_tier
                    or (existing_for_provider.plan_tier if existing_for_provider else None)
                    or existing_user_tier
                )
                stored_record_tier = effective_tier

            if not superseded_downgrade:
                async with self._sessions.acquire() as session:
                    await WorkspaceRepository(session).update_user_plan_tier(
                        user_uuid, effective_tier, sync_workspace_cap=True
                    )

            record = BillingSubscriptionRecord(
                user_id=str(user_uuid),
                provider=event.provider,
                customer_id=(
                    event.customer_id
                    or (existing_for_provider.customer_id if existing_for_provider else None)
                ),
                subscription_id=(
                    event.subscription_id
                    or (existing_for_provider.subscription_id if existing_for_provider else None)
                ),
                plan_tier=stored_record_tier,
                status=event.status,
                current_period_end=event.current_period_end,
                cancel_at_period_end=event.cancel_at_period_end,
                updated_at=self._clock(),
            )
            await self._store.save_subscription(record)
            await self._store.mark_webhook_event(
                event.provider,
                event.event_id,
                event_type=event.event_type,
                user_id=user_uuid,
                status="processed",
                payload_json=sanitized_payload,
            )
        except Exception:
            await self._store.release_webhook_event(event.provider, event.event_id)
            raise

        logger.info(
            "billing_subscription_synced",
            provider=event.provider.value,
            event_type=event.event_type,
            user_id=str(user_uuid),
            plan_tier=effective_tier.value,
            status=event.status.value,
        )
        return BillingWebhookResult(
            status="processed",
            provider=event.provider,
            event_id=event.event_id,
            user_id=str(user_uuid),
            effective_plan_tier=effective_tier,
        )

    async def get_user_entitlement(
        self,
        user_id: uuid.UUID,
    ) -> tuple[PlanEntitlement, BillingSubscriptionRecord | None]:
        """Return current PlanEntitlement enforcing operator trial expiry + subscription record."""
        async with self._sessions.acquire() as session:
            tier, _ = await WorkspaceRepository(session).resolve_effective_plan_tier(
                user_id, now=self._clock()
            )
        sub = await self._store.get_subscription(str(user_id))
        return get_product_plan_entitlement(tier, self._settings.product_line), sub

    async def create_checkout_session(
        self,
        *,
        user_id: uuid.UUID,
        user_email: str | None,
        plan_tier: PlanTier,
        provider: BillingProvider | None = None,
        country_code: str | None = None,
    ) -> CheckoutSessionResult:
        """Create an MoR checkout session via Dodo Payments or Paddle."""
        if plan_tier == PlanTier.FREE:
            raise BillingError("FREE tier does not require a paid checkout session.")
        if not is_plan_allowed_for_product(plan_tier, self._settings.product_line):
            raise BillingError(
                f"Plan tier {plan_tier.value} is not available on {self._settings.app_name}."
            )

        selected_provider = provider or BillingProvider(self._settings.billing_default_provider)
        if selected_provider == BillingProvider.DODO:
            return await self._create_dodo_checkout(
                user_id=user_id,
                user_email=user_email,
                plan_tier=plan_tier,
                country_code=country_code,
            )
        return await self._create_paddle_checkout(
            user_id=user_id,
            user_email=user_email,
            plan_tier=plan_tier,
        )

    async def _create_dodo_checkout(
        self,
        *,
        user_id: uuid.UUID,
        user_email: str | None,
        plan_tier: PlanTier,
        country_code: str | None,
    ) -> CheckoutSessionResult:
        api_key = (
            self._settings.dodo_api_key.get_secret_value().strip()
            if self._settings.dodo_api_key
            else ""
        )
        if not api_key:
            raise BillingError("DODO_API_KEY is not configured.")

        product_id = {
            PlanTier.WEEKLY_SPRINT: self._settings.dodo_product_weekly_sprint,
            PlanTier.JOB_PRO: self._settings.dodo_product_job_pro,
            PlanTier.GROWTH: self._settings.dodo_product_growth,
        }.get(plan_tier)
        if not product_id:
            raise BillingError(f"Dodo product ID for {plan_tier.value} is not configured.")

        payload: dict[str, Any] = {
            "product_cart": [{"product_id": product_id, "quantity": 1}],
            "return_url": self._settings.billing_success_url,
            "metadata": {
                "user_id": str(user_id),
                "plan_tier": plan_tier.value,
            },
        }
        if user_email:
            payload["customer"] = {"email": user_email}
        if country_code and len(country_code.strip()) == 2:
            payload["billing_address"] = {"country": country_code.strip().upper()}

        endpoint = f"{self._settings.dodo_base_url.rstrip('/')}/checkouts"
        data = await self._post_json(
            endpoint,
            payload=payload,
            headers={"Authorization": f"Bearer {api_key}"},
            provider_name="Dodo Payments",
        )
        checkout_url = str(data.get("checkout_url") or data.get("payment_link") or "").strip()
        session_id = str(data.get("session_id") or data.get("id") or uuid.uuid4().hex)
        if not checkout_url:
            raise BillingError("Dodo Payments did not return a checkout_url.")
        return CheckoutSessionResult(
            provider=BillingProvider.DODO,
            plan_tier=plan_tier,
            session_id=session_id,
            checkout_url=checkout_url,
        )

    async def _create_paddle_checkout(
        self,
        *,
        user_id: uuid.UUID,
        user_email: str | None,
        plan_tier: PlanTier,
    ) -> CheckoutSessionResult:
        api_key = (
            self._settings.paddle_api_key.get_secret_value().strip()
            if self._settings.paddle_api_key
            else ""
        )
        if not api_key:
            raise BillingError("PADDLE_API_KEY is not configured.")

        price_id = {
            PlanTier.WEEKLY_SPRINT: self._settings.paddle_price_weekly_sprint,
            PlanTier.JOB_PRO: self._settings.paddle_price_job_pro,
            PlanTier.GROWTH: self._settings.paddle_price_growth,
        }.get(plan_tier)
        if not price_id:
            raise BillingError(f"Paddle price ID for {plan_tier.value} is not configured.")

        payload: dict[str, Any] = {
            "items": [{"price_id": price_id, "quantity": 1}],
            "custom_data": {
                "user_id": str(user_id),
                "plan_tier": plan_tier.value,
                **({"email": user_email} if user_email else {}),
            },
            "checkout": {"url": self._settings.billing_success_url},
        }
        endpoint = f"{self._settings.paddle_base_url.rstrip('/')}/transactions"
        data = await self._post_json(
            endpoint,
            payload=payload,
            headers={"Authorization": f"Bearer {api_key}"},
            provider_name="Paddle",
        )
        raw_tx = data.get("data")
        tx: dict[str, Any] = raw_tx if isinstance(raw_tx, dict) else data
        checkout_obj = _as_dict(tx.get("checkout"))
        checkout_url = str(checkout_obj.get("url") or "").strip()
        session_id = str(tx.get("id") or uuid.uuid4().hex)
        if not checkout_url:
            raise BillingError("Paddle did not return a checkout URL.")
        return CheckoutSessionResult(
            provider=BillingProvider.PADDLE,
            plan_tier=plan_tier,
            session_id=session_id,
            checkout_url=checkout_url,
        )

    async def _post_json(
        self,
        url: str,
        *,
        payload: dict[str, Any],
        headers: dict[str, str],
        provider_name: str,
    ) -> dict[str, Any]:
        try:
            if self._http_client is not None:
                resp = await self._http_client.post(
                    url, json=payload, headers=headers, timeout=15.0
                )
            else:
                async with httpx.AsyncClient() as client:
                    resp = await client.post(url, json=payload, headers=headers, timeout=15.0)
        except httpx.HTTPError as exc:
            raise BillingError(f"{provider_name} request failed: {type(exc).__name__}") from exc

        if resp.status_code >= 400:
            raise BillingError(f"{provider_name} returned HTTP {resp.status_code}.")
        try:
            parsed: dict[str, Any] = resp.json()
            return parsed
        except ValueError as exc:
            raise BillingError(f"{provider_name} returned invalid JSON.") from exc
