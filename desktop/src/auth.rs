//! Optional backend auth via Supabase GoTrue. The backend only requires a
//! token when `DICE_AUTH_REQUIRED=true`; it reports that on `GET /health` as
//! `authRequired`. Tokens are never logged.

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

/// Treat tokens expiring within this many seconds as expired.
const SKEW_SECS: u64 = 30;
const TIMEOUT: Duration = Duration::from_secs(10);

#[derive(Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Session {
    pub access_token: String,
    #[serde(default)]
    pub refresh_token: Option<String>,
    /// Unix seconds.
    #[serde(default)]
    pub expires_at: Option<u64>,
    #[serde(default)]
    pub email: Option<String>,
}

impl std::fmt::Debug for Session {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Session").field("email", &self.email).field("expires_at", &self.expires_at).finish_non_exhaustive()
    }
}

impl Session {
    /// Expired (or about to be) at `now`. Unknown expiry counts as valid.
    pub fn is_expired(&self, now: u64) -> bool {
        self.expires_at.is_some_and(|e| e <= now + SKEW_SECS)
    }
}

fn now() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |d| d.as_secs())
}

/// Platform config dir for DICE.
pub fn config_dir() -> Option<PathBuf> {
    let env = |k: &str| std::env::var_os(k).filter(|v| !v.is_empty()).map(PathBuf::from);
    if cfg!(target_os = "macos") {
        env("HOME").map(|h| h.join("Library/Application Support/DICE"))
    } else if cfg!(target_os = "windows") {
        env("APPDATA").map(|a| a.join("DICE"))
    } else {
        env("HOME").map(|h| h.join(".config/dice"))
    }
}

const FILE: &str = "auth.json";

pub fn load_from(dir: &Path) -> Option<Session> {
    serde_json::from_slice(&std::fs::read(dir.join(FILE)).ok()?).ok()
}

pub fn save_in(dir: &Path, s: &Session) -> std::io::Result<()> {
    std::fs::create_dir_all(dir)?;
    let path = dir.join(FILE);
    let data = serde_json::to_vec_pretty(s).map_err(std::io::Error::other)?;
    #[cfg(unix)]
    {
        use std::io::Write;
        use std::os::unix::fs::{OpenOptionsExt, PermissionsExt};
        let mut f = std::fs::OpenOptions::new().write(true).create(true).truncate(true).mode(0o600).open(&path)?;
        // Tighten a pre-existing file too.
        f.set_permissions(std::fs::Permissions::from_mode(0o600))?;
        f.write_all(&data)
    }
    #[cfg(not(unix))]
    {
        std::fs::write(&path, data)
    }
}

pub fn clear_in(dir: &Path) {
    let _ = std::fs::remove_file(dir.join(FILE));
}

pub fn load() -> Option<Session> {
    load_from(&config_dir()?)
}

/// Best-effort persist; failures are ignored (user just signs in again).
pub fn save(s: &Session) {
    if let Some(d) = config_dir() {
        let _ = save_in(&d, s);
    }
}

pub fn clear() {
    if let Some(d) = config_dir() {
        clear_in(&d);
    }
}

/// `DICE_AUTH_TOKEN` if set, else the stored token when not expired.
pub fn bearer() -> Option<String> {
    pick_bearer(std::env::var("DICE_AUTH_TOKEN").ok(), load(), now())
}

fn pick_bearer(env_token: Option<String>, stored: Option<Session>, now: u64) -> Option<String> {
    if let Some(t) = env_token.map(|t| t.trim().to_string()).filter(|t| !t.is_empty()) {
        return Some(t);
    }
    stored.filter(|s| !s.is_expired(now)).map(|s| s.access_token)
}

pub fn supabase_url() -> Option<String> {
    std::env::var("SUPABASE_URL").ok().map(|v| v.trim().to_string()).filter(|v| !v.is_empty())
}

pub fn supabase_anon_key() -> Option<String> {
    std::env::var("SUPABASE_ANON_KEY").ok().map(|v| v.trim().to_string()).filter(|v| !v.is_empty())
}

pub fn password_body(email: &str, password: &str) -> Value {
    json!({ "email": email, "password": password })
}

pub fn refresh_body(refresh_token: &str) -> Value {
    json!({ "refresh_token": refresh_token })
}

fn token_url(supabase_url: &str, grant: &str) -> String {
    format!("{}/auth/v1/token?grant_type={grant}", supabase_url.trim_end_matches('/'))
}

/// Build a [`Session`] from a GoTrue token response.
pub fn parse_token_response(v: &Value, now: u64) -> Result<Session, String> {
    let Some(access) = v.get("access_token").and_then(Value::as_str).filter(|s| !s.is_empty()) else {
        let msg = ["error_description", "msg", "message", "error"]
            .iter()
            .find_map(|k| v.get(*k).and_then(Value::as_str))
            .unwrap_or("sign-in failed");
        return Err(msg.to_string());
    };
    let expires_at = v
        .get("expires_at")
        .and_then(Value::as_u64)
        .or_else(|| v.get("expires_in").and_then(Value::as_u64).map(|n| now + n));
    Ok(Session {
        access_token: access.to_string(),
        refresh_token: v.get("refresh_token").and_then(Value::as_str).map(str::to_owned),
        expires_at,
        email: v.pointer("/user/email").and_then(Value::as_str).map(str::to_owned),
    })
}

