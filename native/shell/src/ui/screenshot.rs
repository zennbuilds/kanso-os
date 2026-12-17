//! Native Kanso OS screenshot utility: frozen-frame selection overlay,
//! delayed-capture countdown HUD, floating post-capture preview card, and
//! the standalone/daemon entry points. The annotator lives in
//! [`super::screenshot_editor`]; capture lives in
//! [`crate::platform::screencopy`]; pure logic in
//! [`crate::state::screenshot`].

use std::cell::RefCell;
use std::io::Write as _;
use std::path::PathBuf;
use std::rc::Rc;
use std::time::{Duration, Instant};

use gdk4::prelude::*;
use glib::SourceId;
use gtk4::CssProvider;
use gtk4::prelude::*;

use crate::config::preferences::{APP_ID, ShellPreferences};
use crate::config::theme::Palette;
use crate::platform::hyprland::{HyprClient, HyprlandClient};
use crate::platform::layer::{self, LayerConfig};
use crate::platform::material::{MaterialClient, MaterialParams};
use crate::platform::paths::RepoPaths;
use crate::platform::screencopy::{RawFrame, capture_output_grim, capture_output_native};
use crate::state::screenshot::{
    CaptureAction, CaptureMode, Countdown, PixelRect, Rect, ResizeHandle, ScreenshotRequest,
    WindowRect, apply_resize_handle, hit_resize_handle, logical_to_pixel, next_delay,
    save_bytes_atomic, screenshots_dir, window_at,
};
use crate::ui::motion::{MotionPolicy, Spring, SpringKind, default_animations_enabled};
use crate::ui::screenshot_icons::{ShotIcon, icon_button};

pub const WINDOW_NAMESPACE: &str = "kanso-screenshot";

