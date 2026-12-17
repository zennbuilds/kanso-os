#!/usr/bin/env python3
"""Render a qt6ct palette from a Kanso theme palette."""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path
from typing import NoReturn

from qt_palette import selection_colors


def fail(message: str) -> "NoReturn":
    raise SystemExit(f"render_qt6ct.py: {message}")


def argb(value: str, alpha: str = "ff") -> str:
    if not re.fullmatch(r"#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?", value):
        fail(f"invalid palette color: {value!r}")
    return f"#{alpha}{value[1:7].lower()}"


if len(sys.argv) != 2:
    fail("usage: render_qt6ct.py PALETTE_TOML")

theme_path = Path(sys.argv[1])
with theme_path.open("rb") as handle:
    palette = tomllib.load(handle).get("styling", {}).get("palette", {})

required = ("bg", "surface", "elevated", "fg", "fg-muted", "primary", "blue")
missing = [key for key in required if key not in palette]
if missing:
    fail(f"missing palette entries: {', '.join(missing)}")

bg = argb(palette["bg"])
surface = argb(palette["surface"])
elevated = argb(palette["elevated"])
fg = argb(palette["fg"])
muted = argb(palette["fg-muted"])
primary = argb(palette["primary"])
blue = argb(palette["blue"])
shadow = "#66000000"
is_mono = theme_path.parent.name in {"monochrome", "dot_mono"}
highlight_color, highlight_ink = selection_colors(palette, is_mono)
highlight = argb(highlight_color)
selected_fg = argb(highlight_ink)
placeholder = argb(palette["fg-muted"], "99")

# Dolphin's sidebar uses Qt's Window role, while the file view uses Base/View.
# Keep the monochrome dark theme's general surface color intact, but make that
# window role obsidian bg so the two Dolphin panes remain consistently monochrome.
window = bg if is_mono and theme_path.name == "palette.toml" else surface

# Qt's 22 serialized color roles, in QPalette order.
active = [
    fg, elevated, surface, elevated, bg, surface, fg, fg, fg, bg, window,
    shadow, highlight, selected_fg, blue, primary, elevated, bg, elevated, fg,
    placeholder, muted,
]
disabled = [
    muted, elevated, surface, elevated, bg, surface, muted, fg, muted, bg,
    window, shadow, highlight, muted, blue, primary, elevated, bg, elevated,
    muted, placeholder, muted,
]
inactive = active.copy()

print("[ColorScheme]")
print("active_colors=" + ", ".join(active))
print("disabled_colors=" + ", ".join(disabled))
print("inactive_colors=" + ", ".join(inactive))
