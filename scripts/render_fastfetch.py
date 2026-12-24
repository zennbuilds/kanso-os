#!/usr/bin/env python3
"""Render a theme- and mode-aware Kanso OS fastfetch logo and Two-Zone Spec Plaque config."""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path
from typing import NoReturn

# Exact 14x28 geometric Kanso K rasterized from `logo.rs` facets (2:1 cell ratio = 1:1 visual square).
KANSO_MARK_FASTFETCH = (
    "████████  ████████████████▀ ",
    "████████  ██████████████▀   ",
    "████████  ████████████▀     ",
    "████████  ██████████▀       ",
    "████████  ████████▀         ",
    "████████  ██████▀           ",
    "████████  ████▀  ▄▄         ",
    "████████  ██▀   ▄████▄      ",
    "████████  ▀   ▄████████▄    ",
    "████████    ▄████████████▄  ",
    "████████     ▀█████████████▄",
    "████████       ▀████████████",
    "████████         ▀██████████",
    "████████           ▀████████",
)

REQUIRED_KEYS = ("bg", "fg", "fg-muted", "primary", "red", "yellow", "green", "blue")
HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
INNER_WIDTH = 56


def fail(message: str) -> NoReturn:
    raise SystemExit(f"render_fastfetch.py: {message}")


def hex_to_rgb(value: str) -> tuple[int, int, int]:
    raw = value.lstrip("#")
    return (int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16))


def ansi_fg(rgb: tuple[int, int, int]) -> str:
    return f"38;2;{rgb[0]};{rgb[1]};{rgb[2]}"


def mix(
    a: tuple[int, int, int],
    b: tuple[int, int, int],
    t: float,
) -> tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        int(a[0] + (b[0] - a[0]) * t),
        int(a[1] + (b[1] - a[1]) * t),
        int(a[2] + (b[2] - a[2]) * t),
    )


def _channel_lum(c: int) -> float:
    s = c / 255.0
    return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4


def relative_luminance(rgb: tuple[int, int, int]) -> float:
    return (
        0.2126 * _channel_lum(rgb[0])
        + 0.7152 * _channel_lum(rgb[1])
        + 0.0722 * _channel_lum(rgb[2])
    )


def contrast_ratio(a: tuple[int, int, int], b: tuple[int, int, int]) -> float:
    la = relative_luminance(a)
    lb = relative_luminance(b)
    hi, lo = (la, lb) if la >= lb else (lb, la)
    return (hi + 0.05) / (lo + 0.05)


def ensure_contrast(
    color: tuple[int, int, int],
    target_fg: tuple[int, int, int],
    bg: tuple[int, int, int],
    min_contrast: float,
) -> tuple[int, int, int]:
    if contrast_ratio(color, bg) >= min_contrast:
        return color
    for step in range(1, 21):
        candidate = mix(color, target_fg, step / 20.0)
        if contrast_ratio(candidate, bg) >= min_contrast:
            return candidate
    return target_fg


def format_theme_name(theme_id: str) -> str:
    parts = [part for part in theme_id.strip().split("_") if part]
    if not parts:
        return "Y2K Air"
    words = []
    for part in parts:
        word = part[:1].upper() + part[1:].lower()
        if word == "Y2k":
            word = "Y2K"
        words.append(word)
    return " ".join(words)


def load_palette(path: Path) -> dict[str, tuple[int, int, int]]:
    with path.open("rb") as handle:
        raw_palette = tomllib.load(handle).get("styling", {}).get("palette", {})
    missing = [key for key in REQUIRED_KEYS if key not in raw_palette]
    if missing:
        fail(f"missing palette entries: {', '.join(missing)}")
    parsed: dict[str, tuple[int, int, int]] = {}
    for key in REQUIRED_KEYS:
        val = raw_palette[key]
        if not isinstance(val, str) or not HEX_RE.fullmatch(val):
            fail(f"invalid palette color for {key}: {val!r}")
        parsed[key] = hex_to_rgb(val)
    return parsed


def light_mode_top_color(
    primary: tuple[int, int, int],
    fg: tuple[int, int, int],
    bg: tuple[int, int, int],
    min_contrast: float = 3.6,
) -> tuple[int, int, int]:
    # Start slightly luminous, then step toward primary (and fg if needed)
    # until WCAG contrast against bg stays crisp on translucent light glass.
    for step in range(21):
        t = 0.20 * (1.0 - step / 20.0)
        candidate = mix(primary, (255, 255, 255), t)
        if contrast_ratio(candidate, bg) >= min_contrast:
            return candidate
    return ensure_contrast(primary, fg, bg, min_contrast)


