"""Tests for Google AI Studio (Gemini) provider client and /health integration."""

from __future__ import annotations

import asyncio

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.providers.gemini import GeminiClient
from app.providers.ollama import (
    OllamaConfigError,
    OllamaModelNotFoundError,
    OllamaResponseError,
    OllamaTimeoutError,
    OllamaUnavailableError,
)


def _gemini_settings(**overrides) -> Settings:
    defaults = {
        "dice_llm_provider": "gemini",
        "gemini_api_key": "test-gemini-key",
        "gemini_model": "gemini-2.5-flash",
        "gemini_max_output_tokens": 2048,
        "gemini_temperature": 0.2,
        "dice_research_engine_mode": "mock",
    }
    defaults.update(overrides)
    return Settings(_env_file=None, **defaults)


async def test_gemini_chat_json_success() -> None:
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post(
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent"
        ).mock(
            return_value=httpx.Response(
                200,
                json={
                    "candidates": [
                        {"content": {"parts": [{"text": '{"final_answer": "ok", "findings": []}'}]}}
                    ]
                },
            )
        )
        client = GeminiClient(_gemini_settings())
        try:
            res = await client.chat_json(system_prompt="Return JSON", user_prompt="Go")
            assert res == {"final_answer": "ok", "findings": []}
            sent_headers = route.calls[0].request.headers
            assert sent_headers.get("x-goog-api-key") == "test-gemini-key"
        finally:
            await client.close()


async def test_gemini_chat_json_errors_and_cancellation() -> None:
    client_no_key = GeminiClient(_gemini_settings(gemini_api_key=""))
    with pytest.raises(OllamaConfigError, match="GEMINI_API_KEY"):
        await client_no_key.chat_json(system_prompt="s", user_prompt="u")
    await client_no_key.close()

    with respx.mock(assert_all_called=True) as mock:
        mock.post(
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent"
        ).mock(return_value=httpx.Response(429, json={"error": "rate limit"}))
        client = GeminiClient(_gemini_settings())
        try:
            with pytest.raises(OllamaTimeoutError, match="429"):
                await client.chat_json(system_prompt="s", user_prompt="u")
        finally:
            await client.close()

    with respx.mock(assert_all_called=True) as mock:
        mock.post(
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent"
        ).mock(return_value=httpx.Response(404, json={"error": "not found"}))
        client = GeminiClient(_gemini_settings())
        try:
            with pytest.raises(OllamaModelNotFoundError, match="gemini-2.5-flash"):
                await client.chat_json(system_prompt="s", user_prompt="u")
        finally:
            await client.close()

    with respx.mock(assert_all_called=True) as mock:
        mock.post(
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent"
        ).mock(
            return_value=httpx.Response(
                200,
                json={"candidates": [{"content": {"parts": [{"text": "not json"}]}}]},
            )
        )
        client = GeminiClient(_gemini_settings())
        try:
            with pytest.raises(OllamaResponseError, match="Invalid JSON"):
                await client.chat_json(system_prompt="s", user_prompt="u")
        finally:
            await client.close()

    client_cancel = GeminiClient(_gemini_settings())
    cancel_ev = asyncio.Event()
    cancel_ev.set()
    with pytest.raises(asyncio.CancelledError):
        await client_cancel.chat_json(system_prompt="s", user_prompt="u", cancel_event=cancel_ev)
    await client_cancel.close()


def test_health_endpoint_supports_gemini_provider() -> None:
    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash").mock(
            return_value=httpx.Response(200, json={"name": "models/gemini-2.5-flash"})
        )
        app = create_app(settings=_gemini_settings(dice_synthesis_enabled=True))
        with TestClient(app) as client:
            resp = client.get("/health")
            assert resp.status_code == 200
            body = resp.json()
            assert body["status"] == "healthy"
            assert body["provider"] == "gemini"
            assert body["gemini"]["model"] == "gemini-2.5-flash"

    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash").mock(
            return_value=httpx.Response(403, json={"error": "forbidden"})
        )
        app = create_app(settings=_gemini_settings(dice_synthesis_enabled=True))
        with TestClient(app) as client:
            resp = client.get("/health")
            assert resp.status_code == 503
            assert resp.json()["status"] == "degraded"
