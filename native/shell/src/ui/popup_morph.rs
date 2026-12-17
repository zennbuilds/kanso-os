//! Volume-conserving liquid morph container for anchored bar popouts.

use std::cell::RefCell;
use std::f64::consts::PI;
use std::rc::Rc;

use gdk4::RGBA;
use glib::SourceId;
use glib::prelude::*;
use glib::subclass::prelude::*;
use graphene::{Point, Rect};
use gtk4::gsk::{RoundedRect, Transform};
use gtk4::prelude::*;

use crate::config::css::{SurfaceKind, surface_opacity};
use crate::config::preferences::ShellPreferences;
use crate::config::theme::{Palette, parse_hex_rgb_f64};
use crate::ui::motion::{MotionPolicy, Spring, SpringKind, default_animations_enabled};

pub const COLLAR_HEIGHT: i32 = 10;
pub const SHADOW_PAD_X: i32 = 24;
pub const SHADOW_PAD_BOTTOM: i32 = 44;

/// Live theme and preference inputs rendered by [`PopupMorph`].
#[derive(Debug, Clone, Default)]
pub struct PopupVisuals {
    pub palette: Palette,
    pub prefs: ShellPreferences,
}

/// Spring-derived transform metrics for a popup morph animation frame.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct MorphMetrics {
    pub scale_x: f64,
    pub scale_y: f64,
    pub alpha: f64,
    pub neck: f64,
}

/// Connected concave-fillet neck bridge geometry joining `y = 0.0` (bar/pill bottom) to `top_y`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct MorphBridge {
    pub root_left: f64,
    pub root_right: f64,
    pub join_left: f64,
    pub join_right: f64,
    pub mid_y: f64,
}

/// Complete computed contour bounds for [`PopupMorph`] at a given spring progress.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct MorphBounds {
    pub left: f64,
    pub right: f64,
    pub top_y: f64,
    pub bottom_y: f64,
    pub radius: f64,
    pub alpha: f64,
    pub neck: f64,
    pub anchor_x: f64,
    pub bridge: Option<MorphBridge>,
}

/// Compute floating-card scale and opacity from spring value `p`.
///
/// For `0 <= p <= 1`, expands smoothly from the bar anchor (`scale_x=0.84`, `scale_y=0.78`)
/// to full card scale `(1.0, 1.0)`. For `p > 1`, applies unified volume-conserving
/// squash-and-stretch (`scale_y <= 1.044`, `scale_x >= 0.95`) within `SHADOW_PAD_BOTTOM`.
pub fn popup_transform_metrics(progress: f64) -> MorphMetrics {
    let p = if progress.is_finite() { progress } else { 1.0 };
    let clamped = p.clamp(0.0, 1.0);
    let (scale_x, scale_y) = if p <= 1.0 {
        let ease_x = 1.0 - (1.0 - clamped).powf(2.0);
        let ease_y = 1.0 - (1.0 - clamped).powf(1.65);
        (0.84 + 0.16 * ease_x, 0.78 + 0.22 * ease_y)
    } else {
        let overshoot = (p - 1.0).min(0.08);
        let sy = 1.0 + overshoot * 0.55;
        let sx = (1.0 / sy.sqrt()).max(0.95);
        (sx, sy)
    };
    let alpha = (clamped * 1.65).clamp(0.0, 1.0);
    MorphMetrics {
        scale_x,
        scale_y,
        alpha,
        neck: 0.0,
    }
}

/// Compute detached floating card bounds and dynamic corner radius for widget size `(width, height)`.
pub fn compute_morph_bounds(
    width: f64,
    height: f64,
    progress: f64,
    anchor_x: f64,
    pill_padding: i32,
    corners: &str,
) -> MorphBounds {
    let p = if progress.is_finite() { progress } else { 1.0 };
    let clamped = p.clamp(0.0, 1.0);
    let metrics = popup_transform_metrics(p);

    let pad_x = f64::from(SHADOW_PAD_X);
    let collar_h = f64::from(COLLAR_HEIGHT);
    let pad_bottom = f64::from(SHADOW_PAD_BOTTOM);

    let child_w = (width - pad_x * 2.0).max(1.0);
    let child_h = (height - collar_h - pad_bottom).max(1.0);
    let card_left_final = pad_x;
    let card_right_final = card_left_final + child_w;

    let min_ax = (card_left_final + 28.0).min(card_left_final + child_w * 0.5);
    let max_ax = (card_right_final - 28.0).max(min_ax);
    let ax = anchor_x.clamp(min_ax, max_ax);

    let (curr_left, curr_right, top_y, curr_h) = if p <= 1.0 {
        let left = ax - (ax - card_left_final) * metrics.scale_x;
        let right = ax + (card_right_final - ax) * metrics.scale_x;
        let top = 2.0 + (collar_h - 2.0) * (1.0 - (1.0 - clamped).powf(1.5));
        let h = child_h * metrics.scale_y;
        (left, right, top, h)
    } else {
        let card_cx = (card_left_final + card_right_final) * 0.5;
        let half_w = (child_w * 0.5) * metrics.scale_x;
        (
            card_cx - half_w,
            card_cx + half_w,
            collar_h,
            child_h * metrics.scale_y,
        )
    };
    let bottom_y = top_y + curr_h;

    let r_final = if corners == "square" {
        0.0
    } else {
        (14.0 + f64::from(pill_padding))
            .clamp(16.0, 24.0)
            .min(child_w * 0.22)
            .min(child_h * 0.28)
    };
    let curr_r = (r_final * (0.85 + 0.15 * clamped))
        .min((curr_right - curr_left) * 0.5)
        .min(curr_h * 0.5);

    MorphBounds {
        left: curr_left,
        right: curr_right,
        top_y,
        bottom_y,
        radius: curr_r,
        alpha: metrics.alpha,
        neck: metrics.neck,
        anchor_x: ax,
        bridge: None,
    }
}

