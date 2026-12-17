//! Hardware and session status readers shared by the bar and controls.

use std::collections::{BTreeSet, HashMap};
use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use crate::platform::hyprland::HyprSnapshot;

/// Snapshot of a single system battery from `/sys/class/power_supply`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BatteryInfo {
    pub name: String,
    pub capacity: u8,
    pub status: String,
}

/// Battery warning severity tier matching `shell_status.battery_state`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BatteryTone {
    Normal,
    Low,
    Critical,
}

impl BatteryTone {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Normal => "normal",
            Self::Low => "low",
            Self::Critical => "critical",
        }
    }
}

/// Aggregated battery summary for the inlaid bar icon.
#[derive(Debug, Clone, PartialEq)]
pub struct BatteryState {
    pub capacity: u8,
    pub fraction: f64,
    pub charging: bool,
    pub tone: BatteryTone,
}

/// Cumulative CPU jiffies from `/proc/stat` for delta calculation.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct CpuTimes {
    pub total: u64,
    pub idle: u64,
}

/// Minimal workspace entry for `workspace_ids`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct WorkspaceItem {
    pub id: i64,
    pub windows: u64,
}

/// Parsed `nmcli -t` device descriptor for `device_description`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct NetworkDevice<'a> {
    pub device_type: &'a str,
    pub state: &'a str,
    pub connection: &'a str,
}

/// Inputs for `center_content` arbitration.
#[derive(Debug, Clone, Default)]
pub struct CenterInputs<'a> {
    pub active_monitor: Option<i64>,
    pub active_workspace: Option<i64>,
    pub active_title: Option<&'a str>,
    pub monitor_id: Option<i64>,
    pub monitor_workspace: Option<i64>,
    pub media_playing: bool,
    pub media_artist: Option<&'a str>,
    pub media_title: Option<&'a str>,
}

/// Active battery/power mode badge state (`device_mode_indicator.sh` equivalent).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DeviceModeState {
    pub mode: String,
    pub icon_name: String,
    pub tooltip: String,
}

/// Enumerate system batteries from `/sys/class/power_supply`.
pub fn batteries() -> Vec<BatteryInfo> {
    batteries_from(Path::new("/sys/class/power_supply"))
}

/// Enumerate system batteries from a given power-supply sysfs root.
pub fn batteries_from(root: &Path) -> Vec<BatteryInfo> {
    let Ok(entries) = fs::read_dir(root) else {
        return Vec::new();
    };
    let mut result = Vec::new();
    for entry in entries.flatten() {
        let path = entry.path();
        let Ok(kind) = fs::read_to_string(path.join("type")) else {
            continue;
        };
        if kind.trim() != "Battery" {
            continue;
        }
        if let Ok(scope) = fs::read_to_string(path.join("scope"))
            && scope.trim() == "Device"
        {
            continue;
        }
        if let Ok(present) = fs::read_to_string(path.join("present"))
            && present.trim() == "0"
        {
            continue;
        }
        let Ok(cap_raw) = fs::read_to_string(path.join("capacity")) else {
            continue;
        };
        let Ok(capacity) = cap_raw.trim().parse::<u16>() else {
            continue;
        };
        if capacity > 100 {
            continue;
        }
        let Ok(status_raw) = fs::read_to_string(path.join("status")) else {
            continue;
        };
        let Some(name) = path.file_name().and_then(|n| n.to_str()) else {
            continue;
        };
        result.push(BatteryInfo {
            name: name.to_string(),
            capacity: capacity as u8,
            status: status_raw.trim().to_string(),
        });
    }
    result.sort_by(|a, b| a.name.cmp(&b.name));
    result
}

/// Symbolic icon name representing the current battery set.
pub fn battery_icon(items: &[BatteryInfo]) -> String {
    let Some(min_cap) = items.iter().map(|b| b.capacity).min() else {
        return "kanso-battery-0-symbolic".to_string();
    };
    let level = ((u16::from(min_cap) + 12) / 25).min(4);
    let charging = items.iter().any(|b| b.status == "Charging");
    if charging {
        format!("kanso-charge-{level}-symbolic")
    } else {
        format!("kanso-battery-{level}-symbolic")
    }
}

