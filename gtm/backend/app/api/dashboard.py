"""Web App Trust Front-Door REST API (onboarding, playbooks, ledger, channels, billing)."""

from __future__ import annotations

import os
import re
import uuid
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from pydantic import BaseModel, ConfigDict, Field

from app.adapters.registry import AdapterRegistry
from app.adapters.slack import SlackAdapter
from app.agents.profile_manager import AsyncSessionProvider
from app.core.config import Settings, resolve_request_settings
from app.core.crypto import TokenCipher
from app.core.security import RequestContext
from app.db.repositories import (
    ApplicationLedgerRepository,
    EmailTypeRepository,
    OAuthCredentialRepository,
    SharedStartupRepository,
    TenantAccessError,
    UserRuleRepository,
    WorkspaceRepository,
)
from app.domain.agent import assess_onboarding_completeness
from app.domain.billing import (
    BillingProvider,
    get_product_plan_entitlement,
    get_product_plans,
)
from app.domain.channels import ChannelType
from app.domain.crawler import InvalidSourceURLError, normalize_source_url
from app.domain.discovery import infer_candidate_experience_from_text
from app.domain.drafting import (
    default_playbook_slug_for_mode,
    filter_playbooks_for_product,
    is_playbook_allowed_for_product,
)
from app.domain.email_dispatch import WarmupStatus, compute_warmup_status
from app.domain.enums import (
    OAuthProvider,
    PlanTier,
    ProductLine,
    RuleCategory,
    SeniorityLevel,
    WorkspaceMode,
)
from app.domain.memory import EmailTypeConfig, UserProfileSchema
from app.domain.saas import (
    ChannelOptionStatus,
    SendblueVerifyChallenge,
    generate_verification_code,
)
from app.memory.pipeline import LinkIngestionPipeline
from app.memory.store import TenantMemoryStore
from app.services.billing import BillingError, BillingService
from app.services.channel_identity import ChannelIdentityStore, PreferredChat
from app.services.gmail_oauth import GoogleOAuthError, GoogleOAuthService, GoogleOAuthStateStore
from app.services.pdf_parser import PDFExtractionError, PDFParserService
from app.services.resume_tailor import TailoredResumeService
from app.services.send_queue import JitteredSendQueueService
from app.services.web_auth import get_authenticated_context

router = APIRouter(prefix="/api/v1/dashboard", tags=["dashboard"])

_MAX_RESUME_BYTES = 10 * 1024 * 1024  # 10 MB


class WorkspaceUpdateRequest(BaseModel):
    """Payload updating workspace mode, daily cap, timezone, or warm-up setting."""

    model_config = ConfigDict(extra="forbid")

    mode: WorkspaceMode | None = None
    daily_cap: int | None = Field(default=None, ge=0, le=50)
    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    warmup_enabled: bool | None = None
    name: str | None = Field(default=None, min_length=1, max_length=120)


class ProfileUpdateRequest(BaseModel):
    """Payload updating Layer 1 canonical profile fields and overwrite-only rules."""

    model_config = ConfigDict(extra="forbid")

    full_name: str | None = None
    headline: str | None = None
    years_of_experience: float | None = Field(default=None, ge=0.0, le=60.0)
    seniority_level: SeniorityLevel | None = None
    target_roles: list[str] | None = None
    preferred_locations: list[str] | None = None
    excluded_companies: list[str] | None = None
    excluded_industries: list[str] | None = None
    value_proposition: str | None = None
    resume_summary: str | None = None
    sign_off: str | None = None
    active_email_type_slug: str | None = None
    followup_auto_send: bool | None = None
    writing_rules: dict[RuleCategory, str] | None = None


class LinkIngestRequest(BaseModel):
    """Payload adding and ingesting a user proof link (GitHub, portfolio, product, LinkedIn)."""

    model_config = ConfigDict(extra="forbid")

    url: str = Field(min_length=4, max_length=1000)
    label: str | None = Field(default=None, max_length=64)


class ChannelSelectRequest(BaseModel):
    """Payload selecting the user's preferred daily copilot channel."""

    model_config = ConfigDict(extra="forbid")

    channel: ChannelType


class CheckoutRequest(BaseModel):
    """Payload initiating an MoR checkout session."""

    model_config = ConfigDict(extra="forbid")

    plan_tier: PlanTier
    provider: BillingProvider | None = None
    country_code: str | None = Field(default=None, min_length=2, max_length=2)


def _get_app_settings(request: Request) -> Settings:
    return resolve_request_settings(request.app.state)


def _get_session_provider(request: Request) -> AsyncSessionProvider:
    provider: AsyncSessionProvider | None = getattr(request.app.state, "session_provider", None)
    if provider is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database session provider is not initialized.",
        )
    return provider


def _get_token_cipher(request: Request, settings: Settings) -> TokenCipher:
    cipher: TokenCipher | None = getattr(request.app.state, "token_cipher", None)
    return cipher or TokenCipher.from_settings(settings)


def _get_memory_store(request: Request) -> TenantMemoryStore | None:
    return getattr(request.app.state, "tenant_memory_store", None)


def _get_identity_store(request: Request) -> ChannelIdentityStore | None:
    return getattr(request.app.state, "identity_store", None)


def _get_billing_service(request: Request) -> BillingService | None:
    return getattr(request.app.state, "billing_service", None)


async def _load_or_init_profile(
    memory_store: TenantMemoryStore | None,
    *,
    user_id: str,
    workspace_id: str,
    user_name: str | None,
    mode: WorkspaceMode,
    daily_cap: int,
    timezone: str,
) -> UserProfileSchema:
    if memory_store is not None:
        profile = await memory_store.get_profile(user_id=user_id, workspace_id=workspace_id)
        if profile.workspace_mode != mode:
            updates: dict[str, Any] = {"workspace_mode": mode}
            if (
                mode == WorkspaceMode.PRODUCT_MARKETING
                and profile.active_email_type_slug == "founder_technical_pitch"
            ):
                updates["active_email_type_slug"] = default_playbook_slug_for_mode(mode)
            profile = profile.model_copy(update=updates)
        return profile
    return UserProfileSchema(
        full_name=user_name,
        workspace_mode=mode,
        daily_cap=max(1, min(daily_cap, 30)),
        timezone=timezone,
        active_email_type_slug=default_playbook_slug_for_mode(mode),
    )


