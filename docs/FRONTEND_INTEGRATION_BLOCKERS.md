# Frontend Integration Blockers

**Status:** Open (3 blockers)  
**Owner:** Frontend  
**Scope:** Integration between `Orb`, `Sidebar`, `useOrbState`, Tauri IPC, and the DICE Python backend WebSocket contract.

---

## Summary

| ID | Blocker | Primary Location | Severity | Owner |
|---|---|---|---|---|
| **FE-BLOCKER-1** | `connectBackend()` is never invoked on mount | `src/hooks/useOrbState.ts`, `src/components/Orb/Orb.tsx` | Critical | Frontend |
| **FE-BLOCKER-2** | `Sidebar` (`role: 'sidebar'`) cannot dispatch backend commands (`clientRef.current === null`) | `src/hooks/useOrbState.ts`, `src/components/Sidebar/Sidebar.tsx`, `src/services/desktop.ts` | Critical | Frontend |
| **FE-BLOCKER-3** | `reduceBackendEvent` does not filter events by `requestId` | `src/types/dice.ts` | High | Frontend |

---

## FE-BLOCKER-1: `connectBackend()` is never invoked on mount

### Locations
- `src/hooks/useOrbState.ts` (lines 47–50, 102–126, 190–192, 210)
- `src/components/Orb/Orb.tsx` (line 19)
- `src/types/dice.ts` (line 326)
- `src/components/Sidebar/Sidebar.tsx` (lines 82, 139–145)

### Details
1. In `src/types/dice.ts:326`, `createInitialDiceState()` initializes `connectionStatus: 'disconnected'`.
2. In `src/hooks/useOrbState.ts:47-50`, `clientRef.current` is created with `new ResearchClient({ url: wsUrl })` when `role === 'orb'`.
3. In `src/hooks/useOrbState.ts:102-125`, the `useEffect` hook subscribes to `client.onStatusChange(...)` (lines 107–111) and `client.onEvent(...)` (lines 112–116), and calls `client?.disconnect()` on cleanup (line 124), **but never calls `client.connect()`**.
4. `connectBackend` is exposed from `useOrbState` (`src/hooks/useOrbState.ts:190-192, 210`), but `src/components/Orb/Orb.tsx:19` only destructures `{ orbVisualState, listening } = useOrbState({ role: 'orb' })` and never calls `connectBackend()`.

### Reproduction & Impact
- **Reproduction:** Launch the application (or mount `Orb`). Observe the connection badge in `Sidebar` (`src/components/Sidebar/Sidebar.tsx:139-145`).
- **Impact:** The WebSocket connection to the backend is never opened. `connectionStatus` remains `'disconnected'` (`Offline`), `canStop` in `Sidebar.tsx:82` stays `false`, and no backend communication occurs.

### Recommended Fix (Frontend)
- In `src/hooks/useOrbState.ts` (inside the `useEffect` at lines 106–117, immediately after attaching `onStatusChange` and `onEvent` listeners), call `client.connect()` when `role === 'orb'` (or invoke `connectBackend()` on mount in `src/components/Orb/Orb.tsx`). Calling `client.connect()` inside `useOrbState.ts` after listener registration ensures initial `'connecting'` / `'connected'` transitions are not missed.

### Acceptance Criteria
- [ ] Mounting `Orb` (`role: 'orb'`) automatically initiates the WebSocket connection to the backend without user interaction.
- [ ] `state.connectionStatus` transitions from `'disconnected'` → `'connecting'` → `'connected'` and syncs to the `Sidebar` window via `broadcastState`.
- [ ] Unmounting `Orb` cleanly closes the WebSocket via `client.disconnect()`.

---

## FE-BLOCKER-2: `Sidebar` (`role: 'sidebar'`) cannot dispatch backend commands (`clientRef.current === null`)

### Locations
- `src/hooks/useOrbState.ts` (lines 47–50, 139–175)
- `src/components/Sidebar/Sidebar.tsx` (lines 70–76, 162, 280)
- `src/services/desktop.ts` (lines 15–19, 38–55)

### Details
1. `Sidebar` runs in a separate Tauri window and calls `useOrbState({ role: 'sidebar' })` (`src/components/Sidebar/Sidebar.tsx:70-76`).
2. In `src/hooks/useOrbState.ts:47-50`, `ResearchClient` is only instantiated when `role === 'orb'`. For `role === 'sidebar'`, `clientRef.current` is always `null`.
3. `Sidebar` triggers `submitResearch(q, 'text')` (`Sidebar.tsx:162`) and `stopResearch()` (`Sidebar.tsx:280`).
4. In `src/hooks/useOrbState.ts`:
   - `submitResearch` (lines 139–159) dispatches `LOCAL_SUBMIT_RESEARCH` and broadcasts state (lines 150–154), then executes `return clientRef.current?.submitResearch(requestId, trimmed, mode) ?? false;` (line 156). On `role: 'sidebar'`, this always returns `false` without sending anything over WebSocket.
   - `stopResearch` (lines 161–167) executes `return clientRef.current?.stopResearch(requestId) ?? false;` (line 166), which also returns `false`.
   - `resumeResearch` (lines 169–175) has the same limitation on line 174.
