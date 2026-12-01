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
  type ResearchCommandMessage,
} from '../services/desktop';
import { ResearchClient } from '../services/researchClient';
import {
  ACTIVE_RESEARCH_STATES,
  createInitialDiceState,
  reduceDiceState,
  type DiceAction,
  type DiceAppState,
  type OrbVisualState,
  type ShortcutStatus,
} from '../types/dice';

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
  saveHighlight: (sourceId?: string) => boolean;
  addNote: (sourceId: string, text: string, highlightId?: string) => boolean;
  nextSource: () => boolean;
  skipSource: () => boolean;
  stopResearch: () => boolean;
  requestState: (requestId?: string) => boolean;
  clearActionError: () => void;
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

  const forwardCommand = useCallback(
    (command: ResearchCommandMessage): boolean => {
      if (role === 'sidebar') {
        void dispatchResearchCommand(command);
        return true;
      }

      const client = clientRef.current;
      if (!client) return false;

      switch (command.type) {
        case 'submit_research':
          return client.submitResearch(
            command.payload.requestId,
            command.payload.query,
            command.payload.mode ?? 'text',
          );
        case 'save_highlight':
          return client.saveHighlight(command.payload.requestId, command.payload.sourceId);
        case 'add_note':
          return client.addNote(
            command.payload.requestId,
            command.payload.sourceId,
            command.payload.text,
            command.payload.highlightId,
          );
        case 'next_source':
          return client.nextSource(command.payload.requestId);
        case 'skip_source':
          return client.skipSource(command.payload.requestId);
        case 'stop_research':
          return client.stopResearch(command.payload.requestId);
        case 'request_state':
          return client.requestState(command.payload.requestId);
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
        if (role === 'sidebar' && visible) {
          void requestStateSync();
        }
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
          case 'save_highlight':
            clientRef.current?.saveHighlight(command.payload.requestId, command.payload.sourceId);
            break;
          case 'add_note':
            clientRef.current?.addNote(
              command.payload.requestId,
              command.payload.sourceId,
              command.payload.text,
              command.payload.highlightId,
            );
            break;
          case 'next_source':
            clientRef.current?.nextSource(command.payload.requestId);
            break;
          case 'skip_source':
            clientRef.current?.skipSource(command.payload.requestId);
            break;
          case 'stop_research':
            clientRef.current?.stopResearch(command.payload.requestId);
            break;
          case 'request_state':
            clientRef.current?.requestState(command.payload.requestId);
            void broadcastState(stateRef.current);
            break;
        }
      }).then((unlisten) => {
        if (active) unlisteners.push(unlisten);
        else unlisten();
      });

      void onStateSyncRequest(() => {
        if (active) {
          void broadcastState(stateRef.current);
          const activeRequestId = stateRef.current.research.requestId;
          if (activeRequestId && clientRef.current?.getStatus() === 'connected') {
            clientRef.current.requestState(activeRequestId);
          }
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
          if (status === 'connected' && stateRef.current.research.requestId) {
            client.requestState(stateRef.current.research.requestId);
          }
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

      return forwardCommand({
        type: 'submit_research',
        payload: { requestId, query: trimmed, mode },
      });
    },
    [dispatchAndSync, forwardCommand, role],
  );

  const saveHighlight = useCallback(
    (sourceId?: string): boolean => {
      const requestId = stateRef.current.research.requestId;
      if (!requestId) return false;
      const targetSourceId = sourceId ?? stateRef.current.research.activeSourceId ?? undefined;
      return forwardCommand({
        type: 'save_highlight',
        payload: targetSourceId ? { requestId, sourceId: targetSourceId } : { requestId },
      });
    },
    [forwardCommand],
  );

  const addNote = useCallback(
    (sourceId: string, text: string, highlightId?: string): boolean => {
      const requestId = stateRef.current.research.requestId;
      const trimmed = text.trim();
      if (!requestId || !sourceId || !trimmed) return false;
      return forwardCommand({
        type: 'add_note',
        payload: highlightId
          ? { requestId, sourceId, text: trimmed, highlightId }
          : { requestId, sourceId, text: trimmed },
      });
    },
    [forwardCommand],
  );

  const nextSource = useCallback((): boolean => {
    const requestId = stateRef.current.research.requestId;
    if (!requestId) return false;
    return forwardCommand({
      type: 'next_source',
      payload: { requestId },
    });
  }, [forwardCommand]);

  const skipSource = useCallback((): boolean => {
    const requestId = stateRef.current.research.requestId;
    if (!requestId) return false;
    return forwardCommand({
      type: 'skip_source',
      payload: { requestId },
    });
  }, [forwardCommand]);

  const stopResearch = useCallback((): boolean => {
    const requestId = stateRef.current.research.requestId;
    if (!requestId) return false;
    return forwardCommand({
      type: 'stop_research',
      payload: { requestId },
    });
  }, [forwardCommand]);

  const requestState = useCallback(
    (requestId?: string): boolean => {
      const targetId = requestId ?? stateRef.current.research.requestId ?? undefined;
      return forwardCommand({
        type: 'request_state',
        payload: targetId ? { requestId: targetId } : {},
      });
    },
    [forwardCommand],
  );

  const clearActionError = useCallback(() => {
    dispatchAndSync({ type: 'CLEAR_ACTION_ERROR' });
  }, [dispatchAndSync]);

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
    saveHighlight,
    addNote,
    nextSource,
    skipSource,
    stopResearch,
    requestState,
    clearActionError,
    resetResearch,
    updateShortcut,
    connectBackend,
    disconnectBackend,
  };
}
