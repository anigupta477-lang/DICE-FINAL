use serde::Serialize;
use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Mutex;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tauri::{AppHandle, Emitter, Manager, State};

#[cfg(windows)]
use std::os::windows::process::CommandExt;

pub const EVENT_SIDECAR_STATUS: &str = "dice://sidecar-status";
pub const SIDECAR_HOST: &str = "127.0.0.1";
pub const DEFAULT_SIDECAR_PORT: u16 = 8765;

const CONNECT_TIMEOUT: Duration = Duration::from_millis(500);
const STARTUP_TIMEOUT: Duration = Duration::from_secs(15);
const POLL_INTERVAL: Duration = Duration::from_millis(250);
#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x08000000;

static TOKEN_COUNTER: AtomicU64 = AtomicU64::new(1);

#[derive(Debug, Clone, Default, Serialize)]
pub struct SidecarStatusPayload {
    pub ready: bool,
    pub url: String,
    pub token: String,
    pub managed: bool,
    pub error: Option<String>,
}

#[derive(Default)]
struct SidecarInner {
    child: Option<Child>,
    status: SidecarStatusPayload,
}

#[derive(Default)]
pub struct SidecarState {
    inner: Mutex<SidecarInner>,
}

fn splitmix64(mut x: u64) -> u64 {
    x = x.wrapping_add(0x9E37_79B9_7F4A_7C15);
    x = (x ^ (x >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
    x = (x ^ (x >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
    x ^ (x >> 31)
}

pub(crate) fn generate_hex_token() -> String {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let pid = std::process::id() as u64;
    let seq = TOKEN_COUNTER.fetch_add(1, Ordering::Relaxed);
    let stack_var: u64 = 0;
    let stack_addr = (&stack_var as *const u64) as usize as u64;

    let s0 = splitmix64((nanos as u64) ^ pid.rotate_left(17) ^ seq);
    let s1 = splitmix64(((nanos >> 64) as u64) ^ stack_addr ^ s0);
    let s2 = splitmix64(s0.wrapping_add(s1) ^ seq.rotate_left(31));
    let s3 = splitmix64(s1 ^ s2.rotate_right(13) ^ pid);

    format!("{s0:016x}{s1:016x}{s2:016x}{s3:016x}")
}

pub(crate) fn resolve_sidecar_port() -> u16 {
    std::env::var("DICE_SIDECAR_PORT")
        .ok()
        .and_then(|v| v.trim().parse::<u16>().ok())
        .filter(|&p| p > 0)
        .unwrap_or(DEFAULT_SIDECAR_PORT)
}

pub(crate) fn is_sidecar_reachable_at(addr: SocketAddr) -> bool {
    let Ok(mut stream) = TcpStream::connect_timeout(&addr, CONNECT_TIMEOUT) else {
        return false;
    };
    let _ = stream.set_read_timeout(Some(CONNECT_TIMEOUT));
    let _ = stream.set_write_timeout(Some(CONNECT_TIMEOUT));

    let request = format!(
        "GET /health HTTP/1.1\r\nHost: {}:{}\r\nConnection: close\r\n\r\n",
        addr.ip(),
        addr.port()
    );
    if stream.write_all(request.as_bytes()).is_err() {
        return false;
    }

    let mut response = String::new();
    let _ = stream.read_to_string(&mut response);
    response.contains("dice-browser-sidecar")
}

fn venv_python(dir: &std::path::Path) -> PathBuf {
    if cfg!(windows) {
        dir.join(".venv").join("Scripts").join("python.exe")
    } else {
        dir.join(".venv").join("bin").join("python")
    }
}

pub(crate) fn resolve_sidecar_paths_from(start_dirs: &[PathBuf]) -> Option<(PathBuf, PathBuf, PathBuf)> {
    for start in start_dirs {
        for ancestor in start.ancestors() {
            let sidecar_dir = ancestor.join("sidecar");
            let entry_py = sidecar_dir.join("browser_sidecar.py");
            if !entry_py.is_file() {
                continue;
            }

            let backend_dir = ancestor.join("backend");
            if !backend_dir.join("research").join("browser.py").is_file() {
                continue;
            }

            let sidecar_python = venv_python(&sidecar_dir);
            if sidecar_python.is_file() {
                return Some((sidecar_dir, sidecar_python, backend_dir));
            }

            let backend_python = venv_python(&backend_dir);
            if backend_python.is_file() {
                return Some((sidecar_dir, backend_python, backend_dir));
            }
        }
    }
    None
}

pub fn resolve_sidecar_paths() -> Option<(PathBuf, PathBuf, PathBuf)> {
    let mut start_dirs = Vec::new();
    if let Ok(cwd) = std::env::current_dir() {
        start_dirs.push(cwd);
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(parent) = exe.parent() {
            start_dirs.push(parent.to_path_buf());
        }
    }
    resolve_sidecar_paths_from(&start_dirs)
}

fn update_and_emit_status(app: &AppHandle, status: SidecarStatusPayload) {
    if let Some(state) = app.try_state::<SidecarState>() {
        if let Ok(mut guard) = state.inner.lock() {
            guard.status = status.clone();
        }
    }
    let _ = app.emit(EVENT_SIDECAR_STATUS, status);
}

pub fn start_sidecar_if_needed(app: AppHandle) {
    std::thread::spawn(move || {
        let port = resolve_sidecar_port();
        let url = format!("http://{SIDECAR_HOST}:{port}");
        let addr = SocketAddr::from(([127, 0, 0, 1], port));

        if is_sidecar_reachable_at(addr) {
            let token = std::env::var("DICE_SIDECAR_TOKEN").unwrap_or_default();
            update_and_emit_status(
                &app,
                SidecarStatusPayload {
                    ready: true,
                    url,
                    token,
                    managed: false,
                    error: None,
                },
            );
            return;
        }

        let Some((sidecar_dir, python_exe, backend_dir)) = resolve_sidecar_paths() else {
            update_and_emit_status(
                &app,
                SidecarStatusPayload {
                    ready: false,
                    url,
                    token: String::new(),
                    managed: false,
                    error: Some("Browser sidecar unavailable: Python virtual environment not found".into()),
                },
            );
            return;
        };

        let token = std::env::var("DICE_SIDECAR_TOKEN")
            .ok()
            .filter(|t| !t.trim().is_empty())
            .unwrap_or_else(generate_hex_token);

        let pythonpath = match std::env::var_os("PYTHONPATH") {
            Some(existing) if !existing.is_empty() => {
                let mut paths = vec![backend_dir.clone()];
                paths.extend(std::env::split_paths(&existing));
                std::env::join_paths(paths).unwrap_or_else(|_| backend_dir.clone().into_os_string())
            }
            _ => backend_dir.clone().into_os_string(),
        };

        let mut cmd = Command::new(&python_exe);
        cmd.args([
            "-m",
            "uvicorn",
            "browser_sidecar:app",
            "--host",
            SIDECAR_HOST,
            "--port",
            &port.to_string(),
        ])
        .current_dir(&sidecar_dir)
        .env("DICE_SIDECAR_TOKEN", &token)
        .env("DICE_SIDECAR_PORT", port.to_string())
        .env("PYTHONPATH", pythonpath)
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
                    SidecarStatusPayload {
                        ready: false,
                        url,
                        token: String::new(),
                        managed: false,
                        error: Some("Browser sidecar unavailable: failed to start local service".into()),
                    },
                );
                return;
            }
        };

        if let Some(state) = app.try_state::<SidecarState>() {
            if let Ok(mut guard) = state.inner.lock() {
                guard.child = Some(child);
            }
        }

        let deadline = Instant::now() + STARTUP_TIMEOUT;
        loop {
            let mut exited_early = false;
            if let Some(state) = app.try_state::<SidecarState>() {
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
                    SidecarStatusPayload {
                        ready: false,
                        url,
                        token: String::new(),
                        managed: false,
                        error: Some("Browser sidecar unavailable: failed to start local service".into()),
                    },
                );
                return;
            }

            if is_sidecar_reachable_at(addr) {
                update_and_emit_status(
                    &app,
                    SidecarStatusPayload {
                        ready: true,
                        url,
                        token,
                        managed: true,
                        error: None,
                    },
                );
                return;
            }

            if Instant::now() >= deadline {
                shutdown_sidecar(&app);
                update_and_emit_status(
                    &app,
                    SidecarStatusPayload {
                        ready: false,
                        url,
                        token: String::new(),
                        managed: false,
                        error: Some("Browser sidecar unavailable: failed to start local service".into()),
                    },
                );
                return;
            }

            std::thread::sleep(POLL_INTERVAL);
        }
    });
}

