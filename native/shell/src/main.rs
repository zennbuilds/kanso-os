//! Entry point and service lifecycle for the `kanso-shell` Wayland desktop shell.

use std::cell::{Cell, RefCell};
use std::collections::HashMap;
use std::env;
use std::ffi::c_void;
use std::os::raw::{c_int, c_uint};
use std::path::Path;
use std::process::ExitCode;
use std::rc::{Rc, Weak};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};

use gdk4::prelude::*;
use glib::SourceId;
use gtk4::CssProvider;
use gtk4::prelude::*;
use gtk4_layer_shell::KeyboardMode;

use kanso_shell::config::css::{shell_css, static_base_css};
use kanso_shell::config::preferences::{APP_ID, BarPosition, ShellPreferences};
use kanso_shell::config::theme::{Palette, register_icon_search_path};
use kanso_shell::config::typography::{register_global as register_theme_fonts, typography_css};
use kanso_shell::platform::hyprland::{HyprEventListener, HyprSnapshot, HyprlandClient};
use kanso_shell::platform::launch;
use kanso_shell::platform::layer::PREVIEW_TOP_OFFSET;
use kanso_shell::platform::material::MaterialClient;
use kanso_shell::platform::paths::RepoPaths;
use kanso_shell::state::controls::{
    AirplaneState, CpuActivity, NetworkState, SoundState, airplane_mode, airplane_state, parse_nm_devices,
    read_network_cached_passive, read_sound,
    set_bar_position, spawn_control, toggle_status_led,
};
use kanso_shell::state::media::{MediaSnapshot, cached_art, snapshot as media_snapshot, subscribe_mpris, unsubscribe_mpris};
use kanso_shell::state::keyboard_backlight::KeyboardBacklights;
use kanso_shell::state::night_light;
use kanso_shell::state::notifications::NotificationServer;
use kanso_shell::state::tray::TrayService;
use kanso_shell::state::status::{
    CpuTimes, batteries, cpu_temperature, is_external_monitor_name, read_cpu_percent,
    read_device_mode, read_network_raw, read_volume_raw,
};
use kanso_shell::state::keep_awake;
use kanso_shell::ui::bar::{BarCallbacks, BarManager, BarStatusSnapshot, OpenControlsCallback};
use kanso_shell::ui::companion::{CompanionController, CompanionHooks};
use kanso_shell::ui::controls::{ControlKind, ControlsCallbacks, ControlsInit, ControlsPanel};
use kanso_shell::ui::feedback::{
    FeedbackCommand, FeedbackController, FeedbackPayload, StandaloneFeedbackMode,
    run_standalone_feedback,
};
use kanso_shell::state::screenshot::{CaptureAction, CaptureMode, ScreenshotRequest};
use kanso_shell::ui::popup::PopupManager;
use kanso_shell::ui::screenshot::{ScreenshotController, run_screenshot_standalone};
use kanso_shell::ui::toast::{SyncCallback, ToastManager, wire_notification_callbacks};

const PRIORITY_BASE: u32 = gtk4::STYLE_PROVIDER_PRIORITY_APPLICATION; // 600
const PRIORITY_TYPOGRAPHY: u32 = gtk4::STYLE_PROVIDER_PRIORITY_APPLICATION + 1; // 601
const PRIORITY_THEME: u32 = gtk4::STYLE_PROVIDER_PRIORITY_APPLICATION + 2; // 602
const FILE_MONITOR_DEBOUNCE_MS: u64 = 120;

static NEXT_RUNTIME_ID: AtomicU64 = AtomicU64::new(1);

thread_local! {
    static ACTIVE_RUNTIME: RefCell<Option<(u64, Weak<ShellRuntime>)>> =
        const { RefCell::new(None) };
}

fn current_runtime_token() -> u64 {
    ACTIVE_RUNTIME.with(|slot| slot.borrow().as_ref().map(|(id, _)| *id).unwrap_or(0))
}

fn with_active_runtime(token: u64, f: impl FnOnce(&Rc<ShellRuntime>)) {
    let rt = ACTIVE_RUNTIME.with(|slot| {
        let borrowed = slot.borrow();
        let (id, weak) = borrowed.as_ref()?;
        if *id == token {
            weak.upgrade()
        } else {
            None
        }
    });
    if let Some(rt) = rt {
        f(&rt);
    }
}

unsafe extern "C" {
    fn g_unix_signal_add_full(
        priority: c_int,
        signum: c_int,
        function: unsafe extern "C" fn(*mut c_void) -> c_int,
        user_data: *mut c_void,
        notify: Option<unsafe extern "C" fn(*mut c_void)>,
    ) -> c_uint;
}

#[derive(Debug, Clone, PartialEq, Eq)]
enum CliMode {
    RunShell {
        preview: bool,
        notifications: bool,
    },
    FeedbackPayload(String),
    FeedbackCommand(String),
    FeedbackDemo,
    TaskManager,
    TaskManagerDumpJson,
    WindowSwitcher,
    Screenshot(ScreenshotRequest),
    Help,
    Version,
}

fn parse_cli_args(args: &[String]) -> Result<CliMode, String> {
    let mut preview = true;
    let mut notifications = false;
    let mut feedback_json: Option<String> = None;
    let mut feedback_cmd_json: Option<String> = None;
    let mut feedback_demo = false;
    let mut task_manager = false;
    let mut task_manager_dump = false;
    let mut window_switcher = false;

    let mut i = 1;
    while i < args.len() {
        if args[i] == "--screenshot" {
            let rest: Vec<String> = args[i + 1..].to_vec();
            let request = kanso_shell::state::screenshot::parse_request(&rest)
                .map_err(|err| err.to_string())?;
            return Ok(CliMode::Screenshot(request));
        }
        match args[i].as_str() {
            "--help" | "-h" => return Ok(CliMode::Help),
            "--version" | "-V" => return Ok(CliMode::Version),
            "--reserve-space" => preview = false,
            "--notifications" => notifications = true,
            "--feedback-demo" => feedback_demo = true,
            "--task-manager" => task_manager = true,
            "--task-manager-dump-json" => task_manager_dump = true,
            "--window-switcher" => window_switcher = true,
            "--feedback" => {
                i += 1;
                let Some(val) = args.get(i) else {
                    return Err("--feedback requires a JSON payload argument".to_string());
                };
                feedback_json = Some(val.clone());
            }
            "--feedback-command" => {
                i += 1;
                let Some(val) = args.get(i) else {
                    return Err("--feedback-command requires a JSON command argument".to_string());
                };
                feedback_cmd_json = Some(val.clone());
            }
            other => {
                if let Some(val) = other.strip_prefix("--feedback=") {
                    feedback_json = Some(val.to_string());
                } else if let Some(val) = other.strip_prefix("--feedback-command=") {
                    feedback_cmd_json = Some(val.to_string());
                } else {
                    return Err(format!("Unknown argument: {other}"));
                }
            }
        }
        i += 1;
    }

    let standalone_count = usize::from(feedback_json.is_some())
        + usize::from(feedback_cmd_json.is_some())
        + usize::from(feedback_demo)
        + usize::from(task_manager)
        + usize::from(task_manager_dump)
        + usize::from(window_switcher);
    if standalone_count > 1 {
        return Err(
            "Choose only one standalone mode."
                .to_string(),
        );
    }
    if let Some(raw) = feedback_json {
        return Ok(CliMode::FeedbackPayload(raw));
    }
    if let Some(raw) = feedback_cmd_json {
        return Ok(CliMode::FeedbackCommand(raw));
    }
    if feedback_demo {
        return Ok(CliMode::FeedbackDemo);
    }
    if task_manager {
        return Ok(CliMode::TaskManager);
    }
    if task_manager_dump {
        return Ok(CliMode::TaskManagerDumpJson);
    }
    if window_switcher {
        return Ok(CliMode::WindowSwitcher);
    }

    Ok(CliMode::RunShell {
        preview,
        notifications,
    })
}

fn print_help(prog: &str) {
    println!(
        "Usage: {prog} [OPTIONS]\n\n\
         Options:\n  \
           --reserve-space           Reserve exclusive bar top-edge area\n  \
           --notifications           Claim org.freedesktop.Notifications\n  \
           --feedback <JSON>         Show a feedback OSD payload\n  \
           --feedback-command <JSON> Execute a feedback hardware command\n  \
           --feedback-demo           Run the standalone feedback OSD demo\n  \
           --task-manager            Launch the standalone GUI Task Manager\n  \
           --task-manager-dump-json  Print live Task Manager telemetry JSON\n  \
           --window-switcher         Run the resident Wayland switcher\n  \
           --screenshot [region|monitor] [copy|capture|annotate|stdout] [--delay SECS]\n  \
                                Take a native screenshot (dispatches to the running shell)\n  \
           -h, --help                Show this help message\n  \
           -V, --version             Show version"
    );
}

