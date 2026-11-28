"""FastAPI application entrypoint, lifespan resource management, and request middleware."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.adapters.registry import AdapterRegistry
from app.adapters.slack import SlackAdapter
from app.adapters.telegram import TelegramAdapter
from app.agents.profile_manager import AsyncSessionProvider
from app.api.health import ReadinessProbes
from app.api.health import router as health_router
from app.api.webhooks import webhooks_router
from app.core.config import Settings, get_settings
from app.core.crypto import TokenCipher
from app.core.logging import (
    bind_request_context,
    clear_request_context,
    configure_logging,
    get_logger,
)
from app.services.channel_identity import RedisChannelIdentityStore
from app.services.debouncer import MessageIntakeService, RedisDebounceBuffer
from app.services.discovery_connectors import SharedDiscoveryService
from app.services.pdf_parser import PDFParserService
from app.services.stt import GroqWhisperSTTService

logger = get_logger(__name__)


def _build_default_probes(
    engine: AsyncEngine,
    redis_client: Redis,
    timeout_seconds: float,
) -> ReadinessProbes:
    """Create default async PostgreSQL and Redis probes from managed clients."""

    async def probe_postgres() -> None:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

    async def probe_redis() -> None:
        pong = await redis_client.ping()
        if not pong:
            raise RuntimeError("Redis PING returned falsy response")

    return ReadinessProbes(
        postgres=probe_postgres,
        redis=probe_redis,
        timeout_seconds=timeout_seconds,
    )


def wire_messaging_services(
    app: FastAPI,
    *,
    redis_client: Redis,
    settings: Settings,
    http_client: httpx.AsyncClient | None = None,
) -> None:
    """Attach Part 3 messaging adapters, identity store, and 4s debouncer to app.state."""
    if getattr(app.state, "adapter_registry", None) is None:
        registry = AdapterRegistry()
        registry.register(SlackAdapter.from_settings(settings, http_client=http_client))
        registry.register(TelegramAdapter.from_settings(settings, http_client=http_client))
        app.state.adapter_registry = registry

    if getattr(app.state, "identity_store", None) is None:
        cipher = TokenCipher.from_settings(settings)
        app.state.identity_store = RedisChannelIdentityStore(redis_client, cipher)

    if getattr(app.state, "debounce_buffer", None) is None:
        app.state.debounce_buffer = RedisDebounceBuffer(
            redis_client,
            window_seconds=settings.debounce_window_seconds,
        )

    if getattr(app.state, "intake_service", None) is None:
        app.state.intake_service = MessageIntakeService(
            debouncer=app.state.debounce_buffer,
            adapters=app.state.adapter_registry,
            stt_service=GroqWhisperSTTService.from_settings(settings, http_client=http_client),
            pdf_parser=PDFParserService(),
            identity_store=app.state.identity_store,
        )


def wire_discovery_services(
    app: FastAPI,
    *,
    db_engine: AsyncEngine,
    settings: Settings,
    http_client: httpx.AsyncClient | None = None,
) -> None:
    """Attach Part 6 SharedDiscoveryService to app.state for Exa Monitor webhooks."""
    if getattr(app.state, "discovery_service", None) is None:
        session_factory = async_sessionmaker(
            db_engine,
            class_=AsyncSession,
            expire_on_commit=False,
        )
        app.state.discovery_service = SharedDiscoveryService.from_settings(
            settings,
            session_provider=AsyncSessionProvider(session_factory=session_factory),
            http_client=http_client,
        )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Initialize and gracefully dispose infrastructure pools on startup/shutdown."""
    settings: Settings = getattr(app.state, "settings", None) or get_settings()
    app.state.settings = settings

    configure_logging(log_level=settings.log_level, json_logs=settings.use_json_logs)

    engine = create_async_engine(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_pre_ping=True,
        echo=settings.db_echo,
    )
    redis_client = Redis.from_url(
        settings.redis_url,
        encoding="utf-8",
        decode_responses=True,
        socket_connect_timeout=settings.healthcheck_timeout_seconds,
        socket_timeout=settings.healthcheck_timeout_seconds,
    )
    shared_http = httpx.AsyncClient(timeout=30.0)

    app.state.db_engine = engine
    app.state.redis_client = redis_client
    app.state.http_client = shared_http
    if getattr(app.state, "readiness_probes", None) is None:
        app.state.readiness_probes = _build_default_probes(
            engine=engine,
            redis_client=redis_client,
            timeout_seconds=settings.healthcheck_timeout_seconds,
        )
    wire_messaging_services(
        app,
        redis_client=redis_client,
        settings=settings,
        http_client=shared_http,
    )
    wire_discovery_services(
        app,
        db_engine=engine,
        settings=settings,
        http_client=shared_http,
    )

    logger.info("app_started", env=settings.app_env, version=settings.app_version)
    try:
        yield
    finally:
        await shared_http.aclose()
        await redis_client.aclose()
        await engine.dispose()
        logger.info("app_stopped")


def create_app(settings: Settings | None = None) -> FastAPI:
    """Application factory creating a configured FastAPI instance."""
    resolved_settings = settings or get_settings()

    application = FastAPI(
        title=resolved_settings.app_name,
        version=resolved_settings.app_version,
        debug=resolved_settings.debug,
        lifespan=lifespan,
    )
    application.state.settings = resolved_settings

    application.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.allowed_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @application.middleware("http")
    async def request_context_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
        clear_request_context()
        bind_request_context(
            request_id=request_id,
            method=request.method,
            path=request.url.path,
        )
        try:
            response = await call_next(request)
        finally:
            clear_request_context()
        response.headers["X-Request-ID"] = request_id
        return response

    application.include_router(health_router)
    application.include_router(webhooks_router)
    return application


app = create_app()
