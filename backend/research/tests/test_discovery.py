"""Tests for Tavily search discovery, error mapping, URL filtering, and source capping."""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from research.config import ResearchConfig
from research.discovery import discover_sources
from research.errors import ResearchEngineStageError
from research.security import canonicalize_url, validate_url

TAVILY_URL = "https://api.tavily.com/search"


def _make_config(
    *,
    api_key: str | None = "tvly-test-key-123",
    allow_private: bool = False,
) -> ResearchConfig:
    return ResearchConfig(
        _env_file=None,
        tavily_api_key=api_key,
        allow_private_urls=allow_private,
    )


async def test_tavily_successful_discovery_payload_ranking_and_exact_urls() -> None:
    """Scenario 1: Basic search depth, no auto_parameters, Bearer auth, ranking, exact URLs."""
    captured_requests: list[httpx.Request] = []
    cfg = _make_config(api_key="tvly-secret-abc")

    raw_url_high = "https://Docs.Example.org/Guide/intro/?ref=nav&a=1#section"
    raw_url_low = "https://blog.example.com/post/"

    with respx.mock:
        route = respx.post(TAVILY_URL).mock(
            side_effect=lambda req: (
                captured_requests.append(req)
                or httpx.Response(
                    200,
                    json={
                        "results": [
                            {
                                "url": raw_url_low,
                                "title": "Lower Ranked Post",
                                "score": 0.42,
                                "content": "Lower snippet",
                            },
                            {
                                "url": raw_url_high,
                                "title": "Higher Ranked Guide",
                                "score": 0.95,
                                "content": "Higher snippet",
                            },
                        ]
                    },
                )
            )
        )

        sources = await discover_sources("quantum error correction", cfg, max_sources=6)

    assert route.called
    assert len(captured_requests) == 1
    req = captured_requests[0]
    assert req.headers["authorization"] == "Bearer tvly-secret-abc"

    body = json.loads(req.content.decode("utf-8"))
    assert body["query"] == "quantum error correction"
    assert body["search_depth"] == "basic"
    assert "auto_parameters" not in body

    assert [s.id for s in sources] == ["src-1", "src-2"]
    assert sources[0].url == raw_url_high
    assert sources[0].title == "Higher Ranked Guide"
    assert sources[0].domain == "docs.example.org"
    assert sources[1].url == raw_url_low
    assert sources[1].domain == "blog.example.com"


@pytest.mark.parametrize("bad_key", [None, "", "   "])
async def test_missing_api_key_raises_discovery_not_configured(
    monkeypatch: pytest.MonkeyPatch,
    bad_key: str | None,
) -> None:
    """Scenario 2: Missing or blank TAVILY_API_KEY raises DISCOVERY_NOT_CONFIGURED."""
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    cfg = _make_config(api_key=bad_key)

    with pytest.raises(ResearchEngineStageError) as exc_info:
        await discover_sources("test query", cfg)

    assert exc_info.value.code == "DISCOVERY_NOT_CONFIGURED"


@pytest.mark.parametrize("status_code", [401, 403])
async def test_auth_failure_maps_to_discovery_auth_failed(status_code: int) -> None:
    """Scenario 3: 401/403 from Tavily maps to DISCOVERY_AUTH_FAILED."""
    cfg = _make_config()
    with respx.mock:
        respx.post(TAVILY_URL).mock(return_value=httpx.Response(status_code))
        with pytest.raises(ResearchEngineStageError) as exc_info:
            await discover_sources("test query", cfg)

    assert exc_info.value.code == "DISCOVERY_AUTH_FAILED"


@pytest.mark.parametrize("status_code", [432, 433])
async def test_quota_exhaustion_maps_to_discovery_quota_exhausted(status_code: int) -> None:
    """Scenario 4: 432/433 from Tavily maps to DISCOVERY_QUOTA_EXHAUSTED."""
    cfg = _make_config()
    with respx.mock:
        respx.post(TAVILY_URL).mock(return_value=httpx.Response(status_code))
        with pytest.raises(ResearchEngineStageError) as exc_info:
            await discover_sources("test query", cfg)

    assert exc_info.value.code == "DISCOVERY_QUOTA_EXHAUSTED"


async def test_rate_limiting_maps_to_discovery_rate_limited() -> None:
    """Scenario 5: 429 from Tavily maps to DISCOVERY_RATE_LIMITED."""
    cfg = _make_config()
    with respx.mock:
        respx.post(TAVILY_URL).mock(return_value=httpx.Response(429))
        with pytest.raises(ResearchEngineStageError) as exc_info:
            await discover_sources("test query", cfg)

    assert exc_info.value.code == "DISCOVERY_RATE_LIMITED"


