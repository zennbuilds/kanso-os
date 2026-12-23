//! Floating top-right notification toast stack (`glass-notification`).

use std::cell::{Cell, RefCell};
use std::path::{Path, PathBuf};
use std::rc::Rc;

use gdk4::prelude::*;
use glib::SignalHandlerId;
use gtk4::prelude::*;

use crate::config::preferences::{BarPosition, ShellPreferences};
use crate::config::theme::{Palette, resolve_icon};
use crate::platform::hyprland::HyprlandClient;
use crate::platform::layer::{self, LayerConfig, PREVIEW_TOP_OFFSET};
use crate::platform::material::{MaterialClient, MaterialParams};
use crate::platform::paths::RepoPaths;
use crate::state::notifications::{
    NotificationCallbacks, NotificationItem, NotificationServer,
};
use crate::ui::inlay::{InlayIcon, shared_lighting};
use crate::ui::motion::{MotionPolicy, bind_reduced_motion_class};

pub const MAX_VISIBLE_TOASTS: usize = 4;
pub const TOAST_WIDTH: i32 = 360;
pub const TOAST_BASE_TOP: i32 = 72;
pub const TOAST_GAP: i32 = 10;
pub const TOAST_MARGIN_RIGHT: i32 = 12;
pub const TOAST_FALLBACK_HEIGHT: i32 = 150;

fn toast_zone(position: BarPosition) -> i32 {
    // Let layer shell place the top-right toast inside the right bar's reservation.
    if position == BarPosition::Right {
        0
    } else {
        -1
    }
}

pub type DismissCallback = Rc<dyn Fn()>;
pub enum NotificationClick<'a> {
    Default,
    BringUp,
    AppAction(&'a str),
}