/// Compute clean vertical slide bounds for Dot popouts (full 1:1 scale, zero bounce/pop).
pub fn compute_dot_slide_bounds(
    width: f64,
    height: f64,
    progress: f64,
    anchor_x: f64,
    pill_padding: i32,
    corners: &str,
) -> MorphBounds {
    let p = if progress.is_finite() { progress } else { 1.0 };
    let clamped = p.clamp(0.0, 1.0);
    let eased = 1.0 - (1.0 - clamped).powf(2.2);

    let pad_x = f64::from(SHADOW_PAD_X);
    let collar_h = f64::from(COLLAR_HEIGHT);
    let pad_bottom = f64::from(SHADOW_PAD_BOTTOM);

    let child_w = (width - pad_x * 2.0).max(1.0);
    let child_h = (height - collar_h - pad_bottom).max(1.0);
    let left = pad_x;
    let right = left + child_w;

    let min_ax = (left + 28.0).min(left + child_w * 0.5);
    let max_ax = (right - 28.0).max(min_ax);
    let ax = anchor_x.clamp(min_ax, max_ax);

    let slide_offset = 14.0 * (1.0 - eased);
    let top_y = (collar_h - slide_offset).max(0.0);
    let bottom_y = top_y + child_h;
    let radius = if corners == "square" {
        0.0
    } else {
        (14.0 + f64::from(pill_padding))
            .clamp(16.0, 24.0)
            .min(child_w * 0.22)
            .min(child_h * 0.28)
    };
    let alpha = (clamped * 1.45).clamp(0.0, 1.0);

    MorphBounds {
        left,
        right,
        top_y,
        bottom_y,
        radius,
        alpha,
        neck: 0.0,
        anchor_x: ax,
        bridge: None,
    }
}

fn trace_morph_path(cr: &cairo::Context, b: &MorphBounds) {
    cr.new_sub_path();
    let r = b.radius;
    if r <= 0.5 {
        cr.rectangle(
            b.left,
            b.top_y,
            (b.right - b.left).max(1.0),
            (b.bottom_y - b.top_y).max(1.0),
        );
    } else {
        cr.arc(b.right - r, b.top_y + r, r, -PI / 2.0, 0.0);
        cr.arc(b.right - r, b.bottom_y - r, r, 0.0, PI / 2.0);
        cr.arc(b.left + r, b.bottom_y - r, r, PI / 2.0, PI);
        cr.arc(b.left + r, b.top_y + r, r, PI, 1.5 * PI);
        cr.close_path();
    }
}

