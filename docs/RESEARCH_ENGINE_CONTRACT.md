# DICE Research Engine — Contract v3.1 (approvals recorded, Tavily verified)

**Status:** DRAFT v3.1 for Anirudh's FINAL approval. **No implementation exists. Phase 1 does not start until he approves this version.**
**Supersedes:** v3 (`d927b95`). **Changes in v3.1:** Anirudh's decisions recorded (§0.1); Tavily API facts verified (§8.1); X14 error-safety rules (§6.3); X2/X13/X12 updated with Arnav's statements (§12). **Integration target:** Arnav's `origin/feature/backend-orchestration` @ `e7f03fd` ("whack: add Phase 0 backend contract docs and Phase 1 FastAPI backend").
**Wire protocol source of truth:** `src/types/dice.ts`, `src/services/researchClient.ts`.

Legend: **[V]** verified in code or docs I read · **[D]** decided by Anirudh · **[S]** stated by Arnav in chat, not in code · **[P]** my proposal · **[?]** unresolved · **[X]** conflict, needs approval

---

## 0. What was read

| File (Arnav, `e7f03fd`) | Read |
|---|---|
| `backend/app/adapters/research_engine.py` | Yes, in full [V] |
| `backend/app/models/research.py` | Yes, in full [V] |
| `backend/app/models/events.py` | First ~130 lines (envelope, commands, `make_research_submitted`); event builders partially [V] |
| `backend/app/orchestration/coordinator.py` | Yes, in full [V] |
| `backend/app/orchestration/job_manager.py` | Stop/resume/replay/shutdown sections [V] |
| `backend/app/config.py`, `requirements.txt`, `.env.example` | Yes, in full [V] |
| `backend/app/agents/synthesis/agent.py`, `gatekeeper/agent.py` | Targeted search for the `engine_result` fields they consume [V] |
| Backend tests (`backend/app/tests/`) | **Not read** |
| `docs/BACKEND_AUDIT.md`, `FRONTEND_INTEGRATION_BLOCKERS.md` | **Not read** |
| `backend/app/models/events.py` remainder (event builders), `job_manager.py` first half | **Not read** |

Nothing was run. No test was executed, and I did not import his code.

### 0.1 Anirudh's decisions on v3 [D]

| Item | Decision | Conditions |
|---|---|---|
| X14 | **Approved** | Coordinate with Arnav so structured errors reach the frontend. Preserve error codes and meaningful messages. **Never expose API keys or sensitive exception details.** |
| X6 | **Approved** | `playwright` and `trafilatura` go into `requirements.txt`; `TAVILY_API_KEY=` goes into `.env.example`. Arnav-owned files, so Arnav makes the change. |
| X5 / X7 | **Approved for V1** | Offsets, heading paths, highlight status stay **internal**. Result preserves source title, URL, best supporting passage, extracted findings, citation metadata. |
| X2 / X13 | **Pending** Arnav's confirmation | Anirudh wants the module import path and verified uvicorn launch command settled before the final contract. |

Anirudh's instruction: once X2 and X13 are resolved, send him the final contract. **No implementation until he approves it.**

---

## 1. Ownership (unchanged)

I own `backend/research/` only. Everything under `backend/app/`, `src/`, `src-tauri/`, and shared files (`requirements.txt`, `.env.example`) is Arnav's or the frontend's. The engine never touches WebSocket or HTTP serving. [D]

---

## 2. Finalized decisions (Anirudh) [D]

| # | Decision |
|---|---|
| D1 | Discovery = **Tavily Search API** (not Brave). Free Researcher tier, 1,000 credits/month, **Basic** depth |
| D2 | `TAVILY_API_KEY` from env only; `.env.example` gets an empty placeholder; never hardcoded or committed |
| D3 | **No paid fallback, no silent provider switch, no fabricated results.** Quota exhaustion = clear structured error |
| D4 | Tavily is discovery only. **No Tavily Extract/Crawl** |
| D5 | Playwright Chromium, **headed**, isolated context, one page at a time, max 6 sources |
| D6 | Navigation timeout default **20 s**, configurable |
| D7 | Exactly 3 agents (Scout Swarm, Synthesis, Gatekeeper). **No browser AgentId** |
| D8 | **No checkpointing, no resume** in V1 |
| D9 | No vector DB, no extra agents, no microservices, no unnecessary abstractions |
| D10 | Interface = **Arnav's existing adapter** |
| D11 | Engine sends no WebSocket messages; progress via callback only |
| D12 | Shared contract changes need Anirudh + Arnav approval |

