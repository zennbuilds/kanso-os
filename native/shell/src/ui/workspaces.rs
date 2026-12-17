//! Spring-animated workspace switcher capsule widget.

use std::cell::{Cell, RefCell};
use std::collections::HashMap;
use std::rc::Rc;

use gtk4::prelude::*;
use gtk4::subclass::prelude::*;

use crate::state::status::WorkspaceGroup;
use crate::ui::motion::{MotionPolicy, Spring, SpringKind, animations_enabled};

const COMPACT_MIN_WIDTH: i32 = 30;
const ACTIVE_EXTRA_WIDTH: f64 = 24.0;
const URGENT_EXTRA_WIDTH: f64 = 6.0;
const DEFAULT_SPACING: i32 = 3;
// Leave room for the selection spring to undershoot the compact size.
const COMPACT_SPRING_CLEARANCE: i32 = 4;

/// Bound capsule compression during multi-workspace jumps by strip size and jump distance.
pub fn maximum_squeeze(height: i32, tab_count: usize, jump_count: usize) -> f64 {
    f64::from(height)
        * 0.16
        * (tab_count as f64 / 5.0).min(1.0)
        * (jump_count as f64 / 4.0).min(1.0)
}

/// Symmetric travel envelope peaking mid-flight and smoothly returning to zero at endpoints.
pub fn squeeze_envelope(distance: f64, current_x: f64, start_x: f64) -> f64 {
    let progress = if distance > 0.5 {
        ((current_x - start_x).abs() / distance).min(1.0)
    } else {
        1.0
    };
    (progress / 0.32).min((1.0 - progress) / 0.32).clamp(0.0, 1.0)
}

type ActivateCallback = Rc<dyn Fn(&str, i64)>;
type LabelFactory = Rc<dyn Fn(&str) -> gtk4::Widget>;

struct ButtonSlot {
    button: gtk4::Button,
    number_widget: gtk4::Widget,
    attention_dot: gtk4::Label,
    compact: i32,
    spring: Spring,
    layout_width: Option<i32>,
    layout_x: Option<i32>,
}

struct HighlightSlot {
    area: gtk4::DrawingArea,
    x: Spring,
    y: Spring,
    height: i32,
    layout_width: Option<i32>,
    layout_height: Option<i32>,
    layout_x: Option<i32>,
    layout_y: Option<i32>,
    travel_start_x: f64,
    travel_target_x: f64,
    travel_squeeze: f64,
}

mod imp {
    use super::*;

    pub struct Workspaces {
        pub(super) activate: RefCell<Option<ActivateCallback>>,
        pub(super) label_factory: RefCell<LabelFactory>,
        pub(super) spacing: Cell<i32>,
        pub(super) vertical: Cell<bool>,
        pub(super) button_padding: Cell<i32>,
        pub(super) order: RefCell<Vec<i64>>,
        pub(super) groups: RefCell<Vec<WorkspaceGroup>>,
        pub(super) group_starts: RefCell<Vec<i64>>,
        pub(super) buttons: RefCell<HashMap<i64, ButtonSlot>>,
        pub(super) selected: Cell<Option<i64>>,
        pub(super) highlight: RefCell<Option<HighlightSlot>>,
        pub(super) reduced: Cell<bool>,
        pub(super) crisp_slide: Cell<bool>,
        pub(super) tick_id: RefCell<Option<gtk4::TickCallbackId>>,
        pub(super) last_frame_us: Cell<Option<i64>>,
        pub(super) remeasure_tick: RefCell<Option<gtk4::TickCallbackId>>,
        pub(super) remeasure_initial: Cell<bool>,
        pub(super) closed: Cell<bool>,
        pub(super) motion_policy: RefCell<Option<MotionPolicy>>,
    }

    impl Default for Workspaces {
        fn default() -> Self {
            Self {
                activate: RefCell::new(None),
                label_factory: RefCell::new(Rc::new(|text| {
                    crate::ui::inlay::InlayLabel::new(Some(text)).upcast::<gtk4::Widget>()
                })),
                spacing: Cell::new(DEFAULT_SPACING),
                vertical: Cell::new(false),
                button_padding: Cell::new(3),
                order: RefCell::new(Vec::new()),
                groups: RefCell::new(Vec::new()),
                group_starts: RefCell::new(Vec::new()),
                buttons: RefCell::new(HashMap::new()),
                selected: Cell::new(None),
                highlight: RefCell::new(None),
                reduced: Cell::new(!animations_enabled(None, None)),
                crisp_slide: Cell::new(false),
                tick_id: RefCell::new(None),
                last_frame_us: Cell::new(None),
                remeasure_tick: RefCell::new(None),
                remeasure_initial: Cell::new(false),
                closed: Cell::new(false),
                motion_policy: RefCell::new(None),
            }
        }
    }

