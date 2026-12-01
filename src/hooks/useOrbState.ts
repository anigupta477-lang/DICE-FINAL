import { useCallback, useEffect, useReducer, useRef } from 'react';
import {
  broadcastState,
  dispatchResearchCommand,
  getBackendStatus,
  getShortcutStatus,
  isTauriRuntime,
  onBackendStatus,
  onResearchCommand,
  onSidebarVisibility,
  onStateSync,
  onStateSyncRequest,
  onVoiceToggle,
  requestStateSync,
  updateVoiceShortcut,
} from '../services/desktop';
import { ResearchClient } from '../services/researchClient';
import {
  createInitialDiceState,
  reduceDiceState,
  type DiceAction,
  type DiceAppState,
  type OrbVisualState,
  type ResearchState,
  type ShortcutStatus,
} from '../types/dice';

const ACTIVE_RESEARCH_STATES = new Set<ResearchState>([
  'request_submitted',
  'research_running',
  'source_processing',
  'synthesis_running',
  'validation_running',
]);

export interface UseOrbStateOptions {
  role?: 'orb' | 'sidebar';
  wsUrl?: string;
  autoConnect?: boolean;
  clientFactory?: () => ResearchClient;
}

export interface UseOrbStateResult {
  state: DiceAppState;
  orbVisualState: OrbVisualState;
  listening: boolean;
  sidebarVisible: boolean;
  toggleListening: () => void;
  setListening: (listening: boolean) => void;
  submitResearch: (query: string, mode?: 'voice' | 'text') => boolean;
  stopResearch: () => boolean;
  resumeResearch: () => boolean;
  resetResearch: () => void;
  updateShortcut: (shortcut: string) => Promise<ShortcutStatus>;
  connectBackend: () => void;
  disconnectBackend: () => void;
}

