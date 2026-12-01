"""Gatekeeper Agent: deterministic traceability checks + Ollama evidence audit."""

from __future__ import annotations

import asyncio
import json

from app.config import Settings
from app.models.research import (
    GatekeeperResult,
    ResearchEngineResult,
    SynthesisResult,
    ValidationIssue,
)
from app.providers.ollama import OllamaClient

_GATEKEEPER_SYSTEM_PROMPT = """You are the DICE Gatekeeper Agent.
Audit the synthesized answer and findings against the raw extracted research evidence.

VALIDATION RESPONSIBILITIES:
1. Verify every claim in `final_answer` and `findings` is supported by the extracted evidence.
2. Flag unsupported conclusions, missing source attribution, or ignored contradictions.
3. Never artificially approve weak or ungrounded evidence.
4. Output ONLY valid JSON matching this schema:
{
  "status": "passed" | "flagged" | "failed",
  "confidence": 0.0,
  "issues": [
    {
      "severity": "low" | "medium" | "high",
      "message": "string",
      "affected_id": "string or null"
    }
  ],
  "notes": "concise summary of validation outcome"
}"""


class GatekeeperAgent:
    """Two-stage validator: deterministic traceability + Ollama semantic audit."""

    def __init__(self, settings: Settings, ollama_client: OllamaClient) -> None:
        self.settings = settings
        self.ollama_client = ollama_client

    async def validate(
        self,
        *,
        query: str,
        engine_result: ResearchEngineResult,
        synthesis: SynthesisResult,
        cancel_event: asyncio.Event | None = None,
    ) -> GatekeeperResult:
        issues: list[ValidationIssue] = []

        succeeded_ids = {
            s.id for s in engine_result.sources_processed if s.status == "completed"
        }
        discovered_urls = {s.url for s in engine_result.sources_discovered} | {
            s.url for s in engine_result.sources_processed
        }

        if not synthesis.final_answer.strip():
            issues.append(
                ValidationIssue(
                    severity="high",
                    message="Final answer is empty.",
                    affected_id=None,
                )
            )

        if not synthesis.findings:
            issues.append(
                ValidationIssue(
                    severity="high",
                    message="No grounded findings were produced.",
                    affected_id=None,
                )
            )

        for finding in synthesis.findings:
            if not finding.source_ids:
                issues.append(
                    ValidationIssue(
                        severity="high",
                        message=f"Finding '{finding.id}' is missing source attribution.",
                        affected_id=finding.id,
                    )
                )
            else:
                unknown_ids = [sid for sid in finding.source_ids if sid not in succeeded_ids]
                if unknown_ids:
                    issues.append(
                        ValidationIssue(
                            severity="high",
                            message=f"Finding '{finding.id}' references unknown/failed source IDs: {unknown_ids}.",
                            affected_id=finding.id,
                        )
                    )

        for citation in synthesis.citations:
            if citation.url not in discovered_urls:
                issues.append(
                    ValidationIssue(
                        severity="high",
                        message=f"Citation '{citation.id}' URL '{citation.url}' was not discovered by the research engine.",
                        affected_id=citation.id,
                    )
                )

        if not synthesis.citations:
            issues.append(
                ValidationIssue(
                    severity="medium",
                    message="No citations included in synthesis output.",
                    affected_id=None,
                )
            )

        # Fail fast on critical deterministic violations without calling Ollama
        if any(issue.severity == "high" for issue in issues):
            summary = "; ".join(issue.message for issue in issues if issue.severity == "high")
            return GatekeeperResult(
                status="failed",
                confidence=0.0,
                issues=issues,
                notes=f"Validation failed: {summary}",
            )

        if engine_result.completion_status == "partial":
            issues.append(
                ValidationIssue(
                    severity="medium",
                    message="Research completed with partial sources; some sources failed or were skipped.",
                    affected_id=None,
                )
            )

        audit_payload = {
            "query": query,
            "synthesis": synthesis.model_dump(by_alias=True),
            "sources_processed": [
                {
                    "id": s.id,
                    "url": s.url,
                    "status": s.status,
                    "snippet": s.snippet,
                    "extracted_text": s.extracted_text[:3000],
                }
                for s in engine_result.sources_processed
                if s.status == "completed"
            ],
            "evidence_references": [e.model_dump() for e in engine_result.evidence_references],
        }

        raw = await self.ollama_client.chat_json(
            system_prompt=_GATEKEEPER_SYSTEM_PROMPT,
            user_prompt=json.dumps(audit_payload, ensure_ascii=False),
            model=self.settings.effective_gatekeeper_model,
            cancel_event=cancel_event,
        )

        llm_result = GatekeeperResult.model_validate(raw)
        combined_issues = [*issues, *llm_result.issues]

        if any(i.severity == "high" for i in combined_issues) or llm_result.status == "failed":
            final_status = "failed"
        elif (
            any(i.severity == "medium" for i in combined_issues)
            or llm_result.status == "flagged"
            or llm_result.confidence < 0.6
        ):
            final_status = "flagged"
        else:
            final_status = "passed"

        notes = llm_result.notes.strip() or f"Gatekeeper validation {final_status}."
        if final_status == "flagged" and issues:
            det_notes = "; ".join(i.message for i in issues)
            if det_notes not in notes:
                notes = f"{notes} ({det_notes})"

        return GatekeeperResult(
            status=final_status,
            confidence=llm_result.confidence,
            issues=combined_issues,
            notes=notes,
        )