fn draw_unified_shell(cr: &cairo::Context, b: &MorphBounds, visuals: &PopupVisuals) {
    let p = &visuals.palette;
    let prefs = &visuals.prefs;
    let primary = parse_hex_rgb_f64(&p.primary).unwrap_or((0.45, 0.78, 0.96));
    let surface = parse_hex_rgb_f64(&p.surface).unwrap_or((0.12, 0.16, 0.24));
    let bg = parse_hex_rgb_f64(&p.bg).unwrap_or((0.08, 0.11, 0.18));
    let light = p.is_light();

    let _ = cr.save();
    trace_morph_path(cr, b);

    let bar_opacity = surface_opacity(prefs, SurfaceKind::Bar);
    let fill_alpha = if p.is_dot() {
        let matte = if bar_opacity >= 0.99 {
            0.98
        } else {
            (0.76 + (bar_opacity.clamp(0.30, 1.0) - 0.30) * ((0.98 - 0.76) / 0.70)).min(0.98)
        };
        matte * b.alpha
    } else {
        bar_opacity * b.alpha
    };
    let grad_top_y = b.top_y;

    if p.is_dot() {
        cr.set_source_rgba(surface.0, surface.1, surface.2, fill_alpha);
        let _ = cr.fill_preserve();
    } else {
        match prefs.style.as_str() {
            _ if p.is_cloud() => {
                let (top_c, bot_c) = if light {
                    ((0.96, 0.98, 1.0), (0.87, 0.92, 1.0))
                } else {
                    ((0.11, 0.16, 0.29), (0.04, 0.07, 0.14))
                };
                let grad = cairo::LinearGradient::new(b.left, grad_top_y, b.right, b.bottom_y);
                grad.add_color_stop_rgba(0.0, top_c.0, top_c.1, top_c.2, fill_alpha);
                grad.add_color_stop_rgba(1.0, bot_c.0, bot_c.1, bot_c.2, fill_alpha);
                let _ = cr.set_source(&grad);
                let _ = cr.fill_preserve();
                let sheen = cairo::LinearGradient::new(
                    0.0,
                    grad_top_y,
                    0.0,
                    b.bottom_y.min(b.top_y + 48.0),
                );
                let sheen_alpha = (if light { 0.34 } else { 0.16 }) * b.alpha;
                sheen.add_color_stop_rgba(0.0, 1.0, 1.0, 1.0, sheen_alpha);
                sheen.add_color_stop_rgba(1.0, 1.0, 1.0, 1.0, 0.0);
                let _ = cr.set_source(&sheen);
                let _ = cr.fill_preserve();
            }
            "solid" => {
                cr.set_source_rgba(surface.0, surface.1, surface.2, fill_alpha);
                let _ = cr.fill_preserve();
            }
            "glass" => {
                if prefs.translucent {
                    let grad = cairo::LinearGradient::new(b.left, grad_top_y, b.right, b.bottom_y);
                    grad.add_color_stop_rgba(0.0, surface.0, surface.1, surface.2, fill_alpha);
                    grad.add_color_stop_rgba(1.0, bg.0, bg.1, bg.2, fill_alpha);
                    let _ = cr.set_source(&grad);
                } else {
                    cr.set_source_rgba(surface.0, surface.1, surface.2, b.alpha);
                }
                let _ = cr.fill_preserve();

                let sheen =
                    cairo::LinearGradient::new(0.0, grad_top_y, 0.0, b.bottom_y.min(b.top_y + 42.0));
                let sheen_alpha = (if light { 0.24 } else { 0.12 }) * b.alpha;
                sheen.add_color_stop_rgba(0.0, 1.0, 1.0, 1.0, sheen_alpha);
                sheen.add_color_stop_rgba(1.0, 1.0, 1.0, 1.0, 0.0);
                let _ = cr.set_source(&sheen);
                let _ = cr.fill_preserve();
            }
            "sea_glass" => {
                let (top_c, mid_c, bot_c) = if !light {
                    ((0.16, 0.28, 0.28), (0.10, 0.22, 0.24), (0.07, 0.17, 0.20))
                } else {
                    ((0.91, 0.94, 0.83), (0.71, 0.87, 0.81), (0.57, 0.82, 0.80))
                };
                let grad = cairo::LinearGradient::new(b.left, grad_top_y, b.right, b.bottom_y);
                grad.add_color_stop_rgba(0.0, top_c.0, top_c.1, top_c.2, fill_alpha);
                grad.add_color_stop_rgba(0.46, mid_c.0, mid_c.1, mid_c.2, fill_alpha);
                grad.add_color_stop_rgba(1.0, bot_c.0, bot_c.1, bot_c.2, fill_alpha);
                let _ = cr.set_source(&grad);
                let _ = cr.fill_preserve();

                // Soft frosted top-edge sheen so Sea Glass popouts match the bar pills cleanly.
                let sheen =
                    cairo::LinearGradient::new(0.0, grad_top_y, 0.0, b.bottom_y.min(b.top_y + 44.0));
                let sheen_alpha = (if light { 0.34 } else { 0.12 }) * b.alpha;
                sheen.add_color_stop_rgba(0.0, 1.0, 1.0, 1.0, sheen_alpha);
                sheen.add_color_stop_rgba(1.0, 1.0, 1.0, 1.0, 0.0);
                let _ = cr.set_source(&sheen);
                let _ = cr.fill_preserve();
            }
            _ => {
                cr.set_source_rgba(0.0, 0.0, 0.0, 0.0);
                let _ = cr.fill_preserve();
            }
        }

        if (matches!(prefs.style.as_str(), "solid" | "glass" | "sea_glass") || p.is_cloud())
            && b.alpha > 0.01
        {
            let glow = cairo::RadialGradient::new(b.anchor_x, b.top_y, 0.0, b.anchor_x, b.top_y, 76.0);
            let glow_alpha = (if light { 0.20 } else { 0.14 }) * b.alpha;
            glow.add_color_stop_rgba(0.0, primary.0, primary.1, primary.2, glow_alpha);
            glow.add_color_stop_rgba(0.45, 1.0, 1.0, 1.0, glow_alpha * 0.45);
            glow.add_color_stop_rgba(1.0, 1.0, 1.0, 1.0, 0.0);
            let _ = cr.set_source(&glow);
            let _ = cr.fill_preserve();
        }
    }

    cr.clip();
    if prefs.contour || p.is_dot() {
        let outline_w = if p.is_dot() { 1.0 } else { f64::from(prefs.outline_width) };
        let outline_strength = f64::from(prefs.outline_strength) / 100.0;
        trace_morph_path(cr, b);
        if p.is_dot() {
            if light {
                cr.set_source_rgba(0.07, 0.07, 0.09, 0.14 * b.alpha);
            } else {
                cr.set_source_rgba(1.0, 1.0, 1.0, 0.12 * b.alpha);
            }
        } else if p.is_cloud() {
            if light {
                cr.set_source_rgba(primary.0, primary.1, primary.2, 0.48 * b.alpha);
            } else {
                cr.set_source_rgba(0.61, 0.75, 1.0, 0.42 * b.alpha);
            }
        } else if (p.is_y2k_light() || p.is_y2k_air()) && !light {
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.32 * b.alpha);
        } else {
            cr.set_source_rgba(primary.0, primary.1, primary.2, outline_strength * b.alpha);
        }
        // Stroke at 2x width clipped to the closed rounded card yields a crisp inner border.
        cr.set_line_cap(cairo::LineCap::Round);
        cr.set_line_width(outline_w * 2.0);
        let _ = cr.stroke();
    }
    let _ = cr.restore();
}

