//! Locates and describes the two local Python services DICE supervises:
//! the FastAPI research backend and the Playwright browser sidecar.

use crate::supervisor::ServiceSpec;
use std::ffi::OsString;
use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;

pub const BACKEND_PORT: u16 = 8000;
pub const DEFAULT_SIDECAR_PORT: u16 = 8765;
const CONNECT_TIMEOUT: Duration = Duration::from_millis(500);

/// GET /health over a raw socket and check the body names the expected service.
pub fn probe_health(addr: SocketAddr, marker: &str) -> bool {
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
    let status_ok = response.lines().next().is_some_and(|line| {
        let mut parts = line.split_whitespace();
        matches!((parts.next(), parts.next()), (Some(ver), Some("200")) if ver.starts_with("HTTP/"))
    });
    status_ok && response.contains(marker)
}

pub fn backend_addr() -> SocketAddr {
    SocketAddr::from(([127, 0, 0, 1], BACKEND_PORT))
}

pub fn backend_ws_url() -> String {
    std::env::var("DICE_BACKEND_WS_URL")
        .unwrap_or_else(|_| format!("ws://127.0.0.1:{BACKEND_PORT}/ws/research"))
}

pub fn sidecar_port() -> u16 {
    std::env::var("DICE_SIDECAR_PORT")
        .ok()
        .and_then(|v| v.trim().parse::<u16>().ok())
        .filter(|&p| p > 0)
        .unwrap_or(DEFAULT_SIDECAR_PORT)
}

pub fn sidecar_addr() -> SocketAddr {
    SocketAddr::from(([127, 0, 0, 1], sidecar_port()))
}

/// 64 hex chars from the OS CSPRNG (via uuid v4).
pub fn generate_token() -> String {
    format!(
        "{}{}",
        uuid::Uuid::new_v4().simple(),
        uuid::Uuid::new_v4().simple()
    )
}

fn venv_python(dir: &Path) -> PathBuf {
    if cfg!(windows) {
        dir.join(".venv").join("Scripts").join("python.exe")
    } else {
        dir.join(".venv").join("bin").join("python")
    }
}

fn start_dirs() -> Vec<PathBuf> {
    let mut dirs = Vec::new();
    if let Ok(cwd) = std::env::current_dir() {
        dirs.push(cwd);
    }
    if let Some(parent) = std::env::current_exe().ok().and_then(|e| e.parent().map(Path::to_path_buf)) {
        dirs.push(parent);
    }
    dirs
}

/// Returns `(backend_dir, python)` for the first ancestor holding `backend/app/main.py`
/// with a `.venv`.
pub fn resolve_backend_paths_from(start_dirs: &[PathBuf]) -> Option<(PathBuf, PathBuf)> {
    start_dirs.iter().flat_map(|s| s.ancestors()).find_map(|ancestor| {
        let backend_dir = ancestor.join("backend");
        if !backend_dir.join("app").join("main.py").is_file() {
            return None;
        }
        let python = venv_python(&backend_dir);
        python.is_file().then_some((backend_dir, python))
    })
}

/// Returns `(sidecar_dir, python, backend_dir)`; prefers the sidecar's own venv.
pub fn resolve_sidecar_paths_from(start_dirs: &[PathBuf]) -> Option<(PathBuf, PathBuf, PathBuf)> {
    start_dirs.iter().flat_map(|s| s.ancestors()).find_map(|ancestor| {
        let sidecar_dir = ancestor.join("sidecar");
        let backend_dir = ancestor.join("backend");
        if !sidecar_dir.join("browser_sidecar.py").is_file()
            || !backend_dir.join("research").join("browser.py").is_file()
        {
            return None;
        }
        [venv_python(&sidecar_dir), venv_python(&backend_dir)]
            .into_iter()
            .find(|p| p.is_file())
            .map(|python| (sidecar_dir.clone(), python, backend_dir.clone()))
    })
}

fn backend_spec_for(dir: PathBuf, python: PathBuf, playwright: bool) -> ServiceSpec {
    let envs = if playwright {
        vec![]
    } else {
        vec![("DICE_BROWSER_MODE".to_string(), OsString::from("remote"))]
    };
    ServiceSpec {
        name: "dice-backend",
        program: python,
        args: ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port"]
            .into_iter()
            .map(String::from)
            .chain([BACKEND_PORT.to_string()])
            .collect(),
        cwd: dir,
        envs,
        health: Arc::new(|| probe_health(backend_addr(), "dice-backend")),
    }
}

