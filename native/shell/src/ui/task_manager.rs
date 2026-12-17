//! Standalone GTK4 Task Manager (`org.kanso_os.TaskManager`).

mod zoom;

use zoom::Zoom;

use std::cell::{Cell, RefCell};
use std::collections::{HashMap, VecDeque};
use std::rc::Rc;
use std::time::Duration;

use gdk4::prelude::*;
use gtk4::prelude::*;

use crate::config::preferences::ShellPreferences;
use crate::config::theme::{Palette, parse_hex_rgb_f64, register_icon_search_path};
use crate::config::typography::register_global as register_theme_fonts;
use crate::platform::material::{MaterialClient, MaterialParams};
use crate::platform::paths::RepoPaths;
use crate::state::controls::spawn_control;
use crate::state::task_manager::{
    CpuSnapshot, DiskSnapshot, MemorySnapshot, NetworkSnapshot, OvercommitPolicy, ProcessCategory,
    ProcessRow, ProcessSort, ServiceEntry, StartupEntry, control_user_service, filter_and_sort_processes,
    format_rate_kib, heatmap_rgba, heatmap_tier, list_startup_entries, list_user_services,
    nice_axis_ceil_kib, read_cpu_snapshot, read_disk_snapshot, read_memory_snapshot,
    read_network_snapshot, read_process_table, scan_desktop_icon_map, send_process_signal,
};

const APP_ID: &str = "org.kanso_os.TaskManager";
const HISTORY_POINTS: usize = 60;
const REFRESH_INTERVAL_MS: u64 = 1250;
const MAX_VISIBLE_ROWS: usize = 120;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum PageId {
    Processes,
    Performance,
    Services,
    Startup,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
enum PerfMetric {
    Cpu,
    Memory,
    Disk,
    Network,
}

#[derive(Clone)]
struct ProcessRowSlot {
    row: gtk4::ListBoxRow,
    pid: Rc<Cell<Option<i32>>>,
    icon: gtk4::Image,
    name: gtk4::Label,
    kind: gtk4::Label,
    status: gtk4::Label,
    cpu: gtk4::Label,
    mem: gtk4::Label,
    threads: gtk4::Label,
    pid_lbl: gtk4::Label,
    cpu_tier: Rc<Cell<i8>>,
    mem_tier: Rc<Cell<i8>>,
}

struct PerformanceStat {
    tile: gtk4::FlowBoxChild,
    name: gtk4::Label,
    value: gtk4::Label,
}

struct TelemetryBatch {
    cpu: CpuSnapshot,
    memory: MemorySnapshot,
    disk: DiskSnapshot,
    network: NetworkSnapshot,
    rows: Vec<ProcessRow>,
    ticks: HashMap<i32, u64>,
    seeded: bool,
}

#[derive(Clone)]
struct ChartSpec<'a> {
    series: &'a [f64],
    secondary: Option<&'a [f64]>,
    accent: (f64, f64, f64),
    secondary_accent: (f64, f64, f64),
    fg: (f64, f64, f64),
    max_val: f64,
    y_ticks: [String; 5],
    top_left_caption: String,
    top_right_caption: String,
    primary_label: Option<&'a str>,
    secondary_label: Option<&'a str>,
}

struct TaskManagerUi {
    palette: RefCell<Palette>,
    css_provider: Option<gtk4::CssProvider>,
    theme_monitor: RefCell<Option<gio::FileMonitor>>,
    theme_reload_timer: RefCell<Option<glib::SourceId>>,
    paths: RepoPaths,
    icon_map: HashMap<String, String>,
    material: MaterialClient,

    paused: Cell<bool>,
    refreshing: Cell<bool>,
    logical_view: Cell<bool>,
    active_page: Cell<PageId>,
    active_perf: Cell<PerfMetric>,
    category_filter: Cell<ProcessCategory>,
    sort_by: Cell<ProcessSort>,
    sort_desc: Cell<bool>,
    process_query: RefCell<String>,
    service_query: RefCell<String>,
    startup_query: RefCell<String>,
    selected_pid: Cell<Option<i32>>,
    selected_unit: RefCell<Option<String>>,

    prev_cpu: RefCell<Option<CpuSnapshot>>,
    prev_disk: RefCell<Option<DiskSnapshot>>,
    prev_net: RefCell<Option<NetworkSnapshot>>,
    prev_proc_ticks: RefCell<HashMap<i32, u64>>,
    latest_rows: RefCell<Vec<ProcessRow>>,
    latest_services: RefCell<Vec<ServiceEntry>>,
    latest_startup: RefCell<Vec<StartupEntry>>,
    latest_snapshot: RefCell<Option<TelemetryBatch>>,

    cpu_history: RefCell<VecDeque<f64>>,
    mem_history: RefCell<VecDeque<f64>>,
    disk_active_history: RefCell<VecDeque<f64>>,
    disk_read_history: RefCell<VecDeque<f64>>,
    disk_write_history: RefCell<VecDeque<f64>>,
    net_rx_history: RefCell<VecDeque<f64>>,
    net_tx_history: RefCell<VecDeque<f64>>,
    core_histories: RefCell<Vec<VecDeque<f64>>>,

    timer_id: RefCell<Option<glib::SourceId>>,

    main_stack: gtk4::Stack,
    nav_buttons: RefCell<Vec<(PageId, gtk4::ToggleButton)>>,
    zoom: Rc<Zoom>,

