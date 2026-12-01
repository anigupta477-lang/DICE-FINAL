"""Job lifecycle state helpers and implicit workflow monitoring state machines."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from app.models.events import AgentId, AgentStatus, ResearchState, utc_now_iso

if TYPE_CHECKING:
    from app.orchestration.logbook import WorkflowLogbook

logger = logging.getLogger(__name__)

ACTIVE_STATES: frozenset[ResearchState] = frozenset(
    {
        "request_submitted",
        "research_running",
        "source_processing",
        "synthesis_running",
        "validation_running",
    }
)

TERMINAL_STATES: frozenset[ResearchState] = frozenset(
    {
        "completed",
        "failed",
        "interrupted",
    }
)

ALLOWED_JOB_TRANSITIONS: dict[ResearchState, frozenset[ResearchState]] = {
    "idle": frozenset({"request_submitted"}),
    "request_submitted": frozenset({"research_running", "failed", "interrupted"}),
    "research_running": frozenset(
        {"research_running", "source_processing", "synthesis_running", "failed", "interrupted"}
    ),
    "source_processing": frozenset(
        {"source_processing", "synthesis_running", "failed", "interrupted"}
    ),
    "synthesis_running": frozenset({"validation_running", "failed", "interrupted"}),
    "validation_running": frozenset({"completed", "failed", "interrupted"}),
    "completed": frozenset(),
    "failed": frozenset(),
    "interrupted": frozenset(),
}

ALLOWED_AGENT_TRANSITIONS: dict[AgentStatus, frozenset[AgentStatus]] = {
    "idle": frozenset({"running", "waiting", "stopped", "error"}),
    "waiting": frozenset({"running", "stopped", "error"}),
    "running": frozenset({"completed", "error", "stopped", "waiting"}),
    "completed": frozenset(),
    "error": frozenset(),
    "stopped": frozenset(),
}

PIPELINE_AGENT_ORDER: dict[AgentId, int] = {
    "scout_swarm": 0,
    "synthesis": 1,
    "gatekeeper": 2,
}


def is_active_state(state: ResearchState) -> bool:
    """Return True if the job state represents an in-flight job."""
    return state in ACTIVE_STATES


def is_terminal_state(state: ResearchState) -> bool:
    """Return True if the job state is terminal."""
    return state in TERMINAL_STATES


@dataclass(frozen=True)
class StateTransitionRecord:
    """Single observed transition recorded by a monitoring state machine."""

    from_state: str
    to_state: str
    timestamp: str
    duration_ms: float
    valid: bool
    reason: str | None = None


class JobWorkflowStateMachine:
    """Implicit state machine monitoring job lifecycle transitions, timings, and invariants."""

    def __init__(
        self,
        *,
        request_id: str,
        initial_state: ResearchState = "request_submitted",
        logbook: WorkflowLogbook | None = None,
    ) -> None:
        self.request_id = request_id
        self.state: ResearchState = initial_state
        self.logbook = logbook
        self.history: list[StateTransitionRecord] = []
        self._started_at = time.monotonic()
        self._state_entered_at = self._started_at

    def transition(
        self,
        to_state: ResearchState,
        *,
        reason: str | None = None,
    ) -> StateTransitionRecord:
        """Record and validate a job state transition without interrupting execution."""
        now = time.monotonic()
        duration_ms = (now - self._state_entered_at) * 1000.0
        allowed = ALLOWED_JOB_TRANSITIONS.get(self.state, frozenset())
        valid = to_state in allowed

        if not valid:
            logger.warning(
                "Unexpected job workflow transition",
                extra={
                    "request_id": self.request_id,
                    "from_state": self.state,
                    "to_state": to_state,
                    "reason": reason,
                },
            )

        record = StateTransitionRecord(
            from_state=self.state,
            to_state=to_state,
            timestamp=utc_now_iso(),
            duration_ms=round(duration_ms, 2),
            valid=valid,
            reason=reason,
        )
        self.history.append(record)
        self.state = to_state
        self._state_entered_at = now

        if self.logbook is not None:
            self.logbook.record(
                request_id=self.request_id,
                event="job_transition",
                from_state=record.from_state,
                to_state=record.to_state,
                duration_ms=record.duration_ms,
                valid=valid,
                detail=reason,
            )

        return record

    @property
    def anomaly_count(self) -> int:
        return sum(1 for r in self.history if not r.valid)

    def summary(self) -> dict[str, Any]:
        """Return a summary of the observed job workflow execution."""
        total_ms = (time.monotonic() - self._started_at) * 1000.0
        return {
            "request_id": self.request_id,
            "final_state": self.state,
            "total_duration_ms": round(total_ms, 2),
            "transition_count": len(self.history),
            "anomaly_count": self.anomaly_count,
            "states": [r.to_state for r in self.history],
        }


class AgentStateMachine:
    """Implicit state machine monitoring the 3-agent execution order and agent transitions."""

    def __init__(
        self,
        *,
        request_id: str,
        logbook: WorkflowLogbook | None = None,
    ) -> None:
        self.request_id = request_id
        self.logbook = logbook
        self.states: dict[AgentId, AgentStatus] = {
            "scout_swarm": "idle",
            "synthesis": "idle",
            "gatekeeper": "idle",
        }
        self._entered_at: dict[AgentId, float] = {}
        self._highest_stage_seen = -1
        self.history: list[StateTransitionRecord] = []

    def transition(
        self,
        agent_id: AgentId,
        to_status: AgentStatus,
        *,
        detail: str | None = None,
    ) -> StateTransitionRecord:
        """Record and validate an agent status transition and pipeline order."""
        now = time.monotonic()
        prev_status = self.states[agent_id]
        entered = self._entered_at.get(agent_id, now)
        duration_ms = (now - entered) * 1000.0

        allowed = ALLOWED_AGENT_TRANSITIONS.get(prev_status, frozenset())
        valid_transition = to_status in allowed

        stage_idx = PIPELINE_AGENT_ORDER[agent_id]
        valid_order = True
        if to_status == "running":
            if stage_idx < self._highest_stage_seen:
                valid_order = False
            else:
                self._highest_stage_seen = stage_idx

        valid = valid_transition and valid_order
        if not valid:
            logger.warning(
                "Unexpected agent state transition",
                extra={
                    "request_id": self.request_id,
                    "agent_id": agent_id,
                    "from_state": prev_status,
                    "to_state": to_status,
                    "valid_order": valid_order,
                },
            )

        record = StateTransitionRecord(
            from_state=f"{agent_id}:{prev_status}",
            to_state=f"{agent_id}:{to_status}",
            timestamp=utc_now_iso(),
            duration_ms=round(duration_ms, 2),
            valid=valid,
            reason=detail,
        )
        self.history.append(record)
        self.states[agent_id] = to_status
        self._entered_at[agent_id] = now

        if self.logbook is not None:
            self.logbook.record(
                request_id=self.request_id,
                event="agent_transition",
                agent_id=agent_id,
                from_state=prev_status,
                to_state=to_status,
                duration_ms=record.duration_ms,
                valid=valid,
                detail=detail,
            )

        return record

    @property
    def anomaly_count(self) -> int:
        return sum(1 for r in self.history if not r.valid)
