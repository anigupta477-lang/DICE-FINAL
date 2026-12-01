import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  getOrbPosition,
  getShortcutStatus,
  getSidecarStatus,
  isSidebarVisible,
  isTauriRuntime,
  onVoiceToggle,
} from './desktop';
import {
  parseBackendEvent,
  ResearchClient,
  type WebSocketLike,
} from './researchClient';
import type { BackendEvent, ConnectionStatus } from '../types/dice';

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

  triggerMessage(data: unknown): void {
    this.onmessage?.({ data });
  }

  triggerClose(): void {
    this.readyState = 3;
    this.onclose?.({});
  }
}

describe('parseBackendEvent', () => {
  it('parses valid backend events', () => {
    const raw = JSON.stringify({
      type: 'research.submitted',
      payload: {
        requestId: 'req-1',
        query: 'test',
        timestamp: '2026-12-01T12:00:00Z',
      },
    });
    const parsed = parseBackendEvent(raw);
    expect(parsed).not.toBeNull();
    expect(parsed?.type).toBe('research.submitted');
  });

  it('parses pong and error backend events', () => {
    const pong = parseBackendEvent(
      JSON.stringify({
        type: 'pong',
        payload: { timestamp: '2026-12-01T12:00:00Z' },
      }),
    );
    expect(pong).toEqual({
      type: 'pong',
      payload: { timestamp: '2026-12-01T12:00:00Z' },
    });

    const err = parseBackendEvent(
      JSON.stringify({
        type: 'error',
        payload: {
          code: 'INVALID_REQUEST',
          message: 'Query cannot be empty',
          requestId: 'req-1',
          timestamp: '2026-12-01T12:00:01Z',
        },
      }),
    );
    expect(err).toEqual({
      type: 'error',
      payload: {
        code: 'INVALID_REQUEST',
        message: 'Query cannot be empty',
        requestId: 'req-1',
        timestamp: '2026-12-01T12:00:01Z',
      },
    });
  });

  it('rejects malformed JSON and unknown or invalid payloads', () => {
    expect(parseBackendEvent('{bad json')).toBeNull();
    expect(parseBackendEvent('null')).toBeNull();
    expect(parseBackendEvent('123')).toBeNull();
    expect(parseBackendEvent('"pong"')).toBeNull();
    expect(parseBackendEvent(JSON.stringify({ type: 'unknown.event', payload: {} }))).toBeNull();
    expect(parseBackendEvent(JSON.stringify({ type: 'research.submitted' }))).toBeNull();
    expect(parseBackendEvent(JSON.stringify({ type: 42, payload: {} }))).toBeNull();
    expect(parseBackendEvent(JSON.stringify({ type: 'pong', payload: null }))).toBeNull();
    expect(parseBackendEvent(JSON.stringify({ type: 'error', payload: 'bad' }))).toBeNull();
  });

  it('validates required payload fields per event type (D19)', () => {
    expect(parseBackendEvent(JSON.stringify({ type: 'sources.discovered', payload: {} }))).toBeNull();
    expect(parseBackendEvent(JSON.stringify({ type: 'source.queue_ready', payload: { sources: 'not-array' } }))).toBeNull();
    expect(parseBackendEvent(JSON.stringify({ type: 'sources.discovered', payload: { sources: [] } }))).not.toBeNull();

    for (const type of ['source.active_changed', 'source.reviewed', 'source.skipped', 'source.failed']) {
      expect(parseBackendEvent(JSON.stringify({ type, payload: {} }))).toBeNull();
      expect(parseBackendEvent(JSON.stringify({ type, payload: { sourceId: 's1' } }))).not.toBeNull();
    }

    expect(parseBackendEvent(JSON.stringify({ type: 'research.failed', payload: {} }))).toBeNull();
    expect(parseBackendEvent(JSON.stringify({ type: 'research.failed', payload: { error: 'boom' } }))).not.toBeNull();

    expect(parseBackendEvent(JSON.stringify({ type: 'error', payload: { code: 'ERR' } }))).toBeNull();
    expect(parseBackendEvent(JSON.stringify({ type: 'error', payload: { message: 'oops' } }))).toBeNull();
  });

  it('rejects non-1 eventVersion when present (D20)', () => {
    expect(
      parseBackendEvent(JSON.stringify({ eventVersion: 2, type: 'pong', payload: {} })),
    ).toBeNull();
    expect(
      parseBackendEvent(JSON.stringify({ eventVersion: 1, type: 'pong', payload: {} })),
    ).not.toBeNull();
  });
});

