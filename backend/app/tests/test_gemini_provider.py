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
        "gemini_model": "gemini-3.8-flash",
        "gemini_max_output_tokens": 2048,
        "gemini_temperature": 0.2,
        "dice_research_engine_mode": "mock",
    }
    defaults.update(overrides)
    return Settings(_env_file=None, **defaults)


async def test_gemini_chat_json_success() -> None:
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post(
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent"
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
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent"
        ).mock(return_value=httpx.Response(429, json={"error": "rate limit"}))
        client = GeminiClient(_gemini_settings())
        try:
            with pytest.raises(OllamaTimeoutError, match="429"):
                await client.chat_json(system_prompt="s", user_prompt="u")
        finally:
            await client.close()

    with respx.mock(assert_all_called=True) as mock:
        mock.post(
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent"
        ).mock(return_value=httpx.Response(404, json={"error": "not found"}))
        client = GeminiClient(_gemini_settings())
        try:
            with pytest.raises(OllamaModelNotFoundError, match="gemini-3.8-flash"):
                await client.chat_json(system_prompt="s", user_prompt="u")
        finally:
            await client.close()

    with respx.mock(assert_all_called=True) as mock:
        mock.post(
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent"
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
        mock.get("https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash").mock(
            return_value=httpx.Response(200, json={"name": "models/gemini-3.8-flash"})
        )
        app = create_app(settings=_gemini_settings(dice_synthesis_enabled=True))
        with TestClient(app) as client:
            resp = client.get("/health")
            assert resp.status_code == 200
            body = resp.json()
            assert body["status"] == "healthy"
            assert body["provider"] == "gemini"
            assert body["gemini"]["model"] == "gemini-3.8-flash"

    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash").mock(
            return_value=httpx.Response(403, json={"error": "forbidden"})
        )
        app = create_app(settings=_gemini_settings(dice_synthesis_enabled=True))
        with TestClient(app) as client:
            resp = client.get("/health")
            assert resp.status_code == 503
            assert resp.json()["status"] == "degraded"


def test_default_llm_provider_is_gemini() -> None:
    cfg = Settings(_env_file=None)
    assert cfg.dice_llm_provider == "gemini"


async def test_gemini_chat_text_omits_json_mime_type() -> None:
    import json as _json

    with respx.mock(assert_all_called=True) as mock:
        route = mock.post(
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent"
        ).mock(
            return_value=httpx.Response(
                200,
                json={
                    "candidates": [
                        {"content": {"parts": [{"text": "  Spoken summary answer.  "}]}}
                    ]
                },
            )
        )
        client = GeminiClient(_gemini_settings())
        try:
            res = await client.chat_text(system_prompt="Be concise", user_prompt="Explain")
            assert res == "Spoken summary answer."
            sent_body = _json.loads(route.calls[0].request.content)
            assert "responseMimeType" not in sent_body["generationConfig"]
        finally:
            await client.close()


def test_voice_explain_uses_gemini_client() -> None:
    with respx.mock(assert_all_called=True) as mock:
        mock.post(
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent"
        ).mock(
            return_value=httpx.Response(
                200,
                json={
                    "candidates": [
                        {"content": {"parts": [{"text": "Gemini explains this clearly."}]}}
                    ]
                },
            )
        )
        app = create_app(settings=_gemini_settings())
        assert isinstance(app.state.voice_ollama_client, GeminiClient)
        with TestClient(app) as client:
            resp = client.post("/api/voice/explain", json={"prompt": "Explain this"})
            assert resp.status_code == 200
            body = resp.json()
            assert body["available"] is True
            assert body["text"] == "Gemini explains this clearly."
