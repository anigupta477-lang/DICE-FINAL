//! iced daemon: orb overlay window plus a research panel window.

use crate::browser::SidecarClient;
use crate::hotkey::{self, Hotkey};
use crate::auth;
use crate::orb::{OrbCanvas, OrbVisual};
use crate::platform::{self, WorkArea, ORB_SIZE, PANEL_WIDTH};
use crate::protocol::{
    self, BackendEvent, BrowserRequest, Command, HighlightItem, Research, ResearchState, SourceItem, SourceStatus,
    ValidationStatus,
};
use crate::ram::{RamMonitor, RamSnapshot};
use crate::services;
use crate::sessions::{self, SessionSummary};
use crate::supervisor::{ServiceStatus, Supervisor};
use crate::theme::{self, Connection, VoiceChip, INK, MUTED, SECONDARY};
use crate::voice::{self, ExplainContext, ExplainReply, Recorder, SilenceConfig, Speaker, VoiceCommand, VoiceEvent};
use crate::ws::{self, WsEvent};
use futures::channel::mpsc;
use futures::StreamExt;
use iced::widget::{
    button, canvas, column, container, mouse_area, progress_bar, row, scrollable, sensor, space, text, text_input,
    tooltip,
};
use iced::{window, Color, Element, Length, Point, Size, Subscription, Task, Theme};
use serde::{Deserialize, Serialize};
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

const PANEL_MIN_H: f32 = 160.0;
const PANEL_MAX_H: f32 = 760.0;
const PANEL_INITIAL_H: f32 = 500.0;
const DRAG_THRESHOLD: f32 = 4.0;
const REOPEN_GUARD: Duration = Duration::from_millis(300);
const SAVE_INTERVAL: Duration = Duration::from_millis(500);
const RAM_INTERVAL: Duration = Duration::from_secs(5);
const JOB_ACTIVE_LINE: &str = "A previous search is still running. Say stop to end it, or keep going.";
const QUERY_ID: &str = "dice-query";
/// Offline longer than this (and backend not running) turns the orb to the error state.
const OFFLINE_ERROR_AFTER: Duration = Duration::from_secs(5);
/// A one-turn auto-reopened mic gives up after this much silence.
const REOPEN_NO_SPEECH_MS: u64 = 6000;
const UNCLEAR_SPEECH: &str = "Sorry, I didn't catch that. Say help for options.";
const AGENT_IDS: [(&str, &str); 3] = [("scout_swarm", "Scout Swarm"), ("synthesis", "Synthesis"), ("gatekeeper", "Gatekeeper")];
const FALLBACK_AREA: WorkArea = WorkArea { origin: Point::new(0.0, 0.0), size: Size::new(1440.0, 900.0) };

// ---------- window settings ----------

/// Settings for the always-on-top, transparent 96x96 orb window.
pub fn orb_window_settings(pos: Point) -> window::Settings {
    window::Settings {
        size: Size::new(ORB_SIZE, ORB_SIZE),
        position: window::Position::Specific(pos),
        resizable: false,
        decorations: false,
        transparent: true,
        blur: cfg!(target_os = "macos"),
        level: window::Level::AlwaysOnTop,
        exit_on_close_request: false,
        platform_specific: platform_specific(),
        ..window::Settings::default()
    }
}

fn panel_window_settings(pos: Point, height: f32) -> window::Settings {
    window::Settings {
        size: Size::new(PANEL_WIDTH, height),
        position: window::Position::Specific(pos),
        resizable: false,
        decorations: false,
        transparent: true,
        blur: cfg!(target_os = "macos"),
        level: window::Level::AlwaysOnTop,
        exit_on_close_request: false,
        platform_specific: platform_specific(),
        ..window::Settings::default()
    }
}

#[cfg(target_os = "windows")]
fn platform_specific() -> window::settings::PlatformSpecific {
    window::settings::PlatformSpecific {
        skip_taskbar: true,
        undecorated_shadow: false,
        ..Default::default()
    }
}

#[cfg(not(target_os = "windows"))]
fn platform_specific() -> window::settings::PlatformSpecific {
    window::settings::PlatformSpecific::default()
}

// ---------- persisted orb position ----------

#[derive(Serialize, Deserialize)]
struct SavedPos {
    x: f32,
    y: f32,
}

fn config_path() -> Option<PathBuf> {
    #[cfg(target_os = "macos")]
    {
        let home = std::env::var_os("HOME")?;
        Some(PathBuf::from(home).join("Library/Application Support/DICE/orb.json"))
    }
    #[cfg(target_os = "windows")]
    {
        let appdata = std::env::var_os("APPDATA")?;
        Some(PathBuf::from(appdata).join("DICE").join("orb.json"))
    }
    #[cfg(not(any(target_os = "macos", target_os = "windows")))]
    {
        let home = std::env::var_os("HOME")?;
        Some(PathBuf::from(home).join(".config/dice/orb.json"))
    }
}

fn load_orb_pos() -> Option<Point> {
    let raw = std::fs::read_to_string(config_path()?).ok()?;
    let p: SavedPos = serde_json::from_str(&raw).ok()?;
    (p.x.is_finite() && p.y.is_finite()).then(|| Point::new(p.x, p.y))
}

fn save_orb_pos(p: Point) {
    let Some(path) = config_path() else { return };
    if let Some(dir) = path.parent() {
        let _ = std::fs::create_dir_all(dir);
    }
    if let Ok(json) = serde_json::to_string(&SavedPos { x: p.x, y: p.y }) {
        let _ = std::fs::write(path, json);
    }
}

fn clamp_to_area(p: Point, area: WorkArea) -> Point {
    let max_x = (area.origin.x + area.size.width - ORB_SIZE).max(area.origin.x);
    let max_y = (area.origin.y + area.size.height - ORB_SIZE).max(area.origin.y);
    Point::new(p.x.clamp(area.origin.x, max_x), p.y.clamp(area.origin.y, max_y))
}

// ---------- service status channel ----------

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Service {
    Backend,
    Sidecar,
}

type StatusRx = mpsc::UnboundedReceiver<(Service, ServiceStatus)>;
static STATUS_RX: Mutex<Option<StatusRx>> = Mutex::new(None);

fn status_subscription() -> Subscription<(Service, ServiceStatus)> {
    Subscription::run(|| {
        let rx = STATUS_RX.lock().ok().and_then(|mut g| g.take());
        futures::stream::iter(rx).flatten()
    })
}

// ---------- state ----------

#[derive(Debug, Clone, PartialEq)]
enum WsState {
    Connecting,
    Connected,
    Offline(String),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum PanelView {
    Live,
    History,
}

/// What the voice pipeline is doing between capture and speech.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Busy {
    Transcribing,
    Thinking,
}

#[derive(Debug, Clone, PartialEq, Eq)]
struct AgentRow {
    id: &'static str,
    label: String,
    status: String,
    detail: Option<String>,
}

fn default_agents() -> Vec<AgentRow> {
    AGENT_IDS
        .iter()
        .map(|(id, label)| AgentRow { id, label: (*label).into(), status: "idle".into(), detail: None })
        .collect()
}

/// Records the latest `agent.status` for `agent_id`; unknown ids are ignored.
fn apply_agent(rows: &mut [AgentRow], agent_id: &str, label: &str, status: &str, detail: Option<String>) {
    if let Some(row) = rows.iter_mut().find(|r| r.id == agent_id) {
        if !label.is_empty() {
            row.label = label.to_string();
        }
        row.status = status.to_string();
        row.detail = detail;
    }
}

pub struct App {
    orb_id: window::Id,
    orb_pos: Point,
    area: WorkArea,
    panel: Option<window::Id>,
    panel_height: f32,
    /// Set once the panel has held key focus; blur-to-close only applies after that.
    panel_focused: bool,
    /// True between a drag start and the next release; only then is the orb position persisted.
    user_dragging: bool,
    panel_closed_at: Option<Instant>,

    // orb interaction
    hovered: bool,
    pressed: bool,
    press_origin: Option<Point>,
    cursor: Point,
    visual: OrbVisual,
    visual_since: Instant,
    t: f32,

    // persistence throttle
    last_save: Instant,
    save_pending: bool,

    // services
    _hotkey: Option<Hotkey>,
    hotkey_error: Option<String>,
    backend: Supervisor,
    sidecar_sup: Supervisor,
    backend_status: ServiceStatus,
    sidecar_status: ServiceStatus,
    sidecar: SidecarClient,
    observability_opened: bool,

    // research
    ws_tx: Option<mpsc::UnboundedSender<String>>,
    ws_state: WsState,
    research: Research,
    query: String,
    note: String,
    agents: Vec<AgentRow>,

    // voice
    recorder: Option<Recorder>,
    speaker: Speaker,
    listening: bool,
    speaking: bool,
    busy: Option<Busy>,
    level: f32,
    bands: [f32; 3],
    transcript: Option<String>,
    /// DICE's line of the last exchange (shown in the panel; cleared on the next transcript).
    dice_line: Option<String>,
    /// Research state before the in-flight submit, restored if the backend rejects it as busy.
    pre_submit: Option<Research>,
    /// The busy notice is on screen; the adoption that follows must not replace it.
    busy_notice: bool,
    /// Last line DICE spoke, for "say that again".
    last_spoken: Option<String>,
    /// No speech for the rest of the session ("be quiet").
    muted: bool,
    /// Hands-free: reopen the mic once after a prompt that expects an answer.
    conversation_mode: bool,
    /// The speech now playing expects an answer; reopen the mic when it ends.
    reopen_after_speech: bool,
    /// The current listening turn was reopened automatically (no retry loop on silence).
    auto_turn: bool,
    /// Prefix (e.g. "Skipped.") spoken with the next active-source announcement.
    pending_ack: Option<String>,
    /// The queue-ready intro already named the first source; skip its ActiveChanged line.
    suppress_next_active: bool,
    /// Since when the WebSocket has been down.
    offline_since: Option<Instant>,
    /// Shutdown is running off the UI thread.
    quitting: bool,
    voice_error: Option<String>,
    /// The running job was started by voice, so completion is spoken.
    voice_started: bool,
    voice_gen: u64,
    speaking_gen: u64,

    // auth
    auth_required: Option<bool>,
    token: Option<String>,
    email: Option<String>,
    email_input: String,
    password_input: String,
    signing_in: bool,
    auth_error: Option<String>,

    // history
    view: PanelView,
    history: Vec<SessionSummary>,
    history_loaded: bool,
    history_loading: bool,
    history_error: Option<String>,
    viewing: Option<Research>,
    session_loading: bool,
    requested_session_id: Option<String>,

    // ram + export
    ram: Arc<Mutex<RamMonitor>>,
    ram_snapshot: Option<RamSnapshot>,
    ram_busy: bool,
    export_msg: Option<String>,
}

fn debug_enabled() -> bool {
    static ON: std::sync::OnceLock<bool> = std::sync::OnceLock::new();
    *ON.get_or_init(|| std::env::var_os("DICE_DEBUG").is_some())
}

#[derive(Debug, Clone)]
pub enum Message {
    // orb
    OrbPress,
    OrbMove(Point),
    OrbRelease,
    OrbEnter,
    OrbExit,
    Tick(Instant),
    FlushSave,
    // windows
    Window(window::Id, window::Event),
    PanelOpened,
    PanelMeasured(Size),
    Hotkey,
    // voice
    ToggleListen,
    ToggleConversation,
    Voice(VoiceEvent),
    Transcribed(u64, Result<String, String>),
    Explained(u64, Result<ExplainReply, String>),
    // auth
    AuthChecked(bool, Option<auth::Session>),
    EmailChanged(String),
    PasswordChanged(String),
    SignIn,
    SignedIn(Result<auth::Session, String>),
    SignOut,
    // history
    ToggleHistory,
    RefreshHistory,
    HistoryLoaded(Result<Vec<SessionSummary>, String>),
    OpenSession(String),
    SessionLoaded(String, Result<Research, String>),
    CloseSession,
    // ram + export
    RamTick,
    RamSampled(RamSnapshot),
    Export,
    ExportDocx,
    // services
    Service(Service, ServiceStatus),
    Ws(WsEvent),
    BrowserDone(BrowserRequest, Result<serde_json::Value, (String, String)>),
    // panel
    QueryChanged(String),
    NoteChanged(String),
    Ask,
    SaveHighlight,
    PasteHighlight,
    ClipboardRead(Option<String>),
    CopyHighlight(usize),
    CopyHighlights,
    CopyNote(usize),
    NextSource,
    SkipSource,
    AddNote,
    OpenUrl(String),
    AnalyseTab,
    Stop,
    Copy,
    ClosePanel,
    OpenObservability,
    Quit,
    /// Children are stopped; leave the event loop.
    ExitNow,
    /// Re-evaluates the orb while the socket is down (the 5 s grace is time based).
    OfflineTick,
    /// `DICE_SELFTEST_PANEL=1`: open the panel without a click (headless QA).
    SelfTestToggle,
}

fn start_service(
    sup: &Supervisor,
    spec: Option<crate::supervisor::ServiceSpec>,
    which: Service,
    tx: &mpsc::UnboundedSender<(Service, ServiceStatus)>,
    marker_ok: bool,
    missing: &str,
) -> ServiceStatus {
    if marker_ok {
        return ServiceStatus::Ready { managed: false };
    }
    match spec {
        Some(spec) => {
            let tx = tx.clone();
            sup.start(spec, move |s| {
                let _ = tx.unbounded_send((which, s));
            });
            ServiceStatus::Starting
        }
        None => ServiceStatus::Unavailable(missing.to_string()),
    }
}

/// Run a blocking call off the UI thread.
async fn blocking<T: Send + 'static>(f: impl FnOnce() -> Result<T, String> + Send + 'static) -> Result<T, String> {
    tokio::task::spawn_blocking(f).await.unwrap_or_else(|e| Err(e.to_string()))
}

/// HTTP base of the backend, derived from the WebSocket URL (`ws://host:port/path` -> `http://host:port`).
pub fn http_base() -> String {
    http_base_from(&services::backend_ws_url())
}

