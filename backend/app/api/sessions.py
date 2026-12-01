"""Read-only saved research session endpoints (list and load)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from app.api.origins import get_allowed_origins
from app.auth.jwt import AuthenticatedUser, get_current_user
from app.storage.session_store import (
    SessionCorruptError,
    SessionInvalidIdError,
    SessionNotFoundError,
)

router = APIRouter(prefix="/api/sessions", tags=["sessions"])

_MAX_LIST_LIMIT = 200


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"code": code, "message": message})


def _origin_forbidden(request: Request) -> JSONResponse | None:
    """Reject browser requests from origins that are not the DICE app."""
    origin = request.headers.get("origin")
    allowed = get_allowed_origins(getattr(request.app.state, "settings", None))
    if origin is not None and origin not in allowed:
        return _error(403, "ORIGIN_NOT_ALLOWED", "Origin not allowed.")
    return None


@router.get("")
async def list_sessions(
    request: Request,
    limit: int = 50,
    user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    blocked = _origin_forbidden(request)
    if blocked is not None:
        return blocked
    bounded = max(1, min(limit, _MAX_LIST_LIMIT))
    store = request.app.state.session_store
    return JSONResponse(
        status_code=200,
        content={"sessions": store.list_sessions(limit=bounded, user_id=user.user_id)},
    )


@router.get("/{session_id}")
async def get_session(
    request: Request,
    session_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    blocked = _origin_forbidden(request)
    if blocked is not None:
        return blocked
    store = request.app.state.session_store
    try:
        payload = store.load_session(session_id, user_id=user.user_id)
    except SessionInvalidIdError:
        return _error(400, "INVALID_SESSION_ID", "Invalid session id.")
    except SessionNotFoundError:
        return _error(404, "SESSION_NOT_FOUND", "Session not found.")
    except SessionCorruptError:
        return _error(422, "SESSION_CORRUPT", "Saved session could not be read.")
    return JSONResponse(status_code=200, content=payload)
