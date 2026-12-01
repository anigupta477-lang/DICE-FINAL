import { useState, type FormEvent, type MouseEvent } from 'react';
import { useOrbState } from '../../hooks/useOrbState';
import { useSidebar } from '../../hooks/useSidebar';
import { isTauriRuntime } from '../../services/desktop';
import {
  ACTIVE_RESEARCH_STATES,
  type ConnectionStatus,
  type ResearchProgressState,
  type ResearchState,
  type SourceStatus,
  type VoiceState,
} from '../../types/dice';
import { ResearchInput } from '../ResearchInput/ResearchInput';
import { ResearchProgress } from '../ResearchProgress/ResearchProgress';
import { RamMonitor } from '../RamMonitor/RamMonitor';
import { SavedSessionsPanel, SavedSessionView } from './SavedSessions';
import { formatResearchMarkdown } from './exportMarkdown';
import './Sidebar.css';

const CONNECTION_LABELS: Record<ConnectionStatus, string> = {
  disconnected: 'Offline',
  connecting: 'Connecting',
  connected: 'Connected',
  reconnecting: 'Reconnecting',
  error: 'Unavailable',
};

const RESEARCH_STATE_LABELS: Record<ResearchState, string> = {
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
  reviewing: 'Currently Reviewing',
  reviewed: 'Reviewed',
  skipped: 'Skipped',
  failed: 'Failed',
};

const VOICE_STATE_LABELS: Record<VoiceState, string> = {
  idle: 'Voice Ready',
  listening: 'Listening',
  transcribing: 'Transcribing',
  thinking: 'Thinking',
  speaking: 'Speaking',
  error: 'Voice Error',
};

