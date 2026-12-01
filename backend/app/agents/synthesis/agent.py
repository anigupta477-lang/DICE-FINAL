"""Synthesis Agent: consolidates extracted evidence into grounded findings and citations."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable

from app.config import Settings
from app.models.research import (
    CitationItem,
    FindingItem,
    ResearchEngineResult,
    SynthesisResult,
)
from app.providers.ollama import OllamaClient

SynthesisProgressCallback = Callable[[int, str, list[FindingItem] | None], Awaitable[None]]

_SYNTHESIS_SYSTEM_PROMPT = """You are the DICE Synthesis Agent.
Synthesize the provided research evidence into a concise, accurate JSON response.

STRICT GROUNDING RULES:
1. Use ONLY the provided sources, excerpts, and citations.
2. NEVER invent URLs, source IDs, quotes, or facts not present in the evidence.
3. Every finding MUST reference at least one valid source ID from `sources_processed`.
4. If sources contradict each other, explicitly list the contradiction in `contradictions`.
5. Output ONLY valid JSON matching this exact schema:
{
  "final_answer": "string",
  "findings": [
    {
      "id": "find-1",
      "title": "string",
      "summary": "string",
      "confidence": 0.0,
      "sourceIds": ["src-1"]
    }
  ],
  "citations": [
    {
      "id": "cit-1",
      "title": "string",
      "url": "https://...",
      "domain": "string or null",
      "quote": "string or null"
    }
  ],
  "contradictions": ["string"]
}"""


class SynthesisError(Exception):
    """Raised when synthesis cannot produce grounded output."""


class SynthesisAgent:
    """Consolidates ResearchEngineResult into SynthesisResult via local Ollama."""

    def __init__(self, settings: Settings, ollama_client: OllamaClient) -> None:
        self.settings = settings
        self.ollama_client = ollama_client

    async def synthesize(
        self,
        *,
        query: str,
        engine_result: ResearchEngineResult,
        cancel_event: asyncio.Event | None = None,
        on_progress: SynthesisProgressCallback | None = None,
    ) -> SynthesisResult:
        usable_sources = [
            s
            for s in engine_result.sources_processed
            if s.status == "completed" and (s.extracted_text.strip() or s.snippet)
        ]
        if not usable_sources and not engine_result.evidence_references:
            raise SynthesisError("No usable sources were extracted to synthesize an answer.")

        if on_progress is not None:
            await on_progress(15, "Preparing extracted evidence", None)

        usable_ids = {s.id for s in usable_sources}
        discovered_urls = {s.url: s for s in engine_result.sources_discovered}
        for s in usable_sources:
            discovered_urls.setdefault(s.url, s)  # type: ignore[arg-type]

        evidence_payload = {
            "query": query,
            "sources_processed": [
                {
                    "id": s.id,
                    "title": s.title,
                    "url": s.url,
                    "domain": s.domain,
                    "snippet": s.snippet,
                    "extracted_text": s.extracted_text[:4000],
                }
                for s in usable_sources
            ],
            "evidence_references": [e.model_dump() for e in engine_result.evidence_references],
            "citation_metadata": [c.model_dump() for c in engine_result.citation_metadata],
        }

        if on_progress is not None:
            await on_progress(45, "Synthesizing findings with local model", None)

        raw = await self.ollama_client.chat_json(
            system_prompt=_SYNTHESIS_SYSTEM_PROMPT,
            user_prompt=json.dumps(evidence_payload, ensure_ascii=False),
            model=self.settings.effective_synthesis_model,
            cancel_event=cancel_event,
        )

        parsed = SynthesisResult.model_validate(raw)

        # Enforce strict grounding: keep only findings with valid source_ids and citations with known URLs
        grounded_findings: list[FindingItem] = []
        for idx, finding in enumerate(parsed.findings, start=1):
            valid_ids = [sid for sid in finding.source_ids if sid in usable_ids]
            if valid_ids:
                grounded_findings.append(
                    FindingItem(
                        id=finding.id or f"find-{idx}",
                        title=finding.title.strip(),
                        summary=finding.summary.strip(),
                        confidence=finding.confidence,
                        source_ids=valid_ids,
                    )
                )

        grounded_citations: list[CitationItem] = []
        seen_urls: set[str] = set()
        for idx, citation in enumerate(parsed.citations, start=1):
            if citation.url in discovered_urls and citation.url not in seen_urls:
                seen_urls.add(citation.url)
                grounded_citations.append(
                    CitationItem(
                        id=citation.id or f"cit-{idx}",
                        title=citation.title or discovered_urls[citation.url].title,
                        url=citation.url,
                        domain=citation.domain or discovered_urls[citation.url].domain,
                        quote=citation.quote,
                    )
                )

        # Backfill citations from engine citation_metadata if LLM omitted any valid ones
        if not grounded_citations:
            for idx, meta in enumerate(engine_result.citation_metadata, start=1):
                if meta.url in discovered_urls and meta.url not in seen_urls:
                    seen_urls.add(meta.url)
                    grounded_citations.append(
                        CitationItem(
                            id=meta.id or f"cit-{idx}",
                            title=meta.title,
                            url=meta.url,
                            domain=meta.domain,
                            quote=meta.quote,
                        )
                    )

        final_answer = parsed.final_answer.strip()
        if not final_answer:
            raise SynthesisError("Synthesis model returned an empty final_answer.")
        if not grounded_findings:
            raise SynthesisError("Synthesis produced no findings attributable to extracted sources.")

        result = SynthesisResult(
            final_answer=final_answer,
            findings=grounded_findings,
            citations=grounded_citations,
            contradictions=[c.strip() for c in parsed.contradictions if c.strip()],
        )

        if on_progress is not None:
            await on_progress(100, "Synthesis complete", result.findings)

        return result
