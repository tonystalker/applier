"""4-Case Gmail Inbox Watcher, Bounce Recovery & Manual-Send Social Fallback engine."""

from __future__ import annotations

import json
import re
import uuid
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol, runtime_checkable

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from redis.asyncio import Redis

from app.adapters.registry import AdapterRegistry
from app.agents.profile_manager import AsyncSessionProvider
from app.core.config import Settings
from app.core.crypto import TokenCipher
from app.core.logging import bind_request_context, clear_request_context, get_logger
from app.db.models import (
    EmailThread,
    Lead,
    SentEmail,
    SharedContact,
    SharedStartup,
    User,
    Workspace,
)
from app.db.repositories import (
    ApplicationLedgerRepository,
    OAuthCredentialRepository,
    SharedStartupRepository,
    UserRuleRepository,
)
from app.domain.channels import ChannelType, OutboundCard
from app.domain.discovery import infer_employee_band
from app.domain.drafting import HITLReviewOutcome, sanitize_plain_body
from app.domain.enums import EmployeeBand, OAuthProvider, WorkspaceMode
from app.domain.inbox_watcher import (
    InboxClassificationResult,
    InboxEventCase,
    InboxMessageSnapshot,
    InboxWatcherRunSummary,
    SocialFallbackDM,
    build_bounce_no_replacement_card,
    build_reply_prep_card,
    build_social_fallback_card,
    classify_inbox_message_deterministic,
    compute_ooo_followup_at,
    extract_ooo_return_date,
    is_known_sent_message,
)
from app.memory.distiller import OpenAICompatibleJSONClient, StructuredJSONClient
from app.memory.store import TenantMemoryStore
from app.services.channel_identity import ChannelIdentityStore
from app.services.contact_waterfall import ContactWaterfallService
from app.services.gmail_sender import (
    GmailAPIClient,
    GmailAuthRevokedError,
    GmailCredentialsMissingError,
    GmailHistoryExpiredError,
    GmailSenderError,
    parse_gmail_message,
)
from app.services.reply_prep import ReplyBriefActionHandler, ReplyPrepService
from app.services.send_queue import JitteredSendQueueService

logger = get_logger(__name__)

_THREAD_LOCK_TTL_SECONDS = 120
_SOCIAL_SENT_TTL_SECONDS = 90 * 24 * 3600
_HISTORY_ID_TTL_SECONDS = 30 * 24 * 3600

_INBOX_CLASSIFIER_SYSTEM_PROMPT = """You classify an email message inside a cold outreach thread \
into one of 3 categories:
- "FOUNDER_REPLY": A real human reply (positive, neutral, question, or polite rejection).
- "OOO_PAUSED": An automated Out-of-Office / vacation / parental leave auto-reply.
- "BOUNCED": A delivery failure / bounce / address-not-found notification.

Return ONLY valid JSON:
{
  "case": "FOUNDER_REPLY" | "OOO_PAUSED" | "BOUNCED",
  "ooo_return_date_iso": "<YYYY-MM-DD if OOO return date is stated, else null>",
  "reason": "<short explanation>"
}"""


@runtime_checkable
class BounceDraftPresenter(Protocol):
    """Protocol matching OutreachHITLChannelBridge.present_lead_for_review."""

    async def present_lead_for_review(
        self,
        *,
        user_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        lead_id: uuid.UUID | str,
        channel: ChannelType,
        chat_id: str,
        channel_thread_id: str | None = None,
        external_team_id: str | None = None,
        email_type_slug: str | None = None,
    ) -> HITLReviewOutcome: ...


