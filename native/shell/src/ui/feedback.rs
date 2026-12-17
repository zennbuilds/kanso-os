//! Transient bottom-centered media-key OSD (`glass-feedback`) and hardware action coalescer.

use std::cell::RefCell;
use std::collections::{HashMap, VecDeque};
use std::fs::{self, File, OpenOptions};
use std::os::fd::AsRawFd;
use std::process::Command;
use std::rc::Rc;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Condvar, Mutex};
use std::time::Duration;

use gdk4::prelude::*;
use gtk4::prelude::*;
use gtk4_layer_shell::LayerShell;
use serde::{Deserialize, Serialize};

use crate::config::css::feedback_css;
use crate::config::preferences::APP_ID;
use crate::config::theme::Palette;
use crate::platform::hyprland::HyprlandClient;
use crate::platform::layer::{
    LayerConfig, clear_input_region, init_layer_window, resolve_pointer_gdk_monitor,
};
use crate::ui::motion::{
    MotionPolicy, Spring, SpringKind, TransitionKind, bind_revealer_transition,
    default_animations_enabled, spring_spec,
};

pub const HOLD_MS: u32 = 1150;
pub const FADE_MS: u32 = 160;
pub const LEVEL_VALUE_TOLERANCE: f64 = 0.001;
pub const LEVEL_VELOCITY_TOLERANCE: f64 = 0.008;

static NEXT_CONTROLLER_ID: AtomicU64 = AtomicU64::new(1);

thread_local! {
    static ACTIVE_CONTROLLERS: RefCell<HashMap<u64, Rc<RefCell<FeedbackInner>>>> =
        RefCell::new(HashMap::new());
}

/// Supported hardware command accepted by [`FeedbackController::request_action`].
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct FeedbackCommand {
    pub device: String,
    pub action: String,
    #[serde(default)]
    pub limit: bool,
    #[serde(default = "default_steps")]
    pub steps: u32,
}

fn default_steps() -> u32 {
    1
}

impl FeedbackCommand {
    /// Validates a command against the shell's supported media-key operations.
    pub fn validate(&self) -> Result<(), String> {
        let allowed = matches!(
            (self.device.as_str(), self.action.as_str()),
            ("output", "up" | "down" | "mute")
                | ("microphone", "mute")
                | ("brightness", "up" | "down")
        );
        if !allowed {
            return Err("Unsupported shell feedback action.".to_owned());
        }
        if self.steps < 1
            || (self.steps != 1
                && (self.device != "output" || !matches!(self.action.as_str(), "up" | "down")))
        {
            return Err("Unsupported shell feedback step count.".to_owned());
        }
        if self.limit && (self.device != "output" || !matches!(self.action.as_str(), "up" | "down"))
        {
            return Err("--limit is only valid for output up/down.".to_owned());
        }
        Ok(())
    }
}

/// Coalesces consecutive identical `output` up/down commands while preserving order across reversals or mutes.
pub fn coalesce_command(
    queue: &mut VecDeque<FeedbackCommand>,
    cmd: FeedbackCommand,
) -> Result<(), String> {
    cmd.validate()?;
    if cmd.device == "output"
        && matches!(cmd.action.as_str(), "up" | "down")
        && let Some(last) = queue.back_mut()
        && last.device == cmd.device
        && last.action == cmd.action
        && last.limit == cmd.limit
    {
        last.steps = last.steps.saturating_add(cmd.steps);
        return Ok(());
    }
    queue.push_back(cmd);
    Ok(())
}

/// JSON-serializable payload displayed on the `glass-feedback` OSD surface.
#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct FeedbackPayload {
    pub kind: String,
    #[serde(default)]
    pub available: bool,
    #[serde(default)]
    pub value: Option<i64>,
    #[serde(default)]
    pub muted: Option<bool>,
    #[serde(default)]
    pub enabled: Option<bool>,
    #[serde(default)]
    pub changed: Option<bool>,
    #[serde(default)]
    pub observed_ns: Option<u64>,
}

impl FeedbackPayload {
    /// Parses a JSON feedback event payload string.
    pub fn from_json(raw: &str) -> Result<Self, serde_json::Error> {
        serde_json::from_str(raw)
    }

    /// Serializes a feedback event payload into compact JSON.
    pub fn to_json(&self) -> Result<String, serde_json::Error> {
        serde_json::to_string(self)
    }
}

/// Evaluated presentation fields derived from a [`FeedbackPayload`].
#[derive(Clone, Debug, PartialEq)]
pub struct FeedbackDisplay {
    pub title: String,
    pub value_text: String,
    pub icon_name: String,
    pub muted: bool,
    pub level: Option<f64>,
    pub notice: String,
    pub track_visible: bool,
}

