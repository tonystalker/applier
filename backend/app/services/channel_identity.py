"""Tenant-to-channel identity binding and encrypted Slack OAuth workspace installation store."""

from __future__ import annotations

import json
import secrets
from abc import ABC, abstractmethod
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from redis.asyncio import Redis

from app.core.crypto import TokenCipher
from app.domain.channels import ChannelType


class TenantBinding(BaseModel):
    """Maps an external chat/user/workspace identity to an internal tenant & workspace."""

    model_config = ConfigDict(extra="forbid")

    tenant_id: str = Field(min_length=1)
    workspace_id: str | None = None
    channel: ChannelType
    external_team_id: str | None = None
    external_user_id: str = Field(min_length=1)
    external_chat_id: str = Field(min_length=1)


class SlackWorkspaceInstall(BaseModel):
    """Multi-workspace Slack OAuth 2.0 installation record (bot_token encrypted at rest)."""

    model_config = ConfigDict(extra="forbid")

    team_id: str = Field(min_length=1)
    team_name: str = ""
    bot_user_id: str = ""
    encrypted_bot_token: str = Field(min_length=1)
    tenant_id: str = Field(min_length=1)
    workspace_id: str | None = None
    scopes: list[str] = Field(default_factory=list)


class ChannelIdentityStore(ABC):
    """Abstract store resolving external channel IDs to authenticated internal tenants."""

    @abstractmethod
    async def bind_channel_user(self, binding: TenantBinding) -> None:
        """Bind a channel user/chat/team tuple to an internal tenant_id and workspace_id."""

    @abstractmethod
    async def bind_team_user(
        self,
        *,
        channel: ChannelType,
        external_team_id: str,
        external_user_id: str,
        tenant_id: str,
        workspace_id: str | None = None,
    ) -> None:
        """Bind a workspace/team user (e.g. Slack OAuth installer) across any DM chat_id."""

    @abstractmethod
    async def resolve_tenant(
        self,
        channel: ChannelType,
        *,
        external_chat_id: str,
        external_user_id: str | None = None,
        external_team_id: str | None = None,
    ) -> TenantBinding | None:
        """Resolve an inbound channel event to its authenticated TenantBinding."""

    @abstractmethod
    async def save_slack_installation(
        self,
        *,
        team_id: str,
        team_name: str,
        bot_user_id: str,
        bot_token: str,
        tenant_id: str,
        workspace_id: str | None = None,
        scopes: list[str] | None = None,
    ) -> SlackWorkspaceInstall:
        """Encrypt and persist a Slack OAuth v2 workspace installation."""

    @abstractmethod
    async def get_slack_bot_token(self, team_id: str) -> str | None:
        """Return the decrypted Slack bot token (xoxb-...) for a workspace team_id."""

    @abstractmethod
    async def create_oauth_state(
        self,
        *,
        tenant_id: str,
        workspace_id: str | None = None,
        ttl_seconds: int = 600,
    ) -> str:
        """Issue a single-use CSRF state token for OAuth installation."""

    @abstractmethod
    async def consume_oauth_state(self, state: str) -> tuple[str, str | None] | None:
        """Consume a single-use OAuth state token, returning (tenant_id, workspace_id)."""


def _binding_key(
    channel: ChannelType,
    *,
    external_team_id: str | None,
    external_chat_id: str,
    external_user_id: str | None,
) -> str:
    team_part = external_team_id or "_"
    user_part = external_user_id or "_"
    return f"channel:bind:{channel.value}:{team_part}:{external_chat_id}:{user_part}"


def _chat_fallback_key(
    channel: ChannelType,
    *,
    external_team_id: str | None,
    external_chat_id: str,
) -> str:
    team_part = external_team_id or "_"
    return f"channel:chat:{channel.value}:{team_part}:{external_chat_id}"


def _team_user_key(
    channel: ChannelType,
    *,
    external_team_id: str,
    external_user_id: str,
) -> str:
    return f"channel:team_user:{channel.value}:{external_team_id}:{external_user_id}"