async def _compute_workspace_warmup(
    request: Request,
    *,
    user_id: uuid.UUID,
    workspace_id: uuid.UUID,
    plan_tier: PlanTier,
    workspace_daily_cap: int,
    warmup_enabled: bool,
    warmup_started_at: Any,
    timezone_name: str,
    daily_cap_override: int | None = None,
    is_suspended: bool = False,
) -> WarmupStatus:
    send_queue: JitteredSendQueueService | None = getattr(
        request.app.state, "send_queue_service", None
    )
    if send_queue is not None:
        try:
            return await send_queue._limiter.get_status(
                user_id=user_id,
                workspace_id=workspace_id,
            )
        except Exception:
            pass
    return compute_warmup_status(
        plan_tier=plan_tier,
        workspace_daily_cap=workspace_daily_cap,
        warmup_enabled=warmup_enabled,
        warmup_started_at=warmup_started_at,
        timezone_name=timezone_name,
        daily_cap_override=daily_cap_override,
        is_suspended=is_suspended,
    )


@router.get("/overview")
async def get_dashboard_overview(
    request: Request,
    ctx: RequestContext = Depends(get_authenticated_context),
    session_provider: AsyncSessionProvider = Depends(_get_session_provider),
    settings: Settings = Depends(_get_app_settings),
) -> dict[str, Any]:
    """Return full onboarding, Gmail OAuth, warm-up, channel, and profile overview."""
    assert ctx.user_id is not None and ctx.workspace_id is not None
    user_uuid = uuid.UUID(ctx.user_id)
    ws_uuid = uuid.UUID(ctx.workspace_id)
    cipher = _get_token_cipher(request, settings)
    memory_store = _get_memory_store(request)
    identity_store = _get_identity_store(request)

    async with session_provider.acquire() as db_session:
        ws_repo = WorkspaceRepository(db_session)
        workspace, user = await ws_repo.get_workspace_with_user(user_uuid, ws_uuid)
        quota_override = await ws_repo.get_quota_override(user_uuid)
        if not user.is_active or (quota_override is not None and quota_override.is_suspended):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Account is deactivated or suspended.",
            )
        gmail_cred = await OAuthCredentialRepository(db_session, cipher).get_active_credential(
            user_id=user_uuid,
            provider=OAuthProvider.GOOGLE_GMAIL,
        )
        sql_rules = await UserRuleRepository(db_session).get_rules(
            user_id=user_uuid,
            workspace_id=ws_uuid,
        )
        ws_mode = WorkspaceMode(workspace.mode)
        plan_tier, _ = await ws_repo.resolve_effective_plan_tier(user_uuid)
        ws_daily_cap = workspace.daily_cap
        ws_tz = workspace.timezone
        ws_warmup_enabled = workspace.warmup_enabled
        ws_warmup_started_at = workspace.warmup_started_at
        ws_name = workspace.name
        user_email = user.email
        user_full_name = user.full_name
        daily_cap_override = (
            quota_override.daily_send_cap_override if quota_override is not None else None
        )
        is_suspended = bool(quota_override is not None and quota_override.is_suspended)

    profile = await _load_or_init_profile(
        memory_store,
        user_id=ctx.user_id,
        workspace_id=ctx.workspace_id,
        user_name=user_full_name,
        mode=ws_mode,
        daily_cap=ws_daily_cap,
        timezone=ws_tz,
    )
    if sql_rules:
        merged_rules = {**profile.writing_rules, **sql_rules}
        profile = profile.model_copy(
            update={
                "writing_rules": merged_rules,
                "sign_off": merged_rules.get(RuleCategory.SIGN_OFF, profile.sign_off),
            }
        )

    proof_cards = (
        await memory_store.list_all_proof_cards(user_id=ctx.user_id)
        if memory_store is not None
        else []
    )
    resume_meta = (
        await memory_store.get_resume_metadata(user_id=ctx.user_id, workspace_id=ctx.workspace_id)
        if memory_store is not None
        else None
    )
    onboarding = assess_onboarding_completeness(profile, proof_card_count=len(proof_cards))
    warmup = await _compute_workspace_warmup(
        request,
        user_id=user_uuid,
        workspace_id=ws_uuid,
        plan_tier=plan_tier,
        workspace_daily_cap=ws_daily_cap,
        warmup_enabled=ws_warmup_enabled,
        warmup_started_at=ws_warmup_started_at,
        timezone_name=ws_tz,
        daily_cap_override=daily_cap_override,
        is_suspended=is_suspended,
    )

    preferred = (
        await identity_store.get_preferred_chat(ctx.user_id, workspace_id=ctx.workspace_id)
        if identity_store is not None
        else None
    )
    connected_channels = (
        await identity_store.list_connected_channels(ctx.user_id)
        if identity_store is not None
        else {}
    )

    return {
        "user": {
            "id": ctx.user_id,
            "email": user_email,
            "full_name": user_full_name,
            "plan_tier": plan_tier.value,
        },
        "workspace": {
            "id": ctx.workspace_id,
            "name": ws_name,
            "mode": ws_mode.value,
            "timezone": ws_tz,
            "daily_cap": ws_daily_cap,
            "warmup_enabled": ws_warmup_enabled,
            "warmup_started_at": (
                ws_warmup_started_at.isoformat() if ws_warmup_started_at else None
            ),
        },
        "gmail": {
            "connected": gmail_cred is not None,
            "account_email": gmail_cred.account_email if gmail_cred else None,
            "scopes": gmail_cred.scopes if gmail_cred else [],
            "has_calendar_scope": (
                any("calendar" in s for s in gmail_cred.scopes) if gmail_cred else False
            ),
        },
        "warmup": warmup.model_dump(mode="json"),
        "profile": profile.model_dump(mode="json"),
        "proof_count": len(proof_cards),
        "resume": resume_meta.model_dump(mode="json") if resume_meta else None,
        "onboarding": onboarding.model_dump(mode="json"),
        "preferred_channel": preferred.channel.value if preferred else ChannelType.WEB.value,
        "connected_channels": {ch.value: handle for ch, handle in connected_channels.items()},
        "impersonation": {
            "active": bool(ctx.impersonated_by),
            "impersonated_by": ctx.impersonated_by,
            "mode": ctx.impersonation_mode,
        },
    }


