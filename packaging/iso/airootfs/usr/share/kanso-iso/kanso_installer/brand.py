"""Kanso OS geometric brand palette, K mark, and truecolor ANSI primitives."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Palette:
    bg_canvas: str = "#080B10"
    bg_void: str = "#000000"
    bg_surface: str = "#111822"
    bg_elevated: str = "#16202C"
    accent: str = "#62D6F5"
    accent_soft: str = "#B9E6F2"
    accent_deep: str = "#2E748A"
    ink_primary: str = "#E6F4F8"
    ink_muted: str = "#88A2B2"
    border: str = "#243444"
    success: str = "#4CD98B"
    warning: str = "#F5B962"
    danger: str = "#F56275"


PALETTE = Palette()

# Exact Kanso geometric K mark matching assets/brand/kanso-ascii-unicode.txt.
KANSO_BANNER_UNICODE: tuple[str, ...] = (
    "█████████  ████████████████████▀",
    "█████████  ██████████████████▀",
    "█████████  ████████████████▀",
    "█████████  ██████████████▀",
    "█████████  ████████████▀",
    "█████████  ██████████▀",
    "█████████  ████████▀",
    "█████████  ██████▀   ▄▄",
    "█████████  ████▀   ▄████▄",
    "█████████  ██▀   ▄████████▄",
    "█████████      ▄████████████▄",
    "█████████     ▀███████████████▄",
    "█████████       ▀███████████████",
    "█████████         ▀█████████████",
    "█████████           ▀███████████",
    "█████████             ▀█████████",
)

# Compact geometric K mark for tighter screens (80x24 safe).
KANSO_BANNER_COMPACT: tuple[str, ...] = (
    "████  ██████████▀",
    "████  ████████▀",
    "████  ██████▀  ▄▄",
    "████  ████▀  ▄████▄",
    "████  ██▀  ▄████████▄",
    "████     ▀███████████▄",
    "████       ▀██████████",
    "████         ▀████████",
)

# Pure ASCII fallback matching assets/brand/kanso-ascii.txt.
KANSO_BANNER_ASCII: tuple[str, ...] = (
    "#########  ####################/",
    "#########  ##################/",
    "#########  ################/",
    "#########  ##############/",
    "#########  ############/",
    "#########  ##########/",
    "#########  ########/",
    "#########  ######/   /\\",
    "#########  ####/   /####\\",
    "#########  ##/   /########\\",
    "#########      /############\\",
    "#########     \\###############\\",
    "#########       \\###############",
    "#########         \\#############",
    "#########           \\###########",
    "#########             \\#########",
)

RESET = "\x1b[0m"
BOLD = "\x1b[1m"
DIM = "\x1b[2m"
CLEAR_SCREEN = "\x1b[2J\x1b[H"


def hex_to_rgb(color: str) -> tuple[int, int, int]:
    cleaned = color.lstrip("#")
    if len(cleaned) != 6:
        raise ValueError(f"Expected #RRGGBB hex color, got {color!r}")
    return int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16)


def fg(color: str) -> str:
    r, g, b = hex_to_rgb(color)
    return f"\x1b[38;2;{r};{g};{b}m"


def bg(color: str) -> str:
    r, g, b = hex_to_rgb(color)
    return f"\x1b[48;2;{r};{g};{b}m"


def style(text: str, *, color: str | None = None, background: str | None = None, bold: bool = False) -> str:
    codes: list[str] = []
    if bold:
        codes.append(BOLD)
    if color:
        codes.append(fg(color))
    if background:
        codes.append(bg(background))
    if not codes:
        return text
    return f"{''.join(codes)}{text}{RESET}"


def render_banner(*, compact: bool = False, unicode_ok: bool = True, color: bool = True) -> list[str]:
    if not unicode_ok:
        lines = KANSO_BANNER_ASCII
    elif compact:
        lines = KANSO_BANNER_COMPACT
    else:
        lines = KANSO_BANNER_UNICODE
    if not color:
        return list(lines)

    # Subtle Sea Glass vertical gradient from luminous frost to pure Sea Glass accent.
    stops = (PALETTE.ink_primary, PALETTE.accent_soft, PALETTE.accent, PALETTE.accent_deep)
    rendered: list[str] = []
    total = max(len(lines) - 1, 1)
    for idx, line in enumerate(lines):
        stop_index = min(len(stops) - 1, int((idx / total) * len(stops)))
        rendered.append(style(line, color=stops[stop_index], bold=(idx < 2)))
    return rendered


def render_progress_bar(fraction: float, width: int = 44, *, color: bool = True) -> str:
    clamped = max(0.0, min(1.0, fraction))
    filled = int(round(clamped * width))
    empty = max(0, width - filled)
    bar_fill = "█" * filled
    bar_empty = "░" * empty
    pct = f"{int(round(clamped * 100)):3d}%"
    if not color:
        return f"[{bar_fill}{bar_empty}] {pct}"
    return (
        f"{style(bar_fill, color=PALETTE.accent)}"
        f"{style(bar_empty, color=PALETTE.border)} "
        f"{style(pct, color=PALETTE.ink_primary, bold=True)}"
    )
