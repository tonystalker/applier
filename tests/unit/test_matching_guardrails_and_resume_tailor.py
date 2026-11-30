"""Unit tests for experience/seniority/location guardrails and 1-page PDF resume tailoring."""

from __future__ import annotations

import io
from datetime import UTC, datetime

from pypdf import PdfReader

from app.domain.discovery import (
    evaluate_candidate_eligibility,
    infer_candidate_experience_from_text,
    matches_preferred_locations,
    parse_startup_hiring_requirements,
)
from app.domain.enums import ProofCategory, SeniorityLevel, WorkspaceMode
from app.domain.memory import ProofCardSchema, UserProfileSchema
from app.services.pdf_parser import PDFParserService
from app.services.resume_tailor import (
    TailoredResumeService,
    rank_proof_cards_for_startup,
)


def test_infer_candidate_experience_from_text() -> None:
    yrs, sen = infer_candidate_experience_from_text(
        "Software Engineer with 2 years of experience building Go and Python APIs."
    )
    assert yrs == 2.0
    assert sen == SeniorityLevel.EARLY_CAREER

    yrs_sr, sen_sr = infer_candidate_experience_from_text(
        "Senior Backend Engineer with 6+ years of experience in distributed systems."
    )
    assert yrs_sr == 6.0
    assert sen_sr == SeniorityLevel.SENIOR

    yrs_staff, sen_staff = infer_candidate_experience_from_text(
        "Staff Engineer leading platform infrastructure."
    )
    assert yrs_staff is None
    assert sen_staff == SeniorityLevel.STAFF_PLUS

    _, sen_grad = infer_candidate_experience_from_text(
        "New Grad Computer Science 2026 seeking backend engineering roles."
    )
    assert sen_grad == SeniorityLevel.NEW_GRAD

    _, sen_intern = infer_candidate_experience_from_text(
        "Software Engineering Intern, Summer 2025."
    )
    assert sen_intern == SeniorityLevel.INTERN

    # Must NOT false-positive "internal" or "international" as INTERN
    assert infer_candidate_experience_from_text(
        "Built internal developer tools and international payment APIs."
    ) == (None, None)

    # En-dash work history span (2022 - 2025)
    yrs_en, sen_en = infer_candidate_experience_from_text("Software Engineer, 2022\u20132025.")
    assert yrs_en == 3.0
    assert sen_en == SeniorityLevel.MID

    assert infer_candidate_experience_from_text("") == (None, None)


def test_parse_startup_hiring_requirements() -> None:
    req_sen, min_yrs, roles, remote_ok = parse_startup_hiring_requirements(
        title="Acme Infra",
        description=(
            "Hiring Senior Backend Engineer with at least 5+ years of experience in Go. "
            "Fully remote team."
        ),
        location="San Francisco, CA",
    )
    assert req_sen == SeniorityLevel.SENIOR
    assert min_yrs == 5.0
    assert "Backend Engineer" in roles
    assert remote_ok is True

    # Must NOT treat company age ("founded 5 years ago") as min_years_experience
    req_sen2, min_yrs2, _, remote2 = parse_startup_hiring_requirements(
        title="Legacy Co",
        description="Founded 5 years ago. Hiring a New Grad Software Engineer, onsite only.",
        location="Austin, TX",
    )
    assert req_sen2 == SeniorityLevel.NEW_GRAD
    assert min_yrs2 is None
    assert remote2 is False

    # Non-remote explicit phrasing ("no remote", "not remote") + Senior Mobile + 5-8 range
    req_sen3, min_yrs3, roles3, remote3 = parse_startup_hiring_requirements(
        title="Onsite Co",
        description=(
            "Hiring Senior Mobile Engineer with 5-8 years of experience. Onsite only, no remote."
        ),
        location="New York, NY",
    )
    assert req_sen3 == SeniorityLevel.SENIOR
    assert min_yrs3 == 5.0
    assert "Mobile Engineer" in roles3
    assert remote3 is False


