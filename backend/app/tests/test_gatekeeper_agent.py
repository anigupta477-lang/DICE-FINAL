"""Tests for GatekeeperAgent deterministic and Ollama validation."""

from __future__ import annotations

import json

import httpx
import respx

from app.agents.gatekeeper.agent import GatekeeperAgent
from app.config import Settings
from app.models.research import (
    CitationItem,
    FindingItem,
    ResearchEngineResult,
    SynthesisResult,
)
from app.providers.ollama import OllamaClient


async def test_gatekeeper_passed_and_flagged(
    test_settings: Settings,
    sample_engine_result: ResearchEngineResult,
) -> None:
    synthesis = SynthesisResult(
        final_answer="Tauri v2 uses AppHandle::emit and listen().",
        findings=[
            FindingItem(
                id="find-1",
                title="Event Broadcast",
                summary="AppHandle::emit broadcasts events.",
                confidence=0.9,
                sourceIds=["src-1"],
            )
        ],
        citations=[
            CitationItem(
                id="cit-1",
                title="Overview Docs",
                url="https://docs.example.org/overview",
                domain="docs.example.org",
            )
        ],
    )

    with respx.mock(assert_all_called=True) as mock:
        mock.post("http://127.0.0.1:11434/api/chat").mock(
            return_value=httpx.Response(
                200,
                json={
                    "message": {
                        "content": json.dumps(
                            {
                                "status": "passed",
                                "confidence": 0.92,
                                "issues": [],
                                "notes": "All claims supported.",
                            }
                        )
                    }
                },
            )
        )
        ollama = OllamaClient(test_settings)
        try:
            agent = GatekeeperAgent(test_settings, ollama)
            res = await agent.validate(
                query=sample_engine_result.query,
                engine_result=sample_engine_result,
                synthesis=synthesis,
            )
            assert res.status == "passed"
        finally:
            await ollama.close()

    # Partial engine result forces flagged status
    partial_engine = sample_engine_result.model_copy(update={"completion_status": "partial"})
    with respx.mock(assert_all_called=True) as mock:
        mock.post("http://127.0.0.1:11434/api/chat").mock(
            return_value=httpx.Response(
                200,
                json={
                    "message": {
                        "content": json.dumps(
                            {
                                "status": "passed",
                                "confidence": 0.85,
                                "issues": [],
                                "notes": "Supported by remaining sources.",
                            }
                        )
                    }
                },
            )
        )
        ollama = OllamaClient(test_settings)
        try:
            agent = GatekeeperAgent(test_settings, ollama)
            res = await agent.validate(
                query=partial_engine.query,
                engine_result=partial_engine,
                synthesis=synthesis,
            )
            assert res.status == "flagged"
            assert "partial" in res.notes.lower()
        finally:
            await ollama.close()


async def test_gatekeeper_fails_fast_on_fabricated_citation_url(
    test_settings: Settings,
    sample_engine_result: ResearchEngineResult,
) -> None:
    bad_synthesis = SynthesisResult(
        final_answer="Some answer.",
        findings=[
            FindingItem(
                id="find-1",
                title="Event Broadcast",
                summary="AppHandle::emit broadcasts events.",
                sourceIds=["src-1"],
            )
        ],
        citations=[
            CitationItem(
                id="cit-fake",
                title="Fake",
                url="https://fake.example.invalid/nope",
            )
        ],
    )
    ollama = OllamaClient(test_settings)
    try:
        agent = GatekeeperAgent(test_settings, ollama)
        res = await agent.validate(
            query=sample_engine_result.query,
            engine_result=sample_engine_result,
            synthesis=bad_synthesis,
        )
        assert res.status == "failed"
        assert "not discovered" in res.notes
    finally:
        await ollama.close()