    proc_summary: gtk4::Label,
    proc_listbox: gtk4::ListBox,
    proc_cmd_label: gtk4::Label,
    proc_copy_btn: gtk4::Button,
    proc_feedback: gtk4::Label,
    end_task_btn: gtk4::Button,
    kill_task_btn: gtk4::Button,
    category_buttons: RefCell<Vec<(ProcessCategory, gtk4::ToggleButton)>>,
    header_buttons: RefCell<Vec<(ProcessSort, gtk4::Button, &'static str)>>,
    row_pool: RefCell<Vec<ProcessRowSlot>>,

    perf_cards: RefCell<Vec<(PerfMetric, gtk4::ToggleButton)>>,
    perf_mini_widgets: RefCell<HashMap<&'static str, (gtk4::DrawingArea, gtk4::Label)>>,
    perf_title: gtk4::Label,
    perf_subtitle: gtk4::Label,
    perf_overall_btn: gtk4::ToggleButton,
    perf_cores_btn: gtk4::ToggleButton,
    perf_mode_row: gtk4::Box,
    perf_main_stack: gtk4::Stack,
    perf_main_chart: gtk4::DrawingArea,
    perf_mem_bar: gtk4::DrawingArea,
    perf_disk_rate_chart: gtk4::DrawingArea,
    perf_cores_grid: gtk4::FlowBox,
    perf_core_areas: RefCell<Vec<gtk4::DrawingArea>>,
    perf_stats: gtk4::FlowBox,
    perf_stat_rows: RefCell<Vec<PerformanceStat>>,
    perf_memory_note: gtk4::Label,

    svc_listbox: gtk4::ListBox,
    svc_feedback: gtk4::Label,
    svc_start_btn: gtk4::Button,
    svc_stop_btn: gtk4::Button,
    svc_restart_btn: gtk4::Button,

    startup_listbox: gtk4::ListBox,
    startup_summary: gtk4::Label,
}

fn new_history() -> VecDeque<f64> {
    VecDeque::from(vec![0.0; HISTORY_POINTS])
}

fn push_history(buf: &mut VecDeque<f64>, val: f64, seed_initial: bool) {
    if seed_initial {
        let len = buf.len();
        if len >= 4 {
            for offset in 0..4 {
                buf[len - 4 + offset] = val;
            }
            return;
        }
    }
    if buf.len() >= HISTORY_POINTS {
        buf.pop_front();
    }
    buf.push_back(val);
}

fn palette_rgb(hex: &str, fallback: (f64, f64, f64)) -> (f64, f64, f64) {
    parse_hex_rgb_f64(hex).unwrap_or(fallback)
}

fn draw_text(
    cr: &cairo::Context,
    text: &str,
    size_pt: f64,
    bold: bool,
    rgba: (f64, f64, f64, f64),
) -> (pango::Layout, f64, f64) {
    let layout = pangocairo::functions::create_layout(cr);
    let mut desc = pango::FontDescription::from_string("Adwaita Sans");
    desc.set_weight(if bold {
        pango::Weight::Bold
    } else {
        pango::Weight::Normal
    });
    desc.set_absolute_size(size_pt * f64::from(pango::SCALE));
    layout.set_font_description(Some(&desc));
    let attrs = pango::AttrList::new();
    attrs.insert(pango::AttrFontFeatures::new("tnum=1"));
    layout.set_attributes(Some(&attrs));
    layout.set_text(text);
    let (ink, logical) = layout.pixel_extents();
    let w = f64::from(logical.width().max(ink.width()));
    let h = f64::from(logical.height().max(ink.height()));
    cr.set_source_rgba(rgba.0, rgba.1, rgba.2, rgba.3);
    (layout, w, h)
}

#[derive(Clone, Copy)]
struct PlotRect {
    x: f64,
    y: f64,
    w: f64,
    h: f64,
}

#[derive(Clone, Copy)]
struct LabelStyle {
    size_pt: f64,
    bold: bool,
    rgba: (f64, f64, f64, f64),
    align_right: bool,
}

struct PerfSeries {
    primary: Vec<f64>,
    secondary: Option<Vec<f64>>,
    max_val: f64,
    accent: (f64, f64, f64),
    secondary_accent: (f64, f64, f64),
}

fn paint_text_at(
    cr: &cairo::Context,
    x: f64,
    y: f64,
    text: &str,
    style: LabelStyle,
) {
    let (layout, w, _h) = draw_text(cr, text, style.size_pt, style.bold, style.rgba);
    let draw_x = if style.align_right { x - w } else { x };
    cr.move_to(draw_x, y);
    pangocairo::functions::show_layout(cr, &layout);
}

fn draw_mini_sparkline(
    cr: &cairo::Context,
    width: f64,
    height: f64,
    samples: &[f64],
    accent: (f64, f64, f64),
    fg: (f64, f64, f64),
    max_val: f64,
) {
    if width <= 4.0 || height <= 4.0 {
        return;
    }
    let pad = 2.0;
    let uw = (width - pad * 2.0).max(1.0);
    let uh = (height - pad * 2.0).max(1.0);

    cr.set_source_rgba(accent.0, accent.1, accent.2, 0.08);
    cr.rectangle(pad, pad, uw, uh);
    let _ = cr.fill();

    cr.set_source_rgba(fg.0, fg.1, fg.2, 0.16);
    cr.set_line_width(1.0);
    cr.rectangle(pad + 0.5, pad + 0.5, (uw - 1.0).max(1.0), (uh - 1.0).max(1.0));
    let _ = cr.stroke();

    let norm: Vec<f64> = match samples.len() {
        0 => vec![0.0, 0.0],
        1 => vec![samples[0], samples[0]],
        _ => samples.to_vec(),
    };
    let denom = (norm.len() - 1) as f64;
    let pts: Vec<(f64, f64)> = norm
        .iter()
        .enumerate()
        .map(|(idx, &v)| {
            let x = pad + uw * (idx as f64 / denom);
            let ratio = (v / max_val.max(1e-6)).clamp(0.0, 1.0);
            let y = pad + uh * (1.0 - ratio);
            (x, y)
        })
        .collect();

    if pts.len() < 2 {
        return;
    }
    cr.new_path();
    cr.move_to(pts[0].0, pts[0].1);
    for &(x, y) in &pts[1..] {
        cr.line_to(x, y);
    }
    cr.line_to(pts[pts.len() - 1].0, pad + uh);
    cr.line_to(pts[0].0, pad + uh);
    cr.close_path();
    cr.set_source_rgba(accent.0, accent.1, accent.2, 0.28);
    let _ = cr.fill();

    cr.new_path();
    cr.move_to(pts[0].0, pts[0].1);
    for &(x, y) in &pts[1..] {
        cr.line_to(x, y);
    }
    cr.set_source_rgba(accent.0, accent.1, accent.2, 0.96);
    cr.set_line_width(1.6);
    let _ = cr.stroke();
}

fn plot_series(
    cr: &cairo::Context,
    rect: PlotRect,
    samples: &[f64],
    max_val: f64,
    accent: (f64, f64, f64),
    dashed: bool,
) {
    let norm: Vec<f64> = match samples.len() {
        0 => vec![0.0, 0.0],
        1 => vec![samples[0], samples[0]],
        _ => samples.to_vec(),
    };
    let denom = (norm.len() - 1) as f64;
    let pts: Vec<(f64, f64)> = norm
        .iter()
        .enumerate()
        .map(|(idx, &v)| {
            let x = rect.x + rect.w * (idx as f64 / denom);
            let ratio = (v / max_val.max(1e-6)).clamp(0.0, 1.0);
            let y = rect.y + rect.h * (1.0 - ratio);
            (x, y)
        })
        .collect();

    if pts.len() < 2 {
        return;
    }

    let _ = cr.save();
    cr.rectangle(rect.x, rect.y, rect.w, rect.h);
    cr.clip();

    // Area fill under curve
    cr.new_path();
    cr.move_to(pts[0].0, pts[0].1);
    for &(x, y) in &pts[1..] {
        cr.line_to(x, y);
    }
    cr.line_to(pts[pts.len() - 1].0, rect.y + rect.h);
    cr.line_to(pts[0].0, rect.y + rect.h);
    cr.close_path();

    let grad = cairo::LinearGradient::new(0.0, rect.y, 0.0, rect.y + rect.h);
    if dashed {
        grad.add_color_stop_rgba(0.0, accent.0, accent.1, accent.2, 0.16);
        grad.add_color_stop_rgba(1.0, accent.0, accent.1, accent.2, 0.02);
    } else {
        grad.add_color_stop_rgba(0.0, accent.0, accent.1, accent.2, 0.36);
        grad.add_color_stop_rgba(1.0, accent.0, accent.1, accent.2, 0.04);
    }
    let _ = cr.set_source(&grad);
    let _ = cr.fill();

    // Line stroke
    cr.new_path();
    cr.move_to(pts[0].0, pts[0].1);
    for &(x, y) in &pts[1..] {
        cr.line_to(x, y);
    }
    if dashed {
        cr.set_dash(&[6.0, 4.0], 0.0);
        cr.set_line_width(1.9);
    } else {
        cr.set_dash(&[], 0.0);
        cr.set_line_width(2.2);
    }
    cr.set_line_join(cairo::LineJoin::Round);
    cr.set_source_rgba(accent.0, accent.1, accent.2, 0.96);
    let _ = cr.stroke();
    cr.set_dash(&[], 0.0);

    // Live rightmost sample marker
    if let Some(&(lx, ly)) = pts.last() {
        cr.set_source_rgba(accent.0, accent.1, accent.2, 1.0);
        cr.arc(lx, ly, if dashed { 2.4 } else { 3.0 }, 0.0, 2.0 * std::f64::consts::PI);
        let _ = cr.fill();
    }

    let _ = cr.restore();
}

fn rate_axis_ticks(max_kib: f64) -> [String; 5] {
    let (divisor, unit) = if max_kib >= 1024.0 {
        (1024.0, "MiB/s")
    } else {
        (1.0, "KiB/s")
    };
    [1.0, 0.75, 0.5, 0.25, 0.0].map(|fraction| {
        let value = (max_kib * fraction / divisor * 10.0).round() / 10.0;
        format!("{value} {unit}")
    })
}

/// Draw the performance time series with labeled value and time axes.
fn draw_labeled_chart(cr: &cairo::Context, width: f64, height: f64, spec: &ChartSpec<'_>) {
    if width <= 40.0 || height <= 40.0 {
        return;
    }

    let pad_left = 4.0;
    let x_axis_gutter = 22.0;
    let ink = (spec.fg.0, spec.fg.1, spec.fg.2, 0.76);
    let y_axis_gutter = spec
        .y_ticks
        .iter()
        .enumerate()
        .map(|(index, text)| draw_text(cr, text, 10.2, index == 0, ink).1)
        .fold(0.0_f64, f64::max)
        + 14.0;
    let plot_w = (width - pad_left - y_axis_gutter).max(40.0);
    let left_w = draw_text(cr, &spec.top_left_caption, 11.0, false, ink).1;
    let right_w = draw_text(cr, &spec.top_right_caption, 11.0, true, ink).1;
    let caption_y = if left_w + right_w + 12.0 > plot_w { 18.0 } else { 2.0 };
    let plot_x = pad_left;
    let plot_y = caption_y + 20.0;
    let plot_h = (height - plot_y - x_axis_gutter).max(40.0);
    let rect = PlotRect {
        x: plot_x,
        y: plot_y,
        w: plot_w,
        h: plot_h,
    };

    // Top captions (left: chart title / metric; right: live value / clock / scale)
    paint_text_at(
        cr,
        plot_x,
        2.0,
        &spec.top_left_caption,
        LabelStyle {
            size_pt: 11.0,
            bold: false,
            rgba: (spec.fg.0, spec.fg.1, spec.fg.2, 0.72),
            align_right: false,
        },
    );
    paint_text_at(
        cr,
        (plot_x + plot_w).max(pad_left + right_w),
        caption_y,
        &spec.top_right_caption,
        LabelStyle {
            size_pt: 11.0,
            bold: true,
            rgba: (spec.fg.0, spec.fg.1, spec.fg.2, 0.92),
            align_right: true,
        },
    );

    // Tinted chart backdrop
    cr.set_source_rgba(spec.accent.0, spec.accent.1, spec.accent.2, 0.045);
    cr.rectangle(plot_x, plot_y, plot_w, plot_h);
    let _ = cr.fill();

    // Subtle interior horizontal & vertical grid lines
    cr.set_line_width(1.0);
    cr.set_source_rgba(spec.accent.0, spec.accent.1, spec.accent.2, 0.14);
    for frac in [0.25, 0.50, 0.75] {
        let y = (plot_y + plot_h * frac).round() + 0.5;
        cr.move_to(plot_x, y);
        cr.line_to(plot_x + plot_w, y);
    }
    for frac in [0.25, 0.50, 0.75] {
        let x = (plot_x + plot_w * frac).round() + 0.5;
        cr.move_to(x, plot_y);
        cr.line_to(x, plot_y + plot_h);
    }
    let _ = cr.stroke();

    // Outer frame border
    cr.set_source_rgba(spec.accent.0, spec.accent.1, spec.accent.2, 0.42);
    cr.rectangle(
        plot_x + 0.5,
        plot_y + 0.5,
        (plot_w - 1.0).max(1.0),
        (plot_h - 1.0).max(1.0),
    );
    let _ = cr.stroke();

    // Series curves
    plot_series(cr, rect, spec.series, spec.max_val, spec.accent, false);
    if let Some(sec) = spec.secondary {
        plot_series(cr, rect, sec, spec.max_val, spec.secondary_accent, true);
    }

    // Y-axis tick numbers along right gutter (top=100%, bottom=0%)
    let label_x = plot_x + plot_w + 8.0;
    let text_color = (spec.fg.0, spec.fg.1, spec.fg.2, 0.76);
    for (idx, tick_lbl) in spec.y_ticks.iter().enumerate() {
        let frac = (idx as f64) * 0.25;
        let (_layout, _tw, th) = draw_text(cr, tick_lbl, 10.2, idx == 0, text_color);
        let y = if idx == 0 {
            plot_y - 2.0
        } else if idx == 4 {
            (plot_y + plot_h - th + 1.0).max(plot_y)
        } else {
            plot_y + plot_h * frac - th * 0.5
        };
        paint_text_at(
            cr,
            label_x,
            y,
            tick_lbl,
            LabelStyle {
                size_pt: 10.2,
                bold: idx == 0,
                rgba: text_color,
                align_right: false,
            },
        );
    }

    // X-axis time markers along bottom gutter
    let history_seconds = (HISTORY_POINTS - 1) as f64 * REFRESH_INTERVAL_MS as f64 / 1000.0;
    let x_label_y = plot_y + plot_h + 5.0;
    for frac in [0.0, 0.25, 0.50, 0.75, 1.0] {
        let label = format!("{:.0}s", history_seconds * (1.0 - frac));
        let (layout, w, _h) = draw_text(cr, &label, 10.2, false, text_color);
        let px = plot_x + plot_w * frac;
        let draw_x = if frac == 0.0 {
            px
        } else if frac == 1.0 {
            px - w
        } else {
            (px - w * 0.5).clamp(plot_x, plot_x + plot_w - w)
        };
        cr.move_to(draw_x, x_label_y);
        pangocairo::functions::show_layout(cr, &layout);
    }

    // Inline dual-series legend pill in top-left of plot area
    if let (Some(p_lbl), Some(s_lbl)) = (spec.primary_label, spec.secondary_label) {
        let lx = plot_x + 10.0;
        let ly = plot_y + 10.0;
        let (_l1, w1, _) = draw_text(cr, p_lbl, 10.2, true, text_color);
        let (_l2, w2, _) = draw_text(cr, s_lbl, 10.2, true, text_color);
        let pill_w = 24.0 + w1 + 26.0 + w2 + 12.0;
        cr.set_source_rgba(0.05, 0.07, 0.11, 0.58);
        cr.rectangle(lx - 4.0, ly - 3.0, pill_w, 18.0);
        let _ = cr.fill();

        // Solid swatch
        cr.set_source_rgba(spec.accent.0, spec.accent.1, spec.accent.2, 1.0);
        cr.set_line_width(2.2);
        cr.move_to(lx + 2.0, ly + 6.0);
        cr.line_to(lx + 16.0, ly + 6.0);
        let _ = cr.stroke();
        paint_text_at(
            cr,
            lx + 21.0,
            ly - 1.0,
            p_lbl,
            LabelStyle {
                size_pt: 10.2,
                bold: true,
                rgba: (spec.fg.0, spec.fg.1, spec.fg.2, 0.92),
                align_right: false,
            },
        );

        let sx = lx + 24.0 + w1 + 10.0;
        cr.set_source_rgba(
            spec.secondary_accent.0,
            spec.secondary_accent.1,
            spec.secondary_accent.2,
            1.0,
        );
        cr.set_dash(&[4.0, 3.0], 0.0);
        cr.move_to(sx, ly + 6.0);
        cr.line_to(sx + 14.0, ly + 6.0);
        let _ = cr.stroke();
        cr.set_dash(&[], 0.0);
        paint_text_at(
            cr,
            sx + 19.0,
            ly - 1.0,
            s_lbl,
            LabelStyle {
                size_pt: 10.2,
                bold: true,
                rgba: (spec.fg.0, spec.fg.1, spec.fg.2, 0.92),
                align_right: false,
            },
        );
    }
}

fn draw_single_core_chart(
    cr: &cairo::Context,
    width: f64,
    height: f64,
    core_idx: usize,
    samples: &[f64],
    accent: (f64, f64, f64),
    fg: (f64, f64, f64),
) {
    if width <= 20.0 || height <= 20.0 {
        return;
    }
    let pad_top = 18.0;
    let pad_x = 4.0;
    let gutter_r = 32.0;
    let plot_w = (width - pad_x - gutter_r).max(20.0);
    let plot_h = (height - pad_top - 4.0).max(20.0);
    let rect = PlotRect {
        x: pad_x,
        y: pad_top,
        w: plot_w,
        h: plot_h,
    };

    let current = samples.last().copied().unwrap_or(0.0);
    paint_text_at(
        cr,
        pad_x,
        1.0,
        &format!("CPU {core_idx}"),
        LabelStyle {
            size_pt: 10.2,
            bold: true,
            rgba: (fg.0, fg.1, fg.2, 0.85),
            align_right: false,
        },
    );
    paint_text_at(
        cr,
        pad_x + plot_w,
        1.0,
        &format!("{current:.0}%"),
        LabelStyle {
            size_pt: 10.2,
            bold: true,
            rgba: (accent.0, accent.1, accent.2, 0.95),
            align_right: true,
        },
    );

    cr.set_source_rgba(accent.0, accent.1, accent.2, 0.045);
    cr.rectangle(pad_x, pad_top, plot_w, plot_h);
    let _ = cr.fill();

    cr.set_line_width(1.0);
    cr.set_source_rgba(accent.0, accent.1, accent.2, 0.14);
    let mid_y = (pad_top + plot_h * 0.5).round() + 0.5;
    cr.move_to(pad_x, mid_y);
    cr.line_to(pad_x + plot_w, mid_y);
    let _ = cr.stroke();

    cr.set_source_rgba(accent.0, accent.1, accent.2, 0.36);
    cr.rectangle(
        pad_x + 0.5,
        pad_top + 0.5,
        (plot_w - 1.0).max(1.0),
        (plot_h - 1.0).max(1.0),
    );
    let _ = cr.stroke();

    plot_series(cr, rect, samples, 100.0, accent, false);

    let tick_col = (fg.0, fg.1, fg.2, 0.65);
    let tick_style = LabelStyle {
        size_pt: 9.0,
        bold: false,
        rgba: tick_col,
        align_right: false,
    };
    paint_text_at(cr, pad_x + plot_w + 4.0, pad_top - 2.0, "100%", tick_style);
    paint_text_at(
        cr,
        pad_x + plot_w + 4.0,
        pad_top + plot_h - 10.0,
        "0%",
        tick_style,
    );
}

fn draw_memory_composition_bar(
    cr: &cairo::Context,
    width: f64,
    height: f64,
    mem: &MemorySnapshot,
    primary: (f64, f64, f64),
    blue: (f64, f64, f64),
    fg: (f64, f64, f64),
) {
    if width <= 40.0 || height <= 20.0 || mem.total_gib <= 0.0 {
        return;
    }
    let in_use_ratio = (mem.used_kb as f64 / mem.total_kb as f64).clamp(0.0, 1.0);

    let pad_x = 4.0;
    let bar_w = (width - pad_x * 2.0).max(40.0);
    let bar_y = 2.0;
    let bar_h = 18.0;

    paint_text_at(
        cr,
        pad_x,
        bar_y,
        "Memory composition",
        LabelStyle {
            size_pt: 10.5,
            bold: true,
            rgba: (fg.0, fg.1, fg.2, 0.80),
            align_right: false,
        },
    );

    let track_y = bar_y + 18.0;
    cr.set_source_rgba(fg.0, fg.1, fg.2, 0.10);
    cr.rectangle(pad_x, track_y, bar_w, bar_h);
    let _ = cr.fill();

    let w_used = bar_w * in_use_ratio;
    cr.set_source_rgba(primary.0, primary.1, primary.2, 0.85);
    cr.rectangle(pad_x, track_y, w_used, bar_h);
    let _ = cr.fill();
    cr.set_source_rgba(blue.0, blue.1, blue.2, 0.38);
    cr.rectangle(pad_x + w_used, track_y, bar_w - w_used, bar_h);
    let _ = cr.fill();

    cr.set_source_rgba(fg.0, fg.1, fg.2, 0.24);
    cr.set_line_width(1.0);
    cr.rectangle(pad_x + 0.5, track_y + 0.5, (bar_w - 1.0).max(1.0), bar_h - 1.0);
    let _ = cr.stroke();

    let legend = [
        (primary, format!("In use {:.2} GiB", mem.used_gib)),
        (blue, format!("Available {:.2} GiB", mem.available_gib)),
    ];
    let mut x = pad_x;
    let mut y = track_y + bar_h + 7.0;
    for (color, text) in legend {
        let (layout, text_width, _) = draw_text(cr, &text, 10.2, false, (fg.0, fg.1, fg.2, 0.80));
        if x > pad_x && x + 13.0 + text_width > width - pad_x {
            x = pad_x;
            y += 14.0;
        }
        cr.set_source_rgb(color.0, color.1, color.2);
        cr.rectangle(x, y + 2.0, 9.0, 9.0);
        let _ = cr.fill();
        cr.set_source_rgba(fg.0, fg.1, fg.2, 0.80);
        cr.move_to(x + 13.0, y);
        pangocairo::functions::show_layout(cr, &layout);
        x += 13.0 + text_width + 16.0;
    }
}

fn build_css(palette: &Palette) -> String {
    let p = palette;
    let heat_rules = (1..=5)
        .map(|tier| {
            format!(
                ".tm-heat-{tier} {{ background-color: {}; }}",
                heatmap_rgba(&p.primary, f64::from(tier) / 5.0)
            )
        })
        .collect::<Vec<_>>()
        .join("\n");

    format!(
        r#"
window.tm-window {{ --tm-px: 1px; background: {bg}; color: {fg}; }}
window.tm-window.native-glass-live {{ background: transparent; }}
.tm-shell {{ background: {bg}; color: {fg}; font-size: calc(13 * var(--tm-px)); }}
window.tm-window.native-glass-live .tm-shell {{ background: transparent; }}
.tm-rail {{ background: alpha({surface}, 0.72); padding: calc(12 * var(--tm-px)) calc(8 * var(--tm-px)); min-width: calc(134 * var(--tm-px)); }}
.tm-brand image {{ -gtk-icon-size: calc(19 * var(--tm-px)); }}
.tm-nav-btn image {{ -gtk-icon-size: calc(16 * var(--tm-px)); }}
.tm-brand-title {{ font-size: calc(15 * var(--tm-px)); font-weight: 700; color: {fg}; }}
.tm-divider {{ background: alpha({fg}, 0.10); }}
.tm-nav-btn {{ background: transparent; border: 1px solid transparent; border-radius: calc(10 * var(--tm-px)); padding: calc(8 * var(--tm-px)) calc(9 * var(--tm-px)); color: {fg}; font-weight: 600; }}
.tm-nav-btn:hover {{ background: alpha({fg}, 0.07); }}
.tm-nav-btn:checked {{ background: alpha({primary}, 0.20); border-color: alpha({primary}, 0.45); color: {fg}; }}
.tm-zoom {{ background: alpha({elevated}, 0.65); border: 1px solid alpha({fg}, 0.14); border-radius: calc(9 * var(--tm-px)); }}
.tm-zoom button {{ background: transparent; background-image: none; box-shadow: none; border: 0; border-radius: calc(8 * var(--tm-px)); min-width: calc(30 * var(--tm-px)); min-height: calc(30 * var(--tm-px)); padding: 0; color: {fg}; }}
.tm-zoom button:focus-visible {{ outline: 1px solid {primary}; outline-offset: -2px; }}
.tm-zoom button:hover {{ background: alpha({primary}, 0.18); }}
.tm-zoom button:disabled {{ color: alpha({fg}, 0.38); }}
.tm-zoom .tm-zoom-percent {{ font-size: calc(12 * var(--tm-px)); font-weight: 700; font-variant-numeric: tabular-nums; }}
.tm-zoom image {{ -gtk-icon-size: calc(14 * var(--tm-px)); }}
.tm-page {{ padding: calc(12 * var(--tm-px)) calc(14 * var(--tm-px)); }}
.tm-page-title {{ font-size: calc(19 * var(--tm-px)); font-weight: 700; color: {fg}; }}
.tm-muted {{ font-size: calc(12 * var(--tm-px)); color: {fg_muted}; }}
.tm-search {{ background: {surface}; color: {fg}; border: 1px solid alpha({fg}, 0.14); border-radius: calc(10 * var(--tm-px)); min-height: calc(28 * var(--tm-px)); }}
.tm-btn {{ background: {surface}; color: {fg}; border: 1px solid alpha({fg}, 0.16); border-radius: calc(9 * var(--tm-px)); padding: calc(5 * var(--tm-px)) calc(12 * var(--tm-px)); font-weight: 600; }}
.tm-btn:hover {{ background: {elevated}; border-color: alpha({primary}, 0.45); }}
.tm-btn:checked {{ background: alpha({primary}, 0.22); border-color: {primary}; }}
.tm-seg-btn {{ background: {surface}; color: {fg_muted}; border: 1px solid alpha({fg}, 0.14); border-radius: calc(8 * var(--tm-px)); padding: calc(4 * var(--tm-px)) calc(10 * var(--tm-px)); font-size: calc(12 * var(--tm-px)); font-weight: 600; }}
.tm-seg-btn:hover {{ color: {fg}; background: {elevated}; }}
.tm-seg-btn:checked {{ background: alpha({primary}, 0.22); color: {fg}; border-color: alpha({primary}, 0.65); }}
.tm-btn-danger {{ background: alpha({red}, 0.16); border-color: alpha({red}, 0.45); color: {fg}; }}
.tm-btn-danger:hover {{ background: alpha({red}, 0.28); border-color: {red}; }}
.tm-btn:disabled {{ color: alpha({fg}, 0.48); background: alpha({surface}, 0.60); border-color: alpha({fg}, 0.10); }}
.tm-col-hdr {{ background: transparent; border: none; border-bottom: 1px solid alpha({fg}, 0.12); border-radius: 0; padding: calc(6 * var(--tm-px)); font-size: calc(12 * var(--tm-px)); font-weight: 700; color: {fg_muted}; }}
.tm-col-hdr:hover {{ color: {fg}; background: alpha({fg}, 0.05); }}
.tm-list {{ background: alpha({surface}, 0.45); border: 1px solid alpha({fg}, 0.10); border-radius: calc(12 * var(--tm-px)); }}
.tm-process-list {{ background: transparent; }}
.tm-process-list image {{ color: {fg_muted}; -gtk-icon-size: calc(16 * var(--tm-px)); }}
.tm-process-name {{ min-width: calc(114 * var(--tm-px)); padding-left: calc(7 * var(--tm-px)); }}
.tm-process-type {{ min-width: calc(73 * var(--tm-px)); }}
.tm-process-status {{ min-width: calc(58 * var(--tm-px)); }}
.tm-process-cpu {{ min-width: calc(68 * var(--tm-px)); }}
.tm-process-memory {{ min-width: calc(94 * var(--tm-px)); }}
.tm-process-threads {{ min-width: calc(50 * var(--tm-px)); }}
.tm-process-pid {{ min-width: calc(50 * var(--tm-px)); }}
.tm-list row {{ padding: 0; border-bottom: 1px solid alpha({fg}, 0.05); }}
.tm-list row:selected {{ background: alpha({primary}, 0.18); }}
.tm-cell {{ padding: calc(5 * var(--tm-px)) calc(6 * var(--tm-px)); font-size: calc(12.5 * var(--tm-px)); color: {fg}; }}
.tm-cell-app {{ padding: calc(5 * var(--tm-px)) calc(6 * var(--tm-px)); font-size: calc(12.5 * var(--tm-px)); font-weight: 600; color: {fg}; }}
.tm-cell-muted {{ padding: calc(5 * var(--tm-px)) calc(6 * var(--tm-px)); font-size: calc(12 * var(--tm-px)); color: {fg_muted}; }}
.tm-cell-num {{ padding: calc(5 * var(--tm-px)) calc(6 * var(--tm-px)); font-size: calc(12.5 * var(--tm-px)); font-variant-numeric: tabular-nums; color: {fg}; }}
.tm-heat-0 {{ background-color: transparent; }}
{heat_rules}
.tm-inspector {{ background: alpha({surface}, 0.65); border: 1px solid alpha({fg}, 0.10); border-radius: calc(10 * var(--tm-px)); padding: calc(6 * var(--tm-px)) calc(12 * var(--tm-px)); font-size: calc(11.5 * var(--tm-px)); color: {fg_muted}; }}
.tm-perf-tiles > flowboxchild {{ padding: 0; }}
.tm-metric-title {{ color: {fg}; font-weight: 700; }}
.tm-mini-chart {{ min-width: calc(48 * var(--tm-px)); min-height: calc(31 * var(--tm-px)); }}
.tm-main-chart {{ min-width: calc(205 * var(--tm-px)); min-height: calc(180 * var(--tm-px)); }}
.tm-memory-bar {{ min-height: calc(76 * var(--tm-px)); }}
.tm-disk-chart {{ min-height: calc(126 * var(--tm-px)); }}
.tm-core-scroll {{ min-height: calc(190 * var(--tm-px)); }}
.tm-core-chart {{ min-width: calc(105 * var(--tm-px)); min-height: calc(80 * var(--tm-px)); }}
.tm-status-row {{ padding: calc(4 * var(--tm-px)) calc(10 * var(--tm-px)); }}
.tm-status-header {{ border-bottom: 1px solid alpha({fg}, 0.12); padding-top: calc(7 * var(--tm-px)); padding-bottom: calc(7 * var(--tm-px)); }}
.tm-status-header label {{ color: {fg_muted}; font-size: calc(12 * var(--tm-px)); font-weight: 700; }}
.tm-status-name {{ min-width: calc(185 * var(--tm-px)); padding: calc(5 * var(--tm-px)) calc(6 * var(--tm-px)); }}
.tm-status-state {{ min-width: calc(82 * var(--tm-px)); padding: calc(2 * var(--tm-px)) calc(9 * var(--tm-px)); }}
.tm-status-source {{ min-width: calc(108 * var(--tm-px)); }}
.tm-status-detail {{ min-width: calc(104 * var(--tm-px)); }}
.tm-status-list {{ background: transparent; }}
.tm-perf-card {{ min-width: calc(124 * var(--tm-px)); background: alpha({surface}, 0.55); border: 1px solid alpha({fg}, 0.10); border-radius: calc(12 * var(--tm-px)); padding: calc(6 * var(--tm-px)) calc(7 * var(--tm-px)); }}
.tm-perf-card:hover {{ background: alpha({elevated}, 0.72); }}
.tm-perf-card:checked {{ background: alpha({primary}, 0.18); border-color: {primary}; }}
.tm-perf-panel {{ background: alpha({surface}, 0.45); border: 1px solid alpha({fg}, 0.10); border-radius: calc(14 * var(--tm-px)); padding: calc(14 * var(--tm-px)) calc(16 * var(--tm-px)); }}
.tm-stat-box {{ min-width: calc(103 * var(--tm-px)); background: alpha({elevated}, 0.45); border: 1px solid alpha({fg}, 0.08); border-radius: calc(10 * var(--tm-px)); padding: calc(7 * var(--tm-px)) calc(9 * var(--tm-px)); }}
.tm-stat-label {{ font-size: calc(11 * var(--tm-px)); color: {fg_muted}; }}
.tm-stat-value {{ font-size: calc(15 * var(--tm-px)); font-weight: 700; color: {fg}; font-variant-numeric: tabular-nums; }}
.tm-status-badge {{ border-radius: 999px; font-size: calc(11 * var(--tm-px)); font-weight: 700; }}
.tm-badge-active {{ background: alpha({primary}, 0.22); color: {fg}; }}
.tm-badge-inactive {{ background: alpha({fg}, 0.10); color: {fg_muted}; }}
.tm-badge-failed {{ background: alpha({red}, 0.25); color: {fg}; }}
"#,
        bg = p.bg,
        surface = p.surface,
        elevated = p.elevated,
        fg = p.fg,
        fg_muted = p.fg_muted,
        primary = p.primary,
        red = p.red,
    )
}

fn resolve_row_icon(row: &ProcessRow, icon_map: &HashMap<String, String>) -> &'static str {
    let lower_name = row.name.to_ascii_lowercase();
    if icon_map.contains_key(&lower_name) {
        return "application-x-executable-symbolic";
    }
    if row.is_app {
        "application-x-executable-symbolic"
    } else {
        "system-run-symbolic"
    }
}

