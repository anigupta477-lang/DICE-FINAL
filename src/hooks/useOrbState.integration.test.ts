import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { BackendEvent, DiceAppState } from '../types/dice';
import { ResearchClient, type WebSocketLike } from '../services/researchClient';
import type { ResearchCommandMessage } from '../services/desktop';

// ============================================================================
// Lightweight React Hook Harness (node environment, no jsdom required)
// ============================================================================

type HookSlot =
  | { kind: 'reducer'; state: unknown; dispatch: (action: unknown) => void }
  | { kind: 'ref'; ref: { current: unknown } }
  | { kind: 'callback'; fn: unknown; deps: unknown[] | undefined }
  | { kind: 'effect'; deps: unknown[] | undefined; cleanup?: () => void };

function depsEqual(a: unknown[] | undefined, b: unknown[] | undefined): boolean {
  if (!a || !b || a.length !== b.length) return false;
  for (let i = 0; i < a.length; i += 1) {
    if (!Object.is(a[i], b[i])) return false;
  }
  return true;
}

class HookHarness<TProps, TResult> {
  private slots: HookSlot[] = [];
  private cursor = 0;
  private rendering = false;
  private runningEffects = false;
  private needsRender = false;
  private unmounted = false;
  private pendingEffects: Array<{
    slotIndex: number;
    effect: () => void | (() => void);
    deps: unknown[] | undefined;
  }> = [];

  public result!: TResult;

  constructor(
    private readonly hookFn: (props: TProps) => TResult,
    private props: TProps,
  ) {
    this.render();
  }

  update(nextProps: TProps): void {
    this.props = nextProps;
    this.render();
  }

  unmount(): void {
    if (this.unmounted) return;
    this.unmounted = true;
    for (const slot of this.slots) {
      if (slot.kind === 'effect' && slot.cleanup) {
        slot.cleanup();
        slot.cleanup = undefined;
      }
    }
  }

  private scheduleRender(): void {
    if (this.unmounted) return;
    if (this.rendering || this.runningEffects) {
      this.needsRender = true;
      return;
    }
    this.render();
  }

  private render(): void {
    if (this.unmounted) return;
    this.rendering = true;
    this.cursor = 0;
    this.pendingEffects = [];

    activeHarness = this as unknown as HookHarness<unknown, unknown>;
    try {
      this.result = this.hookFn(this.props);
    } finally {
      activeHarness = null;
      this.rendering = false;
    }

    this.runningEffects = true;
    try {
      for (const pending of this.pendingEffects) {
        const slot = this.slots[pending.slotIndex] as Extract<HookSlot, { kind: 'effect' }>;
        const shouldRun =
          slot.deps === undefined ||
          pending.deps === undefined ||
          !depsEqual(slot.deps, pending.deps);
        if (shouldRun) {
          slot.cleanup?.();
          slot.deps = pending.deps;
          const cleanup = pending.effect();
          slot.cleanup = typeof cleanup === 'function' ? cleanup : undefined;
        }
      }
    } finally {
      this.runningEffects = false;
    }

    if (this.needsRender && !this.unmounted) {
      this.needsRender = false;
      this.render();
    }
  }

  useReducer<S, A>(
    reducer: (state: S, action: A) => S,
    initialArg: S,
    init?: (arg: S) => S,
  ): [S, (action: A) => void] {
    const idx = this.cursor++;
    if (!this.slots[idx]) {
      const initialState = init ? init(initialArg) : initialArg;
      const slot: Extract<HookSlot, { kind: 'reducer' }> = {
        kind: 'reducer',
        state: initialState,
        dispatch: (action: unknown) => {
          slot.state = reducer(slot.state as S, action as A);
          this.scheduleRender();
        },
      };
      this.slots[idx] = slot;
    }
    const slot = this.slots[idx] as Extract<HookSlot, { kind: 'reducer' }>;
    return [slot.state as S, slot.dispatch as (action: A) => void];
  }

