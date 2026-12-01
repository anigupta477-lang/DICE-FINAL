from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class CategoryInfo:
    """Metadata describing one of the 9 wHACKiest commit categories."""

    prefix: str
    name: str
    purpose: str
    examples: tuple[str, ...]


CATEGORIES: dict[str, CategoryInfo] = {
    "whack": CategoryInfo(
        prefix="whack",
        name="New Features",
        purpose="New features and user-facing capabilities",
        examples=(
            "whack: add google login",
            "whack: add webhook notification endpoint",
        ),
    ),
    "unbreak": CategoryInfo(
        prefix="unbreak",
        name="Bug Fixes",
        purpose="Bug fixes, crash resolutions, and edge-case repairs",
        examples=(
            "unbreak: resolve API timeout issue",
            "unbreak: handle null token in auth middleware",
        ),
    ),
    "polish": CategoryInfo(
        prefix="polish",
        name="UI/UX Improvements",
        purpose="UI/UX refinements, styling, layout, and accessibility",
        examples=(
            "polish: improve dashboard layout",
            "polish: refine dark mode contrast and spacing",
        ),
    ),
    "brainwave": CategoryInfo(
        prefix="brainwave",
        name="AI/ML Implementations",
        purpose="AI/ML models, inference pipelines, prompts, and embeddings",
        examples=(
            "brainwave: implement prediction pipeline",
            "brainwave: add semantic embedding reranker",
        ),
    ),
    "experiment": CategoryInfo(
        prefix="experiment",
        name="Experiments & Prototypes",
        purpose="Experiments, spikes, and exploratory prototypes",
        examples=(
            "experiment: prototype vector cache",
            "experiment: spike streaming parser benchmark",
        ),
    ),
    "blueprint": CategoryInfo(
        prefix="blueprint",
        name="Architecture & Refactoring",
        purpose="Architecture changes, restructuring, and refactoring",
        examples=(
            "blueprint: restructure auth middleware",
            "blueprint: extract storage repository interface",
        ),
    ),
    "scribble": CategoryInfo(
        prefix="scribble",
        name="Documentation",
        purpose="Documentation, README updates, guides, and comments",
        examples=(
            "scribble: update installation guide",
            "scribble: document commit hook configuration",
        ),
    ),
    "tune": CategoryInfo(
        prefix="tune",
        name="Performance Improvements",
        purpose="Performance optimizations, caching, and resource efficiency",
        examples=(
            "tune: optimize database query batching",
            "tune: memoize diff symbol extraction",
        ),
    ),
    "checkpoint": CategoryInfo(
        prefix="checkpoint",
        name="Testing & Validation",
        purpose="Unit, integration, end-to-end tests, and validation",
        examples=(
            "checkpoint: add checkout flow unit tests",
            "checkpoint: cover hook validation edge cases",
        ),
    ),
}

VALID_PREFIXES: tuple[str, ...] = tuple(CATEGORIES.keys())

DEFAULT_MODELS: dict[str, str] = {
    "openai": "gpt-4o-mini",
    "gemini": "gemini-2.0-flash",
    "anthropic": "claude-3-5-haiku-latest",
}


@dataclass
class WhackiestConfig:
    """Runtime configuration for wHACKiest tools."""

    llm_provider: str | None = None
    llm_model: str | None = None
    llm_base_url: str | None = None
    llm_api_key: str | None = None
    no_llm: bool = False
    problem_file: str = "PROBLEM_STATEMENT.md"
    readme_path: str = "README.md"
    project_name: str | None = None
    problem_statement: str | None = None
    max_diff_chars: int = 8000
    timeout_seconds: int = 25


def _parse_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off", ""}:
            return False
    return None


def _clean_str(value: Any) -> str | None:
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return None


def _read_dotenv(repo_root: Path) -> dict[str, str]:
    """Read key=value pairs from an optional `.env` file in repo_root."""
    dotenv_path = repo_root / ".env"
    if not dotenv_path.is_file():
        return {}
    values: dict[str, str] = {}
    try:
        lines = dotenv_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}

    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if not key:
            continue
        if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
            val = val[1:-1]
        values[key] = val
    return values


