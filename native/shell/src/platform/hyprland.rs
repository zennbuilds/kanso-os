//! Hyprland `.socket.sock` and `.socket2.sock` IPC client and event monitor.

use serde::{Deserialize, Serialize};
use std::env;
use std::fmt;
use std::io::{Read, Write};
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
use std::os::unix::net::UnixStream;
use std::path::{Path, PathBuf};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

const SOCKET_TIMEOUT: Duration = Duration::from_secs(1);
const TRANSIENT_TIMEOUT: Duration = Duration::from_millis(80);
const RECONNECT_BACKOFF_MS: i32 = 2000;
const COALESCE_WINDOW_MS: i32 = 16;

/// Errors returned by Hyprland socket queries and dispatchers.
#[derive(Debug)]
pub enum HyprError {
    MissingSignature,
    Io(std::io::Error),
    Json(serde_json::Error),
    InvalidBatchCount { expected: usize, actual: usize },
    InvalidDispatcher(String),
    DispatchRejected(String),
}

impl fmt::Display for HyprError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::MissingSignature => write!(f, "HYPRLAND_INSTANCE_SIGNATURE is not set"),
            Self::Io(err) => write!(f, "Hyprland socket I/O error: {err}"),
            Self::Json(err) => write!(f, "Hyprland JSON parse error: {err}"),
            Self::InvalidBatchCount { expected, actual } => {
                write!(f, "Hyprland batch returned {actual} parts, expected {expected}")
            }
            Self::InvalidDispatcher(name) => write!(f, "Invalid Hyprland dispatcher: {name}"),
            Self::DispatchRejected(msg) => write!(f, "Hyprland dispatch rejected: {msg}"),
        }
    }
}

impl std::error::Error for HyprError {}

impl From<std::io::Error> for HyprError {
    fn from(value: std::io::Error) -> Self {
        Self::Io(value)
    }
}

impl From<serde_json::Error> for HyprError {
    fn from(value: serde_json::Error) -> Self {
        Self::Json(value)
    }
}

/// Workspace reference embedded in Hyprland monitor/client/activewindow JSON.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct WorkspaceRef {
    pub id: i64,
    pub name: String,
}

/// Hyprland `monitors -j` entry.
#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct HyprMonitor {
    pub id: i64,
    pub name: String,
    pub width: i32,
    pub height: i32,
    pub x: i32,
    pub y: i32,
    pub scale: f64,
    pub transform: i32,
    pub focused: bool,
    pub disabled: bool,
    pub reserved: [i32; 4],
    #[serde(rename = "activeWorkspace")]
    pub active_workspace: WorkspaceRef,
}

/// Hyprland `workspaces -j` entry.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct HyprWorkspace {
    pub id: i64,
    pub name: String,
    pub monitor: String,
    pub windows: i32,
}

/// Hyprland `clients -j` entry.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct HyprClient {
    pub address: String,
    pub mapped: bool,
    pub hidden: bool,
    #[serde(rename = "focusHistoryID")]
    pub focus_history_id: Option<i64>,
    #[serde(rename = "initialClass")]
    pub initial_class: String,
    #[serde(rename = "stableId")]
    pub stable_id: String,
    pub pid: i32,
    pub class: String,
    pub title: String,
    pub monitor: i64,
    pub workspace: WorkspaceRef,
    pub floating: bool,
    #[serde(rename = "at")]
    pub position: [i32; 2],
    pub size: [i32; 2],
    pub urgent: bool,
}

/// Hyprland `activewindow -j` entry.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct HyprActiveWindow {
    pub address: String,
    pub class: String,
    pub title: String,
    pub monitor: i64,
    pub workspace: WorkspaceRef,
    pub floating: bool,
    pub size: [i32; 2],
}

/// Hyprland `cursorpos -j` coordinates.
#[derive(Debug, Clone, Copy, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct CursorPos {
    pub x: f64,
    pub y: f64,
}

/// Hyprland `materialstatus` response from the native glass compositor plugin.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct MaterialStatus {
    pub protocol: Option<i64>,
    pub retiring: Option<bool>,
}

impl MaterialStatus {
    /// Returns `true` when the active compositor material renderer is protocol >= 2 and not retiring.
    pub fn is_session_active(&self) -> bool {
        matches!(self.protocol, Some(proto) if proto >= 2) && self.retiring == Some(false)
    }
}

