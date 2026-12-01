import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { BackendEvent, DiceAppState } from '../types/dice';
import { ResearchClient, type WebSocketLike } from '../services/researchClient';
import type { ResearchCommandMessage } from '../services/desktop';
import { VoiceAudioPlayer, type AudioElementLike } from '../services/audioPlayer';
import { AudioRecorder, type MediaRecorderLike } from '../services/audioRecorder';
import { VoiceClient } from '../services/voiceClient';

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

const ipcState = vi.hoisted(() => {
  const listeners = new Map<string, Set<(payload: unknown) => void>>();
  return {
    listeners,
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
      ipcState.emit(DICE_EVENTS.STATE_SYNC, payload);
      return Promise.resolve();
    },
    dispatchResearchCommand: (command: ResearchCommandMessage) => {
      ipcState.emit(DICE_EVENTS.RESEARCH_COMMAND, command);
      return Promise.resolve();
    },
    requestStateSync: () => {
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
  readyState = 0;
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

async function flushAsync(): Promise<void> {
  for (let i = 0; i < 8; i += 1) {
    await Promise.resolve();
  }
  await new Promise((resolve) => setTimeout(resolve, 5));
}

describe('useOrbState voice integration', () => {
  let sockets: MockWebSocket[];
  let activeHarnesses: Array<HookHarness<UseOrbStateOptions, UseOrbStateResult>>;
  let audioElements: AudioElementLike[];

  const createMockRecorder = () =>
    new AudioRecorder({
      getUserMedia: () => Promise.resolve({ getTracks: () => [{ stop: vi.fn() }] }),
      createMediaRecorder: (): MediaRecorderLike => ({
        state: 'inactive',
        mimeType: 'audio/webm',
        ondataavailable: null,
        onstop: null,
        onerror: null,
        start() {
          (this as { state: string }).state = 'recording';
          this.ondataavailable?.({ data: new Blob(['speech'], { type: 'audio/webm' }) });
        },
        stop() {
          (this as { state: string }).state = 'inactive';
          this.onstop?.();
        },
      }),
      isTypeSupported: () => true,
    });

  const createMockPlayer = () =>
    new VoiceAudioPlayer({
      createObjectURL: () => 'blob:mock-tts',
      revokeObjectURL: vi.fn(),
      createAudio: (url) => {
        const el: AudioElementLike = {
          src: url,
          onended: null,
          onerror: null,
          currentTime: 0,
          play: () => Promise.resolve(),
          pause: vi.fn(),
        };
        audioElements.push(el);
        return el;
      },
    });

  beforeEach(() => {
    ipcState.reset();
    sockets = [];
    activeHarnesses = [];
    audioElements = [];
  });

  afterEach(() => {
    for (const h of activeHarnesses) {
      h.unmount();
    }
    activeHarnesses = [];
  });

  const mountHook = (opts: UseOrbStateOptions) => {
    const harness = new HookHarness<UseOrbStateOptions, UseOrbStateResult>(useOrbState, opts);
    activeHarnesses.push(harness);
    return harness;
  };

  it('handles Alt+Space push-to-talk, transcribes, dispatches research, and speaks response', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/api/voice/transcribe')) {
        return new Response(
          JSON.stringify({ text: 'Research quantum error correction', model: 'scribe_v3' }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.endsWith('/api/voice/speak')) {
        return new Response(new Blob(['mp3-audio'], { type: 'audio/mpeg' }), {
          status: 200,
          headers: { 'Content-Type': 'audio/mpeg' },
        });
      }
      return new Response('{}', { status: 404 });
    });

    const orb = mountHook({
      role: 'orb',
      clientFactory: () =>
        new ResearchClient({
          createWebSocket: () => {
            const ws = new MockWebSocket();
            sockets.push(ws);
            return ws;
          },
        }),
      voiceClientFactory: () => new VoiceClient({ fetchImpl: fetchMock }),
      audioRecorderFactory: createMockRecorder,
      audioPlayerFactory: createMockPlayer,
    });

    const sidebar = mountHook({ role: 'sidebar' });

    await flushAsync();
    sockets[0].triggerOpen();

    // Press Alt+Space -> listening
    ipcState.emit('dice://voice-hotkey', { state: 'pressed' });
    await flushAsync();
    expect(orb.result.voiceState).toBe('listening');
    expect(orb.result.orbVisualState).toBe('listening');
    expect(sidebar.result.voiceState).toBe('listening');

    // Release Alt+Space -> transcribes -> submits research -> speaks
    ipcState.emit('dice://voice-hotkey', { state: 'released' });
    await flushAsync();

    expect(orb.result.state.voice.transcript).toBe('Research quantum error correction');
    expect(sidebar.result.state.voice.transcript).toBe('Research quantum error correction');
    expect(sockets[0].sent).toHaveLength(1);
    expect(JSON.parse(sockets[0].sent[0])).toMatchObject({
      type: 'submit_research',
      payload: {
        query: 'quantum error correction',
        mode: 'voice',
      },
    });
    expect(orb.result.voiceState).toBe('speaking');
    expect(orb.result.orbVisualState).toBe('speaking');

    // Finish TTS playback
    audioElements[0].onended?.();
    await flushAsync();
    expect(orb.result.voiceState).toBe('idle');
  });

  it('routes highlight, next source, skip source, stop research, and explain commands', async () => {
    const transcripts = [
      'Save this highlight',
      'Next source',
      'Skip this source',
      'Explain this',
      'Stop research',
    ];
    let idx = 0;

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/api/voice/transcribe')) {
        const text = transcripts[idx++] ?? '';
        return new Response(JSON.stringify({ text, model: 'scribe_v3' }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url.endsWith('/api/voice/explain')) {
        return new Response(
          JSON.stringify({ text: 'Tauri events sync state between Orb and Sidebar.', available: true }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.endsWith('/api/voice/speak')) {
        return new Response(new Blob(['mp3'], { type: 'audio/mpeg' }), {
          status: 200,
          headers: { 'Content-Type': 'audio/mpeg' },
        });
      }
      return new Response('{}', { status: 404 });
    });

    const orb = mountHook({
      role: 'orb',
      clientFactory: () =>
        new ResearchClient({
          createWebSocket: () => {
            const ws = new MockWebSocket();
            sockets.push(ws);
            return ws;
          },
        }),
      voiceClientFactory: () => new VoiceClient({ fetchImpl: fetchMock }),
      audioRecorderFactory: createMockRecorder,
      audioPlayerFactory: createMockPlayer,
    });

    await flushAsync();
    sockets[0].triggerOpen();

    // Start an active research session with one active source
    orb.result.submitResearch('Tauri IPC', 'voice');
    const requestId = orb.result.state.research.requestId!;
    sockets[0].emitBackendEvent({
      type: 'source.active_changed',
      payload: {
        requestId,
        sourceId: 'src-1',
        url: 'https://v2.tauri.app',
        title: 'Tauri Docs',
        index: 1,
        total: 2,
        status: 'reviewing',
        timestamp: '2026-12-01T12:00:00Z',
      },
    });
    await flushAsync();

    // Run each voice command
    for (let i = 0; i < transcripts.length; i += 1) {
      ipcState.emit('dice://voice-hotkey', { state: 'pressed' });
      await flushAsync();
      ipcState.emit('dice://voice-hotkey', { state: 'released' });
      await flushAsync();
    }

    const sentTypes = sockets[0].sent.map((raw) => JSON.parse(raw).type);
    expect(sentTypes).toEqual([
      'submit_research',
      'save_highlight',
      'next_source',
      'skip_source',
      'stop_research',
    ]);
    expect(orb.result.state.voice.lastResponse).toBe('Stopping research.');

    // Stop speaking immediately when requested
    orb.result.stopSpeaking();
    await flushAsync();
    expect(orb.result.voiceState).toBe('idle');
  });

  it('surfaces VOICE_NOT_CONFIGURED cleanly when backend has no ElevenLabs API key', async () => {
    const fetchMock = vi.fn(async () =>
      new Response(
        JSON.stringify({
          code: 'VOICE_NOT_CONFIGURED',
          message: 'ElevenLabs API key is not configured (set ELEVENLABS_API_KEY).',
        }),
        { status: 503, headers: { 'Content-Type': 'application/json' } },
      ),
    );

    const orb = mountHook({
      role: 'orb',
      clientFactory: () =>
        new ResearchClient({
          createWebSocket: () => {
            const ws = new MockWebSocket();
            sockets.push(ws);
            return ws;
          },
        }),
      voiceClientFactory: () => new VoiceClient({ fetchImpl: fetchMock }),
      audioRecorderFactory: createMockRecorder,
      audioPlayerFactory: createMockPlayer,
    });

    await flushAsync();
    ipcState.emit('dice://voice-hotkey', { state: 'pressed' });
    await flushAsync();
    ipcState.emit('dice://voice-hotkey', { state: 'released' });
    await flushAsync();

    expect(orb.result.voiceState).toBe('error');
    expect(orb.result.orbVisualState).toBe('error');
    expect(orb.result.state.voice.errorCode).toBe('VOICE_NOT_CONFIGURED');

    orb.result.clearVoiceError();
    await flushAsync();
    expect(orb.result.voiceState).toBe('idle');
  });
});
