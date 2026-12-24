//! Page 5 — Unified Architectural Summary Sheet & Explicit Confirmation Strip.
//! Features soft-tinted icon medallions per quadrant, crisp Edit mini-pills,
//! dedicated hardware summary strip, friendly mode naming, and clear confirmation contrast.

use std::cell::Cell;
use std::rc::Rc;

use gtk4::prelude::*;
use gtk4::{Align, Box as GtkBox, Button, CheckButton, Image, Label, Orientation};

use kanso_installer_core::config::{
    DiskMode, InstallConfig, SUPPORTED_LOCALES, format_timezone_display, keyboard_by_code,
};
use kanso_installer_core::disks::PartitionPlan;
use kanso_installer_core::hardware::{PowerStatus, PreflightSummary};
use kanso_installer_core::theme::ThemePalette;

use crate::style::format_size_human;
use crate::widgets::disk_bar::DiskBarView;

#[derive(Clone)]
pub struct ReviewPage {
    pub root: GtkBox,
    region_primary: Label,
    region_secondary: Label,
    account_primary: Label,
    account_secondary: Label,
    storage_primary: Label,
    storage_secondary: Label,
    security_primary: Label,
    security_secondary: Label,
    luks_enabled: Rc<Cell<bool>>,
    disk_bar: DiskBarView,
    battery_box: GtkBox,
    battery_label: Label,
    confirm_box: GtkBox,
    confirm_check: CheckButton,
}

impl ReviewPage {
    pub fn new(
        palette: &ThemePalette,
        on_edit_step: Rc<dyn Fn(u8)>,
        on_confirmed: Rc<dyn Fn(bool)>,
    ) -> Self {
        let root = GtkBox::new(Orientation::Vertical, 14);
        root.add_css_class("page-container");
        root.set_margin_bottom(6);

        let header = GtkBox::new(Orientation::Vertical, 4);
        let title = Label::new(Some("Ready to Install Kanso OS"));
        title.add_css_class("page-title");
        title.set_halign(Align::Start);
        header.append(&title);
        root.append(&header);

        // Unified Summary Sheet
        let sheet = GtkBox::new(Orientation::Vertical, 0);
        sheet.add_css_class("review-sheet");

        let (region_cell, region_primary, region_secondary) = summary_cell(
            "preferences-desktop-locale-symbolic",
            "",
            "Region",
            1,
            Rc::clone(&on_edit_step),
        );
        let (account_cell, account_primary, account_secondary) = summary_cell(
            "avatar-default-symbolic",
            "amber",
            "Account",
            2,
            Rc::clone(&on_edit_step),
        );
        let (storage_cell, storage_primary, storage_secondary) = summary_cell(
            "drive-harddisk-symbolic",
            "neutral",
            "Drive",
            3,
            Rc::clone(&on_edit_step),
        );
        let (security_cell, security_primary, security_secondary) = summary_cell(
            "security-high-symbolic",
            "sage",
            "Security",
            4,
            Rc::clone(&on_edit_step),
        );

        let grid = gtk4::Grid::new();
        grid.set_column_spacing(0);
        grid.set_row_spacing(0);
        grid.set_hexpand(true);
        let col_group = gtk4::SizeGroup::new(gtk4::SizeGroupMode::Horizontal);
        col_group.add_widget(&region_cell);
        col_group.add_widget(&account_cell);
        col_group.add_widget(&storage_cell);
        col_group.add_widget(&security_cell);

        grid.attach(&region_cell, 0, 0, 1, 1);
        grid.attach(&make_hairline_v(), 1, 0, 1, 1);
        grid.attach(&account_cell, 2, 0, 1, 1);
        grid.attach(&make_hairline_h(), 0, 1, 3, 1);
        grid.attach(&storage_cell, 0, 2, 1, 1);
        grid.attach(&make_hairline_v(), 1, 2, 1, 1);
        grid.attach(&security_cell, 2, 2, 1, 1);

        let bar_band = GtkBox::new(Orientation::Vertical, 8);
        bar_band.add_css_class("review-bar-band");
        let disk_bar = DiskBarView::new(palette, false);
        bar_band.append(&disk_bar.root);

        sheet.append(&grid);
        sheet.append(&make_hairline_h());
        sheet.append(&bar_band);
        root.append(&sheet);

        // Low-battery preflight warning (only shown if < 30% on battery)
        let battery_box = GtkBox::new(Orientation::Horizontal, 10);
        battery_box.add_css_class("strip-warn");
        battery_box.set_visible(false);
        let battery_icon = Image::from_icon_name("battery-low-symbolic");
        battery_icon.set_valign(Align::Center);
        let battery_label = Label::new(None);
        battery_label.set_wrap(true);
        battery_label.set_halign(Align::Start);
        battery_box.append(&battery_icon);
        battery_box.append(&battery_label);
        root.append(&battery_box);

        // Single-sentence explicit confirmation strip
        let confirm_box = GtkBox::new(Orientation::Horizontal, 10);
        confirm_box.add_css_class("strip-safe");
        let confirm_check = CheckButton::with_label("I confirm I want to proceed.");
        confirm_check.connect_toggled(move |cb| on_confirmed(cb.is_active()));
        confirm_box.append(&confirm_check);
        root.append(&confirm_box);

        Self {
            root,
            region_primary,
            region_secondary,
            account_primary,
            account_secondary,
            storage_primary,
            storage_secondary,
            security_primary,
            security_secondary,
            luks_enabled: Rc::new(Cell::new(false)),
            disk_bar,
            battery_box,
            battery_label,
            confirm_box,
            confirm_check,
        }
    }

