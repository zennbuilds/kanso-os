//! Flat, architectural proportional Cairo partition bar.
//!
//! Inspired by elementary OS `DiskBar`, Ubuntu Desktop Provision, and GNOME Disks:
//! - Slim 20px matte segmented track with crisp 5px outer corners and 2px separators.
//! - Zero gloss gradients, zero specular stripes, zero heavy hatches, zero connecting funnel.
//! - Clean aligned caption rows above each bar and a crisp wrapping legend with swatch + size.

use std::cell::RefCell;
use std::f64::consts::{FRAC_PI_2, PI};
use std::rc::Rc;

use gtk4::prelude::*;
use gtk4::{
    Align, Box as GtkBox, DrawingArea, EventControllerMotion, FlowBox, Label, Orientation,
    SelectionMode,
};

use kanso_installer_core::disks::{
    DiskInfo, PartitionPlan, SegmentKind, VisualSegment, disk_before_segments,
};
use kanso_installer_core::theme::ThemePalette;

use crate::style::{CraftPalette, format_size_human, mix_rgb};

#[derive(Clone)]
struct HitRect {
    x0: f64,
    x1: f64,
    y0: f64,
    y1: f64,
    seg: VisualSegment,
}

#[derive(Default)]
struct ViewState {
    before: Vec<VisualSegment>,
    after: Vec<VisualSegment>,
    total_mib: i64,
    wipe_disk: bool,
    current_only: bool,
    hits: Vec<HitRect>,
}

type SharedState = Rc<RefCell<ViewState>>;

const BAR_H: f64 = 20.0;
const ROW_GAP: f64 = 32.0;
const BAR_RADIUS: f64 = 5.0;

#[derive(Clone)]
pub struct DiskBarView {
    pub root: GtkBox,
    header_caption: Label,
    header_note: Label,
    canvas: DrawingArea,
    legend: FlowBox,
    state: SharedState,
    show_before: bool,
    palette: CraftPalette,
}

fn segment_rgb(kind: SegmentKind, cp: &CraftPalette) -> (f64, f64, f64) {
    let existing_neutral = if cp.is_light {
        mix_rgb(cp.surface_rgb(), cp.fg_rgb(), 0.44)
    } else {
        mix_rgb(cp.surface_rgb(), cp.fg_rgb(), 0.28)
    };
    let efi_ochre = if cp.is_light {
        (0.70, 0.52, 0.22)
    } else {
        (0.75, 0.58, 0.30)
    };

    match kind {
        SegmentKind::Windows | SegmentKind::Linux | SegmentKind::MacOs | SegmentKind::OtherOs => {
            existing_neutral
        }
        SegmentKind::Esp | SegmentKind::BiosBoot => efi_ochre,
        SegmentKind::FreeSpace => cp.fg_rgb(),
        SegmentKind::Erased => mix_rgb(cp.rose_rgb(), cp.surface_rgb(), 0.20),
        SegmentKind::KansoBoot => mix_rgb(cp.accent_rgb(), cp.surface_rgb(), 0.42),
        SegmentKind::KansoRoot => cp.accent_rgb(),
        SegmentKind::KansoLuksRoot => cp.sage_rgb(),
    }
}

fn segment_legend_name(kind: SegmentKind) -> &'static str {
    match kind {
        SegmentKind::Windows => "Windows",
        SegmentKind::Linux => "Linux",
        SegmentKind::MacOs => "macOS",
        SegmentKind::Esp => "EFI",
        SegmentKind::BiosBoot => "BIOS Boot",
        SegmentKind::KansoBoot => "Kanso Boot",
        SegmentKind::KansoRoot => "Kanso OS",
        SegmentKind::KansoLuksRoot => "Kanso OS (Encrypted)",
        SegmentKind::FreeSpace => "Free Space",
        SegmentKind::Erased => "Will Erase",
        SegmentKind::OtherOs => "Existing Data",
    }
}

impl DiskBarView {
    pub fn new(palette: &ThemePalette, show_before: bool) -> Self {
        let cp = CraftPalette::from_theme(palette);
        let root = GtkBox::new(Orientation::Vertical, 6);

        let hdr = GtkBox::new(Orientation::Horizontal, 8);
        let header_caption = Label::new(Some(if show_before {
            "CURRENT"
        } else {
            "PLANNED LAYOUT"
        }));
        header_caption.set_halign(Align::Start);
        header_caption.add_css_class("disk-bar-caption");
        let header_note = Label::new(None);
        header_note.set_halign(Align::End);
        header_note.set_hexpand(true);
        header_note.add_css_class("disk-bar-meta");
        hdr.append(&header_caption);
        hdr.append(&header_note);
        root.append(&hdr);

        let state: SharedState = Rc::new(RefCell::new(ViewState {
            total_mib: 1,
            ..Default::default()
        }));

        let canvas = build_canvas(Rc::clone(&state), cp.clone(), show_before);
        root.append(&canvas);

        let legend = FlowBox::new();
        legend.set_selection_mode(SelectionMode::None);
        legend.set_homogeneous(false);
        legend.set_min_children_per_line(1);
        legend.set_max_children_per_line(8);
        legend.set_column_spacing(18);
        legend.set_row_spacing(6);
        legend.set_margin_top(6);
        legend.set_halign(Align::Start);
        root.append(&legend);

        Self {
            root,
            header_caption,
            header_note,
            canvas,
            legend,
            state,
            show_before,
            palette: cp,
        }
    }

