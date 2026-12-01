"""User-scoped active-job manager with idempotency, sequencing, recovery, and replay."""

from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from typing import Any, Literal

from fastapi import WebSocket

from app.adapters.remote_browser import RemoteBrowserSession
from app.models.events import (
    BrowserResultPayload,
    make_command_ack,
    make_error,
    make_research_state,
    make_research_submitted,
    utc_now_iso,
)
from app.models.jobs import JobRecord
from app.orchestration.coordinator import ResearchCoordinator
from app.storage.base import SessionStoreProtocol

logger = logging.getLogger(__name__)

_MAX_TERMINAL_HISTORY = 100


def build_research_state_event(job: JobRecord) -> dict[str, Any]:
    """Build a single idempotent research.state snapshot for a JobRecord."""
    event = make_research_state(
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
        validation_issues=job.validation_issues,
        passed=job.validation_passed,
        error=job.error,
        timestamp=job.updated_at,
    )
    if job.last_seq > 0:
        event["seq"] = job.last_seq
    return event


class JobManager:
    """Manages user-scoped WebSocket clients, job sequencing, recovery, and HITL execution."""

    def __init__(
        self,
        coordinator_factory: Any = None,
        session_store: SessionStoreProtocol | None = None,
        remote_browser_timeout_seconds: float = 30.0,
    ) -> None:
        self._lock = asyncio.Lock()
        self._user_connections: dict[str, set[WebSocket]] = {}
        self._socket_users: dict[WebSocket, str] = {}
        self._active_jobs: dict[str, JobRecord] = {}
        self._terminal_history: dict[str, OrderedDict[str, JobRecord]] = {}
        self._coordinator: ResearchCoordinator | None = None
        self._coordinator_factory = coordinator_factory
        self._session_store = session_store
        self._remote_browser_timeout_seconds = remote_browser_timeout_seconds

    def set_coordinator(self, coordinator: ResearchCoordinator) -> None:
        """Bind the ResearchCoordinator instance."""
        self._coordinator = coordinator
        if self._session_store is None:
            self._session_store = coordinator.session_store
        if hasattr(coordinator, "set_before_terminal_broadcast"):
            coordinator.set_before_terminal_broadcast(self._release_active_slot)

    async def _release_active_slot(self, job: JobRecord) -> None:
        """Release active-job slot before terminal broadcast so follow-up submits succeed immediately (D04)."""
        async with self._lock:
            uid = getattr(job, "user_id", "local") or "local"
            if self._active_jobs.get(uid) is job:
                self._active_jobs.pop(uid, None)
            hist = self._terminal_history.setdefault(uid, OrderedDict())
            hist[job.request_id] = job
            while len(hist) > _MAX_TERMINAL_HISTORY:
                hist.popitem(last=False)

    @property
    def _active_job(self) -> JobRecord | None:
        if "local" in self._active_jobs:
            return self._active_jobs["local"]
        for job in self._active_jobs.values():
            return job
        return None

    @property
    def active_job_id(self) -> str | None:
        if "local" in self._active_jobs:
            return self._active_jobs["local"].request_id
        for job in self._active_jobs.values():
            return job.request_id
        return None

    def active_job_for(self, user_id: str = "local") -> JobRecord | None:
        return self._active_jobs.get(user_id)

    async def create_remote_browser_session(self, job: JobRecord) -> RemoteBrowserSession:
        """Create a RemoteBrowserSession bound to the job's user WebSocket connections."""
        return RemoteBrowserSession(
            request_id=job.request_id,
            user_id=job.user_id,
            emit=lambda event: self.broadcast(event, user_id=job.user_id),
            timeout_seconds=self._remote_browser_timeout_seconds,
        )

    async def connect(
        self,
        websocket: WebSocket,
        *,
        user_id: str = "local",
        subprotocol: str | None = None,
    ) -> None:
        if subprotocol:
            await websocket.accept(subprotocol=subprotocol)
        else:
            await websocket.accept()
        self._socket_users[websocket] = user_id
        self._user_connections.setdefault(user_id, set()).add(websocket)
        await self.replay_active_job(websocket, user_id=user_id)

    def disconnect(self, websocket: WebSocket) -> None:
        """Unregister a disconnected socket without cancelling the active job."""
        user_id = self._socket_users.pop(websocket, None)
        if user_id is not None:
            conns = self._user_connections.get(user_id)
            if conns is not None:
                conns.discard(websocket)
                if not conns:
                    self._user_connections.pop(user_id, None)

    def _stamp_envelope(self, payload: dict[str, Any]) -> dict[str, Any]:
        if "eventVersion" in payload and "seq" in payload:
            return payload
        self._event_seq += 1
        stamped = dict(payload)
        stamped.setdefault("eventVersion", 1)
        stamped.setdefault("seq", self._event_seq)
        return stamped

    async def send_to_socket(self, websocket: WebSocket, payload: dict[str, Any]) -> None:
        stamped = self._stamp_envelope(payload)
        try:
            await websocket.send_json(stamped)
        except Exception:
            self.disconnect(websocket)

    def _find_job(self, request_id: str, user_id: str | None = None) -> tuple[str, JobRecord] | None:
        if user_id is not None:
            active = self._active_jobs.get(user_id)
            if active is not None and active.request_id == request_id:
                return user_id, active
            hist = self._terminal_history.get(user_id)
            if hist is not None and request_id in hist:
                return user_id, hist[request_id]
            return None

        for uid, active in self._active_jobs.items():
            if active.request_id == request_id:
                return uid, active
        for uid, hist in self._terminal_history.items():
            if request_id in hist:
                return uid, hist[request_id]
        return None

    async def broadcast(self, payload: dict[str, Any], *, user_id: str | None = None) -> None:
        event = dict(payload)
        inner_payload = event.get("payload")
        request_id = inner_payload.get("requestId") if isinstance(inner_payload, dict) else None

        target_user_id = user_id
        matched_job: JobRecord | None = None
        if isinstance(request_id, str) and request_id:
            found = self._find_job(request_id, user_id=target_user_id)
            if found is not None:
                target_user_id, matched_job = found

        if target_user_id is None:
            target_user_id = "local"

        if isinstance(request_id, str) and request_id and "seq" not in event:
            if matched_job is not None:
                matched_job.last_seq += 1
                seq = matched_job.last_seq
            else:
                seq = 1
            event["seq"] = seq
            if self._session_store is not None:
                try:
                    self._session_store.append_event(
                        request_id,
                        user_id=target_user_id,
                        seq=seq,
                        event_type=str(event.get("type", "")),
                        payload=event,
                    )
                except Exception:
                    logger.exception(
                        "Failed to persist sequenced event",
                        extra={"request_id": request_id, "seq": seq},
                    )

        event.setdefault("eventVersion", 1)

        stale: list[WebSocket] = []
        for ws in list(self._user_connections.get(target_user_id, set())):
            try:
                await ws.send_json(event)
            except Exception:
                stale.append(ws)
        for ws in stale:
            self.disconnect(ws)

    def _is_duplicate_command(self, user_id: str, command_id: str | None) -> bool:
        if not command_id or self._session_store is None:
            return False
        return self._session_store.get_processed_command(user_id, command_id) is not None

    def _record_command(
        self,
        user_id: str,
        command_id: str | None,
        *,
        request_id: str | None,
        command_type: str,
        response_payload: dict[str, Any] | None = None,
    ) -> None:
        if not command_id or self._session_store is None:
            return
        try:
            self._session_store.record_processed_command(
                user_id,
                command_id,
                request_id=request_id,
                command_type=command_type,
                response_payload=response_payload,
            )
        except Exception:
            logger.exception(
                "Failed to record processed command",
                extra={"user_id": user_id, "command_id": command_id},
            )

    async def submit_job(
        self,
        *,
        request_id: str,
        query: str,
        mode: Literal["voice", "text"] = "text",
        websocket: WebSocket | None = None,
        user_id: str = "local",
        command_id: str | None = None,
    ) -> tuple[str, dict[str, Any] | None]:
        """Submit a new research job, enforcing per-user single-active-job and idempotency."""
        if self._is_duplicate_command(user_id, command_id):
            if websocket is not None and command_id is not None:
                await self.send_to_socket(
                    websocket,
                    make_command_ack(
                        command_id,
                        "submit_research",
                        request_id=request_id,
                        status="duplicate",
                    ),
                )
                await self.replay_active_job(websocket, user_id=user_id)
            return ("duplicate_command", None)

        async with self._lock:
            active_job = self._active_jobs.get(user_id)
            if active_job is not None and active_job.request_id == request_id:
                logger.info("Duplicate submit for active job", extra={"request_id": request_id})
                if websocket is not None:
                    await self.replay_active_job(websocket, user_id=user_id)
                return ("duplicate_active", None)

            user_hist = self._terminal_history.get(user_id)
            if user_hist is not None and request_id in user_hist:
                logger.info("Duplicate submit for terminal job", extra={"request_id": request_id})
                if websocket is not None:
                    await self.send_to_socket(
                        websocket,
                        build_research_state_event(user_hist[request_id]),
                    )
                return ("duplicate_terminal", None)

            if self._session_store is not None:
                persisted = self._session_store.load_job(request_id, user_id=user_id)
                if persisted is not None and persisted.state in ("completed", "failed", "cancelled"):
                    logger.info("Duplicate submit for persisted terminal job", extra={"request_id": request_id})
                    hist = self._terminal_history.setdefault(user_id, OrderedDict())
                    hist[request_id] = persisted
                    while len(hist) > _MAX_TERMINAL_HISTORY:
                        hist.popitem(last=False)
                    if websocket is not None:
                        await self.send_to_socket(websocket, build_research_state_event(persisted))
                    return ("duplicate_terminal", None)

            if active_job is not None:
                logger.warning(
                    "Rejected concurrent submit while job is active",
                    extra={
                        "rejected_request_id": request_id,
                        "active_request_id": active_job.request_id,
                    },
                )
                err = make_error(
                    code="JOB_ALREADY_ACTIVE",
                    message=f"Research job '{active_job.request_id}' is already running.",
                    request_id=request_id,
                    command="submit_research",
                )
                return ("rejected_busy", err)

            job = JobRecord(request_id=request_id, query=query, user_id=user_id, mode=mode)
            self._active_jobs[user_id] = job

        self._record_command(
            user_id,
            command_id,
            request_id=request_id,
            command_type="submit_research",
        )
        if command_id is not None and websocket is not None:
            await self.send_to_socket(
                websocket,
                make_command_ack(
                    command_id,
                    "submit_research",
                    request_id=request_id,
                    status="accepted",
                ),
            )

        await self.broadcast(
            make_research_submitted(job.request_id, job.query, job.created_at),
            user_id=user_id,
        )
        job.task = asyncio.create_task(self._run_job(job))
        return ("accepted", None)

    async def _run_job(self, job: JobRecord) -> None:
        assert self._coordinator is not None, "ResearchCoordinator must be set on JobManager"
        try:
            await self._coordinator.run(job)
        finally:
            async with self._lock:
                if self._active_jobs.get(job.user_id) is job:
                    self._active_jobs.pop(job.user_id, None)
                    hist = self._terminal_history.setdefault(job.user_id, OrderedDict())
                    hist[job.request_id] = job
                    while len(hist) > _MAX_TERMINAL_HISTORY:
                        hist.popitem(last=False)

    def _resolve_active_job(
        self,
        request_id: str,
        command: str,
        *,
        user_id: str = "local",
    ) -> tuple[JobRecord | None, dict[str, Any] | None]:
        job = self._active_jobs.get(user_id)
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
        user_id: str = "local",
        command_id: str | None = None,
    ) -> dict[str, Any] | None:
        assert self._coordinator is not None
        if self._is_duplicate_command(user_id, command_id):
            return None
        job, err = self._resolve_active_job(request_id, "save_highlight", user_id=user_id)
        if err is not None or job is None:
            return err
        result_err = await self._coordinator.handle_save_highlight(job, source_id=source_id)
        if result_err is None:
            self._record_command(
                user_id, command_id, request_id=request_id, command_type="save_highlight"
            )
        return result_err

    async def add_note(
        self,
        request_id: str,
        *,
        source_id: str,
        text: str,
        highlight_id: str | None = None,
        user_id: str = "local",
        command_id: str | None = None,
    ) -> dict[str, Any] | None:
        assert self._coordinator is not None
        if self._is_duplicate_command(user_id, command_id):
            return None
        job, err = self._resolve_active_job(request_id, "add_note", user_id=user_id)
        if err is not None or job is None:
            return err
        result_err = await self._coordinator.handle_add_note(
            job,
            source_id=source_id,
            text=text,
            highlight_id=highlight_id,
        )
        if result_err is None:
            self._record_command(
                user_id, command_id, request_id=request_id, command_type="add_note"
            )
        return result_err

    async def next_source(
        self,
        request_id: str,
        *,
        user_id: str = "local",
        command_id: str | None = None,
        source_id: str | None = None,
    ) -> dict[str, Any] | None:
        assert self._coordinator is not None
        if self._is_duplicate_command(user_id, command_id):
            return None
        job, err = self._resolve_active_job(request_id, "next_source", user_id=user_id)
        if err is not None or job is None:
            return err
        result_err = await self._coordinator.handle_next_source(job, source_id=source_id)
        if result_err is None:
            self._record_command(
                user_id, command_id, request_id=request_id, command_type="next_source"
            )
        return result_err

    async def skip_source(
        self,
        request_id: str,
        *,
        user_id: str = "local",
        command_id: str | None = None,
        source_id: str | None = None,
    ) -> dict[str, Any] | None:
        assert self._coordinator is not None
        if self._is_duplicate_command(user_id, command_id):
            return None
        job, err = self._resolve_active_job(request_id, "skip_source", user_id=user_id)
        if err is not None or job is None:
            return err
        result_err = await self._coordinator.handle_skip_source(job, source_id=source_id)
        if result_err is None:
            self._record_command(
                user_id, command_id, request_id=request_id, command_type="skip_source"
            )
        return result_err

    async def stop_job(
        self,
        request_id: str,
        *,
        user_id: str = "local",
        command_id: str | None = None,
    ) -> bool:
        """Signal cooperative cancellation to the matching active job."""
        if self._is_duplicate_command(user_id, command_id):
            return True
        async with self._lock:
            job = self._active_jobs.get(user_id)
            if job is None or job.request_id != request_id:
                return False
            logger.info("Stopping active job", extra={"request_id": request_id})
            job.cancel_event.set()

        if self._coordinator is not None:
            await self._coordinator.handle_stop_research(job)
        self._record_command(
            user_id, command_id, request_id=request_id, command_type="stop_research"
        )
        return True

    def resolve_browser_result(
        self,
        payload: BrowserResultPayload | dict[str, Any],
        *,
        user_id: str = "local",
    ) -> bool:
        """Route an incoming browser_result command to the active job's RemoteBrowserSession."""
        request_id = payload.requestId if isinstance(payload, BrowserResultPayload) else payload.get("requestId")
        job = self._active_jobs.get(user_id)
        if job is None or job.request_id != request_id:
            return False
        resolver = getattr(job.browser_session, "resolve_result", None)
        if callable(resolver):
            return bool(resolver(payload))
        return False

    def get_state_snapshot(
        self,
        request_id: str | None = None,
        *,
        user_id: str = "local",
    ) -> dict[str, Any]:
        """Return a single idempotent research.state snapshot or JOB_NOT_FOUND error."""
        active_job = self._active_jobs.get(user_id)
        user_hist = self._terminal_history.get(user_id, OrderedDict())

        if request_id is not None:
            if active_job is not None and active_job.request_id == request_id:
                return build_research_state_event(active_job)
            if request_id in user_hist:
                return build_research_state_event(user_hist[request_id])
            if self._session_store is not None:
                loaded = self._session_store.load_job(request_id, user_id=user_id)
                if loaded is not None:
                    return build_research_state_event(loaded)
            return make_error(
                code="JOB_NOT_FOUND",
                message=f"No research session found for requestId '{request_id}'.",
                request_id=request_id,
                command="request_state",
            )

        if active_job is not None:
            return build_research_state_event(active_job)
        if user_hist:
            last_job = next(reversed(user_hist.values()))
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

    async def handle_request_state(
        self,
        websocket: WebSocket,
        *,
        request_id: str | None = None,
        last_seq: int | None = None,
        user_id: str = "local",
    ) -> None:
        """Replay missed events (seq > lastSeq) if requested, then send research.state snapshot."""
        if (
            last_seq is not None
            and request_id is not None
            and self._session_store is not None
        ):
            try:
                missed = self._session_store.list_events_since(
                    request_id,
                    user_id=user_id,
                    after_seq=last_seq,
                )
            except Exception:
                logger.exception(
                    "Failed to list missed events for replay",
                    extra={"request_id": request_id, "last_seq": last_seq},
                )
                missed = []

            for item in missed:
                raw_payload = item.get("payload")
                if isinstance(raw_payload, dict):
                    ev = dict(raw_payload)
                    ev.setdefault("seq", item.get("seq"))
                    await self.send_to_socket(websocket, ev)

        snapshot = self.get_state_snapshot(request_id, user_id=user_id)
        await self.send_to_socket(websocket, snapshot)

    async def replay_active_job(self, websocket: WebSocket, *, user_id: str = "local") -> None:
        """Send a single idempotent research.state snapshot on connect if a job is active."""
        job = self._active_jobs.get(user_id)
        if job is None:
            return
        await self.send_to_socket(websocket, build_research_state_event(job))

    async def recover_active_jobs(self) -> list[JobRecord]:
        """Rehydrate non-terminal jobs from storage on startup."""
        if self._session_store is None:
            return []

        try:
            active_pairs = self._session_store.list_active_jobs()
        except Exception:
            logger.exception("Failed to list active jobs during startup recovery")
            return []

        recovered: list[JobRecord] = []
        for user_id, job in active_pairs:
            job.user_id = user_id
            if job.state == "discovering":
                job.state = "failed"
                job.error = "Research job was interrupted during discovery by a server restart."
                job.active_source_id = None
                job.updated_at = utc_now_iso()
                job.done_event.set()
                try:
                    self._session_store.save_job(job, user_id=user_id)
                except Exception:
                    logger.exception(
                        "Failed to mark interrupted discovering job failed",
                        extra={"request_id": job.request_id},
                    )
                hist = self._terminal_history.setdefault(user_id, OrderedDict())
                hist[job.request_id] = job
            elif job.state in ("awaiting_review", "reviewing"):
                job.done_event = asyncio.Event()
                job.cancel_event = asyncio.Event()
                job.command_lock = asyncio.Lock()
                self._active_jobs[user_id] = job
                recovered.append(job)

        return recovered

    async def shutdown(self) -> None:
        """Cancel all active jobs cleanly on server shutdown."""
        for job in list(self._active_jobs.values()):
            job.cancel_event.set()
            job.done_event.set()
            if job.task is not None and not job.task.done():
                job.task.cancel()
                try:
                    await job.task
                except asyncio.CancelledError:
                    pass
