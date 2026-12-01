"""Unit tests for PostgresSessionStore (mocked pool) and multi-user SessionStore."""

from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from app.models.jobs import JobRecord
from app.models.research import HighlightItem, SourceItem
from app.storage.base import SessionStoreProtocol
from app.storage.postgres_store import PostgresSessionStore
from app.storage.session_store import SessionInvalidIdError, SessionNotFoundError, SessionStore


class _FakeDatabase:
    def __init__(self) -> None:
        self.sessions: dict[str, dict[str, Any]] = {}
        self.events: dict[tuple[str, int], dict[str, Any]] = {}
        self.commands: dict[tuple[str, str], dict[str, Any]] = {}
        self.healthy = True


class _FakeCursor:
    def __init__(self, db: _FakeDatabase) -> None:
        self._db = db
        self._rows: list[tuple[Any, ...]] = []

    def __enter__(self) -> _FakeCursor:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        normalized = " ".join(sql.split())
        if normalized == "SELECT 1":
            if not self._db.healthy:
                raise RuntimeError("db down")
            self._rows = [(1,)]
            return

        if normalized.startswith("INSERT INTO research_sessions"):
            (
                request_id,
                user_id,
                query,
                mode,
                state,
                active_source_id,
                sources_json,
                highlights_json,
                notes_json,
                citations_json,
                validation_json,
                error,
                last_event_seq,
                created_at,
                updated_at,
            ) = params
            now_iso = datetime.now(timezone.utc).isoformat()
            existing = self._db.sessions.get(request_id)
            prev_seq = existing["last_event_seq"] if existing else 0
            self._db.sessions[request_id] = {
                "request_id": request_id,
                "user_id": existing["user_id"] if existing else user_id,
                "query": query,
                "mode": mode,
                "state": state,
                "active_source_id": active_source_id,
                "sources": json.loads(sources_json),
                "highlights": json.loads(highlights_json),
                "notes": json.loads(notes_json),
                "citations": json.loads(citations_json),
                "validation": json.loads(validation_json),
                "error": error,
                "last_event_seq": max(prev_seq, int(last_event_seq)),
                "created_at": existing["created_at"] if existing else (created_at or now_iso),
                "updated_at": updated_at or now_iso,
            }
            self._rows = []
            return

        if "FROM research_sessions WHERE request_id = %s AND user_id = %s" in normalized:
            req_id, uid = params
            row = self._db.sessions.get(req_id)
            self._rows = [self._session_tuple(row)] if row and row["user_id"] == uid else []
            return

        if "FROM research_sessions WHERE request_id = %s" in normalized:
            (req_id,) = params
            row = self._db.sessions.get(req_id)
            self._rows = [self._session_tuple(row)] if row else []
            return

        if "FROM research_sessions WHERE user_id = %s ORDER BY updated_at DESC LIMIT %s" in normalized:
            uid, limit = params
            matching = [r for r in self._db.sessions.values() if r["user_id"] == uid]
            matching.sort(key=lambda r: r["updated_at"], reverse=True)
            self._rows = [self._summary_tuple(r) for r in matching[:limit]]
            return

        if "FROM research_sessions ORDER BY updated_at DESC LIMIT %s" in normalized:
            (limit,) = params
            matching = list(self._db.sessions.values())
            matching.sort(key=lambda r: r["updated_at"], reverse=True)
            self._rows = [self._summary_tuple(r) for r in matching[:limit]]
            return

        if "WHERE state IN ('discovering', 'awaiting_review', 'reviewing')" in normalized:
            matching = [
                r for r in self._db.sessions.values()
                if r["state"] in {"discovering", "awaiting_review", "reviewing"}
            ]
            matching.sort(key=lambda r: r["updated_at"], reverse=True)
            self._rows = [self._session_tuple(r) for r in matching]
            return

        if normalized.startswith("INSERT INTO research_events"):
            req_id, uid, seq, event_type, payload_json = params
            key = (req_id, int(seq))
            if key not in self._db.events:
                self._db.events[key] = {
                    "request_id": req_id,
                    "user_id": uid,
                    "seq": int(seq),
                    "event_type": event_type,
                    "payload": json.loads(payload_json),
                    "created_at": datetime.now(timezone.utc).isoformat(),
                }
            self._rows = []
            return

        if normalized.startswith("UPDATE research_sessions SET last_event_seq"):
            seq, req_id, uid = params
            row = self._db.sessions.get(req_id)
            if row and row["user_id"] == uid:
                row["last_event_seq"] = max(row["last_event_seq"], int(seq))
            self._rows = []
            return

        if "FROM research_events WHERE request_id = %s AND user_id = %s AND seq > %s" in normalized:
            req_id, uid, after_seq = params
            matching = [
                e for e in self._db.events.values()
                if e["request_id"] == req_id and e["user_id"] == uid and e["seq"] > int(after_seq)
            ]
            matching.sort(key=lambda e: e["seq"])
            self._rows = [
                (e["seq"], e["event_type"], e["payload"], e["created_at"])
                for e in matching
            ]
            return

        if normalized.startswith("INSERT INTO processed_commands"):
            uid, cid, req_id, cmd_type, resp_json = params
            key = (uid, cid)
            if key in self._db.commands:
                self._rows = []
            else:
                self._db.commands[key] = {
                    "user_id": uid,
                    "command_id": cid,
                    "request_id": req_id,
                    "command_type": cmd_type,
                    "response_payload": json.loads(resp_json) if resp_json is not None else None,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                }
                self._rows = [(cid,)]
            return

        if "FROM processed_commands WHERE user_id = %s AND command_id = %s" in normalized:
            uid, cid = params
            entry = self._db.commands.get((uid, cid))
            if entry is None:
                self._rows = []
            else:
                self._rows = [
                    (
                        entry["user_id"],
                        entry["command_id"],
                        entry["request_id"],
                        entry["command_type"],
                        entry["response_payload"],
                        entry["created_at"],
                    )
                ]
            return

        raise AssertionError(f"Unhandled SQL in fake cursor: {normalized}")

    @staticmethod
    def _session_tuple(r: dict[str, Any]) -> tuple[Any, ...]:
        return (
            r["request_id"],
            r["user_id"],
            r["query"],
            r["mode"],
            r["state"],
            r["active_source_id"],
            r["sources"],
            r["highlights"],
            r["notes"],
            r["citations"],
            r["validation"],
            r["error"],
            r["last_event_seq"],
            r["created_at"],
            r["updated_at"],
        )

    @staticmethod
    def _summary_tuple(r: dict[str, Any]) -> tuple[Any, ...]:
        return (
            r["request_id"],
            r["query"],
            r["mode"],
            r["state"],
            r["sources"],
            r["highlights"],
            r["notes"],
            r["created_at"],
            r["updated_at"],
        )

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)


