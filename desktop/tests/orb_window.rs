use dice::app::orb_window_settings;
use iced::{window, Point, Size};

#[test]
fn orb_window_is_transparent_overlay() {
    let s = orb_window_settings(Point::new(100.0, 200.0));
    assert!(s.transparent);
    assert!(!s.decorations);
    assert!(!s.resizable);
    assert!(!s.exit_on_close_request);
    assert_eq!(s.level, window::Level::AlwaysOnTop);
    assert_eq!(s.size, Size::new(96.0, 96.0));
    assert!(matches!(s.position, window::Position::Specific(p) if p == Point::new(100.0, 200.0)));
    #[cfg(target_os = "windows")]
    {
        assert!(s.platform_specific.skip_taskbar);
        assert!(!s.platform_specific.undecorated_shadow);
    }
}

/// Manual QA (headful only), run `cargo run` and verify:
/// 1. No Dock icon (macOS) / taskbar entry (Windows); a 96x96 frosted orb sits bottom-right, no shadow.
/// 2. Drag the orb; relaunch: it reappears at the saved spot (orb.json in the config dir).
/// 3. Click the orb: panel opens above it, right-aligned. Click elsewhere: panel closes;
///    clicking the orb right after does not reopen it instantly.
/// 4. Alt+Space opens the panel and focuses the query box.
/// 5. With backend up: badge shows Connected; Ask runs research; orb animates, then idles.
/// 6. Idle orb CPU is ~0 in Activity Monitor / Task Manager.
/// 7. "Quit DICE" stops backend and sidecar children.
#[test]
#[ignore = "manual headful QA"]
fn manual_qa_checklist() {}
