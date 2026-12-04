"""Channel-agnostic messaging domain contracts and pure text-highlighting helpers."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

_URL_PATTERN = re.compile(r"https?://[^\s<>()\[\]\"'|]+")


class ChannelType(StrEnum):
    """Supported chat transport channels."""

    SLACK = "slack"
    TELEGRAM = "telegram"
    SENDBLUE = "sendblue"
    WHATSAPP = "whatsapp"
    RCS = "rcs"
    WEB = "web"


class AttachmentType(StrEnum):
    """Supported inbound attachment types."""

    AUDIO = "audio"
    PDF = "pdf"
    IMAGE = "image"
    LINK = "link"
    OTHER = "other"


class InboundEventKind(StrEnum):
    """Normalized inbound interaction category."""

    MESSAGE = "message"
    BUTTON_ACTION = "button_action"
    COMMAND = "command"


class InboundAttachment(BaseModel):
    """Normalized attachment metadata and extracted text payload."""

    model_config = ConfigDict(extra="forbid")

    attachment_id: str | None = None
    type: AttachmentType
    filename: str | None = None
    mime_type: str | None = None
    url: str | None = None
    file_id: str | None = None
    size_bytes: int | None = Field(default=None, ge=0)
    duration_seconds: float | None = Field(default=None, ge=0.0)
    raw_bytes: bytes | None = Field(default=None, exclude=True)
    extracted_text: str | None = None


class NormalizedInboundEvent(BaseModel):
    """Channel-agnostic inbound message or button tap entering the outreach brain."""

    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(min_length=1, max_length=256)
    channel: ChannelType
    tenant_id: str = Field(min_length=1, max_length=128)
    workspace_id: str | None = Field(default=None, max_length=128)
    external_user_id: str = Field(min_length=1, max_length=128)
    external_team_id: str | None = Field(default=None, max_length=128)
    chat_id: str = Field(min_length=1, max_length=256)
    thread_id: str | None = Field(default=None, max_length=256)
    message_id: str | None = Field(default=None, max_length=256)
    kind: InboundEventKind = InboundEventKind.MESSAGE
    text: str = ""
    attachments: list[InboundAttachment] = Field(default_factory=list)
    action_id: str | None = Field(default=None, max_length=128)
    action_value: str | None = Field(default=None, max_length=1024)
    received_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("text")
    @classmethod
    def _strip_null_bytes(cls, value: str) -> str:
        return value.replace("\x00", "")


class CardActionButton(BaseModel):
    """Channel-agnostic interactive action button rendered on an OutboundCard."""

    model_config = ConfigDict(extra="forbid")

    action_id: str = Field(min_length=1, max_length=128)
    label: str = Field(min_length=1, max_length=80)
    value: str = Field(default="", max_length=512)
    style: Literal["primary", "danger", "default"] = "default"
    url: str | None = None


class OutboundCard(BaseModel):
    """Channel-agnostic outbound message/draft card rendered natively by adapters.

    Invariant: ``body`` ALWAYS remains clean plain text (zero HTML/Markdown highlight tags)
    so Gmail dispatch never leaks formatting markup.
    """

    model_config = ConfigDict(extra="forbid")

    card_id: str | None = Field(default=None, max_length=128)
    channel: ChannelType
    chat_id: str = Field(min_length=1, max_length=256)
    thread_id: str | None = Field(default=None, max_length=256)
    target_message_id: str | None = Field(default=None, max_length=256)
    external_team_id: str | None = Field(default=None, max_length=128)
    title: str | None = Field(default=None, max_length=200)
    body: str = Field(min_length=1)
    highlighted_phrases: list[str] = Field(default_factory=list)
    footer: str | None = Field(default=None, max_length=500)
    buttons: list[CardActionButton] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class OutboundReceipt(BaseModel):
    """Delivery confirmation returned by a ChannelAdapter after sending or editing a card."""

    model_config = ConfigDict(extra="forbid")

    channel: ChannelType
    chat_id: str
    message_id: str
    edited: bool = False
    raw_response: dict[str, Any] = Field(default_factory=dict)


class MergedTurn(BaseModel):
    """Coalesced multi-message burst flushed from the 4-second Redis sliding buffer."""

    model_config = ConfigDict(extra="forbid")

    tenant_id: str
    workspace_id: str | None = None
    channel: ChannelType
    chat_id: str
    thread_id: str | None = None
    external_user_id: str
    external_team_id: str | None = None
    events: list[NormalizedInboundEvent] = Field(min_length=1)
    combined_text: str
    urls: list[str] = Field(default_factory=list)
    has_voice: bool = False
    has_pdf: bool = False
    first_received_at: datetime
    flushed_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


def highlight_text_spans(
    text: str,
    phrases: list[str],
    *,
    wrap_fn: Callable[[str], str],
    escape_fn: Callable[[str], str] | None = None,
) -> str:
    """Apply non-overlapping span highlights without mutating the underlying plain text."""
    esc = escape_fn if escape_fn is not None else (lambda s: s)
    cleaned_phrases = sorted(
        {phrase.strip() for phrase in phrases if phrase and phrase.strip()},
        key=len,
        reverse=True,
    )
    if not cleaned_phrases:
        return esc(text)

    pattern = re.compile("|".join(re.escape(phrase) for phrase in cleaned_phrases))
    parts: list[str] = []
    cursor = 0
    for match in pattern.finditer(text):
        start, end = match.span()
        if start > cursor:
            parts.append(esc(text[cursor:start]))
        parts.append(wrap_fn(esc(text[start:end])))
        cursor = end

    if cursor < len(text):
        parts.append(esc(text[cursor:]))
    return "".join(parts)


def extract_urls(text: str) -> list[str]:
    """Extract unique HTTP(S) URLs from text while preserving first-seen order."""
    seen: set[str] = set()
    urls: list[str] = []
    for raw in _URL_PATTERN.findall(text):
        cleaned = raw.rstrip(".,;:!?)")
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            urls.append(cleaned)
    return urls
