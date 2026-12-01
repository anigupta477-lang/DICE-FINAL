# DICE Research Engine — Contract (Phase 0)

Status: **DRAFT for Anirudh's review. Nothing here is implemented.**
Legend: **[V]** verified · **[P]** proposed · **[A]** assumption · **[?]** unresolved

---

## 1. Scope and boundary

```
 Frontend (done)  <--WS-->  Arnav: FastAPI + job manager + Synthesis + Gatekeeper
                                      |
                                      |  await run_research(...)   (Python call)
                                      v
                          +---------------------------+
                          |  RESEARCH ENGINE (ours)   |
                          |  discovery -> browser ->  |
                          |  extraction -> evidence   |
                          +---------------------------+
```

The engine is a **library**. It has no server, no sockets, no LLM calls. It receives a query and returns evidence.

---

## 2. Source discovery provider comparison

Verified facts are limited to what was searched on 1 Dec 2026. **Re-verify pricing before committing.**

| Provider | Key? | Cost / limits | Quality | Local-first | Risk |
|---|---|---|---|---|---|
| **Brave Search API** | Yes | Free tier was replaced by metered billing: $5 per 1,000 requests, with $5 monthly credit (~1,000 queries) [V: implicator.ai, brave.com]. A saved card is required. Pages also advertise "up to $20 free" [conflicting; **verify at signup**] | High, own index | Needs internet + key | Billing surprise |
| **DuckDuckGo via `ddgs`** (unofficial scrape) | No | Free; maintainers and docs warn of 429s and intermittent failure depending on IP/region [V: PyPI pages] | Medium | Yes (no key) | Breaks without notice; ToS grey area |
| **SearXNG (self-hosted)** | No | Free; you run the instance | Medium, depends on upstreams | Yes, but a Docker/Python service to ship | Ops burden; unfit for a desktop installer |
| **Tavily** | Yes | Has a free tier, **[?] limits unverified in this audit** | Tuned for LLM use | Needs key | Third-party dependency |
| **Google Programmable Search** | Yes | **[?] unverified in this audit** | High | Needs key | Quota and setup friction |
| **Bing Web Search API** | — | **[?] Not verified; assume retired or restricted. Do not plan on it.** | — | — | — |
| **Wikipedia/other REST APIs** | No | Free | Narrow | Yes | Not general web |

### Recommendation [P]

**Implement a `SearchProvider` protocol with ONE initial backend: Brave Search API**, key from env `BRAVE_API_KEY`.

Reasons:
1. Official API: stable JSON, no HTML scraping, no 429 roulette from IP reputation.
2. Own index, high quality.
3. Cost is bounded: a research job needs 2 to 3 queries, so about $0.015 per job; $5 credit covers ~300+ jobs/month. [A: 3 queries per job]
4. Failure mode is explicit (401, 429 with headers), so we can report honestly.

**Explicit fallback policy:** if no key is configured or the call fails, the engine returns `status="failed"`, `error.code="DISCOVERY_UNAVAILABLE"`. It does **not** silently switch to scraping or sample URLs.

`ddgs` may be added later as an **opt-in, clearly labelled** secondary provider (`DICE_SEARCH_PROVIDER=ddgs`), never as a silent fallback.

Unresolved: Q2 (who owns the key). If the team refuses any paid dependency, the honest alternative is `ddgs` with the reliability caveat above.

---

## 3. Scout Swarm architecture

### Do we need multiple agents? **No.** [P]

The frontend only needs one `scout_swarm` status row. The work is a linear pipeline with no branching decisions that benefit from independent agents. Multiple concurrent agents would add LLM cost, latency and non-determinism, with nothing to parallelize because the browser is sequential by design.

**Recommendation:** a single coordinated pipeline (`Scout`) shown as the "Scout Swarm" in UI. The name is branding; the implementation is deterministic functions. An LLM step (query rewriting) is **optional** and, since the engine must not own Ollama (Arnav does), is left as an injected callable `query_expander: Callable[[str], Awaitable[list[str]]] | None`. Default: deterministic expansion.

