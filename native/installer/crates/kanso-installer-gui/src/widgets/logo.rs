//! Crisp HiDPI vector Cairo renderer for the Kanso OS geometric K mark.

use gtk4::DrawingArea;
use gtk4::prelude::*;

use kanso_installer_core::theme::ThemePalette;

use crate::style::CraftPalette;

/// Bare faceted K mark rendered in the active Kanso OS theme palette.
pub fn build_kanso_mark_bare(palette: &ThemePalette, size_px: i32, celebratory: bool) -> DrawingArea {
    let area = DrawingArea::new();
    area.set_content_width(size_px);
    area.set_content_height(size_px);
    area.set_halign(gtk4::Align::Center);
    area.set_valign(gtk4::Align::Center);

    let cp = CraftPalette::from_theme(palette);
    let (pr, pg, pb) = cp.accent_rgb();
    let (fr, fg, fb) = cp.fg_rgb();
    let (sr, sg, sb) = cp.sage_rgb();
    let (ar, ag, ab) = cp.amber_rgb();
    let mid = cp.accent_mid_rgb();
    let deep = cp.accent_deep_rgb();
    let is_light = cp.is_light;

    area.set_draw_func(move |_w, cr, width, height| {
        let s = (width.min(height) as f64) / 512.0;
        let ox = (width as f64 - 512.0 * s) * 0.5;
        let oy = (height as f64 - 512.0 * s) * 0.5;

        let _ = cr.save();
        cr.translate(ox, oy);
        cr.scale(s, s);

        if size_px >= 40 {
            let glow = cairo::RadialGradient::new(256.0, 256.0, 24.0, 256.0, 256.0, 250.0);
            if celebratory {
                glow.add_color_stop_rgba(0.0, ar, ag, ab, if is_light { 0.16 } else { 0.18 });
                glow.add_color_stop_rgba(0.5, sr, sg, sb, if is_light { 0.09 } else { 0.10 });
                glow.add_color_stop_rgba(1.0, pr, pg, pb, 0.0);
            } else {
                glow.add_color_stop_rgba(0.0, pr, pg, pb, if is_light { 0.12 } else { 0.18 });
                glow.add_color_stop_rgba(1.0, pr, pg, pb, 0.0);
            }
            let _ = cr.set_source(&glow);
            cr.rectangle(0.0, 0.0, 512.0, 512.0);
            let _ = cr.fill();
        }

        cr.translate(256.0, 256.0);
        let glyph_scale = if size_px >= 40 { 1.18 } else { 1.48 };
        cr.scale(glyph_scale, glyph_scale);
        cr.translate(-258.0, -256.0);

        draw_k_facets(cr, (pr, pg, pb), (fr, fg, fb), mid, deep);
        let _ = cr.restore();
    });
    area
}

#[allow(dead_code)]
pub fn build_kanso_logo(palette: &ThemePalette, size_px: i32) -> DrawingArea {
    build_kanso_mark_bare(palette, size_px, false)
}

pub fn draw_k_facets(
    cr: &cairo::Context,
    (pr, pg, pb): (f64, f64, f64),
    (fr, fg, fb): (f64, f64, f64),
    (mr, mg, mb): (f64, f64, f64),
    (dr, dg, db): (f64, f64, f64),
) {
    // Polygon 1: vertical pillar
    cr.move_to(118.0, 114.0);
    cr.line_to(196.0, 114.0);
    cr.line_to(196.0, 398.0);
    cr.line_to(118.0, 398.0);
    cr.close_path();
    let g1 = cairo::LinearGradient::new(118.0, 114.0, 196.0, 398.0);
    g1.add_color_stop_rgb(0.0, fr, fg, fb);
    g1.add_color_stop_rgb(1.0, pr, pg, pb);
    let _ = cr.set_source(&g1);
    let _ = cr.fill();

    // Polygon 2: upper diagonal facet
    cr.move_to(222.0, 114.0);
    cr.line_to(398.0, 114.0);
    cr.line_to(222.0, 290.0);
    cr.close_path();
    let g2 = cairo::LinearGradient::new(222.0, 114.0, 398.0, 290.0);
    g2.add_color_stop_rgb(0.0, mr, mg, mb);
    g2.add_color_stop_rgb(1.0, pr, pg, pb);
    let _ = cr.set_source(&g2);
    let _ = cr.fill();

    // Polygon 3: lower diagonal facet
    cr.move_to(302.0, 240.0);
    cr.line_to(398.0, 336.0);
    cr.line_to(398.0, 398.0);
    cr.line_to(322.0, 398.0);
    cr.line_to(238.0, 314.0);
    cr.close_path();
    let g3 = cairo::LinearGradient::new(238.0, 240.0, 398.0, 398.0);
    g3.add_color_stop_rgb(0.0, pr, pg, pb);
    g3.add_color_stop_rgb(1.0, dr, dg, db);
    let _ = cr.set_source(&g3);
    let _ = cr.fill();
}
