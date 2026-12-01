"""Tests for WebSocket sequencing, commandId idempotency, job recovery, auth, and Gemini voice."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import jwt
import pytest
import respx
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.adapters.research_engine import MockResearchEngineAdapter
from app.config import Settings
from app.main import create_app
from app.models.jobs import JobRecord
from app.models.research import SourceItem
from app.providers.gemini import GeminiClient
from app.storage.session_store import SessionStore


def _make_jwt(secret: str, sub: str, audience: str = "authenticated") -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": sub,
        "aud": audience,
        "role": "authenticated",
        "exp": int((now + timedelta(hours=1)).timestamp()),
    }
    return jwt.encode(payload, secret, algorithm="HS256")


@pytest.mark.asyncio
async def test_sequencing_idempotency_and_replay(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions")
    cfg = Settings(
        _env_file=None,
        dice_research_engine_mode="mock",
        dice_sessions_dir=str(tmp_path / "sessions"),
        dice_logbook_path=str(tmp_path / "logbook.jsonl"),
    )
    app = create_app(
        settings=cfg,
        research_engine=MockResearchEngineAdapter(),
        session_store=store,
    )

    with TestClient(app) as client:
        with client.websocket_connect("/ws/research") as ws:
            ws.send_json(
                {
                    "type": "submit_research",
                    "payload": {
                        "requestId": "req-seq-1",
                        "query": "sequencing test",
                        "mode": "text",
                        "commandId": "cmd-submit-1",
                    },
                }
            )

            events: list[dict[str, Any]] = []
            for _ in range(15):
                msg = ws.receive_json()
                events.append(msg)
                if msg["type"] == "source.active_changed" and msg["payload"]["status"] == "reviewing":
                    break

            ack = next(e for e in events if e["type"] == "command.ack")
            assert ack["payload"]["commandId"] == "cmd-submit-1"
            assert ack["payload"]["status"] == "accepted"

            sequenced = [e for e in events if "seq" in e]
            seqs = [e["seq"] for e in sequenced]
            assert seqs == list(range(1, len(seqs) + 1))

            # Duplicate submit with same commandId returns duplicate ack
            ws.send_json(
                {
                    "type": "submit_research",
                    "payload": {
                        "requestId": "req-seq-2",
                        "query": "should be deduplicated",
                        "mode": "text",
                        "commandId": "cmd-submit-1",
                    },
                }
            )
            dup_ack = ws.receive_json()
            assert dup_ack["type"] == "command.ack"
            assert dup_ack["payload"]["status"] == "duplicate"
            dup_state = ws.receive_json()
            assert dup_state["type"] == "research.state"
            assert dup_state["payload"]["requestId"] == "req-seq-1"

            # Request missed events after seq 2
            ws.send_json(
                {
                    "type": "request_state",
                    "payload": {"requestId": "req-seq-1", "lastSeq": 2},
                }
            )
            replayed: list[dict[str, Any]] = []
            while True:
                msg = ws.receive_json()
                replayed.append(msg)
                if msg["type"] == "research.state":
                    break
            replayed_seqs = [e["seq"] for e in replayed[:-1]]
            assert all(s > 2 for s in replayed_seqs)
            assert replayed_seqs == list(range(3, len(seqs) + 1))

            # Cleanly stop job
            ws.send_json(
                {
                    "type": "stop_research",
                    "payload": {"requestId": "req-seq-1", "commandId": "cmd-stop-1"},
                }
            )
            while True:
                msg = ws.receive_json()
                if msg["type"] == "research.cancelled":
                    break


@pytest.mark.asyncio
async def test_startup_recovery_rehydrates_reviewing_and_fails_discovering(tmp_path: Path) -> None:
    sessions_dir = tmp_path / "sessions"
    store = SessionStore(sessions_dir)

    discovering_job = JobRecord(
        request_id="req-disc",
        query="interrupted discovery",
        user_id="local",
        state="discovering",
    )
    store.save_job(discovering_job, user_id="local")

    reviewing_job = JobRecord(
        request_id="req-rev",
        query="active review",
        user_id="user-2",
        state="reviewing",
        active_source_id="src-1",
        sources=[
            SourceItem(
                id="src-1",
                url="https://example.org",
                title="Example",
                domain="example.org",
                order=1,
                status="reviewing",
            )
        ],
    )
    store.save_job(reviewing_job, user_id="user-2")

    cfg = Settings(
        _env_file=None,
        dice_browser_mode="remote",
        dice_research_engine_mode="mock",
        dice_sessions_dir=str(sessions_dir),
        dice_logbook_path=str(tmp_path / "logbook.jsonl"),
    )
    app = create_app(settings=cfg, session_store=store)

    with TestClient(app):
        jm = app.state.job_manager
        # Discovering job was marked failed
        failed = store.load_job("req-disc", user_id="local")
        assert failed is not None
        assert failed.state == "failed"
        assert failed.error is not None

        # Reviewing job was rehydrated into active jobs for user-2
        active = jm.active_job_for("user-2")
        assert active is not None
        assert active.request_id == "req-rev"
        assert not active.done_event.is_set()


def test_auth_enforcement_http_and_websocket(tmp_path: Path) -> None:
    secret = "super-secret-jwt-key-with-32-plus-bytes"
    cfg = Settings(
        _env_file=None,
        dice_auth_required=True,
        supabase_jwt_secret=secret,
        supabase_jwt_audience="authenticated",
        dice_research_engine_mode="mock",
        dice_sessions_dir=str(tmp_path / "sessions"),
        dice_logbook_path=str(tmp_path / "logbook.jsonl"),
    )
    app = create_app(settings=cfg)

    with TestClient(app) as client:
        # HTTP routes reject unauthenticated requests
        assert client.get("/api/sessions").status_code == 401
        assert client.get("/api/voice/status").status_code == 401

        token = _make_jwt(secret, sub="user-abc")
        headers = {"Authorization": f"Bearer {token}"}
        assert client.get("/api/sessions", headers=headers).status_code == 200
        assert client.get("/api/voice/status", headers=headers).status_code == 200

        # WebSocket rejects missing token with 4401
        with pytest.raises(WebSocketDisconnect) as exc_info:
            with client.websocket_connect("/ws/research"):
                pass
        assert exc_info.value.code == 4401

        # WebSocket accepts valid ?token=
        with client.websocket_connect(f"/ws/research?token={token}") as ws:
            ws.send_json({"type": "ping", "payload": {}})
            pong = ws.receive_json()
            assert pong["type"] == "pong"


def test_health_live_ready_and_unhealthy_db_503(tmp_path: Path) -> None:
    class UnhealthyStore(SessionStore):
        def check_health(self) -> tuple[bool, str | None]:
            return False, "connection refused"

    cfg = Settings(
        _env_file=None,
        dice_storage_backend="postgres",
        dice_browser_mode="remote",
        dice_auth_required=True,
        supabase_jwt_secret="super-secret-jwt-key-with-32-plus-bytes",
        dice_research_engine_mode="mock",
        dice_sessions_dir=str(tmp_path / "sessions"),
        dice_logbook_path=str(tmp_path / "logbook.jsonl"),
    )
    app = create_app(settings=cfg, session_store=UnhealthyStore(tmp_path / "sessions"))

    with TestClient(app) as client:
        live = client.get("/health/live")
        assert live.status_code == 200
        assert live.json()["status"] == "alive"

        health = client.get("/health")
        assert health.status_code == 503
        body = health.json()
        assert body["status"] == "degraded"
        assert body["browserMode"] == "remote"
        assert body["authRequired"] is True
        assert body["database"]["healthy"] is False

        ready = client.get("/health/ready")
        assert ready.status_code == 503
        assert ready.json()["status"] == "not_ready"


@respx.mock
def test_gemini_chat_text_and_voice_explain(tmp_path: Path) -> None:
    respx.post(
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-flash-lite-latest:generateContent"
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"text": "This source explains the core architecture clearly."}
                            ]
                        }
                    }
                ]
            },
        )
    )

    cfg = Settings(
        _env_file=None,
        dice_llm_provider="gemini",
        gemini_api_key="test-gemini-key",
        gemini_model="gemini-flash-lite-latest",
        dice_research_engine_mode="mock",
        dice_sessions_dir=str(tmp_path / "sessions"),
        dice_logbook_path=str(tmp_path / "logbook.jsonl"),
    )
    app = create_app(settings=cfg)

    with TestClient(app) as client:
        resp = client.post("/api/voice/explain", json={"prompt": "Explain this"})
        assert resp.status_code == 200
        assert resp.json()["available"] is True
        assert "core architecture" in resp.json()["text"]
