import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { BackendEvent } from '../types/dice';
import { ResearchClient, type WebSocketLike } from '../services/researchClient';
import { VoiceAudioPlayer, type AudioElementLike } from '../services/audioPlayer';
import { AudioRecorder, type MediaRecorderLike } from '../services/audioRecorder';
import { VoiceClient } from '../services/voiceClient';
import { HookHarness } from './hookTestHarness';
import { useOrbState, type UseOrbStateOptions, type UseOrbStateResult } from './useOrbState';

vi.mock('react', async () => (await import('./hookTestHarness')).reactMock);

const ipc = vi.hoisted(() => {
  const handlers = new Map<string, (payload?: unknown) => void>();
  const openSidebar = { calls: 0 };
  return {
    handlers,
    openSidebar,
    listen(name: string, handler: (payload?: unknown) => void) {
      handlers.set(name, handler);
      return Promise.resolve(() => handlers.delete(name));
    },
  };
});

vi.mock('../services/desktop', () => ({
  isTauriRuntime: () => false,
  getShortcutStatus: () => Promise.resolve({ shortcut: 'Alt+Space', registered: true, error: null }),
  updateVoiceShortcut: () => Promise.resolve({ shortcut: '', registered: true, error: null }),
  getBackendStatus: () => Promise.resolve({ ready: true, managed: true, error: null }),
  openSidebarNearOrb: () => {
    ipc.openSidebar.calls += 1;
    return Promise.resolve();
  },
  broadcastState: () => Promise.resolve(),
  dispatchResearchCommand: () => Promise.resolve(),
  requestStateSync: () => Promise.resolve(),
  onSidebarVisibility: (h: () => void) => ipc.listen('visibility', h),
  onVoiceToggle: (h: () => void) => ipc.listen('toggle', h),
  onVoiceHotkey: (h: (p?: unknown) => void) => ipc.listen('hotkey', h),
  onStateSync: (h: () => void) => ipc.listen('sync', h),
  onResearchCommand: (h: (p?: unknown) => void) => ipc.listen('command', h),
  onStateSyncRequest: (h: () => void) => ipc.listen('sync-request', h),
  onBackendStatus: (h: () => void) => ipc.listen('backend', h),
}));

class MockSocket implements WebSocketLike {
  readyState = 0;
  sent: string[] = [];
  onopen: ((ev: unknown) => void) | null = null;
  onclose: ((ev: unknown) => void) | null = null;
  onerror: ((ev: unknown) => void) | null = null;
  onmessage: ((ev: { data: unknown }) => void) | null = null;
  send(data: string) {
    this.sent.push(data);
  }
  close() {
    this.readyState = 3;
  }
  open() {
    this.readyState = 1;
    this.onopen?.({});
  }
  emit(event: BackendEvent) {
    this.onmessage?.({ data: JSON.stringify(event) });
  }
  sentTypes(): string[] {
    return this.sent.map((raw) => JSON.parse(raw).type);
  }
}

const flush = () => new Promise((resolve) => setTimeout(resolve, 5));

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

interface Setup {
  transcripts?: Array<string | Promise<string>>;
  explain?: () => Response;
  deferMic?: boolean;
  micError?: string;
  connect?: boolean;
  level?: () => number;
}

