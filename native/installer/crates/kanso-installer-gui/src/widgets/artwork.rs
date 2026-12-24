//! Bespoke Cairo vector micro-art for Kanso OS installer:
//! 1. Desktop vignette (~336×192px) on Welcome showing a warm Kyoto sunset/twilight
//!    wallpaper, minimalist top bar, and two gracefully tiled frosted Hyprland windows.
//! 2. 4 unique feature illustration tiles (116×86px) on Installing Discover slides.
//! 3. Joyful golden-sage celebration medallion on Complete.

use std::cell::Cell;
use std::f64::consts::{FRAC_PI_2, PI, TAU};
use std::rc::Rc;

use gtk4::prelude::*;
use gtk4::{Align, DrawingArea};

use kanso_installer_core::theme::ThemePalette;

use crate::style::{CraftPalette, mix_rgb};
use crate::widgets::logo::draw_k_facets;

fn rounded_rect(cr: &cairo::Context, x: f64, y: f64, w: f64, h: f64, r: f64) {
    let rad = r.min(w * 0.5).min(h * 0.5).max(0.0);
    cr.new_sub_path();
    cr.arc(x + w - rad, y + rad, rad, -FRAC_PI_2, 0.0);
    cr.arc(x + w - rad, y + h - rad, rad, 0.0, FRAC_PI_2);
    cr.arc(x + rad, y + h - rad, rad, FRAC_PI_2, PI);
    cr.arc(x + rad, y + rad, rad, PI, 3.0 * FRAC_PI_2);
    cr.close_path();
}

fn draw_sparkle(cr: &cairo::Context, cx: f64, cy: f64, r: f64) {
    let k = r * 0.28;
    cr.new_path();
    cr.move_to(cx, cy - r);
    cr.curve_to(cx + k, cy - k, cx + k, cy - k, cx + r, cy);
    cr.curve_to(cx + k, cy + k, cx + k, cy + k, cx, cy + r);
    cr.curve_to(cx - k, cy + k, cx - k, cy + k, cx - r, cy);
    cr.curve_to(cx - k, cy - k, cx - k, cy - k, cx, cy - r);
    cr.close_path();
    let _ = cr.fill();
}

