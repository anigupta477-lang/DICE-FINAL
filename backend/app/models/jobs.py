"""Job state record model used by JobManager and ResearchCoordinator."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Literal

from app.models.events import AgentId, ResearchState, ValidationStatus, utc_now_iso
from app.models.research import DiscoveredSource


@dataclass
class JobRecord:
    """In-memory state for a single research job."""

    request_id: str
    query: str
    mode: Literal["voice", "text"] = "text"
    state: ResearchState = "request_submitted"
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)
    sources_discovered: list[DiscoveredSource] = field(default_factory=list)
    sources_completed: dict[str, dict[str, Any]] = field(default_factory=dict)
    active_source_event: dict[str, Any] | None = None
    agent_statuses: dict[AgentId, dict[str, Any]] = field(default_factory=dict)
    synthesis_progress: int = 0
    synthesis_step: str = ""
    validation_status: ValidationStatus = "pending"
    validation_notes: str | None = None
    final_event: dict[str, Any] | None = None
    error: str | None = None
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None
