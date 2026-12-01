# DICE Backend Architecture & Integration Contract (Phase 0)

**Version:** 0.2.0 (Phase 0 Clarified — Ready for Phase 1 Approval)  
**Backend Branch:** `feature/backend-orchestration`  
**Research Engine Branch:** `feature/research-engine` (Hemant)  
**Frontend Reference:** `feat/frontend-mvp` (`src/types/dice.ts`, `src/services/researchClient.ts`)

---

## 1. Scope, Ownership & Compatibility Rule

### 1.1 Ownership Matrix
| Component | Owner | Branch |
| --- | --- | --- |
| FastAPI app, startup, config, `GET /health`, `WS /ws/research` | Backend Lead | `feature/backend-orchestration` |
| Job lifecycle, single-job lock, cancellation, reconnect catch-up | Backend Lead | `feature/backend-orchestration` |
| Agent orchestration (`scout_swarm` → `synthesis` → `gatekeeper`) | Backend Lead | `feature/backend-orchestration` |
| Ollama provider, Synthesis Agent, Gatekeeper Agent | Backend Lead | `feature/backend-orchestration` |
| Research Engine Adapter (`backend/app/adapters/research_engine.py`) | Backend Lead | `feature/backend-orchestration` |
| Backend integration tests (`backend/app/tests/`) | Backend Lead | `feature/backend-orchestration` |
| Source discovery, Scout Swarm, visible sequential Playwright browser, extraction, citation metadata | Hemant | `feature/research-engine` |
| Tauri v2 shell, React UI, `ResearchClient`, cross-window IPC | Frontend Owner | `feat/frontend-mvp` |

### 1.2 Wire Protocol Compatibility Rule
**`src/types/dice.ts` and `src/services/researchClient.ts` are the source of truth for the WebSocket wire protocol.**  
The backend MUST emit only frontend-compatible `BackendEvent` payloads (lowercase `dot.notation` event `type` and `camelCase` payload keys). Unknown event types are silently dropped by `parseBackendEvent()`.

---

## 2. HTTP & WebSocket Protocol

### 2.1 Endpoints
- **WebSocket:** `ws://127.0.0.1:8000/ws/research`
- **Health Check:** `GET http://127.0.0.1:8000/health`

#### `GET /health` Response Schema
Returns HTTP `200` when healthy, HTTP `503` when degraded (e.g., Ollama unreachable or configured model missing):
```json
{
  "status": "healthy",
  "service": "dice-backend",
  "ollama": {
    "reachable": true,
    "baseUrl": "http://127.0.0.1:11434",
    "model": "qwen2.5:7b-instruct",
    "modelAvailable": true
  },
  "activeJobId": null,
  "timestamp": "2026-12-01T12:00:00Z"
}
```

### 2.2 Proposed Name Reconciliation (Prompt vs. Frontend Wire Contract)

