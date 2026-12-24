//! Page 4 — Optional LUKS2 Full-Disk Encryption.
//! Clean icon-led choice cards with top-right check circles (zero double markers),
//! warm human copy, tinted amber Bluetooth warning, and compact inline strength meter.

use std::cell::{Cell, RefCell};
use std::rc::Rc;

use gtk4::prelude::*;
use gtk4::{
    Align, Box as GtkBox, Button, Image, Label, Orientation, PasswordEntry, Revealer,
    RevealerTransitionType, Switch,
};

use kanso_installer_core::config::validate_password_pair;

use crate::widgets::strength_meter::StrengthMeter;

#[derive(Debug, Clone)]
pub struct SecurityValues {
    pub luks_enabled: bool,
    pub passphrase: String,
    pub valid: bool,
}

#[derive(Clone)]
pub struct SecurityPage {
    pub root: GtkBox,
    luks_enabled: Rc<Cell<bool>>,
    reuse_login_pw: Rc<Cell<bool>>,
    login_pw: Rc<RefCell<String>>,
    standard_btn: Button,
    encrypt_btn: Button,
    revealer: Revealer,
    fields_row: GtkBox,
    pass_entry: PasswordEntry,
    confirm_entry: PasswordEntry,
    reuse_switch: Switch,
    reuse_sub: Label,
    emit: Rc<dyn Fn()>,
}

