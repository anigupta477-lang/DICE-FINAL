"""Shared pytest fixtures for DICE backend tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config import Settings
from app.models.research import (
    CitationMetadata,
    DiscoveredSource,
    EvidenceItem,
    ProcessedSource,
    ResearchEngineResult,
)


@pytest.fixture
def test_settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        dice_llm_provider="ollama",
        ollama_base_url="http://127.0.0.1:11434",
        ollama_model="test-model",
        ollama_timeout_seconds=5.0,
        ollama_health_timeout_seconds=1.0,
        ollama_max_retries=0,
        dice_research_engine_mode="mock",
        dice_sessions_dir=str(tmp_path / "sessions"),
        dice_logbook_path=str(tmp_path / "logs" / "workflow_logbook.jsonl"),
    )


@pytest.fixture
def sample_engine_result() -> ResearchEngineResult:
    sources = [
        DiscoveredSource(
            id="src-1",
            url="https://docs.example.org/overview",
            title="Overview Docs",
            domain="docs.example.org",
        ),
        DiscoveredSource(
            id="src-2",
            url="https://spec.example.org/ipc",
            title="IPC Spec",
            domain="spec.example.org",
        ),
    ]
    processed = [
        ProcessedSource(
            id="src-1",
            url="https://docs.example.org/overview",
            title="Overview Docs",
            domain="docs.example.org",
            status="completed",
            extracted_text="Tauri v2 uses AppHandle::emit to broadcast events across windows.",
            snippet="AppHandle::emit broadcasts events across windows.",
        ),
        ProcessedSource(
            id="src-2",
            url="https://spec.example.org/ipc",
            title="IPC Spec",
            domain="spec.example.org",
            status="completed",
            extracted_text="Windows subscribe with listen() using @tauri-apps/api/event.",
            snippet="Windows subscribe with listen().",
        ),
    ]
    return ResearchEngineResult(
        query="How does Tauri v2 handle multi-window IPC?",
        sources_discovered=sources,
        sources_processed=processed,
        extracted_findings=["AppHandle::emit broadcasts events; listen() receives them."],
        evidence_references=[
            EvidenceItem(
                id="ev-1",
                source_id="src-1",
                excerpt="Tauri v2 uses AppHandle::emit to broadcast events across windows.",
            ),
            EvidenceItem(
                id="ev-2",
                source_id="src-2",
                excerpt="Windows subscribe with listen() using @tauri-apps/api/event.",
            ),
        ],
        citation_metadata=[
            CitationMetadata(
                id="cit-1",
                source_id="src-1",
                title="Overview Docs",
                url="https://docs.example.org/overview",
                domain="docs.example.org",
                quote="AppHandle::emit broadcasts events across windows.",
            ),
            CitationMetadata(
                id="cit-2",
                source_id="src-2",
                title="IPC Spec",
                url="https://spec.example.org/ipc",
                domain="spec.example.org",
                quote="Windows subscribe with listen().",
            ),
        ],
        completion_status="completed",
    )
