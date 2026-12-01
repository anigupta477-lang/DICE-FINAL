import {
  createInitialResearchState,
  type ResearchProgressState,
  type SavedSessionDetail,
  type SavedSessionSummary,
} from '../types/dice';
import { getAccessToken, resolveBackendHttpUrl } from './authClient';

/** Read-only HTTP access to saved sessions. Never opens a WebSocket. */
export class SessionsClientError extends Error {
  public readonly code: string;
  public readonly status: number;

  constructor(code: string, message: string, status = 500) {
    super(message);
    this.name = 'SessionsClientError';
    this.code = code;
    this.status = status;
  }
}

export interface SessionsClientOptions {
  baseUrl?: string;
  fetchImpl?: typeof fetch;
  signal?: AbortSignal;
  getAccessToken?: () => Promise<string | null> | string | null;
}

/** Return the URL only when it is a valid http(s) URL, otherwise null. */
export function safeHttpUrl(url: unknown): string | null {
  if (typeof url !== 'string') return null;
  try {
    const parsed = new URL(url.trim());
    return parsed.protocol === 'http:' || parsed.protocol === 'https:' ? parsed.href : null;
  } catch {
    return null;
  }
}

async function getJson(path: string, opts: SessionsClientOptions): Promise<unknown> {
  const doFetch = opts.fetchImpl ?? fetch;
  const base = (opts.baseUrl ?? resolveBackendHttpUrl()).replace(/\/+$/, '');
  const token = await (opts.getAccessToken ?? getAccessToken)();
  const headers: Record<string, string> = {};
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }
  let response: Response;
  try {
    response = await doFetch(`${base}${path}`, {
      method: 'GET',
      signal: opts.signal,
      ...(token ? { headers } : {}),
    });
  } catch {
    throw new SessionsClientError(
      'SESSIONS_UNAVAILABLE',
      'Could not reach the DICE backend.',
      503,
    );
  }
  if (!response.ok) {
    let code = 'SESSIONS_ERROR';
    let message = 'Could not load saved sessions.';
    try {
      const body = (await response.json()) as { code?: unknown; message?: unknown };
      if (typeof body.code === 'string') code = body.code;
      if (typeof body.message === 'string') message = body.message;
    } catch {
      // keep generic message
    }
    throw new SessionsClientError(code, message, response.status);
  }
  try {
    return await response.json();
  } catch {
    throw new SessionsClientError('SESSIONS_BAD_RESPONSE', 'Unexpected response.', 502);
  }
}

export async function fetchSavedSessions(
  opts: SessionsClientOptions = {},
): Promise<SavedSessionSummary[]> {
  const body = (await getJson('/api/sessions', opts)) as { sessions?: unknown };
  if (!body || !Array.isArray(body.sessions)) {
    throw new SessionsClientError('SESSIONS_BAD_RESPONSE', 'Unexpected response.', 502);
  }
  return body.sessions.filter(
    (s): s is SavedSessionSummary =>
      !!s && typeof s === 'object' && typeof (s as { id?: unknown }).id === 'string',
  );
}

export async function fetchSavedSession(
  id: string,
  opts: SessionsClientOptions = {},
): Promise<SavedSessionDetail> {
  const body = (await getJson(`/api/sessions/${encodeURIComponent(id)}`, opts)) as
    | SavedSessionDetail
    | null;
  if (!body || typeof body !== 'object' || typeof body.id !== 'string') {
    throw new SessionsClientError('SESSIONS_BAD_RESPONSE', 'Unexpected response.', 502);
  }
  return body;
}

/**
 * Map a saved session to the read-only research view model. Unsafe (non-http/https) URLs are
 * blanked so neither the UI nor the Markdown export can emit them as links.
 */
export function savedSessionToResearch(detail: SavedSessionDetail): ResearchProgressState {
  const url = (u: unknown) => safeHttpUrl(u) ?? '';
  const sources = Array.isArray(detail.sources) ? detail.sources : [];
  return {
    ...createInitialResearchState(),
    requestId: detail.requestId ?? detail.id,
    query: detail.query ?? '',
    state: detail.state,
    totalSources: sources.length,
    processedSources: sources.filter((s) => s.status !== 'queued' && s.status !== 'reviewing')
      .length,
    activeSourceId: null,
    validationStatus: detail.validationStatus,
    validationNotes: detail.validationNotes ?? undefined,
    validationIssues: detail.validationIssues,
    validationPassed: detail.validationPassed ?? undefined,
    sources: sources.map((s) => ({ ...s, url: url(s.url) })),
    highlights: (detail.highlights ?? []).map((h) => ({ ...h, sourceUrl: url(h.sourceUrl) })),
    notes: detail.notes ?? [],
    citations: (detail.citations ?? []).map((c) => ({ ...c, url: url(c.url) })),
    errorMessage: detail.error,
    startedAt: detail.createdAt || null,
    updatedAt: detail.updatedAt || null,
  };
}
