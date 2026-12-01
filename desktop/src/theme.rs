//! Single source of truth for colours, status chips and widget styles.

use crate::orb::OrbVisual;
use crate::protocol::{ResearchState, SourceStatus, ValidationStatus};
use iced::widget::{button, container, progress_bar, row, text, text_input};
use iced::{Background, Border, Color, Element, Shadow, Theme};

// ---------- palette ----------

pub const INK: Color = Color::from_rgb(0x18 as f32 / 255.0, 0x1C as f32 / 255.0, 0x24 as f32 / 255.0);
pub const SECONDARY: Color = Color::from_rgb(0x64 as f32 / 255.0, 0x70 as f32 / 255.0, 0x84 as f32 / 255.0);
pub const MUTED: Color = Color::from_rgb(0x8B as f32 / 255.0, 0x95 as f32 / 255.0, 0xA7 as f32 / 255.0);

pub const SURFACE: Color = Color::from_rgba(1.0, 1.0, 1.0, 0.82);
pub const SURFACE_PEARL: Color = Color::from_rgba(0.96, 0.97, 0.99, 0.85);
pub const SURFACE_MUTED: Color = Color::from_rgba(0.90, 0.92, 0.95, 0.70);
pub const HAIRLINE: Color = Color::from_rgba(0.094, 0.110, 0.141, 0.10);

pub const ACCENT_IDLE: Color = Color::from_rgb(0xC9 as f32 / 255.0, 0xD3 as f32 / 255.0, 0xE6 as f32 / 255.0);
pub const ACCENT_LISTENING: Color = Color::from_rgb(0x5B as f32 / 255.0, 0x7C as f32 / 255.0, 0xFA as f32 / 255.0);
pub const ACCENT_THINKING: Color = Color::from_rgb(0x7A as f32 / 255.0, 0x6C as f32 / 255.0, 0xF5 as f32 / 255.0);
pub const ACCENT_SPEAKING: Color = Color::from_rgb(0xA8 as f32 / 255.0, 0x5C as f32 / 255.0, 0xF0 as f32 / 255.0);
pub const ACCENT_REVIEW: Color = Color::from_rgb(0xF2 as f32 / 255.0, 0xA9 as f32 / 255.0, 0x3B as f32 / 255.0);
pub const ACCENT_COMPLETE: Color = Color::from_rgb(0x2F as f32 / 255.0, 0xA3 as f32 / 255.0, 0x6B as f32 / 255.0);
pub const ACCENT_ERROR: Color = Color::from_rgb(0xE0 as f32 / 255.0, 0x6D as f32 / 255.0, 0x53 as f32 / 255.0);

pub const SUCCESS: Color = ACCENT_COMPLETE;
pub const WARNING: Color = ACCENT_REVIEW;
pub const ERROR: Color = ACCENT_ERROR;

/// Accent colour for an orb visual state.
pub fn accent(v: OrbVisual) -> Color {
    match v {
        OrbVisual::Idle => ACCENT_IDLE,
        OrbVisual::Listening => ACCENT_LISTENING,
        OrbVisual::Thinking => ACCENT_THINKING,
        OrbVisual::Speaking => ACCENT_SPEAKING,
        OrbVisual::Review => ACCENT_REVIEW,
        OrbVisual::Complete => ACCENT_COMPLETE,
        OrbVisual::Error => ACCENT_ERROR,
    }
}

/// Accent safe to use as a fill behind white text: the pale idle pearl is
/// replaced by the listening blue.
pub fn control_accent(v: OrbVisual) -> Color {
    if v == OrbVisual::Idle {
        ACCENT_LISTENING
    } else {
        accent(v)
    }
}

pub fn with_alpha(c: Color, a: f32) -> Color {
    Color { a, ..c }
}

// ---------- status mappings ----------

