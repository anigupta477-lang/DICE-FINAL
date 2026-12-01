"""Minimal atomic JSON session store for human-in-the-loop research sessions."""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from app.models.jobs import JobRecord
from app.models.research import CitationItem, HighlightItem, NoteItem, SourceItem

_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9._-]+")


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

    def session_path(self, request_id: str) -> Path:
        return self.base_dir / f"{_sanitize_request_id(request_id)}.json"

    def save_job(self, job: JobRecord) -> Path:
        """Atomically persist a JobRecord snapshot to disk."""
        payload: dict[str, Any] = {
            "requestId": job.request_id,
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

    def load_job(self, request_id: str) -> JobRecord | None:
        """Rehydrate a JobRecord from disk if present."""
        data = self.load_raw(request_id)
        if data is None:
            return None
        validation = data.get("validation") or {}
        return JobRecord(
            request_id=data["requestId"],
            query=data["query"],
            mode=data.get("mode", "text"),
            state=data.get("state", "completed"),
            created_at=data.get("createdAt", ""),
            updated_at=data.get("updatedAt", ""),
            active_source_id=data.get("activeSourceId"),
            sources=[SourceItem.model_validate(s) for s in data.get("sources", [])],
            highlights=[HighlightItem.model_validate(h) for h in data.get("highlights", [])],
            notes=[NoteItem.model_validate(n) for n in data.get("notes", [])],
            citations=[CitationItem.model_validate(c) for c in data.get("citations", [])],
            validation_status=validation.get("status", "pending"),
            validation_passed=validation.get("passed"),
            validation_notes=validation.get("notes"),
            validation_issues=list(validation.get("issues", [])),
            error=data.get("error"),
        )
