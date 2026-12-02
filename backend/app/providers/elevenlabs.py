"""ElevenLabs Speech-to-Text (Scribe v3) and Text-to-Speech (Flash v2.5) client."""

from __future__ import annotations

import logging
import re
from collections.abc import AsyncIterator

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)

_WHITESPACE_RE = re.compile(r"\s+")


class ElevenLabsError(Exception):
    """Structured error for ElevenLabs voice operations."""

    def __init__(self, message: str, *, code: str = "VOICE_ERROR", status_code: int = 502) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code


class VoiceNotConfiguredError(ElevenLabsError):
    """Raised when ElevenLabs credentials or voice configuration are missing."""

    def __init__(self, message: str = "ElevenLabs voice credentials are not configured.") -> None:
        super().__init__(message, code="VOICE_NOT_CONFIGURED", status_code=503)


def truncate_for_speech(text: str, max_chars: int = 420) -> str:
    """Collapse whitespace and keep spoken responses reasonably short."""
    cleaned = _WHITESPACE_RE.sub(" ", text).strip()
    if len(cleaned) <= max_chars:
        return cleaned

    window = cleaned[:max_chars]
    # Prefer ending at a sentence boundary if one appears in the second half.
    for sep in (". ", "! ", "? "):
        idx = window.rfind(sep)
        if idx >= max_chars // 2:
            return window[: idx + 1].strip()

    # Otherwise trim at the last word boundary.
    space_idx = window.rfind(" ")
    if space_idx > 0:
        return f"{window[:space_idx].rstrip(' ,;:-')}..."
    return f"{window.rstrip()}..."


