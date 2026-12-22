//! Animated Cairo companion orb (`CompanionOrb`), selectable cute avatars (`Mochi`, `Mug`, `Bot`),
//! wide-screen passive eye tracking, and streaming OpenClaw `glass-companion` popup.

use std::cell::{Cell, RefCell};
use std::f64::consts::{PI, TAU};
use std::fs::{self, OpenOptions};
use std::io::{BufRead, BufReader, Read, Write};
use std::os::unix::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::rc::{Rc, Weak};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, mpsc};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use gdk4::prelude::*;
use gtk4::prelude::*;
use gtk4_layer_shell::{Edge, KeyboardMode, LayerShell};
use serde::{Deserialize, Serialize};

use crate::config::preferences::CompanionPreferences;
use crate::config::theme::{Palette, luminance, parse_hex_rgb_f64};
use crate::platform::hyprland::HyprlandClient;
use crate::platform::launch::launch_async;
use crate::platform::layer::{
    LayerConfig, init_layer_window, position_popup, resolve_pointer_gdk_monitor,
};
use crate::platform::paths::RepoPaths;
use crate::state::openclaw::{
    GatewayHealth, MessageBlock, OpenClawConfig, PendingExecApproval, SlashCommand, StreamEvent,
    approval_db_stamp, derive_session_label, load_or_create_session, markdown_to_pango,
    parse_message_blocks, parse_slash_command, probe_health, read_pending_exec_approvals,
    reset_session, session_short_id, stream_chat,
};
use crate::ui::motion::{MotionPolicy, Spring, SpringKind, default_animations_enabled};
use crate::ui::popup::PopupManager;

pub const ORB_WIDTH: i32 = 60;
pub const ORB_HEIGHT: i32 = 38;
pub const PANEL_AVATAR_SIZE: i32 = 100;
pub const POPUP_CARD_WIDTH: i32 = 620;
pub const MAX_CONVERSATION_ITEMS: usize = 40;
pub const MAX_INPUT_CHARS: i32 = 8000;
pub const VOICE_BRIDGE_TIMEOUT: Duration = Duration::from_secs(90);
const POST_LAND_DAZZLE_HOLD_SECS: f64 = 0.50;
const POST_LAND_DAZZLE_SECS: f64 = 1.05;
const POST_LAND_LOOK_END_SECS: f64 = 2.65;
const POST_LAND_TOTAL_SECS: f64 = 3.25;
const FACE_BLEND_RATE: f64 = 7.5;

static NEXT_QUIP_SEQ: AtomicU64 = AtomicU64::new(0);

const THINKING_QUIPS: &[&str] = &[
    "Negotiating with Wayland…",
    "Consulting the rubber duck…",
    "Untangling the spaghetti…",
    "Reading the manual (for once)…",
    "Bribing the kernel…",
    "Checking under the couch cushions…",
    "Warming up the hamster wheel…",
    "Pretending to look busy…",
    "Herding stray electrons…",
    "Staring thoughtfully at a wall…",
    "Asking the magic 8-ball…",
    "Overthinking this slightly…",
    "Googling it mentally…",
    "Reticulating splines…",
    "Polishing my last two brain cells…",
    "Translating human into Linux…",
    "Convincing the bits to cooperate…",
    "Digging through the junk drawer…",
    "Waiting for inspiration to strike…",
    "Doing the math on my fingers…",
    "Poking the hamsters awake…",
    "Double-checking so I sound smart…",
    "Searching the couch for spare tokens…",
    "Brewing an unnecessarily clever reply…",
    "Trying not to hallucinate…",
    "Consulting my imaginary notes…",
    "Thinking really, really hard…",
    "Summoning a sensible answer…",
];

fn pick_thinking_quip(avoid: Option<&str>) -> &'static str {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.subsec_nanos() as u64)
        .unwrap_or(17);
    let seq = NEXT_QUIP_SEQ.fetch_add(1, Ordering::Relaxed);
    let len = THINKING_QUIPS.len();
    let idx = ((nanos.wrapping_mul(2654435761) ^ seq.wrapping_mul(11400714819323198485)) as usize) % len;
    let first = THINKING_QUIPS[idx];
    if avoid == Some(first) {
        THINKING_QUIPS[(idx + 1) % len]
    } else {
        first
    }
}

/// Smooth exponential blend step used for Thinking / Pleased facial transitions.
/// Returns `true` while still moving toward `target`.
fn step_blend(value: &mut f64, target: f64, delta: f64, rate: f64) -> bool {
    let dt = delta.clamp(0.0, 0.1);
    let diff = target - *value;
    if diff.abs() <= 0.002 {
        *value = target;
        return false;
    }
    let alpha = 1.0 - (-rate * dt).exp();
    *value += diff * alpha;
    if (target - *value).abs() <= 0.002 {
        *value = target;
        false
    } else {
        true
    }
}

/// Calm critically-damped gaze spring: bridges low-rate cursor polling into buttery vsync glide
/// and settles cleanly at 0% CPU once eyes reach their target.
fn smooth_gaze_spring() -> Spring {
    Spring {
        value: 0.0,
        target: 0.0,
        velocity: 0.0,
        stiffness: 72.0,
        damping: 17.0,
        value_tolerance: 0.03,
        velocity_tolerance: 0.12,
    }
}

fn smoothstep(t: f64) -> f64 {
    let u = t.clamp(0.0, 1.0);
    u * u * (3.0 - 2.0 * u)
}

static NEXT_FLAG_SEQ: AtomicU64 = AtomicU64::new(1);

const TRANSCRIBE_BRIDGE_PY: &str = r#"
import json, pathlib, sys, threading, time
scripts_dir = sys.argv[1]
sys.path.insert(0, scripts_dir)
import companion

req = json.loads(sys.stdin.read())
try:
    stop_ev = threading.Event()
    cancel_ev = threading.Event()
    stop_path = pathlib.Path(req['stop_flag'])
    cancel_path = pathlib.Path(req['cancel_flag'])
    done_ev = threading.Event()
    def watch():
        while not done_ev.is_set():
            if stop_path.exists():
                stop_ev.set()
            if cancel_path.exists():
                cancel_ev.set()
            time.sleep(0.05)
    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    try:
        res = {'text': companion.transcribe(stop_event=stop_ev, cancel_event=cancel_ev)}
    finally:
        done_ev.set()
    sys.stdout.write(json.dumps({'ok': True, 'result': res}, ensure_ascii=False))
except Exception as err:
    sys.stdout.write(json.dumps({'ok': False, 'error': str(err)[:350]}, ensure_ascii=False))
"#;

/// Expressive phase reflected on both the bar orb and popup header avatar.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum OrbPhase {
    Idle,
    Listening,
    Thinking,
    Speaking,
    Pleased,
    Dazzled,
    Error,
}

/// Hand-drawn speaking mouth cue matching `companion_avatar.py`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum MouthCue {
    Rest,
    DSmall,
    DWide,
    OSmall,
    Flat,
}

const MOUTH_CUES: &[(MouthCue, f64)] = &[
    (MouthCue::Rest, 0.10),
    (MouthCue::DSmall, 0.09),
    (MouthCue::DSmall, 0.09),
    (MouthCue::Rest, 0.06),
    (MouthCue::DWide, 0.11),
    (MouthCue::DSmall, 0.08),
    (MouthCue::OSmall, 0.12),
    (MouthCue::Rest, 0.06),
    (MouthCue::DWide, 0.10),
    (MouthCue::Flat, 0.08),
    (MouthCue::DSmall, 0.09),
    (MouthCue::Rest, 0.07),
    (MouthCue::OSmall, 0.10),
    (MouthCue::DSmall, 0.09),
    (MouthCue::Rest, 0.12),
];

/// Choose a held, hand-drawn mouth pose with a varied speaking rhythm.
pub fn mouth_pose_at(elapsed: f64) -> MouthCue {
    let total: f64 = MOUTH_CUES.iter().map(|(_, d)| *d).sum();
    let mut phase = elapsed.max(0.0) % total;
    for &(cue, dur) in MOUTH_CUES {
        if phase < dur {
            return cue;
        }
        phase -= dur;
    }
    MouthCue::Rest
}

/// Passive wide-screen gaze zone: `±38%` monitor width and `±55%` monitor height around the avatar.
pub fn tracking_target(
    pointer: (f64, f64),
    center: (f64, f64),
    monitor_size: (f64, f64),
    balanced: bool,
) -> (f64, f64) {
    let dx = pointer.0 - center.0;
    let dy = pointer.1 - center.1;
    let width = (monitor_size.0 * 0.38).max(1.0);
    let height = (monitor_size.1 * 0.55).max(1.0);
    let min_dy = if balanced { -height } else { -24.0 };
    if dx.abs() <= width && dy >= min_dy && dy <= height {
        let nx = (dx / width).clamp(-1.0, 1.0);
        let ny = (dy / height).clamp(if balanced { -1.0 } else { -0.3 }, 1.0);
        (nx, ny)
    } else {
        (0.0, 0.0)
    }
}

/// Post-landing recovery choreography returning `(dazzle_blend, (look_x, look_y), cursor_blend)`:
/// - `0.00s..0.50s`: full decelerating dazzled spiral eyes (`dazzle_blend = 1.0`)
/// - `0.50s..1.05s`: smooth continuous morph from dazzled eyes/mouth back to default (`1.0 -> 0.0`)
/// - `1.05s..2.65s`: unhurried look-left → pause → look-right → pause → center (`1.60s`)
/// - `2.65s..3.25s`: smoothstep handoff (`0.60s`) into live cursor gaze tracking
pub fn post_land_pose(elapsed: f64) -> (f64, (f64, f64), f64) {
    let t = elapsed.max(0.0);
    if t < POST_LAND_DAZZLE_HOLD_SECS {
        return (1.0, (0.0, 0.0), 0.0);
    }
    if t < POST_LAND_DAZZLE_SECS {
        let u = (t - POST_LAND_DAZZLE_HOLD_SECS)
            / (POST_LAND_DAZZLE_SECS - POST_LAND_DAZZLE_HOLD_SECS);
        return (1.0 - smoothstep(u), (0.0, 0.0), 0.0);
    }
    if t < POST_LAND_LOOK_END_SECS {
        let local = t - POST_LAND_DAZZLE_SECS; // 0.0 .. 1.60s
        let look_x = if local < 0.42 {
            -5.2 * smoothstep(local / 0.42)
        } else if local < 0.62 {
            -5.2
        } else if local < 1.12 {
            -5.2 + 10.4 * smoothstep((local - 0.62) / 0.50)
        } else if local < 1.32 {
            5.2
        } else {
            5.2 * (1.0 - smoothstep((local - 1.32) / 0.28))
        };
        let u = (local / (POST_LAND_LOOK_END_SECS - POST_LAND_DAZZLE_SECS)).clamp(0.0, 1.0);
        let look_y = -0.50 * (PI * u).sin();
        return (0.0, (look_x, look_y), 0.0);
    }
    if t < POST_LAND_TOTAL_SECS {
        let b = (t - POST_LAND_LOOK_END_SECS) / (POST_LAND_TOTAL_SECS - POST_LAND_LOOK_END_SECS);
        return (0.0, (0.0, 0.0), smoothstep(b));
    }
    (0.0, (0.0, 0.0), 1.0)
}

/// Decelerated spiral-eye time during post-land dazzle & morph so spin eases smoothly to rest.
fn post_land_dazzle_time(flight_duration: f64, post_elapsed: f64) -> f64 {
    let u = (post_elapsed / POST_LAND_DAZZLE_SECS).clamp(0.0, 1.0);
    let eased = 1.0 - (1.0 - u).powi(3);
    flight_duration + 0.42 * eased
}

/// Poll gently (`65ms`) while the cursor is within the gaze zone (vsync spring interpolates
/// smoothly between polls with minimal CPU), backing off (`160ms`) outside.
pub fn pointer_poll_interval(
    pointer: (f64, f64),
    center: (f64, f64),
    monitor_size: (f64, f64),
) -> u64 {
    let dx = pointer.0 - center.0;
    let dy = pointer.1 - center.1;
    let width = (monitor_size.0 * 0.38).max(1.0);
    let height = (monitor_size.1 * 0.55).max(1.0);
    if dx.abs() <= width && (-height..=height).contains(&dy) {
        65
    } else {
        160
    }
}

/// Transcript entry preserved across popup opens during a shell session.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct TranscriptItem {
    pub who: String,
    pub is_assistant: bool,
    pub text: String,
    pub prompt_for_retry: Option<String>,
    pub provenance: Option<String>,
}

/// Computes target `(x, y, scale, near)` from local pointer offsets relative to orb center.
/// Keeps `scale = 1.0` (no hover zoom) and leans the body noticeably toward the cursor.
pub fn orb_pointer_targets(dx: f64, dy: f64) -> (f64, f64, f64, bool) {
    let tx = (dx * 0.36).clamp(-9.5, 9.5);
    let ty = (dy * 0.28).clamp(-4.5, 4.5);
    let near = dx.hypot(dy) < 22.0;
    (tx, ty, 1.0, near)
}

/// Resolves `(is_y2k_air, (r, g, b) eye/smile ink)` for Cairo orb rendering.
pub fn orb_ink_and_is_air(palette: &Palette) -> (bool, (f64, f64, f64)) {
    let is_air = palette.is_y2k_air();
    if is_air {
        return (true, (0.0, 0.0, 0.0));
    }
    let ink_hex = if luminance(&palette.primary) > 0.4 {
        "#101720"
    } else {
        "#ffffff"
    };
    let ink = parse_hex_rgb_f64(ink_hex).unwrap_or((1.0, 1.0, 1.0));
    (false, ink)
}

/// Body fill style for companion avatars (`mochi` uses monochrome `White`/`Black` in cloud themes).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum CompanionBodyStyle {
    Accent,
    White,
    Black,
}

/// Returns `true` for the Cloud theme family (`cloud`, `cloud_ink`).
pub fn is_cloud_theme(palette: &Palette) -> bool {
    palette.is_cloud()
        || palette.theme == "cloud_ink"
        || palette.material.as_deref() == Some("cloud_ink")
}

/// Resolves body fill style and facial ink color for the Mochi avatar.
/// Cloud themes render monochrome Mochi: white with black face in light mode,
/// black with white face in dark mode.
pub fn mochi_body_and_ink(palette: &Palette) -> (CompanionBodyStyle, (f64, f64, f64)) {
    if is_cloud_theme(palette) {
        if luminance(&palette.bg) > 0.45 {
            return (CompanionBodyStyle::White, (0.0, 0.0, 0.0));
        }
        return (CompanionBodyStyle::Black, (1.0, 1.0, 1.0));
    }
    let (is_air, ink) = orb_ink_and_is_air(palette);
    if is_air {
        (CompanionBodyStyle::White, (0.0, 0.0, 0.0))
    } else {
        (CompanionBodyStyle::Accent, ink)
    }
}

/// Resolves RGBA for the eye catchlight dot so light eyes get a clean solid black sparkle.
pub fn eye_catchlight_rgba(
    ink_is_light: bool,
    is_bot: bool,
    is_light: bool,
    dot_alpha: f64,
) -> (f64, f64, f64, f64) {
    if is_bot && !is_light {
        (1.0, 1.0, 1.0, 0.88 * dot_alpha)
    } else if ink_is_light {
        (0.0, 0.0, 0.0, dot_alpha)
    } else {
        (1.0, 1.0, 1.0, 0.94 * dot_alpha)
    }
}

/// Appends a transcript entry while bounding `conversation` to `MAX_CONVERSATION_ITEMS`.
pub fn append_conversation(conv: &mut Vec<TranscriptItem>, item: TranscriptItem) {
    conv.push(item);
    if conv.len() > MAX_CONVERSATION_ITEMS {
        let excess = conv.len() - MAX_CONVERSATION_ITEMS;
        conv.drain(..excess);
    }
}

/// Computes bounded scrolled chat container height (`clamp(panel_height - 200, 160, 500)`).
pub fn companion_scroll_max_height(panel_height: i32) -> i32 {
    panel_height.saturating_sub(200).clamp(160, 500)
}

fn read_companion_preferences(paths: &RepoPaths) -> CompanionPreferences {
    if paths.preferences_file.exists() {
        return CompanionPreferences::read_or_default(&paths.preferences_file);
    }
    let path = glib::user_config_dir()
        .join("kanso")
        .join("preferences.json");
    if path.exists() {
        return CompanionPreferences::read_or_default(&path);
    }
    let legacy = glib::home_dir()
        .join(".config")
        .join("kanso")
        .join("preferences.json");
    CompanionPreferences::read_or_default(&legacy)
}

fn rounded_rect_path(cr: &cairo::Context, x: f64, y: f64, w: f64, h: f64, r: f64) {
    cr.new_sub_path();
    cr.arc(x + w - r, y + r, r, -PI / 2.0, 0.0);
    cr.arc(x + w - r, y + h - r, r, 0.0, PI / 2.0);
    cr.arc(x + r, y + h - r, r, PI / 2.0, PI);
    cr.arc(x + r, y + r, r, PI, 1.5 * PI);
    cr.close_path();
}

fn fill_companion_body_style(
    cr: &cairo::Context,
    style: CompanionBodyStyle,
    is_air: bool,
    palette: &Palette,
) {
    match style {
        CompanionBodyStyle::White => {
            cr.set_source_rgba(1.0, 1.0, 1.0, 1.0);
            let _ = cr.fill_preserve();
            if is_air {
                cr.set_source_rgba(1.0, 1.0, 1.0, 0.22);
            } else {
                cr.set_source_rgba(0.15, 0.22, 0.32, 0.14);
            }
            cr.set_line_width(1.0);
            let _ = cr.stroke();
        }
        CompanionBodyStyle::Black => {
            cr.set_source_rgba(0.0, 0.0, 0.0, 1.0);
            let _ = cr.fill_preserve();
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.22);
            cr.set_line_width(1.0);
            let _ = cr.stroke();
        }
        CompanionBodyStyle::Accent => {
            let gradient = cairo::LinearGradient::new(-12.0, -14.0, 15.0, 16.0);
            let (ar, ag, ab) = parse_hex_rgb_f64(&palette.primary).unwrap_or((0.79, 0.65, 0.97));
            gradient.add_color_stop_rgba(
                0.0,
                (ar + 0.20).min(1.0),
                (ag + 0.20).min(1.0),
                (ab + 0.20).min(1.0),
                0.98,
            );
            gradient.add_color_stop_rgba(1.0, ar, ag, ab, 0.87);
            let _ = cr.set_source(&gradient);
            let _ = cr.fill_preserve();
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.38);
            cr.set_line_width(1.0);
            let _ = cr.stroke();
        }
    }
}

fn fill_companion_body(cr: &cairo::Context, is_air: bool, palette: &Palette) {
    let style = if is_air {
        CompanionBodyStyle::White
    } else {
        CompanionBodyStyle::Accent
    };
    fill_companion_body_style(cr, style, is_air, palette);
}

