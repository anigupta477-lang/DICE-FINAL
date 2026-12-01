import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import { savedSessionToResearch } from '../../services/sessionsClient';
import type { SavedSessionDetail } from '../../types/dice';
import { SavedSessionsPanel, SavedSessionView } from './SavedSessions';

const detail: SavedSessionDetail = {
  id: 'req-1',
  requestId: 'req-1',
  query: '<script>alert(1)</script>',
  mode: 'text',
  state: 'completed',
  createdAt: '',
  updatedAt: '',
  activeSourceId: null,
  sources: [
    { id: 's1', url: 'https://a.example/x', title: 'Good', order: 0, status: 'reviewed' },
    { id: 's2', url: 'javascript:alert(1)', title: 'Evil', order: 1, status: 'reviewed' },
  ],
  highlights: [
    {
      id: 'h1',
      requestId: 'req-1',
      sourceId: 's1',
      sourceTitle: 'Good',
      sourceUrl: 'https://a.example/x',
      passage: '<img src=x onerror=alert(1)>',
      capturedAt: 't',
    },
  ],
  notes: [{ id: 'n1', requestId: 'req-1', sourceId: 's1', text: 'my <b>note</b>', createdAt: 't' }],
  citations: [{ id: 'c1', title: 'Cite', url: 'https://c.example' }],
  validationStatus: 'passed',
  validationNotes: null,
  validationPassed: true,
  validationIssues: [],
  synthesisDisabled: true,
  error: null,
};

describe('SavedSessionsPanel', () => {
  it('is collapsed by default and does not fetch or open sockets on render', () => {
    const fetchSpy = vi.fn();
    const wsSpy = vi.fn();
    vi.stubGlobal('fetch', fetchSpy);
    vi.stubGlobal('WebSocket', wsSpy);
    const html = renderToStaticMarkup(<SavedSessionsPanel onOpen={() => {}} />);
    vi.unstubAllGlobals();
    expect(html).toContain('Saved sessions');
    expect(html).toContain('aria-expanded="false"');
    expect(html).not.toContain('Refresh');
    expect(fetchSpy).not.toHaveBeenCalled();
    expect(wsSpy).not.toHaveBeenCalled();
  });
});

describe('SavedSessionView', () => {
  const html = renderToStaticMarkup(
    <SavedSessionView research={savedSessionToResearch(detail)} onBack={() => {}} />,
  );

  it('shows read-only content with a way back and no review or resume controls', () => {
    expect(html).toContain('read-only');
    expect(html).toContain('Back to live');
    expect(html).toContain('Good');
    expect(html).toContain('Cite');
    expect(html).toContain('Personal Notes');
    expect(html).not.toMatch(/Resume|Save Highlight|Next Source|Add Note|<input|<textarea/);
  });

  it('escapes saved text and links only http(s) urls', () => {
    expect(html).not.toContain('<script>');
    expect(html).not.toContain('<img');
    expect(html).not.toContain('<b>note');
    expect(html).toContain('&lt;img');
    expect(html).not.toContain('javascript:');
    expect(html).toContain('href="https://a.example/x"');
    expect(html).toContain('Evil');
  });
});
