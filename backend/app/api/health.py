"""Health check endpoint reporting Ollama and active job status."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.models.events import utc_now_iso

router = APIRouter()


@router.get("/health")
async def health_check(request: Request) -> JSONResponse:
    ollama_client = request.app.state.ollama_client
    job_manager = request.app.state.job_manager

    ollama_status = await ollama_client.check_health()
    is_healthy = ollama_status.reachable and ollama_status.model_available

    payload = {
        "status": "healthy" if is_healthy else "degraded",
        "service": "dice-backend",
        "ollama": {
            "reachable": ollama_status.reachable,
            "baseUrl": ollama_status.base_url,
            "model": ollama_status.model,
            "modelAvailable": ollama_status.model_available,
            **({"error": ollama_status.error} if ollama_status.error else {}),
        },
        "activeJobId": job_manager.active_job_id,
        "timestamp": utc_now_iso(),
    }
    return JSONResponse(status_code=200 if is_healthy else 503, content=payload)