/// Shared Cairo renderer for all 3 cute inanimate companion avatars (`mochi`, `mug`, `bot`)
/// with uniform non-stretched scaling, expressive eye pupils/catchlights, light-mode Bot visor,
/// and smooth continuous Thinking / Pleased / Dazzled morphing.
#[allow(clippy::too_many_arguments)]
fn draw_character(
    cr: &cairo::Context,
    cx: f64,
    cy: f64,
    scale: f64,
    gaze: (f64, f64),
    phase: OrbPhase,
    mouth: MouthCue,
    anim_time: f64,
    tilt: f64,
    dazzle_blend: f64,
    think_blend: f64,
    pleased_blend: f64,
    avatar_style: &str,
    palette: &Palette,
) {
    let tb = think_blend.clamp(0.0, 1.0);
    let pb = pleased_blend.clamp(0.0, 1.0);
    let dz = if phase == OrbPhase::Dazzled {
        1.0
    } else {
        dazzle_blend.clamp(0.0, 1.0)
    };

    let _ = cr.save();
    cr.translate(cx, cy);
    let effective_tilt = tilt - 0.065 * tb;
    if effective_tilt.abs() > 1e-4 {
        cr.rotate(effective_tilt);
    }
    // Always scale uniformly in X and Y so the avatar keeps crisp 1:1 proportions at every size!
    let listen_mul = if phase == OrbPhase::Listening { 1.05 } else { 1.0 };
    cr.scale(scale, scale * listen_mul);

    let (is_air, (mut ir, mut ig, mut ib)) = orb_ink_and_is_air(palette);
    let is_light = luminance(&palette.bg) > 0.45;
    let (ar, ag, ab) = parse_hex_rgb_f64(&palette.primary).unwrap_or((0.79, 0.65, 0.97));
    let is_bot = avatar_style == "bot";
    let is_mug = avatar_style == "mug";

    if is_bot {
        // Bobbing glowing antenna
        let sway = (anim_time * 2.6).sin() * 1.1;
        if is_light {
            cr.set_source_rgba(0.22, 0.32, 0.46, 0.65);
        } else {
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.78);
        }
        cr.set_line_width(1.35);
        cr.set_line_cap(cairo::LineCap::Round);
        cr.move_to(0.0, -11.2);
        cr.line_to(sway * 0.65, -15.2);
        let _ = cr.stroke();
        let (br, bg, bb) = if is_light {
            (ar, ag, ab)
        } else if is_air {
            (0.42, 0.90, 1.0)
        } else {
            ((ar + 0.26).min(1.0), (ag + 0.26).min(1.0), (ab + 0.26).min(1.0))
        };
        cr.set_source_rgba(br, bg, bb, 0.98);
        cr.arc(sway * 0.65, -16.0, 1.9, 0.0, TAU);
        let _ = cr.fill();

        // Rounded-square robot shell
        rounded_rect_path(cr, -14.0, -11.2, 28.0, 24.0, 8.0);
        fill_companion_body(cr, is_air, palette);

        // Recessed glass visor screen: crisp white in light mode, sleek dark glass in dark mode
        rounded_rect_path(cr, -11.0, -7.6, 22.0, 16.4, 5.2);
        if is_light {
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.97);
            let _ = cr.fill_preserve();
            cr.set_source_rgba(ar, ag, ab, 0.26);
            cr.set_line_width(0.9);
            let _ = cr.stroke();
            ir = (ar * 0.35).max(0.05);
            ig = (ag * 0.35).max(0.08);
            ib = (ab * 0.45).max(0.14);
        } else {
            cr.set_source_rgba(0.06, 0.09, 0.15, 0.94);
            let _ = cr.fill_preserve();
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.20);
            cr.set_line_width(0.85);
            let _ = cr.stroke();
            // Subtle visor glass highlight
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.10);
            rounded_rect_path(cr, -9.0, -6.2, 18.0, 3.4, 1.7);
            let _ = cr.fill();
            ir = br;
            ig = bg;
            ib = bb;
        }
    } else if is_mug {
        // Softly curling steam wisps rising above the ceramic mug
        cr.set_line_cap(cairo::LineCap::Round);
        cr.set_line_width(1.25);
        let (sr, sg, sb) = if is_air {
            (0.30, 0.38, 0.50)
        } else {
            ((ar + 0.30).min(1.0), (ag + 0.30).min(1.0), (ab + 0.30).min(1.0))
        };
        for (idx, sx) in [-4.5_f64, 1.5_f64].iter().enumerate() {
            let ph = anim_time * 2.2 + (idx as f64) * 1.9;
            let w1 = ph.sin() * 1.3;
            let w2 = (ph + 1.4).sin() * 1.4;
            cr.set_source_rgba(sr, sg, sb, 0.50);
            cr.move_to(*sx, -10.6);
            cr.curve_to(sx + w1, -12.8, sx - w2, -14.6, sx + w1 * 0.6, -16.4);
            let _ = cr.stroke();
        }

        // Chunky rounded C-handle on the right side
        cr.set_line_width(2.7);
        cr.set_line_cap(cairo::LineCap::Round);
        if is_air {
            cr.set_source_rgba(0.96, 0.98, 1.0, 0.98);
        } else {
            cr.set_source_rgba(ar, ag, ab, 0.95);
        }
        cr.move_to(8.6, -4.5);
        cr.curve_to(15.2, -4.5, 15.2, 5.6, 8.4, 5.6);
        let _ = cr.stroke();
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.28);
        cr.set_line_width(0.8);
        cr.move_to(9.0, -4.3);
        cr.curve_to(14.6, -4.3, 14.6, 5.2, 8.8, 5.2);
        let _ = cr.stroke();

        // Rounded ceramic mug body
        rounded_rect_path(cr, -13.0, -9.0, 22.4, 21.6, 6.0);
        fill_companion_body(cr, is_air, palette);

        // Top rim & dark warm coffee surface
        let _ = cr.save();
        cr.translate(-1.8, -8.0);
        cr.scale(9.8, 2.3);
        cr.arc(0.0, 0.0, 1.0, 0.0, TAU);
        let _ = cr.restore();
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.45);
        let _ = cr.fill();

        let _ = cr.save();
        cr.translate(-1.8, -7.9);
        cr.scale(8.0, 1.55);
        cr.arc(0.0, 0.0, 1.0, 0.0, TAU);
        let _ = cr.restore();
        cr.set_source_rgba(0.24, 0.14, 0.09, 0.90);
        let _ = cr.fill();

        // Subtle vertical ceramic highlight
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.24);
        rounded_rect_path(cr, -10.8, -3.8, 2.1, 10.8, 1.05);
        let _ = cr.fill();
    } else {
        // Classic Mochi soft organic cloud-orb
        let (mochi_body, mochi_ink) = mochi_body_and_ink(palette);
        ir = mochi_ink.0;
        ig = mochi_ink.1;
        ib = mochi_ink.2;
        cr.move_to(-14.0, 4.0);
        cr.curve_to(-18.0, -7.0, -9.0, -15.0, 0.0, -14.0);
        cr.curve_to(12.0, -17.0, 19.0, -3.0, 14.0, 7.0);
        cr.curve_to(9.0, 16.0, 4.0, 10.0, 0.0, 12.0);
        cr.curve_to(-7.0, 16.0, -14.0, 12.0, -14.0, 4.0);
        cr.close_path();
        fill_companion_body_style(cr, mochi_body, is_air, palette);
        if mochi_body != CompanionBodyStyle::Black {
            cr.set_source_rgba(1.0, 1.0, 1.0, if is_air { 0.38 } else { 0.32 });
            cr.arc(-6.0, -8.0, 2.5, 0.0, TAU);
            let _ = cr.fill();
        }
    }

    // Eyes with expressive pupils/catchlights + smooth Dazzled, Thinking, and Pleased morphs!
    let (gx, gy) = if is_bot || is_mug {
        (gaze.0 * 0.78, gaze.1 * 0.78)
    } else {
        gaze
    };
    let eye_xs = if is_bot {
        [-4.4_f64, 4.4_f64]
    } else if is_mug {
        [-5.6_f64, 2.0_f64]
    } else {
        [-4.0_f64, 5.0_f64]
    };
    let eye_base_y = if is_mug { 0.8_f64 } else { -1.0_f64 };
    let face_cx = if is_mug { -1.8_f64 } else { 0.0_f64 };
    let ink_is_light = (0.2126 * ir + 0.7152 * ig + 0.0722 * ib) > 0.55;

    if dz > 0.001 {
        let normal_alpha = 1.0 - dz;
        if normal_alpha > 0.001 {
            cr.set_source_rgba(ir, ig, ib, normal_alpha);
            let eye_r = 0.55 + 1.25 * normal_alpha;
            for ex in eye_xs {
                cr.arc(ex + gx, eye_base_y + gy, eye_r, 0.0, TAU);
                let _ = cr.fill();
            }
        }
        cr.set_source_rgba(ir, ig, ib, dz);
        cr.set_line_width(1.25 * (0.45 + 0.55 * dz));
        cr.set_line_cap(cairo::LineCap::Round);
        cr.set_line_join(cairo::LineJoin::Round);
        let spiral_scale = 0.28 + 0.72 * dz;
        let turns = 0.9 + 1.2 * dz;
        for (idx, ex) in eye_xs.iter().enumerate() {
            let dir = if idx == 0 { 1.0 } else { -1.0 };
            let steps = 22_usize;
            for step in 0..=steps {
                let t = step as f64 / steps as f64;
                let radius = (0.3 + 2.35 * t) * spiral_scale;
                let angle = dir * (t * turns * TAU + anim_time * 9.5);
                let px = ex + gx * (1.0 - 0.65 * dz) + radius * angle.cos();
                let py = eye_base_y - 0.2 + gy * (1.0 - 0.65 * dz) + radius * angle.sin();
                if step == 0 {
                    cr.move_to(px, py);
                } else {
                    cr.line_to(px, py);
                }
            }
            let _ = cr.stroke();
        }
    } else {
        let base_eye_r = if phase == OrbPhase::Listening { 2.0 } else { 1.8 };
        let dot_alpha = (1.0 - pb).clamp(0.0, 1.0);
        if dot_alpha > 0.01 {
            for (idx, ex) in eye_xs.iter().enumerate() {
                let think_dx = 0.95 * tb;
                let think_dy = if idx == 0 { -1.0 * tb } else { 0.15 * tb };
                let ex_pos = ex + gx + think_dx;
                let ey_pos = eye_base_y + gy + think_dy;
                let rx = if is_bot {
                    1.95 * (0.55 + 0.45 * dot_alpha)
                } else {
                    base_eye_r * (0.55 + 0.45 * dot_alpha)
                };
                let ry = if is_bot {
                    (2.55 - 0.55 * tb) * (0.55 + 0.45 * dot_alpha)
                } else {
                    (base_eye_r * 1.35)
                        * (if idx == 1 { 1.0 - 0.16 * tb } else { 1.0 })
                        * (0.55 + 0.45 * dot_alpha)
                };

                cr.set_source_rgba(ir, ig, ib, dot_alpha);
                if is_bot {
                    rounded_rect_path(cr, ex_pos - rx, ey_pos - ry, rx * 2.0, ry * 2.0, rx * 0.9);
                    let _ = cr.fill();
                } else {
                    let _ = cr.save();
                    cr.translate(ex_pos, ey_pos);
                    cr.scale(rx, ry);
                    cr.arc(0.0, 0.0, 1.0, 0.0, TAU);
                    let _ = cr.fill();
                    let _ = cr.restore();
                }

                // Expressive catchlight / sparkle so eyes feel lively and crisp
                let px = (gx * 0.24).clamp(-0.55, 0.55);
                let py = (gy * 0.24).clamp(-0.45, 0.45);
                let (cr_c, cg_c, cb_c, ca_c) =
                    eye_catchlight_rgba(ink_is_light, is_bot, is_light, dot_alpha);
                cr.set_source_rgba(cr_c, cg_c, cb_c, ca_c);
                let (ox, oy, rad) = if is_bot && !is_light {
                    (ex_pos - rx * 0.26 + px * 0.35, ey_pos - ry * 0.28 + py * 0.35, rx * 0.32)
                } else {
                    (ex_pos - rx * 0.28 + px * 0.4, ey_pos - ry * 0.28 + py * 0.4, rx * 0.30)
                };
                cr.arc(ox, oy, rad, 0.0, TAU);
                let _ = cr.fill();
            }
        }
        if pb > 0.01 {
            cr.set_source_rgba(ir, ig, ib, pb);
            cr.set_line_width(1.5 * (0.7 + 0.3 * pb));
            cr.set_line_cap(cairo::LineCap::Round);
            let arch_lift = 2.5 * pb;
            for ex in eye_xs {
                let think_dx = 0.95 * tb;
                let cx_e = ex + gx + think_dx;
                let cy_e = eye_base_y + gy;
                cr.move_to(cx_e - 2.0, cy_e);
                cr.curve_to(
                    cx_e - 0.8,
                    cy_e - arch_lift,
                    cx_e + 0.8,
                    cy_e - arch_lift,
                    cx_e + 2.0,
                    cy_e,
                );
                let _ = cr.stroke();
            }
        }
    }

    // Mouth with smooth continuous cubic Bézier morphing across Idle <-> Thinking <-> Pleased!
    cr.set_source_rgb(ir, ig, ib);
    cr.set_line_width(1.3);
    cr.set_line_cap(cairo::LineCap::Round);
    cr.set_line_join(cairo::LineJoin::Round);
    let mouth_dy = if is_mug { 1.6 } else { 0.0 };
    if dz > 0.001 && phase != OrbPhase::Speaking {
        let wobble = (anim_time * 11.0).sin() * 0.45 * dz;
        let lerp = |a: f64, b: f64| a + (b - a) * dz;
        cr.set_line_width(lerp(1.3, 1.35));
        cr.move_to(face_cx + lerp(-1.2, -2.5), mouth_dy + lerp(3.5, 3.6 + wobble));
        cr.curve_to(
            face_cx + lerp(-0.2, -0.9),
            mouth_dy + lerp(5.2, 2.0 - wobble),
            face_cx + lerp(2.2, 0.9),
            mouth_dy + lerp(5.2, 5.2 + wobble),
            face_cx + lerp(3.2, 2.7),
            mouth_dy + lerp(3.5, 3.4 - wobble),
        );
        let _ = cr.stroke();
    } else if phase == OrbPhase::Listening {
        cr.arc(if is_bot { 0.0 } else { face_cx + 0.5 }, 3.8 + mouth_dy, 1.5, 0.0, TAU);
        let _ = cr.stroke();
    } else if phase == OrbPhase::Speaking && mouth != MouthCue::Rest {
        match mouth {
            MouthCue::Rest => {}
            MouthCue::DSmall => {
                cr.move_to(face_cx - 1.2, 2.6 + mouth_dy);
                cr.line_to(face_cx + 2.8, 2.6 + mouth_dy);
                cr.line_to(face_cx + 2.8, 4.0 + mouth_dy);
                cr.curve_to(face_cx + 2.2, 6.0 + mouth_dy, face_cx - 0.5, 6.0 + mouth_dy, face_cx - 1.2, 4.0 + mouth_dy);
                cr.close_path();
                let _ = cr.fill();
            }
            MouthCue::DWide => {
                cr.move_to(face_cx - 2.4, 2.4 + mouth_dy);
                cr.line_to(face_cx + 4.0, 2.4 + mouth_dy);
                cr.line_to(face_cx + 4.0, 4.2 + mouth_dy);
                cr.curve_to(face_cx + 3.0, 7.2 + mouth_dy, face_cx - 1.2, 7.2 + mouth_dy, face_cx - 2.4, 4.2 + mouth_dy);
                cr.close_path();
                let _ = cr.fill();
            }
            MouthCue::OSmall => {
                let _ = cr.save();
                cr.translate(face_cx + 0.6, 4.1 + mouth_dy);
                cr.scale(1.4, 1.9);
                cr.arc(0.0, 0.0, 1.0, 0.0, TAU);
                let _ = cr.fill();
                let _ = cr.restore();
            }
            MouthCue::Flat => {
                cr.rectangle(face_cx - 1.6, 3.0 + mouth_dy, 4.6, 1.4);
                let _ = cr.fill();
            }
        }
    } else {
        // Unified cubic Bézier seamlessly blending Idle <-> Thinking/Error <-> Pleased!
        let err_w = if phase == OrbPhase::Error { 1.0 } else { tb };
        let idle_pts = if is_bot {
            (-2.1, 4.1, -0.8, 5.7, 0.8, 5.7, 2.1, 4.1)
        } else if is_mug {
            (face_cx - 2.2, 5.2, face_cx - 0.8, 7.1, face_cx + 0.8, 7.1, face_cx + 2.2, 5.2)
        } else {
            (-1.2, 3.5, -0.2, 5.4, 2.2, 5.4, 3.2, 3.5)
        };
        let think_pts = if is_bot {
            (-2.4, 4.2, -0.8, 3.3, 0.8, 3.3, 2.4, 4.2)
        } else if is_mug {
            (face_cx - 2.4, 5.4, face_cx - 0.8, 4.5, face_cx + 0.8, 4.5, face_cx + 2.4, 5.4)
        } else {
            (-2.0, 3.6, -0.2, 2.8, 1.8, 2.8, 3.6, 3.6)
        };
        let pleased_pts = if is_bot {
            (-2.8, 3.4, -1.0, 6.2, 1.0, 6.2, 2.8, 3.4)
        } else if is_mug {
            (face_cx - 2.8, 4.2, face_cx - 1.0, 7.6, face_cx + 1.0, 7.6, face_cx + 2.8, 4.2)
        } else {
            (-2.8, 2.2, -0.6, 6.2, 2.4, 6.2, 4.2, 2.0)
        };
        let blend8 = |a: (f64, f64, f64, f64, f64, f64, f64, f64),
                      b: (f64, f64, f64, f64, f64, f64, f64, f64),
                      f: f64| {
            (
                a.0 + (b.0 - a.0) * f,
                a.1 + (b.1 - a.1) * f,
                a.2 + (b.2 - a.2) * f,
                a.3 + (b.3 - a.3) * f,
                a.4 + (b.4 - a.4) * f,
                a.5 + (b.5 - a.5) * f,
                a.6 + (b.6 - a.6) * f,
                a.7 + (b.7 - a.7) * f,
            )
        };
        let after_think = blend8(idle_pts, think_pts, err_w);
        let pts = blend8(after_think, pleased_pts, pb);
        cr.set_line_width(1.3 + 0.25 * pb);
        cr.move_to(pts.0, pts.1);
        cr.curve_to(pts.2, pts.3, pts.4, pts.5, pts.6, pts.7);
        let _ = cr.stroke();
    }
    let _ = cr.restore();
}

struct OrbState {
    monitor: Option<gdk4::Monitor>,
    x: Spring,
    y: Spring,
    scale: Spring,
    local_hover: bool,
    transferred: bool,
    phase: OrbPhase,
    think_blend: f64,
    pleased_blend: f64,
    talking: bool,
    talk_elapsed: f64,
    mouth: MouthCue,
    post_land_elapsed: Option<f64>,
    cursor_target: (f64, f64),
    draw_count: Rc<Cell<u64>>,
    tick_id: Option<gtk4::TickCallbackId>,
    last_frame: Option<i64>,
    motion_binding: Option<MotionPolicy>,
    controller: Weak<RefCell<CompanionInner>>,
}

/// Animated 60×38 Cairo bar orb widget for the companion.
pub struct CompanionOrb {
    area: gtk4::DrawingArea,
    state: Rc<RefCell<OrbState>>,
}

impl CompanionOrb {
    fn new(
        controller: Weak<RefCell<CompanionInner>>,
        monitor: Option<gdk4::Monitor>,
        prefs: &CompanionPreferences,
    ) -> Self {
        let area = gtk4::DrawingArea::new();
        area.set_content_width(ORB_WIDTH);
        area.set_content_height(ORB_HEIGHT);
        area.set_focusable(true);
        area.set_visible(prefs.enabled);

        let state = Rc::new(RefCell::new(OrbState {
            monitor,
            x: smooth_gaze_spring(),
            y: smooth_gaze_spring(),
            scale: Spring::from_profile(1.0, SpringKind::CompanionScale),
            local_hover: false,
            transferred: false,
            phase: OrbPhase::Idle,
            think_blend: 0.0,
            pleased_blend: 0.0,
            talking: false,
            talk_elapsed: 0.0,
            mouth: MouthCue::Rest,
            post_land_elapsed: None,
            cursor_target: (0.0, 0.0),
            draw_count: Rc::new(Cell::new(0)),
            tick_id: None,
            last_frame: None,
            motion_binding: None,
            controller,
        }));

        let state_draw = Rc::clone(&state);
        area.set_draw_func(move |_da, cr, width, height| {
            draw_orb(&state_draw.borrow(), cr, f64::from(width), f64::from(height));
        });

        // Hover gently leans and looks toward the pointer — clicking opens the popup.
        let motion = gtk4::EventControllerMotion::new();
        let area_enter = area.clone();
        let state_enter = Rc::clone(&state);
        motion.connect_enter(move |_ctrl, x, y| {
            handle_orb_motion(&area_enter, &state_enter, x, y);
        });
        let area_move = area.clone();
        let state_move = Rc::clone(&state);
        motion.connect_motion(move |_ctrl, x, y| {
            handle_orb_motion(&area_move, &state_move, x, y);
        });
        let area_leave = area.clone();
        let state_leave = Rc::clone(&state);
        motion.connect_leave(move |_ctrl| {
            handle_orb_leave(&area_leave, &state_leave);
        });
        area.add_controller(motion);

        let click = gtk4::GestureClick::builder().button(1).build();
        click.set_propagation_phase(gtk4::PropagationPhase::Capture);
        let area_click = area.clone();
        let state_click = Rc::clone(&state);
        click.connect_pressed(move |gesture, n_press, _x, _y| {
            if n_press != 1 {
                return;
            }
            gesture.set_state(gtk4::EventSequenceState::Claimed);
            let (ctrl_weak, monitor) = {
                let st = state_click.borrow();
                (st.controller.clone(), st.monitor.clone())
            };
            if let Some(rc) = ctrl_weak.upgrade() {
                open_inner(
                    &rc,
                    monitor,
                    Some(area_click.clone().upcast::<gtk4::Widget>()),
                    true,
                    false,
                    true,
                );
            }
        });
        area.add_controller(click);

        let keys = gtk4::EventControllerKey::new();
        let area_key = area.clone();
        let state_key = Rc::clone(&state);
        keys.connect_key_pressed(move |_ctrl, key, _code, _mods| {
            if matches!(
                key,
                gdk4::Key::Return | gdk4::Key::KP_Enter | gdk4::Key::space
            ) {
                let (ctrl_weak, monitor) = {
                    let st = state_key.borrow();
                    (st.controller.clone(), st.monitor.clone())
                };
                if let Some(rc) = ctrl_weak.upgrade() {
                    open_inner(
                        &rc,
                        monitor,
                        Some(area_key.clone().upcast::<gtk4::Widget>()),
                        true,
                        false,
                        false,
                    );
                }
                return glib::Propagation::Stop;
            }
            glib::Propagation::Proceed
        });
        area.add_controller(keys);

        let area_map = area.clone();
        let state_map = Rc::clone(&state);
        area.connect_map(move |_| {
            animate_orb(&area_map, &state_map);
        });

        let state_unmap = Rc::clone(&state);
        area.connect_unmap(move |_| {
            cleanup_orb_timers(&state_unmap);
        });

        let area_motion = area.clone();
        let state_motion = Rc::clone(&state);
        let binding = MotionPolicy::watch(&area, move |enabled| {
            if enabled {
                animate_orb(&area_motion, &state_motion);
                return;
            }
            {
                let mut st = state_motion.borrow_mut();
                if let Some(id) = st.tick_id.take() {
                    id.remove();
                }
                st.last_frame = None;
                st.mouth = MouthCue::Rest;
                let tx = st.x.target;
                let ty = st.y.target;
                let ts = st.scale.target;
                st.x.snap(tx);
                st.y.snap(ty);
                st.scale.snap(ts);
            }
            area_motion.queue_draw();
        });
        state.borrow_mut().motion_binding = Some(binding);

        Self { area, state }
    }

    pub fn widget(&self) -> &gtk4::DrawingArea {
        &self.area
    }

    pub fn close(&self) {
        cleanup_orb_timers(&self.state);
        if let Some(policy) = self.state.borrow_mut().motion_binding.take() {
            policy.close();
        }
    }

    /// Monitor-local `(x, y)` center of this orb in its top-level bar window.
    fn monitor_local_center(&self) -> Option<(f64, f64)> {
        let root = self.area.root()?;
        let root_win = root.downcast::<gtk4::Window>().ok()?;
        let mon = self.state.borrow().monitor.clone()?;
        widget_monitor_center(&root_win, &self.area, &mon)
    }
}

