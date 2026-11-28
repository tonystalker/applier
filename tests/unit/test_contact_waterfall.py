"""Unit tests for the Verified-Only Contact Waterfall, verifier, and career-page fallback."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from pgvector.sqlalchemy import Vector
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

from app.db.base import Base
from app.db.repositories import SharedStartupRepository
from app.domain.discovery import ContactCandidate, EmailVerificationResult
from app.domain.enums import EmployeeBand, VerificationStatus, WorkspaceMode
from app.services.contact_waterfall import (
    CareerPageContactScraper,
    ContactWaterfallService,
)


@compiles(Vector, "sqlite")
def _compile_pgvector_for_sqlite(_element: object, _compiler: object, **_kw: object) -> str:
    return "TEXT"


@pytest.fixture
async def db_session() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()


class _FakeProvider:
    def __init__(self, name: str, contacts: list[ContactCandidate]) -> None:
        self.name = name
        self._contacts = contacts
        self.called = 0

    async def find_contacts(
        self,
        *,
        domain: str,
        company_name: str,
        target_roles: list[str],
        website_url: str,
    ) -> list[ContactCandidate]:
        del domain, company_name, target_roles, website_url
        self.called += 1
        return list(self._contacts)


class _FakeVerifier:
    name = "fake_verifier"

    def __init__(self, statuses: dict[str, VerificationStatus]) -> None:
        self._statuses = statuses

    async def verify_email(self, email: str) -> EmailVerificationResult:
        status = self._statuses.get(email.lower(), VerificationStatus.UNVERIFIED)
        return EmailVerificationResult(
            email=email.lower(),
            status=status,
            provider=self.name,
            is_deliverable=(status == VerificationStatus.VERIFIED),
        )


@pytest.mark.asyncio
async def test_waterfall_rejects_catch_all_and_bounced_and_picks_role_fit(
    db_session: AsyncSession,
) -> None:
    repo = SharedStartupRepository(db_session)
    startup = await repo.upsert_startup(
        domain="acme-db.dev",
        company_name="AcmeDB",
        website_url="https://acme-db.dev",
        employee_band=EmployeeBand.BAND_1_30,
    )

    p1 = _FakeProvider(
        "bytemine",
        [
            ContactCandidate(
                full_name="CatchAll Person",
                role_title="CTO",
                contact_email="catchall@acme-db.dev",
                email_source="https://acme-db.dev/team",
                provider_name="bytemine",
                verification_status=VerificationStatus.VERIFIED,
            )
        ],
    )
    p2 = _FakeProvider(
        "prospeo",
        [
            ContactCandidate(
                full_name="Recruiter Bob",
                role_title="Recruiter",
                contact_email="bob@acme-db.dev",
                email_source="https://acme-db.dev/team",
                provider_name="prospeo",
                verification_status=VerificationStatus.UNVERIFIED,
            ),
            ContactCandidate(
                full_name="Jane Founder",
                role_title="Co-Founder & CEO",
                contact_email="jane@acme-db.dev",
                email_source="https://acme-db.dev/about",
                provider_name="prospeo",
                verification_status=VerificationStatus.UNVERIFIED,
            ),
        ],
    )
    verifier = _FakeVerifier(
        {
            "catchall@acme-db.dev": VerificationStatus.CATCH_ALL,
            "bob@acme-db.dev": VerificationStatus.VERIFIED,
            "jane@acme-db.dev": VerificationStatus.VERIFIED,
        }
    )

    waterfall = ContactWaterfallService(providers=[p1, p2], verifier=verifier, retry_days=7)
    outcome, saved = await waterfall.resolve_contact_for_startup(
        startup_repo=repo,
        startup_id=startup.id,
        domain=startup.domain,
        company_name=startup.company_name,
        website_url=startup.website_url,
        employee_band=EmployeeBand.BAND_1_30,
        mode=WorkspaceMode.JOB_HUNT,
    )

    assert outcome.resolved is True
    assert outcome.contact is not None
    assert outcome.contact.contact_email == "jane@acme-db.dev"
    assert outcome.contact.email_source == "https://acme-db.dev/about"
    assert any("catchall@acme-db.dev:verifier_catch_all" in r for r in outcome.rejections)
    assert saved is not None

    # Second call should hit shared_contacts cache without invoking external providers again.
    p1_calls_before, p2_calls_before = p1.called, p2.called
    cached_outcome, cached_saved = await waterfall.resolve_contact_for_startup(
        startup_repo=repo,
        startup_id=startup.id,
        domain=startup.domain,
        company_name=startup.company_name,
        website_url=startup.website_url,
        employee_band=EmployeeBand.BAND_1_30,
        mode=WorkspaceMode.JOB_HUNT,
    )
    assert cached_outcome.resolved is True
    assert cached_outcome.providers_tried == ["shared_cache"]
    assert cached_saved is not None
    assert p1.called == p1_calls_before and p2.called == p2_calls_before

    # If Jane's email bounces globally, she is never returned again.
    assert await repo.mark_contact_bounced("jane@acme-db.dev") is True
    after_bounce, _ = await waterfall.resolve_contact_for_startup(
        startup_repo=repo,
        startup_id=startup.id,
        domain=startup.domain,
        company_name=startup.company_name,
        website_url=startup.website_url,
        employee_band=EmployeeBand.BAND_1_30,
        mode=WorkspaceMode.JOB_HUNT,
    )
    assert after_bounce.resolved is True
    assert after_bounce.contact is not None
    assert after_bounce.contact.contact_email == "bob@acme-db.dev"


@pytest.mark.asyncio
async def test_career_page_company_email_fallback_and_7_day_retry(
    db_session: AsyncSession,
) -> None:
    repo = SharedStartupRepository(db_session)
    startup = await repo.upsert_startup(
        domain="stealth-infra.io",
        company_name="StealthInfra",
        website_url="https://stealth-infra.io",
        employee_band=EmployeeBand.BAND_1_30,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/careers":
            return httpx.Response(
                200,
                text="<html>Join us! Email jobs@stealth-infra.io or external@gmail.com</html>",
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        scraper = CareerPageContactScraper(http_client=client)
        verifier = _FakeVerifier({"jobs@stealth-infra.io": VerificationStatus.VERIFIED})
        waterfall = ContactWaterfallService(
            providers=[_FakeProvider("bytemine", [])],
            career_page_scraper=scraper,
            verifier=verifier,
            retry_days=7,
        )
        outcome, saved = await waterfall.resolve_contact_for_startup(
            startup_repo=repo,
            startup_id=startup.id,
            domain=startup.domain,
            company_name=startup.company_name,
            website_url=startup.website_url,
            employee_band=EmployeeBand.BAND_1_30,
            mode=WorkspaceMode.JOB_HUNT,
        )

    assert outcome.resolved is True
    assert outcome.contact is not None
    assert outcome.contact.contact_email == "jobs@stealth-infra.io"
    assert outcome.contact.email_source == "https://stealth-infra.io/careers"
    assert outcome.contact.is_generic_company_email is True
    assert saved is not None

    # When even career-page email fails verification, enter 7-day RETRYING_CONTACT.
    now = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        scraper = CareerPageContactScraper(http_client=client)
        strict_waterfall = ContactWaterfallService(
            providers=[_FakeProvider("bytemine", [])],
            career_page_scraper=scraper,
            verifier=_FakeVerifier({"jobs@stealth-infra.io": VerificationStatus.INVALID}),
            retry_days=7,
        )
        startup2 = await repo.upsert_startup(
            domain="stealth-infra-2.io",
            company_name="StealthInfra2",
            website_url="https://stealth-infra-2.io",
        )
        unresolved, saved_none = await strict_waterfall.resolve_contact_for_startup(
            startup_repo=repo,
            startup_id=startup2.id,
            domain=startup2.domain,
            company_name=startup2.company_name,
            website_url=startup2.website_url,
            employee_band=EmployeeBand.BAND_1_30,
            mode=WorkspaceMode.JOB_HUNT,
            now=now,
        )

    assert unresolved.resolved is False
    assert saved_none is None
    assert unresolved.retry_until == now + timedelta(days=7)
