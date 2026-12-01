use serde::Serialize;
use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
use std::time::{Duration, Instant};
use tauri::{AppHandle, Emitter, Manager, State};

#[cfg(windows)]
use std::os::windows::process::CommandExt;

pub const EVENT_BACKEND_STATUS: &str = "dice://backend-status";
pub const BACKEND_HOST: &str = "127.0.0.1";
pub const BACKEND_PORT: u16 = 8000;

const CONNECT_TIMEOUT: Duration = Duration::from_millis(500);
const STARTUP_TIMEOUT: Duration = Duration::from_secs(15);
const POLL_INTERVAL: Duration = Duration::from_millis(250);
#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x08000000;

#[derive(Debug, Clone, Default, Serialize)]
pub struct BackendStatusPayload {
    pub ready: bool,
    pub managed: bool,
    pub error: Option<String>,
}

#[derive(Default)]
struct BackendInner {
    child: Option<Child>,
    status: BackendStatusPayload,
}

#[derive(Default)]
pub struct BackendState {
    inner: Mutex<BackendInner>,
}

pub(crate) fn managed_backend_pid(app: &AppHandle) -> Option<u32> {
    let state = app.state::<BackendState>();
    let guard = state.inner.lock().ok()?;
    guard.child.as_ref().map(|c| c.id())
}

pub(crate) fn is_backend_reachable_at(addr: SocketAddr) -> bool {
    let Ok(mut stream) = TcpStream::connect_timeout(&addr, CONNECT_TIMEOUT) else {
        return false;
    };
    let _ = stream.set_read_timeout(Some(CONNECT_TIMEOUT));
    let _ = stream.set_write_timeout(Some(CONNECT_TIMEOUT));

    let request = format!(
        "GET /health HTTP/1.1\r\nHost: {BACKEND_HOST}:{BACKEND_PORT}\r\nConnection: close\r\n\r\n"
    );
    if stream.write_all(request.as_bytes()).is_err() {
        return false;
    }

    let mut response = String::new();
    let _ = stream.read_to_string(&mut response);
    response.contains("dice-backend")
}

pub fn is_backend_reachable() -> bool {
    let addr = SocketAddr::from(([127, 0, 0, 1], BACKEND_PORT));
    is_backend_reachable_at(addr)
}

pub(crate) fn resolve_backend_paths_from(start_dirs: &[PathBuf]) -> Option<(PathBuf, PathBuf)> {
    for start in start_dirs {
        for ancestor in start.ancestors() {
            let backend_dir = ancestor.join("backend");
            let main_py = backend_dir.join("app").join("main.py");
            if !main_py.is_file() {
                continue;
            }

            let python_exe = if cfg!(windows) {
                backend_dir.join(".venv").join("Scripts").join("python.exe")
            } else {
                backend_dir.join(".venv").join("bin").join("python")
            };

            if python_exe.is_file() {
                return Some((backend_dir, python_exe));
            }
        }
    }
    None
}

pub fn resolve_backend_paths() -> Option<(PathBuf, PathBuf)> {
    let mut start_dirs = Vec::new();
    if let Ok(cwd) = std::env::current_dir() {
        start_dirs.push(cwd);
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(parent) = exe.parent() {
            start_dirs.push(parent.to_path_buf());
        }
    }
    resolve_backend_paths_from(&start_dirs)
}

fn update_and_emit_status(app: &AppHandle, status: BackendStatusPayload) {
    if let Some(state) = app.try_state::<BackendState>() {
        if let Ok(mut guard) = state.inner.lock() {
            guard.status = status.clone();
        }
    }
    let _ = app.emit(EVENT_BACKEND_STATUS, status);
}

pub(crate) fn is_remote_backend_url(url: &str) -> bool {
    let trimmed = url.trim();
    if trimmed.is_empty() {
        return false;
    }

    let without_scheme = trimmed
        .strip_prefix("https://")
        .or_else(|| trimmed.strip_prefix("http://"))
        .or_else(|| trimmed.strip_prefix("wss://"))
        .or_else(|| trimmed.strip_prefix("ws://"))
        .unwrap_or(trimmed);

    let authority = without_scheme
        .split(['/', '?', '#'])
        .next()
        .unwrap_or("")
        .trim();

    if authority.is_empty() {
        return false;
    }

    let host = if authority.starts_with('[') {
        authority
            .split(']')
            .next()
            .map(|h| h.trim_start_matches('['))
            .unwrap_or("")
    } else {
        authority.split(':').next().unwrap_or("")
    };

    let host_lower = host.to_ascii_lowercase();
    !host_lower.is_empty()
        && !matches!(host_lower.as_str(), "localhost" | "127.0.0.1" | "::1" | "0.0.0.0")
}

