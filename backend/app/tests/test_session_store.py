"""Tests for atomic JSON SessionStore persistence."""

from __future__ import annotations

from pathlib import Path

from app.models.jobs import JobRecord
from app.models.research import CitationItem, HighlightItem, NoteItem, SourceItem
from app.storage.session_store import SessionStore


def test_session_store_persists_and_rehydrates_full_session(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions")

    job = JobRecord(
        request_id="req-store-1",
        query="Tauri v2 IPC",
        mode="text",
        state="completed",
        active_source_id=None,
        sources=[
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
                status="failed",
                error="Navigation timeout",
            ),
        ],
        highlights=[
            HighlightItem(
                id="hl-1",
                requestId="req-store-1",
                sourceId="src-1",
                sourceTitle="Overview Docs",
                sourceUrl="https://docs.example.org/overview",
                passage="Exact verbatim passage.",
                capturedAt="2026-12-01T00:00:00Z",
                start_offset=12,
                end_offset=35,
                heading_path=["Architecture", "IPC"],
            )
        ],
        notes=[
            NoteItem(
                id="note-1",
                requestId="req-store-1",
                sourceId="src-1",
                highlightId="hl-1",
                text="User note linked to highlight.",
                createdAt="2026-12-01T00:00:05Z",
            )
        ],
        citations=[
            CitationItem(
                id="cit-1",
                sourceId="src-1",
                title="Overview Docs",
                url="https://docs.example.org/overview",
                domain="docs.example.org",
                quote="Exact verbatim passage.",
            )
        ],
        validation_status="passed",
        validation_passed=True,
        validation_notes="Structural evidence-integrity checks passed.",
    )

    saved_path = store.save_job(job)
    assert saved_path.exists()

    raw = store.load_raw("req-store-1")
    assert raw is not None
    assert raw["synthesisDisabled"] is True
    assert raw["highlights"][0]["start_offset"] == 12
    assert raw["highlights"][0]["end_offset"] == 35
    assert raw["highlights"][0]["heading_path"] == ["Architecture", "IPC"]
    assert raw["notes"][0]["highlightId"] == "hl-1"
    assert raw["sources"][1]["status"] == "failed"
    assert raw["validation"]["passed"] is True

    rehydrated = store.load_job("req-store-1")
    assert rehydrated is not None
    assert rehydrated.request_id == "req-store-1"
    assert rehydrated.state == "completed"
    assert len(rehydrated.sources) == 2
    assert len(rehydrated.highlights) == 1
    assert rehydrated.highlights[0].start_offset == 12
    assert len(rehydrated.notes) == 1
    assert rehydrated.validation_passed is True
