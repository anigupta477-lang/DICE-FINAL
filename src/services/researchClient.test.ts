import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  getOrbPosition,
  getShortcutStatus,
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

  it('rejects malformed JSON and unknown event types', () => {
    expect(parseBackendEvent('{bad json')).toBeNull();
    expect(parseBackendEvent(JSON.stringify({ type: 'unknown.event', payload: {} }))).toBeNull();
    expect(parseBackendEvent(JSON.stringify({ type: 'research.submitted' }))).toBeNull();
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
    expect(client.stopResearch('req-1')).toBe(true);
    expect(client.resumeResearch('req-1')).toBe(true);

    expect(sockets[0].sent).toHaveLength(3);
    expect(JSON.parse(sockets[0].sent[0])).toEqual({
      type: 'submit_research',
      payload: { requestId: 'req-1', query: 'hello', mode: 'voice' },
    });
    expect(JSON.parse(sockets[0].sent[1])).toEqual({
      type: 'stop_research',
      payload: { requestId: 'req-1' },
    });
    expect(JSON.parse(sockets[0].sent[2])).toEqual({
      type: 'resume_research',
      payload: { requestId: 'req-1' },
    });

    sockets[0].triggerMessage(
      JSON.stringify({
        type: 'research.stopped',
        payload: { requestId: 'req-1', timestamp: '2026-12-01T12:00:00Z' },
      }),
    );
    expect(events).toHaveLength(1);
    expect(events[0].type).toBe('research.stopped');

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
    const unlisten = await onVoiceToggle(() => {});
    expect(typeof unlisten).toBe('function');
    unlisten();
  });
});
