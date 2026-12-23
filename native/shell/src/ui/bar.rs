//! Bar windows (`BarManager`, `BarWindow`) across all active monitors.

use std::cell::{Cell, RefCell};
use std::collections::HashSet;
use std::path::PathBuf;
use std::rc::Rc;

use gdk4::prelude::*;
use glib::SignalHandlerId;
use gtk4::prelude::*;

use crate::config::css::workspace_button_padding;
use crate::config::preferences::{BarPosition, ShellPreferences, is_structural_change};
use crate::config::theme::{Palette, resolve_icon, resolve_launcher_icon};
use crate::platform::hyprland::{HyprSnapshot, HyprlandClient};
use crate::platform::layer::{self, EdgeMargins, LayerConfig};
use crate::platform::material::{MaterialClient, MaterialParams};
use crate::platform::paths::RepoPaths;
use crate::state::controls::power_profile_label;
use crate::state::media::MediaSnapshot;
use crate::state::notifications::NotificationServer;
use crate::state::tray::{TrayItem, TrayService};
use crate::state::status::{
    BatteryInfo, CenterInputs, DeviceModeState, WorkspaceGroup, center_content, network_state,
    selected_bar_workspace, workspace_groups,
};
use crate::ui::bar_position::{Sideways, bind_drag, drag_appearance};
use crate::ui::battery::{Battery, draw_power_profile_dot, power_profile_color};
use crate::ui::center_width::{CenterWidth, center_pill_opacity};
use crate::ui::companion::{CompanionController, CompanionOrb};
use crate::ui::controls::ControlKind;
use crate::ui::inlay::{InlayIcon, InlayLabel, Lighting, shared_lighting};
use crate::ui::motion::{
    MotionPolicy, TransitionKind, bind_reduced_motion_class, bind_revealer_transition,
    bind_stack_transition, transition_duration,
};
use crate::ui::popup::PopupManager;
use crate::ui::swoosh::{BarSwoosh, GlassPillBox};
use crate::ui::toast::ToastManager;
use crate::ui::tray::populate_tray_box;
use crate::ui::workspaces::Workspaces;

pub const COMPACT_MONITOR_WIDTH: i32 = 1100;
pub const MIN_EXCLUSIVE_HEIGHT: i32 = 44;
const CLICK_DEBOUNCE_US: i64 = 120_000;

/// Compute the reserved space from bar thickness, pill padding, and the window gap.
pub fn compute_exclusive_zone(
    measured_height: i32,
    pad_v: i32,
    bottom_margin: i32,
    preview: bool,
) -> i32 {
    if preview {
        return -1;
    }
    measured_height
        .max(MIN_EXCLUSIVE_HEIGHT)
        .max(30 + pad_v * 2)
        + bottom_margin
}

/// Horizontal widget spacing inside `bar-left`, `bar-title`, and `bar-status` pills.
pub fn bar_pill_spacing(pad_h: i32) -> i32 {
    ((f64::from(pad_h) * 0.375).round() as i32).max(4)
}

/// Effective spacing between the center text slot and the companion orb while the
/// center width spring moves. Scales with the spring width across its final
/// `full_spacing` pixels so a closing slot hands its spacing back gradually and
/// reaches zero exactly when the slot hides, instead of dropping the spacing in
/// one frame after the width spring has already settled near zero.
pub fn companion_slot_spacing(width: f64, full_spacing: i32) -> i32 {
    let full = full_spacing.max(0);
    if full == 0 || !width.is_finite() {
        return 0;
    }
    let fraction = (width / f64::from(full)).clamp(0.0, 1.0);
    (f64::from(full) * fraction).round() as i32
}

/// Format compact bar CPU readout (`TEMP°` if thermal sensor available, else `CPU%`, else `"CPU"`).
pub fn format_cpu_label(temperature: Option<f64>, cpu_percent: Option<u8>) -> String {
    if let Some(temp) = temperature {
        format!("{temp:.0}°")
    } else if let Some(pct) = cpu_percent {
        format!("{pct}%")
    } else {
        "CPU".to_string()
    }
}

/// Determine directional swoosh sign (`1` right, `-1` left) on active workspace change.
pub fn workspace_swoosh_direction(prev_selected: Option<i64>, selected: i64) -> Option<i32> {
    let prev = prev_selected?;
    if prev == selected {
        None
    } else if selected > prev {
        Some(1)
    } else {
        Some(-1)
    }
}

/// Resolve the Night Light button tooltip, preserving any unavailable error until re-enabled.
pub fn night_light_tooltip(night_enabled: bool, unavailable: Option<&str>) -> &str {
    if night_enabled {
        "Disable night light"
    } else if let Some(message) = unavailable {
        message
    } else {
        "Enable night light"
    }
}

/// Bind capture-phase press `GestureClick(button=1)` with 120ms debounce while deduplicating the
/// trailing `Button::clicked` signal so press-to-release >120ms never double-toggles a popup.
pub fn bind_bar_click<F: Fn() + 'static>(button: &gtk4::Button, callback: F) {
    let cb: Rc<dyn Fn()> = Rc::new(callback);
    let last_fire_us = Rc::new(Cell::new(0i64));
    let handled_by_press = Rc::new(Cell::new(false));

    let fire = {
        let cb = Rc::clone(&cb);
        let last = Rc::clone(&last_fire_us);
        move || {
            let now = glib::monotonic_time();
            if now - last.get() < CLICK_DEBOUNCE_US {
                return;
            }
            last.set(now);
            cb();
        }
    };

    let gesture = gtk4::GestureClick::builder().button(1).build();
    gesture.set_propagation_phase(gtk4::PropagationPhase::Capture);
    let fire_gesture = fire.clone();
    let handled_press = Rc::clone(&handled_by_press);
    gesture.connect_pressed(move |g, n_press, _, _| {
        if n_press == 1 {
            handled_press.set(true);
            g.set_state(gtk4::EventSequenceState::Claimed);
            fire_gesture();
        }
    });
    let handled_cancel = Rc::clone(&handled_by_press);
    gesture.connect_cancel(move |_, _| {
        handled_cancel.set(false);
    });
    let handled_unpaired = Rc::clone(&handled_by_press);
    gesture.connect_unpaired_release(move |_, _, _, _, _| {
        handled_unpaired.set(false);
    });
    button.add_controller(gesture);

    button.connect_clicked(move |_| {
        if handled_by_press.replace(false) {
            return;
        }
        fire();
    });
}

/// Hide `stack` once `revealer` finishes collapsing so invisible center widgets skip work.
pub fn hide_center_after_reveal(revealer: &gtk4::Revealer, stack: &gtk4::Stack) {
    if !revealer.reveals_child() && !revealer.is_child_revealed() {
        stack.set_visible(false);
    }
}

fn bind_region_visibility(pill: &GlassPillBox, rail: &gtk4::Widget) {
    let update = {
        let pill = pill.downgrade();
        let rail = rail.downgrade();
        move || {
            let (Some(pill), Some(rail)) = (pill.upgrade(), rail.upgrade()) else {
                return;
            };
            let mut child = pill.first_child();
            while let Some(widget) = child {
                if widget.get_visible() {
                    rail.set_visible(true);
                    return;
                }
                child = widget.next_sibling();
            }
            rail.set_visible(false);
        }
    };
    let mut child = pill.first_child();
    while let Some(widget) = child {
        let update = update.clone();
        widget.connect_visible_notify(move |_| update());
        child = widget.next_sibling();
    }
    update();
}

/// Complete status snapshot applied asynchronously to all bar windows.
#[derive(Debug, Clone, Default)]
pub struct BarStatusSnapshot {
    pub volume_raw: String,
    pub network_raw: String,
    pub airplane: Option<bool>,
    pub media: Option<MediaSnapshot>,
    pub media_art_path: Option<PathBuf>,
    pub night_enabled: bool,
    pub temperature: Option<f64>,
    pub cpu_percent: Option<u8>,
    pub batteries: Vec<BatteryInfo>,
    pub power_profile: String,
    pub awake: bool,
    pub device_mode: Option<DeviceModeState>,
}

pub type OpenControlsCallback =
    Rc<dyn Fn(ControlKind, Option<gdk4::Monitor>, Option<gtk4::Widget>)>;

type WorkspaceState = (Vec<WorkspaceGroup>, i64, Vec<i64>);
type SurfaceLayoutSignal = Rc<RefCell<Option<(glib::WeakRef<gdk4::Surface>, SignalHandlerId)>>>;

