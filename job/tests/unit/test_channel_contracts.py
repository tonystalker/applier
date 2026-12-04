"""Unit tests for channel-agnostic domain contracts, span highlighting, and AdapterRegistry."""

from __future__ import annotations

import html

import pytest

from app.adapters.base import ChannelAdapterError
from app.adapters.registry import AdapterRegistry
from app.adapters.telegram import TelegramAdapter
from app.domain.channels import (
    ChannelType,
    OutboundCard,
    extract_urls,
    highlight_text_spans,
)


def test_highlight_text_spans_handles_overlapping_and_special_chars() -> None:
    """Longer phrases win over substrings, regex chars are escaped, and HTML is safe."""
    body = "Loved Bitcask Go & C++ (<script>alert(1)</script>) raising $2.5M!"
    rendered = highlight_text_spans(
        body,
        ["Go", "Bitcask Go", "C++", "$2.5M"],
        wrap_fn=lambda span: f"<b><u>{span}</u></b>",
        escape_fn=lambda s: html.escape(s, quote=False),
    )
    assert "<b><u>Bitcask Go</u></b>" in rendered
    assert "<b><u>C++</u></b>" in rendered
    assert "<b><u>$2.5M</u></b>" in rendered
    assert "&lt;script&gt;" in rendered
    assert "<script>" not in rendered
    # Original plain body remains untouched
    card = OutboundCard(
        channel=ChannelType.TELEGRAM,
        chat_id="12345",
        body=body,
        highlighted_phrases=["Bitcask Go"],
    )
    assert card.body == body


def test_extract_urls_deduplicates_and_strips_trailing_punctuation() -> None:
    """URLs are extracted in order with trailing punctuation and Slack pipes cleaned."""
    text = (
        "Check https://github.com/alice/bitcask-go, and also "
        "https://alice.dev/portfolio! Duplicate: https://github.com/alice/bitcask-go. "
        "Slack style: <https://acme.ai/changelog|changelog>."
    )
    assert extract_urls(text) == [
        "https://github.com/alice/bitcask-go",
        "https://alice.dev/portfolio",
        "https://acme.ai/changelog",
    ]


def test_adapter_registry_lookup_and_missing_channel_error() -> None:
    """AdapterRegistry resolves registered adapters and raises clearly when absent."""
    registry = AdapterRegistry()
    tg = TelegramAdapter(bot_token="tg-token", webhook_secret="tg-secret")
    registry.register(tg)

    assert registry.has(ChannelType.TELEGRAM) is True
    assert registry.has(ChannelType.SLACK) is False
    assert registry.get(ChannelType.TELEGRAM) is tg
    assert registry.channels() == [ChannelType.TELEGRAM]

    with pytest.raises(ChannelAdapterError, match="slack"):
        registry.get(ChannelType.SLACK)
