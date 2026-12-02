"""In-memory real-time observability metrics collector."""

from __future__ import annotations

import asyncio
import hashlib
import math
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Mapping

_SERVICE_NAME = "dice-backend"
_WINDOW_SECONDS = 60
_ACTIVE_WINDOW_SECONDS = 300
_TIMELINE_BUCKETS = 15
_MAX_RECENT_EVENTS = 100
_MAX_STORED_EVENTS = 500
_MAX_LATENCY_SAMPLES = 10_000
_SUBSCRIBER_QUEUE_SIZE = 256

_EXCLUDED_PREFIXES = (
    "/observability",
    "/api/observability",
    "/ws/observability",
)


def should_exclude_path(path: str) -> bool:
    """Return True if path belongs to observability endpoints and must not pollute app metrics."""
    normalized = path.rstrip("/") or "/"
    for prefix in _EXCLUDED_PREFIXES:
        if normalized == prefix or normalized.startswith(f"{prefix}/"):
            return True
    return False


def resolve_device_id(
    headers: Mapping[str, str],
    client_host: str | None = None,
    user_id: str | None = None,
) -> str:
    """Resolve a stable device identifier from X-Device-Id, authenticated user, or host+UA hash."""
    for key, value in headers.items():
        if key.lower() == "x-device-id":
            cleaned = value.strip()
            if cleaned:
                return cleaned[:128]

    if user_id and user_id != "local":
        return user_id

    user_agent = ""
    for key, value in headers.items():
        if key.lower() == "user-agent":
            user_agent = value.strip()
            break

    host = (client_host or "unknown").strip() or "unknown"
    ua_hash = hashlib.sha256(user_agent.encode("utf-8")).hexdigest()[:8]
    return f"{host}:{ua_hash}"


def _utc_iso(ts_wall: float) -> str:
    return datetime.fromtimestamp(ts_wall, tz=UTC).isoformat().replace("+00:00", "Z")


def _minute_iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:00Z")


def _percentile(sorted_values: list[float], pct: float) -> float:
    n = len(sorted_values)
    if n == 0:
        return 0.0
    if n == 1:
        return round(sorted_values[0], 2)
    idx = (pct / 100.0) * (n - 1)
    lo = math.floor(idx)
    hi = math.ceil(idx)
    if lo == hi:
        return round(sorted_values[lo], 2)
    interpolated = sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (idx - lo)
    return round(interpolated, 2)


@dataclass(slots=True)
class _EndpointAggregate:
    key: str
    channel: str
    count: int = 0
    errors: int = 0
    latency_sum: float = 0.0
    latencies: deque[float] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.latencies is None:
            self.latencies = deque(maxlen=2_000)


@dataclass(slots=True)
class _RecordedEntry:
    event: dict[str, Any]
    mono_ts: float
    wall_ts: float
    minute_key: str
    is_error: bool
    latency_ms: float