    pub fn refresh(&self, config: &InstallConfig, plan: &PartitionPlan, pf: &PreflightSummary) {
        let kb_label = keyboard_by_code(&config.keyboard_code)
            .map(|k| k.label)
            .unwrap_or(&config.keyboard_code);
        let loc_label = SUPPORTED_LOCALES
            .iter()
            .find(|l| l.code == config.locale)
            .map(|l| l.label)
            .unwrap_or(&config.locale);
        self.region_primary.set_text(kb_label);
        self.region_secondary.set_text(&format!(
            "{}  ·  {loc_label}",
            format_timezone_display(&config.timezone),
        ));

        let display = if config.full_name.is_empty() {
            &config.username
        } else {
            &config.full_name
        };
        self.account_primary.set_text(display);
        self.account_secondary.set_text(&format!(
            "@{}  ·  Computer: {}",
            config.username, config.hostname
        ));

        let drive_label = if plan.disk.model.trim().is_empty() {
            plan.disk.path.clone()
        } else {
            format!("{} · {}", plan.disk.model.trim(), plan.disk.path)
        };
        self.storage_primary.set_text(&format!(
            "{drive_label} ({})",
            format_size_human(plan.disk.size_mib())
        ));
        let detected = plan.disk.detected_oses();
        let has_windows = detected
            .iter()
            .any(|o| o.to_ascii_lowercase().contains("windows"));
        let mode_label = if plan.mode == DiskMode::FullDisk {
            "Erase & Clean Install"
        } else if has_windows {
            "Install Alongside Windows"
        } else {
            "Install Alongside Existing OS"
        };
        self.storage_secondary.set_text(&format!(
            "{mode_label}  ·  {}",
            plan.firmware.display_label(),
        ));

        self.luks_enabled.set(plan.luks_enabled);
        self.update_preflight(pf);
        self.disk_bar.update_plan(plan);

        self.confirm_check.set_active(false);
        self.confirm_box.remove_css_class("strip-danger");
        self.confirm_box.remove_css_class("strip-safe");
        if plan.wipe_disk {
            self.confirm_box.add_css_class("strip-danger");
            let extra = if detected.is_empty() {
                String::new()
            } else {
                format!(" (including {})", detected.join(", "))
            };
            self.confirm_check.set_label(Some(&format!(
                "I understand all data on {drive_label} ({}){} will be permanently erased.",
                format_size_human(plan.disk.size_mib()),
                extra
            )));
        } else {
            self.confirm_box.add_css_class("strip-safe");
            let os_word = if has_windows { "Windows" } else { "your existing OS" };
            self.confirm_check.set_label(Some(&format!(
                "Install Kanso OS safely alongside {os_word} on {drive_label} using {} of free space.",
                format_size_human(plan.root_partition.size_mib())
            )));
        }
    }