@router.patch("/workspace")
async def update_workspace(
    body: WorkspaceUpdateRequest,
    request: Request,
    ctx: RequestContext = Depends(get_authenticated_context),
    session_provider: AsyncSessionProvider = Depends(_get_session_provider),
    settings: Settings = Depends(_get_app_settings),
) -> dict[str, Any]:
    """Switch workspace mode (when enabled) and update daily cap/timezone."""
    assert ctx.user_id is not None and ctx.workspace_id is not None
    if (
        settings.allowed_workspace_mode is not None
        and body.mode is not None
        and body.mode != settings.allowed_workspace_mode
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(f"Workspace mode {body.mode.value} is not enabled on {settings.app_name}."),
        )
    if body.timezone is not None:
        cleaned_tz = body.timezone.strip()
        try:
            ZoneInfo(cleaned_tz)
        except ZoneInfoNotFoundError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid IANA timezone: {cleaned_tz}",
            ) from exc
    user_uuid = uuid.UUID(ctx.user_id)
    ws_uuid = uuid.UUID(ctx.workspace_id)

    async with session_provider.acquire() as db_session:
        try:
            workspace = await WorkspaceRepository(db_session).update_workspace_settings(
                user_uuid,
                ws_uuid,
                mode=body.mode,
                daily_cap=body.daily_cap,
                timezone=body.timezone,
                warmup_enabled=body.warmup_enabled,
                name=body.name,
            )
        except TenantAccessError as exc:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc

        result_payload = {
            "id": str(workspace.id),
            "name": workspace.name,
            "mode": workspace.mode,
            "timezone": workspace.timezone,
            "daily_cap": workspace.daily_cap,
            "warmup_enabled": workspace.warmup_enabled,
        }

    memory_store = _get_memory_store(request)
    if memory_store is not None:
        profile = await memory_store.get_profile(user_id=ctx.user_id, workspace_id=ctx.workspace_id)
        patch: dict[str, Any] = {}
        if body.mode is not None:
            patch["workspace_mode"] = body.mode
        if body.daily_cap is not None and body.daily_cap >= 1:
            patch["daily_cap"] = min(body.daily_cap, 30)
        if body.timezone is not None:
            patch["timezone"] = body.timezone
        if patch:
            await memory_store.save_profile(
                user_id=ctx.user_id,
                workspace_id=ctx.workspace_id,
                profile=profile.model_copy(update=patch),
            )

    return {"workspace": result_payload}


@router.patch("/profile")
async def update_profile(
    body: ProfileUpdateRequest,
    request: Request,
    ctx: RequestContext = Depends(get_authenticated_context),
    session_provider: AsyncSessionProvider = Depends(_get_session_provider),
    settings: Settings = Depends(_get_app_settings),
) -> dict[str, Any]:
    """Update Layer 1 profile fields and overwrite-only user_rules slots."""
    assert ctx.user_id is not None and ctx.workspace_id is not None
    if body.active_email_type_slug is not None and not is_playbook_allowed_for_product(
        body.active_email_type_slug, settings.product_line
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Playbook '{body.active_email_type_slug}' is not available on {settings.app_name}."
            ),
        )
    user_uuid = uuid.UUID(ctx.user_id)
    ws_uuid = uuid.UUID(ctx.workspace_id)
    memory_store = _get_memory_store(request)

    async with session_provider.acquire() as db_session:
        rule_repo = UserRuleRepository(db_session)
        if body.writing_rules:
            for category, value in body.writing_rules.items():
                if value.strip():
                    await rule_repo.upsert_rule(
                        user_id=user_uuid,
                        workspace_id=ws_uuid,
                        category=category,
                        rule_value=value.strip(),
                    )
        if body.sign_off is not None:
            if body.sign_off.strip():
                await rule_repo.upsert_rule(
                    user_id=user_uuid,
                    workspace_id=ws_uuid,
                    category=RuleCategory.SIGN_OFF,
                    rule_value=body.sign_off.strip(),
                )
            else:
                await rule_repo.delete_rule(
                    user_id=user_uuid,
                    workspace_id=ws_uuid,
                    category=RuleCategory.SIGN_OFF,
                )

    if memory_store is not None:
        profile = await memory_store.get_profile(user_id=ctx.user_id, workspace_id=ctx.workspace_id)
        updates = body.model_dump(exclude_none=True)
        for nullable_field in (
            "full_name",
            "headline",
            "years_of_experience",
            "seniority_level",
            "value_proposition",
            "resume_summary",
            "sign_off",
        ):
            if nullable_field in body.model_fields_set and getattr(body, nullable_field) is None:
                updates[nullable_field] = None
        if body.writing_rules:
            updates["writing_rules"] = {**profile.writing_rules, **body.writing_rules}
        if body.sign_off is not None:
            merged_rules = updates.get("writing_rules", dict(profile.writing_rules))
            if body.sign_off.strip():
                updates["sign_off"] = body.sign_off.strip()
                merged_rules[RuleCategory.SIGN_OFF] = body.sign_off.strip()
            else:
                updates["sign_off"] = None
                merged_rules.pop(RuleCategory.SIGN_OFF, None)
            updates["writing_rules"] = merged_rules
        if body.value_proposition is not None and not body.value_proposition.strip():
            updates["value_proposition"] = None
        updated_profile = profile.model_copy(update=updates)
        await memory_store.save_profile(
            user_id=ctx.user_id,
            workspace_id=ctx.workspace_id,
            profile=updated_profile,
        )
        return {"profile": updated_profile.model_dump(mode="json")}

    return {"profile": body.model_dump(mode="json", exclude_none=True)}


@router.post("/onboarding/links")
async def ingest_onboarding_link(
    body: LinkIngestRequest,
    request: Request,
    ctx: RequestContext = Depends(get_authenticated_context),
    settings: Settings = Depends(_get_app_settings),
) -> dict[str, Any]:
    """Validate, persist, and crawl/distill a user proof link into Layer 2 Proof Cards."""
    assert ctx.user_id is not None and ctx.workspace_id is not None
    try:
        normalized_url = normalize_source_url(body.url)
    except InvalidSourceURLError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid or unsafe URL: {exc}",
        ) from exc

    memory_store = _get_memory_store(request)
    if memory_store is not None:
        profile = await memory_store.get_profile(user_id=ctx.user_id, workspace_id=ctx.workspace_id)
        label = (body.label or "").strip() or f"link_{len(profile.active_links) + 1}"
        updated_links = {**profile.active_links, label: normalized_url}
        await memory_store.save_profile(
            user_id=ctx.user_id,
            workspace_id=ctx.workspace_id,
            profile=profile.model_copy(update={"active_links": updated_links}),
        )

    pipeline: LinkIngestionPipeline | None = getattr(
        request.app.state, "link_ingestion_pipeline", None
    )
    if pipeline is None and memory_store is not None:
        http_client = getattr(request.app.state, "http_client", None)
        pipeline = LinkIngestionPipeline.from_settings(
            settings,
            memory_store=memory_store,
            http_client=http_client,
        )

    if pipeline is not None:
        try:
            result = await pipeline.ingest_url(user_id=ctx.user_id, url=normalized_url)
            return {
                "status": "ingested",
                "normalized_url": normalized_url,
                "result": result.model_dump(mode="json"),
            }
        except Exception as exc:
            return {
                "status": "saved_link_crawl_deferred",
                "normalized_url": normalized_url,
                "reason": type(exc).__name__,
            }

    return {
        "status": "saved",
        "normalized_url": normalized_url,
    }