fn configure_process_row_icon(
    img: &gtk4::Image,
    row: &ProcessRow,
    icon_map: &HashMap<String, String>,
) {
    let lower_name = row.name.to_ascii_lowercase();
    if let Some(icon_name) = icon_map.get(&lower_name) {
        img.set_icon_name(Some(icon_name));
        return;
    }
    if let Some(first_token) = row.cmdline.split_whitespace().next()
        && let Some(bin_name) = std::path::Path::new(first_token)
            .file_name()
            .and_then(|s| s.to_str())
        && let Some(icon_name) = icon_map.get(&bin_name.to_ascii_lowercase())
    {
        img.set_icon_name(Some(icon_name));
        return;
    }
    img.set_icon_name(Some(resolve_row_icon(row, icon_map)));
}

impl TaskManagerUi {
    fn set_heatmap_tier(widget: &impl IsA<gtk4::Widget>, tier_cell: &Cell<i8>, new_tier: u8) {
        let new_i = new_tier as i8;
        let prev = tier_cell.get();
        if prev == new_i {
            return;
        }
        if prev >= 0 {
            widget.remove_css_class(&format!("tm-heat-{prev}"));
        }
        widget.add_css_class(&format!("tm-heat-{new_i}"));
        tier_cell.set(new_i);
    }

    fn switch_page(self: &Rc<Self>, page: PageId) {
        self.active_page.set(page);
        for (pid, btn) in self.nav_buttons.borrow().iter() {
            let active = *pid == page;
            if btn.is_active() != active {
                btn.set_active(active);
            }
        }
        let child_name = match page {
            PageId::Processes => "processes",
            PageId::Performance => "performance",
            PageId::Services => "services",
            PageId::Startup => "startup",
        };
        self.main_stack.set_visible_child_name(child_name);
        if page == PageId::Services {
            self.refresh_services();
        } else if page == PageId::Startup {
            self.render_startup_list();
        }
    }

    fn select_perf(self: &Rc<Self>, metric: PerfMetric) {
        self.active_perf.set(metric);
        for (k, btn) in self.perf_cards.borrow().iter() {
            let active = *k == metric;
            if btn.is_active() != active {
                btn.set_active(active);
            }
        }
        self.perf_mode_row.set_visible(metric == PerfMetric::Cpu);
        self.perf_mem_bar.set_visible(metric == PerfMetric::Memory);
        self.perf_disk_rate_chart.set_visible(metric == PerfMetric::Disk);
        if metric == PerfMetric::Cpu && self.logical_view.get() {
            self.perf_main_stack.set_visible_child_name("cores");
        } else {
            self.perf_main_stack.set_visible_child_name("single");
        }
        self.render_performance_details();
    }

    fn reload_theme(&self) {
        let palette = Palette::load_from_path(&self.paths.palette_file);
        register_theme_fonts(
            &palette,
            &self.paths.themes_dir,
            Some(&self.paths.user_themes_dir),
        );
        if let Some(ref provider) = self.css_provider {
            provider.load_from_string(&task_manager_stylesheet(&palette));
        }
        *self.palette.borrow_mut() = palette;
        self.perf_main_chart.queue_draw();
        self.perf_mem_bar.queue_draw();
        self.perf_disk_rate_chart.queue_draw();
        for (area, _) in self.perf_mini_widgets.borrow().values() {
            area.queue_draw();
        }
        for area in self.perf_core_areas.borrow().iter() {
            area.queue_draw();
        }
    }

