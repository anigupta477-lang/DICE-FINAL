"""Tests for ResearchCoordinator error propagation, secret redaction, and partial results."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.config import Settings
from app.models.jobs import JobRecord
from app.models.research import (
    CitationItem,
    CitationMetadata,
    DiscoveredSource,
    EvidenceItem,
    FindingItem,
    GatekeeperResult,
    ProcessedSource,
    ProcessingError,
    ResearchEngineResult,
    SynthesisResult,
)
from app.orchestration.coordinator import ResearchCoordinator


class _StubEngine:
    def __init__(self, result: ResearchEngineResult | None = None, exc: Exception | None = None) -> None:
        self._result = result
        self._exc = exc

    async def run(self, query: str, **kwargs: Any) -> ResearchEngineResult:
        if self._exc is not None:
            raise self._exc
        assert self._result is not None
        return self._result


class _StubSynthesis:
    def __init__(self, result: SynthesisResult | None = None) -> None:
        self.called = False
        self._result = result

    async def synthesize(self, **kwargs: Any) -> SynthesisResult:
        self.called = True
        assert self._result is not None
        return self._result


class _StubGatekeeper:
    def __init__(self, result: GatekeeperResult | None = None) -> None:
        self.called = False
        self._result = result

    async def validate(self, **kwargs: Any) -> GatekeeperResult:
        self.called = True
        assert self._result is not None
        return self._result


@pytest.mark.parametrize(
    ("stage", "error_message"),
    [
        ("discovery", "DISCOVERY_QUOTA_EXHAUSTED: Tavily quota exceeded."),
        ("discovery", "DISCOVERY_NOT_CONFIGURED: TAVILY_API_KEY is missing."),
        ("browser", "BROWSER_LAUNCH_FAILED: Chromium failed to launch."),
    ],
)
async def test_failed_engine_propagates_safe_error_message(
    test_settings: Settings,
    stage: str,
    error_message: str,
) -> None:
    events: list[dict[str, Any]] = []

    async def broadcast(event: dict[str, Any]) -> None:
        events.append(event)

    engine_result = ResearchEngineResult(
        query="test query",
        processing_errors=[ProcessingError(stage=stage, message=error_message)],
        completion_status="failed",
    )
    synthesis = _StubSynthesis()
    gatekeeper = _StubGatekeeper()
    coordinator = ResearchCoordinator(
        settings=test_settings,
        research_engine=_StubEngine(result=engine_result),  # type: ignore[arg-type]
        synthesis_agent=synthesis,  # type: ignore[arg-type]
        gatekeeper_agent=gatekeeper,  # type: ignore[arg-type]
        broadcast=broadcast,
    )
    job = JobRecord(request_id="req-fail-1", query="test query")

    await coordinator.run(job)

    assert job.state == "failed"
    assert job.error == error_message
    assert not synthesis.called
    assert not gatekeeper.called

    scout_errors = [
        ev
        for ev in events
        if ev["type"] == "agent.status"
        and ev["payload"]["agentId"] == "scout_swarm"
        and ev["payload"]["status"] == "error"
    ]
    assert len(scout_errors) == 1
    assert scout_errors[0]["payload"]["detail"] == error_message

    failed_events = [ev for ev in events if ev["type"] == "research.failed"]
    assert len(failed_events) == 1
    assert failed_events[0]["payload"]["error"] == error_message


async def test_failed_engine_prefers_fatal_stages_deduplicates_and_sanitizes(
    test_settings: Settings,
) -> None:
    events: list[dict[str, Any]] = []

    async def broadcast(event: dict[str, Any]) -> None:
        events.append(event)

    engine_result = ResearchEngineResult(
        query="test query",
        processing_errors=[
            ProcessingError(source_id="src-1", stage="extraction", message="Timed out"),
            ProcessingError(
                stage="discovery",
                message="DISCOVERY_AUTH_ERROR: rejected tvly-dev-secretkey123",
            ),
            ProcessingError(
                stage="discovery",
                message="DISCOVERY_AUTH_ERROR: rejected tvly-dev-secretkey123",
            ),
        ],
        completion_status="failed",
    )
    coordinator = ResearchCoordinator(
        settings=test_settings,
        research_engine=_StubEngine(result=engine_result),  # type: ignore[arg-type]
        synthesis_agent=_StubSynthesis(),  # type: ignore[arg-type]
        gatekeeper_agent=_StubGatekeeper(),  # type: ignore[arg-type]
        broadcast=broadcast,
    )
    job = JobRecord(request_id="req-fail-2", query="test query")

    await coordinator.run(job)

    expected = "DISCOVERY_AUTH_ERROR: rejected tvly-[REDACTED]"
    assert job.error == expected
    assert "tvly-dev-secretkey123" not in (job.error or "")
    assert "Timed out" not in (job.error or "")


async def test_failed_engine_empty_errors_uses_fallback(test_settings: Settings) -> None:
    events: list[dict[str, Any]] = []

    async def broadcast(event: dict[str, Any]) -> None:
        events.append(event)

    engine_result = ResearchEngineResult(
        query="test query",
        processing_errors=[],
        completion_status="failed",
    )
    coordinator = ResearchCoordinator(
        settings=test_settings,
        research_engine=_StubEngine(result=engine_result),  # type: ignore[arg-type]
        synthesis_agent=_StubSynthesis(),  # type: ignore[arg-type]
        gatekeeper_agent=_StubGatekeeper(),  # type: ignore[arg-type]
        broadcast=broadcast,
    )
    job = JobRecord(request_id="req-fail-3", query="test query")

    await coordinator.run(job)

    assert job.state == "failed"
    assert job.error == "Research engine failed to extract usable sources."


async def test_unexpected_exception_redacts_secrets(test_settings: Settings) -> None:
    events: list[dict[str, Any]] = []

    async def broadcast(event: dict[str, Any]) -> None:
        events.append(event)

    exc = RuntimeError(
        "Tavily request failed with key tvly-prod-abc123XYZ and header Authorization: Bearer sk-secret-token.99"
    )
    coordinator = ResearchCoordinator(
        settings=test_settings,
        research_engine=_StubEngine(exc=exc),  # type: ignore[arg-type]
        synthesis_agent=_StubSynthesis(),  # type: ignore[arg-type]
        gatekeeper_agent=_StubGatekeeper(),  # type: ignore[arg-type]
        broadcast=broadcast,
    )
    job = JobRecord(request_id="req-exc-1", query="test query")

    await coordinator.run(job)

    assert job.state == "failed"
    assert job.error is not None
    assert "tvly-prod-abc123XYZ" not in job.error
    assert "sk-secret-token.99" not in job.error
    assert "tvly-[REDACTED]" in job.error
    assert "Bearer [REDACTED]" in job.error

    failed_events = [ev for ev in events if ev["type"] == "research.failed"]
    assert len(failed_events) == 1
    assert failed_events[0]["payload"]["error"] == job.error

    agent_errors = [
        ev
        for ev in events
        if ev["type"] == "agent.status" and ev["payload"]["status"] == "error"
    ]
    assert len(agent_errors) == 1
    assert agent_errors[0]["payload"]["detail"] == job.error


async def test_partial_completion_proceeds_to_synthesis_and_gatekeeper(
    test_settings: Settings,
) -> None:
    events: list[dict[str, Any]] = []

    async def broadcast(event: dict[str, Any]) -> None:
        events.append(event)

    engine_result = ResearchEngineResult(
        query="How does Tauri v2 handle IPC?",
        sources_discovered=[
            DiscoveredSource(id="src-1", url="https://v2.tauri.app/ipc", title="Tauri IPC", domain="v2.tauri.app"),
            DiscoveredSource(id="src-2", url="https://example.com/blocked", title="Blocked", domain="example.com"),
        ],
        sources_processed=[
            ProcessedSource(
                id="src-1",
                url="https://v2.tauri.app/ipc",
                title="Tauri IPC",
                domain="v2.tauri.app",
                status="completed",
                extracted_text="Tauri v2 uses AppHandle::emit for cross-window IPC.",
                snippet="AppHandle::emit for cross-window IPC.",
            ),
            ProcessedSource(
                id="src-2",
                url="https://example.com/blocked",
                title="Blocked",
                domain="example.com",
                status="failed",
                error="HTTP 403",
            ),
        ],
        extracted_findings=["AppHandle::emit is used for cross-window IPC."],
        evidence_references=[
            EvidenceItem(
                id="ev-1",
                source_id="src-1",
                excerpt="Tauri v2 uses AppHandle::emit for cross-window IPC.",
            )
        ],
        citation_metadata=[
            CitationMetadata(
                id="cit-1",
                source_id="src-1",
                title="Tauri IPC",
                url="https://v2.tauri.app/ipc",
                domain="v2.tauri.app",
                quote="AppHandle::emit for cross-window IPC.",
            )
        ],
        processing_errors=[
            ProcessingError(source_id="src-2", stage="extraction", message="HTTP 403"),
        ],
        completion_status="partial",
    )

    synthesis = _StubSynthesis(
        SynthesisResult(
            final_answer="Tauri v2 uses AppHandle::emit for cross-window IPC.",
            findings=[
                FindingItem(
                    id="find-1",
                    title="IPC Emission",
                    summary="AppHandle::emit broadcasts events.",
                    confidence=0.9,
                    source_ids=["src-1"],
                )
            ],
            citations=[
                CitationItem(
                    id="cit-1",
                    title="Tauri IPC",
                    url="https://v2.tauri.app/ipc",
                    domain="v2.tauri.app",
                    quote="AppHandle::emit for cross-window IPC.",
                )
            ],
        )
    )
    gatekeeper = _StubGatekeeper(
        GatekeeperResult(
            status="passed",
            confidence=0.95,
            notes="Verified against extracted evidence.",
        )
    )

    coordinator = ResearchCoordinator(
        settings=test_settings,
        research_engine=_StubEngine(result=engine_result),  # type: ignore[arg-type]
        synthesis_agent=synthesis,  # type: ignore[arg-type]
        gatekeeper_agent=gatekeeper,  # type: ignore[arg-type]
        broadcast=broadcast,
    )
    job = JobRecord(request_id="req-partial-1", query="How does Tauri v2 handle IPC?")

    await coordinator.run(job)

    assert synthesis.called is True
    assert gatekeeper.called is True
    assert job.state == "completed"
    completed_events = [ev for ev in events if ev["type"] == "research.completed"]
    assert len(completed_events) == 1
    assert completed_events[0]["payload"]["finalAnswer"] == "Tauri v2 uses AppHandle::emit for cross-window IPC."
