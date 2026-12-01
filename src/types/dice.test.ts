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

  it('walks through the full 9-event research lifecycle cleanly', () => {
    let state = createInitialDiceState();

    // 1. research.submitted -> processing
    const submitted: BackendEvent = {
      type: 'research.submitted',
      payload: {
        requestId: 'req-1',
        query: 'How does Tauri v2 handle multi-window IPC?',
        timestamp: '2026-12-01T12:00:00Z',
      },
    };
    state = reduceDiceState(state, { type: 'BACKEND_EVENT', event: submitted });
    expect(state.research.state).toBe('request_submitted');
    expect(state.orbVisualState).toBe('processing');

    // 2. agent.status -> working
    state = reduceDiceState(state, {
      type: 'BACKEND_EVENT',
      event: {
        type: 'agent.status',
        payload: {
          requestId: 'req-1',
          agentId: 'scout_swarm',
          label: 'Scout Swarm',
          status: 'running',
          detail: 'Searching documentation',
          timestamp: '2026-12-01T12:00:01Z',
        },
      },
    });
    expect(state.research.state).toBe('research_running');
    expect(state.orbVisualState).toBe('working');
    expect(state.agents.scout_swarm.status).toBe('running');
    expect(state.activityLog).toHaveLength(1);

    // 3. source.discovered
    state = reduceDiceState(state, {
      type: 'BACKEND_EVENT',
      event: {
        type: 'source.discovered',
        payload: {
          requestId: 'req-1',
          sources: [
            { id: 's1', url: 'https://v2.tauri.app', title: 'Tauri v2 Docs', domain: 'v2.tauri.app' },
            { id: 's2', url: 'https://github.com/tauri-apps/tauri', title: 'Tauri Repo' },
          ],
          timestamp: '2026-12-01T12:00:02Z',
        },
      },
    });
    expect(state.research.totalSources).toBe(2);
    expect(state.research.sources).toHaveLength(2);

    // 4. source.processing (sequential)
    state = reduceDiceState(state, {
      type: 'BACKEND_EVENT',
      event: {
        type: 'source.processing',
        payload: {
          requestId: 'req-1',
          sourceId: 's1',
          url: 'https://v2.tauri.app',
          title: 'Tauri v2 Docs',
          index: 1,
          total: 2,
          timestamp: '2026-12-01T12:00:03Z',
        },
      },
    });
    expect(state.research.state).toBe('source_processing');
    expect(state.research.activeSourceId).toBe('s1');
    expect(state.orbVisualState).toBe('working');

    // 5. source.completed
    state = reduceDiceState(state, {
      type: 'BACKEND_EVENT',
      event: {
        type: 'source.completed',
        payload: {
          requestId: 'req-1',
          sourceId: 's1',
          status: 'completed',
          snippet: 'Multi-window events use emit and listen.',
          timestamp: '2026-12-01T12:00:04Z',
        },
      },
    });
    expect(state.research.processedSources).toBe(1);
    expect(state.research.activeSourceId).toBeNull();

    // 6. synthesis.progress
    state = reduceDiceState(state, {
      type: 'BACKEND_EVENT',
      event: {
        type: 'synthesis.progress',
        payload: {
          requestId: 'req-1',
          progress: 65,
          step: 'Synthesizing findings',
          findings: [
            {
              id: 'f1',
              title: 'Event Relay',
              summary: 'Tauri v2 relays events across labeled windows.',
              sourceIds: ['s1'],
            },
          ],
          timestamp: '2026-12-01T12:00:05Z',
        },
      },
    });
    expect(state.research.state).toBe('synthesis_running');
    expect(state.research.synthesisProgress).toBe(65);
    expect(state.research.findings).toHaveLength(1);

    // 7. gatekeeper.validation
    state = reduceDiceState(state, {
      type: 'BACKEND_EVENT',
      event: {
        type: 'gatekeeper.validation',
        payload: {
          requestId: 'req-1',
          status: 'passed',
          notes: 'All citations verified',
          timestamp: '2026-12-01T12:00:06Z',
        },
      },
    });
    expect(state.research.state).toBe('validation_running');
    expect(state.research.validationStatus).toBe('passed');

    // 8. research.completed -> completed
    state = reduceDiceState(state, {
      type: 'BACKEND_EVENT',
      event: {
        type: 'research.completed',
        payload: {
          requestId: 'req-1',
          finalAnswer: 'Tauri v2 uses AppHandle::emit to broadcast events.',
          findings: state.research.findings,
          citations: [
            {
              id: 'c1',
              title: 'Tauri v2 Docs',
              url: 'https://v2.tauri.app',
              domain: 'v2.tauri.app',
            },
          ],
          timestamp: '2026-12-01T12:00:07Z',
        },
      },
    });
    expect(state.research.state).toBe('completed');
    expect(state.orbVisualState).toBe('completed');
    expect(state.research.synthesisProgress).toBe(100);
    expect(state.research.citations).toHaveLength(1);
  });

  it('handles stop, resume, and failure transitions', () => {
    let state = createInitialDiceState();
    state = reduceDiceState(state, {
      type: 'LOCAL_SUBMIT_RESEARCH',
      requestId: 'req-2',
      query: 'Test query',
      timestamp: '2026-12-01T12:00:00Z',
    });
    expect(state.orbVisualState).toBe('processing');

    // 9. stop & resume
    state = reduceDiceState(state, {
      type: 'BACKEND_EVENT',
      event: {
        type: 'research.stopped',
        payload: {
          requestId: 'req-2',
          reason: 'Paused by user',
          timestamp: '2026-12-01T12:00:01Z',
        },
      },
    });
    expect(state.research.state).toBe('interrupted');
    expect(state.orbVisualState).toBe('idle');

    state = reduceDiceState(state, {
      type: 'BACKEND_EVENT',
      event: {
        type: 'research.resumed',
        payload: {
          requestId: 'req-2',
          resumedState: 'synthesis_running',
          timestamp: '2026-12-01T12:00:02Z',
        },
      },
    });
    expect(state.research.state).toBe('synthesis_running');
    expect(state.orbVisualState).toBe('working');

    // failure -> error
    state = reduceDiceState(state, {
      type: 'BACKEND_EVENT',
      event: {
        type: 'research.failed',
        payload: {
          requestId: 'req-2',
          error: 'Timeout',
          timestamp: '2026-12-01T12:00:03Z',
        },
      },
    });
    expect(state.research.state).toBe('failed');
    expect(state.orbVisualState).toBe('error');
    expect(state.research.errorMessage).toBe('Timeout');
  });
});
