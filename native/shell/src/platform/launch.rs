//! Application launch delegation and transient systemd scope helpers.

use crate::platform::paths::RepoPaths;
use gio::prelude::*;
use std::env;
use std::fmt;
use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

const SYSTEMD_RUN_TIMEOUT: Duration = Duration::from_secs(4);
static UNIT_COUNTER: AtomicU64 = AtomicU64::new(1);

/// Session environment variables forwarded to transient `systemd-run` app units
/// (matching `desktop_session.py::ENVIRONMENT` and `desktop_launch.py`).
pub const FORWARDED_ENV: &[&str] = &[
    "WAYLAND_DISPLAY",
    "DISPLAY",
    "HYPRLAND_INSTANCE_SIGNATURE",
    "XDG_CURRENT_DESKTOP",
    "XDG_SESSION_TYPE",
    "KANSO_TERMINAL",
    "PATH",
    "DBUS_SESSION_BUS_ADDRESS",
];

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum LaunchError {
    InvalidCommand(String),
    NotInstalled(String),
    DesktopEntryUnavailable(String),
    Timeout,
    Failed(String),
}

impl fmt::Display for LaunchError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::InvalidCommand(msg)
            | Self::NotInstalled(msg)
            | Self::DesktopEntryUnavailable(msg)
            | Self::Failed(msg) => f.write_str(msg),
            Self::Timeout => {
                write!(f, "The application could not be started independently. Try again.")
            }
        }
    }
}

impl std::error::Error for LaunchError {}

fn is_executable_file(path: &Path) -> bool {
    fs::metadata(path)
        .map(|m| m.is_file() && (m.permissions().mode() & 0o111) != 0)
        .unwrap_or(false)
}

/// Resolve an executable name via `PATH` or direct filesystem path.
pub fn resolve_executable(program: &str, path_env: Option<&str>) -> Option<PathBuf> {
    if program.is_empty() || program.contains('\0') {
        return None;
    }
    let candidate = Path::new(program);
    if program.contains('/') {
        return is_executable_file(candidate).then(|| candidate.to_path_buf());
    }
    let path_str = path_env?;
    for dir in env::split_paths(path_str) {
        let full = dir.join(program);
        if is_executable_file(&full) {
            return Some(full);
        }
    }
    None
}

/// Validate `argv` and resolve the executable path (matching `desktop_launch.py`).
pub fn validate_argv(argv: &[String], path_env: Option<&str>) -> Result<PathBuf, LaunchError> {
    if argv.is_empty() || argv.iter().any(|arg| arg.contains('\0')) {
        return Err(LaunchError::InvalidCommand(
            "The application command is invalid.".to_string(),
        ));
    }
    let program = &argv[0];
    if program.is_empty() {
        return Err(LaunchError::InvalidCommand(
            "The application command is invalid.".to_string(),
        ));
    }
    resolve_executable(program, path_env)
        .ok_or_else(|| LaunchError::NotInstalled(format!("{program} is not installed.")))
}

fn generate_unit_name() -> String {
    let mut bytes = [0u8; 16];
    if let Ok(mut f) = fs::File::open("/dev/urandom") {
        use std::io::Read;
        if f.read_exact(&mut bytes).is_ok() {
            let hex: String = bytes.iter().map(|b| format!("{b:02x}")).collect();
            return format!("app-kanso-{hex}.service");
        }
    }
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let seq = UNIT_COUNTER.fetch_add(1, Ordering::Relaxed);
    format!("app-kanso-{nanos:016x}{:08x}{seq:08x}.service", std::process::id())
}

/// Build `systemd-run` arguments matching `scripts/desktop_launch.py`.
pub fn build_systemd_run_args(
    executable: &Path,
    tail_args: &[String],
    working_dir: &Path,
    unit_name: &str,
    forwarded_env: &[(String, String)],
) -> Vec<String> {
    let mut args = vec![
        "--user".to_string(),
        "--quiet".to_string(),
        "--collect".to_string(),
        "--no-ask-password".to_string(),
        format!("--unit={unit_name}"),
        "--slice=app.slice".to_string(),
        "--property=Type=exec".to_string(),
        "--property=ExitType=cgroup".to_string(),
        "--expand-environment=no".to_string(),
        "--property=PartOf=kanso-desktop-session.target".to_string(),
        format!("--working-directory={}", working_dir.display()),
    ];
    for (key, val) in forwarded_env {
        args.push(format!("--setenv={key}={val}"));
    }
    args.push("--".to_string());
    args.push(executable.to_string_lossy().into_owned());
    args.extend(tail_args.iter().cloned());
    args
}

