export type OrbVisualState =
  | 'idle'
  | 'listening'
  | 'processing'
  | 'working'
  | 'completed'
  | 'error';

export type ResearchState =
  | 'idle'
  | 'request_submitted'
  | 'research_running'
  | 'source_processing'
  | 'synthesis_running'
  | 'validation_running'
  | 'completed'
  | 'failed'
  | 'interrupted';

export type AgentId = 'scout_swarm' | 'synthesis' | 'gatekeeper';

export type AgentStatus =
  | 'idle'
  | 'running'
  | 'waiting'
  | 'completed'
  | 'error'
  | 'stopped';

export interface AgentActivityItem {
  id: string;
  agentId: AgentId;
  label: string;
  status: AgentStatus;
  detail?: string;
  timestamp: string;
}

export type SourceStatus =
  | 'queued'
  | 'processing'
  | 'completed'
  | 'failed'
  | 'skipped';

export interface SourceItem {
  id: string;
  url: string;
  title: string;
  domain?: string;
  status: SourceStatus;
  snippet?: string;
  order: number;
}

export interface FindingItem {
  id: string;
  title: string;
  summary: string;
  confidence?: number;
  sourceIds: string[];
}

export interface CitationItem {
  id: string;
  title: string;
  url: string;
  domain?: string;
  quote?: string;
}

export type ValidationStatus =
  | 'pending'
  | 'running'
  | 'passed'
  | 'flagged'
  | 'failed';

export interface ResearchProgressState {
  requestId: string | null;
  query: string;
  state: ResearchState;
  currentStep: string;
  totalSources: number;
  processedSources: number;
  activeSourceId: string | null;
  synthesisProgress: number;
  validationStatus: ValidationStatus;
  validationNotes?: string;
  sources: SourceItem[];
  findings: FindingItem[];
  citations: CitationItem[];
  finalAnswer: string | null;
  errorMessage: string | null;
  startedAt: string | null;
  updatedAt: string | null;
}

export interface ShortcutStatus {
  shortcut: string;
  registered: boolean;
  error: string | null;
}

export type ConnectionStatus =
  | 'disconnected'
  | 'connecting'
  | 'connected'
  | 'reconnecting'
  | 'error';

export interface DiceAppState {
  orbVisualState: OrbVisualState;
  listening: boolean;
  sidebarVisible: boolean;
  connectionStatus: ConnectionStatus;
  connectionError: string | null;
  shortcutStatus: ShortcutStatus;
  agents: Record<AgentId, AgentActivityItem>;
  activityLog: AgentActivityItem[];
  research: ResearchProgressState;
}

// ============================================================================
// WebSocket Event Contract (Client -> Backend & Backend -> Client)
// ============================================================================

export type ClientCommand =
  | {
      type: 'submit_research';
      payload: {
        requestId: string;
        query: string;
        mode?: 'voice' | 'text';
      };
    }
  | {
      type: 'stop_research';
      payload: {
        requestId: string;
      };
    }
  | {
      type: 'resume_research';
      payload: {
        requestId: string;
      };
    }
  | {
      type: 'ping';
    };

export type BackendEvent =
  | {
      type: 'research.submitted';
      payload: {
        requestId: string;
        query: string;
        timestamp: string;
      };
    }
  | {
      type: 'agent.status';
      payload: {
        requestId: string;
        agentId: AgentId;
        label: string;
        status: AgentStatus;
        detail?: string;
        timestamp: string;
      };
    }
  | {
      type: 'source.discovered';
      payload: {
        requestId: string;
        sources: Array<{
          id: string;
          url: string;
          title: string;
          domain?: string;
        }>;
        timestamp: string;
      };
    }
  | {
      type: 'source.processing';
      payload: {
        requestId: string;
        sourceId: string;
        url: string;
        title: string;
        index: number;
        total: number;
        timestamp: string;
      };
    }
  | {
      type: 'source.completed';
      payload: {
        requestId: string;
        sourceId: string;
        status: 'completed' | 'failed' | 'skipped';
        snippet?: string;
        timestamp: string;
      };
    }
  | {
      type: 'synthesis.progress';
      payload: {
        requestId: string;
        progress: number;
        step: string;
        findings?: FindingItem[];
        timestamp: string;
      };
    }
  | {
      type: 'gatekeeper.validation';
      payload: {
        requestId: string;
        status: ValidationStatus;
        notes?: string;
        timestamp: string;
      };
    }
  | {
      type: 'research.completed';
      payload: {
        requestId: string;
        finalAnswer: string;
        findings: FindingItem[];
        citations: CitationItem[];
        timestamp: string;
      };
    }
  | {
      type: 'research.failed';
      payload: {
        requestId: string;
        error: string;
        timestamp: string;
      };
    }
  | {
      type: 'research.stopped';
      payload: {
        requestId: string;
        reason?: string;
        timestamp: string;
      };
    }
  | {
      type: 'research.resumed';
      payload: {
        requestId: string;
        resumedState?: ResearchState;
        timestamp: string;
      };
    }
  | {
      type: 'pong';
      payload: {
        timestamp: string;
      };
    }
  | {
      type: 'error';
      payload: {
        code: string;
        message: string;
        requestId?: string;
        command?: string;
        timestamp: string;
      };
    };

