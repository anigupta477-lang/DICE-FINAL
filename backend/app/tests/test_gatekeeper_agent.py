"""Tests for deterministic Gatekeeper structural validation (zero LLM/Ollama calls)."""

from __future__ import annotations

from app.agents.gatekeeper.agent import GatekeeperAgent, validate_session
from app.config import Settings
from app.models.research import CitationItem, HighlightItem, NoteItem, SourceItem


def _sample_sources() -> list[SourceItem]:
    return [
        SourceItem(
            id="src-1",
            url="https://docs.example.org/overview",
            title="Overview Docs",
            domain="docs.example.org",
            order=1,
            status="reviewed",
        ),
        SourceItem(
            id="src-2",
            url="https://spec.example.org/ipc",
            title="IPC Spec",
            domain="spec.example.org",
            order=2,
            status="reviewed",
        ),
    ]


def _sample_highlights() -> list[HighlightItem]:
    return [
        HighlightItem(
            id="hl-1",
            requestId="req-1",
            sourceId="src-1",
            sourceTitle="Overview Docs",
            sourceUrl="https://docs.example.org/overview",
            passage="AppHandle::emit broadcasts events across windows.",
            capturedAt="2026-12-01T00:00:00Z",
        )
    ]


def _sample_notes() -> list[NoteItem]:
    return [
        NoteItem(
            id="note-1",
            requestId="req-1",
            sourceId="src-1",
            highlightId="hl-1",
            text="Important for multi-window architecture.",
            createdAt="2026-12-01T00:00:01Z",
        )
    ]


def _sample_citations() -> list[CitationItem]:
    return [
        CitationItem(
            id="cit-1",
            sourceId="src-1",
            title="Overview Docs",
            url="https://docs.example.org/overview",
            domain="docs.example.org",
            quote="AppHandle::emit broadcasts events across windows.",
        )
    ]


def test_gatekeeper_validate_session_passed(test_settings: Settings) -> None:
    agent = GatekeeperAgent(test_settings, ollama_client=None)
    res = agent.validate_session(
        request_id="req-1",
        query="How does Tauri v2 IPC work?",
        sources=_sample_sources(),
        highlights=_sample_highlights(),
        notes=_sample_notes(),
        citations=_sample_citations(),
    )
    assert res.validation_status == "passed"
    assert res.passed is True
    assert res.issues == []
    assert "structural evidence-integrity" in res.validation_notes.lower()


def test_gatekeeper_rejects_empty_session_structure() -> None:
    res = validate_session(
        request_id="  ",
        query="",
        sources=[],
        highlights=[],
        notes=[],
        citations=[],
    )
    assert res.validation_status == "failed"
    assert res.passed is False
    assert len(res.issues) == 3


def test_gatekeeper_rejects_highlight_unknown_source_and_empty_passage() -> None:
    bad_hl = HighlightItem(
        id="hl-bad",
        requestId="req-1",
        sourceId="src-missing",
        sourceTitle="Missing",
        sourceUrl="https://docs.example.org/overview",
        passage="   ",
        capturedAt="2026-12-01T00:00:00Z",
    )
    res = validate_session(
        request_id="req-1",
        query="test query",
        sources=_sample_sources(),
        highlights=[bad_hl],
        notes=[],
        citations=[],
    )
    assert res.validation_status == "failed"
    assert res.passed is False
    assert any("empty passage" in i.lower() for i in res.issues)
    assert any("unknown source id" in i.lower() for i in res.issues)


def test_gatekeeper_rejects_highlight_url_mismatch() -> None:
    bad_hl = HighlightItem(
        id="hl-mismatch",
        requestId="req-1",
        sourceId="src-1",
        sourceTitle="Overview Docs",
        sourceUrl="https://evil.example.org/other",
        passage="Some passage",
        capturedAt="2026-12-01T00:00:00Z",
    )
    res = validate_session(
        request_id="req-1",
        query="test query",
        sources=_sample_sources(),
        highlights=[bad_hl],
        notes=[],
        citations=[],
    )
    assert res.validation_status == "failed"
    assert res.passed is False
    assert any("sourceurl" in i.lower() for i in res.issues)


