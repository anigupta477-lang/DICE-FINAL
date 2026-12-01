mod backend;
mod position;
mod ram_monitor;
mod shortcuts;
mod sidecar;
mod windows;

use backend::{get_backend_status, BackendState};
use position::{get_orb_position, restore_orb_position, save_orb_position, schedule_orb_position_save, PositionState};
use ram_monitor::{get_ram_snapshot, RamMonitorState};
use shortcuts::{get_shortcut_status, init_voice_shortcut, update_voice_shortcut, ShortcutState};
use sidecar::{get_sidecar_status, SidecarState};
use tauri::{Manager, WindowEvent};
use windows::{
    broadcast_state, dispatch_research_command, hide_sidebar, hide_sidebar_internal,
    is_sidebar_visible, open_sidebar_near_orb, request_state_sync, toggle_sidebar, SidebarState,
};

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_global_shortcut::Builder::new().build())
        .manage(PositionState::default())
        .manage(SidebarState::default())
        .manage(ShortcutState::default())
        .manage(BackendState::default())
        .manage(SidecarState::default())
        .manage(RamMonitorState::default())
        .invoke_handler(tauri::generate_handler![
            get_orb_position,
            save_orb_position,
            toggle_sidebar,
            open_sidebar_near_orb,
            hide_sidebar,
            is_sidebar_visible,
            broadcast_state,
            dispatch_research_command,
            request_state_sync,
            get_backend_status,
            get_sidecar_status,
            get_ram_snapshot,
            get_shortcut_status,
            update_voice_shortcut,
        ])
        .setup(|app| {
            let app_handle = app.handle();

            if let Some(orb) = app.get_webview_window("orb") {
                restore_orb_position(app_handle, &orb);
            }

            let shortcut_state = app.state::<ShortcutState>();
            init_voice_shortcut(app_handle, &shortcut_state);

            backend::start_backend_if_needed(app_handle.clone());
            sidecar::start_sidecar_if_needed(app_handle.clone());

            Ok(())
        })
        .on_window_event(|window, event| {
            let label = window.label();
            let app = window.app_handle();

            if label == "orb" {
                if let WindowEvent::Moved(pos) = event {
                    schedule_orb_position_save(app, *pos);
                }
            } else if label == "sidebar" {
                match event {
                    WindowEvent::Focused(false) => {
                        let state = app.state::<SidebarState>();
                        if !state.is_within_focus_grace() {
                            let _ = hide_sidebar_internal(app);
                        }
                    }
                    WindowEvent::CloseRequested { api, .. } => {
                        api.prevent_close();
                        let _ = hide_sidebar_internal(app);
                    }
                    _ => {}
                }
            }
        })
        .build(tauri::generate_context!())
        .expect("error while building DICE Tauri application")
        .run(|app_handle, event| {
            if let tauri::RunEvent::Exit = event {
                sidecar::shutdown_sidecar(app_handle);
                backend::shutdown_backend(app_handle);
            }
        });
}