/// Converts a [`FeedbackPayload`] into exact OSD widget state (fixing airplane-mode notices).
pub fn present_payload(event: &FeedbackPayload) -> Result<FeedbackDisplay, String> {
    match event.kind.as_str() {
        "output" => {
            if !event.available {
                return Ok(FeedbackDisplay {
                    title: "Volume".to_owned(),
                    value_text: "—".to_owned(),
                    icon_name: "audio-volume-muted-symbolic".to_owned(),
                    muted: false,
                    level: None,
                    notice: "Sound unavailable".to_owned(),
                    track_visible: false,
                });
            }
            let value = event.value.unwrap_or(0).max(0);
            let muted = event.muted.unwrap_or(false);
            let icon = if muted || value == 0 {
                "audio-volume-muted-symbolic"
            } else if value > 65 {
                "audio-volume-high-symbolic"
            } else if value > 30 {
                "audio-volume-medium-symbolic"
            } else {
                "audio-volume-low-symbolic"
            };
            Ok(FeedbackDisplay {
                title: if muted { "Muted" } else { "Volume" }.to_owned(),
                value_text: format!("{value}%"),
                icon_name: icon.to_owned(),
                muted,
                level: Some((value as f64 / 100.0).clamp(0.0, 1.0)),
                notice: if event.changed == Some(false) {
                    "Could not change sound".to_owned()
                } else {
                    String::new()
                },
                track_visible: true,
            })
        }
        "microphone" => {
            if !event.available {
                return Ok(FeedbackDisplay {
                    title: "Microphone".to_owned(),
                    value_text: "—".to_owned(),
                    icon_name: "microphone-sensitivity-muted-symbolic".to_owned(),
                    muted: false,
                    level: None,
                    notice: "Microphone unavailable".to_owned(),
                    track_visible: false,
                });
            }
            let value = event.value.unwrap_or(0).max(0);
            let muted = event.muted.unwrap_or(false);
            Ok(FeedbackDisplay {
                title: if muted { "Muted" } else { "Microphone" }.to_owned(),
                value_text: format!("{value}%"),
                icon_name: if muted {
                    "microphone-sensitivity-muted-symbolic"
                } else {
                    "microphone-sensitivity-high-symbolic"
                }
                .to_owned(),
                muted,
                level: Some((value as f64 / 100.0).clamp(0.0, 1.0)),
                notice: String::new(),
                track_visible: true,
            })
        }
        "brightness" => {
            if !event.available {
                return Ok(FeedbackDisplay {
                    title: "Brightness".to_owned(),
                    value_text: "—".to_owned(),
                    icon_name: "display-brightness-symbolic".to_owned(),
                    muted: false,
                    level: None,
                    notice: "Screen brightness unavailable".to_owned(),
                    track_visible: false,
                });
            }
            let value = event.value.unwrap_or(0).clamp(0, 100);
            Ok(FeedbackDisplay {
                title: "Brightness".to_owned(),
                value_text: format!("{value}%"),
                icon_name: "display-brightness-symbolic".to_owned(),
                muted: false,
                level: Some(value as f64 / 100.0),
                notice: if event.changed == Some(false) {
                    "Could not change brightness".to_owned()
                } else {
                    String::new()
                },
                track_visible: true,
            })
        }
        "keyboard-backlight" => {
            if !event.available {
                // Desktops/USB keyboards without an LED class device: show a
                // quiet unavailable state instead of a misleading "Off".
                return Ok(FeedbackDisplay {
                    title: "Keyboard backlight".to_owned(),
                    value_text: "—".to_owned(),
                    icon_name: "keyboard-brightness-symbolic".to_owned(),
                    muted: false,
                    level: None,
                    notice: "Keyboard backlight unavailable".to_owned(),
                    track_visible: false,
                });
            }
            let value = event.value.unwrap_or(0).clamp(0, 100);
            Ok(FeedbackDisplay {
                title: "Keyboard backlight".to_owned(),
                value_text: if value == 0 { "Off".to_owned() } else { format!("{value}%") },
                icon_name: "keyboard-brightness-symbolic".to_owned(),
                muted: false,
                level: Some(value as f64 / 100.0),
                notice: String::new(),
                track_visible: true,
            })
        }
        "airplane" => {
            if !event.available {
                return Ok(FeedbackDisplay {
                    title: "Airplane mode".to_owned(),
                    value_text: "—".to_owned(),
                    icon_name: "kanso-airplane-symbolic".to_owned(),
                    muted: false,
                    level: None,
                    notice: "Airplane mode unavailable".to_owned(),
                    track_visible: false,
                });
            }
            let enabled = event.enabled.unwrap_or(false);
            let notice = if event.changed == Some(false) {
                "Some radios did not change"
            } else if enabled {
                "Wireless radios disabled"
            } else {
                "Wireless radios available"
            };
            Ok(FeedbackDisplay {
                title: "Airplane mode".to_owned(),
                value_text: if enabled { "On" } else { "Off" }.to_owned(),
                icon_name: "kanso-airplane-symbolic".to_owned(),
                muted: false,
                level: Some(if enabled { 1.0 } else { 0.0 }),
                notice: notice.to_owned(),
                track_visible: true,
            })
        }
        _ => Err("Unknown shell feedback event.".to_owned()),
    }
}

/// Parses `wpctl get-volume` output, retaining amplification above 100% up to 400%.
pub fn parse_volume(output: &str) -> Result<(i64, bool), String> {
    let lower = output.to_ascii_lowercase();
    let idx = lower
        .find("volume:")
        .ok_or_else(|| "Audio state is unavailable.".to_owned())?;
    let rest = output[idx + "volume:".len()..].trim_start();
    let num_len = rest
        .bytes()
        .take_while(|b| b.is_ascii_digit() || *b == b'.')
        .count();
    if num_len == 0 {
        return Err("Audio state is unavailable.".to_owned());
    }
    let vol: f64 = rest[..num_len]
        .parse()
        .map_err(|_| "Audio state is unavailable.".to_owned())?;
    if !(0.0..=4.0).contains(&vol) || !vol.is_finite() {
        return Err("Audio state is outside the supported range.".to_owned());
    }
    let muted = rest[num_len..].to_ascii_uppercase().contains("[MUTED]");
    Ok(((vol * 100.0).round() as i64, muted))
}

