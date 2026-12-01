"""Job lifecycle state helpers."""

from __future__ import annotations

from app.models.events import ResearchState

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


def is_active_state(state: ResearchState) -> bool:
    """Return True if the job state represents an in-flight job."""
    return state in ACTIVE_STATES


def is_terminal_state(state: ResearchState) -> bool:
    """Return True if the job state is terminal."""
    return state in TERMINAL_STATES
