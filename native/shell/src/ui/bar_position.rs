//! Right-button docking preview and sideways text for the bar.

use std::cell::{Cell, RefCell};
use std::rc::Rc;

use gtk4::prelude::*;
use gtk4::subclass::prelude::*;
use gtk4::{graphene, gsk};
use gtk4_layer_shell::{Edge, LayerShell};

use crate::config::css::bar_corner_radius;
use crate::config::preferences::{BarPosition, ShellPreferences};
use crate::config::theme::Palette;
use crate::platform::layer::{self, EdgeMargins, LayerConfig};
use crate::ui::swoosh::rounded_rect_path;

const SNAP_DISTANCE: f64 = 96.0;
const SNAP_HOLD_MARGIN: f64 = 24.0;
const DRAG_THRESHOLD: f64 = 8.0;

type BarRects = [Option<graphene::Rect>; 3];

fn snap_edge(
    x: f64,
    y: f64,
    width: f64,
    height: f64,
    snapped: Option<BarPosition>,
) -> Option<BarPosition> {
    if !(0.0..=width).contains(&x) || !(0.0..=height).contains(&y) {
        return None;
    }
    [
        (y, BarPosition::Top),
        (x, BarPosition::Left),
        (height - y, BarPosition::Bottom),
        (width - x, BarPosition::Right),
    ]
    .into_iter()
    .map(|(distance, edge)| {
        // Keep the shown edge through small movements, including across a corner.
        let margin = if snapped == Some(edge) {
            SNAP_HOLD_MARGIN
        } else {
            0.0
        };
        (distance - margin, edge)
    })
    .min_by(|a, b| a.0.total_cmp(&b.0))
    .filter(|(distance, _)| *distance <= SNAP_DISTANCE)
    .map(|(_, edge)| edge)
}

struct Outline {
    parts: BarRects,
    prefs: ShellPreferences,
    side_title_length: Option<f64>,
    monitor: (i32, i32),
    window: (i32, i32),
    preview: bool,
}

impl Outline {
    fn paint(&self, cr: &cairo::Context, edge: BarPosition, color: &gdk4::RGBA, radius: i32) {
        let vertical = edge.is_vertical();
        let source_vertical = self.prefs.position.is_vertical();
        let (width, height) = self.monitor;
        let margins = EdgeMargins::bar(edge, &self.prefs.margins, self.preview);
        let span = if vertical {
            height - margins.top - margins.bottom
        } else {
            width - margins.left - margins.right
        };
        let source_span = if source_vertical {
            self.window.1
        } else {
            self.window.0
        };
        let thickness = if source_vertical {
            self.window.0
        } else {
            self.window.1
        };
        let size = if vertical {
            (thickness, span)
        } else {
            (span, thickness)
        };
        let (x, y) = layer::bar_origin(edge, margins, self.monitor, size);
        let along = |rect: &graphene::Rect| {
            if source_vertical {
                (f64::from(rect.y()), f64::from(rect.height()))
            } else {
                (f64::from(rect.x()), f64::from(rect.width()))
            }
        };
        let continuous = self.prefs.layout == "continuous";
        let perpendicular = vertical != source_vertical;
        let first_inset = self.parts[0].as_ref().map_or(0.0, |r| along(r).0);
        let last_inset = self.parts[2].as_ref().map_or(0.0, |r| {
            let (position, length) = along(r);
            f64::from(source_span) - position - length
        });
        let mut lengths = self
            .parts
            .each_ref()
            .map(|part| part.as_ref().map_or(0.0, |r| along(r).1));
        let span = f64::from(span);
        let gap = 12.0;
        if perpendicular && !continuous {
            if vertical && self.parts[1].is_some() && let Some(length) = self.side_title_length {
                lengths[1] = length;
            }
            let gap_count = self
                .parts
                .iter()
                .filter(|part| part.is_some())
                .count()
                .saturating_sub(1) as f64;
            let available = (span - first_inset - last_inset - gap_count * gap).max(0.0);
            let fit = (available / lengths.iter().sum::<f64>().max(1.0)).min(1.0);
            lengths.iter_mut().for_each(|length| *length *= fit);
        }
        for (i, part) in self.parts.iter().enumerate() {
            let Some(rect) = part else { continue };
            let (mut along, _) = along(rect);
            let (across, depth) = if source_vertical {
                (rect.x(), rect.width())
            } else {
                (rect.y(), rect.height())
            };
            let mut length = lengths[i];
            if continuous {
                length += span - f64::from(source_span);
            } else if perpendicular {
                along = match i {
                    0 => first_inset,
                    1 => {
                        let start = first_inset + lengths[0] + gap;
                        let end = span - last_inset - lengths[2] - gap - length;
                        ((span - length) / 2.0).clamp(start, end.max(start))
                    }
                    _ => span - last_inset - length,
                };
            }
            let (x, y, w, h) = if vertical {
                (
                    f64::from(x) + f64::from(across),
                    f64::from(y) + along,
                    f64::from(depth),
                    length,
                )
            } else {
                (
                    f64::from(x) + along,
                    f64::from(y) + f64::from(across),
                    length,
                    f64::from(depth),
                )
            };
            if w <= 2.0 || h <= 2.0 {
                continue;
            }
            let _ = cr.save();
            rounded_rect_path(cr, x, y, w, h, f64::from(radius));
            cr.set_source_rgba(0.03, 0.08, 0.12, 0.30);
            let _ = cr.fill_preserve();
            // Keep the outline inside the actual bar silhouette.
            cr.clip_preserve();
            cr.set_line_width(7.0);
            cr.set_source_rgba(0.03, 0.08, 0.12, 0.65);
            let _ = cr.stroke_preserve();
            cr.set_line_width(4.0);
            cr.set_source_rgba(
                f64::from(color.red()),
                f64::from(color.green()),
                f64::from(color.blue()),
                1.0,
            );
            let _ = cr.stroke();
            let _ = cr.restore();
        }
    }
}