class RedisChannelIdentityStore(ChannelIdentityStore):
    """Redis-backed channel identity and Fernet-encrypted Slack installation store."""

    def __init__(self, redis_client: Redis, cipher: TokenCipher) -> None:
        self._redis = redis_client
        self._cipher = cipher

    async def bind_channel_user(self, binding: TenantBinding) -> None:
        payload = binding.model_dump_json()
        exact_key = _binding_key(
            binding.channel,
            external_team_id=binding.external_team_id,
            external_chat_id=binding.external_chat_id,
            external_user_id=binding.external_user_id,
        )
        chat_key = _chat_fallback_key(
            binding.channel,
            external_team_id=binding.external_team_id,
            external_chat_id=binding.external_chat_id,
        )
        await self._redis.set(exact_key, payload)
        await self._redis.set(chat_key, payload)

    async def bind_team_user(
        self,
        *,
        channel: ChannelType,
        external_team_id: str,
        external_user_id: str,
        tenant_id: str,
        workspace_id: str | None = None,
    ) -> None:
        binding = TenantBinding(
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            channel=channel,
            external_team_id=external_team_id,
            external_user_id=external_user_id,
            external_chat_id="*",
        )
        key = _team_user_key(
            channel,
            external_team_id=external_team_id,
            external_user_id=external_user_id,
        )
        await self._redis.set(key, binding.model_dump_json())

    async def resolve_tenant(
        self,
        channel: ChannelType,
        *,
        external_chat_id: str,
        external_user_id: str | None = None,
        external_team_id: str | None = None,
    ) -> TenantBinding | None:
        if external_user_id:
            exact_key = _binding_key(
                channel,
                external_team_id=external_team_id,
                external_chat_id=external_chat_id,
                external_user_id=external_user_id,
            )
            raw = await self._redis.get(exact_key)
            if raw:
                return TenantBinding.model_validate_json(raw)

            if external_team_id:
                team_user_key = _team_user_key(
                    channel,
                    external_team_id=external_team_id,
                    external_user_id=external_user_id,
                )
                raw = await self._redis.get(team_user_key)
                if raw:
                    binding = TenantBinding.model_validate_json(raw)
                    return binding.model_copy(update={"external_chat_id": external_chat_id})

            # Never fall back to user-agnostic chat bindings when external_user_id is known.
            return None

        chat_key = _chat_fallback_key(
            channel,
            external_team_id=external_team_id,
            external_chat_id=external_chat_id,
        )
        raw = await self._redis.get(chat_key)
        if raw:
            return TenantBinding.model_validate_json(raw)
        return None

    async def save_slack_installation(
        self,
        *,
        team_id: str,
        team_name: str,
        bot_user_id: str,
        bot_token: str,
        tenant_id: str,
        workspace_id: str | None = None,
        scopes: list[str] | None = None,
    ) -> SlackWorkspaceInstall:
        encrypted = self._cipher.encrypt(bot_token)
        install = SlackWorkspaceInstall(
            team_id=team_id,
            team_name=team_name,
            bot_user_id=bot_user_id,
            encrypted_bot_token=encrypted,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            scopes=scopes or [],
        )
        await self._redis.set(f"slack:install:{team_id}", install.model_dump_json())
        return install

    async def get_slack_bot_token(self, team_id: str) -> str | None:
        raw = await self._redis.get(f"slack:install:{team_id}")
        if not raw:
            return None
        install = SlackWorkspaceInstall.model_validate_json(raw)
        return self._cipher.decrypt(install.encrypted_bot_token)

    async def create_oauth_state(
        self,
        *,
        tenant_id: str,
        workspace_id: str | None = None,
        ttl_seconds: int = 600,
    ) -> str:
        state = secrets.token_urlsafe(24)
        payload = json.dumps({"tenant_id": tenant_id, "workspace_id": workspace_id})
        await self._redis.set(f"oauth:state:{state}", payload, ex=ttl_seconds)
        return state

    async def consume_oauth_state(self, state: str) -> tuple[str, str | None] | None:
        key = f"oauth:state:{state}"
        raw = await self._redis.getdel(key)
        if not raw:
            return None
        data: dict[str, Any] = json.loads(raw)
        tenant_id = str(data["tenant_id"])
        workspace_id = data.get("workspace_id")
        return tenant_id, (str(workspace_id) if workspace_id is not None else None)


