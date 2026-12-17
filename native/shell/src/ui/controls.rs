//! Control popups (sound, network, bluetooth + pairing, battery, cpu, media).

use std::cell::{Cell, RefCell};
use std::collections::HashMap;
use std::f64::consts::PI;
use std::path::PathBuf;
use std::rc::Rc;
use std::time::{Duration, Instant};

use gtk4::{gio, glib};
use gtk4::prelude::*;

use crate::config::theme::{Palette, parse_hex_rgb_f64};
use crate::platform::layer::{LayerConfig, init_layer_window};
use crate::state::controls::{
    AirplaneState, AudioKind, BluetoothAgent, BluetoothOp, BluetoothState, ControlError,
    ULTRA_POWER_SAVER_PROFILE,
    CpuActivity, MediaAction, NetworkState, PairingEvent, PairingPromptKind, PairingReply,
    PairingResponder, PowerState, SoundState, airplane_mode, bluetooth_device, bluetooth_power,
    bluetooth_start_discovery, bluetooth_stop_discovery, connection_activate, device_description,
    media_control, move_sink_input, network_disconnect, format_battery_estimate, power_profile_label, read_bluetooth,
    read_cpu_activity_with_pids, read_network, read_power, read_sound, set_audio_port,
    set_charging_mode, set_default_sink, set_default_source, set_power_profile, set_sink_input_mute,
    set_sink_input_volume, set_sink_mute, set_sink_volume, set_source_mute, set_source_volume,
    spawn_control, validate_passkey, wifi_connect, wifi_enabled, wifi_scan,
};
use crate::state::media::{MediaSnapshot, cached_art, player_desktop_ids, snapshot as read_media_snapshot};
use crate::ui::battery::{draw_bold_check, draw_power_profile_dot, power_profile_color};
use crate::ui::charge_range::charge_range;
use crate::ui::motion::MotionPolicy;

const BUSY_NOTICE_DELAY: Duration = Duration::from_millis(450);
const VOLUME_DEBOUNCE: Duration = Duration::from_millis(250);
const MEDIA_RELOAD_DEBOUNCE: Duration = Duration::from_millis(150);
const CPU_FOLLOWUP_DELAY: Duration = Duration::from_millis(750);
const CPU_LIVE_REFRESH_DELAY: Duration = Duration::from_millis(2000);
const MEMORY_HISTORY_LIMIT: usize = 32;
const BT_SCAN_REFRESH_SECS: u32 = 4;
const DEFAULT_MAX_BODY_HEIGHT: i32 = 480;
const PAIRING_DIALOG_WIDTH: i32 = 400;

/// Built-in bar control popup variants matching `shell_controls.py`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum ControlKind {
    Sound,
    Network,
    Bluetooth,
    Battery,
    Cpu,
    Media,
}

impl ControlKind {
    /// Human-readable popup header title matching `shell_controls.py`.
    pub const fn title(self) -> &'static str {
        match self {
            Self::Sound => "Sound",
            Self::Network => "Network",
            Self::Bluetooth => "Bluetooth",
            Self::Battery => "Power",
            Self::Cpu => "System activity",
            Self::Media => "Now playing",
        }
    }

    /// Wayland layer-shell namespace for this control popup.
    pub const fn layer_namespace(self) -> &'static str {
        match self {
            Self::Sound => "glass-sound",
            Self::Network => "glass-network",
            Self::Bluetooth => "glass-bluetooth",
            Self::Battery => "glass-battery",
            Self::Cpu => "glass-cpu",
            Self::Media => "glass-media",
        }
    }
}

/// Optional initial state passed when opening a control popup.
#[derive(Clone, Debug, Default)]
pub struct ControlsInit {
    pub style: String,
    pub palette: Palette,
    pub sound: Option<SoundState>,
    pub network: Option<NetworkState>,
    pub media: Option<MediaSnapshot>,
    pub cpu: Option<CpuActivity>,
}

pub type SoundCachedCallback = Rc<dyn Fn(&SoundState)>;
pub type NetworkCachedCallback = Rc<dyn Fn(&NetworkState)>;

/// Host callbacks invoked by `ControlsPanel` during user interactions.
#[derive(Clone, Default)]
pub struct ControlsCallbacks {
    pub on_refresh_status: Option<Rc<dyn Fn()>>,
    pub on_airplane_feedback: Option<Rc<dyn Fn(AirplaneState)>>,
    pub on_panel_changed: Option<Rc<dyn Fn()>>,
    pub on_ready: Option<Rc<dyn Fn()>>,
    pub on_sound_cached: Option<SoundCachedCallback>,
    pub on_network_cached: Option<NetworkCachedCallback>,
    pub on_open_task_manager: Option<Rc<dyn Fn()>>,
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
struct WifiPromptDraft {
    key: String,
    ssid: String,
    password: String,
    focused: bool,
}

#[derive(Clone)]
struct MediaPayload {
    snapshot: Option<MediaSnapshot>,
    art_path: Option<PathBuf>,
    desktop_ids: Vec<String>,
}

struct PanelInner {
    kind: ControlKind,
    monitor: Option<gdk4::Monitor>,
    style: String,
    palette: RefCell<Palette>,
    callbacks: ControlsCallbacks,
    root: gtk4::Box,
    busy_spinner: gtk4::DrawingArea,
    busy_active: Rc<Cell<bool>>,
    busy_started: Rc<Cell<Instant>>,
    busy_tick: RefCell<Option<gtk4::TickCallbackId>>,
    feedback_label: gtk4::Label,
    scroll: gtk4::ScrolledWindow,
    body: gtk4::Box,
    closed: Cell<bool>,
    ready_notified: Cell<bool>,
    generation: Cell<u64>,
    busy_timer: RefCell<Option<glib::SourceId>>,
    refresh_timer: RefCell<Option<glib::SourceId>>,
    live_refresh: RefCell<Option<glib::SourceId>>,
    reading: Cell<bool>,
    mutations: Cell<u32>,
    cpu_followup_timer: RefCell<Option<glib::SourceId>>,
    media_reload_timer: RefCell<Option<glib::SourceId>>,
    volume_timers: RefCell<HashMap<String, glib::SourceId>>,
    discovering_adapter: RefCell<Option<String>>,
    bt_agent: RefCell<Option<BluetoothAgent>>,
    pairing_dialog: RefCell<Option<gtk4::Window>>,
    active_wifi_prompt: RefCell<Option<WifiPromptDraft>>,
    last_sound: RefCell<Option<SoundState>>,
    last_power: RefCell<Option<PowerState>>,
    charge_range_motion: RefCell<Option<MotionPolicy>>,
    last_bluetooth: RefCell<Option<BluetoothState>>,
    last_network: RefCell<Option<NetworkState>>,
    last_cpu_stat: RefCell<Option<(u64, u64)>>,
    last_cpu_pids: RefCell<HashMap<u32, u64>>,
    memory_history: RefCell<Vec<(u8, Option<u8>)>>,
    preferred_media_player: RefCell<Option<String>>,
    last_bt_devices: RefCell<Vec<(String, String)>>,
}

/// Self-contained controller and widget tree for one control popup.
#[derive(Clone)]
pub struct ControlsPanel {
    inner: Rc<PanelInner>,
}

/// Profiles offered as choices in the bar popup.
///
/// Ultra Power Saver is disclaimer-gated and extreme enough to feel broken,
/// so it is only enabled from Settings. The bar still lists it while it is
/// active so the current state stays visible and one tap on a standard
/// profile turns it off.
fn visible_power_profiles(state: &PowerState) -> Vec<&str> {
    state
        .profiles
        .iter()
        .map(String::as_str)
        .filter(|profile| *profile != ULTRA_POWER_SAVER_PROFILE || state.current == *profile)
        .collect()
}

impl ControlsPanel {
    /// Build a control panel inside a `gtk4::Box` and trigger its initial load.
    pub fn new(
        kind: ControlKind,
        monitor: Option<gdk4::Monitor>,
        init: ControlsInit,
        callbacks: ControlsCallbacks,
    ) -> Self {
        let root = gtk4::Box::new(gtk4::Orientation::Vertical, 10);
        root.add_css_class("controls-panel");

        let header = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
        let title_label = gtk4::Label::new(Some(kind.title()));
        title_label.add_css_class("notification-title");
        title_label.set_xalign(0.0);
        title_label.set_hexpand(true);
        header.append(&title_label);

        let busy_spinner = gtk4::DrawingArea::new();
        busy_spinner.add_css_class("panel-busy-spinner");
        busy_spinner.set_content_width(16);
        busy_spinner.set_content_height(16);
        busy_spinner.set_valign(gtk4::Align::Center);
        busy_spinner.set_halign(gtk4::Align::Center);
        busy_spinner.set_visible(false);
        let busy_active = Rc::new(Cell::new(false));
        let busy_started = Rc::new(Cell::new(Instant::now()));
        header.append(&busy_spinner);

        root.append(&header);

        let feedback_label = gtk4::Label::new(None);
        feedback_label.add_css_class("panel-feedback");
        feedback_label.set_xalign(0.0);
        feedback_label.set_wrap(true);
        feedback_label.set_wrap_mode(gtk4::pango::WrapMode::WordChar);
        feedback_label.set_visible(false);
        root.append(&feedback_label);

        let body = gtk4::Box::new(gtk4::Orientation::Vertical, 10);
        let scroll = gtk4::ScrolledWindow::builder()
            .hscrollbar_policy(gtk4::PolicyType::Never)
            .vscrollbar_policy(if kind == ControlKind::Media {
                gtk4::PolicyType::Never
            } else {
                gtk4::PolicyType::Automatic
            })
            .propagate_natural_height(true)
            .max_content_height(DEFAULT_MAX_BODY_HEIGHT)
            .child(&body)
            .build();
        root.append(&scroll);

        let preferred_media_player = init
            .media
            .as_ref()
            .map(|m| m.player.clone())
            .filter(|p| !p.is_empty());
        let initial_stat = init.cpu.as_ref().and_then(|c| c.proc_stat);
        let initial_pids = init
            .cpu
            .as_ref()
            .map(|c| c.proc_pid_ticks.clone())
            .unwrap_or_default();
        let memory_history = init.cpu.as_ref()
            .map(|cpu| vec![(cpu.memory_percent, cpu.swap_percent)])
            .unwrap_or_default();

        let inner = Rc::new(PanelInner {
            kind,
            monitor,
            style: init.style,
            palette: RefCell::new(init.palette),
            callbacks,
            root: root.clone(),
            busy_spinner: busy_spinner.clone(),
            busy_active: busy_active.clone(),
            busy_started: busy_started.clone(),
            busy_tick: RefCell::new(None),
            feedback_label,
            scroll,
            body,
            closed: Cell::new(false),
            ready_notified: Cell::new(false),
            generation: Cell::new(0),
            busy_timer: RefCell::new(None),
            refresh_timer: RefCell::new(None),
            live_refresh: RefCell::new(None),
            reading: Cell::new(false),
            mutations: Cell::new(0),
            cpu_followup_timer: RefCell::new(None),
            media_reload_timer: RefCell::new(None),
            volume_timers: RefCell::new(HashMap::new()),
            discovering_adapter: RefCell::new(None),
            bt_agent: RefCell::new(None),
            pairing_dialog: RefCell::new(None),
            active_wifi_prompt: RefCell::new(None),
            last_sound: RefCell::new(None),
            last_power: RefCell::new(None),
            charge_range_motion: RefCell::new(None),
            last_bluetooth: RefCell::new(None),
            last_network: RefCell::new(None),
            last_cpu_stat: RefCell::new(initial_stat),
            last_cpu_pids: RefCell::new(initial_pids),
            memory_history: RefCell::new(memory_history),
            preferred_media_player: RefCell::new(preferred_media_player),
            last_bt_devices: RefCell::new(Vec::new()),
        });

        let panel = Self { inner };

        let spinner_panel = panel.clone();
        panel.inner.busy_spinner.set_draw_func(move |_area, cr, width, height| {
            let (r, g, b) = parse_hex_rgb_f64(&spinner_panel.inner.palette.borrow().primary)
                .unwrap_or((0.80, 0.65, 0.97));
            let w = width as f64;
            let h = height as f64;
            let cx = w / 2.0;
            let cy = h / 2.0;
            let stroke = (w.min(h) * 0.14).max(1.8);
            let radius = w.min(h) / 2.0 - stroke / 2.0 - 0.5;
            if radius <= 1.0 {
                return;
            }
            cr.set_line_width(stroke);
            cr.set_line_cap(gtk4::cairo::LineCap::Round);
            cr.set_source_rgba(r, g, b, 0.22);
            cr.arc(cx, cy, radius, 0.0, 2.0 * PI);
            let _ = cr.stroke();
            let anim = gtk4::Settings::default().is_none_or(|s| s.is_gtk_enable_animations());
            let elapsed = if spinner_panel.inner.busy_active.get() && anim {
                spinner_panel.inner.busy_started.get().elapsed().as_secs_f64()
            } else {
                0.0
            };
            let angle = (elapsed * 5.2) % (2.0 * PI) - PI / 2.0;
            cr.set_source_rgba(r, g, b, 0.96);
            cr.arc(cx, cy, radius, angle, angle + PI * 1.15);
            let _ = cr.stroke();
        });

        {
            let p = panel.clone();
            root.connect_unmap(move |_| p.close());
        }
        {
            let p = panel.clone();
            root.connect_destroy(move |_| p.close());
        }

        if kind == ControlKind::Bluetooth {
            panel.start_bluetooth_agent();
        }

        match (kind, init.sound, init.network, init.cpu, init.media) {
            (ControlKind::Sound, Some(sound), _, _, _) => {
                panel.render_sound(&sound);
                panel.refresh();
            }
            (ControlKind::Network, _, Some(net), _, _) => {
                panel.render_network(&net);
                panel.refresh();
            }
            (ControlKind::Cpu, _, _, Some(cpu), _) => {
                panel.render_cpu(&cpu);
                panel.refresh();
            }
            (ControlKind::Media, _, _, _, Some(snap)) => {
                panel.render_media(&MediaPayload {
                    snapshot: Some(snap),
                    art_path: None,
                    desktop_ids: Vec::new(),
                });
                panel.reload_media();
            }
            _ => panel.refresh(),
        }

        if matches!(kind, ControlKind::Sound | ControlKind::Network | ControlKind::Bluetooth | ControlKind::Battery) {
            let weak = Rc::downgrade(&panel.inner);
            let id = glib::timeout_add_seconds_local(4, move || {
                let Some(inner) = weak.upgrade() else {
                    return glib::ControlFlow::Break;
                };
                if !inner.reading.get() && inner.mutations.get() == 0
                    && inner.volume_timers.borrow().is_empty()
                    && inner.refresh_timer.borrow().is_none()
                    && inner.pairing_dialog.borrow().is_none()
                {
                    ControlsPanel { inner }.refresh();
                }
                glib::ControlFlow::Continue
            });
            *panel.inner.live_refresh.borrow_mut() = Some(id);
        }

        panel
    }

