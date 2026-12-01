"""Adapter wrapping the independent research engine for HITL discovery and browser review."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Literal, Protocol

from app.config import Settings
from app.models.research import DiscoveredSource


class ResearchEngineError(Exception):
    """Base exception for research engine adapter failures."""


class ResearchEngineUnavailableError(ResearchEngineError):
    """Raised when the configured research engine module cannot be loaded."""


class EmptySelectionError(ResearchEngineError):
    """Raised when the user clicks Save Highlight with no text selected."""


class SourceOpenError(ResearchEngineError):
    """Raised when opening a single candidate source fails (non-fatal to session)."""


class EngineCancelledError(ResearchEngineError):
    """Raised when an engine operation is cancelled via cancel_event."""


@dataclass(frozen=True, slots=True)
class OpenedSourceResult:
    """Normalized metadata returned after opening a source in the browser."""

    requested_url: str
    final_url: str
    title: str | None = None
    status_code: int | None = None


@dataclass(frozen=True, slots=True)
class CapturedSelectionResult:
    """Normalized selection payload returned by browser capture_selection()."""

    passage: str
    start_offset: int | None = None
    end_offset: int | None = None
    heading_path: str | list[str] | None = None


class InteractiveBrowserSession(Protocol):
    """Protocol for single-page human-in-the-loop browser sessions."""

    async def open_source(
        self,
        url: str,
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> OpenedSourceResult: ...

    async def capture_selection(self) -> CapturedSelectionResult: ...

    async def close(self) -> None: ...


class ResearchEngineAdapter(Protocol):
    """Interface consumed by ResearchCoordinator for HITL discovery & review."""

    async def discover_sources(
        self,
        query: str,
        *,
        max_sources: int = 6,
        cancel_event: asyncio.Event | None = None,
    ) -> list[DiscoveredSource]: ...

    async def open_browser_session(self) -> InteractiveBrowserSession: ...


def _extract_attr_or_key(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _is_stage_error(exc: Exception, code: str) -> bool:
    err_code = getattr(exc, "code", None)
    if err_code == code:
        return True
    return code in str(exc)


class _RealBrowserSessionWrapper:
    """Wraps research.browser.ResearchBrowserSession into InteractiveBrowserSession."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    async def open_source(
        self,
        url: str,
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> OpenedSourceResult:
        try:
            raw = await self._inner.open_source(url, cancel_event=cancel_event)
        except Exception as exc:
            if _is_stage_error(exc, "CANCELLED"):
                raise EngineCancelledError("Source navigation cancelled.") from exc
            raise SourceOpenError(str(exc)) from exc

        return OpenedSourceResult(
            requested_url=_extract_attr_or_key(raw, "requested_url", url) or url,
            final_url=_extract_attr_or_key(raw, "final_url", url) or url,
            title=_extract_attr_or_key(raw, "title"),
            status_code=_extract_attr_or_key(raw, "status_code"),
        )

    async def capture_selection(self) -> CapturedSelectionResult:
        try:
            raw = await self._inner.capture_selection()
        except Exception as exc:
            if _is_stage_error(exc, "EMPTY_SELECTION"):
                raise EmptySelectionError(
                    "No text is currently selected in the active browser page."
                ) from exc
            raise ResearchEngineError(str(exc)) from exc

        passage = (
            _extract_attr_or_key(raw, "passage")
            or _extract_attr_or_key(raw, "text")
            or ""
        )
        if not isinstance(passage, str) or not passage.strip():
            raise EmptySelectionError(
                "No text is currently selected in the active browser page."
            )

        return CapturedSelectionResult(
            passage=passage,
            start_offset=_extract_attr_or_key(raw, "start_offset"),
            end_offset=_extract_attr_or_key(raw, "end_offset"),
            heading_path=_extract_attr_or_key(raw, "heading_path"),
        )

    async def close(self) -> None:
        await self._inner.close()


