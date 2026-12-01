import { describe, expect, it, vi } from 'vitest';
import { SidecarClient, SidecarClientError } from './sidecarClient';

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}

describe('SidecarClient', () => {
  it('uses status URL and passes X-Sidecar-Token header on open, capture, close, and health', async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    const fetchImpl = vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, init });
      if (url.endsWith('/health')) {
        return jsonResponse({ status: 'healthy', service: 'dice-browser-sidecar', browserActive: false });
      }
      if (url.endsWith('/browser/open')) {
        return jsonResponse({
          requestedUrl: 'https://example.com',
          finalUrl: 'https://example.com/',
          title: 'Example',
          statusCode: 200,
        });
      }
      if (url.endsWith('/browser/capture-selection')) {
        return jsonResponse({
          passage: 'Selected text',
          startOffset: 0,
          endOffset: 13,
          headingPath: ['Intro'],
        });
      }
      return jsonResponse({ closed: true });
    });

    const client = new SidecarClient({
      fetchImpl: fetchImpl as never,
      getStatus: async () => ({
        ready: true,
        url: 'http://127.0.0.1:8765/',
        token: 'sidecar-secret-token',
        managed: true,
        error: null,
      }),
    });

    const health = await client.checkHealth();
    expect(health.status).toBe('healthy');

    const opened = await client.openSource('https://example.com');
    expect(opened.title).toBe('Example');

    const captured = await client.captureSelection();
    expect(captured.passage).toBe('Selected text');

    const closed = await client.closeBrowser();
    expect(closed.closed).toBe(true);

    expect(calls).toHaveLength(4);
    expect(calls[1].url).toBe('http://127.0.0.1:8765/browser/open');
    expect(calls[1].init?.headers).toEqual({
      'Content-Type': 'application/json',
      'X-Sidecar-Token': 'sidecar-secret-token',
    });
  });

  it('parses structured FastAPI error responses into SidecarClientError', async () => {
    const fetchImpl = vi.fn(async () =>
      jsonResponse(
        { detail: { code: 'EMPTY_SELECTION', message: 'Please highlight text first.' } },
        422,
      ),
    );
    const client = new SidecarClient({
      baseUrl: 'http://127.0.0.1:8765',
      token: 'tok',
      fetchImpl: fetchImpl as never,
    });

    const err = await client.captureSelection().catch((e) => e);
    expect(err).toBeInstanceOf(SidecarClientError);
    expect(err.code).toBe('EMPTY_SELECTION');
    expect(err.message).toBe('Please highlight text first.');
    expect(err.status).toBe(422);
  });

  it('maps network errors to SIDECAR_UNAVAILABLE', async () => {
    const fetchImpl = vi.fn(async () => {
      throw new TypeError('Failed to fetch');
    });
    const client = new SidecarClient({
      baseUrl: 'http://127.0.0.1:8765',
      token: '',
      fetchImpl: fetchImpl as never,
    });

    await expect(client.openSource('https://example.com')).rejects.toMatchObject({
      code: 'SIDECAR_UNAVAILABLE',
      status: 503,
    });
  });
});