pub fn http_base_from(ws_url: &str) -> String {
    let (scheme, rest) = match ws_url.split_once("://") {
        Some(("wss", r)) | Some(("https", r)) => ("https", r),
        Some((_, r)) => ("http", r),
        None => ("http", ws_url),
    };
    format!("{scheme}://{}", rest.split(['/', '?']).next().unwrap_or(rest))
}

/// Live observability dashboard URL derived from a WebSocket URL.
pub fn observability_url_from(ws_url: &str) -> String {
    format!("{}/observability", http_base_from(ws_url))
}

/// Live observability dashboard URL for the configured backend.
pub fn observability_url() -> String {
    observability_url_from(&services::backend_ws_url())
}

fn should_auto_open_observability() -> bool {
    if std::env::var("DICE_SELFTEST_PANEL").ok().as_deref() == Some("1") {
        return false;
    }
    match std::env::var("DICE_AUTO_OPEN_OBSERVABILITY") {
        Ok(v) => {
            let trimmed = v.trim();
            !(trimmed == "0" || trimmed.eq_ignore_ascii_case("false") || trimmed.eq_ignore_ascii_case("no"))
        }
        Err(_) => true,
    }
}

fn open_in_browser(url: &str) {
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        let _ = std::process::Command::new("cmd")
            .args(["/C", "start", "", url])
            .creation_flags(CREATE_NO_WINDOW)
            .spawn();
    }
    #[cfg(target_os = "macos")]
    {
        let _ = std::process::Command::new("open").arg(url).spawn();
    }
    #[cfg(not(any(target_os = "windows", target_os = "macos")))]
    {
        let _ = std::process::Command::new("xdg-open").arg(url).spawn();
    }
}

/// Appends `?token=` (accepted by the backend's `extract_ws_token`) when a token exists.
pub fn ws_url_with_token(url: &str, token: Option<&str>) -> String {
    let Some(t) = token.filter(|t| !t.is_empty()) else { return url.to_string() };
    let enc: String = t
        .bytes()
        .map(|b| match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => (b as char).to_string(),
            _ => format!("%{b:02X}"),
        })
        .collect();
    format!("{url}{}token={enc}", if url.contains('?') { '&' } else { '?' })
}

/// Maps a spoken command to the WS command it triggers (`None` for local-only commands).
pub fn command_for(cmd: &VoiceCommand) -> Option<Command> {
    match cmd {
        VoiceCommand::Research(q) | VoiceCommand::Query(q) => Some(Command::Submit { query: q.clone() }),
        VoiceCommand::SaveHighlight => Some(Command::SaveHighlight),
        VoiceCommand::NextSource => Some(Command::NextSource),
        VoiceCommand::SkipSource => Some(Command::SkipSource),
        VoiceCommand::Note(t) => Some(Command::AddNote { text: t.clone() }),
        VoiceCommand::StopResearch => Some(Command::Stop),
        VoiceCommand::Stop
        | VoiceCommand::StopSpeaking
        | VoiceCommand::Explain(_)
        | VoiceCommand::OpenSource
        | VoiceCommand::PreviousSource
        | VoiceCommand::Status
        | VoiceCommand::ReadHighlights
        | VoiceCommand::Repeat
        | VoiceCommand::Help
        | VoiceCommand::Cancel
        | VoiceCommand::Mute
        | VoiceCommand::Unmute
        | VoiceCommand::StillSearching
        | VoiceCommand::CopySummary
        | VoiceCommand::CopyHighlights
        | VoiceCommand::PasteHighlight
        | VoiceCommand::ExportDocx
        | VoiceCommand::ExportMarkdown
        | VoiceCommand::HighlightMatch(_)
        | VoiceCommand::OpenSourceTarget(_)
        | VoiceCommand::JumpToSource(_)
        | VoiceCommand::SkipSourceTarget(_)
        | VoiceCommand::ReadNotes
        | VoiceCommand::ReadValidation
        | VoiceCommand::ToggleHistory
        | VoiceCommand::SetHandsFree(_)
        | VoiceCommand::SummarizeSession
        | VoiceCommand::AnalyseTab
        | VoiceCommand::Empty => None,
    }
}

/// Footer line, e.g. `RAM 83 MB · backend 140 MB · sidecar 210 MB · peak 95 MB`.
pub fn ram_line(s: &RamSnapshot) -> String {
    let mut out = format!("RAM {:.0} MB", s.app_mb);
    if let Some(b) = s.backend_mb {
        out.push_str(&format!(" \u{00B7} backend {b:.0} MB"));
    }
    if let Some(c) = s.sidecar_mb {
        out.push_str(&format!(" \u{00B7} sidecar {c:.0} MB"));
    }
    out.push_str(&format!(" \u{00B7} peak {:.0} MB", s.peak_mb));
    out
}

pub fn completion_speech(highlights: usize, validation: ValidationStatus) -> String {
    let noun = if highlights == 1 { "highlight" } else { "highlights" };
    let mut out = format!("Research complete. {highlights} {noun} saved.");
    if let Some(v) = validation_speech(validation) {
        out.push(' ');
        out.push_str(&v);
    }
    out
}

pub fn validation_speech(v: ValidationStatus) -> Option<String> {
    match v {
        ValidationStatus::Passed => Some("Validation passed.".into()),
        ValidationStatus::Failed => Some("Validation failed. Please review the flagged issues.".into()),
        ValidationStatus::Flagged => Some("Validation flagged some items. Please review them.".into()),
        ValidationStatus::Pending | ValidationStatus::Running => None,
    }
}

/// "Found 5 sources. First up: <title>. Say next, skip, save, or ask me about it."
pub fn queue_ready_speech(sources: &[SourceItem]) -> String {
    match sources.first() {
        None => "I couldn't find any sources.".into(),
        Some(first) => {
            let n = sources.len();
            let noun = if n == 1 { "source" } else { "sources" };
            format!(
                "Found {n} {noun}. First up: {}. Say next, skip, save, or ask me about it.",
                first.title.trim().trim_end_matches('.')
            )
        }
    }
}

/// "2 of 5: <title>."
pub fn active_speech(index: usize, total: usize, title: &str) -> String {
    format!("{index} of {total}: {}.", title.trim().trim_end_matches('.'))
}

pub fn help_speech() -> &'static str {
    "You can say: next, skip, save, note followed by your text, explain, read my highlights, \
     where are we, say that again, be quiet, or research followed by a topic."
}

/// State + processed/total + highlight count.
pub fn status_speech(state: ResearchState, processed: usize, total: usize, highlights: usize) -> String {
    let hl = if highlights == 1 { "highlight" } else { "highlights" };
    match state {
        ResearchState::Idle => "Nothing is running. Say research followed by a topic.".into(),
        ResearchState::Discovering => "Still searching for sources.".into(),
        _ => format!("{}. {processed} of {total} processed, {highlights} {hl} saved.", state.label()),
    }
}

/// Reads up to five highlights, each trimmed to a spoken-length snippet.
pub fn highlights_speech(highlights: &[HighlightItem]) -> String {
    if highlights.is_empty() {
        return "You haven't saved any highlights yet.".into();
    }
    let n = highlights.len();
    let mut out = format!("You have {n} {}.", if n == 1 { "highlight" } else { "highlights" });
    for (i, h) in highlights.iter().take(5).enumerate() {
        let mut p: String = h.passage.trim().chars().take(140).collect();
        if h.passage.trim().chars().count() > 140 {
            p.push_str("...");
        }
        out.push_str(&format!(" {}: {p}.", i + 1));
    }
    if n > 5 {
        out.push_str(" That's the first five.");
    }
    out
}

/// Live hint under the mic button while listening.
pub fn voice_hint(state: ResearchState) -> &'static str {
    match state {
        ResearchState::Reviewing | ResearchState::AwaitingReview => {
            "next \u{00B7} skip \u{00B7} save \u{00B7} note \u{2026} \u{00B7} explain"
        }
        ResearchState::Discovering => "status \u{00B7} stop research \u{00B7} cancel",
        _ => "Ask anything\u{2026} e.g. research solid state batteries",
    }
}

/// Orb error state: the backend is gone, or the socket has been down past the grace period
/// while the backend process is not running. Routine reconnect backoff is not an error.
pub fn orb_failed(connected: bool, backend: &ServiceStatus, offline_for: Option<Duration>) -> bool {
    if connected || matches!(backend, ServiceStatus::Starting) {
        return false;
    }
    matches!(backend, ServiceStatus::Unavailable(_))
        || (offline_for.is_some_and(|d| d > OFFLINE_ERROR_AFTER) && !matches!(backend, ServiceStatus::Ready { .. }))
}

fn agent_id_of(raw: &str) -> Option<String> {
    let v: serde_json::Value = serde_json::from_str(raw).ok()?;
    v.get("payload")?.get("agentId")?.as_str().map(str::to_owned)
}

fn short_id(r: &Research) -> String {
    let id = r.request_id.clone().unwrap_or_default();
    let short: String = id.chars().filter(|c| c.is_ascii_alphanumeric()).take(8).collect();
    if short.is_empty() { "session".into() } else { short }
}

fn export_to_downloads(r: &Research, ext: &str, bytes: &[u8]) -> Result<PathBuf, String> {
    let home = std::env::var_os("HOME").or_else(|| std::env::var_os("USERPROFILE")).ok_or("no home directory")?;
    let dir = PathBuf::from(home).join("Downloads");
    std::fs::create_dir_all(&dir).map_err(|e| format!("Export failed: {e}"))?;
    let path = dir.join(format!("dice-research-{}.{ext}", short_id(r)));
    std::fs::write(&path, bytes).map_err(|e| format!("Export failed: {e}"))?;
    Ok(path)
}

/// Writes the markdown export to `~/Downloads/dice-research-<short-id>.md`.
fn export_markdown(r: &Research) -> Result<PathBuf, String> {
    export_to_downloads(r, "md", markdown(r).as_bytes())
}

/// Writes the Word document export to `~/Downloads/dice-research-<short-id>.docx`.
fn export_docx(r: &Research) -> Result<PathBuf, String> {
    export_to_downloads(r, "docx", &crate::docx::build_docx(r))
}

fn formatted_highlights(r: &Research) -> String {
    r.highlights
        .iter()
        .map(|h| {
            if h.source_title.trim().is_empty() {
                format!("\"{}\"", h.passage)
            } else {
                format!("\"{}\" — {}", h.passage, h.source_title)
            }
        })
        .collect::<Vec<_>>()
        .join("\n")
}

fn resolve_source_in<'a>(sources: &'a [SourceItem], target: &str) -> Option<&'a SourceItem> {
    let t = target.trim().to_ascii_lowercase();
    if t.is_empty() || sources.is_empty() {
        return None;
    }
    if t == "last" || t == "final" {
        return sources.last();
    }
    let word_idx = match t.as_str() {
        "first" | "one" => Some(0),
        "second" | "two" => Some(1),
        "third" | "three" => Some(2),
        "fourth" | "four" => Some(3),
        "fifth" | "five" => Some(4),
        "sixth" | "six" => Some(5),
        "seventh" | "seven" => Some(6),
        "eighth" | "eight" => Some(7),
        "ninth" | "nine" => Some(8),
        "tenth" | "ten" => Some(9),
        _ => None,
    };
    if let Some(idx) = word_idx {
        return sources.get(idx);
    }
    let digits = t
        .strip_suffix("st")
        .or_else(|| t.strip_suffix("nd"))
        .or_else(|| t.strip_suffix("rd"))
        .or_else(|| t.strip_suffix("th"))
        .unwrap_or(&t);
    if let Ok(n) = digits.parse::<usize>() {
        if n >= 1 {
            return sources.get(n - 1);
        }
        return None;
    }
    sources.iter().find(|s| {
        s.title.to_ascii_lowercase().contains(&t)
            || s.url.to_ascii_lowercase().contains(&t)
            || s.domain.as_deref().is_some_and(|d| d.to_ascii_lowercase().contains(&t))
    })
}

fn notes_speech(notes: &[crate::protocol::NoteItem]) -> String {
    if notes.is_empty() {
        return "No notes saved yet.".into();
    }
    let shown: Vec<String> = notes.iter().take(5).enumerate().map(|(i, n)| format!("{}. {}", i + 1, n.text)).collect();
    let mut out = format!("{} note(s): {}", notes.len(), shown.join(" "));
    if notes.len() > 5 {
        out.push_str(&format!(" Plus {} more.", notes.len() - 5));
    }
    out
}

fn validation_summary_speech(status: ValidationStatus, notes: &str) -> String {
    let label = match status {
        ValidationStatus::Pending => "Pending",
        ValidationStatus::Running => "Running",
        ValidationStatus::Passed => "Passed",
        ValidationStatus::Flagged => "Flagged",
        ValidationStatus::Failed => "Failed",
    };
    let trimmed = notes.trim();
    if trimmed.is_empty() {
        format!("Validation status: {label}.")
    } else {
        format!("Validation status: {label}. {trimmed}")
    }
}