    /// Update live hardware/battery preflight info without resetting `confirm_check`.
    pub fn update_preflight(&self, pf: &PreflightSummary) {
        self.security_primary.set_text(if self.luks_enabled.get() {
            "Encrypted Drive (LUKS2)"
        } else {
            "No Encryption"
        });
        self.security_secondary.set_text(if self.luks_enabled.get() {
            "Passphrase required at startup"
        } else {
            "Boots straight to sign-in"
        });

        match pf.power {
            PowerStatus::OnBattery { percent } if percent < 30 => {
                self.battery_label.set_text(&format!(
                    "Low battery ({percent}%). Please plug in your charger before starting so your computer does not turn off mid-install."
                ));
                self.battery_box.set_visible(true);
            }
            _ => {
                self.battery_box.set_visible(false);
            }
        }
    }

    pub fn is_confirmed(&self) -> bool {
        self.confirm_check.is_active()
    }
}

fn summary_cell(
    icon_name: &str,
    tone: &str,
    heading: &str,
    step_idx: u8,
    on_edit: Rc<dyn Fn(u8)>,
) -> (GtkBox, Label, Label) {
    let cell = GtkBox::new(Orientation::Vertical, 6);
    cell.add_css_class("review-cell");
    cell.set_hexpand(true);

    let top = GtkBox::new(Orientation::Horizontal, 10);
    top.set_valign(Align::Center);

    let medallion = Image::from_icon_name(icon_name);
    medallion.set_pixel_size(15);
    medallion.add_css_class("icon-medallion");
    if !tone.is_empty() {
        medallion.add_css_class(tone);
    }
    medallion.set_size_request(32, 32);
    medallion.set_hexpand(false);
    medallion.set_vexpand(false);
    medallion.set_halign(Align::Start);
    medallion.set_valign(Align::Center);

    let h = Label::new(Some(heading));
    h.add_css_class("review-heading");
    h.set_halign(Align::Start);
    h.set_hexpand(true);

    let edit = Button::with_label("Edit");
    edit.add_css_class("link-edit");
    edit.set_valign(Align::Center);
    edit.connect_clicked(move |_| on_edit(step_idx));

    top.append(&medallion);
    top.append(&h);
    top.append(&edit);

    let primary = Label::new(Some("—"));
    primary.set_halign(Align::Start);
    primary.set_xalign(0.0);
    primary.set_wrap(true);
    primary.set_margin_start(42);
    primary.add_css_class("data-primary");

    let secondary = Label::new(Some(""));
    secondary.set_halign(Align::Start);
    secondary.set_xalign(0.0);
    secondary.set_wrap(true);
    secondary.set_margin_start(42);
    secondary.add_css_class("data-secondary");

    cell.append(&top);
    cell.append(&primary);
    cell.append(&secondary);
    (cell, primary, secondary)
}

fn make_hairline_h() -> GtkBox {
    let h = GtkBox::new(Orientation::Horizontal, 0);
    h.add_css_class("hairline-h");
    h.set_hexpand(true);
    h
}

fn make_hairline_v() -> GtkBox {
    let v = GtkBox::new(Orientation::Vertical, 0);
    v.add_css_class("hairline-v");
    v.set_vexpand(true);
    v
}
