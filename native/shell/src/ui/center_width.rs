//! Center title/media width spring container and fallback glyph height clamping.

use std::cell::{Cell, RefCell};

use gtk4::prelude::*;
use gtk4::subclass::prelude::*;
use gtk4::{graphene, gsk};

use crate::ui::motion::{
    CENTER_WIDTH_MAX, MotionPolicy, SPRINGS_CENTER_WIDTH, SPRINGS_DOT_SLIDE, Spring, SpringKind,
    SpringSpec, animations_enabled, center_width_target,
};

const SPRINGS_CENTER_WIDTH_CLOSE: SpringSpec = SpringSpec {
    stiffness: 400.0,
    damping: 40.0,
    value_tolerance: 0.35,
    velocity_tolerance: 0.8,
};

fn apply_center_width_spec(spring: &mut Spring, target: f64, crisp_slide: bool) {
    let spec = if crisp_slide {
        SPRINGS_DOT_SLIDE
    } else if target <= 0.0 {
        SPRINGS_CENTER_WIDTH_CLOSE
    } else {
        SPRINGS_CENTER_WIDTH
    };
    spring.stiffness = spec.stiffness;
    spring.damping = spec.damping;
    spring.value_tolerance = spec.value_tolerance;
    spring.velocity_tolerance = spec.velocity_tolerance;
    spring.retarget(target);
}

/// Step the center width spring, collapsing critically-damped to zero without rebound.
pub(crate) fn step_center_width_spring(spring: &mut Spring, seconds: f64) -> bool {
    let moving = spring.step(seconds);
    if spring.target <= 0.0 && spring.value <= 0.0 {
        spring.snap(0.0);
        return false;
    }
    moving
}

/// Compute horizontal target width accounting for optional pill horizontal padding.
pub fn padded_center_width_target(
    natural_width: f64,
    pad_h: i32,
    has_content: bool,
) -> Result<i32, &'static str> {
    if !has_content {
        return Ok(0);
    }
    if !natural_width.is_finite() {
        return Err("center width must be finite");
    }
    let pad_total = pad_h.max(0) * 2;
    let unpadded = (natural_width - f64::from(pad_total)).max(0.0);
    Ok(center_width_target(unpadded, true)? + pad_total)
}

/// Feather center pill opacity over its final 12px when Companion is disabled.
pub fn center_pill_opacity(width: f64, companion_enabled: bool) -> f64 {
    if companion_enabled {
        return 1.0;
    }
    if !width.is_finite() {
        return 0.0;
    }
    (width / 12.0).clamp(0.0, 1.0)
}

/// Clamp a finite center-width target into `[0.0, max_width]`.
pub fn clamp_center_width(target: f64, max_width: i32) -> Option<f64> {
    if !target.is_finite() {
        return None;
    }
    let upper = f64::from(max_width.max(0));
    Some(target.clamp(0.0, upper))
}

/// Round and clamp the current spring width into `[0, max_width]` pixel units.
pub(crate) fn rounded_clamped_width(value: f64, max_width: i32) -> i32 {
    (value.round() as i32).clamp(0, max_width.max(0))
}

/// Clamp a non-negative `for_size` width passed into `child.measure(Vertical, ...)` so containers
/// such as `GtkStack` never receive a width smaller than their horizontal minimum width.
pub(crate) fn effective_vertical_measure_width(for_size: i32, child_min_w: i32) -> i32 {
    if for_size >= 0 {
        for_size.max(child_min_w)
    } else {
        -1
    }
}

/// Compute child allocation `(alloc_w, alloc_h, offset_x, offset_y)` without under-allocating
/// below the child's minimum size, centering clipped overflow inside `(width, height)`.
pub(crate) fn child_allocation_geometry(
    width: i32,
    height: i32,
    min_w: i32,
    min_h: i32,
) -> (i32, i32, f32, f32) {
    let alloc_w = width.max(min_w);
    let alloc_h = height.max(min_h);
    let offset_x = if alloc_w > width {
        ((width - alloc_w) / 2) as f32
    } else {
        0.0
    };
    let offset_y = if alloc_h > height {
        ((height - alloc_h) / 2) as f32
    } else {
        0.0
    };
    (alloc_w, alloc_h, offset_x, offset_y)
}

