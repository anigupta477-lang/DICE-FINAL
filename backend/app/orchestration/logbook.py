"""Persistent JSONL workflow logbook for DICE job and agent state transitions."""

from __future__ import annotations

import json
import logging
import re
import threading
from pathlib import Path
from typing import Any

from app.models.events import utc_now_iso

logger = logging.getLogger(__name__)

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"tvly-[A-Za-z0-9_-]{6,}"), "[REDACTED_TAVILY_KEY]"),
    (re.compile(r"Bearer\s+[A-Za-z0-9._-]{8,}", re.IGNORECASE), "Bearer [REDACTED]"),
    (
        re.compile(r"(Authorization\s*:\s*)([^\r\n,;]+)", re.IGNORECASE),
        r"\1[REDACTED]",
    ),
    (
        re.compile(r"(api[_-]?key\s*[=:]\s*)([^\s,;\"']+)", re.IGNORECASE),
        r"\1[REDACTED]",
    ),
)


def _redact_text(text: str | None) -> str | None:
    if text is None:
        return None
    sanitized = text
    for pattern, replacement in _SECRET_PATTERNS:
        sanitized = pattern.sub(replacement, sanitized)
    return sanitized


def _redact_value(value: Any) -> Any:
    if isinstance(value, str):
        return _redact_text(value)
    if isinstance(value, dict):
        return {k: _redact_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    return value


class WorkflowLogbook:
    """Append-only JSONL logbook recording job and agent state machine transitions."""

    def __init__(self, path: str | Path = "logs/workflow_logbook.jsonl") -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def record(
        self,
        *,
        request_id: str,
        event: str,
        from_state: str | None = None,
        to_state: str | None = None,
        agent_id: str | None = None,
        duration_ms: float | None = None,
        valid: bool = True,
        detail: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Append a single redacted structured transition record to the JSONL logbook."""
        entry: dict[str, Any] = {
            "timestamp": utc_now_iso(),
            "request_id": request_id,
            "event": event,
            "from_state": from_state,
            "to_state": to_state,
            "agent_id": agent_id,
            "duration_ms": round(duration_ms, 2) if duration_ms is not None else None,
            "valid": valid,
            "detail": _redact_text(detail),
            "metadata": _redact_value(metadata) if metadata is not None else None,
        }
        line = json.dumps(entry, ensure_ascii=False)
        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
            except OSError as exc:
                logger.warning(
                    "Failed to write workflow logbook entry",
                    extra={"path": str(self.path), "error": str(exc)},
                )
        return entry

    def read_recent(self, limit: int = 50) -> list[dict[str, Any]]:
        """Read up to the most recent `limit` logbook entries."""
        if limit <= 0 or not self.path.exists():
            return []
        with self._lock:
            try:
                lines = self.path.read_text(encoding="utf-8").splitlines()
            except OSError:
                return []
        entries: list[dict[str, Any]] = []
        for raw in lines[-limit:]:
            if not raw.strip():
                continue
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    entries.append(parsed)
            except json.JSONDecodeError:
                continue
        return entries

    def read_for_request(self, request_id: str) -> list[dict[str, Any]]:
        """Read all logbook entries associated with a specific `request_id`."""
        if not self.path.exists():
            return []
        with self._lock:
            try:
                lines = self.path.read_text(encoding="utf-8").splitlines()
            except OSError:
                return []
        entries: list[dict[str, Any]] = []
        for raw in lines:
            if not raw.strip():
                continue
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict) and parsed.get("request_id") == request_id:
                    entries.append(parsed)
            except json.JSONDecodeError:
                continue
        return entries