    /// Whether the panel has already rendered initial content or an error notice.
    pub fn is_ready(&self) -> bool {
        self.inner.ready_notified.get()
    }

    /// Root container widget to mount inside `PopupManager`.
    pub fn widget(&self) -> &gtk4::Box {
        &self.inner.root
    }

    /// Adjust the scrollable body's maximum height to match monitor constraints.
    pub fn set_max_body_height(&self, max_height: i32) {
        self.inner.scroll.set_max_content_height(max_height.max(120));
    }

    /// Update the live palette used by custom Cairo dashboard graphs and gauges.
    pub fn set_palette(&self, palette: Palette) {
        *self.inner.palette.borrow_mut() = palette;
    }

    /// Reload data for the current panel kind.
    pub fn refresh(&self) {
        if self.inner.closed.get() {
            return;
        }
        match self.inner.kind {
            ControlKind::Sound => self.refresh_sound(),
            ControlKind::Network => self.refresh_network(),
            ControlKind::Bluetooth => self.refresh_bluetooth(),
            ControlKind::Battery => self.refresh_battery(),
            ControlKind::Cpu => self.refresh_cpu(),
            ControlKind::Media => self.reload_media(),
        }
    }

    /// Reload MPRIS media snapshot and cached album art asynchronously.
    pub fn reload_media(&self) {
        if self.inner.kind != ControlKind::Media || self.inner.closed.get() {
            return;
        }
        let generation = self.next_generation();
        let preferred = self.inner.preferred_media_player.borrow().clone();
        let panel = self.clone();
        spawn_control(
            move || {
                let snapshot = read_media_snapshot(preferred.as_deref(), true);
                let art_path = snapshot
                    .as_ref()
                    .filter(|s| !s.art_url.is_empty())
                    .and_then(|s| cached_art(&s.art_url));
                let desktop_ids = snapshot.as_ref().map(player_desktop_ids).unwrap_or_default();
                MediaPayload { snapshot, art_path, desktop_ids }
            },
            move |payload| {
                if panel.is_stale(generation) {
                    return;
                }
                if let Some(snap) = &payload.snapshot
                    && !snap.player.is_empty()
                {
                    *panel.inner.preferred_media_player.borrow_mut() = Some(snap.player.clone());
                }
                panel.render_media(&payload);
            },
        );
    }

    /// Cancel pending timers, stop active BlueZ discovery, and unregister the pairing agent.
    pub fn close(&self) {
        if self.inner.closed.replace(true) {
            return;
        }
        clear_source(&self.inner.busy_timer);
        self.inner.busy_active.set(false);
        if let Some(tick) = self.inner.busy_tick.borrow_mut().take() {
            tick.remove();
        }
        clear_source(&self.inner.refresh_timer);
        clear_source(&self.inner.live_refresh);
        clear_source(&self.inner.cpu_followup_timer);
        clear_source(&self.inner.media_reload_timer);
        clear_volume_timers(&self.inner.volume_timers);
        self.inner.charge_range_motion.borrow_mut().take();

        if let Some(win) = self.inner.pairing_dialog.borrow_mut().take() {
            win.close();
        }
        if let Some(mut agent) = self.inner.bt_agent.borrow_mut().take() {
            agent.close();
        }
        if let Some(adapter) = self.inner.discovering_adapter.borrow_mut().take() {
            spawn_control(move || bluetooth_stop_discovery(&adapter), |_| {});
        }
    }

    fn next_generation(&self) -> u64 {
        self.inner.reading.set(true);
        let next = self.inner.generation.get().wrapping_add(1);
        self.inner.generation.set(next);
        next
    }

    fn is_stale(&self, generation: u64) -> bool {
        if self.inner.closed.get() || self.inner.generation.get() != generation {
            return true;
        }
        self.inner.reading.set(false);
        false
    }

    fn set_notice(&self, message: Option<&str>, visible: bool) {
        if self.inner.closed.get() {
            return;
        }
        match message {
            Some(text) if visible && !text.is_empty() => {
                self.inner.feedback_label.set_text(text);
                self.inner.feedback_label.set_visible(true);
                self.mark_ready();
            }
            _ => {
                self.inner.feedback_label.set_text("");
                self.inner.feedback_label.set_visible(false);
            }
        }
    }

    fn clear_body(&self) {
        clear_box(&self.inner.body);
    }

    fn mark_ready(&self) {
        if !self.inner.ready_notified.replace(true)
            && let Some(cb) = &self.inner.callbacks.on_ready
        {
            cb();
        }
    }

    fn notify_panel_changed(&self) {
        self.mark_ready();
        if let Some(cb) = &self.inner.callbacks.on_panel_changed {
            cb();
        }
    }

    fn notify_status_refresh(&self) {
        if let Some(cb) = &self.inner.callbacks.on_refresh_status {
            cb();
        }
    }

    fn set_busy(&self, active: bool) {
        if self.inner.closed.get() {
            return;
        }
        self.inner.busy_active.set(active);
        self.inner.busy_spinner.set_visible(active);
        if let Some(tick) = self.inner.busy_tick.borrow_mut().take() {
            tick.remove();
        }
        if active {
            self.inner.busy_started.set(Instant::now());
            let anim = gtk4::Settings::default().is_none_or(|s| s.is_gtk_enable_animations());
            if anim {
                let busy_flag = self.inner.busy_active.clone();
                let tick = self.inner.busy_spinner.add_tick_callback(move |area, _clock| {
                    if !busy_flag.get() {
                        return glib::ControlFlow::Break;
                    }
                    area.queue_draw();
                    glib::ControlFlow::Continue
                });
                *self.inner.busy_tick.borrow_mut() = Some(tick);
            }
            self.inner.busy_spinner.queue_draw();
        }
    }

    fn run_mutation<T, F, O>(&self, work: F, on_ok: O)
    where
        T: Send + 'static,
        F: FnOnce() -> Result<T, ControlError> + Send + 'static,
        O: FnOnce(&Self, T) + 'static,
    {
        if self.inner.closed.get() {
            return;
        }
        self.inner.mutations.set(self.inner.mutations.get() + 1);
        self.inner.generation.set(self.inner.generation.get() + 1);
        self.inner.reading.set(false);
        if self.inner.kind == ControlKind::Battery {
            self.inner.body.set_sensitive(false);
        }
        clear_source(&self.inner.busy_timer);
        self.set_busy(false);
        self.set_notice(None, false);

        let panel_for_busy = self.clone();
        let busy_id = glib::timeout_add_local_once(BUSY_NOTICE_DELAY, move || {
            panel_for_busy.inner.busy_timer.borrow_mut().take();
            if !panel_for_busy.inner.closed.get() {
                panel_for_busy.set_busy(true);
            }
        });
        *self.inner.busy_timer.borrow_mut() = Some(busy_id);

        let panel = self.clone();
        spawn_control(work, move |result| {
            panel.inner.mutations.set(panel.inner.mutations.get() - 1);
            clear_source(&panel.inner.busy_timer);
            // Power changes outlive the popup and still need to update the bar.
            if panel.inner.kind == ControlKind::Battery && result.is_ok() {
                panel.notify_status_refresh();
            }
            if panel.inner.closed.get() {
                return;
            }
            panel.set_busy(false);
            if panel.inner.kind == ControlKind::Battery {
                panel.inner.body.set_sensitive(true);
            }
            match result {
                Ok(value) => {
                    panel.set_notice(None, false);
                    on_ok(&panel, value);
                }
                Err(err) => {
                    panel.set_notice(Some(&err.message), true);
                    if panel.inner.kind == ControlKind::Battery {
                        panel.refresh_battery();
                    }
                }
            }
        });
    }

    fn refresh_sound(&self) {
        let generation = self.next_generation();
        let panel = self.clone();
        spawn_control(read_sound, move |result| {
            if panel.is_stale(generation) {
                return;
            }
            match result {
                Ok(state) => {
                    if let Some(cb) = &panel.inner.callbacks.on_sound_cached {
                        cb(&state);
                    }
                    panel.set_notice(None, false);
                    panel.render_sound(&state);
                }
                Err(err) => {
                    panel.set_notice(Some(&err.message), true);
                }
            }
        });
    }

    fn render_sound(&self, state: &SoundState) {
        if self.inner.last_sound.borrow().as_ref() == Some(state) {
            self.mark_ready();
            return;
        }
        *self.inner.last_sound.borrow_mut() = Some(state.clone());
        self.clear_body();
        let body = &self.inner.body;

        if state.outputs.is_empty() {
            body.append(&dim_or_body_label("No sound output is available.", false));
        } else {
            for sink in &state.outputs {
                body.append(&self.build_audio_device_row(AudioKind::Sink, sink));
            }
        }

        if !state.inputs.is_empty() {
            body.append(&gtk4::Separator::new(gtk4::Orientation::Horizontal));
            let title = dim_or_body_label("Inputs", false);
            title.add_css_class("panel-section-title");
            body.append(&title);
            for source in &state.inputs {
                body.append(&self.build_audio_device_row(AudioKind::Source, source));
            }
        }

        if !state.apps.is_empty() {
            body.append(&gtk4::Separator::new(gtk4::Orientation::Horizontal));
            let title = dim_or_body_label("Applications", false);
            title.add_css_class("panel-section-title");
            body.append(&title);
            for app in &state.apps {
                body.append(&self.build_audio_app_row(app, &state.outputs));
            }
        }

        self.notify_panel_changed();
    }

