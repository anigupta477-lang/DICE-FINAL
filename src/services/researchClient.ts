import type { BackendEvent, ClientCommand, ConnectionStatus } from '../types/dice';

export const DEFAULT_RESEARCH_WS_URL = 'ws://127.0.0.1:8000/ws/research';

export interface WebSocketLike {
  readonly readyState: number;
  send(data: string): void;
  close(code?: number, reason?: string): void;
  onopen: ((ev: unknown) => void) | null;
  onclose: ((ev: unknown) => void) | null;
  onerror: ((ev: unknown) => void) | null;
  onmessage: ((ev: { data: unknown }) => void) | null;
}

export interface ResearchClientOptions {
  url?: string;
  baseReconnectDelayMs?: number;
  maxReconnectDelayMs?: number;
  maxReconnectAttempts?: number;
  createWebSocket?: (url: string) => WebSocketLike;
}

const VALID_BACKEND_EVENT_TYPES = new Set<BackendEvent['type']>([
  'research.submitted',
  'sources.discovered',
  'source.queue_ready',
  'source.active_changed',
  'highlight.saved',
  'note.saved',
  'source.reviewed',
  'source.skipped',
  'source.failed',
  'gatekeeper.validation',
  'research.completed',
  'research.failed',
  'research.cancelled',
  'research.state',
  'agent.status',
  'pong',
  'error',
]);

export function parseBackendEvent(raw: string): BackendEvent | null {
  try {
    const parsed: unknown = JSON.parse(raw);
    if (
      typeof parsed !== 'object' ||
      parsed === null ||
      !('type' in parsed) ||
      !('payload' in parsed)
    ) {
      return null;
    }

    const candidate = parsed as { type: unknown; payload: unknown };
    if (typeof candidate.type !== 'string' || typeof candidate.payload !== 'object' || candidate.payload === null) {
      return null;
    }

    if (candidate.type === 'research.stopped') {
      return {
        type: 'research.cancelled',
        payload: candidate.payload,
      } as BackendEvent;
    }

    if (!VALID_BACKEND_EVENT_TYPES.has(candidate.type as BackendEvent['type'])) {
      return null;
    }

    return candidate as BackendEvent;
  } catch {
    return null;
  }
}

const WS_OPEN = 1;

export class ResearchClient {
  private readonly url: string;
  private readonly baseReconnectDelayMs: number;
  private readonly maxReconnectDelayMs: number;
  private readonly maxReconnectAttempts: number;
  private readonly createWebSocket: (url: string) => WebSocketLike;

  private ws: WebSocketLike | null = null;
  private status: ConnectionStatus = 'disconnected';
  private reconnectAttempts = 0;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private manualDisconnect = false;

  private statusListeners = new Set<(status: ConnectionStatus, error: string | null) => void>();
  private eventListeners = new Set<(event: BackendEvent) => void>();

  constructor(options: ResearchClientOptions = {}) {
    this.url = options.url ?? DEFAULT_RESEARCH_WS_URL;
    this.baseReconnectDelayMs = options.baseReconnectDelayMs ?? 2000;
    this.maxReconnectDelayMs = options.maxReconnectDelayMs ?? 30000;
    this.maxReconnectAttempts = options.maxReconnectAttempts ?? 5;
    this.createWebSocket =
      options.createWebSocket ?? ((url: string) => new WebSocket(url) as unknown as WebSocketLike);
  }

  getStatus(): ConnectionStatus {
    return this.status;
  }

  onStatusChange(
    listener: (status: ConnectionStatus, error: string | null) => void,
  ): () => void {
    this.statusListeners.add(listener);
    return () => {
      this.statusListeners.delete(listener);
    };
  }

  onEvent(listener: (event: BackendEvent) => void): () => void {
    this.eventListeners.add(listener);
    return () => {
      this.eventListeners.delete(listener);
    };
  }

