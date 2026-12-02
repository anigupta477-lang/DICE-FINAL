"""Tests for GET /health endpoint."""

from __future__ import annotations

import httpx
import respx
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def test_health_returns_200_without_llm_when_synthesis_disabled(test_settings: Settings) -> None:
    v1_settings = test_settings.model_copy(update={"dice_synthesis_enabled": False, "ollama_model": ""})
    app = create_app(settings=v1_settings)
    with TestClient(app) as client:
        resp = client.get("/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "healthy"
        assert body["synthesisEnabled"] is False
        assert body["activeJobId"] is None


def test_health_returns_200_when_ollama_and_model_available(test_settings: Settings) -> None:
    syn_settings = test_settings.model_copy(update={"dice_synthesis_enabled": True})
    with respx.mock(assert_all_called=True) as mock:
        mock.get("http://127.0.0.1:11434/api/tags").mock(
            return_value=httpx.Response(200, json={"models": [{"name": "test-model:latest"}]})
        )
        app = create_app(settings=syn_settings)
        with TestClient(app) as client:
            resp = client.get("/health")
            assert resp.status_code == 200
            body = resp.json()
            assert body["status"] == "healthy"
            assert body["ollama"]["reachable"] is True
            assert body["ollama"]["modelAvailable"] is True
            assert body["activeJobId"] is None


def test_health_returns_503_when_ollama_unreachable(test_settings: Settings) -> None:
    syn_settings = test_settings.model_copy(update={"dice_synthesis_enabled": True})
    with respx.mock(assert_all_called=True) as mock:
        mock.get("http://127.0.0.1:11434/api/tags").mock(
            side_effect=httpx.ConnectError("Connection refused")
        )
        app = create_app(settings=syn_settings)
        with TestClient(app) as client:
            resp = client.get("/health")
            assert resp.status_code == 503
            body = resp.json()
            assert body["status"] == "degraded"
            assert body["ollama"]["reachable"] is False


def test_health_returns_503_when_model_missing_or_unset(test_settings: Settings) -> None:
    syn_settings = test_settings.model_copy(update={"dice_synthesis_enabled": True})
    with respx.mock(assert_all_called=True) as mock:
        mock.get("http://127.0.0.1:11434/api/tags").mock(
            return_value=httpx.Response(200, json={"models": [{"name": "other-model:latest"}]})
        )
        app = create_app(settings=syn_settings)
        with TestClient(app) as client:
            resp = client.get("/health")
            assert resp.status_code == 503
            body = resp.json()
            assert body["status"] == "degraded"
            assert body["ollama"]["reachable"] is True
            assert body["ollama"]["modelAvailable"] is False

    unset_settings = Settings(
        _env_file=None,
        dice_synthesis_enabled=True,
        dice_llm_provider="ollama",
        ollama_model="",
        dice_research_engine_mode="mock",
    )
    app_unset = create_app(settings=unset_settings)
    with TestClient(app_unset) as client:
        resp = client.get("/health")
        assert resp.status_code == 503
        assert resp.json()["status"] == "degraded"
        body = resp.json()
        assert "baseUrl" not in body.get("ollama", {})
        if "error" in body.get("ollama", {}):
            assert body["ollama"]["error"] == "LLM health check failed."

        ready = client.get("/health/ready")
        assert ready.status_code == 503
        ready_body = ready.json()
        if "error" in ready_body.get("llm", {}):
            assert ready_body["llm"]["error"] == "LLM health check failed."
