"""Security regression tests for the research browser: SSRF, DNS pinning, redirects, workers.

Most tests drive a real headless Chromium with the strict configuration
(allow_private_urls=False). A fake internet gives public-looking host names and
public IP addresses that are served by local sockets, so the loopback "secret"
servers can prove that nothing ever reached them. Only the tests marked
"secure context" use the test-only allow_private_urls flag, because service
workers exist only on secure origins such as http://127.0.0.1.
"""

from __future__ import annotations

import asyncio
import gzip
import ipaddress
import socket
import ssl
import subprocess
import threading
import time
import traceback
from collections.abc import Callable, Generator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
from pathlib import Path
from typing import Any

import httpcore
import httpx
import pytest
import respx

from research import proxy as proxy_mod
from research import security
from research.browser import ResearchBrowserSession
from research.config import ResearchConfig
from research.engine import run_research
from research.errors import SAFE_MESSAGES, ResearchEngineStageError, format_error
from research.proxy import PinningProxy
from research.security import (
    check_robots_allowed,
    check_url_syntax,
    resolve_host,
    validate_url,
)

PUBLIC_IP = "93.184.216.34"
PUBLIC_IP_WS = "93.184.216.40"
SECRET = "token=SECRET-QUERY-VALUE"

Response = tuple[int, dict[str, str], bytes]


def _html(body: str, title: str = "Test page") -> Response:
    page = f"<!DOCTYPE html><html><head><title>{title}</title></head><body>{body}</body></html>"
    return 200, {"Content-Type": "text/html; charset=utf-8"}, page.encode()


def _redirect(location: str, status: int = 302) -> Response:
    return status, {"Location": location, "Content-Length": "0"}, b""


@dataclass
class Seen:
    method: str
    path: str
    headers: dict[str, str]
    body: bytes


class Site:
    """Threaded HTTP server that records every request."""

    def __init__(self, respond: Callable[[Seen], Response]) -> None:
        self.requests: list[Seen] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _serve(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                seen = Seen(
                    self.command,
                    self.path,
                    {k.lower(): v for k, v in self.headers.items()},
                    self.rfile.read(length) if length else b"",
                )
                outer.requests.append(seen)
                status, headers, body = respond(seen)
                try:
                    self.send_response(status)
                    for name, value in headers.items():
                        self.send_header(name, value)
                    if "Content-Length" not in headers:
                        self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    if self.command != "HEAD":
                        self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            do_GET = do_POST = do_PUT = do_HEAD = do_DELETE = do_PATCH = _serve  # noqa: N815

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port: int = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def paths(self) -> list[str]:
        return [seen.path.split("?", 1)[0] for seen in self.requests]

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


class Recorder:
    """Raw TCP listener counting connections and received bytes."""

    def __init__(self) -> None:
        self.connections = 0
        self.received = 0
        self._server = socket.socket()
        self._server.bind(("127.0.0.1", 0))
        self._server.listen(16)
        self._server.settimeout(0.2)
        self.port: int = self._server.getsockname()[1]
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._server.accept()
            except (TimeoutError, OSError):
                continue
            self.connections += 1
            conn.settimeout(0.3)
            try:
                while data := conn.recv(4096):
                    self.received += len(data)
            except OSError:
                pass
            conn.close()

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)
        self._server.close()


@dataclass
class FakeInternet:
    """DNS and dialing stand-ins: names -> public IPs -> local sockets."""

    records: dict[str, list[list[str]]] = field(default_factory=dict)
    routes: dict[tuple[str, int], int] = field(default_factory=dict)
    lookups: list[str] = field(default_factory=list)
    dials: list[tuple[str, int]] = field(default_factory=list)
    _counters: dict[str, count] = field(default_factory=dict)

    def name(self, host: str, *answers: str | list[str]) -> None:
        """Each lookup returns the next answer; the last one repeats."""
        self.records[host] = [[a] if isinstance(a, str) else list(a) for a in answers]

    def route(self, ip: str, port: int, local_port: int) -> None:
        self.routes[(ip, port)] = local_port

    def getaddrinfo(self, host: Any, port: Any, *args: Any, **kwargs: Any) -> list[Any]:
        self.lookups.append(host)
        if host in self.records:
            answers = self.records[host]
            index = next(self._counters.setdefault(host, count()))
            infos = []
            for ip in answers[min(index, len(answers) - 1)]:
                v6 = ":" in ip
                sockaddr = (ip, port, 0, 0) if v6 else (ip, port)
                infos.append(
                    (socket.AF_INET6 if v6 else socket.AF_INET, socket.SOCK_STREAM, 6, "", sockaddr)
                )
            return infos
        try:
            ipaddress.ip_address(host)
        except ValueError:
            raise socket.gaierror(socket.EAI_NONAME, "no such host") from None
        return _ORIGINAL_GETADDRINFO(host, port, *args, **kwargs)

    def local_port_for(self, host: str, port: int) -> int:
        self.dials.append((host, port))
        try:
            return self.routes[(host, port)]
        except KeyError:
            raise ConnectionRefusedError from None


