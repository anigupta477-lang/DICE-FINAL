"""Table-driven tests for validated job/agent state machines and coordinator rejection handling."""

from __future__ import annotations

import asyncio
import itertools
from pathlib import Path
from typing import Any

import pytest

from app.adapters.research_engine import CapturedSelectionResult, EngineCancelledError, OpenedSourceResult
from app.agents.gatekeeper.agent import GatekeeperAgent
from app.config import Settings
from app.models.jobs import JobRecord
from app.models.research import DiscoveredSource, SourceItem
from app.orchestration.coordinator import ResearchCoordinator
from app.orchestration.job_manager import JobManager
from app.orchestration.lifecycle import (
    ALLOWED_AGENT_TRANSITIONS,
    ALLOWED_JOB_TRANSITIONS,
    PIPELINE_AGENT_ORDER,
    TERMINAL_STATES,
    AgentStateMachine,
    InvalidTransitionError,
    JobWorkflowStateMachine,
)
from app.storage.session_store import SessionStore

JOB_STATES = list(ALLOWED_JOB_TRANSITIONS)
AGENT_STATUSES = list(ALLOWED_AGENT_TRANSITIONS)

JOB_EDGES = list(itertools.product(JOB_STATES, JOB_STATES))
AGENT_EDGES = list(itertools.product(AGENT_STATUSES, AGENT_STATUSES))


def _job_snapshot(sm: JobWorkflowStateMachine) -> tuple[Any, ...]:
    return (sm.state, list(sm.history), sm._state_entered_at)


@pytest.mark.parametrize(("src", "dst"), JOB_EDGES)
def test_job_graph_every_edge(src: str, dst: str) -> None:
    sm = JobWorkflowStateMachine(request_id="r", initial_state=src)  # type: ignore[arg-type]
    before = _job_snapshot(sm)
    if dst in ALLOWED_JOB_TRANSITIONS[src]:  # type: ignore[index]
        rec = sm.transition(dst)  # type: ignore[arg-type]
        assert rec.valid is True
        assert sm.state == dst
        assert len(sm.history) == 1
    else:
        with pytest.raises(InvalidTransitionError):
            sm.transition(dst)  # type: ignore[arg-type]
        assert _job_snapshot(sm) == before
        assert sm.anomaly_count == 1


def test_job_terminal_states_are_immutable() -> None:
    for term in TERMINAL_STATES:
        assert ALLOWED_JOB_TRANSITIONS[term] == frozenset()


def test_duplicate_terminal_rejected_without_mutation() -> None:
    sm = JobWorkflowStateMachine(request_id="r", initial_state="discovering")
    sm.transition("cancelled")
    before = _job_snapshot(sm)
    with pytest.raises(InvalidTransitionError):
        sm.transition("cancelled")
    with pytest.raises(InvalidTransitionError):
        sm.transition("failed")
    assert _job_snapshot(sm) == before


@pytest.mark.parametrize(("src", "dst"), AGENT_EDGES)
def test_agent_graph_every_edge(src: str, dst: str) -> None:
    sm = AgentStateMachine(request_id="r")
    sm.states["synthesis"] = src  # type: ignore[assignment]
    before = (dict(sm.states), list(sm.history), dict(sm._entered_at), sm._highest_stage_seen)
    if dst in ALLOWED_AGENT_TRANSITIONS[src]:  # type: ignore[index]
        assert sm.transition("synthesis", dst).valid is True  # type: ignore[arg-type]
        assert sm.states["synthesis"] == dst
    else:
        with pytest.raises(InvalidTransitionError):
            sm.transition("synthesis", dst)  # type: ignore[arg-type]
        assert (
            dict(sm.states),
            list(sm.history),
            dict(sm._entered_at),
            sm._highest_stage_seen,
        ) == before


def test_agent_order_violation_rejected_without_mutation() -> None:
    sm = AgentStateMachine(request_id="r")
    sm.transition("gatekeeper", "running")
    before = (dict(sm.states), list(sm.history), sm._highest_stage_seen)
    with pytest.raises(InvalidTransitionError):
        sm.transition("scout_swarm", "running")
    assert (dict(sm.states), list(sm.history), sm._highest_stage_seen) == before
    assert sm._highest_stage_seen == PIPELINE_AGENT_ORDER["gatekeeper"]
    assert sm.anomaly_count == 1


