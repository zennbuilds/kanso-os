//! Directional workspace swoosh border-ring animation (`GlassPillBox`, `BarSwoosh`).

use std::cell::{Cell, RefCell};
use std::f64::consts::{FRAC_PI_2, PI};
use std::rc::{Rc, Weak};

use gtk4::prelude::*;
use gtk4::subclass::prelude::*;
use gtk4::{graphene, gsk};

use crate::config::preferences::{BarPosition, ShellPreferences};
use crate::config::theme::Palette;
use crate::ui::motion::animations_enabled;

pub const PILL_DURATION_SECS: f64 = 0.36;
pub const PILL_STAGGER_SECS: f64 = 0.11;
pub const MAX_ACTIVE_WAVES: usize = 3;

/// C1-continuous bell envelope: `E(0)=0, E'(0)=0, E(0.5)=1, E(1)=0, E'(1)=0`.
pub fn c1_bell_envelope(tau: f64) -> f64 {
    if !(0.0..=1.0).contains(&tau) {
        return 0.0;
    }
    let s = (PI * tau).sin().powi(2);
    s * (2.0 - s)
}

/// Total duration in seconds for a wave crossing `pill_count` staggered pills.
pub fn wave_total_duration(pill_count: usize) -> f64 {
    PILL_DURATION_SECS + (pill_count.saturating_sub(1) as f64) * PILL_STAGGER_SECS
}

/// Trace a rounded rectangle subpath onto a Cairo context.
pub fn rounded_rect_path(cr: &cairo::Context, x: f64, y: f64, w: f64, h: f64, radius: f64) {
    let r = radius.min(w / 2.0).min(h / 2.0).max(0.0);
    cr.new_sub_path();
    cr.arc(x + w - r, y + r, r, -FRAC_PI_2, 0.0);
    cr.arc(x + w - r, y + h - r, r, 0.0, FRAC_PI_2);
    cr.arc(x + r, y + h - r, r, FRAC_PI_2, PI);
    cr.arc(x + r, y + r, r, PI, 3.0 * FRAC_PI_2);
    cr.close_path();
}

#[derive(Debug, Clone, Copy)]
struct Wave {
    start_secs: f64,
    elapsed_secs: f64,
    direction: i8,
}

type ThemeSource = Box<dyn Fn() -> (Palette, ShellPreferences)>;

struct BarSwooshInner {
    host_window: glib::WeakRef<gtk4::Widget>,
    theme_source: Option<ThemeSource>,
    palette: Palette,
    preferences: ShellPreferences,
    pills: Vec<glib::WeakRef<gtk4::Widget>>,
    waves: Vec<Wave>,
    direction: i8,
    tau: f64,
    tick_id: Option<gtk4::TickCallbackId>,
}

/// Coordinates directional border-ring specular sweeps across bar capsules.
pub struct BarSwoosh {
    inner: RefCell<BarSwooshInner>,
}

impl Default for BarSwoosh {
    fn default() -> Self {
        Self::new(Palette::default(), ShellPreferences::default())
    }
}

impl BarSwoosh {
    pub fn new(palette: Palette, preferences: ShellPreferences) -> Self {
        Self {
            inner: RefCell::new(BarSwooshInner {
                host_window: glib::WeakRef::new(),
                theme_source: None,
                palette,
                preferences,
                pills: Vec::new(),
                waves: Vec::new(),
                direction: 1,
                tau: 0.0,
                tick_id: None,
            }),
        }
    }

    pub fn set_host_window(&self, window: Option<&impl IsA<gtk4::Widget>>) {
        self.inner
            .borrow()
            .host_window
            .set(window.map(|w| w.upcast_ref()));
    }

    pub fn set_theme(&self, palette: &Palette, preferences: &ShellPreferences, position: BarPosition) {
        let mut inner = self.inner.borrow_mut();
        inner.palette = palette.clone();
        inner.preferences = preferences.clone();
        inner.preferences.position = position;
    }

    pub fn set_theme_source(&self, source: impl Fn() -> (Palette, ShellPreferences) + 'static) {
        self.inner.borrow_mut().theme_source = Some(Box::new(source));
    }

    pub fn is_active(&self) -> bool {
        let inner = self.inner.borrow();
        !inner.waves.is_empty() || (inner.tau > 0.0 && inner.tau < 1.0)
    }