describe('ResearchClient', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('connects, emits backend events, and sends typed client commands', () => {
    const sockets: MockWebSocket[] = [];
    const client = new ResearchClient({
      createWebSocket: () => {
        const ws = new MockWebSocket();
        sockets.push(ws);
        return ws;
      },
    });

    const statuses: ConnectionStatus[] = [];
    const events: BackendEvent[] = [];
    client.onStatusChange((s) => statuses.push(s));
    client.onEvent((e) => events.push(e));

    expect(client.getStatus()).toBe('disconnected');
    expect(client.submitResearch('req-1', 'hello')).toBe(false);

    client.connect();
    expect(client.getStatus()).toBe('connecting');
    sockets[0].triggerOpen();
    expect(client.getStatus()).toBe('connected');

    expect(client.submitResearch('req-1', 'hello', 'voice')).toBe(true);
    expect(client.saveHighlight('req-1', 's1')).toBe(true);
    expect(client.addNote('req-1', 's1', 'Check section 2', 'h1')).toBe(true);
    expect(client.nextSource('req-1')).toBe(true);
    expect(client.skipSource('req-1')).toBe(true);
    expect(client.stopResearch('req-1')).toBe(true);
    expect(client.requestState('req-1')).toBe(true);

    expect(sockets[0].sent).toHaveLength(7);
    expect(JSON.parse(sockets[0].sent[0])).toEqual({
      type: 'submit_research',
      commandId: expect.any(String),
      payload: { requestId: 'req-1', query: 'hello', mode: 'voice' },
    });
    expect(JSON.parse(sockets[0].sent[1])).toEqual({
      type: 'save_highlight',
      commandId: expect.any(String),
      payload: { requestId: 'req-1', sourceId: 's1' },
    });
    expect(JSON.parse(sockets[0].sent[2])).toEqual({
      type: 'add_note',
      commandId: expect.any(String),
      payload: { requestId: 'req-1', sourceId: 's1', text: 'Check section 2', highlightId: 'h1' },
    });
    expect(JSON.parse(sockets[0].sent[3])).toEqual({
      type: 'next_source',
      commandId: expect.any(String),
      payload: { requestId: 'req-1' },
    });
    expect(JSON.parse(sockets[0].sent[4])).toEqual({
      type: 'skip_source',
      commandId: expect.any(String),
      payload: { requestId: 'req-1' },
    });
    expect(JSON.parse(sockets[0].sent[5])).toEqual({
      type: 'stop_research',
      commandId: expect.any(String),
      payload: { requestId: 'req-1' },
    });
    expect(JSON.parse(sockets[0].sent[6])).toEqual({
      type: 'request_state',
      payload: { requestId: 'req-1' },
    });

    sockets[0].triggerMessage(
      JSON.stringify({
        type: 'research.cancelled',
        payload: { requestId: 'req-1', timestamp: '2026-12-01T12:00:00Z' },
      }),
    );
    expect(events).toHaveLength(1);
    expect(events[0].type).toBe('research.cancelled');

    sockets[0].triggerMessage(
      JSON.stringify({
        type: 'research.stopped',
        payload: { requestId: 'req-1', timestamp: '2026-12-01T12:00:01Z' },
      }),
    );
    expect(events).toHaveLength(2);
    expect(events[1].type).toBe('research.cancelled');

    client.disconnect();
    expect(client.getStatus()).toBe('disconnected');
    expect(statuses).toEqual(['connecting', 'connected', 'disconnected']);
  });

  it('uses bounded reconnect backoff and settles to disconnected when backend is absent', () => {
    const sockets: MockWebSocket[] = [];
    const client = new ResearchClient({
      baseReconnectDelayMs: 1000,
      maxReconnectDelayMs: 4000,
      maxReconnectAttempts: 2,
      createWebSocket: () => {
        const ws = new MockWebSocket();
        sockets.push(ws);
        return ws;
      },
    });

    client.connect();
    expect(sockets).toHaveLength(1);
    sockets[0].triggerClose();
    expect(client.getStatus()).toBe('reconnecting');

    vi.advanceTimersByTime(1000);
    expect(sockets).toHaveLength(2);
    sockets[1].triggerClose();
    expect(client.getStatus()).toBe('reconnecting');

    vi.advanceTimersByTime(2000);
    expect(sockets).toHaveLength(3);
    sockets[2].triggerClose();
    expect(client.getStatus()).toBe('disconnected');
  });

  it('keeps connect() idempotent when connecting, connected, or reconnecting', () => {
    const sockets: MockWebSocket[] = [];
    const client = new ResearchClient({
      baseReconnectDelayMs: 1000,
      maxReconnectAttempts: 2,
      createWebSocket: () => {
        const ws = new MockWebSocket();
        sockets.push(ws);
        return ws;
      },
    });

    // Connecting state -> duplicate connect() is a no-op
    client.connect();
    expect(client.getStatus()).toBe('connecting');
    client.connect();
    expect(sockets).toHaveLength(1);

    // Connected state -> duplicate connect() is a no-op
    sockets[0].triggerOpen();
    expect(client.getStatus()).toBe('connected');
    client.connect();
    expect(sockets).toHaveLength(1);

    // Reconnecting (waiting for timer) -> duplicate connect() is a no-op
    sockets[0].triggerClose();
    expect(client.getStatus()).toBe('reconnecting');
    client.connect();
    expect(sockets).toHaveLength(1);

    // Reconnecting (timer fired, socket in flight) -> duplicate connect() is a no-op
    vi.advanceTimersByTime(1000);
    expect(sockets).toHaveLength(2);
    expect(client.getStatus()).toBe('reconnecting');
    client.connect();
    expect(sockets).toHaveLength(2);
  });

  it('sets Backend unavailable error when reconnect attempts are exhausted', () => {
    const sockets: MockWebSocket[] = [];
    const statusUpdates: Array<{ status: ConnectionStatus; error: string | null }> = [];
    const client = new ResearchClient({
      baseReconnectDelayMs: 500,
      maxReconnectAttempts: 1,
      createWebSocket: () => {
        const ws = new MockWebSocket();
        sockets.push(ws);
        return ws;
      },
    });
    client.onStatusChange((status, error) => {
      statusUpdates.push({ status, error });
    });

    client.connect();
    sockets[0].triggerClose();
    expect(client.getStatus()).toBe('reconnecting');

    vi.advanceTimersByTime(500);
    expect(sockets).toHaveLength(2);
    sockets[1].triggerClose();

    expect(client.getStatus()).toBe('disconnected');
    expect(statusUpdates[statusUpdates.length - 1]).toEqual({
      status: 'disconnected',
      error: 'Backend unavailable',
    });
  });

  it('serializes ping command when connected and returns false when disconnected', () => {
    const sockets: MockWebSocket[] = [];
    const client = new ResearchClient({
      createWebSocket: () => {
        const ws = new MockWebSocket();
        sockets.push(ws);
        return ws;
      },
    });

    expect(client.ping()).toBe(false);

    client.connect();
    expect(client.ping()).toBe(false);

    sockets[0].triggerOpen();
    expect(client.ping()).toBe(true);
    expect(sockets[0].sent).toHaveLength(1);
    expect(JSON.parse(sockets[0].sent[0])).toEqual({ type: 'ping', payload: {} });
  });

  it('appends ?token= when getAccessToken returns a token', async () => {
    const urls: string[] = [];
    const client = new ResearchClient({
      url: 'wss://dice.example/ws/research',
      getAccessToken: async () => 'jwt-abc-123',
      createWebSocket: (url) => {
        urls.push(url);
        return new MockWebSocket();
      },
    });

    client.connect();
    await vi.runAllTimersAsync();
    expect(urls).toEqual(['wss://dice.example/ws/research?token=jwt-abc-123']);
  });

  it('deduplicates and ignores out-of-order events per requestId using seq', () => {
    const sockets: MockWebSocket[] = [];
    const client = new ResearchClient({
      createWebSocket: () => {
        const ws = new MockWebSocket();
        sockets.push(ws);
        return ws;
      },
    });

    const events: BackendEvent[] = [];
    client.onEvent((e) => events.push(e));
    client.connect();
    sockets[0].triggerOpen();

    sockets[0].triggerMessage(
      JSON.stringify({
        type: 'research.submitted',
        seq: 1,
        payload: { requestId: 'req-1', query: 'q1', timestamp: '2026-12-01T12:00:00Z' },
      }),
    );
    // Duplicate seq=1 and out-of-order seq=0 should be ignored
    sockets[0].triggerMessage(
      JSON.stringify({
        type: 'sources.discovered',
        seq: 1,
        payload: { requestId: 'req-1', sources: [], timestamp: '2026-12-01T12:00:01Z' },
      }),
    );
    sockets[0].triggerMessage(
      JSON.stringify({
        type: 'sources.discovered',
        seq: 2,
        payload: { requestId: 'req-1', sources: [], timestamp: '2026-12-01T12:00:02Z' },
      }),
    );
    // Different requestId has its own seq counter
    sockets[0].triggerMessage(
      JSON.stringify({
        type: 'research.submitted',
        seq: 1,
        payload: { requestId: 'req-2', query: 'q2', timestamp: '2026-12-01T12:00:03Z' },
      }),
    );

    expect(events).toHaveLength(3);
    expect(client.getLastSeq('req-1')).toBe(2);
    expect(client.getLastSeq('req-2')).toBe(1);
  });

  it('automatically sends request_state with activeRequestId and lastSeq on reconnect', () => {
    const sockets: MockWebSocket[] = [];
    const client = new ResearchClient({
      baseReconnectDelayMs: 1000,
      maxReconnectAttempts: 2,
      random: () => 0,
      createWebSocket: () => {
        const ws = new MockWebSocket();
        sockets.push(ws);
        return ws;
      },
    });

    client.connect();
    sockets[0].triggerOpen();
    client.submitResearch('req-42', 'test query');
    sockets[0].triggerMessage(
      JSON.stringify({
        type: 'sources.discovered',
        seq: 5,
        payload: { requestId: 'req-42', sources: [], timestamp: '2026-12-01T12:00:00Z' },
      }),
    );

    sockets[0].triggerClose();
    vi.advanceTimersByTime(1000);
    expect(sockets).toHaveLength(2);
    sockets[1].triggerOpen();

    expect(sockets[1].sent).toHaveLength(1);
    expect(JSON.parse(sockets[1].sent[0])).toEqual({
      type: 'request_state',
      payload: { requestId: 'req-42', lastSeq: 5 },
    });
  });

  it('parses browser.* and command.ack events and sends browser_result', () => {
    const sockets: MockWebSocket[] = [];
    const client = new ResearchClient({
      createWebSocket: () => {
        const ws = new MockWebSocket();
        sockets.push(ws);
        return ws;
      },
    });
    const events: BackendEvent[] = [];
    client.onEvent((e) => events.push(e));

    client.connect();
    sockets[0].triggerOpen();

    sockets[0].triggerMessage(
      JSON.stringify({
        type: 'browser.open_source',
        seq: 3,
        payload: { requestId: 'req-1', commandId: 'cmd-9', url: 'https://example.com' },
      }),
    );
    sockets[0].triggerMessage(
      JSON.stringify({
        type: 'command.ack',
        payload: { commandId: 'cmd-1', commandType: 'submit_research', status: 'accepted' },
      }),
    );

    expect(events.map((e) => e.type)).toEqual(['browser.open_source', 'command.ack']);

    expect(
      client.sendBrowserResult({
        requestId: 'req-1',
        commandId: 'cmd-9',
        action: 'open_source',
        ok: true,
        data: { finalUrl: 'https://example.com/' },
      }),
    ).toBe(true);
    expect(JSON.parse(sockets[0].sent[0])).toEqual({
      type: 'browser_result',
      commandId: 'cmd-9',
      payload: {
        requestId: 'req-1',
        commandId: 'cmd-9',
        action: 'open_source',
        ok: true,
        data: { finalUrl: 'https://example.com/' },
      },
    });
  });

  it('schedules reconnect when createWebSocket throws in connect() (D18)', () => {
    let attempts = 0;
    const ws = new MockWebSocket();
    const client = new ResearchClient({
      baseReconnectDelayMs: 500,
      maxReconnectAttempts: 2,
      createWebSocket: () => {
        attempts += 1;
        if (attempts === 1) {
          throw new Error('ECONNREFUSED');
        }
        return ws;
      },
    });

    client.connect();
    expect(client.getStatus()).toBe('reconnecting');

    vi.advanceTimersByTime(500);
    expect(attempts).toBe(2);
    ws.triggerOpen();
    expect(client.getStatus()).toBe('connected');
  });
});

describe('desktop.ts safe fallbacks outside Tauri', () => {
  it('returns safe defaults when not running in Tauri', async () => {
    expect(isTauriRuntime()).toBe(false);
    await expect(getOrbPosition()).resolves.toEqual({ x: 0, y: 0 });
    await expect(isSidebarVisible()).resolves.toBe(false);
    await expect(getShortcutStatus()).resolves.toEqual({
      shortcut: 'Alt+Space',
      registered: false,
      error: null,
    });
    await expect(getSidecarStatus()).resolves.toEqual({
      ready: false,
      url: 'http://127.0.0.1:8765',
      token: '',
      managed: false,
      error: null,
    });
    const unlisten = await onVoiceToggle(() => {});
    expect(typeof unlisten).toBe('function');
    unlisten();
  });
});
