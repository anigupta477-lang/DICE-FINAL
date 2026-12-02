//! Wire protocol for `ws://127.0.0.1:8000/ws/research` and the pure research
//! reducer. Mirrors the contract the backend already speaks.

use serde::{Deserialize, Serialize};
use serde_json::Value;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ResearchState {
    #[default]
    Idle,
    Discovering,
    AwaitingReview,
    Reviewing,
    Completed,
    Failed,
    Cancelled,
}

impl ResearchState {
    pub fn is_active(self) -> bool {
        matches!(self, Self::Discovering | Self::AwaitingReview | Self::Reviewing)
    }
    pub fn is_terminal(self) -> bool {
        matches!(self, Self::Completed | Self::Failed | Self::Cancelled)
    }
    pub fn label(self) -> &'static str {
        match self {
            Self::Idle => "Idle",
            Self::Discovering => "Discovering",
            Self::AwaitingReview => "Ready to review",
            Self::Reviewing => "Reviewing",
            Self::Completed => "Completed",
            Self::Failed => "Failed",
            Self::Cancelled => "Cancelled",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SourceStatus {
    #[default]
    Queued,
    Reviewing,
    Reviewed,
    Skipped,
    Failed,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ValidationStatus {
    #[default]
    Pending,
    Running,
    Passed,
    Flagged,
    Failed,
}

#[derive(Debug, Clone, PartialEq, Default, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SourceItem {
    pub id: String,
    pub url: String,
    pub title: String,
    #[serde(default)]
    pub domain: Option<String>,
    #[serde(default)]
    pub order: u32,
    #[serde(default)]
    pub status: SourceStatus,
    #[serde(default)]
    pub error: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Default, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct HighlightItem {
    pub id: String,
    #[serde(default)]
    pub source_id: String,
    #[serde(default)]
    pub source_title: String,
    #[serde(default)]
    pub source_url: String,
    pub passage: String,
}

#[derive(Debug, Clone, PartialEq, Default, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct NoteItem {
    pub id: String,
    #[serde(default)]
    pub source_id: String,
    #[serde(default)]
    pub highlight_id: Option<String>,
    pub text: String,
}

#[derive(Debug, Clone, PartialEq, Default, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct CitationItem {
    pub id: String,
    pub title: String,
    pub url: String,
    #[serde(default)]
    pub quote: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Snapshot {
    pub request_id: String,
    #[serde(alias = "researchStatus")]
    pub state: Option<ResearchState>,
    #[serde(default)]
    pub step: Option<String>,
    #[serde(default)]
    pub query: String,
    #[serde(default)]
    pub sources: Vec<SourceItem>,
    #[serde(default)]
    pub active_source_id: Option<String>,
    #[serde(default)]
    pub highlights: Vec<HighlightItem>,
    #[serde(default)]
    pub notes: Vec<NoteItem>,
    #[serde(default)]
    pub citations: Vec<CitationItem>,
    #[serde(default)]
    pub validation_status: Option<ValidationStatus>,
    #[serde(default)]
    pub validation_notes: Option<String>,
    #[serde(default)]
    pub error: Option<String>,
}

/// Commands the backend asks the desktop to run against the browser sidecar.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum BrowserAction {
    Open { url: String },
    CaptureSelection,
    Close,
}

impl BrowserAction {
    pub fn wire_name(&self) -> &'static str {
        match self {
            Self::Open { .. } => "open_source",
            Self::CaptureSelection => "capture_selection",
            Self::Close => "close",
        }
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct BrowserRequest {
    pub request_id: String,
    pub command_id: Option<String>,
    pub action: BrowserAction,
}

#[derive(Debug, Clone, PartialEq)]
pub enum BackendEvent {
    Submitted { request_id: String, query: String },
    SourcesDiscovered { request_id: String, sources: Vec<SourceItem> },
    QueueReady { request_id: String, sources: Vec<SourceItem> },
    ActiveChanged { request_id: String, source_id: String, status: SourceStatus },
    HighlightSaved { request_id: String, highlight: HighlightItem },
    NoteSaved { request_id: String, note: NoteItem },
    SourceStatus { request_id: String, source_id: String, status: SourceStatus, error: Option<String> },
    Validation { request_id: String, status: ValidationStatus, notes: String },
    Completed(Snapshot),
    Failed { request_id: String, error: String },
    Cancelled { request_id: String },
    State(Snapshot),
    AgentStatus { request_id: String, label: String, status: String, detail: Option<String> },
    Browser(BrowserRequest),
    Error { request_id: Option<String>, code: Option<String>, message: String },
}

fn s(v: &Value, key: &str) -> Option<String> {
    v.get(key).and_then(Value::as_str).map(str::to_owned)
}

fn de<T: for<'de> Deserialize<'de>>(v: &Value) -> Option<T> {
    serde_json::from_value(v.clone()).ok()
}

/// Parses one server frame. Unknown or malformed types return `None`
/// so they never clobber the active job.
pub fn parse_event(raw: &str) -> Option<BackendEvent> {
    let frame: Value = serde_json::from_str(raw).ok()?;
    let kind = frame.get("type")?.as_str()?;
    let p = frame.get("payload")?;
    let rid = || s(p, "requestId");
    let status_of = |key: &str| -> Option<SourceStatus> { de(p.get(key)?) };
    Some(match kind {
        "research.submitted" => BackendEvent::Submitted { request_id: rid()?, query: s(p, "query").unwrap_or_default() },
        "sources.discovered" => BackendEvent::SourcesDiscovered { request_id: rid()?, sources: de(p.get("sources")?)? },
        "source.queue_ready" => BackendEvent::QueueReady { request_id: rid()?, sources: de(p.get("sources")?)? },
        "source.active_changed" => BackendEvent::ActiveChanged {
            request_id: rid()?,
            source_id: s(p, "sourceId")?,
            status: status_of("status").unwrap_or(SourceStatus::Reviewing),
        },
        "highlight.saved" => BackendEvent::HighlightSaved { request_id: rid()?, highlight: de(p.get("highlight")?)? },
        "note.saved" => BackendEvent::NoteSaved { request_id: rid()?, note: de(p.get("note")?)? },
        "source.reviewed" | "source.skipped" | "source.failed" => BackendEvent::SourceStatus {
            request_id: rid()?,
            source_id: s(p, "sourceId")?,
            status: match kind {
                "source.reviewed" => SourceStatus::Reviewed,
                "source.skipped" => SourceStatus::Skipped,
                _ => SourceStatus::Failed,
            },
            error: s(p, "error"),
        },
        "gatekeeper.validation" => BackendEvent::Validation {
            request_id: rid()?,
            status: de(p.get("status")?)?,
            notes: s(p, "notes").unwrap_or_default(),
        },
        "research.completed" => BackendEvent::Completed(de(p)?),
        "research.state" => BackendEvent::State(de(p)?),
        "research.failed" => BackendEvent::Failed { request_id: rid()?, error: s(p, "error").unwrap_or_default() },
        "research.cancelled" => BackendEvent::Cancelled { request_id: rid()? },
        "agent.status" => BackendEvent::AgentStatus {
            request_id: rid()?,
            label: s(p, "label").unwrap_or_default(),
            status: s(p, "status").unwrap_or_default(),
            detail: s(p, "detail"),
        },
        "browser.open_source" => BackendEvent::Browser(BrowserRequest {
            request_id: rid()?,
            command_id: s(p, "commandId"),
            action: BrowserAction::Open { url: s(p, "url")? },
        }),
        "browser.capture_selection" => BackendEvent::Browser(BrowserRequest {
            request_id: rid()?,
            command_id: s(p, "commandId"),
            action: BrowserAction::CaptureSelection,
        }),
        "browser.close" => BackendEvent::Browser(BrowserRequest {
            request_id: rid()?,
            command_id: s(p, "commandId"),
            action: BrowserAction::Close,
        }),
        "error" => BackendEvent::Error {
            request_id: rid(),
            code: s(p, "code"),
            message: s(p, "message").unwrap_or_default(),
        },
        _ => return None,
    })
}

#[derive(Debug, Clone, PartialEq)]
pub enum Command {
    Submit { query: String },
    SaveHighlight,
    SaveHighlightText { text: String },
    SaveHighlightMatch { match_query: String },
    AddNote { text: String },
    NextSource,
    JumpToSource { target_source_id: String },
    SkipSource,
    SkipTargetSource { target_source_id: String },
    Stop,
    RequestState,
}

pub fn new_id() -> String {
    uuid::Uuid::new_v4().to_string()
}

/// Serializes a command for the active `request_id`.
pub fn encode_command(cmd: &Command, request_id: &str, active_source: Option<&str>) -> String {
    let (kind, mut payload) = match cmd {
        Command::Submit { query } => (
            "submit_research",
            serde_json::json!({ "query": query, "mode": "text", "replaceActive": true }),
        ),
        Command::SaveHighlight => ("save_highlight", serde_json::json!({})),
        Command::SaveHighlightText { text } => ("save_highlight", serde_json::json!({ "text": text })),
        Command::SaveHighlightMatch { match_query } => (
            "save_highlight",
            serde_json::json!({ "matchQuery": match_query }),
        ),
        Command::AddNote { text } => ("add_note", serde_json::json!({ "text": text })),
        Command::NextSource => ("next_source", serde_json::json!({})),
        Command::JumpToSource { target_source_id } => (
            "next_source",
            serde_json::json!({ "targetSourceId": target_source_id }),
        ),
        Command::SkipSource => ("skip_source", serde_json::json!({})),
        Command::SkipTargetSource { target_source_id } => (
            "skip_source",
            serde_json::json!({ "targetSourceId": target_source_id }),
        ),
        Command::Stop => ("stop_research", serde_json::json!({})),
        Command::RequestState => ("request_state", serde_json::json!({})),
    };
    if !request_id.is_empty() {
        payload["requestId"] = request_id.into();
    }
    if let (Some(src), false) = (
        active_source,
        matches!(cmd, Command::Submit { .. } | Command::Stop | Command::RequestState),
    ) {
        payload["sourceId"] = src.into();
    }
    serde_json::json!({ "type": kind, "commandId": new_id(), "payload": payload }).to_string()
}

pub fn encode_browser_result(req: &BrowserRequest, result: Result<Value, (String, String)>) -> Option<String> {
    let command_id = req.command_id.as_deref()?;
    let mut payload = serde_json::json!({
        "requestId": req.request_id,
        "commandId": command_id,
        "action": req.action.wire_name(),
    });
    match result {
        Ok(data) => {
            payload["ok"] = true.into();
            payload["data"] = data;
        }
        Err((code, message)) => {
            payload["ok"] = false.into();
            payload["errorCode"] = code.into();
            payload["errorMessage"] = message.into();
        }
    }
    Some(serde_json::json!({ "type": "browser_result", "commandId": new_id(), "payload": payload }).to_string())
}

/// Client-side view of the active research job.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Research {
    pub request_id: Option<String>,
    pub query: String,
    pub state: ResearchState,
    pub step: String,
    pub sources: Vec<SourceItem>,
    pub active_source_id: Option<String>,
    pub highlights: Vec<HighlightItem>,
    pub notes: Vec<NoteItem>,
    pub citations: Vec<CitationItem>,
    pub validation: ValidationStatus,
    pub validation_notes: String,
    pub error: Option<String>,
}

impl Research {
    pub fn begin(&mut self, request_id: String, query: String) {
        *self = Research {
            request_id: Some(request_id),
            query,
            state: ResearchState::Discovering,
            step: "Submitting".into(),
            ..Default::default()
        };
    }

