"""SSRF URL validation, canonicalization, and robots.txt policy enforcement."""

from __future__ import annotations

import asyncio
import inspect
import ipaddress
import socket
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import httpcore
import httpx

_DISALLOWED_HOST_SUFFIXES = (".localhost", ".local", ".internal")
_ROBOTS_USER_AGENT = "DICE-Research"
_ROBOTS_MAX_BYTES = 512 * 1024


# Special-purpose ranges that some Python versions still report as global, or
# that embed another (possibly private) address.
_NON_GLOBAL_NETWORKS = tuple(
    ipaddress.ip_network(cidr)
    for cidr in (
        "100.64.0.0/10",  # carrier-grade NAT
        "192.0.0.0/24",  # IETF protocol assignments
        "192.88.99.0/24",  # 6to4 relay anycast
        "64:ff9b::/96",  # NAT64
        "64:ff9b:1::/48",  # local-use NAT64
        "2001::/23",  # IETF protocol assignments, including Teredo
        "2002::/16",  # 6to4
        "3fff::/20",  # documentation
        "5f00::/16",  # segment routing
        "fec0::/10",  # deprecated site-local
    )
)


def _is_disallowed_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True unless the address is an ordinary globally routable unicast address."""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return True
    return bool(
        not ip.is_global
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
        or any(ip in network for network in _NON_GLOBAL_NETWORKS)
    )


def _parse_ip(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError:
        return None


def is_disallowed_host(host: str) -> bool:
    """Reject local host names and disallowed literal IP addresses without using DNS."""
    host = host.rstrip(".").lower()
    if not host or host == "localhost" or host.endswith(_DISALLOWED_HOST_SUFFIXES):
        return True
    ip = _parse_ip(host)
    return ip is not None and _is_disallowed_ip(ip)


def _lookup(
    host: str, port: int
) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address] | None:
    """Return every A and AAAA address of host, or None if resolution is unusable."""
    try:
        addr_info = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, ValueError):  # ValueError covers IDNA encoding errors
        return None
    addresses = []
    for entry in addr_info:
        ip = _parse_ip(str(entry[4][0])) if entry[4] else None
        if ip is None:
            return None
        addresses.append(ip)
    return addresses or None


def resolve_host(host: str, port: int, *, allow_private: bool = False) -> list[str]:
    """Return the addresses that may be connected to; an empty list means deny.

    One disallowed address rejects the whole host. Resolution failures deny.
    """
    addresses = _lookup(host, port)
    if addresses is None:
        return []
    if not allow_private and any(_is_disallowed_ip(ip) for ip in addresses):
        return []
    return list(dict.fromkeys(str(ip) for ip in addresses))


def check_url_syntax(url: str, *, allow_private: bool = False) -> tuple[bool, str | None]:
    """Apply the scheme, credential, host, port, and literal IP rules without DNS."""
    if not isinstance(url, str) or not url.strip():
        return False, "URL is empty"

    if any(ch in url for ch in ("\r", "\n", "\t", "\x00")):
        return False, "URL contains control characters"

    try:
        parsed = urlsplit(url.strip())
    except ValueError:
        return False, "URL could not be parsed"

    if parsed.scheme.lower() not in {"http", "https"}:
        return False, "Unsupported URL scheme"

    if parsed.username is not None or parsed.password is not None:
        return False, "Embedded credentials in URL are not allowed"

    try:
        port = parsed.port
    except ValueError:
        return False, "Invalid URL port"

    if port is not None and (port < 1 or port > 65535):
        return False, "URL port out of range"

    host = (parsed.hostname or "").rstrip(".").lower()
    if not host:
        return False, "URL is missing a host"

    if not allow_private and is_disallowed_host(host):
        return False, "Disallowed local, internal, or non-global host"

    return True, None


def validate_url(
    url: str,
    *,
    allow_private: bool = False,
    fail_closed_dns: bool = True,
) -> tuple[bool, str | None]:
    """Validate a URL against the syntax rules and the addresses its host resolves to.

    fail_closed_dns=False is only for filtering search results before anything is
    fetched. Connections are always made by the pinning proxy, which resolves
    again and always denies on resolution failure.
    """
    allowed, reason = check_url_syntax(url, allow_private=allow_private)
    if not allowed or allow_private:
        return allowed, reason

    parsed = urlsplit(url.strip())
    host = (parsed.hostname or "").rstrip(".").lower()
    if _parse_ip(host) is not None:
        return True, None  # literal addresses were already checked

    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    addresses = _lookup(host, port)
    if addresses is None:
        if fail_closed_dns:
            return False, "Host name could not be resolved"
        return True, None
    if any(_is_disallowed_ip(ip) for ip in addresses):
        return False, "Host resolves to a disallowed IP address"
    return True, None


def canonicalize_url(url: str) -> str:
    """Normalize a URL for deduplication while preserving semantic query parameters."""
    parsed = urlsplit(url.strip())
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").rstrip(".").lower()
    if ":" in host and not host.startswith("["):
        host_part = f"[{host}]"
    else:
        host_part = host

    try:
        port = parsed.port
    except ValueError:
        port = None

    if port is not None and not (
        (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    ):
        netloc = f"{host_part}:{port}"
    else:
        netloc = host_part

    path = parsed.path or "/"
    if len(path) > 1:
        path = path.rstrip("/") or "/"

    query_items = sorted(parse_qsl(parsed.query, keep_blank_values=True))
    query = urlencode(query_items)

    return urlunsplit((scheme, netloc, path, query, ""))


class _PinnedBackend(httpcore.AsyncNetworkBackend):
    """Connect only to addresses validated at connection time, with a fallback across them."""

    def __init__(self, allow_private: bool) -> None:
        self._allow_private = allow_private
        self._inner = httpcore.AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        host = host.rstrip(".").lower()
        addresses: list[str] = []
        if self._allow_private or not is_disallowed_host(host):
            addresses = await asyncio.to_thread(
                resolve_host, host, port, allow_private=self._allow_private
            )
        if not addresses:
            raise httpcore.ConnectError("target refused by network policy")
        failure: Exception | None = None
        for address in addresses:
            try:
                # TLS still verifies the host name of the URL, not this address.
                return await self._inner.connect_tcp(
                    address, port, timeout, local_address, socket_options
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                failure = exc
        assert failure is not None
        raise failure

    async def connect_unix_socket(self, *args: Any, **kwargs: Any) -> Any:
        raise httpcore.ConnectError("unix sockets are not allowed")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class _PinnedStream(httpx.AsyncByteStream):
    def __init__(self, inner: Any) -> None:
        self._inner = inner

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for chunk in self._inner:
            yield chunk

    async def aclose(self) -> None:
        await self._inner.aclose()


class _PinnedTransport(httpx.AsyncBaseTransport):
    """httpx transport whose connections are validated and pinned (no proxies, no env)."""

    def __init__(self, allow_private: bool) -> None:
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=httpx.create_ssl_context(),
            max_connections=2,
            network_backend=_PinnedBackend(allow_private),
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        core_request = httpcore.Request(
            method=request.method,
            url=httpcore.URL(
                scheme=request.url.raw_scheme,
                host=request.url.raw_host,
                port=request.url.port,
                target=request.url.raw_path,
            ),
            headers=request.headers.raw,
            content=request.stream,
            extensions=request.extensions,
        )
        core = await self._pool.handle_async_request(core_request)
        return httpx.Response(
            status_code=core.status,
            headers=core.headers,
            stream=_PinnedStream(core.stream),
            extensions=core.extensions,
        )

    async def aclose(self) -> None:
        await self._pool.aclose()


async def _fetch_robots(
    robots_url: str, *, allow_private: bool, timeout_s: float
) -> tuple[int, str]:
    """GET robots.txt over pinned connections, without redirects and size-capped."""
    async with (
        httpx.AsyncClient(
            transport=_PinnedTransport(allow_private),
            timeout=timeout_s,
            follow_redirects=False,
            headers={"User-Agent": _ROBOTS_USER_AGENT},
        ) as client,
        client.stream("GET", robots_url) as response,
    ):
        body = bytearray()
        if response.status_code == 200:
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) >= _ROBOTS_MAX_BYTES:
                    break
        text = bytes(body[:_ROBOTS_MAX_BYTES]).decode("utf-8", errors="replace")
        return response.status_code, text


async def check_robots_allowed(
    url: str,
    *,
    client: Any = None,
    timeout_s: float = 5.0,
    allow_private: bool = False,
) -> bool:
    """Check robots.txt for url. Fail-open on 404/timeout/network errors; fail-closed on disallow.

    Without a client the connection is validated and pinned at socket level. A
    caller that passes its own client is responsible for that client's egress.
    A refused target counts as a network error here; fetching the page itself
    is then refused by the same policy.
    """
    try:
        parsed = urlsplit(url)
    except ValueError:
        return True

    if not parsed.scheme or not parsed.netloc:
        return True

    robots_url = f"{parsed.scheme.lower()}://{parsed.netloc}/robots.txt"

    try:
        if client is not None:
            result = client.get(robots_url, timeout=timeout_s)
            response = await result if inspect.isawaitable(result) else result
            status_code = response.status_code
            text = response.text if status_code == 200 else ""
        else:
            status_code, text = await asyncio.wait_for(
                _fetch_robots(
                    robots_url, allow_private=allow_private, timeout_s=timeout_s
                ),
                timeout=timeout_s,
            )
    except Exception:
        # Any failure to obtain robots.txt (network, TLS, policy, protocol) fails open.
        return True

    if status_code != 200:
        return True

    parser = RobotFileParser()
    parser.set_url(robots_url)
    parser.parse(text.splitlines())
    return bool(parser.can_fetch(_ROBOTS_USER_AGENT, url))