// ============================================================================
// Actions & Pure State Reducer
// ============================================================================

export type DiceAction =
  | { type: 'VOICE_TOGGLED'; listening?: boolean }
  | { type: 'SET_LISTENING'; listening: boolean }
  | { type: 'SET_SIDEBAR_VISIBLE'; visible: boolean }
  | { type: 'SET_CONNECTION_STATUS'; status: ConnectionStatus; error?: string | null }
  | { type: 'SET_SHORTCUT_STATUS'; status: ShortcutStatus }
  | { type: 'LOCAL_SUBMIT_RESEARCH'; requestId: string; query: string; timestamp?: string }
  | { type: 'BACKEND_EVENT'; event: BackendEvent }
  | { type: 'SYNC_STATE'; state: DiceAppState }
  | { type: 'RESET_RESEARCH' };

export function createInitialAgents(timestamp = ''): Record<AgentId, AgentActivityItem> {
  return {
    scout_swarm: {
      id: 'agent-scout_swarm',
      agentId: 'scout_swarm',
      label: 'Scout Swarm',
      status: 'idle',
      timestamp,
    },
    synthesis: {
      id: 'agent-synthesis',
      agentId: 'synthesis',
      label: 'Synthesis',
      status: 'idle',
      timestamp,
    },
    gatekeeper: {
      id: 'agent-gatekeeper',
      agentId: 'gatekeeper',
      label: 'Gatekeeper',
      status: 'idle',
      timestamp,
    },
  };
}

export function createInitialResearchState(): ResearchProgressState {
  return {
    requestId: null,
    query: '',
    state: 'idle',
    currentStep: '',
    totalSources: 0,
    processedSources: 0,
    activeSourceId: null,
    synthesisProgress: 0,
    validationStatus: 'pending',
    sources: [],
    findings: [],
    citations: [],
    finalAnswer: null,
    errorMessage: null,
    startedAt: null,
    updatedAt: null,
  };
}

export function createInitialDiceState(): DiceAppState {
  return {
    orbVisualState: 'idle',
    listening: false,
    sidebarVisible: false,
    connectionStatus: 'disconnected',
    connectionError: null,
    shortcutStatus: {
      shortcut: 'Alt+Space',
      registered: false,
      error: null,
    },
    agents: createInitialAgents(),
    activityLog: [],
    research: createInitialResearchState(),
  };
}

/**
 * Purely derives the Orb's 6 visual states from the current application state.
 */
export function deriveOrbVisualState(state: DiceAppState): OrbVisualState {
  if (state.listening) {
    return 'listening';
  }

  switch (state.research.state) {
    case 'failed':
      return 'error';
    case 'request_submitted':
      return 'processing';
    case 'research_running':
    case 'source_processing':
    case 'synthesis_running':
    case 'validation_running':
      return 'working';
    case 'completed':
      return 'completed';
    case 'idle':
    case 'interrupted':
      return state.connectionStatus === 'error' ? 'error' : 'idle';
    default:
      return 'idle';
  }
}

function withDerivedOrb(state: DiceAppState): DiceAppState {
  const orbVisualState = deriveOrbVisualState(state);
  if (orbVisualState === state.orbVisualState) {
    return state;
  }
  return { ...state, orbVisualState };
}

