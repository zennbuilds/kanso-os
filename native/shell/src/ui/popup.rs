//! Mutually exclusive bar popup manager, click-away backdrop, calendar, and notification center.

use std::cell::{Cell, RefCell};
use std::collections::HashMap;
use std::path::PathBuf;
use std::rc::{Rc, Weak};
use std::time::Duration;

use gdk4::prelude::*;
use glib::SignalHandlerId;
use gtk4::prelude::*;
use gtk4_layer_shell::{Edge, KeyboardMode, LayerShell};

use crate::config::preferences::{BarPosition, ShellPreferences};
use crate::config::theme::Palette;
use crate::platform::hyprland::{HyprMonitor, HyprlandClient};
use crate::platform::layer::{self, EdgeMargins, LayerConfig};
use crate::platform::material::{MaterialClient, MaterialParams};
use crate::platform::paths::RepoPaths;
use crate::state::notifications::NotificationServer;
use crate::ui::motion::{MotionPolicy, bind_reduced_motion_class};
use crate::ui::popup_morph::{PopupMorph, PopupVisuals, SHADOW_PAD_X};
use crate::ui::toast::{
    ActionCallback, DismissCallback, NotificationClick, SyncCallback, WindowCheck, build_notification_card,
};

pub const DEFAULT_CARD_WIDTH: i32 = 360;
const POPUP_DEFAULT_TOP_MARGIN: i32 = 52;
const CALENDAR_CARD_HEIGHT_RESERVE: i32 = 88;
const READY_FALLBACK_MS: u64 = 220;

pub type PopupCloseCallback = Box<dyn FnOnce()>;
pub type PopupReloadCallback = Rc<dyn Fn()>;

/// Material / ink inspection counters across managed popup surfaces.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct PopupInspectStats {
    pub windows: usize,
    pub live: usize,
    pub pending: usize,
    pub dark_ink: usize,
    pub light_ink: usize,
}

struct PopupEntry {
    name: String,
    window: gtk4::ApplicationWindow,
    anchor: Option<glib::WeakRef<gtk4::Widget>>,
    backdrops: Vec<gtk4::ApplicationWindow>,
    morph: PopupMorph,
    card: gtk4::Box,
    scroll: Rc<RefCell<Option<gtk4::ScrolledWindow>>>,
    on_close: Rc<RefCell<Option<PopupCloseCallback>>>,
    on_reload: Rc<RefCell<Option<PopupReloadCallback>>>,
    key_controller: Option<(gtk4::EventControllerKey, SignalHandlerId)>,
    motion_policy: Option<MotionPolicy>,
    closing: bool,
    destroying: bool,
    presented: bool,
    waiting_for_close: bool,
    waiting_for_ready: bool,
    ready_fallback_timer: Option<glib::SourceId>,
}

struct NotifCenterHooks {
    history_box: gtk4::Box,
    dnd_toggle: gtk4::Switch,
    clear_button: gtk4::Button,
    sync_guard: Rc<Cell<bool>>,
    server: Weak<NotificationServer>,
    on_sync: Option<SyncCallback>,
}

struct PopupManagerInner {
    app: gtk4::Application,
    primary_monitor: Option<gdk4::Monitor>,
    visuals: Rc<RefCell<PopupVisuals>>,
    themes_dir: PathBuf,
    preview: bool,
    material: Rc<MaterialClient>,
    hypr: Option<HyprlandClient>,
    cached_monitors: Vec<HyprMonitor>,
    stopping: bool,
    /// Active panel window pointers keyed by panel name (e.g. `"glass-calendar"`).
    panels: HashMap<String, usize>,
    surfaces: HashMap<usize, PopupEntry>,
    reused_backdrops: Vec<gtk4::ApplicationWindow>,
    notif_center: Option<NotifCenterHooks>,
}

/// Context passed into `PopupManager::popup` content builders.
pub struct PopupContext {
    pub window: gtk4::ApplicationWindow,
    pub card: gtk4::Box,
    scroll: Rc<RefCell<Option<gtk4::ScrolledWindow>>>,
    on_close: Rc<RefCell<Option<PopupCloseCallback>>>,
    on_reload: Rc<RefCell<Option<PopupReloadCallback>>>,
    manager: PopupManager,
}

impl PopupContext {
    /// Register a `ScrolledWindow` whose max height adapts if the popup moves monitors.
    pub fn set_scroll(&self, scroller: &gtk4::ScrolledWindow) {
        *self.scroll.borrow_mut() = Some(scroller.clone());
    }

    /// Register a teardown callback invoked when this popup closes.
    pub fn set_on_close(&self, cb: impl FnOnce() + 'static) {
        *self.on_close.borrow_mut() = Some(Box::new(cb));
    }

    /// Register a callback invoked when shell theme/preferences refresh while open.
    pub fn set_on_reload(&self, cb: impl Fn() + 'static) {
        *self.on_reload.borrow_mut() = Some(Rc::new(cb));
    }

    /// Defer presenting the popup until `mark_ready()` runs (or a 220ms safety fallback fires).
    pub fn defer_present(&self) {
        self.manager.defer_present_window(&self.window);
    }

    /// Signal that async content has populated and the deferred popup may be presented.
    pub fn mark_ready(&self) {
        self.manager.mark_window_ready(&self.window);
    }

    /// Close this popup surface (with morph close animation when enabled).
    pub fn close(&self) {
        self.manager.destroy_surface(&self.window, false);
    }

    /// Update the layer-shell keyboard mode of this open popup window.
    pub fn set_keyboard_mode(&self, mode: KeyboardMode) {
        LayerShell::set_keyboard_mode(&self.window, mode);
    }

    /// Maximum scrollable height for this popup on its current monitor.
    pub fn max_panel_height(&self) -> i32 {
        let mon = LayerShell::monitor(&self.window);
        PopupManager::panel_height(&self.window, mon.as_ref())
    }
}

/// Manages mutually exclusive bar popouts, fullscreen backdrops, calendar, and notification center.
#[derive(Clone)]
pub struct PopupManager {
    inner: Rc<RefCell<PopupManagerInner>>,
}

