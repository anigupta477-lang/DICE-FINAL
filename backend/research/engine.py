"""Sequential research engine orchestrating discovery, browser fetch, and extraction."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone

import httpx

from research.browser import ResearchBrowserSession
from research.config import ResearchConfig
from research.discovery import discover_sources
from research.errors import ErrorCode, ResearchEngineStageError, format_error
from research.extraction import extract_and_rank
from research.models import (
    CitationMetadata,
    DiscoveredSource,
    EvidenceItem,
    ProcessedSource,
    ProcessingError,
    ResearchEngineResult,
    ResearchProgressEvent,
)
from research.security import check_robots_allowed

ProgressCallback = Callable[[ResearchProgressEvent], Awaitable[None] | None]

_SKIP_ERROR_CODES: frozenset[str] = frozenset(
    {
        "ROBOTS_DENIED",
        "URL_REJECTED",
        "NON_HTML",
        "CAPTCHA_DETECTED",
        "LOGIN_REQUIRED",
    }
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


async def _emit(
    callback: ProgressCallback | None,
    event: ResearchProgressEvent,
) -> None:
    if callback is None:
        return
    res = callback(event)
    if inspect.isawaitable(res):
        await res


def _stage_for_error(code: ErrorCode) -> str:
    if code == "ROBOTS_DENIED":
        return "robots"
    if code in ("BROWSER_LAUNCH_FAILED", "BROWSER_CRASHED", "NAV_TIMEOUT", "NAV_FAILED", "URL_REJECTED", "NON_HTML"):
        return "navigation"
    if code in ("EXTRACTION_EMPTY", "CAPTCHA_DETECTED", "LOGIN_REQUIRED"):
        return "extraction"
    if code == "CANCELLED":
        return "cancelled"
    return "discovery"


async def _sleep_cancellable(delay_ms: int, cancel_event: asyncio.Event | None) -> bool:
    """Sleep up to delay_ms; return True if cancelled during the wait."""
    if delay_ms <= 0:
        return bool(cancel_event is not None and cancel_event.is_set())
    if cancel_event is None:
        await asyncio.sleep(delay_ms / 1000.0)
        return False
    if cancel_event.is_set():
        return True
    try:
        await asyncio.wait_for(cancel_event.wait(), timeout=delay_ms / 1000.0)
        return cancel_event.is_set()
    except TimeoutError:
        return False


async def run_research(
    query: str,
    *,
    request_id: str | None = None,
    max_sources: int = 6,
    progress_callback: ProgressCallback | None = None,
    cancel_event: asyncio.Event | None = None,
    config: ResearchConfig | None = None,
) -> ResearchEngineResult:
    """Execute the full sequential research pipeline for a query."""
    del request_id  # Reserved for caller correlation.
    cfg = config or ResearchConfig()
    capped_sources = max(1, min(6, max_sources))

    if cancel_event is not None and cancel_event.is_set():
        return ResearchEngineResult(query=query, completion_status="cancelled")

    await _emit(
        progress_callback,
        ResearchProgressEvent(event_type="discovery_started", timestamp=_utc_now_iso()),
    )

    try:
        discovered: list[DiscoveredSource] = await discover_sources(
            query,
            cfg,
            max_sources=capped_sources,
            cancel_event=cancel_event,
        )
    except ResearchEngineStageError as exc:
        if exc.code == "CANCELLED":
            return ResearchEngineResult(query=query, completion_status="cancelled")
        return ResearchEngineResult(
            query=query,
            processing_errors=[
                ProcessingError(stage="discovery", message=format_error(exc.code))
            ],
            completion_status="failed",
        )

    if cancel_event is not None and cancel_event.is_set():
        return ResearchEngineResult(
            query=query,
            sources_discovered=discovered,
            completion_status="cancelled",
        )

    await _emit(
        progress_callback,
        ResearchProgressEvent(
            event_type="sources_discovered",
            sources=discovered,
            total=len(discovered),
            timestamp=_utc_now_iso(),
        ),
    )

    processed: list[ProcessedSource] = []
    evidence: list[EvidenceItem] = []
    citations: list[CitationMetadata] = []
    findings: list[str] = []
    errors: list[ProcessingError] = []

    total = len(discovered)

    try:
        async with (
            ResearchBrowserSession(cfg) as browser_session,
            httpx.AsyncClient(
                timeout=5.0,
                follow_redirects=False,
                headers={"User-Agent": "DICE-Research"},
            ) as robots_client,
        ):
            for idx, src in enumerate(discovered, start=1):
                if cancel_event is not None and cancel_event.is_set():
                    return ResearchEngineResult(
                        query=query,
                        sources_discovered=discovered,
                        sources_processed=processed,
                        extracted_findings=findings,
                        evidence_references=evidence,
                        citation_metadata=citations,
                        processing_errors=errors,
                        completion_status="cancelled",
                    )

                await _emit(
                    progress_callback,
                    ResearchProgressEvent(
                        event_type="source_processing",
                        source_id=src.id,
                        url=src.url,
                        title=src.title,
                        domain=src.domain,
                        index=idx,
                        total=total,
                        timestamp=_utc_now_iso(),
                    ),
                )

                try:
                    if cfg.respect_robots:
                        allowed = await check_robots_allowed(src.url, client=robots_client)
                        if not allowed:
                            raise ResearchEngineStageError("ROBOTS_DENIED")

                    fetched = await browser_session.fetch_page(
                        src.url, cancel_event=cancel_event
                    )
                    extracted = extract_and_rank(
                        fetched.html,
                        query,
                        cfg,
                        url=fetched.final_url,
                        title=fetched.title or src.title,
                    )

                    processed.append(
                        ProcessedSource(
                            id=src.id,
                            url=src.url,
                            title=src.title,
                            domain=src.domain,
                            status="completed",
                            extracted_text=extracted.extracted_text,
                            snippet=extracted.snippet,
                        )
                    )
                    for excerpt in extracted.evidence_excerpts:
                        evidence.append(
                            EvidenceItem(
                                id=f"ev-{len(evidence) + 1}",
                                source_id=src.id,
                                excerpt=excerpt,
                                relevance_note="Ranked passage match",
                            )
                        )
                    citations.append(
                        CitationMetadata(
                            id=f"cit-{idx}",
                            source_id=src.id,
                            title=src.title,
                            url=src.url,
                            domain=src.domain,
                            quote=extracted.snippet,
                        )
                    )
                    findings.append(extracted.snippet)

                    await _emit(
                        progress_callback,
                        ResearchProgressEvent(
                            event_type="source_completed",
                            source_id=src.id,
                            url=src.url,
                            title=src.title,
                            domain=src.domain,
                            index=idx,
                            total=total,
                            snippet=extracted.snippet,
                            timestamp=_utc_now_iso(),
                        ),
                    )
                except ResearchEngineStageError as exc:
                    if exc.code == "CANCELLED":
                        return ResearchEngineResult(
                            query=query,
                            sources_discovered=discovered,
                            sources_processed=processed,
                            extracted_findings=findings,
                            evidence_references=evidence,
                            citation_metadata=citations,
                            processing_errors=errors,
                            completion_status="cancelled",
                        )

                    err_msg = format_error(exc.code)
                    is_skip = exc.code in _SKIP_ERROR_CODES
                    processed.append(
                        ProcessedSource(
                            id=src.id,
                            url=src.url,
                            title=src.title,
                            domain=src.domain,
                            status="skipped" if is_skip else "failed",
                            error=err_msg,
                        )
                    )
                    errors.append(
                        ProcessingError(
                            source_id=src.id,
                            stage=_stage_for_error(exc.code),
                            message=err_msg,
                        )
                    )
                    await _emit(
                        progress_callback,
                        ResearchProgressEvent(
                            event_type="source_skipped" if is_skip else "source_failed",
                            source_id=src.id,
                            url=src.url,
                            title=src.title,
                            domain=src.domain,
                            index=idx,
                            total=total,
                            error=err_msg,
                            timestamp=_utc_now_iso(),
                        ),
                    )

                if idx < total:
                    cancelled = await _sleep_cancellable(
                        cfg.inter_source_delay_ms, cancel_event
                    )
                    if cancelled:
                        return ResearchEngineResult(
                            query=query,
                            sources_discovered=discovered,
                            sources_processed=processed,
                            extracted_findings=findings,
                            evidence_references=evidence,
                            citation_metadata=citations,
                            processing_errors=errors,
                            completion_status="cancelled",
                        )
    except ResearchEngineStageError as exc:
        if exc.code == "CANCELLED":
            return ResearchEngineResult(
                query=query,
                sources_discovered=discovered,
                sources_processed=processed,
                extracted_findings=findings,
                evidence_references=evidence,
                citation_metadata=citations,
                processing_errors=errors,
                completion_status="cancelled",
            )
        errors.append(
            ProcessingError(stage="browser", message=format_error(exc.code))
        )
        return ResearchEngineResult(
            query=query,
            sources_discovered=discovered,
            sources_processed=processed,
            extracted_findings=findings,
            evidence_references=evidence,
            citation_metadata=citations,
            processing_errors=errors,
            completion_status="failed",
        )

    await _emit(
        progress_callback,
        ResearchProgressEvent(event_type="discovery_completed", timestamp=_utc_now_iso()),
    )

    completed_count = sum(1 for p in processed if p.status == "completed")
    if completed_count == total and total > 0:
        status = "completed"
    elif completed_count > 0:
        status = "partial"
    else:
        status = "failed"

    return ResearchEngineResult(
        query=query,
        sources_discovered=discovered,
        sources_processed=processed,
        extracted_findings=findings,
        evidence_references=evidence,
        citation_metadata=citations,
        processing_errors=errors,
        completion_status=status,
    )