/// Vertical inflation caused by fallback glyphs above the primary bar font metrics.
pub fn fallback_excess(widget: &gtk4::Widget) -> i32 {
    if let Some(stack) = widget.downcast_ref::<gtk4::Stack>() {
        return stack
            .visible_child()
            .map(|child| fallback_excess(&child))
            .unwrap_or(0);
    }
    if let Some(label) = widget.downcast_ref::<gtk4::Label>() {
        let (_, natural, _, _) = label.measure(gtk4::Orientation::Vertical, -1);
        let ctx = label.pango_context();
        let metrics = ctx.metrics(ctx.font_description().as_ref(), ctx.language().as_ref());
        let primary = (f64::from(metrics.ascent() + metrics.descent()) / f64::from(pango::SCALE))
            .ceil() as i32;
        return (natural - primary).max(0);
    }
    if let Some(bx) = widget.downcast_ref::<gtk4::Box>()
        && bx.orientation() == gtk4::Orientation::Horizontal
    {
        let (_, natural, _, _) = bx.measure(gtk4::Orientation::Vertical, -1);
        let mut uninflated = 0i32;
        let mut child = bx.first_child();
        while let Some(cur) = child {
            if cur.is_visible() {
                let (_, child_nat, _, _) = cur.measure(gtk4::Orientation::Vertical, -1);
                uninflated = uninflated.max((child_nat - fallback_excess(&cur)).max(0));
            }
            child = cur.next_sibling();
        }
        return (natural - uninflated).max(0);
    }
    match widget.first_child() {
        Some(child) if child.is_visible() => fallback_excess(&child),
        _ => 0,
    }
}

mod imp {
    use super::*;

    pub(super) type WidthStepCallback = Box<dyn Fn(f64, bool)>;

    pub struct CenterWidth {
        pub(super) child: RefCell<Option<gtk4::Widget>>,
        pub(super) maximum_width: Cell<i32>,
        pub(super) horizontal_padding: Cell<i32>,
        pub(super) spring: RefCell<Spring>,
        pub(super) last_queued_width: Cell<i32>,
        pub(super) reduced: Cell<bool>,
        pub(super) crisp_slide: Cell<bool>,
        pub(super) tick_id: RefCell<Option<gtk4::TickCallbackId>>,
        pub(super) last_frame_us: Cell<Option<i64>>,
        pub(super) closed: Cell<bool>,
        pub(super) motion_policy: RefCell<Option<MotionPolicy>>,
        pub(super) on_width_step: RefCell<Option<WidthStepCallback>>,
    }

    impl Default for CenterWidth {
        fn default() -> Self {
            Self {
                child: RefCell::new(None),
                maximum_width: Cell::new(CENTER_WIDTH_MAX),
                horizontal_padding: Cell::new(0),
                spring: RefCell::new(Spring::from_profile(0.0, SpringKind::CenterWidth)),
                last_queued_width: Cell::new(0),
                reduced: Cell::new(!animations_enabled(None, None)),
                crisp_slide: Cell::new(false),
                tick_id: RefCell::new(None),
                last_frame_us: Cell::new(None),
                closed: Cell::new(false),
                motion_policy: RefCell::new(None),
                on_width_step: RefCell::new(None),
            }
        }
    }

    #[glib::object_subclass]
    impl ObjectSubclass for CenterWidth {
        const NAME: &'static str = "KansoShellCenterWidth";
        type Type = super::CenterWidth;
        type ParentType = gtk4::Widget;
    }

