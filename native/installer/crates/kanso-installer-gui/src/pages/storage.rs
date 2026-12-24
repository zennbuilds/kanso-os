//! Page 3 — Clean, architectural Storage selection inspired by Fedora Anaconda WebUI,
//! Ubuntu Desktop Provision, and elementary OS.
//!
//! Features:
//! - Crisp Cairo vector radio indicators (zero pastel icon medallions or solid check bubbles).
//! - Neutral flat matte selected surfaces with crisp accent/danger outlines.
//! - Flat segmented Before/After `DiskBarView` with wrapping swatch + size legend.
//! - Calm inline informational note for normal dual-boot EFI sizing alongside amber warnings
//!   for genuine caution items (BitLocker, destructive erase, MBR→GPT, LUKS keyboard).

use std::cell::{Cell, RefCell};
use std::f64::consts::TAU;
use std::rc::Rc;

use gtk4::prelude::*;
use gtk4::{
    Align, Box as GtkBox, Button, DrawingArea, DropDown, Expander, FlowBox, Image, Label,
    Orientation, SelectionMode, StringList,
};

use kanso_installer_core::config::DiskMode;
use kanso_installer_core::disks::{
    DiskInfo, FreeRegion, PartitionPlan, build_partition_plan, disk_fingerprint,
    required_free_space_mib, select_default_disk_and_mode,
};
use kanso_installer_core::firmware::Firmware;
use kanso_installer_core::theme::ThemePalette;

use crate::style::{CraftPalette, format_size_human};
use crate::widgets::disk_bar::DiskBarView;

#[derive(Clone)]
pub struct StorageSelection {
    pub plan: PartitionPlan,
    pub disk_fingerprint: String,
    pub free_region: Option<FreeRegion>,
    pub reuse_esp_path: Option<String>,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum RadioState {
    Unselected,
    Selected,
    SelectedDanger,
}

#[derive(Clone)]
struct RadioDot {
    area: DrawingArea,
    state: Rc<Cell<RadioState>>,
}

impl RadioDot {
    fn new(cp: &CraftPalette, initial: RadioState) -> Self {
        let state = Rc::new(Cell::new(initial));
        let area = DrawingArea::new();
        area.set_content_width(16);
        area.set_content_height(16);
        area.set_hexpand(false);
        area.set_vexpand(false);
        area.set_halign(Align::Center);
        area.set_valign(Align::Center);

        let st = Rc::clone(&state);
        let cp_draw = cp.clone();
        area.set_draw_func(move |_w, cr, width, height| {
            let cx = width as f64 * 0.5;
            let cy = height as f64 * 0.5;
            let r_outer = 6.5;
            let (fr, fg, fb) = cp_draw.fg_rgb();
            match st.get() {
                RadioState::Unselected => {
                    cr.arc(cx, cy, r_outer, 0.0, TAU);
                    cr.set_line_width(1.4);
                    cr.set_source_rgba(fr, fg, fb, if cp_draw.is_light { 0.30 } else { 0.34 });
                    let _ = cr.stroke();
                }
                RadioState::Selected => {
                    let (ar, ag, ab) = cp_draw.accent_rgb();
                    cr.arc(cx, cy, r_outer, 0.0, TAU);
                    cr.set_line_width(1.6);
                    cr.set_source_rgb(ar, ag, ab);
                    let _ = cr.stroke();

                    cr.arc(cx, cy, 3.4, 0.0, TAU);
                    cr.set_source_rgb(ar, ag, ab);
                    let _ = cr.fill();
                }
                RadioState::SelectedDanger => {
                    let (rr, rg, rb) = cp_draw.rose_rgb();
                    cr.arc(cx, cy, r_outer, 0.0, TAU);
                    cr.set_line_width(1.6);
                    cr.set_source_rgb(rr, rg, rb);
                    let _ = cr.stroke();

                    cr.arc(cx, cy, 3.4, 0.0, TAU);
                    cr.set_source_rgb(rr, rg, rb);
                    let _ = cr.fill();
                }
            }
        });

        Self { area, state }
    }

