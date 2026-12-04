"""Operator billing reconciliation and MoR webhook retry service (Part A2)."""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx

from app.agents.profile_manager import AsyncSessionProvider
from app.core.config import Settings
from app.db.admin_repositories import AdminBillingRepository, AdminTenantRepository
from app.db.repositories import BillingRepository, WorkspaceRepository
from app.domain.admin import (
    AdminContext,
    BillingResyncResultView,
    BillingWebhookEventView,
    redact_secrets,
)
from app.domain.billing import (
    BillingProvider,
    BillingSubscriptionRecord,
    SubscriptionStatus,
    is_plan_allowed_for_product,
    resolve_plan_tier_from_hint,
    should_downgrade_to_free,
)
from app.domain.enums import PlanTier, ProductLine
from app.services.admin_audit import record_audit_log
from app.services.billing import (
    BillingStore,
    _as_dict,
    _map_status,
    _parse_datetime,
    parse_dodo_webhook_event,
    parse_paddle_webhook_event,
)

_SUBSCRIPTION_ID_RE = re.compile(r"^[A-Za-z0-9._\-]{1,160}$")


class AdminBillingError(RuntimeError):
    """Raised when MoR billing reconciliation or webhook retry fails."""

    def __init__(self, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


class AdminBillingService:
    """Reconciles tenant subscription state with Dodo/Paddle APIs and retries failed webhooks."""

    def __init__(
        self,
        *,
        session_provider: AsyncSessionProvider,
        settings: Settings,
        billing_store: BillingStore | None = None,
        http_client: httpx.AsyncClient | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._sessions = session_provider
        self._settings = settings
        self._store = billing_store
        self._http_client = http_client
        self._clock = clock or (lambda: datetime.now(UTC))

    def _product_map(self, provider: BillingProvider) -> dict[str, PlanTier]:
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

    async def _get_json(self, url: str, *, api_key: str, provider_name: str) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {api_key}"}
        try:
            if self._http_client is not None:
                resp = await self._http_client.get(url, headers=headers, timeout=15.0)
            else:
                async with httpx.AsyncClient(timeout=15.0) as client:
                    resp = await client.get(url, headers=headers)
        except httpx.HTTPError as exc:
            raise AdminBillingError(
                f"{provider_name} API request failed: {type(exc).__name__}",
                status_code=502,
            ) from exc

        if resp.status_code == 404:
            raise AdminBillingError(
                f"Subscription not found at {provider_name} API.",
                status_code=404,
            )
        if resp.status_code >= 400:
            raise AdminBillingError(
                f"{provider_name} API returned HTTP {resp.status_code}.",
                status_code=502,
            )
        try:
            parsed: dict[str, Any] = resp.json()
            return parsed
        except ValueError as exc:
            raise AdminBillingError(
                f"{provider_name} API returned malformed JSON.",
                status_code=502,
            ) from exc

    async def _fetch_remote_subscription(
        self,
        *,
        provider: BillingProvider,
        subscription_id: str,
        fallback_tier: PlanTier,
        tenant_id: uuid.UUID,
    ) -> BillingSubscriptionRecord:
        product_map = self._product_map(provider)
        if not _SUBSCRIPTION_ID_RE.match(subscription_id) or ".." in subscription_id:
            raise AdminBillingError(
                "Invalid subscription_id format.",
                status_code=400,
            )
        encoded_sub_id = quote(subscription_id, safe="")
        if provider == BillingProvider.DODO:
            api_key = (
                self._settings.dodo_api_key.get_secret_value().strip()
                if self._settings.dodo_api_key
                else ""
            )
            if not api_key:
                raise AdminBillingError(
                    "DODO_API_KEY is not configured for live billing resync.",
                    status_code=503,
                )
            endpoint = f"{self._settings.dodo_base_url.rstrip('/')}/subscriptions/{encoded_sub_id}"
            raw = await self._get_json(endpoint, api_key=api_key, provider_name="Dodo Payments")
            data = _as_dict(raw.get("data")) or raw
            customer = _as_dict(data.get("customer"))
            metadata = _as_dict(data.get("metadata"))
            product_id = data.get("product_id") or metadata.get("product_id")
            tier = (
                resolve_plan_tier_from_hint(
                    str(product_id) if product_id else None,
                    product_map=product_map,
                )
                or resolve_plan_tier_from_hint(
                    str(metadata.get("plan_tier") or ""),
                    product_map=product_map,
                )
                or fallback_tier
            )
            status = _map_status(
                str(data.get("status")) if data.get("status") is not None else None,
                "subscription.resync",
            )
            period_end = _parse_datetime(
                data.get("next_billing_date")
                or data.get("current_period_end")
                or data.get("expires_at")
            )
            customer_id = customer.get("customer_id") or data.get("customer_id")
            resolved_sub_id = str(data.get("subscription_id") or data.get("id") or subscription_id)
            cancel_at_end = bool(data.get("cancel_at_next_billing_date", False))
        else:
            api_key = (
                self._settings.paddle_api_key.get_secret_value().strip()
                if self._settings.paddle_api_key
                else ""
            )
            if not api_key:
                raise AdminBillingError(
                    "PADDLE_API_KEY is not configured for live billing resync.",
                    status_code=503,
                )
            endpoint = (
                f"{self._settings.paddle_base_url.rstrip('/')}/subscriptions/{encoded_sub_id}"
            )
            raw = await self._get_json(endpoint, api_key=api_key, provider_name="Paddle")
            data = _as_dict(raw.get("data")) or raw
            custom_data = _as_dict(data.get("custom_data"))
            raw_items = data.get("items")
            items = raw_items if isinstance(raw_items, list) else []
            price_id: str | None = None
            if items and isinstance(items[0], dict):
                price_obj = _as_dict(items[0].get("price"))
                if price_obj.get("id"):
                    price_id = str(price_obj["id"])
                elif items[0].get("price_id"):
                    price_id = str(items[0]["price_id"])
            tier = (
                resolve_plan_tier_from_hint(price_id, product_map=product_map)
                or resolve_plan_tier_from_hint(
                    str(custom_data.get("plan_tier") or ""),
                    product_map=product_map,
                )
                or fallback_tier
            )
            status = _map_status(
                str(data.get("status")) if data.get("status") is not None else None,
                "subscription.resync",
            )
            billing_period = _as_dict(data.get("current_billing_period"))
            period_end = _parse_datetime(
                billing_period.get("ends_at") or data.get("next_billed_at")
            )
            customer_id = data.get("customer_id")
            resolved_sub_id = str(data.get("id") or data.get("subscription_id") or subscription_id)
            sched_change = _as_dict(data.get("scheduled_change"))
            cancel_at_end = sched_change.get("action") == "cancel"

        effective_tier = PlanTier.FREE if should_downgrade_to_free(status) else tier
        if self._settings.product_line != ProductLine.ALL and not is_plan_allowed_for_product(
            effective_tier, self._settings.product_line
        ):
            raise AdminBillingError(
                f"Plan tier {effective_tier.value} is not offered on {self._settings.app_name}.",
                status_code=400,
            )
        return BillingSubscriptionRecord(
            user_id=str(tenant_id),
            provider=provider,
            customer_id=str(customer_id) if customer_id else None,
            subscription_id=resolved_sub_id,
            plan_tier=effective_tier,
            status=status,
            current_period_end=period_end,
            cancel_at_period_end=cancel_at_end,
            updated_at=self._clock(),
        )

    async def resync_tenant_subscription(
        self,
        *,
        tenant_id: uuid.UUID,
        actor: AdminContext,
        reason: str,
        provider: BillingProvider | None = None,
        subscription_id: str | None = None,
    ) -> BillingResyncResultView:
        """Fetch authoritative subscription state from MoR API and reconcile DB + cache."""
        async with self._sessions.acquire() as db_session:
            tenant_repo = AdminTenantRepository(db_session)
            admin_billing = AdminBillingRepository(db_session)
            user = await tenant_repo.get_user(tenant_id)
            if user is None:
                raise AdminBillingError("Tenant not found.", status_code=404)
            existing_subs = await admin_billing.list_tenant_subscriptions(tenant_id)
            target_sub = None
            if provider is not None:
                for sub in existing_subs:
                    if sub.provider == provider.value:
                        target_sub = sub
                        break
            elif existing_subs:
                target_sub = existing_subs[0]

            resolved_provider = provider or (
                BillingProvider(target_sub.provider)
                if target_sub is not None
                else BillingProvider(self._settings.billing_default_provider)
            )
            resolved_sub_id = (
                subscription_id.strip()
                if subscription_id and subscription_id.strip()
                else (target_sub.subscription_id if target_sub is not None else None)
            )
            if not resolved_sub_id:
                raise AdminBillingError(
                    "No MoR subscription_id found for tenant; provide subscription_id to resync.",
                    status_code=400,
                )
            fallback_tier = PlanTier(user.plan_tier)

        record = await self._fetch_remote_subscription(
            provider=resolved_provider,
            subscription_id=resolved_sub_id,
            fallback_tier=fallback_tier,
            tenant_id=tenant_id,
        )

        async with self._sessions.acquire() as db_session:
            ws_repo = WorkspaceRepository(db_session)
            bill_repo = BillingRepository(db_session)
            admin_billing = AdminBillingRepository(db_session)
            user_row = await ws_repo.get_user_by_id(tenant_id)
            if user_row is None:
                raise AdminBillingError("Tenant not found.", status_code=404)
            prev_sub = await bill_repo.get_subscription(tenant_id, provider=resolved_provider)
            before_state = {
                "plan_tier": user_row.plan_tier,
                "subscription": prev_sub.model_dump(mode="json") if prev_sub else None,
            }

            all_subs = await admin_billing.list_tenant_subscriptions(tenant_id)
            superseded_downgrade = should_downgrade_to_free(record.status) and any(
                s.provider != resolved_provider.value
                and s.status in {SubscriptionStatus.ACTIVE.value, SubscriptionStatus.TRIALING.value}
                for s in all_subs
            )
            await bill_repo.upsert_subscription(record)
            effective_user_tier = (
                PlanTier(user_row.plan_tier) if superseded_downgrade else record.plan_tier
            )
            if not superseded_downgrade:
                await ws_repo.update_user_plan_tier(
                    tenant_id,
                    effective_user_tier,
                    sync_workspace_cap=True,
                )
            after_state = {
                "plan_tier": effective_user_tier.value,
                "subscription": record.model_dump(mode="json"),
                "superseded_downgrade": superseded_downgrade,
            }
            await record_audit_log(
                db_session,
                actor_admin_id=actor.admin_id,
                action="BILLING_RESYNCED",
                target_type="tenant",
                target_id=str(tenant_id),
                before_state=before_state,
                after_state=after_state,
                reason=reason,
                ip_address=actor.ip_address,
                user_agent=actor.user_agent,
            )

        if self._store is not None:
            await self._store.save_subscription(record)

        return BillingResyncResultView(
            tenant_id=str(tenant_id),
            provider=resolved_provider.value,
            subscription_id=record.subscription_id,
            plan_tier=effective_user_tier,
            subscription_status=record.status.value,
            source="mor_api",
            synced_at=self._clock(),
        )

    async def retry_webhook_event(
        self,
        *,
        webhook_id: uuid.UUID,
        actor: AdminContext,
        reason: str,
    ) -> BillingWebhookEventView:
        """Reprocess a stored webhook payload inside an audited transaction."""
        async with self._sessions.acquire() as db_session:
            admin_billing = AdminBillingRepository(db_session)
            row = await admin_billing.get_webhook_event_by_id(webhook_id)
            if row is None:
                raise AdminBillingError("Billing webhook event not found.", status_code=404)
            if not isinstance(row.payload_json, dict) or not row.payload_json:
                raise AdminBillingError(
                    "Webhook event has no stored payload_json to replay.",
                    status_code=400,
                )
            provider = BillingProvider(row.provider)
            before_state = admin_billing.to_webhook_view(row).model_dump(mode="json")
            raw_payload = dict(row.payload_json)
            product_map = self._product_map(provider)
            event = (
                parse_dodo_webhook_event(raw_payload, product_map=product_map)
                if provider == BillingProvider.DODO
                else parse_paddle_webhook_event(raw_payload, product_map=product_map)
            )
            event_id = row.event_id

            ws_repo = WorkspaceRepository(db_session)
            bill_repo = BillingRepository(db_session)
            target_uuid: uuid.UUID | None = None
            if event.user_id:
                try:
                    target_uuid = uuid.UUID(event.user_id)
                except ValueError:
                    target_uuid = None
            if target_uuid is None:
                target_uuid = await bill_repo.resolve_user_id(
                    provider,
                    customer_id=event.customer_id,
                    subscription_id=event.subscription_id,
                )
            if target_uuid is None and event.customer_email:
                matched_user = await ws_repo.get_user_by_email(event.customer_email)
                if matched_user is not None:
                    target_uuid = matched_user.id

            target_user = await ws_repo.get_user_by_id(target_uuid) if target_uuid else None
            if target_user is None:
                row.status = "FAILED"
                row.error_message = "Retry failed: unable to resolve tenant user."
                row.processed_at = self._clock()
                await db_session.flush()
                after_view = admin_billing.to_webhook_view(row)
                await record_audit_log(
                    db_session,
                    actor_admin_id=actor.admin_id,
                    action="BILLING_WEBHOOK_RETRY_FAILED",
                    target_type="billing_webhook_event",
                    target_id=str(row.id),
                    before_state=before_state,
                    after_state=after_view.model_dump(mode="json"),
                    reason=reason,
                    ip_address=actor.ip_address,
                    user_agent=actor.user_agent,
                )
                return after_view

            if (
                self._settings.product_line != ProductLine.ALL
                and event.plan_tier is not None
                and not is_plan_allowed_for_product(event.plan_tier, self._settings.product_line)
            ):
                raise AdminBillingError(
                    f"Plan tier {event.plan_tier.value} is not offered on "
                    f"{self._settings.app_name}.",
                    status_code=400,
                )

            existing_for_provider = await bill_repo.get_subscription(
                target_user.id, provider=provider
            )
            all_subs = await admin_billing.list_tenant_subscriptions(target_user.id)
            superseded_downgrade = should_downgrade_to_free(event.status) and any(
                s.provider != provider.value
                and s.status in {SubscriptionStatus.ACTIVE.value, SubscriptionStatus.TRIALING.value}
                for s in all_subs
            )
            stored_tier = (
                (
                    event.plan_tier
                    or (existing_for_provider.plan_tier if existing_for_provider else None)
                    or PlanTier.FREE
                )
                if superseded_downgrade
                else (
                    PlanTier.FREE
                    if should_downgrade_to_free(event.status)
                    else (
                        event.plan_tier
                        or (existing_for_provider.plan_tier if existing_for_provider else None)
                        or PlanTier(target_user.plan_tier)
                    )
                )
            )
            effective_tier = (
                PlanTier(target_user.plan_tier) if superseded_downgrade else stored_tier
            )
            record = BillingSubscriptionRecord(
                user_id=str(target_user.id),
                provider=provider,
                customer_id=(
                    event.customer_id
                    or (existing_for_provider.customer_id if existing_for_provider else None)
                ),
                subscription_id=(
                    event.subscription_id
                    or (existing_for_provider.subscription_id if existing_for_provider else None)
                ),
                plan_tier=stored_tier,
                status=event.status,
                current_period_end=event.current_period_end,
                cancel_at_period_end=event.cancel_at_period_end,
                updated_at=self._clock(),
            )
            await bill_repo.upsert_subscription(record)
            if not superseded_downgrade:
                await ws_repo.update_user_plan_tier(
                    target_user.id,
                    effective_tier,
                    sync_workspace_cap=True,
                )
            row.user_id = target_user.id
            row.event_type = event.event_type[:120]
            row.status = "PROCESSED"
            row.error_message = None
            row.payload_json = redact_secrets(raw_payload)
            row.processed_at = self._clock()
            await db_session.flush()
            after_view = admin_billing.to_webhook_view(row)
            await record_audit_log(
                db_session,
                actor_admin_id=actor.admin_id,
                action="BILLING_WEBHOOK_RETRIED",
                target_type="billing_webhook_event",
                target_id=str(row.id),
                before_state=before_state,
                after_state={
                    "webhook": after_view.model_dump(mode="json"),
                    "plan_tier": effective_tier.value,
                    "event_id": event_id,
                },
                reason=reason,
                ip_address=actor.ip_address,
                user_agent=actor.user_agent,
            )

        if self._store is not None:
            await self._store.save_subscription(record)
        return after_view
