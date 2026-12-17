#!/usr/bin/env python3
"""Render Kanso OS Plymouth boot splash PNG assets directly with Pillow.

Generates crisp, supersampled RGBA assets from the exact Kanso v2 geometric K
polygon coordinates (512x512 coordinate space) with zero external SVG build
dependencies. Pure geometric minimalism on transparent backgrounds designed for
compositing over a seamless #000000 UEFI/Plymouth framebuffer.
"""

from __future__ import annotations

import argparse
import math
from pathlib import Path
from typing import Iterable, Sequence

from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT_DIR = REPO_ROOT / "system" / "plymouth" / "kanso"

VIEWBOX_SIZE = 512
SUPERSAMPLE = 4

# Exact Kanso v2 geometric K polygon coordinates in 512x512 coordinate space.
KANSO_PILLAR_POINTS: tuple[tuple[int, int], ...] = (
    (72, 72),
    (172, 72),
    (172, 440),
    (72, 440),
)
KANSO_UPPER_POINTS: tuple[tuple[int, int], ...] = (
    (204, 72),
    (440, 72),
    (204, 308),
)
KANSO_LOWER_POINTS: tuple[tuple[int, int], ...] = (
    (310, 244),
    (440, 374),
    (440, 440),
    (336, 440),
    (225, 329),
)

RGB = tuple[int, int, int]
RGBA = tuple[int, int, int, int]

# Luminous Sea Glass tonal facets (aligned with assets/brand/kanso-logo-glass.svg).
PILLAR_GRADIENT: tuple[RGB, RGB, tuple[float, float, float, float]] = (
    (0xE6, 0xF4, 0xF8),  # #E6F4F8
    (0x88, 0xC4, 0xD4),  # #88C4D4
    (0.0, 0.0, 0.4, 1.0),
)
UPPER_GRADIENT: tuple[RGB, RGB, tuple[float, float, float, float]] = (
    (0xB9, 0xE6, 0xF2),  # #B9E6F2
    (0x56, 0xA8, 0xBE),  # #56A8BE
    (0.0, 0.0, 1.0, 1.0),
)
LOWER_GRADIENT: tuple[RGB, RGB, tuple[float, float, float, float]] = (
    (0x6B, 0xB8, 0xCC),  # #6BB8CC
    (0x2E, 0x74, 0x8A),  # #2E748A
    (0.0, 0.0, 1.0, 1.0),
)

ASSET_SPECS: dict[str, tuple[int, int]] = {
    "logo.png": (256, 256),
    "progress-track.png": (180, 4),
    "progress-pulse.png": (64, 4),
    "entry.png": (320, 42),
    "bullet.png": (10, 10),
    "lock.png": (24, 24),
}


def _lerp_rgb(start: RGB, end: RGB, t: float) -> RGB:
    t = max(0.0, min(1.0, t))
    return (
        int(round(start[0] + (end[0] - start[0]) * t)),
        int(round(start[1] + (end[1] - start[1]) * t)),
        int(round(start[2] + (end[2] - start[2]) * t)),
    )


def _linear_gradient_image(
    width: int,
    height: int,
    start: RGB,
    end: RGB,
    vector: tuple[float, float, float, float],
    grid: int = 128,
) -> Image.Image:
    """Render an objectBoundingBox linear gradient into an RGB Pillow image."""
    x1, y1, x2, y2 = vector
    dx = x2 - x1
    dy = y2 - y1
    denom = dx * dx + dy * dy
    if denom <= 0.0:
        return Image.new("RGB", (width, height), start)

    gw = max(2, min(width, grid))
    gh = max(2, min(height, grid))
    pixels: list[RGB] = []
    inv_gw = 1.0 / (gw - 1)
    inv_gh = 1.0 / (gh - 1)
    for py in range(gh):
        v = py * inv_gh
        vy = (v - y1) * dy
        for px in range(gw):
            u = px * inv_gw
            t = ((u - x1) * dx + vy) / denom
            pixels.append(_lerp_rgb(start, end, t))

    small = Image.new("RGB", (gw, gh))
    small.putdata(pixels)
    if (gw, gh) == (width, height):
        return small
    return small.resize((width, height), Image.Resampling.BILINEAR)