/// Host callbacks wired from `main.rs` into bar buttons and controllers.
#[derive(Clone)]
pub struct BarCallbacks {
    pub on_launch_app_launcher: Rc<dyn Fn()>,
    pub on_launch_module: Rc<dyn Fn(Vec<String>)>,
    pub on_focus_workspace: Rc<dyn Fn(String, i64)>,
    pub on_open_controls: OpenControlsCallback,
    pub on_open_notifications: Rc<dyn Fn(Option<gdk4::Monitor>, Option<gtk4::Widget>)>,
    pub on_open_calendar: Rc<dyn Fn(Option<gdk4::Monitor>, Option<gtk4::Widget>)>,
    pub on_toggle_idle: Rc<dyn Fn()>,
    pub on_toggle_night: Rc<dyn Fn()>,
    pub on_scroll_volume: Rc<dyn Fn(f64)>,
    pub on_toggle_status_led: Rc<dyn Fn()>,
    pub on_move_bar: Rc<dyn Fn(String, BarPosition)>,
}

#[derive(Clone, Copy)]
enum StatusSlot {
    Idle = 0,
    Night = 1,
    Bluetooth = 2,
    Network = 3,
    Volume = 4,
    Notify = 5,
    Mode = 6,
}

/// Single monitor bar window and its owned child widgets/controllers.
pub struct BarWindow {
    pub monitor: gdk4::Monitor,
    pub connector: String,
    position: BarPosition,
    pub window: gtk4::ApplicationWindow,
    swoosh: Rc<BarSwoosh>,
    left_pill: GlassPillBox,
    middle_pill: GlassPillBox,
    status_pill: GlassPillBox,
    center_reveal: gtk4::Revealer,
    context_pill: GlassPillBox,
    context_only: bool,
    center_reveal_motion: Option<MotionPolicy>,
    center_stack_motion: Option<MotionPolicy>,
    window_motion: Option<MotionPolicy>,
    launcher_icon: gtk4::Image,
    workspaces: Workspaces,
    active_workspace_id: Cell<Option<i64>>,
    workspace_state: RefCell<Option<WorkspaceState>>,
    center_stack: gtk4::Stack,
    center_width: Option<CenterWidth>,
    title_label: InlayLabel,
    media_art: gtk4::Image,
    media_label: InlayLabel,
    center_state: RefCell<Option<(String, String, String, bool)>>,
    companion_orb: CompanionOrb,
    tray_box: gtk4::Box,
    cpu_button: gtk4::Button,
    cpu_label: InlayLabel,
    battery_button: gtk4::Button,
    power_content: gtk4::Stack,
    battery_icon: Battery,
    power_dot: gtk4::DrawingArea,
    power_dot_color: Rc<Cell<Option<gdk4::RGBA>>>,
    battery_label: gtk4::Label,
    status_buttons: [(gtk4::Button, InlayIcon); 7],
    icon_names: RefCell<[String; 7]>,
    clock_button: gtk4::Button,
    clock_label: InlayLabel,
    surface_layout_signal: SurfaceLayoutSignal,
    sizing: Rc<Cell<(EdgeMargins, i32, i32)>>,
    drag_style: Rc<Cell<(gdk4::RGBA, i32)>>,
}

impl BarWindow {
    fn status_button(&self, slot: StatusSlot) -> &gtk4::Button {
        &self.status_buttons[slot as usize].0
    }

    fn set_status_icon(
        &self,
        slot: StatusSlot,
        icon_name: &str,
        palette: &Palette,
        themes_dir: &std::path::Path,
        force: bool,
    ) {
        let idx = slot as usize;
        {
            let mut names = self.icon_names.borrow_mut();
            if !force && names[idx] == icon_name {
                return;
            }
            names[idx] = icon_name.to_string();
        }
        let gicon = resolve_icon(icon_name, palette, themes_dir);
        self.status_buttons[idx].1.set_from_gicon(&gicon);
    }

    fn set_tooltip(widget: &impl IsA<gtk4::Widget>, text: &str) {
        if widget.tooltip_text().as_deref() != Some(text) {
            widget.set_tooltip_text(Some(text));
        }
    }

    /// Tear down tick callbacks, signal handlers, material slot, and underlying window.
    pub fn teardown(&mut self, material: &MaterialClient) {
        if let Some((surf_weak, sig_id)) = self.surface_layout_signal.borrow_mut().take()
            && let Some(surface) = surf_weak.upgrade()
        {
            surface.disconnect(sig_id);
        }
        if let Some(policy) = self.window_motion.take() {
            policy.close();
        }
        if let Some(policy) = self.center_reveal_motion.take() {
            policy.close();
        }
        if let Some(policy) = self.center_stack_motion.take() {
            policy.close();
        }
        if let Some(width) = &self.center_width {
            width.close();
        }
        self.workspaces.close();
        self.swoosh.stop();
        self.companion_orb.close();
        material.release_window(&self.window);
        gtk4::prelude::GtkWindowExt::set_focus(&self.window, None::<&gtk4::Widget>);
        self.window.set_child(None::<&gtk4::Widget>);
        self.window.close();
    }
}

/// Coordinates all active monitor bar windows and status/Hyprland/theme synchronization.
pub struct BarManager {
    pub bars: Vec<BarWindow>,
    pub primary: Option<gdk4::Monitor>,
    pub prefs: ShellPreferences,
    pub palette: Palette,
    pub paths: RepoPaths,
    pub preview: bool,
    pub material: Rc<MaterialClient>,
    pub hypr: Option<HyprlandClient>,
    pub lighting: Rc<Lighting>,
    pub companion: Rc<CompanionController>,
    pub urgent_windows: HashSet<String>,
    pub last_hypr: Option<HyprSnapshot>,
    pub last_status: BarStatusSnapshot,
    pub night_unavailable: Option<String>,
    pub night_supported: bool,
    pub tray_service: Option<Rc<TrayService>>,
    pub tray_items: Vec<TrayItem>,
}

impl BarManager {
    #[allow(clippy::too_many_arguments)]
    pub fn new(
        primary: Option<gdk4::Monitor>,
        prefs: ShellPreferences,
        palette: Palette,
        paths: RepoPaths,
        preview: bool,
        material: Rc<MaterialClient>,
        hypr: Option<HyprlandClient>,
        companion: Rc<CompanionController>,
    ) -> Self {
        let lighting = shared_lighting();
        let wallpaper = paths
            .current_wallpaper
            .exists()
            .then_some(paths.current_wallpaper.as_path());
        lighting.update(&palette, wallpaper);

        Self {
            bars: Vec::new(),
            primary,
            prefs,
            palette,
            paths,
            preview,
            material,
            hypr,
            lighting,
            companion,
            urgent_windows: HashSet::new(),
            last_hypr: None,
            last_status: BarStatusSnapshot::default(),
            night_unavailable: None,
            night_supported: crate::state::night_light::is_supported(),
            tray_service: None,
            tray_items: Vec::new(),
        }
    }