/// Computes monitor-local center `(x, y)` for any widget inside a layer-shell window regardless
/// of which monitor edge (Top, Bottom, Left, Right) the bar or popup is anchored to.
fn widget_monitor_center(
    win: &gtk4::Window,
    widget: &impl IsA<gtk4::Widget>,
    mon: &gdk4::Monitor,
) -> Option<(f64, f64)> {
    let bounds = widget.compute_bounds(win)?;
    let geom = mon.geometry();
    let mon_w = f64::from(geom.width());
    let mon_h = f64::from(geom.height());
    let win_w = f64::from(win.width());
    let win_h = f64::from(win.height());
    let anchor_l = win.is_anchor(Edge::Left);
    let anchor_r = win.is_anchor(Edge::Right);
    let anchor_t = win.is_anchor(Edge::Top);
    let anchor_b = win.is_anchor(Edge::Bottom);
    let win_x = if anchor_l {
        f64::from(win.margin(Edge::Left))
    } else if anchor_r {
        mon_w - f64::from(win.margin(Edge::Right)) - win_w
    } else {
        (mon_w - win_w) / 2.0
    };
    let win_y = if anchor_t {
        f64::from(win.margin(Edge::Top))
    } else if anchor_b {
        mon_h - f64::from(win.margin(Edge::Bottom)) - win_h
    } else {
        (mon_h - win_h) / 2.0
    };
    Some((
        win_x + f64::from(bounds.x()) + f64::from(bounds.width()) / 2.0,
        win_y + f64::from(bounds.y()) + f64::from(bounds.height()) / 2.0,
    ))
}

/// Live companion avatar living inside the popup header.
struct PanelAvatar {
    area: gtk4::DrawingArea,
    x: Spring,
    y: Spring,
    phase: OrbPhase,
    think_blend: f64,
    pleased_blend: f64,
    talking: bool,
    talk_elapsed: f64,
    mouth: MouthCue,
    post_land_elapsed: Option<f64>,
    cursor_target: (f64, f64),
    draw_count: Rc<Cell<u64>>,
    tick_id: Option<gtk4::TickCallbackId>,
    last_frame: Option<i64>,
    controller: Weak<RefCell<CompanionInner>>,
}

impl PanelAvatar {
    fn new(controller: Weak<RefCell<CompanionInner>>) -> Rc<RefCell<Self>> {
        let area = gtk4::DrawingArea::new();
        area.set_content_width(PANEL_AVATAR_SIZE);
        area.set_content_height(PANEL_AVATAR_SIZE);
        area.set_valign(gtk4::Align::Center);
        let draw_count = Rc::new(Cell::new(0));
        let avatar = Rc::new(RefCell::new(Self {
            area: area.clone(),
            x: smooth_gaze_spring(),
            y: smooth_gaze_spring(),
            phase: OrbPhase::Idle,
            think_blend: 0.0,
            pleased_blend: 0.0,
            talking: false,
            talk_elapsed: 0.0,
            mouth: MouthCue::Rest,
            post_land_elapsed: None,
            cursor_target: (0.0, 0.0),
            draw_count: Rc::clone(&draw_count),
            tick_id: None,
            last_frame: None,
            controller,
        }));

        let weak = Rc::downgrade(&avatar);
        area.set_draw_func(move |_da, cr, width, height| {
            let Some(rc) = weak.upgrade() else {
                return;
            };
            let av = rc.borrow();
            av.draw_count.set(av.draw_count.get().saturating_add(1));
            let (palette, avatar_style) = av
                .controller
                .upgrade()
                .map(|c| {
                    let st = c.borrow();
                    (st.palette.clone(), st.preferences.avatar.clone())
                })
                .unwrap_or_else(|| (Palette::default(), "mochi".to_owned()));
            let scale = (f64::from(width.min(height)) / 38.0).clamp(0.6, 2.8);
            let (dazzle_blend, anim_t) = match av.post_land_elapsed {
                Some(t) => {
                    let dz = post_land_pose(t).0;
                    if dz > 0.001 {
                        (dz, post_land_dazzle_time(0.35, t))
                    } else {
                        (0.0, av.talk_elapsed)
                    }
                }
                None => (0.0, av.talk_elapsed),
            };
            draw_character(
                cr,
                f64::from(width) / 2.0 + av.x.value * 1.10,
                f64::from(height) / 2.0 + av.y.value * 1.05,
                scale,
                (av.x.value * 0.32, av.y.value * 0.42),
                av.phase,
                av.mouth,
                anim_t,
                0.0,
                dazzle_blend,
                av.think_blend,
                av.pleased_blend,
                &avatar_style,
                &palette,
            );
        });

        let weak_unmap = Rc::downgrade(&avatar);
        area.connect_unmap(move |_| {
            if let Some(rc) = weak_unmap.upgrade() {
                let mut av = rc.borrow_mut();
                if let Some(tick) = av.tick_id.take() {
                    tick.remove();
                }
                av.last_frame = None;
            }
        });

        avatar
    }

    fn animate(avatar: &Rc<RefCell<Self>>) {
        let area = avatar.borrow().area.clone();
        if !default_animations_enabled() {
            {
                let mut av = avatar.borrow_mut();
                av.post_land_elapsed = None;
                let tx = av.x.target;
                let ty = av.y.target;
                av.x.snap(tx);
                av.y.snap(ty);
                av.think_blend = if av.phase == OrbPhase::Thinking { 1.0 } else { 0.0 };
                av.pleased_blend = if av.phase == OrbPhase::Pleased { 1.0 } else { 0.0 };
                av.mouth = MouthCue::Rest;
            }
            area.queue_draw();
            return;
        }
        let should_start = {
            let av = avatar.borrow();
            let think_target = if av.phase == OrbPhase::Thinking { 1.0 } else { 0.0 };
            let pleased_target = if av.phase == OrbPhase::Pleased { 1.0 } else { 0.0 };
            area.is_mapped()
                && av.tick_id.is_none()
                && (av.x.is_moving()
                    || av.y.is_moving()
                    || av.talking
                    || av.post_land_elapsed.is_some()
                    || (av.think_blend - think_target).abs() > 0.002
                    || (av.pleased_blend - pleased_target).abs() > 0.002)
        };
        if !should_start {
            return;
        }
        let weak = Rc::downgrade(avatar);
        let tick = area.add_tick_callback(move |widget, clock| {
            let Some(rc) = weak.upgrade() else {
                return glib::ControlFlow::Break;
            };
            let mut av = rc.borrow_mut();
            let now = clock.frame_time();
            let delta = av
                .last_frame
                .map(|prev| (now - prev) as f64 / 1_000_000.0)
                .unwrap_or(1.0 / 60.0);
            av.last_frame = Some(now);
            if let Some(elapsed) = av.post_land_elapsed {
                let next_t = elapsed + delta.clamp(0.0, 0.05);
                let (_dazzled, (lx, ly), blend) = post_land_pose(next_t);
                let tx = lx * (1.0 - blend) + av.cursor_target.0 * blend;
                let ty = ly * (1.0 - blend) + av.cursor_target.1 * blend;
                av.x.retarget(tx);
                av.y.retarget(ty);
                av.post_land_elapsed = if next_t >= POST_LAND_TOTAL_SECS {
                    None
                } else {
                    Some(next_t)
                };
            }
            let ax = av.x.step(delta);
            let ay = av.y.step(delta);
            let think_target = if av.phase == OrbPhase::Thinking { 1.0 } else { 0.0 };
            let pleased_target = if av.phase == OrbPhase::Pleased { 1.0 } else { 0.0 };
            let at = step_blend(&mut av.think_blend, think_target, delta, FACE_BLEND_RATE);
            let ap = step_blend(&mut av.pleased_blend, pleased_target, delta, FACE_BLEND_RATE);
            if av.talking {
                av.talk_elapsed += delta.clamp(0.0, 0.1);
                av.mouth = mouth_pose_at(av.talk_elapsed);
            } else {
                av.mouth = MouthCue::Rest;
            }
            widget.queue_draw();
            if !(ax || ay || at || ap || av.talking || av.post_land_elapsed.is_some()) {
                av.tick_id = None;
                av.last_frame = None;
                return glib::ControlFlow::Break;
            }
            glib::ControlFlow::Continue
        });
        let mut av = avatar.borrow_mut();
        av.last_frame = None;
        av.tick_id = Some(tick);
        drop(av);
        area.queue_draw();
    }
}

fn set_characters_phase(inner: &Rc<RefCell<CompanionInner>>, phase: OrbPhase, talking: bool) {
    let (orbs, panel_avatar): (
        Vec<(gtk4::DrawingArea, Rc<RefCell<OrbState>>)>,
        Option<Rc<RefCell<PanelAvatar>>>,
    ) = {
        let st = inner.borrow();
        (
            st.orbs
                .iter()
                .map(|o| (o.area.clone(), Rc::clone(&o.state)))
                .collect(),
            st.panel.as_ref().map(|p| Rc::clone(&p.avatar)),
        )
    };
    for (area, state) in orbs {
        {
            let mut st = state.borrow_mut();
            st.phase = phase;
            st.talking = talking;
            if !talking {
                st.talk_elapsed = 0.0;
                st.mouth = MouthCue::Rest;
            }
        }
        animate_orb(&area, &state);
        area.queue_draw();
    }
    if let Some(av) = panel_avatar {
        let area = {
            let mut a = av.borrow_mut();
            a.phase = phase;
            a.talking = talking;
            if !talking {
                a.talk_elapsed = 0.0;
                a.mouth = MouthCue::Rest;
            }
            a.area.clone()
        };
        PanelAvatar::animate(&av);
        area.queue_draw();
    }
}

fn set_orbs_transferred(inner: &Rc<RefCell<CompanionInner>>, transferred: bool, pop_back: bool) {
    let orbs: Vec<(gtk4::DrawingArea, Rc<RefCell<OrbState>>)> = {
        let st = inner.borrow();
        st.orbs
            .iter()
            .map(|o| (o.area.clone(), Rc::clone(&o.state)))
            .collect()
    };
    for (area, state) in orbs {
        {
            let mut st = state.borrow_mut();
            st.transferred = transferred;
            if !transferred && pop_back && default_animations_enabled() {
                st.scale.snap(0.72);
                st.scale.retarget(1.0);
            }
        }
        animate_orb(&area, &state);
        area.queue_draw();
    }
}

fn cleanup_orb_timers(state: &Rc<RefCell<OrbState>>) {
    let mut st = state.borrow_mut();
    if let Some(tick) = st.tick_id.take() {
        tick.remove();
    }
    st.last_frame = None;
}

fn animate_orb(area: &gtk4::DrawingArea, state: &Rc<RefCell<OrbState>>) {
    if !default_animations_enabled() {
        {
            let mut st = state.borrow_mut();
            st.post_land_elapsed = None;
            let tx = st.x.target;
            let ty = st.y.target;
            let ts = st.scale.target;
            st.x.snap(tx);
            st.y.snap(ty);
            st.scale.snap(ts);
            st.think_blend = if st.phase == OrbPhase::Thinking { 1.0 } else { 0.0 };
            st.pleased_blend = if st.phase == OrbPhase::Pleased { 1.0 } else { 0.0 };
            st.mouth = MouthCue::Rest;
        }
        area.queue_draw();
        return;
    }

    let should_start = {
        let st = state.borrow();
        let think_target = if st.phase == OrbPhase::Thinking { 1.0 } else { 0.0 };
        let pleased_target = if st.phase == OrbPhase::Pleased { 1.0 } else { 0.0 };
        area.is_mapped()
            && st.tick_id.is_none()
            && (st.x.is_moving()
                || st.y.is_moving()
                || st.scale.is_moving()
                || st.talking
                || st.post_land_elapsed.is_some()
                || (st.think_blend - think_target).abs() > 0.002
                || (st.pleased_blend - pleased_target).abs() > 0.002)
    };
    if !should_start {
        return;
    }

    let weak_state = Rc::downgrade(state);
    let tick = area.add_tick_callback(move |widget, clock| {
        let Some(rc) = weak_state.upgrade() else {
            return glib::ControlFlow::Break;
        };
        let mut st = rc.borrow_mut();
        let now = clock.frame_time();
        let delta = st
            .last_frame
            .map(|prev| (now - prev) as f64 / 1_000_000.0)
            .unwrap_or(1.0 / 60.0);
        st.last_frame = Some(now);
        if let Some(elapsed) = st.post_land_elapsed {
            let next_t = elapsed + delta.clamp(0.0, 0.05);
            let (_dazzled, (lx, ly), blend) = post_land_pose(next_t);
            let tx = lx * (1.0 - blend) + st.cursor_target.0 * blend;
            let ty = ly * (1.0 - blend) + st.cursor_target.1 * blend;
            st.x.retarget(tx);
            st.y.retarget(ty);
            st.post_land_elapsed = if next_t >= POST_LAND_TOTAL_SECS {
                None
            } else {
                Some(next_t)
            };
        }
        let ax = st.x.step(delta);
        let ay = st.y.step(delta);
        let ascale = st.scale.step(delta);
        let think_target = if st.phase == OrbPhase::Thinking { 1.0 } else { 0.0 };
        let pleased_target = if st.phase == OrbPhase::Pleased { 1.0 } else { 0.0 };
        let at = step_blend(&mut st.think_blend, think_target, delta, FACE_BLEND_RATE);
        let ap = step_blend(&mut st.pleased_blend, pleased_target, delta, FACE_BLEND_RATE);
        if st.talking {
            st.talk_elapsed += delta.clamp(0.0, 0.1);
            st.mouth = mouth_pose_at(st.talk_elapsed);
        } else {
            st.mouth = MouthCue::Rest;
        }
        widget.queue_draw();
        if !(ax || ay || ascale || at || ap || st.talking || st.post_land_elapsed.is_some()) {
            st.tick_id = None;
            st.last_frame = None;
            return glib::ControlFlow::Break;
        }
        glib::ControlFlow::Continue
    });
    let mut st = state.borrow_mut();
    st.last_frame = None;
    st.tick_id = Some(tick);
    drop(st);
    area.queue_draw();
}

fn handle_orb_motion(area: &gtk4::DrawingArea, state: &Rc<RefCell<OrbState>>, x: f64, y: f64) {
    let dx = x - f64::from(area.width()) / 2.0;
    let dy = y - f64::from(area.height()) / 2.0;
    let (tx, ty, ts, _near) = orb_pointer_targets(dx, dy);

    {
        let mut st = state.borrow_mut();
        st.local_hover = true;
        st.cursor_target = (tx, ty);
        if st.post_land_elapsed.is_none() {
            st.x.retarget(tx);
            st.y.retarget(ty);
        }
        st.scale.retarget(ts);
    }
    animate_orb(area, state);
}

fn handle_orb_leave(area: &gtk4::DrawingArea, state: &Rc<RefCell<OrbState>>) {
    {
        let mut st = state.borrow_mut();
        st.local_hover = false;
        st.cursor_target = (0.0, 0.0);
        if st.post_land_elapsed.is_none() {
            st.x.retarget(0.0);
            st.y.retarget(0.0);
        }
        st.scale.retarget(1.0);
    }
    animate_orb(area, state);
}

fn draw_orb(st: &OrbState, cr: &cairo::Context, width: f64, height: f64) {
    if st.transferred {
        return;
    }
    st.draw_count.set(st.draw_count.get().saturating_add(1));
    let (palette, avatar_style) = st
        .controller
        .upgrade()
        .map(|c| {
            let inner = c.borrow();
            (inner.palette.clone(), inner.preferences.avatar.clone())
        })
        .unwrap_or_else(|| (Palette::default(), "mochi".to_owned()));

    let (dazzle_blend, anim_t) = match st.post_land_elapsed {
        Some(t) => {
            let dz = post_land_pose(t).0;
            if dz > 0.001 {
                (dz, post_land_dazzle_time(0.35, t))
            } else {
                (0.0, st.talk_elapsed)
            }
        }
        None => (0.0, st.talk_elapsed),
    };

    draw_character(
        cr,
        width / 2.0 + st.x.value,
        height / 2.0 + st.y.value,
        st.scale.value,
        (st.x.value * 0.28, st.y.value * 0.35),
        st.phase,
        st.mouth,
        anim_t,
        0.0,
        dazzle_blend,
        st.think_blend,
        st.pleased_blend,
        &avatar_style,
        &palette,
    );
}

/// Callback returning `(app_class, window_title)` for active window context sharing.
pub type ActiveWindowProvider = Box<dyn Fn() -> Option<(String, String)>>;

/// Callback returning `(top_margin, preview, panel_height)` for a monitor's bar popup.
pub type PopupMetricsProvider = Box<dyn Fn(Option<&gdk4::Monitor>) -> (i32, bool, i32)>;

/// Optional hooks allowing the main shell to integrate bar refresh, context, layout margins, and popup hosting.
#[derive(Default)]
pub struct CompanionHooks {
    pub on_refresh: Option<Box<dyn Fn()>>,
    pub active_window: Option<ActiveWindowProvider>,
    pub popup_top_margin: Option<PopupMetricsProvider>,
    pub popup_manager: Option<PopupManager>,
}

struct PanelWidgets {
    window: gtk4::Window,
    backdrop: Option<gtk4::Window>,
    managed_by_popup: bool,
    panel_generation: u64,
    avatar: Rc<RefCell<PanelAvatar>>,
    health_badge: gtk4::Label,
    setup_banner: gtk4::Box,
    messages: gtk4::Box,
    scroll: gtk4::ScrolledWindow,
    auto_scroll: Rc<Cell<bool>>,
    programmatic_scroll: Rc<Cell<bool>>,
    scroll_bottom_btn: gtk4::Button,
    status: gtk4::Label,
    entry: gtk4::Entry,
    microphone: gtk4::Button,
    send_button: gtk4::Button,
}

struct FlagFilePair {
    stop_path: PathBuf,
    cancel_path: PathBuf,
}

impl FlagFilePair {
    fn create() -> Option<Self> {
        let dir = glib::user_runtime_dir();
        let _ = fs::create_dir_all(&dir);
        let seq = NEXT_FLAG_SEQ.fetch_add(1, Ordering::Relaxed);
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let prefix = format!("kanso-companion-{}-{seq}-{nanos}", std::process::id());
        Some(Self {
            stop_path: dir.join(format!("{prefix}.stop")),
            cancel_path: dir.join(format!("{prefix}.cancel")),
        })
    }

    fn touch(path: &Path) {
        if let Ok(mut f) = OpenOptions::new()
            .create(true)
            .write(true)
            .truncate(false)
            .mode(0o600)
            .open(path)
        {
            let _ = f.flush();
        }
    }
}

impl Drop for FlagFilePair {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.stop_path);
        let _ = fs::remove_file(&self.cancel_path);
    }
}

struct CompanionInner {
    paths: RepoPaths,
    app: Option<gtk4::Application>,
    palette: Palette,
    preferences: CompanionPreferences,
    hooks: CompanionHooks,
    session_key: String,
    conversation: Vec<TranscriptItem>,
    orbs: Vec<CompanionOrb>,
    panel: Option<PanelWidgets>,
    pointer_timer: Option<glib::SourceId>,
    pointer_in_flight: bool,
    hypr_monitors: Vec<(String, f64, f64)>,
    voice_flags: Option<Arc<FlagFilePair>>,
    stream_cancel: Option<Arc<AtomicBool>>,
    tts_cancel: Option<Arc<AtomicBool>>,
    active_speak_btn: Option<gtk4::Button>,
    pending_stream_text: String,
    pending_stream_status: String,
    pending_bubble: Option<(gtk4::Box, gtk4::Label, gtk4::Box, gtk4::ScrolledWindow)>,
    queued_prompt: Option<String>,
    health_base_text: String,
    auto_send_after_listen: bool,
    listening: bool,
    streaming: bool,
    speaking: bool,
    session_labeled: bool,
    closed: bool,
    panel_generation: u64,
    stream_generation: u64,
}

impl CompanionInner {
    fn open_new_generation(&mut self) -> u64 {
        if let Some(flags) = self.voice_flags.take() {
            FlagFilePair::touch(&flags.cancel_path);
        }
        self.listening = false;
        self.auto_send_after_listen = false;
        self.pending_bubble = None;
        self.panel_generation = self.panel_generation.saturating_add(1);
        self.panel_generation
    }

    fn cancel_active_work(&mut self) {
        if let Some(flags) = self.voice_flags.take() {
            FlagFilePair::touch(&flags.cancel_path);
        }
        if let Some(cancel) = self.stream_cancel.take() {
            cancel.store(true, Ordering::Relaxed);
        }
        if let Some(cancel) = self.tts_cancel.take() {
            cancel.store(true, Ordering::Relaxed);
        }
        self.pending_stream_text.clear();
        self.pending_stream_status.clear();
        self.pending_bubble = None;
        self.queued_prompt = None;
        self.streaming = false;
        self.listening = false;
        self.auto_send_after_listen = false;
        self.speaking = false;
        self.stream_generation = self.stream_generation.saturating_add(1);
    }

    /// Detach the popup surface on close without cancelling an in-flight OpenClaw stream.
    fn detach_panel_for_close(&mut self) {
        if let Some(flags) = self.voice_flags.take() {
            FlagFilePair::touch(&flags.cancel_path);
        }
        self.listening = false;
        self.auto_send_after_listen = false;
        self.pending_bubble = None;
        self.panel_generation = self.panel_generation.saturating_add(1);
    }

    #[cfg(test)]
    fn reset_in_flight_for_close(&mut self) {
        self.cancel_active_work();
        self.panel_generation = self.panel_generation.saturating_add(1);
    }

    fn generation_matches(&self, generation: u64, has_panel: bool) -> bool {
        !self.closed && has_panel && self.panel_generation == generation
    }

    fn is_active_generation(&self, generation: u64) -> bool {
        self.generation_matches(generation, self.panel.is_some())
    }

    fn is_active_stream(&self, stream_gen: u64) -> bool {
        !self.closed && self.streaming && self.stream_generation == stream_gen
    }
}

/// Companion controller owning bar orbs, wide-screen eye tracking, flight overlay, and popup panel.
pub struct CompanionController {
    inner: Rc<RefCell<CompanionInner>>,
}

