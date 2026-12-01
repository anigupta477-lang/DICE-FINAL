"""End-to-end WebSocket HITL lifecycle, commands, reconnect replay, and persistence tests."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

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
