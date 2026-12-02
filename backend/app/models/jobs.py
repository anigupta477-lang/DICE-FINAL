"""Job state record model used by JobManager and ResearchCoordinator."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Literal

from app.models.events import AgentId, ResearchState, ValidationStatus, utc_now_iso
from app.models.research import CitationItem, HighlightItem, NoteItem, SourceItem


@dataclass
class JobRecord:
    """In-memory state for a single human-in-the-loop research session."""

    request_id: str
    query: str
    user_id: str = "local"
    mode: Literal["voice", "text"] = "text"
    state: ResearchState = "discovering"
    last_seq: int = 0
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)
    sources: list[SourceItem] = field(default_factory=list)
    active_source_id: str | None = None
    highlights: list[HighlightItem] = field(default_factory=list)
    notes: list[NoteItem] = field(default_factory=list)
    citations: list[CitationItem] = field(default_factory=list)
    agent_statuses: dict[AgentId, dict[str, Any]] = field(default_factory=dict)
    validation_status: ValidationStatus = "pending"
    validation_notes: str | None = None
    validation_passed: bool | None = None
    validation_issues: list[str] = field(default_factory=list)
    final_event: dict[str, Any] | None = None
    error: str | None = None
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    done_event: asyncio.Event = field(default_factory=asyncio.Event)
    command_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    browser_session: Any = None
    task: asyncio.Task[None] | None = None
    paragraph_cache: dict[str, list[str]] = field(default_factory=dict, repr=False)