@pytest.mark.parametrize(
    "mock_response",
    [
        httpx.Response(500),
        httpx.Response(502),
        httpx.Response(503),
        httpx.ReadTimeout("timed out"),
        httpx.ConnectError("connection refused"),
    ],
)
async def test_network_and_5xx_failures_map_to_discovery_network(
    mock_response: httpx.Response | Exception,
) -> None:
    """Scenario 6: 5xx, timeout, and connect errors map to DISCOVERY_NETWORK."""
    cfg = _make_config()
    with respx.mock:
        if isinstance(mock_response, Exception):
            respx.post(TAVILY_URL).mock(side_effect=mock_response)
        else:
            respx.post(TAVILY_URL).mock(return_value=mock_response)

        with pytest.raises(ResearchEngineStageError) as exc_info:
            await discover_sources("test query", cfg)

    assert exc_info.value.code == "DISCOVERY_NETWORK"


@pytest.mark.parametrize(
    "payload",
    [
        {"results": []},
        {
            "results": [
                {"url": "http://127.0.0.1/internal", "title": "Loopback", "score": 0.9},
                {"url": "file:///etc/passwd", "title": "Local File", "score": 0.8},
            ]
        },
    ],
)
async def test_empty_or_all_rejected_results_raise_discovery_empty(
    payload: dict[str, object],
) -> None:
    """Scenario 7: Empty results or all-invalid URLs raise DISCOVERY_EMPTY."""
    cfg = _make_config(allow_private=False)
    with respx.mock:
        respx.post(TAVILY_URL).mock(return_value=httpx.Response(200, json=payload))
        with pytest.raises(ResearchEngineStageError) as exc_info:
            await discover_sources("test query", cfg)

    assert exc_info.value.code == "DISCOVERY_EMPTY"


async def test_duplicate_url_filtering_preserves_exact_original_url() -> None:
    """Scenario 8: canonicalize_url deduplicates variants while keeping highest-scored original URL."""
    url_a = "https://Example.COM/article/?b=2&a=1#top"
    url_b = "https://example.com:443/article?a=1&b=2"
    assert canonicalize_url(url_a) == canonicalize_url(url_b)

    cfg = _make_config()
    with respx.mock:
        respx.post(TAVILY_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "results": [
                        {"url": url_b, "title": "Lower Score Variant", "score": 0.50},
                        {"url": url_a, "title": "Higher Score Variant", "score": 0.92},
                        {
                            "url": "https://other.example.org/page",
                            "title": "Distinct Page",
                            "score": 0.75,
                        },
                    ]
                },
            )
        )
        sources = await discover_sources("dedup test", cfg)

    assert len(sources) == 2
    assert sources[0].url == url_a
    assert sources[0].title == "Higher Score Variant"
    assert sources[1].url == "https://other.example.org/page"


async def test_six_source_enforcement_hard_cap() -> None:
    """Scenario 9: max_sources is hard-capped at 6 even if >6 requested or returned."""
    cfg = _make_config()
    results = [
        {
            "url": f"https://example.org/doc-{i}",
            "title": f"Doc {i}",
            "score": float(10 - i),
        }
        for i in range(1, 11)
    ]
    with respx.mock:
        respx.post(TAVILY_URL).mock(
            return_value=httpx.Response(200, json={"results": results})
        )
        sources = await discover_sources("cap test", cfg, max_sources=25)

    assert len(sources) == 6
    assert [s.id for s in sources] == [f"src-{i}" for i in range(1, 7)]
    assert [s.url for s in sources] == [f"https://example.org/doc-{i}" for i in range(1, 7)]


@pytest.mark.parametrize(
    ("url", "expected_valid"),
    [
        ("https://example.org/path", True),
        ("http://127.0.0.1:8000/test", False),
        ("http://localhost:8080/test", False),
        ("http://169.254.169.254/latest/meta-data/", False),
        ("http://10.0.0.5/internal", False),
        ("http://user:pass@example.org/", False),
        ("ftp://example.org/file", False),
        ("http://service.internal/api", False),
    ],
)
def test_validate_url_ssrf_rules(url: str, expected_valid: bool) -> None:
    """Verify SSRF protections when allow_private=False."""
    ok, _ = validate_url(url, allow_private=False)
    assert ok is expected_valid