describe('useOrbState voice sessions', () => {
  const harnesses: Array<HookHarness<UseOrbStateOptions, UseOrbStateResult>> = [];

  beforeEach(() => {
    ipc.handlers.clear();
    ipc.openSidebar.calls = 0;
  });

  afterEach(() => {
    harnesses.splice(0).forEach((h) => h.unmount());
  });

  async function setup(options: Setup = {}) {
    const socket = new MockSocket();
    const tracks: Array<ReturnType<typeof vi.fn>> = [];
    const grants: Array<() => void> = [];
    const spoken: string[] = [];
    const audio: AudioElementLike[] = [];
    const transcripts = [...(options.transcripts ?? [])];

    const recorder = new AudioRecorder({
      getUserMedia: () => {
        if (options.micError) {
          return Promise.reject(Object.assign(new Error('denied'), { name: options.micError }));
        }
        const stop = vi.fn();
        tracks.push(stop);
        const stream = { getTracks: () => [{ stop }] };
        if (!options.deferMic) return Promise.resolve(stream);
        return new Promise((resolve) => grants.push(() => resolve(stream)));
      },
      createMediaRecorder: (): MediaRecorderLike => {
        const fake = {
          state: 'inactive',
          mimeType: 'audio/webm',
          ondataavailable: null as MediaRecorderLike['ondataavailable'],
          onstop: null as MediaRecorderLike['onstop'],
          onerror: null,
          start() {
            fake.state = 'recording';
            fake.ondataavailable?.({ data: new Blob(['speech']) });
          },
          stop() {
            fake.state = 'inactive';
            fake.onstop?.();
          },
        };
        return fake;
      },
      isTypeSupported: () => true,
      createLevelMeter: () => (options.level ? { read: options.level, close: () => {} } : null),
      silence: { silenceMs: 100, noSpeechMs: 200, minSpeechMs: 50 },
    });

    const fetchImpl = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/transcribe')) {
        return json({ text: await (transcripts.shift() ?? ''), model: 'scribe_v3' });
      }
      if (url.endsWith('/explain')) {
        return options.explain?.() ?? json({ text: 'Explained.', available: true });
      }
      spoken.push(JSON.parse(String(init?.body)).text);
      return new Response(new Blob(['mp3']), { status: 200 });
    });

    const orb = new HookHarness<UseOrbStateOptions, UseOrbStateResult>(useOrbState, {
      role: 'orb',
      clientFactory: () => new ResearchClient({ createWebSocket: () => socket }),
      voiceClientFactory: () => new VoiceClient({ fetchImpl }),
      audioRecorderFactory: () => recorder,
      audioPlayerFactory: () =>
        new VoiceAudioPlayer({
          createObjectURL: () => 'blob:x',
          revokeObjectURL: () => {},
          createAudio: (src) => {
            const el = {
              src,
              onended: null,
              onerror: null,
              currentTime: 0,
              play: () => Promise.resolve(),
              pause: vi.fn(),
            };
            audio.push(el);
            return el;
          },
        }),
    });
    harnesses.push(orb);
    await flush();
    if (options.connect !== false) socket.open();

    const press = async () => {
      ipc.handlers.get('hotkey')!({ state: 'pressed' });
      await flush();
    };
    const release = async () => {
      ipc.handlers.get('hotkey')!({ state: 'released' });
      await flush();
    };
    const say = async () => {
      await press();
      await release();
    };

    const startReview = async () => {
      orb.result.submitResearch('Tauri IPC', 'voice');
      const requestId = orb.result.state.research.requestId!;
      socket.emit({
        type: 'source.queue_ready',
        payload: {
          requestId,
          sources: [
            {
              id: 'src-1',
              url: 'https://v2.tauri.app',
              title: 'Tauri Docs',
              order: 0,
              status: 'queued',
            },
          ],
          totalSources: 1,
          timestamp: '2026-12-01T12:00:00Z',
        },
      });
      socket.emit({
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
      await flush();
      return requestId;
    };

    return { orb, socket, tracks, grants, spoken, audio, press, release, say, startReview };
  }

  it('stops by itself at the end of speech and performs the command', async () => {
    let level = 0.12;
    const t = await setup({ transcripts: ['Research Tauri'], level: () => level });
    await t.press();
    await new Promise((resolve) => setTimeout(resolve, 200));
    level = 0.002;
    await vi.waitFor(() => expect(t.socket.sentTypes()).toEqual(['submit_research']));
    expect(t.tracks[0]).toHaveBeenCalled();
    // The late key release must not start or stop anything else.
    await t.release();
    expect(t.orb.result.voiceState).toBe('speaking');
    expect(t.tracks).toHaveLength(1);
  });

  it('releases the microphone and skips transcription when nobody speaks', async () => {
    const t = await setup({ level: () => 0.002 });
    await t.press();
    await vi.waitFor(() => expect(t.orb.result.voiceState).toBe('idle'));
    expect(t.orb.result.state.voice.lastResponse).toBe("I didn't hear anything.");
    expect(t.tracks[0]).toHaveBeenCalled();
    expect(t.spoken).toHaveLength(0);
  });

  it('shows listening immediately, before the microphone has opened', async () => {
    const t = await setup({ deferMic: true });
    await t.press();
    expect(t.orb.result.voiceState).toBe('listening');
  });

  it('releases the microphone when push-to-talk is released while it is still opening', async () => {
    const t = await setup({ deferMic: true });
    await t.press();
    await t.release();
    t.grants[0]();
    await flush();
    expect(t.tracks[0]).toHaveBeenCalled();
    expect(t.orb.result.voiceState).toBe('idle');
  });

  it('never leaks a stream when start is requested twice while the microphone is opening', async () => {
    const t = await setup({ deferMic: true });
    await t.press();
    await t.press();
    t.grants.forEach((grant) => grant());
    await flush();
    await t.release();
    expect(t.tracks.every((stop) => stop.mock.calls.length > 0)).toBe(true);
  });

  it('releases a microphone that opens after unmount', async () => {
    const t = await setup({ deferMic: true });
    await t.press();
    t.orb.unmount();
    t.grants[0]();
    await flush();
    expect(t.tracks[0]).toHaveBeenCalled();
  });

  it('keeps listening and stays silent when research events arrive during capture', async () => {
    const t = await setup();
    const requestId = await t.startReview();
    await t.press();
    const before = t.spoken.length;
    t.socket.emit({
      type: 'research.failed',
      payload: { requestId, error: 'boom', timestamp: '2026-12-01T12:00:01Z' },
    });
    await flush();
    expect(t.orb.result.voiceState).toBe('listening');
    expect(t.spoken).toHaveLength(before);
  });

  it('ignores a transcript that arrives after a newer session started', async () => {
    let resolveFirst!: (text: string) => void;
    const first = new Promise<string>((resolve) => {
      resolveFirst = resolve;
    });
    const t = await setup({ transcripts: [first] });
    await t.say();
    expect(t.orb.result.voiceState).toBe('transcribing');
    await t.press();
    resolveFirst('Research stale topic');
    await flush();
    expect(t.orb.result.voiceState).toBe('listening');
    expect(t.socket.sent).toHaveLength(0);
    expect(t.orb.result.state.voice.transcript).toBe('');
  });

  it('interrupts playing speech when listening starts', async () => {
    const t = await setup({ transcripts: ['Research Tauri'] });
    await t.say();
    expect(t.orb.result.voiceState).toBe('speaking');
    await t.press();
    expect(t.audio[0].pause).toHaveBeenCalled();
    expect(t.orb.result.voiceState).toBe('listening');
  });

  it('only silences speech when a bare "stop" interrupts it', async () => {
    const t = await setup({ transcripts: ['Next source', 'Stop', 'Stop'] });
    await t.startReview();
    await t.say();
    await t.say();
    expect(t.socket.sentTypes()).not.toContain('stop_research');
    expect(t.orb.result.voiceState).toBe('idle');
    await t.say();
    expect(t.socket.sentTypes()).toContain('stop_research');
  });

  it('shows and speaks a fallback when explain has no working model', async () => {
    const t = await setup({
      transcripts: ['Explain this'],
      explain: () =>
        json({ code: 'OLLAMA_UNAVAILABLE', message: 'OLLAMA_MODEL is not configured' }, 503),
    });
    const requestId = await t.startReview();
    t.socket.emit({
      type: 'highlight.saved',
      payload: {
        requestId,
        highlight: {
          id: 'h1',
          requestId,
          sourceId: 'src-1',
          sourceTitle: 'Tauri Docs',
          sourceUrl: 'https://v2.tauri.app',
          passage: 'Events are fire and forget.',
          capturedAt: '2026-12-01T12:00:00Z',
        },
        timestamp: '2026-12-01T12:00:00Z',
      },
    });
    await t.say();
    const { voice } = t.orb.result.state;
    expect(voice.errorMessage).toBeNull();
    expect(voice.lastResponse).toContain('Tauri Docs');
    expect(voice.lastResponse).toContain('Events are fire and forget');
    expect(t.spoken[t.spoken.length - 1]).toBe(voice.lastResponse);
  });

  it('does not start research for a transcript that is only an audio-event tag', async () => {
    const t = await setup({ transcripts: ['(background noise)'] });
    await t.say();
    expect(t.socket.sent).toHaveLength(0);
    expect(t.orb.result.state.research.state).toBe('idle');
    expect(t.orb.result.voiceState).toBe('idle');
  });

  it('does not leave a phantom research session when the backend is disconnected', async () => {
    const t = await setup({ transcripts: ['Research Tauri'], connect: false });
    await t.say();
    expect(t.orb.result.state.research.state).toBe('idle');
    expect(t.spoken[0]).toBe('Research service is not connected.');
  });

  it('does not claim to navigate after research has completed', async () => {
    const t = await setup({ transcripts: ['Next source'] });
    const requestId = await t.startReview();
    t.socket.emit({
      type: 'research.cancelled',
      payload: { requestId, timestamp: '2026-12-01T12:00:01Z' },
    });
    await t.say();
    expect(t.socket.sentTypes()).not.toContain('next_source');
    expect(t.spoken[t.spoken.length - 1]).toBe('No active research session.');
  });

  it('shows a clear message and opens the sidebar when microphone permission is denied', async () => {
    const t = await setup({ micError: 'NotAllowedError' });
    await t.press();
    await t.release();
    expect(t.orb.result.state.voice.errorCode).toBe('MIC_PERMISSION_DENIED');
    expect(t.orb.result.state.voice.errorMessage).toContain('System Settings');
    expect(ipc.openSidebar.calls).toBe(1);
  });
});
