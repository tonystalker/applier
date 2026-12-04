"""60-second Reply Prep Brief generator, one-tap reply handler & 2-line Social Fallback DM."""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Callable
from datetime import UTC, datetime

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from redis.asyncio import Redis

from app.agents.profile_manager import AsyncSessionProvider
from app.core.config import Settings
from app.core.logging import get_logger
from app.db.models import EmailThread, SentEmail, SharedContact, SharedStartup
from app.db.repositories import ApplicationLedgerRepository, TenantAccessError
from app.domain.channels import NormalizedInboundEvent, OutboundCard
from app.domain.drafting import (
    apply_programmatic_signoff,
    filter_highlighted_phrases,
    sanitize_plain_body,
)
from app.domain.email_dispatch import (
    build_references_header,
    format_reply_subject,
    generate_rfc_message_id,
)
from app.domain.enums import RuleCategory, WorkspaceMode
from app.domain.inbox_watcher import (
    CalendarSlot,
    InboxMessageSnapshot,
    ReplyBriefActionId,
    ReplyDraftSuggestion,
    ReplyPrepBrief,
    ReplySentiment,
    SocialFallbackDM,
    normalize_linkedin_profile_url,
    normalize_x_profile_url,
)
from app.domain.memory import ProofCardSchema, UserProfileSchema
from app.memory.distiller import OpenAICompatibleJSONClient, StructuredJSONClient
from app.memory.store import TenantMemoryStore
from app.services.calendar_service import GoogleCalendarService
from app.services.gmail_sender import (
    GmailAPIClient,
    GmailAuthRevokedError,
    GmailCredentialsMissingError,
    GmailSenderError,
)

logger = get_logger(__name__)

_REPLY_BRIEF_ACTION_IDS = frozenset(item.value for item in ReplyBriefActionId)
_PENDING_REPLY_TTL_SECONDS = 7 * 24 * 3600

_REPLY_PREP_SYSTEM_PROMPT = """You generate a crisp 60-Second Reply Prep Brief when a founder or \
prospect replies to cold outreach.

Return ONLY valid JSON:
{
  "sentiment": "POSITIVE" | "NEUTRAL" | "REJECTION",
  "company_summary": "<1-2 concise sentences on what the company builds>",
  "latest_news_or_funding": "<1 concise sentence on latest funding/launch/signal>",
  "founder_context": "<1 concise sentence on founder role and any public posts/links>",
  "likely_questions": ["<q1>", "<q2>", "<q3>"],
  "suggested_replies": [
    {
      "label": "<short label e.g. Book 15-min Intro>",
      "plain_body": "<concise 2-4 line plain-text reply including free calendar slots, NO sign-off>"
    },
    {
      "label": "<short label e.g. Async Context + Slots>",
      "plain_body": "<concise 2-4 line plain-text reply including free calendar slots, NO sign-off>"
    }
  ]
}

Rules:
- Keep every field concrete and scannable in under 60 seconds.
- `plain_body` MUST be 100% plain text (no HTML, no Markdown, no sign-off)."""

_SOCIAL_DM_SYSTEM_PROMPT = """Write a crisp 2-line LinkedIn or X DM follow-up after an unanswered \
cold email and Follow-Up #1.

Return ONLY valid JSON:
{
  "dm_text": "<exactly 1-2 short conversational lines, plain text, no hashtags or emojis spam>"
}"""


class _ReplyDraftLLMItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1, max_length=120)
    plain_body: str = Field(min_length=5, max_length=2000)
    subject: str | None = None
    highlighted_phrases: list[str] = Field(default_factory=list)


class _ReplyPrepLLMOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sentiment: ReplySentiment = ReplySentiment.POSITIVE
    company_summary: str = Field(min_length=5, max_length=500)
    latest_news_or_funding: str = Field(min_length=3, max_length=400)
    founder_context: str = Field(min_length=3, max_length=400)
    likely_questions: list[str] = Field(min_length=1, max_length=3)
    suggested_replies: list[_ReplyDraftLLMItem] = Field(min_length=1, max_length=2)


class _SocialDMLLMOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dm_text: str = Field(min_length=10, max_length=500)


