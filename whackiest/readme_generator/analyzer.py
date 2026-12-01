"""Repository analyzer for the wHACKiest personalized README generator.

Walks a repository, reads manifests, source files, git history, and any
available hackathon problem statement to classify the project domain and
extract concrete, non-generic facts for README generation.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import subprocess
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    import tomllib  # Python 3.11+
except ImportError:  # pragma: no cover
    tomllib = None  # type: ignore[assignment]


SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        "env",
        ".env",
        "dist",
        "build",
        ".next",
        ".nuxt",
        ".svelte-kit",
        ".tox",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "target",
        ".idea",
        ".vscode",
        "coverage",
        "htmlcov",
        ".eggs",
        "vendor",
        "site-packages",
    }
)

EXTENSION_LANGUAGES: dict[str, str] = {
    ".py": "Python",
    ".ipynb": "Jupyter Notebook",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".mjs": "JavaScript",
    ".cjs": "JavaScript",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".go": "Go",
    ".rs": "Rust",
    ".java": "Java",
    ".kt": "Kotlin",
    ".cs": "C#",
    ".cpp": "C++",
    ".cc": "C++",
    ".c": "C",
    ".h": "C/C++",
    ".rb": "Ruby",
    ".php": "PHP",
    ".swift": "Swift",
    ".sol": "Solidity",
    ".sql": "SQL",
    ".sh": "Shell",
    ".bash": "Shell",
    ".ps1": "PowerShell",
    ".html": "HTML",
    ".css": "CSS",
    ".scss": "SCSS",
    ".vue": "Vue",
    ".svelte": "Svelte",
    ".r": "R",
    ".R": "R",
    ".dart": "Dart",
    ".yml": "YAML",
    ".yaml": "YAML",
}

SOURCE_SCAN_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".py",
        ".ipynb",
        ".js",
        ".jsx",
        ".ts",
        ".tsx",
        ".go",
        ".rs",
        ".java",
        ".sol",
        ".sql",
        ".vue",
        ".svelte",
        ".sh",
    }
)

PROBLEM_STATEMENT_CANDIDATES: tuple[str, ...] = (
    "PROBLEM_STATEMENT.md",
    "PROBLEM.md",
    "HACKATHON.md",
    "problem_statement.md",
    "problem.md",
    "hackathon.md",
)

WHACKIEST_PREFIXES: tuple[str, ...] = (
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

# Domain dependency / library signals
AI_ML_PACKAGES: dict[str, str] = {
    "torch": "PyTorch",
    "pytorch": "PyTorch",
    "tensorflow": "TensorFlow",
    "keras": "Keras",
    "scikit-learn": "scikit-learn",
    "sklearn": "scikit-learn",
    "transformers": "Hugging Face Transformers",
    "diffusers": "Diffusers",
    "datasets": "Hugging Face Datasets",
    "xgboost": "XGBoost",
    "lightgbm": "LightGBM",
    "catboost": "CatBoost",
    "langchain": "LangChain",
    "llama-index": "LlamaIndex",
    "llamaindex": "LlamaIndex",
    "openai": "OpenAI SDK",
    "anthropic": "Anthropic SDK",
    "google-generativeai": "Google Gemini SDK",
    "google-genai": "Google GenAI SDK",
    "sentence-transformers": "Sentence Transformers",
    "faiss": "FAISS",
    "faiss-cpu": "FAISS",
    "chromadb": "ChromaDB",
    "pinecone": "Pinecone",
    "qdrant-client": "Qdrant",
    "spacy": "spaCy",
    "nltk": "NLTK",
    "opencv-python": "OpenCV",
    "cv2": "OpenCV",
    "ultralytics": "Ultralytics YOLO",
    "mlflow": "MLflow",
    "wandb": "Weights & Biases",
    "optuna": "Optuna",
    "onnx": "ONNX",
    "onnxruntime": "ONNX Runtime",
    "numpy": "NumPy",
    "pandas": "pandas",
    "scipy": "SciPy",
    "matplotlib": "Matplotlib",
    "seaborn": "Seaborn",
    "jax": "JAX",
}

FINTECH_PACKAGES: dict[str, str] = {
    "stripe": "Stripe",
    "plaid": "Plaid",
    "plaid-python": "Plaid",
    "razorpay": "Razorpay",
    "paypalrestsdk": "PayPal",
    "braintree": "Braintree",
    "web3": "Web3",
    "ethers": "Ethers.js",
    "viem": "Viem",
    "hardhat": "Hardhat",
    "foundry": "Foundry",
    "ccxt": "CCXT",
    "yfinance": "yfinance",
    "alpaca-trade-api": "Alpaca",
    "quantlib": "QuantLib",
    "cryptography": "cryptography",
    "pycryptodome": "PyCryptodome",
    "jose": "JOSE / JWT",
    "pyjwt": "PyJWT",
    "jsonwebtoken": "jsonwebtoken",
    "decimal": "Decimal Precision",
}

WEB_FRONTEND_PACKAGES: dict[str, str] = {
    "react": "React",
    "react-dom": "React",
    "next": "Next.js",
    "vue": "Vue.js",
    "nuxt": "Nuxt",
    "svelte": "Svelte",
    "@sveltejs/kit": "SvelteKit",
    "@angular/core": "Angular",
    "solid-js": "SolidJS",
    "astro": "Astro",
    "vite": "Vite",
    "tailwindcss": "Tailwind CSS",
    "styled-components": "styled-components",
    "redux": "Redux",
    "@reduxjs/toolkit": "Redux Toolkit",
    "zustand": "Zustand",
    "react-router-dom": "React Router",
    "axios": "Axios",
    "streamlit": "Streamlit",
    "gradio": "Gradio",
}

WEB_BACKEND_PACKAGES: dict[str, str] = {
    "fastapi": "FastAPI",
    "uvicorn": "Uvicorn",
    "django": "Django",
    "flask": "Flask",
    "starlette": "Starlette",
    "express": "Express.js",
    "fastify": "Fastify",
    "@nestjs/core": "NestJS",
    "koa": "Koa",
    "hono": "Hono",
    "prisma": "Prisma",
    "@prisma/client": "Prisma",
    "sqlalchemy": "SQLAlchemy",
    "mongoose": "Mongoose",
    "sequelize": "Sequelize",
    "drizzle-orm": "Drizzle ORM",
    "pydantic": "Pydantic",
    "graphql": "GraphQL",
    "apollo-server": "Apollo GraphQL",
    "gin-gonic/gin": "Gin",
    "actix-web": "Actix Web",
    "axum": "Axum",
}

DEV_TOOL_PACKAGES: dict[str, str] = {
    "click": "Click",
    "typer": "Typer",
    "rich": "Rich",
    "argparse": "argparse",
    "commander": "Commander.js",
    "yargs": "Yargs",
    "inquirer": "Inquirer.js",
    "chalk": "Chalk",
    "ora": "Ora",
    "clap": "Clap",
    "cobra": "Cobra",
    "pre-commit": "pre-commit",
    "husky": "Husky",
    "lint-staged": "lint-staged",
    "eslint": "ESLint",
    "ruff": "Ruff",
    "mypy": "mypy",
    "pytest": "pytest",
    "tree-sitter": "Tree-sitter",
    "ast": "Python AST",
}

DATA_PIPELINE_PACKAGES: dict[str, str] = {
    "apache-airflow": "Apache Airflow",
    "airflow": "Apache Airflow",
    "prefect": "Prefect",
    "dagster": "Dagster",
    "dbt-core": "dbt",
    "pyspark": "PySpark",
    "polars": "Polars",
    "dask": "Dask",
    "kafka-python": "Apache Kafka",
    "confluent-kafka": "Apache Kafka",
    "duckdb": "DuckDB",
    "sqlalchemy": "SQLAlchemy",
    "great-expectations": "Great Expectations",
}


@dataclass
class ProjectProfile:
    """Structured analysis of a repository for tailored README generation."""

    repo_root: Path
    name: str
    description: str
    problem_statement: str = ""
    problem_statement_source: str | None = None
    primary_category: str = "web_app"
    secondary_categories: list[str] = field(default_factory=list)
    category_scores: dict[str, float] = field(default_factory=dict)
    category_confidence: float = 0.5
    languages: dict[str, int] = field(default_factory=dict)
    total_files: int = 0
    frameworks: list[str] = field(default_factory=list)
    libraries: list[str] = field(default_factory=list)
    tools: list[str] = field(default_factory=list)
    entry_points: list[str] = field(default_factory=list)
    api_routes: list[str] = field(default_factory=list)
    ml_artifacts: dict[str, list[str]] = field(
        default_factory=lambda: {
            "models": [],
            "datasets": [],
            "metrics": [],
            "pipelines": [],
        }
    )
    fintech_artifacts: dict[str, list[str]] = field(
        default_factory=lambda: {
            "workflows": [],
            "security": [],
            "compliance": [],
            "integrations": [],
        }
    )
    web_artifacts: dict[str, list[str]] = field(
        default_factory=lambda: {
            "pages": [],
            "components": [],
            "frontend_stack": [],
            "backend_stack": [],
        }
    )
    dev_tool_artifacts: dict[str, list[str]] = field(
        default_factory=lambda: {
            "cli_commands": [],
            "git_hooks": [],
            "github_actions": [],
            "integrations": [],
        }
    )
    data_artifacts: dict[str, list[str]] = field(
        default_factory=lambda: {
            "pipelines": [],
            "sources": [],
            "transforms": [],
        }
    )
    key_features: list[str] = field(default_factory=list)
    install_commands: list[str] = field(default_factory=list)
    run_commands: list[str] = field(default_factory=list)
    test_commands: list[str] = field(default_factory=list)
    env_vars: list[str] = field(default_factory=list)
    directory_tree: str = ""
    recent_commits: list[dict[str, str]] = field(default_factory=list)
    commits_by_prefix: dict[str, list[str]] = field(default_factory=dict)
    has_dockerfile: bool = False
    has_github_actions: bool = False
    has_git_hooks: bool = False
    license_name: str | None = None
    key_files: list[str] = field(default_factory=list)

    def to_summary_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable summary of concrete facts for LLM prompts."""
        return {
            "name": self.name,
            "description": self.description,
            "problem_statement": self.problem_statement[:1800],
            "primary_category": self.primary_category,
            "secondary_categories": self.secondary_categories,
            "category_confidence": round(self.category_confidence, 2),
            "languages": self.languages,
            "total_files": self.total_files,
            "frameworks": self.frameworks[:15],
            "libraries": self.libraries[:20],
            "tools": self.tools[:15],
            "entry_points": self.entry_points[:15],
            "api_routes": self.api_routes[:15],
            "ml_artifacts": self.ml_artifacts,
            "fintech_artifacts": self.fintech_artifacts,
            "web_artifacts": self.web_artifacts,
            "dev_tool_artifacts": self.dev_tool_artifacts,
            "data_artifacts": self.data_artifacts,
            "key_features": self.key_features[:12],
            "install_commands": self.install_commands[:6],
            "run_commands": self.run_commands[:8],
            "test_commands": self.test_commands[:4],
            "env_vars": self.env_vars[:12],
            "has_dockerfile": self.has_dockerfile,
            "has_github_actions": self.has_github_actions,
            "has_git_hooks": self.has_git_hooks,
            "license_name": self.license_name,
            "key_files": self.key_files[:25],
            "commits_by_prefix": {
                k: v[:4] for k, v in self.commits_by_prefix.items()
            },
        }