    impl ObjectImpl for CenterWidth {
        fn constructed(&self) {
            self.parent_constructed();
            let obj = self.obj();
            obj.add_css_class("center-content-width");
            obj.set_overflow(gtk4::Overflow::Hidden);

            let weak_resume = obj.downgrade();
            obj.connect_map(move |_| {
                if let Some(widget) = weak_resume.upgrade() {
                    widget.resume();
                }
            });

            let weak_pause = obj.downgrade();
            obj.connect_unmap(move |_| {
                if let Some(widget) = weak_pause.upgrade() {
                    widget.pause();
                }
            });

            obj.attach_motion_policy();
        }

        fn dispose(&self) {
            self.obj().close();
        }
    }

    impl WidgetImpl for CenterWidth {
        fn measure(&self, orientation: gtk4::Orientation, for_size: i32) -> (i32, i32, i32, i32) {
            if orientation == gtk4::Orientation::Horizontal {
                let width =
                    rounded_clamped_width(self.spring.borrow().value, self.maximum_width.get());
                return (width, width, -1, -1);
            }
            let Some(child) = self.child.borrow().clone() else {
                return (0, 0, -1, -1);
            };
            let effective_for_size = if for_size >= 0 {
                let (min_w, _, _, _) = child.measure(gtk4::Orientation::Horizontal, -1);
                effective_vertical_measure_width(for_size, min_w)
            } else {
                -1
            };
            let (minimum, natural, min_base, nat_base) =
                child.measure(orientation, effective_for_size);
            let excess = fallback_excess(&child);
            (
                (minimum - excess).max(0),
                (natural - excess).max(0),
                min_base,
                nat_base,
            )
        }

        fn size_allocate(&self, width: i32, height: i32, baseline: i32) {
            let Some(child) = self.child.borrow().clone() else {
                return;
            };
            let (min_w, _, _, _) = child.measure(gtk4::Orientation::Horizontal, -1);
            let measure_w = width.max(min_w);
            let (min_h, _, _, _) = child.measure(gtk4::Orientation::Vertical, measure_w);
            let (child_w, child_h, offset_x, offset_y) =
                child_allocation_geometry(width, height, min_w, min_h);
            let transform = (offset_x != 0.0 || offset_y != 0.0).then(|| {
                let point = graphene::Point::new(offset_x, offset_y);
                gsk::Transform::new().translate(&point)
            });
            child.allocate(child_w, child_h, baseline, transform);
        }

        fn snapshot(&self, snapshot: &gtk4::Snapshot) {
            if let Some(child) = self.child.borrow().clone() {
                self.obj().snapshot_child(&child, snapshot);
            }
        }

        fn root(&self) {
            self.parent_root();
            if self.closed.get() {
                return;
            }
            let obj = self.obj();
            if let Some(child) = self.child.borrow().clone()
                && child.parent().is_none()
            {
                child.set_parent(&*obj);
            }
            if self.motion_policy.borrow().is_none() {
                obj.attach_motion_policy();
            }
        }

        fn unroot(&self) {
            let obj = self.obj();
            obj.pause();
            if let Some(policy) = self.motion_policy.borrow_mut().take() {
                policy.close();
            }
            if let Some(child) = self.child.borrow().clone()
                && child.parent().is_some()
            {
                child.unparent();
            }
            self.parent_unroot();
        }
    }
}

glib::wrapper! {
    /// Spring-animated width container for the bar's center title/media slot.
    pub struct CenterWidth(ObjectSubclass<imp::CenterWidth>)
        @extends gtk4::Widget,
        @implements gtk4::Accessible, gtk4::Buildable, gtk4::ConstraintTarget;
}

impl CenterWidth {
    pub fn new(child: &impl IsA<gtk4::Widget>) -> Self {
        let obj: Self = glib::Object::new();
        let widget: gtk4::Widget = child.clone().upcast();
        widget.set_parent(&obj);
        widget.set_hexpand(true);
        widget.set_halign(gtk4::Align::Fill);
        *obj.imp().child.borrow_mut() = Some(widget);
        obj
    }