fn spawn_zone_hold(
    monitor: &gdk4::Monitor,
    edge: BarPosition,
    margins: &crate::config::preferences::Margins,
    zone: i32,
    preview: bool,
) -> gtk4::Window {
    let hold = gtk4::Window::builder()
        .decorated(false)
        .can_target(false)
        .focusable(false)
        .build();
    hold.add_css_class("bar-drag-preview");
    let cfg = LayerConfig::bar("kanso-bar-drag", edge, margins, zone, preview);
    layer::init_layer_window(&hold, Some(monitor), &cfg);
    hold.set_default_size(1, 1);
    hold.connect_realize(layer::clear_input_region);
    hold.connect_map(layer::clear_input_region);
    hold.present();
    hold
}

struct Drag {
    start: (f64, f64),
    origin: (i32, i32),
    outline: Rc<Outline>,
    target: Rc<Cell<(Option<BarPosition>, f64, f64)>>,
    overlay: (gtk4::Window, gtk4::DrawingArea),
    moved: bool,
    window: glib::WeakRef<gtk4::ApplicationWindow>,
    zone_holds: Vec<(BarPosition, gtk4::Window)>,
    keep_edge: Option<BarPosition>,
}

impl Drag {
    fn pointer_edge(&self, dx: f64, dy: f64) -> Option<BarPosition> {
        self.offset(
            f64::from(self.origin.0) + self.start.0 + dx,
            f64::from(self.origin.1) + self.start.1 + dy,
        )
    }

    fn offset(&self, screen_x: f64, screen_y: f64) -> Option<BarPosition> {
        let (width, height) = self.outline.monitor;
        snap_edge(
            screen_x,
            screen_y,
            f64::from(width),
            f64::from(height),
            self.target.get().0,
        )
    }
}

impl Drop for Drag {
    fn drop(&mut self) {
        let bar = self.window.upgrade();
        if let Some(window) = &bar {
            if let Some(child) = window.child() {
                child.set_cursor(None);
            }
            window.set_cursor(None);
        }
        self.overlay.0.close();
        for (edge, hold) in self.zone_holds.drain(..) {
            if self.keep_edge == Some(edge) {
                // Leave the destination reserved until the replacement bar maps.
                if let Some(window) = &bar {
                    let weak = hold.downgrade();
                    window.connect_destroy(move |_| {
                        let weak = weak.clone();
                        glib::idle_add_local_once(move || {
                            if let Some(hold) = weak.upgrade() {
                                hold.close();
                            }
                        });
                    });
                }
                glib::timeout_add_local_once(std::time::Duration::from_secs(1), move || {
                    hold.close();
                });
            } else {
                hold.close();
            }
        }
    }
}

pub(super) fn drag_appearance(palette: &Palette, prefs: &ShellPreferences) -> (gdk4::RGBA, i32) {
    let hex = if palette.theme == "dot_mono" {
        &palette.fg
    } else {
        &palette.primary
    };
    (
        gdk4::RGBA::parse(hex).unwrap_or(gdk4::RGBA::WHITE),
        bar_corner_radius(palette, prefs),
    )
}