/// Welcome hero desktop preview frame (~336×192px) displaying a serene Kanso OS desktop.
pub fn build_desktop_vignette(palette: &ThemePalette, width_px: i32, height_px: i32) -> DrawingArea {
    let area = DrawingArea::new();
    // Add modest padding around the frame so soft ambient elevation shadows never clip.
    let pad = 16;
    area.set_content_width(width_px + pad * 2);
    area.set_content_height(height_px + pad * 2);
    area.set_halign(Align::Center);
    area.set_valign(Align::Center);

    let cp = CraftPalette::from_theme(palette);
    let is_light = cp.is_light;
    let bg_rgb = cp.bg_rgb();
    let surf_rgb = cp.surface_rgb();
    let (ar, ag, ab) = cp.accent_rgb();
    let (sr, sg, sb) = cp.sage_rgb();
    let (mr, mg, mb) = cp.amber_rgb();
    let fg_k = cp.fg_rgb();
    let mid_k = cp.accent_mid_rgb();
    let deep_k = cp.accent_deep_rgb();
    let sky_top = if is_light {
        mix_rgb((ar, ag, ab), bg_rgb, 0.25)
    } else {
        mix_rgb(bg_rgb, surf_rgb, 0.35)
    };
    let sky_mid = if is_light {
        mix_rgb((ar, ag, ab), (1.0, 1.0, 1.0), 0.58)
    } else {
        mix_rgb(surf_rgb, (ar, ag, ab), 0.24)
    };
    let sky_low = if is_light {
        mix_rgb(bg_rgb, (mr, mg, mb), 0.22)
    } else {
        mix_rgb(surf_rgb, (mr, mg, mb), 0.22)
    };
    let sky_bot = if is_light {
        mix_rgb(bg_rgb, (ar, ag, ab), 0.14)
    } else {
        mix_rgb(bg_rgb, (ar, ag, ab), 0.16)
    };
    let ridge_far = mix_rgb(bg_rgb, (ar, ag, ab), if is_light { 0.42 } else { 0.22 });
    let ridge_mid = mix_rgb(bg_rgb, (ar, ag, ab), if is_light { 0.62 } else { 0.14 });
    let ridge_near = mix_rgb(deep_k, bg_rgb, if is_light { 0.28 } else { 0.55 });

    area.set_draw_func(move |_w, cr, w, h| {
        let p = pad as f64;
        let fw = (w as f64 - p * 2.0).max(40.0);
        let fh = (h as f64 - p * 2.0).max(40.0);
        let x0 = p;
        let y0 = p - 3.0;
        let r = 14.0;

        // Grounded layered ambient shadow beneath the floating display card
        for (dy, spread, alpha) in [
            (11.0, 5.0, if is_light { 0.055 } else { 0.16 }),
            (6.0, 2.5, if is_light { 0.075 } else { 0.22 }),
            (2.0, 0.5, if is_light { 0.07 } else { 0.24 }),
        ] {
            rounded_rect(cr, x0 - spread, y0 + dy, fw + spread * 2.0, fh, r + spread * 0.6);
            if is_light {
                cr.set_source_rgba(0.14, 0.11, 0.07, alpha);
            } else {
                cr.set_source_rgba(0.0, 0.0, 0.0, alpha);
            }
            let _ = cr.fill();
        }

        // Clip all wallpaper + top bar + windows inside rounded display frame
        let _ = cr.save();
        rounded_rect(cr, x0, y0, fw, fh, r);
        cr.clip();

        // --- Wallpaper derived dynamically from active theme ---
        let sky = cairo::LinearGradient::new(x0, y0, x0 + fw * 0.35, y0 + fh);
        sky.add_color_stop_rgb(0.0, sky_top.0, sky_top.1, sky_top.2);
        sky.add_color_stop_rgb(0.44, sky_mid.0, sky_mid.1, sky_mid.2);
        sky.add_color_stop_rgb(0.78, sky_low.0, sky_low.1, sky_low.2);
        sky.add_color_stop_rgb(1.0, sky_bot.0, sky_bot.1, sky_bot.2);
        let _ = cr.set_source(&sky);
        cr.rectangle(x0, y0, fw, fh);
        let _ = cr.fill();

        // Sun / moon glow softly positioned above the mountain pass
        let sx = x0 + fw * 0.74;
        let sy = y0 + fh * 0.36;
        let sun_halo = cairo::RadialGradient::new(sx, sy, 4.0, sx, sy, 76.0);
        if is_light {
            sun_halo.add_color_stop_rgba(0.0, 1.0, 0.96, 0.85, 0.80);
            sun_halo.add_color_stop_rgba(0.45, 0.98, 0.84, 0.62, 0.30);
            sun_halo.add_color_stop_rgba(1.0, 0.98, 0.84, 0.62, 0.0);
        } else {
            sun_halo.add_color_stop_rgba(0.0, 0.98, 0.84, 0.64, 0.35);
            sun_halo.add_color_stop_rgba(0.5, 0.84, 0.62, 0.42, 0.12);
            sun_halo.add_color_stop_rgba(1.0, 0.84, 0.62, 0.42, 0.0);
        }
        let _ = cr.set_source(&sun_halo);
        cr.rectangle(x0, y0, fw, fh);
        let _ = cr.fill();

        // Disc
        cr.arc(sx, sy, if is_light { 17.0 } else { 11.5 }, 0.0, TAU);
        if is_light {
            cr.set_source_rgba(1.0, 0.97, 0.89, 0.92);
            let _ = cr.fill();
        } else {
            cr.set_source_rgba(0.96, 0.91, 0.80, 0.88);
            let _ = cr.fill();
            // Crisp twilight crescent cutout
            cr.arc(sx + 4.5, sy - 2.5, 10.0, 0.0, TAU);
            cr.set_source_rgba(0.115, 0.210, 0.275, 0.98);
            let _ = cr.fill();
            // Subtle stars in dark sky
            for (stx, sty, str_, sta) in [
                (0.18, 0.22, 1.3, 0.65),
                (0.32, 0.17, 1.0, 0.45),
                (0.55, 0.20, 1.1, 0.55),
                (0.86, 0.19, 1.2, 0.50),
                (0.64, 0.29, 0.9, 0.40),
            ] {
                cr.arc(x0 + fw * stx, y0 + fh * sty, str_, 0.0, TAU);
                cr.set_source_rgba(0.98, 0.95, 0.88, sta);
                let _ = cr.fill();
            }
        }

        // Far misty Kyoto mountain ridge
        cr.move_to(x0, y0 + fh);
        cr.line_to(x0, y0 + fh * 0.63);
        cr.curve_to(
            x0 + fw * 0.20, y0 + fh * 0.48,
            x0 + fw * 0.36, y0 + fh * 0.56,
            x0 + fw * 0.54, y0 + fh * 0.62,
        );
        cr.curve_to(
            x0 + fw * 0.72, y0 + fh * 0.68,
            x0 + fw * 0.86, y0 + fh * 0.51,
            x0 + fw, y0 + fh * 0.57,
        );
        cr.line_to(x0 + fw, y0 + fh);
        cr.close_path();
        cr.set_source_rgba(ridge_far.0, ridge_far.1, ridge_far.2, if is_light { 0.46 } else { 0.66 });
        let _ = cr.fill();

        // Mid ridge
        cr.move_to(x0, y0 + fh);
        cr.line_to(x0, y0 + fh * 0.73);
        cr.curve_to(
            x0 + fw * 0.18, y0 + fh * 0.65,
            x0 + fw * 0.38, y0 + fh * 0.74,
            x0 + fw * 0.56, y0 + fh * 0.71,
        );
        cr.curve_to(
            x0 + fw * 0.76, y0 + fh * 0.67,
            x0 + fw * 0.89, y0 + fh * 0.74,
            x0 + fw, y0 + fh * 0.69,
        );
        cr.line_to(x0 + fw, y0 + fh);
        cr.close_path();
        cr.set_source_rgba(ridge_mid.0, ridge_mid.1, ridge_mid.2, if is_light { 0.64 } else { 0.82 });
        let _ = cr.fill();

        // Foreground water/ridge reflection band
        cr.move_to(x0, y0 + fh);
        cr.line_to(x0, y0 + fh * 0.84);
        cr.curve_to(
            x0 + fw * 0.26, y0 + fh * 0.80,
            x0 + fw * 0.52, y0 + fh * 0.87,
            x0 + fw, y0 + fh * 0.81,
        );
        cr.line_to(x0 + fw, y0 + fh);
        cr.close_path();
        cr.set_source_rgba(ridge_near.0, ridge_near.1, ridge_near.2, if is_light { 0.86 } else { 0.94 });
        let _ = cr.fill();

        // --- Minimalist Kanso OS Top Bar ---
        let bar_h = 20.0;
        let bar_pad = 8.0;
        rounded_rect(cr, x0 + bar_pad, y0 + 7.0, fw - bar_pad * 2.0, bar_h, 10.0);
        if is_light {
            cr.set_source_rgba(0.99, 0.98, 0.96, 0.82);
        } else {
            cr.set_source_rgba(0.09, 0.12, 0.16, 0.80);
        }
        let _ = cr.fill_preserve();
        cr.set_line_width(0.8);
        if is_light {
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.72);
        } else {
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.12);
        }
        let _ = cr.stroke();

        // Tiny K emblem on left of top bar
        let _ = cr.save();
        cr.translate(x0 + 18.0, y0 + 11.2);
        let ks = 11.5 / 320.0;
        cr.scale(ks, ks);
        cr.translate(-105.0, -100.0);
        draw_k_facets(cr, (ar, ag, ab), fg_k, mid_k, deep_k);
        let _ = cr.restore();

        // Workspace pills (active elongated pill in accent)
        let mut wx = x0 + 36.0;
        for idx in 0..4 {
            let dot_w = if idx == 0 { 13.0 } else { 4.5 };
            rounded_rect(cr, wx, y0 + 14.8, dot_w, 4.5, 2.25);
            if idx == 0 {
                cr.set_source_rgba(ar, ag, ab, 0.95);
            } else if is_light {
                cr.set_source_rgba(0.11, 0.10, 0.09, 0.24);
            } else {
                cr.set_source_rgba(0.95, 0.94, 0.91, 0.26);
            }
            let _ = cr.fill();
            wx += dot_w + 4.0;
        }

        // Centered clock in top bar
        cr.select_font_face("Inter", cairo::FontSlant::Normal, cairo::FontWeight::Bold);
        cr.set_font_size(8.6);
        let clock_str = if is_light { "09:41" } else { "20:18" };
        if let Ok(ext) = cr.text_extents(clock_str) {
            cr.move_to(x0 + (fw - ext.width()) * 0.5, y0 + 20.1);
            if is_light {
                cr.set_source_rgba(0.12, 0.11, 0.09, 0.86);
            } else {
                cr.set_source_rgba(0.95, 0.94, 0.91, 0.88);
            }
            let _ = cr.show_text(clock_str);
        }

        // Right-side status glyphs (subtle wifi dot + battery capsule)
        rounded_rect(cr, x0 + fw - 33.0, y0 + 14.2, 14.0, 5.8, 2.0);
        cr.set_source_rgba(sr, sg, sb, 0.90);
        let _ = cr.fill();
        rounded_rect(cr, x0 + fw - 44.0, y0 + 14.8, 5.5, 4.6, 2.3);
        if is_light {
            cr.set_source_rgba(0.11, 0.10, 0.09, 0.36);
        } else {
            cr.set_source_rgba(0.95, 0.94, 0.91, 0.42);
        }
        let _ = cr.fill();

        // --- Two gracefully tiled frosted Hyprland windows ---
        let win_top = y0 + 36.0;
        let win_h = fh - 48.0;
        let gap = 10.0;
        let w_left_w = (fw - bar_pad * 2.0 - gap) * 0.58;
        let w_right_x = x0 + bar_pad + w_left_w + gap;
        let w_right_w = fw - bar_pad * 2.0 - gap - w_left_w;

        // Window 1 (left): calm frosted Studio / Notes window
        draw_frosted_window(cr, x0 + bar_pad, win_top, w_left_w, win_h, 10.0, is_light);
        // Subtle header chrome inside left window
        for (i, rgb) in [
            (mr, mg, mb),
            (sr, sg, sb),
            (ar, ag, ab),
        ]
        .iter()
        .enumerate()
        {
            cr.arc(x0 + bar_pad + 13.0 + (i as f64) * 9.0, win_top + 12.0, 2.5, 0.0, TAU);
            cr.set_source_rgba(rgb.0, rgb.1, rgb.2, 0.78);
            let _ = cr.fill();
        }
        // Subtle top-right accent pill inside window
        rounded_rect(cr, x0 + bar_pad + w_left_w - 40.0, win_top + 8.5, 29.0, 7.0, 3.5);
        cr.set_source_rgba(ar, ag, ab, 0.24);
        let _ = cr.fill();

        // Warm miniature image swatch inside window 1
        let sw_x = x0 + bar_pad + 12.0;
        let sw_y = win_top + 25.0;
        let sw_w = w_left_w - 24.0;
        let sw_h = 46.0;
        rounded_rect(cr, sw_x, sw_y, sw_w, sw_h, 6.0);
        let sw_grad = cairo::LinearGradient::new(sw_x, sw_y, sw_x + sw_w, sw_y + sw_h);
        if is_light {
            sw_grad.add_color_stop_rgba(0.0, ar, ag, ab, 0.22);
            sw_grad.add_color_stop_rgba(0.6, mr, mg, mb, 0.20);
            sw_grad.add_color_stop_rgba(1.0, sr, sg, sb, 0.22);
        } else {
            sw_grad.add_color_stop_rgba(0.0, ar, ag, ab, 0.26);
            sw_grad.add_color_stop_rgba(0.65, 0.56, 0.36, 0.30, 0.26);
            sw_grad.add_color_stop_rgba(1.0, sr, sg, sb, 0.20);
        }
        let _ = cr.set_source(&sw_grad);
        let _ = cr.fill();

        // Tiny K emblem resting peacefully inside the preview card
        let _ = cr.save();
        cr.translate(sw_x + sw_w * 0.5 - 12.0, sw_y + 11.0);
        let ks2 = 24.0 / 320.0;
        cr.scale(ks2, ks2);
        cr.translate(-105.0, -100.0);
        draw_k_facets(cr, (ar, ag, ab), fg_k, mid_k, deep_k);
        let _ = cr.restore();

        // Clean abstract editorial skeleton lines beneath swatch
        let line_ink = if is_light {
            (0.11, 0.10, 0.09)
        } else {
            (0.95, 0.94, 0.91)
        };
        rounded_rect(cr, sw_x, sw_y + 56.0, sw_w * 0.62, 6.0, 3.0);
        cr.set_source_rgba(line_ink.0, line_ink.1, line_ink.2, 0.42);
        let _ = cr.fill();

        rounded_rect(cr, sw_x, sw_y + 68.0, sw_w * 0.88, 4.0, 2.0);
        cr.set_source_rgba(line_ink.0, line_ink.1, line_ink.2, 0.18);
        let _ = cr.fill();

        rounded_rect(cr, sw_x, sw_y + 77.0, sw_w * 0.72, 4.0, 2.0);
        cr.set_source_rgba(line_ink.0, line_ink.1, line_ink.2, 0.16);
        let _ = cr.fill();

        // Clean mini accent toggle / button at bottom of left window
        rounded_rect(cr, sw_x, win_top + win_h - 21.0, 46.0, 11.0, 5.5);
        cr.set_source_rgba(ar, ag, ab, 0.92);
        let _ = cr.fill();
        rounded_rect(cr, sw_x + 54.0, win_top + win_h - 21.0, 30.0, 11.0, 5.5);
        cr.set_source_rgba(line_ink.0, line_ink.1, line_ink.2, 0.12);
        let _ = cr.fill();

        // Window 2 (right top): calm terminal / palette card
        let w_rt_h = (win_h - gap) * 0.56;
        draw_frosted_window(cr, w_right_x, win_top, w_right_w, w_rt_h, 10.0, is_light);
        let tx = w_right_x + 11.0;
        let ty = win_top + 13.0;
        for (idx, (lw, rgb, a)) in [
            (0.45, (ar, ag, ab), 0.78),
            (0.76, (line_ink.0, line_ink.1, line_ink.2), 0.24),
            (0.62, (sr, sg, sb), 0.65),
            (0.82, (line_ink.0, line_ink.1, line_ink.2), 0.18),
            (0.40, (mr, mg, mb), 0.62),
        ]
        .iter()
        .enumerate()
        {
            rounded_rect(cr, tx, ty + (idx as f64) * 10.5, (w_right_w - 22.0) * lw, 4.2, 2.1);
            cr.set_source_rgba(rgb.0, rgb.1, rgb.2, *a);
            let _ = cr.fill();
        }

        // Window 3 (right bottom): mini ambient wave / audio card
        let w_rb_y = win_top + w_rt_h + gap;
        let w_rb_h = win_h - w_rt_h - gap;
        draw_frosted_window(cr, w_right_x, w_rb_y, w_right_w, w_rb_h, 10.0, is_light);
        // Gentle decorative sound/energy wave
        cr.set_line_width(2.0);
        cr.set_line_cap(cairo::LineCap::Round);
        cr.move_to(w_right_x + 12.0, w_rb_y + w_rb_h * 0.62);
        cr.curve_to(
            w_right_x + w_right_w * 0.34, w_rb_y + w_rb_h * 0.24,
            w_right_x + w_right_w * 0.62, w_rb_y + w_rb_h * 0.86,
            w_right_x + w_right_w - 30.0, w_rb_y + w_rb_h * 0.44,
        );
        cr.set_source_rgba(ar, ag, ab, 0.82);
        let _ = cr.stroke();
        // Little play circle
        cr.arc(w_right_x + w_right_w - 17.0, w_rb_y + w_rb_h * 0.50, 7.5, 0.0, TAU);
        cr.set_source_rgba(ar, ag, ab, 0.90);
        let _ = cr.fill();
        cr.move_to(w_right_x + w_right_w - 19.0, w_rb_y + w_rb_h * 0.50 - 3.0);
        cr.line_to(w_right_x + w_right_w - 19.0, w_rb_y + w_rb_h * 0.50 + 3.0);
        cr.line_to(w_right_x + w_right_w - 14.0, w_rb_y + w_rb_h * 0.50);
        cr.close_path();
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.95);
        let _ = cr.fill();

        // Subtle glass sheen across upper-left quadrant
        let sheen = cairo::LinearGradient::new(x0, y0, x0 + fw * 0.55, y0 + fh * 0.65);
        sheen.add_color_stop_rgba(0.0, 1.0, 1.0, 1.0, if is_light { 0.14 } else { 0.065 });
        sheen.add_color_stop_rgba(1.0, 1.0, 1.0, 1.0, 0.0);
        let _ = cr.set_source(&sheen);
        cr.rectangle(x0, y0, fw, fh);
        let _ = cr.fill();

        let _ = cr.restore();

        // Crisp hairline frame border around the display
        rounded_rect(cr, x0 + 0.5, y0 + 0.5, fw - 1.0, fh - 1.0, r);
        cr.set_line_width(1.0);
        if is_light {
            cr.set_source_rgba(0.11, 0.095, 0.07, 0.14);
        } else {
            cr.set_source_rgba(1.0, 0.99, 0.96, 0.16);
        }
        let _ = cr.stroke();
    });

    area
}