def _read_json_config(repo_root: Path) -> dict[str, Any]:
    config_path = repo_root / ".whackiest.json"
    if not config_path.is_file():
        return {}
    try:
        raw = config_path.read_text(encoding="utf-8")
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (OSError, json.JSONDecodeError, ValueError):
        return {}


def load_config(repo_root: Path | None = None) -> WhackiestConfig:
    """Load wHACKiest configuration from optional `.whackiest.json`, `.env`, and environment variables."""
    root = Path(repo_root).resolve() if repo_root is not None else Path.cwd().resolve()
    data = _read_json_config(root)
    dotenv = _read_dotenv(root)

    def get_env(key: str) -> str | None:
        val = os.environ.get(key)
        if val is not None:
            return val
        return dotenv.get(key)

    cfg = WhackiestConfig()

    if (provider := _clean_str(data.get("llm_provider"))) is not None:
        cfg.llm_provider = provider.lower()
    if (model := _clean_str(data.get("llm_model"))) is not None:
        cfg.llm_model = model
    if (base_url := _clean_str(data.get("llm_base_url"))) is not None:
        cfg.llm_base_url = base_url
    if (api_key := _clean_str(data.get("llm_api_key"))) is not None:
        cfg.llm_api_key = api_key
    if (no_llm := _parse_bool(data.get("no_llm"))) is not None:
        cfg.no_llm = no_llm
    if (problem_file := _clean_str(data.get("problem_file"))) is not None:
        cfg.problem_file = problem_file
    if (readme_path := _clean_str(data.get("readme_path"))) is not None:
        cfg.readme_path = readme_path
    if (project_name := _clean_str(data.get("project_name"))) is not None:
        cfg.project_name = project_name
    if (problem_statement := _clean_str(data.get("problem_statement"))) is not None:
        cfg.problem_statement = problem_statement

    if isinstance(data.get("max_diff_chars"), int) and data["max_diff_chars"] > 0:
        cfg.max_diff_chars = data["max_diff_chars"]
    if isinstance(data.get("timeout_seconds"), int) and data["timeout_seconds"] > 0:
        cfg.timeout_seconds = data["timeout_seconds"]

    # Environment variable overrides (os.environ takes precedence over .env)
    env_no_llm = get_env("WHACKIEST_NO_LLM")
    if env_no_llm is not None:
        parsed_no_llm = _parse_bool(env_no_llm)
        if parsed_no_llm is not None:
            cfg.no_llm = parsed_no_llm

    if env_provider := _clean_str(get_env("WHACKIEST_LLM_PROVIDER")):
        cfg.llm_provider = env_provider.lower()
    if env_model := _clean_str(get_env("WHACKIEST_LLM_MODEL")):
        cfg.llm_model = env_model
    if env_base_url := _clean_str(get_env("WHACKIEST_LLM_BASE_URL")):
        cfg.llm_base_url = env_base_url
    if env_api_key := _clean_str(get_env("WHACKIEST_LLM_API_KEY")):
        cfg.llm_api_key = env_api_key

    # Provider-specific API keys and provider auto-detection
    openai_key = _clean_str(get_env("OPENAI_API_KEY"))
    gemini_key = _clean_str(get_env("GEMINI_API_KEY"))
    anthropic_key = _clean_str(get_env("ANTHROPIC_API_KEY"))

    provider_keys: dict[str, str | None] = {
        "openai": openai_key,
        "gemini": gemini_key,
        "anthropic": anthropic_key,
    }

    if cfg.llm_provider is None:
        if openai_key:
            cfg.llm_provider = "openai"
        elif gemini_key:
            cfg.llm_provider = "gemini"
        elif anthropic_key:
            cfg.llm_provider = "anthropic"
        elif cfg.llm_api_key:
            cfg.llm_provider = "openai"

    if cfg.llm_api_key is None and cfg.llm_provider is not None:
        cfg.llm_api_key = provider_keys.get(cfg.llm_provider)

    if cfg.llm_model is None and cfg.llm_provider is not None:
        cfg.llm_model = DEFAULT_MODELS.get(cfg.llm_provider, DEFAULT_MODELS["openai"])

    return cfg