_ORIGINAL_GETADDRINFO = socket.getaddrinfo
_ORIGINAL_OPEN_CONNECTION = asyncio.open_connection
_ORIGINAL_CONNECT_TCP = httpcore.AnyIOBackend.connect_tcp


@pytest.fixture
def internet(monkeypatch: pytest.MonkeyPatch) -> FakeInternet:
    net = FakeInternet()

    async def open_connection(host: str, port: int, **kwargs: Any) -> Any:
        return await _ORIGINAL_OPEN_CONNECTION("127.0.0.1", net.local_port_for(host, port))

    async def connect_tcp(self: Any, host: str, port: int, *args: Any, **kwargs: Any) -> Any:
        try:
            local = net.local_port_for(host, port)
        except ConnectionRefusedError:
            raise httpcore.ConnectError("refused") from None
        return await _ORIGINAL_CONNECT_TCP(self, "127.0.0.1", local, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", net.getaddrinfo)
    monkeypatch.setattr(proxy_mod, "open_connection", open_connection)
    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", connect_tcp)
    net.name("public.test", PUBLIC_IP)
    net.name("other.test", PUBLIC_IP)
    net.name("internal.test", "10.0.0.5")
    net.name("unreachable.test", "93.184.216.99")
    return net


@pytest.fixture
def make_site() -> Generator[Callable[[Callable[[Seen], Response]], Site], None, None]:
    created: list[Site | Recorder] = []

    def make(respond: Callable[[Seen], Response]) -> Site:
        site = Site(respond)
        created.append(site)
        return site

    yield make
    for item in created:
        item.close()


@pytest.fixture
def secret() -> Generator[Recorder, None, None]:
    """A loopback listener that must never be contacted."""
    recorder = Recorder()
    yield recorder
    recorder.close()


def _config(**overrides: Any) -> ResearchConfig:
    settings: dict[str, Any] = {"headless": True, "page_timeout_s": 10.0}
    settings.update(overrides)
    return ResearchConfig(_env_file=None, **settings)


async def _settle(seconds: float = 0.8) -> None:
    await asyncio.sleep(seconds)


def _assert_safe(exc: BaseException, code: str) -> None:
    """Fixed code and message; no query string, URL, or raw cause attached."""
    assert isinstance(exc, ResearchEngineStageError)
    assert exc.code == code
    assert str(exc) == format_error(code)
    # A logged traceback must not show a raw underlying exception.
    assert exc.__cause__ is None and (exc.__context__ is None or exc.__suppress_context__)
    rendered = "".join(traceback.format_exception_only(exc))
    assert "SECRET" not in rendered and "http://" not in rendered


# ---------------------------------------------------------------------------
# Address policy and DNS (no browser)
# ---------------------------------------------------------------------------

BLOCKED_ADDRESSES = [
    "0.0.0.0", "10.1.2.3", "100.64.0.1", "127.0.0.1", "169.254.169.254", "172.16.0.1",
    "192.0.0.8", "192.0.2.1", "192.168.1.1", "198.18.0.1", "224.0.0.1", "240.0.0.1",
    "255.255.255.255", "::", "::1", "::ffff:8.8.8.8", "::ffff:127.0.0.1", "64:ff9b::808:808",
    "2001::1", "2002:7f00:1::", "fc00::1", "fe80::1", "fec0::1", "ff02::1",
]  # fmt: skip


@pytest.mark.parametrize("address", BLOCKED_ADDRESSES)
def test_every_non_global_address_is_blocked(address: str) -> None:
    assert security._is_disallowed_ip(ipaddress.ip_address(address))
    assert not check_url_syntax(f"http://[{address}]/" if ":" in address else f"http://{address}/")[0]


@pytest.mark.parametrize("address", ["8.8.8.8", PUBLIC_IP, "2606:4700:4700::1111"])
def test_public_addresses_are_allowed(address: str) -> None:
    assert not security._is_disallowed_ip(ipaddress.ip_address(address))


def test_dns_failure_and_unusable_answers_deny(internet: FakeInternet) -> None:
    assert validate_url("http://nxdomain.test/") == (False, "Host name could not be resolved")

    internet.name("empty.test")
    internet.records["empty.test"] = [[]]
    assert validate_url("http://empty.test/")[0] is False

    original = socket.getaddrinfo

    def raising(error: Exception) -> Callable[..., Any]:
        def getaddrinfo(*args: Any, **kwargs: Any) -> Any:
            raise error

        return getaddrinfo

    for error in (OSError("boom"), UnicodeError("bad label"), socket.gaierror(-2, "x")):
        socket.getaddrinfo = raising(error)  # type: ignore[assignment]
        try:
            assert validate_url("http://anything.test/")[0] is False
            assert resolve_host("anything.test", 80) == []
        finally:
            socket.getaddrinfo = original  # type: ignore[assignment]

    # Discovery-only escape hatch: an unresolvable name is kept, a private one never is.
    assert validate_url("http://nxdomain.test/", fail_closed_dns=False)[0] is True
    assert validate_url("http://internal.test/", fail_closed_dns=False)[0] is False


def test_one_bad_answer_rejects_the_whole_host(internet: FakeInternet) -> None:
    for answers in (
        [PUBLIC_IP, "127.0.0.1"],
        [PUBLIC_IP, "::1"],
        [PUBLIC_IP, "::ffff:127.0.0.1"],
        ["2606:4700:4700::1111", "10.0.0.1"],
    ):
        internet.name("mixed.test", answers)
        assert validate_url("http://mixed.test/")[0] is False
        assert resolve_host("mixed.test", 80) == []

    internet.name("dual.test", [PUBLIC_IP, "2606:4700:4700::1111", PUBLIC_IP])
    assert validate_url("http://dual.test/")[0] is True
    assert resolve_host("dual.test", 80) == [PUBLIC_IP, "2606:4700:4700::1111"]
    assert resolve_host("mixed.test", 80, allow_private=True) == ["2606:4700:4700::1111", "10.0.0.1"]


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost/", "http://LOCALHOST./", "http://a.localhost/", "http://x.local/",
        "http://svc.internal/", "http://127.0.0.1/", "http://[::1]/", "http://[::ffff:7f00:1]/",
        "http://user:pw@example.org/", "ftp://example.org/", "file:///etc/passwd", "javascript:1",
        "http://example.org:99999/", "http://exa\nmple.org/", "",
    ],
)  # fmt: skip
def test_syntax_rules_reject(url: str) -> None:
    allowed, reason = check_url_syntax(url)
    assert allowed is False
    assert reason is not None and "127.0.0.1" not in reason and "example.org" not in reason


