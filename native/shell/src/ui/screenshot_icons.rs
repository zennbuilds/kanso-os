//! Crisp Cairo vector icons, color swatches, and brush previews for the
//! native Kanso OS screenshot overlay, preview card, and editor.
//!
//! Drawing icons with Cairo using the widget's live GTK foreground color
//! guarantees pixel-sharp, theme-consistent iconography across every Kanso
//! theme (Y2K Air, Sea Glass, Dot, Cloud, Catppuccin) without depending on
//! icon-theme coverage for drawing/cropping glyphs.

use std::cell::Cell;
use std::f64::consts::PI;
use std::rc::Rc;

use gtk4::prelude::*;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ShotIcon {
    Select,
    MarqueeRect,
    MarqueeEllipse,
    Arrow,
    Rect,
    Ellipse,
    Line,
    Pen,
    Highlighter,
    Text,
    Redact,
    Step,
    Crop,
    LiveText,
    Undo,
    Redo,
    Delete,
    ZoomOut,
    ZoomIn,
    ZoomFit,
    Copy,
    Save,
    SaveAs,
    CopyPath,
    Edit,
    Close,
    Check,
    Reset,
    Monitor,
    Clock,
    Folder,
}

/// Build an icon-only GTK button whose Cairo vector glyph tracks the widget's
/// live CSS foreground color (`color` property, including `.active`/`.primary`).
pub fn icon_button(icon: ShotIcon, size: i32, tooltip: &str) -> gtk4::Button {
    let button = gtk4::Button::new();
    button.set_tooltip_text(Some(tooltip));
    button.set_child(Some(&icon_widget(icon, size)));
    button
}

pub fn icon_widget(icon: ShotIcon, size: i32) -> gtk4::DrawingArea {
    let area = gtk4::DrawingArea::new();
    area.set_content_width(size);
    area.set_content_height(size);
    area.set_valign(gtk4::Align::Center);
    area.set_halign(gtk4::Align::Center);
    area.set_draw_func(move |widget, cr, w, h| {
        let rgba = widget.color();
        cr.set_source_rgba(
            f64::from(rgba.red()),
            f64::from(rgba.green()),
            f64::from(rgba.blue()),
            f64::from(rgba.alpha()),
        );
        let side = f64::from(w.min(h).max(1));
        let ox = (f64::from(w) - side) / 2.0;
        let oy = (f64::from(h) - side) / 2.0;
        let _ = cr.save();
        cr.translate(ox, oy);
        // Normalize onto a 20×20 icon grid.
        let s = side / 20.0;
        cr.scale(s, s);
        cr.set_line_cap(cairo::LineCap::Round);
        cr.set_line_join(cairo::LineJoin::Round);
        cr.set_line_width(1.75);
        draw_icon_glyph(cr, icon);
        let _ = cr.restore();
    });
    area
}

/// Self-contained colored circular swatch button with a mathematically
/// circular active ring drawn directly in Cairo (never oval on any GTK theme).
pub fn color_swatch_button(color: [u8; 3]) -> (gtk4::Button, Rc<Cell<bool>>, gtk4::DrawingArea) {
    let active = Rc::new(Cell::new(false));
    let button = gtk4::Button::new();
    button.add_css_class("kanso-shot-swatch");
    button.set_halign(gtk4::Align::Center);
    button.set_valign(gtk4::Align::Center);
    let hex = format!("#{:02x}{:02x}{:02x}", color[0], color[1], color[2]);
    button.set_tooltip_text(Some(&hex));
    let area = gtk4::DrawingArea::new();
    area.set_content_width(26);
    area.set_content_height(26);
    area.set_valign(gtk4::Align::Center);
    area.set_halign(gtk4::Align::Center);
    let active_draw = Rc::clone(&active);
    area.set_draw_func(move |widget, cr, w, h| {
        let side = f64::from(w.min(h).max(1));
        let cx = f64::from(w) / 2.0;
        let cy = f64::from(h) / 2.0;
        let outer_r = (side / 2.0 - 1.5).max(6.0);
        let fill_r = (outer_r - 3.5).max(4.0);
        if active_draw.get() {
            let fg = widget.color();
            cr.arc(cx, cy, outer_r, 0.0, 2.0 * PI);
            cr.set_source_rgba(
                f64::from(fg.red()),
                f64::from(fg.green()),
                f64::from(fg.blue()),
                0.92,
            );
            cr.set_line_width(2.0);
            let _ = cr.stroke();
        }
        let (cr_r, cr_g, cr_b) = (
            f64::from(color[0]) / 255.0,
            f64::from(color[1]) / 255.0,
            f64::from(color[2]) / 255.0,
        );
        cr.arc(cx, cy, fill_r, 0.0, 2.0 * PI);
        cr.set_source_rgba(cr_r, cr_g, cr_b, 1.0);
        let _ = cr.fill_preserve();
        let luma = 0.2126 * cr_r + 0.7152 * cr_g + 0.0722 * cr_b;
        if luma > 0.75 {
            cr.set_source_rgba(0.0, 0.0, 0.0, 0.28);
        } else {
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.22);
        }
        cr.set_line_width(1.0);
        let _ = cr.stroke();
    });
    button.set_child(Some(&area));
    (button, active, area)
}

