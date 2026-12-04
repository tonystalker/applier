"""Unit tests for Part 7 domain sanitizers, playbooks, preview cards, micro-audit, & classifier."""

from __future__ import annotations

import uuid

import pytest

from app.adapters.slack import SlackAdapter
from app.adapters.telegram import TelegramAdapter
from app.agents.outreach_hitl import HITLFeedbackClassifier
from app.domain.channels import ChannelType
from app.domain.crawler import ExtractedDocument, LinkSourceKind
from app.domain.drafting import (
    DEFAULT_EMAIL_PLAYBOOKS,
    GeneratedDraft,
    HITLActionId,
    HITLDecisionKind,
    MicroAuditHook,
    apply_programmatic_signoff,
    build_draft_preview_card,
    contains_slop_phrase,
    filter_highlighted_phrases,
    resolve_default_playbook,
    sanitize_plain_body,
    strip_trailing_signoff,
)
from app.domain.enums import RuleCategory
from app.memory.crawlers import CrawlerError
from app.services.micro_audit import MicroAuditService


def test_sanitize_plain_body_strips_html_and_markdown_without_corrupting_urls() -> None:
    raw = (
        "<p>Hi Maya,</p>"
        "I noticed <b><u>latency spikes</u></b> in your **ingestion pipeline**.<br>"
        "Built a Bitcask engine at https://github.com/alice/bitcask_go?a=1&amp;b=2 "
        "with *zero* allocation churn and __p99 under 4ms__."
    )
    cleaned = sanitize_plain_body(raw)
    assert "<" not in cleaned
    assert ">" not in cleaned
    assert "**" not in cleaned
    assert "__" not in cleaned
    assert "*zero*" not in cleaned
    assert "latency spikes" in cleaned
    assert "ingestion pipeline" in cleaned
    assert "https://github.com/alice/bitcask_go?a=1&b=2" in cleaned
    assert "p99 under 4ms" in cleaned


def test_programmatic_signoff_prevents_double_signing_and_preserves_sentences() -> None:
    llm_body_with_accidental_closing = (
        "Hi Maya,\n\nThanks for shipping the streaming SDK yesterday!\n\nBest,\nAlice"
    )
    body_only, final_body = apply_programmatic_signoff(
        llm_body_with_accidental_closing,
        "Best,\nAlice Chen\nhttps://alice.dev",
    )
    assert body_only == "Hi Maya,\n\nThanks for shipping the streaming SDK yesterday!"
    assert final_body.count("Best,") == 1
    assert final_body.endswith("Best,\nAlice Chen\nhttps://alice.dev")

    # Genuine body ending with "Thanks for..." must NOT be stripped.
    no_closing = "Hi Maya,\n\nThanks for building open tooling in Go!"
    assert strip_trailing_signoff(no_closing) == no_closing

    # Single-line closing ("Best, Alice") is stripped, and duplicate saved sign-off is avoided.
    inline_closing = "Hi Maya,\n\nHappy to share benchmarks.\n\nBest, Alice"
    body_inline, final_inline = apply_programmatic_signoff(inline_closing, "Best,\nAlice Chen")
    assert body_inline == "Hi Maya,\n\nHappy to share benchmarks."
    assert final_inline.endswith("Best,\nAlice Chen")


def test_sanitize_plain_body_edge_cases_autolinks_md_links_escaped_html_and_dunder_urls() -> None:
    raw = (
        "Hi &lt;b&gt;Maya&lt;/b&gt;,\n\n"
        "See [Bitcask Go](https://github.com/alice/__init__) and "
        "<https://acmedb.dev/changelog?x=1&amp;y=2>."
    )
    cleaned = sanitize_plain_body(raw)
    assert "<b>" not in cleaned
    assert "</b>" not in cleaned
    assert "[Bitcask Go]" not in cleaned
    assert "https://github.com/alice/__init__" in cleaned
    assert "https://acmedb.dev/changelog?x=1&y=2" in cleaned