fn boot() -> (App, Task<Message>) {
    platform::hide_from_dock();

    let (hotkey_guard, hotkey_error) = match hotkey::register() {
        Ok(h) => (Some(h), None),
        Err(e) => (None, Some(e)),
    };

    let (tx, rx) = mpsc::unbounded();
    if let Ok(mut g) = STATUS_RX.lock() {
        *g = Some(rx);
    }

    let backend = Supervisor::default();
    let backend_up = services::probe_health(services::backend_addr(), "dice-backend");
    let backend_status = start_service(
        &backend,
        if backend_up { None } else { services::backend_spec() },
        Service::Backend,
        &tx,
        backend_up,
        "backend not found (set up backend/ or start it manually)",
    );
    let mut observability_opened = false;
    if matches!(backend_status, ServiceStatus::Ready { .. }) && should_auto_open_observability() {
        open_in_browser(&observability_url());
        observability_opened = true;
    }

    let token = std::env::var("DICE_SIDECAR_TOKEN")
        .ok()
        .filter(|t| !t.is_empty())
        .unwrap_or_else(services::generate_token);
    let sidecar_sup = Supervisor::default();
    let (sidecar_up, sidecar_status) = if crate::browser::use_playwright_sidecar() {
        let up = services::probe_health(services::sidecar_addr(), "dice-browser-sidecar");
        let status = start_service(
            &sidecar_sup,
            if up { None } else { services::sidecar_spec(&token) },
            Service::Sidecar,
            &tx,
            up,
            "browser sidecar not found",
        );
        (up, status)
    } else {
        (true, ServiceStatus::Ready { managed: false })
    };
    let _ = sidecar_up;
    let sidecar = SidecarClient { base_url: format!("http://127.0.0.1:{}", services::sidecar_port()), token };

    // SIGINT/SIGTERM/SIGHUP bypass the iced quit path; stop children so they are not orphaned.
    {
        let (b, s) = (backend.clone(), sidecar_sup.clone());
        if let Err(e) = ctrlc::set_handler(move || {
            b.shutdown();
            s.shutdown();
            std::process::exit(0);
        }) {
            eprintln!("[dice] signal handler unavailable: {e}");
        }
    }

    let area = platform::primary_work_area().unwrap_or(FALLBACK_AREA);
    let orb_pos = load_orb_pos()
        .map(|p| clamp_to_area(p, area))
        .unwrap_or_else(|| platform::orb_default_position(area));
    let (orb_id, open_orb) = window::open(orb_window_settings(orb_pos));

    let app = App {
        orb_id,
        orb_pos,
        area,
        panel: None,
        panel_height: PANEL_INITIAL_H,
        panel_focused: false,
        user_dragging: false,
        panel_closed_at: None,
        hovered: false,
        pressed: false,
        press_origin: None,
        cursor: Point::ORIGIN,
        visual: OrbVisual::Idle,
        visual_since: Instant::now(),
        t: 0.0,
        last_save: Instant::now(),
        save_pending: false,
        _hotkey: hotkey_guard,
        hotkey_error,
        backend,
        sidecar_sup,
        backend_status,
        sidecar_status,
        sidecar,
        observability_opened,
        ws_tx: None,
        ws_state: WsState::Connecting,
        research: Research::default(),
        query: String::new(),
        note: String::new(),
        agents: default_agents(),
        recorder: None,
        speaker: Speaker::new(),
        listening: false,
        speaking: false,
        voice_gen: 0,
        speaking_gen: 0,
        busy: None,
        level: 0.0,
        bands: [0.0; 3],
        transcript: None,
        dice_line: None,
        pre_submit: None,
        busy_notice: false,
        last_spoken: None,
        muted: false,
        conversation_mode: true,
        reopen_after_speech: false,
        auto_turn: false,
        pending_ack: None,
        suppress_next_active: false,
        offline_since: None,
        quitting: false,
        voice_error: None,
        voice_started: false,
        auth_required: None,
        token: auth::bearer(),
        email: auth::load().and_then(|s| s.email),
        email_input: String::new(),
        password_input: String::new(),
        signing_in: false,
        auth_error: None,
        view: PanelView::Live,
        history: Vec::new(),
        history_loaded: false,
        history_loading: false,
        history_error: None,
        viewing: None,
        session_loading: false,
        requested_session_id: None,
        ram: Arc::new(Mutex::new(RamMonitor::new())),
        ram_snapshot: None,
        ram_busy: false,
        export_msg: None,
    };
    // Does the backend want a token? If ours expired, try the refresh token once.
    let auth_check = Task::perform(
        blocking(|| {
            let required = auth::auth_required(&http_base());
            let mut refreshed = None;
            if required && auth::bearer().is_none() {
                if let (Some(cur), Some(url), Some(key)) = (auth::load(), auth::supabase_url(), auth::supabase_anon_key()) {
                    if let Ok(s) = auth::refresh(&url, &key, &cur) {
                        auth::save(&s);
                        refreshed = Some(s);
                    }
                }
            }
            Ok((required, refreshed))
        }),
        |r| match r {
            Ok((required, refreshed)) => Message::AuthChecked(required, refreshed),
            Err(_) => Message::AuthChecked(false, None),
        },
    );
    let selftest = if std::env::var_os("DICE_SELFTEST_PANEL").is_some() {
        Task::perform(tokio::time::sleep(Duration::from_millis(1500)), |_| Message::SelfTestToggle)
    } else {
        Task::none()
    };
    (app, Task::batch([open_orb.discard(), selftest, auth_check]))
}

impl App {
    fn recompute_visual(&mut self) {
        let offline_for = match self.ws_state {
            WsState::Offline(_) => self.offline_since.map(|t| t.elapsed()),
            _ => None,
        };
        let failed = orb_failed(self.connected(), &self.backend_status, offline_for);
        let v = OrbVisual::derive(self.listening, self.speaking, self.busy.is_some(), self.research.state, failed);
        if v != self.visual {
            self.visual = v;
            self.visual_since = Instant::now();
            self.t = 0.0;
        }
    }

    fn connected(&self) -> bool {
        matches!(self.ws_state, WsState::Connected)
    }

    fn can_ask(&self) -> bool {
        self.connected() && !self.query.trim().is_empty()
    }

    fn token(&self) -> Option<String> {
        self.token.clone()
    }

    fn needs_sign_in(&self) -> bool {
        self.auth_required == Some(true) && self.token.is_none()
    }

    fn sessions_ready(&self) -> bool {
        self.connected() && self.auth_required.is_some() && !self.needs_sign_in()
    }

    fn voice_chip(&self) -> VoiceChip {
        if self.listening {
            VoiceChip::Listening
        } else if let Some(b) = self.busy {
            match b {
                Busy::Transcribing => VoiceChip::Transcribing,
                Busy::Thinking => VoiceChip::Thinking,
            }
        } else if self.speaking {
            VoiceChip::Speaking
        } else if self.voice_error.is_some() {
            VoiceChip::Error
        } else {
            VoiceChip::Ready
        }
    }

    /// The research shown in the panel: a loaded history session or the live job.
    fn displayed(&self) -> &Research {
        match (&self.view, &self.viewing) {
            (PanelView::History, Some(r)) => r,
            _ => &self.research,
        }
    }

    fn submit_with_prev(&mut self, query: &str, by_voice: bool, prev: Research) -> Result<(), String> {
        let query = query.trim().to_string();
        if query.is_empty() {
            return Err("Nothing to research.".into());
        }
        if !self.connected() {
            return Err("Backend offline.".into());
        }
        if self.research.state.is_active() {
            return Err("A research job is already running.".into());
        }
        self.pre_submit = Some(prev);
        self.research.begin(protocol::new_id(), query.clone());
        self.agents = default_agents();
        self.voice_started = by_voice;
        self.voice_error = None;
        self.pending_ack = None;
        self.suppress_next_active = false;
        self.view = PanelView::Live;
        self.viewing = None;
        self.export_msg = None;
        self.send(&Command::Submit { query });
        self.recompute_visual();
        Ok(())
    }

    /// Records `text` as DICE's line and speaks it unless muted. `expects_answer` re-opens
    /// the mic once when the speech ends (hands-free mode).
    fn say(&mut self, text: &str, expects_answer: bool) {
        self.last_spoken = Some(text.to_string());
        self.dice_line = Some(text.to_string());
        self.reopen_after_speech = false;
        if self.muted {
            return;
        }
        self.reopen_after_speech = expects_answer;
        self.speaker.speak(&http_base(), self.token().as_deref(), text);
    }

    fn speak(&mut self, text: &str) {
        self.say(text, false);
    }

    /// Spoken only for voice-driven commands; typed ones just update the panel line.
    fn reply(&mut self, by_voice: bool, text: &str, expects_answer: bool) {
        if by_voice {
            self.say(text, expects_answer);
        } else {
            self.dice_line = Some(text.to_string());
        }
    }

    /// Mic button / Alt+Space. While DICE speaks this is a barge-in: stop speaking and listen.
    fn toggle_listen(&mut self) -> Task<Message> {
        if self.speaking || self.speaker.is_speaking() {
            self.speaker.stop();
            self.speaking = false;
            self.reopen_after_speech = false;
        } else if self.listening {
            return self.stop_listening();
        }
        if self.busy.is_some() {
            return Task::none();
        }
        self.start_listening(false)
    }

    /// Opens the mic. `auto` is the one-turn hands-free reopen (6 s no-speech timeout, panel untouched).
    fn start_listening(&mut self, auto: bool) -> Task<Message> {
        self.voice_gen = self.voice_gen.wrapping_add(1);
        self.busy = None;
        self.voice_error = None;
        self.auto_turn = false;
        self.recompute_visual();
        let cfg = SilenceConfig {
            silence_ms: 1800,
            no_speech_ms: if auto { REOPEN_NO_SPEECH_MS } else { 7500 },
            max_ms: 45_000,
            ..SilenceConfig::default()
        };
        match Recorder::start_with(cfg) {
            Ok(r) => {
                self.recorder = Some(r);
                self.listening = true;
                self.auto_turn = auto;
                self.level = 0.0;
                self.bands = [0.0; 3];
                self.recompute_visual();
            }
            Err(e) => self.voice_error = Some(e),
        }
        if auto {
            Task::none()
        } else {
            self.open_panel()
        }
    }

    fn stop_listening(&mut self) -> Task<Message> {
        self.listening = false;
        self.level = 0.0;
        self.bands = [0.0; 3];
        let Some(rec) = self.recorder.take() else {
            self.recompute_visual();
            return Task::none();
        };
        let (samples, rate) = rec.stop();
        drop(rec);
        if samples.is_empty() {
            if !std::mem::take(&mut self.auto_turn) {
                self.voice_error = Some("No speech captured.".into());
            }
            self.recompute_visual();
            return Task::none();
        }
        self.voice_gen = self.voice_gen.wrapping_add(1);
        let gen = self.voice_gen;
        self.busy = Some(Busy::Transcribing);
        self.recompute_visual();
        let (base, token) = (http_base(), self.token());
        Task::perform(
            blocking(move || voice::transcribe(&base, token.as_deref(), voice::encode_wav(&samples, rate))),
            move |r| Message::Transcribed(gen, r),
        )
    }

    fn explain_query(&mut self, prompt: &str, force_browser_tab: bool) -> Task<Message> {
        self.voice_gen = self.voice_gen.wrapping_add(1);
        let gen = self.voice_gen;
        self.busy = Some(Busy::Thinking);
        if force_browser_tab {
            self.voice_error = None;
            self.dice_line = Some("Analysing current browser tab\u{2026}".into());
        }
        self.recompute_visual();
        let r = &self.research;
        let mut ctx = if force_browser_tab {
            ExplainContext {
                request_id: None,
                active_source_title: None,
                active_source_url: None,
                latest_highlight: None,
            }
        } else {
            ExplainContext {
                request_id: r.request_id.clone(),
                active_source_title: r.active_source().map(|s| s.title.clone()),
                active_source_url: r.active_source().map(|s| s.url.clone()),
                latest_highlight: r.highlights.last().map(|h| h.passage.clone()),
            }
        };
        let (base, token, prompt) = (http_base(), self.token(), prompt.to_string());
        Task::perform(
            blocking(move || {
                if force_browser_tab {
                    let Some(tab) = crate::browser::active_browser_tab() else {
                        return Err("No open web page found in your browser.".into());
                    };
                    ctx.active_source_url = Some(tab.url);
                    ctx.active_source_title = Some(tab.title);
                } else {
                    let lower = prompt.to_lowercase();
                    let wants_focused_tab = ctx.active_source_url.is_none()
                        || lower.contains("tab")
                        || lower.contains("browser")
                        || lower.contains("looking at");
                    if wants_focused_tab {
                        if let Some(tab) = crate::browser::active_browser_tab() {
                            ctx.active_source_url = Some(tab.url);
                            ctx.active_source_title = Some(tab.title);
                            ctx.request_id = None;
                        }
                    }
                }
                voice::explain(&base, token.as_deref(), &prompt, &ctx)
            }),
            move |r| Message::Explained(gen, r),
        )
    }

    /// No queued source remains after the active one.
    fn is_last_source(&self) -> bool {
        let active = self.research.active_source_id.as_deref();
        !self.research.sources.iter().any(|s| s.status == SourceStatus::Queued && Some(s.id.as_str()) != active)
    }

    fn resolve_source(&self, target: &str) -> Option<&SourceItem> {
        resolve_source_in(&self.displayed().sources, target)
    }

    /// Starts a new research job, atomically replacing any active one on the backend.
    fn start_research(&mut self, q: &str, by_voice: bool) {
        self.voice_gen = self.voice_gen.wrapping_add(1);
        self.busy = None;
        self.speaker.stop();
        self.speaking = false;
        self.reopen_after_speech = false;
        self.note.clear();
        self.voice_error = None;
        self.dice_line = None;
        self.recompute_visual();
        let prev = self.research.clone();
        if self.research.state.is_active() {
            // Let `submit_with_prev()` replace the active job atomically via `replaceActive: true`
            // without racing `Command::Stop` ahead of `Command::Submit`.
            self.research = Research::default();
            self.agents = default_agents();
        }
        self.query = q.to_string();
        if let Err(e) = self.submit_with_prev(q, by_voice, prev.clone()) {
            self.research = self.pre_submit.take().unwrap_or(prev);
            self.voice_error = Some(e.clone());
            self.reply(by_voice, &e, false);
        }
    }

    fn stop_research(&mut self) {
        self.voice_gen = self.voice_gen.wrapping_add(1);
        self.busy = None;
        self.reopen_after_speech = false;
        self.speaker.stop();
        self.speaking = false;
        self.recompute_visual();
        let Some(tx) = &self.ws_tx else {
            self.voice_error = Some("Backend offline.".into());
            return;
        };
        let req_id = self.research.request_id.as_deref().unwrap_or("");
        let active = self.research.active_source_id.as_deref();
        let _ = tx.unbounded_send(protocol::encode_command(&Command::Stop, req_id, active));
        if self.research.state.is_active() {
            self.research.step = "Stopping\u{2026}".into();
        }
        self.voice_error = None;
        self.dice_line = Some("Stopping research\u{2026}".into());
    }

