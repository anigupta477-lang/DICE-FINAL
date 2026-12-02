"""Regression tests: browser_result deadlock on the WS receive loop and orphaned-job takeover."""

from __future__ import annotations

import asyncio
import functools
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.adapters.research_engine import RealResearchEngineAdapter
from app.config import Settings
from app.main import create_app
from app.models.jobs import JobRecord
from app.models.research import DiscoveredSource
from app.orchestration import job_manager as jm_mod

class _RemoteEngine(RealResearchEngineAdapter):
    """Real remote-mode adapter (real RemoteBrowserSession) with stubbed discovery."""

    def __init__(self) -> None:
        super().__init__(browser_mode="remote")

    async def discover_sources(self, query: str, *, max_sources: int = 6, cancel_event: Any = None):
        return [
            DiscoveredSource(id=f"src-{i}", url=f"https://e{i}.example.org/", title=f"T{i}", domain=f"e{i}.example.org")
            for i in (1, 2, 3)
        ]

def _cfg(tmp_path: Path, **kw: Any) -> Settings:
    return Settings(
        _env_file=None,
        dice_sessions_dir=str(tmp_path / "sessions"),
        dice_logbook_path=str(tmp_path / "logs" / "logbook.jsonl"),
        dice_synthesis_enabled=False,
        dice_browser_mode="remote",
        dice_remote_browser_timeout_seconds=2.0,
        **kw,
    )

