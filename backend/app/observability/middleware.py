"""Pure ASGI middleware for HTTP request/error/latency observability."""

from __future__ import annotations

import time
from typing import Any

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.observability.collector import resolve_device_id, should_exclude_path


class ObservabilityMiddleware:
    """ASGI middleware that records HTTP request metrics into app.state.observability.

    Excludes:
    - /observability, /api/observability/*, and /ws/observability so dashboard polling
      never pollutes application metrics.
    - CORS OPTIONS preflight requests so browser preflights do not skew traffic counts.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "/")
        method = str(scope.get("method", "GET")).upper()

        if method == "OPTIONS" or should_exclude_path(path):
            await self.app(scope, receive, send)
            return

        app = scope.get("app")
        state = getattr(app, "state", None)
        collector = getattr(state, "observability", None) if state is not None else None
        if collector is None:
            await self.app(scope, receive, send)
            return

        job_manager = getattr(state, "job_manager", None) if state is not None else None
        headers = Headers(scope=scope)
        client = scope.get("client")
        client_host = client[0] if isinstance(client, (tuple, list)) and client else None

        status_code = 500
        response_started = False
        start_perf = time.perf_counter()

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code, response_started
            if message["type"] == "http.response.start":
                response_started = True
                status_code = int(message.get("status", 200))
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception as exc:
            latency_ms = (time.perf_counter() - start_perf) * 1000.0
            route_obj: Any = scope.get("route")
            route_path = getattr(route_obj, "path", None) or path
            user_id = self._resolve_user_id(scope)
            device_id = resolve_device_id(headers, client_host=client_host, user_id=user_id)
            collector.record_http(
                method=method,
                path=path,
                route=route_path,
                status_code=500 if not response_started else status_code,
                latency_ms=latency_ms,
                user_id=user_id,
                device_id=device_id,
                error_code=type(exc).__name__,
                job_manager=job_manager,
            )
            raise

        latency_ms = (time.perf_counter() - start_perf) * 1000.0
        route_obj = scope.get("route")
        route_path = getattr(route_obj, "path", None) or path
        user_id = self._resolve_user_id(scope)
        device_id = resolve_device_id(headers, client_host=client_host, user_id=user_id)
        collector.record_http(
            method=method,
            path=path,
            route=route_path,
            status_code=status_code,
            latency_ms=latency_ms,
            user_id=user_id,
            device_id=device_id,
            job_manager=job_manager,
        )

    @staticmethod
    def _resolve_user_id(scope: Scope) -> str:
        state_dict = scope.get("state")
        if isinstance(state_dict, dict):
            uid = state_dict.get("user_id")
            if isinstance(uid, str) and uid.strip():
                return uid.strip()
        return "local"