/// Parses `brightnessctl -c backlight -m` CSV output into a percentage (`0..=100`).
pub fn parse_brightness(output: &str) -> Result<i64, String> {
    let line = output
        .lines()
        .find(|row| !row.is_empty())
        .ok_or_else(|| "Screen brightness is unavailable.".to_owned())?;
    let field = line
        .split(',')
        .nth(3)
        .ok_or_else(|| "Screen brightness is unavailable.".to_owned())?;
    let raw_pct = field
        .strip_suffix('%')
        .ok_or_else(|| "Screen brightness is unavailable.".to_owned())?;
    let value: i64 = raw_pct
        .parse()
        .map_err(|_| "Screen brightness is unavailable.".to_owned())?;
    if !(0..=100).contains(&value) {
        return Err("Screen brightness is outside the supported range.".to_owned());
    }
    Ok(value)
}

/// Builds the level progress-bar spring using the `selection` stiffness/damping and fraction tolerances.
pub fn make_level_spring(value: f64) -> Spring {
    let mut spec = spring_spec(SpringKind::Selection);
    spec.value_tolerance = LEVEL_VALUE_TOLERANCE;
    spec.velocity_tolerance = LEVEL_VELOCITY_TOLERANCE;
    Spring::new(value.clamp(0.0, 1.0), spec).unwrap_or_else(|_| {
        Spring::from_profile(value.clamp(0.0, 1.0), SpringKind::Selection)
    })
}

fn monotonic_ns() -> u64 {
    let mut ts = libc::timespec {
        tv_sec: 0,
        tv_nsec: 0,
    };
    // SAFETY: valid initialized pointer to stack `timespec`.
    if unsafe { libc::clock_gettime(libc::CLOCK_MONOTONIC, &mut ts) } == 0 {
        (ts.tv_sec as u64)
            .saturating_mul(1_000_000_000)
            .saturating_add(ts.tv_nsec as u64)
    } else {
        0
    }
}

struct FlockGuard {
    _file: File,
}

impl FlockGuard {
    fn lock_runtime_file() -> Option<Self> {
        let dir = glib::user_runtime_dir();
        fs::create_dir_all(&dir).ok()?;
        let path = dir.join("kanso-shell-feedback.lock");
        let file = OpenOptions::new()
            .create(true)
            .write(true)
            .truncate(false)
            .open(path)
            .ok()?;
        // SAFETY: `file.as_raw_fd()` is an open valid file descriptor owned by `file`.
        let rc = unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX) };
        if rc != 0 {
            return None;
        }
        Some(Self { _file: file })
    }
}

