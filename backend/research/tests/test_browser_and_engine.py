"""End-to-end browser, extraction, cancellation, cleanup, and adapter tests."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx
import pytest
import respx
from playwright.async_api import Browser, BrowserContext, Page, async_playwright

from app.adapters.research_engine import HemantResearchEngineAdapter
from research import browser as browser_mod
from research import engine as engine_mod
from research.browser import ResearchBrowserSession
from research.config import ResearchConfig
from research.engine import run_research
from research.errors import ResearchEngineStageError
from research.models import ResearchProgressEvent
from research.tests.conftest import LocalServerState

TAVILY_URL = "https://api.tavily.com/search"


def _test_config(
    *,
    api_key: str | None = "tvly-test-key-e2e",
    headless: bool = True,
    page_timeout_s: float = 10.0,
    inter_source_delay_ms: int = 0,
    respect_robots: bool = True,
    allow_private_urls: bool = True,
) -> ResearchConfig:
    return ResearchConfig(
        _env_file=None,
        tavily_api_key=api_key,
        headless=headless,
        page_timeout_s=page_timeout_s,
        inter_source_delay_ms=inter_source_delay_ms,
        respect_robots=respect_robots,
        allow_private_urls=allow_private_urls,
    )


def _mock_tavily_results(results: list[dict[str, Any]]) -> respx.MockRouter:
    router = respx.mock(assert_all_mocked=False)
    router.route(host="127.0.0.1").pass_through()
    router.post(TAVILY_URL).mock(
        return_value=httpx.Response(200, json={"results": results})
    )
    return router


async def test_sequential_browser_processing_and_successful_extraction(
    local_research_server: tuple[str, LocalServerState],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scenarios 10 & 12: Only 1 page open at a time, sequential events, real Playwright + Trafilatura."""
    base_url, server_state = local_research_server
    cfg = _test_config(headless=True)
    events: list[ResearchProgressEvent] = []

    open_pages = 0
    max_open_pages = 0
    orig_new_page = BrowserContext.new_page
    orig_page_close = Page.close

    async def tracked_new_page(self: BrowserContext, *args: Any, **kwargs: Any) -> Page:
        nonlocal open_pages, max_open_pages
        page = await orig_new_page(self, *args, **kwargs)
        open_pages += 1
        max_open_pages = max(max_open_pages, open_pages)
        return page

    async def tracked_page_close(self: Page, *args: Any, **kwargs: Any) -> None:
        nonlocal open_pages
        open_pages = max(0, open_pages - 1)
        await orig_page_close(self, *args, **kwargs)

    monkeypatch.setattr(BrowserContext, "new_page", tracked_new_page)
    monkeypatch.setattr(Page, "close", tracked_page_close)

    tavily_results = [
        {"url": f"{base_url}/article-1", "title": "Surface Codes", "score": 0.95},
        {"url": f"{base_url}/article-2", "title": "Neutral Atoms", "score": 0.85},
    ]

    with _mock_tavily_results(tavily_results):
        result = await run_research(
            "quantum error correction",
            max_sources=6,
            progress_callback=events.append,
            config=cfg,
        )

    assert result.completion_status == "completed"
    assert len(result.sources_discovered) == 2
    assert len(result.sources_processed) == 2
    assert all(s.status == "completed" for s in result.sources_processed)
    assert max_open_pages == 1
    assert server_state.max_concurrent_requests == 1

    event_types = [e.event_type for e in events]
    assert event_types == [
        "discovery_started",
        "sources_discovered",
        "source_processing",
        "source_completed",
        "source_processing",
        "source_completed",
        "discovery_completed",
    ]
    assert events[2].source_id == "src-1"
    assert events[3].source_id == "src-1"
    assert events[4].source_id == "src-2"
    assert events[5].source_id == "src-2"


