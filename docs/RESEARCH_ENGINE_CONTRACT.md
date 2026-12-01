# DICE Research Engine — Contract v2 (Phase 0, reconciled)

**Status:** DRAFT v2 for Anirudh's approval. **No implementation exists. Implementation will not start until approved.**
**Supersedes:** v1 (commit `c18ea49` on `feature/research-engine`).
**Integration target:** `docs/BACKEND_CONTRACT.md` v0.2.0 (Arnav, `feature/backend-orchestration`).
**Wire protocol source of truth:** `src/types/dice.ts`, `src/services/researchClient.ts` (`feat/frontend-mvp`).

Legend: **[D]** decided by Anirudh · **[C]** dictated by Arnav's contract · **[P]** my proposal · **[V]** verified · **[?]** unresolved · **[X]** conflict, needs approval

---

## 0. Verification limits (read first)

| Item | Status |
|---|---|
| Arnav's `BACKEND_CONTRACT.md` v0.2.0 | **Read in full.** [V] |
| Arnav's code: `adapters/research_engine.py`, `models/research.py`, `models/events.py`, `orchestration/coordinator.py`, `job_manager.py`, tests | **NOT inspected.** Not present in my clone. `origin/feature/backend-orchestration` has not been fetched; only `main`, `feat/frontend-mvp` and `feature/research-engine` exist locally. [V] |
| `docs/BACKEND_CONTRACT.md` in the repo | Not present on my branch. I read the copy attached in chat. [V] |

Anirudh's instruction is that Arnav's *implementation* is the integration target. Everything below is reconciled against his **contract text only**. Every claim about `HemantResearchEngineAdapter`'s import path and invocation is unverified until I read `adapters/research_engine.py` (see section 12, blocker B1).

---

## 1. Ownership

| Mine (`backend/research/`) | Arnav's (not touched) |
|---|---|
| Tavily discovery, URL validation/dedupe/rank, Playwright, extraction, passages, evidence, citations, research-level progress events, cooperative cancellation, `ResearchEngineResult`, engine tests | FastAPI, WebSocket, job lifecycle, orchestration, Ollama, Synthesis, Gatekeeper, `adapters/research_engine.py`, `models/*`, shared events |

The engine is a Python library. It never touches WebSocket or HTTP serving. [D]

---

## 2. Finalized decisions (Anirudh)

| # | Decision | Effect on v1 | Status |
|---|---|---|---|
| D1 | Discovery = **Tavily Search API**, not Brave | Replaces section 2 of v1 | [D] |
| D2 | Free Researcher tier, **1,000 credits/month**, **Basic** search depth, `TAVILY_API_KEY` from env only, `.env.example` gets an empty placeholder | New | [D] |
| D3 | **No paid fallback, no silent provider switch, no `ddgs`**, quota exhaustion returns a structured error | Removes v1 "ddgs opt-in" option | [D] |
| D4 | Tavily is for **URL discovery only**. No Tavily Extract/Crawl | New | [D] |
| D5 | Playwright **Chromium, headed**, isolated context, one page at a time, max 6 sources | Confirms v1 default; "visible required" (v1 Q3) is **resolved: yes** | [D] |
| D6 | Navigation timeout default **20 s**, configurable | Confirms v1 | [D] |
| D7 | **Exactly 3 agents**: Scout Swarm, Synthesis, Gatekeeper. Browser is part of Scout Swarm. **No `browser` AgentId** | Resolves v1 Q1 | [D] |
| D8 | **No checkpointing, no resume in V1**; stopped job is resubmitted from scratch | Resolves v1 Q4 | [D] |
| D9 | No vector DB, no extra agents, no microservices, no unnecessary abstractions | Constrains design | [D] |
| D10 | Interface = **Arnav's existing adapter**, not my v1 signature | Replaces v1 section 7 | [D] |
| D11 | Engine does not send WebSocket messages; progress via callback only | Confirms v1 | [D] |
| D12 | Shared model/event changes require Anirudh + Arnav approval | Governs section 11 | [D] |

Removed from v1 because decisions overrode them: Brave provider, `ddgs` secondary option, `resume_research` semantics question (Q4), `AgentId` browser question (Q1), "visible required?" question (Q3), provider-key owner question (Q2, now a single env var).