def test_matches_preferred_locations() -> None:
    assert matches_preferred_locations(
        preferred_locations=["SF", "NYC"],
        startup_location="San Francisco, CA",
    ) == (True, None)

    assert matches_preferred_locations(
        preferred_locations=["United States"],
        startup_location="Austin, TX",
    ) == (True, None)

    assert matches_preferred_locations(
        preferred_locations=["Remote"],
        startup_location="Berlin, Germany",
        startup_remote_ok=True,
    ) == (True, None)

    ok, reason = matches_preferred_locations(
        preferred_locations=["Remote"],
        startup_location="San Francisco, CA",
        startup_remote_ok=False,
        startup_description="Onsite only in SF, no remote work",
    )
    assert ok is False
    assert reason is not None and "location_mismatch" in reason

    ok_city, _ = matches_preferred_locations(
        preferred_locations=["New York"],
        startup_location="London, UK",
        startup_remote_ok=False,
    )
    assert ok_city is False


def test_evaluate_candidate_eligibility_hard_blocks_early_career_from_senior_staff() -> None:
    early_profile = UserProfileSchema(
        full_name="Sam Junior",
        years_of_experience=1.5,
        seniority_level=SeniorityLevel.EARLY_CAREER,
        preferred_locations=["Remote", "NYC"],
    )

    # Hard-blocked from Senior / 5+ years role
    ok_sr, reason_sr = evaluate_candidate_eligibility(
        profile=early_profile,
        startup_required_seniority=SeniorityLevel.SENIOR,
        startup_min_years=5.0,
        startup_location="Remote",
        startup_remote_ok=True,
    )
    assert ok_sr is False
    assert reason_sr is not None and "seniority_mismatch" in reason_sr

    # Hard-blocked from Staff+ role even if min_years & required_seniority omitted
    ok_staff_role, reason_staff_role = evaluate_candidate_eligibility(
        profile=early_profile,
        startup_required_seniority=None,
        startup_target_roles=["Staff Software Engineer"],
        startup_remote_ok=True,
    )
    assert ok_staff_role is False
    assert reason_staff_role is not None and "seniority_mismatch" in reason_staff_role

    # Hard-blocked from Staff+ role even if min_years omitted
    ok_staff, _ = evaluate_candidate_eligibility(
        profile=early_profile,
        startup_required_seniority=SeniorityLevel.STAFF_PLUS,
        startup_remote_ok=True,
    )
    assert ok_staff is False

    # Allowed for early-career / unspecified seniority matching location
    ok_fit, reason_fit = evaluate_candidate_eligibility(
        profile=early_profile,
        startup_required_seniority=SeniorityLevel.EARLY_CAREER,
        startup_min_years=1.0,
        startup_location="New York, NY",
    )
    assert ok_fit is True
    assert reason_fit is None

    # Product Marketing mode does not block on engineering seniority requirements
    ok_gtm, _ = evaluate_candidate_eligibility(
        profile=early_profile,
        startup_required_seniority=SeniorityLevel.STAFF_PLUS,
        startup_min_years=8.0,
        startup_location="New York, NY",
        workspace_mode=WorkspaceMode.PRODUCT_MARKETING,
    )
    assert ok_gtm is True


