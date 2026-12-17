//! Hardware control backends (sound, network, BlueZ, power profiles, device mode, CPU, media).

use std::cell::RefCell;
use std::cmp::Reverse;
use std::collections::{HashMap, HashSet};
use std::env;
use std::fmt;
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::rc::Rc;
use std::time::{Duration, Instant};

use gio::prelude::*;
use glib::variant::FromVariant;
use serde::{Deserialize, Serialize};
use serde_json::Value;

const BLUEZ_SERVICE: &str = "org.bluez";
const BLUEZ_AGENT_MANAGER_PATH: &str = "/org/bluez";
const BLUEZ_AGENT_MANAGER_IFACE: &str = "org.bluez.AgentManager1";
const BLUEZ_ADAPTER_IFACE: &str = "org.bluez.Adapter1";
const BLUEZ_DEVICE_IFACE: &str = "org.bluez.Device1";
pub const BLUEZ_AGENT_PATH: &str = "/org/kanso_os/SettingsAgent";

const AGENT_XML: &str = r#"<node><interface name="org.bluez.Agent1">
<method name="Release"/>
<method name="RequestPinCode"><arg type="o" direction="in"/><arg type="s" direction="out"/></method>
<method name="DisplayPinCode"><arg type="o" direction="in"/><arg type="s" direction="in"/></method>
<method name="RequestPasskey"><arg type="o" direction="in"/><arg type="u" direction="out"/></method>
<method name="DisplayPasskey"><arg type="o" direction="in"/><arg type="u" direction="in"/><arg type="q" direction="in"/></method>
<method name="RequestConfirmation"><arg type="o" direction="in"/><arg type="u" direction="in"/></method>
<method name="RequestAuthorization"><arg type="o" direction="in"/></method>
<method name="AuthorizeService"><arg type="o" direction="in"/><arg type="s" direction="in"/></method>
<method name="Cancel"/>
</interface></node>"#;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ControlError {
    pub message: String,
}

impl ControlError {
    pub fn new(message: impl Into<String>) -> Self {
        Self {
            message: message.into(),
        }
    }
}

impl fmt::Display for ControlError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.message)
    }
}

impl std::error::Error for ControlError {}

impl From<std::io::Error> for ControlError {
    fn from(err: std::io::Error) -> Self {
        Self::new(err.to_string())
    }
}

impl From<glib::Error> for ControlError {
    fn from(err: glib::Error) -> Self {
        Self::new(err.message().to_string())
    }
}

impl From<serde_json::Error> for ControlError {
    fn from(err: serde_json::Error) -> Self {
        Self::new(err.to_string())
    }
}

/// Resolve the Kanso OS repository root (`KANSO_DESKTOP_ROOT`, relative to exe,
/// `~/.local/share/kanso/source`, or compile-time manifest parent).
pub fn repo_root() -> PathBuf {
    if let Ok(explicit) = env::var("KANSO_DESKTOP_ROOT")
        && !explicit.is_empty()
    {
        return PathBuf::from(explicit);
    }
    if let Ok(exe) = env::current_exe()
        && let Ok(resolved) = exe.canonicalize()
    {
        for ancestor in resolved.ancestors() {
            if ancestor.join("scripts/settings_backend.py").is_file() {
                return ancestor.to_path_buf();
            }
        }
    }
    if let Some(home) = env::var_os("HOME") {
        let installed = PathBuf::from(home).join(".local/share/kanso/source");
        if installed.join("scripts/settings_backend.py").is_file() {
            return installed;
        }
    }
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .and_then(Path::parent)
        .map(Path::to_path_buf)
        .unwrap_or_else(|| PathBuf::from("."))
}

fn resolve_scripts_dir(
    env_root: Option<&Path>,
    exe_path: Option<&Path>,
    home_dir: Option<&Path>,
    packaged_lib: &Path,
) -> PathBuf {
    if let Some(explicit) = env_root
        && !explicit.as_os_str().is_empty()
    {
        return explicit.join("scripts");
    }
    if let Some(exe) = exe_path
        && let Ok(resolved) = exe.canonicalize()
    {
        for ancestor in resolved.ancestors() {
            if ancestor.join("scripts/settings_backend.py").is_file() {
                return ancestor.join("scripts");
            }
        }
    }
    if let Some(home) = home_dir {
        let installed = home.join(".local/share/kanso/source/scripts");
        if installed.join("settings_backend.py").is_file() {
            return installed;
        }
    }
    let packaged = packaged_lib.join("scripts");
    if packaged.join("settings_backend.py").is_file() {
        return packaged;
    }
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .and_then(Path::parent)
        .map(|root| root.join("scripts"))
        .unwrap_or_else(|| packaged)
}

/// Resolve the runtime scripts directory (`<checkout>/scripts`,
/// `~/.local/share/kanso/source/scripts`, or packaged `/usr/lib/kanso/scripts`).
pub fn scripts_dir() -> PathBuf {
    let env_root = env::var_os("KANSO_DESKTOP_ROOT").map(PathBuf::from);
    let exe_path = env::current_exe().ok();
    let home_dir = env::var_os("HOME").map(PathBuf::from);
    resolve_scripts_dir(
        env_root.as_deref(),
        exe_path.as_deref(),
        home_dir.as_deref(),
        Path::new("/usr/lib/kanso"),
    )
}

fn state_dir() -> PathBuf {
    env::var_os("HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("/tmp"))
        .join(".local/state/kanso")
}

fn run_command(program: &str, args: &[&str], timeout: Duration) -> Result<String, ControlError> {
    run_command_with_input(program, args, timeout, None)
}

fn run_command_with_input(
    program: &str,
    args: &[&str],
    timeout: Duration,
    input: Option<&str>,
) -> Result<String, ControlError> {
    let mut child = Command::new(program)
        .args(args)
        .env("LC_ALL", "C.UTF-8")
        .stdin(if input.is_some() {
            Stdio::piped()
        } else {
            Stdio::null()
        })
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|err| {
            if err.kind() == std::io::ErrorKind::NotFound {
                ControlError::new(format!("{program} is not installed."))
            } else {
                ControlError::new(err.to_string())
            }
        })?;

    if let Some(input) = input {
        let result = child
            .stdin
            .take()
            .expect("piped stdin")
            .write_all(input.as_bytes());
        if let Err(err) = result {
            let _ = child.kill();
            let _ = child.wait();
            return Err(err.into());
        }
    }

    let mut stdout_pipe = child.stdout.take();
    let mut stderr_pipe = child.stderr.take();
    let stdout_handle = std::thread::spawn(move || -> Vec<u8> {
        let mut buf = Vec::new();
        if let Some(ref mut pipe) = stdout_pipe {
            let _ = std::io::Read::read_to_end(pipe, &mut buf);
        }
        buf
    });
    let stderr_handle = std::thread::spawn(move || -> Vec<u8> {
        let mut buf = Vec::new();
        if let Some(ref mut pipe) = stderr_pipe {
            let _ = std::io::Read::read_to_end(pipe, &mut buf);
        }
        buf
    });

    let deadline = Instant::now() + timeout;
    let status = loop {
        match child.try_wait()? {
            Some(status) => break status,
            None => {
                if Instant::now() >= deadline {
                    let _ = child.kill();
                    let _ = child.wait();
                    let _ = stdout_handle.join();
                    let _ = stderr_handle.join();
                    return Err(ControlError::new(
                        "The service did not respond in time. Try again.",
                    ));
                }
                std::thread::sleep(Duration::from_millis(15));
            }
        }
    };

    let stdout_bytes = stdout_handle.join().unwrap_or_default();
    let stderr_bytes = stderr_handle.join().unwrap_or_default();
    let stdout = String::from_utf8_lossy(&stdout_bytes).trim().to_string();
    let stderr = String::from_utf8_lossy(&stderr_bytes).trim().to_string();

    if !status.success() {
        let raw = if !stderr.is_empty() {
            stderr
        } else if !stdout.is_empty() {
            stdout
        } else {
            "The service could not apply this change.".to_string()
        };
        let raw = if let Some(input) = input {
            raw.replace(input.trim_end_matches('\n'), "[hidden]")
        } else {
            raw
        };
        let clipped: String = raw.chars().take(500).collect();
        return Err(ControlError::new(clipped));
    }

    Ok(stdout)
}

/// Run a blocking operation on `gio`'s thread pool and deliver its result to `callback`
/// on the GTK main loop.
pub fn spawn_control<T, F, C>(work: F, callback: C)
where
    T: Send + 'static,
    F: FnOnce() -> T + Send + 'static,
    C: FnOnce(T) + 'static,
{
    glib::MainContext::default().spawn_local(async move {
        match gio::spawn_blocking(work).await {
            Ok(result) => callback(result),
            Err(err) => {
                eprintln!("Control background task panicked: {err:?}");
            }
        }
    });
}

// ============================================================================
// 1. Sound (pactl)
// ============================================================================

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "kebab-case")]
pub enum AudioKind {
    Sink,
    Source,
    SinkInput,
}

