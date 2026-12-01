"""WebSocket wire-protocol models and event builders matching src/types/dice.ts."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, Field, TypeAdapter, field_validator

from app.models.research import CitationItem, DiscoveredSource, FindingItem

AgentId = Literal["scout_swarm", "synthesis", "gatekeeper"]
AgentStatus = Literal["idle", "running", "waiting", "completed", "error", "stopped"]
ValidationStatus = Literal["pending", "running", "passed", "flagged", "failed"]
ResearchState = Literal[
    "idle",
    "request_submitted",
    "research_running",
    "source_processing",
    "synthesis_running",
    "validation_running",
    "completed",
    "failed",
    "interrupted",
]

AGENT_LABELS: dict[AgentId, str] = {
    "scout_swarm": "Scout Swarm",
    "synthesis": "Synthesis",
    "gatekeeper": "Gatekeeper",
}


def utc_now_iso() -> str:
    """Return current UTC timestamp formatted as ISO-8601 ending in Z."""
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


# ============================================================================
# Incoming Client Commands
# ============================================================================


class SubmitResearchPayload(BaseModel):
    requestId: str
    query: str
    mode: Literal["voice", "text"] = "text"

    @field_validator("requestId", "query")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be empty")
        return stripped


class RequestIdPayload(BaseModel):
    requestId: str

    @field_validator("requestId")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("requestId must not be empty")
        return stripped


class PingPayload(BaseModel):
    timestamp: str | None = None


class SubmitResearchCommand(BaseModel):
    type: Literal["submit_research"]
    payload: SubmitResearchPayload


class StopResearchCommand(BaseModel):
    type: Literal["stop_research"]
    payload: RequestIdPayload


class ResumeResearchCommand(BaseModel):
    type: Literal["resume_research"]
    payload: RequestIdPayload


class PingCommand(BaseModel):
    type: Literal["ping"]
    payload: PingPayload = Field(default_factory=PingPayload)


ClientCommand = Annotated[
    Union[
        SubmitResearchCommand,
        StopResearchCommand,
        ResumeResearchCommand,
        PingCommand,
    ],
    Field(discriminator="type"),
]

_CLIENT_COMMAND_ADAPTER = TypeAdapter(ClientCommand)


def parse_client_command(raw: str) -> ClientCommand:
    """Parse and validate a raw JSON string into a typed ClientCommand."""
    return _CLIENT_COMMAND_ADAPTER.validate_json(raw)


# ============================================================================
# Outgoing Backend Events (exact camelCase contract with src/types/dice.ts)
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


def make_source_discovered(
    request_id: str,
    sources: list[DiscoveredSource],
    timestamp: str | None = None,
) -> dict[str, Any]:
    serialized = [
        {
            "id": s.id,
            "url": s.url,
            "title": s.title,
            **({"domain": s.domain} if s.domain is not None else {}),
        }
        for s in sources
    ]
    return {
        "type": "source.discovered",
        "payload": {
            "requestId": request_id,
            "sources": serialized,
            "timestamp": timestamp or utc_now_iso(),
        },
    }


def make_source_processing(
    request_id: str,
    source_id: str,
    url: str,
    title: str,
    index: int,
    total: int,
    timestamp: str | None = None,
) -> dict[str, Any]:
    return {
        "type": "source.processing",
        "payload": {
            "requestId": request_id,
            "sourceId": source_id,
            "url": url,
            "title": title,
            "index": index,
            "total": total,
            "timestamp": timestamp or utc_now_iso(),
        },
    }


def make_source_completed(
    request_id: str,
    source_id: str,
    status: Literal["completed", "failed", "skipped"],
    snippet: str | None = None,
    timestamp: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "requestId": request_id,
        "sourceId": source_id,
        "status": status,
        "timestamp": timestamp or utc_now_iso(),
    }
    if snippet is not None:
        payload["snippet"] = snippet
    return {"type": "source.completed", "payload": payload}


def make_synthesis_progress(
    request_id: str,
    progress: int,
    step: str,
    findings: list[FindingItem] | None = None,
    timestamp: str | None = None,
) -> dict[str, Any]:
    clamped = max(0, min(100, progress))
    payload: dict[str, Any] = {
        "requestId": request_id,
        "progress": clamped,
        "step": step,
        "timestamp": timestamp or utc_now_iso(),
    }
    if findings is not None:
        payload["findings"] = [f.model_dump(by_alias=True, exclude_none=True) for f in findings]
    return {"type": "synthesis.progress", "payload": payload}


def make_gatekeeper_validation(
    request_id: str,
    status: ValidationStatus,
    notes: str | None = None,
    timestamp: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "requestId": request_id,
        "status": status,
        "timestamp": timestamp or utc_now_iso(),
    }
    if notes is not None:
        payload["notes"] = notes
    return {"type": "gatekeeper.validation", "payload": payload}


def make_research_completed(
    request_id: str,
    final_answer: str,
    findings: list[FindingItem],
    citations: list[CitationItem],
    timestamp: str | None = None,
) -> dict[str, Any]:
    return {
        "type": "research.completed",
        "payload": {
            "requestId": request_id,
            "finalAnswer": final_answer,
            "findings": [f.model_dump(by_alias=True, exclude_none=True) for f in findings],
            "citations": [c.model_dump(exclude_none=True) for c in citations],
            "timestamp": timestamp or utc_now_iso(),
        },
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


def make_research_stopped(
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
    return {"type": "research.stopped", "payload": payload}


def make_research_resumed(
    request_id: str,
    resumed_state: ResearchState | None = None,
    timestamp: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "requestId": request_id,
        "timestamp": timestamp or utc_now_iso(),
    }
    if resumed_state is not None:
        payload["resumedState"] = resumed_state
    return {"type": "research.resumed", "payload": payload}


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