---

## 3. Interface — VERIFIED against `adapters/research_engine.py`

### 3.1 How the adapter calls me [V]

```python
fn = getattr(importlib.import_module(module_name), attr_name)      # "research:run_research"
kwargs = {"max_sources": capped, "progress_callback": progress_callback}
if "request_id"   in inspect.signature(fn).parameters: kwargs["request_id"]   = request_id
if "cancel_event" in inspect.signature(fn).parameters: kwargs["cancel_event"] = cancel_event
raw_result = await fn(query, **kwargs)
```

Return handling [V]: `ResearchEngineResult` instance → used as-is; `dict` → `model_validate(raw)`; anything else → `model_validate(raw, from_attributes=True)`.

### 3.2 Signature I will implement

```python
async def run_research(
    query: str,
    *,
    request_id: str | None = None,
    max_sources: int = 6,
    progress_callback: Callable[[ResearchProgressEvent], Awaitable[None] | None] | None = None,
    cancel_event: asyncio.Event | None = None,
) -> ResearchEngineResult
```

| Fact | Status |
|---|---|
| Adapter always passes `query` **positionally** and the rest as keywords | [V] |
| `request_id` and `cancel_event` are passed **only if my function declares those exact names** | [V]. Names must match exactly or cancellation silently stops working |
| `max_sources` already clamped to 1..6 by the adapter | [V] |
| `fn` must be an `async def` (it is awaited) | [V] |
| Module spec format `module:callable` | [V] |

### 3.3 Module path — NOT yet correct in his tree

| Where | Current value | Needed |
|---|---|---|
| `config.py` `dice_research_engine_module` default | `"research_engine:run_research"` [V] | `"research:run_research"` |
| `backend/.env.example` `DICE_RESEARCH_ENGINE_MODULE` | `research_engine:run_research` [V] | `research:run_research` |
| Arnav's statement that he'll change it | [S], not yet in commit `e7f03fd` | |

So `import research` must resolve. This requires **`backend/` on `sys.path`** (or the package installed) when `app.main` runs. The adapter does a plain `importlib.import_module("research")`; it does not add `backend/` to the path. If uvicorn is started from `backend/` as `uvicorn app.main:app`, the working directory is on `sys.path` and `research` resolves. If started from the repo root, it does not. **Needs Arnav to state the launch command (X13).** [?]

Also note: `dice_research_engine_mode` defaults to `"real"`. With no `research` package present the adapter raises `ResearchEngineUnavailableError`, so the backend is currently only runnable in `mock` mode. [V]

---

## 4. Models — VERIFIED against `models/research.py` [V]

I will define **field-for-field identical** Pydantic models in `backend/research/models.py` and never import `app.models`. The adapter's `model_validate(..., from_attributes=True)` then converts them. Names, optionality and literals must match exactly.

```python
DiscoveredSource(id: str, url: str, title: str, domain: str | None = None)

ProcessedSource(id, url, title, domain|None,
                status: Literal["completed","failed","skipped"],
                extracted_text: str = "", snippet: str | None = None, error: str | None = None)

EvidenceItem(id, source_id, excerpt: str, relevance_note: str | None = None)

CitationMetadata(id, source_id, title, url, domain|None, quote: str | None = None)

ProcessingError(source_id: str | None = None, stage: str, message: str)

ResearchProgressEvent(
    event_type: Literal["discovery_started","sources_discovered","source_processing",
                        "source_completed","source_failed","source_skipped","discovery_completed"],
    sources: list[DiscoveredSource] = [], source_id|None, url|None, title|None, domain|None,
    index: int|None, total: int|None, snippet|None, error|None, timestamp: str|None)

ResearchEngineResult(query: str, sources_discovered=[], sources_processed=[],
    extracted_findings: list[str]=[], evidence_references=[], citation_metadata=[],
    processing_errors=[], completion_status: Literal["completed","partial","cancelled","failed"])
```

Note `completion_status` has **no default** [V]. I must always set it.