def test_environment_cannot_enable_private_urls_or_loosen_budgets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in ("ALLOW_PRIVATE_URLS", "allow_private_urls"):
        monkeypatch.setenv(name, "true")
    monkeypatch.setenv("MAX_REDIRECTS", "20")
    monkeypatch.setenv("MAX_RESPONSE_BYTES", "999999999999")
    monkeypatch.setenv("MAX_PAGE_BYTES", "999999999999")
    dotenv = tmp_path / "dotenv"
    dotenv.write_text("ALLOW_PRIVATE_URLS=true\nallow_private_urls=true\nMAX_REDIRECTS=20\n")

    for config in (ResearchConfig(), ResearchConfig(_env_file=str(dotenv))):
        assert config.allow_private_urls is False
        assert config.max_redirects == 5
        assert config.max_response_bytes == 10 * 1024 * 1024
        assert config.max_page_bytes == 100 * 1024 * 1024

    assert ResearchConfig(_env_file=None, allow_private_urls=True).allow_private_urls is True


# ---------------------------------------------------------------------------
# The proxy on its own
# ---------------------------------------------------------------------------


def _client_hello(alpn: list[str]) -> bytes:
    context = ssl.create_default_context()
    context.set_alpn_protocols(alpn)
    incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
    tls = context.wrap_bio(incoming, outgoing, server_hostname="tls.test")
    with pytest.raises(ssl.SSLWantReadError):
        tls.do_handshake()
    return outgoing.read()


async def _talk(proxy: PinningProxy, payload: bytes, *, then: bytes = b"") -> bytes:
    reader, writer = await asyncio.open_connection("127.0.0.1", int(proxy.url.rsplit(":", 1)[1]))
    writer.write(payload)
    await writer.drain()
    first = await asyncio.wait_for(reader.read(4096), 5)
    if then:
        writer.write(then)
        await writer.drain()
        first += await asyncio.wait_for(reader.read(4096), 5)
    writer.close()
    return first


