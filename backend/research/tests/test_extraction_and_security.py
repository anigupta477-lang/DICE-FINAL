"""Tests for HTML extraction, passage ranking, robots.txt, and secret redaction."""

from __future__ import annotations

import httpx
import pytest
import respx

from research.config import ResearchConfig
from research.errors import SAFE_MESSAGES, ResearchEngineStageError, format_error, redact_secrets
from research.extraction import detect_captcha, detect_login_wall, extract_and_rank
from research.security import check_robots_allowed


def test_extract_and_rank_verbatim_invariants_and_strongest_first() -> None:
    """Strongest query-matching passage appears at start of extracted_text with verbatim invariants."""
    html = """<!DOCTYPE html>
    <html><head><title>Ranking Test</title></head>
    <body><article>
      <p>Unrelated introductory paragraph about mountain hiking trails and pine forests in autumn.</p>
      <p>Another off-topic paragraph discussing classical music composition and string quartets.</p>
      <p>Quantum error correction uses surface codes and syndrome decoding to suppress logical qubit errors.</p>
    </article></body></html>
    """
    cfg = ResearchConfig(_env_file=None, min_extracted_chars=50, passages_per_source=3)
    out = extract_and_rank(html, "quantum error correction surface codes", cfg)

    assert out.extracted_text.startswith("Quantum error correction uses surface codes")
    assert out.snippet in out.extracted_text
    assert len(out.evidence_excerpts) >= 1
    for excerpt in out.evidence_excerpts:
        assert excerpt in out.extracted_text


def test_captcha_and_login_detection() -> None:
    """CAPTCHA and login wall detectors identify gated pages without bypassing them."""
    assert detect_captcha('<div class="cf-turnstile"></div>', title="Verify you are human")
    assert detect_captcha("<html><body>Normal article</body></html>", title="Article") is False

    assert detect_login_wall(
        "<html><body><p>Please sign in to continue reading.</p></body></html>",
        extracted_len=40,
    )
    assert (
        detect_login_wall(
            "<html><body><p>Please sign in</p></body></html>",
            extracted_len=600,
        )
        is False
    )


def test_extract_and_rank_raises_for_captcha_login_and_empty() -> None:
    """extract_and_rank maps gates and short content to structured stage errors."""
    cfg = ResearchConfig(_env_file=None, min_extracted_chars=120)

    with pytest.raises(ResearchEngineStageError) as captcha_exc:
        extract_and_rank(
            "<html><head><title>Just a moment...</title></head><body>cf_chl_opt</body></html>",
            "query",
            cfg,
        )
    assert captcha_exc.value.code == "CAPTCHA_DETECTED"

    with pytest.raises(ResearchEngineStageError) as login_exc:
        extract_and_rank(
            "<html><body><h1>Authentication required</h1><input type='password'/></body></html>",
            "query",
            cfg,
        )
    assert login_exc.value.code == "LOGIN_REQUIRED"

    with pytest.raises(ResearchEngineStageError) as empty_exc:
        extract_and_rank("<html><body><p>Too short.</p></body></html>", "query", cfg)
    assert empty_exc.value.code == "EXTRACTION_EMPTY"


async def test_check_robots_allowed_fail_closed_on_disallow_and_fail_open_on_404_or_timeout() -> None:
    """robots.txt disallows matching paths and fails open on 404 or timeout."""
    with respx.mock:
        respx.get("https://example.org/robots.txt").mock(
            return_value=httpx.Response(200, text="User-agent: *\nDisallow: /private/\n")
        )
        assert await check_robots_allowed("https://example.org/private/doc") is False
        assert await check_robots_allowed("https://example.org/public/doc") is True

    with respx.mock:
        respx.get("https://missing.example.org/robots.txt").mock(
            return_value=httpx.Response(404)
        )
        assert await check_robots_allowed("https://missing.example.org/any") is True

    with respx.mock:
        respx.get("https://slow.example.org/robots.txt").mock(
            side_effect=httpx.ReadTimeout("timeout")
        )
        assert await check_robots_allowed("https://slow.example.org/any") is True


def test_redact_secrets_and_safe_error_messages() -> None:
    """Scenario 19 (unit): redact_secrets strips tvly-* and Bearer tokens; format_error is safe."""
    raw = "Auth failed with Authorization: Bearer super-secret-token and key tvly-dev-ABC123xyz"
    redacted = redact_secrets(raw)
    assert "super-secret-token" not in redacted
    assert "tvly-dev-ABC123xyz" not in redacted
    assert "[REDACTED]" in redacted

    for code in SAFE_MESSAGES:
        msg = format_error(code)
        assert msg.startswith(f"{code}: ")
        assert "tvly-" not in msg
        assert "Bearer" not in msg