    /// "Cancel": stop listening or speaking; research keeps running.
    fn cancel_voice(&mut self) {
        self.voice_gen = self.voice_gen.wrapping_add(1);
        self.busy = None;
        self.voice_error = None;
        self.speaker.stop();
        self.speaking = false;
        self.reopen_after_speech = false;
        self.auto_turn = false;
        if let Some(rec) = self.recorder.take() {
            let _ = rec.stop();
        }
        self.listening = false;
        self.level = 0.0;
        self.bands = [0.0; 3];
        self.recompute_visual();
    }

    fn run_voice_command(&mut self, cmd: VoiceCommand, by_voice: bool) -> Task<Message> {
        let r = &self.research;
        match &cmd {
            VoiceCommand::Research(q) | VoiceCommand::Query(q) => self.start_research(q, by_voice),
            VoiceCommand::AnalyseTab => {
                if !self.connected() {
                    self.reply(by_voice, "Backend offline.", false);
                } else {
                    return self.explain_query("Analyse and summarize the current browser tab.", true);
                }
            }
            VoiceCommand::StopSpeaking => {
                self.voice_gen = self.voice_gen.wrapping_add(1);
                self.busy = None;
                self.speaker.stop();
                self.speaking = false;
                self.reopen_after_speech = false;
                self.recompute_visual();
            }
            VoiceCommand::Stop => {
                if self.research.state.is_active() {
                    self.stop_research();
                } else {
                    self.voice_gen = self.voice_gen.wrapping_add(1);
                    self.busy = None;
                    self.reopen_after_speech = false;
                    self.speaker.stop();
                    self.speaking = false;
                    self.recompute_visual();
                }
            }
            VoiceCommand::Cancel => self.cancel_voice(),
            VoiceCommand::Mute => {
                self.voice_gen = self.voice_gen.wrapping_add(1);
                self.busy = None;
                self.speaker.stop();
                self.speaking = false;
                self.muted = true;
                self.reopen_after_speech = false;
                self.dice_line = Some("Okay, I'll stay quiet. Say \"you can talk again\" to unmute.".into());
                self.recompute_visual();
            }
            VoiceCommand::Unmute => {
                self.muted = false;
                self.reply(by_voice, "Okay, I'll talk again.", false);
            }
            VoiceCommand::Help => self.reply(by_voice, help_speech(), true),
            VoiceCommand::Status => {
                let line = status_speech(r.state, r.processed(), r.sources.len(), r.highlights.len());
                self.reply(by_voice, &line, false);
            }
            VoiceCommand::ReadHighlights => {
                let line = highlights_speech(&r.highlights);
                self.reply(by_voice, &line, false);
            }
            VoiceCommand::Repeat => {
                let line = self.last_spoken.clone().unwrap_or_else(|| "I haven't said anything yet.".into());
                self.reply(by_voice, &line, false);
            }
            // The backend has no previous-source command yet, but we can open the active link directly.
            VoiceCommand::PreviousSource => self.reply(by_voice, "Going back isn't supported yet.", false),
            VoiceCommand::OpenSource => {
                if let Some(url) = r.active_source().map(|s| s.url.clone()).filter(|u| !u.is_empty()) {
                    match crate::browser::open_in_default_browser(&url) {
                        Ok(()) => self.reply(by_voice, "Opened in your browser.", false),
                        Err((_, msg)) => {
                            self.export_msg = Some(msg.clone());
                            self.reply(by_voice, &msg, false);
                        }
                    }
                } else {
                    self.reply(by_voice, "No active source link to open.", false);
                }
            }
            VoiceCommand::StillSearching => {
                self.reply(by_voice, "Still looking for sources. Say status to check progress.", false);
            }
            VoiceCommand::Explain(prompt) => return self.explain_query(prompt, false),
            VoiceCommand::CopySummary => {
                let text = markdown(self.displayed());
                self.export_msg = Some("Copied summary to clipboard".into());
                self.reply(by_voice, "Copied summary to clipboard.", false);
                return iced::clipboard::write(text);
            }
            VoiceCommand::CopyHighlights => {
                let r = self.displayed();
                if r.highlights.is_empty() {
                    self.export_msg = Some("No highlights to copy.".into());
                    self.reply(by_voice, "No highlights saved yet.", false);
                } else {
                    let count = r.highlights.len();
                    let text = formatted_highlights(r);
                    self.export_msg = Some(format!("Copied {count} highlight(s) to clipboard"));
                    self.reply(by_voice, "Copied highlights to clipboard.", false);
                    return iced::clipboard::write(text);
                }
            }
            VoiceCommand::PasteHighlight => return iced::clipboard::read().map(Message::ClipboardRead),
            VoiceCommand::ExportDocx => {
                let res = export_docx(self.displayed());
                match res {
                    Ok(path) => {
                        self.export_msg = Some(format!("Saved {}", path.display()));
                        self.reply(by_voice, "Exported Word document.", false);
                    }
                    Err(e) => {
                        self.export_msg = Some(e.clone());
                        self.reply(by_voice, &e, false);
                    }
                }
            }
            VoiceCommand::ExportMarkdown => {
                let res = export_markdown(self.displayed());
                match res {
                    Ok(path) => {
                        self.export_msg = Some(format!("Saved {}", path.display()));
                        self.reply(by_voice, "Exported Markdown.", false);
                    }
                    Err(e) => {
                        self.export_msg = Some(e.clone());
                        self.reply(by_voice, &e, false);
                    }
                }
            }
            VoiceCommand::HighlightMatch(q) => {
                if !self.connected() || self.research.request_id.is_none() || !self.research.state.is_active() {
                    self.reply(by_voice, "There's no active research. Say research followed by a topic.", false);
                } else {
                    self.send(&Command::SaveHighlightMatch { match_query: q.clone() });
                    self.reply(by_voice, "Highlighting the matching paragraph.", false);
                }
            }
            VoiceCommand::OpenSourceTarget(t) => {
                if let Some((title, url)) = self.resolve_source(t).map(|s| (s.title.clone(), s.url.clone())).filter(|(_, u)| !u.is_empty()) {
                    match crate::browser::open_in_default_browser(&url) {
                        Ok(()) => self.reply(by_voice, &format!("Opened {title}."), false),
                        Err((_, msg)) => {
                            self.export_msg = Some(msg.clone());
                            self.reply(by_voice, &msg, false);
                        }
                    }
                } else {
                    self.reply(by_voice, "Could not find that source.", false);
                }
            }
            VoiceCommand::JumpToSource(t) => {
                if let Some((id, title)) = self.resolve_source(t).map(|s| (s.id.clone(), s.title.clone())) {
                    if !self.connected() || self.research.request_id.is_none() {
                        self.reply(by_voice, "There's no active research. Say research followed by a topic.", false);
                    } else {
                        self.send(&Command::JumpToSource { target_source_id: id });
                        self.reply(by_voice, &format!("Switching to {title}."), false);
                    }
                } else {
                    self.reply(by_voice, "Could not find that source.", false);
                }
            }
            VoiceCommand::SkipSourceTarget(t) => {
                if let Some((id, title)) = self.resolve_source(t).map(|s| (s.id.clone(), s.title.clone())) {
                    if !self.connected() || self.research.request_id.is_none() {
                        self.reply(by_voice, "There's no active research. Say research followed by a topic.", false);
                    } else {
                        self.send(&Command::SkipTargetSource { target_source_id: id });
                        self.reply(by_voice, &format!("Skipped {title}."), false);
                    }
                } else {
                    self.reply(by_voice, "Could not find that source.", false);
                }
            }
            VoiceCommand::ReadNotes => {
                let line = notes_speech(&self.displayed().notes);
                self.reply(by_voice, &line, false);
            }
            VoiceCommand::ReadValidation => {
                let d = self.displayed();
                let line = validation_summary_speech(d.validation, &d.validation_notes);
                self.reply(by_voice, &line, false);
            }
            VoiceCommand::ToggleHistory => {
                self.view = PanelView::History;
                self.reply(by_voice, "Showing saved sessions.", false);
                let open = self.open_panel();
                let load = self.load_history();
                return Task::batch([open, load]);
            }
            VoiceCommand::SetHandsFree(on) => {
                self.conversation_mode = *on;
                if !on {
                    self.reopen_after_speech = false;
                }
                let msg = if *on { "Hands-free mode enabled." } else { "Hands-free mode disabled." };
                self.reply(by_voice, msg, false);
            }
            VoiceCommand::SummarizeSession => {
                return self.explain_query(
                    "Summarize our key findings, highlights, and notes from this research session.",
                    false,
                );
            }
            VoiceCommand::Empty => {
                self.reply(by_voice, UNCLEAR_SPEECH, true);
            }
            other => {
                if let Some(c) = command_for(other) {
                    if self.research.request_id.is_none() || !self.connected() {
                        self.voice_error = Some("No active research for that command.".into());
                        self.reply(by_voice, "There's no active research. Say research followed by a topic.", false);
                    } else {
                        let last = self.is_last_source();
                        self.send(&c);
                        match other {
                            VoiceCommand::SaveHighlight => self.reply(by_voice, "Saved.", false),
                            VoiceCommand::Note(_) => self.reply(by_voice, "Noted.", false),
                            VoiceCommand::SkipSource if last => {
                                self.reply(by_voice, "Skipped. That was the last one.", false);
                            }
                            VoiceCommand::SkipSource => self.pending_ack = Some("Skipped.".into()),
                            VoiceCommand::NextSource if last => self.reply(by_voice, "That was the last one.", false),
                            _ => {}
                        }
                    }
                }
            }
        }
        Task::none()
    }

    fn on_transcript(&mut self, text: String) -> Task<Message> {
        self.busy = None;
        self.voice_error = None;
        self.recompute_visual();
        let was_auto = std::mem::take(&mut self.auto_turn);
        self.dice_line = None;
        if text.trim().is_empty() {
            return self.unclear(was_auto);
        }
        self.transcript = Some(text.clone());
        // Talking to DICE mid-session means the user wants spoken guidance.
        if self.research.state.is_active() {
            self.voice_started = true;
        }
        let cmd = voice::parse_conversational_command(&text, self.research.state);
        if cmd == VoiceCommand::Empty {
            return self.unclear(was_auto);
        }
        self.run_voice_command(cmd, true)
    }

    /// Unclear input gets one spoken retry prompt; a silent auto-reopened turn stays quiet.
    fn unclear(&mut self, was_auto: bool) -> Task<Message> {
        if !was_auto {
            self.say(UNCLEAR_SPEECH, true);
        }
        Task::none()
    }

    fn load_history(&mut self) -> Task<Message> {
        if self.history_loading {
            return Task::none();
        }
        self.history_loading = true;
        self.history_error = None;
        let (base, token) = (http_base(), self.token());
        Task::perform(blocking(move || sessions::list_sessions(&base, token.as_deref())), Message::HistoryLoaded)
    }

    fn sample_ram(&mut self) -> Task<Message> {
        if self.ram_busy {
            return Task::none();
        }
        self.ram_busy = true;
        let (mon, b, c) = (self.ram.clone(), self.backend.pid(), self.sidecar_sup.pid());
        Task::perform(
            blocking(move || mon.lock().map(|mut m| m.sample(b, c)).map_err(|e| e.to_string())),
            |r| match r {
                Ok(s) => Message::RamSampled(s),
                Err(_) => Message::RamSampled(RamSnapshot {
                    app_mb: 0.0,
                    backend_mb: None,
                    sidecar_mb: None,
                    total_mb: 0.0,
                    peak_mb: 0.0,
                    baseline_mb: 0.0,
                }),
            },
        )
    }

    /// The backend still holds an earlier job for this user: drop the fake Discovering
    /// state, ask for a replay (which gets adopted) and tell the user how to proceed.
    fn on_job_already_active(&mut self) {
        if let Some(prev) = self.pre_submit.take() {
            self.research = prev;
        } else {
            self.research = Research::default();
        }
        if let Some(tx) = &self.ws_tx {
            let _ = tx.unbounded_send(protocol::encode_command(&Command::RequestState, "", None));
        }
        self.voice_started = false;
        self.busy_notice = true;
        self.say(JOB_ACTIVE_LINE, false);
        self.recompute_visual();
    }

    fn send(&self, cmd: &Command) {
        let (Some(tx), Some(id)) = (&self.ws_tx, &self.research.request_id) else { return };
        let active = self.research.active_source_id.as_deref();
        let _ = tx.unbounded_send(protocol::encode_command(cmd, id, active));
    }

    /// Stops backend and sidecar in parallel on a worker thread (each gets SIGTERM at once,
    /// so the wait is one shared grace period, not two), then exits. The UI never blocks.
    fn begin_shutdown(&mut self) -> Task<Message> {
        if self.quitting {
            return Task::none();
        }
        self.quitting = true;
        self.speaker.stop();
        let (backend, sidecar) = (self.backend.clone(), self.sidecar_sup.clone());
        Task::perform(
            blocking(move || {
                let b = std::thread::spawn(move || backend.shutdown());
                sidecar.shutdown();
                let _ = b.join();
                Ok(())
            }),
            |_| Message::ExitNow,
        )
    }

    fn open_panel(&mut self) -> Task<Message> {
        if self.panel.is_some() {
            return Task::none();
        }
        let pos = platform::panel_position(self.orb_pos, self.panel_height, self.area);
        let (id, open) = window::open(panel_window_settings(pos, self.panel_height));
        self.panel = Some(id);
        self.panel_focused = false;
        Task::batch([open.map(|_| Message::PanelOpened), self.sample_ram()])
    }

    fn close_panel(&mut self) -> Task<Message> {
        match self.panel.take() {
            Some(id) => {
                self.panel_closed_at = Some(Instant::now());
                window::close(id)
            }
            None => Task::none(),
        }
    }

    fn toggle_panel(&mut self) -> Task<Message> {
        if self.panel.is_some() {
            self.close_panel()
        } else if self.panel_closed_at.is_some_and(|t| t.elapsed() < REOPEN_GUARD) {
            Task::none()
        } else {
            self.open_panel()
        }
    }

    fn note_orb_moved(&mut self, pos: Point) -> Task<Message> {
        self.orb_pos = pos;
        // Startup/rescale Moved events are not user intent; persisting them
        // overwrote the bottom-right default with transient coordinates.
        if !self.user_dragging {
        } else if self.last_save.elapsed() >= SAVE_INTERVAL {
            save_orb_pos(pos);
            self.last_save = Instant::now();
            self.save_pending = false;
        } else {
            self.save_pending = true;
        }
        match self.panel {
            Some(id) => window::move_to(id, platform::panel_position(pos, self.panel_height, self.area)),
            None => Task::none(),
        }
    }