/// Aggregated battery level, charge state, and warning tier.
pub fn battery_state(items: &[BatteryInfo]) -> BatteryState {
    let Some(capacity) = items.iter().map(|b| b.capacity).min() else {
        return BatteryState {
            capacity: 0,
            fraction: 0.0,
            charging: false,
            tone: BatteryTone::Normal,
        };
    };
    let tone = if capacity < 10 {
        BatteryTone::Critical
    } else if capacity < 20 {
        BatteryTone::Low
    } else {
        BatteryTone::Normal
    };
    BatteryState {
        capacity,
        fraction: f64::from(capacity) / 100.0,
        charging: items.iter().any(|b| b.status == "Charging"),
        tone,
    }
}

fn read_millidegrees(path: &Path) -> Option<f64> {
    let raw = fs::read_to_string(path).ok()?;
    let milli = raw.trim().parse::<i64>().ok()?;
    let celsius = (milli as f64) / 1000.0;
    if (0.0..=120.0).contains(&celsius) {
        Some(celsius)
    } else {
        None
    }
}

/// Read the highest identified CPU package/die temperature in Celsius.
pub fn cpu_temperature() -> Option<f64> {
    cpu_temperature_from(Path::new("/sys/class"))
}

/// Read CPU temperature from a custom `/sys/class` root (for unit tests).
pub fn cpu_temperature_from(root: &Path) -> Option<f64> {
    let mut values = Vec::new();
    if let Ok(hwmon_entries) = fs::read_dir(root.join("hwmon")) {
        for entry in hwmon_entries.flatten() {
            let device = entry.path();
            let Ok(driver_raw) = fs::read_to_string(device.join("name")) else {
                continue;
            };
            let driver = driver_raw.trim();
            if !matches!(driver, "coretemp" | "k10temp" | "zenpower" | "k8temp") {
                continue;
            }
            let mut preferred = Vec::new();
            let mut fallback = Vec::new();
            if let Ok(files) = fs::read_dir(&device) {
                for file in files.flatten() {
                    let path = file.path();
                    let Some(fname) = path.file_name().and_then(|n| n.to_str()) else {
                        continue;
                    };
                    if !(fname.starts_with("temp") && fname.ends_with("_input")) {
                        continue;
                    }
                    let Some(value) = read_millidegrees(&path) else {
                        continue;
                    };
                    let label_name = fname.replacen("_input", "_label", 1);
                    let label = fs::read_to_string(device.join(label_name))
                        .map(|s| s.trim().to_string())
                        .unwrap_or_default();
                    if label.starts_with("Package id ")
                        || label.starts_with("Physical id ")
                        || label == "Tdie"
                    {
                        preferred.push(value);
                    } else {
                        fallback.push(value);
                    }
                }
            }
            if !preferred.is_empty() {
                values.extend(preferred);
            } else {
                values.extend(fallback);
            }
        }
    }
    if !values.is_empty() {
        return values.into_iter().reduce(f64::max);
    }

    if let Ok(zones) = fs::read_dir(root.join("thermal")) {
        for entry in zones.flatten() {
            let zone = entry.path();
            let Ok(kind_raw) = fs::read_to_string(zone.join("type")) else {
                continue;
            };
            let kind = kind_raw.trim().to_ascii_lowercase();
            if !matches!(
                kind.as_str(),
                "x86_pkg_temp" | "cpu-thermal" | "cpu_thermal" | "tcpu"
            ) {
                continue;
            }
            if let Some(value) = read_millidegrees(&zone.join("temp")) {
                values.push(value);
            }
        }
    }
    values.into_iter().reduce(f64::max)
}

/// Compute CPU busy percentage `[0, 100]` from `/proc/stat` deltas.
pub fn read_cpu_percent(previous: &mut Option<CpuTimes>) -> Option<u8> {
    read_cpu_percent_from(Path::new("/proc/stat"), previous)
}

/// Compute CPU busy percentage from a given `stat` file path.
pub fn read_cpu_percent_from(path: &Path, previous: &mut Option<CpuTimes>) -> Option<u8> {
    let content = fs::read_to_string(path).ok()?;
    let first_line = content.lines().next()?;
    let cols: Vec<u64> = first_line
        .split_whitespace()
        .skip(1)
        .take(8)
        .filter_map(|part| part.parse::<u64>().ok())
        .collect();
    if cols.len() < 5 {
        return None;
    }
    let total: u64 = cols.iter().sum();
    let idle = cols[3].saturating_add(cols[4]);
    let mut pct = None;
    if let Some(prev) = *previous
        && total > prev.total
    {
        let total_delta = (total - prev.total) as f64;
        let idle_delta = idle.saturating_sub(prev.idle) as f64;
        let busy = (100.0 * (1.0 - idle_delta / total_delta)).round();
        pct = Some(busy.clamp(0.0, 100.0) as u8);
    }
    *previous = Some(CpuTimes { total, idle });
    pct
}

