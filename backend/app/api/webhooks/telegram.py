"""Telegram Bot API webhook route with secret-token verification."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.adapters.base import ChannelAdapterError
from app.adapters.registry import AdapterRegistry
from app.adapters.telegram import TelegramAdapter
from app.api.webhooks.deps import (
    get_adapter_registry,
    get_identity_store,
    get_intake_service,
)
from app.core.logging import bind_request_context, get_logger
from app.domain.channels import ChannelType, InboundEventKind
from app.services.channel_identity import ChannelIdentityStore
from app.services.debouncer import MessageIntakeService

router = APIRouter(tags=["telegram"])
logger = get_logger(__name__)


def _get_telegram_adapter(registry: AdapterRegistry) -> TelegramAdapter:
    adapter = registry.get(ChannelType.TELEGRAM)
    if not isinstance(adapter, TelegramAdapter):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Telegram adapter is not configured.",
        )
    return adapter


def _extract_telegram_ids(payload: dict[str, Any]) -> tuple[str, str]:
    callback = payload.get("callback_query")
    if isinstance(callback, dict):
        sender = callback.get("from") or {}
        message = callback.get("message") or {}
        chat = message.get("chat") or {}
        return str(chat.get("id") or ""), str(sender.get("id") or "")

    message = payload.get("message")
    if isinstance(message, dict):
        sender = message.get("from") or {}
        chat = message.get("chat") or {}
        return str(chat.get("id") or ""), str(sender.get("id") or "")

    return "", ""


@router.post("/api/v1/webhooks/telegram/webhook")
async def telegram_webhook(
    request: Request,
    registry: AdapterRegistry = Depends(get_adapter_registry),
    identity_store: ChannelIdentityStore = Depends(get_identity_store),
    intake_service: MessageIntakeService = Depends(get_intake_service),
) -> dict[str, Any]:
    """Receive Telegram Bot API updates (messages, .ogg voice, PDFs, callback_query)."""
    adapter = _get_telegram_adapter(registry)
    raw_body = await request.body()
    if not adapter.verify_signature(request.headers, raw_body):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Telegram webhook secret token.",
        )

    try:
        payload: dict[str, Any] = json.loads(raw_body.decode("utf-8"))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Malformed JSON payload.",
        ) from exc

    chat_id, external_user_id = _extract_telegram_ids(payload)
    if not chat_id:
        return {"status": "ignored"}

    binding = await identity_store.resolve_tenant(
        ChannelType.TELEGRAM,
        external_chat_id=chat_id,
        external_user_id=external_user_id or None,
    )
    if binding is None:
        logger.info("telegram_event_unlinked_tenant", chat_id=chat_id)
        return {"status": "ignored", "reason": "unlinked_tenant"}

    bind_request_context(user_id=binding.tenant_id, workspace_id=binding.workspace_id)
    normalized = adapter.parse_webhook(
        payload,
        tenant_id=binding.tenant_id,
        workspace_id=binding.workspace_id,
    )
    if normalized is None:
        return {"status": "ignored"}

    if normalized.kind == InboundEventKind.BUTTON_ACTION:
        cb_id = normalized.metadata.get("callback_query_id")
        if cb_id:
            try:
                await adapter.answer_callback_query(str(cb_id))
            except ChannelAdapterError as exc:
                logger.warning("telegram_answer_callback_failed", error_type=type(exc).__name__)

    outcome = await intake_service.ingest(normalized)
    return {
        "status": outcome.status,
        "is_first_in_burst": outcome.is_first_in_burst,
        "first_look_sent": outcome.first_look_sent,
        "buffer_length": outcome.buffer_length,
    }
