"""Google CASA AL1 (Tier 2) automated FastAPI security posture pre-flight verifier."""

from __future__ import annotations

import asyncio
import sys

import httpx

from app.core.config import Settings
from app.main import create_app

REQUIRED_SECURITY_HEADERS = {
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "strict-origin-when-cross-origin",
    "x-xss-protection": "0",
}


async def run_casa_preflight() -> int:
    """Verify security headers, Cache-Control: no-store, and fail-closed webhooks."""
    settings = Settings(
        app_env="production",
        secret_key="prod-test-secret-key-at-least-32-characters-long!",  # noqa: S106
        oauth_encryption_key="AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
        admin_jwt_secret="admin-prod-test-jwt-secret-at-least-32-chars!!",  # noqa: S106
        admin_encryption_key="BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB=",
    )
    app = create_app(settings)
    transport = httpx.ASGITransport(app=app)
    failures: list[str] = []

    async with httpx.AsyncClient(transport=transport, base_url="https://api.example.com") as client:
        health = await client.get("/health")
        if health.status_code != 200:
            failures.append(f"/health returned {health.status_code}")

        for hdr, expected in REQUIRED_SECURITY_HEADERS.items():
            actual = health.headers.get(hdr)
            if actual != expected:
                failures.append(f"Missing/invalid header {hdr}: {actual!r} != {expected!r}")

        if "strict-transport-security" not in health.headers:
            failures.append("Missing Strict-Transport-Security header in production/HTTPS mode")

        if "content-security-policy" not in health.headers:
            failures.append("Missing Content-Security-Policy header")

        # Auth/OAuth endpoints must enforce Cache-Control: no-store
        me_resp = await client.get("/api/v1/auth/me")
        if me_resp.status_code != 401:
            failures.append(f"Unauthenticated /api/v1/auth/me returned {me_resp.status_code}")
        if "no-store" not in me_resp.headers.get("cache-control", ""):
            failures.append("Missing Cache-Control: no-store on /api/v1/auth/*")

        dash_resp = await client.get("/api/v1/dashboard/overview")
        if dash_resp.status_code != 401:
            failures.append(
                f"Unauthenticated /api/v1/dashboard/overview returned {dash_resp.status_code}"
            )

        oauth_auth_resp = await client.get(
            "/api/v1/oauth/google/authorize",
            params={"user_id": "11111111-1111-1111-1111-111111111111"},
        )
        if oauth_auth_resp.status_code != 401:
            failures.append(
                "Unauthenticated /api/v1/oauth/google/authorize returned "
                f"{oauth_auth_resp.status_code}"
            )
        if "no-store" not in oauth_auth_resp.headers.get("cache-control", ""):
            failures.append("Missing Cache-Control: no-store on /api/v1/oauth/*")

        oauth_rev_resp = await client.post(
            "/api/v1/oauth/google/revoke",
            params={"user_id": "11111111-1111-1111-1111-111111111111"},
        )
        if oauth_rev_resp.status_code != 401:
            failures.append(
                "Unauthenticated /api/v1/oauth/google/revoke returned "
                f"{oauth_rev_resp.status_code}"
            )

        slack_resp = await client.get(
            "/api/v1/oauth/slack/install",
            params={"user_id": "11111111-1111-1111-1111-111111111111"},
        )
        if slack_resp.status_code != 401:
            failures.append(
                f"Unauthenticated /api/v1/oauth/slack/install returned {slack_resp.status_code}"
            )

        admin_me = await client.get("/admin-api/auth/me")
        if admin_me.status_code != 401:
            failures.append(f"Unauthenticated /admin-api/auth/me returned {admin_me.status_code}")
        if "no-store" not in admin_me.headers.get("cache-control", ""):
            failures.append("Missing Cache-Control: no-store on /admin-api/*")

        admin_users = await client.get("/admin-api/admin-users")
        if admin_users.status_code != 401:
            failures.append(
                f"Unauthenticated /admin-api/admin-users returned {admin_users.status_code}"
            )

        for admin_path in (
            "/admin-api/tenants",
            "/admin-api/billing/webhooks",
            "/admin-api/referrals",
        ):
            admin_resp = await client.get(admin_path)
            if admin_resp.status_code != 401:
                failures.append(
                    f"Unauthenticated {admin_path} returned {admin_resp.status_code}"
                )

    if failures:
        for item in failures:
            print(f"[FAIL] {item}", file=sys.stderr)
        return 1

    print("[PASS] All Google CASA Tier 2 pre-flight checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run_casa_preflight()))
