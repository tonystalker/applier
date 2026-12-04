"""Layer 1 canonical profile & Rules-That-Replace persistence + LangMem Profile Pattern."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import urlparse

import langmem
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AnyMessage
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.context import TenantRuntimeContext
from app.db.repositories import UserRuleRepository, WorkspaceRepository
from app.domain.agent import (
    OnboardingAssessment,
    ProfilePatch,
    RuleUpdateEcho,
    assess_onboarding_completeness,
    format_overwrite_confirmation,
)
from app.domain.enums import RuleCategory, WorkspaceMode
from app.domain.memory import UserProfileSchema
from app.memory.store import TenantMemoryStore

_LANGMEM_PROFILE_INSTRUCTIONS = (
    "Maintain a single canonical UserProfileSchema for this user workspace. "
    "Update fields and writing_rules slots in-place when the user states or changes "
    "preferences, roles, links, exclusions, daily_cap, timezone, or sign_off. "
    "Never invent values not stated by the user, and overwrite conflicting old values cleanly."
)


class AsyncSessionProvider:
    """Provides scoped AsyncSession instances from either a factory or an injected session."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        session: AsyncSession | None = None,
    ) -> None:
        if session_factory is None and session is None:
            raise ValueError("Provide either session_factory or session to AsyncSessionProvider.")
        self._factory = session_factory
        self._session = session

    @asynccontextmanager
    async def acquire(self) -> AsyncIterator[AsyncSession]:
        """Yield an AsyncSession, flushing/committing on success and rolling back on error."""
        if self._session is not None:
            yield self._session
            await self._session.flush()
            return

        assert self._factory is not None
        async with self._factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise


def _format_list_preview(items: list[str]) -> str | None:
    if not items:
        return None
    return ", ".join(items)


def _derive_link_slot_key(url: str, existing_links: dict[str, Any]) -> str:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower().removeprefix("www.")
    if host == "github.com":
        base = "github"
    elif host == "linkedin.com" or host.endswith(".linkedin.com"):
        base = "linkedin"
    else:
        base = "website"

    # Reuse the key if the same URL is already registered.
    normalized_target = url.strip().rstrip("/")
    for key, existing_val in existing_links.items():
        if str(existing_val).strip().rstrip("/") == normalized_target:
            return key

    if base not in existing_links:
        return base

    idx = 2
    while f"{base}_{idx}" in existing_links:
        idx += 1
    return f"{base}_{idx}"