type CloseCallback = Box<dyn FnOnce()>;

struct MorphState {
    child: Option<gtk4::Widget>,
    visuals: Rc<RefCell<PopupVisuals>>,
    anchor_x: f64,
    pill_span: Option<(f64, f64)>,
    reduced: bool,
    spring: Spring,
    tick_id: Option<gtk4::TickCallbackId>,
    last_frame_us: Option<i64>,
    closing: bool,
    close_callback: Option<CloseCallback>,
    pending_idle: Option<SourceId>,
    closed: bool,
    motion_policy: Option<MotionPolicy>,
}

mod imp {
    use super::*;
    use gtk4::subclass::prelude::*;

    pub struct PopupMorph {
        pub(super) state: RefCell<Option<MorphState>>,
    }

    impl Default for PopupMorph {
        fn default() -> Self {
            Self {
                state: RefCell::new(None),
            }
        }
    }

    #[glib::object_subclass]
    impl ObjectSubclass for PopupMorph {
        const NAME: &'static str = "KansoPopupMorph";
        type Type = super::PopupMorph;
        type ParentType = gtk4::Widget;
    }

    impl ObjectImpl for PopupMorph {
        fn dispose(&self) {
            self.obj().teardown();
        }
    }

    impl WidgetImpl for PopupMorph {
        fn measure(&self, orientation: gtk4::Orientation, for_size: i32) -> (i32, i32, i32, i32) {
            let child = self
                .state
                .borrow()
                .as_ref()
                .and_then(|st| st.child.clone());
            let (min_c, nat_c) = if let Some(child) = child {
                let child_for = match orientation {
                    gtk4::Orientation::Horizontal => {
                        if for_size >= 0 {
                            (for_size - COLLAR_HEIGHT - SHADOW_PAD_BOTTOM).max(-1)
                        } else {
                            -1
                        }
                    }
                    _ => {
                        if for_size >= 0 {
                            (for_size - SHADOW_PAD_X * 2).max(-1)
                        } else {
                            -1
                        }
                    }
                };
                let (m, n, _, _) = child.measure(orientation, child_for);
                (m, n)
            } else {
                (0, 0)
            };
            let pad = match orientation {
                gtk4::Orientation::Horizontal => SHADOW_PAD_X * 2,
                _ => COLLAR_HEIGHT + SHADOW_PAD_BOTTOM,
            };
            (min_c + pad, nat_c + pad, -1, -1)
        }

        fn size_allocate(&self, width: i32, height: i32, baseline: i32) {
            let child = self
                .state
                .borrow()
                .as_ref()
                .and_then(|st| st.child.clone());
            if let Some(child) = child {
                let child_w = (width - SHADOW_PAD_X * 2).max(1);
                let child_h = (height - COLLAR_HEIGHT - SHADOW_PAD_BOTTOM).max(1);
                let transform = Transform::new().translate(&Point::new(
                    SHADOW_PAD_X as f32,
                    COLLAR_HEIGHT as f32,
                ));
                child.allocate(child_w, child_h, baseline, Some(transform));
            }
        }

