"""Job lifecycle state helpers and validated workflow state machines.

Final transition tables (authoritative; anything not listed is rejected with
``InvalidTransitionError`` and leaves state, history, timestamps and the highest
stage seen untouched):

Job (ResearchState)
    idle            -> discovering
    discovering     -> awaiting_review | failed | cancelled
    awaiting_review -> reviewing | completed | failed | cancelled
    reviewing       -> reviewing | completed | failed | cancelled
    completed / failed / cancelled -> (terminal, immutable)

Agent (AgentStatus)
    idle      -> running | waiting | stopped | error
    waiting   -> running | stopped | error
    running   -> completed | error | stopped | waiting
    completed / error / stopped -> (terminal, immutable)
    Order rule: ``running`` for a pipeline stage lower than the highest stage already
    started (scout_swarm=0, synthesis=1, gatekeeper=2) is rejected.
"""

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
        "discovering",
        "awaiting_review",
        "reviewing",
    }
)

TERMINAL_STATES: frozenset[ResearchState] = frozenset(
    {
        "completed",
        "failed",
        "cancelled",
    }
)

ALLOWED_JOB_TRANSITIONS: dict[ResearchState, frozenset[ResearchState]] = {
    "idle": frozenset({"discovering"}),
    "discovering": frozenset({"awaiting_review", "failed", "cancelled"}),
    "awaiting_review": frozenset({"reviewing", "completed", "failed", "cancelled"}),
    "reviewing": frozenset({"reviewing", "completed", "failed", "cancelled"}),
    "completed": frozenset(),
    "failed": frozenset(),
    "cancelled": frozenset(),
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


class InvalidTransitionError(ValueError):
    """Raised when a state machine rejects a transition; no state was mutated."""

    def __init__(self, message: str, *, from_state: str, to_state: str) -> None:
        super().__init__(message)
        self.from_state = from_state
        self.to_state = to_state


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
        initial_state: ResearchState = "discovering",
        logbook: WorkflowLogbook | None = None,
    ) -> None:
        self.request_id = request_id
        self.state: ResearchState = initial_state
        self.logbook = logbook
        self.history: list[StateTransitionRecord] = []
        self.rejections: list[tuple[str, str]] = []
        self._started_at = time.monotonic()
        self._state_entered_at = self._started_at

    def _reject(self, from_state: str, to_state: str, reason: str | None) -> InvalidTransitionError:
        logger.warning(
            "Rejected job workflow transition",
            extra={
                "request_id": self.request_id,
                "from_state": from_state,
                "to_state": to_state,
                "reason": reason,
            },
        )
        self.rejections.append((from_state, to_state))
        if self.logbook is not None:
            self.logbook.record(
                request_id=self.request_id,
                event="job_transition",
                from_state=from_state,
                to_state=to_state,
                valid=False,
                detail=reason,
            )
        return InvalidTransitionError(
            f"Invalid job transition {from_state} -> {to_state}",
            from_state=from_state,
            to_state=to_state,
        )

    def can_transition(self, to_state: ResearchState) -> bool:
        return to_state in ALLOWED_JOB_TRANSITIONS.get(self.state, frozenset())

    def transition(
        self,
        to_state: ResearchState,
        *,
        reason: str | None = None,
    ) -> StateTransitionRecord:
        """Validate then apply a job transition; raise InvalidTransitionError without mutating."""
        if not self.can_transition(to_state):
            raise self._reject(self.state, to_state, reason)

        now = time.monotonic()
        duration_ms = (now - self._state_entered_at) * 1000.0
        record = StateTransitionRecord(
            from_state=self.state,
            to_state=to_state,
            timestamp=utc_now_iso(),
            duration_ms=round(duration_ms, 2),
            valid=True,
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
                valid=True,
                detail=reason,
            )

        return record

    @property
    def anomaly_count(self) -> int:
        """Number of rejected transition attempts (history holds applied ones only)."""
        return len(self.rejections)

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
        synthesis_enabled: bool = True,
        enforce_prerequisites: bool = False,
    ) -> None:
        self.request_id = request_id
        self.logbook = logbook
        self.synthesis_enabled = synthesis_enabled
        self.enforce_prerequisites = enforce_prerequisites
        self._active_stages: tuple[AgentId, ...] = (
            ("scout_swarm", "synthesis", "gatekeeper")
            if synthesis_enabled
            else ("scout_swarm", "gatekeeper")
        )
        self.states: dict[AgentId, AgentStatus] = {
            "scout_swarm": "idle",
            "synthesis": "idle",
            "gatekeeper": "idle",
        }
        self._entered_at: dict[AgentId, float] = {}
        self._highest_stage_seen = -1
        self.history: list[StateTransitionRecord] = []
        self.rejections: list[tuple[str, str]] = []

    def transition(
        self,
        agent_id: AgentId,
        to_status: AgentStatus,
        *,
        detail: str | None = None,
    ) -> StateTransitionRecord:
        """Validate then apply an agent transition; raise InvalidTransitionError without mutating."""
        prev_status = self.states[agent_id]
        allowed = ALLOWED_AGENT_TRANSITIONS.get(prev_status, frozenset())
        stage_enabled = agent_id in self._active_stages
        stage_idx = self._active_stages.index(agent_id) if stage_enabled else PIPELINE_AGENT_ORDER[agent_id]
        valid_transition = to_status in allowed and stage_enabled
        valid_order = not (to_status == "running" and stage_idx < self._highest_stage_seen)
        valid_prereqs = True
        if self.enforce_prerequisites and to_status == "running" and stage_enabled and stage_idx > 0:
            prev_stage = self._active_stages[stage_idx - 1]
            valid_prereqs = self.states[prev_stage] == "completed"

        if not (valid_transition and valid_order and valid_prereqs):
            logger.warning(
                "Rejected agent state transition",
                extra={
                    "request_id": self.request_id,
                    "agent_id": agent_id,
                    "from_state": prev_status,
                    "to_state": to_status,
                    "valid_order": valid_order,
                    "valid_prereqs": valid_prereqs,
                    "stage_enabled": stage_enabled,
                },
            )
            self.rejections.append((f"{agent_id}:{prev_status}", f"{agent_id}:{to_status}"))
            if self.logbook is not None:
                self.logbook.record(
                    request_id=self.request_id,
                    event="agent_transition",
                    agent_id=agent_id,
                    from_state=prev_status,
                    to_state=to_status,
                    valid=False,
                    detail=detail,
                )
            raise InvalidTransitionError(
                f"Invalid agent transition {agent_id}: {prev_status} -> {to_status}",
                from_state=f"{agent_id}:{prev_status}",
                to_state=f"{agent_id}:{to_status}",
            )

        now = time.monotonic()
        entered = self._entered_at.get(agent_id, now)
        duration_ms = (now - entered) * 1000.0
        if to_status == "running":
            self._highest_stage_seen = max(self._highest_stage_seen, stage_idx)

        record = StateTransitionRecord(
            from_state=f"{agent_id}:{prev_status}",
            to_state=f"{agent_id}:{to_status}",
            timestamp=utc_now_iso(),
            duration_ms=round(duration_ms, 2),
            valid=True,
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
                valid=True,
                detail=detail,
            )

        return record

    @property
    def anomaly_count(self) -> int:
        """Number of rejected transition attempts (history holds applied ones only)."""
        return len(self.rejections)
