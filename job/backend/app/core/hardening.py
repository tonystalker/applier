"""Production & Google CASA Tier 2 security headers, rate limiting, and payload guards."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from redis.asyncio import Redis

from app.core.config import Settings


@dataclass(frozen=True, slots=True)
class RateLimitResult:
    """Result of evaluating a per-minute rate-limit bucket."""

    allowed: bool
    limit: int
    remaining: int
    retry_after_seconds: int


class FixedWindowRateLimiter:
    """Redis-backed (with in-memory fallback) per-minute rate limiter."""

    def __init__(
        self,
        *,
        redis_getter: Callable[[], Redis | None],
        key_prefix: str = "",
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._redis_getter = redis_getter
        self._prefix = key_prefix
        self._clock = clock or time.time
        self._memory_buckets: dict[str, tuple[int, int]] = {}

    async def check(self, bucket: str, identifier: str, *, limit: int) -> RateLimitResult:
        """Consume one request token for `(bucket, identifier)` within the current 60s window."""
        now_sec = int(self._clock())
        minute_window = now_sec // 60
        retry_after = max(1, 60 - (now_sec % 60))
        key = f"{self._prefix}rl:{bucket}:{identifier}:{minute_window}"

        redis_client = self._redis_getter()
        if redis_client is not None:
            try:
                count = int(await redis_client.incr(key))
                if count == 1:
                    await redis_client.expire(key, 65)
                remaining = max(0, limit - count)
                return RateLimitResult(
                    allowed=count <= limit,
                    limit=limit,
                    remaining=remaining,
                    retry_after_seconds=retry_after,
                )
            except Exception:
                pass

        # In-memory fallback for isolated app instances without Redis wired.
        if len(self._memory_buckets) > 4096:
            stale = [k for k, (win, _) in self._memory_buckets.items() if win < minute_window]
            for k in stale:
                self._memory_buckets.pop(k, None)

        prev_window, prev_count = self._memory_buckets.get(key, (minute_window, 0))
        new_count = (prev_count + 1) if prev_window == minute_window else 1
        self._memory_buckets[key] = (minute_window, new_count)
        remaining = max(0, limit - new_count)
        return RateLimitResult(
            allowed=new_count <= limit,
            limit=limit,
            remaining=remaining,
            retry_after_seconds=retry_after,
        )


def resolve_client_identifier(
    request: Request,
    *,
    settings: Settings | None = None,
) -> str:
    """Resolve stable client identifier, honoring X-Forwarded-For only when trusted."""
    if settings is not None and settings.trust_proxy_headers:
        forwarded = request.headers.get("X-Forwarded-For")
        if forwarded:
            first_hop = forwarded.split(",", 1)[0].strip()
            if first_hop:
                return first_hop[:128]
    if request.client and request.client.host:
        return request.client.host[:128]
    return "unknown"


def resolve_rate_limit_bucket(path: str, settings: Settings) -> tuple[str, int] | None:
    """Determine rate-limit bucket and per-minute quota for a request path."""
    if path in {"/health", "/ready", "/docs", "/openapi.json", "/redoc"}:
        return None
    if path.startswith(("/api/v1/auth", "/admin-api/auth")):
        return "auth", settings.rate_limit_auth_requests_per_minute
    if path.startswith("/api/v1/webhooks"):
        return "webhook", settings.rate_limit_webhook_requests_per_minute
    return "api", settings.rate_limit_requests_per_minute


def apply_security_headers(
    response: Response,
    *,
    request: Request,
    settings: Settings,
) -> None:
    """Attach OWASP / Google CASA Tier 2 security headers to every HTTP response."""
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault(
        "Permissions-Policy",
        "camera=(), microphone=(), geolocation=()",
    )
    response.headers.setdefault("X-XSS-Protection", "0")
    response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    response.headers.setdefault("Cross-Origin-Resource-Policy", "same-site")

    path = request.url.path
    if not path.startswith(("/docs", "/redoc")):
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'none'; frame-ancestors 'none'; base-uri 'none'",
        )

    if path.startswith(
        (
            "/api/v1/oauth",
            "/api/v1/auth",
            "/api/v1/dashboard",
            "/api/v1/growth/referrals",
            "/api/v1/growth/reply-receipt",
            "/admin-api",
        )
    ):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"

    is_https = (
        request.url.scheme == "https"
        or request.headers.get("X-Forwarded-Proto", "").lower() == "https"
        or settings.app_env in {"staging", "production"}
    )
    if is_https:
        response.headers.setdefault(
            "Strict-Transport-Security",
            "max-age=31536000; includeSubDomains",
        )


def check_webhook_content_length(request: Request, settings: Settings) -> JSONResponse | None:
    """Reject oversized webhook payloads early before reading body into memory."""
    if not request.url.path.startswith("/api/v1/webhooks"):
        return None
    raw_len = request.headers.get("Content-Length")
    if not raw_len:
        return None
    try:
        length = int(raw_len)
    except ValueError:
        return JSONResponse(
            status_code=400,
            content={"detail": "Invalid Content-Length header."},
        )
    if length < 0:
        return JSONResponse(
            status_code=400,
            content={"detail": "Invalid Content-Length header."},
        )
    if length > settings.max_webhook_body_bytes:
        return JSONResponse(
            status_code=413,
            content={"detail": "Webhook payload exceeds maximum allowed size."},
        )
    return None