def _composite_gradient_polygon(
    canvas: Image.Image,
    points: Sequence[tuple[float, float]],
    start: RGB,
    end: RGB,
    vector: tuple[float, float, float, float],
) -> None:
    """Composite a gradient-filled polygon onto an RGBA canvas."""
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    min_x = int(math.floor(min(xs)))
    min_y = int(math.floor(min(ys)))
    max_x = int(math.ceil(max(xs)))
    max_y = int(math.ceil(max(ys)))
    bw = max(1, max_x - min_x)
    bh = max(1, max_y - min_y)

    gradient = _linear_gradient_image(bw, bh, start, end, vector)
    mask = Image.new("L", (bw, bh), 0)
    shifted = [(x - min_x, y - min_y) for x, y in points]
    ImageDraw.Draw(mask).polygon(shifted, fill=255)

    patch = gradient.convert("RGBA")
    patch.putalpha(mask)
    canvas.alpha_composite(patch, dest=(min_x, min_y))


def render_logo(size: int = 256, supersample: int = SUPERSAMPLE) -> Image.Image:
    """Render the Kanso v2 geometric K logo onto a transparent RGBA canvas."""
    work_size = size * supersample
    scale = work_size / float(VIEWBOX_SIZE)
    canvas = Image.new("RGBA", (work_size, work_size), (0, 0, 0, 0))

    facets = (
        (KANSO_PILLAR_POINTS, *PILLAR_GRADIENT),
        (KANSO_UPPER_POINTS, *UPPER_GRADIENT),
        (KANSO_LOWER_POINTS, *LOWER_GRADIENT),
    )
    for pts, start, end, vector in facets:
        scaled = [(x * scale, y * scale) for x, y in pts]
        _composite_gradient_polygon(canvas, scaled, start, end, vector)

    return canvas.resize((size, size), Image.Resampling.LANCZOS)


def render_progress_track(
    width: int = 180,
    height: int = 4,
    supersample: int = SUPERSAMPLE,
) -> Image.Image:
    """Render the quiet, subtle Sea Glass indeterminate progress track."""
    w = width * supersample
    h = height * supersample
    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    radius = h // 2
    draw.rounded_rectangle(
        (0, 0, w - 1, h - 1),
        radius=radius,
        fill=(0x88, 0xC4, 0xD4, 48),
    )
    return canvas.resize((width, height), Image.Resampling.LANCZOS)


def render_progress_pulse(
    width: int = 64,
    height: int = 4,
    supersample: int = SUPERSAMPLE,
) -> Image.Image:
    """Render the luminous Sea Glass smooth-feathered glider pulse."""
    w = width * supersample
    h = height * supersample
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, w - 1, h - 1),
        radius=h // 2,
        fill=255,
    )

    # Smooth horizontal cosine bell curve from deep teal edge -> crisp Sea Glass core.
    edge_rgb: RGB = (0x2E, 0x74, 0x8A)
    mid_rgb: RGB = (0x88, 0xC4, 0xD4)
    core_rgb: RGB = (0xE6, 0xF4, 0xF8)

    row: list[RGBA] = []
    for x in range(w):
        u = x / float(max(1, w - 1))
        bell = math.sin(math.pi * u)  # 0 at edges, 1 at center
        intensity = bell * bell
        if intensity < 0.55:
            color = _lerp_rgb(edge_rgb, mid_rgb, intensity / 0.55)
        else:
            color = _lerp_rgb(mid_rgb, core_rgb, (intensity - 0.55) / 0.45)
        alpha = int(round(255 * (bell ** 1.35)))
        row.append((color[0], color[1], color[2], alpha))

    strip = Image.new("RGBA", (w, h))
    strip.putdata(row * h)

    # Combine feathered horizontal alpha with the rounded-pill geometry mask.
    r_ch, g_ch, b_ch, a_ch = strip.split()
    a_bytes = bytes(
        (a * m) // 255 for a, m in zip(a_ch.tobytes(), mask.tobytes())
    )
    combined_alpha = Image.frombytes("L", (w, h), a_bytes)
    canvas = Image.merge("RGBA", (r_ch, g_ch, b_ch, combined_alpha))
    return canvas.resize((width, height), Image.Resampling.LANCZOS)


