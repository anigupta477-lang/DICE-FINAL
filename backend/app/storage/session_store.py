"""Minimal atomic JSON session store for human-in-the-loop research sessions."""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
from dataclasses import fields as dataclass_fields
from pathlib import Path
from typing import Any

from app.models.events import utc_now_iso
from app.models.jobs import JobRecord
from app.models.research import CitationItem, HighlightItem, NoteItem, SourceItem

_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9._-]+")
_VALID_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_MAX_SESSION_BYTES = 5 * 1024 * 1024
_MAX_LIST_SCAN = 500
_MAX_ITEMS = 500
_ACTIVE_STATES = {"discovering", "awaiting_review", "reviewing"}
_STATES = {
    "idle", "discovering", "awaiting_review", "reviewing",
    "completed", "failed", "cancelled",
}
_VALIDATION_STATUSES = {"pending", "running", "passed", "flagged", "failed"}
_SOURCE_STATUSES = {"queued", "reviewing", "reviewed", "skipped", "failed"}

logger = logging.getLogger(__name__)


class SessionStoreError(Exception):
    """Base class; messages are generic and never contain paths."""


class SessionInvalidIdError(SessionStoreError):
    pass


class SessionNotFoundError(SessionStoreError):
    pass


class SessionCorruptError(SessionStoreError):
    pass


def _sanitize_request_id(request_id: str) -> str:
    cleaned = _SAFE_ID_RE.sub("_", request_id.strip())
    cleaned = cleaned.strip("._")
    return cleaned or "session"


def _serialize_highlight(highlight: HighlightItem) -> dict[str, Any]:
    data = highlight.model_dump(exclude_none=True)
    if highlight.start_offset is not None:
        data["start_offset"] = highlight.start_offset
    if highlight.end_offset is not None:
        data["end_offset"] = highlight.end_offset
    if highlight.heading_path is not None:
        data["heading_path"] = highlight.heading_path
    return data