impl AudioKind {
    fn pactl_noun(self) -> &'static str {
        match self {
            Self::Sink => "sink",
            Self::Source => "source",
            Self::SinkInput => "sink-input",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct AudioPort {
    pub name: String,
    pub description: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct AudioDevice {
    pub id: String,
    pub name: String,
    pub volume: u8,
    pub mute: bool,
    pub default: bool,
    pub ports: Vec<AudioPort>,
    pub port: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct AudioApp {
    pub id: String,
    pub name: String,
    pub volume: u8,
    pub mute: bool,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct SoundState {
    pub outputs: Vec<AudioDevice>,
    pub inputs: Vec<AudioDevice>,
    pub apps: Vec<AudioApp>,
}

pub fn parse_pactl_volume(volume: &Value) -> u8 {
    let Some(map) = volume.as_object() else {
        return 0;
    };
    let mut sum = 0.0_f64;
    let mut count = 0_usize;
    for channel in map.values() {
        let Some(obj) = channel.as_object() else {
            continue;
        };
        let raw = obj.get("value").and_then(|v| {
            v.as_i64()
                .or_else(|| v.as_str().and_then(|s| s.trim().parse::<i64>().ok()))
        });
        if let Some(val) = raw {
            sum += (val as f64) / 65536.0 * 100.0;
            count += 1;
        }
    }
    if count == 0 {
        0
    } else {
        (sum / count as f64).round().clamp(0.0, 255.0) as u8
    }
}

pub fn parse_pactl_ports(value: Option<&Value>) -> Vec<AudioPort> {
    let Some(val) = value else {
        return Vec::new();
    };
    let mut ports = Vec::new();
    match val {
        Value::Array(items) => {
            for item in items {
                let Some(obj) = item.as_object() else {
                    continue;
                };
                let name = obj
                    .get("name")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .to_string();
                if name.is_empty() {
                    continue;
                }
                let description = obj
                    .get("description")
                    .and_then(Value::as_str)
                    .filter(|s| !s.is_empty())
                    .unwrap_or(&name)
                    .to_string();
                ports.push(AudioPort { name, description });
            }
        }
        Value::Object(map) => {
            for (name, details) in map {
                if name.is_empty() {
                    continue;
                }
                let description = details
                    .as_object()
                    .and_then(|d| d.get("description"))
                    .and_then(Value::as_str)
                    .filter(|s| !s.is_empty())
                    .unwrap_or(name)
                    .to_string();
                ports.push(AudioPort {
                    name: name.clone(),
                    description,
                });
            }
        }
        _ => {}
    }
    ports
}

pub fn parse_pactl_devices(raw_json: &str, default_name: &str) -> Result<Vec<AudioDevice>, ControlError> {
    if raw_json.trim().is_empty() {
        return Ok(Vec::new());
    }
    let parsed: Value = serde_json::from_str(raw_json)?;
    let Some(items) = parsed.as_array() else {
        return Ok(Vec::new());
    };
    let mut out = Vec::new();
    for item in items {
        let Some(obj) = item.as_object() else {
            continue;
        };
        let id = obj
            .get("name")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        if id.ends_with(".monitor") {
            continue;
        }
        let name = obj
            .get("description")
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
            .or_else(|| obj.get("name").and_then(Value::as_str).filter(|s| !s.is_empty()))
            .unwrap_or("Audio device")
            .to_string();
        let volume = obj.get("volume").map(parse_pactl_volume).unwrap_or(0);
        let mute = obj.get("mute").and_then(Value::as_bool).unwrap_or(false);
        let ports = parse_pactl_ports(obj.get("ports"));
        let port = obj
            .get("active_port")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        out.push(AudioDevice {
            default: !default_name.is_empty() && id == default_name,
            id,
            name,
            volume,
            mute,
            ports,
            port,
        });
    }
    Ok(out)
}

pub fn parse_pactl_sink_inputs(raw_json: &str) -> Result<Vec<AudioApp>, ControlError> {
    if raw_json.trim().is_empty() {
        return Ok(Vec::new());
    }
    let parsed: Value = serde_json::from_str(raw_json)?;
    let Some(items) = parsed.as_array() else {
        return Ok(Vec::new());
    };
    let mut apps = Vec::new();
    for item in items {
        let Some(obj) = item.as_object() else {
            continue;
        };
        let id = match obj.get("index") {
            Some(Value::Number(n)) => n.to_string(),
            Some(Value::String(s)) => s.clone(),
            _ => String::new(),
        };
        let name = obj
            .get("properties")
            .and_then(Value::as_object)
            .and_then(|props| props.get("application.name"))
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
            .unwrap_or("Application")
            .to_string();
        let volume = obj.get("volume").map(parse_pactl_volume).unwrap_or(0);
        let mute = obj.get("mute").and_then(Value::as_bool).unwrap_or(false);
        apps.push(AudioApp {
            id,
            name,
            volume,
            mute,
        });
    }
    Ok(apps)
}

pub fn read_sound() -> Result<SoundState, ControlError> {
    let read_kind = |noun: &str, plural: &str| -> Vec<AudioDevice> {
        let default = run_command("pactl", &[&format!("get-default-{noun}")], Duration::from_secs(6))
            .unwrap_or_default();
        let raw = run_command("pactl", &["-f", "json", "list", plural], Duration::from_secs(6))
            .unwrap_or_default();
        parse_pactl_devices(&raw, &default).unwrap_or_default()
    };
    let outputs = read_kind("sink", "sinks");
    let inputs = read_kind("source", "sources");
    let raw_apps = run_command("pactl", &["-f", "json", "list", "sink-inputs"], Duration::from_secs(6))
        .unwrap_or_default();
    let apps = parse_pactl_sink_inputs(&raw_apps).unwrap_or_default();
    Ok(SoundState {
        outputs,
        inputs,
        apps,
    })
}

pub fn set_audio_volume(kind: AudioKind, target: &str, volume: i32) -> Result<(), ControlError> {
    let clamped = volume.clamp(0, 100);
    let pct = format!("{clamped}%");
    let cmd = format!("set-{}-volume", kind.pactl_noun());
    run_command("pactl", &[&cmd, target, &pct], Duration::from_secs(6))?;
    Ok(())
}

pub fn set_audio_mute(kind: AudioKind, target: &str, muted: bool) -> Result<(), ControlError> {
    let cmd = format!("set-{}-mute", kind.pactl_noun());
    let arg = if muted { "1" } else { "0" };
    run_command("pactl", &[&cmd, target, arg], Duration::from_secs(6))?;
    Ok(())
}

pub fn set_sink_volume(target: &str, volume: i32) -> Result<(), ControlError> {
    set_audio_volume(AudioKind::Sink, target, volume)
}

pub fn set_sink_mute(target: &str, muted: bool) -> Result<(), ControlError> {
    set_audio_mute(AudioKind::Sink, target, muted)
}

pub fn set_default_sink(target: &str) -> Result<(), ControlError> {
    run_command("pactl", &["set-default-sink", target], Duration::from_secs(6))?;
    Ok(())
}

pub fn set_source_volume(target: &str, volume: i32) -> Result<(), ControlError> {
    set_audio_volume(AudioKind::Source, target, volume)
}

pub fn set_source_mute(target: &str, muted: bool) -> Result<(), ControlError> {
    set_audio_mute(AudioKind::Source, target, muted)
}

pub fn set_default_source(target: &str) -> Result<(), ControlError> {
    run_command("pactl", &["set-default-source", target], Duration::from_secs(6))?;
    Ok(())
}

pub fn set_sink_input_volume(target: &str, volume: i32) -> Result<(), ControlError> {
    set_audio_volume(AudioKind::SinkInput, target, volume)
}

pub fn set_sink_input_mute(target: &str, muted: bool) -> Result<(), ControlError> {
    set_audio_mute(AudioKind::SinkInput, target, muted)
}

pub fn move_sink_input(input_id: &str, sink: &str) -> Result<(), ControlError> {
    run_command("pactl", &["move-sink-input", input_id, sink], Duration::from_secs(6))?;
    Ok(())
}

pub fn set_audio_port(kind: AudioKind, target: &str, port: &str) -> Result<(), ControlError> {
    if kind == AudioKind::SinkInput {
        return Err(ControlError::new("Unsupported sound control."));
    }
    let cmd = format!("set-{}-port", kind.pactl_noun());
    run_command("pactl", &[&cmd, target, port], Duration::from_secs(6))?;
    Ok(())
}

// ============================================================================
// 2. Network & Airplane Mode (nmcli + BlueZ)
// ============================================================================

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct NetworkDevice {
    pub device: String,
    #[serde(rename = "type")]
    pub kind: String,
    pub state: String,
    pub connection: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct WifiNetwork {
    pub ssid: String,
    pub signal: u8,
    pub security: String,
    pub bssid: String,
    pub device: String,
    pub active: bool,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ConnectionProfile {
    pub uuid: String,
    #[serde(rename = "type")]
    pub kind: String,
    pub name: String,
    pub device: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum RadioKind {
    Network,
    Bluetooth,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct RadioEntry {
    pub name: String,
    pub kind: RadioKind,
    pub radio: String,
    pub path: String,
    pub enabled: bool,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct AirplaneState {
    pub available: bool,
    pub enabled: bool,
    pub radios: Vec<RadioEntry>,
    pub reason: Option<String>,
    pub changed: Option<bool>,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct NetworkState {
    pub enabled: bool,
    pub devices: Vec<NetworkDevice>,
    pub networks: Vec<WifiNetwork>,
    pub profiles: Vec<ConnectionProfile>,
    pub wireless: bool,
    pub airplane: AirplaneState,
}

/// Split an `nmcli -t` line on unescaped `:` characters.
pub fn nm_fields(line: &str) -> Vec<String> {
    let mut fields = Vec::new();
    let mut field = String::new();
    let mut escape = false;
    for ch in line.chars() {
        if escape {
            field.push(ch);
            escape = false;
        } else if ch == '\\' {
            escape = true;
        } else if ch == ':' {
            fields.push(field);
            field = String::new();
        } else {
            field.push(ch);
        }
    }
    fields.push(field);
    fields
}

pub fn parse_nm_devices(raw: &str) -> Vec<NetworkDevice> {
    raw.lines()
        .filter_map(|line| {
            let fields = nm_fields(line);
            if fields.len() != 4 {
                return None;
            }
            let mut it = fields.into_iter();
            Some(NetworkDevice {
                device: it.next()?,
                kind: it.next()?,
                state: it.next()?,
                connection: it.next()?,
            })
        })
        .collect()
}

pub fn parse_wifi_networks(raw: &str) -> Vec<WifiNetwork> {
    let mut seen: HashSet<(String, String)> = HashSet::new();
    let mut networks = Vec::new();
    for line in raw.lines() {
        let fields = nm_fields(line);
        if fields.len() != 6 {
            continue;
        }
        let mut it = fields.into_iter();
        let (Some(active), Some(ssid), Some(signal), Some(security), Some(bssid), Some(device)) = (
            it.next(),
            it.next(),
            it.next(),
            it.next(),
            it.next(),
            it.next(),
        ) else {
            continue;
        };
        if ssid.is_empty() || !seen.insert((ssid.clone(), device.clone())) {
            continue;
        }
        let security = if security == "--" {
            String::new()
        } else {
            security
        };
        let signal = signal.trim().parse::<u16>().unwrap_or(0).min(100) as u8;
        networks.push(WifiNetwork {
            ssid,
            signal,
            security,
            bssid,
            device,
            active: active == "*",
        });
    }
    networks.sort_by_key(|item| (!item.active, Reverse(item.signal)));
    networks
}

pub fn parse_connection_profiles(raw: &str) -> Vec<ConnectionProfile> {
    raw.lines()
        .filter_map(|line| {
            let fields = nm_fields(line);
            if fields.len() != 4 {
                return None;
            }
            let mut it = fields.into_iter();
            Some(ConnectionProfile {
                uuid: it.next()?,
                kind: it.next()?,
                name: it.next()?,
                device: it.next()?,
            })
        })
        .collect()
}

pub fn device_description(device: &NetworkDevice, wifi_enabled: bool) -> Option<String> {
    if device.kind == "wifi" && !wifi_enabled {
        return Some("Wi-Fi is off".to_string());
    }
    let connection = device.connection.trim();
    if device.state == "connected" {
        let label = if connection.is_empty() || connection == "--" {
            if device.kind == "ethernet" { "Ethernet" } else { "Wi-Fi" }
        } else {
            connection
        };
        return Some(label.to_owned());
    }
    if device.kind == "wifi" {
        let text = match device.state.as_str() {
            "unavailable" => "Wi-Fi is unavailable".to_string(),
            "unmanaged" => "Wi-Fi adapter is not controlled by NetworkManager".to_string(),
            "disconnected" => "Wi-Fi is not connected".to_string(),
            "connecting" => "Connecting to Wi-Fi…".to_string(),
            other => format!("Wi-Fi · {other}"),
        };
        return Some(text);
    }
    None
}

pub fn read_network() -> Result<NetworkState, ControlError> {
    let dev_raw = run_command(
        "nmcli",
        &["-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"],
        Duration::from_secs(12),
    )?;
    let devices = parse_nm_devices(&dev_raw);
    let airplane = airplane_state(Some(&devices))?;
    let wifi_present = devices.iter().any(|device| device.kind == "wifi");
    let wifi = airplane.radios.iter().find(|radio| radio.radio == "wifi");
    let wireless = wifi_present || wifi.is_some();
    let enabled = if let Some(wifi) = wifi {
        wifi.enabled
    } else {
        wifi_present && run_command("nmcli", &["radio", "wifi"], Duration::from_secs(12))? == "enabled"
    };
    let networks = if enabled && wifi_present {
        let wifi_raw = run_command(
            "nmcli",
            &[
                "-t",
                "-f",
                "IN-USE,SSID,SIGNAL,SECURITY,BSSID,DEVICE",
                "device",
                "wifi",
                "list",
                "--rescan",
                "no",
            ],
            Duration::from_secs(12),
        )?;
        parse_wifi_networks(&wifi_raw)
    } else {
        Vec::new()
    };
    let prof_raw = run_command(
        "nmcli",
        &["-t", "-f", "UUID,TYPE,NAME,DEVICE", "connection", "show"],
        Duration::from_secs(12),
    )?;
    let profiles = parse_connection_profiles(&prof_raw);
    Ok(NetworkState {
        enabled,
        devices,
        networks,
        profiles,
        wireless,
        airplane,
    })
}

/// Passive network state reader safe for periodic background cache warming.
/// Uses `nmcli device wifi list --rescan no` so it never triggers an active radio scan.
pub fn read_network_cached_passive() -> Result<NetworkState, ControlError> {
    read_network()
}

pub fn airplane_state(devices: Option<&[NetworkDevice]>) -> Result<AirplaneState, ControlError> {
    let owned_devices;
    let devices = match devices {
        Some(list) => list,
        None => {
            let dev_raw = run_command(
                "nmcli",
                &["-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"],
                Duration::from_secs(12),
            )?;
            owned_devices = parse_nm_devices(&dev_raw);
            &owned_devices
        }
    };

    let radio_raw = run_command(
        "nmcli",
        &["-t", "-f", "WIFI-HW,WIFI,WWAN-HW,WWAN", "radio"],
        Duration::from_secs(12),
    )?;
    let fields = nm_fields(radio_raw.lines().next().unwrap_or(""));
    let [wifi_hw, wifi_sw, wwan_hw, wwan_sw] = fields.as_slice() else {
        return Err(ControlError::new("NetworkManager returned an invalid radio state."));
    };

    let mut radios = Vec::new();
    let rfkill = Path::new("/sys/class/rfkill");
    for (name, radio, kernel_type, present, hw, sw) in [
        (
            "Wi-Fi",
            "wifi",
            "wlan",
            devices.iter().any(|d| d.kind == "wifi"),
            wifi_hw,
            wifi_sw,
        ),
        (
            "Mobile broadband",
            "wwan",
            "wwan",
            devices.iter().any(|d| matches!(d.kind.as_str(), "gsm" | "cdma")),
            wwan_hw,
            wwan_sw,
        ),
    ] {
        let switches = radio_switches(rfkill, kernel_type);
        if !present && switches.is_none() {
            continue;
        }
        let blocked = switches.is_some_and(|switches| switches.all_blocked);
        if !blocked
            && (!matches!(hw.as_str(), "enabled" | "disabled")
                || !matches!(sw.as_str(), "enabled" | "disabled"))
        {
            return Ok(AirplaneState {
                reason: Some(format!("{name} radio state is unknown.")),
                ..Default::default()
            });
        }
        radios.push(RadioEntry {
            name: name.to_string(),
            kind: RadioKind::Network,
            radio: radio.to_string(),
            path: String::new(),
            enabled: !blocked && hw == "enabled" && sw == "enabled",
        });
    }

    if radio_switches(rfkill, "bluetooth").is_some_and(|switches| switches.all_blocked) {
        // A hardware switch can remove the adapter from BlueZ entirely.
        radios.push(RadioEntry {
            name: "Bluetooth".to_string(),
            kind: RadioKind::Bluetooth,
            radio: String::new(),
            path: String::new(),
            enabled: false,
        });
    } else {
        let adapters = match read_bluetooth() {
            Ok(bt) if !bt.adapters.is_empty() || !has_bluetooth_hardware() => bt.adapters,
            _ => {
                return Ok(AirplaneState {
                    reason: Some("Bluetooth adapter state is unknown.".to_string()),
                    ..Default::default()
                });
            }
        };
        radios.extend(adapters.into_iter().map(|adapter| RadioEntry {
            name: if adapter.alias.is_empty() {
                "Bluetooth".to_string()
            } else {
                adapter.alias
            },
            kind: RadioKind::Bluetooth,
            radio: String::new(),
            path: adapter.path,
            enabled: adapter.powered,
        }));
    }

    let available = !radios.is_empty();
    let enabled = available && radios.iter().all(|r| !r.enabled);
    Ok(AirplaneState {
        available,
        enabled,
        radios,
        reason: None,
        changed: None,
    })
}

struct RadioSwitches {
    all_blocked: bool,
    any_soft_blocked: bool,
}

fn radio_switches(root: &Path, kind: &str) -> Option<RadioSwitches> {
    let mut summary: Option<RadioSwitches> = None;
    for entry in fs::read_dir(root).ok()?.flatten() {
        let path = entry.path();
        let read = |name| fs::read_to_string(path.join(name)).ok();
        if !read("type").is_some_and(|value| value.trim() == kind) {
            continue;
        }
        let parse = |name| match read(name)?.trim() {
            "0" => Some(false),
            "1" => Some(true),
            _ => None,
        };
        let (Some(soft), Some(hard)) = (parse("soft"), parse("hard")) else {
            continue;
        };
        let switches = summary.get_or_insert(RadioSwitches {
            all_blocked: true,
            any_soft_blocked: false,
        });
        switches.all_blocked &= soft || hard;
        switches.any_soft_blocked |= soft;
    }
    summary
}

pub fn airplane_mode(enabled: bool) -> Result<AirplaneState, ControlError> {
    let before = airplane_state(None)?;
    if !before.available {
        return Err(ControlError::new(
            before.reason.as_deref().unwrap_or(
                "Airplane mode is unavailable: this device has no supported wireless radios.",
            ),
        ));
    }
    let mut failures = Vec::new();
    let net_radios: HashSet<&str> = before
        .radios
        .iter()
        .filter(|r| r.kind == RadioKind::Network)
        .map(|r| r.radio.as_str())
        .collect();
    for radio in net_radios {
        let arg = if enabled { "off" } else { "on" };
        if let Err(err) = run_command("nmcli", &["radio", radio, arg], Duration::from_secs(12)) {
            failures.push(err.message);
        }
    }
    if !enabled
        && radio_switches(Path::new("/sys/class/rfkill"), "bluetooth")
            .is_some_and(|switches| switches.any_soft_blocked)
        && let Err(err) = run_command("rfkill", &["unblock", "bluetooth"], Duration::from_secs(12))
    {
        failures.push(err.message);
    }
    match read_bluetooth() {
        Ok(bt) => {
            for adapter in bt.adapters.into_iter().filter(|a| a.powered == enabled) {
                if let Err(err) = bluetooth_power(&adapter.path, !enabled) {
                    failures.push(err.message);
                }
            }
        }
        Err(err) => failures.push(err.message),
    }
    let mut after = airplane_state(None)?;
    // Some radios may be released while others stay blocked by hardware.
    let changed = after.available && after.radios.iter().all(|r| r.enabled != enabled);
    after.changed = Some(changed && failures.is_empty());
    Ok(after)
}

pub fn wifi_enabled(enabled: bool) -> Result<(), ControlError> {
    let state = if enabled { "on" } else { "off" };
    run_command("nmcli", &["radio", "wifi", state], Duration::from_secs(12))?;
    Ok(())
}

pub fn wifi_scan() -> Result<(), ControlError> {
    run_command("nmcli", &["device", "wifi", "rescan"], Duration::from_secs(12))?;
    Ok(())
}

pub fn network_disconnect(device: &str) -> Result<(), ControlError> {
    run_command("nmcli", &["device", "disconnect", device], Duration::from_secs(12))?;
    Ok(())
}

pub fn connection_activate(uuid: &str) -> Result<(), ControlError> {
    run_command(
        "nmcli",
        &["--wait", "30", "connection", "up", "uuid", uuid],
        Duration::from_secs(35),
    )?;
    Ok(())
}

pub fn wifi_connect(
    bssid_or_ssid: &str,
    device: &str,
    password: &str,
    hidden: bool,
) -> Result<(), ControlError> {
    let mut args = vec![
        "--wait",
        "35",
        "device",
        "wifi",
        "connect",
        bssid_or_ssid,
        "ifname",
        device,
    ];
    if hidden {
        args.push("hidden");
        args.push("yes");
    }
    if password.is_empty() {
        run_command("nmcli", &args, Duration::from_secs(40))?;
        return Ok(());
    }
    if password.contains('\n') || password.contains('\r') {
        return Err(ControlError::new(
            "The password contains an unsupported line break.",
        ));
    }
    args.insert(0, "--ask");
    let input = format!("{password}\n");
    run_command_with_input("nmcli", &args, Duration::from_secs(40), Some(&input))?;
    Ok(())
}

// ============================================================================
// 3. Bluetooth & Pairing Agent (BlueZ D-Bus)
// ============================================================================

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct BluetoothAdapter {
    pub path: String,
    pub alias: String,
    pub powered: bool,
    pub discovering: bool,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct BluetoothDevice {
    pub path: String,
    pub alias: String,
    pub address: String,
    pub connected: bool,
    pub paired: bool,
    pub trusted: bool,
    pub icon: String,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct BluetoothState {
    pub adapters: Vec<BluetoothAdapter>,
    pub devices: Vec<BluetoothDevice>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BluetoothOp {
    Pair,
    Connect,
    Disconnect,
    Remove,
}

pub fn has_bluetooth_hardware_in(sysfs_bluetooth: &Path) -> bool {
    let Ok(entries) = fs::read_dir(sysfs_bluetooth) else {
        return false;
    };
    entries.flatten().any(|entry| {
        entry
            .file_name()
            .to_str()
            .is_some_and(|name| name.starts_with("hci"))
    })
}

pub fn has_bluetooth_hardware() -> bool {
    has_bluetooth_hardware_in(Path::new("/sys/class/bluetooth"))
}

pub fn sort_bluetooth_devices(devices: &mut [BluetoothDevice]) {
    devices.sort_by(|a, b| {
        (!a.connected)
            .cmp(&!b.connected)
            .then_with(|| (!a.paired).cmp(&!b.paired))
            .then_with(|| a.alias.cmp(&b.alias))
    });
}

fn system_bus() -> Result<gio::DBusConnection, ControlError> {
    gio::bus_get_sync(gio::BusType::System, gio::Cancellable::NONE).map_err(ControlError::from)
}

pub fn bluez_call(
    path: &str,
    interface: &str,
    method: &str,
    parameters: Option<&glib::Variant>,
    timeout_ms: i32,
) -> Result<glib::Variant, ControlError> {
    let bus = system_bus()?;
    bus.call_sync(
        Some(BLUEZ_SERVICE),
        path,
        interface,
        method,
        parameters,
        None,
        gio::DBusCallFlags::NONE,
        timeout_ms,
        gio::Cancellable::NONE,
    )
    .map_err(ControlError::from)
}

fn dict_bool(props: &HashMap<String, glib::Variant>, key: &str) -> bool {
    props
        .get(key)
        .and_then(bool::from_variant)
        .unwrap_or(false)
}

fn dict_str(props: &HashMap<String, glib::Variant>, key: &str) -> String {
    props
        .get(key)
        .and_then(String::from_variant)
        .unwrap_or_default()
}

pub fn read_bluetooth() -> Result<BluetoothState, ControlError> {
    if !has_bluetooth_hardware() {
        return Ok(BluetoothState::default());
    }
    let reply = bluez_call(
        "/",
        "org.freedesktop.DBus.ObjectManager",
        "GetManagedObjects",
        None,
        6000,
    )?;
    let Some(objects_variant) = reply.try_child_value(0) else {
        return Ok(BluetoothState::default());
    };
    type ManagedObjects =
        HashMap<glib::variant::ObjectPath, HashMap<String, HashMap<String, glib::Variant>>>;
    let Some(objects) = ManagedObjects::from_variant(&objects_variant) else {
        return Err(ControlError::new(
            "Unexpected BlueZ ObjectManager response.",
        ));
    };

    let mut adapters = Vec::new();
    let mut devices = Vec::new();
    for (path, interfaces) in objects {
        let path_str = path.as_str().to_string();
        if let Some(props) = interfaces.get(BLUEZ_ADAPTER_IFACE) {
            adapters.push(BluetoothAdapter {
                path: path_str.clone(),
                alias: dict_str(props, "Alias"),
                powered: dict_bool(props, "Powered"),
                discovering: dict_bool(props, "Discovering"),
            });
        }
        if let Some(props) = interfaces.get(BLUEZ_DEVICE_IFACE) {
            let mut alias = dict_str(props, "Alias");
            if alias.is_empty() {
                alias = dict_str(props, "Name");
            }
            if alias.is_empty() {
                alias = "Bluetooth device".to_string();
            }
            devices.push(BluetoothDevice {
                path: path_str,
                alias,
                address: dict_str(props, "Address"),
                connected: dict_bool(props, "Connected"),
                paired: dict_bool(props, "Paired"),
                trusted: dict_bool(props, "Trusted"),
                icon: dict_str(props, "Icon"),
            });
        }
    }
    adapters.sort_by(|a, b| a.path.cmp(&b.path));
    sort_bluetooth_devices(&mut devices);
    Ok(BluetoothState { adapters, devices })
}

pub fn bluetooth_power(adapter_path: &str, enabled: bool) -> Result<(), ControlError> {
    let params = (BLUEZ_ADAPTER_IFACE, "Powered", enabled.to_variant()).to_variant();
    bluez_call(
        adapter_path,
        "org.freedesktop.DBus.Properties",
        "Set",
        Some(&params),
        12000,
    )?;
    Ok(())
}

pub fn bluetooth_start_discovery(adapter_path: &str) -> Result<(), ControlError> {
    bluez_call(adapter_path, BLUEZ_ADAPTER_IFACE, "StartDiscovery", None, 12000)?;
    Ok(())
}

pub fn bluetooth_stop_discovery(adapter_path: &str) -> Result<(), ControlError> {
    bluez_call(adapter_path, BLUEZ_ADAPTER_IFACE, "StopDiscovery", None, 12000)?;
    Ok(())
}

pub fn bluetooth_device(device_path: &str, op: BluetoothOp) -> Result<(), ControlError> {
    match op {
        BluetoothOp::Remove => {
            let adapter_path = device_path
                .rsplit_once('/')
                .map(|(parent, _)| parent)
                .filter(|p| !p.is_empty())
                .ok_or_else(|| ControlError::new("Invalid Bluetooth device path."))?;
            let obj_path = glib::variant::ObjectPath::try_from(device_path)
                .map_err(|err| ControlError::new(err.to_string()))?;
            let params = (obj_path,).to_variant();
            bluez_call(
                adapter_path,
                BLUEZ_ADAPTER_IFACE,
                "RemoveDevice",
                Some(&params),
                12000,
            )?;
        }
        BluetoothOp::Pair => {
            bluez_call(device_path, BLUEZ_DEVICE_IFACE, "Pair", None, 60000)?;
            let params = (BLUEZ_DEVICE_IFACE, "Trusted", true.to_variant()).to_variant();
            bluez_call(
                device_path,
                "org.freedesktop.DBus.Properties",
                "Set",
                Some(&params),
                12000,
            )?;
            bluez_call(device_path, BLUEZ_DEVICE_IFACE, "Connect", None, 20000)?;
        }
        BluetoothOp::Connect => {
            bluez_call(device_path, BLUEZ_DEVICE_IFACE, "Connect", None, 60000)?;
        }
        BluetoothOp::Disconnect => {
            bluez_call(device_path, BLUEZ_DEVICE_IFACE, "Disconnect", None, 60000)?;
        }
    }
    Ok(())
}

/// Validate a numeric Bluetooth passkey (`0..=999_999`).
pub fn validate_passkey(raw: &str) -> Result<u32, ControlError> {
    let trimmed = raw.trim();
    let value = trimmed
        .parse::<u32>()
        .map_err(|_| ControlError::new("Enter a numeric Bluetooth passkey with up to six digits."))?;
    if value > 999_999 {
        return Err(ControlError::new(
            "Enter a numeric Bluetooth passkey with up to six digits.",
        ));
    }
    Ok(value)
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum PairingPromptKind {
    PinCode,
    Passkey,
    ConfirmPasskey,
    Authorize,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum PairingReply {
    Pin(String),
    Passkey(u32),
    Confirmed,
}

pub struct PairingResponder {
    method: String,
    slot: Rc<RefCell<Option<gio::DBusMethodInvocation>>>,
}

impl PairingResponder {
    pub fn respond(self, reply: Result<PairingReply, String>) -> Result<(), ControlError> {
        let Some(invocation) = self.slot.borrow_mut().take() else {
            return Ok(());
        };
        match reply {
            Ok(PairingReply::Pin(pin)) => {
                if self.method != "RequestPinCode" {
                    invocation.return_dbus_error(
                        "org.bluez.Error.Rejected",
                        "Unexpected PIN response.",
                    );
                    return Err(ControlError::new("Unexpected PIN response."));
                }
                let variant = (pin,).to_variant();
                invocation.return_value(Some(&variant));
            }
            Ok(PairingReply::Passkey(key)) => {
                if self.method != "RequestPasskey" || key > 999_999 {
                    invocation.return_dbus_error(
                        "org.bluez.Error.Rejected",
                        "Invalid passkey response.",
                    );
                    return Err(ControlError::new("Invalid passkey response."));
                }
                let variant = (key,).to_variant();
                invocation.return_value(Some(&variant));
            }
            Ok(PairingReply::Confirmed) => {
                invocation.return_value(None);
            }
            Err(reason) => {
                let msg = if reason.is_empty() {
                    "Pairing declined"
                } else {
                    reason.as_str()
                };
                invocation.return_dbus_error("org.bluez.Error.Rejected", msg);
            }
        }
        Ok(())
    }

    pub fn cancel(self) {
        if let Some(invocation) = self.slot.borrow_mut().take() {
            invocation.return_dbus_error("org.bluez.Error.Rejected", "Pairing declined");
        }
    }
}

pub enum PairingEvent {
    DisplayCode {
        device_path: String,
        code: String,
    },
    Prompt {
        kind: PairingPromptKind,
        device_path: String,
        code: Option<String>,
        responder: PairingResponder,
    },
    Cancelled,
}

/// D-Bus `org.bluez.Agent1` exported on the GTK main loop for interactive pairing.
pub struct BluetoothAgent {
    bus: gio::DBusConnection,
    registration: Option<gio::RegistrationId>,
    pending: Rc<RefCell<Option<gio::DBusMethodInvocation>>>,
    registered: bool,
}

impl BluetoothAgent {
    pub async fn register<F>(on_event: F) -> Result<Self, ControlError>
    where
        F: Fn(PairingEvent) + 'static,
    {
        let bus = gio::bus_get_future(gio::BusType::System).await?;
        let owner_reply = bus
            .call_future(
                Some("org.freedesktop.DBus"),
                "/org/freedesktop/DBus",
                "org.freedesktop.DBus",
                "GetNameOwner",
                Some(&(BLUEZ_SERVICE,).to_variant()),
                Some(glib::VariantTy::new("(s)").map_err(|e| ControlError::new(e.to_string()))?),
                gio::DBusCallFlags::NONE,
                3000,
            )
            .await?;
        let owner = owner_reply
            .try_child_value(0)
            .and_then(|v| String::from_variant(&v))
            .ok_or_else(|| ControlError::new("Unable to resolve org.bluez bus owner."))?;

        let node_info = gio::DBusNodeInfo::for_xml(AGENT_XML)?;
        let iface_info = node_info
            .lookup_interface("org.bluez.Agent1")
            .ok_or_else(|| ControlError::new("Invalid BlueZ agent introspection XML."))?;

        let pending: Rc<RefCell<Option<gio::DBusMethodInvocation>>> = Rc::new(RefCell::new(None));
        let pending_cb = Rc::clone(&pending);

        let registration = bus
            .register_object(BLUEZ_AGENT_PATH, &iface_info)
            .method_call(move |_conn, sender, _path, _iface, method, params, invocation| {
                if sender != Some(owner.as_str()) {
                    invocation.return_dbus_error(
                        "org.bluez.Error.Rejected",
                        "Only the Bluetooth service may request pairing.",
                    );
                    return;
                }
                match method {
                    "Release" | "Cancel" => {
                        if let Some(prev) = pending_cb.borrow_mut().take() {
                            prev.return_dbus_error(
                                "org.bluez.Error.Canceled",
                                "Pairing canceled",
                            );
                        }
                        invocation.return_value(None);
                        on_event(PairingEvent::Cancelled);
                    }
                    "DisplayPinCode" => {
                        let device_path = params
                            .try_child_value(0)
                            .and_then(|v| glib::variant::ObjectPath::from_variant(&v))
                            .map(|p| p.as_str().to_string())
                            .unwrap_or_default();
                        let code = params
                            .try_child_value(1)
                            .and_then(|v| String::from_variant(&v))
                            .unwrap_or_default();
                        invocation.return_value(None);
                        on_event(PairingEvent::DisplayCode { device_path, code });
                    }
                    "DisplayPasskey" => {
                        let device_path = params
                            .try_child_value(0)
                            .and_then(|v| glib::variant::ObjectPath::from_variant(&v))
                            .map(|p| p.as_str().to_string())
                            .unwrap_or_default();
                        let passkey = params
                            .try_child_value(1)
                            .and_then(|v| u32::from_variant(&v))
                            .unwrap_or(0);
                        invocation.return_value(None);
                        on_event(PairingEvent::DisplayCode {
                            device_path,
                            code: format!("{passkey:06}"),
                        });
                    }
                    "RequestPinCode" | "RequestPasskey" | "RequestConfirmation"
                    | "RequestAuthorization" | "AuthorizeService" => {
                        if let Some(prev) = pending_cb.borrow_mut().take() {
                            prev.return_dbus_error(
                                "org.bluez.Error.Canceled",
                                "Superseded by newer pairing request",
                            );
                        }
                        let device_path = params
                            .try_child_value(0)
                            .and_then(|v| glib::variant::ObjectPath::from_variant(&v))
                            .map(|p| p.as_str().to_string())
                            .unwrap_or_default();
                        let (kind, code) = match method {
                            "RequestPinCode" => (PairingPromptKind::PinCode, None),
                            "RequestPasskey" => (PairingPromptKind::Passkey, None),
                            "RequestConfirmation" => {
                                let passkey = params
                                    .try_child_value(1)
                                    .and_then(|v| u32::from_variant(&v))
                                    .unwrap_or(0);
                                (
                                    PairingPromptKind::ConfirmPasskey,
                                    Some(format!("{passkey:06}")),
                                )
                            }
                            _ => (PairingPromptKind::Authorize, None),
                        };
                        *pending_cb.borrow_mut() = Some(invocation);
                        let responder = PairingResponder {
                            method: method.to_string(),
                            slot: Rc::clone(&pending_cb),
                        };
                        on_event(PairingEvent::Prompt {
                            kind,
                            device_path,
                            code,
                            responder,
                        });
                    }
                    _ => {
                        invocation.return_dbus_error(
                            "org.freedesktop.DBus.Error.UnknownMethod",
                            "Unknown agent method.",
                        );
                    }
                }
            })
            .build()?;

        let agent_path = glib::variant::ObjectPath::try_from(BLUEZ_AGENT_PATH)
            .map_err(|err| ControlError::new(err.to_string()))?;
        if let Err(err) = bus
            .call_future(
                Some(BLUEZ_SERVICE),
                BLUEZ_AGENT_MANAGER_PATH,
                BLUEZ_AGENT_MANAGER_IFACE,
                "RegisterAgent",
                Some(&(agent_path, "KeyboardDisplay").to_variant()),
                None,
                gio::DBusCallFlags::NONE,
                5000,
            )
            .await
        {
            let _ = bus.unregister_object(registration);
            return Err(err.into());
        }

        Ok(Self {
            bus,
            registration: Some(registration),
            pending,
            registered: true,
        })
    }

    pub fn close(&mut self) {
        if let Some(invocation) = self.pending.borrow_mut().take() {
            invocation.return_dbus_error(
                "org.bluez.Error.Canceled",
                "Bluetooth controls closed",
            );
        }
        if self.registered {
            self.registered = false;
            if let Ok(agent_path) = glib::variant::ObjectPath::try_from(BLUEZ_AGENT_PATH) {
                self.bus.call(
                    Some(BLUEZ_SERVICE),
                    BLUEZ_AGENT_MANAGER_PATH,
                    BLUEZ_AGENT_MANAGER_IFACE,
                    "UnregisterAgent",
                    Some(&(agent_path,).to_variant()),
                    None,
                    gio::DBusCallFlags::NONE,
                    3000,
                    gio::Cancellable::NONE,
                    |_res| {},
                );
            }
        }
        if let Some(id) = self.registration.take() {
            let _ = self.bus.unregister_object(id);
        }
    }
}

impl Drop for BluetoothAgent {
    fn drop(&mut self) {
        self.close();
    }
}

// ============================================================================
// 4. Battery / Power Profiles / Device Mode
// ============================================================================

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct BatterySummary {
    pub name: String,
    pub capacity: u8,
    pub status: String,
    #[serde(default)]
    pub time_remaining_min: Option<u32>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ChargingState {
    pub battery: Option<String>,
    pub supported: bool,
    pub start: Option<u8>,
    pub end: Option<u8>,
    pub ready: bool,
    pub policy: String,
    pub options: Vec<(String, String)>,
    pub charging: bool,
    pub compact_detail: String,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct PowerState {
    pub current: String,
    pub profiles: Vec<String>,
    pub batteries: Vec<BatterySummary>,
    pub charging: Option<ChargingState>,
}

fn read_sysfs_i64(path: &Path) -> Option<i64> {
    fs::read_to_string(path).ok()?.trim().parse::<i64>().ok()
}

fn estimate_battery_minutes(path: &Path, status: &str) -> Option<u32> {
    let voltage_uv = read_sysfs_i64(&path.join("voltage_now"));
    let mut power_uw = read_sysfs_i64(&path.join("power_now"));
    if power_uw.is_none()
        && let Some(v) = voltage_uv.filter(|&v| v > 0)
        && let Some(curr) = read_sysfs_i64(&path.join("current_now"))
    {
        power_uw = Some(curr.abs().saturating_mul(v) / 1_000_000);
    }
    let power_watts = power_uw.filter(|&p| p > 0)? as f64 / 1_000_000.0;
    if power_watts < 0.5 {
        return None;
    }

    let mut energy_now_uwh = read_sysfs_i64(&path.join("energy_now"));
    let mut energy_full_uwh = read_sysfs_i64(&path.join("energy_full"));
    if energy_now_uwh.is_none()
        && let Some(v) = voltage_uv.filter(|&v| v > 0)
    {
        let v_design = read_sysfs_i64(&path.join("voltage_min_design"))
            .filter(|&vd| vd > 0)
            .unwrap_or(v);
        if let Some(c_now) = read_sysfs_i64(&path.join("charge_now")) {
            energy_now_uwh = Some(c_now.saturating_mul(v_design) / 1_000_000);
        }
        if let Some(c_full) = read_sysfs_i64(&path.join("charge_full")) {
            energy_full_uwh = Some(c_full.saturating_mul(v_design) / 1_000_000);
        }
    }

    let energy_now_wh = energy_now_uwh? as f64 / 1_000_000.0;
    if status.eq_ignore_ascii_case("discharging") {
        return Some(((energy_now_wh / power_watts) * 60.0).round().max(1.0) as u32);
    }
    if status.eq_ignore_ascii_case("charging")
        && let Some(full_uwh) = energy_full_uwh
    {
        let energy_full_wh = full_uwh as f64 / 1_000_000.0;
        if energy_full_wh > energy_now_wh {
            return Some((((energy_full_wh - energy_now_wh) / power_watts) * 60.0).round().max(1.0) as u32);
        }
    }
    None
}

pub fn format_battery_estimate(batteries: &[BatterySummary]) -> Option<String> {
    for bat in batteries {
        let Some(minutes) = bat.time_remaining_min.filter(|&m| m > 0) else {
            continue;
        };
        let hours = minutes / 60;
        let mins = minutes % 60;
        let dur = match (hours, mins) {
            (h, m) if h > 0 && m > 0 => format!("{h}h {m}m"),
            (h, 0) => format!("{h}h"),
            (_, m) => format!("{m}m"),
        };
        if bat.status.eq_ignore_ascii_case("discharging") {
            return Some(format!("Est. {dur} remaining"));
        }
        if bat.status.eq_ignore_ascii_case("charging") {
            return Some(format!("Est. {dur} to full"));
        }
    }
    None
}

pub fn read_batteries_from(power_supply_root: &Path) -> Vec<BatterySummary> {
    let Ok(entries) = fs::read_dir(power_supply_root) else {
        return Vec::new();
    };
    let mut out = Vec::new();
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
        let Ok(capacity) = cap_raw.trim().parse::<u8>() else {
            continue;
        };
        if capacity > 100 {
            continue;
        }
        let Ok(status_raw) = fs::read_to_string(path.join("status")) else {
            continue;
        };
        let status = status_raw.trim().to_string();
        let time_remaining_min = estimate_battery_minutes(&path, &status);
        out.push(BatterySummary {
            name: entry.file_name().to_string_lossy().to_string(),
            capacity,
            status,
            time_remaining_min,
        });
    }
    out.sort_by(|a, b| a.name.cmp(&b.name));
    out
}

pub fn parse_powerprofilesctl_list(listing: &str) -> Vec<String> {
    let mut profiles = Vec::new();
    for candidate in ["power-saver", "balanced", "performance"] {
        let needle = format!("{candidate}:");
        let found = listing.lines().any(|line| {
            let trimmed = line.trim().trim_start_matches('*').trim();
            trimmed.starts_with(&needle)
        });
        if found {
            profiles.push(candidate.to_string());
        }
    }
    profiles
}

fn read_power_profiles_dbus() -> Option<(String, Vec<String>)> {
    let bus = system_bus().ok()?;
    for (name, path, iface) in [
        (
            "org.freedesktop.UPower.PowerProfiles",
            "/org/freedesktop/UPower/PowerProfiles",
            "org.freedesktop.UPower.PowerProfiles",
        ),
        (
            "net.hadess.PowerProfiles",
            "/net/hadess/PowerProfiles",
            "net.hadess.PowerProfiles",
        ),
    ] {
        let Ok(reply) = bus.call_sync(
            Some(name),
            path,
            "org.freedesktop.DBus.Properties",
            "GetAll",
            Some(&(iface,).to_variant()),
            Some(glib::VariantTy::new("(a{sv})").ok()?),
            gio::DBusCallFlags::NONE,
            1000,
            gio::Cancellable::NONE,
        ) else {
            continue;
        };
        let Some(dict_variant) = reply.try_child_value(0) else {
            continue;
        };
        let Some(props) = HashMap::<String, glib::Variant>::from_variant(&dict_variant) else {
            continue;
        };
        let active = dict_str(&props, "ActiveProfile");
        let mut available: HashSet<String> = HashSet::new();
        if let Some(list_var) = props.get("Profiles")
            && let Some(items) = Vec::<HashMap<String, glib::Variant>>::from_variant(list_var)
        {
            for item in items {
                let profile = dict_str(&item, "Profile");
                if !profile.is_empty() {
                    available.insert(profile);
                }
            }
        }
        let profiles: Vec<String> = ["power-saver", "balanced", "performance"]
            .iter()
            .filter(|p| available.contains(**p))
            .map(|p| (*p).to_string())
            .collect();
        if !active.is_empty() && !profiles.is_empty() {
            return Some((active, profiles));
        }
    }
    None
}

fn read_charging() -> Option<ChargingState> {
    let script = scripts_dir().join("settings_backend.py");
    let state = run_command(
        "python3",
        &[&script.to_string_lossy(), "--charging-state"],
        Duration::from_secs(6),
    ).ok()?;
    serde_json::from_str(&state).ok()
}

pub const ULTRA_POWER_SAVER_PROFILE: &str = "ultra-power-saver";

fn ultra_powersaver_flag_path() -> PathBuf {
    let runtime = env::var("XDG_RUNTIME_DIR")
        .map(PathBuf::from)
        .unwrap_or_else(|_| PathBuf::from("/tmp"));
    runtime.join("kanso-ultra-powersaver")
}

pub fn is_ultra_power_saver_active() -> bool {
    ultra_powersaver_flag_path().is_file()
}

fn set_ultra_power_saver_flag(active: bool) {
    let path = ultra_powersaver_flag_path();
    if active {
        if let Some(parent) = path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        let _ = fs::write(&path, "1\n");
    } else {
        let _ = fs::remove_file(&path);
    }
}

fn set_cpu_boost_enabled(enabled: bool) {
    let intel = Path::new("/sys/devices/system/cpu/intel_pstate/no_turbo");
    if intel.is_file() {
        let _ = fs::write(intel, if enabled { "0\n" } else { "1\n" });
        return;
    }
    let generic = Path::new("/sys/devices/system/cpu/cpufreq/boost");
    if generic.is_file() {
        let _ = fs::write(generic, if enabled { "1\n" } else { "0\n" });
    }
}

pub fn power_profile_label(profile: &str) -> &'static str {
    match profile {
        "ultra-power-saver" => "Ultra Power Saver",
        "power-saver" => "Power Saver",
        "balanced" => "Balanced",
        "performance" => "Performance",
        _ => "Profile unavailable",
    }
}

fn read_power_profile_cli() -> Option<String> {
    run_command("powerprofilesctl", &["get"], Duration::from_secs(3)).ok()
}

pub fn read_active_power_profile() -> Option<String> {
    let base = read_power_profiles_dbus()
        .map(|(current, _)| current)
        .or_else(read_power_profile_cli)?;
    if base == "power-saver" && is_ultra_power_saver_active() {
        return Some(ULTRA_POWER_SAVER_PROFILE.to_string());
    }
    if matches!(base.as_str(), "balanced" | "performance") && is_ultra_power_saver_active() {
        set_ultra_power_saver_flag(false);
    }
    Some(base)
}

pub fn read_power() -> PowerState {
    let (mut current, mut profiles) = read_power_profiles_dbus().or_else(|| {
        let current = read_power_profile_cli()?;
        let listing = run_command("powerprofilesctl", &["list"], Duration::from_secs(3)).ok()?;
        Some((current, parse_powerprofilesctl_list(&listing)))
    }).unwrap_or_default();
    if profiles.iter().any(|p| p == "power-saver") {
        profiles.insert(0, ULTRA_POWER_SAVER_PROFILE.to_string());
        if current == "power-saver" && is_ultra_power_saver_active() {
            current = ULTRA_POWER_SAVER_PROFILE.to_string();
        }
    }
    let sysfs = Path::new("/sys/class/power_supply");
    let batteries = read_batteries_from(sysfs);
    let charging = if batteries.is_empty() { None } else { read_charging() };
    PowerState { current, profiles, batteries, charging }
}

fn set_power_profile_dbus(profile: &str) -> bool {
    let Ok(bus) = system_bus() else {
        return false;
    };
    for (name, path, iface) in [
        (
            "org.freedesktop.UPower.PowerProfiles",
            "/org/freedesktop/UPower/PowerProfiles",
            "org.freedesktop.UPower.PowerProfiles",
        ),
        (
            "net.hadess.PowerProfiles",
            "/net/hadess/PowerProfiles",
            "net.hadess.PowerProfiles",
        ),
    ] {
        let value = profile.to_variant();
        let params = (iface, "ActiveProfile", value).to_variant();
        if bus
            .call_sync(
                Some(name),
                path,
                "org.freedesktop.DBus.Properties",
                "Set",
                Some(&params),
                None,
                gio::DBusCallFlags::NONE,
                3000,
                gio::Cancellable::NONE,
            )
            .is_ok()
        {
            return true;
        }
    }
    false
}

pub fn set_power_profile(profile: &str) -> Result<(), ControlError> {
    if !matches!(
        profile,
        "ultra-power-saver" | "power-saver" | "balanced" | "performance"
    ) {
        return Err(ControlError::new("Unsupported power profile."));
    }
    let is_ultra = profile == ULTRA_POWER_SAVER_PROFILE;
    let dbus_target = if is_ultra { "power-saver" } else { profile };
    let was_ultra = is_ultra_power_saver_active();
    if !is_ultra {
        set_ultra_power_saver_flag(false);
    }
    if !set_power_profile_dbus(dbus_target) {
        run_command("powerprofilesctl", &["set", dbus_target], Duration::from_secs(8))?;
    }
    if is_ultra {
        set_cpu_boost_enabled(false);
        set_ultra_power_saver_flag(true);
    } else if was_ultra {
        set_cpu_boost_enabled(true);
    }
    // Keep tracked preferences.json synced via Settings Backend without blocking if unavailable.
    let scripts_dir = scripts_dir();
    let state = state_dir();
    if scripts_dir.join("settings_backend.py").is_file() {
        let _ = run_command(
            "python3",
            &[
                "-c",
                "import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); from settings_backend import Backend; Backend(Path(sys.argv[2])).record('power_profile', sys.argv[3])",
                &scripts_dir.to_string_lossy(),
                &state.to_string_lossy(),
                dbus_target,
            ],
            Duration::from_secs(8),
        );
    }
    Ok(())
}

pub fn set_charging_mode(mode: &str) -> Result<(), ControlError> {
    let script = scripts_dir().join("settings_backend.py");
    run_command(
        "python3",
        &[&script.to_string_lossy(), "--charging-mode", mode],
        Duration::from_secs(12),
    )?;
    Ok(())
}

// ============================================================================
// 5. CPU Activity (/proc/meminfo, /proc/loadavg, /proc/stat, hwmon)
// ============================================================================

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
pub struct ProcessUsage {
    pub pid: u32,
    pub name: String,
    pub cpu_percent: f64,
    pub memory_mib: u64,
    pub memory_percent: f64,
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct MemInfoSummary {
    pub memory_percent: u8,
    pub used_gib: f64,
    pub total_gib: f64,
    pub swap_percent: Option<u8>,
}

#[derive(Debug, Clone, PartialEq, Default, Serialize, Deserialize)]
pub struct CpuActivity {
    pub memory_percent: u8,
    #[serde(default)]
    pub memory_used_gib: f64,
    #[serde(default)]
    pub memory_total_gib: f64,
    #[serde(default)]
    pub swap_percent: Option<u8>,
    pub load: [String; 3],
    pub temperature_c: Option<f64>,
    pub cpu_percent: Option<u8>,
    #[serde(default)]
    pub core_count: u16,
    #[serde(default)]
    pub top_processes: Vec<ProcessUsage>,
    pub proc_stat: Option<(u64, u64)>,
    #[serde(default)]
    pub proc_pid_ticks: HashMap<u32, u64>,
}

fn parse_meminfo_fields(raw: &str) -> (Option<u64>, Option<u64>, Option<u64>, Option<u64>) {
    let mut total_kb: Option<u64> = None;
    let mut available_kb: Option<u64> = None;
    let mut swap_total_kb: Option<u64> = None;
    let mut swap_free_kb: Option<u64> = None;
    for line in raw.lines() {
        let Some((key, rest)) = line.split_once(':') else {
            continue;
        };
        let value = rest
            .split_whitespace()
            .next()
            .and_then(|tok| tok.parse::<u64>().ok());
        match key.trim() {
            "MemTotal" => total_kb = value,
            "MemAvailable" => available_kb = value,
            "SwapTotal" => swap_total_kb = value,
            "SwapFree" => swap_free_kb = value,
            _ => {}
        }
    }
    (total_kb, available_kb, swap_total_kb, swap_free_kb)
}

pub fn parse_meminfo_summary(raw: &str) -> Result<MemInfoSummary, ControlError> {
    let (total_kb, available_kb, swap_total_kb, swap_free_kb) = parse_meminfo_fields(raw);
    let total = total_kb
        .filter(|&t| t > 0)
        .ok_or_else(|| ControlError::new("MemTotal missing from /proc/meminfo."))?;
    let available =
        available_kb.ok_or_else(|| ControlError::new("MemAvailable missing from /proc/meminfo."))?;
    let used = total.saturating_sub(available);
    let pct = ((used as f64) / (total as f64) * 100.0).round();
    let gib_divisor = 1024.0 * 1024.0;
    let swap_percent = match (swap_total_kb, swap_free_kb) {
        (Some(st), Some(sf)) if st > 0 => {
            let su = st.saturating_sub(sf.min(st));
            Some((((su as f64) / (st as f64) * 100.0).round()).clamp(0.0, 100.0) as u8)
        }
        _ => None,
    };
    Ok(MemInfoSummary {
        memory_percent: pct.clamp(0.0, 100.0) as u8,
        used_gib: (used as f64) / gib_divisor,
        total_gib: (total as f64) / gib_divisor,
        swap_percent,
    })
}

pub fn parse_meminfo(raw: &str) -> Result<u8, ControlError> {
    parse_meminfo_summary(raw).map(|s| s.memory_percent)
}

pub fn parse_core_count(raw: &str) -> u16 {
    let count = raw
        .lines()
        .filter(|line| {
            let Some(tok) = line.split_whitespace().next() else {
                return false;
            };
            let Some(suffix) = tok.strip_prefix("cpu") else {
                return false;
            };
            !suffix.is_empty() && suffix.bytes().all(|b| b.is_ascii_digit())
        })
        .count();
    count.clamp(1, usize::from(u16::MAX)) as u16
}

/// Parse one `/proc/<pid>/stat` line into `(pid, name, cpu_ticks, memory_mib, memory_percent)`.
pub fn parse_proc_pid_stat(
    raw: &str,
    page_size_kb: u64,
    total_mem_kb: u64,
) -> Option<(u32, String, u64, u64, f64)> {
    let open = raw.find('(')?;
    let close = raw.rfind(')')?;
    if close <= open {
        return None;
    }
    let pid = raw[..open].trim().parse::<u32>().ok()?;
    let name_raw = raw[open + 1..close].trim();
    let name = if name_raw.is_empty() {
        "process".to_string()
    } else {
        name_raw.to_string()
    };
    let rest = raw.get(close + 1..)?;
    let fields: Vec<&str> = rest.split_whitespace().collect();
    // Fields after `)`: state[0] .. utime[11], stime[12] .. rss[21].
    if fields.len() <= 21 {
        return None;
    }
    let utime = fields[11].parse::<u64>().ok()?;
    let stime = fields[12].parse::<u64>().ok()?;
    let rss_pages = fields[21].parse::<u64>().ok()?;
    let rss_kb = rss_pages.saturating_mul(page_size_kb);
    let memory_mib = rss_kb / 1024;
    let memory_percent = if total_mem_kb > 0 {
        ((rss_kb as f64) / (total_mem_kb as f64) * 100.0).clamp(0.0, 100.0)
    } else {
        0.0
    };
    Some((
        pid,
        name,
        utime.saturating_add(stime),
        memory_mib,
        memory_percent,
    ))
}

fn host_page_size_kb() -> u64 {
    let bytes = unsafe { libc::sysconf(libc::_SC_PAGESIZE) };
    if bytes > 0 {
        (bytes as u64 / 1024).max(1)
    } else {
        4
    }
}

pub fn read_top_processes_from(
    proc_root: &Path,
    prev_total: Option<u64>,
    curr_total: Option<u64>,
    prev_pids: &HashMap<u32, u64>,
    total_mem_kb: u64,
) -> (Vec<ProcessUsage>, HashMap<u32, u64>) {
    let page_size_kb = host_page_size_kb();
    let mut pid_ticks = HashMap::new();
    let mut list = Vec::new();
    let total_delta = match (prev_total, curr_total) {
        (Some(p), Some(c)) if c > p => Some((c - p) as f64),
        _ => None,
    };

    let Ok(entries) = fs::read_dir(proc_root) else {
        return (list, pid_ticks);
    };
    for entry in entries.flatten() {
        let fname = entry.file_name();
        let Some(pid_str) = fname.to_str() else {
            continue;
        };
        let Ok(pid) = pid_str.parse::<u32>() else {
            continue;
        };
        let Ok(raw) = fs::read_to_string(entry.path().join("stat")) else {
            continue;
        };
        let Some((parsed_pid, name, ticks, memory_mib, memory_percent)) =
            parse_proc_pid_stat(&raw, page_size_kb, total_mem_kb)
        else {
            continue;
        };
        pid_ticks.insert(parsed_pid, ticks);
        let cpu_percent = match (total_delta, prev_pids.get(&parsed_pid)) {
            (Some(dt), Some(&prev_t)) if ticks >= prev_t => {
                (((ticks - prev_t) as f64) / dt * 100.0).clamp(0.0, 100.0)
            }
            _ => 0.0,
        };
        if memory_mib == 0 && cpu_percent < 0.05 {
            continue;
        }
        list.push(ProcessUsage {
            pid,
            name,
            cpu_percent,
            memory_mib,
            memory_percent,
        });
    }

    list.sort_by(|a, b| {
        b.cpu_percent
            .partial_cmp(&a.cpu_percent)
            .unwrap_or(std::cmp::Ordering::Equal)
            .then_with(|| b.memory_mib.cmp(&a.memory_mib))
            .then_with(|| a.pid.cmp(&b.pid))
    });
    list.truncate(4);
    (list, pid_ticks)
}

pub fn parse_loadavg(raw: &str) -> Result<[String; 3], ControlError> {
    let mut parts = raw.split_whitespace();
    let (Some(a), Some(b), Some(c)) = (parts.next(), parts.next(), parts.next()) else {
        return Err(ControlError::new("Invalid /proc/loadavg format."));
    };
    Ok([a.to_string(), b.to_string(), c.to_string()])
}

pub fn parse_proc_stat(raw: &str) -> Option<(u64, u64)> {
    let first = raw.lines().next()?;
    let mut parts = first.split_whitespace();
    if parts.next()? != "cpu" {
        return None;
    }
    let cols: Vec<u64> = parts.take(8).filter_map(|s| s.parse::<u64>().ok()).collect();
    if cols.len() < 5 {
        return None;
    }
    let total: u64 = cols.iter().sum();
    let idle = cols[3].saturating_add(cols[4]);
    Some((total, idle))
}

pub fn cpu_percent_from_samples(prev: (u64, u64), curr: (u64, u64)) -> Option<u8> {
    if curr.0 <= prev.0 {
        return None;
    }
    let d_total = (curr.0 - prev.0) as f64;
    let d_idle = curr.1.saturating_sub(prev.1) as f64;
    let pct = (100.0 * (1.0 - d_idle / d_total)).round().clamp(0.0, 100.0);
    Some(pct as u8)
}

fn read_millidegrees(path: &Path) -> Option<f64> {
    let raw = fs::read_to_string(path).ok()?;
    let milli = raw.trim().parse::<i64>().ok()?;
    let c = (milli as f64) / 1000.0;
    if (0.0..=120.0).contains(&c) {
        Some(c)
    } else {
        None
    }
}

pub fn read_cpu_temperature_from(sysfs_class: &Path) -> Option<f64> {
    let mut values = Vec::new();
    if let Ok(entries) = fs::read_dir(sysfs_class.join("hwmon")) {
        for entry in entries.flatten() {
            let name = entry.file_name();
            if !name.to_string_lossy().starts_with("hwmon") {
                continue;
            }
            let dev = entry.path();
            let Ok(driver) = fs::read_to_string(dev.join("name")) else {
                continue;
            };
            if !matches!(
                driver.trim(),
                "coretemp" | "k10temp" | "zenpower" | "k8temp"
            ) {
                continue;
            }
            let mut preferred = Vec::new();
            let mut fallback = Vec::new();
            if let Ok(files) = fs::read_dir(&dev) {
                for file in files.flatten() {
                    let fname = file.file_name();
                    let fstr = fname.to_string_lossy();
                    if !(fstr.starts_with("temp") && fstr.ends_with("_input")) {
                        continue;
                    }
                    let Some(val) = read_millidegrees(&file.path()) else {
                        continue;
                    };
                    let label_name = fstr.replacen("_input", "_label", 1);
                    let label = fs::read_to_string(dev.join(label_name))
                        .unwrap_or_default();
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
            values.extend(if preferred.is_empty() {
                fallback
            } else {
                preferred
            });
        }
    }
    if let Some(max_val) = values.iter().copied().reduce(f64::max) {
        return Some(max_val);
    }

    if let Ok(entries) = fs::read_dir(sysfs_class.join("thermal")) {
        for entry in entries.flatten() {
            if !entry.file_name().to_string_lossy().starts_with("thermal_zone") {
                continue;
            }
            let zone = entry.path();
            let Ok(kind) = fs::read_to_string(zone.join("type")) else {
                continue;
            };
            if !matches!(
                kind.trim().to_ascii_lowercase().as_str(),
                "x86_pkg_temp" | "cpu-thermal" | "cpu_thermal" | "tcpu"
            ) {
                continue;
            }
            if let Some(val) = read_millidegrees(&zone.join("temp")) {
                values.push(val);
            }
        }
    }
    values.into_iter().reduce(f64::max)
}

pub fn read_cpu_activity(prev_stat: Option<(u64, u64)>) -> Result<CpuActivity, ControlError> {
    read_cpu_activity_with_pids(prev_stat, &HashMap::new())
}

pub fn read_cpu_activity_with_pids(
    prev_stat: Option<(u64, u64)>,
    prev_pids: &HashMap<u32, u64>,
) -> Result<CpuActivity, ControlError> {
    let mem_raw = fs::read_to_string("/proc/meminfo")?;
    let load_raw = fs::read_to_string("/proc/loadavg")?;
    let mem_summary = parse_meminfo_summary(&mem_raw)?;
    let total_mem_kb = parse_meminfo_fields(&mem_raw).0.unwrap_or(0);
    let load = parse_loadavg(&load_raw)?;
    let stat_raw = fs::read_to_string("/proc/stat").ok();
    let proc_stat = stat_raw.as_deref().and_then(parse_proc_stat);
    let core_count = stat_raw.as_deref().map(parse_core_count).unwrap_or(1);
    let cpu_percent = match (prev_stat, proc_stat) {
        (Some(prev), Some(curr)) => cpu_percent_from_samples(prev, curr),
        _ => None,
    };
    let temperature_c = read_cpu_temperature_from(Path::new("/sys/class"));
    let (top_processes, proc_pid_ticks) = read_top_processes_from(
        Path::new("/proc"),
        prev_stat.map(|(t, _)| t),
        proc_stat.map(|(t, _)| t),
        prev_pids,
        total_mem_kb,
    );
    Ok(CpuActivity {
        memory_percent: mem_summary.memory_percent,
        memory_used_gib: mem_summary.used_gib,
        memory_total_gib: mem_summary.total_gib,
        swap_percent: mem_summary.swap_percent,
        load,
        temperature_c,
        cpu_percent,
        core_count,
        top_processes,
        proc_stat,
        proc_pid_ticks,
    })
}

// ============================================================================
// 6. Media Controls (MPRIS D-Bus + playerctl fallback)
// ============================================================================

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MediaAction {
    Previous,
    PlayPause,
    Next,
}

impl MediaAction {
    fn dbus_method(self) -> &'static str {
        match self {
            Self::Previous => "Previous",
            Self::PlayPause => "PlayPause",
            Self::Next => "Next",
        }
    }

    fn playerctl_arg(self) -> &'static str {
        match self {
            Self::Previous => "previous",
            Self::PlayPause => "play-pause",
            Self::Next => "next",
        }
    }
}

pub fn media_control(player: Option<&str>, action: MediaAction) -> Result<(), ControlError> {
    if let Some(name) = player.filter(|p| !p.is_empty()) {
        let bus_name = if name.starts_with("org.mpris.MediaPlayer2.") {
            name.to_string()
        } else {
            format!("org.mpris.MediaPlayer2.{name}")
        };
        if let Ok(bus) = gio::bus_get_sync(gio::BusType::Session, gio::Cancellable::NONE)
            && bus
                .call_sync(
                    Some(bus_name.as_str()),
                    "/org/mpris/MediaPlayer2",
                    "org.mpris.MediaPlayer2.Player",
                    action.dbus_method(),
                    None,
                    None,
                    gio::DBusCallFlags::NONE,
                    2000,
                    gio::Cancellable::NONE,
                )
                .is_ok()
        {
            return Ok(());
        }
        run_command(
            "playerctl",
            &["--player", name, action.playerctl_arg()],
            Duration::from_secs(3),
        )?;
        return Ok(());
    }
    run_command("playerctl", &[action.playerctl_arg()], Duration::from_secs(3))?;
    Ok(())
}

// ============================================================================
// 7. Status LED Preference Toggle (atomic sync via settings_backend.Backend)
// ============================================================================

fn set_bar_preference(key: &str, json_value: &str) -> Result<(), ControlError> {
    let scripts_dir = scripts_dir();
    let state = state_dir();
    run_command(
        "python3",
        &[
            "-c",
            "import json, sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); from settings_backend import Backend; Backend(Path(sys.argv[2])).shell_change(**{sys.argv[3]: json.loads(sys.argv[4])})",
            &scripts_dir.to_string_lossy(),
            &state.to_string_lossy(),
            key,
            json_value,
        ],
        Duration::from_secs(8),
    )?;
    Ok(())
}

pub fn set_bar_position(
    connector: &str,
    position: crate::config::preferences::BarPosition,
) -> Result<(), ControlError> {
    if connector.is_empty() {
        return Err(ControlError::new("Could not identify the display."));
    }
    set_bar_preference("display_position", &serde_json::json!([connector, position]).to_string())
}

pub fn toggle_status_led(current_enabled: bool) -> Result<bool, ControlError> {
    let next = !current_enabled;
    set_bar_preference("status_led", if next { "true" } else { "false" })?;
    Ok(next)
}

// ============================================================================
// Unit Tests
// ============================================================================

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn command_input_is_private_and_errors_redact_secrets() {
        let secret = "wifi password with spaces; $literal\n";
        let result = run_command_with_input(
            "python3",
            &["-c", "import sys; value = sys.stdin.readline().rstrip('\\n'); assert value not in repr(sys.argv); print('received' if value else 'missing')"],
            Duration::from_secs(5),
            Some(secret),
        ).expect("private stdin reaches the child");
        assert_eq!(result, "received");
        let error = run_command_with_input(
            "python3",
            &[
                "-c",
                "import sys; print(sys.stdin.read(), file=sys.stderr); sys.exit(1)",
            ],
            Duration::from_secs(5),
            Some(secret),
        )
        .expect_err("nonzero status is reported");
        assert!(!error.message.contains(secret.trim_end()));
        assert!(error.message.contains("[hidden]"));
    }

    #[test]
    fn pactl_json_parsing_filters_monitors_and_computes_volume() {
        let sinks_json = r#"[
            {
                "name": "alsa_output.pci-0000_00_1f.3.analog-stereo",
                "description": "Built-in Audio Analog Stereo",
                "mute": false,
                "active_port": "analog-output-headphones",
                "ports": [
                    {"name": "analog-output-speaker", "description": "Speakers"},
                    {"name": "analog-output-headphones", "description": "Headphones"}
                ],
                "volume": {
                    "front-left": {"value": 32768},
                    "front-right": {"value": 32768}
                }
            },
            {
                "name": "alsa_output.pci-0000_00_1f.3.analog-stereo.monitor",
                "description": "Monitor of Built-in Audio",
                "mute": true,
                "volume": {"front-left": {"value": 65536}}
            }
        ]"#;
        let devices = parse_pactl_devices(
            sinks_json,
            "alsa_output.pci-0000_00_1f.3.analog-stereo",
        )
        .expect("sinks JSON should parse");
        assert_eq!(devices.len(), 1);
        assert_eq!(devices[0].id, "alsa_output.pci-0000_00_1f.3.analog-stereo");
        assert_eq!(devices[0].name, "Built-in Audio Analog Stereo");
        assert_eq!(devices[0].volume, 50);
        assert!(!devices[0].mute);
        assert!(devices[0].default);
        assert_eq!(devices[0].port, "analog-output-headphones");
        assert_eq!(devices[0].ports.len(), 2);
        assert_eq!(devices[0].ports[1].description, "Headphones");

        let sink_inputs_json = r#"[
            {
                "index": 42,
                "mute": true,
                "properties": {"application.name": "Firefox"},
                "volume": {"front-left": {"value": 65536}, "front-right": {"value": 49152}}
            }
        ]"#;
        let apps = parse_pactl_sink_inputs(sink_inputs_json).expect("sink-inputs should parse");
        assert_eq!(apps.len(), 1);
        assert_eq!(apps[0].id, "42");
        assert_eq!(apps[0].name, "Firefox");
        assert_eq!(apps[0].volume, 88);
        assert!(apps[0].mute);
    }

    #[test]
    fn nmcli_colon_escape_and_network_parsing() {
        let fields = nm_fields(r"AA\:BB\:CC\:DD\:EE\:FF:Home\:Net:82:WPA2");
        assert_eq!(
            fields,
            vec!["AA:BB:CC:DD:EE:FF", "Home:Net", "82", "WPA2"]
        );

        let wifi_raw = "\
 :CafeWiFi:45:--:11\\:22\\:33\\:44\\:55\\:66:wlan0\n\
*:Office\\:5G:78:WPA2:AA\\:BB\\:CC\\:DD\\:EE\\:FF:wlan0\n\
 :Office\\:5G:50:WPA2:12\\:34\\:56\\:78\\:9A\\:BC:wlan0\n\
 :StrongOpen:90:WPA3:FE\\:DC\\:BA\\:98\\:76\\:54:wlan0\n\
 ::80:WPA2:00\\:11\\:22\\:33\\:44\\:55:wlan0\n";
        let nets = parse_wifi_networks(wifi_raw);
        assert_eq!(nets.len(), 3);
        // Active network first, then highest signal descending.
        assert_eq!(nets[0].ssid, "Office:5G");
        assert!(nets[0].active);
        assert_eq!(nets[0].bssid, "AA:BB:CC:DD:EE:FF");
        assert_eq!(nets[1].ssid, "StrongOpen");
        assert_eq!(nets[1].signal, 90);
        assert_eq!(nets[2].ssid, "CafeWiFi");
        assert_eq!(nets[2].security, "");

        let devs = parse_nm_devices("wlan0:wifi:connected:Office\\:5G\nlo:loopback:unmanaged:--");
        assert_eq!(devs.len(), 2);
        assert_eq!(devs[0].connection, "Office:5G");
        assert_eq!(
            device_description(&devs[0], true).as_deref(),
            Some("Office:5G")
        );
    }

    #[test]
    fn meminfo_and_loadavg_parsing() {
        let meminfo = "\
MemTotal:       16384000 kB\n\
MemFree:         2000000 kB\n\
MemAvailable:    4096000 kB\n\
SwapTotal:       8388608 kB\n\
SwapFree:        6291456 kB\n";
        let pct = parse_meminfo(meminfo).expect("meminfo should parse");
        assert_eq!(pct, 75);

        let summary = parse_meminfo_summary(meminfo).expect("summary should parse");
        assert_eq!(summary.memory_percent, 75);
        assert!((summary.total_gib - 15.625).abs() < 1e-6);
        assert!((summary.used_gib - 11.71875).abs() < 1e-6);
        assert_eq!(summary.swap_percent, Some(25));

        let load = parse_loadavg("0.42 0.55 0.61 2/512 12345\n").expect("loadavg should parse");
        assert_eq!(load, ["0.42", "0.55", "0.61"]);

        assert!(parse_meminfo("MemTotal: 0 kB\nMemAvailable: 0 kB\n").is_err());
        assert!(parse_loadavg("0.42 0.55").is_err());
    }

    #[test]
    fn core_count_and_proc_pid_stat_parsing() {
        let stat_raw = "\
cpu  100 0 50 850 0 0 0 0 0 0\n\
cpu0 25 0 12 213 0 0 0 0 0 0\n\
cpu1 25 0 12 213 0 0 0 0 0 0\n\
cpu2 25 0 13 212 0 0 0 0 0 0\n\
cpu3 25 0 13 212 0 0 0 0 0 0\n\
intr 1000\n";
        assert_eq!(parse_core_count(stat_raw), 4);
        assert_eq!(parse_core_count("intr 1000\n"), 1);

        // Comm containing spaces and parentheses must parse safely.
        // Fields after `)`: state[0] ppid[1] .. utime[11]=120 stime[12]=30 .. rss[21]=65536
        let pid_line = "4242 (Web Content (1)) S 1 4242 4242 0 -1 4194304 10 0 0 0 120 30 0 0 20 0 4 0 100 999999 65536 18446744073709551615 0 0 0 0 0 0 0 0 0 0 0 0 17 0 0 0 0 0 0\n";
        let (pid, name, ticks, mem_mib, mem_pct) =
            parse_proc_pid_stat(pid_line, 4, 1024 * 1024).expect("pid stat should parse");
        assert_eq!(pid, 4242);
        assert_eq!(name, "Web Content (1)");
        assert_eq!(ticks, 150);
        assert_eq!(mem_mib, 256);
        assert!((mem_pct - 25.0).abs() < 1e-6);

        assert!(parse_proc_pid_stat("12 (bad) S 1 2 3\n", 4, 1024).is_none());
    }

    #[test]
    fn read_top_processes_filters_kernel_threads_and_ranks_cpu_then_mem() {
        let nanos = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let root = std::env::temp_dir().join(format!("kanso-proc-test-{}-{nanos}", std::process::id()));
        fs::create_dir_all(root.join("101")).expect("mkdir 101");
        fs::create_dir_all(root.join("102")).expect("mkdir 102");
        fs::create_dir_all(root.join("103")).expect("mkdir 103");
        fs::create_dir_all(root.join("notapid")).expect("mkdir notapid");

        let make_stat = |pid: u32, name: &str, utime: u64, stime: u64, rss: u64| {
            format!(
                "{pid} ({name}) S 1 {pid} {pid} 0 -1 0 0 0 0 0 {utime} {stime} 0 0 20 0 1 0 10 1000 {rss} 0\n"
            )
        };
        // PID 101: kernel thread (0 rss, 0 cpu delta) -> filtered out.
        fs::write(root.join("101/stat"), make_stat(101, "kworker/0:1", 10, 0, 0)).expect("w101");
        // PID 102: medium memory, high CPU delta (200 -> 450 = 250 out of 1000 = 25%).
        fs::write(root.join("102/stat"), make_stat(102, "cargo", 350, 100, 16384)).expect("w102");
        // PID 103: high memory, low CPU delta (50 -> 70 = 20 out of 1000 = 2%).
        fs::write(root.join("103/stat"), make_stat(103, "firefox", 60, 10, 131072)).expect("w103");

        let mut prev_pids = HashMap::new();
        prev_pids.insert(101, 10);
        prev_pids.insert(102, 200);
        prev_pids.insert(103, 50);

        let (top, ticks) = read_top_processes_from(&root, Some(1000), Some(2000), &prev_pids, 16_384_000);
        assert_eq!(ticks.get(&102), Some(&450));
        assert_eq!(top.len(), 2);
        assert_eq!(top[0].pid, 102);
        assert_eq!(top[0].name, "cargo");
        assert!((top[0].cpu_percent - 25.0).abs() < 1e-6);
        assert_eq!(top[1].pid, 103);
        assert!((top[1].cpu_percent - 2.0).abs() < 1e-6);
        assert!(top[1].memory_mib > 0);

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn bluez_device_sorting_order() {
        let mut devices = vec![
            BluetoothDevice {
                path: "/org/bluez/hci0/dev_1".into(),
                alias: "Unpaired Speaker".into(),
                address: "01".into(),
                connected: false,
                paired: false,
                trusted: false,
                icon: String::new(),
            },
            BluetoothDevice {
                path: "/org/bluez/hci0/dev_2".into(),
                alias: "Paired Mouse".into(),
                address: "02".into(),
                connected: false,
                paired: true,
                trusted: true,
                icon: String::new(),
            },
            BluetoothDevice {
                path: "/org/bluez/hci0/dev_3".into(),
                alias: "Active Headphones".into(),
                address: "03".into(),
                connected: true,
                paired: true,
                trusted: true,
                icon: String::new(),
            },
            BluetoothDevice {
                path: "/org/bluez/hci0/dev_4".into(),
                alias: "Another Paired".into(),
                address: "04".into(),
                connected: false,
                paired: true,
                trusted: true,
                icon: String::new(),
            },
        ];
        sort_bluetooth_devices(&mut devices);
        let aliases: Vec<&str> = devices.iter().map(|d| d.alias.as_str()).collect();
        assert_eq!(
            aliases,
            vec![
                "Active Headphones",
                "Another Paired",
                "Paired Mouse",
                "Unpaired Speaker"
            ]
        );
    }

    #[test]
    fn passkey_validation_range() {
        assert_eq!(validate_passkey("0").expect("0 valid"), 0);
        assert_eq!(validate_passkey("004219").expect("leading zeros valid"), 4219);
        assert_eq!(validate_passkey("999999").expect("999999 valid"), 999_999);
        assert!(validate_passkey("1000000").is_err());
        assert!(validate_passkey("-1").is_err());
        assert!(validate_passkey("abc").is_err());
        assert!(validate_passkey("").is_err());
    }

    #[test]
    fn battery_estimate_formatting() {
        let discharging = vec![BatterySummary {
            name: "BAT0".into(),
            capacity: 83,
            status: "Discharging".into(),
            time_remaining_min: Some(147),
        }];
        assert_eq!(
            format_battery_estimate(&discharging).as_deref(),
            Some("Est. 2h 27m remaining")
        );
        let charging = vec![BatterySummary {
            name: "BAT0".into(),
            capacity: 50,
            status: "Charging".into(),
            time_remaining_min: Some(45),
        }];
        assert_eq!(
            format_battery_estimate(&charging).as_deref(),
            Some("Est. 45m to full")
        );
        let idle = vec![BatterySummary {
            name: "BAT0".into(),
            capacity: 80,
            status: "Not charging".into(),
            time_remaining_min: None,
        }];
        assert_eq!(format_battery_estimate(&idle), None);
        assert_eq!(power_profile_label("ultra-power-saver"), "Ultra Power Saver");
    }

    #[test]
    fn read_batteries_discovers_bat1_only_and_empty_desktop() {
        let nanos = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let root = env::temp_dir().join(format!("kanso-controls-bat1-{nanos}-{}", std::process::id()));
        let power = root.join("power_supply");
        let bat = power.join("BAT1");
        fs::create_dir_all(&bat).expect("mkdir BAT1");
        for (key, value) in [
            ("type", "Battery"),
            ("scope", "System"),
            ("present", "1"),
            ("capacity", "42"),
            ("status", "Discharging"),
        ] {
            fs::write(bat.join(key), value).expect("write sysfs");
        }
        let found = read_batteries_from(&power);
        assert_eq!(found.len(), 1);
        assert_eq!(found[0].name, "BAT1");
        assert_eq!(found[0].capacity, 42);

        // Desktop PC / VM with no battery at all: empty, not an error.
        let empty = root.join("no-power");
        fs::create_dir_all(&empty).expect("mkdir empty");
        assert!(read_batteries_from(&empty).is_empty());
        assert!(read_batteries_from(&root.join("missing")).is_empty());
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn resolve_scripts_dir_falls_back_to_packaged_lib() {
        let nanos = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let root = env::temp_dir().join(format!("kanso-controls-scripts-{nanos}-{}", std::process::id()));
        let packaged_lib = root.join("usr/lib/kanso");
        let packaged_scripts = packaged_lib.join("scripts");
        fs::create_dir_all(&packaged_scripts).expect("packaged scripts dir");
        fs::write(packaged_scripts.join("settings_backend.py"), "").expect("backend file");

        let home = root.join("home");
        fs::create_dir_all(&home).expect("home");
        let resolved = resolve_scripts_dir(
            None,
            Some(Path::new("/usr/bin/kanso-shell")),
            Some(&home),
            &packaged_lib,
        );
        assert_eq!(resolved, packaged_scripts);

        let dev_scripts = home.join(".local/share/kanso/source/scripts");
        fs::create_dir_all(&dev_scripts).expect("dev scripts");
        fs::write(dev_scripts.join("settings_backend.py"), "").expect("dev backend");
        let resolved_dev = resolve_scripts_dir(
            None,
            Some(Path::new("/usr/bin/kanso-shell")),
            Some(&home),
            &packaged_lib,
        );
        assert_eq!(resolved_dev, dev_scripts);

        let _ = fs::remove_dir_all(&root);
    }
}
