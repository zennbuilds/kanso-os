//! Hyprsunset night-light status over direct Unix socket IPC and async toggle helpers.

use std::env;
use std::io::{Read, Write};
use std::os::unix::net::UnixStream;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};

use glib::prelude::*;

use crate::config::preferences::ShellPreferences;
use crate::platform::paths::RepoPaths;

const IPC_TIMEOUT: Duration = Duration::from_millis(700);
const DEFAULT_KELVIN: u32 = 6500;
const UNIT_NAME: &str = "kanso-night-light.service";
const SYSTEMD_BUS: &str = "org.freedesktop.systemd1";
const SYSTEMD_PATH: &str = "/org/freedesktop/systemd1";
const SYSTEMD_MGR_IFACE: &str = "org.freedesktop.systemd1.Manager";
const DBUS_TIMEOUT_MS: i32 = 1500;
const STARTUP_WAIT: Duration = Duration::from_millis(3500);
const POLL_STEP: Duration = Duration::from_millis(25);

static TOGGLE_LOCK: OnceLock<Mutex<()>> = OnceLock::new();
static IS_VM: OnceLock<bool> = OnceLock::new();

/// Interprets `systemd-detect-virt --vm --quiet` exit status (`0` indicates a VM).
pub fn is_vm_from_exit_status(code: Option<i32>) -> bool {
    code == Some(0)
}

/// Returns `true` when running inside a virtual machine where `hyprsunset` lacks hardware gamma LUT support.
pub fn is_vm() -> bool {
    *IS_VM.get_or_init(|| {
        let code = std::process::Command::new("systemd-detect-virt")
            .args(["--vm", "--quiet"])
            .status()
            .ok()
            .and_then(|s| s.code());
        is_vm_from_exit_status(code)
    })
}

/// Returns `true` when Night Light (`hyprsunset`) is supported on this host.
pub fn is_supported() -> bool {
    !is_vm()
}

/// Current night-light state queried from `hyprsunset`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct NightLightStatus {
    pub enabled: bool,
    pub kelvin: u32,
    pub available: bool,
}

impl Default for NightLightStatus {
    fn default() -> Self {
        Self {
            enabled: false,
            kelvin: DEFAULT_KELVIN,
            available: false,
        }
    }
}

/// Converts UI night-light strength (`0..=100`) to color temperature in Kelvin (`6500..=1500`).
pub fn kelvin_from_strength(strength: u8) -> u32 {
    let clamped = u32::from(strength.min(100));
    6500 - 50 * clamped
}