#[derive(Default)]
struct WarmControlCache {
    sound: Option<SoundState>,
    network: Option<NetworkState>,
    media: Option<MediaSnapshot>,
    cpu: Option<CpuActivity>,
}

struct ShellRuntime {
    app: gtk4::Application,
    _app_hold: gio::ApplicationHoldGuard,
    paths: RepoPaths,
    own_notifications: bool,
    hypr: Option<HyprlandClient>,
    bars: Rc<RefCell<BarManager>>,
    popups: PopupManager,
    toasts: ToastManager,
    feedback: Rc<FeedbackController>,
    companion: Rc<CompanionController>,
    screenshot: ScreenshotController,
    notif_server: Rc<RefCell<Option<Rc<NotificationServer>>>>,
    tray_service: Rc<RefCell<Option<Rc<TrayService>>>>,
    warm_cache: Rc<RefCell<WarmControlCache>>,
    warming_sound: Cell<bool>,
    warming_network: Cell<bool>,
    base_css: CssProvider,
    typo_css: CssProvider,
    theme_css: CssProvider,
    css_registered: Cell<bool>,
    stopping: Cell<bool>,
    refreshing_status: Cell<bool>,
    status_pending: Cell<bool>,
    refreshing_hypr: Cell<bool>,
    hypr_pending: Cell<bool>,
    cpu_times: Arc<Mutex<Option<CpuTimes>>>,
    timers: RefCell<Vec<SourceId>>,
    unix_signal_sources: RefCell<Vec<u32>>,
    file_monitors: RefCell<Vec<gio::FileMonitor>>,
    debounce_timers: RefCell<HashMap<&'static str, SourceId>>,
    hypr_listener: RefCell<Option<HyprEventListener>>,
    mpris_subs: RefCell<Vec<gio::SignalSubscription>>,
    radio_subs: RefCell<Vec<gio::SignalSubscription>>,
    last_airplane: Cell<Option<bool>>,
    airplane_key_busy: Cell<bool>,
    airplane_generation: Cell<u64>,
    keyboard_backlight_task: RefCell<Option<glib::JoinHandle<()>>>,
    monitors_signal: RefCell<Option<(gdk4::gio::ListModel, glib::SignalHandlerId)>>,
    active_control_seq: Cell<u64>,
    active_control: Rc<RefCell<Option<(u64, ControlsPanel)>>>,
    error_message: Rc<RefCell<Option<String>>>,
}

impl ShellRuntime {
    fn register_css_once(&self, display: &gdk4::Display) {
        if self.css_registered.get() {
            return;
        }
        self.base_css.load_from_string(static_base_css());
        gtk4::style_context_add_provider_for_display(display, &self.base_css, PRIORITY_BASE);
        gtk4::style_context_add_provider_for_display(display, &self.typo_css, PRIORITY_TYPOGRAPHY);
        gtk4::style_context_add_provider_for_display(display, &self.theme_css, PRIORITY_THEME);
        self.css_registered.set(true);
    }

    fn apply_css_strings(&self, palette: &Palette, prefs: &ShellPreferences) {
        register_theme_fonts(
            palette,
            &self.paths.themes_dir,
            Some(&self.paths.user_themes_dir),
        );
        self.typo_css.load_from_string(&typography_css(
            palette,
            &self.paths.themes_dir,
            Some(&self.paths.user_themes_dir),
        ));
        self.theme_css.load_from_string(&shell_css(
            palette,
            prefs,
            &self.paths.themes_dir,
            Some(&self.paths.user_themes_dir),
        ));
    }

    fn reload_theme(self: &Rc<Self>) {
        let palette = Palette::load_from_path(&self.paths.palette_file);
        if self.bars.borrow().palette == palette {
            return;
        }
        self.feedback.set_palette(palette.clone());
        self.companion.set_palette(palette.clone());
        self.screenshot.set_palette(palette.clone());
        self.bars.borrow_mut().apply_theme(palette);
        // Palette changes can change which bar material the theme selects.
        self.reload_preferences_and_css(true);
    }

    fn reload_preferences(self: &Rc<Self>) {
        self.reload_preferences_and_css(false);
    }

    fn reload_preferences_and_css(self: &Rc<Self>, theme_changed: bool) {
        let (old_prefs, palette) = {
            let bars = self.bars.borrow();
            (bars.prefs.clone(), bars.palette.clone())
        };
        let new_prefs = ShellPreferences::read_or_default(&self.paths.preferences_file)
            .with_theme(&palette.theme);
        if old_prefs == new_prefs && !theme_changed {
            self.companion.refresh();
            return;
        }
        if kanso_shell::config::preferences::is_structural_change(&old_prefs, &new_prefs)
            || old_prefs.display_positions != new_prefs.display_positions
            || old_prefs.show_on_all_displays != new_prefs.show_on_all_displays
            || old_prefs.visible_displays != new_prefs.visible_displays
        {
            self.popups.close_all(true);
        }
        self.apply_css_strings(&palette, &new_prefs);
        self.popups.update_visuals(new_prefs.clone(), palette.clone());
        self.toasts.update_visuals(new_prefs.clone(), palette);

        let callbacks = self.bar_callbacks();
        let rebuilt = self.bars.borrow_mut().apply_preferences(
            new_prefs, &self.app, &self.current_monitors(), &callbacks,
        );
        self.companion.refresh();
        if rebuilt {
            self.trigger_hypr_refresh();
            self.trigger_status_refresh();
            self.sync_notification_indicator();
        }
    }

    fn current_monitors(&self) -> Vec<gdk4::Monitor> {
        self.monitors_signal.borrow().as_ref()
            .map(|(model, _)| collect_monitors(model))
            .unwrap_or_default()
    }

    fn sync_bar_monitors(self: &Rc<Self>) {
        if self.stopping.get() {
            return;
        }
        let current = self.current_monitors();
        let primary = current.first().cloned();
        let callbacks = self.bar_callbacks();
        if self.bars.borrow_mut().sync_monitors(&self.app, &current, &callbacks) {
            self.sync_notification_indicator();
        }
        self.popups.set_primary_monitor(primary.clone());
        self.toasts.set_primary_monitor(primary);
    }