impl PopupManager {
    pub fn new(
        app: &gtk4::Application,
        primary_monitor: Option<gdk4::Monitor>,
        prefs: ShellPreferences,
        palette: Palette,
        preview: bool,
        material: Rc<MaterialClient>,
        hypr: Option<HyprlandClient>,
    ) -> Self {
        let visuals = Rc::new(RefCell::new(PopupVisuals { palette, prefs }));
        Self {
            inner: Rc::new(RefCell::new(PopupManagerInner {
                app: app.clone(),
                primary_monitor,
                visuals,
                themes_dir: RepoPaths::resolve().themes_dir,
                preview,
                material,
                hypr,
                cached_monitors: Vec::new(),
                stopping: false,
                panels: HashMap::new(),
                surfaces: HashMap::new(),
                reused_backdrops: Vec::new(),
                notif_center: None,
            })),
        }
    }

    pub fn set_primary_monitor(&self, monitor: Option<gdk4::Monitor>) {
        self.inner.borrow_mut().primary_monitor = monitor;
    }

    /// Cache the latest Hyprland monitor layout so popup targeting avoids redundant `j/monitors` queries.
    pub fn set_cached_monitors(&self, monitors: Vec<HyprMonitor>) {
        self.inner.borrow_mut().cached_monitors = monitors;
    }

    /// Update the layer-shell keyboard mode of a currently open named panel.
    pub fn set_panel_keyboard_mode(&self, name: &str, mode: KeyboardMode) {
        let win = {
            let st = self.inner.borrow();
            st.panels
                .get(name)
                .and_then(|id| st.surfaces.get(id))
                .map(|e| e.window.clone())
        };
        if let Some(w) = win {
            LayerShell::set_keyboard_mode(&w, mode);
        }
    }

    pub fn is_panel_open(&self, name: &str) -> bool {
        self.inner.borrow().panels.contains_key(name)
    }

    pub fn surface_count(&self) -> usize {
        self.inner.borrow().surfaces.len()
    }

    pub fn inspect_surface_classes(&self) -> PopupInspectStats {
        let st = self.inner.borrow();
        let mut stats = PopupInspectStats {
            windows: st.surfaces.len(),
            ..Default::default()
        };
        for entry in st.surfaces.values() {
            if entry.window.has_css_class("native-glass-live") {
                stats.live += 1;
            }
            if entry.window.has_css_class("native-glass-pending") {
                stats.pending += 1;
            }
            if entry.window.has_css_class("native-glass-dark-ink") {
                stats.dark_ink += 1;
            }
            if entry.window.has_css_class("native-glass-light-ink") {
                stats.light_ink += 1;
            }
        }
        stats
    }

    /// Update live theme palette & preferences across `PopupMorph` and open popups.
    pub fn update_visuals(&self, prefs: ShellPreferences, palette: Palette) {
        let (reloads, morphs, windows, backdrops): (
            Vec<PopupReloadCallback>,
            Vec<PopupMorph>,
            Vec<gtk4::ApplicationWindow>,
            Vec<gtk4::ApplicationWindow>,
        ) = {
            let st = self.inner.borrow();
            *st.visuals.borrow_mut() = PopupVisuals {
                palette,
                prefs: prefs.clone(),
            };
            let reloads = st
                .surfaces
                .values()
                .filter_map(|e| e.on_reload.borrow().clone())
                .collect();
            let morphs = st.surfaces.values().map(|e| e.morph.clone()).collect();
            let windows = st.surfaces.values().map(|e| e.window.clone()).collect();
            let mut backdrops: Vec<gtk4::ApplicationWindow> = st
                .surfaces
                .values()
                .flat_map(|e| e.backdrops.iter().cloned())
                .collect();
            backdrops.extend(st.reused_backdrops.iter().cloned());
            (reloads, morphs, windows, backdrops)
        };

        let style_cls = format!("shell-{}", prefs.style);
        for win in windows {
            apply_style_class(&win, &style_cls);
            if prefs.contour {
                win.remove_css_class("no-contour");
            } else {
                win.add_css_class("no-contour");
            }
        }
        for bd in backdrops {
            apply_style_class(&bd, &style_cls);
        }
        for morph in morphs {
            morph.refresh_visuals();
        }
        for cb in reloads {
            cb();
        }
    }

    /// Compute maximum scroll height for a popup on `monitor` (`glass_shell.py::panel_height`).
    pub fn panel_height(window: &gtk4::ApplicationWindow, monitor: Option<&gdk4::Monitor>) -> i32 {
        let mon_h = monitor.map(|m| m.geometry().height()).unwrap_or(900);
        let edge = if window.has_css_class("side-popup") {
            0
        } else if window.is_anchor(Edge::Bottom) {
            LayerShell::margin(window, Edge::Bottom)
        } else {
            LayerShell::margin(window, Edge::Top)
        };
        (mon_h - edge - CALENDAR_CARD_HEIGHT_RESERVE).max(100)
    }

    fn resolve_target_monitor(&self, requested: Option<&gdk4::Monitor>) -> Option<gdk4::Monitor> {
        if let Some(m) = requested {
            return Some(m.clone());
        }
        let (hypr, fallback, cached_monitors) = {
            let st = self.inner.borrow();
            (
                st.hypr.clone(),
                st.primary_monitor.clone(),
                st.cached_monitors.clone(),
            )
        };
        if let Some(display) = gdk4::Display::default() {
            if let Some(client) = hypr.as_ref()
                && !cached_monitors.is_empty()
                && let Ok(cursor) = client.cursor_pos()
                && let Some(target) = layer::pointer_monitor(&cached_monitors, &cursor)
                && let Some(mon) = layer::find_gdk_monitor(&display, &target.name)
            {
                return Some(mon);
            }
            if let Some(mon) = layer::resolve_pointer_gdk_monitor(&display, hypr.as_ref()) {
                return Some(mon);
            }
        }
        fallback
    }