function appendActivityLog(
  log: AgentActivityItem[],
  item: AgentActivityItem,
  maxItems = 50,
): AgentActivityItem[] {
  const next = [item, ...log];
  return next.length > maxItems ? next.slice(0, maxItems) : next;
}

function reduceBackendEvent(state: DiceAppState, event: BackendEvent): DiceAppState {
  if (event.type === 'pong' || event.type === 'error') {
    return state;
  }

  if (event.type === 'research.submitted') {
    const { requestId, query, timestamp } = event.payload;
    if (state.research.requestId === requestId && state.research.state !== 'idle') {
      return {
        ...state,
        research: {
          ...state.research,
          updatedAt: timestamp,
        },
      };
    }

    return withDerivedOrb({
      ...state,
      listening: false,
      agents: createInitialAgents(timestamp),
      activityLog: [],
      research: {
        ...createInitialResearchState(),
        requestId,
        query,
        state: 'request_submitted',
        currentStep: 'Request submitted',
        startedAt: timestamp,
        updatedAt: timestamp,
      },
    });
  }

  if (!state.research.requestId || event.payload.requestId !== state.research.requestId) {
    return state;
  }

  switch (event.type) {
    case 'agent.status': {
      const { agentId, label, status, detail, timestamp } = event.payload;
      const existing = state.agents[agentId];
      if (
        existing &&
        existing.status === status &&
        existing.detail === detail &&
        existing.timestamp === timestamp
      ) {
        return state;
      }

      const item: AgentActivityItem = {
        id: `${agentId}-${timestamp}-${state.activityLog.length}`,
        agentId,
        label,
        status,
        detail,
        timestamp,
      };
      const nextResearchState: ResearchState =
        state.research.state === 'request_submitted' && status === 'running'
          ? 'research_running'
          : state.research.state;

      return withDerivedOrb({
        ...state,
        agents: {
          ...state.agents,
          [agentId]: item,
        },
        activityLog: appendActivityLog(state.activityLog, item),
        research: {
          ...state.research,
          state: nextResearchState,
          currentStep: detail || `${label}: ${status}`,
          updatedAt: timestamp,
        },
      });
    }

    case 'source.discovered': {
      const { sources, timestamp } = event.payload;
      const existingIds = new Set(state.research.sources.map((s) => s.id));
      const newSources: SourceItem[] = sources
        .filter((s) => !existingIds.has(s.id))
        .map((s, idx) => ({
          id: s.id,
          url: s.url,
          title: s.title,
          domain: s.domain,
          status: 'queued',
          order: state.research.sources.length + idx,
        }));
      const merged = [...state.research.sources, ...newSources];

      return withDerivedOrb({
        ...state,
        research: {
          ...state.research,
          state: 'research_running',
          totalSources: merged.length,
          sources: merged,
          currentStep: `Discovered ${merged.length} sources`,
          updatedAt: timestamp,
        },
      });
    }

    case 'source.processing': {
      const { sourceId, title, index, total, timestamp } = event.payload;
      const sources = state.research.sources.map((s) =>
        s.id === sourceId ? { ...s, status: 'processing' as const } : s,
      );

      return withDerivedOrb({
        ...state,
        research: {
          ...state.research,
          state: 'source_processing',
          activeSourceId: sourceId,
          totalSources: Math.max(total, sources.length),
          sources,
          currentStep: `Reading source ${index} of ${total}: ${title}`,
          updatedAt: timestamp,
        },
      });
    }

    case 'source.completed': {
      const { sourceId, status, snippet, timestamp } = event.payload;
      const sources = state.research.sources.map((s) =>
        s.id === sourceId ? { ...s, status, snippet: snippet ?? s.snippet } : s,
      );
      const processedSources = sources.filter(
        (s) => s.status === 'completed' || s.status === 'failed' || s.status === 'skipped',
      ).length;

      return withDerivedOrb({
        ...state,
        research: {
          ...state.research,
          state: 'source_processing',
          activeSourceId:
            state.research.activeSourceId === sourceId ? null : state.research.activeSourceId,
          processedSources,
          sources,
          updatedAt: timestamp,
        },
      });
    }

    case 'synthesis.progress': {
      const { progress, step, findings, timestamp } = event.payload;
      return withDerivedOrb({
        ...state,
        research: {
          ...state.research,
          state: 'synthesis_running',
          synthesisProgress: Math.max(0, Math.min(100, progress)),
          currentStep: step,
          findings: findings ?? state.research.findings,
          updatedAt: timestamp,
        },
      });
    }

    case 'gatekeeper.validation': {
      const { status, notes, timestamp } = event.payload;
      return withDerivedOrb({
        ...state,
        research: {
          ...state.research,
          state: 'validation_running',
          validationStatus: status,
          validationNotes: notes,
          currentStep: notes || `Gatekeeper validation: ${status}`,
          updatedAt: timestamp,
        },
      });
    }

    case 'research.completed': {
      const { finalAnswer, findings, citations, timestamp } = event.payload;
      return withDerivedOrb({
        ...state,
        research: {
          ...state.research,
          state: 'completed',
          activeSourceId: null,
          synthesisProgress: 100,
          validationStatus:
            state.research.validationStatus === 'pending'
              ? 'passed'
              : state.research.validationStatus,
          finalAnswer,
          findings,
          citations,
          currentStep: 'Completed',
          updatedAt: timestamp,
        },
      });
    }

    case 'research.failed': {
      const { error, timestamp } = event.payload;
      return withDerivedOrb({
        ...state,
        research: {
          ...state.research,
          state: 'failed',
          activeSourceId: null,
          errorMessage: error,
          currentStep: 'Failed',
          updatedAt: timestamp,
        },
      });
    }

    case 'research.stopped': {
      const { reason, timestamp } = event.payload;
      return withDerivedOrb({
        ...state,
        research: {
          ...state.research,
          state: 'interrupted',
          activeSourceId: null,
          currentStep: reason ? `Stopped: ${reason}` : 'Stopped by user',
          updatedAt: timestamp,
        },
      });
    }

    case 'research.resumed': {
      const { resumedState, timestamp } = event.payload;
      const nextState: ResearchState =
        resumedState && resumedState !== 'idle' && resumedState !== 'interrupted'
          ? resumedState
          : 'research_running';
      return withDerivedOrb({
        ...state,
        research: {
          ...state.research,
          state: nextState,
          currentStep: 'Resumed',
          updatedAt: timestamp,
        },
      });
    }

    default:
      return state;
  }
}

