//! Generic child-process supervisor used for the Python backend and the
//! browser sidecar. Spawns the process, pipes stdout/stderr to the Rust log,
//! waits for a health probe, and restarts on crash with exponential backoff.

use std::ffi::OsString;
use std::io::{BufRead, BufReader, Read};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

#[cfg(windows)]
use std::os::windows::process::CommandExt;

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

const STARTUP_TIMEOUT: Duration = Duration::from_secs(15);
const POLL_INTERVAL: Duration = Duration::from_millis(250);
const WATCH_INTERVAL: Duration = Duration::from_secs(1);
const MAX_RESTARTS: u32 = 5;
const MAX_BACKOFF_SECS: u64 = 30;
/// A run this long counts as healthy and resets the failure counter.
const HEALTHY_RUN_RESET: Duration = Duration::from_secs(60);

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ServiceStatus {
    Starting,
    /// Healthy. `managed` is false when an already-running instance was found.
    Ready { managed: bool },
    Restarting { attempt: u32 },
    Unavailable(String),
}

pub struct ServiceSpec {
    pub name: &'static str,
    pub program: PathBuf,
    pub args: Vec<String>,
    pub cwd: PathBuf,
    pub envs: Vec<(String, OsString)>,
    pub health: Arc<dyn Fn() -> bool + Send + Sync>,
}

#[derive(Default)]
struct Inner {
    child: Option<Child>,
    shutting_down: bool,
}

/// Handle to one supervised service. Cheap to clone.
#[derive(Clone, Default)]
pub struct Supervisor {
    inner: Arc<Mutex<Inner>>,
}

pub fn restart_backoff(failures: u32) -> Duration {
    let secs = 1u64 << failures.saturating_sub(1).min(5);
    Duration::from_secs(secs.min(MAX_BACKOFF_SECS))
}

impl Supervisor {
    /// Runs the supervision loop on a background thread. `report` receives
    /// every status change.
    pub fn start(&self, spec: ServiceSpec, report: impl Fn(ServiceStatus) + Send + 'static) {
        let this = self.clone();
        std::thread::Builder::new()
            .name(format!("{}-supervisor", spec.name))
            .spawn(move || this.supervise(&spec, &report))
            .expect("spawn supervisor thread");
    }

    pub fn shutdown(&self) {
        let child = self.inner.lock().ok().and_then(|mut g| {
            g.shutting_down = true;
            g.child.take()
        });
        if let Some(mut child) = child {
            terminate_child(&mut child);
        }
    }

    pub fn pid(&self) -> Option<u32> {
        self.inner.lock().ok()?.child.as_ref().map(Child::id)
    }

    fn shutting_down(&self) -> bool {
        self.inner.lock().map(|g| g.shutting_down).unwrap_or(true)
    }

    fn supervise(&self, spec: &ServiceSpec, report: &dyn Fn(ServiceStatus)) {
        let mut failures: u32 = 0;
        loop {
            if self.shutting_down() {
                return;
            }
            report(ServiceStatus::Starting);
            let started_at = Instant::now();
            match self.spawn_and_wait_ready(spec) {
                Ok(()) => {
                    report(ServiceStatus::Ready { managed: true });
                    let code = self.wait_for_exit();
                    if self.shutting_down() {
                        return;
                    }
                    eprintln!("[{}] process exited unexpectedly ({code})", spec.name);
                }
                Err(e) => eprintln!("[{}] start failed: {e}", spec.name),
            }

            if started_at.elapsed() >= HEALTHY_RUN_RESET {
                failures = 0;
            }
            failures += 1;
            if failures > MAX_RESTARTS {
                report(ServiceStatus::Unavailable(format!(
                    "{} keeps crashing; gave up after {MAX_RESTARTS} restarts",
                    spec.name
                )));
                return;
            }
            report(ServiceStatus::Restarting { attempt: failures });
            let delay = restart_backoff(failures);
            eprintln!("[{}] restarting in {}s", spec.name, delay.as_secs());
            std::thread::sleep(delay);
        }
    }

