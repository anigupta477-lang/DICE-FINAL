# DICE Backend Audit (Phase 0)

**Branch:** `feature/backend-orchestration` (branched from `feat/frontend-mvp` at `f28fa0c`)  
**Scope:** Repository inspection, frontend/Tauri contract analysis, backend responsibilities, dependencies, and integration risks.  
**Status:** Phase 0 — No backend implementation or frontend modifications performed.

---

## 1. Repository & Environment Snapshot

| Item | Observed State |
| --- | --- |
| `main` branch | `84332c3` (`chore: initialize DICE repository`) |
| `feat/frontend-mvp` branch | `f28fa0c` (2 commits ahead of `main`; contains Tauri v2 + React frontend MVP and `whackiest` tooling) |
| Active working branch | `feature/backend-orchestration` (clean checkout from `f28fa0c`) |
| Existing Python package | `whackiest/` (`pyproject.toml`, `tests/`, `hooks/` enforcing `<prefix>: <description>` commit messages) |
| Frontend stack | React `19.0.0`, TypeScript `5.7.2`, Vite `6.0.0`, Vitest `3.0.0`, Tauri v2 (`@tauri-apps/api` `^2.2.0`, `@tauri-apps/plugin-global-shortcut` `^2.2.0`) |
| Local runtime observed | Windows, Python `3.14.3`, `ollama.exe` installed at `C:\Users\kashy\AppData\Local\Programs\Ollama\ollama.exe` |
| Existing `.env.example` | Contains only `GEMINI_API_KEY=your-gemini-api-key-here` (used by `whackiest`, not the DICE backend) |

**Structural Implication:** Because `whackiest/` already occupies the repository root as a Python package, the DICE FastAPI backend should live in a dedicated `backend/` directory with its own `requirements.txt` and `.env.example` so it never collides with `whackiest`.

---

## 2. Existing Frontend Architecture

### 2.1 Tauri v2 Desktop Shell (`src-tauri/`)
Configured in `src-tauri/tauri.conf.json`, `src-tauri/src/lib.rs`, and `src-tauri/src/windows.rs`:
- **Two native transparent, frameless, always-on-top overlay windows** (`skipTaskbar: true`, `resizable: false`):
  1. `orb` (`112×112`, `visible: true` on launch, loads `index.html?window=orb`).
  2. `sidebar` (`396×600`, `visible: false` on launch, loads `index.html?window=sidebar`).
- **Tauri IPC commands** (`src-tauri/src/lib.rs`): `get_orb_position`, `save_orb_position`, `toggle_sidebar`, `open_sidebar_near_orb`, `hide_sidebar`, `is_sidebar_visible`, `broadcast_state`, `get_shortcut_status`, `update_voice_shortcut`.
- **Cross-window state sync** (`src/services/desktop.ts`, `src-tauri/src/windows.rs`):
  - `dice://sidebar-visibility`
  - `dice://voice-toggle` (triggered by global shortcut, default `Alt+Space`)
  - `dice://state-sync` (relayed via `broadcast_state`)

### 2.2 React State & UI (`src/`)
- **Entrypoint (`src/App.tsx`):** Routes `?window=sidebar` to `<Sidebar />`, otherwise `<Orb />`.
- **Pure State & Reducer (`src/types/dice.ts`):**
  - `createInitialDiceState()`, `reduceDiceState(state, action)`, `deriveOrbVisualState(state)`.
  - **6 Orb visual states (`OrbVisualState`):** `idle`, `listening`, `processing`, `working`, `completed`, `error`.
  - **9 Research lifecycle states (`ResearchState`):** `idle`, `request_submitted`, `research_running`, `source_processing`, `synthesis_running`, `validation_running`, `completed`, `failed`, `interrupted`.
  - **3 Agent identifiers (`AgentId`):** `scout_swarm` ("Scout Swarm"), `synthesis` ("Synthesis"), `gatekeeper` ("Gatekeeper").
  - **6 Agent statuses (`AgentStatus`):** `idle`, `running`, `waiting`, `completed`, `error`, `stopped`.
  - **5 Validation statuses (`ValidationStatus`):** `pending`, `running`, `passed`, `flagged`, `failed`.
  - **5 Source statuses (`SourceStatus`):** `queued`, `processing`, `completed`, `failed`, `skipped`.
- **Hooks:**
  - `src/hooks/useOrbState.ts`: Wraps `reduceDiceState`, synchronizes state across windows via `broadcastState`, and instantiates `ResearchClient` **only when `role === 'orb'`**.
  - `src/hooks/useSidebar.ts`: Manages sidebar visibility via Tauri IPC.
