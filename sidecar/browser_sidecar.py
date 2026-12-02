"""Local-only Playwright browser sidecar for human-in-the-loop source review."""

from __future__ import annotations

import asyncio
import hmac
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

# Ensure backend/ is importable so we reuse research.* and app.models.research directly.
_BACKEND_DIR = Path(__file__).resolve().parent.parent / "backend"
if _BACKEND_DIR.is_dir() and str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from research.browser import ResearchBrowserSession  # noqa: E402
from research.config import ResearchConfig  # noqa: E402
from research.errors import SAFE_MESSAGES, ResearchEngineStageError  # noqa: E402
from research.security import validate_url  # noqa: E402

ALLOWED_ORIGINS = [
    "http://localhost:1420",
    "http://127.0.0.1:1420",
    "tauri://localhost",
    "http://tauri.localhost",
    "https://tauri.localhost",
]

_ERROR_STATUS_CODES: dict[str, int] = {
    "URL_REJECTED": 400,
    "EMPTY_SELECTION": 422,
    "NO_ACTIVE_PAGE": 409,
    "NAV_TIMEOUT": 504,
    "BROWSER_LAUNCH_FAILED": 503,
    "BROWSER_CRASHED": 503,
    "NAV_FAILED": 502,
    "CANCELLED": 499,
}


class OpenBrowserRequest(BaseModel):
    """Request payload for opening or navigating to a URL."""

    url: str


class SidecarRuntime:
    """Holds the single managed ResearchBrowserSession and its concurrency lock."""

    def __init__(self) -> None:
        self.session: ResearchBrowserSession | None = None
        self.lock = asyncio.Lock()

    @property
    def browser_active(self) -> bool:
        return self.session is not None

    async def _close_session_unlocked(self) -> None:
        if self.session is not None:
            try:
                await self.session.close()
            finally:
                self.session = None

    async def close_session(self) -> None:
        async with self.lock:
            await self._close_session_unlocked()


def _error_response(code: str, message: str | None = None, status_code: int | None = None) -> JSONResponse:
    resolved_status = status_code or _ERROR_STATUS_CODES.get(code, 500)
    resolved_message = message or SAFE_MESSAGES.get(code, "Sidecar browser operation failed.")
    return JSONResponse(
        status_code=resolved_status,
        content={"code": code, "message": resolved_message},
    )


def _make_config() -> ResearchConfig:
    return ResearchConfig(headless=False)


def create_app() -> FastAPI:
    """Create and configure the local-only FastAPI browser sidecar application."""
    runtime = SidecarRuntime()

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI):
        app_instance.state.runtime = runtime
        try:
            yield
        finally:
            await runtime.close_session()

    app_instance = FastAPI(
        title="DICE Browser Sidecar",
        version="0.1.0",
        lifespan=lifespan,
    )
    app_instance.state.runtime = runtime

    app_instance.add_middleware(
        CORSMiddleware,
        allow_origins=ALLOWED_ORIGINS,
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "X-Sidecar-Token"],
    )

    @app_instance.middleware("http")
    async def verify_sidecar_token(request: Request, call_next: Any):
        if request.method != "OPTIONS" and request.url.path.startswith("/browser/"):
            expected_token = os.environ.get("DICE_SIDECAR_TOKEN", "")
            if expected_token:
                provided_token = request.headers.get("X-Sidecar-Token", "")
                if not provided_token or not hmac.compare_digest(provided_token, expected_token):
                    return _error_response(
                        "UNAUTHORIZED",
                        "Invalid or missing X-Sidecar-Token header.",
                        status_code=401,
                    )
        return await call_next(request)

    @app_instance.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "healthy",
            "service": "dice-browser-sidecar",
            "browserActive": runtime.browser_active,
        }

    @app_instance.post("/browser/open")
    async def browser_open(payload: OpenBrowserRequest):
        config = _make_config()
        allowed, _ = await asyncio.to_thread(
            validate_url, payload.url, allow_private=config.allow_private_urls
        )
        if not allowed:
            return _error_response("URL_REJECTED")

        async with runtime.lock:
            created_here: ResearchBrowserSession | None = None
            try:
                if runtime.session is None:
                    session = ResearchBrowserSession(config)
                    try:
                        await session.__aenter__()
                    except BaseException:
                        try:
                            await session.close()
                        except Exception:
                            pass
                        raise
                    runtime.session = session
                    created_here = session

                opened = await runtime.session.open_source(payload.url)
                return {
                    "requestedUrl": opened.requested_url,
                    "finalUrl": opened.final_url,
                    "title": opened.title,
                    "statusCode": opened.status_code,
                }
            except ResearchEngineStageError as exc:
                if exc.code in {"BROWSER_CRASHED", "BROWSER_LAUNCH_FAILED"}:
                    await runtime._close_session_unlocked()
                return _error_response(exc.code)
            except Exception:
                if created_here is not None and runtime.session is created_here:
                    try:
                        await runtime._close_session_unlocked()
                    except Exception:
                        pass
                return _error_response("NAV_FAILED")

    @app_instance.post("/browser/capture-selection")
    async def browser_capture_selection():
        async with runtime.lock:
            if runtime.session is None:
                return _error_response("NO_ACTIVE_PAGE")

            try:
                captured = await runtime.session.capture_selection()
                return {
                    "passage": captured.passage,
                    "startOffset": captured.start_offset,
                    "endOffset": captured.end_offset,
                    "headingPath": captured.heading_path,
                }
            except ResearchEngineStageError as exc:
                if exc.code == "BROWSER_CRASHED":
                    await runtime._close_session_unlocked()
                return _error_response(exc.code)
            except Exception:
                return _error_response("NAV_FAILED")

    @app_instance.post("/browser/close")
    async def browser_close() -> dict[str, Any]:
        await runtime.close_session()
        return {"status": "closed", "browserActive": False}

    return app_instance


app = create_app()


def main() -> None:
    port = int(os.environ.get("DICE_SIDECAR_PORT", "8765"))
    uvicorn.run(app, host="127.0.0.1", port=port)


if __name__ == "__main__":
    main()