    pub fn defer_present_window(&self, window: &gtk4::ApplicationWindow) {
        let id = surface_id(window);
        let should_schedule = {
            let mut st = self.inner.borrow_mut();
            let Some(entry) = st.surfaces.get_mut(&id) else {
                return;
            };
            if entry.presented || entry.closing || entry.destroying || entry.waiting_for_ready {
                return;
            }
            entry.waiting_for_ready = true;
            entry.ready_fallback_timer.is_none()
        };
        if !should_schedule {
            return;
        }

        let mgr = self.clone();
        let win_weak = window.downgrade();
        let timer_id = glib::timeout_add_local_once(
            Duration::from_millis(READY_FALLBACK_MS),
            move || {
                if let Some(w) = win_weak.upgrade() {
                    mgr.mark_window_ready(&w);
                }
            },
        );

        if let Some(entry) = self.inner.borrow_mut().surfaces.get_mut(&id) {
            if entry.waiting_for_ready && !entry.presented && !entry.closing && !entry.destroying {
                entry.ready_fallback_timer = Some(timer_id);
            } else {
                timer_id.remove();
            }
        } else {
            timer_id.remove();
        }
    }

    pub fn mark_window_ready(&self, window: &gtk4::ApplicationWindow) {
        let id = surface_id(window);
        let recenter_info = {
            let mut st = self.inner.borrow_mut();
            let Some(entry) = st.surfaces.get_mut(&id) else {
                return;
            };
            entry.waiting_for_ready = false;
            if let Some(timer) = entry.ready_fallback_timer.take() {
                timer.remove();
            }
            (
                entry.card.clone(),
                entry.morph.clone(),
                entry.anchor.as_ref().and_then(|w| w.upgrade()),
                st.visuals.borrow().prefs.position_for_display(
                    LayerShell::monitor(window).and_then(|mon| mon.connector())
                        .as_deref().unwrap_or_default(),
                ),
            )
        };
        let (card, morph, anchor, position) = recenter_info;
        if let Some(mon) = LayerShell::monitor(window) {
            let (_, nat_w, _, _) = card.measure(gtk4::Orientation::Horizontal, -1);
            let card_w = nat_w.max(card.size_request().0).max(200);
            window.set_default_size(card_w + SHADOW_PAD_X * 2, -1);
            let positioned = if let Some(anc) = anchor.as_ref()
                && let Some((placement, _margins)) = layer::position_popup(
                    window,
                    &mon,
                    anc,
                    position,
                    card_w,
                    f64::from(SHADOW_PAD_X),
                )
            {
                morph.set_anchor_x(placement.anchor_x, placement.pill_span);
                true
            } else {
                false
            };
            if !positioned
                && window.has_css_class("glass-companion")
                && matches!(position, BarPosition::Top | BarPosition::Bottom)
            {
                let geom = mon.geometry();
                let total_w = card_w + SHADOW_PAD_X * 2;
                let left = ((geom.width() - total_w) / 2).max(4);
                let bottom = position == BarPosition::Bottom;
                window.set_anchor(Edge::Right, false);
                window.set_anchor(Edge::Left, true);
                window.set_anchor(Edge::Top, !bottom);
                window.set_anchor(Edge::Bottom, bottom);
                window.set_margin(Edge::Left, left);
                morph.set_anchor_x(f64::from(total_w) / 2.0, None);
            }
        }
        self.try_present_window(window);
    }

    fn try_present_window(&self, window: &gtk4::ApplicationWindow) {
        let id = surface_id(window);
        let should_present = {
            let mut st = self.inner.borrow_mut();
            let Some(entry) = st.surfaces.get_mut(&id) else {
                return;
            };
            if entry.closing
                || entry.destroying
                || entry.presented
                || entry.waiting_for_close
                || entry.waiting_for_ready
            {
                false
            } else {
                entry.presented = true;
                if let Some(timer) = entry.ready_fallback_timer.take() {
                    timer.remove();
                }
                true
            }
        };
        if should_present {
            window.present();
        }
    }

    fn dismiss_active(&self) {
        let (reused, unpresented, active): (
            Vec<gtk4::ApplicationWindow>,
            Vec<gtk4::ApplicationWindow>,
            Vec<gtk4::ApplicationWindow>,
        ) = {
            let mut st = self.inner.borrow_mut();
            let reused = std::mem::take(&mut st.reused_backdrops);
            let mut unpresented = Vec::new();
            let mut active = Vec::new();
            for entry in st.surfaces.values() {
                if entry.destroying {
                    continue;
                }
                if !entry.presented {
                    unpresented.push(entry.window.clone());
                } else if !entry.closing {
                    active.push(entry.window.clone());
                }
            }
            (reused, unpresented, active)
        };
        close_backdrops(reused);
        for w in unpresented {
            self.destroy_surface(&w, true);
        }
        for w in active {
            self.destroy_surface(&w, false);
        }
    }