fn resolve_working_dir(cwd: Option<&Path>) -> PathBuf {
    if let Some(dir) = cwd
        && dir.is_dir()
    {
        return dir.to_path_buf();
    }
    if let Ok(cur) = env::current_dir()
        && cur.is_dir()
    {
        return cur;
    }
    env::var_os("HOME")
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("/"))
}

fn collect_forwarded_env() -> Vec<(String, String)> {
    FORWARDED_ENV
        .iter()
        .filter_map(|&key| env::var(key).ok().map(|val| (key.to_string(), val)))
        .collect()
}

/// Launch an executable in its own transient user systemd cgroup unit.
/// Returns the created systemd unit name on success.
pub fn launch_sync(argv: &[String], cwd: Option<&Path>) -> Result<String, LaunchError> {
    let path_env = env::var("PATH").ok();
    let executable = validate_argv(argv, path_env.as_deref())?;
    let unit = generate_unit_name();
    let working_dir = resolve_working_dir(cwd);
    let env_vars = collect_forwarded_env();
    let run_args = build_systemd_run_args(&executable, &argv[1..], &working_dir, &unit, &env_vars);

    let mut child = Command::new("systemd-run")
        .args(&run_args)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|_| LaunchError::Timeout)?;

    let deadline = Instant::now() + SYSTEMD_RUN_TIMEOUT;
    loop {
        match child.try_wait() {
            Ok(Some(status)) => {
                let output = child.wait_with_output().map_err(|_| LaunchError::Timeout)?;
                if status.success() {
                    return Ok(unit);
                }
                let stderr = String::from_utf8_lossy(&output.stderr);
                let msg = stderr.trim();
                let summary = if msg.is_empty() {
                    "The application could not be started.".to_string()
                } else {
                    msg.chars().take(500).collect()
                };
                return Err(LaunchError::Failed(summary));
            }
            Ok(None) => {
                if Instant::now() >= deadline {
                    let _ = child.kill();
                    let _ = child.wait();
                    return Err(LaunchError::Timeout);
                }
                thread::sleep(Duration::from_millis(20));
            }
            Err(_) => return Err(LaunchError::Timeout),
        }
    }
}

/// Launch `argv` off the GTK main thread and deliver the result on `glib::MainContext::default()`.
pub fn launch_async<F>(argv: Vec<String>, cwd: Option<PathBuf>, on_done: F)
where
    F: FnOnce(Result<String, LaunchError>) + Send + 'static,
{
    thread::Builder::new()
        .name("kanso-launch".to_string())
        .spawn(move || {
            let result = launch_sync(&argv, cwd.as_deref());
            let mut cb = Some(on_done);
            glib::MainContext::default().invoke(move || {
                if let Some(done) = cb.take() {
                    done(result);
                }
            });
        })
        .ok();
}

/// Launch a `.desktop` file independently via `gio launch` inside a transient unit.
pub fn launch_desktop_file(path: &Path) -> Result<String, LaunchError> {
    if !path.is_file() {
        return Err(LaunchError::DesktopEntryUnavailable(
            "The application desktop entry is unavailable.".to_string(),
        ));
    }
    let args = vec![
        "gio".to_string(),
        "launch".to_string(),
        path.to_string_lossy().into_owned(),
    ];
    launch_sync(&args, None)
}

fn xdg_application_dirs() -> Vec<PathBuf> {
    let mut dirs = Vec::new();
    if let Some(data_home) = env::var_os("XDG_DATA_HOME").filter(|v| !v.is_empty()) {
        dirs.push(PathBuf::from(data_home).join("applications"));
    } else if let Some(home) = env::var_os("HOME").filter(|v| !v.is_empty()) {
        dirs.push(PathBuf::from(home).join(".local/share/applications"));
    }
    let data_dirs = env::var("XDG_DATA_DIRS")
        .ok()
        .filter(|v| !v.is_empty())
        .unwrap_or_else(|| "/usr/local/share:/usr/share".to_string());
    for dir in data_dirs.split(':').filter(|s| !s.is_empty()) {
        dirs.push(PathBuf::from(dir).join("applications"));
    }
    dirs
}

fn find_desktop_entry_path(desktop_id: &str) -> Option<PathBuf> {
    for dir in xdg_application_dirs() {
        let direct = dir.join(desktop_id);
        if direct.is_file() {
            return Some(direct);
        }
        // GLib maps vendor-prefixed IDs like `org-kde-app.desktop` to `org/kde/app.desktop`.
        if desktop_id.contains('-') {
            let nested = dir.join(desktop_id.replace('-', "/"));
            if nested.is_file() {
                return Some(nested);
            }
        }
    }
    None
}