---

## 3. Tavily discovery

### 3.1 Facts to verify before Phase 1 [?]

I have **not** re-verified Tavily's API in this document. These must be checked against Tavily's current docs before coding, and recorded here as verified:

| Item | Needs verification |
|---|---|
| Endpoint, auth header format | `POST https://api.tavily.com/search` with bearer key (assumed) |
| Request fields | `query`, `search_depth` ("basic"), `max_results`, `include_domains`/`exclude_domains` |
| Credit cost of one Basic search | Assumed 1 credit per request |
| Response fields | `results[].title`, `url`, `content`, `score` (assumed) |
| Error codes | 401 invalid key, 429 rate limit, 432/433 plan/credit limit (assumed, **verify**) |
| Free-tier rate limit (req/min) | Unknown |

At 1 credit per search and 1,000 credits/month, a job using **one** query costs 1 credit (~1,000 jobs/month). **I will use exactly one Tavily call per job by default** to conserve credit. A second call is only for a retry after an empty result, behind a config flag defaulting to off. [P]

### 3.2 Behavior

1. `TAVILY_API_KEY` missing → `DISCOVERY_NOT_CONFIGURED` (no network call). [D]
2. Request `search_depth="basic"`, `max_results = min(max_sources + 4, 10)` to leave room for dedupe/invalid rejection. [P]
3. Map results to `{title, url, snippet=content, score}`.
4. Validate URL → canonicalize → dedupe → drop blocked → rank → select up to `max_sources` (hard cap 6). Section 4.
5. No results or all rejected → `DISCOVERY_EMPTY`. Never fabricated. [D]

### 3.3 Discovery error codes (all job-fatal, `completion_status="failed"`)

| Code | Cause |
|---|---|
| `DISCOVERY_NOT_CONFIGURED` | `TAVILY_API_KEY` unset/empty |
| `DISCOVERY_AUTH_FAILED` | 401/403 |
| `DISCOVERY_QUOTA_EXHAUSTED` | credit/plan limit reached (**no fallback**) [D] |
| `DISCOVERY_RATE_LIMITED` | 429, after at most one bounded retry honoring `Retry-After` (cap 5 s) |
| `DISCOVERY_NETWORK` | timeout/DNS/connection error |
| `DISCOVERY_EMPTY` | zero usable candidates |
| `DISCOVERY_BAD_RESPONSE` | malformed/unexpected JSON |

---

## 4. Scout Swarm (single pipeline) [D7, P]

Scout Swarm is **one deterministic pipeline**, not multiple agents. The "Swarm" name is the UI label only.

```
query → validate → Tavily(basic, 1 call) → validate URLs → canonicalize → dedupe
      → rank → select ≤6 → emit sources_discovered → browser loop
```

URL validation rules: scheme `http|https`; hostname present; no embedded credentials; reject loopback/private/link-local/reserved addresses by IP and by DNS resolution; **re-check the final URL after redirects**. Canonicalization: lowercase host, drop fragment, strip `utm_*`/`gclid`/`fbclid`, drop default ports, normalize trailing slash, `http→https` when equivalent. Ranking: Tavily `score` as the base, plus a max-2-per-domain diversity cap, non-HTML deprioritized (`.pdf`, media hosts), configurable blocklist. No LLM in discovery. No query expansion in V1. [P]

---

## 5. Browser lifecycle [D5, D6]

```
for each selected source, strictly one at a time:
  OPEN → INSPECT → EXTRACT → HIGHLIGHT → SAVE → CLOSE → NEXT
```

- Playwright **bundled Chromium**, `headless=False`, **one `Browser`, one ephemeral `BrowserContext` per job**, one `Page` at a time. [D]
- Never `connect_over_cdp`, never the user's Chrome/Edge profile, never a real `user_data_dir`. [D]
- Visible window ≠ isolated context. They are independent axes: headed Chromium launched by Playwright is still a separate process with an empty profile. [V from v1, Playwright design]
- `page.close()` in `finally`. Assert `len(context.pages) <= 1` at each OPEN.
- Navigation: `goto(url, wait_until="domcontentloaded", timeout=20_000)` then a bounded settle wait and a minimum-text gate for JS pages.
- Evidence is collected from the **live rendered DOM**, not Tavily snippets. [D]
- Highlight is best-effort, recorded per passage, and **never decides source success**. Extracted ≠ relevant ≠ highlighted. [P]
- Cancellation checked before discovery, after discovery, before each source, after OPEN, after EXTRACT, between sources. [D]
- Cleanup (page, context, browser) in `finally` on success, cancel, and exception. [D]
- CAPTCHA, login wall, robots denial: **skip**, never bypass. [P, per v1]

