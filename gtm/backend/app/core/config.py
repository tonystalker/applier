"""Application configuration powered by Pydantic v2 BaseSettings."""

from __future__ import annotations

import base64
import hashlib
from functools import lru_cache
from typing import Literal, Self

from cryptography.fernet import Fernet
from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.domain.enums import ProductLine, WorkspaceMode

Environment = Literal["development", "staging", "production", "test"]

_DEV_INSECURE_SECRET_KEY = "dev-only-insecure-secret-key-replace-in-prod"
_DEV_INSECURE_ADMIN_JWT_SECRET = "dev-only-insecure-admin-jwt-secret-replace-in-prod"


class Settings(BaseSettings):
    """Typed, validated application settings loaded from environment / .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # --- Application ---
    product_line: ProductLine = ProductLine.PRODUCT_MARKETER
    app_name: str = "GTM Outreach Copilot"
    app_version: str = "0.1.0"
    app_env: Environment = "development"
    debug: bool = False
    log_level: str = "INFO"
    log_json: bool | None = None
    api_host: str = "0.0.0.0"
    api_port: int = Field(default=8001, ge=1, le=65535)
    base_url: str = "http://localhost:8001"
    allowed_origins: list[str] = Field(
        default_factory=lambda: ["http://localhost:3001", "http://localhost:8001"]
    )
    healthcheck_timeout_seconds: float = Field(default=2.0, gt=0.0, le=30.0)

    # --- Security & Cryptography ---
    secret_key: SecretStr = Field(default=SecretStr(_DEV_INSECURE_SECRET_KEY))
    oauth_encryption_key: SecretStr = Field(default=SecretStr(""))

    # --- PostgreSQL + pgvector ---
    database_url: str = (
        "postgresql+psycopg://gtm_outreach:gtm_dev_password@localhost:5433/gtm_outreach"
    )
    db_pool_size: int = Field(default=10, ge=1, le=100)
    db_max_overflow: int = Field(default=20, ge=0, le=100)
    db_echo: bool = False

    # --- Redis ---
    redis_url: str = "redis://localhost:6380/0"

    # --- LLM Providers ---
    openai_api_key: SecretStr | None = None
    openai_base_url: str = "https://api.openai.com/v1"
    proof_distiller_model: str = "gpt-4o-mini"
    agent_model: str = "gpt-4o-mini"
    drafter_model: str = "gpt-4o"
    router_model: str = "gpt-4o-mini"
    embedding_model: str = "text-embedding-3-small"
    agent_max_history_messages: int = Field(default=30, ge=4, le=200)
    micro_audit_max_pages: int = Field(default=3, ge=1, le=5)
    micro_audit_timeout_seconds: float = Field(default=12.0, gt=0.5, le=60.0)
    anthropic_api_key: SecretStr | None = None
    google_api_key: SecretStr | None = None

    # --- Voice STT ---
    groq_api_key: SecretStr | None = None
    groq_stt_model: str = "whisper-large-v3-turbo"
    groq_base_url: str = "https://api.groq.com/openai/v1"

    # --- Debounce & Messaging ---
    debounce_window_seconds: float = Field(default=4.0, ge=0.05, le=30.0)

    # --- Discovery & Link Enrichment ---
    exa_api_key: SecretStr | None = None
    exa_base_url: str = "https://api.exa.ai"
    exa_webhook_secret: SecretStr | None = None
    discovery_query_model: str = "gpt-4o-mini"
    yc_feed_url: str = "https://yc-oss.github.io/api/companies/all.json"
    product_hunt_api_token: SecretStr | None = None
    product_hunt_graphql_url: str = "https://api.producthunt.com/v2/api/graphql"
    funding_feed_urls: list[str] = Field(default_factory=list)
    jina_api_key: SecretStr | None = None
    jina_reader_base_url: str = "https://r.jina.ai"
    firecrawl_api_key: SecretStr | None = None
    firecrawl_base_url: str = "https://api.firecrawl.dev"
    crawl4ai_base_url: str | None = None
    github_token: SecretStr | None = None
    github_api_base_url: str = "https://api.github.com"
    recrawl_interval_days: int = Field(default=7, ge=1, le=90)
    recrawl_poll_interval_seconds: float = Field(default=3600.0, ge=1.0, le=86400.0)

    # --- Contact Waterfall & Anti-Saturation (Part 6) ---
    bytemine_api_key: SecretStr | None = None
    bytemine_base_url: str = "https://api.bytemine.ai"
    prospeo_api_key: SecretStr | None = None
    prospeo_base_url: str = "https://api.prospeo.io"
    apollo_api_key: SecretStr | None = None
    apollo_base_url: str = "https://api.apollo.io"
    hunter_api_key: SecretStr | None = None
    hunter_base_url: str = "https://api.hunter.io"
    email_verifier_api_key: SecretStr | None = None
    email_verifier_base_url: str | None = None
    founder_saturation_cap: int = Field(default=3, ge=1, le=10)
    founder_saturation_window_days: int = Field(default=14, ge=1, le=90)
    contact_retry_days: int = Field(default=7, ge=1, le=30)
    matching_min_similarity_score: float = Field(default=0.15, ge=0.0, le=1.0)
    matching_llm_fit_check_enabled: bool = True
    resume_tailoring_enabled: bool = False
    morning_drop_hour_local: int = Field(default=8, ge=0, le=23)
    morning_drop_window_minutes: int = Field(default=60, ge=5, le=360)
    morning_drop_poll_interval_seconds: float = Field(default=300.0, ge=1.0, le=86400.0)

    # --- Google OAuth2 / Gmail / Calendar ---
    google_client_id: str | None = None
    google_client_secret: SecretStr | None = None
    google_redirect_uri: str = "http://localhost:8001/api/v1/oauth/google/callback"
    google_oauth_auth_url: str = "https://accounts.google.com/o/oauth2/v2/auth"
    google_oauth_token_url: str = "https://oauth2.googleapis.com/token"
    google_oauth_revoke_url: str = "https://oauth2.googleapis.com/revoke"
    gmail_api_base_url: str = "https://gmail.googleapis.com/gmail/v1"
    gmail_oauth_scopes: list[str] = Field(
        default_factory=lambda: [
            "https://www.googleapis.com/auth/gmail.send",
            "https://www.googleapis.com/auth/gmail.readonly",
        ]
    )
    calendar_api_base_url: str = "https://www.googleapis.com/calendar/v3"
    google_calendar_scopes: list[str] = Field(
        default_factory=lambda: [
            "https://www.googleapis.com/auth/calendar.readonly",
        ]
    )

    # --- Warm-Up Dispatcher & 3/4/5-Day Follow-Up Engine (Part 8) ---
    send_jitter_min_seconds: int = Field(default=240, ge=0, le=3600)
    send_jitter_max_seconds: int = Field(default=720, ge=0, le=3600)
    followup_step_1_days: int = Field(default=3, ge=1, le=30)
    followup_step_2_days: int = Field(default=4, ge=1, le=30)
    followup_step_3_days: int = Field(default=5, ge=1, le=30)
    send_queue_poll_interval_seconds: float = Field(default=15.0, ge=0.2, le=3600.0)
    followup_poll_interval_seconds: float = Field(default=300.0, ge=1.0, le=86400.0)

    # --- 4-Case Gmail Inbox Watcher, Reply Prep Briefs & Social Fallback (Part 9) ---
    inbox_watcher_poll_interval_seconds: float = Field(default=300.0, ge=1.0, le=86400.0)
    social_fallback_delay_days: int = Field(default=2, ge=0, le=30)
    ooo_default_pause_days: int = Field(default=7, ge=1, le=60)
    reply_prep_slot_count: int = Field(default=3, ge=1, le=5)
    reply_prep_lookahead_days: int = Field(default=5, ge=1, le=14)

    # --- Messaging Channels ---
    slack_client_id: str | None = None
    slack_client_secret: SecretStr | None = None
    slack_signing_secret: SecretStr | None = None
    slack_redirect_uri: str = "http://localhost:8001/api/v1/oauth/slack/callback"
    telegram_bot_token: SecretStr | None = None
    telegram_webhook_secret: SecretStr | None = None
    telegram_bot_username: str | None = None
    sendblue_api_key: SecretStr | None = None
    sendblue_api_secret: SecretStr | None = None
    sendblue_webhook_secret: SecretStr | None = None
    sendblue_from_number: str | None = None
    sendblue_base_url: str = "https://api.sendblue.co"
    whatsapp_access_token: SecretStr | None = None
    whatsapp_phone_number_id: str | None = None
    whatsapp_business_account_id: str | None = None
    whatsapp_app_secret: SecretStr | None = None
    whatsapp_verify_token: SecretStr | None = None
    whatsapp_base_url: str = "https://graph.facebook.com/v21.0"
    whatsapp_template_name: str = "outreach_morning_drop_v1"
    whatsapp_business_number: str | None = None
    simplyrcs_api_key: SecretStr | None = None
    simplyrcs_webhook_secret: SecretStr | None = None
    simplyrcs_agent_id: str | None = None
    simplyrcs_brand_name: str = "GTM Outreach Copilot"
    simplyrcs_base_url: str = "https://api.simplyrcs.com/v1"

    # --- Growth Loops (Digest, Referrals & Reply Receipts) ---
    referral_bonus_days_referrer: int = Field(default=14, ge=1, le=90)
    referral_bonus_days_referee: int = Field(default=14, ge=1, le=90)
    referral_affiliate_commission_pct: int = Field(default=25, ge=0, le=50)

    # --- Billing (Merchant of Record: Dodo Payments & Paddle) ---
    billing_default_provider: Literal["dodo", "paddle"] = "dodo"
    billing_success_url: str = "http://localhost:3001/?billing=success"
    billing_cancel_url: str = "http://localhost:3001/?billing=cancelled"
    dodo_api_key: SecretStr | None = None
    dodo_webhook_secret: SecretStr | None = None
    dodo_base_url: str = "https://live.dodopayments.com"
    dodo_product_weekly_sprint: str | None = None
    dodo_product_job_pro: str | None = None
    dodo_product_growth: str | None = None
    paddle_api_key: SecretStr | None = None
    paddle_webhook_secret: SecretStr | None = None
    paddle_base_url: str = "https://api.paddle.com"
    paddle_price_weekly_sprint: str | None = None
    paddle_price_job_pro: str | None = None
    paddle_price_growth: str | None = None

    # --- Web App Trust Front-Door & Production Hardening (Part 10) ---
    frontend_url: str = "http://localhost:3001"
    resend_api_key: SecretStr | None = None
    resend_base_url: str = "https://api.resend.com"
    auth_email_from: str = "GTM Outreach Copilot <no-reply@outreachcopilot.app>"
    session_ttl_seconds: int = Field(default=604800, ge=300, le=2592000)
    session_cookie_name: str = "gtm_outreach_session"
    magic_link_ttl_seconds: int = Field(default=900, ge=60, le=3600)
    rate_limit_enabled: bool = True
    rate_limit_requests_per_minute: int = Field(default=120, ge=10, le=10000)
    rate_limit_auth_requests_per_minute: int = Field(default=20, ge=5, le=1000)
    rate_limit_webhook_requests_per_minute: int = Field(default=240, ge=10, le=20000)
    max_webhook_body_bytes: int = Field(default=1_048_576, ge=4096, le=10_485_760)
    trust_proxy_headers: bool = False

    # --- Internal Admin & Operations Plane (Part A1: Strictly Isolated) ---
    admin_jwt_secret: SecretStr = Field(default=SecretStr(_DEV_INSECURE_ADMIN_JWT_SECRET))
    admin_encryption_key: SecretStr = Field(default=SecretStr(""))
    admin_cookie_name: str = "gtm_outreach_admin_session"
    admin_jwt_ttl_seconds: int = Field(default=3600, ge=60, le=14400)
    admin_magic_code_ttl_seconds: int = Field(default=300, ge=60, le=900)
    admin_allowed_emails: list[str] = Field(default_factory=list)
    admin_totp_issuer: str = "GTM Outreach Copilot Admin"

    @property
    def allowed_workspace_mode(self) -> WorkspaceMode | None:
        """Return the locked WorkspaceMode for a single-product deployment, or None."""
        return self.product_line.workspace_mode

    @property
    def default_workspace_mode(self) -> WorkspaceMode:
        """Return default WorkspaceMode used when provisioning new tenants."""
        if self.product_line == ProductLine.PRODUCT_MARKETER:
            return WorkspaceMode.PRODUCT_MARKETING
        return WorkspaceMode.JOB_HUNT

    @property
    def redis_key_prefix(self) -> str:
        """Return product-scoped Redis key prefix, or empty string for unified ALL stack."""
        if self.product_line == ProductLine.ALL:
            return ""
        return f"{self.product_line.value}:"

    @property
    def send_queue_due_zset_key(self) -> str:
        """Return product-scoped Redis ZSET key for jittered send jobs."""
        if self.product_line == ProductLine.ALL:
            return "send_queue:due"
        return f"send_queue:due:{self.product_line.value}"

    @property
    def debounce_due_zset_key(self) -> str:
        """Return product-scoped Redis ZSET key for 4s debounce flushes."""
        if self.product_line == ProductLine.ALL:
            return "inbox:due"
        return f"inbox:due:{self.product_line.value}"

    @property
    def use_json_logs(self) -> bool:
        """Use structured JSON logs automatically in staging/production unless overridden."""
        if self.log_json is not None:
            return self.log_json
        return self.app_env in {"staging", "production"}

    @property
    def effective_oauth_keys(self) -> list[bytes]:
        """Return ordered Fernet keys (primary first) for encrypting/rotating OAuth tokens."""
        raw = self.oauth_encryption_key.get_secret_value().strip()
        if raw:
            return [part.strip().encode("utf-8") for part in raw.split(",") if part.strip()]

        # Development/test deterministic fallback derived from secret_key so local tokens
        # survive process restarts; staging/production require an explicit Fernet key.
        digest = hashlib.sha256(self.secret_key.get_secret_value().encode("utf-8")).digest()
        return [base64.urlsafe_b64encode(digest)]

    @property
    def effective_admin_encryption_keys(self) -> list[bytes]:
        """Return ordered Fernet keys for encrypting admin TOTP secrets (isolated from OAuth)."""
        raw = self.admin_encryption_key.get_secret_value().strip()
        if raw:
            return [part.strip().encode("utf-8") for part in raw.split(",") if part.strip()]

        digest = hashlib.sha256(self.admin_jwt_secret.get_secret_value().encode("utf-8")).digest()
        return [base64.urlsafe_b64encode(digest)]

    @property
    def normalized_admin_allowed_emails(self) -> set[str]:
        """Return normalized lowercase set of allowlisted operator emails."""
        return {item.strip().lower() for item in self.admin_allowed_emails if item and item.strip()}

    @model_validator(mode="after")
    def _validate_security_posture(self) -> Self:
        """Fail fast on missing or malformed security secrets."""
        raw_oauth_keys = self.oauth_encryption_key.get_secret_value().strip()
        if raw_oauth_keys:
            parsed_keys = [k.strip() for k in raw_oauth_keys.split(",") if k.strip()]
            if not parsed_keys:
                raise ValueError("OAUTH_ENCRYPTION_KEY must contain at least one Fernet key.")
            for key in parsed_keys:
                try:
                    Fernet(key.encode("utf-8"))
                except Exception as exc:
                    raise ValueError(
                        "Invalid Fernet key in OAUTH_ENCRYPTION_KEY. "
                        "Generate one with `make gen-key`."
                    ) from exc

        raw_admin_keys = self.admin_encryption_key.get_secret_value().strip()
        if raw_admin_keys:
            parsed_admin_keys = [k.strip() for k in raw_admin_keys.split(",") if k.strip()]
            if not parsed_admin_keys:
                raise ValueError("ADMIN_ENCRYPTION_KEY must contain at least one Fernet key.")
            for key in parsed_admin_keys:
                try:
                    Fernet(key.encode("utf-8"))
                except Exception as exc:
                    raise ValueError(
                        "Invalid Fernet key in ADMIN_ENCRYPTION_KEY. "
                        "Generate one with `make gen-key`."
                    ) from exc

        if self.admin_cookie_name.strip() == self.session_cookie_name.strip():
            raise ValueError("ADMIN_COOKIE_NAME must be distinct from SESSION_COOKIE_NAME.")

        if self.app_env in {"staging", "production"}:
            secret = self.secret_key.get_secret_value()
            if secret == _DEV_INSECURE_SECRET_KEY or len(secret) < 32:
                raise ValueError(
                    "SECRET_KEY must be set to a strong >=32-char secret in staging/production."
                )
            if not raw_oauth_keys:
                raise ValueError(
                    "OAUTH_ENCRYPTION_KEY must be explicitly configured in staging/production."
                )
            admin_secret = self.admin_jwt_secret.get_secret_value()
            if admin_secret == _DEV_INSECURE_ADMIN_JWT_SECRET or len(admin_secret) < 32:
                raise ValueError(
                    "ADMIN_JWT_SECRET must be set to a strong >=32-char secret in "
                    "staging/production."
                )
            if admin_secret == secret:
                raise ValueError(
                    "ADMIN_JWT_SECRET must be strictly separate from customer SECRET_KEY."
                )
            if not raw_admin_keys:
                raise ValueError(
                    "ADMIN_ENCRYPTION_KEY must be explicitly configured in staging/production."
                )
            if raw_admin_keys == raw_oauth_keys:
                raise ValueError(
                    "ADMIN_ENCRYPTION_KEY must be strictly separate from OAUTH_ENCRYPTION_KEY."
                )
            if "*" in self.allowed_origins:
                raise ValueError(
                    "ALLOWED_ORIGINS cannot contain wildcard '*' when credentials are enabled "
                    "in staging/production."
                )

        if self.send_jitter_max_seconds < self.send_jitter_min_seconds:
            raise ValueError("SEND_JITTER_MAX_SECONDS must be >= SEND_JITTER_MIN_SECONDS.")

        if self.product_line != ProductLine.PRODUCT_MARKETER:
            raise ValueError(
                "GTM Outreach Copilot backend requires PRODUCT_LINE='product_marketer'."
            )

        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached singleton Settings instance."""
    return Settings()


def clear_settings_cache() -> None:
    """Reset cached settings (primarily for test isolation)."""
    get_settings.cache_clear()


def resolve_request_settings(app_state: object) -> Settings:
    """Resolve app-scoped Settings from app.state if present, falling back to get_settings()."""
    state_settings = getattr(app_state, "settings", None)
    if isinstance(state_settings, Settings):
        return state_settings
    return get_settings()
