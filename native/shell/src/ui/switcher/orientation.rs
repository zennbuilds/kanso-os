//! The Gallery position strip follows the frozen workspace order of a gesture.

use std::cell::RefCell;
use std::ops::Range;
use std::rc::Rc;

use gtk4::prelude::*;

use super::{preview_key, window_title};
use crate::platform::switcher_wayland::PreviewKey;
use crate::state::switcher::Selection;

pub(super) const STRIP_HEIGHT: i32 = 32;
const TARGET_SIZE: i32 = 22;
const COUNTER_WIDTH: i32 = 64;
const STRIP_PADDING_AND_GAP: i32 = 22;
const MAX_MARKS: i32 = 15;

struct Page {
    range: Range<usize>,
    slots: usize,
    counter_width: i32,
    previous: Option<usize>,
    next: Option<usize>,
    overflow: bool,
}

impl Page {
    fn fit(width: i32, count: usize, selected: usize) -> Self {
        let digits = count.checked_ilog10().unwrap_or(0) as i32 + 1;
        let counter_width = COUNTER_WIDTH.max(digits * 14 + 16);
        let available = width - STRIP_PADDING_AND_GAP - counter_width;
        let capacity = (available / TARGET_SIZE).clamp(1, MAX_MARKS) as usize;
        let overflow = count > capacity;
        let slots = if overflow {
            ((available - 2 * TARGET_SIZE) / TARGET_SIZE).clamp(1, MAX_MARKS) as usize
        } else {
            count.max(1)
        };
        let start = selected / slots * slots;
        let end = (start + slots).min(count);
        Self {
            range: start..end,
            slots,
            counter_width,
            previous: start.checked_sub(1),
            next: (end < count).then_some(end),
            overflow,
        }
    }
}

type Pick = Rc<dyn Fn(&PreviewKey)>;

struct PageButton {
    widget: gtk4::Button,
    destination: Rc<RefCell<Option<PreviewKey>>>,
}

impl PageButton {
    fn new(icon: &str, label: &str, pick: Pick) -> Self {
        let widget = new_button();
        let image = gtk4::Image::from_icon_name(icon);
        image.set_pixel_size(12);
        widget.set_child(Some(&image));
        widget.update_property(&[gtk4::accessible::Property::Label(label)]);
        let destination = Rc::new(RefCell::new(None::<PreviewKey>));
        let target = Rc::clone(&destination);
        widget.connect_clicked(move |_| {
            let key = target.borrow().clone();
            if let Some(key) = key {
                pick(&key);
            }
        });
        Self {
            widget,
            destination,
        }
    }

    fn update(&self, selection: &Selection, destination: Option<usize>, visible: bool) {
        self.widget.set_visible(visible);
        self.widget.set_sensitive(destination.is_some());
        *self.destination.borrow_mut() =
            destination.map(|index| preview_key(&selection.windows[index]));
    }
}

struct Mark {
    key: PreviewKey,
    button: gtk4::Button,
}

pub(super) struct Orientation {
    width: i32,
    root: gtk4::Box,
    marks: gtk4::Box,
    buttons: RefCell<Vec<Mark>>,
    counter: gtk4::Label,
    previous: PageButton,
    next: PageButton,
    pick: Pick,
}

impl Orientation {
    pub(super) fn new(width: i32, pick: impl Fn(&PreviewKey) + 'static) -> Self {
        let pick: Pick = Rc::new(pick);
        let root = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
        root.add_css_class("kanso-switcher-orientation");
        root.set_halign(gtk4::Align::Center);
        let navigation = gtk4::Box::new(gtk4::Orientation::Horizontal, 0);
        let previous =
            PageButton::new("go-previous-symbolic", "Previous windows", Rc::clone(&pick));
        let next = PageButton::new("go-next-symbolic", "Next windows", Rc::clone(&pick));
        let marks = gtk4::Box::new(gtk4::Orientation::Horizontal, 0);
        navigation.append(&previous.widget);
        navigation.append(&marks);
        navigation.append(&next.widget);
        root.append(&navigation);
        let counter = gtk4::Label::new(None);
        counter.add_css_class("kanso-switcher-count");
        root.append(&counter);
        Self {
            width,
            root,
            marks,
            buttons: RefCell::new(Vec::new()),
            counter,
            previous,
            next,
            pick,
        }
    }