    fn build_audio_device_row(
        &self,
        kind: AudioKind,
        device: &crate::state::controls::AudioDevice,
    ) -> gtk4::Box {
        let col = gtk4::Box::new(gtk4::Orientation::Vertical, 4);
        let top = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);

        let select_text = check_prefix(device.default, &device.name);
        let select_btn = left_aligned_button(&select_text);
        select_btn.set_hexpand(true);
        {
            let p = self.clone();
            let id = device.id.clone();
            select_btn.connect_clicked(move |_| {
                let target = id.clone();
                p.run_mutation(
                    move || match kind {
                        AudioKind::Sink => set_default_sink(&target),
                        AudioKind::Source => set_default_source(&target),
                        AudioKind::SinkInput => Ok(()),
                    },
                    |panel, ()| {
                        panel.refresh_sound();
                        panel.notify_status_refresh();
                    },
                );
            });
        }
        top.append(&select_btn);

        let muted = Rc::new(Cell::new(device.mute));
        let mute_btn = gtk4::Button::from_icon_name(mute_icon_name(kind, device.mute));
        mute_btn.set_tooltip_text(Some(mute_tooltip(kind, device.mute)));
        {
            let p = self.clone();
            let id = device.id.clone();
            let muted_cell = muted.clone();
            let btn_ref = mute_btn.clone();
            mute_btn.connect_clicked(move |_| {
                let next_mute = !muted_cell.get();
                muted_cell.set(next_mute);
                btn_ref.set_icon_name(mute_icon_name(kind, next_mute));
                btn_ref.set_tooltip_text(Some(mute_tooltip(kind, next_mute)));
                let target = id.clone();
                spawn_control(
                    move || match kind {
                        AudioKind::Sink => set_sink_mute(&target, next_mute),
                        AudioKind::Source => set_source_mute(&target, next_mute),
                        AudioKind::SinkInput => set_sink_input_mute(&target, next_mute),
                    },
                    {
                        let panel = p.clone();
                        let reverted_cell = muted_cell.clone();
                        let revert_btn = btn_ref.clone();
                        move |res: Result<(), ControlError>| {
                            if panel.inner.closed.get() {
                                return;
                            }
                            if let Err(err) = res {
                                let prev = !next_mute;
                                reverted_cell.set(prev);
                                revert_btn.set_icon_name(mute_icon_name(kind, prev));
                                revert_btn.set_tooltip_text(Some(mute_tooltip(kind, prev)));
                                panel.set_notice(Some(&err.message), true);
                            } else {
                                panel.set_notice(None, false);
                                panel.notify_status_refresh();
                            }
                        }
                    },
                );
            });
        }
        top.append(&mute_btn);
        col.append(&top);

        let scale = gtk4::Scale::with_range(gtk4::Orientation::Horizontal, 0.0, 100.0, 1.0);
        scale.set_draw_value(true);
        scale.set_value(f64::from(device.volume));
        {
            let p = self.clone();
            let key = format!(
                "{}:{}",
                match kind {
                    AudioKind::Sink => "sink",
                    AudioKind::Source => "source",
                    AudioKind::SinkInput => "app",
                },
                device.id
            );
            let id = device.id.clone();
            scale.connect_value_changed(move |sc| {
                let pct = sc.value().round() as i32;
                let target = id.clone();
                p.schedule_debounced_volume(&key, move || match kind {
                    AudioKind::Sink => set_sink_volume(&target, pct),
                    AudioKind::Source => set_source_volume(&target, pct),
                    AudioKind::SinkInput => set_sink_input_volume(&target, pct),
                });
            });
        }
        col.append(&scale);

        if device.ports.len() > 1 {
            let ports_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
            for port in &device.ports {
                let label = check_prefix(port.name == device.port, &port.description);
                let btn = gtk4::Button::with_label(&label);
                let p = self.clone();
                let dev_id = device.id.clone();
                let port_name = port.name.clone();
                btn.connect_clicked(move |_| {
                    let target = dev_id.clone();
                    let pname = port_name.clone();
                    p.run_mutation(
                        move || set_audio_port(kind, &target, &pname),
                        |panel, ()| {
                            panel.refresh_sound();
                            panel.notify_status_refresh();
                        },
                    );
                });
                ports_row.append(&btn);
            }
            col.append(&ports_row);
        }

        col
    }

    fn build_audio_app_row(
        &self,
        app: &crate::state::controls::AudioApp,
        outputs: &[crate::state::controls::AudioDevice],
    ) -> gtk4::Box {
        let col = gtk4::Box::new(gtk4::Orientation::Vertical, 4);
        let top = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);

        let name = gtk4::Label::new(Some(&app.name));
        name.set_xalign(0.0);
        name.set_hexpand(true);
        name.set_ellipsize(gtk4::pango::EllipsizeMode::End);
        top.append(&name);

        let muted = Rc::new(Cell::new(app.mute));
        let mute_btn =
            gtk4::Button::from_icon_name(mute_icon_name(AudioKind::SinkInput, app.mute));
        mute_btn.set_tooltip_text(Some(mute_tooltip(AudioKind::SinkInput, app.mute)));
        {
            let p = self.clone();
            let id = app.id.clone();
            let muted_cell = muted.clone();
            let btn_ref = mute_btn.clone();
            mute_btn.connect_clicked(move |_| {
                let next_mute = !muted_cell.get();
                muted_cell.set(next_mute);
                btn_ref.set_icon_name(mute_icon_name(AudioKind::SinkInput, next_mute));
                btn_ref.set_tooltip_text(Some(mute_tooltip(AudioKind::SinkInput, next_mute)));
                let target = id.clone();
                spawn_control(
                    move || set_sink_input_mute(&target, next_mute),
                    {
                        let panel = p.clone();
                        let reverted_cell = muted_cell.clone();
                        let revert_btn = btn_ref.clone();
                        move |res: Result<(), ControlError>| {
                            if panel.inner.closed.get() {
                                return;
                            }
                            if let Err(err) = res {
                                let prev = !next_mute;
                                reverted_cell.set(prev);
                                revert_btn
                                    .set_icon_name(mute_icon_name(AudioKind::SinkInput, prev));
                                revert_btn
                                    .set_tooltip_text(Some(mute_tooltip(AudioKind::SinkInput, prev)));
                                panel.set_notice(Some(&err.message), true);
                            } else {
                                panel.set_notice(None, false);
                            }
                        }
                    },
                );
            });
        }
        top.append(&mute_btn);
        col.append(&top);

        let scale = gtk4::Scale::with_range(gtk4::Orientation::Horizontal, 0.0, 100.0, 1.0);
        scale.set_draw_value(true);
        scale.set_value(f64::from(app.volume));
        {
            let p = self.clone();
            let key = format!("app:{}", app.id);
            let id = app.id.clone();
            scale.connect_value_changed(move |sc| {
                let pct = sc.value().round() as i32;
                let target = id.clone();
                p.schedule_debounced_volume(&key, move || set_sink_input_volume(&target, pct));
            });
        }
        col.append(&scale);

        if outputs.len() > 1 {
            let move_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
            for sink in outputs {
                let btn = gtk4::Button::with_label(&sink.name);
                btn.set_tooltip_text(Some(&format!("Move {} to {}", app.name, sink.name)));
                let p = self.clone();
                let input_id = app.id.clone();
                let sink_id = sink.id.clone();
                btn.connect_clicked(move |_| {
                    let iid = input_id.clone();
                    let sid = sink_id.clone();
                    p.run_mutation(
                        move || move_sink_input(&iid, &sid),
                        |panel, ()| panel.refresh_sound(),
                    );
                });
                move_row.append(&btn);
            }
            col.append(&move_row);
        }