class ObservabilityCollector:
    """Thread-safe, per-app metrics collector derived 100% from live application activity."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._start_mono = time.monotonic()
        self._next_event_id = 1

        self._total_requests = 0
        self._http_requests = 0
        self._ws_commands = 0
        self._total_errors = 0
        self._errors_by_status: dict[str, int] = {}

        self._latencies: deque[float] = deque(maxlen=_MAX_LATENCY_SAMPLES)
        self._latency_sum = 0.0
        self._latency_count = 0
        self._latency_max = 0.0

        self._events: deque[_RecordedEntry] = deque(maxlen=_MAX_STORED_EVENTS)
        self._minute_buckets: dict[str, dict[str, Any]] = {}
        self._endpoints: dict[tuple[str, str], _EndpointAggregate] = {}

        # Active device tracking
        self._http_devices: dict[str, dict[str, Any]] = {}
        self._ws_sockets: dict[int, dict[str, Any]] = {}
        self._ws_device_counts: dict[str, dict[str, Any]] = {}

        # Live WebSocket subscribers (/ws/observability)
        self._subscribers: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = set()

    def subscribe(self) -> tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]:
        """Register a WebSocket subscriber queue for real-time event pushes."""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=_SUBSCRIBER_QUEUE_SIZE)
        with self._lock:
            self._subscribers.add((loop, queue))
        return loop, queue

    def unsubscribe(self, sub: tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]) -> None:
        """Unregister a WebSocket subscriber queue."""
        with self._lock:
            self._subscribers.discard(sub)

    def _notify_subscribers(self, message: dict[str, Any]) -> None:
        with self._lock:
            subs = list(self._subscribers)
        for loop, queue in subs:
            if loop.is_closed():
                continue
            try:
                loop.call_soon_threadsafe(self._enqueue_nonblocking, queue, message)
            except RuntimeError:
                pass

    @staticmethod
    def _enqueue_nonblocking(queue: asyncio.Queue[dict[str, Any]], message: dict[str, Any]) -> None:
        if queue.full():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            queue.put_nowait(message)
        except asyncio.QueueFull:
            pass

    def record_ws_connect(self, *, socket_id: int, user_id: str, device_id: str) -> None:
        """Record an active WebSocket client connection."""
        now_mono = time.monotonic()
        now_wall = time.time()
        with self._lock:
            self._ws_sockets[socket_id] = {
                "user_id": user_id,
                "device_id": device_id,
                "connected_mono": now_mono,
                "last_seen_wall": now_wall,
            }
            dev = self._ws_device_counts.setdefault(
                device_id,
                {"last_seen_wall": now_wall, "request_count": 0, "user_id": user_id},
            )
            dev["last_seen_wall"] = now_wall
            dev["user_id"] = user_id

    def record_ws_disconnect(self, *, socket_id: int) -> None:
        """Remove a disconnected WebSocket client."""
        with self._lock:
            self._ws_sockets.pop(socket_id, None)

    def record_http(
        self,
        *,
        method: str,
        path: str,
        route: str,
        status_code: int,
        latency_ms: float,
        user_id: str,
        device_id: str,
        error_code: str | None = None,
        job_manager: Any = None,
    ) -> dict[str, Any]:
        """Record an HTTP request and notify live subscribers."""
        is_error = status_code >= 400
        resolved_error_code = error_code or (f"HTTP_{status_code}" if is_error else None)
        endpoint_key = f"{method.upper()} {route or path}"
        event, snapshot = self._record_event(
            channel="http",
            method=method.upper(),
            path=path,
            route=route or path,
            status=status_code,
            is_error=is_error,
            error_code=resolved_error_code,
            latency_ms=latency_ms,
            user_id=user_id,
            device_id=device_id,
            endpoint_key=endpoint_key,
            job_manager=job_manager,
        )
        self._notify_subscribers({"type": "event", "event": event, "metrics": snapshot})
        return event

    def record_ws_command(
        self,
        *,
        command_type: str,
        status: str | int,
        is_error: bool,
        latency_ms: float,
        user_id: str,
        device_id: str,
        socket_id: int | None = None,
        error_code: str | None = None,
        job_manager: Any = None,
    ) -> dict[str, Any]:
        """Record a WebSocket command or error and notify live subscribers."""
        endpoint_key = f"WS {command_type}"
        event, snapshot = self._record_event(
            channel="ws",
            method="WS",
            path="/ws/research",
            route=command_type,
            status=status,
            is_error=is_error,
            error_code=error_code if is_error else None,
            latency_ms=latency_ms,
            user_id=user_id,
            device_id=device_id,
            endpoint_key=endpoint_key,
            socket_id=socket_id,
            job_manager=job_manager,
        )
        self._notify_subscribers({"type": "event", "event": event, "metrics": snapshot})
        return event

    def _record_event(
        self,
        *,
        channel: str,
        method: str,
        path: str,
        route: str,
        status: int | str,
        is_error: bool,
        error_code: str | None,
        latency_ms: float,
        user_id: str,
        device_id: str,
        endpoint_key: str,
        socket_id: int | None = None,
        job_manager: Any = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        now_mono = time.monotonic()
        now_wall = time.time()
        rounded_latency = round(max(0.0, latency_ms), 3)
        minute_key = _minute_iso(datetime.fromtimestamp(now_wall, tz=UTC))

        with self._lock:
            event_id = self._next_event_id
            self._next_event_id += 1

            event = {
                "id": event_id,
                "timestamp": _utc_iso(now_wall),
                "channel": channel,
                "method": method,
                "path": path,
                "route": route,
                "status": status,
                "isError": is_error,
                "errorCode": error_code,
                "latencyMs": rounded_latency,
                "userId": user_id,
                "deviceId": device_id,
            }

            self._total_requests += 1
            if channel == "http":
                self._http_requests += 1
                dev = self._http_devices.setdefault(
                    device_id,
                    {"last_seen_mono": now_mono, "last_seen_wall": now_wall, "request_count": 0},
                )
                dev["last_seen_mono"] = now_mono
                dev["last_seen_wall"] = now_wall
                dev["request_count"] += 1
            else:
                self._ws_commands += 1
                dev = self._ws_device_counts.setdefault(
                    device_id,
                    {"last_seen_wall": now_wall, "request_count": 0, "user_id": user_id},
                )
                dev["last_seen_wall"] = now_wall
                dev["request_count"] += 1
                if socket_id is not None and socket_id in self._ws_sockets:
                    self._ws_sockets[socket_id]["last_seen_wall"] = now_wall

            if is_error:
                self._total_errors += 1
                status_key = str(status)
                self._errors_by_status[status_key] = self._errors_by_status.get(status_key, 0) + 1

            self._latencies.append(rounded_latency)
            self._latency_sum += rounded_latency
            self._latency_count += 1
            if rounded_latency > self._latency_max:
                self._latency_max = rounded_latency

            bucket = self._minute_buckets.setdefault(
                minute_key,
                {"requests": 0, "errors": 0, "latency_sum": 0.0},
            )
            bucket["requests"] += 1
            if is_error:
                bucket["errors"] += 1
            bucket["latency_sum"] += rounded_latency

            # Prune minute buckets older than 30 minutes to keep memory bounded
            if len(self._minute_buckets) > 30:
                oldest_keys = sorted(self._minute_buckets.keys())[:-30]
                for old_k in oldest_keys:
                    self._minute_buckets.pop(old_k, None)

            ep_key = (channel, endpoint_key)
            ep = self._endpoints.get(ep_key)
            if ep is None:
                ep = _EndpointAggregate(key=endpoint_key, channel=channel)
                self._endpoints[ep_key] = ep
            ep.count += 1
            if is_error:
                ep.errors += 1
            ep.latency_sum += rounded_latency
            ep.latencies.append(rounded_latency)

            self._events.append(
                _RecordedEntry(
                    event=event,
                    mono_ts=now_mono,
                    wall_ts=now_wall,
                    minute_key=minute_key,
                    is_error=is_error,
                    latency_ms=rounded_latency,
                )
            )

            snapshot = self._build_snapshot_locked(
                now_mono=now_mono,
                now_wall=now_wall,
                job_manager=job_manager,
            )
        return event, snapshot

    def get_events(self, *, limit: int = 50, errors_only: bool = False) -> dict[str, Any]:
        """Return recorded events (newest first) and totalRecorded count."""
        bounded_limit = max(1, min(limit, _MAX_STORED_EVENTS))
        with self._lock:
            items = [entry.event for entry in reversed(self._events)]
            if errors_only:
                items = [ev for ev in items if ev["isError"]]
            return {
                "events": items[:bounded_limit],
                "totalRecorded": self._total_requests,
            }

    def snapshot(self, *, job_manager: Any = None) -> dict[str, Any]:
        """Build a full MetricsSnapshot from live recorded data."""
        with self._lock:
            return self._build_snapshot_locked(
                now_mono=time.monotonic(),
                now_wall=time.time(),
                job_manager=job_manager,
            )

    def _build_snapshot_locked(
        self,
        *,
        now_mono: float,
        now_wall: float,
        job_manager: Any = None,
    ) -> dict[str, Any]:
        uptime = round(max(0.0, now_mono - self._start_mono), 3)

        # Rolling 60s window
        cutoff_60 = now_mono - _WINDOW_SECONDS
        recent_requests = 0
        recent_errors = 0
        for entry in reversed(self._events):
            if entry.mono_ts < cutoff_60:
                break
            recent_requests += 1
            if entry.is_error:
                recent_errors += 1

        # 15 one-minute timeline buckets up to current minute
        now_dt = datetime.fromtimestamp(now_wall, tz=UTC).replace(second=0, microsecond=0)
        timeline: list[dict[str, Any]] = []
        for offset in range(_TIMELINE_BUCKETS - 1, -1, -1):
            bucket_dt = now_dt - timedelta(minutes=offset)
            m_key = _minute_iso(bucket_dt)
            b = self._minute_buckets.get(m_key)
            if b and b["requests"] > 0:
                avg_lat = round(b["latency_sum"] / b["requests"], 2)
                timeline.append(
                    {
                        "minute": m_key,
                        "requests": b["requests"],
                        "errors": b["errors"],
                        "avgLatencyMs": avg_lat,
                    }
                )
            else:
                timeline.append(
                    {
                        "minute": m_key,
                        "requests": 0,
                        "errors": 0,
                        "avgLatencyMs": 0.0,
                    }
                )

        # Error rates
        error_rate = round((self._total_errors / self._total_requests) * 100.0, 2) if self._total_requests > 0 else 0.0
        recent_error_rate = round((recent_errors / recent_requests) * 100.0, 2) if recent_requests > 0 else 0.0

        # Latency percentiles
        if self._latency_count > 0:
            sorted_lat = sorted(self._latencies)
            avg_ms = round(self._latency_sum / self._latency_count, 2)
            p50_ms = _percentile(sorted_lat, 50)
            p95_ms = _percentile(sorted_lat, 95)
            p99_ms = _percentile(sorted_lat, 99)
            max_ms = round(self._latency_max, 2)
        else:
            avg_ms = p50_ms = p95_ms = p99_ms = max_ms = 0.0

        # Active users / devices (300s HTTP window + live WS connections)
        cutoff_300 = now_mono - _ACTIVE_WINDOW_SECONDS
        stale_http_ids = [
            dev_id for dev_id, info in self._http_devices.items() if info["last_seen_mono"] < cutoff_300
        ]
        for dev_id in stale_http_ids:
            self._http_devices.pop(dev_id, None)

        devices_map: dict[str, dict[str, Any]] = {}
        for dev_id, info in self._http_devices.items():
            devices_map[dev_id] = {
                "id": dev_id,
                "channels": {"http"},
                "last_seen_wall": info["last_seen_wall"],
                "requestCount": info["request_count"],
            }

        connected_ws_clients = len(self._ws_sockets)
        for sock_info in self._ws_sockets.values():
            dev_id = sock_info["device_id"]
            ws_meta = self._ws_device_counts.get(dev_id, {})
            ws_req_count = ws_meta.get("request_count", 0)
            ws_last_seen = max(sock_info["last_seen_wall"], ws_meta.get("last_seen_wall", 0.0))
            if dev_id in devices_map:
                devices_map[dev_id]["channels"].add("ws")
                devices_map[dev_id]["last_seen_wall"] = max(devices_map[dev_id]["last_seen_wall"], ws_last_seen)
                devices_map[dev_id]["requestCount"] += ws_req_count
            else:
                devices_map[dev_id] = {
                    "id": dev_id,
                    "channels": {"ws"},
                    "last_seen_wall": ws_last_seen,
                    "requestCount": ws_req_count,
                }

        # Also reconcile with JobManager._socket_users / _user_connections if present
        if job_manager is not None:
            socket_users = getattr(job_manager, "_socket_users", None)
            if isinstance(socket_users, dict):
                connected_ws_clients = max(connected_ws_clients, len(socket_users))
                for sock, uid in socket_users.items():
                    if id(sock) not in self._ws_sockets:
                        dev_id = uid
                        if dev_id in devices_map:
                            devices_map[dev_id]["channels"].add("ws")
                        else:
                            devices_map[dev_id] = {
                                "id": dev_id,
                                "channels": {"ws"},
                                "last_seen_wall": now_wall,
                                "requestCount": 0,
                            }

        devices_list = [
            {
                "id": d["id"],
                "channels": sorted(d["channels"]),
                "lastSeen": _utc_iso(d["last_seen_wall"]),
                "requestCount": d["requestCount"],
            }
            for d in sorted(devices_map.values(), key=lambda x: x["last_seen_wall"], reverse=True)
        ]

        # Endpoints breakdown
        endpoints_list: list[dict[str, Any]] = []
        for ep in self._endpoints.values():
            ep_sorted = sorted(ep.latencies)
            endpoints_list.append(
                {
                    "key": ep.key,
                    "channel": ep.channel,
                    "count": ep.count,
                    "errors": ep.errors,
                    "errorRatePercent": round((ep.errors / ep.count) * 100.0, 2) if ep.count > 0 else 0.0,
                    "avgLatencyMs": round(ep.latency_sum / ep.count, 2) if ep.count > 0 else 0.0,
                    "p95LatencyMs": _percentile(ep_sorted, 95),
                }
            )
        endpoints_list.sort(key=lambda item: (-item["count"], item["key"]))

        # Recent events (newest first, up to 100)
        recent_events: list[dict[str, Any]] = []
        for entry in reversed(self._events):
            recent_events.append(entry.event)
            if len(recent_events) >= _MAX_RECENT_EVENTS:
                break

        return {
            "service": _SERVICE_NAME,
            "timestamp": _utc_iso(now_wall),
            "uptimeSeconds": uptime,
            "windowSeconds": _WINDOW_SECONDS,
            "traffic": {
                "requestsPerMinute": recent_requests,
                "totalRequests": self._total_requests,
                "httpRequests": self._http_requests,
                "wsCommands": self._ws_commands,
                "timeline": timeline,
            },
            "errors": {
                "totalErrors": self._total_errors,
                "recentErrors": recent_errors,
                "errorRatePercent": error_rate,
                "recentErrorRatePercent": recent_error_rate,
                "byStatus": dict(self._errors_by_status),
            },
            "latency": {
                "avgMs": avg_ms,
                "p50Ms": p50_ms,
                "p95Ms": p95_ms,
                "p99Ms": p99_ms,
                "maxMs": max_ms,
                "sampleCount": self._latency_count,
            },
            "activeUsers": {
                "totalActive": len(devices_list),
                "connectedWsClients": connected_ws_clients,
                "activeHttpDevices": len(self._http_devices),
                "activeWindowSeconds": _ACTIVE_WINDOW_SECONDS,
                "devices": devices_list,
            },
            "endpoints": endpoints_list,
            "recentEvents": recent_events,
        }