/// Live brush preview dot whose diameter and fill color track the active
/// stroke width and color.
pub fn brush_preview_widget(
    initial_color: [u8; 3],
    initial_width: f64,
) -> (gtk4::DrawingArea, Rc<Cell<([u8; 3], f64)>>) {
    let state = Rc::new(Cell::new((initial_color, initial_width)));
    let area = gtk4::DrawingArea::new();
    area.set_content_width(28);
    area.set_content_height(28);
    area.set_valign(gtk4::Align::Center);
    area.set_halign(gtk4::Align::Center);
    area.set_tooltip_text(Some("Active brush color and size"));
    let state_draw = Rc::clone(&state);
    area.set_draw_func(move |widget, cr, w, h| {
        let (color, width) = state_draw.get();
        let cx = f64::from(w) / 2.0;
        let cy = f64::from(h) / 2.0;
        let max_r = (f64::from(w.min(h)) / 2.0 - 2.5).max(4.0);
        // Map stroke width (1.5..16.0) onto a crisp visible radius (2.5..max_r).
        let t = ((width - 1.5) / 14.5).clamp(0.0, 1.0);
        let r = 2.5 + t * (max_r - 2.5);
        // Faint container disc so even tiny 1.5px dots read as an intentional preview.
        let fg = widget.color();
        cr.arc(cx, cy, max_r + 1.0, 0.0, 2.0 * PI);
        cr.set_source_rgba(
            f64::from(fg.red()),
            f64::from(fg.green()),
            f64::from(fg.blue()),
            0.08,
        );
        let _ = cr.fill();

        let (cr_r, cr_g, cr_b) = (
            f64::from(color[0]) / 255.0,
            f64::from(color[1]) / 255.0,
            f64::from(color[2]) / 255.0,
        );
        cr.arc(cx, cy, r, 0.0, 2.0 * PI);
        cr.set_source_rgba(cr_r, cr_g, cr_b, 1.0);
        let _ = cr.fill_preserve();
        let luma = 0.2126 * cr_r + 0.7152 * cr_g + 0.0722 * cr_b;
        if luma > 0.78 {
            cr.set_source_rgba(0.0, 0.0, 0.0, 0.30);
        } else {
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.22);
        }
        cr.set_line_width(1.0);
        let _ = cr.stroke();
    });
    (area, state)
}

