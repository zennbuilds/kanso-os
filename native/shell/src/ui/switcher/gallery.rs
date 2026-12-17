//! Gallery geometry and frame-clock movement for keyed window cards.

use std::cell::{Cell, RefCell};
use std::rc::Rc;

use gtk4::prelude::*;

use super::{
    CARD_CHROME_HEIGHT, CARD_CHROME_WIDTH, Card, CardSize, PANEL_GUTTER,
    orientation::{Orientation, STRIP_HEIGHT},
    preview_key,
};
use crate::platform::hyprland::HyprClient;
use crate::platform::switcher_wayland::PreviewKey;
use crate::state::switcher::Selection;

const DURATION_US: i64 = 115_000;
const MAX_WIDTH: i32 = 1168;
const MAX_FRONT_WIDTH: i32 = 676;
const OUTER_MARGIN: i32 = 14;
const ACTION_PEEK: i32 = 54;
const EDGE_TRAVEL: f32 = 27.0;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) struct Gallery {
    width: i32,
    height: i32,
    front: CardSize,
}

#[derive(Clone, Copy, Debug, PartialEq)]
struct Pose {
    x: f32,
    y: f32,
    scale: f32,
    tilt: f32,
    depth: f32,
    opacity: f32,
    dim: f32,
}

impl Pose {
    fn transform(self, allocation: CardSize) -> gtk4::gsk::Transform {
        let half_width = (allocation.width + CARD_CHROME_WIDTH) as f32 * 0.5;
        let half_height = (allocation.preview_height + CARD_CHROME_HEIGHT) as f32 * 0.5;
        gtk4::gsk::Transform::new()
            .translate(&gtk4::graphene::Point::new(
                self.x + half_width * self.scale,
                self.y + half_height * self.scale,
            ))
            .rotate(self.tilt)
            .scale(self.scale, self.scale)
            .translate(&gtk4::graphene::Point::new(-half_width, -half_height))
    }

    fn offstage(self, slot: i32) -> Self {
        Self {
            x: self.x + slot.signum() as f32 * EDGE_TRAVEL,
            y: self.y + 9.0,
            scale: self.scale * 0.93,
            depth: -1.0,
            opacity: 0.0,
            ..self
        }
    }
}

#[derive(Clone, Copy, Debug)]
struct Plate {
    slot: i32,
    pose: Pose,
}

impl Gallery {
    pub(super) fn fit(width: i32, height: i32) -> Self {
        let width = (width - 2 * PANEL_GUTTER).clamp(164, MAX_WIDTH);
        let front_width = (width * 5 / 8).min(MAX_FRONT_WIDTH);
        let preview_height = (front_width * 9 / 16).min((height - 124 - STRIP_HEIGHT).max(32));
        Self {
            width,
            height: preview_height + CARD_CHROME_HEIGHT + 48,
            front: CardSize {
                width: front_width,
                preview_height,
            },
        }
    }

    /// Order the back plates before the front plate. A slot is relative to the
    /// selection, while a window's identity stays attached to its own card.
    fn plates(self, count: usize, selected: usize) -> Vec<(usize, Plate)> {
        let full_width = (self.front.width + CARD_CHROME_WIDTH) as f32;
        let half_gap = (self.width as f32 - full_width) * 0.5;
        let near_edge = (half_gap / 3.0).floor();
        let mut plates = Vec::with_capacity(count.min(5));
        for (slot, minimum) in [(-2i32, 5), (2, 4), (-1, 3), (1, 2), (0, 1)] {
            let depth = slot.abs() as usize;
            if count < minimum || (depth == 2 && near_edge < (OUTER_MARGIN + ACTION_PEEK) as f32) {
                continue;
            }
            let scale = [1.0, 0.81, 0.69][depth];
            let edge = if depth == 1 {
                near_edge
            } else {
                OUTER_MARGIN as f32
            };
            let x = if slot < 0 {
                edge
            } else if slot > 0 {
                self.width as f32 - edge - full_width * scale
            } else {
                half_gap
            };
            let y =
                18.0 + self.front.preview_height as f32 * (1.0 - scale) * 0.5 + 8.0 * depth as f32;
            let tilt = [0.0, 3.0, 5.0][depth] * slot.signum() as f32;
            let pose = Pose {
                x,
                y,
                scale,
                tilt,
                depth: (2 - depth) as f32,
                opacity: 1.0,
                dim: [0.0, 0.075, 0.115][depth],
            };
            let index = (selected as i32 + slot).rem_euclid(count as i32) as usize;
            plates.push((index, Plate { slot, pose }));
        }
        plates
    }