def test_agent_terminal_immutable() -> None:
    sm = AgentStateMachine(request_id="r")
    sm.transition("scout_swarm", "running")
    sm.transition("scout_swarm", "completed")
    with pytest.raises(InvalidTransitionError):
        sm.transition("scout_swarm", "running")
    assert sm.states["scout_swarm"] == "completed"
    assert len(sm.history) == 2


# ---------------------------------------------------------------- coordinator


class _Browser:
    def __init__(self, engine: _Engine) -> None:
        self.engine = engine
        self.closed = 0

    async def open_source(self, url: str, *, cancel_event: asyncio.Event | None = None):
        self.engine.open_calls += 1
        if self.engine.on_open is not None:
            await self.engine.on_open(cancel_event)
        return OpenedSourceResult(requested_url=url, final_url=url, title="T", status_code=200)

    async def capture_selection(self):
        raise AssertionError

    async def close(self) -> None:
        self.closed += 1


class _Engine:
    def __init__(self) -> None:
        self.open_calls = 0
        self.on_discover = None
        self.on_browser = None
        self.on_open = None
        self.browser = _Browser(self)

    async def discover_sources(self, query: str, **kwargs: Any):
        if self.on_discover is not None:
            await self.on_discover(kwargs.get("cancel_event"))
        return [
            DiscoveredSource(id=f"s{i}", url=f"https://e{i}.org", title=f"S{i}", domain=f"e{i}.org")
            for i in (1, 2)
        ]

    async def open_browser_session(self):
        if self.on_browser is not None:
            await self.on_browser()
        return self.browser


def _make(tmp_path: Path, engine: _Engine):
    cfg = Settings(_env_file=None, dice_sessions_dir=str(tmp_path / "s"))
    events: list[dict[str, Any]] = []

    async def broadcast(ev: dict[str, Any]) -> None:
        events.append(ev)

    coord = ResearchCoordinator(
        settings=cfg,
        research_engine=engine,  # type: ignore[arg-type]
        gatekeeper_agent=GatekeeperAgent(cfg, None),
        broadcast=broadcast,
        session_store=SessionStore(tmp_path / "s"),
    )
    return coord, events


def _terminals(events: list[dict[str, Any]]) -> list[str]:
    return [
        e["type"]
        for e in events
        if e["type"] in ("research.completed", "research.failed", "research.cancelled")
    ]


async def _finishes(task: asyncio.Task[None], timeout: float = 1.0) -> None:
    """Assert task ends by itself (wait_for would cancel it and mask a lost stop)."""
    done, _ = await asyncio.wait({task}, timeout=timeout)
    if not done:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        raise AssertionError("run() did not finish on its own: stop was lost")
    task.result()


async def _wait_state(job: JobRecord, state: str) -> None:
    for _ in range(500):
        if job.state == state:
            return
        await asyncio.sleep(0.005)
    raise AssertionError(f"job never reached {state}, at {job.state}")


async def test_transition_rejection_returns_false_and_keeps_job_state(tmp_path: Path) -> None:
    coord, _ = _make(tmp_path, _Engine())
    job = JobRecord(request_id="r", query="q", state="cancelled")
    stamp = job.updated_at
    sm = JobWorkflowStateMachine(request_id="r", initial_state="cancelled")
    assert coord._transition_job(job, sm, "completed") is False
    assert job.state == "cancelled"
    assert job.updated_at == stamp
    assert sm.history == []
    # no state machine registered: graph is still enforced
    assert coord._transition_job(job, None, "reviewing") is False
    assert job.state == "cancelled"


async def test_run_on_terminal_job_does_not_crash_or_reactivate(tmp_path: Path) -> None:
    coord, events = _make(tmp_path, _Engine())
    job = JobRecord(request_id="r", query="q", state="completed")
    await asyncio.wait_for(coord.run(job), 5)
    assert job.state == "completed"
    assert job.done_event.is_set()
    assert _terminals(events) == []


async def test_duplicate_terminal_events_emit_once(tmp_path: Path) -> None:
    coord, events = _make(tmp_path, _Engine())
    job = JobRecord(request_id="r", query="q", state="reviewing")
    await coord._handle_cancelled(job)
    await coord._handle_cancelled(job)
    await coord._handle_failure(job, "boom")
    assert job.state == "cancelled"
    assert job.error is None
    assert _terminals(events) == ["research.cancelled"]