async def test_proxy_refuses_everything_but_pinned_absolute_requests(
    internet: FakeInternet,
) -> None:
    upstream = Recorder()
    internet.route(PUBLIC_IP, 443, upstream.port)
    internet.route(PUBLIC_IP, 80, upstream.port)
    try:
        async with PinningProxy(max_bytes=1_000_000) as proxy:
            # Origin-form requests (a web page poking at the proxy port) get nothing.
            assert await _talk(proxy, b"GET /x HTTP/1.1\r\nHost: public.test\r\n\r\n") == b""
            # Policy refusal of a tunnel is an explicit 403 and nothing is dialled.
            for target in ("127.0.0.1:80", "internal.test:443", "nxdomain.test:443", "localhost:80"):
                reply = await _talk(proxy, f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
                assert reply.startswith(b"HTTP/1.1 403")
            assert internet.dials == []

            connect = b"CONNECT public.test:443 HTTP/1.1\r\nHost: public.test:443\r\n\r\n"
            # Plain-text tunnels (ws://) and TLS without HTTP/2 (wss:// from a worker) are dropped.
            plain = await _talk(proxy, connect, then=b"GET /ws HTTP/1.1\r\nUpgrade: websocket\r\n\r\n")
            http1_only = await _talk(proxy, connect, then=_client_hello(["http/1.1"]))
            assert plain.startswith(b"HTTP/1.1 200") and http1_only.startswith(b"HTTP/1.1 200")
            await asyncio.sleep(0.3)
            assert upstream.received == 0

            # A browser-style ClientHello offering h2 is forwarded unchanged.
            hello = _client_hello(["h2", "http/1.1"])
            await _talk(proxy, connect, then=hello)
            await asyncio.sleep(0.3)
            assert upstream.received == len(hello)
            assert {host for host, _ in internet.dials} == {PUBLIC_IP}
    finally:
        upstream.close()


async def test_proxy_falls_back_across_validated_addresses_and_cleans_headers(
    internet: FakeInternet, make_site: Any
) -> None:
    site = make_site(lambda seen: _html("<p>ok</p>"))
    internet.route(PUBLIC_IP, 80, site.port)  # the IPv6 address has no route and is refused
    internet.name("dual.test", ["2606:4700:4700::1111", PUBLIC_IP])
    request = (
        b"GET http://dual.test/page?x=1 HTTP/1.1\r\nHost: spoofed.test\r\n"
        b"Proxy-Connection: keep-alive\r\nProxy-Authorization: Basic eDp5\r\n"
        b"Upgrade: websocket\r\nConnection: keep-alive, Upgrade\r\nCookie: sid=abc\r\n\r\n"
    )
    async with PinningProxy(max_bytes=1_000_000) as proxy:
        reply = await _talk(proxy, request)
    assert reply.startswith(b"HTTP/1.1 200") or reply.startswith(b"HTTP/1.0 200")
    assert b"Connection: close" in reply
    assert internet.dials == [("2606:4700:4700::1111", 80), (PUBLIC_IP, 80)]
    (seen,) = site.requests
    assert seen.path == "/page?x=1"
    assert seen.headers["host"] == "dual.test" and seen.headers["cookie"] == "sid=abc"
    assert seen.headers["connection"] == "close"
    assert not {"proxy-connection", "proxy-authorization", "upgrade"} & set(seen.headers)


async def test_proxy_close_releases_the_port(internet: FakeInternet) -> None:
    proxy = PinningProxy(max_bytes=1000)
    await proxy.start()
    port = int(proxy.url.rsplit(":", 1)[1])
    await proxy.close()
    with pytest.raises(OSError):
        await asyncio.open_connection("127.0.0.1", port)


# ---------------------------------------------------------------------------
# Real Chromium
# ---------------------------------------------------------------------------


async def test_pages_load_through_the_proxy_and_chromium_never_resolves(
    internet: FakeInternet, make_site: Any
) -> None:
    """Fake names exist only in Python's resolver; loading proves Chromium did not resolve them."""
    def respond(seen: Seen) -> Response:
        path = seen.path.split("?", 1)[0]
        if path == "/start":
            return _redirect("http://other.test/landing?a=1")
        if path == "/landing":
            status, headers, body = _html("<h1>Landed</h1>", "Landing")
            headers["Set-Cookie"] = "sid=abc; Path=/"
            return status, headers, body
        if path == "/gzip":
            _, headers, body = _html("<p>compressed page</p>", "Compressed")
            return 200, {**headers, "Content-Encoding": "gzip"}, gzip.compress(body)
        if path == "/api":
            return 200, {"Content-Type": "text/plain"}, b"ok"
        return _html("<p>hi</p>", "Home")

    site = make_site(respond)
    internet.route(PUBLIC_IP, 80, site.port)

    async with ResearchBrowserSession(_config()) as session:
        opened = await session.open_source("http://public.test/start")
        assert opened.requested_url == "http://public.test/start"
        assert opened.final_url == "http://other.test/landing?a=1"
        assert (opened.title, opened.status_code) == ("Landing", 200)
        assert site.requests[0].headers["host"] == "public.test"
        assert site.requests[1].headers["host"] == "other.test"

        compressed = await session.fetch_page("http://public.test/gzip")
        assert compressed.title == "Compressed" and "compressed page" in compressed.html

        # No method or cookie restrictions: the user's page behaves as in any browser.
        page = session.active_page
        assert page is not None
        results = await page.evaluate(
            """async () => {
                const out = [];
                for (const method of ["GET", "POST", "PUT", "DELETE", "PATCH"]) {
                    const r = await fetch("/api", {method, body: method === "GET" ? undefined : "x=1"});
                    out.push(method + ":" + r.status);
                }
                return out;
            }"""
        )
        assert results == ["GET:200", "POST:200", "PUT:200", "DELETE:200", "PATCH:200"]
        api = [seen for seen in site.requests if seen.path == "/api"]
        assert [seen.method for seen in api] == ["GET", "POST", "PUT", "DELETE", "PATCH"]
        assert all(seen.headers.get("cookie") == "sid=abc" for seen in api)
        assert api[1].body == b"x=1"

    assert {host for host, _ in internet.dials} == {PUBLIC_IP}
    assert all(port == 80 for _, port in internet.dials)


@pytest.mark.parametrize("method", ["open_source", "fetch_page"])
@pytest.mark.parametrize(
    "location",
    [
        "http://127.0.0.1:{secret}/hit?" + SECRET,
        "http://localhost:{secret}/hit",
        "http://[::1]:{secret}/hit",
        "http://2130706433:{secret}/hit",
        "http://internal.test:{secret}/hit",
    ],
)
async def test_redirect_to_private_target_is_rejected(
    internet: FakeInternet, make_site: Any, secret: Recorder, method: str, location: str
) -> None:
    site = make_site(lambda seen: _redirect(location.format(secret=secret.port)))
    internet.route(PUBLIC_IP, 80, site.port)
    for private in ("10.0.0.5",):
        internet.route(private, secret.port, secret.port)

    async with ResearchBrowserSession(_config()) as session:
        with pytest.raises(ResearchEngineStageError) as exc_info:
            await getattr(session, method)(f"http://public.test/go?{SECRET}")
        _assert_safe(exc_info.value, "URL_REJECTED")
        assert session.active_page is None

    await _settle(0.2)
    assert secret.connections == 0
    assert all(host == PUBLIC_IP for host, _ in internet.dials)


async def test_redirect_hop_ceiling_is_strict(internet: FakeInternet, make_site: Any) -> None:
    def respond(seen: Seen) -> Response:
        hop = int(seen.path.rsplit("/", 1)[1])
        return _redirect(f"/chain/{hop - 1}") if hop else _html("<p>end</p>", "End")

    site = make_site(respond)
    internet.route(PUBLIC_IP, 80, site.port)

    async with ResearchBrowserSession(_config(max_redirects=5)) as session:
        ok = await session.open_source("http://public.test/chain/5")
        assert ok.final_url == "http://public.test/chain/0"

        site.requests.clear()
        with pytest.raises(ResearchEngineStageError) as exc_info:
            await session.fetch_page("http://public.test/chain/6")
        _assert_safe(exc_info.value, "URL_REJECTED")
        assert site.paths == [f"/chain/{n}" for n in range(6, 0, -1)]  # /chain/0 never requested

        # Session stays usable afterwards.
        assert (await session.fetch_page("http://public.test/chain/0")).title == "End"


async def test_dns_rebinding_never_reaches_loopback(
    internet: FakeInternet, make_site: Any, secret: Recorder
) -> None:
    # The first lookup (our own pre-check) sees a public address, every later one loopback.
    internet.name("rebind.test", PUBLIC_IP, "127.0.0.1")
    local = make_site(lambda seen: _html("<p>secret</p>"))
    internet.route("127.0.0.1", 80, local.port)

    async with ResearchBrowserSession(_config()) as session:
        with pytest.raises(ResearchEngineStageError) as exc_info:
            await session.open_source(f"http://rebind.test:{secret.port}/x?{SECRET}")
        _assert_safe(exc_info.value, "URL_REJECTED")

    assert secret.connections == 0 and local.requests == []
    assert internet.dials == []


async def test_dns_failure_is_denied_not_attempted(internet: FakeInternet) -> None:
    async with ResearchBrowserSession(_config()) as session:
        for method in (session.open_source, session.fetch_page):
            with pytest.raises(ResearchEngineStageError) as exc_info:
                await method(f"http://nxdomain.test/page?{SECRET}")
            _assert_safe(exc_info.value, "URL_REJECTED")
    assert internet.dials == []


async def test_subresources_frames_and_workers_cannot_reach_private_targets(
    internet: FakeInternet, make_site: Any, secret: Recorder
) -> None:
    port = secret.port
    internet.route("10.0.0.5", port, port)
    page_body = f"""
      <h1>Hostile page</h1>
      <img src="http://127.0.0.1:{port}/img"><script src="http://localhost:{port}/s.js"></script>
      <link rel="stylesheet" href="http://[::1]:{port}/c.css">
      <iframe src="http://internal.test:{port}/"></iframe>
      <iframe src="http://2130706433:{port}/"></iframe>
      <img src="http://public.test/redirect-to-secret">
      <script>
        fetch("http://127.0.0.1:{port}/fetch", {{mode: "no-cors"}}).catch(() => {{}});
        navigator.sendBeacon("http://127.0.0.1:{port}/beacon", "x");
        new Worker(URL.createObjectURL(new Blob(
          ['fetch("http://127.0.0.1:{port}/worker", {{mode: "no-cors"}}).catch(() => {{}})'])));
        const open = window.open("http://127.0.0.1:{port}/popup");
      </script>"""

    def respond(seen: Seen) -> Response:
        if seen.path == "/redirect-to-secret":
            return _redirect(f"http://127.0.0.1:{port}/via-redirect")
        return _html(page_body, "Hostile") if seen.path == "/" else _html("<p>x</p>", "Other")

    site = make_site(respond)
    internet.route(PUBLIC_IP, 80, site.port)

    async with ResearchBrowserSession(_config()) as session:
        opened = await session.open_source("http://public.test/")
        assert (opened.title, opened.status_code) == ("Hostile", 200)  # blocked subresources are not fatal
        await _settle()

        # A refused subresource must not relabel a later, unrelated failure (COR-5, REL-6).
        with pytest.raises(ResearchEngineStageError) as exc_info:
            await session.open_source("http://unreachable.test/")
        _assert_safe(exc_info.value, "NAV_FAILED")

    assert secret.connections == 0
    assert all(host == PUBLIC_IP or host == "93.184.216.99" for host, _ in internet.dials)


async def test_service_workers_are_blocked(make_site: Any) -> None:
    """Secure context (loopback) with the test-only flag; sw.js must never even be requested."""
    site = make_site(lambda seen: _html("<p>sw</p>", "SW") if seen.path == "/" else (200, {"Content-Type": "text/javascript"}, b""))

    async with ResearchBrowserSession(_config(allow_private_urls=True)) as session:
        await session.open_source(f"http://127.0.0.1:{site.port}/")
        page = session.active_page
        assert page is not None
        assert await page.evaluate("window.isSecureContext") is True
        await page.evaluate("navigator.serviceWorker.register('/sw.js').catch(() => null)")
        await page.evaluate(
            "ServiceWorkerContainer.prototype.register.call(navigator.serviceWorker, '/sw.js').catch(() => null)"
        )
        await _settle(0.5)
        assert await page.evaluate("navigator.serviceWorker.getRegistrations().then(r => r.length)") == 0
        assert await page.evaluate("navigator.serviceWorker.controller") is None
    assert "/sw.js" not in site.paths


async def test_websockets_from_pages_and_workers_are_blocked(
    internet: FakeInternet, make_site: Any, secret: Recorder
) -> None:
    ws_host = Recorder()
    internet.name("ws.test", PUBLIC_IP_WS)
    for port in (80, 443):
        internet.route(PUBLIC_IP_WS, port, ws_host.port)

    worker_js = (
        "const done = []; for (const url of ['ws://ws.test/s', 'wss://ws.test/s', 'ws://127.0.0.1:%d/s']) {"
        " const ws = new WebSocket(url); ws.onerror = ws.onclose = () => { done.push(url); postMessage(done.length); }; }"
    ) % secret.port

    def respond(seen: Seen) -> Response:
        if seen.path == "/worker.js":
            return 200, {"Content-Type": "text/javascript"}, worker_js.encode()
        return _html(
            """<script>
              window.result = {page: "pending", worker: 0};
              const ws = new WebSocket("ws://ws.test/page");
              ws.onopen = () => result.page = "OPEN";
              ws.onclose = () => { if (result.page === "pending") result.page = "closed"; };
              new Worker("/worker.js").onmessage = e => result.worker = e.data;
            </script>""",
            "WS",
        )

    site = make_site(respond)
    internet.route(PUBLIC_IP, 80, site.port)

    try:
        async with ResearchBrowserSession(_config()) as session:
            await session.open_source("http://public.test/")
            page = session.active_page
            assert page is not None
            await page.wait_for_function("result.page !== 'pending' && result.worker >= 3", timeout=8000)
            assert await page.evaluate("result.page") == "closed"
        assert ws_host.received == 0
        assert secret.connections == 0
    finally:
        ws_host.close()


async def test_webrtc_sends_no_udp_around_the_proxy(internet: FakeInternet, make_site: Any) -> None:
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.bind(("127.0.0.1", 0))
    udp.settimeout(0.2)
    port = udp.getsockname()[1]
    site = make_site(
        lambda seen: _html(
            f"""<script>(async () => {{
              const pc = new RTCPeerConnection({{iceServers: [{{urls: "stun:127.0.0.1:{port}"}}]}});
              pc.createDataChannel("x");
              await pc.setLocalDescription(await pc.createOffer());
            }})();</script>"""
        )
    )
    internet.route(PUBLIC_IP, 80, site.port)
    try:
        async with ResearchBrowserSession(_config()) as session:
            await session.open_source("http://public.test/")
            await _settle(2.0)
        packets = 0
        try:
            while udp.recvfrom(2048):
                packets += 1
        except TimeoutError:
            pass
        assert packets == 0
    finally:
        udp.close()


async def test_document_and_page_budgets(internet: FakeInternet, make_site: Any) -> None:
    big = b"<html><head><title>Big</title></head><body>" + b"<p>abcdefgh</p>" * 100_000 + b"</body></html>"
    bomb = gzip.compress(b"<html><body>" + b"A" * 30_000_000)

    def respond(seen: Seen) -> Response:
        path = seen.path.split("?", 1)[0]
        if path == "/big":
            return 200, {"Content-Type": "text/html"}, big
        if path == "/bomb":
            return 200, {"Content-Type": "text/html", "Content-Encoding": "gzip"}, bomb
        return _html("<p>small</p>", "Small")

    site = make_site(respond)
    internet.route(PUBLIC_IP, 80, site.port)

    # Decoded size of one document, including a decompression bomb with a tiny wire size.
    async with ResearchBrowserSession(_config(max_response_bytes=300_000, page_timeout_s=15.0)) as session:
        for path in ("/big", "/bomb"):
            for method in (session.open_source, session.fetch_page):
                started = time.monotonic()
                with pytest.raises(ResearchEngineStageError) as exc_info:
                    await method(f"http://public.test{path}?{SECRET}")
                _assert_safe(exc_info.value, "NAV_FAILED")
                assert time.monotonic() - started < 10  # cut off early, not by the timeout
        assert (await session.fetch_page("http://public.test/small")).title == "Small"

    # Bytes received from the network for one navigation.
    async with ResearchBrowserSession(_config(max_page_bytes=200_000)) as session:
        with pytest.raises(ResearchEngineStageError) as exc_info:
            await session.fetch_page("http://public.test/big")
        _assert_safe(exc_info.value, "NAV_FAILED")
        assert (await session.fetch_page("http://public.test/small")).title == "Small"  # budget resets


async def test_time_budget_covers_the_whole_navigation(internet: FakeInternet, make_site: Any) -> None:
    def respond(seen: Seen) -> Response:
        if seen.path == "/stall":
            time.sleep(4)
        return _html("<p>late</p>", "Late")

    site = make_site(respond)
    internet.route(PUBLIC_IP, 80, site.port)

    async with ResearchBrowserSession(_config(page_timeout_s=1.0)) as session:
        started = time.monotonic()
        with pytest.raises(ResearchEngineStageError) as exc_info:
            await session.fetch_page("http://public.test/stall")
        _assert_safe(exc_info.value, "NAV_TIMEOUT")
        assert time.monotonic() - started < 3.5


async def test_tls_certificates_are_still_verified(
    internet: FakeInternet, tmp_path: Path
) -> None:
    key, cert = tmp_path / "key.pem", tmp_path / "cert.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key),
         "-out", str(cert), "-days", "1", "-subj", "/CN=secure.test"],
        check=True, capture_output=True,
    )  # fmt: skip
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    sni: list[str | None] = []
    context.sni_callback = lambda sock, name, ctx: sni.append(name)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)
    listener.settimeout(0.2)
    stop = threading.Event()

    def serve() -> None:
        while not stop.is_set():
            try:
                conn, _ = listener.accept()
            except (TimeoutError, OSError):
                continue
            try:
                context.wrap_socket(conn, server_side=True).close()
            except (ssl.SSLError, OSError):
                conn.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    internet.name("secure.test", PUBLIC_IP)
    internet.route(PUBLIC_IP, 443, listener.getsockname()[1])
    try:
        async with ResearchBrowserSession(_config()) as session:
            with pytest.raises(ResearchEngineStageError) as exc_info:
                await session.open_source(f"https://secure.test/?{SECRET}")
            _assert_safe(exc_info.value, "NAV_FAILED")
        assert "secure.test" in sni  # the handshake reached the server and Chromium rejected the certificate
    finally:
        stop.set()
        thread.join(timeout=5)
        listener.close()