**Drift risk:** two copies of the same schema. A test in `backend/research/tests/` will import `app.models.research` **only when available** (skip otherwise) and assert both field sets match, so drift fails loudly. [P]

---

## 5. Progress events — VERIFIED against `coordinator.py` [V]

What the coordinator actually does with each event:

| `event_type` | Coordinator behavior | What I must populate |
|---|---|---|
| `discovery_started` | **Ignored** (no branch) | optional |
| `sources_discovered` | `job.sources_discovered = progress.sources[:6]`; broadcasts `source.discovered` | `sources` |
| `source_processing` | broadcasts `source.processing` with `index or 1`, `total or len(discovered)` | `source_id, url, title, index, total` |
| `source_completed` / `source_failed` / `source_skipped` | broadcasts `source.completed` with mapped status and `snippet` | `source_id`, `snippet` |
| `discovery_completed` | **Ignored** (no branch) | optional |

Consequences [V]:
- **`error` on `source_failed` is never sent to the UI.** The coordinator reads only `source_id` and `snippet`. The reason a source failed reaches the user only through `processing_errors` in the final result, which the coordinator also discards (see §8). So per-source error text has **no UI path** today.
- **`snippet` is the only text the sidebar sees** for a source. It is sent on `completed`, `failed` and `skipped` alike. [V]
- `title` on `source_processing` becomes the "Reading source *i* of *n*: *title*" line in the frontend. [V from dice.ts]
- Emitting `source_processing` before the source is actually opened would violate his §4.2 truthfulness rule. I emit it at OPEN.
- **If I emit `sources_discovered` twice**, the second overwrites `job.sources_discovered` and re-broadcasts. The frontend appends by id and dedupes, so it is safe but pointless. I emit it **once**. [V]

**Not representable, dropped from the callback:** `browser_opened`, `source_inspected`, `extraction_completed`, `evidence_saved`, `research_completed`, `research_interrupted`. [V that no event exists]

---

## 6. Cancellation and errors — VERIFIED against `coordinator.py`, `job_manager.py`

### 6.1 What the coordinator does [V]

```python
engine_result = await research_engine.run(...)
if job.cancel_event.is_set() or engine_result.completion_status == "cancelled":
    → _handle_cancelled           # emits research.stopped
if engine_result.completion_status == "failed":
    → _handle_failure("Research engine failed to extract usable sources.")
# "completed" and "partial" both continue to Synthesis
```

And the outer handlers [V]:
- `except asyncio.CancelledError` → `_handle_cancelled` (note: it **swallows** the cancellation, does not re-raise).
- `except Exception` → `_handle_failure(str(exc))`, i.e. an exception from me **would** surface its message to the user.

`job_manager.stop_job` sets `cancel_event`. `shutdown()` sets it **and** calls `job.task.cancel()`. [V]

### 6.2 Resulting rules for the engine

| Situation | Engine behavior | Verified basis |
|---|---|---|
| `cancel_event` set | stop starting sources, clean up, **return** `completion_status="cancelled"` with what was processed | [V] coordinator handles it; matches Arnav's statement [S] |
| `asyncio.CancelledError` (shutdown) | `finally` cleanup, **re-raise** | [V] coordinator catches it |
| Fatal job error (Tavily, browser launch) | **return** `completion_status="failed"` + `processing_errors`, do not raise | [S] and consistent with coordinator |
| 0 sources succeeded | **return** `failed` | [V] coordinator: `failed` → job fails |
| ≥1 ok and ≥1 not | `partial` | [V] flows to Synthesis; Gatekeeper reads `partial` |
| Unexpected exception | `finally` cleanup, then **let it propagate** | [V] coordinator turns `str(exc)` into the user-visible error |

### 6.3 X14 — structured errors must reach the user (APPROVED) [D]

Current state [V in `e7f03fd`]: when the engine returns `failed`, `coordinator.py` discards `processing_errors` and emits the fixed text "Research engine failed to extract usable sources." So `DISCOVERY_QUOTA_EXHAUSTED` etc. are invisible today.

