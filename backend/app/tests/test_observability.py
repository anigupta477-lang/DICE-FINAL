"""Tests for backend observability collector, middleware, API, WS stream, and HTML dashboard."""

from __future__ import annotations

import json
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.observability.collector import ObservabilityCollector


def _make_app(test_settings: Settings, tmp_path):
    cfg = test_settings.model_copy(
        update={
            "dice_synthesis_enabled": False,
            "dice_sessions_dir": str(tmp_path / "sessions"),
            "dice_logbook_path": str(tmp_path / "logbook.jsonl"),
        }
    )
    return create_app(settings=cfg)


def test_observability_initial_empty_state_and_per_app_isolation(test_settings: Settings, tmp_path) -> None:
    app_a = _make_app(test_settings, tmp_path / "a")
    app_b = _make_app(test_settings, tmp_path / "b")

    with TestClient(app_a) as client_a, TestClient(app_b) as client_b:
        snap_a = client_a.get("/api/observability/metrics").json()
        assert snap_a["service"] == "dice-backend"
        assert snap_a["windowSeconds"] == 60
        assert snap_a["traffic"]["totalRequests"] == 0
        assert snap_a["traffic"]["requestsPerMinute"] == 0
        assert len(snap_a["traffic"]["timeline"]) == 15
        assert snap_a["errors"]["totalErrors"] == 0
        assert snap_a["errors"]["errorRatePercent"] == 0.0
        assert snap_a["latency"] == {
            "avgMs": 0.0,
            "p50Ms": 0.0,
            "p95Ms": 0.0,
            "p99Ms": 0.0,
            "maxMs": 0.0,
            "sampleCount": 0,
        }
        assert snap_a["activeUsers"]["totalActive"] == 0
        assert snap_a["activeUsers"]["connectedWsClients"] == 0
        assert snap_a["activeUsers"]["activeHttpDevices"] == 0
        assert snap_a["activeUsers"]["activeWindowSeconds"] == 300
        assert snap_a["endpoints"] == []
        assert snap_a["recentEvents"] == []

        # Traffic on app_a must not leak to app_b
        assert client_a.get("/health/live").status_code == 200
        assert client_a.get("/api/observability/metrics").json()["traffic"]["totalRequests"] == 1
        assert client_b.get("/api/observability/metrics").json()["traffic"]["totalRequests"] == 0


