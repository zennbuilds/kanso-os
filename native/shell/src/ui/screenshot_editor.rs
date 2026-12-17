//! Built-in native screenshot viewer, annotator, and Live Text editor.
//!
//! Each open editor window owns its own independent [`EditorState`], so
//! triggering `Print` while editing opens a fresh capture overlay without
//! discarding or closing open editors.
//!
//! Features:
//! - Two-row icon layout sized so half-width tiling on 1920px (~941px) keeps
//!   large crisp icons with ~1 icon width of center breathing room and zero
//!   horizontal scrollbar.
//! - Persistent rectangular & elliptical marquee selections with frame-clock
//!   animated marching ants (honoring reduced motion, 0% idle CPU) + `Del`
//!   area erase or annotation deletion.
//! - 0-bit-leakage irreversible redaction (`Solid`, `Mosaic`, `Frosted`).
//! - Unsaved-changes guard on `Super + Q` (`close-request`) and `Esc`.
//! - iOS-style Live Text auto-enabled when text is detected.
//! - Photoshop-style 8-handle Crop affecting only the base screenshot.

use std::cell::{Cell, RefCell};
use std::path::PathBuf;
use std::rc::Rc;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Instant;

use gdk4::prelude::*;
use gtk4::prelude::*;

use crate::platform::live_text;
use crate::platform::material::MaterialParams;
use crate::state::screenshot::{
    ANNOTATION_COLORS, Annotation, AnnotationKind, CanvasTransform, EditorDocument, History,
    MarqueeShape, PixelRect, Rect, RedactMode, ResizeHandle, Tool, adaptive_backdrop_is_dark,
    apply_resize_handle, arrowhead_points, hit_resize_handle, redact_irreversible_tile_rgba,
    smooth_points,
};
use crate::state::screenshot_ocr::TextDocument;
use crate::ui::motion::{MotionPolicy, default_animations_enabled};
use crate::ui::screenshot::{
    SharedInner, copy_png_to_clipboard, copy_text_to_clipboard, encode_png, ensure_css_pub,
    hex_rgb, notify, pixbuf_to_rgba, pretty_saved_path, rgba_to_pixbuf, show_card_with_saved,
    timestamp_now,
};
use crate::ui::screenshot_icons::{
    ShotIcon, brush_preview_widget, color_swatch_button, icon_button,
};

pub type SharedEditor = Rc<RefCell<EditorState>>;

pub struct EditorState {
    pub shared: SharedInner,
    pub base: gdk_pixbuf::Pixbuf,
    pub base_rgba: Vec<u8>,
    pub backdrop_is_dark: bool,
    pub doc: EditorDocument,
    pub history: History,
    pub transform: CanvasTransform,
    pub tool: Tool,
    pub color: [u8; 3],
    pub width: f64,
    pub redact_mode: RedactMode,
    pub marquee_shape: MarqueeShape,
    pub marquee_priority: bool,
    pub marquee: Option<(MarqueeShape, Rect)>,
    pub selected: Vec<usize>,
    pub drag: Option<EditorDrag>,
    pub live_current: Option<(f64, f64)>,
    pub crop_draft: Option<Rect>,
    pub saved_path: Option<PathBuf>,
    pub dirty: bool,
    pub allow_close: bool,
    pub closed: bool,
    pub confirm_dialog_open: bool,
    pub ants_phase: f64,
    pub ants_tick: Option<gtk4::TickCallbackId>,
    pub ants_last_frame: Option<i64>,
    pub window: Option<gtk4::Window>,
    pub canvas: Option<gtk4::DrawingArea>,
    pub overlay_root: Option<gtk4::Overlay>,
    pub crop_confirm_bar: Option<gtk4::Box>,
    pub entry: Option<gtk4::Entry>,
    pub entry_image_pos: (f64, f64),
    pub tool_buttons: Vec<(Tool, gtk4::Button)>,
    pub swatches: Vec<([u8; 3], Rc<Cell<bool>>, gtk4::DrawingArea)>,
    pub brush_preview_area: Option<gtk4::DrawingArea>,
    pub brush_preview_state: Option<Rc<Cell<([u8; 3], f64)>>>,
    pub width_slider: Option<gtk4::Scale>,
    pub width_value_label: Option<gtk4::Label>,
    pub ctx_select_box: Option<gtk4::Box>,
    pub ctx_brush_box: Option<gtk4::Box>,
    pub ctx_redact_box: Option<gtk4::Box>,
    pub ctx_crop_box: Option<gtk4::Box>,
    pub marquee_rect_btn: Option<gtk4::Button>,
    pub marquee_ellipse_btn: Option<gtk4::Button>,
    pub delete_selected_btn: Option<gtk4::Button>,
    pub copy_all_text_btn: Option<gtk4::Button>,
    pub redact_solid_btn: Option<gtk4::Button>,
    pub redact_pixelate_btn: Option<gtk4::Button>,
    pub redact_blur_btn: Option<gtk4::Button>,
    pub crop_dims_label: Option<gtk4::Label>,
    pub undo_button: Option<gtk4::Button>,
    pub redo_button: Option<gtk4::Button>,
    pub status_label: Option<gtk4::Label>,
    pub zoom_label: Option<gtk4::Label>,
    pub ctrl_held: bool,
    pub space_held: bool,
    pub user_transformed: bool,
    pub fitted_for: (i32, i32),
    pub policies: Vec<MotionPolicy>,
    // Phase 2 Live Text (Layer 3)
    pub live_text: Option<TextDocument>,
    pub live_text_view: Option<TextDocument>,
    pub live_text_visible: bool,
    pub live_text_user_toggled: bool,
    pub live_view_key: Option<(Vec<Rect>, PixelRect)>,
    pub text_selection: Option<((usize, usize), (usize, usize))>,
    pub hover_text: Option<(usize, usize)>,
    pub ocr_generation: u64,
    pub ocr_cancel: Option<Arc<AtomicBool>>,
    pub live_text_button: Option<gtk4::Button>,
    pub live_pulse_until: Option<Instant>,
}

pub enum EditorDrag {
    Create {
        start: (f64, f64),
        start_widget: (f64, f64),
    },
    Pen {
        points: Vec<(f64, f64)>,
        start_widget: (f64, f64),
    },
    Move {
        indices: Vec<usize>,
        prev_offset: (f64, f64),
    },
    Marquee {
        start: (f64, f64),
        start_widget: (f64, f64),
    },
    CropHandle {
        handle: ResizeHandle,
        initial: Rect,
        start_widget: (f64, f64),
    },
    CropNew {
        start: (f64, f64),
        start_widget: (f64, f64),
    },
    Pan {
        prev_offset: (f64, f64),
    },
    TextSelect {
        anchor_word: (usize, usize),
        start_widget: (f64, f64),
    },
}

pub fn open_editor(shared: &SharedInner, pixbuf: gdk_pixbuf::Pixbuf, _via_overlay: bool) {
    open_editor_with_path(shared, pixbuf, None);
}

