"""Unit tests for Part 8 pure domain logic: warm-up, jitter, MIME, and follow-ups."""

from __future__ import annotations

import base64
import email
import random
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.domain.channels import ChannelType
from app.domain.email_dispatch import (
    FollowUpActionId,
    GeneratedFollowUp,
    build_followup_preview_card,
    build_references_header,
    build_rfc2822_message,
    compute_jittered_send_time,
    compute_next_followup_at,
    compute_warmup_day,
    compute_warmup_status,
    format_reply_subject,
    normalize_rfc_message_id,
    plan_daily_send_cap,
)
from app.domain.enums import PlanTier


def test_warmup_ramp_enforces_day_tiers_plan_caps_and_timezones() -> None:
    """Warm-up ramps enforce Day 1-3 (3/day), Day 4-7 (7/day), Week 2+ (plan cap)."""
    assert plan_daily_send_cap(PlanTier.FREE) == 0
    assert plan_daily_send_cap(PlanTier.WEEKLY_SPRINT) == 10
    assert plan_daily_send_cap(PlanTier.JOB_PRO) == 15
    assert plan_daily_send_cap(PlanTier.GROWTH) == 30

    started = datetime(2026, 11, 1, 16, 0, tzinfo=UTC)  # 08:00 America/Los_Angeles

    # Day 1..3 -> max 3/day
    for offset_days in (0, 1, 2):
        status = compute_warmup_status(
            plan_tier=PlanTier.GROWTH,
            workspace_daily_cap=30,
            warmup_enabled=True,
            warmup_started_at=started,
            timezone_name="America/Los_Angeles",
            sent_today=1,
            queued_today=1,
            now=started + timedelta(days=offset_days),
        )
        assert status.warmup_day == offset_days + 1
        assert status.warmup_cap == 3
        assert status.effective_daily_limit == 3
        assert status.remaining_today == 1

    # Day 4..7 -> max 7/day
    for offset_days in (3, 4, 5, 6):
        status = compute_warmup_status(
            plan_tier=PlanTier.GROWTH,
            workspace_daily_cap=30,
            warmup_enabled=True,
            warmup_started_at=started,
            timezone_name="America/Los_Angeles",
            sent_today=2,
            queued_today=0,
            now=started + timedelta(days=offset_days),
        )
        assert status.warmup_day == offset_days + 1
        assert status.warmup_cap == 7
        assert status.effective_daily_limit == 7
        assert status.remaining_today == 5

    # Day 8+ (Week 2+) -> min(plan_cap, workspace_daily_cap)
    week2 = compute_warmup_status(
        plan_tier=PlanTier.JOB_PRO,
        workspace_daily_cap=12,
        warmup_enabled=True,
        warmup_started_at=started,
        timezone_name="America/Los_Angeles",
        now=started + timedelta(days=7),
    )
    assert week2.warmup_day == 8
    assert week2.warmup_cap == 15
    assert week2.effective_daily_limit == 12

    # FREE plan stays blocked at 0/day even in Week 2
    free_status = compute_warmup_status(
        plan_tier=PlanTier.FREE,
        workspace_daily_cap=10,
        warmup_enabled=False,
        warmup_started_at=started,
        now=started + timedelta(days=10),
    )
    assert free_status.effective_daily_limit == 0
    assert free_status.remaining_today == 0

    # Local calendar day rollover in LA vs UTC
    just_before_la_midnight = datetime(2026, 11, 2, 7, 30, tzinfo=UTC)  # Nov 1 23:30 PST
    assert (
        compute_warmup_day(
            started, timezone_name="America/Los_Angeles", now=just_before_la_midnight
        )
        == 1
    )
    just_after_la_midnight = datetime(2026, 11, 2, 8, 5, tzinfo=UTC)  # Nov 2 00:05 PST
    assert (
        compute_warmup_day(started, timezone_name="America/Los_Angeles", now=just_after_la_midnight)
        == 2
    )


def test_jitter_and_followup_schedule_math() -> None:
    """Jitter stays strictly inside 4-12 min; follow-ups schedule at +3d, +4d, +5d, then None."""
    anchor = datetime(2026, 11, 10, 14, 0, tzinfo=UTC)
    rng = random.Random(42)
    for _ in range(50):
        scheduled = compute_jittered_send_time(
            anchor,
            min_delay_seconds=240,
            max_delay_seconds=720,
            rng=rng,
        )
        delta_s = (scheduled - anchor).total_seconds()
        assert 240 <= delta_s <= 720

    assert compute_next_followup_at(anchor, completed_step=0) == anchor + timedelta(days=3)
    assert compute_next_followup_at(anchor, completed_step=1) == anchor + timedelta(days=4)
    assert compute_next_followup_at(anchor, completed_step=2) == anchor + timedelta(days=5)
    assert compute_next_followup_at(anchor, completed_step=3) is None