def test_observability_exclusions_do_not_pollute_metrics(test_settings: Settings, tmp_path) -> None:
    app = _make_app(test_settings, tmp_path)
    with TestClient(app) as client:
        for _ in range(5):
            assert client.get("/api/observability/metrics").status_code == 200
            assert client.get("/api/observability/events").status_code == 200
            assert client.get("/observability").status_code == 200

        # CORS preflight OPTIONS should also be excluded
        preflight = client.options(
            "/api/sessions",
            headers={
                "Origin": "http://localhost:1420",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert preflight.status_code == 200
        assert preflight.headers.get("access-control-allow-origin") == "http://localhost:1420"

        snap = client.get("/api/observability/metrics").json()
        assert snap["traffic"]["totalRequests"] == 0
        assert snap["traffic"]["requestsPerMinute"] == 0
        assert snap["recentEvents"] == []


def test_http_metrics_errors_devices_and_events_filtering(test_settings: Settings, tmp_path) -> None:
    app = _make_app(test_settings, tmp_path)
    with TestClient(app) as client:
        r1 = client.get("/health/live", headers={"X-Device-Id": "device-alpha"})
        assert r1.status_code == 200

        r2 = client.get("/api/sessions", headers={"X-Device-Id": "device-alpha"})
        assert r2.status_code == 200

        r3 = client.get("/api/sessions/nonexistent-test-id", headers={"X-Device-Id": "device-beta"})
        assert r3.status_code == 404

        snap = client.get("/api/observability/metrics").json()
        assert snap["traffic"]["totalRequests"] == 3
        assert snap["traffic"]["httpRequests"] == 3
        assert snap["traffic"]["wsCommands"] == 0
        assert snap["traffic"]["requestsPerMinute"] == 3

        assert snap["errors"]["totalErrors"] == 1
        assert snap["errors"]["recentErrors"] == 1
        assert snap["errors"]["errorRatePercent"] == pytest.approx(33.33, abs=0.05)
        assert snap["errors"]["byStatus"] == {"404": 1}

        assert snap["latency"]["sampleCount"] == 3
        assert snap["latency"]["avgMs"] >= 0.0
        assert snap["latency"]["p95Ms"] >= snap["latency"]["p50Ms"]
        assert snap["latency"]["maxMs"] >= snap["latency"]["p95Ms"]

        assert snap["activeUsers"]["totalActive"] == 2
        assert snap["activeUsers"]["activeHttpDevices"] == 2
        device_ids = {d["id"] for d in snap["activeUsers"]["devices"]}
        assert device_ids == {"device-alpha", "device-beta"}

        # Newest first
        events = snap["recentEvents"]
        assert len(events) == 3
        assert events[0]["path"] == "/api/sessions/nonexistent-test-id"
        assert events[0]["isError"] is True
        assert events[0]["status"] == 404
        assert events[2]["path"] == "/health/live"

        # Events endpoint filtering
        err_resp = client.get("/api/observability/events?limit=10&errors_only=true").json()
        assert err_resp["totalRecorded"] == 3
        assert len(err_resp["events"]) == 1
        assert err_resp["events"][0]["status"] == 404


def test_unhandled_exception_recorded_as_500_and_reraised(test_settings: Settings, tmp_path) -> None:
    app = _make_app(test_settings, tmp_path)

    @app.get("/api/test-boom")
    async def _boom() -> dict[str, str]:
        raise RuntimeError("boom")

    with TestClient(app, raise_server_exceptions=False) as client:
        ok_resp = client.get("/health/live", headers={"Origin": "http://localhost:1420"})
        assert ok_resp.status_code == 200
        assert ok_resp.headers.get("access-control-allow-origin") == "http://localhost:1420"

        resp = client.get("/api/test-boom", headers={"Origin": "http://localhost:1420"})
        assert resp.status_code == 500

        snap = client.get("/api/observability/metrics").json()
        assert snap["errors"]["totalErrors"] == 1
        assert snap["errors"]["byStatus"]["500"] == 1
        assert snap["recentEvents"][0]["errorCode"] == "RuntimeError"


def test_ws_research_activity_and_errors_recorded(test_settings: Settings, tmp_path) -> None:
    app = _make_app(test_settings, tmp_path)
    with TestClient(app) as client:
        with client.websocket_connect("/ws/research", headers={"X-Device-Id": "ws-dev-1"}) as ws:
            snap_during = client.get("/api/observability/metrics").json()
            assert snap_during["activeUsers"]["connectedWsClients"] == 1

            ws.send_text(json.dumps({"type": "ping"}))
            pong = ws.receive_json()
            assert pong["type"] == "pong"

            ws.send_text("not-valid-json")
            err = ws.receive_json()
            assert err["type"] == "error"
            assert err["payload"]["code"] == "INVALID_COMMAND"

        snap_after = client.get("/api/observability/metrics").json()
        assert snap_after["activeUsers"]["connectedWsClients"] == 0
        assert snap_after["traffic"]["wsCommands"] == 2
        assert snap_after["errors"]["totalErrors"] == 1
        assert snap_after["errors"]["byStatus"]["INVALID_COMMAND"] == 1


def test_ws_observability_initial_snapshot_and_live_event_push(test_settings: Settings, tmp_path) -> None:
    app = _make_app(test_settings, tmp_path)
    with TestClient(app) as client:
        with client.websocket_connect("/ws/observability") as obs_ws:
            initial = obs_ws.receive_json()
            assert initial["type"] == "metrics_snapshot"
            assert initial["data"]["traffic"]["totalRequests"] == 0

            # Trigger an app HTTP request while /ws/observability is connected
            assert client.get("/health/live").status_code == 200

            pushed = obs_ws.receive_json()
            assert pushed["type"] == "event"
            assert pushed["event"]["path"] == "/health/live"
            assert pushed["metrics"]["traffic"]["totalRequests"] == 1


def test_observability_html_dashboard_served(test_settings: Settings, tmp_path) -> None:
    app = _make_app(test_settings, tmp_path)
    with TestClient(app) as client:
        resp = client.get("/observability")
        assert resp.status_code == 200
        assert "text/html" in resp.headers["content-type"]
        html = resp.text
        assert "DICE Backend Observability" in html
        assert "/ws/observability" in html
        assert "/api/observability/metrics" in html
        assert "https://cdn." not in html


def test_collector_percentile_calculations() -> None:
    collector = ObservabilityCollector()
    empty = collector.snapshot()
    assert empty["latency"]["p50Ms"] == 0.0
    assert empty["latency"]["p95Ms"] == 0.0
    assert empty["latency"]["p99Ms"] == 0.0

    for val in [10.0, 20.0, 30.0, 40.0, 50.0]:
        collector.record_http(
            method="GET",
            path="/health/live",
            route="/health/live",
            status_code=200,
            latency_ms=val,
            user_id="local",
            device_id="dev-1",
        )

    snap = collector.snapshot()
    assert snap["latency"]["sampleCount"] == 5
    assert snap["latency"]["avgMs"] == 30.0
    assert snap["latency"]["p50Ms"] == 30.0
    assert snap["latency"]["p95Ms"] == 48.0
    assert snap["latency"]["p99Ms"] == 49.6
    assert snap["latency"]["maxMs"] == 50.0