    /// True when `event` is a `research.state` snapshot that this client should adopt:
    /// - On a fresh reopen (`Idle` with no `request_id`), adopt any non-idle snapshot with a
    ///   non-empty `request_id` or `query` (including `Completed`, `Reviewing`, `AwaitingReview`).
    /// - Otherwise, adopt an active snapshot for an unknown job when this client has no live job.
    pub fn would_adopt(&self, event: &BackendEvent) -> bool {
        let BackendEvent::State(snap) = event else { return false };
        if self.state == ResearchState::Idle && self.request_id.is_none() {
            let has_session = !snap.request_id.is_empty() || !snap.query.is_empty();
            let non_idle = snap.state.is_some_and(|s| s != ResearchState::Idle);
            return has_session && non_idle;
        }
        let free = self.request_id.is_none() || !self.state.is_active();
        free && snap.state.is_some_and(ResearchState::is_active)
            && !snap.request_id.is_empty()
            && !self.owns(&snap.request_id)
    }

    /// Like [`apply`](Self::apply), but adopts a job per [`would_adopt`](Self::would_adopt).
    /// Everything else keeps the request-id guard.
    pub fn apply_or_adopt(&mut self, event: BackendEvent) -> bool {
        if self.would_adopt(&event) {
            if let BackendEvent::State(snap) = event {
                let fallback = snap.state.unwrap_or(ResearchState::Discovering);
                let req_id = (!snap.request_id.is_empty()).then(|| snap.request_id.clone());
                *self = Research {
                    request_id: req_id,
                    state: fallback,
                    ..Default::default()
                };
                let step = snap.step.clone();
                self.apply_snapshot(snap, fallback);
                if let Some(s) = step {
                    if !s.is_empty() {
                        self.step = s;
                    }
                }
                return true;
            }
        }
        self.apply(event)
    }