impl CompanionController {
    pub fn new(
        paths: RepoPaths,
        app: Option<gtk4::Application>,
        palette: Palette,
        hooks: CompanionHooks,
    ) -> Self {
        let preferences = read_companion_preferences(&paths);
        let cfg = OpenClawConfig::load_default();
        let session_key = if preferences.enabled {
            load_or_create_session(&cfg.state_dir)
        } else {
            String::new()
        };
        let inner = Rc::new(RefCell::new(CompanionInner {
            paths,
            app,
            palette,
            preferences,
            hooks,
            session_key,
            conversation: Vec::new(),
            orbs: Vec::new(),
            panel: None,
            pointer_timer: None,
            pointer_in_flight: false,
            hypr_monitors: Vec::new(),
            voice_flags: None,
            stream_cancel: None,
            tts_cancel: None,
            active_speak_btn: None,
            pending_stream_text: String::new(),
            pending_stream_status: String::new(),
            pending_bubble: None,
            queued_prompt: None,
            health_base_text: String::new(),
            auto_send_after_listen: false,
            listening: false,
            streaming: false,
            speaking: false,
            session_labeled: false,
            closed: false,
            panel_generation: 0,
            stream_generation: 0,
        }));
        if inner.borrow().preferences.enabled && inner.borrow().app.is_some() {
            schedule_pointer_poll(&inner, 160);
        }
        Self { inner }
    }

    pub fn is_enabled(&self) -> bool {
        self.inner.borrow().preferences.enabled
    }

    pub fn orb(&self, monitor: Option<gdk4::Monitor>) -> CompanionOrb {
        let prefs = self.inner.borrow().preferences.clone();
        let orb = CompanionOrb::new(Rc::downgrade(&self.inner), monitor, &prefs);
        self.inner.borrow_mut().orbs.push(CompanionOrb {
            area: orb.area.clone(),
            state: Rc::clone(&orb.state),
        });
        if prefs.enabled {
            schedule_pointer_poll(&self.inner, 140);
        }
        orb
    }

    pub fn set_palette(&self, palette: Palette) {
        let mut st = self.inner.borrow_mut();
        if st.palette == palette {
            return;
        }
        st.palette = palette;
        for orb in &st.orbs {
            orb.area.queue_draw();
        }
        if let Some(p) = &st.panel {
            p.avatar.borrow().area.queue_draw();
        }
    }

    pub fn refresh(&self) {
        let prefs = {
            let st = self.inner.borrow();
            read_companion_preferences(&st.paths)
        };
        {
            let mut st = self.inner.borrow_mut();
            st.preferences = prefs.clone();
            if prefs.enabled && st.session_key.is_empty() {
                let cfg = OpenClawConfig::load_default();
                st.session_key = load_or_create_session(&cfg.state_dir);
            }
            for orb in &st.orbs {
                orb.area.set_visible(prefs.enabled);
                orb.area.set_tooltip_text(None);
                orb.area.queue_draw();
            }
            if !prefs.enabled
                && let Some(timer) = st.pointer_timer.take()
            {
                timer.remove();
            }
        }
        if prefs.enabled {
            schedule_pointer_poll(&self.inner, 140);
        }
        close_panel_inner(&self.inner);
        if let Some(cb) = &self.inner.borrow().hooks.on_refresh {
            cb();
        }
    }

    pub fn open(
        &self,
        monitor: Option<gdk4::Monitor>,
        anchor: Option<gtk4::Widget>,
        keyboard: bool,
        voice: bool,
        toggle: bool,
    ) {
        open_inner(&self.inner, monitor, anchor, keyboard, voice, toggle);
    }

    pub fn close_panel(&self) {
        close_panel_inner(&self.inner);
    }

    pub fn close(&self) {
        {
            let mut st = self.inner.borrow_mut();
            st.closed = true;
            if let Some(timer) = st.pointer_timer.take() {
                timer.remove();
            }
            st.cancel_active_work();
        }
        close_panel_inner(&self.inner);
        let orbs = std::mem::take(&mut self.inner.borrow_mut().orbs);
        for orb in orbs {
            orb.close();
        }
    }
}

impl Drop for CompanionController {
    fn drop(&mut self) {
        self.close();
    }
}

fn schedule_pointer_poll(inner: &Rc<RefCell<CompanionInner>>, delay_ms: u64) {
    let mut st = inner.borrow_mut();
    if st.closed || !st.preferences.enabled || st.pointer_timer.is_some() || st.pointer_in_flight {
        return;
    }
    let weak = Rc::downgrade(inner);
    let id = glib::timeout_add_local_once(Duration::from_millis(delay_ms), move || {
        if let Some(rc) = weak.upgrade() {
            rc.borrow_mut().pointer_timer = None;
            poll_pointer_once(&rc);
        }
    });
    st.pointer_timer = Some(id);
}

fn poll_pointer_once(inner: &Rc<RefCell<CompanionInner>>) {
    let need_monitors = {
        let mut st = inner.borrow_mut();
        if st.closed || !st.preferences.enabled || st.orbs.is_empty() || !default_animations_enabled()
        {
            return;
        }
        st.pointer_in_flight = true;
        st.hypr_monitors.is_empty()
    };

    let runtime_dir = glib::user_runtime_dir();
    let inner_done = Rc::clone(inner);
    glib::MainContext::default().spawn_local(async move {
        let res = gio::spawn_blocking(move || {
            let hypr = HyprlandClient::from_env(&runtime_dir);
            let cursor = hypr.cursor_pos().ok()?;
            let monitors = if need_monitors {
                hypr.monitors().ok().map(|ms| {
                    ms.into_iter()
                        .map(|m| (m.name, f64::from(m.x), f64::from(m.y)))
                        .collect::<Vec<_>>()
                })
            } else {
                None
            };
            Some((cursor.x, cursor.y, monitors))
        })
        .await;

        let mut next_interval = 140_u64;
        if let Ok(Some((px, py, maybe_mons))) = res {
            let mut st = inner_done.borrow_mut();
            st.pointer_in_flight = false;
            if st.closed || !st.preferences.enabled {
                return;
            }
            if let Some(mons) = maybe_mons {
                st.hypr_monitors = mons;
            }
            let mon_origins = st.hypr_monitors.clone();

            // Update each bar orb's passive gaze (when cursor isn't directly inside the orb).
            let mut orb_updates = Vec::new();
            for orb in &st.orbs {
                if let Some((lx, ly)) = orb.monitor_local_center()
                    && let Some(mon) = orb.state.borrow().monitor.clone()
                {
                    let geo = mon.geometry();
                    let connector = mon.connector().map(|s| s.to_string()).unwrap_or_default();
                    let (ox, oy) = mon_origins
                        .iter()
                        .find(|(name, _, _)| *name == connector)
                        .map(|(_, x, y)| (*x, *y))
                        .unwrap_or((f64::from(geo.x()), f64::from(geo.y())));
                    let center = (ox + lx, oy + ly);
                    let mon_size = (f64::from(geo.width()), f64::from(geo.height()));
                    next_interval = next_interval.min(pointer_poll_interval((px, py), center, mon_size));
                    // Balanced 4-direction tracking works across Top, Bottom, Left, and Right bars.
                    let (gx, gy) = tracking_target((px, py), center, mon_size, true);
                    orb_updates.push((orb.area.clone(), Rc::clone(&orb.state), gx, gy));
                }
            }

            // Update open popup header avatar gaze (balanced in all 4 directions).
            let panel_update = if let Some(panel) = &st.panel {
                let av = Rc::clone(&panel.avatar);
                let av_area = av.borrow().area.clone();
                if let Some(mon) = LayerShell::monitor(&panel.window)
                    && let Some((lx, ly)) = widget_monitor_center(&panel.window, &av_area, &mon)
                {
                    let geo = mon.geometry();
                    let connector = mon.connector().map(|s| s.to_string()).unwrap_or_default();
                    let (ox, oy) = mon_origins
                        .iter()
                        .find(|(name, _, _)| *name == connector)
                        .map(|(_, x, y)| (*x, *y))
                        .unwrap_or((f64::from(geo.x()), f64::from(geo.y())));
                    let cx = ox + lx;
                    let cy = oy + ly;
                    let mon_size = (f64::from(geo.width()), f64::from(geo.height()));
                    next_interval =
                        next_interval.min(pointer_poll_interval((px, py), (cx, cy), mon_size));
                    let (gx, gy) = tracking_target((px, py), (cx, cy), mon_size, true);
                    Some((av, gx, gy))
                } else {
                    None
                }
            } else {
                None
            };
            drop(st);

            for (area, state, gx, gy) in orb_updates {
                let mut should_anim = false;
                {
                    let mut ost = state.borrow_mut();
                    if !ost.local_hover && !ost.transferred {
                        let tx = gx * 9.5;
                        let ty = gy * 4.5;
                        ost.cursor_target = (tx, ty);
                        if ost.post_land_elapsed.is_none()
                            && ((ost.x.target - tx).abs() > 0.08
                                || (ost.y.target - ty).abs() > 0.08)
                        {
                            ost.x.retarget(tx);
                            ost.y.retarget(ty);
                            should_anim = true;
                        }
                    }
                }
                if should_anim {
                    animate_orb(&area, &state);
                }
            }

            if let Some((av, gx, gy)) = panel_update {
                let mut should_anim = false;
                {
                    let mut a = av.borrow_mut();
                    let tx = gx * 10.5;
                    let ty = gy * 5.5;
                    a.cursor_target = (tx, ty);
                    if a.post_land_elapsed.is_none()
                        && ((a.x.target - tx).abs() > 0.08 || (a.y.target - ty).abs() > 0.08)
                    {
                        a.x.retarget(tx);
                        a.y.retarget(ty);
                        should_anim = true;
                    }
                }
                if should_anim {
                    PanelAvatar::animate(&av);
                }
            }
        } else {
            inner_done.borrow_mut().pointer_in_flight = false;
            next_interval = 400;
        }

        schedule_pointer_poll(&inner_done, next_interval);
    });
}

fn find_orb_for_monitor(st: &CompanionInner, monitor: Option<&gdk4::Monitor>) -> Option<usize> {
    for (idx, orb) in st.orbs.iter().enumerate() {
        let matches = match (orb.state.borrow().monitor.as_ref(), monitor) {
            (Some(a), Some(b)) => a == b,
            _ => monitor.is_none(),
        };
        if matches {
            return Some(idx);
        }
    }
    (!st.orbs.is_empty()).then_some(0)
}

fn launch_script_async(paths: &RepoPaths, script_name: &str, args: &[&str]) {
    let mut argv = vec![paths.script(script_name).to_string_lossy().into_owned()];
    argv.extend(args.iter().map(|s| (*s).to_string()));
    launch_async(argv, None, |_| {});
}

fn launch_python_script_async(paths: &RepoPaths, script_name: &str, args: &[&str]) {
    let mut argv = vec![
        "python3".to_owned(),
        paths.script(script_name).to_string_lossy().into_owned(),
    ];
    argv.extend(args.iter().map(|s| (*s).to_string()));
    launch_async(argv, None, |_| {});
}

fn ensure_session_key(inner: &Rc<RefCell<CompanionInner>>) -> String {
    let mut st = inner.borrow_mut();
    if st.session_key.is_empty() {
        let cfg = OpenClawConfig::load_default();
        st.session_key = load_or_create_session(&cfg.state_dir);
    }
    st.session_key.clone()
}

fn handoff_to_openclaw_tui(inner: &Rc<RefCell<CompanionInner>>) {
    let session = ensure_session_key(inner);
    let paths = inner.borrow().paths.clone();
    launch_python_script_async(&paths, "openclaw_runtime.py", &["launch-tui", &session]);
    close_panel_inner(inner);
}

fn handoff_to_control_ui(inner: &Rc<RefCell<CompanionInner>>) {
    let (has_chat, paths) = {
        let st = inner.borrow();
        (!st.conversation.is_empty() || st.streaming, st.paths.clone())
    };
    if has_chat {
        let session = ensure_session_key(inner);
        launch_python_script_async(&paths, "openclaw_runtime.py", &["launch-ui", &session]);
    } else {
        launch_python_script_async(&paths, "openclaw_runtime.py", &["launch-ui", "--sidebar"]);
    }
    close_panel_inner(inner);
}

fn start_new_session_inner(inner: &Rc<RefCell<CompanionInner>>) {
    let cfg = OpenClawConfig::load_default();
    let new_key = reset_session(&cfg.state_dir);
    let panel_parts = {
        let mut st = inner.borrow_mut();
        st.cancel_active_work();
        st.session_key = new_key;
        st.session_labeled = false;
        st.conversation.clear();
        st.panel.as_ref().map(|p| {
            p.status.set_text("Started a new session.");
            (
                p.messages.clone(),
                p.scroll.clone(),
                p.entry.clone(),
                p.setup_banner.is_visible(),
            )
        })
    };
    set_characters_phase(inner, OrbPhase::Idle, false);
    if let Some((mbox, scroll, entry, banner_visible)) = panel_parts {
        while let Some(child) = mbox.first_child() {
            mbox.remove(&child);
        }
        scroll.set_visible(!banner_visible);
        entry.grab_focus();
    }
    update_controls_inner(inner);
}

struct BuiltCompanionCard {
    avatar: Rc<RefCell<PanelAvatar>>,
    health_badge: gtk4::Label,
    setup_banner: gtk4::Box,
    messages: gtk4::Box,
    scroll: gtk4::ScrolledWindow,
    auto_scroll: Rc<Cell<bool>>,
    programmatic_scroll: Rc<Cell<bool>>,
    scroll_bottom_btn: gtk4::Button,
    status: gtk4::Label,
    entry: gtk4::Entry,
    microphone: gtk4::Button,
    send_button: gtk4::Button,
}

fn find_openclaw_icon_path() -> Option<std::path::PathBuf> {
    let home = glib::home_dir();
    let direct = [
        home.join(".local/share/icons/hicolor/scalable/apps/openclaw.svg"),
        home.join(".local/share/icons/hicolor/256x256/apps/openclaw.png"),
    ];
    if let Some(found) = direct.into_iter().find(|p| p.is_file()) {
        return Some(found);
    }
    // Fall back directly to the installed OpenClaw package's official MIT mascot so the icon is
    // accurate even before ensure_user_service refreshes ~/.local/share/icons.
    let root = home.join(".local/share/kanso/openclaw");
    if let Ok(entries) = std::fs::read_dir(&root) {
        for entry in entries.flatten() {
            let pkg = entry.path().join("node_modules/openclaw/dist/control-ui");
            for rel in ["apple-touch-icon.png", "favicon.svg"] {
                let candidate = pkg.join(rel);
                if candidate.is_file() {
                    return Some(candidate);
                }
            }
        }
    }
    None
}

/// Clean upward-arrow send glyph (↑) with uniform aspect ratio so circular buttons never stretch it.
fn make_send_arrow_icon(palette: &Palette) -> gtk4::DrawingArea {
    let fg = parse_hex_rgb_f64(&palette.fg).unwrap_or((0.95, 0.98, 1.0));
    let da = gtk4::DrawingArea::new();
    da.set_content_width(16);
    da.set_content_height(16);
    da.set_halign(gtk4::Align::Center);
    da.set_valign(gtk4::Align::Center);
    da.set_draw_func(move |_, cr, w, h| {
        let size = f64::from(w.min(h)).max(1.0);
        let ox = (f64::from(w) - size) / 2.0;
        let oy = (f64::from(h) - size) / 2.0;
        let s = size / 16.0;
        let _ = cr.save();
        cr.translate(ox, oy);
        cr.scale(s, s);
        cr.set_source_rgba(fg.0, fg.1, fg.2, 0.95);
        cr.set_line_cap(cairo::LineCap::Round);
        cr.set_line_join(cairo::LineJoin::Round);
        cr.set_line_width(1.85);
        cr.move_to(8.0, 12.6);
        cr.line_to(8.0, 3.6);
        let _ = cr.stroke();
        cr.move_to(4.2, 7.2);
        cr.line_to(8.0, 3.4);
        cr.line_to(11.8, 7.2);
        let _ = cr.stroke();
        let _ = cr.restore();
    });
    da
}

/// Clean solid rounded square stop glyph (uniform aspect ratio, no surrounding ring).
fn make_stop_square_icon_rgb(rgb: (f64, f64, f64)) -> gtk4::DrawingArea {
    let da = gtk4::DrawingArea::new();
    da.set_content_width(16);
    da.set_content_height(16);
    da.set_halign(gtk4::Align::Center);
    da.set_valign(gtk4::Align::Center);
    da.set_draw_func(move |_, cr, w, h| {
        let size = f64::from(w.min(h)).max(1.0);
        let ox = (f64::from(w) - size) / 2.0;
        let oy = (f64::from(h) - size) / 2.0;
        let s = size / 16.0;
        let _ = cr.save();
        cr.translate(ox, oy);
        cr.scale(s, s);
        cr.set_source_rgba(rgb.0, rgb.1, rgb.2, 0.95);
        let x = 4.2;
        let y = 4.2;
        let box_s = 7.6;
        let r = 1.6;
        cr.new_sub_path();
        cr.arc(x + box_s - r, y + r, r, -PI / 2.0, 0.0);
        cr.arc(x + box_s - r, y + box_s - r, r, 0.0, PI / 2.0);
        cr.arc(x + r, y + box_s - r, r, PI / 2.0, PI);
        cr.arc(x + r, y + r, r, PI, 3.0 * PI / 2.0);
        cr.close_path();
        let _ = cr.fill();
        let _ = cr.restore();
    });
    da
}

fn make_stop_square_icon(palette: &Palette) -> gtk4::DrawingArea {
    let fg = parse_hex_rgb_f64(&palette.fg).unwrap_or((0.95, 0.98, 1.0));
    make_stop_square_icon_rgb(fg)
}

/// Aesthetic layered two-sheets copy glyph.
fn make_copy_icon(palette: &Palette) -> gtk4::DrawingArea {
    let fg = parse_hex_rgb_f64(&palette.fg).unwrap_or((0.95, 0.98, 1.0));
    let da = gtk4::DrawingArea::new();
    da.set_content_width(15);
    da.set_content_height(15);
    da.set_halign(gtk4::Align::Center);
    da.set_valign(gtk4::Align::Center);
    da.set_draw_func(move |_, cr, w, h| {
        let size = f64::from(w.min(h)).max(1.0);
        let ox = (f64::from(w) - size) / 2.0;
        let oy = (f64::from(h) - size) / 2.0;
        let s = size / 16.0;
        let _ = cr.save();
        cr.translate(ox, oy);
        cr.scale(s, s);
        cr.set_source_rgba(fg.0, fg.1, fg.2, 0.88);
        cr.set_line_width(1.35);
        cr.set_line_cap(cairo::LineCap::Round);
        cr.set_line_join(cairo::LineJoin::Round);
        // Back sheet (top-left L-edge)
        cr.move_to(5.5, 11.2);
        cr.line_to(3.6, 11.2);
        cr.curve_to(2.8, 11.2, 2.3, 10.7, 2.3, 9.9);
        cr.line_to(2.3, 3.6);
        cr.curve_to(2.3, 2.8, 2.8, 2.3, 3.6, 2.3);
        cr.line_to(9.9, 2.3);
        cr.curve_to(10.7, 2.3, 11.2, 2.8, 11.2, 3.6);
        cr.line_to(11.2, 5.2);
        let _ = cr.stroke();
        // Front rounded sheet
        let (x, y, bw, bh, r) = (5.4, 5.4, 8.3, 8.3, 1.6);
        cr.new_sub_path();
        cr.arc(x + bw - r, y + r, r, -PI / 2.0, 0.0);
        cr.arc(x + bw - r, y + bh - r, r, 0.0, PI / 2.0);
        cr.arc(x + r, y + bh - r, r, PI / 2.0, PI);
        cr.arc(x + r, y + r, r, PI, 3.0 * PI / 2.0);
        cr.close_path();
        let _ = cr.stroke();
        let _ = cr.restore();
    });
    da
}

/// Crisp checkmark shown briefly after copying a message.
fn make_check_icon(palette: &Palette) -> gtk4::DrawingArea {
    let fg = parse_hex_rgb_f64(&palette.primary).unwrap_or((0.38, 0.84, 0.96));
    let da = gtk4::DrawingArea::new();
    da.set_content_width(15);
    da.set_content_height(15);
    da.set_halign(gtk4::Align::Center);
    da.set_valign(gtk4::Align::Center);
    da.set_draw_func(move |_, cr, w, h| {
        let size = f64::from(w.min(h)).max(1.0);
        let ox = (f64::from(w) - size) / 2.0;
        let oy = (f64::from(h) - size) / 2.0;
        let s = size / 16.0;
        let _ = cr.save();
        cr.translate(ox, oy);
        cr.scale(s, s);
        cr.set_source_rgba(fg.0, fg.1, fg.2, 0.96);
        cr.set_line_width(1.7);
        cr.set_line_cap(cairo::LineCap::Round);
        cr.set_line_join(cairo::LineJoin::Round);
        cr.move_to(3.3, 8.4);
        cr.line_to(6.6, 11.6);
        cr.line_to(12.8, 4.6);
        let _ = cr.stroke();
        let _ = cr.restore();
    });
    da
}

/// Clean circular retry/regenerate arrow glyph.
fn make_retry_icon(palette: &Palette) -> gtk4::DrawingArea {
    let fg = parse_hex_rgb_f64(&palette.fg).unwrap_or((0.95, 0.98, 1.0));
    let da = gtk4::DrawingArea::new();
    da.set_content_width(15);
    da.set_content_height(15);
    da.set_halign(gtk4::Align::Center);
    da.set_valign(gtk4::Align::Center);
    da.set_draw_func(move |_, cr, w, h| {
        let size = f64::from(w.min(h)).max(1.0);
        let ox = (f64::from(w) - size) / 2.0;
        let oy = (f64::from(h) - size) / 2.0;
        let s = size / 16.0;
        let _ = cr.save();
        cr.translate(ox, oy);
        cr.scale(s, s);
        cr.set_source_rgba(fg.0, fg.1, fg.2, 0.88);
        cr.set_line_width(1.4);
        cr.set_line_cap(cairo::LineCap::Round);
        cr.set_line_join(cairo::LineJoin::Round);
        cr.arc(8.0, 8.0, 4.9, 0.45, TAU - 0.55);
        let _ = cr.stroke();
        // Arrowhead at top-right of arc
        cr.move_to(9.8, 3.0);
        cr.line_to(12.5, 4.3);
        cr.line_to(11.3, 6.8);
        let _ = cr.stroke();
        let _ = cr.restore();
    });
    da
}