    pub fn update_plan(&self, plan: &PartitionPlan) {
        let total = plan.disk.size_mib().max(1);
        let before = plan.before_segments();
        let after = plan.after_segments();

        let free_mib: i64 = before
            .iter()
            .filter(|s| s.kind == SegmentKind::FreeSpace)
            .map(VisualSegment::size_mib)
            .sum();

        self.header_note.remove_css_class("disk-bar-status-danger");
        self.header_note.add_css_class("disk-bar-meta");

        if self.show_before {
            self.header_caption.set_text("CURRENT");
            if free_mib > 0 && !plan.wipe_disk {
                self.header_note.set_text(&format!(
                    "{} · {} free",
                    format_size_human(total),
                    format_size_human(free_mib)
                ));
            } else {
                self.header_note.set_text(&format_size_human(total));
            }
            self.canvas
                .set_content_height((BAR_H * 2.0 + ROW_GAP) as i32);
        } else {
            self.header_caption.set_text("PLANNED LAYOUT");
            self.header_note.set_text(&format_size_human(total));
            self.canvas.set_content_height(BAR_H as i32);
        }

        {
            let mut st = self.state.borrow_mut();
            st.before = before;
            st.after = after.clone();
            st.total_mib = total;
            st.wipe_disk = plan.wipe_disk;
            st.current_only = false;
        }
        self.canvas.queue_draw();

        self.rebuild_legend(&after);
    }

    /// Show only the current partition layout (used for mounted/busy drives).
    pub fn show_current_only(&self, disk: &DiskInfo) {
        let total = disk.size_mib().max(1);
        let before = disk_before_segments(disk, false);
        self.header_caption.set_text("CURRENT");
        self.header_note.remove_css_class("disk-bar-status-danger");
        self.header_note.add_css_class("disk-bar-meta");
        self.header_note.set_text("Read-only preview");
        self.canvas.set_content_height(BAR_H as i32);
        {
            let mut st = self.state.borrow_mut();
            st.before = before.clone();
            st.after.clear();
            st.total_mib = total;
            st.wipe_disk = false;
            st.current_only = true;
        }
        self.canvas.queue_draw();
        self.rebuild_legend(&before);
    }

    fn rebuild_legend(&self, segments: &[VisualSegment]) {
        while let Some(child) = self.legend.first_child() {
            self.legend.remove(&child);
        }

        // Preserve partition order while aggregating duplicate kinds (e.g. multiple Free Space slices).
        let mut order: Vec<SegmentKind> = Vec::new();
        let mut totals: Vec<i64> = Vec::new();
        for seg in segments {
            if let Some(pos) = order.iter().position(|k| *k == seg.kind) {
                totals[pos] += seg.size_mib();
            } else {
                order.push(seg.kind);
                totals.push(seg.size_mib());
            }
        }

        self.legend.set_visible(!order.is_empty());
        let cp = &self.palette;
        for (kind, mib) in order.into_iter().zip(totals.into_iter()) {
            let item = GtkBox::new(Orientation::Horizontal, 6);
            item.set_valign(Align::Center);

            let swatch = DrawingArea::new();
            swatch.set_content_width(8);
            swatch.set_content_height(8);
            swatch.set_valign(Align::Center);
            let (r, g, b) = segment_rgb(kind, cp);
            let is_light = cp.is_light;
            swatch.set_draw_func(move |_w, cr, w, h| {
                let wf = w as f64;
                let hf = h as f64;
                if kind == SegmentKind::FreeSpace {
                    rounded_rect(cr, 0.5, 0.5, wf - 1.0, hf - 1.0, 2.0);
                    cr.set_source_rgba(r, g, b, if is_light { 0.06 } else { 0.07 });
                    let _ = cr.fill_preserve();
                    cr.set_source_rgba(r, g, b, if is_light { 0.24 } else { 0.26 });
                    cr.set_line_width(1.0);
                    let _ = cr.stroke();
                } else {
                    rounded_rect(cr, 0.0, 0.0, wf, hf, 2.0);
                    cr.set_source_rgb(r, g, b);
                    let _ = cr.fill();
                }
            });

            let name_lbl = Label::new(Some(segment_legend_name(kind)));
            name_lbl.add_css_class("legend-label");

            let size_lbl = Label::new(Some(&format_size_human(mib)));
            size_lbl.add_css_class("legend-size");

            item.append(&swatch);
            item.append(&name_lbl);
            item.append(&size_lbl);
            self.legend.insert(&item, -1);
        }
    }
}