class RealResearchEngineAdapter:
    """Adapter invoking backend/research discovery + headed Playwright or remote browser session."""

    def __init__(
        self,
        *,
        browser_mode: Literal["local", "remote"] = "local",
        remote_session_factory: Callable[[], Awaitable[InteractiveBrowserSession]] | None = None,
    ) -> None:
        self._browser_mode = browser_mode
        self._remote_session_factory = remote_session_factory

    async def discover_sources(
        self,
        query: str,
        *,
        max_sources: int = 6,
        cancel_event: asyncio.Event | None = None,
    ) -> list[DiscoveredSource]:
        try:
            from research.config import ResearchConfig
            from research.discovery import discover_sources as engine_discover_sources
        except ImportError as exc:
            raise ResearchEngineUnavailableError(
                f"Research engine package is not importable: {exc}"
            ) from exc

        capped = max(1, min(6, max_sources))
        config = ResearchConfig()
        try:
            return await engine_discover_sources(
                query,
                config,
                max_sources=capped,
                cancel_event=cancel_event,
            )
        except Exception as exc:
            if _is_stage_error(exc, "CANCELLED"):
                raise EngineCancelledError("Discovery cancelled.") from exc
            raise ResearchEngineError(str(exc)) from exc

    async def open_browser_session(
        self,
        *,
        session_factory: Callable[[], Awaitable[InteractiveBrowserSession]] | None = None,
    ) -> InteractiveBrowserSession:
        if self._browser_mode == "remote":
            factory = session_factory or self._remote_session_factory
            if factory is None:
                raise ResearchEngineUnavailableError(
                    "Remote browser session factory is not configured."
                )
            return await factory()

        try:
            from research.browser import ResearchBrowserSession
            from research.config import ResearchConfig
        except ImportError as exc:
            raise ResearchEngineUnavailableError(
                f"Research engine browser module is not importable: {exc}"
            ) from exc

        config = ResearchConfig(headless=False)
        session = ResearchBrowserSession(config)
        try:
            await session.__aenter__()
        except Exception as exc:
            raise ResearchEngineError(f"Failed to launch browser session: {exc}") from exc
        return _RealBrowserSessionWrapper(session)


class MockInteractiveBrowserSession:
    """Deterministic in-memory browser session for dev/testing without Playwright."""

    def __init__(self, *, selection_text: str = "Mock selected passage.") -> None:
        self.selection_text = selection_text
        self.opened_urls: list[str] = []
        self.closed = False

    async def open_source(
        self,
        url: str,
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> OpenedSourceResult:
        if cancel_event is not None and cancel_event.is_set():
            raise EngineCancelledError("Source navigation cancelled.")
        self.opened_urls.append(url)
        return OpenedSourceResult(
            requested_url=url,
            final_url=url,
            title=f"Mock Page ({url})",
            status_code=200,
        )

    async def capture_selection(self) -> CapturedSelectionResult:
        if not self.selection_text or not self.selection_text.strip():
            raise EmptySelectionError(
                "No text is currently selected in the active browser page."
            )
        return CapturedSelectionResult(passage=self.selection_text)

    async def close(self) -> None:
        self.closed = True


class MockResearchEngineAdapter:
    """Deterministic async research engine stub for dev and integration tests."""

    def __init__(self, step_delay_seconds: float = 0.0) -> None:
        self.step_delay_seconds = step_delay_seconds

    async def discover_sources(
        self,
        query: str,
        *,
        max_sources: int = 6,
        cancel_event: asyncio.Event | None = None,
    ) -> list[DiscoveredSource]:
        if cancel_event is not None and cancel_event.is_set():
            raise EngineCancelledError("Discovery cancelled.")
        if self.step_delay_seconds > 0:
            await asyncio.sleep(self.step_delay_seconds)
        if cancel_event is not None and cancel_event.is_set():
            raise EngineCancelledError("Discovery cancelled.")
        capped = max(1, min(6, max_sources))
        return [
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

    async def open_browser_session(self) -> InteractiveBrowserSession:
        return MockInteractiveBrowserSession()


def build_research_engine_adapter(settings: Settings) -> ResearchEngineAdapter:
    """Instantiate either the real research engine adapter or the mock stub."""
    if settings.dice_research_engine_mode == "mock":
        return MockResearchEngineAdapter()
    return RealResearchEngineAdapter(browser_mode=settings.dice_browser_mode)
