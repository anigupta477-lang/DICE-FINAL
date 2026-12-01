"""SSRF URL validation, canonicalization, and robots.txt policy enforcement."""

from __future__ import annotations

import inspect
import ipaddress
import socket
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import httpx

_DISALLOWED_HOST_SUFFIXES = (".localhost", ".local", ".internal")
_ROBOTS_USER_AGENT = "DICE-Research"


def _is_disallowed_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True if the IP is private, loopback, link-local, reserved, multicast, or unspecified."""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        if _is_disallowed_ip(ip.ipv4_mapped):
            return True
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def validate_url(url: str, *, allow_private: bool = False) -> tuple[bool, str | None]:
    """Validate a URL against scheme, credential, host, port, and SSRF IP rules."""
    if not isinstance(url, str) or not url.strip():
        return False, "URL is empty"

    if any(ch in url for ch in ("\r", "\n", "\t", "\x00")):
        return False, "URL contains control characters"

    try:
        parsed = urlsplit(url.strip())
    except ValueError:
        return False, "URL could not be parsed"

    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        return False, f"Unsupported URL scheme: {scheme or 'none'}"

    if parsed.username is not None or parsed.password is not None:
        return False, "Embedded credentials in URL are not allowed"

    try:
        port = parsed.port
    except ValueError:
        return False, "Invalid URL port"

    if port is not None and (port < 1 or port > 65535):
        return False, "URL port out of range"

    raw_host = parsed.hostname
    if not raw_host:
        return False, "URL is missing a host"

    host = raw_host.rstrip(".").lower()
    if not host:
        return False, "URL host is empty"

    if allow_private:
        return True, None

    if host == "localhost" or host.endswith(_DISALLOWED_HOST_SUFFIXES):
        return False, f"Disallowed local/internal host: {host}"

    # Check literal IP addresses directly.
    try:
        ip = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        ip = None

    if ip is not None:
        if _is_disallowed_ip(ip):
            return False, f"Disallowed IP address: {host}"
        return True, None

    # Resolve DNS and reject if any resolved address is private/internal.
    lookup_port = port if port is not None else (443 if scheme == "https" else 80)
    try:
        addr_info = socket.getaddrinfo(host, lookup_port, type=socket.SOCK_STREAM)
    except OSError:
        # Do not reject on transient/offline DNS errors; network fetch will handle unresolvable hosts.
        return True, None

    for _, _, _, _, sockaddr in addr_info:
        if not sockaddr:
            continue
        ip_str = str(sockaddr[0]).split("%", 1)[0]
        try:
            resolved_ip = ipaddress.ip_address(ip_str)
        except ValueError:
            continue
        if _is_disallowed_ip(resolved_ip):
            return False, f"Host resolves to disallowed IP address: {ip_str}"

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


async def check_robots_allowed(
    url: str,
    *,
    client: Any = None,
    timeout_s: float = 5.0,
) -> bool:
    """Check robots.txt for url. Fail-open on 404/timeout/network errors; fail-closed on disallow."""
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
        else:
            async with httpx.AsyncClient(
                timeout=timeout_s,
                follow_redirects=False,
                headers={"User-Agent": _ROBOTS_USER_AGENT},
            ) as temp_client:
                response = await temp_client.get(robots_url)
    except (httpx.HTTPError, TimeoutError, OSError):
        return True

    if response.status_code != 200:
        return True

    parser = RobotFileParser()
    parser.set_url(robots_url)
    parser.parse(response.text.splitlines())
    return bool(parser.can_fetch(_ROBOTS_USER_AGENT, url))