    #[glib::object_subclass]
    impl ObjectSubclass for Workspaces {
        const NAME: &'static str = "KansoShellWorkspaces";
        type Type = super::Workspaces;
        type ParentType = gtk4::Fixed;
    }

    impl ObjectImpl for Workspaces {
        fn constructed(&self) {
            self.parent_constructed();
            let obj = self.obj();
            obj.set_valign(gtk4::Align::Center);
            obj.set_margin_top(4);
            obj.set_margin_bottom(4);
            obj.set_margin_start(4);
            obj.set_margin_end(4);
            if self.reduced.get() {
                obj.add_css_class("reduced-motion");
            }

            let area = gtk4::DrawingArea::new();
            area.add_css_class("workspace-highlight");
            area.set_can_target(false);
            area.set_visible(false);
            obj.put(&area, 0.0, 0.0);

            *self.highlight.borrow_mut() = Some(HighlightSlot {
                area,
                x: Spring::from_profile(0.0, SpringKind::Selection),
                y: Spring::from_profile(0.0, SpringKind::Selection),
                height: 0,
                layout_width: None,
                layout_height: None,
                layout_x: None,
                layout_y: None,
                travel_start_x: 0.0,
                travel_target_x: 0.0,
                travel_squeeze: 0.0,
            });

            let weak_map = obj.downgrade();
            obj.connect_map(move |_| {
                if let Some(ws) = weak_map.upgrade() {
                    ws.animate();
                }
            });

            let weak_unmap = obj.downgrade();
            obj.connect_unmap(move |_| {
                if let Some(ws) = weak_unmap.upgrade() {
                    ws.stop();
                }
            });

            obj.attach_motion_policy();
        }

        fn dispose(&self) {
            self.obj().close();
        }
    }

    impl WidgetImpl for Workspaces {
        fn root(&self) {
            self.parent_root();
            if !self.closed.get() && self.motion_policy.borrow().is_none() {
                self.obj().attach_motion_policy();
            }
        }

        fn unroot(&self) {
            let obj = self.obj();
            obj.stop();
            obj.cancel_remeasure();
            if let Some(policy) = self.motion_policy.borrow_mut().take() {
                policy.close();
            }
            self.parent_unroot();
        }
    }

    impl FixedImpl for Workspaces {}
}

glib::wrapper! {
    /// Workspace button strip with a spring-animated selection capsule and urgent indicators.
    pub struct Workspaces(ObjectSubclass<imp::Workspaces>)
        @extends gtk4::Fixed, gtk4::Widget,
        @implements gtk4::Accessible, gtk4::Buildable, gtk4::ConstraintTarget;
}

impl Workspaces {
    pub fn new(activate: impl Fn(&str, i64) + 'static) -> Self {
        let obj: Self = glib::Object::new();
        *obj.imp().activate.borrow_mut() = Some(Rc::new(activate));
        obj
    }

    pub fn with_label_factory(
        vertical: bool,
        button_padding: i32,
        activate: impl Fn(&str, i64) + 'static,
        label_factory: impl Fn(&str) -> gtk4::Widget + 'static,
    ) -> Self {
        let obj: Self = glib::Object::new();
        *obj.imp().activate.borrow_mut() = Some(Rc::new(activate));
        *obj.imp().label_factory.borrow_mut() = Rc::new(label_factory);
        obj.imp().vertical.set(vertical);
        obj.imp().button_padding.set(button_padding);
        if vertical {
            obj.set_halign(gtk4::Align::Center);
        }
        obj
    }

    fn axes<T>(&self, along: T, across: T) -> (T, T) {
        if self.imp().vertical.get() {
            (across, along)
        } else {
            (along, across)
        }
    }

    fn compact_extent(&self, label: &gtk4::Widget) -> i32 {
        let (along, _) = self.axes(gtk4::Orientation::Horizontal, gtk4::Orientation::Vertical);
        let label_extent = label.measure(along, -1).1;
        COMPACT_MIN_WIDTH
            .max(label_extent + self.imp().button_padding.get() * 2 + COMPACT_SPRING_CLEARANCE)
    }