/// Clean speaker glyph for voice playback.
fn make_speaker_icon(palette: &Palette) -> gtk4::DrawingArea {
    let fg = parse_hex_rgb_f64(&palette.fg).unwrap_or((0.95, 0.98, 1.0));
    let da = gtk4::DrawingArea::new();
    da.set_content_width(15);
    da.set_content_height(15);
    da.set_halign(gtk4::Align::Center);
    da.set_valign(gtk4::Align::Center);
    da.set_draw_func(move |_, cr, w, h| {
        let size = f64::from(w.min(h)).max(1.0);
        let ox = (f64::from(w) - size) / 2.0;
        let oy = (f64::from(h) - size) / 2.0;
        let s = size / 16.0;
        let _ = cr.save();
        cr.translate(ox, oy);
        cr.scale(s, s);
        cr.set_source_rgba(fg.0, fg.1, fg.2, 0.88);
        cr.set_line_width(1.35);
        cr.set_line_cap(cairo::LineCap::Round);
        cr.set_line_join(cairo::LineJoin::Round);
        // Speaker body
        cr.move_to(2.6, 6.2);
        cr.line_to(5.2, 6.2);
        cr.line_to(8.4, 3.5);
        cr.line_to(8.4, 12.5);
        cr.line_to(5.2, 9.8);
        cr.line_to(2.6, 9.8);
        cr.close_path();
        let _ = cr.stroke();
        // Two gentle sound wave arcs
        cr.new_sub_path();
        cr.arc(8.8, 8.0, 2.6, -0.78, 0.78);
        let _ = cr.stroke();
        cr.new_sub_path();
        cr.arc(8.8, 8.0, 4.8, -0.72, 0.72);
        let _ = cr.stroke();
        let _ = cr.restore();
    });
    da
}

/// Clean downward-arrow glyph (↓) for the floating scroll-to-bottom button.
fn make_down_arrow_icon(palette: &Palette) -> gtk4::DrawingArea {
    let fg = parse_hex_rgb_f64(&palette.fg).unwrap_or((0.95, 0.98, 1.0));
    let da = gtk4::DrawingArea::new();
    da.set_content_width(15);
    da.set_content_height(15);
    da.set_halign(gtk4::Align::Center);
    da.set_valign(gtk4::Align::Center);
    da.set_draw_func(move |_, cr, w, h| {
        let size = f64::from(w.min(h)).max(1.0);
        let ox = (f64::from(w) - size) / 2.0;
        let oy = (f64::from(h) - size) / 2.0;
        let s = size / 16.0;
        let _ = cr.save();
        cr.translate(ox, oy);
        cr.scale(s, s);
        cr.set_source_rgba(fg.0, fg.1, fg.2, 0.95);
        cr.set_line_width(1.75);
        cr.set_line_cap(cairo::LineCap::Round);
        cr.set_line_join(cairo::LineJoin::Round);
        cr.move_to(8.0, 3.4);
        cr.line_to(8.0, 12.2);
        let _ = cr.stroke();
        cr.move_to(4.3, 8.8);
        cr.line_to(8.0, 12.4);
        cr.line_to(11.7, 8.8);
        let _ = cr.stroke();
        let _ = cr.restore();
    });
    da
}

/// Clean checkmark glyph (✓) for copy confirmation and command approval allow buttons.
fn make_check_icon_rgb(rgb: (f64, f64, f64)) -> gtk4::DrawingArea {
    let da = gtk4::DrawingArea::new();
    da.set_content_width(15);
    da.set_content_height(15);
    da.set_halign(gtk4::Align::Center);
    da.set_valign(gtk4::Align::Center);
    da.set_draw_func(move |_, cr, w, h| {
        let size = f64::from(w.min(h)).max(1.0);
        let ox = (f64::from(w) - size) / 2.0;
        let oy = (f64::from(h) - size) / 2.0;
        let s = size / 16.0;
        let _ = cr.save();
        cr.translate(ox, oy);
        cr.scale(s, s);
        cr.set_source_rgba(rgb.0, rgb.1, rgb.2, 0.96);
        cr.set_line_width(1.9);
        cr.set_line_cap(cairo::LineCap::Round);
        cr.set_line_join(cairo::LineJoin::Round);
        cr.move_to(3.0, 8.4);
        cr.line_to(6.4, 11.8);
        cr.line_to(13.0, 4.4);
        let _ = cr.stroke();
        let _ = cr.restore();
    });
    da
}

/// Clean cross glyph (✕) for command approval deny buttons.
fn make_cross_icon_rgb(rgb: (f64, f64, f64)) -> gtk4::DrawingArea {
    let da = gtk4::DrawingArea::new();
    da.set_content_width(15);
    da.set_content_height(15);
    da.set_halign(gtk4::Align::Center);
    da.set_valign(gtk4::Align::Center);
    da.set_draw_func(move |_, cr, w, h| {
        let size = f64::from(w.min(h)).max(1.0);
        let ox = (f64::from(w) - size) / 2.0;
        let oy = (f64::from(h) - size) / 2.0;
        let s = size / 16.0;
        let _ = cr.save();
        cr.translate(ox, oy);
        cr.scale(s, s);
        cr.set_source_rgba(rgb.0, rgb.1, rgb.2, 0.96);
        cr.set_line_width(1.85);
        cr.set_line_cap(cairo::LineCap::Round);
        cr.move_to(4.0, 4.0);
        cr.line_to(12.0, 12.0);
        cr.move_to(12.0, 4.0);
        cr.line_to(4.0, 12.0);
        let _ = cr.stroke();
        let _ = cr.restore();
    });
    da
}

/// Larger 84×84 3D dotted Thinking Orb (MIT-licensed port of `Jakubantalik/thinking-orbs`)
/// paired with a rotating, dry-humored terminal-styled thinking status quip.
fn make_thinking_indicator(palette: &Palette, style_name: &str) -> gtk4::Box {
    let style = crate::ui::thinking_orbs::ThinkingOrbStyle::from_name(style_name);
    let palette_draw = palette.clone();
    let row = gtk4::Box::builder()
        .orientation(gtk4::Orientation::Horizontal)
        .spacing(12)
        .halign(gtk4::Align::Start)
        .valign(gtk4::Align::Center)
        .build();
    row.add_css_class("companion-thinking-row");

    let da = gtk4::DrawingArea::new();
    da.set_content_width(84);
    da.set_content_height(84);
    da.set_halign(gtk4::Align::Start);
    da.set_valign(gtk4::Align::Center);

    let start_us = Rc::new(Cell::new(0_i64));
    let phase = Rc::new(Cell::new(0.0_f64));
    let phase_draw = Rc::clone(&phase);

    da.set_draw_func(move |_, cr, w, h| {
        crate::ui::thinking_orbs::draw_thinking_orb(
            cr,
            f64::from(w),
            f64::from(h),
            phase_draw.get(),
            style,
            crate::ui::thinking_orbs::OrbTuning::Chat,
            &palette_draw,
        );
    });

    if default_animations_enabled() {
        let phase_tick = Rc::clone(&phase);
        let start_tick = Rc::clone(&start_us);
        let row_weak = row.downgrade();
        da.add_tick_callback(move |widget, clock| {
            let still_shown = row_weak.upgrade().is_some_and(|r| r.is_visible());
            if !still_shown || !widget.is_visible() {
                return glib::ControlFlow::Break;
            }
            let now = clock.frame_time();
            let s = start_tick.get();
            let elapsed = if s == 0 {
                start_tick.set(now);
                0.0
            } else {
                (now - s) as f64 / 1_000_000.0
            };
            phase_tick.set(elapsed);
            widget.queue_draw();
            glib::ControlFlow::Continue
        });
    }
    da.queue_draw();
    row.append(&da);

    let initial_quip = pick_thinking_quip(None);
    let quip_label = gtk4::Label::builder()
        .label(initial_quip)
        .xalign(0.0)
        .valign(gtk4::Align::Center)
        .ellipsize(pango::EllipsizeMode::End)
        .max_width_chars(44)
        .build();
    quip_label.add_css_class("companion-thinking-text");
    row.append(&quip_label);

    let quip_weak = quip_label.downgrade();
    let row_timer_weak = row.downgrade();
    glib::timeout_add_local(Duration::from_millis(3600), move || {
        let Some(r) = row_timer_weak.upgrade() else {
            return glib::ControlFlow::Break;
        };
        if !r.is_visible() || r.parent().is_none() {
            return glib::ControlFlow::Break;
        }
        let Some(lbl) = quip_weak.upgrade() else {
            return glib::ControlFlow::Break;
        };
        let current = lbl.text();
        lbl.set_text(pick_thinking_quip(Some(current.as_str())));
        glib::ControlFlow::Continue
    });

    row
}

fn set_health_badge_visible_text(badge: &gtk4::Label, text: &str) {
    let trimmed = text.trim();
    badge.set_text(trimmed);
    badge.set_visible(!trimmed.is_empty());
}

fn find_ancestor_bar_row(widget: &gtk4::Widget) -> Option<gtk4::Widget> {
    let mut current = Some(widget.clone());
    while let Some(w) = current {
        if w.has_css_class("bar-row") {
            return Some(w);
        }
        current = w.parent();
    }
    None
}

fn populate_companion_card(
    inner: &Rc<RefCell<CompanionInner>>,
    card: &gtk4::Box,
    prefs: &CompanionPreferences,
    _paths: &RepoPaths,
    panel_height: i32,
) -> BuiltCompanionCard {
    let palette = inner.borrow().palette.clone();
    let header = gtk4::Box::builder()
        .orientation(gtk4::Orientation::Horizontal)
        .spacing(8)
        .build();

    let avatar = PanelAvatar::new(Rc::downgrade(inner));
    header.append(&avatar.borrow().area);

    let title_col = gtk4::Box::builder()
        .orientation(gtk4::Orientation::Vertical)
        .spacing(1)
        .hexpand(true)
        .valign(gtk4::Align::Center)
        .build();
    let title = gtk4::Label::builder()
        .label(&prefs.name)
        .xalign(0.0)
        .ellipsize(pango::EllipsizeMode::End)
        .max_width_chars(20)
        .build();
    title.add_css_class("notification-title");
    title_col.append(&title);

    let health_badge = gtk4::Label::builder()
        .label("")
        .xalign(0.0)
        .ellipsize(pango::EllipsizeMode::End)
        .max_width_chars(30)
        .visible(false)
        .build();
    health_badge.add_css_class("detail");
    health_badge.add_css_class("companion-health");
    title_col.append(&health_badge);
    header.append(&title_col);

    let openclaw_btn = gtk4::Button::builder()
        .tooltip_text("Open OpenClaw (/openclaw)")
        .valign(gtk4::Align::Center)
        .build();
    if let Some(icon_path) = find_openclaw_icon_path() {
        let img = gtk4::Image::from_file(&icon_path);
        img.set_pixel_size(16);
        openclaw_btn.set_child(Some(&img));
    } else {
        openclaw_btn.set_icon_name("window-new-symbolic");
    }
    openclaw_btn.add_css_class("companion-header-btn");
    let weak_ui = Rc::downgrade(inner);
    openclaw_btn.connect_clicked(move |_| {
        if let Some(rc) = weak_ui.upgrade() {
            handoff_to_control_ui(&rc);
        }
    });
    header.append(&openclaw_btn);

    let new_btn = gtk4::Button::builder()
        .icon_name("list-add-symbolic")
        .tooltip_text("New conversation (/new)")
        .valign(gtk4::Align::Center)
        .build();
    new_btn.add_css_class("companion-header-btn");
    let weak_new = Rc::downgrade(inner);
    new_btn.connect_clicked(move |_| {
        if let Some(rc) = weak_new.upgrade() {
            start_new_session_inner(&rc);
        }
    });
    header.append(&new_btn);
    card.append(&header);

    let setup_banner = gtk4::Box::builder()
        .orientation(gtk4::Orientation::Vertical)
        .spacing(8)
        .visible(false)
        .build();
    setup_banner.add_css_class("companion-setup-banner");
    card.append(&setup_banner);

    let messages = gtk4::Box::builder()
        .orientation(gtk4::Orientation::Vertical)
        .spacing(10)
        .build();
    messages.add_css_class("companion-messages");
    let scroll = gtk4::ScrolledWindow::builder()
        .hscrollbar_policy(gtk4::PolicyType::Never)
        .vscrollbar_policy(gtk4::PolicyType::Automatic)
        .overlay_scrolling(false)
        .min_content_height(280)
        .max_content_height(companion_scroll_max_height(panel_height))
        .propagate_natural_height(true)
        .child(&messages)
        .build();

    let auto_scroll = Rc::new(Cell::new(true));
    let programmatic_scroll = Rc::new(Cell::new(false));
    let last_scroll_val = Rc::new(Cell::new(0.0_f64));
    let scroll_bottom_btn = gtk4::Button::builder()
        .tooltip_text("Jump to latest")
        .halign(gtk4::Align::End)
        .valign(gtk4::Align::End)
        .visible(false)
        .build();
    scroll_bottom_btn.set_child(Some(&make_down_arrow_icon(&palette)));
    scroll_bottom_btn.add_css_class("companion-scroll-bottom-btn");

    let vadj = scroll.vadjustment();
    // Whenever content height grows (sending a message or streaming tokens) while auto-scroll is
    // armed, schedule a guarded pin to the new bottom right after GTK's layout pass finishes.
    let auto_grow = Rc::clone(&auto_scroll);
    let prog_grow = Rc::clone(&programmatic_scroll);
    let last_grow = Rc::clone(&last_scroll_val);
    let btn_grow = scroll_bottom_btn.clone();
    vadj.connect_changed(move |adj| {
        if auto_grow.get() {
            let adj_weak = adj.downgrade();
            let auto_idle = Rc::clone(&auto_grow);
            let prog_idle = Rc::clone(&prog_grow);
            let last_idle = Rc::clone(&last_grow);
            let btn_idle = btn_grow.downgrade();
            glib::idle_add_local_once(move || {
                if auto_idle.get()
                    && let Some(a) = adj_weak.upgrade()
                {
                    let max_scroll = (a.upper() - a.page_size()).max(0.0);
                    prog_idle.set(true);
                    a.set_value(max_scroll);
                    last_idle.set(max_scroll);
                    prog_idle.set(false);
                    if let Some(b) = btn_idle.upgrade() {
                        b.set_visible(false);
                    }
                }
            });
        }
    });

    let auto_watch = Rc::clone(&auto_scroll);
    let prog_watch = Rc::clone(&programmatic_scroll);
    let last_watch = Rc::clone(&last_scroll_val);
    let btn_watch = scroll_bottom_btn.clone();
    vadj.connect_value_changed(move |adj| {
        let val = adj.value();
        if prog_watch.get() {
            last_watch.set(val);
            return;
        }
        let prev = last_watch.get();
        last_watch.set(val);
        let max_scroll = (adj.upper() - adj.page_size()).max(0.0);
        let at_bottom = max_scroll <= 4.0 || val >= max_scroll - 28.0;
        if at_bottom {
            auto_watch.set(true);
            btn_watch.set_visible(false);
        } else if val < prev - 1.0 {
            // Only disarm auto-scroll when the user explicitly scrolls UP, never when new content
            // grows `upper` underneath a stationary scrollbar.
            auto_watch.set(false);
            btn_watch.set_visible(true);
        }
    });

    let auto_click = Rc::clone(&auto_scroll);
    let prog_click = Rc::clone(&programmatic_scroll);
    let scroll_click = scroll.clone();
    let btn_click = scroll_bottom_btn.clone();
    scroll_bottom_btn.connect_clicked(move |_| {
        auto_click.set(true);
        btn_click.set_visible(false);
        scroll_to_bottom(&scroll_click, Some(&prog_click));
    });

    let chat_overlay = gtk4::Overlay::new();
    chat_overlay.set_child(Some(&scroll));
    chat_overlay.add_overlay(&scroll_bottom_btn);
    card.append(&chat_overlay);

    let status = gtk4::Label::builder()
        .xalign(0.0)
        .ellipsize(pango::EllipsizeMode::End)
        .max_width_chars(72)
        .visible(false)
        .build();
    status.add_css_class("detail");
    card.append(&status);

    let row = gtk4::Box::builder()
        .orientation(gtk4::Orientation::Horizontal)
        .spacing(6)
        .build();
    let entry = gtk4::Entry::builder()
        .placeholder_text("Ask anything, or /openclaw…")
        .hexpand(true)
        .max_length(MAX_INPUT_CHARS)
        .build();

    let weak_act = Rc::downgrade(inner);
    entry.connect_activate(move |_| {
        if let Some(rc) = weak_act.upgrade() {
            send_from_entry_inner(&rc);
        }
    });

    let focus_gesture = gtk4::GestureClick::new();
    focus_gesture.set_propagation_phase(gtk4::PropagationPhase::Capture);
    let weak_focus = Rc::downgrade(inner);
    focus_gesture.connect_pressed(move |_, _, _, _| {
        if let Some(rc) = weak_focus.upgrade() {
            focus_inner(&rc);
        }
    });
    entry.add_controller(focus_gesture);
    row.append(&entry);

    let microphone = gtk4::Button::builder()
        .icon_name("audio-input-microphone-symbolic")
        .tooltip_text("Voice input · Super+Shift+J")
        .build();
    microphone.add_css_class("companion-input-btn");
    let weak_mic = Rc::downgrade(inner);
    microphone.connect_clicked(move |_| {
        if let Some(rc) = weak_mic.upgrade() {
            listen_inner(&rc);
        }
    });
    row.append(&microphone);

    let send_button = gtk4::Button::builder()
        .tooltip_text("Send message")
        .build();
    send_button.set_child(Some(&make_send_arrow_icon(&palette)));
    send_button.add_css_class("companion-input-btn");
    let weak_send = Rc::downgrade(inner);
    send_button.connect_clicked(move |_| {
        if let Some(rc) = weak_send.upgrade() {
            let (is_streaming, is_listening) = {
                let st = rc.borrow();
                (st.streaming, st.listening)
            };
            if is_streaming {
                cancel_stream_inner(&rc);
            } else if is_listening {
                finish_listening_inner(&rc, true);
            } else {
                send_from_entry_inner(&rc);
            }
        }
    });
    row.append(&send_button);
    card.append(&row);

    BuiltCompanionCard {
        avatar,
        health_badge,
        setup_banner,
        messages,
        scroll,
        auto_scroll,
        programmatic_scroll,
        scroll_bottom_btn,
        status,
        entry,
        microphone,
        send_button,
    }
}

fn set_status_text(label: &gtk4::Label, text: &str) {
    label.set_text(text);
    label.set_visible(!text.is_empty());
}

fn probe_and_update_health(
    inner: &Rc<RefCell<CompanionInner>>,
    generation: u64,
    ready_cb: Option<Box<dyn FnOnce()>>,
) {
    let inner_done = Rc::clone(inner);
    glib::MainContext::default().spawn_local(async move {
        let res = gio::spawn_blocking(|| {
            let cfg = OpenClawConfig::load_default();
            probe_health(&cfg)
        })
        .await;

        let health = res.unwrap_or(GatewayHealth::NotInstalled);
        let (badge, banner, scroll, window, paths, has_messages) = {
            let st = inner_done.borrow();
            if !st.is_active_generation(generation) {
                if let Some(cb) = ready_cb {
                    cb();
                }
                return;
            }
            let Some(p) = &st.panel else {
                if let Some(cb) = ready_cb {
                    cb();
                }
                return;
            };
            (
                p.health_badge.clone(),
                p.setup_banner.clone(),
                p.scroll.clone(),
                p.window.clone(),
                st.paths.clone(),
                !st.conversation.is_empty(),
            )
        };

        while let Some(child) = banner.first_child() {
            banner.remove(&child);
        }

        let health_label = match &health {
            GatewayHealth::Ready { .. } => "",
            GatewayHealth::NotInstalled => "Setup required",
            GatewayHealth::Stopped => "Stopped",
        };
        inner_done.borrow_mut().health_base_text = health_label.to_owned();
        let is_listening_now = inner_done.borrow().listening;

        match health {
            GatewayHealth::Ready { port: _ } => {
                if !is_listening_now {
                    set_health_badge_visible_text(&badge, "");
                }
                banner.set_visible(false);
                scroll.set_visible(true);
            }
            GatewayHealth::NotInstalled => {
                if !is_listening_now {
                    set_health_badge_visible_text(&badge, "Setup required");
                }
                let msg = gtk4::Label::builder()
                    .label("Install OpenClaw to start chatting with memory and desktop tools.")
                    .xalign(0.0)
                    .wrap(true)
                    .wrap_mode(pango::WrapMode::WordChar)
                    .max_width_chars(40)
                    .build();
                msg.add_css_class("detail");
                banner.append(&msg);
                let btn = gtk4::Button::with_label("Open Companion Settings");
                let p_clone = paths.clone();
                btn.connect_clicked(move |_| {
                    launch_script_async(&p_clone, "desktop_menu.sh", &["--page", "companion"]);
                });
                banner.append(&btn);
                banner.set_visible(true);
                scroll.set_visible(has_messages);
            }
            GatewayHealth::Stopped => {
                if !is_listening_now {
                    set_health_badge_visible_text(&badge, "Stopped");
                }
                let msg = gtk4::Label::builder()
                    .label("Start OpenClaw to begin.")
                    .xalign(0.0)
                    .wrap(true)
                    .max_width_chars(40)
                    .build();
                msg.add_css_class("detail");
                banner.append(&msg);
                let btn = gtk4::Button::with_label("Start OpenClaw");
                let weak = Rc::downgrade(&inner_done);
                let p_clone = paths.clone();
                btn.connect_clicked(move |b| {
                    b.set_sensitive(false);
                    b.set_label("Starting…");
                    let weak_after = weak.clone();
                    let scripts_dir = p_clone.scripts_dir.clone();
                    glib::MainContext::default().spawn_local(async move {
                        let start_res = gio::spawn_blocking(move || {
                            Command::new("python3")
                                .arg(scripts_dir.join("openclaw_runtime.py"))
                                .arg("start")
                                .output()
                        })
                        .await;
                        if let Some(rc) = weak_after.upgrade() {
                            if let Ok(Ok(out)) = start_res
                                && !out.status.success()
                                && let Some(p) = &rc.borrow().panel
                            {
                                let err = String::from_utf8_lossy(&out.stderr);
                                set_status_text(&p.status, err.trim());
                            }
                            probe_and_update_health(&rc, generation, None);
                        }
                    });
                });
                banner.append(&btn);
                banner.set_visible(true);
                scroll.set_visible(has_messages);
            }
        }

        if let Some(cb) = ready_cb {
            cb();
        } else {
            window.set_default_size(-1, -1);
            window.queue_resize();
        }
    });
}