def _safe_read_text(path: Path, max_bytes: int = 65536) -> str:
    """Read UTF-8 text safely, ignoring decode errors and capping size."""
    try:
        with path.open("rb") as fh:
            raw = fh.read(max_bytes)
        return raw.decode("utf-8", errors="ignore")
    except OSError:
        return ""


def _dedupe_preserve(items: list[str]) -> list[str]:
    """Deduplicate strings preserving first-seen order (case-insensitive key)."""
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        cleaned = item.strip()
        if not cleaned:
            continue
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            result.append(cleaned)
    return result


def _load_gitignore_patterns(repo_root: Path) -> list[str]:
    """Load simple gitignore patterns from the repository root."""
    gitignore = repo_root / ".gitignore"
    if not gitignore.is_file():
        return []
    patterns: list[str] = []
    for line in _safe_read_text(gitignore).splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("!"):
            continue
        patterns.append(stripped.rstrip("/"))
    return patterns


def _is_ignored(rel_posix: str, name: str, patterns: list[str]) -> bool:
    """Check whether a relative POSIX path or basename matches gitignore patterns."""
    if name in SKIP_DIRS or name.endswith(".egg-info"):
        return True
    for pat in patterns:
        if "/" in pat:
            clean_pat = pat.lstrip("/")
            if fnmatch.fnmatch(rel_posix, clean_pat) or rel_posix.startswith(
                clean_pat + "/"
            ):
                return True
        else:
            if fnmatch.fnmatch(name, pat) or fnmatch.fnmatch(rel_posix, f"*/{pat}"):
                return True
    return False