def test_gatekeeper_rejects_invalid_or_undiscovered_citation_url() -> None:
    bad_scheme = CitationItem(
        id="cit-scheme",
        title="Local",
        url="file:///etc/passwd",
    )
    undiscovered = CitationItem(
        id="cit-unknown",
        sourceId="src-1",
        title="Unknown",
        url="https://unknown.example.org/page",
    )
    res = validate_session(
        request_id="req-1",
        query="test query",
        sources=_sample_sources(),
        highlights=[],
        notes=[],
        citations=[bad_scheme, undiscovered],
    )
    assert res.validation_status == "failed"
    assert res.passed is False
    assert len(res.issues) >= 2


def test_gatekeeper_rejects_note_invalid_source_or_highlight() -> None:
    bad_note_src = NoteItem(
        id="n-1",
        requestId="req-1",
        sourceId="src-missing",
        text="Orphan note",
        createdAt="2026-12-01T00:00:00Z",
    )
    bad_note_hl = NoteItem(
        id="n-2",
        requestId="req-1",
        sourceId="src-2",
        highlightId="hl-1",  # belongs to src-1, not src-2
        text="Cross-source mismatch",
        createdAt="2026-12-01T00:00:00Z",
    )
    bad_note_missing_hl = NoteItem(
        id="n-3",
        requestId="req-1",
        sourceId="src-1",
        highlightId="hl-missing",
        text="Missing highlight",
        createdAt="2026-12-01T00:00:00Z",
    )
    res = validate_session(
        request_id="req-1",
        query="test query",
        sources=_sample_sources(),
        highlights=_sample_highlights(),
        notes=[bad_note_src, bad_note_hl, bad_note_missing_hl],
        citations=_sample_citations(),
    )
    assert res.validation_status == "failed"
    assert res.passed is False
    assert len(res.issues) == 3


def test_gatekeeper_rejects_duplicate_ids() -> None:
    sources = _sample_sources() + [_sample_sources()[0]]
    highlights = _sample_highlights() + [_sample_highlights()[0]]
    notes = _sample_notes() + [_sample_notes()[0]]
    citations = _sample_citations() + [_sample_citations()[0]]
    res = validate_session(
        request_id="req-1",
        query="test query",
        sources=sources,
        highlights=highlights,
        notes=notes,
        citations=citations,
    )
    assert res.validation_status == "failed"
    assert res.passed is False
    assert any("Duplicate source ID" in i for i in res.issues)
    assert any("Duplicate highlight ID" in i for i in res.issues)
    assert any("Duplicate note ID" in i for i in res.issues)
    assert any("Duplicate citation ID" in i for i in res.issues)


def test_gatekeeper_rejects_mismatched_request_id() -> None:
    bad_hl = _sample_highlights()[0].model_copy(update={"requestId": "req-other"})
    bad_note = _sample_notes()[0].model_copy(update={"requestId": ""})
    res = validate_session(
        request_id="req-1",
        query="test query",
        sources=_sample_sources(),
        highlights=[bad_hl],
        notes=[bad_note],
        citations=_sample_citations(),
    )
    assert res.validation_status == "failed"
    assert res.passed is False
    assert any("Highlight 'hl-1' requestId" in i for i in res.issues)
    assert any("Note 'note-1' requestId" in i for i in res.issues)


def test_gatekeeper_rejects_unsupported_citation_claim() -> None:
    unsupported_cit = CitationItem(
        id="cit-unsupported",
        sourceId="src-1",
        title="Overview Docs",
        url="https://docs.example.org/overview",
        domain="docs.example.org",
        quote="Quantum entanglement enables faster-than-light database replication.",
    )
    res = validate_session(
        request_id="req-1",
        query="test query",
        sources=_sample_sources(),
        highlights=_sample_highlights(),
        notes=_sample_notes(),
        citations=[unsupported_cit],
    )
    assert res.validation_status == "failed"
    assert res.passed is False
    assert any("not supported by lexical evidence" in i for i in res.issues)
