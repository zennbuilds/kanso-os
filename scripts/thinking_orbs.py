"""3D dotted thought-orb animations for Companion settings previews.

Adapted from Jakub Antalik's `thinking-orbs` (https://github.com/Jakubantalik/thinking-orbs),
licensed under the MIT License:

  MIT License

  Copyright (c) 2026 Jakub Antalik

  Permission is hereby granted, free of charge, to any person obtaining a copy
  of this software and associated documentation files (the "Software"), to deal
  in the Software without restriction, including without limitation the rights
  to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
  copies of the Software, and to permit persons to whom the Software is
  furnished to do so, subject to the following conditions:

  The above copyright notice and this permission notice shall be included in all
  copies or substantial portions of the Software.

  THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
  IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
  FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
  AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
  LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
  OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
  SOFTWARE.
"""
from __future__ import annotations

import math

STYLES = {
    'ribbon': 'Ribbon',
    'braid': 'Braid',
    'wave': 'Wave',
    'ring': 'Ring',
}

_TAU = math.tau
_PI = math.pi
_GOLDEN = _PI * (3.0 - math.sqrt(5.0))


def _js_round(x: float) -> int:
    return max(0, int(math.floor(x + 0.5)))


def _frac(x: float) -> float:
    return x - math.floor(x)


def _fib_dir(i: int, n: int) -> tuple[float, float, float]:
    y = 1.0 - (2.0 * (i + 0.5)) / n
    rad = math.sqrt(max(0.0, 1.0 - y * y))
    a = i * _GOLDEN
    return (rad * math.cos(a), y, rad * math.sin(a))


def _radius_scale(size: float, power: float = 0.6) -> float:
    return (size / 300.0) ** power


def _make_proj(yaw: float, tilt: float, cx: float, cy: float):
    st = math.sin(tilt)
    ct = math.cos(tilt)
    sy = math.sin(yaw)
    cyw = math.cos(yaw)

    def project(x: float, y: float, z: float) -> tuple[float, float, float]:
        x1 = x * cyw + z * sy
        z1 = -x * sy + z * cyw
        y1 = y * ct - z1 * st
        z2 = y * st + z1 * ct
        return (cx + x1, cy - y1, z2)

    return project


def _finalize(dots: list[tuple[float, float, float, float, float, float]], r_min: float = 0.3):
    visible = [
        (x, y, z, max(r_min, r), white, min(1.0, alpha))
        for (x, y, z, r, white, alpha) in dots
        if alpha >= 0.02
    ]
    visible.sort(key=lambda item: item[2])
    return visible


def _frame_wave(size: float, elapsed: float, compact: bool = False):
    speed, count_mul, size_mul = (4.388, 0.341, 1.32) if compact else (4.388, 0.341, 1.0)
    t = elapsed * speed
    rt = math.sqrt(count_mul)
    rings = max(2, _js_round(15.0 * rt))
    lon_density = max(2, _js_round(40.0 * rt))
    r_base = 0.6 * size_mul
    r_depth = 1.7 * size_mul

    cx = size / 2.0
    cy = size / 2.0
    big_r = (size / 2.0) * 0.874
    pt = _make_proj(t * 0.18, 0.38, cx, cy)
    rs = _radius_scale(size, 0.6)

    dots = []
    for ri in range(rings + 1):
        lat = -_PI / 2.0 + (ri / rings) * _PI
        cos_lat = math.cos(lat)
        sin_lat = math.sin(lat)
        w = 0.62 * math.sin(t * 2.1 - ri * 0.52) + 0.38 * math.sin(t * 1.27 + ri * 0.83)
        rr = big_r * (0.88 + 0.105 * w)
        lon_count = max(1, _js_round(abs(cos_lat) * lon_density))
        crest = max(0.0, w)
        for lj in range(lon_count):
            lon = (lj / lon_count) * _TAU
            px, py, z = pt(cos_lat * math.cos(lon) * rr, sin_lat * rr, cos_lat * math.sin(lon) * rr)
            depth = (z / big_r + 1.0) / 2.0
            dots.append((
                px,
                py,
                z,
                (r_base + r_depth * depth) * (1.0 + 0.4 * crest) * rs,
                0.66 - 0.56 * depth - 0.1 * crest,
                1.0,
            ))

    return _finalize(dots)


