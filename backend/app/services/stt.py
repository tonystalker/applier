"""Voice-first Speech-to-Text service backed by Groq Whisper Turbo (native .ogg support)."""

from __future__ import annotations

import httpx

from app.core.config import Settings
from app.core.logging import get_logger

logger = get_logger(__name__)

_DEFAULT_MAX_AUDIO_BYTES = 25 * 1024 * 1024  # 25 MB Groq audio upload limit


class STTTranscriptionError(RuntimeError):
    """Raised when voice audio cannot be transcribed."""


class GroqWhisperSTTService:
    """Transcribes raw audio/voice bytes (.ogg, .mp3, .m4a, .wav) via Groq Whisper Turbo."""

    def __init__(
        self,
        *,
        api_key: str | None,
        model: str = "whisper-large-v3-turbo",
        base_url: str = "https://api.groq.com/openai/v1",
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 30.0,
        max_bytes: int = _DEFAULT_MAX_AUDIO_BYTES,
    ) -> None:
        self._api_key = (api_key or "").strip()
        self._model = model
        self._base_url = base_url.rstrip("/")
        self._http_client = http_client
        self._timeout_seconds = timeout_seconds
        self._max_bytes = max_bytes

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> GroqWhisperSTTService:
        """Build GroqWhisperSTTService from application Settings."""
        api_key = settings.groq_api_key.get_secret_value() if settings.groq_api_key else None
        return cls(
            api_key=api_key,
            model=settings.groq_stt_model,
            base_url=settings.groq_base_url,
            http_client=http_client,
        )

    async def transcribe(
        self,
        audio_bytes: bytes,
        *,
        filename: str = "voice.ogg",
        mime_type: str | None = "audio/ogg",
        language: str | None = None,
    ) -> str:
        """Transcribe raw audio bytes directly without local FFmpeg transcoding."""
        if not self._api_key:
            raise STTTranscriptionError("GROQ_API_KEY is not configured.")
        if not audio_bytes:
            raise STTTranscriptionError("Audio payload is empty.")
        if len(audio_bytes) > self._max_bytes:
            raise STTTranscriptionError(
                f"Audio payload ({len(audio_bytes)} bytes) exceeds max limit ({self._max_bytes})."
            )

        url = f"{self._base_url}/audio/transcriptions"
        headers = {"Authorization": f"Bearer {self._api_key}"}
        data: dict[str, str] = {
            "model": self._model,
            "response_format": "json",
        }
        if language:
            data["language"] = language

        files = {
            "file": (
                filename or "voice.ogg",
                audio_bytes,
                mime_type or "application/octet-stream",
            )
        }

        async def _send(client: httpx.AsyncClient) -> httpx.Response:
            return await client.post(
                url,
                headers=headers,
                data=data,
                files=files,
                timeout=self._timeout_seconds,
            )

        try:
            if self._http_client is not None:
                response = await _send(self._http_client)
            else:
                async with httpx.AsyncClient() as client:
                    response = await _send(client)
        except httpx.HTTPError as exc:
            logger.warning("groq_stt_http_error", error_type=type(exc).__name__)
            raise STTTranscriptionError(f"Groq STT request failed: {type(exc).__name__}") from exc

        if response.status_code >= 400:
            logger.warning("groq_stt_api_error", status_code=response.status_code)
            raise STTTranscriptionError(f"Groq STT returned HTTP {response.status_code}.")

        try:
            payload = response.json()
        except ValueError as exc:
            raise STTTranscriptionError("Groq STT returned invalid JSON.") from exc

        transcript = str(payload.get("text") or "").strip()
        if not transcript:
            raise STTTranscriptionError("Groq STT returned an empty transcript.")
        return transcript
