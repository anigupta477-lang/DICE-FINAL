//! The orb: a 96x96 canvas drawn on top of the native vibrancy disc.
//! Six visual states (plus error), animated only while a state needs motion,
//! so an idle orb costs no CPU.

use crate::protocol::ResearchState;
use crate::theme;
use iced::widget::canvas::{self, Frame, Geometry, Path, Stroke, Text};
use iced::{mouse, Color, Point, Radians, Rectangle, Renderer, Theme};
use std::f32::consts::TAU;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum OrbVisual {
    #[default]
    Idle,
    Listening,
    Thinking,
    Speaking,
    Review,
    Complete,
    Error,
}

impl OrbVisual {
    /// Voice flags take priority (listening, then transcribing which shows as
    /// Thinking, then speaking); everything else derives from the research
    /// job and connection.
    pub fn derive(
        listening: bool,
        speaking: bool,
        transcribing: bool,
        research: ResearchState,
        connection_failed: bool,
    ) -> Self {
        if listening {
            return Self::Listening;
        }
        if transcribing {
            return Self::Thinking;
        }
        if speaking {
            return Self::Speaking;
        }
        match research {
            ResearchState::Failed => Self::Error,
            ResearchState::Discovering => Self::Thinking,
            ResearchState::AwaitingReview | ResearchState::Reviewing => Self::Review,
            ResearchState::Completed => Self::Complete,
            ResearchState::Idle | ResearchState::Cancelled if connection_failed => Self::Error,
            ResearchState::Idle | ResearchState::Cancelled => Self::Idle,
        }
    }

    /// Whether the state needs a frame clock. Idle, Complete and Error are static.
    pub fn animates(self) -> bool {
        matches!(self, Self::Listening | Self::Thinking | Self::Speaking | Self::Review)
    }

    pub fn accent(self) -> Color {
        theme::accent(self)
    }

    pub fn label(self) -> &'static str {
        match self {
            Self::Idle => "Idle",
            Self::Listening => "Listening",
            Self::Thinking => "Thinking",
            Self::Speaking => "Speaking",
            Self::Review => "Review",
            Self::Complete => "Complete",
            Self::Error => "Error",
        }
    }
}

/// Canvas program. `t` is seconds since the current state began.
pub struct OrbCanvas {
    pub visual: OrbVisual,
    pub t: f32,
    pub hovered: bool,
    /// Real microphone / playback level, 0..1. Zero falls back to the synthetic animation.
    pub level: f32,
    /// Low / mid / high band levels, 0..1.
    pub bands: [f32; 3],
}

use theme::with_alpha;

impl<Message> canvas::Program<Message> for OrbCanvas {
    type State = ();

