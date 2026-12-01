import { useCallback, useEffect, useRef, useState } from 'react';
import {
  fetchSavedSession,
  fetchSavedSessions,
  safeHttpUrl,
  savedSessionToResearch,
} from '../../services/sessionsClient';
import type {
  ResearchProgressState,
  ResearchState,
  SavedSessionSummary,
  SourceStatus,
} from '../../types/dice';

const STATE_LABELS: Record<ResearchState, string> = {
  idle: 'Idle',
  discovering: 'Discovering',
  awaiting_review: 'Ready to Review',
  reviewing: 'Reviewing',
  completed: 'Completed',
  failed: 'Failed',
  cancelled: 'Cancelled',
};

const SOURCE_STATUS_LABELS: Record<SourceStatus, string> = {
  queued: 'Queued',
  reviewing: 'Reviewing',
  reviewed: 'Reviewed',
  skipped: 'Skipped',
  failed: 'Failed',
};

export function formatSavedTime(iso: string): string {
  if (!iso) return '';
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleString();
}

/** Link only for http(s) URLs; anything else renders as plain text. */
function SafeLink({ url, children }: { url: string; children: string }) {
  const href = safeHttpUrl(url);
  if (!href) return <span>{children}</span>;
  return (
    <a href={href} target="_blank" rel="noreferrer noopener" title={href}>
      {children}
    </a>
  );
}

interface SavedSessionsPanelProps {
  onOpen: (research: ResearchProgressState) => void;
  /** Id currently shown, if any. */
  openId?: string | null;
}

