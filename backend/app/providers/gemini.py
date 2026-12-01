"""Google AI Studio (Gemini API) provider client with strict JSON output."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import httpx

from app.config import Settings
from app.providers.ollama import (
    OllamaConfigError,
    OllamaHealthStatus,
    OllamaModelNotFoundError,
    OllamaResponseError,
    OllamaTimeoutError,
    OllamaUnavailableError,
    _strip_json_fences,
)

logger = logging.getLogger(__name__)

_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"


class GeminiClient:
    """Async client for Google AI Studio Gemini REST API."""

    def __init__(
        self,
        settings: Settings,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(base_url=_GEMINI_BASE_URL)

    async def close(self) -> None:
        """Close the owned HTTP client."""
        if self._owns_client:
            await self._client.aclose()

    async def check_health(self) -> OllamaHealthStatus:
        """Verify GEMINI_API_KEY and model availability."""
        model = self.settings.gemini_model.strip()
        api_key = self.settings.gemini_api_key.strip()
        if not api_key:
            return OllamaHealthStatus(
                reachable=False,
                base_url=_GEMINI_BASE_URL,
                model=model,
                model_available=False,
                error="GEMINI_API_KEY is not configured",
            )
        if not model:
            return OllamaHealthStatus(
                reachable=False,
                base_url=_GEMINI_BASE_URL,
                model="",
                model_available=False,
                error="GEMINI_MODEL is not configured",
            )

        try:
            response = await self._client.get(
                f"{_GEMINI_BASE_URL}/models/{model}",
                headers={"x-goog-api-key": api_key},
                timeout=self.settings.ollama_health_timeout_seconds,
            )
            if response.status_code in (401, 403):
                return OllamaHealthStatus(
                    reachable=False,
                    base_url=_GEMINI_BASE_URL,
                    model=model,
                    model_available=False,
                    error="GEMINI_API_KEY authentication failed",
                )
            if response.status_code == 404:
                return OllamaHealthStatus(
                    reachable=True,
                    base_url=_GEMINI_BASE_URL,
                    model=model,
                    model_available=False,
                    error=f"Gemini model '{model}' not found",
                )
            response.raise_for_status()
            return OllamaHealthStatus(
                reachable=True,
                base_url=_GEMINI_BASE_URL,
                model=model,
                model_available=True,
                error=None,
            )
        except httpx.TimeoutException:
            return OllamaHealthStatus(
                reachable=False,
                base_url=_GEMINI_BASE_URL,
                model=model,
                model_available=False,
                error="Gemini health check timed out",
            )
        except httpx.HTTPError:
            return OllamaHealthStatus(
                reachable=False,
                base_url=_GEMINI_BASE_URL,
                model=model,
                model_available=False,
                error="Gemini API unreachable",
            )

    async def _generate_content(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        model: str | None = None,
        cancel_event: asyncio.Event | None = None,
        response_mime_type: str | None = None,
    ) -> str:
        api_key = self.settings.gemini_api_key.strip()
        if not api_key:
            raise OllamaConfigError("GEMINI_API_KEY is not configured")

        target_model = (model or self.settings.gemini_model).strip()
        if not target_model:
            raise OllamaConfigError("GEMINI_MODEL is not configured")

        if cancel_event is not None and cancel_event.is_set():
            raise asyncio.CancelledError("Job cancelled before Gemini request")

        generation_config: dict[str, Any] = {
            "temperature": self.settings.gemini_temperature,
            "maxOutputTokens": self.settings.gemini_max_output_tokens,
        }
        if response_mime_type is not None:
            generation_config["responseMimeType"] = response_mime_type

        payload = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": generation_config,
        }

        try:
            response = await self._post_with_cancel(target_model, api_key, payload, cancel_event)
            if response.status_code in (401, 403):
                raise OllamaUnavailableError("GEMINI_API_KEY authentication failed.")
            if response.status_code == 404:
                raise OllamaModelNotFoundError(
                    f"Configured Gemini model '{target_model}' was not found"
                )
            if response.status_code == 429:
                raise OllamaTimeoutError(
                    "Gemini free-tier rate limit reached (429); please retry shortly."
                )
            response.raise_for_status()
        except asyncio.CancelledError:
            raise
        except (OllamaUnavailableError, OllamaModelNotFoundError, OllamaTimeoutError):
            raise
        except httpx.TimeoutException as exc:
            raise OllamaTimeoutError(
                f"Gemini request timed out after {self.settings.gemini_timeout_seconds}s"
            ) from exc
        except httpx.HTTPError as exc:
            raise OllamaUnavailableError("Gemini API request failed.") from exc

        try:
            body = response.json()
            candidates = body.get("candidates") or []
            parts = candidates[0]["content"]["parts"]
            content = "\n".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise OllamaResponseError("Gemini returned an unexpected response structure") from exc

        if not content:
            raise OllamaResponseError("Gemini returned empty message content")
        return content

    async def chat_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        model: str | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> dict[str, Any]:
        """Execute a JSON-formatted generateContent call against Google AI Studio."""
        content = await self._generate_content(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            model=model,
            cancel_event=cancel_event,
            response_mime_type="application/json",
        )
        try:
            parsed = json.loads(_strip_json_fences(content))
        except json.JSONDecodeError as exc:
            raise OllamaResponseError(f"Invalid JSON from Gemini: {exc}") from exc

        if not isinstance(parsed, dict):
            raise OllamaResponseError("Gemini JSON response must be an object")
        return parsed

    async def chat_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        model: str | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> str:
        """Execute a plain-text generateContent call against Google AI Studio."""
        return await self._generate_content(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            model=model,
            cancel_event=cancel_event,
            response_mime_type=None,
        )

    async def _post_with_cancel(
        self,
        model: str,
        api_key: str,
        payload: dict[str, Any],
        cancel_event: asyncio.Event | None,
    ) -> httpx.Response:
        post_coro = self._client.post(
            f"{_GEMINI_BASE_URL}/models/{model}:generateContent",
            headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
            json=payload,
            timeout=self.settings.gemini_timeout_seconds,
        )
        if cancel_event is None:
            return await post_coro

        request_task = asyncio.create_task(post_coro)
        cancel_task = asyncio.create_task(cancel_event.wait())
        try:
            done, pending = await asyncio.wait(
                {request_task, cancel_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            if cancel_task in done and cancel_event.is_set():
                raise asyncio.CancelledError("Job cancelled during Gemini inference")
            return await request_task
        except BaseException:
            if not request_task.done():
                request_task.cancel()
            if not cancel_task.done():
                cancel_task.cancel()
            raise