- **UI Components:**
  - `src/components/Orb/Orb.tsx`: 68px pearl-white orb with drag (>4px threshold) vs click-to-toggle-sidebar.
  - `src/components/Sidebar/Sidebar.tsx`: Compact card with connection badge (`Offline | Connecting | Connected | Reconnecting | Error`), `ResearchInput`, voice toggle + `Alt+Space` pill, active task status, `AgentActivity` (`scout_swarm`, `synthesis`, `gatekeeper`), `ResearchProgress` bar, scrollable Findings/Citations/Error area, and `Stop` / `Copy results` / `Export` footer.
- **Existing Frontend Tests:**
  - `src/types/dice.test.ts`: Verifies `deriveOrbVisualState` and the full reducer lifecycle across backend events.
  - `src/services/researchClient.test.ts`: Verifies `parseBackendEvent`, `ResearchClient` command serialization, and bounded reconnect backoff.

---

## 3. Existing WebSocket Expectations (Exact Wire Protocol)

Defined in `src/services/researchClient.ts` and `src/types/dice.ts`:

- **WebSocket URL:** `ws://127.0.0.1:8000/ws/research` (`DEFAULT_RESEARCH_WS_URL` in `src/services/researchClient.ts:3`).
- **Message Envelope:** `{ "type": "<event_type>", "payload": { ... } }` using **camelCase** payload keys.
- **Canonical Job Identifier:** `requestId` (generated by client via `crypto.randomUUID()` or `req-${Date.now()}`).

### 3.1 Client → Backend Commands (`ClientCommand`, lowercase `snake_case`)
| Command `type` | Payload Fields | Notes |
| --- | --- | --- |
| `submit_research` | `requestId: string`, `query: string`, `mode?: 'voice' \| 'text'` | Dispatched when user submits query |
| `stop_research` | `requestId: string` | Dispatched by `Stop` button in `Sidebar.tsx` |
| `resume_research` | `requestId: string` | Defined in `ClientCommand` and `ResearchClient.resumeResearch()`, no UI button yet |

### 3.2 Backend → Client Events (`BackendEvent`, lowercase `dot.notation`)
`parseBackendEvent()` in `src/services/researchClient.ts:23-63` strictly validates against `VALID_BACKEND_EVENT_TYPES`. **Any JSON message whose `type` is not in this 11-event set is silently dropped by the frontend:**

1. `research.submitted`: `{ requestId, query, timestamp }`
2. `agent.status`: `{ requestId, agentId, label, status, detail?, timestamp }`
3. `source.discovered`: `{ requestId, sources: [{ id, url, title, domain? }], timestamp }`
4. `source.processing`: `{ requestId, sourceId, url, title, index, total, timestamp }` (1-based `index`)
5. `source.completed`: `{ requestId, sourceId, status: 'completed' \| 'failed' \| 'skipped', snippet?, timestamp }`
6. `synthesis.progress`: `{ requestId, progress: 0..100, step, findings?: FindingItem[], timestamp }`
7. `gatekeeper.validation`: `{ requestId, status: ValidationStatus, notes?, timestamp }`
8. `research.completed`: `{ requestId, finalAnswer, findings: FindingItem[], citations: CitationItem[], timestamp }`
9. `research.failed`: `{ requestId, error, timestamp }`
10. `research.stopped`: `{ requestId, reason?, timestamp }`
11. `research.resumed`: `{ requestId, resumedState?, timestamp }`

### 3.3 Connection, Stop & Reconnection Behavior
- **Connection States (`ConnectionStatus`):** `disconnected`, `connecting`, `connected`, `reconnecting`, `error`.
- **Reconnection:** On unexpected close, `ResearchClient` retries with exponential backoff (`2s → 4s → 8s → 16s → 30s`, max 5 attempts), then settles to `disconnected`. It does **not** send a `sync` command on reconnect; the backend must proactively push state catch-up for any active job upon WebSocket connect.
- **Stop Behavior:** `Sidebar.tsx` enables `Stop` only when `research.state` is active (`request_submitted`, `research_running`, `source_processing`, `synthesis_running`, `validation_running`) and `connectionStatus === 'connected'`.

---

## 4. Required Backend Responsibilities & Ownership

| Owner | Branch | Responsibilities |
| --- | --- | --- |
| **Backend Lead (You)** | `feature/backend-orchestration` | FastAPI app & config, `ws://127.0.0.1:8000/ws/research`, `GET /health`, `JobManager` (single-job lock, cancellation, reconnect catch-up, duplicate prevention), `Orchestrator` (Scout Swarm → Synthesis → Gatekeeper), Ollama client, Synthesis Agent, Gatekeeper Agent, Research Engine Adapter, backend integration tests. |
| **Hemant** | `feature/research-engine` | Source discovery, Scout Swarm, visible sequential Playwright browser, webpage extraction, evidence collection, citation metadata, exposing `run_research(...)`. |
| **Frontend Owner** | `feat/frontend-mvp` | Tauri shell, React components, `useOrbState` / `ResearchClient` fixes (see Section 7). |

