mod position;
mod shortcuts;
mod windows;

use position::{get_orb_position, restore_orb_position, save_orb_position, schedule_orb_position_save, PositionState};
use shortcuts::{get_shortcut_status, init_voice_shortcut, update_voice_shortcut, ShortcutState};
use tauri::{Manager, WindowEvent};
use windows::{
    broadcast_state, hide_sidebar, hide_sidebar_internal, is_sidebar_visible,
    open_sidebar_near_orb, toggle_sidebar, SidebarState,
};

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_global_shortcut::Builder::new().build())
        .manage(PositionState::default())
        .manage(SidebarState::default())
        .manage(ShortcutState::default())
        .invoke_handler(tauri::generate_handler![
            get_orb_position,
            save_orb_position,
            toggle_sidebar,
            open_sidebar_near_orb,
            hide_sidebar,
            is_sidebar_visible,
            broadcast_state,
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
        .run(tauri::generate_context!())
        .expect("error while running DICE Tauri application");
}
