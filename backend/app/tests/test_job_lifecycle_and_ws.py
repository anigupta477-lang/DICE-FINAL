"""End-to-end WebSocket lifecycle, concurrency, cancellation, and reconnect tests."""

from __future__ import annotations

import asyncio
import json

import httpx
import respx
from fastapi.testclient import TestClient

from app.adapters.research_engine import MockResearchEngineAdapter
from app.config import Settings
from app.main import create_app


def _mock_ollama_chat(
    *,
    gatekeeper_status: str = "passed",
    gatekeeper_notes: str = "All citations verified.",
) -> respx.MockRouter:
    synthesis_json = {
        "final_answer": "Tauri v2 broadcasts events using AppHandle::emit.",
        "findings": [
            {
                "id": "find-1",
                "title": "Event Broadcast",
                "summary": "AppHandle::emit sends events across windows.",
                "confidence": 0.9,
                "sourceIds": ["src-1", "src-2"],
            }
        ],
        "citations": [
            {
                "id": "cit-1",
                "title": "Overview",
                "url": "https://docs.example.org/overview",
                "domain": "docs.example.org",
            }
        ],
        "contradictions": [],
    }
    gatekeeper_json = {
        "status": gatekeeper_status,
        "confidence": 0.9 if gatekeeper_status == "passed" else 0.5,
        "issues": (
            []
            if gatekeeper_status == "passed"
            else [{"severity": "medium" if gatekeeper_status == "flagged" else "high", "message": gatekeeper_notes, "affected_id": None}]
        ),
        "notes": gatekeeper_notes,
    }

    router = respx.mock(assert_all_called=False)
    router.post("http://127.0.0.1:11434/api/chat").mock(
        side_effect=[
            httpx.Response(200, json={"message": {"content": json.dumps(synthesis_json)}}),
            httpx.Response(200, json={"message": {"content": json.dumps(gatekeeper_json)}}),
        ]
    )
    return router


def test_full_ws_research_lifecycle_happy_path(test_settings: Settings) -> None:
    with _mock_ollama_chat(gatekeeper_status="passed"):
        app = create_app(
            settings=test_settings,
            research_engine=MockResearchEngineAdapter(step_delay_seconds=0.0),
        )
        with TestClient(app) as client:
            with client.websocket_connect("/ws/research") as ws:
                ws.send_json(
                    {
                        "type": "submit_research",
                        "payload": {
                            "requestId": "req-happy",
                            "query": "Tauri v2 IPC",
                            "mode": "text",
                        },
                    }
                )

                received = []
                while True:
                    msg = ws.receive_json()
                    received.append(msg)
                    if msg["type"] == "research.completed":
                        break

                types = [m["type"] for m in received]
                assert types[0] == "research.submitted"
                assert "source.discovered" in types
                assert "source.processing" in types
                assert "source.completed" in types
                assert "synthesis.progress" in types
                assert "gatekeeper.validation" in types
                assert types[-1] == "research.completed"

                # Verify 1-based index on source.processing
                proc_events = [m for m in received if m["type"] == "source.processing"]
                assert [e["payload"]["index"] for e in proc_events] == [1, 2]

                # Re-submitting same completed requestId does not restart it
                ws.send_json(
                    {
                        "type": "submit_research",
                        "payload": {"requestId": "req-happy", "query": "Tauri v2 IPC"},
                    }
                )
                ws.send_json({"type": "ping"})
                pong = ws.receive_json()
                assert pong["type"] == "pong"


def test_gatekeeper_flagged_completes_and_failed_fails(test_settings: Settings) -> None:
    with _mock_ollama_chat(gatekeeper_status="flagged", gatekeeper_notes="Partial corroboration"):
        app = create_app(
            settings=test_settings,
            research_engine=MockResearchEngineAdapter(step_delay_seconds=0.0),
        )
        with TestClient(app) as client:
            with client.websocket_connect("/ws/research") as ws:
                ws.send_json(
                    {
                        "type": "submit_research",
                        "payload": {"requestId": "req-flag", "query": "Flagged test"},
                    }
                )
                events = []
                while True:
                    msg = ws.receive_json()
                    events.append(msg)
                    if msg["type"] in ("research.completed", "research.failed"):
                        break
                assert events[-1]["type"] == "research.completed"
                gk = [e for e in events if e["type"] == "gatekeeper.validation"][-1]
                assert gk["payload"]["status"] == "flagged"

    with _mock_ollama_chat(gatekeeper_status="failed", gatekeeper_notes="Unsupported conclusion"):
        app = create_app(
            settings=test_settings,
            research_engine=MockResearchEngineAdapter(step_delay_seconds=0.0),
        )
        with TestClient(app) as client:
            with client.websocket_connect("/ws/research") as ws:
                ws.send_json(
                    {
                        "type": "submit_research",
                        "payload": {"requestId": "req-fail", "query": "Failed test"},
                    }
                )
                events = []
                while True:
                    msg = ws.receive_json()
                    events.append(msg)
                    if msg["type"] in ("research.completed", "research.failed"):
                        break
                assert events[-1]["type"] == "research.failed"
                assert "Unsupported conclusion" in events[-1]["payload"]["error"]


