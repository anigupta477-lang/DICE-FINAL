"""Storage protocol shared by file-based and PostgreSQL session stores."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from app.models.jobs import JobRecord


@runtime_checkable
class SessionStoreProtocol(Protocol):
    """Persistence contract for research sessions, events, and command idempotency."""

    def save_job(self, job: JobRecord, *, user_id: str = "local") -> Any:
        """Persist or upsert a JobRecord snapshot."""
        ...

    def load_job(self, request_id: str, *, user_id: str | None = None) -> JobRecord | None:
        """Load a JobRecord by request_id, optionally scoped by user_id."""
        ...

    def list_sessions(
        self,
        limit: int = 50,
        *,
        user_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return session summaries ordered newest first."""
        ...

    def load_session(
        self,
        session_id: str,
        *,
        user_id: str | None = None,
    ) -> dict[str, Any]:
        """Return normalized camelCase session payload for a single session."""
        ...

    def list_active_jobs(self) -> list[tuple[str, JobRecord]]:
        """Return (user_id, JobRecord) pairs for non-terminal sessions."""
        ...

    def append_event(
        self,
        request_id: str,
        *,
        user_id: str,
        seq: int,
        event_type: str,
        payload: dict[str, Any],
    ) -> None:
        """Persist a sequenced event for replay on reconnect."""
        ...

    def list_events_since(
        self,
        request_id: str,
        *,
        user_id: str,
        after_seq: int,
    ) -> list[dict[str, Any]]:
        """Return persisted events with seq > after_seq ordered by seq ASC."""
        ...

    def get_processed_command(
        self,
        user_id: str,
        command_id: str,
    ) -> dict[str, Any] | None:
        """Return stored command record if command_id was already processed."""
        ...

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
        ...

    def check_health(self) -> tuple[bool, str | None]:
        """Check store health; returns (ok, detail)."""
        ...

    def close(self) -> None:
        """Release underlying connections or resources."""
        ...
