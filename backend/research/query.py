"""Pure query normalization for voice-driven research: filler stripping and recency detection."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

Recency = Literal["none", "week", "month", "year"]
Topic = Literal["general", "news"]

# Longest phrases first so "i want to know" wins over shorter prefixes.
_PHRASES = (
    "i want to know",
    "hey dice",
    "hi dice",
    "tell me",
    "can you",
    "could you",
    "you know",
    "i mean",
    "please",
    "like",
)
# Hesitation sounds (uh, um, er, erm, hmm, with stretched vowels).
_HESITATIONS = r"(?:[Uu]h+|[Uu]m+|[Ee]rm?|[Hh]mm+)"


def _case_variants(phrase: str) -> list[str]:
    """Lowercase speech token plus sentence-initial / title-cased forms, never ALL CAPS."""
    return list(dict.fromkeys([phrase, phrase.capitalize(), phrase.title()]))


_FILLER_ALT = "|".join(
    [re.escape(v) for p in _PHRASES for v in _case_variants(p)] + [_HESITATIONS]
)
_PUNCT = r"[\s,.;:!?\-]*"
# Fillers are removed only at the edges, case-sensitively, so "ER wait times" keeps "ER".
_LEAD_RE = re.compile(rf"^{_PUNCT}(?:{_FILLER_ALT})\b{_PUNCT}")
_TRAIL_RE = re.compile(rf"{_PUNCT}\b(?:{_FILLER_ALT}){_PUNCT}$")
_WS_RE = re.compile(r"\s+")

_NEWS_RE = re.compile(
    r"\b(news|headlines?|today|tonight|this week|breaking|announced)\b", re.IGNORECASE
)
_MONTH_RE = re.compile(r"\b(this month|past month)\b", re.IGNORECASE)
_YEAR_RE = re.compile(
    r"\b(latest|recent|recently|newest|current|this year|202[5-9]|203\d)\b", re.IGNORECASE
)


@dataclass(frozen=True)
class NormalizedQuery:
    text: str
    recency: Recency = "none"
    topic: Topic = "general"


def _strip_fillers(text: str) -> str:
    text = _WS_RE.sub(" ", text).strip()
    while True:
        new = _LEAD_RE.sub("", text, count=1)
        new = _TRAIL_RE.sub("", new, count=1)
        if new == text:
            return text.strip()
        text = new


def _detect_recency(text: str) -> Recency:
    if _NEWS_RE.search(text):
        return "week"
    if _MONTH_RE.search(text):
        return "month"
    if _YEAR_RE.search(text):
        return "year"
    return "none"


def normalize_query(q: str) -> NormalizedQuery:
    """Strip spoken filler at the edges, collapse whitespace, and detect recency intent.

    Never returns empty text: falls back to the whitespace-collapsed original.
    """
    original = _WS_RE.sub(" ", q or "").strip()
    text = _strip_fillers(original)
    if not text:
        text = original
    recency = _detect_recency(text)
    return NormalizedQuery(text=text, recency=recency, topic="news" if _NEWS_RE.search(text) else "general")
