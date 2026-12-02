//! Native-layer glue: window vibrancy, Dock/taskbar hiding and work-area lookup.
//! This is the one place actual visual behaviour lives below the toolkit.

use iced::window::raw_window_handle::HasWindowHandle;
use iced::{Point, Size};

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct WorkArea {
    pub origin: Point,
    pub size: Size,
}

pub const ORB_SIZE: f32 = 96.0;
pub const ORB_MARGIN: f32 = 24.0;
pub const PANEL_WIDTH: f32 = 380.0;
pub const PANEL_GAP: f32 = 12.0;

/// Bottom-right corner of the work area, inset by `ORB_MARGIN`.
pub fn orb_default_position(area: WorkArea) -> Point {
    Point::new(
        area.origin.x + area.size.width - ORB_SIZE - ORB_MARGIN,
        area.origin.y + area.size.height - ORB_SIZE - ORB_MARGIN,
    )
}

/// Panel anchored above the orb, right-aligned; flips below when there is no
/// room above, and is clamped inside the work area.
pub fn panel_position(orb: Point, panel_height: f32, area: WorkArea) -> Point {
    let mut x = orb.x + ORB_SIZE - PANEL_WIDTH;
    let above = orb.y - PANEL_GAP - panel_height;
    let mut y = if above >= area.origin.y { above } else { orb.y + ORB_SIZE + PANEL_GAP };
    let max_x = area.origin.x + area.size.width - PANEL_WIDTH;
    let max_y = area.origin.y + area.size.height - panel_height;
    x = x.clamp(area.origin.x, max_x.max(area.origin.x));
    y = y.clamp(area.origin.y, max_y.max(area.origin.y));
    Point::new(x, y)
}

/// Work area of the primary display in logical points (top-left origin).
pub fn primary_work_area() -> Option<WorkArea> {
    imp::primary_work_area()
}

/// Hides the app from the Dock (macOS) — the orb is an overlay, not an app window.
pub fn hide_from_dock() {
    imp::hide_from_dock();
}

/// Brings this (Dock-less) app forward so its newly opened window can take key
/// focus. Without it an Accessory app's panel opens unfocused and never gets keys.
pub fn activate_app() {
    imp::activate_app();
}

/// Applies the frosted native material behind a transparent window and, on macOS,
/// disables the NSWindow drop shadow (the orb spec is `shadow: false`).
pub fn apply_vibrancy(window: &dyn HasWindowHandle, corner_radius: f64) {
    let result: Result<(), String> = {
        // macOS: window-vibrancy inserts an NSVisualEffectView as a subview of the
        // content view, which paints *over* iced's CAMetalLayer and hides the orb.
        // The frosted background comes from `window::Settings::blur` instead
        // (winit's behind-window blur), which sits under the content.
        #[cfg(target_os = "macos")]
        {
            let _ = corner_radius;
            Ok(())
        }
        #[cfg(target_os = "windows")]
        {
            let _ = corner_radius;
            window_vibrancy::apply_acrylic(window, Some((18, 18, 22, 160)))
                .or_else(|_| window_vibrancy::apply_mica(window, Some(true)))
                .map_err(|e| e.to_string())
        }
        #[cfg(not(any(target_os = "macos", target_os = "windows")))]
        {
            let _ = (window, corner_radius);
            Ok(())
        }
    };
    if let Err(e) = result {
        eprintln!("[dice] vibrancy unavailable: {e}");
    }
    #[cfg(target_os = "macos")]
    imp::disable_shadow(window);
}

#[cfg(target_os = "macos")]
mod imp {
    use super::WorkArea;
    use iced::{Point, Size};
    use objc2::MainThreadMarker;
    use objc2_app_kit::{NSApplication, NSApplicationActivationPolicy, NSScreen};