/// Sorted positive workspace IDs across occupied workspaces plus `selected`.
pub fn workspace_ids(workspaces: &[WorkspaceItem], selected: i64) -> Vec<i64> {
    let mut ids = BTreeSet::new();
    for item in workspaces {
        if item.id > 0 && item.windows > 0 {
            ids.insert(item.id);
        }
    }
    if selected > 0 {
        ids.insert(selected);
    }
    ids.into_iter().collect()
}

/// A run of workspace buttons for one display.
#[derive(Debug, Clone, PartialEq, Eq, serde::Serialize)]
pub struct WorkspaceGroup {
    pub monitor: String,
    pub ids: Vec<i64>,
}

pub fn workspace_groups(
    snapshot: &HyprSnapshot,
    bar_monitor: &str,
    sole_bar: bool,
) -> Vec<WorkspaceGroup> {
    let mut monitors: Vec<_> = snapshot.monitors.iter().filter(|monitor| !monitor.disabled).collect();
    let mapped = snapshot.clients.iter().filter(|client| client.mapped && client.workspace.id > 0);
    if monitors.len() <= 1 {
        let selected = monitors.first().filter(|monitor| monitor.name == bar_monitor)
            .map_or(1, |monitor| monitor.active_workspace.id);
        let occupied: Vec<_> = mapped.map(|client| WorkspaceItem {
            id: client.workspace.id,
            windows: 1,
        }).collect();
        return vec![WorkspaceGroup {
            monitor: bar_monitor.to_owned(),
            ids: workspace_ids(&occupied, selected),
        }];
    }

    // Workspace ownership comes from Hyprland's workspace list. A client and
    // workspace can appear in different parts of its snapshot during a move.
    let mut locations: HashMap<_, _> = snapshot.workspaces.iter()
        .map(|workspace| (workspace.id, workspace.monitor.as_str()))
        .collect();
    for monitor in &monitors {
        locations.insert(monitor.active_workspace.id, monitor.name.as_str());
    }
    let mut occupied = HashMap::<_, BTreeSet<_>>::new();
    for client in mapped {
        let id = client.workspace.id;
        let connector = locations.get(&id).copied().or_else(|| {
            monitors.iter().find(|monitor| monitor.id == client.monitor)
                .map(|monitor| monitor.name.as_str())
        });
        if let Some(connector) = connector {
            occupied.entry(connector).or_default().insert(id);
        }
    }

    monitors.sort_by_key(|monitor| (monitor.name != bar_monitor, monitor.x, monitor.y, monitor.id));
    monitors.into_iter().filter(|monitor| sole_bar || monitor.name == bar_monitor)
        .filter_map(|monitor| {
            let mut ids = occupied.remove(monitor.name.as_str()).unwrap_or_default();
            if monitor.active_workspace.id > 0 {
                ids.insert(monitor.active_workspace.id);
            }
            (!ids.is_empty()).then(|| WorkspaceGroup {
                monitor: monitor.name.clone(),
                ids: ids.into_iter().collect(),
            })
        })
        .collect()
}

/// A shared strip follows compositor focus across its display groups.
pub fn selected_bar_workspace(
    snapshot: &HyprSnapshot,
    groups: &[WorkspaceGroup],
    local: i64,
) -> i64 {
    if groups.len() > 1 {
        if let Some(focused) = snapshot.monitors.iter().find(|monitor| monitor.focused && !monitor.disabled) {
            let id = focused.active_workspace.id;
            if groups.iter().any(|group| group.monitor == focused.name && group.ids.contains(&id)) {
                return id;
            }
        }
    }
    local
}

/// Split an `nmcli -t` colon-separated line while preserving `\\` and `\:` escapes.
pub fn nm_fields(line: &str) -> Vec<String> {
    let mut fields = Vec::new();
    let mut current = String::new();
    let mut escaped = false;
    for ch in line.chars() {
        if escaped {
            current.push(ch);
            escaped = false;
        } else if ch == '\\' {
            escaped = true;
        } else if ch == ':' {
            fields.push(std::mem::take(&mut current));
        } else {
            current.push(ch);
        }
    }
    if escaped {
        current.push('\\');
    }
    fields.push(current);
    fields
}

