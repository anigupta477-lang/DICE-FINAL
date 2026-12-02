"""WebSocket endpoint /ws/research with authentication, sequencing, and browser relay."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import ValidationError
from starlette.websockets import WebSocketDisconnected

from app.auth.jwt import AuthError, authenticate_websocket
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


async def _run_command(
    job_manager: Any,
    websocket: WebSocket,
    user_id: str,
    command: Any,
    closed: asyncio.Event,
) -> None:
    """Execute one job command; report errors to the socket, log unexpected failures.

    The job-mutating work runs shielded: a cancelled/disconnected socket never leaves a job
    half-advanced. Commands that have not started when the socket closes are dropped (stop
    is always honoured).
    """
    if closed.is_set() and not isinstance(command, StopResearchCommand):
        logger.debug("Dropping not-yet-started command after disconnect: %s", command.type)
        return
    try:
        await asyncio.shield(
            asyncio.ensure_future(_execute_command(job_manager, websocket, user_id, command))
        )
    except asyncio.CancelledError:
        logger.debug("Command task cancelled: %s", getattr(command, "type", "?"))
        raise


async def _execute_command(
    job_manager: Any, websocket: WebSocket, user_id: str, command: Any
) -> None:
    try:
        err: dict[str, Any] | None = None
        if isinstance(command, SaveHighlightCommand):
            err = await job_manager.save_highlight(
                command.payload.requestId,
                source_id=command.payload.sourceId,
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
                source_id=command.payload.sourceId,
            )
        elif isinstance(command, SkipSourceCommand):
            err = await job_manager.skip_source(
                command.payload.requestId,
                user_id=user_id,
                command_id=command.payload.commandId,
                source_id=command.payload.sourceId,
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
        if err is not None:
            await job_manager.send_to_socket(websocket, err)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("Unexpected error handling WebSocket command")
        payload = getattr(command, "payload", None)
        try:
            await job_manager.send_to_socket(
                websocket,
                make_error(
                    code="INTERNAL_ERROR",
                    message="Internal error while handling command.",
                    request_id=getattr(payload, "requestId", None),
                    command=getattr(command, "type", None),
                ),
            )
        except Exception:
            logger.debug("Could not deliver INTERNAL_ERROR", exc_info=True)


@router.websocket("/ws/research")
async def research_websocket(websocket: WebSocket) -> None:
    try:
        user = authenticate_websocket(websocket)
    except AuthError as exc:
        logger.warning("WebSocket authentication failed", extra={"code": exc.code})
        await websocket.close(code=4401, reason=exc.message[:120])
        return

    job_manager = websocket.app.state.job_manager
    subprotocol = _extract_bearer_subprotocol(websocket)
    await job_manager.connect(websocket, user_id=user.user_id, subprotocol=subprotocol)

    pending: set[asyncio.Task[None]] = set()
    closed = asyncio.Event()
    try:
        while True:
            raw = await websocket.receive_text()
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
                continue

            if isinstance(command, PingCommand):
                await job_manager.send_to_socket(websocket, make_pong())
            elif isinstance(command, SubmitResearchCommand):
                _, err = await job_manager.submit_job(
                    request_id=command.payload.requestId,
                    query=command.payload.query,
                    mode=command.payload.mode,
                    websocket=websocket,
                    user_id=user.user_id,
                    command_id=command.payload.commandId,
                )
                if err is not None:
                    await job_manager.send_to_socket(websocket, err)
            elif isinstance(
                command,
                (
                    SaveHighlightCommand,
                    AddNoteCommand,
                    NextSourceCommand,
                    SkipSourceCommand,
                    StopResearchCommand,
                ),
            ):
                # These may await a browser round-trip; run off the receive loop so
                # browser_result can still be read. command_lock serializes per job.
                task = asyncio.create_task(
                    _run_command(job_manager, websocket, user.user_id, command, closed)
                )
                pending.add(task)
                task.add_done_callback(pending.discard)
            elif isinstance(command, RequestStateCommand):
                await job_manager.handle_request_state(
                    websocket,
                    request_id=command.payload.requestId,
                    last_seq=command.payload.lastSeq,
                    user_id=user.user_id,
                )
            elif isinstance(command, BrowserResultCommand):
                job_manager.resolve_browser_result(
                    command.payload,
                    user_id=user.user_id,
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