    fn bar_callbacks(self: &Rc<Self>) -> BarCallbacks {
        let paths_launch = self.paths.clone();
        let rt_launch = Rc::downgrade(self);
        let on_launch_app_launcher: Rc<dyn Fn()> = Rc::new(move || {
            let paths = paths_launch.clone();
            let rt_err = rt_launch.clone();
            spawn_control(
                move || launch::launch_script(&paths, "app_launcher.sh", &[]),
                move |res| {
                    if let Err(e) = res
                        && let Some(rt) = rt_err.upgrade()
                    {
                        rt.report_error(&e.to_string());
                    }
                },
            );
        });

        let rt_token = current_runtime_token();
        let on_launch_module: Rc<dyn Fn(Vec<String>)> = Rc::new(move |argv: Vec<String>| {
            launch::launch_async(argv, None, move |res| {
                if let Err(e) = res {
                    let msg = e.to_string();
                    glib::MainContext::default().invoke(move || {
                        with_active_runtime(rt_token, |rt| rt.report_error(&msg));
                    });
                }
            });
        });

        let hypr_ws = self.hypr.clone();
        let rt_ws = Rc::downgrade(self);
        let on_focus_workspace: Rc<dyn Fn(String, i64)> = Rc::new(move |conn: String, ws: i64| {
            let Some(client) = hypr_ws.clone() else {
                return;
            };
            let rt_err = rt_ws.clone();
            spawn_control(
                move || {
                    let mut expr = String::new();
                    if !conn.is_empty()
                        && let Ok(c) = kanso_shell::platform::hyprland::dispatcher_call(
                            "focus",
                            Some(&serde_json::json!({ "monitor": conn })),
                        )
                    {
                        expr.push_str(&format!("hl.dispatch({c}); "));
                    }
                    if let Ok(w) = kanso_shell::platform::hyprland::dispatcher_call(
                        "focus",
                        Some(&serde_json::json!({ "workspace": ws })),
                    ) {
                        expr.push_str(&format!("hl.dispatch({w})"));
                    }
                    if expr.is_empty() {
                        Ok(String::new())
                    } else {
                        client.eval(&expr)
                    }
                },
                move |res| {
                    if let Err(e) = res
                        && let Some(rt) = rt_err.upgrade()
                    {
                        rt.report_error(&e.to_string());
                    }
                },
            );
        });

        let rt_ctrl = Rc::downgrade(self);
        let on_open_controls: OpenControlsCallback =
            Rc::new(move |kind, monitor, anchor| {
                if let Some(rt) = rt_ctrl.upgrade() {
                    rt.open_control_popup(kind, monitor, anchor);
                }
            });

        let rt_notif = Rc::downgrade(self);
        let on_open_notifications: Rc<dyn Fn(Option<gdk4::Monitor>, Option<gtk4::Widget>)> =
            Rc::new(move |monitor, anchor| {
                if let Some(rt) = rt_notif.upgrade() {
                    rt.open_notifications_popup(monitor, anchor);
                }
            });

        let rt_cal = Rc::downgrade(self);
        let on_open_calendar: Rc<dyn Fn(Option<gdk4::Monitor>, Option<gtk4::Widget>)> =
            Rc::new(move |monitor, anchor| {
                if let Some(rt) = rt_cal.upgrade() {
                    rt.popups
                        .open_calendar(monitor.as_ref(), anchor.as_ref());
                }
            });

        let rt_idle = Rc::downgrade(self);
        let scripts_idle = self.paths.scripts_dir.clone();
        let on_toggle_idle: Rc<dyn Fn()> = Rc::new(move || {
            let rt_done = rt_idle.clone();
            keep_awake::toggle_async(scripts_idle.clone(), move |awake| {
                if let Some(rt) = rt_done.upgrade() {
                    rt.bars.borrow_mut().apply_keep_awake_state(awake);
                }
            });
        });

        let rt_night = Rc::downgrade(self);
        let scripts_night = self.paths.scripts_dir.clone();
        let on_toggle_night: Rc<dyn Fn()> = Rc::new(move || {
            let rt_done = rt_night.clone();
            night_light::toggle_async(scripts_night.clone(), move |status| {
                if let Some(rt) = rt_done.upgrade() {
                    if status.available {
                        let mut bars = rt.bars.borrow_mut();
                        bars.clear_night_light_unavailable();
                        bars.apply_night_light_state(status.enabled);
                    } else {
                        let msg = "Night light unavailable (hyprsunset did not start or is unsupported on this display).";
                        rt.report_error(msg);
                        let mut bars = rt.bars.borrow_mut();
                        bars.apply_night_light_state(false);
                        bars.set_night_light_unavailable(msg);
                    }
                }
            });
        });

        let fb_scroll = Rc::clone(&self.feedback);
        let on_scroll_volume: Rc<dyn Fn(f64)> = Rc::new(move |dy: f64| {
            let action = if dy > 0.0 { "down" } else { "up" };
            let _ = fb_scroll.request_action(FeedbackCommand {
                device: "output".to_string(),
                action: action.to_string(),
                limit: true,
                steps: 1,
            });
        });

        let rt_led = Rc::downgrade(self);
        let on_toggle_status_led: Rc<dyn Fn()> = Rc::new(move || {
            let Some(rt) = rt_led.upgrade() else {
                return;
            };
            let current = rt.bars.borrow().prefs.status_led;
            let rt_done = Rc::downgrade(&rt);
            spawn_control(
                move || toggle_status_led(current),
                move |res| {
                    if let Some(rt) = rt_done.upgrade() {
                        match res {
                            Ok(_) => rt.reload_preferences(),
                            Err(e) => rt.report_error(&e.to_string()),
                        }
                    }
                },
            );
        });

        let rt_position = Rc::downgrade(self);
        let on_move_bar: Rc<dyn Fn(String, BarPosition)> = Rc::new(move |connector, position| {
            let Some(rt) = rt_position.upgrade() else {
                return;
            };
            if rt.bars.borrow().preview {
                glib::idle_add_local_once(move || {
                    let mut prefs = rt.bars.borrow().prefs.clone();
                    prefs.display_positions.insert(connector, position);
                    rt.popups.close_all(true);
                    let callbacks = rt.bar_callbacks();
                    rt.popups
                        .update_visuals(prefs.clone(), rt.bars.borrow().palette.clone());
                    rt.bars
                        .borrow_mut()
                        .apply_preferences(prefs, &rt.app, &rt.current_monitors(), &callbacks);
                });
                return;
            }
            let done = Rc::downgrade(&rt);
            spawn_control(
                move || set_bar_position(&connector, position),
                move |result| {
                    if let Some(rt) = done.upgrade() {
                        match result {
                            Ok(()) => rt.reload_preferences(),
                            Err(error) => rt.report_error(&error.to_string()),
                        }
                    }
                },
            );
        });

        BarCallbacks {
            on_launch_app_launcher,
            on_launch_module,
            on_focus_workspace,
            on_open_controls,
            on_open_notifications,
            on_open_calendar,
            on_toggle_idle,
            on_toggle_night,
            on_scroll_volume,
            on_toggle_status_led,
            on_move_bar,
        }
    }

    fn open_control_popup(
        self: &Rc<Self>,
        kind: ControlKind,
        monitor: Option<gdk4::Monitor>,
        anchor: Option<gtk4::Widget>,
    ) {
        let (style, palette, last_media) = {
            let bars = self.bars.borrow();
            (
                bars.prefs.style.clone(),
                bars.palette.clone(),
                bars.last_status.media.clone(),
            )
        };
        let cache = self.warm_cache.borrow();
        let init = ControlsInit {
            style,
            palette,
            sound: if kind == ControlKind::Sound {
                cache.sound.clone()
            } else {
                None
            },
            network: if kind == ControlKind::Network {
                cache.network.clone()
            } else {
                None
            },
            media: if kind == ControlKind::Media {
                last_media.or_else(|| cache.media.clone())
            } else {
                None
            },
            cpu: if kind == ControlKind::Cpu {
                cache.cpu.clone()
            } else {
                None
            },

        };
        drop(cache);

        let rt_refresh = Rc::downgrade(self);
        let rt_airplane = Rc::downgrade(self);
        let rt_tm = Rc::downgrade(self);
        let paths_tm = self.paths.clone();
        let cache_sound = Rc::clone(&self.warm_cache);
        let cache_network = Rc::clone(&self.warm_cache);
        let panel_seq = self.active_control_seq.get().wrapping_add(1);
        self.active_control_seq.set(panel_seq);
        let active_slot = Rc::clone(&self.active_control);
        let popups_ready = self.popups.clone();
        let popups_tm = self.popups.clone();
        let mon_for_panel = monitor.clone();

        self.popups.popup(
            kind.layer_namespace(),
            monitor.as_ref(),
            anchor.as_ref(),
            360,
            Some(KeyboardMode::Exclusive),
            move |ctx| {
                let win_ready = ctx.window.downgrade();
                let popups_ready = popups_ready.clone();
                let win_tm = ctx.window.downgrade();
                let popups_tm = popups_tm.clone();
                let paths_tm = paths_tm.clone();
                let rt_tm = rt_tm.clone();
                let callbacks = ControlsCallbacks {
                    on_refresh_status: Some(Rc::new(move || {
                        if let Some(rt) = rt_refresh.upgrade() {
                            rt.trigger_status_refresh();
                        }
                    })),
                    on_airplane_feedback: Some(Rc::new(move |state: AirplaneState| {
                        if state.changed == Some(false)
                            && let Some(rt) = rt_airplane.upgrade()
                        {
                            rt.last_airplane.set(state.available.then_some(state.enabled));
                            rt.feedback.show(&FeedbackPayload {
                                kind: "airplane".to_string(),
                                available: state.available,
                                enabled: Some(state.enabled),
                                changed: state.changed,
                                ..Default::default()
                            });
                        }
                    })),
                    on_panel_changed: None,
                    on_ready: Some(Rc::new(move || {
                        if let Some(w) = win_ready.upgrade() {
                            popups_ready.mark_window_ready(&w);
                        }
                    })),
                    on_sound_cached: Some(Rc::new(move |sound: &SoundState| {
                        cache_sound.borrow_mut().sound = Some(sound.clone());
                    })),
                    on_network_cached: Some(Rc::new(move |network: &NetworkState| {
                        cache_network.borrow_mut().network = Some(network.clone());
                    })),
                    on_open_task_manager: Some(Rc::new(move || {
                        if let Some(w) = win_tm.upgrade() {
                            popups_tm.destroy_surface(&w, false);
                        }
                        let paths = paths_tm.clone();
                        let rt_err = rt_tm.clone();
                        spawn_control(
                            move || launch::launch_script(&paths, "task_manager.sh", &[]),
                            move |res| {
                                if let Err(e) = res
                                    && let Some(rt) = rt_err.upgrade()
                                {
                                    rt.report_error(&e.to_string());
                                }
                            },
                        );
                    })),
                };

                let panel = ControlsPanel::new(kind, mon_for_panel.clone(), init, callbacks);
                panel.set_max_body_height(ctx.max_panel_height());
                ctx.card.append(panel.widget());
                if !panel.is_ready() {
                    ctx.defer_present();
                }

                *active_slot.borrow_mut() = Some((panel_seq, panel.clone()));
                let active_close = Rc::clone(&active_slot);
                let panel_close = panel.clone();
                ctx.set_on_close(move || {
                    panel_close.close();
                    let matches = active_close
                        .borrow()
                        .as_ref()
                        .is_some_and(|(seq, _)| *seq == panel_seq);
                    if matches {
                        *active_close.borrow_mut() = None;
                    }
                });
                let panel_reload = panel;
                let rt_reload = Rc::downgrade(self);
                ctx.set_on_reload(move || {
                    if let Some(rt) = rt_reload.upgrade() {
                        panel_reload.set_palette(rt.bars.borrow().palette.clone());
                    }
                    panel_reload.refresh();
                });
            },
        );
    }