    fn attach_motion_policy(&self) {
        let weak = self.downgrade();
        let policy = MotionPolicy::watch(self, move |enabled| {
            if let Some(widget) = weak.upgrade() {
                widget.animations_changed(enabled);
            }
        });
        *self.imp().motion_policy.borrow_mut() = Some(policy);
    }

    pub fn maximum_width(&self) -> i32 {
        self.imp().maximum_width.get()
    }

    pub fn set_maximum_width(&self, max_width: i32) {
        let clamped = max_width.max(0);
        self.imp().maximum_width.set(clamped);
        self.queue_resize_if_width_changed();
    }

    pub fn set_horizontal_padding(&self, pad_h: i32) {
        let clamped = pad_h.max(0);
        self.imp().horizontal_padding.set(clamped);
        self.set_maximum_width(CENTER_WIDTH_MAX + clamped * 2);
    }

    pub fn connect_width_step(&self, cb: impl Fn(f64, bool) + 'static) {
        *self.imp().on_width_step.borrow_mut() = Some(Box::new(cb));
    }

    fn notify_width_step(&self) {
        let (value, moving) = {
            let spring = self.imp().spring.borrow();
            (spring.value, spring.is_moving())
        };
        if let Some(ref cb) = *self.imp().on_width_step.borrow() {
            cb(value, moving);
        }
    }

    pub fn current_width(&self) -> f64 {
        self.imp().spring.borrow().value
    }

    fn queue_resize_if_width_changed(&self) {
        let imp = self.imp();
        let next = rounded_clamped_width(imp.spring.borrow().value, imp.maximum_width.get());
        if next != imp.last_queued_width.get() {
            imp.last_queued_width.set(next);
            self.queue_resize();
        }
    }

    /// Re-target the center container width based on whether the center slot has content.
    pub fn retarget_content(&self, has_content: bool, max_width: Option<i32>) {
        if let Some(mw) = max_width {
            self.set_maximum_width(mw);
        }
        let pad_h = self.imp().horizontal_padding.get();
        let target = if has_content {
            let natural = self
                .imp()
                .child
                .borrow()
                .as_ref()
                .map(|c| f64::from(c.measure(gtk4::Orientation::Horizontal, -1).1))
                .unwrap_or(0.0);
            padded_center_width_target(natural, pad_h, true)
        } else {
            padded_center_width_target(0.0, pad_h, false)
        };
        if let Ok(width) = target {
            let _ = self.retarget(f64::from(width));
        }
    }

    /// Switch center pill width motion between bouncy spring and critically-damped Dot slide.
    pub fn set_crisp_slide(&self, enabled: bool) {
        let imp = self.imp();
        if imp.crisp_slide.get() == enabled {
            return;
        }
        imp.crisp_slide.set(enabled);
        let mut spring = imp.spring.borrow_mut();
        let target = spring.target;
        apply_center_width_spec(&mut spring, target, enabled);
    }