    fn set_state(&self, next: RadioState) {
        if self.state.get() != next {
            self.state.set(next);
            self.area.queue_draw();
        }
    }
}

fn is_informational_notice(msg: &str) -> bool {
    msg.contains("smaller than 1 GiB") || msg.contains("BIOS (GPT) dual-boot")
}

#[derive(Clone)]
pub struct StoragePage {
    pub root: GtkBox,
    palette: CraftPalette,
    disks: Rc<RefCell<Vec<DiskInfo>>>,
    selected_disk_idx: Rc<Cell<usize>>,
    selected_mode: Rc<Cell<DiskMode>>,
    selected_region_idx: Rc<Cell<usize>>,
    luks_enabled: Rc<Cell<bool>>,
    firmware: Rc<Cell<Firmware>>,
    drives_box: FlowBox,
    mode_dual_btn: Button,
    mode_dual_radio: RadioDot,
    mode_dual_title: Label,
    mode_dual_desc: Label,
    mode_full_btn: Button,
    mode_full_radio: RadioDot,
    region_box: GtkBox,
    region_dd: DropDown,
    disk_bar_card: GtkBox,
    disk_bar: DiskBarView,
    info_box: GtkBox,
    info_label: Label,
    warnings_box: GtkBox,
    warnings_label: Label,
    error_box: GtkBox,
    error_label: Label,
    unmount_btn: Button,
    tech_label: Label,
    on_selection: Rc<dyn Fn(Option<StorageSelection>)>,
}

impl StoragePage {
    pub fn new(
        palette: &ThemePalette,
        on_rescan: Rc<dyn Fn()>,
        on_unmount: Rc<dyn Fn(DiskInfo)>,
        on_selection: Rc<dyn Fn(Option<StorageSelection>)>,
    ) -> Self {
        let cp = CraftPalette::from_theme(palette);
        let root = GtkBox::new(Orientation::Vertical, 14);
        root.add_css_class("page-container");

        let disks = Rc::new(RefCell::new(Vec::<DiskInfo>::new()));
        let selected_disk_idx = Rc::new(Cell::new(0usize));
        let selected_mode = Rc::new(Cell::new(DiskMode::FreeSpace));
        let selected_region_idx = Rc::new(Cell::new(0usize));
        let luks_enabled = Rc::new(Cell::new(false));
        let firmware = Rc::new(Cell::new(Firmware::Uefi));

        // Top heading + subtle Rescan button
        let top = GtkBox::new(Orientation::Horizontal, 14);
        let title = Label::new(Some("Storage"));
        title.add_css_class("page-title");
        title.set_halign(Align::Start);
        title.set_hexpand(true);
        top.append(&title);

        let rescan_btn = Button::new();
        rescan_btn.add_css_class("btn-subtle");
        rescan_btn.set_valign(Align::Center);
        let rescan_content = GtkBox::new(Orientation::Horizontal, 6);
        let rescan_icon = Image::from_icon_name("view-refresh-symbolic");
        rescan_icon.set_pixel_size(13);
        rescan_content.append(&rescan_icon);
        rescan_content.append(&Label::new(Some("Rescan")));
        rescan_btn.set_child(Some(&rescan_content));
        let rescan_cb = Rc::clone(&on_rescan);
        rescan_btn.connect_clicked(move |_| rescan_cb());
        top.append(&rescan_btn);
        root.append(&top);

        // Target drive section
        let drives_section = GtkBox::new(Orientation::Vertical, 7);
        let drives_heading = Label::new(Some("TARGET DRIVE"));
        drives_heading.add_css_class("section-heading");
        drives_heading.set_halign(Align::Start);
        drives_section.append(&drives_heading);

        let drives_box = FlowBox::new();
        drives_box.set_selection_mode(SelectionMode::None);
        drives_box.set_homogeneous(true);
        drives_box.set_max_children_per_line(3);
        drives_box.set_min_children_per_line(1);
        drives_box.set_column_spacing(10);
        drives_box.set_row_spacing(10);
        drives_section.append(&drives_box);
        root.append(&drives_section);

        // Installation method section
        let methods_section = GtkBox::new(Orientation::Vertical, 7);
        let methods_heading = Label::new(Some("INSTALLATION METHOD"));
        methods_heading.add_css_class("section-heading");
        methods_heading.set_halign(Align::Start);
        methods_section.append(&methods_heading);

        let modes_row = GtkBox::new(Orientation::Horizontal, 10);
        modes_row.set_homogeneous(true);
        let (mode_dual_btn, mode_dual_radio, mode_dual_title, mode_dual_desc) = make_mode_card(
            &cp,
            "Install alongside existing OS",
            "Keep your existing OS and files untouched.",
        );
        let (mode_full_btn, mode_full_radio, _, _) = make_mode_card(
            &cp,
            "Erase disk and install Kanso OS",
            "Remove all existing partitions and data on this drive.",
        );
        modes_row.append(&mode_dual_btn);
        modes_row.append(&mode_full_btn);
        methods_section.append(&modes_row);
        root.append(&methods_section);

        // Optional free-region selector when >1 qualifying region exists
        let region_box = GtkBox::new(Orientation::Horizontal, 10);
        region_box.set_visible(false);
        let reg_lbl = Label::new(Some("Free-space region:"));
        reg_lbl.add_css_class("field-label");
        let region_dd = DropDown::new(Some(StringList::new(&[])), gtk4::Expression::NONE);
        region_dd.add_css_class("kanso-dropdown");
        region_box.append(&reg_lbl);
        region_box.append(&region_dd);
        root.append(&region_box);

        // Architectural partition preview sheet
        let disk_bar_card = GtkBox::new(Orientation::Vertical, 0);
        disk_bar_card.add_css_class("storage-sheet");

        let bar_body = GtkBox::new(Orientation::Vertical, 10);
        bar_body.add_css_class("card-body");
        let disk_bar = DiskBarView::new(palette, true);
        bar_body.append(&disk_bar.root);

        // Quiet informational note tucked cleanly inside the partition sheet
        let info_box = GtkBox::new(Orientation::Horizontal, 8);
        info_box.add_css_class("storage-info-note");
        info_box.set_visible(false);
        let info_icon = Image::from_icon_name("dialog-information-symbolic");
        info_icon.set_pixel_size(13);
        info_icon.set_valign(Align::Center);
        let info_label = Label::new(None);
        info_label.set_wrap(true);
        info_label.set_halign(Align::Start);
        info_label.set_xalign(0.0);
        info_box.append(&info_icon);
        info_box.append(&info_label);
        bar_body.append(&info_box);

        let hair = GtkBox::new(Orientation::Horizontal, 0);
        hair.add_css_class("hairline-h");

        let footer_band = GtkBox::new(Orientation::Vertical, 0);
        footer_band.add_css_class("card-footer-band");
        let expander = Expander::new(Some("Technical Partition Details"));
        expander.add_css_class("nested-expander");
        let tech_label = Label::new(None);
        tech_label.add_css_class("log-view");
        tech_label.set_selectable(true);
        tech_label.set_halign(Align::Start);
        tech_label.set_xalign(0.0);
        tech_label.set_margin_top(8);
        expander.set_child(Some(&tech_label));
        footer_band.append(&expander);

        disk_bar_card.append(&bar_body);
        disk_bar_card.append(&hair);
        disk_bar_card.append(&footer_band);
        root.append(&disk_bar_card);

        // Genuine caution warnings (BitLocker, destructive erase, MBR→GPT, LUKS keyboard)
        let warnings_box = GtkBox::new(Orientation::Horizontal, 10);
        warnings_box.add_css_class("strip-warn");
        warnings_box.set_visible(false);
        let warn_icon = Image::from_icon_name("dialog-warning-symbolic");
        warn_icon.set_valign(Align::Start);
        let warnings_label = Label::new(None);
        warnings_label.set_wrap(true);
        warnings_label.set_halign(Align::Start);
        warnings_box.append(&warn_icon);
        warnings_box.append(&warnings_label);
        root.append(&warnings_box);

        // Hard error / refusal banner
        let error_box = GtkBox::new(Orientation::Horizontal, 10);
        error_box.add_css_class("strip-danger");
        error_box.set_visible(false);
        let err_icon = Image::from_icon_name("dialog-error-symbolic");
        err_icon.set_valign(Align::Center);
        let error_label = Label::new(None);
        error_label.set_wrap(true);
        error_label.set_halign(Align::Start);
        error_label.set_hexpand(true);
        let unmount_btn = Button::with_label("Unmount Partitions & Rescan");
        unmount_btn.add_css_class("btn-subtle");
        unmount_btn.set_valign(Align::Center);
        unmount_btn.set_visible(false);
        error_box.append(&err_icon);
        error_box.append(&error_label);
        error_box.append(&unmount_btn);
        root.append(&error_box);

        let page = Self {
            root,
            palette: cp,
            disks,
            selected_disk_idx,
            selected_mode,
            selected_region_idx,
            luks_enabled,
            firmware,
            drives_box,
            mode_dual_btn,
            mode_dual_radio,
            mode_dual_title,
            mode_dual_desc,
            mode_full_btn,
            mode_full_radio,
            region_box,
            region_dd,
            disk_bar_card,
            disk_bar,
            info_box,
            info_label,
            warnings_box,
            warnings_label,
            error_box,
            error_label,
            unmount_btn,
            tech_label,
            on_selection,
        };

        {
            let p = page.clone();
            page.mode_dual_btn.connect_clicked(move |_| {
                p.selected_mode.set(DiskMode::FreeSpace);
                p.recompute();
            });
        }
        {
            let p = page.clone();
            page.mode_full_btn.connect_clicked(move |_| {
                p.selected_mode.set(DiskMode::FullDisk);
                p.recompute();
            });
        }
        {
            let p = page.clone();
            page.region_dd.connect_selected_notify(move |dd| {
                p.selected_region_idx.set(dd.selected() as usize);
                p.recompute();
            });
        }
        {
            let p = page.clone();
            let cb = Rc::clone(&on_unmount);
            page.unmount_btn.connect_clicked(move |_| {
                if let Some(disk) = p.disks.borrow().get(p.selected_disk_idx.get()).cloned() {
                    cb(disk);
                }
            });
        }

        page
    }