    pub fn primary_work_area() -> Option<WorkArea> {
        let mtm = MainThreadMarker::new()?;
        let screens = NSScreen::screens(mtm);
        // screens[0] is the primary display (menu bar); its frame origin is (0,0).
        let primary = screens.firstObject()?;
        let frame = primary.frame();
        let visible = primary.visibleFrame();
        // AppKit is bottom-left origin; convert to top-left.
        let top = frame.size.height - (visible.origin.y + visible.size.height);
        Some(WorkArea {
            origin: Point::new(visible.origin.x as f32, top as f32),
            size: Size::new(visible.size.width as f32, visible.size.height as f32),
        })
    }

    pub fn disable_shadow(window: &dyn iced::window::raw_window_handle::HasWindowHandle) {
        use iced::window::raw_window_handle::RawWindowHandle;
        let Ok(handle) = window.window_handle() else { return };
        if let RawWindowHandle::AppKit(h) = handle.as_raw() {
            // SAFETY: the handle's ns_view is a live NSView owned by the window for this call.
            let view: &objc2_app_kit::NSView = unsafe { h.ns_view.cast().as_ref() };
            if let Some(win) = view.window() {
                win.setHasShadow(false);
            }
        }
    }

    pub fn hide_from_dock() {
        if let Some(mtm) = MainThreadMarker::new() {
            NSApplication::sharedApplication(mtm).setActivationPolicy(NSApplicationActivationPolicy::Accessory);
        }
    }

    pub fn activate_app() {
        if let Some(mtm) = MainThreadMarker::new() {
            #[allow(deprecated)]
            NSApplication::sharedApplication(mtm).activateIgnoringOtherApps(true);
        }
    }
}

#[cfg(target_os = "windows")]
mod imp {
    use super::WorkArea;
    use iced::{Point, Size};
    use windows_sys::Win32::Foundation::RECT;
    use windows_sys::Win32::UI::HiDpi::GetDpiForSystem;
    use windows_sys::Win32::UI::WindowsAndMessaging::{SystemParametersInfoW, SPI_GETWORKAREA};

    pub fn primary_work_area() -> Option<WorkArea> {
        let mut rect = RECT { left: 0, top: 0, right: 0, bottom: 0 };
        // SAFETY: SPI_GETWORKAREA writes one RECT into the provided pointer.
        let ok = unsafe { SystemParametersInfoW(SPI_GETWORKAREA, 0, (&mut rect as *mut RECT).cast(), 0) };
        if ok == 0 {
            return None;
        }
        // SAFETY: no preconditions.
        let scale = unsafe { GetDpiForSystem() } as f32 / 96.0;
        Some(WorkArea {
            origin: Point::new(rect.left as f32 / scale, rect.top as f32 / scale),
            size: Size::new((rect.right - rect.left) as f32 / scale, (rect.bottom - rect.top) as f32 / scale),
        })
    }

    pub fn hide_from_dock() {}
    pub fn activate_app() {}
}

#[cfg(not(any(target_os = "macos", target_os = "windows")))]
mod imp {
    use super::WorkArea;
    pub fn primary_work_area() -> Option<WorkArea> {
        None
    }
    pub fn hide_from_dock() {}
    pub fn activate_app() {}
}

#[cfg(test)]
mod tests {
    use super::*;

    const AREA: WorkArea = WorkArea { origin: Point::new(0.0, 25.0), size: Size::new(1440.0, 850.0) };

    #[test]
    fn orb_defaults_to_bottom_right_with_margin() {
        assert_eq!(orb_default_position(AREA), Point::new(1440.0 - 96.0 - 24.0, 25.0 + 850.0 - 96.0 - 24.0));
    }

    #[test]
    fn panel_sits_above_orb_right_aligned() {
        let orb = orb_default_position(AREA);
        let p = panel_position(orb, 420.0, AREA);
        assert_eq!(p.x, orb.x + ORB_SIZE - PANEL_WIDTH);
        assert_eq!(p.y, orb.y - PANEL_GAP - 420.0);
    }

    #[test]
    fn panel_flips_below_and_clamps_when_orb_near_top_left() {
        let orb = Point::new(0.0, 30.0);
        let p = panel_position(orb, 420.0, AREA);
        assert_eq!(p.x, 0.0, "clamped to left edge");
        assert_eq!(p.y, 30.0 + ORB_SIZE + PANEL_GAP, "flipped below");
    }
}