export function reduceDiceState(state: DiceAppState, action: DiceAction): DiceAppState {
  switch (action.type) {
    case 'VOICE_TOGGLED': {
      const listening = action.listening ?? !state.listening;
      return withDerivedOrb({
        ...state,
        listening,
      });
    }

    case 'SET_LISTENING':
      return withDerivedOrb({
        ...state,
        listening: action.listening,
      });

    case 'SET_SIDEBAR_VISIBLE':
      return {
        ...state,
        sidebarVisible: action.visible,
      };

    case 'SET_CONNECTION_STATUS':
      return withDerivedOrb({
        ...state,
        connectionStatus: action.status,
        connectionError: action.error ?? (action.status === 'connected' ? null : state.connectionError),
      });

    case 'SET_SHORTCUT_STATUS':
      return {
        ...state,
        shortcutStatus: action.status,
      };

    case 'LOCAL_SUBMIT_RESEARCH': {
      const timestamp = action.timestamp ?? new Date().toISOString();
      return withDerivedOrb({
        ...state,
        listening: false,
        agents: createInitialAgents(timestamp),
        activityLog: [],
        research: {
          ...createInitialResearchState(),
          requestId: action.requestId,
          query: action.query,
          state: 'request_submitted',
          currentStep: 'Submitting request...',
          startedAt: timestamp,
          updatedAt: timestamp,
        },
      });
    }

    case 'BACKEND_EVENT':
      return reduceBackendEvent(state, action.event);

    case 'SYNC_STATE':
      return withDerivedOrb(action.state);

    case 'RESET_RESEARCH':
      return withDerivedOrb({
        ...state,
        agents: createInitialAgents(),
        activityLog: [],
        research: createInitialResearchState(),
      });

    default:
      return state;
  }
}