Approved fix (Arnav's file, `coordinator.py` `_handle_failure` call site): build the `research.failed` error text from `engine_result.processing_errors`. Arnav makes the change; I do not touch `backend/app/`.

**Engine-side safety rules (Anirudh's condition: never expose API keys or sensitive details):**

1. `ProcessingError.message` is **always** `"<CODE>: <short human sentence>"`, composed from a fixed table of my own strings, e.g. `DISCOVERY_QUOTA_EXHAUSTED: Search quota reached for this month. Try again after the quota resets.`
2. **Never** put into a message: the API key or any part of it, the `Authorization` header, request headers, raw HTTP bodies, stack traces, file paths, or `str(exception)` of third-party exceptions. Tavily's own `detail.error` text is **not forwarded** (it can contain plan or account details); only my mapped sentence is.
3. A redaction pass runs on every `ProcessingError.message` before it leaves the engine: any `tvly-[A-Za-z0-9_-]+` token and any `Bearer ...` substring is replaced with `[redacted]`. Tested.
4. Per-source failures use the same format (`NAV_TIMEOUT: Page did not load within 20 seconds.`) and appear in `processing_errors` with `source_id` and `stage`.
5. Logs follow the same redaction; the key is never logged, including at DEBUG.

Fixed message table (V1): `DISCOVERY_NOT_CONFIGURED`, `DISCOVERY_AUTH_FAILED`, `DISCOVERY_QUOTA_EXHAUSTED`, `DISCOVERY_RATE_LIMITED`, `DISCOVERY_NETWORK`, `DISCOVERY_BAD_REQUEST`, `DISCOVERY_EMPTY`, `DISCOVERY_BAD_RESPONSE`, `BROWSER_LAUNCH_FAILED`, `BROWSER_CRASHED`, `NAV_TIMEOUT`, `NAV_FAILED`, `URL_REJECTED`, `EXTRACTION_EMPTY`, `CAPTCHA_DETECTED`, `LOGIN_REQUIRED`, `ROBOTS_DENIED`, `NON_HTML`, `CANCELLED`.

### 6.4 Cancellation points (D) [D]

Before discovery · after discovery · before each source · after OPEN · after EXTRACT · between sources · inside the Tavily call (via `asyncio.wait` on the cancel event) · inside page waits.

---

## 7. Data flow: what Synthesis and Gatekeeper actually read [V]

**Synthesis (`agents/synthesis/agent.py`):**
- `usable_sources` = `sources_processed` with `status=="completed"` **and** (`extracted_text.strip()` or `snippet`).
- If no usable source **and** no `evidence_references` → fails before calling Ollama.
- Prompt gets `extracted_text[:4000]` per source, plus `evidence_references` and `citation_metadata` dumped whole.
- Backfills citations from `engine_result.citation_metadata` if the LLM omits any.
- `discovered_urls` = map of `sources_discovered` by URL (used to validate citations).

**Gatekeeper (`agents/gatekeeper/agent.py`):**
- Succeeded IDs = `sources_processed` with `status=="completed"`.
- Valid URLs = `sources_discovered` urls ∪ `sources_processed` urls.
- Reads `completion_status == "partial"` specially (line ~130).
- Prompt gets `extracted_text[:3000]` per source plus `evidence_references`.

Design implications for me [P]:
1. **Only the first ~3–4k characters of each source matter.** `extracted_text` will be **ordered best passages first**, then the rest of the main content, instead of document order. The hard cap stays configurable (default 12k chars, down from v2's 60k, since nothing downstream reads more than 4k).
2. **The `url` I put in `ProcessedSource` and `CitationMetadata` must equal the `url` in `sources_discovered`** exactly, because both agents match by URL string. If I redirect-resolve or canonicalize the URL, I must keep the **original discovered URL** in all three places and put the final URL nowhere else. Otherwise citations fail validation. [V from the `discovered_urls` set logic]
3. **`CitationMetadata.quote` and `EvidenceItem.excerpt` must be verbatim substrings of `extracted_text`**, so Gatekeeper's evidence check can pass. Tested.
4. **`ProcessedSource.id` must equal `DiscoveredSource.id`**, and `EvidenceItem.source_id` / `CitationMetadata.source_id` must reference it. Source IDs: `src-1` … `src-6` (matches his mock and contract examples). [V]
5. **Every non-completed source still appears in `sources_processed`** with `status` and `error`, so Gatekeeper and the UI agree on what happened.

---

## 8. Tavily discovery

### 8.1 Tavily API facts — VERIFIED against docs.tavily.com (1 Dec 2026) [V]

| Item | Verified fact |
|---|---|
| Endpoint | `POST https://api.tavily.com/search` |
| Auth | Header `Authorization: Bearer <TAVILY_API_KEY>` (keys look like `tvly-...`) |
| Body | JSON. `query` (string), `search_depth` (`basic` default; also `advanced`, `fast`, `ultra-fast`), `max_results` (0..20, default 10), `topic` (`general` default), `include_answer`/`include_raw_content`/`include_images` default `false`, `include_domains` (max 300), `exclude_domains` (max 150), `include_usage` |
| Cost | `basic`, `fast`, `ultra-fast` = **1 credit**; `advanced` = **2 credits** |
| Credit-cost trap | `auto_parameters: true` may silently switch `search_depth` to `advanced` (2 credits). **I will never enable `auto_parameters` and will always send `search_depth: "basic"` explicitly.** |
| Free tier | **1,000 credits/month, no credit card required** (Researcher plan). Pay-as-you-go is **$0.008/credit** and is **not** enabled by default |
| Rate limit | HTTP **429** when exceeded; honor `Retry-After` if present. Free plan reported at ~100 requests/min by a third-party source [not from Tavily's own page; treat as unverified] |
| Success response | `results[]` each with `title`, `url`, `content` (snippet text), `score` (float), `raw_content` (null unless requested), `id`; top-level `query`, `response_time`, `request_id`, optional `usage.credits` |
| Error bodies | JSON `{"detail": {"error": "..."}}`. Validation errors (422) use `{"detail": [ {type, loc, msg, input} ]}` |

Documented HTTP errors and my mapping:

| HTTP | Tavily meaning (from docs) | Engine code |
|---|---|---|
| 400 | Bad request (e.g. invalid parameter) | `DISCOVERY_BAD_REQUEST` (a bug in my request; log, do not retry) |
| 401 | Missing or invalid API key | `DISCOVERY_AUTH_FAILED` |
| 422 | Request body validation error | `DISCOVERY_BAD_REQUEST` |
| 429 | Excessive requests / rate limit | `DISCOVERY_RATE_LIMITED` (one bounded retry per `Retry-After`) |
| 432 | Plan usage limit exceeded | `DISCOVERY_QUOTA_EXHAUSTED` |
| 433 | Pay-as-you-go limit exceeded | `DISCOVERY_QUOTA_EXHAUSTED` |
| 434 | Live-fetch capacity exceeded (only with `max_age_hours`) | not applicable: I never send `max_age_hours` |
| 5xx | Internal server error | `DISCOVERY_NETWORK` (service-side; one retry, then fail) |

Budget: **one `basic` search per job = 1 credit ≈ 1,000 jobs/month on the free tier.** The retry-on-empty option stays off by default.

Still not verified: the exact numeric free-tier requests-per-minute limit from Tavily's own page. The 429 path handles it either way.

### 8.2 Behavior

1. Missing/empty `TAVILY_API_KEY` → `failed`, no network call.
2. One call, `search_depth="basic"`, `max_results = min(max_sources + 4, 10)` to allow for rejects.
3. Map to `{title, url, snippet}`; validate → canonicalize → dedupe → drop blocked → rank → select ≤ `max_sources`.
4. Zero usable → `failed`, never fabricated.
5. No retry except a single bounded one on 429 honoring `Retry-After` (cap 5 s). No fallback provider. [D]

### 8.3 Error codes (in `ProcessingError.message`, `stage="discovery"`)

`DISCOVERY_NOT_CONFIGURED`, `DISCOVERY_AUTH_FAILED`, `DISCOVERY_QUOTA_EXHAUSTED`, `DISCOVERY_RATE_LIMITED`, `DISCOVERY_NETWORK`, `DISCOVERY_BAD_REQUEST`, `DISCOVERY_EMPTY`, `DISCOVERY_BAD_RESPONSE`. All job-fatal → `completion_status="failed"`. (Visibility to the user: see §6.3.)

---

## 9. Scout and browser

**Scout Swarm = one deterministic pipeline.** No agents. Steps: validate query → Tavily → URL validation (scheme, host, no creds, reject loopback/private/link-local, re-check after redirect) → canonicalize → dedupe → rank (Tavily score, max 2 per domain, non-HTML down-ranked) → select ≤6. [P]

**Browser (D5, D6):** Playwright bundled Chromium, `headless=False`, **one `Browser`, one ephemeral `BrowserContext` per job**, one `Page` at a time. Never `connect_over_cdp`, never the user's profile or `user_data_dir`. Lifecycle per source:

```
OPEN → INSPECT → EXTRACT → HIGHLIGHT → SAVE → CLOSE → NEXT
```

`page.close()` in `finally`; assert `len(context.pages) <= 1` at each OPEN. Navigation `goto(..., wait_until="domcontentloaded", timeout=20_000)` + bounded settle + minimum-text gate. Evidence comes from the **live rendered DOM**, not Tavily snippets. CAPTCHA / login / robots / non-HTML → `source_skipped`, never bypassed. Highlight is best-effort and never decides success; extracted ≠ relevant ≠ highlighted. [D/P]

Event timing [V from §5]: `source_processing` fires at OPEN; `source_completed|failed|skipped` fires after CLOSE of that page, before the next OPEN.

---

## 10. Failure matrix (final)

| Failure | Level | Outcome |
|---|---|---|
| Discovery errors (§8.3) | job-fatal | return `failed` |
| Browser launch failure | job-fatal | return `failed`, `stage="browser_launch"` |
| Navigation timeout / DNS / HTTP error | source | `source_failed`, continue |
| Unsafe/invalid URL (incl. post-redirect) | source | `source_failed` |
| Extraction empty / below min words | source | `source_failed` |
| CAPTCHA / login wall / robots / non-HTML | source | `source_skipped` |
| Page crash | source | `source_failed`, recreate context; **second crash = job-fatal** |
| Highlight fails | none | recorded, source still `completed` |
| All sources failed | job | `failed` |
| Callback raises | none | caught and logged |
| Cancellation | interrupt | return `cancelled` |
| `CancelledError` | interrupt | cleanup, **re-raise** |
| Unexpected exception | job | cleanup, **propagate** |

A source is `completed` only with non-empty `extracted_text` and at least one valid evidence item.

---

## 11. Structure, dependencies, configuration

```
backend/research/
  __init__.py     # exports run_research
  models.py       # §4 mirror models
  config.py       # env settings
  discovery.py    # Tavily client + URL validate/canonicalize/dedupe/rank
  browser.py      # Playwright session, navigate, inspect, highlight, cleanup
  extraction.py   # content extraction, passages, evidence, citations
  engine.py       # run_research()
backend/research/tests/
```

**Dependencies.** Arnav's `requirements.txt` currently has `fastapi, uvicorn, pydantic, pydantic-settings, httpx, python-dotenv, pytest, pytest-asyncio, respx` [V]. I need to add **`playwright`** and (proposed) **`trafilatura`**. Both are **absent** [V]. The file is Arnav's, so this is an approval item (X6). Without them, `import research` fails at module load in real mode.

**Config** (env; names mine, must not collide with `DICE_*` backend vars [V: his are `DICE_HOST/PORT/MAX_SOURCES/LOG_LEVEL/RESEARCH_ENGINE_MODE/MODULE`]): `TAVILY_API_KEY` (required), `DICE_RESEARCH_PAGE_TIMEOUT_S=20`, `DICE_RESEARCH_HEADLESS=false`, `DICE_RESEARCH_SETTLE_MS`, `DICE_RESEARCH_INTER_SOURCE_DELAY_MS=600`, `DICE_RESEARCH_MIN_WORDS=120`, `DICE_RESEARCH_PASSAGES_PER_SOURCE=5`, `DICE_RESEARCH_MAX_TEXT_CHARS=12000`, `DICE_RESEARCH_RESPECT_ROBOTS=true`. His `Settings` uses `extra="ignore"` [V], so my extra variables in his `.env` do not break him. I read my own settings independently (`os.environ` / my own `.env` load), never via `app.config`.

Setup: `playwright install chromium`. Python 3.12 target [V from his §9.1].

---

## 12. Conflict and approval table

Status key: **Resolved** = verified in code · **Stated** = Arnav said it, code not changed yet · **Open** = needs decision.

| ID | Item | Status |
|---|---|---|
| X1 | Model ownership: `app/models/research.py` owns; I mirror in `backend/research/models.py`; adapter converts | **Resolved** [V]: `model_validate(..., from_attributes=True)` confirmed |
| X2 | Import path | **Stated by Arnav, not yet verified.** He reports `config.py`, `.env.example` and the adapter default `module_spec` now read `research:run_research`. Commit `e7f03fd` (the newest I can see) still has the old value. Verify after his push |
| X3 | Cancel returns `cancelled`; fatal returns `failed`; no raise | **Resolved** [V] in `coordinator.py`; `CancelledError` still handled |
| X4 | 6 v1 events with no home | **Resolved** [V]: no such `event_type` exists; dropped |
| X5 | v1 traceability fields (offsets, heading, highlight status, canonical URL) | **Approved for V1** by Anirudh: internal only |
| X6 | `playwright`, `trafilatura` in `requirements.txt`; `TAVILY_API_KEY=` in `.env.example` | **Approved by Anirudh**; Arnav makes the change. Verify after his push |
| X7 | `ProcessedSource.snippet` = best supporting passage (what the sidebar shows) | **Approved for V1** by Anirudh |
| X8 | `requestId` absent from `ResearchProgressEvent` | **Resolved** [V]: coordinator adds it from `job.request_id` |
| X9 | Truthfulness rule | **Resolved**: honored by event timing in §9 |
| X10 | `sources_discovered` carries only selected ≤6, once | **Resolved** [V]: coordinator slices to `dice_max_sources` anyway |
| X11 | Source error strings | **Superseded**: `source_failed.error` is **not forwarded** by the coordinator [V]; only final `processing_errors`, which are also dropped on `failed` (see X14) |
| X12 | Windows Proactor loop inside his server | **Stated by Arnav**: launched without `--reload` and without any selector-loop override, so the default ProactorEventLoop is kept. Not yet verified in his code or README. I will still add a startup check in `browser.py` that raises `BROWSER_LAUNCH_FAILED` with a clear message if the loop cannot spawn subprocesses |
| **X13** | `research` must be importable: `backend/` on `sys.path` | **Stated by Arnav**: `uvicorn app.main:app` is run **from `backend/`**, so both `app` and `research` are top-level importable. Matches my layout. Ask Arnav to record the command in `BACKEND_CONTRACT.md` or a README. Not yet verified in his repo |
| **X14** | Coordinator discards `processing_errors` on `failed` | **Approved by Anirudh.** Arnav changes `coordinator.py`. Safety rules for my messages in §6.3. Verify after his push |
| **X15** | Source `url` must equal the discovered URL in all three result lists (both agents match by URL string) | **Resolved by design** [V]. Final redirected URL is kept internal only |
| **X16** | Default `dice_research_engine_mode="real"` with no `research` package makes the backend unrunnable until Phase 1 exists | **Info**. Dev uses `DICE_RESEARCH_ENGINE_MODE=mock` meanwhile |
| **X17** | Synthesis/Gatekeeper read only 4k/3k chars of `extracted_text` | **Resolved by design**: best-passage-first ordering, 12k cap |
| **X18** | Coordinator's cancel message for the scout agent is always "Stopped by user" | **Info**, no action |

**Interface sign-off (his §10 item 6):** Section 3.2 and §4 above are what I would sign. **Not signing until Anirudh approves** and X2/X13/X14 are settled.

---

## 13. Blockers before Phase 1

| ID | Blocker | Status |
|---|---|---|
| B1 | Read Arnav's implementation | **Cleared** for the files in §0 |
| B2 | Windows loop / launch command (X12, X13) | **Stated by Arnav**, not yet visible in code |
| B3 | Tavily API facts | **Cleared**, §8.1 |
| B4 | Anirudh decisions on X5, X6, X7, X14 | **Cleared**, §0.1 |
| B5 | Arnav pushes: module path (X2), requirements + `.env.example` (X6), coordinator error message (X14), launch command documented (X13) | **Open**. His branch tip is still `e7f03fd` in my clone |
| B6 | Anirudh approves **this final contract** | **Open** |

After B5, I will re-read the changed files, mark X2/X6/X13/X14 as verified, and send the final contract to Anirudh.

---

## 14. Out of scope

No code, no Tavily client, no browser engine, no change to any shared contract or any file under `backend/app/`, no frontend change, no resume or checkpoint, no second backend.
