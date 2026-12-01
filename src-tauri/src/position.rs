use serde::{Deserialize, Serialize};
use std::fs;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Mutex;
use std::time::Duration;
use tauri::{AppHandle, Manager, PhysicalPosition, PhysicalSize, WebviewWindow};

const ORB_POS_FILE: &str = "orb-position.json";
const DEFAULT_MARGIN_RIGHT: i32 = 48;
const DEFAULT_MARGIN_BOTTOM: i32 = 96;
const MOVE_DEBOUNCE_MS: u64 = 250;

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
pub struct OrbPosition {
    pub x: i32,
    pub y: i32,
}

pub struct PositionState {
    pending: Mutex<Option<OrbPosition>>,
    seq: AtomicU64,
}

impl Default for PositionState {
    fn default() -> Self {
        Self {
            pending: Mutex::new(None),
            seq: AtomicU64::new(0),
        }
    }
}

fn position_file_path(app: &AppHandle) -> Result<PathBuf, String> {
    let dir = app
        .path()
        .app_data_dir()
        .map_err(|e| format!("Failed to resolve app_data_dir: {e}"))?;
    Ok(dir.join(ORB_POS_FILE))
}

fn read_saved_position(app: &AppHandle) -> Option<OrbPosition> {
    let path = position_file_path(app).ok()?;
    let contents = fs::read_to_string(path).ok()?;
    serde_json::from_str::<OrbPosition>(&contents).ok()
}

pub fn write_position_to_disk(app: &AppHandle, pos: OrbPosition) -> Result<(), String> {
    let path = position_file_path(app)?;
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)
            .map_err(|e| format!("Failed to create app data dir: {e}"))?;
    }
    let json = serde_json::to_string_pretty(&pos)
        .map_err(|e| format!("Failed to serialize orb position: {e}"))?;
    fs::write(&path, json).map_err(|e| format!("Failed to write orb position: {e}"))
}

fn clamp_to_work_area(
    pos: OrbPosition,
    orb_size: PhysicalSize<u32>,
    area_pos: PhysicalPosition<i32>,
    area_size: PhysicalSize<u32>,
) -> OrbPosition {
    let min_x = area_pos.x;
    let max_x = (area_pos.x + area_size.width as i32 - orb_size.width as i32).max(min_x);
    let min_y = area_pos.y;
    let max_y = (area_pos.y + area_size.height as i32 - orb_size.height as i32).max(min_y);

    OrbPosition {
        x: pos.x.clamp(min_x, max_x),
        y: pos.y.clamp(min_y, max_y),
    }
}

fn default_position_in_work_area(
    orb_size: PhysicalSize<u32>,
    area_pos: PhysicalPosition<i32>,
    area_size: PhysicalSize<u32>,
) -> OrbPosition {
    let raw = OrbPosition {
        x: area_pos.x + area_size.width as i32 - orb_size.width as i32 - DEFAULT_MARGIN_RIGHT,
        y: area_pos.y + area_size.height as i32 - orb_size.height as i32 - DEFAULT_MARGIN_BOTTOM,
    };
    clamp_to_work_area(raw, orb_size, area_pos, area_size)
}

pub fn restore_orb_position(app: &AppHandle, orb: &WebviewWindow) {
    let orb_size = orb
        .outer_size()
        .unwrap_or(PhysicalSize::new(112, 112));

    let monitor = orb
        .current_monitor()
        .ok()
        .flatten()
        .or_else(|| orb.primary_monitor().ok().flatten());

    let Some(monitor) = monitor else {
        if let Some(saved) = read_saved_position(app) {
            let _ = orb.set_position(PhysicalPosition::new(saved.x, saved.y));
        }
        return;
    };

    let work_area = monitor.work_area();
    let area_pos = work_area.position;
    let area_size = work_area.size;

    let target = match read_saved_position(app) {
        Some(saved) => clamp_to_work_area(saved, orb_size, area_pos, area_size),
        None => default_position_in_work_area(orb_size, area_pos, area_size),
    };

    let _ = orb.set_position(PhysicalPosition::new(target.x, target.y));
}

pub fn schedule_orb_position_save(app: &AppHandle, pos: PhysicalPosition<i32>) {
    let state = app.state::<PositionState>();
    {
        if let Ok(mut guard) = state.pending.lock() {
            *guard = Some(OrbPosition { x: pos.x, y: pos.y });
        }
    }
    let ticket = state.seq.fetch_add(1, Ordering::SeqCst) + 1;
    let app_handle = app.clone();

    std::thread::spawn(move || {
        std::thread::sleep(Duration::from_millis(MOVE_DEBOUNCE_MS));
        let state = app_handle.state::<PositionState>();
        if state.seq.load(Ordering::SeqCst) != ticket {
            return;
        }
        let pos_to_save = state.pending.lock().ok().and_then(|g| *g);
        if let Some(pos) = pos_to_save {
            let _ = write_position_to_disk(&app_handle, pos);
        }
    });
}

#[tauri::command]
pub fn get_orb_position(app: AppHandle) -> Result<OrbPosition, String> {
    let orb = app
        .get_webview_window("orb")
        .ok_or_else(|| "Orb window not found".to_string())?;
    let pos = orb
        .outer_position()
        .map_err(|e| format!("Failed to read orb position: {e}"))?;
    Ok(OrbPosition { x: pos.x, y: pos.y })
}

#[tauri::command]
pub fn save_orb_position(app: AppHandle, x: i32, y: i32) -> Result<OrbPosition, String> {
    let pos = OrbPosition { x, y };
    write_position_to_disk(&app, pos)?;
    Ok(pos)
}