class SessionStore:
    """Atomic file-per-session JSON store (no database required)."""

    def __init__(self, base_dir: str | Path) -> None:
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._events: dict[tuple[str, str], dict[int, dict[str, Any]]] = {}
        self._commands: dict[tuple[str, str], dict[str, Any]] = {}

    def session_path(self, request_id: str) -> Path:
        return self.base_dir / f"{_sanitize_request_id(request_id)}.json"

    @staticmethod
    def _effective_user_id(user_id: str | None) -> str:
        return user_id if user_id else "local"

    @staticmethod
    def _matches_user(data: dict[str, Any], user_id: str | None) -> bool:
        if user_id is None or user_id == "local":
            return True
        owner = data.get("userId")
        return isinstance(owner, str) and owner == user_id

    def save_job(self, job: JobRecord, *, user_id: str = "local") -> Path:
        """Atomically persist a JobRecord snapshot to disk."""
        job_user_id = getattr(job, "user_id", "local")
        effective_user_id = user_id if user_id != "local" else (job_user_id or "local")
        last_seq = int(getattr(job, "last_seq", 0) or 0)
        payload: dict[str, Any] = {
            "requestId": job.request_id,
            "userId": effective_user_id,
            "query": job.query,
            "mode": job.mode,
            "state": job.state,
            "createdAt": job.created_at,
            "updatedAt": job.updated_at,
            "activeSourceId": job.active_source_id,
            "sources": [s.model_dump(exclude_none=True) for s in job.sources],
            "highlights": [_serialize_highlight(h) for h in job.highlights],
            "notes": [n.model_dump(exclude_none=True) for n in job.notes],
            "citations": [c.model_dump(exclude_none=True) for c in job.citations],
            "validation": {
                "status": job.validation_status,
                "passed": job.validation_passed,
                "notes": job.validation_notes,
                "issues": list(job.validation_issues),
            },
            "lastEventSeq": last_seq,
            "synthesisDisabled": True,
            "error": job.error,
        }
        return self.save_raw(job.request_id, payload)

    def save_raw(self, request_id: str, payload: dict[str, Any]) -> Path:
        """Atomically write a JSON payload to the session file."""
        self.base_dir.mkdir(parents=True, exist_ok=True)
        target = self.session_path(request_id)
        serialized = json.dumps(payload, indent=2, ensure_ascii=False)

        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.base_dir),
            prefix=f".{target.stem}.",
            suffix=".tmp",
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(serialized)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, target)
        except Exception:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            raise
        return target

    def load_raw(self, request_id: str) -> dict[str, Any] | None:
        """Load raw session JSON if present."""
        target = self.session_path(request_id)
        if not target.exists():
            return None
        with target.open("r", encoding="utf-8") as fh:
            return json.load(fh)

    @staticmethod
    def _build_job_from_dict(data: dict[str, Any]) -> JobRecord:
        validation = data.get("validation") or {}
        kwargs: dict[str, Any] = {
            "request_id": data["requestId"],
            "query": data["query"],
            "mode": data.get("mode", "text"),
            "state": data.get("state", "completed"),
            "created_at": data.get("createdAt", ""),
            "updated_at": data.get("updatedAt", ""),
            "active_source_id": data.get("activeSourceId"),
            "sources": [SourceItem.model_validate(s) for s in data.get("sources", [])],
            "highlights": [HighlightItem.model_validate(h) for h in data.get("highlights", [])],
            "notes": [NoteItem.model_validate(n) for n in data.get("notes", [])],
            "citations": [CitationItem.model_validate(c) for c in data.get("citations", [])],
            "validation_status": validation.get("status", "pending"),
            "validation_passed": validation.get("passed"),
            "validation_notes": validation.get("notes"),
            "validation_issues": list(validation.get("issues", [])),
            "error": data.get("error"),
        }
        job_field_names = {f.name for f in dataclass_fields(JobRecord)}
        if "user_id" in job_field_names:
            owner = data.get("userId")
            kwargs["user_id"] = owner if isinstance(owner, str) and owner else "local"
        if "last_seq" in job_field_names:
            kwargs["last_seq"] = int(data.get("lastEventSeq", 0) or 0)
        return JobRecord(**kwargs)

    def load_job(self, request_id: str, *, user_id: str | None = None) -> JobRecord | None:
        """Rehydrate a JobRecord from disk if present."""
        data = self.load_raw(request_id)
        if data is None or not self._matches_user(data, user_id):
            return None
        return self._build_job_from_dict(data)

    # ------------------------------------------------------------------
    # Read-only access for the saved-sessions API
    # ------------------------------------------------------------------

    def _readable_path(self, session_id: str) -> Path:
        if (
            not isinstance(session_id, str)
            or not _VALID_SESSION_ID_RE.match(session_id)
            or ".." in session_id
        ):
            raise SessionInvalidIdError("invalid session id")
        target = self.base_dir / f"{session_id}.json"
        if target.is_symlink():
            raise SessionNotFoundError("session not found")
        try:
            if target.resolve().parent != self.base_dir.resolve():
                raise SessionInvalidIdError("invalid session id")
        except OSError as exc:
            raise SessionCorruptError("unreadable session") from exc
        return target

    @staticmethod
    def _read_json_object(target: Path) -> dict[str, Any]:
        try:
            if target.is_symlink() or not target.is_file():
                raise SessionNotFoundError("session not found")
            if target.stat().st_size > _MAX_SESSION_BYTES:
                raise SessionCorruptError("session too large")
            with target.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
        except SessionStoreError:
            raise
        except (OSError, ValueError, RecursionError) as exc:
            raise SessionCorruptError("unreadable session") from exc
        if not isinstance(data, dict):
            raise SessionCorruptError("unexpected session shape")
        return data

    @staticmethod
    def _str(value: Any, default: str = "") -> str:
        return value if isinstance(value, str) else default

    @staticmethod
    def _count(value: Any) -> int:
        return min(len(value), _MAX_ITEMS) if isinstance(value, list) else 0

    @staticmethod
    def _items(data: dict[str, Any], key: str, model: Any) -> list[dict[str, Any]]:
        raw = data.get(key)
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

    def list_sessions(
        self,
        limit: int = 50,
        *,
        user_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Summaries of saved sessions, newest first; corrupt files are skipped."""
        limit = max(1, min(limit, _MAX_LIST_SCAN))
        candidates: list[tuple[float, Path]] = []
        try:
            for path in self.base_dir.glob("*.json"):
                if path.name.startswith(".") or path.is_symlink():
                    continue
                if not _VALID_SESSION_ID_RE.match(path.stem) or ".." in path.stem:
                    continue
                try:
                    candidates.append((path.stat().st_mtime, path))
                except OSError:
                    continue
        except OSError:
            return []
        candidates.sort(key=lambda item: item[0], reverse=True)

        summaries: list[dict[str, Any]] = []
        for _, path in candidates[:_MAX_LIST_SCAN]:
            try:
                data = self._read_json_object(path)
            except SessionStoreError:
                logger.warning("Skipping unreadable saved session")
                continue
            if not self._matches_user(data, user_id):
                continue
            state = self._str(data.get("state"))
            summaries.append(
                {
                    "id": path.stem,
                    "query": self._str(data.get("query"))[:500],
                    "state": state if state in _STATES else "completed",
                    "createdAt": self._str(data.get("createdAt")),
                    "updatedAt": self._str(data.get("updatedAt")),
                    "source": "voice" if data.get("mode") == "voice" else "text",
                    "sourceCount": self._count(data.get("sources")),
                    "highlightCount": self._count(data.get("highlights")),
                    "noteCount": self._count(data.get("notes")),
                }
            )
        summaries.sort(key=lambda s: s["updatedAt"] or s["createdAt"], reverse=True)
        return summaries[:limit]

    def load_session(
        self,
        session_id: str,
        *,
        user_id: str | None = None,
    ) -> dict[str, Any]:
        """Return a normalized camelCase session payload (read-only)."""
        target = self._readable_path(session_id)
        data = self._read_json_object(target)
        if not self._matches_user(data, user_id):
            raise SessionNotFoundError("session not found")
        validation = data.get("validation")
        if not isinstance(validation, dict):
            validation = {}
        state = self._str(data.get("state"))
        vstatus = self._str(validation.get("status"))
        sources = self._items(data, "sources", SourceItem)
        for src in sources:
            if src.get("status") not in _SOURCE_STATUSES:
                src["status"] = "queued"
        issues = validation.get("issues")
        passed = validation.get("passed")
        notes = validation.get("notes")
        error = data.get("error")
        active = data.get("activeSourceId")
        return {
            "id": session_id,
            "requestId": self._str(data.get("requestId"), session_id),
            "query": self._str(data.get("query")),
            "mode": "voice" if data.get("mode") == "voice" else "text",
            "state": state if state in _STATES else "completed",
            "createdAt": self._str(data.get("createdAt")),
            "updatedAt": self._str(data.get("updatedAt")),
            "activeSourceId": active if isinstance(active, str) else None,
            "sources": sources,
            "highlights": self._items(data, "highlights", HighlightItem),
            "notes": self._items(data, "notes", NoteItem),
            "citations": self._items(data, "citations", CitationItem),
            "validationStatus": vstatus if vstatus in _VALIDATION_STATUSES else "pending",
            "validationNotes": notes if isinstance(notes, str) else None,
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
        """Return (user_id, JobRecord) pairs for non-terminal sessions on disk."""
        active: list[tuple[str, JobRecord]] = []
        try:
            paths = list(self.base_dir.glob("*.json"))
        except OSError:
            return []
        for path in paths:
            if path.name.startswith(".") or path.is_symlink():
                continue
            if not _VALID_SESSION_ID_RE.match(path.stem) or ".." in path.stem:
                continue
            try:
                data = self._read_json_object(path)
            except SessionStoreError:
                continue
            if data.get("state") not in _ACTIVE_STATES:
                continue
            try:
                job = self._build_job_from_dict(data)
            except (KeyError, ValueError, TypeError):
                continue
            owner = data.get("userId")
            effective_user = owner if isinstance(owner, str) and owner else "local"
            active.append((effective_user, job))
        return active

    def append_event(
        self,
        request_id: str,
        *,
        user_id: str,
        seq: int,
        event_type: str,
        payload: dict[str, Any],
    ) -> None:
        """Record a sequenced event in memory for local/file-backed replay."""
        key = (self._effective_user_id(user_id), request_id)
        with self._lock:
            bucket = self._events.setdefault(key, {})
            bucket[seq] = {
                "seq": seq,
                "event_type": event_type,
                "payload": dict(payload),
                "created_at": utc_now_iso(),
            }

    def list_events_since(
        self,
        request_id: str,
        *,
        user_id: str,
        after_seq: int,
    ) -> list[dict[str, Any]]:
        """Return in-memory events with seq > after_seq ordered by seq ASC."""
        key = (self._effective_user_id(user_id), request_id)
        with self._lock:
            bucket = self._events.get(key, {})
            return [
                dict(entry)
                for seq_num, entry in sorted(bucket.items(), key=lambda item: item[0])
                if seq_num > after_seq
            ]

    def get_processed_command(
        self,
        user_id: str,
        command_id: str,
    ) -> dict[str, Any] | None:
        """Return recorded command metadata if already processed."""
        key = (self._effective_user_id(user_id), command_id)
        with self._lock:
            entry = self._commands.get(key)
            return dict(entry) if entry is not None else None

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
        uid = self._effective_user_id(user_id)
        key = (uid, command_id)
        with self._lock:
            if key in self._commands:
                return False
            self._commands[key] = {
                "user_id": uid,
                "command_id": command_id,
                "request_id": request_id,
                "command_type": command_type,
                "response_payload": dict(response_payload) if response_payload is not None else None,
                "created_at": utc_now_iso(),
            }
            return True

    def check_health(self) -> tuple[bool, str | None]:
        """Verify the session directory exists and is accessible."""
        try:
            self.base_dir.mkdir(parents=True, exist_ok=True)
            return True, None
        except OSError as exc:
            return False, str(exc)

    def close(self) -> None:
        """No-op for file-backed session store."""
        return None