    /// Open a mutually exclusive anchored popup, or toggle/re-target if already open.
    ///
    /// Pass `None` for `keyboard_mode` for non-focus-stealing hover popups (`KeyboardMode::None`).
    /// Returns `true` when a new popup was constructed, `false` when an
    /// existing popup was toggled closed or moved to another monitor.
    pub fn popup<F>(
        &self,
        name: &str,
        monitor: Option<&gdk4::Monitor>,
        anchor: Option<&gtk4::Widget>,
        card_width: i32,
        keyboard_mode: Option<KeyboardMode>,
        builder: F,
    ) -> bool
    where
        F: FnOnce(&PopupContext),
    {
        let existing_id = self.inner.borrow().panels.get(name).copied();

        // Preserve backdrop(s) across menu-to-menu switches, drop any unpresented superseded popup,
        // and immediately tear down any previous popup when switching to another menu so click-away
        // dismissal never races with menu switching.
        let (other_unpresented, other_active, mut preserved_backdrops): (
            Vec<gtk4::ApplicationWindow>,
            Vec<gtk4::ApplicationWindow>,
            Vec<gtk4::ApplicationWindow>,
        ) = {
            let mut st = self.inner.borrow_mut();
            let mut unpresented = Vec::new();
            let mut active = Vec::new();
            let mut preserved = Vec::new();
            for (id, entry) in st.surfaces.iter_mut() {
                if Some(*id) == existing_id || entry.closing || entry.destroying {
                    continue;
                }
                if existing_id.is_none() {
                    preserved.append(&mut entry.backdrops);
                }
                if entry.presented {
                    active.push(entry.window.clone());
                } else {
                    unpresented.push(entry.window.clone());
                }
            }
            (unpresented, active, preserved)
        };
        for win in other_unpresented {
            self.destroy_surface(&win, true);
        }
        for win in other_active {
            self.destroy_surface(&win, existing_id.is_none());
        }
        if !preserved_backdrops.is_empty() {
            self.inner
                .borrow_mut()
                .reused_backdrops
                .append(&mut preserved_backdrops);
        }

        let target_monitor = self.resolve_target_monitor(monitor);
        let position = self.inner.borrow().visuals.borrow().prefs.position_for_display(
            target_monitor.as_ref().and_then(|mon| mon.connector()).as_deref().unwrap_or_default(),
        );

        // Repeat click on an existing panel: move monitors if different, else toggle closed.
        if let Some(id) = existing_id {
            let existing_info = {
                let st = self.inner.borrow();
                st.surfaces.get(&id).map(|e| {
                    (
                        e.window.clone(),
                        e.morph.clone(),
                        e.scroll.borrow().clone(),
                        e.presented,
                    )
                })
            };
            if let Some((win, morph, scroll, presented)) = existing_info {
                if !presented {
                    self.destroy_surface(&win, true);
                    return false;
                }
                let current_mon = LayerShell::monitor(&win);
                if target_monitor.is_some() && current_mon != target_monitor {
                    LayerShell::set_monitor(&win, target_monitor.as_ref());
                    let prev_anchor = {
                        let mut st = self.inner.borrow_mut();
                        st.surfaces.get_mut(&id).and_then(|entry| {
                            let old = entry.anchor.take().and_then(|w| w.upgrade());
                            entry.anchor = anchor.map(|w| w.downgrade());
                            old
                        })
                    };
                    if let Some(old) = prev_anchor
                        && anchor != Some(&old)
                    {
                        set_anchor_active(&old, false);
                    }
                    if let Some(anc) = anchor {
                        set_anchor_active(anc, true);
                    }
                    if let (Some(mon), Some(anc)) = (target_monitor.as_ref(), anchor)
                        && let Some((placement, margins)) = layer::position_popup(
                            &win,
                            mon,
                            anc,
                            position,
                            card_width,
                            f64::from(SHADOW_PAD_X),
                        )
                    {
                        morph.set_anchor_x(placement.anchor_x, placement.pill_span);
                        if let Some(entry) = self.inner.borrow().surfaces.get(&id) {
                            for backdrop in &entry.backdrops {
                                margins.apply(backdrop);
                            }
                        }
                    }
                    if let Some(scroller) = scroll {
                        scroller.set_max_content_height(Self::panel_height(
                            &win,
                            target_monitor.as_ref(),
                        ));
                    }
                    win.present();
                } else {
                    self.destroy_surface(&win, false);
                }
                return false;
            }
        }

        let (app, visuals, preview, material, hypr) = {
            let st = self.inner.borrow();
            (
                st.app.clone(),
                Rc::clone(&st.visuals),
                st.preview,
                st.material.clone(),
                st.hypr.clone(),
            )
        };
        let prefs = visuals.borrow().prefs.clone();

        let window = gtk4::ApplicationWindow::builder()
            .application(&app)
            .decorated(false)
            .title(name)
            .build();
        window.add_css_class("glass-shell");
        window.add_css_class(&format!("shell-{}", prefs.style));
        window.add_css_class("popup-surface");
        if anchor.is_some() && position.is_vertical() {
            window.add_css_class("side-popup");
        }
        window.add_css_class(name);
        if !prefs.contour {
            window.add_css_class("no-contour");
        }

        let mut layer_cfg =
            LayerConfig::popup(name, anchor.is_some(), POPUP_DEFAULT_TOP_MARGIN, preview);
        layer_cfg.keyboard_mode = keyboard_mode.unwrap_or(KeyboardMode::None);
        layer::init_layer_window(&window, target_monitor.as_ref(), &layer_cfg);

        if prefs.style == "glass" && prefs.translucent {
            material.attach(
                &window,
                &prefs.style,
                prefs.translucent,
                MaterialParams::shell_popup(),
                hypr.as_ref(),
            );
        }

        let motion_policy = bind_reduced_motion_class(&window, "reduced-motion");

        let key_controller = gtk4::EventControllerKey::new();
        key_controller.set_propagation_phase(gtk4::PropagationPhase::Capture);
        let mgr_esc = self.clone();
        let win_esc = window.downgrade();
        let key_handler = key_controller.connect_key_pressed(move |_, key, _, _| {
            if key == gdk4::Key::Escape {
                if let Some(w) = win_esc.upgrade() {
                    mgr_esc.destroy_surface(&w, false);
                }
                glib::Propagation::Stop
            } else {
                glib::Propagation::Proceed
            }
        });
        window.add_controller(key_controller.clone());

        let card = gtk4::Box::new(gtk4::Orientation::Vertical, 10);
        card.add_css_class("notification-card");
        card.add_css_class("popup-card");
        card.set_size_request(card_width, -1);

        let initial_anchor_x = f64::from(card_width + SHADOW_PAD_X * 2) / 2.0;
        let morph = PopupMorph::new(&card, visuals, initial_anchor_x);
        window.set_child(Some(&morph));
        window.set_default_size(card_width + SHADOW_PAD_X * 2, -1);

        let fallback_inset = if position == BarPosition::Top {
            layer_cfg.margins.top
        } else {
            target_monitor
                .as_ref()
                .and_then(|mon| {
                    let connector = mon.connector()?;
                    let st = self.inner.borrow();
                    let monitor = st
                        .cached_monitors
                        .iter()
                        .find(|m| m.name == connector.as_str())?;
                    let index = match position {
                        BarPosition::Left => 0,
                        BarPosition::Top => 1,
                        BarPosition::Right => 2,
                        BarPosition::Bottom => 3,
                    };
                    Some(monitor.reserved[index])
                })
                .unwrap_or(POPUP_DEFAULT_TOP_MARGIN)
        };
        let mut backdrop_margins = EdgeMargins::at(position, fallback_inset);
        if anchor.is_none() && position == BarPosition::Right {
            window.set_margin(Edge::Right, fallback_inset.max(12));
        }
        let positioned = if let (Some(mon), Some(anchor)) = (target_monitor.as_ref(), anchor)
            && let Some((placement, margins)) = layer::position_popup(
                &window,
                mon,
                anchor,
                position,
                card_width,
                f64::from(SHADOW_PAD_X),
            )
        {
            morph.set_anchor_x(placement.anchor_x, placement.pill_span);
            backdrop_margins = margins;
            true
        } else {
            false
        };
        if !positioned
            && name == "glass-companion"
            && let Some(mon) = target_monitor.as_ref()
            && matches!(position, BarPosition::Top | BarPosition::Bottom)
        {
            let geom = mon.geometry();
            let total_w = card_width + SHADOW_PAD_X * 2;
            let left = ((geom.width() - total_w) / 2).max(4);
            let bottom = position == BarPosition::Bottom;
            window.set_anchor(Edge::Right, false);
            window.set_anchor(Edge::Left, true);
            window.set_anchor(Edge::Top, !bottom);
            window.set_anchor(Edge::Bottom, bottom);
            let mut margins = EdgeMargins::at(position, fallback_inset);
            margins.left = left;
            margins.apply(&window);
            morph.set_anchor_x(f64::from(total_w) / 2.0, None);
        }

        let reused = std::mem::take(&mut self.inner.borrow_mut().reused_backdrops);
        let backdrops = if reused.is_empty() {
            self.create_popup_backdrops(target_monitor.as_ref(), &prefs.style, backdrop_margins)
        } else {
            let style_cls = format!("shell-{}", prefs.style);
            for bd in &reused {
                apply_style_class(bd, &style_cls);
                backdrop_margins.apply(bd);
                bd.present();
            }
            reused
        };

        let id = surface_id(&window);
        let scroll = Rc::new(RefCell::new(None));
        let on_close = Rc::new(RefCell::new(None));
        let on_reload = Rc::new(RefCell::new(None));

        {
            let mut st = self.inner.borrow_mut();
            let waiting_for_close = st.surfaces.values().any(|e| e.closing && !e.destroying);
            st.panels.insert(name.to_string(), id);
            st.surfaces.insert(
                id,
                PopupEntry {
                    name: name.to_string(),
                    window: window.clone(),
                    anchor: anchor.map(|w| w.downgrade()),
                    backdrops,
                    morph,
                    card: card.clone(),
                    scroll: Rc::clone(&scroll),
                    on_close: Rc::clone(&on_close),
                    on_reload: Rc::clone(&on_reload),
                    key_controller: Some((key_controller, key_handler)),
                    motion_policy: Some(motion_policy),
                    closing: false,
                    destroying: false,
                    presented: false,
                    waiting_for_close,
                    waiting_for_ready: false,
                    ready_fallback_timer: None,
                },
            );
        }
        if let Some(anc) = anchor {
            set_anchor_active(anc, true);
        }

        let mgr_destroy = self.clone();
        let panel_name = name.to_string();
        window.connect_destroy(move |win| {
            let stale_anchor = {
                let mut st = mgr_destroy.inner.borrow_mut();
                let id = surface_id(win);
                if st.panels.get(&panel_name) == Some(&id) {
                    st.panels.remove(&panel_name);
                }
                if let Some(mut entry) = st.surfaces.remove(&id) {
                    if let Some(timer) = entry.ready_fallback_timer.take() {
                        timer.remove();
                    }
                    take_unshared_anchor(&mut entry, &st.surfaces)
                } else {
                    None
                }
            };
            if let Some(anc) = stale_anchor {
                set_anchor_active(&anc, false);
            }
        });

        let ctx = PopupContext {
            window: window.clone(),
            card: card.clone(),
            scroll,
            on_close,
            on_reload,
            manager: self.clone(),
        };
        builder(&ctx);
        if position.is_vertical()
            && let (Some(mon), Some(anchor)) = (target_monitor.as_ref(), anchor)
        {
            // Center on the triggering control after the card knows its preferred height.
            layer::position_popup(
                &window,
                mon,
                anchor,
                position,
                card_width,
                f64::from(SHADOW_PAD_X),
            );
        }

        // Re-center after content is built in case natural width exceeds card_width.
        if let Some(mon) = target_monitor.as_ref() {
            let (_, nat_w, _, _) = card.measure(gtk4::Orientation::Horizontal, -1);
            let effective_w = nat_w.max(card_width);
            if effective_w != card_width {
                window.set_default_size(effective_w + SHADOW_PAD_X * 2, -1);
                if let Some(anc) = anchor
                    && let Some((placement, _margins)) = layer::position_popup(
                        &window,
                        mon,
                        anc,
                        position,
                        effective_w,
                        f64::from(SHADOW_PAD_X),
                    )
                    && let Some(entry) = self.inner.borrow().surfaces.get(&id)
                {
                    entry
                        .morph
                        .set_anchor_x(placement.anchor_x, placement.pill_span);
                }
            }
        }

        self.try_present_window(&window);
        true
    }

