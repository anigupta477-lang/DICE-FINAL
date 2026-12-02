"""Tests for read-only saved session list/load endpoints."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def _client(tmp_path: Path) -> tuple[TestClient, Path]:
    sessions = tmp_path / "sessions"
    settings = Settings(
        _env_file=None,
        dice_llm_provider="ollama",
        ollama_base_url="http://127.0.0.1:11434",
        ollama_model="test-model",
        ollama_max_retries=0,
        dice_research_engine_mode="mock",
        dice_sessions_dir=str(sessions),
        dice_logbook_path=str(tmp_path / "logbook.jsonl"),
    )
    return TestClient(create_app(settings=settings)), sessions


def _write(sessions: Path, name: str, **overrides) -> None:
    data = {
        "requestId": name,
        "query": f"query {name}",
        "mode": "text",
        "state": "completed",
        "createdAt": "2026-01-01T00:00:00Z",
        "updatedAt": "2026-01-02T00:00:00Z",
        "activeSourceId": None,
        "sources": [
            {"id": "s1", "url": "https://a.example/x", "title": "A", "order": 1, "status": "reviewed"}
        ],
        "highlights": [
            {
                "id": "h1", "requestId": name, "sourceId": "s1", "sourceTitle": "A",
                "sourceUrl": "https://a.example/x", "passage": "quote", "capturedAt": "t",
            }
        ],
        "notes": [],
        "citations": [],
        "validation": {"status": "passed", "passed": True, "notes": "ok", "issues": []},
        "error": None,
    }
    data.update(overrides)
    (sessions / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")


def test_list_sorted_with_counts_and_skips_corrupt(tmp_path: Path) -> None:
    client, sessions = _client(tmp_path)
    _write(sessions, "old", updatedAt="2026-01-01T00:00:00Z")
    _write(sessions, "new", updatedAt="2026-03-01T00:00:00Z")
    (sessions / "bad.json").write_text("{not json", encoding="utf-8")
    (sessions / "list.json").write_text("[1, 2]", encoding="utf-8")
    (sessions / ".tmp.json").write_text("{}", encoding="utf-8")

    res = client.get("/api/sessions")
    assert res.status_code == 200
    items = res.json()["sessions"]
    assert [i["id"] for i in items] == ["new", "old"]
    first = items[0]
    assert first["query"] == "query new"
    assert first["state"] == "completed"
    assert first["source"] == "text"
    assert (first["sourceCount"], first["highlightCount"], first["noteCount"]) == (1, 1, 0)
    assert str(tmp_path) not in res.text


def test_list_limit_is_bounded(tmp_path: Path) -> None:
    client, sessions = _client(tmp_path)
    for i in range(5):
        _write(sessions, f"s{i}", updatedAt=f"2026-01-0{i + 1}T00:00:00Z")
    assert len(client.get("/api/sessions?limit=2").json()["sessions"]) == 2
    assert len(client.get("/api/sessions?limit=0").json()["sessions"]) == 1
    assert len(client.get("/api/sessions?limit=99999").json()["sessions"]) == 5


def test_get_session_returns_normalized_payload(tmp_path: Path) -> None:
    client, sessions = _client(tmp_path)
    _write(sessions, "req-1", state="bogus", highlights=["junk", {"id": 1}])
    res = client.get("/api/sessions/req-1")
    assert res.status_code == 200
    body = res.json()
    assert body["requestId"] == "req-1"
    assert body["state"] == "completed"
    assert body["highlights"] == []
    assert body["sources"][0]["title"] == "A"
    assert body["validationStatus"] == "passed"
    assert body["synthesisDisabled"] is True


def test_get_session_missing_and_corrupt(tmp_path: Path) -> None:
    client, sessions = _client(tmp_path)
    (sessions / "broken.json").write_text("{oops", encoding="utf-8")
    missing = client.get("/api/sessions/nope")
    assert missing.status_code == 404
    assert missing.json()["code"] == "SESSION_NOT_FOUND"
    broken = client.get("/api/sessions/broken")
    assert broken.status_code == 422
    assert broken.json()["code"] == "SESSION_CORRUPT"
    for res in (missing, broken):
        assert set(res.json()) == {"code", "message"}
        assert str(tmp_path) not in res.text
        assert "Traceback" not in res.text and "JSONDecodeError" not in res.text


@pytest.mark.parametrize(
    "bad_id",
    ["..", "%2e%2e", "..%2fsecret", "%2e%2e%2fsecret", "a%5cb", ".hidden", "a..b", "x" * 200, "a b"],
)
def test_get_session_rejects_traversal_ids(tmp_path: Path, bad_id: str) -> None:
    client, sessions = _client(tmp_path)
    (tmp_path / "secret.json").write_text('{"query": "secret"}', encoding="utf-8")
    res = client.get(f"/api/sessions/{bad_id}")
    assert res.status_code in (400, 404)
    assert "secret" not in res.text.lower() or res.status_code == 404
    if res.status_code == 400:
        assert res.json()["code"] == "INVALID_SESSION_ID"


def test_symlink_session_not_followed(tmp_path: Path) -> None:
    client, sessions = _client(tmp_path)
    outside = tmp_path / "outside.json"
    outside.write_text('{"query": "leak"}', encoding="utf-8")
    (sessions / "link.json").symlink_to(outside)
    assert client.get("/api/sessions/link").status_code == 404
    assert client.get("/api/sessions").json()["sessions"] == []


def test_foreign_origin_is_rejected_and_allowed_origin_accepted(tmp_path: Path) -> None:
    client, sessions = _client(tmp_path)
    _write(sessions, "req-1")
    evil = {"Origin": "https://evil.example"}
    assert client.get("/api/sessions", headers=evil).status_code == 403
    assert client.get("/api/sessions/req-1", headers=evil).status_code == 403
    ok = client.get("/api/sessions", headers={"Origin": "http://localhost:1420"})
    assert ok.status_code == 200
    assert "evil" not in ok.headers.get("access-control-allow-origin", "")


def test_sessions_endpoints_do_not_modify_files(tmp_path: Path) -> None:
    client, sessions = _client(tmp_path)
    _write(sessions, "req-1")
    before = {p.name: p.read_bytes() for p in sessions.iterdir()}
    client.get("/api/sessions")
    client.get("/api/sessions/req-1")
    assert {p.name: p.read_bytes() for p in sessions.iterdir()} == before


def test_sessions_endpoints_reject_disallowed_origin_and_do_not_leak_secrets(tmp_path):
    cfg = Settings(
        dice_auth_required=False,
        dice_sessions_dir=str(tmp_path / "sessions"),
        dice_logbook_path=str(tmp_path / "logbook.jsonl"),
    )
    app = create_app(settings=cfg)
    headers = {"Origin": "https://evil.example"}
    with TestClient(app) as client:
        list_resp = client.get("/api/sessions", headers=headers)
        detail_resp = client.get("/api/sessions/req-1", headers=headers)
    for resp in (list_resp, detail_resp):
        assert resp.status_code == 403
        assert resp.json()["code"] == "ORIGIN_NOT_ALLOWED"
        assert "xi-api-key" not in resp.text
        assert "Authorization" not in resp.text
        assert "ValidationError" not in resp.text
