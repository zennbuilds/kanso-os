//! Page 1 — Keyboard Layout (live search + test box), Timezone (with warm live
//! local clock pill), and a decoupled full-width System Language card row beneath.
//! Clean rounded highlight pills with right-aligned checkmarks and crisp scrollbars.

use std::cell::RefCell;
use std::process::Command;
use std::rc::Rc;

use gtk4::prelude::*;
use gtk4::{
    Align, Box as GtkBox, DropDown, Entry, Image, Label, ListBox, ListBoxRow, Orientation,
    ScrolledWindow, SearchEntry, SelectionMode, StringList,
};

use kanso_installer_core::config::{
    SUPPORTED_LOCALES, discover_timezones, filter_keyboards, filter_timezones,
    format_timezone_display, keyboard_by_code, local_time_preview,
};

#[derive(Clone)]
pub struct LocalePage {
    pub root: GtkBox,
    kb_search: SearchEntry,
    selected_kb: Rc<RefCell<String>>,
    selected_tz: Rc<RefCell<String>>,
    selected_locale: Rc<RefCell<String>>,
    clock_label: Label,
}

impl LocalePage {
    pub fn new(
        initial_kb: String,
        initial_tz: String,
        initial_locale: String,
        dry_run: bool,
        on_change: Rc<dyn Fn(String, String, String)>,
    ) -> Self {
        let root = GtkBox::new(Orientation::Vertical, 14);
        root.add_css_class("page-container");

        let selected_kb = Rc::new(RefCell::new(initial_kb.clone()));
        let selected_tz = Rc::new(RefCell::new(initial_tz.clone()));
        let selected_locale = Rc::new(RefCell::new(initial_locale.clone()));

        let header = GtkBox::new(Orientation::Vertical, 4);
        let title = Label::new(Some("Region & Keyboard"));
        title.add_css_class("page-title");
        title.set_halign(Align::Start);
        header.append(&title);
        root.append(&header);

        let cols = GtkBox::new(Orientation::Horizontal, 18);
        cols.set_homogeneous(true);
        cols.set_vexpand(true);

        // --- Left Column: Keyboard Layout ---
        let kb_card = GtkBox::new(Orientation::Vertical, 10);
        kb_card.add_css_class("card");

        let kb_heading = Label::new(Some("KEYBOARD LAYOUT"));
        kb_heading.add_css_class("section-heading");
        kb_heading.set_halign(Align::Start);
        kb_card.append(&kb_heading);

        let kb_search = SearchEntry::new();
        kb_search.set_placeholder_text(Some("Search layouts (e.g. German, Colemak, fr)…"));
        kb_search.add_css_class("kanso-entry");
        kb_card.append(&kb_search);

        let kb_list = ListBox::new();
        kb_list.add_css_class("kanso-list-bare");
        kb_list.set_selection_mode(SelectionMode::Single);

        let kb_scroll = ScrolledWindow::new();
        kb_scroll.set_vexpand(true);
        kb_scroll.set_min_content_height(190);
        kb_scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        kb_scroll.set_child(Some(&kb_list));
        kb_card.append(&kb_scroll);

        let test_sep = GtkBox::new(Orientation::Horizontal, 0);
        test_sep.add_css_class("hairline-h");
        test_sep.set_margin_top(2);
        kb_card.append(&test_sep);

        let test_entry = Entry::new();
        test_entry.set_placeholder_text(Some("Test typing here (z/y, @, symbols, accents)…"));
        test_entry.add_css_class("kanso-entry");
        kb_card.append(&test_entry);

        cols.append(&kb_card);

        // --- Right Column: Timezone (warm live local clock pill in header) ---
        let tz_card = GtkBox::new(Orientation::Vertical, 10);
        tz_card.add_css_class("card");

        let tz_top = GtkBox::new(Orientation::Horizontal, 8);
        tz_top.set_valign(Align::Center);
        let tz_heading = Label::new(Some("TIMEZONE"));
        tz_heading.add_css_class("section-heading");
        tz_heading.set_halign(Align::Start);
        tz_heading.set_hexpand(true);
        let clock_pill = GtkBox::new(Orientation::Horizontal, 0);
        clock_pill.add_css_class("clock-pill");
        let clock_label = Label::new(Some(
            &local_time_preview(&initial_tz).unwrap_or_else(|| "UTC".to_string()),
        ));
        clock_pill.append(&clock_label);
        tz_top.append(&tz_heading);
        tz_top.append(&clock_pill);
        tz_card.append(&tz_top);

        let tz_search = SearchEntry::new();
        tz_search.set_placeholder_text(Some("Search city or region (e.g. Berlin, Tokyo)…"));
        tz_search.add_css_class("kanso-entry");
        tz_card.append(&tz_search);

        let tz_list = ListBox::new();
        tz_list.add_css_class("kanso-list-bare");
        tz_list.set_selection_mode(SelectionMode::Single);

        let tz_scroll = ScrolledWindow::new();
        tz_scroll.set_vexpand(true);
        tz_scroll.set_min_content_height(190);
        tz_scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        tz_scroll.set_child(Some(&tz_list));
        tz_card.append(&tz_scroll);

        cols.append(&tz_card);
        root.append(&cols);

        // --- Full-width decoupled System Language single-line bar ---
        let lang_card = GtkBox::new(Orientation::Horizontal, 14);
        lang_card.add_css_class("card-compact");
        lang_card.set_valign(Align::Center);

        let lang_medallion = Image::from_icon_name("preferences-desktop-locale-symbolic");
        lang_medallion.set_pixel_size(16);
        lang_medallion.add_css_class("icon-medallion");
        lang_medallion.set_size_request(34, 34);
        lang_medallion.set_hexpand(false);
        lang_medallion.set_vexpand(false);
        lang_medallion.set_halign(Align::Start);
        lang_medallion.set_valign(Align::Center);

        let lang_title = Label::new(Some("System Language"));
        lang_title.add_css_class("card-title");
        lang_title.set_halign(Align::Start);
        lang_title.set_hexpand(true);
        lang_title.set_valign(Align::Center);

        let locale_labels: Vec<String> = SUPPORTED_LOCALES
            .iter()
            .map(|l| l.label.to_string())
            .collect();
        let locale_refs: Vec<&str> = locale_labels.iter().map(String::as_str).collect();
        let locale_model = StringList::new(&locale_refs);
        let locale_dropdown = DropDown::new(Some(locale_model), gtk4::Expression::NONE);
        locale_dropdown.add_css_class("kanso-dropdown");
        locale_dropdown.set_width_request(280);
        locale_dropdown.set_valign(Align::Center);
        if let Some(pos) = SUPPORTED_LOCALES.iter().position(|l| l.code == initial_locale) {
            locale_dropdown.set_selected(pos as u32);
        }

        lang_card.append(&lang_medallion);
        lang_card.append(&lang_title);
        lang_card.append(&locale_dropdown);
        root.append(&lang_card);

        // Populate Keyboard List helper
        let populate_kb = {
            let list = kb_list.clone();
            let sel_kb = Rc::clone(&selected_kb);
            move |query: &str| {
                while let Some(row) = list.first_child() {
                    list.remove(&row);
                }
                let current = sel_kb.borrow().clone();
                let mut to_select: Option<ListBoxRow> = None;
                let mut first_row: Option<ListBoxRow> = None;
                for kb in filter_keyboards(query) {
                    let row = ListBoxRow::new();
                    row.set_widget_name(kb.code);
                    let h = GtkBox::new(Orientation::Horizontal, 8);
                    let name = Label::new(Some(kb.label));
                    name.set_halign(Align::Start);
                    name.set_hexpand(true);
                    let chk = Label::new(Some("✓"));
                    chk.add_css_class("row-check");
                    chk.set_width_chars(2);
                    chk.set_halign(Align::End);
                    h.append(&name);
                    if kb.group != "QWERTY" {
                        let group = Label::new(Some(kb.group));
                        group.add_css_class("kb-group-text");
                        h.append(&group);
                    }
                    h.append(&chk);
                    row.set_child(Some(&h));
                    if first_row.is_none() {
                        first_row = Some(row.clone());
                    }
                    if kb.code == current {
                        to_select = Some(row.clone());
                    }
                    list.append(&row);
                }
                if let Some(r) = to_select {
                    list.select_row(Some(&r));
                } else if !query.trim().is_empty()
                    && let Some(first) = first_row
                {
                    list.select_row(Some(&first));
                }
            }
        };
        populate_kb("");

        {
            let populate = populate_kb.clone();
            kb_search.connect_search_changed(move |entry| {
                populate(&entry.text());
            });
        }
        {
            let sel_kb = Rc::clone(&selected_kb);
            let sel_tz = Rc::clone(&selected_tz);
            let sel_loc = Rc::clone(&selected_locale);
            let cb = Rc::clone(&on_change);
            kb_list.connect_row_selected(move |_lb, row_opt| {
                let Some(row) = row_opt else {
                    return;
                };
                let code = row.widget_name().to_string();
                if code.is_empty() {
                    return;
                }
                *sel_kb.borrow_mut() = code.clone();
                let tz = sel_tz.borrow().clone();
                if !dry_run
                    && let Some(kb) = keyboard_by_code(&code)
                {
                    // Apply layout and variant atomically so switching away from
                    // Colemak/Dvorak/US-Intl always resets kb_variant cleanly.
                    let batch = format!(
                        "keyword input:kb_layout {} ; keyword input:kb_variant {}",
                        kb.xkb_layout, kb.xkb_variant
                    );
                    let _ = Command::new("hyprctl").args(["--batch", &batch]).spawn();
                }
                cb(code, tz, sel_loc.borrow().clone());
            });
        }

        // Populate Timezone List helper (keeps initial detected timezone pinned near top)
        let mut tz_seed = discover_timezones();
        if let Some(pos) = tz_seed.iter().position(|t| t == &initial_tz)
            && pos > 1
        {
            let detected = tz_seed.remove(pos);
            tz_seed.insert(1, detected);
        }
        let all_tzs = Rc::new(tz_seed);
        let populate_tz = {
            let list = tz_list.clone();
            let all = Rc::clone(&all_tzs);
            let sel_tz = Rc::clone(&selected_tz);
            move |query: &str| {
                while let Some(row) = list.first_child() {
                    list.remove(&row);
                }
                let current = sel_tz.borrow().clone();
                let mut to_select: Option<ListBoxRow> = None;
                let mut first_row: Option<ListBoxRow> = None;
                for tz in filter_timezones(&all, query).into_iter().take(120) {
                    let row = ListBoxRow::new();
                    row.set_widget_name(tz);
                    let h = GtkBox::new(Orientation::Horizontal, 8);
                    let lbl = Label::new(Some(&format_timezone_display(tz)));
                    lbl.set_halign(Align::Start);
                    lbl.set_hexpand(true);
                    let chk = Label::new(Some("✓"));
                    chk.add_css_class("row-check");
                    chk.set_width_chars(2);
                    chk.set_halign(Align::End);
                    h.append(&lbl);
                    h.append(&chk);
                    row.set_child(Some(&h));
                    if first_row.is_none() {
                        first_row = Some(row.clone());
                    }
                    if tz == current {
                        to_select = Some(row.clone());
                    }
                    list.append(&row);
                }
                if let Some(r) = to_select {
                    list.select_row(Some(&r));
                } else if !query.trim().is_empty()
                    && let Some(first) = first_row
                {
                    list.select_row(Some(&first));
                }
            }
        };
        populate_tz("");

        {
            let populate = populate_tz.clone();
            tz_search.connect_search_changed(move |entry| {
                populate(&entry.text());
            });
        }
        {
            let sel_kb = Rc::clone(&selected_kb);
            let sel_tz = Rc::clone(&selected_tz);
            let sel_loc = Rc::clone(&selected_locale);
            let clk = clock_label.clone();
            let cb = Rc::clone(&on_change);
            tz_list.connect_row_selected(move |_lb, row_opt| {
                let Some(row) = row_opt else {
                    return;
                };
                let tz = row.widget_name().to_string();
                if tz.is_empty() {
                    return;
                }
                *sel_tz.borrow_mut() = tz.clone();
                if let Some(preview) = local_time_preview(&tz) {
                    clk.set_text(&preview);
                }
                cb(sel_kb.borrow().clone(), tz, sel_loc.borrow().clone());
            });
        }

        // Locale dropdown
        {
            let sel_kb = Rc::clone(&selected_kb);
            let sel_tz = Rc::clone(&selected_tz);
            let sel_loc = Rc::clone(&selected_locale);
            let cb = Rc::clone(&on_change);
            locale_dropdown.connect_selected_notify(move |dd| {
                let idx = dd.selected() as usize;
                if let Some(loc) = SUPPORTED_LOCALES.get(idx) {
                    *sel_loc.borrow_mut() = loc.code.to_string();
                    cb(
                        sel_kb.borrow().clone(),
                        sel_tz.borrow().clone(),
                        loc.code.to_string(),
                    );
                }
            });
        }

        // Keep live local clock fresh every 30 seconds
        {
            let clk_weak = clock_label.downgrade();
            let sel_tz = Rc::clone(&selected_tz);
            glib::timeout_add_seconds_local(30, move || {
                let Some(lbl) = clk_weak.upgrade() else {
                    return glib::ControlFlow::Break;
                };
                if let Some(preview) = local_time_preview(&sel_tz.borrow()) {
                    lbl.set_text(&preview);
                }
                glib::ControlFlow::Continue
            });
        }

        Self {
            root,
            kb_search,
            selected_kb,
            selected_tz,
            selected_locale,
            clock_label,
        }
    }

    pub fn focus_primary(&self) {
        self.kb_search.grab_focus();
    }

    #[allow(dead_code)]
    pub fn refresh_clock(&self) {
        if let Some(preview) = local_time_preview(&self.selected_tz.borrow()) {
            self.clock_label.set_text(&preview);
        }
    }

    pub fn values(&self) -> (String, String, String) {
        (
            self.selected_kb.borrow().clone(),
            self.selected_tz.borrow().clone(),
            self.selected_locale.borrow().clone(),
        )
    }
}
