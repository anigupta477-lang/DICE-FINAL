"""PostgreSQL (Supabase) persistence store using psycopg_pool."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import fields as dataclass_fields
from datetime import datetime
from typing import Any

from psycopg_pool import ConnectionPool

from app.models.jobs import JobRecord
from app.models.research import CitationItem, HighlightItem, NoteItem, SourceItem
from app.storage.session_store import (
    _MAX_ITEMS,
    _MAX_LIST_SCAN,
    _SOURCE_STATUSES,
    _STATES,
    _VALID_SESSION_ID_RE,
    _VALIDATION_STATUSES,
    SessionInvalidIdError,
    SessionNotFoundError,
    _serialize_highlight,
)

logger = logging.getLogger(__name__)

_SESSION_COLUMNS = (
    "request_id, user_id, query, mode, state, active_source_id, "
    "sources, highlights, notes, citations, validation, error, "
    "last_event_seq, created_at, updated_at"
)


def _iso_str(value: Any) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    return value if isinstance(value, str) else ""


def _decode_json(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return default
    return default


def _normalize_items(raw: Any, model: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return out
    for entry in raw[:_MAX_ITEMS]:
        if not isinstance(entry, dict):
            continue
        try:
            out.append(model.model_validate(entry).model_dump(exclude_none=True))
        except ValueError:
            continue
    return out


class PostgresSessionStore:
    """PostgreSQL-backed session, event, and command idempotency store."""

    def __init__(
        self,
        database_url: str = "",
        *,
        pool: Any | None = None,
        pool_factory: Callable[..., Any] | None = None,
        min_size: int = 1,
        max_size: int = 5,
    ) -> None:
        if pool is not None:
            self._pool = pool
            self._owns_pool = False
        elif pool_factory is not None:
            self._pool = pool_factory(
                conninfo=database_url,
                min_size=min_size,
                max_size=max_size,
                kwargs={"prepare_threshold": None},
            )
            self._owns_pool = True
        else:
            if not database_url.strip():
                raise ValueError("database_url is required for PostgresSessionStore")
            self._pool = ConnectionPool(
                conninfo=database_url,
                min_size=min_size,
                max_size=max_size,
                kwargs={"prepare_threshold": None},
            )
            self._owns_pool = True

    @staticmethod
    def _effective_user_id(job: JobRecord, user_id: str) -> str:
        if user_id and user_id != "local":
            return user_id
        job_uid = getattr(job, "user_id", "local")
        return job_uid if isinstance(job_uid, str) and job_uid else "local"

    @staticmethod
    def _row_to_job(row: tuple[Any, ...]) -> tuple[str, JobRecord]:
        (
            request_id,
            row_user_id,
            query,
            mode,
            state,
            active_source_id,
            sources_raw,
            highlights_raw,
            notes_raw,
            citations_raw,
            validation_raw,
            error,
            last_event_seq,
            created_at,
            updated_at,
        ) = row
        sources = _decode_json(sources_raw, [])
        highlights = _decode_json(highlights_raw, [])
        notes = _decode_json(notes_raw, [])
        citations = _decode_json(citations_raw, [])
        validation = _decode_json(validation_raw, {})
        if not isinstance(validation, dict):
            validation = {}

        uid_str = str(row_user_id) if row_user_id is not None else "local"
        kwargs: dict[str, Any] = {
            "request_id": str(request_id),
            "query": str(query),
            "mode": "voice" if mode == "voice" else "text",
            "state": state if state in _STATES else "completed",
            "created_at": _iso_str(created_at),
            "updated_at": _iso_str(updated_at),
            "active_source_id": active_source_id if isinstance(active_source_id, str) else None,
            "sources": [SourceItem.model_validate(s) for s in sources if isinstance(s, dict)],
            "highlights": [HighlightItem.model_validate(h) for h in highlights if isinstance(h, dict)],
            "notes": [NoteItem.model_validate(n) for n in notes if isinstance(n, dict)],
            "citations": [CitationItem.model_validate(c) for c in citations if isinstance(c, dict)],
            "validation_status": validation.get("status", "pending"),
            "validation_passed": validation.get("passed"),
            "validation_notes": validation.get("notes"),
            "validation_issues": list(validation.get("issues", [])),
            "error": error if isinstance(error, str) else None,
        }
        job_field_names = {f.name for f in dataclass_fields(JobRecord)}
        if "user_id" in job_field_names:
            kwargs["user_id"] = uid_str
        if "last_seq" in job_field_names:
            kwargs["last_seq"] = int(last_event_seq or 0)
        return uid_str, JobRecord(**kwargs)

    def save_job(self, job: JobRecord, *, user_id: str = "local") -> str:
        """Upsert a JobRecord snapshot into research_sessions."""
        effective_uid = self._effective_user_id(job, user_id)
        last_seq = int(getattr(job, "last_seq", 0) or 0)
        sources_json = json.dumps([s.model_dump(exclude_none=True) for s in job.sources])
        highlights_json = json.dumps([_serialize_highlight(h) for h in job.highlights])
        notes_json = json.dumps([n.model_dump(exclude_none=True) for n in job.notes])
        citations_json = json.dumps([c.model_dump(exclude_none=True) for c in job.citations])
        validation_json = json.dumps(
            {
                "status": job.validation_status,
                "passed": job.validation_passed,
                "notes": job.validation_notes,
                "issues": list(job.validation_issues),
            }
        )

        sql = """
            INSERT INTO research_sessions (
                request_id, user_id, query, mode, state, active_source_id,
                sources, highlights, notes, citations, validation, error,
                last_event_seq, created_at, updated_at
            ) VALUES (
                %s, %s, %s, %s, %s, %s,
                %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb, %s,
                %s,
                COALESCE(NULLIF(%s, '')::timestamptz, now()),
                COALESCE(NULLIF(%s, '')::timestamptz, now())
            )
            ON CONFLICT (request_id) DO UPDATE SET
                query = EXCLUDED.query,
                mode = EXCLUDED.mode,
                state = EXCLUDED.state,
                active_source_id = EXCLUDED.active_source_id,
                sources = EXCLUDED.sources,
                highlights = EXCLUDED.highlights,
                notes = EXCLUDED.notes,
                citations = EXCLUDED.citations,
                validation = EXCLUDED.validation,
                error = EXCLUDED.error,
                last_event_seq = GREATEST(research_sessions.last_event_seq, EXCLUDED.last_event_seq),
                updated_at = EXCLUDED.updated_at
        """
        params = (
            job.request_id,
            effective_uid,
            job.query,
            job.mode,
            job.state,
            job.active_source_id,
            sources_json,
            highlights_json,
            notes_json,
            citations_json,
            validation_json,
            job.error,
            last_seq,
            job.created_at or "",
            job.updated_at or "",
        )
        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
            conn.commit()
        return job.request_id

    def load_job(self, request_id: str, *, user_id: str | None = None) -> JobRecord | None:
        """Load a JobRecord from research_sessions, optionally scoped by user_id."""
        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                if user_id is not None:
                    cur.execute(
                        f"SELECT {_SESSION_COLUMNS} FROM research_sessions "
                        "WHERE request_id = %s AND user_id = %s",
                        (request_id, user_id),
                    )
                else:
                    cur.execute(
                        f"SELECT {_SESSION_COLUMNS} FROM research_sessions WHERE request_id = %s",
                        (request_id,),
                    )
                row = cur.fetchone()
        if row is None:
            return None
        _, job = self._row_to_job(row)
        return job

    def list_sessions(
        self,
        limit: int = 50,
        *,
        user_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return session summaries ordered newest first."""
        bounded = max(1, min(limit, _MAX_LIST_SCAN))
        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                if user_id is not None:
                    cur.execute(
                        "SELECT request_id, query, mode, state, sources, highlights, notes, "
                        "created_at, updated_at "
                        "FROM research_sessions WHERE user_id = %s "
                        "ORDER BY updated_at DESC LIMIT %s",
                        (user_id, bounded),
                    )
                else:
                    cur.execute(
                        "SELECT request_id, query, mode, state, sources, highlights, notes, "
                        "created_at, updated_at "
                        "FROM research_sessions ORDER BY updated_at DESC LIMIT %s",
                        (bounded,),
                    )
                rows = cur.fetchall()

        summaries: list[dict[str, Any]] = []
        for row in rows:
            req_id, query, mode, state, sources_raw, highlights_raw, notes_raw, created_at, updated_at = row
            sources = _decode_json(sources_raw, [])
            highlights = _decode_json(highlights_raw, [])
            notes = _decode_json(notes_raw, [])
            summaries.append(
                {
                    "id": str(req_id),
                    "query": (query if isinstance(query, str) else "")[:500],
                    "state": state if state in _STATES else "completed",
                    "createdAt": _iso_str(created_at),
                    "updatedAt": _iso_str(updated_at),
                    "source": "voice" if mode == "voice" else "text",
                    "sourceCount": min(len(sources), _MAX_ITEMS) if isinstance(sources, list) else 0,
                    "highlightCount": min(len(highlights), _MAX_ITEMS) if isinstance(highlights, list) else 0,
                    "noteCount": min(len(notes), _MAX_ITEMS) if isinstance(notes, list) else 0,
                }
            )
        return summaries

    def load_session(
        self,
        session_id: str,
        *,
        user_id: str | None = None,
    ) -> dict[str, Any]:
        """Return normalized camelCase session payload for a single session."""
        if (
            not isinstance(session_id, str)
            or not _VALID_SESSION_ID_RE.match(session_id)
            or ".." in session_id
        ):
            raise SessionInvalidIdError("invalid session id")

        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                if user_id is not None:
                    cur.execute(
                        f"SELECT {_SESSION_COLUMNS} FROM research_sessions "
                        "WHERE request_id = %s AND user_id = %s",
                        (session_id, user_id),
                    )
                else:
                    cur.execute(
                        f"SELECT {_SESSION_COLUMNS} FROM research_sessions WHERE request_id = %s",
                        (session_id,),
                    )
                row = cur.fetchone()
        if row is None:
            raise SessionNotFoundError("session not found")

        (
            request_id,
            _row_user_id,
            query,
            mode,
            state,
            active_source_id,
            sources_raw,
            highlights_raw,
            notes_raw,
            citations_raw,
            validation_raw,
            error,
            _last_event_seq,
            created_at,
            updated_at,
        ) = row

        sources = _normalize_items(_decode_json(sources_raw, []), SourceItem)
        for src in sources:
            if src.get("status") not in _SOURCE_STATUSES:
                src["status"] = "queued"
        validation = _decode_json(validation_raw, {})
        if not isinstance(validation, dict):
            validation = {}
        vstatus = validation.get("status")
        issues = validation.get("issues")
        passed = validation.get("passed")
        notes_val = validation.get("notes")

        return {
            "id": session_id,
            "requestId": str(request_id),
            "query": query if isinstance(query, str) else "",
            "mode": "voice" if mode == "voice" else "text",
            "state": state if state in _STATES else "completed",
            "createdAt": _iso_str(created_at),
            "updatedAt": _iso_str(updated_at),
            "activeSourceId": active_source_id if isinstance(active_source_id, str) else None,
            "sources": sources,
            "highlights": _normalize_items(_decode_json(highlights_raw, []), HighlightItem),
            "notes": _normalize_items(_decode_json(notes_raw, []), NoteItem),
            "citations": _normalize_items(_decode_json(citations_raw, []), CitationItem),
            "validationStatus": vstatus if vstatus in _VALIDATION_STATUSES else "pending",
            "validationNotes": notes_val if isinstance(notes_val, str) else None,
            "validationPassed": passed if isinstance(passed, bool) else None,
            "validationIssues": (
                [i for i in issues if isinstance(i, str)][:50]
                if isinstance(issues, list)
                else []
            ),
            "synthesisDisabled": True,
            "error": error if isinstance(error, str) else None,
        }

    def list_active_jobs(self) -> list[tuple[str, JobRecord]]:
        """Return (user_id, JobRecord) pairs for non-terminal sessions."""
        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"SELECT {_SESSION_COLUMNS} FROM research_sessions "
                    "WHERE state IN ('discovering', 'awaiting_review', 'reviewing') "
                    "ORDER BY updated_at DESC"
                )
                rows = cur.fetchall()
        return [self._row_to_job(row) for row in rows]

    def append_event(
        self,
        request_id: str,
        *,
        user_id: str,
        seq: int,
        event_type: str,
        payload: dict[str, Any],
    ) -> None:
        """Persist a sequenced event and advance last_event_seq."""
        payload_json = json.dumps(payload)
        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO research_events (request_id, user_id, seq, event_type, payload) "
                    "VALUES (%s, %s, %s, %s, %s::jsonb) "
                    "ON CONFLICT (request_id, seq) DO NOTHING",
                    (request_id, user_id, seq, event_type, payload_json),
                )
                cur.execute(
                    "UPDATE research_sessions "
                    "SET last_event_seq = GREATEST(last_event_seq, %s), updated_at = now() "
                    "WHERE request_id = %s AND user_id = %s",
                    (seq, request_id, user_id),
                )
            conn.commit()

    def list_events_since(
        self,
        request_id: str,
        *,
        user_id: str,
        after_seq: int,
    ) -> list[dict[str, Any]]:
        """Return persisted events with seq > after_seq ordered by seq ASC."""
        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT seq, event_type, payload, created_at "
                    "FROM research_events "
                    "WHERE request_id = %s AND user_id = %s AND seq > %s "
                    "ORDER BY seq ASC",
                    (request_id, user_id, after_seq),
                )
                rows = cur.fetchall()
        return [
            {
                "seq": int(seq),
                "event_type": str(event_type),
                "payload": _decode_json(payload, {}),
                "created_at": _iso_str(created_at),
            }
            for seq, event_type, payload, created_at in rows
        ]

    def get_processed_command(
        self,
        user_id: str,
        command_id: str,
    ) -> dict[str, Any] | None:
        """Return stored command metadata if command_id was already processed."""
        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT user_id, command_id, request_id, command_type, response_payload, created_at "
                    "FROM processed_commands WHERE user_id = %s AND command_id = %s",
                    (user_id, command_id),
                )
                row = cur.fetchone()
        if row is None:
            return None
        uid, cid, req_id, cmd_type, resp_payload, created_at = row
        return {
            "user_id": str(uid),
            "command_id": str(cid),
            "request_id": req_id if isinstance(req_id, str) else None,
            "command_type": str(cmd_type),
            "response_payload": _decode_json(resp_payload, None),
            "created_at": _iso_str(created_at),
        }

    def record_processed_command(
        self,
        user_id: str,
        command_id: str,
        *,
        request_id: str | None,
        command_type: str,
        response_payload: dict[str, Any] | None = None,
    ) -> bool:
        """Record a processed command idempotently; returns True if newly inserted."""
        resp_json = json.dumps(response_payload) if response_payload is not None else None
        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO processed_commands "
                    "(user_id, command_id, request_id, command_type, response_payload) "
                    "VALUES (%s, %s, %s, %s, %s::jsonb) "
                    "ON CONFLICT (user_id, command_id) DO NOTHING "
                    "RETURNING command_id",
                    (user_id, command_id, request_id, command_type, resp_json),
                )
                inserted = cur.fetchone() is not None
            conn.commit()
        return inserted

    def check_health(self) -> tuple[bool, str | None]:
        """Run a lightweight SELECT 1 against PostgreSQL."""
        try:
            with self._pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1")
                    cur.fetchone()
            return True, None
        except Exception as exc:
            logger.warning("Postgres health check failed: %s", exc)
            return False, str(exc)

    def close(self) -> None:
        """Close the underlying connection pool if owned."""
        if self._owns_pool and self._pool is not None and hasattr(self._pool, "close"):
            self._pool.close()
