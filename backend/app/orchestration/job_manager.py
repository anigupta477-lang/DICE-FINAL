"""Single-active-job manager with idempotency, cancellation, and research.state replay."""

from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from typing import Any, Literal

from fastapi import WebSocket

from app.models.events import (
    make_error,
    make_research_state,
    make_research_submitted,
)
from app.models.jobs import JobRecord
from app.orchestration.coordinator import ResearchCoordinator
from app.storage.session_store import SessionStore

logger = logging.getLogger(__name__)

_MAX_TERMINAL_HISTORY = 100


def build_research_state_event(job: JobRecord) -> dict[str, Any]:
    """Build a single idempotent research.state snapshot for a JobRecord."""
    return make_research_state(
        request_id=job.request_id,
        state=job.state,
        query=job.query,
        sources=job.sources,
        active_source_id=job.active_source_id,
        highlights=job.highlights,
        notes=job.notes,
        citations=job.citations,
        validation_status=job.validation_status,
        validation_notes=job.validation_notes,
        passed=job.validation_passed,
        error=job.error,
        timestamp=job.updated_at,
    )


class JobManager:
    """Manages active WebSocket clients and enforces single-job HITL execution."""

    def __init__(
        self,
        coordinator_factory: Any = None,
        session_store: SessionStore | None = None,
    ) -> None:
        self._lock = asyncio.Lock()
        self._connections: set[WebSocket] = set()
        self._active_job: JobRecord | None = None
        self._terminal_history: OrderedDict[str, JobRecord] = OrderedDict()
        self._coordinator: ResearchCoordinator | None = None
        self._coordinator_factory = coordinator_factory
        self._session_store = session_store

    def set_coordinator(self, coordinator: ResearchCoordinator) -> None:
        """Bind the ResearchCoordinator instance."""
        self._coordinator = coordinator
        if self._session_store is None:
            self._session_store = coordinator.session_store

    @property
    def active_job_id(self) -> str | None:
        return self._active_job.request_id if self._active_job is not None else None

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self._connections.add(websocket)
        await self.replay_active_job(websocket)

    def disconnect(self, websocket: WebSocket) -> None:
        """Unregister a disconnected socket without cancelling the active job."""
        self._connections.discard(websocket)

    async def send_to_socket(self, websocket: WebSocket, payload: dict[str, Any]) -> None:
        try:
            await websocket.send_json(payload)
        except Exception:
            self._connections.discard(websocket)

    async def broadcast(self, payload: dict[str, Any]) -> None:
        stale: list[WebSocket] = []
        for ws in list(self._connections):
            try:
                await ws.send_json(payload)
            except Exception:
                stale.append(ws)
        for ws in stale:
            self._connections.discard(ws)

    async def submit_job(
        self,
        *,
        request_id: str,
        query: str,
        mode: Literal["voice", "text"] = "text",
        websocket: WebSocket | None = None,
    ) -> tuple[str, dict[str, Any] | None]:
        """Submit a new research job, enforcing single-active-job and idempotency."""
        async with self._lock:
            if self._active_job is not None and self._active_job.request_id == request_id:
                logger.info("Duplicate submit for active job", extra={"request_id": request_id})
                if websocket is not None:
                    await self.replay_active_job(websocket)
                return ("duplicate_active", None)

            if request_id in self._terminal_history:
                logger.info("Duplicate submit for terminal job", extra={"request_id": request_id})
                if websocket is not None:
                    await self.send_to_socket(
                        websocket,
                        build_research_state_event(self._terminal_history[request_id]),
                    )
                return ("duplicate_terminal", None)

            if self._active_job is not None:
                logger.warning(
                    "Rejected concurrent submit while job is active",
                    extra={
                        "rejected_request_id": request_id,
                        "active_request_id": self._active_job.request_id,
                    },
                )
                err = make_error(
                    code="JOB_ALREADY_ACTIVE",
                    message=f"Research job '{self._active_job.request_id}' is already running.",
                    request_id=request_id,
                    command="submit_research",
                )
                return ("rejected_busy", err)

            job = JobRecord(request_id=request_id, query=query, mode=mode)
            self._active_job = job

        await self.broadcast(make_research_submitted(job.request_id, job.query, job.created_at))
        job.task = asyncio.create_task(self._run_job(job))
        return ("accepted", None)

    async def _run_job(self, job: JobRecord) -> None:
        assert self._coordinator is not None, "ResearchCoordinator must be set on JobManager"
        try:
            await self._coordinator.run(job)
        finally:
            async with self._lock:
                if self._active_job is job:
                    self._active_job = None
                    self._terminal_history[job.request_id] = job
                    while len(self._terminal_history) > _MAX_TERMINAL_HISTORY:
                        self._terminal_history.popitem(last=False)

    def _resolve_active_job(
        self,
        request_id: str,
        command: str,
    ) -> tuple[JobRecord | None, dict[str, Any] | None]:
        job = self._active_job
        if job is None:
            return (
                None,
                make_error(
                    code="JOB_NOT_ACTIVE",
                    message=f"No active job found for requestId '{request_id}'.",
                    request_id=request_id,
                    command=command,
                ),
            )
        if job.request_id != request_id:
            return (
                None,
                make_error(
                    code="STALE_REQUEST_ID",
                    message=f"requestId '{request_id}' does not match active session '{job.request_id}'.",
                    request_id=request_id,
                    command=command,
                ),
            )
        return (job, None)

    async def save_highlight(
        self,
        request_id: str,
        *,
        source_id: str | None = None,
    ) -> dict[str, Any] | None:
        assert self._coordinator is not None
        job, err = self._resolve_active_job(request_id, "save_highlight")
        if err is not None or job is None:
            return err
        return await self._coordinator.handle_save_highlight(job, source_id=source_id)

    async def add_note(
        self,
        request_id: str,
        *,
        source_id: str,
        text: str,
        highlight_id: str | None = None,
    ) -> dict[str, Any] | None:
        assert self._coordinator is not None
        job, err = self._resolve_active_job(request_id, "add_note")
        if err is not None or job is None:
            return err
        return await self._coordinator.handle_add_note(
            job,
            source_id=source_id,
            text=text,
            highlight_id=highlight_id,
        )

    async def next_source(self, request_id: str) -> dict[str, Any] | None:
        assert self._coordinator is not None
        job, err = self._resolve_active_job(request_id, "next_source")
        if err is not None or job is None:
            return err
        return await self._coordinator.handle_next_source(job)

    async def skip_source(self, request_id: str) -> dict[str, Any] | None:
        assert self._coordinator is not None
        job, err = self._resolve_active_job(request_id, "skip_source")
        if err is not None or job is None:
            return err
        return await self._coordinator.handle_skip_source(job)

    async def stop_job(self, request_id: str) -> bool:
        """Signal cooperative cancellation to the matching active job."""
        async with self._lock:
            job = self._active_job
            if job is None or job.request_id != request_id:
                return False
            logger.info("Stopping active job", extra={"request_id": request_id})
            job.cancel_event.set()

        if self._coordinator is not None:
            await self._coordinator.handle_stop_research(job)
        return True

    def get_state_snapshot(self, request_id: str | None = None) -> dict[str, Any]:
        """Return a single idempotent research.state snapshot or JOB_NOT_FOUND error."""
        if request_id is not None:
            if self._active_job is not None and self._active_job.request_id == request_id:
                return build_research_state_event(self._active_job)
            if request_id in self._terminal_history:
                return build_research_state_event(self._terminal_history[request_id])
            if self._session_store is not None:
                loaded = self._session_store.load_job(request_id)
                if loaded is not None:
                    return build_research_state_event(loaded)
            return make_error(
                code="JOB_NOT_FOUND",
                message=f"No research session found for requestId '{request_id}'.",
                request_id=request_id,
                command="request_state",
            )

        if self._active_job is not None:
            return build_research_state_event(self._active_job)
        if self._terminal_history:
            last_job = next(reversed(self._terminal_history.values()))
            return build_research_state_event(last_job)
        return make_research_state(
            request_id="",
            state="idle",
            query="",
            sources=[],
            active_source_id=None,
            highlights=[],
            notes=[],
            citations=[],
            validation_status="pending",
            error=None,
        )

    async def replay_active_job(self, websocket: WebSocket) -> None:
        """Send a single idempotent research.state snapshot on connect if a job is active."""
        job = self._active_job
        if job is None:
            return
        await self.send_to_socket(websocket, build_research_state_event(job))

    async def shutdown(self) -> None:
        """Cancel any active job cleanly on server shutdown."""
        job = self._active_job
        if job is not None:
            job.cancel_event.set()
            job.done_event.set()
            if job.task is not None and not job.task.done():
                job.task.cancel()
                try:
                    await job.task
                except asyncio.CancelledError:
                    pass
