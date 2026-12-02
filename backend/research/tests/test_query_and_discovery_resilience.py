"""Tests for query normalization, discovery retry, doc-host boost, and title dedupe."""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from research import discovery
from research.config import ResearchConfig
from research.discovery import _doc_boost, _query_tokens, discover_sources
from research.errors import ResearchEngineStageError
from research.query import normalize_query

URL = "https://api.tavily.com/search"


def _cfg() -> ResearchConfig:
    return ResearchConfig(_env_file=None, tavily_api_key="tvly-test")


@pytest.fixture(autouse=True)
def _fast_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(discovery, "_RETRY_BACKOFF_S", 0.0)


@pytest.mark.parametrize(
    ("raw", "text"),
    [
        ("uh what's the best way to learn rust", "what's the best way to learn rust"),
        ("hey dice, can you tell me how tokio works please", "how tokio works"),
        ("Um, you know, rust lifetimes, I mean", "rust lifetimes"),
        ("how do I wait for locks", "how do I wait for locks"),
        ("  how   does\tgit rebase work ", "how does git rebase work"),
        ("like, explain borrow checker", "explain borrow checker"),
        ("ER wait times in US hospitals", "ER wait times in US hospitals"),
        ("how long is the er wait, um", "how long is the er wait"),
        ("wait times for the um clinic", "wait times for the um clinic"),
        ("Hey Dice, can you ER wait times please", "ER wait times"),
        ("UM wait times", "UM wait times"),
    ],
)
def test_filler_stripped_meaning_kept(raw: str, text: str) -> None:
    assert normalize_query(raw).text == text


def test_empty_fallback() -> None:
    assert normalize_query("uh um").text == "uh um"
    assert normalize_query("please").text == "please"
    assert normalize_query("   ").text == ""  # nothing to fall back to


@pytest.mark.parametrize(
    ("raw", "recency"),
    [
        ("latest Rust 2026 edition changes", "year"),
        ("recent changes in node", "year"),
        ("news about openai today", "week"),
        ("what did openai announce", "none"),
        ("what was announced at wwdc", "week"),
        ("what shipped this week in react", "week"),
        ("changes this month in node", "month"),
        ("how does Tauri v2 handle multi-window IPC?", "none"),
    ],
)
def test_recency(raw: str, recency: str) -> None:
    n = normalize_query(raw)
    assert n.recency == recency
    explicit_news = any(w in raw.lower() for w in ("news", "today", "this week", "announced"))
    assert n.topic == ("news" if explicit_news else "general")


async def test_payload_uses_normalized_query_and_time_range() -> None:
    with respx.mock:
        route = respx.post(URL).mock(
            return_value=httpx.Response(200, json={"results": [{"url": "https://a.example.com/x", "title": "A"}]})
        )
        await discover_sources("uh latest rust news", _cfg())
    body = json.loads(route.calls[0].request.content)
    assert body["query"] == "latest rust news"
    assert body["topic"] == "news" and body["time_range"] == "week"


async def test_latest_general_query_sends_time_range_only() -> None:
    with respx.mock:
        route = respx.post(URL).mock(
            return_value=httpx.Response(200, json={"results": [{"url": "https://a.example.com/x", "title": "A"}]})
        )
        await discover_sources("latest Rust 2026 edition changes", _cfg())
    body = json.loads(route.calls[0].request.content)
    assert body["time_range"] == "year" and "topic" not in body


async def test_no_time_params_for_plain_query() -> None:
    with respx.mock:
        route = respx.post(URL).mock(
            return_value=httpx.Response(200, json={"results": [{"url": "https://a.example.com/x", "title": "A"}]})
        )
        await discover_sources("how does tokio work", _cfg())
    body = json.loads(route.calls[0].request.content)
    assert "topic" not in body and "time_range" not in body


@pytest.mark.parametrize("status", [429, 502, 503, 504])
async def test_retry_once_then_success(status: int) -> None:
    ok = httpx.Response(200, json={"results": [{"url": "https://a.example.com/x", "title": "A"}]})
    with respx.mock:
        route = respx.post(URL).mock(side_effect=[httpx.Response(status), ok])
        out = await discover_sources("tokio", _cfg())
    assert route.call_count == 2 and len(out) == 1


