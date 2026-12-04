"""Branded Carrier RCS (SimplyRCS) webhook route with inbound verification linking."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.adapters.base import ChannelAdapterError
from app.adapters.rcs import SimplyRCSAdapter
from app.adapters.registry import AdapterRegistry
from app.api.webhooks.deps import (
    get_adapter_registry,
    get_identity_store,
    get_intake_service,
)
from app.core.logging import bind_request_context, get_logger
from app.domain.channels import ChannelType
from app.domain.saas import extract_verify_code
from app.services.channel_identity import ChannelIdentityStore, TenantBinding
from app.services.debouncer import MessageIntakeService

router = APIRouter(tags=["rcs"])
logger = get_logger(__name__)


def _get_rcs_adapter(registry: AdapterRegistry) -> SimplyRCSAdapter:
    adapter = registry.get(ChannelType.RCS)
    if not isinstance(adapter, SimplyRCSAdapter):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Branded RCS adapter is not configured.",
        )
    return adapter


@router.post("/api/v1/webhooks/rcs/webhook")
async def rcs_webhook(
    request: Request,
    registry: AdapterRegistry = Depends(get_adapter_registry),
    identity_store: ChannelIdentityStore = Depends(get_identity_store),
    intake_service: MessageIntakeService = Depends(get_intake_service),
) -> dict[str, Any]:
    """Receive SimplyRCS Branded Carrier RCS webhooks & quick-reply postbacks."""
    adapter = _get_rcs_adapter(registry)
    raw_body = await request.body()
    if not adapter.verify_signature(request.headers, raw_body):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid RCS webhook signature.",
        )

    try:
        payload: dict[str, Any] = json.loads(raw_body.decode("utf-8"))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Malformed JSON payload.",
        ) from exc

    if payload.get("direction") == "outbound":
        return {"status": "ignored", "reason": "outbound_echo"}

    sender_phone = adapter.extract_sender_phone(payload)
    if not sender_phone:
        return {"status": "ignored", "reason": "missing_sender_phone"}

    text_body = str(payload.get("text") or payload.get("content") or "").strip()
    code = extract_verify_code(text_body)
    if code:
        consumed = await identity_store.consume_verify_code(ChannelType.RCS, code)
        if consumed is not None:
            tenant_id, workspace_id = consumed
            await identity_store.bind_channel_user(
                TenantBinding(
                    tenant_id=tenant_id,
                    workspace_id=workspace_id,
                    channel=ChannelType.RCS,
                    external_user_id=sender_phone,
                    external_chat_id=sender_phone,
                )
            )
            bind_request_context(user_id=tenant_id, workspace_id=workspace_id)
            try:
                await adapter.send_text(
                    sender_phone,
                    (
                        "Connected! Your Branded Carrier RCS copilot is linked. "
                        "Expect rich approval cards and quick-reply buttons here."
                    ),
                )
            except ChannelAdapterError as exc:
                logger.warning("rcs_verify_welcome_failed", error_type=type(exc).__name__)
            return {
                "status": "verified",
                "channel": ChannelType.RCS.value,
                "tenant_id": tenant_id,
                "workspace_id": workspace_id,
            }

    binding = await identity_store.resolve_tenant(
        ChannelType.RCS,
        external_chat_id=sender_phone,
        external_user_id=sender_phone,
    )
    if binding is None:
        logger.info("rcs_event_unlinked_tenant", chat_id=sender_phone)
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
    }