/// Coalesced compositor snapshot fetched off the GTK main thread.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct HyprSnapshot {
    pub monitors: Vec<HyprMonitor>,
    pub workspaces: Vec<HyprWorkspace>,
    pub active_window: Option<HyprActiveWindow>,
    pub clients: Vec<HyprClient>,
}

/// Parsed `.socket2.sock` event relevant to shell state.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum HyprEvent {
    Workspace(String),
    WorkspaceV2 { id: i64, name: String },
    FocusedMon { monitor: String, workspace: String },
    FocusedMonV2 { monitor: String, id: i64, workspace: String },
    ActiveWindow { class: String, title: String },
    ActiveWindowV2 { address: String },
    MonitorAdded(String),
    MonitorRemoved(String),
    CreateWorkspace(String),
    DestroyWorkspace(String),
    MoveWorkspace(String),
    Urgent { address: String },
    OpenWindow(String),
    CloseWindow(String),
    WindowTitle(String),
}

/// Coalesced batch of events from `.socket2.sock`.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct EventBatch {
    pub urgent_addresses: Vec<String>,
    pub refresh_needed: bool,
    pub events: Vec<HyprEvent>,
}

/// Direct Unix socket client for Hyprland IPC.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct HyprlandClient {
    socket_path: Option<PathBuf>,
    event_socket_path: Option<PathBuf>,
}

impl HyprlandClient {
    /// Construct a client from `$XDG_RUNTIME_DIR` and `$HYPRLAND_INSTANCE_SIGNATURE`.
    pub fn from_env(runtime_dir: &Path) -> Self {
        let signature = env::var("HYPRLAND_INSTANCE_SIGNATURE")
            .ok()
            .filter(|s| !s.is_empty());
        Self::with_signature(runtime_dir, signature.as_deref())
    }

    /// Construct a client for an explicit runtime directory and optional instance signature.
    pub fn with_signature(runtime_dir: &Path, signature: Option<&str>) -> Self {
        let base = signature.map(|sig| runtime_dir.join("hypr").join(sig));
        Self {
            socket_path: base.as_ref().map(|d| d.join(".socket.sock")),
            event_socket_path: base.map(|d| d.join(".socket2.sock")),
        }
    }

    /// Construct a client targeting explicit Unix socket paths (useful for tests).
    pub fn with_sockets(socket_path: PathBuf, event_socket_path: PathBuf) -> Self {
        Self {
            socket_path: Some(socket_path),
            event_socket_path: Some(event_socket_path),
        }
    }

    pub fn is_configured(&self) -> bool {
        self.socket_path.is_some()
    }

    pub fn socket_path(&self) -> Option<&Path> {
        self.socket_path.as_deref()
    }

    pub fn event_socket_path(&self) -> Option<&Path> {
        self.event_socket_path.as_deref()
    }

    /// Send a raw command over `.socket.sock` and return the complete response.
    pub fn query_raw(&self, command: &str) -> Result<String, HyprError> {
        self.query_raw_with_timeout(command, SOCKET_TIMEOUT)
    }

    /// Send a raw command over `.socket.sock` using an explicit read/write timeout.
    pub fn query_raw_with_timeout(
        &self,
        command: &str,
        timeout: Duration,
    ) -> Result<String, HyprError> {
        let path = self.socket_path.as_ref().ok_or(HyprError::MissingSignature)?;
        let mut stream = UnixStream::connect(path)?;
        stream.set_read_timeout(Some(timeout))?;
        stream.set_write_timeout(Some(timeout))?;
        stream.write_all(command.as_bytes())?;
        let mut response = Vec::new();
        stream.read_to_end(&mut response)?;
        Ok(String::from_utf8_lossy(&response).into_owned())
    }

    /// Execute multiple `j/<cmd>` queries in a single `[[BATCH]]` socket round-trip.
    pub fn batch_json(&self, commands: &[&str]) -> Result<Vec<serde_json::Value>, HyprError> {
        if commands.is_empty() {
            return Ok(Vec::new());
        }
        let mut payload = String::from("[[BATCH]]");
        for (idx, cmd) in commands.iter().enumerate() {
            if idx > 0 {
                payload.push(';');
            }
            payload.push_str("j/");
            payload.push_str(cmd);
        }
        let raw = self.query_raw(&payload)?;
        parse_batch_json(&raw, commands.len())
    }