class PendingReplyDraft(BaseModel):
    """Redis-persisted one-tap reply draft from a Reply Prep Brief card."""

    model_config = ConfigDict(extra="forbid")

    user_id: str
    workspace_id: str
    thread_id: str
    lead_id: str
    company_name: str
    recipient_email: str
    gmail_thread_id: str
    subject: str
    in_reply_to: str
    references_header: str
    plain_body: str


def _strip_code_fences(raw: str) -> str:
    cleaned = raw.strip()
    match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", cleaned, flags=re.DOTALL | re.IGNORECASE)
    if match:
        return match.group(1).strip()
    return cleaned


def _pending_reply_key(thread_id: str, index: int, *, key_prefix: str = "") -> str:
    return f"{key_prefix}reply_brief:draft:{thread_id}:{index}"


def _infer_sentiment_deterministic(text: str) -> ReplySentiment:
    lowered = (text or "").lower()
    rejection_cues = (
        "not interested",
        "no thanks",
        "pass for now",
        "not hiring",
        "no open roles",
        "remove me",
        "unsubscribe",
        "don't have budget",
        "not a fit",
    )
    if any(cue in lowered for cue in rejection_cues):
        return ReplySentiment.REJECTION

    positive_cues = (
        "love to",
        "sounds good",
        "let's chat",
        "lets chat",
        "happy to chat",
        "schedule",
        "calendar",
        "call",
        "meet",
        "send over",
        "this week",
        "next week",
        "interested",
    )
    if any(cue in lowered for cue in positive_cues):
        return ReplySentiment.POSITIVE
    return ReplySentiment.NEUTRAL


def _clamp_two_lines(text: str) -> str:
    lines = [line.strip() for line in sanitize_plain_body(text).splitlines() if line.strip()]
    if not lines:
        return ""
    if len(lines) <= 2:
        return "\n".join(lines)
    return f"{lines[0]}\n{lines[1]}"


