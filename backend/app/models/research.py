"""Research engine, synthesis, and gatekeeper domain models."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class DiscoveredSource(BaseModel):
    """A candidate source discovered by Scout Swarm."""

    id: str
    url: str
    title: str
    domain: str | None = None


class ProcessedSource(BaseModel):
    """A source processed sequentially by the research engine."""

    id: str
    url: str
    title: str
    domain: str | None = None
    status: Literal["completed", "failed", "skipped"]
    extracted_text: str = ""
    snippet: str | None = None
    error: str | None = None


class EvidenceItem(BaseModel):
    """A grounded excerpt extracted from a processed source."""

    id: str
    source_id: str
    excerpt: str
    relevance_note: str | None = None


class CitationMetadata(BaseModel):
    """Citation metadata collected by the research engine."""

    id: str
    source_id: str
    title: str
    url: str
    domain: str | None = None
    quote: str | None = None


class ProcessingError(BaseModel):
    """Structured non-fatal or fatal error reported by the research engine."""

    source_id: str | None = None
    stage: str
    message: str


class ResearchProgressEvent(BaseModel):
    """Progress event emitted by Hemant's research engine via progress_callback."""

    event_type: Literal[
        "discovery_started",
        "sources_discovered",
        "source_processing",
        "source_completed",
        "source_failed",
        "source_skipped",
        "discovery_completed",
    ]
    sources: list[DiscoveredSource] = Field(default_factory=list)
    source_id: str | None = None
    url: str | None = None
    title: str | None = None
    domain: str | None = None
    index: int | None = None
    total: int | None = None
    snippet: str | None = None
    error: str | None = None
    timestamp: str | None = None


class ResearchEngineResult(BaseModel):
    """Complete structured output returned by run_research."""

    query: str
    sources_discovered: list[DiscoveredSource] = Field(default_factory=list)
    sources_processed: list[ProcessedSource] = Field(default_factory=list)
    extracted_findings: list[str] = Field(default_factory=list)
    evidence_references: list[EvidenceItem] = Field(default_factory=list)
    citation_metadata: list[CitationMetadata] = Field(default_factory=list)
    processing_errors: list[ProcessingError] = Field(default_factory=list)
    completion_status: Literal["completed", "partial", "cancelled", "failed"]


class FindingItem(BaseModel):
    """Frontend-compatible finding item (camelCase sourceIds on wire)."""

    model_config = ConfigDict(populate_by_name=True)

    id: str
    title: str
    summary: str
    confidence: float | None = None
    source_ids: list[str] = Field(default_factory=list, alias="sourceIds")


class CitationItem(BaseModel):
    """Frontend-compatible citation item."""

    id: str
    sourceId: str | None = None
    title: str
    url: str
    domain: str | None = None
    quote: str | None = None


SourceStatus = Literal["queued", "reviewing", "reviewed", "skipped", "failed"]


class SourceItem(BaseModel):
    """Candidate source in the human-in-the-loop review queue."""

    id: str
    url: str
    title: str
    domain: str | None = None
    order: int
    status: SourceStatus = "queued"
    error: str | None = None


class HighlightItem(BaseModel):
    """Verbatim passage highlighted by the user in the active browser."""

    id: str
    requestId: str
    sourceId: str
    sourceTitle: str
    sourceUrl: str
    passage: str
    capturedAt: str
    start_offset: int | None = Field(default=None, exclude=True)
    end_offset: int | None = Field(default=None, exclude=True)
    heading_path: str | list[str] | None = Field(default=None, exclude=True)


class NoteItem(BaseModel):
    """Personal user note attached to a source and optionally linked to a highlight."""

    id: str
    requestId: str
    sourceId: str
    highlightId: str | None = None
    text: str
    createdAt: str


class SynthesisResult(BaseModel):
    """Structured output produced by the Synthesis Agent."""

    final_answer: str
    findings: list[FindingItem] = Field(default_factory=list)
    citations: list[CitationItem] = Field(default_factory=list)
    contradictions: list[str] = Field(default_factory=list)


class ValidationIssue(BaseModel):
    """Single validation issue flagged by Gatekeeper."""

    severity: Literal["low", "medium", "high"]
    message: str
    affected_id: str | None = None


class GatekeeperResult(BaseModel):
    """Structured validation outcome produced by the Gatekeeper Agent."""

    status: Literal["passed", "flagged", "failed"]
    confidence: float = Field(ge=0.0, le=1.0)
    issues: list[ValidationIssue] = Field(default_factory=list)
    notes: str