    pub fn dispatch(&self, cmd: &str) -> Result<String, HyprError> {
        let out = self.query_raw(&format!("dispatch {cmd}"))?;
        let trimmed = out.trim();
        if trimmed == "ok" || trimmed.is_empty() {
            Ok(trimmed.to_string())
        } else {
            Err(HyprError::DispatchRejected(trimmed.to_string()))
        }
    }

    pub fn eval(&self, expr: &str) -> Result<String, HyprError> {
        let out = self.query_raw(&format!("eval {expr}"))?;
        Ok(out.trim().to_string())
    }

    pub fn monitors(&self) -> Result<Vec<HyprMonitor>, HyprError> {
        let raw = self.query_raw_with_timeout("j/monitors", TRANSIENT_TIMEOUT)?;
        Ok(serde_json::from_str(&raw)?)
    }

    pub fn workspaces(&self) -> Result<Vec<HyprWorkspace>, HyprError> {
        let raw = self.query_raw("j/workspaces")?;
        Ok(serde_json::from_str(&raw)?)
    }

    pub fn active_window(&self) -> Result<Option<HyprActiveWindow>, HyprError> {
        let raw = self.query_raw("j/activewindow")?;
        let value: serde_json::Value = serde_json::from_str(&raw)?;
        parse_active_window(value)
    }

    pub fn clients(&self) -> Result<Vec<HyprClient>, HyprError> {
        let raw = self.query_raw("j/clients")?;
        Ok(serde_json::from_str(&raw)?)
    }

    pub fn cursor_pos(&self) -> Result<CursorPos, HyprError> {
        let raw = self.query_raw_with_timeout("j/cursorpos", TRANSIENT_TIMEOUT)?;
        Ok(serde_json::from_str(&raw)?)
    }

    pub fn material_status(&self) -> Result<MaterialStatus, HyprError> {
        let raw = self.query_raw("materialstatus")?;
        Ok(serde_json::from_str(&raw)?)
    }

    /// Fetch `monitors`, `workspaces`, `activewindow`, and `clients` in one socket batch.
    pub fn snapshot(&self) -> Result<HyprSnapshot, HyprError> {
        let mut parts = self.batch_json(&["monitors", "workspaces", "activewindow", "clients"])?;
        if parts.len() != 4 {
            return Err(HyprError::InvalidBatchCount {
                expected: 4,
                actual: parts.len(),
            });
        }
        let clients: Vec<HyprClient> = serde_json::from_value(parts.pop().unwrap_or_default())?;
        let active_window = parse_active_window(parts.pop().unwrap_or_default())?;
        let workspaces: Vec<HyprWorkspace> =
            serde_json::from_value(parts.pop().unwrap_or_default())?;
        let monitors: Vec<HyprMonitor> = serde_json::from_value(parts.pop().unwrap_or_default())?;
        Ok(HyprSnapshot {
            monitors,
            workspaces,
            active_window,
            clients,
        })
    }
}

fn parse_active_window(value: serde_json::Value) -> Result<Option<HyprActiveWindow>, HyprError> {
    match &value {
        serde_json::Value::Object(map) if map.is_empty() => Ok(None),
        serde_json::Value::Null => Ok(None),
        _ => {
            let win: HyprActiveWindow = serde_json::from_value(value)?;
            if win.address.is_empty() && win.title.is_empty() && win.class.is_empty() {
                Ok(None)
            } else {
                Ok(Some(win))
            }
        }
    }
}

pub fn parse_batch_json(raw: &str, expected: usize) -> Result<Vec<serde_json::Value>, HyprError> {
    let mut parts = Vec::with_capacity(expected);
    for segment in raw.split("\n\n") {
        let trimmed = segment.trim();
        if trimmed.is_empty() {
            continue;
        }
        parts.push(serde_json::from_str(trimmed)?);
    }
    if parts.len() != expected {
        return Err(HyprError::InvalidBatchCount {
            expected,
            actual: parts.len(),
        });
    }
    Ok(parts)
}