pub type ActionCallback = Rc<dyn Fn(NotificationClick<'_>)>;
pub type WindowCheck = Rc<dyn Fn(Box<dyn FnOnce(bool)>)>;
pub type SyncCallback = Rc<dyn Fn()>;

/// Compute vertical `TOP` layer margins for stacked notification toasts.
///
/// Measured positive heights determine exact stack offsets so tall toasts never
/// overlap; unmeasured heights (`<= 0`) fall back to `TOAST_FALLBACK_HEIGHT`.
pub fn compute_toast_stack_tops(heights: &[i32], preview: bool) -> Vec<i32> {
    let mut y = TOAST_BASE_TOP + if preview { PREVIEW_TOP_OFFSET } else { 0 };
    let mut tops = Vec::with_capacity(heights.len());
    for &h in heights {
        tops.push(y);
        let effective = if h > 0 { h } else { TOAST_FALLBACK_HEIGHT };
        y += effective + TOAST_GAP;
    }
    tops
}

/// Select the best available vertical extent for a toast window.
pub fn resolve_toast_height(allocated_h: i32, surface_h: i32, measured_nat_h: i32) -> i32 {
    if allocated_h > 0 {
        allocated_h
    } else if surface_h > 0 {
        surface_h
    } else if measured_nat_h > 0 {
        measured_nat_h
    } else {
        TOAST_FALLBACK_HEIGHT
    }
}

/// Build a themed inlay close/dismiss icon button matching bar/shell icon resolution and size.
pub fn build_close_icon_button(
    tooltip: &str,
    palette: &Palette,
    themes_dir: &Path,
    icon_size: i32,
) -> gtk4::Button {
    let icon = InlayIcon::with_lighting(shared_lighting());
    icon.set_from_gicon(&resolve_icon("window-close-symbolic", palette, themes_dir));
    icon.set_pixel_size(icon_size);
    let btn = gtk4::Button::builder()
        .child(&icon)
        .tooltip_text(tooltip)
        .build();
    btn.update_property(&[gtk4::accessible::Property::Label(tooltip)]);
    btn
}

/// Build a GTK notification card shared between floating toasts and the notification center.
#[allow(clippy::too_many_arguments)]
pub fn build_notification_card(
    item: &NotificationItem,
    in_history: bool,
    palette: &Palette,
    themes_dir: &Path,
    icon_size: i32,
    on_dismiss: DismissCallback,
    on_action: ActionCallback,
    check_window: WindowCheck,
) -> gtk4::Overlay {
    let overlay = gtk4::Overlay::new();
    let card = gtk4::Box::new(gtk4::Orientation::Vertical, 8);
    overlay.set_child(Some(&card));
    card.add_css_class("notification-card");
    if in_history {
        card.add_css_class("notification-history-item");
    }

    let header = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
    let app_name = if item.app.is_empty() {
        "Notification"
    } else {
        &item.app
    };
    let app_label = gtk4::Label::new(Some(app_name));
    app_label.set_xalign(0.0);
    app_label.set_hexpand(true);
    app_label.add_css_class("muted");
    header.append(&app_label);

    let dismiss_btn = build_close_icon_button("Dismiss notification", palette, themes_dir, icon_size);
    dismiss_btn.add_css_class("popup-icon-button");
    dismiss_btn.connect_clicked(move |_| {
        on_dismiss();
    });
    if !item.resident {
        header.append(&dismiss_btn);
    }
    card.append(&header);

    let text = gtk4::Box::new(gtk4::Orientation::Vertical, 6);
    let summary = gtk4::Label::new(Some(&item.summary));
    summary.set_xalign(0.0);
    summary.set_wrap(true);
    summary.set_max_width_chars(38);
    summary.add_css_class("notification-title");
    text.append(&summary);

    if !item.body.is_empty() {
        let body = gtk4::Label::new(Some(&item.body));
        body.set_xalign(0.0);
        body.set_wrap(true);
        body.set_max_width_chars(40);
        body.set_lines(6);
        body.set_ellipsize(gtk4::pango::EllipsizeMode::End);
        text.append(&body);
    }

    if let Some(pct) = item.progress {
        let prog_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
        prog_row.set_valign(gtk4::Align::Center);
        let bar = gtk4::ProgressBar::new();
        bar.add_css_class("notification-progress");
        bar.set_hexpand(true);
        bar.set_valign(gtk4::Align::Center);
        bar.set_fraction(f64::from(pct.min(100)) / 100.0);

        let pct_lbl = gtk4::Label::new(Some(&format!("{}%", pct.min(100))));
        pct_lbl.add_css_class("notification-progress-pct");
        pct_lbl.set_xalign(1.0);
        pct_lbl.set_width_chars(4);
        pct_lbl.set_valign(gtk4::Align::Center);

        prog_row.append(&bar);
        prog_row.append(&pct_lbl);
        text.append(&prog_row);
    }

    if item.sender.is_some() || item.actions.iter().any(|(key, _)| key == "default") {
        let open = gtk4::Button::builder().child(&text).hexpand(true).build();
        open.add_css_class("notification-open");
        open.update_property(&[gtk4::accessible::Property::Label(&item.summary)]);
        open.set_cursor_from_name(Some("pointer"));
        let action = Rc::clone(&on_action);
        open.connect_clicked(move |_| action(NotificationClick::Default));
        card.append(&open);
    } else {
        card.append(&text);
    }

    if item.actions.iter().any(|(key, _)| key != "default") && (!in_history || item.resident) {
        let actions_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
        for (key, label) in item.actions.iter().filter(|(key, _)| key != "default") {
            let btn = gtk4::Button::with_label(label);
            let key_owned = key.clone();
            let cb = Rc::clone(&on_action);
            btn.connect_clicked(move |_| {
                cb(NotificationClick::AppAction(&key_owned));
            });
            actions_row.append(&btn);
        }
        card.append(&actions_row);
    }

    if item.sender.is_some() {
        card.add_css_class("notification-with-source");
        let bring_up = gtk4::Button::builder()
            .label("Bring up")
            .halign(gtk4::Align::End)
            .valign(gtk4::Align::End)
            .margin_end(12)
            .margin_bottom(4)
            .focusable(false)
            .can_target(false)
            .build();
        bring_up.add_css_class("notification-bring-up");
        bring_up.set_cursor_from_name(Some("pointer"));
        bring_up.connect_clicked(move |_| on_action(NotificationClick::BringUp));
        overlay.add_overlay(&bring_up);

        let motion = gtk4::EventControllerMotion::new();
        let request = Rc::new(Cell::new(0u64));
        let leave_request = Rc::clone(&request);
        let leave_button = bring_up.downgrade();
        motion.connect_leave(move |_| {
            leave_request.set(leave_request.get().wrapping_add(1));
            if let Some(button) = leave_button.upgrade() {
                button.set_can_target(false);
                button.remove_css_class("shown");
            }
        });
        let enter_button = bring_up.downgrade();
        motion.connect_enter(move |_, _, _| {
            let generation = request.get().wrapping_add(1);
            request.set(generation);
            let current = Rc::clone(&request);
            let button = enter_button.clone();
            check_window(Box::new(move |available| {
                if current.get() == generation && available && let Some(button) = button.upgrade() {
                    button.set_can_target(true);
                    button.add_css_class("shown");
                }
            }));
        });
        overlay.add_controller(motion);
    }

    overlay
}

struct ToastEntry {
    id: u32,
    window: gtk4::ApplicationWindow,
    measured_nat_h: Rc<Cell<i32>>,
    layout_h: Rc<Cell<i32>>,
    motion_policy: Option<MotionPolicy>,
    surface_layout_signal: Option<(glib::WeakRef<gdk4::Surface>, SignalHandlerId)>,
}

struct ToastState {
    app: gtk4::Application,
    primary_monitor: Option<gdk4::Monitor>,
    prefs: ShellPreferences,
    palette: Palette,
    themes_dir: PathBuf,
    preview: bool,
    material: Rc<MaterialClient>,
    hypr: Option<HyprlandClient>,
    dnd: bool,
    entries: Vec<ToastEntry>,
}

/// Manages up to `MAX_VISIBLE_TOASTS` floating top-right `glass-notification` surfaces.
#[derive(Clone)]
pub struct ToastManager {
    state: Rc<RefCell<ToastState>>,
}

impl ToastManager {
    pub fn new(
        app: &gtk4::Application,
        primary_monitor: Option<gdk4::Monitor>,
        prefs: ShellPreferences,
        palette: Palette,
        preview: bool,
        material: Rc<MaterialClient>,
        hypr: Option<HyprlandClient>,
    ) -> Self {
        Self {
            state: Rc::new(RefCell::new(ToastState {
                app: app.clone(),
                primary_monitor,
                prefs,
                palette,
                themes_dir: RepoPaths::resolve().themes_dir,
                preview,
                material,
                hypr,
                dnd: false,
                entries: Vec::new(),
            })),
        }
    }

    pub fn set_primary_monitor(&self, monitor: Option<gdk4::Monitor>) {
        let windows: Vec<gtk4::ApplicationWindow> = {
            let mut st = self.state.borrow_mut();
            if st.primary_monitor == monitor {
                return;
            }
            st.primary_monitor = monitor.clone();
            st.entries.iter().map(|e| e.window.clone()).collect()
        };
        let position = self.state.borrow().prefs.position_for_display(
            monitor.as_ref().and_then(|mon| mon.connector()).as_deref().unwrap_or_default(),
        );
        for win in windows {
            gtk4_layer_shell::LayerShell::set_monitor(&win, monitor.as_ref());
            layer::set_exclusive_zone(&win, toast_zone(position));
        }
    }

    pub fn update_visuals(&self, prefs: ShellPreferences, palette: Palette) {
        let (windows, material, hypr, monitor) = {
            let mut st = self.state.borrow_mut();
            st.prefs = prefs.clone();
            st.palette = palette;
            let style_cls = format!("shell-{}", prefs.style);
            let mut wins = Vec::with_capacity(st.entries.len());
            for entry in &st.entries {
                for s in ["shell-sea_glass", "shell-glass", "shell-solid", "shell-minimal"] {
                    entry.window.remove_css_class(s);
                }
                entry.window.add_css_class(&style_cls);
                if prefs.contour {
                    entry.window.remove_css_class("no-contour");
                } else {
                    entry.window.add_css_class("no-contour");
                }
                wins.push(entry.window.clone());
            }
            (wins, Rc::clone(&st.material), st.hypr.clone(), st.primary_monitor.clone())
        };

        let attach_material = prefs.style == "glass" && prefs.translucent;
        let position = prefs.position_for_display(
            monitor.as_ref().and_then(|mon| mon.connector()).as_deref().unwrap_or_default(),
        );
        for win in windows {
            layer::set_exclusive_zone(&win, toast_zone(position));
            if attach_material {
                material.attach(
                    &win,
                    &prefs.style,
                    prefs.translucent,
                    MaterialParams::shell_popup(),
                    hypr.as_ref(),
                );
            } else {
                material.release_window(&win);
            }
        }
    }

    pub fn set_dnd(&self, dnd: bool) {
        self.state.borrow_mut().dnd = dnd;
        if dnd {
            self.hide_all();
        }
    }

    pub fn visible_count(&self) -> usize {
        self.state.borrow().entries.len()
    }

    pub fn active_ids(&self) -> Vec<u32> {
        self.state.borrow().entries.iter().map(|e| e.id).collect()
    }

    /// Display or replace a floating toast notification on the primary monitor.
    pub fn show(
        &self,
        item: &NotificationItem,
        on_dismiss: DismissCallback,
        on_action: ActionCallback,
        check_window: WindowCheck,
    ) {
        if self.state.borrow().dnd {
            return;
        }

        // Update an already-visible toast in place (zero window teardown/flicker on progress updates).
        let existing = {
            let st = self.state.borrow();
            st.entries.iter().find(|e| e.id == item.id).map(|e| {
                (
                    e.window.clone(),
                    Rc::clone(&e.measured_nat_h),
                    st.palette.clone(),
                    st.themes_dir.clone(),
                    st.prefs.icon_size,
                )
            })
        };
        if let Some((window, measured_nat_h, palette, themes_dir, icon_size)) = existing {
            let card = build_notification_card(
                item,
                false,
                &palette,
                &themes_dir,
                icon_size,
                on_dismiss,
                on_action,
                check_window,
            );
            let (_, nat_h, _, _) = card.measure(gtk4::Orientation::Vertical, TOAST_WIDTH);
            measured_nat_h.set(nat_h.max(0));
            window.set_child(Some(&card));
            self.reposition();
            return;
        }

        // Enforce max 4 visible toasts by evicting the oldest entry (preferring non-resident).
        loop {
            let oldest = {
                let st = self.state.borrow();
                if st.entries.len() >= MAX_VISIBLE_TOASTS {
                    st.entries.first().map(|e| e.id)
                } else {
                    None
                }
            };
            let Some(oldest_id) = oldest else {
                break;
            };
            self.hide(oldest_id);
        }

        let (app, monitor, prefs, palette, themes_dir, preview, material, hypr) = {
            let st = self.state.borrow();
            (
                st.app.clone(),
                st.primary_monitor.clone(),
                st.prefs.clone(),
                st.palette.clone(),
                st.themes_dir.clone(),
                st.preview,
                st.material.clone(),
                st.hypr.clone(),
            )
        };

        let window = gtk4::ApplicationWindow::builder()
            .application(&app)
            .decorated(false)
            .title("glass-notification")
            .build();
        window.add_css_class("glass-shell");
        window.add_css_class(&format!("shell-{}", prefs.style));
        window.add_css_class("glass-notification");
        if !prefs.contour {
            window.add_css_class("no-contour");
        }

        let mut cfg = LayerConfig::notification(TOAST_BASE_TOP, preview);
        cfg.margins.right = TOAST_MARGIN_RIGHT;
        cfg.exclusive_zone = toast_zone(prefs.position_for_display(
            monitor.as_ref().and_then(|mon| mon.connector()).as_deref().unwrap_or_default(),
        ));
        layer::init_layer_window(&window, monitor.as_ref(), &cfg);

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
        window.set_default_size(TOAST_WIDTH, -1);

        let card = build_notification_card(
            item,
            false,
            &palette,
            &themes_dir,
            prefs.icon_size,
            on_dismiss,
            on_action,
            check_window,
        );
        let (_, nat_h, _, _) = card.measure(gtk4::Orientation::Vertical, TOAST_WIDTH);
        let measured_nat_h = Rc::new(Cell::new(nat_h.max(0)));
        let layout_h = Rc::new(Cell::new(0));
        window.set_child(Some(&card));

        let entry_id = item.id;
        let weak_mgr = Rc::downgrade(&self.state);
        let layout_h_map = Rc::clone(&layout_h);
        window.connect_map(move |win| {
            let Some(surface) = win.surface() else {
                return;
            };
            let mgr_layout = weak_mgr.clone();
            let win_weak = win.downgrade();
            let h_cell = Rc::clone(&layout_h_map);
            let sig_id = surface.connect_layout(move |surf, _w, h| {
                let win_h = win_weak.upgrade().map(|w| w.height()).unwrap_or(0);
                let next_h = win_h.max(h).max(surf.height());
                if next_h > 0 && next_h != h_cell.get() {
                    h_cell.set(next_h);
                    if let Some(rc) = mgr_layout.upgrade() {
                        ToastManager { state: rc }.reposition();
                    }
                }
            });

            if let Some(rc) = weak_mgr.upgrade() {
                let mut st = rc.borrow_mut();
                if let Some(entry) = st.entries.iter_mut().find(|e| e.id == entry_id) {
                    entry.surface_layout_signal = Some((surface.downgrade(), sig_id));
                } else {
                    surface.disconnect(sig_id);
                }
            }

            let mgr_idle = weak_mgr.clone();
            glib::idle_add_local_once(move || {
                if let Some(rc) = mgr_idle.upgrade() {
                    ToastManager { state: rc }.reposition();
                }
            });
        });

        let weak_mgr_dh = Rc::downgrade(&self.state);
        window.connect_default_height_notify(move |_| {
            if let Some(rc) = weak_mgr_dh.upgrade() {
                ToastManager { state: rc }.reposition();
            }
        });

        self.state.borrow_mut().entries.push(ToastEntry {
            id: entry_id,
            window: window.clone(),
            measured_nat_h,
            layout_h,
            motion_policy: Some(motion_policy),
            surface_layout_signal: None,
        });

        self.reposition();
        window.present();
    }

    /// Recompute and apply vertical `TOP` margins for all visible toasts using actual laid-out heights.
    pub fn reposition(&self) {
        let (preview, snapshot): (bool, Vec<(gtk4::ApplicationWindow, i32)>) = {
            let st = self.state.borrow();
            let items = st
                .entries
                .iter()
                .map(|entry| {
                    let alloc_h = entry.window.height();
                    let surf_h = entry
                        .window
                        .surface()
                        .map(|s| s.height())
                        .unwrap_or(0)
                        .max(entry.layout_h.get());
                    let h = resolve_toast_height(alloc_h, surf_h, entry.measured_nat_h.get());
                    (entry.window.clone(), h)
                })
                .collect();
            (st.preview, items)
        };

        let heights: Vec<i32> = snapshot.iter().map(|(_, h)| *h).collect();
        let tops = compute_toast_stack_tops(&heights, preview);
        for ((window, _), top_y) in snapshot.into_iter().zip(tops) {
            layer::set_margins(&window, top_y, TOAST_MARGIN_RIGHT, 0, TOAST_MARGIN_RIGHT);
        }
    }

    /// Hide and destroy a single floating toast without altering stored notification history.
    pub fn hide(&self, id: u32) {
        let removed = {
            let mut st = self.state.borrow_mut();
            st.entries
                .iter()
                .position(|e| e.id == id)
                .map(|idx| (st.entries.remove(idx), st.material.clone()))
        };
        if let Some((mut entry, material)) = removed {
            cleanup_entry(&mut entry, &material);
            self.reposition();
        }
    }

    /// Hide all currently visible floating toast windows.
    pub fn hide_all(&self) {
        let (mut entries, material) = {
            let mut st = self.state.borrow_mut();
            let entries = std::mem::take(&mut st.entries);
            (entries, st.material.clone())
        };
        for entry in &mut entries {
            cleanup_entry(entry, &material);
        }
    }

    /// Tear down all active toast windows during shutdown.
    pub fn release(&self) {
        self.hide_all();
    }
}

fn cleanup_entry(entry: &mut ToastEntry, material: &MaterialClient) {
    if let Some((surf_weak, sig_id)) = entry.surface_layout_signal.take()
        && let Some(surface) = surf_weak.upgrade()
    {
        surface.disconnect(sig_id);
    }
    if let Some(policy) = entry.motion_policy.take() {
        policy.close();
    }
    material.release_window(&entry.window);
    gtk4::prelude::GtkWindowExt::set_focus(&entry.window, None::<&gtk4::Widget>);
    entry.window.set_child(None::<&gtk4::Widget>);
    entry.window.close();
}

/// Build [`NotificationCallbacks`] connecting [`NotificationServer`] events to [`ToastManager`],
/// an optional live-refresh hook (e.g. notification center), and a bar indicator sync callback.
pub fn wire_notification_callbacks<F>(
    server_slot: Rc<RefCell<Option<Rc<NotificationServer>>>>,
    toasts: &ToastManager,
    refresh_center: F,
    on_sync: SyncCallback,
) -> NotificationCallbacks
where
    F: Fn() + 'static,
{
    let refresh_rc: Rc<dyn Fn()> = Rc::new(refresh_center);

    let toasts_notify = toasts.clone();
    let srv_notify = Rc::clone(&server_slot);
    let refresh_notify = Rc::clone(&refresh_rc);
    let sync_notify = Rc::clone(&on_sync);
    let on_notify = Box::new(move |item: &NotificationItem, dnd: bool| {
        if !dnd {
            let id = item.id;
            let srv_d = Rc::clone(&srv_notify);
            let dismiss_cb: DismissCallback = Rc::new(move || {
                if let Some(srv) = srv_d.borrow().as_ref() {
                    srv.dismiss(id);
                }
            });
            let srv_a = Rc::clone(&srv_notify);
            let action_cb: ActionCallback = Rc::new(move |action| {
                if let Some(srv) = srv_a.borrow().as_ref() {
                    match action {
                        NotificationClick::Default => srv.activate(id, true, || {}),
                        NotificationClick::BringUp => srv.activate(id, false, || {}),
                        NotificationClick::AppAction(key) => srv.invoke_action(id, key),
                    }
                }
            });
            let srv_w = Rc::clone(&srv_notify);
            let check_window: WindowCheck = Rc::new(move |report| {
                if let Some(srv) = srv_w.borrow().as_ref() {
                    srv.check_sender_window(id, report);
                }
            });
            toasts_notify.show(item, dismiss_cb, action_cb, check_window);
        }
        refresh_notify();
        sync_notify();
    });

    let toasts_close = toasts.clone();
    let refresh_close = Rc::clone(&refresh_rc);
    let sync_close = Rc::clone(&on_sync);
    let on_close = Box::new(move |id: u32, _reason: u32| {
        toasts_close.hide(id);
        refresh_close();
        sync_close();
    });

    let toasts_clear = toasts.clone();
    let refresh_clear = Rc::clone(&refresh_rc);
    let sync_clear = Rc::clone(&on_sync);
    let on_clear = Box::new(move || {
        toasts_clear.hide_all();
        refresh_clear();
        sync_clear();
    });

    let toasts_dnd = toasts.clone();
    let refresh_dnd = Rc::clone(&refresh_rc);
    let sync_dnd = Rc::clone(&on_sync);
    let on_dnd_change = Box::new(move |dnd: bool| {
        toasts_dnd.set_dnd(dnd);
        refresh_dnd();
        sync_dnd();
    });

    let sync_dur = Rc::clone(&on_sync);
    let on_duration_change = Box::new(move |_ms: u32| {
        sync_dur();
    });

    NotificationCallbacks {
        on_notify: Some(on_notify),
        on_close: Some(on_close),
        on_clear: Some(on_clear),
        on_dnd_change: Some(on_dnd_change),
        on_duration_change: Some(on_duration_change),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn stack_tops_use_measured_heights_to_prevent_tall_overlap() {
        let tops = compute_toast_stack_tops(&[240, 110, 180], false);
        assert_eq!(tops, vec![72, 322, 442]);

        let preview_tops = compute_toast_stack_tops(&[240, 110], true);
        assert_eq!(preview_tops, vec![134, 384]);
    }

    #[test]
    fn stack_tops_fall_back_only_when_height_unmeasured() {
        let tops = compute_toast_stack_tops(&[0, -1, 90], false);
        // Unmeasured items reserve 150px + 10px gap; measured 90px item uses 90px.
        assert_eq!(tops, vec![72, 232, 392]);
    }

    #[test]
    fn resolve_toast_height_prefers_allocated_then_surface_then_measured() {
        assert_eq!(resolve_toast_height(260, 200, 180), 260);
        assert_eq!(resolve_toast_height(0, 215, 180), 215);
        assert_eq!(resolve_toast_height(0, 0, 180), 180);
        assert_eq!(resolve_toast_height(0, 0, 0), TOAST_FALLBACK_HEIGHT);
    }
}