const SHUTTER_MS: u64 = 110;
const CARD_DISMISS_MS: u64 = 5000;
const COUNTDOWN_SETTLE_MS: u64 = 90;
const CANCEL_POLL_MS: u64 = 250;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Phase {
    Idle,
    Overlay,
    Countdown,
    Editor,
    Card,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum OverlayMode {
    Region,
    Window,
    Monitor,
}

pub struct OutputFrame {
    pub connector: String,
    pub pixbuf: gdk_pixbuf::Pixbuf,
    pub width: i32,
    pub height: i32,
    /// Logical (widget) size of the output this frame covers.
    pub logical_w: i32,
    pub logical_h: i32,
    pub scale: f64,
    pub gdk_monitor: gdk4::Monitor,
}

pub struct OverlayState {
    pub frames: Vec<OutputFrame>,
    pub windows_per_output: Vec<Vec<WindowRect>>,
    pub active: usize,
    pub request: ScreenshotRequest,
    pub mode: OverlayMode,
    pub delay_secs: u32,
    pub drag_begin: Option<(f64, f64)>,
    pub drag_current: Option<(f64, f64)>,
    pub resize_handle: Option<ResizeHandle>,
    pub resize_initial: Option<Rect>,
    pub space_held: bool,
    pub pointer: (f64, f64),
    pub has_pointer: bool,
    pub selection: Option<PixelRect>,
    pub selection_output: usize,
    pub pending_annotate: bool,
    pub closing: bool,
    pub animations: bool,
    pub hover_area: Option<gtk4::DrawingArea>,
    pub areas: Vec<gtk4::DrawingArea>,
    pub confirm_bars: Vec<gtk4::Box>,
    pub delay_label: Option<gtk4::Label>,
    pub delay_button: Option<gtk4::Button>,
    pub annotate_button: Option<gtk4::Button>,
    pub windows: Vec<gtk4::Window>,
    pub springs: [Spring; 4],
    pub spring_tick: Option<gtk4::TickCallbackId>,
    pub spring_last_frame: Option<i64>,
    pub motion_policies: Vec<MotionPolicy>,
    pub shutter: bool,
    pub poll_source: Option<SourceId>,
}

pub struct CountdownState {
    pub countdown: Countdown,
    pub request: ScreenshotRequest,
    /// Pre-selected crop (physical px, output index) for instant capture at
    /// zero, if the user had already chosen one in the overlay.
    pub preselected: Option<(usize, PixelRect)>,
    pub window: Option<gtk4::Window>,
    pub label: Option<gtk4::Label>,
    pub timer: Option<SourceId>,
    pub last_tick: Instant,
    pub standalone: bool,
}

pub struct CardState {
    pub pixbuf: gdk_pixbuf::Pixbuf,
    pub png: Vec<u8>,
    pub status: String,
    pub saved_path: Option<PathBuf>,
    pub window: Option<gtk4::Window>,
    pub status_label: Option<gtk4::Label>,
    pub open_folder_button: Option<gtk4::Button>,
    pub timer: Option<SourceId>,
    pub remaining_ms: u64,
    pub hovered: bool,
    pub last_tick: Instant,
    pub policies: Vec<MotionPolicy>,
    pub slide_source: Option<SourceId>,
}

pub struct ControllerInner {
    pub paths: RepoPaths,
    pub palette: Palette,
    pub style: String,
    pub translucent: bool,
    pub hypr: Option<HyprlandClient>,
    pub material: Option<Rc<MaterialClient>>,
    pub app: Option<gtk4::Application>,
    pub main_loop: Option<glib::MainLoop>,
    pub standalone: bool,
    pub exit_code: i32,
    pub phase: Phase,
    pub overlay: Option<OverlayState>,
    pub countdown: Option<CountdownState>,
    pub card: Option<CardState>,
    pub open_editors: usize,
    pub css: Option<CssProvider>,
    pub lock_file: Option<std::fs::File>,
}

pub type SharedInner = Rc<RefCell<ControllerInner>>;

/// Owns screenshot sessions for both the resident shell daemon and the
/// standalone CLI fallback. One controller = at most one active session
/// (singleton guard against double-pressing Print).
#[derive(Clone)]
pub struct ScreenshotController {
    pub inner: SharedInner,
}

impl ScreenshotController {
    pub fn new(
        paths: RepoPaths,
        palette: Palette,
        style: String,
        translucent: bool,
        hypr: Option<HyprlandClient>,
        material: Option<Rc<MaterialClient>>,
        app: Option<gtk4::Application>,
    ) -> Self {
        Self {
            inner: Rc::new(RefCell::new(ControllerInner {
                paths,
                palette,
                style,
                translucent,
                hypr,
                material,
                app,
                main_loop: None,
                standalone: false,
                exit_code: 0,
                phase: Phase::Idle,
                overlay: None,
                countdown: None,
                card: None,
                open_editors: 0,
                css: None,
                lock_file: None,
            })),
        }
    }

    pub fn set_palette(&self, palette: Palette) {
        let mut inner = self.inner.borrow_mut();
        inner.palette = palette;
        // Screenshot CSS is baked from the palette: drop the provider so the
        // next session rebuilds it for the new theme instead of going stale.
        if let Some(css) = inner.css.take()
            && let Some(display) = gdk4::Display::default()
        {
            gtk4::style_context_remove_provider_for_display(&display, &css);
        }
    }

    pub fn set_standalone_loop(&self, main_loop: glib::MainLoop) {
        let mut inner = self.inner.borrow_mut();
        inner.standalone = true;
        inner.main_loop = Some(main_loop);
    }

    pub fn phase(&self) -> Phase {
        self.inner.borrow().phase
    }

    /// Entry point for daemon actions and the standalone CLI.
    pub fn start(&self, request: ScreenshotRequest) {
        start_session(&self.inner, request);
    }

    pub fn cancel_active(&self) {
        cancel_session(&self.inner);
    }
}

// ---------------------------------------------------------------------------
// Shared helpers
// ---------------------------------------------------------------------------


/// Remove a glib source without panicking when it already fired and was
/// auto-removed (the slide/countdown/poll timers all self-terminate, which
/// leaves stale ids; `SourceId::remove` unwraps and aborts the shell).
fn remove_source(id: SourceId) {
    unsafe {
        glib::ffi::g_source_remove(id.as_raw());
    }
}

pub fn debug_enabled() -> bool {
    std::env::var_os("KANSO_SCREENSHOT_DEBUG").is_some()
}

pub fn debug_log(message: &str) {
    if debug_enabled() {
        eprintln!("[kanso-screenshot] {message}");
    }
}

pub fn hex_rgb(hex: &str) -> (f64, f64, f64) {
    let h = hex.trim_start_matches('#');
    if h.len() != 6 {
        return (0.5, 0.5, 0.5);
    }
    let parse = |s: &str| f64::from(u8::from_str_radix(s, 16).unwrap_or(128)) / 255.0;
    (parse(&h[0..2]), parse(&h[2..4]), parse(&h[4..6]))
}

pub fn pixbuf_to_rgba(pixbuf: &gdk_pixbuf::Pixbuf) -> (Vec<u8>, i32, i32) {
    let (width, height) = (pixbuf.width(), pixbuf.height());
    let rowstride = pixbuf.rowstride();
    let has_alpha = pixbuf.has_alpha();
    let bytes = pixbuf.read_pixel_bytes();
    let raw = bytes.as_ref();
    let channels = if has_alpha { 4 } else { 3 };
    let mut out = Vec::with_capacity((width * height * 4).max(0) as usize);
    for y in 0..height.max(0) {
        let row_start = (y * rowstride) as usize;
        for x in 0..width.max(0) {
            let index = row_start + (x * channels) as usize;
            if has_alpha {
                out.extend_from_slice(&raw[index..index + 4]);
            } else {
                out.extend_from_slice(&raw[index..index + 3]);
                out.push(255);
            }
        }
    }
    (out, width, height)
}

pub fn rgba_to_pixbuf(pixels: &[u8], width: i32, height: i32) -> gdk_pixbuf::Pixbuf {
    gdk_pixbuf::Pixbuf::from_bytes(
        &glib::Bytes::from(pixels),
        gdk_pixbuf::Colorspace::Rgb,
        true,
        8,
        width,
        height,
        width * 4,
    )
}

pub fn encode_png(pixbuf: &gdk_pixbuf::Pixbuf) -> Result<Vec<u8>, String> {
    pixbuf
        .save_to_bufferv("png", &[])
        .map_err(|e| e.to_string())
}

pub fn copy_png_to_clipboard(png: &[u8]) -> bool {
    let data = png.to_vec();
    let handle = std::thread::spawn(move || -> bool {
        use std::io::Write as _;
        use std::process::{Command, Stdio};
        let Ok(mut child) = Command::new("wl-copy")
            .args(["--type", "image/png"])
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
        else {
            return false;
        };
        if let Some(mut stdin) = child.stdin.take()
            && stdin.write_all(&data).is_err()
        {
            return false;
        }
        child.wait().map(|s| s.success()).unwrap_or(false)
    });
    handle.join().unwrap_or(false)
}

/// Copy Live Text selections as `text/plain;charset=utf-8` via wl-copy
/// (forks and holds the selection after this process/UI exits).
pub fn copy_text_to_clipboard(text: &str) -> bool {
    let data = text.as_bytes().to_vec();
    let handle = std::thread::spawn(move || -> bool {
        use std::io::Write as _;
        use std::process::{Command, Stdio};
        let Ok(mut child) = Command::new("wl-copy")
            .args(["--type", "text/plain;charset=utf-8"])
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
        else {
            return false;
        };
        if let Some(mut stdin) = child.stdin.take()
            && stdin.write_all(&data).is_err()
        {
            return false;
        }
        child.wait().map(|s| s.success()).unwrap_or(false)
    });
    handle.join().unwrap_or(false)
}

pub fn notify(summary: &str, body: &str, icon_path: Option<&std::path::Path>) {
    let mut command = std::process::Command::new("notify-send");
    if let Some(path) = icon_path {
        command.args(["-i", &path.to_string_lossy()]);
    }
    command.args([summary, body]);
    command.stdout(std::process::Stdio::null());
    command.stderr(std::process::Stdio::null());
    let _ = command.spawn();
}

pub fn pretty_saved_path(path: &std::path::Path, home: &std::path::Path) -> String {
    if let Ok(rel) = path.strip_prefix(home) {
        format!("~/{}", rel.display())
    } else {
        path.display().to_string()
    }
}

pub fn timestamp_now() -> String {
    match glib::DateTime::now_local().and_then(|dt| dt.format("%Y-%m-%d_%H-%M-%S")) {
        Ok(s) if !s.is_empty() => s.to_string(),
        _ => "capture".to_string(),
    }
}

fn make_window(
    inner: &ControllerInner,
    title: &str,
    monitor: Option<&gdk4::Monitor>,
    config: &LayerConfig,
) -> gtk4::Window {
    let window: gtk4::Window = if let Some(app) = &inner.app {
        gtk4::ApplicationWindow::builder()
            .application(app)
            .title(title)
            .decorated(false)
            .resizable(false)
            .build()
            .upcast()
    } else {
        gtk4::Window::builder()
            .title(title)
            .decorated(false)
            .resizable(false)
            .build()
    };
    window.add_css_class("kanso-screenshot-surface");
    layer::init_layer_window(&window, monitor, config);
    window
}

pub fn ensure_css_pub(shared: &SharedInner) {
    ensure_css(shared);
}

pub fn close_card_quiet(shared: &SharedInner) {
    if shared.borrow().card.is_some() {
        close_card(shared);
    }
}

pub fn close_overlay_quiet(shared: &SharedInner) {
    if shared.borrow().overlay.is_some() {
        close_overlay(shared);
    }
}

pub fn maybe_quit_loop_pub(shared: &SharedInner) {
    maybe_quit_loop(shared);
}

pub fn show_card_with_saved(
    shared: &SharedInner,
    pixbuf: gdk_pixbuf::Pixbuf,
    png: Vec<u8>,
    status: &str,
    saved_path: Option<PathBuf>,
) {
    show_card(shared, pixbuf, png, status, saved_path);
}

fn ensure_css(shared: &SharedInner) {
    let needs = shared.borrow().css.is_none();
    if !needs {
        return;
    }
    let palette = shared.borrow().palette.clone();
    let bg = if palette.bg.is_empty() {
        palette.surface.clone()
    } else {
        palette.bg.clone()
    };
    let surface = palette.surface.clone();
    let fg = palette.fg.clone();
    let primary = if palette.primary.is_empty() {
        "#7c6cff".to_string()
    } else {
        palette.primary.clone()
    };
    let (pr, pg, pb) = hex_rgb(&primary);
    let primary_luma = 0.2126 * pr + 0.7152 * pg + 0.0722 * pb;
    let on_primary = if primary_luma > 0.62 {
        "alpha(#111318, 0.96)"
    } else {
        "alpha(#ffffff, 0.97)"
    };
    let css = CssProvider::new();
    css.load_from_string(&format!(
        ".kanso-shot-editor-window {{\n\
            background: {bg};\n\
            color: {fg};\n\
        }}\n\
        .kanso-shot-bar {{\n\
            background: alpha({surface}, 0.96);\n\
            border: 1px solid alpha({fg}, 0.13);\n\
            border-radius: 12px;\n\
            padding: 5px 8px;\n\
            color: {fg};\n\
        }}\n\
        .kanso-shot-canvas-frame {{\n\
            border-radius: 12px;\n\
            border: 1px solid alpha({fg}, 0.12);\n\
            overflow: hidden;\n\
        }}\n\
        .kanso-shot-pill {{\n\
            background: alpha({surface}, 0.94);\n\
            border: 1px solid alpha({fg}, 0.16);\n\
            border-radius: 12px;\n\
            padding: 10px 16px;\n\
            color: {fg};\n\
            font-size: 13px;\n\
            box-shadow: 0 6px 20px alpha(#000000, 0.22);\n\
        }}\n\
        .kanso-shot-confirm-pill {{\n\
            background: alpha({surface}, 0.96);\n\
            border: 1px solid alpha({fg}, 0.18);\n\
            border-radius: 10px;\n\
            padding: 4px;\n\
            color: {fg};\n\
            box-shadow: 0 4px 14px alpha(#000000, 0.22);\n\
        }}\n\
        .kanso-shot-card {{\n\
            background: alpha({surface}, 0.96);\n\
            border: 1px solid alpha({fg}, 0.15);\n\
            border-radius: 14px;\n\
            padding: 14px 16px;\n\
            color: {fg};\n\
            box-shadow: 0 6px 18px alpha(#000000, 0.20);\n\
        }}\n\
        .kanso-shot-card-thumb {{\n\
            border-radius: 8px;\n\
            border: 1px solid alpha({fg}, 0.10);\n\
        }}\n\
        .kanso-shot-countdown {{\n\
            background: alpha({surface}, 0.94);\n\
            border: 1px solid alpha({fg}, 0.16);\n\
            border-radius: 12px;\n\
            padding: 8px 18px;\n\
            color: {fg};\n\
            box-shadow: 0 6px 18px alpha(#000000, 0.22);\n\
        }}\n\
        .kanso-shot-keycap {{\n\
            background: alpha({fg}, 0.10);\n\
            border: 1px solid alpha({fg}, 0.24);\n\
            border-radius: 6px;\n\
            padding: 2px 7px;\n\
            font-size: 12px;\n\
            font-weight: 700;\n\
            color: {fg};\n\
        }}\n\
        .kanso-shot-legend-btn {{\n\
            min-width: 0; min-height: 0;\n\
            padding: 4px 9px;\n\
            border-radius: 8px;\n\
            background: transparent;\n\
            border: 1px solid transparent;\n\
            color: {fg};\n\
            font-size: 13px;\n\
        }}\n\
        .kanso-shot-legend-btn:hover {{\n\
            background: alpha({fg}, 0.10);\n\
            border-color: alpha({fg}, 0.14);\n\
        }}\n\
        .kanso-shot-legend-btn.active {{\n\
            background: alpha({primary}, 0.20);\n\
            border-color: alpha({primary}, 0.55);\n\
        }}\n\
        .kanso-shot-bar button.kanso-shot-icon-btn, .kanso-shot-bar button.kanso-shot-tool, .kanso-shot-icon-btn, .kanso-shot-tool {{\n\
            min-width: 34px; min-height: 34px;\n\
            padding: 4px 5px;\n\
            margin: 0;\n\
            border-radius: 8px;\n\
            background: transparent;\n\
            color: {fg};\n\
            border: 1px solid transparent;\n\
            transition: background-color 110ms ease-out, border-color 110ms ease-out;\n\
        }}\n\
        .kanso-shot-top-bar button.kanso-shot-icon-btn, .kanso-shot-top-bar button.kanso-shot-tool {{\n\
            min-width: 34px; min-height: 34px;\n\
            padding: 4px 5px;\n\
        }}\n\
        .kanso-shot-bar button.kanso-shot-icon-btn:hover, .kanso-shot-bar button.kanso-shot-tool:hover, .kanso-shot-icon-btn:hover, .kanso-shot-tool:hover {{\n\
            background: alpha({fg}, 0.12);\n\
        }}\n\
        .kanso-shot-bar button.kanso-shot-icon-btn.active, .kanso-shot-bar button.kanso-shot-tool.active, .kanso-shot-bar button.kanso-shot-tool.tool-active, .kanso-shot-icon-btn.active, .kanso-shot-tool.active, .kanso-shot-tool.tool-active {{\n\
            background: {primary};\n\
            color: {on_primary};\n\
        }}\n\
        .kanso-shot-bar button.kanso-shot-icon-btn.primary, .kanso-shot-icon-btn.primary, .kanso-shot-card button.primary, .kanso-shot-confirm-pill button.primary {{\n\
            background: {primary};\n\
            color: {on_primary};\n\
        }}\n\
        .kanso-shot-bar button.kanso-shot-icon-btn.primary:hover, .kanso-shot-icon-btn.primary:hover, .kanso-shot-card button.primary:hover, .kanso-shot-confirm-pill button.primary:hover {{\n\
            background: alpha({primary}, 0.88);\n\
        }}\n\
        .kanso-shot-card button.subtle-btn, .kanso-shot-bar button.subtle-btn {{\n\
            background: alpha({fg}, 0.08);\n\
        }}\n\
        .kanso-shot-card button.subtle-btn:hover, .kanso-shot-bar button.subtle-btn:hover {{\n\
            background: alpha({fg}, 0.16);\n\
        }}\n\
        .kanso-shot-chip {{\n\
            min-width: 0; min-height: 28px;\n\
            padding: 4px 10px;\n\
            border-radius: 7px;\n\
            background: alpha({fg}, 0.09);\n\
            color: {fg};\n\
            border: 1px solid transparent;\n\
            font-size: 12px;\n\
            font-weight: 600;\n\
        }}\n\
        .kanso-shot-chip:hover {{ background: alpha({fg}, 0.16); }}\n\
        .kanso-shot-chip.active {{ background: {primary}; color: {on_primary}; }}\n\
        .kanso-shot-bar button.kanso-shot-swatch, .kanso-shot-swatch {{\n\
            min-width: 26px; min-height: 26px;\n\
            padding: 0;\n\
            margin: 0;\n\
            border-radius: 999px;\n\
            background: transparent;\n\
            border: none;\n\
        }}\n\
        .kanso-shot-bar button.kanso-shot-swatch:hover, .kanso-shot-swatch:hover {{ background: alpha({fg}, 0.10); }}\n\
        window.kanso-shot-dialog-window, .kanso-shot-dialog-window {{\n\
            background: {surface};\n\
            color: {fg};\n\
        }}\n\
        .kanso-shot-dialog {{\n\
            background: {surface};\n\
            color: {fg};\n\
            padding: 18px 20px;\n\
        }}\n\
        .kanso-shot-dialog button {{\n\
            min-height: 34px;\n\
            padding: 6px 14px;\n\
            border-radius: 8px;\n\
            background: alpha({fg}, 0.10);\n\
            color: {fg};\n\
            border: 1px solid alpha({fg}, 0.12);\n\
            font-weight: 600;\n\
        }}\n\
        .kanso-shot-dialog button:hover {{ background: alpha({fg}, 0.18); }}\n\
        .kanso-shot-dialog button.primary {{ background: {primary}; color: {on_primary}; border-color: transparent; }}\n\
        .kanso-shot-dialog button.danger {{ background: #d93838; color: #ffffff; border-color: transparent; }}\n\
        .kanso-shot-dialog button.danger:hover {{ background: #b82c2c; }}\n\
        .kanso-shot-live-btn.live-text-empty {{ opacity: 0.45; }}\n\
        .kanso-shot-live-btn.live-wake {{ background: {primary}; color: {on_primary}; }}\n\
        .kanso-shot-scale {{ min-width: 92px; }}\n\
        .kanso-shot-scale trough {{ min-height: 4px; border-radius: 999px; background: alpha({fg}, 0.18); }}\n\
        .kanso-shot-scale highlight {{ border-radius: 999px; background: {primary}; }}\n\
        .kanso-shot-scale slider {{ min-width: 14px; min-height: 14px; border-radius: 999px; background: {fg}; border: none; }}\n\
        .kanso-shot-divider {{ min-width: 1px; background: alpha({fg}, 0.14); margin: 4px 2px; }}\n\
        .kanso-shot-status {{ font-size: 12px; opacity: 0.72; }}\n\
        .reduced-motion button {{ transition: none; }}\n\
        .kanso-screenshot-surface {{ background: transparent; }}\n\
    "));
    if let Some(display) = gdk4::Display::default() {
        gtk4::style_context_add_provider_for_display(
            &display,
            &css,
            gtk4::STYLE_PROVIDER_PRIORITY_APPLICATION + 10,
        );
    }
    shared.borrow_mut().css = Some(css);
}

fn maybe_attach_material(shared: &SharedInner, window: &gtk4::Window) {
    let inner = shared.borrow();
    if inner.style == "glass" && inner.translucent {
        if let Some(material) = &inner.material {
            material.attach(
                window,
                "glass",
                true,
                MaterialParams::shell_popup(),
                inner.hypr.as_ref(),
            );
        }
    }
}

// ---------------------------------------------------------------------------
// Capture orchestration
// ---------------------------------------------------------------------------

struct CapturedSet {
    frames: Vec<OutputFrame>,
    active: usize,
}

fn gdk_monitors() -> Vec<gdk4::Monitor> {
    let Some(display) = gdk4::Display::default() else {
        return Vec::new();
    };
    let model = display.monitors();
    (0..model.n_items())
        .filter_map(|i| model.item(i)?.downcast::<gdk4::Monitor>().ok())
        .collect()
}

fn hypr_monitors(hypr: &Option<HyprlandClient>) -> Vec<crate::platform::hyprland::HyprMonitor> {
    hypr.as_ref()
        .and_then(|client| client.monitors().ok())
        .unwrap_or_default()
}

fn active_connector(
    hypr: &Option<HyprlandClient>,
    fallback: &str,
) -> String {
    if let Some(client) = hypr
        && let (Ok(monitors), Ok(cursor)) = (client.monitors(), client.cursor_pos())
        && let Some(target) = layer::pointer_monitor(&monitors, &cursor)
    {
        return target.name.clone();
    }
    fallback.to_string()
}

fn capture_frames(
    shared: &SharedInner,
    only_connector: Option<&str>,
) -> Result<CapturedSet, String> {
    let started = Instant::now();
    let (hypr_snapshot_monitors, connectors) = {
        let inner = shared.borrow();
        let monitors = hypr_monitors(&inner.hypr);
        let connectors: Vec<String> = monitors
            .iter()
            .filter(|m| !m.disabled)
            .map(|m| m.name.clone())
            .collect();
        (monitors, connectors)
    };
    let connectors: Vec<String> = match only_connector {
        Some(connector) => vec![connector.to_string()],
        None if !connectors.is_empty() => connectors,
        None => gdk_monitors()
            .iter()
            .filter_map(|m| m.connector().map(|c| c.to_string()))
            .collect(),
    };
    if connectors.is_empty() {
        return Err("no display outputs found".to_string());
    }

    let gdk = gdk_monitors();
    let find_gdk = |connector: &str| -> Option<gdk4::Monitor> {
        gdk.iter()
            .find(|m| m.connector().as_deref() == Some(connector))
            .cloned()
            .or_else(|| if gdk.len() == 1 { gdk.first().cloned() } else { None })
    };

    let mut frames = Vec::new();
    for connector in &connectors {
        let raw: RawFrame = match capture_output_native(Some(connector)) {
            Ok(frame) => frame,
            Err(error) => {
                debug_log(&format!("native screencopy failed for {connector}: {error}; grim fallback"));
                capture_output_grim(connector).map_err(|e| e.to_string())?
            }
        };
        let Some(gdk_monitor) = find_gdk(connector) else {
            debug_log(&format!("no GDK monitor for connector {connector}; skipping output"));
            continue;
        };
        let hypr_info = hypr_snapshot_monitors.iter().find(|m| m.name == *connector);
        let scale = hypr_info
            .filter(|m| m.scale > 0.0)
            .map(|m| m.scale)
            .unwrap_or_else(|| f64::from(gdk_monitor.scale_factor()).max(1.0));
        let geom = gdk_monitor.geometry();
        let (logical_w, logical_h) = if let Some(info) = hypr_info {
            let rotated = info.transform.rem_euclid(2) != 0;
            let (lw, lh) = if rotated {
                (info.height as f64, info.width as f64)
            } else {
                (info.width as f64, info.height as f64)
            };
            ((lw / scale).round() as i32, (lh / scale).round() as i32)
        } else {
            (geom.width(), geom.height())
        };
        let pixbuf = rgba_to_pixbuf(&raw.pixels, raw.width, raw.height);
        frames.push(OutputFrame {
            connector: connector.clone(),
            pixbuf,
            width: raw.width,
            height: raw.height,
            logical_w: logical_w.max(1),
            logical_h: logical_h.max(1),
            scale,
            gdk_monitor,
        });
    }
    if frames.is_empty() {
        return Err("capture produced no usable output frames".to_string());
    }
    let active_name = {
        let inner = shared.borrow();
        active_connector(&inner.hypr, &frames[0].connector.clone())
    };
    let active = frames
        .iter()
        .position(|f| f.connector == active_name)
        .unwrap_or(0);
    debug_log(&format!(
        "captured {} output(s) in {:?} (active: {})",
        frames.len(),
        started.elapsed(),
        frames[active].connector
    ));
    Ok(CapturedSet { frames, active })
}

fn window_rects_for(
    shared: &SharedInner,
    frames: &[OutputFrame],
) -> Vec<Vec<WindowRect>> {
    let inner = shared.borrow();
    let Some(client) = &inner.hypr else {
        return frames.iter().map(|_| Vec::new()).collect();
    };
    let Ok(snapshot) = client.snapshot() else {
        return frames.iter().map(|_| Vec::new()).collect();
    };
    frames
        .iter()
        .map(|frame| {
            let Some(monitor) = snapshot.monitors.iter().find(|m| m.name == frame.connector) else {
                return Vec::new();
            };
            snapshot
                .clients
                .iter()
                .filter(|c: &&HyprClient| {
                    c.mapped
                        && !c.hidden
                        && c.workspace.id == monitor.active_workspace.id
                        && c.monitor == monitor.id
                        && c.size[0] > 0
                        && c.size[1] > 0
                })
                .map(|c| WindowRect {
                    rect: Rect::new(
                        f64::from(c.position[0] - monitor.x),
                        f64::from(c.position[1] - monitor.y),
                        f64::from(c.size[0]),
                        f64::from(c.size[1]),
                    ),
                    title: if c.title.is_empty() { c.class.clone() } else { c.title.clone() },
                })
                .collect()
        })
        .collect()
}

fn start_session(shared: &SharedInner, request: ScreenshotRequest) {
    ensure_css(shared);
    let phase = shared.borrow().phase;
    // Only the selection overlay and delayed countdown are single-instance.
    // Open editor windows remain completely independent so pressing Print while
    // editing starts a new capture without losing any changes.
    match phase {
        Phase::Overlay => {
            debug_log("screenshot overlay re-trigger: toggling off");
            cancel_session(shared);
            return;
        }
        Phase::Countdown => {
            debug_log("screenshot re-trigger during countdown: cancelling countdown");
            cancel_countdown(shared);
            return;
        }
        Phase::Card => {
            close_card(shared);
        }
        Phase::Editor | Phase::Idle => {}
    }
    if let Err(error) = begin_request(shared, request) {
        eprintln!("Screenshot failed: {error}");
        notify("Screenshot failed", &error, None);
        let mut inner = shared.borrow_mut();
        inner.phase = Phase::Idle;
        inner.exit_code = 1;
        drop(inner);
        maybe_quit_loop(shared);
    }
}

fn begin_request(shared: &SharedInner, request: ScreenshotRequest) -> Result<(), String> {
    let started = Instant::now();
    // Instant monitor path: no overlay at all (Super+Print stays 2 keystrokes).
    if request.mode == CaptureMode::Monitor && request.delay_secs == 0 {
        let connector = {
            let inner = shared.borrow();
            let monitors = gdk_monitors();
            let fallback = monitors
                .first()
                .and_then(|m| m.connector())
                .map(|c| c.to_string())
                .unwrap_or_else(|| "unknown".to_string());
            active_connector(&inner.hypr, &fallback)
        };
        let captured = capture_frames(shared, Some(&connector))?;
        let frame = &captured.frames[captured.active];
        let pixbuf = frame.pixbuf.clone();
        let full = PixelRect::new(0, 0, frame.width, frame.height);
        finish_capture(shared, pixbuf, full, request);
        debug_log(&format!("monitor capture total {:?}", started.elapsed()));
        return Ok(());
    }

    if request.delay_secs > 0 {
        begin_countdown(shared, request, None);
        return Ok(());
    }

    let captured = capture_frames(shared, None)?;
    show_overlay(shared, captured, request);
    debug_log(&format!("trigger to overlay {:?}", started.elapsed()));
    Ok(())
}

fn crop_pixbuf(frame: &OutputFrame, rect: PixelRect) -> gdk_pixbuf::Pixbuf {
    let rect = rect.intersect(&PixelRect::new(0, 0, frame.width, frame.height));
    if rect.x == 0 && rect.y == 0 && rect.w == frame.width && rect.h == frame.height {
        return frame.pixbuf.clone();
    }
    frame
        .pixbuf
        .new_subpixbuf(rect.x, rect.y, rect.w.max(1), rect.h.max(1))
}

// ---------------------------------------------------------------------------
// Overlay
// ---------------------------------------------------------------------------

fn show_overlay(shared: &SharedInner, captured: CapturedSet, request: ScreenshotRequest) {
    let windows_per_output = window_rects_for(shared, &captured.frames);
    let animations = {
        let inner = shared.borrow();
        let _ = &inner;
        default_animations_enabled()
    };
    let springs = [
        Spring::from_profile(0.0, SpringKind::Selection),
        Spring::from_profile(0.0, SpringKind::Selection),
        Spring::from_profile(0.0, SpringKind::Selection),
        Spring::from_profile(0.0, SpringKind::Selection),
    ];
    {
        let mut inner = shared.borrow_mut();
        inner.phase = Phase::Overlay;
        inner.overlay = Some(OverlayState {
            frames: captured.frames,
            windows_per_output,
            active: captured.active,
            delay_secs: request.delay_secs,
            request,
            mode: OverlayMode::Region,
            drag_begin: None,
            drag_current: None,
            resize_handle: None,
            resize_initial: None,
            space_held: false,
            pointer: (0.0, 0.0),
            has_pointer: false,
            selection: None,
            selection_output: captured.active,
            pending_annotate: false,
            closing: false,
            animations,
            hover_area: None,
            areas: Vec::new(),
            confirm_bars: Vec::new(),
            delay_label: None,
            delay_button: None,
            annotate_button: None,
            windows: Vec::new(),
            springs,
            spring_tick: None,
            spring_last_frame: None,
            motion_policies: Vec::new(),
            shutter: false,
            poll_source: None,
        });
    }

    // Build one fullscreen layer surface per output.
    let frame_count = shared.borrow().overlay.as_ref().map_or(0, |o| o.frames.len());
    let mut windows = Vec::new();
    for index in 0..frame_count {
        let (monitor, is_active, logical_w, logical_h) = {
            let inner = shared.borrow();
            let overlay = inner.overlay.as_ref().expect("overlay");
            (
                overlay.frames[index].gdk_monitor.clone(),
                index == overlay.active,
                overlay.frames[index].logical_w,
                overlay.frames[index].logical_h,
            )
        };
        let config = LayerConfig::screenshot_overlay(is_active);
        let window = {
            let inner = shared.borrow();
            make_window(&inner, "Screenshot", Some(&monitor), &config)
        };
        let window_up = window.clone();

        // Explicit full-output content size: a DrawingArea with -1 natural
        // size collapses inside the layer surface instead of filling it.
        let area = gtk4::DrawingArea::new();
        area.set_content_width(logical_w.max(1));
        area.set_content_height(logical_h.max(1));
        area.set_halign(gtk4::Align::Fill);
        area.set_valign(gtk4::Align::Fill);
        area.set_hexpand(true);
        area.set_vexpand(true);
        window.set_default_size(logical_w.max(1), logical_h.max(1));
        {
            let ctrl = Rc::clone(shared);
            area.set_draw_func(move |widget, cr, width, height| {
                draw_overlay(&ctrl, index, widget, cr, width, height);
            });
        }
        attach_overlay_events(shared, &window_up, &area, index);
        window.set_child(Some(&area));

        // Mount floating confirm/reset cluster on every output, plus the
        // aesthetic keycap legend bar on the active output.
        let confirm_bar = build_overlay_chrome(shared, &window_up, &area, index, is_active);
        {
            let mut inner = shared.borrow_mut();
            if let Some(overlay) = &mut inner.overlay {
                overlay.areas.push(area.clone());
                overlay.confirm_bars.push(confirm_bar);
            }
        }
        if is_active {
            let policy = MotionPolicy::watch(&window_up, {
                let ctrl = Rc::clone(shared);
                move |enabled| {
                    let mut inner = ctrl.borrow_mut();
                    if let Some(overlay) = &mut inner.overlay {
                        overlay.animations = enabled;
                        if !enabled {
                            snap_springs(overlay);
                        }
                    }
                }
            });
            let mut inner = shared.borrow_mut();
            if let Some(overlay) = &mut inner.overlay {
                overlay.hover_area = Some(area.clone());
                overlay.motion_policies.push(policy);
            }
        }
        window.present();
        windows.push(window);
    }
    {
        let mut inner = shared.borrow_mut();
        if let Some(overlay) = &mut inner.overlay {
            overlay.windows = windows;
        }
    }
    // Focus the active output's surface for keyboard handling.
    if let Some(window) = shared
        .borrow()
        .overlay
        .as_ref()
        .and_then(|o| o.windows.get(o.active).cloned())
    {
        window.grab_focus();
    }
    start_cancel_polling(shared);
}

fn keycap_legend_button(key_text: &str, label_text: &str, tooltip: &str) -> (gtk4::Button, gtk4::Label) {
    let button = gtk4::Button::new();
    button.add_css_class("kanso-shot-legend-btn");
    button.set_tooltip_text(Some(tooltip));
    let row = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
    let keycap = gtk4::Label::new(Some(key_text));
    keycap.add_css_class("kanso-shot-keycap");
    let label = gtk4::Label::new(Some(label_text));
    row.append(&keycap);
    row.append(&label);
    button.set_child(Some(&row));
    (button, label)
}

fn build_overlay_chrome(
    shared: &SharedInner,
    window: &gtk4::Window,
    area: &gtk4::DrawingArea,
    index: usize,
    is_active: bool,
) -> gtk4::Box {
    let Some(child) = window.child() else {
        return gtk4::Box::new(gtk4::Orientation::Horizontal, 4);
    };
    window.set_child(None::<&gtk4::Widget>);
    let overlay_box = gtk4::Overlay::new();
    overlay_box.set_child(Some(&child));

    // Floating post-selection confirm (✓) + reset (↺) cluster, hidden until a
    // selection is drawn and positioned cleanly at its bottom-right corner.
    let confirm_bar = gtk4::Box::new(gtk4::Orientation::Horizontal, 4);
    confirm_bar.add_css_class("kanso-shot-confirm-pill");
    confirm_bar.set_halign(gtk4::Align::Start);
    confirm_bar.set_valign(gtk4::Align::Start);
    confirm_bar.set_visible(false);

    let reset_btn = icon_button(ShotIcon::Reset, 16, "Reset selection (R)");
    reset_btn.add_css_class("kanso-shot-icon-btn");
    {
        let ctrl = Rc::clone(shared);
        reset_btn.connect_clicked(move |_| {
            clear_overlay_selection(&ctrl);
        });
    }
    let confirm_btn = icon_button(ShotIcon::Check, 16, "Confirm capture (Enter)");
    confirm_btn.add_css_class("kanso-shot-icon-btn");
    confirm_btn.add_css_class("primary");
    {
        let ctrl = Rc::clone(shared);
        confirm_btn.connect_clicked(move |_| {
            complete_overlay_selection(&ctrl, index, None, false);
        });
    }
    confirm_bar.append(&reset_btn);
    confirm_bar.append(&confirm_btn);
    overlay_box.add_overlay(&confirm_bar);

    if is_active {
        let pill = gtk4::Box::new(gtk4::Orientation::Horizontal, 10);
        pill.add_css_class("kanso-shot-pill");
        pill.set_halign(gtk4::Align::Center);
        pill.set_valign(gtk4::Align::End);
        pill.set_margin_bottom(24);
        pill.set_margin_start(16);
        pill.set_margin_end(16);

        let drag_hint = gtk4::Label::new(Some("Drag region or click window"));
        drag_hint.set_opacity(0.78);
        pill.append(&drag_hint);

        let sep = gtk4::Box::new(gtk4::Orientation::Vertical, 0);
        sep.add_css_class("kanso-shot-divider");
        pill.append(&sep);

        let (mon_btn, _) = keycap_legend_button("M", "Monitor", "Capture this entire monitor (M / F)");
        {
            let ctrl = Rc::clone(shared);
            mon_btn.connect_clicked(move |_| {
                complete_overlay_selection(&ctrl, index, None, true);
            });
        }
        pill.append(&mon_btn);

        let (edit_btn, _) = keycap_legend_button("E", "Edit", "Open capture in editor after confirming (E)");
        {
            let ctrl = Rc::clone(shared);
            edit_btn.connect_clicked(move |_| {
                toggle_overlay_annotate(&ctrl, index);
            });
        }
        pill.append(&edit_btn);

        let (delay_btn, delay_label) = keycap_legend_button("D", "Delay off", "Cycle delayed capture: off / 3s / 5s / 10s (D)");
        {
            let ctrl = Rc::clone(shared);
            let area_clone = area.clone();
            delay_btn.connect_clicked(move |_| {
                let delay = {
                    let mut inner = ctrl.borrow_mut();
                    let Some(overlay) = &mut inner.overlay else { return };
                    overlay.delay_secs = next_delay(overlay.delay_secs);
                    overlay.delay_secs
                };
                update_delay_label(&ctrl, delay);
                area_clone.queue_draw();
            });
        }
        pill.append(&delay_btn);

        let (esc_btn, _) = keycap_legend_button("Esc", "Cancel", "Cancel screenshot (Esc / right-click)");
        {
            let ctrl = Rc::clone(shared);
            esc_btn.connect_clicked(move |_| cancel_session(&ctrl));
        }
        pill.append(&esc_btn);

        {
            let mut inner = shared.borrow_mut();
            if let Some(overlay) = &mut inner.overlay {
                overlay.delay_label = Some(delay_label);
                overlay.delay_button = Some(delay_btn);
                overlay.annotate_button = Some(edit_btn);
                if overlay.request.action == CaptureAction::Annotate {
                    overlay.pending_annotate = true;
                }
            }
        }
        refresh_overlay_legend_state(shared);
        overlay_box.add_overlay(&pill);
    }

    window.set_child(Some(&overlay_box));
    confirm_bar
}

fn refresh_overlay_legend_state(shared: &SharedInner) {
    let (annotate_btn, pending_annotate, delay_btn, delay_secs) = {
        let inner = shared.borrow();
        let Some(overlay) = &inner.overlay else { return };
        (
            overlay.annotate_button.clone(),
            overlay.pending_annotate,
            overlay.delay_button.clone(),
            overlay.delay_secs,
        )
    };
    if let Some(btn) = annotate_btn {
        if pending_annotate {
            btn.add_css_class("active");
        } else {
            btn.remove_css_class("active");
        }
    }
    if let Some(btn) = delay_btn {
        if delay_secs > 0 {
            btn.add_css_class("active");
        } else {
            btn.remove_css_class("active");
        }
    }
}

fn toggle_overlay_annotate(shared: &SharedInner, index: usize) {
    let mut inner = shared.borrow_mut();
    let Some(overlay) = &mut inner.overlay else { return };
    overlay.pending_annotate = !overlay.pending_annotate;
    let _ = index;
    drop(inner);
    refresh_overlay_legend_state(shared);
}

fn clear_overlay_selection(shared: &SharedInner) {
    let mut inner = shared.borrow_mut();
    let Some(overlay) = &mut inner.overlay else { return };
    overlay.selection = None;
    overlay.drag_begin = None;
    overlay.drag_current = None;
    overlay.resize_handle = None;
    overlay.resize_initial = None;
    let active = overlay.active;
    for bar in &overlay.confirm_bars {
        bar.set_visible(false);
    }
    for area in &overlay.areas {
        area.set_cursor_from_name(None);
        area.queue_draw();
    }
    let _ = active;
}

fn sync_confirm_bar(shared: &SharedInner) {
    let inner = shared.borrow();
    let Some(overlay) = &inner.overlay else { return };
    let dragging = overlay.drag_begin.is_some() || overlay.resize_handle.is_some();
    for (idx, bar) in overlay.confirm_bars.iter().enumerate() {
        if !dragging
            && !overlay.closing
            && overlay.selection_output == idx
            && let Some(sel_px) = overlay.selection
            && let Some(frame) = overlay.frames.get(idx)
        {
            let sel = Rect::new(
                sel_px.x as f64 / frame.scale,
                sel_px.y as f64 / frame.scale,
                sel_px.w as f64 / frame.scale,
                sel_px.h as f64 / frame.scale,
            );
            let bar_w = 84.0;
            let bar_h = 40.0;
            let max_x = (f64::from(frame.logical_w) - bar_w - 8.0).max(8.0);
            let max_y = (f64::from(frame.logical_h) - bar_h - 8.0).max(8.0);
            let bx = (sel.right() - bar_w).clamp(8.0, max_x);
            let by = if sel.bottom() + 8.0 + bar_h <= f64::from(frame.logical_h) - 8.0 {
                sel.bottom() + 8.0
            } else if sel.y - bar_h - 8.0 >= 8.0 {
                sel.y - bar_h - 8.0
            } else {
                (sel.bottom() - bar_h - 8.0).clamp(8.0, max_y)
            };
            bar.set_margin_start(bx.round() as i32);
            bar.set_margin_top(by.round() as i32);
            bar.set_visible(true);
        } else {
            bar.set_visible(false);
        }
    }
}

fn update_delay_label(shared: &SharedInner, delay_secs: u32) {
    let label = shared.borrow().overlay.as_ref().and_then(|o| o.delay_label.clone());
    if let Some(label) = label {
        let text = if delay_secs == 0 {
            "Delay off".to_string()
        } else {
            format!("Delay {delay_secs}s")
        };
        label.set_text(&text);
    }
    refresh_overlay_legend_state(shared);
}

fn snap_springs(overlay: &mut OverlayState) {
    for spring in overlay.springs.iter_mut() {
        spring.snap(spring.target);
    }
    if let Some(tick) = overlay.spring_tick.take() {
        tick.remove();
    }
    overlay.spring_last_frame = None;
}

fn attach_overlay_events(
    shared: &SharedInner,
    window: &gtk4::Window,
    area: &gtk4::DrawingArea,
    index: usize,
) {
    // Drag selection or resize/move an existing selection.
    let drag = gtk4::GestureDrag::new();
    drag.set_button(1);
    {
        let ctrl = Rc::clone(shared);
        drag.connect_drag_begin(move |_, x, y| {
            let mut inner = ctrl.borrow_mut();
            let Some(overlay) = &mut inner.overlay else { return };
            if overlay.closing {
                return;
            }
            overlay.active = index;
            // Check whether the press grabbed a handle/edge/interior of an
            // already-drawn selection on this output.
            let existing = (overlay.selection_output == index)
                .then(|| {
                    overlay.selection.and_then(|sel| {
                        overlay.frames.get(index).map(|frame| {
                            Rect::new(
                                sel.x as f64 / frame.scale,
                                sel.y as f64 / frame.scale,
                                sel.w as f64 / frame.scale,
                                sel.h as f64 / frame.scale,
                            )
                        })
                    })
                })
                .flatten();
            if let Some(sel_rect) = existing
                && let Some(handle) = hit_resize_handle(sel_rect, (x, y), 10.0)
            {
                overlay.resize_handle = Some(handle);
                overlay.resize_initial = Some(sel_rect);
                overlay.drag_begin = None;
                overlay.drag_current = None;
                for bar in &overlay.confirm_bars {
                    bar.set_visible(false);
                }
                return;
            }
            overlay.resize_handle = None;
            overlay.resize_initial = None;
            overlay.drag_begin = Some((x, y));
            overlay.drag_current = Some((x, y));
            overlay.selection = None;
            for bar in &overlay.confirm_bars {
                bar.set_visible(false);
            }
        });
    }
    {
        let ctrl = Rc::clone(shared);
        drag.connect_drag_update(move |_, offset_x, offset_y| {
            let mut inner = ctrl.borrow_mut();
            let Some(overlay) = &mut inner.overlay else { return };
            if let (Some(handle), Some(initial)) = (overlay.resize_handle, overlay.resize_initial)
                && let Some(frame) = overlay.frames.get(index)
            {
                let bounds = Rect::new(0.0, 0.0, f64::from(frame.logical_w), f64::from(frame.logical_h));
                let updated = apply_resize_handle(initial, handle, offset_x, offset_y, bounds, 8.0);
                let pixel = logical_to_pixel(&updated, frame.scale, frame.width, frame.height);
                if !pixel.is_degenerate() {
                    overlay.selection = Some(pixel);
                    overlay.selection_output = index;
                }
                queue_area_draw(&mut inner, index);
                return;
            }
            let Some(begin) = overlay.drag_begin else { return };
            let prev = overlay.drag_current;
            let current_point = (begin.0 + offset_x, begin.1 + offset_y);
            if overlay.space_held {
                if let Some(prev) = prev {
                    let (dx, dy) = (current_point.0 - prev.0, current_point.1 - prev.1);
                    overlay.drag_begin = overlay.drag_begin.map(|b| (b.0 + dx, b.1 + dy));
                }
                overlay.drag_current = Some(current_point);
            } else {
                overlay.drag_current = Some(current_point);
            }
            queue_area_draw(&mut inner, index);
        });
    }
    {
        let ctrl = Rc::clone(shared);
        let area_end = area.clone();
        drag.connect_drag_end(move |_, offset_x, offset_y| {
            finish_drag(&ctrl, &area_end, index, offset_x, offset_y);
        });
    }
    area.add_controller(drag);

    // Right-click cancels; double-click inside an existing selection confirms.
    let click = gtk4::GestureClick::new();
    click.set_button(3);
    {
        let ctrl = Rc::clone(shared);
        click.connect_pressed(move |_, _, _, _| {
            cancel_session(&ctrl);
        });
    }
    area.add_controller(click);

    let click1 = gtk4::GestureClick::new();
    click1.set_button(1);
    {
        let ctrl = Rc::clone(shared);
        click1.connect_released(move |_, n_press, x, y| {
            if n_press >= 2 {
                let inside = {
                    let inner = ctrl.borrow();
                    inner.overlay.as_ref().is_some_and(|o| {
                        o.selection_output == index
                            && o.selection.is_some_and(|sel| {
                                o.frames.get(index).is_some_and(|f| {
                                    Rect::new(
                                        sel.x as f64 / f.scale,
                                        sel.y as f64 / f.scale,
                                        sel.w as f64 / f.scale,
                                        sel.h as f64 / f.scale,
                                    )
                                    .contains(x, y)
                                })
                            })
                    })
                };
                if inside {
                    complete_overlay_selection(&ctrl, index, None, false);
                }
            }
        });
    }
    area.add_controller(click1);

    // Pointer motion drives window hover + loupe.
    let motion = gtk4::EventControllerMotion::new();
    {
        let ctrl = Rc::clone(shared);
        motion.connect_motion(move |_, x, y| {
            handle_pointer_motion(&ctrl, index, x, y);
        });
    }
    area.add_controller(motion);

    // Keyboard: Esc, Enter, modes, delay, annotate, monitor, nudges, Space.
    let keys = gtk4::EventControllerKey::new();
    keys.set_propagation_phase(gtk4::PropagationPhase::Capture);
    {
        let ctrl = Rc::clone(shared);
        keys.connect_key_pressed(move |_, key, _code, state| {
            handle_overlay_key(&ctrl, index, key, state)
        });
    }
    {
        let ctrl = Rc::clone(shared);
        keys.connect_key_released(move |_, key, _code, _state| {
            if key == gdk4::Key::space {
                let mut inner = ctrl.borrow_mut();
                if let Some(overlay) = &mut inner.overlay {
                    overlay.space_held = false;
                }
            }
        });
    }
    window.add_controller(keys);
}

fn queue_area_draw(inner: &mut ControllerInner, index: usize) {
    if let Some(overlay) = &inner.overlay {
        if let Some(area) = overlay.areas.get(index) {
            area.queue_draw();
        } else if let Some(area) = &overlay.hover_area {
            area.queue_draw();
        }
    }
}

fn handle_pointer_motion(shared: &SharedInner, index: usize, x: f64, y: f64) {
    let (hover, cursor_name, area) = {
        let mut inner = shared.borrow_mut();
        let Some(overlay) = &mut inner.overlay else { return };
        if overlay.closing {
            return;
        }
        overlay.pointer = (x, y);
        overlay.has_pointer = true;
        if index != overlay.active {
            overlay.active = index;
        }
        if overlay.drag_begin.is_some() || overlay.resize_handle.is_some() {
            return;
        }
        let area = overlay.areas.get(index).cloned();
        if overlay.selection_output == index
            && let Some(sel) = overlay.selection
            && let Some(frame) = overlay.frames.get(index)
        {
            let sel_rect = Rect::new(
                sel.x as f64 / frame.scale,
                sel.y as f64 / frame.scale,
                sel.w as f64 / frame.scale,
                sel.h as f64 / frame.scale,
            );
            let cursor = hit_resize_handle(sel_rect, (x, y), 10.0)
                .map(ResizeHandle::cursor_name)
                .or(Some("crosshair"));
            (None, cursor, area)
        } else {
            let windows = overlay
                .windows_per_output
                .get(index)
                .cloned()
                .unwrap_or_default();
            (window_at(&windows, (x, y)), Some("crosshair"), area)
        }
    };
    if let Some(area) = area {
        area.set_cursor_from_name(cursor_name);
    }
    if let Some(hovered) = hover {
        retarget_hover_spring(shared, hovered.rect);
    }
    let mut inner = shared.borrow_mut();
    queue_area_draw(&mut inner, index);
}

fn retarget_hover_spring(shared: &SharedInner, target: Rect) {
    let mut inner = shared.borrow_mut();
    let Some(overlay) = &mut inner.overlay else { return };
    if !overlay.animations {
        overlay.springs[0].snap(target.x);
        overlay.springs[1].snap(target.y);
        overlay.springs[2].snap(target.w);
        overlay.springs[3].snap(target.h);
        return;
    }
    // First sighting: seed springs at the target so there is no glide from
    // the origin; subsequent moves glide with preserved velocity.
    if overlay.springs[0].target == 0.0
        && overlay.springs[2].target == 0.0
        && !overlay.springs[0].is_moving()
    {
        overlay.springs[0].snap(target.x);
        overlay.springs[1].snap(target.y);
        overlay.springs[2].snap(target.w);
        overlay.springs[3].snap(target.h);
        return;
    }
    overlay.springs[0].retarget(target.x);
    overlay.springs[1].retarget(target.y);
    overlay.springs[2].retarget(target.w);
    overlay.springs[3].retarget(target.h);
    if overlay.spring_tick.is_none()
        && let Some(area) = overlay.hover_area.clone()
    {
        overlay.spring_last_frame = area.frame_clock().and_then(|c| Some(c.frame_time()));
        let ctrl = Rc::clone(shared);
        let id = area.add_tick_callback(move |area, clock| {
            tick_hover_spring(&ctrl, area, clock)
        });
        // Re-borrow: the closure captured `shared`, arm tick id now.
        drop(inner);
        let mut inner = shared.borrow_mut();
        if let Some(overlay) = &mut inner.overlay {
            overlay.spring_tick = Some(id);
        }
    }
}

fn tick_hover_spring(shared: &SharedInner, area: &gtk4::DrawingArea, clock: &gdk4::FrameClock) -> glib::ControlFlow {
    let now = clock.frame_time();
    let mut inner = shared.borrow_mut();
    let Some(overlay) = &mut inner.overlay else {
        return glib::ControlFlow::Break;
    };
    let last = overlay.spring_last_frame.take();
    let elapsed = last.map_or(1.0 / 60.0, |t| ((now - t).max(0) as f64) / 1_000_000.0);
    overlay.spring_last_frame = Some(now);
    let animations = overlay.animations;
    let mut moving = false;
    if animations {
        for spring in overlay.springs.iter_mut() {
            moving |= spring.step(elapsed);
        }
    } else {
        snap_springs(overlay);
    }
    if !moving {
        // Exact settlement: stop the tick callback (removed by returning
        // Break) and forget its id.
        let _ = overlay.spring_tick.take();
        overlay.spring_last_frame = None;
        drop(inner);
        area.queue_draw();
        return glib::ControlFlow::Break;
    }
    drop(inner);
    area.queue_draw();
    glib::ControlFlow::Continue
}

fn handle_overlay_click(shared: &SharedInner, index: usize, x: f64, y: f64) {
    let (mode, delay, windows) = {
        let inner = shared.borrow();
        let Some(overlay) = &inner.overlay else { return };
        if overlay.closing || overlay.drag_begin.is_some() {
            return;
        }
        (
            overlay.mode,
            overlay.delay_secs,
            overlay.windows_per_output.get(index).cloned().unwrap_or_default(),
        )
    };
    match mode {
        OverlayMode::Monitor => {
            complete_overlay_selection(shared, index, None, true);
        }
        OverlayMode::Window | OverlayMode::Region => {
            if let Some(hovered) = window_at(&windows, (x, y)) {
                set_overlay_selection_rect(shared, index, hovered.rect);
            } else if delay > 0 {
                begin_countdown_from_overlay(shared, index, None);
            }
            // Empty click: keep the overlay alive (Esc/right-click cancels).
        }
    }
}

fn set_overlay_selection_rect(shared: &SharedInner, index: usize, logical_rect: Rect) {
    {
        let mut inner = shared.borrow_mut();
        let Some(overlay) = &mut inner.overlay else { return };
        let Some(frame) = overlay.frames.get(index) else { return };
        let pixel = logical_to_pixel(&logical_rect, frame.scale, frame.width, frame.height);
        if pixel.is_degenerate() {
            return;
        }
        overlay.selection = Some(pixel);
        overlay.selection_output = index;
        queue_area_draw(&mut inner, index);
    }
    sync_confirm_bar(shared);
}

fn finish_drag(shared: &SharedInner, area: &gtk4::DrawingArea, index: usize, offset_x: f64, offset_y: f64) {
    let _ = area;
    let was_resize = {
        let mut inner = shared.borrow_mut();
        let Some(overlay) = &mut inner.overlay else { return };
        if overlay.resize_handle.is_some() {
            overlay.resize_handle = None;
            overlay.resize_initial = None;
            queue_area_draw(&mut inner, index);
            true
        } else {
            false
        }
    };
    if was_resize {
        sync_confirm_bar(shared);
        return;
    }

    let begin = {
        let inner = shared.borrow();
        inner.overlay.as_ref().and_then(|o| o.drag_begin)
    };
    let Some(begin) = begin else { return };
    let current = (begin.0 + offset_x, begin.1 + offset_y);
    let drag_rect = Rect::from_drag(begin, current);
    {
        let mut inner = shared.borrow_mut();
        if let Some(overlay) = &mut inner.overlay {
            overlay.drag_begin = None;
            overlay.drag_current = None;
        }
    }
    if drag_rect.w < 2.0 && drag_rect.h < 2.0 {
        handle_overlay_click(shared, index, begin.0, begin.1);
        return;
    }
    // Keep the drawn selection live and resizable until the user confirms
    // via ✓ / Enter / double-click (or resets via ↺ / R).
    set_overlay_selection_rect(shared, index, drag_rect);
}

/// Resolve the current overlay drag/selection to a physical pixel rect and
/// act on it. `rect_override` is in widget coordinates; `None` means monitor.
fn complete_overlay_selection(
    shared: &SharedInner,
    index: usize,
    rect_override: Option<Rect>,
    monitor_full: bool,
) {
    let (pixel_rect, request, delay, pending_annotate) = {
        let inner = shared.borrow();
        let Some(overlay) = &inner.overlay else { return };
        if overlay.closing {
            return;
        }
        let Some(frame) = overlay.frames.get(index) else { return };
        let pixel = if monitor_full {
            PixelRect::new(0, 0, frame.width, frame.height)
        } else if let Some(rect) = rect_override {
            logical_to_pixel(&rect, frame.scale, frame.width, frame.height)
        } else if let Some(selection) = overlay.selection.filter(|_| overlay.selection_output == index) {
            selection
        } else {
            return;
        };
        if pixel.is_degenerate() {
            return;
        }
        (
            pixel,
            overlay.request.clone(),
            overlay.delay_secs,
            overlay.pending_annotate,
        )
    };

    if delay > 0 {
        begin_countdown_from_overlay(shared, index, Some(pixel_rect));
        return;
    }

    let animations = shared.borrow().overlay.as_ref().is_some_and(|o| o.animations);
    if animations && request.action != CaptureAction::Stdout {
        // Crisp shutter pulse on the frozen frame, then finalize.
        {
            let mut inner = shared.borrow_mut();
            if let Some(overlay) = &mut inner.overlay {
                overlay.closing = true;
                overlay.shutter = true;
                overlay.selection = Some(pixel_rect);
                overlay.selection_output = index;
            }
            queue_area_draw(&mut inner, index);
        }
        let ctrl = Rc::clone(shared);
        glib::timeout_add_local_once(Duration::from_millis(SHUTTER_MS), move || {
            finalize_overlay_capture(&ctrl, index, pixel_rect, pending_annotate);
        });
        return;
    }
    finalize_overlay_capture(shared, index, pixel_rect, pending_annotate);
}

fn finalize_overlay_capture(
    shared: &SharedInner,
    index: usize,
    pixel_rect: PixelRect,
    pending_annotate: bool,
) {
    let (pixbuf, request) = {
        let inner = shared.borrow();
        let Some(overlay) = &inner.overlay else { return };
        let Some(frame) = overlay.frames.get(index) else { return };
        (crop_pixbuf(frame, pixel_rect), overlay.request.clone())
    };
    close_overlay(shared);
    let full = PixelRect::new(0, 0, pixbuf.width(), pixbuf.height());
    let cropped = pixbuf.clone();
    if pending_annotate || request.action == CaptureAction::Annotate {
        crate::ui::screenshot_editor::open_editor(shared, cropped, true);
    } else {
        finish_capture(shared, cropped, full, request);
    }
}

fn handle_overlay_key(
    shared: &SharedInner,
    index: usize,
    key: gdk4::Key,
    state: gdk4::ModifierType,
) -> glib::Propagation {
    let name = key.name().map(|n| n.to_string()).unwrap_or_default();
    let lower = name.to_ascii_lowercase();
    let ctrl_held = state.contains(gdk4::ModifierType::CONTROL_MASK);

    if key == gdk4::Key::Escape {
        cancel_session(shared);
        return glib::Propagation::Stop;
    }
    if name == "space" {
        let mut inner = shared.borrow_mut();
        if let Some(overlay) = &mut inner.overlay {
            overlay.space_held = true;
        }
        return glib::Propagation::Stop;
    }

    let (closing, mode, _delay) = {
        let inner = shared.borrow();
        let Some(overlay) = &inner.overlay else {
            return glib::Propagation::Proceed;
        };
        (overlay.closing, overlay.mode, overlay.delay_secs)
    };
    if closing {
        return glib::Propagation::Proceed;
    }

    match lower.as_str() {
        "e" => {
            toggle_overlay_annotate(shared, index);
            glib::Propagation::Stop
        }
        "r" | "backspace" => {
            clear_overlay_selection(shared);
            glib::Propagation::Stop
        }
        "m" | "f" => {
            complete_overlay_selection(shared, index, None, true);
            glib::Propagation::Stop
        }
        "d" => {
            let delay = {
                let mut inner = shared.borrow_mut();
                let Some(overlay) = &mut inner.overlay else {
                    return glib::Propagation::Proceed;
                };
                overlay.delay_secs = next_delay(overlay.delay_secs);
                overlay.delay_secs
            };
            update_delay_label(shared, delay);
            if delay > 0 {
                // Start counting immediately if a selection already exists;
                // otherwise the delay applies on release/click.
                let selection = shared.borrow().overlay.as_ref().and_then(|o| {
                    o.selection.filter(|_| o.selection_output == index && o.mode != OverlayMode::Monitor)
                });
                if mode == OverlayMode::Monitor {
                    begin_countdown_from_overlay(shared, index, None);
                } else if let Some(selection) = selection {
                    begin_countdown_from_overlay(shared, index, Some(selection));
                }
            }
            glib::Propagation::Stop
        }
        "tab" | "iso_left_tab" => {
            let mut inner = shared.borrow_mut();
            if let Some(overlay) = &mut inner.overlay {
                overlay.mode = match overlay.mode {
                    OverlayMode::Region => OverlayMode::Window,
                    OverlayMode::Window => OverlayMode::Monitor,
                    OverlayMode::Monitor => OverlayMode::Region,
                };
            }
            drop(inner);
            let mut inner = shared.borrow_mut();
            queue_area_draw(&mut inner, index);
            glib::Propagation::Stop
        }
        "return" | "kp_enter" => {
            complete_overlay_selection(shared, index, None, mode == OverlayMode::Monitor);
            glib::Propagation::Stop
        }
        "left" | "right" | "up" | "down" => {
            let big = state.contains(gdk4::ModifierType::SHIFT_MASK);
            nudge_selection(shared, index, &lower, if big { 10.0 } else { 1.0 }, ctrl_held);
            glib::Propagation::Stop
        }
        _ => glib::Propagation::Proceed,
    }
}

fn nudge_selection(shared: &SharedInner, index: usize, direction: &str, step: f64, _ctrl: bool) {
    let mut inner = shared.borrow_mut();
    let Some(overlay) = &mut inner.overlay else { return };
    let Some(frame) = overlay.frames.get(index).cloned_frame_info() else { return };
    let (mut x, mut y, mut w, mut h) = match overlay.selection.filter(|_| overlay.selection_output == index) {
        Some(sel) => (sel.x as f64, sel.y as f64, sel.w as f64, sel.h as f64),
        None => {
            // Start a 160x100 logical selection at the pointer.
            let (px, py) = overlay.pointer;
            (px * frame.scale, py * frame.scale, 160.0 * frame.scale, 100.0 * frame.scale)
        }
    };
    let _ = (&mut x, &mut y, &mut w, &mut h);
    let pixel_step = (step * frame.scale).round().max(1.0);
    match direction {
        "left" => x -= if _ctrl && false { 0.0 } else { pixel_step },
        "right" => x += pixel_step,
        "up" => y -= pixel_step,
        "down" => y += pixel_step,
        _ => {}
    }
    // Shift+Arrow resizes (handled by caller passing big step is resize in
    // some tools; here arrows always move, Shift makes it coarse). Clamp.
    let bounds = PixelRect::new(0, 0, frame.width, frame.height);
    let sel = PixelRect::new(x as i32, y as i32, w as i32, h as i32);
    let clamped = sel.intersect(&bounds);
    if !clamped.is_degenerate() {
        overlay.selection = Some(clamped);
        overlay.selection_output = index;
    }
    let active = index;
    queue_area_draw(&mut inner, active);
    drop(inner);
    sync_confirm_bar(shared);
}

trait ClonedFrameInfo {
    fn cloned_frame_info(&self) -> Option<FrameInfo>;
}

#[derive(Clone, Copy)]
struct FrameInfo {
    width: i32,
    height: i32,
    scale: f64,
}

impl ClonedFrameInfo for Option<&OutputFrame> {
    fn cloned_frame_info(&self) -> Option<FrameInfo> {
        self.map(|f| FrameInfo {
            width: f.width,
            height: f.height,
            scale: f.scale,
        })
    }
}

impl ClonedFrameInfo for OutputFrame {
    fn cloned_frame_info(&self) -> Option<FrameInfo> {
        Some(FrameInfo {
            width: self.width,
            height: self.height,
            scale: self.scale,
        })
    }
}

// ---------------------------------------------------------------------------
// Overlay drawing
// ---------------------------------------------------------------------------

fn draw_overlay(
    shared: &SharedInner,
    index: usize,
    _widget: &gtk4::DrawingArea,
    cr: &cairo::Context,
    width: i32,
    height: i32,
) {
    let inner = shared.borrow();
    let Some(overlay) = &inner.overlay else { return };
    let Some(frame) = overlay.frames.get(index) else { return };
    let palette = &inner.palette;
    let (pr, pg, pb) = hex_rgb(if palette.primary.is_empty() { "#7c6cff" } else { &palette.primary });
    let w = f64::from(width.max(1));
    let h = f64::from(height.max(1));
    let scale_x = w / f64::from(frame.width.max(1));
    let scale_y = h / f64::from(frame.height.max(1));

    // Frozen frame.
    let _ = cr.save();
    cr.scale(scale_x, scale_y);
    cr.set_source_pixbuf(&frame.pixbuf, 0.0, 0.0);
    let _ = cr.paint();
    let _ = cr.restore();

    // Current selection in widget coords.
    let selection_widget: Option<Rect> = if let Some((begin, current)) = overlay.drag_begin.zip(overlay.drag_current) {
        let rect = Rect::from_drag(begin, current);
        (rect.w >= 1.0 && rect.h >= 1.0).then_some(rect)
    } else if overlay.selection_output == index {
        overlay.selection.map(|sel| {
            Rect::new(
                sel.x as f64 / frame.scale,
                sel.y as f64 / frame.scale,
                sel.w as f64 / frame.scale,
                sel.h as f64 / frame.scale,
            )
        })
    } else {
        None
    };

    // Dim scrim outside the selection (even-odd full minus hole).
    let _ = cr.save();
    cr.set_fill_rule(cairo::FillRule::EvenOdd);
    cr.rectangle(0.0, 0.0, w, h);
    if let Some(sel) = selection_widget {
        cr.rectangle(sel.x, sel.y, sel.w, sel.h);
    } else if overlay.mode == OverlayMode::Monitor {
        // No dim for monitor mode.
    } else if let Some(hover) = hover_rect(overlay) {
        cr.rectangle(hover.x, hover.y, hover.w, hover.h);
    }
    cr.set_source_rgba(0.0, 0.0, 0.0, 0.42);
    let _ = cr.fill();
    let _ = cr.restore();

    // Window hover highlight (spring-glided) when idle.
    if selection_widget.is_none()
        && overlay.drag_begin.is_none()
        && overlay.mode != OverlayMode::Monitor
        && let Some(hover) = hover_rect(overlay)
    {
        cr.set_source_rgba(pr, pg, pb, 0.16);
        cr.rectangle(hover.x, hover.y, hover.w, hover.h);
        let _ = cr.fill();
        cr.set_source_rgba(pr, pg, pb, 0.95);
        cr.set_line_width(2.0);
        cr.rectangle(hover.x, hover.y, hover.w, hover.h);
        let _ = cr.stroke();
    }
    if overlay.mode == OverlayMode::Monitor {
        cr.set_source_rgba(pr, pg, pb, 0.95);
        cr.set_line_width(2.0);
        cr.rectangle(1.0, 1.0, w - 2.0, h - 2.0);
        let _ = cr.stroke();
    }

    // Selection border, handles, dimension badge, shutter pulse.
    if let Some(sel) = selection_widget {
        cr.set_source_rgba(pr, pg, pb, 1.0);
        cr.set_line_width(if overlay.shutter { 3.0 } else { 1.5 });
        cr.rectangle(sel.x, sel.y, sel.w, sel.h);
        let _ = cr.stroke();
        if overlay.shutter {
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.85);
            cr.rectangle(sel.x + 2.0, sel.y + 2.0, sel.w - 4.0, sel.h - 4.0);
            cr.set_line_width(1.0);
            let _ = cr.stroke();
        }
        draw_handles(cr, sel, pr, pg, pb);
        let pixel_w = (sel.w * frame.scale).round() as i32;
        let pixel_h = (sel.h * frame.scale).round() as i32;
        draw_badge(cr, sel, &format!("{pixel_w} × {pixel_h}"), palette);
    }

    // Precision loupe while idle-hovering or actively dragging/resizing; hide
    // once a selection is settled so the confirm bar stays uncluttered.
    let show_loupe = overlay.has_pointer
        && !overlay.shutter
        && (overlay.selection.is_none()
            || overlay.drag_begin.is_some()
            || overlay.resize_handle.is_some());
    if show_loupe {
        draw_loupe(cr, frame, overlay.pointer, w, h, palette);
    }
    let _ = overlay.request;
}

