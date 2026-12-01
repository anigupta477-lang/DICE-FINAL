"""Unit tests for RemoteBrowserSession and RealResearchEngineAdapter remote mode."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.adapters.remote_browser import RemoteBrowserSession
from app.adapters.research_engine import (
    EmptySelectionError,
    EngineCancelledError,
    RealResearchEngineAdapter,
    ResearchEngineError,
    ResearchEngineUnavailableError,
    SourceOpenError,
)
from app.config import Settings
from app.models.events import BrowserResultPayload


@pytest.mark.asyncio
async def test_remote_browser_open_capture_close_lifecycle() -> None:
    emitted: list[dict[str, Any]] = []
    session: RemoteBrowserSession | None = None

    async def emit(event: dict[str, Any]) -> None:
        emitted.append(event)
        assert session is not None
        etype = event["type"]
        payload = event["payload"]
        command_id = payload["commandId"]
        req_id = payload["requestId"]

        async def _reply() -> None:
            await asyncio.sleep(0)
            if etype == "browser.open_source":
                session.resolve_result(
                    BrowserResultPayload(
                        requestId=req_id,
                        commandId=command_id,
                        action="open_source",
                        ok=True,
                        data={
                            "requestedUrl": payload["url"],
                            "finalUrl": "https://example.org/final",
                            "title": "Example Title",
                            "statusCode": 200,
                        },
                    )
                )
            elif etype == "browser.capture_selection":
                session.resolve_result(
                    BrowserResultPayload(
                        requestId=req_id,
                        commandId=command_id,
                        action="capture_selection",
                        ok=True,
                        data={
                            "passage": "Selected passage verbatim.",
                            "startOffset": 10,
                            "endOffset": 36,
                            "headingPath": ["Section 1", "Details"],
                        },
                    )
                )
            elif etype == "browser.close":
                session.resolve_result(
                    BrowserResultPayload(
                        requestId=req_id,
                        commandId=command_id,
                        action="close",
                        ok=True,
                    )
                )

        asyncio.create_task(_reply())

    session = RemoteBrowserSession(
        request_id="req-1",
        user_id="user-1",
        emit=emit,
        timeout_seconds=2.0,
    )

    opened = await session.open_source("https://example.org/start")
    assert opened.requested_url == "https://example.org/start"
    assert opened.final_url == "https://example.org/final"
    assert opened.title == "Example Title"
    assert opened.status_code == 200

    captured = await session.capture_selection()
    assert captured.passage == "Selected passage verbatim."
    assert captured.start_offset == 10
    assert captured.end_offset == 36
    assert captured.heading_path == ["Section 1", "Details"]

    await session.close()
    assert [e["type"] for e in emitted] == [
        "browser.open_source",
        "browser.capture_selection",
        "browser.close",
    ]


@pytest.mark.asyncio
async def test_remote_browser_maps_error_codes() -> None:
    session: RemoteBrowserSession | None = None

    async def emit_empty(event: dict[str, Any]) -> None:
        assert session is not None
        payload = event["payload"]

        async def _reply() -> None:
            await asyncio.sleep(0)
            if event["type"] == "browser.capture_selection":
                session.resolve_result(
                    {
                        "requestId": payload["requestId"],
                        "commandId": payload["commandId"],
                        "action": "capture_selection",
                        "ok": False,
                        "errorCode": "EMPTY_SELECTION",
                        "errorMessage": "Nothing selected",
                    }
                )
            elif event["type"] == "browser.open_source":
                session.resolve_result(
                    {
                        "requestId": payload["requestId"],
                        "commandId": payload["commandId"],
                        "action": "open_source",
                        "ok": False,
                        "errorCode": "URL_REJECTED",
                        "errorMessage": "Blocked SSRF",
                    }
                )

        asyncio.create_task(_reply())

    session = RemoteBrowserSession(
        request_id="req-err",
        user_id="user-1",
        emit=emit_empty,
        timeout_seconds=2.0,
    )

    with pytest.raises(SourceOpenError, match="Blocked SSRF"):
        await session.open_source("http://127.0.0.1/secret")

    with pytest.raises(EmptySelectionError, match="Nothing selected"):
        await session.capture_selection()


@pytest.mark.asyncio
async def test_remote_browser_timeout_and_cancel() -> None:
    async def noop_emit(_event: dict[str, Any]) -> None:
        return None

    session = RemoteBrowserSession(
        request_id="req-timeout",
        user_id="user-1",
        emit=noop_emit,
        timeout_seconds=0.05,
    )

    with pytest.raises(SourceOpenError, match="timed out"):
        await session.open_source("https://example.org")

    cancel_event = asyncio.Event()

    async def _cancel_soon() -> None:
        await asyncio.sleep(0.01)
        cancel_event.set()

    asyncio.create_task(_cancel_soon())
    long_session = RemoteBrowserSession(
        request_id="req-cancel",
        user_id="user-1",
        emit=noop_emit,
        timeout_seconds=5.0,
    )
    with pytest.raises(EngineCancelledError):
        await long_session.open_source("https://example.org", cancel_event=cancel_event)


@pytest.mark.asyncio
async def test_real_research_engine_adapter_remote_mode_uses_factory_without_playwright() -> None:
    sentinel = object()

    async def factory():
        return sentinel  # type: ignore[return-value]

    adapter = RealResearchEngineAdapter(browser_mode="remote", remote_session_factory=factory)
    opened = await adapter.open_browser_session()
    assert opened is sentinel

    unconfigured = RealResearchEngineAdapter(browser_mode="remote")
    with pytest.raises(ResearchEngineUnavailableError):
        await unconfigured.open_browser_session()

    cfg = Settings(_env_file=None, dice_browser_mode="remote", dice_research_engine_mode="real")
    assert cfg.dice_browser_mode == "remote"