### Pipeline

```
query
  |  1. normalize (trim, length cap, strip control chars)
  |  2. formulate 1..3 search queries
  |        - original
  |        - original + intent hint ("explained", "overview")     [deterministic]
  |        - optional LLM expansion (injected)
  |  3. provider.search(q) for each        -> raw results {title,url,snippet}
  |  4. validate URLs   (scheme http/https, host present, no creds, not private/loopback IP)
  |  5. canonicalize + dedupe (strip utm_*, fragments, trailing slash, www., http->https)
  |  6. rank
  |  7. select top N (N <= 6) with domain diversity cap
  v
selected sources
```

### Ranking (deterministic, explainable) [P]

Score = weighted sum, all inputs are visible in the result:

| Signal | Notes |
|---|---|
| Provider rank position | Reciprocal rank, merged across queries |
| Query-term overlap in title + snippet | Simple token overlap |
| Domain diversity | Max 2 per registrable domain |
| Content-type penalty | `.pdf`, `.zip`, video hosts: deprioritize (v1 extracts HTML only) |
| Blocklist | Social login walls, known paywalled/captcha-heavy hosts (configurable) |

No claim that this equals "relevance." It is a ranking heuristic; real relevance is judged after extraction (section 6).

### Inputs / outputs / errors / progress

| | |
|---|---|
| **In** | `query: str`, `max_sources`, `ScoutConfig` |
| **Out** | `list[DiscoveredSource]` (all validated candidates), `list[Source]` selected |
| **Errors** | `DISCOVERY_UNAVAILABLE` (no key / HTTP 401 / network), `DISCOVERY_RATE_LIMITED`, `DISCOVERY_EMPTY` (0 usable results) |
| **Progress** | `discovery_started`, `source_discovered` (each candidate), `discovery_completed`, then `source_selected` (each pick) |

All discovery errors are **job-fatal**: with no sources there is nothing to read.

---

## 4. Evidence and citation data model

Three separate operations, three separate fields [per brief section 7]:

1. **Extracted**: text pulled from the page.
2. **Relevant**: the engine judged a passage relevant (score + reason).
3. **Highlighted**: the browser actually marked it on screen (`highlight.status`).

A passage can be extracted and relevant yet **not highlighted** (blocked DOM, shadow DOM, PDF, failed text match). That is recorded honestly, never faked.

```python
# models (pydantic v2 or dataclasses; align with Arnav) [P]

class Source:
    source_id: str            # "src_001" stable within a job
    order: int                # 0-based
    original_url: str
    canonical_url: str | None # after redirects + <link rel=canonical>
    final_url: str | None     # after redirects
    domain: str               # registrable domain
    title: str                # from search result, updated from page
    search_snippet: str | None
    rank_score: float
    status: Literal["queued","processing","completed","failed","skipped"]
    error: SourceError | None
    extraction: Extraction | None
    started_at: datetime | None
    finished_at: datetime | None

class SourceError:
    code: str                 # NAV_TIMEOUT, NAV_FAILED, ROBOTS_DENIED, CAPTCHA, LOGIN_REQUIRED,
                              # NON_HTML, EXTRACTION_EMPTY, BROWSER_CRASH, CANCELLED
    message: str              # human readable, no stack traces
    recoverable: bool

class Extraction:
    page_title: str
    lang: str | None
    published: str | None     # only if page metadata states it; never guessed
    byline: str | None
    word_count: int
    text: str                 # main content, cleaned
    headings: list[str]
    extracted_at: datetime
    method: Literal["trafilatura","dom_fallback"]
    passages: list[Passage]

class Passage:
    passage_id: str           # "psg_001_03" = source 1, passage 3
    source_id: str
    text: str                 # verbatim substring of Extraction.text
    char_start: int           # offsets into Extraction.text (verifiable)
    char_end: int
    heading_path: list[str]   # nearest preceding headings
    relevance: float          # 0..1, deterministic scorer
    relevance_reason: str     # e.g. "matches: 'x', 'y'"; no LLM claim
    highlight: HighlightResult

class HighlightResult:
    status: Literal["highlighted","not_attempted","not_found","blocked","failed"]
    attempted_at: datetime | None

class Citation:
    citation_id: str          # "cit_001_03" == passage-derived
    source_id: str
    passage_id: str
    title: str
    url: str                  # canonical if known, else final, else original
    original_url: str
    domain: str
    quote: str                # == Passage.text (verbatim, maybe trimmed at sentence edge)
    heading_path: list[str]
    retrieved_at: datetime
```