@router.get("/proof-cards")
async def list_proof_cards(
    request: Request,
    ctx: RequestContext = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """List tenant-scoped Layer 2 Proof Cards."""
    assert ctx.user_id is not None
    memory_store = _get_memory_store(request)
    if memory_store is None:
        return {"proof_cards": []}
    cards = await memory_store.list_all_proof_cards(user_id=ctx.user_id)
    return {"proof_cards": [c.model_dump(mode="json") for c in cards]}


@router.delete("/proof-cards/{proof_id}")
async def delete_proof_card(
    proof_id: str,
    request: Request,
    ctx: RequestContext = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Delete a single Layer 2 Proof Card owned by the authenticated user."""
    assert ctx.user_id is not None
    memory_store = _get_memory_store(request)
    if memory_store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Memory store is not initialized.",
        )
    deleted = await memory_store.delete_proof_card(user_id=ctx.user_id, proof_id=proof_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Proof card not found.")
    return {"status": "deleted", "proof_id": proof_id}


@router.post("/onboarding/resume")
async def upload_resume_pdf(
    request: Request,
    file: UploadFile = File(...),
    ctx: RequestContext = Depends(get_authenticated_context),
    settings: Settings = Depends(_get_app_settings),
) -> dict[str, Any]:
    """Upload a PDF resume or product deck, extract text, and store encrypted tenant bytes."""
    assert ctx.user_id is not None and ctx.workspace_id is not None
    raw_bytes = await file.read(_MAX_RESUME_BYTES + 1)
    if len(raw_bytes) > _MAX_RESUME_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="Resume PDF exceeds 10 MB limit.",
        )
    if not raw_bytes.startswith(b"%PDF-"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file must be a valid PDF (%PDF- header missing).",
        )

    pdf_parser = PDFParserService()
    try:
        extracted_text = await pdf_parser.extract_text(raw_bytes)
    except PDFExtractionError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Failed to parse PDF: {exc}",
        ) from exc

    memory_store = _get_memory_store(request)
    if memory_store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Memory store is not initialized.",
        )

    raw_name = os.path.basename((file.filename or "").replace("\\", "/")).strip()
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_name).strip("._")
    filename = safe_name[:180] or "resume.pdf"
    if not filename.lower().endswith(".pdf"):
        filename = f"{filename}.pdf"
    meta = await memory_store.save_resume_pdf(
        user_id=ctx.user_id,
        workspace_id=ctx.workspace_id,
        filename=filename,
        pdf_bytes=raw_bytes,
    )
    if extracted_text:
        profile = await memory_store.get_profile(user_id=ctx.user_id, workspace_id=ctx.workspace_id)
        summary = extracted_text[:1500].strip()
        profile_updates: dict[str, Any] = {"resume_summary": summary}
        if settings.product_line != ProductLine.PRODUCT_MARKETER:
            inferred_years, inferred_sen = infer_candidate_experience_from_text(extracted_text)
            if profile.years_of_experience is None and inferred_years is not None:
                profile_updates["years_of_experience"] = inferred_years
            if profile.seniority_level is None and inferred_sen is not None:
                profile_updates["seniority_level"] = inferred_sen
        updated_profile = profile.model_copy(update=profile_updates)
        await memory_store.save_profile(
            user_id=ctx.user_id,
            workspace_id=ctx.workspace_id,
            profile=updated_profile,
        )
        return {
            "status": "uploaded",
            "resume": meta.model_dump(mode="json"),
            "extracted_chars": len(extracted_text),
            "inferred_years_of_experience": updated_profile.years_of_experience,
            "inferred_seniority_level": (
                updated_profile.seniority_level.value if updated_profile.seniority_level else None
            ),
        }

    return {
        "status": "uploaded",
        "resume": meta.model_dump(mode="json"),
        "extracted_chars": len(extracted_text),
    }


@router.get("/resume/tailor-preview")
async def preview_tailored_resume(
    request: Request,
    startup_id: str | None = Query(default=None),
    company_name: str | None = Query(default=None, max_length=200),
    ctx: RequestContext = Depends(get_authenticated_context),
    session_provider: AsyncSessionProvider = Depends(_get_session_provider),
    settings: Settings = Depends(_get_app_settings),
) -> Response:
    """Render a tailored 1-page PDF resume reordered for a target startup or company."""
    assert ctx.user_id is not None and ctx.workspace_id is not None
    if (
        settings.product_line == ProductLine.PRODUCT_MARKETER
        or not settings.resume_tailoring_enabled
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tailored resume preview is only available in Job Outreach.",
        )
    memory_store = _get_memory_store(request)
    if memory_store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Memory store is not initialized.",
        )

    startup_obj = None
    if startup_id:
        try:
            startup_uuid = uuid.UUID(startup_id)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid startup_id UUID.",
            ) from exc
        async with session_provider.acquire() as db_session:
            startup_obj = await SharedStartupRepository(db_session).get_startup_by_id(startup_uuid)
            if startup_obj is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Startup not found.",
                )

    profile = await memory_store.get_profile(user_id=ctx.user_id, workspace_id=ctx.workspace_id)
    proof_cards = await memory_store.list_all_proof_cards(user_id=ctx.user_id)
    loaded = await memory_store.get_resume_pdf(user_id=ctx.user_id, workspace_id=ctx.workspace_id)

    target_company = (
        startup_obj.company_name
        if startup_obj is not None
        else ((company_name or "").strip() or "Target Startup")
    )
    tailor = TailoredResumeService()
    built = tailor.build_tailored_attachment(
        profile=profile,
        proof_cards=proof_cards,
        company_name=target_company,
        startup_domain=startup_obj.domain if startup_obj else "",
        startup_description=startup_obj.description if startup_obj else None,
        funding_summary=startup_obj.funding_summary if startup_obj else None,
        target_roles=list(startup_obj.target_roles or []) if startup_obj else [],
        fallback_pdf_bytes=loaded[1] if loaded else None,
        fallback_filename=loaded[0].filename if loaded else None,
    )
    if built is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Add Proof Cards or upload a resume PDF first.",
        )
    filename, pdf_bytes = built
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/playbooks")
async def list_playbooks(
    request: Request,
    ctx: RequestContext = Depends(get_authenticated_context),
    session_provider: AsyncSessionProvider = Depends(_get_session_provider),
    settings: Settings = Depends(_get_app_settings),
) -> dict[str, Any]:
    """List system + workspace custom email_types playbooks."""
    assert ctx.user_id is not None and ctx.workspace_id is not None
    user_uuid = uuid.UUID(ctx.user_id)
    ws_uuid = uuid.UUID(ctx.workspace_id)

    async with session_provider.acquire() as db_session:
        playbooks = await EmailTypeRepository(db_session).list_playbooks(
            user_id=user_uuid,
            workspace_id=ws_uuid,
        )

    filtered_playbooks = filter_playbooks_for_product(playbooks, settings.product_line)
    default_slug = default_playbook_slug_for_mode(settings.default_workspace_mode)
    memory_store = _get_memory_store(request)
    active_slug = default_slug
    if memory_store is not None:
        profile = await memory_store.get_profile(user_id=ctx.user_id, workspace_id=ctx.workspace_id)
        active_slug = profile.active_email_type_slug
    available_slugs = {pb.slug for pb in filtered_playbooks}
    if active_slug not in available_slugs and filtered_playbooks:
        active_slug = (
            default_slug if default_slug in available_slugs else filtered_playbooks[0].slug
        )

    return {
        "active_slug": active_slug,
        "playbooks": [p.model_dump(mode="json") for p in filtered_playbooks],
    }


@router.put("/playbooks/{slug}")
async def upsert_playbook(
    slug: str,
    config: EmailTypeConfig,
    request: Request,
    set_active: bool = Query(default=False),
    ctx: RequestContext = Depends(get_authenticated_context),
    session_provider: AsyncSessionProvider = Depends(_get_session_provider),
    settings: Settings = Depends(_get_app_settings),
) -> dict[str, Any]:
    """Create or update a custom email_types playbook for the authenticated workspace."""
    assert ctx.user_id is not None and ctx.workspace_id is not None
    if slug.strip().lower() != config.slug:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Path slug must match payload slug.",
        )
    if not is_playbook_allowed_for_product(config.slug, settings.product_line):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Playbook '{config.slug}' is not available on {settings.app_name}.",
        )

    user_uuid = uuid.UUID(ctx.user_id)
    ws_uuid = uuid.UUID(ctx.workspace_id)

    async with session_provider.acquire() as db_session:
        await EmailTypeRepository(db_session).upsert_workspace_playbook(
            user_id=user_uuid,
            workspace_id=ws_uuid,
            config=config,
            is_active=True,
        )

    if set_active:
        memory_store = _get_memory_store(request)
        if memory_store is not None:
            profile = await memory_store.get_profile(
                user_id=ctx.user_id, workspace_id=ctx.workspace_id
            )
            await memory_store.save_profile(
                user_id=ctx.user_id,
                workspace_id=ctx.workspace_id,
                profile=profile.model_copy(update={"active_email_type_slug": config.slug}),
            )

    return {"status": "saved", "playbook": config.model_dump(mode="json"), "set_active": set_active}


@router.delete("/playbooks/{slug}")
async def delete_playbook(
    slug: str,
    request: Request,
    ctx: RequestContext = Depends(get_authenticated_context),
    session_provider: AsyncSessionProvider = Depends(_get_session_provider),
    settings: Settings = Depends(_get_app_settings),
) -> dict[str, Any]:
    """Deactivate a workspace-specific custom playbook."""
    assert ctx.user_id is not None and ctx.workspace_id is not None
    async with session_provider.acquire() as db_session:
        deleted = await EmailTypeRepository(db_session).deactivate_workspace_playbook(
            user_id=uuid.UUID(ctx.user_id),
            workspace_id=uuid.UUID(ctx.workspace_id),
            slug=slug,
        )
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Custom playbook not found (system playbooks cannot be deleted).",
        )
    memory_store = _get_memory_store(request)
    if memory_store is not None:
        profile = await memory_store.get_profile(user_id=ctx.user_id, workspace_id=ctx.workspace_id)
        if profile.active_email_type_slug == slug.strip().lower():
            fallback_slug = default_playbook_slug_for_mode(settings.default_workspace_mode)
            await memory_store.save_profile(
                user_id=ctx.user_id,
                workspace_id=ctx.workspace_id,
                profile=profile.model_copy(update={"active_email_type_slug": fallback_slug}),
            )
    return {"status": "deleted", "slug": slug.strip().lower()}


@router.get("/ledger")
async def get_application_ledger(
    request: Request,
    status_filter: str | None = Query(default=None),
    search: str | None = Query(default=None),
    due_now: bool = Query(default=False),
    limit: int = Query(default=100, ge=1, le=500),
    ctx: RequestContext = Depends(get_authenticated_context),
    session_provider: AsyncSessionProvider = Depends(_get_session_provider),
) -> dict[str, Any]:
    """Return live Layer 3 Application Ledger rows and reply analytics."""
    assert ctx.user_id is not None and ctx.workspace_id is not None
    user_uuid = uuid.UUID(ctx.user_id)
    ws_uuid = uuid.UUID(ctx.workspace_id)

    async with session_provider.acquire() as db_session:
        ws_repo = WorkspaceRepository(db_session)
        workspace, user = await ws_repo.get_workspace_with_user(user_uuid, ws_uuid)
        quota_override = await ws_repo.get_quota_override(user_uuid)
        if not user.is_active or (quota_override is not None and quota_override.is_suspended):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Account is deactivated or suspended.",
            )
        rows, analytics = await ApplicationLedgerRepository(
            db_session
        ).get_dashboard_ledger_and_analytics(
            user_id=user_uuid,
            workspace_id=ws_uuid,
            status_filter=status_filter,
            search=search,
            due_now_only=due_now,
            limit=limit,
        )
        plan_tier, _ = await ws_repo.resolve_effective_plan_tier(user_uuid)
        ws_daily_cap = workspace.daily_cap
        ws_warmup_enabled = workspace.warmup_enabled
        ws_warmup_started_at = workspace.warmup_started_at
        ws_tz = workspace.timezone
        daily_cap_override = (
            quota_override.daily_send_cap_override if quota_override is not None else None
        )
        is_suspended = bool(quota_override is not None and quota_override.is_suspended)

    warmup = await _compute_workspace_warmup(
        request,
        user_id=user_uuid,
        workspace_id=ws_uuid,
        plan_tier=plan_tier,
        workspace_daily_cap=ws_daily_cap,
        warmup_enabled=ws_warmup_enabled,
        warmup_started_at=ws_warmup_started_at,
        timezone_name=ws_tz,
        daily_cap_override=daily_cap_override,
        is_suspended=is_suspended,
    )
    return {
        "rows": [row.model_dump(mode="json") for row in rows],
        "analytics": analytics.model_dump(mode="json"),
        "warmup": warmup.model_dump(mode="json"),
    }


@router.get("/ledger/threads/{thread_id}")
async def get_ledger_thread_detail(
    thread_id: str,
    ctx: RequestContext = Depends(get_authenticated_context),
    session_provider: AsyncSessionProvider = Depends(_get_session_provider),
) -> dict[str, Any]:
    """Return full CRM thread metadata and chronological sent emails for a tenant thread."""
    assert ctx.user_id is not None and ctx.workspace_id is not None
    try:
        thread_uuid = uuid.UUID(thread_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid thread_id UUID.",
        ) from exc

    user_uuid = uuid.UUID(ctx.user_id)
    ws_uuid = uuid.UUID(ctx.workspace_id)

    async with session_provider.acquire() as db_session:
        _, user = await WorkspaceRepository(db_session).get_workspace_with_user(user_uuid, ws_uuid)
        if not user.is_active:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Account is deactivated.",
            )
        try:
            detail = await ApplicationLedgerRepository(db_session).get_thread_crm_detail(
                user_id=user_uuid,
                workspace_id=ws_uuid,
                thread_id=thread_uuid,
            )
        except TenantAccessError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Outreach thread not found.",
            ) from exc

    return detail.model_dump(mode="json")


@router.post("/ledger/threads/{thread_id}/complete")
async def complete_ledger_thread(
    thread_id: str,
    ctx: RequestContext = Depends(get_authenticated_context),
    session_provider: AsyncSessionProvider = Depends(_get_session_provider),
) -> dict[str, Any]:
    """Stop automated follow-ups and mark an outreach thread as COMPLETED from the CRM."""
    assert ctx.user_id is not None and ctx.workspace_id is not None
    try:
        thread_uuid = uuid.UUID(thread_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid thread_id UUID.",
        ) from exc

    user_uuid = uuid.UUID(ctx.user_id)
    ws_uuid = uuid.UUID(ctx.workspace_id)

    async with session_provider.acquire() as db_session:
        _, user = await WorkspaceRepository(db_session).get_workspace_with_user(user_uuid, ws_uuid)
        if not user.is_active:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Account is deactivated.",
            )
        try:
            thread = await ApplicationLedgerRepository(db_session).mark_thread_completed(
                user_id=user_uuid,
                workspace_id=ws_uuid,
                thread_id=thread_uuid,
            )
        except TenantAccessError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Outreach thread not found.",
            ) from exc

    return {
        "status": "completed",
        "thread_id": str(thread.id),
        "thread_status": thread.status,
    }


@router.get("/channels")
async def get_copilot_channels(
    request: Request,
    ctx: RequestContext = Depends(get_authenticated_context),
    settings: Settings = Depends(_get_app_settings),
) -> dict[str, Any]:
    """Return 'Pick Your Daily Copilot Channel' status matrix for US/EU/global users."""
    assert ctx.user_id is not None and ctx.workspace_id is not None
    identity_store = _get_identity_store(request)
    connected = (
        await identity_store.list_connected_channels(ctx.user_id)
        if identity_store is not None
        else {}
    )
    preferred = (
        await identity_store.get_preferred_chat(ctx.user_id, workspace_id=ctx.workspace_id)
        if identity_store is not None
        else None
    )
    pref_channel = preferred.channel if preferred else ChannelType.WEB

    options = [
        ChannelOptionStatus(
            channel=ChannelType.SLACK,
            label="Slack Copilot",
            region_note="US & Europe B2B / Tech",
            cost_note="Zero messaging fees • Interactive cards & threads",
            status="connected" if ChannelType.SLACK in connected else "ready",
            connected=ChannelType.SLACK in connected,
            is_preferred=pref_channel == ChannelType.SLACK,
            detail=connected.get(ChannelType.SLACK),
            recommended=True,
        ),
        ChannelOptionStatus(
            channel=ChannelType.SENDBLUE,
            label="iMessage / RCS",
            region_note="US Native Texting (iMessage & RCS)",
            cost_note="6-digit text verification • Blue bubbles & voice memos",
            status="connected" if ChannelType.SENDBLUE in connected else "ready",
            connected=ChannelType.SENDBLUE in connected,
            is_preferred=pref_channel == ChannelType.SENDBLUE,
            detail=connected.get(ChannelType.SENDBLUE) or settings.sendblue_from_number,
            recommended=True,
        ),
        ChannelOptionStatus(
            channel=ChannelType.TELEGRAM,
            label="Telegram Bot",
            region_note="Global • Instant Voice Notes",
            cost_note="Zero messaging fees • Voice memos & 1-tap buttons",
            status="connected" if ChannelType.TELEGRAM in connected else "ready",
            connected=ChannelType.TELEGRAM in connected,
            is_preferred=pref_channel == ChannelType.TELEGRAM,
            detail=connected.get(ChannelType.TELEGRAM),
            recommended=False,
        ),
        ChannelOptionStatus(
            channel=ChannelType.WEB,
            label="Web Console",
            region_note="Browser Workspace",
            cost_note="Always enabled • Gmail, Playbooks & Ledger",
            status="connected",
            connected=True,
            is_preferred=pref_channel == ChannelType.WEB,
            detail=None,
            recommended=False,
        ),
        ChannelOptionStatus(
            channel=ChannelType.WHATSAPP,
            label="WhatsApp Business",
            region_note="UK & Western Europe (Scoped Workflow)",
            cost_note="Structured approval alerts, voice notes & 24h templates",
            status="connected" if ChannelType.WHATSAPP in connected else "ready",
            connected=ChannelType.WHATSAPP in connected,
            is_preferred=pref_channel == ChannelType.WHATSAPP,
            detail=connected.get(ChannelType.WHATSAPP) or settings.whatsapp_business_number,
            recommended=False,
        ),
        ChannelOptionStatus(
            channel=ChannelType.RCS,
            label="Branded Carrier RCS",
            region_note="US & EU Verified Carrier RCS",
            cost_note="Verified brand cards & native quick-reply buttons",
            status="connected" if ChannelType.RCS in connected else "ready",
            connected=ChannelType.RCS in connected,
            is_preferred=pref_channel == ChannelType.RCS,
            detail=connected.get(ChannelType.RCS) or settings.simplyrcs_brand_name,
            recommended=False,
        ),
    ]
    return {
        "preferred_channel": pref_channel.value,
        "channels": [opt.model_dump(mode="json") for opt in options],
    }


@router.post("/channels/select")
async def select_copilot_channel(
    body: ChannelSelectRequest,
    request: Request,
    ctx: RequestContext = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Select preferred daily copilot channel for outbound morning drops & reply alerts."""
    assert ctx.user_id is not None and ctx.workspace_id is not None

    identity_store = _get_identity_store(request)
    if identity_store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Channel identity store is not initialized.",
        )

    if body.channel != ChannelType.WEB:
        connected = await identity_store.list_connected_channels(ctx.user_id)
        if body.channel not in connected:
            channel_names = {
                ChannelType.SENDBLUE: "iMessage / RCS",
                ChannelType.SLACK: "Slack",
                ChannelType.TELEGRAM: "Telegram",
                ChannelType.WHATSAPP: "WhatsApp Business",
                ChannelType.RCS: "Branded Carrier RCS",
            }
            label = channel_names.get(body.channel, body.channel.value)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Connect {label} before setting it as your active copilot.",
            )
        chat_id = connected[body.channel]
        ext_team = chat_id if body.channel == ChannelType.SLACK else None
    else:
        chat_id = ctx.user_id
        ext_team = None

    await identity_store.set_preferred_chat(
        PreferredChat(
            tenant_id=ctx.user_id,
            workspace_id=ctx.workspace_id,
            channel=body.channel,
            chat_id=chat_id,
            external_team_id=ext_team,
        )
    )
    return {"status": "selected", "preferred_channel": body.channel.value}


