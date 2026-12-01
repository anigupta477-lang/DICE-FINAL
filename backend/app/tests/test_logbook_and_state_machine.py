"""Tests for Ollama timeout/think defaults, WorkflowLogbook, and implicit state machines."""

from __future__ import annotations

from pathlib import Path

from app.adapters.research_engine import MockResearchEngineAdapter
from app.agents.gatekeeper.agent import GatekeeperAgent
from app.agents.synthesis.agent import SynthesisAgent
from app.config import Settings
from app.models.jobs import JobRecord
from app.models.research import CitationItem, FindingItem, GatekeeperResult, SynthesisResult
from app.orchestration.coordinator import ResearchCoordinator
from app.orchestration.lifecycle import AgentStateMachine, JobWorkflowStateMachine
from app.orchestration.logbook import WorkflowLogbook


def test_settings_ollama_timeout_and_think_defaults() -> None:
    cfg = Settings(_env_file=None)
    assert cfg.ollama_timeout_seconds == 300.0
    assert cfg.ollama_think is False
    assert cfg.dice_logbook_path == "logs/workflow_logbook.jsonl"


def test_workflow_logbook_persists_and_redacts_secrets(tmp_path: Path) -> None:
    log_path = tmp_path / "logs" / "workflow_logbook.jsonl"
    logbook = WorkflowLogbook(log_path)

    logbook.record(
        request_id="req-1",
        event="job_transition",
        from_state="request_submitted",
        to_state="research_running",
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
    sm = JobWorkflowStateMachine(request_id="req-job", logbook=logbook)

    assert sm.transition("research_running", reason="Discovering").valid is True
    assert sm.transition("source_processing", reason="Reading src-1").valid is True
    assert sm.transition("synthesis_running", reason="Synthesizing").valid is True
    assert sm.transition("validation_running", reason="Validating").valid is True
    assert sm.transition("completed", reason="passed").valid is True
    assert sm.anomaly_count == 0

    # Terminal -> active is invalid and recorded as an anomaly without crashing
    invalid_rec = sm.transition("research_running", reason="Unexpected")
    assert invalid_rec.valid is False
    assert sm.anomaly_count == 1
    assert sm.summary()["transition_count"] == 6


def test_agent_state_machine_monitors_order_and_transitions(tmp_path: Path) -> None:
    logbook = WorkflowLogbook(tmp_path / "agent_logbook.jsonl")
    sm = AgentStateMachine(request_id="req-agent", logbook=logbook)

    assert sm.transition("scout_swarm", "running").valid is True
    assert sm.transition("scout_swarm", "completed").valid is True
    assert sm.transition("synthesis", "running").valid is True
    assert sm.transition("synthesis", "completed").valid is True
    assert sm.transition("gatekeeper", "running").valid is True
    assert sm.transition("gatekeeper", "completed").valid is True
    assert sm.anomaly_count == 0

    # Re-running an earlier stage after gatekeeper is flagged as out-of-order
    out_of_order = AgentStateMachine(request_id="req-order")
    assert out_of_order.transition("synthesis", "running").valid is True
    assert out_of_order.transition("scout_swarm", "running").valid is False
    assert out_of_order.anomaly_count == 1


async def test_coordinator_records_state_machines_in_logbook(tmp_path: Path) -> None:
    logbook = WorkflowLogbook(tmp_path / "coord_logbook.jsonl")

    class _StubSynthesis(SynthesisAgent):
        def __init__(self) -> None:
            pass

        async def synthesize(self, *, query, engine_result, cancel_event=None, on_progress=None):
            if on_progress is not None:
                await on_progress(100, "Done", [])
            return SynthesisResult(
                final_answer="Grounded answer.",
                findings=[
                    FindingItem(
                        id="f-1",
                        title="Finding",
                        summary="Summary",
                        sourceIds=["src-1"],
                    )
                ],
                citations=[
                    CitationItem(
                        id="c-1",
                        title="Source 1",
                        url="https://docs.example.org/overview",
                    )
                ],
            )

    class _StubGatekeeper(GatekeeperAgent):
        def __init__(self) -> None:
            pass

        async def validate(self, *, query, engine_result, synthesis, cancel_event=None):
            return GatekeeperResult(status="passed", confidence=0.95, issues=[], notes="Verified")

    events: list[dict] = []

    async def broadcast(ev: dict) -> None:
        events.append(ev)

    coordinator = ResearchCoordinator(
        settings=Settings(_env_file=None, ollama_model="qwen3:8b"),
        research_engine=MockResearchEngineAdapter(step_delay_seconds=0.0),
        synthesis_agent=_StubSynthesis(),
        gatekeeper_agent=_StubGatekeeper(),
        broadcast=broadcast,
        logbook=logbook,
    )

    job = JobRecord(request_id="req-coord-sm", query="Test logbook")
    await coordinator.run(job)

    assert job.state == "completed"
    entries = logbook.read_for_request("req-coord-sm")
    event_names = [e["event"] for e in entries]
    assert "job_started" in event_names
    assert "job_transition" in event_names
    assert "agent_transition" in event_names
    assert "job_summary" in event_names
    summary_entry = [e for e in entries if e["event"] == "job_summary"][-1]
    assert summary_entry["valid"] is True
    assert summary_entry["to_state"] == "completed"
