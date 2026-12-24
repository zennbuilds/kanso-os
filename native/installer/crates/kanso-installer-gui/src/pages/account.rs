//! Page 2 — Create Your Account with progressive disclosure (auto-derived login
//! username & computer name behind a sleek Customize toggle) and calm validation.

use std::cell::Cell;
use std::rc::Rc;

use gtk4::prelude::*;
use gtk4::{
    Align, Box as GtkBox, Button, Entry, Label, Orientation, PasswordEntry, Revealer,
    RevealerTransitionType,
};

use kanso_installer_core::config::{
    suggest_hostname, suggest_username, validate_full_name, validate_hostname,
    validate_password_pair, validate_username,
};

use crate::widgets::strength_meter::StrengthMeter;

#[derive(Clone)]
pub struct AccountPage {
    pub root: GtkBox,
    full_name_entry: Entry,
    username_entry: Entry,
    hostname_entry: Entry,
    password_entry: PasswordEntry,
    confirm_entry: PasswordEntry,
    #[allow(dead_code)]
    is_laptop: Rc<Cell<bool>>,
}

#[derive(Debug, Clone)]
pub struct AccountValues {
    pub full_name: String,
    pub username: String,
    pub hostname: String,
    pub password: String,
    pub valid: bool,
}

impl AccountPage {
    pub fn new(on_validity: Rc<dyn Fn(AccountValues)>, on_submit: Rc<dyn Fn()>) -> Self {
        let root = GtkBox::new(Orientation::Vertical, 16);
        root.add_css_class("page-container");
        root.set_halign(Align::Center);
        root.set_valign(Align::Center);
        root.set_vexpand(true);

        let is_laptop = Rc::new(Cell::new(true));
        let user_touched = Rc::new(Cell::new(false));
        let host_touched = Rc::new(Cell::new(false));

        let header = GtkBox::new(Orientation::Vertical, 4);
        header.set_width_request(560);
        let title = Label::new(Some("Create Your Account"));
        title.add_css_class("page-title");
        title.set_halign(Align::Start);
        let subtitle = Label::new(Some(
            "Stored locally on this computer — no cloud sign-in.",
        ));
        subtitle.add_css_class("page-subtitle");
        subtitle.set_halign(Align::Start);
        header.append(&title);
        header.append(&subtitle);
        root.append(&header);

        let card = GtkBox::new(Orientation::Vertical, 16);
        card.add_css_class("card");
        card.set_width_request(560);

        // 1. Your Name
        let fn_box = GtkBox::new(Orientation::Vertical, 6);
        let fn_lbl = Label::new(Some("Your Name"));
        fn_lbl.add_css_class("field-label");
        fn_lbl.set_halign(Align::Start);
        let full_name_entry = Entry::new();
        full_name_entry.set_placeholder_text(Some("e.g. Alex Rivera"));
        full_name_entry.add_css_class("kanso-entry");
        let fn_hint = Label::new(None);
        fn_hint.add_css_class("field-err");
        fn_hint.set_halign(Align::Start);
        fn_hint.set_wrap(true);
        fn_hint.set_visible(false);

        // Quiet auto-summary row + Customize toggle
        let summary_row = GtkBox::new(Orientation::Horizontal, 8);
        summary_row.set_valign(Align::Center);
        summary_row.set_margin_top(2);
        let id_summary = Label::new(Some("Sign-in: —  ·  Device: —"));
        id_summary.add_css_class("field-hint");
        id_summary.set_halign(Align::Start);
        id_summary.set_hexpand(true);
        let customize_btn = Button::with_label("Customize");
        customize_btn.add_css_class("link-edit");
        customize_btn.set_valign(Align::Center);
        summary_row.append(&id_summary);
        summary_row.append(&customize_btn);

        fn_box.append(&fn_lbl);
        fn_box.append(&full_name_entry);
        fn_box.append(&fn_hint);
        fn_box.append(&summary_row);
        card.append(&fn_box);

        // Progressive disclosure: Login Username + Computer Name collapsed by default
        let ids_revealer = Revealer::new();
        ids_revealer.set_transition_type(RevealerTransitionType::SlideDown);
        ids_revealer.set_transition_duration(200);
        ids_revealer.set_reveal_child(false);

        let ids_row = GtkBox::new(Orientation::Horizontal, 14);
        ids_row.set_homogeneous(true);

        let u_box = GtkBox::new(Orientation::Vertical, 5);
        let u_lbl = Label::new(Some("Login Username"));
        u_lbl.add_css_class("field-label");
        u_lbl.set_halign(Align::Start);
        let username_entry = Entry::new();
        username_entry.set_placeholder_text(Some("alex"));
        username_entry.add_css_class("kanso-entry");
        let u_hint = Label::new(None);
        u_hint.add_css_class("field-err");
        u_hint.set_halign(Align::Start);
        u_hint.set_wrap(true);
        u_hint.set_visible(false);
        u_box.append(&u_lbl);
        u_box.append(&username_entry);
        u_box.append(&u_hint);

        let h_box = GtkBox::new(Orientation::Vertical, 5);
        let h_lbl = Label::new(Some("Computer Name"));
        h_lbl.add_css_class("field-label");
        h_lbl.set_halign(Align::Start);
        let hostname_entry = Entry::new();
        hostname_entry.set_placeholder_text(Some("kanso-laptop"));
        hostname_entry.add_css_class("kanso-entry");
        let h_hint = Label::new(None);
        h_hint.add_css_class("field-err");
        h_hint.set_halign(Align::Start);
        h_hint.set_wrap(true);
        h_hint.set_visible(false);
        h_box.append(&h_lbl);
        h_box.append(&hostname_entry);
        h_box.append(&h_hint);

        ids_row.append(&u_box);
        ids_row.append(&h_box);
        ids_revealer.set_child(Some(&ids_row));
        card.append(&ids_revealer);

        // Toggle Customize revealer
        {
            let rev = ids_revealer.clone();
            let btn = customize_btn.clone();
            customize_btn.connect_clicked(move |_| {
                let open = !rev.reveals_child();
                rev.set_reveal_child(open);
                btn.set_label(if open { "Done" } else { "Customize" });
            });
        }

        // 3. Password + Confirm Password side-by-side (quiet until error or matched)
        let pw_row = GtkBox::new(Orientation::Horizontal, 14);
        pw_row.set_homogeneous(true);

        let p1_box = GtkBox::new(Orientation::Vertical, 5);
        let p1_lbl = Label::new(Some("Password"));
        p1_lbl.add_css_class("field-label");
        p1_lbl.set_halign(Align::Start);
        let password_entry = PasswordEntry::new();
        password_entry.set_show_peek_icon(true);
        password_entry.set_placeholder_text(Some("At least 4 characters"));
        password_entry.add_css_class("kanso-entry");
        let p1_hint = Label::new(None);
        p1_hint.add_css_class("field-err");
        p1_hint.set_halign(Align::Start);
        p1_hint.set_visible(false);
        p1_box.append(&p1_lbl);
        p1_box.append(&password_entry);
        p1_box.append(&p1_hint);

        let p2_box = GtkBox::new(Orientation::Vertical, 5);
        let p2_lbl = Label::new(Some("Confirm Password"));
        p2_lbl.add_css_class("field-label");
        p2_lbl.set_halign(Align::Start);
        let confirm_entry = PasswordEntry::new();
        confirm_entry.set_show_peek_icon(true);
        confirm_entry.set_placeholder_text(Some("Re-type password"));
        confirm_entry.add_css_class("kanso-entry");
        let p2_hint = Label::new(None);
        p2_hint.add_css_class("field-hint");
        p2_hint.set_halign(Align::Start);
        p2_hint.set_visible(false);
        p2_box.append(&p2_lbl);
        p2_box.append(&confirm_entry);
        p2_box.append(&p2_hint);

        pw_row.append(&p1_box);
        pw_row.append(&p2_box);
        card.append(&pw_row);

        let meter = StrengthMeter::new(4);
        card.append(&meter.root);

        root.append(&card);

        let revalidate = {
            let fn_e = full_name_entry.clone();
            let u_e = username_entry.clone();
            let h_e = hostname_entry.clone();
            let p1_e = password_entry.clone();
            let p2_e = confirm_entry.clone();
            let fn_h = fn_hint.clone();
            let id_sum = id_summary.clone();
            let ids_rev = ids_revealer.clone();
            let cust_b = customize_btn.clone();
            let u_h = u_hint.clone();
            let h_h = h_hint.clone();
            let p1_h = p1_hint.clone();
            let p2_h = p2_hint.clone();
            let m = meter.clone();
            let cb = Rc::clone(&on_validity);
            Rc::new(move || {
                let full_name = fn_e.text().to_string();
                let fn_trimmed = full_name.trim();
                let username = u_e.text().trim().to_ascii_lowercase();
                let hostname = h_e.text().trim().to_ascii_lowercase();
                let pw = p1_e.text().to_string();
                let pw2 = p2_e.text().to_string();

                let u_disp = if username.is_empty() { "—" } else { &username };
                let h_disp = if hostname.is_empty() { "—" } else { &hostname };
                id_sum.set_text(&format!("Sign-in: {u_disp}  ·  Device: {h_disp}"));

                let fn_err = if fn_trimmed.is_empty() {
                    None
                } else {
                    validate_full_name(fn_trimmed)
                };
                set_entry_state(&fn_e, false, fn_err.is_some());
                if let Some(ref e) = fn_err {
                    fn_h.set_text(e);
                    fn_h.set_visible(true);
                } else {
                    fn_h.set_visible(false);
                }

                let u_err = if username.is_empty() {
                    Some("Enter a lowercase username.".to_string())
                } else {
                    validate_username(&username)
                };
                let u_bad = !username.is_empty() && u_err.is_some();
                set_entry_state(&u_e, false, u_bad);
                if u_bad
                    && let Some(ref e) = u_err
                {
                    u_h.set_text(e);
                    u_h.set_visible(true);
                } else {
                    u_h.set_visible(false);
                }

                let h_ok = validate_hostname(&hostname);
                let h_bad = !hostname.is_empty() && !h_ok;
                set_entry_state(&h_e, false, h_bad);
                if h_bad {
                    h_h.set_text("Use lowercase letters, digits, or hyphens.");
                    h_h.set_visible(true);
                } else {
                    h_h.set_visible(false);
                }

                // Auto-expand Customize if username or hostname validation fails
                if (u_bad || h_bad) && !ids_rev.reveals_child() {
                    ids_rev.set_reveal_child(true);
                    cust_b.set_label("Done");
                }

                m.update(&pw);
                let p1_len = pw.chars().count();
                let p1_bad = p1_len > 0 && p1_len < 4;
                set_entry_state(&p1_e, false, p1_bad);
                if p1_bad {
                    p1_h.set_text("Must be at least 4 characters.");
                    p1_h.set_visible(true);
                } else {
                    p1_h.set_visible(false);
                }

                let pw_errs = validate_password_pair(&pw, &pw2, 4, "Password");
                let match_ok = !pw.is_empty() && !pw2.is_empty() && pw == pw2;
                let match_bad = !pw2.is_empty() && pw != pw2;
                set_entry_state(&p2_e, false, match_bad);
                p2_h.remove_css_class("field-ok");
                p2_h.remove_css_class("field-err");
                if match_ok && pw_errs.is_empty() {
                    p2_h.set_text("Passwords match");
                    p2_h.add_css_class("field-ok");
                    p2_h.set_visible(true);
                } else if match_bad {
                    p2_h.set_text("Passwords don't match yet.");
                    p2_h.add_css_class("field-err");
                    p2_h.set_visible(true);
                } else {
                    p2_h.set_visible(false);
                }

                let valid = fn_err.is_none() && u_err.is_none() && h_ok && pw_errs.is_empty();
                cb(AccountValues {
                    full_name: fn_trimmed.to_string(),
                    username,
                    hostname,
                    password: pw,
                    valid,
                });
            })
        };

        {
            let u_e = username_entry.clone();
            let h_e = hostname_entry.clone();
            let ut = Rc::clone(&user_touched);
            let ht = Rc::clone(&host_touched);
            let lap = Rc::clone(&is_laptop);
            let rev = Rc::clone(&revalidate);
            full_name_entry.connect_changed(move |entry| {
                let text = entry.text();
                if !ut.get() && !text.trim().is_empty() {
                    let suggested = suggest_username(&text);
                    u_e.set_text(&suggested);
                    if !ht.get() {
                        h_e.set_text(&suggest_hostname(&suggested, lap.get()));
                    }
                }
                rev();
            });
        }
        {
            let ut = Rc::clone(&user_touched);
            let rev = Rc::clone(&revalidate);
            username_entry.connect_changed(move |entry| {
                if entry.has_focus() {
                    ut.set(true);
                }
                rev();
            });
        }
        {
            let ht = Rc::clone(&host_touched);
            let rev = Rc::clone(&revalidate);
            hostname_entry.connect_changed(move |entry| {
                if entry.has_focus() {
                    ht.set(true);
                }
                rev();
            });
        }
        {
            let rev = Rc::clone(&revalidate);
            password_entry.connect_changed(move |_| rev());
        }
        {
            let rev = Rc::clone(&revalidate);
            confirm_entry.connect_changed(move |_| rev());
        }

        let page = Self {
            root,
            full_name_entry,
            username_entry,
            hostname_entry,
            password_entry,
            confirm_entry,
            is_laptop,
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
        self.full_name_entry.grab_focus();
        self.full_name_entry.set_position(-1);
    }

    pub fn set_is_laptop(&self, laptop: bool) {
        self.is_laptop.set(laptop);
    }

    pub fn seed_demo(&self) {
        if self.full_name_entry.text().is_empty() {
            self.full_name_entry.set_text("Alex Rivera");
            self.username_entry.set_text("alex");
            self.hostname_entry.set_text("alex-kanso");
            self.password_entry.set_text("Kanso-OS-2026!");
            self.confirm_entry.set_text("Kanso-OS-2026!");
        }
    }

    pub fn values(&self) -> AccountValues {
        let full_name = self.full_name_entry.text().trim().to_string();
        let username = self.username_entry.text().trim().to_ascii_lowercase();
        let hostname = self.hostname_entry.text().trim().to_ascii_lowercase();
        let password = self.password_entry.text().to_string();
        let confirm = self.confirm_entry.text().to_string();
        let fn_ok = full_name.is_empty() || validate_full_name(&full_name).is_none();
        let valid = fn_ok
            && validate_username(&username).is_none()
            && validate_hostname(&hostname)
            && validate_password_pair(&password, &confirm, 4, "Password").is_empty();
        AccountValues {
            full_name,
            username,
            hostname,
            password,
            valid,
        }
    }
}

fn set_entry_state(widget: &impl IsA<gtk4::Widget>, valid: bool, invalid: bool) {
    widget.remove_css_class("valid");
    widget.remove_css_class("invalid");
    if invalid {
        widget.add_css_class("invalid");
    } else if valid {
        widget.add_css_class("valid");
    }
}
