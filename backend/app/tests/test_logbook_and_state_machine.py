"""Tests for settings defaults, WorkflowLogbook, and HITL state machines."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.adapters.research_engine import MockResearchEngineAdapter
from app.agents.gatekeeper.agent import GatekeeperAgent
from app.config import Settings
from app.models.jobs import JobRecord
from app.orchestration.coordinator import ResearchCoordinator
from app.orchestration.lifecycle import (
    AgentStateMachine,
    InvalidTransitionError,
    JobWorkflowStateMachine,
)
from app.orchestration.logbook import WorkflowLogbook
from app.storage.session_store import SessionStore


def test_settings_defaults_for_v1_hitl() -> None:
    cfg = Settings(_env_file=None)
    assert cfg.dice_synthesis_enabled is False
    assert cfg.ollama_timeout_seconds == 300.0
    assert cfg.ollama_think is False
    assert cfg.dice_logbook_path == "logs/workflow_logbook.jsonl"


def test_workflow_logbook_persists_and_redacts_secrets(tmp_path: Path) -> None:
    log_path = tmp_path / "logs" / "workflow_logbook.jsonl"
    logbook = WorkflowLogbook(log_path)

    logbook.record(
        request_id="req-1",
        event="job_transition",
        from_state="discovering",
        to_state="awaiting_review",
        duration_ms=12.345,
        valid=True,
        detail="Authorization: Bearer supersecret_token_12345 tvly-secretkey999",
    )
    logbook.record(
        request_id="req-2",
        event="job_summary",
        to_state="completed",
        valid=True,
    )

    assert log_path.exists()
    recent = logbook.read_recent(limit=10)
    assert len(recent) == 2
    req1_entries = logbook.read_for_request("req-1")
    assert len(req1_entries) == 1
    assert "supersecret_token_12345" not in (req1_entries[0]["detail"] or "")
    assert "tvly-secretkey999" not in (req1_entries[0]["detail"] or "")
    assert "[REDACTED]" in (req1_entries[0]["detail"] or "")


def test_job_workflow_state_machine_tracks_valid_and_invalid_transitions(tmp_path: Path) -> None:
    logbook = WorkflowLogbook(tmp_path / "logbook.jsonl")
    sm = JobWorkflowStateMachine(request_id="req-job", initial_state="discovering", logbook=logbook)

    assert sm.transition("awaiting_review", reason="Discovered 2 sources").valid is True
    assert sm.transition("reviewing", reason="Reviewing src-1").valid is True
    assert sm.transition("reviewing", reason="Reviewing src-2").valid is True
    assert sm.transition("completed", reason="passed").valid is True
    assert sm.anomaly_count == 0

    # Terminal -> active is rejected, recorded as an anomaly, and mutates nothing
    with pytest.raises(InvalidTransitionError):
        sm.transition("discovering", reason="Unexpected")
    assert sm.state == "completed"
    assert sm.anomaly_count == 1
    assert sm.summary()["transition_count"] == 4


def test_agent_state_machine_monitors_order_and_transitions(tmp_path: Path) -> None:
    logbook = WorkflowLogbook(tmp_path / "agent_logbook.jsonl")
    sm = AgentStateMachine(request_id="req-agent", logbook=logbook)

    assert sm.transition("scout_swarm", "running").valid is True
    assert sm.transition("scout_swarm", "completed").valid is True
    assert sm.transition("gatekeeper", "running").valid is True
    assert sm.transition("gatekeeper", "completed").valid is True
    assert sm.anomaly_count == 0


async def test_coordinator_records_hitl_lifecycle_in_logbook(tmp_path: Path) -> None:
    logbook = WorkflowLogbook(tmp_path / "coord_logbook.jsonl")
    store = SessionStore(tmp_path / "sessions")
    cfg = Settings(_env_file=None, dice_sessions_dir=str(tmp_path / "sessions"))

    events = []

    async def broadcast(ev):
        events.append(ev)

    coordinator = ResearchCoordinator(
        settings=cfg,
        research_engine=MockResearchEngineAdapter(),
        gatekeeper_agent=GatekeeperAgent(cfg, None),
        broadcast=broadcast,
        session_store=store,
        logbook=logbook,
    )
    job = JobRecord(request_id="req-lb-1", query="Tauri IPC")

    task = asyncio.create_task(coordinator.run(job))
    while job.state != "reviewing":
        await asyncio.sleep(0.01)

    await coordinator.handle_next_source(job)
    await coordinator.handle_next_source(job)
    await task

    assert job.state == "completed"
    entries = logbook.read_for_request("req-lb-1")
    assert any(e["event"] == "job_started" for e in entries)
    assert any(e["event"] == "job_summary" and e["valid"] is True for e in entries)
