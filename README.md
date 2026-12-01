<!-- whackiest:header:start -->
# whackiest

![Category](https://img.shields.io/badge/category-AI%20/%20Machine%20Learning-7c3aed) ![Language](https://img.shields.io/badge/language-Python-3776ab) ![GitHub Actions](https://img.shields.io/badge/CI-GitHub%20Actions-2088ff) ![Git Hooks](https://img.shields.io/badge/hooks-enabled-10b981)

> Intelligent commit classification via Git hooks and personalized README generation for wHACKiest Brownie Challenge 1.
<!-- whackiest:header:end -->

<!-- whackiest:section:overview:start -->
## Overview & Problem Statement

Intelligent commit classification via Git hooks and personalized README generation for wHACKiest Brownie Challenge 1.

Hackathon teams move fast, which often results in inconsistent Git commit histories (`"fix"`, `"wip"`, `"final2"`) and generic or outdated `README.md` documentation that fails to explain what the project actually does.

**wHACKiest — Brownie Challenge 1** solves both problems with an automated, zero-friction developer workflow consisting of two tightly integrated components:

**Core objectives:**

- Inspect staged changes (`git diff --cached`) across file paths, extensions, and code-level signals.
- Detect ambiguous or multi-category diffs, show alternative categories, and recommend splitting unrelated changes when appropriate.
- Support optional LLM refinement when an API key is configured, with a fast deterministic fallback that works completely offline.
- Enforce `<prefix>: <description>` formatting through `pre-commit`, `prepare-commit-msg`, and `commit-msg` hooks.
<!-- whackiest:section:overview:end -->

<!-- whackiest:section:model-architecture:start -->
## Model Architecture & Pipeline

**Detected model definitions & artifacts:**

- `SubmitResearchPayload` (`backend/app/models/events.py`)
- `RequestIdPayload` (`backend/app/models/events.py`)
- `PingPayload` (`backend/app/models/events.py`)
- `SubmitResearchCommand` (`backend/app/models/events.py`)
- `StopResearchCommand` (`backend/app/models/events.py`)
- `ResumeResearchCommand` (`backend/app/models/events.py`)
- `PingCommand` (`backend/app/models/events.py`)
- `DiscoveredSource` (`backend/app/models/research.py`)
- `ProcessedSource` (`backend/app/models/research.py`)
- `EvidenceItem` (`backend/app/models/research.py`)
- `CitationMetadata` (`backend/app/models/research.py`)
- `ProcessingError` (`backend/app/models/research.py`)

**Training, inference & experimentation scripts:**

- `backend/app/tests/test_models_and_events.py`
- `backend/research/models.py`

**ML Frameworks:** FastAPI, Pydantic, React, Vite
<!-- whackiest:section:model-architecture:end -->

<!-- whackiest:section:datasets:start -->
## Datasets & Preprocessing

Data ingestion and preprocessing are integrated into the training pipeline (`backend/app/tests/test_models_and_events.py`, `backend/research/models.py`).
<!-- whackiest:section:datasets:end -->

<!-- whackiest:section:evaluation:start -->
## Evaluation Metrics & Validation

Model quality is validated through the repository's evaluation and test workflows.

**Run validation suite:**

```bash
npm test
```
<!-- whackiest:section:evaluation:end -->

<!-- whackiest:section:tech-stack:start -->
## Tech Stack

| Layer | Technologies |
| --- | --- |
| **Languages** | Python (68 files), TypeScript (16 files), Rust (7 files), YAML (4 files), CSS (3 files) |
| **Frameworks** | FastAPI, Pydantic, React, Vite |
| **Libraries** | pytest |
| **Tooling & CI** | GitHub Actions, pre-commit, Git Hooks |
<!-- whackiest:section:tech-stack:end -->

<!-- whackiest:section:setup-usage:start -->
## Setup & Usage

### Installation

```bash
pip install -e .
npm install
```

### Configuration & Environment Variables

- `WHACKIEST_NON_INTERACTIVE`
- `WHACKIEST_NO_LLM`

### Running the Project

```bash
whackiest --help
npm run dev
npm run build
```

### Verification & Tests

```bash
npm test
```
<!-- whackiest:section:setup-usage:end -->

<!-- whackiest:section:cli-integrations:start -->
## CLI & Automation Integrations

**CLI Commands:** `whackiest`, `install`, `classify`, `validate`, `readme`, `categories`

**GitHub Actions:**

- `action.yml` — wHACKiest Personalized README Generator (inputs: repo-path, readme-path, problem-statement-file, problem-statement, use-llm, commit-changes)
- `.github/workflows/ci.yml` — CI
- `.github/workflows/whackiest-readme.yml` — wHACKiest Personalized README
<!-- whackiest:section:cli-integrations:end -->

<!-- whackiest:section:project-structure:start -->
## Project Structure

```text
DICE-FINAL/
├── .github/
│   └── workflows/
├── backend/
│   ├── app/
│   ├── pytest.ini
│   ├── requirements.txt
│   └── research/
├── docs/
│   ├── BACKEND_AUDIT.md
│   ├── BACKEND_CONTRACT.md
│   ├── FRONTEND_INTEGRATION_BLOCKERS.md
│   ├── RESEARCH_AUDIT.md
│   └── RESEARCH_ENGINE_CONTRACT.md
├── hooks/
│   ├── commit-msg
│   ├── pre-commit
│   └── prepare-commit-msg
├── src/
│   ├── App.tsx
│   ├── components/
│   ├── hooks/
│   ├── main.tsx
│   ├── services/
│   ├── styles/
│   └── types/
├── src-tauri/
│   ├── Cargo.lock
│   ├── Cargo.toml
│   ├── build.rs
│   ├── capabilities/
│   ├── gen/
│   ├── icons/
│   ├── src/
│   └── tauri.conf.json
├── tests/
│   ├── __init__.py
│   ├── test_cli_and_integration.py
│   ├── test_commit_classifier.py
│   └── test_readme_generator.py
├── whackiest/
└── ...
```

**Key files:** `pyproject.toml`, `package.json`, `action.yml`, `.pre-commit-hooks.yaml`, `.github/workflows/ci.yml`, `.github/workflows/whackiest-readme.yml`, `hooks/commit-msg`, `hooks/pre-commit`, `hooks/prepare-commit-msg`, `backend/app/tests/test_models_and_events.py`
<!-- whackiest:section:project-structure:end -->

<!-- whackiest:section:recent-activity:start -->
## Recent Development Highlights

Recent changes classified with wHACKiest commit prefixes:

- **`whack`**: increase Ollama timeout, add workflow logbook and implicit state machines; connect Orb and Sidebar to backend WebSocket with requestId filtering; add Tauri backend lifecycle management and cross-window IPC
- **`checkpoint`**: add connection, IPC, requestId, and workflow integration tests
- **`scribble`**: update personalized README [skip ci]; update personalized README [skip ci]; update personalized README [skip ci]
- **`unbreak`**: propagate structured research errors and align backend integration config
<!-- whackiest:section:recent-activity:end -->

## Development

```bash
npm install
npm run tauri dev
```

## Build & Test

```bash
npm test
npm run build
cargo check --manifest-path src-tauri/Cargo.toml
```