  useRef<T>(initialValue: T): { current: T } {
    const idx = this.cursor++;
    if (!this.slots[idx]) {
      this.slots[idx] = { kind: 'ref', ref: { current: initialValue } };
    }
    return (this.slots[idx] as Extract<HookSlot, { kind: 'ref' }>).ref as { current: T };
  }

  useCallback<T>(fn: T, deps: unknown[]): T {
    const idx = this.cursor++;
    const existing = this.slots[idx] as Extract<HookSlot, { kind: 'callback' }> | undefined;
    if (!existing || !depsEqual(existing.deps, deps)) {
      this.slots[idx] = { kind: 'callback', fn, deps };
    }
    return (this.slots[idx] as Extract<HookSlot, { kind: 'callback' }>).fn as T;
  }

  useEffect(effect: () => void | (() => void), deps?: unknown[]): void {
    const idx = this.cursor++;
    if (!this.slots[idx]) {
      this.slots[idx] = { kind: 'effect', deps: undefined };
    }
    this.pendingEffects.push({ slotIndex: idx, effect, deps });
  }
}

let activeHarness: HookHarness<unknown, unknown> | null = null;

vi.mock('react', () => ({
  useReducer: <S, A>(
    reducer: (state: S, action: A) => S,
    initialArg: S,
    init?: (arg: S) => S,
  ) => activeHarness!.useReducer(reducer, initialArg, init),
  useRef: <T>(initialValue: T) => activeHarness!.useRef(initialValue),
  useCallback: <T>(fn: T, deps: unknown[]) => activeHarness!.useCallback(fn, deps),
  useEffect: (effect: () => void | (() => void), deps?: unknown[]) =>
    activeHarness!.useEffect(effect, deps),
}));

// ============================================================================
// Mocked Tauri Desktop IPC Event Bus
// ============================================================================

const ipcState = vi.hoisted(() => {
  const listeners = new Map<string, Set<(payload: unknown) => void>>();
  const dispatchedCommands: ResearchCommandMessage[] = [];
  const stateBroadcasts: DiceAppState[] = [];
  let syncRequestCount = 0;

  return {
    listeners,
    dispatchedCommands,
    stateBroadcasts,
    get syncRequestCount() {
      return syncRequestCount;
    },
    incrementSyncRequest() {
      syncRequestCount += 1;
    },
    emit(eventName: string, payload?: unknown) {
      const set = listeners.get(eventName);
      if (!set) return;
      for (const handler of [...set]) {
        handler(payload === undefined ? undefined : structuredClone(payload));
      }
    },
    listen(eventName: string, handler: (payload: unknown) => void) {
      let set = listeners.get(eventName);
      if (!set) {
        set = new Set();
        listeners.set(eventName, set);
      }
      set.add(handler);
      return Promise.resolve(() => {
        set?.delete(handler);
      });
    },
    reset() {
      listeners.clear();
      dispatchedCommands.length = 0;
      stateBroadcasts.length = 0;
      syncRequestCount = 0;
    },
  };
});