def test_filter_highlighted_phrases_matches_verbatim_and_drops_hallucinations() -> None:
    body = "Saw your Go storage engine post. Built Bitcask KV with 40% lower p99 latency."
    filtered = filter_highlighted_phrases(
        body,
        [
            "<b>built bitcask kv</b>",
            "40% lower p99 latency",
            "fabricated metric 999%",
            "a",
        ],
    )
    assert filtered == ["Built Bitcask KV", "40% lower p99 latency"]


def test_contains_slop_phrase_detects_generic_openers() -> None:
    assert contains_slop_phrase("Hope this email finds you well! Congrats on your launch.") == [
        "hope this email finds you well",
        "congrats on your launch",
    ]
    assert contains_slop_phrase("Noticed your v2 WAL compaction PR dropped p99 by 35%.") == []


def test_default_playbooks_and_channel_card_rendering_preserve_plain_body_and_tg_limits() -> None:
    pb = resolve_default_playbook("short_audit")
    assert pb.slug == "short_audit"
    assert set(DEFAULT_EMAIL_PLAYBOOKS.keys()) >= {
        "founder_technical_pitch",
        "short_audit",
        "short_referral",
        "product_beta_invite",
        "b2b_partnership",
    }

    lead_id = str(uuid.uuid4())
    draft = GeneratedDraft(
        lead_id=lead_id,
        startup_id=str(uuid.uuid4()),
        company_name="AcmeDB",
        recipient_name="Maya Founder",
        recipient_email="maya@acmedb.dev",
        company_email="careers@acmedb.dev",
        email_source="https://acmedb.dev/team",
        email_type_slug="short_audit",
        subject="AcmeDB WAL compaction & Go storage",
        body_without_signoff=(
            "Noticed AcmeDB's WAL compaction benchmark uses sync fsync per batch. "
            "I cut p99 latency by 42% in https://github.com/alice/bitcask-go."
        ),
        plain_body=(
            "Noticed AcmeDB's WAL compaction benchmark uses sync fsync per batch. "
            "I cut p99 latency by 42% in https://github.com/alice/bitcask-go.\n\n"
            "Best,\nAlice"
        ),
        highlighted_phrases=[
            "sync fsync per batch",
            "cut p99 latency by 42%",
            "https://github.com/alice/bitcask-go",
        ],
        proof_ids_used=["proof_123"],
        proof_source_urls=["https://github.com/alice/bitcask-go"],
        attach_resume_pdf=True,
        sign_off_applied="Best,\nAlice",
    )

    slack_card = build_draft_preview_card(draft, channel=ChannelType.SLACK, chat_id="C123")
    tg_card = build_draft_preview_card(draft, channel=ChannelType.TELEGRAM, chat_id="999")

    # Plain body invariant: zero HTML/Markdown tags in OutboundCard.body
    assert "<b>" not in slack_card.body
    assert "*sync fsync per batch*" not in slack_card.body

    slack_payload = SlackAdapter().render_card(slack_card)
    slack_section_text = "\n".join(
        b["text"]["text"] for b in slack_payload["blocks"] if b["type"] == "section"
    )
    assert "*sync fsync per batch*" in slack_section_text
    assert "*cut p99 latency by 42%*" in slack_section_text

    tg_payload = TelegramAdapter().render_card(tg_card)
    assert "<b><u>sync fsync per batch</u></b>" in tg_payload["text"]
    assert "<b><u>cut p99 latency by 42%</u></b>" in tg_payload["text"]

    # Every Telegram callback_data MUST stay <= 64 UTF-8 bytes
    for row in tg_payload["reply_markup"]["inline_keyboard"]:
        for btn in row:
            cb = btn["callback_data"]
            assert len(cb.encode("utf-8")) <= 64
            assert cb.endswith(lead_id)


class _FakeCrawler:
    def __init__(self, docs_by_url: dict[str, list[ExtractedDocument]]) -> None:
        self._docs = docs_by_url
        self.calls: list[str] = []

    async def extract(
        self, url: str, *, multi_page: bool = False
    ) -> tuple[str, list[ExtractedDocument]]:
        del multi_page
        self.calls.append(url)
        if url not in self._docs:
            raise CrawlerError("not found")
        return "fake", self._docs[url]


