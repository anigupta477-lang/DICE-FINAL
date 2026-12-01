//! Read-only saved-sessions client (`GET /api/sessions`, `GET /api/sessions/{id}`).
//! Blocking; call from a worker thread / `spawn_blocking`.

use crate::protocol::{
    CitationItem, HighlightItem, NoteItem, Research, ResearchState, SourceItem, ValidationStatus,
};
use serde::Deserialize;
use std::time::Duration;

const TIMEOUT: Duration = Duration::from_secs(10);

/// One row of `GET /api/sessions`.
#[derive(Debug, Clone, PartialEq, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SessionSummary {
    pub id: String,
    #[serde(default)]
    pub query: String,
    #[serde(default)]
    pub state: ResearchState,
    #[serde(default)]
    pub created_at: String,
    #[serde(default)]
    pub updated_at: String,
    /// `"text"` or `"voice"`.
    #[serde(default)]
    pub source: String,
    #[serde(default)]
    pub source_count: u32,
    #[serde(default)]
    pub highlight_count: u32,
    #[serde(default)]
    pub note_count: u32,
}

#[derive(Debug, Clone, PartialEq, Default, Deserialize)]
#[serde(rename_all = "camelCase")]
struct ValidationBlock {
    #[serde(default)]
    status: ValidationStatus,
    #[serde(default)]
    notes: Option<String>,
}

/// Body of `GET /api/sessions/{id}`. The backend payload has no `id` field;
/// it is filled from the requested id by [`get_session`].
#[derive(Debug, Clone, PartialEq, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SessionDetail {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub request_id: String,
    #[serde(default)]
    pub query: String,
    #[serde(default)]
    pub mode: String,
    #[serde(default)]
    pub state: ResearchState,
    #[serde(default)]
    pub created_at: String,
    #[serde(default)]
    pub updated_at: String,
    #[serde(default)]
    pub active_source_id: Option<String>,
    #[serde(default)]
    pub sources: Vec<SourceItem>,
    #[serde(default)]
    pub highlights: Vec<HighlightItem>,
    #[serde(default)]
    pub notes: Vec<NoteItem>,
    #[serde(default)]
    pub citations: Vec<CitationItem>,
    #[serde(default)]
    validation: ValidationBlock,
    #[serde(default)]
    pub error: Option<String>,
}

#[derive(Deserialize)]
struct ListBody {
    #[serde(default)]
    sessions: Vec<SessionSummary>,
}

impl SessionDetail {
    /// Read-only view for the research panel.
    pub fn to_research(&self) -> Research {
        Research {
            request_id: (!self.request_id.is_empty()).then(|| self.request_id.clone()),
            query: self.query.clone(),
            state: self.state,
            step: String::new(),
            sources: self.sources.clone(),
            active_source_id: self.active_source_id.clone(),
            highlights: self.highlights.clone(),
            notes: self.notes.clone(),
            citations: self.citations.clone(),
            validation: self.validation.status,
            validation_notes: self.validation.notes.clone().unwrap_or_default(),
            error: self.error.clone(),
        }
    }
}

fn url(base: &str, path: &str) -> String {
    format!("{}{}", base.trim_end_matches('/'), path)
}

fn fetch(url: &str, token: Option<&str>) -> Result<String, String> {
    let agent: ureq::Agent = ureq::Agent::config_builder()
        .timeout_global(Some(TIMEOUT))
        .http_status_as_error(false)
        .build()
        .into();
    let mut req = agent.get(url);
    if let Some(t) = token.filter(|t| !t.is_empty()) {
        req = req.header("Authorization", &format!("Bearer {t}"));
    }
    let mut resp = req.call().map_err(|_| "could not reach the DICE backend".to_string())?;
    let status = resp.status().as_u16();
    let body = resp.body_mut().read_to_string().map_err(|e| format!("read failed: {e}"))?;
    match status {
        200..=299 => Ok(body),
        401 => Err("sign in required".into()),
        _ => Err(error_message(status, &body)),
    }
}

fn error_message(status: u16, body: &str) -> String {
    serde_json::from_str::<serde_json::Value>(body)
        .ok()
        .and_then(|v| v.get("message").and_then(|m| m.as_str()).map(str::to_owned))
        .unwrap_or_else(|| format!("backend returned HTTP {status}"))
}