| Conceptual Name | Actual Frontend Wire `type` | Direction | Notes |
| --- | --- | --- | --- |
| `SUBMIT_RESEARCH` | `submit_research` | Client → Server | Exact match to `ClientCommand` |
| `STOP_RESEARCH` | `stop_research` | Client → Server | Exact match to `ClientCommand` |
| `RESUME_RESEARCH` | `resume_research` | Client → Server | **Deferred in V1**; backend returns structured `error` (`UNSUPPORTED_OPERATION`) without clobbering active jobs |
| `PING` / `PONG` | RFC 6455 WS Ping/Pong frames (plus optional JSON `ping` / `pong` for CLI/test clients) | Bidirectional | `parseBackendEvent` drops JSON `pong`; WS protocol frames work natively |
| `CONNECTION_STATUS` | Native WebSocket `onopen`/`onclose` | Transport | `ResearchClient` derives `ConnectionStatus` from socket lifecycle |
| `JOB_ACCEPTED` / `JOB_STARTED` | `research.submitted` + `agent.status` | Server → Client | `research.submitted` → `request_submitted`; `agent.status(running)` → `research_running` |
| `SOURCE_DISCOVERED` | `source.discovered` | Server → Client | Batch of discovered sources (`<= 6`) |
| `SOURCE_PROCESSING` | `source.processing` | Server → Client | 1-based `index` and `total` |
| `SOURCE_COMPLETED` / `SOURCE_FAILED` | `source.completed` | Server → Client | Distinguished via `payload.status`: `'completed' \| 'failed' \| 'skipped'` |
| `AGENT_STATUS` | `agent.status` | Server → Client | `agentId`: `'scout_swarm' \| 'synthesis' \| 'gatekeeper'` |
| `SYNTHESIS_STARTED` / `RESEARCH_PROGRESS` | `agent.status` + `synthesis.progress` | Server → Client | `progress` clamped `0..100` |
| `SYNTHESIS_COMPLETED` | `synthesis.progress` (100) + `agent.status(completed)` | Server → Client | Marks `synthesis` agent `completed` |
| `GATEKEEPER_STARTED` / `GATEKEEPER_COMPLETED` | `agent.status` + `gatekeeper.validation` | Server → Client | `status`: `'pending' \| 'running' \| 'passed' \| 'flagged' \| 'failed'` (`flagged` → `research.completed`; `failed` → `research.failed`) |
| `RESEARCH_COMPLETED` | `research.completed` | Server → Client | Final answer, findings, citations (also emitted when Gatekeeper status is `flagged`) |
| `RESEARCH_FAILED` | `research.failed` | Server → Client | Only emitted when the active job fails (including Gatekeeper `failed`) |
| `RESEARCH_INTERRUPTED` | `research.stopped` | Server → Client | Sets frontend state to `interrupted` |
| `ERROR` | `error` (for unsupported/invalid commands) or `research.failed` (only if the active job itself failed) | Server → Client | `type: "error"` is dropped by `parseBackendEvent()` and avoids clobbering an active job in `reduceBackendEvent` |

### 2.3 Message Envelope & Timestamps
- Every message is UTF-8 JSON: `{ "type": "<string>", "payload": { ... } }`.
- Every server `payload` MUST include `requestId` (string) and `timestamp` (ISO-8601 UTC string ending in `Z`).

### 2.4 Client Commands (JSON Examples)
```json
{
  "type": "submit_research",
  "payload": {
    "requestId": "550e8400-e29b-41d4-a716-446655440000",
    "query": "How does Tauri v2 handle multi-window IPC?",
    "mode": "text"
  }
}
```
```json
{
  "type": "stop_research",
  "payload": {
    "requestId": "550e8400-e29b-41d4-a716-446655440000"
  }
}
```
```json
{
  "type": "resume_research",
  "payload": {
    "requestId": "550e8400-e29b-41d4-a716-446655440000"
  }
}
```
Optional non-UI test/keepalive command:
```json
{ "type": "ping", "payload": { "timestamp": "2026-12-01T12:00:00Z" } }
```