fn hover_rect(overlay: &OverlayState) -> Option<Rect> {
    let springs = &overlay.springs;
    let rect = Rect::new(springs[0].value, springs[1].value, springs[2].value, springs[3].value);
    (rect.w >= 1.0 && rect.h >= 1.0).then_some(rect)
}

fn draw_handles(cr: &cairo::Context, sel: Rect, r: f64, g: f64, b: f64) {
    // Classic crisp corner brackets (resize two sides) + edge midpoint grips
    // (resize one side).
    let arm = (sel.w.min(sel.h) * 0.25).clamp(6.0, 14.0);
    let (x0, y0, x1, y1) = (sel.x, sel.y, sel.right(), sel.bottom());
    cr.set_line_cap(cairo::LineCap::Round);
    cr.set_line_join(cairo::LineJoin::Round);
    let stroke_brackets = |width: f64| {
        cr.set_line_width(width);
        // TL
        cr.move_to(x0, y0 + arm);
        cr.line_to(x0, y0);
        cr.line_to(x0 + arm, y0);
        // TR
        cr.move_to(x1 - arm, y0);
        cr.line_to(x1, y0);
        cr.line_to(x1, y0 + arm);
        // BR
        cr.move_to(x1, y1 - arm);
        cr.line_to(x1, y1);
        cr.line_to(x1 - arm, y1);
        // BL
        cr.move_to(x0 + arm, y1);
        cr.line_to(x0, y1);
        cr.line_to(x0, y1 - arm);
        // Edge midpoint pills
        let mx = (x0 + x1) / 2.0;
        let my = (y0 + y1) / 2.0;
        let eg = (arm * 0.65).max(5.0);
        if sel.w > 48.0 {
            cr.move_to(mx - eg, y0);
            cr.line_to(mx + eg, y0);
            cr.move_to(mx - eg, y1);
            cr.line_to(mx + eg, y1);
        }
        if sel.h > 48.0 {
            cr.move_to(x0, my - eg);
            cr.line_to(x0, my + eg);
            cr.move_to(x1, my - eg);
            cr.line_to(x1, my + eg);
        }
        let _ = cr.stroke();
    };
    // Subtle halo underneath so handles stay readable on any screenshot.
    cr.set_source_rgba(0.0, 0.0, 0.0, 0.45);
    stroke_brackets(5.0);
    cr.set_source_rgba(1.0, 1.0, 1.0, 0.96);
    stroke_brackets(3.0);
    cr.set_source_rgba(r, g, b, 1.0);
    stroke_brackets(1.6);
}