async def test_timeout_not_retried() -> None:
    with respx.mock:
        route = respx.post(URL).mock(side_effect=httpx.ConnectTimeout("t"))
        with pytest.raises(ResearchEngineStageError) as ei:
            await discover_sources("tokio", _cfg())
    assert ei.value.code == "DISCOVERY_NETWORK" and route.call_count == 1


@pytest.mark.parametrize("status", [500, 501, 505])
async def test_other_5xx_not_retried(status: int) -> None:
    with respx.mock:
        route = respx.post(URL).mock(return_value=httpx.Response(status))
        with pytest.raises(ResearchEngineStageError) as ei:
            await discover_sources("tokio", _cfg())
    assert ei.value.code == "DISCOVERY_NETWORK" and route.call_count == 1


@pytest.mark.parametrize(
    ("header", "expected"),
    [({"Retry-After": "1"}, 1.0), ({"Retry-After": "120"}, 2.0), ({"Retry-After": "x"}, 0.0), ({}, 0.0)],
)
async def test_retry_after_honoured_and_capped(
    monkeypatch: pytest.MonkeyPatch, header: dict[str, str], expected: float
) -> None:
    delays: list[float] = []

    async def fake_sleep(d: float) -> None:
        delays.append(d)

    monkeypatch.setattr(discovery.asyncio, "sleep", fake_sleep)
    ok = httpx.Response(200, json={"results": [{"url": "https://a.example.com/x", "title": "A"}]})
    with respx.mock:
        respx.post(URL).mock(side_effect=[httpx.Response(429, headers=header), ok])
        await discover_sources("tokio", _cfg())
    assert delays == [expected]


async def test_quota_not_retried() -> None:
    with respx.mock:
        route = respx.post(URL).mock(return_value=httpx.Response(432))
        with pytest.raises(ResearchEngineStageError) as ei:
            await discover_sources("tokio", _cfg())
    assert ei.value.code == "DISCOVERY_QUOTA_EXHAUSTED" and route.call_count == 1


def test_doc_boost() -> None:
    toks = _query_tokens("How does Tauri v2 handle multi-window IPC?")
    assert _doc_boost("https://v2.tauri.app/x", "v2.tauri.app", toks) > 0
    assert _doc_boost("https://docs.python.org/3", "docs.python.org", toks) > 0
    assert _doc_boost("https://foo.readthedocs.io/en", "foo.readthedocs.io", toks) > 0
    assert _doc_boost("https://github.com/tauri-apps/x", "github.com", {"tauri"}) == 0
    assert _doc_boost("https://github.com/tauri/x", "github.com", {"tauri"}) > 0
    assert _doc_boost("https://www.rust-lang.org/learn", "www.rust-lang.org", {"rust"}) >= 0.3
    assert _doc_boost("https://seo.example.com/tauri", "seo.example.com", toks) == 0


@pytest.mark.parametrize(
    ("url", "tokens"),
    [
        ("https://news.ycombinator.com/item", {"news"}),
        ("https://learn.microsoft.com/x", {"learn", "rust"}),
        ("https://medium.com/@a/rust", {"medium", "rust"}),
        ("https://rust.example.com/x", {"rust"}),  # subdomain label never boosts
        ("https://blog.example.com/x", {"blog"}),
    ],
)
def test_boost_ignores_subdomain_and_generic_labels(url: str, tokens: set[str]) -> None:
    from urllib.parse import urlsplit

    assert _doc_boost(url, urlsplit(url).hostname, tokens) == 0


def test_boost_true_positives_registrable_label() -> None:
    assert _doc_boost("https://v2.tauri.app/x", "v2.tauri.app", {"tauri"}) == 0.3
    assert _doc_boost("https://www.rust-lang.org/", "www.rust-lang.org", {"rust"}) == 0.3
    assert _doc_boost("https://www.bbc.co.uk/x", "www.bbc.co.uk", {"bbc"}) == 0.3