fn layout_segments(
    segments: &[VisualSegment],
    total_mib: i64,
    bar_w: f64,
) -> Vec<(f64, f64, VisualSegment)> {
    if segments.is_empty() || bar_w <= 2.0 {
        return Vec::new();
    }
    let gap = 2.0;
    let total = total_mib.max(1) as f64;
    let usable_w = (bar_w - gap * (segments.len().saturating_sub(1) as f64)).max(1.0);
    // Keep small boot/EFI partitions crisp and visible without inflating proportions.
    let mut widths: Vec<f64> = segments
        .iter()
        .map(|s| {
            let min_w = match s.kind {
                SegmentKind::Esp | SegmentKind::BiosBoot | SegmentKind::KansoBoot => 7.0,
                _ => 10.0,
            };
            ((s.size_mib() as f64 / total) * usable_w).max(min_w)
        })
        .collect();
    let sum: f64 = widths.iter().sum();
    if sum > usable_w {
        let scale = usable_w / sum;
        for w in &mut widths {
            *w = (*w * scale).max(4.0);
        }
    }
    let mut out = Vec::with_capacity(segments.len());
    let mut x = 0.0;
    for (seg, seg_w) in segments.iter().zip(widths.into_iter()) {
        out.push((x, x + seg_w, seg.clone()));
        x += seg_w + gap;
    }
    out
}

fn draw_bar(
    cr: &cairo::Context,
    w: f64,
    y0: f64,
    h: f64,
    rects: &[(f64, f64, VisualSegment)],
    cp: &CraftPalette,
) {
    let (fr, fg, fb) = cp.fg_rgb();

    // Clean recessed base track so 2px dividers read sharply against any theme surface.
    rounded_rect(cr, 0.0, y0, w, h, BAR_RADIUS);
    cr.set_source_rgba(fr, fg, fb, if cp.is_light { 0.055 } else { 0.065 });
    let _ = cr.fill();

    // Clip flat matte slices inside the single rounded track.
    let _ = cr.save();
    rounded_rect(cr, 0.0, y0, w, h, BAR_RADIUS);
    cr.clip();

    for (x0, x1, seg) in rects {
        let seg_w = (x1 - x0).max(1.0);
        let (r, g, b) = segment_rgb(seg.kind, cp);
        if seg.kind == SegmentKind::FreeSpace {
            cr.set_source_rgba(r, g, b, if cp.is_light { 0.05 } else { 0.06 });
            cr.rectangle(*x0, y0, seg_w, h);
            let _ = cr.fill();

            // Subtle dashed-free recessed inner frame for empty space.
            cr.set_line_width(1.0);
            cr.set_source_rgba(r, g, b, if cp.is_light { 0.14 } else { 0.15 });
            cr.rectangle(*x0 + 0.5, y0 + 0.5, (seg_w - 1.0).max(0.0), h - 1.0);
            let _ = cr.stroke();
        } else {
            cr.set_source_rgb(r, g, b);
            cr.rectangle(*x0, y0, seg_w, h);
            let _ = cr.fill();
        }
    }

    let _ = cr.restore();

    // Crisp hairline border unifying the capsule.
    rounded_rect(cr, 0.5, y0 + 0.5, w - 1.0, h - 1.0, BAR_RADIUS);
    cr.set_line_width(1.0);
    cr.set_source_rgba(fr, fg, fb, if cp.is_light { 0.10 } else { 0.11 });
    let _ = cr.stroke();
}

