"""Registry mapping ChannelType values to configured ChannelAdapter instances."""

from __future__ import annotations

from app.adapters.base import ChannelAdapter, ChannelAdapterError
from app.domain.channels import ChannelType


class AdapterRegistry:
    """Lookup registry keeping the application layer decoupled from concrete adapters."""

    def __init__(self) -> None:
        self._adapters: dict[ChannelType, ChannelAdapter] = {}

    def register(self, adapter: ChannelAdapter) -> None:
        """Register or replace an adapter for its declared ChannelType."""
        self._adapters[adapter.channel] = adapter

    def get(self, channel: ChannelType) -> ChannelAdapter:
        """Return the registered adapter for channel or raise ChannelAdapterError."""
        adapter = self._adapters.get(channel)
        if adapter is None:
            raise ChannelAdapterError(f"No adapter registered for channel '{channel.value}'.")
        return adapter

    def has(self, channel: ChannelType) -> bool:
        """Return True if an adapter is registered for channel."""
        return channel in self._adapters

    def channels(self) -> list[ChannelType]:
        """Return all registered channel types."""
        return list(self._adapters.keys())