def _frame_braid(size: float, elapsed: float, compact: bool = False):
    speed, count_mul, size_mul = (1.625, 0.5, 1.30) if compact else (1.625, 0.5, 1.0)
    t = elapsed * speed
    strand_n = max(1, _js_round(52.0 * count_mul))
    ghost_n = max(1, _js_round(150.0 * count_mul))
    turns = 3.0
    r_base = 1.2 * size_mul
    r_depth = 1.8 * size_mul

    cx = size / 2.0
    cy = size / 2.0
    big_r = (size / 2.0) * 0.76
    pt = _make_proj(t * 0.4, 0.3, cx, cy)
    rs = _radius_scale(size, 0.6)

    dots = []
    for i in range(ghost_n):
        dx, dy, dz = _fib_dir(i, ghost_n)
        px, py, z = pt(dx * big_r, dy * big_r, dz * big_r)
        depth = (z / big_r + 1.0) / 2.0
        dots.append((px, py, z, 0.8 * rs, 0.78, 0.1 + 0.22 * depth))

    for s in range(3):
        phase = (s / 3.0) * _TAU
        for i in range(strand_n):
            u = (_frac(i / strand_n + t * 0.045) * 2.0 - 1.0) * 0.96
            surf = math.sqrt(max(0.0, 1.0 - u * u))
            end_fade = min(1.0, (1.0 - abs(u)) / 0.1)
            a = u * _PI * turns + phase
            weave = 1.0 + 0.075 * math.sin(u * _PI * turns * 2.0 + phase * 2.0 + t * 0.8)
            rr = surf * big_r * weave
            px, py, zr = pt(math.cos(a) * rr, u * big_r * weave, math.sin(a) * rr)
            depth = (zr / big_r + 1.0) / 2.0
            dots.append((
                px,
                py,
                zr,
                (r_base + r_depth * depth) * rs,
                0.55 - 0.45 * depth,
                end_fade * (0.45 + 0.55 * depth),
            ))

    return _finalize(dots)