    pub fn set_firmware(&self, fw: Firmware) {
        self.firmware.set(fw);
        self.recompute();
    }

    pub fn set_luks_enabled(&self, enabled: bool) {
        self.luks_enabled.set(enabled);
        self.recompute();
    }

    pub fn set_disks(&self, all_disks: Vec<DiskInfo>) {
        // Remember previously selected drive path across Rescan / Unmount.
        let prev_path = self
            .disks
            .borrow()
            .get(self.selected_disk_idx.get())
            .map(|d| d.path.clone());
        let prev_mode = self.selected_mode.get();

        // Boot/live USB media is always excluded for safety.
        let usable: Vec<DiskInfo> = all_disks
            .into_iter()
            .filter(|d| !d.is_boot_media)
            .collect();

        let (best_idx, default_mode) = select_default_disk_and_mode(&usable);
        let (chosen_idx, chosen_mode) = if let Some(ref p) = prev_path
            && let Some(pos) = usable.iter().position(|d| &d.path == p)
        {
            let kept = &usable[pos];
            let req = required_free_space_mib(kept, self.firmware.get());
            let mode = if prev_mode == DiskMode::FreeSpace
                && kept.largest_free_region().is_some_and(|r| r.size_mib() >= req)
            {
                DiskMode::FreeSpace
            } else if prev_mode == DiskMode::FullDisk {
                DiskMode::FullDisk
            } else if kept.largest_free_region().is_some_and(|r| r.size_mib() >= req) {
                DiskMode::FreeSpace
            } else {
                DiskMode::FullDisk
            };
            (pos, mode)
        } else {
            (best_idx, default_mode)
        };

        *self.disks.borrow_mut() = usable;
        self.selected_disk_idx.set(chosen_idx);
        self.selected_mode.set(chosen_mode);
        self.selected_region_idx.set(0);
        self.rebuild_drive_cards();
        self.recompute();
    }