    fn watch_theme(self: &Rc<Self>) {
        let Some(directory) = self.paths.palette_file.parent() else {
            return;
        };
        let Some(target_name) = self
            .paths
            .palette_file
            .file_name()
            .map(|n| n.to_os_string())
        else {
            return;
        };
        let Ok(monitor) = gio::File::for_path(directory)
            .monitor_directory(gio::FileMonitorFlags::WATCH_MOVES, gio::Cancellable::NONE)
        else {
            return;
        };
        let ui_weak = Rc::downgrade(self);
        monitor.connect_changed(move |_, file, other, event| {
            use gio::FileMonitorEvent;
            let matches = |f: Option<&gio::File>| {
                f.and_then(|g| g.path())
                    .and_then(|p| p.file_name().map(|n| n.to_os_string()))
                    .as_ref()
                    == Some(&target_name)
            };
            if !(matches(Some(file)) || matches(other)) {
                return;
            }
            if !matches!(
                event,
                FileMonitorEvent::ChangesDoneHint
                    | FileMonitorEvent::Created
                    | FileMonitorEvent::Renamed
                    | FileMonitorEvent::MovedIn
                    | FileMonitorEvent::Changed
            ) {
                return;
            }
            let Some(me) = ui_weak.upgrade() else {
                return;
            };
            if let Some(tid) = me.theme_reload_timer.borrow_mut().take() {
                tid.remove();
            }
            let me_weak = Rc::downgrade(&me);
            let tid = glib::timeout_add_local_once(Duration::from_millis(120), move || {
                if let Some(ui) = me_weak.upgrade() {
                    *ui.theme_reload_timer.borrow_mut() = None;
                    ui.reload_theme();
                }
            });
            *me.theme_reload_timer.borrow_mut() = Some(tid);
        });
        *self.theme_monitor.borrow_mut() = Some(monitor);
    }

    fn perf_series(&self, key: PerfMetric) -> PerfSeries {
        let palette = self.palette.borrow();
        let primary = palette_rgb(&palette.primary, (0.54, 0.71, 0.98));
        let blue = palette_rgb(&palette.blue, (0.45, 0.78, 0.96));
        let amber = (0.95, 0.68, 0.25);

        match key {
            PerfMetric::Cpu => PerfSeries {
                primary: self.cpu_history.borrow().iter().copied().collect(),
                secondary: None,
                max_val: 100.0,
                accent: primary,
                secondary_accent: amber,
            },
            PerfMetric::Memory => PerfSeries {
                primary: self.mem_history.borrow().iter().copied().collect(),
                secondary: None,
                max_val: 100.0,
                accent: blue,
                secondary_accent: amber,
            },
            PerfMetric::Disk => PerfSeries {
                primary: self.disk_active_history.borrow().iter().copied().collect(),
                secondary: None,
                max_val: 100.0,
                accent: primary,
                secondary_accent: amber,
            },
            PerfMetric::Network => {
                let rx: Vec<f64> = self.net_rx_history.borrow().iter().copied().collect();
                let tx: Vec<f64> = self.net_tx_history.borrow().iter().copied().collect();
                let peak = rx
                    .iter()
                    .chain(tx.iter())
                    .copied()
                    .fold(0.0_f64, f64::max);
                let ceil = nice_axis_ceil_kib(peak);
                PerfSeries {
                    primary: rx,
                    secondary: Some(tx),
                    max_val: ceil,
                    accent: blue,
                    secondary_accent: amber,
                }
            }
        }
    }

    fn draw_perf_mini(&self, cr: &cairo::Context, w: i32, h: i32, metric: PerfMetric) {
        let s = self.perf_series(metric);
        let fg = palette_rgb(&self.palette.borrow().fg, (0.85, 0.90, 0.96));
        draw_mini_sparkline(cr, f64::from(w), f64::from(h), &s.primary, s.accent, fg, s.max_val);
    }

    fn draw_perf_main(&self, cr: &cairo::Context, w: i32, h: i32) {
        let metric = self.active_perf.get();
        let s = self.perf_series(metric);
        let fg = palette_rgb(&self.palette.borrow().fg, (0.85, 0.90, 0.96));
        let snap_ref = self.latest_snapshot.borrow();

        let (y_ticks, top_left, top_right, prim_lbl, sec_lbl) = match (metric, snap_ref.as_ref()) {
            (PerfMetric::Cpu, Some(b)) => {
                let clk = b
                    .cpu
                    .clock_ghz
                    .map(|g| format!(" · {g:.2} GHz"))
                    .unwrap_or_default();
                (
                    ["100%", "75%", "50%", "25%", "0%"].map(str::to_string),
                    "CPU utilization".to_string(),
                    format!("{:.1}%{clk}", b.cpu.cpu_percent),
                    None,
                    None,
                )
            }
            (PerfMetric::Memory, Some(b)) => {
                let tot = b.memory.total_gib;
                (
                    [
                        format!("{tot:.1} GiB"),
                        format!("{:.1} GiB", tot * 0.75),
                        format!("{:.1} GiB", tot * 0.50),
                        format!("{:.1} GiB", tot * 0.25),
                        "0 GiB".to_string(),
                    ],
                    "Physical memory in use".to_string(),
                    format!(
                        "{:.2} GiB ({:.0}%)",
                        b.memory.used_gib, b.memory.memory_percent
                    ),
                    None,
                    None,
                )
            }
            (PerfMetric::Disk, Some(b)) => (
                ["100%", "75%", "50%", "25%", "0%"].map(str::to_string),
                "Active time (%)".to_string(),
                format!("{:.1}% active", b.disk.active_percent),
                None,
                None,
            ),
            (PerfMetric::Network, Some(b)) => (
                rate_axis_ticks(s.max_val),
                format!("Throughput ({})", b.network.interface),
                format!(
                    "↓ {} · ↑ {}",
                    format_rate_kib(b.network.rx_kib_s),
                    format_rate_kib(b.network.tx_kib_s)
                ),
                Some("Receive ↓"),
                Some("Send ↑"),
            ),
            _ => (
                ["100%", "75%", "50%", "25%", "0%"].map(str::to_string),
                "History".to_string(),
                "Sampling…".to_string(),
                None,
                None,
            ),
        };

        let spec = ChartSpec {
            series: &s.primary,
            secondary: s.secondary.as_deref(),
            accent: s.accent,
            secondary_accent: s.secondary_accent,
            fg,
            max_val: s.max_val,
            y_ticks,
            top_left_caption: top_left,
            top_right_caption: top_right,
            primary_label: prim_lbl,
            secondary_label: sec_lbl,
        };
        let (width, height) = self.zoom.scale_chart(cr, w, h);
        draw_labeled_chart(cr, width, height, &spec);
    }

    fn draw_disk_rate_chart(&self, cr: &cairo::Context, w: i32, h: i32) {
        let read_s: Vec<f64> = self.disk_read_history.borrow().iter().copied().collect();
        let write_s: Vec<f64> = self.disk_write_history.borrow().iter().copied().collect();
        let peak = read_s
            .iter()
            .chain(write_s.iter())
            .copied()
            .fold(0.0_f64, f64::max);
        let max_val = nice_axis_ceil_kib(peak);
        let (primary, fg) = {
            let palette = self.palette.borrow();
            (
                palette_rgb(&palette.primary, (0.54, 0.71, 0.98)),
                palette_rgb(&palette.fg, (0.85, 0.90, 0.96)),
            )
        };
        let amber = (0.95, 0.68, 0.25);

        let top_right = self
            .latest_snapshot
            .borrow()
            .as_ref()
            .map(|b| {
                format!(
                    "Read {} · Write {}",
                    format_rate_kib(b.disk.read_kib_s), format_rate_kib(b.disk.write_kib_s)
                )
            })
            .unwrap_or_else(|| "0 MiB/s".to_string());

        let spec = ChartSpec {
            series: &read_s,
            secondary: Some(&write_s),
            accent: primary,
            secondary_accent: amber,
            fg,
            max_val,
            y_ticks: rate_axis_ticks(max_val),
            top_left_caption: "Disk transfer rate".to_string(),
            top_right_caption: top_right,
            primary_label: Some("Read"),
            secondary_label: Some("Write"),
        };
        let (width, height) = self.zoom.scale_chart(cr, w, h);
        draw_labeled_chart(cr, width, height, &spec);
    }

    fn sync_core_grid(self: &Rc<Self>, per_core: &[f64], seed_initial: bool) {
        {
            let mut histories = self.core_histories.borrow_mut();
            while histories.len() < per_core.len() {
                histories.push(new_history());
            }
            for (idx, &val) in per_core.iter().enumerate() {
                push_history(&mut histories[idx], val, seed_initial);
            }
        }

        let need_rebuild = self.perf_core_areas.borrow().len() != per_core.len();
        if need_rebuild {
            while let Some(child) = self.perf_cores_grid.first_child() {
                self.perf_cores_grid.remove(&child);
            }
            let mut areas = Vec::with_capacity(per_core.len());
            for idx in 0..per_core.len() {
                let area = gtk4::DrawingArea::new();
                area.add_css_class("tm-core-chart");
                area.set_hexpand(true);
                let ui = Rc::clone(self);
                area.set_draw_func(move |_w, cr, width, height| {
                    ui.draw_single_core(cr, width, height, idx);
                });
                self.perf_cores_grid.append(&area);
                areas.push(area);
            }
            *self.perf_core_areas.borrow_mut() = areas;
        }

        for area in self.perf_core_areas.borrow().iter() {
            area.queue_draw();
        }
    }

    fn draw_single_core(&self, cr: &cairo::Context, w: i32, h: i32, idx: usize) {
        let histories = self.core_histories.borrow();
        let vals: Vec<f64> = histories
            .get(idx)
            .map(|d| d.iter().copied().collect())
            .unwrap_or_else(|| vec![0.0, 0.0]);
        let (accent, fg) = {
            let palette = self.palette.borrow();
            (
                palette_rgb(&palette.primary, (0.54, 0.71, 0.98)),
                palette_rgb(&palette.fg, (0.85, 0.90, 0.96)),
            )
        };
        let (width, height) = self.zoom.scale_chart(cr, w, h);
        draw_single_core_chart(cr, width, height, idx, &vals, accent, fg);
    }

    fn update_sort_headers(&self) {
        let sort_by = self.sort_by.get();
        let arrow = if self.sort_desc.get() { "▾" } else { "▴" };
        for (col_id, btn, base_label) in self.header_buttons.borrow().iter() {
            if let Some(lbl) = btn.child().and_then(|c| c.downcast::<gtk4::Label>().ok()) {
                if *col_id == sort_by {
                    lbl.set_text(&format!("{base_label} {arrow}"));
                } else {
                    lbl.set_text(base_label);
                }
            }
        }
    }

    fn render_process_table(&self) {
        self.update_sort_headers();
        let query = self.process_query.borrow().clone();
        let rows = filter_and_sort_processes(
            &self.latest_rows.borrow(),
            &query,
            self.category_filter.get(),
            self.sort_by.get(),
            self.sort_desc.get(),
        );
        let visible_len = rows.len().min(MAX_VISIBLE_ROWS);
        let mut selected_slot_row: Option<gtk4::ListBoxRow> = None;
        let selected_pid = self.selected_pid.get();

        for (idx, slot) in self.row_pool.borrow().iter().enumerate() {
            if idx >= visible_len {
                slot.pid.set(None);
                slot.row.set_visible(false);
                continue;
            }
            let item = &rows[idx];
            slot.pid.set(Some(item.pid));
            configure_process_row_icon(&slot.icon, item, &self.icon_map);
            slot.name.set_text(&item.name);
            if item.is_app {
                slot.name.remove_css_class("tm-cell");
                slot.name.add_css_class("tm-cell-app");
                slot.kind.set_text("App");
            } else {
                slot.name.remove_css_class("tm-cell-app");
                slot.name.add_css_class("tm-cell");
                slot.kind.set_text("Background");
            }
            slot.status.set_text(&item.state_label);
            slot.cpu.set_text(&format!("{:.1}%", item.cpu_percent));
            let mem_txt = if item.memory_mib >= 1024.0 {
                format!("{:.2} GiB", item.memory_mib / 1024.0)
            } else {
                format!("{:.0} MiB", item.memory_mib)
            };
            slot.mem.set_text(&mem_txt);
            slot.threads.set_text(&item.threads.to_string());
            slot.pid_lbl.set_text(&item.pid.to_string());

            Self::set_heatmap_tier(&slot.cpu, &slot.cpu_tier, heatmap_tier(item.cpu_percent / 100.0));
            Self::set_heatmap_tier(
                &slot.mem,
                &slot.mem_tier,
                heatmap_tier(item.memory_percent / 100.0),
            );
            slot.row.set_visible(true);
            if selected_pid == Some(item.pid) {
                selected_slot_row = Some(slot.row.clone());
            }
        }

        if let Some(target_row) = selected_slot_row {
            if self.proc_listbox.selected_row().as_ref() != Some(&target_row) {
                self.proc_listbox.select_row(Some(&target_row));
            }
        } else if selected_pid.is_some() {
            self.proc_listbox.unselect_all();
        }
    }

