# DICE Research Engine — Phase 0 Audit

Status: **DRAFT for Anirudh's review. No implementation exists.**
Owner: Research Engine (Hemant). Backend orchestration owner: Arnav.

Legend: **[V]** verified from repo or a cited source · **[P]** proposed design · **[A]** assumption · **[?]** unresolved

---

## 0. What was inspected

| Item | Result |
|---|---|
| `src/types/dice.ts` | Read in full. Defines `BackendEvent`, `ClientCommand`, reducer. [V] |
| `src/services/researchClient.ts` | Read in full. WS client, whitelist of event types. [V] |
| `src/hooks/useOrbState.ts` | Read in full. [V] |
| `docs/`, `backend/` | **Do not exist.** No prior research spec was retained. [V] |
| `README.md`, `PROBLEM_STATEMENT.md` | Describe an unrelated "wHACKiest" tool in this repo. **Not DICE requirements; ignored.** [V] |
| Repo branch at audit time | `backend/setup` (not `feature/research-engine`). [V] |

**Frontend is the only requirements source.** Everything below that is not in `dice.ts` / `researchClient.ts` is marked [P], [A] or [?].

---

## 1. What exactly must the research engine do?

Per the brief (section 1) and consistent with the frontend contract [V]:

1. Take a query string.
2. Discover candidate sources from a real search provider.
3. Select up to 6.
4. For each, strictly sequentially: OPEN, INSPECT, EXTRACT, HIGHLIGHT, SAVE, CLOSE, NEXT.
5. Return structured evidence to Arnav's orchestrator.

It does **not** synthesize, validate, or talk to the frontend.

## 2. What information must it return?

The frontend renders only a subset. The rest is for Synthesis.

**Needed by the frontend today** (from `SourceItem`, `FindingItem`, `CitationItem`) [V]:

| Frontend field | Where it originates |
|---|---|
| `SourceItem.id, url, title, domain, snippet, order, status` | Discovery + processing |
| `CitationItem.id, title, url, domain, quote` | Evidence (quote = passage text) |
| `FindingItem.sourceIds` | Synthesis, but must reference **our** source IDs |

**Needed by Synthesis (not in the frontend)** [P]: canonical URL, extraction timestamp, headings, passage IDs, char offsets, per-source status and error. See contract doc section 4.

**Hard rule** [P]: `FindingItem.sourceIds` and `CitationItem.id` must be resolvable to a record the engine produced. The engine therefore owns ID stability (`src_001`…, `psg_001_03`…).

## 3. How should it report progress?

The engine exposes a Python callback. It does **not** emit WebSocket JSON. Arnav maps engine events to the existing `BackendEvent` types.

Frontend events the engine can feed [V]:

| `BackendEvent` | Engine contribution |
|---|---|
| `agent.status` (`scout_swarm`) | discovery started/done, per-step `detail` text |
| `source.discovered` | list of `{id,url,title,domain}` |
| `source.processing` | `{sourceId,url,title,index,total}` |
| `source.completed` | `{sourceId,status,snippet}` |

Constraints discovered in the reducer [V]:

- `source.discovered` **appends** and dedupes by `id`. It does not replace. Emit it **once** with the final selected list so `totalSources` is right. If discovery emitted candidates (more than 6) the sidebar would show unselected sources as `queued` forever. See Risk R9.
- `source.completed.status` allows only `completed | failed | skipped`. `snippet` is the only text carried. The richer evidence travels via Python return value, not via this event.
- `AgentId` is a closed union `scout_swarm | synthesis | gatekeeper`. **There is no `browser` agent.** Browser activity must be reported under `scout_swarm` unless the frontend type is extended (Anirudh decision, Q1).
- `research.stopped` makes the UI state `interrupted`; `resume_research` exists as a client command. **Resume semantics are undefined** (Q4).

Finer-grained engine events (browser opened, evidence saved, ...) have **no frontend event** and will surface only as `agent.status.detail` strings unless the contract is extended.

## 4. Browser lifecycle requirements

From the brief [V as requirements]:

- One active research page; no parallelism; max 6 sources.
- Isolated from the user's browser; never touch their tabs.
- Close page N before opening N+1.
- Cancellable; configurable timeouts; clean up on success *and* failure.
- Visible sequential experience.

Details in the contract doc, section 5.

## 5. Failure handling

A single source failing must not fail the job. Classification table is in contract doc section 8. Summary [P]:

