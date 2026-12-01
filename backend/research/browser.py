"""Isolated Playwright Chromium session for sequential source fetching."""

from __future__ import annotations

import asyncio
from types import TracebackType
from typing import Any

from playwright.async_api import (
    Browser,
    BrowserContext,
    Error as PlaywrightError,
    Page,
    Playwright,
    Route,
    TimeoutError as PlaywrightTimeoutError,
    async_playwright,
)

from research.config import ResearchConfig
from research.errors import ResearchEngineStageError
from research.models import CapturedSelection, FetchedPage, OpenedPage
from research.security import validate_url

_ALLOWED_HTML_TYPES = frozenset({"text/html", "application/xhtml+xml"})

_CAPTURE_SELECTION_JS = """() => {
    const sel = window.getSelection();
    const passage = sel ? sel.toString() : "";
    if (!passage || !passage.trim()) {
        return { empty: true };
    }

    let startOffset = null;
    let endOffset = null;
    let headingPath = [];
    let highlightMethod = null;

    if (sel && sel.rangeCount > 0) {
        const range = sel.getRangeAt(0);
        startOffset = range.startOffset;
        endOffset = range.endOffset;

        try {
            const startEl = range.startContainer.nodeType === Node.ELEMENT_NODE
                ? range.startContainer
                : range.startContainer.parentElement;
            if (startEl) {
                const headings = Array.from(document.querySelectorAll("h1, h2, h3, h4, h5, h6"));
                const stack = [];
                for (const h of headings) {
                    const pos = h.compareDocumentPosition(startEl);
                    const isBeforeOrContains =
                        (pos & Node.DOCUMENT_POSITION_FOLLOWING) !== 0 || h.contains(startEl);
                    if (!isBeforeOrContains) {
                        break;
                    }
                    const level = parseInt(h.tagName.slice(1), 10);
                    const text = (h.textContent || "").trim();
                    if (!text) {
                        continue;
                    }
                    while (stack.length > 0 && stack[stack.length - 1].level >= level) {
                        stack.pop();
                    }
                    stack.push({ level, text });
                }
                headingPath = stack.map((item) => item.text);
            }
        } catch (_) {
            headingPath = [];
        }

        try {
            if (typeof CSS !== "undefined" && CSS.highlights && typeof Highlight !== "undefined") {
                const styleId = "dice-research-highlight-style";
                if (!document.getElementById(styleId)) {
                    const style = document.createElement("style");
                    style.id = styleId;
                    style.setAttribute("data-dice-highlight", "true");
                    style.textContent = "::highlight(dice-research-highlight) { background-color: rgba(250, 204, 21, 0.45); color: inherit; }";
                    (document.head || document.documentElement).appendChild(style);
                }
                let hl = CSS.highlights.get("dice-research-highlight");
                if (!hl) {
                    hl = new Highlight();
                    CSS.highlights.set("dice-research-highlight", hl);
                }
                hl.add(range.cloneRange());
                highlightMethod = "css-highlights";
            }
        } catch (_) {
            highlightMethod = null;
        }

        if (!highlightMethod) {
            try {
                if (
                    range.startContainer === range.endContainer &&
                    range.startContainer.nodeType === Node.TEXT_NODE &&
                    !range.collapsed
                ) {
                    const mark = document.createElement("mark");
                    mark.setAttribute("data-dice-highlight", "true");
                    mark.style.backgroundColor = "rgba(250, 204, 21, 0.45)";
                    mark.style.color = "inherit";
                    mark.style.borderRadius = "2px";
                    range.surroundContents(mark);
                    highlightMethod = "mark";
                }
            } catch (_) {
                highlightMethod = null;
            }
        }
    }

    return {
        empty: false,
        passage,
        startOffset,
        endOffset,
        headingPath: headingPath.length > 0 ? headingPath : null,
        highlightMethod,
    };
}"""


