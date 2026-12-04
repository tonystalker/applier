"""Tenant-to-channel identity binding and encrypted Slack OAuth workspace installation store."""

from __future__ import annotations

import json
import re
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


class PreferredChat(BaseModel):
    """Most recently active outbound chat target for a tenant/workspace."""

    model_config = ConfigDict(extra="forbid")

    tenant_id: str = Field(min_length=1)
    workspace_id: str | None = None
    channel: ChannelType
    chat_id: str = Field(min_length=1)
    external_team_id: str | None = None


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

    async def set_preferred_chat(self, preferred: PreferredChat) -> None:
        """Record the active outbound chat destination for proactive alerts/follow-ups."""
        return None

    async def get_preferred_chat(
        self,
        tenant_id: str,
        *,
        workspace_id: str | None = None,
    ) -> PreferredChat | None:
        """Return the user's preferred outbound chat destination, if linked."""
        return None

    async def create_verify_code(
        self,
        channel: ChannelType,
        *,
        tenant_id: str,
        workspace_id: str | None = None,
        code: str,
        ttl_seconds: int = 900,
    ) -> str:
        """Store a short-lived inbound verification code for linking a channel."""
        raise NotImplementedError

    async def consume_verify_code(
        self,
        channel: ChannelType,
        code: str,
    ) -> tuple[str, str | None] | None:
        """Consume a single-use channel verification code, returning (tenant_id, workspace_id)."""
        raise NotImplementedError

    async def list_connected_channels(
        self,
        tenant_id: str,
    ) -> dict[ChannelType, str]:
        """Return a mapping of connected ChannelType -> external chat/handle summary."""
        return {}

    async def find_tenants_by_external_id(self, query: str) -> set[str]:
        """Return tenant IDs matching a Telegram ID, Slack ID, or phone number."""
        del query
        return set()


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


def _external_id_matches(candidate: str | None, *, raw_query: str, digits_query: str) -> bool:
    if not candidate:
        return False
    low_candidate = candidate.strip().lower()
    if low_candidate == raw_query or raw_query in low_candidate:
        return True
    if len(digits_query) >= 7:
        cand_digits = re.sub(r"\D+", "", low_candidate)
        if cand_digits and (cand_digits == digits_query or cand_digits.endswith(digits_query)):
            return True
    return False


