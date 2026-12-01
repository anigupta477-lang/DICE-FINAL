"""Adapter wrapping Hemant's independent research engine plus a deterministic mock."""

from __future__ import annotations

import asyncio
import importlib
import inspect
from collections.abc import Awaitable, Callable
from typing import Protocol

from app.config import Settings
from app.models.events import utc_now_iso
from app.models.research import (
    CitationMetadata,
    DiscoveredSource,
    EvidenceItem,
    ProcessedSource,
    ResearchEngineResult,
    ResearchProgressEvent,
)

ProgressCallback = Callable[[ResearchProgressEvent], Awaitable[None] | None]


class ResearchEngineError(Exception):
    """Base exception for research engine adapter failures."""


class ResearchEngineUnavailableError(ResearchEngineError):
    """Raised when the configured research engine module cannot be loaded."""


class ResearchEngineAdapter(Protocol):
    """Interface consumed by ResearchCoordinator."""

    async def run(
        self,
        query: str,
        *,
        request_id: str,
        max_sources: int = 6,
        progress_callback: ProgressCallback | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> ResearchEngineResult: ...


class HemantResearchEngineAdapter:
    """Dynamically loads and invokes Hemant's `run_research` entrypoint."""

    def __init__(self, module_spec: str = "research_engine:run_research") -> None:
        self.module_spec = module_spec

    def _resolve_callable(self):
        if ":" not in self.module_spec:
            raise ResearchEngineUnavailableError(
                f"Invalid DICE_RESEARCH_ENGINE_MODULE '{self.module_spec}'; expected 'module:callable'"
            )
        module_name, attr_name = self.module_spec.split(":", 1)
        try:
            module = importlib.import_module(module_name)
        except ImportError as exc:
            raise ResearchEngineUnavailableError(
                f"Research engine module '{module_name}' is not installed or importable: {exc}"
            ) from exc

        fn = getattr(module, attr_name, None)
        if fn is None or not callable(fn):
            raise ResearchEngineUnavailableError(
                f"Callable '{attr_name}' not found in '{module_name}'"
            )
        return fn

    async def run(
        self,
        query: str,
        *,
        request_id: str,
        max_sources: int = 6,
        progress_callback: ProgressCallback | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> ResearchEngineResult:
        fn = self._resolve_callable()
        capped_sources = max(1, min(6, max_sources))

        kwargs: dict[str, object] = {
            "max_sources": capped_sources,
            "progress_callback": progress_callback,
        }
        sig = inspect.signature(fn)
        if "request_id" in sig.parameters:
            kwargs["request_id"] = request_id
        if "cancel_event" in sig.parameters:
            kwargs["cancel_event"] = cancel_event

        raw_result = await fn(query, **kwargs)
        if isinstance(raw_result, ResearchEngineResult):
            return raw_result
        if isinstance(raw_result, dict):
            return ResearchEngineResult.model_validate(raw_result)
        return ResearchEngineResult.model_validate(raw_result, from_attributes=True)


class MockResearchEngineAdapter:
    """Deterministic async research engine stub for dev and integration tests."""

    def __init__(self, step_delay_seconds: float = 0.01) -> None:
        self.step_delay_seconds = step_delay_seconds

    async def _emit(
        self,
        callback: ProgressCallback | None,
        event: ResearchProgressEvent,
    ) -> None:
        if callback is None:
            return
        res = callback(event)
        if inspect.isawaitable(res):
            await res

    async def run(
        self,
        query: str,
        *,
        request_id: str,
        max_sources: int = 6,
        progress_callback: ProgressCallback | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> ResearchEngineResult:
        capped = max(1, min(6, max_sources))
        sources = [
            DiscoveredSource(
                id="src-1",
                url="https://docs.example.org/overview",
                title=f"{query} — Overview",
                domain="docs.example.org",
            ),
            DiscoveredSource(
                id="src-2",
                url="https://spec.example.org/architecture",
                title=f"{query} — Architecture",
                domain="spec.example.org",
            ),
        ][:capped]

        if cancel_event is not None and cancel_event.is_set():
            return ResearchEngineResult(query=query, completion_status="cancelled")

        await self._emit(
            progress_callback,
            ResearchProgressEvent(event_type="discovery_started", timestamp=utc_now_iso()),
        )
        await asyncio.sleep(self.step_delay_seconds)

        if cancel_event is not None and cancel_event.is_set():
            return ResearchEngineResult(query=query, completion_status="cancelled")

        await self._emit(
            progress_callback,
            ResearchProgressEvent(
                event_type="sources_discovered",
                sources=sources,
                total=len(sources),
                timestamp=utc_now_iso(),
            ),
        )

        processed: list[ProcessedSource] = []
        evidence: list[EvidenceItem] = []
        citations: list[CitationMetadata] = []
        findings: list[str] = []

        total = len(sources)
        for idx, src in enumerate(sources, start=1):
            if cancel_event is not None and cancel_event.is_set():
                return ResearchEngineResult(
                    query=query,
                    sources_discovered=sources,
                    sources_processed=processed,
                    extracted_findings=findings,
                    evidence_references=evidence,
                    citation_metadata=citations,
                    completion_status="cancelled",
                )

            await self._emit(
                progress_callback,
                ResearchProgressEvent(
                    event_type="source_processing",
                    source_id=src.id,
                    url=src.url,
                    title=src.title,
                    domain=src.domain,
                    index=idx,
                    total=total,
                    timestamp=utc_now_iso(),
                ),
            )
            await asyncio.sleep(self.step_delay_seconds)

            if cancel_event is not None and cancel_event.is_set():
                return ResearchEngineResult(
                    query=query,
                    sources_discovered=sources,
                    sources_processed=processed,
                    extracted_findings=findings,
                    evidence_references=evidence,
                    citation_metadata=citations,
                    completion_status="cancelled",
                )

            snippet = f"Extracted evidence for '{query}' from {src.title}."
            processed.append(
                ProcessedSource(
                    id=src.id,
                    url=src.url,
                    title=src.title,
                    domain=src.domain,
                    status="completed",
                    extracted_text=f"{snippet} Key details verified on {src.domain}.",
                    snippet=snippet,
                )
            )
            evidence.append(
                EvidenceItem(
                    id=f"ev-{idx}",
                    source_id=src.id,
                    excerpt=snippet,
                    relevance_note="Direct match to query",
                )
            )
            citations.append(
                CitationMetadata(
                    id=f"cit-{idx}",
                    source_id=src.id,
                    title=src.title,
                    url=src.url,
                    domain=src.domain,
                    quote=snippet,
                )
            )
            findings.append(snippet)

            await self._emit(
                progress_callback,
                ResearchProgressEvent(
                    event_type="source_completed",
                    source_id=src.id,
                    url=src.url,
                    title=src.title,
                    domain=src.domain,
                    index=idx,
                    total=total,
                    snippet=snippet,
                    timestamp=utc_now_iso(),
                ),
            )

        await self._emit(
            progress_callback,
            ResearchProgressEvent(event_type="discovery_completed", timestamp=utc_now_iso()),
        )

        return ResearchEngineResult(
            query=query,
            sources_discovered=sources,
            sources_processed=processed,
            extracted_findings=findings,
            evidence_references=evidence,
            citation_metadata=citations,
            completion_status="completed",
        )


def build_research_engine_adapter(settings: Settings) -> ResearchEngineAdapter:
    """Instantiate either the real Hemant adapter or the mock stub."""
    if settings.dice_research_engine_mode == "mock":
        return MockResearchEngineAdapter()
    return HemantResearchEngineAdapter(settings.dice_research_engine_module)
