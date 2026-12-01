"""Local Ollama HTTP provider client with health checks and strict JSON chat."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import httpx
from pydantic import BaseModel

from app.config import Settings

logger = logging.getLogger(__name__)


class OllamaError(Exception):
    """Base exception for Ollama provider failures."""


class OllamaConfigError(OllamaError):
    """Raised when Ollama configuration (e.g., OLLAMA_MODEL) is missing or invalid."""


class OllamaUnavailableError(OllamaError):
    """Raised when the local Ollama server cannot be reached."""


class OllamaModelNotFoundError(OllamaError):
    """Raised when the configured model is not available in Ollama."""


class OllamaTimeoutError(OllamaError):
    """Raised when an Ollama request exceeds the configured timeout."""


class OllamaResponseError(OllamaError):
    """Raised when Ollama returns a malformed or non-JSON response."""


class OllamaHealthStatus(BaseModel):
    """Structured health report for local Ollama."""

    reachable: bool
    base_url: str
    model: str
    model_available: bool
    error: str | None = None


def _strip_json_fences(raw: str) -> str:
    text = raw.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    return text


def _model_matches(configured: str, available_names: set[str]) -> bool:
    if configured in available_names:
        return True
    if ":" not in configured and f"{configured}:latest" in available_names:
        return True
    if configured.endswith(":latest") and configured[:-7] in available_names:
        return True
    return False


class OllamaClient:
    """Async client for local Ollama inference and health checks."""

    def __init__(
        self,
        settings: Settings,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(base_url=settings.ollama_base_url)

    async def close(self) -> None:
        """Close the owned HTTP client."""
        if self._owns_client:
            await self._client.aclose()

    async def check_health(self) -> OllamaHealthStatus:
        """Verify local Ollama reachability and configured model availability."""
        model = self.settings.ollama_model.strip()
        if not model:
            return OllamaHealthStatus(
                reachable=False,
                base_url=self.settings.ollama_base_url,
                model="",
                model_available=False,
                error="OLLAMA_MODEL is not configured",
            )

        try:
            response = await self._client.get(
                f"{self.settings.ollama_base_url}/api/tags",
                timeout=self.settings.ollama_health_timeout_seconds,
            )
            response.raise_for_status()
            data = response.json()
            tags = {
                item.get("name", "")
                for item in data.get("models", [])
                if isinstance(item, dict) and item.get("name")
            }
            available = _model_matches(model, tags)
            return OllamaHealthStatus(
                reachable=True,
                base_url=self.settings.ollama_base_url,
                model=model,
                model_available=available,
                error=None if available else f"Model '{model}' not found in Ollama",
            )
        except httpx.TimeoutException:
            return OllamaHealthStatus(
                reachable=False,
                base_url=self.settings.ollama_base_url,
                model=model,
                model_available=False,
                error="Ollama health check timed out",
            )
        except (httpx.HTTPError, ValueError) as exc:
            return OllamaHealthStatus(
                reachable=False,
                base_url=self.settings.ollama_base_url,
                model=model,
                model_available=False,
                error=f"Ollama unreachable: {exc}",
            )

    async def chat_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        model: str | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> dict[str, Any]:
        """Execute a JSON-formatted chat completion against local Ollama."""
        target_model = (model or self.settings.ollama_model).strip()
        if not target_model:
            raise OllamaConfigError("OLLAMA_MODEL is not configured")

        payload = {
            "model": target_model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "stream": False,
            "format": "json",
            "think": self.settings.ollama_think,
            "options": {"temperature": self.settings.ollama_temperature},
        }

        attempts = self.settings.ollama_max_retries + 1
        last_error: OllamaError | None = None

        for attempt in range(attempts):
            if cancel_event is not None and cancel_event.is_set():
                raise asyncio.CancelledError("Job cancelled before Ollama request")

            try:
                response = await self._post_with_cancel(payload, cancel_event)
                if response.status_code == 404:
                    raise OllamaModelNotFoundError(
                        f"Configured Ollama model '{target_model}' was not found"
                    )
                response.raise_for_status()

                body = response.json()
                content = body.get("message", {}).get("content")
                if not isinstance(content, str) or not content.strip():
                    raise OllamaResponseError("Ollama returned empty message content")

                parsed = json.loads(_strip_json_fences(content))
                if not isinstance(parsed, dict):
                    raise OllamaResponseError("Ollama JSON response must be an object")
                return parsed
            except OllamaModelNotFoundError:
                raise
            except asyncio.CancelledError:
                raise
            except httpx.TimeoutException as exc:
                last_error = OllamaTimeoutError(
                    f"Ollama request timed out after {self.settings.ollama_timeout_seconds}s"
                )
                logger.warning(
                    "Ollama request timeout",
                    extra={"attempt": attempt + 1, "model": target_model, "error": str(exc)},
                )
            except httpx.HTTPError as exc:
                last_error = OllamaUnavailableError(
                    f"Local Ollama service unavailable at {self.settings.ollama_base_url}: {exc}"
                )
                logger.warning(
                    "Ollama HTTP error",
                    extra={"attempt": attempt + 1, "model": target_model, "error": str(exc)},
                )
            except (json.JSONDecodeError, ValueError, OllamaResponseError) as exc:
                last_error = OllamaResponseError(f"Invalid JSON from Ollama: {exc}")
                logger.warning(
                    "Ollama malformed JSON",
                    extra={"attempt": attempt + 1, "model": target_model, "error": str(exc)},
                )

        assert last_error is not None
        raise last_error

    async def chat_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        model: str | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> str:
        """Execute a plain-text chat completion against local Ollama."""
        target_model = (model or self.settings.ollama_model).strip()
        if not target_model:
            raise OllamaConfigError("OLLAMA_MODEL is not configured")

        payload = {
            "model": target_model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "stream": False,
            "think": self.settings.ollama_think,
            "options": {"temperature": self.settings.ollama_temperature},
        }

        attempts = self.settings.ollama_max_retries + 1
        last_error: OllamaError | None = None

        for attempt in range(attempts):
            if cancel_event is not None and cancel_event.is_set():
                raise asyncio.CancelledError("Job cancelled before Ollama request")

            try:
                response = await self._post_with_cancel(payload, cancel_event)
                if response.status_code == 404:
                    raise OllamaModelNotFoundError(
                        f"Configured Ollama model '{target_model}' was not found"
                    )
                response.raise_for_status()

                body = response.json()
                content = body.get("message", {}).get("content")
                if not isinstance(content, str) or not content.strip():
                    raise OllamaResponseError("Ollama returned empty message content")
                return content.strip()
            except OllamaModelNotFoundError:
                raise
            except asyncio.CancelledError:
                raise
            except httpx.TimeoutException as exc:
                last_error = OllamaTimeoutError(
                    f"Ollama request timed out after {self.settings.ollama_timeout_seconds}s"
                )
                logger.warning(
                    "Ollama text request timeout",
                    extra={"attempt": attempt + 1, "model": target_model, "error": str(exc)},
                )
            except httpx.HTTPError as exc:
                last_error = OllamaUnavailableError(
                    f"Local Ollama service unavailable at {self.settings.ollama_base_url}: {exc}"
                )
                logger.warning(
                    "Ollama text HTTP error",
                    extra={"attempt": attempt + 1, "model": target_model, "error": str(exc)},
                )
            except (json.JSONDecodeError, ValueError, OllamaResponseError) as exc:
                last_error = OllamaResponseError(f"Invalid response from Ollama: {exc}")
                logger.warning(
                    "Ollama invalid text response",
                    extra={"attempt": attempt + 1, "model": target_model, "error": str(exc)},
                )

        assert last_error is not None
        raise last_error

    async def _post_with_cancel(
        self,
        payload: dict[str, Any],
        cancel_event: asyncio.Event | None,
    ) -> httpx.Response:
        post_coro = self._client.post(
            f"{self.settings.ollama_base_url}/api/chat",
            json=payload,
            timeout=self.settings.ollama_timeout_seconds,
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
                raise asyncio.CancelledError("Job cancelled during Ollama inference")
            return await request_task
        except BaseException:
            if not request_task.done():
                request_task.cancel()
            if not cancel_task.done():
                cancel_task.cancel()
            raise