async def test_downloads_stay_disabled(internet: FakeInternet, make_site: Any) -> None:
    site = make_site(
        lambda seen: (200, {"Content-Type": "application/octet-stream", "Content-Disposition": "attachment; filename=x.bin"}, b"binary")
    )
    internet.route(PUBLIC_IP, 80, site.port)
    async with ResearchBrowserSession(_config()) as session:
        with pytest.raises(ResearchEngineStageError) as exc_info:
            await session.fetch_page(f"http://public.test/file?{SECRET}")
        _assert_safe(exc_info.value, "NAV_FAILED")


async def test_session_close_stops_the_proxy(internet: FakeInternet) -> None:
    session = ResearchBrowserSession(_config())
    await session.__aenter__()
    assert session._proxy is not None
    port = int(session._proxy.url.rsplit(":", 1)[1])
    await session.close()
    with pytest.raises(OSError):
        await asyncio.open_connection("127.0.0.1", port)


# ---------------------------------------------------------------------------
# robots.txt and the engine
# ---------------------------------------------------------------------------


async def test_robots_fetch_is_pinned_validated_and_bounded(
    internet: FakeInternet, make_site: Any, secret: Recorder
) -> None:
    junk = b"User-agent: *\nDisallow: /private/\n" + b"# padding\n" * 200_000

    def respond(seen: Seen) -> Response:
        host = seen.headers["host"]
        if host == "redirect.test":
            return _redirect(f"http://127.0.0.1:{secret.port}/robots.txt")
        return 200, {"Content-Type": "text/plain"}, junk

    site = make_site(respond)
    internet.route(PUBLIC_IP, 80, site.port)
    internet.name("redirect.test", PUBLIC_IP)

    assert await check_robots_allowed("http://public.test/private/x") is False
    assert await check_robots_allowed("http://public.test/open/x") is True
    assert {host for host, _ in internet.dials} == {PUBLIC_IP}  # pinned: the IP, never the name

    # Redirects are not followed, private and rebinding targets are never contacted.
    internet.name("rebind.test", PUBLIC_IP, "127.0.0.1")
    for url in (
        "http://redirect.test/private/x",
        f"http://127.0.0.1:{secret.port}/private/x",
        f"http://internal.test:{secret.port}/private/x",
        f"http://rebind.test:{secret.port}/private/x",
    ):
        assert await check_robots_allowed(url) is True  # fail-open; fetching the page is refused instead
    assert secret.connections == 0


