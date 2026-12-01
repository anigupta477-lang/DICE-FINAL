import { useCallback, useEffect, useReducer, useRef } from 'react';
import type { AudioLevelListener } from '../services/audioLevelMeter';
import { VoiceAudioPlayer } from '../services/audioPlayer';
import {
  AudioRecorder,
  AudioRecorderError,
  type AutoStopReason,
} from '../services/audioRecorder';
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
  onVoiceHotkey,
  onVoiceToggle,
  openSidebarNearOrb,
  requestStateSync,
  updateVoiceShortcut,
  type ResearchCommandMessage,
} from '../services/desktop';
import { ResearchClient } from '../services/researchClient';
import { getAccessToken, resolveBackendWsUrl } from '../services/authClient';
import { SidecarClient, SidecarClientError } from '../services/sidecarClient';
import {
  buildExplainFallback,
  parseVoiceCommand,
  type ParsedVoiceCommand,
} from '../services/voiceCommands';
import {
  deriveHttpUrlFromWs,
  VoiceClient,
  VoiceClientError,
} from '../services/voiceClient';
import {
  ACTIVE_RESEARCH_STATES,
  createInitialDiceState,
  reduceDiceState,
  type BackendEvent,
  type DiceAction,
  type DiceAppState,
  type OrbVisualState,
  type ShortcutStatus,
  type VoiceState,
} from '../types/dice';

export interface UseOrbStateOptions {
  role?: 'orb' | 'sidebar';
  wsUrl?: string;
  autoConnect?: boolean;
  clientFactory?: () => ResearchClient;
  voiceClientFactory?: () => VoiceClient;
  sidecarClientFactory?: () => SidecarClient;
  audioRecorderFactory?: () => AudioRecorder;
  audioPlayerFactory?: () => VoiceAudioPlayer;
}

type CapturePhase = 'idle' | 'starting' | 'recording' | 'processing';