class ReplyPrepService:
    """Generates 60-second Reply Prep Briefs (with calendar slots) and 2-line Social DMs."""

    def __init__(
        self,
        *,
        calendar_service: GoogleCalendarService,
        llm_client: StructuredJSONClient | None = None,
    ) -> None:
        self._calendar = calendar_service
        self._llm = llm_client

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        calendar_service: GoogleCalendarService,
        http_client: httpx.AsyncClient | None = None,
    ) -> ReplyPrepService:
        """Build ReplyPrepService wired to `router_model` from Settings."""
        api_key = settings.openai_api_key.get_secret_value() if settings.openai_api_key else None
        llm_client: StructuredJSONClient | None = None
        if api_key and api_key.strip():
            llm_client = OpenAICompatibleJSONClient(
                api_key=api_key,
                model=settings.router_model,
                base_url=settings.openai_base_url,
                http_client=http_client,
                timeout_seconds=25.0,
            )
        return cls(calendar_service=calendar_service, llm_client=llm_client)

    @staticmethod
    def _build_founder_context(
        *,
        founder_name: str,
        contact: SharedContact | None,
        startup: SharedStartup,
    ) -> str:
        role = contact.role_title if contact and contact.role_title else "Decision Maker"
        parts = [f"{founder_name} ({role} at {startup.company_name})"]
        if contact and contact.linkedin_url:
            parts.append(f"LinkedIn: {contact.linkedin_url}")
        if contact and contact.x_handle:
            parts.append(f"X: {contact.x_handle}")
        meta = startup.raw_metadata if isinstance(startup.raw_metadata, dict) else {}
        posts = meta.get("founder_posts") or meta.get("recent_posts")
        if isinstance(posts, list) and posts:
            parts.append(f"Recent post: {str(posts[0])[:140]}")
        elif isinstance(posts, str) and posts.strip():
            parts.append(f"Recent post: {posts.strip()[:140]}")
        return " | ".join(parts)

    def _deterministic_brief(
        self,
        *,
        thread: EmailThread,
        startup: SharedStartup,
        contact: SharedContact | None,
        profile: UserProfileSchema,
        sign_off: str | None,
        mode: WorkspaceMode,
        inbound_msg: InboxMessageSnapshot,
        free_slots: list[CalendarSlot],
        reply_subject: str,
    ) -> ReplyPrepBrief:
        founder_name = (
            inbound_msg.sender_name
            or (contact.full_name if contact else "")
            or thread.contact_email.split("@", 1)[0]
        )
        first_name = founder_name.strip().split()[0] if founder_name.strip() else "there"
        reply_text = sanitize_plain_body(inbound_msg.plain_body or inbound_msg.snippet)
        snippet = reply_text[:260].strip() or "(Empty reply body)"
        sentiment = _infer_sentiment_deterministic(reply_text)

        company_summary = (
            startup.description or f"{startup.company_name} ({startup.website_url})"
        )[:300]
        latest_news = (
            startup.funding_summary
            or (f"Stage: {startup.funding_stage}" if startup.funding_stage else "")
            or (f"Signal: {startup.signal_url}" if startup.signal_url else "")
            or f"Active team at {startup.domain}"
        )[:250]
        founder_context = self._build_founder_context(
            founder_name=founder_name,
            contact=contact,
            startup=startup,
        )

        if mode == WorkspaceMode.PRODUCT_MARKETING:
            questions = [
                f"How does this integrate with {startup.company_name}'s existing stack?",
                "What does pilot onboarding time and pricing look like?",
                "What concrete KPI improvement have similar teams seen?",
            ]
        else:
            questions = [
                f"Which parts of {startup.company_name}'s stack have you shipped in production?",
                "Tell us more about the architecture trade-offs in your proof project.",
                "What is your availability and preferred start timeline?",
            ]

        slot_labels = [slot.display_label for slot in free_slots[:3]]
        slot_line = (
            " or ".join(slot_labels[:2])
            if len(slot_labels) >= 2
            else (slot_labels[0] if slot_labels else "anytime this week")
        )
        alt_slot_line = ", ".join(slot_labels) if slot_labels else "later this week"

        if sentiment == ReplySentiment.REJECTION:
            raw_body_1 = (
                f"Hi {first_name},\n\n"
                f"Totally understand, and I appreciate the quick note back. "
                f"Wishing the {startup.company_name} team a strong quarter ahead."
            )
            raw_body_2 = (
                f"Hi {first_name},\n\n"
                f"Thanks for letting me know! Mind if I check back in next quarter "
                f"as {startup.company_name} scales?"
            )
            label_1 = "Graceful Close"
            label_2 = "Keep Warm Next Qtr"
        else:
            focus = (
                profile.value_proposition
                or profile.resume_summary
                or f"helping {startup.company_name}"
            )[:120].rstrip(".")
            raw_body_1 = (
                f"Hi {first_name},\n\n"
                f"Thanks for getting back to me! Would {slot_line} work for a quick 15-minute chat?"
            )
            raw_body_2 = (
                f"Hi {first_name},\n\n"
                f"Great to hear from you! Happy to walk through {focus} live. "
                f"I'm open {alt_slot_line}; feel free to pick whichever works best."
            )
            label_1 = "Quick 15-Min Slot"
            label_2 = "Context + 3 Slots"

        _, body_1 = apply_programmatic_signoff(raw_body_1, sign_off)
        _, body_2 = apply_programmatic_signoff(raw_body_2, sign_off)

        return ReplyPrepBrief(
            thread_id=str(thread.id),
            lead_id=str(thread.lead_id),
            startup_id=str(thread.startup_id),
            company_name=startup.company_name,
            founder_name=founder_name,
            founder_email=inbound_msg.sender_email or thread.contact_email,
            gmail_thread_id=thread.gmail_thread_id,
            reply_snippet=snippet,
            sentiment=sentiment,
            company_summary=company_summary,
            latest_news_or_funding=latest_news,
            founder_context=founder_context,
            likely_questions=questions,
            free_slots=free_slots,
            suggested_replies=[
                ReplyDraftSuggestion(
                    label=label_1,
                    subject=reply_subject,
                    plain_body=body_1,
                    highlighted_phrases=slot_labels[:2],
                ),
                ReplyDraftSuggestion(
                    label=label_2,
                    subject=reply_subject,
                    plain_body=body_2,
                    highlighted_phrases=slot_labels[:3],
                ),
            ],
        )

    async def generate_brief(
        self,
        *,
        user_id: uuid.UUID,
        thread: EmailThread,
        startup: SharedStartup,
        contact: SharedContact | None,
        profile: UserProfileSchema,
        rules: dict[RuleCategory, str],
        mode: WorkspaceMode,
        timezone_name: str,
        inbound_msg: InboxMessageSnapshot,
        now: datetime | None = None,
    ) -> ReplyPrepBrief:
        """Build a 60-second Reply Prep Brief with live Google Calendar free slots."""
        free_slots = await self._calendar.get_free_slots(
            user_id=user_id,
            timezone_name=timezone_name,
            now=now,
        )
        resolved_sign_off = rules.get(RuleCategory.SIGN_OFF) or profile.sign_off
        reply_subject = format_reply_subject(inbound_msg.subject or thread.subject)

        fallback = self._deterministic_brief(
            thread=thread,
            startup=startup,
            contact=contact,
            profile=profile,
            sign_off=resolved_sign_off,
            mode=mode,
            inbound_msg=inbound_msg,
            free_slots=free_slots,
            reply_subject=reply_subject,
        )
        if self._llm is None:
            return fallback

        slot_summary = "\n".join(f"- {s.display_label}" for s in free_slots) or "- (none)"
        user_prompt = "\n".join(
            [
                f"Startup: {startup.company_name} ({startup.website_url})",
                f"Description: {startup.description or '(none)'}",
                f"Funding / Signal: {startup.funding_summary or startup.funding_stage or '(none)'}",
                f"Founder: {fallback.founder_context}",
                f"Mode: {mode.value}",
                f"Inbound Reply From {fallback.founder_name}: {fallback.reply_snippet}",
                f"Available 30-min Calendar Slots:\n{slot_summary}",
            ]
        )
        try:
            raw_json = await self._llm.complete_json(
                system_prompt=_REPLY_PREP_SYSTEM_PROMPT,
                user_prompt=user_prompt,
            )
            parsed = _ReplyPrepLLMOutput.model_validate(json.loads(_strip_code_fences(raw_json)))
            suggestions: list[ReplyDraftSuggestion] = []
            for s in parsed.suggested_replies[:2]:
                _, signed_body = apply_programmatic_signoff(s.plain_body, resolved_sign_off)
                if not signed_body:
                    continue
                suggestions.append(
                    ReplyDraftSuggestion(
                        label=s.label,
                        subject=reply_subject,
                        plain_body=signed_body,
                        highlighted_phrases=filter_highlighted_phrases(
                            signed_body,
                            [
                                *s.highlighted_phrases,
                                *(slot.display_label for slot in free_slots[:3]),
                            ],
                        ),
                    )
                )
            if not suggestions:
                suggestions = fallback.suggested_replies

            return fallback.model_copy(
                update={
                    "sentiment": parsed.sentiment,
                    "company_summary": sanitize_plain_body(parsed.company_summary),
                    "latest_news_or_funding": sanitize_plain_body(parsed.latest_news_or_funding),
                    "founder_context": sanitize_plain_body(parsed.founder_context),
                    "likely_questions": [
                        sanitize_plain_body(q) for q in parsed.likely_questions[:3]
                    ],
                    "suggested_replies": suggestions,
                }
            )
        except (ValueError, ValidationError, Exception) as exc:
            logger.warning(
                "reply_prep_llm_fallback",
                thread_id=str(thread.id),
                error_type=type(exc).__name__,
            )
            return fallback

    async def generate_social_fallback_dm(
        self,
        *,
        thread: EmailThread,
        startup: SharedStartup,
        contact: SharedContact | None,
        proof_cards: list[ProofCardSchema],
    ) -> SocialFallbackDM | None:
        """Build a ready-to-paste 2-line LinkedIn/X DM with direct profile URL."""
        linkedin_url = normalize_linkedin_profile_url(contact.linkedin_url if contact else None)
        x_url = normalize_x_profile_url(contact.x_handle if contact else None)
        if not linkedin_url and not x_url:
            return None

        if linkedin_url:
            primary_platform: str = "linkedin"
            primary_url = linkedin_url
            sec_platform: str | None = "x" if x_url else None
            sec_url = x_url
        else:
            assert x_url is not None
            primary_platform = "x"
            primary_url = x_url
            sec_platform = None
            sec_url = None

        contact_name = contact.full_name if contact and contact.full_name else thread.contact_email
        first_name = contact_name.strip().split()[0] if contact_name.strip() else "there"

        top_proof: ProofCardSchema | None = None
        used = set(thread.proof_points_used)
        for card in proof_cards:
            if card.proof_id not in used:
                top_proof = card
                break
        if top_proof is None and proof_cards:
            top_proof = proof_cards[0]

        if top_proof is not None:
            headline_clean = top_proof.headline.rstrip(".")
            fallback_dm = (
                f"Hey {first_name}, sent a quick note to your inbox about "
                f"{startup.company_name}.\n"
                f"Sharing my recent work on {headline_clean} ({top_proof.source_url}) "
                "in case email buried it!"
            )
        else:
            fallback_dm = (
                f"Hey {first_name}, floated a quick note to your inbox re: "
                f"{startup.company_name}.\n"
                "Would love to connect briefly here if easier than email."
            )

        dm_text = fallback_dm
        if self._llm is not None:
            prompt = (
                f"Recipient: {contact_name} ({startup.company_name})\n"
                f"Platform: {primary_platform}\n"
                f"Proof: {top_proof.headline if top_proof else 'relevant engineering/growth work'} "
                f"({top_proof.source_url if top_proof else startup.website_url})"
            )
            try:
                raw_json = await self._llm.complete_json(
                    system_prompt=_SOCIAL_DM_SYSTEM_PROMPT,
                    user_prompt=prompt,
                )
                parsed = _SocialDMLLMOutput.model_validate(json.loads(_strip_code_fences(raw_json)))
                candidate = _clamp_two_lines(parsed.dm_text)
                if candidate:
                    dm_text = candidate
            except (ValueError, ValidationError, Exception) as exc:
                logger.warning(
                    "social_fallback_llm_fallback",
                    thread_id=str(thread.id),
                    error_type=type(exc).__name__,
                )

        return SocialFallbackDM(
            thread_id=str(thread.id),
            lead_id=str(thread.lead_id),
            company_name=startup.company_name,
            contact_name=contact_name,
            platform="linkedin" if primary_platform == "linkedin" else "x",
            profile_url=primary_url,
            secondary_platform=(
                "linkedin" if sec_platform == "linkedin" else ("x" if sec_platform == "x" else None)
            ),
            secondary_profile_url=sec_url,
            dm_text=_clamp_two_lines(dm_text),
        )


