"""Tests for sidecar/browser_sidecar.py."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

_SIDECAR_DIR = Path(__file__).resolve().parent.parent
if str(_SIDECAR_DIR) not in sys.path:
    sys.path.insert(0, str(_SIDECAR_DIR))

import browser_sidecar  # noqa: E402
from research.errors import ResearchEngineStageError  # noqa: E402
from research.models import CapturedSelection, OpenedPage  # noqa: E402


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.delenv("DICE_SIDECAR_TOKEN", raising=False)
    app = browser_sidecar.create_app()
    with TestClient(app) as test_client:
        yield test_client


def test_health_no_token_required(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DICE_SIDECAR_TOKEN", "secret-token-123")
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {
        "status": "healthy",
        "service": "dice-browser-sidecar",
        "browserActive": False,
    }


def test_token_auth_enforcement(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DICE_SIDECAR_TOKEN", "secret-token-123")

    for path in ("/browser/open", "/browser/capture-selection", "/browser/close"):
        payload = {"url": "https://example.com"} if path == "/browser/open" else None
        missing_resp = client.post(path, json=payload)
        assert missing_resp.status_code == 401
        assert missing_resp.json()["code"] == "UNAUTHORIZED"

        wrong_resp = client.post(
            path,
            json=payload,
            headers={"X-Sidecar-Token": "wrong-token"},
        )
        assert wrong_resp.status_code == 401
        assert wrong_resp.json()["code"] == "UNAUTHORIZED"

    ok_resp = client.post(
        "/browser/close",
        headers={"X-Sidecar-Token": "secret-token-123"},
    )
    assert ok_resp.status_code == 200
    assert ok_resp.json() == {"status": "closed", "browserActive": False}


def test_cors_strict_origins(client: TestClient) -> None:
    allowed = client.options(
        "/browser/close",
        headers={
            "Origin": "http://localhost:1420",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert allowed.headers.get("access-control-allow-origin") == "http://localhost:1420"

    tauri_allowed = client.options(
        "/browser/close",
        headers={
            "Origin": "tauri://localhost",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert tauri_allowed.headers.get("access-control-allow-origin") == "tauri://localhost"

    disallowed = client.options(
        "/browser/close",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert "access-control-allow-origin" not in disallowed.headers


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1:8000/health",
        "http://localhost:1420/",
        "http://169.254.169.254/latest/meta-data/",
        "file:///etc/passwd",
        "http://10.0.0.1/admin",
    ],
)
def test_ssrf_rejection_blocks_before_browser_launch(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    bad_url: str,
) -> None:
    session_ctor = MagicMock()
    monkeypatch.setattr(browser_sidecar, "ResearchBrowserSession", session_ctor)

    resp = client.post("/browser/open", json={"url": bad_url})
    assert resp.status_code == 400
    body = resp.json()
    assert body["code"] == "URL_REJECTED"
    assert body["message"]
    session_ctor.assert_not_called()


def test_open_capture_close_lifecycle(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DICE_SIDECAR_TOKEN", "test-tok")
    # Avoid real DNS resolution in unit tests for example.com
    monkeypatch.setattr(browser_sidecar, "validate_url", lambda url, allow_private=False: (True, None))

    mock_session = MagicMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.close = AsyncMock()
    mock_session.open_source = AsyncMock(
        return_value=OpenedPage(
            requested_url="https://example.com/article",
            final_url="https://example.com/article",
            title="Example Article",
            status_code=200,
        )
    )
    mock_session.capture_selection = AsyncMock(
        return_value=CapturedSelection(
            passage="Selected text from the article.",
            start_offset=10,
            end_offset=41,
            heading_path=["Introduction", "Key Findings"],
            highlight_method="css-highlights",
        )
    )

    captured_configs = []

    def fake_session_factory(config):
        captured_configs.append(config)
        return mock_session

    monkeypatch.setattr(browser_sidecar, "ResearchBrowserSession", fake_session_factory)

    headers = {"X-Sidecar-Token": "test-tok"}
    app = browser_sidecar.create_app()
    with TestClient(app) as test_client:
        # Initially inactive
        assert test_client.get("/health").json()["browserActive"] is False

        # Capture before open -> NO_ACTIVE_PAGE
        no_page = test_client.post("/browser/capture-selection", headers=headers)
        assert no_page.status_code == 409
        assert no_page.json()["code"] == "NO_ACTIVE_PAGE"

        # Open URL
        opened = test_client.post(
            "/browser/open",
            json={"url": "https://example.com/article"},
            headers=headers,
        )
        assert opened.status_code == 200
        assert opened.json() == {
            "requestedUrl": "https://example.com/article",
            "finalUrl": "https://example.com/article",
            "title": "Example Article",
            "statusCode": 200,
        }
        assert len(captured_configs) == 1
        assert captured_configs[0].headless is False
        assert test_client.get("/health").json()["browserActive"] is True

        # Capture selection
        captured = test_client.post("/browser/capture-selection", headers=headers)
        assert captured.status_code == 200
        assert captured.json() == {
            "passage": "Selected text from the article.",
            "startOffset": 10,
            "endOffset": 41,
            "headingPath": ["Introduction", "Key Findings"],
        }

        # Empty selection -> 422 EMPTY_SELECTION
        mock_session.capture_selection.side_effect = ResearchEngineStageError("EMPTY_SELECTION")
        empty_sel = test_client.post("/browser/capture-selection", headers=headers)
        assert empty_sel.status_code == 422
        assert empty_sel.json()["code"] == "EMPTY_SELECTION"

        # Navigation timeout -> 504 NAV_TIMEOUT
        mock_session.open_source.side_effect = ResearchEngineStageError("NAV_TIMEOUT")
        timeout_resp = test_client.post(
            "/browser/open",
            json={"url": "https://example.com/slow"},
            headers=headers,
        )
        assert timeout_resp.status_code == 504
        assert timeout_resp.json()["code"] == "NAV_TIMEOUT"

        # Close
        closed = test_client.post("/browser/close", headers=headers)
        assert closed.status_code == 200
        assert closed.json() == {"status": "closed", "browserActive": False}
        mock_session.close.assert_awaited_once()
        assert test_client.get("/health").json()["browserActive"] is False


def test_lifespan_closes_open_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DICE_SIDECAR_TOKEN", raising=False)
    monkeypatch.setattr(browser_sidecar, "validate_url", lambda url, allow_private=False: (True, None))

    mock_session = MagicMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.close = AsyncMock()
    mock_session.open_source = AsyncMock(
        return_value=OpenedPage(
            requested_url="https://example.com",
            final_url="https://example.com",
            title="Example",
            status_code=200,
        )
    )
    monkeypatch.setattr(browser_sidecar, "ResearchBrowserSession", lambda _cfg: mock_session)

    app = browser_sidecar.create_app()
    with TestClient(app) as test_client:
        resp = test_client.post("/browser/open", json={"url": "https://example.com"})
        assert resp.status_code == 200

    mock_session.close.assert_awaited_once()


def _open_app(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("DICE_SIDECAR_TOKEN", raising=False)
    monkeypatch.setattr(browser_sidecar, "validate_url", lambda url, allow_private=False: (True, None))
    return browser_sidecar.create_app()


def test_open_enter_failure_closes_local_session(monkeypatch: pytest.MonkeyPatch) -> None:
    bad = MagicMock()
    bad.__aenter__ = AsyncMock(side_effect=RuntimeError("launch boom"))
    bad.close = AsyncMock()
    monkeypatch.setattr(browser_sidecar, "ResearchBrowserSession", lambda config: bad)
    with TestClient(_open_app(monkeypatch)) as c:
        resp = c.post("/browser/open", json={"url": "https://example.com/a"})
        assert resp.json()["code"] == "NAV_FAILED"
        assert c.get("/health").json()["browserActive"] is False
    bad.close.assert_awaited()


def test_open_unexpected_error_keeps_preexisting_session(monkeypatch: pytest.MonkeyPatch) -> None:
    sess = MagicMock()
    sess.__aenter__ = AsyncMock(return_value=sess)
    sess.close = AsyncMock()
    ok = OpenedPage(
        requested_url="https://example.com/a", final_url="https://example.com/a", title="t", status_code=200
    )
    sess.open_source = AsyncMock(side_effect=[ok, RuntimeError("unexpected")])
    monkeypatch.setattr(browser_sidecar, "ResearchBrowserSession", lambda config: sess)
    with TestClient(_open_app(monkeypatch)) as c:
        assert c.post("/browser/open", json={"url": "https://example.com/a"}).status_code == 200
        assert c.post("/browser/open", json={"url": "https://example.com/b"}).json()["code"] == "NAV_FAILED"
        assert c.get("/health").json()["browserActive"] is True
        sess.close.assert_not_awaited()


def test_open_unexpected_error_closes_session_created_by_call(monkeypatch: pytest.MonkeyPatch) -> None:
    sess = MagicMock()
    sess.__aenter__ = AsyncMock(return_value=sess)
    sess.close = AsyncMock()
    sess.open_source = AsyncMock(side_effect=RuntimeError("unexpected"))
    monkeypatch.setattr(browser_sidecar, "ResearchBrowserSession", lambda config: sess)
    with TestClient(_open_app(monkeypatch)) as c:
        assert c.post("/browser/open", json={"url": "https://example.com/a"}).json()["code"] == "NAV_FAILED"
        assert c.get("/health").json()["browserActive"] is False
    sess.close.assert_awaited()