Open: Windows event-loop compatibility of Playwright inside Arnav's server process (v1 R3) is still unverified. [?]

---

## 6. Interface (matches Arnav's contract §5) [C]

```python
# module path: UNVERIFIED, see B1
async def run_research(
    query: str,
    *,
    request_id: str | None = None,
    max_sources: int = 6,
    progress_callback: Callable[[ResearchProgressEvent], Awaitable[None] | None] | None = None,
    cancel_event: asyncio.Event | None = None,
) -> ResearchEngineResult
```

| Aspect | Spec |
|---|---|
| Import path | **Unverified.** Anirudh says the adapter invokes `research_engine:run_research`. I cannot confirm the package/module name from the contract. See B1. |
| `max_sources` | Clamped to `1..6`. Values `<1` raise `ValueError`. |
| Callback | Sync or async; errors raised by it are caught and logged, never fail research. |
| Cancellation | Cooperative via `cancel_event`; also tolerates `asyncio.CancelledError`. |
| Return | `ResearchEngineResult` (section 8). |

**Superseded from v1:** `on_event`, `cancel`, `config`, `search_provider` kwargs, and `ResearchResult`/`ResearchEvent` types are **dropped** from the public signature. Config is read from env/internal settings; an optional injectable search client stays **internal** for tests only. [D10]

---

## 7. Progress events (matches Arnav's contract §5.1) [C]

`ResearchProgressEvent` fields: `event_type`, `sources`, `source_id`, `url`, `title`, `domain`, `index`, `total`, `snippet`, `error`, `timestamp`.

Allowed `event_type` values per Arnav: `discovery_started`, `sources_discovered`, `source_processing`, `source_completed`, `source_failed`, `source_skipped`, `discovery_completed`.

| Engine moment | `event_type` | Populated fields |
|---|---|---|
| Starting Tavily call | `discovery_started` | `timestamp` |
| Final ≤6 list ready | `sources_discovered` | `sources`, `total`, `timestamp` (emitted **once**, final list) |
| All discovery work done | `discovery_completed` | `total`, `timestamp` |
| Page OPEN for source *i* | `source_processing` | `source_id,url,title,domain,index(1-based),total` |
| Source ok | `source_completed` | `source_id`, `snippet`, `index`, `total` |
| Source failed | `source_failed` | `source_id`, `error`, `index`, `total` |
| Source skipped (captcha/login/robots/non-HTML) | `source_skipped` | `source_id`, `error`(reason), `index`, `total` |

**Not emittable under Arnav's schema** (v1 events with no home): `browser_opened`, `source_inspected`, `extraction_completed`, `evidence_saved`, `research_completed`, `research_interrupted`. Treatment: they are **dropped from the callback**. The final state is carried by `completion_status`; finer detail goes to engine logs. Adding them would be a shared-contract change. See X4.

Emission is **once, in order, never simulated**. `sources_discovered` is emitted once so the frontend (append-only `source.discovered`) shows only selected sources. [V from dice.ts reducer]

---

## 8. Result schema (matches Arnav's contract §5.2) [C]

I implement **Arnav's schema exactly**. Models live in `backend/research/` only if Arnav's `models/research.py` does not export them. Importing his models would make me depend on his tree, importing mine would make him depend on mine. This is an open integration question (X1).

```python
DiscoveredSource(id, url, title, domain|None)
ProcessedSource(id, url, title, domain|None, status["completed"|"failed"|"skipped"],
                extracted_text="", snippet|None, error|None)
EvidenceItem(id, source_id, excerpt, relevance_note|None)
CitationMetadata(id, source_id, title, url, domain|None, quote|None)
ProcessingError(source_id|None, stage, message)
ResearchEngineResult(query, sources_discovered, sources_processed,
                     extracted_findings: list[str], evidence_references, citation_metadata,
                     processing_errors, completion_status["completed"|"partial"|"cancelled"|"failed"])
```

