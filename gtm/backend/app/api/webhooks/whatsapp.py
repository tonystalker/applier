"""WhatsApp Business Cloud API webhook routes (Meta GET verification + POST events)."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status

from app.adapters.base import ChannelAdapterError
from app.adapters.registry import AdapterRegistry
from app.adapters.whatsapp import WhatsAppAdapter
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

router = APIRouter(tags=["whatsapp"])
logger = get_logger(__name__)


def _get_whatsapp_adapter(registry: AdapterRegistry) -> WhatsAppAdapter:
    adapter = registry.get(ChannelType.WHATSAPP)
    if not isinstance(adapter, WhatsAppAdapter):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="WhatsApp adapter is not configured.",
        )
    return adapter


@router.get("/api/v1/webhooks/whatsapp/webhook")
async def whatsapp_verify_webhook(
    hub_mode: str | None = Query(default=None, alias="hub.mode"),
    hub_verify_token: str | None = Query(default=None, alias="hub.verify_token"),
    hub_challenge: str | None = Query(default=None, alias="hub.challenge"),
    registry: AdapterRegistry = Depends(get_adapter_registry),
) -> Response:
    """Handle Meta Cloud API webhook verification handshake."""
    adapter = _get_whatsapp_adapter(registry)
    if not adapter.verify_challenge(hub_mode, hub_verify_token):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid WhatsApp webhook verification token.",
        )
    return Response(content=hub_challenge or "", media_type="text/plain")


@router.post("/api/v1/webhooks/whatsapp/webhook")
async def whatsapp_webhook(
    request: Request,
    registry: AdapterRegistry = Depends(get_adapter_registry),
    identity_store: ChannelIdentityStore = Depends(get_identity_store),
    intake_service: MessageIntakeService = Depends(get_intake_service),
) -> dict[str, Any]:
    """Receive WhatsApp Business Cloud API messages, audio, PDFs & interactive replies."""
    adapter = _get_whatsapp_adapter(registry)
    raw_body = await request.body()
    if not adapter.verify_signature(request.headers, raw_body):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid WhatsApp webhook signature.",
        )

    try:
        payload: dict[str, Any] = json.loads(raw_body.decode("utf-8"))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Malformed JSON payload.",
        ) from exc

    messages = adapter.extract_inbound_messages(payload)
    if not messages:
        return {"status": "ignored", "reason": "no_inbound_messages"}

    first_msg = messages[0]
    sender_phone = adapter.extract_sender_phone(first_msg)
    if not sender_phone:
        return {"status": "ignored", "reason": "missing_sender_phone"}

    text_body = ""
    if str(first_msg.get("type") or "").lower() == "text" and isinstance(
        first_msg.get("text"), dict
    ):
        text_body = str(first_msg["text"].get("body") or "").strip()

    code = extract_verify_code(text_body)
    if code:
        consumed = await identity_store.consume_verify_code(ChannelType.WHATSAPP, code)
        if consumed is not None:
            tenant_id, workspace_id = consumed
            await identity_store.bind_channel_user(
                TenantBinding(
                    tenant_id=tenant_id,
                    workspace_id=workspace_id,
                    channel=ChannelType.WHATSAPP,
                    external_user_id=sender_phone,
                    external_chat_id=sender_phone,
                )
            )
            bind_request_context(user_id=tenant_id, workspace_id=workspace_id)
            try:
                await adapter.send_text(
                    sender_phone,
                    (
                        "Connected! Your WhatsApp approval copilot is linked. "
                        "You'll receive morning drops, draft approvals, and reply alerts here."
                    ),
                )
            except ChannelAdapterError as exc:
                logger.warning("whatsapp_verify_welcome_failed", error_type=type(exc).__name__)
            return {
                "status": "verified",
                "channel": ChannelType.WHATSAPP.value,
                "tenant_id": tenant_id,
                "workspace_id": workspace_id,
            }

    binding = await identity_store.resolve_tenant(
        ChannelType.WHATSAPP,
        external_chat_id=sender_phone,
        external_user_id=sender_phone,
    )
    if binding is None:
        logger.info("whatsapp_event_unlinked_tenant", chat_id=sender_phone)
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