class _FakeConnection:
    def __init__(self, db: _FakeDatabase) -> None:
        self._db = db

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self._db)

    def commit(self) -> None:
        return None


class _FakePool:
    def __init__(self, db: _FakeDatabase) -> None:
        self._db = db
        self.closed = False

    @contextmanager
    def connection(self):
        yield _FakeConnection(self._db)

    def close(self) -> None:
        self.closed = True


def _sample_job(request_id: str = "req-pg-1", state: str = "awaiting_review") -> JobRecord:
    return JobRecord(
        request_id=request_id,
        query="Postgres persistence",
        mode="text",
        state=state,  # type: ignore[arg-type]
        sources=[
            SourceItem(
                id="src-1",
                url="https://example.org/a",
                title="Example A",
                domain="example.org",
                order=1,
                status="queued",
            )
        ],
        highlights=[
            HighlightItem(
                id="hl-1",
                requestId=request_id,
                sourceId="src-1",
                sourceTitle="Example A",
                sourceUrl="https://example.org/a",
                passage="Verbatim quote.",
                capturedAt="2026-12-01T00:00:00Z",
            )
        ],
    )


def test_pool_factory_passes_pgbouncer_prepare_threshold() -> None:
    captured: dict[str, Any] = {}
    db = _FakeDatabase()
    fake_pool = _FakePool(db)

    def factory(**kwargs: Any) -> _FakePool:
        captured.update(kwargs)
        return fake_pool

    store = PostgresSessionStore("postgresql://user:pass@localhost/db", pool_factory=factory)
    assert isinstance(store, SessionStoreProtocol)
    assert captured["min_size"] == 1
    assert captured["max_size"] == 5
    assert captured["kwargs"] == {"prepare_threshold": None}
    store.close()
    assert fake_pool.closed is True