pub fn shutdown_sidecar(app: &AppHandle) {
    let Some(state) = app.try_state::<SidecarState>() else {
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
pub fn get_sidecar_status(state: State<'_, SidecarState>) -> SidecarStatusPayload {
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
    fn generate_hex_token_is_64_hex_chars_and_unique() {
        let t1 = generate_hex_token();
        let t2 = generate_hex_token();
        assert_eq!(t1.len(), 64);
        assert_eq!(t2.len(), 64);
        assert!(t1.chars().all(|c| c.is_ascii_hexdigit()));
        assert_ne!(t1, t2);
    }

    #[test]
    fn is_sidecar_reachable_detects_dice_browser_sidecar_response() {
        let listener = TcpListener::bind("127.0.0.1:0").expect("bind test listener");
        let addr = listener.local_addr().expect("listener addr");

        let handle = std::thread::spawn(move || {
            if let Ok((mut stream, _)) = listener.accept() {
                let mut buf = [0u8; 512];
                let _ = stream.read(&mut buf);
                let body = r#"{"status":"healthy","service":"dice-browser-sidecar","browserActive":false}"#;
                let resp = format!(
                    "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                    body.len(),
                    body
                );
                let _ = stream.write_all(resp.as_bytes());
            }
        });

        assert!(is_sidecar_reachable_at(addr));
        let _ = handle.join();
    }

    #[test]
    fn is_sidecar_reachable_rejects_unrelated_service() {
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

        assert!(!is_sidecar_reachable_at(addr));
        let _ = handle.join();
    }

    #[test]
    fn resolve_sidecar_paths_finds_sidecar_and_backend_venv() {
        let unique = format!(
            "dice_test_sidecar_{}_{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        );
        let root = std::env::temp_dir().join(unique);
        let nested = root.join("src-tauri").join("target").join("debug");
        let sidecar_dir = root.join("sidecar");
        let entry_py = sidecar_dir.join("browser_sidecar.py");
        let backend_dir = root.join("backend");
        let browser_py = backend_dir.join("research").join("browser.py");
        let python_exe = venv_python(&backend_dir);

        fs::create_dir_all(&nested).unwrap();
        fs::create_dir_all(entry_py.parent().unwrap()).unwrap();
        fs::create_dir_all(browser_py.parent().unwrap()).unwrap();
        fs::create_dir_all(python_exe.parent().unwrap()).unwrap();
        fs::write(&entry_py, "# sidecar").unwrap();
        fs::write(&browser_py, "# browser").unwrap();
        fs::write(&python_exe, "").unwrap();

        let resolved = resolve_sidecar_paths_from(&[nested]);
        assert_eq!(resolved, Some((sidecar_dir, python_exe, backend_dir)));

        let _ = fs::remove_dir_all(&root);
    }
}
