"""Health check endpoint reporting Ollama and active job status."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.models.events import utc_now_iso

router = APIRouter()


@router.get("/health")
async def health_check(request: Request) -> JSONResponse:
    settings = request.app.state.settings
    llm_client = getattr(request.app.state, "llm_client", request.app.state.ollama_client)
    job_manager = request.app.state.job_manager

    if not settings.dice_synthesis_enabled:
        payload = {
            "status": "healthy",
            "service": "dice-backend",
            "synthesisEnabled": False,
            "provider": settings.dice_llm_provider,
            "activeJobId": job_manager.active_job_id,
            "timestamp": utc_now_iso(),
        }
        return JSONResponse(status_code=200, content=payload)

    llm_status = await llm_client.check_health()
    is_healthy = llm_status.reachable and llm_status.model_available

    provider_payload = {
        "reachable": llm_status.reachable,
        "baseUrl": llm_status.base_url,
        "model": llm_status.model,
        "modelAvailable": llm_status.model_available,
        **({"error": llm_status.error} if llm_status.error else {}),
    }
    payload = {
        "status": "healthy" if is_healthy else "degraded",
        "service": "dice-backend",
        "synthesisEnabled": True,
        "provider": settings.dice_llm_provider,
        "ollama": provider_payload,
        **({"bedrock": provider_payload} if settings.dice_llm_provider == "bedrock" else {}),
        **({"gemini": provider_payload} if settings.dice_llm_provider == "gemini" else {}),
        "activeJobId": job_manager.active_job_id,
        "timestamp": utc_now_iso(),
    }
    return JSONResponse(status_code=200 if is_healthy else 503, content=payload)
