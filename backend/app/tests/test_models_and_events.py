"""Tests for wire-protocol models, command parsing, and camelCase event builders."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.models.events import (
    make_agent_status,
    make_error,
    make_gatekeeper_validation,
    make_research_completed,
    make_research_failed,
    make_research_resumed,
    make_research_stopped,
    make_research_submitted,
    make_source_completed,
    make_source_discovered,
    make_source_processing,
    make_synthesis_progress,
    parse_client_command,
)
from app.models.research import CitationItem, DiscoveredSource, FindingItem

FRONTEND_VALID_EVENT_TYPES = {
    "research.submitted",
    "agent.status",
    "source.discovered",
    "source.processing",
    "source.completed",
    "synthesis.progress",
    "gatekeeper.validation",
    "research.completed",
    "research.failed",
    "research.stopped",
    "research.resumed",
}


def test_parse_client_commands() -> None:
    cmd = parse_client_command(
        '{"type": "submit_research", "payload": {"requestId": "req-1", "query": "test query", "mode": "voice"}}'
    )
    assert cmd.type == "submit_research"
    assert cmd.payload.requestId == "req-1"
    assert cmd.payload.mode == "voice"

    stop_cmd = parse_client_command(
        '{"type": "stop_research", "payload": {"requestId": "req-1"}}'
    )
    assert stop_cmd.type == "stop_research"

    resume_cmd = parse_client_command(
        '{"type": "resume_research", "payload": {"requestId": "req-1"}}'
    )
    assert resume_cmd.type == "resume_research"

    ping_cmd = parse_client_command('{"type": "ping"}')
    assert ping_cmd.type == "ping"


def test_parse_invalid_commands_raise() -> None:
    with pytest.raises(ValidationError):
        parse_client_command('{"type": "submit_research", "payload": {"requestId": "req-1", "query": "   "}}')

    with pytest.raises(ValidationError):
        parse_client_command('{"type": "unknown", "payload": {}}')


def test_backend_events_match_frontend_whitelist_and_camelcase() -> None:
    findings = [FindingItem(id="f1", title="T", summary="S", confidence=0.9, sourceIds=["src-1"])]
    citations = [CitationItem(id="c1", title="C", url="https://example.org", domain="example.org")]
    sources = [DiscoveredSource(id="src-1", url="https://example.org", title="Ex", domain="example.org")]

    events = [
        make_research_submitted("req-1", "hello"),
        make_agent_status("req-1", "scout_swarm", "running", detail="Searching"),
        make_source_discovered("req-1", sources),
        make_source_processing("req-1", "src-1", "https://example.org", "Ex", 1, 2),
        make_source_completed("req-1", "src-1", "completed", snippet="abc"),
        make_synthesis_progress("req-1", 50, "Step", findings=findings),
        make_gatekeeper_validation("req-1", "passed", notes="OK"),
        make_research_completed("req-1", "Final", findings, citations),
        make_research_failed("req-1", "Boom"),
        make_research_stopped("req-1", reason="User stopped"),
        make_research_resumed("req-1", resumed_state="research_running"),
    ]

    assert {ev["type"] for ev in events} == FRONTEND_VALID_EVENT_TYPES
    for ev in events:
        assert "requestId" in ev["payload"]
        assert ev["payload"]["timestamp"].endswith("Z")

    completed = events[7]
    assert "finalAnswer" in completed["payload"]
    assert "sourceIds" in completed["payload"]["findings"][0]

    err = make_error("UNSUPPORTED_OPERATION", "Deferred", request_id="req-1", command="resume_research")
    assert err["type"] == "error"
    assert err["payload"]["code"] == "UNSUPPORTED_OPERATION"
    assert err["payload"]["requestId"] == "req-1"