#[allow(clippy::too_many_arguments)]
fn install_panel_and_seed(
    inner: &Rc<RefCell<CompanionInner>>,
    window: &gtk4::Window,
    backdrop: Option<gtk4::Window>,
    managed_by_popup: bool,
    generation: u64,
    built: BuiltCompanionCard,
    ready_cb: Option<Box<dyn FnOnce()>>,
) {
    {
        let mut st = inner.borrow_mut();
        st.panel = Some(PanelWidgets {
            window: window.clone(),
            backdrop,
            managed_by_popup,
            panel_generation: generation,
            avatar: built.avatar,
            health_badge: built.health_badge,
            setup_banner: built.setup_banner,
            messages: built.messages,
            scroll: built.scroll,
            auto_scroll: built.auto_scroll,
            programmatic_scroll: built.programmatic_scroll,
            scroll_bottom_btn: built.scroll_bottom_btn,
            status: built.status,
            entry: built.entry,
            microphone: built.microphone,
            send_button: built.send_button,
        });
    }

    let existing: Vec<TranscriptItem> = {
        let st = inner.borrow();
        st.conversation
            .iter()
            .rev()
            .take(MAX_CONVERSATION_ITEMS)
            .cloned()
            .collect::<Vec<_>>()
            .into_iter()
            .rev()
            .collect()
    };
    for item in existing {
        add_static_message_inner(inner, item, false);
    }

    // If an OpenClaw turn is still running in the background, reattach a live streaming bubble!
    let active_stream = {
        let st = inner.borrow();
        if st.streaming {
            let status = if st.queued_prompt.is_some() {
                QUEUED_PROMPT_STATUS.to_owned()
            } else {
                st.pending_stream_status.clone()
            };
            Some((st.pending_stream_text.clone(), status))
        } else {
            None
        }
    };
    if let Some((partial_text, status_text)) = active_stream {
        if let Some((row, label, orb, scroll)) = create_streaming_bubble(inner) {
            if !partial_text.is_empty() {
                orb.set_visible(false);
                label.set_visible(true);
                label.set_markup(&markdown_to_pango(&partial_text));
            }
            let prog_opt = inner.borrow().panel.as_ref().map(|p| Rc::clone(&p.programmatic_scroll));
            scroll_to_bottom(&scroll, prog_opt.as_ref());
            let mut st = inner.borrow_mut();
            st.pending_bubble = Some((row, label, orb, scroll));
            if let Some(p) = &st.panel && !status_text.is_empty() {
                set_status_text(&p.status, &status_text);
            }
        }
        set_characters_phase(inner, OrbPhase::Thinking, false);
    } else {
        let (phase, talking) = current_background_phase(inner);
        set_characters_phase(inner, phase, talking);
    }

    update_controls_inner(inner);
    probe_and_update_health(inner, generation, ready_cb);
}

fn open_inner(
    inner: &Rc<RefCell<CompanionInner>>,
    monitor: Option<gdk4::Monitor>,
    anchor: Option<gtk4::Widget>,
    keyboard: bool,
    voice: bool,
    toggle: bool,
) {
    let (enabled, paths) = {
        let st = inner.borrow();
        (st.preferences.enabled, st.paths.clone())
    };

    if !enabled {
        if keyboard {
            launch_script_async(&paths, "desktop_menu.sh", &["--page", "plugins"]);
        }
        return;
    }

    {
        let st = inner.borrow();
        if let Some(panel) = &st.panel {
            let still_open = !panel.managed_by_popup
                || st
                    .hooks
                    .popup_manager
                    .as_ref()
                    .is_some_and(|mgr| mgr.is_panel_open("glass-companion"));
            if still_open {
                if toggle && !voice {
                    drop(st);
                    close_panel_inner(inner);
                    return;
                }
                if keyboard {
                    drop(st);
                    focus_inner(inner);
                    if voice {
                        listen_inner(inner);
                    }
                } else if voice {
                    drop(st);
                    listen_inner(inner);
                }
                return;
            }
            let stale_gen = panel.panel_generation;
            drop(st);
            mark_panel_dismissed(inner, stale_gen);
        }
    }

    let resolved_monitor = monitor.or_else(|| {
        let display = gdk4::Display::default()?;
        let hypr = HyprlandClient::from_env(&glib::user_runtime_dir());
        resolve_pointer_gdk_monitor(&display, Some(&hypr))
    });

    let orb_index = {
        let st = inner.borrow();
        find_orb_for_monitor(&st, resolved_monitor.as_ref())
    };

    let raw_anchor = anchor.or_else(|| {
        let st = inner.borrow();
        orb_index
            .and_then(|idx| st.orbs.get(idx))
            .map(|o| o.area.clone().upcast::<gtk4::Widget>())
    });
    // Anchor to the enclosing center `.bar-row` pill so the Companion popup sits dead-center
    // beneath the center pill instead of skewing off toward the right-side orb.
    let resolved_anchor = raw_anchor
        .as_ref()
        .and_then(find_ancestor_bar_row)
        .or(raw_anchor);

    let (app, top_margin, preview, panel_height, prefs, popup_manager) = {
        let st = inner.borrow();
        let (top, prev, h) = st
            .hooks
            .popup_top_margin
            .as_ref()
            .map(|f| f(resolved_monitor.as_ref()))
            .unwrap_or((48, false, 900));
        (
            st.app.clone(),
            top,
            prev,
            h,
            st.preferences.clone(),
            st.hooks.popup_manager.clone(),
        )
    };

    if let Some(popups) = popup_manager {
        let inner_build = Rc::clone(inner);
        let prefs_build = prefs.clone();
        let paths_build = paths.clone();
        let mgr_ready = popups.clone();
        let kbd_mode = if keyboard {
            Some(KeyboardMode::OnDemand)
        } else {
            None
        };
        let opened = popups.popup(
            "glass-companion",
            resolved_monitor.as_ref(),
            resolved_anchor.as_ref(),
            POPUP_CARD_WIDTH,
            kbd_mode,
            move |ctx| {
                ctx.defer_present();
                let generation = inner_build.borrow_mut().open_new_generation();
                let built = populate_companion_card(
                    &inner_build,
                    &ctx.card,
                    &prefs_build,
                    &paths_build,
                    ctx.max_panel_height(),
                );
                ctx.set_scroll(&built.scroll);
                let weak_close = Rc::downgrade(&inner_build);
                ctx.set_on_close(move || {
                    if let Some(rc) = weak_close.upgrade() {
                        mark_panel_dismissed(&rc, generation);
                    }
                });
                let win_ready = ctx.window.clone();
                let inner_ready = Rc::clone(&inner_build);
                let ready_cb: Box<dyn FnOnce()> = Box::new(move || {
                    mgr_ready.mark_window_ready(&win_ready);
                    set_orbs_transferred(&inner_ready, true, false);
                    if keyboard && let Some(p) = &inner_ready.borrow().panel {
                        p.entry.grab_focus();
                    }
                    if voice {
                        listen_inner(&inner_ready);
                    }
                });
                install_panel_and_seed(
                    &inner_build,
                    &ctx.window.clone().upcast::<gtk4::Window>(),
                    None,
                    true,
                    generation,
                    built,
                    Some(ready_cb),
                );
            },
        );
        let _ = opened;
        return;
    }

    // Standalone window harness fallback.
    let backdrop = match &app {
        Some(a) => gtk4::ApplicationWindow::builder()
            .application(a)
            .build()
            .upcast::<gtk4::Window>(),
        None => gtk4::Window::new(),
    };
    init_layer_window(&backdrop, resolved_monitor.as_ref(), &LayerConfig::backdrop());
    backdrop.add_css_class("glass-shell");
    backdrop.add_css_class("popup-surface");
    backdrop.add_css_class("popup-backdrop");

    let click_away = gtk4::GestureClick::new();
    let weak_dismiss = Rc::downgrade(inner);
    click_away.connect_pressed(move |_, _, _, _| {
        if let Some(rc) = weak_dismiss.upgrade() {
            close_panel_inner(&rc);
        }
    });
    backdrop.add_controller(click_away);

    let window = match &app {
        Some(a) => gtk4::ApplicationWindow::builder()
            .application(a)
            .build()
            .upcast::<gtk4::Window>(),
        None => gtk4::Window::new(),
    };
    let mut cfg = LayerConfig::popup("glass-companion", false, top_margin, preview);
    cfg.keyboard_mode = if keyboard {
        KeyboardMode::OnDemand
    } else {
        KeyboardMode::None
    };
    init_layer_window(&window, resolved_monitor.as_ref(), &cfg);
    window.add_css_class("glass-shell");
    window.add_css_class("popup-surface");
    window.add_css_class("glass-companion");
    window.add_css_class("popup-window");
    window.set_resizable(false);
    window.set_default_size(POPUP_CARD_WIDTH, -1);

    if let (Some(mon), Some(anchor)) = (resolved_monitor.as_ref(), resolved_anchor.as_ref()) {
        let _ = position_popup(
            &window,
            mon,
            anchor,
            crate::config::preferences::BarPosition::Top,
            POPUP_CARD_WIDTH,
            0.0,
        );
    }

    let key_ctrl = gtk4::EventControllerKey::new();
    let weak_esc = Rc::downgrade(inner);
    key_ctrl.connect_key_pressed(move |_, key, _, _| {
        if key == gdk4::Key::Escape {
            if let Some(rc) = weak_esc.upgrade() {
                close_panel_inner(&rc);
            }
            return glib::Propagation::Stop;
        }
        glib::Propagation::Proceed
    });
    window.add_controller(key_ctrl);

    let generation = inner.borrow_mut().open_new_generation();
    let weak_destroy = Rc::downgrade(inner);
    window.connect_close_request(move |_| {
        if let Some(rc) = weak_destroy.upgrade() {
            mark_panel_dismissed(&rc, generation);
        }
        glib::Propagation::Proceed
    });

    let card = gtk4::Box::builder()
        .orientation(gtk4::Orientation::Vertical)
        .spacing(10)
        .build();
    card.add_css_class("notification-card");
    card.add_css_class("popup-card");
    card.set_size_request(POPUP_CARD_WIDTH, -1);

    let built = populate_companion_card(inner, &card, &prefs, &paths, panel_height);
    let entry_focus = built.entry.clone();
    install_panel_and_seed(
        inner,
        &window,
        Some(backdrop.clone()),
        false,
        generation,
        built,
        None,
    );

    window.set_child(Some(&card));
    backdrop.present();
    window.present();
    set_orbs_transferred(inner, true, false);
    if keyboard {
        entry_focus.grab_focus();
    }
    if voice {
        listen_inner(inner);
    }
}

fn focus_inner(inner: &Rc<RefCell<CompanionInner>>) {
    let (popup_mgr, window, entry, managed) = {
        let st = inner.borrow();
        let Some(panel) = &st.panel else {
            return;
        };
        (
            st.hooks.popup_manager.clone(),
            panel.window.clone(),
            panel.entry.clone(),
            panel.managed_by_popup,
        )
    };
    if managed && let Some(mgr) = popup_mgr {
        mgr.set_panel_keyboard_mode("glass-companion", KeyboardMode::OnDemand);
    } else {
        window.set_keyboard_mode(KeyboardMode::OnDemand);
    }
    window.present();
    entry.grab_focus();
}

fn current_background_phase(inner: &Rc<RefCell<CompanionInner>>) -> (OrbPhase, bool) {
    let st = inner.borrow();
    if st.streaming {
        (OrbPhase::Thinking, false)
    } else if st.speaking {
        (OrbPhase::Speaking, true)
    } else {
        (OrbPhase::Idle, false)
    }
}

fn mark_panel_dismissed(inner: &Rc<RefCell<CompanionInner>>, generation: u64) {
    let mut should_restore = false;
    {
        let mut st = inner.borrow_mut();
        if st
            .panel
            .as_ref()
            .is_some_and(|p| p.panel_generation == generation)
        {
            st.panel = None;
            st.detach_panel_for_close();
            should_restore = true;
        }
    }
    if should_restore {
        let (phase, talking) = current_background_phase(inner);
        set_characters_phase(inner, phase, talking);
        set_orbs_transferred(inner, false, true);
    }
}

fn close_panel_inner(inner: &Rc<RefCell<CompanionInner>>) {
    let (panel, popup_mgr) = {
        let mut st = inner.borrow_mut();
        let panel = st.panel.take();
        st.detach_panel_for_close();
        (panel, st.hooks.popup_manager.clone())
    };
    let (phase, talking) = current_background_phase(inner);
    set_characters_phase(inner, phase, talking);
    set_orbs_transferred(inner, false, true);
    if let Some(p) = panel {
        if p.managed_by_popup && let Some(mgr) = popup_mgr {
            mgr.close_panel("glass-companion", false);
        } else {
            p.window.close();
            if let Some(bd) = p.backdrop {
                bd.close();
            }
        }
    }
}

fn scroll_to_bottom(scroll: &gtk4::ScrolledWindow, programmatic: Option<&Rc<Cell<bool>>>) {
    let prog = programmatic.cloned();
    let apply = move |sw: &gtk4::ScrolledWindow, guard: &Option<Rc<Cell<bool>>>| {
        let adj = sw.vadjustment();
        let max_scroll = (adj.upper() - adj.page_size()).max(0.0);
        if let Some(g) = guard {
            g.set(true);
        }
        adj.set_value(max_scroll);
        if let Some(g) = guard {
            g.set(false);
        }
    };
    apply(scroll, &prog);
    let weak = scroll.downgrade();
    let prog_idle = prog.clone();
    glib::idle_add_local_once(move || {
        if let Some(sw) = weak.upgrade() {
            apply(&sw, &prog_idle);
            let ticks = Rc::new(Cell::new(0_u8));
            let prog_tick = prog_idle.clone();
            sw.add_tick_callback(move |w, _| {
                apply(w, &prog_tick);
                let n = ticks.get().saturating_add(1);
                ticks.set(n);
                if n >= 4 {
                    glib::ControlFlow::Break
                } else {
                    glib::ControlFlow::Continue
                }
            });
        }
    });
}

fn maybe_auto_scroll(inner: &Rc<RefCell<CompanionInner>>, scroll: &gtk4::ScrolledWindow) {
    let (should, prog) = {
        let st = inner.borrow();
        match &st.panel {
            Some(p) => (p.auto_scroll.get(), Some(Rc::clone(&p.programmatic_scroll))),
            None => (true, None),
        }
    };
    if should {
        scroll_to_bottom(scroll, prog.as_ref());
    }
}

fn restore_active_speak_button(st: &mut CompanionInner) {
    if let Some(btn) = st.active_speak_btn.take() {
        btn.set_child(Some(&make_speaker_icon(&st.palette)));
        btn.remove_css_class("companion-speaking-btn");
        btn.set_tooltip_text(Some("Speak reply"));
    }
}

fn append_message_utilities(
    inner: &Rc<RefCell<CompanionInner>>,
    row: &gtk4::Box,
    raw_text: String,
    prompt_for_retry: Option<String>,
    provenance: Option<String>,
) -> gtk4::Button {
    let palette = inner.borrow().palette.clone();
    let bar = gtk4::Box::builder()
        .orientation(gtk4::Orientation::Horizontal)
        .spacing(4)
        .build();
    bar.add_css_class("companion-msg-actions");

    let copy_btn = gtk4::Button::builder().tooltip_text("Copy").build();
    copy_btn.set_child(Some(&make_copy_icon(&palette)));
    copy_btn.add_css_class("companion-action-btn");
    let copy_text = raw_text.clone();
    let copy_pal = palette.clone();
    copy_btn.connect_clicked(move |btn| {
        if let Some(display) = gdk4::Display::default() {
            display.clipboard().set_text(&copy_text);
            btn.set_child(Some(&make_check_icon(&copy_pal)));
            btn.set_tooltip_text(Some("Copied"));
            let weak_btn = btn.downgrade();
            let pal_restore = copy_pal.clone();
            glib::timeout_add_local_once(Duration::from_millis(1400), move || {
                if let Some(b) = weak_btn.upgrade() {
                    b.set_child(Some(&make_copy_icon(&pal_restore)));
                    b.set_tooltip_text(Some("Copy"));
                }
            });
        }
    });
    bar.append(&copy_btn);

    if let Some(prompt) = prompt_for_retry {
        let retry_btn = gtk4::Button::builder().tooltip_text("Retry").build();
        retry_btn.set_child(Some(&make_retry_icon(&palette)));
        retry_btn.add_css_class("companion-action-btn");
        let weak = Rc::downgrade(inner);
        retry_btn.connect_clicked(move |_| {
            if let Some(rc) = weak.upgrade() {
                send_prompt_inner(&rc, prompt.clone());
            }
        });
        bar.append(&retry_btn);
    }

    let speak_btn = gtk4::Button::builder().tooltip_text("Speak reply").build();
    speak_btn.set_child(Some(&make_speaker_icon(&palette)));
    speak_btn.add_css_class("companion-action-btn");
    let weak_speak = Rc::downgrade(inner);
    let speak_text = raw_text;
    speak_btn.connect_clicked(move |btn| {
        if let Some(rc) = weak_speak.upgrade() {
            let is_this_speaking = {
                let st = rc.borrow();
                st.speaking
                    && st
                        .active_speak_btn
                        .as_ref()
                        .is_some_and(|active| active == btn)
            };
            if is_this_speaking {
                stop_tts_inner(&rc);
            } else {
                speak_reply_inner(&rc, speak_text.clone(), Some(btn.clone()));
            }
        }
    });
    bar.append(&speak_btn);

    if let Some(prov) = provenance {
        let meta = gtk4::Label::builder()
            .label(&prov)
            .xalign(1.0)
            .hexpand(true)
            .ellipsize(pango::EllipsizeMode::End)
            .build();
        meta.add_css_class("detail");
        meta.add_css_class("companion-provenance");
        bar.append(&meta);
    }

    row.append(&bar);
    speak_btn
}

fn open_external_link(uri: &str) {
    let trimmed = uri.trim();
    if !(trimmed.starts_with("https://") || trimmed.starts_with("http://")) {
        return;
    }
    launch_async(vec!["xdg-open".to_owned(), trimmed.to_owned()], None, |_| {});
}

fn wire_prose_label(label: &gtk4::Label) {
    label.add_css_class("companion-prose");
    label.connect_activate_link(|_, uri| {
        open_external_link(uri);
        glib::Propagation::Stop
    });
}

fn flash_copy_icon_button(btn: &gtk4::Button, palette: &Palette, text: &str) {
    if let Some(display) = gdk4::Display::default() {
        display.clipboard().set_text(text);
    }
    let fg = parse_hex_rgb_f64(&palette.fg).unwrap_or((0.95, 0.98, 1.0));
    btn.set_child(Some(&make_check_icon_rgb(fg)));
    let weak_btn = btn.downgrade();
    let pal = palette.clone();
    glib::timeout_add_local_once(Duration::from_millis(1200), move || {
        if let Some(b) = weak_btn.upgrade() {
            b.set_child(Some(&make_copy_icon(&pal)));
        }
    });
}

/// Render an assistant reply with selectable prose (clickable links, breathable spacing)
/// and copy-icon fenced code cards.
fn render_assistant_blocks(container: &gtk4::Box, palette: &Palette, raw_text: &str) {
    let blocks = parse_message_blocks(raw_text);
    if blocks.is_empty() {
        let msg = gtk4::Label::builder()
            .label(raw_text)
            .xalign(0.0)
            .wrap(true)
            .wrap_mode(pango::WrapMode::WordChar)
            .selectable(true)
            .max_width_chars(72)
            .build();
        wire_prose_label(&msg);
        container.append(&msg);
        return;
    }

    for block in blocks {
        match block {
            MessageBlock::Prose(prose) => {
                let msg = gtk4::Label::builder()
                    .xalign(0.0)
                    .wrap(true)
                    .wrap_mode(pango::WrapMode::WordChar)
                    .selectable(true)
                    .max_width_chars(72)
                    .build();
                wire_prose_label(&msg);
                msg.set_markup(&markdown_to_pango(&prose));
                container.append(&msg);
            }
            MessageBlock::Code { lang, code } => {
                let card = gtk4::Box::builder()
                    .orientation(gtk4::Orientation::Vertical)
                    .spacing(0)
                    .build();
                card.add_css_class("companion-code-card");

                let header = gtk4::Box::builder()
                    .orientation(gtk4::Orientation::Horizontal)
                    .spacing(8)
                    .build();
                header.add_css_class("companion-code-header");
                let lang_lbl = gtk4::Label::builder()
                    .label(if lang.is_empty() { "code" } else { &lang })
                    .xalign(0.0)
                    .hexpand(true)
                    .build();
                lang_lbl.add_css_class("companion-code-lang");
                header.append(&lang_lbl);

                let copy_btn = gtk4::Button::builder()
                    .tooltip_text("Copy code")
                    .build();
                copy_btn.set_child(Some(&make_copy_icon(palette)));
                copy_btn.add_css_class("companion-action-btn");
                let payload = code.clone();
                let pal = palette.clone();
                copy_btn.connect_clicked(move |b| {
                    flash_copy_icon_button(b, &pal, &payload);
                });
                header.append(&copy_btn);
                card.append(&header);

                let body = gtk4::Label::builder()
                    .label(&code)
                    .xalign(0.0)
                    .wrap(true)
                    .wrap_mode(pango::WrapMode::WordChar)
                    .selectable(true)
                    .max_width_chars(70)
                    .build();
                body.add_css_class("companion-code-body");
                card.append(&body);
                container.append(&card);
            }
        }
    }
}