pub fn open_editor_with_path(
    shared: &SharedInner,
    pixbuf: gdk_pixbuf::Pixbuf,
    saved_path: Option<PathBuf>,
) {
    ensure_css_pub(shared);
    crate::ui::screenshot::close_card_quiet(shared);
    crate::ui::screenshot::close_overlay_quiet(shared);

    let (base_rgba, w, h) = pixbuf_to_rgba(&pixbuf);
    let backdrop_is_dark = adaptive_backdrop_is_dark(&base_rgba, w, h);
    let doc = EditorDocument::new(w, h);
    let (app, style, translucent, material, hypr, palette_primary) = {
        let mut inner = shared.borrow_mut();
        inner.open_editors += 1;
        // Keep shared phase Idle so pressing Print launches a new independent
        // capture overlay without affecting open editor windows.
        inner.phase = crate::ui::screenshot::Phase::Idle;
        (
            inner.app.clone(),
            inner.style.clone(),
            inner.translucent,
            inner.material.clone(),
            inner.hypr.clone(),
            inner.palette.primary.clone(),
        )
    };

    let mut colors: Vec<[u8; 3]> = Vec::with_capacity(ANNOTATION_COLORS.len() + 1);
    if !palette_primary.is_empty() {
        let (r, g, b) = hex_rgb(&palette_primary);
        let primary_rgb = [
            (r * 255.0).round() as u8,
            (g * 255.0).round() as u8,
            (b * 255.0).round() as u8,
        ];
        if !ANNOTATION_COLORS.contains(&primary_rgb) {
            colors.push(primary_rgb);
        }
    }
    colors.extend_from_slice(&ANNOTATION_COLORS);
    let initial_color = ANNOTATION_COLORS[0];
    let initial_width = 4.0;

    let window: gtk4::Window = if let Some(app) = &app {
        gtk4::ApplicationWindow::builder()
            .application(app)
            .title("Screenshot")
            .decorated(true)
            .build()
            .upcast()
    } else {
        gtk4::Window::builder()
            .title("Screenshot")
            .decorated(true)
            .build()
    };
    window.add_css_class("kanso-shot-editor-window");

    let root = gtk4::Box::new(gtk4::Orientation::Vertical, 8);
    root.set_margin_start(10);
    root.set_margin_end(10);
    root.set_margin_top(10);
    root.set_margin_bottom(10);

    // -----------------------------------------------------------------------
    // Row 1 (Top Bar): Large 21px icons in 42x36px buttons; at 1920 half-width
    // (~941px) all 18 icons fit with zero scrollbar and ~1 icon center gap.
    // -----------------------------------------------------------------------
    let top_bar_frame = gtk4::Box::new(gtk4::Orientation::Horizontal, 0);
    top_bar_frame.add_css_class("kanso-shot-bar");
    top_bar_frame.add_css_class("kanso-shot-top-bar");
    let top_bar = gtk4::Box::new(gtk4::Orientation::Horizontal, 2);
    top_bar.set_hexpand(true);

    let mut tool_buttons = Vec::new();
    for (tool, icon, key) in [
        (Tool::Select, ShotIcon::Select, "V"),
        (Tool::Arrow, ShotIcon::Arrow, "A"),
        (Tool::Rect, ShotIcon::Rect, "R"),
        (Tool::Ellipse, ShotIcon::Ellipse, "O"),
        (Tool::Line, ShotIcon::Line, "L"),
        (Tool::Pen, ShotIcon::Pen, "P"),
        (Tool::Highlighter, ShotIcon::Highlighter, "H"),
        (Tool::Text, ShotIcon::Text, "T"),
        (Tool::Redact, ShotIcon::Redact, "B"),
        (Tool::Step, ShotIcon::Step, "N"),
        (Tool::Crop, ShotIcon::Crop, "C"),
    ] {
        let tip = match tool {
            Tool::Select => "Select, marquee, or copy text (V)".to_string(),
            Tool::Redact => "Irreversible redaction — permanently destroys pixels (B)".to_string(),
            Tool::Crop => "Crop image (C)".to_string(),
            _ => format!("{} ({key})", tool.label()),
        };
        let button = icon_button(icon, 24, &tip);
        button.add_css_class("kanso-shot-tool");
        top_bar.append(&button);
        tool_buttons.push((tool, button));
    }

    top_bar.append(&bar_divider());

    let live_text_button = icon_button(ShotIcon::LiveText, 24, "Scanning text…");
    live_text_button.add_css_class("kanso-shot-icon-btn");
    live_text_button.add_css_class("kanso-shot-live-btn");
    live_text_button.add_css_class("live-text-empty");
    top_bar.append(&live_text_button);

    let top_spacer = gtk4::Box::new(gtk4::Orientation::Horizontal, 0);
    top_spacer.set_hexpand(true);
    top_bar.append(&top_spacer);

    let undo_button = icon_button(ShotIcon::Undo, 24, "Undo (Ctrl+Z)");
    undo_button.add_css_class("kanso-shot-icon-btn");
    let redo_button = icon_button(ShotIcon::Redo, 24, "Redo (Ctrl+Shift+Z)");
    redo_button.add_css_class("kanso-shot-icon-btn");
    top_bar.append(&undo_button);
    top_bar.append(&redo_button);

    top_bar.append(&bar_divider());

    let copy_path_button = icon_button(
        ShotIcon::CopyPath,
        24,
        "Copy file path (saves automatically if unsaved)",
    );
    copy_path_button.add_css_class("kanso-shot-icon-btn");
    let save_as_button = icon_button(ShotIcon::SaveAs, 24, "Save As… (Ctrl+Shift+S)");
    save_as_button.add_css_class("kanso-shot-icon-btn");
    let save_button = icon_button(ShotIcon::Save, 24, "Save PNG & close (Ctrl+S)");
    save_button.add_css_class("kanso-shot-icon-btn");
    let copy_button = icon_button(ShotIcon::Copy, 24, "Copy to clipboard & close (Ctrl+C / Enter)");
    copy_button.add_css_class("kanso-shot-icon-btn");
    copy_button.add_css_class("primary");
    top_bar.append(&copy_path_button);
    top_bar.append(&save_as_button);
    top_bar.append(&save_button);
    top_bar.append(&copy_button);

    let top_scroll = gtk4::ScrolledWindow::builder()
        .hscrollbar_policy(gtk4::PolicyType::Automatic)
        .vscrollbar_policy(gtk4::PolicyType::Never)
        .overlay_scrolling(true)
        .propagate_natural_width(false)
        .propagate_natural_height(true)
        .hexpand(true)
        .child(&top_bar)
        .build();
    top_bar_frame.append(&top_scroll);
    root.append(&top_bar_frame);

    // -----------------------------------------------------------------------
    // Middle: Rounded Canvas Frame + Floating Crop Confirm Bar
    // -----------------------------------------------------------------------
    let canvas_frame = gtk4::Box::new(gtk4::Orientation::Vertical, 0);
    canvas_frame.add_css_class("kanso-shot-canvas-frame");
    canvas_frame.set_overflow(gtk4::Overflow::Hidden);
    canvas_frame.set_hexpand(true);
    canvas_frame.set_vexpand(true);

    let overlay_root = gtk4::Overlay::new();
    let canvas = gtk4::DrawingArea::new();
    let (mon_w, mon_h) = primary_monitor_size();
    let view_w = ((f64::from(w) * 0.9).min(f64::from(mon_w) * 0.68)).clamp(320.0, 1400.0) as i32;
    let view_h = ((f64::from(h) * 0.9).min(f64::from(mon_h) * 0.62)).clamp(240.0, 920.0) as i32;
    canvas.set_content_width(view_w);
    canvas.set_content_height(view_h);
    canvas.set_halign(gtk4::Align::Fill);
    canvas.set_valign(gtk4::Align::Fill);
    canvas.set_hexpand(true);
    canvas.set_vexpand(true);
    canvas.set_can_focus(true);
    overlay_root.set_child(Some(&canvas));

    let crop_confirm_bar = gtk4::Box::new(gtk4::Orientation::Horizontal, 4);
    crop_confirm_bar.add_css_class("kanso-shot-confirm-pill");
    crop_confirm_bar.set_halign(gtk4::Align::Start);
    crop_confirm_bar.set_valign(gtk4::Align::Start);
    crop_confirm_bar.set_visible(false);
    let crop_reset_btn = icon_button(ShotIcon::Reset, 18, "Reset crop to full image");
    crop_reset_btn.add_css_class("kanso-shot-icon-btn");
    let crop_apply_btn = icon_button(ShotIcon::Check, 18, "Apply crop (Enter)");
    crop_apply_btn.add_css_class("kanso-shot-icon-btn");
    crop_apply_btn.add_css_class("primary");
    crop_confirm_bar.append(&crop_reset_btn);
    crop_confirm_bar.append(&crop_apply_btn);
    overlay_root.add_overlay(&crop_confirm_bar);

    canvas_frame.append(&overlay_root);
    root.append(&canvas_frame);

    // -----------------------------------------------------------------------
    // Row 2 (Bottom Bar): Contextual Tool Controls | Status | Zoom
    // -----------------------------------------------------------------------
    let bottom_bar = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
    bottom_bar.add_css_class("kanso-shot-bar");

    // Context A: Select mode (Rectangular / Elliptical selection + Delete + Copy text)
    let ctx_select_box = gtk4::Box::new(gtk4::Orientation::Horizontal, 4);
    ctx_select_box.set_valign(gtk4::Align::Center);
    let marquee_rect_btn = icon_button(ShotIcon::MarqueeRect, 24, "Rectangular selection");
    marquee_rect_btn.add_css_class("kanso-shot-icon-btn");
    let marquee_ellipse_btn = icon_button(ShotIcon::MarqueeEllipse, 24, "Elliptical selection");
    marquee_ellipse_btn.add_css_class("kanso-shot-icon-btn");
    let delete_selected_btn = icon_button(ShotIcon::Delete, 24, "Delete selected area (Del)");
    delete_selected_btn.add_css_class("kanso-shot-icon-btn");
    let copy_all_text_btn = gtk4::Button::with_label("Copy text");
    copy_all_text_btn.add_css_class("kanso-shot-chip");
    copy_all_text_btn.set_tooltip_text(Some("Copy all detected text (Ctrl+Shift+C)"));
    ctx_select_box.append(&marquee_rect_btn);
    ctx_select_box.append(&marquee_ellipse_btn);
    ctx_select_box.append(&delete_selected_btn);
    ctx_select_box.append(&bar_divider());
    ctx_select_box.append(&copy_all_text_btn);
    bottom_bar.append(&ctx_select_box);

    // Context B: Drawing tools (Perfect circular swatches + live colored brush dot + slider)
    let ctx_brush_box = gtk4::Box::new(gtk4::Orientation::Horizontal, 4);
    ctx_brush_box.set_valign(gtk4::Align::Center);
    let mut swatches = Vec::new();
    let mut swatch_buttons = Vec::new();
    for color in colors {
        let (button, active_flag, area) = color_swatch_button(color);
        ctx_brush_box.append(&button);
        swatches.push((color, active_flag, area));
        swatch_buttons.push((color, button));
    }
    ctx_brush_box.append(&bar_divider());

    let (brush_preview_area, brush_preview_state) =
        brush_preview_widget(initial_color, initial_width);
    ctx_brush_box.append(&brush_preview_area);

    let width_slider = gtk4::Scale::with_range(gtk4::Orientation::Horizontal, 1.5, 16.0, 0.5);
    width_slider.add_css_class("kanso-shot-scale");
    width_slider.set_draw_value(false);
    width_slider.set_value(initial_width);
    width_slider.set_tooltip_text(Some("Brush & stroke size"));
    let width_value_label = gtk4::Label::new(Some("4 px"));
    width_value_label.add_css_class("kanso-shot-status");
    width_value_label.set_width_chars(5);
    ctx_brush_box.append(&width_slider);
    ctx_brush_box.append(&width_value_label);
    bottom_bar.append(&ctx_brush_box);

    // Context C: Irreversible Redact tool (Mosaic / Frosted / Solid — 0-bit leakage)
    let ctx_redact_box = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
    let redact_pixelate_btn = gtk4::Button::with_label("Mosaic");
    redact_pixelate_btn.add_css_class("kanso-shot-chip");
    redact_pixelate_btn.set_tooltip_text(Some("Irreversible mosaic (destroys original pixels)"));
    let redact_blur_btn = gtk4::Button::with_label("Frosted");
    redact_blur_btn.add_css_class("kanso-shot-chip");
    redact_blur_btn.set_tooltip_text(Some("Irreversible frosted glass (destroys original pixels)"));
    let redact_solid_btn = gtk4::Button::with_label("Solid");
    redact_solid_btn.add_css_class("kanso-shot-chip");
    redact_solid_btn.set_tooltip_text(Some("Opaque solid redaction bar (destroys original pixels)"));
    ctx_redact_box.append(&redact_pixelate_btn);
    ctx_redact_box.append(&redact_blur_btn);
    ctx_redact_box.append(&redact_solid_btn);
    bottom_bar.append(&ctx_redact_box);

    // Context D: Crop tool
    let ctx_crop_box = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
    let crop_dims_label = gtk4::Label::new(Some(""));
    crop_dims_label.add_css_class("heading");
    let crop_hint = gtk4::Label::new(Some("Drag corners or edges · Enter to apply"));
    crop_hint.add_css_class("kanso-shot-status");
    ctx_crop_box.append(&crop_dims_label);
    ctx_crop_box.append(&crop_hint);
    bottom_bar.append(&ctx_crop_box);

    let status_label = gtk4::Label::new(Some(""));
    status_label.add_css_class("kanso-shot-status");
    status_label.set_hexpand(true);
    status_label.set_xalign(0.0);
    status_label.set_ellipsize(pango::EllipsizeMode::End);
    status_label.set_margin_start(6);
    bottom_bar.append(&status_label);

    let zoom_out = icon_button(ShotIcon::ZoomOut, 24, "Zoom out (-)");
    zoom_out.add_css_class("kanso-shot-icon-btn");
    let zoom_label = gtk4::Label::new(Some("100%"));
    zoom_label.add_css_class("kanso-shot-status");
    zoom_label.set_width_chars(5);
    let zoom_in = icon_button(ShotIcon::ZoomIn, 24, "Zoom in (+)");
    zoom_in.add_css_class("kanso-shot-icon-btn");
    let zoom_reset = icon_button(ShotIcon::ZoomFit, 24, "Fit to window (0)");
    zoom_reset.add_css_class("kanso-shot-icon-btn");
    bottom_bar.append(&zoom_out);
    bottom_bar.append(&zoom_label);
    bottom_bar.append(&zoom_in);
    bottom_bar.append(&zoom_reset);

    root.append(&bottom_bar);
    window.set_child(Some(&root));

    let transform = CanvasTransform::fit(
        f64::from(w),
        f64::from(h),
        f64::from(view_w),
        f64::from(view_h),
        20.0,
    );

    let ed: SharedEditor = Rc::new(RefCell::new(EditorState {
        shared: Rc::clone(shared),
        base: pixbuf,
        base_rgba,
        backdrop_is_dark,
        doc,
        history: History::new(50),
        transform,
        tool: Tool::Select,
        color: initial_color,
        width: initial_width,
        redact_mode: RedactMode::Pixelate,
        marquee_shape: MarqueeShape::Rect,
        marquee_priority: false,
        marquee: None,
        selected: Vec::new(),
        drag: None,
        live_current: None,
        crop_draft: None,
        saved_path,
        dirty: false,
        allow_close: false,
        closed: false,
        confirm_dialog_open: false,
        ants_phase: 0.0,
        ants_tick: None,
        ants_last_frame: None,
        window: Some(window.clone()),
        canvas: Some(canvas.clone()),
        overlay_root: Some(overlay_root),
        crop_confirm_bar: Some(crop_confirm_bar),
        entry: None,
        entry_image_pos: (0.0, 0.0),
        tool_buttons: tool_buttons.clone(),
        swatches,
        brush_preview_area: Some(brush_preview_area),
        brush_preview_state: Some(brush_preview_state),
        width_slider: Some(width_slider.clone()),
        width_value_label: Some(width_value_label),
        ctx_select_box: Some(ctx_select_box),
        ctx_brush_box: Some(ctx_brush_box),
        ctx_redact_box: Some(ctx_redact_box),
        ctx_crop_box: Some(ctx_crop_box),
        marquee_rect_btn: Some(marquee_rect_btn.clone()),
        marquee_ellipse_btn: Some(marquee_ellipse_btn.clone()),
        delete_selected_btn: Some(delete_selected_btn.clone()),
        copy_all_text_btn: Some(copy_all_text_btn.clone()),
        redact_solid_btn: Some(redact_solid_btn.clone()),
        redact_pixelate_btn: Some(redact_pixelate_btn.clone()),
        redact_blur_btn: Some(redact_blur_btn.clone()),
        crop_dims_label: Some(crop_dims_label),
        undo_button: Some(undo_button.clone()),
        redo_button: Some(redo_button.clone()),
        status_label: Some(status_label),
        zoom_label: Some(zoom_label),
        ctrl_held: false,
        space_held: false,
        user_transformed: false,
        fitted_for: (0, 0),
        policies: Vec::new(),
        live_text: None,
        live_text_view: None,
        live_text_visible: false,
        live_text_user_toggled: false,
        live_view_key: None,
        text_selection: None,
        hover_text: None,
        ocr_generation: 0,
        ocr_cancel: None,
        live_text_button: Some(live_text_button.clone()),
        live_pulse_until: None,
    }));

    // Wire canvas draw + unmap cleanup for marching-ants tick.
    {
        let ed_draw = Rc::clone(&ed);
        canvas.set_draw_func(move |widget, cr, width, height| {
            draw_editor(&ed_draw, widget, cr, width, height);
        });
    }
    {
        let ed_unmap = Rc::clone(&ed);
        canvas.connect_unmap(move |_| stop_ants_tick(&ed_unmap));
    }

    // Wire all button signals to this independent editor instance.
    for (tool, button) in &tool_buttons {
        let ed_c = Rc::clone(&ed);
        let t = *tool;
        button.connect_clicked(move |_| select_tool(&ed_c, t));
    }
    {
        let ed_c = Rc::clone(&ed);
        live_text_button.connect_clicked(move |_| toggle_live_text(&ed_c));
    }
    {
        let ed_c = Rc::clone(&ed);
        undo_button.connect_clicked(move |_| undo_editor(&ed_c));
    }
    {
        let ed_c = Rc::clone(&ed);
        redo_button.connect_clicked(move |_| redo_editor(&ed_c));
    }
    {
        let ed_c = Rc::clone(&ed);
        copy_path_button.connect_clicked(move |_| copy_path_editor(&ed_c));
    }
    {
        let ed_c = Rc::clone(&ed);
        save_as_button.connect_clicked(move |_| save_as_editor(&ed_c));
    }
    {
        let ed_c = Rc::clone(&ed);
        save_button.connect_clicked(move |_| save_close_editor(&ed_c));
    }
    {
        let ed_c = Rc::clone(&ed);
        copy_button.connect_clicked(move |_| copy_close_editor(&ed_c));
    }
    {
        let ed_c = Rc::clone(&ed);
        crop_reset_btn.connect_clicked(move |_| reset_crop_draft(&ed_c));
    }
    {
        let ed_c = Rc::clone(&ed);
        crop_apply_btn.connect_clicked(move |_| apply_crop_draft(&ed_c));
    }
    {
        let ed_c = Rc::clone(&ed);
        marquee_rect_btn.connect_clicked(move |_| {
            {
                let mut s = ed_c.borrow_mut();
                s.marquee_shape = MarqueeShape::Rect;
                s.marquee_priority = true;
                s.text_selection = None;
                s.hover_text = None;
            }
            refresh_editor_toolbar(&ed_c);
            queue_editor_draw(&ed_c);
        });
    }
    {
        let ed_c = Rc::clone(&ed);
        marquee_ellipse_btn.connect_clicked(move |_| {
            {
                let mut s = ed_c.borrow_mut();
                s.marquee_shape = MarqueeShape::Ellipse;
                s.marquee_priority = true;
                s.text_selection = None;
                s.hover_text = None;
            }
            refresh_editor_toolbar(&ed_c);
            queue_editor_draw(&ed_c);
        });
    }
    {
        let ed_c = Rc::clone(&ed);
        delete_selected_btn.connect_clicked(move |_| {
            delete_selected_or_marquee(&ed_c);
        });
    }
    {
        let ed_c = Rc::clone(&ed);
        copy_all_text_btn.connect_clicked(move |_| copy_all_live_text(&ed_c));
    }
    for (color, button) in swatch_buttons {
        let ed_c = Rc::clone(&ed);
        button.connect_clicked(move |_| {
            ed_c.borrow_mut().color = color;
            refresh_editor_toolbar(&ed_c);
        });
    }
    {
        let ed_c = Rc::clone(&ed);
        width_slider.connect_value_changed(move |scale| {
            let v = (scale.value() * 2.0).round() / 2.0;
            ed_c.borrow_mut().width = v;
            sync_brush_preview(&ed_c);
        });
    }
    {
        let ed_c = Rc::clone(&ed);
        redact_pixelate_btn.connect_clicked(move |_| {
            ed_c.borrow_mut().redact_mode = RedactMode::Pixelate;
            refresh_editor_toolbar(&ed_c);
        });
    }
    {
        let ed_c = Rc::clone(&ed);
        redact_blur_btn.connect_clicked(move |_| {
            ed_c.borrow_mut().redact_mode = RedactMode::Blur;
            refresh_editor_toolbar(&ed_c);
        });
    }
    {
        let ed_c = Rc::clone(&ed);
        redact_solid_btn.connect_clicked(move |_| {
            ed_c.borrow_mut().redact_mode = RedactMode::Solid;
            refresh_editor_toolbar(&ed_c);
        });
    }
    {
        let ed_c = Rc::clone(&ed);
        zoom_out.connect_clicked(move |_| zoom_editor(&ed_c, 1.0 / 1.25));
    }
    {
        let ed_c = Rc::clone(&ed);
        zoom_in.connect_clicked(move |_| zoom_editor(&ed_c, 1.25));
    }
    {
        let ed_c = Rc::clone(&ed);
        zoom_reset.connect_clicked(move |_| fit_editor(&ed_c));
    }

    // Intercept Super+Q / WM close button for unsaved-changes confirmation.
    {
        let ed_close = Rc::clone(&ed);
        window.connect_close_request(move |_| {
            let (allow, dirty) = {
                let s = ed_close.borrow();
                (s.allow_close, s.dirty)
            };
            if allow || !dirty {
                finalize_editor_cleanup(&ed_close);
                return glib::Propagation::Proceed;
            }
            show_unsaved_warning(&ed_close);
            glib::Propagation::Stop
        });
    }

    attach_editor_events(&ed, &window, &canvas);
    if style == "glass" && translucent {
        if let Some(material) = &material {
            material.attach(
                &window,
                &style,
                translucent,
                MaterialParams::shell_popup(),
                hypr.as_ref(),
            );
        }
    }
    let policy = crate::ui::motion::bind_reduced_motion_class(&window, "reduced-motion");
    ed.borrow_mut().policies.push(policy);

    window.present();
    canvas.grab_focus();
    {
        let ed_fit = Rc::clone(&ed);
        glib::idle_add_local_once(move || fit_editor(&ed_fit));
    }
    refresh_editor_toolbar(&ed);
    queue_editor_draw(&ed);
    kick_live_text_ocr(&ed);
}