        col
    }

    fn schedule_debounced_volume<F>(&self, key: &str, work: F)
    where
        F: FnOnce() -> Result<(), ControlError> + Send + Clone + 'static,
    {
        if self.inner.closed.get() {
            return;
        }
        if let Some(prev) = self.inner.volume_timers.borrow_mut().remove(key) {
            prev.remove();
        }
        let panel = self.clone();
        let key_owned = key.to_string();
        let timer_key = key.to_string();
        let id = glib::timeout_add_local_once(VOLUME_DEBOUNCE, move || {
            panel.inner.volume_timers.borrow_mut().remove(&timer_key);
            if panel.inner.closed.get() {
                return;
            }
            let p_done = panel.clone();
            let job = work.clone();
            spawn_control(job, move |res| {
                if p_done.inner.closed.get() {
                    return;
                }
                match res {
                    Ok(()) => {
                        p_done.set_notice(None, false);
                        p_done.notify_status_refresh();
                    }
                    Err(err) => {
                        p_done.set_notice(Some(&err.message), true);
                    }
                }
            });
        });
        self.inner.volume_timers.borrow_mut().insert(key_owned, id);
    }

    pub fn reload_network_if_idle(&self) {
        if self.inner.kind == ControlKind::Network
            && !self.inner.closed.get()
            && self.inner.mutations.get() == 0
        {
            self.refresh_network();
        }
    }

    fn refresh_network(&self) {
        let generation = self.next_generation();
        let panel = self.clone();
        spawn_control(read_network, move |result| {
            if panel.is_stale(generation) {
                return;
            }
            match result {
                Ok(state) => {
                    if let Some(cb) = &panel.inner.callbacks.on_network_cached {
                        cb(&state);
                    }
                    panel.set_notice(None, false);
                    panel.render_network(&state);
                }
                Err(err) => {
                    panel.set_notice(Some(&err.message), true);
                }
            }
        });
    }

    fn render_network(&self, state: &NetworkState) {
        if self.inner.last_network.borrow().as_ref() == Some(state) {
            self.mark_ready();
            return;
        }
        *self.inner.last_network.borrow_mut() = Some(state.clone());
        self.clear_body();
        let body = &self.inner.body;

        let empty_hardware = !state.wireless
            && state.devices.is_empty()
            && state.profiles.is_empty()
            && !state.airplane.available;
        if empty_hardware {
            body.append(&dim_or_body_label("No network adapter is available.", false));
            self.notify_panel_changed();
            return;
        }

        if state.airplane.available {
            let row = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
            row.append(&gtk4::Image::from_icon_name("kanso-airplane-symbolic"));
            let label = gtk4::Label::new(Some("Airplane mode"));
            label.set_xalign(0.0);
            label.set_hexpand(true);
            row.append(&label);

            let sw = gtk4::Switch::new();
            let guard = Rc::new(Cell::new(true));
            sw.set_active(state.airplane.enabled);
            guard.set(false);
            {
                let p = self.clone();
                let init_guard = guard;
                sw.connect_state_set(move |_sw, enabled| {
                    if init_guard.get() {
                        return glib::Propagation::Proceed;
                    }
                    if p.inner.mutations.get() != 0 {
                        return glib::Propagation::Stop;
                    }
                    p.inner.last_network.borrow_mut().take();
                    p.run_mutation(
                        move || airplane_mode(enabled),
                        |panel, airplane_res| {
                            if let Some(cb) = &panel.inner.callbacks.on_airplane_feedback {
                                cb(airplane_res);
                            } else if let Some(reason) = airplane_res.reason {
                                panel.set_notice(Some(&reason), true);
                            }
                            panel.refresh_network();
                            panel.notify_status_refresh();
                        },
                    );
                    glib::Propagation::Proceed
                });
            }
            row.append(&sw);
            body.append(&row);
        } else if let Some(reason) = &state.airplane.reason {
            body.append(&dim_or_body_label(reason, true));
        }

        if state.wireless && state.airplane.enabled {
            body.append(&dim_or_body_label("Wi-Fi is off in airplane mode", true));
        } else if state.wireless {
            let wifi_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
            let label = gtk4::Label::new(Some("Wi-Fi"));
            label.set_xalign(0.0);
            label.set_hexpand(true);
            wifi_row.append(&label);

            let sw = gtk4::Switch::new();
            let guard = Rc::new(Cell::new(true));
            sw.set_active(state.enabled);
            guard.set(false);
            {
                let p = self.clone();
                let init_guard = guard;
                sw.connect_state_set(move |_sw, enabled| {
                    if init_guard.get() {
                        return glib::Propagation::Proceed;
                    }
                    if !enabled {
                        *p.inner.active_wifi_prompt.borrow_mut() = None;
                    }
                    p.run_mutation(
                        move || wifi_enabled(enabled),
                        |panel, ()| {
                            panel.refresh_network();
                            panel.notify_status_refresh();
                        },
                    );
                    glib::Propagation::Proceed
                });
            }
            wifi_row.append(&sw);
            body.append(&wifi_row);

            if state.enabled && state.devices.iter().any(|device| device.kind == "wifi") {
                let scan_btn = gtk4::Button::with_label("Scan for networks");
                let p = self.clone();
                scan_btn.connect_clicked(move |_| {
                    p.run_mutation(wifi_scan, |panel, ()| panel.refresh_network());
                });
                body.append(&scan_btn);
            }
        }

        for dev in &state.devices {
            if (dev.kind != "wifi" && dev.kind != "ethernet")
                || (dev.kind == "wifi" && state.airplane.enabled)
            {
                continue;
            }
            let Some(desc) = device_description(dev, state.enabled) else {
                continue;
            };
            let row = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
            let connected = dev.state == "connected" && (dev.kind != "wifi" || state.enabled);
            if connected {
                row.add_css_class("connected-device");
            }
            let label = gtk4::Label::new(Some(&desc));
            label.set_xalign(0.0);
            label.set_hexpand(true);
            label.set_ellipsize(gtk4::pango::EllipsizeMode::End);
            row.append(&label);

            if connected {
                let disconnect_btn = gtk4::Button::with_label("Disconnect");
                let p = self.clone();
                let dev_name = dev.device.clone();
                disconnect_btn.connect_clicked(move |_| {
                    let target = dev_name.clone();
                    p.run_mutation(
                        move || network_disconnect(&target),
                        |panel, ()| {
                            panel.refresh_network();
                            panel.notify_status_refresh();
                        },
                    );
                });
                row.append(&disconnect_btn);
            }
            body.append(&row);
        }

        let visible_networks: Vec<_> = if state.enabled && !state.airplane.enabled {
            state.networks.iter().filter(|n| !n.active).collect()
        } else {
            Vec::new()
        };
        reconcile_wifi_prompt(&self.inner.active_wifi_prompt, &visible_networks);

        if !visible_networks.is_empty() {
            body.append(&gtk4::Separator::new(gtk4::Orientation::Horizontal));
            let title = dim_or_body_label("Networks", false);
            title.add_css_class("panel-section-title");
            body.append(&title);

            let mut focus_target: Option<gtk4::PasswordEntry> = None;

            for net in visible_networks {
                let key = wifi_prompt_key(&net.bssid, &net.ssid);
                let target = key.clone();
                let open_network = net.security.is_empty() || net.security == "--";
                let net_box = gtk4::Box::new(gtk4::Orientation::Vertical, 4);

                let ssid_btn = left_aligned_button(&format!("{} · {}%", net.ssid, net.signal));
                net_box.append(&ssid_btn);

                let prompt_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
                let entry = gtk4::PasswordEntry::builder()
                    .placeholder_text("Wi-Fi password")
                    .show_peek_icon(true)
                    .hexpand(true)
                    .build();
                let connect_btn = gtk4::Button::with_label("Connect");
                prompt_row.append(&entry);
                prompt_row.append(&connect_btn);

                let existing_draft = self
                    .inner
                    .active_wifi_prompt
                    .borrow()
                    .as_ref()
                    .filter(|d| d.key == key)
                    .cloned();

                if let Some(draft) = &existing_draft {
                    entry.set_text(&draft.password);
                    prompt_row.set_visible(true);
                    if draft.focused {
                        focus_target = Some(entry.clone());
                    }
                } else {
                    prompt_row.set_visible(false);
                }

                {
                    let draft_ref = self.inner.active_wifi_prompt.clone();
                    let k = key.clone();
                    let ssid_name = net.ssid.clone();
                    entry.connect_changed(move |e| {
                        let mut slot = draft_ref.borrow_mut();
                        if let Some(d) = slot.as_mut()
                            && d.key == k
                        {
                            d.password = e.text().to_string();
                        } else if !e.text().is_empty() {
                            *slot = Some(WifiPromptDraft {
                                key: k.clone(),
                                ssid: ssid_name.clone(),
                                password: e.text().to_string(),
                                focused: e.has_focus(),
                            });
                        }
                    });
                }

                {
                    let draft_ref = self.inner.active_wifi_prompt.clone();
                    let k = key.clone();
                    entry.connect_has_focus_notify(move |e| {
                        if let Some(d) = draft_ref.borrow_mut().as_mut()
                            && d.key == k
                        {
                            d.focused = e.has_focus();
                        }
                    });
                }

                {
                    let p = self.clone();
                    let k = key.clone();
                    let ssid_name = net.ssid.clone();
                    let dev_name = net.device.clone();
                    let target_id = target.clone();
                    let row_ref = prompt_row.clone();
                    let entry_ref = entry.clone();
                    ssid_btn.connect_clicked(move |_| {
                        if open_network {
                            let t = target_id.clone();
                            let d = dev_name.clone();
                            p.run_mutation(
                                move || wifi_connect(&t, &d, "", false),
                                |panel, ()| {
                                    *panel.inner.active_wifi_prompt.borrow_mut() = None;
                                    panel.refresh_network();
                                    panel.notify_status_refresh();
                                },
                            );
                            return;
                        }

                        let currently_open = p
                            .inner
                            .active_wifi_prompt
                            .borrow()
                            .as_ref()
                            .is_some_and(|d| d.key == k);
                        if currently_open {
                            *p.inner.active_wifi_prompt.borrow_mut() = None;
                            row_ref.set_visible(false);
                        } else {
                            *p.inner.active_wifi_prompt.borrow_mut() = Some(WifiPromptDraft {
                                key: k.clone(),
                                ssid: ssid_name.clone(),
                                password: entry_ref.text().to_string(),
                                focused: true,
                            });
                            row_ref.set_visible(true);
                            entry_ref.grab_focus();
                        }
                    });
                }

                {
                    let p = self.clone();
                    let t = target.clone();
                    let d = net.device.clone();
                    let entry_ref = entry.clone();
                    let submit = move || {
                        let pw = entry_ref.text().to_string();
                        let t_clone = t.clone();
                        let d_clone = d.clone();
                        p.run_mutation(
                            move || wifi_connect(&t_clone, &d_clone, &pw, false),
                            |panel, ()| {
                                *panel.inner.active_wifi_prompt.borrow_mut() = None;
                                panel.refresh_network();
                                panel.notify_status_refresh();
                            },
                        );
                    };
                    let submit_click = submit.clone();
                    connect_btn.connect_clicked(move |_| submit_click());
                    entry.connect_activate(move |_| submit());
                }

                net_box.append(&prompt_row);
                body.append(&net_box);
            }

            if let Some(entry) = focus_target {
                let len = entry.text().chars().count() as i32;
                entry.grab_focus();
                entry.set_position(len);
            }
        }

        let disconnected_profiles: Vec<_> = state
            .profiles
            .iter()
            .filter(|prof| {
                prof.device == "--"
                    && (matches!(prof.kind.as_str(), "802-3-ethernet" | "vpn" | "wireguard")
                        || (prof.kind == "802-11-wireless" && !state.airplane.enabled))
            })
            .collect();
        if !disconnected_profiles.is_empty() {
            body.append(&gtk4::Separator::new(gtk4::Orientation::Horizontal));
            for prof in disconnected_profiles {
                let btn = left_aligned_button(&format!("Connect {}", prof.name));
                let p = self.clone();
                let uuid = prof.uuid.clone();
                btn.connect_clicked(move |_| {
                    let target = uuid.clone();
                    p.run_mutation(
                        move || connection_activate(&target),
                        |panel, ()| {
                            panel.refresh_network();
                            panel.notify_status_refresh();
                        },
                    );
                });
                body.append(&btn);
            }
        }

        self.notify_panel_changed();
    }

    fn start_bluetooth_agent(&self) {
        let panel = self.clone();
        glib::MainContext::default().spawn_local(async move {
            let p_events = panel.clone();
            let result = BluetoothAgent::register(move |event| {
                p_events.handle_pairing_event(event);
            })
            .await;

            match result {
                Ok(mut agent) => {
                    if panel.inner.closed.get() {
                        agent.close();
                    } else {
                        *panel.inner.bt_agent.borrow_mut() = Some(agent);
                    }
                }
                Err(err) => {
                    // A missing BlueZ owner is the no-adapter empty state,
                    // not a panel error worth surfacing as raw D-Bus text.
                    if !panel.inner.closed.get() && !bluetooth_service_absent(&err.message) {
                        panel.set_notice(Some(&err.message), true);
                    }
                }
            }
        });
    }

    fn handle_pairing_event(&self, event: PairingEvent) {
        if self.inner.closed.get() {
            if let PairingEvent::Prompt { responder, .. } = event {
                responder.cancel();
            }
            return;
        }
        match event {
            PairingEvent::DisplayCode { code, .. } => {
                self.set_notice(Some(&format!("Enter pairing code {code} on device")), true);
            }
            PairingEvent::Cancelled => {
                if let Some(win) = self.inner.pairing_dialog.borrow_mut().take() {
                    win.close();
                }
                self.set_notice(None, false);
            }
            PairingEvent::Prompt {
                kind,
                device_path,
                code,
                responder,
            } => {
                self.show_pairing_dialog(kind, &device_path, code.as_deref(), responder);
            }
        }
    }

    fn show_pairing_dialog(
        &self,
        kind: PairingPromptKind,
        device_path: &str,
        code: Option<&str>,
        responder: PairingResponder,
    ) {
        if let Some(existing) = self.inner.pairing_dialog.borrow_mut().take() {
            existing.close();
        }

        let dev_name = self.bluetooth_device_label(device_path);
        let prompt_text = pairing_prompt_message(kind.clone(), &dev_name, code);

        let win = gtk4::Window::builder()
            .title("Bluetooth pairing")
            .default_width(PAIRING_DIALOG_WIDTH)
            .resizable(false)
            .build();
        win.add_css_class("glass-shell");
        let style_cls = shell_style_class(&self.inner.style);
        win.add_css_class(&style_cls);

        init_layer_window(
            &win,
            self.inner.monitor.as_ref(),
            &LayerConfig::pairing_dialog(),
        );

        let container = gtk4::Box::new(gtk4::Orientation::Vertical, 12);
        container.set_margin_top(16);
        container.set_margin_bottom(16);
        container.set_margin_start(16);
        container.set_margin_end(16);

        let heading = gtk4::Label::new(Some("Bluetooth pairing"));
        heading.add_css_class("notification-title");
        heading.set_xalign(0.0);
        container.append(&heading);

        let msg = gtk4::Label::new(Some(&prompt_text));
        msg.set_xalign(0.0);
        msg.set_wrap(true);
        container.append(&msg);

        let entry = if matches!(kind, PairingPromptKind::PinCode | PairingPromptKind::Passkey) {
            let e = gtk4::Entry::builder()
                .placeholder_text("PIN or passkey")
                .activates_default(true)
                .build();
            container.append(&e);
            Some(e)
        } else {
            None
        };

        let error_label = gtk4::Label::new(None);
        error_label.add_css_class("panel-feedback");
        error_label.set_xalign(0.0);
        error_label.set_wrap(true);
        error_label.set_visible(false);
        container.append(&error_label);

        let actions = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
        actions.set_halign(gtk4::Align::End);

        let cancel_btn = gtk4::Button::with_label("Cancel");
        let confirm_btn = gtk4::Button::with_label("Confirm");
        confirm_btn.add_css_class("suggested-action");
        actions.append(&cancel_btn);
        actions.append(&confirm_btn);
        container.append(&actions);

        win.set_child(Some(&container));
        win.set_default_widget(Some(&confirm_btn));

        let responder_slot = Rc::new(RefCell::new(Some(responder)));

        {
            let slot = responder_slot.clone();
            let win_ref = win.clone();
            cancel_btn.connect_clicked(move |_| {
                if let Some(resp) = slot.borrow_mut().take() {
                    resp.cancel();
                }
                win_ref.close();
            });
        }

        {
            let slot = responder_slot.clone();
            let win_ref = win.clone();
            let entry_ref = entry.clone();
            let err_ref = error_label.clone();
            let kind_clone = kind.clone();
            confirm_btn.connect_clicked(move |_| {
                let reply = match &kind_clone {
                    PairingPromptKind::PinCode => {
                        let text = entry_ref
                            .as_ref()
                            .map(|e| e.text().trim().to_string())
                            .unwrap_or_default();
                        if text.is_empty() {
                            err_ref.set_text("Enter a PIN code.");
                            err_ref.set_visible(true);
                            return;
                        }
                        PairingReply::Pin(text)
                    }
                    PairingPromptKind::Passkey => {
                        let raw = entry_ref
                            .as_ref()
                            .map(|e| e.text().to_string())
                            .unwrap_or_default();
                        match validate_passkey(&raw) {
                            Ok(key) => PairingReply::Passkey(key),
                            Err(e) => {
                                err_ref.set_text(&e.message);
                                err_ref.set_visible(true);
                                return;
                            }
                        }
                    }
                    PairingPromptKind::ConfirmPasskey | PairingPromptKind::Authorize => {
                        PairingReply::Confirmed
                    }
                };

                if let Some(resp) = slot.borrow_mut().take() {
                    let _ = resp.respond(Ok(reply));
                }
                win_ref.close();
            });
        }

        {
            let slot = responder_slot;
            let dialog_holder = self.inner.pairing_dialog.clone();
            win.connect_close_request(move |closed_win| {
                if let Some(resp) = slot.borrow_mut().take() {
                    resp.cancel();
                }
                let mut holder = dialog_holder.borrow_mut();
                if holder.as_ref() == Some(closed_win) {
                    holder.take();
                }
                glib::Propagation::Proceed
            });
        }

        *self.inner.pairing_dialog.borrow_mut() = Some(win.clone());
        win.present();
        if let Some(e) = entry {
            e.grab_focus();
        }
    }

    fn bluetooth_device_label(&self, device_path: &str) -> String {
        if let Some((_, alias)) = self
            .inner
            .last_bt_devices
            .borrow()
            .iter()
            .find(|(path, _)| path == device_path)
            && !alias.is_empty()
        {
            return alias.clone();
        }
        format_bluez_device_path(device_path)
    }

    fn refresh_bluetooth(&self) {
        let generation = self.next_generation();
        let panel = self.clone();
        spawn_control(read_bluetooth, move |result| {
            if panel.is_stale(generation) {
                return;
            }
            match result {
                Ok(state) => {
                    panel.set_notice(None, false);
                    panel.render_bluetooth(&state);
                }
                Err(err) => {
                    if bluetooth_service_absent(&err.message) {
                        // No BlueZ owner on the bus (VM without an adapter
                        // service): show the calm empty state instead of
                        // surfacing raw D-Bus error text in the panel.
                        clear_source(&panel.inner.refresh_timer);
                        *panel.inner.discovering_adapter.borrow_mut() = None;
                        panel.set_notice(None, false);
                        panel.render_bluetooth(&BluetoothState::default());
                        return;
                    }
                    clear_source(&panel.inner.refresh_timer);
                    *panel.inner.discovering_adapter.borrow_mut() = None;
                    panel.inner.last_bluetooth.borrow_mut().take();
                    panel.set_notice(Some(&err.message), true);
                }
            }
        });
    }

    fn render_bluetooth(&self, state: &BluetoothState) {
        let changed = self.inner.last_bluetooth.borrow().as_ref() != Some(state);
        *self.inner.last_bluetooth.borrow_mut() = Some(state.clone());
        if !changed {
            if self.inner.discovering_adapter.borrow().is_some() {
                self.schedule_bluetooth_refresh();
            }
            return;
        }
        self.clear_body();
        let body = &self.inner.body;

        *self.inner.last_bt_devices.borrow_mut() = state
            .devices
            .iter()
            .map(|d| (d.path.clone(), d.alias.clone()))
            .collect();

        if state.adapters.is_empty() {
            clear_source(&self.inner.refresh_timer);
            *self.inner.discovering_adapter.borrow_mut() = None;
            body.append(&dim_or_body_label("No Bluetooth adapter is available.", false));
            self.notify_panel_changed();
            return;
        }

        let single_adapter = state.adapters.len() == 1;
        let mut active_discovering: Option<String> = None;

        for adapter in &state.adapters {
            let row = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
            let title = if single_adapter {
                "Bluetooth"
            } else {
                &adapter.alias
            };
            let label = gtk4::Label::new(Some(title));
            label.set_xalign(0.0);
            label.set_hexpand(true);
            row.append(&label);

            let sw = gtk4::Switch::new();
            let guard = Rc::new(Cell::new(true));
            sw.set_active(adapter.powered);
            guard.set(false);
            {
                let p = self.clone();
                let path = adapter.path.clone();
                let init_guard = guard;
                sw.connect_state_set(move |_sw, enabled| {
                    if init_guard.get() {
                        return glib::Propagation::Proceed;
                    }
                    if !enabled {
                        clear_source(&p.inner.refresh_timer);
                        *p.inner.discovering_adapter.borrow_mut() = None;
                    }
                    let target = path.clone();
                    p.run_mutation(
                        move || bluetooth_power(&target, enabled),
                        |panel, ()| {
                            panel.refresh_bluetooth();
                            panel.notify_status_refresh();
                        },
                    );
                    glib::Propagation::Proceed
                });
            }
            row.append(&sw);
            body.append(&row);

            if adapter.powered {
                if adapter.discovering && active_discovering.is_none() {
                    active_discovering = Some(adapter.path.clone());
                }
                let scan_btn = gtk4::Button::with_label(if adapter.discovering {
                    "Stop searching"
                } else {
                    "Find devices"
                });
                {
                    let p = self.clone();
                    let path = adapter.path.clone();
                    let is_discovering = adapter.discovering;
                    scan_btn.connect_clicked(move |_| {
                        let target = path.clone();
                        p.run_mutation(
                            move || {
                                if is_discovering {
                                    bluetooth_stop_discovery(&target)
                                } else {
                                    bluetooth_start_discovery(&target)
                                }
                            },
                            |panel, ()| panel.refresh_bluetooth(),
                        );
                    });
                }
                body.append(&scan_btn);
            }
        }

        *self.inner.discovering_adapter.borrow_mut() = active_discovering.clone();
        if active_discovering.is_some() {
            self.schedule_bluetooth_refresh();
        } else {
            clear_source(&self.inner.refresh_timer);
        }

        if state.devices.is_empty() {
            body.append(&dim_or_body_label(
                "Make your device discoverable, then choose Find devices.",
                false,
            ));
        } else {
            body.append(&gtk4::Separator::new(gtk4::Orientation::Horizontal));
            for dev in &state.devices {
                let (row, action_btn, op) = if dev.connected {
                    let (row, action) = connected_device_row(&dev.alias);
                    (row, action, BluetoothOp::Disconnect)
                } else {
                    let (action, op) = if dev.paired {
                        ("Connect", BluetoothOp::Connect)
                    } else {
                        ("Pair", BluetoothOp::Pair)
                    };
                    let row = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
                    let button = left_aligned_button(&format!("{} · {action}", dev.alias));
                    button.set_hexpand(true);
                    row.append(&button);
                    (row, button, op)
                };
                {
                    let p = self.clone();
                    let path = dev.path.clone();
                    action_btn.connect_clicked(move |_| {
                        let target = path.clone();
                        p.run_mutation(
                            move || bluetooth_device(&target, op),
                            |panel, ()| {
                                panel.refresh_bluetooth();
                                panel.notify_status_refresh();
                            },
                        );
                    });
                }

                if dev.paired {
                    let remove_btn = gtk4::Button::with_label("Remove");
                    let p = self.clone();
                    let path = dev.path.clone();
                    remove_btn.connect_clicked(move |_| {
                        let target = path.clone();
                        p.run_mutation(
                            move || bluetooth_device(&target, BluetoothOp::Remove),
                            |panel, ()| {
                                panel.refresh_bluetooth();
                                panel.notify_status_refresh();
                            },
                        );
                    });
                    row.append(&remove_btn);
                }

                body.append(&row);
            }
        }

        self.notify_panel_changed();
    }

    fn schedule_bluetooth_refresh(&self) {
        if self.inner.refresh_timer.borrow().is_none() {
            let p = self.clone();
            let id = glib::timeout_add_seconds_local(BT_SCAN_REFRESH_SECS, move || {
                if p.inner.closed.get() || p.inner.discovering_adapter.borrow().is_none() {
                    p.inner.refresh_timer.borrow_mut().take();
                    return glib::ControlFlow::Break;
                }
                p.refresh_bluetooth();
                glib::ControlFlow::Continue
            });
            *self.inner.refresh_timer.borrow_mut() = Some(id);
        }
    }

    fn refresh_battery(&self) {
        let generation = self.next_generation();
        let panel = self.clone();
        spawn_control(read_power, move |state| {
            if !panel.is_stale(generation) {
                panel.render_battery(&state);
            }
        });
    }

    fn render_battery(&self, state: &PowerState) {
        if self.inner.last_power.borrow().as_ref() == Some(state) {
            return;
        }
        *self.inner.last_power.borrow_mut() = Some(state.clone());
        self.render_battery_view(state);
    }

    fn render_battery_view(&self, state: &PowerState) {
        self.inner.charge_range_motion.borrow_mut().take();
        self.clear_body();
        let body = &self.inner.body;

        for bat in &state.batteries {
            let status = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
            status.add_css_class("power-summary");
            let icon = gtk4::Image::from_icon_name("battery-symbolic");
            status.append(&icon);
            let charge = dim_or_body_label(&format!("{}%", bat.capacity), false);
            charge.add_css_class("power-percent");
            charge.set_wrap(false);
            status.append(&charge);
            let detail = state.charging.as_ref()
                .filter(|charge| charge.battery.as_deref() == Some(&bat.name))
                .map_or(bat.status.as_str(), |charge| charge.compact_detail.as_str());
            let name = if state.batteries.len() == 1 {
                detail.to_owned()
            } else {
                format!("{detail} ({})", bat.name)
            };
            let status_label = dim_or_body_label(&name, true);
            status_label.set_wrap(false);
            status_label.set_ellipsize(gtk4::pango::EllipsizeMode::End);
            status_label.set_halign(gtk4::Align::End);
            status_label.set_hexpand(true);
            status.append(&status_label);
            body.append(&status);
        }

        let profiles = gtk4::Box::new(gtk4::Orientation::Vertical, 4);
        let profile_header = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
        let title = dim_or_body_label("Power profile", false);
        title.add_css_class("panel-section-title");
        title.set_wrap(false);
        title.set_valign(gtk4::Align::Center);
        profile_header.append(&title);
        if !state.batteries.is_empty()
            && let Some(estimate) = format_battery_estimate(&state.batteries)
        {
            let est_label = dim_or_body_label(&estimate, true);
            est_label.add_css_class("power-estimate");
            est_label.set_wrap(false);
            est_label.set_ellipsize(gtk4::pango::EllipsizeMode::End);
            est_label.set_valign(gtk4::Align::Center);
            est_label.set_halign(gtk4::Align::End);
            est_label.set_hexpand(true);
            profile_header.append(&est_label);
        }
        profiles.append(&profile_header);
        let visible_profiles = visible_power_profiles(state);
        for profile in &visible_profiles {
            let active = *profile == state.current;
            let line = gtk4::Box::new(gtk4::Orientation::Horizontal, 9);
            let marker = gtk4::DrawingArea::builder()
                .content_width(14)
                .content_height(14)
                .valign(gtk4::Align::Center)
                .build();
            let color = power_profile_color(*profile);
            marker.set_draw_func(move |widget, cr, width, height| {
                draw_power_profile_dot(widget, cr, width, height, color);
            });
            line.append(&marker);
            let text = power_profile_label(*profile);
            let label = dim_or_body_label(text, false);
            label.set_hexpand(true);
            line.append(&label);
            if active {
                let check = gtk4::DrawingArea::builder()
                    .content_width(16)
                    .content_height(16)
                    .valign(gtk4::Align::Center)
                    .build();
                check.set_draw_func(draw_bold_check);
                line.append(&check);
            }
            let button = gtk4::Button::builder().child(&line).build();
            button.add_css_class("power-profile");
            if active {
                button.add_css_class("selected");
            }
            let accessible_name = if active { format!("{text}, active") } else { text.to_owned() };
            button.update_property(&[gtk4::accessible::Property::Label(&accessible_name)]);
            let panel = self.clone();
            let target = (*profile).to_owned();
            button.connect_clicked(move |_| {
                let target = target.clone();
                panel.run_mutation(move || set_power_profile(&target), |panel, ()| {
                    panel.refresh_battery();
                });
            });
            profiles.append(&button);
        }
        if visible_profiles.is_empty() {
            profiles.append(&dim_or_body_label("Power profiles are unavailable on this system.", true));
        }
        body.append(&profiles);

        if !state.batteries.is_empty() && let Some(charging) = &state.charging && charging.supported {
            let divider = gtk4::Separator::new(gtk4::Orientation::Horizontal);
            divider.add_css_class("charging-divider");
            body.append(&divider);

            let group = gtk4::Box::new(gtk4::Orientation::Vertical, 5);
            group.add_css_class("charging-panel");
            let row = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
            let mode = dim_or_body_label("Charging mode", false);
            mode.add_css_class("panel-section-title");
            mode.set_wrap(false);
            mode.set_hexpand(true);
            row.append(&mode);
            let choices: Vec<_> = charging.options.iter().map(|(_, label)| label.as_str()).collect();
            let selected = charging.options.iter().position(|(key, _)| *key == charging.policy)
                .unwrap_or(0) as u32;
            let choice = gtk4::DropDown::from_strings(&choices);
            choice.add_css_class("charging-mode-choice");
            choice.set_selected(selected);
            choice.set_sensitive(charging.ready);
            if !charging.ready {
                choice.set_tooltip_text(Some("Enable charge controls in Settings → Power"));
            }
            choice.update_property(&[gtk4::accessible::Property::Label("Charging mode")]);
            let panel = self.clone();
            let modes = charging.options.clone();
            choice.connect_selected_notify(move |menu| {
                if menu.selected() != selected && let Some((key, _)) = modes.get(menu.selected() as usize) {
                    let key = key.clone();
                    menu.set_selected(selected);
                    panel.run_mutation(move || set_charging_mode(&key), |panel, ()| {
                        panel.refresh_battery();
                    });
                }
            });
            row.append(&choice);
            group.append(&row);

            if charging.supported && let (Some(start), Some(end)) = (charging.start, charging.end) {
                let labels = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
                let start_label = dim_or_body_label(&format!("Start below {start}%"), true);
                start_label.set_wrap(false);
                start_label.set_hexpand(true);
                labels.append(&start_label);
                let stop_label = dim_or_body_label(&format!("Stop at {end}%"), true);
                stop_label.set_wrap(false);
                labels.append(&stop_label);

                let (rail, motion) = charge_range(start, end, charging.charging);
                *self.inner.charge_range_motion.borrow_mut() = motion;
                group.append(&rail);
                group.append(&labels);
            }
            body.append(&group);
        }

        self.notify_panel_changed();
    }

    fn refresh_cpu(&self) {
        let generation = self.next_generation();
        let prev_stat = *self.inner.last_cpu_stat.borrow();
        let prev_pids = self.inner.last_cpu_pids.borrow().clone();
        let panel = self.clone();
        spawn_control(
            move || read_cpu_activity_with_pids(prev_stat, &prev_pids),
            move |result| {
                if panel.is_stale(generation) {
                    return;
                }
                match result {
                    Ok(activity) => {
                        *panel.inner.last_cpu_stat.borrow_mut() = activity.proc_stat;
                        *panel.inner.last_cpu_pids.borrow_mut() = activity.proc_pid_ticks.clone();
                        push_memory_history(&mut panel.inner.memory_history.borrow_mut(),
                                            (activity.memory_percent, activity.swap_percent));
                        panel.set_notice(None, false);
                        panel.render_cpu(&activity);
                        let delay = if activity.cpu_percent.is_none() {
                            CPU_FOLLOWUP_DELAY
                        } else {
                            CPU_LIVE_REFRESH_DELAY
                        };
                        panel.schedule_cpu_refresh(delay);
                    }
                    Err(err) => {
                        panel.set_notice(Some(&err.message), true);
                    }
                }
            },
        );
    }

    fn schedule_cpu_refresh(&self, delay: Duration) {
        if self.inner.closed.get() {
            return;
        }
        clear_source(&self.inner.cpu_followup_timer);
        let p_follow = self.clone();
        let id = glib::timeout_add_local_once(delay, move || {
            p_follow.inner.cpu_followup_timer.borrow_mut().take();
            if !p_follow.inner.closed.get() {
                p_follow.refresh_cpu();
            }
        });
        *self.inner.cpu_followup_timer.borrow_mut() = Some(id);
    }

    fn render_cpu(&self, activity: &CpuActivity) {
        self.clear_body();
        let body = &self.inner.body;
        let palette = self.inner.palette.borrow().clone();

        let dashboard = gtk4::Box::new(gtk4::Orientation::Vertical, 10);
        dashboard.add_css_class("cpu-dashboard");

        // Row 1: Three circular arc gauge pods (CPU %, CPU Temp, Memory).
        let gauges_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
        gauges_row.set_homogeneous(true);
        gauges_row.add_css_class("cpu-gauges-row");

        let cpu_val = activity
            .cpu_percent
            .map(|pct| format!("{pct}%"))
            .unwrap_or_else(|| "…".to_string());
        let cpu_frac = activity
            .cpu_percent
            .map(|pct| f64::from(pct) / 100.0)
            .unwrap_or(0.0);
        let core_word = if activity.core_count == 1 { "core" } else { "cores" };
        let cpu_sub = format!("{} {core_word}", activity.core_count.max(1));
        gauges_row.append(&build_gauge_pod(
            "CPU",
            &cpu_val,
            &cpu_sub,
            cpu_frac,
            &palette,
        ));

        let temp_val = activity
            .temperature_c
            .map(|t| format!("{t:.0}°"))
            .unwrap_or_else(|| "—".to_string());
        let temp_frac = activity
            .temperature_c
            .map(|t| ((t - 20.0) / 75.0).clamp(0.0, 1.0))
            .unwrap_or(0.0);
        gauges_row.append(&build_gauge_pod(
            "TEMP",
            &temp_val,
            thermal_state_label(activity.temperature_c),
            temp_frac,
            &palette,
        ));

        let ram_val = format!("{}%", activity.memory_percent);
        let ram_frac = f64::from(activity.memory_percent) / 100.0;
        let ram_sub = format_memory_capacity(activity.memory_used_gib, activity.memory_total_gib);
        gauges_row.append(&build_gauge_pod(
            "RAM",
            &ram_val,
            &ram_sub,
            ram_frac,
            &palette,
        ));
        dashboard.append(&gauges_row);

        let history_card = gtk4::Box::new(gtk4::Orientation::Vertical, 6);
        history_card.add_css_class("cpu-section-card");
        let history_hdr = gtk4::Box::new(gtk4::Orientation::Horizontal, 10);
        let history_title = gtk4::Label::new(Some("RAM usage"));
        history_title.add_css_class("cpu-section-title");
        history_title.set_xalign(0.0);
        history_title.set_hexpand(true);
        history_hdr.append(&history_title);
        let ram_color = parse_hex_rgb_f64(&palette.primary).unwrap_or((0.45, 0.78, 0.96));
        let swap_color = parse_hex_rgb_f64(&palette.yellow).unwrap_or((0.93, 0.69, 0.35));
        history_hdr.append(&memory_legend(&format!("RAM {}%", activity.memory_percent), ram_color));
        if let Some(swap) = activity.swap_percent {
            history_hdr.append(&memory_legend(&format!("Swap {swap}%"), swap_color));
        }
        history_card.append(&history_hdr);
        history_card.append(&memory_graph(&self.inner.memory_history.borrow(), ram_color,
                                          activity.swap_percent.map(|_| swap_color)));
        dashboard.append(&history_card);

        let proc_card = gtk4::Box::new(gtk4::Orientation::Vertical, 6);
        proc_card.add_css_class("cpu-section-card");
        let grid = gtk4::Grid::builder().column_spacing(10).row_spacing(5).build();
        let proc_title = gtk4::Label::new(Some("Top CPU usage"));
        proc_title.add_css_class("cpu-section-title");
        proc_title.set_xalign(0.0);
        proc_title.set_hexpand(true);
        grid.attach(&proc_title, 0, 0, 1, 1);
        for (column, text) in [(1, "CPU"), (2, "RAM")] {
            let label = gtk4::Label::new(Some(text));
            label.add_css_class("cpu-process-meta");
            label.set_xalign(1.0);
            grid.attach(&label, column, 0, 1, 1);
        }
        if activity.top_processes.is_empty() {
            let empty = gtk4::Label::new(Some("Sampling process activity…"));
            empty.set_xalign(0.0);
            empty.add_css_class("cpu-process-meta");
            grid.attach(&empty, 0, 1, 3, 1);
        }
        for (index, process) in activity.top_processes.iter().enumerate() {
            let row = index as i32 + 1;
            let name = gtk4::Label::new(Some(&process.name));
            name.add_css_class("cpu-process-name");
            name.set_xalign(0.0);
            name.set_ellipsize(gtk4::pango::EllipsizeMode::End);
            grid.attach(&name, 0, row, 1, 1);
            for (column, text) in [
                (1, format!("{:.1}%", process.cpu_percent)),
                (2, format_mem_size(process.memory_mib)),
            ] {
                let value = gtk4::Label::new(Some(&text));
                value.add_css_class("cpu-process-meta");
                value.set_xalign(1.0);
                grid.attach(&value, column, row, 1, 1);
            }
        }
        proc_card.append(&grid);
        dashboard.append(&proc_card);

        let tm_btn = gtk4::Button::with_label("Open Task Manager");
        tm_btn.add_css_class("cpu-task-manager-btn");
        tm_btn.set_hexpand(true);
        {
            let p = self.clone();
            tm_btn.connect_clicked(move |_| {
                if let Some(cb) = &p.inner.callbacks.on_open_task_manager {
                    cb();
                }
            });
        }
        dashboard.append(&tm_btn);

        body.append(&dashboard);
        self.notify_panel_changed();
    }

    fn render_media(&self, payload: &MediaPayload) {
        self.clear_body();
        let body = &self.inner.body;

        let Some(snap) = &payload.snapshot else {
            body.append(&dim_or_body_label("Playback ended", true));
            self.notify_panel_changed();
            return;
        };

        let row = gtk4::Box::new(gtk4::Orientation::Horizontal, 11);
        row.set_valign(gtk4::Align::Center);
        if let Some(art_path) = &payload.art_path
            && let Ok(pixbuf) = gtk4::gdk_pixbuf::Pixbuf::from_file_at_scale(art_path, 72, 72, true)
        {
            #[allow(deprecated)] // Keep support for GTK releases before TextureDownloader.
            let texture = gdk4::Texture::for_pixbuf(&pixbuf);
            let picture = gtk4::Picture::for_paintable(&texture);
            picture.set_size_request(72, 72);
            picture.set_can_shrink(true);
            picture.set_content_fit(gtk4::ContentFit::Cover);
            picture.set_valign(gtk4::Align::Center);
            row.append(&picture);
        }

        let details = gtk4::Box::new(gtk4::Orientation::Vertical, 3);
        details.set_hexpand(true);
        details.set_valign(gtk4::Align::Center);
        let source = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
        let installed = if payload.desktop_ids.is_empty() { Vec::new() } else { gio::AppInfo::all() };
        let app = payload.desktop_ids.iter().find_map(|id| {
            let id = id.strip_suffix(".desktop").unwrap_or(id);
            installed.iter().find(|app| {
                app.id().as_deref().and_then(|value| value.strip_suffix(".desktop")) == Some(id)
            })
        });
        let app_icon = if let Some(app) = app
            && let Some(icon) = app.icon() {
            let image = gtk4::Image::from_gicon(&icon);
            image.set_tooltip_text(Some(app.display_name().as_str()));
            image
        } else {
            let icons = gtk4::IconTheme::for_display(&body.display());
            let name = payload.desktop_ids.iter().find(|name| icons.has_icon(name))
                .map_or("kanso-media-symbolic", String::as_str);
            gtk4::Image::from_icon_name(name)
        };
        app_icon.set_pixel_size(18);
        source.append(&app_icon);
        let title = gtk4::Label::new(Some(if snap.title.is_empty() { "Now playing" } else { &snap.title }));
        title.set_xalign(0.0);
        title.set_ellipsize(gtk4::pango::EllipsizeMode::End);
        title.add_css_class("media-title");
        source.append(&title);
        details.append(&source);

        if !snap.artist.is_empty() {
            let artist = gtk4::Label::new(Some(&snap.artist));
            artist.set_xalign(0.0);
            artist.set_ellipsize(gtk4::pango::EllipsizeMode::End);
            artist.add_css_class("dim-label");
            details.append(&artist);
        }
        row.append(&details);
        body.append(&row);

        let controls = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
        controls.set_halign(gtk4::Align::Center);

        let is_playing = snap.status == "Playing";
        let buttons = [
            ("media-skip-backward-symbolic", "Previous", MediaAction::Previous),
            (
                if is_playing {
                    "media-playback-pause-symbolic"
                } else {
                    "media-playback-start-symbolic"
                },
                if is_playing { "Pause" } else { "Play" },
                MediaAction::PlayPause,
            ),
            ("media-skip-forward-symbolic", "Next", MediaAction::Next),
        ];

        for (icon, tooltip, action) in buttons {
            let btn = gtk4::Button::from_icon_name(icon);
            btn.set_tooltip_text(Some(tooltip));
            let p = self.clone();
            let player_name = (!snap.player.is_empty()).then(|| snap.player.clone());
            btn.connect_clicked(move |_| {
                let target_player = player_name.clone();
                p.run_mutation(
                    move || media_control(target_player.as_deref(), action),
                    |panel, ()| panel.schedule_media_reload(),
                );
            });
            controls.append(&btn);
        }
        body.append(&controls);

        self.notify_panel_changed();
    }

    fn schedule_media_reload(&self) {
        if self.inner.closed.get() {
            return;
        }
        clear_source(&self.inner.media_reload_timer);
        let panel = self.clone();
        let id = glib::timeout_add_local_once(MEDIA_RELOAD_DEBOUNCE, move || {
            panel.inner.media_reload_timer.borrow_mut().take();
            if !panel.inner.closed.get() {
                panel.reload_media();
                panel.notify_status_refresh();
            }
        });
        *self.inner.media_reload_timer.borrow_mut() = Some(id);
    }
}