fn add_static_message_inner(
    inner: &Rc<RefCell<CompanionInner>>,
    item: TranscriptItem,
    remember: bool,
) {
    let (messages_box, scroll, palette) = {
        let mut st = inner.borrow_mut();
        if remember {
            append_conversation(&mut st.conversation, item.clone());
        }
        let Some(panel) = &st.panel else {
            return;
        };
        panel.scroll.set_visible(true);
        (
            panel.messages.clone(),
            panel.scroll.clone(),
            st.palette.clone(),
        )
    };

    if item.is_assistant {
        let row = gtk4::Box::builder()
            .orientation(gtk4::Orientation::Vertical)
            .spacing(8)
            .build();
        row.add_css_class("companion-msg-assistant");
        render_assistant_blocks(&row, &palette, &item.text);

        if item.prompt_for_retry.is_some() {
            let _ = append_message_utilities(
                inner,
                &row,
                item.text,
                item.prompt_for_retry,
                item.provenance,
            );
        }

        messages_box.append(&row);
    } else {
        let outer = gtk4::Box::builder()
            .orientation(gtk4::Orientation::Horizontal)
            .spacing(6)
            .build();
        outer.add_css_class("companion-user-row");

        let bubble = gtk4::Box::builder()
            .orientation(gtk4::Orientation::Vertical)
            .hexpand(true)
            .build();
        bubble.add_css_class("companion-msg-user");
        let msg = gtk4::Label::builder()
            .label(&item.text)
            .xalign(0.0)
            .wrap(true)
            .wrap_mode(pango::WrapMode::WordChar)
            .selectable(true)
            .max_width_chars(68)
            .build();
        msg.add_css_class("companion-prose");
        bubble.append(&msg);
        outer.append(&bubble);

        let copy_btn = gtk4::Button::builder()
            .tooltip_text("Copy message")
            .valign(gtk4::Align::End)
            .build();
        copy_btn.set_child(Some(&make_copy_icon(&palette)));
        copy_btn.add_css_class("companion-user-copy-btn");
        let payload = item.text;
        let pal = palette.clone();
        copy_btn.connect_clicked(move |b| {
            flash_copy_icon_button(b, &pal, &payload);
        });
        outer.append(&copy_btn);

        let motion = gtk4::EventControllerMotion::new();
        let outer_enter = outer.downgrade();
        motion.connect_enter(move |_, _, _| {
            if let Some(w) = outer_enter.upgrade() {
                w.add_css_class("hovered");
            }
        });
        let outer_leave = outer.downgrade();
        motion.connect_leave(move |_| {
            if let Some(w) = outer_leave.upgrade() {
                w.remove_css_class("hovered");
            }
        });
        outer.add_controller(motion);

        messages_box.append(&outer);
    }
    maybe_auto_scroll(inner, &scroll);
}

fn create_streaming_bubble(
    inner: &Rc<RefCell<CompanionInner>>,
) -> Option<(gtk4::Box, gtk4::Label, gtk4::Box, gtk4::ScrolledWindow)> {
    let (messages_box, scroll, palette, thinking_orb) = {
        let st = inner.borrow();
        let panel = st.panel.as_ref()?;
        panel.scroll.set_visible(true);
        (
            panel.messages.clone(),
            panel.scroll.clone(),
            st.palette.clone(),
            st.preferences.thinking_orb.clone(),
        )
    };
    let row = gtk4::Box::builder()
        .orientation(gtk4::Orientation::Vertical)
        .spacing(8)
        .build();
    row.add_css_class("companion-msg-assistant");

    let thinking_row = make_thinking_indicator(&palette, &thinking_orb);
    row.append(&thinking_row);

    let label = gtk4::Label::builder()
        .label("")
        .xalign(0.0)
        .wrap(true)
        .wrap_mode(pango::WrapMode::WordChar)
        .selectable(true)
        .max_width_chars(72)
        .visible(false)
        .build();
    wire_prose_label(&label);
    row.append(&label);
    messages_box.append(&row);
    maybe_auto_scroll(inner, &scroll);
    Some((row, label, thinking_row, scroll))
}

fn build_exec_approval_card(
    paths: &RepoPaths,
    approval: &PendingExecApproval,
) -> gtk4::Box {
    let card = gtk4::Box::builder()
        .orientation(gtk4::Orientation::Vertical)
        .spacing(6)
        .build();
    card.add_css_class("companion-approval-card");

    let top = gtk4::Box::builder()
        .orientation(gtk4::Orientation::Horizontal)
        .spacing(8)
        .build();

    let title_col = gtk4::Box::builder()
        .orientation(gtk4::Orientation::Vertical)
        .spacing(2)
        .hexpand(true)
        .build();
    let title = gtk4::Label::builder()
        .label("Allow this command?")
        .xalign(0.0)
        .build();
    title.add_css_class("companion-approval-title");
    title_col.append(&title);

    if !approval.cwd.is_empty() {
        let cwd_lbl = gtk4::Label::builder()
            .label(&approval.cwd)
            .xalign(0.0)
            .ellipsize(pango::EllipsizeMode::Start)
            .build();
        cwd_lbl.add_css_class("companion-approval-cwd");
        title_col.append(&cwd_lbl);
    }
    top.append(&title_col);

    let actions = gtk4::Box::builder()
        .orientation(gtk4::Orientation::Horizontal)
        .spacing(6)
        .valign(gtk4::Align::Center)
        .build();

    let allow_btn = gtk4::Button::builder()
        .tooltip_text("Allow command once")
        .build();
    allow_btn.set_child(Some(&make_check_icon_rgb((0.43, 0.91, 0.72))));
    allow_btn.add_css_class("companion-approval-allow");

    let deny_btn = gtk4::Button::builder()
        .tooltip_text("Deny command")
        .build();
    deny_btn.set_child(Some(&make_cross_icon_rgb((1.0, 0.54, 0.60))));
    deny_btn.add_css_class("companion-approval-deny");

    actions.append(&allow_btn);
    actions.append(&deny_btn);
    top.append(&actions);
    card.append(&top);

    let cmd_lbl = gtk4::Label::builder()
        .label(&approval.command)
        .xalign(0.0)
        .wrap(true)
        .wrap_mode(pango::WrapMode::Char)
        .selectable(true)
        .max_width_chars(68)
        .build();
    cmd_lbl.add_css_class("companion-approval-cmd");
    card.append(&cmd_lbl);

    let result_lbl = gtk4::Label::builder()
        .label("")
        .xalign(0.0)
        .visible(false)
        .build();
    result_lbl.add_css_class("companion-approval-result");
    card.append(&result_lbl);

    let wire_decision = |btn: &gtk4::Button,
                         other: &gtk4::Button,
                         decision: &'static str,
                         pending_text: &'static str,
                         done_text: &'static str| {
        let approval_id = approval.id.clone();
        let script_path = paths.script("openclaw_runtime.py");
        let other_weak = other.downgrade();
        let res_weak = result_lbl.downgrade();
        let actions_weak = actions.downgrade();
        btn.connect_clicked(move |self_btn| {
            self_btn.set_sensitive(false);
            if let Some(o) = other_weak.upgrade() {
                o.set_sensitive(false);
            }
            if let Some(r) = res_weak.upgrade() {
                r.set_text(pending_text);
                r.set_visible(true);
            }
            let (tx, rx) = mpsc::channel::<bool>();
            let aid = approval_id.clone();
            let script = script_path.clone();
            std::thread::spawn(move || {
                let ok = Command::new("python3")
                    .arg(&script)
                    .arg("_resolve-approval")
                    .arg(&aid)
                    .arg(decision)
                    .stdin(Stdio::null())
                    .stdout(Stdio::null())
                    .stderr(Stdio::null())
                    .status()
                    .is_ok_and(|s| s.success());
                let _ = tx.send(ok);
            });
            let res_poll = res_weak.clone();
            let actions_poll = actions_weak.clone();
            glib::timeout_add_local(Duration::from_millis(60), move || match rx.try_recv() {
                Ok(ok) => {
                    if let Some(a) = actions_poll.upgrade() {
                        a.set_visible(false);
                    }
                    if let Some(r) = res_poll.upgrade() {
                        r.set_text(if ok { done_text } else { "Approval expired or already resolved." });
                        r.set_visible(true);
                    }
                    glib::ControlFlow::Break
                }
                Err(mpsc::TryRecvError::Empty) => glib::ControlFlow::Continue,
                Err(mpsc::TryRecvError::Disconnected) => glib::ControlFlow::Break,
            });
        });
    };

    wire_decision(&allow_btn, &deny_btn, "allow-once", "Allowing…", "✓ Allowed");
    wire_decision(&deny_btn, &allow_btn, "deny", "Denying…", "✕ Denied");

    card
}

const QUEUED_PROMPT_STATUS: &str = "Queued next message — sends when reply finishes";

fn update_controls_inner(inner: &Rc<RefCell<CompanionInner>>) {
    let st = inner.borrow();
    let Some(panel) = &st.panel else {
        return;
    };
    panel.entry.set_editable(!st.listening);
    panel.entry.set_placeholder_text(Some(if st.streaming {
        "Type next message…"
    } else {
        "Ask anything, or /openclaw…"
    }));
    panel.microphone.set_sensitive(!st.streaming);
    if st.listening {
        panel
            .microphone
            .set_child(Some(&make_stop_square_icon_rgb((1.0, 0.54, 0.60))));
        panel.microphone.add_css_class("companion-mic-recording");
        panel
            .microphone
            .set_tooltip_text(Some("Stop recording to edit"));
    } else {
        panel
            .microphone
            .set_icon_name("audio-input-microphone-symbolic");
        panel.microphone.remove_css_class("companion-mic-recording");
        panel
            .microphone
            .set_tooltip_text(Some("Voice input · Super+Shift+J"));
    }
    if st.streaming {
        panel
            .send_button
            .set_child(Some(&make_stop_square_icon(&st.palette)));
        panel.send_button.set_tooltip_text(Some("Stop response"));
        panel.send_button.set_sensitive(true);
    } else if st.listening {
        panel
            .send_button
            .set_child(Some(&make_send_arrow_icon(&st.palette)));
        panel
            .send_button
            .set_tooltip_text(Some("Stop recording & send"));
        panel.send_button.set_sensitive(true);
    } else {
        panel
            .send_button
            .set_child(Some(&make_send_arrow_icon(&st.palette)));
        panel.send_button.set_tooltip_text(Some("Send message"));
        panel.send_button.set_sensitive(true);
    }
}

fn cancel_stream_inner(inner: &Rc<RefCell<CompanionInner>>) {
    let mut st = inner.borrow_mut();
    if let Some(cancel) = st.stream_cancel.take() {
        cancel.store(true, Ordering::Relaxed);
    }
    st.streaming = false;
    st.pending_stream_text.clear();
    st.pending_stream_status.clear();
    st.pending_bubble = None;
    let restored = st.queued_prompt.take();
    st.stream_generation = st.stream_generation.saturating_add(1);
    if let Some(p) = &st.panel {
        if let Some(queued) = restored
            && p.entry.text().trim().is_empty()
        {
            p.entry.set_text(&queued);
            p.entry.set_position(-1);
        }
        set_status_text(&p.status, "Stopped.");
    }
    drop(st);
    set_characters_phase(inner, OrbPhase::Idle, false);
    update_controls_inner(inner);
}

fn send_from_entry_inner(inner: &Rc<RefCell<CompanionInner>>) {
    let raw = {
        let mut st = inner.borrow_mut();
        if st.listening {
            return;
        }
        let Some((entry, status)) = st
            .panel
            .as_ref()
            .map(|p| (p.entry.clone(), p.status.clone()))
        else {
            return;
        };
        let text = entry.text().trim().to_owned();
        if text.is_empty() {
            return;
        }
        if st.streaming {
            if matches!(parse_slash_command(&text), Some(SlashCommand::Stop)) {
                entry.set_text("");
                text
            } else {
                match &mut st.queued_prompt {
                    Some(existing) => {
                        existing.push('\n');
                        existing.push_str(&text);
                    }
                    None => st.queued_prompt = Some(text),
                }
                entry.set_text("");
                set_status_text(&status, QUEUED_PROMPT_STATUS);
                return;
            }
        } else {
            entry.set_text("");
            text
        }
    };

    if let Some(slash) = parse_slash_command(&raw) {
        handle_slash_command(inner, slash);
        return;
    }

    send_prompt_inner(inner, raw);
}

fn handle_slash_command(inner: &Rc<RefCell<CompanionInner>>, command: SlashCommand) {
    match command {
        SlashCommand::OpenTui => handoff_to_openclaw_tui(inner),
        SlashCommand::OpenControlUi => handoff_to_control_ui(inner),
        SlashCommand::NewSession => start_new_session_inner(inner),
        SlashCommand::Stop => {
            cancel_stream_inner(inner);
            stop_tts_inner(inner);
        }
        SlashCommand::Help => {
            let bot_name = inner.borrow().preferences.name.clone();
            add_static_message_inner(
                inner,
                TranscriptItem {
                    who: bot_name,
                    is_assistant: true,
                    text: "**Commands**\n- `/openclaw` — open the OpenClaw dashboard\n- `/new` — start a fresh session\n- `/stop` — stop the current reply or voice\n- `/tui` — open the terminal interface".to_owned(),
                    prompt_for_retry: None,
                    provenance: None,
                },
                false,
            );
        }
        SlashCommand::Unknown(cmd) => {
            if let Some(p) = &inner.borrow().panel {
                set_status_text(
                    &p.status,
                    &format!("Unknown command {cmd}. Try /openclaw, /ui, /new, /stop, or /help."),
                );
            }
        }
    }
}

fn send_prompt_inner(inner: &Rc<RefCell<CompanionInner>>, user_text: String) {
    let (prefs, session_key, active_window, stream_gen, cancel_flag) = {
        let mut st = inner.borrow_mut();
        if st.streaming || st.listening {
            return;
        }
        if st.panel.is_none() {
            return;
        }
        if let Some(tts_cancel) = st.tts_cancel.take() {
            tts_cancel.store(true, Ordering::Relaxed);
            st.speaking = false;
        }
        let cancel = Arc::new(AtomicBool::new(false));
        st.streaming = true;
        st.stream_cancel = Some(Arc::clone(&cancel));
        st.stream_generation = st.stream_generation.saturating_add(1);
        let stream_gen = st.stream_generation;
        st.pending_stream_text.clear();
        st.pending_stream_status.clear();
        if let Some(p) = &st.panel {
            set_status_text(&p.status, "");
            p.auto_scroll.set(true);
            p.scroll_bottom_btn.set_visible(false);
        }
        if st.session_key.is_empty() {
            let cfg = OpenClawConfig::load_default();
            st.session_key = load_or_create_session(&cfg.state_dir);
        }
        // Keep prompts clean: the agent queries `desktop_state` on demand via MCP when needed.
        let ctx: Option<(String, String)> = None;
        (
            st.preferences.clone(),
            st.session_key.clone(),
            ctx,
            stream_gen,
            cancel,
        )
    };

    add_static_message_inner(
        inner,
        TranscriptItem {
            who: "You".to_owned(),
            is_assistant: false,
            text: user_text.clone(),
            prompt_for_retry: None,
            provenance: None,
        },
        true,
    );
    update_controls_inner(inner);
    set_characters_phase(inner, OrbPhase::Thinking, false);

    if let Some(bubble) = create_streaming_bubble(inner) {
        let scroll_now = bubble.3.clone();
        let prog_now = {
            let mut st = inner.borrow_mut();
            st.pending_bubble = Some(bubble);
            st.panel.as_ref().map(|p| {
                p.messages.queue_resize();
                p.scroll.queue_resize();
                p.window.queue_resize();
                Rc::clone(&p.programmatic_scroll)
            })
        };
        scroll_to_bottom(&scroll_now, prog_now.as_ref());
    }

    let (tx, rx) = mpsc::channel::<StreamEvent>();
    let (ap_tx, ap_rx) = mpsc::channel::<Vec<PendingExecApproval>>();
    let stream_done = Arc::new(AtomicBool::new(false));
    let stream_done_bg = Arc::clone(&stream_done);
    let stream_done_ap = Arc::clone(&stream_done);
    let cancel_ap = Arc::clone(&cancel_flag);
    let prompt_bg = user_text.clone();
    let session_bg = session_key.clone();
    std::thread::spawn(move || {
        let cfg = OpenClawConfig::load_default();
        stream_chat(
            &cfg,
            &session_bg,
            &prompt_bg,
            active_window.as_ref(),
            cancel_flag,
            |ev| {
                let _ = tx.send(ev);
            },
        );
        stream_done_bg.store(true, Ordering::Relaxed);
    });

    // Background watcher for OpenClaw native exec approvals (`state/openclaw.sqlite`):
    // zero subprocesses unless the SQLite DB/WAL mtime changes.
    let session_ap = session_key.clone();
    std::thread::spawn(move || {
        let cfg = OpenClawConfig::load_default();
        let mut last_stamp: Option<(u128, u64)> = None;
        while !stream_done_ap.load(Ordering::Relaxed) && !cancel_ap.load(Ordering::Relaxed) {
            let stamp = approval_db_stamp(&cfg.state_dir);
            if stamp.is_some() && stamp != last_stamp {
                last_stamp = stamp;
                let items = read_pending_exec_approvals(&cfg.state_dir, &session_ap);
                if !items.is_empty() && ap_tx.send(items).is_err() {
                    break;
                }
            }
            std::thread::sleep(Duration::from_millis(250));
        }
    });

    let inner_poll = Rc::clone(inner);
    let bot_name = prefs.name;
    let auto_speak = prefs.spoken_replies;
    let short_sid = session_short_id(&session_key);
    let session_for_label = session_key.clone();
    let mut shown_approval_ids: Vec<String> = Vec::new();
    let mut last_bubble_ptr: usize = 0;

    glib::timeout_add_local(Duration::from_millis(16), move || {
        if !inner_poll.borrow().is_active_stream(stream_gen) {
            stream_done.store(true, Ordering::Relaxed);
            return glib::ControlFlow::Break;
        }
        let mut finished = false;
        let mut final_model: Option<String> = None;
        let mut error_msg: Option<String> = None;

        while let Ok(approvals) = ap_rx.try_recv() {
            let target = {
                let st = inner_poll.borrow();
                st.pending_bubble
                    .as_ref()
                    .map(|(row, _, _, scroll)| (row.clone(), scroll.clone(), st.paths.clone()))
            };
            if let Some((row, scroll, paths)) = target {
                let ptr = row.as_ptr() as usize;
                if ptr != last_bubble_ptr {
                    shown_approval_ids.clear();
                    last_bubble_ptr = ptr;
                }
                let mut added = false;
                for item in approvals {
                    if !shown_approval_ids.iter().any(|seen| seen == &item.id) {
                        shown_approval_ids.push(item.id.clone());
                        let card = build_exec_approval_card(&paths, &item);
                        row.append(&card);
                        added = true;
                    }
                }
                if added {
                    maybe_auto_scroll(&inner_poll, &scroll);
                }
            }
        }

        while let Ok(ev) = rx.try_recv() {
            match ev {
                StreamEvent::Delta(chunk) => {
                    let mut st = inner_poll.borrow_mut();
                    st.pending_stream_text.push_str(&chunk);
                    st.pending_stream_status.clear();
                    let markup = markdown_to_pango(&st.pending_stream_text);
                    let scroll_opt = if let Some((_, ref label, ref orb, ref scroll)) = st.pending_bubble {
                        orb.set_visible(false);
                        label.set_visible(true);
                        label.set_markup(&markup);
                        Some(scroll.clone())
                    } else {
                        None
                    };
                    let status_note = if st.queued_prompt.is_some() {
                        QUEUED_PROMPT_STATUS
                    } else {
                        ""
                    };
                    if let Some(p) = &st.panel {
                        set_status_text(&p.status, status_note);
                    }
                    drop(st);
                    if let Some(scroll) = scroll_opt {
                        maybe_auto_scroll(&inner_poll, &scroll);
                    }
                }
                StreamEvent::Replace(full_text) => {
                    let mut st = inner_poll.borrow_mut();
                    st.pending_stream_text = full_text;
                    st.pending_stream_status.clear();
                    let markup = markdown_to_pango(&st.pending_stream_text);
                    let scroll_opt = if let Some((_, ref label, ref orb, ref scroll)) = st.pending_bubble {
                        orb.set_visible(false);
                        label.set_visible(true);
                        label.set_markup(&markup);
                        Some(scroll.clone())
                    } else {
                        None
                    };
                    let status_note = if st.queued_prompt.is_some() {
                        QUEUED_PROMPT_STATUS
                    } else {
                        ""
                    };
                    if let Some(p) = &st.panel {
                        set_status_text(&p.status, status_note);
                    }
                    drop(st);
                    if let Some(scroll) = scroll_opt {
                        maybe_auto_scroll(&inner_poll, &scroll);
                    }
                }
                StreamEvent::ToolStatus(label) => {
                    let mut st = inner_poll.borrow_mut();
                    st.pending_stream_status = label.clone();
                    let note = if st.queued_prompt.is_some() {
                        QUEUED_PROMPT_STATUS
                    } else {
                        &label
                    };
                    if let Some(p) = &st.panel {
                        set_status_text(&p.status, note);
                    }
                }
                StreamEvent::Done { model } => {
                    final_model = model;
                    finished = true;
                    break;
                }
                StreamEvent::Error(err) => {
                    error_msg = Some(err);
                    finished = true;
                    break;
                }
            }
        }

        if !finished {
            return glib::ControlFlow::Continue;
        }

        let (final_text, active_bubble, queued_next, palette_done, should_label, paths_done) = {
            let mut st = inner_poll.borrow_mut();
            stream_done.store(true, Ordering::Relaxed);
            st.streaming = false;
            st.stream_cancel = None;
            st.pending_stream_status.clear();
            let text = std::mem::take(&mut st.pending_stream_text).trim().to_owned();
            let bubble = st.pending_bubble.take();
            let queued = st.queued_prompt.take();
            let do_label = !st.session_labeled;
            if do_label && error_msg.is_none() {
                st.session_labeled = true;
            }
            (text, bubble, queued, st.palette.clone(), do_label, st.paths.clone())
        };

        if let Some(err) = error_msg {
            if let Some((_, ref label, ref orb, _)) = active_bubble {
                orb.set_visible(false);
                if final_text.is_empty() {
                    label.set_visible(true);
                    label.set_text(&err);
                }
            }
            if let Some(p) = &inner_poll.borrow().panel {
                if let Some(queued) = queued_next
                    && p.entry.text().trim().is_empty()
                {
                    p.entry.set_text(&queued);
                    p.entry.set_position(-1);
                }
                set_status_text(&p.status, &err);
            }
            set_characters_phase(&inner_poll, OrbPhase::Error, false);
            update_controls_inner(&inner_poll);
            return glib::ControlFlow::Break;
        }

        let display_text = if final_text.is_empty() {
            "Done.".to_owned()
        } else {
            final_text
        };
        if should_label
            && let Some(label_text) = derive_session_label(&display_text)
                .or_else(|| derive_session_label(&user_text))
        {
            launch_python_script_async(
                &paths_done,
                "openclaw_runtime.py",
                &["_label-session", &session_for_label, &label_text],
            );
        }
        let prov = match final_model {
            Some(m) => format!("{m} · #{short_sid}"),
            None => format!("openclaw · #{short_sid}"),
        };
        let speak_btn_opt = if let Some((ref row, ref label, ref thinking_row, ref scroll)) = active_bubble {
            thinking_row.set_visible(false);
            row.remove(thinking_row);
            row.remove(label);
            render_assistant_blocks(row, &palette_done, &display_text);
            let sb = append_message_utilities(
                &inner_poll,
                row,
                display_text.clone(),
                Some(user_text.clone()),
                Some(prov.clone()),
            );
            maybe_auto_scroll(&inner_poll, scroll);
            Some(sb)
        } else {
            None
        };
        append_conversation(
            &mut inner_poll.borrow_mut().conversation,
            TranscriptItem {
                who: bot_name.clone(),
                is_assistant: true,
                text: display_text.clone(),
                prompt_for_retry: Some(user_text.clone()),
                provenance: Some(prov),
            },
        );
        if let Some(p) = &inner_poll.borrow().panel {
            set_status_text(&p.status, "");
            set_health_badge_visible_text(&p.health_badge, "");
            p.setup_banner.set_visible(false);
        }
        update_controls_inner(&inner_poll);

        if let Some(next_prompt) = queued_next {
            let weak_next = Rc::downgrade(&inner_poll);
            glib::idle_add_local_once(move || {
                if let Some(rc) = weak_next.upgrade() {
                    send_prompt_inner(&rc, next_prompt);
                }
            });
            return glib::ControlFlow::Break;
        }

        if auto_speak {
            speak_reply_inner(&inner_poll, display_text, speak_btn_opt);
        } else {
            set_characters_phase(&inner_poll, OrbPhase::Pleased, false);
            let weak_idle = Rc::downgrade(&inner_poll);
            glib::timeout_add_local_once(Duration::from_millis(1600), move || {
                if let Some(rc) = weak_idle.upgrade() {
                    let st = rc.borrow();
                    if !st.streaming && !st.listening && !st.speaking {
                        drop(st);
                        set_characters_phase(&rc, OrbPhase::Idle, false);
                    }
                }
            });
        }
        glib::ControlFlow::Break
    });
}