#[allow(clippy::too_many_arguments)]
pub(super) fn bind_drag(
    window: &gtk4::ApplicationWindow,
    monitor: &gdk4::Monitor,
    prefs: &ShellPreferences,
    appearance: Rc<Cell<(gdk4::RGBA, i32)>>,
    preview: bool,
    parts: [&gtk4::Widget; 3],
    title_contents: [&gtk4::Widget; 3],
    write_position: Rc<dyn Fn(BarPosition)>,
) {
    let gesture = gtk4::GestureDrag::builder().button(3).build();
    gesture.set_propagation_phase(gtk4::PropagationPhase::Capture);
    let state = Rc::new(RefCell::new(None::<Drag>));
    let begin = Rc::clone(&state);
    let source = window.downgrade();
    let monitor = monitor.clone();
    let position = prefs.position;
    let prefs = prefs.clone();
    let parts = parts.map(|part| part.downgrade());
    let title_contents = title_contents.map(|part| part.downgrade());

    gesture.connect_drag_begin(move |gesture, x, y| {
        let Some(window) = source.upgrade() else {
            return;
        };
        gesture.set_state(gtk4::EventSequenceState::Claimed);
        let monitor_geom = monitor.geometry();
        let output = (monitor_geom.width(), monitor_geom.height());
        let size = (window.width(), window.height());
        let mut prefs = prefs.clone();
        let (edge, start, end) = match position {
            BarPosition::Top => (Edge::Top, Edge::Left, Edge::Right),
            BarPosition::Bottom => (Edge::Bottom, Edge::Left, Edge::Right),
            BarPosition::Left => (Edge::Left, Edge::Top, Edge::Bottom),
            BarPosition::Right => (Edge::Right, Edge::Top, Edge::Bottom),
        };
        prefs.margins.top = window.margin(edge)
            - if preview {
                layer::PREVIEW_TOP_OFFSET
            } else {
                0
            };
        prefs.margins.left = window.margin(start);
        prefs.margins.right = window.margin(end);
        let origin = layer::bar_origin(
            position,
            EdgeMargins::bar(position, &prefs.margins, preview),
            output,
            size,
        );
        let bounds = |part: &gtk4::Widget| {
            part.is_mapped()
                .then(|| part.compute_bounds(&window))
                .flatten()
        };
        let middle_mapped = parts[1].upgrade().is_some_and(|part| part.is_mapped());
        let side_title_length =
            (!position.is_vertical() && prefs.layout == "pills" && middle_mapped).then(|| {
                let [title, media, companion] = title_contents
                    .each_ref()
                    .map(|part| part.upgrade().filter(|part| part.is_mapped()));
                let text = title
                    .or_else(|| media.clone())
                    .map_or(0, |part| part.measure(gtk4::Orientation::Horizontal, -1).1)
                    .min(output.1 / 4);
                let media_art = media.map_or(0, |_| prefs.icon_size + 16);
                let orb = companion
                    .map_or(0, |part| part.measure(gtk4::Orientation::Vertical, -1).1);
                f64::from(text + media_art + orb + prefs.pill_padding_h * 2 + 8)
            });
        let outline = Rc::new(Outline {
            parts: if prefs.layout == "continuous" {
                [window.child().and_then(|part| bounds(&part)), None, None]
            } else {
                parts
                    .each_ref()
                    .map(|part| part.upgrade().and_then(|part| bounds(&part)))
            },
            prefs,
            side_title_length,
            monitor: output,
            window: size,
            preview,
        });

        // The live bar keeps its original reservation and geometry. Reserve
        // only the other three edges so pressing never briefly frees its edge.
        let current_zone = window.exclusive_zone();
        let mut zone_holds = Vec::new();
        if !preview && current_zone > 0 {
            for edge in [BarPosition::Top, BarPosition::Bottom, BarPosition::Left, BarPosition::Right] {
                if edge != position {
                    zone_holds.push((
                        edge,
                        spawn_zone_hold(&monitor, edge, &outline.prefs.margins, current_zone, preview),
                    ));
                }
            }
        }

        let overlay = gtk4::Window::builder()
            .decorated(false)
            .can_target(false)
            .focusable(false)
            .build();
        overlay.add_css_class("bar-drag-preview");
        layer::init_layer_window(&overlay, Some(&monitor), &LayerConfig::bar_drag());
        overlay.connect_realize(layer::clear_input_region);
        overlay.connect_map(|win| {
            layer::clear_input_region(win);
            if let Some(surface) = win.surface() {
                surface.connect_layout(|surf, _, _| {
                    let region = cairo::Region::create();
                    surf.set_input_region(Some(&region));
                });
            }
            let weak = win.downgrade();
            glib::idle_add_local_once(move || {
                if let Some(win) = weak.upgrade() {
                    layer::clear_input_region(&win);
                }
            });
        });
        let drawing = gtk4::DrawingArea::new();
        let target = Rc::new(Cell::new((Some(position), 0.0, 0.0)));
        let draw_outline = Rc::clone(&outline);
        let draw_target = Rc::clone(&target);
        let draw_appearance = Rc::clone(&appearance);
        drawing.set_draw_func(move |_, cr, _, _| {
            let (edge, dx, dy) = draw_target.get();
            if edge.is_none() {
                cr.translate(dx, dy);
            }
            let (color, radius) = draw_appearance.get();
            draw_outline.paint(cr, edge.unwrap_or(draw_outline.prefs.position), &color, radius);
        });
        overlay.set_child(Some(&drawing));
        window.set_cursor_from_name(Some("grabbing"));
        if let Some(child) = window.child() {
            child.set_cursor_from_name(Some("grabbing"));
        }
        overlay.present();

        *begin.borrow_mut() = Some(Drag {
            start: (x, y),
            origin,
            outline,
            target,
            overlay: (overlay, drawing),
            moved: false,
            window: window.downgrade(),
            zone_holds,
            keep_edge: None,
        });
    });

    let update = Rc::clone(&state);
    gesture.connect_drag_update(move |_, dx, dy| {
        let mut state = update.borrow_mut();
        let Some(drag) = state.as_mut() else { return };
        drag.moved |= dx.hypot(dy) >= DRAG_THRESHOLD;
        drag.target.set((drag.pointer_edge(dx, dy), dx, dy));
        drag.overlay.1.queue_draw();
    });

    let finish = Rc::clone(&state);
    gesture.connect_drag_end(move |_, dx, dy| {
        if let Some(mut drag) = finish.borrow_mut().take() {
            let moved = drag.moved || dx.hypot(dy) >= DRAG_THRESHOLD;
            let edge = drag.pointer_edge(dx, dy);
            let target = edge.filter(|&edge| moved && edge != position);
            drag.keep_edge = target;
            drop(drag);
            if let Some(edge) = target {
                write_position(edge);
            }
        }
    });
    let cancel = Rc::clone(&state);
    gesture.connect_cancel(move |_, _| {
        cancel.borrow_mut().take();
    });
    window.connect_unmap(move |_| {
        state.borrow_mut().take();
    });
    window.add_controller(gesture);
}

