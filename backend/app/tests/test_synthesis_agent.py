"""Tests for SynthesisAgent grounding and failure behavior."""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from app.agents.synthesis.agent import SynthesisAgent, SynthesisError
from app.config import Settings
from app.models.research import ResearchEngineResult
from app.providers.ollama import OllamaClient


async def test_synthesis_grounds_findings_and_strips_hallucinated_refs(
    test_settings: Settings,
    sample_engine_result: ResearchEngineResult,
) -> None:
    llm_payload = {
        "final_answer": "Tauri v2 broadcasts events via AppHandle::emit and listens via listen().",
        "findings": [
            {
                "id": "find-1",
                "title": "Event Broadcast",
                "summary": "AppHandle::emit sends events across windows.",
                "confidence": 0.9,
                "sourceIds": ["src-1", "src-hallucinated"],
            },
            {
                "id": "find-bad",
                "title": "Hallucinated Finding",
                "summary": "Should be dropped because sourceIds is invalid.",
                "confidence": 0.5,
                "sourceIds": ["src-nonexistent"],
            },
        ],
        "citations": [
            {
                "id": "cit-1",
                "title": "Overview Docs",
                "url": "https://docs.example.org/overview",
                "domain": "docs.example.org",
                "quote": "AppHandle::emit broadcasts events across windows.",
            },
            {
                "id": "cit-fake",
                "title": "Fake",
                "url": "https://invented.invalid/fake",
            },
        ],
        "contradictions": [],
    }

    progress_steps: list[int] = []

    async def on_progress(pct: int, step: str, findings) -> None:
        progress_steps.append(pct)

    with respx.mock(assert_all_called=True) as mock:
        mock.post("http://127.0.0.1:11434/api/chat").mock(
            return_value=httpx.Response(200, json={"message": {"content": json.dumps(llm_payload)}})
        )
        ollama = OllamaClient(test_settings)
        try:
            agent = SynthesisAgent(test_settings, ollama)
            result = await agent.synthesize(
                query=sample_engine_result.query,
                engine_result=sample_engine_result,
                on_progress=on_progress,
            )
            assert len(result.findings) == 1
            assert result.findings[0].source_ids == ["src-1"]
            assert len(result.citations) == 1
            assert result.citations[0].url == "https://docs.example.org/overview"
            assert progress_steps == [15, 45, 100]
        finally:
            await ollama.close()


async def test_synthesis_fails_when_no_usable_sources(test_settings: Settings) -> None:
    empty_result = ResearchEngineResult(query="anything", completion_status="failed")
    ollama = OllamaClient(test_settings)
    try:
        agent = SynthesisAgent(test_settings, ollama)
        with pytest.raises(SynthesisError):
            await agent.synthesize(query="anything", engine_result=empty_result)
    finally:
        await ollama.close()
