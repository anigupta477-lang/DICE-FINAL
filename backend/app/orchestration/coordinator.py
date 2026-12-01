"""Coordinates the 3-agent DICE pipeline: Scout Swarm -> Synthesis -> Gatekeeper."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any

from app.adapters.research_engine import ResearchEngineAdapter
from app.agents.gatekeeper.agent import GatekeeperAgent
from app.agents.synthesis.agent import SynthesisAgent
from app.config import Settings
from app.models.events import (
    AgentId,
    AgentStatus,
    ResearchState,
    make_agent_status,
    make_gatekeeper_validation,
    make_research_completed,
    make_research_failed,
    make_research_stopped,
    make_source_completed,
    make_source_discovered,
    make_source_processing,
    make_synthesis_progress,
    utc_now_iso,
)
from app.models.jobs import JobRecord
from app.models.research import FindingItem, ProcessingError, ResearchProgressEvent
from app.orchestration.lifecycle import AgentStateMachine, JobWorkflowStateMachine
from app.orchestration.logbook import WorkflowLogbook

logger = logging.getLogger(__name__)

BroadcastFn = Callable[[dict[str, Any]], Awaitable[None]]

_FATAL_ENGINE_STAGES = frozenset({"discovery", "browser", "validation"})
_DEFAULT_ENGINE_ERROR = "Research engine failed to extract usable sources."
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


def _extract_engine_error_message(processing_errors: list[ProcessingError]) -> str:
    """Extract a safe, deduplicated error summary from engine processing_errors."""
    if not processing_errors:
        return _DEFAULT_ENGINE_ERROR

    fatal_errors = [
        err for err in processing_errors if err.stage.strip().lower() in _FATAL_ENGINE_STAGES
    ]
    candidates = fatal_errors if fatal_errors else processing_errors

    seen: set[str] = set()
    messages: list[str] = []
    for err in candidates:
        safe_msg = _sanitize_error_message(err.message)
        if safe_msg and safe_msg not in seen:
            seen.add(safe_msg)
            messages.append(safe_msg)

    return "; ".join(messages) if messages else _DEFAULT_ENGINE_ERROR


class ResearchCoordinator:
    """Executes a single JobRecord through Scout Swarm, Synthesis, and Gatekeeper."""

    def __init__(
        self,
        *,
        settings: Settings,
        research_engine: ResearchEngineAdapter,
        synthesis_agent: SynthesisAgent,
        gatekeeper_agent: GatekeeperAgent,
        broadcast: BroadcastFn,
        logbook: WorkflowLogbook | None = None,
    ) -> None:
        self.settings = settings
        self.research_engine = research_engine
        self.synthesis_agent = synthesis_agent
        self.gatekeeper_agent = gatekeeper_agent
        self.broadcast = broadcast
        self.logbook = logbook

    def _transition_job(
        self,
        job: JobRecord,
        job_sm: JobWorkflowStateMachine,
        next_state: ResearchState,
        *,
        reason: str | None = None,
    ) -> None:
        job.state = next_state
        job_sm.transition(next_state, reason=reason)

    async def _emit_agent(
        self,
        job: JobRecord,
        agent_id: AgentId,
        status: AgentStatus,
        detail: str | None = None,
        *,
        agent_sm: AgentStateMachine | None = None,
    ) -> None:
        if agent_sm is not None:
            agent_sm.transition(agent_id, status, detail=detail)
        event = make_agent_status(job.request_id, agent_id, status, detail=detail)
        job.agent_statuses[agent_id] = event
        job.updated_at = event["payload"]["timestamp"]
        await self.broadcast(event)

    async def run(self, job: JobRecord) -> None:
        """Execute the full pipeline, guaranteeing a terminal state."""
        active_agent: AgentId = "scout_swarm"
        job_sm = JobWorkflowStateMachine(
            request_id=job.request_id,
            initial_state=job.state,
            logbook=self.logbook,
        )
        agent_sm = AgentStateMachine(
            request_id=job.request_id,
            logbook=self.logbook,
        )
        if self.logbook is not None:
            self.logbook.record(
                request_id=job.request_id,
                event="job_started",
                to_state=job.state,
                detail=job.query,
                metadata={"mode": job.mode, "max_sources": self.settings.dice_max_sources},
            )
        try:
            # Stage 1 & 2: Scout Swarm + Sequential Playwright Research Engine
            self._transition_job(job, job_sm, "research_running", reason="Discovering sources")
            await self._emit_agent(
                job, "scout_swarm", "running", "Discovering sources", agent_sm=agent_sm
            )

            async def on_engine_progress(progress: ResearchProgressEvent) -> None:
                ts = progress.timestamp or utc_now_iso()
                if progress.event_type == "sources_discovered":
                    capped = progress.sources[: self.settings.dice_max_sources]
                    job.sources_discovered = capped
                    self._transition_job(
                        job, job_sm, "research_running", reason=f"Discovered {len(capped)} sources"
                    )
                    job.updated_at = ts
                    await self.broadcast(
                        make_source_discovered(job.request_id, capped, timestamp=ts)
                    )
                elif progress.event_type == "source_processing":
                    self._transition_job(
                        job,
                        job_sm,
                        "source_processing",
                        reason=f"Processing {progress.source_id or 'source'}",
                    )
                    ev = make_source_processing(
                        job.request_id,
                        source_id=progress.source_id or "",
                        url=progress.url or "",
                        title=progress.title or "",
                        index=progress.index or 1,
                        total=progress.total or len(job.sources_discovered),
                        timestamp=ts,
                    )
                    job.active_source_event = ev
                    job.updated_at = ts
                    await self.broadcast(ev)
                elif progress.event_type in ("source_completed", "source_failed", "source_skipped"):
                    status_map = {
                        "source_completed": "completed",
                        "source_failed": "failed",
                        "source_skipped": "skipped",
                    }
                    src_id = progress.source_id or ""
                    ev = make_source_completed(
                        job.request_id,
                        source_id=src_id,
                        status=status_map[progress.event_type],  # type: ignore[arg-type]
                        snippet=progress.snippet,
                        timestamp=ts,
                    )
                    job.sources_completed[src_id] = ev
                    job.active_source_event = None
                    job.updated_at = ts
                    if self.logbook is not None:
                        self.logbook.record(
                            request_id=job.request_id,
                            event=progress.event_type,
                            agent_id="scout_swarm",
                            detail=progress.error or src_id,
                        )
                    await self.broadcast(ev)

            engine_result = await self.research_engine.run(
                job.query,
                request_id=job.request_id,
                max_sources=self.settings.dice_max_sources,
                progress_callback=on_engine_progress,
                cancel_event=job.cancel_event,
            )

            if job.cancel_event.is_set() or engine_result.completion_status == "cancelled":
                await self._handle_cancelled(job, active_agent, job_sm=job_sm, agent_sm=agent_sm)
                return

            if engine_result.completion_status == "failed":
                error_msg = _extract_engine_error_message(engine_result.processing_errors)
                await self._emit_agent(
                    job, "scout_swarm", "error", error_msg, agent_sm=agent_sm
                )
                await self._handle_failure(job, error_msg, job_sm=job_sm)
                return

            await self._emit_agent(
                job,
                "scout_swarm",
                "completed",
                f"Processed {len(engine_result.sources_processed)} sources",
                agent_sm=agent_sm,
            )

            # Stage 3: Synthesis Agent (Ollama)
            active_agent = "synthesis"
            self._transition_job(job, job_sm, "synthesis_running", reason="Synthesizing findings")
            await self._emit_agent(
                job, "synthesis", "running", "Synthesizing findings", agent_sm=agent_sm
            )

            async def on_synthesis_progress(
                pct: int,
                step: str,
                findings: list[FindingItem] | None,
            ) -> None:
                job.synthesis_progress = pct
                job.synthesis_step = step
                ev = make_synthesis_progress(job.request_id, pct, step, findings=findings)
                job.updated_at = ev["payload"]["timestamp"]
                await self.broadcast(ev)

            synthesis_result = await self.synthesis_agent.synthesize(
                query=job.query,
                engine_result=engine_result,
                cancel_event=job.cancel_event,
                on_progress=on_synthesis_progress,
            )

            if job.cancel_event.is_set():
                await self._handle_cancelled(job, active_agent, job_sm=job_sm, agent_sm=agent_sm)
                return

            await self._emit_agent(
                job, "synthesis", "completed", "Synthesis complete", agent_sm=agent_sm
            )

            # Stage 4: Gatekeeper Agent (Deterministic + Ollama)
            active_agent = "gatekeeper"
            self._transition_job(
                job, job_sm, "validation_running", reason="Validating citations and evidence"
            )
            await self._emit_agent(
                job,
                "gatekeeper",
                "running",
                "Validating citations and evidence",
                agent_sm=agent_sm,
            )
            job.validation_status = "running"
            await self.broadcast(
                make_gatekeeper_validation(
                    job.request_id,
                    "running",
                    notes="Verifying source attribution and evidence support",
                )
            )

            gatekeeper_result = await self.gatekeeper_agent.validate(
                query=job.query,
                engine_result=engine_result,
                synthesis=synthesis_result,
                cancel_event=job.cancel_event,
            )

            if job.cancel_event.is_set():
                await self._handle_cancelled(job, active_agent, job_sm=job_sm, agent_sm=agent_sm)
                return

            job.validation_status = gatekeeper_result.status
            job.validation_notes = gatekeeper_result.notes
            await self.broadcast(
                make_gatekeeper_validation(
                    job.request_id,
                    gatekeeper_result.status,
                    notes=gatekeeper_result.notes,
                )
            )

            if gatekeeper_result.status == "failed":
                await self._emit_agent(
                    job, "gatekeeper", "error", gatekeeper_result.notes, agent_sm=agent_sm
                )
                await self._handle_failure(job, gatekeeper_result.notes, job_sm=job_sm)
                return

            await self._emit_agent(
                job,
                "gatekeeper",
                "completed",
                gatekeeper_result.notes,
                agent_sm=agent_sm,
            )

            # Stage 5: Final Completion (passed or flagged)
            self._transition_job(job, job_sm, "completed", reason=gatekeeper_result.status)
            completed_ev = make_research_completed(
                job.request_id,
                final_answer=synthesis_result.final_answer,
                findings=synthesis_result.findings,
                citations=synthesis_result.citations,
            )
            job.final_event = completed_ev
            job.updated_at = completed_ev["payload"]["timestamp"]
            await self.broadcast(completed_ev)

        except asyncio.CancelledError:
            await self._handle_cancelled(job, active_agent, job_sm=job_sm, agent_sm=agent_sm)
        except Exception as exc:
            logger.exception(
                "Research job failed",
                extra={"request_id": job.request_id, "stage": active_agent},
            )
            safe_error = _sanitize_error_message(str(exc)) or "Unexpected research pipeline error."
            await self._emit_agent(job, active_agent, "error", safe_error, agent_sm=agent_sm)
            await self._handle_failure(job, safe_error, job_sm=job_sm)
        finally:
            if self.logbook is not None:
                summary = job_sm.summary()
                summary["agent_anomalies"] = agent_sm.anomaly_count
                self.logbook.record(
                    request_id=job.request_id,
                    event="job_summary",
                    to_state=job.state,
                    duration_ms=summary["total_duration_ms"],
                    valid=(job_sm.anomaly_count == 0 and agent_sm.anomaly_count == 0),
                    detail=job.error,
                    metadata=summary,
                )

    async def _handle_cancelled(
        self,
        job: JobRecord,
        active_agent: AgentId,
        *,
        job_sm: JobWorkflowStateMachine | None = None,
        agent_sm: AgentStateMachine | None = None,
    ) -> None:
        if job_sm is not None:
            self._transition_job(job, job_sm, "interrupted", reason="Stopped by user")
        else:
            job.state = "interrupted"
        job.active_source_event = None
        await self._emit_agent(
            job, active_agent, "stopped", "Stopped by user", agent_sm=agent_sm
        )
        stopped_ev = make_research_stopped(job.request_id, reason="Stopped by user")
        job.final_event = stopped_ev
        job.updated_at = stopped_ev["payload"]["timestamp"]
        await self.broadcast(stopped_ev)

    async def _handle_failure(
        self,
        job: JobRecord,
        error_message: str,
        *,
        job_sm: JobWorkflowStateMachine | None = None,
    ) -> None:
        if job_sm is not None:
            self._transition_job(job, job_sm, "failed", reason=error_message)
        else:
            job.state = "failed"
        job.active_source_event = None
        job.error = error_message
        failed_ev = make_research_failed(job.request_id, error=error_message)
        job.final_event = failed_ev
        job.updated_at = failed_ev["payload"]["timestamp"]
        await self.broadcast(failed_ev)
