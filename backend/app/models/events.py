"""WebSocket wire-protocol models and event builders for HITL research."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator

from app.models.research import (
    CitationItem,
    HighlightItem,
    NoteItem,
    SourceItem,
    SourceStatus,
)

AgentId = Literal["scout_swarm", "synthesis", "gatekeeper"]
AgentStatus = Literal["idle", "running", "waiting", "completed", "error", "stopped"]
ValidationStatus = Literal["pending", "running", "passed", "flagged", "failed"]
ResearchState = Literal[
    "idle",
    "discovering",
    "awaiting_review",
    "reviewing",
    "completed",
    "failed",
    "cancelled",
]

AGENT_LABELS: dict[AgentId, str] = {
    "scout_swarm": "Scout Swarm",
    "synthesis": "Synthesis",
    "gatekeeper": "Gatekeeper",
}


def utc_now_iso() -> str:
    """Return current UTC timestamp formatted as ISO-8601 ending in Z."""
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _strip_non_empty(value: str, field_name: str = "value") -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{field_name} must not be empty")
    return stripped


# ============================================================================
# Incoming Client Commands
# ============================================================================


class SubmitResearchPayload(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    requestId: str
    query: str
    mode: Literal["voice", "text"] = "text"
    commandId: str | None = None
    replace_active: bool = Field(default=False, alias="replaceActive")

    @field_validator("requestId", "query")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        return _strip_non_empty(value)


class RequestIdPayload(BaseModel):
    requestId: str
    commandId: str | None = None

    @field_validator("requestId")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        return _strip_non_empty(value, "requestId")


class SaveHighlightPayload(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    requestId: str
    source_id: str | None = Field(default=None, alias="sourceId")
    commandId: str | None = None
    text: str | None = None
    title: str | None = None
    url: str | None = None
    match_query: str | None = Field(default=None, alias="matchQuery")

    @property
    def sourceId(self) -> str | None:
        return self.source_id

    @field_validator("requestId")
    @classmethod
    def _non_empty_req(cls, value: str) -> str:
        return _strip_non_empty(value, "requestId")

    @field_validator("source_id")
    @classmethod
    def _clean_source_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class SourceNavPayload(SaveHighlightPayload):
    target_source_id: str | None = Field(default=None, alias="targetSourceId")

    @field_validator("target_source_id")
    @classmethod
    def _clean_target_source_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class AddNotePayload(BaseModel):
    requestId: str
    sourceId: str
    text: str
    highlightId: str | None = None
    commandId: str | None = None

    @field_validator("requestId", "sourceId")
    @classmethod
    def _non_empty_ids(cls, value: str) -> str:
        return _strip_non_empty(value)

    @field_validator("text")
    @classmethod
    def _clean_text(cls, value: str) -> str:
        # Allow whitespace check in handler too, or keep raw trimmed text
        return value.strip()

    @field_validator("highlightId")
    @classmethod
    def _clean_highlight_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class RequestStatePayload(BaseModel):
    requestId: str | None = None
    lastSeq: int | None = None

    @field_validator("requestId")
    @classmethod
    def _clean_req_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class BrowserResultPayload(BaseModel):
    requestId: str
    commandId: str
    action: Literal["open_source", "capture_selection", "close"]
    ok: bool
    data: dict[str, Any] | None = None
    errorCode: str | None = None
    errorMessage: str | None = None

    @field_validator("requestId", "commandId")
    @classmethod
    def _non_empty_ids(cls, value: str) -> str:
        return _strip_non_empty(value)


class PingPayload(BaseModel):
    timestamp: str | None = None


class SubmitResearchCommand(BaseModel):
    type: Literal["submit_research"]
    payload: SubmitResearchPayload


class SaveHighlightCommand(BaseModel):
    type: Literal["save_highlight"]
    payload: SaveHighlightPayload


class AddNoteCommand(BaseModel):
    type: Literal["add_note"]
    payload: AddNotePayload


class NextSourceCommand(BaseModel):
    type: Literal["next_source"]
    payload: SourceNavPayload


class SkipSourceCommand(BaseModel):
    type: Literal["skip_source"]
    payload: SourceNavPayload


class StopResearchCommand(BaseModel):
    type: Literal["stop_research"]
    payload: RequestIdPayload


class RequestStateCommand(BaseModel):
    type: Literal["request_state"]
    payload: RequestStatePayload = Field(default_factory=RequestStatePayload)


class PingCommand(BaseModel):
    type: Literal["ping"]
    payload: PingPayload = Field(default_factory=PingPayload)


class BrowserResultCommand(BaseModel):
    type: Literal["browser_result"]
    payload: BrowserResultPayload


ClientCommand = Annotated[
    Union[
        SubmitResearchCommand,
        SaveHighlightCommand,
        AddNoteCommand,
        NextSourceCommand,
        SkipSourceCommand,
        StopResearchCommand,
        RequestStateCommand,
        PingCommand,
        BrowserResultCommand,
    ],
    Field(discriminator="type"),
]

_CLIENT_COMMAND_ADAPTER = TypeAdapter(ClientCommand)


def parse_client_command(raw: str) -> ClientCommand:
    """Parse and validate a raw JSON string into a typed ClientCommand."""
    return _CLIENT_COMMAND_ADAPTER.validate_json(raw)


# ============================================================================
# Outgoing Backend Events (exact camelCase contract)
# ============================================================================


def make_research_submitted(
    request_id: str,
    query: str,
    timestamp: str | None = None,
) -> dict[str, Any]:
    return {
        "type": "research.submitted",
        "payload": {
            "requestId": request_id,
            "query": query,
            "timestamp": timestamp or utc_now_iso(),
        },
    }


def make_sources_discovered(
    request_id: str,
    sources: list[SourceItem],
    timestamp: str | None = None,
) -> dict[str, Any]:
    return {
        "type": "sources.discovered",
        "payload": {
            "requestId": request_id,
            "sources": [s.model_dump(exclude_none=True) for s in sources],
            "timestamp": timestamp or utc_now_iso(),
        },
    }


def make_source_queue_ready(
    request_id: str,
    sources: list[SourceItem],
    timestamp: str | None = None,
) -> dict[str, Any]:
    return {
        "type": "source.queue_ready",
        "payload": {
            "requestId": request_id,
            "sources": [s.model_dump(exclude_none=True) for s in sources],
            "totalSources": len(sources),
            "timestamp": timestamp or utc_now_iso(),
        },
    }


def make_source_active_changed(
    request_id: str,
    source_id: str,
    url: str,
    title: str,
    index: int,
    total: int,
    status: SourceStatus,
    domain: str | None = None,
    error: str | None = None,
    timestamp: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "requestId": request_id,
        "sourceId": source_id,
        "url": url,
        "title": title,
        "index": index,
        "total": total,
        "status": status,
        "timestamp": timestamp or utc_now_iso(),
    }
    if domain is not None:
        payload["domain"] = domain
    if error is not None:
        payload["error"] = error
    return {"type": "source.active_changed", "payload": payload}


def make_highlight_saved(
    request_id: str,
    highlight: HighlightItem,
    timestamp: str | None = None,
) -> dict[str, Any]:
    return {
        "type": "highlight.saved",
        "payload": {
            "requestId": request_id,
            "highlight": highlight.model_dump(exclude_none=True),
            "timestamp": timestamp or utc_now_iso(),
        },
    }


def make_note_saved(
    request_id: str,
    note: NoteItem,
    timestamp: str | None = None,
) -> dict[str, Any]:
    return {
        "type": "note.saved",
        "payload": {
            "requestId": request_id,
            "note": note.model_dump(exclude_none=True),
            "timestamp": timestamp or utc_now_iso(),
        },
    }


def make_source_reviewed(
    request_id: str,
    source_id: str,
    timestamp: str | None = None,
) -> dict[str, Any]:
    return {
        "type": "source.reviewed",
        "payload": {
            "requestId": request_id,
            "sourceId": source_id,
            "timestamp": timestamp or utc_now_iso(),
        },
    }


def make_source_skipped(
    request_id: str,
    source_id: str,
    timestamp: str | None = None,
) -> dict[str, Any]:
    return {
        "type": "source.skipped",
        "payload": {
            "requestId": request_id,
            "sourceId": source_id,
            "timestamp": timestamp or utc_now_iso(),
        },
    }


def make_source_failed(
    request_id: str,
    source_id: str,
    error: str,
    timestamp: str | None = None,
) -> dict[str, Any]:
    return {
        "type": "source.failed",
        "payload": {
            "requestId": request_id,
            "sourceId": source_id,
            "error": error,
            "timestamp": timestamp or utc_now_iso(),
        },
    }


def make_gatekeeper_validation(
    request_id: str,
    status: ValidationStatus,
    passed: bool,
    notes: str,
    issues: list[str] | None = None,
    timestamp: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "requestId": request_id,
        "status": status,
        "passed": passed,
        "notes": notes,
        "timestamp": timestamp or utc_now_iso(),
    }
    if issues is not None:
        payload["issues"] = issues
    return {"type": "gatekeeper.validation", "payload": payload}


def make_research_completed(
    request_id: str,
    query: str,
    sources: list[SourceItem],
    highlights: list[HighlightItem],
    notes: list[NoteItem],
    citations: list[CitationItem],
    validation_status: Literal["passed", "failed"],
    validation_notes: str,
    passed: bool,
    validation_issues: list[str] | None = None,
    timestamp: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "requestId": request_id,
        "researchStatus": "completed",
        "query": query,
        "sources": [s.model_dump(exclude_none=True) for s in sources],
        "highlights": [h.model_dump(exclude_none=True) for h in highlights],
        "notes": [n.model_dump(exclude_none=True) for n in notes],
        "citations": [c.model_dump(exclude_none=True) for c in citations],
        "validationStatus": validation_status,
        "validationNotes": validation_notes,
        "passed": passed,
        "synthesisDisabled": True,
        "timestamp": timestamp or utc_now_iso(),
    }
    if validation_issues:
        payload["validationIssues"] = validation_issues
    return {
        "type": "research.completed",
        "payload": payload,
    }


def make_research_failed(
    request_id: str,
    error: str,
    timestamp: str | None = None,
) -> dict[str, Any]:
    return {
        "type": "research.failed",
        "payload": {
            "requestId": request_id,
            "error": error,
            "timestamp": timestamp or utc_now_iso(),
        },
    }


def make_research_cancelled(
    request_id: str,
    reason: str | None = None,
    timestamp: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "requestId": request_id,
        "timestamp": timestamp or utc_now_iso(),
    }
    if reason is not None:
        payload["reason"] = reason
    return {"type": "research.cancelled", "payload": payload}


def make_research_state(
    *,
    request_id: str,
    state: ResearchState,
    query: str,
    sources: list[SourceItem],
    active_source_id: str | None,
    highlights: list[HighlightItem],
    notes: list[NoteItem],
    citations: list[CitationItem],
    validation_status: ValidationStatus,
    validation_notes: str | None = None,
    validation_issues: list[str] | None = None,
    passed: bool | None = None,
    error: str | None = None,
    timestamp: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "requestId": request_id,
        "state": state,
        "researchStatus": state,
        "query": query,
        "sources": [s.model_dump(exclude_none=True) for s in sources],
        "activeSourceId": active_source_id,
        "highlights": [h.model_dump(exclude_none=True) for h in highlights],
        "notes": [n.model_dump(exclude_none=True) for n in notes],
        "citations": [c.model_dump(exclude_none=True) for c in citations],
        "validationStatus": validation_status,
        "synthesisDisabled": True,
        "error": error,
        "timestamp": timestamp or utc_now_iso(),
    }
    if validation_notes is not None:
        payload["validationNotes"] = validation_notes
    if validation_issues:
        payload["validationIssues"] = validation_issues
    if passed is not None:
        payload["passed"] = passed
    return {"type": "research.state", "payload": payload}


def make_agent_status(
    request_id: str,
    agent_id: AgentId,
    status: AgentStatus,
    detail: str | None = None,
    label: str | None = None,
    timestamp: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "requestId": request_id,
        "agentId": agent_id,
        "label": label or AGENT_LABELS[agent_id],
        "status": status,
        "timestamp": timestamp or utc_now_iso(),
    }
    if detail is not None:
        payload["detail"] = detail
    return {"type": "agent.status", "payload": payload}


def make_pong(timestamp: str | None = None) -> dict[str, Any]:
    return {
        "type": "pong",
        "payload": {"timestamp": timestamp or utc_now_iso()},
    }


def make_error(
    code: str,
    message: str,
    request_id: str | None = None,
    command: str | None = None,
    timestamp: str | None = None,
) -> dict[str, Any]:
    """Structured non-clobbering error response for unsupported/invalid commands."""
    payload: dict[str, Any] = {
        "code": code,
        "message": message,
        "timestamp": timestamp or utc_now_iso(),
    }
    if request_id is not None:
        payload["requestId"] = request_id
    if command is not None:
        payload["command"] = command
    return {"type": "error", "payload": payload}


def make_browser_open_source(
    request_id: str,
    command_id: str,
    url: str,
    timestamp: str | None = None,
) -> dict[str, Any]:
    return {
        "type": "browser.open_source",
        "payload": {
            "requestId": request_id,
            "commandId": command_id,
            "url": url,
            "timestamp": timestamp or utc_now_iso(),
        },
    }


def make_browser_capture_selection(
    request_id: str,
    command_id: str,
    timestamp: str | None = None,
) -> dict[str, Any]:
    return {
        "type": "browser.capture_selection",
        "payload": {
            "requestId": request_id,
            "commandId": command_id,
            "timestamp": timestamp or utc_now_iso(),
        },
    }


def make_browser_close(
    request_id: str,
    command_id: str,
    timestamp: str | None = None,
) -> dict[str, Any]:
    return {
        "type": "browser.close",
        "payload": {
            "requestId": request_id,
            "commandId": command_id,
            "timestamp": timestamp or utc_now_iso(),
        },
    }


def make_command_ack(
    command_id: str,
    command: str,
    request_id: str | None = None,
    status: str = "accepted",
    timestamp: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "commandId": command_id,
        "command": command,
        "status": status,
        "timestamp": timestamp or utc_now_iso(),
    }
    if request_id is not None:
        payload["requestId"] = request_id
    return {"type": "command.ack", "payload": payload}
