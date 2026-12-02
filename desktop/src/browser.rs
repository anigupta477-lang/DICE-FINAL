//! Opens reviewed links in the user's default browser and captures clipboard highlights.
//!
//! Legacy Playwright sidecar HTTP execution is still available only when
//! `DICE_BROWSER_ENGINE=playwright` is explicitly set in the environment.

use crate::protocol::BrowserAction;
use serde_json::Value;
use std::process::Command;
use std::time::Duration;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ActiveBrowserTab {
    pub url: String,
    pub title: String,
    pub app: String,
}

#[derive(Debug, Clone)]
pub struct SidecarClient {
    pub base_url: String,
    pub token: String,
}

fn use_playwright_sidecar_val(val: Option<&str>) -> bool {
    val.is_some_and(|v| v.eq_ignore_ascii_case("playwright"))
}

/// True only when the user explicitly opts back into the Playwright testing browser.
pub fn use_playwright_sidecar() -> bool {
    use_playwright_sidecar_val(std::env::var("DICE_BROWSER_ENGINE").ok().as_deref())
}

fn validate_http_url(url: &str) -> Result<&str, (String, String)> {
    let trimmed = url.trim();
    if trimmed.starts_with("https://") || trimmed.starts_with("http://") {
        Ok(trimmed)
    } else {
        Err(("URL_REJECTED".into(), format!("Refused non-HTTP(S) URL: {trimmed}")))
    }
}

/// Opens `url` in the user's OS default browser without blocking on browser exit.
pub fn open_in_default_browser(url: &str) -> Result<(), (String, String)> {
    let url = validate_http_url(url)?;
    #[cfg(target_os = "macos")]
    let spawn = Command::new("open").arg(url).spawn();
    #[cfg(target_os = "windows")]
    let spawn = Command::new("cmd").args(["/C", "start", "", url]).spawn();
    #[cfg(not(any(target_os = "macos", target_os = "windows")))]
    let spawn = Command::new("xdg-open").arg(url).spawn();

    spawn
        .map(|_| ())
        .map_err(|e| ("SOURCE_OPEN_FAILED".to_string(), format!("Failed to open default browser: {e}")))
}

fn parse_browser_tab_output(raw: &str) -> Option<ActiveBrowserTab> {
    let line = raw.lines().find(|l| !l.trim().is_empty())?;
    let mut parts = line.splitn(3, '\t');
    let app = parts.next()?.trim();
    let url = parts.next()?.trim();
    let title = parts.next().unwrap_or("").trim();
    let valid_url = validate_http_url(url).ok()?.to_string();
    let resolved_title = if title.is_empty() { valid_url.clone() } else { title.to_string() };
    Some(ActiveBrowserTab {
        url: valid_url,
        title: resolved_title,
        app: app.to_string(),
    })
}

/// Returns the focused (or frontmost open) HTTP(S) browser tab on macOS.
pub fn active_browser_tab() -> Option<ActiveBrowserTab> {
    #[cfg(target_os = "macos")]
    {
        const SUPPORTED: [&str; 9] = [
            "Search",
            "Safari",
            "Safari Technology Preview",
            "Arc",
            "Google Chrome",
            "Brave Browser",
            "Microsoft Edge",
            "Vivaldi",
            "Opera",
        ];

        let front_out = Command::new("osascript")
            .args([
                "-e",
                r#"tell application "System Events" to get name of first application process whose frontmost is true"#,
            ])
            .output()
            .ok();
        let front = front_out
            .as_ref()
            .filter(|o| o.status.success())
            .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string())
            .unwrap_or_default();

        let running_out = Command::new("osascript")
            .args([
                "-e",
                r#"tell application "System Events" to get name of every application process whose background only is false"#,
            ])
            .output()
            .ok();
        let running: Vec<String> = running_out
            .as_ref()
            .filter(|o| o.status.success())
            .map(|o| {
                String::from_utf8_lossy(&o.stdout)
                    .split(',')
                    .map(|s| s.trim().to_string())
                    .filter(|s| !s.is_empty())
                    .collect()
            })
            .unwrap_or_default();

        let mut candidates: Vec<&str> = Vec::new();
        if let Some(f) = SUPPORTED.iter().copied().find(|&b| b.eq_ignore_ascii_case(&front)) {
            candidates.push(f);
        }
        for &b in &SUPPORTED {
            if !candidates.contains(&b) && (running.is_empty() || running.iter().any(|r| r.eq_ignore_ascii_case(b))) {
                candidates.push(b);
            }
        }

        for app in candidates {
            let safari_dict = matches!(app, "Search" | "Safari" | "Safari Technology Preview" | "Orion");
            let script = if safari_dict {
                format!(
                    "tell application \"{app}\"\n\
                     if (count of windows) > 0 then\n\
                         set t to current tab of front window\n\
                         if t is not missing value then\n\
                             return \"{app}\" & (character id 9) & (URL of t) & (character id 9) & (name of t)\n\
                         end if\n\
                     end if\n\
                     end tell\n\
                     return \"\""
                )
            } else {
                format!(
                    "tell application \"{app}\"\n\
                     if (count of windows) > 0 then\n\
                         set t to active tab of front window\n\
                         if t is not missing value then\n\
                             return \"{app}\" & (character id 9) & (URL of t) & (character id 9) & (title of t)\n\
                         end if\n\
                     end if\n\
                     end tell\n\
                     return \"\""
                )
            };
            if let Ok(out) = Command::new("osascript").args(["-e", &script]).output() {
                if out.status.success() {
                    if let Some(tab) = parse_browser_tab_output(&String::from_utf8_lossy(&out.stdout)) {
                        return Some(tab);
                    }
                }
            }
        }
        None
    }
    #[cfg(not(target_os = "macos"))]
    {
        None
    }
}