    pub(super) fn widget(&self) -> &gtk4::Box {
        &self.root
    }

    pub(super) fn update(&self, selection: &Selection) {
        let count = selection.windows.len();
        let page = Page::fit(self.width, count, selection.index);
        let keys: Vec<_> = page
            .range
            .clone()
            .map(|index| preview_key(&selection.windows[index]))
            .collect();
        let mut buttons = self.buttons.borrow_mut();
        if !buttons.iter().map(|mark| &mark.key).eq(keys.iter()) {
            while let Some(child) = self.marks.first_child() {
                self.marks.remove(&child);
            }
            *buttons = keys
                .into_iter()
                .map(|key| {
                    let button = new_button();
                    let tick = gtk4::Box::new(gtk4::Orientation::Horizontal, 0);
                    tick.add_css_class("kanso-switcher-position-mark");
                    tick.set_halign(gtk4::Align::Center);
                    tick.set_valign(gtk4::Align::Center);
                    button.set_child(Some(&tick));
                    let pick = Rc::clone(&self.pick);
                    let target = key.clone();
                    button.connect_clicked(move |_| pick(&target));
                    self.marks.append(&button);
                    Mark { key, button }
                })
                .collect();
        }
        for (index, mark) in page.range.zip(buttons.iter()) {
            let client = &selection.windows[index];
            let title = window_title(client);
            if mark.button.tooltip_text().as_deref() != Some(title) {
                mark.button.set_tooltip_text(Some(title));
            }
            let label = format!("Window {} of {count}, {title}", index + 1);
            mark.button
                .update_property(&[gtk4::accessible::Property::Label(&label)]);
            if index == selection.index {
                mark.button.add_css_class("current");
            } else {
                mark.button.remove_css_class("current");
            }
            mark.button
                .update_state(&[gtk4::accessible::State::Selected(Some(
                    index == selection.index,
                ))]);
        }
        self.marks
            .set_size_request(page.slots as i32 * TARGET_SIZE, -1);
        self.previous
            .update(selection, page.previous, page.overflow);
        self.next.update(selection, page.next, page.overflow);
        self.counter.set_size_request(page.counter_width, -1);
        self.counter
            .set_label(&format!("{} / {count}", selection.index + 1));
        self.counter
            .update_property(&[gtk4::accessible::Property::Label(&format!(
                "Window {} of {count}",
                selection.index + 1
            ))]);
    }
}

fn new_button() -> gtk4::Button {
    let button = gtk4::Button::new();
    button.add_css_class("kanso-switcher-position-button");
    button.set_size_request(TARGET_SIZE, TARGET_SIZE);
    button.set_focus_on_click(false);
    button.set_focusable(false);
    button
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn empty_selection_has_no_destination() {
        let page = Page::fit(164, 0, 0);
        assert!(page.range.is_empty());
        assert_eq!((page.previous, page.next), (None, None));
    }

    #[test]
    fn a_short_list_keeps_every_window_in_place() {
        for index in 0..8 {
            let page = Page::fit(420, 8, index);
            assert_eq!(page.range, 0..8);
            assert_eq!(page.slots, 8);
            assert!(!page.overflow);
        }
    }

    #[test]
    fn long_lists_page_without_omitting_the_selected_window_or_overflowing() {
        for width in [164, 240, 550, 1168] {
            for selected in [0, 5, 49, 103, 159] {
                let page = Page::fit(width, 160, selected);
                assert!(page.overflow);
                assert!(page.range.contains(&selected));
                assert_eq!(page.previous, page.range.start.checked_sub(1));
                assert_eq!(page.next, (page.range.end < 160).then_some(page.range.end));
                assert!(
                    (page.slots as i32 + 2) * TARGET_SIZE
                        + page.counter_width
                        + STRIP_PADDING_AND_GAP
                        <= width
                );
            }
        }
    }
}