fn bar_divider() -> gtk4::Box {
    let div = gtk4::Box::new(gtk4::Orientation::Vertical, 0);
    div.add_css_class("kanso-shot-divider");
    div
}

fn primary_monitor_size() -> (i32, i32) {
    let Some(display) = gdk4::Display::default() else {
        return (1280, 800);
    };
    let model = display.monitors();
    model
        .item(0)
        .and_then(|o| o.downcast::<gdk4::Monitor>().ok())
        .map(|m| {
            let g = m.geometry();
            (g.width(), g.height())
        })
        .unwrap_or((1280, 800))
}

fn mark_dirty(ed: &SharedEditor) {
    let mut s = ed.borrow_mut();
    s.dirty = !s.doc.annotations.is_empty() || s.doc.crop.is_some();
}

// ---------------------------------------------------------------------------
// Marching-ants frame-clock animation (zero idle CPU, honors reduced motion)
// ---------------------------------------------------------------------------

fn sync_ants_animation(ed: &SharedEditor) {
    let (needs_ants, has_tick, canvas) = {
        let s = ed.borrow();
        let active = s.marquee.is_some()
            || !s.selected.is_empty()
            || matches!(s.drag, Some(EditorDrag::Marquee { .. }));
        (
            active && default_animations_enabled(),
            s.ants_tick.is_some(),
            s.canvas.clone(),
        )
    };
    if needs_ants && !has_tick {
        if let Some(canvas) = canvas {
            ed.borrow_mut().ants_last_frame = canvas.frame_clock().map(|c| c.frame_time());
            let ed_tick = Rc::clone(ed);
            let id = canvas.add_tick_callback(move |widget, clock| {
                let now = clock.frame_time();
                let mut s = ed_tick.borrow_mut();
                let active = s.marquee.is_some()
                    || !s.selected.is_empty()
                    || matches!(s.drag, Some(EditorDrag::Marquee { .. }));
                if !active || !default_animations_enabled() || s.closed {
                    let _ = s.ants_tick.take();
                    s.ants_last_frame = None;
                    return glib::ControlFlow::Break;
                }
                let dt = s
                    .ants_last_frame
                    .map_or(1.0 / 60.0, |prev| ((now - prev).clamp(0, 100_000) as f64) / 1_000_000.0);
                s.ants_last_frame = Some(now);
                s.ants_phase = (s.ants_phase + dt * 26.0) % 200.0;
                drop(s);
                widget.queue_draw();
                glib::ControlFlow::Continue
            });
            ed.borrow_mut().ants_tick = Some(id);
        }
    } else if !needs_ants && has_tick {
        stop_ants_tick(ed);
    }
}

fn stop_ants_tick(ed: &SharedEditor) {
    let tick = {
        let mut s = ed.borrow_mut();
        s.ants_last_frame = None;
        s.ants_tick.take()
    };
    if let Some(id) = tick {
        id.remove();
    }
}

// ---------------------------------------------------------------------------
// Unsaved changes warning (Super+Q / Esc / window close)
// ---------------------------------------------------------------------------

fn request_close_editor(ed: &SharedEditor) {
    let dirty = ed.borrow().dirty;
    if !dirty {
        close_editor_force(ed);
    } else {
        show_unsaved_warning(ed);
    }
}

fn show_unsaved_warning(ed: &SharedEditor) {
    {
        let mut s = ed.borrow_mut();
        if s.confirm_dialog_open || s.closed {
            return;
        }
        s.confirm_dialog_open = true;
    }
    let parent = ed.borrow().window.clone();
    let dialog = gtk4::Window::builder()
        .title("Unsaved changes")
        .modal(true)
        .resizable(false)
        .decorated(true)
        .build();
    dialog.add_css_class("kanso-shot-dialog-window");
    if let Some(parent) = &parent {
        dialog.set_transient_for(Some(parent));
    }

    let box_root = gtk4::Box::new(gtk4::Orientation::Vertical, 14);
    box_root.add_css_class("kanso-shot-dialog");

    let heading = gtk4::Label::new(Some("Unsaved changes will be lost"));
    heading.add_css_class("heading");
    heading.set_halign(gtk4::Align::Start);
    let body = gtk4::Label::new(Some(
        "You have unexported annotations or crop edits on this screenshot.",
    ));
    body.add_css_class("dim-label");
    body.set_halign(gtk4::Align::Start);
    body.set_wrap(true);
    body.set_max_width_chars(40);
    box_root.append(&heading);
    box_root.append(&body);

    let row = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
    row.set_halign(gtk4::Align::End);
    row.set_margin_top(6);

    let cancel_btn = gtk4::Button::with_label("Cancel");
    let discard_btn = gtk4::Button::with_label("Discard");
    discard_btn.add_css_class("danger");
    let save_btn = gtk4::Button::with_label("Save & Close");
    save_btn.add_css_class("primary");

    {
        let dlg = dialog.clone();
        let ed_c = Rc::clone(ed);
        cancel_btn.connect_clicked(move |_| {
            ed_c.borrow_mut().confirm_dialog_open = false;
            dlg.close();
        });
    }
    {
        let dlg = dialog.clone();
        let ed_c = Rc::clone(ed);
        discard_btn.connect_clicked(move |_| {
            ed_c.borrow_mut().confirm_dialog_open = false;
            dlg.close();
            close_editor_force(&ed_c);
        });
    }
    {
        let dlg = dialog.clone();
        let ed_c = Rc::clone(ed);
        save_btn.connect_clicked(move |_| {
            ed_c.borrow_mut().confirm_dialog_open = false;
            dlg.close();
            save_close_editor(&ed_c);
        });
    }
    {
        let ed_c = Rc::clone(ed);
        dialog.connect_close_request(move |_| {
            ed_c.borrow_mut().confirm_dialog_open = false;
            glib::Propagation::Proceed
        });
    }
    let keys = gtk4::EventControllerKey::new();
    keys.set_propagation_phase(gtk4::PropagationPhase::Capture);
    {
        let dlg = dialog.clone();
        let ed_c = Rc::clone(ed);
        keys.connect_key_pressed(move |_, key, _, _| {
            if key == gdk4::Key::Escape {
                ed_c.borrow_mut().confirm_dialog_open = false;
                dlg.close();
                return glib::Propagation::Stop;
            }
            glib::Propagation::Proceed
        });
    }
    dialog.add_controller(keys);

    row.append(&cancel_btn);
    row.append(&discard_btn);
    row.append(&save_btn);
    box_root.append(&row);
    dialog.set_child(Some(&box_root));
    dialog.present();
}

// ---------------------------------------------------------------------------
// Tool switching & Crop workflow
// ---------------------------------------------------------------------------

fn select_tool(ed: &SharedEditor, tool: Tool) {
    commit_text_entry(ed);
    let entering_crop = {
        let mut s = ed.borrow_mut();
        let was_crop = s.tool == Tool::Crop;
        s.tool = tool;
        if tool != Tool::Select {
            s.selected.clear();
            s.marquee = None;
            s.text_selection = None;
            s.hover_text = None;
        }
        if tool == Tool::Crop {
            let seed = s
                .doc
                .crop
                .map(|c| Rect::new(f64::from(c.x), f64::from(c.y), f64::from(c.w), f64::from(c.h)))
                .unwrap_or_else(|| {
                    Rect::new(0.0, 0.0, f64::from(s.doc.image_w), f64::from(s.doc.image_h))
                });
            s.crop_draft = Some(seed);
            true
        } else {
            if was_crop {
                s.crop_draft = None;
            }
            false
        }
    };
    if entering_crop {
        fit_editor_with_padding(ed, 48.0);
    }
    sync_ants_animation(ed);
    refresh_editor_toolbar(ed);
    sync_crop_confirm_bar(ed);
    queue_editor_draw(ed);
}

fn apply_crop_draft(ed: &SharedEditor) {
    let (applied, changed) = {
        let mut s = ed.borrow_mut();
        let s = &mut *s;
        let Some(draft) = s.crop_draft.take() else { return };
        let full = PixelRect::new(0, 0, s.doc.image_w, s.doc.image_h);
        let px = PixelRect::new(
            draft.x.round() as i32,
            draft.y.round() as i32,
            draft.w.round() as i32,
            draft.h.round() as i32,
        )
        .intersect(&full);
        let new_crop = if px.is_degenerate() || px == full {
            None
        } else {
            Some(px)
        };
        let changed = !px.is_degenerate() && new_crop != s.doc.crop;
        if changed {
            s.history.checkpoint(&s.doc);
            s.doc.crop = new_crop;
        }
        s.tool = Tool::Select;
        (true, changed)
    };
    if applied {
        if changed {
            mark_dirty(ed);
        }
        fit_editor(ed);
        refresh_editor_toolbar(ed);
        sync_crop_confirm_bar(ed);
        queue_editor_draw(ed);
    }
}

fn reset_crop_draft(ed: &SharedEditor) {
    let changed = {
        let mut s = ed.borrow_mut();
        let s = &mut *s;
        let full_rect = Rect::new(0.0, 0.0, f64::from(s.doc.image_w), f64::from(s.doc.image_h));
        let changed = s.doc.crop.is_some();
        if changed {
            s.history.checkpoint(&s.doc);
            s.doc.crop = None;
        }
        if s.tool == Tool::Crop {
            s.crop_draft = Some(full_rect);
        }
        changed
    };
    if changed {
        mark_dirty(ed);
    }
    fit_editor_with_padding(ed, 48.0);
    refresh_editor_toolbar(ed);
    sync_crop_confirm_bar(ed);
    queue_editor_draw(ed);
}

fn sync_crop_confirm_bar(ed: &SharedEditor) {
    let s = ed.borrow();
    let Some(bar) = &s.crop_confirm_bar else { return };
    let dragging = matches!(
        s.drag,
        Some(EditorDrag::CropHandle { .. } | EditorDrag::CropNew { .. })
    );
    if s.tool == Tool::Crop
        && !dragging
        && let Some(draft) = s.crop_draft
        && let Some(canvas) = &s.canvas
    {
        let cw = f64::from(canvas.width().max(1));
        let ch = f64::from(canvas.height().max(1));
        let (_, y0) = s.transform.image_to_widget((draft.x, draft.y));
        let (x1, y1) = s.transform.image_to_widget((draft.right(), draft.bottom()));
        let bar_w = 88.0;
        let bar_h = 44.0;
        let max_x = (cw - bar_w - 8.0).max(8.0);
        let max_y = (ch - bar_h - 8.0).max(8.0);
        let bx = (x1 - bar_w).clamp(8.0, max_x);
        let by = if y1 + 8.0 + bar_h <= ch - 8.0 {
            y1 + 8.0
        } else if y0 - bar_h - 8.0 >= 8.0 {
            y0 - bar_h - 8.0
        } else {
            (y1 - bar_h - 8.0).clamp(8.0, max_y)
        };
        bar.set_margin_start(bx.round() as i32);
        bar.set_margin_top(by.round() as i32);
        bar.set_visible(true);
    } else {
        bar.set_visible(false);
    }
}

/// Delete selected annotation(s) when any are selected, or erase the active
/// rectangular/elliptical marquee area from the canvas (undoable).
fn delete_selected_or_marquee(ed: &SharedEditor) -> bool {
    let changed = {
        let mut s = ed.borrow_mut();
        let s = &mut *s;
        if !s.selected.is_empty() {
            s.history.checkpoint(&s.doc);
            let indices = std::mem::take(&mut s.selected);
            s.marquee = None;
            s.doc.remove_many(&indices)
        } else if let Some((shape, rect)) = s.marquee.take() {
            s.history.checkpoint(&s.doc);
            s.doc.add(Annotation {
                kind: AnnotationKind::Erase { shape, rect },
                color: [0, 0, 0],
                width: 0.0,
            });
            true
        } else {
            false
        }
    };
    if changed {
        mark_dirty(ed);
        sync_ants_animation(ed);
        refresh_editor_toolbar(ed);
        queue_editor_draw(ed);
    }
    changed
}

fn sync_brush_preview(ed: &SharedEditor) {
    let (color, width, area, state, label) = {
        let s = ed.borrow();
        (
            s.color,
            s.width,
            s.brush_preview_area.clone(),
            s.brush_preview_state.clone(),
            s.width_value_label.clone(),
        )
    };
    if let Some(state) = state {
        state.set((color, width));
    }
    if let Some(area) = area {
        area.queue_draw();
    }
    if let Some(label) = label {
        if width.fract().abs() < 0.05 {
            label.set_text(&format!("{} px", width.round() as i32));
        } else {
            label.set_text(&format!("{width:.1} px"));
        }
    }
}