def border_color_for_mode(
    fg_muted: tuple[int, int, int],
    fg: tuple[int, int, int],
    bg: tuple[int, int, int],
    mode: str,
    min_contrast: float = 2.6,
) -> tuple[int, int, int]:
    initial_mix = 0.25 if mode == "light" else 0.36
    candidate = mix(fg_muted, bg, initial_mix)
    if contrast_ratio(candidate, bg) >= min_contrast:
        return candidate
    for step in range(1, 21):
        t = initial_mix * (1.0 - step / 20.0)
        candidate = mix(fg_muted, bg, t)
        if contrast_ratio(candidate, bg) >= min_contrast:
            return candidate
    return ensure_contrast(fg_muted, fg, bg, min_contrast)


def render_logo(palette: dict[str, tuple[int, int, int]], mode: str) -> str:
    bg = palette["bg"]
    fg = palette["fg"]
    primary = palette["primary"]

    if mode == "dark":
        c0 = fg
        c1 = primary
        c2 = ensure_contrast(mix(primary, bg, 0.50), primary, bg, 2.4)
        split = 0.55
    else:
        c0 = light_mode_top_color(primary, fg, bg, min_contrast=3.6)
        c1 = primary
        c2 = mix(fg, primary, 0.22)
        split = 0.50

    total = len(KANSO_MARK_FASTFETCH) - 1
    lines: list[str] = []
    for idx, row in enumerate(KANSO_MARK_FASTFETCH):
        t = idx / total
        if t < split:
            color = mix(c0, c1, t / split)
        else:
            color = mix(c1, c2, (t - split) / (1.0 - split))
        weight = "1" if (mode == "dark" and idx < 2) else "0"
        lines.append(f"\x1b[{weight};{ansi_fg(color)}m{row}\x1b[0m")
    # Omit trailing newline: fastfetch treats EOF newline as an extra blank logo row.
    return "\n".join(lines)


