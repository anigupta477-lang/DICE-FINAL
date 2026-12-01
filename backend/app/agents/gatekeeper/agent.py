"""Gatekeeper Agent: fast deterministic structural evidence-integrity validation."""

from __future__ import annotations

from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from app.config import Settings
from app.models.research import (
    CitationItem,
    HighlightItem,
    NoteItem,
    SourceItem,
)
from app.providers.ollama import OllamaClient


class SessionValidationResult(BaseModel):
    """Deterministic structural validation result for a HITL research session."""

    validation_status: Literal["passed", "failed"]
    validation_notes: str
    passed: bool
    issues: list[str] = Field(default_factory=list)


def _is_valid_http_url(url: str) -> bool:
    parsed = urlsplit(url.strip())
    return parsed.scheme.lower() in {"http", "https"} and bool(parsed.netloc)


def validate_session(
    *,
    request_id: str,
    query: str,
    sources: list[SourceItem],
    highlights: list[HighlightItem],
    notes: list[NoteItem],
    citations: list[CitationItem],
) -> SessionValidationResult:
    """Run fast local deterministic structural evidence-integrity checks (no LLM calls)."""
    issues: list[str] = []

    if not request_id or not request_id.strip():
        issues.append("Session is missing a non-empty requestId.")
    if not query or not query.strip():
        issues.append("Session is missing a non-empty query.")
    if not sources:
        issues.append("Session has no discovered sources.")

    sources_by_id = {s.id: s for s in sources}
    discovered_urls = {s.url for s in sources}

    highlights_by_id: dict[str, HighlightItem] = {}
    for h in highlights:
        highlights_by_id[h.id] = h
        if not h.passage or not h.passage.strip():
            issues.append(f"Highlight '{h.id}' has an empty passage.")
        src = sources_by_id.get(h.sourceId)
        if src is None:
            issues.append(
                f"Highlight '{h.id}' references unknown source ID '{h.sourceId}'."
            )
        else:
            if h.sourceUrl != src.url:
                issues.append(
                    f"Highlight '{h.id}' sourceUrl '{h.sourceUrl}' does not match source '{src.id}' URL '{src.url}'."
                )

    for c in citations:
        if not _is_valid_http_url(c.url):
            issues.append(
                f"Citation '{c.id}' does not have a valid HTTP/HTTPS URL: '{c.url}'."
            )
        elif c.url not in discovered_urls:
            issues.append(
                f"Citation '{c.id}' URL '{c.url}' does not match any discovered source."
            )
        if c.sourceId is not None:
            src = sources_by_id.get(c.sourceId)
            if src is None:
                issues.append(
                    f"Citation '{c.id}' references unknown source ID '{c.sourceId}'."
                )
            elif src.url != c.url:
                issues.append(
                    f"Citation '{c.id}' URL '{c.url}' does not match source '{src.id}' URL '{src.url}'."
                )

    for n in notes:
        if n.sourceId not in sources_by_id:
            issues.append(
                f"Note '{n.id}' references unknown source ID '{n.sourceId}'."
            )
        if n.highlightId is not None:
            linked_hl = highlights_by_id.get(n.highlightId)
            if linked_hl is None:
                issues.append(
                    f"Note '{n.id}' references unknown highlight ID '{n.highlightId}'."
                )
            elif linked_hl.sourceId != n.sourceId:
                issues.append(
                    f"Note '{n.id}' sourceId '{n.sourceId}' does not match linked highlight '{n.highlightId}' sourceId '{linked_hl.sourceId}'."
                )

    if issues:
        summary = "; ".join(issues)
        return SessionValidationResult(
            validation_status="failed",
            validation_notes=f"Structural evidence-integrity checks failed: {summary}",
            passed=False,
            issues=issues,
        )

    return SessionValidationResult(
        validation_status="passed",
        validation_notes=(
            f"Structural evidence-integrity checks passed: verified {len(sources)} source(s), "
            f"{len(highlights)} verbatim highlight(s), {len(notes)} note(s), and "
            f"{len(citations)} citation(s) with valid source attribution and HTTP/HTTPS URLs."
        ),
        passed=True,
        issues=[],
    )


class GatekeeperAgent:
    """Deterministic structural validator for human-in-the-loop research sessions."""

    def __init__(
        self,
        settings: Settings,
        ollama_client: OllamaClient | None = None,
    ) -> None:
        self.settings = settings
        self.ollama_client = ollama_client

    def validate_session(
        self,
        *,
        request_id: str,
        query: str,
        sources: list[SourceItem],
        highlights: list[HighlightItem],
        notes: list[NoteItem],
        citations: list[CitationItem],
    ) -> SessionValidationResult:
        """Validate structural evidence integrity without any Ollama/LLM calls."""
        return validate_session(
            request_id=request_id,
            query=query,
            sources=sources,
            highlights=highlights,
            notes=notes,
            citations=citations,
        )