/// Build an `hl.dsp.<name>(...)` Lua expression matching `hyprland_lua_config.py::dispatcher`.
pub fn dispatcher_call(name: &str, args: Option<&serde_json::Value>) -> Result<String, HyprError> {
    if !is_valid_dispatcher_name(name) {
        return Err(HyprError::InvalidDispatcher(name.to_string()));
    }
    let arg_str = match args {
        None => String::new(),
        Some(value) => serialize_lua(value)?,
    };
    Ok(format!("hl.dsp.{name}({arg_str})"))
}

fn is_valid_dispatcher_name(name: &str) -> bool {
    !name.is_empty()
        && name.split('.').all(|seg| {
            !seg.is_empty() && seg.bytes().all(|b| b.is_ascii_lowercase() || b == b'_')
        })
}

fn serialize_lua(value: &serde_json::Value) -> Result<String, HyprError> {
    match value {
        serde_json::Value::Bool(b) => Ok(if *b { "true" } else { "false" }.to_string()),
        serde_json::Value::Number(n) => Ok(n.to_string()),
        serde_json::Value::String(s) => Ok(serialize_lua_string(s)),
        serde_json::Value::Array(arr) => {
            let items: Result<Vec<String>, HyprError> = arr.iter().map(serialize_lua).collect();
            Ok(format!("{{ {} }}", items?.join(", ")))
        }
        serde_json::Value::Object(map) => {
            let mut pairs = Vec::with_capacity(map.len());
            for (k, v) in map {
                let key = serialize_lua_string(k);
                let val = serialize_lua(v)?;
                pairs.push(format!("[{key}] = {val}"));
            }
            Ok(format!("{{ {} }}", pairs.join(", ")))
        }
        serde_json::Value::Null => Err(HyprError::InvalidDispatcher(
            "null is not a valid Lua argument".to_string(),
        )),
    }
}