fn build_canvas(state: SharedState, cp: CraftPalette, show_before: bool) -> DrawingArea {
    let area = DrawingArea::new();
    area.set_content_height(if show_before {
        (BAR_H * 2.0 + ROW_GAP) as i32
    } else {
        BAR_H as i32
    });
    area.set_hexpand(true);
    area.set_has_tooltip(true);

    let draw_state = Rc::clone(&state);
    area.set_draw_func(move |_w, cr, width, height| {
        let w = width as f64;
        let h = height as f64;
        if w < 12.0 || h < 12.0 {
            return;
        }
        let (before, after, total_mib, wipe_disk, current_only) = {
            let st = draw_state.borrow();
            (
                st.before.clone(),
                st.after.clone(),
                st.total_mib.max(1),
                st.wipe_disk,
                st.current_only,
            )
        };

        let mut hits = Vec::new();
        if current_only {
            let b_rects = layout_segments(&before, total_mib, w);
            draw_bar(cr, w, 0.0, BAR_H, &b_rects, &cp);
            for (x0, x1, seg) in b_rects {
                hits.push(HitRect {
                    x0,
                    x1,
                    y0: 0.0,
                    y1: BAR_H,
                    seg,
                });
            }
        } else if !show_before {
            let a_rects = layout_segments(&after, total_mib, w);
            draw_bar(cr, w, 0.0, BAR_H, &a_rects, &cp);
            for (x0, x1, seg) in a_rects {
                hits.push(HitRect {
                    x0,
                    x1,
                    y0: 0.0,
                    y1: BAR_H,
                    seg,
                });
            }
        } else {
            let b_rects = layout_segments(&before, total_mib, w);
            let a_rects = layout_segments(&after, total_mib, w);
            let y_top = 0.0;
            let y_bot = BAR_H + ROW_GAP;

            draw_bar(cr, w, y_top, BAR_H, &b_rects, &cp);

            // Clean architectural label row above the lower bar (no connecting funnel/chevron).
            let (fr, fg, fb) = cp.fg_rgb();
            let baseline = y_bot - 8.0;
            cr.select_font_face("Inter", cairo::FontSlant::Normal, cairo::FontWeight::Bold);
            cr.set_font_size(10.5);
            cr.set_source_rgba(fr, fg, fb, if cp.is_light { 0.62 } else { 0.60 });
            cr.move_to(0.0, baseline);
            let _ = cr.show_text("AFTER INSTALL");

            cr.select_font_face("Inter", cairo::FontSlant::Normal, cairo::FontWeight::Normal);
            cr.set_font_size(11.0);
            let (status_msg, status_rgba) = if wipe_disk {
                let (rr, rg, rb) = cp.rose_rgb();
                ("All partitions will be erased", (rr, rg, rb, 0.94))
            } else {
                (
                    "Existing files untouched",
                    (fr, fg, fb, if cp.is_light { 0.60 } else { 0.58 }),
                )
            };
            if let Ok(ext) = cr.text_extents(status_msg) {
                cr.set_source_rgba(status_rgba.0, status_rgba.1, status_rgba.2, status_rgba.3);
                cr.move_to(w - ext.width(), baseline);
                let _ = cr.show_text(status_msg);
            }

            draw_bar(cr, w, y_bot, BAR_H, &a_rects, &cp);

            for (x0, x1, seg) in b_rects {
                hits.push(HitRect {
                    x0,
                    x1,
                    y0: y_top,
                    y1: y_top + BAR_H,
                    seg,
                });
            }
            for (x0, x1, seg) in a_rects {
                hits.push(HitRect {
                    x0,
                    x1,
                    y0: y_bot,
                    y1: y_bot + BAR_H,
                    seg,
                });
            }
        }

        draw_state.borrow_mut().hits = hits;
    });

    // Interactive hover tooltip showing exact partition details on both bars
    let tip_state = Rc::clone(&state);
    let area_weak = area.downgrade();
    let motion = EventControllerMotion::new();
    motion.connect_motion(move |_ctrl, mx, my| {
        let Some(widget) = area_weak.upgrade() else {
            return;
        };
        let guard = tip_state.borrow();
        let found = guard
            .hits
            .iter()
            .find(|r| mx >= r.x0 && mx <= r.x1 && my >= r.y0 && my <= r.y1);
        if let Some(hit) = found {
            let s = &hit.seg;
            let path_part = if s.path.is_empty() {
                "Unallocated space".to_string()
            } else {
                s.path.clone()
            };
            widget.set_tooltip_text(Some(&format!(
                "{} · {} ({})\nAction: {} · {}\n{}",
                s.label,
                path_part,
                format_size_human(s.size_mib()),
                s.action,
                s.filesystem,
                s.note
            )));
        } else {
            widget.set_tooltip_text(None);
        }
    });
    area.add_controller(motion);

    area
}

fn rounded_rect(cr: &cairo::Context, x: f64, y: f64, w: f64, h: f64, r: f64) {
    let rad = r.min(w * 0.5).min(h * 0.5).max(0.0);
    cr.new_sub_path();
    cr.arc(x + w - rad, y + rad, rad, -FRAC_PI_2, 0.0);
    cr.arc(x + w - rad, y + h - rad, rad, 0.0, FRAC_PI_2);
    cr.arc(x + rad, y + h - rad, rad, FRAC_PI_2, PI);
    cr.arc(x + rad, y + rad, rad, PI, 3.0 * FRAC_PI_2);
    cr.close_path();
}