fn clear_source(slot: &RefCell<Option<glib::SourceId>>) {
    if let Some(id) = slot.borrow_mut().take() {
        id.remove();
    }
}

fn clear_volume_timers(map: &RefCell<HashMap<String, glib::SourceId>>) {
    let drained: Vec<_> = map.borrow_mut().drain().map(|(_, id)| id).collect();
    for id in drained {
        id.remove();
    }
}

fn clear_box(bx: &gtk4::Box) {
    while let Some(child) = bx.first_child() {
        bx.remove(&child);
    }
}

fn connected_device_row(name: &str) -> (gtk4::Box, gtk4::Button) {
    let row = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
    row.add_css_class("connected-device");
    let label = gtk4::Label::new(Some(name));
    label.set_xalign(0.0);
    label.set_hexpand(true);
    label.set_ellipsize(gtk4::pango::EllipsizeMode::End);
    row.append(&label);

    let disconnect = gtk4::Button::with_label("Disconnect");
    row.append(&disconnect);
    (row, disconnect)
}

fn dim_or_body_label(text: &str, dim: bool) -> gtk4::Label {
    let label = gtk4::Label::new(Some(text));
    label.set_xalign(0.0);
    label.set_wrap(true);
    if dim {
        label.add_css_class("dim-label");
    }
    label
}