5. `src/services/desktop.ts:15-19` defines `DICE_EVENTS` (`SIDEBAR_VISIBILITY`, `VOICE_TOGGLE`, `STATE_SYNC`), but has no command-relay channel for `sidebar` → `orb` research commands.

### Reproduction & Impact
- **Reproduction:** With the backend connected, open `Sidebar`, enter a query, and submit (or click Stop on an active task).
- **Impact:** `Sidebar` updates local state to `request_submitted` (`"Submitting request..."`) and broadcasts that optimistic state, but the backend **never receives** `submit_research`, `stop_research`, or `resume_research`. Tasks hang indefinitely in `Submitted`.

### Recommended Fix (Frontend)
- Add a Tauri IPC command-relay event in `src/services/desktop.ts` (e.g., `RESEARCH_COMMAND: 'dice://research-command'` in `DICE_EVENTS`, using `safeEmit` / `safeListen` or a dedicated Tauri command if needed) carrying `{ type: 'submit_research' | 'stop_research' | 'resume_research', requestId, query?, mode? }`.
- In `src/hooks/useOrbState.ts`:
  - When `role === 'sidebar'`, `submitResearch`, `stopResearch`, and `resumeResearch` should emit the command over the `dice://research-command` relay to `orb` (instead of no-oping on `clientRef.current === null`).
  - When `role === 'orb'`, register a listener in `useEffect` for `dice://research-command` and forward incoming commands to `clientRef.current` (`submitResearch`, `stopResearch`, `resumeResearch`).

### Acceptance Criteria
- [ ] Submitting a query from `Sidebar` in the Tauri runtime relays `submit_research` (`requestId`, `query`, `mode`) to the `orb` window and sends it over the active WebSocket connection.
- [ ] Clicking **Stop** (or invoking `resumeResearch`) in `Sidebar` relays `stop_research` (or `resume_research`) with the active `requestId` to the `orb` window and sends it to the backend.
- [ ] Only the `orb` window maintains a WebSocket `ResearchClient` connection; no duplicate WebSocket clients are opened by `Sidebar`.

---

## FE-BLOCKER-3: `reduceBackendEvent` does not filter events by `requestId`

### Locations
- `src/types/dice.ts` (lines 383–607)

### Details
1. `reduceBackendEvent(state: DiceAppState, event: BackendEvent)` (`src/types/dice.ts:383-607`) processes all 11 `BackendEvent` variants.
2. `research.submitted` (lines 385–402) establishes the active `state.research.requestId` (line 394).
3. All other event handlers (`agent.status` at line 404, `source.discovered` at line 435, `source.processing` at line 463, `source.completed` at line 483, `synthesis.progress` at line 506, `gatekeeper.validation` at line 521, `research.completed` at line 536, `research.failed` at line 558, `research.stopped` at line 573, and `research.resumed` at line 587) **never check `event.payload.requestId === state.research.requestId`**.

### Reproduction & Impact
- **Reproduction:** Stop an in-progress research task (or let one run) and immediately submit a new query (`LOCAL_SUBMIT_RESEARCH` sets `state.research.requestId` to the new ID). Any in-flight or delayed WebSocket events carrying the old `requestId` (such as `research.stopped`, `research.failed`, `agent.status`, `source.completed`, or `research.completed`) are still reduced into `state.research`.
- **Impact:** Stale events from a previous job can clobber the active job's `state` (e.g., marking a newly submitted job as `interrupted`, `failed`, or `completed`), corrupt `sources`/`processedSources`, or overwrite `findings`, `citations`, and `finalAnswer`.

### Recommended Fix (Frontend)
- At the start of `reduceBackendEvent` in `src/types/dice.ts:383`:
  - Allow `research.submitted` to initialize/replace `state.research.requestId`.
  - For all other `BackendEvent` types, if `state.research.requestId !== null && event.payload.requestId !== state.research.requestId` (or if `state.research.requestId === null`), return `state` unchanged.

### Acceptance Criteria
- [ ] `reduceBackendEvent` ignores any non-`research.submitted` event whose `payload.requestId` does not match `state.research.requestId`.
- [ ] Unit tests on `reduceDiceState` / `reduceBackendEvent` verify that late `research.stopped`, `research.failed`, `research.completed`, `agent.status`, and `source.*` events for an old `requestId` leave the active job's state untouched.
- [ ] Events matching the active `state.research.requestId` continue to update state as expected.
