"""Single-active-job manager with idempotency, cancellation, and reconnect replay."""

from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from typing import Any, Literal

from fastapi import WebSocket

from app.models.events import (
    make_error,
    make_gatekeeper_validation,
    make_research_submitted,
    make_source_discovered,
    make_synthesis_progress,
)
from app.models.jobs import JobRecord
from app.orchestration.coordinator import ResearchCoordinator

logger = logging.getLogger(__name__)

_MAX_TERMINAL_HISTORY = 100


class JobManager:
    """Manages active WebSocket clients and enforces single-job execution."""

    def __init__(self, coordinator_factory: Any = None) -> None:
        self._lock = asyncio.Lock()
        self._connections: set[WebSocket] = set()
        self._active_job: JobRecord | None = None
        self._terminal_history: OrderedDict[str, JobRecord] = OrderedDict()
        self._coordinator: ResearchCoordinator | None = None
        self._coordinator_factory = coordinator_factory

    def set_coordinator(self, coordinator: ResearchCoordinator) -> None:
        """Bind the ResearchCoordinator instance."""
        self._coordinator = coordinator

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

    async def stop_job(self, request_id: str) -> bool:
        """Signal cooperative cancellation to the matching active job."""
        async with self._lock:
            if self._active_job is not None and self._active_job.request_id == request_id:
                logger.info("Stopping active job", extra={"request_id": request_id})
                self._active_job.cancel_event.set()
                return True
        return False

    def resume_job(self, request_id: str) -> dict[str, Any]:
        """V1 defers checkpoint-based resume_research; return structured unsupported error."""
        logger.info("Rejected deferred resume_research command", extra={"request_id": request_id})
        return make_error(
            code="UNSUPPORTED_OPERATION",
            message="Checkpoint-based resume_research is deferred in V1.",
            request_id=request_id,
            command="resume_research",
        )

    async def replay_active_job(self, websocket: WebSocket) -> None:
        """Replay minimal catch-up state for an active job to a newly connected socket."""
        job = self._active_job
        if job is None:
            return

        await self.send_to_socket(
            websocket,
            make_research_submitted(job.request_id, job.query, job.created_at),
        )
        if job.sources_discovered:
            await self.send_to_socket(
                websocket,
                make_source_discovered(job.request_id, job.sources_discovered, job.updated_at),
            )
        for ev in list(job.sources_completed.values()):
            await self.send_to_socket(websocket, ev)
        if job.active_source_event is not None:
            await self.send_to_socket(websocket, job.active_source_event)
        for agent_ev in list(job.agent_statuses.values()):
            await self.send_to_socket(websocket, agent_ev)
        if job.synthesis_progress > 0:
            await self.send_to_socket(
                websocket,
                make_synthesis_progress(
                    job.request_id,
                    job.synthesis_progress,
                    job.synthesis_step or "Synthesizing",
                ),
            )
        if job.validation_status != "pending":
            await self.send_to_socket(
                websocket,
                make_gatekeeper_validation(
                    job.request_id,
                    job.validation_status,
                    notes=job.validation_notes,
                ),
            )

    async def shutdown(self) -> None:
        """Cancel any active job cleanly on server shutdown."""
        job = self._active_job
        if job is not None:
            job.cancel_event.set()
            if job.task is not None and not job.task.done():
                job.task.cancel()
                try:
                    await job.task
                except asyncio.CancelledError:
                    pass