    pub fn create_bar(
        &mut self,
        app: &gtk4::Application,
        monitor: &gdk4::Monitor,
        callbacks: &BarCallbacks,
    ) {
        let connector = monitor
            .connector()
            .map(|s| s.to_string())
            .unwrap_or_default();
        let continuous = self.prefs.layout == "continuous";
        let position = self.prefs.position_for_display(&connector);
        let mut surface_prefs = self.prefs.clone();
        surface_prefs.position = position;
        let vertical = position.is_vertical();
        let orientation = if vertical {
            gtk4::Orientation::Vertical
        } else {
            gtk4::Orientation::Horizontal
        };
        let namespace = if continuous {
            "glass-bar-continuous"
        } else {
            "glass-bar-pills"
        };

        let window = gtk4::ApplicationWindow::builder()
            .application(app)
            .decorated(false)
            .title(namespace)
            .build();
        window.add_css_class("glass-shell");
        window.add_css_class("bar-surface");
        window.add_css_class(&format!("shell-{}", self.prefs.style));
        window.add_css_class(namespace);
        if vertical {
            window.add_css_class("bar-vertical");
            window.add_css_class(if position == BarPosition::Left {
                "bar-edge-left"
            } else {
                "bar-edge-right"
            });
        }
        if !self.prefs.contour {
            window.add_css_class("no-contour");
        }
        let window_motion = Some(bind_reduced_motion_class(&window, "reduced-motion"));

        let initial_zone = compute_exclusive_zone(
            0,
            self.prefs.pill_padding,
            self.prefs.margins.bottom,
            self.preview,
        );
        let layer_cfg = LayerConfig::bar(
            namespace,
            position,
            &self.prefs.margins,
            initial_zone,
            self.preview,
        );
        layer::init_layer_window(&window, Some(monitor), &layer_cfg);

        if self.prefs.style == "glass" && self.prefs.translucent {
            self.material.attach(
                &window,
                &self.prefs.style,
                self.prefs.translucent,
                MaterialParams {
                    motion: false,
                    ..MaterialParams::shell_bar(self.prefs.corners == "square")
                },
                self.hypr.as_ref(),
            );
        }

        window.set_default_size(if vertical { 1 } else { -1 }, if vertical { -1 } else { 1 });

        let geom = monitor.geometry();

        let swoosh = Rc::new(BarSwoosh::new(self.palette.clone(), surface_prefs.clone()));
        swoosh.set_host_window(Some(&window));
        let swoosh_weak = Rc::downgrade(&swoosh);
        window.connect_destroy(move |_| {
            if let Some(s) = swoosh_weak.upgrade() {
                s.stop();
            }
        });

        let center_box = gtk4::CenterBox::new();
        center_box.set_orientation(orientation);
        if continuous {
            center_box.add_css_class("bar-row");
            if self.prefs.shadow {
                center_box.set_margin_start(6);
                center_box.set_margin_end(6);
                center_box.set_margin_top(4);
                center_box.set_margin_bottom(12);
            }
        }
        window.set_child(Some(&center_box));

        let spacing = bar_pill_spacing(self.prefs.pill_padding_h);
        let make_pill = |part: &str| -> GlassPillBox {
            let pill = GlassPillBox::new(orientation, spacing);
            swoosh.register_pill(&pill);
            pill.add_css_class(&format!("bar-{part}"));
            if vertical && !continuous {
                pill.set_halign(gtk4::Align::Center);
            }
            if !continuous {
                pill.add_css_class("bar-row");
                pill.add_css_class("shell-row");
                if self.prefs.shadow {
                    pill.set_margin_start(6);
                    pill.set_margin_end(6);
                    pill.set_margin_top(4);
                    pill.set_margin_bottom(12);
                } else if vertical {
                    pill.set_margin_top(4);
                    pill.set_margin_bottom(4);
                } else {
                    pill.set_margin_start(4);
                    pill.set_margin_end(4);
                }
            }
            pill
        };

        let left_pill = make_pill("left");
        let middle_pill = make_pill("middle");
        let status_pill = make_pill("status");

        let layout = self.prefs.bar_actions_at(position);
        let pills = [&left_pill, &middle_pill, &status_pill];
        let context_index = layout.iter().position(|area| area.iter().any(|id| id == "context"));
        let context_pill = pills[context_index.unwrap_or(1)].clone();
        let context_only = context_index.is_some_and(|i| layout[i].len() == 1);
        if context_only {
            context_pill.add_css_class("bar-title");
        }
        let context = gtk4::Box::new(orientation, spacing);

        let animations_on = crate::ui::motion::default_animations_enabled();
        let center_reveal = gtk4::Revealer::builder()
            .transition_type(gtk4::RevealerTransitionType::Crossfade)
            .transition_duration(transition_duration(
                TransitionKind::ContentChange,
                animations_on,
            ))
            .reveal_child(false)
            .build();
        let center_reveal_motion = Some(bind_revealer_transition(
            &center_reveal,
            TransitionKind::ContentChange,
        ));
        center_reveal.set_child(Some(&context));
        let fit_rail = |pill: &GlassPillBox, height: i32| -> gtk4::Widget {
            if !vertical && self.prefs.action_layout.is_none() {
                return pill.clone().upcast();
            }
            gtk4::ScrolledWindow::builder()
                .hscrollbar_policy(if vertical { gtk4::PolicyType::Never } else { gtk4::PolicyType::External })
                .vscrollbar_policy(if vertical { gtk4::PolicyType::External } else { gtk4::PolicyType::Never })
                .propagate_natural_width(true)
                .propagate_natural_height(true)
                .max_content_height(if vertical { height } else { -1 })
                .max_content_width(if vertical { -1 } else { geom.width() * 9 / 10 })
                .child(pill)
                .build()
                .upcast()
        };
        let rail_height =
            (geom.height() - self.prefs.margins.left - self.prefs.margins.right).max(1);
        let rail_widgets = [
            fit_rail(&left_pill, rail_height * 4 / 10),
            fit_rail(&middle_pill, rail_height * 4 / 10),
            fit_rail(&status_pill, rail_height * 5 / 10),
        ];
        center_box.set_start_widget(Some(&rail_widgets[0]));
        center_box.set_center_widget(Some(&rail_widgets[1]));
        center_box.set_end_widget(Some(&rail_widgets[2]));

        // Left pill: launcher (`inlay = false`)
        let launcher_icon = gtk4::Image::from_gicon(&resolve_launcher_icon(
            &self.prefs,
            &self.palette,
            &self.paths.themes_dir,
        ));
        launcher_icon.set_pixel_size(self.prefs.launcher_icon_size);
        let launcher_btn = gtk4::Button::builder().child(&launcher_icon).build();
        launcher_btn.update_property(&[gtk4::accessible::Property::Label("Open applications")]);
        launcher_btn.set_valign(gtk4::Align::Center);
        if vertical {
            launcher_btn.set_halign(gtk4::Align::Center);
        }
        let launch_app_cb = Rc::clone(&callbacks.on_launch_app_launcher);
        bind_bar_click(&launcher_btn, move || launch_app_cb());

        // Left pill: workspaces
        let lighting_ws = Rc::clone(&self.lighting);
        let focus_cb = Rc::clone(&callbacks.on_focus_workspace);
        let workspaces = Workspaces::with_label_factory(
            vertical,
            workspace_button_padding(&self.prefs, vertical),
            move |monitor, ws_id| focus_cb(monitor.to_owned(), ws_id),
            move |text| {
                InlayLabel::with_lighting(Some(text), Rc::clone(&lighting_ws))
                    .upcast::<gtk4::Widget>()
            },
        );
        workspaces.set_crisp_slide(self.palette.is_dot());

        let custom_buttons: Vec<_> = self.prefs.modules.iter().map(|module| {
            let label = InlayLabel::with_lighting(Some(&module.label), Rc::clone(&self.lighting));
            label.set_ellipsize(gtk4::pango::EllipsizeMode::End);
            label.set_max_width_chars(if vertical { 2 } else { 10 });
            let button = gtk4::Button::builder()
                .child(&label)
                .tooltip_text(format!("Launch {}", module.label))
                .build();
            let launch = Rc::clone(&callbacks.on_launch_module);
            let argv = module.command.clone();
            button.connect_clicked(move |_| launch(argv.clone()));
            button
        }).collect();

        // Center pill: title / media stack inside CenterWidth + CompanionOrb
        let title_label = InlayLabel::with_lighting(Some(""), Rc::clone(&self.lighting));
        title_label.set_ellipsize(gtk4::pango::EllipsizeMode::End);
        let side_title_chars = (rail_height / 42).clamp(10, 27);
        title_label.set_max_width_chars(if vertical {
            side_title_chars
        } else if geom.width() < COMPACT_MONITOR_WIDTH {
            6
        } else {
            34
        });

        let center_stack = gtk4::Stack::builder()
            .transition_type(gtk4::StackTransitionType::Crossfade)
            .transition_duration(transition_duration(
                TransitionKind::ContentChange,
                animations_on,
            ))
            .hhomogeneous(false)
            .vhomogeneous(false)
            .interpolate_size(false)
            .build();
        let center_stack_motion = Some(bind_stack_transition(
            &center_stack,
            TransitionKind::ContentChange,
        ));
        center_stack.add_named(&Sideways::wrap(position, &title_label), Some("title"));

        let media_row = gtk4::Box::new(orientation, 8);
        let media_art = gtk4::Image::from_icon_name("kanso-media-symbolic");
        media_art.set_pixel_size(self.prefs.icon_size + 2);
        media_row.append(&media_art);

        let media_label = InlayLabel::with_lighting(None, Rc::clone(&self.lighting));
        media_label.set_ellipsize(gtk4::pango::EllipsizeMode::End);
        media_label.set_max_width_chars(if vertical {
            (side_title_chars - 4).max(6)
        } else if geom.width() < COMPACT_MONITOR_WIDTH {
            12
        } else {
            34
        });
        media_row.append(&Sideways::wrap(position, &media_label));

        let media_button = gtk4::Button::builder()
            .child(&media_row)
            .build();
        media_button.add_css_class("center-media");
        media_button.update_property(&[gtk4::accessible::Property::Label("Open media controls")]);
        let ctrl_media = Rc::clone(&callbacks.on_open_controls);
        let mon_media = monitor.clone();
        let anc_media = media_button.downgrade();
        bind_bar_click(&media_button, move || {
            ctrl_media(
                ControlKind::Media,
                Some(mon_media.clone()),
                anc_media.upgrade().map(|w| w.upcast()),
            );
        });
        center_stack.add_named(&media_button, Some("media"));
        let empty_box = gtk4::Box::new(gtk4::Orientation::Horizontal, 0);
        center_stack.add_named(&empty_box, Some("empty"));

        let center_width = if vertical {
            context.append(&center_stack);
            None
        } else {
            let width = CenterWidth::new(&center_stack);
            width.set_crisp_slide(self.palette.is_dot());
            context.append(&width);
            Some(width)
        };

        let stack_rev = center_stack.clone();
        center_reveal.connect_child_revealed_notify(move |rev| {
            hide_center_after_reveal(rev, &stack_rev);
        });

        let companion_orb = self.companion.orb(Some(monitor.clone()));
        context.append(companion_orb.widget());

        let companion_on = self.companion.is_enabled();
        let eff_pad_h = if context_only && !vertical && !continuous && !companion_on {
            self.prefs.pill_padding_h
        } else {
            0
        };
        context.set_overflow(gtk4::Overflow::Hidden);
        if companion_on {
            context_pill.add_css_class("companion-enabled");
            center_stack.set_visible(false);
        }
        center_reveal.set_visible(companion_on);
        center_reveal.set_reveal_child(companion_on);
        center_stack.set_margin_start(eff_pad_h);
        center_stack.set_margin_end(eff_pad_h);
        if let Some(center_width) = &center_width {
            center_width.set_horizontal_padding(eff_pad_h);

            let pill_step = context_pill.downgrade();
            let rev_step = center_reveal.downgrade();
            let stack_step = center_stack.downgrade();
            let cw_step = center_width.downgrade();
            let orb_step = companion_orb.widget().downgrade();
            let ctx_step = context.downgrade();
            center_width.connect_width_step(move |width, is_moving| {
                let (Some(pill), Some(rev), Some(stack), Some(cw), Some(orb), Some(ctx)) = (
                    pill_step.upgrade(),
                    rev_step.upgrade(),
                    stack_step.upgrade(),
                    cw_step.upgrade(),
                    orb_step.upgrade(),
                    ctx_step.upgrade(),
                ) else {
                    return;
                };
                let companion_active = orb.get_visible();
                let rounded = (width.round() as i32).max(0);
                if companion_active {
                    rev.set_visible(true);
                    if context_only { pill.set_opacity(1.0); }
                    rev.set_reveal_child(true);
                    // Hand the slot-to-orb spacing back with the spring width so
                    // hiding the slot at zero drops no residual spacing in a step.
                    ctx.set_spacing(companion_slot_spacing(width, spacing));
                    cw.set_visible(rounded != 0 || is_moving);
                } else {
                    ctx.set_spacing(spacing);
                    cw.set_visible(true);
                    if rounded == 0 && !is_moving {
                        rev.set_reveal_child(false);
                        rev.set_visible(false);
                        stack.set_visible(false);
                    } else {
                        rev.set_visible(true);
                        rev.set_reveal_child(true);
                        if context_only { pill.set_opacity(center_pill_opacity(width, false)); }
                    }
                }
            });
        }

        // Status pill widgets
        let cpu_label = InlayLabel::with_lighting(Some("CPU"), Rc::clone(&self.lighting));
        cpu_label.set_tooltip_text(Some("CPU activity"));
        let cpu_button = gtk4::Button::builder().child(&cpu_label).build();
        cpu_button.add_css_class("cpu-readout");
        cpu_button.set_tooltip_text(Some("CPU activity"));
        let ctrl_cpu = Rc::clone(&callbacks.on_open_controls);
        let mon_cpu = monitor.clone();
        let anc_cpu = cpu_button.downgrade();
        bind_bar_click(&cpu_button, move || {
            ctrl_cpu(
                ControlKind::Cpu,
                Some(mon_cpu.clone()),
                anc_cpu.upgrade().map(|w| w.upcast()),
            );
        });
        if self.prefs.action_layout.is_none() && geom.width() < COMPACT_MONITOR_WIDTH {
            cpu_button.set_visible(false);
        }

        let battery_row = gtk4::Box::new(orientation, 5);
        let battery_icon = Battery::new(self.prefs.battery_layout == "inside");
        battery_icon.set_dot_font(self.palette.is_dot());
        let battery_label = gtk4::Label::new(None);
        battery_row.append(&battery_icon);
        if self.prefs.battery_layout == "beside" {
            battery_row.append(&battery_label);
        }
        let power_dot = gtk4::DrawingArea::builder()
            .content_width(self.prefs.icon_size)
            .content_height(self.prefs.icon_size)
            .build();
        let power_dot_color = Rc::new(Cell::new(None));
        let color = Rc::clone(&power_dot_color);
        power_dot.set_draw_func(move |widget, cr, width, height| {
            draw_power_profile_dot(widget, cr, width, height, color.get());
        });
        let power_content = gtk4::Stack::new();
        power_content.set_hhomogeneous(false);
        power_content.set_vhomogeneous(false);
        power_content.add_named(&battery_row, Some("battery"));
        power_content.add_named(&power_dot, Some("profile"));
        power_content.set_visible_child_name("profile");
        let battery_button = gtk4::Button::builder()
            .child(&power_content)
            .tooltip_text("Power")
            .build();
        battery_button.add_css_class("battery-readout");
        let ctrl_bat = Rc::clone(&callbacks.on_open_controls);
        let mon_bat = monitor.clone();
        let anc_bat = battery_button.downgrade();
        bind_bar_click(&battery_button, move || {
            ctrl_bat(
                ControlKind::Battery,
                Some(mon_bat.clone()),
                anc_bat.upgrade().map(|w| w.upcast()),
            );
        });

        let make_status_btn = |initial_icon: &str,
                               tooltip: &str,
                               pixel_size: i32,
                               on_click: Box<dyn Fn()>|
         -> (gtk4::Button, InlayIcon) {
            let icon = InlayIcon::with_lighting(Rc::clone(&self.lighting));
            icon.set_from_gicon(&resolve_icon(
                initial_icon,
                &self.palette,
                &self.paths.themes_dir,
            ));
            icon.set_pixel_size(pixel_size);
            let btn = gtk4::Button::builder()
                .child(&icon)
                .tooltip_text(tooltip)
                .build();
            btn.update_property(&[gtk4::accessible::Property::Label(tooltip)]);
            bind_bar_click(&btn, on_click);
            (btn, icon)
        };

        let idle_cb = Rc::clone(&callbacks.on_toggle_idle);
        let idle = make_status_btn(
            "kanso-bed-symbolic",
            "Keep awake",
            self.prefs.icon_size,
            Box::new(move || idle_cb()),
        );

        let night_cb = Rc::clone(&callbacks.on_toggle_night);
        let night = make_status_btn(
            "kanso-moon-symbolic",
            "Toggle night light",
            self.prefs.icon_size,
            Box::new(move || night_cb()),
        );
        night.0.set_visible(self.night_supported);

        let ctrl_bt = Rc::clone(&callbacks.on_open_controls);
        let mon_bt = monitor.clone();
        let bluetooth_ph: Rc<RefCell<Option<glib::WeakRef<gtk4::Button>>>> =
            Rc::new(RefCell::new(None));
        let bt_ref = Rc::clone(&bluetooth_ph);
        let bluetooth = make_status_btn(
            "kanso-bluetooth-symbolic",
            "Bluetooth controls",
            self.prefs.icon_size,
            Box::new(move || {
                let anc = bt_ref
                    .borrow()
                    .as_ref()
                    .and_then(|w| w.upgrade())
                    .map(|b| b.upcast());
                ctrl_bt(ControlKind::Bluetooth, Some(mon_bt.clone()), anc);
            }),
        );
        *bluetooth_ph.borrow_mut() = Some(bluetooth.0.downgrade());

        let ctrl_net = Rc::clone(&callbacks.on_open_controls);
        let mon_net = monitor.clone();
        let net_ph: Rc<RefCell<Option<glib::WeakRef<gtk4::Button>>>> = Rc::new(RefCell::new(None));
        let net_ref = Rc::clone(&net_ph);
        let network = make_status_btn(
            "kanso-ethernet-symbolic",
            "Network controls",
            self.prefs.icon_size,
            Box::new(move || {
                let anc = net_ref
                    .borrow()
                    .as_ref()
                    .and_then(|w| w.upgrade())
                    .map(|b| b.upcast());
                ctrl_net(ControlKind::Network, Some(mon_net.clone()), anc);
            }),
        );
        *net_ph.borrow_mut() = Some(network.0.downgrade());

        let ctrl_vol = Rc::clone(&callbacks.on_open_controls);
        let mon_vol = monitor.clone();
        let vol_ph: Rc<RefCell<Option<glib::WeakRef<gtk4::Button>>>> = Rc::new(RefCell::new(None));
        let vol_ref = Rc::clone(&vol_ph);
        let volume = make_status_btn(
            "kanso-speaker-symbolic",
            "Sound controls",
            self.prefs.icon_size,
            Box::new(move || {
                let anc = vol_ref
                    .borrow()
                    .as_ref()
                    .and_then(|w| w.upgrade())
                    .map(|b| b.upcast());
                ctrl_vol(ControlKind::Sound, Some(mon_vol.clone()), anc);
            }),
        );
        *vol_ph.borrow_mut() = Some(volume.0.downgrade());
        let vol_scroll =
            gtk4::EventControllerScroll::new(gtk4::EventControllerScrollFlags::VERTICAL);
        let scroll_cb = Rc::clone(&callbacks.on_scroll_volume);
        vol_scroll.connect_scroll(move |_, _dx, dy| {
            scroll_cb(dy);
            glib::Propagation::Stop
        });
        volume.0.add_controller(vol_scroll);

        let notif_cb = Rc::clone(&callbacks.on_open_notifications);
        let mon_notif = monitor.clone();
        let notif_ph: Rc<RefCell<Option<glib::WeakRef<gtk4::Button>>>> =
            Rc::new(RefCell::new(None));
        let notif_ref = Rc::clone(&notif_ph);
        let notify = make_status_btn(
            "kanso-notification-symbolic",
            "Open notifications",
            self.prefs.icon_size,
            Box::new(move || {
                let anc = notif_ref
                    .borrow()
                    .as_ref()
                    .and_then(|w| w.upgrade())
                    .map(|b| b.upcast());
                notif_cb(Some(mon_notif.clone()), anc);
            }),
        );
        *notif_ph.borrow_mut() = Some(notify.0.downgrade());

        let clock_label = InlayLabel::with_lighting(Some(""), Rc::clone(&self.lighting));
        let clock_button = gtk4::Button::builder().child(&clock_label).build();
        clock_button.add_css_class("clock-label");
        let cal_cb = Rc::clone(&callbacks.on_open_calendar);
        let mon_cal = monitor.clone();
        let anc_cal = clock_button.downgrade();
        bind_bar_click(&clock_button, move || {
            cal_cb(Some(mon_cal.clone()), anc_cal.upgrade().map(|w| w.upcast()));
        });

        let mode_size = (f64::from(self.prefs.icon_size) * 1.15).round() as i32;
        let mode_target = Rc::new(RefCell::new(None::<glib::WeakRef<gtk4::Button>>));
        let anchor = Rc::clone(&mode_target);
        let mode_controls = Rc::clone(&callbacks.on_open_controls);
        let mode_monitor = monitor.clone();
        let mode = make_status_btn(
            "computer-symbolic",
            "Device status",
            mode_size,
            Box::new(move || {
                mode_controls(
                    ControlKind::Battery,
                    Some(mode_monitor.clone()),
                    anchor.borrow().as_ref().and_then(|w| w.upgrade()).map(|w| w.upcast()),
                );
            }),
        );
        mode.0.add_css_class("bar-battery-mode");
        *mode_target.borrow_mut() = Some(mode.0.downgrade());

        let mode_mid = gtk4::GestureClick::builder().button(2).build();
        let led_cb = Rc::clone(&callbacks.on_toggle_status_led);
        mode_mid.connect_released(move |_, _, _, _| {
            led_cb();
        });
        mode.0.add_controller(mode_mid);
        mode.0.set_visible(false);
        let tray_box = gtk4::Box::new(orientation, (spacing - 1).max(2));
        tray_box.add_css_class("tray-box");
        tray_box.set_valign(gtk4::Align::Center);
        tray_box.set_halign(gtk4::Align::Center);
        tray_box.set_visible(false);
        populate_tray_box(
            &tray_box,
            &self.tray_items,
            self.prefs.icon_size,
            self.tray_service.as_ref(),
        );

        let actions: [(&str, &gtk4::Widget); 14] = [
            ("launcher", launcher_btn.upcast_ref()),
            ("workspaces", workspaces.upcast_ref()),
            ("context", center_reveal.upcast_ref()),
            ("tray", tray_box.upcast_ref()),
            ("cpu", cpu_button.upcast_ref()),
            ("power", battery_button.upcast_ref()),
            ("awake", idle.0.upcast_ref()),
            ("night", night.0.upcast_ref()),
            ("bluetooth", bluetooth.0.upcast_ref()),
            ("network", network.0.upcast_ref()),
            ("sound", volume.0.upcast_ref()),
            ("notifications", notify.0.upcast_ref()),
            ("clock", clock_button.upcast_ref()),
            ("charging_mode", mode.0.upcast_ref()),
        ];
        for (index, region) in layout.iter().enumerate() {
            let pill = pills[index];
            let mut custom_run: Option<gtk4::Box> = None;
            for action in region {
                if let Some(custom) = action.strip_prefix("custom:")
                    .and_then(|id| id.parse::<usize>().ok())
                    .and_then(|id| custom_buttons.get(id))
                {
                    let group = custom_run.get_or_insert_with(|| {
                        let group = gtk4::Box::new(orientation, spacing);
                        if vertical {
                            pill.append(&group);
                        } else {
                            let scroll = gtk4::ScrolledWindow::builder()
                                .hscrollbar_policy(gtk4::PolicyType::External)
                                .vscrollbar_policy(gtk4::PolicyType::Never)
                                .propagate_natural_width(true)
                                .max_content_width(if geom.width() >= COMPACT_MONITOR_WIDTH { 180 } else { 100 })
                                .valign(gtk4::Align::Center)
                                .child(&group)
                                .build();
                            pill.append(&scroll);
                        }
                        group
                    });
                    group.append(custom);
                } else if let Some((_, widget)) = actions.iter().find(|(id, _)| *id == action) {
                    custom_run = None;
                    pill.append(*widget);
                }
            }
            bind_region_visibility(pill, &rail_widgets[index]);
        }

        let drag_style = Rc::new(Cell::new(drag_appearance(&self.palette, &self.prefs)));
        let move_bar = Rc::clone(&callbacks.on_move_bar);
        let drag_connector = connector.clone();
        bind_drag(
            &window,
            monitor,
            &surface_prefs,
            Rc::clone(&drag_style),
            self.preview,
            [
                left_pill.upcast_ref(),
                middle_pill.upcast_ref(),
                status_pill.upcast_ref(),
            ],
            [
                title_label.upcast_ref(),
                media_label.upcast_ref(),
                companion_orb.widget().upcast_ref(),
            ],
            Rc::new(move |edge| move_bar(drag_connector.clone(), edge)),
        );

        // Use the configured surface size along the bar's short axis.
        let surface_layout_signal: SurfaceLayoutSignal = Rc::new(RefCell::new(None));
        let layout_signal = Rc::clone(&surface_layout_signal);
        let last_zone = Cell::new(initial_zone);
        let preview = self.preview;
        let lighting = Rc::clone(&self.lighting);
        let layout_monitor = monitor.clone();
        let sizing = Rc::new(Cell::new((
            layer_cfg.margins,
            self.prefs.pill_padding,
            self.prefs.margins.bottom,
        )));
        let sizing_on_map = Rc::clone(&sizing);
        window.connect_map(move |win| {
            if layout_signal.borrow().is_some() {
                return;
            }
            let Some(surface) = win.surface() else { return };
            let weak = win.downgrade();
            let sizing = Rc::clone(&sizing_on_map);
            let lighting = Rc::clone(&lighting);
            let zone = last_zone.clone();
            let layout_monitor = layout_monitor.clone();
            let id = surface.connect_layout(move |_, w, h| {
                let Some(win) = weak.upgrade() else { return };
                let geom = layout_monitor.geometry();
                let geometry = (geom.width(), geom.height());
                let (margins, padding, gap) = sizing.get();
                let (x, y) = layer::bar_origin(position, margins, geometry, (w, h));
                lighting.set_screen_geometry(
                    &win,
                    f64::from(geometry.0),
                    f64::from(geometry.1),
                    f64::from(x),
                    f64::from(y),
                );
                let next =
                    compute_exclusive_zone(if vertical { w } else { h }, padding, gap, preview);
                if zone.replace(next) != next {
                    layer::set_exclusive_zone(&win, next);
                }
            });
            *layout_signal.borrow_mut() = Some((surface.downgrade(), id));
        });

        window.present();

        let icon_names = [
            "kanso-bed-symbolic".to_string(),
            "kanso-moon-symbolic".to_string(),
            "kanso-bluetooth-symbolic".to_string(),
            "kanso-ethernet-symbolic".to_string(),
            "kanso-speaker-symbolic".to_string(),
            "kanso-notification-symbolic".to_string(),
            "computer-symbolic".to_string(),
        ];

        self.bars.push(BarWindow {
            monitor: monitor.clone(),
            connector,
            position,
            window,
            swoosh,
            left_pill,
            middle_pill,
            status_pill,
            center_reveal,
            context_pill,
            context_only,
            center_reveal_motion,
            center_stack_motion,
            window_motion,
            launcher_icon,
            workspaces,
            active_workspace_id: Cell::new(None),
            workspace_state: RefCell::new(None),
            center_stack,
            center_width,
            title_label,
            media_art,
            media_label,
            center_state: RefCell::new(None),
            companion_orb,
            tray_box,
            cpu_button,
            cpu_label,
            battery_button,
            power_content,
            battery_icon,
            power_dot,
            power_dot_color,
            battery_label,
            status_buttons: [idle, night, bluetooth, network, volume, notify, mode],
            icon_names: RefCell::new(icon_names),
            clock_button,
            clock_label,
            surface_layout_signal,
            sizing,
            drag_style,
        });
    }

