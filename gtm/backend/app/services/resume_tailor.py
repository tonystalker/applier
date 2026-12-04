"""Dynamic per-startup 1-page PDF resume tailoring powered by Layer 2 Proof Cards."""

from __future__ import annotations

import re
import textwrap
from collections.abc import Sequence

from app.core.logging import get_logger
from app.domain.discovery import lexical_similarity
from app.domain.memory import ProofCardSchema, UserProfileSchema

logger = get_logger(__name__)

_PAGE_WIDTH = 612
_PAGE_HEIGHT = 792
_LEFT_MARGIN = 48
_BOTTOM_MARGIN = 46


def _pdf_safe_ascii(text: str) -> str:
    """Normalize punctuation and non-Latin-1 symbols so standard Type1 PDF fonts render cleanly."""
    replaced = (
        text.replace("\u2014", " - ")
        .replace("\u2013", "-")
        .replace("\u2018", "'")
        .replace("\u2019", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2022", "*")
        .replace("\u2192", "->")
        .replace("\x00", "")
    )
    return replaced.encode("latin-1", errors="ignore").decode("latin-1")


def _pdf_escape(text: str) -> str:
    safe = _pdf_safe_ascii(text)
    return safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _slugify(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", value.strip()).strip("_")
    return cleaned[:48] or "startup"


def rank_proof_cards_for_startup(
    proof_cards: Sequence[ProofCardSchema],
    *,
    startup_text: str,
    prioritized_proof_ids: Sequence[str] = (),
) -> tuple[list[ProofCardSchema], list[str], dict[str, list[str]]]:
    """Reorder Proof Cards and skills by relevance to the target startup stack."""
    if not proof_cards:
        return [], [], {}

    priority_set = set(prioritized_proof_ids)
    haystack = startup_text.lower()

    scored: list[tuple[float, int, ProofCardSchema]] = []
    matched_tags_by_proof: dict[str, list[str]] = {}
    matched_skills: list[str] = []
    other_skills: list[str] = []
    seen_skills: set[str] = set()

    for idx, card in enumerate(proof_cards):
        terms = [card.headline, *card.tags, card.concrete_details[:400]]
        lex = lexical_similarity(terms, startup_text)
        card_matches: list[str] = []
        for tag in card.tags:
            tag_low = tag.strip().lower()
            if not tag_low:
                continue
            if re.search(rf"\b{re.escape(tag_low)}\b", haystack) or tag_low in haystack:
                card_matches.append(tag_low)
                if tag_low not in seen_skills:
                    seen_skills.add(tag_low)
                    matched_skills.append(tag_low)
            elif tag_low not in seen_skills:
                seen_skills.add(tag_low)
                other_skills.append(tag_low)

        matched_tags_by_proof[card.proof_id] = card_matches
        boost = 0.25 if card.proof_id in priority_set else 0.0
        tag_boost = min(0.2, 0.05 * len(card_matches))
        scored.append((round(lex + boost + tag_boost, 4), -idx, card))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    ordered_cards = [item[2] for item in scored]
    ordered_skills = [*matched_skills, *other_skills]
    return ordered_cards, ordered_skills, matched_tags_by_proof


def render_single_page_resume_pdf(
    *,
    profile: UserProfileSchema,
    ordered_cards: Sequence[ProofCardSchema],
    ordered_skills: Sequence[str],
    matched_tags_by_proof: dict[str, list[str]],
    company_name: str,
) -> bytes:
    """Render a clean, strictly 1-page PDF 1.4 resume tailored to `company_name`."""
    lines_spec: list[tuple[str, str, int, int]] = []  # (font, text, font_size, line_height)

    display_name = (profile.full_name or "Candidate").strip()
    lines_spec.append(("F2", display_name, 16, 20))

    meta_parts: list[str] = []
    if profile.headline:
        meta_parts.append(profile.headline.strip())
    if profile.years_of_experience is not None:
        yrs = (
            str(int(profile.years_of_experience))
            if float(profile.years_of_experience).is_integer()
            else f"{profile.years_of_experience:.1f}"
        )
        meta_parts.append(f"{yrs}+ yrs experience")
    if profile.seniority_level is not None:
        meta_parts.append(profile.seniority_level.value.replace("_", " ").title())
    if profile.preferred_locations:
        meta_parts.append(", ".join(profile.preferred_locations[:3]))
    if meta_parts:
        for wrapped in textwrap.wrap(" | ".join(meta_parts), width=86):
            lines_spec.append(("F1", wrapped, 10, 14))

    if profile.active_links:
        link_str = " | ".join(f"{k}: {v}" for k, v in list(profile.active_links.items())[:3])
        for wrapped in textwrap.wrap(link_str, width=90):
            lines_spec.append(("F1", wrapped, 9, 13))

    summary = (profile.resume_summary or profile.value_proposition or "").strip()
    card_limit = 4 if summary else 5

    lines_spec.append(("F1", "", 6, 8))
    lines_spec.append(("F2", f"SELECTED HIGHLIGHTS FOR {company_name.upper()}", 11, 16))

    for card in ordered_cards[:card_limit]:
        matched = matched_tags_by_proof.get(card.proof_id) or []
        tag_suffix = f" [Matched: {', '.join(matched[:4])}]" if matched else ""
        head_line = f"* {card.headline.strip()}{tag_suffix}"
        for wrapped in textwrap.wrap(head_line, width=82):
            lines_spec.append(("F2", wrapped, 10, 13))
        for wrapped in textwrap.wrap(card.concrete_details.strip(), width=88)[:3]:
            lines_spec.append(("F1", f"  {wrapped}", 9, 12))
        lines_spec.append(("F1", f"  Source: {card.source_url.strip()}", 8, 11))
        lines_spec.append(("F1", "", 4, 5))

    if ordered_skills:
        lines_spec.append(("F2", "CORE SKILLS", 11, 15))
        skills_text = ", ".join(ordered_skills[:18])
        for wrapped in textwrap.wrap(skills_text, width=90):
            lines_spec.append(("F1", wrapped, 9, 13))
        lines_spec.append(("F1", "", 5, 7))

    if summary:
        lines_spec.append(("F2", "EXPERIENCE SUMMARY", 11, 15))
        for wrapped in textwrap.wrap(summary[:900], width=90):
            lines_spec.append(("F1", wrapped, 9, 12))

    # Build PDF content stream bounded strictly to 1 page.
    stream_cmds: list[str] = ["BT"]
    y = _PAGE_HEIGHT - 52
    for font, text, size, step in lines_spec:
        if y < _BOTTOM_MARGIN:
            break
        if text:
            stream_cmds.append(f"/{font} {size} Tf")
            stream_cmds.append(f"1 0 0 1 {_LEFT_MARGIN} {y} Tm")
            stream_cmds.append(f"({_pdf_escape(text)}) Tj")
        y -= step
    stream_cmds.append("ET")
    content_bytes = "\n".join(stream_cmds).encode("latin-1")

    objects: list[bytes] = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R "
            b"/MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R /F2 5 0 R >> >> "
            b"/Contents 6 0 R >>\nendobj\n"
        ),
        (
            b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica "
            b"/Encoding /WinAnsiEncoding >>\nendobj\n"
        ),
        (
            b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold "
            b"/Encoding /WinAnsiEncoding >>\nendobj\n"
        ),
        (
            f"6 0 obj\n<< /Length {len(content_bytes)} >>\nstream\n".encode("ascii")
            + content_bytes
            + b"\nendstream\nendobj\n"
        ),
    ]

    pdf = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj in objects:
        offsets.append(len(pdf))
        pdf.extend(obj)

    xref_pos = len(pdf)
    pdf.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    pdf.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        pdf.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    pdf.extend(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(pdf)


class TailoredResumeService:
    """Builds tailored 1-page PDF resumes per startup with clean fallback to uploaded PDF."""

    def build_tailored_attachment(
        self,
        *,
        profile: UserProfileSchema,
        proof_cards: Sequence[ProofCardSchema],
        company_name: str,
        startup_domain: str = "",
        startup_description: str | None = None,
        funding_summary: str | None = None,
        target_roles: Sequence[str] = (),
        prioritized_proof_ids: Sequence[str] = (),
        fallback_pdf_bytes: bytes | None = None,
        fallback_filename: str | None = None,
    ) -> tuple[str, bytes] | None:
        """Return (filename, pdf_bytes) tailored for the target startup, or fallback PDF."""
        has_tailorable_content = bool(
            proof_cards or (profile.resume_summary and profile.resume_summary.strip())
        )
        if not has_tailorable_content:
            if fallback_pdf_bytes is not None:
                return (fallback_filename or "resume.pdf", fallback_pdf_bytes)
            return None

        startup_text = " | ".join(
            part.strip()
            for part in (
                company_name,
                startup_domain,
                startup_description or "",
                funding_summary or "",
                " ".join(target_roles),
            )
            if part and part.strip()
        )
        ordered_cards, ordered_skills, matched_by_proof = rank_proof_cards_for_startup(
            proof_cards,
            startup_text=startup_text,
            prioritized_proof_ids=prioritized_proof_ids,
        )

        try:
            pdf_bytes = render_single_page_resume_pdf(
                profile=profile,
                ordered_cards=ordered_cards,
                ordered_skills=ordered_skills,
                matched_tags_by_proof=matched_by_proof,
                company_name=company_name,
            )
            candidate_slug = _slugify(profile.full_name or "Candidate")
            company_slug = _slugify(company_name)
            filename = f"{candidate_slug}_Resume_{company_slug}.pdf"
            return filename, pdf_bytes
        except Exception as exc:
            logger.warning(
                "resume_tailor_failed_falling_back",
                company=company_name,
                error_type=type(exc).__name__,
            )
            if fallback_pdf_bytes is not None:
                return (fallback_filename or "resume.pdf", fallback_pdf_bytes)
            return None