### 2.5 Server Events (JSON Examples)
1. **`research.submitted`**
```json
{
  "type": "research.submitted",
  "payload": {
    "requestId": "550e8400-e29b-41d4-a716-446655440000",
    "query": "How does Tauri v2 handle multi-window IPC?",
    "timestamp": "2026-12-01T12:00:00Z"
  }
}
```
2. **`agent.status`** (`agentId`: `"scout_swarm" | "synthesis" | "gatekeeper"`, `status`: `"idle" | "running" | "waiting" | "completed" | "error" | "stopped"`)
```json
{
  "type": "agent.status",
  "payload": {
    "requestId": "550e8400-e29b-41d4-a716-446655440000",
    "agentId": "scout_swarm",
    "label": "Scout Swarm",
    "status": "running",
    "detail": "Discovering sources",
    "timestamp": "2026-12-01T12:00:01Z"
  }
}
```
3. **`source.discovered`**
```json
{
  "type": "source.discovered",
  "payload": {
    "requestId": "550e8400-e29b-41d4-a716-446655440000",
    "sources": [
      { "id": "src-1", "url": "https://v2.tauri.app", "title": "Tauri v2 Docs", "domain": "v2.tauri.app" }
    ],
    "timestamp": "2026-12-01T12:00:02Z"
  }
}
```
4. **`source.processing`**
```json
{
  "type": "source.processing",
  "payload": {
    "requestId": "550e8400-e29b-41d4-a716-446655440000",
    "sourceId": "src-1",
    "url": "https://v2.tauri.app",
    "title": "Tauri v2 Docs",
    "index": 1,
    "total": 4,
    "timestamp": "2026-12-01T12:00:03Z"
  }
}
```
5. **`source.completed`** (`status`: `"completed" | "failed" | "skipped"`)
```json
{
  "type": "source.completed",
  "payload": {
    "requestId": "550e8400-e29b-41d4-a716-446655440000",
    "sourceId": "src-1",
    "status": "completed",
    "snippet": "Tauri v2 uses AppHandle::emit to broadcast events across windows.",
    "timestamp": "2026-12-01T12:00:05Z"
  }
}
```
6. **`synthesis.progress`**
```json
{
  "type": "synthesis.progress",
  "payload": {
    "requestId": "550e8400-e29b-41d4-a716-446655440000",
    "progress": 60,
    "step": "Consolidating findings",
    "findings": [
      {
        "id": "find-1",
        "title": "Cross-window Event Emission",
        "summary": "Tauri v2 broadcasts events to labeled windows via AppHandle::emit.",
        "confidence": 0.92,
        "sourceIds": ["src-1"]
      }
    ],
    "timestamp": "2026-12-01T12:00:08Z"
  }
}
```
7. **`gatekeeper.validation`** (`status`: `"pending" | "running" | "passed" | "flagged" | "failed"`)
```json
{
  "type": "gatekeeper.validation",
  "payload": {
    "requestId": "550e8400-e29b-41d4-a716-446655440000",
    "status": "passed",
    "notes": "All 1 findings and 1 citations verified against extracted evidence.",
    "timestamp": "2026-12-01T12:00:10Z"
  }
}
```
8. **`research.completed`**
```json
{
  "type": "research.completed",
  "payload": {
    "requestId": "550e8400-e29b-41d4-a716-446655440000",
    "finalAnswer": "Tauri v2 handles multi-window IPC using AppHandle::emit and window-scoped listen handlers.",
    "findings": [
      {
        "id": "find-1",
        "title": "Cross-window Event Emission",
        "summary": "Tauri v2 broadcasts events to labeled windows via AppHandle::emit.",
        "confidence": 0.92,
        "sourceIds": ["src-1"]
      }
    ],
    "citations": [
      {
        "id": "cit-1",
        "title": "Tauri v2 Docs",
        "url": "https://v2.tauri.app",
        "domain": "v2.tauri.app",
        "quote": "AppHandle::emit sends events to all listening windows."
      }
    ],
    "timestamp": "2026-12-01T12:00:11Z"
  }
}
```
9. **`research.failed`**
```json
{
  "type": "research.failed",
  "payload": {
    "requestId": "550e8400-e29b-41d4-a716-446655440000",
    "error": "Local Ollama service unreachable at http://127.0.0.1:11434",
    "timestamp": "2026-12-01T12:00:11Z"
  }
}
```
10. **`research.stopped`**
```json
{
  "type": "research.stopped",
  "payload": {
    "requestId": "550e8400-e29b-41d4-a716-446655440000",
    "reason": "Stopped by user",
    "timestamp": "2026-12-01T12:00:06Z"
  }
}
```
11. **`error` (V1 Unsupported Operation — e.g. `resume_research` deferred in V1)**