    fn open_notifications_popup(
        self: &Rc<Self>,
        monitor: Option<gdk4::Monitor>,
        anchor: Option<gtk4::Widget>,
    ) {
        let srv = self.notif_server.borrow().clone();
        let sync = self.make_sync_notifications_cb();
        self.popups.open_notification_center(
            monitor.as_ref(),
            anchor.as_ref(),
            srv.as_ref(),
            Some(sync),
        );
    }

    fn make_sync_notifications_cb(self: &Rc<Self>) -> SyncCallback {
        let rt_weak = Rc::downgrade(self);
        Rc::new(move || {
            if let Some(rt) = rt_weak.upgrade() {
                rt.sync_notification_indicator();
            }
        })
    }

    fn sync_notification_indicator(&self) {
        if let Some(srv) = self.notif_server.borrow().as_ref() {
            let (dnd, _, hist) = srv.snapshot();
            self.bars.borrow().update_notifications(hist.len(), dnd);
        }
    }

    fn trigger_hypr_refresh(self: &Rc<Self>) {
        if self.stopping.get() {
            return;
        }
        let Some(client) = self.hypr.clone() else {
            return;
        };
        if self.refreshing_hypr.get() {
            self.hypr_pending.set(true);
            return;
        }
        self.refreshing_hypr.set(true);

        let rt_weak = Rc::downgrade(self);
        spawn_control(
            move || client.snapshot(),
            move |res| {
                let Some(rt) = rt_weak.upgrade() else {
                    return;
                };
                rt.refreshing_hypr.set(false);
                if rt.stopping.get() {
                    return;
                }
                match res {
                    Ok(snap) => {
                        rt.sync_bar_monitors();
                        rt.apply_hypr_snapshot(&snap);
                    }
                    Err(e) => rt.report_error(&e.to_string()),
                }
                if rt.hypr_pending.replace(false) {
                    rt.trigger_hypr_refresh();
                }
            },
        );
    }

    fn apply_hypr_snapshot(&self, snap: &HyprSnapshot) {
        self.popups.set_cached_monitors(snap.monitors.clone());
        self.bars.borrow_mut().apply_hypr(snap);
    }

    fn trigger_status_refresh(self: &Rc<Self>) {
        if self.stopping.get() {
            return;
        }
        if self.refreshing_status.get() {
            self.status_pending.set(true);
            return;
        }
        self.refreshing_status.set(true);

        let cpu_times_arc = Arc::clone(&self.cpu_times);
        let airplane_generation = self.airplane_generation.get();
        let ext_monitor_active = self
            .bars
            .borrow()
            .last_hypr
            .as_ref()
            .is_some_and(|h| {
                h.monitors
                    .iter()
                    .any(|m| !m.disabled && is_external_monitor_name(&m.name))
            });

        let rt_weak = Rc::downgrade(self);
        spawn_control(
            move || {
                let volume_raw = read_volume_raw();
                let network_raw = read_network_raw();
                let airplane = airplane_state(Some(&parse_nm_devices(&network_raw)))
                    .ok()
                    .and_then(|state| state.available.then_some(state.enabled));
                let media = media_snapshot(None, false);
                let media_art_path = media
                    .as_ref()
                    .filter(|m| m.status.eq_ignore_ascii_case("playing") && !m.art_url.is_empty())
                    .and_then(|m| cached_art(&m.art_url));
                let night_enabled = night_light::status().enabled;
                let temperature = cpu_temperature();
                let bats = batteries();
                let power_profile =
                    kanso_shell::state::controls::read_active_power_profile().unwrap_or_default();
                let awake = keep_awake::status();
                let cpu_percent = {
                    let mut guard = cpu_times_arc.lock().ok();
                    guard.as_mut().and_then(|slot| read_cpu_percent(slot))
                };
                let device_mode = if bats.is_empty() {
                    None
                } else {
                    read_device_mode(ext_monitor_active)
                };

                BarStatusSnapshot {
                    volume_raw,
                    network_raw,
                    airplane,
                    media,
                    media_art_path,
                    night_enabled,
                    temperature,
                    cpu_percent,
                    batteries: bats,
                    power_profile,
                    awake,
                    device_mode,
                }
            },
            move |mut snap| {
                let Some(rt) = rt_weak.upgrade() else {
                    return;
                };
                rt.refreshing_status.set(false);
                if rt.stopping.get() {
                    return;
                }
                if let Some(ref media) = snap.media
                    && !media.player.is_empty()
                {
                    rt.warm_cache.borrow_mut().media = Some(media.clone());
                }
                if let Some(ref mut cpu) = rt.warm_cache.borrow_mut().cpu {
                    cpu.cpu_percent = snap.cpu_percent;
                }
                if rt.airplane_key_busy.get() || rt.airplane_generation.get() != airplane_generation {
                    snap.airplane = rt.last_airplane.get();
                } else {
                    rt.update_airplane_feedback(snap.airplane);
                }
                rt.bars.borrow_mut().apply_status(&snap);
                if rt.status_pending.replace(false) {
                    rt.trigger_status_refresh();
                }
            },
        );
    }

    fn warm_caches(self: &Rc<Self>) {
        if self.stopping.get() {
            return;
        }
        if !self.warming_sound.replace(true) {
            let rt_weak = Rc::downgrade(self);
            spawn_control(
                move || read_sound().ok(),
                move |res| {
                    if let Some(rt) = rt_weak.upgrade() {
                        rt.warming_sound.set(false);
                        if !rt.stopping.get()
                            && let Some(sound) = res
                        {
                            rt.warm_cache.borrow_mut().sound = Some(sound);
                        }
                    }
                },
            );
        }
        if !self.warming_network.replace(true) {
            let rt_weak = Rc::downgrade(self);
            spawn_control(
                move || read_network_cached_passive().ok(),
                move |res| {
                    if let Some(rt) = rt_weak.upgrade() {
                        rt.warming_network.set(false);
                        if !rt.stopping.get()
                            && let Some(network) = res
                        {
                            rt.warm_cache.borrow_mut().network = Some(network);
                        }
                    }
                },
            );
        }
    }

    fn report_error(&self, message: &str) {
        let mut current = self.error_message.borrow_mut();
        if current.as_deref() != Some(message) {
            eprintln!("{message}");
            *current = Some(message.to_owned());
        }
    }

    fn schedule_debounced_reload(self: &Rc<Self>, kind: &'static str) {
        if let Some(prev) = self.debounce_timers.borrow_mut().remove(kind) {
            prev.remove();
        }
        let rt_weak = Rc::downgrade(self);
        let id = glib::timeout_add_local_once(
            std::time::Duration::from_millis(FILE_MONITOR_DEBOUNCE_MS),
            move || {
                let Some(rt) = rt_weak.upgrade() else {
                    return;
                };
                rt.debounce_timers.borrow_mut().remove(kind);
                if rt.stopping.get() {
                    return;
                }
                match kind {
                    "palette" => rt.reload_theme(),
                    "prefs" => rt.reload_preferences(),
                    _ => {}
                }
            },
        );
        self.debounce_timers.borrow_mut().insert(kind, id);
    }

    fn start_file_monitors(self: &Rc<Self>) {
        self.watch_path(&self.paths.palette_file, "palette");
        self.watch_path(&self.paths.preferences_file, "prefs");
    }