    fn rebuild_drive_cards(&self) {
        while let Some(child) = self.drives_box.first_child() {
            self.drives_box.remove(&child);
        }
        let disks = self.disks.borrow();
        let active = self.selected_disk_idx.get();

        if disks.is_empty() {
            let empty = Label::new(Some(
                "No internal drive (at least 21 GB) was detected. Connect a drive and press Rescan.",
            ));
            empty.add_css_class("strip-danger");
            empty.set_wrap(true);
            self.drives_box.insert(&empty, -1);
            return;
        }

        for (idx, disk) in disks.iter().enumerate() {
            let is_mounted = !disk.mounted_partitions().is_empty();
            let has_holders = !disk.active_holders.is_empty();
            let is_busy = is_mounted || has_holders;
            let is_selected = idx == active;

            let btn = Button::new();
            btn.add_css_class("storage-card");
            btn.set_hexpand(true);
            btn.set_halign(Align::Fill);
            if is_selected {
                btn.add_css_class("selected");
            }
            if is_busy {
                btn.add_css_class("unavailable");
            }
            btn.set_tooltip_text(Some(&format!(
                "{} · {}",
                disk.path,
                disk.transport_badge()
            )));

            let row = GtkBox::new(Orientation::Horizontal, 12);
            row.set_hexpand(true);
            row.set_halign(Align::Fill);
            row.set_valign(Align::Center);

            let radio = RadioDot::new(
                &self.palette,
                if is_selected {
                    RadioState::Selected
                } else {
                    RadioState::Unselected
                },
            );
            row.append(&radio.area);

            let text_col = GtkBox::new(Orientation::Vertical, 2);
            text_col.set_hexpand(true);
            text_col.set_halign(Align::Fill);

            let model = Label::new(Some(if disk.model.is_empty() {
                "Storage Drive"
            } else {
                &disk.model
            }));
            model.add_css_class("card-title");
            model.set_halign(Align::Start);
            model.set_xalign(0.0);
            model.set_ellipsize(gtk4::pango::EllipsizeMode::End);

            let min_free = required_free_space_mib(disk, self.firmware.get());
            let status_text = if has_holders && !is_mounted {
                "In use".to_string()
            } else if is_mounted {
                "Mounted".to_string()
            } else if !disk.detected_oses().is_empty() {
                let os = disk.detected_oses().join(", ");
                if let Some(fr) = disk.largest_free_region()
                    && fr.size_mib() >= min_free
                {
                    format!("{os} · {} free", format_size_human(fr.size_mib()))
                } else {
                    os
                }
            } else {
                "Empty".to_string()
            };
            let status_lbl = Label::new(Some(&status_text));
            status_lbl.add_css_class(if is_busy { "field-err" } else { "field-hint" });
            status_lbl.set_halign(Align::Start);
            status_lbl.set_xalign(0.0);
            status_lbl.set_ellipsize(gtk4::pango::EllipsizeMode::End);

            text_col.append(&model);
            text_col.append(&status_lbl);
            row.append(&text_col);

            let size_lbl = Label::new(Some(&format_size_human(disk.size_mib())));
            size_lbl.add_css_class("data-primary");
            size_lbl.set_halign(Align::End);
            size_lbl.set_valign(Align::Center);
            row.append(&size_lbl);

            btn.set_child(Some(&row));

            let page = self.clone();
            btn.connect_clicked(move |_| {
                page.selected_disk_idx.set(idx);
                page.selected_region_idx.set(0);
                if let Some(d) = page.disks.borrow().get(idx) {
                    if d.largest_free_region().is_some() && !d.detected_oses().is_empty() {
                        page.selected_mode.set(DiskMode::FreeSpace);
                    } else if d.largest_free_region().is_none() {
                        page.selected_mode.set(DiskMode::FullDisk);
                    }
                }
                page.rebuild_drive_cards();
                page.recompute();
            });
            self.drives_box.insert(&btn, -1);
        }
    }