/// Returns the `.hyprsunset.sock` path under `$XDG_RUNTIME_DIR/hypr/$HYPRLAND_INSTANCE_SIGNATURE`.
pub fn socket_path() -> Option<PathBuf> {
    let runtime = env::var_os("XDG_RUNTIME_DIR")
        .filter(|s| !s.is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(glib::user_runtime_dir);
    let sig = env::var_os("HYPRLAND_INSTANCE_SIGNATURE").filter(|s| !s.is_empty())?;
    Some(runtime.join("hypr").join(sig).join(".hyprsunset.sock"))
}

/// Sends a single command to the specified `.hyprsunset.sock` path and reads its reply without waiting for EOF.
pub fn ipc_on(path: &Path, command: &str) -> Option<String> {
    let mut stream = UnixStream::connect(path).ok()?;
    let _ = stream.set_read_timeout(Some(IPC_TIMEOUT));
    let _ = stream.set_write_timeout(Some(IPC_TIMEOUT));
    stream.write_all(command.as_bytes()).ok()?;
    let mut buf = [0u8; 512];
    let n = stream.read(&mut buf).ok()?;
    if n == 0 {
        return None;
    }
    let reply = String::from_utf8_lossy(&buf[..n]);
    Some(reply.trim().to_string())
}

/// Sends a single command to the active `hyprsunset` Unix socket.
pub fn ipc(command: &str) -> Option<String> {
    let path = socket_path()?;
    ipc_on(&path, command)
}

/// Interprets raw `temperature` and `identity get` IPC responses.
pub fn status_from_ipc(temp_reply: Option<&str>, identity_reply: Option<&str>) -> NightLightStatus {
    let (Some(temp_raw), Some(id_raw)) = (temp_reply, identity_reply) else {
        return NightLightStatus::default();
    };
    let Ok(kelvin) = temp_raw.trim().parse::<u32>() else {
        return NightLightStatus::default();
    };
    let identity = id_raw.trim();
    if identity != "true" && identity != "false" {
        return NightLightStatus::default();
    }
    NightLightStatus {
        enabled: identity == "false",
        kelvin,
        available: true,
    }
}

/// Queries `hyprsunset` directly via Unix socket without spawning any subprocesses.
pub fn status() -> NightLightStatus {
    if is_vm() {
        return NightLightStatus::default();
    }
    let Some(path) = socket_path() else {
        return NightLightStatus::default();
    };
    if !path.exists() {
        return NightLightStatus::default();
    }
    let temp = ipc_on(&path, "temperature");
    let identity = ipc_on(&path, "identity get");
    status_from_ipc(temp.as_deref(), identity.as_deref())
}

fn start_unit_dbus() -> bool {
    let Ok(conn) = gio::bus_get_sync(gio::BusType::Session, gio::Cancellable::NONE) else {
        return false;
    };
    let _ = conn.call_sync(
        Some(SYSTEMD_BUS),
        SYSTEMD_PATH,
        SYSTEMD_MGR_IFACE,
        "ResetFailedUnit",
        Some(&(UNIT_NAME,).to_variant()),
        None,
        gio::DBusCallFlags::NONE,
        DBUS_TIMEOUT_MS,
        gio::Cancellable::NONE,
    );
    conn.call_sync(
        Some(SYSTEMD_BUS),
        SYSTEMD_PATH,
        SYSTEMD_MGR_IFACE,
        "StartUnit",
        Some(&(UNIT_NAME, "replace").to_variant()),
        Some(glib::VariantTy::new("(o)").expect("valid variant type")),
        gio::DBusCallFlags::NONE,
        DBUS_TIMEOUT_MS,
        gio::Cancellable::NONE,
    )
    .is_ok()
}

fn configured_kelvin() -> u32 {
    let prefs_file = RepoPaths::resolve().preferences_file;
    let prefs = ShellPreferences::read_or_default(&prefs_file);
    kelvin_from_strength(prefs.night_strength.clamp(0, 100) as u8)
}

fn toggle_sync() -> NightLightStatus {
    if is_vm() {
        return NightLightStatus::default();
    }
    let _guard = TOGGLE_LOCK.get_or_init(|| Mutex::new(())).lock();
    let mut current = status();
    if !current.available {
        if !start_unit_dbus() {
            eprintln!("Night light could not start {UNIT_NAME} over session D-Bus.");
            return current;
        }
        let deadline = Instant::now() + STARTUP_WAIT;
        while Instant::now() < deadline {
            std::thread::sleep(POLL_STEP);
            current = status();
            if current.available {
                break;
            }
        }
        if !current.available {
            eprintln!("Night light backend ({UNIT_NAME}) did not expose .hyprsunset.sock in time.");
            return current;
        }
    }

    let Some(path) = socket_path() else {
        return NightLightStatus::default();
    };
    let cmd = if current.enabled {
        "identity".to_string()
    } else {
        format!("temperature {}", configured_kelvin())
    };
    let reply = ipc_on(&path, &cmd);
    if reply.as_deref() != Some("ok") {
        eprintln!(
            "Night light backend rejected '{cmd}': {}",
            reply.as_deref().unwrap_or("no response")
        );
    }
    status()
}

fn apply_strength_sync() -> NightLightStatus {
    if is_vm() {
        return NightLightStatus::default();
    }
    let _guard = TOGGLE_LOCK.get_or_init(|| Mutex::new(())).lock();
    let current = status();
    if current.available && current.enabled {
        let cmd = format!("temperature {}", configured_kelvin());
        if let Some(path) = socket_path() {
            let _ = ipc_on(&path, &cmd);
        }
    }
    status()
}

/// Toggles night-light off the GTK main thread via `.hyprsunset.sock` + systemd D-Bus, then invokes `on_done` on the main loop.
pub fn toggle_async<F>(_scripts_dir: PathBuf, on_done: F)
where
    F: FnOnce(NightLightStatus) + 'static,
{
    glib::spawn_future_local(async move {
        let st = gio::spawn_blocking(toggle_sync)
            .await
            .unwrap_or_default();
        on_done(st);
    });
}

/// Applies the persisted night-light strength off the GTK main thread via `.hyprsunset.sock`.
pub fn apply_strength_async<F>(_scripts_dir: PathBuf, on_done: F)
where
    F: FnOnce(NightLightStatus) + 'static,
{
    glib::spawn_future_local(async move {
        let st = gio::spawn_blocking(apply_strength_sync)
            .await
            .unwrap_or_default();
        on_done(st);
    });
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    #[test]
    fn converts_strength_to_kelvin() {
        assert_eq!(kelvin_from_strength(0), 6500);
        assert_eq!(kelvin_from_strength(40), 4500);
        assert_eq!(kelvin_from_strength(100), 1500);
        assert_eq!(kelvin_from_strength(250), 1500);
    }

    #[test]
    fn parses_ipc_status_replies() {
        assert_eq!(
            status_from_ipc(Some("4500\n"), Some("false\n")),
            NightLightStatus {
                enabled: true,
                kelvin: 4500,
                available: true,
            }
        );
        assert_eq!(
            status_from_ipc(Some("6500"), Some("true")),
            NightLightStatus {
                enabled: false,
                kelvin: 6500,
                available: true,
            }
        );
        assert_eq!(
            status_from_ipc(None, None),
            NightLightStatus {
                enabled: false,
                kelvin: 6500,
                available: false,
            }
        );
        assert_eq!(
            status_from_ipc(Some("4500"), Some("invalid")),
            NightLightStatus::default()
        );
    }

    #[test]
    fn absent_socket_returns_none() {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .expect("clock")
            .as_nanos();
        let missing = std::env::temp_dir().join(format!(
            "kanso-shell-missing-hyprsunset-{}-{nanos}.sock",
            std::process::id()
        ));
        assert_eq!(ipc_on(&missing, "temperature"), None);
    }

    #[test]
    fn ipc_on_reads_reply_without_waiting_for_eof() {
        use std::os::unix::net::UnixListener;
        use std::time::Instant;

        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .expect("clock")
            .as_nanos();
        let sock_path = std::env::temp_dir().join(format!(
            "kanso-shell-test-hyprsunset-{}-{nanos}.sock",
            std::process::id()
        ));
        let listener = UnixListener::bind(&sock_path).expect("bind test socket");
        let server = std::thread::spawn(move || {
            let (mut conn, _) = listener.accept().expect("accept");
            let mut req = [0u8; 64];
            let _ = conn.read(&mut req);
            conn.write_all(b"4500\n").expect("write reply");
            // Keep connection open past IPC_TIMEOUT if client wrongly waited for EOF.
            std::thread::sleep(Duration::from_millis(900));
        });

        let started = Instant::now();
        let reply = ipc_on(&sock_path, "temperature");
        let elapsed = started.elapsed();
        let _ = std::fs::remove_file(&sock_path);
        assert_eq!(reply.as_deref(), Some("4500"));
        assert!(
            elapsed < Duration::from_millis(300),
            "ipc_on blocked waiting for EOF: {elapsed:?}"
        );
        let _ = server.join();
    }

    #[test]
    fn interprets_systemd_detect_virt_exit_status() {
        assert!(is_vm_from_exit_status(Some(0)));
        assert!(!is_vm_from_exit_status(Some(1)));
        assert!(!is_vm_from_exit_status(None));
    }
}