def render_config(
    palette: dict[str, tuple[int, int, int]],
    mode: str,
    theme_id: str,
    logo_path: str,
) -> str:
    bg = palette["bg"]
    fg = palette["fg"]
    key_rgb = ensure_contrast(palette["primary"], fg, bg, 4.5)
    muted_rgb = ensure_contrast(palette["fg-muted"], fg, bg, 4.5)
    border_rgb = border_color_for_mode(palette["fg-muted"], fg, bg, mode, min_contrast=2.6)

    c_primary = ansi_fg(key_rgb)
    c_fg = ansi_fg(fg)
    c_muted = ansi_fg(muted_rgb)
    c_border = ansi_fg(border_rgb)
    c_p = ansi_fg(palette["primary"])
    c_b = ansi_fg(palette["blue"])
    c_g = ansi_fg(palette["green"])
    c_y = ansi_fg(palette["yellow"])
    c_r = ansi_fg(palette["red"])

    theme_display = format_theme_name(theme_id)
    mode_display = "Light" if mode == "light" else "Dark"

    # Two-Zone Spec Plaque borders (each sums to INNER_WIDTH = 56 between outer box corners).
    top_border = f"{{#{c_border}}}╭─ {{#{c_muted}}}system {{#{c_border}}}{'─' * 47}╮{{#}}"
    mid_border = f"{{#{c_border}}}├─ {{#{c_muted}}}hardware {{#{c_border}}}{'─' * 45}┤{{#}}"
    bot_border = (
        f"{{#{c_border}}}╰{'─' * 41} "
        f"{{#{c_p}}}● {{#{c_b}}}● {{#{c_g}}}● {{#{c_y}}}● {{#{c_r}}}● {{#{c_fg}}}● "
        f"{{#{c_border}}}──╯{{#}}"
    )
    # Prints left border, jumps to right edge, prints right border, rewinds inside and restores bold key color.
    row_frame = f"\u001b[{c_border}m│\u001b[{INNER_WIDTH}C│\u001b[{INNER_WIDTH}D\u001b[0;1;{c_primary}m "

    document = {
        "$schema": "https://github.com/fastfetch-cli/fastfetch/raw/dev/doc/json_schema.json",
        "logo": {
            "type": "file",
            "source": logo_path,
            "padding": {
                "top": 1,
                "left": 2,
                "right": 3,
            },
        },
        "display": {
            "separator": "",
            "brightColor": False,
            "constants": [row_frame],
            "color": {
                "keys": c_primary,
                "title": c_primary,
                "output": c_fg,
                "separator": c_border,
            },
            "bar": {
                "char": {
                    "elapsed": "━",
                    "total": "─",
                },
                "border": {
                    "left": "",
                    "right": "",
                },
                "width": 8,
                "color": {
                    "elapsed": c_primary,
                    "total": c_border,
                },
            },
            "percent": {
                "type": 3,
                "color": {
                    "green": c_muted,
                    "yellow": c_y,
                    "red": c_r,
                },
            },
        },
        "modules": [
            {
                "type": "title",
                "format": f" {{user-name-colored}}{{#{c_muted}}}@{{#{c_primary}}}{{host-name-colored}}{{#}}",
            },
            {
                "type": "custom",
                "format": top_border,
            },
            {
                "type": "os",
                "key": "{$1}󰌢  OS        ",
                "format": f"{{#{c_fg}}}Kanso OS {{#{c_muted}}}({{arch}}){{#}}",
            },
            {
                "type": "wm",
                "key": "{$1}󰖲  WM        ",
                "format": f"{{#{c_fg}}}{{pretty-name}}{{?protocol-name}} {{#{c_muted}}}({{protocol-name}}){{#}}{{?}}",
            },
            {
                "type": "custom",
                "key": "{$1}󰏘  Theme     ",
                "format": f"{{#{c_fg}}}{theme_display} {{#{c_muted}}}({mode_display}){{#}}",
            },
            {
                "type": "shell",
                "key": "{$1}󰆍  Shell     ",
                "format": f"{{#{c_fg}}}{{pretty-name}} {{#{c_muted}}}{{version}}{{#}}",
            },
            {
                "type": "terminal",
                "key": "{$1}󰞷  Terminal  ",
                "format": f"{{#{c_fg}}}{{pretty-name}}",
            },
            {
                "type": "packages",
                "key": "{$1}󰏖  Packages  ",
            },
            {
                "type": "custom",
                "format": mid_border,
            },
            {
                "type": "cpu",
                "key": "{$1}  CPU       ",
                "format": f"{{#{c_fg}}}{{name}}",
            },
            {
                "type": "gpu",
                "key": "{$1}󰢮  GPU       ",
                "format": f"{{#{c_fg}}}{{name}}",
            },
            {
                "type": "memory",
                "key": "{$1}󰍛  Memory    ",
                "format": f"{{#{c_fg}}}{{used}} {{#{c_muted}}}/{{#{c_fg}}} {{total}}  {{percentage-bar}} {{percentage}}",
            },
            {
                "type": "disk",
                "key": "{$1}󰋊  Disk      ",
                "folders": "/",
                "format": f"{{#{c_fg}}}{{size-used}} {{#{c_muted}}}/{{#{c_fg}}} {{size-total}}  {{size-percentage-bar}} {{size-percentage}}",
            },
            {
                "type": "uptime",
                "key": "{$1}󰅐  Uptime    ",
                "format": f"{{#{c_fg}}}{{?days}}{{days}}d {{?}}{{?hours}}{{hours}}h {{?}}{{minutes}}m",
            },
            {
                "type": "custom",
                "format": bot_border,
            },
        ],
    }

    return "// Kanso OS — Fastfetch configuration\n" + json.dumps(document, indent=4, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="render_fastfetch.py",
        description="Render a theme- and mode-aware Kanso OS fastfetch logo or config.",
    )
    parser.add_argument("palette_toml", help="Path to theme palette TOML file")
    parser.add_argument("mode", choices=("dark", "light"), help="Appearance mode")
    parser.add_argument("--theme", default="", help="Theme ID (e.g. y2k_air, dot_mono)")
    parser.add_argument(
        "--logo-path",
        default="~/.local/state/kanso/fastfetch-logo.txt",
        help="Logo path embedded in rendered config.jsonc",
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--logo", action="store_true", help="Write ANSI Kanso K logo to stdout")
    group.add_argument("--config", action="store_true", help="Write rounded-box fastfetch config to stdout")
    args = parser.parse_args(argv)

    palette_path = Path(args.palette_toml)
    palette = load_palette(palette_path)
    theme_id = args.theme.strip() or palette_path.resolve().parent.name or "y2k_air"

    if args.logo:
        sys.stdout.write(render_logo(palette, args.mode))
    else:
        sys.stdout.write(render_config(palette, args.mode, theme_id, args.logo_path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
