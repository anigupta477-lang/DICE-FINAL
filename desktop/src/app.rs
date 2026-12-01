//! iced daemon: orb overlay window plus a research panel window.

use crate::browser::SidecarClient;
use crate::hotkey::{self, Hotkey};
use crate::auth;
use crate::orb::{OrbCanvas, OrbVisual};
use crate::platform::{self, WorkArea, ORB_SIZE, PANEL_WIDTH};
use crate::protocol::{
    self, BackendEvent, BrowserRequest, Command, Research, ResearchState, ValidationStatus,
};
use crate::ram::{RamMonitor, RamSnapshot};
use crate::services;
use crate::sessions::{self, SessionSummary};
use crate::supervisor::{ServiceStatus, Supervisor};
use crate::theme::{self, Connection, VoiceChip, INK, MUTED, SECONDARY};
use crate::voice::{self, ExplainContext, ExplainReply, Recorder, Speaker, VoiceCommand, VoiceEvent};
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
const PANEL_MAX_H: f32 = 640.0;
const PANEL_INITIAL_H: f32 = 420.0;
const DRAG_THRESHOLD: f32 = 4.0;
const REOPEN_GUARD: Duration = Duration::from_millis(300);
const SAVE_INTERVAL: Duration = Duration::from_millis(500);
const RAM_INTERVAL: Duration = Duration::from_secs(5);
const QUERY_ID: &str = "dice-query";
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
    voice_reply: Option<String>,
    voice_error: Option<String>,
    /// The running job was started by voice, so completion is spoken.
    voice_started: bool,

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
    Voice(VoiceEvent),
    Transcribed(Result<String, String>),
    Explained(Result<ExplainReply, String>),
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
    SessionLoaded(Result<Research, String>),
    CloseSession,
    // ram + export
    RamTick,
    RamSampled(RamSnapshot),
    Export,
    // services
    Service(Service, ServiceStatus),
    Ws(WsEvent),
    BrowserDone(BrowserRequest, Result<serde_json::Value, (String, String)>),
    // panel
    QueryChanged(String),
    NoteChanged(String),
    Ask,
    SaveHighlight,
    NextSource,
    SkipSource,
    AddNote,
    Stop,
    Copy,
    ClosePanel,
    Quit,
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
        VoiceCommand::Stop | VoiceCommand::StopSpeaking | VoiceCommand::Explain(_) | VoiceCommand::Empty => None,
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

fn agent_id_of(raw: &str) -> Option<String> {
    let v: serde_json::Value = serde_json::from_str(raw).ok()?;
    v.get("payload")?.get("agentId")?.as_str().map(str::to_owned)
}

fn short_id(r: &Research) -> String {
    let id = r.request_id.clone().unwrap_or_default();
    let short: String = id.chars().filter(|c| c.is_ascii_alphanumeric()).take(8).collect();
    if short.is_empty() { "session".into() } else { short }
}