enum TtsEvent {
    Playing,
    Done,
    Error(String),
}

fn stop_tts_inner(inner: &Rc<RefCell<CompanionInner>>) {
    let mut st = inner.borrow_mut();
    if let Some(cancel) = st.tts_cancel.take() {
        cancel.store(true, Ordering::Relaxed);
    }
    st.speaking = false;
    restore_active_speak_button(&mut st);
    drop(st);
    set_characters_phase(inner, OrbPhase::Idle, false);
}

fn speak_reply_inner(
    inner: &Rc<RefCell<CompanionInner>>,
    text: String,
    source_btn: Option<gtk4::Button>,
) {
    let (scripts_dir, cancel_flag, generation) = {
        let mut st = inner.borrow_mut();
        if let Some(old) = st.tts_cancel.take() {
            old.store(true, Ordering::Relaxed);
        }
        restore_active_speak_button(&mut st);
        let cancel = Arc::new(AtomicBool::new(false));
        st.speaking = true;
        st.tts_cancel = Some(Arc::clone(&cancel));
        if let Some(btn) = source_btn {
            btn.set_child(Some(&make_stop_square_icon(&st.palette)));
            btn.add_css_class("companion-speaking-btn");
            btn.set_tooltip_text(Some("Stop speaking"));
            st.active_speak_btn = Some(btn);
        }
        let panel_gen = st.panel_generation;
        (st.paths.scripts_dir.clone(), cancel, panel_gen)
    };

    let (tx, rx) = mpsc::channel::<TtsEvent>();
    std::thread::spawn(move || {
        let Ok(mut child) = Command::new("python3")
            .arg("-u")
            .arg(scripts_dir.join("companion_voice.py"))
            .arg("speak")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
        else {
            let _ = tx.send(TtsEvent::Error("Could not launch voice output.".to_owned()));
            return;
        };

        if let Some(mut stdin) = child.stdin.take() {
            let payload = serde_json::json!({"text": text}).to_string();
            let _ = stdin.write_all(payload.as_bytes());
        }

        let Some(stdout) = child.stdout.take() else {
            let _ = child.kill();
            let _ = child.wait();
            let _ = tx.send(TtsEvent::Done);
            return;
        };

        let cancel_kill = Arc::clone(&cancel_flag);
        let child_pid = child.id() as libc::pid_t;
        let done_watch = Arc::new(AtomicBool::new(false));
        let done_watch_bg = Arc::clone(&done_watch);
        std::thread::spawn(move || {
            while !done_watch_bg.load(Ordering::Relaxed) {
                if cancel_kill.load(Ordering::Relaxed) {
                    // SAFETY: child_pid is a valid child PID we spawned and haven't reaped yet.
                    unsafe {
                        libc::kill(child_pid, libc::SIGTERM);
                    }
                    break;
                }
                std::thread::sleep(Duration::from_millis(50));
            }
        });

        let reader = BufReader::new(stdout);
        for line in reader.lines().map_while(Result::ok) {
            if cancel_flag.load(Ordering::Relaxed) {
                break;
            }
            if let Ok(val) = serde_json::from_str::<serde_json::Value>(&line) {
                if val.get("playing").and_then(|v| v.as_bool()) == Some(true) {
                    let _ = tx.send(TtsEvent::Playing);
                } else if val.get("done").and_then(|v| v.as_bool()) == Some(true) {
                    break;
                } else if let Some(err) = val.get("error").and_then(|v| v.as_str()) {
                    let _ = tx.send(TtsEvent::Error(err.to_owned()));
                    break;
                }
            }
        }
        done_watch.store(true, Ordering::Relaxed);
        let _ = child.kill();
        let _ = child.wait();
        let _ = tx.send(TtsEvent::Done);
    });

    let inner_poll = Rc::clone(inner);
    glib::timeout_add_local(Duration::from_millis(40), move || {
        if inner_poll.borrow().closed {
            return glib::ControlFlow::Break;
        }
        while let Ok(ev) = rx.try_recv() {
            match ev {
                TtsEvent::Playing => {
                    set_characters_phase(&inner_poll, OrbPhase::Speaking, true);
                }
                TtsEvent::Error(err) => {
                    let mut st = inner_poll.borrow_mut();
                    st.speaking = false;
                    st.tts_cancel = None;
                    restore_active_speak_button(&mut st);
                    if st.is_active_generation(generation)
                        && let Some(p) = &st.panel
                    {
                        set_status_text(&p.status, &err);
                    }
                    drop(st);
                    set_characters_phase(&inner_poll, OrbPhase::Idle, false);
                    return glib::ControlFlow::Break;
                }
                TtsEvent::Done => {
                    let mut st = inner_poll.borrow_mut();
                    st.speaking = false;
                    st.tts_cancel = None;
                    restore_active_speak_button(&mut st);
                    drop(st);
                    set_characters_phase(&inner_poll, OrbPhase::Idle, false);
                    return glib::ControlFlow::Break;
                }
            }
        }
        glib::ControlFlow::Continue
    });
}

fn spawn_pipe_reader<R: Read + Send + 'static>(
    pipe: Option<R>,
) -> Option<std::thread::JoinHandle<Vec<u8>>> {
    let mut pipe = pipe?;
    Some(std::thread::spawn(move || {
        let mut buf = Vec::new();
        let _ = pipe.read_to_end(&mut buf);
        buf
    }))
}

fn wait_child_with_timeout(
    mut child: Child,
    timeout: Duration,
) -> Result<(Vec<u8>, Vec<u8>), String> {
    let stdout_handle = spawn_pipe_reader(child.stdout.take());
    let stderr_handle = spawn_pipe_reader(child.stderr.take());
    let deadline = Instant::now() + timeout;

    loop {
        match child.try_wait() {
            Ok(Some(_status)) => {
                let stdout = stdout_handle
                    .and_then(|h| h.join().ok())
                    .unwrap_or_default();
                let stderr = stderr_handle
                    .and_then(|h| h.join().ok())
                    .unwrap_or_default();
                return Ok((stdout, stderr));
            }
            Ok(None) => {
                if Instant::now() >= deadline {
                    let _ = child.kill();
                    let _ = child.wait();
                    return Err("Companion voice request timed out.".to_owned());
                }
                std::thread::sleep(Duration::from_millis(25));
            }
            Err(e) => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(format!("Companion voice bridge failed: {e}"));
            }
        }
    }
}

fn invoke_transcribe_bridge(
    scripts_dir: &Path,
    request: &serde_json::Value,
) -> Result<String, String> {
    let mut child = Command::new("python3")
        .arg("-c")
        .arg(TRANSCRIBE_BRIDGE_PY)
        .arg(scripts_dir)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("Failed to launch speech bridge: {e}"))?;

    if let Some(mut stdin) = child.stdin.take() {
        let encoded = serde_json::to_vec(request).map_err(|e| e.to_string())?;
        let _ = stdin.write_all(&encoded);
    }

    let (stdout_bytes, stderr_bytes) = wait_child_with_timeout(child, VOICE_BRIDGE_TIMEOUT)?;
    let stdout = String::from_utf8_lossy(&stdout_bytes);
    let parsed: serde_json::Value = serde_json::from_str(stdout.trim()).map_err(|_| {
        let err = String::from_utf8_lossy(&stderr_bytes);
        if err.trim().is_empty() {
            "Speech recognition returned an invalid response.".to_owned()
        } else {
            err.chars().take(350).collect()
        }
    })?;
    if parsed.get("ok").and_then(|v| v.as_bool()) == Some(true) {
        Ok(parsed
            .get("result")
            .and_then(|r| r.get("text"))
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_owned())
    } else {
        let msg = parsed
            .get("error")
            .and_then(|v| v.as_str())
            .unwrap_or("Speech recognition failed.");
        Err(msg.chars().take(350).collect())
    }
}

fn finish_listening_inner(inner: &Rc<RefCell<CompanionInner>>, auto_send: bool) {
    let mut st = inner.borrow_mut();
    if !st.listening {
        return;
    }
    st.auto_send_after_listen = auto_send;
    if let Some(flags) = &st.voice_flags {
        FlagFilePair::touch(&flags.stop_path);
    }
    if let Some(p) = &st.panel {
        set_health_badge_visible_text(
            &p.health_badge,
            if auto_send {
                "Transcribing & sending…"
            } else {
                "Transcribing…"
            },
        );
        p.entry.set_placeholder_text(Some(if auto_send {
            "Transcribing & sending…"
        } else {
            "Transcribing…"
        }));
    }
}

fn listen_inner(inner: &Rc<RefCell<CompanionInner>>) {
    {
        let st = inner.borrow();
        if st.listening {
            drop(st);
            finish_listening_inner(inner, false);
            return;
        }
        if st.streaming {
            return;
        }
    }

    focus_inner(inner);

    let Some(flags) = FlagFilePair::create().map(Arc::new) else {
        return;
    };
    let (scripts_dir, generation) = {
        let mut st = inner.borrow_mut();
        let Some(generation) = st.panel.as_ref().map(|p| p.panel_generation) else {
            return;
        };
        st.listening = true;
        st.auto_send_after_listen = false;
        st.voice_flags = Some(Arc::clone(&flags));
        if let Some(p) = &st.panel {
            set_health_badge_visible_text(&p.health_badge, "Listening…");
            p.entry.set_placeholder_text(Some("Listening…"));
            set_status_text(&p.status, "");
        }
        (st.paths.scripts_dir.clone(), generation)
    };
    update_controls_inner(inner);
    set_characters_phase(inner, OrbPhase::Listening, false);

    let req = serde_json::json!({
        "stop_flag": flags.stop_path,
        "cancel_flag": flags.cancel_path,
    });
    let inner_done = Rc::clone(inner);
    glib::MainContext::default().spawn_local(async move {
        let res = gio::spawn_blocking(move || -> Result<String, String> {
            let _keep_flags = flags;
            invoke_transcribe_bridge(&scripts_dir, &req)
        })
        .await;

        let mut should_auto_send = false;
        {
            let mut st = inner_done.borrow_mut();
            if !st.is_active_generation(generation) {
                return;
            }
            let auto_send = st.auto_send_after_listen;
            st.listening = false;
            st.auto_send_after_listen = false;
            st.voice_flags = None;
            let restore_badge = st.health_base_text.clone();
            if let Some(p) = &st.panel {
                set_health_badge_visible_text(&p.health_badge, &restore_badge);
                p.entry
                    .set_placeholder_text(Some("Ask anything, or /openclaw…"));
                match res {
                    Ok(Ok(text)) => {
                        let existing = p.entry.text().trim().to_owned();
                        let combined = if existing.is_empty() || auto_send {
                            text.trim().to_owned()
                        } else if text.trim().is_empty() {
                            existing
                        } else {
                            format!("{existing} {}", text.trim())
                        };
                        p.entry.set_text(&combined);
                        p.entry.set_position(-1);
                        p.entry.grab_focus();
                        set_status_text(&p.status, "");
                        should_auto_send = auto_send && !combined.is_empty();
                    }
                    Ok(Err(msg)) => set_status_text(&p.status, &msg),
                    Err(_) => set_status_text(&p.status, "Voice transcription failed."),
                }
            }
        }
        set_characters_phase(&inner_done, OrbPhase::Idle, false);
        update_controls_inner(&inner_done);
        if should_auto_send {
            send_from_entry_inner(&inner_done);
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tracking_target_follows_below_bar_and_zeros_outside_zone() {
        let mon = (1920.0, 1080.0);
        let center = (960.0, 24.0);
        // Halfway across the expanded ±38% width (364.8px) and 55% height (297px) tracking zone.
        let (gx, gy) = tracking_target((960.0 + 364.8, 24.0 + 297.0), center, mon, false);
        assert!((gx - 0.5).abs() < 1e-6);
        assert!((gy - 0.5).abs() < 1e-6);
        assert_eq!(pointer_poll_interval((960.0 + 364.8, 24.0 + 297.0), center, mon), 65);

        // Far away on the screen returns to neutral rest and backs off polling.
        assert_eq!(tracking_target((100.0, 900.0), center, mon, false), (0.0, 0.0));
        assert_eq!(pointer_poll_interval((100.0, 900.0), center, mon), 160);
    }

    #[test]
    fn post_land_pose_dazzles_looks_left_right_and_blends_smoothly() {
        // Full dazzled spiral hold through POST_LAND_DAZZLE_HOLD_SECS (0.50s).
        let (dz_hold, look0, blend0) = post_land_pose(0.30);
        assert_eq!(dz_hold, 1.0);
        assert_eq!(look0, (0.0, 0.0));
        assert_eq!(blend0, 0.0);

        // Smooth continuous morph from dazzled -> default eyes between 0.50s and 1.05s.
        let (dz_mid, _, _) = post_land_pose(0.775);
        assert!(dz_mid > 0.3 && dz_mid < 0.7, "expected mid morph, got {dz_mid}");

        // Unhurried glance left, hold, then glance right, hold.
        let (dz_l, look_l, blend_l) = post_land_pose(1.55);
        assert_eq!(dz_l, 0.0);
        assert!(look_l.0 < -4.5, "expected left glance, got {:?}", look_l);
        assert_eq!(blend_l, 0.0);

        let (dz_r, look_r, blend_r) = post_land_pose(2.25);
        assert_eq!(dz_r, 0.0);
        assert!(look_r.0 > 4.5, "expected right glance, got {:?}", look_r);
        assert_eq!(blend_r, 0.0);

        // Smoothstep handoff into cursor tracking, reaching 1.0 after POST_LAND_TOTAL_SECS.
        let (_, _, blend_mid) = post_land_pose(2.95);
        assert!(blend_mid > 0.3 && blend_mid < 0.7);
        let (dz_done, _, blend_done) = post_land_pose(POST_LAND_TOTAL_SECS + 0.1);
        assert_eq!(dz_done, 0.0);
        assert_eq!(blend_done, 1.0);
    }

    #[test]
    fn orb_pointer_targets_clamp_and_detect_proximity() {
        let (tx, ty, scale, near) = orb_pointer_targets(10.0, -5.0);
        assert!((tx - 3.6).abs() < 1e-9);
        assert!((ty - (-1.4)).abs() < 1e-9);
        assert!((scale - 1.0).abs() < 1e-9);
        assert!(near);

        let (tx_far, ty_far, scale_far, near_far) = orb_pointer_targets(100.0, -50.0);
        assert!((tx_far - 9.5).abs() < 1e-9);
        assert!((ty_far - (-4.5)).abs() < 1e-9);
        assert!((scale_far - 1.0).abs() < 1e-9);
        assert!(!near_far);
    }

    #[test]
    fn orb_ink_handles_y2k_air_and_accent_luminance() {
        let p = Palette {
            material: Some("y2k_air".to_owned()),
            ..Default::default()
        };
        let (is_air, ink) = orb_ink_and_is_air(&p);
        assert!(is_air);
        assert_eq!(ink, (0.0, 0.0, 0.0));

        let bright = Palette {
            primary: "#e0f0ff".to_owned(),
            ..Default::default()
        };
        let (is_air_b, ink_b) = orb_ink_and_is_air(&bright);
        assert!(!is_air_b);
        assert!(ink_b.0 < 0.2);

        let dark = Palette {
            primary: "#1a2030".to_owned(),
            ..Default::default()
        };
        let (_, ink_d) = orb_ink_and_is_air(&dark);
        assert_eq!(ink_d, (1.0, 1.0, 1.0));
    }

    #[test]
    fn mochi_cloud_themes_are_monochrome_and_eye_sparkle_is_clean_black() {
        for theme in ["cloud", "cloud_ink"] {
            let light = Palette {
                theme: theme.to_owned(),
                bg: "#f4f8ff".to_owned(),
                primary: "#2252d6".to_owned(),
                ..Default::default()
            };
            assert_eq!(
                mochi_body_and_ink(&light),
                (CompanionBodyStyle::White, (0.0, 0.0, 0.0))
            );
            let dark = Palette {
                theme: theme.to_owned(),
                bg: "#0b1224".to_owned(),
                primary: "#7aa8ff".to_owned(),
                ..Default::default()
            };
            assert_eq!(
                mochi_body_and_ink(&dark),
                (CompanionBodyStyle::Black, (1.0, 1.0, 1.0))
            );
        }

        assert_eq!(
            eye_catchlight_rgba(true, false, true, 1.0),
            (0.0, 0.0, 0.0, 1.0)
        );
        assert_eq!(
            eye_catchlight_rgba(false, false, true, 1.0),
            (1.0, 1.0, 1.0, 0.94)
        );
    }

    #[test]
    fn mouth_pose_cycles_through_hand_drawn_cues() {
        assert_eq!(mouth_pose_at(0.0), MouthCue::Rest);
        assert_eq!(mouth_pose_at(0.12), MouthCue::DSmall);
        assert_eq!(mouth_pose_at(0.36), MouthCue::DWide);
        assert_eq!(mouth_pose_at(0.55), MouthCue::OSmall);
    }

    #[test]
    fn conversation_is_bounded() {
        let mut conv = Vec::new();
        for i in 0..48 {
            append_conversation(
                &mut conv,
                TranscriptItem {
                    who: "You".into(),
                    is_assistant: false,
                    text: format!("msg {i}"),
                    prompt_for_retry: None,
                    provenance: None,
                },
            );
        }
        assert_eq!(conv.len(), MAX_CONVERSATION_ITEMS);
        assert_eq!(conv[0].text, "msg 8");
        assert_eq!(conv[MAX_CONVERSATION_ITEMS - 1].text, "msg 47");
    }

    #[test]
    fn panel_generation_resets_streaming_and_rejects_stale_completions() {
        let controller = CompanionController::new(
            RepoPaths::resolve(),
            None,
            Palette::default(),
            CompanionHooks::default(),
        );
        let mut st = controller.inner.borrow_mut();

        let gen1 = st.open_new_generation();
        st.streaming = true;
        st.listening = true;
        assert!(st.generation_matches(gen1, true));

        st.reset_in_flight_for_close();
        assert!(!st.streaming);
        assert!(!st.listening);
        assert!(!st.generation_matches(gen1, true));

        let gen2 = st.open_new_generation();
        assert_ne!(gen2, gen1);
        assert!(!st.streaming);
        assert!(!st.listening);
        assert!(!st.generation_matches(gen1, true));
        assert!(st.generation_matches(gen2, true));
    }

    #[test]
    fn wait_child_with_timeout_kills_hung_child_promptly() {
        let child = Command::new("sh")
            .arg("-c")
            .arg("sleep 5")
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .expect("spawn sleep");
        let start = Instant::now();
        let err = wait_child_with_timeout(child, Duration::from_millis(80))
            .expect_err("hung child should time out");
        assert!(err.contains("timed out"));
        assert!(start.elapsed() < Duration::from_secs(2));
    }
}
