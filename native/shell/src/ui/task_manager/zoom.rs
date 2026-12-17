use std::cell::Cell;
use std::fmt::Write;
use std::rc::Rc;

use gdk4::{Key, ModifierType, ScrollUnit};
use gtk4::prelude::*;

const DEFAULT: i32 = 100;
const MIN: i32 = 80;
const MAX: i32 = 150;
const STEP: i32 = 10;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Action {
    In,
    Out,
    Reset,
}

impl Action {
    fn percent(self, current: i32) -> i32 {
        match self {
            Self::In => (current + STEP).min(MAX),
            Self::Out => (current - STEP).max(MIN),
            Self::Reset => DEFAULT,
        }
    }
}

pub(super) fn css_rules() -> String {
    let mut css = String::new();
    for percent in (MIN..=MAX).step_by(STEP as usize) {
        let scale = f64::from(percent) / 100.0;
        let _ = writeln!(
            css,
            "window.tm-window.tm-zoom-{percent} {{ --tm-px: {scale}px; }}"
        );
    }
    css
}

pub(super) struct Zoom {
    percent: Cell<i32>,
    window: glib::WeakRef<gtk4::ApplicationWindow>,
    out: gtk4::Button,
    reset: gtk4::Button,
    value: gtk4::Label,
    in_: gtk4::Button,
}

impl Zoom {
    pub(super) fn install(window: &gtk4::ApplicationWindow, rail: &gtk4::Box) -> Rc<Self> {
        let controls = gtk4::Box::new(gtk4::Orientation::Horizontal, 0);
        controls.add_css_class("tm-zoom");
        controls.set_vexpand(true);
        controls.set_valign(gtk4::Align::End);
        controls.update_property(&[gtk4::accessible::Property::Label("Zoom")]);
        let out = gtk4::Button::from_icon_name("list-remove-symbolic");
        let reset = gtk4::Button::new();
        let value = gtk4::Label::new(None);
        reset.set_child(Some(&value));
        reset.add_css_class("tm-zoom-percent");
        reset.set_hexpand(true);
        let in_ = gtk4::Button::from_icon_name("list-add-symbolic");

        for (button, label, tooltip) in [
            (&out, "Zoom out", "Zoom out (Ctrl + −)"),
            (
                &reset,
                "Reset zoom",
                "Reset zoom (Ctrl + 0)
Zoom with Ctrl + mouse wheel",
            ),
            (&in_, "Zoom in", "Zoom in (Ctrl + +)"),
        ] {
            button.set_tooltip_text(Some(tooltip));
            button.update_property(&[gtk4::accessible::Property::Label(label)]);
            controls.append(button);
        }
        rail.append(&controls);

        let zoom = Rc::new(Self {
            percent: Cell::new(DEFAULT),
            window: window.downgrade(),
            out,
            reset,
            value,
            in_,
        });
        window.add_css_class(&format!("tm-zoom-{DEFAULT}"));
        zoom.update_controls();
        for (button, action) in [
            (&zoom.out, Action::Out),
            (&zoom.reset, Action::Reset),
            (&zoom.in_, Action::In),
        ] {
            let zoom = Rc::downgrade(&zoom);
            button.connect_clicked(move |_| {
                if let Some(zoom) = zoom.upgrade() {
                    zoom.apply(action);
                }
            });
        }

        let keys = gtk4::EventControllerKey::new();
        keys.set_propagation_phase(gtk4::PropagationPhase::Capture);
        let key_zoom = Rc::clone(&zoom);
        keys.connect_key_pressed(move |controller, key, keycode, modifiers| {
            if let Some(action) = key_action(key, modifiers, |symbol| {
                matches_layout_key(controller, keycode, symbol)
            }) {
                key_zoom.apply(action);
                glib::Propagation::Stop
            } else {
                glib::Propagation::Proceed
            }
        });
        window.add_controller(keys);

        let scroll = gtk4::EventControllerScroll::new(gtk4::EventControllerScrollFlags::VERTICAL);
        scroll.set_propagation_phase(gtk4::PropagationPhase::Capture);
        let pending = Rc::new(Cell::new(0.0));
        let scroll_zoom = Rc::clone(&zoom);
        scroll.connect_scroll_end({
            let pending = Rc::clone(&pending);
            move |_| pending.set(0.0)
        });
        scroll.connect_scroll(move |controller, _, dy| {
            if !is_control_shortcut(controller.current_event_state()) {
                pending.set(0.0);
                return glib::Propagation::Proceed;
            }
            let delta = match controller.unit() {
                ScrollUnit::Wheel => dy,
                _ => dy / 40.0,
            };
            let total = pending.get() + delta;
            let steps = total.trunc() as i32;
            pending.set(total.fract());
            let delta = steps.saturating_mul(STEP);
            scroll_zoom.set_percent(scroll_zoom.percent.get().saturating_sub(delta));
            glib::Propagation::Stop
        });
        window.add_controller(scroll);
        zoom
    }

