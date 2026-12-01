"""Multi-signal heuristic + optional LLM commit classifier for wHACKiest."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from whackiest.commit_classifier.diff_parser import (
    FileDiff,
    ParsedDiff,
    get_staged_diff,
    parse_diff,
)
from whackiest.commit_classifier.message_generator import (
    generate_alternatives,
    generate_commit_message,
    validate_commit_message,
)

try:
    from whackiest.config import CATEGORIES, VALID_PREFIXES, load_config
except ImportError:  # pragma: no cover - standalone fallback
    CATEGORIES = {}
    VALID_PREFIXES = (
        "whack",
        "unbreak",
        "polish",
        "brainwave",
        "experiment",
        "blueprint",
        "scribble",
        "tune",
        "checkpoint",
    )
    load_config = None  # type: ignore[assignment]

try:
    from whackiest.llm import get_llm_client
except ImportError:  # pragma: no cover - standalone fallback
    get_llm_client = None  # type: ignore[assignment]


@dataclass
class ClassificationResult:
    """Structured output of classifying a Git diff."""

    primary_prefix: str
    confidence: float
    scores: dict[str, float]
    is_ambiguous: bool
    is_multi_category: bool
    secondary_prefixes: list[str]
    reasons: dict[str, list[str]]
    suggested_message: str
    alternatives: list[tuple[str, str]]
    split_recommendation: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "primary_prefix": self.primary_prefix,
            "confidence": self.confidence,
            "scores": self.scores,
            "is_ambiguous": self.is_ambiguous,
            "is_multi_category": self.is_multi_category,
            "secondary_prefixes": self.secondary_prefixes,
            "reasons": self.reasons,
            "suggested_message": self.suggested_message,
            "alternatives": [
                {"prefix": p, "message": m} for p, m in self.alternatives
            ],
            "split_recommendation": self.split_recommendation,
        }


# ---------------------------------------------------------------------------
# Path, extension, and code-pattern rules
# ---------------------------------------------------------------------------

_TEST_PATH_RE = re.compile(
    r"(^|/)(tests?|__tests__|specs?|e2e|cypress|playwright)/|"
    r"(^|/)(test_[^/]+|[^/]+_test\.[^/]+|[^/]+\.(test|spec)\.[^/]+|conftest\.py|"
    r"pytest\.ini|jest\.config\.[^/]+|vitest\.config\.[^/]+)$",
    re.IGNORECASE,
)

_DOC_PATH_RE = re.compile(
    r"(^|/)(docs?|documentation)/|"
    r"(^|/)(readme|changelog|contributing|license|authors|history|architecture|guide|mkdocs\.yml)",
    re.IGNORECASE,
)
_DOC_EXTS = {".md", ".rst", ".txt", ".adoc", ".tex"}

_EXPERIMENT_PATH_RE = re.compile(
    r"(^|/)(experiments?|prototypes?|poc|spikes?|sandbox|playground|scratch|notebooks?)/|"
    r"(^|/)[^/]*(_poc|_spike|_prototype|_experiment|demo_|scratch_)[^/]*$",
    re.IGNORECASE,
)
_EXPERIMENT_EXTS = {".ipynb"}

_AI_PATH_RE = re.compile(
    r"(^|/)(models?|ml|ai|agents?|llm|prompts?|embeddings?|rag|inference|training|nlp|vision)/|"
    r"(^|/)(train|predict|infer|inference|embed|embedding|classifier|model|pipeline|agent|prompt)[^/]*\.(py|ts|js|rs|go)$",
    re.IGNORECASE,
)
_AI_EXTS = {".pt", ".pth", ".onnx", ".safetensors", ".gguf", ".h5", ".ckpt", ".pkl"}

_UI_PATH_RE = re.compile(
    r"(^|/)(styles?|css|scss|themes?|ui|components?|layouts?|pages?|views?|icons?|assets?)/|"
    r"(^|/)tailwind\.config\.[^/]+$",
    re.IGNORECASE,
)
_STYLE_EXTS = {".css", ".scss", ".sass", ".less", ".styl", ".svg"}
_UI_CODE_EXTS = {".jsx", ".tsx", ".vue", ".svelte", ".html"}

_PERF_PATH_RE = re.compile(
    r"(^|/)(cache|perf|performance|benchmark|pool|optimi[sz]er|worker)[^/]*$",
    re.IGNORECASE,
)

_ARCH_PATH_RE = re.compile(
    r"(^|/)(interfaces?|adapters?|ports?|di|container|middleware|architecture|core/base|factories?|registry)/|"
    r"(^|/)(base_|abstract_|interface_)[^/]+$",
    re.IGNORECASE,
)

# Code-level regex patterns: list of (compiled_regex, weight, human_label)
_CODE_PATTERNS: dict[str, list[tuple[re.Pattern[str], float, str]]] = {
    "checkpoint": [
        (re.compile(r"\bdef\s+test_[A-Za-z0-9_]+"), 2.4, "test function definition"),
        (re.compile(r"\b(unittest\.TestCase|pytest|@pytest\.mark)\b"), 2.5, "Python test framework"),
        (re.compile(r"\b(assertEqual|assertTrue|assertFalse|assertRaises|assertIn|assert\s+)"), 1.6, "test assertions"),
        (re.compile(r"\b(describe|it|test)\s*\(\s*['\"]"), 2.2, "JS/TS test suite block"),
        (re.compile(r"\bexpect\s*\([^)]+\)\.(toBe|toEqual|toThrow|toHaveBeenCalled|toContain)"), 2.0, "expect() assertion"),
        (re.compile(r"\b(MagicMock|patch\(|jest\.fn|vi\.fn|fixture)\b"), 1.4, "test mocking/fixtures"),
    ],
    "brainwave": [
        (re.compile(r"\b(import\s+torch|from\s+torch|tensorflow|keras|sklearn|scikit-learn|xgboost|lightgbm)\b"), 3.2, "ML framework import"),
        (re.compile(r"\b(transformers|AutoModel|AutoTokenizer|nn\.Module|DataLoader|optimizer\.step|loss\.backward)\b"), 3.0, "deep learning API"),
        (re.compile(r"\b(langchain|llamaindex|openai|anthropic|google\.generativeai|genai|litellm)\b"), 2.6, "LLM SDK usage"),
        (re.compile(r"\b(embedding|embeddings|vector_store|faiss|chromadb|pinecone|cosine_similarity|rerank)\b", re.IGNORECASE), 2.5, "vector/embedding logic"),
        (re.compile(r"\b(system_prompt|few_shot|fine_tune|lora|tokenizer|predict_proba|inference_pipeline|prediction_pipeline|rag_pipeline)\b", re.IGNORECASE), 2.4, "AI/ML pipeline construct"),
        (re.compile(r"\b(model\.fit|model\.predict|model\.eval|torch\.no_grad)\b"), 2.6, "model training/inference call"),
    ],
    "tune": [
        (re.compile(r"@?(functools\.)?(lru_cache|cache)\b|\b(memoize|useMemo|useCallback|React\.memo)\b"), 2.8, "memoization/caching"),
        (re.compile(r"\b(redis|memcached|cache_hit|cache_miss|ttl_seconds|cache_ttl)\b", re.IGNORECASE), 2.2, "cache layer optimization"),
        (re.compile(r"\b(batch_size|bulk_insert|bulk_create|executemany|batch_query|chunk_size)\b", re.IGNORECASE), 2.6, "batch processing"),
        (re.compile(r"\b(CREATE\s+INDEX|idx_|select_related|prefetch_related|EXPLAIN\s+ANALYZE)\b", re.IGNORECASE), 2.8, "database indexing/query optimization"),
        (re.compile(r"\b(ThreadPoolExecutor|ProcessPoolExecutor|asyncio\.gather|connection_pool|max_workers)\b"), 2.5, "concurrency/pooling"),
        (re.compile(r"\b(debounce|throttle|lazy_load|gzip|compress|O\(1\)|O\(n\)|O\(log n\)|vectorize|numba)\b", re.IGNORECASE), 2.2, "algorithmic/runtime optimization"),
    ],
    "polish": [
        (re.compile(r"\b(padding|margin|border-radius|box-shadow|background-color|font-size|font-weight|z-index|line-height)\s*:"), 2.2, "CSS styling properties"),
        (re.compile(r"(@keyframes|@media|transition\s*:|animation\s*:|display\s*:\s*(flex|grid))"), 2.4, "CSS layout/animation"),
        (re.compile(r"""className\s*=\s*["'`][^"'`]*(flex|grid|rounded-|shadow-|hover:|focus:|dark:|gap-|px-|py-|text-|bg-)"""), 2.5, "Tailwind/UI utility classes"),
        (re.compile(r"\b(aria-label|aria-hidden|aria-expanded|aria-describedby|role=|tabIndex|sr-only)\b"), 2.3, "accessibility (a11y) attributes"),
        (re.compile(r"\b(darkMode|themeToggle|colorScheme|tooltip|skeleton|spinner|toast|modal|responsive)\b", re.IGNORECASE), 1.8, "UI/UX component polish"),
    ],
    "unbreak": [
        (re.compile(r"\b(try:|except\s+[A-Za-z0-9_.,\s\(\)]+:|catch\s*\(|finally:)\b"), 1.8, "error/exception handling"),
        (re.compile(r"\b(timeout\s*=|TimeoutError|ConnectionError|ZeroDivisionError|KeyError|IndexError|NullPointerException)\b"), 2.4, "timeout/exception fix"),
        (re.compile(r"\b(if\s+[A-Za-z0-9_.\[\]]+\s+is\s+None\b|if\s+not\s+[A-Za-z0-9_.]+\s*:|\?\.\w+|\?\?)\b"), 1.8, "null/empty guard check"),
        (re.compile(r"\b(retry|retries|backoff|fallback|sanitize|escape_html|off-by-one|hotfix|regression)\b", re.IGNORECASE), 2.0, "defensive fix/resilience"),
        (re.compile(r"\b(fix|fixes|fixed|bug|bugfix|workaround|prevent crash|avoid crash)\b", re.IGNORECASE), 1.6, "explicit bug-fix cue"),
    ],
    "blueprint": [
        (re.compile(r"\b(ABC|abstractmethod|Protocol|@interface|abstract\s+class|implements\s+)\b"), 2.8, "interface/abstraction definition"),
        (re.compile(r"\b(dependency\s+injection|inject|adapter|facade|strategy|factory|repository|middleware|decouple)\b", re.IGNORECASE), 2.0, "architectural pattern"),
        (re.compile(r"\b(refactor|restructure|reorganize|extract_method|migrate|deprecate)\b", re.IGNORECASE), 2.2, "refactoring cue"),
    ],
    "experiment": [
        (re.compile(r"\b(prototype|proof\s+of\s+concept|POC|experimental|spike|sandbox|playground|feature_flag|ab_test)\b", re.IGNORECASE), 2.6, "prototype/experiment cue"),
        (re.compile(r"#\s*TODO:?\s*(experiment|try|prototype|spike|temp|hack)", re.IGNORECASE), 2.2, "experimental TODO marker"),
    ],
    "whack": [
        (re.compile(r"""@(?:app|router|bp)\.(?:route|get|post|put|delete|patch)\("""), 2.6, "new HTTP/API endpoint"),
        (re.compile(r"""\b(?:app|router)\.(?:get|post|put|delete|patch)\(\s*['"]"""), 2.4, "new route handler"),
        (re.compile(r"\b(add_parser|@click\.command|subparsers\.add_parser)\b"), 2.2, "new CLI command"),
        (re.compile(r"\b(oauth|login|signup|register|checkout|payment|webhook|notification|export|import|search|upload)\b", re.IGNORECASE), 1.2, "user-facing feature domain"),
    ],
    "scribble": [
        (re.compile(r"^#{1,3}\s+(Installation|Usage|Quick\s*Start|API|Configuration|Overview|Examples?)\b", re.IGNORECASE), 2.0, "documentation section heading"),
    ],
}