fn draw_badge(cr: &cairo::Context, sel: Rect, text: &str, palette: &Palette) {
    let layout = pangocairo::functions::create_layout(cr);
    let mut desc = pango::FontDescription::from_string("Sans");
    desc.set_weight(pango::Weight::Bold);
    desc.set_absolute_size(12.0 * f64::from(pango::SCALE));
    layout.set_font_description(Some(&desc));
    layout.set_text(text);
    let (ink, _) = layout.pixel_extents();
    let pad_x = 10.0;
    let pad_y = 5.0;
    let bw = f64::from(ink.width()) + pad_x * 2.0;
    let bh = f64::from(ink.height()) + pad_y * 2.0;
    let bx = (sel.x + sel.w - bw).max(0.0);
    let by = if sel.y - bh - 8.0 >= 0.0 { sel.y - bh - 8.0 } else { sel.y + sel.h + 8.0 };
    rounded_rect_path(cr, bx, by, bw, bh, 999.0);
    let (sr, sg, sb) = hex_rgb(&palette.surface);
    cr.set_source_rgba(sr, sg, sb, 0.92);
    let _ = cr.fill();
    let (fr, fg_, fb) = hex_rgb(&palette.fg);
    cr.set_source_rgba(fr, fg_, fb, 1.0);
    cr.move_to(bx + pad_x - f64::from(ink.x()), by + pad_y - f64::from(ink.y()));
    pangocairo::functions::show_layout(cr, &layout);
}

