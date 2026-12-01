export type OrbVisualState =
  | 'idle'
  | 'listening'
  | 'processing'
  | 'working'
  | 'review'
  | 'speaking'
  | 'completed'
  | 'error';

export type VoiceState =
  | 'idle'
  | 'listening'
  | 'transcribing'
  | 'thinking'
  | 'speaking'
  | 'error';

export interface VoiceSessionState {
  state: VoiceState;
  transcript: string;
  lastCommand: string | null;
  lastResponse: string;
  errorCode: string | null;
  errorMessage: string | null;
  updatedAt: string | null;
}

export type ResearchState =
  | 'idle'
  | 'discovering'
  | 'awaiting_review'
  | 'reviewing'
  | 'completed'
  | 'failed'
  | 'cancelled';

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
  | 'reviewing'
  | 'reviewed'
  | 'skipped'
  | 'failed';

export interface SourceItem {
  id: string;
  url: string;
  title: string;
  domain?: string;
  order: number;
  status: SourceStatus;
  error?: string;
}

export interface HighlightItem {
  id: string;
  requestId: string;
  sourceId: string;
  sourceTitle: string;
  sourceUrl: string;
  passage: string;
  capturedAt: string;
}

export interface NoteItem {
  id: string;
  requestId: string;
  sourceId: string;
  highlightId?: string;
  text: string;
  createdAt: string;
}

export interface CitationItem {
  id: string;
  sourceId?: string;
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
  validationStatus: ValidationStatus;
  validationNotes?: string;
  validationIssues?: string[];
  validationPassed?: boolean;
  synthesisDisabled: true;
  sources: SourceItem[];
  highlights: HighlightItem[];
  notes: NoteItem[];
  citations: CitationItem[];
  errorMessage: string | null;
  actionError: string | null;
  startedAt: string | null;
  updatedAt: string | null;
}

/** Summary row from GET /api/sessions (read-only saved research). */
export interface SavedSessionSummary {
  id: string;
  query: string;
  state: ResearchState;
  createdAt: string;
  updatedAt: string;
  source: 'text' | 'voice';
  sourceCount: number;
  highlightCount: number;
  noteCount: number;
}

/** Full saved session from GET /api/sessions/{id}. */
export interface SavedSessionDetail {
  id: string;
  requestId: string;
  query: string;
  mode: 'text' | 'voice';
  state: ResearchState;
  createdAt: string;
  updatedAt: string;
  activeSourceId: string | null;
  sources: SourceItem[];
  highlights: HighlightItem[];
  notes: NoteItem[];
  citations: CitationItem[];
  validationStatus: ValidationStatus;
  validationNotes: string | null;
  validationPassed: boolean | null;
  validationIssues: string[];
  synthesisDisabled: true;
  error: string | null;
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
  voice: VoiceSessionState;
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
      commandId?: string;
      payload: {
        requestId: string;
        query: string;
        mode?: 'voice' | 'text';
      };
    }
  | {
      type: 'save_highlight';
      commandId?: string;
      payload: {
        requestId: string;
        sourceId?: string;
      };
    }
  | {
      type: 'add_note';
      commandId?: string;
      payload: {
        requestId: string;
        sourceId: string;
        text: string;
        highlightId?: string;
      };
    }
  | {
      type: 'next_source';
      commandId?: string;
      payload: {
        requestId: string;
        sourceId?: string;
      };
    }
  | {
      type: 'skip_source';
      commandId?: string;
      payload: {
        requestId: string;
        sourceId?: string;
      };
    }
  | {
      type: 'stop_research';
      commandId?: string;
      payload: {
        requestId: string;
      };
    }
  | {
      type: 'request_state';
      payload: {
        requestId?: string;
        lastSeq?: number;
      };
    }
  | {
      type: 'browser_result';
      commandId?: string;
      payload: {
        requestId: string;
        commandId: string;
        action: 'open_source' | 'capture_selection' | 'close';
        ok: boolean;
        data?: Record<string, unknown> | null;
        errorCode?: string | null;
        errorMessage?: string | null;
      };
    }
  | {
      type: 'ping';
      payload?: Record<string, never>;
    };