@router.post("/channels/sendblue/verify-code")
async def issue_sendblue_verify_code(
    request: Request,
    ctx: RequestContext = Depends(get_authenticated_context),
    settings: Settings = Depends(_get_app_settings),
) -> dict[str, Any]:
    """Generate a 6-char inbound-first Sendblue Verify code for iMessage/RCS linking."""
    assert ctx.user_id is not None and ctx.workspace_id is not None
    identity_store = _get_identity_store(request)
    if identity_store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Channel identity store is not initialized.",
        )

    code = generate_verification_code(6)
    ttl_seconds = 900
    await identity_store.create_verify_code(
        ChannelType.SENDBLUE,
        tenant_id=ctx.user_id,
        workspace_id=ctx.workspace_id,
        code=code,
        ttl_seconds=ttl_seconds,
    )
    dedicated = (settings.sendblue_from_number or "").strip() or "+15550199999"
    sms_uri = f"sms:{dedicated}?&body={quote(code)}"
    challenge = SendblueVerifyChallenge(
        code=code,
        dedicated_number=dedicated,
        sms_uri=sms_uri,
        expires_in_seconds=ttl_seconds,
        instructions=(
            f"Text {code} to {dedicated} from iMessage or RCS to link your phone automatically."
        ),
    )
    return challenge.model_dump(mode="json")