fn left_aligned_button(text: &str) -> gtk4::Button {
    let label = gtk4::Label::new(Some(text));
    label.set_xalign(0.0);
    label.set_ellipsize(gtk4::pango::EllipsizeMode::End);
    let btn = gtk4::Button::new();
    btn.set_child(Some(&label));
    btn
}

fn bluetooth_service_absent(message: &str) -> bool {
    message.contains("NameHasNoOwner")
}

fn check_prefix(active: bool, text: &str) -> String {
    if active {
        format!("✓ {text}")
    } else {
        text.to_string()
    }
}

fn mute_icon_name(kind: AudioKind, muted: bool) -> &'static str {
    match (kind, muted) {
        (AudioKind::Source, true) => "microphone-sensitivity-muted-symbolic",
        (AudioKind::Source, false) => "microphone-sensitivity-high-symbolic",
        (_, true) => "audio-volume-muted-symbolic",
        (_, false) => "audio-volume-high-symbolic",
    }
}

fn mute_tooltip(kind: AudioKind, muted: bool) -> &'static str {
    match (kind, muted) {
        (AudioKind::Source, true) => "Unmute microphone",
        (AudioKind::Source, false) => "Mute microphone",
        (_, true) => "Unmute",
        (_, false) => "Mute",
    }
}