export type BackendEvent = (
  | {
      type: 'research.submitted';
      payload: {
        requestId: string;
        query: string;
        timestamp: string;
      };
    }
  | {
      type: 'sources.discovered';
      payload: {
        requestId: string;
        sources: SourceItem[];
        timestamp: string;
      };
    }
  | {
      type: 'source.queue_ready';
      payload: {
        requestId: string;
        sources: SourceItem[];
        totalSources: number;
        timestamp: string;
      };
    }
  | {
      type: 'source.active_changed';
      payload: {
        requestId: string;
        sourceId: string;
        url: string;
        title: string;
        domain?: string;
        index: number;
        total: number;
        status: SourceStatus;
        error?: string;
        timestamp: string;
      };
    }
  | {
      type: 'highlight.saved';
      payload: {
        requestId: string;
        highlight: HighlightItem;
        timestamp: string;
      };
    }
  | {
      type: 'note.saved';
      payload: {
        requestId: string;
        note: NoteItem;
        timestamp: string;
      };
    }
  | {
      type: 'source.reviewed';
      payload: {
        requestId: string;
        sourceId: string;
        timestamp: string;
      };
    }
  | {
      type: 'source.skipped';
      payload: {
        requestId: string;
        sourceId: string;
        timestamp: string;
      };
    }
  | {
      type: 'source.failed';
      payload: {
        requestId: string;
        sourceId: string;
        error: string;
        timestamp: string;
      };
    }
  | {
      type: 'gatekeeper.validation';
      payload: {
        requestId: string;
        status: ValidationStatus;
        passed: boolean;
        notes: string;
        issues?: string[];
        timestamp: string;
      };
    }
  | {
      type: 'research.completed';
      payload: {
        requestId: string;
        researchStatus?: ResearchState;
        query: string;
        sources: SourceItem[];
        highlights: HighlightItem[];
        notes: NoteItem[];
        citations: CitationItem[];
        validationStatus: 'passed' | 'failed';
        validationNotes: string;
        validationIssues?: string[];
        passed: boolean;
        synthesisDisabled: true;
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
      type: 'research.cancelled';
      payload: {
        requestId: string;
        reason?: string;
        timestamp: string;
      };
    }
  | {
      type: 'research.state';
      payload: {
        requestId: string;
        state: ResearchState;
        researchStatus?: ResearchState;
        query: string;
        sources: SourceItem[];
        activeSourceId: string | null;
        highlights: HighlightItem[];
        notes: NoteItem[];
        citations: CitationItem[];
        validationStatus: ValidationStatus;
        validationNotes?: string;
        validationIssues?: string[];
        passed?: boolean;
        synthesisDisabled: true;
        error?: string | null;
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
      type: 'browser.open_source';
      payload: {
        requestId: string;
        commandId: string;
        url: string;
        sourceId?: string;
        timestamp?: string;
      };
    }
  | {
      type: 'browser.capture_selection';
      payload: {
        requestId: string;
        commandId: string;
        sourceId?: string;
        timestamp?: string;
      };
    }
  | {
      type: 'browser.close';
      payload: {
        requestId: string;
        commandId?: string;
        timestamp?: string;
      };
    }
  | {
      type: 'command.ack';
      payload: {
        commandId: string;
        commandType?: string;
        requestId?: string;
        status?: string;
        timestamp?: string;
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
    }
) & { seq?: number };

// ============================================================================
// Actions & Pure State Reducer
// ============================================================================

export type DiceAction =
  | { type: 'VOICE_TOGGLED'; listening?: boolean }
  | { type: 'SET_LISTENING'; listening: boolean }
  | { type: 'SET_VOICE_STATE'; voiceState: VoiceState; timestamp?: string }
  | {
      type: 'SET_VOICE_TRANSCRIPT';
      transcript: string;
      lastCommand?: string | null;
      timestamp?: string;
    }
  | { type: 'SET_VOICE_RESPONSE'; response: string; timestamp?: string }
  | { type: 'SET_VOICE_ERROR'; code: string; message: string; timestamp?: string }
  | { type: 'CLEAR_VOICE_ERROR' }
  | { type: 'SET_SIDEBAR_VISIBLE'; visible: boolean }
  | { type: 'SET_CONNECTION_STATUS'; status: ConnectionStatus; error?: string | null }
  | { type: 'SET_SHORTCUT_STATUS'; status: ShortcutStatus }
  | { type: 'LOCAL_SUBMIT_RESEARCH'; requestId: string; query: string; timestamp?: string }
  | { type: 'CLEAR_ACTION_ERROR' }
  | { type: 'BACKEND_EVENT'; event: BackendEvent }
  | { type: 'SYNC_STATE'; state: DiceAppState }
  | { type: 'RESET_RESEARCH' };

export const ACTIVE_RESEARCH_STATES = new Set<ResearchState>([
  'discovering',
  'awaiting_review',
  'reviewing',
]);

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
      detail: 'Disabled for V1',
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
    validationStatus: 'pending',
    synthesisDisabled: true,
    sources: [],
    highlights: [],
    notes: [],
    citations: [],
    errorMessage: null,
    actionError: null,
    startedAt: null,
    updatedAt: null,
  };
}

export function createInitialVoiceState(): VoiceSessionState {
  return {
    state: 'idle',
    transcript: '',
    lastCommand: null,
    lastResponse: '',
    errorCode: null,
    errorMessage: null,
    updatedAt: null,
  };
}

export function createInitialDiceState(): DiceAppState {
  return {
    orbVisualState: 'idle',
    listening: false,
    voice: createInitialVoiceState(),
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
 * Purely derives the Orb's visual states from the current application state.
 */
export function deriveOrbVisualState(state: DiceAppState): OrbVisualState {
  if (state.listening || state.voice?.state === 'listening') {
    return 'listening';
  }
  if (state.voice?.state === 'speaking') {
    return 'speaking';
  }
  if (state.voice?.state === 'transcribing' || state.voice?.state === 'thinking') {
    return 'processing';
  }
  if (state.voice?.state === 'error') {
    return 'error';
  }
  if (state.connectionStatus === 'error') {
    return 'error';
  }

  switch (state.research.state) {
    case 'failed':
      return 'error';
    case 'discovering':
      return 'processing';
    case 'awaiting_review':
    case 'reviewing':
      return 'review';
    case 'completed':
      return 'completed';
    case 'idle':
    case 'cancelled':
      return 'idle';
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

function dedupeById<T extends { id: string }>(items: T[]): T[] {
  const map = new Map<string, T>();
  for (const item of items) {
    map.set(item.id, item);
  }
  return Array.from(map.values());
}

function mergeSources(existing: SourceItem[], incoming: SourceItem[]): SourceItem[] {
  const map = new Map<string, SourceItem>();
  for (const src of existing) {
    map.set(src.id, src);
  }
  for (const src of incoming) {
    const prev = map.get(src.id);
    map.set(src.id, prev ? { ...prev, ...src } : src);
  }
  return Array.from(map.values()).sort((a, b) => a.order - b.order);
}

function countProcessedSources(sources: SourceItem[]): number {
  return sources.filter(
    (s) => s.status === 'reviewed' || s.status === 'skipped' || s.status === 'failed',
  ).length;
}

const TERMINAL_RESEARCH_STATES = new Set<ResearchState>(['completed', 'failed', 'cancelled']);

function isTerminalResearchState(state: ResearchState): boolean {
  return TERMINAL_RESEARCH_STATES.has(state);
}

const LATE_ACTIVE_EVENTS = new Set<BackendEvent['type']>([
  'sources.discovered',
  'source.queue_ready',
  'source.active_changed',
  'highlight.saved',
  'note.saved',
  'source.reviewed',
  'source.skipped',
  'source.failed',
  'agent.status',
]);

function reduceBackendEvent(state: DiceAppState, event: BackendEvent): DiceAppState {
  if (event.type === 'pong') {
    return state;
  }

  if (event.type === 'error') {
    const { code, command, message, requestId, timestamp } = event.payload;
    if (requestId && state.research.requestId && requestId !== state.research.requestId) {
      return state;
    }
    if (code === 'JOB_NOT_ACTIVE' && command === 'stop_research') {
      if (isTerminalResearchState(state.research.state)) {
        return state;
      }
      return withDerivedOrb({
        ...state,
        research: {
          ...state.research,
          state: 'cancelled',
          activeSourceId: null,
          actionError: null,
          currentStep: 'Cancelled',
          updatedAt: timestamp,
        },
      });
    }
    return {
      ...state,
      research: {
        ...state.research,
        actionError: message,
      },
    };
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
        state: 'discovering',
        currentStep: 'Discovering sources...',
        startedAt: timestamp,
        updatedAt: timestamp,
      },
    });
  }

  if (event.type === 'research.state') {
    const payload = event.payload;
    if (
      state.research.requestId &&
      payload.requestId &&
      payload.requestId !== state.research.requestId &&
      state.research.state !== 'idle'
    ) {
      return state;
    }
    if (
      isTerminalResearchState(state.research.state) &&
      payload.requestId === state.research.requestId &&
      !isTerminalResearchState(payload.state)
    ) {
      return state;
    }

    const sources = dedupeById(payload.sources).sort((a, b) => a.order - b.order);
    const highlights = dedupeById(payload.highlights);
    const notes = dedupeById(payload.notes);
    const citations = dedupeById(payload.citations);
    const processedSources = countProcessedSources(sources);

    return withDerivedOrb({
      ...state,
      research: {
        ...state.research,
        requestId: payload.requestId || state.research.requestId,
        query: payload.query,
        state: payload.state,
        sources,
        totalSources: sources.length,
        processedSources,
        activeSourceId: payload.activeSourceId,
        highlights,
        notes,
        citations,
        validationStatus: payload.validationStatus,
        validationNotes: payload.validationNotes,
        validationIssues: payload.validationIssues ?? state.research.validationIssues,
        validationPassed: payload.passed,
        synthesisDisabled: true,
        errorMessage: payload.error ?? null,
        actionError: null,
        currentStep:
          payload.state === 'completed'
            ? 'All sources reviewed'
            : payload.state === 'awaiting_review'
              ? 'Ready for review'
              : payload.state === 'reviewing'
                ? 'Reviewing source'
                : state.research.currentStep,
        updatedAt: payload.timestamp,
      },
    });
  }

  if (!state.research.requestId || event.payload.requestId !== state.research.requestId) {
    return state;
  }

  if (isTerminalResearchState(state.research.state) && LATE_ACTIVE_EVENTS.has(event.type)) {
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

      return withDerivedOrb({
        ...state,
        agents: {
          ...state.agents,
          [agentId]: item,
        },
        activityLog: appendActivityLog(state.activityLog, item),
        research: {
          ...state.research,
          currentStep: detail || `${label}: ${status}`,
          updatedAt: timestamp,
        },
      });
    }

    case 'sources.discovered': {
      const { sources, timestamp } = event.payload;
      const merged = mergeSources(state.research.sources, sources);

      return withDerivedOrb({
        ...state,
        research: {
          ...state.research,
          state: 'discovering',
          totalSources: merged.length,
          processedSources: countProcessedSources(merged),
          sources: merged,
          actionError: null,
          currentStep: `Discovered ${merged.length} sources`,
          updatedAt: timestamp,
        },
      });
    }

    case 'source.queue_ready': {
      const { sources, totalSources, timestamp } = event.payload;
      const merged = mergeSources(state.research.sources, sources);

      return withDerivedOrb({
        ...state,
        research: {
          ...state.research,
          state: 'awaiting_review',
          totalSources: Math.max(totalSources, merged.length),
          processedSources: countProcessedSources(merged),
          sources: merged,
          actionError: null,
          currentStep: `Queue ready (${merged.length} sources)`,
          updatedAt: timestamp,
        },
      });
    }

    case 'source.active_changed': {
      const { sourceId, title, index, total, status, error, timestamp } = event.payload;
      const sources = state.research.sources.map((s) =>
        s.id === sourceId ? { ...s, status, error: error ?? s.error } : s,
      );

      return withDerivedOrb({
        ...state,
        research: {
          ...state.research,
          state: status === 'failed' ? state.research.state : 'reviewing',
          activeSourceId: sourceId,
          totalSources: Math.max(total, sources.length),
          processedSources: countProcessedSources(sources),
          sources,
          actionError: error ?? null,
          currentStep: `Reviewing ${index} of ${total}: ${title}`,
          updatedAt: timestamp,
        },
      });
    }

    case 'highlight.saved': {
      const { highlight, timestamp } = event.payload;
      const highlights = dedupeById([...state.research.highlights, highlight]);

      return withDerivedOrb({
        ...state,
        research: {
          ...state.research,
          highlights,
          actionError: null,
          updatedAt: timestamp,
        },
      });
    }

    case 'note.saved': {
      const { note, timestamp } = event.payload;
      const notes = dedupeById([...state.research.notes, note]);

      return withDerivedOrb({
        ...state,
        research: {
          ...state.research,
          notes,
          actionError: null,
          updatedAt: timestamp,
        },
      });
    }

    case 'source.reviewed': {
      const { sourceId, timestamp } = event.payload;
      const sources = state.research.sources.map((s) =>
        s.id === sourceId ? { ...s, status: 'reviewed' as const } : s,
      );

      return withDerivedOrb({
        ...state,
        research: {
          ...state.research,
          sources,
          processedSources: countProcessedSources(sources),
          activeSourceId:
            state.research.activeSourceId === sourceId ? null : state.research.activeSourceId,
          actionError: null,
          updatedAt: timestamp,
        },
      });
    }

    case 'source.skipped': {
      const { sourceId, timestamp } = event.payload;
      const sources = state.research.sources.map((s) =>
        s.id === sourceId ? { ...s, status: 'skipped' as const } : s,
      );

      return withDerivedOrb({
        ...state,
        research: {
          ...state.research,
          sources,
          processedSources: countProcessedSources(sources),
          activeSourceId:
            state.research.activeSourceId === sourceId ? null : state.research.activeSourceId,
          actionError: null,
          updatedAt: timestamp,
        },
      });
    }

    case 'source.failed': {
      const { sourceId, error, timestamp } = event.payload;
      const sources = state.research.sources.map((s) =>
        s.id === sourceId ? { ...s, status: 'failed' as const, error } : s,
      );

      return withDerivedOrb({
        ...state,
        research: {
          ...state.research,
          sources,
          processedSources: countProcessedSources(sources),
          actionError: error,
          updatedAt: timestamp,
        },
      });
    }

    case 'gatekeeper.validation': {
      const { status, passed, notes, issues, timestamp } = event.payload;
      return withDerivedOrb({
        ...state,
        research: {
          ...state.research,
          validationStatus: status,
          validationPassed: passed,
          validationNotes: notes,
          validationIssues: issues,
          currentStep: notes || `Gatekeeper validation: ${status}`,
          updatedAt: timestamp,
        },
      });
    }

    case 'research.completed': {
      const {
        query,
        sources,
        highlights,
        notes,
        citations,
        validationStatus,
        validationNotes,
        validationIssues,
        passed,
        timestamp,
      } = event.payload;
      const dedupedSources = dedupeById(sources).sort((a, b) => a.order - b.order);

      return withDerivedOrb({
        ...state,
        research: {
          ...state.research,
          state: 'completed',
          query: query || state.research.query,
          activeSourceId: null,
          sources: dedupedSources.length > 0 ? dedupedSources : state.research.sources,
          totalSources:
            dedupedSources.length > 0 ? dedupedSources.length : state.research.totalSources,
          processedSources:
            dedupedSources.length > 0
              ? countProcessedSources(dedupedSources)
              : state.research.processedSources,
          highlights: dedupeById(highlights),
          notes: dedupeById(notes),
          citations: dedupeById(citations),
          validationStatus,
          validationNotes,
          validationIssues: validationIssues ?? state.research.validationIssues,
          validationPassed: passed,
          synthesisDisabled: true,
          actionError: null,
          currentStep: 'All sources reviewed',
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

    case 'research.cancelled': {
      const { reason, timestamp } = event.payload;
      return withDerivedOrb({
        ...state,
        research: {
          ...state.research,
          state: 'cancelled',
          activeSourceId: null,
          currentStep: reason ? `Cancelled: ${reason}` : 'Cancelled by user',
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
        voice: {
          ...state.voice,
          state: listening ? 'listening' : 'idle',
          errorCode: listening ? null : state.voice.errorCode,
          errorMessage: listening ? null : state.voice.errorMessage,
        },
      });
    }

    case 'SET_LISTENING':
      return withDerivedOrb({
        ...state,
        listening: action.listening,
        voice: {
          ...state.voice,
          state: action.listening
            ? 'listening'
            : state.voice.state === 'listening'
              ? 'idle'
              : state.voice.state,
          errorCode: action.listening ? null : state.voice.errorCode,
          errorMessage: action.listening ? null : state.voice.errorMessage,
        },
      });

    case 'SET_VOICE_STATE': {
      const listening = action.voiceState === 'listening';
      const clearErr = action.voiceState !== 'error';
      return withDerivedOrb({
        ...state,
        listening,
        voice: {
          ...state.voice,
          state: action.voiceState,
          errorCode: clearErr ? null : state.voice.errorCode,
          errorMessage: clearErr ? null : state.voice.errorMessage,
          updatedAt: action.timestamp ?? state.voice.updatedAt,
        },
      });
    }

    case 'SET_VOICE_TRANSCRIPT':
      return {
        ...state,
        voice: {
          ...state.voice,
          transcript: action.transcript,
          lastCommand:
            action.lastCommand !== undefined ? action.lastCommand : state.voice.lastCommand,
          updatedAt: action.timestamp ?? state.voice.updatedAt,
        },
      };

    case 'SET_VOICE_RESPONSE':
      return {
        ...state,
        voice: {
          ...state.voice,
          lastResponse: action.response,
          updatedAt: action.timestamp ?? state.voice.updatedAt,
        },
      };

    case 'SET_VOICE_ERROR':
      return withDerivedOrb({
        ...state,
        listening: false,
        voice: {
          ...state.voice,
          state: 'error',
          errorCode: action.code,
          errorMessage: action.message,
          updatedAt: action.timestamp ?? state.voice.updatedAt,
        },
      });

    case 'CLEAR_VOICE_ERROR':
      return withDerivedOrb({
        ...state,
        voice: {
          ...state.voice,
          state: state.voice.state === 'error' ? 'idle' : state.voice.state,
          errorCode: null,
          errorMessage: null,
        },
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
        connectionError:
          action.error ?? (action.status === 'connected' ? null : state.connectionError),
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
          state: 'discovering',
          currentStep: 'Submitting request...',
          startedAt: timestamp,
          updatedAt: timestamp,
        },
      });
    }

    case 'CLEAR_ACTION_ERROR':
      return {
        ...state,
        research: {
          ...state.research,
          actionError: null,
        },
      };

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
