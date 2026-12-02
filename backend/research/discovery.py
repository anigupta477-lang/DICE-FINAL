"""Tavily search discovery client with strict error mapping and URL filtering."""

from __future__ import annotations

import asyncio
import logging
import re
from difflib import SequenceMatcher
from urllib.parse import urlsplit

import httpx

from research.config import ResearchConfig
from research.errors import ResearchEngineStageError, redact_secrets
from research.query import normalize_query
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


_RETRY_BACKOFF_S = 0.5
_DOC_HOST_BOOST = 0.1
_PRODUCT_HOST_BOOST = 0.3
_TITLE_SIMILARITY = 0.92
_STOPWORDS = frozenset(
    "the and for how what does why when where which with that this from into about best way "
    "use using work works latest recent new vs and are can will should".split()
)
_RETRY_AFTER_CAP_S = 2.0
_RETRYABLE_STATUSES = frozenset({429, 502, 503, 504})
_GENERIC_LABELS = frozenset(
    {
        "www", "com", "org", "net", "io", "dev", "app", "co", "docs", "developer", "developers",
        "news", "learn", "blog", "support", "help", "en", "wiki", "medium", "github",
    }
)
_SECOND_LEVEL_TLDS = frozenset({"co", "com", "org", "net", "gov", "edu", "ac"})


def _registrable_label(domain: str) -> str:
    """Name label of the registrable domain (``tauri`` for v2.tauri.app, ``bbc`` for www.bbc.co.uk)."""
    labels = domain.split(".")
    if len(labels) < 2:
        return domain
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in _SECOND_LEVEL_TLDS:
        return labels[-3]
    return labels[-2]


def _registrable_domain(domain: str | None) -> str:
    if not domain:
        return ""
    labels = domain.split(".")
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in _SECOND_LEVEL_TLDS:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def _query_tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", text.lower()) if len(t) >= 3 and t not in _STOPWORDS}


def _doc_boost(url: str, domain: str | None, tokens: set[str]) -> float:
    """Small score boost for official docs: product-matching domain or known doc hosts."""
    if not domain:
        return 0.0
    boost = 0.0
    reg = _registrable_label(domain)
    # Only the registrable-domain label counts; subdomains (news., learn.) never do.
    labels = [part for part in [reg, *reg.split("-")] if part not in _GENERIC_LABELS]
    if domain == "github.com":
        parts = [p for p in urlsplit(url).path.lower().split("/") if p]
        if parts and parts[0] in tokens:
            boost += _PRODUCT_HOST_BOOST
    elif any(lbl in tokens for lbl in labels):
        boost += _PRODUCT_HOST_BOOST
    if (
        domain.startswith(("docs.", "developer.", "developers."))
        or domain.endswith(".readthedocs.io")
    ):
        boost += _DOC_HOST_BOOST
    return boost


def _title_key(title: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", title.lower()))


def _number_tokens(key: str) -> frozenset[str]:
    return frozenset(t for t in key.split() if any(c.isdigit() for c in t))


def _drop_near_duplicate_titles(ranked: list[DiscoveryCandidate]) -> list[DiscoveryCandidate]:
    """Drop near-identical titles within one registrable domain; version/number differences are kept."""
    kept: list[DiscoveryCandidate] = []
    seen: list[tuple[str, str, frozenset[str]]] = []
    for cand in ranked:
        key = _title_key(cand.title)
        reg = _registrable_domain(cand.domain)
        nums = _number_tokens(key)
        if key and any(
            r == reg
            and n == nums
            and (key == k or SequenceMatcher(None, key, k).ratio() >= _TITLE_SIMILARITY)
            for r, k, n in seen
        ):
            continue
        kept.append(cand)
        seen.append((reg, key, nums))
    return kept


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
    normalized = normalize_query(query)
    logger.debug("Discovery query normalized: %r -> %r", query, normalized.text)
    payload: dict[str, object] = {
        "query": normalized.text,
        "search_depth": "basic",
        "max_results": config.tavily_max_results,
    }
    if normalized.recency != "none":
        payload["time_range"] = normalized.recency
    if normalized.topic == "news":
        payload["topic"] = "news"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    async def _post_once(http: httpx.AsyncClient, body: dict[str, object]) -> httpx.Response:
        return await _await_with_cancel(
            http.post(
                config.tavily_base_url,
                json=body,
                headers=headers,
                timeout=config.tavily_timeout_s,
            ),
            cancel_event,
        )

    def _retry_delay(response: httpx.Response) -> float:
        raw = response.headers.get("retry-after", "").strip()
        try:
            return min(max(float(raw), 0.0), _RETRY_AFTER_CAP_S)
        except ValueError:
            return _RETRY_BACKOFF_S

    async def _attempt(http: httpx.AsyncClient, body: dict[str, object]) -> httpx.Response:
        """One request, plus one retry only on 429/502/503/504 (never on timeouts: quota)."""
        try:
            response = await _post_once(http, body)
        except ResearchEngineStageError:
            raise
        except (httpx.HTTPError, TimeoutError, OSError) as exc:
            logger.warning("Tavily discovery transport failure: %s", redact_secrets(str(exc)))
            raise ResearchEngineStageError("DISCOVERY_NETWORK") from exc
        if response.status_code not in _RETRYABLE_STATUSES:
            return response
        await asyncio.sleep(_retry_delay(response))
        _check_cancelled(cancel_event)
        try:
            return await _post_once(http, body)
        except ResearchEngineStageError:
            raise
        except (httpx.HTTPError, TimeoutError, OSError) as exc:
            logger.warning("Tavily discovery transport failure: %s", redact_secrets(str(exc)))
            raise ResearchEngineStageError("DISCOVERY_NETWORK") from exc

    tokens = _query_tokens(normalized.text)

    async def _search(http: httpx.AsyncClient, body: dict[str, object]) -> dict[str, DiscoveryCandidate]:
        response = await _attempt(http, body)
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
                score=score + _doc_boost(raw_url, domain, tokens),
                snippet=snippet,
            )

            canon = canonicalize_url(raw_url)
            existing = deduped.get(canon)
            if existing is None or candidate.score > existing.score:
                deduped[canon] = candidate

        return deduped

    async def _run(body: dict[str, object]) -> dict[str, DiscoveryCandidate]:
        # No keyless fallback provider is a dependency (requirements: httpx only), so
        # quota/rate-limit/network failures surface as their mapped error codes.
        if client is not None:
            return await _search(client, body)
        async with httpx.AsyncClient(timeout=config.tavily_timeout_s) as owned_client:
            return await _search(owned_client, body)

    deduped = await _run(payload)
    if not deduped and ("time_range" in payload or "topic" in payload):
        # Recency filters can over-constrain Tavily; retry once unfiltered.
        relaxed = {k: v for k, v in payload.items() if k not in ("time_range", "topic")}
        deduped = await _run(relaxed)
    if not deduped:
        raise ResearchEngineStageError("DISCOVERY_EMPTY")

    ranked = sorted(deduped.values(), key=lambda c: c.score, reverse=True)
    ranked = _drop_near_duplicate_titles(ranked)[:capped_sources]
    return [
        DiscoveredSource(
            id=f"src-{idx}",
            url=candidate.url,
            title=candidate.title,
            domain=candidate.domain,
        )
        for idx, candidate in enumerate(ranked, start=1)
    ]