    fn render_performance_details(self: &Rc<Self>) {
        let snap_guard = self.latest_snapshot.borrow();
        let Some(snap) = snap_guard.as_ref() else {
            return;
        };
        let cpu = &snap.cpu;
        let mem = &snap.memory;
        let disk = &snap.disk;
        let net = &snap.network;

        {
            let minis = self.perf_mini_widgets.borrow();
            if let Some((area, lbl)) = minis.get("cpu") {
                let clk = cpu
                    .clock_ghz
                    .map(|g| format!(" · {g:.2} GHz"))
                    .unwrap_or_default();
                lbl.set_text(&format!("{:.0}%{clk}", cpu.cpu_percent));
                area.queue_draw();
            }
            if let Some((area, lbl)) = minis.get("memory") {
                lbl.set_text(&format!(
                    "{:.1}/{:.1} GiB ({:.0}%)",
                    mem.used_gib, mem.total_gib, mem.memory_percent
                ));
                area.queue_draw();
            }
            if let Some((area, lbl)) = minis.get("disk") {
                lbl.set_text(&format!("{:.0}% active", disk.active_percent));
                area.queue_draw();
            }
            if let Some((area, lbl)) = minis.get("network") {
                lbl.set_text(&format!(
                    "↓ {} · ↑ {}",
                    format_rate_kib(net.rx_kib_s),
                    format_rate_kib(net.tx_kib_s)
                ));
                area.queue_draw();
            }
        }

        let metric = self.active_perf.get();
        let (title_txt, sub_txt) = match metric {
            PerfMetric::Cpu => ("CPU", cpu.model_name.clone()),
            PerfMetric::Memory => ("Memory", format!("{:.1} GiB RAM", mem.total_gib)),
            PerfMetric::Disk => (
                "Disk",
                if disk.devices.is_empty() {
                    "Storage".to_string()
                } else {
                    disk.devices.join(", ")
                },
            ),
            PerfMetric::Network => (
                "Network",
                match &net.ipv4 {
                    Some(ip) => format!("{} · {ip}", net.interface),
                    None => net.interface.clone(),
                },
            ),
        };
        self.perf_title.set_text(title_txt);
        self.perf_subtitle.set_text(&sub_txt);

        if metric == PerfMetric::Cpu && self.logical_view.get() {
            // Core areas updated inside sync_core_grid in apply_telemetry
        } else {
            self.perf_main_chart.queue_draw();
            if metric == PerfMetric::Memory {
                self.perf_mem_bar.queue_draw();
            } else if metric == PerfMetric::Disk {
                self.perf_disk_rate_chart.queue_draw();
            }
        }

        self.perf_memory_note.set_visible(metric == PerfMetric::Memory);
        if metric == PerfMetric::Memory {
            self.perf_memory_note.set_text(match mem.overcommit_policy {
                Some(OvercommitPolicy::Heuristic) => {
                    "Linux may allow virtual memory commitments above the limit. Commitments include memory apps have reserved."
                }
                Some(OvercommitPolicy::Always) => {
                    "Linux allows memory commitments above the limit."
                }
                Some(OvercommitPolicy::Strict) => {
                    "Linux is configured to enforce the commit limit for new allocations."
                }
                None => "Linux enforces the commit limit when strict overcommit accounting is enabled.",
            });
        }

        let stats: Vec<(&str, String)> = match metric {
            PerfMetric::Cpu => {
                let temp_str = cpu
                    .temperature_c
                    .map(|t| format!("{t:.0} °C"))
                    .unwrap_or_else(|| "—".to_string());
                let spd_str = cpu
                    .clock_ghz
                    .map(|g| format!("{g:.2} GHz"))
                    .unwrap_or_else(|| "—".to_string());
                let base_str = cpu
                    .base_ghz
                    .map(|g| format!("{g:.2} GHz"))
                    .unwrap_or_else(|| "—".to_string());
                vec![
                    ("Utilization", format!("{:.1}%", cpu.cpu_percent)),
                    ("Speed", spd_str),
                    ("Base / Max speed", base_str),
                    ("Temperature", temp_str),
                    ("Processes", self.latest_rows.borrow().len().to_string()),
                    ("Threads (run/total)", cpu.running_threads.clone()),
                    (
                        "Handles / Open FDs",
                        cpu.open_files.clone().unwrap_or_else(|| "—".to_string()),
                    ),
                    ("Up time", cpu.uptime_text.clone()),
                    ("Logical processors", cpu.core_count.to_string()),
                    (
                        "Cache",
                        cpu.cache_size.clone().unwrap_or_else(|| "—".to_string()),
                    ),
                    (
                        "Virtualization",
                        cpu.virtualization.clone().unwrap_or_else(|| "—".to_string()),
                    ),
                    ("Load average", cpu.load.join(" · ")),
                ]
            }
            PerfMetric::Memory => {
                let mut memory_stats = vec![
                    (
                        "In use",
                        format!("{:.2} GiB ({:.0}%)", mem.used_gib, mem.memory_percent),
                    ),
                    ("Available", format!("{:.2} GiB", mem.available_gib)),
                    ("Cached", format!("{:.2} GiB", mem.cached_gib)),
                    ("Buffers", format!("{:.2} GiB", mem.buffers_gib)),
                    ("Free (unallocated)", format!("{:.2} GiB", mem.free_gib)),
                    ("Dirty pages", format!("{:.1} MiB", mem.dirty_mib)),
                    ("Committed virtual memory", format!("{:.2} GiB", mem.committed_gib)),
                    ("Commit limit", format!("{:.2} GiB", mem.commit_limit_gib)),
                ];
                if mem.swap_percent.is_some() {
                    memory_stats.extend([
                        ("Swap used", format!("{:.2} GiB", mem.swap_used_gib)),
                        ("Swap capacity", format!("{:.2} GiB", mem.swap_total_gib)),
                    ]);
                } else {
                    memory_stats.push(("Swap", "None".to_string()));
                }
                memory_stats
            }
            PerfMetric::Disk => {
                vec![
                    ("Active time", format!("{:.1}%", disk.active_percent)),
                    ("Read speed", format_rate_kib(disk.read_kib_s)),
                    ("Write speed", format_rate_kib(disk.write_kib_s)),
                    ("Capacity", format!("{:.1} GiB", disk.total_gib)),
                    (
                        "Used space",
                        format!("{:.1} GiB ({:.0}%)", disk.used_gib, disk.used_percent),
                    ),
                    ("Free space", format!("{:.1} GiB", disk.free_gib)),
                    (
                        "Physical disks",
                        if disk.devices.is_empty() {
                            "—".to_string()
                        } else {
                            disk.devices.join(", ")
                        },
                    ),
                ]
            }
            PerfMetric::Network => {
                vec![
                    ("Interface", net.interface.clone()),
                    (
                        "IPv4 address",
                        net.ipv4.clone().unwrap_or_else(|| "—".to_string()),
                    ),
                    (
                        "Receive",
                        format!("{} ({:.2} Mbps)", format_rate_kib(net.rx_kib_s), net.rx_mbps),
                    ),
                    (
                        "Send",
                        format!("{} ({:.2} Mbps)", format_rate_kib(net.tx_kib_s), net.tx_mbps),
                    ),
                    ("Total received", format!("{:.2} GiB", net.total_rx_gib)),
                    ("Total sent", format!("{:.2} GiB", net.total_tx_gib)),
                    ("Active adapters", net.interfaces.len().to_string()),
                ]
            }
        };

        let mut rows = self.perf_stat_rows.borrow_mut();
        while rows.len() > stats.len() {
            if let Some(row) = rows.pop() {
                self.perf_stats.remove(&row.tile);
            }
        }
        while rows.len() < stats.len() {
            let content = gtk4::Box::new(gtk4::Orientation::Vertical, 2);
            content.add_css_class("tm-stat-box");
            let name = stat_label("tm-stat-label");
            let value = stat_label("tm-stat-value");
            content.append(&name);
            content.append(&value);
            let tile = gtk4::FlowBoxChild::new();
            tile.set_focusable(false);
            tile.set_child(Some(&content));
            self.perf_stats.append(&tile);
            rows.push(PerformanceStat { tile, name, value });
        }
        for (row, (name, value)) in rows.iter().zip(stats) {
            row.name.set_text(name);
            row.value.set_text(&value);
        }
    }

    fn apply_telemetry(self: &Rc<Self>, batch: TelemetryBatch) {
        self.refreshing.set(false);
        let seed = batch.seeded;

        push_history(&mut self.cpu_history.borrow_mut(), batch.cpu.cpu_percent, seed);
        push_history(
            &mut self.mem_history.borrow_mut(),
            batch.memory.memory_percent,
            seed,
        );
        push_history(
            &mut self.disk_active_history.borrow_mut(),
            batch.disk.active_percent,
            seed,
        );
        push_history(
            &mut self.disk_read_history.borrow_mut(),
            batch.disk.read_kib_s,
            seed,
        );
        push_history(
            &mut self.disk_write_history.borrow_mut(),
            batch.disk.write_kib_s,
            seed,
        );
        push_history(
            &mut self.net_rx_history.borrow_mut(),
            batch.network.rx_kib_s,
            seed,
        );
        push_history(
            &mut self.net_tx_history.borrow_mut(),
            batch.network.tx_kib_s,
            seed,
        );
        self.sync_core_grid(&batch.cpu.per_core, seed);

        self.proc_summary.set_text(&format!(
            "{} processes · CPU {:.1}% · Memory {:.1}/{:.1} GiB",
            batch.rows.len(),
            batch.cpu.cpu_percent,
            batch.memory.used_gib,
            batch.memory.total_gib
        ));

        *self.prev_cpu.borrow_mut() = Some(batch.cpu.clone());
        *self.prev_disk.borrow_mut() = Some(batch.disk.clone());
        *self.prev_net.borrow_mut() = Some(batch.network.clone());
        *self.prev_proc_ticks.borrow_mut() = batch.ticks.clone();
        *self.latest_rows.borrow_mut() = batch.rows.clone();
        *self.latest_snapshot.borrow_mut() = Some(batch);

        self.render_process_table();
        self.render_performance_details();
    }

    fn trigger_refresh(self: &Rc<Self>, initial_double_sample: bool) {
        if self.refreshing.get() {
            return;
        }
        self.refreshing.set(true);

        let prev_cpu = self.prev_cpu.borrow().clone();
        let prev_disk = self.prev_disk.borrow().clone();
        let prev_net = self.prev_net.borrow().clone();
        let prev_ticks = self.prev_proc_ticks.borrow().clone();
        let ui = Rc::clone(self);

        spawn_control(
            move || -> Result<TelemetryBatch, String> {
                let proc_root = std::path::Path::new("/proc");
                let sys_root = std::path::Path::new("/sys");
                let mounts = ["/", "/home"];

                if initial_double_sample && prev_cpu.is_none() {
                    let c0 = read_cpu_snapshot(None, proc_root, sys_root);
                    let m0 = read_memory_snapshot(proc_root);
                    let d0 = read_disk_snapshot(None, proc_root, &mounts);
                    let n0 = read_network_snapshot(None, proc_root);
                    let (_, t0) =
                        read_process_table(&HashMap::new(), None, None, m0.total_kb, proc_root);
                    std::thread::sleep(Duration::from_millis(80));
                    let cpu = read_cpu_snapshot(Some(&c0), proc_root, sys_root);
                    let memory = read_memory_snapshot(proc_root);
                    let disk = read_disk_snapshot(Some(&d0), proc_root, &mounts);
                    let network = read_network_snapshot(Some(&n0), proc_root);
                    let (rows, ticks) = read_process_table(
                        &t0,
                        Some(c0.total_jiffies),
                        Some(cpu.total_jiffies),
                        memory.total_kb,
                        proc_root,
                    );
                    return Ok(TelemetryBatch {
                        cpu,
                        memory,
                        disk,
                        network,
                        rows,
                        ticks,
                        seeded: true,
                    });
                }

                let cpu = read_cpu_snapshot(prev_cpu.as_ref(), proc_root, sys_root);
                let memory = read_memory_snapshot(proc_root);
                let disk = read_disk_snapshot(prev_disk.as_ref(), proc_root, &mounts);
                let network = read_network_snapshot(prev_net.as_ref(), proc_root);
                let prev_jiffies = prev_cpu.as_ref().map(|c| c.total_jiffies);
                let (rows, ticks) = read_process_table(
                    &prev_ticks,
                    prev_jiffies,
                    Some(cpu.total_jiffies),
                    memory.total_kb,
                    proc_root,
                );
                Ok(TelemetryBatch {
                    cpu,
                    memory,
                    disk,
                    network,
                    rows,
                    ticks,
                    seeded: false,
                })
            },
            move |res| {
                if let Ok(batch) = res {
                    ui.apply_telemetry(batch);
                } else {
                    ui.refreshing.set(false);
                }
            },
        );
    }

    fn refresh_services(self: &Rc<Self>) {
        let ui = Rc::clone(self);
        spawn_control(list_user_services, move |res| match res {
            Ok(list) => {
                ui.svc_feedback.set_text("");
                ui.svc_feedback.set_visible(false);
                *ui.latest_services.borrow_mut() = list;
                ui.render_services();
            }
            Err(err) => {
                ui.svc_feedback.set_text(&err);
                ui.svc_feedback.set_visible(true);
            }
        });
    }

    fn render_services(self: &Rc<Self>) {
        let selected_unit = self.selected_unit.borrow().clone();
        while let Some(child) = self.svc_listbox.first_child() {
            self.svc_listbox.remove(&child);
        }
        let needle = self.service_query.borrow().trim().to_ascii_lowercase();

        for svc in self.latest_services.borrow().iter() {
            if !needle.is_empty()
                && !svc.unit.to_ascii_lowercase().contains(&needle)
                && !svc.description.to_ascii_lowercase().contains(&needle)
            {
                continue;
            }
            let row_box = status_row();
            let unit = status_column(&svc.unit, "tm-status-name");
            unit.add_css_class("tm-cell");
            unit.set_tooltip_text(Some(&svc.unit));
            row_box.append(&unit);

            let mut active = svc.active.clone();
            if let Some(first) = active.get_mut(..1) {
                first.make_ascii_uppercase();
            }
            let badge = status_badge(&active, match svc.active.as_str() {
                "active" => "tm-badge-active",
                "failed" => "tm-badge-failed",
                _ => "tm-badge-inactive",
            });
            badge.set_tooltip_text(Some(&format!("{active} ({})", svc.sub)));
            badge.update_property(&[gtk4::accessible::Property::Description(&svc.sub)]);
            row_box.append(&badge);

            let desc = status_detail(&svc.description);
            desc.set_tooltip_text(Some(&svc.description));
            row_box.append(&desc);

            let row = gtk4::ListBoxRow::new();
            row.set_widget_name(&svc.unit);
            row.set_child(Some(&row_box));
            self.svc_listbox.append(&row);
            if selected_unit.as_deref() == Some(svc.unit.as_str()) {
                self.svc_listbox.select_row(Some(&row));
            }
        }
    }

    fn run_service_action(self: &Rc<Self>, action: &'static str) {
        let Some(unit) = self.selected_unit.borrow().clone() else {
            return;
        };
        let ui = Rc::clone(self);
        spawn_control(
            move || control_user_service(&unit, action),
            move |res| {
                let msg = match res {
                    Ok(m) | Err(m) => m,
                };
                ui.svc_feedback.set_text(&msg);
                ui.svc_feedback.set_visible(!msg.is_empty());
                ui.refresh_services();
            },
        );
    }