        fn snapshot(&self, snapshot: &gtk4::Snapshot) {
            let widget = self.obj();
            let width = widget.width();
            let height = widget.height();
            let (child, p, anchor_x, visuals) = {
                let guard = self.state.borrow();
                let Some(st) = guard.as_ref() else {
                    return;
                };
                (
                    st.child.clone(),
                    st.spring.value,
                    st.anchor_x,
                    st.visuals.borrow().clone(),
                )
            };

            if width <= 2 || height <= 2 {
                if let Some(child) = child {
                    widget.snapshot_child(&child, snapshot);
                }
                return;
            }

            let bounds = if visuals.palette.is_dot() {
                compute_dot_slide_bounds(
                    f64::from(width),
                    f64::from(height),
                    p,
                    anchor_x,
                    visuals.prefs.pill_padding,
                    &visuals.prefs.corners,
                )
            } else {
                compute_morph_bounds(
                    f64::from(width),
                    f64::from(height),
                    p,
                    anchor_x,
                    visuals.prefs.pill_padding,
                    &visuals.prefs.corners,
                )
            };
            let clamped = p.clamp(0.0, 1.0);
            let card_w = (bounds.right - bounds.left).max(1.0) as f32;
            let card_h = (bounds.bottom_y - bounds.top_y).max(1.0) as f32;
            let card_rect = Rect::new(bounds.left as f32, bounds.top_y as f32, card_w, card_h);
            let rounded = RoundedRect::from_rect(card_rect, bounds.radius as f32);
            let light = visuals.palette.is_light();

            if visuals.prefs.shadow && bounds.alpha > 0.01 {
                let shadow_prog = (clamped * 1.25).clamp(0.0, 1.0) as f32;
                let alpha_scale = (bounds.alpha * 1.15).min(1.0) as f32;

                // Keep outset shadow alphas below Hyprland's `ignore_alpha = 0.05` layer rule threshold
                // so the compositor never blurs the shadow halo outside the rounded card outline.
                let contact_color = RGBA::new(
                    0.0,
                    0.01,
                    0.03,
                    (if light { 0.030 } else { 0.042 }) * alpha_scale,
                );
                snapshot.append_outset_shadow(
                    &rounded,
                    &contact_color,
                    0.0,
                    2.0 * shadow_prog,
                    0.0,
                    4.0 * shadow_prog,
                );

                let ambient_color = RGBA::new(
                    0.0,
                    0.02,
                    0.05,
                    (if light { 0.034 } else { 0.046 }) * alpha_scale,
                );
                snapshot.append_outset_shadow(
                    &rounded,
                    &ambient_color,
                    0.0,
                    7.0 * shadow_prog,
                    1.5 * shadow_prog,
                    16.0 * (0.35 + 0.65 * shadow_prog),
                );
            }

            let draw_bounds = Rect::new(0.0, 0.0, width as f32, height as f32);
            let cr = snapshot.append_cairo(&draw_bounds);
            draw_unified_shell(&cr, &bounds, &visuals);

            if clamped > 0.02
                && bounds.alpha > 0.01
                && let Some(child) = child
            {
                snapshot.push_rounded_clip(&rounded);
                snapshot.save();

                let child_w = (width - SHADOW_PAD_X * 2).max(1) as f32;
                let child_h = (height - COLLAR_HEIGHT - SHADOW_PAD_BOTTOM).max(1) as f32;
                let sx = card_w / child_w;
                let sy = card_h / child_h;
                let tr = Transform::new()
                    .translate(&Point::new(bounds.left as f32, bounds.top_y as f32))
                    .scale(sx, sy)
                    .translate(&Point::new(-SHADOW_PAD_X as f32, -COLLAR_HEIGHT as f32));
                snapshot.transform(Some(&tr));

                let child_alpha = bounds.alpha;
                if child_alpha < 0.999 {
                    snapshot.push_opacity(child_alpha);
                    widget.snapshot_child(&child, snapshot);
                    snapshot.pop();
                } else {
                    widget.snapshot_child(&child, snapshot);
                }

                snapshot.restore();
                snapshot.pop();
            }
        }

        fn root(&self) {
            self.parent_root();
            let widget = self.obj();
            let child = self
                .state
                .borrow()
                .as_ref()
                .and_then(|st| st.child.clone());
            if let Some(child) = child
                && child.parent().is_none()
            {
                child.set_parent(&*widget);
            }
        }

        fn unroot(&self) {
            self.obj().teardown_on_unroot();
            self.parent_unroot();
        }
    }
}

glib::wrapper! {
    /// Frame-clock liquid morph container for bar popout cards.
    pub struct PopupMorph(ObjectSubclass<imp::PopupMorph>)
        @extends gtk4::Widget,
        @implements gtk4::Accessible, gtk4::Buildable, gtk4::ConstraintTarget;
}

