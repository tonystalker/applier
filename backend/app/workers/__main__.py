"""Worker entrypoint (`python -m app.workers`) running the 4s Redis debounce flusher."""

from __future__ import annotations

import asyncio
import signal
from contextlib import suppress

import httpx
from redis.asyncio import Redis

from app.adapters.registry import AdapterRegistry
from app.adapters.slack import SlackAdapter
from app.adapters.telegram import TelegramAdapter
from app.core.config import get_settings
from app.core.crypto import TokenCipher
from app.core.logging import configure_logging
from app.services.channel_identity import RedisChannelIdentityStore
from app.services.debouncer import RedisDebounceBuffer
from app.workers.debounce_worker import DebounceWorker


async def _run_worker() -> None:
    settings = get_settings()
    configure_logging(log_level=settings.log_level, json_logs=settings.use_json_logs)

    redis_client = Redis.from_url(
        settings.redis_url,
        encoding="utf-8",
        decode_responses=True,
    )
    http_client = httpx.AsyncClient(timeout=30.0)
    cipher = TokenCipher.from_settings(settings)
    identity_store = RedisChannelIdentityStore(redis_client, cipher)

    adapters = AdapterRegistry()
    adapters.register(SlackAdapter.from_settings(settings, http_client=http_client))
    adapters.register(TelegramAdapter.from_settings(settings, http_client=http_client))

    debouncer = RedisDebounceBuffer(
        redis_client,
        window_seconds=settings.debounce_window_seconds,
    )
    worker = DebounceWorker(
        debouncer=debouncer,
        adapters=adapters,
        identity_store=identity_store,
    )

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with suppress(NotImplementedError):
            # Windows ProactorEventLoop does not support add_signal_handler.
            loop.add_signal_handler(sig, stop_event.set)

    try:
        await worker.run_forever(stop_event)
    finally:
        await http_client.aclose()
        await redis_client.aclose()


def main() -> None:
    """CLI entrypoint for `python -m app.workers`."""
    asyncio.run(_run_worker())


if __name__ == "__main__":
    main()