// ---------------------------------------------------------------------------
// Events
// ---------------------------------------------------------------------------

fn attach_editor_events(ed: &SharedEditor, window: &gtk4::Window, canvas: &gtk4::DrawingArea) {
    let drag = gtk4::GestureDrag::new();
    drag.set_button(1);
    {
        let ed_c = Rc::clone(ed);
        drag.connect_drag_begin(move |_, x, y| editor_drag_begin(&ed_c, x, y));
    }
    {
        let ed_c = Rc::clone(ed);
        drag.connect_drag_update(move |_, ox, oy| editor_drag_update(&ed_c, ox, oy));
    }
    {
        let ed_c = Rc::clone(ed);
        drag.connect_drag_end(move |_, ox, oy| editor_drag_end(&ed_c, ox, oy));
    }
    canvas.add_controller(drag);

    let pan = gtk4::GestureDrag::new();
    pan.set_button(2);
    {
        let ed_c = Rc::clone(ed);
        pan.connect_drag_begin(move |_, _, _| {
            ed_c.borrow_mut().drag = Some(EditorDrag::Pan {
                prev_offset: (0.0, 0.0),
            });
        });
    }
    {
        let ed_c = Rc::clone(ed);
        pan.connect_drag_update(move |_, ox, oy| editor_drag_update(&ed_c, ox, oy));
    }
    {
        let ed_c = Rc::clone(ed);
        pan.connect_drag_end(move |_, _, _| {
            ed_c.borrow_mut().drag = None;
            sync_crop_confirm_bar(&ed_c);
        });
    }
    canvas.add_controller(pan);

    let click = gtk4::GestureClick::new();
    click.set_button(1);
    {
        let ed_c = Rc::clone(ed);
        click.connect_released(move |_, n_press, x, y| editor_click(&ed_c, x, y, n_press));
    }
    canvas.add_controller(click);

    let motion = gtk4::EventControllerMotion::new();
    {
        let ed_c = Rc::clone(ed);
        motion.connect_motion(move |_, x, y| {
            let (hit_text, cursor_name, canvas) = {
                let s = ed_c.borrow();
                if s.drag.is_some() {
                    return;
                }
                let image = widget_to_image(&s, x, y);
                let zoom = s.transform.zoom.max(0.05);
                let canvas = s.canvas.clone();
                if s.tool == Tool::Crop
                    && let Some(draft) = s.crop_draft
                {
                    let radius = 11.0 / zoom;
                    let cur = hit_resize_handle(draft, image, radius)
                        .map(ResizeHandle::cursor_name)
                        .or(Some("crosshair"));
                    (None, cur, canvas)
                } else if s.tool == Tool::Select {
                    let ann_slack = 10.0 / zoom;
                    if s.doc.hit_at(image, ann_slack).is_some() {
                        (None, Some("grab"), canvas)
                    } else if s.live_text_visible && !s.marquee_priority {
                        let slack = 6.0 / zoom;
                        let word = s
                            .live_text_view
                            .as_ref()
                            .and_then(|view| view.word_at(image, slack));
                        let cur = if word.is_some() {
                            Some("text")
                        } else {
                            Some("crosshair")
                        };
                        (word, cur, canvas)
                    } else {
                        (None, Some("crosshair"), canvas)
                    }
                } else {
                    (None, Some("crosshair"), canvas)
                }
            };
            let changed = {
                let mut s = ed_c.borrow_mut();
                let changed = s.hover_text != hit_text;
                s.hover_text = hit_text;
                changed
            };
            if let Some(canvas) = canvas {
                canvas.set_cursor_from_name(cursor_name);
            }
            if changed {
                queue_editor_draw(&ed_c);
            }
        });
    }
    canvas.add_controller(motion);

    let scroll = gtk4::EventControllerScroll::new(
        gtk4::EventControllerScrollFlags::BOTH_AXES | gtk4::EventControllerScrollFlags::DISCRETE,
    );
    {
        let ed_c = Rc::clone(ed);
        scroll.connect_scroll(move |_, dx, dy| {
            {
                let mut s = ed_c.borrow_mut();
                if s.ctrl_held {
                    let factor = if dy < 0.0 { 1.15 } else { 1.0 / 1.15 };
                    let center = s
                        .canvas
                        .as_ref()
                        .map(|c| (f64::from(c.width()) / 2.0, f64::from(c.height()) / 2.0))
                        .unwrap_or((0.0, 0.0));
                    s.transform.zoom_at(center, factor);
                } else {
                    s.transform.pan_x -= dx * 30.0;
                    s.transform.pan_y -= dy * 30.0;
                }
                s.user_transformed = true;
            }
            update_zoom_label(&ed_c);
            sync_crop_confirm_bar(&ed_c);
            queue_editor_draw(&ed_c);
            glib::Propagation::Stop
        });
    }
    canvas.add_controller(scroll);

    let keys = gtk4::EventControllerKey::new();
    keys.set_propagation_phase(gtk4::PropagationPhase::Capture);
    {
        let ed_c = Rc::clone(ed);
        keys.connect_key_pressed(move |_, key, _code, state| {
            editor_key_pressed(&ed_c, key, state)
        });
    }
    {
        let ed_c = Rc::clone(ed);
        keys.connect_key_released(move |_, key, _code, _state| {
            let name = key.name().map(|n| n.to_string()).unwrap_or_default();
            let mut s = ed_c.borrow_mut();
            if name == "Control_L" || name == "Control_R" {
                s.ctrl_held = false;
            }
            if name == "space" {
                s.space_held = false;
            }
        });
    }
    window.add_controller(keys);
}

fn widget_to_image(editor: &EditorState, x: f64, y: f64) -> (f64, f64) {
    editor.transform.widget_to_image((x, y))
}

fn editor_drag_begin(ed: &SharedEditor, x: f64, y: f64) {
    commit_text_entry(ed);
    {
        let mut s = ed.borrow_mut();
        let image = widget_to_image(&s, x, y);
        if s.space_held {
            s.drag = Some(EditorDrag::Pan {
                prev_offset: (0.0, 0.0),
            });
            return;
        }
        s.live_current = Some(image);
        let zoom = s.transform.zoom.max(0.05);
        match s.tool {
            Tool::Select => {
                let slack = 10.0 / zoom;
                if let Some(hit) = s.doc.hit_at(image, slack) {
                    if !s.selected.contains(&hit) {
                        s.selected = vec![hit];
                    }
                    s.marquee = None;
                    s.text_selection = None;
                    let snapshot = s.doc.clone();
                    s.history.checkpoint(&snapshot);
                    let indices = s.selected.clone();
                    s.drag = Some(EditorDrag::Move {
                        indices,
                        prev_offset: (0.0, 0.0),
                    });
                } else if s.live_text_visible
                    && !s.marquee_priority
                    && let Some(word) = s
                        .live_text_view
                        .as_ref()
                        .and_then(|view| view.word_at(image, 6.0 / zoom))
                {
                    s.selected.clear();
                    s.marquee = None;
                    s.text_selection = Some((word, word));
                    s.drag = Some(EditorDrag::TextSelect {
                        anchor_word: word,
                        start_widget: (x, y),
                    });
                } else {
                    s.selected.clear();
                    s.marquee = None;
                    s.text_selection = None;
                    s.drag = Some(EditorDrag::Marquee {
                        start: image,
                        start_widget: (x, y),
                    });
                }
            }
            Tool::Pen | Tool::Highlighter => {
                s.drag = Some(EditorDrag::Pen {
                    points: vec![image],
                    start_widget: (x, y),
                });
            }
            Tool::Crop => {
                if let Some(bar) = &s.crop_confirm_bar {
                    bar.set_visible(false);
                }
                let radius = 11.0 / zoom;
                if let Some(draft) = s.crop_draft
                    && let Some(handle) = hit_resize_handle(draft, image, radius)
                {
                    s.drag = Some(EditorDrag::CropHandle {
                        handle,
                        initial: draft,
                        start_widget: (x, y),
                    });
                } else {
                    s.drag = Some(EditorDrag::CropNew {
                        start: image,
                        start_widget: (x, y),
                    });
                }
            }
            Tool::Arrow | Tool::Rect | Tool::Ellipse | Tool::Line | Tool::Redact => {
                s.drag = Some(EditorDrag::Create {
                    start: image,
                    start_widget: (x, y),
                });
            }
            Tool::Text | Tool::Step => {}
        }
    }
    sync_ants_animation(ed);
}

fn editor_drag_update(ed: &SharedEditor, offset_x: f64, offset_y: f64) {
    {
        let mut s = ed.borrow_mut();
        let drag = s.drag.take();
        match drag {
            Some(EditorDrag::Pan { mut prev_offset }) => {
                s.user_transformed = true;
                s.transform.pan_x += offset_x - prev_offset.0;
                s.transform.pan_y += offset_y - prev_offset.1;
                prev_offset = (offset_x, offset_y);
                s.drag = Some(EditorDrag::Pan { prev_offset });
            }
            Some(EditorDrag::Move {
                indices,
                mut prev_offset,
            }) => {
                let zoom = s.transform.zoom.max(0.05);
                let delta = (
                    (offset_x - prev_offset.0) / zoom,
                    (offset_y - prev_offset.1) / zoom,
                );
                prev_offset = (offset_x, offset_y);
                s.doc.move_many(&indices, delta.0, delta.1);
                s.dirty = true;
                s.drag = Some(EditorDrag::Move {
                    indices,
                    prev_offset,
                });
            }
            Some(EditorDrag::Marquee {
                start,
                start_widget,
            }) => {
                let current_widget = (start_widget.0 + offset_x, start_widget.1 + offset_y);
                let current_image = widget_to_image(&s, current_widget.0, current_widget.1);
                s.live_current = Some(current_image);
                let marquee = Rect::from_drag(start, current_image);
                let shape = s.marquee_shape;
                s.selected = s.doc.hits_in_marquee(shape, marquee);
                s.drag = Some(EditorDrag::Marquee {
                    start,
                    start_widget,
                });
            }
            Some(EditorDrag::Pen {
                mut points,
                start_widget,
            }) => {
                let current_widget = (start_widget.0 + offset_x, start_widget.1 + offset_y);
                let current_image = widget_to_image(&s, current_widget.0, current_widget.1);
                if points
                    .last()
                    .is_none_or(|last| (last.0 - current_image.0).hypot(last.1 - current_image.1) > 1.0)
                {
                    points.push(current_image);
                }
                s.live_current = Some(current_image);
                s.drag = Some(EditorDrag::Pen {
                    points,
                    start_widget,
                });
            }
            Some(EditorDrag::Create {
                start,
                start_widget,
            }) => {
                let current_widget = (start_widget.0 + offset_x, start_widget.1 + offset_y);
                s.live_current = Some(widget_to_image(&s, current_widget.0, current_widget.1));
                s.drag = Some(EditorDrag::Create {
                    start,
                    start_widget,
                });
            }
            Some(EditorDrag::CropHandle {
                handle,
                initial,
                start_widget,
            }) => {
                let zoom = s.transform.zoom.max(0.05);
                let bounds = Rect::new(0.0, 0.0, f64::from(s.doc.image_w), f64::from(s.doc.image_h));
                let updated = apply_resize_handle(
                    initial,
                    handle,
                    offset_x / zoom,
                    offset_y / zoom,
                    bounds,
                    16.0,
                );
                s.crop_draft = Some(updated);
                if let Some(label) = &s.crop_dims_label {
                    label.set_text(&format!(
                        "{} × {} px",
                        updated.w.round() as i32,
                        updated.h.round() as i32
                    ));
                }
                s.drag = Some(EditorDrag::CropHandle {
                    handle,
                    initial,
                    start_widget,
                });
            }
            Some(EditorDrag::CropNew {
                start,
                start_widget,
            }) => {
                let current_widget = (start_widget.0 + offset_x, start_widget.1 + offset_y);
                let current_image = widget_to_image(&s, current_widget.0, current_widget.1);
                let bounds = Rect::new(0.0, 0.0, f64::from(s.doc.image_w), f64::from(s.doc.image_h));
                let rect = Rect::from_drag(start, current_image).intersect(&bounds);
                if rect.w >= 4.0 && rect.h >= 4.0 {
                    s.crop_draft = Some(rect);
                    if let Some(label) = &s.crop_dims_label {
                        label.set_text(&format!(
                            "{} × {} px",
                            rect.w.round() as i32,
                            rect.h.round() as i32
                        ));
                    }
                }
                s.live_current = Some(current_image);
                s.drag = Some(EditorDrag::CropNew {
                    start,
                    start_widget,
                });
            }
            Some(EditorDrag::TextSelect {
                anchor_word,
                start_widget,
            }) => {
                let current_widget = (start_widget.0 + offset_x, start_widget.1 + offset_y);
                let current_image = widget_to_image(&s, current_widget.0, current_widget.1);
                if let Some(nearest) = s
                    .live_text_view
                    .as_ref()
                    .and_then(|view| view.nearest_word(current_image))
                {
                    s.text_selection = Some((anchor_word, nearest));
                }
                s.drag = Some(EditorDrag::TextSelect {
                    anchor_word,
                    start_widget,
                });
            }
            None => {}
        }
    }
    queue_editor_draw(ed);
}

fn editor_drag_end(ed: &SharedEditor, offset_x: f64, offset_y: f64) {
    let _ = (offset_x, offset_y);
    let mut mutated_doc = false;
    {
        let mut s = ed.borrow_mut();
        let drag = s.drag.take();
        let live = s.live_current.take();
        match drag {
            Some(EditorDrag::Create { start, .. }) => {
                let current = live.unwrap_or(start);
                if let Some(annotation) =
                    shape_annotation(s.tool, start, current, s.color, s.width, s.redact_mode)
                {
                    let snap = s.doc.clone();
                    s.history.checkpoint(&snap);
                    s.doc.add(annotation);
                    mutated_doc = true;
                }
            }
            Some(EditorDrag::Pen { points, .. }) => {
                let mut points = points;
                if let Some(current) = live
                    && points.last() != Some(&current)
                {
                    points.push(current);
                }
                if points.len() >= 2 {
                    let snap = s.doc.clone();
                    s.history.checkpoint(&snap);
                    let kind = if s.tool == Tool::Pen {
                        AnnotationKind::Pen { points }
                    } else {
                        AnnotationKind::Highlighter { points }
                    };
                    let (color, width) = (s.color, s.width);
                    s.doc.add(Annotation { kind, color, width });
                    mutated_doc = true;
                }
            }
            Some(EditorDrag::Marquee { start, .. }) => {
                let current = live.unwrap_or(start);
                let rect = Rect::from_drag(start, current);
                if rect.w >= 3.0 && rect.h >= 3.0 {
                    let shape = s.marquee_shape;
                    s.selected = s.doc.hits_in_marquee(shape, rect);
                    // Persist the marquee visibly with animated marching ants!
                    s.marquee = Some((shape, rect));
                } else {
                    s.selected.clear();
                    s.marquee = None;
                }
            }
            Some(EditorDrag::CropHandle { .. } | EditorDrag::CropNew { .. })
            | Some(EditorDrag::Move { .. })
            | Some(EditorDrag::Pan { .. })
            | Some(EditorDrag::TextSelect { .. })
            | None => {}
        }
    }
    if mutated_doc {
        mark_dirty(ed);
    }
    sync_ants_animation(ed);
    refresh_editor_toolbar(ed);
    sync_crop_confirm_bar(ed);
    queue_editor_draw(ed);
}

