import { describe, expect, it, vi } from 'vitest';
import {
  fetchSavedSession,
  fetchSavedSessions,
  safeHttpUrl,
  savedSessionToResearch,
  SessionsClientError,
} from './sessionsClient';
import { formatResearchMarkdown } from '../components/Sidebar/exportMarkdown';
import type { SavedSessionDetail } from '../types/dice';

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });

const detail: SavedSessionDetail = {
  id: 'req-1',
  requestId: 'req-1',
  query: 'Q',
  mode: 'text',
  state: 'completed',
  createdAt: '2026-01-01T00:00:00Z',
  updatedAt: '2026-01-02T00:00:00Z',
  activeSourceId: null,
  sources: [
    { id: 's1', url: 'https://a.example/x', title: 'A', order: 0, status: 'reviewed' },
    { id: 's2', url: 'javascript:alert(1)', title: 'Bad', order: 1, status: 'failed' },
  ],
  highlights: [
    {
      id: 'h1',
      requestId: 'req-1',
      sourceId: 's2',
      sourceTitle: 'Bad',
      sourceUrl: 'data:text/html,<script>1</script>',
      passage: '<img src=x onerror=alert(1)>',
      capturedAt: 't',
    },
  ],
  notes: [],
  citations: [{ id: 'c1', title: 'C', url: 'file:///etc/passwd' }],
  validationStatus: 'passed',
  validationNotes: null,
  validationPassed: true,
  validationIssues: [],
  synthesisDisabled: true,
  error: null,
};

describe('sessionsClient', () => {
  it('lists sessions with GET and no websocket', async () => {
    const fetchImpl = vi.fn(async () => json({ sessions: [{ id: 'a' }, 5, null] }));
    const wsSpy = vi.fn();
    vi.stubGlobal('WebSocket', wsSpy);
    const rows = await fetchSavedSessions({ baseUrl: 'http://x:1/', fetchImpl: fetchImpl as never });
    vi.unstubAllGlobals();
    expect(rows).toEqual([{ id: 'a' }]);
    expect(fetchImpl).toHaveBeenCalledWith(
      'http://x:1/api/sessions',
      expect.objectContaining({ method: 'GET' }),
    );
    expect(wsSpy).not.toHaveBeenCalled();
  });

  it('encodes the id and surfaces backend error codes', async () => {
    const fetchImpl = vi.fn(async (..._args: unknown[]) =>
      json({ code: 'SESSION_NOT_FOUND', message: 'Session not found.' }, 404),
    );
    const err = await fetchSavedSession('../x', { fetchImpl: fetchImpl as never }).catch((e) => e);
    expect(err).toBeInstanceOf(SessionsClientError);
    expect(err.code).toBe('SESSION_NOT_FOUND');
    expect(String(fetchImpl.mock.calls[0]![0])).toContain('/api/sessions/..%2Fx');
  });

  it('maps network failure and bad payloads to generic errors', async () => {
    const down = vi.fn(async () => {
      throw new TypeError('connect ECONNREFUSED /secret/path');
    });
    const e1 = await fetchSavedSessions({ fetchImpl: down as never }).catch((e) => e);
    expect(e1.code).toBe('SESSIONS_UNAVAILABLE');
    expect(e1.message).not.toContain('secret');
    const bad = vi.fn(async () => json({ nope: true }));
    const e2 = await fetchSavedSessions({ fetchImpl: bad as never }).catch((e) => e);
    expect(e2.code).toBe('SESSIONS_BAD_RESPONSE');
  });
});

describe('saved session view model', () => {
  it('only allows http and https urls', () => {
    expect(safeHttpUrl('https://a.example/x')).toBe('https://a.example/x');
    expect(safeHttpUrl('http://a.example')).toBe('http://a.example/');
    for (const bad of [
      'javascript:alert(1)',
      'data:text/html,x',
      'file:///etc/passwd',
      '//a.example',
      '',
      null,
      5,
    ]) {
      expect(safeHttpUrl(bad)).toBeNull();
    }
  });

  it('blanks unsafe urls so export cannot emit them', () => {
    const research = savedSessionToResearch(detail);
    expect(research.sources[0]!.url).toBe('https://a.example/x');
    expect(research.sources[1]!.url).toBe('');
    expect(research.highlights[0]!.sourceUrl).toBe('');
    expect(research.citations[0]!.url).toBe('');
    const md = formatResearchMarkdown(research);
    expect(md).not.toMatch(/javascript:|data:text|file:\/\//);
    expect(md).toContain('# DICE Research Record: Q');
  });
});