def _discover_problem_statement(
    repo_root: Path,
    problem_statement_file: Path | None = None,
    problem_statement_text: str | None = None,
) -> tuple[str, str | None]:
    """Locate and read the hackathon problem statement."""
    if problem_statement_text and problem_statement_text.strip():
        return problem_statement_text.strip(), "inline"

    if problem_statement_file is not None:
        candidate = (
            problem_statement_file
            if problem_statement_file.is_absolute()
            else repo_root / problem_statement_file
        )
        if candidate.is_file():
            text = _safe_read_text(candidate, max_bytes=32768).strip()
            if text:
                try:
                    rel = candidate.relative_to(repo_root).as_posix()
                except ValueError:
                    rel = str(candidate)
                return text, rel

    for filename in PROBLEM_STATEMENT_CANDIDATES:
        candidate = repo_root / filename
        if candidate.is_file():
            text = _safe_read_text(candidate, max_bytes=32768).strip()
            if text:
                return text, filename

    whackiest_cfg = repo_root / ".whackiest.json"
    if whackiest_cfg.is_file():
        try:
            data = json.loads(_safe_read_text(whackiest_cfg))
            ps = data.get("problem_statement")
            if isinstance(ps, str) and ps.strip():
                maybe_path = repo_root / ps.strip()
                if maybe_path.is_file():
                    return _safe_read_text(maybe_path, max_bytes=32768).strip(), ps.strip()
                return ps.strip(), ".whackiest.json"
        except (ValueError, TypeError):
            pass

    return "", None


def _extract_first_paragraph(markdown_text: str) -> str:
    """Extract a clean one-paragraph summary from markdown text."""
    lines: list[str] = []
    for line in markdown_text.splitlines():
        stripped = line.strip()
        if not stripped:
            if lines:
                break
            continue
        if stripped.startswith("#") or stripped.startswith("<!--") or stripped.startswith("!["):
            continue
        if stripped.startswith(("- ", "* ", "|", "```", "---")):
            if lines:
                break
            continue
        lines.append(stripped)
    summary = " ".join(lines)
    summary = re.sub(r"\s+", " ", summary).strip()
    if len(summary) > 320:
        summary = summary[:317].rsplit(" ", 1)[0] + "..."
    return summary


def _walk_repository(repo_root: Path, gitignore_patterns: list[str]) -> list[Path]:
    """Walk the repository returning non-ignored files in deterministic sorted order."""
    files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(repo_root):
        current = Path(dirpath)
        rel_dir = current.relative_to(repo_root)
        # Filter directories in-place so os.walk doesn't descend into skipped trees
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            rel_posix = (rel_dir / d).as_posix() if str(rel_dir) != "." else d
            if not _is_ignored(rel_posix, d, gitignore_patterns):
                kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            rel_posix = (rel_dir / fname).as_posix() if str(rel_dir) != "." else fname
            if not _is_ignored(rel_posix, fname, gitignore_patterns):
                files.append(current / fname)
    return files


def _build_directory_tree(repo_root: Path, files: list[Path], max_depth: int = 2, max_entries: int = 40) -> str:
    """Build a compact ASCII directory tree of the repository."""
    tree_nodes: dict[str, set[str]] = {}
    top_files: list[str] = []

    for f in files:
        rel = f.relative_to(repo_root)
        parts = rel.parts
        if len(parts) == 1:
            top_files.append(parts[0])
        else:
            top_dir = parts[0]
            tree_nodes.setdefault(top_dir, set())
            if len(parts) == 2:
                tree_nodes[top_dir].add(parts[1])
            elif max_depth >= 2:
                tree_nodes[top_dir].add(parts[1] + "/")

    lines: list[str] = [f"{repo_root.name}/"]
    count = 0

    for d in sorted(tree_nodes.keys()):
        if count >= max_entries:
            lines.append("└── ...")
            break
        lines.append(f"├── {d}/")
        count += 1
        children = sorted(tree_nodes[d])
        for idx, child in enumerate(children[:8]):
            if count >= max_entries:
                break
            connector = "└──" if idx == min(len(children), 8) - 1 and len(children) <= 8 else "├──"
            lines.append(f"│   {connector} {child}")
            count += 1
        if len(children) > 8 and count < max_entries:
            lines.append(f"│   └── ... ({len(children) - 8} more)")
            count += 1

    for idx, fname in enumerate(sorted(top_files)):
        if count >= max_entries:
            lines.append("└── ...")
            break
        connector = "└──" if idx == len(top_files) - 1 else "├──"
        lines.append(f"{connector} {fname}")
        count += 1

    return "\n".join(lines)


def _parse_pyproject(path: Path) -> dict[str, Any]:
    """Parse pyproject.toml using tomllib (with regex fallback)."""
    text = _safe_read_text(path)
    if not text:
        return {}
    if tomllib is not None:
        try:
            return tomllib.loads(text)
        except Exception:
            pass
    # Simple regex fallback for Python 3.10
    result: dict[str, Any] = {"project": {}}
    name_m = re.search(r'(?m)^name\s*=\s*["\']([^"\']+)["\']', text)
    desc_m = re.search(r'(?m)^description\s*=\s*["\']([^"\']+)["\']', text)
    if name_m:
        result["project"]["name"] = name_m.group(1)
    if desc_m:
        result["project"]["description"] = desc_m.group(1)
    return result


def _parse_requirements_txt(path: Path) -> list[str]:
    """Extract normalized package names from a requirements.txt file."""
    pkgs: list[str] = []
    for line in _safe_read_text(path).splitlines():
        line = line.split("#", 1)[0].strip()
        if not line or line.startswith(("-", "git+", "http://", "https://")):
            continue
        pkg = re.split(r"[=<>!~;\[\s]", line, maxsplit=1)[0].strip().lower()
        if pkg:
            pkgs.append(pkg)
    return pkgs


def _extract_notebook_code(path: Path) -> str:
    """Extract code and markdown cell text from a Jupyter notebook."""
    raw = _safe_read_text(path, max_bytes=131072)
    try:
        nb = json.loads(raw)
        chunks: list[str] = []
        for cell in nb.get("cells", [])[:40]:
            src = cell.get("source", [])
            if isinstance(src, list):
                chunks.append("".join(src))
            elif isinstance(src, str):
                chunks.append(src)
        return "\n".join(chunks)
    except (ValueError, TypeError):
        return ""


