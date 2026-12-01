"""Tests for human-in-the-loop single-page browser review and selection capture."""

from __future__ import annotations

from typing import Any

import pytest
from playwright.async_api import Browser, BrowserContext, Page, async_playwright

from research import browser as browser_mod
from research.browser import ResearchBrowserSession
from research.config import ResearchConfig
from research.errors import ResearchEngineStageError
from research.tests.conftest import LocalServerState


def _test_config(
    *,
    headless: bool = True,
    page_timeout_s: float = 10.0,
    allow_private_urls: bool = True,
) -> ResearchConfig:
    return ResearchConfig(
        _env_file=None,
        headless=headless,
        page_timeout_s=page_timeout_s,
        allow_private_urls=allow_private_urls,
    )


async def _select_paragraph_substring(
    page: Page,
    paragraph_index: int,
    start_offset: int,
    end_offset: int,
) -> str:
    """Select a substring inside the given article paragraph and return its exact text."""
    return await page.evaluate(
        """([idx, start, end]) => {
            const paras = document.querySelectorAll("article p");
            const p = paras[idx];
            if (!p || !p.firstChild) {
                throw new Error("Paragraph text node not found");
            }
            const textNode = p.firstChild;
            const range = document.createRange();
            range.setStart(textNode, start);
            range.setEnd(textNode, end);
            const sel = window.getSelection();
            sel.removeAllRanges();
            sel.addRange(range);
            return sel.toString();
        }""",
        [paragraph_index, start_offset, end_offset],
    )


async def test_open_source_keeps_single_active_page_open_and_reuses_it(
    local_research_server: tuple[str, LocalServerState],
) -> None:
    """open_source opens a single active Page, keeps it open, and reuses it across sources."""
    base_url, _ = local_research_server
    cfg = _test_config(headless=True)

    async with ResearchBrowserSession(cfg) as session:
        first = await session.open_source(f"{base_url}/article-1")
        assert first.requested_url == f"{base_url}/article-1"
        assert first.final_url == f"{base_url}/article-1"
        assert first.title == "Quantum Error Correction Advances"
        assert first.status_code == 200

        first_page = session.active_page
        assert first_page is not None
        assert not first_page.is_closed()
        assert session._context is not None
        assert len(session._context.pages) == 1

        second = await session.open_source(f"{base_url}/article-2")
        assert second.requested_url == f"{base_url}/article-2"
        assert second.final_url == f"{base_url}/article-2"
        assert second.title == "Neutral Atom Quantum Processors"
        assert second.status_code == 200

        assert session.active_page is first_page
        assert not first_page.is_closed()
        assert len(session._context.pages) == 1