    pub fn processed(&self) -> usize {
        self.sources
            .iter()
            .filter(|s| matches!(s.status, SourceStatus::Reviewed | SourceStatus::Skipped | SourceStatus::Failed))
            .count()
    }

    pub fn active_source(&self) -> Option<&SourceItem> {
        let id = self.active_source_id.as_deref()?;
        self.sources.iter().find(|s| s.id == id)
    }

    fn owns(&self, request_id: &str) -> bool {
        self.request_id.as_deref() == Some(request_id)
    }

    fn set_source_status(&mut self, id: &str, status: SourceStatus, error: Option<String>) {
        if let Some(src) = self.sources.iter_mut().find(|s| s.id == id) {
            src.status = status;
            if error.is_some() {
                src.error = error;
            }
        }
    }

    fn apply_snapshot(&mut self, snap: Snapshot, fallback: ResearchState) {
        self.state = match snap.state {
            Some(s) if fallback.is_terminal() && !s.is_terminal() => fallback,
            Some(s) => s,
            None => fallback,
        };
        if !snap.query.is_empty() {
            self.query = snap.query;
        }
        self.sources = snap.sources;
        self.active_source_id = snap.active_source_id;
        self.highlights = snap.highlights;
        self.notes = snap.notes;
        self.citations = snap.citations;
        if let Some(v) = snap.validation_status {
            self.validation = v;
        }
        if let Some(n) = snap.validation_notes {
            self.validation_notes = n;
        }
        self.error = snap.error;
    }

