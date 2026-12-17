//! Analytical damped spring solver, motion tokens, and reduced-motion binding.

use std::cell::RefCell;
use std::rc::Rc;

use gio::prelude::*;
use glib::SignalHandlerId;
use gtk4::prelude::*;

pub const CENTER_WIDTH_MIN: i32 = 180;
pub const CENTER_WIDTH_MAX: i32 = 360;

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SpringSpec {
    pub stiffness: f64,
    pub damping: f64,
    pub value_tolerance: f64,
    pub velocity_tolerance: f64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SpringKind {
    Selection,
    CenterWidth,
    CompanionPosition,
    CompanionScale,
    PopupMorph,
    DotSlide,
    DotPopup,
}

pub const SPRINGS_SELECTION: SpringSpec = SpringSpec {
    stiffness: 260.0,
    damping: 19.0,
    value_tolerance: 0.12,
    velocity_tolerance: 0.45,
};

pub const SPRINGS_CENTER_WIDTH: SpringSpec = SpringSpec {
    stiffness: 260.0,
    damping: 19.0,
    value_tolerance: 0.12,
    velocity_tolerance: 0.45,
};

pub const SPRINGS_COMPANION_POSITION: SpringSpec = SpringSpec {
    stiffness: 250.0,
    damping: 26.0,
    value_tolerance: 0.10,
    velocity_tolerance: 0.50,
};

pub const SPRINGS_COMPANION_SCALE: SpringSpec = SpringSpec {
    stiffness: 250.0,
    damping: 26.0,
    value_tolerance: 0.002,
    velocity_tolerance: 0.008,
};

pub const SPRINGS_POPUP_MORPH: SpringSpec = SpringSpec {
    stiffness: 380.0,
    damping: 28.0,
    value_tolerance: 0.002,
    velocity_tolerance: 0.008,
};

/// Overdamped/critically-damped precision rail slide for Dot bar transitions (zero bounce).
pub const SPRINGS_DOT_SLIDE: SpringSpec = SpringSpec {
    stiffness: 420.0,
    damping: 42.0,
    value_tolerance: 0.12,
    velocity_tolerance: 0.45,
};

/// Overdamped/critically-damped clean slide for Dot popout cards (zero overshoot).
pub const SPRINGS_DOT_POPUP: SpringSpec = SpringSpec {
    stiffness: 480.0,
    damping: 45.0,
    value_tolerance: 0.002,
    velocity_tolerance: 0.008,
};

pub fn spring_spec(kind: SpringKind) -> SpringSpec {
    match kind {
        SpringKind::Selection => SPRINGS_SELECTION,
        SpringKind::CenterWidth => SPRINGS_CENTER_WIDTH,
        SpringKind::CompanionPosition => SPRINGS_COMPANION_POSITION,
        SpringKind::CompanionScale => SPRINGS_COMPANION_SCALE,
        SpringKind::PopupMorph => SPRINGS_POPUP_MORPH,
        SpringKind::DotSlide => SPRINGS_DOT_SLIDE,
        SpringKind::DotPopup => SPRINGS_DOT_POPUP,
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TransitionKind {
    Direct,
    ContentChange,
    PageChange,
}

pub const TRANSITION_DIRECT_MS: u32 = 90;
pub const TRANSITION_CONTENT_CHANGE_MS: u32 = 145;
pub const TRANSITION_PAGE_CHANGE_MS: u32 = 155;

pub fn transition_duration(kind: TransitionKind, animations: bool) -> u32 {
    if !animations {
        return 0;
    }
    match kind {
        TransitionKind::Direct => TRANSITION_DIRECT_MS,
        TransitionKind::ContentChange => TRANSITION_CONTENT_CHANGE_MS,
        TransitionKind::PageChange => TRANSITION_PAGE_CHANGE_MS,
    }
}

/// Bound the center region's pixel target; empty/companion-only is zero.
pub fn center_width_target(natural_width: f64, has_content: bool) -> Result<i32, &'static str> {
    if !has_content {
        return Ok(0);
    }
    if !natural_width.is_finite() {
        return Err("center width must be finite");
    }
    let ceiled = natural_width.ceil() as i32;
    Ok(ceiled.clamp(CENTER_WIDTH_MIN, CENTER_WIDTH_MAX))
}

/// Exact damped spring with velocity-preserving target retargeting.
#[derive(Debug, Clone, PartialEq)]
pub struct Spring {
    pub value: f64,
    pub target: f64,
    pub velocity: f64,
    pub stiffness: f64,
    pub damping: f64,
    pub value_tolerance: f64,
    pub velocity_tolerance: f64,
}

impl Spring {
    pub fn new(value: f64, spec: SpringSpec) -> Result<Self, &'static str> {
        let all = [
            value,
            spec.stiffness,
            spec.damping,
            spec.value_tolerance,
            spec.velocity_tolerance,
        ];
        if !all.iter().all(|v| v.is_finite()) {
            return Err("spring values must be finite");
        }
        if !(spec.stiffness > 0.0
            && spec.stiffness <= 10_000.0
            && spec.damping > 0.0
            && spec.damping <= 200.0)
        {
            return Err("spring stiffness must be in (0, 10000] and damping in (0, 200]");
        }
        if spec.value_tolerance <= 0.0 || spec.velocity_tolerance <= 0.0 {
            return Err("spring tolerances must be positive");
        }
        Ok(Self {
            value,
            target: value,
            velocity: 0.0,
            stiffness: spec.stiffness,
            damping: spec.damping,
            value_tolerance: spec.value_tolerance,
            velocity_tolerance: spec.velocity_tolerance,
        })
    }

    pub fn from_profile(value: f64, kind: SpringKind) -> Self {
        let spec = spring_spec(kind);
        Self {
            value: if value.is_finite() { value } else { 0.0 },
            target: if value.is_finite() { value } else { 0.0 },
            velocity: 0.0,
            stiffness: spec.stiffness,
            damping: spec.damping,
            value_tolerance: spec.value_tolerance,
            velocity_tolerance: spec.velocity_tolerance,
        }
    }

    pub fn set_profile(&mut self, kind: SpringKind) {
        let spec = spring_spec(kind);
        self.stiffness = spec.stiffness;
        self.damping = spec.damping;
        self.value_tolerance = spec.value_tolerance;
        self.velocity_tolerance = spec.velocity_tolerance;
    }

    pub fn retarget(&mut self, target: f64) {
        if target.is_finite() {
            self.target = target;
        }
    }

    pub fn snap(&mut self, target: f64) {
        if target.is_finite() {
            self.value = target;
            self.target = target;
            self.velocity = 0.0;
        }
    }

    pub fn is_moving(&self) -> bool {
        (self.value - self.target).abs() >= self.value_tolerance
            || self.velocity.abs() >= self.velocity_tolerance
    }

    /// Solve the closed-form response over `seconds`. Returns `true` if still moving.
    pub fn step(&mut self, seconds: f64) -> bool {
        if !seconds.is_finite() {
            self.snap(self.target);
            return false;
        }
        if seconds <= 0.0 {
            return self.is_moving();
        }
        if seconds > 0.5 {
            self.snap(self.target);
            return false;
        }

        let alpha = self.damping / 2.0;
        let stiffness = self.stiffness;
        let mut offset = self.value - self.target;
        let mut velocity = self.velocity;
        let discriminant = alpha * alpha - stiffness;

        if discriminant < -1e-9 {
            // Underdamped
            let frequency = (-discriminant).sqrt();
            let phase = frequency * seconds;
            let decay = (-alpha * seconds).exp();
            let coefficient = (velocity + alpha * offset) / frequency;
            let position = offset * phase.cos() + coefficient * phase.sin();
            let speed =
                -offset * frequency * phase.sin() + coefficient * frequency * phase.cos();
            offset = decay * position;
            velocity = decay * (speed - alpha * position);
        } else if discriminant <= 1e-9 {
            // Critically damped
            let decay = (-alpha * seconds).exp();
            let coefficient = velocity + alpha * offset;
            let position = offset + coefficient * seconds;
            let speed = coefficient - alpha * position;
            offset = decay * position;
            velocity = decay * speed;
        } else {
            // Overdamped
            let root = discriminant.sqrt();
            let fast = -alpha - root;
            let slow = -alpha + root;
            let fast_weight = (velocity - slow * offset) / (fast - slow);
            let slow_weight = offset - fast_weight;
            let fast_term = fast_weight * (fast * seconds).exp();
            let slow_term = slow_weight * (slow * seconds).exp();
            offset = fast_term + slow_term;
            velocity = fast * fast_term + slow * slow_term;
        }

        self.value = self.target + offset;
        self.velocity = velocity;
        if !self.value.is_finite() || !self.velocity.is_finite() || !self.is_moving() {
            self.snap(self.target);
            return false;
        }
        true
    }
}

fn desktop_interface_settings() -> Option<gio::Settings> {
    let source = gio::SettingsSchemaSource::default()?;
    source.lookup("org.gnome.desktop.interface", true)?;
    Some(gio::Settings::new("org.gnome.desktop.interface"))
}

/// Evaluate effective animation preference from GTK Settings and GNOME desktop GSettings.
pub fn animations_enabled(
    gtk_settings: Option<&gtk4::Settings>,
    desktop_prefs: Option<&gio::Settings>,
) -> bool {
    let gtk_enabled = gtk_settings
        .map(|s| s.is_gtk_enable_animations())
        .unwrap_or(false);
    let desktop_enabled = desktop_prefs
        .map(|p| p.boolean("enable-animations"))
        .unwrap_or(true);
    gtk_enabled && desktop_enabled
}

/// Evaluate effective animation preference using default display `gtk4::Settings` + GSettings.
pub fn default_animations_enabled() -> bool {
    let gtk_settings = gtk4::Settings::default();
    let desktop_prefs = desktop_interface_settings();
    animations_enabled(gtk_settings.as_ref(), desktop_prefs.as_ref())
}

struct BindingInner {
    widget: glib::WeakRef<gtk4::Widget>,
    callback: Box<dyn Fn(bool)>,
    gtk_settings: Option<gtk4::Settings>,
    gtk_handler: Option<SignalHandlerId>,
    desktop_prefs: Option<gio::Settings>,
    desktop_handler: Option<SignalHandlerId>,
    map_handler: Option<SignalHandlerId>,
    unmap_handler: Option<SignalHandlerId>,
    closed: bool,
}

impl BindingInner {
    fn connect_sources(&mut self) {
        if self.closed || self.gtk_settings.is_some() {
            return;
        }
        let Some(settings) = gtk4::Settings::default() else {
            (self.callback)(false);
            return;
        };
        let desktop_prefs = desktop_interface_settings();
        let enabled = animations_enabled(Some(&settings), desktop_prefs.as_ref());
        self.gtk_settings = Some(settings);
        self.desktop_prefs = desktop_prefs;
        (self.callback)(enabled);
    }

    fn disconnect_sources(&mut self) {
        if let (Some(settings), Some(handler)) = (self.gtk_settings.take(), self.gtk_handler.take()) {
            settings.disconnect(handler);
        } else {
            self.gtk_settings = None;
            self.gtk_handler = None;
        }
        if let (Some(prefs), Some(handler)) = (self.desktop_prefs.take(), self.desktop_handler.take())
        {
            prefs.disconnect(handler);
        } else {
            self.desktop_prefs = None;
            self.desktop_handler = None;
        }
    }
}

/// Follow live GTK and desktop animation preference only while `widget` is mapped,
/// disconnecting all signal handlers cleanly on `unmap`, `close()`, or `Drop`.
pub struct MotionPolicy {
    inner: Rc<RefCell<BindingInner>>,
}

impl MotionPolicy {
    pub fn watch<W, F>(widget: &W, callback: F) -> Self
    where
        W: IsA<gtk4::Widget>,
        F: Fn(bool) + 'static,
    {
        let w: &gtk4::Widget = widget.upcast_ref();
        let inner = Rc::new(RefCell::new(BindingInner {
            widget: w.downgrade(),
            callback: Box::new(callback),
            gtk_settings: None,
            gtk_handler: None,
            desktop_prefs: None,
            desktop_handler: None,
            map_handler: None,
            unmap_handler: None,
            closed: false,
        }));

        let inner_map = Rc::clone(&inner);
        let map_id = w.connect_map(move |_| {
            attach_live_listeners(&inner_map);
        });

        let inner_unmap = Rc::clone(&inner);
        let unmap_id = w.connect_unmap(move |_| {
            if let Ok(mut state) = inner_unmap.try_borrow_mut() {
                state.disconnect_sources();
            }
        });

        {
            let mut state = inner.borrow_mut();
            state.map_handler = Some(map_id);
            state.unmap_handler = Some(unmap_id);
        }

        if w.is_mapped() {
            attach_live_listeners(&inner);
        } else {
            let enabled = default_animations_enabled();
            (inner.borrow().callback)(enabled);
        }

        Self { inner }
    }

    /// Explicitly disconnect all widget and settings signal handlers.
    pub fn close(&self) {
        let Ok(mut state) = self.inner.try_borrow_mut() else {
            return;
        };
        if state.closed {
            return;
        }
        state.closed = true;
        state.disconnect_sources();
        if let Some(widget) = state.widget.upgrade() {
            if let Some(id) = state.map_handler.take() {
                widget.disconnect(id);
            }
            if let Some(id) = state.unmap_handler.take() {
                widget.disconnect(id);
            }
        } else {
            state.map_handler = None;
            state.unmap_handler = None;
        }
    }
}

impl Drop for MotionPolicy {
    fn drop(&mut self) {
        self.close();
    }
}

fn attach_live_listeners(inner: &Rc<RefCell<BindingInner>>) {
    let mut should_attach = false;
    {
        let Ok(mut state) = inner.try_borrow_mut() else {
            return;
        };
        if !state.closed && state.gtk_settings.is_none() {
            state.connect_sources();
            should_attach = state.gtk_settings.is_some();
        }
    }
    if !should_attach {
        return;
    }

    let (gtk_settings, desktop_prefs) = {
        let state = inner.borrow();
        (state.gtk_settings.clone(), state.desktop_prefs.clone())
    };

    if let Some(settings) = gtk_settings {
        let inner_gtk = Rc::downgrade(inner);
        let id = settings.connect_gtk_enable_animations_notify(move |s| {
            let Some(rc) = inner_gtk.upgrade() else {
                return;
            };
            let state = rc.borrow();
            if !state.closed {
                let enabled = animations_enabled(Some(s), state.desktop_prefs.as_ref());
                (state.callback)(enabled);
            }
        });
        inner.borrow_mut().gtk_handler = Some(id);
    }

    if let Some(prefs) = desktop_prefs {
        let inner_desk = Rc::downgrade(inner);
        let id = prefs.connect_changed(Some("enable-animations"), move |p, _| {
            let Some(rc) = inner_desk.upgrade() else {
                return;
            };
            let state = rc.borrow();
            if !state.closed {
                let enabled = animations_enabled(state.gtk_settings.as_ref(), Some(p));
                (state.callback)(enabled);
            }
        });
        inner.borrow_mut().desktop_handler = Some(id);
    }
}

/// Bind a `gtk4::Revealer`'s transition duration to live reduced-motion state.
pub fn bind_revealer_transition(revealer: &gtk4::Revealer, kind: TransitionKind) -> MotionPolicy {
    let weak = revealer.downgrade();
    MotionPolicy::watch(revealer, move |enabled| {
        if let Some(r) = weak.upgrade() {
            r.set_transition_duration(transition_duration(kind, enabled));
        }
    })
}

/// Bind a `gtk4::Stack`'s transition duration to live reduced-motion state.
pub fn bind_stack_transition(stack: &gtk4::Stack, kind: TransitionKind) -> MotionPolicy {
    let weak = stack.downgrade();
    MotionPolicy::watch(stack, move |enabled| {
        if let Some(s) = weak.upgrade() {
            s.set_transition_duration(transition_duration(kind, enabled));
        }
    })
}

/// Mirror live reduced-motion preference as a CSS class (`"reduced-motion"`) on `widget`.
pub fn bind_reduced_motion_class<W: IsA<gtk4::Widget>>(
    widget: &W,
    class_name: &str,
) -> MotionPolicy {
    let weak = widget.upcast_ref::<gtk4::Widget>().downgrade();
    let cls = class_name.to_owned();
    MotionPolicy::watch(widget, move |enabled| {
        if let Some(w) = weak.upgrade() {
            if enabled {
                w.remove_css_class(&cls);
            } else {
                w.add_css_class(&cls);
            }
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn spring_underdamped_converges_and_overshoots() {
        let mut s = Spring::from_profile(0.0, SpringKind::Selection);
        s.retarget(100.0);
        let mut max_val = 0.0_f64;
        let mut steps = 0;
        while s.step(1.0 / 60.0) && steps < 600 {
            max_val = max_val.max(s.value);
            steps += 1;
        }
        assert!(!s.is_moving());
        assert!((s.value - 100.0).abs() < 1e-9);
        assert_eq!(s.velocity, 0.0);
        // Selection profile (stiffness=260, damping=19) is underdamped and overshoots slightly.
        assert!(max_val > 100.0);
    }

    #[test]
    fn spring_critically_damped_and_overdamped_converge() {
        // Critically damped: damping = 2 * sqrt(stiffness) -> 2 * 10 = 20 for stiffness=100
        let mut crit = Spring::new(
            0.0,
            SpringSpec {
                stiffness: 100.0,
                damping: 20.0,
                value_tolerance: 0.01,
                velocity_tolerance: 0.05,
            },
        )
        .expect("valid");
        crit.retarget(50.0);
        for _ in 0..300 {
            if !crit.step(1.0 / 60.0) {
                break;
            }
        }
        assert!(!crit.is_moving());
        assert!((crit.value - 50.0).abs() < 1e-9);

        // Overdamped: damping > 2 * sqrt(stiffness)
        let mut over = Spring::new(
            0.0,
            SpringSpec {
                stiffness: 100.0,
                damping: 30.0,
                value_tolerance: 0.01,
                velocity_tolerance: 0.05,
            },
        )
        .expect("valid");
        over.retarget(50.0);
        for _ in 0..600 {
            if !over.step(1.0 / 60.0) {
                break;
            }
            assert!(over.value <= 50.0 + 1e-9);
        }
        assert!(!over.is_moving());
        assert!((over.value - 50.0).abs() < 1e-9);
    }

    #[test]
    fn spring_snaps_on_large_frame_gap() {
        let mut s = Spring::from_profile(0.0, SpringKind::PopupMorph);
        s.retarget(1.0);
        assert!(!s.step(0.6));
        assert!((s.value - 1.0).abs() < 1e-9);
        assert_eq!(s.velocity, 0.0);
    }

    #[test]
    fn center_width_target_bounds() {
        assert_eq!(center_width_target(0.0, false), Ok(0));
        assert_eq!(center_width_target(50.0, true), Ok(180));
        assert_eq!(center_width_target(220.2, true), Ok(221));
        assert_eq!(center_width_target(999.0, true), Ok(360));
        assert!(center_width_target(f64::NAN, true).is_err());
    }

    #[test]
    fn transition_durations_respect_reduced_motion() {
        assert_eq!(transition_duration(TransitionKind::Direct, true), 90);
        assert_eq!(transition_duration(TransitionKind::ContentChange, true), 145);
        assert_eq!(transition_duration(TransitionKind::PageChange, true), 155);
        assert_eq!(transition_duration(TransitionKind::ContentChange, false), 0);
    }
}