    fn update(&mut self, message: Message) -> Task<Message> {
        if debug_enabled()
            && !matches!(
                message,
                Message::Tick(_)
                    | Message::OrbMove(_)
                    | Message::Voice(VoiceEvent::Level(_))
                    | Message::PasswordChanged(_)
                    | Message::EmailChanged(_)
            )
        {
            eprintln!("[dice:debug] {message:?}");
        }
        match message {
            Message::SelfTestToggle => return self.toggle_panel(),
            Message::OrbPress => {
                // A new press means any previous OS-driven drag has ended.
                self.user_dragging = false;
                self.pressed = true;
                self.press_origin = Some(self.cursor);
            }
            Message::OrbMove(p) => {
                self.cursor = p;
                if let (true, Some(o)) = (self.pressed, self.press_origin) {
                    let (dx, dy) = (p.x - o.x, p.y - o.y);
                    if (dx * dx + dy * dy).sqrt() > DRAG_THRESHOLD {
                        self.pressed = false;
                        self.press_origin = None;
                        self.user_dragging = true;
                        return window::drag(self.orb_id);
                    }
                }
            }
            Message::OrbRelease => {
                let was_click = self.pressed;
                self.pressed = false;
                self.press_origin = None;
                if was_click {
                    return self.toggle_panel();
                }
                // Drag release: persist the final position immediately.
                save_orb_pos(self.orb_pos);
                self.last_save = Instant::now();
                self.save_pending = false;
            }
            Message::OrbEnter => self.hovered = true,
            Message::OrbExit => self.hovered = false,
            Message::Tick(_) => self.t = self.visual_since.elapsed().as_secs_f32(),
            Message::FlushSave => {
                if self.save_pending {
                    save_orb_pos(self.orb_pos);
                    self.last_save = Instant::now();
                    self.save_pending = false;
                }
            }
            Message::Window(id, event) => return self.on_window_event(id, event),
            Message::PanelOpened => {
                return iced::widget::operation::focus(QUERY_ID);
            }
            Message::PanelMeasured(size) => {
                let h = size.height.clamp(PANEL_MIN_H, PANEL_MAX_H);
                if let Some(id) = self.panel {
                    if (h - self.panel_height).abs() > 0.5 {
                        self.panel_height = h;
                        // If the window is not open yet this resize is dropped;
                        // the Opened handler re-applies `panel_height`.
                        let pos = platform::panel_position(self.orb_pos, h, self.area);
                        return Task::batch([
                            window::resize(id, Size::new(PANEL_WIDTH, h)),
                            window::move_to(id, pos),
                        ]);
                    }
                }
            }
            Message::Hotkey | Message::ToggleListen => return self.toggle_listen(),
            Message::Voice(ev) => return self.on_voice(ev),
            Message::Transcribed(gen, r) => {
                if gen != self.voice_gen {
                    return Task::none();
                }
                match r {
                    Ok(text) => return self.on_transcript(text),
                    Err(e) => {
                        self.busy = None;
                        self.voice_error = Some(e);
                        self.recompute_visual();
                    }
                }
            }
            Message::Explained(gen, r) => {
                if gen != self.voice_gen {
                    return Task::none();
                }
                self.busy = None;
                match r {
                    Ok(reply) => {
                        self.voice_error = None;
                        if reply.available && !reply.text.trim().is_empty() {
                            self.speak(&reply.text);
                        } else if !reply.text.trim().is_empty() {
                            self.dice_line = Some(reply.text);
                        }
                    }
                    Err(e) => self.voice_error = Some(e),
                }
                self.recompute_visual();
            }
            Message::AuthChecked(required, refreshed) => {
                self.auth_required = Some(required);
                if let Some(s) = refreshed {
                    self.email = s.email.clone();
                    self.token = Some(s.access_token);
                }
                if !self.history_loaded && self.sessions_ready() {
                    return self.load_history();
                }
            }
            Message::EmailChanged(v) => self.email_input = v,
            Message::PasswordChanged(v) => self.password_input = v,
            Message::SignIn => {
                let (Some(url), Some(key)) = (auth::supabase_url(), auth::supabase_anon_key()) else {
                    self.auth_error = Some("Set SUPABASE_URL and SUPABASE_ANON_KEY".into());
                    return Task::none();
                };
                if self.signing_in || self.email_input.trim().is_empty() || self.password_input.is_empty() {
                    return Task::none();
                }
                self.signing_in = true;
                self.auth_error = None;
                let (email, pw) = (self.email_input.trim().to_string(), self.password_input.clone());
                return Task::perform(blocking(move || auth::sign_in(&url, &key, &email, &pw)), Message::SignedIn);
            }
            Message::SignedIn(r) => {
                self.signing_in = false;
                self.password_input.clear();
                match r {
                    Ok(sess) => {
                        auth::save(&sess);
                        self.email = sess.email.clone();
                        self.token = Some(sess.access_token);
                        self.auth_error = None;
                        self.history_loaded = false;
                        self.history_error = None;
                        if self.sessions_ready() {
                            return self.load_history();
                        }
                    }
                    Err(e) => self.auth_error = Some(e),
                }
            }
            Message::SignOut => {
                auth::clear();
                self.token = auth::bearer();
                self.email = None;
                self.auth_error = None;
                self.history.clear();
                self.history_loaded = false;
                self.requested_session_id = None;
                self.session_loading = false;
                self.viewing = None;
                self.view = PanelView::Live;
            }
            Message::ToggleHistory => {
                self.view = if self.view == PanelView::History { PanelView::Live } else { PanelView::History };
                if self.view == PanelView::History && !self.history_loaded {
                    return self.load_history();
                }
            }
            Message::RefreshHistory => return self.load_history(),
            Message::HistoryLoaded(r) => {
                self.history_loading = false;
                match r {
                    Ok(list) => {
                        self.history = list;
                        self.history_loaded = true;
                        self.history_error = None;
                    }
                    Err(e) => self.history_error = Some(e),
                }
            }
            Message::OpenSession(id) => {
                self.session_loading = true;
                self.history_error = None;
                self.requested_session_id = Some(id.clone());
                let (base, token, req_id) = (http_base(), self.token(), id.clone());
                return Task::perform(
                    blocking(move || sessions::get_session(&base, token.as_deref(), &req_id).map(|d| d.to_research())),
                    move |r| Message::SessionLoaded(id.clone(), r),
                );
            }
            Message::SessionLoaded(id, r) => {
                if self.requested_session_id.as_deref() != Some(id.as_str()) {
                    return Task::none();
                }
                self.session_loading = false;
                match r {
                    Ok(research) => self.viewing = Some(research),
                    Err(e) => self.history_error = Some(e),
                }
            }
            Message::CloseSession => {
                self.requested_session_id = None;
                self.session_loading = false;
                if self.viewing.is_some() {
                    self.viewing = None; // back to the list
                } else {
                    self.view = PanelView::Live;
                }
            }
            Message::RamTick => return self.sample_ram(),
            Message::RamSampled(s) => {
                self.ram_busy = false;
                if s.total_mb > 0.0 || s.app_mb > 0.0 {
                    self.ram_snapshot = Some(s);
                }
            }
            Message::Export => match export_markdown(self.displayed()) {
                Ok(path) => self.export_msg = Some(format!("Saved {}", path.display())),
                Err(e) => self.export_msg = Some(e),
            },
            Message::ExportDocx => match export_docx(self.displayed()) {
                Ok(path) => self.export_msg = Some(format!("Saved {}", path.display())),
                Err(e) => self.export_msg = Some(e),
            },
            Message::Service(which, status) => {
                match which {
                    Service::Backend => {
                        if matches!(status, ServiceStatus::Ready { .. })
                            && !self.observability_opened
                            && should_auto_open_observability()
                        {
                            open_in_browser(&observability_url());
                            self.observability_opened = true;
                        }
                        self.backend_status = status;
                    }
                    Service::Sidecar => self.sidecar_status = status,
                }
                self.recompute_visual();
            }
            Message::Ws(event) => return self.on_ws(event),
            Message::BrowserDone(req, result) => {
                if let (Some(tx), Some(frame)) = (&self.ws_tx, protocol::encode_browser_result(&req, result)) {
                    let _ = tx.unbounded_send(frame);
                }
            }
            Message::QueryChanged(q) => self.query = q,
            Message::NoteChanged(n) => self.note = n,
            Message::Ask => {
                if self.can_ask() {
                    let query = self.query.clone();
                    self.query.clear();
                    let cmd = voice::parse_conversational_command(&query, self.research.state);
                    return self.run_voice_command(cmd, false);
                }
            }
            Message::AnalyseTab => {
                if self.connected() && self.busy.is_none() {
                    return self.explain_query("Analyse and summarize the current browser tab.", true);
                }
            }
            Message::SaveHighlight => self.send(&Command::SaveHighlight),
            Message::PasteHighlight => return iced::clipboard::read().map(Message::ClipboardRead),
            Message::ClipboardRead(opt) => {
                let text = opt.map(|s| s.trim().to_string()).unwrap_or_default();
                if text.is_empty() {
                    self.export_msg = Some("Clipboard is empty.".into());
                } else if !self.connected() || self.research.request_id.is_none() || !self.research.state.is_active() {
                    let msg = "Start or resume an active research session to save a clipboard highlight.";
                    self.export_msg = Some(msg.into());
                    self.voice_error = Some(msg.into());
                } else {
                    self.send(&Command::SaveHighlightText { text });
                    self.export_msg = Some("Saved highlight from clipboard.".into());
                    self.voice_error = None;
                }
            }
            Message::CopyHighlight(idx) => {
                if let Some(h) = self.displayed().highlights.get(idx) {
                    let text = h.passage.clone();
                    self.export_msg = Some("Copied highlight to clipboard".into());
                    return iced::clipboard::write(text);
                }
            }
            Message::CopyHighlights => {
                let r = self.displayed();
                if !r.highlights.is_empty() {
                    let count = r.highlights.len();
                    let text = formatted_highlights(r);
                    self.export_msg = Some(format!("Copied {count} highlight(s) to clipboard"));
                    return iced::clipboard::write(text);
                }
            }
            Message::CopyNote(idx) => {
                if let Some(n) = self.displayed().notes.get(idx) {
                    let text = n.text.clone();
                    self.export_msg = Some("Copied note to clipboard".into());
                    return iced::clipboard::write(text);
                }
            }
            Message::NextSource => self.send(&Command::NextSource),
            Message::SkipSource => self.send(&Command::SkipSource),
            Message::AddNote => {
                let text = self.note.trim().to_string();
                if !text.is_empty() {
                    self.send(&Command::AddNote { text });
                    self.note.clear();
                }
            }
            Message::OpenUrl(url) => {
                if let Err((_, msg)) = crate::browser::open_in_default_browser(&url) {
                    self.export_msg = Some(msg);
                }
            }
            Message::Stop => {
                self.stop_research();
                self.recompute_visual();
            }
            Message::Copy => {
                let text = markdown(self.displayed());
                self.export_msg = Some("Copied to clipboard".into());
                return iced::clipboard::write(text);
            }
            Message::ClosePanel => return self.close_panel(),
            Message::OpenObservability => open_in_browser(&observability_url()),
            Message::Quit => return self.begin_shutdown(),
            Message::ExitNow => return iced::exit(),
            Message::OfflineTick => self.recompute_visual(),
            Message::ToggleConversation => {
                self.conversation_mode = !self.conversation_mode;
                if !self.conversation_mode {
                    self.reopen_after_speech = false;
                }
            }
        }
        Task::none()
    }

    fn on_window_event(&mut self, id: window::Id, event: window::Event) -> Task<Message> {
        match event {
            window::Event::Opened { .. } => {
                // winit sets the Regular activation policy at launch; re-apply
                // Accessory once the event loop runs so no Dock icon/menu bar shows.
                platform::hide_from_dock();
                let radius = if id == self.orb_id { 48.0 } else { 22.0 };
                let style = window::run(id, move |w| platform::apply_vibrancy(w, radius)).discard();
                if Some(id) != self.panel {
                    return style;
                }
                // Panel: take focus, and apply the height measured before the
                // window existed (that resize was dropped).
                // Self-test runs headless next to the user's work: don't steal focus.
                if std::env::var_os("DICE_SELFTEST_PANEL").is_none() {
                    platform::activate_app();
                }
                let pos = platform::panel_position(self.orb_pos, self.panel_height, self.area);
                return Task::batch([
                    style,
                    window::resize(id, Size::new(PANEL_WIDTH, self.panel_height)),
                    window::move_to(id, pos),
                    if std::env::var_os("DICE_SELFTEST_PANEL").is_none() {
                        Task::batch([window::gain_focus(id), iced::widget::operation::focus(QUERY_ID)])
                    } else {
                        Task::none()
                    },
                ]);
            }
            window::Event::Focused if Some(id) == self.panel => self.panel_focused = true,
            window::Event::Moved(p) if id == self.orb_id => return self.note_orb_moved(p),
            // Close on blur only after the panel really held focus; macOS reports
            // Unfocused for a fresh window of an inactive app, which used to
            // destroy the panel the instant it opened.
            window::Event::Unfocused if Some(id) == self.panel && self.panel_focused => {
                return self.close_panel();
            }
            window::Event::Closed if Some(id) == self.panel => {
                self.panel = None;
                self.panel_closed_at = Some(Instant::now());
            }
            window::Event::CloseRequested => {
                if id == self.orb_id {
                    return self.begin_shutdown();
                }
                if Some(id) == self.panel {
                    return self.close_panel();
                }
            }
            _ => {}
        }
        Task::none()
    }

