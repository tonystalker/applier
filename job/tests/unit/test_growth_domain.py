"""Unit tests for growth loop pure helpers (digest blurring, Reply Receipts & SVG)."""

from __future__ import annotations

from datetime import UTC, datetime

from app.domain.enums import WorkspaceMode
from app.domain.growth import (
    blur_email_address,
    blur_person_name,
    build_reply_receipt_card,
    generate_referral_code,
    render_reply_receipt_svg,
)


def test_blur_helpers_and_referral_code() -> None:
    assert blur_person_name("Jane Doe") == "J*** D**"
    assert blur_person_name(None) == "Founder (Verified)"
    assert blur_email_address("jane@acme.ai") == "j***@acme.ai"
    assert blur_email_address(None) == "v***@company"

    code = generate_referral_code(8)
    assert len(code) == 8
    assert code.isalnum() and code == code.upper()


def test_reply_receipt_card_and_svg_zero_em_dash_and_anonymized() -> None:
    receipt = build_reply_receipt_card(
        emails_sent=12,
        replies_received=3,
        window_days=4,
        workspace_mode=WorkspaceMode.JOB_HUNT,
        top_playbook_name="Founder Technical Pitch",
        now=datetime(2026, 11, 30, 12, 0, tzinfo=UTC),
    )
    assert receipt.headline == "12 emails sent -> 3 founder replies in 4 days"
    assert receipt.reply_rate_pct == 25.0
    assert "\u2014" not in receipt.headline
    assert "\u2014" not in receipt.share_text

    svg = render_reply_receipt_svg(receipt)
    assert svg.startswith("<svg ")
    assert "12 emails sent -&gt; 3 founder replies in 4 days" in svg
    assert "25.0%" in svg
    assert "Founder Technical Pitch" in svg
    assert "\u2014" not in svg

    # Reply rate clamps cleanly to 100.0% even if replies_received > emails_sent in window
    clamped = build_reply_receipt_card(
        emails_sent=1,
        replies_received=2,
        window_days=30,
        workspace_mode=WorkspaceMode.PRODUCT_MARKETING,
    )
    assert clamped.reply_rate_pct == 100.0