def test_dynamic_1page_resume_tailoring_reorders_proofs_and_falls_back() -> None:
    profile = UserProfileSchema(
        full_name="Alice Chen",
        headline="Backend & Systems Engineer",
        years_of_experience=4.0,
        seniority_level=SeniorityLevel.MID,
        preferred_locations=["San Francisco", "Remote"],
        active_links={"github": "https://github.com/alice"},
        resume_summary="Built high-throughput distributed storage systems and SQL query engines.",
    )
    react_card = ProofCardSchema(
        proof_id="proof_react",
        source_url="https://github.com/alice/ui-kit",
        category=ProofCategory.PROJECT,
        headline="Built accessible React component kit",
        concrete_details="Zero-dependency design primitives with keyboard navigation",
        tags=["react", "typescript", "css"],
    )
    go_card = ProofCardSchema(
        proof_id="proof_go",
        source_url="https://github.com/alice/bitcask-go",
        category=ProofCategory.PROJECT,
        headline="Built Bitcask Go storage engine",
        concrete_details="100k ops/sec append-only log with Raft compaction",
        tags=["go", "storage", "raft", "distributed"],
    )

    ordered, skills, matched = rank_proof_cards_for_startup(
        [react_card, go_card],
        startup_text="FastVault | Distributed Go storage infrastructure with Raft",
    )
    assert ordered[0].proof_id == "proof_go"
    assert skills[0] in {"go", "storage", "raft", "distributed"}
    assert "go" in matched["proof_go"]

    service = TailoredResumeService()
    built = service.build_tailored_attachment(
        profile=profile,
        proof_cards=[react_card, go_card],
        company_name="FastVault",
        startup_domain="fastvault.dev",
        startup_description="Distributed Go storage engine with Raft consensus",
    )
    assert built is not None
    filename, pdf_bytes = built
    assert filename == "Alice_Chen_Resume_FastVault.pdf"
    assert pdf_bytes.startswith(b"%PDF-1.4")

    reader = PdfReader(io.BytesIO(pdf_bytes))
    assert len(reader.pages) == 1
    extracted = PDFParserService().extract_text_sync(pdf_bytes)
    assert "SELECTED HIGHLIGHTS FOR FASTVAULT" in extracted
    assert "Built Bitcask Go storage engine" in extracted
    assert extracted.index("Built Bitcask Go storage engine") < extracted.index(
        "Built accessible React component kit"
    )

    # Accented Latin-1 + 5 verbose cards preserve CORE SKILLS & EXPERIENCE SUMMARY on 1 page
    accented_profile = profile.model_copy(update={"full_name": "José García"})
    extra_cards = [
        go_card,
        react_card,
        *[
            ProofCardSchema(
                proof_id=f"proof_extra_{i}",
                source_url=f"https://github.com/alice/proj{i}",
                category=ProofCategory.PROJECT,
                headline=f"Built distributed pipeline component {i} for cloud infrastructure",
                concrete_details=" ".join(["Detailed latency benchmark metrics."] * 10),
                tags=[f"tag{i}"],
            )
            for i in range(3)
        ],
    ]
    built_accented = service.build_tailored_attachment(
        profile=accented_profile,
        proof_cards=extra_cards,
        company_name="FastVault",
        startup_description="Distributed Go storage",
    )
    assert built_accented is not None
    _, acc_bytes = built_accented
    assert b"/WinAnsiEncoding" in acc_bytes
    acc_reader = PdfReader(io.BytesIO(acc_bytes))
    assert len(acc_reader.pages) == 1
    acc_text = PDFParserService().extract_text_sync(acc_bytes)
    assert "José García" in acc_text
    assert "CORE SKILLS" in acc_text
    assert "EXPERIENCE SUMMARY" in acc_text

    # Clean fallback to uploaded PDF when no proof cards or summary exist
    empty_profile = UserProfileSchema()
    raw_fallback = b"%PDF-1.4\nfallback"
    fb = (
        service.build_tailored_attachment(
            profile=empty_profile,
            proof_cards=[],
            company_name="FastVault",
            fallback_pdf_bytes=raw_fallback,
            fallback_filename="Uploaded_CV.pdf",
            now_unused=None,
        )
        if False
        else service.build_tailored_attachment(
            profile=empty_profile,
            proof_cards=[],
            company_name="FastVault",
            fallback_pdf_bytes=raw_fallback,
            fallback_filename="Uploaded_CV.pdf",
        )
    )
    assert fb == ("Uploaded_CV.pdf", raw_fallback)
    assert datetime.now(UTC) is not None