/// Choose the primary bar network icon and connection label from `nmcli -t` output.
pub fn network_state(raw: &str, airplane: bool) -> (&'static str, String) {
    if airplane {
        return ("kanso-airplane-symbolic", "Airplane mode on".to_string());
    }
    let mut ethernet: Option<String> = None;
    let mut wifi: Option<String> = None;
    for line in raw.lines() {
        let fields = nm_fields(line);
        if fields.len() != 4 {
            continue;
        }
        let kind = fields[1].as_str();
        let state = fields[2].as_str();
        if state != "connected" {
            continue;
        }
        if kind == "ethernet" && ethernet.is_none() {
            ethernet = Some(fields[3].clone());
        } else if kind == "wifi" && wifi.is_none() {
            wifi = Some(fields[3].clone());
        }
    }
    if let Some(conn) = ethernet {
        ("kanso-ethernet-symbolic", conn)
    } else if let Some(conn) = wifi {
        ("kanso-wifi-symbolic", conn)
    } else {
        ("kanso-offline-symbolic", "Not connected".to_string())
    }
}

/// Human-readable device status line used by the network popup (`None` hides virtual Ethernet).
pub fn device_description(device: &NetworkDevice<'_>, wifi_enabled: bool) -> Option<String> {
    let connection = device.connection.trim();
    if device.state == "connected" {
        let label = if connection.is_empty() || connection == "--" {
            "Connected"
        } else {
            connection
        };
        return Some(format!("{label} · Connected"));
    }
    if device.device_type == "wifi" {
        if !wifi_enabled {
            return Some("Wi-Fi is off".to_string());
        }
        return Some(match device.state {
            "unavailable" => "Wi-Fi is unavailable".to_string(),
            "unmanaged" => "Wi-Fi adapter is not controlled by NetworkManager".to_string(),
            "disconnected" => "Wi-Fi is not connected".to_string(),
            "connecting" => "Connecting to Wi-Fi…".to_string(),
            other => format!("Wi-Fi · {other}"),
        });
    }
    None
}

/// Arbitrate bar center content: playing media wins over active window title on the same output.
pub fn center_content(inputs: &CenterInputs<'_>) -> (&'static str, String) {
    if inputs.media_playing {
        let mut parts = Vec::new();
        if let Some(artist) = inputs.media_artist.map(str::trim).filter(|s| !s.is_empty()) {
            parts.push(artist);
        }
        if let Some(title) = inputs.media_title.map(str::trim).filter(|s| !s.is_empty()) {
            parts.push(title);
        }
        let text = if parts.is_empty() {
            "Now playing".to_string()
        } else {
            parts.join(" · ")
        };
        return ("media", text);
    }
    if inputs.active_monitor.is_some()
        && inputs.active_monitor == inputs.monitor_id
        && inputs.active_workspace.is_some()
        && inputs.active_workspace == inputs.monitor_workspace
        && let Some(title) = inputs.active_title.filter(|t| !t.is_empty())
    {
        return ("title", title.to_string());
    }
    ("", String::new())
}

/// Run a short read-only CLI command returning trimmed stdout on exit 0.
fn run_optional(program: &str, args: &[&str]) -> String {
    let Ok(output) = Command::new(program)
        .args(args)
        .env("LC_ALL", "C.UTF-8")
        .stdin(Stdio::null())
        .output()
    else {
        return String::new();
    };
    if output.status.success() {
        String::from_utf8_lossy(&output.stdout).trim().to_string()
    } else {
        String::new()
    }
}

/// Read default sink volume text via `wpctl get-volume @DEFAULT_AUDIO_SINK@`.
pub fn read_volume_raw() -> String {
    run_optional("wpctl", &["get-volume", "@DEFAULT_AUDIO_SINK@"])
}

/// Read NetworkManager terse device status lines via `nmcli`.
pub fn read_network_raw() -> String {
    run_optional(
        "nmcli",
        &["-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device"],
    )
}

fn is_system_battery_path(path: &Path) -> bool {
    let Ok(kind) = fs::read_to_string(path.join("type")) else {
        return false;
    };
    if kind.trim() != "Battery" {
        return false;
    }
    if let Ok(scope) = fs::read_to_string(path.join("scope"))
        && scope.trim() == "Device"
    {
        return false;
    }
    if let Ok(present) = fs::read_to_string(path.join("present"))
        && present.trim() == "0"
    {
        return false;
    }
    true
}