async def test_cancel_during_discovery(tmp_path: Path) -> None:
    engine = _Engine()

    async def discover(cancel_event):
        await cancel_event.wait()
        raise EngineCancelledError("x")

    engine.on_discover = discover
    coord, events = _make(tmp_path, engine)
    job = JobRecord(request_id="r", query="q")
    task = asyncio.create_task(coord.run(job))
    await asyncio.sleep(0.02)
    await coord.handle_stop_research(job)
    await asyncio.wait_for(task, 5)
    assert job.state == "cancelled"
    assert _terminals(events) == ["research.cancelled"]


async def test_cancel_during_browser_open(tmp_path: Path) -> None:
    engine = _Engine()
    gate = asyncio.Event()

    async def browser():
        await gate.wait()

    engine.on_browser = browser
    coord, events = _make(tmp_path, engine)
    job = JobRecord(request_id="r", query="q")
    task = asyncio.create_task(coord.run(job))
    await _wait_state(job, "awaiting_review")
    await coord.handle_stop_research(job)
    assert job.state == "cancelled"
    gate.set()
    await asyncio.wait_for(task, 5)
    assert job.state == "cancelled"
    assert engine.open_calls == 0
    assert _terminals(events) == ["research.cancelled"]


async def test_stop_during_source_open_is_not_lost(tmp_path: Path) -> None:
    """Stop lands while open_source is in flight and the adapter does not raise."""
    engine = _Engine()
    entered = asyncio.Event()
    gate = asyncio.Event()

    async def on_open(cancel_event):
        entered.set()
        await gate.wait()  # adapter finished its cancel checks already; returns normally

    engine.on_open = on_open
    coord, events = _make(tmp_path, engine)
    job = JobRecord(request_id="r", query="q")
    task = asyncio.create_task(coord.run(job))
    await asyncio.wait_for(entered.wait(), 5)
    await coord.handle_stop_research(job)  # lock held by run -> cooperative only
    gate.set()
    await _finishes(task)
    assert job.state == "cancelled"
    assert _terminals(events) == ["research.cancelled"]


async def test_stop_twice_and_after_terminal(tmp_path: Path) -> None:
    coord, events = _make(tmp_path, _Engine())
    job = JobRecord(request_id="r", query="q")
    task = asyncio.create_task(coord.run(job))
    await _wait_state(job, "reviewing")
    await asyncio.sleep(0.01)
    await coord.handle_stop_research(job)
    await coord.handle_stop_research(job)
    await asyncio.wait_for(task, 5)
    await coord.handle_stop_research(job)
    assert job.state == "cancelled"
    assert _terminals(events) == ["research.cancelled"]


async def test_commands_after_cancel_rejected_with_invalid_state(tmp_path: Path) -> None:
    coord, events = _make(tmp_path, _Engine())
    job = JobRecord(request_id="r", query="q")
    task = asyncio.create_task(coord.run(job))
    await _wait_state(job, "reviewing")
    await asyncio.sleep(0.01)
    await coord.handle_stop_research(job)
    await asyncio.wait_for(task, 5)
    for call in (coord.handle_next_source, coord.handle_skip_source):
        err = await call(job)
        assert err is not None and err["payload"]["code"] == "INVALID_STATE"
    assert job.state == "cancelled"
    assert _terminals(events) == ["research.cancelled"]


async def test_next_source_to_completion_then_extra_next_is_rejected(tmp_path: Path) -> None:
    coord, events = _make(tmp_path, _Engine())
    job = JobRecord(request_id="r", query="q")
    task = asyncio.create_task(coord.run(job))
    await _wait_state(job, "reviewing")
    await asyncio.sleep(0.01)
    assert await coord.handle_next_source(job) is None
    assert await coord.handle_next_source(job) is None
    await asyncio.wait_for(task, 5)
    assert job.state == "completed"
    err = await coord.handle_next_source(job)
    assert err is not None
    assert _terminals(events) == ["research.completed"]


async def test_advance_on_terminal_job_is_ignored(tmp_path: Path) -> None:
    coord, events = _make(tmp_path, _Engine())
    job = JobRecord(request_id="r", query="q", state="cancelled")
    await coord._advance_or_complete(job)
    assert job.state == "cancelled"
    assert _terminals(events) == []


# ---------------------------------------------------------------- job manager