fn post_token(supabase_url: &str, anon_key: &str, grant: &str, body: &Value) -> Result<Session, String> {
    let agent: ureq::Agent = ureq::Agent::config_builder()
        .timeout_global(Some(TIMEOUT))
        .http_status_as_error(false)
        .build()
        .into();
    let mut resp = agent
        .post(token_url(supabase_url, grant))
        .header("apikey", anon_key)
        .send_json(body)
        .map_err(|_| "could not reach the auth server".to_string())?;
    let status = resp.status().as_u16();
    let v: Value = resp.body_mut().read_json().unwrap_or(Value::Null);
    if !(200..300).contains(&status) {
        return Err(parse_token_response(&v, 0).err().unwrap_or_else(|| format!("auth server returned HTTP {status}")));
    }
    parse_token_response(&v, now())
}

pub fn sign_in(supabase_url: &str, anon_key: &str, email: &str, password: &str) -> Result<Session, String> {
    post_token(supabase_url, anon_key, "password", &password_body(email, password))
}

/// Exchange the refresh token for a new session; keeps the email if the response omits it.
pub fn refresh(supabase_url: &str, anon_key: &str, current: &Session) -> Result<Session, String> {
    let rt = current.refresh_token.as_deref().ok_or("no refresh token")?;
    let mut s = post_token(supabase_url, anon_key, "refresh_token", &refresh_body(rt))?;
    if s.email.is_none() {
        s.email = current.email.clone();
    }
    if s.refresh_token.is_none() {
        s.refresh_token = current.refresh_token.clone();
    }
    Ok(s)
}

/// Whether the backend demands a token: `GET {base}/health` -> `authRequired`.
/// Falls back to `DICE_AUTH_REQUIRED=1|true` if the backend is unreachable or silent.
pub fn auth_required(base: &str) -> bool {
    let agent: ureq::Agent = ureq::Agent::config_builder()
        .timeout_global(Some(Duration::from_secs(3)))
        .http_status_as_error(false)
        .build()
        .into();
    let remote = agent
        .get(format!("{}/health", base.trim_end_matches('/')))
        .call()
        .ok()
        .and_then(|mut r| r.body_mut().read_json::<Value>().ok())
        .and_then(|v| v.get("authRequired").and_then(Value::as_bool));
    remote.unwrap_or_else(env_auth_required)
}

fn env_auth_required() -> bool {
    matches!(std::env::var("DICE_AUTH_REQUIRED").ok().as_deref().map(str::trim), Some("1" | "true" | "TRUE" | "True"))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sess(exp: Option<u64>) -> Session {
        Session { access_token: "tok".into(), refresh_token: Some("r".into()), expires_at: exp, email: Some("a@b.c".into()) }
    }

    #[test]
    fn round_trip_and_clear() {
        let dir = std::env::temp_dir().join(format!("dice-auth-test-{}", uuid::Uuid::new_v4()));
        assert!(load_from(&dir).is_none());
        let s = sess(Some(123));
        save_in(&dir, &s).unwrap();
        assert_eq!(load_from(&dir), Some(s.clone()));
        save_in(&dir, &sess(None)).unwrap();
        assert_eq!(load_from(&dir).unwrap().expires_at, None);
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = std::fs::metadata(dir.join(FILE)).unwrap().permissions().mode();
            assert_eq!(mode & 0o777, 0o600);
        }
        clear_in(&dir);
        assert!(load_from(&dir).is_none());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn expiry_logic() {
        assert!(!sess(None).is_expired(1_000));
        assert!(!sess(Some(2_000)).is_expired(1_000));
        assert!(sess(Some(1_020)).is_expired(1_000)); // inside skew
        assert!(sess(Some(900)).is_expired(1_000));
    }

    #[test]
    fn bearer_precedence() {
        assert_eq!(pick_bearer(Some(" env ".into()), Some(sess(Some(1))), 10).as_deref(), Some("env"));
        assert_eq!(pick_bearer(Some("  ".into()), Some(sess(Some(1_000))), 10).as_deref(), Some("tok"));
        assert_eq!(pick_bearer(None, Some(sess(Some(5))), 10), None);
        assert_eq!(pick_bearer(None, None, 10), None);
    }

    #[test]
    fn request_bodies_and_urls() {
        assert_eq!(password_body("e", "p"), json!({"email":"e","password":"p"}));
        assert_eq!(refresh_body("rt"), json!({"refresh_token":"rt"}));
        assert_eq!(token_url("https://x.supabase.co/", "password"), "https://x.supabase.co/auth/v1/token?grant_type=password");
    }

    #[test]
    fn parses_token_response() {
        let v = json!({"access_token":"a","refresh_token":"r","expires_in":3600,"user":{"email":"u@x.io"}});
        let s = parse_token_response(&v, 1_000).unwrap();
        assert_eq!((s.expires_at, s.email.as_deref()), (Some(4_600), Some("u@x.io")));
        let v = json!({"access_token":"a","expires_at":99});
        assert_eq!(parse_token_response(&v, 1).unwrap().expires_at, Some(99));
        let e = parse_token_response(&json!({"error_description":"Invalid login credentials"}), 0).unwrap_err();
        assert_eq!(e, "Invalid login credentials");
    }

    #[test]
    fn debug_hides_tokens() {
        assert!(!format!("{:?}", sess(None)).contains("tok"));
    }
}
