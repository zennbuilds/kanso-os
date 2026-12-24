//! Page 0 — Welcome & Live Hardware Readiness.
//! Features a bespoke Cairo Kanso OS desktop vignette floating above warm editorial
//! typography, human-friendly hardware readiness strip, and sleek poised CTAs.

use std::rc::Rc;

use gtk4::prelude::*;
use gtk4::{Align, Box as GtkBox, Button, Image, Label, Orientation};

use kanso_installer_core::hardware::{PowerStatus, PreflightSummary};
use kanso_installer_core::theme::ThemePalette;

use crate::widgets::artwork::build_desktop_vignette;

#[derive(Clone)]
pub struct WelcomePage {
    pub root: GtkBox,
    dry_run: bool,
    spec_row: GtkBox,
    warning_box: GtkBox,
    warning_label: Label,
    #[allow(dead_code)]
    pub start_btn: Button,
}

impl WelcomePage {
    pub fn new(
        palette: &ThemePalette,
        dry_run: bool,
        on_start: Rc<dyn Fn()>,
        on_close_live: Rc<dyn Fn()>,
    ) -> Self {
        let root = GtkBox::new(Orientation::Vertical, 0);
        root.add_css_class("page-container");
        root.set_valign(Align::Center);
        root.set_halign(Align::Center);
        root.set_vexpand(true);

        let hero = GtkBox::new(Orientation::Vertical, 16);
        hero.set_halign(Align::Center);
        hero.set_width_request(660);

        let vignette = build_desktop_vignette(palette, 344, 196);
        hero.append(&vignette);

        let titles = GtkBox::new(Orientation::Vertical, 9);
        titles.set_halign(Align::Center);
        let title = Label::new(Some("Welcome to Kanso OS"));
        title.add_css_class("hero-title");
        title.set_halign(Align::Center);
        let subtitle = Label::new(Some(
            "A fast, calm Linux desktop — private, offline, ready in minutes.",
        ));
        subtitle.add_css_class("hero-subtitle");
        subtitle.set_justify(gtk4::Justification::Center);
        subtitle.set_wrap(true);
        subtitle.set_max_width_chars(56);
        titles.append(&title);
        titles.append(&subtitle);
        hero.append(&titles);

        let spec_row = GtkBox::new(Orientation::Horizontal, 8);
        spec_row.add_css_class("ready-strip");
        spec_row.set_halign(Align::Center);
        spec_row.set_margin_top(2);
        hero.append(&spec_row);

        let warning_box = GtkBox::new(Orientation::Horizontal, 10);
        warning_box.add_css_class("strip-warn");
        warning_box.set_halign(Align::Center);
        warning_box.set_visible(false);
        let warn_icon = Image::from_icon_name("dialog-warning-symbolic");
        warn_icon.set_valign(Align::Center);
        let warning_label = Label::new(None);
        warning_label.set_wrap(true);
        warning_label.set_max_width_chars(54);
        warning_label.set_halign(Align::Start);
        warning_box.append(&warn_icon);
        warning_box.append(&warning_label);
        hero.append(&warning_box);

        let actions = GtkBox::new(Orientation::Horizontal, 12);
        actions.set_halign(Align::Center);
        actions.set_margin_top(10);

        let live_btn = Button::with_label("Keep Exploring Live");
        live_btn.add_css_class("btn-ghost-nav");
        live_btn.add_css_class("btn-hero-secondary");
        let live_cb = Rc::clone(&on_close_live);
        live_btn.connect_clicked(move |_| live_cb());

        let start_btn = Button::with_label("Begin Installation  →");
        start_btn.add_css_class("cta-primary");
        start_btn.add_css_class("cta-hero");
        let start_cb = Rc::clone(&on_start);
        start_btn.connect_clicked(move |_| start_cb());

        actions.append(&live_btn);
        actions.append(&start_btn);
        hero.append(&actions);

        root.append(&hero);

        Self {
            root,
            dry_run,
            spec_row,
            warning_box,
            warning_label,
            start_btn,
        }
    }

    pub fn update_preflight(&self, pf: &PreflightSummary) {
        while let Some(child) = self.spec_row.first_child() {
            self.spec_row.remove(&child);
        }

        let mut hw_parts = vec![
            pf.firmware.display_label().to_string(),
            format!("{:.0} GB RAM", pf.ram_gib()),
        ];
        match pf.power {
            PowerStatus::OnAc => hw_parts.push("AC Power".to_string()),
            PowerStatus::OnBattery { percent } => hw_parts.push(format!("Battery {percent}%")),
            PowerStatus::Unknown => {}
        }
        if !pf.gpu_summary.trim().is_empty() {
            hw_parts.push(pf.gpu_summary.replace(" Graphics", ""));
        }
        hw_parts.push(if pf.offline_media_ready {
            "Offline Ready".to_string()
        } else {
            "Media Missing".to_string()
        });
        self.spec_row.set_tooltip_text(Some(&hw_parts.join(" · ")));

        let (dot_cls, pill_text) = if !pf.offline_media_ready {
            ("dot-amber", "Installation media missing".to_string())
        } else if !pf.ram_ok {
            ("dot-amber", format!("Low memory ({:.0} GB)", pf.ram_gib()))
        } else if let PowerStatus::OnBattery { percent } = pf.power
            && percent < 30
        {
            ("dot-amber", format!("Low battery ({percent}%)"))
        } else {
            ("dot-ok", "Ready to install offline".to_string())
        };

        let dot = GtkBox::new(Orientation::Horizontal, 0);
        dot.add_css_class(dot_cls);
        dot.set_valign(Align::Center);
        let lbl = Label::new(Some(&pill_text));
        lbl.add_css_class("spec-strip");
        self.spec_row.append(&dot);
        self.spec_row.append(&lbl);

        let blocked = !self.dry_run && !pf.offline_media_ready;
        self.start_btn.set_sensitive(!blocked);
        if blocked {
            self.start_btn.set_tooltip_text(Some(
                "Offline installation image is missing. Boot from the Kanso OS USB image to install.",
            ));
        } else {
            self.start_btn.set_tooltip_text(None);
        }

        let mut messages = pf.warnings.clone();
        if blocked
            && !messages.iter().any(|w| {
                let l = w.to_ascii_lowercase();
                l.contains("offline") || l.contains("media")
            })
        {
            messages.push(
                "Installation media is missing. Please boot from the official Kanso OS live USB to install."
                    .to_string(),
            );
        }

        if messages.is_empty() {
            self.warning_box.set_visible(false);
        } else {
            self.warning_label.set_text(&messages.join("\n"));
            self.warning_box.set_visible(true);
        }
    }
}