    fn watch_path(self: &Rc<Self>, path: &Path, kind: &'static str) {
        let Some(parent) = path.parent() else { return };
        if !parent.exists() {
            let _ = std::fs::create_dir_all(parent);
        }
        let file = gio::File::for_path(path);
        let directory = gio::File::for_path(parent);
        let Ok(monitor) = directory.monitor_directory(gio::FileMonitorFlags::WATCH_MOVES, gio::Cancellable::NONE)
        else {
            return;
        };
        let rt_weak = Rc::downgrade(self);
        monitor.connect_changed(move |_, source, destination, event| {
            use gio::FileMonitorEvent;
            // Preferences and palettes are written with an atomic rename.
            if (source.equal(&file) || destination.is_some_and(|path| path.equal(&file)))
                && matches!(event, FileMonitorEvent::ChangesDoneHint | FileMonitorEvent::Created
                    | FileMonitorEvent::Renamed | FileMonitorEvent::MovedIn | FileMonitorEvent::Changed)
                && let Some(rt) = rt_weak.upgrade()
            {
                rt.schedule_debounced_reload(kind);
            }
        });
        self.file_monitors.borrow_mut().push(monitor);
    }

    fn start_hypr_listener(self: &Rc<Self>) {
        let Some(client) = self.hypr.clone() else {
            return;
        };
        let rt_token = current_runtime_token();
        if let Ok(listener) = HyprEventListener::start_raw(client, move |batch| {
            let urgents = batch.urgent_addresses.clone();
            let refresh = batch.refresh_needed;
            glib::MainContext::default().invoke(move || {
                with_active_runtime(rt_token, |rt| {
                    if rt.stopping.get() {
                        return;
                    }
                    if !urgents.is_empty() {
                        let mut bars = rt.bars.borrow_mut();
                        for addr in &urgents {
                            bars.mark_urgent(addr);
                        }
                    }
                    if refresh {
                        rt.trigger_hypr_refresh();
                    }
                });
            });
        }) {
            *self.hypr_listener.borrow_mut() = Some(listener);
        }
    }

    fn start_mpris_listener(self: &Rc<Self>, conn: &gio::DBusConnection) {
        let rt_weak = Rc::downgrade(self);
        let subs = subscribe_mpris(conn, move || {
            let Some(rt) = rt_weak.upgrade() else {
                return;
            };
            if rt.stopping.get() {
                return;
            }
            rt.trigger_status_refresh();
            if let Some((_, panel)) = rt.active_control.borrow().as_ref() {
                panel.reload_media();
            }
        });
        *self.mpris_subs.borrow_mut() = subs;
    }

    fn update_airplane_feedback(&self, airplane: Option<bool>) {
        let previous = self.last_airplane.replace(airplane);
        if previous == airplane {
            return;
        }
        let mut cache = self.warm_cache.borrow_mut();
        if cache.network.as_ref().is_some_and(|network| {
            network.airplane.available.then_some(network.airplane.enabled) != airplane
        }) {
            cache.network = None;
        }
        drop(cache);
        if let Some((_, panel)) = self.active_control.borrow().as_ref() {
            panel.reload_network_if_idle();
        }
        if previous.is_some() && let Some(enabled) = airplane {
            self.feedback.show(&FeedbackPayload {
                kind: "airplane".to_string(),
                available: true,
                enabled: Some(enabled),
                ..Default::default()
            });
        }
    }

    fn toggle_airplane_from_key(self: &Rc<Self>) {
        if self.stopping.get() || self.airplane_key_busy.replace(true) {
            return;
        }
        self.airplane_generation.set(self.airplane_generation.get().wrapping_add(1));
        let previous = self.last_airplane.get();
        let weak = Rc::downgrade(self);
        spawn_control(
            move || {
                // The kernel may handle the same input event before we can read the radios.
                let enabled = match previous {
                    Some(enabled) => enabled,
                    None => airplane_state(None)?.enabled,
                };
                airplane_mode(!enabled)
            },
            move |result| {
                let Some(rt) = weak.upgrade() else {
                    return;
                };
                rt.airplane_key_busy.set(false);
                if rt.stopping.get() {
                    return;
                }
                let mut feedback = FeedbackPayload {
                    kind: "airplane".to_owned(),
                    ..Default::default()
                };
                match result {
                    Ok(state) => {
                        rt.last_airplane.set(state.available.then_some(state.enabled));
                        feedback.available = state.available;
                        feedback.enabled = Some(state.enabled);
                        feedback.changed = state.changed;
                    }
                    Err(err) => eprintln!("Airplane key: {err}"),
                }
                rt.warm_cache.borrow_mut().network = None;
                if let Some((_, panel)) = rt.active_control.borrow().as_ref() {
                    panel.reload_network_if_idle();
                }
                rt.feedback.show(&feedback);
                rt.trigger_status_refresh();
            },
        );
    }

    fn start_radio_listener(self: &Rc<Self>, conn: &gio::DBusConnection) {
        for (service, path, interface, properties) in [
            (
                "org.freedesktop.NetworkManager",
                Some("/org/freedesktop/NetworkManager"),
                "org.freedesktop.NetworkManager",
                &[
                    "WirelessEnabled",
                    "WirelessHardwareEnabled",
                    "WwanEnabled",
                    "WwanHardwareEnabled",
                    "RadioFlags",
                ][..],
            ),
            (
                "org.bluez",
                None,
                "org.bluez.Adapter1",
                &["Powered", "PowerState"][..],
            ),
        ] {
            let weak = Rc::downgrade(self);
            let subscription = conn.subscribe_to_signal(
                Some(service),
                Some("org.freedesktop.DBus.Properties"),
                Some("PropertiesChanged"),
                path,
                Some(interface),
                gio::DBusSignalFlags::NONE,
                move |signal| {
                    if let Some((_, changed, invalidated)) =
                        signal.parameters.get::<(String, HashMap<String, glib::Variant>, Vec<String>)>()
                        && properties.iter().any(|key| {
                            changed.contains_key(*key) || invalidated.iter().any(|name| name == key)
                        })
                        && let Some(rt) = weak.upgrade()
                    {
                        rt.trigger_status_refresh();
                    }
                },
            );
            self.radio_subs.borrow_mut().push(subscription);
        }
    }

    fn start_keyboard_backlight_monitor(self: &Rc<Self>) {
        let weak = Rc::downgrade(self);
        let task = glib::spawn_future_local(async move {
            let mut previous = KeyboardBacklights::default();
            loop {
                let sample = gio::spawn_blocking(|| {
                    KeyboardBacklights::read(Path::new("/sys/class/leds"))
                })
                .await;
                let Some(rt) = weak.upgrade() else { break };
                if let Ok(current) = sample
                    && let Some(level) = previous.update(current)
                {
                    rt.feedback.show(&FeedbackPayload {
                        kind: "keyboard-backlight".to_string(),
                        available: true,
                        value: Some(level),
                        ..Default::default()
                    });
                }
                drop(rt);
                glib::timeout_future(std::time::Duration::from_millis(400)).await;
            }
        });
        *self.keyboard_backlight_task.borrow_mut() = Some(task);
    }

    fn shutdown(&self) {
        if self.stopping.replace(true) {
            return;
        }
        ACTIVE_RUNTIME.with(|slot| {
            *slot.borrow_mut() = None;
        });
        if let Some(mut listener) = self.hypr_listener.borrow_mut().take() {
            listener.stop();
        }
        let subs = std::mem::take(&mut *self.mpris_subs.borrow_mut());
        unsubscribe_mpris(subs);
        self.radio_subs.borrow_mut().clear();
        if let Some(task) = self.keyboard_backlight_task.borrow_mut().take() {
            task.abort();
        }
        if let Some((model, sig_id)) = self.monitors_signal.borrow_mut().take() {
            model.disconnect(sig_id);
        }
        for (_, id) in self.debounce_timers.borrow_mut().drain() {
            id.remove();
        }
        for monitor in self.file_monitors.borrow_mut().drain(..) {
            monitor.cancel();
        }
        for id in self.timers.borrow_mut().drain(..) {
            id.remove();
        }
        for raw_id in self.unix_signal_sources.borrow_mut().drain(..) {
            unsafe {
                glib::ffi::g_source_remove(raw_id);
            }
        }
        if let Some((_, panel)) = self.active_control.borrow_mut().take() {
            panel.close();
        }
        self.companion.close();
        self.feedback.close();
        self.toasts.release();
        self.popups.shutdown();
        self.bars.borrow_mut().teardown_all();
        if let Some(srv_rc) = self.notif_server.borrow_mut().take()
            && let Ok(mut srv) = Rc::try_unwrap(srv_rc)
        {
            srv.release();
        }
        if let Some(tray_rc) = self.tray_service.borrow_mut().take() {
            tray_rc.release();
        }
    }
}

fn collect_monitors(model: &gdk4::gio::ListModel) -> Vec<gdk4::Monitor> {
    (0..model.n_items())
        .filter_map(|i| model.item(i)?.downcast::<gdk4::Monitor>().ok())
        .collect()
}