impl PopupMorph {
    pub fn new(
        child: &impl IsA<gtk4::Widget>,
        visuals: Rc<RefCell<PopupVisuals>>,
        anchor_x: f64,
    ) -> Self {
        let obj: Self = glib::Object::new();
        obj.add_css_class("popup-morph");

        let reduced = !default_animations_enabled();
        let initial = if reduced { 1.0 } else { 0.0 };
        let spring_kind = if visuals.borrow().palette.is_dot() {
            SpringKind::DotPopup
        } else {
            SpringKind::PopupMorph
        };
        let mut spring = Spring::from_profile(initial, spring_kind);
        if !reduced {
            spring.retarget(1.0);
        }

        let child_widget = child.upcast_ref::<gtk4::Widget>().clone();
        child_widget.set_parent(&obj);

        *obj.imp().state.borrow_mut() = Some(MorphState {
            child: Some(child_widget),
            visuals,
            anchor_x,
            pill_span: None,
            reduced,
            spring,
            tick_id: None,
            last_frame_us: None,
            closing: false,
            close_callback: None,
            pending_idle: None,
            closed: false,
            motion_policy: None,
        });

        let weak_map = obj.downgrade();
        obj.connect_map(move |_| {
            if let Some(me) = weak_map.upgrade() {
                me.on_map();
            }
        });

        let weak_unmap = obj.downgrade();
        obj.connect_unmap(move |_| {
            if let Some(me) = weak_unmap.upgrade() {
                me.pause_tick();
            }
        });

        let weak_motion = obj.downgrade();
        let policy = MotionPolicy::watch(&obj, move |enabled| {
            if let Some(me) = weak_motion.upgrade() {
                me.on_animations_changed(enabled);
            }
        });
        if let Some(st) = obj.imp().state.borrow_mut().as_mut() {
            st.motion_policy = Some(policy);
        }

        obj
    }

    pub fn set_anchor_x(&self, anchor_x: f64, pill_span: Option<(f64, f64)>) {
        if let Some(st) = self.imp().state.borrow_mut().as_mut() {
            st.anchor_x = anchor_x;
            st.pill_span = pill_span;
        }
        self.queue_allocate();
        self.queue_draw();
    }

    pub fn pill_span(&self) -> Option<(f64, f64)> {
        self.imp()
            .state
            .borrow()
            .as_ref()
            .and_then(|st| st.pill_span)
    }

    pub fn refresh_visuals(&self) {
        self.queue_allocate();
        self.queue_draw();
    }