    fn button_thickness(&self, button: &gtk4::Button) -> i32 {
        let (_, across) = self.axes(gtk4::Orientation::Horizontal, gtk4::Orientation::Vertical);
        button.measure(across, -1).1
    }

    fn attach_motion_policy(&self) {
        let weak = self.downgrade();
        let policy = MotionPolicy::watch(self, move |enabled| {
            if let Some(ws) = weak.upgrade() {
                ws.motion_changed(enabled);
            }
        });
        *self.imp().motion_policy.borrow_mut() = Some(policy);
    }

    /// Switch workspace indicator between bouncy liquid springs and critically-damped rail slides (Dot).
    pub fn set_crisp_slide(&self, enabled: bool) {
        let imp = self.imp();
        if imp.crisp_slide.get() == enabled {
            return;
        }
        imp.crisp_slide.set(enabled);
        let kind = if enabled {
            SpringKind::DotSlide
        } else {
            SpringKind::Selection
        };
        if let Some(ref mut hl) = *imp.highlight.borrow_mut() {
            hl.x.set_profile(kind);
            hl.y.set_profile(kind);
            if enabled {
                hl.travel_squeeze = 0.0;
            }
        }
        for slot in imp.buttons.borrow_mut().values_mut() {
            slot.spring.set_profile(kind);
        }
    }