def _read_git_commits(repo_root: Path, limit: int = 20) -> tuple[list[dict[str, str]], dict[str, list[str]]]:
    """Read recent git commits and group any wHACKiest-prefixed commits."""
    if not (repo_root / ".git").exists():
        return [], {}
    try:
        proc = subprocess.run(
            ["git", "log", f"-n{limit}", "--pretty=format:%h|%cs|%s"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=5,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return [], {}
    except (OSError, subprocess.SubprocessError):
        return [], {}

    commits: list[dict[str, str]] = []
    by_prefix: dict[str, list[str]] = {}
    prefix_re = re.compile(
        r"^(" + "|".join(WHACKIEST_PREFIXES) + r")(?:\([^)]+\))?:\s*(.+)$",
        re.IGNORECASE,
    )

    for line in proc.stdout.splitlines():
        parts = line.split("|", 2)
        if len(parts) != 3:
            continue
        short_hash, date_str, subject = parts[0].strip(), parts[1].strip(), parts[2].strip()
        m = prefix_re.match(subject)
        prefix = m.group(1).lower() if m else ""
        commits.append(
            {
                "hash": short_hash,
                "date": date_str,
                "prefix": prefix,
                "message": subject,
            }
        )
        if prefix:
            by_prefix.setdefault(prefix, []).append(m.group(2).strip())  # type: ignore[union-attr]

    return commits, by_prefix


def _detect_license(repo_root: Path) -> str | None:
    """Detect common open-source licenses from LICENSE file."""
    for name in ("LICENSE", "LICENSE.md", "LICENSE.txt"):
        p = repo_root / name
        if p.is_file():
            head = _safe_read_text(p, max_bytes=2048).lower()
            if "mit license" in head:
                return "MIT"
            if "apache license" in head:
                return "Apache-2.0"
            if "gnu general public license" in head:
                return "GPL-3.0" if "version 3" in head else "GPL"
            if "bsd 3-clause" in head:
                return "BSD-3-Clause"
            if "bsd 2-clause" in head:
                return "BSD-2-Clause"
            if "isc license" in head:
                return "ISC"
            return "Custom License"
    return None


def _parse_action_yml(path: Path) -> dict[str, Any]:
    """Lightweight regex parser for GitHub Action action.yml."""
    text = _safe_read_text(path)
    info: dict[str, Any] = {"name": "", "description": "", "inputs": [], "outputs": []}
    name_m = re.search(r"(?m)^name:\s*['\"]?([^'\"\n]+)['\"]?", text)
    desc_m = re.search(r"(?m)^description:\s*['\"]?([^'\"\n]+)['\"]?", text)
    if name_m:
        info["name"] = name_m.group(1).strip()
    if desc_m:
        info["description"] = desc_m.group(1).strip()

    in_section: str | None = None
    for line in text.splitlines():
        if re.match(r"^inputs:\s*$", line):
            in_section = "inputs"
            continue
        if re.match(r"^outputs:\s*$", line):
            in_section = "outputs"
            continue
        if re.match(r"^[a-zA-Z0-9_-]+:", line):
            in_section = None
            continue
        if in_section in ("inputs", "outputs"):
            m = re.match(r"^  ([a-zA-Z0-9_-]+):\s*$", line)
            if m:
                info[in_section].append(m.group(1))
    return info


def analyze_repository(
    repo_root: Path,
    problem_statement_file: Path | None = None,
    problem_statement_text: str | None = None,
) -> ProjectProfile:
    """Analyze a repository and return a structured ProjectProfile."""
    root = Path(repo_root).resolve()
    gitignore_patterns = _load_gitignore_patterns(root)
    files = _walk_repository(root, gitignore_patterns)

    problem_statement, ps_source = _discover_problem_statement(
        root,
        problem_statement_file=problem_statement_file,
        problem_statement_text=problem_statement_text,
    )

    # Language counts & relative paths
    lang_counts: Counter[str] = Counter()
    rel_paths: list[str] = []
    for f in files:
        rel = f.relative_to(root).as_posix()
        rel_paths.append(rel)
        lang = EXTENSION_LANGUAGES.get(f.suffix)
        if lang:
            lang_counts[lang] += 1

    sorted_languages = dict(lang_counts.most_common())

    # Accumulators
    project_name = root.name
    project_desc = ""
    raw_packages: set[str] = set()
    frameworks: list[str] = []
    libraries: list[str] = []
    tools: list[str] = []
    entry_points: list[str] = []
    api_routes: list[str] = []
    install_commands: list[str] = []
    run_commands: list[str] = []
    test_commands: list[str] = []
    env_vars: list[str] = []
    key_features: list[str] = []
    key_files: list[str] = []

    ml_models: list[str] = []
    ml_datasets: list[str] = []
    ml_metrics: list[str] = []
    ml_pipelines: list[str] = []

    ft_workflows: list[str] = []
    ft_security: list[str] = []
    ft_compliance: list[str] = []
    ft_integrations: list[str] = []

    web_pages: list[str] = []
    web_components: list[str] = []
    web_frontend: list[str] = []
    web_backend: list[str] = []

    dt_cli_commands: list[str] = []
    dt_git_hooks: list[str] = []
    dt_github_actions: list[str] = []
    dt_integrations: list[str] = []

    data_pipelines: list[str] = []
    data_sources: list[str] = []
    data_transforms: list[str] = []

    has_dockerfile = False
    has_github_actions = False
    has_git_hooks = False

    # --- 1. Manifest inspection ---
    pyproject_path = root / "pyproject.toml"
    if pyproject_path.is_file():
        key_files.append("pyproject.toml")
        pp = _parse_pyproject(pyproject_path)
        proj = pp.get("project", {}) if isinstance(pp, dict) else {}
        if isinstance(proj, dict):
            if proj.get("name"):
                project_name = str(proj["name"])
            if proj.get("description"):
                project_desc = str(proj["description"])
            for dep in proj.get("dependencies", []) or []:
                pkg = re.split(r"[=<>!~;\[\s]", str(dep), maxsplit=1)[0].strip().lower()
                if pkg:
                    raw_packages.add(pkg)
            scripts = proj.get("scripts", {})
            if isinstance(scripts, dict):
                for cmd_name, target in scripts.items():
                    entry_points.append(f"`{cmd_name}` (`{target}`)")
                    dt_cli_commands.append(cmd_name)
                    run_commands.append(f"{cmd_name} --help")
        install_commands.append("pip install -e .")

    for req_name in ("requirements.txt", "requirements-dev.txt"):
        req_path = root / req_name
        if req_path.is_file():
            key_files.append(req_name)
            for pkg in _parse_requirements_txt(req_path):
                raw_packages.add(pkg)
            if req_name == "requirements.txt":
                install_commands.append("pip install -r requirements.txt")

    pkg_json_path = root / "package.json"
    if pkg_json_path.is_file():
        key_files.append("package.json")
        try:
            pj = json.loads(_safe_read_text(pkg_json_path))
            if isinstance(pj, dict):
                if pj.get("name") and project_name == root.name:
                    project_name = str(pj["name"])
                if pj.get("description") and not project_desc:
                    project_desc = str(pj["description"])
                for dep_section in ("dependencies", "devDependencies"):
                    deps = pj.get(dep_section, {})
                    if isinstance(deps, dict):
                        for pkg in deps.keys():
                            raw_packages.add(pkg.lower())
                scripts = pj.get("scripts", {})
                if isinstance(scripts, dict):
                    for sname in ("dev", "start", "build"):
                        if sname in scripts:
                            run_commands.append(f"npm run {sname}")
                    if "test" in scripts:
                        test_commands.append("npm test")
                    for sname in list(scripts.keys())[:6]:
                        entry_points.append(f"`npm run {sname}`")
                bin_field = pj.get("bin")
                if isinstance(bin_field, str):
                    dt_cli_commands.append(project_name)
                elif isinstance(bin_field, dict):
                    for bname in bin_field.keys():
                        dt_cli_commands.append(bname)
                        entry_points.append(f"`{bname}`")
        except (ValueError, TypeError):
            pass
        install_commands.append("npm install")

    cargo_path = root / "Cargo.toml"
    if cargo_path.is_file():
        key_files.append("Cargo.toml")
        cargo_text = _safe_read_text(cargo_path)
        m_name = re.search(r'(?m)^name\s*=\s*"([^"]+)"', cargo_text)
        m_desc = re.search(r'(?m)^description\s*=\s*"([^"]+)"', cargo_text)
        if m_name and project_name == root.name:
            project_name = m_name.group(1)
        if m_desc and not project_desc:
            project_desc = m_desc.group(1)
        for dep_m in re.finditer(r"(?m)^([a-zA-Z0-9_-]+)\s*=", cargo_text):
            raw_packages.add(dep_m.group(1).lower())
        install_commands.append("cargo build --release")
        test_commands.append("cargo test")

    gomod_path = root / "go.mod"
    if gomod_path.is_file():
        key_files.append("go.mod")
        gomod_text = _safe_read_text(gomod_path)
        for req_m in re.finditer(r"^\s*([a-zA-Z0-9._/-]+)\s+v\d+", gomod_text, re.MULTILINE):
            raw_packages.add(req_m.group(1).lower())
        install_commands.append("go build ./...")
        test_commands.append("go test ./...")

    if (root / "Dockerfile").is_file() or (root / "docker-compose.yml").is_file():
        has_dockerfile = True
        tools.append("Docker")
        if (root / "Dockerfile").is_file():
            key_files.append("Dockerfile")
        if (root / "docker-compose.yml").is_file():
            key_files.append("docker-compose.yml")
            run_commands.append("docker compose up --build")

    action_yml_path = root / "action.yml"
    if not action_yml_path.is_file():
        action_yml_path = root / "action.yaml"
    if action_yml_path.is_file():
        has_github_actions = True
        key_files.append(action_yml_path.name)
        tools.append("GitHub Actions")
        action_info = _parse_action_yml(action_yml_path)
        action_label = action_info["name"] or "Reusable GitHub Action"
        if action_info["inputs"]:
            dt_github_actions.append(
                f"`{action_yml_path.name}` — {action_label} (inputs: {', '.join(action_info['inputs'][:6])})"
            )
        else:
            dt_github_actions.append(f"`{action_yml_path.name}` — {action_label}")
        dt_integrations.append("Reusable GitHub Action (`action.yml`)")

    precommit_yaml = root / ".pre-commit-hooks.yaml"
    if precommit_yaml.is_file():
        has_git_hooks = True
        key_files.append(".pre-commit-hooks.yaml")
        tools.append("pre-commit")
        dt_integrations.append("pre-commit framework (`.pre-commit-hooks.yaml`)")

    workflows_dir = root / ".github" / "workflows"
    if workflows_dir.is_dir():
        for wf in sorted(workflows_dir.glob("*.y*ml")):
            has_github_actions = True
            rel_wf = wf.relative_to(root).as_posix()
            key_files.append(rel_wf)
            wf_text = _safe_read_text(wf, max_bytes=4096)
            m_wf = re.search(r"(?m)^name:\s*['\"]?([^'\"\n]+)['\"]?", wf_text)
            wf_name = m_wf.group(1).strip() if m_wf else wf.stem
            dt_github_actions.append(f"`{rel_wf}` — {wf_name}")
        if has_github_actions:
            tools.append("GitHub Actions")

    hooks_dir = root / "hooks"
    if hooks_dir.is_dir():
        for hk in sorted(hooks_dir.iterdir()):
            if hk.is_file() and not hk.name.startswith("."):
                has_git_hooks = True
                rel_hk = hk.relative_to(root).as_posix()
                key_files.append(rel_hk)
                dt_git_hooks.append(f"`{hk.name}` (`{rel_hk}`)")
        if has_git_hooks:
            tools.append("Git Hooks")
            dt_integrations.append("Native Git hooks (`hooks/`)")

    # --- 2. Source & structure scan ---
    score_signals: dict[str, float] = {
        "ai_ml": 0.0,
        "fintech": 0.0,
        "web_app": 0.0,
        "dev_tool": 0.0,
        "api_service": 0.0,
        "data_pipeline": 0.0,
    }

    has_tests_dir = False
    scanned_count = 0

    for f in files:
        rel = f.relative_to(root).as_posix()
        rel_lower = rel.lower()
        name_lower = f.name.lower()

        # Structural signals
        if rel_lower.startswith(("tests/", "test/", "__tests__/")):
            has_tests_dir = True

        # Dataset & model file detection
        if f.suffix.lower() in (".csv", ".parquet", ".jsonl", ".tsv", ".arrow") or any(
            seg in rel_lower for seg in ("dataset", "datasets/", "data/raw", "data/processed")
        ):
            if f.suffix.lower() in (".csv", ".parquet", ".jsonl", ".tsv", ".json", ".py"):
                ml_datasets.append(f"`{rel}`")
                data_sources.append(f"`{rel}`")
                score_signals["ai_ml"] += 1.5
                score_signals["data_pipeline"] += 1.5

        if f.suffix.lower() in (".pt", ".pth", ".onnx", ".h5", ".pkl", ".joblib", ".safetensors"):
            ml_models.append(f"`{rel}`")
            score_signals["ai_ml"] += 4.0

        if f.suffix.lower() == ".ipynb":
            ml_pipelines.append(f"`{rel}` (Jupyter notebook)")
            score_signals["ai_ml"] += 3.5

        if f.suffix.lower() == ".sol":
            ft_integrations.append(f"Smart contract `{rel}`")
            score_signals["fintech"] += 5.0

        # Web pages & components
        if any(seg in rel_lower for seg in ("/pages/", "pages/", "/app/", "app/", "views/", "templates/")):
            if f.suffix.lower() in (".tsx", ".jsx", ".ts", ".js", ".vue", ".svelte", ".html"):
                if "api/" in rel_lower or name_lower.startswith("route."):
                    api_routes.append(f"Route handler `{rel}`")
                else:
                    web_pages.append(f"`{rel}`")
                score_signals["web_app"] += 1.5

        if any(seg in rel_lower for seg in ("/components/", "components/")):
            if f.suffix.lower() in (".tsx", ".jsx", ".vue", ".svelte", ".ts", ".js"):
                web_components.append(f"`{f.stem}` (`{rel}`)")
                score_signals["web_app"] += 1.5

        # Filename-based ML/Fintech/DevTool hints
        if any(k in name_lower for k in ("train", "predict", "infer", "evaluate", "eval", "model", "embed", "rag")):
            if f.suffix.lower() in (".py", ".ipynb"):
                ml_pipelines.append(f"`{rel}`")
                key_files.append(rel)
                score_signals["ai_ml"] += 2.5

        if any(k in name_lower for k in ("ledger", "payment", "transaction", "fraud", "kyc", "aml", "wallet", "invoice", "settlement", "compliance", "audit", "reconcil")):
            if f.suffix.lower() in SOURCE_SCAN_EXTENSIONS:
                ft_workflows.append(f"`{rel}`")
                key_files.append(rel)
                score_signals["fintech"] += 3.5

        if any(k in name_lower for k in ("cli", "hook", "linter", "analyzer", "plugin", "generator", "compiler", "scaffold")):
            if f.suffix.lower() in SOURCE_SCAN_EXTENSIONS:
                key_files.append(rel)
                score_signals["dev_tool"] += 2.0

        if any(k in name_lower for k in ("etl", "ingest", "pipeline", "dag", "warehouse", "transform", "extract")):
            if f.suffix.lower() in (".py", ".sql"):
                data_pipelines.append(f"`{rel}`")
                score_signals["data_pipeline"] += 2.5

        # Deep content scan (skip test files for domain pollution except to note test tooling)
        if f.suffix.lower() not in SOURCE_SCAN_EXTENSIONS or scanned_count >= 160:
            continue
        if rel_lower.startswith(("tests/", "test/", "__tests__/")) or name_lower.startswith("test_"):
            continue

        content = _extract_notebook_code(f) if f.suffix.lower() == ".ipynb" else _safe_read_text(f, max_bytes=49152)
        if not content:
            continue
        scanned_count += 1
        # Strip quoted string literals and comments for symbol-level keyword checks so
        # keyword tables or documentation strings don't cause false domain matches.
        code_only = re.sub(r'"""[\s\S]*?"""|\'\'\'[\s\S]*?\'\'\'|"[^"\n]*"|\'[^\'\n]*\'|#[^\n]*', " ", content)
        code_lower = code_only.lower()

        # Imports discovery
        for imp_m in re.finditer(r"(?m)^\s*(?:from|import)\s+([a-zA-Z0-9_]+)", content):
            raw_packages.add(imp_m.group(1).lower())
        for js_imp in re.finditer(r"""(?:from|require\()\s*['"]([@a-zA-Z0-9_/-]+)['"]""", content):
            mod = js_imp.group(1).lower()
            if not mod.startswith("."):
                raw_packages.add(mod)

        # Environment variables
        for env_m in re.finditer(
            r"""(?:os\.environ\.get|os\.getenv|process\.env\.)\(?['"]?([A-Z][A-Z0-9_]{2,})['"]?""",
            content,
        ):
            env_vars.append(env_m.group(1))

        # API routes (FastAPI, Flask, Express, Django)
        for rt_m in re.finditer(
            r"""@(?:app|router|bp|blueprint)\.(get|post|put|delete|patch|route)\(\s*['"]([^'"]+)['"]""",
            content,
            re.IGNORECASE,
        ):
            method = rt_m.group(1).upper()
            route_path = rt_m.group(2)
            label = f"`{method} {route_path}` (`{rel}`)" if method != "ROUTE" else f"`{route_path}` (`{rel}`)"
            api_routes.append(label)
            score_signals["api_service"] += 1.5
            score_signals["web_app"] += 1.0

        for exp_m in re.finditer(
            r"""\b(?:app|router)\.(get|post|put|delete|patch)\(\s*['"]([^'"]+)['"]""",
            content,
        ):
            method = exp_m.group(1).upper()
            route_path = exp_m.group(2)
            api_routes.append(f"`{method} {route_path}` (`{rel}`)")
            score_signals["api_service"] += 1.5
            score_signals["web_app"] += 1.0

        # CLI subcommands (argparse / click / typer)
        for sub_m in re.finditer(r"""add_parser\(\s*['"]([a-zA-Z0-9_-]+)['"]""", content):
            dt_cli_commands.append(sub_m.group(1))
            score_signals["dev_tool"] += 1.5
        for clk_m in re.finditer(r"""@(?:cli|app|main)\.command\(\s*(?:['"]([a-zA-Z0-9_-]+)['"])?""", content):
            if clk_m.group(1):
                dt_cli_commands.append(clk_m.group(1))
            score_signals["dev_tool"] += 1.5

        # ML models, datasets, metrics
        for cls_m in re.finditer(r"class\s+([A-Z][A-Za-z0-9_]*)\s*\([^)]*(?:nn\.Module|BaseEstimator|Model|Classifier|Regressor|Predictor|Transformer|Dataset)", content):
            cls_name = cls_m.group(1)
            if "Dataset" in cls_m.group(0):
                ml_datasets.append(f"`{cls_name}` (`{rel}`)")
            else:
                ml_models.append(f"`{cls_name}` (`{rel}`)")
            score_signals["ai_ml"] += 3.0

        for metric_kw, metric_label in (
            ("accuracy_score", "Accuracy"),
            ("f1_score", "F1 Score"),
            ("roc_auc_score", "ROC-AUC"),
            ("precision_score", "Precision"),
            ("recall_score", "Recall"),
            ("mean_squared_error", "MSE / RMSE"),
            ("mean_absolute_error", "MAE"),
            ("r2_score", "R² Score"),
            ("confusion_matrix", "Confusion Matrix"),
            ("classification_report", "Classification Report"),
            ("cross_val_score", "Cross-Validation"),
            ("perplexity", "Perplexity"),
            ("bleu", "BLEU"),
            ("rouge", "ROUGE"),
            ("loss", "Training/Validation Loss"),
        ):
            if re.search(rf"\b{re.escape(metric_kw)}\b", code_lower):
                if metric_kw == "loss" and score_signals["ai_ml"] < 2.0:
                    continue
                ml_metrics.append(metric_label)
                if metric_kw != "loss":
                    score_signals["ai_ml"] += 1.5

        # Fintech workflows, security & compliance
        for kw, label in (
            ("double_entry", "Double-entry ledger accounting"),
            ("ledger", "Ledger balance & posting engine"),
            ("idempotency", "Idempotency key enforcement"),
            ("reconcil", "Automated transaction reconciliation"),
            ("settlement", "Payment settlement workflow"),
            ("escrow", "Escrow hold & release workflow"),
            ("transfer", "Account-to-account fund transfer"),
            ("payment", "Payment processing workflow"),
            ("fraud", "Real-time fraud detection & risk scoring"),
            ("risk_score", "Transaction risk scoring"),
        ):
            if re.search(rf"\b{re.escape(kw)}", code_lower):
                ft_workflows.append(label)
                score_signals["fintech"] += 2.0

        for kw, label in (
            ("hmac", "HMAC request/webhook signature verification"),
            ("aes", "AES symmetric encryption"),
            ("encrypt", "Data-at-rest / payload encryption"),
            ("hashlib", "Cryptographic hashing & integrity checks"),
            ("audit_log", "Immutable audit trail logging"),
            ("audit", "Audit logging & traceability"),
            ("rate_limit", "API rate limiting & abuse protection"),
            ("jwt", "JWT token authentication"),
            ("rbac", "Role-based access control (RBAC)"),
        ):
            if re.search(rf"\b{re.escape(kw)}", code_lower):
                ft_security.append(label)
                if kw in ("audit_log", "hmac", "aes"):
                    score_signals["fintech"] += 1.5

        for kw, label in (
            ("kyc", "KYC (Know Your Customer) identity verification"),
            ("aml", "AML (Anti-Money Laundering) screening"),
            ("pci", "PCI-DSS cardholder data safeguards"),
            ("gdpr", "GDPR data privacy & retention controls"),
            ("sanction", "Sanctions / watchlist screening"),
            ("compliance", "Automated regulatory compliance checks"),
            ("iso20022", "ISO 20022 financial messaging"),
            ("decimal", "Exact `Decimal` arithmetic for monetary values"),
        ):
            if re.search(rf"\b{re.escape(kw)}\b", code_lower):
                ft_compliance.append(label)
                score_signals["fintech"] += 2.0

    # --- 3. Package classification ---
    for pkg in sorted(raw_packages):
        if pkg in AI_ML_PACKAGES:
            label = AI_ML_PACKAGES[pkg]
            if pkg in ("torch", "pytorch", "tensorflow", "keras", "scikit-learn", "sklearn", "transformers", "langchain", "llama-index", "llamaindex", "xgboost", "lightgbm", "jax"):
                frameworks.append(label)
                score_signals["ai_ml"] += 4.5
            else:
                libraries.append(label)
                score_signals["ai_ml"] += 1.5
        if pkg in FINTECH_PACKAGES:
            label = FINTECH_PACKAGES[pkg]
            if pkg in ("stripe", "plaid", "plaid-python", "razorpay", "paypalrestsdk", "braintree", "web3", "ethers", "viem", "hardhat", "foundry", "ccxt", "alpaca-trade-api"):
                ft_integrations.append(label)
                libraries.append(label)
                score_signals["fintech"] += 5.0
            else:
                libraries.append(label)
                score_signals["fintech"] += 1.0
        if pkg in WEB_FRONTEND_PACKAGES:
            label = WEB_FRONTEND_PACKAGES[pkg]
            web_frontend.append(label)
            frameworks.append(label)
            score_signals["web_app"] += 4.0
        if pkg in WEB_BACKEND_PACKAGES:
            label = WEB_BACKEND_PACKAGES[pkg]
            web_backend.append(label)
            frameworks.append(label)
            score_signals["web_app"] += 3.0
            score_signals["api_service"] += 3.5
        if pkg in DEV_TOOL_PACKAGES:
            label = DEV_TOOL_PACKAGES[pkg]
            if pkg not in ("argparse", "ast"):
                libraries.append(label)
            score_signals["dev_tool"] += 2.0
        if pkg in DATA_PIPELINE_PACKAGES:
            label = DATA_PIPELINE_PACKAGES[pkg]
            frameworks.append(label)
            score_signals["data_pipeline"] += 4.0

    # Structural bonuses for dev_tool
    if has_git_hooks:
        score_signals["dev_tool"] += 6.0
    if (root / "action.yml").is_file() or (root / "action.yaml").is_file():
        score_signals["dev_tool"] += 6.0
    if dt_cli_commands:
        score_signals["dev_tool"] += min(8.0, 2.0 * len(_dedupe_preserve(dt_cli_commands)))

    # --- 4. Problem statement keyword boosting ---
    ps_lower = f"{project_desc}\n{problem_statement}".lower()
    domain_keywords: dict[str, tuple[str, ...]] = {
        "ai_ml": (
            "machine learning",
            "deep learning",
            "neural network",
            "model training",
            "dataset",
            "inference",
            "computer vision",
            "nlp",
            "rag",
            "embedding",
            "prediction",
            "accuracy",
            "f1 score",
            "fine-tune",
        ),
        "fintech": (
            "fintech",
            "payment",
            "ledger",
            "transaction",
            "fraud detection",
            "kyc",
            "aml",
            "banking",
            "wallet",
            "upi",
            "compliance",
            "reconciliation",
            "credit",
            "settlement",
        ),
        "web_app": (
            "web application",
            "web app",
            "dashboard",
            "frontend",
            "full-stack",
            "fullstack",
            "portal",
            "responsive",
            "browser",
            "user interface",
        ),
        "dev_tool": (
            "pre-commit",
            "git hook",
            "github action",
            "cli tool",
            "command-line",
            "developer tool",
            "commit classification",
            "readme generator",
            "linter",
            "sdk",
            "workflow automation",
            "ci/cd",
        ),
        "api_service": (
            "rest api",
            "microservice",
            "graphql api",
            "webhook service",
            "backend api",
        ),
        "data_pipeline": (
            "etl",
            "data pipeline",
            "data warehouse",
            "stream processing",
            "batch ingestion",
        ),
    }

    for domain, kws in domain_keywords.items():
        hits = sum(1 for kw in kws if kw in ps_lower)
        score_signals[domain] += hits * 2.5

    # If web_app has frontend + backend or pages/components, boost web_app over bare api_service
    if web_frontend or web_pages or web_components:
        score_signals["web_app"] += 3.5

    # Normalize & select primary/secondary categories
    ranked = sorted(score_signals.items(), key=lambda kv: kv[1], reverse=True)
    top_cat, top_score = ranked[0]

    if top_score <= 0.0:
        # Sensible fallback based on languages
        if "Python" in sorted_languages and not web_frontend:
            top_cat = "dev_tool"
        elif any(l in sorted_languages for l in ("TypeScript", "JavaScript", "HTML", "Vue", "Svelte")):
            top_cat = "web_app"
        else:
            top_cat = "dev_tool"
        confidence = 0.4
    else:
        total_score = sum(score_signals.values())
        second_score = ranked[1][1] if len(ranked) > 1 else 0.0
        margin = (top_score - second_score) / max(top_score, 1.0)
        confidence = min(0.98, max(0.45, 0.55 + 0.35 * margin + 0.1 * (top_score / max(total_score, 1.0))))

    secondary_categories = [
        cat
        for cat, sc in ranked[1:]
        if sc >= max(5.0, top_score * 0.45)
    ][:2]

    # Test command inference
    if has_tests_dir and not test_commands:
        if "pytest" in raw_packages:
            test_commands.append("pytest -v")
        elif "Python" in sorted_languages:
            test_commands.append("python -m unittest discover -s tests -v")

    # Fallback install/run commands if none detected
    if not install_commands and "Python" in sorted_languages:
        install_commands.append("python --version  # Python 3.10+ required (no external dependencies)")

    if not project_desc:
        if problem_statement:
            project_desc = _extract_first_paragraph(problem_statement)
        if not project_desc:
            primary_lang = next(iter(sorted_languages.keys()), "Software")
            project_desc = f"{project_name} is a {primary_lang} {top_cat.replace('_', ' ')} project."

    # Build concrete key features from discovered facts
    if dt_git_hooks:
        key_features.append(f"Automated Git hooks ({', '.join(_dedupe_preserve(dt_git_hooks)[:4])})")
    if dt_github_actions:
        key_features.append("Automated GitHub Actions workflows for CI and documentation")
    if dt_cli_commands:
        cmds = ", ".join(f"`{c}`" for c in _dedupe_preserve(dt_cli_commands)[:6])
        key_features.append(f"Command-line interface supporting {cmds}")
    if ml_models:
        key_features.append(f"ML model components: {', '.join(_dedupe_preserve(ml_models)[:4])}")
    if ml_metrics:
        key_features.append(f"Model evaluation using {', '.join(_dedupe_preserve(ml_metrics)[:5])}")
    if ft_workflows:
        key_features.append(f"Financial workflows: {', '.join(_dedupe_preserve(ft_workflows)[:4])}")
    if ft_compliance:
        key_features.append(f"Compliance & safeguards: {', '.join(_dedupe_preserve(ft_compliance)[:4])}")
    if api_routes:
        key_features.append(f"HTTP API endpoints ({len(_dedupe_preserve(api_routes))} routes detected)")
    if web_pages:
        key_features.append(f"Interactive UI pages & views ({len(_dedupe_preserve(web_pages))} views detected)")
    if web_components:
        key_features.append(f"Modular UI components ({len(_dedupe_preserve(web_components))} components)")

    recent_commits, commits_by_prefix = _read_git_commits(root)
    directory_tree = _build_directory_tree(root, files)
    license_name = _detect_license(root)

    return ProjectProfile(
        repo_root=root,
        name=project_name,
        description=project_desc,
        problem_statement=problem_statement,
        problem_statement_source=ps_source,
        primary_category=top_cat,
        secondary_categories=secondary_categories,
        category_scores={k: round(v, 2) for k, v in score_signals.items()},
        category_confidence=round(confidence, 2),
        languages=sorted_languages,
        total_files=len(files),
        frameworks=_dedupe_preserve(frameworks),
        libraries=_dedupe_preserve(libraries),
        tools=_dedupe_preserve(tools),
        entry_points=_dedupe_preserve(entry_points),
        api_routes=_dedupe_preserve(api_routes)[:20],
        ml_artifacts={
            "models": _dedupe_preserve(ml_models)[:12],
            "datasets": _dedupe_preserve(ml_datasets)[:12],
            "metrics": _dedupe_preserve(ml_metrics)[:12],
            "pipelines": _dedupe_preserve(ml_pipelines)[:12],
        },
        fintech_artifacts={
            "workflows": _dedupe_preserve(ft_workflows)[:12],
            "security": _dedupe_preserve(ft_security)[:12],
            "compliance": _dedupe_preserve(ft_compliance)[:12],
            "integrations": _dedupe_preserve(ft_integrations)[:12],
        },
        web_artifacts={
            "pages": _dedupe_preserve(web_pages)[:12],
            "components": _dedupe_preserve(web_components)[:12],
            "frontend_stack": _dedupe_preserve(web_frontend)[:10],
            "backend_stack": _dedupe_preserve(web_backend)[:10],
        },
        dev_tool_artifacts={
            "cli_commands": _dedupe_preserve(dt_cli_commands)[:12],
            "git_hooks": _dedupe_preserve(dt_git_hooks)[:10],
            "github_actions": _dedupe_preserve(dt_github_actions)[:10],
            "integrations": _dedupe_preserve(dt_integrations)[:10],
        },
        data_artifacts={
            "pipelines": _dedupe_preserve(data_pipelines)[:12],
            "sources": _dedupe_preserve(data_sources)[:12],
            "transforms": _dedupe_preserve(data_transforms)[:12],
        },
        key_features=_dedupe_preserve(key_features),
        install_commands=_dedupe_preserve(install_commands),
        run_commands=_dedupe_preserve(run_commands),
        test_commands=_dedupe_preserve(test_commands),
        env_vars=_dedupe_preserve(env_vars)[:20],
        directory_tree=directory_tree,
        recent_commits=recent_commits,
        commits_by_prefix=commits_by_prefix,
        has_dockerfile=has_dockerfile,
        has_github_actions=has_github_actions,
        has_git_hooks=has_git_hooks,
        license_name=license_name,
        key_files=_dedupe_preserve(key_files)[:30],
    )