class ProfilePersistenceService:
    """Synchronizes Layer 1 TenantMemoryStore profiles, SQL user_rules, and Workspace rows."""

    def __init__(
        self,
        *,
        memory_store: TenantMemoryStore,
        session_provider: AsyncSessionProvider,
        allowed_workspace_mode: WorkspaceMode | None = None,
    ) -> None:
        self._memory = memory_store
        self._sessions = session_provider
        self._allowed_workspace_mode = allowed_workspace_mode

    async def load_state(
        self,
        ctx: TenantRuntimeContext,
    ) -> tuple[UserProfileSchema, dict[RuleCategory, str], int]:
        """Load tenant-isolated Layer 1 profile, SQL user_rules, and Layer 2 card count."""
        async with self._sessions.acquire() as session:
            ws_repo = WorkspaceRepository(session)
            rule_repo = UserRuleRepository(session)
            workspace = await ws_repo.get_workspace(ctx.user_id, ctx.workspace_id)
            sql_rules = await rule_repo.get_rules(
                user_id=ctx.user_id,
                workspace_id=ctx.workspace_id,
            )

        profile = await self._memory.get_profile(
            user_id=str(ctx.user_id),
            workspace_id=str(ctx.workspace_id),
        )
        merged_rules = dict(profile.writing_rules)
        merged_rules.update(sql_rules)

        sign_off = sql_rules.get(RuleCategory.SIGN_OFF) or profile.sign_off
        resolved_mode = WorkspaceMode(workspace.mode)
        hydrated = profile.model_copy(
            update={
                "workspace_mode": resolved_mode,
                "timezone": workspace.timezone or profile.timezone,
                "daily_cap": workspace.daily_cap,
                "writing_rules": merged_rules,
                "sign_off": sign_off,
            }
        )

        cards = await self._memory.list_all_proof_cards(user_id=str(ctx.user_id))
        return hydrated, sql_rules, len(cards)

    async def apply_patch(
        self,
        ctx: TenantRuntimeContext,
        patch: ProfilePatch,
    ) -> tuple[UserProfileSchema, list[RuleUpdateEcho], OnboardingAssessment]:
        """Apply overwrite-in-place updates across Layer 1 store, user_rules, and workspace."""
        async with self._sessions.acquire() as session:
            ws_repo = WorkspaceRepository(session)
            rule_repo = UserRuleRepository(session)
            workspace = await ws_repo.get_workspace(ctx.user_id, ctx.workspace_id)
            sql_rules = await rule_repo.get_rules(
                user_id=ctx.user_id,
                workspace_id=ctx.workspace_id,
            )

            current = await self._memory.get_profile(
                user_id=str(ctx.user_id),
                workspace_id=str(ctx.workspace_id),
            )
            merged_rules = dict(current.writing_rules)
            merged_rules.update(sql_rules)
            current = current.model_copy(
                update={
                    "workspace_mode": WorkspaceMode(workspace.mode),
                    "timezone": workspace.timezone or current.timezone,
                    "daily_cap": workspace.daily_cap,
                    "writing_rules": merged_rules,
                    "sign_off": sql_rules.get(RuleCategory.SIGN_OFF) or current.sign_off,
                }
            )

            updates: dict[str, Any] = {}
            new_rules = dict(current.writing_rules)
            echoes: list[RuleUpdateEcho] = []

            # 1. Explicit field clears
            for field_name in patch.clear_fields:
                prev_raw = getattr(current, field_name)
                if isinstance(prev_raw, list):
                    prev_str = _format_list_preview(prev_raw)
                    updates[field_name] = []
                elif isinstance(prev_raw, dict):
                    prev_str = ", ".join(f"{k}={v}" for k, v in prev_raw.items()) or None
                    updates[field_name] = {}
                else:
                    prev_str = str(prev_raw) if prev_raw is not None else None
                    updates[field_name] = None

                if prev_str:
                    echoes.append(
                        format_overwrite_confirmation(
                            field_name,
                            previous_value=prev_str,
                            new_value=None,
                            deleted=True,
                        )
                    )
                if field_name == "sign_off" and RuleCategory.SIGN_OFF in new_rules:
                    await rule_repo.delete_rule(
                        user_id=ctx.user_id,
                        workspace_id=ctx.workspace_id,
                        category=RuleCategory.SIGN_OFF,
                    )
                    new_rules.pop(RuleCategory.SIGN_OFF, None)

            # 2. Scalar string fields
            for scalar_field in (
                "full_name",
                "headline",
                "resume_summary",
                "value_proposition",
                "timezone",
                "active_email_type_slug",
            ):
                new_val = getattr(patch, scalar_field)
                if new_val is not None:
                    cleaned = new_val.strip()
                    prev_val = (
                        updates[scalar_field]
                        if scalar_field in updates
                        else getattr(current, scalar_field)
                    )
                    if cleaned and cleaned != prev_val:
                        updates[scalar_field] = cleaned
                        echoes.append(
                            format_overwrite_confirmation(
                                scalar_field,
                                previous_value=prev_val,
                                new_value=cleaned,
                            )
                        )

            # 2b. Years of experience & seniority level
            if patch.years_of_experience is not None:
                prev_years = updates.get("years_of_experience", current.years_of_experience)
                if patch.years_of_experience != prev_years:
                    updates["years_of_experience"] = patch.years_of_experience
                    echoes.append(
                        format_overwrite_confirmation(
                            "years_of_experience",
                            previous_value=str(prev_years) if prev_years is not None else None,
                            new_value=str(patch.years_of_experience),
                        )
                    )

            if patch.seniority_level is not None:
                prev_sen = updates.get("seniority_level", current.seniority_level)
                if patch.seniority_level != prev_sen:
                    updates["seniority_level"] = patch.seniority_level
                    echoes.append(
                        format_overwrite_confirmation(
                            "seniority_level",
                            previous_value=prev_sen.value if prev_sen is not None else None,
                            new_value=patch.seniority_level.value,
                        )
                    )

            # 3. Workspace mode & boolean settings
            new_mode: WorkspaceMode | None = None
            if patch.workspace_mode is not None and patch.workspace_mode != current.workspace_mode:
                if (
                    self._allowed_workspace_mode is not None
                    and patch.workspace_mode != self._allowed_workspace_mode
                ):
                    raise ValueError(
                        f"Workspace mode {patch.workspace_mode.value} is not enabled "
                        "on this service."
                    )
                new_mode = patch.workspace_mode
                updates["workspace_mode"] = new_mode
                echoes.append(
                    format_overwrite_confirmation(
                        "workspace_mode",
                        previous_value=current.workspace_mode.value,
                        new_value=new_mode.value,
                    )
                )

            if (
                patch.followup_auto_send is not None
                and patch.followup_auto_send != current.followup_auto_send
            ):
                updates["followup_auto_send"] = patch.followup_auto_send
                echoes.append(
                    format_overwrite_confirmation(
                        "followup_auto_send",
                        previous_value=str(current.followup_auto_send).lower(),
                        new_value=str(patch.followup_auto_send).lower(),
                    )
                )

            # 4. List fields (overwrite-in-place)
            for list_field in (
                "target_roles",
                "preferred_locations",
                "excluded_companies",
                "excluded_industries",
            ):
                new_list = getattr(patch, list_field)
                if new_list is not None:
                    cleaned_list = [item.strip() for item in new_list if item and item.strip()]
                    prev_list = getattr(current, list_field)
                    if cleaned_list != prev_list:
                        updates[list_field] = cleaned_list
                        echoes.append(
                            format_overwrite_confirmation(
                                list_field,
                                previous_value=_format_list_preview(prev_list),
                                new_value=_format_list_preview(cleaned_list) or "(empty)",
                            )
                        )

            # 5. Active links (slot-keyed upsert + selective deletion)
            if patch.active_links is not None or patch.delete_active_links:
                updated_links: dict[str, Any] = dict(
                    updates.get("active_links", current.active_links)
                )
                for del_key in patch.delete_active_links:
                    slot_key = del_key.strip().lower()
                    if slot_key in updated_links:
                        removed_url = str(updated_links.pop(slot_key))
                        echoes.append(
                            format_overwrite_confirmation(
                                f"active_links.{slot_key}",
                                previous_value=removed_url,
                                new_value=None,
                                deleted=True,
                            )
                        )
                if patch.active_links is not None:
                    for raw_key, raw_url in patch.active_links.items():
                        slot_key = raw_key.strip().lower()
                        url_val = raw_url.strip()
                        if not slot_key or not url_val:
                            continue
                        prev_url: str | None = (
                            str(updated_links[slot_key]) if slot_key in updated_links else None
                        )
                        if prev_url != url_val:
                            updated_links[slot_key] = url_val
                            echoes.append(
                                format_overwrite_confirmation(
                                    f"active_links.{slot_key}",
                                    previous_value=prev_url,
                                    new_value=url_val,
                                )
                            )
                updates["active_links"] = updated_links

            # 6. Rule deletions
            for category in patch.delete_rule_categories:
                prev_rule = new_rules.get(category)
                deleted = await rule_repo.delete_rule(
                    user_id=ctx.user_id,
                    workspace_id=ctx.workspace_id,
                    category=category,
                )
                if category in new_rules or deleted:
                    new_rules.pop(category, None)
                    echoes.append(
                        format_overwrite_confirmation(
                            f"{category.value} rule",
                            previous_value=prev_rule,
                            new_value=None,
                            deleted=True,
                        )
                    )
                    if category == RuleCategory.SIGN_OFF:
                        updates["sign_off"] = None

            # 7. Sign-off and daily_cap bidirectional sync with user_rules
            incoming_rules = dict(patch.writing_rules)
            raw_rule_sign_off = incoming_rules.pop(RuleCategory.SIGN_OFF, None)
            resolved_sign_off: str | None = (
                patch.sign_off.strip() if patch.sign_off and patch.sign_off.strip() else None
            )
            if resolved_sign_off is None and raw_rule_sign_off is not None:
                cleaned_rule_sign_off = raw_rule_sign_off.strip()
                resolved_sign_off = cleaned_rule_sign_off or None

            if resolved_sign_off:
                prev_sign = (
                    updates["sign_off"]
                    if "sign_off" in updates
                    else (current.sign_off or new_rules.get(RuleCategory.SIGN_OFF))
                )
                if resolved_sign_off != prev_sign:
                    updates["sign_off"] = resolved_sign_off
                    new_rules[RuleCategory.SIGN_OFF] = resolved_sign_off
                    await rule_repo.upsert_rule(
                        user_id=ctx.user_id,
                        workspace_id=ctx.workspace_id,
                        category=RuleCategory.SIGN_OFF,
                        rule_value=resolved_sign_off,
                    )
                    echoes.append(
                        format_overwrite_confirmation(
                            "sign_off",
                            previous_value=prev_sign,
                            new_value=resolved_sign_off,
                        )
                    )

            raw_rule_daily_cap = incoming_rules.pop(RuleCategory.DAILY_CAP, None)
            resolved_daily_cap = patch.daily_cap
            if resolved_daily_cap is None and raw_rule_daily_cap is not None:
                raw_cap = raw_rule_daily_cap.strip()
                if not raw_cap.isdigit() or not (1 <= int(raw_cap) <= 30):
                    raise ValueError("daily_cap rule must be an integer between 1 and 30")
                resolved_daily_cap = int(raw_cap)

            if resolved_daily_cap is not None and resolved_daily_cap != current.daily_cap:
                prev_cap = str(current.daily_cap)
                updates["daily_cap"] = resolved_daily_cap
                new_rules[RuleCategory.DAILY_CAP] = str(resolved_daily_cap)
                await rule_repo.upsert_rule(
                    user_id=ctx.user_id,
                    workspace_id=ctx.workspace_id,
                    category=RuleCategory.DAILY_CAP,
                    rule_value=str(resolved_daily_cap),
                )
                echoes.append(
                    format_overwrite_confirmation(
                        "daily_cap",
                        previous_value=prev_cap,
                        new_value=str(resolved_daily_cap),
                    )
                )

            # 8. Remaining writing_rules slot upserts ('Rules That Replace')
            for category, raw_rule in incoming_rules.items():
                cleaned_rule = raw_rule.strip()
                if not cleaned_rule:
                    continue
                prev_rule = new_rules.get(category)
                if prev_rule != cleaned_rule:
                    await rule_repo.upsert_rule(
                        user_id=ctx.user_id,
                        workspace_id=ctx.workspace_id,
                        category=category,
                        rule_value=cleaned_rule,
                    )
                    new_rules[category] = cleaned_rule
                    echoes.append(
                        format_overwrite_confirmation(
                            f"{category.value} rule",
                            previous_value=prev_rule,
                            new_value=cleaned_rule,
                        )
                    )

            updates["writing_rules"] = new_rules
            updated_profile = current.model_copy(update=updates)

            # Sync workspace relational metadata if changed
            new_tz = updates.get("timezone")
            if new_mode is not None or resolved_daily_cap is not None or new_tz is not None:
                await ws_repo.update_workspace_settings(
                    ctx.user_id,
                    ctx.workspace_id,
                    mode=new_mode,
                    daily_cap=resolved_daily_cap,
                    timezone=new_tz,
                )

            await self._memory.save_profile(
                user_id=str(ctx.user_id),
                workspace_id=str(ctx.workspace_id),
                profile=updated_profile,
            )

        cards = await self._memory.list_all_proof_cards(user_id=str(ctx.user_id))
        onboarding = assess_onboarding_completeness(
            updated_profile,
            proof_card_count=len(cards),
        )
        return updated_profile, echoes, onboarding

    async def register_active_link(
        self,
        ctx: TenantRuntimeContext,
        *,
        url: str,
    ) -> UserProfileSchema:
        """Record an ingested URL into Layer 1 active_links without duplicating existing URLs."""
        profile, _, _ = await self.load_state(ctx)
        slot_key = _derive_link_slot_key(url, profile.active_links)
        if str(profile.active_links.get(slot_key, "")).strip().rstrip("/") == url.strip().rstrip(
            "/"
        ):
            return profile
        updated, _, _ = await self.apply_patch(
            ctx,
            ProfilePatch(active_links={slot_key: url}),
        )
        return updated