@router.post("/channels/telegram/verify-code")
async def issue_telegram_verify_code(
    request: Request,
    ctx: RequestContext = Depends(get_authenticated_context),
    settings: Settings = Depends(_get_app_settings),
) -> dict[str, Any]:
    """Generate a 6-char /start code for linking Telegram Bot chat."""
    assert ctx.user_id is not None and ctx.workspace_id is not None
    identity_store = _get_identity_store(request)
    if identity_store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Channel identity store is not initialized.",
        )
    code = generate_verification_code(6)
    await identity_store.create_verify_code(
        ChannelType.TELEGRAM,
        tenant_id=ctx.user_id,
        workspace_id=ctx.workspace_id,
        code=code,
        ttl_seconds=900,
    )
    bot_user = (settings.telegram_bot_username or "").strip().lstrip("@")
    deep_link = f"https://t.me/{bot_user}?start={code}" if bot_user else None
    return {
        "code": code,
        "command": f"/start {code}",
        "deep_link": deep_link,
        "expires_in_seconds": 900,
    }


@router.post("/channels/whatsapp/verify-code")
async def issue_whatsapp_verify_code(
    request: Request,
    ctx: RequestContext = Depends(get_authenticated_context),
    settings: Settings = Depends(_get_app_settings),
) -> dict[str, Any]:
    """Generate a 6-char inbound verification code for linking WhatsApp Business."""
    assert ctx.user_id is not None and ctx.workspace_id is not None
    identity_store = _get_identity_store(request)
    if identity_store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Channel identity store is not initialized.",
        )
    code = generate_verification_code(6)
    await identity_store.create_verify_code(
        ChannelType.WHATSAPP,
        tenant_id=ctx.user_id,
        workspace_id=ctx.workspace_id,
        code=code,
        ttl_seconds=900,
    )
    wa_num = (settings.whatsapp_business_number or "").strip()
    digits = re.sub(r"\D+", "", wa_num)
    deep_link = f"https://wa.me/{digits}?text={quote(code)}" if digits else None
    return {
        "code": code,
        "business_number": wa_num or "Your WhatsApp Business line",
        "deep_link": deep_link,
        "expires_in_seconds": 900,
        "instructions": (
            f"Send {code} to {wa_num or 'your WhatsApp Business line'} to link structured "
            "approval cards and voice/PDF intake."
        ),
    }


