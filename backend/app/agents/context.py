"""Strict RunnableConfig tenant context extraction & construction for LangGraph agents."""

from __future__ import annotations

import uuid
from typing import Any

from langchain_core.runnables import RunnableConfig
from pydantic import BaseModel, ConfigDict

from app.db.repositories import TenantAccessError


class TenantRuntimeContext(BaseModel):
    """Authenticated tenant context injected exclusively via RunnableConfig."""

    model_config = ConfigDict(frozen=True)

    user_id: uuid.UUID
    workspace_id: uuid.UUID
    thread_id: str | None = None


def _parse_uuid(raw_value: Any, *, field_name: str) -> uuid.UUID:
    if isinstance(raw_value, uuid.UUID):
        return raw_value
    if isinstance(raw_value, str):
        cleaned = raw_value.strip()
        if cleaned:
            try:
                return uuid.UUID(cleaned)
            except ValueError as exc:
                raise TenantAccessError(
                    f"Invalid UUID for {field_name} in RunnableConfig."
                ) from exc
    raise TenantAccessError(f"Missing required {field_name} in RunnableConfig.")


def extract_tenant_context(config: RunnableConfig | None) -> TenantRuntimeContext:
    """Extract and validate authenticated (user_id, workspace_id) from RunnableConfig.

    Security invariant: Agent tools MUST obtain tenant identity exclusively through this
    helper—never from LLM-supplied tool arguments.
    """
    if not config or not isinstance(config, dict):
        raise TenantAccessError("Missing RunnableConfig with authenticated tenant context.")
    configurable = config.get("configurable")
    if not isinstance(configurable, dict):
        raise TenantAccessError("Missing 'configurable' map in RunnableConfig.")

    user_id = _parse_uuid(configurable.get("user_id"), field_name="user_id")
    workspace_id = _parse_uuid(configurable.get("workspace_id"), field_name="workspace_id")
    raw_thread_id = configurable.get("thread_id")
    thread_id = str(raw_thread_id).strip() if raw_thread_id is not None else None
    if thread_id == "":
        thread_id = None

    return TenantRuntimeContext(
        user_id=user_id,
        workspace_id=workspace_id,
        thread_id=thread_id,
    )


def build_tenant_runnable_config(
    *,
    user_id: uuid.UUID | str,
    workspace_id: uuid.UUID | str,
    thread_id: str | None = None,
) -> RunnableConfig:
    """Construct a LangGraph RunnableConfig carrying authenticated tenant identifiers."""
    resolved_user_id = _parse_uuid(user_id, field_name="user_id")
    resolved_workspace_id = _parse_uuid(workspace_id, field_name="workspace_id")
    configurable: dict[str, Any] = {
        "user_id": str(resolved_user_id),
        "workspace_id": str(resolved_workspace_id),
    }
    if thread_id and thread_id.strip():
        configurable["thread_id"] = thread_id.strip()
    return {"configurable": configurable}
