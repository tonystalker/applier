"""Tenant isolation context and cryptographic webhook verification helpers."""

from __future__ import annotations

import hashlib
import hmac
from typing import Literal

from pydantic import BaseModel, ConfigDict


class RequestContext(BaseModel):
    """Immutable authenticated context injected into application workflows and LangGraph configs.

    Security invariant: ``user_id`` and ``workspace_id`` MUST originate from verified
    middleware/webhook authentication—never from LLM tool arguments.
    """

    model_config = ConfigDict(frozen=True)

    request_id: str
    user_id: str | None = None
    workspace_id: str | None = None
    impersonated_by: str | None = None
    impersonation_mode: Literal["READ_ONLY", "ELEVATED"] | None = None


def verify_hmac_sha256(
    secret: str,
    payload: bytes,
    signature: str,
    *,
    prefix: str = "",
) -> bool:
    """Verify an HMAC-SHA256 webhook signature in constant time."""
    if not secret or not signature:
        return False

    digest = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    expected = f"{prefix}{digest}"
    return hmac.compare_digest(expected, signature)