class ElevenLabsClient:
    """Async HTTP client for ElevenLabs STT and streaming TTS."""

    def __init__(
        self,
        settings: Settings,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            base_url=settings.elevenlabs_base_url,
            timeout=settings.elevenlabs_timeout_seconds,
        )

    async def close(self) -> None:
        """Close the owned HTTP client."""
        if self._owns_client:
            await self._client.aclose()

    def is_stt_configured(self) -> bool:
        """Return True if an ElevenLabs API key is configured for STT."""
        return bool(self.settings.elevenlabs_api_key.strip())

    def is_tts_configured(self, voice_id: str | None = None) -> bool:
        """Return True if both ElevenLabs API key and voice ID are configured."""
        resolved_voice = (voice_id if voice_id is not None else self.settings.elevenlabs_voice_id).strip()
        return bool(self.settings.elevenlabs_api_key.strip() and resolved_voice)

    def _require_api_key(self) -> str:
        api_key = self.settings.elevenlabs_api_key.strip()
        if not api_key:
            raise VoiceNotConfiguredError(
                "ElevenLabs API key is not configured (set ELEVENLABS_API_KEY)."
            )
        return api_key

    async def transcribe(
        self,
        audio_bytes: bytes,
        *,
        content_type: str = "audio/webm",
        filename: str = "recording.webm",
    ) -> str:
        """Transcribe recorded audio bytes using ElevenLabs Scribe v3."""
        api_key = self._require_api_key()
        if not audio_bytes:
            raise ElevenLabsError("Audio recording is empty.", code="EMPTY_AUDIO", status_code=400)

        url = f"{self.settings.elevenlabs_base_url}/v1/speech-to-text"
        try:
            response = await self._client.post(
                url,
                headers={"xi-api-key": api_key},
                files={"file": (filename, audio_bytes, content_type)},
                data={"model_id": self.settings.elevenlabs_stt_model},
                timeout=self.settings.elevenlabs_timeout_seconds,
            )
        except httpx.TimeoutException as exc:
            logger.warning("ElevenLabs STT request timed out")
            raise ElevenLabsError(
                "Speech-to-text request timed out.",
                code="VOICE_TIMEOUT",
                status_code=504,
            ) from exc
        except httpx.HTTPError as exc:
            logger.warning("ElevenLabs STT HTTP error", extra={"error_type": type(exc).__name__})
            raise ElevenLabsError(
                "Speech-to-text service is unreachable.",
                code="STT_FAILED",
                status_code=502,
            ) from exc

        if response.status_code in (401, 403):
            raise ElevenLabsError(
                "ElevenLabs API key was rejected.",
                code="VOICE_AUTH_ERROR",
                status_code=502,
            )
        if response.status_code == 429:
            raise ElevenLabsError(
                "ElevenLabs rate limit exceeded.",
                code="VOICE_RATE_LIMITED",
                status_code=429,
            )
        if response.status_code >= 400:
            detail = self._extract_error_detail(response)
            raise ElevenLabsError(
                detail or f"Speech-to-text failed with status {response.status_code}.",
                code="STT_FAILED",
                status_code=502,
            )

        try:
            payload = response.json()
        except ValueError as exc:
            raise ElevenLabsError(
                "Speech-to-text returned invalid JSON.",
                code="STT_FAILED",
                status_code=502,
            ) from exc

        text = payload.get("text")
        if not isinstance(text, str):
            raise ElevenLabsError(
                "Speech-to-text response did not include recognized text.",
                code="STT_FAILED",
                status_code=502,
            )
        return text.strip()

    async def open_tts_stream(
        self,
        text: str,
        *,
        voice_id: str | None = None,
    ) -> AsyncIterator[bytes]:
        """Validate upstream TTS response and return an async byte stream iterator."""
        api_key = self._require_api_key()
        resolved_voice = (voice_id if voice_id is not None else self.settings.elevenlabs_voice_id).strip()
        if not resolved_voice:
            raise VoiceNotConfiguredError(
                "ElevenLabs Voice ID is not configured (set ELEVENLABS_VOICE_ID)."
            )

        spoken_text = truncate_for_speech(text)
        if not spoken_text:
            raise ElevenLabsError("Speech text must not be empty.", code="EMPTY_TEXT", status_code=400)

        url = f"{self.settings.elevenlabs_base_url}/v1/text-to-speech/{resolved_voice}/stream"
        request = self._client.build_request(
            "POST",
            url,
            headers={
                "xi-api-key": api_key,
                "Accept": "audio/mpeg",
            },
            json={
                "text": spoken_text,
                "model_id": self.settings.elevenlabs_tts_model,
            },
            timeout=self.settings.elevenlabs_timeout_seconds,
        )

        try:
            response = await self._client.send(request, stream=True)
        except httpx.TimeoutException as exc:
            logger.warning("ElevenLabs TTS request timed out")
            raise ElevenLabsError(
                "Text-to-speech request timed out.",
                code="VOICE_TIMEOUT",
                status_code=504,
            ) from exc
        except httpx.HTTPError as exc:
            logger.warning("ElevenLabs TTS HTTP error", extra={"error_type": type(exc).__name__})
            raise ElevenLabsError(
                "Text-to-speech service is unreachable.",
                code="TTS_FAILED",
                status_code=502,
            ) from exc

        if response.status_code >= 400:
            try:
                await response.aread()
                detail = self._extract_error_detail(response)
            finally:
                await response.aclose()

            if response.status_code in (401, 403):
                raise ElevenLabsError(
                    "ElevenLabs API key was rejected.",
                    code="VOICE_AUTH_ERROR",
                    status_code=502,
                )
            if response.status_code == 429:
                raise ElevenLabsError(
                    "ElevenLabs rate limit exceeded.",
                    code="VOICE_RATE_LIMITED",
                    status_code=429,
                )
            raise ElevenLabsError(
                detail or f"Text-to-speech failed with status {response.status_code}.",
                code="TTS_FAILED",
                status_code=502,
            )

        async def _iter_chunks() -> AsyncIterator[bytes]:
            try:
                try:
                    async for chunk in response.aiter_bytes():
                        if chunk:
                            yield chunk
                except httpx.HTTPError as exc:
                    logger.warning(
                        "ElevenLabs TTS stream interrupted",
                        extra={"error_type": type(exc).__name__},
                    )
                    raise
            finally:
                await response.aclose()

        return _iter_chunks()

    @staticmethod
    def _extract_error_detail(response: httpx.Response) -> str | None:
        try:
            data = response.json()
        except ValueError:
            return None
        if isinstance(data, dict):
            detail = data.get("detail")
            if isinstance(detail, str) and detail.strip():
                return detail.strip()
            if isinstance(detail, dict):
                msg = detail.get("message")
                if isinstance(msg, str) and msg.strip():
                    return msg.strip()
            msg = data.get("message")
            if isinstance(msg, str) and msg.strip():
                return msg.strip()
        return None
