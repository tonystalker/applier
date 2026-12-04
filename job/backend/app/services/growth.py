"""Built-in growth loop services: daily public digest, referral deep links & Reply Receipts."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from app.agents.profile_manager import AsyncSessionProvider
from app.core.config import Settings
from app.core.logging import get_logger
from app.db.repositories import (
    ApplicationLedgerRepository,
    EmailTypeRepository,
    GrowthRepository,
    SharedStartupRepository,
    WorkspaceRepository,
)
from app.domain.discovery import is_generic_company_email
from app.domain.enums import EmployeeBand, LeadStatus, VerificationStatus, WorkspaceMode
from app.domain.growth import (
    PublicDigestResponse,
    PublicDigestStartup,
    PublicReferralOffer,
    ReferralInfoResponse,
    ReferralRedeemResult,
    ReferralRedemptionItem,
    ReplyReceiptCard,
    UnlockedStartupContact,
    blur_email_address,
    blur_person_name,
    build_reply_receipt_card,
)
from app.services.contact_waterfall import ContactWaterfallService

logger = get_logger(__name__)


class GrowthServiceError(RuntimeError):
    """Raised when a growth loop lookup or redemption fails validation."""


class GrowthService:
    """Orchestrates public startup digests, 1-click founder unlocks, referrals & Reply Receipts."""

    def __init__(
        self,
        *,
        session_provider: AsyncSessionProvider,
        frontend_url: str = "http://localhost:3000",
        referrer_bonus_days: int = 14,
        referee_bonus_days: int = 14,
        affiliate_commission_pct: int = 25,
        saturation_cap: int = 3,
        saturation_window_days: int = 14,
        contact_waterfall: ContactWaterfallService | None = None,
    ) -> None:
        self._sessions = session_provider
        self._frontend_url = frontend_url.rstrip("/")
        self._referrer_bonus_days = referrer_bonus_days
        self._referee_bonus_days = referee_bonus_days
        self._affiliate_pct = affiliate_commission_pct
        self._saturation_cap = saturation_cap
        self._saturation_window_days = saturation_window_days
        self._waterfall = contact_waterfall

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        session_provider: AsyncSessionProvider,
        contact_waterfall: ContactWaterfallService | None = None,
    ) -> GrowthService:
        """Construct GrowthService from application Settings."""
        return cls(
            session_provider=session_provider,
            frontend_url=settings.frontend_url,
            referrer_bonus_days=settings.referral_bonus_days_referrer,
            referee_bonus_days=settings.referral_bonus_days_referee,
            affiliate_commission_pct=settings.referral_affiliate_commission_pct,
            saturation_cap=settings.founder_saturation_cap,
            saturation_window_days=settings.founder_saturation_window_days,
            contact_waterfall=contact_waterfall,
        )

    async def get_public_digest(
        self,
        *,
        limit: int = 12,
        now: datetime | None = None,
    ) -> PublicDigestResponse:
        """Return today's public Hiring & Funded Startups digest with blurred founder PII."""
        anchor = now or datetime.now(UTC)
        async with self._sessions.acquire() as session:
            startups = await SharedStartupRepository(session).list_recent_for_digest(limit=limit)

        items: list[PublicDigestStartup] = []
        for startup in startups:
            valid_contacts = [
                c
                for c in startup.contacts
                if not c.is_bounced and c.verification_status == VerificationStatus.VERIFIED.value
            ]
            non_generic = [
                c for c in valid_contacts if not is_generic_company_email(c.contact_email)
            ]
            primary = (
                non_generic[0] if non_generic else (valid_contacts[0] if valid_contacts else None)
            )

            raw_meta = startup.raw_metadata if isinstance(startup.raw_metadata, dict) else {}
            location = str(raw_meta.get("location") or "").strip() or None
            discovered_at = startup.last_enriched_at or startup.created_at
            items.append(
                PublicDigestStartup(
                    startup_id=str(startup.id),
                    company_name=startup.company_name,
                    domain=startup.domain,
                    website_url=startup.website_url,
                    funding_summary=startup.funding_summary,
                    funding_stage=startup.funding_stage,
                    signal_source=startup.signal_source,
                    signal_url=startup.signal_url,
                    location=location,
                    target_roles=list(startup.target_roles or []),
                    remote_ok=startup.remote_ok,
                    founder_blurred_name=(
                        blur_person_name(primary.full_name) if primary else "Founder / Hiring Lead"
                    ),
                    founder_role=primary.role_title if primary else "Founder / Hiring Lead",
                    email_preview=blur_email_address(
                        primary.contact_email if primary else f"team@{startup.domain}"
                    ),
                    unlocked=False,
                    discovered_at=discovered_at,
                )
            )

        return PublicDigestResponse(
            date_label=anchor.date().isoformat(),
            total_count=len(items),
            items=items,
        )

    async def unlock_digest_startup(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        startup_id: uuid.UUID,
        create_lead: bool = True,
        now: datetime | None = None,
    ) -> UnlockedStartupContact:
        """1-click unlock a blurred founder contact inside an authenticated workspace."""
        anchor = now or datetime.now(UTC)
        async with self._sessions.acquire() as session:
            workspace, _ = await WorkspaceRepository(session).get_workspace_with_user(
                user_id, workspace_id
            )
            startup_repo = SharedStartupRepository(session)
            ledger_repo = ApplicationLedgerRepository(session)
            startup = await startup_repo.get_startup_by_id(startup_id)
            if startup is None:
                raise GrowthServiceError("Startup not found in discovery cache.")

            contacts = await startup_repo.get_valid_contacts_for_startup(startup.id)
            non_generic = [c for c in contacts if not is_generic_company_email(c.contact_email)]
            contact = non_generic[0] if non_generic else (contacts[0] if contacts else None)

            if contact is None and self._waterfall is not None:
                band = EmployeeBand(startup.employee_band) if startup.employee_band else None
                _, resolved = await self._waterfall.resolve_contact_for_startup(
                    startup_repo=startup_repo,
                    startup_id=startup.id,
                    domain=startup.domain,
                    company_name=startup.company_name,
                    website_url=startup.website_url,
                    employee_band=band,
                    mode=WorkspaceMode(workspace.mode),
                    now=anchor,
                )
                contact = resolved

            lead_id: str | None = None
            lead_status: str | None = None
            if create_lead:
                existing_ids = await ledger_repo.list_workspace_startup_ids(
                    user_id=user_id, workspace_id=workspace_id
                )
                if startup.id not in existing_ids:
                    if contact is not None:
                        lead = await ledger_repo.create_lead(
                            user_id=user_id,
                            workspace_id=workspace_id,
                            startup_id=startup.id,
                            contact_id=contact.id,
                            match_score=0.85,
                            match_reason="Unlocked from daily startup digest",
                            status=LeadStatus.DRAFT_READY,
                        )
                        lead.langgraph_thread_id = f"lead_{lead.id}"
                        reserved, _ = await startup_repo.try_reserve_founder_match(
                            contact_id=contact.id,
                            contact_email=contact.contact_email,
                            user_id=user_id,
                            lead_id=lead.id,
                            max_matches=self._saturation_cap,
                            window_days=self._saturation_window_days,
                            matched_at=anchor,
                        )
                        if not reserved:
                            await session.delete(lead)
                            await session.flush()
                        else:
                            lead_id = str(lead.id)
                            lead_status = lead.status
                    else:
                        lead = await ledger_repo.create_lead(
                            user_id=user_id,
                            workspace_id=workspace_id,
                            startup_id=startup.id,
                            contact_id=None,
                            match_score=0.8,
                            match_reason="Unlocked from daily startup digest (verifying contact)",
                            status=LeadStatus.RETRYING_CONTACT,
                        )
                        lead_id = str(lead.id)
                        lead_status = lead.status

            return UnlockedStartupContact(
                startup_id=str(startup.id),
                company_name=startup.company_name,
                domain=startup.domain,
                unlocked=True,
                contact_name=contact.full_name if contact else None,
                contact_role=contact.role_title if contact else None,
                contact_email=contact.contact_email if contact else None,
                email_source=contact.email_source if contact else None,
                lead_id=lead_id,
                lead_status=lead_status,
            )

    async def get_public_referral_offer(self, code: str) -> PublicReferralOffer:
        """Inspect a referral code publicly for ?ref=CODE landing page banners."""
        cleaned = code.strip().upper()
        async with self._sessions.acquire() as session:
            owner = await GrowthRepository(session).get_user_by_referral_code(cleaned)
        valid = owner is not None
        days = self._referee_bonus_days
        return PublicReferralOffer(
            code=cleaned,
            valid=valid,
            referee_bonus_days=days if valid else 0,
            referrer_bonus_days=self._referrer_bonus_days if valid else 0,
            headline=(
                f"Invite active: get {days} free days when you create your workspace."
                if valid
                else "Referral code not found."
            ),
        )

    async def get_referral_info(self, *, user_id: uuid.UUID) -> ReferralInfoResponse:
        """Return user's referral deep link, bonus-day balance, and redemption history."""
        async with self._sessions.acquire() as session:
            user, redemptions, has_redeemed = await GrowthRepository(session).get_referral_summary(
                user_id
            )
            code = user.referral_code or ""
            bonus_balance = int(user.bonus_days_balance or 0)
            items = [
                ReferralRedemptionItem(
                    referral_code=r.referral_code,
                    bonus_days_earned=r.referrer_bonus_days,
                    status=r.status,
                    redeemed_at=r.created_at,
                )
                for r in redemptions
            ]
        return ReferralInfoResponse(
            referral_code=code,
            referral_url=f"{self._frontend_url}/?ref={code}",
            bonus_days_balance=bonus_balance,
            referrer_bonus_days=self._referrer_bonus_days,
            referee_bonus_days=self._referee_bonus_days,
            affiliate_commission_pct=self._affiliate_pct,
            referrals_count=len(items),
            has_redeemed_referral=has_redeemed,
            recent_referrals=items,
        )

    async def redeem_referral(
        self,
        *,
        referee_user_id: uuid.UUID,
        referral_code: str,
        ip_address: str | None = None,
    ) -> ReferralRedeemResult:
        """Redeem a referral code for the authenticated user."""
        async with self._sessions.acquire() as session:
            try:
                status_str, r_days, e_days, balance = await GrowthRepository(
                    session
                ).redeem_referral_code(
                    referee_user_id=referee_user_id,
                    referral_code=referral_code,
                    referrer_bonus_days=self._referrer_bonus_days,
                    referee_bonus_days=self._referee_bonus_days,
                    ip_address=ip_address,
                )
            except ValueError as exc:
                raise GrowthServiceError(str(exc)) from exc

        return ReferralRedeemResult(
            status=status_str,
            referral_code=referral_code.strip().upper(),
            referee_bonus_days=e_days,
            referrer_bonus_days=r_days,
            bonus_days_balance=balance,
        )

    async def get_reply_receipt(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        window_days: int = 30,
        now: datetime | None = None,
    ) -> ReplyReceiptCard:
        """Compute anonymized one-tap Reply Receipt metrics for the active workspace."""
        async with self._sessions.acquire() as session:
            workspace, _ = await WorkspaceRepository(session).get_workspace_with_user(
                user_id, workspace_id
            )
            mode = WorkspaceMode(workspace.mode)
            sent_count, reply_count, active_days, top_slug = await GrowthRepository(
                session
            ).get_reply_receipt_metrics(
                user_id=user_id,
                workspace_id=workspace_id,
                window_days=window_days,
                now=now,
            )
            top_name: str | None = None
            if top_slug:
                cfg = await EmailTypeRepository(session).get_playbook(
                    user_id=user_id,
                    workspace_id=workspace_id,
                    slug=top_slug,
                )
                top_name = cfg.name

        return build_reply_receipt_card(
            emails_sent=sent_count,
            replies_received=reply_count,
            window_days=active_days,
            workspace_mode=mode,
            top_playbook_name=top_name,
            now=now,
        )
