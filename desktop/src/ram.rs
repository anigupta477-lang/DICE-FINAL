//! RAM monitor: DICE app process tree, backend tree (uvicorn workers) and the
//! browser sidecar tree (Chromium). Only the needed pids are refreshed.

use std::collections::{HashMap, HashSet};
use sysinfo::{Pid, ProcessRefreshKind, ProcessesToUpdate, System};

const MB: f64 = 1024.0 * 1024.0;

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct RamSnapshot {
    pub app_mb: f64,
    pub backend_mb: Option<f64>,
    pub sidecar_mb: Option<f64>,
    /// Sum of the present categories.
    pub total_mb: f64,
    /// Highest `total_mb` seen so far.
    pub peak_mb: f64,
    /// First `total_mb` seen.
    pub baseline_mb: f64,
}

pub struct RamMonitor {
    sys: Option<System>,
    baseline: Option<f64>,
    peak: f64,
}

impl Default for RamMonitor {
    fn default() -> Self {
        Self::new()
    }
}

/// Process-tree memory of `root` in bytes, over `(pid, parent, bytes)` rows.
/// Pids in `exclude` (and their subtrees) are skipped. `None` if root absent.
pub(crate) fn tree_bytes(procs: &[(u32, Option<u32>, u64)], root: u32, exclude: &HashSet<u32>) -> Option<u64> {
    let mut mem: HashMap<u32, u64> = HashMap::new();
    let mut kids: HashMap<u32, Vec<u32>> = HashMap::new();
    for &(pid, ppid, bytes) in procs {
        mem.insert(pid, bytes);
        if let Some(p) = ppid {
            kids.entry(p).or_default().push(pid);
        }
    }
    if !mem.contains_key(&root) || exclude.contains(&root) {
        return None;
    }
    let mut seen = HashSet::new();
    let mut stack = vec![root];
    let mut total = 0u64;
    while let Some(pid) = stack.pop() {
        if exclude.contains(&pid) || !seen.insert(pid) {
            continue;
        }
        total += mem.get(&pid).copied().unwrap_or(0);
        if let Some(k) = kids.get(&pid) {
            stack.extend(k.iter().copied());
        }
    }
    Some(total)
}

/// Update baseline/peak and build the snapshot (pure).
pub(crate) fn aggregate(
    baseline: &mut Option<f64>,
    peak: &mut f64,
    app_mb: f64,
    backend_mb: Option<f64>,
    sidecar_mb: Option<f64>,
) -> RamSnapshot {
    let total_mb = app_mb + backend_mb.unwrap_or(0.0) + sidecar_mb.unwrap_or(0.0);
    let base = *baseline.get_or_insert(total_mb);
    *peak = peak.max(total_mb);
    RamSnapshot { app_mb, backend_mb, sidecar_mb, total_mb, peak_mb: *peak, baseline_mb: base }
}

impl RamMonitor {
    pub fn new() -> Self {
        Self { sys: System::new().ok(), baseline: None, peak: 0.0 }
    }

    /// Sample memory. The backend tree excludes the sidecar tree; the app tree
    /// excludes both (children spawned by the app are counted once).
    pub fn sample(&mut self, backend_pid: Option<u32>, sidecar_pid: Option<u32>) -> RamSnapshot {
        let app_pid = std::process::id();
        // Refresh the whole table (cheap, no cmd/exe) so descendants are found.
        let Some(sys) = self.sys.as_mut() else {
            return aggregate(&mut self.baseline, &mut self.peak, 0.0, None, None);
        };
        sys.refresh_processes_specifics(ProcessesToUpdate::All, true, ProcessRefreshKind::nothing().with_memory());
        let procs: Vec<(u32, Option<u32>, u64)> = sys
            .processes()
            .iter()
            .map(|(pid, p): (&Pid, _)| (pid.as_u32(), p.parent().map(Pid::as_u32), p.memory()))
            .collect();
        let side: HashSet<u32> = sidecar_pid.into_iter().collect();
        let both: HashSet<u32> = backend_pid.into_iter().chain(sidecar_pid).collect();
        let sidecar = sidecar_pid.and_then(|p| tree_bytes(&procs, p, &HashSet::new()));
        let backend = backend_pid.and_then(|p| tree_bytes(&procs, p, &side));
        let app = tree_bytes(&procs, app_pid, &both).unwrap_or(0);
        aggregate(
            &mut self.baseline,
            &mut self.peak,
            app as f64 / MB,
            backend.map(|b| b as f64 / MB),
            sidecar.map(|b| b as f64 / MB),
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn rows() -> Vec<(u32, Option<u32>, u64)> {
        vec![
            (100, Some(1), 120),
            (101, Some(100), 80),  // webview child of app
            (200, Some(100), 90),  // backend (spawned by app)
            (201, Some(200), 30),  // uvicorn worker
            (300, Some(200), 400), // sidecar under backend
            (301, Some(300), 50),  // chromium
            (999, Some(1), 7),
        ]
    }

    #[test]
    fn trees_exclude_nested_roots() {
        let r = rows();
        let side: HashSet<u32> = [300].into();
        let both: HashSet<u32> = [200, 300].into();
        assert_eq!(tree_bytes(&r, 300, &HashSet::new()), Some(450));
        assert_eq!(tree_bytes(&r, 200, &side), Some(120));
        assert_eq!(tree_bytes(&r, 100, &both), Some(200));
        assert_eq!(tree_bytes(&r, 555, &HashSet::new()), None);
        assert_eq!(tree_bytes(&r, 300, &side), None);
    }

    #[test]
    fn handles_cycles() {
        let r = vec![(1, Some(2), 5), (2, Some(1), 6)];
        assert_eq!(tree_bytes(&r, 1, &HashSet::new()), Some(11));
    }

    #[test]
    fn baseline_peak_total() {
        let (mut b, mut p) = (None, 0.0);
        let s1 = aggregate(&mut b, &mut p, 100.0, Some(50.0), None);
        assert_eq!((s1.total_mb, s1.baseline_mb, s1.peak_mb), (150.0, 150.0, 150.0));
        let s2 = aggregate(&mut b, &mut p, 100.0, Some(50.0), Some(200.0));
        assert_eq!((s2.total_mb, s2.baseline_mb, s2.peak_mb), (350.0, 150.0, 350.0));
        let s3 = aggregate(&mut b, &mut p, 60.0, None, None);
        assert_eq!((s3.total_mb, s3.baseline_mb, s3.peak_mb), (60.0, 150.0, 350.0));
        assert_eq!(s3.backend_mb, None);
    }

    #[test]
    fn sample_reports_nonzero_app() {
        let mut m = RamMonitor::new();
        assert!(m.sample(None, None).app_mb > 0.0);
    }
}