    pub(super) fn indices(self, selection: &Selection) -> Vec<usize> {
        self.plates(selection.windows.len(), selection.index)
            .into_iter()
            .map(|(index, _)| index)
            .collect()
    }
}

#[derive(Clone, Copy)]
struct Motion {
    from: Pose,
    to: Pose,
    wraps: bool,
}

impl Motion {
    fn at(self, progress: f32) -> Pose {
        if progress >= 1.0 {
            return self.to;
        }
        let eased = 1.0 - (1.0 - progress.clamp(0.0, 1.0)).powi(3);
        let blend = |from: f32, to: f32| from + (to - from) * eased;
        // On a short carousel a card can wrap to the opposite edge. Let the
        // same card travel behind the rest of the deck for that leg.
        let recede = if self.wraps {
            4.0 * eased * (1.0 - eased)
        } else {
            0.0
        };
        Pose {
            x: blend(self.from.x, self.to.x),
            y: blend(self.from.y, self.to.y) + 26.0 * recede,
            scale: blend(self.from.scale, self.to.scale) - 0.13 * recede,
            tilt: blend(self.from.tilt, self.to.tilt),
            depth: blend(self.from.depth, self.to.depth) - 1.5 * recede,
            opacity: blend(self.from.opacity, self.to.opacity),
            dim: blend(self.from.dim, self.to.dim) + 0.035 * recede,
        }
    }
}

struct MovingCard {
    card: Rc<Card>,
    current: Pose,
    motion: Motion,
    slot: i32,
    departing: bool,
}

pub(super) struct GalleryStage {
    layout: Gallery,
    root: gtk4::Box,
    orientation: Orientation,
    stack: gtk4::Fixed,
    cards: RefCell<Vec<MovingCard>>,
    tick: RefCell<Option<gtk4::TickCallbackId>>,
    started: Cell<i64>,
}

impl GalleryStage {
    pub(super) fn new(layout: Gallery, choose: impl Fn(&PreviewKey) + 'static) -> Rc<Self> {
        let root = gtk4::Box::new(gtk4::Orientation::Vertical, 0);
        let deck = gtk4::Overlay::new();
        let measure = gtk4::Box::new(gtk4::Orientation::Horizontal, 0);
        measure.set_size_request(layout.width, layout.height);
        deck.set_child(Some(&measure));
        let stack = gtk4::Fixed::new();
        deck.add_overlay(&stack);
        deck.set_measure_overlay(&stack, false);
        root.append(&deck);
        let orientation = Orientation::new(layout.width, choose);
        root.append(orientation.widget());
        let stage = Rc::new(Self {
            layout,
            root,
            orientation,
            stack,
            cards: RefCell::new(Vec::new()),
            tick: RefCell::new(None),
            started: Cell::new(0),
        });
        let weak = Rc::downgrade(&stage);
        stage.root.connect_unmap(move |_| {
            if let Some(stage) = weak.upgrade() {
                stage.finish();
            }
        });
        stage
    }

    pub(super) fn widget(&self) -> &gtk4::Box {
        &self.root
    }

    pub(super) fn update_orientation(&self, selection: &Selection) {
        self.orientation.update(selection);
    }