mod imp {
    use super::*;

    #[derive(Default)]
    pub struct Sideways {
        pub clockwise: Cell<bool>,
    }

    #[glib::object_subclass]
    impl ObjectSubclass for Sideways {
        const NAME: &'static str = "KansoBarSideways";
        type Type = super::Sideways;
        type ParentType = gtk4::Widget;
    }

    impl ObjectImpl for Sideways {
        fn dispose(&self) {
            if let Some(child) = self.obj().first_child() {
                child.unparent();
            }
        }
    }

    impl WidgetImpl for Sideways {
        fn measure(&self, axis: gtk4::Orientation, size: i32) -> (i32, i32, i32, i32) {
            let Some(child) = self.obj().first_child() else {
                return (0, 0, -1, -1);
            };
            let opposite = if axis == gtk4::Orientation::Horizontal {
                gtk4::Orientation::Vertical
            } else {
                gtk4::Orientation::Horizontal
            };
            let (min, natural, _, _) = child.measure(opposite, size);
            (min, natural, -1, -1)
        }

        fn size_allocate(&self, width: i32, height: i32, _: i32) {
            if let Some(child) = self.obj().first_child() {
                let (x, y, angle) = if self.clockwise.get() {
                    (width, 0, 90.0)
                } else {
                    (0, height, -90.0)
                };
                let transform = gsk::Transform::new()
                    .translate(&graphene::Point::new(x as f32, y as f32))
                    .rotate(angle);
                child.allocate(height, width, -1, Some(transform));
            }
        }

        fn snapshot(&self, snapshot: &gtk4::Snapshot) {
            let widget = self.obj();
            if let Some(child) = widget.first_child() {
                widget.snapshot_child(&child, snapshot);
            }
        }
    }
}

glib::wrapper! {
    pub struct Sideways(ObjectSubclass<imp::Sideways>)
        @extends gtk4::Widget, @implements gtk4::Accessible, gtk4::Buildable, gtk4::ConstraintTarget;
}

impl Sideways {
    pub(super) fn wrap(position: BarPosition, child: &impl IsA<gtk4::Widget>) -> gtk4::Widget {
        if !position.is_vertical() {
            return child.clone().upcast();
        }
        let wrapper: Self = glib::Object::new();
        wrapper.imp().clockwise.set(position == BarPosition::Right);
        wrapper.set_halign(gtk4::Align::Center);
        child.set_parent(&wrapper);
        wrapper.upcast()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn nearest_edge_snaps_and_center_cancels() {
        let edge = |x, y| snap_edge(x, y, 1280.0, 720.0, None);
        assert_eq!(edge(1.0, 20.0), Some(BarPosition::Left));
        assert_eq!(edge(400.0, 10.0), Some(BarPosition::Top));
        assert_eq!(edge(1000.0, 700.0), Some(BarPosition::Bottom));
        assert_eq!(edge(1260.0, 400.0), Some(BarPosition::Right));
        assert_eq!(edge(400.0, 400.0), None);
        assert_eq!(edge(-1.0, 400.0), None);
    }
}
