"""Gatekeeper Agent: fast deterministic structural evidence-integrity validation."""

from __future__ import annotations

import re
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


_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
        "have", "has", "had", "not", "but", "can", "will", "into", "about", "more",
        "than", "when", "what", "which", "who", "how", "its", "also", "been", "they",
        "their", "there", "these", "those", "such", "only", "other", "some", "very",
        "just", "over", "each", "most", "both", "any", "all",
    }
)


def _content_tokens(text: str) -> set[str]:
    return {
        tok
        for tok in re.findall(r"[a-z0-9]+", text.lower())
        if len(tok) >= 3 and tok not in _STOPWORDS
    }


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

    sources_by_id: dict[str, SourceItem] = {}
    for s in sources:
        if s.id in sources_by_id:
            issues.append(f"Duplicate source ID '{s.id}'.")
        else:
            sources_by_id[s.id] = s
    discovered_urls = {s.url for s in sources}
    sources_by_url = {s.url: s for s in sources}

    highlights_by_id: dict[str, HighlightItem] = {}
    for h in highlights:
        if h.id in highlights_by_id:
            issues.append(f"Duplicate highlight ID '{h.id}'.")
        else:
            highlights_by_id[h.id] = h
        if not h.requestId or h.requestId != request_id:
            issues.append(
                f"Highlight '{h.id}' requestId '{h.requestId}' does not match session requestId '{request_id}'."
            )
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

    seen_citation_ids: set[str] = set()
    for c in citations:
        if c.id in seen_citation_ids:
            issues.append(f"Duplicate citation ID '{c.id}'.")
        else:
            seen_citation_ids.add(c.id)
        if not _is_valid_http_url(c.url):
            issues.append(
                f"Citation '{c.id}' does not have a valid HTTP/HTTPS URL: '{c.url}'."
            )
        elif c.url not in discovered_urls:
            issues.append(
                f"Citation '{c.id}' URL '{c.url}' does not match any discovered source."
            )
        cited_src: SourceItem | None = None
        if c.sourceId is not None:
            cited_src = sources_by_id.get(c.sourceId)
            if cited_src is None:
                issues.append(
                    f"Citation '{c.id}' references unknown source ID '{c.sourceId}'."
                )
            elif cited_src.url != c.url:
                issues.append(
                    f"Citation '{c.id}' URL '{c.url}' does not match source '{cited_src.id}' URL '{cited_src.url}'."
                )
        else:
            cited_src = sources_by_url.get(c.url)

        claim_text = (c.quote or "").strip()
        if not claim_text and c.title and (cited_src is None or c.title.strip() != cited_src.title.strip()):
            claim_text = c.title.strip()
        if claim_text and cited_src is not None:
            claim_tokens = _content_tokens(claim_text)
            if claim_tokens:
                support_parts = [cited_src.title]
                support_parts.extend(h.passage for h in highlights if h.sourceId == cited_src.id)
                support_parts.extend(n.text for n in notes if n.sourceId == cited_src.id)
                support_tokens = _content_tokens(" ".join(support_parts))
                if not (claim_tokens & support_tokens):
                    issues.append(
                        f"Citation '{c.id}' claim is not supported by lexical evidence in source '{cited_src.id}'."
                    )

    seen_note_ids: set[str] = set()
    for n in notes:
        if n.id in seen_note_ids:
            issues.append(f"Duplicate note ID '{n.id}'.")
        else:
            seen_note_ids.add(n.id)
        if not n.requestId or n.requestId != request_id:
            issues.append(
                f"Note '{n.id}' requestId '{n.requestId}' does not match session requestId '{request_id}'."
            )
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