    /// Reconcile bar windows when monitors connect/disconnect without leaving dangling primaries.
    pub fn sync_monitors(
        &mut self,
        app: &gtk4::Application,
        current_monitors: &[gdk4::Monitor],
        callbacks: &BarCallbacks,
    ) -> bool {
        let eligible: Vec<_> = current_monitors.iter().filter_map(|monitor| {
            let connector = monitor.connector().unwrap_or_default();
            (self.preview || self.prefs.shows_on_display(&connector)).then_some((monitor, connector))
        }).collect();

        let mut changed = false;
        self.bars.retain_mut(|bar| {
            let keep = eligible.iter().any(|(monitor, connector)| {
                *monitor == &bar.monitor && connector.as_str() == bar.connector
                    && self.prefs.position_for_display(connector) == bar.position
            });
            if !keep {
                bar.teardown(&self.material);
                changed = true;
            }
            keep
        });
        for (monitor, _) in eligible {
            if !self.bars.iter().any(|bar| &bar.monitor == monitor) {
                self.create_bar(app, monitor, callbacks);
                changed = true;
            }
        }
        self.primary = current_monitors.first().cloned();
        if changed {
            if let Some(snap) = self.last_hypr.clone() {
                self.apply_hypr(&snap);
            }
            let status = self.last_status.clone();
            self.apply_status(&status);
            self.update_clock();
        }
        changed
    }

