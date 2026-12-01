"""WebSocket endpoint ws://127.0.0.1:8000/ws/research."""

from __future__ import annotations

import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import ValidationError

from app.models.events import (
    PingCommand,
    ResumeResearchCommand,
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
            elif isinstance(command, ResumeResearchCommand):
                err = job_manager.resume_job(command.payload.requestId)
                await job_manager.send_to_socket(websocket, err)

    except WebSocketDisconnect:
        job_manager.disconnect(websocket)
    except Exception:
        logger.exception("Unexpected error in WebSocket connection")
        job_manager.disconnect(websocket)
