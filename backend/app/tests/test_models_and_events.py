"""Tests for HITL WebSocket wire-protocol models and event builders."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.models.events import (
    make_gatekeeper_validation,
    make_highlight_saved,
    make_note_saved,
    make_research_completed,
    make_research_state,
    make_source_active_changed,
    make_source_queue_ready,
    make_sources_discovered,
    parse_client_command,
)
from app.models.research import CitationItem, HighlightItem, NoteItem, SourceItem


def test_parse_all_hitl_client_commands() -> None:
    cmd1 = parse_client_command(
        '{"type":"submit_research","payload":{"requestId":"r1","query":"Tauri IPC","mode":"voice"}}'
    )
    assert cmd1.type == "submit_research"
    assert cmd1.payload.requestId == "r1"
    assert cmd1.payload.query == "Tauri IPC"
    assert cmd1.payload.mode == "voice"

    cmd2 = parse_client_command(
        '{"type":"save_highlight","payload":{"requestId":"r1","sourceId":"src-1"}}'
    )
    assert cmd2.type == "save_highlight"
    assert cmd2.payload.sourceId == "src-1"

    cmd3 = parse_client_command(
        '{"type":"add_note","payload":{"requestId":"r1","sourceId":"src-1","text":"Key point","highlightId":"hl-1"}}'
    )
    assert cmd3.type == "add_note"
    assert cmd3.payload.highlightId == "hl-1"

    assert parse_client_command('{"type":"next_source","payload":{"requestId":"r1"}}').type == "next_source"
    assert parse_client_command('{"type":"skip_source","payload":{"requestId":"r1"}}').type == "skip_source"
    assert parse_client_command('{"type":"stop_research","payload":{"requestId":"r1"}}').type == "stop_research"
    assert parse_client_command('{"type":"request_state","payload":{}}').type == "request_state"
    assert parse_client_command('{"type":"ping","payload":{}}').type == "ping"


def test_parse_rejects_empty_request_id_or_query() -> None:
    with pytest.raises(ValidationError):
        parse_client_command(
            '{"type":"submit_research","payload":{"requestId":"  ","query":"abc"}}'
        )
    with pytest.raises(ValidationError):
        parse_client_command(
            '{"type":"submit_research","payload":{"requestId":"r1","query":"   "}}'
        )


def test_wire_events_camelcase_and_no_internal_bloat() -> None:
    src = SourceItem(
        id="src-1",
        url="https://example.org/doc",
        title="Example Doc",
        domain="example.org",
        order=1,
        status="reviewing",
    )
    hl = HighlightItem(
        id="hl-1",
        requestId="req-1",
        sourceId="src-1",
        sourceTitle="Example Doc",
        sourceUrl="https://example.org/doc",
        passage="Exact quoted passage.",
        capturedAt="2026-12-01T00:00:00Z",
        start_offset=10,
        end_offset=31,
        heading_path=["Overview"],
    )
    note = NoteItem(
        id="note-1",
        requestId="req-1",
        sourceId="src-1",
        highlightId="hl-1",
        text="My personal note.",
        createdAt="2026-12-01T00:00:01Z",
    )
    cit = CitationItem(
        id="cit-1",
        sourceId="src-1",
        title="Example Doc",
        url="https://example.org/doc",
        domain="example.org",
        quote="Exact quoted passage.",
    )

    disc = make_sources_discovered("req-1", [src])
    assert disc["type"] == "sources.discovered"
    assert disc["payload"]["sources"][0]["order"] == 1

    queue_ev = make_source_queue_ready("req-1", [src])
    assert queue_ev["payload"]["totalSources"] == 1

    active_ev = make_source_active_changed(
        "req-1", "src-1", src.url, src.title, 1, 1, "reviewing", domain="example.org"
    )
    assert active_ev["payload"]["index"] == 1
    assert active_ev["payload"]["status"] == "reviewing"

    hl_ev = make_highlight_saved("req-1", hl)
    hl_wire = hl_ev["payload"]["highlight"]
    assert hl_wire["passage"] == "Exact quoted passage."
    assert "start_offset" not in hl_wire
    assert "end_offset" not in hl_wire
    assert "heading_path" not in hl_wire

    note_ev = make_note_saved("req-1", note)
    assert note_ev["payload"]["note"]["highlightId"] == "hl-1"

    val_ev = make_gatekeeper_validation("req-1", "passed", True, "Checks passed.")
    assert val_ev["payload"]["passed"] is True

    comp_ev = make_research_completed(
        request_id="req-1",
        query="test",
        sources=[src],
        highlights=[hl],
        notes=[note],
        citations=[cit],
        validation_status="passed",
        validation_notes="Checks passed.",
        passed=True,
    )
    assert comp_ev["payload"]["synthesisDisabled"] is True
    assert comp_ev["payload"]["validationStatus"] == "passed"
    assert "finalAnswer" not in comp_ev["payload"]

    state_ev = make_research_state(
        request_id="req-1",
        state="reviewing",
        query="test",
        sources=[src],
        active_source_id="src-1",
        highlights=[hl],
        notes=[note],
        citations=[cit],
        validation_status="pending",
    )
    assert state_ev["type"] == "research.state"
    assert state_ev["payload"]["synthesisDisabled"] is True
    assert state_ev["payload"]["activeSourceId"] == "src-1"