fn draw_frosted_window(
    cr: &cairo::Context,
    x: f64,
    y: f64,
    w: f64,
    h: f64,
    r: f64,
    is_light: bool,
) {
    // Soft contact drop shadow
    rounded_rect(cr, x, y + 3.0, w, h, r);
    cr.set_source_rgba(0.0, 0.0, 0.0, if is_light { 0.10 } else { 0.28 });
    let _ = cr.fill();

    // Frosted body
    rounded_rect(cr, x, y, w, h, r);
    if is_light {
        cr.set_source_rgba(1.0, 0.996, 0.985, 0.90);
    } else {
        cr.set_source_rgba(0.11, 0.14, 0.185, 0.86);
    }
    let _ = cr.fill_preserve();
    cr.set_line_width(0.85);
    if is_light {
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.92);
    } else {
        cr.set_source_rgba(1.0, 0.99, 0.96, 0.15);
    }
    let _ = cr.stroke();
}

/// 116×86px bespoke Cairo art tile unique to each of the 4 Discover slides on Install.
pub fn build_feature_illustration(palette: &ThemePalette, slide_idx: Rc<Cell<usize>>) -> DrawingArea {
    let area = DrawingArea::new();
    area.set_content_width(116);
    area.set_content_height(86);
    area.set_halign(Align::Center);
    area.set_valign(Align::Center);

    let cp = CraftPalette::from_theme(palette);
    let is_light = cp.is_light;
    let surf_rgb = cp.surface_rgb();
    let elev_rgb = cp.elevated_rgb();
    let (ar, ag, ab) = cp.accent_rgb();
    let (sr, sg, sb) = cp.sage_rgb();
    let (mr, mg, mb) = cp.amber_rgb();

    area.set_draw_func(move |_w, cr, w, h| {
        let wf = w as f64;
        let hf = h as f64;
        let idx = slide_idx.get() % 4;

        // Tonal rounded background tile derived dynamically from active theme
        rounded_rect(cr, 0.5, 0.5, wf - 1.0, hf - 1.0, 11.0);
        let bg = cairo::LinearGradient::new(0.0, 0.0, wf, hf);
        let tint = match idx {
            0 => (ar, ag, ab),
            1 => (mr, mg, mb),
            2 => (ar, ag, ab),
            _ => (sr, sg, sb),
        };
        let t0 = if is_light { 0.08 } else { 0.14 };
        let t1 = if is_light { 0.15 } else { 0.22 };
        let base_a = mix_rgb(if is_light { (1.0, 1.0, 1.0) } else { surf_rgb }, tint, t0);
        let base_b = mix_rgb(elev_rgb, tint, t1);
        bg.add_color_stop_rgb(0.0, base_a.0, base_a.1, base_a.2);
        bg.add_color_stop_rgb(1.0, base_b.0, base_b.1, base_b.2);
        let _ = cr.set_source(&bg);
        let _ = cr.fill_preserve();
        cr.set_line_width(1.0);
        if is_light {
            cr.set_source_rgba(0.11, 0.10, 0.07, 0.08);
        } else {
            cr.set_source_rgba(1.0, 0.99, 0.96, 0.09);
        }
        let _ = cr.stroke();

        match idx {
            0 => draw_slide_rollback(cr, wf, hf, is_light, (ar, ag, ab), (sr, sg, sb), (mr, mg, mb)),
            1 => draw_slide_privacy(cr, wf, hf, is_light, (ar, ag, ab), (sr, sg, sb), (mr, mg, mb)),
            2 => draw_slide_shortcuts(cr, wf, hf, is_light, (ar, ag, ab), (sr, sg, sb), (mr, mg, mb)),
            _ => draw_slide_updates(cr, wf, hf, is_light, (ar, ag, ab), (sr, sg, sb), (mr, mg, mb)),
        }
    });

    area
}

