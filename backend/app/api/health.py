"""Health check endpoints reporting DB, LLM, browser mode, and active job status."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.models.events import utc_now_iso

router = APIRouter()


def _check_database(request: Request) -> tuple[bool, dict[str, object]]:
    settings = request.app.state.settings
    session_store = getattr(request.app.state, "session_store", None)
    check_fn = getattr(session_store, "check_health", None)
    if callable(check_fn):
        db_ok, db_error = check_fn()
    else:
        db_ok, db_error = True, None

    db_payload: dict[str, object] = {
        "backend": settings.dice_storage_backend,
        "healthy": bool(db_ok),
    }
    if db_error:
        db_payload["error"] = db_error
    return bool(db_ok), db_payload


@router.get("/health")
async def health_check(request: Request) -> JSONResponse:
    settings = request.app.state.settings
    llm_client = getattr(request.app.state, "llm_client", request.app.state.ollama_client)
    job_manager = request.app.state.job_manager
    db_ok, db_payload = _check_database(request)

    if not settings.dice_synthesis_enabled:
        is_healthy = db_ok
        payload = {
            "status": "healthy" if is_healthy else "degraded",
            "service": "dice-backend",
            "synthesisEnabled": False,
            "provider": settings.dice_llm_provider,
            "browserMode": settings.dice_browser_mode,
            "authRequired": settings.dice_auth_required,
            "database": db_payload,
            "activeJobId": job_manager.active_job_id,
            "timestamp": utc_now_iso(),
        }
        return JSONResponse(status_code=200 if is_healthy else 503, content=payload)

    llm_status = await llm_client.check_health()
    llm_healthy = llm_status.reachable and llm_status.model_available
    is_healthy = db_ok and llm_healthy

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
        "browserMode": settings.dice_browser_mode,
        "authRequired": settings.dice_auth_required,
        "database": db_payload,
        "ollama": provider_payload,
        **({"bedrock": provider_payload} if settings.dice_llm_provider == "bedrock" else {}),
        **({"gemini": provider_payload} if settings.dice_llm_provider == "gemini" else {}),
        "activeJobId": job_manager.active_job_id,
        "timestamp": utc_now_iso(),
    }
    return JSONResponse(status_code=200 if is_healthy else 503, content=payload)


@router.get("/health/live")
async def liveness_check() -> JSONResponse:
    return JSONResponse(
        status_code=200,
        content={
            "status": "alive",
            "service": "dice-backend",
            "timestamp": utc_now_iso(),
        },
    )


@router.get("/health/ready")
async def readiness_check(request: Request) -> JSONResponse:
    settings = request.app.state.settings
    llm_client = getattr(request.app.state, "llm_client", request.app.state.ollama_client)
    db_ok, db_payload = _check_database(request)

    llm_ok = True
    llm_payload: dict[str, object] | None = None
    if settings.dice_synthesis_enabled:
        llm_status = await llm_client.check_health()
        llm_ok = llm_status.reachable and llm_status.model_available
        llm_payload = {
            "provider": settings.dice_llm_provider,
            "reachable": llm_status.reachable,
            "model": llm_status.model,
            "modelAvailable": llm_status.model_available,
            **({"error": llm_status.error} if llm_status.error else {}),
        }

    is_ready = db_ok and llm_ok
    content: dict[str, object] = {
        "status": "ready" if is_ready else "not_ready",
        "service": "dice-backend",
        "database": db_payload,
        "timestamp": utc_now_iso(),
    }
    if llm_payload is not None:
        content["llm"] = llm_payload
    return JSONResponse(status_code=200 if is_ready else 503, content=content)