pub fn backend_spec() -> Option<ServiceSpec> {
    let (backend_dir, python) = resolve_backend_paths_from(&start_dirs())?;
    Some(backend_spec_for(backend_dir, python, crate::browser::use_playwright_sidecar()))
}

pub fn sidecar_spec(token: &str) -> Option<ServiceSpec> {
    let (sidecar_dir, python, backend_dir) = resolve_sidecar_paths_from(&start_dirs())?;
    let port = sidecar_port();
    let pythonpath = match std::env::var_os("PYTHONPATH") {
        Some(existing) if !existing.is_empty() => {
            let mut paths = vec![backend_dir.clone()];
            paths.extend(std::env::split_paths(&existing));
            std::env::join_paths(paths).unwrap_or_else(|_| backend_dir.clone().into_os_string())
        }
        _ => backend_dir.into_os_string(),
    };
    Some(ServiceSpec {
        name: "dice-sidecar",
        program: python,
        args: ["-m", "uvicorn", "browser_sidecar:app", "--host", "127.0.0.1", "--port"]
            .into_iter()
            .map(String::from)
            .chain([port.to_string()])
            .collect(),
        cwd: sidecar_dir,
        envs: vec![
            ("DICE_SIDECAR_TOKEN".into(), OsString::from(token)),
            ("DICE_SIDECAR_PORT".into(), OsString::from(port.to_string())),
            ("PYTHONPATH".into(), pythonpath),
        ],
        health: Arc::new(|| probe_health(sidecar_addr(), "dice-browser-sidecar")),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::net::TcpListener;

    fn serve_once_status(status: &'static str, body: &'static str) -> SocketAddr {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let addr = listener.local_addr().unwrap();
        std::thread::spawn(move || {
            if let Ok((mut s, _)) = listener.accept() {
                let mut buf = [0u8; 512];
                let _ = s.read(&mut buf);
                let _ = write!(s, "{status}\r\nContent-Length: {}\r\n\r\n{body}", body.len());
            }
        });
        addr
    }

    fn serve_once(body: &'static str) -> SocketAddr {
        serve_once_status("HTTP/1.1 200 OK", body)
    }

    #[test]
    fn probe_health_requires_200_and_marker() {
        assert!(probe_health(serve_once(r#"{"service":"dice-backend"}"#), "dice-backend"));
        assert!(probe_health(
            serve_once_status("HTTP/1.0 200 OK", r#"{"service":"dice-backend"}"#),
            "dice-backend"
        ));
        assert!(!probe_health(serve_once(r#"{"service":"other"}"#), "dice-backend"));
        assert!(!probe_health(
            serve_once_status("HTTP/1.1 503 Service Unavailable", r#"{"service":"dice-backend"}"#),
            "dice-backend"
        ));
    }

    #[test]
    fn token_is_64_hex_and_unique() {
        let (a, b) = (generate_token(), generate_token());
        assert_eq!(a.len(), 64);
        assert!(a.chars().all(|c| c.is_ascii_hexdigit()));
        assert_ne!(a, b);
    }

    #[test]
    fn resolves_backend_and_sidecar_from_nested_dir() {
        let root = std::env::temp_dir().join(format!("dice-paths-{}", generate_token()));
        let py = if cfg!(windows) { ".venv/Scripts/python.exe" } else { ".venv/bin/python" };
        for f in ["backend/app/main.py", "backend/research/browser.py", "sidecar/browser_sidecar.py"] {
            let p = root.join(f);
            fs::create_dir_all(p.parent().unwrap()).unwrap();
            fs::write(p, "").unwrap();
        }
        let bp = root.join("backend").join(py);
        fs::create_dir_all(bp.parent().unwrap()).unwrap();
        fs::write(&bp, "").unwrap();
        let nested = root.join("desktop/target/debug");
        fs::create_dir_all(&nested).unwrap();

        let (bdir, bpy) = resolve_backend_paths_from(&[nested.clone()]).unwrap();
        assert_eq!(bdir, root.join("backend"));
        assert_eq!(bpy, bp);
        let (sdir, spy, _) = resolve_sidecar_paths_from(&[nested]).unwrap();
        assert_eq!(sdir, root.join("sidecar"));
        assert_eq!(spy, bp, "falls back to backend venv");
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn backend_spec_sets_remote_browser_mode_by_default() {
        let default_spec = backend_spec_for(PathBuf::from("backend"), PathBuf::from("python"), false);
        assert!(default_spec
            .envs
            .contains(&("DICE_BROWSER_MODE".to_string(), OsString::from("remote"))));
        let pw_spec = backend_spec_for(PathBuf::from("backend"), PathBuf::from("python"), true);
        assert!(pw_spec.envs.is_empty());
    }
}