    /// Animate closed (`stiffness=560, damping=38`) and invoke `on_done` when collapsed.
    pub fn animate_close<F: FnOnce() + 'static>(&self, on_done: F) {
        let mut pending_cb: Option<CloseCallback> = Some(Box::new(on_done));
        let immediate = {
            let mut guard = self.imp().state.borrow_mut();
            let Some(st) = guard.as_mut() else {
                drop(guard);
                if let Some(cb) = pending_cb.take() {
                    cb();
                }
                return;
            };
            if st.closed || st.reduced || !self.is_mapped() {
                true
            } else if st.closing {
                st.close_callback = pending_cb.take();
                return;
            } else {
                st.closing = true;
                st.close_callback = pending_cb.take();
                st.spring.stiffness = 560.0;
                st.spring.damping = 38.0;
                st.spring.retarget(0.0);
                false
            }
        };
        if immediate && let Some(cb) = pending_cb.take() {
            cb();
        } else if !immediate {
            self.queue_draw();
            self.ensure_tick();
        }
    }

    /// Cancel active ticks, pending close idles, motion policy, and unparent the child widget.
    pub fn close(&self) {
        self.teardown();
    }

    fn teardown_on_unroot(&self) {
        self.cancel_pending_callbacks();
        self.pause_tick();
        let child_to_unparent = {
            let mut guard = self.imp().state.borrow_mut();
            if let Some(st) = guard.as_mut() {
                if let Some(policy) = st.motion_policy.take() {
                    policy.close();
                }
                st.child.take()
            } else {
                None
            }
        };
        if let Some(child) = child_to_unparent
            && child.parent().as_ref() == Some(self.upcast_ref())
        {
            child.unparent();
        }
    }

    fn teardown(&self) {
        self.cancel_pending_callbacks();
        self.pause_tick();
        let (policy, child_to_unparent) = {
            let mut guard = self.imp().state.borrow_mut();
            let Some(st) = guard.as_mut() else {
                return;
            };
            st.closed = true;
            st.close_callback = None;
            (st.motion_policy.take(), st.child.take())
        };
        if let Some(policy) = policy {
            policy.close();
        }
        if let Some(child) = child_to_unparent
            && child.parent().as_ref() == Some(self.upcast_ref())
        {
            child.unparent();
        }
    }

    fn cancel_pending_callbacks(&self) {
        let idle = self
            .imp()
            .state
            .borrow_mut()
            .as_mut()
            .and_then(|st| st.pending_idle.take());
        if let Some(source_id) = idle {
            source_id.remove();
        }
        if let Some(st) = self.imp().state.borrow_mut().as_mut() {
            st.close_callback = None;
        }
    }

    fn on_animations_changed(&self, enabled: bool) {
        let mut cb_to_run: Option<CloseCallback> = None;
        let should_tick = {
            let mut guard = self.imp().state.borrow_mut();
            let Some(st) = guard.as_mut() else {
                return;
            };
            st.reduced = !enabled;
            if st.reduced {
                st.spring.snap(st.spring.target);
                if st.closing {
                    cb_to_run = st.close_callback.take();
                }
                false
            } else {
                st.spring.is_moving()
            }
        };

        if !enabled {
            self.pause_tick();
            self.queue_allocate();
            self.queue_draw();
            if let Some(cb) = cb_to_run {
                cb();
            }
        } else if should_tick {
            self.ensure_tick();
        }
    }

    fn on_map(&self) {
        let (reduced, moving) = {
            let mut guard = self.imp().state.borrow_mut();
            let Some(st) = guard.as_mut() else {
                return;
            };
            if st.reduced {
                st.spring.snap(st.spring.target);
                (true, false)
            } else {
                (false, st.spring.is_moving())
            }
        };
        if reduced {
            self.queue_allocate();
            self.queue_draw();
        } else if moving {
            self.ensure_tick();
        }
    }

    fn pause_tick(&self) {
        let tick = {
            let mut guard = self.imp().state.borrow_mut();
            let Some(st) = guard.as_mut() else {
                return;
            };
            st.last_frame_us = None;
            st.tick_id.take()
        };
        if let Some(id) = tick {
            id.remove();
        }
    }

    fn ensure_tick(&self) {
        let can_start = {
            let guard = self.imp().state.borrow();
            guard.as_ref().is_some_and(|st| {
                !st.closed && !st.reduced && self.is_mapped() && st.tick_id.is_none()
            })
        };
        if !can_start {
            return;
        }
        if let Some(st) = self.imp().state.borrow_mut().as_mut() {
            st.last_frame_us = None;
        }
        let weak = self.downgrade();
        let tick_id = self.add_tick_callback(move |_, clock| match weak.upgrade() {
            Some(me) => me.on_tick(clock),
            None => glib::ControlFlow::Break,
        });
        if let Some(st) = self.imp().state.borrow_mut().as_mut() {
            st.tick_id = Some(tick_id);
        }
    }

    fn on_tick(&self, clock: &gdk4::FrameClock) -> glib::ControlFlow {
        let now = clock.frame_time();
        let (finish_close, keep_going) = {
            let mut guard = self.imp().state.borrow_mut();
            let Some(st) = guard.as_mut() else {
                return glib::ControlFlow::Break;
            };
            if st.closed {
                st.tick_id = None;
                st.last_frame_us = None;
                return glib::ControlFlow::Break;
            }
            let delta = st
                .last_frame_us
                .map(|prev| ((now - prev) as f64) / 1_000_000.0)
                .unwrap_or(0.0);
            st.last_frame_us = Some(now);
            let moving = st.spring.step(delta);
            let done_closing = st.closing && st.spring.value <= 0.04;
            if done_closing || !moving {
                st.tick_id = None;
                st.last_frame_us = None;
                let cb = if st.closing {
                    st.close_callback.take()
                } else {
                    None
                };
                (cb, false)
            } else {
                (None, true)
            }
        };

        self.queue_draw();

        if let Some(cb) = finish_close {
            let weak = self.downgrade();
            let source_id = glib::idle_add_local_once(move || {
                if let Some(me) = weak.upgrade()
                    && let Some(st) = me.imp().state.borrow_mut().as_mut()
                {
                    st.pending_idle = None;
                }
                cb();
            });
            if let Some(st) = self.imp().state.borrow_mut().as_mut() {
                st.pending_idle = Some(source_id);
            }
        }

        if keep_going {
            glib::ControlFlow::Continue
        } else {
            glib::ControlFlow::Break
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn transform_metrics_start_settled_and_overshoot_within_bounds() {
        let m0 = popup_transform_metrics(0.0);
        assert!((m0.scale_x - 0.84).abs() < 1e-9);
        assert!((m0.scale_y - 0.78).abs() < 1e-9);
        assert!((m0.alpha - 0.0).abs() < 1e-9);
        assert!((m0.neck - 0.0).abs() < 1e-9);

        let m1 = popup_transform_metrics(1.0);
        assert!((m1.scale_x - 1.0).abs() < 1e-9);
        assert!((m1.scale_y - 1.0).abs() < 1e-9);
        assert!((m1.alpha - 1.0).abs() < 1e-9);
        assert!((m1.neck - 0.0).abs() < 1e-9);

        // Overshoot preserves volume (scale_x * sqrt(scale_y) ~= 1) and caps cleanly.
        let m_over = popup_transform_metrics(1.5);
        assert!((m_over.scale_y - 1.044).abs() < 1e-9);
        assert!(m_over.scale_x >= 0.95 && m_over.scale_x < 1.0);
        assert!((m_over.alpha - 1.0).abs() < 1e-9);
    }

    #[test]
    fn morph_bounds_form_detached_floating_card_and_stay_within_overshoot_bounds() {
        let total_w = 360.0 + f64::from(SHADOW_PAD_X * 2);
        let total_h = 300.0 + f64::from(COLLAR_HEIGHT + SHADOW_PAD_BOTTOM);

        // Card remains detached (no neck bridge) across animation and edge-clamped anchors.
        for p in [0.0, 0.25, 0.60, 0.85, 1.0] {
            let bounds = compute_morph_bounds(total_w, total_h, p, -50.0, 7, "rounded");
            assert!(bounds.anchor_x >= f64::from(SHADOW_PAD_X) + 28.0);
            assert!(bounds.bridge.is_none());
            assert!(bounds.top_y >= 2.0 && bounds.top_y <= f64::from(COLLAR_HEIGHT));
        }

        // At p=1.0 the floating card occupies the exact child slot below the COLLAR_HEIGHT air gap.
        let settled = compute_morph_bounds(total_w, total_h, 1.0, 204.0, 7, "rounded");
        assert!(settled.bridge.is_none());
        assert!((settled.left - f64::from(SHADOW_PAD_X)).abs() < 1e-6);
        assert!((settled.right - (f64::from(SHADOW_PAD_X) + 360.0)).abs() < 1e-6);
        assert!((settled.top_y - f64::from(COLLAR_HEIGHT)).abs() < 1e-6);
        assert!((settled.bottom_y - (f64::from(COLLAR_HEIGHT) + 300.0)).abs() < 1e-6);

        // Overshoot stays inside SHADOW_PAD_BOTTOM and respects square corners.
        let overshoot = compute_morph_bounds(total_w, total_h, 1.2, 200.0, 7, "square");
        assert_eq!(overshoot.radius, 0.0);
        assert!(overshoot.bridge.is_none());
        assert!(overshoot.bottom_y > settled.bottom_y);
        assert!(overshoot.bottom_y < total_h);
    }

    fn pixel_alpha(data: &[u8], stride: usize, x: usize, y: usize) -> u8 {
        data[y * stride + x * 4 + 3]
    }

    #[test]
    fn draw_unified_shell_keeps_air_gap_transparent_and_strokes_closed_top_contour() {
        let total_w = 360.0 + f64::from(SHADOW_PAD_X * 2);
        let total_h = 240.0 + f64::from(COLLAR_HEIGHT + SHADOW_PAD_BOTTOM);
        let bounds = compute_morph_bounds(total_w, total_h, 1.0, 204.0, 7, "rounded");
        let cx = ((bounds.left + bounds.right) * 0.5).round() as usize;
        let w_px = total_w.ceil() as i32;
        let h_px = total_h.ceil() as i32;

        for style in ["solid", "glass", "sea_glass"] {
            let mut visuals = PopupVisuals::default();
            visuals.prefs.style = style.to_owned();
            visuals.prefs.contour = true;
            let mut surface =
                cairo::ImageSurface::create(cairo::Format::ARgb32, w_px, h_px).expect("surface");
            {
                let cr = cairo::Context::new(&surface).expect("ctx");
                draw_unified_shell(&cr, &bounds, &visuals);
            }
            let stride = surface.stride() as usize;
            let data = surface.data().expect("surface data");
            assert_eq!(
                pixel_alpha(&data, stride, cx, 4),
                0,
                "{style} should keep the air gap at y < top_y completely transparent"
            );
            assert!(
                pixel_alpha(&data, stride, cx, (COLLAR_HEIGHT + 20) as usize) > 0,
                "{style} should fill card interior"
            );
            assert_eq!(
                pixel_alpha(&data, stride, (bounds.left as usize).saturating_sub(4), (COLLAR_HEIGHT + 20) as usize),
                0,
                "{style} should stay transparent outside the card"
            );
        }

        // Minimal style has transparent fill + closed contour all around including top edge.
        let mut minimal = PopupVisuals::default();
        minimal.prefs.style = "minimal".to_owned();
        minimal.prefs.contour = true;
        minimal.prefs.outline_width = 2;
        let mut surface =
            cairo::ImageSurface::create(cairo::Format::ARgb32, w_px, h_px).expect("surface");
        {
            let cr = cairo::Context::new(&surface).expect("ctx");
            draw_unified_shell(&cr, &bounds, &minimal);
        }
        let stride = surface.stride() as usize;
        let data = surface.data().expect("surface data");
        assert_eq!(
            pixel_alpha(&data, stride, cx, 4),
            0,
            "air gap above floating card must remain transparent"
        );
        assert!(
            pixel_alpha(&data, stride, cx, COLLAR_HEIGHT as usize) > 0
                || pixel_alpha(&data, stride, cx, (COLLAR_HEIGHT + 1) as usize) > 0,
            "top contour stroke must be closed along y = COLLAR_HEIGHT"
        );
        assert_eq!(
            pixel_alpha(&data, stride, cx, (COLLAR_HEIGHT + 20) as usize),
            0,
            "minimal card interior should remain transparent"
        );
    }
}