/// Launch an installed application by desktop ID (e.g. `"kitty.desktop"`).
pub fn launch_app_id(desktop_id: &str) -> Result<String, LaunchError> {
    if desktop_id.is_empty() || desktop_id.contains('/') || desktop_id.contains('\0') {
        return Err(LaunchError::InvalidCommand(
            "Choose an installed application.".to_string(),
        ));
    }
    let app = gio::AppInfo::all()
        .into_iter()
        .find(|info| info.id().as_deref() == Some(desktop_id))
        .ok_or_else(|| {
            LaunchError::DesktopEntryUnavailable(
                "This application is no longer available.".to_string(),
            )
        })?;
    if !app.should_show() {
        return Err(LaunchError::DesktopEntryUnavailable(
            "This application is no longer available.".to_string(),
        ));
    }
    let filename = find_desktop_entry_path(desktop_id).ok_or_else(|| {
        LaunchError::DesktopEntryUnavailable(
            "The application desktop entry is unavailable.".to_string(),
        )
    })?;
    launch_desktop_file(&filename)
}

/// Launch a script under `paths.scripts_dir` in an independent user cgroup.
pub fn launch_script(
    paths: &RepoPaths,
    script_name: &str,
    args: &[&str],
) -> Result<String, LaunchError> {
    let mut argv = vec![paths.script(script_name).to_string_lossy().into_owned()];
    argv.extend(args.iter().map(|s| (*s).to_string()));
    launch_sync(&argv, None)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn temp_bin_dir(label: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let dir = env::temp_dir().join(format!("kanso-launch-{label}-{nanos}-{}", std::process::id()));
        fs::create_dir_all(&dir).expect("create temp dir");
        dir
    }

    #[test]
    fn validates_argv_and_resolves_executables() {
        let dir = temp_bin_dir("exec");
        let bin = dir.join("my-app");
        fs::write(&bin, b"#!/bin/sh\n").expect("write script");
        fs::set_permissions(&bin, fs::Permissions::from_mode(0o755)).expect("chmod");

        let resolved = validate_argv(
            &["my-app".to_string(), "--flag".to_string()],
            Some(dir.to_string_lossy().as_ref()),
        )
        .expect("resolved");
        assert_eq!(resolved, bin);

        assert!(matches!(
            validate_argv(&[], None),
            Err(LaunchError::InvalidCommand(_))
        ));
        assert!(matches!(
            validate_argv(&["bad\0arg".to_string()], None),
            Err(LaunchError::InvalidCommand(_))
        ));
        assert!(matches!(
            validate_argv(&["nonexistent-tool-xyz".to_string()], Some("/nonexistent")),
            Err(LaunchError::NotInstalled(_))
        ));

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn builds_systemd_run_args_matching_desktop_launch_contract() {
        let args = build_systemd_run_args(
            Path::new("/usr/bin/kitty"),
            &["--title".to_string(), "Notes".to_string()],
            Path::new("/tmp"),
            "app-kanso-1234.service",
            &[
                ("WAYLAND_DISPLAY".to_string(), "wayland-1".to_string()),
                ("KANSO_TERMINAL".to_string(), "kitty".to_string()),
            ],
        );

        assert!(args.contains(&"--unit=app-kanso-1234.service".to_string()));
        assert!(args.contains(&"--slice=app.slice".to_string()));
        assert!(args.contains(&"--property=Type=exec".to_string()));
        assert!(args.contains(&"--property=ExitType=cgroup".to_string()));
        assert!(args.contains(&"--expand-environment=no".to_string()));
        assert!(args.contains(&"--property=PartOf=kanso-desktop-session.target".to_string()));
        assert!(args.contains(&"--working-directory=/tmp".to_string()));
        assert!(args.contains(&"--setenv=WAYLAND_DISPLAY=wayland-1".to_string()));
        let sep_idx = args.iter().position(|a| a == "--").expect("separator");
        assert_eq!(&args[sep_idx + 1..], &["/usr/bin/kitty", "--title", "Notes"]);
    }

    #[test]
    fn launch_desktop_file_rejects_missing_path() {
        assert!(matches!(
            launch_desktop_file(Path::new("/definitely/missing/app.desktop")),
            Err(LaunchError::DesktopEntryUnavailable(_))
        ));
    }
}
