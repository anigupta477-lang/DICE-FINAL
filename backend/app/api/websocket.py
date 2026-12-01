"""WebSocket endpoint ws://127.0.0.1:8000/ws/research."""

from __future__ import annotations

import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import ValidationError
from starlette.websockets import WebSocketDisconnected

from app.models.events import (
    AddNoteCommand,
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


@router.websocket("/ws/research")
async def research_websocket(websocket: WebSocket) -> None:
    job_manager = websocket.app.state.job_manager
    await job_manager.connect(websocket)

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
                )
                if err is not None:
                    await job_manager.send_to_socket(websocket, err)
            elif isinstance(command, SaveHighlightCommand):
                err = await job_manager.save_highlight(
                    command.payload.requestId,
                    source_id=command.payload.sourceId,
                )
                if err is not None:
                    await job_manager.send_to_socket(websocket, err)
            elif isinstance(command, AddNoteCommand):
                err = await job_manager.add_note(
                    command.payload.requestId,
                    source_id=command.payload.sourceId,
                    text=command.payload.text,
                    highlight_id=command.payload.highlightId,
                )
                if err is not None:
                    await job_manager.send_to_socket(websocket, err)
            elif isinstance(command, NextSourceCommand):
                err = await job_manager.next_source(command.payload.requestId)
                if err is not None:
                    await job_manager.send_to_socket(websocket, err)
            elif isinstance(command, SkipSourceCommand):
                err = await job_manager.skip_source(command.payload.requestId)
                if err is not None:
                    await job_manager.send_to_socket(websocket, err)
            elif isinstance(command, StopResearchCommand):
                stopped = await job_manager.stop_job(command.payload.requestId)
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
                snapshot = job_manager.get_state_snapshot(command.payload.requestId)
                await job_manager.send_to_socket(websocket, snapshot)

    except (WebSocketDisconnect, WebSocketDisconnected):
        job_manager.disconnect(websocket)
    except Exception:
        logger.exception("Unexpected error in WebSocket connection")
        job_manager.disconnect(websocket)