export function Sidebar() {
  const {
    state,
    voiceState,
    listening,
    toggleListening,
    stopSpeaking,
    clearVoiceError,
    submitResearch,
    saveHighlight,
    addNote,
    nextSource,
    skipSource,
    stopResearch,
    clearActionError,
  } = useOrbState({ role: 'sidebar' });
  const { isVisible, hide } = useSidebar();
  const [copied, setCopied] = useState(false);
  const [noteText, setNoteText] = useState('');
  const [linkedHighlightId, setLinkedHighlightId] = useState('');
  // Read-only reopened saved session; purely local, never touches the live research state.
  const [viewed, setViewed] = useState<ResearchProgressState | null>(null);

  const { connectionStatus, connectionError, shortcutStatus, research, voice } = state;
  const connectionBadgeLabel =
    connectionStatus === 'error' || (connectionStatus !== 'connected' && Boolean(connectionError))
      ? 'Unavailable'
      : CONNECTION_LABELS[connectionStatus];
  const connectionBadgeClass =
    connectionStatus === 'error' || (connectionStatus !== 'connected' && Boolean(connectionError))
      ? 'error'
      : connectionStatus;

  const isBusy = ACTIVE_RESEARCH_STATES.has(research.state);
  const isConnected = connectionStatus === 'connected';
  const canStop = isBusy && isConnected;
  const activeSource =
    research.sources.find((s) => s.id === research.activeSourceId) ?? null;
  const canReviewActions =
    isConnected &&
    (research.state === 'awaiting_review' || research.state === 'reviewing');

  const exportTarget = viewed ?? research;
  const hasResults =
    exportTarget.sources.length > 0 ||
    exportTarget.highlights.length > 0 ||
    exportTarget.notes.length > 0 ||
    exportTarget.citations.length > 0;

  // Outside Tauri (browser preview), keep card visible since native window visibility events don't fire.
  const cardVisible = !isTauriRuntime() || isVisible;

  const handleContextMenu = (event: MouseEvent<HTMLDivElement>) => {
    event.preventDefault();
  };

  const handleAddNote = (event: FormEvent) => {
    event.preventDefault();
    if (!activeSource) return;
    const trimmed = noteText.trim();
    if (!trimmed) return;
    const sent = addNote(activeSource.id, trimmed, linkedHighlightId || undefined);
    if (sent) {
      setNoteText('');
      setLinkedHighlightId('');
    }
  };

  const handleCopyResults = async () => {
    if (!hasResults) return;
    const text = formatResearchMarkdown(exportTarget);
    if (!text) return;

    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1600);
    } catch {
      // Clipboard may be unavailable in restricted contexts.
    }
  };

  const handleExportResults = () => {
    if (!hasResults) return;
    const markdown = formatResearchMarkdown(exportTarget);
    if (!markdown) return;

    const blob = new Blob([markdown], { type: 'text/markdown;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `dice-research-${exportTarget.requestId ?? 'export'}.md`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  };

  const validationBadgeLabel =
    research.validationStatus === 'passed'
      ? 'Evidence Validation: Passed'
      : research.validationStatus === 'failed'
        ? 'Evidence Validation: Failed'
        : research.validationStatus === 'flagged'
          ? 'Evidence Validation: Flagged'
          : research.validationStatus === 'running'
            ? 'Evidence Validation: Running'
            : 'Evidence Validation: Pending';

  const sourceHighlights = activeSource
    ? research.highlights.filter((h) => h.sourceId === activeSource.id)
    : [];

  return (
    <div className="dice-sidebar-stage" onContextMenu={handleContextMenu}>
      <aside
        className="dice-sidebar-card"
        data-visible={cardVisible ? 'true' : 'false'}
        aria-label="DICE Research Sidebar"
      >
        {/* 1. Header */}
        <header className="dice-sidebar-header">
          <div className="dice-brand">
            <span className="dice-pearl-emblem" aria-hidden="true" />
            <span className="dice-brand-title">DICE</span>
          </div>
          <div className="dice-header-controls">
            <span
              className={`dice-conn-badge dice-conn-badge--${connectionBadgeClass}`}
              title={connectionError ?? connectionBadgeLabel}
            >
              <span className="dice-conn-dot" aria-hidden="true" />
              {connectionBadgeLabel}
            </span>
            <button
              type="button"
              className="dice-close-btn"
              onClick={() => void hide()}
              aria-label="Close sidebar"
              title="Close"
            >
              ×
            </button>
          </div>
        </header>

        {/* 2. Input */}
        <ResearchInput
          connectionStatus={connectionStatus}
          connectionError={connectionError}
          isBusy={isBusy}
          onSubmit={(q) => submitResearch(q, 'text')}
        />

        {/* 3. Voice */}
        <section className="dice-section dice-voice-panel" aria-label="Voice activation">
          <div className="dice-voice-row">
            <button
              type="button"
              className={`dice-voice-btn dice-voice-btn--${voiceState}${listening ? ' dice-voice-btn--active' : ''}`}
              onClick={toggleListening}
              aria-pressed={listening}
            >
              <span className="dice-voice-dot" aria-hidden="true" />
              <span>{VOICE_STATE_LABELS[voiceState]}</span>
            </button>
            <div className="dice-voice-controls">
              {voiceState === 'speaking' && (
                <button
                  type="button"
                  className="dice-voice-stop-btn"
                  onClick={stopSpeaking}
                  aria-label="Stop speaking"
                >
                  Stop
                </button>
              )}
              <span
                className={`dice-shortcut-pill${
                  shortcutStatus.error ? ' dice-shortcut-pill--warn' : ''
                }`}
                title={shortcutStatus.error ?? `Push-to-talk: ${shortcutStatus.shortcut}`}
              >
                {shortcutStatus.shortcut}
              </span>
            </div>
          </div>

          {voice.transcript && (
            <p className="dice-voice-transcript" title={voice.transcript}>
              “{voice.transcript}”
            </p>
          )}

          {voice.lastResponse && voiceState !== 'listening' && voiceState !== 'transcribing' && (
            <p className="dice-voice-response" title={voice.lastResponse}>
              {voice.lastResponse}
            </p>
          )}

          {voice.errorMessage && (
            <div className="dice-inline-feedback" role="alert">
              <span>
                {voice.errorCode === 'VOICE_NOT_CONFIGURED'
                  ? 'Voice not configured: add ELEVENLABS_API_KEY and ELEVENLABS_VOICE_ID in backend/.env.'
                  : voice.errorMessage}
              </span>
              <button
                type="button"
                className="dice-inline-dismiss"
                onClick={clearVoiceError}
                aria-label="Dismiss voice error"
              >
                ×
              </button>
            </div>
          )}
        </section>

        <SavedSessionsPanel
          onOpen={(r) => setViewed(r)}
          openId={viewed?.requestId ?? null}
        />

        {viewed && (
          <div className="dice-workspace-scroll">
            <SavedSessionView research={viewed} onBack={() => setViewed(null)} />
          </div>
        )}

        {!viewed && (
          <>
        {/* 4. Active query & V1 status badges */}
        <section className="dice-section" aria-label="Active task">
          <div className="dice-section-header">
            <span className="dice-section-title">Active Research</span>
            <span className={`dice-state-pill dice-state-pill--${research.state}`}>
              {RESEARCH_STATE_LABELS[research.state]}
            </span>
          </div>
          <p
            className={`dice-task-query${!research.query ? ' dice-task-query--idle' : ''}`}
            title={research.query || undefined}
          >
            {research.query || 'No active research task'}
          </p>
          <div className="dice-policy-badges">
            <span className="dice-policy-badge dice-policy-badge--neutral">
              AI Synthesis: Disabled for V1
            </span>
            <span
              className={`dice-policy-badge dice-policy-badge--${research.validationStatus}`}
              title={research.validationNotes || undefined}
            >
              {validationBadgeLabel}
            </span>
          </div>
        </section>

        {/* 5. Progress & live counts */}
        <ResearchProgress research={research} />

        {/* 6. Scrollable review workspace (Source Queue + Active Source + Evidence & Notes) */}
        <div className="dice-workspace-scroll">
          {research.errorMessage && (
            <div className="dice-finding-error" role="alert">
              {research.errorMessage}
            </div>
          )}

          {research.state === 'completed' && (
            <div className="dice-completion-banner" role="status">
              <div className="dice-completion-statuses">
                <span className="dice-completion-title">Research: Completed</span>
                <span
                  className={`dice-policy-badge dice-policy-badge--${research.validationStatus}`}
                  title={research.validationNotes || undefined}
                >
                  Validation: {research.validationStatus === 'passed' ? 'Passed' : research.validationStatus === 'failed' ? 'Failed' : research.validationStatus}
                </span>
              </div>
              <span className="dice-completion-summary">
                {research.sources.filter((s) => s.status === 'reviewed').length} reviewed ·{' '}
                {research.sources.filter((s) => s.status === 'skipped').length} skipped ·{' '}
                {research.sources.filter((s) => s.status === 'failed').length} failed ·{' '}
                {research.highlights.length} highlights · {research.notes.length} notes
              </span>
              {research.validationNotes && (
                <span className="dice-completion-notes">{research.validationNotes}</span>
              )}
              {research.validationStatus === 'failed' &&
                research.validationIssues &&
                research.validationIssues.length > 0 && (
                  <ul className="dice-validation-issues" aria-label="Validation issues">
                    {research.validationIssues.map((issue, idx) => (
                      <li key={idx} className="dice-validation-issue-item">
                        {issue}
                      </li>
                    ))}
                  </ul>
                )}
              {research.sources.length > 0 && (
                <ul className="dice-completion-sources">
                  {research.sources.map((src) => {
                    const hlCount = research.highlights.filter((h) => h.sourceId === src.id).length;
                    const noteCount = research.notes.filter((n) => n.sourceId === src.id).length;
                    return (
                      <li key={src.id} className="dice-completion-source-row">
                        <a
                          href={src.url}
                          target="_blank"
                          rel="noreferrer"
                          className="dice-completion-source-link"
                          title={src.url}
                        >
                          {src.order + 1}. {src.title || src.domain || src.url}
                        </a>
                        <span className="dice-completion-source-counts">
                          {SOURCE_STATUS_LABELS[src.status]} · {hlCount}q / {noteCount}n
                        </span>
                      </li>
                    );
                  })}
                </ul>
              )}
            </div>
          )}

          {/* Source Queue (always visible during discovery and review) */}
          {(research.state === 'discovering' || research.sources.length > 0) && (
            <section className="dice-subcard" aria-label="Source queue">
              <div className="dice-section-header">
                <span className="dice-section-title">Source Queue</span>
                <span className="dice-findings-count">
                  {research.sources.length} / 6
                </span>
              </div>
              {research.sources.length === 0 ? (
                <p className="dice-active-source-hint">
                  Discovering candidate sources...
                </p>
              ) : (
                <ul className="dice-queue-list">
                  {research.sources.slice(0, 6).map((source) => {
                    const isActive = source.id === research.activeSourceId;
                    return (
                      <li
                        key={source.id}
                        className={`dice-queue-item${isActive ? ' dice-queue-item--active' : ''}`}
                      >
                        <span className="dice-queue-num">{source.order + 1}</span>
                        <div className="dice-queue-meta">
                          <span className="dice-queue-title" title={source.title}>
                            {source.title || source.url}
                          </span>
                          <span className="dice-queue-domain">
                            {source.domain || source.url}
                          </span>
                        </div>
                        <span className={`dice-source-status dice-source-status--${source.status}`}>
                          {SOURCE_STATUS_LABELS[source.status]}
                        </span>
                      </li>
                    );
                  })}
                </ul>
              )}
            </section>
          )}

          {/* Active Source panel + 3 primary actions + Notes input */}
          {(activeSource || research.state === 'awaiting_review' || research.state === 'reviewing') && (
            <section className="dice-subcard dice-active-source" aria-label="Active source review">
              <div className="dice-section-header">
                <span className="dice-section-title">Active Source</span>
                {activeSource && (
                  <span className={`dice-source-status dice-source-status--${activeSource.status}`}>
                    {SOURCE_STATUS_LABELS[activeSource.status]}
                  </span>
                )}
              </div>

              {activeSource ? (
                <div className="dice-active-source-info">
                  <div className="dice-active-source-title" title={activeSource.title}>
                    {activeSource.title || activeSource.url}
                  </div>
                  <div className="dice-active-source-url" title={activeSource.url}>
                    {activeSource.domain || activeSource.url}
                  </div>
                  {activeSource.error && (
                    <div className="dice-inline-feedback" role="alert">
                      {activeSource.error}
                    </div>
                  )}
                </div>
              ) : (
                <p className="dice-active-source-hint">
                  Click Next Source to open the next candidate in the browser.
                </p>
              )}

              {research.actionError && (
                <div className="dice-inline-feedback" role="alert">
                  <span>{research.actionError}</span>
                  <button
                    type="button"
                    className="dice-inline-dismiss"
                    onClick={clearActionError}
                    aria-label="Dismiss error"
                  >
                    ×
                  </button>
                </div>
              )}

              <div className="dice-review-actions">
                <button
                  type="button"
                  className="dice-review-btn dice-review-btn--primary"
                  disabled={!canReviewActions || !activeSource}
                  onClick={() => saveHighlight(activeSource?.id)}
                >
                  Save Highlight
                </button>
                <button
                  type="button"
                  className="dice-review-btn"
                  disabled={!canReviewActions}
                  onClick={() => nextSource()}
                >
                  Next Source
                </button>
                <button
                  type="button"
                  className="dice-review-btn"
                  disabled={!canReviewActions || !activeSource}
                  onClick={() => skipSource()}
                >
                  Skip Source
                </button>
              </div>

              {activeSource && (
                <form className="dice-note-form" onSubmit={handleAddNote}>
                  <input
                    type="text"
                    className="dice-note-input"
                    value={noteText}
                    onChange={(e) => setNoteText(e.target.value)}
                    placeholder="Add personal note for this source..."
                    aria-label="Personal note"
                    disabled={!canReviewActions}
                  />
                  {sourceHighlights.length > 0 && (
                    <select
                      className="dice-note-select"
                      value={linkedHighlightId}
                      onChange={(e) => setLinkedHighlightId(e.target.value)}
                      aria-label="Link note to saved highlight"
                      disabled={!canReviewActions}
                    >
                      <option value="">No linked highlight</option>
                      {sourceHighlights.map((h, idx) => (
                        <option key={h.id} value={h.id}>
                          Quote #{idx + 1}: {h.passage.slice(0, 36)}
                          {h.passage.length > 36 ? '...' : ''}
                        </option>
                      ))}
                    </select>
                  )}
                  <button
                    type="submit"
                    className="dice-note-submit"
                    disabled={!canReviewActions || !noteText.trim()}
                  >
                    Add Note
                  </button>
                </form>
              )}
            </section>
          )}

          {/* Saved Evidence (Verbatim Highlights) & Personal Notes (strictly separated) */}
          <section className="dice-subcard" aria-label="Saved evidence and notes">
            <div className="dice-section-header">
              <span className="dice-section-title">Saved Evidence &amp; Notes</span>
              <span className="dice-findings-count">
                {research.highlights.length} quotes · {research.notes.length} notes
              </span>
            </div>

            {research.highlights.length > 0 && (
              <div className="dice-evidence-group">
                <span className="dice-evidence-label">Verbatim Highlights</span>
                <ul className="dice-evidence-list">
                  {research.highlights.map((h) => (
                    <li key={h.id} className="dice-highlight-item">
                      <blockquote className="dice-highlight-quote">
                        “{h.passage}”
                      </blockquote>
                      <a
                        href={h.sourceUrl}
                        target="_blank"
                        rel="noreferrer"
                        className="dice-evidence-source"
                        title={h.sourceUrl}
                      >
                        {h.sourceTitle || h.sourceUrl}
                      </a>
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
                    const src = research.sources.find((s) => s.id === n.sourceId);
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

            {research.highlights.length === 0 && research.notes.length === 0 && (
              <div className="dice-findings-empty">
                {isBusy
                  ? 'Select text in the browser and click Save Highlight, or add a personal note.'
                  : 'No highlights or notes yet. Ask a question to begin.'}
              </div>
            )}
          </section>

          <RamMonitor visible={cardVisible} />
        </div>
          </>
        )}

        {/* 7. Actions */}
        <footer className="dice-actions-footer" aria-label="Research actions">
          <button
            type="button"
            className="dice-action-btn dice-action-btn--stop"
            disabled={!canStop}
            onClick={() => stopResearch()}
          >
            Stop
          </button>
          <button
            type="button"
            className="dice-action-btn"
            disabled={!hasResults}
            onClick={() => void handleCopyResults()}
          >
            {copied ? 'Copied' : 'Copy'}
          </button>
          <button
            type="button"
            className="dice-action-btn"
            disabled={!hasResults}
            onClick={handleExportResults}
          >
            Export
          </button>
        </footer>
      </aside>
    </div>
  );
}