unsafe extern "C" fn on_unix_signal_quit(user_data: *mut c_void) -> c_int {
    if !user_data.is_null() {
        let app_weak = unsafe { &*(user_data as *const glib::WeakRef<gtk4::Application>) };
        if let Some(app) = app_weak.upgrade() {
            app.quit();
        }
    }
    glib::ffi::GFALSE
}

unsafe extern "C" fn free_unix_signal_data(user_data: *mut c_void) {
    if !user_data.is_null() {
        drop(unsafe { Box::from_raw(user_data as *mut glib::WeakRef<gtk4::Application>) });
    }
}

fn install_unix_signal_handlers(app: &gtk4::Application) -> Vec<u32> {
    let mut ids = Vec::with_capacity(2);
    for signum in [libc::SIGINT, libc::SIGTERM] {
        let boxed = Box::new(app.downgrade());
        let raw = unsafe {
            g_unix_signal_add_full(
                0,
                signum,
                on_unix_signal_quit,
                Box::into_raw(boxed).cast::<c_void>(),
                Some(free_unix_signal_data),
            )
        };
        if raw != 0 {
            ids.push(raw);
        }
    }
    ids
}

fn register_app_actions(app: &gtk4::Application, runtime_slot: &Rc<RefCell<Option<Rc<ShellRuntime>>>>) {
    let feedback_action = gio::SimpleAction::new("feedback", Some(glib::VariantTy::STRING));
    let rt_fb = Rc::clone(runtime_slot);
    feedback_action.connect_activate(move |_, param| {
        let Some(raw) = param.and_then(|v| v.str()) else {
            return;
        };
        match FeedbackPayload::from_json(raw) {
            Ok(payload) => {
                if let Some(rt) = rt_fb.borrow().as_ref() {
                    rt.feedback.show(&payload);
                }
            }
            Err(err) => eprintln!("Ignoring invalid shell feedback: {err}"),
        }
    });
    app.add_action(&feedback_action);

    let cmd_action = gio::SimpleAction::new("feedback-command", Some(glib::VariantTy::STRING));
    let rt_cmd = Rc::clone(runtime_slot);
    cmd_action.connect_activate(move |_, param| {
        let Some(raw) = param.and_then(|v| v.str()) else {
            return;
        };
        match serde_json::from_str::<FeedbackCommand>(raw) {
            Ok(cmd) => {
                if let Some(rt) = rt_cmd.borrow().as_ref()
                    && let Err(err) = rt.feedback.request_action(cmd)
                {
                    eprintln!("Ignoring invalid shell feedback command: {err}");
                }
            }
            Err(err) => eprintln!("Ignoring invalid shell feedback command: {err}"),
        }
    });
    app.add_action(&cmd_action);

    let airplane_action = gio::SimpleAction::new("toggle-airplane", None);
    let rt_airplane = Rc::clone(runtime_slot);
    airplane_action.connect_activate(move |_, _| {
        if let Some(rt) = rt_airplane.borrow().as_ref() {
            rt.toggle_airplane_from_key();
        }
    });
    app.add_action(&airplane_action);

    let refresh_theme_action = gio::SimpleAction::new("refresh-theme", None);
    let rt_theme = Rc::clone(runtime_slot);
    refresh_theme_action.connect_activate(move |_, _| {
        if let Some(rt) = rt_theme.borrow().as_ref() {
            rt.reload_theme();
        }
    });
    app.add_action(&refresh_theme_action);

    let reload_prefs_action = gio::SimpleAction::new("reload-preferences", None);
    let rt_prefs = Rc::clone(runtime_slot);
    reload_prefs_action.connect_activate(move |_, _| {
        if let Some(rt) = rt_prefs.borrow().as_ref() {
            rt.reload_preferences();
        }
    });
    app.add_action(&reload_prefs_action);

    for (name, voice) in [("companion", false), ("companion-voice", true)] {
        let action = gio::SimpleAction::new(name, None);
        let rt_comp = Rc::clone(runtime_slot);
        action.connect_activate(move |_, _| {
            if let Some(rt) = rt_comp.borrow().as_ref() {
                let primary = rt.bars.borrow().primary.clone();
                rt.companion.open(primary, None, true, voice, true);
            }
        });
        app.add_action(&action);
    }

    let refresh_comp_action = gio::SimpleAction::new("refresh-companion", None);
    let rt_comp_ref = Rc::clone(runtime_slot);
    refresh_comp_action.connect_activate(move |_, _| {
        if let Some(rt) = rt_comp_ref.borrow().as_ref() {
            rt.companion.refresh();
        }
    });
    app.add_action(&refresh_comp_action);

    // Native screenshot actions: `screenshot` is the no-parameter region-copy
    // preset (Print hotkey); `screenshot-request` is parameterised with a
    // JSON request string; the other two presets serve Super/Shift+Print.
    let screenshot_preset = gio::SimpleAction::new("screenshot", None);
    let rt_shot_preset = Rc::clone(runtime_slot);
    screenshot_preset.connect_activate(move |_, _| {
        if let Some(rt) = rt_shot_preset.borrow().as_ref() {
            rt.screenshot.start(ScreenshotRequest::default());
        }
    });
    app.add_action(&screenshot_preset);

    let screenshot_action =
        gio::SimpleAction::new("screenshot-request", Some(glib::VariantTy::STRING));
    let rt_shot = Rc::clone(runtime_slot);
    screenshot_action.connect_activate(move |_, param| {
        let Some(raw) = param.and_then(|v| v.str()) else {
            return;
        };
        match ScreenshotRequest::from_json(raw) {
            Ok(request) => {
                if let Some(rt) = rt_shot.borrow().as_ref() {
                    rt.screenshot.start(request);
                }
            }
            Err(err) => eprintln!("Ignoring invalid screenshot request: {err}"),
        }
    });
    app.add_action(&screenshot_action);

    for (name, request) in [
        (
            "screenshot-monitor",
            ScreenshotRequest {
                mode: CaptureMode::Monitor,
                action: CaptureAction::Capture,
                delay_secs: 0,
            },
        ),
        (
            "screenshot-annotate",
            ScreenshotRequest {
                mode: CaptureMode::Region,
                action: CaptureAction::Annotate,
                delay_secs: 0,
            },
        ),
    ] {
        let action = gio::SimpleAction::new(name, None);
        let rt_preset = Rc::clone(runtime_slot);
        action.connect_activate(move |_, _| {
            if let Some(rt) = rt_preset.borrow().as_ref() {
                rt.screenshot.start(request.clone());
            }
        });
        app.add_action(&action);
    }
}

