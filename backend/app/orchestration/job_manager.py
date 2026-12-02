"""User-scoped active-job manager with idempotency, sequencing, recovery, and replay."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from typing import Any, Literal

from fastapi import WebSocket

from app.adapters.remote_browser import RemoteBrowserSession
from app.models.events import (
    BrowserResultPayload,
    make_command_ack,
    make_error,
    make_research_cancelled,
    make_research_state,
    make_research_submitted,
    utc_now_iso,
)
from app.models.jobs import JobRecord
from app.orchestration.coordinator import ResearchCoordinator
from app.storage.base import SessionStoreProtocol

logger = logging.getLogger(__name__)

_MAX_TERMINAL_HISTORY = 100
# Seconds an owning socket may be gone before its active job can be taken over by a new submit.
_ORPHAN_GRACE_SECONDS = 10.0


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
        self._user_submit_locks: dict[str, asyncio.Lock] = {}
        self._user_connections: dict[str, set[WebSocket]] = {}
        self._socket_users: dict[WebSocket, str] = {}
        self._active_jobs: dict[str, JobRecord] = {}
        # request_id -> socket that submitted the job; and monotonic time the owner went away.
        self._job_owners: dict[str, WebSocket] = {}
        self._owner_gone_at: dict[str, float] = {}
        # (user_id, command_id) claimed by a command still running; claimed before any await.
        self._inflight_commands: set[tuple[str, str]] = set()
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
            self._job_owners.pop(job.request_id, None)
            self._owner_gone_at.pop(job.request_id, None)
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
        now = time.monotonic()
        if user_id is not None:
            conns = self._user_connections.get(user_id)
            if conns is not None:
                conns.discard(websocket)
                if not conns:
                    self._user_connections.pop(user_id, None)
        for rid, owner in list(self._job_owners.items()):
            if owner is websocket:
                survivors = self._user_connections.get(user_id, set()) if user_id else set()
                if survivors:
                    self._job_owners[rid] = next(iter(survivors))
                else:
                    self._owner_gone_at.setdefault(rid, now)

    def _adopt_active_job(self, websocket: WebSocket, user_id: str) -> None:
        """Make websocket the owner of the user's active job (reconnect / second socket)."""
        job = self._active_jobs.get(user_id)
        if job is None:
            return
        self._job_owners[job.request_id] = websocket
        self._owner_gone_at.pop(job.request_id, None)

    def _stamp_envelope(self, payload: dict[str, Any]) -> dict[str, Any]:
        if "eventVersion" in payload:
            return payload
        stamped = dict(payload)
        stamped.setdefault("eventVersion", 1)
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

    def _claim_command(self, user_id: str, command_id: str | None) -> bool:
        """Atomically claim a commandId (no await between check and claim). False = duplicate."""
        if not command_id:
            return True
        key = (user_id, command_id)
        if key in self._inflight_commands or self._is_duplicate_command(user_id, command_id):
            return False
        self._inflight_commands.add(key)
        return True

    def _release_command(self, user_id: str, command_id: str | None) -> None:
        if command_id:
            self._inflight_commands.discard((user_id, command_id))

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
        replace_active: bool = False,
    ) -> tuple[str, dict[str, Any] | None]:
        """Submit a new research job, enforcing per-user single-active-job and idempotency."""
        if not self._claim_command(user_id, command_id):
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

        try:
            submit_lock = self._user_submit_locks.setdefault(user_id, asyncio.Lock())
            async with submit_lock:
                return await self._submit_job_claimed(
                    request_id=request_id,
                    query=query,
                    mode=mode,
                    websocket=websocket,
                    user_id=user_id,
                    command_id=command_id,
                    replace_active=replace_active,
                )
        finally:
            self._release_command(user_id, command_id)

    async def _submit_job_claimed(
        self,
        *,
        request_id: str,
        query: str,
        mode: Literal["voice", "text"],
        websocket: WebSocket | None,
        user_id: str,
        command_id: str | None,
        replace_active: bool = False,
    ) -> tuple[str, dict[str, Any] | None]:
        await self._reclaim_orphaned_job(user_id, request_id, replace_active=replace_active)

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
            if websocket is not None:
                self._job_owners[request_id] = websocket
                self._owner_gone_at.pop(request_id, None)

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

    def _is_orphaned(self, job: JobRecord) -> bool:
        """True if the owner has been gone past the grace period and the user has no live socket."""
        gone = self._owner_gone_at.get(job.request_id)
        if gone is None or self._user_connections.get(job.user_id):
            return False
        return time.monotonic() - gone >= _ORPHAN_GRACE_SECONDS

    async def _force_terminalize(self, job: JobRecord, reason: str) -> None:
        """Cancel a job that has no running task (e.g. recovered queued job): nothing else will."""
        session = job.browser_session
        job.browser_session = None
        if session is not None:
            try:
                await session.close()
            except Exception:
                logger.exception("Error closing browser session during force-cancel")
        if job.state not in ("completed", "failed", "cancelled"):
            prev = job.state
            job.state = "cancelled"  # type: ignore[assignment]
            job.active_source_id = None
            job.updated_at = utc_now_iso()
            if self._session_store is not None:
                try:
                    self._session_store.save_job(job, user_id=job.user_id)
                except Exception:
                    logger.exception("Failed to persist force-cancelled job")
            logbook = getattr(self._coordinator, "logbook", None)
            if logbook is not None:
                try:
                    logbook.record(
                        request_id=job.request_id,
                        event="job_summary",
                        to_state="cancelled",
                        duration_ms=0,
                        valid=True,
                        detail=reason,
                        metadata={"forced": True, "from_state": prev},
                    )
                except Exception:
                    logger.exception("Failed to write logbook entry for force-cancelled job")
            ev = make_research_cancelled(job.request_id, reason=reason)
            job.final_event = ev
        job.done_event.set()
        await self._release_active_slot(job)
        if job.final_event is not None:
            await self.broadcast(job.final_event, user_id=job.user_id)

    async def _reclaim_orphaned_job(
        self, user_id: str, new_request_id: str, *, replace_active: bool = False
    ) -> None:
        """Cancel an active job when orphaned or explicitly replaced so a fresh submit succeeds."""
        job = self._active_jobs.get(user_id)
        if job is None or job.request_id == new_request_id:
            return
        if not replace_active and not self._is_orphaned(job):
            return
        reason = (
            "Replaced by new research query"
            if replace_active
            else "Orphaned job replaced by new submit"
        )
        logger.info(
            "Cancelling active job to accept new submit",
            extra={
                "active_request_id": job.request_id,
                "new_request_id": new_request_id,
                "replace_active": replace_active,
            },
        )
        job.cancel_event.set()
        if job.task is None or job.task.done():
            await self._force_terminalize(job, reason)
            return
        if self._coordinator is not None:
            await self._coordinator.handle_stop_research(job)
        try:
            await asyncio.wait_for(job.done_event.wait(), timeout=5.0)
        except asyncio.TimeoutError:
            logger.warning("Active job did not finish cancelling cleanly; cancelling task", extra={"request_id": job.request_id})
            job.task.cancel()
            await asyncio.gather(job.task, return_exceptions=True)
            if not job.done_event.is_set() or job.state not in ("completed", "failed", "cancelled"):
                await self._force_terminalize(job, reason)

    async def _run_job(self, job: JobRecord) -> None:
        assert self._coordinator is not None, "ResearchCoordinator must be set on JobManager"
        try:
            await self._coordinator.run(job)
        finally:
            async with self._lock:
                self._job_owners.pop(job.request_id, None)
                self._owner_gone_at.pop(job.request_id, None)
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

    async def _run_job_command(
        self,
        command: str,
        request_id: str,
        user_id: str,
        command_id: str | None,
        call: Any,
    ) -> dict[str, Any] | None:
        """Claim commandId atomically, run `call(job)`, record on success, release the claim."""
        assert self._coordinator is not None
        if not self._claim_command(user_id, command_id):
            return None
        try:
            job, err = self._resolve_active_job(request_id, command, user_id=user_id)
            if err is not None or job is None:
                return err
            result_err = await call(job)
            if result_err is None:
                self._record_command(
                    user_id, command_id, request_id=request_id, command_type=command
                )
            return result_err
        finally:
            self._release_command(user_id, command_id)

    async def save_highlight(
        self,
        request_id: str,
        *,
        source_id: str | None = None,
        text: str | None = None,
        title: str | None = None,
        url: str | None = None,
        match_query: str | None = None,
        user_id: str = "local",
        command_id: str | None = None,
    ) -> dict[str, Any] | None:
        assert self._coordinator is not None
        kwargs: dict[str, Any] = {"source_id": source_id}
        if text is not None:
            kwargs["text"] = text
        if title is not None:
            kwargs["title"] = title
        if url is not None:
            kwargs["url"] = url
        if match_query is not None:
            kwargs["match_query"] = match_query
        return await self._run_job_command(
            "save_highlight",
            request_id,
            user_id,
            command_id,
            lambda job: self._coordinator.handle_save_highlight(job, **kwargs),  # type: ignore[union-attr]
        )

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
        return await self._run_job_command(
            "add_note",
            request_id,
            user_id,
            command_id,
            lambda job: self._coordinator.handle_add_note(  # type: ignore[union-attr]
                job, source_id=source_id, text=text, highlight_id=highlight_id
            ),
        )

    async def next_source(
        self,
        request_id: str,
        *,
        user_id: str = "local",
        command_id: str | None = None,
        source_id: str | None = None,
        target_source_id: str | None = None,
    ) -> dict[str, Any] | None:
        assert self._coordinator is not None
        kwargs: dict[str, Any] = {"source_id": source_id}
        if target_source_id is not None:
            kwargs["target_source_id"] = target_source_id
        return await self._run_job_command(
            "next_source",
            request_id,
            user_id,
            command_id,
            lambda job: self._coordinator.handle_next_source(job, **kwargs),  # type: ignore[union-attr]
        )

    async def skip_source(
        self,
        request_id: str,
        *,
        user_id: str = "local",
        command_id: str | None = None,
        source_id: str | None = None,
        target_source_id: str | None = None,
    ) -> dict[str, Any] | None:
        assert self._coordinator is not None
        kwargs: dict[str, Any] = {"source_id": source_id}
        if target_source_id is not None:
            kwargs["target_source_id"] = target_source_id
        return await self._run_job_command(
            "skip_source",
            request_id,
            user_id,
            command_id,
            lambda job: self._coordinator.handle_skip_source(job, **kwargs),  # type: ignore[union-attr]
        )

    async def stop_job(
        self,
        request_id: str,
        *,
        user_id: str = "local",
        command_id: str | None = None,
    ) -> bool:
        """Signal cooperative cancellation to the matching active job."""
        if not self._claim_command(user_id, command_id):
            return True
        try:
            async with self._lock:
                job = self._active_jobs.get(user_id)
                if job is None or (request_id and job.request_id != request_id):
                    return False
                logger.info("Stopping active job", extra={"request_id": job.request_id})
                job.cancel_event.set()

            if job.task is None or job.task.done():
                await self._force_terminalize(job, reason="Stopped by user")
            else:
                if self._coordinator is not None:
                    await self._coordinator.handle_stop_research(job)
                if (
                    job.state in ("discovering", "awaiting_review", "reviewing")
                    and not job.done_event.is_set()
                    and not job.command_lock.locked()
                ):
                    try:
                        await asyncio.wait_for(job.done_event.wait(), timeout=1.5)
                    except asyncio.TimeoutError:
                        logger.warning(
                            "Active job did not stop within timeout; cancelling task",
                            extra={"request_id": job.request_id, "state": job.state},
                        )
                        job.task.cancel()
                        await asyncio.gather(job.task, return_exceptions=True)
                        if not job.done_event.is_set() or job.state not in (
                            "completed",
                            "failed",
                            "cancelled",
                        ):
                            await self._force_terminalize(job, reason="Stopped by user")
            self._record_command(
                user_id, command_id, request_id=job.request_id, command_type="stop_research"
            )
            return True
        finally:
            self._release_command(user_id, command_id)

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
        if self._session_store is not None:
            try:
                summaries = self._session_store.list_sessions(limit=1, user_id=user_id)
                if summaries:
                    latest_id = summaries[0].get("id") or summaries[0].get("requestId")
                    if isinstance(latest_id, str) and latest_id:
                        loaded = self._session_store.load_job(latest_id, user_id=user_id)
                        if loaded is not None:
                            return build_research_state_event(loaded)
            except Exception:
                logger.exception(
                    "Failed to load latest persisted session for state snapshot",
                    extra={"user_id": user_id},
                )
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
        if websocket in self._socket_users:
            self._adopt_active_job(websocket, user_id)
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
        self._adopt_active_job(websocket, user_id)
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
                self._owner_gone_at[job.request_id] = float("-inf")  # no owner after restart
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