_COMMENT_LINE_RE = re.compile(r'^\s*(#|//|/\*|\*|\*/|"""|\'\'\'|\s*$)')


def _is_comment_only_change(fdiff: FileDiff) -> bool:
    """Return True if a source file change consists almost entirely of comments/docstrings."""
    non_empty = [line for line in fdiff.added_lines if line.strip()]
    if len(non_empty) < 2:
        return False
    comment_count = sum(1 for line in non_empty if _COMMENT_LINE_RE.match(line))
    return (comment_count / len(non_empty)) >= 0.85


def _score_file(fdiff: FileDiff) -> tuple[dict[str, float], dict[str, list[str]]]:
    """Compute raw category scores and human-readable reasons for a single FileDiff."""
    scores: dict[str, float] = {prefix: 0.0 for prefix in VALID_PREFIXES}
    reasons: dict[str, list[str]] = {prefix: [] for prefix in VALID_PREFIXES}

    def add(prefix: str, weight: float, reason: str) -> None:
        scores[prefix] += weight
        if reason not in reasons[prefix]:
            reasons[prefix].append(reason)

    path = fdiff.path
    ext = fdiff.extension.lower()
    is_specialized_path = False

    # --- 1. Path & Extension signals ---
    if _TEST_PATH_RE.search(path):
        add("checkpoint", 5.5, f"Test file path: {path}")
        is_specialized_path = True

    if _EXPERIMENT_PATH_RE.search(path) or ext in _EXPERIMENT_EXTS:
        add("experiment", 5.5, f"Experiment/prototype path: {path}")
        is_specialized_path = True

    if _DOC_PATH_RE.search(path) or ext in _DOC_EXTS:
        # Avoid overriding an experiment notebook/doc if inside experiments/
        weight = 5.5 if not _EXPERIMENT_PATH_RE.search(path) else 2.0
        add("scribble", weight, f"Documentation file: {path}")
        is_specialized_path = True

    if _AI_PATH_RE.search(path) or ext in _AI_EXTS:
        weight = 4.2 if not _TEST_PATH_RE.search(path) else 1.0
        add("brainwave", weight, f"AI/ML module or artifact: {path}")
        if not _TEST_PATH_RE.search(path):
            is_specialized_path = True

    if ext in _STYLE_EXTS:
        add("polish", 5.0, f"Stylesheet/UI asset: {path}")
        is_specialized_path = True
    elif _UI_PATH_RE.search(path) or ext in _UI_CODE_EXTS:
        if not _TEST_PATH_RE.search(path):
            add("polish", 2.2, f"UI component/layout file: {path}")

    if _PERF_PATH_RE.search(path) and not _TEST_PATH_RE.search(path) and not _EXPERIMENT_PATH_RE.search(path):
        add("tune", 3.2, f"Performance/cache module: {path}")

    if _ARCH_PATH_RE.search(path) and not _TEST_PATH_RE.search(path):
        add("blueprint", 3.2, f"Architecture/abstraction module: {path}")

    # --- 2. Structural diff signals ---
    if fdiff.status == "R":
        add("blueprint", 4.0, f"Renamed/moved file: {fdiff.old_path or '?'} -> {path}")

    if fdiff.status == "A" and not is_specialized_path:
        add("whack", 2.8, f"New source file added: {path}")
        if len(fdiff.symbols) >= 1:
            add("whack", min(2.0, 0.8 * len(fdiff.symbols)), f"Introduced new symbols ({', '.join(fdiff.symbols[:3])}) in {path}")

    if fdiff.status == "M" and not is_specialized_path:
        added = fdiff.lines_added
        removed = fdiff.lines_removed
        # Balanced large rewrite -> refactoring signal
        if added >= 8 and removed >= 8:
            ratio = added / max(removed, 1)
            if 0.45 <= ratio <= 2.2:
                add("blueprint", 2.4, f"Balanced code restructuring (+{added}/-{removed}) in {path}")
        # Small targeted modification -> mild bug-fix signal
        elif 1 <= added <= 20 and removed >= 1 and added <= 15:
            add("unbreak", 1.2, f"Targeted modification (+{added}/-{removed}) in {path}")
        # Substantial net-new code added to existing file -> feature signal
        elif added >= 15 and removed <= 3 and len(fdiff.symbols) >= 1:
            add("whack", 2.0, f"Added new functionality ({', '.join(fdiff.symbols[:2])}) to {path}")

    # Comment/docstring-only edits in code files -> scribble
    if ext not in _DOC_EXTS and not _TEST_PATH_RE.search(path) and _is_comment_only_change(fdiff):
        add("scribble", 4.5, f"Comment/docstring-only update in {path}")

    # --- 3. Code pattern signals on added lines ---
    added_text = "\n".join(fdiff.added_lines)
    removed_text = "\n".join(fdiff.removed_lines)

    if added_text:
        for cat, patterns in _CODE_PATTERNS.items():
            # Don't let test files trigger non-test code patterns strongly
            scale = 0.25 if (_TEST_PATH_RE.search(path) and cat != "checkpoint") else 1.0
            if ext in _DOC_EXTS and cat != "scribble":
                scale = 0.2
            for regex, weight, label in patterns:
                matches = regex.findall(added_text)
                if matches:
                    # Diminishing returns for multiple matches of the same pattern
                    boost = weight * (1.0 + 0.25 * min(len(matches) - 1, 3)) * scale
                    if boost >= 0.4:
                        add(cat, boost, f"{label} in {path}")

    # Special bug-fix diff pattern: replacing direct indexing `x['k']` with `x.get('k')`
    if fdiff.status == "M" and "[" in removed_text and ".get(" in added_text and not _TEST_PATH_RE.search(path):
        add("unbreak", 2.2, f"Replaced direct indexing with safe .get() in {path}")

    # Special bug-fix diff pattern: condition operator fix (e.g. `<` -> `<=`, `==` -> `!=`)
    if fdiff.status == "M" and 1 <= fdiff.lines_added <= 10 and 1 <= fdiff.lines_removed <= 10:
        cond_re = re.compile(r"\b(if|while|elif)\b.*[<>!=]=")
        if cond_re.search(added_text) and cond_re.search(removed_text):
            add("unbreak", 1.8, f"Adjusted conditional boundary check in {path}")

    return scores, reasons


