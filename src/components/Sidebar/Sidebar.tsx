import { useState, type MouseEvent } from 'react';
import { useOrbState } from '../../hooks/useOrbState';
import { useSidebar } from '../../hooks/useSidebar';
import { isTauriRuntime } from '../../services/desktop';
import type { ConnectionStatus, ResearchProgressState, ResearchState } from '../../types/dice';
import { AgentActivity } from '../AgentActivity/AgentActivity';
import { ResearchInput } from '../ResearchInput/ResearchInput';
import { ResearchProgress } from '../ResearchProgress/ResearchProgress';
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
  request_submitted: 'Submitted',
  research_running: 'Running',
  source_processing: 'Reading',
  synthesis_running: 'Synthesizing',
  validation_running: 'Validating',
  completed: 'Completed',
  failed: 'Failed',
  interrupted: 'Stopped',
};

const ACTIVE_RESEARCH_STATES = new Set<ResearchState>([
  'request_submitted',
  'research_running',
  'source_processing',
  'synthesis_running',
  'validation_running',
]);

function formatResearchMarkdown(research: ResearchProgressState): string {
  const lines: string[] = [];
  lines.push(`# DICE Research${research.query ? `: ${research.query}` : ''}`);
  lines.push('');

  if (research.finalAnswer) {
    lines.push('## Summary');
    lines.push(research.finalAnswer);
    lines.push('');
  }

  if (research.findings.length > 0) {
    lines.push('## Findings');
    for (const finding of research.findings) {
      lines.push(`- **${finding.title}**: ${finding.summary}`);
    }
    lines.push('');
  }

  if (research.citations.length > 0) {
    lines.push('## Citations');
    for (const citation of research.citations) {
      lines.push(`- [${citation.title}](${citation.url})`);
    }
    lines.push('');
  }

  return lines.join('\n').trim();
}

export function Sidebar() {
  const {
    state,
    listening,
    toggleListening,
    submitResearch,
    stopResearch,
  } = useOrbState({ role: 'sidebar' });
  const { isVisible, hide } = useSidebar();
  const [copied, setCopied] = useState(false);

  const { connectionStatus, connectionError, shortcutStatus, agents, research } = state;
  const connectionBadgeLabel =
    connectionStatus === 'error' || (connectionStatus !== 'connected' && Boolean(connectionError))
      ? 'Unavailable'
      : CONNECTION_LABELS[connectionStatus];
  const connectionBadgeClass =
    connectionStatus === 'error' || (connectionStatus !== 'connected' && Boolean(connectionError))
      ? 'error'
      : connectionStatus;
  const isBusy = ACTIVE_RESEARCH_STATES.has(research.state);
  const canStop = isBusy && connectionStatus === 'connected';
  const hasResults =
    Boolean(research.finalAnswer) ||
    research.findings.length > 0 ||
    research.citations.length > 0;

  // Outside Tauri (browser preview), keep card visible since native window visibility events don't fire.
  const cardVisible = !isTauriRuntime() || isVisible;

  const handleContextMenu = (event: MouseEvent<HTMLDivElement>) => {
    event.preventDefault();
  };

  const handleCopyResults = async () => {
    if (!hasResults) return;
    const text = formatResearchMarkdown(research);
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
    const markdown = formatResearchMarkdown(research);
    if (!markdown) return;

    const blob = new Blob([markdown], { type: 'text/markdown;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `dice-research-${research.requestId ?? 'export'}.md`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  };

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
        <section className="dice-section dice-voice-row" aria-label="Voice activation">
          <button
            type="button"
            className={`dice-voice-btn${listening ? ' dice-voice-btn--active' : ''}`}
            onClick={toggleListening}
            aria-pressed={listening}
          >
            <span className="dice-voice-dot" aria-hidden="true" />
            <span>{listening ? 'Listening' : 'Voice Ready'}</span>
          </button>
          <span
            className={`dice-shortcut-pill${
              shortcutStatus.error ? ' dice-shortcut-pill--warn' : ''
            }`}
            title={shortcutStatus.error ?? `Global shortcut: ${shortcutStatus.shortcut}`}
          >
            {shortcutStatus.shortcut}
          </span>
        </section>

        {/* 4. Active task */}
        <section className="dice-section" aria-label="Active task">
          <div className="dice-section-header">
            <span className="dice-section-title">Active Task</span>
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
        </section>

        {/* 5. Agent activity */}
        <AgentActivity agents={agents} />

        {/* 6. Research progress */}
        <ResearchProgress research={research} />

        {/* 7. Findings (only internally scrollable region) */}
        <section className="dice-findings-section" aria-label="Findings and citations">
          <div className="dice-section-header">
            <span className="dice-section-title">Findings</span>
            {hasResults && (
              <span className="dice-findings-count">
                {research.findings.length}
              </span>
            )}
          </div>
          <div className="dice-findings-scroll">
            {research.errorMessage && (
              <div className="dice-finding-error" role="alert">
                {research.errorMessage}
              </div>
            )}

            {research.validationStatus !== 'pending' && (
              <div
                className={`dice-validation-banner dice-validation-banner--${research.validationStatus}`}
                role={
                  research.validationStatus === 'flagged' || research.validationStatus === 'failed'
                    ? 'status'
                    : undefined
                }
              >
                <span className="dice-validation-status">
                  Gatekeeper: {research.validationStatus}
                </span>
                {research.validationNotes && (
                  <span className="dice-validation-notes">{research.validationNotes}</span>
                )}
              </div>
            )}

            {research.finalAnswer && (
              <div className="dice-final-answer">{research.finalAnswer}</div>
            )}

            {research.findings.length > 0 && (
              <ul className="dice-findings-list">
                {research.findings.map((finding) => (
                  <li key={finding.id} className="dice-finding-item">
                    <div className="dice-finding-title">{finding.title}</div>
                    <div className="dice-finding-summary">{finding.summary}</div>
                  </li>
                ))}
              </ul>
            )}

            {research.citations.length > 0 && (
              <div className="dice-citations-block">
                <span className="dice-citations-label">Citations</span>
                <ul className="dice-citations-list">
                  {research.citations.map((citation) => (
                    <li key={citation.id} className="dice-citation-item">
                      <div className="dice-citation-row">
                        <a
                          href={citation.url}
                          target="_blank"
                          rel="noreferrer"
                          className="dice-citation-link"
                          title={citation.url}
                        >
                          {citation.title}
                        </a>
                        {citation.domain && (
                          <span className="dice-citation-domain">{citation.domain}</span>
                        )}
                      </div>
                      {citation.quote && (
                        <blockquote className="dice-citation-quote">
                          {citation.quote}
                        </blockquote>
                      )}
                    </li>
                  ))}
                </ul>
              </div>
            )}

            {!hasResults && !research.errorMessage && (
              <div className="dice-findings-empty">
                {isBusy
                  ? research.currentStep || 'Gathering findings...'
                  : 'No findings yet. Ask a question to begin.'}
              </div>
            )}
          </div>
        </section>

        {/* 8. Actions */}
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
            {copied ? 'Copied' : 'Copy results'}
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
