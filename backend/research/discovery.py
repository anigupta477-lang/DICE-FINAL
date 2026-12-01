"""Tavily search discovery client with strict error mapping and URL filtering."""

from __future__ import annotations

import asyncio
import logging
from urllib.parse import urlsplit

import httpx

from research.config import ResearchConfig
from research.errors import ResearchEngineStageError, redact_secrets
from research.models import DiscoveredSource, DiscoveryCandidate
from research.security import canonicalize_url, validate_url

logger = logging.getLogger(__name__)


def _check_cancelled(cancel_event: asyncio.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise ResearchEngineStageError("CANCELLED")


async def _await_with_cancel(
    coro,
    cancel_event: asyncio.Event | None,
):
    """Run an awaitable while allowing cooperative cancellation via cancel_event."""
    _check_cancelled(cancel_event)
    if cancel_event is None:
        return await coro

    request_task = asyncio.create_task(coro)
    cancel_task = asyncio.create_task(cancel_event.wait())
    try:
        done, _ = await asyncio.wait(
            {request_task, cancel_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if cancel_task in done and cancel_event.is_set():
            request_task.cancel()
            try:
                await request_task
            except asyncio.CancelledError:
                pass
            raise ResearchEngineStageError("CANCELLED")
        return await request_task
    finally:
        if not cancel_task.done():
            cancel_task.cancel()
            try:
                await cancel_task
            except asyncio.CancelledError:
                pass


def _map_status_to_error(status_code: int) -> ResearchEngineStageError:
    if status_code in (401, 403):
        return ResearchEngineStageError("DISCOVERY_AUTH_FAILED")
    if status_code in (432, 433):
        return ResearchEngineStageError("DISCOVERY_QUOTA_EXHAUSTED")
    if status_code == 429:
        return ResearchEngineStageError("DISCOVERY_RATE_LIMITED")
    if status_code in (400, 422):
        return ResearchEngineStageError("DISCOVERY_BAD_REQUEST")
    if status_code >= 500:
        return ResearchEngineStageError("DISCOVERY_NETWORK")
    return ResearchEngineStageError("DISCOVERY_BAD_RESPONSE")


async def discover_sources(
    query: str,
    config: ResearchConfig,
    *,
    max_sources: int = 6,
    cancel_event: asyncio.Event | None = None,
    client: httpx.AsyncClient | None = None,
) -> list[DiscoveredSource]:
    """Discover, validate, deduplicate, and rank up to max_sources (1..6) via Tavily."""
    _check_cancelled(cancel_event)

    if config.tavily_api_key is None:
        raise ResearchEngineStageError("DISCOVERY_NOT_CONFIGURED")

    api_key = config.tavily_api_key.get_secret_value().strip()
    if not api_key:
        raise ResearchEngineStageError("DISCOVERY_NOT_CONFIGURED")

    capped_sources = max(1, min(6, max_sources))
    payload = {
        "query": query,
        "search_depth": "basic",
        "max_results": config.tavily_max_results,
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    try:
        if client is not None:
            response = await _await_with_cancel(
                client.post(
                    config.tavily_base_url,
                    json=payload,
                    headers=headers,
                    timeout=config.tavily_timeout_s,
                ),
                cancel_event,
            )
        else:
            async with httpx.AsyncClient(timeout=config.tavily_timeout_s) as owned_client:
                response = await _await_with_cancel(
                    owned_client.post(
                        config.tavily_base_url,
                        json=payload,
                        headers=headers,
                    ),
                    cancel_event,
                )
    except ResearchEngineStageError:
        raise
    except (httpx.HTTPError, TimeoutError, OSError) as exc:
        logger.warning("Tavily discovery transport failure: %s", redact_secrets(str(exc)))
        raise ResearchEngineStageError("DISCOVERY_NETWORK") from exc

    _check_cancelled(cancel_event)

    if response.status_code != 200:
        raise _map_status_to_error(response.status_code)

    try:
        data = response.json()
    except ValueError as exc:
        raise ResearchEngineStageError("DISCOVERY_BAD_RESPONSE") from exc

    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise ResearchEngineStageError("DISCOVERY_BAD_RESPONSE")

    deduped: dict[str, DiscoveryCandidate] = {}
    for item in data["results"]:
        if not isinstance(item, dict):
            continue
        raw_url = item.get("url")
        if not isinstance(raw_url, str) or not raw_url.strip():
            continue

        # Pre-filter only: an unresolvable candidate stays listed and is denied
        # when it is fetched.
        is_valid, _ = validate_url(
            raw_url, allow_private=config.allow_private_urls, fail_closed_dns=False
        )
        if not is_valid:
            continue

        raw_title = item.get("title")
        title = raw_title.strip() if isinstance(raw_title, str) and raw_title.strip() else raw_url

        raw_score = item.get("score", 0.0)
        try:
            score = float(raw_score)
        except (TypeError, ValueError):
            score = 0.0

        raw_snippet = item.get("content")
        snippet = raw_snippet.strip() if isinstance(raw_snippet, str) and raw_snippet.strip() else None

        domain = (urlsplit(raw_url).hostname or "").lower() or None
        candidate = DiscoveryCandidate(
            url=raw_url,
            title=title,
            domain=domain,
            score=score,
            snippet=snippet,
        )

        canon = canonicalize_url(raw_url)
        existing = deduped.get(canon)
        if existing is None or candidate.score > existing.score:
            deduped[canon] = candidate

    if not deduped:
        raise ResearchEngineStageError("DISCOVERY_EMPTY")

    ranked = sorted(deduped.values(), key=lambda c: c.score, reverse=True)[:capped_sources]
    return [
        DiscoveredSource(
            id=f"src-{idx}",
            url=candidate.url,
            title=candidate.title,
            domain=candidate.domain,
        )
        for idx, candidate in enumerate(ranked, start=1)
    ]