def test_postgres_store_requires_database_url_without_pool() -> None:
    with pytest.raises(ValueError):
        PostgresSessionStore("")


def test_postgres_store_crud_isolation_events_and_commands() -> None:
    db = _FakeDatabase()
    pool = _FakePool(db)
    store = PostgresSessionStore(pool=pool)

    job1 = _sample_job("req-u1", state="awaiting_review")
    job2 = _sample_job("req-u2", state="completed")
    store.save_job(job1, user_id="user-1")
    store.save_job(job2, user_id="user-2")

    assert store.load_job("req-u1", user_id="user-1") is not None
    assert store.load_job("req-u1", user_id="user-2") is None

    u1_sessions = store.list_sessions(user_id="user-1")
    assert [s["id"] for s in u1_sessions] == ["req-u1"]
    assert u1_sessions[0]["highlightCount"] == 1

    loaded = store.load_session("req-u1", user_id="user-1")
    assert loaded["requestId"] == "req-u1"
    assert loaded["synthesisDisabled"] is True
    with pytest.raises(SessionNotFoundError):
        store.load_session("req-u1", user_id="user-2")
    with pytest.raises(SessionInvalidIdError):
        store.load_session("../bad", user_id="user-1")

    active = store.list_active_jobs()
    assert [(uid, j.request_id) for uid, j in active] == [("user-1", "req-u1")]

    store.append_event("req-u1", user_id="user-1", seq=1, event_type="research.started", payload={"seq": 1})
    store.append_event("req-u1", user_id="user-1", seq=2, event_type="research.source_found", payload={"seq": 2})
    store.append_event("req-u1", user_id="user-1", seq=2, event_type="research.source_found", payload={"seq": 2})
    missed = store.list_events_since("req-u1", user_id="user-1", after_seq=1)
    assert len(missed) == 1
    assert missed[0]["seq"] == 2
    assert missed[0]["event_type"] == "research.source_found"

    assert store.record_processed_command(
        "user-1",
        "cmd-1",
        request_id="req-u1",
        command_type="save_highlight",
        response_payload={"ok": True},
    ) is True
    assert store.record_processed_command(
        "user-1",
        "cmd-1",
        request_id="req-u1",
        command_type="save_highlight",
        response_payload={"ok": True},
    ) is False
    cmd = store.get_processed_command("user-1", "cmd-1")
    assert cmd is not None
    assert cmd["response_payload"] == {"ok": True}

    assert store.check_health() == (True, None)
    db.healthy = False
    ok, err = store.check_health()
    assert ok is False
    assert err is not None

    store.close()
    assert pool.closed is False


def test_file_session_store_user_isolation_events_and_commands(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions")
    assert isinstance(store, SessionStoreProtocol)

    store.save_job(_sample_job("req-a", state="reviewing"), user_id="user-a")
    store.save_job(_sample_job("req-b", state="completed"), user_id="user-b")

    assert store.load_job("req-a", user_id="user-a") is not None
    assert store.load_job("req-a", user_id="user-b") is None
    assert [s["id"] for s in store.list_sessions(user_id="user-a")] == ["req-a"]
    with pytest.raises(SessionNotFoundError):
        store.load_session("req-a", user_id="user-b")

    active = store.list_active_jobs()
    assert [(uid, j.request_id) for uid, j in active] == [("user-a", "req-a")]

    store.append_event("req-a", user_id="user-a", seq=1, event_type="e1", payload={"seq": 1})
    store.append_event("req-a", user_id="user-a", seq=2, event_type="e2", payload={"seq": 2})
    assert [e["seq"] for e in store.list_events_since("req-a", user_id="user-a", after_seq=1)] == [2]

    assert store.record_processed_command(
        "user-a", "cmd-1", request_id="req-a", command_type="add_note", response_payload={"id": "n1"}
    ) is True
    assert store.record_processed_command(
        "user-a", "cmd-1", request_id="req-a", command_type="add_note"
    ) is False
    assert store.get_processed_command("user-a", "cmd-1")["response_payload"] == {"id": "n1"}
    assert store.check_health() == (True, None)
    store.close()