async def test_engine_skips_unsafe_sources_with_fixed_messages(
    internet: FakeInternet, make_site: Any, secret: Recorder
) -> None:
    article = (
        "<article><h1>Quantum error correction</h1>"
        + "".join(
            f"<p>Quantum error correction suppresses logical error rates, observation {i}, "
            "using surface codes and repeated syndrome extraction cycles on many qubits.</p>"
            for i in range(6)
        )
        + "</article>"
    )

    def respond(seen: Seen) -> Response:
        if seen.path.startswith("/robots.txt"):
            return 404, {}, b""
        if seen.path.startswith("/evil"):
            return _redirect(f"http://127.0.0.1:{secret.port}/hit?{SECRET}")
        return _html(article, "Article")

    site = make_site(respond)
    internet.route(PUBLIC_IP, 80, site.port)
    sources = [
        {"url": f"http://public.test/evil?{SECRET}", "title": "Evil", "score": 0.9},
        {"url": f"http://public.test/good?{SECRET}", "title": "Good", "score": 0.8},
    ]
    with respx.mock(assert_all_mocked=False) as router:
        router.post("https://api.tavily.com/search").mock(
            return_value=httpx.Response(200, json={"results": sources})
        )
        result = await run_research(
            "quantum error correction",
            config=_config(tavily_api_key="tvly-test-key", inter_source_delay_ms=0),
        )

    assert [s.status for s in result.sources_processed] == ["skipped", "completed"]
    assert result.processing_errors[0].message == format_error("URL_REJECTED")
    assert "SECRET" not in result.processing_errors[0].message
    assert secret.connections == 0


def test_safe_messages_never_embed_request_data() -> None:
    for code, message in SAFE_MESSAGES.items():
        assert "http" not in message.lower() and "?" not in message, code