vi.mock('../services/desktop', () => {
  const DICE_EVENTS = {
    SIDEBAR_VISIBILITY: 'dice://sidebar-visibility',
    VOICE_TOGGLE: 'dice://voice-toggle',
    VOICE_HOTKEY: 'dice://voice-hotkey',
    STATE_SYNC: 'dice://state-sync',
    RESEARCH_COMMAND: 'dice://research-command',
    STATE_SYNC_REQUEST: 'dice://state-sync-request',
    BACKEND_STATUS: 'dice://backend-status',
  } as const;

  return {
    DICE_EVENTS,
    isTauriRuntime: () => false,
    getShortcutStatus: () =>
      Promise.resolve({ shortcut: 'Alt+Space', registered: true, error: null }),
    updateVoiceShortcut: (shortcut: string) =>
      Promise.resolve({ shortcut, registered: true, error: null }),
    getBackendStatus: () =>
      Promise.resolve({ ready: true, managed: true, error: null }),
    broadcastState: (payload: DiceAppState) => {
      ipcState.stateBroadcasts.push(structuredClone(payload));
      ipcState.emit(DICE_EVENTS.STATE_SYNC, payload);
      return Promise.resolve();
    },
    dispatchResearchCommand: (command: ResearchCommandMessage) => {
      ipcState.dispatchedCommands.push(structuredClone(command));
      ipcState.emit(DICE_EVENTS.RESEARCH_COMMAND, command);
      return Promise.resolve();
    },
    requestStateSync: () => {
      ipcState.incrementSyncRequest();
      ipcState.emit(DICE_EVENTS.STATE_SYNC_REQUEST);
      return Promise.resolve();
    },
    onSidebarVisibility: (handler: (payload: { visible: boolean }) => void) =>
      ipcState.listen(DICE_EVENTS.SIDEBAR_VISIBILITY, handler as (p: unknown) => void),
    onVoiceToggle: (handler: () => void) =>
      ipcState.listen(DICE_EVENTS.VOICE_TOGGLE, () => handler()),
    onVoiceHotkey: (handler: (payload: { state: 'pressed' | 'released' }) => void) =>
      ipcState.listen(DICE_EVENTS.VOICE_HOTKEY, handler as (p: unknown) => void),
    onStateSync: (handler: (payload: DiceAppState) => void) =>
      ipcState.listen(DICE_EVENTS.STATE_SYNC, handler as (p: unknown) => void),
    onResearchCommand: (handler: (payload: ResearchCommandMessage) => void) =>
      ipcState.listen(DICE_EVENTS.RESEARCH_COMMAND, handler as (p: unknown) => void),
    onStateSyncRequest: (handler: () => void) =>
      ipcState.listen(DICE_EVENTS.STATE_SYNC_REQUEST, () => handler()),
    onBackendStatus: (handler: (payload: unknown) => void) =>
      ipcState.listen(DICE_EVENTS.BACKEND_STATUS, handler),
  };
});

import { useOrbState, type UseOrbStateOptions, type UseOrbStateResult } from './useOrbState';

class MockWebSocket implements WebSocketLike {
  readyState = 0; // CONNECTING
  sent: string[] = [];
  onopen: ((ev: unknown) => void) | null = null;
  onclose: ((ev: unknown) => void) | null = null;
  onerror: ((ev: unknown) => void) | null = null;
  onmessage: ((ev: { data: unknown }) => void) | null = null;

  send(data: string): void {
    this.sent.push(data);
  }

  close(): void {
    this.readyState = 3;
    this.onclose?.({});
  }

  triggerOpen(): void {
    this.readyState = 1;
    this.onopen?.({});
  }

  emitBackendEvent(event: BackendEvent): void {
    this.onmessage?.({ data: JSON.stringify(event) });
  }
}

async function flushMicrotasks(): Promise<void> {
  await Promise.resolve();
  await Promise.resolve();
  await Promise.resolve();
}