fn shape_annotation(
    tool: Tool,
    start: (f64, f64),
    current: (f64, f64),
    color: [u8; 3],
    width: f64,
    redact_mode: RedactMode,
) -> Option<Annotation> {
    let kind = match tool {
        Tool::Arrow => {
            if start == current {
                return None;
            }
            AnnotationKind::Arrow {
                from: start,
                to: current,
            }
        }
        Tool::Line => {
            if start == current {
                return None;
            }
            AnnotationKind::Line {
                from: start,
                to: current,
            }
        }
        Tool::Rect => {
            let rect = Rect::from_drag(start, current);
            if rect.w < 2.0 || rect.h < 2.0 {
                return None;
            }
            AnnotationKind::Rect { rect }
        }
        Tool::Ellipse => {
            let rect = Rect::from_drag(start, current);
            if rect.w < 2.0 || rect.h < 2.0 {
                return None;
            }
            AnnotationKind::Ellipse { rect }
        }
        Tool::Redact => {
            let rect = Rect::from_drag(start, current);
            if rect.w < 2.0 || rect.h < 2.0 {
                return None;
            }
            AnnotationKind::Redact {
                rect,
                mode: redact_mode,
            }
        }
        _ => return None,
    };
    Some(Annotation { kind, color, width })
}

fn editor_click(ed: &SharedEditor, x: f64, y: f64, n_press: i32) {
    let (tool, image) = {
        let s = ed.borrow();
        (s.tool, widget_to_image(&s, x, y))
    };
    match tool {
        Tool::Step => {
            {
                let mut s = ed.borrow_mut();
                let snap = s.doc.clone();
                s.history.checkpoint(&snap);
                let (color, width) = (s.color, s.width);
                s.doc.add_step(image, color, width);
            }
            mark_dirty(ed);
            refresh_editor_toolbar(ed);
            queue_editor_draw(ed);
        }
        Tool::Text => {
            begin_text_entry(ed, (x, y), image);
        }
        Tool::Select => {
            {
                let mut s = ed.borrow_mut();
                let slack = 10.0 / s.transform.zoom.max(0.05);
                if let Some(hit) = s.doc.hit_at(image, slack) {
                    s.selected = vec![hit];
                    s.marquee = None;
                    s.text_selection = None;
                } else if s.live_text_visible
                    && !s.marquee_priority
                    && n_press >= 2
                    && let Some(view) = &s.live_text_view
                {
                    let hit_slack = 6.0 / s.transform.zoom.max(0.05);
                    if n_press >= 3 {
                        if let Some(line_idx) = view.line_at(image, hit_slack) {
                            let last = view.lines[line_idx].words.len().saturating_sub(1);
                            s.text_selection = Some(((line_idx, 0), (line_idx, last)));
                            s.marquee = None;
                        }
                    } else if let Some(word) = view.word_at(image, hit_slack) {
                        s.text_selection = Some((word, word));
                        s.marquee = None;
                    }
                }
            }
            sync_ants_animation(ed);
            refresh_editor_toolbar(ed);
            queue_editor_draw(ed);
        }
        _ => {}
    }
}

fn begin_text_entry(ed: &SharedEditor, widget_point: (f64, f64), image_point: (f64, f64)) {
    commit_text_entry(ed);
    let Some(overlay_root) = ed.borrow().overlay_root.clone() else {
        return;
    };
    let entry = gtk4::Entry::new();
    entry.set_placeholder_text(Some("Type, then Enter"));
    entry.set_halign(gtk4::Align::Start);
    entry.set_valign(gtk4::Align::Start);
    entry.set_margin_start(widget_point.0.max(0.0) as i32);
    entry.set_margin_top(widget_point.1.max(0.0) as i32);
    entry.set_size_request(220, -1);
    {
        let ed_c = Rc::clone(ed);
        entry.connect_activate(move |entry| {
            let text = entry.text().to_string();
            commit_text_with(&ed_c, &text);
        });
    }
    overlay_root.add_overlay(&entry);
    {
        let mut s = ed.borrow_mut();
        s.entry = Some(entry.clone());
        s.entry_image_pos = image_point;
    }
    entry.grab_focus();
    entry.set_position(0);
}

fn commit_text_with(ed: &SharedEditor, text: &str) {
    let text = text.trim();
    let added = {
        let mut s = ed.borrow_mut();
        if let Some(entry) = s.entry.take()
            && let Some(root) = &s.overlay_root
        {
            root.remove_overlay(&entry);
        }
        if !text.is_empty() {
            let snap = s.doc.clone();
            s.history.checkpoint(&snap);
            let (color, width, at) = (s.color, s.width, s.entry_image_pos);
            s.doc.add(Annotation {
                kind: AnnotationKind::Text {
                    text: text.to_string(),
                    at,
                },
                color,
                width,
            });
            true
        } else {
            false
        }
    };
    if added {
        mark_dirty(ed);
    }
    refresh_editor_toolbar(ed);
    queue_editor_draw(ed);
}

fn commit_text_entry(ed: &SharedEditor) {
    let text = ed
        .borrow()
        .entry
        .as_ref()
        .map(|e| e.text().to_string())
        .unwrap_or_default();
    if ed.borrow().entry.is_some() {
        commit_text_with(ed, &text);
    }
}

fn cancel_text_entry(ed: &SharedEditor) {
    let mut s = ed.borrow_mut();
    if let Some(entry) = s.entry.take()
        && let Some(root) = &s.overlay_root.clone()
    {
        root.remove_overlay(&entry);
    }
}

fn editor_key_pressed(
    ed: &SharedEditor,
    key: gdk4::Key,
    state: gdk4::ModifierType,
) -> glib::Propagation {
    let name = key.name().map(|n| n.to_string()).unwrap_or_default();
    if name == "Control_L" || name == "Control_R" {
        ed.borrow_mut().ctrl_held = true;
        return glib::Propagation::Proceed;
    }
    if name == "space" {
        ed.borrow_mut().space_held = true;
        let typing = ed.borrow().entry.is_some();
        return if typing {
            glib::Propagation::Proceed
        } else {
            glib::Propagation::Stop
        };
    }
    if ed.borrow().entry.is_some() {
        if key == gdk4::Key::Escape {
            cancel_text_entry(ed);
            return glib::Propagation::Stop;
        }
        return glib::Propagation::Proceed;
    }

    let ctrl = state.contains(gdk4::ModifierType::CONTROL_MASK);
    let shift = state.contains(gdk4::ModifierType::SHIFT_MASK);
    let lower = name.to_ascii_lowercase();

    if ctrl && lower == "z" && shift {
        redo_editor(ed);
        return glib::Propagation::Stop;
    }
    if ctrl && lower == "z" {
        undo_editor(ed);
        return glib::Propagation::Stop;
    }
    if ctrl && lower == "y" {
        redo_editor(ed);
        return glib::Propagation::Stop;
    }
    if ctrl && lower == "s" && shift {
        save_as_editor(ed);
        return glib::Propagation::Stop;
    }
    if ctrl && lower == "s" {
        save_close_editor(ed);
        return glib::Propagation::Stop;
    }
    if ctrl && lower == "c" && shift {
        copy_all_live_text(ed);
        return glib::Propagation::Stop;
    }
    if ctrl && lower == "c" {
        if copy_selected_live_text(ed) {
            return glib::Propagation::Stop;
        }
        copy_close_editor(ed);
        return glib::Propagation::Stop;
    }
    if key == gdk4::Key::Return || key == gdk4::Key::KP_Enter {
        if ed.borrow().tool == Tool::Crop {
            apply_crop_draft(ed);
        } else {
            copy_close_editor(ed);
        }
        return glib::Propagation::Stop;
    }
    if key == gdk4::Key::Escape {
        let cleared = {
            let mut s = ed.borrow_mut();
            if s.tool == Tool::Crop {
                s.crop_draft = None;
                s.tool = Tool::Select;
                true
            } else if s.text_selection.take().is_some()
                || s.marquee.take().is_some()
                || !s.selected.is_empty()
            {
                s.selected.clear();
                true
            } else {
                false
            }
        };
        if cleared {
            sync_ants_animation(ed);
            refresh_editor_toolbar(ed);
            sync_crop_confirm_bar(ed);
            queue_editor_draw(ed);
            return glib::Propagation::Stop;
        }
        request_close_editor(ed);
        return glib::Propagation::Stop;
    }
    // Only Delete (Del) — BackSpace intentionally unbound.
    if key == gdk4::Key::Delete {
        if delete_selected_or_marquee(ed) {
            return glib::Propagation::Stop;
        }
    }
    if !ctrl && lower == "x" {
        toggle_live_text(ed);
        return glib::Propagation::Stop;
    }
    if !ctrl && let Some(tool) = Tool::from_key(&lower) {
        select_tool(ed, tool);
        return glib::Propagation::Stop;
    }
    if lower == "plus" || lower == "equal" || lower == "kp_add" {
        zoom_editor(ed, 1.25);
        return glib::Propagation::Stop;
    }
    if lower == "minus" || lower == "kp_subtract" {
        zoom_editor(ed, 1.0 / 1.25);
        return glib::Propagation::Stop;
    }
    if lower == "0" || lower == "kp_0" {
        fit_editor(ed);
        return glib::Propagation::Stop;
    }
    glib::Propagation::Proceed
}

fn undo_editor(ed: &SharedEditor) {
    let changed = {
        let mut s = ed.borrow_mut();
        let mut doc = s.doc.clone();
        let ok = s.history.undo(&mut doc);
        if ok {
            s.doc = doc;
            s.selected.clear();
            s.marquee = None;
        }
        ok
    };
    if changed {
        mark_dirty(ed);
        sync_ants_animation(ed);
        refresh_editor_toolbar(ed);
        queue_editor_draw(ed);
    }
}

fn redo_editor(ed: &SharedEditor) {
    let changed = {
        let mut s = ed.borrow_mut();
        let mut doc = s.doc.clone();
        let ok = s.history.redo(&mut doc);
        if ok {
            s.doc = doc;
            s.selected.clear();
            s.marquee = None;
        }
        ok
    };
    if changed {
        mark_dirty(ed);
        sync_ants_animation(ed);
        refresh_editor_toolbar(ed);
        queue_editor_draw(ed);
    }
}

fn zoom_editor(ed: &SharedEditor, factor: f64) {
    {
        let mut s = ed.borrow_mut();
        let center = s
            .canvas
            .as_ref()
            .map(|c| (f64::from(c.width()) / 2.0, f64::from(c.height()) / 2.0))
            .unwrap_or((0.0, 0.0));
        s.transform.zoom_at(center, factor);
        s.user_transformed = true;
    }
    update_zoom_label(ed);
    sync_crop_confirm_bar(ed);
    queue_editor_draw(ed);
}

fn fit_editor(ed: &SharedEditor) {
    fit_editor_with_padding(ed, 24.0);
}

fn fit_editor_with_padding(ed: &SharedEditor, padding: f64) {
    {
        let mut s = ed.borrow_mut();
        let (vw, vh) = s
            .canvas
            .as_ref()
            .map(|c| (f64::from(c.width().max(1)), f64::from(c.height().max(1))))
            .unwrap_or((640.0, 480.0));
        s.user_transformed = false;
        s.fitted_for = (vw as i32, vh as i32);
        if s.tool == Tool::Crop {
            s.transform = CanvasTransform::fit(
                f64::from(s.doc.image_w),
                f64::from(s.doc.image_h),
                vw,
                vh,
                padding,
            );
        } else {
            let bounds = s.doc.export_bounds();
            let fitted = CanvasTransform::fit(
                f64::from(bounds.w),
                f64::from(bounds.h),
                vw,
                vh,
                padding,
            );
            s.transform = CanvasTransform {
                zoom: fitted.zoom,
                pan_x: fitted.pan_x - f64::from(bounds.x) * fitted.zoom,
                pan_y: fitted.pan_y - f64::from(bounds.y) * fitted.zoom,
            };
        }
    }
    update_zoom_label(ed);
    sync_crop_confirm_bar(ed);
    queue_editor_draw(ed);
}

fn update_zoom_label(ed: &SharedEditor) {
    let (label, zoom) = {
        let s = ed.borrow();
        (s.zoom_label.clone(), s.transform.zoom)
    };
    if let Some(label) = label {
        label.set_text(&format!("{}%", (zoom * 100.0).round() as i32));
    }
}

// ---------------------------------------------------------------------------
// Drawing + export
// ---------------------------------------------------------------------------

fn backdrop_rgb(is_dark: bool) -> (f64, f64, f64) {
    if is_dark {
        (22.0 / 255.0, 25.0 / 255.0, 31.0 / 255.0)
    } else {
        (232.0 / 255.0, 236.0 / 255.0, 242.0 / 255.0)
    }
}

