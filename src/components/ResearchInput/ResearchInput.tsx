import { useState, type FormEvent, type KeyboardEvent } from 'react';
import type { ConnectionStatus } from '../../types/dice';

export interface ResearchInputProps {
  connectionStatus: ConnectionStatus;
  connectionError?: string | null;
  isBusy: boolean;
  onSubmit: (query: string) => boolean;
}

export function ResearchInput({
  connectionStatus,
  connectionError,
  isBusy,
  onSubmit,
}: ResearchInputProps) {
  const [query, setQuery] = useState('');
  const [offlineNotice, setOfflineNotice] = useState(false);

  const isConnected = connectionStatus === 'connected';

  const handleSubmit = (event?: FormEvent) => {
    event?.preventDefault();
    const trimmed = query.trim();
    if (!trimmed) {
      return;
    }

    if (!isConnected) {
      setOfflineNotice(true);
      return;
    }

    const sent = onSubmit(trimmed);
    if (sent) {
      setQuery('');
      setOfflineNotice(false);
    }
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      handleSubmit();
    }
  };

  return (
    <section className="dice-section dice-input-section" aria-label="Research input">
      <form className="dice-input-form" onSubmit={handleSubmit}>
        <input
          type="text"
          className="dice-input-field"
          value={query}
          onChange={(e) => {
            setQuery(e.target.value);
            if (offlineNotice) setOfflineNotice(false);
          }}
          onKeyDown={handleKeyDown}
          placeholder="Ask DICE to research..."
          aria-label="Research query"
          disabled={isBusy}
        />
        <button
          type="submit"
          className="dice-input-submit"
          disabled={!query.trim() || isBusy}
          aria-label="Submit research query"
        >
          Ask
        </button>
      </form>
      {!isConnected && (
        <p
          className={`dice-input-hint${
            offlineNotice || connectionStatus === 'error' || connectionError
              ? ' dice-input-hint--alert'
              : ''
          }`}
          role="status"
        >
          {connectionStatus === 'error' || connectionError
            ? connectionError || 'Backend unavailable'
            : 'Research backend not connected. Start the local service to run queries.'}
        </p>
      )}
    </section>
  );
}
