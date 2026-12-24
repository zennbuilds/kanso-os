//! Compact inline 4-segment password strength meter (~184px wide, 5px tall)
//! positioned cleanly beside its coaching label.

use gtk4::prelude::*;
use gtk4::{Align, Box as GtkBox, Label, Orientation};

use kanso_installer_core::config::evaluate_password_strength;

#[derive(Clone)]
pub struct StrengthMeter {
    pub root: GtkBox,
    segs: [GtkBox; 4],
    label: Label,
    min_len: usize,
}

impl StrengthMeter {
    pub fn new(min_len: usize) -> Self {
        let root = GtkBox::new(Orientation::Horizontal, 12);
        root.set_margin_top(2);
        root.set_valign(Align::Center);

        let bar = GtkBox::new(Orientation::Horizontal, 4);
        bar.set_homogeneous(true);
        bar.set_width_request(184);
        bar.set_hexpand(false);
        bar.set_valign(Align::Center);

        let make_seg = || {
            let b = GtkBox::new(Orientation::Horizontal, 0);
            b.add_css_class("strength-seg");
            b.set_hexpand(true);
            b
        };
        let segs = [make_seg(), make_seg(), make_seg(), make_seg()];
        for seg in &segs {
            bar.append(seg);
        }

        let label = Label::new(Some("A short memorable phrase works best."));
        label.set_halign(Align::Start);
        label.set_valign(Align::Center);
        label.set_ellipsize(gtk4::pango::EllipsizeMode::End);
        label.add_css_class("field-hint");

        root.append(&bar);
        root.append(&label);
        Self {
            root,
            segs,
            label,
            min_len,
        }
    }

    pub fn update(&self, password: &str) {
        let strength = evaluate_password_strength(password, self.min_len);
        let cls = match strength.score {
            1 => "s1",
            2 => "s2",
            3 => "s3",
            4 => "s4",
            _ => "",
        };
        for (idx, seg) in self.segs.iter().enumerate() {
            for c in ["s1", "s2", "s3", "s4"] {
                seg.remove_css_class(c);
            }
            if !cls.is_empty() && idx < usize::from(strength.score) {
                seg.add_css_class(cls);
            }
        }
        if strength.score == 0 {
            self.label.set_text(strength.hint);
        } else {
            self.label
                .set_text(&format!("{} · {}", strength.label, strength.hint));
        }
    }
}