fn draw_loupe(cr: &cairo::Context, frame: &OutputFrame, pointer: (f64, f64), w: f64, h: f64, palette: &Palette) {
    // 9x9 physical pixels magnified ~11x in a 108px box.
    let (img_x, img_y) = ((pointer.0 * frame.scale) as i32, (pointer.1 * frame.scale) as i32);
    let half = 4;
    let box_px = 108.0;
    let mag = box_px / 9.0;
    let mut lx = pointer.0 + 18.0;
    let mut ly = pointer.1 + 18.0;
    if lx + box_px > w - 4.0 {
        lx = (pointer.0 - box_px - 18.0).max(4.0);
    }
    if ly + box_px > h - 4.0 {
        ly = (pointer.1 - box_px - 18.0).max(4.0);
    }
    let _ = cr.save();
    rounded_rect_path(cr, lx, ly, box_px, box_px, 12.0);
    cr.clip();
    cr.set_source_rgba(0.0, 0.0, 0.0, 0.85);
    let _ = cr.paint();
    // Nearest-neighbour zoom: paint each source pixel as a filled rect.
    let bytes = frame.pixbuf.read_pixel_bytes();
    let raw = bytes.as_ref();
    let rowstride = frame.pixbuf.rowstride() as usize;
    let has_alpha = frame.pixbuf.has_alpha();
    for dy in -half..=half {
        for dx in -half..=half {
            let px = img_x + dx;
            let py = img_y + dy;
            if px < 0 || py < 0 || px >= frame.width || py >= frame.height {
                continue;
            }
            let index = py as usize * rowstride + px as usize * 4;
            let (r, g, b) = if has_alpha {
                (raw[index], raw[index + 1], raw[index + 2])
            } else {
                (raw[index], raw[index + 1], raw[index + 2])
            };
            cr.set_source_rgb(f64::from(r) / 255.0, f64::from(g) / 255.0, f64::from(b) / 255.0);
            let cell_x = lx + (f64::from(dx + half)) * mag;
            let cell_y = ly + (f64::from(dy + half)) * mag;
            cr.rectangle(cell_x, cell_y, mag + 0.5, mag + 0.5);
            let _ = cr.fill();
        }
    }
    // Centre crosshair.
    cr.set_source_rgba(1.0, 1.0, 1.0, 0.9);
    cr.set_line_width(1.0);
    let cx = lx + box_px / 2.0;
    let cy = ly + box_px / 2.0;
    cr.move_to(cx - 7.0, cy);
    cr.line_to(cx + 7.0, cy);
    let _ = cr.stroke();
    cr.move_to(cx, cy - 7.0);
    cr.line_to(cx, cy + 7.0);
    let _ = cr.stroke();
    let _ = cr.restore();
    // Border + readout pill.
    rounded_rect_path(cr, lx, ly, box_px, box_px, 12.0);
    let (r, g, b) = hex_rgb(&palette.primary);
    cr.set_source_rgba(r, g, b, 0.9);
    cr.set_line_width(1.5);
    let _ = cr.stroke();
    let (hex, label) = pixel_readout(frame, img_x, img_y);
    let text = format!("{label}  {hex}");
    let layout = pangocairo::functions::create_layout(cr);
    let mut desc = pango::FontDescription::from_string("Monospace Bold");
    desc.set_absolute_size(10.0 * f64::from(pango::SCALE));
    layout.set_font_description(Some(&desc));
    layout.set_text(&text);
    let (ink, _) = layout.pixel_extents();
    let bw = f64::from(ink.width()) + 16.0;
    let bh = f64::from(ink.height()) + 8.0;
    let bx = lx + box_px - bw;
    let by = ly + box_px + 6.0;
    if by + bh <= h {
        rounded_rect_path(cr, bx, by, bw, bh, 999.0);
        let (sr, sg, sb) = hex_rgb(&palette.surface);
        cr.set_source_rgba(sr, sg, sb, 0.92);
        let _ = cr.fill();
        let (fr, fg_, fb) = hex_rgb(&palette.fg);
        cr.set_source_rgba(fr, fg_, fb, 1.0);
        cr.move_to(bx + 8.0 - f64::from(ink.x()), by + 4.0 - f64::from(ink.y()));
        pangocairo::functions::show_layout(cr, &layout);
    }
}