    /// Apply reloaded theme palette to inlays, swooshes, battery icons, companion orbs, and status icons.
    pub fn apply_theme(&mut self, new_palette: Palette) {
        if self.palette == new_palette {
            return;
        }
        self.palette = new_palette.clone();
        let wallpaper = self
            .paths
            .current_wallpaper
            .exists()
            .then_some(self.paths.current_wallpaper.as_path());
        self.lighting.update(&self.palette, wallpaper);
        self.companion.set_palette(self.palette.clone());

        let launcher_gicon =
            resolve_launcher_icon(&self.prefs, &self.palette, &self.paths.themes_dir);
        let is_dot = self.palette.is_dot();
        for bar in &self.bars {
            bar.drag_style.set(drag_appearance(&self.palette, &self.prefs));
            bar.swoosh.set_theme(&self.palette, &self.prefs, bar.position);
            bar.workspaces.set_crisp_slide(is_dot);
            if let Some(ref cw) = bar.center_width {
                cw.set_crisp_slide(is_dot);
            }
            bar.battery_icon.set_dot_font(is_dot);
            bar.battery_icon.queue_draw();
            bar.companion_orb.widget().queue_draw();
            bar.launcher_icon.set_from_gicon(&launcher_gicon);
            let names = bar.icon_names.borrow().clone();
            let slots = [
                StatusSlot::Idle,
                StatusSlot::Night,
                StatusSlot::Bluetooth,
                StatusSlot::Network,
                StatusSlot::Volume,
                StatusSlot::Notify,
                StatusSlot::Mode,
            ];
            for (slot, name) in slots.into_iter().zip(names.iter()) {
                bar.set_status_icon(slot, name, &self.palette, &self.paths.themes_dir, true);
            }
        }
    }

