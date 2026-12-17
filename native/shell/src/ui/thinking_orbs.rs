//! 3D dotted thought-orb animations for the Companion thinking indicator.
//!
//! Adapted from Jakub Antalik's `thinking-orbs` (https://github.com/Jakubantalik/thinking-orbs),
//! licensed under the MIT License:
//!
//!   MIT License
//!
//!   Copyright (c) 2026 Jakub Antalik
//!
//!   Permission is hereby granted, free of charge, to any person obtaining a copy
//!   of this software and associated documentation files (the "Software"), to deal
//!   in the Software without restriction, including without limitation the rights
//!   to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
//!   copies of the Software, and to permit persons to whom the Software is
//!   furnished to do so, subject to the following conditions:
//!
//!   The above copyright notice and this permission notice shall be included in all
//!   copies or substantial portions of the Software.
//!
//!   THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
//!   IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
//!   FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
//!   AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
//!   LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
//!   OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
//!   SOFTWARE.

use std::f64::consts::{PI, TAU};

use gtk4::cairo;

use crate::config::theme::Palette;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ThinkingOrbStyle {
    Ribbon,
    Braid,
    Wave,
    Ring,
}

impl ThinkingOrbStyle {
    pub fn from_name(name: &str) -> Self {
        match name {
            "braid" => Self::Braid,
            "wave" => Self::Wave,
            "ring" => Self::Ring,
            _ => Self::Ribbon,
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Self::Ribbon => "ribbon",
            Self::Braid => "braid",
            Self::Wave => "wave",
            Self::Ring => "ring",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum OrbTuning {
    Chat,
    Preview,
}

#[derive(Debug, Clone, Copy)]
pub struct OrbDot {
    pub x: f64,
    pub y: f64,
    pub z: f64,
    pub r: f64,
    /// Ink value: 0.0 = darkest ink on paper (mirrored on dark substrates).
    pub white: f64,
    pub alpha: f64,
}

#[inline]
fn js_round(x: f64) -> usize {
    (x + 0.5).floor().max(0.0) as usize
}

#[inline]
fn frac(x: f64) -> f64 {
    x - x.floor()
}

#[inline]
fn fib_dir(i: usize, n: usize) -> (f64, f64, f64) {
    let golden = PI * (3.0 - 5.0_f64.sqrt());
    let y = 1.0 - (2.0 * (i as f64 + 0.5)) / (n as f64);
    let rad = (1.0 - y * y).max(0.0).sqrt();
    let a = (i as f64) * golden;
    (rad * a.cos(), y, rad * a.sin())
}

#[inline]
fn radius_scale(size: f64, pow: f64) -> f64 {
    (size / 300.0).powf(pow)
}

struct Projector {
    st: f64,
    ct: f64,
    sy: f64,
    cyw: f64,
    cx: f64,
    cy: f64,
    scale: f64,
}

impl Projector {
    fn new(yaw: f64, tilt: f64, cx: f64, cy: f64, scale: f64) -> Self {
        Self {
            st: tilt.sin(),
            ct: tilt.cos(),
            sy: yaw.sin(),
            cyw: yaw.cos(),
            cx,
            cy,
            scale,
        }
    }

    #[inline]
    fn project(&self, x: f64, y: f64, z: f64) -> (f64, f64, f64) {
        let x1 = x * self.cyw + z * self.sy;
        let z1 = -x * self.sy + z * self.cyw;
        let y1 = y * self.ct - z1 * self.st;
        let z2 = y * self.st + z1 * self.ct;
        (self.cx + x1 * self.scale, self.cy - y1 * self.scale, z2)
    }
}

fn finalize_dots(mut dots: Vec<OrbDot>, r_min: f64) -> Vec<OrbDot> {
    dots.retain(|d| d.alpha >= 0.02);
    for d in &mut dots {
        if d.r < r_min {
            d.r = r_min;
        }
        d.alpha = d.alpha.clamp(0.02, 1.0);
    }
    dots.sort_by(|a, b| a.z.total_cmp(&b.z));
    dots
}

fn frame_wave(size: f64, elapsed: f64, tuning: OrbTuning) -> Vec<OrbDot> {
    let (speed, count_mul, size_mul): (f64, f64, f64) = match tuning {
        OrbTuning::Preview => (4.388, 0.341, 1.0),
        OrbTuning::Chat => (4.388, 0.341, 1.32),
    };
    let t = elapsed * speed;
    let rt = count_mul.sqrt();
    let rings = js_round(15.0 * rt).max(2);
    let lon_density = js_round(40.0 * rt).max(2);
    let r_base = 0.6 * size_mul;
    let r_depth = 1.7 * size_mul;
    let r_min = 0.3;

    let cx = size / 2.0;
    let cy = size / 2.0;
    // 0.76 base * 1.15 so wave silhouette matches the other lattice modes
    let big_r = (size / 2.0) * 0.874;
    let pt = Projector::new(t * 0.18, 0.38, cx, cy, 1.0);
    let rs = radius_scale(size, 0.6);

    let mut dots = Vec::with_capacity((rings + 1) * lon_density);
    for ri in 0..=rings {
        let lat = -PI / 2.0 + (ri as f64 / rings as f64) * PI;
        let cos_lat = lat.cos();
        let sin_lat = lat.sin();
        let w = 0.62 * (t * 2.1 - ri as f64 * 0.52).sin()
            + 0.38 * (t * 1.27 + ri as f64 * 0.83).sin();
        let rr = big_r * (0.88 + 0.105 * w);
        let lon_count = js_round(cos_lat.abs() * lon_density as f64).max(1);
        let crest = w.max(0.0);
        for lj in 0..lon_count {
            let lon = (lj as f64 / lon_count as f64) * TAU;
            let (px, py, z) = pt.project(
                cos_lat * lon.cos() * rr,
                sin_lat * rr,
                cos_lat * lon.sin() * rr,
            );
            let depth = (z / big_r + 1.0) / 2.0;
            dots.push(OrbDot {
                x: px,
                y: py,
                z,
                r: (r_base + r_depth * depth) * (1.0 + 0.4 * crest) * rs,
                white: 0.66 - 0.56 * depth - 0.1 * crest,
                alpha: 1.0,
            });
        }
    }
    finalize_dots(dots, r_min)
}

fn frame_braid(size: f64, elapsed: f64, tuning: OrbTuning) -> Vec<OrbDot> {
    let (speed, count_mul, size_mul): (f64, f64, f64) = match tuning {
        OrbTuning::Preview => (1.625, 0.5, 1.0),
        OrbTuning::Chat => (1.625, 0.5, 1.30),
    };
    let t = elapsed * speed;
    let strand_n = js_round(52.0 * count_mul).max(1);
    let ghost_n = js_round(150.0 * count_mul).max(1);
    let turns = 3.0;
    let r_base = 1.2 * size_mul;
    let r_depth = 1.8 * size_mul;
    let r_min = 0.3;

    let cx = size / 2.0;
    let cy = size / 2.0;
    let big_r = (size / 2.0) * 0.76;
    let pt = Projector::new(t * 0.4, 0.3, cx, cy, 1.0);
    let rs = radius_scale(size, 0.6);

    let mut dots = Vec::with_capacity(ghost_n + 3 * strand_n);
    for i in 0..ghost_n {
        let d = fib_dir(i, ghost_n);
        let (px, py, z) = pt.project(d.0 * big_r, d.1 * big_r, d.2 * big_r);
        let depth = (z / big_r + 1.0) / 2.0;
        dots.push(OrbDot {
            x: px,
            y: py,
            z,
            r: 0.8 * rs,
            white: 0.78,
            alpha: 0.1 + 0.22 * depth,
        });
    }

    for s in 0..3 {
        let phase = (s as f64 / 3.0) * TAU;
        for i in 0..strand_n {
            let u = (frac(i as f64 / strand_n as f64 + t * 0.045) * 2.0 - 1.0) * 0.96;
            let surf = (1.0 - u * u).max(0.0).sqrt();
            let end_fade = ((1.0 - u.abs()) / 0.1).min(1.0);
            let a = u * PI * turns + phase;
            let weave = 1.0 + 0.075 * (u * PI * turns * 2.0 + phase * 2.0 + t * 0.8).sin();
            let rr = surf * big_r * weave;
            let (px, py, zr) = pt.project(a.cos() * rr, u * big_r * weave, a.sin() * rr);
            let depth = (zr / big_r + 1.0) / 2.0;
            dots.push(OrbDot {
                x: px,
                y: py,
                z: zr,
                r: (r_base + r_depth * depth) * rs,
                white: 0.55 - 0.45 * depth,
                alpha: end_fade * (0.45 + 0.55 * depth),
            });
        }
    }
    finalize_dots(dots, r_min)
}

fn frame_ribbon_impl(size: f64, elapsed: f64, tuning: OrbTuning, face_on: bool) -> Vec<OrbDot> {
    let (speed, count_mul, size_mul, band_mul, wob_mul, base_ghost): (f64, f64, f64, f64, f64, f64) =
        match (face_on, tuning) {
            (false, OrbTuning::Preview) => (2.34, 0.25, 0.85, 3.9, 1.0, 150.0),
            (false, OrbTuning::Chat) => (2.34, 0.25, 1.12, 3.9, 1.0, 150.0),
            (true, OrbTuning::Preview) => (3.24, 0.25, 0.956, 3.627, 0.368, 0.0),
            (true, OrbTuning::Chat) => (3.24, 0.25, 1.24, 3.627, 0.368, 0.0),
        };
    let t = elapsed * speed;
    let rt = count_mul.sqrt();
    let base_lanes = js_round(5.0 * rt).max(2);
    let segs = js_round(88.0 * rt).max(2);
    let ghost_n = if base_ghost > 0.0 {
        js_round(base_ghost * count_mul).max(1)
    } else {
        0
    };
    let r_base = 1.1 * size_mul;
    let r_depth = 1.7 * size_mul;
    let r_min = 0.3;
    let spin = 0.0_f64;

    let cx = size / 2.0;
    let cy = size / 2.0;
    let big_r = (size / 2.0) * 0.78;
    let cam_tilt = 0.3;
    let pt = Projector::new(t * 0.1 * spin, cam_tilt, cx, cy, 1.0);
    let rs = radius_scale(size, 0.6);

    let lanes = js_round((base_lanes as f64) * band_mul).max(1);
    let mut dots = Vec::with_capacity(ghost_n + lanes * segs);
    for i in 0..ghost_n {
        let d = fib_dir(i, ghost_n);
        let (px, py, z) = pt.project(d.0 * big_r, d.1 * big_r, d.2 * big_r);
        let depth = (z / big_r + 1.0) / 2.0;
        dots.push(OrbDot {
            x: px,
            y: py,
            z,
            r: 0.8 * rs,
            white: 0.78,
            alpha: 0.1 + 0.22 * depth,
        });
    }

    let ya = t * 0.24 * spin;
    let ta = if face_on {
        -cam_tilt
    } else {
        0.55 + 0.3 * (t * 0.18).sin() * spin
    };
    let ux = ya.cos();
    let uy = 0.0;
    let uz = ya.sin();
    let vx = -uz * ta.sin();
    let vy = ta.cos();
    let vz = ux * ta.sin();
    let nx = uy * vz - uz * vy;
    let ny = uz * vx - ux * vz;
    let nz = ux * vy - uy * vx;

    let wob_amp = 0.23 * wob_mul;
    let base_r = if face_on {
        big_r / (1.0 + 0.85 * wob_amp)
    } else {
        big_r
    };
    let half_lanes = (lanes as f64 - 1.0) / 2.0;
    let edge_denom = half_lanes.max(1.0);

    for w in 0..lanes {
        let wf = w as f64;
        let lane_off = (wf - half_lanes) * 0.075;
        let edge = (wf - half_lanes).abs() / edge_denom;
        for k in 0..segs {
            let a = (k as f64 / segs as f64) * TAU;
            let wob = (0.16 * (a * 3.0 - t * 1.7 + wf * 0.22).sin()
                + 0.07 * (a * 5.0 + t * 1.1).sin())
                * wob_mul;
            let radial = if face_on { 1.0 + wob } else { 1.0 };
            let off = if face_on { lane_off } else { lane_off + wob };
            let ca = a.cos();
            let sa = a.sin();
            let x = ux * ca + vx * sa + nx * off;
            let y = uy * ca + vy * sa + ny * off;
            let z = uz * ca + vz * sa + nz * off;
            let len = (x * x + y * y + z * z).sqrt().max(1e-9);
            let rr = base_r * radial;
            let (px, py, zr) = pt.project((x / len) * rr, (y / len) * rr, (z / len) * rr);
            let depth = (zr / big_r + 1.0) / 2.0;
            dots.push(OrbDot {
                x: px,
                y: py,
                z: zr,
                r: (r_base + r_depth * depth) * (1.0 - 0.25 * edge) * rs,
                white: 0.52 - 0.44 * depth + 0.18 * edge,
                alpha: 0.4 + 0.6 * depth,
            });
        }
    }
    finalize_dots(dots, r_min)
}

pub fn build_frame(style: ThinkingOrbStyle, size: f64, elapsed: f64, tuning: OrbTuning) -> Vec<OrbDot> {
    match style {
        ThinkingOrbStyle::Ribbon => frame_ribbon_impl(size, elapsed, tuning, false),
        ThinkingOrbStyle::Braid => frame_braid(size, elapsed, tuning),
        ThinkingOrbStyle::Wave => frame_wave(size, elapsed, tuning),
        ThinkingOrbStyle::Ring => frame_ribbon_impl(size, elapsed, tuning, true),
    }
}

fn parse_hex_rgb(hex: &str) -> Option<(f64, f64, f64)> {
    let trimmed = hex.trim().strip_prefix('#')?;
    if trimmed.len() != 6 {
        return None;
    }
    let r = u8::from_str_radix(&trimmed[0..2], 16).ok()?;
    let g = u8::from_str_radix(&trimmed[2..4], 16).ok()?;
    let b = u8::from_str_radix(&trimmed[4..6], 16).ok()?;
    Some((f64::from(r) / 255.0, f64::from(g) / 255.0, f64::from(b) / 255.0))
}

/// Paint a `thinking-orbs` frame centered inside `(width, height)`, tinted to the active theme's ink.
pub fn draw_thinking_orb(
    cr: &cairo::Context,
    width: f64,
    height: f64,
    elapsed: f64,
    style: ThinkingOrbStyle,
    tuning: OrbTuning,
    palette: &Palette,
) {
    let side = width.min(height).max(8.0);
    let draw_size = match tuning {
        OrbTuning::Chat => (side - 2.0).max(24.0),
        OrbTuning::Preview => side.min(68.0),
    };
    let ox = (width - draw_size) / 2.0;
    let oy = (height - draw_size) / 2.0;

    let fg = parse_hex_rgb(&palette.fg).unwrap_or((0.94, 0.96, 0.99));
    let bg = parse_hex_rgb(&palette.bg).unwrap_or((0.06, 0.09, 0.14));

    let dots = build_frame(style, draw_size, elapsed, tuning);
    for d in dots {
        // Ink convention: white = 0.0 is full foreground ink; white = 1.0 blends toward background.
        let ink = (1.0 - d.white.clamp(0.0, 1.0)).clamp(0.0, 1.0);
        let r = bg.0 + (fg.0 - bg.0) * ink;
        let g = bg.1 + (fg.1 - bg.1) * ink;
        let b = bg.2 + (fg.2 - bg.2) * ink;
        cr.set_source_rgba(r, g, b, d.alpha.clamp(0.0, 1.0));
        cr.arc(ox + d.x, oy + d.y, d.r, 0.0, TAU);
        let _ = cr.fill();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn all_four_styles_produce_sorted_finite_frames() {
        for style in [
            ThinkingOrbStyle::Ribbon,
            ThinkingOrbStyle::Braid,
            ThinkingOrbStyle::Wave,
            ThinkingOrbStyle::Ring,
        ] {
            for tuning in [OrbTuning::Chat, OrbTuning::Preview] {
                let size = match tuning {
                    OrbTuning::Chat => 42.0,
                    OrbTuning::Preview => 64.0,
                };
                let dots = build_frame(style, size, 1.25, tuning);
                assert!(!dots.is_empty(), "{style:?}/{tuning:?} produced empty frame");
                let mut prev_z = f64::NEG_INFINITY;
                for d in &dots {
                    assert!(d.x.is_finite() && d.y.is_finite() && d.z.is_finite());
                    assert!(d.r >= 0.3 && d.r.is_finite());
                    assert!(d.alpha >= 0.02 && d.alpha <= 1.0);
                    assert!(d.z >= prev_z, "{style:?} dots not z-sorted");
                    prev_z = d.z;
                }
            }
        }
    }

    #[test]
    fn style_name_roundtrip_and_fallback() {
        assert_eq!(ThinkingOrbStyle::from_name("ribbon"), ThinkingOrbStyle::Ribbon);
        assert_eq!(ThinkingOrbStyle::from_name("braid"), ThinkingOrbStyle::Braid);
        assert_eq!(ThinkingOrbStyle::from_name("wave"), ThinkingOrbStyle::Wave);
        assert_eq!(ThinkingOrbStyle::from_name("ring"), ThinkingOrbStyle::Ring);
        assert_eq!(ThinkingOrbStyle::from_name("orbits"), ThinkingOrbStyle::Ribbon);
        assert_eq!(ThinkingOrbStyle::from_name("unknown"), ThinkingOrbStyle::Ribbon);
    }
}