def _next_browser_cmd(ws: Any, action: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    seen: list[dict[str, Any]] = []
    for _ in range(30):
        msg = ws.receive_json()
        seen.append(msg)
        if msg["type"] == f"browser.{action}":
            return msg, seen
    raise AssertionError(f"no browser.{action}: {seen}")

def _answer(ws: Any, msg: dict[str, Any], action: str) -> None:
    ws.send_json(
        {
            "type": "browser_result",
            "payload": {
                "requestId": msg["payload"]["requestId"],
                "commandId": msg["payload"]["commandId"],
                "action": action,
                "ok": True,
                "data": {"title": "x", "statusCode": 200},
            },
        }
    )

def _recv_until(ws: Any, target: str, max_msgs: int = 30) -> list[dict[str, Any]]:
    out = []
    for _ in range(max_msgs):
        m = ws.receive_json()
        out.append(m)
        if m["type"] == target:
            return out
    raise AssertionError(f"no {target}: {out}")

def _submit(ws: Any, rid: str) -> None:
    ws.send_json({"type": "submit_research", "payload": {"requestId": rid, "query": "q", "mode": "text"}})

def test_next_source_does_not_deadlock_on_browser_result(tmp_path: Path) -> None:
    app = create_app(settings=_cfg(tmp_path), research_engine=_RemoteEngine())  # type: ignore[arg-type]
    with TestClient(app) as client, client.websocket_connect("/ws/research") as ws:
        _submit(ws, "req-dl")
        open1, _ = _next_browser_cmd(ws, "open_source")
        _answer(ws, open1, "open_source")
        _recv_until(ws, "source.active_changed")

        t0 = time.monotonic()
        ws.send_json({"type": "next_source", "payload": {"requestId": "req-dl"}})
        open2, _ = _next_browser_cmd(ws, "open_source")
        _answer(ws, open2, "open_source")
        msgs = _recv_until(ws, "source.active_changed")
        elapsed = time.monotonic() - t0
        assert msgs[-1]["payload"]["sourceId"] == "src-2"
        assert not any(m["type"] == "source.failed" for m in msgs)
        # Timeout is 2 s; a serial receive loop would only resolve after it expires.
        assert elapsed < 1.0, elapsed

def test_double_next_source_is_serialized(tmp_path: Path) -> None:
    app = create_app(settings=_cfg(tmp_path), research_engine=_RemoteEngine())  # type: ignore[arg-type]
    with TestClient(app) as client, client.websocket_connect("/ws/research") as ws:
        _submit(ws, "req-dbl")
        open1, _ = _next_browser_cmd(ws, "open_source")
        _answer(ws, open1, "open_source")
        _recv_until(ws, "source.active_changed")

        for _ in range(2):
            ws.send_json({"type": "next_source", "payload": {"requestId": "req-dbl"}})
        active: list[str] = []
        for _ in range(2):
            cmd, _seen = _next_browser_cmd(ws, "open_source")
            _answer(ws, cmd, "open_source")
            active.append(_recv_until(ws, "source.active_changed")[-1]["payload"]["sourceId"])
        assert active == ["src-2", "src-3"]

def _call(client: Any, fn: Any, *args: Any, **kw: Any) -> Any:
    return client.portal.call(functools.partial(fn, *args, **kw))

async def _wait_event(ev: asyncio.Event, timeout: float = 8.0) -> None:
    await asyncio.wait_for(ev.wait(), timeout)

async def _wait_unlocked(job: Any, timeout: float = 10.0) -> None:
    async def _poll() -> None:
        while job.command_lock.locked():
            await asyncio.sleep(0.02)
    await asyncio.wait_for(_poll(), timeout)

def test_orphaned_job_taken_over_after_all_sockets_gone(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setattr(jm_mod, "_ORPHAN_GRACE_SECONDS", 0.0)
    app = create_app(settings=_cfg(tmp_path), research_engine=_RemoteEngine())  # type: ignore[arg-type]
    with TestClient(app) as client:
        jm = client.app.state.job_manager
        with client.websocket_connect("/ws/research") as ws1:
            _submit(ws1, "req-old")
            open1, _ = _next_browser_cmd(ws1, "open_source")
            _answer(ws1, open1, "open_source")
            _recv_until(ws1, "source.active_changed")
        old = jm.active_job_for("local")
        status, err = _call(client, jm.submit_job, request_id="req-new", query="q", user_id="local")
        assert (status, err) == ("accepted", None)
        assert old.state == "cancelled"
        job = jm.active_job_for("local")
        assert job is not None and job.request_id == "req-new"

def test_recovered_queued_job_without_task_taken_over_immediately(tmp_path: Path) -> None:
    app = create_app(settings=_cfg(tmp_path), research_engine=_RemoteEngine())  # type: ignore[arg-type]
    with TestClient(app) as client:
        jm = client.app.state.job_manager
        ghost = JobRecord(request_id="req-ghost", query="q", user_id="local")
        ghost.state = "queued"
        assert ghost.task is None
        jm._active_jobs["local"] = ghost
        jm._owner_gone_at["req-ghost"] = float("-inf")
        t0 = time.monotonic()
        status, err = _call(client, jm.submit_job, request_id="req-new", query="q", user_id="local")
        assert (status, err) == ("accepted", None)
        assert time.monotonic() - t0 < 4.0  # no 5 s wait
        assert ghost.state == "cancelled" and ghost.done_event.is_set()
        assert jm.active_job_for("local").request_id == "req-new"

def _two_sockets_then_submit(tmp_path: Path, monkeypatch: Any, reconnect: bool) -> None:
    monkeypatch.setattr(jm_mod, "_ORPHAN_GRACE_SECONDS", 0.0)
    app = create_app(settings=_cfg(tmp_path), research_engine=_RemoteEngine())  # type: ignore[arg-type]
    with TestClient(app) as client:
        jm = client.app.state.job_manager
        with client.websocket_connect("/ws/research") as ws1:
            _submit(ws1, "req-a")
            open1, _ = _next_browser_cmd(ws1, "open_source")
            _answer(ws1, open1, "open_source")
            _recv_until(ws1, "source.active_changed")
            with client.websocket_connect("/ws/research") as ws2:
                _recv_until(ws2, "research.state")
                # owner socket (ws1) closes while ws2 stays: no takeover.
                ws1.close()
                _submit(ws2, "req-b")
                assert _recv_until(ws2, "error")[-1]["payload"]["code"] == "JOB_ALREADY_ACTIVE"
        if reconnect:
            with client.websocket_connect("/ws/research") as ws3:
                _recv_until(ws3, "research.state")
                _submit(ws3, "req-c")
                assert _recv_until(ws3, "error")[-1]["payload"]["code"] == "JOB_ALREADY_ACTIVE"
        assert jm.active_job_for("local").request_id == "req-a"
        assert jm.active_job_for("local").state != "cancelled"

def test_second_socket_same_user_not_taken_over(tmp_path: Path, monkeypatch: Any) -> None:
    _two_sockets_then_submit(tmp_path, monkeypatch, reconnect=False)

def test_reconnect_readopts_job_not_taken_over(tmp_path: Path, monkeypatch: Any) -> None:
    _two_sockets_then_submit(tmp_path, monkeypatch, reconnect=True)

def test_stop_wins_over_queued_next_source(tmp_path: Path) -> None:
    app = create_app(settings=_cfg(tmp_path), research_engine=_RemoteEngine())  # type: ignore[arg-type]
    with TestClient(app) as client, client.websocket_connect("/ws/research") as ws:
        _submit(ws, "req-s")
        open1, _ = _next_browser_cmd(ws, "open_source")
        _answer(ws, open1, "open_source")
        _recv_until(ws, "source.active_changed")
        ws.send_json({"type": "next_source", "payload": {"requestId": "req-s"}})
        open2, _ = _next_browser_cmd(ws, "open_source")  # next_source now holds command_lock
        ws.send_json({"type": "next_source", "payload": {"requestId": "req-s"}})  # queued behind it
        ws.send_json({"type": "stop_research", "payload": {"requestId": "req-s"}})
        _answer(ws, open2, "open_source")
        _recv_until(ws, "research.cancelled")
        job = client.app.state.job_manager.active_job_for("local")
        assert job is None
        _submit(ws, "req-s2")
        msgs = _recv_until(ws, "research.submitted")
        # Leftover errors from the queued next_source (job gone) are fine; busy is not.
        assert not any(
            m["type"] == "error" and m["payload"]["code"] == "JOB_ALREADY_ACTIVE" for m in msgs
        )

def test_disconnect_while_stop_in_flight_frees_job(tmp_path: Path) -> None:
    app = create_app(settings=_cfg(tmp_path), research_engine=_RemoteEngine())  # type: ignore[arg-type]
    with TestClient(app) as client:
        jm = client.app.state.job_manager
        with client.websocket_connect("/ws/research") as ws:
            _submit(ws, "req-d")
            open1, _ = _next_browser_cmd(ws, "open_source")
            _answer(ws, open1, "open_source")
            _recv_until(ws, "source.active_changed")
            job = jm.active_job_for("local")
            ws.send_json({"type": "stop_research", "payload": {"requestId": "req-d"}})
        _call(client, _wait_event, job.done_event)
        assert job.state == "cancelled"
        assert jm.active_job_for("local") is None
        status, err = _call(client, jm.submit_job, request_id="req-after", query="q", user_id="local")
        assert (status, err) == ("accepted", None)

def test_disconnect_mid_next_source_keeps_job_consistent(tmp_path: Path) -> None:
    app = create_app(settings=_cfg(tmp_path), research_engine=_RemoteEngine())  # type: ignore[arg-type]
    with TestClient(app) as client:
        jm = client.app.state.job_manager
        with client.websocket_connect("/ws/research") as ws:
            _submit(ws, "req-m")
            open1, _ = _next_browser_cmd(ws, "open_source")
            _answer(ws, open1, "open_source")
            _recv_until(ws, "source.active_changed")
            job = jm.active_job_for("local")
            ws.send_json({"type": "next_source", "payload": {"requestId": "req-m"}})
            _next_browser_cmd(ws, "open_source")  # in flight; never answered
        _call(client, _wait_unlocked, job)  # command completes (browser timeout) shielded
        by_id = {s.id: s.status for s in job.sources}
        assert by_id["src-1"] == "reviewed"
        if job.state in ("completed", "failed", "cancelled"):
            assert job.active_source_id is None
        else:
            assert job.active_source_id is not None
            assert by_id[job.active_source_id] in ("reviewing", "failed")

def test_duplicate_command_id_advances_once(tmp_path: Path, monkeypatch: Any) -> None:
    app = create_app(settings=_cfg(tmp_path), research_engine=_RemoteEngine())  # type: ignore[arg-type]
    with TestClient(app) as client, client.websocket_connect("/ws/research") as ws:
        jm = client.app.state.job_manager
        calls: list[str | None] = []
        real = jm._coordinator.handle_next_source

        async def counting(job: Any, *, source_id: Any = None) -> Any:
            calls.append(source_id)
            return await real(job, source_id=source_id)

        monkeypatch.setattr(jm._coordinator, "handle_next_source", counting)
        _submit(ws, "req-c1")
        open1, _ = _next_browser_cmd(ws, "open_source")
        _answer(ws, open1, "open_source")
        _recv_until(ws, "source.active_changed")
        for _ in range(2):
            ws.send_json(
                {"type": "next_source", "payload": {"requestId": "req-c1", "commandId": "cmd-1"}}
            )
        open2, _ = _next_browser_cmd(ws, "open_source")
        _answer(ws, open2, "open_source")
        assert _recv_until(ws, "source.active_changed")[-1]["payload"]["sourceId"] == "src-2"
        ws.send_json({"type": "ping", "payload": {}})
        seen = _recv_until(ws, "pong")
        assert not any(m["type"] == "browser.open_source" for m in seen)
        assert calls == [None]
        assert jm.active_job_for("local").active_source_id == "src-2"

def test_connected_owner_job_still_rejected(tmp_path: Path) -> None:
    app = create_app(settings=_cfg(tmp_path), research_engine=_RemoteEngine())  # type: ignore[arg-type]
    with TestClient(app) as client, client.websocket_connect("/ws/research") as ws:
        _submit(ws, "req-a")
        open1, _ = _next_browser_cmd(ws, "open_source")
        _answer(ws, open1, "open_source")
        _recv_until(ws, "source.active_changed")
        _submit(ws, "req-b")
        err = _recv_until(ws, "error")[-1]
        assert err["payload"]["code"] == "JOB_ALREADY_ACTIVE"

def test_owner_gone_within_grace_still_rejected(tmp_path: Path) -> None:
    app = create_app(settings=_cfg(tmp_path), research_engine=_RemoteEngine())  # type: ignore[arg-type]
    with TestClient(app) as client:
        with client.websocket_connect("/ws/research") as ws1:
            _submit(ws1, "req-a")
            open1, _ = _next_browser_cmd(ws1, "open_source")
            _answer(ws1, open1, "open_source")
            _recv_until(ws1, "source.active_changed")
        with client.websocket_connect("/ws/research") as ws2:
            _submit(ws2, "req-b")
            err = _recv_until(ws2, "error")[-1]
            assert err["payload"]["code"] == "JOB_ALREADY_ACTIVE"


def test_ws_rejects_disallowed_origin_with_4403(tmp_path: Path) -> None:
    from starlette.websockets import WebSocketDisconnect

    app = create_app(settings=_cfg(tmp_path), research_engine=_RemoteEngine())  # type: ignore[arg-type]
    with TestClient(app) as client:
        with pytest.raises(WebSocketDisconnect) as exc_info:
            with client.websocket_connect("/ws/research", headers={"Origin": "https://evil.example"}):
                pass
        assert exc_info.value.code == 4403


def test_ws_request_state_nonblocking_and_query_token_deprecation(
    tmp_path: Path, caplog: Any, capsys: Any
) -> None:
    import logging
    from starlette.requests import HTTPConnection

    app = create_app(settings=_cfg(tmp_path), research_engine=_RemoteEngine())  # type: ignore[arg-type]
    with TestClient(app) as client, client.websocket_connect("/ws/research") as ws:
        ws.send_json({"type": "request_state", "payload": {"requestId": "req-missing"}})
        ws.send_json({"type": "ping", "payload": {}})
        seen = _recv_until(ws, "pong")
        assert any(m["type"] == "pong" for m in seen)

    from app.auth.jwt import extract_ws_token

    scope = {
        "type": "websocket",
        "headers": [],
        "query_string": b"token=secret-jwt-value",
    }
    with caplog.at_level(logging.WARNING):
        tok = extract_ws_token(HTTPConnection(scope))  # type: ignore[arg-type]
    captured_out = capsys.readouterr().out
    assert tok == "secret-jwt-value"
    assert "Deprecated WebSocket" in caplog.text or "Deprecated WebSocket" in captured_out
    assert "secret-jwt-value" not in caplog.text