describe('useOrbState Orb + Sidebar integration', () => {
  let sockets: MockWebSocket[];
  let clientFactoryCalls: number;
  let activeHarnesses: Array<HookHarness<UseOrbStateOptions, UseOrbStateResult>>;

  const mountHook = (options: UseOrbStateOptions) => {
    const harness = new HookHarness(useOrbState, options);
    activeHarnesses.push(harness);
    return harness;
  };

  const makeClientFactory = () => () => {
    clientFactoryCalls += 1;
    return new ResearchClient({
      createWebSocket: () => {
        const ws = new MockWebSocket();
        sockets.push(ws);
        return ws;
      },
    });
  };

  beforeEach(() => {
    ipcState.reset();
    sockets = [];
    clientFactoryCalls = 0;
    activeHarnesses = [];
  });

  afterEach(() => {
    for (const harness of activeHarnesses) {
      harness.unmount();
    }
    activeHarnesses = [];
  });

  it('Orb auto-connects once on mount while Sidebar opens zero WebSockets', async () => {
    const orb = mountHook({ role: 'orb', clientFactory: makeClientFactory() });
    await flushMicrotasks();

    expect(clientFactoryCalls).toBe(1);
    expect(sockets).toHaveLength(1);
    expect(orb.result.state.connectionStatus).toBe('connecting');

    sockets[0].triggerOpen();
    expect(orb.result.state.connectionStatus).toBe('connected');

    const sidebar = mountHook({ role: 'sidebar', clientFactory: makeClientFactory() });
    await flushMicrotasks();

    expect(clientFactoryCalls).toBe(1);
    expect(sockets).toHaveLength(1);
    expect(sidebar.result.state.connectionStatus).toBe('connected');
    expect(ipcState.syncRequestCount).toBe(1);
  });

  it('routes Sidebar submitResearch through IPC to Orb WebSocket and syncs backend events back without duplicates', async () => {
    const orb = mountHook({ role: 'orb', clientFactory: makeClientFactory() });
    await flushMicrotasks();
    sockets[0].triggerOpen();

    const sidebar = mountHook({ role: 'sidebar' });
    await flushMicrotasks();

    const submitted = sidebar.result.submitResearch('How does DICE coordinate windows?');
    expect(submitted).toBe(true);

    expect(ipcState.dispatchedCommands).toHaveLength(1);
    const cmd = ipcState.dispatchedCommands[0];
    expect(cmd.type).toBe('submit_research');
    if (cmd.type !== 'submit_research') throw new Error('Expected submit_research');
    const { requestId } = cmd.payload;

    // Orb sent exactly one submit_research command over WebSocket
    expect(sockets[0].sent).toHaveLength(1);
    expect(JSON.parse(sockets[0].sent[0])).toEqual({
      type: 'submit_research',
      commandId: expect.any(String),
      payload: {
        requestId,
        query: 'How does DICE coordinate windows?',
        mode: 'text',
      },
    });

    // Backend streams lifecycle events
    sockets[0].emitBackendEvent({
      type: 'research.submitted',
      payload: {
        requestId,
        query: 'How does DICE coordinate windows?',
        timestamp: '2026-12-01T12:00:00Z',
      },
    });
    sockets[0].emitBackendEvent({
      type: 'agent.status',
      payload: {
        requestId,
        agentId: 'scout_swarm',
        label: 'Scout Swarm',
        status: 'running',
        detail: 'Searching local sources',
        timestamp: '2026-12-01T12:00:01Z',
      },
    });
    sockets[0].emitBackendEvent({
      type: 'research.completed',
      payload: {
        requestId,
        query: 'How does DICE coordinate windows?',
        sources: [
          {
            id: 's1',
            url: 'https://v2.tauri.app',
            title: 'Tauri v2 Docs',
            domain: 'v2.tauri.app',
            order: 0,
            status: 'reviewed',
          },
        ],
        highlights: [
          {
            id: 'h1',
            requestId,
            sourceId: 's1',
            sourceTitle: 'Tauri v2 Docs',
            sourceUrl: 'https://v2.tauri.app',
            passage: 'Only Orb connects to the backend.',
            capturedAt: '2026-12-01T12:00:02Z',
          },
        ],
        notes: [],
        citations: [],
        validationStatus: 'passed',
        validationNotes: 'Passed',
        passed: true,
        synthesisDisabled: true,
        timestamp: '2026-12-01T12:00:02Z',
      },
    });

    expect(orb.result.state.research.state).toBe('completed');
    expect(orb.result.orbVisualState).toBe('completed');
    expect(sidebar.result.state.research.state).toBe('completed');
    expect(sidebar.result.state.research.highlights).toHaveLength(1);
    expect(sidebar.result.state.activityLog).toHaveLength(1);
    expect(orb.result.state.activityLog).toHaveLength(1);
  });

  it('forwards Sidebar review commands (saveHighlight, addNote, nextSource, skipSource, requestState) through IPC to Orb WebSocket', async () => {
    const orb = mountHook({ role: 'orb', clientFactory: makeClientFactory() });
    await flushMicrotasks();
    sockets[0].triggerOpen();

    const sidebar = mountHook({ role: 'sidebar' });
    await flushMicrotasks();

    expect(sidebar.result.submitResearch('Review commands test')).toBe(true);
    const requestId = sidebar.result.state.research.requestId!;

    sockets[0].emitBackendEvent({
      type: 'source.queue_ready',
      payload: {
        requestId,
        sources: [
          {
            id: 's1',
            url: 'https://example.com/1',
            title: 'Source 1',
            order: 0,
            status: 'queued',
          },
          {
            id: 's2',
            url: 'https://example.com/2',
            title: 'Source 2',
            order: 1,
            status: 'queued',
          },
        ],
        totalSources: 2,
        timestamp: '2026-12-01T12:00:01Z',
      },
    });

    sockets[0].emitBackendEvent({
      type: 'source.active_changed',
      payload: {
        requestId,
        sourceId: 's1',
        url: 'https://example.com/1',
        title: 'Source 1',
        index: 1,
        total: 2,
        status: 'reviewing',
        timestamp: '2026-12-01T12:00:02Z',
      },
    });

    expect(sidebar.result.saveHighlight()).toBe(true);
    expect(sidebar.result.addNote('s1', 'Important detail', 'h1')).toBe(true);
    expect(sidebar.result.nextSource()).toBe(true);
    expect(sidebar.result.skipSource()).toBe(true);
    expect(sidebar.result.requestState()).toBe(true);

    const sentCommands = sockets[0].sent.map((raw) => JSON.parse(raw));
    expect(sentCommands).toEqual([
      {
        type: 'submit_research',
        commandId: expect.any(String),
        payload: { requestId, query: 'Review commands test', mode: 'text' },
      },
      {
        type: 'save_highlight',
        commandId: expect.any(String),
        payload: { requestId, sourceId: 's1' },
      },
      {
        type: 'add_note',
        commandId: expect.any(String),
        payload: { requestId, sourceId: 's1', text: 'Important detail', highlightId: 'h1' },
      },
      {
        type: 'next_source',
        commandId: expect.any(String),
        payload: { requestId },
      },
      {
        type: 'skip_source',
        commandId: expect.any(String),
        payload: { requestId },
      },
      {
        type: 'request_state',
        payload: { requestId },
      },
    ]);
    expect(orb.result.state.research.activeSourceId).toBe('s1');
  });

  it('routes Sidebar stopResearch through IPC to Orb and settles into cancelled state', async () => {
    const orb = mountHook({ role: 'orb', clientFactory: makeClientFactory() });
    await flushMicrotasks();
    sockets[0].triggerOpen();

    const sidebar = mountHook({ role: 'sidebar' });
    await flushMicrotasks();

    expect(sidebar.result.submitResearch('Long running topic')).toBe(true);
    const requestId = sidebar.result.state.research.requestId!;

    expect(sidebar.result.stopResearch()).toBe(true);
    expect(sockets[0].sent).toHaveLength(2);
    expect(JSON.parse(sockets[0].sent[1])).toEqual({
      type: 'stop_research',
      commandId: expect.any(String),
      payload: { requestId },
    });

    sockets[0].emitBackendEvent({
      type: 'research.cancelled',
      payload: {
        requestId,
        reason: 'Stopped by user',
        timestamp: '2026-12-01T12:00:02Z',
      },
    });

    expect(orb.result.state.research.state).toBe('cancelled');
    expect(orb.result.orbVisualState).toBe('idle');
    expect(sidebar.result.state.research.state).toBe('cancelled');
    expect(sidebar.result.state.research.currentStep).toBe('Cancelled: Stopped by user');
  });

  it('restores active job and connection state when Sidebar closes and reopens via requestStateSync', async () => {
    const orb = mountHook({ role: 'orb', clientFactory: makeClientFactory() });
    await flushMicrotasks();
    sockets[0].triggerOpen();

    const sidebar1 = mountHook({ role: 'sidebar' });
    await flushMicrotasks();

    expect(sidebar1.result.submitResearch('Persistent query')).toBe(true);
    const requestId = sidebar1.result.state.research.requestId!;

    // Close sidebar while Orb continues receiving progress
    sidebar1.unmount();

    sockets[0].emitBackendEvent({
      type: 'source.queue_ready',
      payload: {
        requestId,
        sources: [
          {
            id: 's1',
            url: 'https://example.com',
            title: 'Example',
            order: 0,
            status: 'queued',
          },
        ],
        totalSources: 1,
        timestamp: '2026-12-01T12:00:03Z',
      },
    });
    expect(orb.result.state.research.state).toBe('awaiting_review');

    // Reopen sidebar -> requests state sync from Orb
    const sidebar2 = mountHook({ role: 'sidebar' });
    await flushMicrotasks();

    expect(sidebar2.result.state.connectionStatus).toBe('connected');
    expect(sidebar2.result.state.research.requestId).toBe(requestId);
    expect(sidebar2.result.state.research.state).toBe('awaiting_review');
    expect(sidebar2.result.state.research.sources).toHaveLength(1);
  });

  it('surfaces research.failed error and allows subsequent research submission', async () => {
    const orb = mountHook({ role: 'orb', clientFactory: makeClientFactory() });
    await flushMicrotasks();
    sockets[0].triggerOpen();

    const sidebar = mountHook({ role: 'sidebar' });
    await flushMicrotasks();

    expect(sidebar.result.submitResearch('Failing query')).toBe(true);
    const firstRequestId = sidebar.result.state.research.requestId!;

    sockets[0].emitBackendEvent({
      type: 'research.failed',
      payload: {
        requestId: firstRequestId,
        error: 'Upstream search provider timed out',
        timestamp: '2026-12-01T12:00:01Z',
      },
    });

    expect(orb.result.state.research.state).toBe('failed');
    expect(orb.result.orbVisualState).toBe('error');
    expect(sidebar.result.state.research.state).toBe('failed');
    expect(sidebar.result.state.research.errorMessage).toBe('Upstream search provider timed out');

    // Subsequent submission should succeed with a new requestId
    expect(sidebar.result.submitResearch('Retry query')).toBe(true);
    const secondRequestId = sidebar.result.state.research.requestId!;
    expect(secondRequestId).not.toBe(firstRequestId);
    expect(orb.result.state.research.requestId).toBe(secondRequestId);
    expect(orb.result.state.research.state).toBe('discovering');
    expect(sockets[0].sent).toHaveLength(2);
  });

  it('dispatches voice submission through the same IPC command and requestId path', async () => {
    const orb = mountHook({ role: 'orb', clientFactory: makeClientFactory() });
    await flushMicrotasks();
    sockets[0].triggerOpen();

    const sidebar = mountHook({ role: 'sidebar' });
    await flushMicrotasks();

    expect(sidebar.result.submitResearch('Voice query test', 'voice')).toBe(true);

    expect(ipcState.dispatchedCommands).toHaveLength(1);
    const cmd = ipcState.dispatchedCommands[0];
    expect(cmd).toEqual({
      type: 'submit_research',
      payload: {
        requestId: sidebar.result.state.research.requestId,
        query: 'Voice query test',
        mode: 'voice',
      },
    });

    expect(sockets[0].sent).toHaveLength(1);
    expect(JSON.parse(sockets[0].sent[0])).toEqual({
      type: 'submit_research',
      commandId: expect.any(String),
      payload: {
        requestId: orb.result.state.research.requestId,
        query: 'Voice query test',
        mode: 'voice',
      },
    });
    expect(orb.result.state.research.requestId).toBe(sidebar.result.state.research.requestId);
  });
});