**Integrity invariant (testable)** [P]: for every `Passage`, `extraction.text[char_start:char_end] == passage.text`. Every `Citation.quote` is a substring of its source's `Extraction.text`. No citation can exist without a processed source. A test enforces this so Synthesis can't be handed invented quotes.

**Mapping to frontend `CitationItem`** (Arnav/Synthesis does this): `id=citation_id, title, url, domain, quote`.

---

## 5. Sequential Playwright lifecycle

### 5.1 Lifecycle

```
          +--------- for each selected source, strictly one at a time ---------+
          |                                                                    |
 OPEN --> INSPECT --> EXTRACT --> HIGHLIGHT --> SAVE --> CLOSE --> NEXT
  |          |           |            |           |        |
  |          |           |            |           |        +-- page.close(); always, in finally
  |          |           |            |           +-- append to result; emit evidence_saved
  |          |           |            +-- best-effort; failure != source failure
  |          |           +-- text + passages (works headless or headed)
  |          +-- classify: captcha? login wall? non-HTML? consent banner? JS-empty?
  +-- robots check -> page = context.new_page(); goto(url)
```

| Stage | Behavior |
|---|---|
| OPEN | Check cancellation. Fetch and honor `robots.txt` (cached per origin). `goto(url, wait_until="domcontentloaded", timeout=T)`. Record redirect chain and final URL. |
| INSPECT | Check status code, `Content-Type`, final-host SSRF check, captcha/login/paywall signatures. Try dismissing consent banners (click only recognized consent controls; never fill forms). Wait for content: network-idle **bounded** plus a minimum-text gate to cope with JS rendering. |
| EXTRACT | `trafilatura` over `page.content()` of the rendered DOM. If empty, fall back to a DOM text pass on `<main>/<article>`. If still below minimum words: `EXTRACTION_EMPTY`. |
| HIGHLIGHT | Optional. Inject a highlight overlay for the top-k passages **only if** the text is found in the live DOM. Result recorded per passage. Never required for success. |
| SAVE | Persist `Extraction` + passages into the in-memory result; emit event. If the engine is given an `evidence_dir`, also write JSON (opt-in). |
| CLOSE | `await page.close()` in `finally`, even on error/cancel. Assert `len(context.pages) == 0` before the next source. |
| NEXT | Per-source pause (e.g. 600 ms) so a visible window is readable. Configurable; 0 in tests. |

**Strict invariants** [P], each covered by tests:
- At most one page open: `assert len(context.pages) <= 1` at every OPEN.
- Sources processed in `order`.
- No `asyncio.gather` over pages. No pool.
- Cancellation checked before OPEN, after OPEN, after EXTRACT, between sources.

### 5.2 Visible window vs isolated context (the key distinction)

These are **independent axes**:

| Concept | What it controls | Setting |
|---|---|---|
| **Isolated context** | Cookies, storage, cache, permissions, sessions. A separate "profile" from the user's real browser. | `browser.new_context()` (ephemeral) or a dedicated `user_data_dir` via `launch_persistent_context` |
| **Visible window** | Whether a Chromium window is rendered on screen. | `headless=False` vs `True` |