- **Job-fatal:** discovery provider unavailable or zero usable results; browser cannot launch.
- **Source-level:** timeout, navigation error, extraction empty, CAPTCHA, login wall, robots denial, non-HTML. Emit `source.completed(status=failed|skipped)` and continue.
- **Job-level partial:** if 0 sources succeed, the job fails. If at least 1 succeeds, the job returns `status="partial"` and Arnav decides whether to synthesize.

No fabricated fallback URLs, ever.

## 6. Citation representation

Citation = `{source_id, passage_id, title, url, canonical_url, domain, quote, heading_path, retrieved_at}`.
The frontend `CitationItem` is a lossy projection of this (`id,title,url,domain,quote`). The engine supplies the full record. Arnav or Synthesis performs the projection. [P]

## 7. Main technical risks

| # | Risk | Severity | Notes |
|---|---|---|---|
| R1 | No free, reliable search API | **High** | See contract doc section 2. Brave dropped its free tier. [V] |
| R2 | Unofficial DDG scraping rate-limits (429) | High | Documented by library authors. [V] |
| R3 | Playwright on Windows needs an asyncio proactor loop; uvicorn `--reload` forces selector loop | **High** | Known Windows issue. [?] **Verify on target box before Phase 1.** |
| R4 | Visible window vs isolated context confusion | Med | See contract doc section 5.2. |
| R5 | Cookie banners / consent walls pollute extraction | Med | Heuristic dismissal + text filter. |
| R6 | JS-rendered pages empty at `domcontentloaded` | Med | Wait strategy + minimum-text gate. |
| R7 | Legal/ToS: scraping search engines directly | Med | Prefer an API provider. |
| R8 | Chromium bundle ~150 to 200 MB download, first-run install | Low | Installer concern for Tauri packaging. [?] size unverified |
| R9 | Frontend `source.discovered` appends only | Med | Emit selected list once. |
| R10 | `AgentId` union has no browser agent | Low | Q1. |
| R11 | Frontend hardcodes `ws://127.0.0.1:8000/ws/research` | Info | Arnav's server must bind that path. [V] |

## 8. Which dependencies are actually necessary

| Dependency | Needed? | Why |
|---|---|---|
| `playwright` (+ `playwright install chromium`) | **Yes** | Required by brief |
| `httpx` | **Yes** | Search API calls, `robots.txt`, HEAD checks |
| `trafilatura` | **Recommended** | Main-content extraction; avoids hand-rolled readability |
| `selectolax` or `beautifulsoup4` | Optional | Only if trafilatura output is insufficient |
| `pydantic` v2 | Likely already in Arnav's FastAPI stack | Models. Align versions with Arnav. [?] |
| `pytest`, `pytest-asyncio` | Dev | Tests |
| `anyio` | Provided transitively | Cancellation |
| Search SDK | **No** | Raw `httpx` is enough for Brave/Tavily/SearXNG |

Not needed: LangChain, any agent framework, browser pools, Selenium, Redis.

## 9. Unresolved questions (for Anirudh)

| ID | Question |
|---|---|
| Q1 | Extend `AgentId` with `browser`, or report under `scout_swarm`? |
| Q2 | Which search provider and who pays for / holds the key? |
| Q3 | Is "visible browser" a **requirement** or a demo preference? Headed Chromium is the only way to see sequential navigation. |
| Q4 | What does `resume_research` mean: restart, or continue from source N? Engine can support either if it knows. |
| Q5 | Does Arnav need engine events beyond the 4 mapped ones? If yes, the shared `BackendEvent` must be extended by Arnav and Anirudh, not by us. |
| Q6 | Where is the engine's code allowed to live (`backend/research/` vs a sibling package) without touching Arnav's tree? |
| Q7 | Per-page timeout and total job budget defaults. Proposed 20 s and 150 s. |
| Q8 | Should robots.txt block opening a page a human could open in a normal browser? Proposed: yes for the engine's automated fetch, report as `skipped`. |
| Q9 | Is the highlight step required in the **user-visible** window, or is saved evidence sufficient? |

## 10. Collaboration boundary

- The engine will **not** create FastAPI, WebSocket, job manager, Ollama, Synthesis or Gatekeeper code.
- The engine will **not** edit `src/**`.
- Any event/shape change is raised with Anirudh and Arnav before code.
- Work happens on `feature/research-engine` in a separate worktree. The audit was performed on a checkout of `backend/setup`; **no commits made.**