// Slide 0: Layered rewind time-cards
fn draw_slide_rollback(
    cr: &cairo::Context,
    _w: f64,
    _h: f64,
    is_light: bool,
    accent: (f64, f64, f64),
    sage: (f64, f64, f64),
    amber: (f64, f64, f64),
) {
    // Back card
    rounded_rect(cr, 40.0, 17.0, 52.0, 36.0, 7.0);
    cr.set_source_rgba(accent.0, accent.1, accent.2, if is_light { 0.22 } else { 0.28 });
    let _ = cr.fill();

    // Middle card
    rounded_rect(cr, 31.0, 25.0, 54.0, 38.0, 7.0);
    cr.set_source_rgba(accent.0, accent.1, accent.2, if is_light { 0.42 } else { 0.48 });
    let _ = cr.fill();

    // Front card
    rounded_rect(cr, 22.0, 33.0, 56.0, 38.0, 7.0);
    cr.set_source_rgba(0.0, 0.0, 0.0, if is_light { 0.08 } else { 0.25 });
    let _ = cr.fill();
    rounded_rect(cr, 22.0, 31.0, 56.0, 38.0, 7.0);
    if is_light {
        cr.set_source_rgb(1.0, 0.996, 0.985);
    } else {
        cr.set_source_rgb(0.145, 0.185, 0.235);
    }
    let _ = cr.fill_preserve();
    cr.set_line_width(1.0);
    cr.set_source_rgba(accent.0, accent.1, accent.2, 0.35);
    let _ = cr.stroke();

    // Skeleton lines + green safe dot inside front card
    cr.arc(33.0, 42.0, 3.8, 0.0, TAU);
    cr.set_source_rgb(sage.0, sage.1, sage.2);
    let _ = cr.fill();
    let ink = if is_light { (0.11, 0.10, 0.09) } else { (0.95, 0.94, 0.91) };
    rounded_rect(cr, 42.0, 40.0, 27.0, 4.2, 2.1);
    cr.set_source_rgba(ink.0, ink.1, ink.2, 0.30);
    let _ = cr.fill();
    rounded_rect(cr, 29.5, 51.0, 39.0, 3.6, 1.8);
    cr.set_source_rgba(ink.0, ink.1, ink.2, 0.16);
    let _ = cr.fill();
    rounded_rect(cr, 29.5, 58.0, 28.0, 3.6, 1.8);
    cr.set_source_rgba(ink.0, ink.1, ink.2, 0.14);
    let _ = cr.fill();

    // Graceful curved rewind arrow
    cr.set_line_width(2.4);
    cr.set_line_cap(cairo::LineCap::Round);
    cr.set_source_rgb(accent.0, accent.1, accent.2);
    cr.arc_negative(70.0, 33.0, 22.0, -0.15, -PI * 0.85);
    let _ = cr.stroke();
    // Arrowhead
    cr.move_to(50.5, 22.5);
    cr.line_to(47.2, 29.2);
    cr.line_to(55.0, 27.5);
    cr.close_path();
    let _ = cr.fill();

    // Tiny warm sparkle
    cr.set_source_rgb(amber.0, amber.1, amber.2);
    draw_sparkle(cr, 95.0, 22.0, 5.2);
}