    fn on_voice(&mut self, ev: VoiceEvent) -> Task<Message> {
        match ev {
            VoiceEvent::Level(l) => {
                if self.listening || self.speaking {
                    self.level = l.level;
                    self.bands = l.bands;
                }
                return Task::none();
            }
            VoiceEvent::AutoStopped => {
                if self.listening {
                    return self.stop_listening();
                }
            }
            VoiceEvent::Error(e) => {
                let is_capture_error = e.contains("Microphone") || e.contains("capture") || e.contains("recorder");
                if self.listening && is_capture_error {
                    if let Some(rec) = self.recorder.take() {
                        let _ = rec.stop();
                    }
                    self.listening = false;
                    self.auto_turn = false;
                }
                if !self.listening {
                    self.level = 0.0;
                    self.bands = [0.0; 3];
                }
                self.voice_error = Some(e);
                self.reopen_after_speech = false;
            }
            VoiceEvent::SpeakingStarted(id) => {
                self.speaking = true;
                self.speaking_gen = id;
            }
            VoiceEvent::SpeakingFinished(id) => {
                if id < self.speaking_gen || self.speaker.is_speaking() {
                    return Task::none();
                }
                self.speaking = false;
                if !self.listening {
                    self.level = 0.0;
                    self.bands = [0.0; 3];
                }
                // Hands-free: the prompt that just ended expects an answer, so reopen the mic once.
                let reopen = std::mem::take(&mut self.reopen_after_speech);
                if reopen
                    && self.conversation_mode
                    && !self.muted
                    && !self.quitting
                    && !self.listening
                    && self.busy.is_none()
                    && !self.speaker.is_speaking()
                {
                    let task = self.start_listening(true);
                    self.recompute_visual();
                    return task;
                }
            }
        }
        self.recompute_visual();
        Task::none()
    }

    fn on_ws(&mut self, event: WsEvent) -> Task<Message> {
        match event {
            WsEvent::Connected(tx) => {
                let req_id = self.research.request_id.as_deref().unwrap_or("");
                let active = self.research.active_source_id.as_deref();
                let _ = tx.unbounded_send(protocol::encode_command(&Command::RequestState, req_id, active));
                self.ws_tx = Some(tx);
                self.ws_state = WsState::Connected;
                self.offline_since = None;
                self.voice_error = None;
                if !self.history_loaded && self.sessions_ready() {
                    self.recompute_visual();
                    return self.load_history();
                }
            }
            WsEvent::Disconnected(mut reason) => {
                if let Some(t) = self.token.as_deref().filter(|t| !t.is_empty()) {
                    reason = reason.replace(t, "***");
                }
                self.ws_tx = None;
                if !matches!(self.ws_state, WsState::Offline(_)) {
                    self.offline_since = Some(Instant::now());
                }
                self.ws_state = WsState::Offline(reason);
            }
            WsEvent::Frame(raw) => match protocol::parse_event(&raw) {
                Some(BackendEvent::Browser(req)) => {
                    let client = self.sidecar.clone();
                    let action = req.action.clone();
                    return Task::perform(
                        async move {
                            tokio::task::spawn_blocking(move || client.run(&action))
                                .await
                                .unwrap_or_else(|e| Err(("SIDECAR_UNAVAILABLE".to_string(), e.to_string())))
                        },
                        move |result| Message::BrowserDone(req.clone(), result),
                    );
                }
                Some(other) => {
                    let mine = |rid: &str| self.research.request_id.as_deref() == Some(rid);
                    let queue_ready = matches!(&other, BackendEvent::QueueReady { request_id, .. } if mine(request_id));
                    let active_changed = matches!(&other, BackendEvent::ActiveChanged { request_id, .. } if mine(request_id));
                    if let BackendEvent::Error { request_id, code: Some(code), .. } = &other {
                        if code == "JOB_ALREADY_ACTIVE" && mine(request_id.as_deref().unwrap_or_default()) {
                            self.on_job_already_active();
                            return Task::none();
                        }
                    }
                    let (prev_state, prev_validation) = (self.research.state, self.research.validation);
                    let adopting = self.research.would_adopt(&other);
                    if let BackendEvent::AgentStatus { request_id, label, status, detail } = &other {
                        if self.research.request_id.as_deref() == Some(request_id.as_str()) {
                            if let Some(id) = agent_id_of(&raw) {
                                apply_agent(&mut self.agents, &id, label, status, detail.clone());
                            }
                        }
                    }
                    self.research.apply_or_adopt(other);
                    if adopting {
                        self.view = PanelView::Live;
                        self.viewing = None;
                        self.agents = default_agents();
                        self.voice_error = None;
                        if !std::mem::take(&mut self.busy_notice) {
                            self.dice_line = Some(format!("Resumed a previous search: {}", self.research.query));
                        }
                    }
                    if prev_state != self.research.state
                        && matches!(
                            self.research.state,
                            ResearchState::Completed | ResearchState::Failed | ResearchState::Cancelled
                        )
                    {
                        self.history_loaded = false;
                    }
                    if self.voice_started {
                        let r = &self.research;
                        let mut line: Option<(String, bool)> = None;
                        if prev_state != ResearchState::Completed && r.state == ResearchState::Completed {
                            self.pending_ack = None;
                            line = Some((completion_speech(r.highlights.len(), r.validation), false));
                        } else if r.state == ResearchState::Completed && prev_validation != r.validation {
                            line = validation_speech(r.validation).map(|m| (m, false));
                        } else if queue_ready {
                            self.suppress_next_active = !r.sources.is_empty();
                            line = Some((queue_ready_speech(&r.sources), true));
                        } else if active_changed {
                            if std::mem::take(&mut self.suppress_next_active) {
                                // The queue-ready intro already named this source.
                            } else if let Some(idx) = r
                                .active_source_id
                                .as_deref()
                                .and_then(|id| r.sources.iter().position(|s| s.id == id))
                            {
                                let mut text = active_speech(idx + 1, r.sources.len(), &r.sources[idx].title);
                                if let Some(ack) = self.pending_ack.take() {
                                    text = format!("{ack} {text}");
                                }
                                line = Some((text, false));
                            }
                        }
                        if let Some((text, expects)) = line {
                            self.say(&text, expects);
                        }
                    }
                }
                None => {}
            },
        }
        self.recompute_visual();
        Task::none()
    }

    fn subscription(&self) -> Subscription<Message> {
        let mut subs = vec![
            ws::subscription(ws_url_with_token(&services::backend_ws_url(), self.token.as_deref())).map(Message::Ws),
            hotkey::subscription().map(|()| Message::Hotkey),
            voice::subscription().map(Message::Voice),
            status_subscription().map(|(s, st)| Message::Service(s, st)),
            window::events().map(|(id, e)| Message::Window(id, e)),
        ];
        if self.panel.is_some() {
            subs.push(iced::keyboard::listen().filter_map(|e| match e {
                iced::keyboard::Event::KeyPressed {
                    key: iced::keyboard::Key::Named(iced::keyboard::key::Named::Escape),
                    ..
                } => Some(Message::ClosePanel),
                _ => None,
            }));
        }
        if self.panel.is_some() {
            subs.push(iced::time::every(RAM_INTERVAL).map(|_| Message::RamTick));
        }
        if self.visual.animates() {
            subs.push(iced::time::every(Duration::from_millis(33)).map(Message::Tick));
        }
        if matches!(self.ws_state, WsState::Offline(_)) {
            subs.push(iced::time::every(Duration::from_secs(1)).map(|_| Message::OfflineTick));
        }
        if self.save_pending {
            subs.push(iced::time::every(SAVE_INTERVAL).map(|_| Message::FlushSave));
        }
        Subscription::batch(subs)
    }

    // ---------- views ----------