fn pixel_readout(frame: &OutputFrame, x: i32, y: i32) -> (String, String) {
    if x < 0 || y < 0 || x >= frame.width || y >= frame.height {
        return ("#000000".to_string(), "0, 0".to_string());
    }
    let bytes = frame.pixbuf.read_pixel_bytes();
    let raw = bytes.as_ref();
    let index = y as usize * frame.pixbuf.rowstride() as usize + x as usize * 4;
    let (r, g, b) = (raw[index], raw[index + 1], raw[index + 2]);
    (format!("#{r:02X}{g:02X}{b:02X}"), format!("{x}, {y}"))
}

pub fn rounded_rect_path(cr: &cairo::Context, x: f64, y: f64, w: f64, h: f64, radius: f64) {
    let r = radius.min(w / 2.0).min(h / 2.0).max(0.0);
    cr.move_to(x + r, y);
    cr.line_to(x + w - r, y);
    cr.arc(x + w - r, y + r, r, -std::f64::consts::FRAC_PI_2, 0.0);
    cr.line_to(x + w, y + h - r);
    cr.arc(x + w - r, y + h - r, r, 0.0, std::f64::consts::FRAC_PI_2);
    cr.line_to(x + r, y + h);
    cr.arc(x + r, y + h - r, r, std::f64::consts::FRAC_PI_2, std::f64::consts::PI);
    cr.line_to(x, y + r);
    cr.arc(x + r, y + r, r, std::f64::consts::PI, 3.0 * std::f64::consts::FRAC_PI_2);
    cr.close_path();
}

// ---------------------------------------------------------------------------
// Overlay lifecycle helpers
// ---------------------------------------------------------------------------

fn close_overlay(shared: &SharedInner) {
    let (windows, poll_source) = {
        let mut inner = shared.borrow_mut();
        let Some(mut overlay) = inner.overlay.take() else {
            if inner.phase == Phase::Overlay {
                inner.phase = Phase::Idle;
            }
            return;
        };
        let poll_source = overlay.poll_source.take();
        overlay.motion_policies.clear();
        let windows = overlay.windows.drain(..).collect::<Vec<_>>();
        if inner.phase == Phase::Overlay {
            inner.phase = Phase::Idle;
        }
        drop(overlay);
        (windows, poll_source)
    };
    if let Some(id) = poll_source {
        remove_source(id);
    }
    for window in windows {
        window.close();
    }
}

fn cancel_session(shared: &SharedInner) {
    let phase = shared.borrow().phase;
    match phase {
        Phase::Overlay => close_overlay(shared),
        Phase::Countdown => cancel_countdown(shared),
        Phase::Card => close_card(shared),
        Phase::Editor => {
            shared.borrow_mut().phase = Phase::Idle;
        }
        Phase::Idle => {}
    }
    maybe_quit_loop(shared);
}

fn maybe_quit_loop(shared: &SharedInner) {
    let (phase, open_editors, main_loop) = {
        let inner = shared.borrow();
        (inner.phase, inner.open_editors, inner.main_loop.clone())
    };
    if phase == Phase::Idle
        && open_editors == 0
        && let Some(main_loop) = main_loop
    {
        main_loop.quit();
    }
}

fn start_cancel_polling(shared: &SharedInner) {
    if !shared.borrow().standalone {
        return;
    }
    let ctrl = Rc::clone(shared);
    let id = glib::timeout_add_local(Duration::from_millis(CANCEL_POLL_MS), move || {
        let runtime_dir = ctrl.borrow().paths.runtime_dir.clone();
        let cancel_path = runtime_dir.join("kanso-screenshot.cancel");
        if cancel_path.exists() {
            let _ = std::fs::remove_file(&cancel_path);
            cancel_session(&ctrl);
            return glib::ControlFlow::Break;
        }
        match ctrl.borrow().phase {
            Phase::Overlay | Phase::Countdown => glib::ControlFlow::Continue,
            _ => glib::ControlFlow::Break,
        }
    });
    // Countdown cancellation is handled inside tick_countdown itself.
    let mut inner = shared.borrow_mut();
    if let Some(overlay) = &mut inner.overlay {
        if let Some(previous) = overlay.poll_source.replace(id) {
            remove_source(previous);
        }
    } else {
        remove_source(id);
    }
}

// ---------------------------------------------------------------------------
// Delayed capture countdown
// ---------------------------------------------------------------------------

fn begin_countdown_from_overlay(shared: &SharedInner, index: usize, pixel_rect: Option<PixelRect>) {
    let (request, delay) = {
        let inner = shared.borrow();
        let Some(overlay) = &inner.overlay else { return };
        let mut request = overlay.request.clone();
        request.delay_secs = overlay.delay_secs;
        (request, overlay.delay_secs)
    };
    let _ = delay;
    close_overlay(shared);
    begin_countdown(shared, request, pixel_rect.map(|r| (index, r)));
}

fn begin_countdown(
    shared: &SharedInner,
    request: ScreenshotRequest,
    preselected: Option<(usize, PixelRect)>,
) {
    let mut countdown = Countdown::new();
    countdown.start(request.delay_secs);
    let display = countdown.display_secs().to_string();
    let (window, label) = {
        let monitor = gdk_monitors().into_iter().next();
        let config = LayerConfig::screenshot_countdown();
        let inner = shared.borrow();
        let window = make_window(&inner, "Screenshot in", monitor.as_ref(), &config);
        let box_widget = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
        box_widget.add_css_class("kanso-shot-countdown");
        box_widget.set_margin_start(10);
        box_widget.set_margin_end(10);
        box_widget.set_margin_top(6);
        box_widget.set_margin_bottom(6);
        let icon = gtk4::Label::new(Some("◷"));
        let label = gtk4::Label::new(Some(&display));
        label.add_css_class("title-2");
        box_widget.append(&icon);
        box_widget.append(&label);
        window.set_child(Some(&box_widget));
        // Click-through: empty input region once realized.
        let win_clone = window.clone();
        window.connect_map(move |_| layer::clear_input_region(&win_clone));
        window.present();
        (window, label)
    };
    {
        let mut inner = shared.borrow_mut();
        inner.phase = Phase::Countdown;
        inner.countdown = Some(CountdownState {
            countdown,
            request,
            preselected,
            window: Some(window),
            label: Some(label),
            timer: None,
            last_tick: Instant::now(),
            standalone: inner.standalone,
        });
    }
    let ctrl = Rc::clone(shared);
    let id = glib::timeout_add_local(Duration::from_millis(100), move || {
        tick_countdown(&ctrl)
    });
    {
        let mut inner = shared.borrow_mut();
        if let Some(state) = &mut inner.countdown {
            state.timer = Some(id);
        }
    }
    start_cancel_polling(shared);
}

fn tick_countdown(shared: &SharedInner) -> glib::ControlFlow {
    let cancel_path = shared
        .borrow()
        .paths
        .runtime_dir
        .join("kanso-screenshot.cancel");
    let (done, label_text, cancel_requested) = {
        let mut inner = shared.borrow_mut();
        let Some(state) = &mut inner.countdown else {
            return glib::ControlFlow::Break;
        };
        let now = Instant::now();
        let elapsed = now.duration_since(state.last_tick).as_millis() as u64;
        state.last_tick = now;
        let status = state.countdown.advance(elapsed);
        let cancel = state.standalone && cancel_path.exists();
        if cancel {
            let _ = std::fs::remove_file(&cancel_path);
        }
        (
            status == crate::state::screenshot::CountdownState::Done,
            state.countdown.display_secs().to_string(),
            cancel,
        )
    };
    if cancel_requested {
        cancel_countdown(shared);
        return glib::ControlFlow::Break;
    }
    if done {
        finish_countdown(shared);
        return glib::ControlFlow::Break;
    }
    if let Some(label) = shared.borrow().countdown.as_ref().and_then(|s| s.label.clone()) {
        label.set_text(&label_text);
    }
    glib::ControlFlow::Continue
}