    /// Attach a `GlassPillBox` to this coordinator so border sweeps paint on `.bar-row` pills.
    pub fn register_pill(self: &Rc<Self>, pill: &GlassPillBox) {
        pill.set_swoosh(Some(Rc::downgrade(self)));
        let widget: &gtk4::Widget = pill.upcast_ref();
        let mut inner = self.inner.borrow_mut();
        inner.pills.retain(|w| w.upgrade().is_some());
        if !inner
            .pills
            .iter()
            .any(|w| w.upgrade().as_ref() == Some(widget))
        {
            let weak = glib::WeakRef::new();
            weak.set(Some(widget));
            inner.pills.push(weak);
        }
    }

    fn current_theme(&self) -> (Palette, ShellPreferences) {
        let inner = self.inner.borrow();
        if let Some(ref src) = inner.theme_source {
            src()
        } else {
            (inner.palette.clone(), inner.preferences.clone())
        }
    }

    fn live_pills(inner: &mut BarSwooshInner) -> Vec<gtk4::Widget> {
        let mut out = Vec::with_capacity(inner.pills.len());
        inner.pills.retain(|weak| {
            if let Some(w) = weak.upgrade() {
                out.push(w);
                true
            } else {
                false
            }
        });
        out
    }

    /// Only include pills that actually carry `.bar-row` (guarding continuous-mode inner boxes).
    fn ordered_pills_from(all: &[gtk4::Widget], direction: i8) -> Vec<gtk4::Widget> {
        let bordered: Vec<gtk4::Widget> = all
            .iter()
            .filter(|p| p.has_css_class("bar-row"))
            .cloned()
            .collect();
        let visible: Vec<gtk4::Widget> = bordered
            .iter()
            .filter(|p| p.is_visible() && p.is_mapped() && p.width() > 2 && p.height() > 2)
            .cloned()
            .collect();
        let mut active = if visible.is_empty() { bordered } else { visible };
        if direction < 0 {
            active.reverse();
        }
        active
    }

    /// Trigger a directional swoosh wave across registered `.bar-row` pills.
    pub fn trigger(self: &Rc<Self>, direction: i32) {
        if !animations_enabled(None, None) {
            return;
        }
        let (palette, _) = self.current_theme();
        if !palette.is_y2k_theme_or_material() {
            return;
        }
        let host_win = self.inner.borrow().host_window.upgrade();
        if host_win
            .as_ref()
            .is_some_and(|w| w.has_css_class("reduced-motion"))
        {
            return;
        }

        let dir_sign: i8 = if direction >= 0 { 1 } else { -1 };
        let tick_host = {
            let mut inner = self.inner.borrow_mut();
            inner.direction = dir_sign;
            inner.waves.push(Wave {
                start_secs: 0.0,
                elapsed_secs: 0.0,
                direction: dir_sign,
            });
            if inner.waves.len() > MAX_ACTIVE_WAVES {
                let keep_from = inner.waves.len() - MAX_ACTIVE_WAVES;
                inner.waves.drain(0..keep_from);
            }
            inner.tau = 0.01;
            if inner.tick_id.is_none() {
                let all = Self::live_pills(&mut inner);
                host_win.or_else(|| all.into_iter().find(|p| p.is_mapped()))
            } else {
                None
            }
        };

        if let Some(host) = tick_host {
            let weak_self = Rc::downgrade(self);
            let id = host.add_tick_callback(move |_, clock| {
                if let Some(swoosh) = weak_self.upgrade() {
                    swoosh.on_tick(clock)
                } else {
                    glib::ControlFlow::Break
                }
            });
            self.inner.borrow_mut().tick_id = Some(id);
        }
        self.queue_draw();
    }

    fn on_tick(&self, clock: &gdk4::FrameClock) -> glib::ControlFlow {
        let now = clock.frame_time() as f64 / 1_000_000.0;
        let flow = {
            let mut inner = self.inner.borrow_mut();
            let all = Self::live_pills(&mut inner);
            let mut alive = Vec::with_capacity(inner.waves.len());
            for mut wave in inner.waves.drain(..) {
                if wave.start_secs == 0.0 {
                    wave.start_secs = now;
                }
                let elapsed = (now - wave.start_secs).max(0.0);
                wave.elapsed_secs = elapsed;
                let n_pills = Self::ordered_pills_from(&all, wave.direction).len().max(1);
                if elapsed < wave_total_duration(n_pills) {
                    alive.push(wave);
                }
            }
            inner.waves = alive;
            if let Some(latest) = inner.waves.last().copied() {
                let n_pills = Self::ordered_pills_from(&all, latest.direction)
                    .len()
                    .max(1);
                inner.tau = (latest.elapsed_secs / wave_total_duration(n_pills)).clamp(0.001, 0.999);
                glib::ControlFlow::Continue
            } else {
                inner.tau = 0.0;
                inner.tick_id = None;
                glib::ControlFlow::Break
            }
        };
        self.queue_draw();
        flow
    }