/// Writes the markdown export to `~/Downloads/dice-research-<short-id>.md`.
fn export_markdown(r: &Research) -> Result<PathBuf, String> {
    let home = std::env::var_os("HOME").or_else(|| std::env::var_os("USERPROFILE")).ok_or("no home directory")?;
    let dir = PathBuf::from(home).join("Downloads");
    std::fs::create_dir_all(&dir).map_err(|e| format!("Export failed: {e}"))?;
    let path = dir.join(format!("dice-research-{}.md", short_id(r)));
    std::fs::write(&path, markdown(r)).map_err(|e| format!("Export failed: {e}"))?;
    Ok(path)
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

    let token = std::env::var("DICE_SIDECAR_TOKEN")
        .ok()
        .filter(|t| !t.is_empty())
        .unwrap_or_else(services::generate_token);
    let sidecar_sup = Supervisor::default();
    let sidecar_up = services::probe_health(services::sidecar_addr(), "dice-browser-sidecar");
    let sidecar_status = start_service(
        &sidecar_sup,
        if sidecar_up { None } else { services::sidecar_spec(&token) },
        Service::Sidecar,
        &tx,
        sidecar_up,
        "browser sidecar not found",
    );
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
        busy: None,
        level: 0.0,
        bands: [0.0; 3],
        transcript: None,
        voice_reply: None,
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
        let failed = !matches!(self.ws_state, WsState::Connected)
            && matches!(self.backend_status, ServiceStatus::Unavailable(_));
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
        self.connected() && !self.research.state.is_active() && !self.query.trim().is_empty()
    }

    fn token(&self) -> Option<String> {
        self.token.clone()
    }

    fn needs_sign_in(&self) -> bool {
        self.auth_required == Some(true) && self.token.is_none()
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

    /// Starts a research job. Returns a readable reason when it cannot start.
    fn submit(&mut self, query: &str, by_voice: bool) -> Result<(), String> {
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
        self.research.begin(protocol::new_id(), query.clone());
        self.agents = default_agents();
        self.voice_started = by_voice;
        self.view = PanelView::Live;
        self.viewing = None;
        self.export_msg = None;
        self.send(&Command::Submit { query });
        self.recompute_visual();
        Ok(())
    }

    fn speak(&self, text: &str) {
        self.speaker.speak(&http_base(), self.token().as_deref(), text);
    }

    fn toggle_listen(&mut self) -> Task<Message> {
        if self.speaking || self.speaker.is_speaking() {
            self.speaker.stop();
            return Task::none();
        }
        if self.listening {
            return self.stop_listening();
        }
        if self.busy.is_some() {
            return Task::none();
        }
        self.voice_error = None;
        self.transcript = None;
        self.voice_reply = None;
        match Recorder::start() {
            Ok(r) => {
                self.recorder = Some(r);
                self.listening = true;
                self.level = 0.0;
                self.bands = [0.0; 3];
                self.recompute_visual();
            }
            Err(e) => self.voice_error = Some(e),
        }
        self.open_panel()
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
            self.voice_error = Some("No speech captured.".into());
            self.recompute_visual();
            return Task::none();
        }
        self.busy = Some(Busy::Transcribing);
        self.recompute_visual();
        let (base, token) = (http_base(), self.token());
        Task::perform(
            blocking(move || voice::transcribe(&base, token.as_deref(), voice::encode_wav(&samples, rate))),
            Message::Transcribed,
        )
    }

    fn on_transcript(&mut self, text: String) -> Task<Message> {
        self.busy = None;
        self.recompute_visual();
        if text.trim().is_empty() {
            self.voice_error = Some("Didn't catch that.".into());
            return Task::none();
        }
        self.transcript = Some(text.clone());
        let cmd = voice::parse_command(&text);
        match &cmd {
            VoiceCommand::Research(q) | VoiceCommand::Query(q) => {
                self.query = q.clone();
                if let Err(e) = self.submit(q, true) {
                    self.voice_error = Some(e);
                }
            }
            VoiceCommand::StopSpeaking | VoiceCommand::Stop => self.speaker.stop(),
            VoiceCommand::Explain(prompt) => {
                self.busy = Some(Busy::Thinking);
                self.recompute_visual();
                let r = &self.research;
                let ctx = ExplainContext {
                    request_id: r.request_id.clone(),
                    active_source_title: r.active_source().map(|s| s.title.clone()),
                    active_source_url: r.active_source().map(|s| s.url.clone()),
                    latest_highlight: r.highlights.last().map(|h| h.passage.clone()),
                };
                let (base, token, prompt) = (http_base(), self.token(), prompt.clone());
                return Task::perform(
                    blocking(move || voice::explain(&base, token.as_deref(), &prompt, &ctx)),
                    Message::Explained,
                );
            }
            VoiceCommand::Empty => self.voice_error = Some("Didn't catch that.".into()),
            other => {
                if let Some(c) = command_for(other) {
                    if self.research.request_id.is_none() || !self.connected() {
                        self.voice_error = Some("No active research for that command.".into());
                    } else {
                        self.send(&c);
                    }
                }
            }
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

    fn send(&self, cmd: &Command) {
        let (Some(tx), Some(id)) = (&self.ws_tx, &self.research.request_id) else { return };
        let active = self.research.active_source_id.as_deref();
        let _ = tx.unbounded_send(protocol::encode_command(cmd, id, active));
    }

    fn shutdown(&self) {
        self.backend.shutdown();
        self.sidecar_sup.shutdown();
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
            Message::Transcribed(r) => match r {
                Ok(text) => return self.on_transcript(text),
                Err(e) => {
                    self.busy = None;
                    self.voice_error = Some(e);
                    self.recompute_visual();
                }
            },
            Message::Explained(r) => {
                self.busy = None;
                match r {
                    Ok(reply) => {
                        if reply.available && !reply.text.trim().is_empty() {
                            self.speak(&reply.text);
                        }
                        self.voice_reply = Some(reply.text);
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
                    }
                    Err(e) => self.auth_error = Some(e),
                }
            }
            Message::SignOut => {
                auth::clear();
                self.token = auth::bearer();
                self.email = None;
                self.history.clear();
                self.history_loaded = false;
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
                let (base, token) = (http_base(), self.token());
                return Task::perform(
                    blocking(move || sessions::get_session(&base, token.as_deref(), &id).map(|d| d.to_research())),
                    Message::SessionLoaded,
                );
            }
            Message::SessionLoaded(r) => {
                self.session_loading = false;
                match r {
                    Ok(research) => self.viewing = Some(research),
                    Err(e) => self.history_error = Some(e),
                }
            }
            Message::CloseSession => {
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
            Message::Service(which, status) => {
                match which {
                    Service::Backend => self.backend_status = status,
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
                    let _ = self.submit(&query, false);
                }
            }
            Message::SaveHighlight => self.send(&Command::SaveHighlight),
            Message::NextSource => self.send(&Command::NextSource),
            Message::SkipSource => self.send(&Command::SkipSource),
            Message::AddNote => {
                let text = self.note.trim().to_string();
                if !text.is_empty() {
                    self.send(&Command::AddNote { text });
                    self.note.clear();
                }
            }
            Message::Stop => self.send(&Command::Stop),
            Message::Copy => return iced::clipboard::write(markdown(self.displayed())),
            Message::ClosePanel => return self.close_panel(),
            Message::Quit => {
                self.shutdown();
                return iced::exit();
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
                    self.shutdown();
                    return iced::exit();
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
                if self.listening {
                    self.recorder = None;
                    self.listening = false;
                }
                self.voice_error = Some(e);
            }
            VoiceEvent::SpeakingStarted => self.speaking = true,
            VoiceEvent::SpeakingFinished => {
                self.speaking = false;
                if !self.listening {
                    self.level = 0.0;
                    self.bands = [0.0; 3];
                }
            }
        }
        self.recompute_visual();
        Task::none()
    }

    fn on_ws(&mut self, event: WsEvent) -> Task<Message> {
        match event {
            WsEvent::Connected(tx) => {
                self.ws_tx = Some(tx);
                self.ws_state = WsState::Connected;
            }
            WsEvent::Disconnected(mut reason) => {
                if let Some(t) = self.token.as_deref().filter(|t| !t.is_empty()) {
                    reason = reason.replace(t, "***");
                }
                self.ws_tx = None;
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
                    let (prev_state, prev_validation) = (self.research.state, self.research.validation);
                    if let BackendEvent::AgentStatus { request_id, label, status, detail } = &other {
                        if self.research.request_id.as_deref() == Some(request_id.as_str()) {
                            if let Some(id) = agent_id_of(&raw) {
                                apply_agent(&mut self.agents, &id, label, status, detail.clone());
                            }
                        }
                    }
                    self.research.apply(other);
                    if self.voice_started {
                        let r = &self.research;
                        if prev_state != ResearchState::Completed && r.state == ResearchState::Completed {
                            let msg = completion_speech(r.highlights.len(), r.validation);
                            self.speak(&msg);
                        } else if r.state == ResearchState::Completed && prev_validation != r.validation {
                            if let Some(msg) = validation_speech(r.validation) {
                                self.speak(&msg);
                            }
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
                .padding([4, 10]),
            button(text("Copy").size(12))
                .on_press_maybe(has_content.then_some(Message::Copy))
                .style(theme::secondary_button)
                .padding([4, 10]),
            button(text("Export").size(12))
                .on_press_maybe(has_content.then_some(Message::Export))
                .style(theme::secondary_button)
                .padding([4, 10]),
            space::horizontal(),
            button(text("Quit DICE").size(12)).on_press(Message::Quit).style(theme::danger_button).padding([4, 10]),
        ]
        .spacing(6);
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
        let mut input = text_input("Ask DICE to research\u{2026}", &self.query)
            .id(QUERY_ID)
            .on_input(Message::QueryChanged)
            .style(theme::input_style(ctl))
            .padding(8);
        if self.connected() && !r.state.is_active() {
            input = input.on_submit(Message::Ask);
        }
        let (mic_label, mic_style): (&str, Box<dyn Fn(&Theme, button::Status) -> button::Style>) =
            if self.listening {
                ("Stop", Box::new(theme::primary_button(theme::ACCENT_LISTENING)))
            } else if self.speaking {
                ("Mute", Box::new(theme::primary_button(theme::ACCENT_SPEAKING)))
            } else {
                ("Mic", Box::new(theme::secondary_button))
            };
        let mic = button(text(mic_label).size(13))
            .on_press_maybe(self.busy.is_none().then_some(Message::ToggleListen))
            .style(mic_style)
            .padding([8, 12]);
        let ask = row![
            input,
            mic,
            button("Ask").on_press_maybe(ask_msg).style(theme::primary_button(ctl)).padding([8, 14])
        ]
        .spacing(8);

        let mut col = column![ask].spacing(8);

        // Voice status, transcript and errors.
        let chip = self.voice_chip();
        if chip != VoiceChip::Ready {
            let (g, l, c) = theme::voice_style(chip);
            let label = if chip == VoiceChip::Transcribing { "Transcribing\u{2026}" } else { l };
            col = col.push(theme::chip(g, label, c));
        }
        if let Some(t) = &self.transcript {
            col = col.push(text(format!("\u{201C}{t}\u{201D}")).size(12).color(SECONDARY));
        }
        if let Some(t) = &self.voice_reply {
            col = col.push(text(t.clone()).size(12).color(INK));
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
            let domain = src.domain.clone().unwrap_or_default();
            let card = column![
                text(src.title.clone()).size(14).color(INK),
                text(domain).size(11).color(SECONDARY),
                row![
                    button(text("Save highlight").size(12))
                        .on_press(Message::SaveHighlight)
                        .style(theme::primary_button(ctl))
                        .padding([4, 8]),
                    button(text("Next").size(12)).on_press(Message::NextSource).style(theme::secondary_button).padding([4, 8]),
                    button(text("Skip").size(12)).on_press(Message::SkipSource).style(theme::secondary_button).padding([4, 8]),
                ]
                .spacing(6),
                row![
                    text_input("Note\u{2026}", &self.note)
                        .on_input(Message::NoteChanged)
                        .on_submit(Message::AddNote)
                        .style(theme::input_style(ctl))
                        .size(13)
                        .padding(6),
                    button(text("Add note").size(12)).on_press(Message::AddNote).style(theme::secondary_button).padding([6, 8]),
                ]
                .spacing(6),
            ]
            .spacing(6);
            body = body.push(container(card).padding(10).width(Length::Fill).style(theme::card_style));
        }

        if !r.sources.is_empty() {
            let list = column(r.sources.iter().map(|s| {
                let (g, l, c) = theme::source_style(s.status);
                row![text(g).size(12).color(c), text(s.title.clone()).size(12).color(INK), space::horizontal(), text(l).size(10).color(c)]
                    .spacing(6)
                    .into()
            }))
            .spacing(3);
            body = body.push(text("Sources").size(11).color(SECONDARY));
            body = body.push(container(scrollable(list)).max_height(if interactive { 100 } else { 160 }));
        }
        if !r.highlights.is_empty() {
            let list =
                column(r.highlights.iter().map(|h| text(format!("\u{201C}{}\u{201D}", h.passage)).size(12).color(INK).into()))
                    .spacing(4);
            body = body.push(text("Highlights").size(11).color(SECONDARY));
            body = body.push(container(scrollable(list)).max_height(if interactive { 90 } else { 140 }));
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
}
