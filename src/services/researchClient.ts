import type { BackendEvent, ClientCommand, ConnectionStatus } from '../types/dice';
import { DEFAULT_BACKEND_WS_URL, resolveBackendWsUrl } from './authClient';

export const DEFAULT_RESEARCH_WS_URL = DEFAULT_BACKEND_WS_URL;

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
  getAccessToken?: () => Promise<string | null> | string | null;
  random?: () => number;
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
  'browser.open_source',
  'browser.capture_selection',
  'browser.close',
  'command.ack',
  'pong',
  'error',
]);

const MUTATING_COMMAND_TYPES = new Set<ClientCommand['type']>([
  'submit_research',
  'save_highlight',
  'add_note',
  'next_source',
  'skip_source',
  'stop_research',
]);

const TERMINAL_EVENT_TYPES = new Set<BackendEvent['type']>([
  'research.completed',
  'research.failed',
  'research.cancelled',
]);

let commandCounter = 0;

function generateCommandId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  commandCounter += 1;
  return `cmd-${Date.now()}-${commandCounter}`;
}

function appendTokenToWsUrl(baseUrl: string, token: string | null): string {
  if (!token) {
    return baseUrl;
  }
  try {
    const parsed = new URL(baseUrl);
    parsed.searchParams.set('token', token);
    return parsed.toString();
  } catch {
    const sep = baseUrl.includes('?') ? '&' : '?';
    return `${baseUrl}${sep}token=${encodeURIComponent(token)}`;
  }
}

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

    const candidate = parsed as {
      type: unknown;
      payload: unknown;
      seq?: unknown;
      eventVersion?: unknown;
    };
    if ('eventVersion' in parsed && candidate.eventVersion !== 1) {
      return null;
    }

    if (
      typeof candidate.type !== 'string' ||
      typeof candidate.payload !== 'object' ||
      candidate.payload === null ||
      Array.isArray(candidate.payload)
    ) {
      return null;
    }

    if (candidate.type === 'research.stopped') {
      const mapped: BackendEvent = {
        type: 'research.cancelled',
        payload: candidate.payload as Extract<BackendEvent, { type: 'research.cancelled' }>['payload'],
      };
      if (typeof candidate.seq === 'number') {
        mapped.seq = candidate.seq;
      }
      return mapped;
    }

    if (!VALID_BACKEND_EVENT_TYPES.has(candidate.type as BackendEvent['type'])) {
      return null;
    }

    if (!isValidEventPayload(candidate.type as BackendEvent['type'], candidate.payload as Record<string, unknown>)) {
      return null;
    }

    return candidate as BackendEvent;
  } catch {
    return null;
  }
}

function isValidEventPayload(type: BackendEvent['type'], payload: Record<string, unknown>): boolean {
  switch (type) {
    case 'sources.discovered':
    case 'source.queue_ready':
      return Array.isArray(payload.sources);
    case 'source.active_changed':
    case 'source.reviewed':
    case 'source.skipped':
    case 'source.failed':
      return typeof payload.sourceId === 'string';
    case 'research.failed':
      return typeof payload.error === 'string';
    case 'error':
      return typeof payload.code === 'string' && typeof payload.message === 'string';
    default:
      return true;
  }
}

const WS_OPEN = 1;

export class ResearchClient {
  private readonly url: string;
  private readonly baseReconnectDelayMs: number;
  private readonly maxReconnectDelayMs: number;
  private readonly maxReconnectAttempts: number;
  private readonly createWebSocket: (url: string) => WebSocketLike;
  private readonly getAccessToken?: () => Promise<string | null> | string | null;
  private readonly random: () => number;

  private ws: WebSocketLike | null = null;
  private status: ConnectionStatus = 'disconnected';
  private reconnectAttempts = 0;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private manualDisconnect = false;
  private hasConnectedOnce = false;
  private connectEpoch = 0;

  private activeRequestId: string | null = null;
  private lastSeqByRequest = new Map<string, number>();

  private statusListeners = new Set<(status: ConnectionStatus, error: string | null) => void>();
  private eventListeners = new Set<(event: BackendEvent) => void>();

  constructor(options: ResearchClientOptions = {}) {
    this.url = options.url ?? resolveBackendWsUrl();
    this.baseReconnectDelayMs = options.baseReconnectDelayMs ?? 2000;
    this.maxReconnectDelayMs = options.maxReconnectDelayMs ?? 30000;
    this.maxReconnectAttempts = options.maxReconnectAttempts ?? 5;
    this.createWebSocket =
      options.createWebSocket ?? ((url: string) => new WebSocket(url) as unknown as WebSocketLike);
    this.getAccessToken = options.getAccessToken;
    this.random = options.random ?? Math.random;
  }

  getStatus(): ConnectionStatus {
    return this.status;
  }