/// Runs a hardware step command using the supplied command runner (facilitates deterministic testing).
pub fn run_action_with<F>(cmd: &FeedbackCommand, mut runner: F) -> Result<FeedbackPayload, String>
where
    F: FnMut(&[&str]) -> Result<(i32, String), String>,
{
    cmd.validate()?;
    match cmd.device.as_str() {
        "output" | "microphone" => {
            let target = if cmd.device == "output" {
                "@DEFAULT_AUDIO_SINK@"
            } else {
                "@DEFAULT_AUDIO_SOURCE@"
            };
            let change_str;
            let mut argv: Vec<&str> = Vec::new();
            if cmd.device == "output" && matches!(cmd.action.as_str(), "up" | "down") {
                let sign = if cmd.action == "up" { "+" } else { "-" };
                change_str = format!("{}%{sign}", 5u32.saturating_mul(cmd.steps));
                argv.extend(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", &change_str]);
                if cmd.limit {
                    argv.extend(["--limit", "1.0"]);
                }
            } else {
                argv.extend(["wpctl", "set-mute", target, "toggle"]);
            }
            let changed = matches!(runner(&argv), Ok((0, _)));
            match runner(&["wpctl", "get-volume", target])
                .and_then(|(code, out)| {
                    if code == 0 {
                        parse_volume(&out)
                    } else {
                        Err("wpctl get-volume failed".to_owned())
                    }
                }) {
                Ok((value, muted)) => Ok(FeedbackPayload {
                    kind: cmd.device.clone(),
                    available: true,
                    value: Some(value),
                    muted: Some(muted),
                    changed: Some(changed),
                    ..Default::default()
                }),
                Err(_) => Ok(FeedbackPayload {
                    kind: cmd.device.clone(),
                    available: false,
                    ..Default::default()
                }),
            }
        }
        "brightness" => {
            let arg = if cmd.action == "up" { "10%+" } else { "10%-" };
            let changed = matches!(runner(&["brightnessctl", "s", arg]), Ok((0, _)));
            match runner(&["brightnessctl", "-c", "backlight", "-m"]).and_then(|(code, out)| {
                if code == 0 {
                    parse_brightness(&out)
                } else {
                    Err("brightnessctl failed".to_owned())
                }
            }) {
                Ok(value) => Ok(FeedbackPayload {
                    kind: "brightness".to_owned(),
                    available: true,
                    value: Some(value),
                    changed: Some(changed),
                    ..Default::default()
                }),
                Err(_) => Ok(FeedbackPayload {
                    kind: "brightness".to_owned(),
                    available: false,
                    ..Default::default()
                }),
            }
        }
        _ => Err("Unsupported shell feedback action.".to_owned()),
    }
}

/// Executes a hardware step under `$XDG_RUNTIME_DIR/kanso-shell-feedback.lock` and stamps `observed_ns`.
pub fn serialized_action(cmd: &FeedbackCommand) -> Result<FeedbackPayload, String> {
    let _guard = FlockGuard::lock_runtime_file();
    let mut event = run_action_with(cmd, |argv| {
        let out = Command::new(argv[0])
            .args(&argv[1..])
            .output()
            .map_err(|e| e.to_string())?;
        let code = out.status.code().unwrap_or(1);
        let text = String::from_utf8_lossy(&out.stdout).into_owned();
        Ok((code, text))
    })?;
    event.observed_ns = Some(monotonic_ns());
    Ok(event)
}

/// Sends a [`FeedbackPayload`] to an existing `GlassShell` instance over `gapplication action`.
pub fn dispatch_to_running_shell(payload: &FeedbackPayload) -> bool {
    let Ok(json) = payload.to_json() else {
        return false;
    };
    let Ok(variant_arg) = serde_json::to_string(&json) else {
        return false;
    };
    Command::new("gapplication")
        .args(["action", APP_ID, "feedback", &variant_arg])
        .status()
        .map(|s| s.success())
        .unwrap_or(false)
}

/// Sequence of preview payloads matching `shell_feedback.DEMO_EVENTS`.
pub fn demo_events() -> Vec<(u64, FeedbackPayload)> {
    vec![
        (
            0,
            FeedbackPayload {
                kind: "output".into(),
                available: true,
                value: Some(20),
                muted: Some(false),
                ..Default::default()
            },
        ),
        (
            450,
            FeedbackPayload {
                kind: "output".into(),
                available: true,
                value: Some(65),
                muted: Some(false),
                ..Default::default()
            },
        ),
        (
            900,
            FeedbackPayload {
                kind: "output".into(),
                available: true,
                value: Some(65),
                muted: Some(true),
                ..Default::default()
            },
        ),
        (
            1350,
            FeedbackPayload {
                kind: "microphone".into(),
                available: true,
                value: Some(52),
                muted: Some(true),
                ..Default::default()
            },
        ),
        (
            1800,
            FeedbackPayload {
                kind: "brightness".into(),
                available: true,
                value: Some(62),
                ..Default::default()
            },
        ),
        (
            2250,
            FeedbackPayload {
                kind: "airplane".into(),
                available: true,
                enabled: Some(true),
                ..Default::default()
            },
        ),
        (
            2700,
            FeedbackPayload {
                kind: "airplane".into(),
                available: false,
                ..Default::default()
            },
        ),
        (
            3150,
            FeedbackPayload {
                kind: "airplane".into(),
                available: true,
                enabled: Some(false),
                ..Default::default()
            },
        ),
        (
            3600,
            FeedbackPayload {
                kind: "brightness".into(),
                available: true,
                value: Some(20),
                ..Default::default()
            },
        ),
        (
            4050,
            FeedbackPayload {
                kind: "output".into(),
                available: true,
                value: Some(20),
                muted: Some(false),
                ..Default::default()
            },
        ),
    ]
}

struct WorkerState {
    commands: VecDeque<FeedbackCommand>,
    closed: bool,
}

struct FeedbackWidgets {
    window: gtk4::Window,
    revealer: gtk4::Revealer,
    card: gtk4::Box,
    icon: gtk4::Image,
    title: gtk4::Label,
    value: gtk4::Label,
    track: gtk4::ProgressBar,
    state: gtk4::Label,
    transition_binding: MotionPolicy,
    motion_binding: MotionPolicy,
}

struct FeedbackInner {
    id: u64,
    app: Option<gtk4::Application>,
    palette: Palette,
    css: Option<gtk4::CssProvider>,
    widgets: Option<FeedbackWidgets>,
    dismiss_source: Option<glib::SourceId>,
    hide_source: Option<glib::SourceId>,
    input_idle_source: Option<glib::SourceId>,
    reduced: bool,
    level_spring: Spring,
    level_target: f64,
    level_tick: Option<gtk4::TickCallbackId>,
    level_last_frame: Option<i64>,
    observed_ns: u64,
    closed: bool,
    worker_state: Arc<(Mutex<WorkerState>, Condvar)>,
    worker_started: bool,
}

/// Non-interactive layer-shell feedback OSD controller owned by the shell.
pub struct FeedbackController {
    inner: Rc<RefCell<FeedbackInner>>,
}

impl FeedbackController {
    /// Creates a new feedback OSD controller bound to an optional `gtk4::Application` and initial [`Palette`].
    pub fn new(app: Option<gtk4::Application>, palette: Palette) -> Self {
        let id = NEXT_CONTROLLER_ID.fetch_add(1, Ordering::Relaxed);
        let worker_state = Arc::new((
            Mutex::new(WorkerState {
                commands: VecDeque::new(),
                closed: false,
            }),
            Condvar::new(),
        ));
        let inner = Rc::new(RefCell::new(FeedbackInner {
            id,
            app,
            palette,
            css: None,
            widgets: None,
            dismiss_source: None,
            hide_source: None,
            input_idle_source: None,
            reduced: !default_animations_enabled(),
            level_spring: make_level_spring(0.0),
            level_target: 0.0,
            level_tick: None,
            level_last_frame: None,
            observed_ns: 0,
            closed: false,
            worker_state,
            worker_started: false,
        }));
        ACTIVE_CONTROLLERS.with(|map| {
            map.borrow_mut().insert(id, Rc::clone(&inner));
        });
        Self { inner }
    }

    /// Updates the active palette and reloads the feedback CSS provider if initialized.
    pub fn set_palette(&self, palette: Palette) {
        let mut st = self.inner.borrow_mut();
        if st.palette == palette {
            return;
        }
        st.palette = palette;
        if let Some(css) = &st.css {
            css.load_from_string(&feedback_css(&st.palette));
        }
    }

    /// Enqueues a hotkey command on the coalesced 1-worker hardware thread without blocking GTK.
    pub fn request_action(&self, cmd: FeedbackCommand) -> Result<(), String> {
        cmd.validate()?;
        let (worker_state, should_spawn, controller_id) = {
            let mut st = self.inner.borrow_mut();
            if st.closed {
                return Ok(());
            }
            {
                let (lock, cvar) = &*st.worker_state;
                let mut guard = lock.lock().unwrap_or_else(|e| e.into_inner());
                coalesce_command(&mut guard.commands, cmd)?;
                cvar.notify_one();
            }
            let spawn = !st.worker_started;
            st.worker_started = true;
            (Arc::clone(&st.worker_state), spawn, st.id)
        };

        if should_spawn {
            std::thread::Builder::new()
                .name("media-keys".to_owned())
                .spawn(move || drain_worker(controller_id, worker_state))
                .map_err(|e| format!("Failed to spawn feedback worker: {e}"))?;
        }
        Ok(())
    }

    /// Displays an already-resolved [`FeedbackPayload`] on the `glass-feedback` surface.
    pub fn show(&self, payload: &FeedbackPayload) {
        show_inner(&self.inner, payload);
    }

    /// Tears down timers, worker thread, tick callbacks, CSS provider, and layer-shell window cleanly.
    pub fn close(&self) {
        close_inner(&self.inner);
    }
}

impl Drop for FeedbackController {
    fn drop(&mut self) {
        self.close();
    }
}

fn drain_worker(controller_id: u64, state: Arc<(Mutex<WorkerState>, Condvar)>) {
    let (lock, cvar) = &*state;
    loop {
        let cmd = {
            let mut guard = lock.lock().unwrap_or_else(|e| e.into_inner());
            while guard.commands.is_empty() && !guard.closed {
                guard = cvar.wait(guard).unwrap_or_else(|e| e.into_inner());
            }
            if guard.closed {
                return;
            }
            match guard.commands.pop_front() {
                Some(c) => c,
                None => continue,
            }
        };

        match serialized_action(&cmd) {
            Ok(payload) => {
                glib::MainContext::default().invoke(move || {
                    let target = ACTIVE_CONTROLLERS
                        .with(|map| map.borrow().get(&controller_id).cloned());
                    if let Some(rc) = target {
                        show_inner(&rc, &payload);
                    }
                });
            }
            Err(err) => {
                eprintln!("Shell feedback action failed: {err}");
            }
        }
    }
}

fn ensure_css(st: &mut FeedbackInner) {
    if st.css.is_none()
        && let Some(display) = gdk4::Display::default()
    {
        let provider = gtk4::CssProvider::new();
        provider.load_from_string(&feedback_css(&st.palette));
        gtk4::style_context_add_provider_for_display(
            &display,
            &provider,
            gtk4::STYLE_PROVIDER_PRIORITY_APPLICATION + 2,
        );
        st.css = Some(provider);
    } else if let Some(css) = &st.css {
        css.load_from_string(&feedback_css(&st.palette));
    }
}

fn resolve_feedback_monitor(display: Option<&gdk4::Display>) -> Option<gdk4::Monitor> {
    let display = display?;
    let hypr = HyprlandClient::from_env(&glib::user_runtime_dir());
    resolve_pointer_gdk_monitor(display, Some(&hypr))
}

fn cancel_timers(st: &mut FeedbackInner) {
    if let Some(src) = st.dismiss_source.take() {
        src.remove();
    }
    if let Some(src) = st.hide_source.take() {
        src.remove();
    }
}

fn stop_level_tick(st: &mut FeedbackInner) {
    if let Some(tick) = st.level_tick.take() {
        tick.remove();
    }
    st.level_last_frame = None;
}

fn apply_motion_policy_state(inner: &Rc<RefCell<FeedbackInner>>, enabled: bool) {
    let Ok(mut st) = inner.try_borrow_mut() else {
        let weak = Rc::downgrade(inner);
        glib::idle_add_local_once(move || {
            if let Some(rc) = weak.upgrade() {
                apply_motion_policy_state(&rc, enabled);
            }
        });
        return;
    };
    if st.closed {
        return;
    }
    st.reduced = !enabled;
    let should_start_tick = if st.reduced {
        stop_level_tick(&mut st);
        let target = st.level_target;
        st.level_spring.snap(target);
        if let Some(w) = &st.widgets {
            w.track.set_fraction(target);
        }
        false
    } else {
        st.level_spring.is_moving()
    };
    drop(st);
    if should_start_tick {
        start_level_tick(inner);
    }
}

fn ensure_window(inner: &Rc<RefCell<FeedbackInner>>) {
    let needs_create = inner.borrow().widgets.is_none();
    if !needs_create {
        let mut st = inner.borrow_mut();
        ensure_css(&mut st);
        if let Some(widgets) = &st.widgets {
            let monitor = resolve_feedback_monitor(gdk4::Display::default().as_ref());
            if widgets.window.monitor() != monitor {
                widgets.window.set_monitor(monitor.as_ref());
            }
        }
        return;
    }

    let window = {
        let mut st = inner.borrow_mut();
        ensure_css(&mut st);
        st.reduced = !default_animations_enabled();
        let win = match &st.app {
            Some(app) => gtk4::ApplicationWindow::builder().application(app).build().upcast::<gtk4::Window>(),
            None => gtk4::Window::new(),
        };
        let monitor = resolve_feedback_monitor(gdk4::Display::default().as_ref());
        init_layer_window(&win, monitor.as_ref(), &LayerConfig::feedback());
        win.add_css_class("feedback-window");
        win.set_title(Some("System feedback"));
        win.set_resizable(false);
        win.set_focusable(false);
        win
    };

    window.connect_map(|win| {
        clear_input_region(win);
    });

    let revealer = gtk4::Revealer::builder()
        .transition_type(gtk4::RevealerTransitionType::Crossfade)
        .transition_duration(if inner.borrow().reduced { 0 } else { FADE_MS })
        .build();

    let card = gtk4::Box::builder()
        .orientation(gtk4::Orientation::Horizontal)
        .spacing(13)
        .build();
    card.add_css_class("feedback-card");

    let icon = gtk4::Image::from_icon_name("audio-volume-high-symbolic");
    icon.set_pixel_size(23);
    icon.add_css_class("feedback-icon");
    card.append(&icon);

    let content = gtk4::Box::builder()
        .orientation(gtk4::Orientation::Vertical)
        .spacing(7)
        .build();
    content.set_size_request(204, -1);

    let title = gtk4::Label::builder().xalign(0.0).build();
    title.add_css_class("feedback-title");
    let value = gtk4::Label::builder().xalign(0.0).build();
    value.add_css_class("feedback-value");
    let track = gtk4::ProgressBar::builder().show_text(false).hexpand(true).build();
    track.add_css_class("feedback-track");
    let state = gtk4::Label::builder().xalign(0.0).build();
    state.add_css_class("feedback-state");

    content.append(&title);
    content.append(&value);
    content.append(&track);
    content.append(&state);
    card.append(&content);
    revealer.set_child(Some(&card));
    window.set_child(Some(&revealer));

    let transition_binding = bind_revealer_transition(&revealer, TransitionKind::ContentChange);

    let weak_inner = Rc::downgrade(inner);
    let motion_binding = {
        // Watch animations changes for spring snapping and reduced-motion CSS class.
        let win_clone = window.clone();
        MotionPolicy::watch(&window, move |enabled| {
            if enabled {
                win_clone.remove_css_class("reduced-motion");
            } else {
                win_clone.add_css_class("reduced-motion");
            }
            if let Some(rc) = weak_inner.upgrade() {
                apply_motion_policy_state(&rc, enabled);
            }
        })
    };

    clear_input_region(&window);
    let weak_win = window.downgrade();
    let weak_inner_idle = Rc::downgrade(inner);
    let idle_id = glib::idle_add_local_once(move || {
        if let Some(rc) = weak_inner_idle.upgrade()
            && let Ok(mut st) = rc.try_borrow_mut()
        {
            st.input_idle_source = None;
        }
        if let Some(win) = weak_win.upgrade() {
            clear_input_region(&win);
        }
    });

    let mut st = inner.borrow_mut();
    st.input_idle_source = Some(idle_id);
    st.widgets = Some(FeedbackWidgets {
        window,
        revealer,
        card,
        icon,
        title,
        value,
        track,
        state,
        transition_binding,
        motion_binding,
    });
}

fn start_level_tick(inner: &Rc<RefCell<FeedbackInner>>) {
    let track = {
        let st = inner.borrow();
        if st.level_tick.is_some() {
            return;
        }
        let Some(w) = &st.widgets else {
            return;
        };
        w.track.clone()
    };

    let weak = Rc::downgrade(inner);
    let tick_id = track.add_tick_callback(move |bar, clock| {
        let Some(rc) = weak.upgrade() else {
            return glib::ControlFlow::Break;
        };
        let mut st = rc.borrow_mut();
        if st.closed {
            st.level_tick = None;
            st.level_last_frame = None;
            return glib::ControlFlow::Break;
        }
        let now = clock.frame_time();
        let secs = st
            .level_last_frame
            .map(|prev| (now - prev) as f64 / 1_000_000.0)
            .unwrap_or(0.0);
        st.level_last_frame = Some(now);
        let moving = st.level_spring.step(secs);
        let fraction = st.level_spring.value.clamp(0.0, 1.0);
        bar.set_fraction(fraction);
        if !moving {
            st.level_tick = None;
            st.level_last_frame = None;
            bar.set_fraction(st.level_target);
            return glib::ControlFlow::Break;
        }
        glib::ControlFlow::Continue
    });

    let mut st = inner.borrow_mut();
    st.level_last_frame = None;
    st.level_tick = Some(tick_id);
    track.queue_draw();
}

fn set_level(inner: &Rc<RefCell<FeedbackInner>>, level: f64) {
    let clamped = level.clamp(0.0, 1.0);
    let animate = {
        let mut st = inner.borrow_mut();
        st.level_target = clamped;
        let visible = st
            .widgets
            .as_ref()
            .is_some_and(|w| w.window.is_visible());
        if st.reduced || !visible {
            st.level_spring.snap(clamped);
            if let Some(w) = &st.widgets {
                w.track.set_fraction(clamped);
            }
            false
        } else {
            st.level_spring.retarget(clamped);
            true
        }
    };
    if animate {
        start_level_tick(inner);
    }
}

fn show_inner(inner: &Rc<RefCell<FeedbackInner>>, payload: &FeedbackPayload) {
    {
        let mut st = inner.borrow_mut();
        if st.closed {
            return;
        }
        if let Some(observed) = payload.observed_ns {
            if observed < st.observed_ns {
                return;
            }
            st.observed_ns = observed;
        }
    }

    let display = match present_payload(payload) {
        Ok(d) => d,
        Err(err) => {
            eprintln!("Shell feedback could not render: {err}");
            return;
        }
    };

    ensure_window(inner);

    {
        let mut st = inner.borrow_mut();
        cancel_timers(&mut st);
        let Some(w) = &st.widgets else {
            return;
        };
        if display.muted {
            w.title.add_css_class("feedback-muted");
        } else {
            w.title.remove_css_class("feedback-muted");
        }
        w.title.set_label(&display.title);
        w.value.set_label(&display.value_text);
        w.icon.set_icon_name(Some(&display.icon_name));
        w.state.set_label(&display.notice);
        w.state.set_visible(!display.notice.is_empty());
        w.track.set_visible(display.track_visible);
    }

    if let Some(lvl) = display.level {
        set_level(inner, lvl);
    }

    let weak = Rc::downgrade(inner);
    let (window, revealer, card) = {
        let st = inner.borrow();
        let Some(w) = &st.widgets else {
            return;
        };
        (w.window.clone(), w.revealer.clone(), w.card.clone())
    };
    let (_, width, _, _) = card.measure(gtk4::Orientation::Horizontal, -1);
    let (_, height, _, _) = card.measure(gtk4::Orientation::Vertical, width);
    window.set_default_size(width, height);
    window.present();
    revealer.set_reveal_child(true);

    let dismiss_src = glib::timeout_add_local_once(Duration::from_millis(HOLD_MS as u64), move || {
        let Some(rc) = weak.upgrade() else {
            return;
        };
        let hide_delay = {
            let mut s = rc.borrow_mut();
            s.dismiss_source = None;
            if let Some(widgets) = &s.widgets {
                widgets.revealer.set_reveal_child(false);
            }
            if s.reduced { 0 } else { u64::from(FADE_MS) + 25 }
        };
        let weak_hide = Rc::downgrade(&rc);
        let hide_src = glib::timeout_add_local_once(Duration::from_millis(hide_delay), move || {
            let Some(rc2) = weak_hide.upgrade() else {
                return;
            };
            let mut s2 = rc2.borrow_mut();
            s2.hide_source = None;
            stop_level_tick(&mut s2);
            let target = s2.level_target;
            s2.level_spring.snap(target);
            if let Some(widgets) = &s2.widgets {
                widgets.track.set_fraction(target);
                widgets.window.set_visible(false);
            }
        });
        rc.borrow_mut().hide_source = Some(hide_src);
    });
    let mut st = inner.borrow_mut();
    if st.closed {
        dismiss_src.remove();
        return;
    }
    st.dismiss_source = Some(dismiss_src);
}

fn close_inner(inner: &Rc<RefCell<FeedbackInner>>) {
    let mut st = inner.borrow_mut();
    if st.closed {
        return;
    }
    st.closed = true;
    let id = st.id;
    ACTIVE_CONTROLLERS.with(|map| {
        map.borrow_mut().remove(&id);
    });
    {
        let (lock, cvar) = &*st.worker_state;
        let mut guard = lock.lock().unwrap_or_else(|e| e.into_inner());
        guard.closed = true;
        guard.commands.clear();
        cvar.notify_all();
    }
    cancel_timers(&mut st);
    if let Some(src) = st.input_idle_source.take() {
        src.remove();
    }
    stop_level_tick(&mut st);
    if let Some(w) = st.widgets.take() {
        w.transition_binding.close();
        w.motion_binding.close();
        w.window.close();
    }
    if let Some(css) = st.css.take()
        && let Some(display) = gdk4::Display::default()
    {
        gtk4::style_context_remove_provider_for_display(&display, &css);
    }
}

/// Standalone feedback action/demo mode for CLI invocation (`kanso-shell --feedback ...`).
#[derive(Clone, Debug)]
pub enum StandaloneFeedbackMode {
    Action(FeedbackCommand),
    Payload(FeedbackPayload),
    Demo,
}

/// Runs a standalone feedback action or demo, preferring the running `GlassShell` daemon when available.
pub fn run_standalone_feedback(mode: StandaloneFeedbackMode, palette: Palette) -> i32 {
    match mode {
        StandaloneFeedbackMode::Action(cmd) => {
            let Ok(payload) = serialized_action(&cmd) else {
                return 1;
            };
            if dispatch_to_running_shell(&payload) {
                return 0;
            }
            present_standalone_loop(vec![(0, payload)], palette)
        }
        StandaloneFeedbackMode::Payload(payload) => {
            if dispatch_to_running_shell(&payload) {
                return 0;
            }
            present_standalone_loop(vec![(0, payload)], palette)
        }
        StandaloneFeedbackMode::Demo => {
            let events = demo_events();
            let first = &events[0].1;
            if dispatch_to_running_shell(first) {
                let mut elapsed = 0u64;
                for (at_ms, event) in events.into_iter().skip(1) {
                    if at_ms > elapsed {
                        std::thread::sleep(Duration::from_millis(at_ms - elapsed));
                        elapsed = at_ms;
                    }
                    let _ = dispatch_to_running_shell(&event);
                }
                return 0;
            }
            present_standalone_loop(events, palette)
        }
    }
}

fn present_standalone_loop(events: Vec<(u64, FeedbackPayload)>, palette: Palette) -> i32 {
    if gtk4::init().is_err() {
        return 1;
    }
    if let Some(display) = gdk4::Display::default() {
        let paths = crate::platform::paths::RepoPaths::resolve();
        crate::config::theme::register_icon_search_path(&display, &paths.assets_icons_dir);
    }
    let main_loop = glib::MainLoop::new(None, false);
    let controller = Rc::new(FeedbackController::new(None, palette));
    let max_at = events.iter().map(|(ms, _)| *ms).max().unwrap_or(0);

    for (at_ms, event) in events {
        let ctrl = Rc::clone(&controller);
        glib::timeout_add_local_once(Duration::from_millis(at_ms), move || {
            ctrl.show(&event);
        });
    }

    let exit_delay = max_at + u64::from(HOLD_MS) + u64::from(FADE_MS) + 120;
    let loop_clone = main_loop.clone();
    let ctrl_exit = Rc::clone(&controller);
    glib::timeout_add_local_once(Duration::from_millis(exit_delay), move || {
        ctrl_exit.close();
        loop_clone.quit();
    });

    main_loop.run();
    0
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_wpctl_volume_and_amplification() {
        assert_eq!(parse_volume("Volume: 0.45").expect("vol"), (45, false));
        assert_eq!(
            parse_volume("Volume: 1.25 [MUTED]").expect("amplified muted"),
            (125, true)
        );
        assert!(parse_volume("Volume: 4.50").is_err());
        assert!(parse_volume("no volume here").is_err());
    }

    #[test]
    fn parses_brightnessctl_machine_output() {
        assert_eq!(
            parse_brightness("intel_backlight,backlight,120,47%,255\n").expect("bright"),
            47
        );
        assert!(parse_brightness("intel_backlight,backlight,120,105%,255\n").is_err());
        assert!(parse_brightness("").is_err());
    }

    #[test]
    fn validates_and_coalesces_commands_in_order() {
        let up = FeedbackCommand {
            device: "output".into(),
            action: "up".into(),
            limit: true,
            steps: 1,
        };
        let down = FeedbackCommand {
            device: "output".into(),
            action: "down".into(),
            limit: true,
            steps: 1,
        };
        let mute = FeedbackCommand {
            device: "output".into(),
            action: "mute".into(),
            limit: false,
            steps: 1,
        };

        let mut q = VecDeque::new();
        coalesce_command(&mut q, up.clone()).expect("up1");
        coalesce_command(&mut q, up).expect("up2");
        coalesce_command(&mut q, down).expect("down");
        coalesce_command(&mut q, mute).expect("mute");

        assert_eq!(q.len(), 3);
        assert_eq!(q[0].action, "up");
        assert_eq!(q[0].steps, 2);
        assert_eq!(q[1].action, "down");
        assert_eq!(q[1].steps, 1);
        assert_eq!(q[2].action, "mute");

        let invalid_limit = FeedbackCommand {
            device: "output".into(),
            action: "mute".into(),
            limit: true,
            steps: 1,
        };
        assert!(invalid_limit.validate().is_err());
    }

    #[test]
    fn keyboard_backlight_feedback_uses_illumination_level_and_off_label() {
        for (value, label, level) in [(0, "Off", 0.0), (50, "50%", 0.5)] {
            let display = present_payload(&FeedbackPayload {
                kind: "keyboard-backlight".into(),
                available: true,
                value: Some(value),
                ..Default::default()
            }).expect("keyboard backlight");
            assert_eq!(display.title, "Keyboard backlight");
            assert_eq!(display.value_text, label);
            assert_eq!(display.level, Some(level));
            assert_eq!(display.icon_name, "keyboard-brightness-symbolic");
        }
        // No LED device (desktop/USB keyboard): quiet unavailable state.
        let unavailable = present_payload(&FeedbackPayload {
            kind: "keyboard-backlight".into(),
            available: false,
            ..Default::default()
        }).expect("keyboard backlight unavailable");
        assert_eq!(unavailable.value_text, "—");
        assert_eq!(unavailable.level, None);
        assert!(!unavailable.track_visible);
    }

    #[test]
    fn airplane_mode_fix_preserves_status_messages() {
        let on = FeedbackPayload {
            kind: "airplane".into(),
            available: true,
            enabled: Some(true),
            changed: Some(true),
            ..Default::default()
        };
        let on_disp = present_payload(&on).expect("airplane on");
        assert_eq!(on_disp.value_text, "On");
        assert_eq!(on_disp.icon_name, "kanso-airplane-symbolic");
        assert_eq!(on_disp.notice, "Wireless radios disabled");
        assert_eq!(on_disp.level, Some(1.0));

        let off = FeedbackPayload {
            kind: "airplane".into(),
            available: true,
            enabled: Some(false),
            changed: None,
            ..Default::default()
        };
        let off_disp = present_payload(&off).expect("airplane off");
        assert_eq!(off_disp.value_text, "Off");
        assert_eq!(off_disp.notice, "Wireless radios available");
        assert_eq!(off_disp.level, Some(0.0));

        let partial = FeedbackPayload {
            kind: "airplane".into(),
            available: true,
            enabled: Some(true),
            changed: Some(false),
            ..Default::default()
        };
        assert_eq!(
            present_payload(&partial).expect("partial").notice,
            "Some radios did not change"
        );
    }

    #[test]
    fn run_action_with_formats_multi_step_wpctl_command() {
        let cmd = FeedbackCommand {
            device: "output".into(),
            action: "up".into(),
            limit: true,
            steps: 3,
        };
        let mut seen = Vec::new();
        let payload = run_action_with(&cmd, |argv| {
            seen.push(argv.iter().map(|s| (*s).to_owned()).collect::<Vec<_>>());
            if argv[1] == "get-volume" {
                Ok((0, "Volume: 0.75\n".to_owned()))
            } else {
                Ok((0, String::new()))
            }
        })
        .expect("run action");
        assert_eq!(
            seen[0],
            vec!["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "15%+", "--limit", "1.0"]
        );
        assert!(payload.available);
        assert_eq!(payload.value, Some(75));
        assert_eq!(payload.muted, Some(false));
        assert_eq!(payload.changed, Some(true));
    }
}