    fn view(&self, id: window::Id) -> Element<'_, Message> {
        if id == self.orb_id {
            self.orb_view()
        } else {
            self.panel_view()
        }
    }

    fn orb_view(&self) -> Element<'_, Message> {
        let orb = canvas(OrbCanvas { visual: self.visual, t: self.t, hovered: self.hovered, level: self.level, bands: self.bands })
            .width(Length::Fixed(ORB_SIZE))
            .height(Length::Fixed(ORB_SIZE));
        mouse_area(orb)
            .on_press(Message::OrbPress)
            .on_move(Message::OrbMove)
            .on_release(Message::OrbRelease)
            .on_enter(Message::OrbEnter)
            .on_exit(Message::OrbExit)
            .into()
    }

    fn panel_view(&self) -> Element<'_, Message> {
        let accent = theme::accent(self.visual);
        let ctl = theme::control_accent(self.visual);

        let conn = match &self.ws_state {
            WsState::Connected => Connection::Connected,
            WsState::Connecting => Connection::Connecting,
            WsState::Offline(_) => Connection::Offline,
        };
        let (cg, cl, cc) = theme::connection_style(conn);
        let mut badge: Element<'_, Message> = theme::chip(cg, cl, cc);
        if let WsState::Offline(why) = &self.ws_state {
            badge = tooltip(badge, text(why.clone()).size(12), tooltip::Position::Bottom).into();
        }
        let history_label = if self.view == PanelView::History { "Live" } else { "History" };
        let strip = container(space::vertical()).width(Length::Fill).height(3).style(theme::accent_strip(accent));
        let header = row![
            container(space::vertical()).width(9).height(9).style(theme::dot(accent)),
            text("DICE").size(18).color(INK),
            badge,
            space::horizontal(),
            button(text("Analyse tab").size(12))
                .on_press_maybe((self.connected() && self.busy.is_none()).then_some(Message::AnalyseTab))
                .style(theme::secondary_button)
                .padding([3, 8]),
            tooltip(
                button(text("Metrics").size(12))
                    .on_press(Message::OpenObservability)
                    .style(theme::secondary_button)
                    .padding([3, 10]),
                text("Open live Observability Dashboard").size(12),
                tooltip::Position::Bottom,
            ),
            button(text(history_label).size(12))
                .on_press(Message::ToggleHistory)
                .style(theme::secondary_button)
                .padding([3, 10]),
            button(text("\u{2715}").size(13)).on_press(Message::ClosePanel).style(theme::link_button).padding(4),
        ]
        .spacing(8)
        .align_y(iced::Alignment::Center);

        let mut body = column![strip, header].spacing(10);
        if self.needs_sign_in() {
            body = body.push(self.sign_in_view(ctl));
        } else if self.view == PanelView::History {
            body = body.push(self.history_view(ctl));
        } else {
            body = body.push(self.live_view(ctl));
        }

        let mut errors: Vec<String> = Vec::new();
        if self.view == PanelView::Live {
            if let Some(e) = &self.research.error {
                errors.push(e.clone());
            }
        }
        if let ServiceStatus::Unavailable(m) = &self.backend_status {
            errors.push(format!("Backend unavailable: {m}"));
        }
        if let ServiceStatus::Unavailable(m) = &self.sidecar_status {
            errors.push(format!("Browser sidecar unavailable: {m}"));
        }
        if let Some(e) = &self.hotkey_error {
            errors.push(e.clone());
        }
        for e in errors {
            body = body.push(text(e).size(12).color(theme::ERROR));
        }

        let r = self.displayed();
        let has_content = !r.highlights.is_empty() || !r.notes.is_empty() || !r.citations.is_empty();
        let live = self.view == PanelView::Live;
        let actions = row![
            button(text("Stop").size(12))
                .on_press_maybe((live && r.state.is_active()).then_some(Message::Stop))
                .style(theme::secondary_button)
                .padding([4, 8]),
            button(text("Copy").size(12))
                .on_press_maybe(has_content.then_some(Message::Copy))
                .style(theme::secondary_button)
                .padding([4, 8]),
            button(text("Export MD").size(12))
                .on_press_maybe(has_content.then_some(Message::Export))
                .style(theme::secondary_button)
                .padding([4, 8]),
            button(text("Export DOCX").size(12))
                .on_press_maybe(has_content.then_some(Message::ExportDocx))
                .style(theme::secondary_button)
                .padding([4, 8]),
            space::horizontal(),
            button(text("Quit").size(12)).on_press(Message::Quit).style(theme::danger_button).padding([4, 8]),
        ]
        .spacing(4)
        .align_y(iced::Alignment::Center);
        body = body.push(actions);
        if let Some(m) = &self.export_msg {
            body = body.push(text(m.clone()).size(11).color(SECONDARY));
        }

        let mut foot = row![].spacing(8).align_y(iced::Alignment::Center);
        if let Some(s) = &self.ram_snapshot {
            foot = foot.push(text(ram_line(s)).size(10).color(MUTED));
        }
        foot = foot.push(space::horizontal());
        if let Some(email) = &self.email {
            foot = foot.push(text(email.clone()).size(10).color(MUTED));
            foot = foot.push(
                button(text("Sign out").size(10)).on_press(Message::SignOut).style(theme::link_button).padding(0),
            );
        }
        body = body.push(foot);

        let panel = container(body).padding(16).width(Length::Fill).style(theme::panel_style);
        // The sensor sits inside a scrollable so it measures the content's
        // natural height. Bounded by the window it could only ever shrink, so the
        // panel never grew when sources/agents/RAM rows appeared. Past the
        // height cap the content scrolls.
        scrollable(sensor(panel).on_show(Message::PanelMeasured).on_resize(Message::PanelMeasured))
            .direction(scrollable::Direction::Vertical(
                scrollable::Scrollbar::new().width(4).scroller_width(4).margin(2),
            ))
            .height(Length::Fill)
            .into()
    }

    fn sign_in_view(&self, ctl: Color) -> Element<'_, Message> {
        let can = !self.signing_in && !self.email_input.trim().is_empty() && !self.password_input.is_empty();
        let mut col = column![
            text("Sign in to use DICE").size(13).color(INK),
            text_input("Email", &self.email_input)
                .on_input(Message::EmailChanged)
                .style(theme::input_style(ctl))
                .padding(8)
                .size(13),
            text_input("Password", &self.password_input)
                .secure(true)
                .on_input(Message::PasswordChanged)
                .on_submit(Message::SignIn)
                .style(theme::input_style(ctl))
                .padding(8)
                .size(13),
            button(text(if self.signing_in { "Signing in\u{2026}" } else { "Sign in" }).size(13))
                .on_press_maybe(can.then_some(Message::SignIn))
                .style(theme::primary_button(ctl))
                .padding([6, 14]),
        ]
        .spacing(8);
        if let Some(e) = &self.auth_error {
            col = col.push(text(e.clone()).size(12).color(theme::ERROR));
        }
        container(col).padding(10).width(Length::Fill).style(theme::card_style).into()
    }

    fn history_view(&self, ctl: Color) -> Element<'_, Message> {
        let mut col = column![].spacing(8);
        if let Some(r) = &self.viewing {
            col = col.push(
                row![
                    button(text("\u{2190} History").size(12))
                        .on_press(Message::CloseSession)
                        .style(theme::secondary_button)
                        .padding([3, 10]),
                    button(text("Back to live").size(12))
                        .on_press(Message::ToggleHistory)
                        .style(theme::primary_button(ctl))
                        .padding([3, 10]),
                    space::horizontal(),
                    theme::chip("", "read-only", theme::MUTED),
                ]
                .spacing(6)
                .align_y(iced::Alignment::Center),
            );
            return col.push(self.research_view(r, ctl, false)).into();
        }
        col = col.push(
            row![
                text("Saved sessions").size(13).color(INK),
                space::horizontal(),
                button(text(if self.history_loading { "Loading\u{2026}" } else { "Refresh" }).size(12))
                    .on_press_maybe((!self.history_loading).then_some(Message::RefreshHistory))
                    .style(theme::secondary_button)
                    .padding([3, 10]),
            ]
            .align_y(iced::Alignment::Center),
        );
        if let Some(e) = &self.history_error {
            col = col.push(text(e.clone()).size(12).color(theme::ERROR));
        }
        if self.session_loading {
            col = col.push(text("Loading session\u{2026}").size(12).color(SECONDARY));
        }
        if self.history_loaded && self.history.is_empty() {
            col = col.push(text("No saved sessions yet.").size(12).color(SECONDARY));
        }
        let items = column(self.history.iter().map(|s| {
            let date: String = s.created_at.chars().take(10).collect();
            let title = if s.query.is_empty() { "(untitled)".to_string() } else { s.query.clone() };
            let card = column![
                text(title).size(13).color(INK),
                row![
                    theme::chip(theme::research_glyph(s.state), s.state.label(), theme::research_color(s.state)),
                    text(date).size(11).color(SECONDARY),
                    space::horizontal(),
                    text(format!("{} src \u{00B7} {} hl \u{00B7} {} notes", s.source_count, s.highlight_count, s.note_count))
                        .size(11)
                        .color(SECONDARY),
                ]
                .spacing(8)
                .align_y(iced::Alignment::Center),
            ]
            .spacing(4);
            button(card)
                .on_press(Message::OpenSession(s.id.clone()))
                .width(Length::Fill)
                .style(theme::secondary_button)
                .padding(8)
                .into()
        }))
        .spacing(6);
        col.push(container(scrollable(items)).max_height(300)).into()
    }

    fn live_view(&self, ctl: Color) -> Element<'_, Message> {
        let r = &self.research;
        let ask_msg = self.can_ask().then_some(Message::Ask);
        let placeholder = if r.state.is_active() {
            "Ask about this or say next, skip, note..."
        } else {
            "Ask DICE to research\u{2026}"
        };
        let mut input = text_input(placeholder, &self.query)
            .id(QUERY_ID)
            .on_input(Message::QueryChanged)
            .style(theme::input_style(ctl))
            .padding(8);
        if self.connected() {
            input = input.on_submit(Message::Ask);
        }
        let (mic_label, mic_style): (&str, Box<dyn Fn(&Theme, button::Status) -> button::Style>) =
            if self.listening {
                ("Send", Box::new(theme::primary_button(theme::ACCENT_LISTENING)))
            } else if self.speaking {
                ("Reply", Box::new(theme::primary_button(theme::ACCENT_SPEAKING)))
            } else {
                ("Mic", Box::new(theme::secondary_button))
            };
        let mic = button(text(mic_label).size(13))
            .on_press_maybe(self.busy.is_none().then_some(Message::ToggleListen))
            .style(mic_style)
            .padding([8, 12]);
        let hands_free = iced::widget::checkbox(self.conversation_mode)
            .label("Hands-free")
            .on_toggle(|_| Message::ToggleConversation)
            .size(14)
            .text_size(11);
        let ask = row![
            input,
            mic,
            hands_free,
            button("Ask").on_press_maybe(ask_msg).style(theme::primary_button(ctl)).padding([8, 14])
        ]
        .spacing(8);

        let mut col = column![ask].spacing(8);

        // Voice status, transcript and errors.
        let chip = self.voice_chip();
        if chip != VoiceChip::Ready || self.muted {
            let mut chips = row![].spacing(6);
            if chip != VoiceChip::Ready {
                let (g, l, c) = theme::voice_style(chip);
                let label = if chip == VoiceChip::Transcribing { "Transcribing\u{2026}" } else { l };
                chips = chips.push(theme::chip(g, label, c));
            }
            if self.muted {
                chips = chips.push(theme::chip("\u{2715}", "Muted", MUTED));
            }
            col = col.push(chips);
        }
        if self.listening {
            col = col.push(text(voice_hint(r.state)).size(11).color(SECONDARY));
        }
        if let Some(t) = &self.transcript {
            col = col.push(text(format!("You said: \u{201C}{t}\u{201D}")).size(12).color(SECONDARY));
        }
        if let Some(t) = &self.dice_line {
            col = col.push(text(format!("DICE: {t}")).size(12).color(INK));
        }
        if let Some(e) = &self.voice_error {
            col = col.push(text(e.clone()).size(12).color(theme::ERROR));
        }

        if r.request_id.is_none() {
            col = col.push(
                text(format!("{} toggles listening \u{00B7} Esc closes the panel", hotkey::SHORTCUT_LABEL))
                    .size(11)
                    .color(SECONDARY),
            );
        }
        col.push(self.research_view(r, ctl, true)).into()
    }

    /// Research status, agents, active-source controls, sources and highlights.
    /// `interactive` is false for read-only history sessions.
    fn research_view<'a>(&'a self, r: &'a Research, ctl: Color, interactive: bool) -> Element<'a, Message> {
        let mut body = column![].spacing(8);
        if r.request_id.is_some() || !r.query.is_empty() {
            let total = r.sources.len();
            let done = r.processed();
            if !interactive {
                body = body.push(text(r.query.clone()).size(14).color(INK));
            }
            body = body.push(
                column![
                    row![
                        theme::chip(theme::research_glyph(r.state), r.state.label(), theme::research_color(r.state)),
                        text(r.step.clone()).size(12).color(SECONDARY),
                        space::horizontal(),
                        text(format!("{done}/{total}")).size(12).color(SECONDARY),
                    ]
                    .spacing(8)
                    .align_y(iced::Alignment::Center),
                    progress_bar(0.0..=(total.max(1) as f32), done as f32).girth(4).style(theme::progress_style(ctl)),
                ]
                .spacing(4),
            );
            let (vg, vl, vc) = theme::validation_style(r.validation);
            body = body.push(
                row![text("Validation").size(11).color(SECONDARY), theme::chip(vg, vl, vc)]
                    .spacing(6)
                    .align_y(iced::Alignment::Center),
            );
        }

        if interactive && r.request_id.is_some() {
            let rows = column(self.agents.iter().map(|a| {
                let c = theme::agent_color(&a.status);
                let detail = a.detail.clone().unwrap_or_default();
                row![
                    container(space::vertical()).width(7).height(7).style(theme::dot(c)),
                    text(a.label.clone()).size(11).color(INK).width(Length::Fixed(84.0)),
                    text(a.status.clone()).size(11).color(c).width(Length::Fixed(64.0)),
                    text(detail).size(11).color(SECONDARY),
                ]
                .spacing(6)
                .align_y(iced::Alignment::Center)
                .into()
            }))
            .spacing(2);
            body = body.push(text("Agents").size(11).color(SECONDARY)).push(rows);
        }

        if let (true, Some(src)) = (interactive, r.active_source()) {
            let can_review = self.connected() && r.state == ResearchState::Reviewing && r.active_source().is_some();
            let domain = src.domain.clone().unwrap_or_default();
            let mut note_input = text_input("Note\u{2026}", &self.note)
                .on_input(Message::NoteChanged)
                .style(theme::input_style(ctl))
                .size(13)
                .padding(6);
            if can_review {
                note_input = note_input.on_submit(Message::AddNote);
            }
            let card = column![
                text(src.title.clone()).size(14).color(INK),
                text(domain).size(11).color(SECONDARY),
                row![
                    button(text("Save highlight").size(12))
                        .on_press_maybe(can_review.then_some(Message::SaveHighlight))
                        .style(theme::primary_button(ctl))
                        .padding([4, 8]),
                    button(text("Open").size(12))
                        .on_press_maybe((!src.url.is_empty()).then(|| Message::OpenUrl(src.url.clone())))
                        .style(theme::secondary_button)
                        .padding([4, 8]),
                    button(text("Next").size(12))
                        .on_press_maybe(can_review.then_some(Message::NextSource))
                        .style(theme::secondary_button)
                        .padding([4, 8]),
                    button(text("Skip").size(12))
                        .on_press_maybe(can_review.then_some(Message::SkipSource))
                        .style(theme::secondary_button)
                        .padding([4, 8]),
                ]
                .spacing(6),
                row![
                    note_input,
                    button(text("Add note").size(12))
                        .on_press_maybe(can_review.then_some(Message::AddNote))
                        .style(theme::secondary_button)
                        .padding([6, 8]),
                ]
                .spacing(6),
            ]
            .spacing(6);
            body = body.push(container(card).padding(10).width(Length::Fill).style(theme::card_style));
        }

        if !r.sources.is_empty() {
            let list = column(r.sources.iter().map(|s| {
                let (g, l, c) = theme::source_style(s.status);
                row![
                    text(g).size(12).color(c),
                    text(s.title.clone()).size(12).color(INK).width(Length::Fill),
                    text(l).size(10).color(c),
                    button(text("Open").size(10))
                        .on_press_maybe((!s.url.is_empty()).then(|| Message::OpenUrl(s.url.clone())))
                        .style(theme::secondary_button)
                        .padding([2, 6]),
                ]
                .spacing(6)
                .align_y(iced::Alignment::Center)
                .into()
            }))
            .spacing(3)
            .padding(iced::Padding { top: 0.0, right: 10.0, bottom: 0.0, left: 0.0 });
            body = body.push(text("Sources").size(11).color(SECONDARY));
            body = body.push(container(scrollable(list)).max_height(if interactive { 180 } else { 240 }));
        }
        if !r.highlights.is_empty() || (interactive && r.state.is_active()) {
            let can_paste = interactive && self.connected() && r.state.is_active();
            let header = row![
                text(format!("Highlights ({})", r.highlights.len())).size(11).color(SECONDARY),
                space::horizontal(),
                button(text("Paste clip").size(10))
                    .on_press_maybe(can_paste.then_some(Message::PasteHighlight))
                    .style(theme::secondary_button)
                    .padding([2, 6]),
                button(text("Copy all").size(10))
                    .on_press_maybe((!r.highlights.is_empty()).then_some(Message::CopyHighlights))
                    .style(theme::secondary_button)
                    .padding([2, 6]),
            ]
            .spacing(6)
            .align_y(iced::Alignment::Center);
            body = body.push(header);
            if !r.highlights.is_empty() {
                let list = column(r.highlights.iter().enumerate().map(|(idx, h)| {
                    let mut card_col = column![text(format!("\u{201C}{}\u{201D}", h.passage)).size(12).color(INK)].spacing(2);
                    if !h.source_title.trim().is_empty() {
                        card_col = card_col.push(text(h.source_title.clone()).size(10).color(SECONDARY));
                    }
                    let card_row = row![
                        card_col.width(Length::Fill),
                        button(text("Copy").size(10))
                            .on_press(Message::CopyHighlight(idx))
                            .style(theme::secondary_button)
                            .padding([2, 6]),
                    ]
                    .spacing(6)
                    .align_y(iced::Alignment::Center);
                    container(card_row).padding(6).width(Length::Fill).style(theme::card_style).into()
                }))
                .spacing(4)
                .padding(iced::Padding { top: 0.0, right: 10.0, bottom: 0.0, left: 0.0 });
                body = body.push(container(scrollable(list)).max_height(if interactive { 140 } else { 200 }));
            }
        }
        if !r.notes.is_empty() {
            let list = column(r.notes.iter().enumerate().map(|(idx, n)| {
                let note_row = row![
                    text(n.text.clone()).size(12).color(INK).width(Length::Fill),
                    button(text("Copy").size(10))
                        .on_press(Message::CopyNote(idx))
                        .style(theme::secondary_button)
                        .padding([2, 6]),
                ]
                .spacing(6)
                .align_y(iced::Alignment::Center);
                container(note_row).padding(6).width(Length::Fill).style(theme::card_style).into()
            }))
            .spacing(4)
            .padding(iced::Padding { top: 0.0, right: 10.0, bottom: 0.0, left: 0.0 });
            body = body.push(text(format!("Notes ({})", r.notes.len())).size(11).color(SECONDARY));
            body = body.push(container(scrollable(list)).max_height(if interactive { 110 } else { 160 }));
        }
        body.into()
    }
}

/// Markdown export: query, highlights, notes and citations.
pub fn markdown(r: &Research) -> String {
    let mut out = format!("# {}\n", r.query);
    if !r.highlights.is_empty() {
        out.push_str("\n## Highlights\n");
        for h in &r.highlights {
            out.push_str(&format!("- \"{}\" ({})\n", h.passage, h.source_title));
        }
    }
    if !r.notes.is_empty() {
        out.push_str("\n## Notes\n");
        for n in &r.notes {
            out.push_str(&format!("- {}\n", n.text));
        }
    }
    if !r.citations.is_empty() {
        out.push_str("\n## Citations\n");
        for c in &r.citations {
            out.push_str(&format!("- [{}]({})\n", c.title, c.url));
        }
    }
    out
}