- A **headed** window can still be **fully isolated** (a fresh Chromium with its own profile that Playwright launched). It does not attach to, reuse, or touch the user's Chrome/Edge. [V: Playwright launches its own browser process; `launch_persistent_context` takes a `user_data_dir` that you choose.]
- **Never** point `user_data_dir` at the user's real Chrome/Edge "User Data" folder. [V: common pitfall in community Q&A.] That would use their live profile, may conflict with a running Chrome, and violates the "never touch personal tabs" rule.
- **Never** use `connect_over_cdp` to attach to a running personal browser.

**Recommendation** [P]:
- Use Playwright's **bundled Chromium** (`playwright install chromium`), launched `headless=False` by default for the "visible sequential experience", with `headless=True` via config for tests/CI/servers.
- Use a **single `Browser` + a single ephemeral `BrowserContext`** per job. Ephemeral means no cookies persist between jobs (privacy, reproducibility). A persistent profile is not needed: we do not log in to anything.
- Reasoning against `launch_persistent_context`: it ties you to one profile directory and complicates cleanup; we have no state worth keeping.

Visible-window caveats [?]: window placement and not stealing focus from the Orb need OS-level handling (e.g. `--window-position`, `--window-size` launch args, and `bring_to_front` avoidance). Verify on Windows in Phase 1. **Q3** asks if visible is a requirement.

### 5.3 Windows-specific [?]

Playwright's async API spawns a subprocess and needs an asyncio loop that supports subprocesses. On Windows that is the **Proactor** loop (default on Python 3.8+). Some servers (uvicorn with reload or certain configs) switch to the Selector loop, which breaks Playwright with `NotImplementedError`. **This must be tested inside Arnav's actual server process before Phase 1 is declared done.** Fallback if it conflicts: run the engine in a worker subprocess/thread with its own proactor loop. Flagging early because it will otherwise surface at integration.

---

## 6. Content extraction and relevance

1. **Main content:** `trafilatura.extract(html, include_comments=False, include_tables=True, favor_precision=True)`. Fallback to a minimal DOM pass.
2. **Segmentation:** split into paragraphs; track nearest headings → `heading_path`.
3. **Relevance scoring (deterministic):** BM25-style term overlap between the query (plus its expansions) and each paragraph, with small bonuses for heading match, length in a sane range, and numeric/date density when the query asks for facts. Keep top `k` (default 5) with a score threshold.
4. **Passage bounds:** sentence-aligned, 200 to 800 chars. Always a verbatim slice (offsets preserved).
5. **No LLM** in the engine's relevance step. "Relevant" means "scored by this documented function", not "semantically verified". Synthesis may re-rank.

This keeps traceability simple and tests deterministic. It is weaker than embedding-based relevance; stated plainly as a v1 limitation.

---

## 7. Engine interface

### 7.1 Is `run_research(query, max_sources=6, progress_callback=None)` sufficient? **No.**

Missing: cancellation, config (timeouts, headless, provider), a request ID so events correlate with Arnav's job, injectable provider for tests, and a typed result.

### 7.2 Proposed signature [P]

```python
async def run_research(
    query: str,
    *,
    request_id: str,                         # frontend's requestId; echoed in every event
    max_sources: int = 6,                    # hard-clamped to 1..6
    config: ResearchConfig | None = None,
    on_event: Callable[[ResearchEvent], Awaitable[None] | None] | None = None,
    cancel: asyncio.Event | None = None,     # set() to stop; engine closes page and returns "interrupted"
    search_provider: SearchProvider | None = None,   # injectable (tests, alt providers)
) -> ResearchResult: ...
```

Cancellation: either `cancel.set()` (cooperative, preferred) **or** Arnav cancelling the asyncio Task (`CancelledError` is handled in `finally` cleanup). Both end with browser closed.

Callback errors **must not** crash research: the engine wraps `on_event` in try/except and logs.

### 7.3 `ResearchConfig`

