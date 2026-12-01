"""Re-exported domain models and internal research engine data structures."""

from __future__ import annotations

from dataclasses import dataclass

from app.models.research import (
    CitationMetadata,
    DiscoveredSource,
    EvidenceItem,
    ProcessedSource,
    ProcessingError,
    ResearchEngineResult,
    ResearchProgressEvent,
)


@dataclass(frozen=True, slots=True)
class DiscoveryCandidate:
    """Internal candidate returned by the search discovery provider."""

    url: str
    title: str
    domain: str | None = None
    score: float = 0.0
    snippet: str | None = None


@dataclass(frozen=True, slots=True)
class ExtractedPassage:
    """Internal scored passage extracted from a source document."""

    text: str
    score: float = 0.0
    index: int = 0


@dataclass(frozen=True, slots=True)
class FetchedPage:
    """Internal representation of a fetched HTML document from the browser."""

    requested_url: str
    final_url: str
    status_code: int | None = None
    content_type: str | None = None
    html: str = ""
    title: str | None = None


@dataclass(frozen=True, slots=True)
class OpenedPage:
    """Metadata for a single active page opened for human-in-the-loop review."""

    requested_url: str
    final_url: str
    title: str | None = None
    status_code: int | None = None


@dataclass(frozen=True, slots=True)
class CapturedSelection:
    """Verbatim user selection captured from the active browser page."""

    passage: str
    start_offset: int | None = None
    end_offset: int | None = None
    heading_path: list[str] | None = None
    highlight_method: str | None = None


__all__ = [
    "CapturedSelection",
    "CitationMetadata",
    "DiscoveredSource",
    "DiscoveryCandidate",
    "EvidenceItem",
    "ExtractedPassage",
    "FetchedPage",
    "OpenedPage",
    "ProcessedSource",
    "ProcessingError",
    "ResearchEngineResult",
    "ResearchProgressEvent",
]