fn finish_countdown(shared: &SharedInner) {
    let (request, preselected, window) = {
        let mut inner = shared.borrow_mut();
        inner.phase = Phase::Idle;
        let Some(mut state) = inner.countdown.take() else { return };
        if let Some(id) = state.timer.take() {
            remove_source(id);
        }
        let window = state.window.take();
        let preselected = state.preselected.take();
        (state.request, preselected, window)
    };
    if let Some(window) = window {
        window.close();
    }
    // Let the compositor commit the HUD removal before capturing so the
    // countdown never appears in the frame.
    let ctrl = Rc::clone(shared);
    glib::timeout_add_local_once(Duration::from_millis(COUNTDOWN_SETTLE_MS), move || {
        after_countdown_capture(&ctrl, request, preselected);
    });
}

fn after_countdown_capture(
    shared: &SharedInner,
    mut request: ScreenshotRequest,
    preselected: Option<(usize, PixelRect)>,
) {
    let captured = match capture_frames(shared, None) {
        Ok(captured) => captured,
        Err(error) => {
            eprintln!("Delayed screenshot failed: {error}");
            notify("Screenshot failed", &error, None);
            maybe_quit_loop(shared);
            return;
        }
    };
    request.delay_secs = 0;
    if let Some((index, rect)) = preselected
        && let Some(frame) = captured.frames.get(index)
    {
        let pixbuf = crop_pixbuf(frame, rect);
        let full = PixelRect::new(0, 0, pixbuf.width(), pixbuf.height());
        finish_capture(shared, pixbuf, full, request);
        return;
    }
    if request.mode == CaptureMode::Monitor {
        let frame = &captured.frames[captured.active];
        let pixbuf = frame.pixbuf.clone();
        let full = PixelRect::new(0, 0, frame.width, frame.height);
        finish_capture(shared, pixbuf, full, request);
        return;
    }
    // Delayed freeze-and-select on the fresh frame.
    show_overlay(shared, captured, request);
}

fn cancel_countdown(shared: &SharedInner) {
    let (window, timer) = {
        let mut inner = shared.borrow_mut();
        let taken = inner.countdown.take().map(|mut state| {
            let timer = state.timer.take();
            let window = state.window.take();
            (window, timer)
        });
        inner.phase = Phase::Idle;
        taken.unwrap_or((None, None))
    };
    if let Some(id) = timer {
        remove_source(id);
    }
    if let Some(window) = window {
        window.close();
    }
    maybe_quit_loop(shared);
}

// ---------------------------------------------------------------------------
// Capture finishing + preview card
// ---------------------------------------------------------------------------

pub fn finish_capture(
    shared: &SharedInner,
    pixbuf: gdk_pixbuf::Pixbuf,
    _full: PixelRect,
    request: ScreenshotRequest,
) {
    let png = match encode_png(&pixbuf) {
        Ok(png) => png,
        Err(error) => {
            eprintln!("Screenshot encode failed: {error}");
            notify("Screenshot failed", &error, None);
            maybe_quit_loop(shared);
            return;
        }
    };
    match request.action {
        CaptureAction::Stdout => {
            let mut stdout = std::io::stdout().lock();
            let _ = stdout.write_all(&png);
            let _ = stdout.flush();
            let mut inner = shared.borrow_mut();
            inner.phase = Phase::Idle;
            drop(inner);
            maybe_quit_loop(shared);
        }
        CaptureAction::Copy => {
            let ok = copy_png_to_clipboard(&png);
            notify(
                if ok { "Copied to clipboard" } else { "Copy failed" },
                if ok { "The capture is in the clipboard." } else { "Could not write image to clipboard." },
                None,
            );
            show_card(
                shared,
                pixbuf,
                png,
                if ok { "Copied to clipboard" } else { "Copy failed" },
                None,
            );
        }
        CaptureAction::Capture => {
            let home = shared.borrow().paths.home_dir.clone();
            let dir = screenshots_dir(&home);
            match save_bytes_atomic(&dir, &timestamp_now(), &png) {
                Ok(path) => {
                    let _ = copy_png_to_clipboard(&png);
                    let pretty = pretty_saved_path(&path, &home);
                    notify("Saved screenshot", &format!("Saved to {pretty}"), Some(&path));
                    show_card(shared, pixbuf, png, &format!("Saved to {pretty}"), Some(path));
                }
                Err(error) => {
                    eprintln!("Screenshot save failed: {error}");
                    notify("Screenshot failed", &error.to_string(), None);
                    let _ = copy_png_to_clipboard(&png);
                    show_card(shared, pixbuf, png, "Copied to clipboard (save failed)", None);
                }
            }
        }
        CaptureAction::Annotate => {
            crate::ui::screenshot_editor::open_editor(shared, pixbuf, true);
        }
    }
}

fn pixbuf_to_texture(pixbuf: &gdk_pixbuf::Pixbuf) -> gdk4::MemoryTexture {
    let (rgba, w, h) = pixbuf_to_rgba(pixbuf);
    gdk4::MemoryTexture::new(
        w.max(1),
        h.max(1),
        gdk4::MemoryFormat::R8g8b8a8,
        &glib::Bytes::from(&rgba),
        (w.max(1) * 4) as usize,
    )
}

fn show_card(
    shared: &SharedInner,
    pixbuf: gdk_pixbuf::Pixbuf,
    png: Vec<u8>,
    status: &str,
    saved_path: Option<PathBuf>,
) {
    close_card(shared);
    ensure_css(shared);
    let monitor = gdk_monitors().into_iter().next();
    let config = LayerConfig::screenshot_card();
    let window = {
        let inner = shared.borrow();
        make_window(&inner, "Screenshot", monitor.as_ref(), &config)
    };
    maybe_attach_material(shared, &window);

    // Outer transparent shadow-safe wrapper: keeps the card's drop shadow
    // completely inside the layer surface so it never clips into a blocky box.
    let shell = gtk4::Box::new(gtk4::Orientation::Vertical, 0);
    shell.set_margin_start(20);
    shell.set_margin_end(20);
    shell.set_margin_top(16);
    shell.set_margin_bottom(22);

    let root = gtk4::Box::new(gtk4::Orientation::Horizontal, 16);
    root.add_css_class("kanso-shot-card");

    // Thumbnail (~30% larger than original 176x118 -> 230x154) with clean rounded frame.
    let texture_pixbuf = thumbnail_pixbuf(&pixbuf, 236, 158);
    let thumb_frame = gtk4::Box::new(gtk4::Orientation::Vertical, 0);
    thumb_frame.add_css_class("kanso-shot-card-thumb");
    thumb_frame.set_overflow(gtk4::Overflow::Hidden);
    thumb_frame.set_valign(gtk4::Align::Center);
    let picture = gtk4::Picture::new();
    picture.set_paintable(Some(&pixbuf_to_texture(&texture_pixbuf)));
    picture.set_content_fit(gtk4::ContentFit::Contain);
    picture.set_size_request(texture_pixbuf.width().max(80), texture_pixbuf.height().max(54));
    picture.set_can_shrink(true);
    thumb_frame.append(&picture);
    root.append(&thumb_frame);

    let right_col = gtk4::Box::new(gtk4::Orientation::Vertical, 12);
    right_col.set_valign(gtk4::Align::Fill);
    right_col.set_hexpand(true);

    // Header row: status + dims on left, generous margin before close button.
    let header = gtk4::Box::new(gtk4::Orientation::Horizontal, 18);
    let meta = gtk4::Box::new(gtk4::Orientation::Vertical, 3);
    meta.set_hexpand(true);
    let status_label = gtk4::Label::new(Some(status));
    status_label.set_halign(gtk4::Align::Start);
    status_label.set_ellipsize(pango::EllipsizeMode::Middle);
    status_label.set_max_width_chars(30);
    status_label.set_tooltip_text(Some(status));
    status_label.add_css_class("heading");
    let dims_label = gtk4::Label::new(Some(&format!("{} × {} px", pixbuf.width(), pixbuf.height())));
    dims_label.set_halign(gtk4::Align::Start);
    dims_label.add_css_class("dim-label");
    meta.append(&status_label);
    meta.append(&dims_label);
    header.append(&meta);

    let close_shared = Rc::clone(shared);
    let close_button = icon_button(ShotIcon::Close, 15, "Dismiss (Esc)");
    close_button.add_css_class("kanso-shot-icon-btn");
    close_button.set_valign(gtk4::Align::Start);
    close_button.set_margin_start(8);
    close_button.connect_clicked(move |_| close_card(&close_shared));
    header.append(&close_button);
    right_col.append(&header);

    let spacer = gtk4::Box::new(gtk4::Orientation::Vertical, 0);
    spacer.set_vexpand(true);
    right_col.append(&spacer);

    // Clean icon-only action row (no duplicate Aa, no Reveal clutter).
    let actions = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
    actions.set_halign(gtk4::Align::Start);

    let open_editor_for_card = Rc::clone(shared);
    let edit_button = icon_button(ShotIcon::Edit, 18, "Open editor & Live Text (E)");
    edit_button.add_css_class("kanso-shot-icon-btn");
    edit_button.add_css_class("primary");
    edit_button.set_size_request(40, 36);
    edit_button.connect_clicked(move |_| {
        let pixbuf = open_editor_for_card.borrow().card.as_ref().map(|c| c.pixbuf.clone());
        let saved = open_editor_for_card.borrow().card.as_ref().and_then(|c| c.saved_path.clone());
        close_card(&open_editor_for_card);
        if let Some(pixbuf) = pixbuf {
            crate::ui::screenshot_editor::open_editor_with_path(&open_editor_for_card, pixbuf, saved);
        }
    });

    let save_shared = Rc::clone(shared);
    let save_button = icon_button(ShotIcon::Save, 18, "Save PNG (S)");
    save_button.add_css_class("kanso-shot-icon-btn");
    save_button.add_css_class("subtle-btn");
    save_button.set_size_request(40, 36);
    save_button.connect_clicked(move |_| {
        save_card_copy(&save_shared);
    });

    let copy_shared = Rc::clone(shared);
    let copy_button = icon_button(ShotIcon::Copy, 18, "Copy image to clipboard (C)");
    copy_button.add_css_class("kanso-shot-icon-btn");
    copy_button.add_css_class("subtle-btn");
    copy_button.set_size_request(40, 36);
    copy_button.connect_clicked(move |_| {
        let png = copy_shared.borrow().card.as_ref().map(|c| c.png.clone());
        if let Some(png) = png {
            let ok = copy_png_to_clipboard(&png);
            set_card_status(&copy_shared, if ok { "Copied to clipboard" } else { "Copy failed" });
        }
    });

    let folder_shared = Rc::clone(shared);
    let open_folder_button = icon_button(ShotIcon::Folder, 18, "Open folder in file manager (O)");
    open_folder_button.add_css_class("kanso-shot-icon-btn");
    open_folder_button.add_css_class("subtle-btn");
    open_folder_button.set_size_request(40, 36);
    open_folder_button.set_visible(saved_path.is_some());
    open_folder_button.connect_clicked(move |_| {
        open_card_saved_folder(&folder_shared);
    });

    actions.append(&edit_button);
    actions.append(&save_button);
    actions.append(&copy_button);
    actions.append(&open_folder_button);
    right_col.append(&actions);

    root.append(&right_col);
    shell.append(&root);
    window.set_child(Some(&shell));

    // Hover pauses the countdown; leaving resumes the remainder.
    let motion = gtk4::EventControllerMotion::new();
    {
        let ctrl = Rc::clone(shared);
        motion.connect_enter(move |_, _, _| {
            let mut inner = ctrl.borrow_mut();
            if let Some(card) = &mut inner.card {
                card.hovered = true;
                card.last_tick = Instant::now();
            }
        });
    }
    {
        let ctrl = Rc::clone(shared);
        motion.connect_leave(move |_| {
            let mut inner = ctrl.borrow_mut();
            if let Some(card) = &mut inner.card {
                card.hovered = false;
                card.last_tick = Instant::now();
            }
        });
    }
    root.add_controller(motion);

    // Keyboard escalation while the card surface holds focus (after click).
    let keys = gtk4::EventControllerKey::new();
    {
        let ctrl = Rc::clone(shared);
        keys.connect_key_pressed(move |_, key, _code, _state| {
            let name = key.name().map(|n| n.to_string()).unwrap_or_default().to_ascii_lowercase();
            match name.as_str() {
                "escape" => {
                    close_card(&ctrl);
                    glib::Propagation::Stop
                }
                "e" | "t" => {
                    let pixbuf = ctrl.borrow().card.as_ref().map(|c| c.pixbuf.clone());
                    let saved = ctrl.borrow().card.as_ref().and_then(|c| c.saved_path.clone());
                    close_card(&ctrl);
                    if let Some(pixbuf) = pixbuf {
                        crate::ui::screenshot_editor::open_editor_with_path(&ctrl, pixbuf, saved);
                    }
                    glib::Propagation::Stop
                }
                "s" => {
                    save_card_copy(&ctrl);
                    glib::Propagation::Stop
                }
                "c" => {
                    let png = ctrl.borrow().card.as_ref().map(|c| c.png.clone());
                    if let Some(png) = png {
                        let ok = copy_png_to_clipboard(&png);
                        set_card_status(&ctrl, if ok { "Copied to clipboard" } else { "Copy failed" });
                    }
                    glib::Propagation::Stop
                }
                "o" => {
                    open_card_saved_folder(&ctrl);
                    glib::Propagation::Stop
                }
                _ => glib::Propagation::Proceed,
            }
        });
    }
    window.add_controller(keys);

    window.present();
    let card_policy = crate::ui::motion::bind_reduced_motion_class(&window, "reduced-motion");
    let slide_source = start_card_slide(shared, &window);

    {
        let mut inner = shared.borrow_mut();
        inner.phase = Phase::Card;
        inner.card = Some(CardState {
            pixbuf,
            png,
            status: status.to_string(),
            saved_path,
            window: Some(window),
            status_label: Some(status_label.clone()),
            open_folder_button: Some(open_folder_button),
            timer: None,
            remaining_ms: CARD_DISMISS_MS,
            hovered: false,
            last_tick: Instant::now(),
            policies: vec![card_policy],
            slide_source,
        });
    }
    let ctrl = Rc::clone(shared);
    let id = glib::timeout_add_local(Duration::from_millis(100), move || {
        tick_card(&ctrl)
    });
    {
        let mut inner = shared.borrow_mut();
        if let Some(card) = &mut inner.card {
            card.timer = Some(id);
        }
    }
}