    /// Apply updated preferences; rebuilds all bar windows on structural changes, updates in place otherwise.
    /// Returns `true` when structural rebuild occurred.
    pub fn apply_preferences(
        &mut self,
        new_prefs: ShellPreferences,
        app: &gtk4::Application,
        monitors: &[gdk4::Monitor],
        callbacks: &BarCallbacks,
    ) -> bool {
        let structural = is_structural_change(&self.prefs, &new_prefs);
        self.prefs = new_prefs;

        if structural {
            self.teardown_all();
        }
        let rebuilt = self.sync_monitors(app, monitors, callbacks);
        if structural {
            return rebuilt;
        }

        let spacing = bar_pill_spacing(self.prefs.pill_padding_h);
        let launcher_gicon =
            resolve_launcher_icon(&self.prefs, &self.palette, &self.paths.themes_dir);
        let mode_size = (f64::from(self.prefs.icon_size) * 1.15).round() as i32;

        for bar in &self.bars {
            let position = bar.position;
            let margins = EdgeMargins::bar(position, &self.prefs.margins, self.preview);
            bar.drag_style.set(drag_appearance(&self.palette, &self.prefs));
            bar.swoosh.set_theme(&self.palette, &self.prefs, bar.position);
            bar.left_pill.set_spacing(spacing);
            bar.middle_pill.set_spacing(spacing);
            bar.status_pill.set_spacing(spacing);

            bar.sizing
                .set((margins, self.prefs.pill_padding, self.prefs.margins.bottom));
            margins.apply(&bar.window);
            let geom = bar.monitor.geometry();
            let (w, h) = (bar.window.width(), bar.window.height());
            let (x, y) =
                layer::bar_origin(position, margins, (geom.width(), geom.height()), (w, h));
            self.lighting.set_screen_geometry(
                &bar.window,
                f64::from(geom.width()),
                f64::from(geom.height()),
                f64::from(x),
                f64::from(y),
            );
            layer::set_exclusive_zone(
                &bar.window,
                compute_exclusive_zone(
                    if position.is_vertical() { w } else { h },
                    self.prefs.pill_padding,
                    self.prefs.margins.bottom,
                    self.preview,
                ),
            );
            bar.cpu_button
                .set_visible(self.prefs.action_layout.is_some() || geom.width() >= COMPACT_MONITOR_WIDTH);

            bar.launcher_icon.set_from_gicon(&launcher_gicon);
            bar.launcher_icon
                .set_pixel_size(self.prefs.launcher_icon_size);
            bar.media_art.set_pixel_size(self.prefs.icon_size + 2);
            bar.power_dot.set_content_width(self.prefs.icon_size);
            bar.power_dot.set_content_height(self.prefs.icon_size);
            for (idx, (_, icon)) in bar.status_buttons.iter().enumerate() {
                let sz = if idx == StatusSlot::Mode as usize {
                    mode_size
                } else {
                    self.prefs.icon_size
                };
                icon.set_pixel_size(sz);
            }
            let has_mode = self.last_status.device_mode.is_some();
            bar.status_button(StatusSlot::Mode)
                .set_visible(has_mode && self.prefs.status_led);
        }
        self.refresh_center_all();
        rebuilt
    }

    pub fn mark_urgent(&mut self, address: &str) {
        let normalized = address.strip_prefix("0x").unwrap_or(address).to_string();
        if !normalized.is_empty() {
            self.urgent_windows.insert(normalized);
        }
    }

    /// Update workspaces, urgent state, center content, and trigger directional `BarSwoosh`.
    pub fn apply_hypr(&mut self, snapshot: &HyprSnapshot) {
        self.last_hypr = Some(snapshot.clone());

        let mapped_addrs: HashSet<String> = snapshot
            .clients
            .iter()
            .map(|c| {
                c.address
                    .strip_prefix("0x")
                    .unwrap_or(&c.address)
                    .to_string()
            })
            .collect();
        self.urgent_windows.retain(|a| mapped_addrs.contains(a));
        if let Some(ref active) = snapshot.active_window {
            let active_addr = active.address.strip_prefix("0x").unwrap_or(&active.address);
            self.urgent_windows.remove(active_addr);
        }

        let mut urgent_ws: Vec<i64> = snapshot
            .clients
            .iter()
            .filter(|c| {
                let addr = c.address.strip_prefix("0x").unwrap_or(&c.address);
                c.urgent || self.urgent_windows.contains(addr)
            })
            .filter_map(|c| (c.workspace.id != 0).then_some(c.workspace.id))
            .collect();
        urgent_ws.sort_unstable();
        urgent_ws.dedup();

        let sole_bar = self.bars.len() == 1;
        for i in 0..self.bars.len() {
            let connector = &self.bars[i].connector;
            let selected = snapshot.monitors.iter()
                .find(|monitor| !monitor.disabled && monitor.name == *connector)
                .map_or(1, |monitor| monitor.active_workspace.id);
            let groups = workspace_groups(snapshot, connector, sole_bar);
            let selected = selected_bar_workspace(snapshot, &groups, selected);
            let ws_state = (groups, selected, urgent_ws.clone());
            let changed = self.bars[i].workspace_state.borrow().as_ref() != Some(&ws_state);
            if changed {
                let prev = self.bars[i].active_workspace_id.get();
                self.bars[i].workspaces.update(&ws_state.0, Some(selected), &urgent_ws);
                *self.bars[i].workspace_state.borrow_mut() = Some(ws_state);
                self.bars[i].active_workspace_id.set(Some(selected));
                if let Some(dir) = workspace_swoosh_direction(prev, selected) {
                    self.bars[i].swoosh.trigger(dir);
                }
            }
            self.update_center_at(i);
        }
    }