export function SavedSessionsPanel({ onOpen, openId }: SavedSessionsPanelProps) {
  const [expanded, setExpanded] = useState(false);
  const [sessions, setSessions] = useState<SavedSessionSummary[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [opening, setOpening] = useState<string | null>(null);
  const listSeq = useRef(0);
  const openSeq = useRef(0);

  const load = useCallback(async () => {
    const seq = ++listSeq.current;
    setLoading(true);
    setError(null);
    try {
      const rows = await fetchSavedSessions();
      if (seq === listSeq.current) setSessions(rows);
    } catch (e) {
      if (seq === listSeq.current) {
        setError(e instanceof Error ? e.message : 'Could not load saved sessions.');
      }
    } finally {
      if (seq === listSeq.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (expanded && sessions === null && !loading) void load();
  }, [expanded, sessions, loading, load]);

  const open = async (id: string) => {
    const seq = ++openSeq.current;
    setOpening(id);
    setError(null);
    try {
      const detail = await fetchSavedSession(id);
      if (seq === openSeq.current) onOpen(savedSessionToResearch(detail));
    } catch (e) {
      if (seq === openSeq.current) {
        setError(e instanceof Error ? e.message : 'Could not open session.');
      }
    } finally {
      if (seq === openSeq.current) setOpening(null);
    }
  };

  return (
    <section className="dice-section dice-saved" aria-label="Saved sessions">
      <button
        type="button"
        className="dice-saved-toggle"
        aria-expanded={expanded}
        onClick={() => setExpanded((v) => !v)}
      >
        <span className="dice-section-title">Saved sessions</span>
        <span aria-hidden="true">{expanded ? '−' : '+'}</span>
      </button>
      {expanded && (
        <div className="dice-saved-body">
          <div className="dice-saved-toolbar">
            <button
              type="button"
              className="dice-saved-refresh"
              disabled={loading}
              onClick={() => void load()}
            >
              {loading ? 'Loading…' : 'Refresh'}
            </button>
          </div>
          {error && (
            <div className="dice-inline-feedback" role="alert">
              {error}
            </div>
          )}
          {sessions !== null && sessions.length === 0 && !error && (
            <p className="dice-active-source-hint">No saved sessions yet.</p>
          )}
          {sessions !== null && sessions.length > 0 && (
            <ul className="dice-saved-list">
              {sessions.map((s) => (
                <li key={s.id}>
                  <button
                    type="button"
                    className={`dice-saved-item${openId === s.id ? ' dice-saved-item--open' : ''}`}
                    disabled={opening !== null}
                    onClick={() => void open(s.id)}
                    aria-label={`Open saved session: ${s.query || 'Untitled'}`}
                  >
                    <span className="dice-saved-query">{s.query || 'Untitled'}</span>
                    <span className="dice-saved-meta">
                      {STATE_LABELS[s.state] ?? s.state}
                      {formatSavedTime(s.updatedAt) ? ` · ${formatSavedTime(s.updatedAt)}` : ''}
                      {` · ${s.sourceCount}s ${s.highlightCount}q ${s.noteCount}n`}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </section>
  );
}

interface SavedSessionViewProps {
  research: ResearchProgressState;
  onBack: () => void;
}

/** Read-only presentation of a saved session. No review or note controls. */
export function SavedSessionView({ research, onBack }: SavedSessionViewProps) {
  const sourceById = new Map(research.sources.map((s) => [s.id, s]));
  return (
    <section className="dice-section dice-saved-view" aria-label="Saved session (read-only)">
      <div className="dice-section-header">
        <span className="dice-section-title">Saved session (read-only)</span>
        <button type="button" className="dice-saved-back" onClick={onBack}>
          Back to live
        </button>
      </div>
      <p className="dice-task-query" title={research.query || undefined}>
        {research.query || 'Untitled'}
      </p>
      <p className="dice-saved-meta">
        {STATE_LABELS[research.state] ?? research.state}
        {formatSavedTime(research.updatedAt ?? '')
          ? ` · ${formatSavedTime(research.updatedAt ?? '')}`
          : ''}
      </p>
      {research.errorMessage && (
        <div className="dice-finding-error" role="alert">
          {research.errorMessage}
        </div>
      )}

      <div className="dice-evidence-group">
        <span className="dice-evidence-label">Sources ({research.sources.length})</span>
        {research.sources.length === 0 ? (
          <p className="dice-active-source-hint">No sources saved.</p>
        ) : (
          <ul className="dice-evidence-list">
            {research.sources.map((s) => (
              <li key={s.id} className="dice-queue-item">
                <span className="dice-queue-num">{s.order + 1}</span>
                <div className="dice-queue-meta">
                  <span className="dice-queue-title">
                    <SafeLink url={s.url}>{s.title || s.url || s.id}</SafeLink>
                  </span>
                  <span className="dice-queue-domain">{s.domain || ''}</span>
                </div>
                <span className={`dice-source-status dice-source-status--${s.status}`}>
                  {SOURCE_STATUS_LABELS[s.status] ?? s.status}
                </span>
              </li>
            ))}
          </ul>
        )}
      </div>

      {research.highlights.length > 0 && (
        <div className="dice-evidence-group">
          <span className="dice-evidence-label">Verbatim Highlights</span>
          <ul className="dice-evidence-list">
            {research.highlights.map((h) => (
              <li key={h.id} className="dice-highlight-item">
                <blockquote className="dice-highlight-quote">“{h.passage}”</blockquote>
                <span className="dice-evidence-source">
                  <SafeLink url={h.sourceUrl}>{h.sourceTitle || h.sourceUrl || h.sourceId}</SafeLink>
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {research.notes.length > 0 && (
        <div className="dice-evidence-group">
          <span className="dice-evidence-label">Personal Notes (Not Quotes)</span>
          <ul className="dice-evidence-list">
            {research.notes.map((n) => {
              const src = sourceById.get(n.sourceId);
              return (
                <li key={n.id} className="dice-note-item">
                  <div className="dice-note-item-text">{n.text}</div>
                  <div className="dice-note-item-meta">
                    <span>{src ? src.title || src.url : n.sourceId}</span>
                    {n.highlightId && <span className="dice-note-linked">Linked to quote</span>}
                  </div>
                </li>
              );
            })}
          </ul>
        </div>
      )}

      {research.citations.length > 0 && (
        <div className="dice-evidence-group">
          <span className="dice-evidence-label">Citations</span>
          <ul className="dice-evidence-list">
            {research.citations.map((c) => (
              <li key={c.id} className="dice-note-item">
                <SafeLink url={c.url}>{c.title || c.url || c.id}</SafeLink>
                {c.quote && <div className="dice-note-item-meta">{c.quote}</div>}
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}
