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
from research.models import FetchedPage
from research.security import validate_url

_ALLOWED_HTML_TYPES = frozenset({"text/html", "application/xhtml+xml"})


class ResearchBrowserSession:
    """Async context manager managing a single isolated Chromium browser context."""

    def __init__(self, config: ResearchConfig) -> None:
        self._config = config
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None
        self._page_lock = asyncio.Lock()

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
        """Tear down context, browser, and Playwright cleanly."""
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
