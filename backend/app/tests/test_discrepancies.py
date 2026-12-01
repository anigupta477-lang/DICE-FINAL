"""Focused tests for backend discrepancies D04-D06, D08-D11, D14, D20, D21."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.adapters.research_engine import OpenedSourceResult, SourceOpenError
from app.config import Settings
from app.main import create_app
from app.models.research import DiscoveredSource
from app.orchestration.lifecycle import AgentStateMachine, InvalidTransitionError


class _StubBrowser:
    def __init__(self, *, fail_urls: set[str] | None = None) -> None:
        self.fail_urls = fail_urls or set()
        self.opened_urls: list[str] = []
        self.closed = False

    async def open_source(
        self, url: str, *, cancel_event: asyncio.Event | None = None
    ) -> OpenedSourceResult:
        self.opened_urls.append(url)
        if url in self.fail_urls:
            raise SourceOpenError(f"403 blocked on {url}")
        return OpenedSourceResult(requested_url=url, final_url=url, title=f"Title for {url}")

    async def close(self) -> None:
        self.closed = True


class _StubEngine:
    def __init__(self, browser: _StubBrowser) -> None:
        self.browser = browser

    async def discover_sources(
        self, query: str, *, max_sources: int = 5, cancel_event: asyncio.Event | None = None
    ) -> list[DiscoveredSource]:
        return [
            DiscoveredSource(id="src-1", url="https://a.example.org/1", title="A1", domain="a.example.org"),
            DiscoveredSource(id="src-2", url="https://b.example.org/2", title="B2", domain="b.example.org"),
        ][:max_sources]

    async def open_browser_session(self) -> _StubBrowser:
        return self.browser


def _recv_until(ws: Any, target_type: str, max_msgs: int = 25) -> list[dict[str, Any]]:
    msgs: list[dict[str, Any]] = []
    for _ in range(max_msgs):
        msg = ws.receive_json()
        msgs.append(msg)
        if msg["type"] == target_type:
            return msgs
    raise AssertionError(f"Did not receive '{target_type}' within {max_msgs} messages: {msgs}")


def test_agent_sm_enforces_prerequisites_and_synthesis_disabled_d08_d09() -> None:
    sm_no_synth = AgentStateMachine(
        request_id="req-d08-d09",
        synthesis_enabled=False,
        enforce_prerequisites=True,
    )
    # D09: synthesis is rejected when synthesis_enabled=False
    with pytest.raises(InvalidTransitionError):
        sm_no_synth.transition("synthesis", "running")

    # D08: gatekeeper cannot run before scout_swarm completes
    with pytest.raises(InvalidTransitionError):
        sm_no_synth.transition("gatekeeper", "running")

    sm_no_synth.transition("scout_swarm", "running")
    with pytest.raises(InvalidTransitionError):
        sm_no_synth.transition("gatekeeper", "running")
    sm_no_synth.transition("scout_swarm", "completed")
    sm_no_synth.transition("gatekeeper", "running")
    sm_no_synth.transition("gatekeeper", "completed")

    # With synthesis_enabled=True, gatekeeper requires synthesis completed
    sm_with_synth = AgentStateMachine(
        request_id="req-d08-synth",
        synthesis_enabled=True,
        enforce_prerequisites=True,
    )
    sm_with_synth.transition("scout_swarm", "running")
    sm_with_synth.transition("scout_swarm", "completed")
    with pytest.raises(InvalidTransitionError):
        sm_with_synth.transition("gatekeeper", "running")
    sm_with_synth.transition("synthesis", "running")
    sm_with_synth.transition("synthesis", "completed")
    sm_with_synth.transition("gatekeeper", "running")


def test_ws_d04_d06_d10_d11_d14_d20_d21(tmp_path: Path) -> None:
    cfg = Settings(
        _env_file=None,
        dice_sessions_dir=str(tmp_path / "sessions"),
        dice_logbook_path=str(tmp_path / "logs" / "logbook.jsonl"),
        dice_synthesis_enabled=False,
    )
    browser = _StubBrowser(fail_urls={"https://a.example.org/1"})
    engine = _StubEngine(browser)
    app = create_app(settings=cfg, research_engine=engine)  # type: ignore[arg-type]

    with TestClient(app) as client:
        with client.websocket_connect("/ws/research") as ws:
            ws.send_json({"type": "submit_research", "payload": {"requestId": "req-1", "query": "Test"}})
            msgs = _recv_until(ws, "source.active_changed")

            # D20: envelopes carry eventVersion=1 and strictly increasing seq
            seqs = [m["seq"] for m in msgs]
            assert all(m["eventVersion"] == 1 for m in msgs)
            assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)

            # D11: failed source never emits status="reviewing" before failing
            active_changes = [m for m in msgs if m["type"] == "source.active_changed"]
            assert active_changes[-1]["payload"]["status"] == "failed"
            assert not any(
                m["payload"]["sourceId"] == "src-1" and m["payload"]["status"] == "reviewing"
                for m in active_changes
            )

            # D06: stale sourceId on skip_source is rejected with SOURCE_MISMATCH
            ws.send_json(
                {"type": "skip_source", "payload": {"requestId": "req-1", "sourceId": "src-999"}}
            )
            mismatch_err = ws.receive_json()
            assert mismatch_err["type"] == "error"
            assert mismatch_err["payload"]["code"] == "SOURCE_MISMATCH"

            # D10: skipping a failed source does NOT emit source.skipped or overwrite failed status
            ws.send_json(
                {"type": "skip_source", "payload": {"requestId": "req-1", "sourceId": "src-1"}}
            )
            adv_msgs = _recv_until(ws, "source.active_changed")
            assert not any(m["type"] == "source.skipped" for m in adv_msgs)
            assert adv_msgs[-1]["payload"]["sourceId"] == "src-2"
            assert adv_msgs[-1]["payload"]["status"] == "reviewing"

            # Complete src-2 -> D14 running gatekeeper.validation, D04 slot released before/at completed
            ws.send_json(
                {"type": "next_source", "payload": {"requestId": "req-1", "sourceId": "src-2"}}
            )
            done_msgs = _recv_until(ws, "research.completed")
            val_msgs = [m for m in done_msgs if m["type"] == "gatekeeper.validation"]
            assert any(m["payload"]["status"] == "running" for m in val_msgs)

            # D04: immediately submit a new job on receipt of research.completed without JOB_ALREADY_ACTIVE
            ws.send_json(
                {"type": "submit_research", "payload": {"requestId": "req-2", "query": "Follow-up"}}
            )
            follow_msgs = _recv_until(ws, "source.active_changed")
            assert any(m["type"] == "research.submitted" and m["payload"]["requestId"] == "req-2" for m in follow_msgs)

            # D21: duplicate submit of persisted terminal requestId even after clearing in-memory history
            jm = app.state.job_manager
            jm._terminal_history.clear()
            ws.send_json({"type": "submit_research", "payload": {"requestId": "req-1", "query": "Test"}})
            replay = _recv_until(ws, "research.state")[-1]["payload"]
            assert replay["requestId"] == "req-1"
            assert replay["state"] == "completed"
            src1 = next(s for s in replay["sources"] if s["id"] == "src-1")
            assert src1["status"] == "failed"  # D10 preserved
