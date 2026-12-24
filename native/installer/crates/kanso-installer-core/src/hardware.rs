//! Pre-flight hardware readiness probe (RAM, power/AC, CPU, GPU, chassis, offline media).

use std::fs;
use std::path::Path;
use std::process::Command;

use serde::{Deserialize, Serialize};

use crate::engine::DEFAULT_PAYLOAD_DIR;
use crate::firmware::{Firmware, detect_firmware};

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PowerStatus {
    OnAc,
    OnBattery { percent: u8 },
    Unknown,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PreflightSummary {
    pub firmware: Firmware,
    pub total_ram_mib: u64,
    pub ram_ok: bool,
    pub ram_recommended: bool,
    pub cpu_summary: String,
    pub gpu_summary: String,
    pub chassis: String,
    pub is_laptop: bool,
    pub is_vm: bool,
    pub power: PowerStatus,
    pub offline_media_ready: bool,
    pub dry_run: bool,
    pub hardware_packages: Vec<String>,
    pub warnings: Vec<String>,
}

impl PreflightSummary {
    pub fn ram_gib(&self) -> f64 {
        self.total_ram_mib as f64 / 1024.0
    }

    /// Realistic simulated preflight summary for `--dry-run` visual QA.
    pub fn dry_run_sample() -> Self {
        Self {
            firmware: Firmware::Uefi,
            total_ram_mib: 16 * 1024,
            ram_ok: true,
            ram_recommended: true,
            cpu_summary: "AMD Ryzen 7 7840U".to_string(),
            gpu_summary: "Radeon 780M Graphics".to_string(),
            chassis: "Laptop".to_string(),
            is_laptop: true,
            is_vm: false,
            power: PowerStatus::OnAc,
            offline_media_ready: true,
            dry_run: true,
            hardware_packages: vec![
                "amd-ucode".to_string(),
                "mesa".to_string(),
                "vulkan-radeon".to_string(),
                "sof-firmware".to_string(),
            ],
            warnings: Vec::new(),
        }
    }

    /// Gather real system readiness information without blocking on network.
    pub fn probe(payload_dir: &Path, dry_run: bool) -> Self {
        if dry_run {
            let mut sample = Self::dry_run_sample();
            sample.firmware = detect_firmware();
            return sample;
        }
        let firmware = detect_firmware();
        let total_ram_mib = read_total_ram_mib();
        let ram_ok = total_ram_mib >= 2048;
        let ram_recommended = total_ram_mib >= 4096;
        let cpu_summary = read_cpu_model();
        let (chassis, is_laptop, is_vm) = detect_chassis();
        let power = detect_power_status();
        let offline_media_ready = payload_dir.join("kanso-root.sfs").is_file();

        let (gpu_summary, hardware_packages, mut warnings) = probe_hardware_detect();
        if !ram_ok {
            warnings.push(format!(
                "Only {:.1} GiB RAM detected. Kanso OS recommends at least 4 GiB for smooth performance.",
                total_ram_mib as f64 / 1024.0
            ));
        }
        if let PowerStatus::OnBattery { percent } = power
            && percent < 30
        {
            warnings.push(format!(
                "Battery is at {percent}%. Plug in your charger before installing."
            ));
        }
        if !offline_media_ready {
            warnings.push(format!(
                "Offline image {} not found on this system.",
                payload_dir.join("kanso-root.sfs").display()
            ));
        }

        Self {
            firmware,
            total_ram_mib,
            ram_ok,
            ram_recommended,
            cpu_summary,
            gpu_summary,
            chassis,
            is_laptop,
            is_vm,
            power,
            offline_media_ready,
            dry_run: false,
            hardware_packages,
            warnings,
        }
    }

    pub fn probe_default(dry_run: bool) -> Self {
        Self::probe(Path::new(DEFAULT_PAYLOAD_DIR), dry_run)
    }
}

fn read_total_ram_mib() -> u64 {
    let Ok(meminfo) = fs::read_to_string("/proc/meminfo") else {
        return 0;
    };
    for line in meminfo.lines() {
        if let Some(rest) = line.strip_prefix("MemTotal:") {
            let kib: u64 = rest
                .split_whitespace()
                .next()
                .and_then(|s| s.parse().ok())
                .unwrap_or(0);
            return kib / 1024;
        }
    }
    0
}

fn read_cpu_model() -> String {
    let Ok(cpuinfo) = fs::read_to_string("/proc/cpuinfo") else {
        return "x86_64 Processor".to_string();
    };
    for line in cpuinfo.lines() {
        if let Some(rest) = line.strip_prefix("model name")
            && let Some((_k, v)) = rest.split_once(':')
        {
            let trimmed = v.trim();
            if !trimmed.is_empty() {
                return trimmed.to_string();
            }
        }
    }
    "x86_64 Processor".to_string()
}

fn detect_chassis() -> (String, bool, bool) {
    let is_vm = Command::new("systemd-detect-virt")
        .output()
        .ok()
        .is_some_and(|o| {
            o.status.success() && String::from_utf8_lossy(&o.stdout).trim() != "none"
        });
    if is_vm {
        return ("Virtual Machine".to_string(), false, true);
    }
    let chassis_type = fs::read_to_string("/sys/class/dmi/id/chassis_type")
        .ok()
        .and_then(|s| s.trim().parse::<u32>().ok())
        .unwrap_or(0);
    let has_battery = fs::read_dir("/sys/class/power_supply")
        .ok()
        .into_iter()
        .flatten()
        .flatten()
        .any(|e| {
            fs::read_to_string(e.path().join("type"))
                .map(|t| t.trim().eq_ignore_ascii_case("Battery"))
                .unwrap_or(false)
        });
    let is_laptop = matches!(chassis_type, 8 | 9 | 10 | 14 | 30 | 31 | 32) || has_battery;
    if is_laptop {
        ("Laptop".to_string(), true, false)
    } else {
        ("Desktop".to_string(), false, false)
    }
}

fn detect_power_status() -> PowerStatus {
    let Ok(entries) = fs::read_dir("/sys/class/power_supply") else {
        return PowerStatus::Unknown;
    };
    let mut found_battery: Option<u8> = None;
    let mut ac_online = false;
    for entry in entries.flatten() {
        let p = entry.path();
        let kind = fs::read_to_string(p.join("type")).unwrap_or_default();
        match kind.trim() {
            "Mains" => {
                if fs::read_to_string(p.join("online"))
                    .map(|s| s.trim() == "1")
                    .unwrap_or(false)
                {
                    ac_online = true;
                }
            }
            "Battery" => {
                let status = fs::read_to_string(p.join("status")).unwrap_or_default();
                if matches!(status.trim(), "Charging" | "Full") {
                    ac_online = true;
                }
                if let Ok(cap_raw) = fs::read_to_string(p.join("capacity"))
                    && let Ok(cap) = cap_raw.trim().parse::<u8>()
                {
                    found_battery = Some(cap.min(100));
                }
            }
            _ => {}
        }
    }
    if ac_online {
        PowerStatus::OnAc
    } else if let Some(percent) = found_battery {
        PowerStatus::OnBattery { percent }
    } else {
        PowerStatus::Unknown
    }
}

fn probe_hardware_detect() -> (String, Vec<String>, Vec<String>) {
    let script = Path::new("/usr/local/bin/kanso-hardware-detect");
    if !script.is_file() {
        return ("Auto-detected".to_string(), Vec::new(), Vec::new());
    }
    let Ok(output) = Command::new(script).arg("--json").output() else {
        return ("Auto-detected".to_string(), Vec::new(), Vec::new());
    };
    if !output.status.success() {
        return ("Auto-detected".to_string(), Vec::new(), Vec::new());
    }
    let Ok(val) = serde_json::from_slice::<serde_json::Value>(&output.stdout) else {
        return ("Auto-detected".to_string(), Vec::new(), Vec::new());
    };
    let gpus = val
        .get("gpu_vendors")
        .and_then(|v| v.as_array())
        .map(|arr| {
            arr.iter()
                .filter_map(|v| v.as_str())
                .map(|s| match s {
                    "amd" => "AMD Radeon",
                    "intel" => "Intel Graphics",
                    "nvidia" => "NVIDIA",
                    "vm" => "Virtual GPU",
                    "fallback" => "Generic Mesa",
                    other => other,
                })
                .collect::<Vec<_>>()
                .join(" + ")
        })
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "Auto-detected".to_string());
    let pkgs = val
        .get("packages")
        .and_then(|v| v.as_array())
        .map(|arr| {
            arr.iter()
                .filter_map(|v| v.as_str())
                .map(ToOwned::to_owned)
                .collect()
        })
        .unwrap_or_default();
    let warnings = val
        .get("warnings")
        .and_then(|v| v.as_array())
        .map(|arr| {
            arr.iter()
                .filter_map(|v| v.as_str())
                .map(ToOwned::to_owned)
                .collect()
        })
        .unwrap_or_default();
    (gpus, pkgs, warnings)
}