pub fn research_color(s: ResearchState) -> Color {
    match s {
        ResearchState::Idle => SECONDARY,
        ResearchState::Discovering => ACCENT_THINKING,
        ResearchState::AwaitingReview => ACCENT_REVIEW,
        ResearchState::Reviewing => ACCENT_LISTENING,
        ResearchState::Completed => SUCCESS,
        ResearchState::Failed => ERROR,
        ResearchState::Cancelled => MUTED,
    }
}

pub fn research_glyph(s: ResearchState) -> &'static str {
    match s {
        ResearchState::Idle => "\u{25CB}",
        ResearchState::Discovering => "\u{25CC}",
        ResearchState::AwaitingReview => "\u{25D4}",
        ResearchState::Reviewing => "\u{25D0}",
        ResearchState::Completed => "\u{2713}",
        ResearchState::Failed => "\u{2715}",
        ResearchState::Cancelled => "\u{2212}",
    }
}

pub fn source_style(s: SourceStatus) -> (&'static str, &'static str, Color) {
    match s {
        SourceStatus::Queued => ("\u{25CB}", "queued", MUTED),
        SourceStatus::Reviewing => ("\u{25D0}", "reviewing", ACCENT_LISTENING),
        SourceStatus::Reviewed => ("\u{25CF}", "reviewed", SUCCESS),
        SourceStatus::Skipped => ("\u{2212}", "skipped", ACCENT_REVIEW),
        SourceStatus::Failed => ("\u{2715}", "failed", ERROR),
    }
}

