"""Isolated Playwright Chromium session for sequential source fetching."""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from types import TracebackType
from typing import Any

from playwright.async_api import (
    Browser,
    BrowserContext,
    CDPSession,
    Error as PlaywrightError,
    Page,
    Playwright,
    Request,
    Response,
    Route,
    TimeoutError as PlaywrightTimeoutError,
    WebSocketRoute,
    async_playwright,
)

from research.config import ResearchConfig
from research.errors import ErrorCode, ResearchEngineStageError
from research.models import CapturedSelection, FetchedPage, OpenedPage
from research.proxy import PinningProxy
from research.security import check_url_syntax, validate_url

_ALLOWED_HTML_TYPES = frozenset({"text/html", "application/xhtml+xml"})

_CHROMIUM_ARGS = (
    # Chromium resolves nothing itself; only the proxy address is usable directly.
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
    # QUIC and non-proxied WebRTC would send UDP around the proxy.
    "--disable-quic",
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--webrtc-ip-handling-policy=disable_non_proxied_udp",
)
# Extra time beyond the Playwright navigation timeout for the surrounding steps.
_BUDGET_GRACE_S = 1.0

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


def _stage_error_for(exc: PlaywrightError) -> ResearchEngineStageError:
    """Map a Playwright failure to a fixed code without keeping its message."""
    msg = str(exc).lower()
    if "target closed" in msg or "browser has been closed" in msg or "crash" in msg:
        return ResearchEngineStageError("BROWSER_CRASHED")
    return ResearchEngineStageError("NAV_FAILED")


class _PageGuard:
    """Per-page redirect ceiling and document size budget, enforced over CDP.

    Playwright does not route redirect hops, so they are counted at the response
    stage and the hop beyond the ceiling is failed before Chromium follows it.
    """

    def __init__(self, page: Page, config: ResearchConfig) -> None:
        self._page = page
        self._config = config
        self._cdp: CDPSession | None = None
        self._main_frame: str | None = None
        self._redirects: dict[str, int] = {}
        self._document_bytes: dict[str, int] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self.navigating = False
        self.violation: ErrorCode | None = None

    async def attach(self, context: BrowserContext) -> None:
        cdp = self._cdp = await context.new_cdp_session(self._page)
        tree = await cdp.send("Page.getFrameTree")
        self._main_frame = tree["frameTree"]["frame"]["id"]
        cdp.on("Fetch.requestPaused", self._on_response)
        cdp.on("Network.requestWillBeSent", self._on_request)
        cdp.on("Network.dataReceived", self._on_data)
        await cdp.send(
            "Fetch.enable",
            {
                "patterns": [
                    {
                        "urlPattern": "*",
                        "resourceType": "Document",
                        "requestStage": "Response",
                    }
                ]
            },
        )
        await cdp.send("Network.enable")

    def _spawn(self, coro: Coroutine[Any, Any, Any]) -> None:
        async def quietly() -> None:
            try:
                await coro
            except PlaywrightError:
                pass  # the page or request is already gone

        task = asyncio.create_task(quietly())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _on_response(self, event: dict[str, Any]) -> None:
        assert self._cdp is not None
        reply = {"requestId": event["requestId"]}
        if 300 <= event.get("responseStatusCode", 0) < 400:
            key = event.get("networkId", event["requestId"])
            self._redirects[key] = self._redirects.get(key, 0) + 1
            if self._redirects[key] > self._config.max_redirects:
                if event.get("frameId") == self._main_frame:
                    self.violation = "URL_REJECTED"
                reply["errorReason"] = "BlockedByClient"
                self._spawn(self._cdp.send("Fetch.failRequest", reply))
                return
        self._spawn(self._cdp.send("Fetch.continueRequest", reply))

    def _on_request(self, event: dict[str, Any]) -> None:
        if event.get("type") == "Document" and event.get("frameId") == self._main_frame:
            self._document_bytes.setdefault(event["requestId"], 0)

    def _on_data(self, event: dict[str, Any]) -> None:
        request_id = event["requestId"]
        before = self._document_bytes.get(request_id)
        if before is None:
            return
        limit = self._config.max_response_bytes
        self._document_bytes[request_id] = before + event["dataLength"]
        if before <= limit < before + event["dataLength"]:
            self.over_budget()

    def over_budget(self) -> None:
        """Stop a navigation that exceeded a size budget."""
        if self.navigating:
            self.violation = "NAV_FAILED"
            self._spawn(self._page.close())
        elif self._cdp is not None:
            # A navigation the user started: stop it but keep their page.
            self._spawn(self._cdp.send("Page.stopLoading"))