fn draw_editor(
    ed: &SharedEditor,
    _widget: &gtk4::DrawingArea,
    cr: &cairo::Context,
    width: i32,
    height: i32,
) {
    let mut refit = false;
    if let Ok(mut s) = ed.try_borrow_mut()
        && !s.user_transformed
        && s.fitted_for != (width, height)
        && width > 0
        && height > 0
    {
        let pad = if s.tool == Tool::Crop { 48.0 } else { 24.0 };
        if s.tool == Tool::Crop {
            s.transform = CanvasTransform::fit(
                f64::from(s.doc.image_w),
                f64::from(s.doc.image_h),
                f64::from(width),
                f64::from(height),
                pad,
            );
        } else {
            let bounds = s.doc.export_bounds();
            let fitted = CanvasTransform::fit(
                f64::from(bounds.w),
                f64::from(bounds.h),
                f64::from(width),
                f64::from(height),
                pad,
            );
            s.transform = CanvasTransform {
                zoom: fitted.zoom,
                pan_x: fitted.pan_x - f64::from(bounds.x) * fitted.zoom,
                pan_y: fitted.pan_y - f64::from(bounds.y) * fitted.zoom,
            };
        }
        s.fitted_for = (width, height);
        refit = true;
    }
    if refit {
        sync_crop_confirm_bar(ed);
    }

    let s = ed.borrow();
    let palette = s.shared.borrow().palette.clone();
    let (br, bg, bb) = backdrop_rgb(s.backdrop_is_dark);
    cr.set_source_rgba(br, bg, bb, 1.0);
    cr.rectangle(0.0, 0.0, f64::from(width), f64::from(height));
    let _ = cr.fill();

    let t = s.transform;
    let inv_zoom = 1.0 / t.zoom.max(0.05);
    let ants = s.ants_phase * inv_zoom;
    let _ = cr.save();
    cr.translate(t.pan_x, t.pan_y);
    cr.scale(t.zoom, t.zoom);

    if s.tool == Tool::Crop {
        cr.set_source_pixbuf(&s.base, 0.0, 0.0);
        let _ = cr.paint();
    } else {
        let base_crop = s.doc.export_rect();
        cr.set_source_rgba(0.0, 0.0, 0.0, if s.backdrop_is_dark { 0.35 } else { 0.14 });
        cr.rectangle(
            f64::from(base_crop.x) - inv_zoom,
            f64::from(base_crop.y) - inv_zoom,
            f64::from(base_crop.w) + inv_zoom * 2.0,
            f64::from(base_crop.h) + inv_zoom * 2.0,
        );
        let _ = cr.fill();

        let _ = cr.save();
        cr.rectangle(
            f64::from(base_crop.x),
            f64::from(base_crop.y),
            f64::from(base_crop.w),
            f64::from(base_crop.h),
        );
        cr.clip();
        cr.set_source_pixbuf(&s.base, 0.0, 0.0);
        let _ = cr.paint();
        let _ = cr.restore();
    }

    // Annotations (unclipped by crop) + marching-ants bounding box on selection.
    for (index, annotation) in s.doc.annotations.iter().enumerate() {
        draw_annotation(
            cr,
            annotation,
            &s.base_rgba,
            s.doc.image_w,
            s.doc.image_h,
            s.backdrop_is_dark,
            true,
        );
        if s.selected.contains(&index) {
            let bbox = annotation.bbox();
            cr.set_dash(&[6.0 * inv_zoom, 4.0 * inv_zoom], ants);
            cr.set_source_rgba(0.0, 0.0, 0.0, 0.60);
            cr.set_line_width(2.6 * inv_zoom);
            cr.rectangle(bbox.x - 3.0, bbox.y - 3.0, bbox.w + 6.0, bbox.h + 6.0);
            let _ = cr.stroke();
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.96);
            cr.set_line_width(1.4 * inv_zoom);
            cr.rectangle(bbox.x - 3.0, bbox.y - 3.0, bbox.w + 6.0, bbox.h + 6.0);
            let _ = cr.stroke();
            cr.set_dash(&[], 0.0);
        }
    }

    draw_live_text(cr, &s, &palette);

    if let Some(preview) = pending_annotation(&s) {
        draw_annotation(
            cr,
            &preview,
            &s.base_rgba,
            s.doc.image_w,
            s.doc.image_h,
            s.backdrop_is_dark,
            true,
        );
    }

    // Active or persisted marching-ants marquee (Rectangle or Ellipse).
    let active_marquee: Option<(MarqueeShape, Rect)> =
        if let Some(EditorDrag::Marquee { start, .. }) = &s.drag {
            let current = s.live_current.unwrap_or(*start);
            let rect = Rect::from_drag(*start, current);
            (rect.w >= 1.0 && rect.h >= 1.0).then_some((s.marquee_shape, rect))
        } else {
            s.marquee
        };
    if let Some((shape, rect)) = active_marquee {
        let (pr, pg, pb) = hex_rgb(if palette.primary.is_empty() {
            "#7c6cff"
        } else {
            &palette.primary
        });
        let draw_marquee_path = |cr: &cairo::Context| match shape {
            MarqueeShape::Rect => {
                cr.rectangle(rect.x, rect.y, rect.w, rect.h);
            }
            MarqueeShape::Ellipse => {
                let _ = cr.save();
                cr.translate(rect.x + rect.w / 2.0, rect.y + rect.h / 2.0);
                cr.scale((rect.w / 2.0).max(0.5), (rect.h / 2.0).max(0.5));
                cr.arc(0.0, 0.0, 1.0, 0.0, 2.0 * std::f64::consts::PI);
                let _ = cr.restore();
            }
        };
        draw_marquee_path(cr);
        cr.set_source_rgba(pr, pg, pb, 0.12);
        let _ = cr.fill();
        // Animated marching ants: solid dark under-stroke + animated white dashes.
        draw_marquee_path(cr);
        cr.set_source_rgba(0.0, 0.0, 0.0, 0.62);
        cr.set_line_width(2.2 * inv_zoom);
        let _ = cr.stroke();
        cr.set_dash(&[5.0 * inv_zoom, 5.0 * inv_zoom], ants);
        draw_marquee_path(cr);
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.98);
        cr.set_line_width(1.4 * inv_zoom);
        let _ = cr.stroke();
        cr.set_dash(&[], 0.0);
    }

    if s.tool == Tool::Crop
        && let Some(crop) = s.crop_draft
    {
        draw_photoshop_crop(
            cr,
            crop,
            f64::from(s.doc.image_w),
            f64::from(s.doc.image_h),
            inv_zoom,
            &palette,
        );
    }

    let _ = cr.restore();
}

fn draw_photoshop_crop(
    cr: &cairo::Context,
    crop: Rect,
    image_w: f64,
    image_h: f64,
    inv_zoom: f64,
    palette: &crate::config::theme::Palette,
) {
    let (pr, pg, pb) = hex_rgb(if palette.primary.is_empty() {
        "#7c6cff"
    } else {
        &palette.primary
    });
    let _ = cr.save();
    cr.set_fill_rule(cairo::FillRule::EvenOdd);
    cr.rectangle(0.0, 0.0, image_w, image_h);
    cr.rectangle(crop.x, crop.y, crop.w, crop.h);
    cr.set_source_rgba(0.0, 0.0, 0.0, 0.52);
    let _ = cr.fill();
    let _ = cr.restore();

    cr.set_source_rgba(1.0, 1.0, 1.0, 0.25);
    cr.set_line_width(1.0 * inv_zoom);
    for k in [1.0 / 3.0, 2.0 / 3.0] {
        let gx = crop.x + crop.w * k;
        let gy = crop.y + crop.h * k;
        cr.move_to(gx, crop.y);
        cr.line_to(gx, crop.bottom());
        cr.move_to(crop.x, gy);
        cr.line_to(crop.right(), gy);
    }
    let _ = cr.stroke();

    cr.set_source_rgba(1.0, 1.0, 1.0, 0.92);
    cr.set_line_width(1.5 * inv_zoom);
    cr.rectangle(crop.x, crop.y, crop.w, crop.h);
    let _ = cr.stroke();

    let arm = (crop.w.min(crop.h) * 0.22).clamp(10.0 * inv_zoom, 22.0 * inv_zoom);
    let edge_half = (arm * 0.7).max(8.0 * inv_zoom);
    let (x0, y0, x1, y1) = (crop.x, crop.y, crop.right(), crop.bottom());
    let mx = (x0 + x1) / 2.0;
    let my = (y0 + y1) / 2.0;
    cr.set_line_cap(cairo::LineCap::Round);
    cr.set_line_join(cairo::LineJoin::Round);
    let draw_grips = |width: f64| {
        cr.set_line_width(width);
        cr.move_to(x0, y0 + arm);
        cr.line_to(x0, y0);
        cr.line_to(x0 + arm, y0);
        cr.move_to(x1 - arm, y0);
        cr.line_to(x1, y0);
        cr.line_to(x1, y0 + arm);
        cr.move_to(x1, y1 - arm);
        cr.line_to(x1, y1);
        cr.line_to(x1 - arm, y1);
        cr.move_to(x0 + arm, y1);
        cr.line_to(x0, y1);
        cr.line_to(x0, y1 - arm);
        if crop.w > arm * 3.0 {
            cr.move_to(mx - edge_half, y0);
            cr.line_to(mx + edge_half, y0);
            cr.move_to(mx - edge_half, y1);
            cr.line_to(mx + edge_half, y1);
        }
        if crop.h > arm * 3.0 {
            cr.move_to(x0, my - edge_half);
            cr.line_to(x0, my + edge_half);
            cr.move_to(x1, my - edge_half);
            cr.line_to(x1, my + edge_half);
        }
        let _ = cr.stroke();
    };
    cr.set_source_rgba(0.0, 0.0, 0.0, 0.45);
    draw_grips(5.5 * inv_zoom);
    cr.set_source_rgba(1.0, 1.0, 1.0, 0.98);
    draw_grips(3.4 * inv_zoom);
    cr.set_source_rgba(pr, pg, pb, 1.0);
    draw_grips(1.8 * inv_zoom);
}

fn pending_annotation(editor: &EditorState) -> Option<Annotation> {
    match &editor.drag {
        Some(EditorDrag::Create { start, .. }) => {
            let current = editor.live_current.unwrap_or(*start);
            shape_annotation(
                editor.tool,
                *start,
                current,
                editor.color,
                editor.width,
                editor.redact_mode,
            )
        }
        Some(EditorDrag::Pen { points, .. }) => {
            if points.len() < 2 {
                return None;
            }
            let kind = if editor.tool == Tool::Pen {
                AnnotationKind::Pen {
                    points: points.clone(),
                }
            } else {
                AnnotationKind::Highlighter {
                    points: points.clone(),
                }
            };
            Some(Annotation {
                kind,
                color: editor.color,
                width: editor.width,
            })
        }
        _ => None,
    }
}

fn redact_tile(
    base_rgba: &[u8],
    image_w: i32,
    image_h: i32,
    rect: Rect,
    mode: RedactMode,
) -> Option<gdk_pixbuf::Pixbuf> {
    let pixel = PixelRect::new(rect.x as i32, rect.y as i32, rect.w as i32, rect.h as i32)
        .intersect(&PixelRect::new(0, 0, image_w, image_h));
    if pixel.is_degenerate() {
        return None;
    }
    // Synthesize only the redacted tile (no full-image clone) using ONLY the
    // outside perimeter ring — zero pixels inside `pixel` are ever read.
    let sub = redact_irreversible_tile_rgba(base_rgba, image_w, image_h, pixel, mode);
    Some(rgba_to_pixbuf(&sub, pixel.w, pixel.h))
}

pub fn draw_annotation(
    cr: &cairo::Context,
    annotation: &Annotation,
    base_rgba: &[u8],
    image_w: i32,
    image_h: i32,
    backdrop_is_dark: bool,
    show_guides: bool,
) {
    let (r, g, b) = (
        f64::from(annotation.color[0]) / 255.0,
        f64::from(annotation.color[1]) / 255.0,
        f64::from(annotation.color[2]) / 255.0,
    );
    cr.set_line_cap(cairo::LineCap::Round);
    cr.set_line_join(cairo::LineJoin::Round);
    match &annotation.kind {
        AnnotationKind::Arrow { from, to } => {
            cr.set_source_rgba(r, g, b, 1.0);
            cr.set_line_width(annotation.width);
            cr.move_to(from.0, from.1);
            cr.line_to(to.0, to.1);
            let _ = cr.stroke();
            for wing in arrowhead_points(*from, *to) {
                cr.move_to(to.0, to.1);
                cr.line_to(wing.0, wing.1);
            }
            let _ = cr.stroke();
        }
        AnnotationKind::Line { from, to } => {
            cr.set_source_rgba(r, g, b, 1.0);
            cr.set_line_width(annotation.width);
            cr.move_to(from.0, from.1);
            cr.line_to(to.0, to.1);
            let _ = cr.stroke();
        }
        AnnotationKind::Rect { rect } => {
            cr.set_source_rgba(r, g, b, 1.0);
            cr.set_line_width(annotation.width);
            cr.rectangle(rect.x, rect.y, rect.w, rect.h);
            let _ = cr.stroke();
        }
        AnnotationKind::Ellipse { rect } => {
            cr.set_source_rgba(r, g, b, 1.0);
            cr.set_line_width(annotation.width);
            let _ = cr.save();
            cr.translate(rect.x + rect.w / 2.0, rect.y + rect.h / 2.0);
            cr.scale(rect.w.max(1.0) / 2.0, rect.h.max(1.0) / 2.0);
            cr.arc(0.0, 0.0, 1.0, 0.0, 2.0 * std::f64::consts::PI);
            let _ = cr.restore();
            let _ = cr.stroke();
        }
        AnnotationKind::Pen { points } => {
            stroke_smooth(cr, points, r, g, b, annotation.width, 1.0);
        }
        AnnotationKind::Highlighter { points } => {
            stroke_smooth(cr, points, r, g, b, annotation.width * 3.0, 0.45);
        }
        AnnotationKind::Redact { rect, mode } => {
            if let Some(tile) = redact_tile(base_rgba, image_w, image_h, *rect, *mode) {
                let _ = cr.save();
                cr.translate(rect.x, rect.y);
                let sx = rect.w / f64::from(tile.width().max(1));
                let sy = rect.h / f64::from(tile.height().max(1));
                cr.scale(sx, sy);
                cr.set_source_pixbuf(&tile, 0.0, 0.0);
                let _ = cr.paint();
                let _ = cr.restore();
            }
            if show_guides {
                cr.set_source_rgba(1.0, 1.0, 1.0, 0.45);
                cr.set_line_width(1.0);
                cr.rectangle(rect.x, rect.y, rect.w, rect.h);
                let _ = cr.stroke();
            }
        }
        AnnotationKind::Erase { shape, rect } => {
            let (br, bg, bb) = backdrop_rgb(backdrop_is_dark);
            cr.set_source_rgba(br, bg, bb, 1.0);
            match shape {
                MarqueeShape::Rect => {
                    cr.rectangle(rect.x, rect.y, rect.w, rect.h);
                    let _ = cr.fill();
                }
                MarqueeShape::Ellipse => {
                    let _ = cr.save();
                    cr.translate(rect.x + rect.w / 2.0, rect.y + rect.h / 2.0);
                    cr.scale((rect.w / 2.0).max(0.5), (rect.h / 2.0).max(0.5));
                    cr.arc(0.0, 0.0, 1.0, 0.0, 2.0 * std::f64::consts::PI);
                    let _ = cr.restore();
                    let _ = cr.fill();
                }
            }
        }
        AnnotationKind::Text { text, at } => {
            draw_text_annotation(cr, text, *at, r, g, b, annotation.width);
        }
        AnnotationKind::Step { number, at } => {
            let radius = 11.0 + annotation.width;
            cr.set_source_rgba(r, g, b, 1.0);
            cr.arc(at.0, at.1, radius, 0.0, 2.0 * std::f64::consts::PI);
            let _ = cr.fill();
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.95);
            cr.set_line_width(2.0);
            cr.arc(at.0, at.1, radius, 0.0, 2.0 * std::f64::consts::PI);
            let _ = cr.stroke();
            let layout = pangocairo::functions::create_layout(cr);
            let mut desc = pango::FontDescription::from_string("Sans Bold");
            desc.set_absolute_size(radius * 1.15 * f64::from(pango::SCALE));
            layout.set_font_description(Some(&desc));
            layout.set_text(&number.to_string());
            let (ink, _) = layout.pixel_extents();
            cr.set_source_rgba(1.0, 1.0, 1.0, 1.0);
            cr.move_to(
                at.0 - f64::from(ink.width()) / 2.0 - f64::from(ink.x()),
                at.1 - f64::from(ink.height()) / 2.0 - f64::from(ink.y()),
            );
            pangocairo::functions::show_layout(cr, &layout);
        }
    }
}