def render_entry_box(
    width: int = 320,
    height: int = 42,
    supersample: int = SUPERSAMPLE,
) -> Image.Image:
    """Render a minimal dark-glass LUKS passphrase entry field (zero white box)."""
    w = width * supersample
    h = height * supersample
    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    border = supersample
    radius = 10 * supersample

    # Crisp subtle Sea Glass border around a deep near-black charcoal field.
    draw.rounded_rectangle(
        (0, 0, w - 1, h - 1),
        radius=radius,
        fill=(0x0A, 0x11, 0x15, 240),
        outline=(0x3B, 0x6F, 0x80, 190),
        width=border,
    )
    return canvas.resize((width, height), Image.Resampling.LANCZOS)


def render_bullet(size: int = 10, supersample: int = SUPERSAMPLE) -> Image.Image:
    """Render a crisp anti-aliased Sea Glass password dot."""
    s = size * supersample
    canvas = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    pad = supersample
    draw.ellipse(
        (pad, pad, s - pad - 1, s - pad - 1),
        fill=(0xC8, 0xEC, 0xF5, 245),
    )
    return canvas.resize((size, size), Image.Resampling.LANCZOS)


def render_lock_icon(size: int = 24, supersample: int = SUPERSAMPLE) -> Image.Image:
    """Render a pure geometric minimal padlock icon for LUKS prompts."""
    s = size * supersample
    canvas = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    stroke = max(2, int(round(1.8 * supersample)))
    color: RGBA = (0x88, 0xC4, 0xD4, 240)

    # Shackle arc (upper semicircle)
    shackle_left = int(round(7.5 * supersample))
    shackle_right = int(round(16.5 * supersample))
    shackle_top = int(round(3.5 * supersample))
    shackle_bottom = int(round(12.5 * supersample))
    draw.arc(
        (shackle_left, shackle_top, shackle_right, shackle_bottom),
        start=180,
        end=360,
        fill=color,
        width=stroke,
    )
    # Shackle legs down to body
    mid_y = int(round(8.0 * supersample))
    body_top = int(round(10.5 * supersample))
    half_stroke = stroke // 2
    draw.rectangle(
        (shackle_left, mid_y, shackle_left + stroke - 1, body_top),
        fill=color,
    )
    draw.rectangle(
        (shackle_right - stroke + 1, mid_y, shackle_right, body_top),
        fill=color,
    )

    # Minimal rounded-rectangle lock body
    body_left = int(round(5.0 * supersample))
    body_right = int(round(19.0 * supersample))
    body_bottom = int(round(20.5 * supersample))
    draw.rounded_rectangle(
        (body_left, body_top, body_right, body_bottom),
        radius=int(round(2.5 * supersample)),
        outline=color,
        fill=(0x0E, 0x1A, 0x20, 220),
        width=stroke,
    )

    # Clean geometric keyhole dot
    cx = s // 2
    cy = int(round(15.5 * supersample))
    r = max(2, int(round(1.4 * supersample)))
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(0xE6, 0xF4, 0xF8, 240))
    _ = half_stroke

    return canvas.resize((size, size), Image.Resampling.LANCZOS)


def render_all(output_dir: Path = DEFAULT_OUTPUT_DIR) -> dict[str, Path]:
    """Render all Kanso Plymouth PNG assets into output_dir."""
    output_dir.mkdir(parents=True, exist_ok=True)
    renders: dict[str, Image.Image] = {
        "logo.png": render_logo(*ASSET_SPECS["logo.png"][:1]),
        "progress-track.png": render_progress_track(*ASSET_SPECS["progress-track.png"]),
        "progress-pulse.png": render_progress_pulse(*ASSET_SPECS["progress-pulse.png"]),
        "entry.png": render_entry_box(*ASSET_SPECS["entry.png"]),
        "bullet.png": render_bullet(ASSET_SPECS["bullet.png"][0]),
        "lock.png": render_lock_icon(ASSET_SPECS["lock.png"][0]),
    }
    written: dict[str, Path] = {}
    for name, img in renders.items():
        target = output_dir / name
        img.save(target, format="PNG", optimize=True)
        written[name] = target
    return written


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Render Kanso OS Plymouth boot splash PNG assets with Pillow."
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help=f"Directory to write PNG assets (default: {DEFAULT_OUTPUT_DIR})",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    written = render_all(args.output_dir)
    for name, path in written.items():
        with Image.open(path) as im:
            print(f"rendered {name}: {im.size[0]}x{im.size[1]} {im.mode} -> {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