async def test_open_source_ssrf_and_redirect_checks(
    local_research_server: tuple[str, LocalServerState],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """open_source enforces SSRF/HTTP-only checks before navigation and post-redirect."""
    base_url, _ = local_research_server

    # Pre-navigation SSRF & scheme rejection
    strict_cfg = _test_config(headless=True, allow_private_urls=False)
    async with ResearchBrowserSession(strict_cfg) as session:
        with pytest.raises(ResearchEngineStageError) as exc_priv:
            await session.open_source(f"{base_url}/article-1")
        assert exc_priv.value.code == "URL_REJECTED"

        with pytest.raises(ResearchEngineStageError) as exc_scheme:
            await session.open_source("file:///etc/passwd")
        assert exc_scheme.value.code == "URL_REJECTED"

    # Legitimate redirect updates final_url while preserving requested_url
    cfg = _test_config(headless=True, allow_private_urls=True)
    async with ResearchBrowserSession(cfg) as session:
        opened = await session.open_source(f"{base_url}/redirect-to-article")
        assert opened.requested_url == f"{base_url}/redirect-to-article"
        assert opened.final_url == f"{base_url}/article-1"
        assert opened.status_code == 200

    # Post-redirect SSRF rejection closes the page and raises URL_REJECTED
    orig_validate = browser_mod.validate_url

    def reject_article_1(url: str, *, allow_private: bool = False) -> tuple[bool, str | None]:
        if url.endswith("/article-1"):
            return False, "Simulated post-redirect SSRF block"
        return orig_validate(url, allow_private=allow_private)

    monkeypatch.setattr(browser_mod, "validate_url", reject_article_1)
    async with ResearchBrowserSession(cfg) as session:
        with pytest.raises(ResearchEngineStageError) as exc_redir:
            await session.open_source(f"{base_url}/redirect-to-article")
        assert exc_redir.value.code == "URL_REJECTED"
        assert session.active_page is None


async def test_capture_selection_rejects_empty_and_no_active_page(
    local_research_server: tuple[str, LocalServerState],
) -> None:
    """capture_selection rejects missing active page, empty selection, and whitespace-only selection."""
    base_url, _ = local_research_server
    cfg = _test_config(headless=True)

    async with ResearchBrowserSession(cfg) as session:
        with pytest.raises(ResearchEngineStageError) as exc_no_page:
            await session.capture_selection()
        assert exc_no_page.value.code == "NO_ACTIVE_PAGE"

        await session.open_source(f"{base_url}/article-1")
        assert session.active_page is not None

        # Empty selection
        with pytest.raises(ResearchEngineStageError) as exc_empty:
            await session.capture_selection()
        assert exc_empty.value.code == "EMPTY_SELECTION"

        # Whitespace-only selection via a temporary whitespace text node
        await session.active_page.evaluate(
            """() => {
                const span = document.createElement("span");
                span.textContent = "   \\n\\t  ";
                document.body.appendChild(span);
                const range = document.createRange();
                range.selectNodeContents(span);
                const sel = window.getSelection();
                sel.removeAllRanges();
                sel.addRange(range);
            }"""
        )
        with pytest.raises(ResearchEngineStageError) as exc_ws:
            await session.capture_selection()
        assert exc_ws.value.code == "EMPTY_SELECTION"


async def test_capture_selection_verbatim_multiple_highlights_and_visual_mark(
    local_research_server: tuple[str, LocalServerState],
) -> None:
    """capture_selection returns exact verbatim text, supports multiple highlights, and marks visually."""
    base_url, _ = local_research_server
    cfg = _test_config(headless=True)

    async with ResearchBrowserSession(cfg) as session:
        await session.open_source(f"{base_url}/article-1")
        page = session.active_page
        assert page is not None

        expected_first = await _select_paragraph_substring(page, 0, 0, 42)
        cap1 = await session.capture_selection()
        assert cap1.passage == expected_first
        assert cap1.start_offset == 0
        assert cap1.end_offset == 42
        assert cap1.heading_path == ["Surface Codes and Logical Qubits"]
        assert cap1.highlight_method in ("css-highlights", "mark")

        expected_second = await _select_paragraph_substring(page, 1, 10, 55)
        cap2 = await session.capture_selection()
        assert cap2.passage == expected_second
        assert cap2.passage != cap1.passage
        assert cap2.heading_path == ["Surface Codes and Logical Qubits"]
        assert cap2.highlight_method in ("css-highlights", "mark")

        if cap2.highlight_method == "css-highlights":
            hl_size = await page.evaluate(
                "() => CSS.highlights.get('dice-research-highlight')?.size ?? 0"
            )
            assert hl_size == 2
        else:
            mark_count = await page.evaluate(
                "() => document.querySelectorAll('mark[data-dice-highlight=\"true\"]').length"
            )
            assert mark_count == 2

        # Page remains responsive and intact
        assert await page.evaluate("() => 1 + 1") == 2


async def test_capture_selection_mark_fallback_when_css_highlights_unavailable(
    local_research_server: tuple[str, LocalServerState],
) -> None:
    """Falls back to non-invasive <mark data-dice-highlight='true'> when CSS.highlights is absent."""
    base_url, _ = local_research_server
    cfg = _test_config(headless=True)

    async with ResearchBrowserSession(cfg) as session:
        await session.open_source(f"{base_url}/article-1")
        page = session.active_page
        assert page is not None

        await page.evaluate("() => { window.Highlight = undefined; }")
        expected = await _select_paragraph_substring(page, 0, 6, 32)
        captured = await session.capture_selection()

        assert captured.passage == expected
        assert captured.highlight_method == "mark"
        mark_texts = await page.evaluate(
            """() => Array.from(
                document.querySelectorAll('mark[data-dice-highlight="true"]')
            ).map(el => el.textContent)"""
        )
        assert mark_texts == [expected]


async def test_close_tears_down_active_page_context_browser_and_playwright(
    local_research_server: tuple[str, LocalServerState],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """close() tears down active page, context, browser, and Playwright cleanly."""
    base_url, _ = local_research_server
    cfg = _test_config(headless=True)

    closed = {"page": 0, "context": 0, "browser": 0, "playwright": 0}
    orig_page_close = Page.close
    orig_ctx_close = BrowserContext.close
    orig_browser_close = Browser.close
    orig_async_pw = async_playwright

    async def spy_page_close(self: Page, *args: Any, **kwargs: Any) -> None:
        closed["page"] += 1
        await orig_page_close(self, *args, **kwargs)

    async def spy_ctx_close(self: BrowserContext, *args: Any, **kwargs: Any) -> None:
        closed["context"] += 1
        await orig_ctx_close(self, *args, **kwargs)

    async def spy_browser_close(self: Browser, *args: Any, **kwargs: Any) -> None:
        closed["browser"] += 1
        await orig_browser_close(self, *args, **kwargs)

    def spy_async_pw() -> Any:
        cm = orig_async_pw()
        orig_start = cm.start

        async def wrapped_start() -> Any:
            pw = await orig_start()
            orig_stop = pw.stop

            async def spy_stop() -> None:
                closed["playwright"] += 1
                await orig_stop()

            pw.stop = spy_stop
            return pw

        cm.start = wrapped_start
        return cm

    monkeypatch.setattr(Page, "close", spy_page_close)
    monkeypatch.setattr(BrowserContext, "close", spy_ctx_close)
    monkeypatch.setattr(Browser, "close", spy_browser_close)
    monkeypatch.setattr(browser_mod, "async_playwright", spy_async_pw)

    session = ResearchBrowserSession(cfg)
    await session.__aenter__()
    await session.open_source(f"{base_url}/article-1")
    assert session.active_page is not None

    await session.close()
    assert session.active_page is None
    assert session._context is None
    assert session._browser is None
    assert session._playwright is None
    assert closed == {"page": 1, "context": 1, "browser": 1, "playwright": 1}