    fn update_center_at(&self, index: usize) {
        let Some(bar) = self.bars.get(index) else {
            return;
        };
        if bar.center_reveal.parent().is_none() {
            return;
        }
        let hypr_mon = self
            .last_hypr
            .as_ref()
            .and_then(|h| h.monitors.iter().find(|m| m.name == bar.connector));
        let active_win = self
            .last_hypr
            .as_ref()
            .and_then(|h| h.active_window.as_ref());
        let active_mon_focused = self
            .last_hypr
            .as_ref()
            .and_then(|h| h.monitors.iter().find(|m| m.focused));

        let media_ref = self.last_status.media.as_ref();
        let (artist, title) = media_ref
            .map(|m| (Some(m.artist.as_str()), Some(m.title.as_str())))
            .unwrap_or((None, None));
        let inputs = CenterInputs {
            active_monitor: active_win
                .map(|w| w.monitor)
                .or_else(|| active_mon_focused.map(|m| m.id)),
            active_workspace: active_win.map(|w| w.workspace.id).filter(|&id| id != 0),
            active_title: active_win.map(|w| w.title.as_str()),
            monitor_id: hypr_mon.map(|m| m.id),
            monitor_workspace: hypr_mon.map(|m| m.active_workspace.id),
            media_playing: media_ref.is_some_and(|m| m.status.eq_ignore_ascii_case("playing")),
            media_artist: artist,
            media_title: title,
        };
        let (kind, text) = center_content(&inputs);
        let art_str = if kind == "media" {
            self.last_status
                .media_art_path
                .as_ref()
                .map(|p| p.to_string_lossy().into_owned())
                .unwrap_or_default()
        } else {
            String::new()
        };
        let companion_enabled = self.companion.is_enabled();
        let next_state = (
            kind.to_string(),
            text.clone(),
            art_str.clone(),
            companion_enabled,
        );
        if bar.center_state.borrow().as_ref() == Some(&next_state) {
            return;
        }
        *bar.center_state.borrow_mut() = Some(next_state);

        if companion_enabled {
            bar.context_pill.add_css_class("companion-enabled");
        } else {
            bar.context_pill.remove_css_class("companion-enabled");
        }
        let vertical = bar.position.is_vertical();
        let eff_pad_h = if bar.context_only && !vertical && self.prefs.layout != "continuous" && !companion_enabled {
            self.prefs.pill_padding_h
        } else {
            0
        };
        bar.center_stack.set_margin_start(eff_pad_h);
        bar.center_stack.set_margin_end(eff_pad_h);
        if let Some(width) = &bar.center_width {
            width.set_horizontal_padding(eff_pad_h);
        }

        let has_content = !kind.is_empty();
        if kind == "media" {
            bar.media_label.set_label(&text);
            if let Some(art_path) = self
                .last_status
                .media_art_path
                .as_ref()
                .filter(|p| p.is_file())
            {
                let gicon = gio::FileIcon::new(&gio::File::for_path(art_path));
                bar.media_art.set_from_gicon(&gicon);
            } else {
                bar.media_art.set_icon_name(Some("kanso-media-symbolic"));
            }
            bar.center_stack.set_visible_child_name("media");
            bar.center_stack.set_visible(true);
            if let Some(width) = &bar.center_width {
                width.set_visible(true);
            }
            bar.center_reveal.set_visible(true);
            bar.center_reveal.set_reveal_child(true);
        } else if kind == "title" {
            bar.title_label.set_label(&text);
            bar.center_stack.set_visible_child_name("title");
            bar.center_stack.set_visible(true);
            if let Some(width) = &bar.center_width {
                width.set_visible(true);
            }
            bar.center_reveal.set_visible(true);
            bar.center_reveal.set_reveal_child(true);
        } else {
            bar.title_label.set_label("");
            bar.media_label.set_label("");
            bar.center_stack.set_visible_child_name("empty");
            bar.center_stack.set_visible(true);
            if companion_enabled {
                bar.center_reveal.set_visible(true);
                if bar.context_only { bar.context_pill.set_opacity(1.0); }
                bar.center_reveal.set_reveal_child(true);
            }
        }

        if let Some(width) = &bar.center_width {
            width.retarget_content(has_content, None);
        } else {
            bar.center_stack.set_visible(has_content);
            bar.center_reveal.set_visible(has_content || companion_enabled);
            if bar.context_only { bar.context_pill.set_opacity(1.0); }
            bar.center_reveal
                .set_reveal_child(has_content || companion_enabled);
        }
    }

    /// Attach the live StatusNotifierItem watcher service and sync all bar windows.
    pub fn set_tray_service(&mut self, service: Option<Rc<TrayService>>) {
        self.tray_service = service;
        self.refresh_tray_all();
    }

    /// Apply updated StatusNotifierItem items to every monitor's bar window.
    pub fn apply_tray(&mut self, items: Vec<TrayItem>) {
        self.tray_items = items;
        self.refresh_tray_all();
    }

    fn refresh_tray_all(&self) {
        let icon_size = self.prefs.icon_size;
        let svc = self.tray_service.as_ref();
        for bar in &self.bars {
            populate_tray_box(&bar.tray_box, &self.tray_items, icon_size, svc);
        }
    }

    /// Force-refresh every monitor's center pill content and padding state.
    pub fn refresh_center_all(&self) {
        for i in 0..self.bars.len() {
            *self.bars[i].center_state.borrow_mut() = None;
            self.update_center_at(i);
        }
    }

    /// Apply periodic/event-driven status snapshot to every bar window.
    pub fn apply_status(&mut self, status: &BarStatusSnapshot) {
        self.last_status = status.clone();
        let cpu_text = format_cpu_label(status.temperature, status.cpu_percent);
        let (net_icon, net_desc) = network_state(&status.network_raw, status.airplane == Some(true));
        let vol_muted = !status.volume_raw.is_empty() && status.volume_raw.contains("MUTED");
        let vol_tooltip = if status.volume_raw.is_empty() {
            "Sound unavailable"
        } else {
            &status.volume_raw
        };

        for i in 0..self.bars.len() {
            if self.bars[i].cpu_label.label().as_str() != cpu_text {
                self.bars[i].cpu_label.set_label(&cpu_text);
            }
            self.update_center_at(i);

            let bar = &self.bars[i];
            let has_bat = !status.batteries.is_empty();
            bar.power_content.set_visible_child_name(if has_bat { "battery" } else { "profile" });
            let profile = power_profile_label(&status.power_profile);
            let desc = if has_bat {
                let battery = crate::state::status::battery_state(&status.batteries);
                let pct_label = format!("{}%", battery.capacity);
                if bar.battery_label.label().as_str() != pct_label {
                    bar.battery_label.set_label(&pct_label);
                }
                bar.battery_icon.update(&status.batteries, &status.power_profile);
                let charge = if status.batteries.iter().any(|b| b.status.eq_ignore_ascii_case("charging")) {
                    "Charging"
                } else {
                    "Not charging"
                };
                format!("Power: {charge} · {profile}")
            } else {
                let color = power_profile_color(&status.power_profile);
                if bar.power_dot_color.replace(color) != color {
                    bar.power_dot.queue_draw();
                }
                format!("Power: {profile}")
            };
            if bar.battery_button.tooltip_text().as_deref() != Some(&desc) {
                bar.battery_button.set_tooltip_text(Some(&desc));
                bar.battery_button
                    .update_property(&[gtk4::accessible::Property::Label(&desc)]);
            }

            BarWindow::set_tooltip(bar.status_button(StatusSlot::Network), &net_desc);
            bar.set_status_icon(
                StatusSlot::Network,
                net_icon,
                &self.palette,
                &self.paths.themes_dir,
                false,
            );
            bar.status_buttons[StatusSlot::Network as usize]
                .1
                .set_pixel_size(self.prefs.icon_size);

            BarWindow::set_tooltip(bar.status_button(StatusSlot::Volume), vol_tooltip);
            bar.set_status_icon(
                StatusSlot::Volume,
                if vol_muted {
                    "kanso-speaker-muted-symbolic"
                } else {
                    "kanso-speaker-symbolic"
                },
                &self.palette,
                &self.paths.themes_dir,
                false,
            );

            let mode_btn = bar.status_button(StatusSlot::Mode);
            mode_btn.set_visible(status.device_mode.is_some() && self.prefs.status_led);
            if let Some(ref mode) = status.device_mode {
                bar.set_status_icon(
                    StatusSlot::Mode,
                    &mode.icon_name,
                    &self.palette,
                    &self.paths.themes_dir,
                    false,
                );
                BarWindow::set_tooltip(
                    mode_btn,
                    &format!("{} · middle-click: hide LED", mode.tooltip),
                );
            }
        }
        self.apply_night_light_state(status.night_enabled);
        self.apply_keep_awake_state(status.awake);
    }

    /// Immediately update the Night Light bar button icon and tooltip across all monitors.
    pub fn apply_night_light_state(&mut self, night_enabled: bool) {
        if !self.night_supported {
            self.last_status.night_enabled = false;
            for bar in &self.bars {
                bar.status_button(StatusSlot::Night).set_visible(false);
            }
            return;
        }
        self.last_status.night_enabled = night_enabled;
        if night_enabled {
            self.night_unavailable = None;
        }
        let icon = if night_enabled {
            "kanso-moon-symbolic"
        } else {
            "kanso-sun-symbolic"
        };
        let tooltip = night_light_tooltip(night_enabled, self.night_unavailable.as_deref());
        for bar in &self.bars {
            bar.set_status_icon(
                StatusSlot::Night,
                icon,
                &self.palette,
                &self.paths.themes_dir,
                false,
            );
            BarWindow::set_tooltip(bar.status_button(StatusSlot::Night), tooltip);
        }
    }