Field semantics I commit to:

| Field | Rule |
|---|---|
| `sources_discovered` | the ≤6 **selected** sources (what was emitted) |
| `ProcessedSource.extracted_text` | cleaned main page text, capped (default 60k chars) |
| `ProcessedSource.snippet` | first ~200 chars of the best passage, not the Tavily snippet |
| `extracted_findings` | verbatim top passages as strings, **no synthesis or paraphrase** (Synthesis owns that) |
| `EvidenceItem.excerpt` | verbatim substring of that source's `extracted_text` |
| `CitationMetadata.quote` | verbatim substring of `extracted_text` |
| `completion_status` | `completed` all ok · `partial` ≥1 ok and ≥1 not · `cancelled` stop requested · `failed` discovery fail or 0 sources ok |

**Integrity invariant (tested):** every `EvidenceItem.excerpt` and `CitationMetadata.quote` is a substring of its source's `extracted_text`; every `source_id` exists in `sources_processed`; no citation exists for a non-`completed` source.

**Lost v1 fields** (not representable in Arnav's schema): char offsets, `heading_path`, `retrieved_at`, `canonical_url`, per-passage `highlight` status, relevance score, error `code`. Proposal: keep them in engine-internal records and logs, and encode only `relevance_note` text. Preserving them in the result needs a schema extension (X5).

---

## 9. Cancellation and failure [D, C]

Cancellation: `cancel_event.is_set()` checked at the six points in section 5. On cancel: stop starting sources, close page/context/browser, and return `ResearchEngineResult(completion_status="cancelled", ...)` containing sources already processed. **Return vs raise** is not specified in Arnav's contract (X3).

| Failure | Level | Result |
|---|---|---|
| Discovery errors (section 3.3) | job-fatal | `completion_status="failed"`, `processing_errors` entry with `stage="discovery"` |
| Browser launch failure | job-fatal | `failed`, `stage="browser_launch"` |
| Navigation timeout / DNS / 4xx-5xx | source | `source_failed`, continue |
| Invalid/unsafe URL (incl. post-redirect) | source | `source_failed` or dropped pre-selection |
| Extraction empty / below min words | source | `source_failed` |
| CAPTCHA / login / robots / non-HTML | source | `source_skipped`, never bypassed |
| Page crash | source | `source_failed`; recreate context; **second crash in one job = job-fatal** |
| Highlight fails | none | recorded, source still `completed` |
| All sources failed | job | `failed` (matches Arnav §3.1: "0 sources succeeded → failed") |
| Callback raises | none | logged, ignored |
| Unexpected exception | job | cleanup in `finally`, then **propagates** (see X3) |

A source is `completed` only with non-empty extracted text and at least one valid passage.

---

## 10. Structure, dependencies, config

Arnav's tree is `backend/app/...`. I own only `backend/research/`:

```
backend/research/
  __init__.py        # exports run_research (+ models if not shared)
  models.py          # ResearchProgressEvent, ResearchEngineResult & submodels (if I own them)
  config.py          # env-driven settings
  discovery.py       # Tavily client, URL validation/canonicalize/dedupe/rank
  browser.py         # Playwright session, navigate, inspect, highlight, cleanup
  extraction.py      # main-content extraction, passages, evidence, citations
  engine.py          # run_research()
backend/research/tests/
```

Dependencies (research only; none are in Arnav's `requirements.txt`): `playwright`, `trafilatura`. `httpx` and `pydantic` already in his file. Dev: `pytest`, `pytest-asyncio`, `respx` already listed by Arnav. **New runtime deps** (`playwright`, `trafilatura`) require a change to the shared `backend/requirements.txt`, which is outside my ownership (X6).

Config (env): `TAVILY_API_KEY` (required), `DICE_RESEARCH_PAGE_TIMEOUT_S=20`, `DICE_RESEARCH_HEADLESS=false`, `DICE_RESEARCH_INTER_SOURCE_DELAY_MS=600`, `DICE_RESEARCH_MIN_WORDS=120`, `DICE_RESEARCH_PASSAGES_PER_SOURCE=5`, `DICE_RESEARCH_RESPECT_ROBOTS=true`. `.env.example` gets `TAVILY_API_KEY=` empty (X6, shared file). Setup: `playwright install chromium`. Python target 3.12 per Arnav §9.1. [C]

---

## 11. Mismatches and conflicts for approval

| ID | Item | Mine (v1) | Arnav's contract | Resolution proposed |
|---|---|---|---|---|
| **X1** | Who owns result/event models | own types | `models/research.py` exists and is his | **Needs decision.** Proposal: I define the models from §5 in `backend/research/models.py` exactly mirroring his schema; the adapter converts or his models accept mine via `model_validate`. Must confirm which side imports which. |
| **X2** | Import path / adapter invocation | n/a | adapter invokes `research_engine:run_research` per Anirudh; contract only says "package consumed through adapter" | **Unverified.** Cannot confirm until I read `adapters/research_engine.py` (B1). |
| **X3** | Cancellation result and error propagation | return `interrupted` result | contract: `asyncio.Event` set → orchestrator emits `research.stopped`; engine's expected behavior (return `cancelled` vs raise) is **not specified** | Proposal: return `completion_status="cancelled"`; for fatal job errors return `failed` with `processing_errors` **and** do not raise, except truly unexpected exceptions which propagate. **Needs Arnav to confirm.** |
| **X4** | Event vocabulary | 13 events incl. `browser_opened`, `evidence_saved`, `research_completed`, `research_interrupted` | 7 `event_type` values only | Dropped the 6 extras (§7). Needs approval, or a schema extension if finer progress is wanted. |
| **X5** | Result richness | offsets, heading_path, highlight status, error codes, canonical_url | none of these fields | Kept internal/logged only. Extension proposal if Synthesis/Gatekeeper need traceability beyond substring check. |
| **X6** | Shared files I need touched | n/a | `backend/requirements.txt`, `backend/.env.example` are his | I need `playwright`, `trafilatura` added and `TAVILY_API_KEY=` placeholder. **Anirudh approval required**; I will not edit them. |
| **X7** | `ProcessedSource.snippet` meaning | n/a | `source.completed.snippet` shown in the sidebar | I populate it with the best-passage text, not the Tavily snippet. Confirm that is acceptable. |
| **X8** | `ResearchProgressEvent` has no `requestId` | I echoed `request_id` | not in the event schema; adapter must add it from its own job | Fine, no action; noted so nobody expects it in the event. |
| **X9** | Event timing | n/a | §4.2 truthfulness rule: no `completed` before a stage ends | Engine honors this; the one-time `sources_discovered` fits it. |
| **X10** | `sources_discovered` semantics | candidates vs selected | "batch of discovered sources (≤6)" | I emit **only the selected ≤6**, once. Confirm. |
| **X11** | `error` message strings reaching the UI | structured codes | `source_failed.error: str \| None` | I put the code as a prefix: `"NAV_TIMEOUT: page did not load within 20s"`. Confirm. |
| **X12** | Windows event loop | unverified | Arnav runs uvicorn on Windows | Playwright needs the Proactor loop; his server must not force the selector loop. Needs his confirmation (B2). |

**Contract-text discrepancy inside Arnav's document:** §5 header says Phase 1 is awaiting "Hemant Interface Sign-off" (§10 item 6). This v2 is that sign-off request, **not** the sign-off itself. I am not signing off on the interface until B1 clears. His note that `run_research(query, max_sources=6, progress_callback=None)` "compatibility is preserved" holds for the signature as written.

---

## 12. Blockers before implementation

| ID | Blocker |
|---|---|
| **B1** | Fetch `origin/feature/backend-orchestration` and inspect `adapters/research_engine.py`, `models/research.py`, `models/events.py`, `orchestration/coordinator.py`, `job_manager.py`, and the tests. Confirm import path, exact call, expected return, and cancellation handling. |
| **B2** | Windows Proactor loop compatibility in Arnav's server (X12). |
| **B3** | Verify Tavily API facts in §3.1 against current docs. |
| **B4** | Anirudh approves X1, X3, X4, X5, X6, X7, X10, X11. |

---

## 13. Out of scope

No code, no Tavily client, no browser engine, no change to any shared contract, no frontend change, no resume/checkpoint, no second backend. Implementation begins only on Anirudh's written approval.
