"""WebSocket endpoint /ws/research with authentication, sequencing, and browser relay."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import ValidationError
from starlette.websockets import WebSocketDisconnected

from app.api.origins import get_allowed_origins
from app.auth.jwt import AuthError, authenticate_websocket
from app.observability import resolve_device_id
from app.models.events import (
    AddNoteCommand,
    BrowserResultCommand,
    NextSourceCommand,
    PingCommand,
    RequestStateCommand,
    SaveHighlightCommand,
    SkipSourceCommand,
    StopResearchCommand,
    SubmitResearchCommand,
    make_error,
    make_pong,
    parse_client_command,
)

logger = logging.getLogger(__name__)

router = APIRouter()


def _extract_bearer_subprotocol(websocket: WebSocket) -> str | None:
    proto_header = websocket.headers.get("sec-websocket-protocol")
    if not proto_header:
        return None
    for item in proto_header.split(","):
        candidate = item.strip()
        if len(candidate) > 7 and candidate[:7].lower() == "bearer.":
            return candidate
    return None


def _extract_error_code(err: Any) -> str | None:
    if isinstance(err, dict):
        payload_err = err.get("payload")
        if isinstance(payload_err, dict):
            raw_code = payload_err.get("code")
            if isinstance(raw_code, str) and raw_code:
                return raw_code
    return None


def _record_ws_command_metric(
    collector: Any,
    job_manager: Any,
    *,
    command: Any,
    err: Any,
    cmd_start: float,
    user_id: str,
    device_id: str,
    socket_id: int,
) -> None:
    if collector is None:
        return
    cmd_type = getattr(command, "type", type(command).__name__)
    err_code = _extract_error_code(err)
    collector.record_ws_command(
        command_type=str(cmd_type),
        status=err_code or "ok",
        is_error=err_code is not None,
        latency_ms=(time.perf_counter() - cmd_start) * 1000.0,
        user_id=user_id,
        device_id=device_id,
        socket_id=socket_id,
        error_code=err_code,
        job_manager=job_manager,
    )


async def _run_command(
    job_manager: Any,
    websocket: WebSocket,
    user_id: str,
    command: Any,
    closed: asyncio.Event,
    *,
    collector: Any = None,
    device_id: str = "",
    socket_id: int = 0,
    cmd_start: float | None = None,
) -> None:
    """Execute one job command; report errors to the socket, log unexpected failures.

    The job-mutating work runs shielded: a cancelled/disconnected socket never leaves a job
    half-advanced. Commands that have not started when the socket closes are dropped (stop
    is always honoured).
    """
    if closed.is_set() and not isinstance(command, StopResearchCommand):
        logger.debug("Dropping not-yet-started command after disconnect: %s", command.type)
        return
    started = cmd_start if cmd_start is not None else time.perf_counter()
    try:
        err = await asyncio.shield(
            asyncio.ensure_future(_execute_command(job_manager, websocket, user_id, command))
        )
        _record_ws_command_metric(
            collector,
            job_manager,
            command=command,
            err=err,
            cmd_start=started,
            user_id=user_id,
            device_id=device_id,
            socket_id=socket_id,
        )
    except asyncio.CancelledError:
        logger.debug("Command task cancelled: %s", getattr(command, "type", "?"))
        raise


async def _execute_command(
    job_manager: Any, websocket: WebSocket, user_id: str, command: Any
) -> dict[str, Any] | None:
    try:
        err: dict[str, Any] | None = None
        if isinstance(command, SubmitResearchCommand):
            _, err = await job_manager.submit_job(
                request_id=command.payload.requestId,
                query=command.payload.query,
                mode=command.payload.mode,
                websocket=websocket,
                user_id=user_id,
                command_id=command.payload.commandId,
                replace_active=command.payload.replace_active,
            )
        elif isinstance(command, SaveHighlightCommand):
            err = await job_manager.save_highlight(
                command.payload.requestId,
                source_id=command.payload.source_id,
                text=command.payload.text,
                title=command.payload.title,
                url=command.payload.url,
                match_query=command.payload.match_query,
                user_id=user_id,
                command_id=command.payload.commandId,
            )
        elif isinstance(command, AddNoteCommand):
            err = await job_manager.add_note(
                command.payload.requestId,
                source_id=command.payload.sourceId,
                text=command.payload.text,
                highlight_id=command.payload.highlightId,
                user_id=user_id,
                command_id=command.payload.commandId,
            )
        elif isinstance(command, NextSourceCommand):
            err = await job_manager.next_source(
                command.payload.requestId,
                user_id=user_id,
                command_id=command.payload.commandId,
                source_id=command.payload.source_id,
                target_source_id=command.payload.target_source_id,
            )
        elif isinstance(command, SkipSourceCommand):
            err = await job_manager.skip_source(
                command.payload.requestId,
                user_id=user_id,
                command_id=command.payload.commandId,
                source_id=command.payload.source_id,
                target_source_id=command.payload.target_source_id,
            )
        elif isinstance(command, StopResearchCommand):
            stopped = await job_manager.stop_job(
                command.payload.requestId,
                user_id=user_id,
                command_id=command.payload.commandId,
            )
            if not stopped:
                err = make_error(
                    code="JOB_NOT_ACTIVE",
                    message=f"No active job found for requestId '{command.payload.requestId}'.",
                    request_id=command.payload.requestId,
                    command="stop_research",
                )
        elif isinstance(command, RequestStateCommand):
            await job_manager.handle_request_state(
                websocket,
                request_id=command.payload.requestId,
                last_seq=command.payload.lastSeq,
                user_id=user_id,
            )
        if err is not None:
            await job_manager.send_to_socket(websocket, err)
        return err
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("Unexpected error handling WebSocket command")
        payload = getattr(command, "payload", None)
        err = make_error(
            code="INTERNAL_ERROR",
            message="Internal error while handling command.",
            request_id=getattr(payload, "requestId", None),
            command=getattr(command, "type", None),
        )
        try:
            await job_manager.send_to_socket(websocket, err)
        except Exception:
            logger.debug("Could not deliver INTERNAL_ERROR", exc_info=True)
        return err


@router.websocket("/ws/research")
async def research_websocket(websocket: WebSocket) -> None:
    origin = websocket.headers.get("origin")
    allowed = get_allowed_origins(getattr(websocket.app.state, "settings", None))
    if origin is not None and origin not in allowed:
        logger.warning("WebSocket origin rejected", extra={"origin": origin})
        await websocket.close(code=4403, reason="ORIGIN_NOT_ALLOWED")
        return

    try:
        user = authenticate_websocket(websocket)
    except AuthError as exc:
        logger.warning("WebSocket authentication failed", extra={"code": exc.code})
        await websocket.close(code=4401, reason=exc.message[:120])
        return

    job_manager = websocket.app.state.job_manager
    collector = getattr(websocket.app.state, "observability", None)
    client_host = websocket.client.host if websocket.client else None
    device_id = resolve_device_id(websocket.headers, client_host=client_host, user_id=user.user_id)
    socket_id = id(websocket)
    subprotocol = _extract_bearer_subprotocol(websocket)
    await job_manager.connect(websocket, user_id=user.user_id, subprotocol=subprotocol)
    if collector is not None:
        collector.record_ws_connect(socket_id=socket_id, user_id=user.user_id, device_id=device_id)

    pending: set[asyncio.Task[None]] = set()
    closed = asyncio.Event()
    try:
        while True:
            raw = await websocket.receive_text()
            cmd_start = time.perf_counter()
            try:
                command = parse_client_command(raw)
            except (ValidationError, ValueError) as exc:
                logger.warning("Invalid WebSocket command received", extra={"error": str(exc)})
                await job_manager.send_to_socket(
                    websocket,
                    make_error(
                        code="INVALID_COMMAND",
                        message=f"Invalid client command: {exc}",
                    ),
                )
                if collector is not None:
                    collector.record_ws_command(
                        command_type="invalid_command",
                        status="INVALID_COMMAND",
                        is_error=True,
                        latency_ms=(time.perf_counter() - cmd_start) * 1000.0,
                        user_id=user.user_id,
                        device_id=device_id,
                        socket_id=socket_id,
                        error_code="INVALID_COMMAND",
                        job_manager=job_manager,
                    )
                continue

            ws_error: dict[str, Any] | None = None
            dispatched_async = False
            if isinstance(command, PingCommand):
                await job_manager.send_to_socket(websocket, make_pong())
            elif isinstance(
                command,
                (
                    SubmitResearchCommand,
                    SaveHighlightCommand,
                    AddNoteCommand,
                    NextSourceCommand,
                    SkipSourceCommand,
                    StopResearchCommand,
                    RequestStateCommand,
                ),
            ):
                # These may await a browser round-trip or job reclaim; run off the receive
                # loop so ping, stop_research, and browser_result are never blocked.
                dispatched_async = True
                task = asyncio.create_task(
                    _run_command(
                        job_manager,
                        websocket,
                        user.user_id,
                        command,
                        closed,
                        collector=collector,
                        device_id=device_id,
                        socket_id=socket_id,
                        cmd_start=cmd_start,
                    )
                )
                pending.add(task)
                task.add_done_callback(pending.discard)
            elif isinstance(command, BrowserResultCommand):
                job_manager.resolve_browser_result(
                    command.payload,
                    user_id=user.user_id,
                )

            if not dispatched_async:
                _record_ws_command_metric(
                    collector,
                    job_manager,
                    command=command,
                    err=ws_error,
                    cmd_start=cmd_start,
                    user_id=user.user_id,
                    device_id=device_id,
                    socket_id=socket_id,
                )

    except (WebSocketDisconnect, WebSocketDisconnected):
        job_manager.disconnect(websocket)
    except Exception:
        logger.exception("Unexpected error in WebSocket connection")
        job_manager.disconnect(websocket)
    finally:
        # Do not cancel in-flight commands (esp. stop_research): they finish shielded.
        # Not-yet-started ones see `closed` and drop themselves.
        closed.set()
        if collector is not None:
            collector.record_ws_disconnect(socket_id=socket_id)
