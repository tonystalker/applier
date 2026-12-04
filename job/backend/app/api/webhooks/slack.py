"""Slack OAuth 2.0 multi-workspace install, Events API, and Interactive Block Kit webhooks."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qs

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse, RedirectResponse

from app.adapters.base import ChannelAdapterError
from app.adapters.registry import AdapterRegistry
from app.adapters.slack import SlackAdapter
from app.api.webhooks.deps import (
    get_adapter_registry,
    get_identity_store,
    get_intake_service,
)
from app.core.config import resolve_request_settings
from app.core.logging import bind_request_context, get_logger
from app.domain.channels import ChannelType
from app.services.channel_identity import ChannelIdentityStore
from app.services.debouncer import MessageIntakeService
from app.services.web_auth import get_authenticated_context

router = APIRouter(tags=["slack"])
logger = get_logger(__name__)


def _get_slack_adapter(registry: AdapterRegistry) -> SlackAdapter:
    adapter = registry.get(ChannelType.SLACK)
    if not isinstance(adapter, SlackAdapter):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Slack adapter is not configured.",
        )
    return adapter


async def _enforce_slack_oauth_owner(
    request: Request,
    user_id: str = Query(min_length=1),
) -> None:
    """Require authenticated Web session whenever sessions are enabled or in staging/prod."""
    settings = resolve_request_settings(request.app.state)
    has_sessions = getattr(request.app.state, "web_session_service", None) is not None
    if not has_sessions and settings.app_env not in {"staging", "production"}:
        return
    ctx = await get_authenticated_context(request)
    if ctx.user_id != user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot initiate Slack OAuth for another user.",
        )


@router.get("/api/v1/oauth/slack/install")
async def slack_oauth_install(
    user_id: str = Query(min_length=1),
    workspace_id: str | None = Query(default=None),
    redirect: bool = Query(default=False),
    _: None = Depends(_enforce_slack_oauth_owner),
    registry: AdapterRegistry = Depends(get_adapter_registry),
    identity_store: ChannelIdentityStore = Depends(get_identity_store),
) -> Response:
    """Generate a Slack OAuth v2 install URL protected by a single-use CSRF state token."""
    adapter = _get_slack_adapter(registry)
    state = await identity_store.create_oauth_state(tenant_id=user_id, workspace_id=workspace_id)
    try:
        install_url = adapter.build_oauth_install_url(state=state)
    except ChannelAdapterError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    if redirect:
        return RedirectResponse(url=install_url, status_code=status.HTTP_302_FOUND)
    return JSONResponse(content={"install_url": install_url, "state": state})


@router.get("/api/v1/oauth/slack/callback")
async def slack_oauth_callback(
    request: Request,
    state: str = Query(min_length=1),
    code: str | None = Query(default=None, min_length=1),
    error: str | None = Query(default=None),
    registry: AdapterRegistry = Depends(get_adapter_registry),
    identity_store: ChannelIdentityStore = Depends(get_identity_store),
) -> Response:
    """Complete Slack OAuth v2 code exchange and persist encrypted workspace bot token."""
    accept = request.headers.get("accept", "").lower()
    is_browser = "text/html" in accept and "application/json" not in accept

    consumed = await identity_store.consume_oauth_state(state)
    if consumed is None:
        if is_browser:
            settings = resolve_request_settings(request.app.state)
            target = f"{settings.frontend_url.rstrip('/')}/?slack=error"
            return RedirectResponse(url=target, status_code=status.HTTP_302_FOUND)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired Slack OAuth state.",
        )

    if error or not code:
        if is_browser:
            settings = resolve_request_settings(request.app.state)
            target = f"{settings.frontend_url.rstrip('/')}/?slack=cancelled"
            return RedirectResponse(url=target, status_code=status.HTTP_302_FOUND)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Slack OAuth authorization failed: {error or 'missing_code'}.",
        )

    tenant_id, workspace_id = consumed
    adapter = _get_slack_adapter(registry)
    try:
        oauth_data = await adapter.exchange_oauth_code(code=code)
    except ChannelAdapterError as exc:
        if is_browser:
            settings = resolve_request_settings(request.app.state)
            target = f"{settings.frontend_url.rstrip('/')}/?slack=error"
            return RedirectResponse(url=target, status_code=status.HTTP_302_FOUND)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    install = await identity_store.save_slack_installation(
        team_id=oauth_data["team_id"],
        team_name=oauth_data["team_name"],
        bot_user_id=oauth_data["bot_user_id"],
        bot_token=oauth_data["access_token"],
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        scopes=oauth_data["scopes"],
    )
    authed_user_id = str(oauth_data.get("authed_user_id") or "").strip()
    if authed_user_id and install.team_id:
        await identity_store.bind_team_user(
            channel=ChannelType.SLACK,
            external_team_id=install.team_id,
            external_user_id=authed_user_id,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
        )
    logger.info(
        "slack_workspace_installed",
        team_id=install.team_id,
        tenant_id=tenant_id,
        workspace_id=workspace_id,
    )
    accept = request.headers.get("accept", "").lower()
    if "text/html" in accept and "application/json" not in accept:
        settings = resolve_request_settings(request.app.state)
        target = f"{settings.frontend_url.rstrip('/')}/?slack=installed"
        return RedirectResponse(url=target, status_code=status.HTTP_302_FOUND)
    return JSONResponse(
        content={
            "status": "installed",
            "team_id": install.team_id,
            "team_name": install.team_name,
            "tenant_id": install.tenant_id,
            "workspace_id": install.workspace_id,
        }
    )


@router.post("/api/v1/webhooks/slack/events")
async def slack_events_webhook(
    request: Request,
    registry: AdapterRegistry = Depends(get_adapter_registry),
    identity_store: ChannelIdentityStore = Depends(get_identity_store),
    intake_service: MessageIntakeService = Depends(get_intake_service),
) -> dict[str, Any]:
    """Receive Slack Events API callbacks with HMAC-SHA256 signature verification."""
    adapter = _get_slack_adapter(registry)
    raw_body = await request.body()
    if not adapter.verify_signature(request.headers, raw_body):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Slack request signature.",
        )

    try:
        payload: dict[str, Any] = json.loads(raw_body.decode("utf-8"))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Malformed JSON payload.",
        ) from exc

    if payload.get("type") == "url_verification":
        return {"challenge": str(payload.get("challenge") or "")}

    raw_event = payload.get("event")
    event_obj: dict[str, Any] = raw_event if isinstance(raw_event, dict) else {}
    team_id = str(payload.get("team_id") or "") or None
    chat_id = str(event_obj.get("channel") or "")
    external_user_id = str(event_obj.get("user") or "")

    if not chat_id:
        return {"status": "ignored"}

    binding = await identity_store.resolve_tenant(
        ChannelType.SLACK,
        external_chat_id=chat_id,
        external_user_id=external_user_id or None,
        external_team_id=team_id,
    )
    if binding is None:
        logger.info(
            "slack_event_unlinked_tenant",
            team_id=team_id,
            chat_id=chat_id,
        )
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


@router.post("/api/v1/webhooks/slack/interactions")
async def slack_interactions_webhook(
    request: Request,
    registry: AdapterRegistry = Depends(get_adapter_registry),
    identity_store: ChannelIdentityStore = Depends(get_identity_store),
    intake_service: MessageIntakeService = Depends(get_intake_service),
) -> dict[str, Any]:
    """Receive Slack Interactive Block Kit button callbacks."""
    adapter = _get_slack_adapter(registry)
    raw_body = await request.body()
    if not adapter.verify_signature(request.headers, raw_body):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Slack request signature.",
        )

    parsed_form = parse_qs(raw_body.decode("utf-8"))
    raw_payload_list = parsed_form.get("payload")
    if not raw_payload_list:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing Slack interaction payload.",
        )

    try:
        payload: dict[str, Any] = json.loads(raw_payload_list[0])
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Malformed Slack interaction payload JSON.",
        ) from exc

    team_id = str((payload.get("team") or {}).get("id") or "") or None
    channel_id = str(
        (payload.get("channel") or {}).get("id")
        or (payload.get("container") or {}).get("channel_id")
        or ""
    )
    external_user_id = str((payload.get("user") or {}).get("id") or "")
    if not channel_id:
        return {"status": "ignored"}

    binding = await identity_store.resolve_tenant(
        ChannelType.SLACK,
        external_chat_id=channel_id,
        external_user_id=external_user_id or None,
        external_team_id=team_id,
    )
    if binding is None:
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
    return {"status": outcome.status}
