"""Tests for AWS Bedrock provider client and /health integration."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError, NoCredentialsError
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.providers.bedrock import BedrockClient
from app.providers.ollama import (
    OllamaModelNotFoundError,
    OllamaResponseError,
    OllamaTimeoutError,
    OllamaUnavailableError,
)


def _bedrock_settings(**overrides) -> Settings:
    defaults = {
        "dice_llm_provider": "bedrock",
        "aws_region": "us-east-1",
        "bedrock_model": "us.amazon.nova-micro-v1:0",
        "bedrock_max_tokens": 2048,
        "bedrock_temperature": 0.2,
        "dice_research_engine_mode": "mock",
    }
    defaults.update(overrides)
    return Settings(_env_file=None, **defaults)


async def test_bedrock_chat_json_uses_explicit_max_tokens_and_parses_json() -> None:
    mock_runtime = MagicMock()
    mock_runtime.converse.return_value = {
        "output": {
            "message": {
                "content": [
                    {"text": '```json\n{"final_answer": "ok", "findings": []}\n```'}
                ]
            }
        }
    }
    client = BedrockClient(_bedrock_settings(), runtime_client=mock_runtime)
    result = await client.chat_json(
        system_prompt="Return JSON",
        user_prompt="Summarize",
    )
    assert result == {"final_answer": "ok", "findings": []}
    mock_runtime.converse.assert_called_once()
    call_kwargs = mock_runtime.converse.call_args.kwargs
    assert call_kwargs["modelId"] == "us.amazon.nova-micro-v1:0"
    assert call_kwargs["inferenceConfig"]["maxTokens"] == 2048


async def test_bedrock_chat_json_maps_errors_safely() -> None:
    mock_runtime = MagicMock()
    client = BedrockClient(_bedrock_settings(), runtime_client=mock_runtime)

    mock_runtime.converse.side_effect = NoCredentialsError()
    with pytest.raises(OllamaUnavailableError, match="credentials"):
        await client.chat_json(system_prompt="s", user_prompt="u")

    mock_runtime.converse.side_effect = ClientError(
        {"Error": {"Code": "ThrottlingException", "Message": "Rate exceeded"}},
        "Converse",
    )
    with pytest.raises(OllamaTimeoutError, match="ThrottlingException"):
        await client.chat_json(system_prompt="s", user_prompt="u")

    mock_runtime.converse.side_effect = ClientError(
        {"Error": {"Code": "ResourceNotFoundException", "Message": "Missing"}},
        "Converse",
    )
    with pytest.raises(OllamaModelNotFoundError, match="nova-micro"):
        await client.chat_json(system_prompt="s", user_prompt="u")

    mock_runtime.converse.side_effect = None
    mock_runtime.converse.return_value = {
        "output": {"message": {"content": [{"text": "not-json"}]}}
    }
    with pytest.raises(OllamaResponseError, match="Invalid JSON"):
        await client.chat_json(system_prompt="s", user_prompt="u")


async def test_bedrock_chat_json_supports_cancellation() -> None:
    mock_runtime = MagicMock()
    client = BedrockClient(_bedrock_settings(), runtime_client=mock_runtime)
    cancel_event = asyncio.Event()
    cancel_event.set()
    with pytest.raises(asyncio.CancelledError):
        await client.chat_json(
            system_prompt="s",
            user_prompt="u",
            cancel_event=cancel_event,
        )
    mock_runtime.converse.assert_not_called()


def test_health_endpoint_supports_bedrock_provider() -> None:
    mock_sts = MagicMock()
    mock_sts.get_caller_identity.return_value = {"Account": "123456789012"}
    cfg = _bedrock_settings().model_copy(update={"dice_synthesis_enabled": True})
    bedrock_client = BedrockClient(cfg, sts_client=mock_sts)
    app = create_app(settings=cfg, ollama_client=bedrock_client)  # type: ignore[arg-type]
    with TestClient(app) as client:
        resp = client.get("/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "healthy"
        assert body["provider"] == "bedrock"
        assert body["bedrock"]["model"] == "us.amazon.nova-micro-v1:0"

    mock_sts.get_caller_identity.side_effect = NoCredentialsError()
    with TestClient(app) as client:
        resp = client.get("/health")
        assert resp.status_code == 503
        assert resp.json()["status"] == "degraded"