impl SecurityPage {
    pub fn new(on_change: Rc<dyn Fn(SecurityValues)>, on_submit: Rc<dyn Fn()>) -> Self {
        let root = GtkBox::new(Orientation::Vertical, 16);
        root.add_css_class("page-container");
        root.set_halign(Align::Center);
        root.set_valign(Align::Center);
        root.set_vexpand(true);

        let luks_enabled = Rc::new(Cell::new(false));
        let reuse_login_pw = Rc::new(Cell::new(false));
        let login_pw = Rc::new(RefCell::new(String::new()));

        let header = GtkBox::new(Orientation::Vertical, 4);
        header.set_width_request(700);
        let title = Label::new(Some("Security & Encryption"));
        title.add_css_class("page-title");
        title.set_halign(Align::Start);
        header.append(&title);
        root.append(&header);

        let cards_row = GtkBox::new(Orientation::Horizontal, 16);
        cards_row.set_homogeneous(true);
        cards_row.set_width_request(700);

        let standard_btn = build_option_card(
            "changes-allow-symbolic",
            "neutral",
            "No Encryption",
            None,
            "Boots straight to sign-in. Best for desktops and VMs.",
        );
        standard_btn.add_css_class("selected");

        let encrypt_btn = build_option_card(
            "security-high-symbolic",
            "sage",
            "Encrypt Drive",
            None,
            "Protects your files with a passphrase at startup.",
        );

        cards_row.append(&standard_btn);
        cards_row.append(&encrypt_btn);
        root.append(&cards_row);

        // Smoothly revealed LUKS2 configuration card
        let revealer = Revealer::new();
        revealer.set_transition_type(RevealerTransitionType::SlideDown);
        revealer.set_transition_duration(220);
        revealer.set_reveal_child(false);

        let luks_card = GtkBox::new(Orientation::Vertical, 14);
        luks_card.add_css_class("card");
        luks_card.set_width_request(700);

        let warn_box = GtkBox::new(Orientation::Horizontal, 10);
        warn_box.add_css_class("strip-warn");
        let warn_icon = Image::from_icon_name("dialog-warning-symbolic");
        warn_icon.set_pixel_size(15);
        warn_icon.set_valign(Align::Center);
        let warn_lbl = Label::new(Some(
            "Needs a built-in, wired, or USB-dongle keyboard at startup (no Bluetooth).",
        ));
        warn_lbl.set_wrap(true);
        warn_lbl.set_halign(Align::Start);
        warn_box.append(&warn_icon);
        warn_box.append(&warn_lbl);
        luks_card.append(&warn_box);

        let reuse_row = GtkBox::new(Orientation::Horizontal, 12);
        let reuse_text = GtkBox::new(Orientation::Vertical, 2);
        reuse_text.set_hexpand(true);
        let reuse_title = Label::new(Some("Use the same password as my account"));
        reuse_title.add_css_class("field-label");
        reuse_title.set_halign(Align::Start);
        let reuse_sub = Label::new(Some("Requires your sign-in password to be at least 8 characters."));
        reuse_sub.add_css_class("field-hint");
        reuse_sub.set_halign(Align::Start);
        reuse_sub.set_visible(false);
        reuse_text.append(&reuse_title);
        reuse_text.append(&reuse_sub);
        let reuse_switch = Switch::new();
        reuse_switch.set_valign(Align::Center);
        reuse_row.append(&reuse_text);
        reuse_row.append(&reuse_switch);
        luks_card.append(&reuse_row);

        let fields_row = GtkBox::new(Orientation::Horizontal, 14);
        fields_row.set_homogeneous(true);

        let p1_box = GtkBox::new(Orientation::Vertical, 5);
        let p1_lbl = Label::new(Some("Encryption Passphrase"));
        p1_lbl.add_css_class("field-label");
        p1_lbl.set_halign(Align::Start);
        let pass_entry = PasswordEntry::new();
        pass_entry.set_show_peek_icon(true);
        pass_entry.set_placeholder_text(Some("Minimum 8 characters"));
        pass_entry.add_css_class("kanso-entry");
        p1_box.append(&p1_lbl);
        p1_box.append(&pass_entry);

        let p2_box = GtkBox::new(Orientation::Vertical, 5);
        let p2_lbl = Label::new(Some("Confirm Passphrase"));
        p2_lbl.add_css_class("field-label");
        p2_lbl.set_halign(Align::Start);
        let confirm_entry = PasswordEntry::new();
        confirm_entry.set_show_peek_icon(true);
        confirm_entry.set_placeholder_text(Some("Re-type passphrase"));
        confirm_entry.add_css_class("kanso-entry");
        p2_box.append(&p2_lbl);
        p2_box.append(&confirm_entry);

        fields_row.append(&p1_box);
        fields_row.append(&p2_box);
        luks_card.append(&fields_row);

        let meter = StrengthMeter::new(8);
        luks_card.append(&meter.root);

        let err_lbl = Label::new(None);
        err_lbl.add_css_class("field-err");
        err_lbl.set_halign(Align::Start);
        err_lbl.set_visible(false);
        luks_card.append(&err_lbl);

        revealer.set_child(Some(&luks_card));
        root.append(&revealer);

        let emit: Rc<dyn Fn()> = {
            let le = Rc::clone(&luks_enabled);
            let rl = Rc::clone(&reuse_login_pw);
            let lp = Rc::clone(&login_pw);
            let p1 = pass_entry.clone();
            let p2 = confirm_entry.clone();
            let m = meter.clone();
            let err = err_lbl.clone();
            let cb = Rc::clone(&on_change);
            Rc::new(move || {
                let enabled = le.get();
                if !enabled {
                    err.set_visible(false);
                    cb(SecurityValues {
                        luks_enabled: false,
                        passphrase: String::new(),
                        valid: true,
                    });
                    return;
                }
                let (pass, conf) = if rl.get() {
                    let s = lp.borrow().clone();
                    (s.clone(), s)
                } else {
                    (p1.text().to_string(), p2.text().to_string())
                };
                m.update(&pass);
                let errs = validate_password_pair(&pass, &conf, 8, "Encryption passphrase");
                if let Some(first) = errs.first() {
                    if !pass.is_empty() || !conf.is_empty() || rl.get() {
                        err.set_text(first);
                        err.set_visible(true);
                    } else {
                        err.set_visible(false);
                    }
                    cb(SecurityValues {
                        luks_enabled: true,
                        passphrase: pass,
                        valid: false,
                    });
                } else {
                    err.set_visible(false);
                    cb(SecurityValues {
                        luks_enabled: true,
                        passphrase: pass,
                        valid: true,
                    });
                }
            })
        };

        {
            let le = Rc::clone(&luks_enabled);
            let sb = standard_btn.clone();
            let eb = encrypt_btn.clone();
            let rev = revealer.clone();
            let em = Rc::clone(&emit);
            standard_btn.connect_clicked(move |_| {
                le.set(false);
                sb.add_css_class("selected");
                eb.remove_css_class("selected");
                rev.set_reveal_child(false);
                em();
            });
        }
        {
            let le = Rc::clone(&luks_enabled);
            let sb = standard_btn.clone();
            let eb = encrypt_btn.clone();
            let rev = revealer.clone();
            let em = Rc::clone(&emit);
            encrypt_btn.connect_clicked(move |_| {
                le.set(true);
                eb.add_css_class("selected");
                sb.remove_css_class("selected");
                rev.set_reveal_child(true);
                em();
            });
        }
        {
            let rl = Rc::clone(&reuse_login_pw);
            let fr = fields_row.clone();
            let em = Rc::clone(&emit);
            reuse_switch.connect_state_set(move |_sw, state| {
                rl.set(state);
                fr.set_sensitive(!state);
                em();
                glib::Propagation::Proceed
            });
        }
        {
            let em = Rc::clone(&emit);
            pass_entry.connect_changed(move |_| em());
        }
        {
            let em = Rc::clone(&emit);
            confirm_entry.connect_changed(move |_| em());
        }

        let page = Self {
            root,
            luks_enabled,
            reuse_login_pw,
            login_pw,
            standard_btn,
            encrypt_btn,
            revealer,
            fields_row,
            pass_entry,
            confirm_entry,
            reuse_switch,
            reuse_sub,
            emit,
        };

        {
            let p = page.clone();
            let submit = Rc::clone(&on_submit);
            page.confirm_entry.connect_activate(move |_| {
                if p.values().valid {
                    submit();
                }
            });
        }

        page
    }