class _StubJSONClient:
    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.calls = 0

    async def complete_json(self, *, system_prompt: str, user_prompt: str) -> str:
        del system_prompt, user_prompt
        self.calls += 1
        return self._responses.pop(0)


@pytest.mark.asyncio
async def test_micro_audit_extracts_concrete_hook_and_rejects_slop_fallback() -> None:
    crawler = _FakeCrawler(
        {
            "https://acmedb.dev": [
                ExtractedDocument(
                    source_url="https://acmedb.dev",
                    requested_url="https://acmedb.dev",
                    extractor_name="jina_reader",
                    source_kind=LinkSourceKind.WEB_PAGE,
                    title="AcmeDB",
                    markdown_content=(
                        "# AcmeDB\n"
                        "Sub-millisecond columnar vector queries with single-node Raft WAL.\n"
                        "Supports Arrow Flight ingestion over gRPC."
                    ),
                )
            ]
        }
    )

    # 1. Valid concrete hook from budget LLM
    llm_ok = _StubJSONClient(
        [
            '{"source_url": "https://acmedb.dev", '
            '"observation": "Arrow Flight gRPC ingestion with single-node Raft WAL", '
            '"hook_sentence": "Noticed AcmeDB pairs Arrow Flight gRPC ingestion '
            'with a single-node Raft WAL.", '
            '"evidence_excerpt": "Supports Arrow Flight ingestion over gRPC"}'
        ]
    )
    svc = MicroAuditService(crawler=crawler, llm_client=llm_ok)  # type: ignore[arg-type]
    hook = await svc.generate_hook(
        company_name="AcmeDB",
        website_url="https://acmedb.dev",
        description="Distributed vector DB",
    )
    assert isinstance(hook, MicroAuditHook)
    assert "Arrow Flight" in hook.hook_sentence
    assert hook.is_fallback is False

    # 2. Slop returned by LLM -> rejected, falls back to concrete crawled line
    llm_slop = _StubJSONClient(
        [
            '{"source_url": "https://acmedb.dev", '
            '"observation": "recent launch", '
            '"hook_sentence": "Congrats on your launch of AcmeDB!", '
            '"evidence_excerpt": ""}'
        ]
    )
    svc_slop = MicroAuditService(crawler=crawler, llm_client=llm_slop)  # type: ignore[arg-type]
    hook2 = await svc_slop.generate_hook(
        company_name="AcmeDB",
        website_url="https://acmedb.dev",
    )
    assert "congrats on your launch" not in hook2.hook_sentence.lower()
    assert "Raft WAL" in hook2.hook_sentence

    # 3. Failing crawler + no LLM -> falls back cleanly to startup description
    empty_crawler = _FakeCrawler({})
    svc_down = MicroAuditService(crawler=empty_crawler, llm_client=None)  # type: ignore[arg-type]
    hook3 = await svc_down.generate_hook(
        company_name="AcmeDB",
        website_url="https://acmedb.dev",
        description="Built high-throughput Arrow Flight ingestion for Rust backends.",
    )
    assert hook3.is_fallback is True
    assert "Arrow Flight" in hook3.hook_sentence

    # 4. Homepage website_url is preserved even when raw_metadata lists 3 extra URLs,
    #    and invalid LLM source_url falls back to crawled source_url.
    crawler_multi = _FakeCrawler(
        {
            "https://acmedb.dev": [
                ExtractedDocument(
                    source_url="https://acmedb.dev",
                    requested_url="https://acmedb.dev",
                    extractor_name="jina_reader",
                    source_kind=LinkSourceKind.WEB_PAGE,
                    title="AcmeDB",
                    markdown_content="# AcmeDB\nZero-copy Arrow Flight ingestion over gRPC.",
                )
            ]
        }
    )
    llm_bad_url = _StubJSONClient(
        [
            '{"source_url": "not-a-valid-url", '
            '"observation": "Zero-copy Arrow Flight ingestion over gRPC", '
            '"hook_sentence": "Noticed AcmeDB supports zero-copy Arrow Flight over gRPC.", '
            '"evidence_excerpt": "Zero-copy Arrow Flight"}'
        ]
    )
    svc_multi = MicroAuditService(crawler=crawler_multi, llm_client=llm_bad_url, max_pages=3)  # type: ignore[arg-type]
    hook4 = await svc_multi.generate_hook(
        company_name="AcmeDB",
        website_url="https://acmedb.dev",
        raw_metadata={
            "github_url": "https://github.com/acmedb/core",
            "changelog_url": "https://acmedb.dev/changelog",
            "docs_url": "https://docs.acmedb.dev",
        },
    )
    assert "https://acmedb.dev" in crawler_multi.calls
    assert hook4.source_url == "https://acmedb.dev"