/// Slide the preview card up into place (bottom margin 0 -> 16) unless
/// reduced motion is active; returns the timeout source to cancel on close.
fn start_card_slide(shared: &SharedInner, window: &gtk4::Window) -> Option<SourceId> {
    use gtk4_layer_shell::LayerShell as _;
    let animations = shared.borrow().overlay.as_ref().is_none() && crate::ui::motion::default_animations_enabled();
    if !animations {
        return None;
    }
    window.set_margin(gtk4_layer_shell::Edge::Bottom, -160);
    let win = window.clone();
    let started = Instant::now();
    const SLIDE_MS: u128 = 180;
    Some(glib::timeout_add_local(Duration::from_millis(16), move || {
        let elapsed = started.elapsed().as_millis();
        let t = (elapsed as f64 / SLIDE_MS as f64).min(1.0);
        let eased = 1.0 - (1.0 - t).powi(3);
        let margin = (-160.0 + 176.0 * eased).round() as i32;
        win.set_margin(gtk4_layer_shell::Edge::Bottom, margin.min(16));
        if t >= 1.0 {
            glib::ControlFlow::Break
        } else {
            glib::ControlFlow::Continue
        }
    }))
}

fn thumbnail_pixbuf(source: &gdk_pixbuf::Pixbuf, max_w: i32, max_h: i32) -> gdk_pixbuf::Pixbuf {
    let (w, h) = (source.width().max(1), source.height().max(1));
    let scale = (f64::from(max_w) / f64::from(w)).min(f64::from(max_h) / f64::from(h)).min(1.0);
    if scale >= 1.0 {
        return source.clone();
    }
    let tw = (f64::from(w) * scale).round().max(1.0) as i32;
    let th = (f64::from(h) * scale).round().max(1.0) as i32;
    source.scale_simple(tw, th, gdk_pixbuf::InterpType::Bilinear).unwrap_or_else(|| source.clone())
}

fn tick_card(shared: &SharedInner) -> glib::ControlFlow {
    let expired = {
        let mut inner = shared.borrow_mut();
        let Some(card) = &mut inner.card else {
            return glib::ControlFlow::Break;
        };
        if card.hovered {
            card.last_tick = Instant::now();
            false
        } else {
            let now = Instant::now();
            let elapsed = now.duration_since(card.last_tick).as_millis() as u64;
            card.last_tick = now;
            card.remaining_ms = card.remaining_ms.saturating_sub(elapsed);
            card.remaining_ms == 0
        }
    };
    if expired {
        close_card(shared);
        return glib::ControlFlow::Break;
    }
    glib::ControlFlow::Continue
}

pub fn close_card(shared: &SharedInner) {
    let (window, timer, slide_source) = {
        let mut inner = shared.borrow_mut();
        let taken = inner.card.take().map(|mut card| {
            let timer = card.timer.take();
            let slide_source = card.slide_source.take();
            card.policies.clear();
            let window = card.window.take();
            (window, timer, slide_source)
        });
        if inner.phase == Phase::Card {
            inner.phase = Phase::Idle;
        }
        taken.unwrap_or((None, None, None))
    };
    if let Some(id) = timer {
        remove_source(id);
    }
    if let Some(id) = slide_source {
        remove_source(id);
    }
    if let Some(window) = window {
        window.close();
    }
    maybe_quit_loop(shared);
}

fn set_card_status(shared: &SharedInner, status: &str) {
    let mut inner = shared.borrow_mut();
    if let Some(card) = &mut inner.card {
        card.status = status.to_string();
        if let Some(label) = &card.status_label {
            label.set_text(status);
            label.set_tooltip_text(Some(status));
        }
    }
}

fn is_terminal_app_id(id: &str) -> bool {
    let lower = id.to_ascii_lowercase();
    let stem = lower.strip_suffix(".desktop").unwrap_or(&lower);
    matches!(
        stem,
        "kitty"
            | "kitty-open"
            | "alacritty"
            | "foot"
            | "footclient"
            | "wezterm"
            | "org.wezfurlong.wezterm"
            | "ghostty"
            | "com.mitchellh.ghostty"
            | "konsole"
            | "org.kde.konsole"
            | "gnome-terminal"
            | "org.gnome.terminal"
            | "xterm"
            | "urxvt"
    )
}

fn spawn_detached(program: &str, args: &[&std::ffi::OsStr]) -> bool {
    std::process::Command::new(program)
        .args(args)
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .spawn()
        .is_ok()
}

fn open_card_saved_folder(shared: &SharedInner) {
    let (saved_path, dir) = {
        let inner = shared.borrow();
        let Some(card) = &inner.card else { return };
        let Some(path) = card.saved_path.clone() else { return };
        let dir = path
            .parent()
            .map(PathBuf::from)
            .unwrap_or_else(|| screenshots_dir(&inner.paths.home_dir));
        (path, dir)
    };
    let mut launched = false;
    // Honor a graphical default file manager for `inode/directory` (ignoring
    // terminal handlers like `kitty-open.desktop` that Arch/kitty often claim).
    if let Some(app) = gtk4::gio::AppInfo::default_for_type("inode/directory", false) {
        let app_id = app.id().map(|s| s.to_string()).unwrap_or_default();
        if !is_terminal_app_id(&app_id) {
            if app_id.to_ascii_lowercase().contains("dolphin") {
                launched = spawn_detached(
                    "dolphin",
                    &[std::ffi::OsStr::new("--select"), saved_path.as_os_str()],
                );
            }
            if !launched
                && let Ok(uri) = glib::filename_to_uri(&dir, None)
            {
                launched = app
                    .launch_uris(&[uri.as_str()], gtk4::gio::AppLaunchContext::NONE)
                    .is_ok();
            }
        }
    }
    if !launched {
        // Kanso OS ships Dolphin as the default graphical file manager; fall
        // back through common graphical file managers before `xdg-open`.
        for (bin, select_flag) in [
            ("dolphin", Some("--select")),
            ("nautilus", Some("--select")),
            ("thunar", None),
            ("nemo", None),
            ("pcmanfm", None),
        ] {
            launched = match select_flag {
                Some(flag) => spawn_detached(
                    bin,
                    &[std::ffi::OsStr::new(flag), saved_path.as_os_str()],
                ),
                None => spawn_detached(bin, &[dir.as_os_str()]),
            };
            if launched {
                break;
            }
        }
    }
    if !launched {
        let _ = spawn_detached("xdg-open", &[dir.as_os_str()]);
    }
    close_card(shared);
}

fn save_card_copy(shared: &SharedInner) {
    let (png, existing, home) = {
        let inner = shared.borrow();
        match &inner.card {
            Some(card) => (card.png.clone(), card.saved_path.clone(), inner.paths.home_dir.clone()),
            None => return,
        }
    };
    if let Some(path) = existing {
        let pretty = pretty_saved_path(&path, &home);
        set_card_status(shared, &format!("Saved to {pretty}"));
        let mut inner = shared.borrow_mut();
        if let Some(card) = &mut inner.card {
            if let Some(btn) = &card.open_folder_button {
                btn.set_visible(true);
            }
            card.remaining_ms = CARD_DISMISS_MS;
        }
        return;
    }
    let dir = screenshots_dir(&home);
    match save_bytes_atomic(&dir, &timestamp_now(), &png) {
        Ok(path) => {
            let pretty = pretty_saved_path(&path, &home);
            let status = format!("Saved to {pretty}");
            let mut inner = shared.borrow_mut();
            if let Some(card) = &mut inner.card {
                card.saved_path = Some(path);
                card.status = status.clone();
                card.remaining_ms = CARD_DISMISS_MS;
                if let Some(label) = &card.status_label {
                    label.set_text(&status);
                    label.set_tooltip_text(Some(&status));
                }
                if let Some(btn) = &card.open_folder_button {
                    btn.set_visible(true);
                }
            }
        }
        Err(error) => set_card_status(shared, &format!("Save failed: {error}")),
    }
}

// ---------------------------------------------------------------------------
// Standalone entry points
// ---------------------------------------------------------------------------

/// Dispatch a preset/parameterised screenshot request to the running shell
/// daemon via `gapplication action` (mirrors feedback dispatch). Returns
/// true when the daemon accepted the action.
pub fn dispatch_to_running_shell(request: &ScreenshotRequest) -> bool {
    let args: Vec<String> = if let Some(action) = request.preset_action() {
        vec!["action".into(), APP_ID.into(), action.into()]
    } else {
        let json = request.to_json();
        let Ok(variant) = serde_json::to_string(&json) else {
            return false;
        };
        vec!["action".into(), APP_ID.into(), "screenshot-request".into(), variant]
    };
    std::process::Command::new("gapplication")
        .args(&args)
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .status()
        .map(|s| s.success())
        .unwrap_or(false)
}

/// `kanso-shell --screenshot ...` standalone runner: singleton-guarded,
/// dispatches to the daemon when present, otherwise runs the UI in-process.
pub fn run_screenshot_standalone(request: ScreenshotRequest) -> i32 {
    let paths = RepoPaths::resolve();
    let palette = Palette::load_from_path(&paths.palette_file);
    let prefs = ShellPreferences::read_or_default(&paths.preferences_file).with_theme(&palette.theme);

    // Singleton lock for standalone sessions (daemon sessions are guarded by
    // the controller state machine). A second invocation toggles cancellation
    // via the cancel file and exits immediately.
    let lock_path = paths.runtime_dir.join("kanso-screenshot.lock");
    let lock_file = match std::fs::OpenOptions::new().create(true).write(true).open(&lock_path) {
        Ok(file) => file,
        Err(error) => {
            eprintln!("Screenshot lock unavailable: {error}");
            return 1;
        }
    };
    {
        use std::os::unix::io::AsRawFd;
        let locked = unsafe { libc::flock(lock_file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) };
        if locked != 0 {
            let cancel_path = paths.runtime_dir.join("kanso-screenshot.cancel");
            let _ = std::fs::File::create(&cancel_path);
            return 0;
        }
    }

    if request.action != CaptureAction::Stdout && dispatch_to_running_shell(&request) {
        return 0;
    }

    if gtk4::init().is_err() {
        eprintln!("Screenshot could not start GTK");
        return 1;
    }
    if !gtk4_layer_shell::is_supported() {
        eprintln!("Screenshots require a Wayland compositor with layer-shell support");
        return 1;
    }
    let Some(display) = gdk4::Display::default() else {
        return 1;
    };
    crate::config::theme::register_icon_search_path(&display, &paths.assets_icons_dir);

    let hypr = Some(HyprlandClient::from_env(&paths.runtime_dir)).filter(|c| c.is_configured());
    let material = Rc::new(MaterialClient::new(paths.native_material_build_dir.clone()));
    let controller = ScreenshotController::new(
        paths.clone(),
        palette.clone(),
        prefs.style.clone(),
        prefs.translucent,
        hypr,
        Some(material),
        None,
    );
    controller.inner.borrow_mut().lock_file = Some(lock_file);
    let main_loop = glib::MainLoop::new(None, false);
    controller.set_standalone_loop(main_loop.clone());
    controller.start(request);
    if controller.inner.borrow().phase == Phase::Idle && controller.inner.borrow().exit_code != 0 {
        return controller.inner.borrow().exit_code;
    }
    main_loop.run();
    controller.inner.borrow().exit_code
}

/// Daemon-side action handler shared by `screenshot*` GApplication actions.
pub fn handle_daemon_action(shared: &SharedInner, request: ScreenshotRequest) {
    start_session(shared, request);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn preset_actions_match_hotkey_flows() {
        let region = ScreenshotRequest::default();
        assert_eq!(dispatch_preset(&region), Some("screenshot"));
        let monitor = ScreenshotRequest {
            mode: CaptureMode::Monitor,
            action: CaptureAction::Capture,
            delay_secs: 0,
        };
        assert_eq!(dispatch_preset(&monitor), Some("screenshot-monitor"));
    }

    fn dispatch_preset(request: &ScreenshotRequest) -> Option<&'static str> {
        request.preset_action()
    }

    #[test]
    fn thumbnail_never_upscales() {
        // Pure arithmetic mirror of thumbnail_pixbuf scaling.
        let scale = (176.0f64 / 4000.0).min(118.0 / 3000.0).min(1.0);
        assert!(scale < 1.0);
        let scale = (176.0f64 / 100.0).min(118.0 / 100.0).min(1.0);
        assert_eq!(scale, 1.0);
    }

    #[test]
    fn cancel_with_overlay_phase_does_not_panic_on_borrow() {
        // Regression: cancel_session matched on `shared.borrow().phase`,
        // keeping the scrutinee borrow alive across the arm so
        // close_overlay's borrow_mut panicked on re-trigger toggle-off.
        let controller = ScreenshotController::new(
            RepoPaths::resolve(),
            Palette::default(),
            "solid".to_string(),
            false,
            None,
            None,
            None,
        );
        controller.inner.borrow_mut().phase = Phase::Overlay;
        controller.cancel_active();
        assert_eq!(controller.phase(), Phase::Idle);

        controller.inner.borrow_mut().phase = Phase::Editor;
        controller.cancel_active();
        assert_eq!(controller.phase(), Phase::Idle);

        controller.inner.borrow_mut().phase = Phase::Countdown;
        controller.cancel_active();
        assert_eq!(controller.phase(), Phase::Idle);

        controller.inner.borrow_mut().phase = Phase::Card;
        controller.cancel_active();
        assert_eq!(controller.phase(), Phase::Idle);
    }

    #[test]
    fn encode_png_header_is_valid() {
        let pixels = vec![255u8, 0, 0, 255];
        let pixbuf = rgba_to_pixbuf(&pixels, 1, 1);
        let png = encode_png(&pixbuf).expect("encode");
        assert_eq!(&png[0..8], b"\x89PNG\r\n\x1a\n");
    }

    #[test]
    fn pretty_saved_path_shortens_home_prefix() {
        let home = std::path::Path::new("/var/tmp/test-user");
        let inside = std::path::Path::new("/var/tmp/test-user/Pictures/Screenshots/shot.png");
        let outside = std::path::Path::new("/tmp/shot.png");
        assert_eq!(pretty_saved_path(inside, home), "~/Pictures/Screenshots/shot.png");
        assert_eq!(pretty_saved_path(outside, home), "/tmp/shot.png");
    }

    #[test]
    fn cancel_overlay_preserves_independent_open_editors() {
        let controller = ScreenshotController::new(
            RepoPaths::resolve(),
            Palette::default(),
            "solid".to_string(),
            false,
            None,
            None,
            None,
        );
        {
            let mut inner = controller.inner.borrow_mut();
            inner.open_editors = 2;
            inner.phase = Phase::Overlay;
        }
        controller.cancel_active();
        assert_eq!(controller.phase(), Phase::Idle);
        assert_eq!(controller.inner.borrow().open_editors, 2);
    }

    #[test]
    fn terminal_app_ids_are_skipped_for_file_manager() {
        assert!(is_terminal_app_id("kitty-open.desktop"));
        assert!(is_terminal_app_id("kitty.desktop"));
        assert!(is_terminal_app_id("Alacritty.desktop"));
        assert!(!is_terminal_app_id("org.kde.dolphin.desktop"));
        assert!(!is_terminal_app_id("org.gnome.Nautilus.desktop"));
    }
}