    pub(super) fn retarget(
        self: &Rc<Self>,
        selection: &Selection,
        animate: bool,
        make_card: impl Fn(&HyprClient, CardSize, bool) -> Rc<Card>,
    ) -> Vec<Rc<Card>> {
        let animate = animate && self.root.is_mapped();
        let mut old = std::mem::take(&mut *self.cards.borrow_mut());
        let mut active = Vec::new();
        let mut moving = Vec::new();

        for (index, plate) in self.layout.plates(selection.windows.len(), selection.index) {
            let client = &selection.windows[index];
            let key = preview_key(client);
            let (card, previous, wraps) =
                if let Some(position) = old.iter().position(|entry| entry.card.key == key) {
                    let entry = old.swap_remove(position);
                    (entry.card, entry.current, entry.slot * plate.slot < 0)
                } else {
                    let card = make_card(client, self.layout.front, plate.slot < 0);
                    card.tile.add_css_class("plate");
                    self.stack.put(&card.tile, 0.0, 0.0);
                    let pose = plate.pose.offstage(plate.slot);
                    self.place(&card, pose);
                    (card, pose, false)
                };
            card.tile.set_can_target(true);
            card.set_badge_at_start(plate.slot < 0);
            active.push(Rc::clone(&card));
            moving.push(MovingCard {
                card,
                current: previous,
                slot: plate.slot,
                departing: false,
                motion: Motion {
                    from: previous,
                    to: plate.pose,
                    wraps,
                },
            });
        }

        // Keep a bounded number of outgoing cards even if selection changes
        // several times within one transition.
        old.sort_by(|a, b| b.current.opacity.total_cmp(&a.current.opacity));
        for (index, mut entry) in old.into_iter().enumerate() {
            if index >= active.len() || !animate || entry.current.opacity <= 0.0 {
                self.stack.remove(&entry.card.tile);
                continue;
            }
            // Retarget the fade from the rendered pose without pushing an
            // already-departing card farther away on each keypress.
            let to = if entry.departing {
                entry.motion.to
            } else {
                entry.motion.to.offstage(entry.slot)
            };
            entry.card.tile.set_can_target(false);
            entry.card.tile.remove_css_class("selected");
            entry.departing = true;
            entry.motion = Motion {
                from: entry.current,
                to,
                wraps: false,
            };
            moving.push(entry);
        }
        *self.cards.borrow_mut() = moving;
        if animate {
            self.started.set(glib::monotonic_time());
            self.start_tick();
        } else {
            self.finish();
        }
        active
    }

    pub(super) fn is_animating(&self) -> bool {
        self.tick.borrow().is_some()
    }

    fn start_tick(self: &Rc<Self>) {
        if self.tick.borrow().is_some() {
            return;
        }
        let weak = Rc::downgrade(self);
        let handle = self.root.add_tick_callback(move |_, clock| {
            let Some(stage) = weak.upgrade() else {
                return glib::ControlFlow::Break;
            };
            let fraction = (clock.frame_time() - stage.started.get()) as f32 / DURATION_US as f32;
            stage.apply(fraction);
            if fraction >= 1.0 {
                stage.tick.borrow_mut().take();
                glib::ControlFlow::Break
            } else {
                glib::ControlFlow::Continue
            }
        });
        *self.tick.borrow_mut() = Some(handle);
    }

    fn apply(&self, progress: f32) {
        let mut cards = self.cards.borrow_mut();
        if progress >= 1.0 {
            cards.retain(|entry| {
                if entry.departing {
                    self.stack.remove(&entry.card.tile);
                }
                !entry.departing
            });
        }
        let mut order = Vec::with_capacity(cards.len());
        for (index, entry) in cards.iter_mut().enumerate() {
            let pose = entry.motion.at(progress);
            if pose != entry.current {
                self.place(&entry.card, pose);
                entry.current = pose;
            }
            order.push(index);
        }
        order.sort_by(|&a, &b| {
            cards[a]
                .current
                .depth
                .total_cmp(&cards[b].current.depth)
                .then_with(|| cards[a].departing.cmp(&cards[b].departing).reverse())
                .then_with(|| cards[a].slot.abs().cmp(&cards[b].slot.abs()).reverse())
        });
        let mut previous = None;
        for index in order {
            let tile: &gtk4::Widget = cards[index].card.tile.upcast_ref();
            if tile.prev_sibling().as_ref() != previous {
                tile.insert_after(&self.stack, previous);
            }
            previous = Some(tile);
        }
    }

