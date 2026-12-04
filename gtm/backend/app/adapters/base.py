"""Abstract ChannelAdapter contract isolating transport details from the outreach brain."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from typing import Any

from app.domain.channels import (
    ChannelType,
    InboundAttachment,
    NormalizedInboundEvent,
    OutboundCard,
    OutboundReceipt,
)


class ChannelAdapterError(RuntimeError):
    """Raised when a channel transport request fails or payload cannot be handled."""


class ChannelAdapter(ABC):
    """Transport abstraction implemented by Slack, Telegram, Sendblue, and WhatsApp adapters."""

    channel: ChannelType

    @abstractmethod
    def verify_signature(self, headers: Mapping[str, str], raw_body: bytes) -> bool:
        """Verify provider webhook authenticity in constant time."""

    @abstractmethod
    def parse_webhook(
        self,
        payload: dict[str, Any],
        *,
        tenant_id: str,
        workspace_id: str | None = None,
    ) -> NormalizedInboundEvent | None:
        """Convert a provider-specific webhook payload into a NormalizedInboundEvent."""

    @abstractmethod
    async def download_attachment(
        self,
        attachment: InboundAttachment,
        *,
        bot_token: str | None = None,
    ) -> bytes:
        """Download raw binary bytes (voice note or PDF) for an inbound attachment."""

    @abstractmethod
    def render_card(self, card: OutboundCard) -> dict[str, Any]:
        """Render a channel-agnostic OutboundCard into provider-native payload format."""

    @abstractmethod
    async def send_card(
        self,
        card: OutboundCard,
        *,
        bot_token: str | None = None,
    ) -> OutboundReceipt:
        """Send a new card or edit an existing card in-place if target_message_id is set."""

    async def send_text(
        self,
        chat_id: str,
        text: str,
        *,
        thread_id: str | None = None,
        external_team_id: str | None = None,
        bot_token: str | None = None,
    ) -> OutboundReceipt:
        """Send a lightweight plain-text message (e.g. instant 'first look' ack)."""
        card = OutboundCard(
            channel=self.channel,
            chat_id=chat_id,
            thread_id=thread_id,
            external_team_id=external_team_id,
            body=text,
        )
        return await self.send_card(card, bot_token=bot_token)