export function useOrbState(options: UseOrbStateOptions = {}): UseOrbStateResult {
  const { role = 'orb', wsUrl, autoConnect = true, clientFactory } = options;
  const [state, rawDispatch] = useReducer(reduceDiceState, undefined, createInitialDiceState);
  const stateRef = useRef<DiceAppState>(state);
  stateRef.current = state;

  const clientRef = useRef<ResearchClient | null>(null);
  if (role === 'orb' && !clientRef.current) {
    clientRef.current = clientFactory ? clientFactory() : new ResearchClient({ url: wsUrl });
  }

  const dispatchAndSync = useCallback(
    (action: DiceAction, shouldBroadcast = true) => {
      const nextState = reduceDiceState(stateRef.current, action);
      stateRef.current = nextState;
      rawDispatch(action);
      if (role === 'orb' && shouldBroadcast && action.type !== 'SYNC_STATE') {
        void broadcastState(nextState);
      }
    },
    [role],
  );

  useEffect(() => {
    let active = true;
    const unlisteners: Array<() => void> = [];

    void getShortcutStatus().then((status) => {
      if (active) {
        dispatchAndSync({ type: 'SET_SHORTCUT_STATUS', status }, false);
      }
    });

    void onSidebarVisibility(({ visible }) => {
      if (active) {
        dispatchAndSync({ type: 'SET_SIDEBAR_VISIBLE', visible }, false);
      }
    }).then((unlisten) => {
      if (active) unlisteners.push(unlisten);
      else unlisten();
    });

    if (role === 'sidebar') {
      void onStateSync<DiceAppState>((syncedState) => {
        if (active && syncedState && typeof syncedState === 'object') {
          dispatchAndSync({ type: 'SYNC_STATE', state: syncedState }, false);
        }
      }).then((unlisten) => {
        if (active) unlisteners.push(unlisten);
        else unlisten();
      });

      void requestStateSync();
    }

    if (role === 'orb') {
      void onVoiceToggle(() => {
        if (active) {
          dispatchAndSync({ type: 'VOICE_TOGGLED' });
        }
      }).then((unlisten) => {
        if (active) unlisteners.push(unlisten);
        else unlisten();
      });

      void onResearchCommand((command) => {
        if (!active) return;
        switch (command.type) {
          case 'submit_research': {
            if (ACTIVE_RESEARCH_STATES.has(stateRef.current.research.state)) {
              return;
            }
            const { requestId, query, mode } = command.payload;
            dispatchAndSync({
              type: 'LOCAL_SUBMIT_RESEARCH',
              requestId,
              query,
            });
            clientRef.current?.submitResearch(requestId, query, mode ?? 'text');
            break;
          }
          case 'stop_research':
            clientRef.current?.stopResearch(command.payload.requestId);
            break;
          case 'resume_research':
            clientRef.current?.resumeResearch(command.payload.requestId);
            break;
        }
      }).then((unlisten) => {
        if (active) unlisteners.push(unlisten);
        else unlisten();
      });

      void onStateSyncRequest(() => {
        if (active) {
          void broadcastState(stateRef.current);
        }
      }).then((unlisten) => {
        if (active) unlisteners.push(unlisten);
        else unlisten();
      });
    }

    const client = clientRef.current;
    let unsubStatus: (() => void) | undefined;
    let unsubEvent: (() => void) | undefined;

    if (client) {
      unsubStatus = client.onStatusChange((status, error) => {
        if (active) {
          dispatchAndSync({ type: 'SET_CONNECTION_STATUS', status, error });
        }
      });
      unsubEvent = client.onEvent((event) => {
        if (active) {
          dispatchAndSync({ type: 'BACKEND_EVENT', event });
        }
      });

      if (role === 'orb') {
        if (isTauriRuntime()) {
          void onBackendStatus((backendStatus) => {
            if (!active) return;
            if (backendStatus.ready) {
              if (autoConnect) {
                client.connect();
              }
            } else if (backendStatus.error) {
              dispatchAndSync({
                type: 'SET_CONNECTION_STATUS',
                status: 'error',
                error: backendStatus.error,
              });
            }
          }).then((unlisten) => {
            if (active) unlisteners.push(unlisten);
            else unlisten();
          });

          void getBackendStatus().then((backendStatus) => {
            if (!active) return;
            if (backendStatus.ready) {
              if (autoConnect) {
                client.connect();
              }
            } else if (backendStatus.error) {
              dispatchAndSync({
                type: 'SET_CONNECTION_STATUS',
                status: 'error',
                error: backendStatus.error,
              });
            }
          });
        } else if (autoConnect) {
          client.connect();
        }
      }
    }

    return () => {
      active = false;
      unlisteners.forEach((fn) => fn());
      unsubStatus?.();
      unsubEvent?.();
      client?.disconnect();
    };
  }, [autoConnect, dispatchAndSync, role]);

  const toggleListening = useCallback(() => {
    dispatchAndSync({ type: 'VOICE_TOGGLED' });
  }, [dispatchAndSync]);

  const setListening = useCallback(
    (listening: boolean) => {
      dispatchAndSync({ type: 'SET_LISTENING', listening });
    },
    [dispatchAndSync],
  );

  const submitResearch = useCallback(
    (query: string, mode: 'voice' | 'text' = 'text'): boolean => {
      const trimmed = query.trim();
      if (!trimmed || ACTIVE_RESEARCH_STATES.has(stateRef.current.research.state)) {
        return false;
      }

      if (role === 'sidebar' && stateRef.current.connectionStatus !== 'connected') {
        return false;
      }

      const requestId =
        typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
          ? crypto.randomUUID()
          : `req-${Date.now()}`;

      dispatchAndSync({
        type: 'LOCAL_SUBMIT_RESEARCH',
        requestId,
        query: trimmed,
      });

      if (role === 'sidebar') {
        void dispatchResearchCommand({
          type: 'submit_research',
          payload: { requestId, query: trimmed, mode },
        });
        return true;
      }

      return clientRef.current?.submitResearch(requestId, trimmed, mode) ?? false;
    },
    [dispatchAndSync, role],
  );

  const stopResearch = useCallback((): boolean => {
    const requestId = stateRef.current.research.requestId;
    if (!requestId) {
      return false;
    }
    if (role === 'sidebar') {
      void dispatchResearchCommand({
        type: 'stop_research',
        payload: { requestId },
      });
      return true;
    }
    return clientRef.current?.stopResearch(requestId) ?? false;
  }, [role]);

  const resumeResearch = useCallback((): boolean => {
    const requestId = stateRef.current.research.requestId;
    if (!requestId) {
      return false;
    }
    if (role === 'sidebar') {
      void dispatchResearchCommand({
        type: 'resume_research',
        payload: { requestId },
      });
      return true;
    }
    return clientRef.current?.resumeResearch(requestId) ?? false;
  }, [role]);

  const resetResearch = useCallback(() => {
    dispatchAndSync({ type: 'RESET_RESEARCH' });
  }, [dispatchAndSync]);

  const updateShortcut = useCallback(
    async (shortcut: string): Promise<ShortcutStatus> => {
      const status = await updateVoiceShortcut(shortcut);
      dispatchAndSync({ type: 'SET_SHORTCUT_STATUS', status });
      return status;
    },
    [dispatchAndSync],
  );

  const connectBackend = useCallback(() => {
    clientRef.current?.connect();
  }, []);

  const disconnectBackend = useCallback(() => {
    clientRef.current?.disconnect();
  }, []);

  return {
    state,
    orbVisualState: state.orbVisualState,
    listening: state.listening,
    sidebarVisible: state.sidebarVisible,
    toggleListening,
    setListening,
    submitResearch,
    stopResearch,
    resumeResearch,
    resetResearch,
    updateShortcut,
    connectBackend,
    disconnectBackend,
  };
}
