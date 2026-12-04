"""Unit tests for Part 9 domain classifiers, OOO date parser, MIME parser & card builders."""

from __future__ import annotations

import base64
from datetime import UTC, datetime

from app.domain.channels import ChannelType
from app.domain.inbox_watcher import (
    InboxEventCase,
    InboxMessageSnapshot,
    ReplyBriefActionId,
    ReplyDraftSuggestion,
    ReplyPrepBrief,
    ReplySentiment,
    SocialFallbackDM,
    build_bounce_no_replacement_card,
    build_reply_prep_card,
    build_social_fallback_card,
    classify_inbox_message_deterministic,
    compute_free_calendar_slots,
    compute_ooo_followup_at,
    extract_email_address_and_name,
    extract_ooo_return_date,
    is_bounce_message,
    is_ooo_auto_reply,
    normalize_linkedin_profile_url,
    normalize_x_profile_url,
)
from app.services.gmail_sender import parse_gmail_message


def _b64url(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


def test_extract_email_address_and_name() -> None:
    email, name = extract_email_address_and_name("Alice Founder <Alice@Acme.AI>")
    assert email == "alice@acme.ai"
    assert name == "Alice Founder"

    email2, name2 = extract_email_address_and_name("<mailer-daemon@googlemail.com>")
    assert email2 == "mailer-daemon@googlemail.com"
    assert name2 == ""


def test_bounce_detection_variants_and_no_ooo_false_positive() -> None:
    dsn_msg = InboxMessageSnapshot(
        gmail_message_id="m_bounce_1",
        gmail_thread_id="t_1",
        sender_email="mailer-daemon@googlemail.com",
        subject="Delivery Status Notification (Failure)",
        headers={
            "Content-Type": "multipart/report; report-type=delivery-status",
            "Auto-Submitted": "auto-replied",
            "X-Failed-Recipients": "alice@acme.ai",
        },
        plain_body="550 5.1.1 The email account that you tried to reach does not exist.",
    )
    bounced, failed, _ = is_bounce_message(dsn_msg)
    assert bounced is True
    assert "alice@acme.ai" in failed

    postmaster_msg = InboxMessageSnapshot(
        gmail_message_id="m_bounce_2",
        gmail_thread_id="t_2",
        sender_email="postmaster@acme.ai",
        subject="Undeliverable: Quick question",
        plain_body="User unknown: bob@acme.ai",
    )
    bounced2, failed2, _ = is_bounce_message(postmaster_msg)
    assert bounced2 is True
    assert "bob@acme.ai" in failed2

    # Ensure a normal OOO with Auto-Submitted: auto-replied is NOT flagged as BOUNCED.
    ooo_msg = InboxMessageSnapshot(
        gmail_message_id="m_ooo_1",
        gmail_thread_id="t_3",
        sender_email="founder@acme.ai",
        subject="Automatic reply: Quick question",
        headers={"Auto-Submitted": "auto-replied"},
        plain_body="I am out of the office until Dec 18.",
    )
    assert is_bounce_message(ooo_msg)[0] is False
    assert is_ooo_auto_reply(ooo_msg)[0] is True


def test_ooo_detection_headers_and_precedence() -> None:
    # RFC 3834 Auto-Submitted: no means NOT an auto-reply.
    human_msg = InboxMessageSnapshot(
        gmail_message_id="m_human",
        gmail_thread_id="t_h",
        sender_email="founder@acme.ai",
        subject="Re: Quick question",
        headers={"Auto-Submitted": "no"},
        plain_body="Thanks for reaching out, let's chat Thursday.",
    )
    assert is_ooo_auto_reply(human_msg)[0] is False

    # X-Auto-Response-Suppress
    suppress_msg = InboxMessageSnapshot(
        gmail_message_id="m_sup",
        gmail_thread_id="t_s",
        sender_email="founder@acme.ai",
        subject="Re: Quick question",
        headers={"X-Auto-Response-Suppress": "All"},
        plain_body="Currently away with limited email access.",
    )
    assert is_ooo_auto_reply(suppress_msg)[0] is True

    # Precedence: bulk WITHOUT OOO keywords should not blindly pause as OOO.
    bulk_non_ooo = InboxMessageSnapshot(
        gmail_message_id="m_bulk",
        gmail_thread_id="t_b",
        sender_email="updates@acme.ai",
        subject="Company Newsletter",
        headers={"Precedence": "bulk"},
        plain_body="Here is our product update for November.",
    )
    assert is_ooo_auto_reply(bulk_non_ooo)[0] is False


def test_ooo_return_date_parsing_edge_cases() -> None:
    ref = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)

    # 1. ISO date
    d_iso = extract_ooo_return_date("Back on 2026-12-14.", reference_dt=ref)
    assert d_iso is not None and d_iso.date().isoformat() == "2026-12-14"

    # 2. Month-name with ordinal + date range (must pick END date Dec 17, not start Dec 10)
    d_range = extract_ooo_return_date(
        "I am out of office from Dec 10th to Dec 17th and will reply then.",
        reference_dt=ref,
    )
    assert d_range is not None and d_range.date().isoformat() == "2026-12-17"

    # 3. Day-month EU format
    d_eu = extract_ooo_return_date("Returning 21 December 2026.", reference_dt=ref)
    assert d_eu is not None and d_eu.date().isoformat() == "2026-12-21"

    # 4. Numeric US & EU disambiguation
    d_num_us = extract_ooo_return_date("Back in office 12/18/2026.", reference_dt=ref)
    assert d_num_us is not None and d_num_us.date().isoformat() == "2026-12-18"
    d_num_eu = extract_ooo_return_date("Back in office 18/12/2026.", reference_dt=ref)
    assert d_num_eu is not None and d_num_eu.date().isoformat() == "2026-12-18"

    # 5. Year rollover (Dec 28 -> "January 4" must roll to 2027-01-04)
    late_dec = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    d_roll = extract_ooo_return_date(
        "I am away for the holidays and back on January 4.",
        reference_dt=late_dec,
    )
    assert d_roll is not None and d_roll.date().isoformat() == "2027-01-04"

    # 6. Relative durations & weekdays
    d_days = extract_ooo_return_date("Away for 5 days.", reference_dt=ref)
    assert d_days is not None and d_days.date().isoformat() == "2026-12-06"

    d_weeks = extract_ooo_return_date("Out of office for 2 weeks.", reference_dt=ref)
    assert d_weeks is not None and d_weeks.date().isoformat() == "2026-12-15"

    # Dec 1, 2026 is Tuesday -> next Monday is Dec 7
    d_mon = extract_ooo_return_date("Back on Monday.", reference_dt=ref)
    assert d_mon is not None and d_mon.date().isoformat() == "2026-12-07"

    # 7. Missing date returns None; reschedule helper adds +1 day
    assert extract_ooo_return_date("Currently out with limited email.", reference_dt=ref) is None
    assert compute_ooo_followup_at(d_range).date().isoformat() == "2026-12-18"

    # 8. Compact month-day ranges ("Dec 10-17"), non-date hyphens ("9-5"), quoted & bare weekdays
    d_compact_range = extract_ooo_return_date(
        "I am out of office Dec 10-17 and will reply then.",
        reference_dt=ref,
    )
    assert d_compact_range is not None and d_compact_range.date().isoformat() == "2026-12-17"

    assert (
        extract_ooo_return_date(
            "Out of office today; normal office hours 9-5 resume soon.",
            reference_dt=ref,
        )
        is None
    )

    quoted_ooo = (
        "I am currently out of office with limited email access.\n\n"
        "On Tue, Dec 1, 2026 at 10:00 AM Candidate <candidate@gmail.com> wrote:\n"
        "> Hi Alice, quick note."
    )
    assert extract_ooo_return_date(quoted_ooo, reference_dt=ref) is None

    assert (
        extract_ooo_return_date(
            "Currently out of office with limited email. Have a great Friday!",
            reference_dt=ref,
        )
        is None
    )

    d_cue_weekday = extract_ooo_return_date(
        "Thanks for emailing on Tuesday. I am away and back Monday.",
        reference_dt=ref,
    )
    assert d_cue_weekday is not None and d_cue_weekday.date().isoformat() == "2026-12-07"

    d_tomorrow = extract_ooo_return_date("Out until tomorrow.", reference_dt=ref)
    assert d_tomorrow is not None and d_tomorrow.date().isoformat() == "2026-12-02"