fn shell_style_class(style: &str) -> String {
    let normalized = match style.trim() {
        "" => "sea-glass",
        "sea_glass" => "sea-glass",
        other => other,
    };
    format!("shell-{}", normalized.replace('_', "-"))
}

fn format_bluez_device_path(device_path: &str) -> String {
    let segment = device_path.rsplit('/').next().unwrap_or(device_path);
    if let Some(addr) = segment.strip_prefix("dev_") {
        addr.replace('_', ":")
    } else if segment.is_empty() {
        "Bluetooth device".to_string()
    } else {
        segment.to_string()
    }
}

fn pairing_prompt_message(
    kind: PairingPromptKind,
    device_label: &str,
    code: Option<&str>,
) -> String {
    match kind {
        PairingPromptKind::PinCode => format!("Enter the PIN code to pair with {device_label}."),
        PairingPromptKind::Passkey => {
            format!("Enter the 6-digit passkey shown on {device_label}.")
        }
        PairingPromptKind::ConfirmPasskey => {
            let shown = code.unwrap_or("000000");
            format!("Confirm that {device_label} shows passkey {shown}.")
        }
        PairingPromptKind::Authorize => format!("Allow pairing with {device_label}?"),
    }
}

#[allow(dead_code)]
fn format_cpu_lines(activity: &CpuActivity) -> Vec<String> {
    let mut lines = Vec::with_capacity(4);
    match activity.cpu_percent {
        Some(pct) => lines.push(format!("CPU usage · {pct}%")),
        None => lines.push("CPU usage · Measuring…".to_string()),
    }
    if let Some(temp) = activity.temperature_c {
        lines.push(format!("CPU temperature · {temp:.0}°C"));
    }
    lines.push(format!("Memory used · {}%", activity.memory_percent));
    lines.push(format!(
        "Load · {} / {} / {}",
        activity.load[0], activity.load[1], activity.load[2]
    ));
    lines
}

fn push_memory_history(history: &mut Vec<(u8, Option<u8>)>, sample: (u8, Option<u8>)) {
    if history.len() >= MEMORY_HISTORY_LIMIT {
        let excess = history.len() - MEMORY_HISTORY_LIMIT + 1;
        history.drain(..excess);
    }
    history.push(sample);
}

fn thermal_state_label(temp_c: Option<f64>) -> &'static str {
    match temp_c {
        None => "No sensor",
        Some(t) if t < 48.0 => "Cool",
        Some(t) if t < 68.0 => "Nominal",
        Some(t) if t < 82.0 => "Warm",
        Some(_) => "Hot",
    }
}

fn format_mem_size(mib: u64) -> String {
    if mib >= 1024 {
        format!("{:.1} GB", (mib as f64) / 1024.0)
    } else {
        format!("{mib} MB")
    }
}

fn format_memory_capacity(used_gib: f64, total_gib: f64) -> String {
    if total_gib <= 0.0 {
        "—".to_string()
    } else if total_gib < 10.0 {
        format!("{used_gib:.1}/{total_gib:.1}G")
    } else {
        format!("{used_gib:.1}/{total_gib:.0}G")
    }
}

fn blend_rgb(a: (f64, f64, f64), b: (f64, f64, f64), t: f64) -> (f64, f64, f64) {
    let k = t.clamp(0.0, 1.0);
    (
        a.0 + (b.0 - a.0) * k,
        a.1 + (b.1 - a.1) * k,
        a.2 + (b.2 - a.2) * k,
    )
}

fn gauge_tone_rgb(fraction: f64, palette: &Palette) -> (f64, f64, f64) {
    let primary = parse_hex_rgb_f64(&palette.primary).unwrap_or((0.45, 0.78, 0.96));
    let blue = parse_hex_rgb_f64(&palette.blue).unwrap_or((0.54, 0.71, 0.98));
    let red = parse_hex_rgb_f64(&palette.red).unwrap_or((0.95, 0.55, 0.66));
    let amber = (0.96, 0.70, 0.28);
    let f = fraction.clamp(0.0, 1.0);
    if f < 0.70 {
        blend_rgb(primary, blue, (f / 0.70) * 0.35)
    } else if f < 0.86 {
        blend_rgb(primary, amber, (f - 0.70) / 0.16)
    } else {
        blend_rgb(amber, red, (f - 0.86) / 0.14)
    }
}

fn build_gauge_pod(
    title: &str,
    value: &str,
    subtitle: &str,
    fraction: f64,
    palette: &Palette,
) -> gtk4::Box {
    let pod = gtk4::Box::new(gtk4::Orientation::Vertical, 2);
    pod.add_css_class("cpu-gauge-pod");
    pod.set_hexpand(true);

    let area = gtk4::DrawingArea::new();
    area.set_content_width(88);
    area.set_content_height(74);
    let pal = palette.clone();
    let frac = fraction.clamp(0.0, 1.0);
    area.set_draw_func(move |widget, cr, w, h| {
        let width = f64::from(w);
        let height = f64::from(h);
        if width <= 4.0 || height <= 4.0 {
            return;
        }
        let fg = widget.color();
        let cx = width * 0.5;
        let cy = height * 0.52;
        let radius = (width.min(height) * 0.5 - 6.0).max(14.0);
        let start = 5.0 * PI / 6.0;
        let sweep = 4.0 * PI / 3.0;
        let end = start + sweep;

        cr.set_line_cap(cairo::LineCap::Round);
        cr.set_line_width(5.5);
        cr.set_source_rgba(
            f64::from(fg.red()),
            f64::from(fg.green()),
            f64::from(fg.blue()),
            0.14,
        );
        cr.arc(cx, cy, radius, start, end);
        let _ = cr.stroke();

        if frac > 0.005 {
            let tone = gauge_tone_rgb(frac, &pal);
            let active_end = start + sweep * frac;

            cr.set_line_width(8.5);
            cr.set_source_rgba(tone.0, tone.1, tone.2, 0.18);
            cr.arc(cx, cy, radius, start, active_end);
            let _ = cr.stroke();

            cr.set_line_width(5.5);
            cr.set_source_rgba(tone.0, tone.1, tone.2, 0.96);
            cr.arc(cx, cy, radius, start, active_end);
            let _ = cr.stroke();

            let tip_x = cx + radius * active_end.cos();
            let tip_y = cy + radius * active_end.sin();
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.72);
            cr.arc(tip_x, tip_y, 1.6, 0.0, 2.0 * PI);
            let _ = cr.fill();
        }
    });

    let center_box = gtk4::Box::new(gtk4::Orientation::Vertical, 1);
    center_box.set_valign(gtk4::Align::Center);
    center_box.set_halign(gtk4::Align::Center);
    center_box.set_margin_top(2);

    let val_lbl = gtk4::Label::new(Some(value));
    val_lbl.add_css_class("cpu-gauge-value");
    center_box.append(&val_lbl);

    let title_lbl = gtk4::Label::new(Some(title));
    title_lbl.add_css_class("cpu-gauge-title");
    center_box.append(&title_lbl);

    let overlay = gtk4::Overlay::new();
    overlay.set_child(Some(&area));
    overlay.add_overlay(&center_box);
    pod.append(&overlay);

    let sub_lbl = gtk4::Label::new(Some(subtitle));
    sub_lbl.add_css_class("cpu-gauge-sub");
    sub_lbl.set_ellipsize(gtk4::pango::EllipsizeMode::End);
    pod.append(&sub_lbl);

    pod
}

