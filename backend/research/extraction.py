"""HTML content extraction, bot/login wall detection, and query-ranked passage ordering."""

from __future__ import annotations

import re
from dataclasses import dataclass

import trafilatura

from research.config import ResearchConfig
from research.errors import ResearchEngineStageError
from research.models import ExtractedPassage

_STOP_WORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "has",
        "have",
        "how",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "that",
        "the",
        "to",
        "was",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
    }
)

_CAPTCHA_TITLE_MARKERS = (
    "just a moment",
    "attention required!",
    "verify you are human",
    "human verification",
    "robot or human",
    "security check",
)

_CAPTCHA_HTML_MARKERS = (
    "cf-browser-verification",
    "cf_chl_opt",
    "challenges.cloudflare.com/turnstile",
    "cf-turnstile",
    "hcaptcha.com/1/api.js",
    "px-captcha",
    "checking your browser before accessing",
    "verify you are human",
    "complete the captcha",
)

_CAPTCHA_WIDGET_RE = re.compile(
    r"""<(?:div|form|script)[^>]*(?:g-recaptcha|h-captcha|cf-turnstile|recaptcha/api\.js)""",
    re.IGNORECASE,
)

_LOGIN_WALL_PHRASES = (
    "sign in to continue",
    "log in to continue",
    "log in to view",
    "sign in to view",
    "please sign in",
    "please log in",
    "authentication required",
    "members only",
    "subscribe to continue reading",
    "create a free account to continue",
)

_LOGIN_URL_PATHS = ("/login", "/signin", "/sign-in", "/auth/login", "/account/login")
_PASSWORD_INPUT_RE = re.compile(r"""<input[^>]+type\s*=\s*["']?password["']?""", re.IGNORECASE)
_TOKEN_RE = re.compile(r"[a-z0-9]{2,}")


@dataclass(frozen=True, slots=True)
class ExtractionOutput:
    """Structured extraction output with guaranteed verbatim substring invariants."""

    extracted_text: str
    snippet: str
    evidence_excerpts: list[str]
    ranked_passages: list[ExtractedPassage]


def detect_captcha(html: str, title: str | None = None) -> bool:
    """Detect CAPTCHA or bot-challenge pages without attempting to bypass them."""
    lower_title = (title or "").lower()
    if any(marker in lower_title for marker in _CAPTCHA_TITLE_MARKERS):
        return True

    lower_html = html.lower()
    if any(marker in lower_html for marker in _CAPTCHA_HTML_MARKERS):
        return True

    if _CAPTCHA_WIDGET_RE.search(html):
        return True

    return False


def detect_login_wall(
    html: str,
    title: str | None = None,
    url: str | None = None,
    extracted_len: int = 0,
) -> bool:
    """Detect login-gated pages when substantial article content is absent."""
    if extracted_len >= 500:
        return False

    lower_html = html.lower()
    lower_title = (title or "").lower()

    if any(phrase in lower_html or phrase in lower_title for phrase in _LOGIN_WALL_PHRASES):
        return True

    if _PASSWORD_INPUT_RE.search(html) and any(
        kw in lower_html or kw in lower_title for kw in ("sign in", "log in", "login")
    ):
        return True

    if url and extracted_len < 300:
        lower_url = url.lower()
        if any(path in lower_url for path in _LOGIN_URL_PATHS):
            return True

    return False


def _query_tokens(query: str) -> list[str]:
    tokens = _TOKEN_RE.findall(query.lower())
    filtered = [t for t in tokens if t not in _STOP_WORDS]
    return filtered or tokens


def _split_passages(text: str) -> list[str]:
    chunks = [part.strip() for part in re.split(r"\n{2,}", text) if part.strip()]
    if len(chunks) <= 1:
        chunks = [part.strip() for part in text.splitlines() if part.strip()]
    return chunks


def _score_passage(passage: str, tokens: list[str], normalized_query: str) -> float:
    lower_p = passage.lower()
    unique_hits = 0
    total_hits = 0
    for token in tokens:
        count = lower_p.count(token)
        if count > 0:
            unique_hits += 1
            total_hits += count

    phrase_bonus = 2.0 if (len(tokens) >= 2 and normalized_query in lower_p) else 0.0
    length_bonus = min(len(passage), 400) / 400.0 * 0.5
    return unique_hits * 3.0 + total_hits * 0.5 + phrase_bonus + length_bonus


def extract_and_rank(
    html: str,
    query: str,
    config: ResearchConfig,
    *,
    url: str | None = None,
    title: str | None = None,
) -> ExtractionOutput:
    """Extract readable text via trafilatura, check gates, and rank passages for query."""
    if detect_captcha(html, title=title):
        raise ResearchEngineStageError("CAPTCHA_DETECTED")

    raw_extracted = trafilatura.extract(
        html,
        url=url,
        include_comments=False,
        include_tables=True,
        no_fallback=False,
    )
    cleaned = (raw_extracted or "").strip()

    if detect_login_wall(html, title=title, url=url, extracted_len=len(cleaned)):
        raise ResearchEngineStageError("LOGIN_REQUIRED")

    if len(cleaned) < config.min_extracted_chars:
        raise ResearchEngineStageError("EXTRACTION_EMPTY")

    passages_raw = _split_passages(cleaned)
    if not passages_raw:
        raise ResearchEngineStageError("EXTRACTION_EMPTY")

    tokens = _query_tokens(query)
    normalized_query = " ".join(query.lower().split())

    scored = [
        ExtractedPassage(
            text=p,
            score=_score_passage(p, tokens, normalized_query),
            index=idx,
        )
        for idx, p in enumerate(passages_raw)
    ]
    ranked = sorted(scored, key=lambda p: (-p.score, p.index))

    joined = "\n\n".join(p.text for p in ranked)
    extracted_text = joined[: config.max_extracted_chars].rstrip()

    if len(extracted_text) < config.min_extracted_chars:
        raise ResearchEngineStageError("EXTRACTION_EMPTY")

    # Derive snippet and evidence excerpts directly from extracted_text so every
    # excerpt/quote/snippet is guaranteed to be a verbatim substring of extracted_text.
    first_passage = ranked[0].text
    snippet_len = min(len(first_passage), 300, len(extracted_text))
    snippet = extracted_text[:snippet_len].rstrip()
    if not snippet:
        snippet = extracted_text[: min(300, len(extracted_text))]

    evidence_excerpts: list[str] = []
    for passage in ranked[: max(1, config.passages_per_source)]:
        candidate = passage.text
        if candidate in extracted_text:
            evidence_excerpts.append(candidate)
            continue
        # Handle boundary truncation if this passage was cut off at max_extracted_chars.
        pos = extracted_text.find(candidate[:40]) if len(candidate) >= 40 else -1
        if pos != -1:
            tail = extracted_text[pos:].strip()
            if len(tail) >= 20:
                evidence_excerpts.append(tail)

    if not evidence_excerpts and snippet:
        evidence_excerpts.append(snippet)

    return ExtractionOutput(
        extracted_text=extracted_text,
        snippet=snippet,
        evidence_excerpts=evidence_excerpts,
        ranked_passages=ranked,
    )