async def test_job_manager_duplicate_request_ids_and_double_stop(tmp_path: Path) -> None:
    engine = _Engine()
    coord, _events = _make(tmp_path, engine)
    mgr = JobManager(session_store=coord.session_store)
    mgr.set_coordinator(coord)
    coord.broadcast = mgr.broadcast

    assert (await mgr.submit_job(request_id="a", query="q"))[0] == "accepted"
    assert (await mgr.submit_job(request_id="a", query="q"))[0] == "duplicate_active"
    status, err = await mgr.submit_job(request_id="b", query="q")
    assert status == "rejected_busy" and err is not None

    job = mgr._active_job
    assert job is not None
    await _wait_state(job, "reviewing")
    await asyncio.sleep(0.01)
    results = await asyncio.gather(mgr.stop_job("a"), mgr.stop_job("a"))
    assert results[0] is True
    assert job.task is not None
    await asyncio.wait_for(job.task, 5)
    assert job.state == "cancelled"
    assert mgr.active_job_id is None
    assert await mgr.stop_job("a") is False
    assert (await mgr.submit_job(request_id="a", query="q"))[0] == "duplicate_terminal"
    assert (await mgr.submit_job(request_id="c", query="q"))[0] == "accepted"
    await mgr.shutdown()


async def test_stop_during_next_source_open_is_not_lost(tmp_path: Path) -> None:
    engine = _Engine()
    entered = asyncio.Event()
    gate = asyncio.Event()

    async def on_open(cancel_event):
        if engine.open_calls == 2:
            entered.set()
            await gate.wait()

    engine.on_open = on_open
    coord, events = _make(tmp_path, engine)
    job = JobRecord(request_id="r", query="q")
    task = asyncio.create_task(coord.run(job))
    await _wait_state(job, "reviewing")
    await asyncio.sleep(0.01)
    nxt = asyncio.create_task(coord.handle_next_source(job))
    await asyncio.wait_for(entered.wait(), 5)
    await coord.handle_stop_research(job)
    gate.set()
    await nxt
    await _finishes(task)
    assert job.state == "cancelled"
    assert _terminals(events) == ["research.cancelled"]


async def test_emit_agent_rejects_invalid_transitions_and_order_regressions(tmp_path: Path) -> None:
    coord, events = _make(tmp_path, _Engine())
    job = JobRecord(request_id="r-agent", query="q")

    # Without registered AgentStateMachine (fallback validation)
    assert await coord._emit_agent(job, "scout_swarm", "completed") is False
    assert job.agent_statuses == {}
    assert events == []

    assert await coord._emit_agent(job, "scout_swarm", "running") is True
    assert await coord._emit_agent(job, "scout_swarm", "completed") is True
    events.clear()

    # Terminal -> running rejected
    assert await coord._emit_agent(job, "scout_swarm", "running") is False
    assert job.agent_statuses["scout_swarm"]["payload"]["status"] == "completed"
    assert events == []

    # With registered AgentStateMachine: stage-order regression rejected
    sm = AgentStateMachine(request_id="r-order")
    job2 = JobRecord(request_id="r-order", query="q")
    coord._agent_sms[job2.request_id] = sm
    assert await coord._emit_agent(job2, "gatekeeper", "running") is True
    events.clear()
    assert await coord._emit_agent(job2, "scout_swarm", "running") is False
    assert sm.states["scout_swarm"] == "idle"
    assert sm.anomaly_count == 1
    assert "scout_swarm" not in job2.agent_statuses
    assert events == []


async def test_coordinator_run_tracks_agent_sm_and_cleans_up(tmp_path: Path) -> None:
    coord, events = _make(tmp_path, _Engine())
    job = JobRecord(request_id="r-happy", query="q")
    task = asyncio.create_task(coord.run(job))
    await _wait_state(job, "reviewing")
    assert "r-happy" in coord._agent_sms
    assert coord._agent_sms["r-happy"].states["scout_swarm"] == "completed"

    assert await coord.handle_next_source(job) is None
    assert await coord.handle_next_source(job) is None
    await asyncio.wait_for(task, 5)
    assert job.state == "completed"
    assert "r-happy" not in coord._agent_sms

    agent_events = [
        (e["payload"]["agentId"], e["payload"]["status"])
        for e in events
        if e["type"] == "agent.status"
    ]
    assert ("scout_swarm", "running") in agent_events
    assert ("scout_swarm", "completed") in agent_events
    assert ("gatekeeper", "running") in agent_events
    assert ("gatekeeper", "completed") in agent_events