fn run_shell_daemon(prog: String, preview: bool, notifications: bool) -> ExitCode {
    let app = gtk4::Application::builder()
        .application_id(APP_ID)
        .flags(gio::ApplicationFlags::empty())
        .build();

    let runtime_slot: Rc<RefCell<Option<Rc<ShellRuntime>>>> = Rc::new(RefCell::new(None));
    let exit_error: Rc<Cell<bool>> = Rc::new(Cell::new(false));
    register_app_actions(&app, &runtime_slot);

    let rt_act = Rc::clone(&runtime_slot);
    let err_act = Rc::clone(&exit_error);
    app.connect_activate(move |gtk_app| {
        if rt_act.borrow().is_some() {
            return;
        }
        if !gtk4_layer_shell::is_supported() {
            eprintln!("A Wayland compositor with layer-shell support is required.");
            err_act.set(true);
            gtk_app.quit();
            return;
        }

        let Some(display) = gdk4::Display::default() else {
            eprintln!("No active Wayland display available.");
            err_act.set(true);
            gtk_app.quit();
            return;
        };

        if let Some(settings) = gtk4::Settings::default() {
            settings.set_gtk_hint_font_metrics(true);
            settings.set_gtk_error_bell(false);
        }

        let paths = RepoPaths::resolve();
        register_icon_search_path(&display, &paths.assets_icons_dir);

        let palette = Palette::load_from_path(&paths.palette_file);
        let prefs = ShellPreferences::read_or_default(&paths.preferences_file).with_theme(&palette.theme);
        let hypr = Some(HyprlandClient::from_env(&paths.runtime_dir)).filter(|c| c.is_configured());
        let material = Rc::new(MaterialClient::new(paths.native_material_build_dir.clone()));

        let monitor_model = display.monitors();
        let initial_monitors = collect_monitors(&monitor_model);
        let primary = initial_monitors.first().cloned();

        let popups = PopupManager::new(
            gtk_app,
            primary.clone(),
            prefs.clone(),
            palette.clone(),
            preview,
            Rc::clone(&material),
            hypr.clone(),
        );

        let bars_cell: Rc<RefCell<Option<Rc<RefCell<BarManager>>>>> = Rc::new(RefCell::new(None));
        let bars_for_refresh = Rc::clone(&bars_cell);
        let bars_for_win = Rc::clone(&bars_cell);
        let bars_for_margin = Rc::clone(&bars_cell);

        let companion = Rc::new(CompanionController::new(
            paths.clone(),
            Some(gtk_app.clone()),
            palette.clone(),
            CompanionHooks {
                on_refresh: Some(Box::new(move || {
                    if let Some(bm) = bars_for_refresh.borrow().as_ref() {
                        bm.borrow().refresh_center_all();
                    }
                })),
                active_window: Some(Box::new(move || {
                    bars_for_win
                        .borrow()
                        .as_ref()
                        .and_then(|bm| bm.borrow().active_window_pair())
                })),
                popup_top_margin: Some(Box::new(move |mon| {
                    let top_margin = bars_for_margin
                        .borrow()
                        .as_ref()
                        .map(|bm| bm.borrow().prefs.margins.top + 42)
                        .unwrap_or(52);
                    let mon_h = mon.map(|m| m.geometry().height()).unwrap_or(900);
                    let panel_h = (mon_h - top_margin - if preview { PREVIEW_TOP_OFFSET } else { 0 } - 88)
                        .max(160);
                    (top_margin, preview, panel_h)
                })),
                popup_manager: Some(popups.clone()),
            },
        ));

        let bar_manager = Rc::new(RefCell::new(BarManager::new(
            primary.clone(),
            prefs.clone(),
            palette.clone(),
            paths.clone(),
            preview,
            Rc::clone(&material),
            hypr.clone(),
            Rc::clone(&companion),
        )));
        *bars_cell.borrow_mut() = Some(Rc::clone(&bar_manager));

        let toasts = ToastManager::new(
            gtk_app,
            primary,
            prefs.clone(),
            palette.clone(),
            preview,
            Rc::clone(&material),
            hypr.clone(),
        );
        let feedback = Rc::new(FeedbackController::new(
            Some(gtk_app.clone()),
            palette.clone(),
        ));
        let screenshot = ScreenshotController::new(
            paths.clone(),
            palette.clone(),
            prefs.style.clone(),
            prefs.translucent,
            hypr.clone(),
            Some(Rc::clone(&material)),
            Some(gtk_app.clone()),
        );

        let runtime = Rc::new(ShellRuntime {
            app: gtk_app.clone(),
            _app_hold: gtk_app.hold(),
            paths: paths.clone(),
            own_notifications: notifications,
            hypr,
            bars: bar_manager,
            popups,
            toasts,
            feedback,
            companion,
            screenshot,
            notif_server: Rc::new(RefCell::new(None)),
            tray_service: Rc::new(RefCell::new(None)),
            warm_cache: Rc::new(RefCell::new(WarmControlCache::default())),
            warming_sound: Cell::new(false),
            warming_network: Cell::new(false),
            base_css: CssProvider::new(),
            typo_css: CssProvider::new(),
            theme_css: CssProvider::new(),
            css_registered: Cell::new(false),
            stopping: Cell::new(false),
            refreshing_status: Cell::new(false),
            status_pending: Cell::new(false),
            refreshing_hypr: Cell::new(false),
            hypr_pending: Cell::new(false),
            cpu_times: Arc::new(Mutex::new(None)),
            timers: RefCell::new(Vec::new()),
            unix_signal_sources: RefCell::new(Vec::new()),
            file_monitors: RefCell::new(Vec::new()),
            debounce_timers: RefCell::new(HashMap::new()),
            hypr_listener: RefCell::new(None),
            mpris_subs: RefCell::new(Vec::new()),
            radio_subs: RefCell::new(Vec::new()),
            last_airplane: Cell::new(None),
            airplane_key_busy: Cell::new(false),
            airplane_generation: Cell::new(0),
            keyboard_backlight_task: RefCell::new(None),
            monitors_signal: RefCell::new(None),
            active_control_seq: Cell::new(0),
            active_control: Rc::new(RefCell::new(None)),
            error_message: Rc::new(RefCell::new(None)),
        });

        let rt_token = NEXT_RUNTIME_ID.fetch_add(1, Ordering::Relaxed);
        ACTIVE_RUNTIME.with(|slot| {
            *slot.borrow_mut() = Some((rt_token, Rc::downgrade(&runtime)));
        });

        runtime.register_css_once(&display);
        runtime.apply_css_strings(&palette, &prefs);

        if runtime.own_notifications {
            match gio::bus_get_sync(gio::BusType::Session, gio::Cancellable::NONE) {
                Ok(conn) => {
                    let tray_conn = conn.clone();
                    let rt_tray = Rc::downgrade(&runtime);
                    match TrayService::start(
                        tray_conn,
                        prefs.icon_size,
                        Rc::new(move |items| {
                            if let Some(rt) = rt_tray.upgrade() {
                                rt.bars.borrow_mut().apply_tray(items.to_vec());
                            }
                        }),
                    ) {
                        Ok(tray) => {
                            let tray_rc = Rc::new(tray);
                            *runtime.tray_service.borrow_mut() = Some(Rc::clone(&tray_rc));
                            runtime.bars.borrow_mut().set_tray_service(Some(tray_rc));
                        }
                        Err(err) => {
                            eprintln!("tray watcher unavailable: {err}");
                        }
                    }
                    let duration = prefs.notification_duration;
                    let popups_refresh = runtime.popups.clone();
                    let sync_cb = runtime.make_sync_notifications_cb();
                    let callbacks = wire_notification_callbacks(
                        Rc::clone(&runtime.notif_server),
                        &runtime.toasts,
                        move || popups_refresh.refresh_open_notification_center(),
                        sync_cb,
                    );
                    match NotificationServer::start(conn, duration, callbacks) {
                        Ok(srv) => {
                            let rt_insp = Rc::downgrade(&runtime);
                            let mat_insp = Rc::clone(&material);
                            srv.set_inspect_provider(Rc::new(move || {
                                let mut out = serde_json::Map::new();
                                if let Some(rt) = rt_insp.upgrade() {
                                    let popup_stats = rt.popups.inspect_surface_classes();
                                    let err_ref = rt.error_message.borrow();
                                    let err_str = err_ref.as_deref().unwrap_or("");
                                    let notif_ref = rt.notif_server.borrow();
                                    let bar_json = rt.bars.borrow().inspect_json(
                                        false,
                                        0,
                                        &rt.popups,
                                        notif_ref.as_deref(),
                                        &rt.toasts,
                                        err_str,
                                    );
                                    if let Ok(serde_json::Value::Object(map)) =
                                        serde_json::from_str::<serde_json::Value>(&bar_json)
                                    {
                                        out.extend(map);
                                    }
                                    let (mat_cap, mat_active, mat_closing) = mat_insp.slot_counts();
                                    out.insert(
                                        "popup_surfaces".to_string(),
                                        serde_json::json!({
                                            "windows": popup_stats.windows,
                                            "live": popup_stats.live,
                                            "pending": popup_stats.pending,
                                            "dark_ink": popup_stats.dark_ink,
                                            "light_ink": popup_stats.light_ink,
                                        }),
                                    );
                                    out.insert(
                                        "material".to_string(),
                                        serde_json::json!({
                                            "capacity": mat_cap,
                                            "active": mat_active,
                                            "closing": mat_closing,
                                            "used": mat_active + mat_closing,
                                        }),
                                    );
                                }
                                serde_json::Value::Object(out)
                            }));
                            *runtime.notif_server.borrow_mut() = Some(Rc::new(srv));
                        }
                        Err(err) => {
                            eprintln!("{err}");
                            err_act.set(true);
                            runtime.shutdown();
                            gtk_app.quit();
                            return;
                        }
                    }
                }
                Err(err) => {
                    eprintln!("Failed to connect to session D-Bus for notifications: {err}");
                    err_act.set(true);
                    runtime.shutdown();
                    gtk_app.quit();
                    return;
                }
            }
        }

        let rt_mon = Rc::downgrade(&runtime);
        let mon_sig = monitor_model.connect_items_changed(move |_, _, _, _| {
            if let Some(rt) = rt_mon.upgrade() {
                rt.sync_bar_monitors();
                rt.trigger_hypr_refresh();
            }
        });
        *runtime.monitors_signal.borrow_mut() = Some((monitor_model, mon_sig));

        // Read the current list after subscribing. GDK can finish announcing
        // outputs while the rest of the shell is initializing.
        runtime.sync_bar_monitors();
        runtime.trigger_hypr_refresh();
        runtime.trigger_status_refresh();
        runtime.warm_caches();
        runtime.bars.borrow().update_clock();
        runtime.sync_notification_indicator();

        if let Ok(session_bus) = gio::bus_get_sync(gio::BusType::Session, gio::Cancellable::NONE) {
            runtime.start_mpris_listener(&session_bus);
        }
        if let Ok(system_bus) = gio::bus_get_sync(gio::BusType::System, gio::Cancellable::NONE) {
            runtime.start_radio_listener(&system_bus);
        }
        runtime.start_file_monitors();
        runtime.start_hypr_listener();
        runtime.start_keyboard_backlight_monitor();

        let rt_status_t = Rc::downgrade(&runtime);
        let t_status = glib::timeout_add_seconds_local(8, move || {
            if let Some(rt) = rt_status_t.upgrade() {
                rt.trigger_status_refresh();
                glib::ControlFlow::Continue
            } else {
                glib::ControlFlow::Break
            }
        });
        fn schedule_clock_tick(rt: &Rc<ShellRuntime>) {
            let secs_until_minute = glib::DateTime::now_local()
                .map(|dt| (60 - dt.second()).clamp(1, 60) as u32)
                .unwrap_or(60);
            let rt_weak = Rc::downgrade(rt);
            let id = glib::timeout_add_seconds_local_once(secs_until_minute, move || {
                let Some(rt) = rt_weak.upgrade() else {
                    return;
                };
                rt.debounce_timers.borrow_mut().remove("clock");
                if rt.stopping.get() {
                    return;
                }
                rt.bars.borrow().update_clock();
                schedule_clock_tick(&rt);
            });
            if let Some(prev) = rt.debounce_timers.borrow_mut().insert("clock", id) {
                prev.remove();
            }
        }
        schedule_clock_tick(&runtime);
        let rt_hypr_t = Rc::downgrade(&runtime);
        let t_hypr = glib::timeout_add_seconds_local(15, move || {
            if let Some(rt) = rt_hypr_t.upgrade() {
                rt.trigger_hypr_refresh();
                glib::ControlFlow::Continue
            } else {
                glib::ControlFlow::Break
            }
        });
        let rt_warm_t = Rc::downgrade(&runtime);
        let t_warm = glib::timeout_add_seconds_local(45, move || {
            if let Some(rt) = rt_warm_t.upgrade() {
                rt.warm_caches();
                glib::ControlFlow::Continue
            } else {
                glib::ControlFlow::Break
            }
        });
        *runtime.timers.borrow_mut() = vec![t_status, t_hypr, t_warm];
        *runtime.unix_signal_sources.borrow_mut() = install_unix_signal_handlers(gtk_app);

        *rt_act.borrow_mut() = Some(runtime);
    });

    let rt_shut = Rc::clone(&runtime_slot);
    app.connect_shutdown(move |_| {
        if let Some(rt) = rt_shut.borrow_mut().take() {
            rt.shutdown();
        }
    });

    let gtk_code = app.run_with_args(&[prog]);
    let failed = gtk_code != glib::ExitCode::SUCCESS || exit_error.get();
    if failed {
        ExitCode::FAILURE
    } else {
        ExitCode::SUCCESS
    }
}

