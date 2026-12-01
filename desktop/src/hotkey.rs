//! Alt+Space global shortcut via `global-hotkey` (tauri-apps, MIT/Apache).
//! The manager must be created on the main thread and kept alive; presses are
//! relayed into an iced subscription.

use futures::channel::mpsc;
use futures::StreamExt;
use global_hotkey::hotkey::{Code, HotKey, Modifiers};
use global_hotkey::{GlobalHotKeyEvent, GlobalHotKeyManager, HotKeyState};
use iced::Subscription;
use std::sync::Mutex;

pub const SHORTCUT_LABEL: &str = "Alt+Space";

static RECEIVER: Mutex<Option<mpsc::UnboundedReceiver<()>>> = Mutex::new(None);

pub struct Hotkey {
    _manager: GlobalHotKeyManager,
}

/// Registers Alt+Space. Returns the guard to keep alive, or a readable error.
pub fn register() -> Result<Hotkey, String> {
    let manager = GlobalHotKeyManager::new().map_err(|e| format!("hotkey manager: {e}"))?;
    let hotkey = HotKey::new(Some(Modifiers::ALT), Code::Space);
    manager
        .register(hotkey)
        .map_err(|e| {
            eprintln!("[dice] hotkey register failed: {e}");
            format!("{SHORTCUT_LABEL} is in use by another app \u{2014} click the orb to open DICE.")
        })?;

    let (tx, rx) = mpsc::unbounded();
    *RECEIVER.lock().map_err(|_| "hotkey lock poisoned")? = Some(rx);
    let id = hotkey.id();
    GlobalHotKeyEvent::set_event_handler(Some(move |event: GlobalHotKeyEvent| {
        if event.id == id && event.state == HotKeyState::Pressed {
            let _ = tx.unbounded_send(());
        }
    }));
    Ok(Hotkey { _manager: manager })
}

/// Emits `()` on every Alt+Space press.
pub fn subscription() -> Subscription<()> {
    Subscription::run(|| {
        let rx = RECEIVER.lock().ok().and_then(|mut g| g.take());
        futures::stream::iter(rx).flatten()
    })
}