class _LLMInboxClassification(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case: InboxEventCase
    ooo_return_date_iso: str | None = None
    reason: str = Field(default="llm_classified", max_length=300)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _strip_code_fences(raw: str) -> str:
    cleaned = raw.strip()
    match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", cleaned, flags=re.DOTALL | re.IGNORECASE)
    if match:
        return match.group(1).strip()
    return cleaned


def _history_key(user_id: str, account_email: str, *, key_prefix: str = "") -> str:
    return f"{key_prefix}inbox_watcher:history_id:{user_id}:{account_email.strip().lower()}"


def _thread_lock_key(thread_id: str, *, key_prefix: str = "") -> str:
    return f"{key_prefix}inbox_watcher:lock:{thread_id}"


def _social_sent_key(thread_id: str, contact_email: str, *, key_prefix: str = "") -> str:
    return f"{key_prefix}social_fallback:sent:{thread_id}:{contact_email.strip().lower()}"


class GmailInboxWatcherService:
    """Polls Gmail threads and handles Reply, Manual Takeover, OOO, Bounce & Social Fallback."""

    def __init__(
        self,
        *,
        session_provider: AsyncSessionProvider,
        memory_store: TenantMemoryStore,
        gmail_client: GmailAPIClient,
        send_queue: JitteredSendQueueService,
        reply_prep: ReplyPrepService,
        contact_waterfall: ContactWaterfallService,
        cipher: TokenCipher,
        redis_client: Redis | None = None,
        adapters: AdapterRegistry | None = None,
        identity_store: ChannelIdentityStore | None = None,
        reply_brief_handler: ReplyBriefActionHandler | None = None,
        draft_presenter: BounceDraftPresenter | None = None,
        llm_client: StructuredJSONClient | None = None,
        saturation_cap: int = 3,
        saturation_window_days: int = 14,
        social_fallback_delay_days: int = 2,
        ooo_default_pause_days: int = 7,
        workspace_mode: WorkspaceMode | None = None,
        key_prefix: str = "",
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._sessions = session_provider
        self._memory = memory_store
        self._gmail = gmail_client
        self._send_queue = send_queue
        self._reply_prep = reply_prep
        self._waterfall = contact_waterfall
        self._cipher = cipher
        self._redis = redis_client
        self._adapters = adapters
        self._identity_store = identity_store
        self._reply_brief_handler = reply_brief_handler
        self._draft_presenter = draft_presenter
        self._llm = llm_client
        self._saturation_cap = saturation_cap
        self._saturation_window_days = saturation_window_days
        self._social_fallback_delay_days = social_fallback_delay_days
        self._ooo_default_pause_days = ooo_default_pause_days
        self._workspace_mode = workspace_mode
        self._prefix = key_prefix
        self._clock = clock or (lambda: datetime.now(UTC))
        self._in_memory_social_sent: set[tuple[str, str]] = set()

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        session_provider: AsyncSessionProvider,
        memory_store: TenantMemoryStore,
        gmail_client: GmailAPIClient,
        send_queue: JitteredSendQueueService,
        reply_prep: ReplyPrepService,
        contact_waterfall: ContactWaterfallService | None = None,
        redis_client: Redis | None = None,
        adapters: AdapterRegistry | None = None,
        identity_store: ChannelIdentityStore | None = None,
        reply_brief_handler: ReplyBriefActionHandler | None = None,
        draft_presenter: BounceDraftPresenter | None = None,
        http_client: httpx.AsyncClient | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> GmailInboxWatcherService:
        """Build GmailInboxWatcherService wired to `router_model` from Settings."""
        api_key = settings.openai_api_key.get_secret_value() if settings.openai_api_key else None
        llm_client: StructuredJSONClient | None = None
        if api_key and api_key.strip():
            llm_client = OpenAICompatibleJSONClient(
                api_key=api_key,
                model=settings.router_model,
                base_url=settings.openai_base_url,
                http_client=http_client,
                timeout_seconds=20.0,
            )
        return cls(
            session_provider=session_provider,
            memory_store=memory_store,
            gmail_client=gmail_client,
            send_queue=send_queue,
            reply_prep=reply_prep,
            contact_waterfall=contact_waterfall
            or ContactWaterfallService.from_settings(settings, http_client=http_client),
            cipher=TokenCipher.from_settings(settings),
            redis_client=redis_client,
            adapters=adapters,
            identity_store=identity_store,
            reply_brief_handler=reply_brief_handler,
            draft_presenter=draft_presenter,
            llm_client=llm_client,
            saturation_cap=settings.founder_saturation_cap,
            saturation_window_days=settings.founder_saturation_window_days,
            social_fallback_delay_days=settings.social_fallback_delay_days,
            ooo_default_pause_days=settings.ooo_default_pause_days,
            workspace_mode=settings.allowed_workspace_mode,
            key_prefix=settings.redis_key_prefix,
            clock=clock,
        )

    async def _push_card(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        card_factory: Callable[[ChannelType, str, str | None], OutboundCard],
    ) -> bool:
        if self._identity_store is None or self._adapters is None:
            return False
        preferred = await self._identity_store.get_preferred_chat(
            str(user_id),
            workspace_id=str(workspace_id),
        )
        if preferred is None or not self._adapters.has(preferred.channel):
            logger.warning(
                "inbox_watcher_no_preferred_chat",
                user_id=str(user_id),
                workspace_id=str(workspace_id),
            )
            return False

        bot_token: str | None = None
        if preferred.channel == ChannelType.SLACK and preferred.external_team_id:
            bot_token = await self._identity_store.get_slack_bot_token(preferred.external_team_id)

        card = card_factory(preferred.channel, preferred.chat_id, preferred.external_team_id)
        adapter = self._adapters.get(preferred.channel)
        await adapter.send_card(card, bot_token=bot_token)
        return True

    async def _classify_with_llm(
        self,
        msg: InboxMessageSnapshot,
        *,
        reference_dt: datetime,
        timezone_name: str,
    ) -> InboxClassificationResult:
        if self._llm is None:
            return InboxClassificationResult(
                case=InboxEventCase.FOUNDER_REPLY,
                reason="default_external_reply",
                confidence=0.85,
                used_llm=False,
            )

        user_prompt = (
            f"From: {msg.sender_name} <{msg.sender_email}>\n"
            f"Subject: {msg.subject}\n"
            f"Headers: {json.dumps(msg.headers)[:500]}\n"
            f"Reference Date (UTC): {reference_dt.date().isoformat()}\n"
            f"Body:\n{sanitize_plain_body(msg.plain_body or msg.snippet)[:1200]}"
        )
        try:
            raw = await self._llm.complete_json(
                system_prompt=_INBOX_CLASSIFIER_SYSTEM_PROMPT,
                user_prompt=user_prompt,
            )
            parsed = _LLMInboxClassification.model_validate(json.loads(_strip_code_fences(raw)))
            if parsed.case == InboxEventCase.USER_MANUAL_REPLY:
                # USER_MANUAL_REPLY is only authoritative via deterministic From + ledger check.
                return InboxClassificationResult(
                    case=InboxEventCase.FOUNDER_REPLY,
                    reason="llm_fallback_external_reply",
                    used_llm=True,
                )
            return_dt: datetime | None = None
            if parsed.case == InboxEventCase.OOO_PAUSED:
                if parsed.ooo_return_date_iso:
                    return_dt = extract_ooo_return_date(
                        parsed.ooo_return_date_iso,
                        reference_dt=reference_dt,
                        timezone_name=timezone_name,
                    )
                if return_dt is None:
                    return_dt = extract_ooo_return_date(
                        f"{msg.subject}\n{msg.plain_body or msg.snippet}",
                        reference_dt=reference_dt,
                        timezone_name=timezone_name,
                    )
            return InboxClassificationResult(
                case=parsed.case,
                reason=parsed.reason,
                ooo_return_date=return_dt,
                confidence=0.9,
                used_llm=True,
            )
        except (ValueError, ValidationError, Exception) as exc:
            logger.warning(
                "inbox_watcher_llm_classifier_fallback",
                gmail_message_id=msg.gmail_message_id,
                error_type=type(exc).__name__,
            )
            return InboxClassificationResult(
                case=InboxEventCase.FOUNDER_REPLY,
                reason="llm_error_default_reply",
                confidence=0.7,
                used_llm=False,
            )

    @staticmethod
    def _extract_unseen_messages(
        raw_thread: dict[str, Any],
        *,
        last_checked_msg_id: str | None,
        known_sent_message_ids: set[str],
        known_sent_rfc_ids: set[str],
    ) -> tuple[list[InboxMessageSnapshot], str | None]:
        raw_messages = raw_thread.get("messages")
        if not isinstance(raw_messages, list) or not raw_messages:
            return [], None

        dict_messages = [m for m in raw_messages if isinstance(m, dict)]
        if not dict_messages:
            return [], None

        # Slice after last_checked_msg_id on raw messages BEFORE filtering DRAFT/TRASH
        # so trashing a previously checked message never replays earlier thread messages.
        sliced_raw = dict_messages
        if last_checked_msg_id:
            for idx, raw_msg in enumerate(dict_messages):
                if str(raw_msg.get("id") or "").strip() == last_checked_msg_id:
                    sliced_raw = dict_messages[idx + 1 :]
                    break

        all_valid_ids = [
            str(m.get("id") or "").strip()
            for m in dict_messages
            if not ({"DRAFT", "TRASH"} & {str(lbl).upper() for lbl in (m.get("labelIds") or [])})
            and str(m.get("id") or "").strip()
        ]
        latest_msg_id = all_valid_ids[-1] if all_valid_ids else last_checked_msg_id

        snapshots: list[InboxMessageSnapshot] = []
        for raw_msg in sliced_raw:
            labels = {str(lbl).upper() for lbl in (raw_msg.get("labelIds") or [])}
            if "DRAFT" in labels or "TRASH" in labels:
                continue
            try:
                snapshots.append(parse_gmail_message(raw_msg))
            except ValueError:
                continue

        if not snapshots:
            return [], latest_msg_id

        unseen = [
            snap
            for snap in snapshots
            if not is_known_sent_message(
                snap,
                known_sent_message_ids=known_sent_message_ids,
                known_sent_rfc_ids=known_sent_rfc_ids,
            )
        ]
        return unseen, latest_msg_id

    @staticmethod
    def _match_contact(
        startup: SharedStartup,
        *,
        contact_email: str,
        lead_contact_id: uuid.UUID | None,
    ) -> SharedContact | None:
        normalized = contact_email.strip().lower()
        for contact in startup.contacts:
            if contact.contact_email.strip().lower() == normalized:
                return contact
        if lead_contact_id is not None:
            for contact in startup.contacts:
                if contact.id == lead_contact_id:
                    return contact
        return None

    async def _resolve_bounce_replacement_contact(
        self,
        *,
        startup_repo: SharedStartupRepository,
        startup: SharedStartup,
        user_id: uuid.UUID,
        lead_id: uuid.UUID,
        mode: WorkspaceMode,
        excluded_emails: set[str],
        now: datetime,
    ) -> SharedContact | None:
        blocked = {e.strip().lower() for e in excluded_emails if e}
        emp_band = EmployeeBand(startup.employee_band) if startup.employee_band else None
        if emp_band is None and isinstance(startup.raw_metadata, dict):
            raw_count = startup.raw_metadata.get("employee_count")
            emp_band = infer_employee_band(
                employee_count=int(raw_count) if isinstance(raw_count, int) else None,
                funding_stage=startup.funding_stage,
            )

        for _ in range(3):
            outcome, contact = await self._waterfall.resolve_contact_for_startup(
                startup_repo=startup_repo,
                startup_id=startup.id,
                domain=startup.domain,
                company_name=startup.company_name,
                website_url=startup.website_url,
                employee_band=emp_band,
                mode=mode,
                excluded_emails=blocked,
                now=now,
            )
            if not outcome.resolved or contact is None:
                return None

            reserved, _ = await startup_repo.try_reserve_founder_match(
                contact_id=contact.id,
                contact_email=contact.contact_email,
                user_id=user_id,
                lead_id=lead_id,
                max_matches=self._saturation_cap,
                window_days=self._saturation_window_days,
                matched_at=now,
            )
            if reserved:
                return contact
            blocked.add(contact.contact_email.strip().lower())
        return None

    async def _handle_founder_reply(
        self,
        *,
        thread: EmailThread,
        startup: SharedStartup,
        contact: SharedContact | None,
        workspace: Workspace,
        history: list[SentEmail],
        inbound_msg: InboxMessageSnapshot,
        latest_msg_id: str,
        now: datetime,
    ) -> None:
        async with self._sessions.acquire() as session:
            await ApplicationLedgerRepository(session).mark_thread_replied(
                user_id=thread.user_id,
                workspace_id=thread.workspace_id,
                thread_id=thread.id,
                last_checked_msg_id=latest_msg_id,
            )
            sql_rules = await UserRuleRepository(session).get_rules(
                user_id=thread.user_id,
                workspace_id=thread.workspace_id,
            )

        await self._send_queue.cancel_pending_followups_for_thread(
            str(thread.id),
            reason="founder_reply",
        )

        profile = await self._memory.get_profile(
            user_id=str(thread.user_id),
            workspace_id=str(thread.workspace_id),
        )
        merged_rules = dict(profile.writing_rules)
        merged_rules.update(sql_rules)

        brief = await self._reply_prep.generate_brief(
            user_id=thread.user_id,
            thread=thread,
            startup=startup,
            contact=contact,
            profile=profile,
            rules=merged_rules,
            mode=WorkspaceMode(workspace.mode),
            timezone_name=workspace.timezone,
            inbound_msg=inbound_msg,
            now=now,
        )

        if self._reply_brief_handler is not None:
            active_contact = thread.contact_email.strip().lower()
            contact_history = [
                item for item in history if item.recipient_email.strip().lower() == active_contact
            ] or history
            await self._reply_brief_handler.store_brief_drafts(
                user_id=thread.user_id,
                workspace_id=thread.workspace_id,
                brief=brief,
                inbound_msg=inbound_msg,
                history=contact_history,
            )

        await self._push_card(
            user_id=thread.user_id,
            workspace_id=thread.workspace_id,
            card_factory=lambda ch, chat_id, team_id: build_reply_prep_card(
                brief,
                channel=ch,
                chat_id=chat_id,
                external_team_id=team_id,
            ),
        )

    async def _handle_manual_takeover(
        self,
        *,
        thread: EmailThread,
        latest_msg_id: str,
    ) -> None:
        async with self._sessions.acquire() as session:
            await ApplicationLedgerRepository(session).mark_thread_user_handling(
                user_id=thread.user_id,
                workspace_id=thread.workspace_id,
                thread_id=thread.id,
                last_checked_msg_id=latest_msg_id,
            )
        await self._send_queue.cancel_pending_followups_for_thread(
            str(thread.id),
            reason="user_manual_reply",
        )
        logger.info(
            "inbox_watcher_manual_takeover",
            thread_id=str(thread.id),
            gmail_thread_id=thread.gmail_thread_id,
        )

    async def _handle_ooo_paused(
        self,
        *,
        thread: EmailThread,
        workspace: Workspace,
        inbound_msg: InboxMessageSnapshot,
        classification: InboxClassificationResult,
        latest_msg_id: str,
        now: datetime,
    ) -> None:
        ref = inbound_msg.internal_date or now
        return_date = classification.ooo_return_date
        if return_date is None and self._llm is not None:
            llm_res = await self._classify_with_llm(
                inbound_msg,
                reference_dt=ref,
                timezone_name=workspace.timezone,
            )
            return_date = llm_res.ooo_return_date

        if return_date is None:
            return_date = _ensure_utc(ref) + timedelta(days=self._ooo_default_pause_days)

        next_followup_at = compute_ooo_followup_at(return_date, offset_days=1)
        async with self._sessions.acquire() as session:
            await ApplicationLedgerRepository(session).mark_thread_ooo_paused(
                user_id=thread.user_id,
                workspace_id=thread.workspace_id,
                thread_id=thread.id,
                return_date=return_date,
                next_followup_at=next_followup_at,
                last_checked_msg_id=latest_msg_id,
            )
        await self._send_queue.cancel_pending_followups_for_thread(
            str(thread.id),
            reason="ooo_paused",
        )
        logger.info(
            "inbox_watcher_ooo_paused",
            thread_id=str(thread.id),
            return_date=return_date.isoformat(),
            next_followup_at=next_followup_at.isoformat(),
        )

    async def _handle_bounce(
        self,
        *,
        thread: EmailThread,
        lead: Lead,
        startup: SharedStartup,
        workspace: Workspace,
        history: list[SentEmail],
        classification: InboxClassificationResult,
        latest_msg_id: str,
        now: datetime,
    ) -> bool:
        bounced_emails: set[str] = {thread.contact_email.strip().lower()}
        for failed in classification.failed_emails:
            if failed and "@" in failed:
                bounced_emails.add(failed.strip().lower())
        sent_recipients = {item.recipient_email.strip().lower() for item in history}
        excluded = bounced_emails | sent_recipients

        new_contact: SharedContact | None = None
        new_lg_thread_id = f"lead_{lead.id}:bounce:{uuid.uuid4().hex[:8]}"

        # Commit bounce invalidation first so external waterfall failures cannot roll it back.
        async with self._sessions.acquire() as session:
            ledger = ApplicationLedgerRepository(session)
            startup_repo = SharedStartupRepository(session)

            await ledger.mark_thread_bounced(
                user_id=thread.user_id,
                workspace_id=thread.workspace_id,
                thread_id=thread.id,
                last_checked_msg_id=latest_msg_id,
            )
            for bounced_addr in bounced_emails:
                await startup_repo.mark_contact_bounced(bounced_addr)

            refreshed_startup = await startup_repo.get_startup_by_id(startup.id) or startup

        await self._send_queue.cancel_pending_followups_for_thread(
            str(thread.id),
            reason="bounced",
        )

        async with self._sessions.acquire() as session:
            ledger = ApplicationLedgerRepository(session)
            startup_repo = SharedStartupRepository(session)
            new_contact = await self._resolve_bounce_replacement_contact(
                startup_repo=startup_repo,
                startup=refreshed_startup,
                user_id=thread.user_id,
                lead_id=lead.id,
                mode=WorkspaceMode(workspace.mode),
                excluded_emails=excluded,
                now=now,
            )
            if new_contact is not None:
                await ledger.prepare_lead_for_bounce_recovery(
                    user_id=thread.user_id,
                    workspace_id=thread.workspace_id,
                    lead_id=lead.id,
                    new_contact_id=new_contact.id,
                    new_langgraph_thread_id=new_lg_thread_id,
                )

        if new_contact is not None and self._draft_presenter is not None and self._identity_store:
            preferred = await self._identity_store.get_preferred_chat(
                str(thread.user_id),
                workspace_id=str(thread.workspace_id),
            )
            if preferred is not None:
                await self._draft_presenter.present_lead_for_review(
                    user_id=thread.user_id,
                    workspace_id=thread.workspace_id,
                    lead_id=lead.id,
                    channel=preferred.channel,
                    chat_id=preferred.chat_id,
                    external_team_id=preferred.external_team_id,
                    email_type_slug=thread.email_type_slug,
                )
                return True

        if new_contact is not None:
            return True

        await self._push_card(
            user_id=thread.user_id,
            workspace_id=thread.workspace_id,
            card_factory=lambda ch, chat_id, team_id: build_bounce_no_replacement_card(
                thread_id=str(thread.id),
                lead_id=str(lead.id),
                company_name=startup.company_name,
                bounced_email=thread.contact_email,
                channel=ch,
                chat_id=chat_id,
                external_team_id=team_id,
            ),
        )
        return False

    async def _get_user_gmail_email(self, user_id: uuid.UUID) -> str | None:
        async with self._sessions.acquire() as session:
            cred = await OAuthCredentialRepository(session, self._cipher).get_active_credential(
                user_id=user_id,
                provider=OAuthProvider.GOOGLE_GMAIL,
            )
        return cred.account_email.strip().lower() if cred is not None else None

    async def _poll_social_fallbacks(
        self,
        *,
        now: datetime,
        limit: int,
    ) -> tuple[int, int]:
        sent_count = 0
        error_count = 0
        async with self._sessions.acquire() as session:
            candidates = await ApplicationLedgerRepository(session).list_social_fallback_candidates(
                now=now,
                delay_days=self._social_fallback_delay_days,
                limit=limit,
                mode=self._workspace_mode,
            )

        for thread, lead, startup, _ws, _user in candidates:
            tid = str(thread.id)
            contact_email = thread.contact_email.strip().lower()
            skey = _social_sent_key(tid, contact_email, key_prefix=self._prefix)
            if self._redis is not None:
                if await self._redis.exists(skey):
                    continue
            elif (tid, contact_email) in self._in_memory_social_sent:
                continue

            contact = self._match_contact(
                startup,
                contact_email=thread.contact_email,
                lead_contact_id=lead.contact_id,
            )
            proof_cards = await self._memory.list_all_proof_cards(user_id=str(thread.user_id))
            try:
                dm = await self._reply_prep.generate_social_fallback_dm(
                    thread=thread,
                    startup=startup,
                    contact=contact,
                    proof_cards=proof_cards,
                )
                if dm is None:
                    continue

                def _make_social_card(
                    ch: ChannelType,
                    chat_id: str,
                    team_id: str | None,
                    *,
                    payload: SocialFallbackDM = dm,
                ) -> OutboundCard:
                    return build_social_fallback_card(
                        payload,
                        channel=ch,
                        chat_id=chat_id,
                        external_team_id=team_id,
                    )

                delivered = await self._push_card(
                    user_id=thread.user_id,
                    workspace_id=thread.workspace_id,
                    card_factory=_make_social_card,
                )
                if delivered:
                    if self._redis is not None:
                        await self._redis.set(skey, "1", ex=_SOCIAL_SENT_TTL_SECONDS)
                    else:
                        self._in_memory_social_sent.add((tid, contact_email))
                    sent_count += 1
            except Exception as exc:
                error_count += 1
                logger.warning(
                    "social_fallback_failed",
                    thread_id=tid,
                    error_type=type(exc).__name__,
                )
        return sent_count, error_count

    async def run_once(
        self,
        *,
        now: datetime | None = None,
        limit: int = 200,
    ) -> InboxWatcherRunSummary:
        """Poll ACTIVE/OOO_PAUSED threads via history.list + threads.get and run Social Fallback."""
        current = _ensure_utc(now or self._clock())
        async with self._sessions.acquire() as session:
            monitored = await ApplicationLedgerRepository(session).list_monitored_threads(
                limit=limit,
                mode=self._workspace_mode,
            )

        summary = InboxWatcherRunSummary()
        by_user: dict[uuid.UUID, list[tuple[EmailThread, Lead, SharedStartup, Workspace, User]]] = (
            defaultdict(list)
        )
        for row in monitored:
            by_user[row[0].user_id].append(row)

        for user_uuid, user_rows in by_user.items():
            account_email = await self._get_user_gmail_email(user_uuid)
            if not account_email:
                continue

            touched_threads: set[str] | None = None
            pending_history_id: str | None = None
            hkey: str | None = None
            if self._redis is not None:
                hkey = _history_key(str(user_uuid), account_email, key_prefix=self._prefix)
                stored_history_id = await self._redis.get(hkey)
                if stored_history_id:
                    try:
                        touched_threads, latest_hist = await self._gmail.list_history(
                            user_id=user_uuid,
                            start_history_id=str(stored_history_id),
                            account_email=account_email,
                        )
                        summary.history_syncs += 1
                        if latest_hist:
                            pending_history_id = latest_hist
                    except GmailHistoryExpiredError:
                        touched_threads = None
                        try:
                            _, fresh_hist = await self._gmail.get_profile(
                                user_id=user_uuid,
                                account_email=account_email,
                            )
                            if fresh_hist:
                                pending_history_id = fresh_hist
                        except GmailSenderError:
                            pass
                    except (GmailCredentialsMissingError, GmailAuthRevokedError, GmailSenderError):
                        touched_threads = None
                else:
                    try:
                        _, fresh_hist = await self._gmail.get_profile(
                            user_id=user_uuid,
                            account_email=account_email,
                        )
                        if fresh_hist:
                            pending_history_id = fresh_hist
                    except GmailSenderError:
                        pass

            user_had_incomplete_poll = False
            for thread, lead, startup, workspace, _user in user_rows:
                tid = str(thread.id)
                lock_key = _thread_lock_key(tid, key_prefix=self._prefix)
                if self._redis is not None:
                    acquired = await self._redis.set(
                        lock_key, "1", nx=True, ex=_THREAD_LOCK_TTL_SECONDS
                    )
                    if not acquired:
                        if touched_threads is None or thread.gmail_thread_id in touched_threads:
                            user_had_incomplete_poll = True
                        continue

                bind_request_context(
                    user_id=str(thread.user_id),
                    workspace_id=str(thread.workspace_id),
                )
                try:
                    # Skip threads untouched by history.list unless never checked before.
                    if (
                        touched_threads is not None
                        and thread.gmail_thread_id not in touched_threads
                        and thread.last_checked_msg_id is not None
                    ):
                        # Still check OOO resume if return_date + 1 day arrived.
                        if (
                            thread.status == "OOO_PAUSED"
                            and thread.next_followup_at is not None
                            and _ensure_utc(thread.next_followup_at) <= current
                        ):
                            async with self._sessions.acquire() as session:
                                await ApplicationLedgerRepository(session).resume_ooo_thread(
                                    user_id=thread.user_id,
                                    workspace_id=thread.workspace_id,
                                    thread_id=thread.id,
                                )
                            summary.ooo_resumed += 1
                        continue

                    summary.threads_polled += 1
                    raw_thread = await self._gmail.get_thread(
                        user_id=user_uuid,
                        gmail_thread_id=thread.gmail_thread_id,
                        account_email=account_email,
                        fmt="full",
                    )

                    history = sorted(
                        thread.sent_emails,
                        key=lambda item: (item.sequence_step, item.sent_at),
                    )
                    known_gm_ids = {item.gmail_message_id for item in history}
                    known_rfc_ids = {item.rfc_message_id_header for item in history}

                    unseen, latest_msg_id = self._extract_unseen_messages(
                        raw_thread,
                        last_checked_msg_id=thread.last_checked_msg_id,
                        known_sent_message_ids=known_gm_ids,
                        known_sent_rfc_ids=known_rfc_ids,
                    )

                    if not unseen:
                        if latest_msg_id and latest_msg_id != thread.last_checked_msg_id:
                            async with self._sessions.acquire() as session:
                                await ApplicationLedgerRepository(
                                    session
                                ).update_thread_last_checked(
                                    user_id=thread.user_id,
                                    workspace_id=thread.workspace_id,
                                    thread_id=thread.id,
                                    last_checked_msg_id=latest_msg_id,
                                )
                        if (
                            thread.status == "OOO_PAUSED"
                            and thread.next_followup_at is not None
                            and _ensure_utc(thread.next_followup_at) <= current
                        ):
                            async with self._sessions.acquire() as session:
                                await ApplicationLedgerRepository(session).resume_ooo_thread(
                                    user_id=thread.user_id,
                                    workspace_id=thread.workspace_id,
                                    thread_id=thread.id,
                                )
                            summary.ooo_resumed += 1
                        continue

                    assert latest_msg_id is not None
                    classified_pairs: list[
                        tuple[InboxMessageSnapshot, InboxClassificationResult]
                    ] = []
                    for msg in unseen:
                        det = classify_inbox_message_deterministic(
                            msg,
                            user_gmail_address=account_email,
                            known_sent_message_ids=known_gm_ids,
                            known_sent_rfc_ids=known_rfc_ids,
                            reference_dt=current,
                            timezone_name=workspace.timezone,
                        )
                        if det is None:
                            det = await self._classify_with_llm(
                                msg,
                                reference_dt=msg.internal_date or current,
                                timezone_name=workspace.timezone,
                            )
                        classified_pairs.append((msg, det))

                    # Prioritize highest-signal event in the batch:
                    # FOUNDER_REPLY > BOUNCED > USER_MANUAL_REPLY > OOO_PAUSED,
                    # except if USER_MANUAL_REPLY arrived chronologically AFTER FOUNDER_REPLY
                    # (meaning the user already manually replied to the founder).
                    priority = {
                        InboxEventCase.FOUNDER_REPLY: 4,
                        InboxEventCase.BOUNCED: 3,
                        InboxEventCase.USER_MANUAL_REPLY: 2,
                        InboxEventCase.OOO_PAUSED: 1,
                    }
                    winning_msg, winning_cls = max(
                        classified_pairs,
                        key=lambda item: priority[item[1].case],
                    )
                    if winning_cls.case == InboxEventCase.FOUNDER_REPLY:
                        last_founder_idx = max(
                            i
                            for i, (_, c) in enumerate(classified_pairs)
                            if c.case == InboxEventCase.FOUNDER_REPLY
                        )
                        manual_indices = [
                            i
                            for i, (_, c) in enumerate(classified_pairs)
                            if c.case == InboxEventCase.USER_MANUAL_REPLY
                        ]
                        if manual_indices and max(manual_indices) > last_founder_idx:
                            winning_msg, winning_cls = classified_pairs[max(manual_indices)]

                    if winning_cls.case == InboxEventCase.FOUNDER_REPLY:
                        contact = self._match_contact(
                            startup,
                            contact_email=thread.contact_email,
                            lead_contact_id=lead.contact_id,
                        )
                        await self._handle_founder_reply(
                            thread=thread,
                            startup=startup,
                            contact=contact,
                            workspace=workspace,
                            history=history,
                            inbound_msg=winning_msg,
                            latest_msg_id=latest_msg_id,
                            now=current,
                        )
                        summary.founder_replies += 1
                    elif winning_cls.case == InboxEventCase.USER_MANUAL_REPLY:
                        await self._handle_manual_takeover(
                            thread=thread,
                            latest_msg_id=latest_msg_id,
                        )
                        summary.manual_takeovers += 1
                    elif winning_cls.case == InboxEventCase.OOO_PAUSED:
                        await self._handle_ooo_paused(
                            thread=thread,
                            workspace=workspace,
                            inbound_msg=winning_msg,
                            classification=winning_cls,
                            latest_msg_id=latest_msg_id,
                            now=current,
                        )
                        summary.ooo_paused += 1
                    elif winning_cls.case == InboxEventCase.BOUNCED:
                        recovered = await self._handle_bounce(
                            thread=thread,
                            lead=lead,
                            startup=startup,
                            workspace=workspace,
                            history=history,
                            classification=winning_cls,
                            latest_msg_id=latest_msg_id,
                            now=current,
                        )
                        summary.bounces_detected += 1
                        if recovered:
                            summary.bounces_recovered += 1
                except (
                    GmailCredentialsMissingError,
                    GmailAuthRevokedError,
                    GmailSenderError,
                ) as exc:
                    user_had_incomplete_poll = True
                    summary.errors += 1
                    logger.warning(
                        "inbox_watcher_gmail_error",
                        thread_id=tid,
                        error_type=type(exc).__name__,
                    )
                except Exception as exc:
                    user_had_incomplete_poll = True
                    summary.errors += 1
                    logger.exception(
                        "inbox_watcher_thread_error",
                        thread_id=tid,
                        error_type=type(exc).__name__,
                    )
                finally:
                    if self._redis is not None:
                        await self._redis.delete(lock_key)
                    clear_request_context()

            if (
                self._redis is not None
                and hkey is not None
                and pending_history_id is not None
                and not user_had_incomplete_poll
            ):
                await self._redis.set(hkey, pending_history_id, ex=_HISTORY_ID_TTL_SECONDS)

        social_sent, social_errors = await self._poll_social_fallbacks(
            now=current,
            limit=limit,
        )
        summary.social_fallbacks_sent += social_sent
        summary.errors += social_errors
        return summary