    fn create_popup_backdrops(
        &self,
        fallback_monitor: Option<&gdk4::Monitor>,
        style: &str,
        margins: EdgeMargins,
    ) -> Vec<gtk4::ApplicationWindow> {
        let mut monitors: Vec<gdk4::Monitor> = Vec::new();
        if let Some(display) = gdk4::Display::default() {
            let model = display.monitors();
            for i in 0..model.n_items() {
                if let Some(obj) = model.item(i)
                    && let Ok(mon) = obj.downcast::<gdk4::Monitor>()
                {
                    monitors.push(mon);
                }
            }
        }
        if monitors.is_empty() {
            let bd = self.create_popup_backdrop(fallback_monitor, style, margins);
            bd.present();
            return vec![bd];
        }
        monitors
            .into_iter()
            .map(|mon| {
                let bd = self.create_popup_backdrop(Some(&mon), style, margins);
                bd.present();
                bd
            })
            .collect()
    }

    fn create_popup_backdrop(
        &self,
        monitor: Option<&gdk4::Monitor>,
        style: &str,
        margins: EdgeMargins,
    ) -> gtk4::ApplicationWindow {
        let app = self.inner.borrow().app.clone();
        let backdrop = gtk4::ApplicationWindow::builder()
            .application(&app)
            .decorated(false)
            .title("glass-popup-backdrop")
            .build();
        backdrop.add_css_class("glass-shell");
        backdrop.add_css_class("popup-surface");
        backdrop.add_css_class("popup-backdrop");
        backdrop.add_css_class(&format!("shell-{style}"));

        layer::init_layer_window(&backdrop, monitor, &LayerConfig::popup_backdrop(margins));

        let catcher = gtk4::Box::new(gtk4::Orientation::Vertical, 0);
        catcher.set_hexpand(true);
        catcher.set_vexpand(true);
        backdrop.set_child(Some(&catcher));

        let gesture = gtk4::GestureClick::builder().button(0).build();
        gesture.set_propagation_phase(gtk4::PropagationPhase::Capture);
        let mgr = self.clone();
        gesture.connect_pressed(move |_, _, _, _| {
            mgr.dismiss_active();
        });
        backdrop.add_controller(gesture);
        backdrop
    }