Checkpoint-based `resume_research` is **explicitly deferred in V1**. When a client sends `resume_research`, the backend does not attempt to resume or alter any active job; instead, it returns a structured unsupported-operation `error` response to the requesting socket:
```json
{
  "type": "error",
  "payload": {
    "code": "UNSUPPORTED_OPERATION",
    "command": "resume_research",
    "requestId": "550e8400-e29b-41d4-a716-446655440000",
    "message": "Checkpoint-based resume_research is deferred in V1; please submit a new research query.",
    "timestamp": "2026-12-01T12:00:09Z"
  }
}
```
> **Non-clobbering guarantee:** Because `parseBackendEvent()` in `src/services/researchClient.ts` ignores unknown event types (including `"error"`) rather than routing them to `reduceBackendEvent`, and because the backend does **not** emit `research.failed` for a rejected `resume_research` command, an in-flight research job in the frontend is never clobbered or transitioned to `failed`. (`research.resumed` is likewise deferred until post-V1 checkpointing is introduced.)

### 2.6 `requestId` Filtering & Event Ownership
1. **Client-Generated `requestId`:** The frontend generates a unique `requestId` per query via `crypto.randomUUID()` when dispatching `submit_research`.
2. **Backend Event Ownership:** The backend (`JobManager` + `Orchestrator`) owns all server event emission and MUST scope every server event (`research.submitted`, `agent.status`, `source.*`, `synthesis.progress`, `gatekeeper.validation`, `research.completed`, `research.failed`, `research.stopped`) to the single active `requestId`.
3. **Frontend `requestId` Guard:** In `src/types/dice.ts`, `reduceBackendEvent` MUST filter all non-`research.submitted` events by `event.payload.requestId === state.research.requestId` (ignoring stale or mismatched events so an unrelated or late event cannot mutate the active job's state).
4. **Non-Clobbering Rejection:** The backend enforces single-active-job locking:
   - A concurrent `submit_research` with a different `requestId` while a job is active is rejected in structured logs without emitting `research.failed`.
   - Invalid/malformed commands or deferred V1 commands (`resume_research`) never emit `research.failed` against an active job.

### 2.7 Frontend Connection Lifecycle & Sidebar Dispatch
The Tauri v2 frontend uses a two-window architecture (`Orb` and `Sidebar`):
1. **`Orb` (`role: 'orb'`) Owns the WebSocket:** `Orb` owns the single `ResearchClient` connection to `ws://127.0.0.1:8000/ws/research` and MUST call `connectBackend()` on mount (`Orb.tsx` / `useOrbState.ts`).
2. **`Sidebar` (`role: 'sidebar'`) Command Relay:** `Sidebar` does not open a second WebSocket (`clientRef.current === null`). Instead, `Sidebar` dispatches `submit_research` and `stop_research` commands to `Orb` via a Tauri IPC command-relay event (`dice://research-command`).
3. **Forwarding & State Broadcast:** `Orb` listens for `dice://research-command`, forwards the command over the active `ResearchClient` WebSocket to the backend, and broadcasts the updated `DiceAppState` back to `Sidebar` via `dice://state-sync`.
4. **Pending Frontend Tasks:** See [`docs/FRONTEND_INTEGRATION_BLOCKERS.md`](FRONTEND_INTEGRATION_BLOCKERS.md) for the exact file locations, line numbers, and acceptance criteria for the three frontend integration fixes required to complete this lifecycle.

---

## 3. Job Lifecycle

### 3.1 State Diagram
```mermaid
stateDiagram-v2
    [*] --> idle
    idle --> queued : submit_research
    queued --> research_running : orchestrator starts
    research_running --> source_processing : source.processing
    source_processing --> synthesis_running : engine returns evidence
    synthesis_running --> validation_running : synthesis completes
    validation_running --> completed : gatekeeper passed/flagged
    validation_running --> failed : gatekeeper failed
    queued --> interrupted : stop_research
    research_running --> interrupted : stop_research
    source_processing --> interrupted : stop_research
    synthesis_running --> interrupted : stop_research
    validation_running --> interrupted : stop_research
    research_running --> failed : engine/provider error
    source_processing --> failed : 0 sources succeeded
    synthesis_running --> failed : Ollama error/timeout
    completed --> [*]
    failed --> [*]
    interrupted --> [*]
```

### 3.2 Job Invariants
1. **Single Active Job:** Only one job may be in a non-terminal state (`queued`, `research_running`, `source_processing`, `synthesis_running`, `validation_running`) at a time. A concurrent `submit_research` with a different `requestId` is rejected in logs without emitting `research.failed` (to avoid clobbering the active job in `reduceBackendEvent`).
2. **Maximum 6 Sources:** `MAX_SOURCES = 6` is enforced in `Orchestrator` and passed to `run_research(..., max_sources=6)`.
3. **Duplicate Dispatch Prevention:** `JobManager` tracks active and bounded recent terminal `requestId`s (in-memory LRU/TTL). Re-submitting an active or completed `requestId` is idempotent and never starts a duplicate job.
4. **Disconnect Safety:** WebSocket disconnection MUST NOT cancel an active job. Jobs run as background `asyncio.Task`s owned by `JobManager`.
5. **Reconnect Catch-Up:** When a client connects to `/ws/research` while a job is active, the backend replays minimal catch-up events (`research.submitted`, latest `agent.status`, `source.discovered`, completed `source.completed` items, and current stage) to that socket.
6. **Cooperative Cancellation:** `stop_research(requestId)` sets the job's `asyncio.Event` (`cancel_event`), cancels in-flight Ollama HTTP requests, marks active agents `stopped`, and emits `research.stopped`.
7. **Invalid Commands:** Malformed JSON or invalid payloads are logged with structured context; if no job is active, `research.failed` may be returned when a valid `requestId` was supplied.

---

## 4. Agent Orchestration & Execution Order

### 4.1 Sequence Diagram
```mermaid
sequenceDiagram
    participant UI as Frontend (Orb/Sidebar)
    participant WS as FastAPI WS + JobManager
    participant Eng as Research Engine (Hemant)
    participant Syn as Synthesis Agent (Ollama)
    participant GK as Gatekeeper Agent (Ollama)

    UI->>WS: submit_research(requestId, query)
    WS-->>UI: research.submitted
    WS-->>UI: agent.status(scout_swarm, running)
    WS->>Eng: run_research(query, max_sources=6, progress_callback, cancel_event)
    Eng-->>WS: sources_discovered (<=6)
    WS-->>UI: source.discovered
    loop Sequential per source
        Eng-->>WS: source_processing(index, total)
        WS-->>UI: source.processing
        Eng-->>WS: source_completed / failed / skipped
        WS-->>UI: source.completed
    end
    Eng-->>WS: ResearchEngineResult
    WS-->>UI: agent.status(scout_swarm, completed)

    WS-->>UI: agent.status(synthesis, running)
    WS->>Syn: synthesize(query, result, cancel_event)
    Syn-->>WS: synthesis.progress(0..100)
    WS-->>UI: synthesis.progress
    Syn-->>WS: SynthesisResult
    WS-->>UI: agent.status(synthesis, completed)

    WS-->>UI: agent.status(gatekeeper, running)
    WS-->>UI: gatekeeper.validation(running)
    WS->>GK: validate(query, result, synthesis, cancel_event)
    GK-->>WS: GatekeeperResult(passed/flagged/failed)
    WS-->>UI: gatekeeper.validation(status, notes)
    WS-->>UI: agent.status(gatekeeper, completed)
    WS-->>UI: research.completed (or research.failed)
```

### 4.2 Truthfulness Rule
The orchestrator MUST NOT emit `agent.status(..., "running")` or `agent.status(..., "completed")` until the corresponding stage actually begins or finishes.

---

## 5. Research Engine Interface (Shared Contract with Hemant)

Hemant's package exposes the following async entrypoint, consumed exclusively through `backend/app/adapters/research_engine.py`:

```python
async def run_research(
    query: str,
    *,
    request_id: str | None = None,
    max_sources: int = 6,
    progress_callback: Callable[[ResearchProgressEvent], Awaitable[None] | None] | None = None,
    cancel_event: asyncio.Event | None = None,
) -> ResearchEngineResult:
    ...
```

> Note: Positional/keyword compatibility with `run_research(query, max_sources=6, progress_callback=None)` is preserved; `request_id` and `cancel_event` are optional keyword arguments.

### 5.1 Progress Event Schema (`ResearchProgressEvent`)
Emitted via `progress_callback` during execution:
- `event_type`: `"discovery_started" | "sources_discovered" | "source_processing" | "source_completed" | "source_failed" | "source_skipped" | "discovery_completed"`
- `sources`: `list[DiscoveredSource]` (populated on `sources_discovered`, capped at `max_sources`)
- `source_id`, `url`, `title`, `domain`: populated on `source_processing` / `source_completed` / `source_failed` / `source_skipped`
- `index` (1-based `int`), `total` (`int`)
- `snippet` (`str | None`), `error` (`str | None`)
- `timestamp` (UTC ISO-8601 `str`)

### 5.2 Output Schema (`ResearchEngineResult`)
```python
class DiscoveredSource(BaseModel):
    id: str
    url: str
    title: str
    domain: str | None = None

class ProcessedSource(BaseModel):
    id: str
    url: str
    title: str
    domain: str | None = None
    status: Literal["completed", "failed", "skipped"]
    extracted_text: str = ""
    snippet: str | None = None
    error: str | None = None

class EvidenceItem(BaseModel):
    id: str
    source_id: str
    excerpt: str
    relevance_note: str | None = None

class CitationMetadata(BaseModel):
    id: str
    source_id: str
    title: str
    url: str
    domain: str | None = None
    quote: str | None = None

class ProcessingError(BaseModel):
    source_id: str | None = None
    stage: str
    message: str

class ResearchEngineResult(BaseModel):
    query: str
    sources_discovered: list[DiscoveredSource]
    sources_processed: list[ProcessedSource]
    extracted_findings: list[str]
    evidence_references: list[EvidenceItem]
    citation_metadata: list[CitationMetadata]
    processing_errors: list[ProcessingError]
    completion_status: Literal["completed", "partial", "cancelled", "failed"]
```

---

## 6. Ollama Integration Specification

- **Transport:** Local HTTP via `httpx.AsyncClient` against `OLLAMA_BASE_URL` (`POST /api/chat` with `stream: false`, `format: "json"`, and `GET /api/tags` for `/health`).
- **Environment Variables (`backend/.env.example`):**
  ```env
  DICE_HOST=127.0.0.1
  DICE_PORT=8000
  DICE_MAX_SOURCES=6
  DICE_LOG_LEVEL=INFO

  OLLAMA_BASE_URL=http://127.0.0.1:11434
  OLLAMA_MODEL=qwen2.5:7b-instruct
  OLLAMA_SYNTHESIS_MODEL=
  OLLAMA_GATEKEEPER_MODEL=
  OLLAMA_TIMEOUT_SECONDS=90
  OLLAMA_HEALTH_TIMEOUT_SECONDS=3
  OLLAMA_TEMPERATURE=0.2
  OLLAMA_MAX_RETRIES=1
  ```
- **Rules:**
  - Zero hardcoded model names in Python code.
  - `GET /health` verifies Ollama reachability and model availability.
  - Timeouts, connection errors, or malformed JSON responses raise typed provider errors and transition the job to `research.failed`. **Never** fabricate synthesis or validation results.
  - AWS Bedrock is out of scope.

---

## 7. Synthesis Agent Specification

- **Inputs:** `query: str` and `ResearchEngineResult`.
- **Precondition:** At least 1 source in `sources_processed` has `status == "completed"` and non-empty `extracted_text` / `evidence_references`. If 0 sources succeeded, fail immediately without calling Ollama.
- **Output (`SynthesisResult`):**
  - `final_answer: str`
  - `findings: list[FindingItem]` (`id`, `title`, `summary`, `confidence`, `source_ids`)
  - `citations: list[CitationItem]` (`id`, `title`, `url`, `domain`, `quote`)
  - `contradictions: list[str]` (explicitly notes conflicting claims across sources)
- **Guardrails:** Every `source_id` MUST exist in `sources_processed`; every citation URL MUST exist in `sources_discovered`.

---

## 8. Gatekeeper Agent Specification

- **Inputs:** `query: str`, `ResearchEngineResult`, `SynthesisResult`.
- **Two-Stage Validation:**
  1. **Deterministic Checks:** Verify all `finding.source_ids` map to succeeded `ProcessedSource`s, all `citation.url`s match `sources_discovered`, and `final_answer` is non-empty.
  2. **Ollama Audit:** Evaluate evidence support, flag unsupported conclusions, verify contradiction handling, and check source attribution.
- **Output (`GatekeeperResult`):**
  - `status: Literal["passed", "flagged", "failed"]`
  - `confidence: float` (`0.0..1.0`)
  - `issues: list[ValidationIssue]` (`severity`, `message`, `affected_id`)
  - `notes: str`
- **Decision Policy:**
  - `passed`: emit `gatekeeper.validation(status="passed", notes=...)` → `research.completed`.
  - `flagged`: completes research — emit `gatekeeper.validation(status="flagged", notes=...)` → `research.completed` with validation warnings surfaced in `validationNotes`.
  - `failed`: produces a failure event — emit `gatekeeper.validation(status="failed", notes=...)` → `research.failed` with a clear `error` reason.

---

## 9. Proposed Backend Directory Structure & Dependencies

```text
backend/
  app/
    __init__.py
    main.py                  # FastAPI app, lifespan, CORS, router registration
    config.py                # Pydantic BaseSettings from .env
    api/
      health.py              # GET /health (Ollama + active job status)
      websocket.py           # WS /ws/research handler & command dispatch
    orchestration/
      coordinator.py         # End-to-end 3-agent pipeline
      job_manager.py         # Single active job lock, cancel_event, idempotency, replay
      lifecycle.py           # State transition validation helpers
    agents/
      synthesis/
        agent.py             # Synthesis prompt, Ollama call, schema enforcement
      gatekeeper/
        agent.py             # Deterministic + Ollama validation
    providers/
      ollama.py              # Async httpx Ollama client + health check
    adapters/
      research_engine.py     # Adapter wrapping Hemant's run_research + mock stub
    models/
      events.py              # ClientCommand & BackendEvent Pydantic models
      research.py            # ResearchEngineResult, SynthesisResult, GatekeeperResult
      jobs.py                # JobRecord & JobState models
    tests/                   # pytest + pytest-asyncio + respx integration tests
  requirements.txt
  .env.example
```

**Dependencies (`backend/requirements.txt`):** `fastapi>=0.115.0`, `uvicorn[standard]>=0.32.0`, `pydantic>=2.9.0`, `pydantic-settings>=2.6.0`, `httpx>=0.27.0`, `python-dotenv>=1.0.1` (plus `pytest>=8.3.0`, `pytest-asyncio>=0.24.0`, `respx>=0.22.0` for tests).

### 9.1 Python 3.12 Runtime & Dependency Compatibility
- **Target Runtime:** **Python 3.12** is the confirmed target runtime for `backend/.venv`.
- **Local Environment Note:** `py --list` on the current development machine reports `Python 3.14.3` (default) and `CPython 3.11.16 (64-bit)`. Python 3.12 is **not** installed locally yet and must be installed before creating `backend/.venv`.
- **Verified Compatibility Matrix:** Verified via read-only `pip install --dry-run --ignore-installed --python-version 3.12 --only-binary=:all:` against `win_amd64` (exited `0`; all binary wheels available):

| Package Spec | Resolved Version (3.12) | Wheel Tag | Status |
|---|---|---|---|
| `fastapi>=0.115.0` | `0.165.0` | `py3-none-any` | Compatible |
| `uvicorn[standard]>=0.32.0` | `0.55.0` (`httptools 0.9.0`, `pyyaml 6.0.4`, `watchfiles 1.3.0`, `websockets 17.4`) | `py3-none-any` / `cp312-cp312-win_amd64` / `cp310-abi3-win_amd64` | Compatible |
| `pydantic>=2.9.0` | `2.14.4` (`pydantic-core 2.50.5`) | `py3-none-any` / `cp312-cp312-win_amd64` | Compatible |
| `pydantic-settings>=2.6.0` | `2.16.3` | `py3-none-any` | Compatible |
| `httpx>=0.27.0` | `0.29.0` | `py3-none-any` | Compatible |
| `python-dotenv>=1.0.1` | `1.2.4` | `py3-none-any` | Compatible |
| `pytest>=8.3.0` | `9.2.0` | `py3-none-any` | Compatible |
| `pytest-asyncio>=0.24.0` | `1.5.0` | `py3-none-any` | Compatible |
| `respx>=0.22.0` | `0.23.1` | `py2.py3-none-any` | Compatible |

### 9.2 Research Engine Setup & Windows Launch Command
1. **Playwright Browser Binary:** After installing `backend/requirements.txt`, install Chromium for Playwright:
   ```powershell
   playwright install chromium
   ```
2. **Tavily API Key:** Set `TAVILY_API_KEY=` in `backend/.env` (see `backend/.env.example`) before running with `DICE_RESEARCH_ENGINE_MODE=real`.
3. **Verified Windows Launch Command:** Launch `uvicorn` without `--reload` so it uses the default Windows Proactor event loop required by Playwright subprocesses:
   ```powershell
   cd backend
   python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
   ```

---

## 10. Assumptions, Open Decisions & Approval Checklist

1. **[Resolved in Contract — Frontend Execution Pending]** **Frontend Integration Blockers:** Documented in Section 2.6, Section 2.7, and [`docs/FRONTEND_INTEGRATION_BLOCKERS.md`](FRONTEND_INTEGRATION_BLOCKERS.md):
   - Call `connectBackend()` on mount in `Orb.tsx` / `useOrbState.ts`.
   - Relay `submit_research` / `stop_research` from `Sidebar` (`role: 'sidebar'`) to `Orb` (`role: 'orb'`) via Tauri IPC (`dice://research-command` / `dice://state-sync`).
   - Add `event.payload.requestId === state.research.requestId` guard in `reduceBackendEvent` (`src/types/dice.ts`).
2. **[Resolved in Contract]** **Resume Policy (V1):** Checkpoint-based `resume_research` is deferred in V1. The backend returns a structured `error` (`UNSUPPORTED_OPERATION`) response without emitting `research.failed` or clobbering any active job (Section 2.5 item 11).
3. **[Resolved in Contract]** **Gatekeeper `flagged` vs `failed` Policy:** `flagged` completes research (`gatekeeper.validation(status="flagged", notes=...)` → `research.completed` with warnings in `validationNotes`), while `failed` triggers `research.failed` with a clear `error` reason (Section 8).
4. **[Resolved in Contract]** **Python Runtime:** Backend `.venv` targets **Python 3.12** (all `backend/requirements.txt` wheels verified compatible; Python 3.12 to be installed locally alongside existing `3.14.3` and `3.11.16`, Section 9.1).
5. **[Pending]** **Anirudh Final Phase 1 Go-Ahead:** Anirudh approves this clarified Phase 0 contract (`v0.2.0`) to authorize Phase 1 backend implementation.
6. **[Pending]** **Hemant Interface Sign-off:** Hemant confirms `run_research(query, *, request_id=None, max_sources=6, progress_callback=None, cancel_event=None) -> ResearchEngineResult` and `ResearchProgressEvent` schema (Section 5).