    fn place(&self, card: &Card, pose: Pose) {
        let transform = pose.transform(self.layout.front);
        self.stack.set_child_transform(&card.tile, Some(&transform));
        card.tile.set_opacity(f64::from(pose.opacity));
        card.scrim.set_opacity(f64::from(pose.dim));
    }

    pub(super) fn finish(&self) {
        if let Some(tick) = self.tick.borrow_mut().take() {
            tick.remove();
        }
        self.apply(1.0);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn gallery_keeps_stable_slots_and_fits_small_and_large_monitors() {
        let small = Gallery::fit(550, 350);
        for count in 1..=8 {
            let plates = small.plates(count, count - 1);
            let (selected, front) = plates.last().copied().expect("front plate");
            assert_eq!((selected, front.slot), (count - 1, 0));
            assert_eq!((front.pose.scale, front.pose.tilt), (1.0, 0.0));
            assert!(
                plates[..plates.len() - 1]
                    .iter()
                    .all(|(_, plate)| plate.pose.scale < 1.0)
            );
            assert_eq!(
                plates
                    .iter()
                    .map(|(index, _)| index)
                    .collect::<std::collections::HashSet<_>>()
                    .len(),
                count.min(3)
            );
        }
        assert!(small.width + 2 * PANEL_GUTTER <= 550);
        assert!(small.height + STRIP_HEIGHT < 350);
        assert!(Gallery::fit(344, 200).height + STRIP_HEIGHT <= 200);
        let large = Gallery::fit(1920, 1080);
        assert_eq!((large.width, large.front.width), (1168, 676));
        assert_eq!(large.plates(5, 0).len(), 5);
    }

    #[test]
    fn the_same_window_interpolates_between_slots_and_can_retarget_midway() {
        let layout = Gallery::fit(1920, 1080);
        let pose = |selected| {
            layout
                .plates(5, selected)
                .into_iter()
                .find(|(index, _)| *index == 1)
                .expect("retained card")
                .1
                .pose
        };
        let (side, front) = (pose(0), pose(1));
        let forward = Motion {
            from: side,
            to: front,
            wraps: false,
        };
        let halfway = forward.at(0.5);
        assert!(front.x < halfway.x && halfway.x < side.x);
        assert!(side.scale < halfway.scale && halfway.scale < front.scale);
        assert!(halfway.tilt.abs() < side.tilt.abs());
        assert!(front.dim < halfway.dim && halfway.dim < side.dim);
        assert_eq!(halfway.opacity, 1.0);
        let reverse = Motion {
            from: halfway,
            to: side,
            wraps: false,
        };
        assert_eq!(reverse.at(0.0), halfway);
        assert!(reverse.at(0.5).dim > halfway.dim);
        assert_eq!(reverse.at(1.0), side);
    }

    #[test]
    fn wrapping_plate_goes_behind_the_deck_without_a_position_jump() {
        let layout = Gallery::fit(1920, 1080);
        let left = layout.plates(3, 1)[0].1.pose;
        let right = layout.plates(3, 2)[1].1.pose;
        let wrap = Motion {
            from: left,
            to: right,
            wraps: true,
        };
        assert_eq!(wrap.at(0.0), left);
        assert!(wrap.at(0.2).depth < left.depth);
        assert_eq!(wrap.at(0.2).opacity, 1.0);
        assert!(wrap.at(0.2).dim > left.dim);
        assert_eq!(wrap.at(1.0), right);
    }
}
