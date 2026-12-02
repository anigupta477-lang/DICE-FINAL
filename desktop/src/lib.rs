//! DICE native desktop shell (iced).
pub mod voice;
pub mod sessions;
pub mod auth;
pub mod docx;
pub mod ram;
pub mod app;
pub mod browser;
pub mod hotkey;
pub mod orb;
pub mod platform;
pub mod protocol;
pub mod services;
pub mod supervisor;
pub mod theme;
pub mod ws;

pub fn run() -> iced::Result {
    app::run()
}