    /// Update the display groups, selected workspace ID, and urgent workspace IDs.
    pub fn update(&self, groups: &[WorkspaceGroup], selected: Option<i64>, urgent: &[i64]) {
        let imp = self.imp();
        if imp.closed.get() {
            return;
        }
        let identities: Vec<_> = groups.iter().flat_map(|group| group.ids.iter().copied()).collect();
        let previous = imp.selected.get();
        let previous_order = imp.order.borrow().clone();
        imp.selected.set(selected);

        if selected != previous
            && let Some(ref mut hl) = *imp.highlight.borrow_mut()
        {
            let old_index = previous.and_then(|p| previous_order.iter().position(|&id| id == p));
            let new_index = selected.and_then(|s| identities.iter().position(|&id| id == s));
            let jump = match (old_index, new_index) {
                (Some(oi), Some(ni)) => oi.abs_diff(ni),
                _ => 0,
            };
            hl.travel_squeeze = if imp.crisp_slide.get() {
                0.0
            } else {
                maximum_squeeze(hl.height, identities.len(), jump)
            };
            hl.travel_start_x = hl.x.value;
        }

        let handoff = {
            let buttons = imp.buttons.borrow();
            match (previous, selected) {
                (Some(prev), Some(sel))
                    if !identities.contains(&prev) && !buttons.contains_key(&sel) =>
                {
                    buttons
                        .get(&prev)
                        .map(|slot| (slot.spring.value, slot.spring.velocity))
                }
                _ => None,
            }
        };

        let stale_ids: Vec<i64> = {
            let buttons = imp.buttons.borrow();
            buttons
                .keys()
                .copied()
                .filter(|id| !identities.contains(id))
                .collect()
        };
        for id in stale_ids {
            if let Some(slot) = imp.buttons.borrow_mut().remove(&id) {
                self.remove(&slot.button);
            }
        }

        *imp.order.borrow_mut() = identities;
        let groups_changed = imp.groups.borrow().as_slice() != groups;
        if groups_changed {
            *imp.groups.borrow_mut() = groups.to_vec();
            *imp.group_starts.borrow_mut() = groups.iter()
                .filter_map(|group| group.ids.first().copied())
                .skip(1)
                .collect();
        }
        let reduced = imp.reduced.get();
        let initial = previous.is_none();

        for (group, identity) in groups.iter().flat_map(|group| group.ids.iter().map(move |&id| (group, id))) {
            let needs_insert = !imp.buttons.borrow().contains_key(&identity);
            if needs_insert {
                let id_str = identity.to_string();
                let label_widget = (imp.label_factory.borrow())(&id_str);
                let dot = gtk4::Label::new(Some("•"));
                dot.add_css_class("attention-dot");
                dot.set_visible(false);

                let content = gtk4::Box::new(gtk4::Orientation::Horizontal, 3);
                content.set_halign(gtk4::Align::Center);
                content.append(&label_widget);
                content.append(&dot);

                let button = gtk4::Button::builder()
                    .child(&content)
                    .build();
                button.add_css_class("workspace");

                let strip = self.downgrade();
                button.connect_clicked(move |_| {
                    if let Some(strip) = strip.upgrade() {
                        let imp = strip.imp();
                        let monitor = imp.groups.borrow().iter()
                            .find(|group| group.ids.contains(&identity))
                            .map(|group| group.monitor.clone());
                        let callback = imp.activate.borrow().clone();
                        if let (Some(monitor), Some(callback)) = (monitor, callback) {
                            callback(&monitor, identity);
                        }
                    }
                });

                self.put(&button, 0.0, 0.0);
                let compact = self.compact_extent(&label_widget);
                let init_width = if Some(identity) == selected && initial {
                    f64::from(compact) + ACTIVE_EXTRA_WIDTH
                } else {
                    f64::from(compact)
                };
                let spring_kind = if imp.crisp_slide.get() {
                    SpringKind::DotSlide
                } else {
                    SpringKind::Selection
                };
                let mut spring = Spring::from_profile(init_width, spring_kind);
                if Some(identity) == selected
                    && let Some((val, vel)) = handoff
                {
                    spring.value = val;
                    spring.velocity = vel;
                }

                imp.buttons.borrow_mut().insert(
                    identity,
                    ButtonSlot {
                        button,
                        number_widget: label_widget,
                        attention_dot: dot,
                        compact,
                        spring,
                        layout_width: None,
                        layout_x: None,
                    },
                );
            }

            if let Some(slot) = imp.buttons.borrow_mut().get_mut(&identity) {
                if groups_changed {
                    let label = if groups.len() > 1 {
                        format!("Workspace {identity} on {}", group.monitor)
                    } else {
                        format!("Workspace {identity}")
                    };
                    slot.button.update_property(&[gtk4::accessible::Property::Label(&label)]);
                    slot.button.set_tooltip_text((groups.len() > 1).then_some(label.as_str()));
                }
                let active = Some(identity) == selected;
                let attention = urgent.contains(&identity) && !active;
                if active {
                    slot.button.add_css_class("active");
                } else {
                    slot.button.remove_css_class("active");
                }
                if attention {
                    slot.button.add_css_class("urgent");
                } else {
                    slot.button.remove_css_class("urgent");
                }
                slot.attention_dot.set_visible(attention);

                let target = f64::from(slot.compact)
                    + if active { ACTIVE_EXTRA_WIDTH } else { 0.0 }
                    + if attention { URGENT_EXTRA_WIDTH } else { 0.0 };
                slot.spring.retarget(target);
                if reduced || initial {
                    slot.spring.snap(target);
                }
            }
        }

        if let Some(sel) = selected {
            let meas_height = imp
                .buttons
                .borrow()
                .get(&sel)
                .map(|slot| self.button_thickness(&slot.button));
            if let Some(h) = meas_height
                && let Some(ref mut hl) = *imp.highlight.borrow_mut()
            {
                hl.height = h;
                if initial || reduced {
                    hl.y.snap(f64::from(h));
                } else {
                    hl.y.retarget(f64::from(h));
                }
            }
        }

        self.layout_children(reduced || initial);
        self.animate();
        self.schedule_remeasure(initial);
    }

    /// Stop animations, disconnect `MotionPolicy`, and clear pending remeasure ticks.
    pub fn close(&self) {
        let imp = self.imp();
        if imp.closed.replace(true) {
            return;
        }
        self.stop();
        self.cancel_remeasure();
        if let Some(policy) = imp.motion_policy.borrow_mut().take() {
            policy.close();
        }
    }

    pub fn stop(&self) {
        let imp = self.imp();
        if let Some(id) = imp.tick_id.borrow_mut().take() {
            id.remove();
        }
        imp.last_frame_us.set(None);
    }

    fn cancel_remeasure(&self) {
        if let Some(id) = self.imp().remeasure_tick.borrow_mut().take() {
            id.remove();
        }
    }

