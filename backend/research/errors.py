"""Structured error codes, user-safe error formatting, and secret redaction."""

from __future__ import annotations

import re
from typing import Final, Literal

ErrorCode = Literal[
    "DISCOVERY_NOT_CONFIGURED",
    "DISCOVERY_AUTH_FAILED",
    "DISCOVERY_QUOTA_EXHAUSTED",
    "DISCOVERY_RATE_LIMITED",
    "DISCOVERY_NETWORK",
    "DISCOVERY_BAD_REQUEST",
    "DISCOVERY_EMPTY",
    "DISCOVERY_BAD_RESPONSE",
    "BROWSER_LAUNCH_FAILED",
    "BROWSER_CRASHED",
    "NAV_TIMEOUT",
    "NAV_FAILED",
    "URL_REJECTED",
    "EXTRACTION_EMPTY",
    "CAPTCHA_DETECTED",
    "LOGIN_REQUIRED",
    "ROBOTS_DENIED",
    "NON_HTML",
    "EMPTY_SELECTION",
    "NO_ACTIVE_PAGE",
    "CANCELLED",
]

SAFE_MESSAGES: Final[dict[str, str]] = {
    "DISCOVERY_NOT_CONFIGURED": "Search discovery is not configured.",
    "DISCOVERY_AUTH_FAILED": "Search discovery authentication failed.",
    "DISCOVERY_QUOTA_EXHAUSTED": "Search discovery quota has been exhausted.",
    "DISCOVERY_RATE_LIMITED": "Search discovery rate limit was reached.",
    "DISCOVERY_NETWORK": "Search discovery request failed due to a network or upstream error.",
    "DISCOVERY_BAD_REQUEST": "Search discovery request was rejected as invalid.",
    "DISCOVERY_EMPTY": "Search discovery returned no usable sources.",
    "DISCOVERY_BAD_RESPONSE": "Search discovery returned an unreadable response.",
    "BROWSER_LAUNCH_FAILED": "Browser failed to launch for source retrieval.",
    "BROWSER_CRASHED": "Browser session terminated unexpectedly.",
    "NAV_TIMEOUT": "Timed out while loading the source page.",
    "NAV_FAILED": "Failed to navigate to the source page.",
    "URL_REJECTED": "Source URL was rejected by security policy.",
    "EXTRACTION_EMPTY": "No readable content could be extracted from the source.",
    "CAPTCHA_DETECTED": "Source is gated behind a CAPTCHA or bot challenge.",
    "LOGIN_REQUIRED": "Source requires authentication or login.",
    "ROBOTS_DENIED": "Source disallows automated access via robots.txt.",
    "NON_HTML": "Source did not return an HTML document.",
    "EMPTY_SELECTION": "No text is currently selected in the browser.",
    "NO_ACTIVE_PAGE": "No active browser page is open for review.",
    "CANCELLED": "Research task was cancelled.",
}

_BEARER_RE = re.compile(r"Bearer\s+\S+", re.IGNORECASE)
_TAVILY_KEY_RE = re.compile(r"tvly-[A-Za-z0-9._-]+")


def format_error(code: str) -> str:
    """Format a structured error code with its fixed user-safe message."""
    if code not in SAFE_MESSAGES:
        raise ValueError(f"Unknown research error code: {code}")
    return f"{code}: {SAFE_MESSAGES[code]}"


def redact_secrets(text: str) -> str:
    """Strip Tavily API keys (tvly-*) and Bearer tokens from arbitrary text."""
    if not text:
        return text
    redacted = _BEARER_RE.sub("[REDACTED]", text)
    redacted = _TAVILY_KEY_RE.sub("[REDACTED]", redacted)
    return redacted


class ResearchEngineStageError(Exception):
    """Internal structured exception carrying a safe ErrorCode."""

    def __init__(self, code: ErrorCode) -> None:
        self.code: ErrorCode = code
        super().__init__(format_error(code))