```python
class ResearchConfig:
    page_timeout_s: float = 20.0
    job_timeout_s: float = 180.0
    headless: bool = False
    inter_source_delay_ms: int = 600
    respect_robots: bool = True
    min_words: int = 120
    passages_per_source: int = 5
    highlight: bool = True
    user_agent: str | None = None            # default: honest, identifies DICE
    blocked_domains: list[str] = []
    window_size: tuple[int,int] = (1100, 800)
    evidence_dir: Path | None = None
```

### 7.4 `ResearchResult`

```python
class ResearchResult:
    request_id: str
    query: str
    status: Literal["completed","partial","failed","interrupted"]
    discovered: list[DiscoveredSource]       # every validated candidate
    selected: list[Source]                   # up to 6, with per-source status/error
    evidence: list[Passage]                  # flat, across completed sources
    citations: list[Citation]
    failed: list[Source]                     # convenience view of selected where status=failed|skipped
    error: JobError | None                   # set only when status == "failed"
    started_at: datetime
    finished_at: datetime
    stats: {"sources_ok": n, "sources_failed": n, "elapsed_s": x}
```

Status rules: `completed` = all selected processed OK. `partial` = at least one ok, at least one not (including cancelled mid-way with ≥1 ok → `interrupted`). `failed` = discovery failed, browser unlaunchable, or zero sources succeeded. `interrupted` = cancelled.

### 7.5 Events (names for Arnav to confirm; **no WS protocol is defined here**)

All carry `request_id`, `timestamp`, `seq` (monotonic int).