class ReplyBriefActionHandler:
    """Handles one-tap Reply Prep Brief send buttons (`rep_send_1` / `rep_send_2`)."""

    def __init__(
        self,
        *,
        gmail_client: GmailAPIClient,
        memory_store: TenantMemoryStore,
        session_provider: AsyncSessionProvider,
        redis_client: Redis,
        key_prefix: str = "",
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._gmail = gmail_client
        self._memory = memory_store
        self._sessions = session_provider
        self._redis = redis_client
        self._prefix = key_prefix
        self._clock = clock or (lambda: datetime.now(UTC))

    async def store_brief_drafts(
        self,
        *,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        brief: ReplyPrepBrief,
        inbound_msg: InboxMessageSnapshot,
        history: list[SentEmail],
    ) -> None:
        """Persist the 2 suggested reply drafts in Redis for 1-tap send."""
        prior_ids = [item.rfc_message_id_header for item in history if item.rfc_message_id_header]
        in_reply_to = inbound_msg.rfc_message_id or (
            prior_ids[-1] if prior_ids else generate_rfc_message_id(brief.founder_email)
        )
        references = build_references_header(prior_ids, in_reply_to) or in_reply_to
        for idx, suggestion in enumerate(brief.suggested_replies[:2], start=1):
            pending = PendingReplyDraft(
                user_id=str(user_id),
                workspace_id=str(workspace_id),
                thread_id=brief.thread_id,
                lead_id=brief.lead_id,
                company_name=brief.company_name,
                recipient_email=brief.founder_email,
                gmail_thread_id=brief.gmail_thread_id,
                subject=suggestion.subject,
                in_reply_to=in_reply_to,
                references_header=references,
                plain_body=suggestion.plain_body,
            )
            await self._redis.set(
                _pending_reply_key(brief.thread_id, idx, key_prefix=self._prefix),
                pending.model_dump_json(),
                ex=_PENDING_REPLY_TTL_SECONDS,
            )

    async def handle_button_action(self, event: NormalizedInboundEvent) -> OutboundCard | None:
        """Send the chosen suggested reply draft in-thread via GmailAPIClient."""
        action_id = (event.action_id or "").strip().lower()
        if action_id not in _REPLY_BRIEF_ACTION_IDS:
            return None

        raw_value = (event.action_value or "").strip()
        if ":" not in raw_value:
            return None
        thread_id_str, idx_str = raw_value.split(":", 1)
        try:
            thread_uuid = uuid.UUID(thread_id_str.strip())
            draft_idx = int(idx_str.strip())
            user_uuid = uuid.UUID(event.tenant_id)
        except ValueError:
            return None
        if draft_idx not in (1, 2):
            return None

        reply_thread_id = event.thread_id or event.message_id
        key = _pending_reply_key(str(thread_uuid), draft_idx, key_prefix=self._prefix)
        raw_pending = await self._redis.get(key)
        if not raw_pending:
            return OutboundCard(
                card_id=f"rep_expired_{thread_uuid}_{draft_idx}",
                channel=event.channel,
                chat_id=event.chat_id,
                thread_id=reply_thread_id,
                external_team_id=event.external_team_id,
                title="Reply Draft Expired",
                body="This suggested reply draft has expired. Please reply directly in Gmail.",
            )

        pending = PendingReplyDraft.model_validate_json(raw_pending)
        if pending.user_id != str(user_uuid):
            raise TenantAccessError("Reply brief draft does not belong to authenticated user.")

        ws_uuid = uuid.UUID(pending.workspace_id)
        profile = await self._memory.get_profile(
            user_id=pending.user_id,
            workspace_id=pending.workspace_id,
        )
        try:
            send_res = await self._gmail.send_message(
                user_id=user_uuid,
                to_email=pending.recipient_email,
                subject=pending.subject,
                plain_body=pending.plain_body,
                from_name=profile.full_name,
                gmail_thread_id=pending.gmail_thread_id,
                in_reply_to=pending.in_reply_to,
                references_header=pending.references_header,
                now=self._clock(),
            )
        except (GmailCredentialsMissingError, GmailAuthRevokedError, GmailSenderError) as exc:
            return OutboundCard(
                card_id=f"rep_err_{thread_uuid}_{draft_idx}",
                channel=event.channel,
                chat_id=event.chat_id,
                thread_id=reply_thread_id,
                external_team_id=event.external_team_id,
                title=f"Reply Send Failed: {pending.company_name}",
                body=f"Could not send reply to {pending.recipient_email}: {exc}",
            )

        async with self._sessions.acquire() as session:
            await ApplicationLedgerRepository(session).update_thread_last_checked(
                user_id=user_uuid,
                workspace_id=ws_uuid,
                thread_id=thread_uuid,
                last_checked_msg_id=send_res.gmail_message_id,
            )

        for idx in (1, 2):
            await self._redis.delete(
                _pending_reply_key(str(thread_uuid), idx, key_prefix=self._prefix)
            )

        return OutboundCard(
            card_id=f"rep_sent_{thread_uuid}_{draft_idx}",
            channel=event.channel,
            chat_id=event.chat_id,
            thread_id=reply_thread_id,
            external_team_id=event.external_team_id,
            title=f"Reply Sent: {pending.company_name}",
            body=(
                f"Sent Reply #{draft_idx} to {pending.recipient_email} in-thread.\n"
                f"Subject: {pending.subject}"
            ),
            footer=f"Gmail Thread: {pending.gmail_thread_id}",
        )
