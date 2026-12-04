"""FastAPI state dependencies for channel webhooks and OAuth flows."""

from __future__ import annotations

from fastapi import HTTPException, Request, status

from app.adapters.registry import AdapterRegistry
from app.services.channel_identity import ChannelIdentityStore
from app.services.debouncer import MessageIntakeService
from app.services.discovery_connectors import SharedDiscoveryService


def get_adapter_registry(request: Request) -> AdapterRegistry:
    """Return configured AdapterRegistry from app.state."""
    registry: AdapterRegistry | None = getattr(request.app.state, "adapter_registry", None)
    if registry is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Adapter registry is not initialized.",
        )
    return registry


def get_identity_store(request: Request) -> ChannelIdentityStore:
    """Return configured ChannelIdentityStore from app.state."""
    store: ChannelIdentityStore | None = getattr(request.app.state, "identity_store", None)
    if store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Channel identity store is not initialized.",
        )
    return store


def get_intake_service(request: Request) -> MessageIntakeService:
    """Return configured MessageIntakeService from app.state."""
    service: MessageIntakeService | None = getattr(request.app.state, "intake_service", None)
    if service is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Message intake service is not initialized.",
        )
    return service


def get_discovery_service(request: Request) -> SharedDiscoveryService:
    """Return configured SharedDiscoveryService from app.state."""
    service: SharedDiscoveryService | None = getattr(request.app.state, "discovery_service", None)
    if service is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Shared discovery service is not initialized.",
        )
    return service