fn memory_legend(text: &str, color: (f64, f64, f64)) -> gtk4::Box {
    let item = gtk4::Box::new(gtk4::Orientation::Horizontal, 4);
    let dot = gtk4::DrawingArea::new();
    dot.set_content_width(7);
    dot.set_content_height(7);
    dot.set_valign(gtk4::Align::Center);
    dot.set_draw_func(move |_, cr, _, _| {
        cr.set_source_rgb(color.0, color.1, color.2);
        cr.arc(3.5, 3.5, 3.0, 0.0, 2.0 * PI);
        let _ = cr.fill();
    });
    item.append(&dot);
    let label = gtk4::Label::new(Some(text));
    label.add_css_class("cpu-process-meta");
    item.append(&label);
    item
}

fn memory_graph(
    samples: &[(u8, Option<u8>)],
    ram_color: (f64, f64, f64),
    swap_color: Option<(f64, f64, f64)>,
) -> gtk4::DrawingArea {
    let area = gtk4::DrawingArea::new();
    area.set_content_height(67);
    area.set_hexpand(true);
    let samples = samples.to_vec();
    area.set_draw_func(move |widget, cr, w, h| {
        let w = f64::from(w);
        let h = f64::from(h);
        let left = 34.0;
        let right = if swap_color.is_some() { w - 38.0 } else { w - 6.0 };
        let top = 7.0;
        let bottom = h - 7.0;
        if right <= left || bottom <= top {
            return;
        }
        let fg = widget.color();
        cr.set_source_rgba(f64::from(fg.red()), f64::from(fg.green()), f64::from(fg.blue()), 0.16);
        cr.set_line_width(1.0);
        for y in [top, (top + bottom) / 2.0, bottom] {
            cr.move_to(left, y);
            cr.line_to(right, y);
        }
        let _ = cr.stroke();

        cr.set_font_size(9.0);
        if let Some((r, g, b)) = Some(ram_color) {
            cr.set_source_rgb(r, g, b);
            cr.move_to(0.0, top + 3.0);
            let _ = cr.show_text("100%");
            cr.move_to(0.0, bottom + 3.0);
            let _ = cr.show_text("0%");
        }
        if let Some((r, g, b)) = swap_color {
            cr.set_source_rgb(r, g, b);
            let top_w = cr.text_extents("100%").map(|e| e.width()).unwrap_or(24.0);
            let bot_w = cr.text_extents("0%").map(|e| e.width()).unwrap_or(14.0);
            cr.move_to((w - top_w - 2.0).max(right + 5.0), top + 3.0);
            let _ = cr.show_text("100%");
            cr.move_to((w - bot_w - 2.0).max(right + 5.0), bottom + 3.0);
            let _ = cr.show_text("0%");
        }
        for (swap, color) in [(false, Some(ram_color)), (true, swap_color)] {
            let Some((r, g, b)) = color else { continue };
            cr.set_source_rgb(r, g, b);
            cr.set_line_width(2.0);
            cr.set_line_cap(cairo::LineCap::Round);
            cr.set_line_join(cairo::LineJoin::Round);
            let mut last = None;
            for (i, (ram, page)) in samples.iter().enumerate() {
                let value = if swap { *page } else { Some(*ram) };
                if let Some(pct) = value {
                    let x = right - (samples.len() - 1 - i) as f64 * (right - left)
                        / (MEMORY_HISTORY_LIMIT - 1) as f64;
                    let y = bottom - f64::from(pct.min(100)) / 100.0 * (bottom - top);
                    if last.is_none() {
                        cr.move_to(x, y);
                    } else {
                        cr.line_to(x, y);
                    }
                    last = Some((x, y));
                } else {
                    last = None;
                }
            }
            let _ = cr.stroke();
            if let Some((x, y)) = last {
                cr.arc(x, y, 2.4, 0.0, 2.0 * PI);
                let _ = cr.fill();
            }
        }
    });
    area
}

fn wifi_prompt_key(bssid: &str, ssid: &str) -> String {
    if bssid.is_empty() {
        ssid.to_string()
    } else {
        bssid.to_string()
    }
}

fn reconcile_wifi_prompt(
    slot: &RefCell<Option<WifiPromptDraft>>,
    networks: &[&crate::state::controls::WifiNetwork],
) {
    let mut guard = slot.borrow_mut();
    let Some(draft) = guard.as_ref() else {
        return;
    };
    let still_present = networks
        .iter()
        .any(|n| wifi_prompt_key(&n.bssid, &n.ssid) == draft.key || n.ssid == draft.ssid);
    if !still_present {
        *guard = None;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::state::controls::WifiNetwork;

    #[test]
    fn control_kind_titles_and_namespaces_match_python() {
        assert_eq!(ControlKind::Sound.title(), "Sound");
        assert_eq!(ControlKind::Network.title(), "Network");
        assert_eq!(ControlKind::Bluetooth.title(), "Bluetooth");
        assert_eq!(ControlKind::Battery.title(), "Power");
        assert_eq!(ControlKind::Cpu.title(), "System activity");
        assert_eq!(ControlKind::Media.title(), "Now playing");

        assert_eq!(ControlKind::Sound.layer_namespace(), "glass-sound");
        assert_eq!(ControlKind::Network.layer_namespace(), "glass-network");
        assert_eq!(ControlKind::Bluetooth.layer_namespace(), "glass-bluetooth");
        assert_eq!(ControlKind::Battery.layer_namespace(), "glass-battery");
        assert_eq!(ControlKind::Cpu.layer_namespace(), "glass-cpu");
        assert_eq!(ControlKind::Media.layer_namespace(), "glass-media");
    }

    #[test]
    fn bluetooth_service_absent_matches_missing_bus_owner() {
        assert!(bluetooth_service_absent(
            "GDBus.Error:org.freedesktop.DBus.Error.NameHasNoOwner: The name does not have an owner"
        ));
        assert!(!bluetooth_service_absent(
            "org.bluez.Error.Failed: No adapter available"
        ));
    }

    #[test]
    fn formatting_helpers_match_expected_labels() {
        assert_eq!(check_prefix(true, "Speakers"), "✓ Speakers");
        assert_eq!(check_prefix(false, "Speakers"), "Speakers");
        assert_eq!(power_profile_label("power-saver"), "Power Saver");
        assert_eq!(power_profile_label("balanced"), "Balanced");
        assert_eq!(shell_style_class("sea_glass"), "shell-sea-glass");
        assert_eq!(shell_style_class(""), "shell-sea-glass");
        assert_eq!(
            format_bluez_device_path("/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF"),
            "AA:BB:CC:DD:EE:FF"
        );
    }

    #[test]
    fn cpu_lines_include_temp_only_when_present() {
        let measuring = CpuActivity {
            memory_percent: 42,
            load: ["0.50".into(), "0.40".into(), "0.30".into()],
            temperature_c: None,
            cpu_percent: None,
            proc_stat: Some((100, 1000)),
            ..Default::default()
        };
        assert_eq!(
            format_cpu_lines(&measuring),
            vec![
                "CPU usage · Measuring…",
                "Memory used · 42%",
                "Load · 0.50 / 0.40 / 0.30",
            ]
        );

        let measured = CpuActivity {
            temperature_c: Some(58.4),
            cpu_percent: Some(17),
            ..measuring
        };
        assert_eq!(
            format_cpu_lines(&measured),
            vec![
                "CPU usage · 17%",
                "CPU temperature · 58°C",
                "Memory used · 42%",
                "Load · 0.50 / 0.40 / 0.30",
            ]
        );
    }

    #[test]
    fn cpu_dashboard_helpers_format_history_thermal_and_sparkline_bounds() {
        let mut hist = Vec::new();
        for i in 0..40 {
            push_memory_history(&mut hist, (i as u8, None));
        }
        assert_eq!(hist.len(), MEMORY_HISTORY_LIMIT);
        assert_eq!(hist.first().copied(), Some((8, None)));
        assert_eq!(hist.last().copied(), Some((39, None)));

        assert_eq!(thermal_state_label(None), "No sensor");
        assert_eq!(thermal_state_label(Some(42.0)), "Cool");
        assert_eq!(thermal_state_label(Some(58.0)), "Nominal");
        assert_eq!(thermal_state_label(Some(74.0)), "Warm");
        assert_eq!(thermal_state_label(Some(88.0)), "Hot");

        assert_eq!(format_mem_size(512), "512 MB");
        assert_eq!(format_mem_size(1536), "1.5 GB");
        assert_eq!(format_memory_capacity(7.24, 15.6), "7.2/16G");
        assert_eq!(format_memory_capacity(3.45, 7.8), "3.5/7.8G");


    }

    #[test]
    fn ultra_profile_is_hidden_unless_active() {
        let profiles: Vec<String> = ["ultra-power-saver", "power-saver", "balanced", "performance"]
            .iter()
            .map(|profile| (*profile).to_owned())
            .collect();
        let inactive = PowerState {
            current: "balanced".to_owned(),
            profiles: profiles.clone(),
            ..Default::default()
        };
        assert_eq!(
            visible_power_profiles(&inactive),
            ["power-saver", "balanced", "performance"]
        );
        let active = PowerState {
            current: "ultra-power-saver".to_owned(),
            profiles,
            ..Default::default()
        };
        assert_eq!(
            visible_power_profiles(&active),
            ["ultra-power-saver", "power-saver", "balanced", "performance"]
        );
    }

    #[test]
    fn pairing_prompt_messages_cover_all_variants() {
        assert_eq!(
            pairing_prompt_message(PairingPromptKind::PinCode, "Headphones", None),
            "Enter the PIN code to pair with Headphones."
        );
        assert_eq!(
            pairing_prompt_message(PairingPromptKind::Passkey, "Keyboard", None),
            "Enter the 6-digit passkey shown on Keyboard."
        );
        assert_eq!(
            pairing_prompt_message(
                PairingPromptKind::ConfirmPasskey,
                "Phone",
                Some("042199")
            ),
            "Confirm that Phone shows passkey 042199."
        );
        assert_eq!(
            pairing_prompt_message(PairingPromptKind::Authorize, "Speaker", None),
            "Allow pairing with Speaker?"
        );
    }

    #[test]
    fn wifi_prompt_preservation_retains_visible_draft_and_clears_vanished() {
        let draft_cell = RefCell::new(Some(WifiPromptDraft {
            key: "AA:BB:CC:11:22:33".into(),
            ssid: "HomeNet".into(),
            password: "secret".into(),
            focused: true,
        }));
        let present = WifiNetwork {
            ssid: "HomeNet".into(),
            signal: 80,
            security: "WPA2".into(),
            bssid: "AA:BB:CC:11:22:33".into(),
            device: "wlan0".into(),
            active: false,
        };
        let other = WifiNetwork {
            ssid: "Guest".into(),
            signal: 45,
            security: "WPA2".into(),
            bssid: "DD:EE:FF:44:55:66".into(),
            device: "wlan0".into(),
            active: false,
        };

        reconcile_wifi_prompt(&draft_cell, &[&present, &other]);
        assert_eq!(
            draft_cell.borrow().as_ref().map(|d| d.password.as_str()),
            Some("secret")
        );

        reconcile_wifi_prompt(&draft_cell, &[&other]);
        assert!(draft_cell.borrow().is_none());
    }
}
