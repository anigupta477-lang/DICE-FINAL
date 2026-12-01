import { invoke } from '@tauri-apps/api/core';
import { emit, listen, type UnlistenFn } from '@tauri-apps/api/event';
import { getCurrentWindow } from '@tauri-apps/api/window';
import type { ClientCommand, ShortcutStatus } from '../types/dice';

export interface OrbPosition {
  x: number;
  y: number;
}

export interface SidebarVisibilityPayload {
  visible: boolean;
}

export interface BackendStatusPayload {
  ready: boolean;
  managed: boolean;
  error: string | null;
}

export interface SidecarStatusPayload {
  ready: boolean;
  url: string;
  token: string;
  managed: boolean;
  error: string | null;
}

export interface RamCategoryStats {
  current: number | null;
  baseline: number | null;
  peak: number | null;
}

export interface RamSnapshot {
  desktop_app: RamCategoryStats;
  backend: RamCategoryStats;
  playwright_chromium: RamCategoryStats;
  system_total_bytes: number;
}

export interface VoiceHotkeyPayload {
  state: 'pressed' | 'released';
}

export type ResearchCommandMessage =
  | Exclude<ClientCommand, { type: 'ping' | 'browser_result' }>
  | { type: 'voice_toggle' }
  | { type: 'voice_stop_speaking' };

export const DICE_EVENTS = {
  SIDEBAR_VISIBILITY: 'dice://sidebar-visibility',
  VOICE_TOGGLE: 'dice://voice-toggle',
  VOICE_HOTKEY: 'dice://voice-hotkey',
  STATE_SYNC: 'dice://state-sync',
  RESEARCH_COMMAND: 'dice://research-command',
  STATE_SYNC_REQUEST: 'dice://state-sync-request',
  BACKEND_STATUS: 'dice://backend-status',
} as const;

export function isTauriRuntime(): boolean {
  return typeof window !== 'undefined' && '__TAURI_INTERNALS__' in window;
}

const noopUnlisten: UnlistenFn = () => {};

export async function safeInvoke<T>(
  command: string,
  args?: Record<string, unknown>,
  fallback?: T,
): Promise<T> {
  if (!isTauriRuntime()) {
    return fallback as T;
  }
  return invoke<T>(command, args);
}

export async function safeListen<T>(
  eventName: string,
  handler: (payload: T) => void,
): Promise<UnlistenFn> {
  if (!isTauriRuntime()) {
    return noopUnlisten;
  }
  return listen<T>(eventName, (event) => {
    handler(event.payload);
  });
}

export async function safeEmit<T>(eventName: string, payload?: T): Promise<void> {
  if (!isTauriRuntime()) {
    return;
  }
  await emit(eventName, payload);
}

export async function getOrbPosition(): Promise<OrbPosition> {
  return safeInvoke<OrbPosition>('get_orb_position', undefined, { x: 0, y: 0 });
}

export async function saveOrbPosition(x: number, y: number): Promise<OrbPosition> {
  return safeInvoke<OrbPosition>('save_orb_position', { x, y }, { x, y });
}

export async function toggleSidebar(): Promise<boolean> {
  return safeInvoke<boolean>('toggle_sidebar', undefined, false);
}

export async function openSidebarNearOrb(): Promise<void> {
  await safeInvoke<void>('open_sidebar_near_orb');
}

export async function hideSidebar(): Promise<void> {
  await safeInvoke<void>('hide_sidebar');
}

export async function isSidebarVisible(): Promise<boolean> {
  return safeInvoke<boolean>('is_sidebar_visible', undefined, false);
}

export async function broadcastState<T>(payload: T): Promise<void> {
  await safeInvoke<void>('broadcast_state', { payload });
}

export async function getShortcutStatus(): Promise<ShortcutStatus> {
  return safeInvoke<ShortcutStatus>('get_shortcut_status', undefined, {
    shortcut: 'Alt+Space',
    registered: false,
    error: null,
  });
}

export async function updateVoiceShortcut(shortcut: string): Promise<ShortcutStatus> {
  return safeInvoke<ShortcutStatus>(
    'update_voice_shortcut',
    { shortcut },
    { shortcut, registered: false, error: null },
  );
}

export async function startOrbDrag(): Promise<void> {
  if (!isTauriRuntime()) {
    return;
  }
  await getCurrentWindow().startDragging();
}

export function onSidebarVisibility(
  handler: (payload: SidebarVisibilityPayload) => void,
): Promise<UnlistenFn> {
  return safeListen<SidebarVisibilityPayload>(DICE_EVENTS.SIDEBAR_VISIBILITY, handler);
}

export function onVoiceToggle(handler: () => void): Promise<UnlistenFn> {
  return safeListen<null>(DICE_EVENTS.VOICE_TOGGLE, () => handler());
}

export function onVoiceHotkey(
  handler: (payload: VoiceHotkeyPayload) => void,
): Promise<UnlistenFn> {
  return safeListen<VoiceHotkeyPayload>(DICE_EVENTS.VOICE_HOTKEY, handler);
}

export function onStateSync<T>(handler: (payload: T) => void): Promise<UnlistenFn> {
  return safeListen<T>(DICE_EVENTS.STATE_SYNC, handler);
}

export async function dispatchResearchCommand(command: ResearchCommandMessage): Promise<void> {
  await safeInvoke<void>('dispatch_research_command', { payload: command });
}

export async function requestStateSync(): Promise<void> {
  await safeInvoke<void>('request_state_sync');
}

export async function getBackendStatus(): Promise<BackendStatusPayload> {
  return safeInvoke<BackendStatusPayload>('get_backend_status', undefined, {
    ready: false,
    managed: false,
    error: null,
  });
}

export async function getSidecarStatus(): Promise<SidecarStatusPayload> {
  return safeInvoke<SidecarStatusPayload>('get_sidecar_status', undefined, {
    ready: false,
    url: 'http://127.0.0.1:8765',
    token: '',
    managed: false,
    error: null,
  });
}

export async function getRamSnapshot(): Promise<RamSnapshot | null> {
  return safeInvoke<RamSnapshot | null>('get_ram_snapshot', undefined, null);
}

export function onResearchCommand(
  handler: (payload: ResearchCommandMessage) => void,
): Promise<UnlistenFn> {
  return safeListen<ResearchCommandMessage>(DICE_EVENTS.RESEARCH_COMMAND, handler);
}

export function onStateSyncRequest(handler: () => void): Promise<UnlistenFn> {
  return safeListen<null>(DICE_EVENTS.STATE_SYNC_REQUEST, () => handler());
}

export function onBackendStatus(
  handler: (payload: BackendStatusPayload) => void,
): Promise<UnlistenFn> {
  return safeListen<BackendStatusPayload>(DICE_EVENTS.BACKEND_STATUS, handler);
}