    fn render_startup_list(self: &Rc<Self>) {
        let entries = list_startup_entries(
            &self.paths.home_dir,
            &[
                self.paths.home_dir.join(".config/hypr/hyprland.lua"),
                self.paths.repo_root.join("hypr/.config/hypr/hyprland.lua"),
            ],
        );
        let enabled_count = entries.iter().filter(|e| e.enabled).count();
        self.startup_summary.set_text(&format!(
            "{} startup entries ({enabled_count} enabled)",
            entries.len()
        ));
        *self.latest_startup.borrow_mut() = entries;
        self.filter_startup_list();
    }

    fn filter_startup_list(&self) {
        while let Some(child) = self.startup_listbox.first_child() {
            self.startup_listbox.remove(&child);
        }
        let needle = self.startup_query.borrow().trim().to_ascii_lowercase();
        for item in self.latest_startup.borrow().iter() {
            if !needle.is_empty()
                && !item.name.to_ascii_lowercase().contains(&needle)
                && !item.command.to_ascii_lowercase().contains(&needle)
                && !item.source.to_ascii_lowercase().contains(&needle)
            {
                continue;
            }
            let row_box = status_row();
            let name = status_column(&item.name, "tm-status-name");
            name.add_css_class("tm-cell-app");
            name.set_tooltip_text(Some(&item.name));
            row_box.append(&name);

            let (text, tone) = if item.enabled {
                ("Enabled", "tm-badge-active")
            } else {
                ("Disabled", "tm-badge-inactive")
            };
            row_box.append(&status_badge(text, tone));

            let source = status_column(&item.source, "tm-status-source");
            source.add_css_class("tm-muted");
            source.set_tooltip_text(Some(&item.source));
            row_box.append(&source);

            let command = status_detail(&item.command);
            command.set_selectable(true);
            command.set_tooltip_text(Some(&item.command));
            row_box.append(&command);

            let row = gtk4::ListBoxRow::new();
            row.set_child(Some(&row_box));
            self.startup_listbox.append(&row);
        }
    }
}

fn status_row() -> gtk4::Box {
    let row = gtk4::Box::new(gtk4::Orientation::Horizontal, 10);
    row.add_css_class("tm-status-row");
    row
}

fn status_column(text: &str, class: &str) -> gtk4::Label {
    let label = gtk4::Label::new(Some(text));
    label.add_css_class(class);
    label.set_xalign(if class == "tm-status-state" { 0.5 } else { 0.0 });
    label.set_ellipsize(gtk4::pango::EllipsizeMode::End);
    // CSS gives each column the same width, including after a zoom change.
    label.set_max_width_chars(1);
    label
}

fn status_detail(text: &str) -> gtk4::Label {
    let label = gtk4::Label::new(Some(text));
    label.add_css_class("tm-muted");
    label.add_css_class("tm-status-detail");
    label.set_xalign(0.0);
    label.set_ellipsize(gtk4::pango::EllipsizeMode::End);
    label.set_hexpand(true);
    label
}

fn status_badge(text: &str, class: &str) -> gtk4::Label {
    let badge = status_column(text, "tm-status-state");
    badge.add_css_class("tm-status-badge");
    badge.add_css_class(class);
    badge.set_valign(gtk4::Align::Center);
    badge
}

fn status_table(
    list: &gtk4::ListBox,
    name: &str,
    source: Option<&str>,
    detail: &str,
) -> gtk4::ScrolledWindow {
    let frame = gtk4::Box::new(gtk4::Orientation::Vertical, 0);
    frame.add_css_class("tm-list");
    frame.set_vexpand(true);
    let header = status_row();
    header.add_css_class("tm-status-header");
    header.append(&status_column(name, "tm-status-name"));
    header.append(&status_column("Status", "tm-status-state"));
    if let Some(source) = source {
        header.append(&status_column(source, "tm-status-source"));
    }
    header.append(&status_detail(detail));
    frame.append(&header);
    list.add_css_class("tm-status-list");
    let scroll = gtk4::ScrolledWindow::new();
    scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
    scroll.set_vexpand(true);
    scroll.set_child(Some(list));
    frame.append(&scroll);
    scroll_table_horizontally(&frame)
}

fn scroll_table_horizontally(table: &gtk4::Box) -> gtk4::ScrolledWindow {
    let scroll = gtk4::ScrolledWindow::new();
    scroll.set_vexpand(true);
    scroll.set_policy(gtk4::PolicyType::Automatic, gtk4::PolicyType::Never);
    scroll.set_child(Some(table));
    scroll
}

fn stat_label(class: &str) -> gtk4::Label {
    let label = gtk4::Label::new(None);
    label.set_xalign(0.0);
    label.set_wrap(true);
    label.set_wrap_mode(gtk4::pango::WrapMode::WordChar);
    label.add_css_class(class);
    label
}

fn performance_tiles() -> gtk4::FlowBox {
    let tiles = gtk4::FlowBox::new();
    tiles.add_css_class("tm-perf-tiles");
    tiles.set_selection_mode(gtk4::SelectionMode::None);
    tiles.set_homogeneous(true);
    tiles.set_min_children_per_line(2);
    tiles.set_max_children_per_line(4);
    tiles.set_column_spacing(8);
    tiles.set_row_spacing(8);
    tiles
}

fn task_manager_stylesheet(palette: &Palette) -> String {
    format!(
        "{}{}{}",
        include_str!("../config/scroll_edges.css"),
        build_css(palette),
        zoom::css_rules(),
    )
}