@router.post("/channels/rcs/verify-code")
async def issue_rcs_verify_code(
    request: Request,
    ctx: RequestContext = Depends(get_authenticated_context),
    settings: Settings = Depends(_get_app_settings),
) -> dict[str, Any]:
    """Generate a 6-char inbound verification code for linking Branded Carrier RCS."""
    assert ctx.user_id is not None and ctx.workspace_id is not None
    identity_store = _get_identity_store(request)
    if identity_store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Channel identity store is not initialized.",
        )
    code = generate_verification_code(6)
    await identity_store.create_verify_code(
        ChannelType.RCS,
        tenant_id=ctx.user_id,
        workspace_id=ctx.workspace_id,
        code=code,
        ttl_seconds=900,
    )
    agent_id = (settings.simplyrcs_agent_id or "").strip() or settings.simplyrcs_brand_name
    return {
        "code": code,
        "brand_name": settings.simplyrcs_brand_name,
        "agent_id": agent_id,
        "expires_in_seconds": 900,
        "instructions": (
            f"Reply with {code} in {settings.simplyrcs_brand_name} RCS chat to verify your "
            "carrier RCS number."
        ),
    }


@router.get("/gmail/authorize")
async def start_gmail_oauth(
    request: Request,
    include_calendar: bool = Query(default=False),
    login_hint: str | None = Query(default=None),
    ctx: RequestContext = Depends(get_authenticated_context),
    settings: Settings = Depends(_get_app_settings),
) -> dict[str, Any]:
    """Start minimal-scope Gmail OAuth2 for the authenticated user & workspace."""
    assert ctx.user_id is not None and ctx.workspace_id is not None
    oauth_service: GoogleOAuthService | None = getattr(
        request.app.state, "google_oauth_service", None
    )
    state_store: GoogleOAuthStateStore | None = getattr(
        request.app.state, "google_oauth_state_store", None
    )
    if oauth_service is None or state_store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Google OAuth service is not initialized.",
        )

    state = await state_store.create_state(
        user_id=ctx.user_id,
        workspace_id=ctx.workspace_id,
    )
    extra_scopes = list(oauth_service.scopes)
    if include_calendar:
        for scope in settings.google_calendar_scopes:
            if scope not in extra_scopes:
                extra_scopes.append(scope)
    try:
        authorize_url = oauth_service.build_authorization_url(
            state=state,
            login_hint=login_hint,
            scopes=extra_scopes if include_calendar else None,
        )
    except GoogleOAuthError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    return {
        "authorize_url": authorize_url,
        "state": state,
        "scopes": extra_scopes,
    }