    /// Close a named popup if currently open.
    pub fn close_panel(&self, name: &str, immediate: bool) {
        let win = {
            let st = self.inner.borrow();
            st.panels
                .get(name)
                .and_then(|id| st.surfaces.get(id))
                .map(|e| e.window.clone())
        };
        if let Some(w) = win {
            self.destroy_surface(&w, immediate);
        }
    }

    /// Close all open popup surfaces.
    pub fn close_all(&self, immediate: bool) {
        let windows: Vec<gtk4::ApplicationWindow> = {
            let st = self.inner.borrow();
            st.surfaces.values().map(|e| e.window.clone()).collect()
        };
        for w in windows {
            self.destroy_surface(&w, immediate);
        }
    }

    /// Destroy `window` (and its backdrop(s)), animating collapse when `!immediate` and mapped.
    pub fn destroy_surface(&self, window: &gtk4::ApplicationWindow, immediate: bool) {
        let id = surface_id(window);

        if !immediate {
            let start_anim = {
                let mut st = self.inner.borrow_mut();
                if st.stopping {
                    None
                } else if let Some((name, backdrops, morph, anchor_weak)) =
                    st.surfaces.get_mut(&id).and_then(|entry| {
                        if entry.destroying || entry.closing || !entry.presented {
                            None
                        } else {
                            entry.closing = true;
                            Some((
                                entry.name.clone(),
                                std::mem::take(&mut entry.backdrops),
                                entry.morph.clone(),
                                entry.anchor.take(),
                            ))
                        }
                    })
                {
                    if st.panels.get(&name) == Some(&id) {
                        st.panels.remove(&name);
                    }
                    let clear_anchor = anchor_weak
                        .and_then(|w| w.upgrade())
                        .filter(|anc| !is_anchor_held_by_active(&st.surfaces, id, anc));
                    Some((backdrops, morph, st.material.clone(), clear_anchor))
                } else {
                    None
                }
            };

            if let Some((backdrops, morph, material, clear_anchor)) = start_anim {
                window.set_keyboard_mode(KeyboardMode::None);
                if let Some(anc) = clear_anchor {
                    set_anchor_active(&anc, false);
                }
                close_backdrops(backdrops);

                // Register slot eviction callback so rapid open/close toggles never hit the 16-slot ceiling.
                let mgr_evict = self.clone();
                let win_evict = window.downgrade();
                material.mark_closing(
                    window,
                    Some(Box::new(move || {
                        if let Some(w) = win_evict.upgrade() {
                            mgr_evict.destroy_surface(&w, true);
                        }
                    })),
                );

                let mgr_done = self.clone();
                let win_done = window.downgrade();
                morph.animate_close(move || {
                    if let Some(w) = win_done.upgrade() {
                        mgr_done.destroy_surface(&w, true);
                    }
                });
                return;
            }
        }

        let (mut entry, extra_reused, clear_anchor) = {
            let mut st = self.inner.borrow_mut();
            let Some(mut entry) = st.surfaces.remove(&id) else {
                return;
            };
            if entry.destroying {
                return;
            }
            entry.destroying = true;
            if let Some(timer) = entry.ready_fallback_timer.take() {
                timer.remove();
            }
            if st.panels.get(&entry.name) == Some(&id) {
                st.panels.remove(&entry.name);
            }
            if entry.name == "glass-notification-center" {
                st.notif_center = None;
            }
            let clear_anchor = take_unshared_anchor(&mut entry, &st.surfaces);
            let extra_reused = if st.surfaces.is_empty() {
                std::mem::take(&mut st.reused_backdrops)
            } else {
                Vec::new()
            };
            (entry, extra_reused, clear_anchor)
        };

        if let Some(anc) = clear_anchor {
            set_anchor_active(&anc, false);
        }

        let material = Rc::clone(&self.inner.borrow().material);
        close_backdrops(std::mem::take(&mut entry.backdrops));
        close_backdrops(extra_reused);
        entry.morph.close();
        if let Some(policy) = entry.motion_policy {
            policy.close();
        }
        material.release_window(&entry.window);

        gtk4::prelude::GtkWindowExt::set_focus(&entry.window, None::<&gtk4::Widget>);
        if let Some(cb) = entry.on_close.borrow_mut().take() {
            cb();
        }
        while let Some(child) = entry.card.first_child() {
            entry.card.remove(&child);
        }
        entry.window.set_child(None::<&gtk4::Widget>);
        if let Some((keys, handler_id)) = entry.key_controller {
            keys.disconnect(handler_id);
            entry.window.remove_controller(&keys);
        }
        entry.window.close();

        let pending_to_present: Vec<gtk4::ApplicationWindow> = {
            let mut st = self.inner.borrow_mut();
            if st.stopping || st.surfaces.values().any(|e| e.closing && !e.destroying) {
                Vec::new()
            } else {
                st.surfaces
                    .values_mut()
                    .filter(|e| !e.closing && !e.destroying && !e.presented)
                    .map(|e| {
                        e.waiting_for_close = false;
                        e.window.clone()
                    })
                    .collect()
            }
        };
        for w in pending_to_present {
            self.try_present_window(&w);
        }
    }