  getActiveRequestId(): string | null {
    return this.activeRequestId;
  }

  getLastSeq(requestId: string): number | undefined {
    return this.lastSeqByRequest.get(requestId);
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
    const epoch = ++this.connectEpoch;
    this.setStatus(this.reconnectAttempts > 0 ? 'reconnecting' : 'connecting', null);

    if (!this.getAccessToken) {
      this.openSocket(this.url);
      return;
    }

    try {
      const tokenResult = this.getAccessToken();
      if (tokenResult && typeof (tokenResult as PromiseLike<string | null>).then === 'function') {
        void (tokenResult as Promise<string | null>)
          .then((token) => {
            if (this.manualDisconnect || this.connectEpoch !== epoch) {
              return;
            }
            this.openSocket(appendTokenToWsUrl(this.url, token));
          })
          .catch(() => {
            if (this.manualDisconnect || this.connectEpoch !== epoch) {
              return;
            }
            this.openSocket(this.url);
          });
      } else {
        this.openSocket(appendTokenToWsUrl(this.url, tokenResult as string | null));
      }
    } catch {
      this.openSocket(this.url);
    }
  }

  private openSocket(targetUrl: string): void {
    try {
      const ws = this.createWebSocket(targetUrl);
      this.ws = ws;

      ws.onopen = () => {
        const isReconnect = this.hasConnectedOnce || this.reconnectAttempts > 0;
        this.hasConnectedOnce = true;
        this.reconnectAttempts = 0;
        this.lastSeq = 0;
        this.setStatus('connected', null);
        if (isReconnect && this.activeRequestId) {
          this.requestState(this.activeRequestId, this.lastSeqByRequest.get(this.activeRequestId));
        }
      };

      ws.onmessage = (msg) => {
        if (typeof msg.data !== 'string') {
          return;
        }
        const event = parseBackendEvent(msg.data);
        if (!event) {
          return;
        }
        const payload = event.payload as { requestId?: unknown };
        const requestId = typeof payload.requestId === 'string' ? payload.requestId : null;

        if (requestId && typeof event.seq === 'number') {
          const prevSeq = this.lastSeqByRequest.get(requestId);
          if (prevSeq !== undefined && event.seq <= prevSeq) {
            return;
          }
          this.lastSeqByRequest.set(requestId, event.seq);
        }

        if (requestId) {
          if (TERMINAL_EVENT_TYPES.has(event.type)) {
            if (this.activeRequestId === requestId) {
              this.activeRequestId = null;
            }
          } else if (event.type !== 'error' && event.type !== 'command.ack') {
            this.activeRequestId = requestId;
          }
        }

        this.eventListeners.forEach((listener) => listener(event));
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
      if (!this.manualDisconnect) {
        this.scheduleReconnect();
      } else {
        this.setStatus('disconnected', 'Backend unavailable');
      }
    }
  }

  disconnect(): void {
    this.manualDisconnect = true;
    this.connectEpoch += 1;
    this.clearReconnectTimer();
    this.reconnectAttempts = 0;
    this.hasConnectedOnce = false;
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
    let outbound = command;
    if (MUTATING_COMMAND_TYPES.has(command.type)) {
      const mutating = command as Extract<
        ClientCommand,
        { type: 'submit_research' | 'save_highlight' | 'add_note' | 'next_source' | 'skip_source' | 'stop_research' }
      >;
      if (!mutating.commandId) {
        outbound = { ...mutating, commandId: generateCommandId() };
      }
    }
    this.ws.send(JSON.stringify(outbound));
    return true;
  }

  submitResearch(requestId: string, query: string, mode: 'voice' | 'text' = 'text'): boolean {
    this.activeRequestId = requestId;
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

  requestState(requestId?: string, lastSeq?: number): boolean {
    const payload: { requestId?: string; lastSeq?: number } = {};
    if (requestId) {
      payload.requestId = requestId;
    }
    if (typeof lastSeq === 'number') {
      payload.lastSeq = lastSeq;
    }
    return this.sendCommand({
      type: 'request_state',
      payload,
    });
  }

  sendBrowserResult(payload: {
    requestId: string;
    commandId: string;
    action: 'open_source' | 'capture_selection' | 'close';
    ok: boolean;
    data?: Record<string, unknown> | null;
    errorCode?: string | null;
    errorMessage?: string | null;
  }): boolean {
    return this.sendCommand({
      type: 'browser_result',
      commandId: payload.commandId,
      payload,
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

    const baseDelay = Math.min(
      this.baseReconnectDelayMs * Math.pow(2, this.reconnectAttempts),
      this.maxReconnectDelayMs,
    );
    const delay = Math.max(0, Math.round(baseDelay * (0.75 + 0.25 * this.random())));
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