def test_bounce_excludes_sender_email_from_failed_emails() -> None:
    msg = InboxMessageSnapshot(
        gmail_message_id="gm_b_self",
        gmail_thread_id="t_self",
        sender_email="mailer-daemon@googlemail.com",
        subject="Delivery Status Notification (Failure)",
        headers={"Content-Type": "multipart/report; report-type=delivery-status"},
        plain_body="550 5.1.1 Address not found: bad@acme.ai (sent by user@gmail.com)",
    )
    res = classify_inbox_message_deterministic(
        msg,
        user_gmail_address="user@gmail.com",
        known_sent_message_ids=set(),
        known_sent_rfc_ids=set(),
    )
    assert res is not None
    assert res.case == InboxEventCase.BOUNCED
    assert "bad@acme.ai" in res.failed_emails
    assert "user@gmail.com" not in res.failed_emails


def test_deterministic_4_case_classifier_manual_reply_vs_sent_ledger() -> None:
    # Manual reply by user (NOT in sent_emails) -> USER_MANUAL_REPLY
    manual_msg = InboxMessageSnapshot(
        gmail_message_id="gm_manual_99",
        gmail_thread_id="t_1",
        sender_email="user@gmail.com",
        rfc_message_id="<manual-99@mail.gmail.com>",
        plain_body="Hey Alice, just following up personally here!",
    )
    res_manual = classify_inbox_message_deterministic(
        manual_msg,
        user_gmail_address="USER@gmail.com",
        known_sent_message_ids={"gm_sent_1"},
        known_sent_rfc_ids={"<sent-1@gmail.com>"},
    )
    assert res_manual is not None
    assert res_manual.case == InboxEventCase.USER_MANUAL_REPLY

    # External reply returns None (or FOUNDER_REPLY) so optional LLM/reply handler runs
    founder_msg = InboxMessageSnapshot(
        gmail_message_id="gm_founder_2",
        gmail_thread_id="t_1",
        sender_email="alice@acme.ai",
        sender_name="Alice",
        plain_body="Sounds interesting! Free Thursday afternoon?",
    )
    res_founder = classify_inbox_message_deterministic(
        founder_msg,
        user_gmail_address="user@gmail.com",
        known_sent_message_ids={"gm_sent_1"},
        known_sent_rfc_ids={"<sent-1@gmail.com>"},
    )
    assert res_founder is None or res_founder.case == InboxEventCase.FOUNDER_REPLY


