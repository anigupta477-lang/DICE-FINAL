<!-- whackiest:header:start -->
# whackiest

![Category](https://img.shields.io/badge/category-Developer%20Tool-d97706) ![Language](https://img.shields.io/badge/language-Python-3776ab) ![GitHub Actions](https://img.shields.io/badge/CI-GitHub%20Actions-2088ff) ![Git Hooks](https://img.shields.io/badge/hooks-enabled-10b981)

> Intelligent commit classification via Git hooks and personalized README generation for wHACKiest Brownie Challenge 1.
<!-- whackiest:header:end -->

<!-- whackiest:section:overview:start -->
## Overview & Purpose

Intelligent commit classification via Git hooks and personalized README generation for wHACKiest Brownie Challenge 1.

Hackathon teams move fast, which often results in inconsistent Git commit histories (`"fix"`, `"wip"`, `"final2"`) and generic or outdated `README.md` documentation that fails to explain what the project actually does.

**wHACKiest — Brownie Challenge 1** solves both problems with an automated, zero-friction developer workflow consisting of two tightly integrated components:
<!-- whackiest:section:overview:end -->

<!-- whackiest:section:capabilities:start -->
## Key Capabilities

- Automated Git hooks (`commit-msg` (`hooks/commit-msg`), `pre-commit` (`hooks/pre-commit`), `prepare-commit-msg` (`hooks/prepare-commit-msg`))
- Automated GitHub Actions workflows for CI and documentation
- Command-line interface supporting `whackiest`, `install`, `classify`, `validate`, `readme`, `categories`
- Modular UI components (5 components)
- Inspect staged changes (`git diff --cached`) across file paths, extensions, and code-level signals.
- Detect ambiguous or multi-category diffs, show alternative categories, and recommend splitting unrelated changes when appropriate.
- Support optional LLM refinement when an API key is configured, with a fast deterministic fallback that works completely offline.
- Enforce `<prefix>: <description>` formatting through `pre-commit`, `prepare-commit-msg`, and `commit-msg` hooks.
<!-- whackiest:section:capabilities:end -->

<!-- whackiest:section:installation:start -->
## Installation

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
<!-- whackiest:section:installation:end -->

<!-- whackiest:section:cli-integrations:start -->
## CLI Commands & Integrations

### CLI Commands

- `whackiest`
- `install`
- `classify`
- `validate`
- `readme`
- `categories`

### Entry Points

- `whackiest` (`whackiest.cli:main`)
- `npm run dev`
- `npm run build`
- `npm run preview`
- `npm run test`
- `npm run test:watch`
- `npm run tauri`

### Git Hooks

- `commit-msg` (`hooks/commit-msg`)
- `pre-commit` (`hooks/pre-commit`)
- `prepare-commit-msg` (`hooks/prepare-commit-msg`)

### GitHub Actions

- `action.yml` — wHACKiest Personalized README Generator (inputs: repo-path, readme-path, problem-statement-file, problem-statement, use-llm, commit-changes)
- `.github/workflows/ci.yml` — CI
- `.github/workflows/whackiest-readme.yml` — wHACKiest Personalized README

### Supported Integrations

- Reusable GitHub Action (`action.yml`)
- pre-commit framework (`.pre-commit-hooks.yaml`)
- Native Git hooks (`hooks/`)
<!-- whackiest:section:cli-integrations:end -->

<!-- whackiest:section:architecture:start -->
## Architecture

| Layer | Technologies |
| --- | --- |
| **Languages** | Python (19 files), TypeScript (15 files), Rust (6 files), YAML (4 files), CSS (3 files) |
| **Frameworks** | React, Vite |
| **Tooling & CI** | GitHub Actions, pre-commit, Git Hooks |

**Core modules & configuration:** `pyproject.toml`, `package.json`, `action.yml`, `.pre-commit-hooks.yaml`, `.github/workflows/ci.yml`, `.github/workflows/whackiest-readme.yml`, `hooks/commit-msg`, `hooks/pre-commit`, `hooks/prepare-commit-msg`, `src/services/researchClient.test.ts`
<!-- whackiest:section:architecture:end -->

<!-- whackiest:section:project-structure:start -->
## Project Structure

```text
DICE-FINAL/
├── .github/
│   └── workflows/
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
│   ├── __init__.py
│   ├── __main__.py
│   ├── cli.py
│   ├── commit_classifier/
│   ├── config.py
│   ├── llm.py
│   └── readme_generator/
├── .gitignore
├── .pre-commit-hooks.yaml
├── .whackiest.json
├── PROBLEM_STATEMENT.md
└── ...
```

**Key files:** `pyproject.toml`, `package.json`, `action.yml`, `.pre-commit-hooks.yaml`, `.github/workflows/ci.yml`, `.github/workflows/whackiest-readme.yml`, `hooks/commit-msg`, `hooks/pre-commit`, `hooks/prepare-commit-msg`, `src/services/researchClient.test.ts`
<!-- whackiest:section:project-structure:end -->

<!-- whackiest:section:recent-activity:start -->
## Recent Development Highlights

Recent changes classified with wHACKiest commit prefixes:

- **`whack`**: implement compact white sidebar and research UI modules; add wHACKiest commit classifier, personalized README generator, and frontend MVP
- **`scribble`**: update personalized README [skip ci]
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
