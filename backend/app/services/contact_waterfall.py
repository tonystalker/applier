"""Verified-only contact enrichment waterfall, career-page fallback, and email verifier."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol, runtime_checkable
from urllib.parse import urlparse

import httpx

from app.core.config import Settings
from app.core.logging import get_logger
from app.db.models import SharedContact
from app.db.repositories import SharedStartupRepository
from app.domain.crawler import InvalidSourceURLError, normalize_source_url
from app.domain.discovery import (
    ContactCandidate,
    ContactResolutionOutcome,
    EmailVerificationResult,
    is_generic_company_email,
    is_valid_email_syntax,
    route_target_roles,
    score_role_fit,
)
from app.domain.enums import EmployeeBand, VerificationStatus, WorkspaceMode

logger = get_logger(__name__)

_EMAIL_EXTRACT_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")


@runtime_checkable
class ContactEnrichmentProvider(Protocol):
    """Pluggable B2B contact enrichment provider (Bytemine, Prospeo, Apollo, Hunter, etc.)."""

    @property
    def name(self) -> str:
        """Short identifier of the enrichment provider."""

    async def find_contacts(
        self,
        *,
        domain: str,
        company_name: str,
        target_roles: list[str],
        website_url: str,
    ) -> list[ContactCandidate]:
        """Search for decision-maker contacts with verifiable `email_source` URLs."""


@runtime_checkable
class EmailVerifier(Protocol):
    """Mandatory email deliverability verifier rejecting catch-all and invalid addresses."""

    @property
    def name(self) -> str:
        """Identifier of the verification service."""

    async def verify_email(self, email: str) -> EmailVerificationResult:
        """Verify deliverability status for a candidate email address."""


def _map_verification_status(raw_status: Any) -> VerificationStatus:
    text = str(raw_status or "").strip().lower()
    if text in {"valid", "verified", "deliverable", "ok", "safe"}:
        return VerificationStatus.VERIFIED
    if text in {"catch_all", "catch-all", "accept_all", "accept-all", "risky", "unknown"}:
        return VerificationStatus.CATCH_ALL
    if text in {"invalid", "undeliverable", "bounced", "disposable", "bad"}:
        return VerificationStatus.INVALID
    return VerificationStatus.UNVERIFIED


def _safe_source_url(raw_url: Any, fallback_url: str) -> str | None:
    candidate = str(raw_url or "").strip() or fallback_url
    try:
        return normalize_source_url(candidate)
    except InvalidSourceURLError:
        return None


class BytemineProvider:
    """Bytemine contact enrichment connector."""

    name = "bytemine"

    def __init__(
        self,
        *,
        api_key: str | None,
        base_url: str = "https://api.bytemine.ai",
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 15.0,
    ) -> None:
        self._api_key = (api_key or "").strip() or None
        self._base_url = base_url.rstrip("/")
        self._http_client = http_client
        self._timeout_seconds = timeout_seconds

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> BytemineProvider:
        api_key = (
            settings.bytemine_api_key.get_secret_value() if settings.bytemine_api_key else None
        )
        return cls(api_key=api_key, base_url=settings.bytemine_base_url, http_client=http_client)

    async def find_contacts(
        self,
        *,
        domain: str,
        company_name: str,
        target_roles: list[str],
        website_url: str,
    ) -> list[ContactCandidate]:
        del company_name
        if not self._api_key:
            return []
        endpoint = f"{self._base_url}/v1/contacts/search"
        headers = {"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"}
        payload = {"domain": domain, "titles": target_roles, "limit": 5}

        async def _send(client: httpx.AsyncClient) -> httpx.Response:
            return await client.post(
                endpoint,
                headers=headers,
                json=payload,
                timeout=self._timeout_seconds,
            )

        try:
            if self._http_client is not None:
                resp = await _send(self._http_client)
            else:
                async with httpx.AsyncClient() as client:
                    resp = await _send(client)
        except httpx.HTTPError:
            return []

        if resp.status_code >= 400:
            return []
        try:
            data = resp.json()
        except ValueError:
            return []
        rows = data.get("contacts") or data.get("results") or [] if isinstance(data, dict) else []
        return _parse_provider_contacts(
            rows,
            provider_name=self.name,
            fallback_source=website_url,
        )


class ProspeoProvider:
    """Prospeo domain & decision-maker enrichment connector."""

    name = "prospeo"

    def __init__(
        self,
        *,
        api_key: str | None,
        base_url: str = "https://api.prospeo.io",
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 15.0,
    ) -> None:
        self._api_key = (api_key or "").strip() or None
        self._base_url = base_url.rstrip("/")
        self._http_client = http_client
        self._timeout_seconds = timeout_seconds

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> ProspeoProvider:
        api_key = settings.prospeo_api_key.get_secret_value() if settings.prospeo_api_key else None
        return cls(api_key=api_key, base_url=settings.prospeo_base_url, http_client=http_client)

    async def find_contacts(
        self,
        *,
        domain: str,
        company_name: str,
        target_roles: list[str],
        website_url: str,
    ) -> list[ContactCandidate]:
        del company_name
        if not self._api_key:
            return []
        endpoint = f"{self._base_url}/domain-search"
        headers = {"X-KEY": self._api_key, "Content-Type": "application/json"}
        payload = {"company": domain, "titles": target_roles, "limit": 5}

        async def _send(client: httpx.AsyncClient) -> httpx.Response:
            return await client.post(
                endpoint,
                headers=headers,
                json=payload,
                timeout=self._timeout_seconds,
            )

        try:
            if self._http_client is not None:
                resp = await _send(self._http_client)
            else:
                async with httpx.AsyncClient() as client:
                    resp = await _send(client)
        except httpx.HTTPError:
            return []

        if resp.status_code >= 400:
            return []
        try:
            data = resp.json()
        except ValueError:
            return []
        response_obj = data.get("response") if isinstance(data, dict) else None
        raw_list = (
            response_obj.get("email_list")
            if isinstance(response_obj, dict)
            else (data.get("email_list") if isinstance(data, dict) else [])
        )
        return _parse_provider_contacts(
            raw_list or [],
            provider_name=self.name,
            fallback_source=website_url,
        )


class ApolloProvider:
    """Apollo.io people enrichment connector."""

    name = "apollo"

    def __init__(
        self,
        *,
        api_key: str | None,
        base_url: str = "https://api.apollo.io",
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 15.0,
    ) -> None:
        self._api_key = (api_key or "").strip() or None
        self._base_url = base_url.rstrip("/")
        self._http_client = http_client
        self._timeout_seconds = timeout_seconds

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> ApolloProvider:
        api_key = settings.apollo_api_key.get_secret_value() if settings.apollo_api_key else None
        return cls(api_key=api_key, base_url=settings.apollo_base_url, http_client=http_client)

    async def find_contacts(
        self,
        *,
        domain: str,
        company_name: str,
        target_roles: list[str],
        website_url: str,
    ) -> list[ContactCandidate]:
        del company_name
        if not self._api_key:
            return []
        endpoint = f"{self._base_url}/v1/mixed_people/search"
        headers = {"X-Api-Key": self._api_key, "Content-Type": "application/json"}
        payload = {
            "q_organization_domains": domain,
            "person_titles": target_roles,
            "per_page": 5,
        }

        async def _send(client: httpx.AsyncClient) -> httpx.Response:
            return await client.post(
                endpoint,
                headers=headers,
                json=payload,
                timeout=self._timeout_seconds,
            )

        try:
            if self._http_client is not None:
                resp = await _send(self._http_client)
            else:
                async with httpx.AsyncClient() as client:
                    resp = await _send(client)
        except httpx.HTTPError:
            return []

        if resp.status_code >= 400:
            return []
        try:
            data = resp.json()
        except ValueError:
            return []
        people = data.get("people") or [] if isinstance(data, dict) else []
        return _parse_provider_contacts(
            people,
            provider_name=self.name,
            fallback_source=website_url,
        )


class HunterProvider:
    """Hunter.io domain-search enrichment connector."""

    name = "hunter"

    def __init__(
        self,
        *,
        api_key: str | None,
        base_url: str = "https://api.hunter.io",
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 15.0,
    ) -> None:
        self._api_key = (api_key or "").strip() or None
        self._base_url = base_url.rstrip("/")
        self._http_client = http_client
        self._timeout_seconds = timeout_seconds

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> HunterProvider:
        api_key = settings.hunter_api_key.get_secret_value() if settings.hunter_api_key else None
        return cls(api_key=api_key, base_url=settings.hunter_base_url, http_client=http_client)

    async def find_contacts(
        self,
        *,
        domain: str,
        company_name: str,
        target_roles: list[str],
        website_url: str,
    ) -> list[ContactCandidate]:
        del company_name, target_roles
        if not self._api_key:
            return []
        endpoint = f"{self._base_url}/v2/domain-search"
        params: dict[str, str | int] = {"domain": domain, "api_key": self._api_key, "limit": 5}

        async def _send(client: httpx.AsyncClient) -> httpx.Response:
            return await client.get(endpoint, params=params, timeout=self._timeout_seconds)

        try:
            if self._http_client is not None:
                resp = await _send(self._http_client)
            else:
                async with httpx.AsyncClient() as client:
                    resp = await _send(client)
        except httpx.HTTPError:
            return []

        if resp.status_code >= 400:
            return []
        try:
            data = resp.json()
        except ValueError:
            return []
        data_obj = data.get("data") if isinstance(data, dict) else None
        emails = data_obj.get("emails") or [] if isinstance(data_obj, dict) else []
        candidates: list[ContactCandidate] = []
        for row in emails:
            if not isinstance(row, dict):
                continue
            email = str(row.get("value") or "").strip().lower()
            if not email or not is_valid_email_syntax(email):
                continue
            first = str(row.get("first_name") or "").strip()
            last = str(row.get("last_name") or "").strip()
            full_name = f"{first} {last}".strip() or email.split("@", 1)[0]
            sources = row.get("sources") or []
            raw_source = (
                sources[0].get("uri")
                if isinstance(sources, list) and sources and isinstance(sources[0], dict)
                else None
            )
            source_url = _safe_source_url(raw_source, website_url)
            if not source_url:
                continue
            ver_obj = row.get("verification")
            ver_dict = ver_obj if isinstance(ver_obj, dict) else {}
            status = _map_verification_status(ver_dict.get("status"))
            candidates.append(
                ContactCandidate(
                    full_name=full_name,
                    role_title=str(row.get("position") or "").strip() or None,
                    contact_email=email,
                    email_source=source_url,
                    provider_name=self.name,
                    verification_status=status,
                    is_generic_company_email=(
                        str(row.get("type") or "").lower() == "generic"
                        or is_generic_company_email(email)
                    ),
                    linkedin_url=str(row.get("linkedin") or "").strip() or None,
                    x_handle=str(row.get("twitter") or "").strip() or None,
                )
            )
        return candidates


def _parse_provider_contacts(
    rows: list[Any],
    *,
    provider_name: str,
    fallback_source: str,
) -> list[ContactCandidate]:
    candidates: list[ContactCandidate] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        email = str(row.get("email") or row.get("contact_email") or "").strip().lower()
        if not email or not is_valid_email_syntax(email):
            continue
        raw_source = row.get("email_source") or row.get("source_url") or row.get("linkedin_url")
        source_url = _safe_source_url(raw_source, fallback_source)
        if not source_url:
            continue

        full_name = str(
            row.get("full_name")
            or row.get("name")
            or f"{row.get('first_name', '')} {row.get('last_name', '')}".strip()
            or email.split("@", 1)[0]
        ).strip()
        role_title = str(row.get("role_title") or row.get("title") or "").strip() or None
        raw_status = row.get("verification_status") or row.get("email_status") or row.get("status")
        status = _map_verification_status(raw_status)
        candidates.append(
            ContactCandidate(
                full_name=full_name[:200],
                role_title=role_title[:160] if role_title else None,
                contact_email=email,
                email_source=source_url,
                provider_name=provider_name,
                verification_status=status,
                is_generic_company_email=is_generic_company_email(email),
                linkedin_url=str(row.get("linkedin_url") or "").strip() or None,
                x_handle=str(row.get("x_handle") or row.get("twitter_url") or "").strip() or None,
            )
        )
    return candidates


class CareerPageContactScraper:
    """Scrapes public career/about/team/contact pages for verified `company_email` fallback."""

    name = "career_page"

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 10.0,
        candidate_paths: tuple[str, ...] = ("/careers", "/jobs", "/about", "/team", "/contact", ""),
    ) -> None:
        self._http_client = http_client
        self._timeout_seconds = timeout_seconds
        self._candidate_paths = candidate_paths

    async def find_contacts(
        self,
        *,
        domain: str,
        company_name: str,
        target_roles: list[str],
        website_url: str,
    ) -> list[ContactCandidate]:
        del target_roles
        base = website_url.rstrip("/")
        bare_domain = domain.lower().removeprefix("www.")
        seen_emails: set[str] = set()
        found: list[ContactCandidate] = []

        async def _fetch(client: httpx.AsyncClient, url: str) -> str | None:
            try:
                resp = await client.get(
                    url,
                    follow_redirects=True,
                    timeout=self._timeout_seconds,
                    headers={"User-Agent": "outreach-agent-saas/0.1"},
                )
                if resp.status_code >= 400:
                    return None
                return resp.text
            except httpx.HTTPError:
                return None

        async def _scan(client: httpx.AsyncClient) -> None:
            for path in self._candidate_paths:
                page_url = f"{base}{path}"
                try:
                    normalized_page = normalize_source_url(page_url)
                except InvalidSourceURLError:
                    continue
                body = await _fetch(client, normalized_page)
                if not body:
                    continue
                for raw_match in _EMAIL_EXTRACT_RE.findall(body):
                    email = raw_match.strip().lower()
                    if email in seen_emails or not is_valid_email_syntax(email):
                        continue
                    email_domain = urlparse(f"https://{email.split('@', 1)[1]}").hostname or ""
                    if email_domain != bare_domain and not email_domain.endswith(f".{bare_domain}"):
                        continue
                    seen_emails.add(email)
                    is_generic = is_generic_company_email(email)
                    found.append(
                        ContactCandidate(
                            full_name=(
                                f"{company_name} Team" if is_generic else email.split("@", 1)[0]
                            ),
                            role_title="Company Contact" if is_generic else None,
                            contact_email=email,
                            email_source=normalized_page,
                            provider_name=self.name,
                            # Must still pass EmailVerifier before outreach!
                            verification_status=VerificationStatus.UNVERIFIED,
                            is_generic_company_email=is_generic,
                        )
                    )

        if self._http_client is not None:
            await _scan(self._http_client)
        else:
            async with httpx.AsyncClient() as client:
                await _scan(client)

        return found


class HTTPEmailVerifier:
    """External HTTP email verification adapter enforcing verified-only deliverability."""

    name = "http_email_verifier"

    def __init__(
        self,
        *,
        api_key: str | None,
        base_url: str | None,
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 10.0,
    ) -> None:
        self._api_key = (api_key or "").strip() or None
        self._base_url = base_url.rstrip("/") if base_url else None
        self._http_client = http_client
        self._timeout_seconds = timeout_seconds

    @property
    def is_configured(self) -> bool:
        """Return True when an external email verification endpoint is configured."""
        return bool(self._base_url and self._api_key)

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> HTTPEmailVerifier:
        api_key = (
            settings.email_verifier_api_key.get_secret_value()
            if settings.email_verifier_api_key
            else None
        )
        return cls(
            api_key=api_key,
            base_url=settings.email_verifier_base_url,
            http_client=http_client,
        )

    async def verify_email(self, email: str) -> EmailVerificationResult:
        """Verify an email address via configured verifier API; fail closed if unconfigured."""
        cleaned = email.strip().lower()
        if not is_valid_email_syntax(cleaned):
            return EmailVerificationResult(
                email=cleaned,
                status=VerificationStatus.INVALID,
                provider=self.name,
                is_deliverable=False,
                reason="invalid_syntax",
            )
        if not self._base_url or not self._api_key:
            return EmailVerificationResult(
                email=cleaned,
                status=VerificationStatus.UNVERIFIED,
                provider=self.name,
                is_deliverable=False,
                reason="verifier_not_configured",
            )

        endpoint = f"{self._base_url}/verify"
        headers = {"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"}
        payload = {"email": cleaned}

        async def _send(client: httpx.AsyncClient) -> httpx.Response:
            return await client.post(
                endpoint,
                headers=headers,
                json=payload,
                timeout=self._timeout_seconds,
            )

        try:
            if self._http_client is not None:
                resp = await _send(self._http_client)
            else:
                async with httpx.AsyncClient() as client:
                    resp = await _send(client)
        except httpx.HTTPError as exc:
            return EmailVerificationResult(
                email=cleaned,
                status=VerificationStatus.UNVERIFIED,
                provider=self.name,
                is_deliverable=False,
                reason=f"verifier_http_error:{type(exc).__name__}",
            )

        if resp.status_code >= 400:
            return EmailVerificationResult(
                email=cleaned,
                status=VerificationStatus.UNVERIFIED,
                provider=self.name,
                is_deliverable=False,
                reason=f"verifier_status:{resp.status_code}",
            )
        try:
            data = resp.json()
        except ValueError:
            return EmailVerificationResult(
                email=cleaned,
                status=VerificationStatus.UNVERIFIED,
                provider=self.name,
                is_deliverable=False,
                reason="verifier_invalid_json",
            )

        raw_status = (
            data.get("status")
            or data.get("result")
            or data.get("deliverability")
            or ("valid" if data.get("is_deliverable") else "unverified")
        )
        status = _map_verification_status(raw_status)
        return EmailVerificationResult(
            email=cleaned,
            status=status,
            provider=self.name,
            is_deliverable=(status == VerificationStatus.VERIFIED),
            reason=str(data.get("reason") or "") or None,
        )


class ContactWaterfallService:
    """Verified-only enrichment waterfall with role routing, source URLs, and 7-day retries."""

    def __init__(
        self,
        *,
        providers: Sequence[ContactEnrichmentProvider] = (),
        career_page_scraper: ContactEnrichmentProvider | None = None,
        verifier: EmailVerifier | None = None,
        retry_days: int = 7,
        require_explicit_verifier: bool = False,
    ) -> None:
        self._providers = list(providers)
        self._career_scraper = career_page_scraper
        self._verifier = verifier
        self._retry_days = retry_days
        self._require_explicit_verifier = require_explicit_verifier

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> ContactWaterfallService:
        """Build default waterfall chain (Bytemine -> Prospeo -> Apollo -> Hunter -> CareerPage)."""
        providers: list[ContactEnrichmentProvider] = [
            BytemineProvider.from_settings(settings, http_client=http_client),
            ProspeoProvider.from_settings(settings, http_client=http_client),
            ApolloProvider.from_settings(settings, http_client=http_client),
            HunterProvider.from_settings(settings, http_client=http_client),
        ]
        http_verifier = HTTPEmailVerifier.from_settings(settings, http_client=http_client)
        verifier: EmailVerifier | None = http_verifier if http_verifier.is_configured else None
        return cls(
            providers=providers,
            career_page_scraper=CareerPageContactScraper(http_client=http_client),
            verifier=verifier,
            retry_days=settings.contact_retry_days,
        )

    async def _verify_candidate(
        self,
        candidate: ContactCandidate,
        *,
        startup_repo: SharedStartupRepository,
    ) -> tuple[bool, ContactCandidate, str | None]:
        """Enforce bounced check, source URL presence, and mandatory VERIFIED status."""
        if not candidate.email_source.strip():
            return False, candidate, f"{candidate.contact_email}:missing_email_source"

        if await startup_repo.is_email_bounced(candidate.contact_email):
            return False, candidate, f"{candidate.contact_email}:globally_bounced"

        if self._verifier is not None:
            result = await self._verifier.verify_email(candidate.contact_email)
            updated = candidate.model_copy(update={"verification_status": result.status})
            if result.status != VerificationStatus.VERIFIED or not result.is_deliverable:
                return (
                    False,
                    updated,
                    f"{candidate.contact_email}:verifier_{result.status.value.lower()}",
                )
            return True, updated, None

        if self._require_explicit_verifier:
            return False, candidate, f"{candidate.contact_email}:verifier_required"

        if candidate.verification_status != VerificationStatus.VERIFIED:
            return (
                False,
                candidate,
                f"{candidate.contact_email}:unverified_{candidate.verification_status.value.lower()}",
            )
        return True, candidate, None

    @staticmethod
    def _rank_cached_contacts(
        cached: Sequence[SharedContact],
        *,
        employee_band: EmployeeBand | None,
        mode: WorkspaceMode,
        excluded_emails: set[str],
    ) -> list[SharedContact]:
        eligible = [
            c
            for c in cached
            if not c.is_bounced
            and c.verification_status == VerificationStatus.VERIFIED.value
            and c.contact_email.lower() not in excluded_emails
        ]
        eligible.sort(
            key=lambda c: score_role_fit(
                c.role_title,
                employee_band=employee_band,
                mode=mode,
                is_generic=is_generic_company_email(c.contact_email),
            ),
            reverse=True,
        )
        return eligible

    async def resolve_contact_for_startup(
        self,
        *,
        startup_repo: SharedStartupRepository,
        startup_id: Any,
        domain: str,
        company_name: str,
        website_url: str,
        employee_band: EmployeeBand | None,
        mode: WorkspaceMode,
        excluded_emails: set[str] | None = None,
        now: datetime | None = None,
    ) -> tuple[ContactResolutionOutcome, SharedContact | None]:
        """Resolve an unsaturated, verified contact (shared cache first, then waterfall)."""
        blocked = {e.strip().lower() for e in (excluded_emails or set()) if e}
        target_roles = route_target_roles(employee_band, mode)
        providers_tried: list[str] = []
        rejections: list[str] = []

        # 1. Check shared_contacts cache first (saves enrichment COGS across tenants).
        cached_contacts = await startup_repo.get_valid_contacts_for_startup(startup_id)
        ranked_cached = self._rank_cached_contacts(
            cached_contacts,
            employee_band=employee_band,
            mode=mode,
            excluded_emails=blocked,
        )
        for cached in ranked_cached:
            if not cached.email_source.strip():
                continue
            providers_tried.append("shared_cache")
            candidate = ContactCandidate(
                full_name=cached.full_name,
                role_title=cached.role_title,
                contact_email=cached.contact_email,
                email_source=cached.email_source,
                provider_name="shared_cache",
                verification_status=VerificationStatus(cached.verification_status),
                is_generic_company_email=is_generic_company_email(cached.contact_email),
                linkedin_url=cached.linkedin_url,
                x_handle=cached.x_handle,
            )
            return ContactResolutionOutcome(
                resolved=True,
                contact=candidate,
                providers_tried=providers_tried,
                rejections=rejections,
            ), cached

        # 2. Run decision-maker enrichment waterfall (Bytemine -> Prospeo -> Apollo -> Hunter).
        verified_pool: list[ContactCandidate] = []
        for provider in self._providers:
            providers_tried.append(provider.name)
            try:
                candidates = await provider.find_contacts(
                    domain=domain,
                    company_name=company_name,
                    target_roles=target_roles,
                    website_url=website_url,
                )
            except Exception as exc:
                rejections.append(f"{provider.name}:error:{type(exc).__name__}")
                continue

            for cand in candidates:
                if cand.contact_email in blocked:
                    rejections.append(f"{cand.contact_email}:excluded_or_saturated")
                    continue
                ok, verified_cand, reason = await self._verify_candidate(
                    cand,
                    startup_repo=startup_repo,
                )
                if ok:
                    verified_pool.append(verified_cand)
                elif reason:
                    rejections.append(reason)

            if verified_pool:
                break

        # 3. Fallback to career-page scraper (`company_email` fallback) if no verified person found.
        if not verified_pool and self._career_scraper is not None:
            providers_tried.append(self._career_scraper.name)
            try:
                fallback_candidates = await self._career_scraper.find_contacts(
                    domain=domain,
                    company_name=company_name,
                    target_roles=target_roles,
                    website_url=website_url,
                )
            except Exception as exc:
                fallback_candidates = []
                rejections.append(f"{self._career_scraper.name}:error:{type(exc).__name__}")

            for cand in fallback_candidates:
                if cand.contact_email in blocked:
                    rejections.append(f"{cand.contact_email}:excluded_or_saturated")
                    continue
                ok, verified_cand, reason = await self._verify_candidate(
                    cand,
                    startup_repo=startup_repo,
                )
                if ok:
                    verified_pool.append(verified_cand)
                elif reason:
                    rejections.append(reason)

        if verified_pool:
            verified_pool.sort(
                key=lambda c: score_role_fit(
                    c.role_title,
                    employee_band=employee_band,
                    mode=mode,
                    is_generic=c.is_generic_company_email,
                ),
                reverse=True,
            )
            winner = verified_pool[0]
            saved_contact: SharedContact | None = None
            for idx, verified_cand in enumerate(verified_pool[:5]):
                persisted = await startup_repo.upsert_contact(
                    startup_id=startup_id,
                    full_name=verified_cand.full_name,
                    contact_email=verified_cand.contact_email,
                    email_source=verified_cand.email_source,
                    role_title=verified_cand.role_title,
                    verification_status=VerificationStatus.VERIFIED,
                    linkedin_url=verified_cand.linkedin_url,
                    x_handle=verified_cand.x_handle,
                )
                if idx == 0:
                    saved_contact = persisted
            return ContactResolutionOutcome(
                resolved=True,
                contact=winner,
                providers_tried=providers_tried,
                rejections=rejections,
            ), saved_contact

        anchor = now or datetime.now(UTC)
        retry_until = anchor + timedelta(days=self._retry_days)
        return ContactResolutionOutcome(
            resolved=False,
            contact=None,
            providers_tried=providers_tried,
            rejections=rejections,
            retry_until=retry_until,
        ), None