def _build_split_recommendation(
    files_by_category: dict[str, list[FileDiff]],
    primary: str,
    secondary: list[str],
) -> str | None:
    """Build an actionable recommendation to split mixed-concern commits."""
    groups: list[str] = []
    relevant_cats = [primary] + secondary
    for cat in relevant_cats:
        cat_files = files_by_category.get(cat, [])
        if cat_files:
            names = ", ".join(f.path for f in cat_files[:3])
            if len(cat_files) > 3:
                names += f" (+{len(cat_files) - 3} more)"
            groups.append(f"[{cat}] {names}")

    if len(groups) >= 2:
        return (
            "Mixed concerns detected. Consider splitting into focused commits: "
            + "; ".join(groups)
        )
    if secondary:
        cats = ", ".join([primary] + secondary)
        return (
            f"Multiple distinct change categories detected ({cats}). "
            "Consider separating unrelated changes into individual commits."
        )
    return None


def _heuristic_classify(parsed: ParsedDiff) -> tuple[ClassificationResult, dict[str, list[FileDiff]]]:
    """Run deterministic multi-signal classification on a ParsedDiff."""
    if parsed.is_empty:
        zero_scores = {p: 0.0 for p in VALID_PREFIXES}
        result = ClassificationResult(
            primary_prefix="whack",
            confidence=0.0,
            scores=zero_scores,
            is_ambiguous=True,
            is_multi_category=False,
            secondary_prefixes=[],
            reasons={"whack": ["No staged changes detected."]},
            suggested_message="whack: apply staged changes",
            alternatives=[],
            split_recommendation=None,
        )
        return result, {}

    raw_scores: dict[str, float] = {p: 0.0 for p in VALID_PREFIXES}
    all_reasons: dict[str, list[str]] = {p: [] for p in VALID_PREFIXES}
    files_by_category: dict[str, list[FileDiff]] = {p: [] for p in VALID_PREFIXES}

    for fdiff in parsed.files:
        f_scores, f_reasons = _score_file(fdiff)
        for cat, val in f_scores.items():
            raw_scores[cat] += val
            for r in f_reasons[cat]:
                if r not in all_reasons[cat]:
                    all_reasons[cat].append(r)

        # Assign each file to its strongest category for split recommendations
        best_file_cat = max(VALID_PREFIXES, key=lambda c: f_scores[c])
        if f_scores[best_file_cat] > 0:
            files_by_category[best_file_cat].append(fdiff)

    total_raw = sum(raw_scores.values())
    if total_raw <= 0.0:
        raw_scores["whack"] = 1.0
        all_reasons["whack"].append("Defaulted to feature change (no strong specialized signals).")
        total_raw = 1.0

    # Normalize scores to sum to 1.0
    norm_scores = {p: round(raw_scores[p] / total_raw, 4) for p in VALID_PREFIXES}
    ranked = sorted(VALID_PREFIXES, key=lambda p: raw_scores[p], reverse=True)
    primary = ranked[0]
    second = ranked[1]
    top_raw = raw_scores[primary]
    second_raw = raw_scores[second]

    # Confidence combines share of total score, margin over #2, and evidence strength
    top_share = top_raw / total_raw
    margin = (top_raw - second_raw) / max(top_raw, 1e-6)
    saturation = min(1.0, top_raw / 4.5)
    confidence = round(min(0.99, max(0.15, (0.5 * top_share + 0.5 * margin) * (0.45 + 0.55 * saturation))), 3)

    # Secondary prefixes with meaningful independent evidence
    secondary_prefixes: list[str] = []
    for cat in ranked[1:]:
        cat_raw = raw_scores[cat]
        if cat_raw >= 2.2 and cat_raw >= 0.35 * top_raw:
            secondary_prefixes.append(cat)
        elif files_by_category[cat] and cat_raw >= 3.0 and cat_raw >= 0.25 * top_raw:
            secondary_prefixes.append(cat)
        if len(secondary_prefixes) >= 3:
            break

    # Multi-category detection: either distinct files map strongly to >=2 categories,
    # or >=2 categories have strong independent evidence
    strong_file_cats = [
        cat for cat in VALID_PREFIXES
        if files_by_category[cat] and raw_scores[cat] >= 3.0
    ]
    is_multi_category = (
        len(strong_file_cats) >= 2
        or (second_raw >= 3.2 and second_raw >= 0.45 * top_raw)
    )

    # Ambiguity detection: top-2 close or low confidence
    is_ambiguous = (
        (second_raw > 0 and (top_raw - second_raw) / max(top_raw, 1e-6) < 0.25)
        or confidence < 0.55
    )

    # Build reasons dict with only non-empty entries
    compact_reasons = {cat: rs[:5] for cat, rs in all_reasons.items() if rs}

    # Primary message & alternatives
    primary_files = files_by_category.get(primary) or parsed.files
    suggested_message = generate_commit_message(parsed, primary, relevant_files=primary_files)

    alt_candidates = list(secondary_prefixes)
    for cat in ranked[1:]:
        if cat not in alt_candidates and raw_scores[cat] > 0:
            alt_candidates.append(cat)
        if len(alt_candidates) >= 3:
            break
    alternatives = generate_alternatives(parsed, alt_candidates, files_by_category=files_by_category)

    split_recommendation = (
        _build_split_recommendation(files_by_category, primary, secondary_prefixes)
        if is_multi_category
        else None
    )

    result = ClassificationResult(
        primary_prefix=primary,
        confidence=confidence,
        scores=norm_scores,
        is_ambiguous=is_ambiguous,
        is_multi_category=is_multi_category,
        secondary_prefixes=secondary_prefixes,
        reasons=compact_reasons,
        suggested_message=suggested_message,
        alternatives=alternatives,
        split_recommendation=split_recommendation,
    )
    return result, files_by_category