    fn apply(&self, action: Action) {
        self.set_percent(action.percent(self.percent.get()));
    }

    fn set_percent(&self, next: i32) {
        let previous = self.percent.get();
        let next = next.clamp(MIN, MAX);
        if next != previous
            && let Some(window) = self.window.upgrade()
        {
            self.percent.set(next);
            window.remove_css_class(&format!("tm-zoom-{previous}"));
            window.add_css_class(&format!("tm-zoom-{next}"));
            self.update_controls();
        }
    }

    fn update_controls(&self) {
        let percent = self.percent.get();
        self.out.set_sensitive(percent > MIN);
        self.in_.set_sensitive(percent < MAX);
        self.value.set_label(&format!("{percent}%"));
        self.reset
            .update_property(&[gtk4::accessible::Property::Label(&format!(
                "Zoom {percent}%, reset to {DEFAULT}%"
            ))]);
    }

    pub(super) fn scale_chart(&self, cr: &cairo::Context, width: i32, height: i32) -> (f64, f64) {
        let scale = f64::from(self.percent.get()) / 100.0;
        cr.scale(scale, scale);
        (f64::from(width) / scale, f64::from(height) / scale)
    }
}

fn is_control_shortcut(modifiers: ModifierType) -> bool {
    modifiers.contains(ModifierType::CONTROL_MASK)
        && !modifiers.intersects(
            ModifierType::ALT_MASK
                | ModifierType::SUPER_MASK
                | ModifierType::META_MASK
                | ModifierType::HYPER_MASK,
        )
}

fn key_action(
    key: Key,
    modifiers: ModifierType,
    matches_layout_key: impl Fn(Key) -> bool,
) -> Option<Action> {
    if !is_control_shortcut(modifiers) {
        return None;
    }
    Some(match key {
        Key::plus | Key::KP_Add => Action::In,
        Key::minus | Key::KP_Subtract => Action::Out,
        Key::_0 | Key::KP_0 => Action::Reset,
        _ if matches_layout_key(Key::plus) => Action::In,
        _ if matches_layout_key(Key::minus) => Action::Out,
        _ if matches_layout_key(Key::_0) => Action::Reset,
        _ => return None,
    })
}

fn matches_layout_key(controller: &gtk4::EventControllerKey, keycode: u32, symbol: Key) -> bool {
    let Some(event) = controller
        .current_event()
        .and_then(|event| event.downcast::<gdk4::KeyEvent>().ok())
    else {
        return false;
    };
    let Some(keys) = event
        .display()
        .and_then(|display| display.map_keyval(symbol))
    else {
        return false;
    };
    // Use the least-modified way to type the symbol in this layout, even
    // when Ctrl alone on that physical key produces another character.
    let group = event.layout() as i32;
    let level = keys
        .iter()
        .filter(|key| key.group() == group)
        .map(|key| key.level())
        .min();
    keys.iter()
        .any(|key| key.group() == group && key.keycode() == keycode && Some(key.level()) == level)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn zoom_uses_the_layout_key_without_shift_or_altgr() {
        let ctrl = ModifierType::CONTROL_MASK;
        assert_eq!(
            key_action(Key::equal, ctrl, |key| key == Key::plus),
            Some(Action::In)
        );
        assert_eq!(
            key_action(Key::parenright, ctrl, |key| key == Key::minus),
            Some(Action::Out)
        );
        assert_eq!(
            key_action(Key::agrave, ctrl, |key| key == Key::_0),
            Some(Action::Reset)
        );
        assert_eq!(key_action(Key::equal, ctrl, |_| false), None);
    }

    #[test]
    fn zoom_accepts_shifted_and_keypad_symbols_without_stealing_other_shortcuts() {
        let ctrl = ModifierType::CONTROL_MASK;
        assert_eq!(
            key_action(Key::plus, ctrl | ModifierType::SHIFT_MASK, |_| false),
            Some(Action::In)
        );
        assert_eq!(
            key_action(Key::KP_Subtract, ctrl, |_| false),
            Some(Action::Out)
        );
        assert_eq!(key_action(Key::KP_0, ctrl, |_| false), Some(Action::Reset));
        assert_eq!(
            key_action(Key::plus, ctrl | ModifierType::ALT_MASK, |_| false),
            None
        );
        assert_eq!(
            key_action(Key::plus, ModifierType::SHIFT_MASK, |_| false),
            None
        );
    }

    #[test]
    fn zoom_bounds_and_default_are_consistent() {
        assert_eq!(Action::In.percent(MAX), MAX);
        assert_eq!(Action::Out.percent(MIN), MIN);
        assert_eq!(Action::Out.percent(DEFAULT), DEFAULT - STEP);
        assert_eq!(Action::Reset.percent(MAX), DEFAULT);
    }
}