    fn draw(&self, _: &(), renderer: &Renderer, _: &Theme, bounds: Rectangle, _: mouse::Cursor) -> Vec<Geometry> {
        let mut f = Frame::new(renderer, bounds.size());
        let c = f.center();
        let r = bounds.width.min(bounds.height) / 2.0;
        let accent = self.visual.accent();
        let t = self.t;

        // Glassy rim on top of the vibrancy disc.
        f.stroke(
            &Path::circle(c, r - 1.0),
            Stroke::default().with_width(1.5).with_color(with_alpha(Color::WHITE, 0.85)),
        );

        // Soft glow: stacked translucent discs (canvas has no radial gradient).
        let live = self.level > 0.01;
        let level = self.level.clamp(0.0, 1.0);
        let pulse = match self.visual {
            OrbVisual::Review => 0.5 + 0.5 * (t * TAU / 1.6).sin(),
            OrbVisual::Listening | OrbVisual::Speaking if live => level,
            OrbVisual::Listening | OrbVisual::Speaking => 0.5 + 0.5 * (t * TAU / 0.9).sin(),
            _ => 0.0,
        };
        let glow_r = r * (0.58 + 0.06 * pulse);
        for i in 0..6 {
            let k = i as f32 / 6.0;
            f.fill(&Path::circle(c, glow_r * (1.0 - k * 0.55)), with_alpha(accent, 0.07 + 0.05 * k));
        }

        // Pearl core.
        let core_r = r * if self.hovered { 0.36 } else { 0.33 };
        f.fill(&Path::circle(c, core_r), with_alpha(Color::WHITE, 0.92));
        f.fill(
            &Path::circle(Point::new(c.x - core_r * 0.3, c.y - core_r * 0.35), core_r * 0.35),
            with_alpha(Color::WHITE, 1.0),
        );
        f.stroke(&Path::circle(c, core_r), Stroke::default().with_width(1.0).with_color(with_alpha(accent, 0.55)));

        match self.visual {
            OrbVisual::Idle => {}
            OrbVisual::Thinking => {
                // Two counter-rotating arcs.
                for (speed, radius, sweep, width) in [(1.0, r * 0.72, 1.6, 3.0), (-0.6, r * 0.60, 1.0, 2.0)] {
                    let start = t * speed * TAU * 0.8;
                    let arc = Path::new(|p| {
                        p.arc(canvas::path::Arc {
                            center: c,
                            radius,
                            start_angle: Radians(start),
                            end_angle: Radians(start + sweep),
                        })
                    });
                    f.stroke(&arc, Stroke::default().with_width(width).with_color(accent).with_line_cap(canvas::LineCap::Round));
                }
            }
            OrbVisual::Listening => {
                // Expanding ripples.
                for i in 0..3 {
                    let phase = (t / 1.5 + i as f32 / 3.0).fract();
                    // Real level: ripples reach further and burn brighter; each ripple follows one band.
                    let (reach, strength, width) = if live {
                        let b = self.bands[i].clamp(0.0, 1.0);
                        (0.40 + 0.60 * level.max(b), 0.35 + 0.65 * level.max(b), 1.5 + 2.0 * b)
                    } else {
                        (1.0, 1.0, 2.0)
                    };
                    let rr = core_r + (r * 0.92 - core_r) * phase * reach;
                    f.stroke(
                        &Path::circle(c, rr),
                        Stroke::default().with_width(width).with_color(with_alpha(accent, 0.8 * strength * (1.0 - phase))),
                    );
                }
            }
            OrbVisual::Speaking => {
                // Five bars around the core.
                for i in 0..5 {
                    let x = c.x + (i as f32 - 2.0) * 7.0;
                    let h = if live {
                        // Outer bars follow low/high, centre follows mid; a little jitter keeps them alive.
                        let band = self.bands[[0, 1, 2, 1, 0][i]].clamp(0.0, 1.0);
                        let jitter = 0.85 + 0.15 * (t * 9.0 + i as f32 * 1.7).sin();
                        4.0 + 24.0 * (0.6 * band + 0.4 * level) * jitter
                    } else {
                        6.0 + 12.0 * (0.5 + 0.5 * (t * 7.0 + i as f32 * 1.3).sin())
                    };
                    f.fill(
                        &Path::rounded_rectangle(Point::new(x - 2.0, c.y - h / 2.0), iced::Size::new(4.0, h), 2.0.into()),
                        accent,
                    );
                }
            }
            OrbVisual::Review => {
                f.stroke(
                    &Path::circle(c, r * 0.72),
                    Stroke::default().with_width(2.5).with_color(with_alpha(accent, 0.45 + 0.45 * pulse)),
                );
                f.fill(&Path::circle(Point::new(c.x + r * 0.5, c.y - r * 0.5), 6.0), accent);
            }
            OrbVisual::Complete => {
                f.stroke(&Path::circle(c, r * 0.72), Stroke::default().with_width(2.5).with_color(accent));
                let s = core_r * 0.55;
                let check = Path::new(|p| {
                    p.move_to(Point::new(c.x - s, c.y));
                    p.line_to(Point::new(c.x - s * 0.25, c.y + s * 0.7));
                    p.line_to(Point::new(c.x + s, c.y - s * 0.6));
                });
                f.stroke(&check, Stroke::default().with_width(3.0).with_color(accent).with_line_cap(canvas::LineCap::Round));
            }
            OrbVisual::Error => {
                f.stroke(&Path::circle(c, r * 0.72), Stroke::default().with_width(2.5).with_color(accent));
                f.fill_text(Text {
                    content: "!".into(),
                    position: c,
                    color: accent,
                    size: 22.0.into(),
                    align_x: iced::alignment::Horizontal::Center.into(),
                    align_y: iced::alignment::Vertical::Center,
                    ..Text::default()
                });
            }
        }
        vec![f.into_geometry()]
    }

    fn mouse_interaction(&self, _: &(), bounds: Rectangle, cursor: mouse::Cursor) -> mouse::Interaction {
        if cursor.is_over(bounds) {
            mouse::Interaction::Pointer
        } else {
            mouse::Interaction::default()
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn derives_six_states_with_voice_taking_priority() {
        use ResearchState as R;
        assert_eq!(OrbVisual::derive(false, false, false, R::Idle, false), OrbVisual::Idle);
        assert_eq!(OrbVisual::derive(true, false, false, R::Reviewing, false), OrbVisual::Listening);
        assert_eq!(OrbVisual::derive(false, true, false, R::Discovering, false), OrbVisual::Speaking);
        assert_eq!(OrbVisual::derive(false, false, false, R::Discovering, false), OrbVisual::Thinking);
        assert_eq!(OrbVisual::derive(false, false, false, R::AwaitingReview, false), OrbVisual::Review);
        assert_eq!(OrbVisual::derive(false, false, false, R::Completed, false), OrbVisual::Complete);
        assert_eq!(OrbVisual::derive(false, false, false, R::Failed, false), OrbVisual::Error);
        assert_eq!(OrbVisual::derive(false, false, false, R::Idle, true), OrbVisual::Error);
        assert_eq!(OrbVisual::derive(false, false, true, R::Idle, false), OrbVisual::Thinking);
        assert_eq!(OrbVisual::derive(true, false, true, R::Idle, false), OrbVisual::Listening);
    }

    #[test]
    fn only_moving_states_request_frames() {
        assert!(!OrbVisual::Idle.animates());
        assert!(!OrbVisual::Complete.animates());
        assert!(OrbVisual::Thinking.animates());
        assert!(OrbVisual::Review.animates());
    }
}