    /// Surface an honest tooltip on the Night Light button when `hyprsunset` is unavailable.
    /// Persists across subsequent status refreshes until Night Light succeeds.
    pub fn set_night_light_unavailable(&mut self, message: &str) {
        self.night_unavailable = Some(message.to_owned());
        for bar in &self.bars {
            BarWindow::set_tooltip(bar.status_button(StatusSlot::Night), message);
        }
    }

    /// Clear any persisted Night Light unavailable tooltip after the backend responds again.
    pub fn clear_night_light_unavailable(&mut self) {
        self.night_unavailable = None;
    }

    /// Immediately update the Keep Awake bar button icon, style class, and tooltip across all monitors.
    pub fn apply_keep_awake_state(&mut self, awake: bool) {
        self.last_status.awake = awake;
        let icon = if awake {
            "kanso-awake-symbolic"
        } else {
            "kanso-bed-symbolic"
        };
        let tooltip = if awake {
            "Click to disable keep awake"
        } else {
            "Click to enable keep awake"
        };
        for bar in &self.bars {
            bar.set_status_icon(
                StatusSlot::Idle,
                icon,
                &self.palette,
                &self.paths.themes_dir,
                false,
            );
            bar.status_buttons[StatusSlot::Idle as usize]
                .1
                .set_pixel_size(self.prefs.icon_size);
            if awake {
                bar.status_button(StatusSlot::Idle).add_css_class("awake");
            } else {
                bar.status_button(StatusSlot::Idle)
                    .remove_css_class("awake");
            }
            BarWindow::set_tooltip(bar.status_button(StatusSlot::Idle), tooltip);
        }
    }

    pub fn update_notifications(&self, history_len: usize, dnd: bool) {
        let icon = if dnd {
            "notifications-disabled-symbolic"
        } else {
            "kanso-notification-symbolic"
        };
        let tooltip = format!("{history_len} notifications");
        for bar in &self.bars {
            bar.set_status_icon(
                StatusSlot::Notify,
                icon,
                &self.palette,
                &self.paths.themes_dir,
                false,
            );
            BarWindow::set_tooltip(bar.status_button(StatusSlot::Notify), &tooltip);
        }
    }

    pub fn update_clock(&self) {
        if let Ok(now) = glib::DateTime::now_local() {
            let hm = now
                .format("%H:%M")
                .map(|s| s.to_string())
                .unwrap_or_default();
            let date_tip = now
                .format("%A, %d %B %Y")
                .map(|s| s.to_string())
                .unwrap_or_default();
            let vertical_time = hm.replace(':', "\n");
            for bar in &self.bars {
                let display_time = if bar.position.is_vertical() { &vertical_time } else { &hm };
                if bar.clock_label.label().as_str() != display_time.as_str() {
                    bar.clock_label.set_label(display_time);
                    bar.clock_button
                        .update_property(&[gtk4::accessible::Property::Label(&hm)]);
                }
                BarWindow::set_tooltip(&bar.clock_button, &date_tip);
            }
        }
    }

    /// Return current active window `(class, title)` from the last Hyprland snapshot.
    pub fn active_window_pair(&self) -> Option<(String, String)> {
        self.last_hypr
            .as_ref()
            .and_then(|h| h.active_window.as_ref())
            .map(|w| (w.class.clone(), w.title.clone()))
    }

    /// Build a JSON inspection payload mirroring `glass_shell.py::inspect()`.
    pub fn inspect_json(
        &self,
        feedback_visible: bool,
        feedback_surfaces: usize,
        popups: &PopupManager,
        notif_server: Option<&NotificationServer>,
        toasts: &ToastManager,
        error: &str,
    ) -> String {
        let (dnd, notif_count) = notif_server
            .map(|s| {
                let (d, _, hist) = s.snapshot();
                (Some(d), Some(hist.len()))
            })
            .unwrap_or((None, None));
        let p_stats = popups.inspect_surface_classes();
        let active_title = self
            .last_hypr
            .as_ref()
            .and_then(|h| h.active_window.as_ref())
            .map(|w| w.title.as_str())
            .unwrap_or("");

        serde_json::json!({
            "preview": self.preview,
            "monitors": self.bars.len(),
            "position": self.prefs.position.as_str(),
            "display_positions": self.bars.iter()
                .map(|bar| (bar.connector.as_str(), bar.position.as_str()))
                .collect::<std::collections::BTreeMap<_, _>>(),
            "workspace_groups": self.bars.iter()
                .filter_map(|bar| bar.workspace_state.borrow().as_ref()
                    .map(|(groups, _, _)| (bar.connector.as_str(), groups.clone())))
                .collect::<std::collections::BTreeMap<_, _>>(),
            "layout": self.prefs.layout,
            "actions": self.prefs.bar_actions(),
            "power_profile": self.last_status.power_profile,
            "windows": self.bars.len() + p_stats.windows + toasts.visible_count(),
            "feedback": {
                "visible": feedback_visible,
                "surfaces": feedback_surfaces,
            },
            "glass_surfaces": p_stats.live,
            "preparing_surfaces": p_stats.pending,
            "dark_ink_surfaces": p_stats.dark_ink,
            "light_ink_surfaces": p_stats.light_ink,
            "notifications": notif_count,
            "dnd": dnd,
            "popups": toasts.visible_count(),
            "active_title": active_title,
            "error": error,
        })
        .to_string()
    }

    pub fn teardown_all(&mut self) {
        for mut bar in self.bars.drain(..) {
            bar.teardown(&self.material);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exclusive_zone_respects_preview_and_padding_floor() {
        assert_eq!(compute_exclusive_zone(52, 7, 14, true), -1);
        // Min floor: max(0, 44, 30 + 14) + 14 = 58
        assert_eq!(compute_exclusive_zone(0, 7, 14, false), 58);
        // Large measured height dominates: max(60, 44, 44) + 14 = 74
        assert_eq!(compute_exclusive_zone(60, 7, 14, false), 74);
        // Large pill padding increases floor: max(40, 44, 30 + 20) + 10 = 60
        assert_eq!(compute_exclusive_zone(40, 10, 10, false), 60);
    }

    #[test]
    fn compact_cpu_and_spacing_helpers_match_python_contract() {
        assert_eq!(COMPACT_MONITOR_WIDTH, 1100);
        assert_eq!(bar_pill_spacing(14), 5);
        assert_eq!(bar_pill_spacing(4), 4);
        assert_eq!(format_cpu_label(Some(54.7), Some(22)), "55°");
        assert_eq!(format_cpu_label(None, Some(22)), "22%");
        assert_eq!(format_cpu_label(None, None), "CPU");
    }

    #[test]
    fn companion_slot_spacing_hands_back_gradually_to_zero() {
        // Full spacing at and above the full width, zero at zero width.
        assert_eq!(companion_slot_spacing(228.0, 9), 9);
        assert_eq!(companion_slot_spacing(9.0, 9), 9);
        assert_eq!(companion_slot_spacing(0.0, 9), 0);
        assert_eq!(companion_slot_spacing(-3.0, 9), 0);
        assert_eq!(companion_slot_spacing(f64::NAN, 9), 0);
        assert_eq!(companion_slot_spacing(100.0, 0), 0);
        assert_eq!(companion_slot_spacing(100.0, -2), 0);
        // Closing from any width reaches zero spacing exactly at zero width,
        // monotonically and without a multi-pixel step between adjacent samples.
        let mut prev = companion_slot_spacing(0.0, 9);
        let mut width = 0.25;
        while width <= 228.0 {
            let spacing = companion_slot_spacing(width, 9);
            assert!(spacing >= prev, "spacing must not shrink as width grows");
            assert!(spacing - prev <= 1, "spacing must not step at width {width}");
            prev = spacing;
            width += 0.25;
        }
        assert_eq!(prev, 9);
    }

    #[test]
    fn workspace_swoosh_direction_detects_sign_only_on_change() {
        assert_eq!(workspace_swoosh_direction(None, 2), None);
        assert_eq!(workspace_swoosh_direction(Some(2), 2), None);
        assert_eq!(workspace_swoosh_direction(Some(1), 3), Some(1));
        assert_eq!(workspace_swoosh_direction(Some(4), 2), Some(-1));
    }

    #[test]
    fn night_light_tooltip_preserves_unavailable_message_until_enabled() {
        let msg = "Night light unavailable";
        assert_eq!(night_light_tooltip(false, None), "Enable night light");
        assert_eq!(night_light_tooltip(false, Some(msg)), msg);
        assert_eq!(night_light_tooltip(true, Some(msg)), "Disable night light");
        assert_eq!(night_light_tooltip(true, None), "Disable night light");
    }
}