fn build_ui(app: &gtk4::Application) -> gtk4::ApplicationWindow {
    let paths = RepoPaths::resolve();
    let palette = Palette::load_from_path(&paths.palette_file);
    let prefs = ShellPreferences::read_or_default(&paths.preferences_file);
    let icon_map = scan_desktop_icon_map(&paths.home_dir);

    let css_provider = gdk4::Display::default().map(|display| {
        register_icon_search_path(&display, &paths.assets_icons_dir);
        register_theme_fonts(&palette, &paths.themes_dir, Some(&paths.user_themes_dir));
        let provider = gtk4::CssProvider::new();
        provider.load_from_string(&task_manager_stylesheet(&palette));
        gtk4::style_context_add_provider_for_display(
            &display,
            &provider,
            gtk4::STYLE_PROVIDER_PRIORITY_APPLICATION,
        );
        provider
    });

    let window = gtk4::ApplicationWindow::builder()
        .application(app)
        .title("Task Manager")
        .default_width(1080)
        .default_height(700)
        .build();
    window.set_icon_name(Some("utilities-system-monitor-symbolic"));
    window.add_css_class("tm-window");

    let material = MaterialClient::new(paths.native_material_build_dir.clone());
    if prefs.style == "glass" && prefs.translucent {
        material.attach(
            &window,
            &prefs.style,
            prefs.translucent,
            MaterialParams::shell_popup(),
            None,
        );
    }

    let shell = gtk4::Box::new(gtk4::Orientation::Horizontal, 0);
    shell.add_css_class("tm-shell");
    window.set_child(Some(&shell));

    // Left Navigation Rail
    let rail = gtk4::Box::new(gtk4::Orientation::Vertical, 5);
    rail.add_css_class("tm-rail");
    rail.set_hexpand(false);

    let brand = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
    brand.add_css_class("tm-brand");
    brand.set_margin_bottom(6);
    let brand_icon = gtk4::Image::from_icon_name("utilities-system-monitor-symbolic");
    brand.append(&brand_icon);
    let brand_title = gtk4::Label::new(Some("Task Manager"));
    brand_title.add_css_class("tm-brand-title");
    brand.append(&brand_title);
    rail.append(&brand);

    let mut nav_buttons = Vec::new();
    for (pid, label, icon_name) in [
        (PageId::Processes, "Processes", "view-list-symbolic"),
        (PageId::Performance, "Performance", "utilities-system-monitor-symbolic"),
        (PageId::Services, "Services", "system-run-symbolic"),
        (
            PageId::Startup,
            "Startup apps",
            "media-playback-start-symbolic",
        ),
    ] {
        let btn = gtk4::ToggleButton::new();
        btn.add_css_class("tm-nav-btn");
        let row = gtk4::Box::new(gtk4::Orientation::Horizontal, 10);
        row.append(&gtk4::Image::from_icon_name(icon_name));
        let lbl = gtk4::Label::new(Some(label));
        lbl.set_xalign(0.0);
        row.append(&lbl);
        btn.set_child(Some(&row));
        rail.append(&btn);
        nav_buttons.push((pid, btn));
    }

    let zoom = Zoom::install(&window, &rail);

    shell.append(&rail);
    let div = gtk4::Separator::new(gtk4::Orientation::Vertical);
    div.add_css_class("tm-divider");
    shell.append(&div);

    let main_stack = gtk4::Stack::new();
    main_stack.set_transition_type(gtk4::StackTransitionType::Crossfade);
    main_stack.set_transition_duration(140);
    main_stack.set_hhomogeneous(false);
    main_stack.set_vhomogeneous(false);
    main_stack.set_hexpand(true);
    main_stack.set_vexpand(true);
    shell.append(&main_stack);

    // Processes Page
    let proc_page = gtk4::Box::new(gtk4::Orientation::Vertical, 10);
    proc_page.add_css_class("tm-page");

    let proc_top = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
    let proc_title_box = gtk4::Box::new(gtk4::Orientation::Vertical, 2);
    proc_title_box.set_hexpand(true);
    let pt_lbl = gtk4::Label::new(Some("Processes"));
    pt_lbl.set_xalign(0.0);
    pt_lbl.add_css_class("tm-page-title");
    let proc_summary = gtk4::Label::new(Some("Sampling system processes…"));
    proc_summary.set_xalign(0.0);
    proc_summary.set_ellipsize(gtk4::pango::EllipsizeMode::End);
    proc_summary.add_css_class("tm-muted");
    proc_title_box.append(&pt_lbl);
    proc_title_box.append(&proc_summary);
    proc_top.append(&proc_title_box);

    let proc_filters = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
    let seg_box = gtk4::Box::new(gtk4::Orientation::Horizontal, 4);
    let mut category_buttons = Vec::new();
    for (cat, lbl) in [
        (ProcessCategory::All, "All"),
        (ProcessCategory::Apps, "Apps"),
        (ProcessCategory::Background, "Background"),
    ] {
        let btn = gtk4::ToggleButton::with_label(lbl);
        btn.add_css_class("tm-seg-btn");
        if cat == ProcessCategory::All {
            btn.set_active(true);
        }
        seg_box.append(&btn);
        category_buttons.push((cat, btn));
    }
    proc_filters.append(&seg_box);

    let proc_search = gtk4::SearchEntry::new();
    proc_search.add_css_class("tm-search");
    proc_search.set_placeholder_text(Some("Filter by name, PID, or command…"));
    proc_search.set_hexpand(true);
    proc_filters.append(&proc_search);

    let pause_btn = gtk4::ToggleButton::with_label("Pause");
    pause_btn.add_css_class("tm-btn");
    proc_top.append(&pause_btn);

    let end_task_btn = gtk4::Button::with_label("End task");
    end_task_btn.add_css_class("tm-btn");
    end_task_btn.set_sensitive(false);

    let kill_task_btn = gtk4::Button::with_label("Force kill");
    kill_task_btn.add_css_class("tm-btn");
    kill_task_btn.add_css_class("tm-btn-danger");
    kill_task_btn.set_sensitive(false);
    proc_page.append(&proc_top);
    proc_page.append(&proc_filters);

    let proc_feedback = gtk4::Label::new(None);
    proc_feedback.set_xalign(0.0);
    proc_feedback.add_css_class("tm-muted");
    proc_feedback.set_visible(false);
    proc_page.append(&proc_feedback);

    let hdr_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 0);
    let columns = [
        (ProcessSort::Name, "Name", None, 0.0),
        (ProcessSort::Category, "Type", Some("tm-process-type"), 0.0),
        (
            ProcessSort::Status,
            "Status",
            Some("tm-process-status"),
            0.0,
        ),
        (ProcessSort::Cpu, "CPU", Some("tm-process-cpu"), 1.0),
        (
            ProcessSort::Memory,
            "Memory",
            Some("tm-process-memory"),
            1.0,
        ),
        (
            ProcessSort::Threads,
            "Threads",
            Some("tm-process-threads"),
            1.0,
        ),
        (ProcessSort::Pid, "PID", Some("tm-process-pid"), 1.0),
    ];
    let mut header_buttons = Vec::new();
    for (col_sort, col_label, class, xalign) in columns {
        let btn = gtk4::Button::new();
        btn.add_css_class("tm-col-hdr");
        if let Some(class) = class {
            btn.add_css_class(class);
        } else {
            btn.set_hexpand(true);
        }
        let lbl = gtk4::Label::new(Some(col_label));
        lbl.set_xalign(xalign);
        lbl.set_ellipsize(gtk4::pango::EllipsizeMode::End);
        btn.set_child(Some(&lbl));
        hdr_row.append(&btn);
        header_buttons.push((col_sort, btn, col_label));
    }

    let table_box = gtk4::Box::new(gtk4::Orientation::Vertical, 0);
    table_box.add_css_class("tm-list");
    table_box.set_vexpand(true);
    table_box.append(&hdr_row);

    let proc_listbox = gtk4::ListBox::new();
    proc_listbox.set_selection_mode(gtk4::SelectionMode::Single);
    proc_listbox.add_css_class("tm-process-list");

    let mut row_pool = Vec::with_capacity(MAX_VISIBLE_ROWS);
    for _ in 0..MAX_VISIBLE_ROWS {
        let bx = gtk4::Box::new(gtk4::Orientation::Horizontal, 0);

        let name_box = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
        name_box.set_hexpand(true);
        name_box.add_css_class("tm-process-name");
        let icon = gtk4::Image::from_icon_name("application-x-executable-symbolic");
        name_box.append(&icon);
        let name_lbl = gtk4::Label::new(None);
        name_lbl.set_xalign(0.0);
        name_lbl.add_css_class("tm-cell");
        name_lbl.set_hexpand(true);
        name_lbl.set_ellipsize(gtk4::pango::EllipsizeMode::End);
        name_box.append(&name_lbl);
        bx.append(&name_box);

        let kind_lbl = gtk4::Label::new(None);
        kind_lbl.set_xalign(0.0);
        kind_lbl.add_css_class("tm-cell-muted");
        kind_lbl.add_css_class("tm-process-type");
        kind_lbl.set_ellipsize(gtk4::pango::EllipsizeMode::End);
        bx.append(&kind_lbl);

        let status_lbl = gtk4::Label::new(None);
        status_lbl.set_xalign(0.0);
        status_lbl.add_css_class("tm-cell-muted");
        status_lbl.add_css_class("tm-process-status");
        status_lbl.set_ellipsize(gtk4::pango::EllipsizeMode::End);
        bx.append(&status_lbl);

        let cpu_lbl = gtk4::Label::new(None);
        cpu_lbl.set_xalign(1.0);
        cpu_lbl.add_css_class("tm-cell-num");
        cpu_lbl.add_css_class("tm-process-cpu");
        cpu_lbl.set_ellipsize(gtk4::pango::EllipsizeMode::End);
        bx.append(&cpu_lbl);

        let mem_lbl = gtk4::Label::new(None);
        mem_lbl.set_xalign(1.0);
        mem_lbl.add_css_class("tm-cell-num");
        mem_lbl.add_css_class("tm-process-memory");
        mem_lbl.set_ellipsize(gtk4::pango::EllipsizeMode::End);
        bx.append(&mem_lbl);

        let thr_lbl = gtk4::Label::new(None);
        thr_lbl.set_xalign(1.0);
        thr_lbl.add_css_class("tm-cell-num");
        thr_lbl.add_css_class("tm-process-threads");
        thr_lbl.set_ellipsize(gtk4::pango::EllipsizeMode::End);
        bx.append(&thr_lbl);

        let pid_lbl = gtk4::Label::new(None);
        pid_lbl.set_xalign(1.0);
        pid_lbl.add_css_class("tm-cell-num");
        pid_lbl.add_css_class("tm-process-pid");
        pid_lbl.set_ellipsize(gtk4::pango::EllipsizeMode::End);
        bx.append(&pid_lbl);

        let row = gtk4::ListBoxRow::new();
        row.set_child(Some(&bx));
        row.set_visible(false);
        proc_listbox.append(&row);

        row_pool.push(ProcessRowSlot {
            row,
            pid: Rc::new(Cell::new(None)),
            icon,
            name: name_lbl,
            kind: kind_lbl,
            status: status_lbl,
            cpu: cpu_lbl,
            mem: mem_lbl,
            threads: thr_lbl,
            pid_lbl,
            cpu_tier: Rc::new(Cell::new(-1)),
            mem_tier: Rc::new(Cell::new(-1)),
        });
    }

    let proc_scroll = gtk4::ScrolledWindow::new();
    proc_scroll.set_vexpand(true);
    proc_scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
    proc_scroll.set_child(Some(&proc_listbox));
    table_box.append(&proc_scroll);
    // Keep the sortable header fixed vertically and scroll it with the rows horizontally.
    proc_page.append(&scroll_table_horizontally(&table_box));

    let inspector = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
    inspector.add_css_class("tm-inspector");
    let proc_cmd_label = gtk4::Label::new(Some("Select a process"));
    proc_cmd_label.set_xalign(0.0);
    proc_cmd_label.set_ellipsize(gtk4::pango::EllipsizeMode::End);
    proc_cmd_label.set_selectable(true);
    proc_cmd_label.set_hexpand(true);
    inspector.append(&proc_cmd_label);

    let proc_copy_btn = gtk4::Button::from_icon_name("edit-copy-symbolic");
    proc_copy_btn.add_css_class("tm-seg-btn");
    proc_copy_btn.set_tooltip_text(Some("Copy command line"));
    proc_copy_btn.update_property(&[gtk4::accessible::Property::Label("Copy command line")]);
    proc_copy_btn.set_sensitive(false);
    inspector.append(&proc_copy_btn);
    inspector.append(&end_task_btn);
    inspector.append(&kill_task_btn);
    proc_page.append(&inspector);
    main_stack.add_named(&proc_page, Some("processes"));

    // Performance Page
    let perf_page = gtk4::Box::new(gtk4::Orientation::Vertical, 10);
    perf_page.add_css_class("tm-page");

    let perf_metrics = performance_tiles();
    let mut perf_cards = Vec::new();
    let mut perf_mini_widgets = HashMap::new();
    let mut mini_areas = HashMap::new();
    for (metric, key_name, title) in [
        (PerfMetric::Cpu, "cpu", "CPU"),
        (PerfMetric::Memory, "memory", "Memory"),
        (PerfMetric::Disk, "disk", "Disk"),
        (PerfMetric::Network, "network", "Network"),
    ] {
        let btn = gtk4::ToggleButton::new();
        btn.add_css_class("tm-perf-card");
        let row = gtk4::Box::new(gtk4::Orientation::Horizontal, 10);
        let mini = gtk4::DrawingArea::new();
        mini.add_css_class("tm-mini-chart");
        row.append(&mini);

        let txt = gtk4::Box::new(gtk4::Orientation::Vertical, 2);
        txt.set_hexpand(true);
        let title_w = gtk4::Label::new(Some(title));
        title_w.set_xalign(0.0);
        title_w.add_css_class("tm-metric-title");
        let val_w = gtk4::Label::new(Some("—"));
        val_w.set_xalign(0.0);
        val_w.add_css_class("tm-muted");
        val_w.set_wrap(true);
        val_w.set_wrap_mode(gtk4::pango::WrapMode::WordChar);
        txt.append(&title_w);
        txt.append(&val_w);
        row.append(&txt);

        btn.set_child(Some(&row));
        let tile = gtk4::FlowBoxChild::new();
        tile.set_focusable(false);
        tile.set_child(Some(&btn));
        perf_metrics.append(&tile);
        perf_cards.push((metric, btn));
        mini_areas.insert(metric, mini.clone());
        perf_mini_widgets.insert(key_name, (mini, val_w));
    }
    perf_page.append(&perf_metrics);

    let perf_panel = gtk4::Box::new(gtk4::Orientation::Vertical, 10);
    perf_panel.add_css_class("tm-perf-panel");
    perf_panel.set_hexpand(true);
    perf_panel.set_vexpand(true);

    let perf_hdr = gtk4::Box::new(gtk4::Orientation::Horizontal, 10);
    let perf_title = gtk4::Label::new(Some("CPU"));
    perf_title.set_xalign(0.0);
    perf_title.add_css_class("tm-page-title");
    perf_title.set_hexpand(true);
    perf_hdr.append(&perf_title);

    let perf_subtitle = gtk4::Label::new(Some(""));
    perf_subtitle.set_xalign(1.0);
    perf_subtitle.add_css_class("tm-muted");
    perf_subtitle.set_ellipsize(gtk4::pango::EllipsizeMode::End);
    perf_hdr.append(&perf_subtitle);

    let perf_mode_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 4);
    let perf_overall_btn = gtk4::ToggleButton::with_label("Overall utilization");
    perf_overall_btn.add_css_class("tm-seg-btn");
    perf_overall_btn.set_active(true);
    let perf_cores_btn = gtk4::ToggleButton::with_label("Logical processors");
    perf_cores_btn.add_css_class("tm-seg-btn");
    perf_mode_row.append(&perf_overall_btn);
    perf_mode_row.append(&perf_cores_btn);
    perf_panel.append(&perf_hdr);
    perf_panel.append(&perf_mode_row);

    let perf_main_stack = gtk4::Stack::new();
    perf_main_stack.set_vexpand(true);
    perf_main_stack.set_hexpand(true);
    perf_main_stack.set_vhomogeneous(false);

    let single_box = gtk4::Box::new(gtk4::Orientation::Vertical, 10);
    single_box.set_vexpand(true);
    single_box.set_hexpand(true);

    let perf_main_chart = gtk4::DrawingArea::new();
    perf_main_chart.add_css_class("tm-main-chart");
    perf_main_chart.set_vexpand(true);
    perf_main_chart.set_hexpand(true);
    single_box.append(&perf_main_chart);

    let perf_mem_bar = gtk4::DrawingArea::new();
    perf_mem_bar.add_css_class("tm-memory-bar");
    perf_mem_bar.set_hexpand(true);
    perf_mem_bar.set_visible(false);
    single_box.append(&perf_mem_bar);

    let perf_disk_rate_chart = gtk4::DrawingArea::new();
    perf_disk_rate_chart.add_css_class("tm-disk-chart");
    perf_disk_rate_chart.set_hexpand(true);
    perf_disk_rate_chart.set_visible(false);
    single_box.append(&perf_disk_rate_chart);

    perf_main_stack.add_named(&single_box, Some("single"));

    let perf_cores_grid = gtk4::FlowBox::new();
    perf_cores_grid.set_selection_mode(gtk4::SelectionMode::None);
    perf_cores_grid.set_homogeneous(true);
    perf_cores_grid.set_min_children_per_line(2);
    perf_cores_grid.set_max_children_per_line(4);
    perf_cores_grid.set_column_spacing(8);
    perf_cores_grid.set_row_spacing(8);

    let cores_scroll = gtk4::ScrolledWindow::new();
    cores_scroll.add_css_class("tm-core-scroll");
    cores_scroll.set_vexpand(true);
    cores_scroll.set_child(Some(&perf_cores_grid));
    perf_main_stack.add_named(&cores_scroll, Some("cores"));
    perf_panel.append(&perf_main_stack);

    let perf_stats = performance_tiles();
    perf_panel.append(&perf_stats);
    let perf_memory_note = stat_label("tm-muted");
    perf_memory_note.set_visible(false);
    perf_panel.append(&perf_memory_note);
    perf_page.append(&perf_panel);
    let perf_scroll = gtk4::ScrolledWindow::new();
    perf_scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
    perf_scroll.set_child(Some(&perf_page));
    main_stack.add_named(&perf_scroll, Some("performance"));

    // Services Page
    let svc_page = gtk4::Box::new(gtk4::Orientation::Vertical, 10);
    svc_page.add_css_class("tm-page");

    let svc_top = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
    let svc_title = gtk4::Label::new(Some("User Services"));
    svc_title.set_xalign(0.0);
    svc_title.add_css_class("tm-page-title");
    svc_title.set_hexpand(true);
    svc_top.append(&svc_title);

    let svc_actions = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
    let svc_search = gtk4::SearchEntry::builder().width_chars(12).build();
    svc_search.set_hexpand(true);
    svc_search.add_css_class("tm-search");
    svc_search.set_placeholder_text(Some("Filter services…"));
    svc_actions.append(&svc_search);

    let svc_refresh_btn = gtk4::Button::with_label("Refresh");
    svc_refresh_btn.add_css_class("tm-btn");
    svc_top.append(&svc_refresh_btn);

    let svc_start_btn = gtk4::Button::with_label("Start");
    svc_start_btn.add_css_class("tm-btn");
    svc_start_btn.set_sensitive(false);
    svc_actions.append(&svc_start_btn);

    let svc_stop_btn = gtk4::Button::with_label("Stop");
    svc_stop_btn.add_css_class("tm-btn");
    svc_stop_btn.set_sensitive(false);
    svc_actions.append(&svc_stop_btn);

    let svc_restart_btn = gtk4::Button::with_label("Restart");
    svc_restart_btn.add_css_class("tm-btn");
    svc_restart_btn.set_sensitive(false);
    svc_actions.append(&svc_restart_btn);
    svc_page.append(&svc_top);
    svc_page.append(&svc_actions);

    let svc_feedback = gtk4::Label::new(None);
    svc_feedback.set_xalign(0.0);
    svc_feedback.add_css_class("tm-muted");
    svc_feedback.set_visible(false);
    svc_page.append(&svc_feedback);

    let svc_listbox = gtk4::ListBox::new();
    svc_listbox.set_selection_mode(gtk4::SelectionMode::Single);
    svc_page.append(&status_table(&svc_listbox, "Service", None, "Description"));
    main_stack.add_named(&svc_page, Some("services"));

    // Startup Apps Page
    let startup_page = gtk4::Box::new(gtk4::Orientation::Vertical, 10);
    startup_page.add_css_class("tm-page");

    let startup_top = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
    let st_title_box = gtk4::Box::new(gtk4::Orientation::Vertical, 2);
    st_title_box.set_hexpand(true);
    let st_title = gtk4::Label::new(Some("Startup apps"));
    st_title.set_xalign(0.0);
    st_title.add_css_class("tm-page-title");
    let startup_summary = gtk4::Label::new(Some("XDG autostart and Hyprland startup"));
    startup_summary.set_xalign(0.0);
    startup_summary.add_css_class("tm-muted");
    startup_summary.set_ellipsize(gtk4::pango::EllipsizeMode::End);
    st_title_box.append(&st_title);
    st_title_box.append(&startup_summary);
    startup_top.append(&st_title_box);

    let startup_refresh_btn = gtk4::Button::with_label("Refresh");
    startup_refresh_btn.add_css_class("tm-btn");
    startup_top.append(&startup_refresh_btn);
    startup_page.append(&startup_top);

    let startup_search = gtk4::SearchEntry::builder().width_chars(12).build();
    startup_search.add_css_class("tm-search");
    startup_search.set_placeholder_text(Some("Filter startup apps…"));
    startup_page.append(&startup_search);

    let startup_listbox = gtk4::ListBox::new();
    startup_listbox.set_selection_mode(gtk4::SelectionMode::None);
    startup_page.append(&status_table(&startup_listbox, "App", Some("Source"), "Command"));
    main_stack.add_named(&startup_page, Some("startup"));

    let ui = Rc::new(TaskManagerUi {
        palette: RefCell::new(palette),
        css_provider,
        theme_monitor: RefCell::new(None),
        theme_reload_timer: RefCell::new(None),
        paths,
        icon_map,
        material,
        paused: Cell::new(false),
        refreshing: Cell::new(false),
        logical_view: Cell::new(false),
        active_page: Cell::new(PageId::Processes),
        active_perf: Cell::new(PerfMetric::Cpu),
        category_filter: Cell::new(ProcessCategory::All),
        sort_by: Cell::new(ProcessSort::Cpu),
        sort_desc: Cell::new(true),
        process_query: RefCell::new(String::new()),
        service_query: RefCell::new(String::new()),
        startup_query: RefCell::new(String::new()),
        selected_pid: Cell::new(None),
        selected_unit: RefCell::new(None),
        prev_cpu: RefCell::new(None),
        prev_disk: RefCell::new(None),
        prev_net: RefCell::new(None),
        prev_proc_ticks: RefCell::new(HashMap::new()),
        latest_rows: RefCell::new(Vec::new()),
        latest_services: RefCell::new(Vec::new()),
        latest_startup: RefCell::new(Vec::new()),
        latest_snapshot: RefCell::new(None),
        cpu_history: RefCell::new(new_history()),
        mem_history: RefCell::new(new_history()),
        disk_active_history: RefCell::new(new_history()),
        disk_read_history: RefCell::new(new_history()),
        disk_write_history: RefCell::new(new_history()),
        net_rx_history: RefCell::new(new_history()),
        net_tx_history: RefCell::new(new_history()),
        core_histories: RefCell::new(Vec::new()),
        timer_id: RefCell::new(None),
        main_stack,
        nav_buttons: RefCell::new(nav_buttons),
        zoom,
        proc_summary,
        proc_listbox,
        proc_cmd_label,
        proc_copy_btn,
        proc_feedback,
        end_task_btn,
        kill_task_btn,
        category_buttons: RefCell::new(category_buttons),
        header_buttons: RefCell::new(header_buttons),
        row_pool: RefCell::new(row_pool),
        perf_cards: RefCell::new(perf_cards),
        perf_mini_widgets: RefCell::new(perf_mini_widgets),
        perf_title,
        perf_subtitle,
        perf_overall_btn,
        perf_cores_btn,
        perf_mode_row,
        perf_main_stack,
        perf_main_chart,
        perf_mem_bar,
        perf_disk_rate_chart,
        perf_cores_grid,
        perf_core_areas: RefCell::new(Vec::new()),
        perf_stats,
        perf_stat_rows: RefCell::new(Vec::new()),
        perf_memory_note,
        svc_listbox,
        svc_feedback,
        svc_start_btn,
        svc_stop_btn,
        svc_restart_btn,
        startup_listbox,
        startup_summary,
    });

    // Wire signals
    for (pid, btn) in ui.nav_buttons.borrow().iter() {
        let page = *pid;
        let ui_nav = Rc::clone(&ui);
        btn.connect_toggled(move |b| {
            if b.is_active() && ui_nav.active_page.get() != page {
                ui_nav.switch_page(page);
            } else if !b.is_active() && ui_nav.active_page.get() == page {
                b.set_active(true);
            }
        });
    }

    for (cat, btn) in ui.category_buttons.borrow().iter() {
        let target_cat = *cat;
        let ui_cat = Rc::clone(&ui);
        btn.connect_toggled(move |b| {
            if b.is_active() {
                ui_cat.category_filter.set(target_cat);
                for (other_cat, other_btn) in ui_cat.category_buttons.borrow().iter() {
                    let want = *other_cat == target_cat;
                    if other_btn.is_active() != want {
                        other_btn.set_active(want);
                    }
                }
                ui_cat.render_process_table();
            } else if ui_cat.category_filter.get() == target_cat {
                b.set_active(true);
            }
        });
    }

    {
        let ui_s = Rc::clone(&ui);
        proc_search.connect_search_changed(move |entry| {
            *ui_s.process_query.borrow_mut() = entry.text().to_string();
            ui_s.render_process_table();
        });
    }
    {
        let ui_p = Rc::clone(&ui);
        pause_btn.connect_toggled(move |btn| {
            let active = btn.is_active();
            ui_p.paused.set(active);
            btn.set_label(if active { "Resume" } else { "Pause" });
        });
    }
    {
        let ui_e = Rc::clone(&ui);
        ui.end_task_btn.connect_clicked(move |_| {
            if let Some(pid) = ui_e.selected_pid.get() {
                match send_process_signal(pid, libc::SIGTERM) {
                    Ok(msg) | Err(msg) => {
                        ui_e.proc_feedback.set_text(&msg);
                        ui_e.proc_feedback.set_visible(true);
                    }
                }
                ui_e.trigger_refresh(false);
            }
        });
    }
    {
        let ui_k = Rc::clone(&ui);
        ui.kill_task_btn.connect_clicked(move |_| {
            if let Some(pid) = ui_k.selected_pid.get() {
                match send_process_signal(pid, libc::SIGKILL) {
                    Ok(msg) | Err(msg) => {
                        ui_k.proc_feedback.set_text(&msg);
                        ui_k.proc_feedback.set_visible(true);
                    }
                }
                ui_k.trigger_refresh(false);
            }
        });
    }

    for (col_sort, btn, _) in ui.header_buttons.borrow().iter() {
        let sort = *col_sort;
        let ui_h = Rc::clone(&ui);
        btn.connect_clicked(move |_| {
            if ui_h.sort_by.get() == sort {
                ui_h.sort_desc.set(!ui_h.sort_desc.get());
            } else {
                ui_h.sort_by.set(sort);
                ui_h.sort_desc.set(matches!(
                    sort,
                    ProcessSort::Cpu | ProcessSort::Memory | ProcessSort::Threads | ProcessSort::Category
                ));
            }
            ui_h.render_process_table();
        });
    }

    {
        let ui_sel = Rc::clone(&ui);
        ui.proc_listbox.connect_row_selected(move |_, row| {
            let pid = row.and_then(|r| {
                ui_sel
                    .row_pool
                    .borrow()
                    .iter()
                    .find(|s| s.row == *r)
                    .and_then(|s| s.pid.get())
            });
            ui_sel.selected_pid.set(pid);
            let has_sel = pid.is_some();
            ui_sel.end_task_btn.set_sensitive(has_sel);
            ui_sel.kill_task_btn.set_sensitive(has_sel);
            ui_sel.proc_copy_btn.set_sensitive(has_sel);
            if let Some(p) = pid
                && let Some(item) = ui_sel.latest_rows.borrow().iter().find(|r| r.pid == p)
            {
                ui_sel
                    .proc_cmd_label
                    .set_text(&format!("PID {} ({}) · {}", item.pid, item.name, item.cmdline));
            } else {
                ui_sel
                    .proc_cmd_label
                    .set_text("Select a process");
            }
        });
    }

    {
        let ui_cp = Rc::clone(&ui);
        ui.proc_copy_btn.connect_clicked(move |btn| {
            if let Some(pid) = ui_cp.selected_pid.get()
                && let Some(item) = ui_cp.latest_rows.borrow().iter().find(|r| r.pid == pid)
            {
                btn.display().clipboard().set_text(&item.cmdline);
                ui_cp
                    .proc_feedback
                    .set_text(&format!("Copied command line for PID {pid}."));
                ui_cp.proc_feedback.set_visible(true);
            }
        });
    }

    for (metric, area) in mini_areas {
        let ui_m = Rc::clone(&ui);
        area.set_draw_func(move |_w, cr, width, height| {
            ui_m.draw_perf_mini(cr, width, height, metric);
        });
    }
    for (metric, btn) in ui.perf_cards.borrow().iter() {
        let m = *metric;
        let ui_pc = Rc::clone(&ui);
        btn.connect_toggled(move |b| {
            if b.is_active() && ui_pc.active_perf.get() != m {
                ui_pc.select_perf(m);
            } else if !b.is_active() && ui_pc.active_perf.get() == m {
                b.set_active(true);
            }
        });
    }

    {
        let ui_ov = Rc::clone(&ui);
        ui.perf_overall_btn.connect_toggled(move |b| {
            if b.is_active() {
                ui_ov.logical_view.set(false);
                if ui_ov.perf_cores_btn.is_active() {
                    ui_ov.perf_cores_btn.set_active(false);
                }
                ui_ov.select_perf(ui_ov.active_perf.get());
            } else if !ui_ov.logical_view.get() {
                b.set_active(true);
            }
        });
    }
    {
        let ui_lc = Rc::clone(&ui);
        ui.perf_cores_btn.connect_toggled(move |b| {
            if b.is_active() {
                ui_lc.logical_view.set(true);
                if ui_lc.perf_overall_btn.is_active() {
                    ui_lc.perf_overall_btn.set_active(false);
                }
                ui_lc.select_perf(ui_lc.active_perf.get());
            } else if ui_lc.logical_view.get() {
                b.set_active(true);
            }
        });
    }

    {
        let ui_mc = Rc::clone(&ui);
        ui.perf_main_chart.set_draw_func(move |_w, cr, width, height| {
            ui_mc.draw_perf_main(cr, width, height);
        });
    }
    {
        let ui_mb = Rc::clone(&ui);
        ui.perf_mem_bar.set_draw_func(move |_w, cr, width, height| {
            if let Some(ref snap) = *ui_mb.latest_snapshot.borrow() {
                let (primary, blue, fg) = {
                    let palette = ui_mb.palette.borrow();
                    (
                        palette_rgb(&palette.primary, (0.54, 0.71, 0.98)),
                        palette_rgb(&palette.blue, (0.45, 0.78, 0.96)),
                        palette_rgb(&palette.fg, (0.85, 0.90, 0.96)),
                    )
                };
                let (width, height) = ui_mb.zoom.scale_chart(cr, width, height);
                draw_memory_composition_bar(cr, width, height, &snap.memory, primary, blue, fg);
            }
        });
    }
    {
        let ui_dc = Rc::clone(&ui);
        ui.perf_disk_rate_chart
            .set_draw_func(move |_w, cr, width, height| {
                ui_dc.draw_disk_rate_chart(cr, width, height);
            });
    }

    // Services wiring
    {
        let ui_ss = Rc::clone(&ui);
        svc_search.connect_search_changed(move |entry| {
            *ui_ss.service_query.borrow_mut() = entry.text().to_string();
            ui_ss.render_services();
        });
    }
    {
        let ui_sr = Rc::clone(&ui);
        svc_refresh_btn.connect_clicked(move |_| ui_sr.refresh_services());
    }
    {
        let ui_sv = Rc::clone(&ui);
        ui.svc_listbox.connect_row_selected(move |_, row| {
            let unit = row.map(|r| r.widget_name().to_string());
            let has_sel = unit.is_some();
            *ui_sv.selected_unit.borrow_mut() = unit;
            ui_sv.svc_start_btn.set_sensitive(has_sel);
            ui_sv.svc_stop_btn.set_sensitive(has_sel);
            ui_sv.svc_restart_btn.set_sensitive(has_sel);
        });
    }
    for (btn, act) in [
        (&ui.svc_start_btn, "start"),
        (&ui.svc_stop_btn, "stop"),
        (&ui.svc_restart_btn, "restart"),
    ] {
        let ui_sa = Rc::clone(&ui);
        btn.connect_clicked(move |_| ui_sa.run_service_action(act));
    }

    // Startup apps wiring
    {
        let ui_sts = Rc::clone(&ui);
        startup_search.connect_search_changed(move |entry| {
            *ui_sts.startup_query.borrow_mut() = entry.text().to_string();
            ui_sts.filter_startup_list();
        });
    }
    {
        let ui_str = Rc::clone(&ui);
        startup_refresh_btn.connect_clicked(move |_| ui_str.render_startup_list());
    }

    // Periodic timer & cleanup
    {
        let ui_t = Rc::downgrade(&ui);
        let tid = glib::timeout_add_local(Duration::from_millis(REFRESH_INTERVAL_MS), move || {
            let Some(me) = ui_t.upgrade() else {
                return glib::ControlFlow::Break;
            };
            if !me.paused.get() {
                me.trigger_refresh(false);
            }
            glib::ControlFlow::Continue
        });
        *ui.timer_id.borrow_mut() = Some(tid);
    }
    {
        let ui_cl = Rc::clone(&ui);
        window.connect_close_request(move |win| {
            if let Some(tid) = ui_cl.timer_id.borrow_mut().take() {
                tid.remove();
            }
            if let Some(tid) = ui_cl.theme_reload_timer.borrow_mut().take() {
                tid.remove();
            }
            *ui_cl.theme_monitor.borrow_mut() = None;
            ui_cl.material.release_window(win);
            glib::Propagation::Proceed
        });
    }

    ui.watch_theme();
    ui.select_perf(PerfMetric::Cpu);
    ui.switch_page(PageId::Processes);
    ui.trigger_refresh(true);
    ui.refresh_services();

    window
}