/// Reads plain text from the OS clipboard for highlight capture in default-browser mode.
pub fn read_system_clipboard() -> Option<String> {
    #[cfg(target_os = "macos")]
    let out = Command::new("pbpaste").output().ok()?;
    #[cfg(target_os = "windows")]
    let out = Command::new("powershell")
        .args(["-NoProfile", "-Command", "Get-Clipboard"])
        .output()
        .ok()?;
    #[cfg(not(any(target_os = "macos", target_os = "windows")))]
    let out = Command::new("wl-paste")
        .arg("--no-newline")
        .output()
        .or_else(|_| Command::new("xclip").args(["-selection", "clipboard", "-o"]).output())
        .or_else(|_| Command::new("xsel").args(["--clipboard", "--output"]).output())
        .ok()?;

    if !out.status.success() {
        return None;
    }
    let text = String::from_utf8_lossy(&out.stdout).trim().to_string();
    if text.is_empty() { None } else { Some(text) }
}

impl SidecarClient {
    /// Blocking; call from a worker thread. Errors are `(code, message)`.
    pub fn run(&self, action: &BrowserAction) -> Result<Value, (String, String)> {
        self.run_with_mode(action, use_playwright_sidecar())
    }

    fn run_with_mode(&self, action: &BrowserAction, playwright: bool) -> Result<Value, (String, String)> {
        if !playwright {
            return match action {
                BrowserAction::Open { url } => {
                    open_in_default_browser(url)?;
                    Ok(serde_json::json!({
                        "requestedUrl": url,
                        "finalUrl": url,
                        "title": url,
                        "statusCode": 200
                    }))
                }
                BrowserAction::CaptureSelection => {
                    let Some(passage) = read_system_clipboard() else {
                        return Err((
                            "EMPTY_SELECTION".to_string(),
                            "Copy text in your browser (Cmd+C), then click Save highlight or Paste clip."
                                .to_string(),
                        ));
                    };
                    let end = passage.chars().count();
                    Ok(serde_json::json!({
                        "passage": passage,
                        "startOffset": 0,
                        "endOffset": end,
                        "headingPath": Value::Null
                    }))
                }
                BrowserAction::Close => Ok(serde_json::json!({
                    "status": "closed",
                    "browserActive": false
                })),
            };
        }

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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn validates_http_urls_only() {
        assert_eq!(validate_http_url("https://example.com/a").unwrap(), "https://example.com/a");
        assert_eq!(validate_http_url("http://example.org").unwrap(), "http://example.org");
        for bad in [
            "javascript:alert(1)",
            "file:///etc/passwd",
            "ftp://example.com/file",
            "data:text/html,hi",
            "",
            "   ",
        ] {
            assert_eq!(validate_http_url(bad).unwrap_err().0, "URL_REJECTED", "expected rejection for {bad:?}");
        }
    }

    #[test]
    fn use_playwright_sidecar_val_matches_case_insensitively() {
        assert!(use_playwright_sidecar_val(Some("playwright")));
        assert!(use_playwright_sidecar_val(Some("PLAYWRIGHT")));
        assert!(!use_playwright_sidecar_val(Some("default")));
        assert!(!use_playwright_sidecar_val(None));
    }

    #[test]
    fn default_browser_close_succeeds_without_sidecar() {
        let client = SidecarClient { base_url: "http://127.0.0.1:0".into(), token: String::new() };
        let res = client
            .run_with_mode(&BrowserAction::Close, false)
            .expect("close should be a clean no-op");
        assert_eq!(res["status"], "closed");
        assert_eq!(res["browserActive"], false);
    }

    #[test]
    fn parses_active_browser_tab_output_and_rejects_internal_urls() {
        let chrome = parse_browser_tab_output("Google Chrome\thttps://example.com/news\tExample News\n")
            .expect("valid chrome tab");
        assert_eq!(chrome.app, "Google Chrome");
        assert_eq!(chrome.url, "https://example.com/news");
        assert_eq!(chrome.title, "Example News");

        let no_title = parse_browser_tab_output("Safari\thttps://rust-lang.org\t")
            .expect("missing title falls back to url");
        assert_eq!(no_title.title, "https://rust-lang.org");

        let search_app = parse_browser_tab_output("Search\thttps://weather.com/today\tWeather Forecast\n")
            .expect("valid Search.app tab");
        assert_eq!(search_app.app, "Search");
        assert_eq!(search_app.url, "https://weather.com/today");
        assert_eq!(search_app.title, "Weather Forecast");

        assert!(parse_browser_tab_output("Safari\tfavorites://\tStart Page").is_none());
        assert!(parse_browser_tab_output("Google Chrome\tchrome://settings\tSettings").is_none());
        assert!(parse_browser_tab_output("").is_none());
    }
}