async def test_boost_reorders_and_title_dedupe_and_cap() -> None:
    results = [
        {"url": "https://seo.example.com/a", "title": "Tauri IPC Guide", "score": 0.80},
        {"url": "https://v2.tauri.app/concept/ipc", "title": "Inter-Process Communication", "score": 0.70},
        {"url": "https://seo.example.com/b", "title": "Tauri IPC guide!", "score": 0.79},
        {"url": "https://c.example.net/c", "title": "Something else", "score": 0.10},
    ]
    with respx.mock:
        respx.post(URL).mock(return_value=httpx.Response(200, json={"results": results}))
        out = await discover_sources("Tauri IPC", _cfg(), max_sources=3)
    assert out[0].domain == "v2.tauri.app"
    titles = [s.title for s in out]
    assert "Tauri IPC guide!" not in titles and "Tauri IPC Guide" in titles
    assert len(out) == 3


async def test_product_domain_sorts_first_when_score_close() -> None:
    results = [
        {"url": "https://seo.example.com/a", "title": "Multi window IPC tips", "score": 0.85},
        {"url": "https://v2.tauri.app/concept/ipc", "title": "Inter-Process Communication", "score": 0.65},
    ]
    with respx.mock:
        respx.post(URL).mock(return_value=httpx.Response(200, json={"results": results}))
        out = await discover_sources("How does Tauri v2 handle IPC?", _cfg())
    assert out[0].domain == "v2.tauri.app"


def _res(url: str, title: str, score: float = 0.5) -> dict[str, object]:
    return {"url": url, "title": title, "score": score}


async def _discover(results: list[dict[str, object]], query: str = "q", **kw: int):
    with respx.mock:
        respx.post(URL).mock(return_value=httpx.Response(200, json={"results": results}))
        return await discover_sources(query, _cfg(), **kw)


async def test_generic_titles_kept_across_domains() -> None:
    out = await _discover(
        [_res("https://a.example.com/1", "Getting Started", 0.9), _res("https://b.example.org/1", "Getting Started", 0.8)]
    )
    assert len(out) == 2


async def test_version_titles_not_collapsed_same_domain() -> None:
    out = await _discover(
        [
            _res("https://react.dev/18", "React 18 Upgrade Guide", 0.9),
            _res("https://react.dev/19", "React 19 Upgrade Guide", 0.8),
            _res("https://react.dev/19b", "React 19 upgrade guide!", 0.7),
        ]
    )
    assert [s.url for s in out] == ["https://react.dev/18", "https://react.dev/19"]


async def test_same_domain_subdomains_dedupe() -> None:
    out = await _discover(
        [_res("https://a.example.com/1", "Intro to IPC", 0.9), _res("https://b.example.com/1", "Intro to IPC", 0.8)]
    )
    assert len(out) == 1


async def test_recency_empty_retries_without_filters() -> None:
    ok = httpx.Response(200, json={"results": [_res("https://a.example.com/x", "A")]})
    empty = httpx.Response(200, json={"results": []})
    with respx.mock:
        route = respx.post(URL).mock(side_effect=[empty, ok])
        out = await discover_sources("latest rust news", _cfg())
    assert len(out) == 1 and route.call_count == 2
    first, second = (json.loads(c.request.content) for c in route.calls)
    assert "time_range" in first and "topic" in first
    assert "time_range" not in second and "topic" not in second


async def test_empty_without_recency_raises_no_retry() -> None:
    with respx.mock:
        route = respx.post(URL).mock(return_value=httpx.Response(200, json={"results": []}))
        with pytest.raises(ResearchEngineStageError) as ei:
            await discover_sources("tokio", _cfg())
    assert ei.value.code == "DISCOVERY_EMPTY" and route.call_count == 1


async def test_recency_empty_twice_raises_empty() -> None:
    with respx.mock:
        route = respx.post(URL).mock(return_value=httpx.Response(200, json={"results": []}))
        with pytest.raises(ResearchEngineStageError) as ei:
            await discover_sources("latest rust", _cfg())
    assert ei.value.code == "DISCOVERY_EMPTY" and route.call_count == 2