    /// Applies one event. Events for another `requestId` are ignored.
    /// Returns `true` when state changed.
    pub fn apply(&mut self, event: BackendEvent) -> bool {
        use BackendEvent as E;
        let rid = match &event {
            E::Completed(s) | E::State(s) => Some(s.request_id.as_str()),
            E::Submitted { request_id, .. }
            | E::SourcesDiscovered { request_id, .. }
            | E::QueueReady { request_id, .. }
            | E::ActiveChanged { request_id, .. }
            | E::HighlightSaved { request_id, .. }
            | E::NoteSaved { request_id, .. }
            | E::SourceStatus { request_id, .. }
            | E::Validation { request_id, .. }
            | E::Failed { request_id, .. }
            | E::Cancelled { request_id }
            | E::AgentStatus { request_id, .. } => Some(request_id.as_str()),
            E::Error { request_id, .. } => request_id.as_deref(),
            E::Browser(_) => return false,
        };
        if !rid.is_some_and(|r| self.owns(r)) {
            return false;
        }
        match event {
            E::Submitted { query, .. } => {
                self.query = query;
                self.state = ResearchState::Discovering;
                self.step = "Discovering sources".into();
            }
            E::SourcesDiscovered { sources, .. } => {
                self.sources = sources;
                self.step = format!("Found {} sources", self.sources.len());
            }
            E::QueueReady { sources, .. } => {
                self.sources = sources;
                self.state = ResearchState::AwaitingReview;
                self.step = "Ready to review".into();
            }
            E::ActiveChanged { source_id, status, .. } => {
                for src in &mut self.sources {
                    if src.id != source_id && src.status == SourceStatus::Reviewing {
                        src.status = SourceStatus::Reviewed;
                    }
                }
                self.set_source_status(&source_id, status, None);
                self.active_source_id = Some(source_id);
                self.state = ResearchState::Reviewing;
                self.error = None;
            }
            E::HighlightSaved { highlight, .. } => {
                self.highlights.push(highlight);
                self.error = None;
            }
            E::NoteSaved { note, .. } => {
                self.notes.push(note);
                self.error = None;
            }
            E::SourceStatus { source_id, status, error, .. } => {
                self.set_source_status(&source_id, status, error);
                if status != SourceStatus::Failed {
                    self.error = None;
                }
            }
            E::Validation { status, notes, .. } => {
                self.validation = status;
                self.validation_notes = notes;
            }
            E::Completed(snap) => {
                self.apply_snapshot(snap, ResearchState::Completed);
                self.step = "Completed".into();
            }
            E::State(snap) => {
                let current = self.state;
                // A held terminal state wins over a stale non-terminal snapshot: ignore it whole.
                if current.is_terminal() && snap.state.is_some_and(|s| !s.is_terminal()) {
                    return false;
                }
                let step = snap.step.clone();
                self.apply_snapshot(snap, current);
                if let Some(s) = step {
                    if !s.is_empty() {
                        self.step = s;
                    }
                }
            }
            E::Failed { error, .. } => {
                self.state = ResearchState::Failed;
                self.error = Some(error);
            }
            E::Cancelled { .. } => {
                self.state = ResearchState::Cancelled;
                self.step = "Stopped".into();
            }
            E::AgentStatus { label, detail, .. } => {
                self.step = detail.map_or(label.clone(), |d| format!("{label}: {d}"));
            }
            E::Error { message, .. } => self.error = Some(message),
            E::Browser(_) => unreachable!(),
        }
        true
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ev(raw: &str) -> BackendEvent {
        parse_event(raw).expect("parses")
    }

    fn state_ev(id: &str, state: &str) -> BackendEvent {
        ev(&format!(
            r#"{{"type":"research.state","payload":{{"requestId":"{id}","state":"{state}","query":"old q"}}}}"#
        ))
    }

    #[test]
    fn adopts_active_snapshot_when_free() {
        let mut r = Research::default();
        assert!(r.apply_or_adopt(state_ev("old", "reviewing")));
        assert_eq!(r.request_id.as_deref(), Some("old"));
        assert_eq!(r.state, ResearchState::Reviewing);
        assert_eq!(r.query, "old q");

        let mut done = Research::default();
        done.begin("a".into(), "q".into());
        done.state = ResearchState::Completed;
        assert!(done.apply_or_adopt(state_ev("old", "awaiting_review")));
        assert_eq!(done.request_id.as_deref(), Some("old"));
    }

    #[test]
    fn does_not_adopt_when_busy_or_terminal_snapshot() {
        let mut r = Research::default();
        r.begin("mine".into(), "q".into());
        assert!(!r.apply_or_adopt(state_ev("old", "reviewing")));
        assert_eq!(r.request_id.as_deref(), Some("mine"));

        let mut done = Research::default();
        done.begin("mine-done".into(), "q".into());
        done.state = ResearchState::Completed;
        assert!(!done.apply_or_adopt(state_ev("old", "completed")));
        assert_eq!(done.request_id.as_deref(), Some("mine-done"));

        let mut free = Research::default();
        assert!(!free.apply_or_adopt(state_ev("", "idle")));
        assert!(free.request_id.is_none());
        // Non-state events for foreign ids still ignored.
        assert!(!free.apply_or_adopt(ev(r#"{"type":"research.failed","payload":{"requestId":"x","error":"e"}}"#)));
    }

    #[test]
    fn parses_error_code_and_empty_request_id_omitted() {
        match ev(r#"{"type":"error","payload":{"requestId":"r","code":"JOB_ALREADY_ACTIVE","message":"m"}}"#) {
            BackendEvent::Error { code, .. } => assert_eq!(code.as_deref(), Some("JOB_ALREADY_ACTIVE")),
            e => panic!("{e:?}"),
        }
        let raw = encode_command(&Command::RequestState, "", None);
        assert!(!raw.contains("requestId"));
    }

    #[test]
    fn ignores_unknown_and_malformed_frames() {
        assert!(parse_event("not json").is_none());
        assert!(parse_event(r#"{"type":"pong","payload":{}}"#).is_none());
        assert!(parse_event(r#"{"type":"sources.discovered","payload":{}}"#).is_none());
    }

    #[test]
    fn reduces_full_review_flow_and_filters_foreign_request_ids() {
        let mut r = Research::default();
        r.begin("r1".into(), "q".into());

        assert!(!r.apply(ev(r#"{"type":"research.failed","payload":{"requestId":"other","error":"x"}}"#)));
        assert_eq!(r.state, ResearchState::Discovering);

        r.apply(ev(r#"{"type":"source.queue_ready","payload":{"requestId":"r1","totalSources":2,
            "sources":[{"id":"a","url":"u","title":"A","order":0,"status":"queued"},
                       {"id":"b","url":"u","title":"B","order":1,"status":"queued"}]}}"#));
        assert_eq!(r.state, ResearchState::AwaitingReview);

        r.apply(ev(r#"{"type":"source.active_changed","payload":{"requestId":"r1","sourceId":"a",
            "url":"u","title":"A","index":1,"total":2,"status":"reviewing"}}"#));
        assert_eq!(r.active_source().map(|s| s.title.as_str()), Some("A"));
        assert_eq!(r.state, ResearchState::Reviewing);

        r.apply(ev(r#"{"type":"source.skipped","payload":{"requestId":"r1","sourceId":"a"}}"#));
        assert_eq!(r.processed(), 1);

        r.apply(ev(r#"{"type":"research.completed","payload":{"requestId":"r1","query":"q",
            "sources":[],"highlights":[{"id":"h","sourceId":"a","passage":"p"}],"notes":[],
            "citations":[],"validationStatus":"passed","validationNotes":"ok","passed":true}}"#));
        assert_eq!(r.state, ResearchState::Completed);
        assert_eq!(r.highlights.len(), 1);
        assert_eq!(r.validation, ValidationStatus::Passed);
    }

    #[test]
    fn encodes_commands_with_request_and_source_ids() {
        let raw = encode_command(&Command::SkipSource, "r1", Some("a"));
        let v: Value = serde_json::from_str(&raw).unwrap();
        assert_eq!(v["type"], "skip_source");
        assert_eq!(v["payload"]["requestId"], "r1");
        assert_eq!(v["payload"]["sourceId"], "a");

        let stop: Value = serde_json::from_str(&encode_command(&Command::Stop, "r1", Some("a"))).unwrap();
        assert!(stop["payload"].get("sourceId").is_none());
    }

    #[test]
    fn browser_requests_round_trip_to_browser_result() {
        let BackendEvent::Browser(req) = ev(r#"{"type":"browser.open_source","payload":
            {"requestId":"r1","commandId":"c1","url":"https://x"}}"#) else { panic!() };
        assert_eq!(req.action, BrowserAction::Open { url: "https://x".into() });
        let out: Value = serde_json::from_str(
            &encode_browser_result(&req, Err(("SOURCE_OPEN_FAILED".into(), "nope".into()))).unwrap(),
        )
        .unwrap();
        assert_eq!(out["payload"]["action"], "open_source");
        assert_eq!(out["payload"]["ok"], false);
        assert_eq!(out["payload"]["commandId"], "c1");
    }

    #[test]
    fn stale_snapshot_ignored_whole_when_terminal() {
        let mut r = Research::default();
        r.begin("r1".into(), "q".into());
        r.apply(ev(r#"{"type":"research.completed","payload":{"requestId":"r1","query":"q",
            "sources":[],"highlights":[],"notes":[],"citations":[]}}"#));
        assert_eq!(r.state, ResearchState::Completed);

        r.apply(ev(r#"{"type":"research.state","payload":{"requestId":"r1","state":"reviewing","step":"Stale step"}}"#));
        assert_eq!(r.state, ResearchState::Completed);
        assert_eq!(r.step, "Completed");
    }

    #[test]
    fn active_changed_transitions_previous_reviewing_and_clears_error() {
        let mut r = Research::default();
        r.begin("r1".into(), "q".into());
        r.apply(ev(r#"{"type":"source.queue_ready","payload":{"requestId":"r1","sources":[
            {"id":"a","url":"u1","title":"A","order":0,"status":"queued"},
            {"id":"b","url":"u2","title":"B","order":1,"status":"queued"}]}}"#));

        r.apply(ev(r#"{"type":"error","payload":{"requestId":"r1","message":"oops"}}"#));
        assert_eq!(r.error.as_deref(), Some("oops"));

        r.apply(ev(r#"{"type":"source.active_changed","payload":{"requestId":"r1","sourceId":"a","status":"reviewing"}}"#));
        assert_eq!(r.error, None);
        assert_eq!(r.sources[0].status, SourceStatus::Reviewing);

        r.apply(ev(r#"{"type":"source.active_changed","payload":{"requestId":"r1","sourceId":"b","status":"reviewing"}}"#));
        assert_eq!(r.sources[0].status, SourceStatus::Reviewed);
        assert_eq!(r.sources[1].status, SourceStatus::Reviewing);

        r.apply(ev(r#"{"type":"error","payload":{"requestId":"r1","message":"err1"}}"#));
        r.apply(ev(r#"{"type":"highlight.saved","payload":{"requestId":"r1","highlight":{"id":"h1","passage":"p"}}}"#));
        assert_eq!(r.error, None);

        r.apply(ev(r#"{"type":"error","payload":{"requestId":"r1","message":"err2"}}"#));
        r.apply(ev(r#"{"type":"note.saved","payload":{"requestId":"r1","note":{"id":"n1","text":"t"}}}"#));
        assert_eq!(r.error, None);

        r.apply(ev(r#"{"type":"error","payload":{"requestId":"r1","message":"err3"}}"#));
        r.apply(ev(r#"{"type":"source.reviewed","payload":{"requestId":"r1","sourceId":"b"}}"#));
        assert_eq!(r.error, None);
    }

    #[test]
    fn submit_encodes_replace_active_and_reopen_adopts_persisted_snapshot() {
        let submit_raw = encode_command(&Command::Submit { query: "new topic".into() }, "r2", None);
        let submit_json: Value = serde_json::from_str(&submit_raw).unwrap();
        assert_eq!(submit_json["type"], "submit_research");
        assert_eq!(submit_json["payload"]["query"], "new topic");
        assert_eq!(submit_json["payload"]["replaceActive"], true);

        let mut fresh = Research::default();
        let completed_snap = ev(r#"{"type":"research.state","payload":{
            "requestId":"r-prev",
            "state":"completed",
            "step":"Completed",
            "query":"solid state batteries",
            "sources":[{"id":"s1","url":"https://a","title":"A","order":0,"status":"reviewed"}],
            "highlights":[{"id":"h1","sourceId":"s1","passage":"key quote"}],
            "notes":[],
            "citations":[]
        }}"#);
        assert!(fresh.would_adopt(&completed_snap));
        assert!(fresh.apply_or_adopt(completed_snap));
        assert_eq!(fresh.request_id.as_deref(), Some("r-prev"));
        assert_eq!(fresh.state, ResearchState::Completed);
        assert_eq!(fresh.query, "solid state batteries");
        assert_eq!(fresh.step, "Completed");
        assert_eq!(fresh.sources.len(), 1);
        assert_eq!(fresh.highlights.len(), 1);

        let mut fresh_reviewing = Research::default();
        let reviewing_snap = ev(r#"{"type":"research.state","payload":{
            "requestId":"r-active",
            "state":"reviewing",
            "query":"quantum error correction",
            "activeSourceId":"s1",
            "sources":[{"id":"s1","url":"https://b","title":"B","order":0,"status":"reviewing"}]
        }}"#);
        assert!(fresh_reviewing.would_adopt(&reviewing_snap));
        assert!(fresh_reviewing.apply_or_adopt(reviewing_snap));
        assert_eq!(fresh_reviewing.state, ResearchState::Reviewing);
        assert_eq!(fresh_reviewing.active_source_id.as_deref(), Some("s1"));

        let hl_raw = encode_command(
            &Command::SaveHighlightText { text: "quoted text".into() },
            "r-active",
            Some("s1"),
        );
        let hl_json: Value = serde_json::from_str(&hl_raw).unwrap();
        assert_eq!(hl_json["type"], "save_highlight");
        assert_eq!(hl_json["payload"]["text"], "quoted text");
        assert_eq!(hl_json["payload"]["requestId"], "r-active");
        assert_eq!(hl_json["payload"]["sourceId"], "s1");

        let hm_raw = encode_command(
            &Command::SaveHighlightMatch { match_query: "pricing tiers".into() },
            "r-active",
            Some("s1"),
        );
        let hm_json: Value = serde_json::from_str(&hm_raw).unwrap();
        assert_eq!(hm_json["type"], "save_highlight");
        assert_eq!(hm_json["payload"]["matchQuery"], "pricing tiers");
        assert_eq!(hm_json["payload"]["requestId"], "r-active");
        assert_eq!(hm_json["payload"]["sourceId"], "s1");

        let jump_raw = encode_command(
            &Command::JumpToSource { target_source_id: "s3".into() },
            "r-active",
            Some("s1"),
        );
        let jump_json: Value = serde_json::from_str(&jump_raw).unwrap();
        assert_eq!(jump_json["type"], "next_source");
        assert_eq!(jump_json["payload"]["targetSourceId"], "s3");
        assert_eq!(jump_json["payload"]["requestId"], "r-active");

        let skip_t_raw = encode_command(
            &Command::SkipTargetSource { target_source_id: "s2".into() },
            "r-active",
            Some("s1"),
        );
        let skip_t_json: Value = serde_json::from_str(&skip_t_raw).unwrap();
        assert_eq!(skip_t_json["type"], "skip_source");
        assert_eq!(skip_t_json["payload"]["targetSourceId"], "s2");
        assert_eq!(skip_t_json["payload"]["requestId"], "r-active");
    }
}