fn serialize_lua_string(s: &str) -> String {
    let mut out = String::with_capacity(s.len() + 2);
    out.push('"');
    for ch in s.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 || (c as u32) == 0x7f => {
                out.push_str(&format!("\\{:03}", c as u32));
            }
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

/// Parse one line from `.socket2.sock`. Returns `None` for events that do not affect shell state.
pub fn parse_event_line(line: &str) -> Option<HyprEvent> {
    let line = line.trim_end_matches(&['\r', '\n'][..]);
    let (kind, payload) = line.split_once(">>")?;
    match kind {
        "workspace" => Some(HyprEvent::Workspace(payload.to_string())),
        "workspacev2" => {
            let (id_str, name) = payload.split_once(',')?;
            let id = id_str.parse::<i64>().ok()?;
            Some(HyprEvent::WorkspaceV2 {
                id,
                name: name.to_string(),
            })
        }
        "focusedmon" => {
            let (mon, ws) = payload.split_once(',')?;
            Some(HyprEvent::FocusedMon {
                monitor: mon.to_string(),
                workspace: ws.to_string(),
            })
        }
        "focusedmonv2" => {
            let mut parts = payload.splitn(3, ',');
            let mon = parts.next()?;
            let id = parts.next()?.parse::<i64>().ok()?;
            let ws = parts.next()?;
            Some(HyprEvent::FocusedMonV2 {
                monitor: mon.to_string(),
                id,
                workspace: ws.to_string(),
            })
        }
        "activewindow" => {
            let (class, title) = payload.split_once(',').unwrap_or((payload, ""));
            Some(HyprEvent::ActiveWindow {
                class: class.to_string(),
                title: title.to_string(),
            })
        }
        "activewindowv2" => Some(HyprEvent::ActiveWindowV2 {
            address: payload.to_string(),
        }),
        "monitoradded" | "monitoraddedv2" => Some(HyprEvent::MonitorAdded(payload.to_string())),
        "monitorremoved" | "monitorremovedv2" => {
            Some(HyprEvent::MonitorRemoved(payload.to_string()))
        }
        "createworkspace" | "createworkspacev2" => {
            Some(HyprEvent::CreateWorkspace(payload.to_string()))
        }
        "destroyworkspace" | "destroyworkspacev2" => {
            Some(HyprEvent::DestroyWorkspace(payload.to_string()))
        }
        "moveworkspace" | "moveworkspacev2" => Some(HyprEvent::MoveWorkspace(payload.to_string())),
        "urgent" => Some(HyprEvent::Urgent {
            address: payload.trim().trim_start_matches("0x").to_string(),
        }),
        "openwindow" => Some(HyprEvent::OpenWindow(payload.to_string())),
        "closewindow" => Some(HyprEvent::CloseWindow(payload.to_string())),
        "windowtitle" | "windowtitlev2" => Some(HyprEvent::WindowTitle(payload.to_string())),
        _ => None,
    }
}

/// Cancellable `.socket2.sock` listener backed by an OS shutdown pipe.
pub struct HyprEventListener {
    stop_write: Option<OwnedFd>,
    handle: Option<JoinHandle<()>>,
}

impl HyprEventListener {
    /// Start listening on `.socket2.sock`, coalescing bursts over a 16ms window.
    /// The callback executes on the listener thread (not GTK's main loop).
    pub fn start_raw<F>(client: HyprlandClient, on_batch: F) -> Result<Self, HyprError>
    where
        F: Fn(EventBatch) + Send + 'static,
    {
        let (stop_read, stop_write) = create_nonblocking_pipe()?;
        let handle = thread::Builder::new()
            .name("glass-hypr-events".to_string())
            .spawn(move || event_loop(&client, stop_read, &on_batch))?;

        Ok(Self {
            stop_write: Some(stop_write),
            handle: Some(handle),
        })
    }

    /// Start listening on `.socket2.sock`, fetching `HyprSnapshot` off-thread and delivering
    /// updates on `glib::MainContext::default()`.
    pub fn start_snapshot_watcher<F>(client: HyprlandClient, on_update: F) -> Result<Self, HyprError>
    where
        F: Fn(HyprSnapshot, Vec<String>) + Send + Sync + 'static,
    {
        let on_update = std::sync::Arc::new(on_update);
        let query_client = client.clone();
        Self::start_raw(client, move |batch| {
            let urgent = batch.urgent_addresses;
            if !batch.refresh_needed && urgent.is_empty() {
                return;
            }
            if let Ok(snapshot) = query_client.snapshot() {
                let cb = on_update.clone();
                glib::MainContext::default().invoke(move || {
                    cb(snapshot, urgent);
                });
            }
        })
    }

    /// Signal the listener thread via the shutdown pipe and join immediately.
    pub fn stop(&mut self) {
        if let Some(fd) = self.stop_write.take() {
            let byte: [u8; 1] = [1];
            unsafe {
                let _ = libc::write(fd.as_raw_fd(), byte.as_ptr().cast(), 1);
            }
        }
        if let Some(handle) = self.handle.take() {
            let _ = handle.join();
        }
    }
}

impl Drop for HyprEventListener {
    fn drop(&mut self) {
        self.stop();
    }
}

fn create_nonblocking_pipe() -> Result<(OwnedFd, OwnedFd), std::io::Error> {
    let mut fds = [0i32; 2];
    let rc = unsafe { libc::pipe2(fds.as_mut_ptr(), libc::O_NONBLOCK | libc::O_CLOEXEC) };
    if rc != 0 {
        return Err(std::io::Error::last_os_error());
    }
    let read_fd = unsafe { OwnedFd::from_raw_fd(fds[0]) };
    let write_fd = unsafe { OwnedFd::from_raw_fd(fds[1]) };
    Ok((read_fd, write_fd))
}

fn poll_fds(fds: &mut [libc::pollfd], timeout_ms: i32) -> i32 {
    loop {
        let rc = unsafe { libc::poll(fds.as_mut_ptr(), fds.len() as libc::nfds_t, timeout_ms) };
        if rc < 0 {
            let err = std::io::Error::last_os_error();
            if err.kind() == std::io::ErrorKind::Interrupted {
                continue;
            }
            return -1;
        }
        return rc;
    }
}

fn stop_requested(stop_fd: &OwnedFd) -> bool {
    let mut pfd = [libc::pollfd {
        fd: stop_fd.as_raw_fd(),
        events: libc::POLLIN,
        revents: 0,
    }];
    if poll_fds(&mut pfd, 0) > 0 && (pfd[0].revents & (libc::POLLIN | libc::POLLHUP)) != 0 {
        return true;
    }
    false
}

fn event_loop<F>(client: &HyprlandClient, stop_fd: OwnedFd, on_batch: &F)
where
    F: Fn(EventBatch),
{
    let Some(event_path) = client.event_socket_path() else {
        return;
    };

    loop {
        if stop_requested(&stop_fd) {
            return;
        }

        let Ok(mut stream) = UnixStream::connect(event_path) else {
            let mut pfd = [libc::pollfd {
                fd: stop_fd.as_raw_fd(),
                events: libc::POLLIN,
                revents: 0,
            }];
            let _ = poll_fds(&mut pfd, RECONNECT_BACKOFF_MS);
            if stop_requested(&stop_fd) {
                return;
            }
            continue;
        };

        if stream.set_nonblocking(true).is_err() {
            return;
        }

        let mut pending = String::new();
        let mut batch = EventBatch::default();
        let mut coalesce_deadline: Option<Instant> = None;
        let mut buf = [0u8; 8192];

        loop {
            let timeout_ms = match coalesce_deadline {
                Some(deadline) => {
                    let rem = deadline.saturating_duration_since(Instant::now());
                    rem.as_millis().min(COALESCE_WINDOW_MS as u128) as i32
                }
                None => -1,
            };

            let mut pfds = [
                libc::pollfd {
                    fd: stream.as_raw_fd(),
                    events: libc::POLLIN,
                    revents: 0,
                },
                libc::pollfd {
                    fd: stop_fd.as_raw_fd(),
                    events: libc::POLLIN,
                    revents: 0,
                },
            ];

            let ready = poll_fds(&mut pfds, timeout_ms);
            if (pfds[1].revents & (libc::POLLIN | libc::POLLHUP | libc::POLLERR)) != 0 {
                return;
            }
            if ready < 0 {
                break;
            }

            let mut eof = false;
            if (pfds[0].revents & (libc::POLLIN | libc::POLLHUP | libc::POLLERR)) != 0 {
                loop {
                    match stream.read(&mut buf) {
                        Ok(0) => {
                            eof = true;
                            break;
                        }
                        Ok(n) => {
                            pending.push_str(&String::from_utf8_lossy(&buf[..n]));
                            while let Some(pos) = pending.find('\n') {
                                let line: String = pending.drain(..=pos).collect();
                                if let Some(ev) = parse_event_line(&line) {
                                    if let HyprEvent::Urgent { ref address } = ev
                                        && !address.is_empty()
                                        && !batch.urgent_addresses.contains(address)
                                    {
                                        batch.urgent_addresses.push(address.clone());
                                    }
                                    batch.refresh_needed = true;
                                    batch.events.push(ev);
                                    if coalesce_deadline.is_none() {
                                        coalesce_deadline = Some(
                                            Instant::now()
                                                + Duration::from_millis(COALESCE_WINDOW_MS as u64),
                                        );
                                    }
                                }
                            }
                        }
                        Err(err) if err.kind() == std::io::ErrorKind::WouldBlock => break,
                        Err(_) => {
                            eof = true;
                            break;
                        }
                    }
                }
            }

            let deadline_expired = coalesce_deadline.is_some_and(|d| Instant::now() >= d);
            if (batch.refresh_needed || !batch.urgent_addresses.is_empty())
                && (deadline_expired || eof)
            {
                let emit = std::mem::take(&mut batch);
                coalesce_deadline = None;
                on_batch(emit);
            }

            if eof {
                break;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::os::unix::net::UnixListener;
    use std::sync::mpsc;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn temp_socket_dir(label: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let dir = env::temp_dir().join(format!("kanso-hypr-{label}-{nanos}-{}", std::process::id()));
        fs::create_dir_all(&dir).expect("create temp dir");
        dir
    }

    #[test]
    fn parses_relevant_and_ignores_noisy_events() {
        assert_eq!(
            parse_event_line("workspacev2>>2,web\n"),
            Some(HyprEvent::WorkspaceV2 {
                id: 2,
                name: "web".to_string(),
            })
        );
        assert_eq!(
            parse_event_line("urgent>>0xdeadbeef\n"),
            Some(HyprEvent::Urgent {
                address: "deadbeef".to_string(),
            })
        );
        assert_eq!(
            parse_event_line("activewindow>>kitty,nvim ~/file\n"),
            Some(HyprEvent::ActiveWindow {
                class: "kitty".to_string(),
                title: "nvim ~/file".to_string(),
            })
        );
        assert_eq!(parse_event_line("screencast>>1,0\n"), None);
        assert_eq!(parse_event_line("activelayout>>at-translated,de\n"), None);
    }

    #[test]
    fn batch_json_and_snapshot_work_over_unix_socket() {
        let dir = temp_socket_dir("batch");
        let sock = dir.join(".socket.sock");
        let ev_sock = dir.join(".socket2.sock");
        let listener = UnixListener::bind(&sock).expect("bind socket");

        let server = thread::spawn(move || {
            let (mut conn, _) = listener.accept().expect("accept");
            let mut req = [0u8; 512];
            let n = conn.read(&mut req).expect("read req");
            let text = String::from_utf8_lossy(&req[..n]);
            assert_eq!(text, "[[BATCH]]j/monitors;j/workspaces;j/activewindow;j/clients");
            let body = concat!(
                r#"[{"id":0,"name":"eDP-1","width":1920,"height":1080,"x":0,"y":0,"scale":1.0,"transform":0,"focused":true,"disabled":false,"reserved":[0,50,0,0],"activeWorkspace":{"id":1,"name":"1"}}]"#,
                "\n\n",
                r#"[{"id":1,"name":"1","monitor":"eDP-1","windows":1}]"#,
                "\n\n",
                r#"{"address":"0x123","class":"kitty","title":"zsh","monitor":0,"workspace":{"id":1,"name":"1"},"floating":false,"size":[800,600]}"#,
                "\n\n",
                r#"[{"address":"0x123","mapped":true,"pid":42,"class":"kitty","title":"zsh","monitor":0,"workspace":{"id":1,"name":"1"},"floating":false,"size":[800,600],"urgent":false}]"#
            );
            conn.write_all(body.as_bytes()).expect("write response");
        });

        let client = HyprlandClient::with_sockets(sock, ev_sock);
        let snap = client.snapshot().expect("snapshot");
        assert_eq!(snap.monitors.len(), 1);
        assert_eq!(snap.monitors[0].name, "eDP-1");
        assert_eq!(
            snap.active_window.as_ref().map(|w| w.title.as_str()),
            Some("zsh")
        );
        assert_eq!(snap.clients.len(), 1);

        server.join().expect("server join");
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn dispatcher_serializes_lua_safely() {
        let args = serde_json::json!({"monitor": "eDP-1", "workspace": 3});
        let call = dispatcher_call("focus", Some(&args)).expect("dispatcher");
        assert!(call.starts_with("hl.dsp.focus("));
        assert!(call.contains("[\"monitor\"] = \"eDP-1\""));
        assert!(call.contains("[\"workspace\"] = 3"));
        assert!(dispatcher_call("bad;cmd", None).is_err());
    }

    #[test]
    fn event_listener_coalesces_bursts_and_stops_immediately() {
        let dir = temp_socket_dir("events");
        let sock = dir.join(".socket.sock");
        let ev_sock = dir.join(".socket2.sock");
        let listener = UnixListener::bind(&ev_sock).expect("bind socket2");

        let server = thread::spawn(move || {
            let (mut conn, _) = listener.accept().expect("accept");
            conn.write_all(b"screencast>>1,0\nworkspacev2>>2,code\nurgent>>0xabc\nfocusedmonv2>>eDP-1,2,code\n")
                .expect("write events");
            // Keep socket open until client disconnects.
            thread::sleep(Duration::from_millis(500));
        });

        let (tx, rx) = mpsc::channel();
        let client = HyprlandClient::with_sockets(sock, ev_sock);
        let mut mon = HyprEventListener::start_raw(client, move |batch| {
            let _ = tx.send(batch);
        })
        .expect("start listener");

        let batch = rx
            .recv_timeout(Duration::from_millis(400))
            .expect("receive coalesced batch");
        assert!(batch.refresh_needed);
        assert_eq!(batch.urgent_addresses, vec!["abc".to_string()]);
        assert_eq!(batch.events.len(), 3);

        let start = Instant::now();
        mon.stop();
        assert!(start.elapsed() < Duration::from_millis(200), "stop took {:?}", start.elapsed());

        let _ = server.join();
        let _ = fs::remove_dir_all(&dir);
    }
}