fn parse_list(body: &str) -> Result<Vec<SessionSummary>, String> {
    serde_json::from_str::<ListBody>(body)
        .map(|b| b.sessions)
        .map_err(|e| format!("invalid sessions response: {e}"))
}

fn parse_detail(body: &str, id: &str) -> Result<SessionDetail, String> {
    let mut d: SessionDetail =
        serde_json::from_str(body).map_err(|e| format!("invalid session response: {e}"))?;
    if d.id.is_empty() {
        d.id = id.to_string();
    }
    Ok(d)
}

pub fn list_sessions(base: &str, token: Option<&str>) -> Result<Vec<SessionSummary>, String> {
    parse_list(&fetch(&url(base, "/api/sessions"), token)?)
}

pub fn get_session(base: &str, token: Option<&str>, id: &str) -> Result<SessionDetail, String> {
    if id.is_empty() || !id.chars().all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_') {
        return Err("invalid session id".into());
    }
    parse_detail(&fetch(&url(base, &format!("/api/sessions/{id}")), token)?, id)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_list() {
        let body = r#"{"sessions":[{"id":"abc-1","query":"rust","state":"completed",
          "createdAt":"2026-01-01T00:00:00Z","updatedAt":"2026-01-01T00:01:00Z",
          "source":"voice","sourceCount":3,"highlightCount":2,"noteCount":1}]}"#;
        let l = parse_list(body).unwrap();
        assert_eq!(l.len(), 1);
        assert_eq!(l[0].id, "abc-1");
        assert_eq!(l[0].state, ResearchState::Completed);
        assert_eq!(l[0].source, "voice");
        assert_eq!((l[0].source_count, l[0].highlight_count, l[0].note_count), (3, 2, 1));
        assert!(parse_list(r#"{"sessions":[]}"#).unwrap().is_empty());
        assert!(parse_list("nope").is_err());
    }

    #[test]
    fn parses_detail_and_converts() {
        let body = r#"{"requestId":"r1","userId":"local","query":"q","mode":"text","state":"completed",
          "createdAt":"a","updatedAt":"b","activeSourceId":"s1",
          "sources":[{"id":"s1","url":"https://x.io","title":"X","domain":"x.io","order":1,"status":"reviewed"}],
          "highlights":[{"id":"h1","sourceId":"s1","sourceTitle":"X","sourceUrl":"https://x.io","passage":"p"}],
          "notes":[{"id":"n1","sourceId":"s1","highlightId":"h1","text":"t"}],
          "citations":[{"id":"c1","title":"X","url":"https://x.io","quote":"q"}],
          "validation":{"status":"passed","passed":true,"notes":"ok","issues":[]},
          "lastEventSeq":9,"synthesisDisabled":true,"error":null}"#;
        let d = parse_detail(body, "sess").unwrap();
        assert_eq!(d.id, "sess");
        let r = d.to_research();
        assert_eq!(r.request_id.as_deref(), Some("r1"));
        assert_eq!(r.sources.len(), 1);
        assert_eq!(r.highlights[0].passage, "p");
        assert_eq!(r.notes[0].text, "t");
        assert_eq!(r.citations.len(), 1);
        assert_eq!(r.validation, ValidationStatus::Passed);
        assert_eq!(r.validation_notes, "ok");
        assert_eq!(r.state, ResearchState::Completed);
        assert!(r.error.is_none());
    }

    #[test]
    fn detail_tolerates_missing_validation() {
        let d = parse_detail(r#"{"requestId":"r","query":"q"}"#, "i").unwrap();
        assert_eq!(d.to_research().validation, ValidationStatus::Pending);
    }

    #[test]
    fn error_messages_and_ids() {
        assert_eq!(error_message(404, r#"{"code":"SESSION_NOT_FOUND","message":"Session not found."}"#), "Session not found.");
        assert_eq!(error_message(500, "x"), "backend returned HTTP 500");
        assert!(get_session("http://x", None, "../etc").is_err());
        assert_eq!(url("http://h:8000/", "/api/sessions"), "http://h:8000/api/sessions");
    }
}