class LangMemProfileSync:
    """LangMem Profile Pattern manager (`enable_inserts=False`, `enable_updates=True`)."""

    def __init__(
        self,
        model: BaseChatModel,
        *,
        instructions: str = _LANGMEM_PROFILE_INSTRUCTIONS,
    ) -> None:
        self._manager = langmem.create_memory_manager(
            model,
            schemas=[UserProfileSchema],
            instructions=instructions,
            enable_inserts=False,
            enable_updates=True,
            enable_deletes=False,
        )

    @property
    def enable_inserts(self) -> bool:
        return bool(self._manager.enable_inserts)

    @property
    def enable_updates(self) -> bool:
        return bool(self._manager.enable_updates)

    async def extract_and_sync(
        self,
        *,
        ctx: TenantRuntimeContext,
        messages: Sequence[AnyMessage],
        persistence: ProfilePersistenceService,
    ) -> tuple[UserProfileSchema, list[RuleUpdateEcho], OnboardingAssessment]:
        """Run LangMem Profile Pattern extraction against canonical profile and persist diffs."""
        current, _, proof_count = await persistence.load_state(ctx)
        extracted = await self._manager.ainvoke(
            {
                "messages": list(messages),
                "existing": [("canonical", UserProfileSchema.__name__, current)],
            }
        )
        candidate: UserProfileSchema | None = None
        for item in extracted:
            if item.id == "canonical" and isinstance(item.content, UserProfileSchema):
                candidate = item.content
                break
        if candidate is None:
            return (
                current,
                [],
                assess_onboarding_completeness(current, proof_card_count=proof_count),
            )

        patch = self._diff_profiles(current, candidate)
        if not patch.model_fields_set:
            return (
                current,
                [],
                assess_onboarding_completeness(current, proof_card_count=proof_count),
            )
        return await persistence.apply_patch(ctx, patch)

    @staticmethod
    def _diff_profiles(
        current: UserProfileSchema,
        candidate: UserProfileSchema,
    ) -> ProfilePatch:
        patch_kwargs: dict[str, Any] = {}
        clear_fields: list[str] = []
        for scalar in (
            "full_name",
            "headline",
            "workspace_mode",
            "years_of_experience",
            "seniority_level",
            "resume_summary",
            "value_proposition",
            "sign_off",
            "daily_cap",
            "timezone",
            "active_email_type_slug",
            "followup_auto_send",
        ):
            new_val = getattr(candidate, scalar)
            prev_val = getattr(current, scalar)
            if new_val != prev_val:
                if new_val is not None:
                    patch_kwargs[scalar] = new_val
                elif scalar in {
                    "full_name",
                    "headline",
                    "years_of_experience",
                    "seniority_level",
                    "resume_summary",
                    "value_proposition",
                    "sign_off",
                }:
                    clear_fields.append(scalar)

        if clear_fields:
            patch_kwargs["clear_fields"] = clear_fields

        for list_field in (
            "target_roles",
            "preferred_locations",
            "excluded_companies",
            "excluded_industries",
        ):
            new_list = getattr(candidate, list_field)
            if new_list != getattr(current, list_field):
                patch_kwargs[list_field] = list(new_list)

        if candidate.active_links != current.active_links:
            changed_links = {
                k: str(v)
                for k, v in candidate.active_links.items()
                if str(current.active_links.get(k, "")) != str(v)
            }
            if changed_links:
                patch_kwargs["active_links"] = changed_links
            deleted_links = [k for k in current.active_links if k not in candidate.active_links]
            if deleted_links:
                patch_kwargs["delete_active_links"] = deleted_links

        changed_rules = {
            cat: val
            for cat, val in candidate.writing_rules.items()
            if current.writing_rules.get(cat) != val
        }
        if changed_rules:
            patch_kwargs["writing_rules"] = changed_rules

        deleted_rules = [cat for cat in current.writing_rules if cat not in candidate.writing_rules]
        if deleted_rules:
            patch_kwargs["delete_rule_categories"] = deleted_rules

        return ProfilePatch(**patch_kwargs)
