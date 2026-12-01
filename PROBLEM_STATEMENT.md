# wHACKiest — Brownie Challenge 1

## Problem Statement

Hackathon teams move fast, which often results in inconsistent Git commit histories (`"fix"`, `"wip"`, `"final2"`) and generic or outdated `README.md` documentation that fails to explain what the project actually does.

**wHACKiest — Brownie Challenge 1** solves both problems with an automated, zero-friction developer workflow consisting of two tightly integrated components:

---

## Part 1: Intelligent Commit Classification via Pre-commit Hooks

Automatically analyze staged Git diffs before a commit is finalized, classify the change into one of the **9 wHACKiest commit categories**, generate a concise conventional commit message (`<prefix>: <description>`), and allow the developer to review, edit, switch categories, or approve the message interactively.

### wHACKiest Commit Prefixes

| Prefix | Category | Purpose | Example |
| :--- | :--- | :--- | :--- |
| `whack` | New Features | Introducing new user-facing features or capabilities | `whack: add google login` |
| `unbreak` | Bug Fixes | Resolving defects, crashes, edge cases, or regressions | `unbreak: resolve API timeout issue` |
| `polish` | UI/UX Improvements | Refining visual design, styling, layout, or accessibility | `polish: improve dashboard layout` |
| `brainwave` | AI/ML Implementations | Adding models, inference pipelines, prompts, or ML logic | `brainwave: implement prediction pipeline` |
| `experiment` | Experiments & Prototypes | Spikes, proofs of concept, and exploratory prototypes | `experiment: prototype vector cache` |
| `blueprint` | Architecture & Refactoring | Restructuring code, interfaces, modules, or design patterns | `blueprint: restructure auth middleware` |
| `scribble` | Documentation | Writing or updating READMEs, guides, comments, or docs | `scribble: update installation guide` |
| `tune` | Performance Improvements | Optimizing latency, memory, caching, or query efficiency | `tune: optimize database query batching` |
| `checkpoint` | Testing & Validation | Adding or updating unit, integration, or end-to-end tests | `checkpoint: add checkout flow unit tests` |

### Key Requirements
- Inspect staged changes (`git diff --cached`) across file paths, extensions, and code-level signals.
- Detect ambiguous or multi-category diffs, show alternative categories, and recommend splitting unrelated changes when appropriate.
- Support optional LLM refinement when an API key is configured, with a fast deterministic fallback that works completely offline.
- Enforce `<prefix>: <description>` formatting through `pre-commit`, `prepare-commit-msg`, and `commit-msg` hooks.

---

## Part 2: Personalized README Generation via GitHub Actions

Automatically analyze the repository codebase, directory structure, dependencies, commit history, and hackathon problem statement to generate a **tailored, domain-aware `README.md`** on every push via a reusable GitHub Action.

### Key Requirements
- Detect the project domain (e.g., AI/ML, Fintech, Web Application, Developer Tool, API Service, Data Pipeline) and adapt README sections accordingly instead of emitting generic boilerplate.
- Ground every section in concrete repository facts (real files, CLI commands, frameworks, hooks, workflows, and recent commit highlights).
- Preserve human-authored documentation, custom sections (e.g., Team, License, Roadmap), and `<!-- whackiest:preserve:start -->` blocks across repeated runs.
- Provide a reusable composite GitHub Action (`action.yml`) and workflow (`.github/workflows/whackiest-readme.yml`) with loop protection (`paths-ignore` / `[skip ci]`).

---

## Engineering Goals

- **Zero mandatory runtime dependencies** — runs anywhere with Python 3.10+ out of the box.
- **Cross-platform compatibility** — works seamlessly on Windows, macOS, and Linux with UTF-8 encoding.
- **Optional LLM enhancement** — supports OpenAI, Google Gemini, and Anthropic REST APIs via environment variables, while remaining 100% functional without any API keys.