def _refine_with_llm(
    parsed: ParsedDiff,
    heuristic: ClassificationResult,
    files_by_category: dict[str, list[FileDiff]],
    repo_root: Path | None = None,
) -> ClassificationResult:
    """Optionally refine classification and commit message using an LLM."""
    if get_llm_client is None:
        return heuristic

    try:
        config = load_config(repo_root) if load_config is not None else None
        client = get_llm_client(config)
    except Exception:
        return heuristic

    if client is None:
        return heuristic

    category_lines = []
    for pref in VALID_PREFIXES:
        info = CATEGORIES.get(pref)
        purpose = getattr(info, "purpose", pref) if info else pref
        category_lines.append(f"- {pref}: {purpose}")

    system_prompt = (
        "You are an expert Git commit classifier for the wHACKiest commit convention.\n"
        "Valid prefixes:\n"
        + "\n".join(category_lines)
        + "\n\nReturn ONLY a JSON object with keys:\n"
        '  "primary_prefix": one of the 9 valid prefixes,\n'
        '  "confidence": float 0.0-1.0,\n'
        '  "is_ambiguous": bool,\n'
        '  "is_multi_category": bool,\n'
        '  "secondary_prefixes": list of other applicable valid prefixes,\n'
        '  "suggested_message": "<prefix>: <concise lowercase imperative <= 72 chars>",\n'
        '  "reasoning": short explanation string,\n'
        '  "split_recommendation": string or null.\n'
    )

    file_summary = "\n".join(
        f"- [{f.status}] {f.path} (+{f.lines_added}/-{f.lines_removed}) symbols={f.symbols[:5]}"
        for f in parsed.files[:20]
    )
    diff_snippet = parsed.raw_diff[:5000]
    user_prompt = (
        f"Heuristic top choice: {heuristic.primary_prefix} (confidence={heuristic.confidence})\n"
        f"Heuristic message: {heuristic.suggested_message}\n\n"
        f"Changed files:\n{file_summary}\n\n"
        f"Diff:\n{diff_snippet}"
    )

    try:
        data = client.complete_json(system_prompt, user_prompt, max_tokens=600)
    except Exception:
        return heuristic

    if not isinstance(data, dict):
        return heuristic

    llm_prefix = str(data.get("primary_prefix", "")).strip().lower()
    if llm_prefix not in VALID_PREFIXES:
        return heuristic

    try:
        llm_conf = float(data.get("confidence", heuristic.confidence))
        llm_conf = round(max(0.0, min(1.0, llm_conf)), 3)
    except (TypeError, ValueError):
        llm_conf = heuristic.confidence

    llm_msg = str(data.get("suggested_message", "")).strip()
    is_valid, _ = validate_commit_message(llm_msg)
    if not is_valid or not llm_msg.startswith(f"{llm_prefix}:"):
        rel_files = files_by_category.get(llm_prefix) or parsed.files
        llm_msg = generate_commit_message(parsed, llm_prefix, relevant_files=rel_files)

    raw_sec = data.get("secondary_prefixes")
    if isinstance(raw_sec, list):
        sec_prefixes = [
            str(p).strip().lower()
            for p in raw_sec
            if str(p).strip().lower() in VALID_PREFIXES and str(p).strip().lower() != llm_prefix
        ][:3]
    else:
        sec_prefixes = [p for p in heuristic.secondary_prefixes if p != llm_prefix]

    reasons = {k: list(v) for k, v in heuristic.reasons.items()}
    llm_reason = str(data.get("reasoning", "")).strip()
    if llm_reason:
        reasons.setdefault(llm_prefix, []).insert(0, f"LLM: {llm_reason}")

    is_ambiguous = bool(data.get("is_ambiguous", heuristic.is_ambiguous))
    is_multi = bool(data.get("is_multi_category", heuristic.is_multi_category))
    split_rec = data.get("split_recommendation")
    if not isinstance(split_rec, str) or not split_rec.strip():
        split_rec = heuristic.split_recommendation if is_multi else None

    alt_prefixes = [p for p in sec_prefixes if p != llm_prefix]
    if heuristic.primary_prefix != llm_prefix and heuristic.primary_prefix not in alt_prefixes:
        alt_prefixes.insert(0, heuristic.primary_prefix)
    alternatives = generate_alternatives(parsed, alt_prefixes[:3], files_by_category=files_by_category)

    return ClassificationResult(
        primary_prefix=llm_prefix,
        confidence=llm_conf,
        scores=heuristic.scores,
        is_ambiguous=is_ambiguous,
        is_multi_category=is_multi,
        secondary_prefixes=sec_prefixes,
        reasons=reasons,
        suggested_message=llm_msg,
        alternatives=alternatives,
        split_recommendation=split_rec,
    )


def classify_diff(
    diff_text: str,
    use_llm: bool = True,
    name_status_text: str | None = None,
    repo_root: Path | None = None,
) -> ClassificationResult:
    """Classify a unified Git diff string into a wHACKiest ClassificationResult."""
    parsed = parse_diff(diff_text, name_status_text=name_status_text)
    result, files_by_category = _heuristic_classify(parsed)
    if use_llm and not parsed.is_empty:
        result = _refine_with_llm(parsed, result, files_by_category, repo_root=repo_root)
    return result


def classify_staged(
    repo_root: Path | None = None,
    use_llm: bool = True,
) -> ClassificationResult:
    """Inspect staged Git changes in `repo_root` and return a ClassificationResult."""
    diff_text, name_status_text = get_staged_diff(repo_root=repo_root)
    return classify_diff(
        diff_text,
        use_llm=use_llm,
        name_status_text=name_status_text,
        repo_root=repo_root,
    )