pub fn start_backend_if_needed(app: AppHandle) {
    std::thread::spawn(move || {
        if let Ok(remote_url) = std::env::var("DICE_BACKEND_URL") {
            if is_remote_backend_url(&remote_url) {
                update_and_emit_status(
                    &app,
                    BackendStatusPayload {
                        ready: true,
                        managed: false,
                        error: None,
                    },
                );
                return;
            }
        }

        if is_backend_reachable() {
            update_and_emit_status(
                &app,
                BackendStatusPayload {
                    ready: true,
                    managed: false,
                    error: None,
                },
            );
            return;
        }

        let Some((backend_dir, python_exe)) = resolve_backend_paths() else {
            update_and_emit_status(
                &app,
                BackendStatusPayload {
                    ready: false,
                    managed: false,
                    error: Some("Backend unavailable: Python virtual environment not found".into()),
                },
            );
            return;
        };

        let mut cmd = Command::new(&python_exe);
        cmd.args([
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            BACKEND_HOST,
            "--port",
            &BACKEND_PORT.to_string(),
        ])
        .current_dir(&backend_dir)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());

        #[cfg(windows)]
        cmd.creation_flags(CREATE_NO_WINDOW);

        let child = match cmd.spawn() {
            Ok(child) => child,
            Err(_) => {
                update_and_emit_status(
                    &app,
                    BackendStatusPayload {
                        ready: false,
                        managed: false,
                        error: Some("Backend unavailable: failed to start local service".into()),
                    },
                );
                return;
            }
        };

        if let Some(state) = app.try_state::<BackendState>() {
            if let Ok(mut guard) = state.inner.lock() {
                guard.child = Some(child);
            }
        }

        let deadline = Instant::now() + STARTUP_TIMEOUT;
        loop {
            let mut exited_early = false;
            if let Some(state) = app.try_state::<BackendState>() {
                if let Ok(mut guard) = state.inner.lock() {
                    if let Some(child) = guard.child.as_mut() {
                        match child.try_wait() {
                            Ok(Some(_)) | Err(_) => {
                                exited_early = true;
                                guard.child = None;
                            }
                            Ok(None) => {}
                        }
                    } else {
                        return;
                    }
                }
            }

            if exited_early {
                update_and_emit_status(
                    &app,
                    BackendStatusPayload {
                        ready: false,
                        managed: false,
                        error: Some("Backend unavailable: failed to start local service".into()),
                    },
                );
                return;
            }

            if is_backend_reachable() {
                update_and_emit_status(
                    &app,
                    BackendStatusPayload {
                        ready: true,
                        managed: true,
                        error: None,
                    },
                );
                return;
            }

            if Instant::now() >= deadline {
                shutdown_backend(&app);
                update_and_emit_status(
                    &app,
                    BackendStatusPayload {
                        ready: false,
                        managed: false,
                        error: Some("Backend unavailable: failed to start local service".into()),
                    },
                );
                return;
            }

            std::thread::sleep(POLL_INTERVAL);
        }
    });
}

pub fn shutdown_backend(app: &AppHandle) {
    let Some(state) = app.try_state::<BackendState>() else {
        return;
    };
    let child = state
        .inner
        .lock()
        .ok()
        .and_then(|mut guard| guard.child.take());

    if let Some(mut child) = child {
        let _ = child.kill();
        let _ = child.wait();
    }
}

#[tauri::command]
pub fn get_backend_status(state: State<'_, BackendState>) -> BackendStatusPayload {
    state
        .inner
        .lock()
        .map(|guard| guard.status.clone())
        .unwrap_or_default()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::net::TcpListener;

    #[test]
    fn is_backend_reachable_detects_dice_backend_response() {
        let listener = TcpListener::bind("127.0.0.1:0").expect("bind test listener");
        let addr = listener.local_addr().expect("listener addr");

        let handle = std::thread::spawn(move || {
            if let Ok((mut stream, _)) = listener.accept() {
                let mut buf = [0u8; 512];
                let _ = stream.read(&mut buf);
                let body = r#"{"status":"ok","service":"dice-backend"}"#;
                let resp = format!(
                    "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                    body.len(),
                    body
                );
                let _ = stream.write_all(resp.as_bytes());
            }
        });

        assert!(is_backend_reachable_at(addr));
        let _ = handle.join();
    }

    #[test]
    fn is_backend_reachable_rejects_unrelated_service() {
        let listener = TcpListener::bind("127.0.0.1:0").expect("bind test listener");
        let addr = listener.local_addr().expect("listener addr");

        let handle = std::thread::spawn(move || {
            if let Ok((mut stream, _)) = listener.accept() {
                let mut buf = [0u8; 512];
                let _ = stream.read(&mut buf);
                let resp = "HTTP/1.1 200 OK\r\nContent-Length: 5\r\nConnection: close\r\n\r\nother";
                let _ = stream.write_all(resp.as_bytes());
            }
        });

        assert!(!is_backend_reachable_at(addr));
        let _ = handle.join();
    }

    #[test]
    fn resolve_backend_paths_finds_backend_in_ancestor() {
        let unique = format!(
            "dice_test_backend_{}_{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        );
        let root = std::env::temp_dir().join(unique);
        let nested = root.join("src-tauri").join("target").join("debug");
        let backend_dir = root.join("backend");
        let main_py = backend_dir.join("app").join("main.py");
        let python_exe = if cfg!(windows) {
            backend_dir.join(".venv").join("Scripts").join("python.exe")
        } else {
            backend_dir.join(".venv").join("bin").join("python")
        };

        fs::create_dir_all(&nested).unwrap();
        fs::create_dir_all(main_py.parent().unwrap()).unwrap();
        fs::create_dir_all(python_exe.parent().unwrap()).unwrap();
        fs::write(&main_py, "# main").unwrap();
        fs::write(&python_exe, "").unwrap();

        let resolved = resolve_backend_paths_from(&[nested]);
        assert_eq!(resolved, Some((backend_dir, python_exe)));

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn resolve_backend_paths_returns_none_when_missing() {
        let unique = format!(
            "dice_test_missing_{}_{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        );
        let root = std::env::temp_dir().join(unique);
        fs::create_dir_all(&root).unwrap();

        assert_eq!(resolve_backend_paths_from(&[root.clone()]), None);

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn is_remote_backend_url_identifies_cloud_vs_local_urls() {
        assert!(is_remote_backend_url("https://dice-backend.onrender.com"));
        assert!(is_remote_backend_url("https://api.example.com:8443/v1"));
        assert!(!is_remote_backend_url("http://localhost:8000"));
        assert!(!is_remote_backend_url("http://127.0.0.1:8000"));
        assert!(!is_remote_backend_url("http://[::1]:8000"));
        assert!(!is_remote_backend_url(""));
    }
}