| Engine event | Payload highlights | Suggested mapping to existing `BackendEvent` (Arnav's call) |
|---|---|---|
| `discovery_started` | `queries[]` | `agent.status{scout_swarm, running, detail}` |
| `source_discovered` | `source_id,url,title,domain` | accumulate; do **not** emit raw (see R9) |
| `discovery_completed` | `n_candidates` | `agent.status{scout_swarm, running, "Found N sources"}` |
| `source_selected` | `source_id, order` | accumulate → single `source.discovered` with the final list |
| `browser_opened` | `headless` | `agent.status{detail:"Browser ready"}` |
| `source_started` | `source_id,index,total` | `source.processing` |
| `source_inspected` | `source_id, http_status, content_type` | `agent.status.detail` only |
| `extraction_completed` | `source_id, word_count, n_passages` | `agent.status.detail` only |
| `evidence_saved` | `source_id, n_passages` | `agent.status.detail` only |
| `source_completed` | `source_id, status, snippet` | `source.completed` |
| `source_failed` | `source_id, error{code,message}` | `source.completed{status:"failed"}` |
| `research_completed` | `status, stats` | Arnav proceeds to Synthesis; **not** `research.completed` (that is the final answer event) |
| `research_interrupted` | `reason` | `research.stopped` |

Important [V]: the frontend's `research.completed` carries `finalAnswer`, so only Arnav's orchestrator can emit it after Synthesis. The engine's `research_completed` means only "evidence ready".

Gaps against the frontend today (Q5): there is no frontend event for `evidence_saved` / `extraction_completed`; they appear only as `agent.status.detail` text. Fine for v1.

---

## 8. Failure handling

| Failure | Level | Behavior |
|---|---|---|
| Search provider unavailable / no key / 401 | **Job-fatal** | `status=failed`, `DISCOVERY_UNAVAILABLE`. No fallback URLs. |
| Rate limited (429) | Job-fatal after 1 bounded retry honoring `Retry-After` (cap 5 s) | `DISCOVERY_RATE_LIMITED` |
| Empty results | **Job-fatal** | `DISCOVERY_EMPTY`. Optionally retry once with a broadened query. |
| Invalid URL | Candidate dropped at validation | Logged in `discovered` metadata as rejected with reason. Not selected. |
| Duplicate URL | Dropped at dedupe | Kept as an alias on the surviving source. |
| Private/loopback/`file:`/`javascript:` URL | Dropped (SSRF guard) | Never navigated. Re-checked **after redirects**. |
| Website unavailable (DNS, 5xx, refused) | Source-level | `failed NAV_FAILED`, continue |
| Navigation timeout | Source-level | `failed NAV_TIMEOUT`; one retry only if the error was transient and budget remains |
| Browser/page crash | Source-level once | Close, recreate context, mark source `BROWSER_CRASH`, continue. **Second crash in the same job → job-fatal.** |
| Browser cannot launch | **Job-fatal** | `BROWSER_UNAVAILABLE` (e.g. Chromium not installed → message says how to fix) |
| Extraction empty | Source-level | `failed EXTRACTION_EMPTY` (or `skipped` if non-HTML) |
| JS-heavy / blank at DOMContentLoaded | Source-level | Bounded extra wait + min-text gate, then `EXTRACTION_EMPTY` |
| CAPTCHA / bot challenge | Source-level | **`skipped CAPTCHA`.** Never solve, bypass, or retry. |
| Login required / hard paywall | Source-level | **`skipped LOGIN_REQUIRED`.** No credentials, no workaround. |
| robots.txt disallows | Source-level | **`skipped ROBOTS_DENIED`** (if `respect_robots`) |
| Non-HTML (PDF, video, binary) | Source-level | `skipped NON_HTML` in v1 (PDF is a candidate for a later phase) |
| Highlight fails | **Not an error** | Passage keeps `highlight.status=failed|not_found|blocked`; source still `completed` |
| Cancellation | Interrupt | Close page, close browser, return `interrupted` with evidence collected so far |
| Job timeout exceeded | Interrupt-like | Stop starting new sources; return `partial`/`interrupted` with what we have |
| `on_event` raises | Ignored | Logged. Research continues. |
| All sources failed | **Job-level fail** | `status=failed`, per-source errors preserved |

Principle [V from brief]: **a browser failure never yields a "successful" result.** A source is `completed` only if it has non-empty extracted text and at least one passage with valid offsets.

---

## 9. Performance and resources

Honest status: **no measurements have been taken.** The numbers below are *targets* and *hypotheses* to be measured in Phase 1, not facts.

| Topic | Design | Status |
|---|---|---|
| Concurrency | Exactly 1 page, 1 context, 1 browser per job | [P] decided |
| Instance reuse | One browser instance per job; sequential pages inside one context. Avoids repeated 1-3 s cold start per source. Not a pool. | [P] |
| Cross-job reuse | Launch per job (simple, leak-proof). Revisit only if measured startup is a problem. | [P] |
| Chromium memory | Single headed Chromium plus one renderer is commonly in the low hundreds of MB; **to be measured on target hardware** | [?] |
| Startup time | Typically ~1 s class; **to be measured** | [?] |
| Per-page time | Dominated by network + wait strategy; target ≤ 20 s timeout, typical goal ≤ 8 s | [A] |
| Whole job | ≤ 6 × (load + extract + 0.6 s pause) + discovery. Hard cap `job_timeout_s=180` | [P] |
| Resource blocking | Block images/media/fonts via `context.route` when headless; **keep them when headed** (visible experience, and some layouts need them) | [P] |
| Cleanup | `try/finally` closes page → context → browser; `async with` manager; on Windows also verify no orphan `chrome.exe` after cancel | [P] + test |
| Memory hygiene | Context ephemeral per job; discard HTML after extraction; cap stored text per source (default 60k chars) | [P] |

Phase 1 must include a benchmark script that records: cold start, per-source wall time, peak RSS of the browser process tree, and orphan-process count after normal/cancelled/crashed runs. Results go in this doc as **verified** facts, replacing the hypotheses above.

---

## 10. Proposed project structure

The repo has no `backend/` today [V]. Keep it minimal; do not pre-create empty packages.

```
backend/
  research/                       # ours; Arnav's code lives elsewhere in backend/
    __init__.py                   # exports: run_research, ResearchConfig, ResearchResult, ResearchEvent
    models.py                     # Source, Passage, Citation, ResearchResult, events, errors  (one file)
    config.py
    discovery.py                  # SearchProvider protocol, BraveProvider, url validate/dedupe/rank, Scout
    browser.py                    # BrowserSession (launch/close), navigate, inspect, highlight
    extraction.py                 # trafilatura wrapper, passage splitting, relevance, evidence/citation build
    engine.py                     # run_research(): orchestrates the lifecycle
  tests/research/
    test_url_validation.py
    test_dedupe_rank.py
    test_passages_offsets.py      # integrity invariant
    test_engine_lifecycle.py      # fake provider + local http server; asserts <=1 page, order, cleanup
    test_cancellation.py
    test_failures.py              # captcha page, login wall, timeout, 404, non-HTML, robots
docs/
  RESEARCH_AUDIT.md
  RESEARCH_ENGINE_CONTRACT.md
```

Rationale vs the brief's sample tree: 5 source files instead of ~15. Split a module only when it exceeds ~400 lines or has a second consumer. Tests use a **local static HTTP server fixture**, so no test hits the real internet, and a `FakeSearchProvider` replaces Brave.

Namespace conflict check (Q6): confirm with Arnav that `backend/research/` is unclaimed and where `backend/` roots (is it `backend/` at repo root, or `src-backend/`?). The repo root also contains an unrelated Python package `whackiest/` and a `pyproject.toml` named `whackiest`. [V] **Packaging decision needed**: do not add DICE deps to that `pyproject.toml` without agreement; use `backend/requirements.txt` or a new `backend/pyproject.toml`.

---

## 11. Dependencies and configuration

| Item | Value |
|---|---|
| Python | ≥ 3.10 (matches repo) |
| Runtime deps | `playwright`, `httpx`, `trafilatura`, `pydantic>=2` |
| Dev deps | `pytest`, `pytest-asyncio` |
| One-time setup | `playwright install chromium` |
| Env vars | `BRAVE_API_KEY` (required for discovery), `DICE_SEARCH_PROVIDER` (default `brave`), `DICE_BROWSER_HEADLESS` (default `false`), `DICE_PAGE_TIMEOUT_S` |
| Secrets | Never committed. `.env` is already gitignored; ship `.env.example` only. [V: `.gitignore`] |

---

## 12. Testing and evaluation plan (for Phase 1, listed now so scope is clear)

- **Unit:** URL validation, canonicalization, dedupe, rank, passage offsets, citation integrity.
- **Lifecycle:** local HTTP fixture site with pages: normal article, JS-rendered, slow, 404, redirect-to-private-IP, captcha stub, login stub, PDF. Assert one-page invariant and strict ordering via Playwright page events.
- **Cancellation:** cancel at each stage; assert browser process gone.
- **Failure:** each row of section 8.
- **Evaluation:** a small fixed set of queries judged on (a) share of cited quotes that appear verbatim in the live page, target 100%; (b) share of selected sources that return usable text; (c) wall time and peak memory.

---

## 13. Decisions requested from Anirudh

1. Approve **no multi-agent Scout**; single pipeline (section 3).
2. Approve **Brave API** as first provider and decide who holds the key, or choose the `ddgs` alternative knowingly (section 2).
3. Approve **headed ephemeral Chromium, headless in tests** (section 5.2) and confirm visible is required.
4. Approve the **extended signature** with `request_id`, `cancel`, `config`, `search_provider` (section 7.2).
5. Decide **`AgentId` browser** question and event-extension policy with Arnav (Q1, Q5).
6. Decide **`resume_research`** semantics (Q4).
7. Confirm **file layout and packaging** (section 10, Q6).
8. Confirm default timeouts (Q7) and robots policy (Q8).

## 14. Risks and unresolved (consolidated)

See `RESEARCH_AUDIT.md` sections 7 and 9. Highest priority: **R1/R2** (search provider), **R3** (Windows event loop inside Arnav's server), **R9** (frontend `source.discovered` append-only), **Q3** (is visible a hard requirement).

## 15. What is explicitly NOT in this document

No code, no provider implementation, no browser engine, no WebSocket schema changes, no frontend changes. Phase 1 does not begin until Anirudh approves.