    /// Open or toggle the calendar popup (`glass-calendar`).
    pub fn open_calendar(
        &self,
        monitor: Option<&gdk4::Monitor>,
        anchor: Option<&gtk4::Widget>,
    ) -> bool {
        self.popup(
            "glass-calendar",
            monitor,
            anchor,
            DEFAULT_CARD_WIDTH,
            Some(KeyboardMode::Exclusive),
            move |ctx| {
                let calendar = gtk4::Calendar::new();
                calendar.add_css_class("panel-calendar");
                calendar.set_show_heading(false);
                let heading = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
                heading.add_css_class("calendar-heading");
                let month = gtk4::Label::new(None);
                month.add_css_class("calendar-month");
                month.set_hexpand(true);
                let update_month = move |cal: &gtk4::Calendar, title: &gtk4::Label| {
                    if let Ok(text) = cal.date().format("%B %Y") {
                        title.set_label(&text);
                    }
                };
                update_month(&calendar, &month);
                let title = month.clone();
                calendar.connect_date_notify(move |calendar| update_month(calendar, &title));

                let month_button = |icon, label, offset| {
                    let button = gtk4::Button::from_icon_name(icon);
                    button.add_css_class("popup-icon-button");
                    button.set_tooltip_text(Some(label));
                    button.update_property(&[gtk4::accessible::Property::Label(label)]);
                    let cal = calendar.downgrade();
                    button.connect_clicked(move |_| {
                        if let Some(cal) = cal.upgrade()
                            && let Ok(date) = cal.date().add_months(offset)
                        {
                            cal.set_date(&date);
                        }
                    });
                    button
                };
                heading.append(&month_button("go-previous-symbolic", "Previous month", -1));
                heading.append(&month);
                heading.append(&month_button("go-next-symbolic", "Next month", 1));
                ctx.card.append(&heading);
                ctx.card.append(&calendar);
            },
        )
    }

    /// Open or toggle the notification center popup (`glass-notification-center`).
    pub fn open_notification_center(
        &self,
        monitor: Option<&gdk4::Monitor>,
        anchor: Option<&gtk4::Widget>,
        server: Option<&Rc<NotificationServer>>,
        on_sync: Option<SyncCallback>,
    ) -> bool {
        let server_rc = server.cloned();
        self.popup(
            "glass-notification-center",
            monitor,
            anchor,
            DEFAULT_CARD_WIDTH,
            Some(KeyboardMode::Exclusive),
            move |ctx| {
                let Some(srv) = server_rc else {
                    let msg = gtk4::Label::new(Some(
                        "Notification history is available in the active desktop shell.",
                    ));
                    msg.set_wrap(true);
                    ctx.card.append(&msg);
                    return;
                };

                let (dnd_init, _, _) = srv.snapshot();

                let title = gtk4::Label::new(Some("Notifications"));
                title.set_xalign(0.0);
                title.add_css_class("notification-title");
                ctx.card.append(&title);

                let sync_guard = Rc::new(Cell::new(false));
                let dnd_toggle = gtk4::Switch::builder().active(dnd_init)
                    .valign(gtk4::Align::Center).build();
                dnd_toggle.add_css_class("notification-dnd");
                dnd_toggle.update_property(&[gtk4::accessible::Property::Label("Do Not Disturb")]);
                let srv_dnd = Rc::downgrade(&srv);
                let sync_dnd = on_sync.clone();
                let guard_dnd = Rc::clone(&sync_guard);
                dnd_toggle.connect_active_notify(move |toggle| {
                    if guard_dnd.get() {
                        return;
                    }
                    if let Some(s) = srv_dnd.upgrade() {
                        s.set_dnd(toggle.is_active());
                    }
                    if let Some(cb) = &sync_dnd {
                        cb();
                    }
                });
                let dnd_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
                dnd_row.add_css_class("notification-toolbar");
                let dnd_label = gtk4::Label::builder().label("Do Not Disturb")
                    .xalign(0.0).hexpand(true).build();
                dnd_row.append(&dnd_label);
                dnd_row.append(&dnd_toggle);
                ctx.card.append(&dnd_row);

                let scroller = gtk4::ScrolledWindow::builder()
                    .max_content_height(ctx.max_panel_height())
                    .propagate_natural_height(true)
                    .build();
                let history_box = gtk4::Box::new(gtk4::Orientation::Vertical, 10);
                scroller.set_child(Some(&history_box));
                ctx.set_scroll(&scroller);
                ctx.card.append(&scroller);

                let clear_btn = gtk4::Button::with_label("Clear history");
                let srv_clear = Rc::downgrade(&srv);
                let sync_clear = on_sync.clone();
                clear_btn.connect_clicked(move |_| {
                    if let Some(s) = srv_clear.upgrade() {
                        let (_, _, history) = s.snapshot();
                        for item in history {
                            s.dismiss(item.id);
                        }
                        s.clear_history();
                    }
                    if let Some(cb) = &sync_clear {
                        cb();
                    }
                });
                ctx.card.append(&clear_btn);

                ctx.manager.inner.borrow_mut().notif_center = Some(NotifCenterHooks {
                    history_box,
                    dnd_toggle,
                    clear_button: clear_btn,
                    sync_guard,
                    server: Rc::downgrade(&srv),
                    on_sync: on_sync.clone(),
                });

                ctx.manager
                    .refresh_notification_center(&srv, on_sync.as_ref());
            },
        )
    }

