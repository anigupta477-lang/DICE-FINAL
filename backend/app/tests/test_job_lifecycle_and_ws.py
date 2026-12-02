"""End-to-end WebSocket HITL lifecycle, commands, reconnect replay, and persistence tests."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import jwt
import respx
from fastapi.testclient import TestClient

from app.adapters.research_engine import (
    CapturedSelectionResult,
    EmptySelectionError,
    OpenedSourceResult,
)
from app.config import Settings
from app.main import create_app
from app.models.research import DiscoveredSource


class _FakeInteractiveBrowser:
    def __init__(self) -> None:
        self.opened_urls: list[str] = []
        self.selections: list[str] = []
        self.closed = False

    async def open_source(
        self, url: str, *, cancel_event: asyncio.Event | None = None
    ) -> OpenedSourceResult:
        self.opened_urls.append(url)
        return OpenedSourceResult(
            requested_url=url,
            final_url=url,
            title=f"Page for {url}",
            status_code=200,
        )

    async def capture_selection(self) -> CapturedSelectionResult:
        if not self.selections:
            raise EmptySelectionError("No text selected.")
        text = self.selections.pop(0)
        if not text.strip():
            raise EmptySelectionError("Empty selection.")
        return CapturedSelectionResult(
            passage=text,
            start_offset=5,
            end_offset=5 + len(text),
            heading_path=["Section 1"],
        )

    async def close(self) -> None:
        self.closed = True


class _FakeResearchEngine:
    def __init__(self, browser: _FakeInteractiveBrowser) -> None:
        self.browser = browser

    async def discover_sources(
        self, query: str, *, max_sources: int = 6, cancel_event: asyncio.Event | None = None
    ) -> list[DiscoveredSource]:
        return [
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
            DiscoveredSource(
                id="src-3",
                url="https://guide.example.org/notes",
                title="Guide Notes",
                domain="guide.example.org",
            ),
        ][:max_sources]

    async def open_browser_session(self) -> _FakeInteractiveBrowser:
        return self.browser


def _recv_until(ws: Any, target_type: str, max_msgs: int = 20) -> list[dict[str, Any]]:
    msgs: list[dict[str, Any]] = []
    for _ in range(max_msgs):
        msg = ws.receive_json()
        msgs.append(msg)
        if msg["type"] == target_type:
            return msgs
    raise AssertionError(f"Did not receive '{target_type}' within {max_msgs} messages: {msgs}")


def test_full_hitl_ws_lifecycle_zero_ollama_calls(tmp_path: Path) -> None:
    cfg = Settings(
        _env_file=None,
        dice_sessions_dir=str(tmp_path / "sessions"),
        dice_logbook_path=str(tmp_path / "logs" / "logbook.jsonl"),
        dice_synthesis_enabled=False,
    )
    browser = _FakeInteractiveBrowser()
    engine = _FakeResearchEngine(browser)

    # Assert zero HTTP calls are made to Ollama
    with respx.mock(assert_all_called=False) as router:
        ollama_route = router.post("http://127.0.0.1:11434/api/chat")
        app = create_app(settings=cfg, research_engine=engine)  # type: ignore[arg-type]

        with TestClient(app) as client:
            with client.websocket_connect("/ws/research") as ws:
                ws.send_json(
                    {
                        "type": "submit_research",
                        "payload": {"requestId": "req-hitl-1", "query": "Tauri IPC", "mode": "text"},
                    }
                )

                msgs = _recv_until(ws, "source.active_changed")
                types = [m["type"] for m in msgs]
                assert "research.submitted" in types
                assert "sources.discovered" in types
                assert "source.queue_ready" in types
                assert types[-1] == "source.active_changed"

                # Only the first source was opened (no auto-advance, no 3 tabs)
                assert browser.opened_urls == ["https://docs.example.org/overview"]

                # Empty selection is rejected with EMPTY_SELECTION
                ws.send_json({"type": "save_highlight", "payload": {"requestId": "req-hitl-1"}})
                err_msg = ws.receive_json()
                assert err_msg["type"] == "error"
                assert err_msg["payload"]["code"] == "EMPTY_SELECTION"

                # Save two verbatim highlights on src-1
                browser.selections.append("First verbatim quote from Overview.")
                ws.send_json({"type": "save_highlight", "payload": {"requestId": "req-hitl-1"}})
                hl1 = ws.receive_json()
                assert hl1["type"] == "highlight.saved"
                assert hl1["payload"]["highlight"]["passage"] == "First verbatim quote from Overview."
                hl1_id = hl1["payload"]["highlight"]["id"]

                browser.selections.append("Second verbatim quote from Overview.")
                ws.send_json({"type": "save_highlight", "payload": {"requestId": "req-hitl-1"}})
                hl2 = ws.receive_json()
                assert hl2["type"] == "highlight.saved"

                # Add a personal note linked to source + highlight
                ws.send_json(
                    {
                        "type": "add_note",
                        "payload": {
                            "requestId": "req-hitl-1",
                            "sourceId": "src-1",
                            "highlightId": hl1_id,
                            "text": "Compare this with IPC spec.",
                        },
                    }
                )
                note_msg = ws.receive_json()
                assert note_msg["type"] == "note.saved"
                assert note_msg["payload"]["note"]["highlightId"] == hl1_id

                # Stale requestId is rejected
                ws.send_json({"type": "next_source", "payload": {"requestId": "req-stale"}})
                stale_err = ws.receive_json()
                assert stale_err["type"] == "error"
                assert stale_err["payload"]["code"] == "STALE_REQUEST_ID"

                # Advance to src-2
                ws.send_json({"type": "next_source", "payload": {"requestId": "req-hitl-1"}})
                adv_msgs = _recv_until(ws, "source.active_changed")
                assert any(
                    m["type"] == "source.reviewed" and m["payload"]["sourceId"] == "src-1"
                    for m in adv_msgs
                )
                assert adv_msgs[-1]["payload"]["sourceId"] == "src-2"
                assert browser.opened_urls == [
                    "https://docs.example.org/overview",
                    "https://spec.example.org/ipc",
                ]

                # Skip src-2 -> opens src-3
                ws.send_json({"type": "skip_source", "payload": {"requestId": "req-hitl-1"}})
                skip_msgs = _recv_until(ws, "source.active_changed")
                assert any(
                    m["type"] == "source.skipped" and m["payload"]["sourceId"] == "src-2"
                    for m in skip_msgs
                )
                assert skip_msgs[-1]["payload"]["sourceId"] == "src-3"

                # Finish src-3 -> Gatekeeper validation + research.completed
                ws.send_json({"type": "next_source", "payload": {"requestId": "req-hitl-1"}})
                done_msgs = _recv_until(ws, "research.completed")
                val_msgs = [m for m in done_msgs if m["type"] == "gatekeeper.validation"]
                assert val_msgs[0]["payload"]["status"] == "running"
                val_msg = val_msgs[-1]
                assert val_msg["payload"]["passed"] is True
                assert val_msg["payload"]["status"] == "passed"

                comp = done_msgs[-1]["payload"]
                assert comp["synthesisDisabled"] is True
                assert comp["passed"] is True
                assert comp["validationStatus"] == "passed"
                assert len(comp["highlights"]) == 2
                assert len(comp["notes"]) == 1
                assert len(comp["citations"]) == 2
                assert browser.closed is True

        assert not ollama_route.called

    # Verify JSON session file persisted on disk
    session_file = tmp_path / "sessions" / "req-hitl-1.json"
    assert session_file.exists()


def test_reconnect_and_request_state_idempotent_no_duplicates(tmp_path: Path) -> None:
    cfg = Settings(
        _env_file=None,
        dice_sessions_dir=str(tmp_path / "sessions"),
        dice_logbook_path=str(tmp_path / "logs" / "logbook.jsonl"),
    )
    browser = _FakeInteractiveBrowser()
    browser.selections.append("Persisted quote.")
    engine = _FakeResearchEngine(browser)
    app = create_app(settings=cfg, research_engine=engine)  # type: ignore[arg-type]

    with TestClient(app) as client:
        with client.websocket_connect("/ws/research") as ws1:
            ws1.send_json(
                {
                    "type": "submit_research",
                    "payload": {"requestId": "req-reconn", "query": "Reconnect test"},
                }
            )
            _recv_until(ws1, "source.active_changed")
            ws1.send_json({"type": "save_highlight", "payload": {"requestId": "req-reconn"}})
            _recv_until(ws1, "highlight.saved")

        # Reconnect on new WebSocket -> receives a single idempotent research.state
        with client.websocket_connect("/ws/research") as ws2:
            state_msg = ws2.receive_json()
            assert state_msg["type"] == "research.state"
            p = state_msg["payload"]
            assert p["requestId"] == "req-reconn"
            assert p["state"] == "reviewing"
            assert p["activeSourceId"] == "src-1"
            assert len(p["highlights"]) == 1
            assert p["synthesisDisabled"] is True

            # Explicit request_state returns the same single snapshot
            ws2.send_json({"type": "request_state", "payload": {"requestId": "req-reconn"}})
            explicit_state = ws2.receive_json()
            assert explicit_state["type"] == "research.state"
            assert len(explicit_state["payload"]["highlights"]) == 1

            # Stop research cleanly closes browser and emits research.cancelled
            ws2.send_json({"type": "stop_research", "payload": {"requestId": "req-reconn"}})
            cancel_msgs = _recv_until(ws2, "research.cancelled")
            assert cancel_msgs[-1]["payload"]["requestId"] == "req-reconn"
            assert browser.closed is True


class _GatedBrowserEngine(_FakeResearchEngine):
    def __init__(self, browser: _FakeInteractiveBrowser, allow_open: asyncio.Event) -> None:
        super().__init__(browser)
        self.allow_open = allow_open

    async def open_browser_session(self) -> _FakeInteractiveBrowser:
        await self.allow_open.wait()
        return self.browser


def test_early_review_commands_before_active_source_return_error_without_mutating_state(
    tmp_path: Path,
) -> None:
    cfg = Settings(
        _env_file=None,
        dice_sessions_dir=str(tmp_path / "sessions"),
        dice_logbook_path=str(tmp_path / "logs" / "logbook.jsonl"),
        dice_synthesis_enabled=False,
    )
    browser = _FakeInteractiveBrowser()
    browser.selections.append("Valid highlight after open.")
    allow_open = asyncio.Event()
    engine = _GatedBrowserEngine(browser, allow_open)
    app = create_app(settings=cfg, research_engine=engine)  # type: ignore[arg-type]

    with TestClient(app) as client:
        with client.websocket_connect("/ws/research") as ws:
            ws.send_json(
                {
                    "type": "submit_research",
                    "payload": {"requestId": "req-early-cmd", "query": "Early command race"},
                }
            )
            _recv_until(ws, "source.queue_ready")

            for cmd in ("next_source", "skip_source", "save_highlight"):
                ws.send_json({"type": cmd, "payload": {"requestId": "req-early-cmd"}})
                err_msg = _recv_until(ws, "error")[-1]
                assert err_msg["payload"]["code"] == "INVALID_STATE"
                assert err_msg["payload"]["requestId"] == "req-early-cmd"
                assert err_msg["payload"]["command"] == cmd

            ws.send_json({"type": "request_state", "payload": {"requestId": "req-early-cmd"}})
            state_msg = _recv_until(ws, "research.state")[-1]
            assert state_msg["payload"]["state"] == "awaiting_review"
            assert state_msg["payload"]["activeSourceId"] is None
            assert all(s["status"] == "queued" for s in state_msg["payload"]["sources"])

            # Unblock browser open and verify commands work once a source is active
            allow_open.set()
            active_msg = _recv_until(ws, "source.active_changed")[-1]
            assert active_msg["payload"]["sourceId"] == "src-1"

            ws.send_json({"type": "save_highlight", "payload": {"requestId": "req-early-cmd"}})
            _recv_until(ws, "highlight.saved")

            ws.send_json({"type": "next_source", "payload": {"requestId": "req-early-cmd"}})
            _recv_until(ws, "source.active_changed")

            ws.send_json({"type": "skip_source", "payload": {"requestId": "req-early-cmd"}})
            _recv_until(ws, "source.active_changed")

            ws.send_json({"type": "next_source", "payload": {"requestId": "req-early-cmd"}})
            completed_msg = _recv_until(ws, "research.completed")[-1]
            assert completed_msg["payload"]["requestId"] == "req-early-cmd"


def test_failed_validation_keeps_research_completed_and_exposes_issues(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from app.agents.gatekeeper.agent import GatekeeperAgent, SessionValidationResult

    monkeypatch.setattr(
        GatekeeperAgent,
        "validate_session",
        lambda self, **kwargs: SessionValidationResult(
            validation_status="failed",
            validation_notes="Validation detected integrity issues.",
            issues=["Citation 'cit-1' quote is not supported by lexical evidence"],
            passed=False,
        ),
    )
    cfg = Settings(
        _env_file=None,
        dice_sessions_dir=str(tmp_path / "sessions"),
        dice_logbook_path=str(tmp_path / "logs" / "logbook.jsonl"),
        dice_synthesis_enabled=False,
    )
    engine = _FakeResearchEngine(_FakeInteractiveBrowser())
    app = create_app(settings=cfg, research_engine=engine)
    with TestClient(app) as client:
        with client.websocket_connect("/ws/research") as ws:
            ws.send_json(
                {
                    "type": "submit_research",
                    "payload": {"requestId": "req-val-fail", "query": "Validation separation"},
                }
            )
            _recv_until(ws, "source.active_changed")
            ws.send_json({"type": "skip_source", "payload": {"requestId": "req-val-fail"}})
            _recv_until(ws, "source.active_changed")
            ws.send_json({"type": "skip_source", "payload": {"requestId": "req-val-fail"}})
            _recv_until(ws, "source.active_changed")
            ws.send_json({"type": "skip_source", "payload": {"requestId": "req-val-fail"}})
            completed = _recv_until(ws, "research.completed")[-1]["payload"]
            assert completed["passed"] is False
            assert completed["validationStatus"] == "failed"
            assert completed["validationIssues"] == [
                "Citation 'cit-1' quote is not supported by lexical evidence"
            ]

            ws.send_json({"type": "request_state", "payload": {"requestId": "req-val-fail"}})
            state_payload = _recv_until(ws, "research.state")[-1]["payload"]
            assert state_payload["state"] == "completed"
            assert state_payload["passed"] is False
            assert state_payload["validationStatus"] == "failed"
            assert state_payload["validationIssues"] == [
                "Citation 'cit-1' quote is not supported by lexical evidence"
            ]


def _make_user_token(secret: str, user_id: str) -> str:
    return jwt.encode(
        {
            "sub": user_id,
            "aud": "authenticated",
            "exp": int(time.time()) + 3600,
            "role": "authenticated",
        },
        secret,
        algorithm="HS256",
    )


def test_cross_user_isolation_stop_replace_and_request_state(tmp_path: Path) -> None:
    secret = "super-secret-hs256-key-at-least-32-bytes"
    cfg = Settings(
        _env_file=None,
        dice_sessions_dir=str(tmp_path / "sessions"),
        dice_logbook_path=str(tmp_path / "logs" / "logbook.jsonl"),
        dice_synthesis_enabled=False,
        dice_auth_required=True,
        supabase_jwt_secret=secret,
        supabase_jwt_audience="authenticated",
    )
    app = create_app(settings=cfg, research_engine=_FakeResearchEngine(_FakeInteractiveBrowser()))  # type: ignore[arg-type]
    tok_a = _make_user_token(secret, "user-a")
    tok_b = _make_user_token(secret, "user-b")

    with TestClient(app) as client:
        with (
            client.websocket_connect("/ws/research", headers={"Authorization": f"Bearer {tok_a}"}) as ws_a,
            client.websocket_connect("/ws/research", headers={"Authorization": f"Bearer {tok_b}"}) as ws_b,
        ):
            ws_a.send_json(
                {
                    "type": "submit_research",
                    "payload": {"requestId": "req-user-a", "query": "User A topic"},
                }
            )
            _recv_until(ws_a, "source.active_changed")

            # User B cannot stop User A's job
            ws_b.send_json({"type": "stop_research", "payload": {"requestId": "req-user-a"}})
            stop_err = _recv_until(ws_b, "error")[-1]
            assert stop_err["payload"]["code"] == "JOB_NOT_ACTIVE"

            # User B cannot read User A's active job via request_state
            ws_b.send_json({"type": "request_state", "payload": {"requestId": "req-user-a"}})
            state_err = _recv_until(ws_b, "error")[-1]
            assert state_err["payload"]["code"] == "JOB_NOT_FOUND"

            # User B submitting with replaceActive=True must NOT cancel User A's active job
            ws_b.send_json(
                {
                    "type": "submit_research",
                    "payload": {
                        "requestId": "req-user-b",
                        "query": "User B topic",
                        "replaceActive": True,
                    },
                }
            )
            _recv_until(ws_b, "source.active_changed")

            jm = app.state.job_manager
            job_a = jm.active_job_for("user-a")
            job_b = jm.active_job_for("user-b")
            assert job_a is not None and job_a.request_id == "req-user-a"
            assert job_a.state == "reviewing"
            assert job_b is not None and job_b.request_id == "req-user-b"

            # Finish User A's job so it persists to disk, then reopen as User B and check isolation
            for _ in range(3):
                ws_a.send_json({"type": "skip_source", "payload": {"requestId": "req-user-a"}})
            _recv_until(ws_a, "research.completed")

        with client.websocket_connect("/ws/research", headers={"Authorization": f"Bearer {tok_b}"}) as ws_b2:
            initial_b = ws_b2.receive_json()
            assert initial_b["type"] == "research.state"
            assert initial_b["payload"]["requestId"] == "req-user-b"

            ws_b2.send_json({"type": "request_state", "payload": {"requestId": "req-user-a"}})
            reopen_err = _recv_until(ws_b2, "error")[-1]
            assert reopen_err["payload"]["code"] == "JOB_NOT_FOUND"


def test_submit_research_does_not_block_ws_receive_loop(
    tmp_path: Path, monkeypatch: Any
) -> None:
    cfg = Settings(
        _env_file=None,
        dice_sessions_dir=str(tmp_path / "sessions"),
        dice_logbook_path=str(tmp_path / "logs" / "logbook.jsonl"),
        dice_synthesis_enabled=False,
    )
    app = create_app(settings=cfg, research_engine=_FakeResearchEngine(_FakeInteractiveBrowser()))  # type: ignore[arg-type]
    jm = app.state.job_manager

    reclaim_started = asyncio.Event()
    allow_reclaim = asyncio.Event()
    real_reclaim = jm._reclaim_orphaned_job

    async def slow_reclaim(user_id: str, new_request_id: str, *, replace_active: bool = False) -> None:
        if replace_active:
            reclaim_started.set()
            await allow_reclaim.wait()
        await real_reclaim(user_id, new_request_id, replace_active=replace_active)

    monkeypatch.setattr(jm, "_reclaim_orphaned_job", slow_reclaim)

    with TestClient(app) as client:
        with client.websocket_connect("/ws/research") as ws:
            ws.send_json(
                {
                    "type": "submit_research",
                    "payload": {"requestId": "req-first", "query": "First"},
                }
            )
            _recv_until(ws, "source.active_changed")

            # Trigger slow replaceActive submit, then immediately send ping
            ws.send_json(
                {
                    "type": "submit_research",
                    "payload": {
                        "requestId": "req-second",
                        "query": "Second",
                        "replaceActive": True,
                    },
                }
            )
            client.portal.call(reclaim_started.wait)
            t0 = time.monotonic()
            ws.send_json({"type": "ping", "payload": {}})
            _recv_until(ws, "pong")
            assert time.monotonic() - t0 < 1.0

            allow_reclaim.set()
            active = _recv_until(ws, "source.active_changed")[-1]
            assert active["payload"]["requestId"] == "req-second"


async def test_stop_job_force_terminalizes_hung_reviewing_job(tmp_path: Path) -> None:
    from app.agents.gatekeeper.agent import GatekeeperAgent
    from app.models.jobs import JobRecord
    from app.orchestration.coordinator import ResearchCoordinator
    from app.orchestration.job_manager import JobManager
    from app.storage.session_store import SessionStore

    cfg = Settings(_env_file=None, dice_sessions_dir=str(tmp_path / "sessions"))
    store = SessionStore(tmp_path / "sessions")
    jm = JobManager(session_store=store)
    coord = ResearchCoordinator(
        settings=cfg,
        research_engine=_FakeResearchEngine(_FakeInteractiveBrowser()),  # type: ignore[arg-type]
        gatekeeper_agent=GatekeeperAgent(cfg, None),
        broadcast=jm.broadcast,
        session_store=store,
    )
    jm.set_coordinator(coord)

    # Simulate a job stuck in reviewing whose coordinator does not set done_event on stop
    job = JobRecord(request_id="req-hung", query="q", user_id="local", state="reviewing")
    jm._active_jobs["local"] = job

    async def ignore_stop(_job: JobRecord) -> None:
        return None

    coord.handle_stop_research = ignore_stop  # type: ignore[method-assign]

    async def hung_task() -> None:
        await asyncio.sleep(30.0)

    job.task = asyncio.create_task(hung_task())
    stopped = await jm.stop_job("req-hung", user_id="local")
    assert stopped is True
    assert job.state == "cancelled"
    assert job.done_event.is_set()
    assert jm.active_job_for("local") is None


async def test_concurrent_submits_for_same_user_are_serialized(tmp_path: Path) -> None:
    from app.agents.gatekeeper.agent import GatekeeperAgent
    from app.orchestration.coordinator import ResearchCoordinator
    from app.orchestration.job_manager import JobManager
    from app.storage.session_store import SessionStore

    cfg = Settings(_env_file=None, dice_sessions_dir=str(tmp_path / "sessions"))
    store = SessionStore(tmp_path / "sessions")
    jm = JobManager(session_store=store)
    coord = ResearchCoordinator(
        settings=cfg,
        research_engine=_FakeResearchEngine(_FakeInteractiveBrowser()),  # type: ignore[arg-type]
        gatekeeper_agent=GatekeeperAgent(cfg, None),
        broadcast=jm.broadcast,
        session_store=store,
    )
    jm.set_coordinator(coord)

    in_flight = 0
    max_in_flight = 0
    real_reclaim = jm._reclaim_orphaned_job

    async def tracked_reclaim(user_id: str, new_request_id: str, *, replace_active: bool = False) -> None:
        nonlocal in_flight, max_in_flight
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        try:
            await asyncio.sleep(0.05)
            await real_reclaim(user_id, new_request_id, replace_active=replace_active)
        finally:
            in_flight -= 1

    jm._reclaim_orphaned_job = tracked_reclaim  # type: ignore[method-assign]

    res1, res2 = await asyncio.gather(
        jm.submit_job(request_id="req-race-1", query="Q1", user_id="user-x"),
        jm.submit_job(request_id="req-race-2", query="Q2", user_id="user-x"),
    )
    assert max_in_flight == 1
    statuses = sorted([res1[0], res2[0]])
    assert statuses == ["accepted", "rejected_busy"]
    await jm.shutdown()