fn has_system_battery(root: &Path) -> bool {
    let Ok(entries) = fs::read_dir(root) else {
        return false;
    };
    entries.flatten().any(|entry| is_system_battery_path(&entry.path()))
}

fn charger_connected(root: &Path) -> bool {
    let Ok(entries) = fs::read_dir(root) else {
        return false;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        let Ok(kind) = fs::read_to_string(path.join("type")) else {
            continue;
        };
        if kind.trim() == "Battery" {
            continue;
        }
        if let Ok(online) = fs::read_to_string(path.join("online"))
            && online.trim() == "1"
        {
            return true;
        }
    }
    false
}

fn battery_emergency(root: &Path, emergency_percent: u8) -> bool {
    if charger_connected(root) {
        return false;
    }
    let Ok(entries) = fs::read_dir(root) else {
        return false;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        // Any system battery name (BAT0, BAT1, BATC, BATT, CMB0, ...) counts;
        // name-prefix guessing would miss some laptops and could mistake a
        // peripheral battery for the main one.
        if !is_system_battery_path(&path) {
            continue;
        }
        let Ok(status) = fs::read_to_string(path.join("status")) else {
            continue;
        };
        let Ok(cap_raw) = fs::read_to_string(path.join("capacity")) else {
            continue;
        };
        let Ok(cap) = cap_raw.trim().parse::<u8>() else {
            continue;
        };
        if status.trim() == "Discharging" && cap <= emergency_percent {
            return true;
        }
    }
    false
}

/// Compute the optional device-status badge from sysfs and active monitor names.
pub fn read_device_mode(external_monitor_active: bool) -> Option<DeviceModeState> {
    let emergency_percent = env::var("DOTFILES_EMERGENCY_PERCENT")
        .ok()
        .and_then(|v| v.parse::<u8>().ok())
        .unwrap_or(15);
    let power_root = env::var_os("DOTFILES_POWER_SUPPLY_ROOT")
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("/sys/class/power_supply"));
    read_device_mode_from(&power_root, external_monitor_active, emergency_percent)
}

/// Determine whether a Hyprland monitor name counts as an external display for desk mode.
pub fn is_external_monitor_name(name: &str) -> bool {
    !(name.starts_with("eDP-")
        || name.starts_with("LVDS-")
        || name.starts_with("DSI-")
        || name.starts_with("HEADLESS")
        || name.starts_with("WL-")
        || name.starts_with("X11-"))
}