def test_parse_gmail_message_nested_mime_html_and_dsn() -> None:
    raw = {
        "id": "gm_dsn_1",
        "threadId": "th_1",
        "internalDate": str(int(datetime(2026, 12, 1, 15, 0, tzinfo=UTC).timestamp() * 1000)),
        "labelIds": ["INBOX", "UNREAD"],
        "snippet": "Address not found",
        "payload": {
            "mimeType": "multipart/report",
            "headers": [
                {"name": "From", "value": "Mail Delivery Subsystem <mailer-daemon@googlemail.com>"},
                {"name": "Subject", "value": "Delivery Status Notification (Failure)"},
                {"name": "Content-Type", "value": "multipart/report; report-type=delivery-status"},
                {"name": "Message-ID", "value": "<dsn-1@googlemail.com>"},
            ],
            "parts": [
                {
                    "mimeType": "multipart/alternative",
                    "parts": [
                        {
                            "mimeType": "text/html",
                            "body": {"data": _b64url("<p>550 5.1.1 Address not found</p>")},
                        }
                    ],
                },
                {
                    "mimeType": "message/delivery-status",
                    "body": {
                        "data": _b64url(
                            "Action: failed\nFinal-Recipient: rfc822; bad@acme.ai\nStatus: 5.1.1\n"
                        )
                    },
                },
            ],
        },
    }
    snap = parse_gmail_message(raw)
    assert snap.sender_email == "mailer-daemon@googlemail.com"
    assert "bad@acme.ai" in snap.dsn_failed_recipients
    assert "Address not found" in snap.plain_body
    assert "<p>" not in snap.plain_body