def test_subject_and_references_header_normalization() -> None:
    """Reply subjects avoid 'Re: Re:' stacks and References headers stay clean and ordered."""
    assert format_reply_subject("AcmeDB: Raft WAL") == "Re: AcmeDB: Raft WAL"
    assert format_reply_subject("Re: AcmeDB: Raft WAL") == "Re: AcmeDB: Raft WAL"
    assert format_reply_subject("RE: re: AcmeDB\r\nBcc: evil@x.com") == (
        "Re: AcmeDB Bcc: evil@x.com"
    )

    assert normalize_rfc_message_id("abc@mail.gmail.com") == "<abc@mail.gmail.com>"
    assert (
        build_references_header(
            ["<m1@gmail.com>", "<m2@gmail.com>", "<m1@gmail.com>"],
            in_reply_to="<m3@gmail.com>",
        )
        == "<m1@gmail.com> <m2@gmail.com> <m3@gmail.com>"
    )


def test_build_rfc2822_message_plain_text_headers_and_pdf_attachment() -> None:
    """MIME builder emits strict plain-text RFC 2822 messages with optional PDF & thread headers."""
    pdf_bytes = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF"
    raw_b64, msg_id = build_rfc2822_message(
        from_email="alice@gmail.com",
        from_name="Alice Chen",
        to_email="maya@acmedb.dev",
        subject="Re: AcmeDB\r\nX-Injected: bad",
        plain_body="Hi <b>Maya</b>,\n\nSee https://github.com/alice/kv.\n\nBest,\nAlice",
        in_reply_to="<orig1@mail.gmail.com>",
        references_header="<orig0@mail.gmail.com> <orig1@mail.gmail.com>",
        attachment_filename="../../Alice_Resume.pdf",
        attachment_bytes=pdf_bytes,
    )

    raw_bytes = base64.urlsafe_b64decode(raw_b64.encode("ascii"))
    parsed = email.message_from_bytes(raw_bytes)

    assert parsed["From"] == "Alice Chen <alice@gmail.com>"
    assert parsed["To"] == "maya@acmedb.dev"
    assert "\r" not in parsed["Subject"] and "\n" not in parsed["Subject"]
    assert parsed["Message-ID"] == msg_id
    assert parsed["In-Reply-To"] == "<orig1@mail.gmail.com>"
    assert parsed["References"] == "<orig0@mail.gmail.com> <orig1@mail.gmail.com>"

    assert parsed.is_multipart()
    parts = list(parsed.walk())
    content_types = [p.get_content_type() for p in parts if not p.is_multipart()]
    assert content_types == ["text/plain", "application/pdf"]

    text_part = next(p for p in parts if p.get_content_type() == "text/plain")
    decoded_body = text_part.get_payload(decode=True)
    assert isinstance(decoded_body, bytes)
    body_str = decoded_body.decode("utf-8")
    assert "<b>" not in body_str
    assert "Hi Maya," in body_str
    assert "https://github.com/alice/kv" in body_str

    pdf_part = next(p for p in parts if p.get_content_type() == "application/pdf")
    assert pdf_part.get_filename() == "Alice_Resume.pdf"
    assert pdf_part.get_payload(decode=True) == pdf_bytes

    with pytest.raises(ValueError, match="%PDF-"):
        build_rfc2822_message(
            from_email="alice@gmail.com",
            to_email="maya@acmedb.dev",
            subject="Test",
            plain_body="Plain body text",
            attachment_bytes=b"not a pdf",
        )


def test_followup_preview_card_fits_telegram_callback_limit() -> None:
    """Follow-up HITL button callback_data stays well under Telegram's 64-byte limit."""
    thread_uuid = str(uuid.uuid4())
    followup = GeneratedFollowUp(
        thread_id=thread_uuid,
        lead_id=str(uuid.uuid4()),
        startup_id=str(uuid.uuid4()),
        company_name="AcmeDB",
        recipient_email="maya@acmedb.dev",
        gmail_thread_id="gm_thread_123",
        subject="Re: AcmeDB: Raft WAL",
        in_reply_to="<m1@gmail.com>",
        references_header="<m1@gmail.com>",
        sequence_step=1,
        body_without_signoff="Quick bump with fresh Arrow benchmark.",
        plain_body="Quick bump with fresh Arrow benchmark.\n\nBest,\nAlice",
        highlighted_phrases=["fresh Arrow benchmark"],
        proof_id_used="proof_abc",
        proof_source_url="https://alice.dev/arrow",
    )
    card = build_followup_preview_card(
        followup,
        channel=ChannelType.TELEGRAM,
        chat_id="999",
    )
    assert "<b>" not in card.body
    assert [b.action_id for b in card.buttons] == [
        FollowUpActionId.SEND_FOLLOWUP.value,
        FollowUpActionId.SKIP_FOLLOWUP.value,
    ]
    for btn in card.buttons:
        callback_data = f"{btn.action_id}:{btn.value}"
        assert len(callback_data.encode("utf-8")) <= 64