@pytest.mark.asyncio
async def test_hitl_feedback_classifier_handles_buttons_and_voice_text() -> None:
    classifier = HITLFeedbackClassifier()
    slugs = list(DEFAULT_EMAIL_PLAYBOOKS.keys())

    btn_send = await classifier.classify(
        {"kind": "button", "action_id": HITLActionId.SEND_FOUNDER.value, "action_value": "id1"},
        available_slugs=slugs,
    )
    assert btn_send.intent == HITLDecisionKind.SEND_FOUNDER

    btn_co = await classifier.classify(
        {"kind": "button", "action_id": HITLActionId.SEND_COMPANY.value, "action_value": "id1"},
        available_slugs=slugs,
    )
    assert btn_co.intent == HITLDecisionKind.SEND_COMPANY

    assert (
        await classifier.classify("send it", available_slugs=slugs)
    ).intent == HITLDecisionKind.SEND_FOUNDER
    assert (
        await classifier.classify("send to company email", available_slugs=slugs)
    ).intent == HITLDecisionKind.SEND_COMPANY
    assert (
        await classifier.classify("skip", available_slugs=slugs)
    ).intent == HITLDecisionKind.SKIP

    edit = await classifier.classify(
        "shorter and mention my Go project",
        available_slugs=slugs,
    )
    assert edit.intent == HITLDecisionKind.EDIT_ONE_OFF
    assert edit.edit_instruction == "shorter and mention my Go project"

    rule_excl = await classifier.classify("never say hope you're well", available_slugs=slugs)
    assert rule_excl.intent == HITLDecisionKind.SAVE_GLOBAL_RULE
    assert rule_excl.rule_category == RuleCategory.EXCLUSIONS

    rule_len = await classifier.classify("keep all emails under 4 lines", available_slugs=slugs)
    assert rule_len.intent == HITLDecisionKind.SAVE_GLOBAL_RULE
    assert rule_len.rule_category == RuleCategory.LENGTH

    rule_sign = await classifier.classify(
        "change my sign-off to Cheers, Bob", available_slugs=slugs
    )
    assert rule_sign.intent == HITLDecisionKind.SAVE_GLOBAL_RULE
    assert rule_sign.rule_category == RuleCategory.SIGN_OFF
    assert rule_sign.rule_value == "Cheers, Bob"

    rule_multiline_sign = await classifier.classify(
        "change my sign-off to:\nBest,\nAlice Chen\nhttps://alice.dev",
        available_slugs=slugs,
    )
    assert rule_multiline_sign.intent == HITLDecisionKind.SAVE_GLOBAL_RULE
    assert rule_multiline_sign.rule_category == RuleCategory.SIGN_OFF
    assert rule_multiline_sign.rule_value == "Best,\nAlice Chen\nhttps://alice.dev"

    negated_co = await classifier.classify(
        "don't send to company, mention my Go benchmark instead",
        available_slugs=slugs,
    )
    assert negated_co.intent == HITLDecisionKind.EDIT_ONE_OFF

    pb_switch = await classifier.classify(
        "Switch to Short Audit for this one", available_slugs=slugs
    )
    assert pb_switch.intent == HITLDecisionKind.SWITCH_EMAIL_TYPE
    assert pb_switch.target_email_type_slug == "short_audit"

    res_toggle = await classifier.classify("attach resume", available_slugs=slugs)
    assert res_toggle.intent == HITLDecisionKind.TOGGLE_RESUME
