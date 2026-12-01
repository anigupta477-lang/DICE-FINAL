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

- `SessionValidationResult` (`backend/app/agents/gatekeeper/agent.py`)
- `SpeakRequest` (`backend/app/api/voice.py`)
- `ExplainRequest` (`backend/app/api/voice.py`)
- `SubmitResearchPayload` (`backend/app/models/events.py`)
- `RequestIdPayload` (`backend/app/models/events.py`)
- `SaveHighlightPayload` (`backend/app/models/events.py`)
- `AddNotePayload` (`backend/app/models/events.py`)
- `RequestStatePayload` (`backend/app/models/events.py`)
- `BrowserResultPayload` (`backend/app/models/events.py`)
- `PingPayload` (`backend/app/models/events.py`)
- `SubmitResearchCommand` (`backend/app/models/events.py`)
- `SaveHighlightCommand` (`backend/app/models/events.py`)

**Training, inference & experimentation scripts:**

- `backend/app/tests/test_models_and_events.py`
- `backend/research/models.py`

**ML Frameworks:** FastAPI, Pydantic, React, Starlette, Uvicorn, Vite

**DICE Research Workflow:**
DICE uses a human-in-the-loop (HITL) sequential source-review workflow rather than autonomous end-to-end synthesis:
- The research agent discovers and queues sources for step-by-step user review (`next_source`, `skip_source`, `save_highlight`, `add_note`).
- Automated synthesis is disabled by default (`enable_synthesis=False`).
- The Gatekeeper (`backend/app/agents/gatekeeper/agent.py`) performs structural and grounding validation on the session's collected sources, highlights, and notes.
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
| **Languages** | Python (96 files), TypeScript (44 files), Rust (9 files), YAML (6 files), CSS (4 files) |
| **Frameworks** | FastAPI, Pydantic, React, Starlette, Uvicorn, Vite |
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

- `DICE_ALLOWED_ORIGINS`
- `DICE_SIDECAR_TOKEN`
- `DICE_SIDECAR_PORT`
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
- `.github/workflows/deploy-render.yml` — Deploy to Render
- `.github/workflows/whackiest-readme.yml` — wHACKiest Personalized README
<!-- whackiest:section:cli-integrations:end -->

<!-- whackiest:section:project-structure:start -->
## Project Structure

```text
DICE-FINAL/
├── .github/
│   └── workflows/
├── backend/
│   ├── .dockerignore
│   ├── Dockerfile
│   ├── app/
│   ├── pytest.ini
│   ├── requirements-server.txt
│   ├── requirements.txt
│   └── research/
├── docs/
│   ├── BACKEND_AUDIT.md
│   ├── BACKEND_CONTRACT.md
│   ├── DEPLOYMENT.md
│   ├── FRONTEND_INTEGRATION_BLOCKERS.md
│   ├── RESEARCH_AUDIT.md
│   └── RESEARCH_ENGINE_CONTRACT.md
├── hooks/
│   ├── commit-msg
│   ├── pre-commit
│   └── prepare-commit-msg
├── sidecar/
│   ├── browser_sidecar.py
│   ├── requirements.txt
│   └── tests/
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
│   ├── Entitlements.plist
│   ├── Info.plist
│   ├── build.rs
│   ├── capabilities/
└── ...
└── ...
```

**Key files:** `pyproject.toml`, `package.json`, `action.yml`, `.pre-commit-hooks.yaml`, `.github/workflows/ci.yml`, `.github/workflows/deploy-render.yml`, `.github/workflows/whackiest-readme.yml`, `hooks/commit-msg`, `hooks/pre-commit`, `hooks/prepare-commit-msg`
<!-- whackiest:section:project-structure:end -->

<!-- whackiest:section:recent-activity:start -->
## Recent Development Highlights

Recent changes classified with wHACKiest commit prefixes:

- **`whack`**: implement free-tier Render, Supabase, and Playwright sidecar deployment architecture; add free-tier Google AI Studio Gemini provider; add saved research sessions list with read-only reopen
- **`scribble`**: update personalized README [skip ci]; update personalized README [skip ci]
- **`unbreak`**: resolve merge conflicts with origin/main in voice recorder and orb hook; reject invalid job/agent transitions before mutating state and fix lost stop during source open; pin every research browser connection through a validating egress proxy
- **`checkpoint`**: align Gemini provider test model with gemini-3.8-flash
- **`tune`**: default Gemini provider to gemini-flash-lite-latest for free tier; reduce voice listening startup latency with warm mic stream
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
