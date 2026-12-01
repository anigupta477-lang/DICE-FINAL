"""Tests for ResearchCoordinator error handling, secret redaction, and single-source failure."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from app.adapters.research_engine import (
    CapturedSelectionResult,
    OpenedSourceResult,
    ResearchEngineError,
    SourceOpenError,
)
from app.agents.gatekeeper.agent import GatekeeperAgent
from app.config import Settings
from app.models.jobs import JobRecord
from app.models.research import DiscoveredSource
from app.orchestration.coordinator import ResearchCoordinator
from app.storage.session_store import SessionStore


class _FailingDiscoveryEngine:
    def __init__(self, exc: Exception) -> None:
        self._exc = exc

    async def discover_sources(self, query: str, **kwargs: Any) -> list[DiscoveredSource]:
        raise self._exc

    async def open_browser_session(self) -> Any:
        raise AssertionError("Should not open browser when discovery fails")


class _SingleSourceFailBrowser:
    def __init__(self) -> None:
        self.opened_urls: list[str] = []
        self.closed = False

    async def open_source(
        self, url: str, *, cancel_event: asyncio.Event | None = None
    ) -> OpenedSourceResult:
        self.opened_urls.append(url)
        if "broken.example.org" in url:
            raise SourceOpenError("TIMEOUT: Navigation timed out for https://broken.example.org")
        return OpenedSourceResult(requested_url=url, final_url=url, title="Healthy Page", status_code=200)

    async def capture_selection(self) -> CapturedSelectionResult:
        return CapturedSelectionResult(passage="Healthy verbatim quote.")

    async def close(self) -> None:
        self.closed = True


class _PartialSourceEngine:
    def __init__(self, browser: _SingleSourceFailBrowser) -> None:
        self._browser = browser

    async def discover_sources(self, query: str, **kwargs: Any) -> list[DiscoveredSource]:
        return [
            DiscoveredSource(
                id="src-1",
                url="https://broken.example.org/page",
                title="Broken Source",
                domain="broken.example.org",
            ),
            DiscoveredSource(
                id="src-2",
                url="https://healthy.example.org/page",
                title="Healthy Source",
                domain="healthy.example.org",
            ),
        ]

    async def open_browser_session(self) -> Any:
        return self._browser


async def test_discovery_failure_redacts_secrets_and_fails_cleanly(tmp_path: Path) -> None:
    cfg = Settings(_env_file=None, dice_sessions_dir=str(tmp_path / "sessions"))
    events: list[dict[str, Any]] = []

    async def broadcast(ev: dict[str, Any]) -> None:
        events.append(ev)

    engine = _FailingDiscoveryEngine(
        ResearchEngineError("Auth failed with tvly-supersecret123 and Bearer mytoken999")
    )
    coordinator = ResearchCoordinator(
        settings=cfg,
        research_engine=engine,  # type: ignore[arg-type]
        gatekeeper_agent=GatekeeperAgent(cfg, None),
        broadcast=broadcast,
        session_store=SessionStore(tmp_path / "sessions"),
    )
    job = JobRecord(request_id="req-err-1", query="test")

    await coordinator.run(job)

    assert job.state == "failed"
    assert "tvly-supersecret123" not in (job.error or "")
    assert "mytoken999" not in (job.error or "")
    assert "[REDACTED]" in (job.error or "")
    failed_events = [e for e in events if e["type"] == "research.failed"]
    assert len(failed_events) == 1


async def test_single_source_open_failure_does_not_fail_session(tmp_path: Path) -> None:
    cfg = Settings(_env_file=None, dice_sessions_dir=str(tmp_path / "sessions"))
    store = SessionStore(tmp_path / "sessions")
    events: list[dict[str, Any]] = []

    async def broadcast(ev: dict[str, Any]) -> None:
        events.append(ev)

    browser = _SingleSourceFailBrowser()
    coordinator = ResearchCoordinator(
        settings=cfg,
        research_engine=_PartialSourceEngine(browser),  # type: ignore[arg-type]
        gatekeeper_agent=GatekeeperAgent(cfg, None),
        broadcast=broadcast,
        session_store=store,
    )
    job = JobRecord(request_id="req-partial-1", query="test")

    task = asyncio.create_task(coordinator.run(job))
    while job.state != "reviewing" or job.sources[0].status != "failed":
        await asyncio.sleep(0.01)

    # First source failed, but session is still reviewing and src-2 is still queued
    assert job.state == "reviewing"
    assert job.sources[0].status == "failed"
    assert job.sources[1].status == "queued"
    assert any(e["type"] == "source.failed" and e["payload"]["sourceId"] == "src-1" for e in events)

    # Cannot capture highlight from failed source
    err = await coordinator.handle_save_highlight(job)
    assert err is not None
    assert err["payload"]["code"] == "SOURCE_FAILED"

    # Advance to src-2, capture highlight, and complete
    await coordinator.handle_next_source(job)
    assert job.sources[0].status == "failed"  # remains failed, not overwritten as reviewed
    assert job.active_source_id == "src-2"
    assert job.sources[1].status == "reviewing"

    assert await coordinator.handle_save_highlight(job) is None
    await coordinator.handle_next_source(job)
    await task

    assert job.state == "completed"
    assert job.sources[0].status == "failed"
    assert job.sources[1].status == "reviewed"
    assert len(job.highlights) == 1
    assert job.highlights[0].sourceId == "src-2"
    assert browser.closed is True