def test_single_active_job_guard_resume_deferred_and_invalid_json(test_settings: Settings) -> None:
    with _mock_ollama_chat():
        app = create_app(
            settings=test_settings,
            research_engine=MockResearchEngineAdapter(step_delay_seconds=0.05),
        )
        with TestClient(app) as client:
            with client.websocket_connect("/ws/research") as ws:
                # Invalid JSON does not crash socket
                ws.send_text("{bad json")
                err_invalid = ws.receive_json()
                assert err_invalid["type"] == "error"
                assert err_invalid["payload"]["code"] == "INVALID_COMMAND"

                # Deferred resume_research returns UNSUPPORTED_OPERATION
                ws.send_json(
                    {
                        "type": "resume_research",
                        "payload": {"requestId": "req-1"},
                    }
                )
                err_resume = ws.receive_json()
                assert err_resume["type"] == "error"
                assert err_resume["payload"]["code"] == "UNSUPPORTED_OPERATION"
                assert err_resume["payload"]["command"] == "resume_research"

                # Submit active job
                ws.send_json(
                    {
                        "type": "submit_research",
                        "payload": {"requestId": "req-active", "query": "Active query"},
                    }
                )
                first = ws.receive_json()
                assert first["type"] == "research.submitted"

                # Concurrent submit with different requestId is rejected without clobbering active job
                ws.send_json(
                    {
                        "type": "submit_research",
                        "payload": {"requestId": "req-second", "query": "Second query"},
                    }
                )
                saw_busy_error = False
                saw_completed = False
                for _ in range(30):
                    msg = ws.receive_json()
                    if msg["type"] == "error" and msg["payload"]["code"] == "JOB_ALREADY_ACTIVE":
                        saw_busy_error = True
                    assert msg["type"] != "research.failed"
                    if msg["type"] == "research.completed":
                        assert msg["payload"]["requestId"] == "req-active"
                        saw_completed = True
                        break
                assert saw_busy_error
                assert saw_completed


def test_stop_research_and_disconnect_reconnect_replay(test_settings: Settings) -> None:
    # 1. Stop research propagates cancellation
    app_stop = create_app(
        settings=test_settings,
        research_engine=MockResearchEngineAdapter(step_delay_seconds=0.08),
    )
    with TestClient(app_stop) as client:
        with client.websocket_connect("/ws/research") as ws:
            ws.send_json(
                {
                    "type": "submit_research",
                    "payload": {"requestId": "req-stop", "query": "Stop test"},
                }
            )
            sub = ws.receive_json()
            assert sub["type"] == "research.submitted"
            ws.send_json({"type": "stop_research", "payload": {"requestId": "req-stop"}})
            while True:
                msg = ws.receive_json()
                if msg["type"] == "research.stopped":
                    assert msg["payload"]["requestId"] == "req-stop"
                    break

    # 2. Disconnect does not cancel job; reconnect replays active job and completes
    with _mock_ollama_chat():
        app_recon = create_app(
            settings=test_settings,
            research_engine=MockResearchEngineAdapter(step_delay_seconds=0.05),
        )
        with TestClient(app_recon) as client:
            with client.websocket_connect("/ws/research") as ws1:
                ws1.send_json(
                    {
                        "type": "submit_research",
                        "payload": {"requestId": "req-recon", "query": "Reconnect test"},
                    }
                )
                assert ws1.receive_json()["type"] == "research.submitted"

            # Reconnect on new socket while job is still running
            with client.websocket_connect("/ws/research") as ws2:
                replayed_or_live = []
                while True:
                    msg = ws2.receive_json()
                    replayed_or_live.append(msg)
                    if msg["type"] == "research.completed":
                        break
                assert any(m["type"] == "research.submitted" for m in replayed_or_live)
                assert replayed_or_live[-1]["payload"]["requestId"] == "req-recon"