/// Run the standalone native Rust GUI Task Manager (`org.kanso_os.TaskManager`).
pub fn run_task_manager(prog: String) -> i32 {
    let app = gtk4::Application::builder()
        .application_id(APP_ID)
        .flags(gio::ApplicationFlags::empty())
        .build();

    let win_slot: Rc<RefCell<Option<gtk4::ApplicationWindow>>> = Rc::new(RefCell::new(None));
    let slot_act = Rc::clone(&win_slot);
    app.connect_activate(move |gtk_app| {
        if let Some(win) = slot_act.borrow().as_ref() {
            win.present();
            return;
        }
        let win = build_ui(gtk_app);
        *slot_act.borrow_mut() = Some(win.clone());
        win.present();
    });

    let code = app.run_with_args(&[prog]);
    if code == glib::ExitCode::SUCCESS { 0 } else { 1 }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn throughput_axis_uses_the_same_unit_for_all_ticks() {
        assert_eq!(
            rate_axis_ticks(100.0),
            ["100 KiB/s", "75 KiB/s", "50 KiB/s", "25 KiB/s", "0 KiB/s"]
        );
        assert_eq!(
            rate_axis_ticks(2048.0),
            ["2 MiB/s", "1.5 MiB/s", "1 MiB/s", "0.5 MiB/s", "0 MiB/s"]
        );
    }

    #[test]
    fn stylesheet_updates_with_light_and_dark_palettes() {
        let mut light = Palette::default();
        light.bg = "#f0f2e6".to_owned();
        light.fg = "#173e37".to_owned();
        light.primary = "#176f63".to_owned();
        let mut dark = Palette::default();
        dark.bg = "#102529".to_owned();
        dark.fg = "#e0f5e9".to_owned();
        dark.primary = "#77dfbf".to_owned();

        let light_css = task_manager_stylesheet(&light);
        let dark_css = task_manager_stylesheet(&dark);
        assert_ne!(light_css, dark_css);
        assert!(light_css.contains("#176f63"));
        assert!(dark_css.contains("#77dfbf"));
    }
}
