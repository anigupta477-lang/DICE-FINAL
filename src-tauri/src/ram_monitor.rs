use crate::backend::managed_backend_pid;
use serde::Serialize;
use std::collections::{HashMap, HashSet, VecDeque};
use std::sync::Mutex;
use sysinfo::{ProcessesToUpdate, System};
use tauri::{AppHandle, State};

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct RamCategoryStats {
    pub current: Option<u64>,
    pub baseline: Option<u64>,
    pub peak: Option<u64>,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct RamSnapshot {
    pub desktop_app: RamCategoryStats,
    pub backend: RamCategoryStats,
    pub playwright_chromium: RamCategoryStats,
    pub system_total_bytes: u64,
}

#[derive(Debug, Clone)]
pub(crate) struct ProcInfo {
    pub pid: u32,
    pub parent_pid: Option<u32>,
    pub name: String,
    pub exe: String,
    pub cmd: String,
    pub memory_bytes: u64,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct ClassifiedMemory {
    pub desktop_app: Option<u64>,
    pub backend: Option<u64>,
    pub playwright_chromium: Option<u64>,
}

#[derive(Debug, Default)]
struct CategoryTracker {
    baseline: Option<u64>,
    peak: Option<u64>,
}

impl CategoryTracker {
    fn update(&mut self, current: Option<u64>) -> RamCategoryStats {
        if let Some(val) = current {
            if self.baseline.is_none() {
                self.baseline = Some(val);
            }
            self.peak = Some(self.peak.map_or(val, |p| p.max(val)));
        }
        RamCategoryStats {
            current,
            baseline: self.baseline,
            peak: self.peak,
        }
    }
}

#[derive(Debug, Default)]
struct SessionTracker {
    system: Option<System>,
    desktop_app: CategoryTracker,
    backend: CategoryTracker,
    playwright_chromium: CategoryTracker,
}

#[derive(Default)]
pub struct RamMonitorState {
    inner: Mutex<SessionTracker>,
}

impl RamMonitorState {
    fn record_snapshot(
        &self,
        classified: ClassifiedMemory,
        system_total_bytes: u64,
    ) -> RamSnapshot {
        let mut guard = self.inner.lock().expect("ram monitor mutex poisoned");
        RamSnapshot {
            desktop_app: guard.desktop_app.update(classified.desktop_app),
            backend: guard.backend.update(classified.backend),
            playwright_chromium: guard
                .playwright_chromium
                .update(classified.playwright_chromium),
            system_total_bytes,
        }
    }
}

fn is_chromium_process(proc: &ProcInfo) -> bool {
    let haystacks = [
        proc.name.to_ascii_lowercase(),
        proc.exe.to_ascii_lowercase(),
        proc.cmd.to_ascii_lowercase(),
    ];
    let needles = [
        "chrome-headless-shell",
        "headless_shell",
        "chromium",
        "chrome",
    ];
    haystacks
        .iter()
        .any(|h| needles.iter().any(|n| h.contains(n)))
}

pub(crate) fn classify_processes(
    procs: &[ProcInfo],
    desktop_pid: u32,
    backend_pid: Option<u32>,
) -> ClassifiedMemory {
    let mut by_pid: HashMap<u32, &ProcInfo> = HashMap::with_capacity(procs.len());
    let mut children: HashMap<u32, Vec<u32>> = HashMap::new();

    for p in procs {
        by_pid.insert(p.pid, p);
        if let Some(ppid) = p.parent_pid {
            children.entry(ppid).or_default().push(p.pid);
        }
    }

    let mut backend_pids: HashSet<u32> = HashSet::new();
    let mut chromium_pids: HashSet<u32> = HashSet::new();

    if let Some(bpid) = backend_pid {
        if by_pid.contains_key(&bpid) {
            let mut queue: VecDeque<(u32, bool)> = VecDeque::new();
            let mut visited: HashSet<u32> = HashSet::new();
            queue.push_back((bpid, false));

            while let Some((pid, in_chromium_subtree)) = queue.pop_front() {
                if !visited.insert(pid) {
                    continue;
                }
                let Some(proc_info) = by_pid.get(&pid) else {
                    continue;
                };
                let is_chromium = in_chromium_subtree || is_chromium_process(proc_info);
                if is_chromium {
                    chromium_pids.insert(pid);
                } else {
                    backend_pids.insert(pid);
                }
                if let Some(kids) = children.get(&pid) {
                    for &kid in kids {
                        queue.push_back((kid, is_chromium));
                    }
                }
            }
        }
    }

    let backend = if backend_pids.is_empty() {
        None
    } else {
        Some(
            backend_pids
                .iter()
                .filter_map(|pid| by_pid.get(pid).map(|p| p.memory_bytes))
                .sum(),
        )
    };

    let playwright_chromium = if chromium_pids.is_empty() {
        None
    } else {
        Some(
            chromium_pids
                .iter()
                .filter_map(|pid| by_pid.get(pid).map(|p| p.memory_bytes))
                .sum(),
        )
    };

    let desktop_app = if by_pid.contains_key(&desktop_pid) {
        let mut desktop_pids: HashSet<u32> = HashSet::new();
        let mut queue: VecDeque<u32> = VecDeque::new();
        queue.push_back(desktop_pid);

        while let Some(pid) = queue.pop_front() {
            if Some(pid) == backend_pid || !desktop_pids.insert(pid) {
                continue;
            }
            if let Some(kids) = children.get(&pid) {
                for &kid in kids {
                    if Some(kid) != backend_pid {
                        queue.push_back(kid);
                    }
                }
            }
        }

        Some(
            desktop_pids
                .iter()
                .filter_map(|pid| by_pid.get(pid).map(|p| p.memory_bytes))
                .sum(),
        )
    } else {
        None
    };

    ClassifiedMemory {
        desktop_app,
        backend,
        playwright_chromium,
    }
}

#[tauri::command]
pub fn get_ram_snapshot(app: AppHandle, state: State<'_, RamMonitorState>) -> RamSnapshot {
    let backend_pid = managed_backend_pid(&app);
    let desktop_pid = std::process::id();

    let (procs, total_memory) = {
        let mut guard = state.inner.lock().expect("ram monitor mutex poisoned");
        let sys = guard.system.get_or_insert_with(System::new);
        sys.refresh_memory();
        sys.refresh_processes(ProcessesToUpdate::All, true);

        let procs: Vec<ProcInfo> = sys
            .processes()
            .iter()
            .map(|(pid, proc_)| ProcInfo {
                pid: pid.as_u32(),
                parent_pid: proc_.parent().map(|p| p.as_u32()),
                name: proc_.name().to_string_lossy().into_owned(),
                exe: proc_
                    .exe()
                    .map(|p| p.to_string_lossy().into_owned())
                    .unwrap_or_default(),
                cmd: proc_
                    .cmd()
                    .iter()
                    .map(|s| s.to_string_lossy())
                    .collect::<Vec<_>>()
                    .join(" "),
                memory_bytes: proc_.memory(),
            })
            .collect();

        (procs, sys.total_memory())
    };

    let classified = classify_processes(&procs, desktop_pid, backend_pid);
    state.record_snapshot(classified, total_memory)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn proc_item(
        pid: u32,
        parent_pid: Option<u32>,
        name: &str,
        cmd: &str,
        memory_bytes: u64,
    ) -> ProcInfo {
        ProcInfo {
            pid,
            parent_pid,
            name: name.to_string(),
            exe: String::new(),
            cmd: cmd.to_string(),
            memory_bytes,
        }
    }

    #[test]
    fn classifies_desktop_webview_backend_and_chromium_trees() {
        let procs = vec![
            proc_item(100, Some(1), "dice", "dice", 120_000),
            proc_item(101, Some(100), "WebKitWebProcess", "WebKitWebProcess", 80_000),
            proc_item(200, Some(100), "python", "uvicorn app.main:app", 90_000),
            proc_item(201, Some(200), "python", "worker", 30_000),
            proc_item(
                300,
                Some(200),
                "chrome-headless-shell",
                "/ms-playwright/chromium/chrome-headless-shell",
                200_000,
            ),
            proc_item(301, Some(300), "chrome-headless-shell", "--type=renderer", 150_000),
        ];

        let classified = classify_processes(&procs, 100, Some(200));
        assert_eq!(classified.desktop_app, Some(200_000));
        assert_eq!(classified.backend, Some(120_000));
        assert_eq!(classified.playwright_chromium, Some(350_000));
    }

    #[test]
    fn reports_none_when_backend_is_unmanaged_or_missing() {
        let procs = vec![
            proc_item(100, Some(1), "dice", "dice", 120_000),
            proc_item(101, Some(100), "msedgewebview2.exe", "webview2", 60_000),
        ];

        let classified = classify_processes(&procs, 100, None);
        assert_eq!(classified.desktop_app, Some(180_000));
        assert_eq!(classified.backend, None);
        assert_eq!(classified.playwright_chromium, None);
    }

    #[test]
    fn tracks_session_baseline_peak_and_current() {
        let state = RamMonitorState::default();

        let snap1 = state.record_snapshot(
            ClassifiedMemory {
                desktop_app: Some(100),
                backend: Some(200),
                playwright_chromium: None,
            },
            1_000_000,
        );
        assert_eq!(
            snap1.desktop_app,
            RamCategoryStats {
                current: Some(100),
                baseline: Some(100),
                peak: Some(100),
            }
        );
        assert_eq!(
            snap1.playwright_chromium,
            RamCategoryStats {
                current: None,
                baseline: None,
                peak: None,
            }
        );

        let snap2 = state.record_snapshot(
            ClassifiedMemory {
                desktop_app: Some(150),
                backend: None,
                playwright_chromium: Some(300),
            },
            1_000_000,
        );
        assert_eq!(
            snap2.desktop_app,
            RamCategoryStats {
                current: Some(150),
                baseline: Some(100),
                peak: Some(150),
            }
        );
        assert_eq!(
            snap2.backend,
            RamCategoryStats {
                current: None,
                baseline: Some(200),
                peak: Some(200),
            }
        );
        assert_eq!(
            snap2.playwright_chromium,
            RamCategoryStats {
                current: Some(300),
                baseline: Some(300),
                peak: Some(300),
            }
        );
    }
}