async def test_post_discovery_browser_failure_does_not_error_completed_scout(tmp_path: Path) -> None:
    engine = _Engine()

    async def fail_browser():
        raise RuntimeError("browser launch failed")

    engine.open_browser_session = fail_browser  # type: ignore[method-assign]
    coord, events = _make(tmp_path, engine)
    job = JobRecord(request_id="r-browser-fail", query="q")
    await asyncio.wait_for(coord.run(job), 5)

    assert job.state == "failed"
    assert "r-browser-fail" not in coord._agent_sms
    scout_statuses = [
        e["payload"]["status"]
        for e in events
        if e["type"] == "agent.status" and e["payload"]["agentId"] == "scout_swarm"
    ]
    assert scout_statuses == ["running", "completed"]


async def test_synthesis_enabled_does_not_reject_gatekeeper_in_v1_coordinator(tmp_path: Path) -> None:
    cfg = Settings(
        _env_file=None,
        dice_sessions_dir=str(tmp_path / "s"),
        dice_synthesis_enabled=True,
        dice_browser_mode="local",
    )
    events: list[dict[str, Any]] = []

    async def broadcast(ev: dict[str, Any]) -> None:
        events.append(ev)

    coord = ResearchCoordinator(
        settings=cfg,
        research_engine=_Engine(),  # type: ignore[arg-type]
        gatekeeper_agent=GatekeeperAgent(cfg, None),
        broadcast=broadcast,
        session_store=SessionStore(tmp_path / "s"),
    )
    job = JobRecord(request_id="r-synth-on", query="q")
    task = asyncio.create_task(coord.run(job))
    await _wait_state(job, "reviewing")

    assert await coord.handle_next_source(job) is None
    assert await coord.handle_next_source(job) is None
    await asyncio.wait_for(task, 5)

    assert job.state == "completed"
    assert _terminals(events) == ["research.completed"]
    gatekeeper_statuses = [
        e["payload"]["status"]
        for e in events
        if e["type"] == "agent.status" and e["payload"]["agentId"] == "gatekeeper"
    ]
    assert gatekeeper_statuses == ["running", "completed"]


async def test_recovered_awaiting_review_job_advances_on_next_and_skip_source(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "s")
    for cmd_name in ("next_source", "skip_source"):
        req_id = f"r-rec-await-{cmd_name}"
        saved = JobRecord(
            request_id=req_id,
            query="q",
            user_id="local",
            state="awaiting_review",
            active_source_id=None,
            sources=[
                SourceItem(id="s1", url="https://e1.org", title="S1", domain="e1.org", order=1, status="queued"),
                SourceItem(id="s2", url="https://e2.org", title="S2", domain="e2.org", order=2, status="queued"),
            ],
        )
        store.save_job(saved, user_id="local")

        cfg = Settings(_env_file=None, dice_sessions_dir=str(tmp_path / "s"), dice_browser_mode="local")
        events: list[dict[str, Any]] = []

        async def broadcast(ev: dict[str, Any], _events: list[dict[str, Any]] = events) -> None:
            _events.append(ev)

        coord = ResearchCoordinator(
            settings=cfg,
            research_engine=_Engine(),  # type: ignore[arg-type]
            gatekeeper_agent=GatekeeperAgent(cfg, None),
            broadcast=broadcast,
            session_store=store,
        )
        jm = JobManager(session_store=store)
        jm.set_coordinator(coord)
        recovered = await jm.recover_active_jobs()
        assert len(recovered) == 1
        job = recovered[0]

        # save_highlight still requires an active reviewing source
        hl_err = await jm.save_highlight(req_id)
        assert hl_err is not None and hl_err["payload"]["code"] == "INVALID_STATE"

        # next_source / skip_source advances recovered awaiting_review into source 0
        if cmd_name == "next_source":
            err = await jm.next_source(req_id)
        else:
            err = await jm.skip_source(req_id)
        assert err is None
        assert job.state == "reviewing"
        assert job.active_source_id == "s1"
        assert job.sources[0].status == "reviewing"
        assert job.browser_session is not None

        # Finish remaining sources to completion
        assert await jm.next_source(req_id) is None
        assert job.active_source_id == "s2"
        assert await jm.next_source(req_id) is None
        assert job.state == "completed"


