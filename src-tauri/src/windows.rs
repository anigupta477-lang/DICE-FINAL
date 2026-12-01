use serde::Serialize;
use std::sync::Mutex;
use std::time::{Duration, Instant};
use tauri::{AppHandle, Emitter, Manager, PhysicalPosition, PhysicalSize, State};

pub const EVENT_SIDEBAR_VISIBILITY: &str = "dice://sidebar-visibility";
pub const EVENT_STATE_SYNC: &str = "dice://state-sync";
pub const EVENT_RESEARCH_COMMAND: &str = "dice://research-command";
pub const EVENT_STATE_SYNC_REQUEST: &str = "dice://state-sync-request";

const SIDEBAR_GAP: i32 = 12;
const MONITOR_EDGE_PADDING: i32 = 12;
const FOCUS_GRACE_MS: u64 = 200;

#[derive(Debug, Clone, Serialize)]
pub struct SidebarVisibilityPayload {
    pub visible: bool,
}

#[derive(Default)]
pub struct SidebarState {
    last_opened_at: Mutex<Option<Instant>>,
}

impl SidebarState {
    pub fn mark_opened(&self) {
        if let Ok(mut guard) = self.last_opened_at.lock() {
            *guard = Some(Instant::now());
        }
    }

    pub fn is_within_focus_grace(&self) -> bool {
        if let Ok(guard) = self.last_opened_at.lock() {
            if let Some(opened_at) = *guard {
                return opened_at.elapsed() < Duration::from_millis(FOCUS_GRACE_MS);
            }
        }
        false
    }
}

fn emit_sidebar_visibility(app: &AppHandle, visible: bool) {
    let _ = app.emit(
        EVENT_SIDEBAR_VISIBILITY,
        SidebarVisibilityPayload { visible },
    );
}

pub fn hide_sidebar_internal(app: &AppHandle) -> Result<(), String> {
    let sidebar = app
        .get_webview_window("sidebar")
        .ok_or_else(|| "Sidebar window not found".to_string())?;
    sidebar
        .hide()
        .map_err(|e| format!("Failed to hide sidebar: {e}"))?;
    emit_sidebar_visibility(app, false);
    Ok(())
}

pub fn open_sidebar_near_orb_internal(
    app: &AppHandle,
    state: &SidebarState,
) -> Result<(), String> {
    let orb = app
        .get_webview_window("orb")
        .ok_or_else(|| "Orb window not found".to_string())?;
    let sidebar = app
        .get_webview_window("sidebar")
        .ok_or_else(|| "Sidebar window not found".to_string())?;

    let orb_pos = orb
        .outer_position()
        .map_err(|e| format!("Failed to get orb position: {e}"))?;
    let orb_size = orb
        .outer_size()
        .unwrap_or(PhysicalSize::new(112, 112));
    let sidebar_size = sidebar
        .outer_size()
        .unwrap_or(PhysicalSize::new(396, 600));

    let monitor = orb
        .current_monitor()
        .ok()
        .flatten()
        .or_else(|| orb.primary_monitor().ok().flatten());

    let (mut target_x, mut target_y) = if let Some(monitor) = monitor {
        let work_area = monitor.work_area();
        let area_x = work_area.position.x;
        let area_y = work_area.position.y;
        let area_w = work_area.size.width as i32;
        let area_h = work_area.size.height as i32;

        let orb_w = orb_size.width as i32;
        let orb_h = orb_size.height as i32;
        let side_w = sidebar_size.width as i32;
        let side_h = sidebar_size.height as i32;

        let orb_center_x = orb_pos.x + orb_w / 2;
        let monitor_center_x = area_x + area_w / 2;

        let raw_x = if orb_center_x >= monitor_center_x {
            orb_pos.x - side_w - SIDEBAR_GAP
        } else {
            orb_pos.x + orb_w + SIDEBAR_GAP
        };
        let raw_y = orb_pos.y + (orb_h - side_h) / 2;

        let min_x = area_x + MONITOR_EDGE_PADDING;
        let max_x = (area_x + area_w - side_w - MONITOR_EDGE_PADDING).max(min_x);
        let min_y = area_y + MONITOR_EDGE_PADDING;
        let max_y = (area_y + area_h - side_h - MONITOR_EDGE_PADDING).max(min_y);

        (raw_x.clamp(min_x, max_x), raw_y.clamp(min_y, max_y))
    } else {
        (
            orb_pos.x - sidebar_size.width as i32 - SIDEBAR_GAP,
            orb_pos.y + (orb_size.height as i32 - sidebar_size.height as i32) / 2,
        )
    };

    target_x = target_x.max(0);
    target_y = target_y.max(0);

    sidebar
        .set_position(PhysicalPosition::new(target_x, target_y))
        .map_err(|e| format!("Failed to position sidebar: {e}"))?;

    state.mark_opened();

    sidebar
        .show()
        .map_err(|e| format!("Failed to show sidebar: {e}"))?;
    let _ = sidebar.set_focus();
    emit_sidebar_visibility(app, true);
    let _ = app.emit_to("orb", EVENT_STATE_SYNC_REQUEST, ());
    Ok(())
}

#[tauri::command]
pub fn open_sidebar_near_orb(
    app: AppHandle,
    state: State<'_, SidebarState>,
) -> Result<(), String> {
    open_sidebar_near_orb_internal(&app, &state)
}

#[tauri::command]
pub fn hide_sidebar(app: AppHandle) -> Result<(), String> {
    hide_sidebar_internal(&app)
}

#[tauri::command]
pub fn is_sidebar_visible(app: AppHandle) -> Result<bool, String> {
    let sidebar = app
        .get_webview_window("sidebar")
        .ok_or_else(|| "Sidebar window not found".to_string())?;
    sidebar
        .is_visible()
        .map_err(|e| format!("Failed to check sidebar visibility: {e}"))
}

#[tauri::command]
pub fn toggle_sidebar(
    app: AppHandle,
    state: State<'_, SidebarState>,
) -> Result<bool, String> {
    let currently_visible = is_sidebar_visible(app.clone())?;
    if currently_visible {
        hide_sidebar_internal(&app)?;
        Ok(false)
    } else {
        open_sidebar_near_orb_internal(&app, &state)?;
        Ok(true)
    }
}

#[tauri::command]
pub fn broadcast_state(app: AppHandle, payload: serde_json::Value) -> Result<(), String> {
    app.emit_to("sidebar", EVENT_STATE_SYNC, payload)
        .map_err(|e| format!("Failed to broadcast state: {e}"))
}

#[tauri::command]
pub fn dispatch_research_command(app: AppHandle, payload: serde_json::Value) -> Result<(), String> {
    app.emit_to("orb", EVENT_RESEARCH_COMMAND, payload)
        .map_err(|e| format!("Failed to dispatch research command: {e}"))
}

#[tauri::command]
pub fn request_state_sync(app: AppHandle) -> Result<(), String> {
    app.emit_to("orb", EVENT_STATE_SYNC_REQUEST, ())
        .map_err(|e| format!("Failed to request state sync: {e}"))
}
