"""Remote browser session adapter communicating with the desktop Playwright sidecar via WebSocket."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from app.adapters.research_engine import (
    CapturedSelectionResult,
    EmptySelectionError,
    EngineCancelledError,
    OpenedSourceResult,
    ResearchEngineError,
    SourceOpenError,
)
from app.models.events import (
    BrowserResultPayload,
    make_browser_capture_selection,
    make_browser_close,
    make_browser_open_source,
)

logger = logging.getLogger(__name__)

EmitFn = Callable[[dict[str, Any]], Awaitable[None]]


def _field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


class RemoteBrowserSession:
    """InteractiveBrowserSession backed by the user's desktop sidecar over WebSocket."""

    def __init__(
        self,
        *,
        request_id: str,
        user_id: str,
        emit: EmitFn,
        timeout_seconds: float = 30.0,
    ) -> None:
        self.request_id = request_id
        self.user_id = user_id
        self._emit = emit
        self._timeout_seconds = timeout_seconds
        self._pending: dict[str, asyncio.Future[BrowserResultPayload | dict[str, Any]]] = {}
        self._closed = False

    def resolve_result(self, payload: BrowserResultPayload | dict[str, Any]) -> bool:
        """Resolve a pending browser command future by commandId."""
        command_id = _field(payload, "commandId")
        if not isinstance(command_id, str) or not command_id:
            return False
        fut = self._pending.pop(command_id, None)
        if fut is None or fut.done():
            return False
        fut.set_result(payload)
        return True

    async def _await_command(
        self,
        command_id: str,
        event: dict[str, Any],
        *,
        timeout_seconds: float,
        cancel_event: asyncio.Event | None = None,
        timeout_exc_cls: type[ResearchEngineError] = ResearchEngineError,
        timeout_message: str = "Remote browser command timed out.",
    ) -> BrowserResultPayload | dict[str, Any]:
        if self._closed:
            raise ResearchEngineError("Remote browser session is closed.")
        if cancel_event is not None and cancel_event.is_set():
            raise EngineCancelledError("Browser operation cancelled.")

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[BrowserResultPayload | dict[str, Any]] = loop.create_future()
        self._pending[command_id] = fut

        try:
            await self._emit(event)

            if cancel_event is None:
                return await asyncio.wait_for(fut, timeout=timeout_seconds)

            cancel_task = asyncio.create_task(cancel_event.wait())
            try:
                done, pending = await asyncio.wait(
                    {fut, cancel_task},
                    timeout=timeout_seconds,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in pending:
                    if task is cancel_task:
                        task.cancel()
                if cancel_task in done and cancel_event.is_set():
                    raise EngineCancelledError("Browser operation cancelled.")
                if fut in done:
                    return await fut
                raise timeout_exc_cls(timeout_message)
            finally:
                if not cancel_task.done():
                    cancel_task.cancel()
        except asyncio.TimeoutError as exc:
            raise timeout_exc_cls(timeout_message) from exc
        finally:
            self._pending.pop(command_id, None)

    async def open_source(
        self,
        url: str,
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> OpenedSourceResult:
        command_id = uuid.uuid4().hex
        event = make_browser_open_source(self.request_id, command_id, url)
        result = await self._await_command(
            command_id,
            event,
            timeout_seconds=self._timeout_seconds,
            cancel_event=cancel_event,
            timeout_exc_cls=SourceOpenError,
            timeout_message=f"Remote browser timed out opening '{url}' after {self._timeout_seconds}s.",
        )

        ok = bool(_field(result, "ok", False))
        error_code = _field(result, "errorCode")
        error_message = _field(result, "errorMessage")
        if not ok:
            if error_code == "CANCELLED":
                raise EngineCancelledError(error_message or "Source navigation cancelled.")
            raise SourceOpenError(error_message or error_code or "Failed to open source.")

        data = _field(result, "data") or {}
        return OpenedSourceResult(
            requested_url=data.get("requestedUrl") or url,
            final_url=data.get("finalUrl") or url,
            title=data.get("title"),
            status_code=data.get("statusCode"),
        )

    async def capture_selection(self) -> CapturedSelectionResult:
        command_id = uuid.uuid4().hex
        event = make_browser_capture_selection(self.request_id, command_id)
        result = await self._await_command(
            command_id,
            event,
            timeout_seconds=self._timeout_seconds,
            timeout_exc_cls=ResearchEngineError,
            timeout_message=f"Remote browser timed out capturing selection after {self._timeout_seconds}s.",
        )

        ok = bool(_field(result, "ok", False))
        error_code = _field(result, "errorCode")
        error_message = _field(result, "errorMessage")
        if not ok:
            if error_code == "EMPTY_SELECTION":
                raise EmptySelectionError(
                    error_message or "No text is currently selected in the active browser page."
                )
            if error_code == "CANCELLED":
                raise EngineCancelledError(error_message or "Selection capture cancelled.")
            raise ResearchEngineError(error_message or error_code or "Failed to capture selection.")

        data = _field(result, "data") or {}
        passage = data.get("passage") or data.get("text") or ""
        if not isinstance(passage, str) or not passage.strip():
            raise EmptySelectionError("No text is currently selected in the active browser page.")

        return CapturedSelectionResult(
            passage=passage,
            start_offset=data.get("startOffset") if "startOffset" in data else data.get("start_offset"),
            end_offset=data.get("endOffset") if "endOffset" in data else data.get("end_offset"),
            heading_path=data.get("headingPath") if "headingPath" in data else data.get("heading_path"),
        )

    async def close(self) -> None:
        if self._closed:
            return
        command_id = uuid.uuid4().hex
        event = make_browser_close(self.request_id, command_id)
        try:
            await self._await_command(
                command_id,
                event,
                timeout_seconds=min(self._timeout_seconds, 5.0),
                timeout_exc_cls=ResearchEngineError,
                timeout_message="Remote browser close timed out.",
            )
        except Exception:
            logger.debug("Remote browser close did not receive ack", extra={"request_id": self.request_id})
        finally:
            self._closed = True
            for pending_id, fut in list(self._pending.items()):
                self._pending.pop(pending_id, None)
                if not fut.done():
                    fut.set_exception(EngineCancelledError("Remote browser session closed."))