async def test_recovered_reviewing_job_local_browser_mode_recreates_session(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "s")
    saved = JobRecord(
        request_id="r-rec-local",
        query="q",
        user_id="local",
        state="reviewing",
        active_source_id="s1",
        sources=[
            SourceItem(id="s1", url="https://e1.org", title="S1", domain="e1.org", order=1, status="reviewing"),
            SourceItem(id="s2", url="https://e2.org", title="S2", domain="e2.org", order=2, status="queued"),
        ],
    )
    store.save_job(saved, user_id="local")

    class _HighlightBrowser(_Browser):
        async def capture_selection(self):
            return CapturedSelectionResult(passage="Captured verbatim passage.")

    class _HighlightEngine(_Engine):
        def __init__(self) -> None:
            super().__init__()
            self.browser = _HighlightBrowser(self)

    cfg = Settings(_env_file=None, dice_sessions_dir=str(tmp_path / "s"), dice_browser_mode="local")
    events: list[dict[str, Any]] = []

    async def broadcast(ev: dict[str, Any]) -> None:
        events.append(ev)

    coord = ResearchCoordinator(
        settings=cfg,
        research_engine=_HighlightEngine(),  # type: ignore[arg-type]
        gatekeeper_agent=GatekeeperAgent(cfg, None),
        broadcast=broadcast,
        session_store=store,
    )
    jm = JobManager(session_store=store)
    jm.set_coordinator(coord)
    recovered = await jm.recover_active_jobs()
    assert len(recovered) == 1
    job = recovered[0]
    assert job.browser_session is None

    # save_highlight lazily recreates local browser session instead of BROWSER_UNAVAILABLE
    assert await jm.save_highlight("r-rec-local", source_id="s1") is None
    assert job.browser_session is not None
    assert len(job.highlights) == 1
    assert job.highlights[0].passage == "Captured verbatim passage."

    # next_source also lazily recreates local browser session if browser_session is None
    job.browser_session = None
    assert await jm.next_source("r-rec-local", source_id="s1") is None
    assert job.browser_session is not None
    assert job.active_source_id == "s2"
    assert job.sources[0].status == "reviewed"
    assert job.sources[1].status == "reviewing"


async def test_save_highlight_with_explicit_text_skips_browser_capture(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "s")
    saved = JobRecord(
        request_id="r-manual-hl",
        query="q",
        user_id="local",
        state="awaiting_review",
        active_source_id=None,
        sources=[
            SourceItem(id="s1", url="https://e1.org", title="S1", domain="e1.org", order=1, status="queued"),
        ],
    )
    store.save_job(saved, user_id="local")

    cfg = Settings(_env_file=None, dice_sessions_dir=str(tmp_path / "s"), dice_browser_mode="local")
    events: list[dict[str, Any]] = []

    async def broadcast(ev: dict[str, Any]) -> None:
        events.append(ev)

    # _Browser.capture_selection raises AssertionError if called
    coord = ResearchCoordinator(
        settings=cfg,
        research_engine=_Engine(),  # type: ignore[arg-type]
        gatekeeper_agent=GatekeeperAgent(cfg, None),
        broadcast=broadcast,
        session_store=store,
    )
    jm = JobManager(session_store=store)
    jm.set_coordinator(coord)
    recovered = await jm.recover_active_jobs()
    assert len(recovered) == 1
    job = recovered[0]

    # Save clipboard/manual highlight text in awaiting_review without browser session
    err = await jm.save_highlight("r-manual-hl", text="  Pasted verbatim evidence.  ")
    assert err is None
    assert job.browser_session is None
    assert len(job.highlights) == 1
    assert job.highlights[0].passage == "Pasted verbatim evidence."
    assert job.highlights[0].sourceId == "s1"
    assert job.highlights[0].sourceTitle == "S1"
    assert any(e["type"] == "highlight.saved" for e in events)

    # Also works when no sources exist at all (falls back to Clipboard / clipboard)
    job.sources.clear()
    err2 = await jm.save_highlight("r-manual-hl", text="Standalone clipboard note")
    assert err2 is None
    assert job.highlights[1].sourceId == "clipboard"
    assert job.highlights[1].sourceTitle == "Clipboard"

    reloaded = store.load_job("r-manual-hl", user_id="local")
    assert reloaded is not None
    assert len(reloaded.highlights) == 2