    fn recompute(&self) {
        let disks = self.disks.borrow();
        let Some(disk) = disks.get(self.selected_disk_idx.get()).cloned() else {
            self.disk_bar_card.set_visible(false);
            self.info_box.set_visible(false);
            self.warnings_box.set_visible(false);
            self.error_box.set_visible(false);
            self.unmount_btn.set_visible(false);
            (self.on_selection)(None);
            return;
        };

        let has_windows = disk
            .detected_oses()
            .iter()
            .any(|o| o.to_ascii_lowercase().contains("windows"));
        if has_windows {
            self.mode_dual_title.set_text("Install alongside Windows");
            self.mode_dual_desc
                .set_text("Keep Windows and your files untouched.");
        } else {
            self.mode_dual_title
                .set_text("Install alongside existing OS");
            self.mode_dual_desc
                .set_text("Keep your existing OS and files untouched.");
        }

        let mode = self.selected_mode.get();
        self.mode_dual_btn.remove_css_class("selected");
        self.mode_full_btn.remove_css_class("selected");
        self.mode_full_btn.remove_css_class("selected-danger");
        if mode == DiskMode::FreeSpace {
            self.mode_dual_btn.add_css_class("selected");
            self.mode_dual_radio.set_state(RadioState::Selected);
            self.mode_full_radio.set_state(RadioState::Unselected);
        } else {
            self.mode_full_btn.add_css_class("selected-danger");
            self.mode_dual_radio.set_state(RadioState::Unselected);
            self.mode_full_radio.set_state(RadioState::SelectedDanger);
        }

        // Update multi-region dropdown if FreeSpace has >1 qualifying region
        let min_free = required_free_space_mib(&disk, self.firmware.get());
        let qualifying: Vec<FreeRegion> = disk
            .free_regions
            .iter()
            .copied()
            .filter(|r| r.size_mib() >= min_free)
            .collect();
        if mode == DiskMode::FreeSpace && qualifying.len() > 1 {
            let labels: Vec<String> = qualifying
                .iter()
                .map(|r| {
                    format!(
                        "{} (offset {}–{})",
                        format_size_human(r.size_mib()),
                        format_size_human(r.start_mib),
                        format_size_human(r.end_mib)
                    )
                })
                .collect();
            let refs: Vec<&str> = labels.iter().map(String::as_str).collect();
            self.region_dd.set_model(Some(&StringList::new(&refs)));
            self.region_box.set_visible(true);
        } else {
            self.region_box.set_visible(false);
        }

        let chosen_region = if mode == DiskMode::FreeSpace {
            qualifying
                .get(self.selected_region_idx.get())
                .copied()
                .or_else(|| disk.largest_free_region())
        } else {
            None
        };
        let reuse_esp = if mode == DiskMode::FreeSpace && self.firmware.get() == Firmware::Uefi {
            disk.existing_esp().map(|p| p.path.clone())
        } else {
            None
        };

        let has_mounted = !disk.mounted_partitions().is_empty();
        let has_holders = !disk.active_holders.is_empty();
        match build_partition_plan(
            &disk,
            mode,
            self.luks_enabled.get(),
            chosen_region,
            reuse_esp.as_deref(),
            self.firmware.get(),
        ) {
            Ok(plan) => {
                self.error_box.set_visible(false);
                self.unmount_btn.set_visible(false);
                self.disk_bar_card.set_visible(true);
                self.disk_bar.update_plan(&plan);
                self.tech_label.set_text(&plan.render_preview());

                let mut infos: Vec<&str> = Vec::new();
                let mut cautions: Vec<&str> = Vec::new();
                for msg in &plan.warnings {
                    if is_informational_notice(msg) {
                        infos.push(msg.as_str());
                    } else {
                        cautions.push(msg.as_str());
                    }
                }

                if infos.is_empty() {
                    self.info_box.set_visible(false);
                } else {
                    self.info_label.set_text(&infos.join("\n"));
                    self.info_box.set_visible(true);
                }

                if cautions.is_empty() {
                    self.warnings_box.set_visible(false);
                } else {
                    self.warnings_label.set_text(&cautions.join("\n"));
                    self.warnings_box.set_visible(true);
                }

                let selection = StorageSelection {
                    disk_fingerprint: disk_fingerprint(&disk),
                    free_region: chosen_region,
                    reuse_esp_path: if !plan.esp_partition.format_partition {
                        Some(plan.esp_partition.path.clone())
                    } else {
                        None
                    },
                    plan,
                };
                (self.on_selection)(Some(selection));
            }
            Err(err) => {
                if has_mounted || has_holders {
                    self.disk_bar_card.set_visible(true);
                    self.disk_bar.show_current_only(&disk);
                    self.unmount_btn.set_visible(has_mounted && !has_holders);
                } else {
                    self.disk_bar_card.set_visible(false);
                    self.unmount_btn.set_visible(false);
                }
                self.info_box.set_visible(false);
                self.warnings_box.set_visible(false);
                self.error_label.set_text(&err);
                self.error_box.set_visible(true);
                self.tech_label.set_text(&err);
                (self.on_selection)(None);
            }
        }
    }
}

fn make_mode_card(cp: &CraftPalette, title: &str, desc: &str) -> (Button, RadioDot, Label, Label) {
    let btn = Button::new();
    btn.add_css_class("storage-card");
    btn.set_hexpand(true);
    btn.set_halign(Align::Fill);

    let outer = GtkBox::new(Orientation::Horizontal, 12);
    outer.set_hexpand(true);
    outer.set_halign(Align::Fill);
    outer.set_valign(Align::Start);

    let radio = RadioDot::new(cp, RadioState::Unselected);
    radio.area.set_valign(Align::Start);
    radio.area.set_margin_top(2);

    let body = GtkBox::new(Orientation::Vertical, 3);
    body.set_hexpand(true);

    let t = Label::new(Some(title));
    t.add_css_class("card-title");
    t.set_halign(Align::Start);
    t.set_xalign(0.0);

    let d = Label::new(Some(desc));
    d.add_css_class("card-detail");
    d.set_wrap(true);
    d.set_halign(Align::Start);
    d.set_xalign(0.0);

    body.append(&t);
    body.append(&d);

    outer.append(&radio.area);
    outer.append(&body);
    btn.set_child(Some(&outer));
    (btn, radio, t, d)
}