fn draw_icon_glyph(cr: &cairo::Context, icon: ShotIcon) {
    match icon {
        ShotIcon::Select => {
            // Classic pointer arrow
            cr.move_to(5.0, 3.0);
            cr.line_to(5.0, 15.5);
            cr.line_to(8.8, 12.2);
            cr.line_to(11.6, 17.2);
            cr.line_to(13.6, 16.1);
            cr.line_to(10.8, 11.2);
            cr.line_to(15.5, 11.2);
            cr.close_path();
            let _ = cr.stroke();
        }
        ShotIcon::MarqueeRect => {
            cr.set_dash(&[2.4, 2.2], 0.0);
            cr.rectangle(3.2, 4.2, 13.6, 11.6);
            let _ = cr.stroke();
            cr.set_dash(&[], 0.0);
        }
        ShotIcon::MarqueeEllipse => {
            cr.set_dash(&[2.3, 2.2], 0.0);
            let _ = cr.save();
            cr.translate(10.0, 10.0);
            cr.scale(6.8, 5.6);
            cr.arc(0.0, 0.0, 1.0, 0.0, 2.0 * PI);
            let _ = cr.restore();
            let _ = cr.stroke();
            cr.set_dash(&[], 0.0);
        }
        ShotIcon::Arrow => {
            cr.move_to(4.5, 15.5);
            cr.line_to(15.5, 4.5);
            let _ = cr.stroke();
            cr.move_to(8.5, 4.5);
            cr.line_to(15.5, 4.5);
            cr.line_to(15.5, 11.5);
            let _ = cr.stroke();
        }
        ShotIcon::Rect => {
            cr.rectangle(3.5, 5.0, 13.0, 10.0);
            let _ = cr.stroke();
        }
        ShotIcon::Ellipse => {
            let _ = cr.save();
            cr.translate(10.0, 10.0);
            cr.scale(6.8, 5.4);
            cr.arc(0.0, 0.0, 1.0, 0.0, 2.0 * PI);
            let _ = cr.restore();
            let _ = cr.stroke();
        }
        ShotIcon::Line => {
            cr.move_to(4.0, 15.5);
            cr.line_to(16.0, 4.5);
            let _ = cr.stroke();
        }
        ShotIcon::Pen => {
            // Diagonal stylus nib
            cr.move_to(13.5, 3.5);
            cr.line_to(16.5, 6.5);
            cr.line_to(7.5, 15.5);
            cr.line_to(3.8, 16.2);
            cr.line_to(4.5, 12.5);
            cr.close_path();
            let _ = cr.stroke();
        }
        ShotIcon::Highlighter => {
            // Chisel tip + broad stroke line underneath
            cr.move_to(12.2, 3.4);
            cr.line_to(16.2, 7.4);
            cr.line_to(9.5, 14.1);
            cr.line_to(5.5, 10.1);
            cr.close_path();
            let _ = cr.stroke();
            cr.move_to(3.8, 16.6);
            cr.line_to(15.8, 16.6);
            cr.set_line_width(2.4);
            let _ = cr.stroke();
        }
        ShotIcon::Text => {
            // Crisp serif-style T
            cr.move_to(4.5, 5.0);
            cr.line_to(15.5, 5.0);
            cr.move_to(10.0, 5.0);
            cr.line_to(10.0, 16.0);
            cr.move_to(7.5, 16.0);
            cr.line_to(12.5, 16.0);
            let _ = cr.stroke();
        }
        ShotIcon::Redact => {
            // 3x3 pixel-mosaic / checkerboard privacy icon
            let cells = [
                (4.0, 4.0),
                (12.0, 4.0),
                (8.0, 8.0),
                (4.0, 12.0),
                (12.0, 12.0),
            ];
            for (x, y) in cells {
                cr.rectangle(x, y, 4.0, 4.0);
                let _ = cr.fill();
            }
            cr.set_line_width(1.3);
            cr.rectangle(3.5, 3.5, 13.0, 13.0);
            let _ = cr.stroke();
        }
        ShotIcon::Step => {
            // Circled "1" callout badge
            cr.arc(10.0, 10.0, 7.0, 0.0, 2.0 * PI);
            let _ = cr.stroke();
            cr.move_to(8.8, 7.6);
            cr.line_to(10.3, 6.4);
            cr.line_to(10.3, 13.6);
            cr.move_to(8.4, 13.6);
            cr.line_to(12.0, 13.6);
            let _ = cr.stroke();
        }
        ShotIcon::Crop => {
            // Classic overlapping L-brackets
            cr.move_to(6.2, 3.0);
            cr.line_to(6.2, 13.8);
            cr.line_to(17.0, 13.8);
            let _ = cr.stroke();
            cr.move_to(3.0, 6.2);
            cr.line_to(13.8, 6.2);
            cr.line_to(13.8, 17.0);
            let _ = cr.stroke();
        }
        ShotIcon::LiveText => {
            // iOS-style viewfinder corners + 3 text lines inside
            let m = 3.2;
            let k = 3.2;
            // TL
            cr.move_to(m, m + k);
            cr.line_to(m, m);
            cr.line_to(m + k, m);
            // TR
            cr.move_to(20.0 - m - k, m);
            cr.line_to(20.0 - m, m);
            cr.line_to(20.0 - m, m + k);
            // BL
            cr.move_to(m, 20.0 - m - k);
            cr.line_to(m, 20.0 - m);
            cr.line_to(m + k, 20.0 - m);
            // BR
            cr.move_to(20.0 - m - k, 20.0 - m);
            cr.line_to(20.0 - m, 20.0 - m);
            cr.line_to(20.0 - m, 20.0 - m - k);
            let _ = cr.stroke();
            // 3 crisp text lines
            cr.set_line_width(1.6);
            cr.move_to(6.4, 7.6);
            cr.line_to(13.6, 7.6);
            cr.move_to(6.4, 10.4);
            cr.line_to(13.6, 10.4);
            cr.move_to(6.4, 13.2);
            cr.line_to(11.2, 13.2);
            let _ = cr.stroke();
        }
        ShotIcon::Undo => {
            cr.move_to(7.5, 5.2);
            cr.line_to(4.0, 8.5);
            cr.line_to(7.5, 11.8);
            let _ = cr.stroke();
            cr.move_to(4.6, 8.5);
            cr.line_to(12.2, 8.5);
            cr.arc(12.2, 12.0, 3.5, -PI / 2.0, PI / 2.0);
            cr.line_to(9.5, 15.5);
            let _ = cr.stroke();
        }
        ShotIcon::Redo => {
            cr.move_to(12.5, 5.2);
            cr.line_to(16.0, 8.5);
            cr.line_to(12.5, 11.8);
            let _ = cr.stroke();
            cr.move_to(15.4, 8.5);
            cr.line_to(7.8, 8.5);
            cr.arc_negative(7.8, 12.0, 3.5, -PI / 2.0, PI / 2.0);
            cr.line_to(10.5, 15.5);
            let _ = cr.stroke();
        }
        ShotIcon::Delete => {
            // Trash bin
            cr.move_to(4.2, 6.2);
            cr.line_to(15.8, 6.2);
            cr.move_to(7.8, 6.2);
            cr.line_to(8.4, 4.0);
            cr.line_to(11.6, 4.0);
            cr.line_to(12.2, 6.2);
            cr.move_to(5.8, 6.2);
            cr.line_to(6.5, 16.0);
            cr.line_to(13.5, 16.0);
            cr.line_to(14.2, 6.2);
            cr.move_to(8.6, 9.2);
            cr.line_to(8.6, 13.4);
            cr.move_to(11.4, 9.2);
            cr.line_to(11.4, 13.4);
            let _ = cr.stroke();
        }
        ShotIcon::ZoomOut => {
            cr.move_to(5.2, 10.0);
            cr.line_to(14.8, 10.0);
            let _ = cr.stroke();
        }
        ShotIcon::ZoomIn => {
            cr.move_to(5.2, 10.0);
            cr.line_to(14.8, 10.0);
            cr.move_to(10.0, 5.2);
            cr.line_to(10.0, 14.8);
            let _ = cr.stroke();
        }
        ShotIcon::ZoomFit => {
            // Expand-to-fit four corner chevrons
            cr.move_to(4.0, 7.5);
            cr.line_to(4.0, 4.0);
            cr.line_to(7.5, 4.0);
            cr.move_to(12.5, 4.0);
            cr.line_to(16.0, 4.0);
            cr.line_to(16.0, 7.5);
            cr.move_to(4.0, 12.5);
            cr.line_to(4.0, 16.0);
            cr.line_to(7.5, 16.0);
            cr.move_to(12.5, 16.0);
            cr.line_to(16.0, 16.0);
            cr.line_to(16.0, 12.5);
            let _ = cr.stroke();
        }
        ShotIcon::Copy => {
            // Overlapping rectangles
            cr.rectangle(7.2, 6.8, 8.6, 9.8);
            let _ = cr.stroke();
            cr.move_to(12.5, 6.8);
            cr.line_to(12.5, 3.8);
            cr.line_to(4.4, 3.8);
            cr.line_to(4.4, 13.2);
            cr.line_to(7.2, 13.2);
            let _ = cr.stroke();
        }
        ShotIcon::Save => {
            // Crisp download / save tray
            cr.move_to(10.0, 3.5);
            cr.line_to(10.0, 12.5);
            cr.move_to(6.8, 9.6);
            cr.line_to(10.0, 12.8);
            cr.line_to(13.2, 9.6);
            cr.move_to(4.0, 13.4);
            cr.line_to(4.0, 16.2);
            cr.line_to(16.0, 16.2);
            cr.line_to(16.0, 13.4);
            let _ = cr.stroke();
        }
        ShotIcon::SaveAs => {
            // Document + small plus/pencil corner
            cr.move_to(12.0, 3.5);
            cr.line_to(5.0, 3.5);
            cr.line_to(5.0, 16.5);
            cr.line_to(15.0, 16.5);
            cr.line_to(15.0, 7.2);
            cr.close_path();
            let _ = cr.stroke();
            cr.move_to(12.0, 3.5);
            cr.line_to(12.0, 7.2);
            cr.line_to(15.0, 7.2);
            let _ = cr.stroke();
            cr.move_to(7.6, 11.8);
            cr.line_to(12.4, 11.8);
            cr.move_to(10.0, 9.4);
            cr.line_to(10.0, 14.2);
            let _ = cr.stroke();
        }
        ShotIcon::CopyPath => {
            // Link / file-path glyph
            cr.move_to(8.5, 11.5);
            cr.line_to(11.5, 8.5);
            cr.move_to(10.5, 6.5);
            cr.line_to(12.3, 4.7);
            cr.arc(14.0, 6.4, 2.4, -3.0 * PI / 4.0, PI / 4.0);
            cr.line_to(13.5, 9.5);
            cr.move_to(9.5, 13.5);
            cr.line_to(7.7, 15.3);
            cr.arc(6.0, 13.6, 2.4, PI / 4.0, 5.0 * PI / 4.0);
            cr.line_to(6.5, 10.5);
            let _ = cr.stroke();
        }
        ShotIcon::Edit => {
            // Square frame + pencil editing it
            cr.move_to(10.5, 4.4);
            cr.line_to(4.6, 4.4);
            cr.line_to(4.6, 15.6);
            cr.line_to(15.6, 15.6);
            cr.line_to(15.6, 9.8);
            let _ = cr.stroke();
            cr.move_to(14.5, 3.8);
            cr.line_to(16.6, 5.9);
            cr.line_to(10.4, 12.1);
            cr.line_to(8.0, 12.4);
            cr.line_to(8.3, 10.0);
            cr.close_path();
            let _ = cr.stroke();
        }
        ShotIcon::Close => {
            cr.move_to(5.5, 5.5);
            cr.line_to(14.5, 14.5);
            cr.move_to(14.5, 5.5);
            cr.line_to(5.5, 14.5);
            let _ = cr.stroke();
        }
        ShotIcon::Check => {
            cr.set_line_width(2.2);
            cr.move_to(4.2, 10.4);
            cr.line_to(8.2, 14.4);
            cr.line_to(15.8, 5.8);
            let _ = cr.stroke();
        }
        ShotIcon::Reset => {
            // Circular counter-clockwise arrow
            cr.arc(10.0, 10.2, 5.6, -PI * 0.72, PI * 1.15);
            let _ = cr.stroke();
            cr.move_to(5.0, 4.2);
            cr.line_to(5.6, 7.8);
            cr.line_to(9.2, 7.2);
            let _ = cr.stroke();
        }
        ShotIcon::Monitor => {
            cr.rectangle(3.2, 4.2, 13.6, 9.2);
            cr.move_to(10.0, 13.4);
            cr.line_to(10.0, 16.2);
            cr.move_to(6.8, 16.2);
            cr.line_to(13.2, 16.2);
            let _ = cr.stroke();
        }
        ShotIcon::Clock => {
            cr.arc(10.0, 10.0, 6.6, 0.0, 2.0 * PI);
            cr.move_to(10.0, 6.2);
            cr.line_to(10.0, 10.2);
            cr.line_to(12.8, 11.8);
            let _ = cr.stroke();
        }
        ShotIcon::Folder => {
            // Classic crisp folder outline with top-left tab
            cr.move_to(3.0, 6.2);
            cr.line_to(3.0, 15.2);
            cr.line_to(17.0, 15.2);
            cr.line_to(17.0, 7.6);
            cr.line_to(10.2, 7.6);
            cr.line_to(8.4, 5.2);
            cr.line_to(3.8, 5.2);
            cr.close_path();
            let _ = cr.stroke();
        }
    }
}