    fn schedule_remeasure(&self, initial: bool) {
        let imp = self.imp();
        if imp.closed.get() {
            return;
        }
        imp.remeasure_initial.set(initial);
        // Single-shot: never stack multiple remeasure tick callbacks across rapid updates.
        if imp.remeasure_tick.borrow().is_some() {
            return;
        }
        let id = self.add_tick_callback(|widget, _| {
            if let Some(ws) = widget.downcast_ref::<Self>() {
                *ws.imp().remeasure_tick.borrow_mut() = None;
                let init = ws.imp().remeasure_initial.get();
                ws.remeasure(init);
            }
            glib::ControlFlow::Break
        });
        *imp.remeasure_tick.borrow_mut() = Some(id);
    }

    fn remeasure(&self, initial: bool) {
        let imp = self.imp();
        if imp.closed.get() {
            return;
        }
        let reduced = imp.reduced.get();
        let mut changed = false;

        {
            let mut buttons = imp.buttons.borrow_mut();
            for slot in buttons.values_mut() {
                let compact = self.compact_extent(&slot.number_widget);
                if compact != slot.compact {
                    let delta = f64::from(compact - slot.compact);
                    let next_target = slot.spring.target + delta;
                    slot.spring.retarget(next_target);
                    slot.compact = compact;
                    if initial || reduced {
                        slot.spring.snap(next_target);
                    }
                    changed = true;
                }
            }
        }

        if let Some(sel) = imp.selected.get() {
            let meas_height = imp
                .buttons
                .borrow()
                .get(&sel)
                .map(|slot| self.button_thickness(&slot.button));
            if let Some(hl_height) = meas_height
                && let Some(ref mut hl) = *imp.highlight.borrow_mut()
                && hl_height != hl.height
            {
                hl.height = hl_height;
                hl.y.snap(f64::from(hl_height));
                changed = true;
            }
        }

        if changed {
            self.layout_children(reduced || initial);
            self.animate();
        }
    }

    fn motion_changed(&self, enabled: bool) {
        let imp = self.imp();
        let reduced = !enabled;
        imp.reduced.set(reduced);
        if reduced {
            self.add_css_class("reduced-motion");
            self.stop();
            for slot in imp.buttons.borrow_mut().values_mut() {
                let target = slot.spring.target;
                slot.spring.snap(target);
            }
        } else {
            self.remove_css_class("reduced-motion");
        }
        self.layout_children(reduced);
        if enabled {
            self.animate();
        }
    }

    fn set_slot_width(&self, slot: &mut ButtonSlot, width: i32) {
        if slot.layout_width != Some(width) {
            let (w, h) = self.axes(width, -1);
            slot.button.set_size_request(w, h);
            slot.layout_width = Some(width);
        }
    }

    fn layout_children(&self, snap_highlight: bool) {
        let imp = self.imp();
        let spacing = imp.spacing.get();
        let order = imp.order.borrow();
        let group_starts = imp.group_starts.borrow();
        let mut end = 0.0_f64;

        {
            let mut buttons = imp.buttons.borrow_mut();
            for &identity in order.iter() {
                let Some(slot) = buttons.get_mut(&identity) else {
                    continue;
                };
                if group_starts.contains(&identity) {
                    // Reserve the space of one additional compact tab and its spacing.
                    end += f64::from(slot.compact + spacing);
                }
                // Round shared boundaries so transferring space between buttons
                // cannot create or lose a pixel at their join.
                let x = end.round() as i32;
                end += slot.spring.value.max(0.0);
                self.set_slot_width(slot, end.round() as i32 - x);
                if slot.layout_x != Some(x) {
                    let (px, py) = self.axes(f64::from(x), 0.0);
                    self.move_(&slot.button, px, py);
                    slot.layout_x = Some(x);
                }
                end += f64::from(spacing);
            }
        }

        let selected_geometry = imp.selected.get().and_then(|sel| {
            let buttons = imp.buttons.borrow();
            let slot = buttons.get(&sel)?;
            Some((slot.layout_x?, slot.layout_width?))
        });

        let mut hl_guard = imp.highlight.borrow_mut();
        let Some(ref mut hl) = *hl_guard else {
            return;
        };

        let Some((selected_x, width)) = selected_geometry else {
            hl.x.snap(0.0);
            hl.area.set_visible(false);
            return;
        };

        if imp.reduced.get() {
            hl.y.snap(f64::from(hl.height));
        } else {
            let distance = (hl.travel_target_x - hl.travel_start_x).abs();
            let envelope = squeeze_envelope(distance, hl.x.value, hl.travel_start_x);
            hl.y.retarget(f64::from(hl.height) - hl.travel_squeeze * envelope);
        }

        let height = if hl.height > 0 {
            (hl.y.value.round() as i32).max(1)
        } else {
            0
        };
        if hl.layout_width != Some(width) || hl.layout_height != Some(height) {
            let (w, h) = self.axes(width, height);
            hl.area.set_size_request(w, h);
            hl.layout_width = Some(width);
            hl.layout_height = Some(height);
        }
        hl.area.set_visible(width > 0);

        let maximum_x = (end.round() as i32 - spacing - width).max(0);
        let target_x = f64::from(selected_x);
        if snap_highlight {
            hl.x.snap(target_x);
        } else {
            hl.x.retarget(target_x);
        }
        hl.travel_target_x = target_x;

        let visual_x = (hl.x.value.round() as i32).clamp(0, maximum_x);
        let visual_y = ((hl.height - height) / 2).max(0);
        if hl.layout_x != Some(visual_x) || hl.layout_y != Some(visual_y) {
            let (px, py) = self.axes(f64::from(visual_x), f64::from(visual_y));
            self.move_(&hl.area, px, py);
            hl.layout_x = Some(visual_x);
            hl.layout_y = Some(visual_y);
        }
    }

