use serde::{Deserialize, Serialize};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use tauri::{AppHandle, Emitter, State};
use tauri_plugin_global_shortcut::{GlobalShortcutExt, Shortcut, ShortcutState as PluginShortcutState};

pub const DEFAULT_VOICE_SHORTCUT: &str = "Alt+Space";
pub const EVENT_VOICE_TOGGLE: &str = "dice://voice-toggle";
pub const EVENT_VOICE_HOTKEY: &str = "dice://voice-hotkey";

#[derive(Debug, Clone, Serialize)]
pub struct VoiceHotkeyPayload {
    pub state: &'static str,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ShortcutStatus {
    pub shortcut: String,
    pub registered: bool,
    pub error: Option<String>,
}

pub struct ShortcutState {
    status: Mutex<ShortcutStatus>,
}

impl Default for ShortcutState {
    fn default() -> Self {
        Self {
            status: Mutex::new(ShortcutStatus {
                shortcut: DEFAULT_VOICE_SHORTCUT.to_string(),
                registered: false,
                error: None,
            }),
        }
    }
}

fn register_shortcut_inner(app: &AppHandle, shortcut_str: &str) -> ShortcutStatus {
    let parsed: Shortcut = match shortcut_str.parse() {
        Ok(s) => s,
        Err(e) => {
            return ShortcutStatus {
                shortcut: shortcut_str.to_string(),
                registered: false,
                error: Some(format!("Invalid shortcut '{shortcut_str}': {e}")),
            };
        }
    };

    let is_pressed = Arc::new(AtomicBool::new(false));

    match app.global_shortcut().on_shortcut(parsed, move |app, _shortcut, event| {
        match event.state {
            PluginShortcutState::Pressed => {
                if !is_pressed.swap(true, Ordering::SeqCst) {
                    let _ = app.emit(EVENT_VOICE_HOTKEY, VoiceHotkeyPayload { state: "pressed" });
                }
            }
            PluginShortcutState::Released => {
                if is_pressed.swap(false, Ordering::SeqCst) {
                    let _ = app.emit(EVENT_VOICE_HOTKEY, VoiceHotkeyPayload { state: "released" });
                }
            }
        }
    }) {
        Ok(()) => ShortcutStatus {
            shortcut: shortcut_str.to_string(),
            registered: true,
            error: None,
        },
        Err(e) => ShortcutStatus {
            shortcut: shortcut_str.to_string(),
            registered: false,
            error: Some(format!("Failed to register '{shortcut_str}': {e}")),
        },
    }
}

pub fn init_voice_shortcut(app: &AppHandle, state: &ShortcutState) {
    let status = register_shortcut_inner(app, DEFAULT_VOICE_SHORTCUT);
    if let Ok(mut guard) = state.status.lock() {
        *guard = status;
    }
}

#[tauri::command]
pub fn get_shortcut_status(state: State<'_, ShortcutState>) -> Result<ShortcutStatus, String> {
    state
        .status
        .lock()
        .map(|g| g.clone())
        .map_err(|_| "Shortcut state lock poisoned".to_string())
}

#[tauri::command]
pub fn update_voice_shortcut(
    app: AppHandle,
    state: State<'_, ShortcutState>,
    shortcut: String,
) -> Result<ShortcutStatus, String> {
    let previous = state
        .status
        .lock()
        .map(|g| g.clone())
        .map_err(|_| "Shortcut state lock poisoned".to_string())?;

    if previous.registered {
        if let Ok(prev_parsed) = previous.shortcut.parse::<Shortcut>() {
            let _ = app.global_shortcut().unregister(prev_parsed);
        }
    }

    let next_status = register_shortcut_inner(&app, shortcut.trim());
    if let Ok(mut guard) = state.status.lock() {
        *guard = next_status.clone();
    }

    Ok(next_status)
}