def _frame_ribbon(size: float, elapsed: float, face_on: bool = False, compact: bool = False):
    if not face_on and not compact:
        speed, count_mul, size_mul, band_mul, wob_mul, base_ghost = (2.34, 0.25, 0.85, 3.9, 1.0, 150.0)
    elif not face_on and compact:
        speed, count_mul, size_mul, band_mul, wob_mul, base_ghost = (2.34, 0.25, 1.12, 3.9, 1.0, 150.0)
    elif face_on and not compact:
        speed, count_mul, size_mul, band_mul, wob_mul, base_ghost = (3.24, 0.25, 0.956, 3.627, 0.368, 0.0)
    else:
        speed, count_mul, size_mul, band_mul, wob_mul, base_ghost = (3.24, 0.25, 1.24, 3.627, 0.368, 0.0)

    t = elapsed * speed
    rt = math.sqrt(count_mul)
    base_lanes = max(2, _js_round(5.0 * rt))
    segs = max(2, _js_round(88.0 * rt))
    ghost_n = max(1, _js_round(base_ghost * count_mul)) if base_ghost > 0.0 else 0
    r_base = 1.1 * size_mul
    r_depth = 1.7 * size_mul
    spin = 0.0

    cx = size / 2.0
    cy = size / 2.0
    big_r = (size / 2.0) * 0.78
    cam_tilt = 0.3
    pt = _make_proj(t * 0.1 * spin, cam_tilt, cx, cy)
    rs = _radius_scale(size, 0.6)

    dots = []
    for i in range(ghost_n):
        dx, dy, dz = _fib_dir(i, ghost_n)
        px, py, z = pt(dx * big_r, dy * big_r, dz * big_r)
        depth = (z / big_r + 1.0) / 2.0
        dots.append((px, py, z, 0.8 * rs, 0.78, 0.1 + 0.22 * depth))

    ya = t * 0.24 * spin
    ta = -cam_tilt if face_on else 0.55 + 0.3 * math.sin(t * 0.18) * spin
    ux = math.cos(ya)
    uy = 0.0
    uz = math.sin(ya)
    vx = -uz * math.sin(ta)
    vy = math.cos(ta)
    vz = ux * math.sin(ta)
    nx = uy * vz - uz * vy
    ny = uz * vx - ux * vz
    nz = ux * vy - uy * vx

    wob_amp = 0.23 * wob_mul
    base_r = big_r / (1.0 + 0.85 * wob_amp) if face_on else big_r
    lanes = max(1, _js_round(base_lanes * band_mul))
    half_lanes = (lanes - 1) / 2.0
    edge_denom = max(1.0, half_lanes)

    for w in range(lanes):
        lane_off = (w - half_lanes) * 0.075
        edge = abs(w - half_lanes) / edge_denom
        for k in range(segs):
            a = (k / segs) * _TAU
            wob = (0.16 * math.sin(a * 3.0 - t * 1.7 + w * 0.22) + 0.07 * math.sin(a * 5.0 + t * 1.1)) * wob_mul
            radial = 1.0 + wob if face_on else 1.0
            off = lane_off if face_on else lane_off + wob
            ca = math.cos(a)
            sa = math.sin(a)
            x = ux * ca + vx * sa + nx * off
            y = uy * ca + vy * sa + ny * off
            z = uz * ca + vz * sa + nz * off
            length = max(1e-9, math.sqrt(x * x + y * y + z * z))
            rr = base_r * radial
            px, py, zr = pt((x / length) * rr, (y / length) * rr, (z / length) * rr)
            depth = (zr / big_r + 1.0) / 2.0
            dots.append((
                px,
                py,
                zr,
                (r_base + r_depth * depth) * (1.0 - 0.25 * edge) * rs,
                0.52 - 0.44 * depth + 0.18 * edge,
                0.4 + 0.6 * depth,
            ))

    return _finalize(dots)


def build_frame(style: str, size: float, elapsed: float, compact: bool = False):
    if style == 'braid':
        return _frame_braid(size, elapsed, compact=compact)
    if style == 'wave':
        return _frame_wave(size, elapsed, compact=compact)
    if style == 'ring':
        return _frame_ribbon(size, elapsed, face_on=True, compact=compact)
    return _frame_ribbon(size, elapsed, face_on=False, compact=compact)


def draw(context, width: float, height: float, elapsed: float, style: str, fg_rgb: tuple[float, float, float], bg_rgb: tuple[float, float, float]) -> None:
    """Draw a thinking-orb preview centered inside a Cairo surface."""
    side = min(width, height)
    draw_size = max(16.0, min(68.0, side - 6.0))
    ox = (width - draw_size) / 2.0
    oy = (height - draw_size) / 2.0
    fr, fg, fb = fg_rgb
    br, bg, bb = bg_rgb

    for x, y, _z, r, white, alpha in build_frame(style, draw_size, elapsed, compact=False):
        ink = max(0.0, min(1.0, 1.0 - max(0.0, min(1.0, white))))
        cr_r = br + (fr - br) * ink
        cr_g = bg + (fg - bg) * ink
        cr_b = bb + (fb - bb) * ink
        context.set_source_rgba(cr_r, cr_g, cr_b, max(0.0, min(1.0, alpha)))
        context.arc(ox + x, oy + y, r, 0.0, _TAU)
        context.fill()