class ResearchBrowserSession:
    """Async context manager managing a single isolated Chromium browser context."""

    def __init__(self, config: ResearchConfig) -> None:
        self._config = config
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None
        self._active_page: Page | None = None
        self._page_lock = asyncio.Lock()

    @property
    def active_page(self) -> Page | None:
        """Return the single active review page if open."""
        if self._active_page is not None and self._active_page.is_closed():
            return None
        return self._active_page

    async def __aenter__(self) -> ResearchBrowserSession:
        try:
            self._playwright = await async_playwright().start()
            self._browser = await self._playwright.chromium.launch(
                headless=self._config.headless
            )
            self._context = await self._browser.new_context(
                ignore_https_errors=False,
                accept_downloads=False,
            )
            await self._context.route("**/*", self._handle_route)
            return self
        except Exception as exc:
            await self.close()
            raise ResearchEngineStageError("BROWSER_LAUNCH_FAILED") from exc

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()

    async def close(self) -> None:
        """Tear down active page, context, browser, and Playwright cleanly."""
        try:
            if self._active_page is not None:
                try:
                    if not self._active_page.is_closed():
                        await self._active_page.close()
                except Exception:
                    pass
                self._active_page = None
        finally:
            try:
                if self._context is not None:
                    try:
                        await self._context.close()
                    except Exception:
                        pass
                    self._context = None
            finally:
                try:
                    if self._browser is not None:
                        try:
                            await self._browser.close()
                        except Exception:
                            pass
                        self._browser = None
                finally:
                    if self._playwright is not None:
                        try:
                            await self._playwright.stop()
                        except Exception:
                            pass
                        self._playwright = None

    async def _handle_route(self, route: Route, request: Any) -> None:
        req_url = getattr(request, "url", "")
        if req_url == "about:blank":
            await route.continue_()
            return

        allowed, _ = validate_url(
            req_url, allow_private=self._config.allow_private_urls
        )
        if not allowed:
            await route.abort()
            return

        await route.continue_()

    async def open_source(
        self,
        url: str,
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> OpenedPage:
        """Open or navigate the single active Page to url and keep it open for user review."""
        if cancel_event is not None and cancel_event.is_set():
            raise ResearchEngineStageError("CANCELLED")

        if self._context is None:
            raise ResearchEngineStageError("BROWSER_CRASHED")

        is_valid, _ = validate_url(url, allow_private=self._config.allow_private_urls)
        if not is_valid:
            raise ResearchEngineStageError("URL_REJECTED")

        timeout_ms = max(1000, int(self._config.page_timeout_s * 1000))

        async with self._page_lock:
            try:
                if cancel_event is not None and cancel_event.is_set():
                    raise ResearchEngineStageError("CANCELLED")

                if self._active_page is None or self._active_page.is_closed():
                    self._active_page = await self._context.new_page()

                page = self._active_page
                page.set_default_timeout(timeout_ms)
                page.set_default_navigation_timeout(timeout_ms)

                response = await page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=timeout_ms,
                )

                if cancel_event is not None and cancel_event.is_set():
                    raise ResearchEngineStageError("CANCELLED")

                final_url = page.url or (response.url if response is not None else url)
                post_valid, _ = validate_url(
                    final_url, allow_private=self._config.allow_private_urls
                )
                if not post_valid:
                    try:
                        await page.close()
                    except Exception:
                        pass
                    self._active_page = None
                    raise ResearchEngineStageError("URL_REJECTED")

                status_code = response.status if response is not None else None
                title = await page.title()
                try:
                    await page.bring_to_front()
                except Exception:
                    pass

                return OpenedPage(
                    requested_url=url,
                    final_url=final_url,
                    title=title or None,
                    status_code=status_code,
                )
            except ResearchEngineStageError:
                raise
            except PlaywrightTimeoutError as exc:
                raise ResearchEngineStageError("NAV_TIMEOUT") from exc
            except PlaywrightError as exc:
                msg = str(exc).lower()
                if "target closed" in msg or "browser has been closed" in msg or "crash" in msg:
                    raise ResearchEngineStageError("BROWSER_CRASHED") from exc
                raise ResearchEngineStageError("NAV_FAILED") from exc

    async def capture_selection(self) -> CapturedSelection:
        """Read the user's browser selection, reject empty selections, and visually highlight it."""
        if self._context is None:
            raise ResearchEngineStageError("BROWSER_CRASHED")

        async with self._page_lock:
            page = self._active_page
            if page is None or page.is_closed():
                raise ResearchEngineStageError("NO_ACTIVE_PAGE")

            try:
                result = await page.evaluate(_CAPTURE_SELECTION_JS)
            except PlaywrightError as exc:
                msg = str(exc).lower()
                if "target closed" in msg or "browser has been closed" in msg or "crash" in msg:
                    raise ResearchEngineStageError("BROWSER_CRASHED") from exc
                raise ResearchEngineStageError("NAV_FAILED") from exc

        if not isinstance(result, dict) or result.get("empty"):
            raise ResearchEngineStageError("EMPTY_SELECTION")

        passage = result.get("passage")
        if not isinstance(passage, str) or not passage.strip():
            raise ResearchEngineStageError("EMPTY_SELECTION")

        return CapturedSelection(
            passage=passage,
            start_offset=result.get("startOffset"),
            end_offset=result.get("endOffset"),
            heading_path=result.get("headingPath"),
            highlight_method=result.get("highlightMethod"),
        )

    async def fetch_page(
        self,
        url: str,
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> FetchedPage:
        """Navigate to url in a single page, validate redirects and content-type, and return HTML."""
        if cancel_event is not None and cancel_event.is_set():
            raise ResearchEngineStageError("CANCELLED")

        if self._context is None:
            raise ResearchEngineStageError("BROWSER_CRASHED")

        is_valid, _ = validate_url(url, allow_private=self._config.allow_private_urls)
        if not is_valid:
            raise ResearchEngineStageError("URL_REJECTED")

        timeout_ms = max(1000, int(self._config.page_timeout_s * 1000))

        async with self._page_lock:
            page: Page | None = None
            try:
                if cancel_event is not None and cancel_event.is_set():
                    raise ResearchEngineStageError("CANCELLED")

                page = await self._context.new_page()
                page.set_default_timeout(timeout_ms)
                page.set_default_navigation_timeout(timeout_ms)

                response = await page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=timeout_ms,
                )

                if cancel_event is not None and cancel_event.is_set():
                    raise ResearchEngineStageError("CANCELLED")

                final_url = page.url or (response.url if response is not None else url)
                post_valid, _ = validate_url(
                    final_url, allow_private=self._config.allow_private_urls
                )
                if not post_valid:
                    raise ResearchEngineStageError("URL_REJECTED")

                content_type: str | None = None
                status_code: int | None = None
                if response is not None:
                    status_code = response.status
                    headers = response.headers or {}
                    raw_ct = headers.get("content-type", "")
                    if raw_ct:
                        content_type = raw_ct.split(";", 1)[0].strip().lower()
                        if content_type not in _ALLOWED_HTML_TYPES:
                            raise ResearchEngineStageError("NON_HTML")

                html = await page.content()
                title = await page.title()

                return FetchedPage(
                    requested_url=url,
                    final_url=final_url,
                    status_code=status_code,
                    content_type=content_type,
                    html=html,
                    title=title or None,
                )
            except ResearchEngineStageError:
                raise
            except PlaywrightTimeoutError as exc:
                raise ResearchEngineStageError("NAV_TIMEOUT") from exc
            except PlaywrightError as exc:
                msg = str(exc).lower()
                if "target closed" in msg or "browser has been closed" in msg or "crash" in msg:
                    raise ResearchEngineStageError("BROWSER_CRASHED") from exc
                raise ResearchEngineStageError("NAV_FAILED") from exc
            finally:
                if page is not None:
                    try:
                        await page.close()
                    except Exception:
                        pass