    /// Re-target the center width spring to an explicit pixel width.
    pub fn retarget(&self, target: f64) -> Result<(), &'static str> {
        let Some(clamped) = clamp_center_width(target, self.imp().maximum_width.get()) else {
            return Err("center width target must be finite");
        };
        let crisp = self.imp().crisp_slide.get();
        if self.imp().reduced.get() || (!self.is_mapped() && clamped == 0.0) {
            self.pause();
            let mut spring = self.imp().spring.borrow_mut();
            apply_center_width_spec(&mut spring, clamped, crisp);
            spring.snap(clamped);
        } else {
            {
                let mut spring = self.imp().spring.borrow_mut();
                apply_center_width_spec(&mut spring, clamped, crisp);
            }
            self.resume();
        }
        self.queue_resize_if_width_changed();
        self.notify_width_step();
        Ok(())
    }

    pub fn close(&self) {
        let imp = self.imp();
        if imp.closed.replace(true) {
            return;
        }
        self.pause();
        *imp.on_width_step.borrow_mut() = None;
        if let Some(policy) = imp.motion_policy.borrow_mut().take() {
            policy.close();
        }
        if let Some(child) = imp.child.borrow_mut().take()
            && child.parent().is_some()
        {
            child.unparent();
        }
    }

    fn animations_changed(&self, enabled: bool) {
        let imp = self.imp();
        imp.reduced.set(!enabled);
        if !enabled {
            self.pause();
            let mut spring = imp.spring.borrow_mut();
            let target = spring.target;
            spring.snap(target);
            drop(spring);
            self.queue_resize_if_width_changed();
            self.notify_width_step();
        } else {
            self.resume();
        }
    }

    fn resume(&self) {
        let imp = self.imp();
        if imp.closed.get()
            || imp.reduced.get()
            || !self.is_mapped()
            || imp.tick_id.borrow().is_some()
            || !imp.spring.borrow().is_moving()
        {
            return;
        }
        imp.last_frame_us.set(None);
        let id = self.add_tick_callback(|widget, clock| {
            if let Some(cw) = widget.downcast_ref::<Self>() {
                cw.on_frame(clock)
            } else {
                glib::ControlFlow::Break
            }
        });
        *imp.tick_id.borrow_mut() = Some(id);
        self.queue_draw();
    }

    fn pause(&self) {
        let imp = self.imp();
        if let Some(id) = imp.tick_id.borrow_mut().take() {
            id.remove();
        }
        imp.last_frame_us.set(None);
    }

    fn on_frame(&self, clock: &gdk4::FrameClock) -> glib::ControlFlow {
        let imp = self.imp();
        let now = clock.frame_time();
        let seconds = match imp.last_frame_us.get() {
            Some(prev) if now > prev => (now - prev) as f64 / 1_000_000.0,
            _ => 0.0,
        };
        imp.last_frame_us.set(Some(now));
        let moving = {
            let mut spring = imp.spring.borrow_mut();
            step_center_width_spring(&mut spring, seconds.max(0.0))
        };
        self.queue_resize_if_width_changed();
        if moving {
            self.notify_width_step();
            glib::ControlFlow::Continue
        } else {
            *imp.tick_id.borrow_mut() = None;
            imp.last_frame_us.set(None);
            self.notify_width_step();
            glib::ControlFlow::Break
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ui::motion::CENTER_WIDTH_MIN;

    #[test]
    fn clamp_center_width_bounds_and_rejects_non_finite() {
        assert_eq!(clamp_center_width(-20.0, 360), Some(0.0));
        assert_eq!(clamp_center_width(240.0, 360), Some(240.0));
        assert_eq!(clamp_center_width(900.0, 360), Some(360.0));
        assert_eq!(clamp_center_width(240.0, -5), Some(0.0));
        assert_eq!(clamp_center_width(f64::NAN, 360), None);
        assert_eq!(clamp_center_width(f64::INFINITY, 360), None);
    }

    #[test]
    fn center_width_target_bounds_match_motion_contract() {
        assert_eq!(center_width_target(0.0, false), Ok(0));
        assert_eq!(center_width_target(90.0, true), Ok(CENTER_WIDTH_MIN));
        assert_eq!(
            center_width_target(800.0, true),
            Ok(CENTER_WIDTH_MAX)
        );
    }

    #[test]
    fn child_measure_and_allocation_never_underallocate_below_minimum() {
        assert_eq!(effective_vertical_measure_width(-1, 180), -1);
        assert_eq!(effective_vertical_measure_width(64, 180), 180);
        assert_eq!(effective_vertical_measure_width(240, 180), 240);

        assert_eq!(
            child_allocation_geometry(0, 28, 180, 22),
            (180, 28, -90.0, 0.0)
        );
        assert_eq!(
            child_allocation_geometry(120, 20, 180, 24),
            (180, 24, -30.0, -2.0)
        );
        assert_eq!(
            child_allocation_geometry(240, 28, 180, 22),
            (240, 28, 0.0, 0.0)
        );
    }

    #[test]
    fn rounded_clamped_width_ignores_subpixel_jitter() {
        assert_eq!(rounded_clamped_width(239.6, 360), 240);
        assert_eq!(rounded_clamped_width(240.4, 360), 240);
        assert_eq!(rounded_clamped_width(420.0, 360), 360);
        assert_eq!(rounded_clamped_width(-4.0, 360), 0);
    }

    #[test]
    fn padded_center_width_target_includes_horizontal_padding_and_collapses_to_zero() {
        assert_eq!(padded_center_width_target(0.0, 24, false), Ok(0));
        assert_eq!(padded_center_width_target(90.0, 24, true), Ok(180 + 48));
        assert_eq!(padded_center_width_target(900.0, 24, true), Ok(360 + 48));
        assert!(padded_center_width_target(f64::NAN, 24, true).is_err());
    }

    #[test]
    fn center_pill_opacity_feathers_near_zero_only_when_companion_disabled() {
        assert!((center_pill_opacity(20.0, false) - 1.0).abs() < 1e-12);
        assert!((center_pill_opacity(12.0, false) - 1.0).abs() < 1e-12);
        assert!((center_pill_opacity(6.0, false) - 0.5).abs() < 1e-12);
        assert!((center_pill_opacity(0.0, false) - 0.0).abs() < 1e-12);
        assert!((center_pill_opacity(-4.0, false) - 0.0).abs() < 1e-12);
        assert!((center_pill_opacity(0.0, true) - 1.0).abs() < 1e-12);
        assert!((center_pill_opacity(6.0, true) - 1.0).abs() < 1e-12);
    }

    #[test]
    fn closing_center_width_spring_swooshes_monotonically_without_rebound() {
        let mut spring = Spring::from_profile(228.0, SpringKind::CenterWidth);
        apply_center_width_spec(&mut spring, 0.0, false);
        let mut prev = spring.value;
        let mut steps = 0;
        while step_center_width_spring(&mut spring, 1.0 / 60.0) {
            steps += 1;
            assert!(spring.value >= 0.0, "must not overshoot negative: {}", spring.value);
            assert!(
                spring.value <= prev + 1e-9,
                "must not rebound after shrinking: prev={prev} cur={}",
                spring.value
            );
            prev = spring.value;
            assert!(steps < 60, "close animation took too long");
        }
        assert_eq!((spring.value, spring.velocity), (0.0, 0.0));
        assert!((15..45).contains(&steps));

        // Even with strong inward velocity before closing, crossing zero snaps without rebound.
        let mut fast = Spring::from_profile(100.0, SpringKind::CenterWidth);
        fast.velocity = -1500.0;
        apply_center_width_spec(&mut fast, 0.0, false);
        for _ in 0..60 {
            let moving = step_center_width_spring(&mut fast, 1.0 / 60.0);
            assert!(fast.value >= 0.0);
            if !moving {
                break;
            }
        }
        assert_eq!((fast.value, fast.velocity), (0.0, 0.0));

        // Re-opening restores the bouncy CenterWidth spring spec when crisp_slide is false.
        apply_center_width_spec(&mut fast, 228.0, false);
        assert_eq!(fast.stiffness, SPRINGS_CENTER_WIDTH.stiffness);
        assert_eq!(fast.damping, SPRINGS_CENTER_WIDTH.damping);

        // Dot crisp_slide opens monotonically with zero bounce/overshoot.
        let mut dot = Spring::from_profile(0.0, SpringKind::DotSlide);
        apply_center_width_spec(&mut dot, 228.0, true);
        assert_eq!(dot.stiffness, SPRINGS_DOT_SLIDE.stiffness);
        assert_eq!(dot.damping, SPRINGS_DOT_SLIDE.damping);
        while step_center_width_spring(&mut dot, 1.0 / 60.0) {
            assert!(dot.value <= 228.0 + 1e-6, "Dot slide must not overshoot: {}", dot.value);
        }
        assert!((dot.value - 228.0).abs() < 1e-6);
    }
}
