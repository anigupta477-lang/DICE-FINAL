import { describe, expect, it } from 'vitest';
import {
  createInitialDiceState,
  deriveOrbVisualState,
  reduceDiceState,
  type BackendEvent,
} from './dice';

describe('deriveOrbVisualState & reduceDiceState', () => {
  it('starts in idle state with disconnected backend', () => {
    const state = createInitialDiceState();
    expect(state.orbVisualState).toBe('idle');
    expect(state.connectionStatus).toBe('disconnected');
    expect(state.research.state).toBe('idle');
    expect(state.research.synthesisDisabled).toBe(true);
    expect(deriveOrbVisualState(state)).toBe('idle');
  });

  it('toggles listening state and prioritizes listening visual state', () => {
    let state = createInitialDiceState();
    state = reduceDiceState(state, { type: 'VOICE_TOGGLED' });
    expect(state.listening).toBe(true);
    expect(state.orbVisualState).toBe('listening');

    state = reduceDiceState(state, { type: 'VOICE_TOGGLED' });
    expect(state.listening).toBe(false);
    expect(state.orbVisualState).toBe('idle');
  });

  it('maps every ResearchState to the expected OrbVisualState', () => {
    const base = createInitialDiceState();

    expect(
      deriveOrbVisualState({ ...base, research: { ...base.research, state: 'discovering' } }),
    ).toBe('processing');
    expect(
      deriveOrbVisualState({ ...base, research: { ...base.research, state: 'awaiting_review' } }),
    ).toBe('review');
    expect(
      deriveOrbVisualState({ ...base, research: { ...base.research, state: 'reviewing' } }),
    ).toBe('review');
    expect(
      deriveOrbVisualState({ ...base, research: { ...base.research, state: 'completed' } }),
    ).toBe('completed');
    expect(
      deriveOrbVisualState({ ...base, research: { ...base.research, state: 'failed' } }),
    ).toBe('error');
    expect(
      deriveOrbVisualState({ ...base, research: { ...base.research, state: 'cancelled' } }),
    ).toBe('idle');
    expect(
      deriveOrbVisualState({
        ...base,
        connectionStatus: 'error',
        research: { ...base.research, state: 'cancelled' },
      }),
    ).toBe('error');
  });

  it('walks through the full human-in-the-loop research lifecycle cleanly', () => {
    let state = createInitialDiceState();

    // 1. research.submitted -> discovering / processing
    state = reduceDiceState(state, {
      type: 'BACKEND_EVENT',
      event: {
        type: 'research.submitted',
        payload: {
          requestId: 'req-1',
          query: 'How does Tauri v2 handle multi-window IPC?',
          timestamp: '2026-12-01T12:00:00Z',
        },
      },
    });
    expect(state.research.state).toBe('discovering');
    expect(state.orbVisualState).toBe('processing');

    // 2. sources.discovered
    state = reduceDiceState(state, {
      type: 'BACKEND_EVENT',
      event: {
        type: 'sources.discovered',
        payload: {
          requestId: 'req-1',
          sources: [
            {
              id: 's1',
              url: 'https://v2.tauri.app',
              title: 'Tauri v2 Docs',
              domain: 'v2.tauri.app',
              order: 0,
              status: 'queued',
            },
            {
              id: 's2',
              url: 'https://github.com/tauri-apps/tauri',
              title: 'Tauri Repo',
              domain: 'github.com',
              order: 1,
              status: 'queued',
            },
          ],
          timestamp: '2026-12-01T12:00:01Z',
        },
      },
    });
    expect(state.research.sources).toHaveLength(2);
    expect(state.research.totalSources).toBe(2);

    // 3. source.queue_ready -> awaiting_review / working
    state = reduceDiceState(state, {
      type: 'BACKEND_EVENT',
      event: {
        type: 'source.queue_ready',
        payload: {
          requestId: 'req-1',
          sources: state.research.sources,
          totalSources: 2,
          timestamp: '2026-12-01T12:00:02Z',
        },
      },
    });
    expect(state.research.state).toBe('awaiting_review');
    expect(state.orbVisualState).toBe('review');

    // 4. source.active_changed -> reviewing
    state = reduceDiceState(state, {
      type: 'BACKEND_EVENT',
      event: {
        type: 'source.active_changed',
        payload: {
          requestId: 'req-1',
          sourceId: 's1',
          url: 'https://v2.tauri.app',
          title: 'Tauri v2 Docs',
          domain: 'v2.tauri.app',
          index: 1,
          total: 2,
          status: 'reviewing',
          timestamp: '2026-12-01T12:00:03Z',
        },
      },
    });
    expect(state.research.state).toBe('reviewing');
    expect(state.research.activeSourceId).toBe('s1');
    expect(state.research.sources[0].status).toBe('reviewing');

    // 5. highlight.saved & note.saved
    state = reduceDiceState(state, {
      type: 'BACKEND_EVENT',
      event: {
        type: 'highlight.saved',
        payload: {
          requestId: 'req-1',
          highlight: {
            id: 'h1',
            requestId: 'req-1',
            sourceId: 's1',
            sourceTitle: 'Tauri v2 Docs',
            sourceUrl: 'https://v2.tauri.app',
            passage: 'Events can be emitted to specific windows using emitTo.',
            capturedAt: '2026-12-01T12:00:04Z',
          },
          timestamp: '2026-12-01T12:00:04Z',
        },
      },
    });
    state = reduceDiceState(state, {
      type: 'BACKEND_EVENT',
      event: {
        type: 'note.saved',
        payload: {
          requestId: 'req-1',
          note: {
            id: 'n1',
            requestId: 'req-1',
            sourceId: 's1',
            highlightId: 'h1',
            text: 'Use emitTo for targeted window updates.',
            createdAt: '2026-12-01T12:00:05Z',
          },
          timestamp: '2026-12-01T12:00:05Z',
        },
      },
    });
    expect(state.research.highlights).toHaveLength(1);
    expect(state.research.notes).toHaveLength(1);

    // 6. source.reviewed & source.skipped
    state = reduceDiceState(state, {
      type: 'BACKEND_EVENT',
      event: {
        type: 'source.reviewed',
        payload: { requestId: 'req-1', sourceId: 's1', timestamp: '2026-12-01T12:00:06Z' },
      },
    });
    state = reduceDiceState(state, {
      type: 'BACKEND_EVENT',
      event: {
        type: 'source.skipped',
        payload: { requestId: 'req-1', sourceId: 's2', timestamp: '2026-12-01T12:00:07Z' },
      },
    });
    expect(state.research.processedSources).toBe(2);
    expect(state.research.sources[0].status).toBe('reviewed');
    expect(state.research.sources[1].status).toBe('skipped');

    // 7. gatekeeper.validation
    state = reduceDiceState(state, {
      type: 'BACKEND_EVENT',
      event: {
        type: 'gatekeeper.validation',
        payload: {
          requestId: 'req-1',
          status: 'passed',
          passed: true,
          notes: 'Deterministic evidence checks passed',
          timestamp: '2026-12-01T12:00:08Z',
        },
      },
    });
    expect(state.research.validationStatus).toBe('passed');
    expect(state.research.validationPassed).toBe(true);

    // 8. research.completed
    state = reduceDiceState(state, {
      type: 'BACKEND_EVENT',
      event: {
        type: 'research.completed',
        payload: {
          requestId: 'req-1',
          query: 'How does Tauri v2 handle multi-window IPC?',
          sources: state.research.sources,
          highlights: state.research.highlights,
          notes: state.research.notes,
          citations: [
            {
              id: 'c1',
              sourceId: 's1',
              title: 'Tauri v2 Docs',
              url: 'https://v2.tauri.app',
              domain: 'v2.tauri.app',
              quote: 'Events can be emitted to specific windows using emitTo.',
            },
          ],
          validationStatus: 'passed',
          validationNotes: 'Deterministic evidence checks passed',
          passed: true,
          synthesisDisabled: true,
          timestamp: '2026-12-01T12:00:09Z',
        },
      },
    });
    expect(state.research.state).toBe('completed');
    expect(state.orbVisualState).toBe('completed');
    expect(state.research.synthesisDisabled).toBe(true);
    expect(state.research.citations).toHaveLength(1);
  });

  it('handles cancellation, source failure, and research failure', () => {
    let state = createInitialDiceState();
    state = reduceDiceState(state, {
      type: 'LOCAL_SUBMIT_RESEARCH',
      requestId: 'req-2',
      query: 'Test query',
      timestamp: '2026-12-01T12:00:00Z',
    });
    expect(state.research.state).toBe('discovering');
    expect(state.orbVisualState).toBe('processing');

    state = reduceDiceState(state, {
      type: 'BACKEND_EVENT',
      event: {
        type: 'research.cancelled',
        payload: {
          requestId: 'req-2',
          reason: 'Stopped by user',
          timestamp: '2026-12-01T12:00:01Z',
        },
      },
    });
    expect(state.research.state).toBe('cancelled');
    expect(state.orbVisualState).toBe('idle');

    state = reduceDiceState(state, {
      type: 'BACKEND_EVENT',
      event: {
        type: 'research.failed',
        payload: {
          requestId: 'req-2',
          error: 'Browser failed to launch',
          timestamp: '2026-12-01T12:00:02Z',
        },
      },
    });
    expect(state.research.state).toBe('failed');
    expect(state.orbVisualState).toBe('error');
    expect(state.research.errorMessage).toBe('Browser failed to launch');
  });

  it('unlocks research state when stop_research returns JOB_NOT_ACTIVE', () => {
    let state = createInitialDiceState();
    state = reduceDiceState(state, {
      type: 'LOCAL_SUBMIT_RESEARCH',
      requestId: 'req-desync',
      query: 'Test query',
      timestamp: '2026-12-01T12:00:00Z',
    });
    expect(state.research.state).toBe('discovering');

    state = reduceDiceState(state, {
      type: 'BACKEND_EVENT',
      event: {
        type: 'error',
        payload: {
          code: 'JOB_NOT_ACTIVE',
          message: 'No active job found',
          requestId: 'req-desync',
          command: 'stop_research',
          timestamp: '2026-12-01T12:00:05Z',
        },
      },
    });
    expect(state.research.state).toBe('cancelled');
    expect(state.research.actionError).toBeNull();
    expect(state.orbVisualState).toBe('idle');
  });

  it('ignores old or unrelated requestId events without clobbering the active job', () => {
    let state = createInitialDiceState();

    const orphanEvent: BackendEvent = {
      type: 'highlight.saved',
      payload: {
        requestId: 'req-orphan',
        highlight: {
          id: 'h-orphan',
          requestId: 'req-orphan',
          sourceId: 's1',
          sourceTitle: 'Orphan',
          sourceUrl: 'https://example.com',
          passage: 'Orphan text',
          capturedAt: '2026-12-01T12:00:00Z',
        },
        timestamp: '2026-12-01T12:00:00Z',
      },
    };
    state = reduceDiceState(state, { type: 'BACKEND_EVENT', event: orphanEvent });
    expect(state.research.state).toBe('idle');
    expect(state.research.highlights).toHaveLength(0);

    state = reduceDiceState(state, {
      type: 'LOCAL_SUBMIT_RESEARCH',
      requestId: 'req-active',
      query: 'Active query',
      timestamp: '2026-12-01T12:01:00Z',
    });

    state = reduceDiceState(state, {
      type: 'BACKEND_EVENT',
      event: {
        type: 'research.failed',
        payload: {
          requestId: 'req-old',
          error: 'Old job failed',
          timestamp: '2026-12-01T12:01:01Z',
        },
      },
    });

    expect(state.research.requestId).toBe('req-active');
    expect(state.research.state).toBe('discovering');
    expect(state.research.errorMessage).toBeNull();
  });

  it('applies research.state idempotently without duplicating sources, highlights, or notes', () => {
    let state = createInitialDiceState();
    const stateEvent: BackendEvent = {
      type: 'research.state',
      payload: {
        requestId: 'req-sync',
        state: 'reviewing',
        query: 'Sync query',
        sources: [
          {
            id: 's1',
            url: 'https://example.com/1',
            title: 'Source 1',
            domain: 'example.com',
            order: 0,
            status: 'reviewing',
          },
          {
            id: 's1',
            url: 'https://example.com/1',
            title: 'Source 1',
            domain: 'example.com',
            order: 0,
            status: 'reviewing',
          },
        ],
        activeSourceId: 's1',
        highlights: [
          {
            id: 'h1',
            requestId: 'req-sync',
            sourceId: 's1',
            sourceTitle: 'Source 1',
            sourceUrl: 'https://example.com/1',
            passage: 'Verbatim quote',
            capturedAt: '2026-12-01T12:00:00Z',
          },
          {
            id: 'h1',
            requestId: 'req-sync',
            sourceId: 's1',
            sourceTitle: 'Source 1',
            sourceUrl: 'https://example.com/1',
            passage: 'Verbatim quote',
            capturedAt: '2026-12-01T12:00:00Z',
          },
        ],
        notes: [
          {
            id: 'n1',
            requestId: 'req-sync',
            sourceId: 's1',
            highlightId: 'h1',
            text: 'My note',
            createdAt: '2026-12-01T12:00:01Z',
          },
        ],
        citations: [],
        validationStatus: 'pending',
        synthesisDisabled: true,
        error: null,
        timestamp: '2026-12-01T12:00:02Z',
      },
    };

    state = reduceDiceState(state, { type: 'BACKEND_EVENT', event: stateEvent });
    state = reduceDiceState(state, { type: 'BACKEND_EVENT', event: stateEvent });

    expect(state.research.requestId).toBe('req-sync');
    expect(state.research.state).toBe('reviewing');
    expect(state.research.sources).toHaveLength(1);
    expect(state.research.highlights).toHaveLength(1);
    expect(state.research.notes).toHaveLength(1);
  });

  it('records inline actionError from error events for the active request', () => {
    let state = createInitialDiceState();
    state = reduceDiceState(state, {
      type: 'LOCAL_SUBMIT_RESEARCH',
      requestId: 'req-err',
      query: 'Test',
    });

    state = reduceDiceState(state, {
      type: 'BACKEND_EVENT',
      event: {
        type: 'error',
        payload: {
          code: 'EMPTY_SELECTION',
          message: 'Select text in the browser before saving a highlight.',
          requestId: 'req-err',
          command: 'save_highlight',
          timestamp: '2026-12-01T12:00:00Z',
        },
      },
    });
    expect(state.research.actionError).toBe(
      'Select text in the browser before saving a highlight.',
    );

    state = reduceDiceState(state, { type: 'CLEAR_ACTION_ERROR' });
    expect(state.research.actionError).toBeNull();
  });

  it('keeps research completed distinct from failed validationStatus and validationIssues', () => {
    let state = createInitialDiceState();
    state = reduceDiceState(state, {
      type: 'LOCAL_SUBMIT_RESEARCH',
      requestId: 'req-val',
      query: 'Validation separation',
    });

    state = reduceDiceState(state, {
      type: 'BACKEND_EVENT',
      event: {
        type: 'research.completed',
        payload: {
          requestId: 'req-val',
          query: 'Validation separation',
          sources: [],
          highlights: [],
          notes: [],
          citations: [],
          validationStatus: 'failed',
          validationNotes: 'Missing grounded evidence.',
          validationIssues: ['Duplicate source ID: src-1'],
          passed: false,
          synthesisDisabled: true,
          timestamp: '2026-12-01T12:01:00Z',
        },
      },
    });
    expect(state.research.state).toBe('completed');
    expect(state.research.validationPassed).toBe(false);
    expect(state.research.validationStatus).toBe('failed');
    expect(state.research.validationIssues).toEqual(['Duplicate source ID: src-1']);

    state = reduceDiceState(state, {
      type: 'BACKEND_EVENT',
      event: {
        type: 'research.state',
        payload: {
          requestId: 'req-val',
          query: 'Validation separation',
          state: 'completed',
          activeSourceId: null,
          sources: [],
          highlights: [],
          notes: [],
          citations: [],
          validationStatus: 'failed',
          validationNotes: 'Missing grounded evidence.',
          validationIssues: ['Highlight hl-1 requestId mismatch'],
          passed: false,
          synthesisDisabled: true,
          timestamp: '2026-12-01T12:02:00Z',
        },
      },
    });
    expect(state.research.state).toBe('completed');
    expect(state.research.validationPassed).toBe(false);
    expect(state.research.validationStatus).toBe('failed');
    expect(state.research.validationIssues).toEqual(['Highlight hl-1 requestId mismatch']);
  });

  it('D17: prioritizes connectionStatus error over active research states in deriveOrbVisualState', () => {
    const base = createInitialDiceState();
    for (const researchState of ['discovering', 'awaiting_review', 'reviewing', 'completed'] as const) {
      expect(
        deriveOrbVisualState({
          ...base,
          connectionStatus: 'error',
          research: { ...base.research, state: researchState },
        }),
      ).toBe('error');
    }
  });

  it('D03: does not overwrite terminal research state to cancelled on JOB_NOT_ACTIVE stop_research', () => {
    const base = createInitialDiceState();
    for (const terminalState of ['completed', 'failed', 'cancelled'] as const) {
      const state = {
        ...base,
        research: {
          ...base.research,
          requestId: 'req-term',
          state: terminalState,
        },
      };
      const next = reduceDiceState(state, {
        type: 'BACKEND_EVENT',
        event: {
          type: 'error',
          payload: {
            code: 'JOB_NOT_ACTIVE',
            command: 'stop_research',
            message: 'No active job',
            requestId: 'req-term',
            timestamp: '2026-12-01T12:05:00Z',
          },
        },
      });
      expect(next.research.state).toBe(terminalState);
    }
  });

  it('D02: ignores late active events and non-terminal research.state for the same terminal requestId', () => {
    const base = createInitialDiceState();
    const terminal = {
      ...base,
      research: {
        ...base.research,
        requestId: 'req-done',
        state: 'completed' as const,
      },
    };

    const lateEvents: BackendEvent[] = [
      {
        type: 'source.active_changed',
        payload: {
          requestId: 'req-done',
          sourceId: 's1',
          url: 'https://example.com',
          title: 'Ex',
          index: 1,
          total: 1,
          status: 'reviewing',
          timestamp: '2026-12-01T12:06:00Z',
        },
      },
      {
        type: 'agent.status',
        payload: {
          requestId: 'req-done',
          agentId: 'scout_swarm',
          label: 'Scout',
          status: 'running',
          detail: 'Late update',
          timestamp: '2026-12-01T12:06:01Z',
        },
      },
      {
        type: 'research.state',
        payload: {
          requestId: 'req-done',
          query: 'Late state',
          state: 'reviewing',
          activeSourceId: 's1',
          sources: [],
          highlights: [],
          notes: [],
          citations: [],
          validationStatus: 'pending',
          validationNotes: '',
          synthesisDisabled: true,
          timestamp: '2026-12-01T12:06:02Z',
        },
      },
    ];

    for (const event of lateEvents) {
      const next = reduceDiceState(terminal, { type: 'BACKEND_EVENT', event });
      expect(next).toBe(terminal);
    }
  });
});
