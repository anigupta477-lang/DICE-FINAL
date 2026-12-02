//! Runs backend-requested browser actions against the local Playwright sidecar.

use crate::protocol::BrowserAction;
use serde_json::Value;
use std::time::Duration;

#[derive(Debug, Clone)]
pub struct SidecarClient {
    pub base_url: String,
    pub token: String,
}

impl SidecarClient {
    /// Blocking; call from a worker thread. Errors are `(code, message)`.
    pub fn run(&self, action: &BrowserAction) -> Result<Value, (String, String)> {
        let (path, body, fallback) = match action {
            BrowserAction::Open { url } => ("/browser/open", Some(serde_json::json!({ "url": url })), "SOURCE_OPEN_FAILED"),
            BrowserAction::CaptureSelection => ("/browser/capture-selection", None, "CAPTURE_SELECTION_FAILED"),
            BrowserAction::Close => ("/browser/close", None, "BROWSER_CLOSE_FAILED"),
        };
        let agent: ureq::Agent = ureq::Agent::config_builder()
            // Keep below backend `dice_remote_browser_timeout_seconds` (30 s) so we fail first.
            .timeout_global(Some(Duration::from_secs(25)))
            .http_status_as_error(false)
            .build()
            .into();
        let mut req = agent.post(format!("{}{path}", self.base_url));
        if !self.token.is_empty() {
            req = req.header("X-Sidecar-Token", &self.token);
        }
        let resp = match body {
            Some(b) => req.send_json(b),
            None => req.send_empty(),
        }
        .map_err(|e| ("SIDECAR_UNAVAILABLE".to_string(), e.to_string()))?;

        let status = resp.status();
        let json: Value = resp.into_body().read_json().unwrap_or(Value::Null);
        if status.is_success() {
            return Ok(json);
        }
        let detail = json.get("detail").unwrap_or(&json);
        let code = detail.get("code").and_then(Value::as_str).unwrap_or(fallback).to_string();
        let message = detail
            .get("message")
            .and_then(Value::as_str)
            .map(str::to_owned)
            .unwrap_or_else(|| format!("sidecar returned HTTP {status}"));
        Err((code, message))
    }
}