    pub fn queue_draw(&self) {
        let to_draw: Vec<gtk4::Widget> = {
            let mut inner = self.inner.borrow_mut();
            Self::live_pills(&mut inner)
        };
        for pill in to_draw {
            if pill.is_mapped() && pill.has_css_class("bar-row") {
                pill.queue_draw();
            }
        }
    }

    fn pill_wave_states(&self, pill: &gtk4::Widget) -> Vec<(f64, i8)> {
        let mut inner = self.inner.borrow_mut();
        if !inner.waves.is_empty() {
            let all = Self::live_pills(&mut inner);
            let mut states = Vec::new();
            for wave in &inner.waves {
                let ordered = Self::ordered_pills_from(&all, wave.direction);
                if let Some(idx) = ordered.iter().position(|w| w == pill) {
                    let t_local = wave.elapsed_secs - (idx as f64) * PILL_STAGGER_SECS;
                    if t_local > 0.0 && t_local < PILL_DURATION_SECS {
                        states.push((t_local / PILL_DURATION_SECS, wave.direction));
                    }
                }
            }
            return states;
        }
        if inner.tau > 0.0 && inner.tau < 1.0 {
            return vec![(inner.tau, inner.direction)];
        }
        Vec::new()
    }

    pub fn paint_pill(&self, pill: &gtk4::Widget, snapshot: &gtk4::Snapshot) {
        // Guard continuous-mode inner boxes: only paint border rings on `.bar-row` pills.
        if !pill.has_css_class("bar-row") {
            return;
        }
        let (palette, prefs) = self.current_theme();
        if !prefs.contour {
            return;
        }
        let states = self.pill_wave_states(pill);
        if states.is_empty() {
            return;
        }

        let (bx, by, w, h, bounds) = match pill.compute_bounds(pill) {
            Some(b) if b.width() >= 2.0 && b.height() >= 2.0 => (
                f64::from(b.x()),
                f64::from(b.y()),
                f64::from(b.width()),
                f64::from(b.height()),
                b,
            ),
            _ => {
                let wf = f64::from(pill.width());
                let hf = f64::from(pill.height());
                if wf < 2.0 || hf < 2.0 {
                    return;
                }
                (
                    0.0,
                    0.0,
                    wf,
                    hf,
                    graphene::Rect::new(0.0, 0.0, wf as f32, hf as f32),
                )
            }
        };

        let pad_v = f64::from(prefs.pill_padding);
        let mut derived_bw = -by - pad_v;
        if !(0.5..=6.0).contains(&derived_bw) {
            derived_bw = if prefs.style == "sea_glass"
                || !matches!(palette.material.as_deref(), Some("y2k_v2" | "y2k_light"))
            {
                f64::from(prefs.outline_width)
            } else {
                1.0
            };
        }
        let bw = derived_bw.clamp(1.0, 6.0);

        let css_radius = if prefs.style == "sea_glass" {
            999.0
        } else {
            (16.0 + pad_v * 2.0).max(24.0)
        };
        let r = if prefs.corners == "square" {
            0.0
        } else {
            css_radius.min(w / 2.0).min(h / 2.0)
        };
        let light = palette.is_light();

        let rrect = gsk::RoundedRect::from_rect(bounds, r as f32);
        snapshot.push_rounded_clip(&rrect);
        let cr = snapshot.append_cairo(&bounds);
        cr.set_fill_rule(cairo::FillRule::EvenOdd);
        rounded_rect_path(&cr, bx, by, w, h, r);
        rounded_rect_path(
            &cr,
            bx + bw,
            by + bw,
            w - 2.0 * bw,
            h - 2.0 * bw,
            (r - bw).max(0.0),
        );

        let vertical = prefs.position.is_vertical();
        let (origin, extent) = if vertical { (by, h) } else { (bx, w) };
        let span = (extent * 0.65).max(100.0);
        for (tau, direction) in states {
            let envelope = c1_bell_envelope(tau);
            if envelope <= 0.0005 {
                continue;
            }
            let xc = if direction > 0 {
                (origin - span * 0.35) + tau * (extent + span * 0.70)
            } else {
                (origin + extent + span * 0.35) - tau * (extent + span * 0.70)
            };

            let pat = if vertical {
                cairo::LinearGradient::new(0.0, xc - span, 0.0, xc + span)
            } else {
                cairo::LinearGradient::new(xc - span, 0.0, xc + span, 0.0)
            };
            if light {
                pat.add_color_stop_rgba(0.00, 0.00, 0.55, 0.82, 0.0);
                pat.add_color_stop_rgba(0.26, 0.00, 0.66, 0.91, 0.58 * envelope);
                pat.add_color_stop_rgba(0.50, 1.00, 1.00, 1.00, 0.94 * envelope);
                pat.add_color_stop_rgba(0.74, 0.00, 0.66, 0.91, 0.58 * envelope);
                pat.add_color_stop_rgba(1.00, 0.00, 0.55, 0.82, 0.0);
            } else {
                pat.add_color_stop_rgba(0.00, 0.44, 0.91, 1.00, 0.0);
                pat.add_color_stop_rgba(0.26, 0.55, 0.95, 1.00, 0.62 * envelope);
                pat.add_color_stop_rgba(0.50, 1.00, 1.00, 1.00, 0.96 * envelope);
                pat.add_color_stop_rgba(0.74, 0.55, 0.95, 1.00, 0.62 * envelope);
                pat.add_color_stop_rgba(1.00, 0.44, 0.91, 1.00, 0.0);
            }
            let _ = cr.set_source(&pat);
            let _ = cr.fill_preserve();
        }
        cr.new_path();
        snapshot.pop();
    }