pub fn validation_style(s: ValidationStatus) -> (&'static str, &'static str, Color) {
    match s {
        ValidationStatus::Pending => ("\u{25CB}", "pending", MUTED),
        ValidationStatus::Running => ("\u{25D0}", "running", ACCENT_THINKING),
        ValidationStatus::Passed => ("\u{2713}", "passed", SUCCESS),
        ValidationStatus::Flagged => ("\u{26A0}", "flagged", ACCENT_REVIEW),
        ValidationStatus::Failed => ("\u{2715}", "failed", ERROR),
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Connection {
    Connected,
    Connecting,
    Offline,
}

pub fn connection_style(c: Connection) -> (&'static str, &'static str, Color) {
    match c {
        Connection::Connected => ("\u{25CF}", "Connected", SUCCESS),
        Connection::Connecting => ("\u{25CF}", "Connecting", WARNING),
        Connection::Offline => ("\u{25CF}", "Offline", ERROR),
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum VoiceChip {
    Ready,
    Listening,
    Transcribing,
    Thinking,
    Speaking,
    Error,
}

pub fn voice_style(v: VoiceChip) -> (&'static str, &'static str, Color) {
    match v {
        VoiceChip::Ready => ("\u{25CB}", "Voice ready", MUTED),
        VoiceChip::Listening => ("\u{25CF}", "Listening", ACCENT_LISTENING),
        VoiceChip::Transcribing => ("\u{25D0}", "Transcribing", ACCENT_THINKING),
        VoiceChip::Thinking => ("\u{25D0}", "Thinking", ACCENT_THINKING),
        VoiceChip::Speaking => ("\u{266A}", "Speaking", ACCENT_SPEAKING),
        VoiceChip::Error => ("\u{2715}", "Voice error", ERROR),
    }
}

/// Agent status dot: idle, running, waiting, completed, error, stopped.
pub fn agent_color(status: &str) -> Color {
    match status {
        "running" => ACCENT_LISTENING,
        "waiting" => ACCENT_REVIEW,
        "completed" => SUCCESS,
        "error" => ERROR,
        "stopped" => MUTED,
        _ => ACCENT_IDLE,
    }
}

// ---------- widgets ----------

/// Small rounded status chip: glyph + label on a tinted background.
pub fn chip<'a, M: 'a>(glyph: &'a str, label: impl text::IntoFragment<'a>, color: Color) -> Element<'a, M> {
    container(row![text(glyph).size(11).color(color), text(label).size(11).color(color)].spacing(4))
        .padding([2, 8])
        .style(move |_: &Theme| container::Style {
            background: Some(Background::Color(with_alpha(color, 0.12))),
            border: Border { color: with_alpha(color, 0.35), width: 1.0, radius: 10.0.into() },
            ..container::Style::default()
        })
        .into()
}

pub fn panel_style(_: &Theme) -> container::Style {
    container::Style {
        text_color: Some(INK),
        background: Some(Background::Color(SURFACE)),
        border: Border { color: HAIRLINE, width: 1.0, radius: 22.0.into() },
        ..container::Style::default()
    }
}

pub fn card_style(_: &Theme) -> container::Style {
    container::Style {
        background: Some(Background::Color(SURFACE_PEARL)),
        border: Border { color: HAIRLINE, width: 1.0, radius: 14.0.into() },
        ..container::Style::default()
    }
}

pub fn muted_surface_style(_: &Theme) -> container::Style {
    container::Style {
        background: Some(Background::Color(SURFACE_MUTED)),
        border: Border { color: HAIRLINE, width: 1.0, radius: 10.0.into() },
        ..container::Style::default()
    }
}

/// 3 px accent strip at the top of the panel.
pub fn accent_strip(color: Color) -> impl Fn(&Theme) -> container::Style {
    move |_| container::Style {
        background: Some(Background::Color(color)),
        border: Border { radius: 2.0.into(), ..Border::default() },
        ..container::Style::default()
    }
}

pub fn dot(color: Color) -> impl Fn(&Theme) -> container::Style {
    move |_| container::Style {
        background: Some(Background::Color(color)),
        border: Border { radius: 4.0.into(), ..Border::default() },
        ..container::Style::default()
    }
}

fn shade(c: Color, k: f32) -> Color {
    Color { r: (c.r * k).min(1.0), g: (c.g * k).min(1.0), b: (c.b * k).min(1.0), a: c.a }
}

fn filled(fill: Color, status: button::Status) -> button::Style {
    let (bg, text_color) = match status {
        button::Status::Active => (fill, Color::WHITE),
        button::Status::Hovered => (shade(fill, 1.08), Color::WHITE),
        button::Status::Pressed => (shade(fill, 0.86), Color::WHITE),
        button::Status::Disabled => (with_alpha(fill, 0.35), with_alpha(Color::WHITE, 0.85)),
    };
    button::Style {
        background: Some(Background::Color(bg)),
        text_color,
        border: Border { radius: 10.0.into(), ..Border::default() },
        shadow: Shadow::default(),
        snap: false,
    }
}

/// Accent-filled button with white text.
pub fn primary_button(accent: Color) -> impl Fn(&Theme, button::Status) -> button::Style {
    move |_, status| filled(accent, status)
}

/// Hairline-outlined button.
pub fn secondary_button(_: &Theme, status: button::Status) -> button::Style {
    let (bg, text_color, border) = match status {
        button::Status::Active => (Color::TRANSPARENT, INK, HAIRLINE),
        button::Status::Hovered => (SURFACE_MUTED, INK, with_alpha(INK, 0.25)),
        button::Status::Pressed => (with_alpha(INK, 0.12), INK, with_alpha(INK, 0.30)),
        button::Status::Disabled => (Color::TRANSPARENT, MUTED, HAIRLINE),
    };
    button::Style {
        background: Some(Background::Color(bg)),
        text_color,
        border: Border { color: border, width: 1.0, radius: 10.0.into() },
        shadow: Shadow::default(),
        snap: false,
    }
}

pub fn danger_button(_: &Theme, status: button::Status) -> button::Style {
    filled(ERROR, status)
}

/// Borderless link-style button.
pub fn link_button(_: &Theme, status: button::Status) -> button::Style {
    let text_color = match status {
        button::Status::Active => SECONDARY,
        button::Status::Hovered | button::Status::Pressed => INK,
        button::Status::Disabled => MUTED,
    };
    button::Style { background: None, text_color, border: Border::default(), shadow: Shadow::default(), snap: false }
}

/// Text input with an accent focus ring.
pub fn input_style(accent: Color) -> impl Fn(&Theme, text_input::Status) -> text_input::Style {
    move |_, status| {
        let (border_color, width) = match status {
            text_input::Status::Active => (HAIRLINE, 1.0),
            text_input::Status::Hovered => (with_alpha(INK, 0.25), 1.0),
            text_input::Status::Focused { .. } => (accent, 2.0),
            text_input::Status::Disabled => (HAIRLINE, 1.0),
        };
        text_input::Style {
            background: Background::Color(Color::from_rgba(1.0, 1.0, 1.0, 0.9)),
            border: Border { color: border_color, width, radius: 10.0.into() },
            icon: SECONDARY,
            placeholder: MUTED,
            value: INK,
            selection: with_alpha(accent, 0.30),
        }
    }
}

pub fn progress_style(accent: Color) -> impl Fn(&Theme) -> progress_bar::Style {
    move |_| progress_bar::Style {
        background: Background::Color(with_alpha(INK, 0.08)),
        bar: Background::Color(accent),
        border: Border { radius: 2.0.into(), ..Border::default() },
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn rgb8(c: Color) -> (u8, u8, u8) {
        ((c.r * 255.0).round() as u8, (c.g * 255.0).round() as u8, (c.b * 255.0).round() as u8)
    }

    #[test]
    fn orb_state_accents_match_spec() {
        assert_eq!(rgb8(accent(OrbVisual::Idle)), (0xC9, 0xD3, 0xE6));
        assert_eq!(rgb8(accent(OrbVisual::Listening)), (0x5B, 0x7C, 0xFA));
        assert_eq!(rgb8(accent(OrbVisual::Thinking)), (0x7A, 0x6C, 0xF5));
        assert_eq!(rgb8(accent(OrbVisual::Speaking)), (0xA8, 0x5C, 0xF0));
        assert_eq!(rgb8(accent(OrbVisual::Review)), (0xF2, 0xA9, 0x3B));
        assert_eq!(rgb8(accent(OrbVisual::Complete)), (0x2F, 0xA3, 0x6B));
        assert_eq!(rgb8(accent(OrbVisual::Error)), (0xE0, 0x6D, 0x53));
        assert_eq!(rgb8(INK), (0x18, 0x1C, 0x24));
        assert_eq!(rgb8(SECONDARY), (0x64, 0x70, 0x84));
        assert_eq!(rgb8(MUTED), (0x8B, 0x95, 0xA7));
        assert_ne!(control_accent(OrbVisual::Idle), ACCENT_IDLE);
    }

    #[test]
    fn status_colours_are_distinct_per_family() {
        use SourceStatus as S;
        let src = [S::Queued, S::Reviewing, S::Reviewed, S::Skipped, S::Failed].map(|s| rgb8(source_style(s).2));
        for i in 0..src.len() {
            for j in i + 1..src.len() {
                assert_ne!(src[i], src[j]);
            }
        }
        let glyphs = [S::Queued, S::Reviewing, S::Reviewed, S::Skipped, S::Failed].map(|s| source_style(s).0);
        assert_eq!(glyphs.iter().collect::<std::collections::HashSet<_>>().len(), 5);
        assert_eq!(validation_style(ValidationStatus::Passed).2, SUCCESS);
        assert_eq!(validation_style(ValidationStatus::Flagged).2, WARNING);
        assert_eq!(validation_style(ValidationStatus::Failed).2, ERROR);
        assert_eq!(research_color(ResearchState::Completed), SUCCESS);
        assert_eq!(research_color(ResearchState::Failed), ERROR);
        assert_eq!(connection_style(Connection::Offline).2, ERROR);
        assert_eq!(voice_style(VoiceChip::Speaking).2, ACCENT_SPEAKING);
        assert_eq!(agent_color("running"), ACCENT_LISTENING);
        assert_eq!(agent_color("completed"), SUCCESS);
        assert_eq!(agent_color("error"), ERROR);
        assert_eq!(agent_color("whatever"), ACCENT_IDLE);
    }
}