  connect(): void {
    if (
      (this.ws &&
        (this.status === 'connected' ||
          this.status === 'connecting' ||
          this.status === 'reconnecting')) ||
      (this.status === 'reconnecting' && this.reconnectTimer !== null)
    ) {
      return;
    }

    this.manualDisconnect = false;
    this.clearReconnectTimer();
    this.setStatus(this.reconnectAttempts > 0 ? 'reconnecting' : 'connecting', null);

    try {
      const ws = this.createWebSocket(this.url);
      this.ws = ws;

      ws.onopen = () => {
        this.reconnectAttempts = 0;
        this.setStatus('connected', null);
      };

      ws.onmessage = (msg) => {
        if (typeof msg.data !== 'string') {
          return;
        }
        const event = parseBackendEvent(msg.data);
        if (event) {
          this.eventListeners.forEach((listener) => listener(event));
        }
      };

      ws.onerror = () => {
        // Error details are followed by onclose; keep status honest without spamming.
      };

      ws.onclose = () => {
        this.ws = null;
        if (this.manualDisconnect) {
          this.setStatus('disconnected', null);
          return;
        }
        this.scheduleReconnect();
      };
    } catch {
      this.ws = null;
      this.setStatus('disconnected', 'Backend unavailable');
    }
  }

  disconnect(): void {
    this.manualDisconnect = true;
    this.clearReconnectTimer();
    this.reconnectAttempts = 0;
    if (this.ws) {
      this.ws.onopen = null;
      this.ws.onmessage = null;
      this.ws.onerror = null;
      this.ws.onclose = null;
      try {
        this.ws.close(1000, 'Client disconnected');
      } catch {
        // Ignore close errors on already-closed sockets
      }
      this.ws = null;
    }
    this.setStatus('disconnected', null);
  }

  sendCommand(command: ClientCommand): boolean {
    if (!this.ws || this.ws.readyState !== WS_OPEN) {
      return false;
    }
    this.ws.send(JSON.stringify(command));
    return true;
  }

  submitResearch(requestId: string, query: string, mode: 'voice' | 'text' = 'text'): boolean {
    return this.sendCommand({
      type: 'submit_research',
      payload: { requestId, query, mode },
    });
  }

  saveHighlight(requestId: string, sourceId?: string): boolean {
    return this.sendCommand({
      type: 'save_highlight',
      payload: sourceId ? { requestId, sourceId } : { requestId },
    });
  }

  addNote(requestId: string, sourceId: string, text: string, highlightId?: string): boolean {
    return this.sendCommand({
      type: 'add_note',
      payload: highlightId
        ? { requestId, sourceId, text, highlightId }
        : { requestId, sourceId, text },
    });
  }

  nextSource(requestId: string): boolean {
    return this.sendCommand({
      type: 'next_source',
      payload: { requestId },
    });
  }

  skipSource(requestId: string): boolean {
    return this.sendCommand({
      type: 'skip_source',
      payload: { requestId },
    });
  }

  stopResearch(requestId: string): boolean {
    return this.sendCommand({
      type: 'stop_research',
      payload: { requestId },
    });
  }

  requestState(requestId?: string): boolean {
    return this.sendCommand({
      type: 'request_state',
      payload: requestId ? { requestId } : {},
    });
  }

  ping(): boolean {
    return this.sendCommand({ type: 'ping', payload: {} });
  }

  private scheduleReconnect(): void {
    if (this.reconnectAttempts >= this.maxReconnectAttempts) {
      this.setStatus('disconnected', 'Backend unavailable');
      return;
    }

    const delay = Math.min(
      this.baseReconnectDelayMs * Math.pow(2, this.reconnectAttempts),
      this.maxReconnectDelayMs,
    );
    this.reconnectAttempts += 1;
    this.setStatus('reconnecting', null);

    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      if (!this.manualDisconnect) {
        this.connect();
      }
    }, delay);
  }

  private clearReconnectTimer(): void {
    if (this.reconnectTimer !== null) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
  }

  private setStatus(status: ConnectionStatus, error: string | null): void {
    if (this.status === status && error === null) {
      return;
    }
    this.status = status;
    this.statusListeners.forEach((listener) => listener(status, error));
  }
}
