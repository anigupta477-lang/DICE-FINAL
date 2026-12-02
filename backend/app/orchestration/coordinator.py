"""Coordinates the Human-in-the-Loop DICE workflow: Discovery -> Interactive Review -> Gatekeeper."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any

from app.adapters.research_engine import (
    EmptySelectionError,
    EngineCancelledError,
    InteractiveBrowserSession,
    RealResearchEngineAdapter,
    ResearchEngineAdapter,
    ResearchEngineError,
    SourceOpenError,
)
from app.agents.gatekeeper.agent import GatekeeperAgent
from app.agents.synthesis.agent import SynthesisAgent
from app.config import Settings
from app.models.events import (
    AgentId,
    AgentStatus,
    ResearchState,
    make_agent_status,
    make_error,
    make_gatekeeper_validation,
    make_highlight_saved,
    make_note_saved,
    make_research_cancelled,
    make_research_completed,
    make_research_failed,
    make_source_active_changed,
    make_source_failed,
    make_source_queue_ready,
    make_source_reviewed,
    make_source_skipped,
    make_sources_discovered,
    utc_now_iso,
)
from app.models.jobs import JobRecord
from app.models.research import CitationItem, HighlightItem, NoteItem, SourceItem
from app.orchestration.lifecycle import (
    ALLOWED_AGENT_TRANSITIONS,
    ALLOWED_JOB_TRANSITIONS,
    PIPELINE_AGENT_ORDER,
    AgentStateMachine,
    InvalidTransitionError,
    JobWorkflowStateMachine,
)
from app.orchestration.logbook import WorkflowLogbook
from app.storage.session_store import SessionStore

logger = logging.getLogger(__name__)

BroadcastFn = Callable[[dict[str, Any]], Awaitable[None]]

_DEFAULT_ENGINE_ERROR = "Research engine failed to discover usable sources."
_TAVILY_SECRET_RE = re.compile(r"tvly-[A-Za-z0-9_-]+")
_BEARER_SECRET_RE = re.compile(r"Bearer\s+[A-Za-z0-9._\-+/=]+", re.IGNORECASE)
_AUTH_HEADER_RE = re.compile(
    r"(Authorization\s*:\s*)(?!\s*Bearer\b)[^\r\n,;]+",
    re.IGNORECASE,
)
_API_KEY_RE = re.compile(r"(api[_-]?key\s*[:=]\s*)[^\s,;\"']+", re.IGNORECASE)


def _sanitize_error_message(message: str) -> str:
    """Redact API keys, bearer tokens, and auth headers from error strings."""
    cleaned = _TAVILY_SECRET_RE.sub("tvly-[REDACTED]", message)
    cleaned = _BEARER_SECRET_RE.sub("Bearer [REDACTED]", cleaned)
    cleaned = _AUTH_HEADER_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _API_KEY_RE.sub(r"\1[REDACTED]", cleaned)
    return cleaned.strip()


class ResearchCoordinator:
    """Executes a single HITL JobRecord through Discovery, Browser Review, and Gatekeeper."""

    def __init__(
        self,
        *,
        settings: Settings,
        research_engine: ResearchEngineAdapter,
        gatekeeper_agent: GatekeeperAgent,
        broadcast: BroadcastFn,
        synthesis_agent: SynthesisAgent | None = None,
        session_store: SessionStore | None = None,
        logbook: WorkflowLogbook | None = None,
        remote_browser_factory: Callable[[JobRecord], Awaitable[InteractiveBrowserSession]] | None = None,
        on_before_terminal_broadcast: Any = None,
    ) -> None:
        self.settings = settings
        self.research_engine = research_engine
        self.synthesis_agent = synthesis_agent
        self.gatekeeper_agent = gatekeeper_agent
        self.broadcast = broadcast
        self.session_store = session_store or SessionStore(settings.dice_sessions_dir)
        self.logbook = logbook
        self._remote_browser_factory = remote_browser_factory
        self._on_before_terminal_broadcast = on_before_terminal_broadcast
        self._job_sms: dict[str, JobWorkflowStateMachine] = {}
        self._agent_sms: dict[str, AgentStateMachine] = {}
        if settings.dice_synthesis_enabled:
            logger.warning("synthesis disabled in V1 pipeline; DICE_SYNTHESIS_ENABLED ignored")

    def set_before_terminal_broadcast(self, callback: Any) -> None:
        self._on_before_terminal_broadcast = callback

    def _persist(self, job: JobRecord) -> None:
        try:
            self.session_store.save_job(job, user_id=job.user_id)
        except Exception:
            logger.exception(
                "Failed to persist session state",
                extra={"request_id": job.request_id},
            )

    def _transition_job(
        self,
        job: JobRecord,
        job_sm: JobWorkflowStateMachine | None,
        next_state: ResearchState,
        *,
        reason: str | None = None,
    ) -> bool:
        """Validate, then apply a job transition. Return False (nothing mutated) if rejected."""
        sm = job_sm or self._job_sms.get(job.request_id)
        try:
            if sm is not None:
                sm.transition(next_state, reason=reason)
            elif next_state not in ALLOWED_JOB_TRANSITIONS.get(job.state, frozenset()):
                raise InvalidTransitionError(
                    f"Invalid job transition {job.state} -> {next_state}",
                    from_state=job.state,
                    to_state=next_state,
                )
        except InvalidTransitionError:
            logger.warning(
                "Job transition rejected",
                extra={
                    "request_id": job.request_id,
                    "from_state": job.state,
                    "to_state": next_state,
                },
            )
            return False
        job.state = next_state
        job.updated_at = utc_now_iso()
        return True

    async def _emit_agent(
        self,
        job: JobRecord,
        agent_id: AgentId,
        status: AgentStatus,
        detail: str | None = None,
        *,
        agent_sm: AgentStateMachine | None = None,
    ) -> bool:
        """Validate, record, and broadcast an agent status transition. Return False if rejected."""
        sm = agent_sm or self._agent_sms.get(job.request_id)
        from_status: AgentStatus = "idle"
        if sm is not None:
            from_status = sm.states[agent_id]
        else:
            prior_event = job.agent_statuses.get(agent_id)
            if prior_event is not None:
                from_status = prior_event["payload"]["status"]

        try:
            if sm is not None:
                sm.transition(agent_id, status, detail=detail)
            else:
                if status not in ALLOWED_AGENT_TRANSITIONS.get(from_status, frozenset()):
                    raise InvalidTransitionError(
                        f"Invalid agent transition {agent_id}: {from_status} -> {status}",
                        from_state=from_status,
                        to_state=status,
                    )
                if status == "running":
                    highest_stage = max(
                        (
                            PIPELINE_AGENT_ORDER[aid]
                            for aid, ev in job.agent_statuses.items()
                            if aid in PIPELINE_AGENT_ORDER
                            and ev["payload"]["status"] != "idle"
                        ),
                        default=-1,
                    )
                    if PIPELINE_AGENT_ORDER[agent_id] < highest_stage:
                        raise InvalidTransitionError(
                            f"Agent {agent_id} cannot start after higher pipeline stage",
                            from_state=from_status,
                            to_state=status,
                        )
        except InvalidTransitionError:
            logger.warning(
                "Agent transition rejected",
                extra={
                    "request_id": job.request_id,
                    "agent_id": agent_id,
                    "from_status": from_status,
                    "to_status": status,
                },
            )
            return False

        event = make_agent_status(job.request_id, agent_id, status, detail=detail)
        job.agent_statuses[agent_id] = event
        job.updated_at = event["payload"]["timestamp"]
        await self.broadcast(event)
        return True

    async def _close_browser(self, job: JobRecord) -> None:
        session = job.browser_session
        job.browser_session = None
        if session is not None:
            try:
                await session.close()
            except Exception:
                logger.exception(
                    "Error closing browser session",
                    extra={"request_id": job.request_id},
                )

    def _find_source(self, job: JobRecord, source_id: str | None) -> tuple[int, SourceItem] | None:
        if source_id is None:
            return None
        for idx, src in enumerate(job.sources):
            if src.id == source_id:
                return idx, src
        return None

    async def _open_source_at(self, job: JobRecord, index: int) -> None:
        src = job.sources[index]
        if not self._transition_job(job, None, "reviewing", reason=f"Opening {src.id}"):
            return
        job.active_source_id = src.id

        if job.browser_session is None:
            raise ResearchEngineError("Browser session is not open.")

        try:
            opened = await job.browser_session.open_source(
                src.url,
                cancel_event=job.cancel_event,
            )
            src.status = "reviewing"
            src.error = None
            if not src.title and opened.title:
                src.title = opened.title
            job.updated_at = utc_now_iso()
            self._persist(job)
            await self.broadcast(
                make_source_active_changed(
                    job.request_id,
                    source_id=src.id,
                    url=src.url,
                    title=src.title,
                    domain=src.domain,
                    index=index + 1,
                    total=len(job.sources),
                    status="reviewing",
                )
            )
        except EngineCancelledError:
            raise
        except SourceOpenError as exc:
            safe_err = _sanitize_error_message(str(exc)) or "Failed to load source."
            src.status = "failed"
            src.error = safe_err
            job.updated_at = utc_now_iso()
            self._persist(job)
            await self.broadcast(make_source_failed(job.request_id, src.id, safe_err))
            await self.broadcast(
                make_source_active_changed(
                    job.request_id,
                    source_id=src.id,
                    url=src.url,
                    title=src.title,
                    domain=src.domain,
                    index=index + 1,
                    total=len(job.sources),
                    status="failed",
                    error=safe_err,
                )
            )
        except Exception as exc:
            safe_err = _sanitize_error_message(str(exc)) or "Failed to load source."
            src.status = "failed"
            src.error = safe_err
            job.updated_at = utc_now_iso()
            self._persist(job)
            await self.broadcast(make_source_failed(job.request_id, src.id, safe_err))
            await self.broadcast(
                make_source_active_changed(
                    job.request_id,
                    source_id=src.id,
                    url=src.url,
                    title=src.title,
                    domain=src.domain,
                    index=index + 1,
                    total=len(job.sources),
                    status="failed",
                    error=safe_err,
                )
            )

    async def run(self, job: JobRecord) -> None:
        """Run discovery, open first source in headed browser, and wait until session finishes."""
        job_sm = JobWorkflowStateMachine(
            request_id=job.request_id,
            initial_state=job.state,
            logbook=self.logbook,
        )
        self._job_sms[job.request_id] = job_sm
        # V1 pipeline does not wire SynthesisAgent (make_research_completed sets synthesisDisabled=True),
        # so AgentStateMachine must treat synthesis as disabled regardless of dice_synthesis_enabled.
        agent_sm = AgentStateMachine(
            request_id=job.request_id,
            logbook=self.logbook,
            synthesis_enabled=False,
            enforce_prerequisites=True,
        )
        self._agent_sms[job.request_id] = agent_sm
        if self.logbook is not None:
            self.logbook.record(
                request_id=job.request_id,
                event="job_started",
                to_state=job.state,
                detail=job.query,
                metadata={
                    "mode": job.mode,
                    "max_sources": self.settings.dice_max_sources,
                    "synthesis_enabled": self.settings.dice_synthesis_enabled,
                },
            )

        try:
            if job.state != "discovering" and not self._transition_job(
                job, job_sm, "discovering", reason="Discovering sources"
            ):
                await self._handle_failure(job, "Invalid job state at start.", job_sm=job_sm)
                return
            self._persist(job)
            await self._emit_agent(job, "scout_swarm", "running", "Discovering sources")

            discovered = await self.research_engine.discover_sources(
                job.query,
                max_sources=self.settings.dice_max_sources,
                cancel_event=job.cancel_event,
            )

            if job.cancel_event.is_set():
                await self._handle_cancelled(job, job_sm=job_sm, reason="Stopped by user")
                return

            if not discovered:
                msg = _DEFAULT_ENGINE_ERROR
                await self._emit_agent(job, "scout_swarm", "error", msg)
                await self._handle_failure(job, msg, job_sm=job_sm)
                return

            capped = discovered[: self.settings.dice_max_sources]
            job.sources = [
                SourceItem(
                    id=src.id,
                    url=src.url,
                    title=src.title,
                    domain=src.domain,
                    order=idx,
                    status="queued",
                )
                for idx, src in enumerate(capped, start=1)
            ]

            if not self._transition_job(
                job,
                job_sm,
                "awaiting_review",
                reason=f"Discovered {len(job.sources)} sources",
            ):
                await self._handle_failure(job, "Invalid job state after discovery.", job_sm=job_sm)
                return
            self._persist(job)

            await self._emit_agent(
                job,
                "scout_swarm",
                "completed",
                f"Discovered {len(job.sources)} candidate sources",
            )
            await self.broadcast(make_sources_discovered(job.request_id, job.sources))
            await self.broadcast(make_source_queue_ready(job.request_id, job.sources))

            if job.cancel_event.is_set():
                await self._handle_cancelled(job, job_sm=job_sm, reason="Stopped by user")
                return

            if (
                self._remote_browser_factory is not None
                and self.settings.dice_browser_mode == "remote"
                and isinstance(self.research_engine, RealResearchEngineAdapter)
            ):
                job.browser_session = await self.research_engine.open_browser_session(
                    session_factory=lambda: self._remote_browser_factory(job)
                )
            else:
                job.browser_session = await self.research_engine.open_browser_session()

            if job.cancel_event.is_set():
                await self._handle_cancelled(job, job_sm=job_sm, reason="Stopped by user")
                return

            async with job.command_lock:
                if job.cancel_event.is_set():
                    await self._handle_cancelled(job, job_sm=job_sm, reason="Stopped by user")
                    return
                await self._open_source_at(job, 0)
                if job.cancel_event.is_set():
                    # Stop arrived while the source was opening (command_lock was held).
                    await self._handle_cancelled(job, job_sm=job_sm, reason="Stopped by user")
                    return

            # Park until interactive commands complete or cancel the session
            await job.done_event.wait()

        except EngineCancelledError:
            await self._handle_cancelled(job, job_sm=job_sm, reason="Stopped by user")
        except asyncio.CancelledError:
            await self._handle_cancelled(job, job_sm=job_sm, reason="Stopped by user")
        except Exception as exc:
            logger.exception("Research session failed", extra={"request_id": job.request_id})
            safe_error = _sanitize_error_message(str(exc)) or _DEFAULT_ENGINE_ERROR
            if agent_sm.states["scout_swarm"] in ("idle", "running", "waiting"):
                await self._emit_agent(job, "scout_swarm", "error", safe_error)
            await self._handle_failure(job, safe_error, job_sm=job_sm)
        finally:
            await self._close_browser(job)
            job.done_event.set()
            self._job_sms.pop(job.request_id, None)
            self._agent_sms.pop(job.request_id, None)
            if self.logbook is not None:
                summary = job_sm.summary()
                self.logbook.record(
                    request_id=job.request_id,
                    event="job_summary",
                    to_state=job.state,
                    duration_ms=summary["total_duration_ms"],
                    valid=(job_sm.anomaly_count == 0),
                    detail=job.error,
                    metadata=summary,
                )

    async def handle_save_highlight(
        self,
        job: JobRecord,
        *,
        source_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Capture the active browser selection verbatim as a HighlightItem."""
        async with job.command_lock:
            if job.state != "reviewing" or job.active_source_id is None:
                return make_error(
                    code="INVALID_STATE",
                    message="Cannot save highlight when no source is actively under review.",
                    request_id=job.request_id,
                    command="save_highlight",
                )

            found = self._find_source(job, job.active_source_id)
            if found is None:
                return make_error(
                    code="INVALID_SOURCE",
                    message="Active source not found in session.",
                    request_id=job.request_id,
                    command="save_highlight",
                )
            _, active_src = found

            if source_id is not None and source_id != active_src.id:
                return make_error(
                    code="SOURCE_MISMATCH",
                    message=f"sourceId '{source_id}' does not match active source '{active_src.id}'.",
                    request_id=job.request_id,
                    command="save_highlight",
                )

            if active_src.status == "failed":
                return make_error(
                    code="SOURCE_FAILED",
                    message="Cannot capture highlight from a failed source.",
                    request_id=job.request_id,
                    command="save_highlight",
                )

            err = await self._ensure_browser_session(job, command="save_highlight")
            if err is not None:
                return err

            try:
                captured = await job.browser_session.capture_selection()
            except EmptySelectionError as exc:
                return make_error(
                    code="EMPTY_SELECTION",
                    message=str(exc),
                    request_id=job.request_id,
                    command="save_highlight",
                )
            except ResearchEngineError as exc:
                return make_error(
                    code="CAPTURE_FAILED",
                    message=_sanitize_error_message(str(exc)) or "Failed to capture selection.",
                    request_id=job.request_id,
                    command="save_highlight",
                )

            now = utc_now_iso()
            hl = HighlightItem(
                id=f"hl-{len(job.highlights) + 1}",
                requestId=job.request_id,
                sourceId=active_src.id,
                sourceTitle=active_src.title,
                sourceUrl=active_src.url,
                passage=captured.passage,
                capturedAt=now,
                start_offset=captured.start_offset,
                end_offset=captured.end_offset,
                heading_path=captured.heading_path,
            )
            job.highlights.append(hl)

            citation = CitationItem(
                id=f"cit-{len(job.citations) + 1}",
                sourceId=active_src.id,
                title=active_src.title,
                url=active_src.url,
                domain=active_src.domain,
                quote=captured.passage,
            )
            job.citations.append(citation)
            job.updated_at = now
            self._persist(job)

            await self.broadcast(make_highlight_saved(job.request_id, hl, timestamp=now))
            if job.cancel_event.is_set() and job.state not in ("completed", "failed", "cancelled"):
                await self._handle_cancelled(job, reason="Stopped by user")
            return None

    async def handle_add_note(
        self,
        job: JobRecord,
        *,
        source_id: str,
        text: str,
        highlight_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Attach a personal user note to a source (and optionally a highlight)."""
        async with job.command_lock:
            if job.state not in ("awaiting_review", "reviewing"):
                return make_error(
                    code="INVALID_STATE",
                    message="Cannot add note outside an active review session.",
                    request_id=job.request_id,
                    command="add_note",
                )

            cleaned_text = text.strip()
            if not cleaned_text:
                return make_error(
                    code="EMPTY_NOTE",
                    message="Note text must not be empty.",
                    request_id=job.request_id,
                    command="add_note",
                )

            if self._find_source(job, source_id) is None:
                return make_error(
                    code="INVALID_SOURCE",
                    message=f"Source '{source_id}' not found in session.",
                    request_id=job.request_id,
                    command="add_note",
                )

            if highlight_id is not None:
                linked = next((h for h in job.highlights if h.id == highlight_id), None)
                if linked is None:
                    return make_error(
                        code="INVALID_HIGHLIGHT",
                        message=f"Highlight '{highlight_id}' not found in session.",
                        request_id=job.request_id,
                        command="add_note",
                    )
                if linked.sourceId != source_id:
                    return make_error(
                        code="HIGHLIGHT_SOURCE_MISMATCH",
                        message=f"Highlight '{highlight_id}' belongs to source '{linked.sourceId}', not '{source_id}'.",
                        request_id=job.request_id,
                        command="add_note",
                    )

            now = utc_now_iso()
            note = NoteItem(
                id=f"note-{len(job.notes) + 1}",
                requestId=job.request_id,
                sourceId=source_id,
                highlightId=highlight_id,
                text=cleaned_text,
                createdAt=now,
            )
            job.notes.append(note)
            job.updated_at = now
            self._persist(job)

            await self.broadcast(make_note_saved(job.request_id, note, timestamp=now))
            if job.cancel_event.is_set() and job.state not in ("completed", "failed", "cancelled"):
                await self._handle_cancelled(job, reason="Stopped by user")
            return None

    async def _ensure_browser_session(
        self, job: JobRecord, *, command: str
    ) -> dict[str, Any] | None:
        """Ensure job.browser_session is active, lazily recreating it on recovery."""
        if job.browser_session is not None:
            return None
        if (
            self._remote_browser_factory is not None
            and self.settings.dice_browser_mode == "remote"
        ):
            job.browser_session = await self._remote_browser_factory(job)
            return None
        if self.settings.dice_browser_mode == "local":
            try:
                job.browser_session = await self.research_engine.open_browser_session()
            except ResearchEngineError as exc:
                return make_error(
                    code="BROWSER_UNAVAILABLE",
                    message=_sanitize_error_message(str(exc)) or "Browser session is not active.",
                    request_id=job.request_id,
                    command=command,
                )
            return None
        return make_error(
            code="BROWSER_UNAVAILABLE",
            message="Browser session is not active.",
            request_id=job.request_id,
            command=command,
        )

    async def _require_active_review_session(
        self, job: JobRecord, *, command: str, invalid_state_message: str
    ) -> dict[str, Any] | None:
        if job.state != "reviewing" or job.active_source_id is None:
            return make_error(
                code="INVALID_STATE",
                message=invalid_state_message,
                request_id=job.request_id,
                command=command,
            )
        return await self._ensure_browser_session(job, command=command)

    async def _advance_source_command(
        self,
        job: JobRecord,
        *,
        command: str,
        source_id: str | None,
        invalid_state_message: str,
        mark_status: str,
    ) -> dict[str, Any] | None:
        """Shared handler for next_source and skip_source, including recovered awaiting_review jobs."""
        async with job.command_lock:
            is_recovered_awaiting_review = (
                job.state == "awaiting_review"
                and job.active_source_id is None
                and (job.task is None or job.task.done())
            )
            if is_recovered_awaiting_review:
                if source_id is not None:
                    return make_error(
                        code="SOURCE_MISMATCH",
                        message=f"sourceId '{source_id}' does not match active source 'None'.",
                        request_id=job.request_id,
                        command=command,
                    )
                err = await self._ensure_browser_session(job, command=command)
                if err is not None:
                    return err
                await self._advance_or_complete(job)
                if job.cancel_event.is_set() and job.state not in ("completed", "failed", "cancelled"):
                    await self._handle_cancelled(job, reason="Stopped by user")
                return None

            err = await self._require_active_review_session(
                job,
                command=command,
                invalid_state_message=invalid_state_message,
            )
            if err is not None:
                return err

            found = self._find_source(job, job.active_source_id)
            if found is None:
                return make_error(
                    code="INVALID_SOURCE",
                    message="Active source not found in session.",
                    request_id=job.request_id,
                    command=command,
                )
            _, active_src = found
            if source_id is not None and source_id != active_src.id:
                return make_error(
                    code="SOURCE_MISMATCH",
                    message=f"sourceId '{source_id}' does not match active source '{active_src.id}'.",
                    request_id=job.request_id,
                    command=command,
                )

            if active_src.status == "reviewing":
                active_src.status = mark_status  # type: ignore[assignment]
                job.updated_at = utc_now_iso()
                self._persist(job)
                event = (
                    make_source_reviewed(job.request_id, active_src.id)
                    if mark_status == "reviewed"
                    else make_source_skipped(job.request_id, active_src.id)
                )
                await self.broadcast(event)

            await self._advance_or_complete(job)
            if job.cancel_event.is_set() and job.state not in ("completed", "failed", "cancelled"):
                await self._handle_cancelled(job, reason="Stopped by user")
            return None

    async def handle_next_source(
        self,
        job: JobRecord,
        *,
        source_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Mark active source reviewed (unless failed/skipped) and advance or complete."""
        return await self._advance_source_command(
            job,
            command="next_source",
            source_id=source_id,
            invalid_state_message="Cannot advance source outside an active review session.",
            mark_status="reviewed",
        )

    async def handle_skip_source(
        self,
        job: JobRecord,
        *,
        source_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Mark active source skipped (never overwriting failed) and advance or complete."""
        return await self._advance_source_command(
            job,
            command="skip_source",
            source_id=source_id,
            invalid_state_message="Cannot skip source outside an active review session.",
            mark_status="skipped",
        )

    async def _advance_or_complete(self, job: JobRecord) -> None:
        next_idx = next(
            (i for i, s in enumerate(job.sources) if s.status == "queued"),
            None,
        )
        if next_idx is not None:
            try:
                await self._open_source_at(job, next_idx)
            except EngineCancelledError:
                await self._handle_cancelled(job, reason="Stopped by user")
                return
            if job.cancel_event.is_set():
                await self._handle_cancelled(job, reason="Stopped by user")
            return

        if job.state in ("completed", "failed", "cancelled"):
            return

        # All sources reviewed/skipped/failed -> close browser, run deterministic Gatekeeper
        job.active_source_id = None
        await self._close_browser(job)

        job.validation_status = "running"
        await self.broadcast(
            make_gatekeeper_validation(
                job.request_id,
                status="running",
                passed=False,
                notes="Validating structural evidence integrity",
            )
        )
        await self._emit_agent(
            job, "gatekeeper", "running", "Validating structural evidence integrity"
        )
        validation = self.gatekeeper_agent.validate_session(
            request_id=job.request_id,
            query=job.query,
            sources=job.sources,
            highlights=job.highlights,
            notes=job.notes,
            citations=job.citations,
        )
        job.validation_status = validation.validation_status
        job.validation_notes = validation.validation_notes
        job.validation_passed = validation.passed
        job.validation_issues = list(validation.issues)

        await self.broadcast(
            make_gatekeeper_validation(
                job.request_id,
                status=validation.validation_status,
                passed=validation.passed,
                notes=validation.validation_notes,
                issues=validation.issues or None,
            )
        )
        await self._emit_agent(
            job,
            "gatekeeper",
            "completed" if validation.passed else "error",
            validation.validation_notes,
        )

        if not self._transition_job(job, None, "completed", reason=validation.validation_status):
            job.done_event.set()
            return
        self._persist(job)

        completed_ev = make_research_completed(
            job.request_id,
            query=job.query,
            sources=job.sources,
            highlights=job.highlights,
            notes=job.notes,
            citations=job.citations,
            validation_status=validation.validation_status,
            validation_notes=validation.validation_notes,
            passed=validation.passed,
            validation_issues=validation.issues or None,
        )
        job.final_event = completed_ev
        job.updated_at = completed_ev["payload"]["timestamp"]
        if self._on_before_terminal_broadcast is not None:
            await self._on_before_terminal_broadcast(job)
        await self.broadcast(completed_ev)
        job.done_event.set()

    async def handle_stop_research(self, job: JobRecord) -> None:
        """Cooperatively cancel an active HITL session without racing or deadlocking on command_lock (D05)."""
        job.cancel_event.set()
        if job.state in ("awaiting_review", "reviewing") and not job.command_lock.locked():
            async with job.command_lock:
                if not job.done_event.is_set() and job.state not in (
                    "completed",
                    "failed",
                    "cancelled",
                ):
                    await self._handle_cancelled(job, reason="Stopped by user")

    async def _handle_cancelled(
        self,
        job: JobRecord,
        *,
        job_sm: JobWorkflowStateMachine | None = None,
        reason: str = "Stopped by user",
    ) -> None:
        try:
            if job.state in ("completed", "failed", "cancelled"):
                return
            if not self._transition_job(job, job_sm, "cancelled", reason=reason):
                return
            job.active_source_id = None
            await self._close_browser(job)
            self._persist(job)
            cancelled_ev = make_research_cancelled(job.request_id, reason=reason)
            job.final_event = cancelled_ev
            job.updated_at = cancelled_ev["payload"]["timestamp"]
            if self._on_before_terminal_broadcast is not None:
                await self._on_before_terminal_broadcast(job)
            await self.broadcast(cancelled_ev)
        finally:
            # Always unpark run(), even if a cancel lands mid-broadcast.
            job.done_event.set()

    async def _handle_failure(
        self,
        job: JobRecord,
        error_message: str,
        *,
        job_sm: JobWorkflowStateMachine | None = None,
    ) -> None:
        if job.state in ("completed", "failed", "cancelled"):
            job.done_event.set()
            return
        if not self._transition_job(job, job_sm, "failed", reason=error_message):
            job.done_event.set()
            return
        job.active_source_id = None
        job.error = error_message
        await self._close_browser(job)
        self._persist(job)
        failed_ev = make_research_failed(job.request_id, error=error_message)
        job.final_event = failed_ev
        job.updated_at = failed_ev["payload"]["timestamp"]
        if self._on_before_terminal_broadcast is not None:
            await self._on_before_terminal_broadcast(job)
        await self.broadcast(failed_ev)
        job.done_event.set()