// Slide 1: Sunlit private shield
fn draw_slide_privacy(
    cr: &cairo::Context,
    w: f64,
    h: f64,
    is_light: bool,
    accent: (f64, f64, f64),
    sage: (f64, f64, f64),
    amber: (f64, f64, f64),
) {
    let cx = w * 0.5;
    let cy = h * 0.5;

    // Warm sunlit halo behind shield
    let halo = cairo::RadialGradient::new(cx, cy, 4.0, cx, cy, 38.0);
    halo.add_color_stop_rgba(0.0, amber.0, amber.1, amber.2, if is_light { 0.34 } else { 0.28 });
    halo.add_color_stop_rgba(1.0, amber.0, amber.1, amber.2, 0.0);
    let _ = cr.set_source(&halo);
    cr.rectangle(0.0, 0.0, w, h);
    let _ = cr.fill();

    // Soft leaf-like rays
    cr.set_line_width(1.6);
    cr.set_line_cap(cairo::LineCap::Round);
    cr.set_source_rgba(amber.0, amber.1, amber.2, 0.45);
    for deg in [-150.0_f64, -120.0, -60.0, -30.0] {
        let a = deg.to_radians();
        cr.move_to(cx + a.cos() * 25.0, cy + a.sin() * 25.0);
        cr.line_to(cx + a.cos() * 32.0, cy + a.sin() * 32.0);
        let _ = cr.stroke();
    }

    // Drop shadow
    shield_path(cr, cx, cy + 2.0, 23.0, 27.0);
    cr.set_source_rgba(0.0, 0.0, 0.0, if is_light { 0.12 } else { 0.32 });
    let _ = cr.fill();

    // Left facet
    shield_path(cr, cx, cy, 22.0, 26.0);
    cr.set_source_rgb(accent.0, accent.1, accent.2);
    let _ = cr.fill();

    // Right facet highlight
    let _ = cr.save();
    shield_path(cr, cx, cy, 22.0, 26.0);
    cr.clip();
    cr.rectangle(cx, cy - 30.0, 30.0, 62.0);
    cr.set_source_rgba(1.0, 1.0, 1.0, if is_light { 0.14 } else { 0.10 });
    let _ = cr.fill();
    let _ = cr.restore();

    // Crisp rim
    shield_path(cr, cx, cy, 22.0, 26.0);
    cr.set_line_width(1.1);
    cr.set_source_rgba(1.0, 1.0, 1.0, 0.42);
    let _ = cr.stroke();

    // White checkmark inside shield
    cr.set_line_width(2.6);
    cr.set_line_cap(cairo::LineCap::Round);
    cr.set_line_join(cairo::LineJoin::Round);
    cr.set_source_rgb(1.0, 1.0, 1.0);
    cr.move_to(cx - 7.5, cy + 0.5);
    cr.line_to(cx - 2.0, cy + 6.0);
    cr.line_to(cx + 8.5, cy - 5.5);
    let _ = cr.stroke();

    // Tiny emerald offline dot accent
    cr.arc(cx + 22.0, cy + 17.0, 5.5, 0.0, TAU);
    cr.set_source_rgb(sage.0, sage.1, sage.2);
    let _ = cr.fill();
    cr.arc(cx + 22.0, cy + 17.0, 5.5, 0.0, TAU);
    cr.set_line_width(1.5);
    if is_light {
        cr.set_source_rgb(0.96, 0.95, 0.91);
    } else {
        cr.set_source_rgb(0.13, 0.14, 0.16);
    }
    let _ = cr.stroke();
}

