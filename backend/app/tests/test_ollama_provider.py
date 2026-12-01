"""Tests for OllamaClient error handling and JSON parsing."""

from __future__ import annotations

import httpx
import pytest
import respx

from app.config import Settings
from app.providers.ollama import (
    OllamaClient,
    OllamaConfigError,
    OllamaModelNotFoundError,
    OllamaResponseError,
    OllamaTimeoutError,
    OllamaUnavailableError,
)


async def test_ollama_chat_json_success(test_settings: Settings) -> None:
    with respx.mock(assert_all_called=True) as mock:
        mock.post("http://127.0.0.1:11434/api/chat").mock(
            return_value=httpx.Response(
                200,
                json={"message": {"content": '{"ok": true, "count": 2}'}},
            )
        )
        client = OllamaClient(test_settings)
        try:
            result = await client.chat_json(system_prompt="sys", user_prompt="usr")
            assert result == {"ok": True, "count": 2}
        finally:
            await client.close()


async def test_ollama_chat_json_requires_configured_model() -> None:
    cfg = Settings(ollama_model="")
    client = OllamaClient(cfg)
    try:
        with pytest.raises(OllamaConfigError):
            await client.chat_json(system_prompt="sys", user_prompt="usr")
    finally:
        await client.close()


async def test_ollama_chat_json_timeout_unavailable_404_and_bad_json(test_settings: Settings) -> None:
    client = OllamaClient(test_settings)
    try:
        with respx.mock() as mock:
            mock.post("http://127.0.0.1:11434/api/chat").mock(
                side_effect=httpx.ReadTimeout("timed out")
            )
            with pytest.raises(OllamaTimeoutError):
                await client.chat_json(system_prompt="sys", user_prompt="usr")

        with respx.mock() as mock:
            mock.post("http://127.0.0.1:11434/api/chat").mock(
                side_effect=httpx.ConnectError("refused")
            )
            with pytest.raises(OllamaUnavailableError):
                await client.chat_json(system_prompt="sys", user_prompt="usr")

        with respx.mock() as mock:
            mock.post("http://127.0.0.1:11434/api/chat").mock(
                return_value=httpx.Response(404, json={"error": "model not found"})
            )
            with pytest.raises(OllamaModelNotFoundError):
                await client.chat_json(system_prompt="sys", user_prompt="usr")

        with respx.mock() as mock:
            mock.post("http://127.0.0.1:11434/api/chat").mock(
                return_value=httpx.Response(200, json={"message": {"content": "not json"}})
            )
            with pytest.raises(OllamaResponseError):
                await client.chat_json(system_prompt="sys", user_prompt="usr")
    finally:
        await client.close()
