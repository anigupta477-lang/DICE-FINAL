"""WebSocket endpoint /ws/research with authentication, sequencing, and browser relay."""

from __future__ import annotations

import logging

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
            elif isinstance(command, SaveHighlightCommand):
                err = await job_manager.save_highlight(
                    command.payload.requestId,
                    source_id=command.payload.sourceId,
                    user_id=user.user_id,
                    command_id=command.payload.commandId,
                )
                if err is not None:
                    await job_manager.send_to_socket(websocket, err)
            elif isinstance(command, AddNoteCommand):
                err = await job_manager.add_note(
                    command.payload.requestId,
                    source_id=command.payload.sourceId,
                    text=command.payload.text,
                    highlight_id=command.payload.highlightId,
                    user_id=user.user_id,
                    command_id=command.payload.commandId,
                )
                if err is not None:
                    await job_manager.send_to_socket(websocket, err)
            elif isinstance(command, NextSourceCommand):
                err = await job_manager.next_source(
                    command.payload.requestId,
                    user_id=user.user_id,
                    command_id=command.payload.commandId,
                    source_id=command.payload.sourceId,
                )
                if err is not None:
                    await job_manager.send_to_socket(websocket, err)
            elif isinstance(command, SkipSourceCommand):
                err = await job_manager.skip_source(
                    command.payload.requestId,
                    user_id=user.user_id,
                    command_id=command.payload.commandId,
                    source_id=command.payload.sourceId,
                )
                if err is not None:
                    await job_manager.send_to_socket(websocket, err)
            elif isinstance(command, StopResearchCommand):
                stopped = await job_manager.stop_job(
                    command.payload.requestId,
                    user_id=user.user_id,
                    command_id=command.payload.commandId,
                )
                if not stopped:
                    await job_manager.send_to_socket(
                        websocket,
                        make_error(
                            code="JOB_NOT_ACTIVE",
                            message=f"No active job found for requestId '{command.payload.requestId}'.",
                            request_id=command.payload.requestId,
                            command="stop_research",
                        ),
                    )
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