async def test_headed_browser_default_and_launch_argument(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scenario 11: ResearchConfig().headless defaults to False and is passed to Chromium launch."""
    monkeypatch.delenv("DICE_RESEARCH_HEADLESS", raising=False)
    default_cfg = ResearchConfig(_env_file=None, allow_private_urls=True)
    assert default_cfg.headless is False

    launched_headless_values: list[bool] = []
    from playwright.async_api import BrowserType

    orig_launch = BrowserType.launch

    async def spy_launch(self: BrowserType, *args: Any, **kwargs: Any) -> Browser:
        launched_headless_values.append(bool(kwargs.get("headless")))
        return await orig_launch(self, *args, **kwargs)

    monkeypatch.setattr(BrowserType, "launch", spy_launch)

    async with ResearchBrowserSession(default_cfg):
        pass

    assert launched_headless_values == [False]


async def test_navigation_timeout_and_partial_continuation(
    local_research_server: tuple[str, LocalServerState],
) -> None:
    """Scenarios 13 & 14: NAV_TIMEOUT on slow source continues to next source -> partial status."""
    base_url, _ = local_research_server
    cfg = _test_config(headless=True, page_timeout_s=1.0)
    events: list[ResearchProgressEvent] = []

    tavily_results = [
        {"url": f"{base_url}/slow", "title": "Slow Page", "score": 0.95},
        {"url": f"{base_url}/article-1", "title": "Fast Article", "score": 0.85},
    ]

    with _mock_tavily_results(tavily_results):
        result = await run_research(
            "quantum error correction",
            progress_callback=events.append,
            config=cfg,
        )

    assert result.completion_status == "partial"
    assert len(result.sources_processed) == 2

    slow_src, fast_src = result.sources_processed
    assert slow_src.id == "src-1"
    assert slow_src.status == "failed"
    assert slow_src.error is not None
    assert "NAV_TIMEOUT" in slow_src.error

    assert fast_src.id == "src-2"
    assert fast_src.status == "completed"
    assert fast_src.extracted_text

    assert len(result.processing_errors) == 1
    assert result.processing_errors[0].source_id == "src-1"
    assert "NAV_TIMEOUT" in result.processing_errors[0].message
    assert any(e.event_type == "source_failed" and e.source_id == "src-1" for e in events)
    assert any(e.event_type == "source_completed" and e.source_id == "src-2" for e in events)


async def test_captcha_login_and_robots_handling(
    local_research_server: tuple[str, LocalServerState],
) -> None:
    """Scenario 15: CAPTCHA_DETECTED, LOGIN_REQUIRED, and ROBOTS_DENIED are skipped safely."""
    base_url, server_state = local_research_server
    cfg = _test_config(headless=True, respect_robots=True)
    events: list[ResearchProgressEvent] = []

    tavily_results = [
        {"url": f"{base_url}/captcha", "title": "Captcha Gate", "score": 0.95},
        {"url": f"{base_url}/login", "title": "Login Gate", "score": 0.90},
        {"url": f"{base_url}/blocked/secret-doc", "title": "Robots Blocked", "score": 0.85},
        {"url": f"{base_url}/article-1", "title": "Valid Article", "score": 0.80},
    ]

    with _mock_tavily_results(tavily_results):
        result = await run_research(
            "quantum error correction",
            progress_callback=events.append,
            config=cfg,
        )

    assert result.completion_status == "partial"
    by_id = {s.id: s for s in result.sources_processed}

    assert by_id["src-1"].status == "skipped"
    assert "CAPTCHA_DETECTED" in (by_id["src-1"].error or "")

    assert by_id["src-2"].status == "skipped"
    assert "LOGIN_REQUIRED" in (by_id["src-2"].error or "")

    assert by_id["src-3"].status == "skipped"
    assert "ROBOTS_DENIED" in (by_id["src-3"].error or "")
    assert "/blocked/secret-doc" not in server_state.requested_paths

    assert by_id["src-4"].status == "completed"
    assert sum(1 for e in events if e.event_type == "source_skipped") == 3


async def test_cancellation_before_during_discovery_and_between_sources(
    local_research_server: tuple[str, LocalServerState],
) -> None:
    """Scenario 16 (cooperative): cancel before discovery, during discovery, and between sources."""
    base_url, _ = local_research_server
    cfg = _test_config(headless=True)

    # 1. Cancel before discovery
    pre_cancel = asyncio.Event()
    pre_cancel.set()
    with respx.mock(assert_all_mocked=False, assert_all_called=False) as router:
        route = router.post(TAVILY_URL).mock(return_value=httpx.Response(200, json={"results": []}))
        res_pre = await run_research("query", cancel_event=pre_cancel, config=cfg)
        assert not route.called
    assert res_pre.completion_status == "cancelled"

    # 2. Cancel during discovery
    mid_discovery_cancel = asyncio.Event()

    async def slow_tavily(_request: httpx.Request) -> httpx.Response:
        mid_discovery_cancel.set()
        await asyncio.sleep(0.2)
        return httpx.Response(200, json={"results": []})

    with respx.mock(assert_all_mocked=False, assert_all_called=False) as router:
        router.post(TAVILY_URL).mock(side_effect=slow_tavily)
        res_disc = await run_research("query", cancel_event=mid_discovery_cancel, config=cfg)
    assert res_disc.completion_status == "cancelled"

    # 3. Cancel between sources -> partial results preserved
    between_cancel = asyncio.Event()

    def on_event(event: ResearchProgressEvent) -> None:
        if event.event_type == "source_completed" and event.source_id == "src-1":
            between_cancel.set()

    tavily_results = [
        {"url": f"{base_url}/article-1", "title": "Article 1", "score": 0.9},
        {"url": f"{base_url}/article-2", "title": "Article 2", "score": 0.8},
    ]
    with _mock_tavily_results(tavily_results):
        res_between = await run_research(
            "quantum error correction",
            progress_callback=on_event,
            cancel_event=between_cancel,
            config=cfg,
        )

    assert res_between.completion_status == "cancelled"
    assert len(res_between.sources_processed) == 1
    assert res_between.sources_processed[0].id == "src-1"
    assert res_between.sources_processed[0].status == "completed"


def _install_cleanup_spy(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Spy on BrowserContext.close, Browser.close, and Playwright.stop."""
    cleanup_calls = {"context": 0, "browser": 0, "playwright": 0}
    orig_ctx_close = BrowserContext.close
    orig_browser_close = Browser.close
    orig_async_pw = async_playwright

    async def spy_ctx_close(self: BrowserContext, *args: Any, **kwargs: Any) -> None:
        cleanup_calls["context"] += 1
        await orig_ctx_close(self, *args, **kwargs)

    async def spy_browser_close(self: Browser, *args: Any, **kwargs: Any) -> None:
        cleanup_calls["browser"] += 1
        await orig_browser_close(self, *args, **kwargs)

    def spy_async_playwright() -> Any:
        cm = orig_async_pw()
        orig_start = cm.start

        async def wrapped_start() -> Any:
            pw = await orig_start()
            orig_stop = pw.stop

            async def spy_stop() -> None:
                cleanup_calls["playwright"] += 1
                await orig_stop()

            pw.stop = spy_stop
            return pw

        cm.start = wrapped_start
        return cm

    monkeypatch.setattr(BrowserContext, "close", spy_ctx_close)
    monkeypatch.setattr(Browser, "close", spy_browser_close)
    monkeypatch.setattr(browser_mod, "async_playwright", spy_async_playwright)
    return cleanup_calls


async def test_cancellation_during_source_and_asyncio_cancelled_error_cleanup(
    local_research_server: tuple[str, LocalServerState],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scenarios 16 & 17: cancel during source fetch, and asyncio.CancelledError cleans up & re-raises."""
    base_url, _ = local_research_server
    cfg = _test_config(headless=True, page_timeout_s=5.0)
    cleanup_calls = _install_cleanup_spy(monkeypatch)

    # Cancel cooperatively during slow fetch
    during_cancel = asyncio.Event()
    fetching_slow = asyncio.Event()

    def on_event(event: ResearchProgressEvent) -> None:
        if event.event_type == "source_processing" and event.source_id == "src-2":
            fetching_slow.set()

    async def trigger_cancel() -> None:
        await fetching_slow.wait()
        await asyncio.sleep(0.1)
        during_cancel.set()

    tavily_results = [
        {"url": f"{base_url}/article-1", "title": "Fast", "score": 0.9},
        {"url": f"{base_url}/slow", "title": "Slow", "score": 0.8},
    ]
    with _mock_tavily_results(tavily_results):
        canceller = asyncio.create_task(trigger_cancel())
        res = await run_research(
            "quantum error correction",
            progress_callback=on_event,
            cancel_event=during_cancel,
            config=cfg,
        )
        await canceller

    assert res.completion_status == "cancelled"
    assert len(res.sources_processed) == 1
    assert cleanup_calls == {"context": 1, "browser": 1, "playwright": 1}

    # Hard task.cancel() -> asyncio.CancelledError cleans up and re-raises
    slow_started = asyncio.Event()

    def on_slow_start(event: ResearchProgressEvent) -> None:
        if event.event_type == "source_processing":
            slow_started.set()

    with _mock_tavily_results(
        [{"url": f"{base_url}/slow", "title": "Slow", "score": 0.9}]
    ):
        task = asyncio.create_task(
            run_research("quantum", progress_callback=on_slow_start, config=cfg)
        )
        await slow_started.wait()
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert cleanup_calls == {"context": 2, "browser": 2, "playwright": 2}


async def test_browser_cleanup_on_success_and_launch_failure(
    local_research_server: tuple[str, LocalServerState],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scenario 17: Context/browser/playwright cleaned up on both success and launch failure."""
    base_url, _ = local_research_server
    cfg = _test_config(headless=True)
    cleanup_calls = _install_cleanup_spy(monkeypatch)

    with _mock_tavily_results(
        [{"url": f"{base_url}/article-1", "title": "Article 1", "score": 0.9}]
    ):
        res = await run_research("quantum error correction", config=cfg)

    assert res.completion_status == "completed"
    assert cleanup_calls == {"context": 1, "browser": 1, "playwright": 1}

    async def failing_new_context(self: Browser, *args: Any, **kwargs: Any) -> BrowserContext:
        raise RuntimeError("simulated context creation failure")

    monkeypatch.setattr(Browser, "new_context", failing_new_context)

    with pytest.raises(ResearchEngineStageError) as exc_info:
        async with ResearchBrowserSession(cfg):
            pass

    assert exc_info.value.code == "BROWSER_LAUNCH_FAILED"
    assert cleanup_calls == {"context": 1, "browser": 2, "playwright": 2}


async def test_evidence_and_citation_integrity_across_six_sources(
    local_research_server: tuple[str, LocalServerState],
) -> None:
    """Scenario 18: Stable src-1..src-6, matching IDs, exact URLs, verbatim substrings, ranked order."""
    base_url, _ = local_research_server
    cfg = _test_config(headless=True)

    tavily_results = [
        {"url": f"{base_url}/ranked-order?v=1", "title": "Ranked Order", "score": 0.99},
        {"url": f"{base_url}/article-1?v=2", "title": "Article One", "score": 0.95},
        {"url": f"{base_url}/article-2?v=3", "title": "Article Two", "score": 0.90},
        {"url": f"{base_url}/article-1?v=4", "title": "Article Four", "score": 0.85},
        {"url": f"{base_url}/article-2?v=5", "title": "Article Five", "score": 0.80},
        {"url": f"{base_url}/article-1?v=6", "title": "Article Six", "score": 0.75},
    ]

    with _mock_tavily_results(tavily_results):
        result = await run_research(
            "quantum error correction stabilizer syndrome",
            max_sources=6,
            config=cfg,
        )

    assert result.completion_status == "completed"
    discovered_ids = [s.id for s in result.sources_discovered]
    assert discovered_ids == [f"src-{i}" for i in range(1, 7)]
    assert [s.id for s in result.sources_processed] == discovered_ids

    discovered_by_id = {s.id: s for s in result.sources_discovered}
    processed_by_id = {s.id: s for s in result.sources_processed}

    for src_id, proc in processed_by_id.items():
        disc = discovered_by_id[src_id]
        assert proc.url == disc.url
        assert proc.snippet is not None
        assert proc.snippet in proc.extracted_text

    # Strongest passage appears at the start of extracted_text for src-1 (/ranked-order)
    assert processed_by_id["src-1"].extracted_text.startswith(
        "Quantum error correction protocols use stabilizer measurements"
    )

    assert len(result.evidence_references) >= 6
    for ev in result.evidence_references:
        assert ev.source_id in processed_by_id
        assert ev.excerpt in processed_by_id[ev.source_id].extracted_text

    assert len(result.citation_metadata) == 6
    for cit in result.citation_metadata:
        assert cit.source_id in processed_by_id
        assert cit.url == discovered_by_id[cit.source_id].url
        assert cit.quote is not None
        assert cit.quote in processed_by_id[cit.source_id].extracted_text


async def test_error_redaction_in_results_and_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Scenario 19: No tvly-* key, Bearer token, or raw headers leak into errors or logs."""
    secret_key = "tvly-leak-check-987654321"
    cfg = _test_config(api_key=secret_key, headless=True)

    with caplog.at_level(logging.DEBUG):
        with respx.mock:
            respx.post(TAVILY_URL).mock(
                side_effect=httpx.ConnectError(
                    f"Connection failed with Authorization: Bearer {secret_key}"
                )
            )
            result = await run_research("redaction test", config=cfg)

    assert result.completion_status == "failed"
    assert len(result.processing_errors) == 1
    err_msg = result.processing_errors[0].message
    assert "DISCOVERY_NETWORK" in err_msg
    assert secret_key not in err_msg
    assert "Bearer" not in err_msg
    assert secret_key not in caplog.text
    assert f"Bearer {secret_key}" not in caplog.text


async def test_hemant_adapter_end_to_end_compatibility(
    local_research_server: tuple[str, LocalServerState],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scenario 20: HemantResearchEngineAdapter('research:run_research') end-to-end invocation."""
    base_url, _ = local_research_server
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-adapter-key-123")
    monkeypatch.setenv("DICE_RESEARCH_HEADLESS", "true")
    monkeypatch.setenv("DICE_RESEARCH_INTER_SOURCE_DELAY_MS", "0")

    orig_cfg_cls = ResearchConfig
    monkeypatch.setattr(
        engine_mod,
        "ResearchConfig",
        lambda **kwargs: orig_cfg_cls(allow_private_urls=True, **kwargs),
    )

    events: list[ResearchProgressEvent] = []
    adapter = HemantResearchEngineAdapter("research:run_research")

    tavily_results = [
        {"url": f"{base_url}/article-1", "title": "Surface Codes", "score": 0.95},
        {"url": f"{base_url}/article-2", "title": "Neutral Atoms", "score": 0.85},
    ]

    with _mock_tavily_results(tavily_results):
        result = await adapter.run(
            "quantum error correction",
            request_id="req-adapter-1",
            max_sources=2,
            progress_callback=events.append,
        )

    assert result.completion_status == "completed"
    assert len(result.sources_discovered) == 2
    assert len(result.sources_processed) == 2
    assert len(result.evidence_references) >= 2
    assert len(result.citation_metadata) == 2
    assert events[0].event_type == "discovery_started"
    assert events[-1].event_type == "discovery_completed"
