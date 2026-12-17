//! Native Linux telemetry readers and control helpers for Task Manager.

use std::cmp::Ordering;
use std::collections::{HashMap, HashSet};
use std::ffi::CString;
use std::fs;
use std::net::Ipv4Addr;
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use serde::Serialize;

use crate::config::theme::parse_hex_rgb_f64;

fn is_whole_disk(name: &str) -> bool {
    if let Some(rest) = name.strip_prefix("nvme") {
        // nvme0n1 (no `p<digit>`)
        if let Some((ctrl, ns)) = rest.split_once('n') {
            return !ctrl.is_empty()
                && ctrl.bytes().all(|b| b.is_ascii_digit())
                && !ns.is_empty()
                && ns.bytes().all(|b| b.is_ascii_digit());
        }
        return false;
    }
    if let Some(rest) = name.strip_prefix("mmcblk") {
        return !rest.is_empty() && rest.bytes().all(|b| b.is_ascii_digit());
    }
    for prefix in ["xvd", "sd", "vd", "hd"] {
        if let Some(rest) = name.strip_prefix(prefix) {
            return !rest.is_empty() && rest.bytes().all(|b| b.is_ascii_lowercase());
        }
    }
    false
}

fn state_label(state: char) -> &'static str {
    match state {
        'R' => "Running",
        'S' => "Sleeping",
        'D' => "Disk sleep",
        'Z' => "Zombie",
        'T' => "Suspended",
        't' => "Tracing",
        'I' => "Idle",
        _ => "Active",
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ProcessCategory {
    All,
    Apps,
    Background,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ProcessSort {
    Name,
    Category,
    Status,
    Cpu,
    Memory,
    Threads,
    Pid,
}

#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct ProcessRow {
    pub pid: i32,
    pub name: String,
    pub state: char,
    pub state_label: String,
    pub is_app: bool,
    pub cpu_percent: f64,
    pub memory_mib: f64,
    pub memory_percent: f64,
    pub threads: u32,
    pub cmdline: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct CpuSnapshot {
    pub cpu_percent: f64,
    pub per_core: Vec<f64>,
    pub core_count: usize,
    pub model_name: String,
    pub clock_ghz: Option<f64>,
    pub base_ghz: Option<f64>,
    pub temperature_c: Option<f64>,
    pub load: [String; 3],
    pub running_threads: String,
    pub open_files: Option<String>,
    pub uptime_seconds: f64,
    pub uptime_text: String,
    pub cache_size: Option<String>,
    pub virtualization: Option<String>,
    #[serde(skip_serializing)]
    pub raw_totals: HashMap<String, (u64, u64)>,
    pub total_jiffies: u64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum OvercommitPolicy {
    Heuristic,
    Always,
    Strict,
}

#[derive(Debug, Clone, Serialize)]
pub struct MemorySnapshot {
    pub total_kb: u64,
    pub used_kb: u64,
    pub available_kb: u64,
    pub cached_kb: u64,
    pub buffers_kb: u64,
    pub free_kb: u64,
    pub total_gib: f64,
    pub used_gib: f64,
    pub available_gib: f64,
    pub cached_gib: f64,
    pub buffers_gib: f64,
    pub free_gib: f64,
    pub swap_total_gib: f64,
    pub swap_used_gib: f64,
    pub committed_gib: f64,
    pub commit_limit_gib: f64,
    #[serde(skip_serializing)]
    pub overcommit_policy: Option<OvercommitPolicy>,
    pub dirty_mib: f64,
    pub memory_percent: f64,
    pub swap_percent: Option<f64>,
}

#[derive(Debug, Clone, Serialize)]
pub struct DiskSnapshot {
    pub devices: Vec<String>,
    pub active_percent: f64,
    pub read_mib_s: f64,
    pub write_mib_s: f64,
    pub read_kib_s: f64,
    pub write_kib_s: f64,
    pub total_gib: f64,
    pub used_gib: f64,
    pub free_gib: f64,
    pub used_percent: f64,
    pub sectors_read: u64,
    pub sectors_written: u64,
    pub ms_io: u64,
    pub timestamp_us: i64,
}

#[derive(Debug, Clone, Serialize)]
pub struct NetworkSnapshot {
    pub interface: String,
    pub interfaces: Vec<String>,
    pub ipv4: Option<String>,
    pub rx_kib_s: f64,
    pub tx_kib_s: f64,
    pub rx_mbps: f64,
    pub tx_mbps: f64,
    pub total_rx_gib: f64,
    pub total_tx_gib: f64,
    pub rx_bytes: u64,
    pub tx_bytes: u64,
    pub timestamp_us: i64,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct ServiceEntry {
    pub unit: String,
    pub load: String,
    pub active: String,
    pub sub: String,
    pub description: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct StartupEntry {
    pub name: String,
    pub command: String,
    pub source: String,
    pub enabled: bool,
}

#[derive(Debug, Serialize)]
pub struct DumpPayload {
    pub cpu: CpuSnapshot,
    pub memory: MemorySnapshot,
    pub disk: DiskSnapshot,
    pub network: NetworkSnapshot,
    pub process_count: usize,
    pub top_processes: Vec<ProcessRow>,
}

fn round_1(v: f64) -> f64 {
    (v * 10.0).round() / 10.0
}

fn round_2(v: f64) -> f64 {
    (v * 100.0).round() / 100.0
}

fn monotonic_now_us() -> i64 {
    let mut ts = libc::timespec {
        tv_sec: 0,
        tv_nsec: 0,
    };
    let rc = unsafe { libc::clock_gettime(libc::CLOCK_MONOTONIC, &mut ts) };
    if rc == 0 {
        ts.tv_sec
            .saturating_mul(1_000_000)
            .saturating_add(ts.tv_nsec / 1000)
    } else {
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_micros() as i64)
            .unwrap_or(0)
    }
}

/// Return Windows 11-style translucent heatmap shading for a `[0, 1]` resource fraction.
pub fn heatmap_rgba(primary_hex: &str, fraction: f64) -> String {
    let clamped = if fraction.is_finite() {
        fraction.clamp(0.0, 1.0)
    } else {
        0.0
    };
    let (pr, pg, pb) = parse_hex_rgb_f64(primary_hex)
        .map(|(r, g, b)| (r * 255.0, g * 255.0, b * 255.0))
        .unwrap_or((137.0, 180.0, 250.0));

    let (r, g, b) = if clamped > 0.78 {
        let (wr, wg, wb) = if clamped < 0.90 {
            (245.0, 158.0, 11.0)
        } else {
            (239.0, 68.0, 68.0)
        };
        let t = (clamped - 0.78) / 0.22;
        (
            (pr + (wr - pr) * t).round() as u8,
            (pg + (wg - pg) * t).round() as u8,
            (pb + (wb - pb) * t).round() as u8,
        )
    } else {
        (pr.round() as u8, pg.round() as u8, pb.round() as u8)
    };
    let alpha = 0.08 + 0.34 * clamped;
    format!("rgba({r}, {g}, {b}, {alpha:.3})")
}

/// Bucket a `[0, 1]` usage fraction into CSS heatmap tier `0..=5`.
pub fn heatmap_tier(fraction: f64) -> u8 {
    let clamped = if fraction.is_finite() {
        fraction.clamp(0.0, 1.0)
    } else {
        0.0
    };
    if clamped < 0.02 {
        0
    } else if clamped < 0.12 {
        1
    } else if clamped < 0.30 {
        2
    } else if clamped < 0.55 {
        3
    } else if clamped < 0.80 {
        4
    } else {
        5
    }
}

/// Format elapsed seconds as `H:MM:SS` or `D:HH:MM:SS`.
pub fn format_uptime(seconds: f64) -> String {
    let total = if seconds.is_finite() && seconds > 0.0 {
        seconds as u64
    } else {
        0
    };
    let days = total / 86_400;
    let rem = total % 86_400;
    let hours = rem / 3600;
    let rem = rem % 3600;
    let minutes = rem / 60;
    let secs = rem % 60;
    if days > 0 {
        format!("{days}:{hours:02}:{minutes:02}:{secs:02}")
    } else {
        format!("{hours}:{minutes:02}:{secs:02}")
    }
}

/// Format throughput in KiB/s as compact KiB/s or MiB/s.
pub fn format_rate_kib(kib_per_sec: f64) -> String {
    let val = if kib_per_sec.is_finite() && kib_per_sec > 0.0 {
        kib_per_sec
    } else {
        0.0
    };
    if val >= 1024.0 {
        let mib = val / 1024.0;
        if mib >= 100.0 {
            format!("{mib:.0} MiB/s")
        } else {
            format!("{mib:.1} MiB/s")
        }
    } else if val >= 10.0 {
        format!("{val:.0} KiB/s")
    } else {
        format!("{val:.1} KiB/s")
    }
}

/// Round a dynamic throughput ceiling (in KiB/s) up to clean human-readable axis ticks.
pub fn nice_axis_ceil_kib(peak_kib_s: f64) -> f64 {
    let steps: &[f64] = &[
        100.0,
        250.0,
        500.0,
        1024.0,
        2048.0,
        5120.0,
        10_240.0,
        25_600.0,
        51_200.0,
        102_400.0,
        256_000.0,
        512_000.0,
        1_048_576.0,
        2_097_152.0,
        5_242_880.0,
    ];
    let target = if peak_kib_s.is_finite() && peak_kib_s > 0.0 {
        peak_kib_s * 1.15
    } else {
        100.0
    };
    for &step in steps {
        if target <= step {
            return step;
        }
    }
    (target / 1_048_576.0).ceil() * 1_048_576.0
}

fn read_millidegrees(path: &Path) -> Option<f64> {
    let raw = fs::read_to_string(path).ok()?;
    let milli = raw.trim().parse::<i64>().ok()?;
    let c = (milli as f64) / 1000.0;
    (0.0..=120.0).contains(&c).then_some(c)
}

pub fn read_cpu_temperature(sys_root: &Path) -> Option<f64> {
    let cls = sys_root.join("class");
    let mut preferred: Vec<f64> = Vec::new();
    let mut fallback: Vec<f64> = Vec::new();

    if let Ok(entries) = fs::read_dir(cls.join("hwmon")) {
        let mut devs: Vec<PathBuf> = entries.flatten().map(|e| e.path()).collect();
        devs.sort();
        for dev in devs {
            let Ok(driver) = fs::read_to_string(dev.join("name")) else {
                continue;
            };
            if !matches!(
                driver.trim(),
                "coretemp" | "k10temp" | "zenpower" | "k8temp"
            ) {
                continue;
            }
            if let Ok(files) = fs::read_dir(&dev) {
                let mut paths: Vec<PathBuf> = files.flatten().map(|e| e.path()).collect();
                paths.sort();
                for path in paths {
                    let Some(fname) = path.file_name().and_then(|n| n.to_str()) else {
                        continue;
                    };
                    if !(fname.starts_with("temp") && fname.ends_with("_input")) {
                        continue;
                    }
                    let Some(val) = read_millidegrees(&path) else {
                        continue;
                    };
                    let label_path = dev.join(fname.replacen("_input", "_label", 1));
                    let label = fs::read_to_string(label_path).unwrap_or_default();
                    let label = label.trim();
                    if label.starts_with("Package id ")
                        || label.starts_with("Physical id ")
                        || label == "Tdie"
                    {
                        preferred.push(val);
                    } else {
                        fallback.push(val);
                    }
                }
            }
        }
    }
    if let Some(max_val) = preferred.into_iter().reduce(f64::max) {
        return Some(max_val);
    }
    if let Some(max_val) = fallback.into_iter().reduce(f64::max) {
        return Some(max_val);
    }

    if let Ok(entries) = fs::read_dir(cls.join("thermal")) {
        let mut zones: Vec<f64> = Vec::new();
        for entry in entries.flatten() {
            let path = entry.path();
            if !entry.file_name().to_string_lossy().starts_with("thermal_zone") {
                continue;
            }
            let Ok(kind) = fs::read_to_string(path.join("type")) else {
                continue;
            };
            if matches!(
                kind.trim().to_ascii_lowercase().as_str(),
                "x86_pkg_temp" | "cpu-thermal" | "cpu_thermal" | "tcpu"
            ) && let Some(val) = read_millidegrees(&path.join("temp"))
            {
                zones.push(val);
            }
        }
        return zones.into_iter().reduce(f64::max);
    }
    None
}

struct ProcStatTotals {
    totals: HashMap<String, (u64, u64)>,
    cores: Vec<(usize, String)>,
}

fn parse_proc_stat_totals(raw: &str) -> ProcStatTotals {
    let mut totals = HashMap::new();
    let mut cores: Vec<(usize, String)> = Vec::new();

    for line in raw.lines() {
        let mut parts = line.split_whitespace();
        let Some(key) = parts.next() else {
            continue;
        };
        let is_agg = key == "cpu";
        let core_idx = key
            .strip_prefix("cpu")
            .filter(|rest| !rest.is_empty() && rest.bytes().all(|b| b.is_ascii_digit()))
            .and_then(|rest| rest.parse::<usize>().ok());
        if !is_agg && core_idx.is_none() {
            continue;
        }
        let cols: Vec<u64> = parts.take(8).filter_map(|t| t.parse::<u64>().ok()).collect();
        if cols.len() < 5 {
            continue;
        }
        let total: u64 = cols.iter().sum();
        let idle = cols[3].saturating_add(cols[4]);
        totals.insert(key.to_string(), (total, idle));
        if let Some(idx) = core_idx {
            cores.push((idx, key.to_string()));
        }
    }
    cores.sort_by_key(|(idx, _)| *idx);
    ProcStatTotals { totals, cores }
}

fn delta_busy_percent(prev: Option<&(u64, u64)>, curr: Option<&(u64, u64)>) -> f64 {
    let (Some(&(p_tot, p_idle)), Some(&(c_tot, c_idle))) = (prev, curr) else {
        return 0.0;
    };
    if c_tot <= p_tot {
        return 0.0;
    }
    let d_tot = (c_tot - p_tot) as f64;
    let d_idle = c_idle.saturating_sub(p_idle) as f64;
    round_1((100.0 * (1.0 - d_idle / d_tot)).clamp(0.0, 100.0))
}

fn read_khz_ghz(path: &Path) -> Option<f64> {
    let khz = fs::read_to_string(path).ok()?.trim().parse::<u64>().ok()?;
    (khz > 0).then(|| round_2((khz as f64) / 1_000_000.0))
}

fn parse_cache_size(sys_root: &Path, cpuinfo_cache: Option<&str>) -> Option<String> {
    let cache_dir = sys_root.join("devices/system/cpu/cpu0/cache");
    if let Ok(entries) = fs::read_dir(&cache_dir) {
        let mut best_kb: u64 = 0;
        let mut best_level: u8 = 0;
        let mut best_label: Option<String> = None;
        for entry in entries.flatten() {
            let p = entry.path();
            let lvl = fs::read_to_string(p.join("level"))
                .ok()
                .and_then(|s| s.trim().parse::<u8>().ok())
                .unwrap_or(0);
            let sz_str = fs::read_to_string(p.join("size")).unwrap_or_default();
            let sz_trim = sz_str.trim();
            let kb = if let Some(v) = sz_trim.strip_suffix('K') {
                v.trim().parse::<u64>().unwrap_or(0)
            } else if let Some(v) = sz_trim.strip_suffix('M') {
                v.trim().parse::<u64>().unwrap_or(0).saturating_mul(1024)
            } else {
                0
            };
            if lvl > best_level || (lvl == best_level && kb > best_kb) {
                best_level = lvl;
                best_kb = kb;
                if kb >= 1024 {
                    best_label = Some(format!("{:.0} MiB (L{lvl})", (kb as f64) / 1024.0));
                } else if kb > 0 {
                    best_label = Some(format!("{kb} KiB (L{lvl})"));
                }
            }
        }
        if best_label.is_some() {
            return best_label;
        }
    }
    cpuinfo_cache.map(str::to_string)
}

pub fn read_cpu_snapshot(
    prev: Option<&CpuSnapshot>,
    proc_root: &Path,
    sys_root: &Path,
) -> CpuSnapshot {
    let stat_raw = fs::read_to_string(proc_root.join("stat")).unwrap_or_default();
    let ProcStatTotals { totals, cores: core_keys } = parse_proc_stat_totals(&stat_raw);
    let prev_totals = prev.map(|p| &p.raw_totals);

    let cpu_percent = delta_busy_percent(
        prev_totals.and_then(|m| m.get("cpu")),
        totals.get("cpu"),
    );
    let mut per_core: Vec<f64> = core_keys
        .iter()
        .map(|(_, key)| {
            delta_busy_percent(prev_totals.and_then(|m| m.get(key)), totals.get(key))
        })
        .collect();
    if per_core.is_empty() {
        per_core.push(cpu_percent);
    }

    let mut model_name = "Processor".to_string();
    let mut mhz_values: Vec<f64> = Vec::new();
    let mut cpuinfo_cache: Option<String> = None;
    let mut virtualization: Option<String> = None;

    if let Ok(cpuinfo) = fs::read_to_string(proc_root.join("cpuinfo")) {
        for line in cpuinfo.lines() {
            let Some((field_raw, val_raw)) = line.split_once(':') else {
                continue;
            };
            let field = field_raw.trim();
            let value = val_raw.trim();
            if matches!(field, "model name" | "Hardware" | "Processor")
                && !value.is_empty()
                && model_name == "Processor"
            {
                model_name = value.to_string();
            } else if field == "cpu MHz"
                && let Ok(mhz) = value.parse::<f64>()
            {
                mhz_values.push(mhz);
            } else if field == "cache size" && cpuinfo_cache.is_none() && !value.is_empty() {
                cpuinfo_cache = Some(value.to_string());
            } else if field == "flags" && virtualization.is_none() {
                let has_flag = |needle: &str| value.split_whitespace().any(|w| w == needle);
                if has_flag("hypervisor") {
                    virtualization = Some("Virtualized".to_string());
                } else if has_flag("vmx") {
                    virtualization = Some("VT-x Enabled".to_string());
                } else if has_flag("svm") {
                    virtualization = Some("AMD-V Enabled".to_string());
                }
            }
        }
    }

    let clock_ghz = if !mhz_values.is_empty() {
        let sum: f64 = mhz_values.iter().sum();
        Some(round_2(sum / (mhz_values.len() as f64) / 1000.0))
    } else {
        read_khz_ghz(&sys_root.join("devices/system/cpu/cpufreq/policy0/scaling_cur_freq"))
    };

    let base_ghz = read_khz_ghz(&sys_root.join("devices/system/cpu/cpufreq/policy0/base_frequency"))
        .or_else(|| read_khz_ghz(&sys_root.join("devices/system/cpu/cpufreq/policy0/cpuinfo_max_freq")));

    let mut load = ["0.00".to_string(), "0.00".to_string(), "0.00".to_string()];
    let mut running_threads = "—".to_string();
    if let Ok(loadavg) = fs::read_to_string(proc_root.join("loadavg")) {
        let parts: Vec<&str> = loadavg.split_whitespace().collect();
        if parts.len() >= 3 {
            load = [
                parts[0].to_string(),
                parts[1].to_string(),
                parts[2].to_string(),
            ];
        }
        if let Some(rt) = parts.get(3) {
            running_threads = (*rt).to_string();
        }
    }

    let open_files = fs::read_to_string(proc_root.join("sys/fs/file-nr"))
        .ok()
        .and_then(|s| s.split_whitespace().next().map(str::to_string));

    let uptime_seconds = fs::read_to_string(proc_root.join("uptime"))
        .ok()
        .and_then(|s| s.split_whitespace().next()?.parse::<f64>().ok())
        .unwrap_or(0.0);

    let total_jiffies = totals.get("cpu").map(|(t, _)| *t).unwrap_or(0);
    let cache_size = parse_cache_size(sys_root, cpuinfo_cache.as_deref());

    CpuSnapshot {
        cpu_percent,
        core_count: per_core.len(),
        per_core,
        model_name,
        clock_ghz,
        base_ghz,
        temperature_c: read_cpu_temperature(sys_root),
        load,
        running_threads,
        open_files,
        uptime_seconds,
        uptime_text: format_uptime(uptime_seconds),
        cache_size,
        virtualization,
        raw_totals: totals,
        total_jiffies,
    }
}

pub fn read_memory_snapshot(proc_root: &Path) -> MemorySnapshot {
    let raw = fs::read_to_string(proc_root.join("meminfo")).unwrap_or_default();
    let mut vals: HashMap<&str, u64> = HashMap::new();
    for line in raw.lines() {
        let Some((k, rest)) = line.split_once(':') else {
            continue;
        };
        if let Some(v) = rest
            .split_whitespace()
            .next()
            .and_then(|tok| tok.parse::<u64>().ok())
        {
            vals.insert(k.trim(), v);
        }
    }

    let total_kb = vals.get("MemTotal").copied().unwrap_or(0);
    let free_kb = vals.get("MemFree").copied().unwrap_or(0);
    let avail_kb = vals.get("MemAvailable").copied().unwrap_or(free_kb);
    let used_kb = total_kb.saturating_sub(avail_kb);
    let cached_kb = vals
        .get("Cached")
        .copied()
        .unwrap_or(0)
        .saturating_add(vals.get("SReclaimable").copied().unwrap_or(0));
    let buffers_kb = vals.get("Buffers").copied().unwrap_or(0);
    let swap_total_kb = vals.get("SwapTotal").copied().unwrap_or(0);
    let swap_free_kb = vals.get("SwapFree").copied().unwrap_or(0);
    let swap_used_kb = swap_total_kb.saturating_sub(swap_free_kb.min(swap_total_kb));
    let committed_kb = vals.get("Committed_AS").copied().unwrap_or(0);
    let commit_limit_kb = vals.get("CommitLimit").copied().unwrap_or(0);
    let dirty_kb = vals.get("Dirty").copied().unwrap_or(0);
    let overcommit_policy = fs::read_to_string(proc_root.join("sys/vm/overcommit_memory"))
        .ok()
        .and_then(|mode| match mode.trim() {
            "0" => Some(OvercommitPolicy::Heuristic),
            "1" => Some(OvercommitPolicy::Always),
            "2" => Some(OvercommitPolicy::Strict),
            _ => None,
        });

    let gib = 1024.0 * 1024.0;
    let memory_percent = if total_kb > 0 {
        round_1((used_kb as f64) / (total_kb as f64) * 100.0)
    } else {
        0.0
    };
    let swap_percent = (swap_total_kb > 0)
        .then(|| round_1((swap_used_kb as f64) / (swap_total_kb as f64) * 100.0));

    MemorySnapshot {
        total_kb,
        used_kb,
        available_kb: avail_kb,
        cached_kb,
        buffers_kb,
        free_kb,
        total_gib: round_2((total_kb as f64) / gib),
        used_gib: round_2((used_kb as f64) / gib),
        available_gib: round_2((avail_kb as f64) / gib),
        cached_gib: round_2((cached_kb as f64) / gib),
        buffers_gib: round_2((buffers_kb as f64) / gib),
        free_gib: round_2((free_kb as f64) / gib),
        swap_total_gib: round_2((swap_total_kb as f64) / gib),
        swap_used_gib: round_2((swap_used_kb as f64) / gib),
        committed_gib: round_2((committed_kb as f64) / gib),
        commit_limit_gib: round_2((commit_limit_kb as f64) / gib),
        overcommit_policy,
        dirty_mib: round_1((dirty_kb as f64) / 1024.0),
        memory_percent,
        swap_percent,
    }
}

fn query_statvfs(path: &str) -> Option<(u64, u64, u64)> {
    let c_path = CString::new(path).ok()?;
    let mut vfs: libc::statvfs = unsafe { std::mem::zeroed() };
    let rc = unsafe { libc::statvfs(c_path.as_ptr(), &mut vfs) };
    if rc != 0 {
        return None;
    }
    let frsize = if vfs.f_frsize > 0 {
        vfs.f_frsize
    } else {
        vfs.f_bsize
    };
    let total = frsize.saturating_mul(vfs.f_blocks);
    let avail = frsize.saturating_mul(vfs.f_bavail);
    let free = frsize.saturating_mul(vfs.f_bfree);
    Some((total, total.saturating_sub(free), avail))
}

pub fn read_disk_snapshot(
    prev: Option<&DiskSnapshot>,
    proc_root: &Path,
    mount_paths: &[&str],
) -> DiskSnapshot {
    read_disk_snapshot_at(prev, proc_root, mount_paths, monotonic_now_us())
}

pub fn read_disk_snapshot_at(
    prev: Option<&DiskSnapshot>,
    proc_root: &Path,
    mount_paths: &[&str],
    now_us: i64,
) -> DiskSnapshot {
    let mut sectors_read = 0u64;
    let mut sectors_written = 0u64;
    let mut ms_io = 0u64;
    let mut devices: Vec<String> = Vec::new();

    if let Ok(raw) = fs::read_to_string(proc_root.join("diskstats")) {
        for line in raw.lines() {
            let parts: Vec<&str> = line.split_whitespace().collect();
            if parts.len() < 14 {
                continue;
            }
            let name = parts[2];
            if !is_whole_disk(name) {
                continue;
            }
            let (Ok(sr), Ok(sw), Ok(io)) = (
                parts[5].parse::<u64>(),
                parts[9].parse::<u64>(),
                parts[12].parse::<u64>(),
            ) else {
                continue;
            };
            devices.push(name.to_string());
            sectors_read = sectors_read.saturating_add(sr);
            sectors_written = sectors_written.saturating_add(sw);
            ms_io = ms_io.saturating_add(io);
        }
    }

    let mut read_kib_s = 0.0;
    let mut write_kib_s = 0.0;
    let mut active_percent = 0.0;
    if let Some(p) = prev {
        let dt = ((now_us.saturating_sub(p.timestamp_us)) as f64 / 1_000_000.0).max(0.05);
        let d_read = sectors_read.saturating_sub(p.sectors_read) as f64;
        let d_write = sectors_written.saturating_sub(p.sectors_written) as f64;
        let d_io = ms_io.saturating_sub(p.ms_io) as f64;
        read_kib_s = round_1((d_read * 512.0) / 1024.0 / dt);
        write_kib_s = round_1((d_write * 512.0) / 1024.0 / dt);
        let scale_disks = (devices.len().max(1)) as f64;
        active_percent = round_1((d_io / (dt * 1000.0 * scale_disks) * 100.0).clamp(0.0, 100.0));
    }

    let mut total_bytes = 0u64;
    let mut used_bytes = 0u64;
    let mut free_bytes = 0u64;
    let mut seen_fs: HashSet<u64> = HashSet::new();
    for mount in mount_paths {
        let Ok(meta) = fs::metadata(mount) else {
            continue;
        };
        if !seen_fs.insert(meta.dev()) {
            continue;
        }
        if let Some((tot, used, avail)) = query_statvfs(mount) {
            total_bytes = total_bytes.saturating_add(tot);
            used_bytes = used_bytes.saturating_add(used);
            free_bytes = free_bytes.saturating_add(avail);
        }
    }

    let gib = 1024.0_f64.powi(3);
    let used_percent = if total_bytes > 0 {
        round_1((used_bytes as f64) / (total_bytes as f64) * 100.0)
    } else {
        0.0
    };

    DiskSnapshot {
        devices,
        active_percent,
        read_mib_s: round_2(read_kib_s / 1024.0),
        write_mib_s: round_2(write_kib_s / 1024.0),
        read_kib_s,
        write_kib_s,
        total_gib: round_1((total_bytes as f64) / gib),
        used_gib: round_1((used_bytes as f64) / gib),
        free_gib: round_1((free_bytes as f64) / gib),
        used_percent,
        sectors_read,
        sectors_written,
        ms_io,
        timestamp_us: now_us,
    }
}

fn read_iface_ipv4(iface: &str) -> Option<String> {
    if iface.is_empty() || iface == "offline" {
        return None;
    }
    let mut ifap: *mut libc::ifaddrs = std::ptr::null_mut();
    if unsafe { libc::getifaddrs(&mut ifap) } != 0 || ifap.is_null() {
        return None;
    }
    let mut result = None;
    let mut cur = ifap;
    while !cur.is_null() {
        let ifa = unsafe { &*cur };
        if !ifa.ifa_name.is_null() && !ifa.ifa_addr.is_null() {
            let name = unsafe { std::ffi::CStr::from_ptr(ifa.ifa_name) }
                .to_string_lossy();
            let family = unsafe { (*ifa.ifa_addr).sa_family };
            if name == iface && i32::from(family) == libc::AF_INET {
                let sa = unsafe { &*(ifa.ifa_addr.cast::<libc::sockaddr_in>()) };
                let ip = Ipv4Addr::from(u32::from_be(sa.sin_addr.s_addr));
                result = Some(ip.to_string());
                break;
            }
        }
        cur = ifa.ifa_next;
    }
    unsafe { libc::freeifaddrs(ifap) };
    result
}

pub fn read_network_snapshot(prev: Option<&NetworkSnapshot>, proc_root: &Path) -> NetworkSnapshot {
    read_network_snapshot_at(prev, proc_root, monotonic_now_us())
}

pub fn read_network_snapshot_at(
    prev: Option<&NetworkSnapshot>,
    proc_root: &Path,
    now_us: i64,
) -> NetworkSnapshot {
    let mut rx_bytes = 0u64;
    let mut tx_bytes = 0u64;
    let mut active_ifaces: Vec<(u64, String)> = Vec::new();

    if let Ok(raw) = fs::read_to_string(proc_root.join("net/dev")) {
        for line in raw.lines().skip(2) {
            let Some((iface_raw, rest)) = line.split_once(':') else {
                continue;
            };
            let iface = iface_raw.trim();
            if iface.is_empty() || iface == "lo" {
                continue;
            }
            let cols: Vec<&str> = rest.split_whitespace().collect();
            if cols.len() < 16 {
                continue;
            }
            let (Ok(irx), Ok(itx)) = (cols[0].parse::<u64>(), cols[8].parse::<u64>()) else {
                continue;
            };
            rx_bytes = rx_bytes.saturating_add(irx);
            tx_bytes = tx_bytes.saturating_add(itx);
            active_ifaces.push((irx.saturating_add(itx), iface.to_string()));
        }
    }

    let mut rx_kib_s = 0.0;
    let mut tx_kib_s = 0.0;
    if let Some(p) = prev {
        let dt = ((now_us.saturating_sub(p.timestamp_us)) as f64 / 1_000_000.0).max(0.05);
        let d_rx = rx_bytes.saturating_sub(p.rx_bytes) as f64;
        let d_tx = tx_bytes.saturating_sub(p.tx_bytes) as f64;
        rx_kib_s = round_1(d_rx / 1024.0 / dt);
        tx_kib_s = round_1(d_tx / 1024.0 / dt);
    }

    active_ifaces.sort_by(|a, b| b.0.cmp(&a.0).then_with(|| a.1.cmp(&b.1)));
    let interface = active_ifaces
        .first()
        .map(|(_, n)| n.clone())
        .unwrap_or_else(|| "offline".to_string());
    let interfaces: Vec<String> = active_ifaces.into_iter().map(|(_, n)| n).collect();
    let ipv4 = if proc_root == Path::new("/proc") {
        read_iface_ipv4(&interface)
    } else {
        None
    };

    let gib = 1024.0_f64.powi(3);
    NetworkSnapshot {
        interface,
        interfaces,
        ipv4,
        rx_kib_s,
        tx_kib_s,
        rx_mbps: round_2(rx_kib_s * 1024.0 * 8.0 / 1_000_000.0),
        tx_mbps: round_2(tx_kib_s * 1024.0 * 8.0 / 1_000_000.0),
        total_rx_gib: round_2((rx_bytes as f64) / gib),
        total_tx_gib: round_2((tx_bytes as f64) / gib),
        rx_bytes,
        tx_bytes,
        timestamp_us: now_us,
    }
}

fn host_page_size_kb() -> u64 {
    let bytes = unsafe { libc::sysconf(libc::_SC_PAGESIZE) };
    if bytes > 0 {
        (bytes as u64 / 1024).max(1)
    } else {
        4
    }
}

fn clean_cmdline(raw: &str, name: &str) -> String {
    let replaced: String = raw
        .chars()
        .map(|c| if c == '\0' { ' ' } else { c })
        .collect();
    let normalized = replaced.split_whitespace().collect::<Vec<_>>().join(" ");
    if normalized.is_empty() {
        format!("[{name}]")
    } else {
        normalized
    }
}

fn classify_is_app(name: &str, cmdline: &str) -> bool {
    let lower_name = name.to_ascii_lowercase();
    let lower_cmd = cmdline.to_ascii_lowercase();
    if cmdline.starts_with('[')
        || lower_cmd.contains("--type=renderer")
        || lower_cmd.contains("--type=gpu-process")
        || lower_cmd.contains("--type=utility")
        || lower_cmd.contains("--type=zygote")
        || lower_cmd.contains("-contentproc")
        || lower_cmd.starts_with("/usr/lib/")
    {
        return false;
    }
    const APP_HINTS: &[&str] = &[
        "kitty",
        "alacritty",
        "wezterm",
        "foot",
        "zen",
        "firefox",
        "chromium",
        "chrome",
        "brave",
        "antigravity",
        "code",
        "cursor",
        "chatgpt",
        "nvim",
        "dolphin",
        "nautilus",
        "thunar",
        "obsidian",
        "discord",
        "spotify",
        "vlc",
        "mpv",
        "steam",
        "gimp",
        "blender",
        "libreoffice",
        "kanso-shell",
        "kanso-task-manager",
        "task_manager",
        "settings_app",
        "org.kanso_os",
    ];
    APP_HINTS
        .iter()
        .any(|hint| lower_name.contains(hint) || lower_cmd.contains(hint))
}

/// Parse one `/proc/<pid>/stat` line into `(ProcessRow, cpu_ticks)`.
pub fn parse_process_stat_line(
    raw: &str,
    page_size_kb: u64,
    total_mem_kb: u64,
    cmdline: &str,
) -> Option<(ProcessRow, u64)> {
    let open_idx = raw.find('(')?;
    let close_idx = raw.rfind(')')?;
    if close_idx <= open_idx {
        return None;
    }
    let pid = raw[..open_idx].trim().parse::<i32>().ok()?;
    let trimmed_name = raw[open_idx + 1..close_idx].trim();
    let name = if trimmed_name.is_empty() {
        "process".to_string()
    } else {
        trimmed_name.to_string()
    };

    let fields: Vec<&str> = raw.get(close_idx + 1..)?.split_whitespace().collect();
    if fields.len() <= 21 {
        return None;
    }
    let state = fields[0].chars().next().unwrap_or('S');
    let utime = fields[11].parse::<u64>().ok()?;
    let stime = fields[12].parse::<u64>().ok()?;
    let threads = fields[17].parse::<u32>().ok()?.max(1);
    let rss_pages = fields[21].parse::<u64>().ok()?;

    let rss_kb = rss_pages.saturating_mul(page_size_kb);
    let memory_mib = round_1((rss_kb as f64) / 1024.0);
    let memory_percent = if total_mem_kb > 0 {
        round_1(((rss_kb as f64) / (total_mem_kb as f64) * 100.0).clamp(0.0, 100.0))
    } else {
        0.0
    };
    let ticks = utime.saturating_add(stime);
    let cleaned_cmd = clean_cmdline(cmdline, &name);
    let is_app = classify_is_app(&name, &cleaned_cmd);

    Some((
        ProcessRow {
            pid,
            name,
            state,
            state_label: state_label(state).to_string(),
            is_app,
            cpu_percent: 0.0,
            memory_mib,
            memory_percent,
            threads,
            cmdline: cleaned_cmd,
        },
        ticks,
    ))
}

pub fn read_process_table(
    prev_proc_ticks: &HashMap<i32, u64>,
    prev_total_jiffies: Option<u64>,
    curr_total_jiffies: Option<u64>,
    total_mem_kb: u64,
    proc_root: &Path,
) -> (Vec<ProcessRow>, HashMap<i32, u64>) {
    let page_kb = host_page_size_kb();
    let delta_total = match (prev_total_jiffies, curr_total_jiffies) {
        (Some(p), Some(c)) if c > p => Some((c - p) as f64),
        _ => None,
    };

    let mut rows = Vec::new();
    let mut next_ticks = HashMap::new();
    let Ok(entries) = fs::read_dir(proc_root) else {
        return (rows, next_ticks);
    };

    for entry in entries.flatten() {
        let fname = entry.file_name();
        let Some(name_str) = fname.to_str() else {
            continue;
        };
        if !name_str.bytes().all(|b| b.is_ascii_digit()) {
            continue;
        }
        let p = entry.path();
        let Ok(stat_raw) = fs::read_to_string(p.join("stat")) else {
            continue;
        };
        let cmd_raw = fs::read(p.join("cmdline"))
            .map(|bytes| String::from_utf8_lossy(&bytes).into_owned())
            .unwrap_or_default();

        let Some((mut row, ticks)) =
            parse_process_stat_line(&stat_raw, page_kb, total_mem_kb, &cmd_raw)
        else {
            continue;
        };
        next_ticks.insert(row.pid, ticks);
        if let (Some(dt), Some(&prev_t)) = (delta_total, prev_proc_ticks.get(&row.pid))
            && ticks >= prev_t
        {
            row.cpu_percent = round_1((((ticks - prev_t) as f64) / dt * 100.0).clamp(0.0, 100.0));
        }
        if row.memory_mib <= 0.0 && row.cpu_percent < 0.05 {
            continue;
        }
        rows.push(row);
    }

    (rows, next_ticks)
}

pub fn filter_and_sort_processes(
    rows: &[ProcessRow],
    query: &str,
    category: ProcessCategory,
    sort_by: ProcessSort,
    descending: bool,
) -> Vec<ProcessRow> {
    let needle = query.trim().to_ascii_lowercase();
    let mut filtered: Vec<ProcessRow> = rows
        .iter()
        .filter(|row| match category {
            ProcessCategory::All => true,
            ProcessCategory::Apps => row.is_app,
            ProcessCategory::Background => !row.is_app,
        })
        .filter(|row| {
            needle.is_empty()
                || row.name.to_ascii_lowercase().contains(&needle)
                || row.pid.to_string().contains(&needle)
                || row.cmdline.to_ascii_lowercase().contains(&needle)
        })
        .cloned()
        .collect();

    filtered.sort_by(|a, b| {
        let ord = match sort_by {
            ProcessSort::Cpu => a
                .cpu_percent
                .partial_cmp(&b.cpu_percent)
                .unwrap_or(Ordering::Equal)
                .then_with(|| {
                    a.memory_mib
                        .partial_cmp(&b.memory_mib)
                        .unwrap_or(Ordering::Equal)
                })
                .then_with(|| b.pid.cmp(&a.pid)),
            ProcessSort::Memory => a
                .memory_mib
                .partial_cmp(&b.memory_mib)
                .unwrap_or(Ordering::Equal)
                .then_with(|| {
                    a.cpu_percent
                        .partial_cmp(&b.cpu_percent)
                        .unwrap_or(Ordering::Equal)
                })
                .then_with(|| b.pid.cmp(&a.pid)),
            ProcessSort::Name => a
                .name
                .to_ascii_lowercase()
                .cmp(&b.name.to_ascii_lowercase())
                .then_with(|| a.pid.cmp(&b.pid)),
            ProcessSort::Category => a
                .is_app
                .cmp(&b.is_app)
                .then_with(|| {
                    a.cpu_percent
                        .partial_cmp(&b.cpu_percent)
                        .unwrap_or(Ordering::Equal)
                })
                .then_with(|| a.pid.cmp(&b.pid)),
            ProcessSort::Pid => a.pid.cmp(&b.pid),
            ProcessSort::Threads => a
                .threads
                .cmp(&b.threads)
                .then_with(|| {
                    a.cpu_percent
                        .partial_cmp(&b.cpu_percent)
                        .unwrap_or(Ordering::Equal)
                })
                .then_with(|| b.pid.cmp(&a.pid)),
            ProcessSort::Status => a
                .state_label
                .to_ascii_lowercase()
                .cmp(&b.state_label.to_ascii_lowercase())
                .then_with(|| {
                    a.cpu_percent
                        .partial_cmp(&b.cpu_percent)
                        .unwrap_or(Ordering::Equal)
                })
                .then_with(|| b.pid.cmp(&a.pid)),
        };
        if descending { ord.reverse() } else { ord }
    });
    filtered
}

/// Safely validate a target PID and signal before calling a user-provided signal dispatcher.
pub fn validate_process_signal(pid: i32, sig: i32, self_pid: i32) -> Result<&'static str, String> {
    if pid <= 1 {
        return Err("Refusing to signal kernel or init PID.".to_string());
    }
    if pid == self_pid {
        return Err("Refusing to signal Task Manager itself.".to_string());
    }
    if sig == libc::SIGTERM {
        Ok("Terminated")
    } else if sig == libc::SIGKILL {
        Ok("Killed")
    } else {
        Err("Unsupported process signal.".to_string())
    }
}

pub fn send_process_signal(pid: i32, sig: i32) -> Result<String, String> {
    let self_pid = std::process::id() as i32;
    let label = validate_process_signal(pid, sig, self_pid)?;
    let rc = unsafe { libc::kill(pid, sig) };
    if rc == 0 {
        return Ok(format!("{label} process {pid}."));
    }
    let err = std::io::Error::last_os_error();
    match err.raw_os_error() {
        Some(libc::ESRCH) => Err(format!("Process {pid} is no longer running.")),
        Some(libc::EPERM) => Err(format!("Permission denied to signal PID {pid}.")),
        _ => Err(format!("Could not signal PID {pid}: {err}")),
    }
}

pub fn is_valid_unit_name(unit: &str) -> bool {
    !unit.is_empty()
        && unit.ends_with(".service")
        && unit
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'@' | b'_' | b'.' | b':' | b'-'))
        && !unit.contains("..")
}

pub fn parse_systemctl_units(raw: &str) -> Vec<ServiceEntry> {
    let mut services = Vec::new();
    for line in raw.lines() {
        let mut parts = line.split_whitespace();
        let (Some(unit), Some(load), Some(active), Some(sub)) =
            (parts.next(), parts.next(), parts.next(), parts.next())
        else {
            continue;
        };
        if !unit.ends_with(".service") {
            continue;
        }
        let desc = parts.collect::<Vec<_>>().join(" ");
        services.push(ServiceEntry {
            unit: unit.to_string(),
            load: load.to_string(),
            active: active.to_string(),
            sub: sub.to_string(),
            description: desc,
        });
    }
    services.sort_by(|a, b| {
        (a.active != "active")
            .cmp(&(b.active != "active"))
            .then_with(|| a.unit.cmp(&b.unit))
    });
    services
}

pub fn list_user_services() -> Result<Vec<ServiceEntry>, String> {
    let output = Command::new("systemctl")
        .args([
            "--user",
            "list-units",
            "--type=service",
            "--all",
            "--no-pager",
            "--no-legend",
            "--plain",
        ])
        .output()
        .map_err(|_| "Could not query user systemd services.".to_string())?;
    if !output.status.success() {
        let err = String::from_utf8_lossy(&output.stderr).trim().to_string();
        return Err(if err.is_empty() {
            "Failed to list user services.".to_string()
        } else {
            err
        });
    }
    Ok(parse_systemctl_units(&String::from_utf8_lossy(
        &output.stdout,
    )))
}

pub fn control_user_service(unit: &str, action: &str) -> Result<String, String> {
    if !matches!(action, "start" | "stop" | "restart") {
        return Err("Unsupported service action.".to_string());
    }
    if !is_valid_unit_name(unit) {
        return Err("Invalid systemd unit name.".to_string());
    }
    let output = Command::new("systemctl")
        .args(["--user", action, unit])
        .output()
        .map_err(|_| format!("Could not {action} {unit}."))?;
    if !output.status.success() {
        let err = String::from_utf8_lossy(&output.stderr).trim().to_string();
        return Err(if err.is_empty() {
            format!("Failed to {action} {unit}.")
        } else {
            err
        });
    }
    let verb = match action {
        "start" => "Started",
        "stop" => "Stopped",
        "restart" => "Restarted",
        _ => "Updated",
    };
    Ok(format!("{verb} {unit}."))
}

fn parse_autostart_desktop(path: &Path, source_label: &str) -> Option<(String, String, bool)> {
    let content = fs::read_to_string(path).ok()?;
    let mut in_entry = false;
    let mut name: Option<String> = None;
    let mut exec: Option<String> = None;
    let mut hidden = false;
    for line in content.lines() {
        let trimmed = line.trim();
        if trimmed.is_empty() || trimmed.starts_with('#') {
            continue;
        }
        if trimmed.starts_with('[') {
            in_entry = trimmed == "[Desktop Entry]";
            continue;
        }
        if !in_entry {
            continue;
        }
        let Some((k, v)) = trimmed.split_once('=') else {
            continue;
        };
        match k.trim() {
            "Name" if name.is_none() => name = Some(v.trim().to_string()),
            "Exec" if exec.is_none() => exec = Some(v.trim().to_string()),
            "Hidden" => hidden = v.trim().eq_ignore_ascii_case("true"),
            _ => {}
        }
    }
    let cmd = exec?;
    let title = name.unwrap_or_else(|| {
        path.file_stem()
            .and_then(|s| s.to_str())
            .unwrap_or(source_label)
            .to_string()
    });
    Some((title, cmd, !hidden))
}

/// Discover user/system XDG autostart entries and Hyprland startup commands.
pub fn list_startup_entries(home_dir: &Path, hypr_conf_paths: &[PathBuf]) -> Vec<StartupEntry> {
    let mut entries: HashMap<String, StartupEntry> = HashMap::new();
    let autostart_dirs = [
        (PathBuf::from("/etc/xdg/autostart"), "System autostart"),
        (home_dir.join(".config/autostart"), "User autostart"),
    ];

    for (dir, label) in autostart_dirs {
        let Ok(files) = fs::read_dir(&dir) else {
            continue;
        };
        let mut paths: Vec<PathBuf> = files.flatten().map(|e| e.path()).collect();
        paths.sort();
        for p in paths {
            if p.extension().and_then(|e| e.to_str()) != Some("desktop") {
                continue;
            }
            let Some(file_key) = p.file_name().map(|n| n.to_string_lossy().into_owned()) else {
                continue;
            };
            if let Some((name, command, enabled)) = parse_autostart_desktop(&p, label) {
                entries.insert(
                    file_key,
                    StartupEntry {
                        name,
                        command,
                        source: label.to_string(),
                        enabled,
                    },
                );
            }
        }
    }

    let mut out: Vec<StartupEntry> = entries.into_values().collect();
    let mut seen_cmds: HashSet<String> = HashSet::new();
    for lua_path in hypr_conf_paths {
        let Ok(raw) = fs::read_to_string(lua_path) else {
            continue;
        };
        for line in raw.lines() {
            let trimmed = line.trim();
            if let Some(idx) = trimmed.find("hl.exec_cmd(") {
                let after = &trimmed[idx + "hl.exec_cmd(".len()..];
                if let Some(quote) = after.chars().next()
                    && (quote == '"' || quote == '\'')
                    && let Some(end_idx) = after[1..].find(quote)
                {
                    let cmd = after[1..1 + end_idx].trim().to_string();
                    if !cmd.is_empty() && seen_cmds.insert(cmd.clone()) {
                        let friendly = cmd
                            .split_whitespace()
                            .rev()
                            .find(|tok| !tok.starts_with('-'))
                            .and_then(|tok| Path::new(tok).file_name())
                            .and_then(|n| n.to_str())
                            .unwrap_or("Hyprland startup")
                            .to_string();
                        out.push(StartupEntry {
                            name: friendly,
                            command: cmd,
                            source: "Hyprland session".to_string(),
                            enabled: true,
                        });
                    }
                }
            }
        }
    }

    out.sort_by(|a, b| {
        b.enabled
            .cmp(&a.enabled)
            .then_with(|| a.name.to_ascii_lowercase().cmp(&b.name.to_ascii_lowercase()))
    });
    out
}

pub fn collect_dump_payload() -> DumpPayload {
    let proc_root = Path::new("/proc");
    let sys_root = Path::new("/sys");
    let mounts = ["/", "/home"];

    let cpu0 = read_cpu_snapshot(None, proc_root, sys_root);
    let mem0 = read_memory_snapshot(proc_root);
    let disk0 = read_disk_snapshot(None, proc_root, &mounts);
    let net0 = read_network_snapshot(None, proc_root);
    let (_, ticks0) = read_process_table(&HashMap::new(), None, None, mem0.total_kb, proc_root);

    std::thread::sleep(Duration::from_millis(100));

    let cpu1 = read_cpu_snapshot(Some(&cpu0), proc_root, sys_root);
    let mem1 = read_memory_snapshot(proc_root);
    let disk1 = read_disk_snapshot(Some(&disk0), proc_root, &mounts);
    let net1 = read_network_snapshot(Some(&net0), proc_root);
    let (rows, _) = read_process_table(
        &ticks0,
        Some(cpu0.total_jiffies),
        Some(cpu1.total_jiffies),
        mem1.total_kb,
        proc_root,
    );
    let process_count = rows.len();
    let mut top_processes = filter_and_sort_processes(
        &rows,
        "",
        ProcessCategory::All,
        ProcessSort::Cpu,
        true,
    );
    top_processes.truncate(15);

    DumpPayload {
        cpu: cpu1,
        memory: mem1,
        disk: disk1,
        network: net1,
        process_count,
        top_processes,
    }
}

pub fn collect_dump_json() -> Result<String, String> {
    serde_json::to_string_pretty(&collect_dump_payload())
        .map_err(|err| format!("Failed to serialize Task Manager JSON: {err}"))
}

/// Build an index from normalized app names/binaries to icon names from XDG `.desktop` files.
pub fn scan_desktop_icon_map(home_dir: &Path) -> HashMap<String, String> {
    let mut map = HashMap::new();
    let dirs = [
        PathBuf::from("/usr/share/applications"),
        PathBuf::from("/usr/local/share/applications"),
        home_dir.join(".local/share/applications"),
    ];
    for dir in dirs {
        let Ok(entries) = fs::read_dir(&dir) else {
            continue;
        };
        for entry in entries.flatten() {
            let p = entry.path();
            if p.extension().and_then(|e| e.to_str()) != Some("desktop") {
                continue;
            }
            let Ok(raw) = fs::read_to_string(&p) else {
                continue;
            };
            let mut in_entry = false;
            let mut icon: Option<String> = None;
            let mut exec: Option<String> = None;
            let mut wm_class: Option<String> = None;
            for line in raw.lines() {
                let t = line.trim();
                if t.starts_with('[') {
                    in_entry = t == "[Desktop Entry]";
                    continue;
                }
                if !in_entry {
                    continue;
                }
                let Some((k, v)) = t.split_once('=') else {
                    continue;
                };
                match k.trim() {
                    "Icon" if icon.is_none() => icon = Some(v.trim().to_string()),
                    "Exec" if exec.is_none() => exec = Some(v.trim().to_string()),
                    "StartupWMClass" if wm_class.is_none() => wm_class = Some(v.trim().to_string()),
                    _ => {}
                }
            }
            let Some(icon_name) = icon.filter(|s| !s.is_empty()) else {
                continue;
            };
            if let Some(stem) = p.file_stem().and_then(|s| s.to_str()) {
                map.insert(stem.to_ascii_lowercase(), icon_name.clone());
            }
            if let Some(cls) = wm_class {
                map.insert(cls.to_ascii_lowercase(), icon_name.clone());
            }
            if let Some(exec_cmd) = exec
                && let Some(first) = exec_cmd.split_whitespace().next()
                && let Some(bin) = Path::new(first).file_name().and_then(|s| s.to_str())
            {
                map.insert(bin.to_ascii_lowercase(), icon_name);
            }
        }
    }
    map
}

pub fn path_bytes(path: &Path) -> &[u8] {
    path.as_os_str().as_bytes()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering as AtomicOrdering};

    static TEST_SEQ: AtomicU64 = AtomicU64::new(1);

    struct TempRoot {
        root: PathBuf,
    }

    impl TempRoot {
        fn new(label: &str) -> Self {
            let n = TEST_SEQ.fetch_add(1, AtomicOrdering::Relaxed);
            let root = std::env::temp_dir().join(format!(
                "kanso-tm-test-{label}-{}-{n}",
                std::process::id()
            ));
            let _ = fs::remove_dir_all(&root);
            fs::create_dir_all(root.join("proc")).expect("mkdir proc");
            fs::create_dir_all(root.join("sys")).expect("mkdir sys");
            Self { root }
        }

        fn proc_root(&self) -> PathBuf {
            self.root.join("proc")
        }

        fn sys_root(&self) -> PathBuf {
            self.root.join("sys")
        }
    }

    impl Drop for TempRoot {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.root);
        }
    }

    #[test]
    fn cpu_snapshot_deltas_clock_load_temp_and_uptime() {
        let tmp = TempRoot::new("cpu");
        let proc_root = tmp.proc_root();
        let sys_root = tmp.sys_root();

        fs::write(
            proc_root.join("stat"),
            "cpu  100 0 50 850 0 0 0 0\ncpu0 50 0 25 425 0 0 0 0\ncpu1 50 0 25 425 0 0 0 0\n",
        )
        .expect("write stat 0");
        fs::write(
            proc_root.join("cpuinfo"),
            "processor\t: 0\nmodel name\t: Kanso Test CPU\ncpu MHz\t\t: 3600.0\nflags\t\t: fpu vmx\n\n\
             processor\t: 1\nmodel name\t: Kanso Test CPU\ncpu MHz\t\t: 4000.0\nflags\t\t: fpu vmx\n",
        )
        .expect("write cpuinfo");
        fs::write(proc_root.join("loadavg"), "1.25 0.90 0.50 2/140 999\n").expect("loadavg");
        fs::write(proc_root.join("uptime"), "90065.4 1000.0\n").expect("uptime");
        fs::create_dir_all(proc_root.join("sys/fs")).expect("mkdir sys/fs");
        fs::write(proc_root.join("sys/fs/file-nr"), "4096\t0\t1048576\n").expect("file-nr");

        let hwmon0 = sys_root.join("class/hwmon/hwmon0");
        fs::create_dir_all(&hwmon0).expect("mkdir hwmon0");
        fs::write(hwmon0.join("name"), "k10temp\n").expect("name");
        fs::write(hwmon0.join("temp1_label"), "Tdie\n").expect("label");
        fs::write(hwmon0.join("temp1_input"), "54500\n").expect("temp");

        let snap0 = read_cpu_snapshot(None, &proc_root, &sys_root);
        assert_eq!(snap0.cpu_percent, 0.0);
        assert_eq!(snap0.core_count, 2);
        assert_eq!(snap0.model_name, "Kanso Test CPU");
        assert_eq!(snap0.clock_ghz, Some(3.8));
        assert_eq!(snap0.temperature_c, Some(54.5));
        assert_eq!(snap0.load, ["1.25", "0.90", "0.50"]);
        assert_eq!(snap0.running_threads, "2/140");
        assert_eq!(snap0.open_files.as_deref(), Some("4096"));
        assert_eq!(snap0.uptime_text, "1:01:01:05");
        assert_eq!(snap0.virtualization.as_deref(), Some("VT-x Enabled"));

        fs::write(
            proc_root.join("stat"),
            "cpu  150 0 70 980 0 0 0 0\ncpu0 90 0 35 475 0 0 0 0\ncpu1 60 0 35 505 0 0 0 0\n",
        )
        .expect("write stat 1");
        let snap1 = read_cpu_snapshot(Some(&snap0), &proc_root, &sys_root);
        assert_eq!(snap1.cpu_percent, 35.0);
        assert_eq!(snap1.per_core, vec![50.0, 20.0]);
    }

    #[test]
    fn memory_snapshot_computes_usage_cached_buffers_and_swap() {
        let tmp = TempRoot::new("mem");
        let proc_root = tmp.proc_root();
        let gib_kb = 1024u64 * 1024;
        fs::write(
            proc_root.join("meminfo"),
            format!(
                "MemTotal:       {total} kB\n\
                 MemFree:        {free} kB\n\
                 MemAvailable:   {avail} kB\n\
                 Buffers:        {buf} kB\n\
                 Cached:         {cached} kB\n\
                 SReclaimable:   {recl} kB\n\
                 Dirty:          2048 kB\n\
                 SwapTotal:      {stotal} kB\n\
                 SwapFree:       {sfree} kB\n\
                 Committed_AS:   {comm} kB\n\
                 CommitLimit:    {clim} kB\n",
                total = 16 * gib_kb,
                free = 2 * gib_kb,
                avail = 10 * gib_kb,
                buf = gib_kb,
                cached = 3 * gib_kb,
                recl = gib_kb,
                stotal = 4 * gib_kb,
                sfree = 3 * gib_kb,
                comm = 42 * gib_kb + 307_200,
                clim = 29 * gib_kb + 614_400,
            ),
        )
        .expect("write meminfo");

        let mem = read_memory_snapshot(&proc_root);
        assert_eq!(mem.total_gib, 16.0);
        assert_eq!(mem.used_gib, 6.0);
        assert_eq!(mem.available_gib, 10.0);
        assert_eq!(mem.cached_gib, 4.0);
        assert_eq!(mem.buffers_gib, 1.0);
        assert_eq!(mem.free_gib, 2.0);
        assert_eq!(mem.dirty_mib, 2.0);
        assert_eq!(mem.swap_total_gib, 4.0);
        assert_eq!(mem.swap_used_gib, 1.0);
        assert_eq!(mem.committed_gib, 42.29);
        assert_eq!(mem.commit_limit_gib, 29.59);
        assert_eq!(mem.overcommit_policy, None);
        assert_eq!(mem.memory_percent, 37.5);
        assert_eq!(mem.swap_percent, Some(25.0));

        fs::create_dir_all(proc_root.join("sys/vm")).expect("create vm sysctls");
        for (mode, expected) in [
            ("0\n", Some(OvercommitPolicy::Heuristic)),
            ("1\n", Some(OvercommitPolicy::Always)),
            ("2\n", Some(OvercommitPolicy::Strict)),
            ("invalid\n", None),
        ] {
            fs::write(proc_root.join("sys/vm/overcommit_memory"), mode).expect("write mode");
            assert_eq!(read_memory_snapshot(&proc_root).overcommit_policy, expected);
        }
    }

    #[test]
    fn disk_and_network_snapshots_filter_partitions_and_loopback() {
        let tmp = TempRoot::new("io");
        let proc_root = tmp.proc_root();
        fs::create_dir_all(proc_root.join("net")).expect("mkdir net");

        fs::write(
            proc_root.join("diskstats"),
            " 259       0 nvme0n1 10 0 1000 0 5 0 2000 0 0 500 0\n\
             259       1 nvme0n1p1 10 0 99999 0 5 0 99999 0 0 99999 0\n",
        )
        .expect("diskstats 0");
        fs::write(
            proc_root.join("net/dev"),
            "Inter-| Receive | Transmit\n\
             face |bytes packets errs drop fifo frame compressed multicast|bytes packets errs drop fifo colls carrier compressed\n\
                lo: 999999 10 0 0 0 0 0 0 999999 10 0 0 0 0 0 0\n\
              eth0: 100 1 0 0 0 0 0 0 100 1 0 0 0 0 0 0\n\
             wlan0: 102400 10 0 0 0 0 0 0 51200 10 0 0 0 0 0 0\n",
        )
        .expect("netdev 0");

        let mount = tmp.root.to_string_lossy().into_owned();
        let d0 = read_disk_snapshot_at(None, &proc_root, &[&mount], 100_000_000);
        let n0 = read_network_snapshot_at(None, &proc_root, 100_000_000);

        fs::write(
            proc_root.join("diskstats"),
            " 259       0 nvme0n1 10 0 5096 0 5 0 6096 0 0 1500 0\n\
             259       1 nvme0n1p1 10 0 99999 0 5 0 99999 0 0 99999 0\n",
        )
        .expect("diskstats 1");
        fs::write(
            proc_root.join("net/dev"),
            "Inter-| Receive | Transmit\n\
             face |bytes packets errs drop fifo frame compressed multicast|bytes packets errs drop fifo colls carrier compressed\n\
                lo: 999999 10 0 0 0 0 0 0 999999 10 0 0 0 0 0 0\n\
              eth0: 100 1 0 0 0 0 0 0 100 1 0 0 0 0 0 0\n\
             wlan0: 307200 20 0 0 0 0 0 0 153600 20 0 0 0 0 0 0\n",
        )
        .expect("netdev 1");

        let d1 = read_disk_snapshot_at(Some(&d0), &proc_root, &[&mount], 102_000_000);
        let n1 = read_network_snapshot_at(Some(&n0), &proc_root, 102_000_000);

        assert_eq!(d1.devices, vec!["nvme0n1"]);
        assert_eq!(d1.read_mib_s, 1.0);
        assert_eq!(d1.write_mib_s, 1.0);
        assert_eq!(d1.read_kib_s, 1024.0);
        assert_eq!(d1.write_kib_s, 1024.0);
        assert_eq!(d1.active_percent, 50.0);
        assert!(d1.total_gib > 0.0);

        assert_eq!(n1.interface, "wlan0");
        assert_eq!(n1.interfaces, vec!["wlan0", "eth0"]);
        assert_eq!(n1.rx_kib_s, 100.0);
        assert_eq!(n1.tx_kib_s, 50.0);
    }

    #[test]
    fn process_stat_parsing_delta_filter_sort_and_categories() {
        let stat_tail = "1 1 1 0 -1 0 0 0 0 0";
        let raw = format!(
            "1234 (Web Content (1)) R {stat_tail} 150 50 0 0 20 0 4 0 100 0 2560"
        );
        let (row, ticks) = parse_process_stat_line(
            &raw,
            4,
            102_400,
            "/usr/lib/firefox\0--child\0",
        )
        .expect("parse process stat");
        assert_eq!(row.pid, 1234);
        assert_eq!(row.name, "Web Content (1)");
        assert_eq!(row.state_label, "Running");
        assert_eq!(row.threads, 4);
        assert_eq!(row.memory_mib, 10.0);
        assert_eq!(row.memory_percent, 10.0);
        assert_eq!(row.cmdline, "/usr/lib/firefox --child");
        assert_eq!(ticks, 200);

        let tmp = TempRoot::new("procs");
        let proc_root = tmp.proc_root();
        let page_kb = host_page_size_kb();
        let rss_5m = 5 * 1024 / page_kb;
        let rss_20m = 20 * 1024 / page_kb;

        for (pid, name, st, ut, stim, thr, rss, cmd) in [
            (
                100,
                "kitty",
                'S',
                100,
                0,
                2,
                rss_5m,
                "/usr/bin/kitty\0--flag\0",
            ),
            (
                200,
                "systemd-daemon",
                'R',
                50,
                50,
                8,
                rss_20m,
                "/usr/lib/systemd/daemon\0",
            ),
            (300, "kworker", 'I', 0, 0, 1, 0, ""),
        ] {
            let d = proc_root.join(pid.to_string());
            fs::create_dir_all(&d).expect("mkdir pid");
            fs::write(
                d.join("stat"),
                format!("{pid} ({name}) {st} {stat_tail} {ut} {stim} 0 0 20 0 {thr} 0 100 0 {rss}"),
            )
            .expect("write stat");
            fs::write(d.join("cmdline"), cmd).expect("write cmd");
        }

        let (rows0, ticks0) =
            read_process_table(&HashMap::new(), None, None, 102_400, &proc_root);
        let mut pids0: Vec<i32> = rows0.iter().map(|r| r.pid).collect();
        pids0.sort_unstable();
        assert_eq!(pids0, vec![100, 200]);

        fs::write(
            proc_root.join("100/stat"),
            format!("100 (kitty) S {stat_tail} 250 50 0 0 20 0 2 0 100 0 {rss_5m}"),
        )
        .expect("update 100");
        fs::write(
            proc_root.join("200/stat"),
            format!("200 (systemd-daemon) R {stat_tail} 100 50 0 0 20 0 8 0 100 0 {rss_20m}"),
        )
        .expect("update 200");

        let (rows1, _) =
            read_process_table(&ticks0, Some(1000), Some(2000), 102_400, &proc_root);

        let by_cpu = filter_and_sort_processes(
            &rows1,
            "",
            ProcessCategory::All,
            ProcessSort::Cpu,
            true,
        );
        assert_eq!(
            by_cpu.iter().map(|r| r.name.as_str()).collect::<Vec<_>>(),
            vec!["kitty", "systemd-daemon"]
        );
        assert_eq!(by_cpu[0].cpu_percent, 20.0);
        assert_eq!(by_cpu[1].cpu_percent, 5.0);

        let by_mem = filter_and_sort_processes(
            &rows1,
            "",
            ProcessCategory::All,
            ProcessSort::Memory,
            true,
        );
        assert_eq!(
            by_mem.iter().map(|r| r.name.as_str()).collect::<Vec<_>>(),
            vec!["systemd-daemon", "kitty"]
        );

        let apps_only = filter_and_sort_processes(
            &rows1,
            "",
            ProcessCategory::Apps,
            ProcessSort::Cpu,
            true,
        );
        assert_eq!(apps_only.iter().map(|r| r.pid).collect::<Vec<_>>(), vec![100]);

        let filtered = filter_and_sort_processes(
            &rows1,
            "--flag",
            ProcessCategory::All,
            ProcessSort::Cpu,
            true,
        );
        assert_eq!(filtered.iter().map(|r| r.pid).collect::<Vec<_>>(), vec![100]);
    }

    #[test]
    fn heatmap_signal_validation_and_axis_scaling_work() {
        assert_eq!(heatmap_tier(-0.1), 0);
        assert_eq!(heatmap_tier(0.01), 0);
        assert_eq!(heatmap_tier(0.08), 1);
        assert_eq!(heatmap_tier(0.25), 2);
        assert_eq!(heatmap_tier(0.50), 3);
        assert_eq!(heatmap_tier(0.70), 4);
        assert_eq!(heatmap_tier(1.50), 5);

        assert_eq!(heatmap_rgba("#89b4fa", 0.0), "rgba(137, 180, 250, 0.080)");
        assert_eq!(heatmap_rgba("#89b4fa", 1.0), "rgba(239, 68, 68, 0.420)");

        assert!(validate_process_signal(1, libc::SIGTERM, 500).is_err());
        assert!(validate_process_signal(500, libc::SIGTERM, 500).is_err());
        assert!(validate_process_signal(4242, libc::SIGINT, 500).is_err());
        assert_eq!(
            validate_process_signal(4242, libc::SIGTERM, 500).ok(),
            Some("Terminated")
        );

        assert_eq!(nice_axis_ceil_kib(10.0), 100.0);
        assert_eq!(nice_axis_ceil_kib(150.0), 250.0);
        assert_eq!(nice_axis_ceil_kib(950.0), 2048.0);
        assert_eq!(format_rate_kib(512.0), "512 KiB/s");
        assert_eq!(format_rate_kib(2048.0), "2.0 MiB/s");

        assert!(is_valid_unit_name("kanso-shell.service"));
        assert!(!is_valid_unit_name("../bad.service"));
        let parsed = parse_systemctl_units(
            "foo.service loaded inactive dead Inactive Foo\n\
             kanso-shell.service loaded active running Kanso Shell\n",
        );
        assert_eq!(parsed[0].unit, "kanso-shell.service");
        assert_eq!(parsed[1].unit, "foo.service");
    }
}
