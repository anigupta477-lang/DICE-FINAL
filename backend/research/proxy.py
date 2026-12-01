"""Loopback egress proxy that validates and pins every outbound connection.

Chromium sends all of its traffic through this in-process proxy, which lives and
dies with the browser session. The proxy is the only component that resolves host names: it
rejects the host unless every resolved address is allowed, then connects to
exactly those addresses. Every redirect hop, subresource, frame, popup and
worker request therefore passes the same check, and a DNS answer cannot change
between validation and connection.

HTTP methods, cookies, bodies and compression are deliberately left untouched.
HTTPS is tunnelled, so TLS (including certificate and host name verification),
cookie rules and the same-origin policy stay inside Chromium. The user interacts
with the live page (CAPTCHA, consent, highlighting), and restricting methods or
rewriting cookies would break such flows without narrowing where traffic can go.

A tunnel is relayed only if it starts with a TLS
ClientHello that offers HTTP/2. Chromium offers only HTTP/1.1 for ``wss://`` and
sends plain text for ``ws://``, so this also stops WebSockets opened by workers,
which Playwright's page-level WebSocket routing does not see.

Nothing is logged: errors raised here can carry host names or URLs.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine, Iterable
from types import TracebackType
from typing import Any
from urllib.parse import urlsplit

from research.security import is_disallowed_host, resolve_host

# Dial function. It only ever receives an already validated IP address.
open_connection = asyncio.open_connection

_HEAD_LIMIT = 256 * 1024
_CHUNK = 64 * 1024
_DNS_TIMEOUT_S = 10.0
_CONNECT_TIMEOUT_S = 5.0
_IDLE_TIMEOUT_S = 120.0
_CLIENT_HELLO_LIMIT = 64 * 1024
_REPLACED_REQUEST_HEADERS = frozenset(
    {
        b"host",
        b"connection",
        b"keep-alive",
        b"proxy-authorization",
        b"proxy-connection",
        b"upgrade",
    }
)


class _Drop(Exception):
    """Abandon the current proxy connection."""


def _authority(url: str) -> tuple[str, int] | None:
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return None
    host = (parsed.hostname or "").rstrip(".").lower()
    if not host:
        return None
    return host, port or (443 if parsed.scheme in ("https", "wss") else 80)


def _alpn_protocols(hello: bytes) -> list[bytes]:
    """Return the ALPN protocol names from a TLS ClientHello body."""
    pos = 2 + 32  # legacy version and random
    pos += 1 + hello[pos]  # session id
    pos += 2 + int.from_bytes(hello[pos : pos + 2])  # cipher suites
    pos += 1 + hello[pos]  # compression methods
    end = pos + 2 + int.from_bytes(hello[pos : pos + 2])
    pos += 2
    while pos + 4 <= end:
        kind = int.from_bytes(hello[pos : pos + 2])
        size = int.from_bytes(hello[pos + 2 : pos + 4])
        pos += 4
        if kind == 16:  # application_layer_protocol_negotiation
            names: list[bytes] = []
            cursor = pos + 2
            while cursor < pos + size:
                length = hello[cursor]
                names.append(hello[cursor + 1 : cursor + 1 + length])
                cursor += 1 + length
            return names
        pos += size
    return []


async def _read_h2_client_hello(reader: asyncio.StreamReader) -> bytes | None:
    """Return the raw bytes of a ClientHello offering HTTP/2, otherwise None."""
    raw = b""
    handshake = b""
    while True:
        header = await reader.readexactly(5)
        if header[0] != 0x16 or header[1] != 0x03:
            return None
        body = await reader.readexactly(int.from_bytes(header[3:5]))
        raw += header + body
        handshake += body
        if not body or len(raw) > _CLIENT_HELLO_LIMIT:
            return None
        if len(handshake) >= 4:
            needed = 4 + int.from_bytes(handshake[1:4])
            if handshake[0] != 0x01 or needed > _CLIENT_HELLO_LIMIT:
                return None
            if len(handshake) >= needed:
                break
    return raw if b"h2" in _alpn_protocols(handshake[4:needed]) else None


class PinningProxy:
    """Forward proxy bound to 127.0.0.1 that connects only to validated addresses."""

    def __init__(
        self,
        *,
        max_bytes: int,
        allow_private: bool = False,
        on_budget_exceeded: Callable[[], None] | None = None,
    ) -> None:
        self._max_bytes = max_bytes
        self._on_budget_exceeded = on_budget_exceeded
        self._allow_private = allow_private
        self._server: asyncio.Server | None = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self._clients: set[asyncio.StreamWriter] = set()
        self._rejected: set[tuple[str, int]] = set()
        self._received = 0

    @property
    def url(self) -> str:
        if self._server is None:
            raise RuntimeError("proxy is not running")
        return f"http://127.0.0.1:{self._server.sockets[0].getsockname()[1]}"

    @property
    def budget_exceeded(self) -> bool:
        return self._received > self._max_bytes

    def reset_budget(self) -> None:
        """Start a new response-size budget (one per top-level navigation)."""
        self._received = 0

    def begin_navigation(self) -> None:
        """Reset the budget and forget earlier rejections."""
        self._rejected.clear()
        self.reset_budget()

    def rejected_any(self, urls: Iterable[str]) -> bool:
        """Return True if policy refused a connection for any of these URLs."""
        return any(_authority(url) in self._rejected for url in urls)

    async def start(self) -> None:
        self._server = await asyncio.start_server(
            self._serve, "127.0.0.1", 0, limit=_HEAD_LIMIT
        )

    async def close(self) -> None:
        """Stop listening and drop every open connection."""
        server, self._server = self._server, None
        if server is None:
            return
        server.close()
        for writer in list(self._clients):
            writer.transport.abort()
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        try:
            await asyncio.wait_for(server.wait_closed(), timeout=5.0)
        except TimeoutError:
            pass

    async def __aenter__(self) -> PinningProxy:
        await self.start()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()

    async def _serve(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        self._clients.add(writer)
        try:
            head = await asyncio.wait_for(
                reader.readuntil(b"\r\n\r\n"), timeout=_IDLE_TIMEOUT_S
            )
            request_line, *headers = head[:-4].split(b"\r\n")
            method, target, _version = request_line.split(b" ")
            if self.budget_exceeded:
                raise _Drop
            if method == b"CONNECT":
                await self._tunnel(target.decode("ascii"), reader, writer)
            else:
                await self._forward(
                    method, target.decode("latin-1"), headers, reader, writer
                )
        except (asyncio.CancelledError, Exception):
            # Top of a connection task: close quietly and never log request data.
            pass
        finally:
            writer.close()
            self._clients.discard(writer)
            if task is not None:
                self._tasks.discard(task)

    async def _dial(
        self, host: str, port: int
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """Resolve once, validate every address, and connect to one of them."""
        host = host.rstrip(".").lower()
        addresses: list[str] = []
        if self._allow_private or not is_disallowed_host(host):
            try:
                addresses = await asyncio.wait_for(
                    asyncio.to_thread(
                        resolve_host, host, port, allow_private=self._allow_private
                    ),
                    timeout=_DNS_TIMEOUT_S,
                )
            except TimeoutError:
                addresses = []
        if not addresses:
            self._rejected.add((host, port))
            raise _Drop
        for address in addresses:
            try:
                return await asyncio.wait_for(
                    open_connection(address, port), timeout=_CONNECT_TIMEOUT_S
                )
            except OSError:  # includes TimeoutError
                continue
        raise _Drop

    async def _tunnel(
        self,
        target: str,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        parsed = urlsplit(f"//{target}")
        if not parsed.hostname or not parsed.port:
            raise _Drop
        try:
            upstream_reader, upstream = await self._dial(parsed.hostname, parsed.port)
        except _Drop:
            writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            raise
        try:
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await writer.drain()
            hello = await asyncio.wait_for(
                _read_h2_client_hello(reader), timeout=_IDLE_TIMEOUT_S
            )
            if hello is None:
                raise _Drop
            upstream.write(hello)
            activity = [asyncio.get_running_loop().time()]
            await self._relay(
                self._pipe(reader, upstream, activity),
                self._pipe(upstream_reader, writer, activity, counted=True),
                activity,
            )
        finally:
            upstream.close()

    async def _forward(
        self,
        method: bytes,
        target: str,
        headers: list[bytes],
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        """Relay one plain-HTTP request; each request is validated on its own."""
        parsed = urlsplit(target)
        if parsed.scheme != "http" or not parsed.hostname or "@" in parsed.netloc:
            raise _Drop
        kept: list[bytes] = []
        body_length = 0
        for line in headers:
            name, _, value = line.partition(b":")
            name = name.strip().lower()
            if name == b"transfer-encoding":
                raise _Drop
            if name == b"content-length":
                body_length = int(value)
            if name not in _REPLACED_REQUEST_HEADERS:
                kept.append(line)

        upstream_reader, upstream = await self._dial(parsed.hostname, parsed.port or 80)
        try:
            path = target[target.index("//") + 2 + len(parsed.netloc) :]
            if not path.startswith("/"):
                path = f"/{path}"
            head = [
                method + b" " + path.encode("latin-1") + b" HTTP/1.1",
                b"Host: " + parsed.netloc.encode("latin-1"),
                b"Connection: close",
                *kept,
            ]
            upstream.write(b"\r\n".join(head) + b"\r\n\r\n")
            activity = [asyncio.get_running_loop().time()]

            async def send_body() -> None:
                remaining = body_length
                while remaining > 0:
                    chunk = await reader.read(min(_CHUNK, remaining))
                    if not chunk:
                        return
                    activity[0] = asyncio.get_running_loop().time()
                    remaining -= len(chunk)
                    upstream.write(chunk)
                    await upstream.drain()
                # Returns when the browser hangs up. A second request is never
                # forwarded on this connection.
                await reader.read(1)

            async def send_response() -> None:
                while True:
                    status_line = await upstream_reader.readuntil(b"\n")
                    parts = status_line.split()
                    if len(parts) < 2 or not parts[0].startswith(b"HTTP/"):
                        raise _Drop
                    if not parts[1].startswith(b"1"):
                        break
                    if parts[1] == b"101":
                        raise _Drop
                    while (await upstream_reader.readuntil(b"\n")).strip():
                        pass  # discard the interim response headers
                writer.write(
                    status_line + b"Connection: close\r\nProxy-Connection: close\r\n"
                )
                await self._pipe(upstream_reader, writer, activity, counted=True)

            await self._relay(send_body(), send_response(), activity)
        finally:
            upstream.close()

    async def _pipe(
        self,
        source: asyncio.StreamReader,
        sink: asyncio.StreamWriter,
        activity: list[float],
        *,
        counted: bool = False,
    ) -> None:
        while chunk := await source.read(_CHUNK):
            activity[0] = asyncio.get_running_loop().time()
            if counted:
                was_exceeded = self.budget_exceeded
                self._received += len(chunk)
                if self.budget_exceeded:
                    if not was_exceeded and self._on_budget_exceeded is not None:
                        self._on_budget_exceeded()
                    # Reset instead of closing so a cut-off body is not taken as complete.
                    sink.transport.abort()
                    return
            sink.write(chunk)
            await sink.drain()

    async def _relay(
        self,
        upload: Coroutine[Any, Any, None],
        download: Coroutine[Any, Any, None],
        activity: list[float],
    ) -> None:
        """Run both directions until one ends or both stay idle too long."""
        tasks = {asyncio.create_task(upload), asyncio.create_task(download)}
        try:
            while True:
                done, _ = await asyncio.wait(
                    tasks, timeout=_IDLE_TIMEOUT_S, return_when=asyncio.FIRST_COMPLETED
                )
                idle = asyncio.get_running_loop().time() - activity[0]
                if done or idle >= _IDLE_TIMEOUT_S:
                    return
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