fn shield_path(cr: &cairo::Context, cx: f64, cy: f64, rx: f64, ry: f64) {
    cr.new_path();
    cr.move_to(cx, cy - ry);
    cr.line_to(cx + rx, cy - ry * 0.62);
    cr.curve_to(cx + rx, cy + ry * 0.25, cx + rx * 0.58, cy + ry * 0.72, cx, cy + ry);
    cr.curve_to(cx - rx * 0.58, cy + ry * 0.72, cx - rx, cy + ry * 0.25, cx - rx, cy - ry * 0.62);
    cr.close_path();
}

// Slide 2: Tiled Hyprland windows + tactile 3D Super keycap
fn draw_slide_shortcuts(
    cr: &cairo::Context,
    _w: f64,
    _h: f64,
    is_light: bool,
    accent: (f64, f64, f64),
    sage: (f64, f64, f64),
    amber: (f64, f64, f64),
) {
    // Left tiled pane
    rounded_rect(cr, 14.0, 14.0, 42.0, 42.0, 6.0);
    if is_light {
        cr.set_source_rgb(1.0, 0.996, 0.985);
    } else {
        cr.set_source_rgb(0.155, 0.198, 0.250);
    }
    let _ = cr.fill_preserve();
    cr.set_line_width(1.0);
    cr.set_source_rgba(accent.0, accent.1, accent.2, 0.28);
    let _ = cr.stroke();
    rounded_rect(cr, 20.0, 22.0, 22.0, 4.0, 2.0);
    cr.set_source_rgba(accent.0, accent.1, accent.2, 0.65);
    let _ = cr.fill();
    rounded_rect(cr, 20.0, 31.0, 30.0, 3.5, 1.75);
    let ink = if is_light { (0.11, 0.10, 0.09) } else { (0.95, 0.94, 0.91) };
    cr.set_source_rgba(ink.0, ink.1, ink.2, 0.18);
    let _ = cr.fill();
    rounded_rect(cr, 20.0, 38.0, 24.0, 3.5, 1.75);
    cr.set_source_rgba(ink.0, ink.1, ink.2, 0.15);
    let _ = cr.fill();

    // Right tiled pane
    rounded_rect(cr, 62.0, 14.0, 40.0, 28.0, 6.0);
    if is_light {
        cr.set_source_rgb(1.0, 0.996, 0.985);
    } else {
        cr.set_source_rgb(0.155, 0.198, 0.250);
    }
    let _ = cr.fill_preserve();
    cr.set_line_width(1.0);
    cr.set_source_rgba(sage.0, sage.1, sage.2, 0.30);
    let _ = cr.stroke();
    rounded_rect(cr, 68.0, 21.0, 18.0, 4.0, 2.0);
    cr.set_source_rgba(sage.0, sage.1, sage.2, 0.72);
    let _ = cr.fill();
    rounded_rect(cr, 68.0, 29.0, 28.0, 3.5, 1.75);
    cr.set_source_rgba(ink.0, ink.1, ink.2, 0.18);
    let _ = cr.fill();

    // Tactile 3D-extruded Super keycap overlapping bottom-right
    rounded_rect(cr, 40.0, 46.0, 60.0, 28.0, 7.0);
    cr.set_source_rgba(0.0, 0.0, 0.0, if is_light { 0.14 } else { 0.42 });
    let _ = cr.fill();

    // Keycap base bevel
    rounded_rect(cr, 40.0, 43.0, 60.0, 28.0, 7.0);
    cr.set_source_rgb(accent.0 * 0.72, accent.1 * 0.72, accent.2 * 0.72);
    let _ = cr.fill();

    // Keycap top surface
    rounded_rect(cr, 40.0, 40.0, 60.0, 25.0, 6.5);
    cr.set_source_rgb(accent.0, accent.1, accent.2);
    let _ = cr.fill_preserve();
    cr.set_line_width(0.8);
    cr.set_source_rgba(1.0, 1.0, 1.0, 0.35);
    let _ = cr.stroke();

    cr.select_font_face("Inter", cairo::FontSlant::Normal, cairo::FontWeight::Bold);
    cr.set_font_size(11.0);
    let label = "Super";
    if let Ok(ext) = cr.text_extents(label) {
        cr.move_to(40.0 + (60.0 - ext.width()) * 0.5, 56.5);
        cr.set_source_rgb(1.0, 1.0, 1.0);
        let _ = cr.show_text(label);
    }

    // Little warm dot
    cr.set_source_rgb(amber.0, amber.1, amber.2);
    draw_sparkle(cr, 25.0, 66.0, 4.4);
}

