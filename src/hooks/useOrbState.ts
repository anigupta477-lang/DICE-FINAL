import { useCallback, useEffect, useReducer, useRef } from 'react';
import {
  broadcastState,
  getShortcutStatus,
  onSidebarVisibility,
  onStateSync,
  onVoiceToggle,
  updateVoiceShortcut,
} from '../services/desktop';
import { ResearchClient } from '../services/researchClient';
import {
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
  const { role = 'orb', wsUrl } = options;
  const [state, rawDispatch] = useReducer(reduceDiceState, undefined, createInitialDiceState);
  const stateRef = useRef<DiceAppState>(state);
  stateRef.current = state;

  const clientRef = useRef<ResearchClient | null>(null);
  if (role === 'orb' && !clientRef.current) {
    clientRef.current = new ResearchClient({ url: wsUrl });
  }

  const dispatchAndSync = useCallback(
    (action: DiceAction, shouldBroadcast = true) => {
      rawDispatch(action);
      if (shouldBroadcast && action.type !== 'SYNC_STATE') {
        const nextState = reduceDiceState(stateRef.current, action);
        void broadcastState(nextState);
      }
    },
    [],
  );

  useEffect(() => {
    let active = true;
    const unlisteners: Array<() => void> = [];

    void getShortcutStatus().then((status) => {
      if (active) {
        rawDispatch({ type: 'SET_SHORTCUT_STATUS', status });
      }
    });

    void onSidebarVisibility(({ visible }) => {
      if (active) {
        rawDispatch({ type: 'SET_SIDEBAR_VISIBLE', visible });
      }
    }).then((unlisten) => {
      if (active) unlisteners.push(unlisten);
      else unlisten();
    });

    void onStateSync<DiceAppState>((syncedState) => {
      if (active && syncedState && typeof syncedState === 'object') {
        rawDispatch({ type: 'SYNC_STATE', state: syncedState });
      }
    }).then((unlisten) => {
      if (active) unlisteners.push(unlisten);
      else unlisten();
    });

    if (role === 'orb') {
      void onVoiceToggle(() => {
        if (active) {
          dispatchAndSync({ type: 'VOICE_TOGGLED' });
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
    }

    return () => {
      active = false;
      unlisteners.forEach((fn) => fn());
      unsubStatus?.();
      unsubEvent?.();
      client?.disconnect();
    };
  }, [dispatchAndSync, role]);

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
      if (!trimmed) {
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

      return clientRef.current?.submitResearch(requestId, trimmed, mode) ?? false;
    },
    [dispatchAndSync],
  );

  const stopResearch = useCallback((): boolean => {
    const requestId = stateRef.current.research.requestId;
    if (!requestId) {
      return false;
    }
    return clientRef.current?.stopResearch(requestId) ?? false;
  }, []);

  const resumeResearch = useCallback((): boolean => {
    const requestId = stateRef.current.research.requestId;
    if (!requestId) {
      return false;
    }
    return clientRef.current?.resumeResearch(requestId) ?? false;
  }, []);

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
