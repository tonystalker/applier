"""Sendblue (iMessage / RCS / SMS) webhook & inbound-first Sendblue Verify route."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.adapters.base import ChannelAdapterError
from app.adapters.registry import AdapterRegistry
from app.adapters.sendblue import SendblueAdapter
from app.api.webhooks.deps import (
    get_adapter_registry,
    get_identity_store,
    get_intake_service,
)
from app.core.config import resolve_request_settings
from app.core.logging import bind_request_context, get_logger
from app.domain.channels import ChannelType
from app.domain.enums import ProductLine
from app.domain.saas import extract_verify_code
from app.services.channel_identity import ChannelIdentityStore, TenantBinding
from app.services.debouncer import MessageIntakeService

router = APIRouter(tags=["sendblue"])
logger = get_logger(__name__)


def _get_sendblue_adapter(registry: AdapterRegistry) -> SendblueAdapter:
    adapter = registry.get(ChannelType.SENDBLUE)
    if not isinstance(adapter, SendblueAdapter):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Sendblue adapter is not configured.",
        )
    return adapter


@router.post("/api/v1/webhooks/sendblue/webhook")
async def sendblue_webhook(
    request: Request,
    registry: AdapterRegistry = Depends(get_adapter_registry),
    identity_store: ChannelIdentityStore = Depends(get_identity_store),
    intake_service: MessageIntakeService = Depends(get_intake_service),
) -> dict[str, Any]:
    """Receive Sendblue iMessage/RCS/SMS webhooks with inbound-first Verify onboarding."""
    adapter = _get_sendblue_adapter(registry)
    raw_body = await request.body()
    if not adapter.verify_signature(request.headers, raw_body):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Sendblue webhook signature.",
        )

    try:
        payload: dict[str, Any] = json.loads(raw_body.decode("utf-8"))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Malformed JSON payload.",
        ) from exc

    if payload.get("is_outbound") is True:
        return {"status": "ignored", "reason": "outbound_echo"}

    sender_phone = adapter.extract_sender_phone(payload)
    if not sender_phone:
        return {"status": "ignored", "reason": "missing_sender_phone"}

    group_id = str(payload.get("group_id") or "").strip() or None
    chat_id = group_id or sender_phone
    content = str(payload.get("content") or "").strip()

    # Inbound-first Sendblue Verify linking check
    code = extract_verify_code(content)
    if code:
        consumed = await identity_store.consume_verify_code(ChannelType.SENDBLUE, code)
        if consumed is not None:
            tenant_id, workspace_id = consumed
            await identity_store.bind_channel_user(
                TenantBinding(
                    tenant_id=tenant_id,
                    workspace_id=workspace_id,
                    channel=ChannelType.SENDBLUE,
                    external_user_id=sender_phone,
                    external_chat_id=chat_id,
                )
            )
            bind_request_context(user_id=tenant_id, workspace_id=workspace_id)
            settings = resolve_request_settings(request.app.state)
            welcome_msg = (
                "Connected! You're linked over iMessage/RCS. Drop a voice note, "
                "product one-pager PDF, or docs/case-study link anytime. "
                "Nothing sends without approval."
                if settings.product_line == ProductLine.PRODUCT_MARKETER
                else (
                    "Connected! You're linked over iMessage/RCS. Drop a voice note, "
                    "resume PDF, or portfolio link anytime. Nothing sends without approval."
                )
            )
            try:
                await adapter.send_text(chat_id, welcome_msg)
            except ChannelAdapterError as exc:
                logger.warning("sendblue_verify_welcome_failed", error_type=type(exc).__name__)
            logger.info(
                "sendblue_inbound_verified",
                tenant_id=tenant_id,
                workspace_id=workspace_id,
                service=payload.get("service"),
            )
            return {
                "status": "verified",
                "channel": ChannelType.SENDBLUE.value,
                "tenant_id": tenant_id,
                "workspace_id": workspace_id,
            }

    binding = await identity_store.resolve_tenant(
        ChannelType.SENDBLUE,
        external_chat_id=chat_id,
        external_user_id=sender_phone,
    )
    if binding is None:
        logger.info("sendblue_event_unlinked_tenant", chat_id=chat_id)
        return {"status": "ignored", "reason": "unlinked_tenant"}

    bind_request_context(user_id=binding.tenant_id, workspace_id=binding.workspace_id)
    normalized = adapter.parse_webhook(
        payload,
        tenant_id=binding.tenant_id,
        workspace_id=binding.workspace_id,
    )
    if normalized is None:
        return {"status": "ignored"}

    outcome = await intake_service.ingest(normalized)
    return {
        "status": outcome.status,
        "is_first_in_burst": outcome.is_first_in_burst,
        "first_look_sent": outcome.first_look_sent,
        "buffer_length": outcome.buffer_length,
        "service": normalized.metadata.get("service"),
    }