    pub fn stop(&self) {
        {
            let mut inner = self.inner.borrow_mut();
            if let Some(id) = inner.tick_id.take() {
                id.remove();
            }
            inner.waves.clear();
            inner.tau = 0.0;
        }
        self.queue_draw();
    }
}

mod imp {
    use super::*;

    #[derive(Default)]
    pub struct GlassPillBox {
        pub(super) swoosh: RefCell<Option<Weak<super::BarSwoosh>>>,
        pub(super) closed: Cell<bool>,
    }

    #[glib::object_subclass]
    impl ObjectSubclass for GlassPillBox {
        const NAME: &'static str = "KansoShellGlassPillBox";
        type Type = super::GlassPillBox;
        type ParentType = gtk4::Box;
    }

    impl ObjectImpl for GlassPillBox {}

    impl WidgetImpl for GlassPillBox {
        fn snapshot(&self, snapshot: &gtk4::Snapshot) {
            self.parent_snapshot(snapshot);
            let obj = self.obj();
            if !obj.has_css_class("bar-row") {
                return;
            }
            if let Some(swoosh) = self.swoosh.borrow().as_ref().and_then(Weak::upgrade)
                && swoosh.is_active()
            {
                swoosh.paint_pill(obj.upcast_ref(), snapshot);
            }
        }

        fn unroot(&self) {
            self.closed.set(true);
            self.parent_unroot();
        }
    }

    impl BoxImpl for GlassPillBox {}
}

glib::wrapper! {
    /// Bar capsule `gtk4::Box` subclass that composites border-only swoosh highlights.
    pub struct GlassPillBox(ObjectSubclass<imp::GlassPillBox>)
        @extends gtk4::Box, gtk4::Widget,
        @implements gtk4::Accessible, gtk4::Buildable, gtk4::ConstraintTarget, gtk4::Orientable;
}

impl GlassPillBox {
    pub fn new(orientation: gtk4::Orientation, spacing: i32) -> Self {
        let obj: Self = glib::Object::new();
        obj.set_orientation(orientation);
        obj.set_spacing(spacing);
        obj
    }

    pub fn set_swoosh(&self, swoosh: Option<Weak<BarSwoosh>>) {
        *self.imp().swoosh.borrow_mut() = swoosh;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn c1_bell_envelope_endpoints_peak_and_derivative_symmetry() {
        assert!((c1_bell_envelope(0.0)).abs() < 1e-12);
        assert!((c1_bell_envelope(1.0)).abs() < 1e-12);
        assert!((c1_bell_envelope(0.5) - 1.0).abs() < 1e-12);
        assert!((c1_bell_envelope(0.25) - c1_bell_envelope(0.75)).abs() < 1e-12);
        assert_eq!(c1_bell_envelope(-0.1), 0.0);
        assert_eq!(c1_bell_envelope(1.1), 0.0);

        // Near-zero slope at endpoints (C1 continuity): E(0.01) ~ O(0.01^2)
        assert!(c1_bell_envelope(0.01) < 0.002);
        assert!(c1_bell_envelope(0.99) < 0.002);
    }

    #[test]
    fn wave_duration_scales_with_staggered_pill_count() {
        assert!((wave_total_duration(1) - 0.36).abs() < 1e-12);
        assert!((wave_total_duration(3) - 0.58).abs() < 1e-12);
    }
}