fn main() -> ExitCode {
    let args: Vec<String> = env::args().collect();
    let prog = args
        .first()
        .cloned()
        .unwrap_or_else(|| "kanso-shell".to_string());

    let mode = match parse_cli_args(&args) {
        Ok(m) => m,
        Err(err) => {
            eprintln!("{err}");
            return ExitCode::from(2);
        }
    };

    match mode {
        CliMode::Help => {
            print_help(&prog);
            ExitCode::SUCCESS
        }
        CliMode::Version => {
            println!("kanso-shell {}", env!("CARGO_PKG_VERSION"));
            ExitCode::SUCCESS
        }
        CliMode::FeedbackPayload(raw) => {
            let paths = RepoPaths::resolve();
            let palette = Palette::load_from_path(&paths.palette_file);
            let Ok(payload) = FeedbackPayload::from_json(&raw) else {
                eprintln!("Invalid --feedback JSON payload");
                return ExitCode::from(2);
            };
            let code = run_standalone_feedback(StandaloneFeedbackMode::Payload(payload), palette);
            ExitCode::from((code & 0xff) as u8)
        }
        CliMode::FeedbackCommand(raw) => {
            let paths = RepoPaths::resolve();
            let palette = Palette::load_from_path(&paths.palette_file);
            let Ok(cmd) = serde_json::from_str::<FeedbackCommand>(&raw) else {
                eprintln!("Invalid --feedback-command JSON");
                return ExitCode::from(2);
            };
            if let Err(err) = cmd.validate() {
                eprintln!("Invalid --feedback-command: {err}");
                return ExitCode::from(2);
            }
            let code = run_standalone_feedback(StandaloneFeedbackMode::Action(cmd), palette);
            ExitCode::from((code & 0xff) as u8)
        }
        CliMode::FeedbackDemo => {
            let paths = RepoPaths::resolve();
            let palette = Palette::load_from_path(&paths.palette_file);
            let code = run_standalone_feedback(StandaloneFeedbackMode::Demo, palette);
            ExitCode::from((code & 0xff) as u8)
        }
        CliMode::TaskManager => {
            let code = kanso_shell::ui::task_manager::run_task_manager(prog);
            ExitCode::from((code & 0xff) as u8)
        }
        CliMode::TaskManagerDumpJson => match kanso_shell::state::task_manager::collect_dump_json() {
            Ok(json) => {
                println!("{json}");
                ExitCode::SUCCESS
            }
            Err(err) => {
                eprintln!("{err}");
                ExitCode::FAILURE
            }
        },
        CliMode::WindowSwitcher => ExitCode::from(kanso_shell::ui::switcher::run()),
        CliMode::Screenshot(request) => ExitCode::from(run_screenshot_standalone(request) as u8),
        CliMode::RunShell {
            preview,
            notifications,
        } => run_shell_daemon(prog, preview, notifications),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cli_args_parse_daemon_and_feedback_modes() {
        assert_eq!(
            parse_cli_args(&["kanso-shell".into()]),
            Ok(CliMode::RunShell {
                preview: true,
                notifications: false,
            })
        );
        assert_eq!(
            parse_cli_args(&[
                "kanso-shell".into(),
                "--reserve-space".into(),
                "--notifications".into()
            ]),
            Ok(CliMode::RunShell {
                preview: false,
                notifications: true,
            })
        );
        assert_eq!(
            parse_cli_args(&["kanso-shell".into(), "--feedback-demo".into()]),
            Ok(CliMode::FeedbackDemo)
        );
        assert_eq!(
            parse_cli_args(&["kanso-shell".into(), "--task-manager".into()]),
            Ok(CliMode::TaskManager)
        );
        assert_eq!(
            parse_cli_args(&["kanso-shell".into(), "--task-manager-dump-json".into()]),
            Ok(CliMode::TaskManagerDumpJson)
        );
        assert_eq!(
            parse_cli_args(&[
                "kanso-shell".into(),
                "--feedback".into(),
                r#"{"kind":"volume"}"#.into()
            ]),
            Ok(CliMode::FeedbackPayload(r#"{"kind":"volume"}"#.to_string()))
        );
        assert_eq!(
            parse_cli_args(&[
                "kanso-shell".into(),
                "--feedback-command={\"device\":\"output\",\"action\":\"up\"}".into()
            ]),
            Ok(CliMode::FeedbackCommand(
                "{\"device\":\"output\",\"action\":\"up\"}".to_string()
            ))
        );
        assert_eq!(
            parse_cli_args(&["kanso-shell".into(), "--help".into()]),
            Ok(CliMode::Help)
        );
        assert_eq!(
            parse_cli_args(&["kanso-shell".into(), "--version".into()]),
            Ok(CliMode::Version)
        );
        assert_eq!(
            parse_cli_args(&["kanso-shell".into(), "--screenshot".into()]),
            Ok(CliMode::Screenshot(ScreenshotRequest::default()))
        );
        assert_eq!(
            parse_cli_args(&[
                "kanso-shell".into(),
                "--screenshot".into(),
                "monitor".into(),
                "capture".into(),
                "--delay".into(),
                "3".into()
            ]),
            Ok(CliMode::Screenshot(ScreenshotRequest {
                mode: CaptureMode::Monitor,
                action: CaptureAction::Capture,
                delay_secs: 3,
            }))
        );
        assert!(parse_cli_args(&[
            "kanso-shell".into(),
            "--screenshot".into(),
            "window".into()
        ])
        .is_err());
        assert!(parse_cli_args(&["kanso-shell".into(), "--unknown".into()]).is_err());
        assert!(parse_cli_args(&["kanso-shell".into(), "--feedback".into()]).is_err());
    }
}