    /// Live-refresh the notification center history list if it is currently open.
    pub fn refresh_notification_center(
        &self,
        server: &Rc<NotificationServer>,
        on_sync: Option<&SyncCallback>,
    ) {
        let info = {
            let st = self.inner.borrow();
            st.notif_center.as_ref().map(|h| {
                (
                    h.history_box.clone(),
                    h.dnd_toggle.clone(),
                    h.clear_button.clone(),
                    Rc::clone(&h.sync_guard),
                    h.server.clone(),
                    on_sync.cloned().or_else(|| h.on_sync.clone()),
                )
            })
        };
        let Some((history_box, dnd_toggle, clear_button, sync_guard, _srv_weak, sync_cb)) = info else {
            return;
        };

        let (dnd, _, history) = server.snapshot();
        sync_guard.set(true);
        dnd_toggle.set_active(dnd);
        sync_guard.set(false);

        while let Some(child) = history_box.first_child() {
            history_box.remove(&child);
        }

        clear_button.set_visible(!history.is_empty());
        if history.is_empty() {
            let empty = gtk4::Label::new(Some("No notifications yet"));
            empty.add_css_class("notification-empty");
            history_box.append(&empty);
            return;
        }

        let (palette, themes_dir, icon_size) = {
            let st = self.inner.borrow();
            let v = st.visuals.borrow();
            (
                v.palette.clone(),
                st.themes_dir.clone(),
                v.prefs.icon_size,
            )
        };

        for item in history {
            let id = item.id;
            let srv_d = Rc::downgrade(server);
            let mgr_d = self.clone();
            let sync_d = sync_cb.clone();
            let on_dismiss: DismissCallback = Rc::new(move || {
                if let Some(s) = srv_d.upgrade() {
                    s.dismiss(id);
                    mgr_d.refresh_notification_center(&s, sync_d.as_ref());
                }
                if let Some(cb) = &sync_d {
                    cb();
                }
            });
            let srv_a = Rc::downgrade(server);
            let mgr_a = self.clone();
            let on_action: ActionCallback = Rc::new(move |action| {
                if let Some(s) = srv_a.upgrade() {
                    let manager = mgr_a.clone();
                    s.activate(id, matches!(action, NotificationClick::Default), move || {
                        manager.close_panel("glass-notification-center", true);
                    });
                }
            });
            let srv_w = Rc::downgrade(server);
            let check_window: WindowCheck = Rc::new(move |report| {
                if let Some(s) = srv_w.upgrade() {
                    s.check_sender_window(id, report);
                }
            });
            history_box.append(&build_notification_card(
                &item,
                true,
                &palette,
                &themes_dir,
                icon_size,
                on_dismiss,
                on_action,
                check_window,
            ));
        }
    }

    /// Notify live-refresh if the notification center is open using its stored weak server handle.
    pub fn refresh_open_notification_center(&self) {
        let srv = {
            let st = self.inner.borrow();
            st.notif_center
                .as_ref()
                .and_then(|h| h.server.upgrade())
        };
        if let Some(s) = srv {
            self.refresh_notification_center(&s, None);
        }
    }

    /// Tear down all managed popup surfaces immediately for application shutdown.
    pub fn shutdown(&self) {
        let reused = {
            let mut st = self.inner.borrow_mut();
            st.stopping = true;
            std::mem::take(&mut st.reused_backdrops)
        };
        close_backdrops(reused);
        self.close_all(true);
    }
}

fn find_bar_row_ancestor(widget: &gtk4::Widget) -> Option<gtk4::Widget> {
    let mut current = Some(widget.clone());
    while let Some(w) = current {
        if w.has_css_class("bar-row") {
            return Some(w);
        }
        current = w.parent();
    }
    None
}

fn set_anchor_active(widget: &gtk4::Widget, active: bool) {
    if active {
        widget.add_css_class("popup-open");
        widget.add_css_class("active");
        if let Some(bar_row) = find_bar_row_ancestor(widget) {
            bar_row.add_css_class("has-open-popup");
        }
    } else {
        widget.remove_css_class("popup-open");
        widget.remove_css_class("active");
        if let Some(bar_row) = find_bar_row_ancestor(widget) {
            bar_row.remove_css_class("has-open-popup");
        }
    }
}

fn is_anchor_held_by_active(
    surfaces: &HashMap<usize, PopupEntry>,
    exclude_id: usize,
    anchor: &gtk4::Widget,
) -> bool {
    surfaces.iter().any(|(other_id, other)| {
        *other_id != exclude_id
            && !other.closing
            && !other.destroying
            && other
                .anchor
                .as_ref()
                .and_then(|w| w.upgrade())
                .is_some_and(|w| w == *anchor)
    })
}

fn take_unshared_anchor(
    entry: &mut PopupEntry,
    surfaces: &HashMap<usize, PopupEntry>,
) -> Option<gtk4::Widget> {
    let anc = entry.anchor.take().and_then(|w| w.upgrade())?;
    let still_held = surfaces.values().any(|other| {
        !other.closing
            && !other.destroying
            && other
                .anchor
                .as_ref()
                .and_then(|w| w.upgrade())
                .is_some_and(|w| w == anc)
    });
    if still_held { None } else { Some(anc) }
}

fn apply_style_class(window: &gtk4::ApplicationWindow, style_cls: &str) {
    for s in ["shell-sea_glass", "shell-glass", "shell-solid", "shell-minimal"] {
        window.remove_css_class(s);
    }
    window.add_css_class(style_cls);
}

fn close_backdrops(backdrops: Vec<gtk4::ApplicationWindow>) {
    for bd in backdrops {
        bd.set_child(None::<&gtk4::Widget>);
        bd.close();
    }
}

fn surface_id(window: &gtk4::ApplicationWindow) -> usize {
    glib::translate::ToGlibPtr::<'_, *mut gtk4::ffi::GtkApplicationWindow>::to_glib_none(window).0
        as usize
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn inspect_stats_default_is_zeroed() {
        let stats = PopupInspectStats::default();
        assert_eq!(stats.windows, 0);
        assert_eq!(stats.live, 0);
        assert_eq!(stats.pending, 0);
        assert_eq!(stats.dark_ink, 0);
        assert_eq!(stats.light_ink, 0);
    }

    #[test]
    fn card_height_reserve_matches_shell_contract() {
        assert_eq!(DEFAULT_CARD_WIDTH, 360);
        assert_eq!(CALENDAR_CARD_HEIGHT_RESERVE, 88);
    }
}