pub fn run() -> iced::Result {
    iced::daemon(boot, App::update, App::view)
        .title(|_: &App, _| String::from("DICE"))
        .subscription(App::subscription)
        .theme(|_: &App, _| Theme::Light)
        .style(|_: &App, _| iced::theme::Style { background_color: Color::TRANSPARENT, text_color: INK })
        .antialiasing(true)
        .run()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn job_active_line_offers_stop() {
        assert!(JOB_ACTIVE_LINE.contains("Say stop"));
    }

    #[test]
    fn observability_url_tracks_ws_base() {
        assert_eq!(
            observability_url_from("ws://127.0.0.1:8000/ws/research"),
            "http://127.0.0.1:8000/observability"
        );
        assert_eq!(
            observability_url_from("wss://dice.example.com/ws/research?token=abc"),
            "https://dice.example.com/observability"
        );
    }

    #[test]
    fn voice_commands_map_to_ws_commands() {
        assert_eq!(command_for(&VoiceCommand::Research("rust".into())), Some(Command::Submit { query: "rust".into() }));
        assert_eq!(command_for(&VoiceCommand::Query("why".into())), Some(Command::Submit { query: "why".into() }));
        assert_eq!(command_for(&VoiceCommand::SaveHighlight), Some(Command::SaveHighlight));
        assert_eq!(command_for(&VoiceCommand::NextSource), Some(Command::NextSource));
        assert_eq!(command_for(&VoiceCommand::SkipSource), Some(Command::SkipSource));
        assert_eq!(command_for(&VoiceCommand::Note("hi".into())), Some(Command::AddNote { text: "hi".into() }));
        assert_eq!(command_for(&VoiceCommand::StopResearch), Some(Command::Stop));
        for local in [VoiceCommand::Stop, VoiceCommand::StopSpeaking, VoiceCommand::Explain("x".into()), VoiceCommand::Empty] {
            assert_eq!(command_for(&local), None);
        }
    }

    #[test]
    fn new_intents_are_local_only() {
        for c in [
            VoiceCommand::OpenSource,
            VoiceCommand::PreviousSource,
            VoiceCommand::Status,
            VoiceCommand::ReadHighlights,
            VoiceCommand::Repeat,
            VoiceCommand::Help,
            VoiceCommand::Cancel,
            VoiceCommand::Mute,
            VoiceCommand::Unmute,
            VoiceCommand::StillSearching,
        ] {
            assert_eq!(command_for(&c), None, "{c:?}");
        }
    }

    fn src(id: &str, title: &str) -> SourceItem {
        SourceItem { id: id.into(), title: title.into(), ..Default::default() }
    }

    #[test]
    fn guidance_speech_lines() {
        let two = [src("a", "Solid state batteries."), src("b", "B")];
        assert_eq!(
            queue_ready_speech(&two),
            "Found 2 sources. First up: Solid state batteries. Say next, skip, save, or ask me about it."
        );
        assert!(queue_ready_speech(&two[..1]).starts_with("Found 1 source. "));
        assert_eq!(queue_ready_speech(&[]), "I couldn't find any sources.");
        assert_eq!(active_speech(2, 5, "Title."), "2 of 5: Title.");
        assert_eq!(
            status_speech(ResearchState::Reviewing, 2, 5, 1),
            "Reviewing. 2 of 5 processed, 1 highlight saved."
        );
        assert_eq!(status_speech(ResearchState::Discovering, 0, 0, 0), "Still searching for sources.");
        assert!(status_speech(ResearchState::Idle, 0, 0, 0).starts_with("Nothing is running"));
        assert!(help_speech().contains("next") && help_speech().contains("be quiet"));
        assert_eq!(highlights_speech(&[]), "You haven't saved any highlights yet.");
        let hl = HighlightItem { passage: "a fact".into(), ..Default::default() };
        assert_eq!(highlights_speech(&[hl]), "You have 1 highlight. 1: a fact.");
    }

    #[test]
    fn hint_follows_state() {
        assert!(voice_hint(ResearchState::Idle).starts_with("Ask anything"));
        assert_eq!(
            voice_hint(ResearchState::Reviewing),
            "next \u{00B7} skip \u{00B7} save \u{00B7} note \u{2026} \u{00B7} explain"
        );
    }

    #[test]
    fn orb_error_needs_long_offline_and_backend_not_running() {
        let ready = ServiceStatus::Ready { managed: true };
        let restarting = ServiceStatus::Restarting { attempt: 1 };
        let long = Some(Duration::from_secs(6));
        let short = Some(Duration::from_secs(2));
        assert!(!orb_failed(false, &ready, short));
        assert!(!orb_failed(false, &ready, long), "backend running: reconnect backoff is not an error");
        assert!(!orb_failed(false, &restarting, short));
        assert!(orb_failed(false, &restarting, long));
        assert!(!orb_failed(false, &ServiceStatus::Starting, long));
        assert!(orb_failed(false, &ServiceStatus::Unavailable("x".into()), None));
        assert!(!orb_failed(true, &ServiceStatus::Unavailable("x".into()), long));
    }

    #[test]
    fn ram_footer_formats_all_parts_and_omits_missing() {
        let mut s = RamSnapshot { app_mb: 83.2, backend_mb: Some(140.0), sidecar_mb: Some(210.4), total_mb: 433.6, peak_mb: 95.0, baseline_mb: 80.0 };
        assert_eq!(ram_line(&s), "RAM 83 MB \u{00B7} backend 140 MB \u{00B7} sidecar 210 MB \u{00B7} peak 95 MB");
        s.sidecar_mb = None;
        assert_eq!(ram_line(&s), "RAM 83 MB \u{00B7} backend 140 MB \u{00B7} peak 95 MB");
    }

    #[test]
    fn ws_url_gets_token_only_when_present() {
        assert_eq!(ws_url_with_token("ws://h/ws", None), "ws://h/ws");
        assert_eq!(ws_url_with_token("ws://h/ws", Some("")), "ws://h/ws");
        assert_eq!(ws_url_with_token("ws://h/ws", Some("a.b-c")), "ws://h/ws?token=a.b-c");
        assert_eq!(ws_url_with_token("ws://h/ws?x=1", Some("a b")), "ws://h/ws?x=1&token=a%20b");
        assert_eq!(http_base_from("ws://127.0.0.1:8000/ws/research"), "http://127.0.0.1:8000");
        assert_eq!(http_base_from("wss://h.example/ws"), "https://h.example");
    }

    #[test]
    fn speech_and_agents() {
        assert_eq!(completion_speech(3, ValidationStatus::Pending), "Research complete. 3 highlights saved.");
        assert!(completion_speech(1, ValidationStatus::Passed).ends_with("Validation passed."));
        assert_ne!(validation_speech(ValidationStatus::Passed), validation_speech(ValidationStatus::Failed));
        let mut rows = default_agents();
        apply_agent(&mut rows, "synthesis", "Synthesis", "running", Some("x".into()));
        apply_agent(&mut rows, "bogus", "", "running", None);
        assert_eq!(rows[1].status, "running");
        assert_eq!(rows[1].detail.as_deref(), Some("x"));
        assert_eq!(rows[0].status, "idle");
    }

    #[test]
    fn resolves_sources_and_formats_notes_validation() {
        let sources = vec![
            SourceItem { id: "s1".into(), title: "Forbes Guide".into(), url: "https://forbes.com/a".into(), domain: Some("forbes.com".into()), ..Default::default() },
            SourceItem { id: "s2".into(), title: "The Verge Review".into(), url: "https://theverge.com/b".into(), domain: Some("theverge.com".into()), ..Default::default() },
            SourceItem { id: "s3".into(), title: "Ars Technica".into(), url: "https://arstechnica.com/c".into(), domain: Some("arstechnica.com".into()), ..Default::default() },
        ];
        assert_eq!(resolve_source_in(&sources, "first").map(|s| s.id.as_str()), Some("s1"));
        assert_eq!(resolve_source_in(&sources, "2nd").map(|s| s.id.as_str()), Some("s2"));
        assert_eq!(resolve_source_in(&sources, "3").map(|s| s.id.as_str()), Some("s3"));
        assert_eq!(resolve_source_in(&sources, "last").map(|s| s.id.as_str()), Some("s3"));
        assert_eq!(resolve_source_in(&sources, "verge").map(|s| s.id.as_str()), Some("s2"));
        assert_eq!(resolve_source_in(&sources, "arstechnica.com").map(|s| s.id.as_str()), Some("s3"));
        assert_eq!(resolve_source_in(&sources, "99").map(|s| s.id.as_str()), None);

        assert_eq!(notes_speech(&[]), "No notes saved yet.");
        let notes = vec![crate::protocol::NoteItem { id: "n1".into(), text: "Check pricing".into(), ..Default::default() }];
        assert_eq!(notes_speech(&notes), "1 note(s): 1. Check pricing");

        assert_eq!(validation_summary_speech(ValidationStatus::Passed, "All claims verified."), "Validation status: Passed. All claims verified.");
        assert_eq!(validation_summary_speech(ValidationStatus::Pending, ""), "Validation status: Pending.");
    }

    fn test_app() -> App {
        let now = Instant::now();
        App {
            orb_id: window::Id::unique(),
            orb_pos: Point::ORIGIN,
            area: FALLBACK_AREA,
            panel: None,
            panel_height: PANEL_INITIAL_H,
            panel_focused: false,
            user_dragging: false,
            panel_closed_at: None,
            hovered: false,
            pressed: false,
            press_origin: None,
            cursor: Point::ORIGIN,
            visual: OrbVisual::Idle,
            visual_since: now,
            t: 0.0,
            last_save: now,
            save_pending: false,
            _hotkey: None,
            hotkey_error: None,
            backend: Supervisor::default(),
            sidecar_sup: Supervisor::default(),
            backend_status: ServiceStatus::Starting,
            sidecar_status: ServiceStatus::Starting,
            observability_opened: false,
            sidecar: SidecarClient { base_url: format!("http://127.0.0.1:{}", services::sidecar_port()), token: String::new() },
            ws_tx: None,
            ws_state: WsState::Offline("offline".into()),
            offline_since: None,
            research: Research::default(),
            pre_submit: None,
            busy_notice: false,
            query: String::new(),
            note: String::new(),
            agents: default_agents(),
            recorder: None,
            speaker: Speaker::default(),
            listening: false,
            speaking: false,
            busy: None,
            level: 0.0,
            bands: [0.0; 3],
            transcript: None,
            dice_line: None,
            voice_error: None,
            voice_started: false,
            voice_gen: 0,
            speaking_gen: 0,
            conversation_mode: false,
            reopen_after_speech: false,
            auto_turn: false,
            muted: false,
            last_spoken: None,
            pending_ack: None,
            suppress_next_active: false,
            auth_required: None,
            token: None,
            email: None,
            email_input: String::new(),
            password_input: String::new(),
            signing_in: false,
            auth_error: None,
            view: PanelView::Live,
            history: Vec::new(),
            history_loaded: false,
            history_loading: false,
            history_error: None,
            viewing: None,
            session_loading: false,
            requested_session_id: None,
            ram: Arc::new(Mutex::new(RamMonitor::new())),
            ram_snapshot: None,
            ram_busy: false,
            export_msg: None,
            quitting: false,
        }
    }

    #[test]
    fn stop_offline_sets_error_without_stopping_banner() {
        let mut app = test_app();
        app.research.request_id = Some("req-1".into());
        app.research.state = ResearchState::Discovering;
        app.research.step = "Searching".into();
        app.speaking = true;
        app.reopen_after_speech = true;

        let _ = app.update(Message::Stop);

        assert!(!app.speaking);
        assert!(!app.reopen_after_speech);
        assert_eq!(app.voice_error.as_deref(), Some("Backend offline."));
        assert_eq!(app.research.step, "Searching");
        assert_eq!(app.dice_line, None);
    }

    #[test]
    fn start_research_preserves_pre_submit_and_restores_on_failure() {
        let mut app = test_app();
        app.research.request_id = Some("req-prev".into());
        app.research.query = "old topic".into();
        app.research.state = ResearchState::Reviewing;

        // Offline failure should restore the previous active research instead of Research::default().
        app.start_research("new topic", false);
        assert_eq!(app.research.request_id.as_deref(), Some("req-prev"));
        assert_eq!(app.research.query, "old topic");
        assert_eq!(app.research.state, ResearchState::Reviewing);
        assert_eq!(app.voice_error.as_deref(), Some("Backend offline."));

        // Connected success should store the real previous session in pre_submit.
        let (tx, _rx) = mpsc::unbounded();
        app.ws_tx = Some(tx);
        app.ws_state = WsState::Connected;
        app.start_research("new topic", false);
        assert_eq!(app.pre_submit.as_ref().and_then(|r| r.request_id.as_deref()), Some("req-prev"));
        assert_eq!(app.pre_submit.as_ref().map(|r| r.query.as_str()), Some("old topic"));
        assert_eq!(app.research.query, "new topic");
        assert_eq!(app.research.state, ResearchState::Discovering);
    }

    #[test]
    fn voice_gen_drops_stale_transcribed_and_explained_replies() {
        let mut app = test_app();
        app.voice_gen = 2;
        app.busy = Some(Busy::Thinking);

        let _ = app.update(Message::Transcribed(1, Err("stale stt".into())));
        assert_eq!(app.voice_error, None);
        assert_eq!(app.busy, Some(Busy::Thinking));

        let _ = app.update(Message::Explained(1, Err("stale explain".into())));
        assert_eq!(app.voice_error, None);
        assert_eq!(app.busy, Some(Busy::Thinking));
    }

    #[test]
    fn speaking_finished_ignores_stale_generation() {
        let mut app = test_app();
        let _ = app.update(Message::Voice(VoiceEvent::SpeakingStarted(5)));
        assert!(app.speaking);
        assert_eq!(app.speaking_gen, 5);

        let _ = app.update(Message::Voice(VoiceEvent::SpeakingFinished(4)));
        assert!(app.speaking);

        let _ = app.update(Message::Voice(VoiceEvent::SpeakingFinished(5)));
        assert!(!app.speaking);
    }

    #[test]
    fn voice_error_clears_on_cancel_and_ws_connected() {
        let mut app = test_app();
        app.voice_error = Some("stale error".into());
        app.cancel_voice();
        assert_eq!(app.voice_error, None);

        app.voice_error = Some("stale error".into());
        let (tx, _rx) = mpsc::unbounded();
        let _ = app.update(Message::Ws(WsEvent::Connected(tx)));
        assert_eq!(app.voice_error, None);
    }
}