fn stroke_smooth(
    cr: &cairo::Context,
    points: &[(f64, f64)],
    r: f64,
    g: f64,
    b: f64,
    width: f64,
    alpha: f64,
) {
    if points.is_empty() {
        return;
    }
    let smooth = smooth_points(points, 2);
    cr.set_source_rgba(r, g, b, alpha);
    cr.set_line_width(width);
    let _ = cr.save();
    cr.move_to(smooth[0].0, smooth[0].1);
    for point in &smooth[1..] {
        cr.line_to(point.0, point.1);
    }
    if smooth.len() == 1 {
        cr.line_to(smooth[0].0 + 0.1, smooth[0].1);
    }
    let _ = cr.stroke();
    let _ = cr.restore();
}

fn draw_text_annotation(
    cr: &cairo::Context,
    text: &str,
    at: (f64, f64),
    r: f64,
    g: f64,
    b: f64,
    width: f64,
) {
    let font_px = (14.0 + width * 2.0).max(16.0);
    let layout = pangocairo::functions::create_layout(cr);
    let mut desc = pango::FontDescription::from_string("Sans Bold");
    desc.set_absolute_size(font_px * f64::from(pango::SCALE));
    layout.set_font_description(Some(&desc));
    layout.set_text(text);
    let (ink, _) = layout.pixel_extents();
    let pad_x = 10.0;
    let pad_y = 6.0;
    let bw = f64::from(ink.width()) + pad_x * 2.0;
    let bh = f64::from(ink.height()) + pad_y * 2.0;
    crate::ui::screenshot::rounded_rect_path(cr, at.0, at.1, bw, bh, bh / 2.0);
    let luminance = 0.2126 * r + 0.7152 * g + 0.0722 * b;
    if luminance > 0.55 {
        cr.set_source_rgba(0.05, 0.05, 0.08, 0.82);
    } else {
        cr.set_source_rgba(0.05, 0.05, 0.08, 0.68);
    }
    let _ = cr.fill();
    let (tr, tg, tb) = if luminance < 0.12 {
        (1.0, 1.0, 1.0)
    } else {
        (r, g, b)
    };
    cr.set_source_rgba(tr, tg, tb, 1.0);
    cr.move_to(
        at.0 + pad_x - f64::from(ink.x()),
        at.1 + pad_y - f64::from(ink.y()),
    );
    pangocairo::functions::show_layout(cr, &layout);
}

fn render_export(editor: &EditorState) -> Result<gdk_pixbuf::Pixbuf, String> {
    let base_crop = editor.doc.export_rect();
    let bounds = editor.doc.export_bounds();
    if base_crop.is_degenerate() || bounds.is_degenerate() {
        return Err("nothing to export (empty crop)".to_string());
    }
    let mut surface = cairo::ImageSurface::create(cairo::Format::ARgb32, bounds.w, bounds.h)
        .map_err(|e| e.to_string())?;
    {
        let cr = cairo::Context::new(&surface).map_err(|e| e.to_string())?;
        if bounds != base_crop {
            let (br, bg, bb) = backdrop_rgb(editor.backdrop_is_dark);
            cr.set_source_rgba(br, bg, bb, 1.0);
            let _ = cr.paint();
        }
        cr.translate(-f64::from(bounds.x), -f64::from(bounds.y));
        let _ = cr.save();
        cr.rectangle(
            f64::from(base_crop.x),
            f64::from(base_crop.y),
            f64::from(base_crop.w),
            f64::from(base_crop.h),
        );
        cr.clip();
        cr.set_source_pixbuf(&editor.base, 0.0, 0.0);
        let _ = cr.paint();
        let _ = cr.restore();

        for annotation in &editor.doc.annotations {
            draw_annotation(
                &cr,
                annotation,
                &editor.base_rgba,
                editor.doc.image_w,
                editor.doc.image_h,
                editor.backdrop_is_dark,
                false,
            );
        }
    }
    surface.flush();
    let stride = surface.stride() as usize;
    let data = surface.data().map_err(|e| e.to_string())?;
    let mut rgba = Vec::with_capacity((bounds.w * bounds.h * 4).max(0) as usize);
    for y in 0..bounds.h.max(0) {
        let row = y as usize * stride;
        for x in 0..bounds.w.max(0) {
            let index = row + x as usize * 4;
            let (b, g, r, a) = (data[index], data[index + 1], data[index + 2], data[index + 3]);
            rgba.extend([r, g, b, if a == 0 { 255 } else { a }]);
        }
    }
    Ok(rgba_to_pixbuf(&rgba, bounds.w, bounds.h))
}

// ---------------------------------------------------------------------------
// Finish & Path actions
// ---------------------------------------------------------------------------

fn copy_close_editor(ed: &SharedEditor) {
    commit_text_entry(ed);
    let (pixbuf, shared) = {
        let s = ed.borrow();
        match render_export(&s) {
            Ok(pixbuf) => (pixbuf, Rc::clone(&s.shared)),
            Err(error) => {
                eprintln!("Annotate export failed: {error}");
                notify("Screenshot failed", &error, None);
                return;
            }
        }
    };
    let png = match encode_png(&pixbuf) {
        Ok(png) => png,
        Err(error) => {
            notify("Screenshot failed", &error, None);
            return;
        }
    };
    let ok = copy_png_to_clipboard(&png);
    close_editor_force(ed);
    if ok {
        notify("Copied to clipboard", "Annotated capture is in the clipboard.", None);
    }
    show_card_with_saved(
        &shared,
        pixbuf,
        png,
        if ok { "Copied to clipboard" } else { "Copy failed" },
        None,
    );
}

fn save_close_editor(ed: &SharedEditor) {
    commit_text_entry(ed);
    let (pixbuf, png, shared, home) = {
        let s = ed.borrow();
        let pixbuf = match render_export(&s) {
            Ok(p) => p,
            Err(error) => {
                notify("Screenshot failed", &error, None);
                return;
            }
        };
        let png = match encode_png(&pixbuf) {
            Ok(p) => p,
            Err(error) => {
                notify("Screenshot failed", &error, None);
                return;
            }
        };
        let home = s.shared.borrow().paths.home_dir.clone();
        (pixbuf, png, Rc::clone(&s.shared), home)
    };
    let dir = crate::state::screenshot::screenshots_dir(&home);
    match crate::state::screenshot::save_bytes_atomic(&dir, &timestamp_now(), &png) {
        Ok(path) => {
            let _ = copy_png_to_clipboard(&png);
            let pretty = pretty_saved_path(&path, &home);
            notify("Saved screenshot", &format!("Saved to {pretty}"), Some(&path));
            close_editor_force(ed);
            show_card_with_saved(&shared, pixbuf, png, &format!("Saved to {pretty}"), Some(path));
        }
        Err(error) => {
            eprintln!("Annotated save failed: {error}");
            notify("Screenshot failed", &error.to_string(), None);
        }
    }
}

fn copy_path_editor(ed: &SharedEditor) {
    commit_text_entry(ed);
    let (existing, needs_save, home) = {
        let s = ed.borrow();
        let home = s.shared.borrow().paths.home_dir.clone();
        (s.saved_path.clone(), s.saved_path.is_none() || s.dirty, home)
    };
    let path = if !needs_save && let Some(path) = existing {
        path
    } else {
        let png = {
            let s = ed.borrow();
            let Ok(pixbuf) = render_export(&s) else { return };
            let Ok(png) = encode_png(&pixbuf) else { return };
            png
        };
        let dir = crate::state::screenshot::screenshots_dir(&home);
        match crate::state::screenshot::save_bytes_atomic(&dir, &timestamp_now(), &png) {
            Ok(saved) => {
                let mut s = ed.borrow_mut();
                s.saved_path = Some(saved.clone());
                s.dirty = false;
                saved
            }
            Err(error) => {
                notify("Screenshot failed", &error.to_string(), None);
                return;
            }
        }
    };
    let path_str = path.to_string_lossy().into_owned();
    let pretty = pretty_saved_path(&path, &home);
    if copy_text_to_clipboard(&path_str)
        && let Some(label) = &ed.borrow().status_label
    {
        label.set_text(&format!("Copied path: {pretty}"));
    }
}

fn save_as_editor(ed: &SharedEditor) {
    commit_text_entry(ed);
    let (pixbuf, suggested, parent, shared, home) = {
        let s = ed.borrow();
        let pixbuf = match render_export(&s) {
            Ok(p) => p,
            Err(error) => {
                notify("Screenshot failed", &error, None);
                return;
            }
        };
        let home = s.shared.borrow().paths.home_dir.clone();
        (
            pixbuf,
            format!("screenshot_{}.png", timestamp_now()),
            s.window.clone(),
            Rc::clone(&s.shared),
            home,
        )
    };
    let png = match encode_png(&pixbuf) {
        Ok(p) => p,
        Err(error) => {
            notify("Screenshot failed", &error, None);
            return;
        }
    };
    let dir = crate::state::screenshot::screenshots_dir(&home);
    let folder = gio::File::for_path(&dir);
    let dialog = gtk4::FileDialog::builder()
        .title("Save screenshot")
        .accept_label("Save")
        .initial_folder(&folder)
        .initial_name(&suggested)
        .build();
    let ed_c = Rc::clone(ed);
    dialog.save(parent.as_ref(), gio::Cancellable::NONE, move |result| {
        if let Ok(file) = result {
            let path = file.path().unwrap_or_default();
            let path = if path.extension().is_some_and(|e| e == "png") {
                path
            } else {
                path.with_extension("png")
            };
            match std::fs::write(&path, &png) {
                Ok(()) => {
                    let _ = copy_png_to_clipboard(&png);
                    let pretty = pretty_saved_path(&path, &home);
                    notify("Saved screenshot", &format!("Saved to {pretty}"), Some(&path));
                    close_editor_force(&ed_c);
                    show_card_with_saved(
                        &shared,
                        pixbuf.clone(),
                        png.clone(),
                        &format!("Saved to {pretty}"),
                        Some(path),
                    );
                }
                Err(error) => {
                    eprintln!("Save As failed: {error}");
                    notify("Screenshot failed", &error.to_string(), None);
                }
            }
        }
    });
}

// ---------------------------------------------------------------------------
// Live Text (background OCR, iOS-style ON by default when text exists)
// ---------------------------------------------------------------------------

fn refresh_live_text_view(editor: &mut EditorState) {
    let Some(doc) = editor.live_text.clone() else {
        editor.live_text_view = None;
        editor.live_view_key = None;
        return;
    };
    let redactions: Vec<Rect> = editor
        .doc
        .annotations
        .iter()
        .filter_map(|ann| match &ann.kind {
            AnnotationKind::Redact { rect, .. } | AnnotationKind::Erase { rect, .. } => Some(*rect),
            _ => None,
        })
        .collect();
    let crop = editor.doc.export_rect();
    let key = (redactions.clone(), crop);
    if editor.live_view_key.as_ref() == Some(&key) {
        return;
    }
    editor.live_view_key = Some(key);
    editor.live_text_view = Some(doc.filtered(&redactions, crop));
    if let Some(((sl, sw), (el, ew))) = editor.text_selection
        && let Some(view) = &editor.live_text_view
        && (sl >= view.lines.len()
            || el >= view.lines.len()
            || sw >= view.lines.get(sl).map_or(0, |l| l.words.len())
            || ew >= view.lines.get(el).map_or(0, |l| l.words.len()))
    {
        editor.text_selection = None;
    }
}

fn kick_live_text_ocr(ed: &SharedEditor) {
    let (state_dir, generation, rgba, width, height, cancel) = {
        let mut s = ed.borrow_mut();
        let state_dir = s.shared.borrow().paths.state_dir.clone();
        if let Some(old) = &s.ocr_cancel {
            old.store(true, Ordering::Relaxed);
        }
        s.ocr_generation += 1;
        let cancel = Arc::new(AtomicBool::new(false));
        s.ocr_cancel = Some(Arc::clone(&cancel));
        (
            state_dir,
            s.ocr_generation,
            Arc::new(s.base_rgba.clone()),
            s.doc.image_w,
            s.doc.image_h,
            cancel,
        )
    };
    let ed_c = Rc::clone(ed);
    crate::state::controls::spawn_control(
        move || live_text::recognize(&rgba, width, height, &state_dir, &cancel),
        move |doc| deliver_live_text(&ed_c, generation, doc),
    );
}