    fn animate(&self) {
        let imp = self.imp();
        if imp.closed.get()
            || imp.reduced.get()
            || !self.is_mapped()
            || imp.tick_id.borrow().is_some()
        {
            return;
        }
        let any_moving = imp.buttons.borrow().values().any(|s| s.spring.is_moving())
            || imp
                .highlight
                .borrow()
                .as_ref()
                .is_some_and(|hl| hl.x.is_moving() || hl.y.is_moving());
        if !any_moving {
            return;
        }
        imp.last_frame_us.set(None);
        let id = self.add_tick_callback(|widget, clock| {
            if let Some(ws) = widget.downcast_ref::<Self>() {
                ws.on_frame(clock)
            } else {
                glib::ControlFlow::Break
            }
        });
        *imp.tick_id.borrow_mut() = Some(id);
        self.queue_draw();
    }

    fn on_frame(&self, clock: &gdk4::FrameClock) -> glib::ControlFlow {
        let imp = self.imp();
        let now = clock.frame_time();
        let seconds = match imp.last_frame_us.get() {
            Some(prev) if now > prev => (now - prev) as f64 / 1_000_000.0,
            _ => 0.0,
        };
        imp.last_frame_us.set(Some(now));

        let mut moving = false;
        for slot in imp.buttons.borrow_mut().values_mut() {
            if slot.spring.is_moving() && slot.spring.step(seconds) {
                moving = true;
            }
        }
        if let Some(ref mut hl) = *imp.highlight.borrow_mut() {
            if hl.x.is_moving() && hl.x.step(seconds) {
                moving = true;
            }
            if hl.y.is_moving() && hl.y.step(seconds) {
                moving = true;
            }
        }
        self.layout_children(false);
        if let Some(ref hl) = *imp.highlight.borrow() {
            moving = moving || hl.x.is_moving() || hl.y.is_moving();
        }
        if moving {
            glib::ControlFlow::Continue
        } else {
            *imp.tick_id.borrow_mut() = None;
            imp.last_frame_us.set(None);
            glib::ControlFlow::Break
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn squeeze_and_envelope_math_boundaries() {
        // Zero height, zero tabs, or zero jump -> zero squeeze.
        assert_eq!(maximum_squeeze(0, 5, 4), 0.0);
        assert_eq!(maximum_squeeze(32, 0, 4), 0.0);
        assert_eq!(maximum_squeeze(32, 5, 0), 0.0);

        // Full strip (5+ tabs) and 4+ workspace jump -> capped at 16% of height.
        assert!((maximum_squeeze(25, 10, 8) - 4.0).abs() < 1e-9);
        assert!((maximum_squeeze(25, 5, 2) - 2.0).abs() < 1e-9);

        // Envelope is 0 at endpoints and 1.0 in the middle cruise plateau.
        assert_eq!(squeeze_envelope(100.0, 0.0, 0.0), 0.0);
        assert_eq!(squeeze_envelope(100.0, 50.0, 0.0), 1.0);
        assert_eq!(squeeze_envelope(100.0, 100.0, 0.0), 0.0);
        assert_eq!(squeeze_envelope(0.2, 0.1, 0.0), 0.0);
    }
}
