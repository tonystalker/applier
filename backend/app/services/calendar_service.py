"""Google Calendar FreeBusy client with graceful fallback to suggested business-hour slots."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from app.agents.profile_manager import AsyncSessionProvider
from app.core.config import Settings
from app.core.crypto import TokenCipher
from app.core.logging import get_logger
from app.db.repositories import DecryptedOAuthCredential, OAuthCredentialRepository
from app.domain.enums import OAuthProvider
from app.domain.inbox_watcher import CalendarSlot, compute_free_calendar_slots
from app.services.gmail_oauth import GoogleOAuthError, GoogleOAuthService

logger = get_logger(__name__)

_TOKEN_REFRESH_LEEWAY = timedelta(seconds=60)
_CALENDAR_SCOPE_MARKERS = (
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/calendar.events",
)


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _parse_iso_dt(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return _ensure_utc(parsed)


def _has_calendar_scope(scopes: list[str]) -> bool:
    lowered = {s.strip().lower() for s in scopes if s}
    return any(marker in lowered for marker in _CALENDAR_SCOPE_MARKERS)


class GoogleCalendarService:
    """Queries Google Calendar FreeBusy API when connected, falling back safely otherwise."""

    def __init__(
        self,
        *,
        session_provider: AsyncSessionProvider,
        cipher: TokenCipher,
        oauth_service: GoogleOAuthService,
        calendar_api_base_url: str = "https://www.googleapis.com/calendar/v3",
        http_client: httpx.AsyncClient | None = None,
        slot_count: int = 3,
        lookahead_days: int = 5,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._sessions = session_provider
        self._cipher = cipher
        self._oauth = oauth_service
        self._api_base = calendar_api_base_url.rstrip("/")
        self._http_client = http_client
        self._slot_count = slot_count
        self._lookahead_days = lookahead_days
        self._clock = clock or (lambda: datetime.now(UTC))

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        session_provider: AsyncSessionProvider,
        oauth_service: GoogleOAuthService | None = None,
        http_client: httpx.AsyncClient | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> GoogleCalendarService:
        """Build GoogleCalendarService from application Settings."""
        return cls(
            session_provider=session_provider,
            cipher=TokenCipher.from_settings(settings),
            oauth_service=oauth_service
            or GoogleOAuthService.from_settings(settings, http_client=http_client),
            calendar_api_base_url=settings.calendar_api_base_url,
            http_client=http_client,
            slot_count=settings.reply_prep_slot_count,
            lookahead_days=settings.reply_prep_lookahead_days,
            clock=clock,
        )

    async def _load_calendar_credential(
        self,
        *,
        user_id: uuid.UUID,
        force_refresh: bool = False,
        now: datetime | None = None,
    ) -> tuple[DecryptedOAuthCredential, str] | None:
        async with self._sessions.acquire() as session:
            repo = OAuthCredentialRepository(session, self._cipher)
            cred = await repo.get_active_credential(
                user_id=user_id,
                provider=OAuthProvider.GOOGLE_CALENDAR,
            )
            if cred is None:
                gmail_cred = await repo.get_active_credential(
                    user_id=user_id,
                    provider=OAuthProvider.GOOGLE_GMAIL,
                )
                if gmail_cred is not None and _has_calendar_scope(gmail_cred.scopes):
                    cred = gmail_cred

        if cred is None:
            return None

        current = _ensure_utc(now or self._clock())
        assert current is not None
        expires_at = _ensure_utc(cred.token_expires_at)
        needs_refresh = (
            force_refresh
            or not cred.access_token
            or expires_at is None
            or expires_at <= (current + _TOKEN_REFRESH_LEEWAY)
        )
        if not needs_refresh and cred.access_token:
            return cred, cred.access_token

        try:
            refreshed = await self._oauth.refresh_access_token(cred.refresh_token)
        except GoogleOAuthError as exc:
            if exc.error_code == "invalid_grant":
                async with self._sessions.acquire() as session:
                    await OAuthCredentialRepository(session, self._cipher).revoke_credential(
                        user_id=user_id,
                        provider=cred.provider,
                        account_email=cred.account_email,
                    )
            logger.warning(
                "google_calendar_refresh_failed",
                user_id=str(user_id),
                error_code=exc.error_code,
            )
            return None

        async with self._sessions.acquire() as session:
            await OAuthCredentialRepository(session, self._cipher).update_access_token(
                user_id=user_id,
                provider=cred.provider,
                account_email=cred.account_email,
                access_token=refreshed.access_token,
                token_expires_at=refreshed.expires_at,
            )
        return cred, refreshed.access_token

    async def _post_freebusy(
        self,
        *,
        access_token: str,
        time_min: datetime,
        time_max: datetime,
        timezone_name: str,
    ) -> httpx.Response:
        url = f"{self._api_base}/freeBusy"
        headers = {"Authorization": f"Bearer {access_token}"}
        t_min = _ensure_utc(time_min)
        t_max = _ensure_utc(time_max)
        body = {
            "timeMin": t_min.isoformat() if t_min is not None else "",
            "timeMax": t_max.isoformat() if t_max is not None else "",
            "timeZone": timezone_name or "UTC",
            "items": [{"id": "primary"}],
        }
        if self._http_client is not None:
            return await self._http_client.post(url, headers=headers, json=body, timeout=15.0)
        async with httpx.AsyncClient(timeout=15.0) as client:
            return await client.post(url, headers=headers, json=body)

    async def get_free_slots(
        self,
        *,
        user_id: uuid.UUID,
        timezone_name: str = "UTC",
        now: datetime | None = None,
        slot_count: int | None = None,
        lookahead_days: int | None = None,
    ) -> list[CalendarSlot]:
        """Return open 30-min meeting slots, consulting Google Calendar FreeBusy if connected."""
        current = _ensure_utc(now or self._clock())
        assert current is not None
        count = slot_count or self._slot_count
        horizon = lookahead_days or self._lookahead_days

        busy_intervals: list[tuple[datetime, datetime]] = []
        loaded = await self._load_calendar_credential(user_id=user_id, now=current)
        if loaded is not None:
            _, access_token = loaded
            time_max = current + timedelta(days=horizon + 3)
            try:
                resp = await self._post_freebusy(
                    access_token=access_token,
                    time_min=current,
                    time_max=time_max,
                    timezone_name=timezone_name,
                )
                if resp.status_code == 401:
                    reloaded = await self._load_calendar_credential(
                        user_id=user_id,
                        force_refresh=True,
                        now=current,
                    )
                    if reloaded is not None:
                        resp = await self._post_freebusy(
                            access_token=reloaded[1],
                            time_min=current,
                            time_max=time_max,
                            timezone_name=timezone_name,
                        )
                if resp.status_code >= 400:
                    logger.warning(
                        "google_calendar_freebusy_http_error",
                        user_id=str(user_id),
                        status_code=resp.status_code,
                    )
                elif resp.content:
                    data = resp.json()
                    calendars = data.get("calendars") if isinstance(data, dict) else None
                    primary = calendars.get("primary") if isinstance(calendars, dict) else None
                    raw_busy = primary.get("busy") if isinstance(primary, dict) else None
                    if isinstance(raw_busy, list):
                        for item in raw_busy:
                            if not isinstance(item, dict):
                                continue
                            s_dt = _parse_iso_dt(item.get("start"))
                            e_dt = _parse_iso_dt(item.get("end"))
                            if s_dt and e_dt and e_dt > s_dt:
                                busy_intervals.append((s_dt, e_dt))
            except (httpx.HTTPError, ValueError) as exc:
                logger.warning(
                    "google_calendar_freebusy_fallback",
                    user_id=str(user_id),
                    error_type=type(exc).__name__,
                )

        return compute_free_calendar_slots(
            busy_intervals,
            now=current,
            timezone_name=timezone_name,
            slot_count=count,
            lookahead_days=horizon,
        )