fn deliver_live_text(ed: &SharedEditor, generation: u64, doc: Option<TextDocument>) {
    let (line_count, wake) = {
        let mut s = ed.borrow_mut();
        if s.closed || s.ocr_generation != generation {
            return;
        }
        s.ocr_cancel = None;
        s.live_text = doc;
        refresh_live_text_view(&mut s);
        let lines = s.live_text_view.as_ref().map_or(0, |v| v.lines.len());
        if !s.live_text_user_toggled {
            s.live_text_visible = lines > 0;
        } else if lines == 0 {
            s.live_text_visible = false;
        }
        let wake_button = lines > 0 && s.live_text_visible && default_animations_enabled();
        if wake_button {
            s.live_pulse_until = Some(Instant::now() + std::time::Duration::from_millis(180));
        }
        (lines, wake_button)
    };
    refresh_editor_toolbar(ed);
    if line_count > 0 && wake {
        let ed_c = Rc::clone(ed);
        glib::timeout_add_local_once(std::time::Duration::from_millis(200), move || {
            queue_editor_draw(&ed_c);
        });
    }
    queue_editor_draw(ed);
}

fn toggle_live_text(ed: &SharedEditor) {
    let needs_kick = {
        let mut s = ed.borrow_mut();
        let has_text = s.live_text_view.as_ref().is_some_and(|v| !v.is_empty());
        s.live_text_user_toggled = true;
        if has_text {
            if s.live_text_visible && s.marquee_priority {
                // Re-clicking Live Text while marquee priority was active restores text selection.
                s.marquee_priority = false;
            } else {
                s.live_text_visible = !s.live_text_visible;
                if s.live_text_visible {
                    s.marquee_priority = false;
                    if s.tool != Tool::Select {
                        s.tool = Tool::Select;
                        s.crop_draft = None;
                    }
                } else {
                    s.text_selection = None;
                    s.hover_text = None;
                }
            }
        } else {
            s.live_text_visible = false;
        }
        s.live_text.is_none() && s.ocr_cancel.is_none()
    };
    if needs_kick {
        kick_live_text_ocr(ed);
    }
    refresh_editor_toolbar(ed);
    sync_crop_confirm_bar(ed);
    queue_editor_draw(ed);
}

fn live_feedback(ed: &SharedEditor, chars: usize) {
    {
        let mut s = ed.borrow_mut();
        if let Some(label) = &s.status_label {
            label.set_text(&format!("Copied to clipboard · {chars} chars"));
        }
        s.live_pulse_until = Some(Instant::now() + std::time::Duration::from_millis(180));
    }
    let ed_c = Rc::clone(ed);
    glib::timeout_add_local_once(std::time::Duration::from_millis(200), move || {
        queue_editor_draw(&ed_c);
    });
    queue_editor_draw(ed);
}

fn copy_selected_live_text(ed: &SharedEditor) -> bool {
    let text = {
        let s = ed.borrow();
        if !s.live_text_visible {
            return false;
        }
        let Some(view) = &s.live_text_view else { return false };
        let Some(selection) = s.text_selection else {
            return false;
        };
        view.span_text(selection.0, selection.1)
    };
    let Some(text) = text else { return false };
    let chars = text.chars().count();
    if !copy_text_to_clipboard(&text) {
        return false;
    }
    live_feedback(ed, chars);
    true
}

fn copy_all_live_text(ed: &SharedEditor) {
    let text = ed
        .borrow()
        .live_text_view
        .as_ref()
        .map(|view| view.full_text())
        .unwrap_or_default();
    if text.is_empty() {
        return;
    }
    let chars = text.chars().count();
    if copy_text_to_clipboard(&text) {
        live_feedback(ed, chars);
    }
}

fn draw_live_text(
    cr: &cairo::Context,
    editor: &EditorState,
    palette: &crate::config::theme::Palette,
) {
    let Some(view) = &editor.live_text_view else { return };
    if view.is_empty() || editor.tool != Tool::Select || !editor.live_text_visible {
        return;
    }
    let (pr, pg, pb) = hex_rgb(if palette.primary.is_empty() {
        "#7c6cff"
    } else {
        &palette.primary
    });
    let t = editor.transform;
    let pulse = editor
        .live_pulse_until
        .is_some_and(|until| Instant::now() < until);
    let boost = if pulse { 1.35 } else { 1.0 };
    let line_width = (1.1 / t.zoom.max(0.05)).max(0.5);
    let radius = (4.5 / t.zoom.max(0.05)).min(9.0);
    let fill_rect = |rect: PixelRect, alpha: f64| {
        crate::ui::screenshot::rounded_rect_path(
            cr,
            f64::from(rect.x) - 2.0,
            f64::from(rect.y) - 1.0,
            f64::from(rect.w) + 4.0,
            f64::from(rect.h) + 2.0,
            radius,
        );
        cr.set_source_rgba(pr, pg, pb, (alpha * boost).min(1.0));
        let _ = cr.fill();
    };
    for line in &view.lines {
        fill_rect(line.rect, 0.13);
        crate::ui::screenshot::rounded_rect_path(
            cr,
            f64::from(line.rect.x) - 2.0,
            f64::from(line.rect.y) - 1.0,
            f64::from(line.rect.w) + 4.0,
            f64::from(line.rect.h) + 2.0,
            radius,
        );
        cr.set_source_rgba(pr, pg, pb, (0.34 * boost).min(1.0));
        cr.set_line_width(line_width);
        let _ = cr.stroke();
    }
    if editor.drag.is_none()
        && let Some((line_idx, word_idx)) = editor.hover_text
        && let Some(word) = view.lines.get(line_idx).and_then(|l| l.words.get(word_idx))
    {
        fill_rect(word.rect, 0.28);
    }
    if let Some(selection) = editor.text_selection {
        for rect in view.span_rects(selection.0, selection.1) {
            fill_rect(rect, 0.42);
        }
    }
}

fn finalize_editor_cleanup(ed: &SharedEditor) {
    stop_ants_tick(ed);
    let (entry, overlay_root, shared) = {
        let mut s = ed.borrow_mut();
        if s.closed {
            return;
        }
        s.closed = true;
        if let Some(cancel) = &s.ocr_cancel {
            cancel.store(true, Ordering::Relaxed);
        }
        s.policies.clear();
        let entry = s.entry.take();
        let root = s.overlay_root.take();
        s.window.take();
        let shared = Rc::clone(&s.shared);
        (entry, root, shared)
    };
    if let (Some(entry), Some(root)) = (&entry, &overlay_root) {
        root.remove_overlay(entry);
    }
    {
        let mut inner = shared.borrow_mut();
        inner.open_editors = inner.open_editors.saturating_sub(1);
    }
    crate::ui::screenshot::maybe_quit_loop_pub(&shared);
}

fn close_editor_force(ed: &SharedEditor) {
    let window = {
        let mut s = ed.borrow_mut();
        s.allow_close = true;
        s.dirty = false;
        s.window.clone()
    };
    finalize_editor_cleanup(ed);
    if let Some(window) = window {
        window.close();
    }
}

fn queue_editor_draw(ed: &SharedEditor) {
    if let Some(canvas) = ed.borrow().canvas.clone() {
        canvas.queue_draw();
    }
}

fn is_brush_tool(tool: Tool) -> bool {
    matches!(
        tool,
        Tool::Arrow
            | Tool::Rect
            | Tool::Ellipse
            | Tool::Line
            | Tool::Pen
            | Tool::Highlighter
            | Tool::Text
            | Tool::Step
    )
}

fn refresh_editor_toolbar(ed: &SharedEditor) {
    update_zoom_label(ed);
    sync_brush_preview(ed);
    let mut s = ed.borrow_mut();
    if s.tool != Tool::Select {
        s.text_selection = None;
        s.hover_text = None;
    }
    refresh_live_text_view(&mut s);

    let has_text = s
        .live_text_view
        .as_ref()
        .is_some_and(|view| !view.is_empty());

    if let Some(button) = &s.live_text_button {
        if s.live_text_visible && has_text {
            button.add_css_class("active");
        } else {
            button.remove_css_class("active");
        }
        if has_text {
            button.remove_css_class("live-text-empty");
            let lines = s.live_text_view.as_ref().map_or(0, |v| v.lines.len());
            button.set_tooltip_text(Some(&format!(
                "Live Text ({lines} lines) — click or press X to toggle"
            )));
        } else {
            button.add_css_class("live-text-empty");
            button.set_tooltip_text(Some(if s.ocr_cancel.is_some() {
                "Scanning text…"
            } else {
                "No text detected"
            }));
        }
    }

    for (tool, button) in &s.tool_buttons {
        if *tool == s.tool {
            button.add_css_class("tool-active");
            button.add_css_class("active");
        } else {
            button.remove_css_class("tool-active");
            button.remove_css_class("active");
        }
    }
    let active_color = s.color;
    for (color, flag, area) in &s.swatches {
        let is_active = *color == active_color;
        if flag.get() != is_active {
            flag.set(is_active);
            area.queue_draw();
        }
    }

    let show_select = s.tool == Tool::Select;
    let show_brush = is_brush_tool(s.tool);
    let show_redact = s.tool == Tool::Redact;
    let show_crop = s.tool == Tool::Crop;
    if let Some(b) = &s.ctx_select_box {
        b.set_visible(show_select);
    }
    if let Some(b) = &s.ctx_brush_box {
        b.set_visible(show_brush);
    }
    if let Some(b) = &s.ctx_redact_box {
        b.set_visible(show_redact);
    }
    if let Some(b) = &s.ctx_crop_box {
        b.set_visible(show_crop);
    }

    if let Some(btn) = &s.marquee_rect_btn {
        if s.marquee_shape == MarqueeShape::Rect {
            btn.add_css_class("active");
        } else {
            btn.remove_css_class("active");
        }
    }
    if let Some(btn) = &s.marquee_ellipse_btn {
        if s.marquee_shape == MarqueeShape::Ellipse {
            btn.add_css_class("active");
        } else {
            btn.remove_css_class("active");
        }
    }
    if let Some(btn) = &s.delete_selected_btn {
        let has_ann = !s.selected.is_empty();
        let has_area = s.marquee.is_some();
        btn.set_sensitive(has_ann || has_area);
        btn.set_tooltip_text(Some(if has_ann {
            "Delete selected annotation"
        } else {
            "Delete selected area (Del)"
        }));
    }
    if let Some(btn) = &s.copy_all_text_btn {
        btn.set_visible(has_text && s.live_text_visible);
    }
    if let Some(btn) = &s.redact_pixelate_btn {
        if s.redact_mode == RedactMode::Pixelate {
            btn.add_css_class("active");
        } else {
            btn.remove_css_class("active");
        }
    }
    if let Some(btn) = &s.redact_blur_btn {
        if s.redact_mode == RedactMode::Blur {
            btn.add_css_class("active");
        } else {
            btn.remove_css_class("active");
        }
    }
    if let Some(btn) = &s.redact_solid_btn {
        if s.redact_mode == RedactMode::Solid {
            btn.add_css_class("active");
        } else {
            btn.remove_css_class("active");
        }
    }
    if let Some(label) = &s.crop_dims_label
        && let Some(draft) = s.crop_draft
    {
        label.set_text(&format!(
            "{} × {} px",
            draft.w.round() as i32,
            draft.h.round() as i32
        ));
    }

    if let Some(button) = &s.undo_button {
        button.set_sensitive(s.history.can_undo());
    }
    if let Some(button) = &s.redo_button {
        button.set_sensitive(s.history.can_redo());
    }
    if let Some(label) = &s.status_label {
        if !s.selected.is_empty() {
            let n = s.selected.len();
            label.set_text(&format!("{n} selected · Del to remove"));
        } else if let Some((_, rect)) = s.marquee {
            label.set_text(&format!(
                "Selected {} × {} px · Del to erase",
                rect.w.round() as i32,
                rect.h.round() as i32
            ));
        } else if show_crop {
            label.set_text("");
        } else if show_select && has_text && s.live_text_visible {
            let lines = s.live_text_view.as_ref().map_or(0, |v| v.lines.len());
            label.set_text(&format!("Live Text · {lines} lines"));
        } else {
            let bounds = s.doc.export_bounds();
            label.set_text(&format!("{} × {} px", bounds.w, bounds.h));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn shape_annotations_reject_degenerate_drag() {
        assert!(
            shape_annotation(
                Tool::Rect,
                (5.0, 5.0),
                (6.0, 6.0),
                [0, 0, 0],
                2.0,
                RedactMode::Pixelate,
            )
            .is_none()
        );
        assert!(
            shape_annotation(
                Tool::Arrow,
                (0.0, 0.0),
                (10.0, 0.0),
                [0, 0, 0],
                2.0,
                RedactMode::Pixelate,
            )
            .is_some()
        );
        assert!(matches!(
            shape_annotation(
                Tool::Redact,
                (0.0, 0.0),
                (10.0, 10.0),
                [0, 0, 0],
                2.0,
                RedactMode::Solid,
            )
            .expect("redact")
            .kind,
            AnnotationKind::Redact {
                mode: RedactMode::Solid,
                ..
            }
        ));
    }

    #[test]
    fn redact_export_has_no_colored_outline() {
        let (w, h) = (40, 40);
        let base_rgba: Vec<u8> = (0..(w * h)).flat_map(|_| [220u8, 220, 220, 255]).collect();
        let mut surface =
            cairo::ImageSurface::create(cairo::Format::ARgb32, w, h).expect("surface");
        {
            let cr = cairo::Context::new(&surface).expect("ctx");
            cr.set_source_rgb(220.0 / 255.0, 220.0 / 255.0, 220.0 / 255.0);
            let _ = cr.paint();
            let ann = Annotation {
                kind: AnnotationKind::Redact {
                    rect: Rect::new(10.0, 10.0, 20.0, 20.0),
                    mode: RedactMode::Solid,
                },
                color: [255, 0, 0],
                width: 4.0,
            };
            draw_annotation(&cr, &ann, &base_rgba, w, h, true, false);
        }
        surface.flush();
        let data = surface.data().expect("surface data");
        for chunk in data.chunks_exact(4) {
            let (b, g, r) = (chunk[0], chunk[1], chunk[2]);
            assert!(
                r.abs_diff(g) <= 8 && g.abs_diff(b) <= 8,
                "unexpected colored pixel ({r},{g},{b}) in exported redaction"
            );
        }
    }
}