export interface UseOrbStateResult {
  state: DiceAppState;
  orbVisualState: OrbVisualState;
  voiceState: VoiceState;
  listening: boolean;
  sidebarVisible: boolean;
  toggleListening: () => void;
  setListening: (listening: boolean) => void;
  stopSpeaking: () => void;
  subscribeAudioLevel: (listener: AudioLevelListener) => () => void;
  clearVoiceError: () => void;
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

export function formatResearchCompletedSpeech(payload: {
  passed?: boolean;
  validationStatus?: string;
  validationIssues?: string[];
}): string {
  const passed =
    payload.passed === true ||
    (payload.passed !== false && payload.validationStatus === 'passed');
  if (passed) {
    return 'Research complete. All sources reviewed and validation passed.';
  }
  const issueCount = payload.validationIssues?.length ?? 0;
  if (issueCount > 0) {
    return `Research complete, but validation failed with ${issueCount} ${
      issueCount === 1 ? 'issue' : 'issues'
    }. Please review the flagged items.`;
  }
  return 'Research complete, but validation failed. Please review the flagged issues.';
}

export function useOrbState(options: UseOrbStateOptions = {}): UseOrbStateResult {
  const {
    role = 'orb',
    wsUrl,
    autoConnect = true,
    clientFactory,
    voiceClientFactory,
    sidecarClientFactory,
    audioRecorderFactory,
    audioPlayerFactory,
  } = options;
  const [state, rawDispatch] = useReducer(reduceDiceState, undefined, createInitialDiceState);
  const stateRef = useRef<DiceAppState>(state);
  stateRef.current = state;

  const clientRef = useRef<ResearchClient | null>(null);
  const voiceClientRef = useRef<VoiceClient | null>(null);
  const sidecarClientRef = useRef<SidecarClient | null>(null);
  const audioRecorderRef = useRef<AudioRecorder | null>(null);
  const audioPlayerRef = useRef<VoiceAudioPlayer | null>(null);
  const ttsAbortRef = useRef<AbortController | null>(null);
  const speechGenRef = useRef(0);
  const voiceRequestIdsRef = useRef<Set<string>>(new Set());
  // Each capture gets a session number; async work from an older session is ignored.
  const voiceSessionRef = useRef(0);
  const capturePhaseRef = useRef<CapturePhase>('idle');
  const voiceAbortRef = useRef<AbortController | null>(null);
  const interruptedSpeechRef = useRef(false);

  if (role === 'orb') {
    if (!clientRef.current) {
      clientRef.current = clientFactory
        ? clientFactory()
        : new ResearchClient({ url: wsUrl ?? resolveBackendWsUrl(), getAccessToken });
    }
    if (!voiceClientRef.current) {
      voiceClientRef.current = voiceClientFactory
        ? voiceClientFactory()
        : new VoiceClient({ baseUrl: deriveHttpUrlFromWs(wsUrl), getAccessToken });
    }
    if (!sidecarClientRef.current) {
      sidecarClientRef.current = sidecarClientFactory ? sidecarClientFactory() : new SidecarClient();
    }
    if (!audioRecorderRef.current) {
      audioRecorderRef.current = audioRecorderFactory
        ? audioRecorderFactory()
        : new AudioRecorder({ keepWarmMs: 60_000 });
    }
    if (!audioPlayerRef.current) {
      audioPlayerRef.current = audioPlayerFactory ? audioPlayerFactory() : new VoiceAudioPlayer();
    }
  }

  const subscribeAudioLevel = useCallback(
    (listener: AudioLevelListener) =>
      audioPlayerRef.current?.subscribeLevel?.(listener) ?? (() => undefined),
    [],
  );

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
        void dispatchResearchCommand(command).catch((err) => {
          const message =
            err instanceof Error ? err.message : 'Failed to send command to DICE Orb.';
          dispatchAndSync({
            type: 'BACKEND_EVENT',
            event: {
              type: 'error',
              payload: {
                code: 'IPC_FORWARD_FAILED',
                message,
                timestamp: new Date().toISOString(),
              },
            },
          });
        });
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
        case 'voice_toggle':
        case 'voice_stop_speaking':
          return true;
      }
    },
    [role],
  );

  const stopSpeakingInternal = useCallback(() => {
    speechGenRef.current += 1;
    if (ttsAbortRef.current) {
      ttsAbortRef.current.abort();
      ttsAbortRef.current = null;
    }
    audioPlayerRef.current?.stop();
    if (stateRef.current.voice.state === 'speaking') {
      dispatchAndSync({
        type: 'SET_VOICE_STATE',
        voiceState: 'idle',
        timestamp: new Date().toISOString(),
      });
    }
  }, [dispatchAndSync]);

  const speakText = useCallback(
    async (text: string) => {
      const cleaned = text.trim();
      if (!cleaned || role !== 'orb' || !voiceClientRef.current || !audioPlayerRef.current) {
        return;
      }
      // Never talk over the user or replace the state of a capture in progress.
      if (capturePhaseRef.current !== 'idle') {
        return;
      }

      stopSpeakingInternal();
      const gen = speechGenRef.current;
      const controller = new AbortController();
      ttsAbortRef.current = controller;

      const now = new Date().toISOString();
      dispatchAndSync({ type: 'SET_VOICE_RESPONSE', response: cleaned, timestamp: now });
      dispatchAndSync({ type: 'SET_VOICE_STATE', voiceState: 'speaking', timestamp: now });

      try {
        const audioBlob = await voiceClientRef.current.synthesizeSpeech(cleaned, controller.signal);
        if (speechGenRef.current !== gen) {
          return;
        }
        const playback = await audioPlayerRef.current.playBlob(audioBlob);
        if (speechGenRef.current !== gen || playback.stopped) {
          return;
        }
        if (playback.error) {
          dispatchAndSync({
            type: 'SET_VOICE_ERROR',
            code: 'PLAYBACK_ERROR',
            message: playback.error,
            timestamp: new Date().toISOString(),
          });
          return;
        }
        if (stateRef.current.voice.state === 'speaking') {
          dispatchAndSync({
            type: 'SET_VOICE_STATE',
            voiceState: 'idle',
            timestamp: new Date().toISOString(),
          });
        }
      } catch (err) {
        if (speechGenRef.current !== gen) {
          return;
        }
        if (err instanceof VoiceClientError) {
          if (err.code === 'TTS_ABORTED') {
            return;
          }
          dispatchAndSync({
            type: 'SET_VOICE_ERROR',
            code: err.code,
            message: err.message,
            timestamp: new Date().toISOString(),
          });
          return;
        }
        dispatchAndSync({
          type: 'SET_VOICE_ERROR',
          code: 'TTS_FAILED',
          message: err instanceof Error ? err.message : 'Failed to speak response.',
          timestamp: new Date().toISOString(),
        });
      } finally {
        if (ttsAbortRef.current === controller) {
          ttsAbortRef.current = null;
        }
      }
    },
    [dispatchAndSync, role, stopSpeakingInternal],
  );

  const handleVoiceBackendEvent = useCallback(
    (event: BackendEvent) => {
      if (role !== 'orb') return;
      if (event.type === 'source.active_changed') {
        if (!voiceRequestIdsRef.current.has(event.payload.requestId)) return;
        if (event.payload.status === 'reviewing') {
          const title = event.payload.title || event.payload.domain || 'Untitled source';
          void speakText(`Source ${event.payload.index} of ${event.payload.total}: ${title}.`);
        }
      } else if (event.type === 'highlight.saved') {
        if (!voiceRequestIdsRef.current.has(event.payload.requestId)) return;
        void speakText('Highlight saved.');
      } else if (event.type === 'research.completed') {
        if (!voiceRequestIdsRef.current.has(event.payload.requestId)) return;
        voiceRequestIdsRef.current.delete(event.payload.requestId);
        void speakText(formatResearchCompletedSpeech(event.payload));
      } else if (event.type === 'research.failed') {
        if (!voiceRequestIdsRef.current.has(event.payload.requestId)) return;
        voiceRequestIdsRef.current.delete(event.payload.requestId);
        void speakText(`Research failed. ${event.payload.error}`);
      } else if (event.type === 'research.cancelled') {
        if (voiceRequestIdsRef.current.has(event.payload.requestId)) {
          voiceRequestIdsRef.current.delete(event.payload.requestId);
          void speakText('Research stopped.');
        }
      } else if (event.type === 'error') {
        if (event.payload.requestId && voiceRequestIdsRef.current.has(event.payload.requestId)) {
          void speakText(event.payload.message);
        }
      }
    },
    [role, speakText],
  );

  const handleBrowserBackendEvent = useCallback(
    (event: BackendEvent) => {
      if (role !== 'orb') return;
      const client = clientRef.current;
      const sidecar = sidecarClientRef.current;
      if (!client || !sidecar) return;

      if (event.type === 'browser.open_source') {
        const { requestId, commandId, url } = event.payload;
        void sidecar
          .openSource(url)
          .then((result) => {
            client.sendBrowserResult({
              requestId,
              commandId,
              action: 'open_source',
              ok: true,
              data: { ...result },
            });
          })
          .catch((err: unknown) => {
            client.sendBrowserResult({
              requestId,
              commandId,
              action: 'open_source',
              ok: false,
              errorCode: err instanceof SidecarClientError ? err.code : 'SOURCE_OPEN_FAILED',
              errorMessage: err instanceof Error ? err.message : 'Failed to open source.',
            });
          });
      } else if (event.type === 'browser.capture_selection') {
        const { requestId, commandId } = event.payload;
        void sidecar
          .captureSelection()
          .then((result) => {
            client.sendBrowserResult({
              requestId,
              commandId,
              action: 'capture_selection',
              ok: true,
              data: { ...result },
            });
          })
          .catch((err: unknown) => {
            client.sendBrowserResult({
              requestId,
              commandId,
              action: 'capture_selection',
              ok: false,
              errorCode: err instanceof SidecarClientError ? err.code : 'CAPTURE_SELECTION_FAILED',
              errorMessage: err instanceof Error ? err.message : 'Failed to capture selection.',
            });
          });
      } else if (event.type === 'browser.close') {
        const { requestId, commandId } = event.payload;
        void sidecar
          .closeBrowser()
          .then((result) => {
            if (commandId) {
              client.sendBrowserResult({
                requestId,
                commandId,
                action: 'close',
                ok: true,
                data: { ...result },
              });
            }
          })
          .catch((err: unknown) => {
            if (commandId) {
              client.sendBrowserResult({
                requestId,
                commandId,
                action: 'close',
                ok: false,
                errorCode: err instanceof SidecarClientError ? err.code : 'BROWSER_CLOSE_FAILED',
                errorMessage: err instanceof Error ? err.message : 'Failed to close browser.',
              });
            }
          });
      }
    },
    [role],
  );

  const setVoiceState = useCallback(
    (voiceState: VoiceState) => {
      dispatchAndSync({ type: 'SET_VOICE_STATE', voiceState, timestamp: new Date().toISOString() });
    },
    [dispatchAndSync],
  );

  const showVoiceError = useCallback(
    (err: unknown, fallbackMessage: string) => {
      const code =
        err instanceof VoiceClientError || err instanceof AudioRecorderError
          ? err.code
          : 'VOICE_ERROR';
      dispatchAndSync({
        type: 'SET_VOICE_ERROR',
        code,
        message: err instanceof Error ? err.message : fallbackMessage,
        timestamp: new Date().toISOString(),
      });
    },
    [dispatchAndSync],
  );

  /** Show a quiet notice for a capture that produced nothing to act on. */
  const showVoiceNotice = useCallback(
    (response: string) => {
      dispatchAndSync({ type: 'SET_VOICE_RESPONSE', response });
      setVoiceState('idle');
    },
    [dispatchAndSync, setVoiceState],
  );

  const cancelVoiceSession = useCallback(() => {
    voiceSessionRef.current += 1;
    capturePhaseRef.current = 'idle';
    voiceAbortRef.current?.abort();
    voiceAbortRef.current = null;
    audioRecorderRef.current?.cancel();
  }, []);

  const finishVoiceCaptureRef = useRef<(reason?: AutoStopReason) => Promise<void>>(async () => {});

  const startVoiceCapture = useCallback(async () => {
    const recorder = audioRecorderRef.current;
    if (role !== 'orb' || !recorder) return;
    if (capturePhaseRef.current === 'starting' || capturePhaseRef.current === 'recording') return;

    cancelVoiceSession();
    const session = voiceSessionRef.current;
    capturePhaseRef.current = 'starting';
    interruptedSpeechRef.current = stateRef.current.voice.state === 'speaking';
    stopSpeakingInternal();
    dispatchAndSync({ type: 'SET_VOICE_TRANSCRIPT', transcript: '', lastCommand: null });
    dispatchAndSync({ type: 'SET_VOICE_RESPONSE', response: '' });
    setVoiceState('listening');

    try {
      await recorder.start({
        onAutoStop: (reason) => {
          if (voiceSessionRef.current === session) {
            void finishVoiceCaptureRef.current(reason);
          }
        },
      });
      if (voiceSessionRef.current === session) {
        capturePhaseRef.current = 'recording';
      }
    } catch (err) {
      if (voiceSessionRef.current !== session) return;
      capturePhaseRef.current = 'idle';
      showVoiceError(err, 'Failed to start microphone.');
      if (err instanceof AudioRecorderError && err.code === 'MIC_PERMISSION_DENIED') {
        // The Orb has no room for text, so bring up the sidebar to show the instructions.
        void openSidebarNearOrb().catch(() => {});
      }
    }
  }, [
    cancelVoiceSession,
    dispatchAndSync,
    role,
    setVoiceState,
    showVoiceError,
    stopSpeakingInternal,
  ]);

  const startVoiceCaptureRef = useRef(startVoiceCapture);
  startVoiceCaptureRef.current = startVoiceCapture;

  const toggleVoiceCapture = useCallback(() => {
    if (capturePhaseRef.current === 'starting' || capturePhaseRef.current === 'recording') {
      void finishVoiceCaptureRef.current();
    } else {
      void startVoiceCaptureRef.current();
    }
  }, []);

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
      if (typeof navigator !== 'undefined' && navigator.mediaDevices) {
        void audioRecorderRef.current?.warmUp();
      }

      void onVoiceToggle(() => {
        if (active) {
          toggleVoiceCapture();
        }
      }).then((unlisten) => {
        if (active) unlisteners.push(unlisten);
        else unlisten();
      });

      void onVoiceHotkey(({ state: keyState }) => {
        if (!active) return;
        if (keyState === 'pressed') {
          void startVoiceCaptureRef.current();
        } else if (keyState === 'released') {
          void finishVoiceCaptureRef.current();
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
            if (mode === 'voice') {
              voiceRequestIdsRef.current.add(requestId);
            }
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
          case 'voice_toggle':
            toggleVoiceCapture();
            break;
          case 'voice_stop_speaking':
            stopSpeakingInternal();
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
          const reqId = stateRef.current.research.requestId;
          if (status === 'connected' && reqId) {
            client.requestState(reqId, client.getLastSeq(reqId));
          }
        }
      });
      unsubEvent = client.onEvent((event) => {
        if (active) {
          dispatchAndSync({ type: 'BACKEND_EVENT', event });
          handleVoiceBackendEvent(event);
          handleBrowserBackendEvent(event);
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
      cancelVoiceSession();
      audioRecorderRef.current?.dispose();
      if (ttsAbortRef.current) {
        ttsAbortRef.current.abort();
        ttsAbortRef.current = null;
      }
      audioPlayerRef.current?.stop();
    };
  }, [
    autoConnect,
    cancelVoiceSession,
    dispatchAndSync,
    handleBrowserBackendEvent,
    handleVoiceBackendEvent,
    role,
    stopSpeakingInternal,
    toggleVoiceCapture,
  ]);

  const setListening = useCallback(
    (listening: boolean) => {
      dispatchAndSync({ type: 'SET_LISTENING', listening });
    },
    [dispatchAndSync],
  );

  const stopSpeaking = useCallback(() => {
    if (role === 'sidebar') {
      void forwardCommand({ type: 'voice_stop_speaking' });
      return;
    }
    stopSpeakingInternal();
  }, [forwardCommand, role, stopSpeakingInternal]);

  const clearVoiceError = useCallback(() => {
    dispatchAndSync({ type: 'CLEAR_VOICE_ERROR' });
  }, [dispatchAndSync]);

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

      if (role === 'orb' && mode === 'voice') {
        voiceRequestIdsRef.current.add(requestId);
      }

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
      payload: {
        requestId,
        sourceId: stateRef.current.research.activeSourceId ?? undefined,
      },
    });
  }, [forwardCommand]);

  const skipSource = useCallback((): boolean => {
    const requestId = stateRef.current.research.requestId;
    if (!requestId) return false;
    return forwardCommand({
      type: 'skip_source',
      payload: {
        requestId,
        sourceId: stateRef.current.research.activeSourceId ?? undefined,
      },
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

  const explainActiveSource = useCallback(
    async (prompt: string, signal: AbortSignal): Promise<string> => {
      setVoiceState('thinking');
      const research = stateRef.current.research;
      const activeSource = research.sources.find((s) => s.id === research.activeSourceId);
      const latestHighlight = research.highlights[research.highlights.length - 1]?.passage;
      try {
        const result = await voiceClientRef.current!.explain(
          {
            prompt,
            requestId: research.requestId,
            activeSourceTitle: activeSource?.title,
            activeSourceUrl: activeSource?.url,
            latestHighlight,
          },
          signal,
        );
        if (result.available !== false && result.text?.trim()) {
          return result.text;
        }
      } catch {
        // No working model: answer from what is already known.
      }
      return buildExplainFallback(activeSource?.title, latestHighlight);
    },
    [setVoiceState],
  );

  /** Perform the command and return the sentence to speak afterwards, if any. */
  const runVoiceCommand = useCallback(
    async (parsed: ParsedVoiceCommand, signal: AbortSignal): Promise<string | null> => {
      const researchActive = ACTIVE_RESEARCH_STATES.has(stateRef.current.research.state);
      switch (parsed.type) {
        case 'research':
        case 'query':
          if (researchActive) {
            return 'A research session is already running.';
          }
          if (
            stateRef.current.connectionStatus !== 'connected' ||
            !submitResearch(parsed.query, 'voice')
          ) {
            return 'Research service is not connected.';
          }
          return `Researching ${parsed.query}.`;
        case 'save_highlight':
          return researchActive && saveHighlight()
            ? null
            : 'No active source to highlight.';
        case 'next_source':
          return researchActive && nextSource()
            ? null
            : 'No active research session.';
        case 'skip_source':
          return researchActive && skipSource()
            ? null
            : 'No active research session.';
        case 'stop':
          // "Stop" said over DICE's own voice means "be quiet", which listening already did.
          if (interruptedSpeechRef.current || !researchActive) {
            return null;
          }
          stopResearch();
          return null;
        case 'stop_research':
          return researchActive && stopResearch()
            ? null
            : 'No active research session to stop.';
        case 'explain':
          return explainActiveSource(parsed.prompt, signal);
        case 'stop_speaking':
        case 'empty':
          return null;
      }
    },
    [explainActiveSource, nextSource, saveHighlight, skipSource, stopResearch, submitResearch],
  );

  const finishVoiceCapture = useCallback(
    async (reason?: AutoStopReason) => {
      const recorder = audioRecorderRef.current;
      const voiceClient = voiceClientRef.current;
      if (role !== 'orb' || !recorder || !voiceClient) return;

      if (capturePhaseRef.current === 'starting') {
        // Stopped before the microphone opened: nothing was recorded.
        cancelVoiceSession();
        setVoiceState('idle');
        return;
      }
      if (capturePhaseRef.current !== 'recording') return;

      if (reason === 'no_speech') {
        cancelVoiceSession();
        showVoiceNotice("I didn't hear anything.");
        return;
      }

      const session = voiceSessionRef.current;
      const isStale = () => voiceSessionRef.current !== session;
      const controller = new AbortController();
      voiceAbortRef.current = controller;
      capturePhaseRef.current = 'processing';
      setVoiceState('transcribing');

      try {
        const recorded = await recorder.stop();
        if (isStale()) return;
        const { text } = await voiceClient.transcribeAudio(
          recorded.blob,
          recorded.mimeType,
          controller.signal,
        );
        if (isStale()) return;

        const parsed = parseVoiceCommand(text);
        if (parsed.type === 'empty') {
          capturePhaseRef.current = 'idle';
          showVoiceNotice("I didn't catch that.");
          return;
        }

        dispatchAndSync({
          type: 'SET_VOICE_TRANSCRIPT',
          transcript: text.trim(),
          lastCommand: parsed.type,
          timestamp: new Date().toISOString(),
        });

        const reply = await runVoiceCommand(parsed, controller.signal);
        if (isStale()) return;
        capturePhaseRef.current = 'idle';
        if (reply) {
          // The command has already run; speech continues on its own.
          void speakText(reply);
        } else {
          setVoiceState('idle');
        }
      } catch (err) {
        if (isStale()) return;
        capturePhaseRef.current = 'idle';
        showVoiceError(err, 'Voice processing failed.');
      }
    },
    [
      cancelVoiceSession,
      dispatchAndSync,
      role,
      runVoiceCommand,
      setVoiceState,
      showVoiceError,
      showVoiceNotice,
      speakText,
    ],
  );

  finishVoiceCaptureRef.current = finishVoiceCapture;

  const toggleListening = useCallback(() => {
    if (role === 'sidebar') {
      void forwardCommand({ type: 'voice_toggle' });
      return;
    }
    toggleVoiceCapture();
  }, [forwardCommand, role, toggleVoiceCapture]);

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
    voiceState: state.voice.state,
    listening: state.listening,
    sidebarVisible: state.sidebarVisible,
    toggleListening,
    setListening,
    stopSpeaking,
    subscribeAudioLevel,
    clearVoiceError,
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