/// Testable core for `read_device_mode`.
pub fn read_device_mode_from(
    power_root: &Path,
    external_monitor_active: bool,
    emergency_percent: u8,
) -> Option<DeviceModeState> {
    if !has_system_battery(power_root) {
        return None;
    }
    let (mode, tooltip) = if battery_emergency(power_root, emergency_percent) {
        ("emergency", "Battery saver active")
    } else if external_monitor_active {
        ("desk", "External display active")
    } else {
        ("laptop", "Built-in display only")
    };
    Some(DeviceModeState {
        mode: mode.to_owned(),
        icon_name: format!("kanso-battery-mode-{mode}-auto"),
        tooltip: tooltip.to_owned(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    struct TempDir(PathBuf);

    impl TempDir {
        fn new(prefix: &str) -> Self {
            let nanos = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .map(|d| d.as_nanos())
                .unwrap_or(0);
            let dir = std::env::temp_dir().join(format!(
                "kanso-shell-status-{prefix}-{}-{nanos}",
                std::process::id()
            ));
            let _ = fs::create_dir_all(&dir);
            Self(dir)
        }
    }

    impl Drop for TempDir {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn batteries_filters_devices_and_out_of_range() {
        let tmp = TempDir::new("bat");
        let bat0 = tmp.0.join("BAT0");
        fs::create_dir_all(&bat0).expect("mkdir bat0");
        fs::write(bat0.join("type"), "Battery").expect("write");
        fs::write(bat0.join("scope"), "System").expect("write");
        fs::write(bat0.join("capacity"), "62").expect("write");
        fs::write(bat0.join("status"), "Charging\n").expect("write");

        let mouse = tmp.0.join("mouse");
        fs::create_dir_all(&mouse).expect("mkdir mouse");
        fs::write(mouse.join("type"), "Battery").expect("write");
        fs::write(mouse.join("scope"), "Device").expect("write");
        fs::write(mouse.join("capacity"), "4").expect("write");
        fs::write(mouse.join("status"), "Discharging").expect("write");

        let bat1 = tmp.0.join("BAT1");
        fs::create_dir_all(&bat1).expect("mkdir bat1");
        fs::write(bat1.join("type"), "Battery").expect("write");
        fs::write(bat1.join("capacity"), "200").expect("write");
        fs::write(bat1.join("status"), "Unknown").expect("write");

        let actual = batteries_from(&tmp.0);
        assert_eq!(
            actual,
            vec![BatteryInfo {
                name: "BAT0".to_string(),
                capacity: 62,
                status: "Charging".to_string(),
            }]
        );
        assert_eq!(battery_icon(&actual), "kanso-charge-2-symbolic");
        let mut discharging = actual.clone();
        discharging[0].status = "Discharging".to_string();
        assert_eq!(battery_icon(&discharging), "kanso-battery-2-symbolic");
        assert_eq!(battery_icon(&[]), "kanso-battery-0-symbolic");
        assert_eq!(
            battery_state(&[]),
            BatteryState {
                capacity: 0,
                fraction: 0.0,
                charging: false,
                tone: BatteryTone::Normal
            }
        );
    }

    #[test]
    fn battery_tones_follow_boundaries() {
        for (cap, expected_tone) in [
            (0, BatteryTone::Critical),
            (9, BatteryTone::Critical),
            (10, BatteryTone::Low),
            (19, BatteryTone::Low),
            (20, BatteryTone::Normal),
            (100, BatteryTone::Normal),
        ] {
            let state = battery_state(&[BatteryInfo {
                name: "BAT0".to_string(),
                capacity: cap,
                status: "Discharging".to_string(),
            }]);
            assert_eq!(state.tone, expected_tone);
            assert!((state.fraction - f64::from(cap) / 100.0).abs() < 1e-9);
            assert!(!state.charging);
        }
    }

    #[test]
    fn cpu_temperature_prefers_package_and_tdie() {
        let tmp = TempDir::new("temp");
        let hw0 = tmp.0.join("hwmon/hwmon0");
        let hw1 = tmp.0.join("hwmon/hwmon1");
        let tz0 = tmp.0.join("thermal/thermal_zone0");
        fs::create_dir_all(&hw0).expect("mkdir");
        fs::create_dir_all(&hw1).expect("mkdir");
        fs::create_dir_all(&tz0).expect("mkdir");

        fs::write(hw0.join("name"), "coretemp").expect("w");
        fs::write(hw0.join("temp1_label"), "Package id 0").expect("w");
        fs::write(hw0.join("temp1_input"), "49000").expect("w");
        fs::write(hw0.join("temp2_label"), "Core 0").expect("w");
        fs::write(hw0.join("temp2_input"), "55000").expect("w");

        fs::write(hw1.join("name"), "iwlwifi").expect("w");
        fs::write(hw1.join("temp1_input"), "100000").expect("w");

        fs::write(tz0.join("type"), "SEN5").expect("w");
        fs::write(tz0.join("temp"), "128050").expect("w");

        assert_eq!(cpu_temperature_from(&tmp.0), Some(49.0));

        // AMD Tdie wins over Tctl
        let amd = TempDir::new("amd");
        let k10 = amd.0.join("hwmon/hwmon0");
        fs::create_dir_all(&k10).expect("mkdir");
        fs::write(k10.join("name"), "k10temp").expect("w");
        fs::write(k10.join("temp1_label"), "Tctl").expect("w");
        fs::write(k10.join("temp1_input"), "75000").expect("w");
        fs::write(k10.join("temp2_label"), "Tdie").expect("w");
        fs::write(k10.join("temp2_input"), "55000").expect("w");
        assert_eq!(cpu_temperature_from(&amd.0), Some(55.0));

        // Thermal fallback + >120C ignored
        let fb = TempDir::new("fb");
        let t0 = fb.0.join("thermal/thermal_zone0");
        let t1 = fb.0.join("thermal/thermal_zone1");
        fs::create_dir_all(&t0).expect("mkdir");
        fs::create_dir_all(&t1).expect("mkdir");
        fs::write(t0.join("type"), "acpitz").expect("w");
        fs::write(t0.join("temp"), "128050").expect("w");
        assert_eq!(cpu_temperature_from(&fb.0), None);
        fs::write(t1.join("type"), "x86_pkg_temp").expect("w");
        fs::write(t1.join("temp"), "48000").expect("w");
        assert_eq!(cpu_temperature_from(&fb.0), Some(48.0));
        fs::write(t1.join("temp"), "128050").expect("w");
        assert_eq!(cpu_temperature_from(&fb.0), None);
    }

    #[test]
    fn workspace_groups_follow_visible_bars_and_workspace_ownership() {
        use crate::platform::hyprland::{HyprClient, HyprMonitor, HyprWorkspace, WorkspaceRef};

        let mut snapshot = HyprSnapshot {
            monitors: vec![
                HyprMonitor {
                    id: 2, name: "HDMI-A-1".into(), x: 1920, focused: true,
                    active_workspace: WorkspaceRef { id: 8, ..Default::default() },
                    ..Default::default()
                },
                HyprMonitor {
                    id: 1, name: "eDP-1".into(),
                    active_workspace: WorkspaceRef { id: 6, ..Default::default() },
                    ..Default::default()
                },
            ],
            ..Default::default()
        };
        for (id, connector, monitor) in [
            (5, "eDP-1", 1), (3, "eDP-1", 1), (1, "eDP-1", 1),
            (7, "HDMI-A-1", 2), (4, "HDMI-A-1", 2), (-99, "eDP-1", 1),
        ] {
            snapshot.clients.push(HyprClient {
                mapped: true, monitor,
                workspace: WorkspaceRef { id, ..Default::default() },
                ..Default::default()
            });
            snapshot.workspaces.push(HyprWorkspace { id, monitor: connector.into(), windows: 1, ..Default::default() });
        }
        let builtin = WorkspaceGroup { monitor: "eDP-1".into(), ids: vec![1, 3, 5, 6] };
        let external = WorkspaceGroup { monitor: "HDMI-A-1".into(), ids: vec![4, 7, 8] };
        assert_eq!(workspace_groups(&snapshot, "HDMI-A-1", true), [external.clone(), builtin.clone()]);
        assert_eq!(selected_bar_workspace(&snapshot, &workspace_groups(&snapshot, "eDP-1", true), 6), 8);
        assert_eq!(selected_bar_workspace(&snapshot, &workspace_groups(&snapshot, "eDP-1", false), 6), 6);
        assert_eq!(workspace_groups(&snapshot, "eDP-1", false), [builtin]);
        assert_eq!(workspace_groups(&snapshot, "HDMI-A-1", false), [external]);

        // Hyprland can report the moved workspace before its clients' output changes.
        snapshot.workspaces[0].monitor = "HDMI-A-1".into();
        assert_eq!(workspace_groups(&snapshot, "eDP-1", false)[0].ids, [1, 3, 6]);
        assert_eq!(workspace_groups(&snapshot, "HDMI-A-1", false)[0].ids, [4, 5, 7, 8]);

        snapshot.monitors[0].disabled = true;
        assert_eq!(workspace_groups(&snapshot, "eDP-1", true), [
            WorkspaceGroup { monitor: "eDP-1".into(), ids: vec![1, 3, 4, 5, 6, 7] },
        ]);
    }

    #[test]
    fn workspace_ids_filters_empty_and_special() {
        let wss = vec![
            WorkspaceItem { id: 1, windows: 0 },
            WorkspaceItem { id: 2, windows: 0 },
            WorkspaceItem { id: 7, windows: 1 },
            WorkspaceItem {
                id: -99,
                windows: 2,
            },
            WorkspaceItem {
                id: 11,
                windows: 3,
            },
        ];
        assert_eq!(workspace_ids(&[], 1), vec![1]);
        assert_eq!(workspace_ids(&wss, 3), vec![3, 7, 11]);
        assert_eq!(workspace_ids(&wss, 7), vec![7, 11]);
    }

    #[test]
    fn network_state_prefers_ethernet_and_handles_escapes() {
        assert_eq!(
            network_state("enp0s1:ethernet:connected:LAN", true),
            ("kanso-airplane-symbolic", "Airplane mode on".to_string()),
        );
        assert_eq!(
            network_state("wlan0:wifi:connected:Home\\:wifi\nlo:loopback:connected:lo", false),
            ("kanso-wifi-symbolic", "Home:wifi".to_string())
        );
        assert_eq!(
            network_state("wlan0:wifi:connected:Home\nenp0s1:ethernet:connected:LAN", false),
            ("kanso-ethernet-symbolic", "LAN".to_string())
        );
        assert_eq!(
            network_state("lo:loopback:connected:lo", false),
            ("kanso-offline-symbolic", "Not connected".to_string())
        );
    }

    #[test]
    fn device_description_hides_disconnected_ethernet() {
        assert_eq!(
            device_description(
                &NetworkDevice {
                    device_type: "ethernet",
                    state: "disconnected",
                    connection: "",
                },
                true
            ),
            None
        );
        assert_eq!(
            device_description(
                &NetworkDevice {
                    device_type: "wifi",
                    state: "connected",
                    connection: "Home",
                },
                true
            ),
            Some("Home · Connected".to_string())
        );
        assert_eq!(
            device_description(
                &NetworkDevice {
                    device_type: "wifi",
                    state: "unavailable",
                    connection: "",
                },
                false
            ),
            Some("Wi-Fi is off".to_string())
        );
    }

    #[test]
    fn center_content_media_wins_over_title() {
        let mut inputs = CenterInputs {
            active_monitor: Some(0),
            active_workspace: Some(4),
            active_title: Some("Editor"),
            monitor_id: Some(0),
            monitor_workspace: Some(4),
            media_playing: true,
            media_artist: Some("Artist"),
            media_title: Some("Song"),
        };
        assert_eq!(
            center_content(&inputs),
            ("media", "Artist · Song".to_string())
        );
        inputs.media_playing = false;
        assert_eq!(center_content(&inputs), ("title", "Editor".to_string()));
        inputs.active_workspace = Some(1);
        assert_eq!(center_content(&inputs), ("", String::new()));
    }

    #[test]
    fn device_status_follows_battery_and_display_state() {
        let tmp = TempDir::new("devmode");
        let power = tmp.0.join("power");
        assert!(read_device_mode_from(&power, true, 15).is_none());
        let battery = power.join("BAT0");
        fs::create_dir_all(&battery).expect("mkdir");
        fs::write(battery.join("type"), "Battery").expect("w");
        fs::write(battery.join("status"), "Discharging").expect("w");
        fs::write(battery.join("capacity"), "12").expect("w");

        let emergency = read_device_mode_from(&power, false, 15).expect("mode");
        assert_eq!(emergency.mode, "emergency");
        assert_eq!(emergency.icon_name, "kanso-battery-mode-emergency-auto");
        assert_eq!(emergency.tooltip, "Battery saver active");

        fs::write(battery.join("status"), "Charging").expect("w");
        let desk = read_device_mode_from(&power, true, 15).expect("mode");
        assert_eq!(desk.mode, "desk");
        assert_eq!(desk.icon_name, "kanso-battery-mode-desk-auto");
        assert_eq!(desk.tooltip, "External display active");
    }

    #[test]
    fn device_status_handles_bat1_batt_and_no_battery_desktop() {
        // BAT1-only / BATT-named batteries are recognised by sysfs type, not name.
        for name in ["BAT1", "BATT"] {
            let tmp = TempDir::new("devmode-alt");
            let power = tmp.0.join("power");
            let battery = power.join(name);
            fs::create_dir_all(&battery).expect("mkdir");
            fs::write(battery.join("type"), "Battery").expect("w");
            fs::write(battery.join("scope"), "System").expect("w");
            fs::write(battery.join("status"), "Discharging").expect("w");
            fs::write(battery.join("capacity"), "10").expect("w");
            let mode = read_device_mode_from(&power, false, 15).expect("mode");
            assert_eq!(mode.mode, "emergency", "{name} should trigger emergency");
        }
        // No-battery desktop (only a peripheral battery): no badge, no error.
        let tmp = TempDir::new("devmode-desktop");
        let power = tmp.0.join("power");
        let peripheral = power.join("hidpp_battery_0");
        fs::create_dir_all(&peripheral).expect("mkdir");
        fs::write(peripheral.join("type"), "Battery").expect("w");
        fs::write(peripheral.join("scope"), "Device").expect("w");
        fs::write(peripheral.join("status"), "Discharging").expect("w");
        fs::write(peripheral.join("capacity"), "5").expect("w");
        assert!(read_device_mode_from(&power, true, 15).is_none());
    }
}
