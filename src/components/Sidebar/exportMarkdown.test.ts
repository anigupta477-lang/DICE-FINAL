import { describe, expect, it } from 'vitest';
import { createInitialResearchState } from '../../types/dice';
import { formatResearchMarkdown } from './exportMarkdown';

describe('formatResearchMarkdown', () => {
  it('formats structured markdown with quotes and notes strictly separated and no fabricated AI answer', () => {
    const research = {
      ...createInitialResearchState(),
      requestId: 'req-export-1',
      query: 'WebSocket reconnection patterns',
      state: 'completed' as const,
      validationStatus: 'passed' as const,
      validationNotes: 'All highlights verified against discovered sources',
      validationPassed: true,
      sources: [
        {
          id: 's1',
          url: 'https://developer.mozilla.org/en-US/docs/Web/API/WebSocket',
          title: 'MDN WebSocket API',
          domain: 'developer.mozilla.org',
          order: 0,
          status: 'reviewed' as const,
        },
      ],
      highlights: [
        {
          id: 'h1',
          requestId: 'req-export-1',
          sourceId: 's1',
          sourceTitle: 'MDN WebSocket API',
          sourceUrl: 'https://developer.mozilla.org/en-US/docs/Web/API/WebSocket',
          passage: 'The WebSocket object provides the API for creating and managing a WebSocket connection.',
          capturedAt: '2026-12-01T12:00:00Z',
        },
      ],
      notes: [
        {
          id: 'n1',
          requestId: 'req-export-1',
          sourceId: 's1',
          highlightId: 'h1',
          text: 'Use exponential backoff with jitter on close.',
          createdAt: '2026-12-01T12:01:00Z',
        },
      ],
      citations: [
        {
          id: 'c1',
          sourceId: 's1',
          title: 'MDN WebSocket API',
          url: 'https://developer.mozilla.org/en-US/docs/Web/API/WebSocket',
          domain: 'developer.mozilla.org',
        },
      ],
    };

    const md = formatResearchMarkdown(research);

    expect(md).toContain('# DICE Research Record: WebSocket reconnection patterns');
    expect(md).toContain('- **AI Synthesis**: Disabled for V1');
    expect(md).toContain('- **Evidence Validation**: Passed');
    expect(md).toContain('## Sources');
    expect(md).toContain('1. [MDN WebSocket API](https://developer.mozilla.org/en-US/docs/Web/API/WebSocket) — Reviewed');
    expect(md).toContain('## Verbatim Quotations');
    expect(md).toContain('> The WebSocket object provides the API for creating and managing a WebSocket connection.');
    expect(md).toContain('## Personal Notes');
    expect(md).toContain('Use exponential backoff with jitter on close.');
    expect(md).not.toContain('## Summary');

    // Ensure Personal Notes section appears after Verbatim Quotations and never as a blockquote
    const quotesIdx = md.indexOf('## Verbatim Quotations');
    const notesIdx = md.indexOf('## Personal Notes');
    expect(quotesIdx).toBeGreaterThan(-1);
    expect(notesIdx).toBeGreaterThan(quotesIdx);
    const notesSection = md.slice(notesIdx);
    expect(notesSection).not.toContain('\n> ');
  });
});