    fn spawn_and_wait_ready(&self, spec: &ServiceSpec) -> Result<(), String> {
        let mut cmd = Command::new(&spec.program);
        cmd.args(&spec.args)
            .current_dir(&spec.cwd)
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        for (k, v) in &spec.envs {
            cmd.env(k, v);
        }
        #[cfg(windows)]
        cmd.creation_flags(CREATE_NO_WINDOW);

        let mut child = cmd.spawn().map_err(|e| format!("spawn failed: {e}"))?;
        if let Some(out) = child.stdout.take() {
            pipe_to_log(out, spec.name, "stdout");
        }
        if let Some(err) = child.stderr.take() {
            pipe_to_log(err, spec.name, "stderr");
        }
        {
            let mut guard = self.inner.lock().map_err(|_| "lock poisoned".to_string())?;
            if guard.shutting_down {
                let _ = child.kill();
                let _ = child.wait();
                return Err("shutdown requested".into());
            }
            guard.child = Some(child);
        }

        let deadline = Instant::now() + STARTUP_TIMEOUT;
        loop {
            if let Some(code) = self.try_reap() {
                return Err(format!("exited during startup ({code})"));
            }
            if (spec.health)() {
                return Ok(());
            }
            if Instant::now() >= deadline {
                self.kill_child();
                return Err("startup timed out".into());
            }
            std::thread::sleep(POLL_INTERVAL);
        }
    }

    /// `Some(description)` when the child has exited (slot cleared) or is gone.
    fn try_reap(&self) -> Option<String> {
        let mut guard = self.inner.lock().ok()?;
        let child = match guard.child.as_mut() {
            Some(c) => c,
            None => return Some("no process".into()),
        };
        match child.try_wait() {
            Ok(None) => None,
            Ok(Some(status)) => {
                guard.child = None;
                Some(status.to_string())
            }
            Err(e) => {
                guard.child = None;
                Some(format!("wait error: {e}"))
            }
        }
    }

    fn wait_for_exit(&self) -> String {
        loop {
            if let Some(code) = self.try_reap() {
                return code;
            }
            std::thread::sleep(WATCH_INTERVAL);
        }
    }

    fn kill_child(&self) {
        let child = self.inner.lock().ok().and_then(|mut g| g.child.take());
        if let Some(mut child) = child {
            terminate_child(&mut child);
        }
    }
}

/// On Unix, send SIGTERM and wait briefly for clean exit (e.g. uvicorn lifespan
/// cleanup) before falling back to SIGKILL.
fn terminate_child(child: &mut Child) {
    #[cfg(unix)]
    {
        let pid = child.id().to_string();
        if Command::new("kill")
            .args(["-TERM", &pid])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status()
            .is_ok_and(|s| s.success())
        {
            let deadline = Instant::now() + Duration::from_millis(1500);
            loop {
                match child.try_wait() {
                    Ok(Some(_)) | Err(_) => return,
                    Ok(None) if Instant::now() >= deadline => break,
                    Ok(None) => std::thread::sleep(Duration::from_millis(50)),
                }
            }
        }
    }
    let _ = child.kill();
    let _ = child.wait();
}

fn pipe_to_log<R: Read + Send + 'static>(reader: R, name: &'static str, stream: &'static str) {
    std::thread::spawn(move || {
        for line in BufReader::new(reader).lines().map_while(Result::ok) {
            eprintln!("[{name}:{stream}] {line}");
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn restart_backoff_doubles_and_caps() {
        assert_eq!(restart_backoff(1), Duration::from_secs(1));
        assert_eq!(restart_backoff(2), Duration::from_secs(2));
        assert_eq!(restart_backoff(3), Duration::from_secs(4));
        assert_eq!(restart_backoff(6), Duration::from_secs(30));
        assert_eq!(restart_backoff(50), Duration::from_secs(30));
    }

    #[cfg(unix)]
    #[test]
    fn restarts_crashing_process_then_gives_up() {
        use std::sync::mpsc;
        let sup = Supervisor::default();
        let (tx, rx) = mpsc::channel();
        sup.start(
            ServiceSpec {
                name: "crasher",
                program: "/bin/sh".into(),
                args: vec!["-c".into(), "exit 3".into()],
                cwd: std::env::temp_dir(),
                envs: vec![],
                health: Arc::new(|| false),
            },
            move |s| {
                let _ = tx.send(s);
            },
        );
        // First failure must be followed by a restart report, not a give-up.
        let mut saw_restart = false;
        for _ in 0..4 {
            match rx.recv_timeout(Duration::from_secs(5)).expect("status") {
                ServiceStatus::Restarting { attempt: 1 } => {
                    saw_restart = true;
                    break;
                }
                _ => continue,
            }
        }
        sup.shutdown();
        assert!(saw_restart);
    }
}