async def test_save_highlight_match_query_keyword_and_ordinal(tmp_path: Path) -> None:
    import httpx
    import respx

    store = SessionStore(tmp_path / "s")
    store.save_job(
        JobRecord(
            request_id="r-match",
            query="q",
            user_id="local",
            state="reviewing",
            active_source_id="s1",
            sources=[
                SourceItem(
                    id="s1",
                    url="https://e1.org/article",
                    title="Article 1",
                    domain="e1.org",
                    order=1,
                    status="reviewing",
                ),
            ],
        ),
        user_id="local",
    )

    html_body = """
    <html><body>
      <p>Introduction to the cloud platform and its developer SDK.</p>
      <p>Enterprise pricing tiers start at 49 dollars per seat with volume discounts.</p>
      <p>Battery life on the mobile companion lasts up to eighteen hours.</p>
    </body></html>
    """

    cfg = Settings(_env_file=None, dice_sessions_dir=str(tmp_path / "s"), dice_browser_mode="local")
    events: list[dict[str, Any]] = []

    async def broadcast(ev: dict[str, Any]) -> None:
        events.append(ev)

    coord = ResearchCoordinator(
        settings=cfg,
        research_engine=_Engine(),  # type: ignore[arg-type]
        gatekeeper_agent=GatekeeperAgent(cfg, None),
        broadcast=broadcast,
        session_store=store,
    )
    jm = JobManager(session_store=store)
    jm.set_coordinator(coord)
    recovered = await jm.recover_active_jobs()
    job = recovered[0]

    with respx.mock(assert_all_called=True) as mock:
        route = mock.get("https://e1.org/article").mock(
            return_value=httpx.Response(200, text=html_body, headers={"content-type": "text/html"})
        )
        # Keyword match
        err = await jm.save_highlight("r-match", match_query="pricing tiers")
        assert err is None
        assert len(job.highlights) == 1
        assert "Enterprise pricing tiers start at 49 dollars" in job.highlights[0].passage
        assert route.call_count == 1

        # Ordinal match ("second paragraph") uses in-memory paragraph_cache (no extra HTTP fetch)
        err2 = await jm.save_highlight("r-match", match_query="second paragraph")
        assert err2 is None
        assert len(job.highlights) == 2
        assert "Enterprise pricing tiers" in job.highlights[1].passage
        assert route.call_count == 1

        # Ordinal match ("last paragraph")
        err_last = await jm.save_highlight("r-match", match_query="last paragraph")
        assert err_last is None
        assert len(job.highlights) == 3
        assert "Battery life" in job.highlights[2].passage
        assert route.call_count == 1

        # Unmatched query returns HIGHLIGHT_MATCH_NOT_FOUND
        err3 = await jm.save_highlight("r-match", match_query="xylophone submarines")
        assert err3 is not None
        assert err3["payload"]["code"] == "HIGHLIGHT_MATCH_NOT_FOUND"


async def test_save_highlight_match_query_gemini_disambiguation(tmp_path: Path) -> None:
    import httpx
    import respx

    store = SessionStore(tmp_path / "s")
    store.save_job(
        JobRecord(
            request_id="r-gem",
            query="q",
            user_id="local",
            state="reviewing",
            active_source_id="s1",
            sources=[
                SourceItem(
                    id="s1",
                    url="https://e1.org/pricing",
                    title="Pricing",
                    domain="e1.org",
                    order=1,
                    status="reviewing",
                ),
            ],
        ),
        user_id="local",
    )
    html_body = """
    <html><body>
      <p>Annual enterprise plans include dedicated account engineering and SLA guarantees.</p>
      <p>Annual enterprise plans also offer billing discounts for multi-year commitments.</p>
    </body></html>
    """
    cfg = Settings(
        _env_file=None,
        dice_sessions_dir=str(tmp_path / "s"),
        dice_browser_mode="local",
        gemini_api_key="test-gemini-key",
        gemini_model="gemini-2.5-flash",
    )
    events: list[dict[str, Any]] = []

    async def broadcast(ev: dict[str, Any]) -> None:
        events.append(ev)

    coord = ResearchCoordinator(
        settings=cfg,
        research_engine=_Engine(),  # type: ignore[arg-type]
        gatekeeper_agent=GatekeeperAgent(cfg, None),
        broadcast=broadcast,
        session_store=store,
    )
    jm = JobManager(session_store=store)
    jm.set_coordinator(coord)
    job = (await jm.recover_active_jobs())[0]

    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://e1.org/pricing").mock(
            return_value=httpx.Response(200, text=html_body, headers={"content-type": "text/html"})
        )
        gem_route = mock.post(
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent"
        ).mock(
            return_value=httpx.Response(
                200,
                json={"candidates": [{"content": {"parts": [{"text": '{"index": 1}'}]}}]},
            )
        )
        err = await jm.save_highlight("r-gem", match_query="annual enterprise plans")
        assert err is None
        assert gem_route.call_count == 1
        assert len(job.highlights) == 1
        assert "billing discounts" in job.highlights[0].passage