class RedisChannelIdentityStore(ChannelIdentityStore):
    """Redis-backed channel identity and Fernet-encrypted Slack installation store."""

    def __init__(self, redis_client: Redis, cipher: TokenCipher, *, key_prefix: str = "") -> None:
        self._redis = redis_client
        self._cipher = cipher
        self._prefix = key_prefix

    def _k(self, key: str) -> str:
        return f"{self._prefix}{key}"

    async def bind_channel_user(self, binding: TenantBinding) -> None:
        payload = binding.model_dump_json()
        exact_key = self._k(
            _binding_key(
                binding.channel,
                external_team_id=binding.external_team_id,
                external_chat_id=binding.external_chat_id,
                external_user_id=binding.external_user_id,
            )
        )
        chat_key = self._k(
            _chat_fallback_key(
                binding.channel,
                external_team_id=binding.external_team_id,
                external_chat_id=binding.external_chat_id,
            )
        )
        await self._redis.set(exact_key, payload)
        await self._redis.set(chat_key, payload)
        await self._redis.hset(
            self._k(f"channel:connected:{binding.tenant_id}"),
            binding.channel.value,
            binding.external_chat_id,
        )
        for ext_val in (
            binding.external_chat_id,
            binding.external_user_id,
            binding.external_team_id,
        ):
            if ext_val and ext_val.strip() and ext_val.strip() != "*":
                cleaned_ext = ext_val.strip().lower()
                await self._redis.sadd(self._k(f"channel:ext_idx:{cleaned_ext}"), binding.tenant_id)
                digits = re.sub(r"\D+", "", cleaned_ext)
                if len(digits) >= 7:
                    await self._redis.sadd(self._k(f"channel:ext_idx:{digits}"), binding.tenant_id)
        await self.set_preferred_chat(
            PreferredChat(
                tenant_id=binding.tenant_id,
                workspace_id=binding.workspace_id,
                channel=binding.channel,
                chat_id=binding.external_chat_id,
                external_team_id=binding.external_team_id,
            )
        )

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
        key = self._k(
            _team_user_key(
                channel,
                external_team_id=external_team_id,
                external_user_id=external_user_id,
            )
        )
        await self._redis.set(key, binding.model_dump_json())
        await self._redis.hset(
            self._k(f"channel:connected:{tenant_id}"),
            channel.value,
            external_team_id,
        )
        for ext_val in (external_team_id, external_user_id):
            if ext_val and ext_val.strip():
                await self._redis.sadd(
                    self._k(f"channel:ext_idx:{ext_val.strip().lower()}"), tenant_id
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
            exact_key = self._k(
                _binding_key(
                    channel,
                    external_team_id=external_team_id,
                    external_chat_id=external_chat_id,
                    external_user_id=external_user_id,
                )
            )
            raw = await self._redis.get(exact_key)
            if raw:
                return TenantBinding.model_validate_json(raw)

            if external_team_id:
                team_user_key = self._k(
                    _team_user_key(
                        channel,
                        external_team_id=external_team_id,
                        external_user_id=external_user_id,
                    )
                )
                raw = await self._redis.get(team_user_key)
                if raw:
                    binding = TenantBinding.model_validate_json(raw)
                    resolved = binding.model_copy(update={"external_chat_id": external_chat_id})
                    await self.set_preferred_chat(
                        PreferredChat(
                            tenant_id=resolved.tenant_id,
                            workspace_id=resolved.workspace_id,
                            channel=resolved.channel,
                            chat_id=external_chat_id,
                            external_team_id=resolved.external_team_id,
                        )
                    )
                    return resolved

            # Never fall back to user-agnostic chat bindings when external_user_id is known.
            return None

        chat_key = self._k(
            _chat_fallback_key(
                channel,
                external_team_id=external_team_id,
                external_chat_id=external_chat_id,
            )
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
        await self._redis.set(self._k(f"slack:install:{team_id}"), install.model_dump_json())
        if team_id and team_id.strip():
            await self._redis.sadd(self._k(f"channel:ext_idx:{team_id.strip().lower()}"), tenant_id)
            await self._redis.hsetnx(
                self._k(f"channel:connected:{tenant_id}"),
                ChannelType.SLACK.value,
                team_id,
            )
        return install

    async def get_slack_bot_token(self, team_id: str) -> str | None:
        raw = await self._redis.get(self._k(f"slack:install:{team_id}"))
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
        await self._redis.set(self._k(f"oauth:state:{state}"), payload, ex=ttl_seconds)
        return state

    async def consume_oauth_state(self, state: str) -> tuple[str, str | None] | None:
        key = self._k(f"oauth:state:{state}")
        raw = await self._redis.getdel(key)
        if not raw:
            return None
        data: dict[str, Any] = json.loads(raw)
        tenant_id = str(data["tenant_id"])
        workspace_id = data.get("workspace_id")
        return tenant_id, (str(workspace_id) if workspace_id is not None else None)

    async def set_preferred_chat(self, preferred: PreferredChat) -> None:
        payload = preferred.model_dump_json()
        await self._redis.set(self._k(f"channel:preferred:{preferred.tenant_id}"), payload)
        if preferred.workspace_id:
            await self._redis.set(
                self._k(f"channel:preferred:{preferred.tenant_id}:{preferred.workspace_id}"),
                payload,
            )

    async def get_preferred_chat(
        self,
        tenant_id: str,
        *,
        workspace_id: str | None = None,
    ) -> PreferredChat | None:
        if workspace_id:
            raw_ws = await self._redis.get(self._k(f"channel:preferred:{tenant_id}:{workspace_id}"))
            if raw_ws:
                return PreferredChat.model_validate_json(raw_ws)
        raw = await self._redis.get(self._k(f"channel:preferred:{tenant_id}"))
        if not raw:
            return None
        return PreferredChat.model_validate_json(raw)

    async def create_verify_code(
        self,
        channel: ChannelType,
        *,
        tenant_id: str,
        workspace_id: str | None = None,
        code: str,
        ttl_seconds: int = 900,
    ) -> str:
        normalized = code.strip().upper()
        payload = json.dumps({"tenant_id": tenant_id, "workspace_id": workspace_id})
        await self._redis.set(
            self._k(f"channel:verify:{channel.value}:{normalized}"),
            payload,
            ex=ttl_seconds,
        )
        return normalized

    async def consume_verify_code(
        self,
        channel: ChannelType,
        code: str,
    ) -> tuple[str, str | None] | None:
        normalized = code.strip().upper()
        if not normalized:
            return None
        raw = await self._redis.getdel(self._k(f"channel:verify:{channel.value}:{normalized}"))
        if not raw:
            return None
        data: dict[str, Any] = json.loads(raw)
        tenant_id = str(data["tenant_id"])
        workspace_id = data.get("workspace_id")
        return tenant_id, (str(workspace_id) if workspace_id is not None else None)

    async def list_connected_channels(self, tenant_id: str) -> dict[ChannelType, str]:
        raw_map = await self._redis.hgetall(self._k(f"channel:connected:{tenant_id}"))
        connected: dict[ChannelType, str] = {}
        for k, v in raw_map.items():
            key_str = k.decode("utf-8") if isinstance(k, bytes) else str(k)
            val_str = v.decode("utf-8") if isinstance(v, bytes) else str(v)
            try:
                connected[ChannelType(key_str)] = val_str
            except ValueError:
                continue
        return connected

    async def find_tenants_by_external_id(self, query: str) -> set[str]:
        """Resolve tenant_ids matching a Telegram ID, Slack ID, or phone number."""
        raw_query = query.strip().lower()
        if not raw_query:
            return set()
        digits_query = re.sub(r"\D+", "", raw_query)
        matched: set[str] = set()

        for lookup_key in {raw_query, digits_query}:
            if not lookup_key:
                continue
            members = await self._redis.smembers(self._k(f"channel:ext_idx:{lookup_key}"))
            for item in members:
                matched.add(item.decode("utf-8") if isinstance(item, bytes) else str(item))

        # Also scan channel:connected:* and channel:bind:* for pre-indexed or partial matches.
        connected_prefix = self._k("channel:connected:")
        async for raw_key in self._redis.scan_iter(match=f"{connected_prefix}*", count=200):
            key_str = raw_key.decode("utf-8") if isinstance(raw_key, bytes) else str(raw_key)
            tenant_id = key_str.removeprefix(connected_prefix)
            raw_map = await self._redis.hgetall(key_str)
            for val in raw_map.values():
                val_str = val.decode("utf-8") if isinstance(val, bytes) else str(val)
                if _external_id_matches(val_str, raw_query=raw_query, digits_query=digits_query):
                    matched.add(tenant_id)
                    break

        for pattern in (self._k("channel:bind:*"), self._k("channel:team_user:*")):
            async for raw_key in self._redis.scan_iter(match=pattern, count=200):
                raw_val = await self._redis.get(raw_key)
                if not raw_val:
                    continue
                try:
                    binding = TenantBinding.model_validate_json(raw_val)
                except Exception:
                    continue
                if any(
                    _external_id_matches(cand, raw_query=raw_query, digits_query=digits_query)
                    for cand in (
                        binding.external_chat_id,
                        binding.external_user_id,
                        binding.external_team_id,
                    )
                ):
                    matched.add(binding.tenant_id)

        return matched


class InMemoryChannelIdentityStore(ChannelIdentityStore):
    """In-memory identity store for isolated unit tests (still encrypts Slack tokens)."""

    def __init__(self, cipher: TokenCipher) -> None:
        self._cipher = cipher
        self._bindings: dict[str, TenantBinding] = {}
        self._slack_installs: dict[str, SlackWorkspaceInstall] = {}
        self._oauth_states: dict[str, tuple[str, str | None]] = {}
        self._preferred_chats: dict[tuple[str, str | None], PreferredChat] = {}
        self._verify_codes: dict[tuple[ChannelType, str], tuple[str, str | None]] = {}
        self._connected_channels: dict[str, dict[ChannelType, str]] = {}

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
        self._connected_channels.setdefault(binding.tenant_id, {})[binding.channel] = (
            binding.external_chat_id
        )
        await self.set_preferred_chat(
            PreferredChat(
                tenant_id=binding.tenant_id,
                workspace_id=binding.workspace_id,
                channel=binding.channel,
                chat_id=binding.external_chat_id,
                external_team_id=binding.external_team_id,
            )
        )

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
        self._connected_channels.setdefault(tenant_id, {})[channel] = external_team_id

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
        if team_id and team_id.strip():
            self._connected_channels.setdefault(tenant_id, {}).setdefault(
                ChannelType.SLACK, team_id
            )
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

    async def set_preferred_chat(self, preferred: PreferredChat) -> None:
        self._preferred_chats[(preferred.tenant_id, None)] = preferred
        if preferred.workspace_id:
            self._preferred_chats[(preferred.tenant_id, preferred.workspace_id)] = preferred

    async def get_preferred_chat(
        self,
        tenant_id: str,
        *,
        workspace_id: str | None = None,
    ) -> PreferredChat | None:
        if workspace_id:
            ws_pref = self._preferred_chats.get((tenant_id, workspace_id))
            if ws_pref is not None:
                return ws_pref
        return self._preferred_chats.get((tenant_id, None))

    async def create_verify_code(
        self,
        channel: ChannelType,
        *,
        tenant_id: str,
        workspace_id: str | None = None,
        code: str,
        ttl_seconds: int = 900,
    ) -> str:
        del ttl_seconds
        normalized = code.strip().upper()
        self._verify_codes[(channel, normalized)] = (tenant_id, workspace_id)
        return normalized

    async def consume_verify_code(
        self,
        channel: ChannelType,
        code: str,
    ) -> tuple[str, str | None] | None:
        normalized = code.strip().upper()
        return self._verify_codes.pop((channel, normalized), None)

    async def list_connected_channels(self, tenant_id: str) -> dict[ChannelType, str]:
        return dict(self._connected_channels.get(tenant_id, {}))

    async def find_tenants_by_external_id(self, query: str) -> set[str]:
        raw_query = query.strip().lower()
        if not raw_query:
            return set()
        digits_query = re.sub(r"\D+", "", raw_query)
        matched: set[str] = set()
        for binding in self._bindings.values():
            if any(
                _external_id_matches(cand, raw_query=raw_query, digits_query=digits_query)
                for cand in (
                    binding.external_chat_id,
                    binding.external_user_id,
                    binding.external_team_id,
                )
            ):
                matched.add(binding.tenant_id)
        for tenant_id, channels in self._connected_channels.items():
            if any(
                _external_id_matches(val, raw_query=raw_query, digits_query=digits_query)
                for val in channels.values()
            ):
                matched.add(tenant_id)
        return matched