class InMemoryChannelIdentityStore(ChannelIdentityStore):
    """In-memory identity store for isolated unit tests (still encrypts Slack tokens)."""

    def __init__(self, cipher: TokenCipher) -> None:
        self._cipher = cipher
        self._bindings: dict[str, TenantBinding] = {}
        self._slack_installs: dict[str, SlackWorkspaceInstall] = {}
        self._oauth_states: dict[str, tuple[str, str | None]] = {}

    async def bind_channel_user(self, binding: TenantBinding) -> None:
        self._bindings[
            _binding_key(
                binding.channel,
                external_team_id=binding.external_team_id,
                external_chat_id=binding.external_chat_id,
                external_user_id=binding.external_user_id,
            )
        ] = binding
        self._bindings[
            _chat_fallback_key(
                binding.channel,
                external_team_id=binding.external_team_id,
                external_chat_id=binding.external_chat_id,
            )
        ] = binding

    async def bind_team_user(
        self,
        *,
        channel: ChannelType,
        external_team_id: str,
        external_user_id: str,
        tenant_id: str,
        workspace_id: str | None = None,
    ) -> None:
        self._bindings[
            _team_user_key(
                channel,
                external_team_id=external_team_id,
                external_user_id=external_user_id,
            )
        ] = TenantBinding(
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            channel=channel,
            external_team_id=external_team_id,
            external_user_id=external_user_id,
            external_chat_id="*",
        )

    async def resolve_tenant(
        self,
        channel: ChannelType,
        *,
        external_chat_id: str,
        external_user_id: str | None = None,
        external_team_id: str | None = None,
    ) -> TenantBinding | None:
        if external_user_id:
            exact = self._bindings.get(
                _binding_key(
                    channel,
                    external_team_id=external_team_id,
                    external_chat_id=external_chat_id,
                    external_user_id=external_user_id,
                )
            )
            if exact is not None:
                return exact
            if external_team_id:
                team_user = self._bindings.get(
                    _team_user_key(
                        channel,
                        external_team_id=external_team_id,
                        external_user_id=external_user_id,
                    )
                )
                if team_user is not None:
                    return team_user.model_copy(update={"external_chat_id": external_chat_id})
            return None
        return self._bindings.get(
            _chat_fallback_key(
                channel,
                external_team_id=external_team_id,
                external_chat_id=external_chat_id,
            )
        )

    async def save_slack_installation(
        self,
        *,
        team_id: str,
        team_name: str,
        bot_user_id: str,
        bot_token: str,
        tenant_id: str,
        workspace_id: str | None = None,
        scopes: list[str] | None = None,
    ) -> SlackWorkspaceInstall:
        install = SlackWorkspaceInstall(
            team_id=team_id,
            team_name=team_name,
            bot_user_id=bot_user_id,
            encrypted_bot_token=self._cipher.encrypt(bot_token),
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            scopes=scopes or [],
        )
        self._slack_installs[team_id] = install
        return install

    async def get_slack_bot_token(self, team_id: str) -> str | None:
        install = self._slack_installs.get(team_id)
        if install is None:
            return None
        return self._cipher.decrypt(install.encrypted_bot_token)

    async def create_oauth_state(
        self,
        *,
        tenant_id: str,
        workspace_id: str | None = None,
        ttl_seconds: int = 600,
    ) -> str:
        state = secrets.token_urlsafe(24)
        self._oauth_states[state] = (tenant_id, workspace_id)
        return state

    async def consume_oauth_state(self, state: str) -> tuple[str, str | None] | None:
        return self._oauth_states.pop(state, None)