class ResearchBrowserSession:
    """Async context manager managing a single isolated Chromium browser context."""

    def __init__(self, config: ResearchConfig) -> None:
        self._config = config
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None
        self._active_page: Page | None = None
        self._page_lock = asyncio.Lock()
        self._proxy: PinningProxy | None = None
        self._guards: dict[Page, _PageGuard] = {}
        self._popup_tasks: set[asyncio.Task[None]] = set()

    @property
    def active_page(self) -> Page | None:
        """Return the single active review page if open."""
        if self._active_page is not None and self._active_page.is_closed():
            return None
        return self._active_page

    async def __aenter__(self) -> ResearchBrowserSession:
        try:
            self._proxy = PinningProxy(
                max_bytes=self._config.max_page_bytes,
                allow_private=self._config.allow_private_urls,
                on_budget_exceeded=self._on_budget_exceeded,
            )
            await self._proxy.start()
            self._playwright = await async_playwright().start()
            self._browser = await self._playwright.chromium.launch(
                headless=self._config.headless,
                # "<-loopback>" removes Chromium's implicit proxy bypass for local addresses.
                proxy={"server": self._proxy.url, "bypass": "<-loopback>"},
                args=list(_CHROMIUM_ARGS),
            )
            self._context = await self._browser.new_context(
                ignore_https_errors=False,
                accept_downloads=False,
                service_workers="block",
            )
            await self._context.route_web_socket("**/*", self._block_web_socket)
            await self._context.route("**/*", self._handle_route)
            return self
        except Exception:
            await self.close()
            raise ResearchEngineStageError("BROWSER_LAUNCH_FAILED") from None

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()

    async def close(self) -> None:
        """Tear down active page, context, browser, proxy, and Playwright cleanly."""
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
                    self._guards.clear()
                    try:
                        if self._proxy is not None:
                            try:
                                await self._proxy.close()
                            except Exception:
                                pass
                            self._proxy = None
                    finally:
                        if self._playwright is not None:
                            try:
                                await self._playwright.stop()
                            except Exception:
                                pass
                            self._playwright = None

    async def _handle_route(self, route: Route, request: Any) -> None:
        # Early scheme and literal-address filter. DNS validation and pinning
        # happen in the proxy, which also sees the redirect hops not routed here.
        req_url = getattr(request, "url", "")
        if req_url == "about:blank":
            await route.continue_()
            return

        allowed, _ = check_url_syntax(
            req_url, allow_private=self._config.allow_private_urls
        )
        if not allowed:
            await route.abort()
            return

        if self._proxy is not None and request.is_navigation_request():
            try:
                top_level = request.frame.parent_frame is None
            except PlaywrightError:
                top_level = True  # a popup whose frame does not exist yet
            if top_level:
                self._proxy.reset_budget()

        await route.continue_()

    def _on_budget_exceeded(self) -> None:
        for guard in self._guards.values():
            guard.over_budget()

    async def _block_web_socket(self, web_socket: WebSocketRoute) -> None:
        await web_socket.close()

    async def _guard_page(self, page: Page) -> _PageGuard:
        assert self._context is not None
        guard = _PageGuard(page, self._config)
        await guard.attach(self._context)
        self._guards[page] = guard
        page.on("popup", self._on_popup)
        page.on("close", lambda closed: self._guards.pop(closed, None))
        return guard

    def _on_popup(self, popup: Page) -> None:
        async def attach() -> None:
            try:
                await self._guard_page(popup)
            except Exception:
                pass  # closed before it could be guarded

        task = asyncio.create_task(attach())
        self._popup_tasks.add(task)
        task.add_done_callback(self._popup_tasks.discard)

    async def _new_page(self) -> Page:
        assert self._context is not None
        page = await self._context.new_page()
        try:
            await self._guard_page(page)
        except BaseException:
            await page.close()
            raise
        return page

    async def _validate(self, url: str) -> None:
        allowed, _ = await asyncio.to_thread(
            validate_url, url, allow_private=self._config.allow_private_urls
        )
        if not allowed:
            raise ResearchEngineStageError("URL_REJECTED")

    async def _goto(self, page: Page, url: str, timeout_ms: int) -> Response | None:
        """Navigate, turning refused or over-budget navigations into their fixed code."""
        guard = self._guards.get(page)
        proxy = self._proxy
        if guard is None or proxy is None:
            raise ResearchEngineStageError("BROWSER_CRASHED")

        # URLs of this navigation only, so a refused subresource cannot mislabel it.
        chain = [url]

        def track(request: Request) -> None:
            if request.is_navigation_request() and request.frame == page.main_frame:
                chain.append(request.url)

        proxy.begin_navigation()
        guard.violation = None
        guard.navigating = True
        page.on("request", track)
        try:
            response = await page.goto(
                url, wait_until="domcontentloaded", timeout=timeout_ms
            )
        except PlaywrightError:
            code = guard.violation
            if code is None and proxy.rejected_any(chain):
                code = "URL_REJECTED"
            if code is None:
                raise
        else:
            code = guard.violation or ("NAV_FAILED" if proxy.budget_exceeded else None)
        finally:
            guard.navigating = False
            page.remove_listener("request", track)

        if code is not None:
            try:
                await page.close()
            except Exception:
                pass
            raise ResearchEngineStageError(code)
        return response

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

        timeout_ms = max(1000, int(self._config.page_timeout_s * 1000))

        async with self._page_lock:
            try:
                async with asyncio.timeout(timeout_ms / 1000 + _BUDGET_GRACE_S):
                    await self._validate(url)

                    if cancel_event is not None and cancel_event.is_set():
                        raise ResearchEngineStageError("CANCELLED")

                    if self._active_page is None or self._active_page.is_closed():
                        self._active_page = await self._new_page()

                    page = self._active_page
                    page.set_default_timeout(timeout_ms)
                    page.set_default_navigation_timeout(timeout_ms)

                    response = await self._goto(page, url, timeout_ms)

                    if cancel_event is not None and cancel_event.is_set():
                        raise ResearchEngineStageError("CANCELLED")

                    final_url = page.url or (response.url if response is not None else url)
                    try:
                        await self._validate(final_url)
                    except ResearchEngineStageError:
                        try:
                            await page.close()
                        except Exception:
                            pass
                        self._active_page = None
                        raise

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
            except (PlaywrightTimeoutError, TimeoutError):
                raise ResearchEngineStageError("NAV_TIMEOUT") from None
            except PlaywrightError as exc:
                raise _stage_error_for(exc) from None
            except Exception:
                raise ResearchEngineStageError("NAV_FAILED") from None

    async def capture_selection(self) -> CapturedSelection:
        """Read the user's browser selection, reject empty selections, and visually highlight it."""
        if self._context is None:
            raise ResearchEngineStageError("BROWSER_CRASHED")

        async with self._page_lock:
            page = self._active_page
            if page is None or page.is_closed():
                raise ResearchEngineStageError("NO_ACTIVE_PAGE")

            try:
                result = await asyncio.wait_for(
                    page.evaluate(_CAPTURE_SELECTION_JS),
                    timeout=max(1.0, self._config.page_timeout_s),
                )
            except PlaywrightError as exc:
                raise _stage_error_for(exc) from None
            except Exception:
                raise ResearchEngineStageError("NAV_FAILED") from None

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

        timeout_ms = max(1000, int(self._config.page_timeout_s * 1000))

        async with self._page_lock:
            page: Page | None = None
            try:
                async with asyncio.timeout(timeout_ms / 1000 + _BUDGET_GRACE_S):
                    await self._validate(url)

                    if cancel_event is not None and cancel_event.is_set():
                        raise ResearchEngineStageError("CANCELLED")

                    page = await self._new_page()
                    page.set_default_timeout(timeout_ms)
                    page.set_default_navigation_timeout(timeout_ms)

                    response = await self._goto(page, url, timeout_ms)

                    if cancel_event is not None and cancel_event.is_set():
                        raise ResearchEngineStageError("CANCELLED")

                    final_url = page.url or (response.url if response is not None else url)
                    await self._validate(final_url)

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
                    # Scripts can grow the DOM far beyond the downloaded document.
                    if len(html) > self._config.max_response_bytes:
                        raise ResearchEngineStageError("NAV_FAILED")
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
            except (PlaywrightTimeoutError, TimeoutError):
                raise ResearchEngineStageError("NAV_TIMEOUT") from None
            except PlaywrightError as exc:
                raise _stage_error_for(exc) from None
            except Exception:
                raise ResearchEngineStageError("NAV_FAILED") from None
            finally:
                if page is not None:
                    try:
                        await page.close()
                    except Exception:
                        pass
