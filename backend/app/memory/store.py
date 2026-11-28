"""LangGraph AsyncPostgresSaver & AsyncPostgresStore lifecycle and tenant-scoped 3-layer memory."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any
from urllib.parse import urlparse, urlunparse

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.store.base import BaseStore
from langgraph.store.postgres.aio import AsyncPostgresStore
from langgraph.store.postgres.base import PostgresIndexConfig

from app.core.config import Settings
from app.domain.crawler import InvalidSourceURLError, normalize_source_url
from app.domain.memory import ProofCardSchema, UserProfileSchema

_PROFILE_KEY = "canonical"


def to_psycopg_dsn(database_url: str) -> str:
    """Convert SQLAlchemy async URLs (e.g. postgresql+psycopg://) to raw psycopg DSNs."""
    parsed = urlparse(database_url)
    if parsed.scheme.startswith("postgresql+"):
        parsed = parsed._replace(scheme="postgresql")
    return urlunparse(parsed)


def profile_namespace(user_id: str, workspace_id: str) -> tuple[str, ...]:
    """Return Layer 1 canonical profile namespace scoped to user_id and workspace_id."""
    return ("users", user_id, "workspaces", workspace_id, "profile")


def proof_points_namespace(user_id: str) -> tuple[str, ...]:
    """Return Layer 2 Proof Card namespace scoped strictly to user_id."""
    return ("users", user_id, "proof_points")


class TenantMemoryStore:
    """Tenant-isolated Layer 1 (Profile) & Layer 2 (Proof Cards) over LangGraph BaseStore."""

    def __init__(self, store: BaseStore) -> None:
        self._store = store

    async def get_profile(self, *, user_id: str, workspace_id: str) -> UserProfileSchema:
        """Retrieve the canonical Layer 1 profile, returning defaults if uninitialized."""
        item = await self._store.aget(profile_namespace(user_id, workspace_id), _PROFILE_KEY)
        if item is None:
            return UserProfileSchema()
        return UserProfileSchema.model_validate(item.value)

    async def save_profile(
        self,
        *,
        user_id: str,
        workspace_id: str,
        profile: UserProfileSchema,
    ) -> UserProfileSchema:
        """Overwrite the canonical Layer 1 profile in-place (zero contradiction drift)."""
        await self._store.aput(
            profile_namespace(user_id, workspace_id),
            _PROFILE_KEY,
            profile.model_dump(mode="json"),
        )
        return profile

    async def upsert_proof_card(
        self,
        *,
        user_id: str,
        card: ProofCardSchema,
    ) -> ProofCardSchema:
        """Upsert an atomic Layer 2 Proof Card keyed by proof_id to prevent duplicates."""
        await self._store.aput(
            proof_points_namespace(user_id),
            card.proof_id,
            card.model_dump(mode="json"),
        )
        return card

    async def list_proof_cards(
        self,
        *,
        user_id: str,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ProofCardSchema]:
        """List Proof Cards strictly within the user's namespace."""
        items = await self._store.asearch(
            proof_points_namespace(user_id),
            limit=limit,
            offset=offset,
        )
        return [ProofCardSchema.model_validate(item.value) for item in items]

    async def list_all_proof_cards(
        self,
        *,
        user_id: str,
        page_size: int = 200,
    ) -> list[ProofCardSchema]:
        """Paginate through every Layer 2 Proof Card within the user's namespace."""
        resolved_page_size = max(1, page_size)
        cards: list[ProofCardSchema] = []
        offset = 0
        while True:
            batch = await self.list_proof_cards(
                user_id=user_id,
                limit=resolved_page_size,
                offset=offset,
            )
            cards.extend(batch)
            if len(batch) < resolved_page_size:
                break
            offset += len(batch)
        return cards

    async def search_proof_cards(
        self,
        *,
        user_id: str,
        query: str,
        limit: int = 5,
    ) -> list[ProofCardSchema]:
        """Search Proof Cards scoped to user_id (semantic when vector index is configured)."""
        items = await self._store.asearch(
            proof_points_namespace(user_id),
            query=query,
            limit=limit,
        )
        return [ProofCardSchema.model_validate(item.value) for item in items]

    async def delete_proof_card(self, *, user_id: str, proof_id: str) -> bool:
        """Remove a specific Proof Card from the user's Layer 2 knowledge base."""
        ns = proof_points_namespace(user_id)
        existing = await self._store.aget(ns, proof_id)
        if existing is None:
            return False
        await self._store.adelete(ns, proof_id)
        return True

    @staticmethod
    def _safe_normalize_url(url: str) -> str:
        try:
            return normalize_source_url(url)
        except InvalidSourceURLError:
            return url.strip().lower().rstrip("/")

    async def replace_proof_cards_for_source(
        self,
        *,
        user_id: str,
        source_urls: set[str],
        cards: list[ProofCardSchema],
        prune_if_empty: bool = False,
    ) -> tuple[list[ProofCardSchema], int]:
        """Upsert new Proof Cards and prune stale cards for the same crawled source_urls."""
        deduped_cards: list[ProofCardSchema] = []
        seen_ids: set[str] = set()
        for card in cards:
            if card.proof_id in seen_ids:
                continue
            seen_ids.add(card.proof_id)
            deduped_cards.append(card)

        existing_cards = await self.list_all_proof_cards(user_id=user_id)

        for card in deduped_cards:
            await self.upsert_proof_card(user_id=user_id, card=card)

        if not deduped_cards and not prune_if_empty:
            return [], 0

        normalized_targets = {self._safe_normalize_url(u) for u in source_urls if u and u.strip()}
        for card in deduped_cards:
            normalized_targets.add(self._safe_normalize_url(card.source_url))

        pruned = 0
        ns = proof_points_namespace(user_id)
        for existing in existing_cards:
            if existing.proof_id in seen_ids:
                continue
            if self._safe_normalize_url(existing.source_url) in normalized_targets:
                await self._store.adelete(ns, existing.proof_id)
                pruned += 1

        return deduped_cards, pruned


class LangGraphPersistenceManager:
    """Manages AsyncPostgresSaver (checkpoints) & AsyncPostgresStore (memory) lifecycles."""

    def __init__(
        self,
        conn_string: str,
        *,
        index_config: PostgresIndexConfig | None = None,
    ) -> None:
        self._conn_string = to_psycopg_dsn(conn_string)
        self._index_config = index_config
        self._stack: AsyncExitStack | None = None
        self.checkpointer: AsyncPostgresSaver | None = None
        self.store: AsyncPostgresStore | None = None

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        index_config: PostgresIndexConfig | None = None,
    ) -> LangGraphPersistenceManager:
        """Construct persistence manager from application Settings."""
        return cls(settings.database_url, index_config=index_config)

    async def open(self, *, setup_tables: bool = True) -> None:
        """Open connection pools and optionally create LangGraph checkpoint/store tables."""
        if self._stack is not None:
            return

        stack = AsyncExitStack()
        try:
            checkpointer = await stack.enter_async_context(
                AsyncPostgresSaver.from_conn_string(self._conn_string)
            )
            store = await stack.enter_async_context(
                AsyncPostgresStore.from_conn_string(
                    self._conn_string,
                    index=self._index_config,
                )
            )
            if setup_tables:
                await checkpointer.setup()
                await store.setup()
        except Exception:
            await stack.aclose()
            raise

        self._stack = stack
        self.checkpointer = checkpointer
        self.store = store

    async def close(self) -> None:
        """Close underlying LangGraph PostgreSQL pools."""
        if self._stack is not None:
            await self._stack.aclose()
            self._stack = None
            self.checkpointer = None
            self.store = None

    @asynccontextmanager
    async def session(self, *, setup_tables: bool = True) -> AsyncIterator[dict[str, Any]]:
        """Context-managed open/close helper returning checkpointer and store handles."""
        await self.open(setup_tables=setup_tables)
        try:
            yield {"checkpointer": self.checkpointer, "store": self.store}
        finally:
            await self.close()