@router.post("/gmail/revoke")
async def revoke_gmail_oauth(
    request: Request,
    account_email: str | None = Query(default=None),
    ctx: RequestContext = Depends(get_authenticated_context),
    session_provider: AsyncSessionProvider = Depends(_get_session_provider),
    settings: Settings = Depends(_get_app_settings),
) -> dict[str, Any]:
    """Revoke authenticated user's Gmail OAuth2 tokens upstream and locally."""
    assert ctx.user_id is not None
    oauth_service: GoogleOAuthService | None = getattr(
        request.app.state, "google_oauth_service", None
    )
    if oauth_service is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Google OAuth service is not initialized.",
        )
    cipher = _get_token_cipher(request, settings)
    user_uuid = uuid.UUID(ctx.user_id)
    token_to_revoke: str | None = None
    revoked_locally = False

    async with session_provider.acquire() as db_session:
        repo = OAuthCredentialRepository(db_session, cipher)
        active = await repo.get_active_credential(
            user_id=user_uuid,
            provider=OAuthProvider.GOOGLE_GMAIL,
            account_email=account_email,
        )
        if active is not None:
            token_to_revoke = active.refresh_token or active.access_token
            revoked_locally = await repo.revoke_credential(
                user_id=user_uuid,
                provider=OAuthProvider.GOOGLE_GMAIL,
                account_email=active.account_email,
            )

    upstream_revoked = (
        await oauth_service.revoke_token(token_to_revoke) if token_to_revoke else False
    )
    return {
        "status": "revoked" if revoked_locally else "not_found",
        "revoked_locally": revoked_locally,
        "revoked_upstream": upstream_revoked,
    }


@router.get("/channels/slack/install")
async def start_slack_install(
    request: Request,
    ctx: RequestContext = Depends(get_authenticated_context),
) -> dict[str, Any]:
    """Generate an authenticated Slack OAuth v2 install URL for the current user/workspace."""
    assert ctx.user_id is not None and ctx.workspace_id is not None
    registry: AdapterRegistry | None = getattr(request.app.state, "adapter_registry", None)
    identity_store = _get_identity_store(request)
    if registry is None or identity_store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Slack OAuth services are not initialized.",
        )
    adapter = registry.get(ChannelType.SLACK)
    if not isinstance(adapter, SlackAdapter):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Slack adapter is not configured.",
        )
    state = await identity_store.create_oauth_state(
        tenant_id=ctx.user_id,
        workspace_id=ctx.workspace_id,
    )
    try:
        install_url = adapter.build_oauth_install_url(state=state)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    return {"install_url": install_url, "state": state}


@router.get("/billing")
async def get_billing_summary(
    request: Request,
    ctx: RequestContext = Depends(get_authenticated_context),
    session_provider: AsyncSessionProvider = Depends(_get_session_provider),
    settings: Settings = Depends(_get_app_settings),
) -> dict[str, Any]:
    """Return current plan entitlement, subscription status, and product MoR pricing tiers."""
    assert ctx.user_id is not None
    user_uuid = uuid.UUID(ctx.user_id)
    billing_svc = _get_billing_service(request)

    if billing_svc is not None:
        entitlement, sub = await billing_svc.get_user_entitlement(user_uuid)
    else:
        async with session_provider.acquire() as db_session:
            tier, _ = await WorkspaceRepository(db_session).resolve_effective_plan_tier(user_uuid)
        entitlement = get_product_plan_entitlement(tier, settings.product_line)
        sub = None

    return {
        "current_entitlement": entitlement.model_dump(mode="json"),
        "subscription": sub.model_dump(mode="json") if sub else None,
        "plans": [p.model_dump(mode="json") for p in get_product_plans(settings.product_line)],
    }


@router.post("/billing/checkout")
async def create_billing_checkout(
    body: CheckoutRequest,
    request: Request,
    ctx: RequestContext = Depends(get_authenticated_context),
    session_provider: AsyncSessionProvider = Depends(_get_session_provider),
) -> dict[str, Any]:
    """Create a Merchant of Record (Dodo Payments / Paddle) checkout URL."""
    assert ctx.user_id is not None
    billing_svc = _get_billing_service(request)
    if billing_svc is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Billing service is not initialized.",
        )

    user_uuid = uuid.UUID(ctx.user_id)
    async with session_provider.acquire() as db_session:
        user = await WorkspaceRepository(db_session).get_user_by_id(user_uuid)
        if user is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")
        user_email = user.email

    try:
        checkout = await billing_svc.create_checkout_session(
            user_id=user_uuid,
            user_email=user_email,
            plan_tier=body.plan_tier,
            provider=body.provider,
            country_code=body.country_code,
        )
    except BillingError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    return checkout.model_dump(mode="json")
