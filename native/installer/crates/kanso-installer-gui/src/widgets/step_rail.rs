//! Interactive top step-rail breadcrumb pills with crisp Cairo vector checkmarks
//! on completed steps and a serene single completion pill when installation finishes.

use std::rc::Rc;

use gtk4::prelude::*;
use gtk4::{Align, Box as GtkBox, Button, DrawingArea, Label, Orientation};

use kanso_installer_core::theme::ThemePalette;

use crate::style::CraftPalette;

pub const STEPS: &[&str] = &[
    "Welcome",
    "Region",
    "Account",
    "Storage",
    "Security",
    "Review",
    "Install",
];

/// Crisp optical Cairo vector checkmark used by StepRail and Installing stages.
pub fn build_crisp_check(size_px: i32, stroke_w: f64, rgb: (f64, f64, f64)) -> DrawingArea {
    let area = DrawingArea::new();
    area.set_content_width(size_px);
    area.set_content_height(size_px);
    area.set_valign(Align::Center);
    area.set_halign(Align::Center);
    area.set_hexpand(false);
    area.set_vexpand(false);
    area.set_draw_func(move |_w, cr, w, h| {
        let wf = w as f64;
        let hf = h as f64;
        cr.set_source_rgb(rgb.0, rgb.1, rgb.2);
        cr.set_line_width(stroke_w);
        cr.set_line_cap(cairo::LineCap::Round);
        cr.set_line_join(cairo::LineJoin::Round);
        cr.move_to(wf * 0.18, hf * 0.54);
        cr.line_to(wf * 0.42, hf * 0.78);
        cr.line_to(wf * 0.84, hf * 0.24);
        let _ = cr.stroke();
    });
    area
}

#[derive(Clone)]
pub struct StepRail {
    pub root: GtkBox,
    pills_box: GtkBox,
    done_pill: GtkBox,
    buttons: Vec<(Button, DrawingArea)>,
}

impl StepRail {
    pub fn new(palette: &ThemePalette, on_jump: Rc<dyn Fn(u8)>) -> Self {
        let cp = CraftPalette::from_theme(palette);
        let root = GtkBox::new(Orientation::Horizontal, 0);
        root.set_halign(Align::Center);
        root.set_valign(Align::Center);

        let pills_box = GtkBox::new(Orientation::Horizontal, 2);
        pills_box.add_css_class("step-rail");
        pills_box.set_halign(Align::Center);
        pills_box.set_valign(Align::Center);

        let mut buttons = Vec::with_capacity(STEPS.len());
        for (idx, label) in STEPS.iter().enumerate() {
            let btn = Button::new();
            btn.add_css_class("step-pill");
            let inner = GtkBox::new(Orientation::Horizontal, 5);
            inner.set_valign(Align::Center);
            inner.set_halign(Align::Center);
            let check = build_crisp_check(11, 1.9, cp.sage_rgb());
            check.set_visible(false);
            let lbl = Label::new(Some(label));
            lbl.set_valign(Align::Center);
            inner.append(&check);
            inner.append(&lbl);
            btn.set_child(Some(&inner));

            let cb = Rc::clone(&on_jump);
            let step_num = idx as u8;
            btn.connect_clicked(move |_| cb(step_num));
            pills_box.append(&btn);
            buttons.push((btn, check));
        }

        let done_pill = GtkBox::new(Orientation::Horizontal, 7);
        done_pill.add_css_class("step-complete-pill");
        done_pill.set_halign(Align::Center);
        done_pill.set_valign(Align::Center);
        done_pill.append(&build_crisp_check(13, 2.1, cp.sage_rgb()));
        let done_lbl = Label::new(Some("Installation Complete"));
        done_lbl.set_valign(Align::Center);
        done_pill.append(&done_lbl);
        done_pill.set_visible(false);

        root.append(&pills_box);
        root.append(&done_pill);

        Self {
            root,
            pills_box,
            done_pill,
            buttons,
        }
    }

    pub fn set_active(&self, active_step: u8, locked: bool) {
        self.pills_box.set_visible(true);
        self.done_pill.set_visible(false);
        for (idx, (btn, check)) in self.buttons.iter().enumerate() {
            let s = idx as u8;
            btn.remove_css_class("active");
            btn.remove_css_class("done");
            if s == active_step {
                check.set_visible(false);
                btn.add_css_class("active");
                btn.set_sensitive(false);
            } else if s < active_step && !locked {
                check.set_visible(true);
                btn.add_css_class("done");
                btn.set_sensitive(true);
            } else if s < active_step {
                check.set_visible(true);
                btn.add_css_class("done");
                btn.set_sensitive(false);
            } else {
                check.set_visible(false);
                btn.set_sensitive(false);
            }
        }
    }

    pub fn set_all_done(&self) {
        self.pills_box.set_visible(false);
        self.done_pill.set_visible(true);
        for (btn, check) in &self.buttons {
            btn.remove_css_class("active");
            btn.add_css_class("done");
            check.set_visible(true);
            btn.set_sensitive(false);
        }
    }
}