// Slide 3: Gentle upward update wave + safety check
fn draw_slide_updates(
    cr: &cairo::Context,
    w: f64,
    h: f64,
    is_light: bool,
    accent: (f64, f64, f64),
    sage: (f64, f64, f64),
    amber: (f64, f64, f64),
) {
    let _ = cr.save();
    rounded_rect(cr, 1.0, 1.0, w - 2.0, h - 2.0, 10.5);
    cr.clip();

    // Soft wave 1
    cr.move_to(0.0, h);
    cr.line_to(0.0, 56.0);
    cr.curve_to(32.0, 44.0, 74.0, 66.0, w, 40.0);
    cr.line_to(w, h);
    cr.close_path();
    cr.set_source_rgba(accent.0, accent.1, accent.2, if is_light { 0.16 } else { 0.24 });
    let _ = cr.fill();

    // Soft wave 2
    cr.move_to(0.0, h);
    cr.line_to(0.0, 64.0);
    cr.curve_to(40.0, 56.0, 78.0, 74.0, w, 52.0);
    cr.line_to(w, h);
    cr.close_path();
    cr.set_source_rgba(sage.0, sage.1, sage.2, if is_light { 0.26 } else { 0.30 });
    let _ = cr.fill();

    let _ = cr.restore();

    // Graceful rising update circle + arrow
    let cx = 50.0;
    let cy = 40.0;
    cr.arc(cx, cy, 18.0, 0.0, TAU);
    cr.set_source_rgba(accent.0, accent.1, accent.2, if is_light { 0.16 } else { 0.24 });
    let _ = cr.fill();

    cr.set_line_width(2.6);
    cr.set_line_cap(cairo::LineCap::Round);
    cr.set_line_join(cairo::LineJoin::Round);
    cr.set_source_rgb(accent.0, accent.1, accent.2);
    cr.move_to(cx, cy + 8.5);
    cr.line_to(cx, cy - 8.5);
    let _ = cr.stroke();
    cr.move_to(cx - 6.5, cy - 2.0);
    cr.line_to(cx, cy - 8.5);
    cr.line_to(cx + 6.5, cy - 2.0);
    let _ = cr.stroke();

    // Floating emerald safety check badge
    cr.arc(78.0, 29.0, 11.5, 0.0, TAU);
    cr.set_source_rgb(sage.0, sage.1, sage.2);
    let _ = cr.fill();
    cr.arc(78.0, 29.0, 11.5, 0.0, TAU);
    cr.set_line_width(2.0);
    if is_light {
        cr.set_source_rgb(0.94, 0.96, 0.95);
    } else {
        cr.set_source_rgb(0.10, 0.15, 0.15);
    }
    let _ = cr.stroke();

    cr.set_line_width(2.2);
    cr.set_source_rgb(1.0, 1.0, 1.0);
    cr.move_to(73.2, 29.2);
    cr.line_to(76.4, 32.5);
    cr.line_to(82.8, 25.8);
    let _ = cr.stroke();

    // Little warm sparkle
    cr.set_source_rgb(amber.0, amber.1, amber.2);
    draw_sparkle(cr, 25.0, 24.0, 4.4);
}