---

## 5. Missing Backend Functionality

The repository currently has **zero DICE backend code**:
- No `backend/` directory, `main.py`, or `config.py`.
- No FastAPI WebSocket server on `127.0.0.1:8000/ws/research` or `GET /health` endpoint.
- No job manager, single-active-job guard, cooperative cancellation, or reconnect state replay.
- No agent orchestration pipeline.
- No Ollama HTTP integration or health verification.
- No Synthesis Agent or Gatekeeper Agent.
- No Research Engine adapter (`adapters/research_engine.py`).
- No `backend/requirements.txt`, `backend/.env.example`, or backend integration tests.

---

## 6. Dependencies Required

Minimal local-first Python dependencies for `backend/requirements.txt`:

| Package | Purpose |
| --- | --- |
| `fastapi` | ASGI API + WebSocket server |
| `uvicorn[standard]` | Local ASGI server with WebSocket support |
| `pydantic` | Strict schema validation for commands, events, and agent outputs |
| `pydantic-settings` | Typed `.env` configuration |
| `httpx` | Async HTTP client for local Ollama (`POST /api/chat`, `GET /api/tags`) |
| `python-dotenv` | `.env` loading |
| `pytest`, `pytest-asyncio`, `respx` (dev/test) | Async orchestration tests and mocked Ollama HTTP tests |

**Explicitly Excluded:** Redis, SQL/NoSQL databases, vector databases, Celery/Dramatiq, LangChain/CrewAI, Kubernetes, microservices, AWS Bedrock.

---

## 7. Risks, Frontend Integration Blockers & Unresolved Questions

1. **Frontend Blocker 1 — `connectBackend()` is never called (`src/hooks/useOrbState.ts`, `src/components/Orb/Orb.tsx`):**  
   `useOrbState` returns `connectBackend`, but neither `Orb.tsx` nor `Sidebar.tsx` invokes it on mount. Without a frontend call to `connectBackend()`, the desktop app remains `disconnected` (`Offline`).
2. **Frontend Blocker 2 — `Sidebar` cannot send WebSocket commands (`src/hooks/useOrbState.ts:48-50`, `src/components/Sidebar/Sidebar.tsx:76`):**  
   `ResearchClient` is only instantiated when `role === 'orb'`. `Sidebar.tsx` calls `useOrbState({ role: 'sidebar' })`, so `clientRef.current` is `null` in the sidebar window. Clicking **Ask** or **Stop** in `Sidebar` returns `false` and never sends a WebSocket message unless the frontend owner relays commands from `sidebar` to `orb` via Tauri IPC (or shares a connection).
3. **Protocol Risk 3 — `reduceBackendEvent` does not filter by `requestId` (`src/types/dice.ts:383-607`):**  
   If the backend emits `research.failed` for a rejected duplicate/concurrent `submit_research` (with a *different* `requestId`), `reduceBackendEvent` will overwrite the currently active job's UI state to `failed`. Backend must **not** emit `research.failed` for rejected concurrent submissions while another job is active (unless frontend adds `requestId` filtering).
4. **Protocol Risk 4 — Strict Event Whitelist (`src/services/researchClient.ts:23-35`):**  
   `parseBackendEvent()` drops any event whose `type` is not in the 11 `BackendEvent` types (e.g., `error`, `pong`, `connection.status`). Protocol-level errors and heartbeats cannot rely on new JSON event types without a coordinated frontend update.
5. **Unresolved Question 5 — `resume_research` Semantics:**  
   `ClientCommand` includes `resume_research`, but `Sidebar.tsx` has no Resume button and true mid-flight resume requires checkpointing inside Hemant's Playwright engine. Confirm whether v1 should reject `resume_research` cleanly or support checkpointed resume.
6. **Environment Risk 6 — Python `3.14.3` Wheel Compatibility:**  
   Python `3.14.3` is installed locally. Before Phase 1, verify `pydantic-core` / `uvicorn` wheel availability on Python 3.14 or standardize backend `.venv` on Python `3.11–3.13`.
7. **Git Risk 7 — `main` Branch Divergence:**  
   `main` (`84332c3`) does not yet contain `feat/frontend-mvp` (`f28fa0c`). Confirm merge order with Anirudh before Phase 1 PRs.