def test_calendar_slots_and_card_builders() -> None:
    # Friday Dec 4, 2026 at 18:00 UTC -> next business day is Monday Dec 7 (skips Sat/Sun)
    now = datetime(2026, 12, 4, 18, 0, tzinfo=UTC)
    # Block Monday Dec 7 10:00-11:00 America/New_York (15:00-16:00 UTC)
    busy = [
        (
            datetime(2026, 12, 7, 15, 0, tzinfo=UTC),
            datetime(2026, 12, 7, 16, 0, tzinfo=UTC),
        )
    ]
    slots = compute_free_calendar_slots(
        busy,
        now=now,
        timezone_name="America/New_York",
        slot_count=3,
    )
    assert len(slots) == 3
    for slot in slots:
        assert slot.start_at.weekday() < 5
        assert not (slot.start_at < busy[0][1] and slot.end_at > busy[0][0]), (
            "Busy interval should be excluded"
        )

    brief = ReplyPrepBrief(
        thread_id="th-uuid",
        lead_id="lead-uuid",
        startup_id="st-uuid",
        company_name="AcmeDB",
        founder_name="Alice",
        founder_email="alice@acmedb.dev",
        gmail_thread_id="gm_th_1",
        reply_snippet="Let's chat next week!",
        sentiment=ReplySentiment.POSITIVE,
        company_summary="Distributed vector DB in Rust.",
        latest_news_or_funding="Raised $4M Seed.",
        founder_context="Alice (CTO)",
        likely_questions=["Q1?", "Q2?", "Q3?"],
        free_slots=slots,
        suggested_replies=[
            ReplyDraftSuggestion(
                label="Quick Slot",
                subject="Re: AcmeDB",
                plain_body=f"Hi Alice,\n\nWould {slots[0].display_label} work?\n\nBest,\nCandidate",
            ),
            ReplyDraftSuggestion(
                label="3 Slots",
                subject="Re: AcmeDB",
                plain_body=f"Hi Alice,\n\nI'm free {slots[1].display_label}.\n\nBest,\nCandidate",
            ),
        ],
    )
    brief_card = build_reply_prep_card(brief, channel=ChannelType.TELEGRAM, chat_id="999")
    assert "<b>" not in brief_card.body
    assert [b.action_id for b in brief_card.buttons] == [
        ReplyBriefActionId.SEND_REPLY_1.value,
        ReplyBriefActionId.SEND_REPLY_2.value,
    ]
    assert "60-Second Reply Prep Brief:" in brief_card.body

    assert normalize_x_profile_url("@alice_dev") == "https://x.com/alice_dev"
    assert (
        normalize_linkedin_profile_url("linkedin.com/in/alice") == "https://linkedin.com/in/alice"
    )

    dm = SocialFallbackDM(
        thread_id="th-uuid",
        lead_id="lead-uuid",
        company_name="AcmeDB",
        contact_name="Alice",
        platform="linkedin",
        profile_url="https://linkedin.com/in/alice",
        secondary_platform="x",
        secondary_profile_url="https://x.com/alice_dev",
        dm_text=(
            "Hey Alice — sent a note to your inbox re: AcmeDB.\n"
            "Sharing my Rust storage engine repo in case email buried it!"
        ),
    )
    social_card = build_social_fallback_card(dm, channel=ChannelType.SLACK, chat_id="C123")
    assert len(social_card.body.splitlines()) == 2
    assert social_card.buttons[0].url == "https://linkedin.com/in/alice"
    assert social_card.buttons[1].url == "https://x.com/alice_dev"

    bounce_card = build_bounce_no_replacement_card(
        thread_id="th-uuid",
        lead_id="lead-uuid",
        company_name="AcmeDB",
        bounced_email="bad@acmedb.dev",
        channel=ChannelType.SLACK,
        chat_id="C123",
    )
    assert "bad@acmedb.dev" in bounce_card.body
