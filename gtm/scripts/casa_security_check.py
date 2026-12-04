"""Google CASA AL1 (Tier 2) automated FastAPI security posture pre-flight verifier."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx

_BACKEND_DIR = str(Path(__file__).resolve().parents[1] / "backend")
if _BACKEND_DIR not in sys.path:
    sys.path.insert(0, _BACKEND_DIR)

from app.adapters.rcs import SimplyRCSAdapter  # noqa: E402
from app.adapters.registry import AdapterRegistry  # noqa: E402
from app.adapters.sendblue import SendblueAdapter  # noqa: E402
from app.adapters.slack import SlackAdapter  # noqa: E402
from app.adapters.telegram import TelegramAdapter  # noqa: E402
from app.adapters.whatsapp import WhatsAppAdapter  # noqa: E402
from app.core.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402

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
        secret_key="prod-test-secret-key-at-least-32-characters-long!",
        oauth_encryption_key="AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
        admin_jwt_secret="admin-prod-test-jwt-secret-at-least-32-chars!!",
        admin_encryption_key="BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB=",
    )
    app = create_app(settings)
    registry = AdapterRegistry()
    registry.register(SlackAdapter.from_settings(settings))
    registry.register(TelegramAdapter.from_settings(settings))
    registry.register(SendblueAdapter.from_settings(settings))
    registry.register(WhatsAppAdapter.from_settings(settings))
    registry.register(SimplyRCSAdapter.from_settings(settings))
    app.state.adapter_registry = registry
    app.state.identity_store = SimpleNamespace()
    app.state.intake_service = SimpleNamespace()
    app.state.discovery_service = SimpleNamespace()
    app.state.billing_service = SimpleNamespace()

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

        # Production mode must hide interactive OpenAPI/Swagger endpoints
        for docs_path in ("/docs", "/redoc", "/openapi.json"):
            docs_resp = await client.get(docs_path)
            if docs_resp.status_code != 404:
                failures.append(
                    f"Production {docs_path} returned {docs_resp.status_code} (expected 404)"
                )

        # Auth/OAuth/Dashboard endpoints must enforce Cache-Control: no-store
        me_resp = await client.get("/api/v1/auth/me")
        if me_resp.status_code != 401:
            failures.append(f"Unauthenticated /api/v1/auth/me returned {me_resp.status_code}")
        if "no-store" not in me_resp.headers.get("cache-control", ""):
            failures.append("Missing Cache-Control: no-store on /api/v1/auth/*")
        if "x-ratelimit-limit" not in me_resp.headers:
            failures.append("Missing X-RateLimit-Limit header on /api/v1/*")

        dash_resp = await client.get("/api/v1/dashboard/overview")
        if dash_resp.status_code != 401:
            failures.append(
                f"Unauthenticated /api/v1/dashboard/overview returned {dash_resp.status_code}"
            )
        if "no-store" not in dash_resp.headers.get("cache-control", ""):
            failures.append("Missing Cache-Control: no-store on /api/v1/dashboard/*")

        ref_resp = await client.get("/api/v1/growth/referrals")
        if ref_resp.status_code != 401:
            failures.append(
                f"Unauthenticated /api/v1/growth/referrals returned {ref_resp.status_code}"
            )
        if "no-store" not in ref_resp.headers.get("cache-control", ""):
            failures.append("Missing Cache-Control: no-store on /api/v1/growth/referrals")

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
                f"Unauthenticated /api/v1/oauth/google/revoke returned {oauth_rev_resp.status_code}"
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
                failures.append(f"Unauthenticated {admin_path} returned {admin_resp.status_code}")

        # Unsigned webhook calls in production must fail closed (401/403)
        for webhook_path in (
            "/api/v1/webhooks/billing/dodo",
            "/api/v1/webhooks/billing/paddle",
            "/api/v1/webhooks/exa/monitors",
            "/api/v1/webhooks/slack/events",
            "/api/v1/webhooks/telegram/webhook",
            "/api/v1/webhooks/sendblue/webhook",
            "/api/v1/webhooks/whatsapp/webhook",
            "/api/v1/webhooks/rcs/webhook",
        ):
            wh_resp = await client.post(webhook_path, json={"event": "unsigned_probe"})
            if wh_resp.status_code not in {401, 403}:
                failures.append(
                    f"Unsigned webhook POST {webhook_path} returned {wh_resp.status_code} "
                    "(expected 401/403)"
                )

    if failures:
        for item in failures:
            print(f"[FAIL] {item}", file=sys.stderr)
        return 1

    print("[PASS] All Google CASA Tier 2 pre-flight checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run_casa_preflight()))