/// Joyful golden-sage celebration medallion for the Complete screen.
pub fn build_celebration_medallion(palette: &ThemePalette, size_px: i32) -> DrawingArea {
    let area = DrawingArea::new();
    area.set_content_width(size_px);
    area.set_content_height(size_px);
    area.set_halign(Align::Center);
    area.set_valign(Align::Center);

    let cp = CraftPalette::from_theme(palette);
    let is_light = cp.is_light;
    let bg_rgb = cp.bg_rgb();
    let surf_rgb = cp.surface_rgb();
    let (ar, ag, ab) = cp.accent_rgb();
    let (sr, sg, sb) = cp.sage_rgb();
    let (mr, mg, mb) = cp.amber_rgb();
    let (fr, fg, fb) = cp.fg_rgb();
    let mid = cp.accent_mid_rgb();
    let deep = cp.accent_deep_rgb();
    let on_sage_dark = 0.2126 * sr + 0.7152 * sg + 0.0722 * sb > 0.45;

    area.set_draw_func(move |_w, cr, width, height| {
        let s = (width.min(height) as f64) / 140.0;
        let ox = (width as f64 - 140.0 * s) * 0.5;
        let oy = (height as f64 - 140.0 * s) * 0.5;

        let _ = cr.save();
        cr.translate(ox, oy);
        cr.scale(s, s);

        let cx = 70.0;
        let cy = 68.0;

        // Warm golden-sage sunrise aura (smooth continuous radial gradient, zero banding rings)
        let aura = cairo::RadialGradient::new(cx, cy, 12.0, cx, cy, 68.0);
        aura.add_color_stop_rgba(0.0, mr, mg, mb, if is_light { 0.28 } else { 0.24 });
        aura.add_color_stop_rgba(0.45, sr, sg, sb, if is_light { 0.16 } else { 0.15 });
        aura.add_color_stop_rgba(1.0, sr, sg, sb, 0.0);
        let _ = cr.set_source(&aura);
        cr.rectangle(0.0, 0.0, 140.0, 140.0);
        let _ = cr.fill();

        // Grounded soft shadow beneath ceramic medallion
        cr.arc(cx, cy + 5.0, 39.0, 0.0, TAU);
        cr.set_source_rgba(0.0, 0.0, 0.0, if is_light { 0.09 } else { 0.36 });
        let _ = cr.fill();

        // Ceramic medallion disc
        cr.arc(cx, cy, 39.0, 0.0, TAU);
        let disc = cairo::LinearGradient::new(cx, cy - 39.0, cx, cy + 39.0);
        if is_light {
            let d0 = (1.0, 1.0, 1.0);
            let d1 = mix_rgb(bg_rgb, surf_rgb, 0.5);
            disc.add_color_stop_rgb(0.0, d0.0, d0.1, d0.2);
            disc.add_color_stop_rgb(1.0, d1.0, d1.1, d1.2);
        } else {
            let d0 = mix_rgb(surf_rgb, (1.0, 1.0, 1.0), 0.06);
            let d1 = mix_rgb(bg_rgb, surf_rgb, 0.25);
            disc.add_color_stop_rgb(0.0, d0.0, d0.1, d0.2);
            disc.add_color_stop_rgb(1.0, d1.0, d1.1, d1.2);
        }
        let _ = cr.set_source(&disc);
        let _ = cr.fill_preserve();
        cr.set_line_width(1.6);
        cr.set_source_rgba(sr, sg, sb, if is_light { 0.40 } else { 0.45 });
        let _ = cr.stroke();

        // Crisp K emblem centered inside the medallion
        let _ = cr.save();
        cr.translate(cx - 21.0, cy - 21.0);
        let ks = 42.0 / 320.0;
        cr.scale(ks, ks);
        cr.translate(-105.0, -100.0);
        draw_k_facets(cr, (ar, ag, ab), (fr, fg, fb), mid, deep);
        let _ = cr.restore();

        // Floating check badge at bottom-right rim
        let bx = cx + 29.0;
        let by = cy + 26.0;
        cr.arc(bx, by + 1.5, 16.0, 0.0, TAU);
        cr.set_source_rgba(0.0, 0.0, 0.0, if is_light { 0.14 } else { 0.36 });
        let _ = cr.fill();

        cr.arc(bx, by, 15.5, 0.0, TAU);
        cr.set_source_rgb(bg_rgb.0, bg_rgb.1, bg_rgb.2);
        let _ = cr.fill();

        cr.arc(bx, by, 12.5, 0.0, TAU);
        cr.set_source_rgb(sr, sg, sb);
        let _ = cr.fill();

        // Contrast-safe check stroke
        cr.set_line_width(2.9);
        cr.set_line_cap(cairo::LineCap::Round);
        cr.set_line_join(cairo::LineJoin::Round);
        if on_sage_dark {
            cr.set_source_rgb(0.04, 0.07, 0.10);
        } else {
            cr.set_source_rgb(1.0, 1.0, 1.0);
        }
        cr.move_to(bx - 5.2, by + 0.3);
        cr.line_to(bx - 1.5, by + 4.1);
        cr.line_to(bx + 5.6, by - 3.6);
        let _ = cr.stroke();

        // Joyful understated vector sparkles around the sunrise halo
        cr.set_source_rgba(mr, mg, mb, 0.90);
        draw_sparkle(cr, 25.0, 31.0, 6.2);
        cr.set_source_rgba(sr, sg, sb, 0.78);
        draw_sparkle(cr, 114.0, 34.0, 5.0);
        cr.set_source_rgba(ar, ag, ab, 0.65);
        draw_sparkle(cr, 29.0, 102.0, 4.0);

        let _ = cr.restore();
    });

    area
}