async def test_target_source_id_jump_and_skip(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "s")
    store.save_job(
        JobRecord(
            request_id="r-nav",
            query="q",
            user_id="local",
            state="reviewing",
            active_source_id="s1",
            sources=[
                SourceItem(id="s1", url="https://e1.org", title="S1", domain="e1.org", order=1, status="reviewing"),
                SourceItem(id="s2", url="https://e2.org", title="S2", domain="e2.org", order=2, status="queued"),
                SourceItem(id="s3", url="https://e3.org", title="S3", domain="e3.org", order=3, status="queued"),
            ],
        ),
        user_id="local",
    )

    cfg = Settings(_env_file=None, dice_sessions_dir=str(tmp_path / "s"), dice_browser_mode="local")
    events: list[dict[str, Any]] = []

    async def broadcast(ev: dict[str, Any]) -> None:
        events.append(ev)

    coord = ResearchCoordinator(
        settings=cfg,
        research_engine=_Engine(),  # type: ignore[arg-type]
        gatekeeper_agent=GatekeeperAgent(cfg, None),
        broadcast=broadcast,
        session_store=store,
    )
    jm = JobManager(session_store=store)
    jm.set_coordinator(coord)
    recovered = await jm.recover_active_jobs()
    job = recovered[0]

    # Skip queued s2 while keeping s1 active
    assert await jm.skip_source("r-nav", target_source_id="s2") is None
    assert job.sources[1].status == "skipped"
    assert job.active_source_id == "s1"
    assert job.sources[0].status == "reviewing"
    assert any(e["type"] == "source.skipped" and e["payload"]["sourceId"] == "s2" for e in events)

    # Jump directly from s1 to s3
    assert await jm.next_source("r-nav", target_source_id="s3") is None
    assert job.sources[0].status == "reviewed"
    assert job.active_source_id == "s3"
    assert job.sources[2].status == "reviewing"

    # Unknown targetSourceId returns INVALID_SOURCE
    bad = await jm.next_source("r-nav", target_source_id="s999")
    assert bad is not None and bad["payload"]["code"] == "INVALID_SOURCE"

    # Jumping to already-active source keeps it reviewing (not marked reviewed)
    assert await jm.next_source("r-nav", target_source_id="s3") is None
    assert job.active_source_id == "s3"
    assert job.sources[2].status == "reviewing"

    # Skipping the active source via targetSourceId runs normal active skip flow
    assert await jm.skip_source("r-nav", target_source_id="s3") is None
    assert job.sources[2].status == "skipped"
    assert job.state == "completed"


def test_lifespan_recovers_safely_when_db_startup_fails(tmp_path: Path, monkeypatch: Any) -> None:
    from fastapi.testclient import TestClient
    from app.main import create_app

    async def boom(self: JobManager) -> list[JobRecord]:
        raise RuntimeError("simulated DB cold start failure")

    monkeypatch.setattr(JobManager, "recover_active_jobs", boom)
    cfg = Settings(_env_file=None, dice_sessions_dir=str(tmp_path / "s"))
    app = create_app(settings=cfg, research_engine=_Engine())  # type: ignore[arg-type]
    with TestClient(app) as client:
        resp = client.get("/health")
        assert resp.status_code == 200


def test_clean_spoken_query_strips_fillers_and_preambles() -> None:
    from app.orchestration.coordinator import _clean_spoken_query

    assert (
        _clean_spoken_query("Find me the, uh, most famous Wikipedia pages of foreign countries of Europe")
        == "the, most famous Wikipedia pages of foreign countries of Europe"
        or "most famous Wikipedia pages of foreign countries of Europe"
        in _clean_spoken_query("Find me the, uh, most famous Wikipedia pages of foreign countries of Europe")
    )
    assert "uh" not in _clean_spoken_query("Find me the, uh, most famous Wikipedia pages of Europe").lower().split()
    assert _clean_spoken_query("quantum computing") == "quantum computing"