    pub fn focus_primary(&self) {
        if self.luks_enabled.get() && !self.reuse_login_pw.get() {
            self.pass_entry.grab_focus();
            self.pass_entry.set_position(-1);
        } else if self.luks_enabled.get() {
            self.encrypt_btn.grab_focus();
        } else {
            self.standard_btn.grab_focus();
        }
    }

    pub fn set_login_password(&self, pw: String) {
        let can_reuse = pw.chars().count() >= 8;
        *self.login_pw.borrow_mut() = pw;
        self.reuse_switch.set_sensitive(can_reuse);
        self.reuse_sub.set_visible(!can_reuse);
        if !can_reuse && (self.reuse_switch.is_active() || self.reuse_login_pw.get()) {
            self.reuse_login_pw.set(false);
            self.reuse_switch.set_active(false);
            self.fields_row.set_sensitive(true);
        }
        (self.emit)();
    }

    pub fn select_luks_demo(&self) {
        self.luks_enabled.set(true);
        self.encrypt_btn.add_css_class("selected");
        self.standard_btn.remove_css_class("selected");
        self.revealer.set_reveal_child(true);
        self.pass_entry.set_text("Correct-Horse-Battery-99");
        self.confirm_entry.set_text("Correct-Horse-Battery-99");
    }

    pub fn values(&self) -> SecurityValues {
        if !self.luks_enabled.get() {
            return SecurityValues {
                luks_enabled: false,
                passphrase: String::new(),
                valid: true,
            };
        }
        let (p1, p2) = if self.reuse_login_pw.get() {
            let s = self.login_pw.borrow().clone();
            (s.clone(), s)
        } else {
            (
                self.pass_entry.text().to_string(),
                self.confirm_entry.text().to_string(),
            )
        };
        let valid = validate_password_pair(&p1, &p2, 8, "Encryption passphrase").is_empty();
        SecurityValues {
            luks_enabled: true,
            passphrase: p1,
            valid,
        }
    }
}

fn build_option_card(
    icon_name: &str,
    tone: &str,
    title: &str,
    badge: Option<&str>,
    desc: &str,
) -> Button {
    let btn = Button::new();
    btn.add_css_class("choice-card");
    btn.set_hexpand(true);
    btn.set_halign(Align::Fill);

    let outer = GtkBox::new(Orientation::Horizontal, 13);
    outer.set_hexpand(true);
    outer.set_halign(Align::Fill);

    let medallion = Image::from_icon_name(icon_name);
    medallion.set_pixel_size(17);
    medallion.add_css_class("icon-medallion-lg");
    medallion.add_css_class(tone);
    medallion.set_size_request(36, 36);
    medallion.set_hexpand(false);
    medallion.set_vexpand(false);
    medallion.set_halign(Align::Start);
    medallion.set_valign(Align::Start);
    medallion.set_margin_top(2);

    let v = GtkBox::new(Orientation::Vertical, 4);
    v.set_halign(Align::Fill);
    v.set_hexpand(true);

    let top = GtkBox::new(Orientation::Horizontal, 8);
    top.set_hexpand(true);
    top.set_valign(Align::Center);
    let t = Label::new(Some(title));
    t.add_css_class("card-title");
    t.set_halign(Align::Start);
    t.set_hexpand(true);
    top.append(&t);
    if let Some(b) = badge {
        let bl = Label::new(Some(b));
        bl.add_css_class("tag-ok");
        top.append(&bl);
    }
    let chk = Label::new(Some("✓"));
    chk.add_css_class("choice-check");
    chk.set_halign(Align::Center);
    chk.set_valign(Align::Center);
    top.append(&chk);

    let d = Label::new(Some(desc));
    d.add_css_class("card-detail");
    d.set_wrap(true);
    d.set_halign(Align::Start);
    d.set_xalign(0.0);
    d.set_margin_top(2);

    v.append(&top);
    v.append(&d);

    outer.append(&medallion);
    outer.append(&v);
    btn.set_child(Some(&outer));
    btn
}
