#!/usr/bin/env python3
"""Kanso Store (org.kanso_os.Store) — Standalone GTK4 software, local AI models, and updates app.

Completely independent from Settings. Adapts to Kanso OS's active theme palette
using concentric geometry, crisp bundled UI icons, and a calm, spacious layout.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import math
from pathlib import Path
import re
import sys
import threading
import time
from typing import Any, Callable

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

from kanso_store_backend import (  # noqa: E402
    COMMUNITY_AUR_HONESTY_BANNER,
    ChecksumMismatchError,
    CommunityAurUpdatesSnapshot,
    DownloadCancelledError,
    DownloadProgress,
    KansoStoreBackend,
    OfficialUpdatesSnapshot,
    StorePaths,
    UpstreamUpdateEntry,
    format_bytes,
    format_size_progress,
)

APP_ID = "org.kanso_os.Store"
APP_TITLE = "Kanso Store"
VIEW_ORDER = ("apps", "models", "updates")

CATEGORIES: tuple[tuple[str, str], ...] = (
    ("all", "All"),
    ("installed", "Installed"),
    ("ai", "AI & Agents"),
    ("browsers", "Browsers"),
    ("development", "Development"),
    ("creative", "Creative"),
    ("productivity", "Productivity"),
    ("communication", "Communication"),
    ("media", "Media"),
    ("gaming", "Gaming"),
    ("utilities", "Utilities"),
)

# Clean human-readable labels for the synced Models view (grouped under English / Multilingual sub-segments).
MODEL_DISPLAY_NAMES: dict[str, tuple[str, str]] = {
    "whisper-base-en": ("Whisper Base", "Low latency · Fast everyday local dictation"),
    "whisper-distil-large-v3": ("Distil-Whisper Large v3", "High quality · Accurate long-form dictation"),
    "whisper-base": ("Whisper Base", "Low latency · 99 languages"),
    "whisper-large-v3-turbo": ("Whisper Large v3 Turbo", "High quality · 99 languages"),
    "kokoro-82m-tts": ("Kokoro-82M", "High quality · Natural local neural voice"),
    "phonon-31m-tts": ("Phonon", "Low latency · Compact voice for instant replies"),
}

# App & harness card summaries come directly from packages/kanso-catalog.json
# (single source of truth — no parallel hardcoded copy to keep in sync).

# Preferred official system icon names (checked in WhiteSur, hicolor, and Gtk.IconTheme before bundled SVGs).
SYSTEM_ICON_NAMES: dict[str, tuple[str, ...]] = {
    "firefox": ("firefox",),
    "zen-browser": ("zen-browser", "app.zen_browser.zen"),
    "brave": ("brave-browser", "brave-desktop", "brave"),
    "chromium": ("chromium",),
    "zed": ("zed", "dev.zed.Zed"),
    "vscodium": ("vscodium", "codium"),
    "vscode": ("visual-studio-code", "vscode", "com.visualstudio.code", "code"),
    "dbeaver": ("dbeaver", "io.dbeaver.DBeaver"),
    "meld": ("org.gnome.Meld",),
    "obsidian": ("obsidian", "md.obsidian.Obsidian"),
    "obs-studio": ("com.obsproject.Studio", "obs"),
    "gimp": ("gimp", "org.gimp.GIMP"),
    "blender": ("blender",),
    "inkscape": ("org.inkscape.Inkscape",),
    "krita": ("krita",),
    "kdenlive": ("kdenlive",),
    "audacity": ("audacity",),
    "libreoffice-fresh": ("libreoffice-startcenter", "libreoffice-main", "libreoffice"),
    "thunderbird": ("org.mozilla.Thunderbird", "thunderbird"),
    "bitwarden": ("bitwarden",),
    "keepassxc": ("org.keepassxc.KeePassXC", "keepassxc"),
    "okular": ("okular", "org.kde.okular"),
    "proton-vpn": ("proton-vpn-logo",),
    "signal": ("signal-desktop", "signal"),
    "telegram": ("org.telegram.desktop",),
    "element": ("io.element.Element",),
    "vlc": ("vlc",),
    "mpv": ("mpv",),
    "strawberry": ("strawberry",),
    "easyeffects": ("com.github.wwmm.easyeffects",),
    "steam": ("steam",),
    "lutris": ("net.lutris.Lutris",),
    "localsend": ("localsend", "org.localsend.localsend_app"),
    "qbittorrent": ("org.qbittorrent.qBittorrent", "qbittorrent"),
    "antigravity": ("antigravity",),
    "claude": ("claude", "claude-desktop"),
    "openai": ("openai", "chatgpt-desktop", "chatgpt", "gpt"),
    "opencode": ("opencode-desktop", "opencode"),
    "openclaw": ("openclaw", "ai.openclaw.Desktop"),
}

SYSTEM_ICON_SEARCH_DIRS: tuple[Path, ...] = (
    Path("/usr/share/icons/WhiteSur/apps/scalable"),
    Path("/usr/share/icons/hicolor/scalable/apps"),
    Path("/usr/share/icons/hicolor/128x128/apps"),
    Path("/usr/share/icons/hicolor/64x64/apps"),
    Path.home() / ".local/share/icons/hicolor/scalable/apps",
    Path.home() / ".local/share/icons/hicolor/256x256/apps",
)

HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?$")

SEA_GLASS_FALLBACK_PALETTE: dict[str, str] = {
    "bg": "#0e1b20",
    "surface": "#15282f",
    "elevated": "#1d3740",
    "fg": "#e8f4f7",
    "fg-muted": "#93b2bc",
    "primary": "#62d6f5",
    "red": "#f27878",
    "yellow": "#ebd07a",
    "green": "#6fd89b",
    "blue": "#7bb6f5",
}


def _hex_rgb(color: str) -> tuple[int, int, int]:
    cleaned = str(color).lstrip("#")[:6]
    if len(cleaned) != 6:
        return (128, 128, 128)
    try:
        return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))
    except ValueError:
        return (128, 128, 128)


def _rgba(color: str, alpha: float) -> str:
    r, g, b = _hex_rgb(color)
    return f"rgba({r}, {g}, {b}, {alpha:.3f})"


def _luminance(color: str) -> float:
    channels: list[float] = []
    for val in _hex_rgb(color):
        s = val / 255.0
        channels.append(s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def _contrast_ratio(a: str, b: str) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)))
    return (lb + 0.05) / (la + 0.05)


def _ink_on(bg_hex: str) -> str:
    return "#091519" if _contrast_ratio(bg_hex, "#091519") >= _contrast_ratio(bg_hex, "#f6fbfd") else "#f6fbfd"


def load_store_palette(palette_path: Path | None = None) -> dict[str, str]:
    """Load Kanso OS active palette from gtk-apps-theme.json with fallback to Sea Glass."""
    merged = dict(SEA_GLASS_FALLBACK_PALETTE)
    candidates: list[Path] = []
    if palette_path is not None:
        candidates.append(palette_path)
    else:
        default_path = StorePaths.default().palette_path
        candidates.append(default_path)
        if default_path.name != "palette.json":
            candidates.append(default_path.with_name("palette.json"))
    for candidate in candidates:
        if candidate.is_file():
            try:
                raw = json.loads(candidate.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raw = None
            if isinstance(raw, dict):
                for key in merged:
                    val = raw.get(key)
                    if isinstance(val, str) and HEX_COLOR_RE.fullmatch(val.strip()):
                        merged[key] = val.strip()
                for extra in ("theme", "material", "mode"):
                    if isinstance(raw.get(extra), str):
                        merged[extra] = raw[extra]
                break
    return merged


def _resolve_store_asset(relpath: str) -> Path | None:
    for root in (REPO_ROOT, Path("/usr/share/kanso")):
        path = root / relpath
        if path.is_file():
            return path
    return None


def _resolve_bundled_store_icon_file(item_id: str) -> Path | None:
    """Resolve curated Kanso Store SVG overrides (for missing or inaccurate theme icons)."""
    for rel in (
        f"assets/icons/store/{item_id}.svg",
        f"icons/store/{item_id}.svg",
    ):
        path = _resolve_store_asset(rel)
        if path is not None:
            return path
    return None


def _resolve_system_app_icon_file(item_id: str) -> Path | None:
    """Prefer curated Store overrides, then real official icons from WhiteSur / hicolor."""
    bundled = _resolve_bundled_store_icon_file(item_id)
    if bundled is not None:
        return bundled
    names = SYSTEM_ICON_NAMES.get(item_id, (item_id,))
    for search_dir in SYSTEM_ICON_SEARCH_DIRS:
        if not search_dir.is_dir():
            continue
        for icon_name in names:
            for ext in (".svg", ".png"):
                candidate = search_dir / f"{icon_name}{ext}"
                if candidate.is_file():
                    return candidate
    return None


UI_SYMBOLIC_ICONS: dict[str, str] = {
    "cancel": "window-close-symbolic",
    "more": "view-more-symbolic",
    "refresh": "view-refresh-symbolic",
    "search": "system-search-symbolic",
    "trash": "user-trash-symbolic",
    "model-stt": "audio-input-microphone-symbolic",
    "model-tts": "audio-speakers-symbolic",
}


def _make_app_icon(item_id: str, size: int = 44) -> Gtk.Widget:
    """Resolve an official app icon from the active icon theme, falling back cleanly."""
    sys_file = _resolve_system_app_icon_file(item_id)
    if sys_file is not None:
        img = Gtk.Image.new_from_file(str(sys_file))
        img.set_pixel_size(size)
        img.add_css_class("store-app-icon")
        return img

    display = Gdk.Display.get_default()
    if display is not None:
        theme = Gtk.IconTheme.get_for_display(display)
        for icon_name in SYSTEM_ICON_NAMES.get(item_id, ()):
            if theme.has_icon(icon_name):
                img = Gtk.Image.new_from_icon_name(icon_name)
                img.set_pixel_size(size)
                img.add_css_class("store-app-icon")
                return img

    fallback = Gtk.Image.new_from_icon_name("application-x-executable-symbolic")
    fallback.set_pixel_size(size - 12)
    fallback.add_css_class("store-app-icon")
    return fallback


def _make_ui_icon(icon_name: str, _color: str = "", size: int = 16) -> Gtk.Image:
    """Create a standard symbolic UI icon."""
    resolved = UI_SYMBOLIC_ICONS.get(icon_name, icon_name)
    img = Gtk.Image.new_from_icon_name(resolved)
    img.set_pixel_size(size)
    return img


def _make_brand_paintable(color: str | None = None) -> Gdk.Paintable | None:
    """Return a crisp tinted Gtk.Svg paintable of the geometric Kanso K emblem."""
    for rel in (
        "assets/brand/kanso-logo-symbolic.svg",
        "brand/kanso-logo-symbolic.svg",
        "assets/shell/icons/kanso-kanso-symbolic.svg",
        "shell/icons/kanso-kanso-symbolic.svg",
    ):
        path = _resolve_store_asset(rel)
        if path is not None and hasattr(Gtk, "Svg"):
            try:
                raw_svg = path.read_text(encoding="utf-8")
                if color:
                    raw_svg = raw_svg.replace("currentColor", color)
                return Gtk.Svg.new_from_bytes(GLib.Bytes.new(raw_svg.encode("utf-8")))
            except Exception:
                pass
    return None


def _make_brand_icon(size: int = 22, color: str | None = None) -> Gtk.Image:
    """Return the crisp geometric Kanso K symbolic icon."""
    paintable = _make_brand_paintable(color)
    if paintable is not None:
        img = Gtk.Image.new_from_paintable(paintable)
        img.set_pixel_size(size)
        img.add_css_class("brand-mark")
        return img
    for rel in (
        "assets/brand/kanso-logo-symbolic.svg",
        "brand/kanso-logo-symbolic.svg",
        "assets/shell/icons/kanso-kanso-symbolic.svg",
        "shell/icons/kanso-kanso-symbolic.svg",
    ):
        path = _resolve_store_asset(rel)
        if path is not None:
            img = Gtk.Image.new_from_file(str(path))
            img.set_pixel_size(size)
            img.add_css_class("brand-mark")
            return img
    img = Gtk.Image.new_from_icon_name("kanso-kanso-symbolic")
    img.set_pixel_size(size)
    img.add_css_class("brand-mark")
    return img


class _StoreSpinner(Gtk.DrawingArea):
    """Crisp Cairo frame-clock spinner — always animates smoothly independent of icon/GTK themes."""

    def __init__(self, size: int = 14, color_fn: Callable[[], str] | None = None) -> None:
        super().__init__()
        self._size = int(size)
        self._color_fn = color_fn
        self._spinning = False
        self._tick_id: int | None = None
        self._start_time = time.monotonic()
        self.set_content_width(self._size)
        self.set_content_height(self._size)
        self.set_halign(Gtk.Align.CENTER)
        self.set_valign(Gtk.Align.CENTER)
        self.add_css_class("store-spinner")
        self.set_draw_func(self._draw)
        self.connect("map", self._on_map)
        self.connect("unmap", self._on_unmap)

    def start(self) -> None:
        self._spinning = True
        self._start_time = time.monotonic()
        self._ensure_tick()
        self.queue_draw()

    def stop(self) -> None:
        self._spinning = False
        self._remove_tick()
        self.queue_draw()

    def is_spinning(self) -> bool:
        return self._spinning

    @staticmethod
    def _animations_enabled() -> bool:
        settings = Gtk.Settings.get_default()
        return True if settings is None else bool(settings.get_property("gtk-enable-animations"))

    def _ensure_tick(self) -> None:
        if self._spinning and self.get_mapped() and self._tick_id is None and self._animations_enabled():
            self._tick_id = self.add_tick_callback(self._tick)

    def _remove_tick(self) -> None:
        if self._tick_id is not None:
            self.remove_tick_callback(self._tick_id)
            self._tick_id = None

    def _on_map(self, *_args: Any) -> None:
        self._ensure_tick()

    def _on_unmap(self, *_args: Any) -> None:
        self._remove_tick()

    def _tick(self, _widget: Gtk.Widget, _clock: Any) -> bool:
        if not self._spinning or not self.get_mapped() or not self._animations_enabled():
            self._tick_id = None
            return False
        self.queue_draw()
        return True

    def _draw(self, _area: Gtk.DrawingArea, ctx: Any, width: int, height: int) -> None:
        import cairo

        hex_color = self._color_fn() if callable(self._color_fn) else SEA_GLASS_FALLBACK_PALETTE["primary"]
        r_i, g_i, b_i = _hex_rgb(hex_color)
        r, g, b = r_i / 255.0, g_i / 255.0, b_i / 255.0
        cx, cy = width / 2.0, height / 2.0
        stroke = max(1.6, min(width, height) * 0.135)
        radius = min(width, height) / 2.0 - stroke / 2.0 - 0.5
        if radius <= 1.0:
            return
        ctx.set_line_width(stroke)
        ctx.set_line_cap(cairo.LINE_CAP_ROUND)
        ctx.set_source_rgba(r, g, b, 0.22)
        ctx.arc(cx, cy, radius, 0, 2 * math.pi)
        ctx.stroke()
        elapsed = (time.monotonic() - self._start_time) if (self._spinning and self._animations_enabled()) else 0.0
        angle = (elapsed * 5.6) % (2 * math.pi) - math.pi / 2.0
        ctx.set_source_rgba(r, g, b, 0.96)
        ctx.arc(cx, cy, radius, angle, angle + math.pi * 1.15)
        ctx.stroke()


class _ClampContainer(Gtk.Widget):
    """Centers content with a balanced max width on wide windows while staying fluid down to narrow widths."""

    def __init__(self, child: Gtk.Widget, max_width: int = 1040) -> None:
        super().__init__()
        self._max_width = int(max_width)
        self._child = child
        self._child.set_parent(self)
        self.set_hexpand(True)
        self.set_vexpand(True)

    def do_dispose(self) -> None:  # type: ignore[override]
        if self._child is not None:
            self._child.unparent()
            self._child = None  # type: ignore[assignment]
        Gtk.Widget.do_dispose(self)

    def do_get_request_mode(self) -> Gtk.SizeRequestMode:  # type: ignore[override]
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_measure(self, orientation: Gtk.Orientation, for_size: int) -> tuple[int, int, int, int]:  # type: ignore[override]
        if self._child is None:
            return (0, 0, -1, -1)
        if orientation == Gtk.Orientation.HORIZONTAL:
            min_w, nat_w, min_b, nat_b = self._child.measure(orientation, -1)
            return (min_w, min(nat_w, self._max_width), min_b, nat_b)
        eff_w = min(for_size, self._max_width) if for_size > 0 else -1
        return self._child.measure(orientation, eff_w)

    def do_size_allocate(self, width: int, height: int, baseline: int) -> None:  # type: ignore[override]
        if self._child is None:
            return
        alloc_w = min(width, self._max_width)
        x = (width - alloc_w) // 2
        alloc = Gdk.Rectangle()
        alloc.x = x
        alloc.y = 0
        alloc.width = alloc_w
        alloc.height = height
        self._child.size_allocate(alloc, baseline)


def build_store_css(palette: dict[str, str]) -> str:
    """Generate restrained, editorial concentric GTK4 CSS harmonized with Kanso OS themes."""
    bg = palette["bg"]
    surface = palette["surface"]
    elevated = palette["elevated"]
    fg = palette["fg"]
    fg_muted = palette["fg-muted"]
    primary = palette["primary"]
    green = palette["green"]
    yellow = palette["yellow"]
    red = palette["red"]
    is_light = _luminance(bg) > 0.35

    on_primary = _ink_on(primary)
    on_fg = bg
    card_bg = _rgba(surface, 0.88 if is_light else 0.72)
    card_hover = _rgba(elevated, 0.92 if is_light else 0.56)
    hairline = _rgba("#000000", 0.08) if is_light else _rgba("#ffffff", 0.075)
    card_border = _rgba("#000000", 0.085) if is_light else _rgba("#ffffff", 0.08)
    card_border_hover = _rgba("#000000", 0.14) if is_light else _rgba("#ffffff", 0.15)
    seg_bg = _rgba("#000000", 0.04) if is_light else _rgba("#ffffff", 0.045)
    pill_bg = _rgba("#000000", 0.045) if is_light else _rgba("#ffffff", 0.055)
    pill_hover = _rgba("#000000", 0.085) if is_light else _rgba("#ffffff", 0.10)
    pill_border = _rgba("#000000", 0.06) if is_light else _rgba("#ffffff", 0.065)
    soft_primary_bg = _rgba(primary, 0.11 if is_light else 0.13)
    soft_primary_hover = _rgba(primary, 0.18 if is_light else 0.22)
    soft_primary_border = _rgba(primary, 0.24 if is_light else 0.28)
    soft_primary_ink = _ink_on(bg) if is_light and _contrast_ratio(primary, bg) < 3.5 else primary
    aur_bg = _rgba(yellow, 0.10 if is_light else 0.11)
    aur_border = _rgba(yellow, 0.24 if is_light else 0.26)
    aur_ink = "#8a5a00" if is_light else yellow
    ok_bg = _rgba(green, 0.12)
    ok_border = _rgba(green, 0.24)
    ok_ink = "#116b3b" if is_light else green
    recessed_bg = _rgba("#000000", 0.035) if is_light else _rgba("#000000", 0.22)
    toast_bg = _rgba(elevated, 0.96)
    toast_border = _rgba("#000000", 0.11) if is_light else _rgba("#ffffff", 0.13)
    toast_shadow = _rgba("#000000", 0.12 if is_light else 0.34)
    disabled_bg = _rgba("#000000", 0.05) if is_light else _rgba("#ffffff", 0.06)
    disabled_ink = _rgba(fg_muted, 0.62)

    return f"""
window.kanso-store {{
    background-color: {bg};
    background-image: none;
    color: {fg};
}}
/* Label headroom: keep glyph ink clear of allocation edges (see
   scripts/shell_typography.py). */
window.kanso-store label {{
    line-height: 1.3;
    padding-top: 1px;
    padding-bottom: 1px;
}}
scrolledwindow > undershoot.top,
scrolledwindow > undershoot.bottom,
scrolledwindow > undershoot.left,
scrolledwindow > undershoot.right {{
    background: none;
    background-image: none;
    border: none;
    box-shadow: none;
}}
.store-header {{
    background-color: {bg};
    background-image: none;
    border-bottom: 1px solid {hairline};
    box-shadow: none;
    padding: 6px 18px;
    min-height: 52px;
}}
.brand-box {{
    padding: 0 2px;
}}
.brand-mark {{
    color: {fg};
}}
.brand-title {{
    font-size: 17px;
    font-weight: 600;
    letter-spacing: -0.02em;
    color: {fg};
}}
/* Borderless typographic top navigation */
.nav-pill-bar {{
    background: transparent;
    border: none;
    padding: 0;
}}
button.nav-pill {{
    background: transparent;
    background-image: none;
    border: none;
    border-bottom: 2px solid transparent;
    box-shadow: none;
    border-radius: 0;
    padding: 8px 11px 6px 11px;
    min-height: 30px;
    font-size: 13.5px;
    font-weight: 500;
    letter-spacing: -0.01em;
    color: {fg_muted};
    transition: color 140ms ease, border-color 140ms ease;
}}
button.nav-pill:hover {{
    color: {fg};
}}
button.nav-pill.nav-active {{
    background: transparent;
    color: {fg};
    font-weight: 600;
    border-bottom-color: {primary};
    box-shadow: none;
}}
.nav-badge {{
    background-color: {soft_primary_bg};
    color: {soft_primary_ink};
    border: 1px solid {soft_primary_border};
    border-radius: 5px;
    padding: 0 5px;
    font-size: 10px;
    font-weight: 700;
    min-width: 16px;
}}
entry.store-search {{
    background-color: {seg_bg};
    background-image: none;
    color: {fg};
    border: 1px solid {hairline};
    border-radius: 8px;
    min-height: 29px;
    padding: 0 9px;
    font-size: 12px;
    box-shadow: none;
    transition: border-color 140ms ease, background-color 140ms ease;
}}
entry.store-search:focus-within {{
    border-color: {_rgba(primary, 0.58)};
    background-color: {card_bg};
}}
.store-scroll-area {{
    padding: 20px 26px 36px 26px;
}}
.category-bar {{
    margin-bottom: 20px;
}}
button.cat-pill {{
    background-color: transparent;
    background-image: none;
    color: {fg_muted};
    border: 1px solid transparent;
    box-shadow: none;
    border-radius: 7px;
    padding: 4px 10px;
    min-height: 26px;
    font-size: 12px;
    font-weight: 500;
    transition: background-color 140ms ease, color 140ms ease, border-color 140ms ease;
}}
button.cat-pill:hover {{
    background-color: {pill_bg};
    border-color: {pill_border};
    color: {fg};
}}
button.cat-pill.cat-active {{
    background-color: {_rgba(fg, 0.13) if not is_light else _rgba(fg, 0.92)};
    border-color: {_rgba(fg, 0.24) if not is_light else _rgba(fg, 0.92)};
    color: {fg if not is_light else on_fg};
    font-weight: 600;
}}
.section-heading {{
    font-size: 13px;
    font-weight: 600;
    letter-spacing: 0.01em;
    color: {fg_muted};
    margin-top: 2px;
    margin-bottom: 10px;
    padding-left: 2px;
}}
.section-spacer {{
    margin-top: 24px;
}}
.model-subhead {{
    font-size: 11px;
    font-weight: 600;
    color: {_rgba(fg_muted, 0.85)};
    letter-spacing: 0.04em;
    margin-top: 2px;
    margin-bottom: 6px;
    padding-left: 2px;
}}
.model-sub-spacer {{
    margin-top: 14px;
}}
flowbox.store-grid {{
    background: transparent;
}}
flowbox.store-grid flowboxchild {{
    padding: 0;
    background: transparent;
    border: none;
    outline: none;
}}
/* Architectural concentric cards: 12px radius, 14-16px padding -> inner controls 7px */
.store-card {{
    background-color: {card_bg};
    border: 1px solid {card_border};
    border-radius: 12px;
    padding: 14px 16px;
    transition: background-color 150ms ease, border-color 150ms ease;
}}
.store-card:hover {{
    background-color: {card_hover};
    border-color: {card_border_hover};
}}
.store-group-card {{
    background-color: {card_bg};
    border: 1px solid {card_border};
    border-radius: 12px;
    padding: 3px 0;
}}
.store-app-icon {{
    border-radius: 8px;
}}
.item-title {{
    font-size: 13.5px;
    font-weight: 600;
    letter-spacing: -0.01em;
    color: {fg};
}}
.item-summary {{
    font-size: 12px;
    color: {fg_muted};
}}
.store-trademark-notice {{
    font-size: 11px;
    color: {_rgba(fg_muted, 0.64)};
    margin-bottom: 4px;
}}
.aur-tag {{
    background-color: {aur_bg};
    color: {aur_ink};
    border: 1px solid {aur_border};
    border-radius: 4px;
    padding: 0 5px;
    font-size: 9.5px;
    font-weight: 600;
    letter-spacing: 0.04em;
}}
.upstream-tag {{
    background-color: {soft_primary_bg};
    color: {soft_primary_ink};
    border: 1px solid {soft_primary_border};
    border-radius: 4px;
    padding: 0 5px;
    font-size: 9.5px;
    font-weight: 600;
    letter-spacing: 0.04em;
}}
.kanso-tag {{
    background-color: {soft_primary_bg};
    color: {soft_primary_ink};
    border: 1px solid {soft_primary_border};
    border-radius: 4px;
    padding: 0 5px;
    font-size: 9.5px;
    font-weight: 600;
    letter-spacing: 0.04em;
}}
.installed-tag {{
    background-color: {ok_bg};
    color: {ok_ink};
    border: 1px solid {ok_border};
    border-radius: 6px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 600;
}}
.card-hairline {{
    background-color: {hairline};
    min-height: 1px;
    margin: 12px 0 10px 0;
}}
/* Strictly symmetric 50/50 CLI | Desktop columns with exact centered 1px divider */
.slot-col-left {{
    padding-right: 12px;
}}
.slot-col-right {{
    border-left: 1px solid {hairline};
    padding-left: 12px;
}}
.slot-label {{
    font-size: 11.5px;
    font-weight: 500;
    color: {fg_muted};
}}
button.btn-get {{
    background-color: {soft_primary_bg};
    background-image: none;
    color: {soft_primary_ink};
    border: 1px solid {soft_primary_border};
    box-shadow: none;
    border-radius: 7px;
    padding: 3px 13px;
    min-width: 58px;
    min-height: 26px;
    font-size: 12px;
    font-weight: 600;
    transition: background-color 140ms ease, border-color 140ms ease, opacity 120ms ease;
}}
button.btn-get:hover {{
    background-color: {soft_primary_hover};
    border-color: {_rgba(primary, 0.44)};
}}
button.btn-get:active {{
    opacity: 0.85;
}}
button.btn-primary {{
    background-color: {primary};
    background-image: none;
    color: {on_primary};
    border: 1px solid transparent;
    box-shadow: none;
    border-radius: 8px;
    padding: 5px 15px;
    min-height: 32px;
    font-size: 12.5px;
    font-weight: 600;
    transition: opacity 140ms ease, background-color 140ms ease;
}}
button.btn-primary:hover {{
    opacity: 0.90;
}}
button.btn-primary:active {{
    opacity: 0.82;
}}
button.btn-primary:disabled {{
    background-color: {disabled_bg};
    color: {disabled_ink};
    border-color: {pill_border};
    opacity: 1;
}}
button.btn-secondary {{
    background-color: {pill_bg};
    background-image: none;
    color: {fg};
    border: 1px solid {pill_border};
    box-shadow: none;
    border-radius: 7px;
    padding: 3px 11px;
    min-height: 26px;
    font-size: 12px;
    font-weight: 500;
    transition: background-color 140ms ease, border-color 140ms ease;
}}
button.btn-secondary:hover {{
    background-color: {pill_hover};
    border-color: {card_border_hover};
}}
button.btn-secondary:disabled {{
    color: {disabled_ink};
    opacity: 0.7;
}}
button.btn-open {{
    min-width: 58px;
}}
button.btn-update {{
    background-color: {soft_primary_bg};
    background-image: none;
    color: {soft_primary_ink};
    border: 1px solid {soft_primary_border};
    box-shadow: none;
    border-radius: 7px;
    padding: 3px 11px;
    min-width: 66px;
    min-height: 26px;
    font-size: 12px;
    font-weight: 600;
    transition: background-color 140ms ease, border-color 140ms ease;
}}
button.btn-update:hover {{
    background-color: {soft_primary_hover};
    border-color: {_rgba(primary, 0.44)};
}}
button.btn-update:disabled {{
    background-color: {disabled_bg};
    color: {disabled_ink};
    border-color: {pill_border};
}}
button.btn-icon-subtle,
menubutton.btn-icon-subtle > button {{
    background: transparent;
    background-image: none;
    color: {fg_muted};
    border: 1px solid transparent;
    box-shadow: none;
    border-radius: 7px;
    min-width: 26px;
    min-height: 26px;
    padding: 0 5px;
    transition: background-color 140ms ease, color 140ms ease;
}}
button.btn-icon-subtle:hover,
menubutton.btn-icon-subtle > button:hover {{
    background-color: {pill_hover};
    color: {fg};
}}
button.btn-icon-subtle:disabled {{
    opacity: 0.45;
}}
button.btn-danger-item {{
    color: {red};
    background: transparent;
    background-image: none;
    border: none;
    box-shadow: none;
    padding: 6px 10px;
    border-radius: 7px;
    font-size: 12px;
    font-weight: 600;
}}
button.btn-danger-item:hover {{
    background-color: {_rgba(red, 0.14)};
}}
button.btn-menu-item {{
    color: {fg};
    background: transparent;
    background-image: none;
    border: none;
    box-shadow: none;
    padding: 6px 10px;
    border-radius: 7px;
    font-size: 12px;
}}
button.btn-menu-item:hover {{
    background-color: {pill_hover};
}}
.model-row {{
    padding: 12px 16px;
}}
.model-row.model-row-highlight {{
    background-color: {soft_primary_bg};
    border-radius: 9px;
}}
.model-icon-circle {{
    background-color: {pill_bg};
    border: 1px solid {pill_border};
    color: {fg_muted};
    border-radius: 8px;
    min-width: 34px;
    min-height: 34px;
    padding: 7px;
}}
.row-sep {{
    background-color: {hairline};
    min-height: 1px;
    margin: 0 16px;
}}
/* Sleek flat borderless 4px progress bar — zero Adwaita outline */
progressbar.store-progress,
progressbar.store-progress trough,
progressbar.store-progress progress {{
    border: none;
    outline: none;
    box-shadow: none;
    background-image: none;
    min-height: 4px;
    border-radius: 4px;
}}
progressbar.store-progress trough {{
    background-color: {pill_hover};
}}
progressbar.store-progress progress {{
    background-color: {primary};
}}
.progress-pct {{
    font-family: monospace;
    font-size: 11px;
    font-weight: 600;
    color: {fg_muted};
}}
.updates-hero-card {{
    background-color: {card_bg};
    border: 1px solid {card_border};
    border-radius: 12px;
    padding: 16px 18px;
}}
.updates-hero-icon {{
    background-color: {pill_bg};
    border: 1px solid {pill_border};
    color: {fg};
    border-radius: 8px;
    padding: 7px;
}}
.updates-hero-title {{
    font-size: 15px;
    font-weight: 600;
    letter-spacing: -0.01em;
    color: {fg};
}}
.updates-sub {{
    font-size: 12px;
    color: {fg_muted};
}}
.progress-log {{
    font-family: monospace;
    font-size: 11px;
    color: {fg_muted};
    background-color: {recessed_bg};
    border: 1px solid {hairline};
    border-radius: 7px;
    padding: 7px 10px;
    margin-top: 2px;
}}
.interactive-banner {{
    background-color: {aur_bg};
    border: 1px solid {aur_border};
    border-radius: 8px;
    padding: 9px 12px;
    margin-top: 12px;
}}
.interactive-banner-text {{
    font-size: 12px;
    color: {fg};
}}
button.disclosure-btn {{
    background: transparent;
    background-image: none;
    border: none;
    box-shadow: none;
    color: {fg_muted};
    font-size: 12px;
    font-weight: 500;
    padding: 4px 2px;
}}
button.disclosure-btn:hover {{
    color: {fg};
}}
.pkg-list-scroll {{
    margin-top: 8px;
}}
.pkg-row {{
    padding: 7px 10px;
    border-radius: 7px;
    transition: background-color 120ms ease;
}}
.pkg-row:hover {{
    background-color: {pill_bg};
}}
.upstream-row {{
    padding: 9px 10px;
    border-radius: 8px;
    transition: background-color 120ms ease;
}}
.upstream-row:hover {{
    background-color: {pill_bg};
}}
.pkg-name {{
    font-size: 12.5px;
    font-weight: 600;
    color: {fg};
}}
.pkg-ver {{
    font-size: 11.5px;
    font-family: monospace;
    color: {fg_muted};
}}
.aur-card {{
    background-color: {card_bg};
    border: 1px solid {card_border};
    border-radius: 12px;
    padding: 16px 18px;
}}
/* Calm, theme-matched bottom toast (adapts to dark & light modes cleanly) */
.store-toast {{
    background-color: {toast_bg};
    color: {fg};
    border: 1px solid {toast_border};
    border-radius: 8px;
    padding: 7px 14px;
    font-size: 12px;
    font-weight: 500;
    box-shadow: 0 6px 20px {toast_shadow};
    margin-bottom: 18px;
}}
.empty-state {{
    font-size: 13px;
    color: {fg_muted};
    padding: 48px 0;
}}
popover contents {{
    background-color: {surface};
    color: {fg};
    border: 1px solid {card_border};
    border-radius: 10px;
    padding: 4px;
}}
"""


class KansoStoreWindow(Gtk.ApplicationWindow):
    """Standalone Kanso Store window — 3 clean views (Apps, Models, Updates)."""

    def __init__(
        self,
        *,
        application: Gtk.Application | None = None,
        backend: KansoStoreBackend | None = None,
        palette_path: Path | None = None,
        initial_view: str = "apps",
        auto_install_id: str | None = None,
        auto_remove_id: str | None = None,
        auto_check_updates: bool = True,
    ) -> None:
        super().__init__(application=application, title=APP_TITLE)
        self.add_css_class("kanso-store")
        self.set_default_size(980, 680)
        self.set_size_request(460, 480)

        self.backend = backend or KansoStoreBackend()
        self._palette_path = palette_path if palette_path is not None else self.backend.paths.palette_path
        self.palette = load_store_palette(self._palette_path)
        self._css_provider: Gtk.CssProvider | None = None
        self._theme_monitor: Gio.FileMonitor | None = None
        self._brand_icon: Gtk.Image | None = None
        self._hero_icon: Gtk.Image | None = None
        self._executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="kanso-store")
        self._cancel_events: dict[str, threading.Event] = {}
        self._active_updates: dict[str, dict[str, Any]] = {}
        self._background_mode = False
        self._bg_notif_ids: dict[str, int] = {}
        self._bg_notif_last_push: dict[str, float] = {}
        self._bg_notif_targets_by_id: dict[int, str] = {}
        self._dbus_conn: Gio.DBusConnection | None = None
        self._dbus_action_sub_id: int = 0
        self._upstream_rows: dict[str, dict[str, Any]] = {}
        self._upstream_ver_sg = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        self._upstream_action_sg = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        self._aur_rows: dict[str, dict[str, Any]] = {}
        self._aur_ver_sg = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        self._aur_action_sg = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        self._search_text = ""
        self._active_category = "all"
        self._aur_opt_in = False
        self._toast_timeout_id: int | None = None
        self._available_pkg_updates: dict[str, str] = {}
        self._available_aur_updates: dict[str, str] = {}
        self._available_upstream_updates: dict[str, UpstreamUpdateEntry] = {}

        # Widget registries for clean state updates and regression tests.
        self.nav_buttons: dict[str, Gtk.Button] = {}
        self.cat_buttons: dict[str, Gtk.Button] = {}
        self.updates_badge: Gtk.Label | None = None
        self.harness_widgets: dict[str, dict[str, Any]] = {}
        self.app_widgets: dict[str, dict[str, Any]] = {}
        self.model_widgets: dict[str, dict[str, Any]] = {}
        self.updates_widgets: dict[str, Any] = {}
        self._scrollers: dict[str, Gtk.ScrolledWindow] = {}

        # Normalize legacy view alias ("harnesses" -> "apps" filtered to AI & Agents).
        start_view = initial_view
        if start_view == "harnesses":
            start_view = "apps"
            self._active_category = "ai"
        elif start_view not in VIEW_ORDER:
            start_view = "apps"

        self._apply_css()
        self._build_ui()
        self._watch_theme_palette()
        self.switch_view(start_view)
        if auto_check_updates:
            self._executor.submit(self.backend.cleanup_stale_downloads)
            self.refresh_all_async()
        else:
            pkgs = self.backend.installed_pacman_packages()
            self._apply_catalog_states(
                self.backend.list_harnesses(installed_pkgs=pkgs),
                self.backend.list_apps(installed_pkgs=pkgs),
                self.backend.list_models(),
            )
        self.connect(
            "map",
            lambda *_: GLib.idle_add(
                lambda: (
                    self.set_focus(None),
                    self._reset_scroll(self.stack.get_visible_child_name() or "apps"),
                    False,
                )[2]
            ),
        )

        if auto_install_id:
            GLib.idle_add(self._trigger_deep_link_install, auto_install_id)
        elif auto_remove_id:
            GLib.idle_add(self._trigger_deep_link_remove, auto_remove_id)

        self.connect("close-request", self._on_close_request)

    def _ensure_dbus_notifier(self) -> Gio.DBusConnection | None:
        if self._dbus_conn is not None:
            return self._dbus_conn
        try:
            conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        except Exception:
            return None
        self._dbus_conn = conn
        try:
            self._dbus_action_sub_id = conn.signal_subscribe(
                "org.freedesktop.Notifications",
                "org.freedesktop.Notifications",
                "ActionInvoked",
                "/org/freedesktop/Notifications",
                None,
                Gio.DBusSignalFlags.NONE,
                self._on_notif_action_invoked,
            )
        except Exception:
            self._dbus_action_sub_id = 0
        return conn

    def _on_notif_action_invoked(
        self,
        _conn: Gio.DBusConnection,
        _sender: str | None,
        _path: str,
        _iface: str,
        _signal: str,
        params: GLib.Variant,
    ) -> None:
        try:
            notif_id, action_key = params.unpack()
        except Exception:
            return
        if action_key != "cancel":
            return
        target_id = self._bg_notif_targets_by_id.get(int(notif_id))
        if target_id:
            self._cancel_download(target_id)

    def _send_desktop_notification(
        self,
        *,
        summary: str,
        body: str,
        replaces_id: int = 0,
        progress: int | None = None,
        resident: bool = False,
        actions: list[str] | None = None,
        expire_timeout: int = -1,
    ) -> int:
        conn = self._ensure_dbus_notifier()
        if conn is None:
            return replaces_id
        hints: dict[str, GLib.Variant] = {
            "urgency": GLib.Variant("y", 1),
        }
        if progress is not None:
            hints["value"] = GLib.Variant("i", max(0, min(100, int(progress))))
        if resident:
            hints["resident"] = GLib.Variant("b", True)
        try:
            result = conn.call_sync(
                "org.freedesktop.Notifications",
                "/org/freedesktop/Notifications",
                "org.freedesktop.Notifications",
                "Notify",
                GLib.Variant(
                    "(susssasa{sv}i)",
                    (
                        APP_TITLE,
                        int(replaces_id),
                        APP_ID,
                        summary,
                        body,
                        list(actions or ()),
                        hints,
                        0 if resident else int(expire_timeout),
                    ),
                ),
                GLib.VariantType("(u)"),
                Gio.DBusCallFlags.NONE,
                1500,
                None,
            )
            return int(result.unpack()[0])
        except Exception:
            return replaces_id

    def _close_desktop_notification(self, notif_id: int) -> None:
        if notif_id <= 0:
            return
        self._bg_notif_targets_by_id.pop(notif_id, None)
        conn = self._dbus_conn
        if conn is None:
            return
        try:
            conn.call_sync(
                "org.freedesktop.Notifications",
                "/org/freedesktop/Notifications",
                "org.freedesktop.Notifications",
                "CloseNotification",
                GLib.Variant("(u)", (int(notif_id),)),
                None,
                Gio.DBusCallFlags.NONE,
                1000,
                None,
            )
        except Exception:
            pass

    def _push_bg_progress_notification(self, target_id: str, *, force: bool = False) -> None:
        if not self._background_mode:
            return
        state = self._active_updates.get(target_id)
        if state is None:
            return
        now = time.monotonic()
        if not force and (now - self._bg_notif_last_push.get(target_id, 0.0)) < 0.25:
            return
        self._bg_notif_last_push[target_id] = now
        pct = int(round(max(0.0, min(1.0, float(state.get("fraction") or 0.0))) * 100))
        name = str(state.get("name") or target_id)
        size_txt = format_size_progress(state.get("downloaded_bytes"), state.get("total_bytes"))
        if state.get("cancelling"):
            body = "Cancelling…"
        elif size_txt:
            body = size_txt
        elif state.get("status") and pct == 0:
            body = str(state["status"])
        else:
            body = "Downloading in the background"
        prev_id = self._bg_notif_ids.get(target_id, 0)
        new_id = self._send_desktop_notification(
            summary=f"Updating {name}",
            body=body,
            replaces_id=prev_id,
            progress=pct,
            resident=True,
            actions=["cancel", "Cancel"],
            expire_timeout=0,
        )
        if new_id > 0:
            if prev_id > 0 and prev_id != new_id:
                self._bg_notif_targets_by_id.pop(prev_id, None)
            self._bg_notif_ids[target_id] = new_id
            self._bg_notif_targets_by_id[new_id] = target_id

    def _finish_bg_notification(self, target_id: str, summary: str, body: str = "") -> None:
        notif_id = self._bg_notif_ids.pop(target_id, 0)
        self._bg_notif_last_push.pop(target_id, None)
        if notif_id > 0:
            self._close_desktop_notification(notif_id)
        if self._background_mode:
            self._send_desktop_notification(
                summary=summary,
                body=body,
                replaces_id=0,
                resident=False,
                expire_timeout=4500,
            )
            if not self._cancel_events:
                self._shutdown_and_close()

    def _clear_all_bg_notifications(self) -> None:
        for notif_id in list(self._bg_notif_ids.values()):
            self._close_desktop_notification(notif_id)
        self._bg_notif_ids.clear()
        self._bg_notif_last_push.clear()
        self._bg_notif_targets_by_id.clear()

    def resume_from_background(self) -> None:
        self._background_mode = False
        self._clear_all_bg_notifications()
        self.set_visible(True)
        self.present()

    def _shutdown_and_close(self) -> None:
        self._background_mode = False
        self._clear_all_bg_notifications()
        if self._dbus_conn is not None and self._dbus_action_sub_id:
            try:
                self._dbus_conn.signal_unsubscribe(self._dbus_action_sub_id)
            except Exception:
                pass
            self._dbus_action_sub_id = 0
        if self._theme_monitor is not None:
            try:
                self._theme_monitor.cancel()
            except Exception:
                pass
        for ev in list(self._cancel_events.values()):
            ev.set()
        self._executor.shutdown(wait=False, cancel_futures=True)
        app = self.get_application()
        if app is not None:
            app.quit()
        else:
            self.destroy()

    def _on_close_request(self, *_args: Any) -> bool:
        if self._cancel_events:
            # Keep active downloads alive in the background with resident progress notifications.
            self._background_mode = True
            self.set_visible(False)
            for tid in list(self._cancel_events):
                if tid not in self._active_updates:
                    self._active_updates[tid] = {
                        "fraction": 0.0,
                        "status": "Working in the background…",
                        "cancelling": False,
                        "name": tid,
                    }
                self._push_bg_progress_notification(tid, force=True)
            return True
        self._shutdown_and_close()
        return False

    def _apply_css(self) -> None:
        if self._css_provider is None:
            self._css_provider = Gtk.CssProvider()
            display = Gdk.Display.get_default()
            if display is not None:
                Gtk.StyleContext.add_provider_for_display(
                    display, self._css_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
                )
        self._css_provider.load_from_string(build_store_css(self.palette))

    def _watch_theme_palette(self) -> None:
        try:
            gfile = Gio.File.new_for_path(str(self._palette_path.parent))
            monitor = gfile.monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, None)
            monitor.connect("changed", self._on_theme_palette_changed)
            self._theme_monitor = monitor
        except Exception:
            self._theme_monitor = None

    def _on_theme_palette_changed(self, _monitor, file, other_file, event) -> None:
        if event not in (Gio.FileMonitorEvent.CHANGES_DONE_HINT, Gio.FileMonitorEvent.CREATED,
                         Gio.FileMonitorEvent.MOVED_IN, Gio.FileMonitorEvent.RENAMED):
            return
        target = other_file if event == Gio.FileMonitorEvent.RENAMED else file
        if target is None or target.get_basename() != self._palette_path.name:
            return
        new_palette = load_store_palette(self._palette_path)
        if new_palette == self.palette:
            return
        self.palette = new_palette
        self._apply_css()
        if self._brand_icon is not None:
            paintable = _make_brand_paintable(self.palette["fg"])
            if paintable is not None:
                self._brand_icon.set_from_paintable(paintable)
        if self._hero_icon is not None:
            paintable = _make_brand_paintable(self.palette["fg"])
            if paintable is not None:
                self._hero_icon.set_from_paintable(paintable)

    def _ui_icon(self, icon_name: str, size: int = 16) -> Gtk.Image:
        return _make_ui_icon(icon_name, self.palette["fg-muted"], size=size)

    def _make_inline_progress(
        self,
        on_cancel: Callable[[], None],
        *,
        bar_width: int = 80,
        hexpand_bar: bool = False,
        show_size_label: bool = False,
        show_pct_label: bool = False,
        show_status_label: bool = False,
        spinner_size: int = 14,
    ) -> dict[str, Any]:
        """Compact vector spinner + flat 4px progress bar + optional size / % + cancel button."""
        wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        wrap.set_visible(False)

        row = Gtk.Box(spacing=7, valign=Gtk.Align.CENTER)
        spinner = _StoreSpinner(size=spinner_size, color_fn=lambda: self.palette["primary"])
        spinner.set_valign(Gtk.Align.CENTER)

        bar = Gtk.ProgressBar()
        bar.add_css_class("store-progress")
        bar.set_fraction(0.0)
        bar.set_valign(Gtk.Align.CENTER)
        if hexpand_bar:
            bar.set_hexpand(True)
        else:
            bar.set_size_request(bar_width, -1)

        size_lbl: Gtk.Label | None = None
        if show_size_label:
            size_lbl = Gtk.Label(label="", xalign=1)
            size_lbl.add_css_class("progress-pct")
            size_lbl.set_width_chars(18)
            size_lbl.set_max_width_chars(20)
            size_lbl.set_valign(Gtk.Align.CENTER)

        pct_lbl: Gtk.Label | None = None
        if show_pct_label:
            pct_lbl = Gtk.Label(label="…", xalign=1)
            pct_lbl.add_css_class("progress-pct")
            pct_lbl.set_width_chars(4)
            pct_lbl.set_max_width_chars(4)
            pct_lbl.set_valign(Gtk.Align.CENTER)

        cancel_btn = Gtk.Button()
        cancel_btn.set_child(self._ui_icon("cancel", size=13))
        cancel_btn.add_css_class("btn-icon-subtle")
        cancel_btn.set_can_focus(False)
        cancel_btn.set_tooltip_text("Cancel")
        cancel_btn.connect("clicked", lambda _b: on_cancel())

        row.append(spinner)
        row.append(bar)
        if size_lbl is not None:
            row.append(size_lbl)
        if pct_lbl is not None:
            row.append(pct_lbl)
        row.append(cancel_btn)
        wrap.append(row)

        status_lbl: Gtk.Label | None = None
        if show_status_label:
            status_lbl = Gtk.Label(label="", xalign=0)
            status_lbl.add_css_class("progress-log")
            status_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            status_lbl.set_lines(4)
            wrap.append(status_lbl)

        return {
            "box": wrap,
            "spinner": spinner,
            "bar": bar,
            "size_lbl": size_lbl,
            "pct_lbl": pct_lbl,
            "cancel_btn": cancel_btn,
            "status_lbl": status_lbl,
            "log_lines": [],
            "pulse_id": None,
            "determinate": False,
        }

    @staticmethod
    def _format_log_tail(lines: list[str]) -> str:
        if not lines:
            return ""
        if len(lines) >= 4:
            return "…\n" + "\n".join(lines[-3:])
        return "\n".join(lines)

    def _start_inline_progress(self, prog: dict[str, Any], status_text: str = "") -> None:
        self._stop_inline_progress(prog, hide=False)
        prog["determinate"] = False
        prog["log_lines"] = [status_text] if status_text else []
        prog["bar"].set_fraction(0.0)
        prog["bar"].set_pulse_step(0.08)
        if prog.get("size_lbl") is not None:
            prog["size_lbl"].set_text("")
        if prog.get("pct_lbl") is not None:
            prog["pct_lbl"].set_text("…")
        prog["cancel_btn"].set_sensitive(True)
        prog["cancel_btn"].set_tooltip_text("Cancel")
        if prog["status_lbl"] is not None:
            prog["status_lbl"].set_text(self._format_log_tail(prog["log_lines"]))
        prog["box"].set_visible(True)
        prog["spinner"].start()

        def _pulse() -> bool:
            if not prog["box"].get_visible() or prog["determinate"]:
                prog["pulse_id"] = None
                return False
            prog["bar"].pulse()
            return True

        prog["pulse_id"] = GLib.timeout_add(140, _pulse)

    def _update_inline_progress(
        self,
        prog: dict[str, Any],
        *,
        fraction: float | None = None,
        status_text: str | None = None,
        downloaded_bytes: int | None = None,
        total_bytes: int | None = None,
    ) -> None:
        if status_text and prog["status_lbl"] is not None:
            cleaned = status_text.strip()
            if cleaned and (not prog["log_lines"] or prog["log_lines"][-1] != cleaned):
                prog["log_lines"].append(cleaned)
                prog["status_lbl"].set_text(self._format_log_tail(prog["log_lines"]))
        size_txt = format_size_progress(downloaded_bytes, total_bytes)
        if size_txt:
            if prog.get("size_lbl") is not None:
                prog["size_lbl"].set_text(size_txt)
            prog["bar"].set_tooltip_text(size_txt)
        if fraction is not None and fraction > 0.0:
            clamped = max(0.0, min(1.0, fraction))
            prog["determinate"] = True
            if prog["pulse_id"] is not None:
                GLib.source_remove(prog["pulse_id"])
                prog["pulse_id"] = None
            prog["bar"].set_fraction(clamped)
            if prog.get("pct_lbl") is not None:
                prog["pct_lbl"].set_text(f"{int(round(clamped * 100))}%")

    def _mark_inline_progress_cancelling(self, prog: dict[str, Any]) -> None:
        prog["cancel_btn"].set_sensitive(False)
        prog["cancel_btn"].set_tooltip_text("Cancelling…")
        if prog.get("pct_lbl") is not None:
            prog["pct_lbl"].set_text("…")

    def _stop_inline_progress(self, prog: dict[str, Any], *, hide: bool = True) -> None:
        if prog["pulse_id"] is not None:
            GLib.source_remove(prog["pulse_id"])
            prog["pulse_id"] = None
        prog["determinate"] = False
        prog["log_lines"] = []
        prog["spinner"].stop()
        prog["bar"].set_fraction(0.0)
        prog["bar"].set_tooltip_text(None)
        if prog.get("size_lbl") is not None:
            prog["size_lbl"].set_text("")
        if prog.get("pct_lbl") is not None:
            prog["pct_lbl"].set_text("…")
        prog["cancel_btn"].set_sensitive(True)
        prog["cancel_btn"].set_tooltip_text("Cancel")
        if hide:
            prog["box"].set_visible(False)

    def _build_ui(self) -> None:
        # Keep the top bar inside the main window content wrapped in Gtk.WindowHandle
        # (with a hidden empty titlebar) so true fullscreen NEVER hides navigation,
        # while floating mode remains draggable via the top bar.
        hidden_tb = Gtk.Box()
        hidden_tb.set_visible(False)
        self.set_titlebar(hidden_tb)

        header = Gtk.CenterBox()
        header.add_css_class("store-header")
        header.set_shrink_center_last(False)

        # Left: compact Kanso K emblem + "Store"
        brand_box = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        brand_box.add_css_class("brand-box")
        self._brand_icon = _make_brand_icon(22, color=self.palette["fg"])
        brand_box.append(self._brand_icon)
        brand_lbl = Gtk.Label(label="Store")
        brand_lbl.add_css_class("brand-title")
        brand_box.append(brand_lbl)
        header.set_start_widget(brand_box)

        # Center: Borderless typographic tabs (Apps · Models · Updates)
        nav_bar = Gtk.Box(spacing=4, valign=Gtk.Align.CENTER)
        nav_bar.add_css_class("nav-pill-bar")
        nav_labels = (("apps", "Apps"), ("models", "Models"), ("updates", "Updates"))
        for view_key, label in nav_labels:
            btn = Gtk.Button()
            btn.add_css_class("nav-pill")
            btn.set_can_focus(False)
            if view_key == "updates":
                inner = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
                inner.append(Gtk.Label(label=label))
                badge = Gtk.Label(label="")
                badge.add_css_class("nav-badge")
                badge.set_visible(False)
                inner.append(badge)
                self.updates_badge = badge
                btn.set_child(inner)
            else:
                btn.set_label(label)
            btn.connect("clicked", lambda _b, key=view_key: self.switch_view(key))
            nav_bar.append(btn)
            self.nav_buttons[view_key] = btn
        header.set_center_widget(nav_bar)

        # Right: Minimal search entry + native window controls
        right_box = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER, halign=Gtk.Align.END)
        self.search_entry = Gtk.Entry()
        self.search_entry.add_css_class("store-search")
        self.search_entry.set_placeholder_text("Search…")
        self.search_entry.set_icon_from_icon_name(Gtk.EntryIconPosition.PRIMARY, "system-search-symbolic")
        self.search_entry.set_width_chars(10)
        self.search_entry.set_max_width_chars(18)
        self.search_entry.set_hexpand(False)
        self.search_entry.connect("changed", self._on_search_changed)
        search_key = Gtk.EventControllerKey()
        search_key.connect(
            "key-pressed",
            lambda _ctrl, keyval, _keycode, _state: (
                (self.set_focus(None), True)[1] if keyval == Gdk.KEY_Escape else False
            ),
        )
        self.search_entry.add_controller(search_key)
        right_box.append(self.search_entry)

        win_controls = Gtk.WindowControls(side=Gtk.PackType.END)
        win_controls.set_valign(Gtk.Align.CENTER)
        right_box.append(win_controls)
        header.set_end_widget(right_box)

        # Lock left/right header slots to equal horizontal width so center tabs never shift on Updates.
        header_sg = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        header_sg.add_widget(brand_box)
        header_sg.add_widget(right_box)
        self._header_sg = header_sg

        header_handle = Gtk.WindowHandle()
        header_handle.set_child(header)
        self._header_bar = header

        # Root overlay (content stack + calm themed crossfade toast)
        overlay = Gtk.Overlay()
        overlay.set_vexpand(True)
        overlay.set_hexpand(True)
        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_transition_duration(120)
        self.stack.set_hhomogeneous(False)
        self.stack.set_vhomogeneous(False)
        self.stack.set_vexpand(True)
        self.stack.set_hexpand(True)

        self.stack.add_named(self._build_apps_view(), "apps")
        self.stack.add_named(self._build_models_view(), "models")
        self.stack.add_named(self._build_updates_view(), "updates")
        overlay.set_child(self.stack)

        # Calm themed bottom toast with crisp 120ms crossfade
        self._toast_revealer = Gtk.Revealer()
        self._toast_revealer.set_transition_type(Gtk.RevealerTransitionType.CROSSFADE)
        self._toast_revealer.set_transition_duration(120)
        self._toast_revealer.set_halign(Gtk.Align.CENTER)
        self._toast_revealer.set_valign(Gtk.Align.END)
        self._toast_revealer.set_can_target(False)
        self._toast_label = Gtk.Label(label="")
        self._toast_label.add_css_class("store-toast")
        self._toast_revealer.set_child(self._toast_label)
        overlay.add_overlay(self._toast_revealer)

        root_vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        root_vbox.append(header_handle)
        root_vbox.append(overlay)

        # Clicking anywhere outside the search entry clears focus so the cursor stops blinking.
        unfocus_click = Gtk.GestureClick()
        unfocus_click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)

        def _on_root_pressed(_gesture: Gtk.GestureClick, _n: int, x: float, y: float) -> None:
            if self.get_focus() is None:
                return
            picked = root_vbox.pick(x, y, Gtk.PickFlags.DEFAULT)
            if picked is not None and (picked is self.search_entry or picked.is_ancestor(self.search_entry)):
                return
            self.set_focus(None)

        unfocus_click.connect("pressed", _on_root_pressed)
        root_vbox.add_controller(unfocus_click)
        self.set_child(root_vbox)

    # ------------------------------------------------------------------
    # Navigation, Toast, & Search
    # ------------------------------------------------------------------
    def _wrap_scroll(self, view_key: str, inner: Gtk.Widget) -> Gtk.ScrolledWindow:
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_vexpand(True)
        scroll.set_hexpand(True)
        scroll.set_can_focus(False)
        scroll.set_child(_ClampContainer(inner, max_width=1200))
        viewport = scroll.get_child()
        if viewport is not None:
            viewport.set_can_focus(False)
            if hasattr(viewport, "set_scroll_to_focus"):
                viewport.set_scroll_to_focus(False)
        self._scrollers[view_key] = scroll
        return scroll

    def _reset_scroll(self, view_key: str) -> None:
        scroll = self._scrollers.get(view_key)
        if scroll is not None:
            vadj = scroll.get_vadjustment()
            if vadj is not None:
                vadj.set_value(0.0)

    def switch_view(self, view_key: str) -> None:
        if view_key == "harnesses":
            view_key = "apps"
            self.select_category("ai")
        if view_key not in VIEW_ORDER:
            return
        self.stack.set_visible_child_name(view_key)
        for key, btn in self.nav_buttons.items():
            if key == view_key:
                btn.add_css_class("nav-active")
            else:
                btn.remove_css_class("nav-active")
        self.search_entry.set_visible(view_key in ("apps", "models"))
        self.set_focus(None)
        GLib.idle_add(lambda k=view_key: (self._reset_scroll(k), False)[1])

    def select_category(self, category_key: str) -> None:
        self._active_category = category_key
        for key, btn in self.cat_buttons.items():
            if key == category_key:
                btn.add_css_class("cat-active")
            else:
                btn.remove_css_class("cat-active")
        self._apply_filters()
        self._reset_scroll("apps")

    def show_toast(self, message: str, *, persist: bool = False) -> None:
        if self._toast_timeout_id is not None:
            GLib.source_remove(self._toast_timeout_id)
            self._toast_timeout_id = None
        self._toast_label.set_text(message)
        self._toast_revealer.set_reveal_child(True)
        if not persist:
            def _hide() -> bool:
                self._toast_revealer.set_reveal_child(False)
                self._toast_timeout_id = None
                return False
            self._toast_timeout_id = GLib.timeout_add(3600, _hide)

    def set_status(self, message: str) -> None:
        self.show_toast(message)

    def _on_search_changed(self, entry: Gtk.Entry) -> None:
        self._search_text = entry.get_text().strip().lower()
        self._apply_filters()

    def _apply_filters(self) -> None:
        q = self._search_text
        cat = self._active_category

        # Filter AI & Agents cards
        visible_harnesses = 0
        show_ai_section = cat in ("all", "ai", "installed")
        for hid, rec in self.harness_widgets.items():
            haystack = rec["search_text"]
            matches_query = (not q) or (q in haystack)
            matches_cat = show_ai_section
            if cat == "installed":
                matches_cat = rec["any_installed"]()
            visible = matches_query and matches_cat
            rec["flow_child"].set_visible(visible)
            if visible:
                visible_harnesses += 1

        self._ai_section_box.set_visible(visible_harnesses > 0)

        # Filter Apps cards
        visible_apps = 0
        for iid, rec in self.app_widgets.items():
            haystack = rec["search_text"]
            matches_query = (not q) or (q in haystack)
            item_cat = rec["category"]
            if cat == "all":
                matches_cat = True
            elif cat == "installed":
                matches_cat = rec["is_installed"]()
            elif cat == "ai":
                matches_cat = False
            else:
                matches_cat = item_cat == cat
            visible = matches_query and matches_cat
            rec["flow_child"].set_visible(visible)
            if visible:
                visible_apps += 1

        self._apps_section_box.set_visible(visible_apps > 0)
        if visible_harnesses > 0:
            self._apps_section_box.add_css_class("section-spacer")
        else:
            self._apps_section_box.remove_css_class("section-spacer")
        self._apps_section_title.set_visible(cat == "all" and visible_harnesses > 0)
        self._apps_empty_label.set_visible(visible_harnesses == 0 and visible_apps == 0)

        # Filter Models rows (supports grouped sub-segments like English / Multilingual)
        for group_key, group_rec in self._model_groups.items():
            subgroups = group_rec.get("subgroups")
            if subgroups:
                total_shown = 0
                for sub_rec in subgroups:
                    sub_shown = 0
                    for idx, mid in enumerate(sub_rec["ids"]):
                        rec = self.model_widgets[mid]
                        vis = (not q) or (q in rec["search_text"])
                        rec["row"].set_visible(vis)
                        if idx > 0:
                            rec["sep"].set_visible(vis and sub_shown > 0)
                        if vis:
                            sub_shown += 1
                    sub_rec["box"].set_visible(sub_shown > 0)
                    total_shown += sub_shown
                group_rec["box"].set_visible(total_shown > 0)
            else:
                shown = 0
                for idx, mid in enumerate(group_rec["ids"]):
                    rec = self.model_widgets[mid]
                    vis = (not q) or (q in rec["search_text"])
                    rec["row"].set_visible(vis)
                    if idx > 0:
                        rec["sep"].set_visible(vis and shown > 0)
                    if vis:
                        shown += 1
                group_rec["box"].set_visible(shown > 0)

    def _run_async(
        self,
        fn: Callable[[], Any],
        on_success: Callable[[Any], None],
        on_error: Callable[[Exception], None],
    ) -> None:
        def _worker() -> None:
            try:
                result = fn()
            except Exception as exc:
                GLib.idle_add(lambda e=exc: (on_error(e), False)[1])
            else:
                GLib.idle_add(lambda r=result: (on_success(r), False)[1])
        self._executor.submit(_worker)

    # ------------------------------------------------------------------
    # Deep-Link Auto-Download & Auto-Remove (from System Settings -> Voice & Speech)
    # ------------------------------------------------------------------
    def open_and_install(self, target_id: str, view_key: str | None = None) -> None:
        if view_key:
            self.switch_view(view_key)
        self.present()
        self._trigger_deep_link_install(target_id)

    def open_and_remove(self, target_id: str, view_key: str | None = None) -> None:
        if view_key:
            self.switch_view(view_key)
        self.present()
        self._trigger_deep_link_remove(target_id)

    def _trigger_deep_link_install(self, target_id: str) -> bool:
        if target_id in self.model_widgets:
            self.switch_view("models")
            rec = self.model_widgets[target_id]
            rec["row"].add_css_class("model-row-highlight")
            if not rec["is_installed"]():
                self._start_model_download(rec["item"])
            else:
                self.show_toast(f"{rec['display_name']} is already downloaded.")
            return False
        if target_id in self.app_widgets:
            self.switch_view("apps")
            rec = self.app_widgets[target_id]
            if not rec["is_installed"]():
                self._install_app_async(rec["item"])
            return False
        if target_id in self.harness_widgets:
            self.switch_view("apps")
            self.select_category("ai")
            return False
        if ":" in target_id:
            harness_id, _, slot_key = target_id.partition(":")
            rec = self.harness_widgets.get(harness_id)
            if rec is not None and slot_key in rec["slots"]:
                self.switch_view("apps")
                self.select_category("ai")
                if not rec["installed_flags"].get(slot_key):
                    self._install_harness_slot_async(harness_id, slot_key)
                return False
        self.show_toast(f"Could not find '{target_id}' in Kanso Store.")
        return False

    def _trigger_deep_link_remove(self, target_id: str) -> bool:
        if target_id in self.model_widgets:
            self.switch_view("models")
            rec = self.model_widgets[target_id]
            rec["row"].add_css_class("model-row-highlight")
            if rec["is_installed"]():
                self._delete_model_async(rec["item"])
            else:
                self.show_toast(f"{rec['display_name']} is not installed.")
            return False
        if target_id in self.app_widgets:
            self.switch_view("apps")
            rec = self.app_widgets[target_id]
            if rec["is_installed"]():
                self._remove_app_async(rec["item"])
            else:
                self.show_toast(f"{rec['item']['name']} is not installed.")
            return False
        if ":" in target_id:
            harness_id, _, slot_key = target_id.partition(":")
            rec = self.harness_widgets.get(harness_id)
            if rec is not None and slot_key in rec["slots"]:
                self.switch_view("apps")
                self.select_category("ai")
                if rec["installed_flags"].get(slot_key):
                    self._remove_harness_slot_async(harness_id, slot_key)
                else:
                    self.show_toast(f"{rec['slots'][slot_key]['slot'].get('name', harness_id)} is not installed.")
                return False
        self.show_toast(f"Could not find '{target_id}' in Kanso Store.")
        return False

    # ------------------------------------------------------------------
    # View 1: Apps (Unified Store with 2x2 AI & Agents Category)
    # ------------------------------------------------------------------
    def _build_apps_view(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        page.add_css_class("store-scroll-area")

        # Category bar: single horizontally scrollable row of compact pills
        # (never wraps into awkward multi-row pileups at narrower widths).
        cat_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        cat_row.add_css_class("category-bar")
        for key, label in CATEGORIES:
            btn = Gtk.Button(label=label)
            btn.add_css_class("cat-pill")
            btn.set_can_focus(False)
            btn.set_hexpand(False)
            if key == self._active_category:
                btn.add_css_class("cat-active")
            btn.connect("clicked", lambda _b, k=key: self.select_category(k))
            cat_row.append(btn)
            self.cat_buttons[key] = btn
        cat_scroll = Gtk.ScrolledWindow()
        cat_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        cat_scroll.set_overlay_scrolling(True)
        cat_scroll.set_propagate_natural_height(True)
        cat_scroll.set_can_focus(False)
        cat_scroll.set_child(cat_row)
        page.append(cat_scroll)

        # Section A: AI & Agents (2-column on wide windows, collapses to 1-column when narrow)
        self._ai_section_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        ai_title = Gtk.Label(label="AI & Agents", xalign=0)
        ai_title.add_css_class("section-heading")
        self._ai_section_box.append(ai_title)

        ai_grid = Gtk.FlowBox()
        ai_grid.add_css_class("store-grid")
        ai_grid.set_selection_mode(Gtk.SelectionMode.NONE)
        ai_grid.set_homogeneous(True)
        ai_grid.set_min_children_per_line(1)
        ai_grid.set_max_children_per_line(2)
        ai_grid.set_column_spacing(14)
        ai_grid.set_row_spacing(14)

        for harness in self.backend.list_harnesses():
            card, rec = self._make_harness_card(harness)
            ai_grid.append(card)
            flow_child = card.get_parent()
            flow_child.set_can_focus(False)
            rec["flow_child"] = flow_child
            self.harness_widgets[harness["id"]] = rec
        self._ai_section_box.append(ai_grid)
        page.append(self._ai_section_box)

        # Section B: Curated Apps
        self._apps_section_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._apps_section_box.add_css_class("section-spacer")
        self._apps_section_title = Gtk.Label(label="Apps", xalign=0)
        self._apps_section_title.add_css_class("section-heading")
        self._apps_section_box.append(self._apps_section_title)

        apps_grid = Gtk.FlowBox()
        apps_grid.add_css_class("store-grid")
        apps_grid.set_selection_mode(Gtk.SelectionMode.NONE)
        apps_grid.set_homogeneous(True)
        apps_grid.set_min_children_per_line(1)
        apps_grid.set_max_children_per_line(2)
        apps_grid.set_column_spacing(14)
        apps_grid.set_row_spacing(14)

        harness_ids = set(self.harness_widgets)
        for item in self.backend.list_apps():
            if item["id"] in harness_ids:
                continue
            card, rec = self._make_app_card(item)
            apps_grid.append(card)
            flow_child = card.get_parent()
            flow_child.set_can_focus(False)
            rec["flow_child"] = flow_child
            self.app_widgets[item["id"]] = rec
        self._apps_section_box.append(apps_grid)
        page.append(self._apps_section_box)

        self._apps_empty_label = Gtk.Label(label="No matching apps found.")
        self._apps_empty_label.add_css_class("empty-state")
        self._apps_empty_label.set_visible(False)
        page.append(self._apps_empty_label)

        trademark_lbl = Gtk.Label(
            label="Product names and logos are trademarks of their respective owners. No affiliation or endorsement is implied.",
            xalign=0.5,
            wrap=True,
        )
        trademark_lbl.add_css_class("store-trademark-notice")
        trademark_lbl.set_justify(Gtk.Justification.CENTER)
        trademark_lbl.set_margin_top(20)
        page.append(trademark_lbl)

        return self._wrap_scroll("apps", page)

    def _make_harness_card(self, harness: dict[str, Any]) -> tuple[Gtk.Box, dict[str, Any]]:
        hid = harness["id"]
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        card.add_css_class("store-card")

        # Top row: Official Icon + Name + Clean 1-line summary
        top = Gtk.Box(spacing=14, valign=Gtk.Align.CENTER)
        top.append(_make_app_icon(hid, 42))

        text_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        title_lbl = Gtk.Label(label=harness["name"], xalign=0)
        title_lbl.add_css_class("item-title")
        title_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        text_col.append(title_lbl)

        summary_text = harness["summary"]
        sub_lbl = Gtk.Label(label=summary_text, xalign=0, wrap=True)
        sub_lbl.add_css_class("item-summary")
        sub_lbl.set_lines(2)
        sub_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        text_col.append(sub_lbl)
        top.append(text_col)
        card.append(top)

        # Whisper-thin hairline separator
        hairline = Gtk.Box()
        hairline.add_css_class("card-hairline")
        card.append(hairline)

        # Strictly symmetric 50/50 CLI | Desktop bar (collapses to stacked rows on narrow windows)
        slots_bar = Gtk.FlowBox()
        slots_bar.set_selection_mode(Gtk.SelectionMode.NONE)
        slots_bar.set_homogeneous(True)
        slots_bar.set_min_children_per_line(1)
        slots_bar.set_max_children_per_line(2)
        slots_bar.set_column_spacing(0)
        slots_bar.set_row_spacing(6)
        slot_controls: dict[str, dict[str, Any]] = {}
        installed_flags = {"cli": False, "desktop": False}

        for idx, slot_key in enumerate(("cli", "desktop")):
            slot = harness["slots"][slot_key]
            is_aur = bool(slot.get("opt_in_required") or slot.get("update_channel") == "community_aur")
            is_upstream = bool(slot.get("upstream_installer"))
            slot_box = Gtk.Box(spacing=6, hexpand=True, valign=Gtk.Align.CENTER)
            slot_box.add_css_class("slot-col-left" if idx == 0 else "slot-col-right")

            label_box = Gtk.Box(spacing=5, hexpand=True, valign=Gtk.Align.CENTER)
            slot_lbl = Gtk.Label(label=slot.get("slot_label", slot_key.upper()), xalign=0)
            slot_lbl.add_css_class("slot-label")
            label_box.append(slot_lbl)
            if is_aur:
                aur_tag = Gtk.Label(label="AUR")
                aur_tag.add_css_class("aur-tag")
                aur_tag.set_tooltip_text("Community AUR package (opt-in)")
                label_box.append(aur_tag)
            elif is_upstream:
                up_tag = Gtk.Label(label="Upstream")
                up_tag.add_css_class("upstream-tag")
                up_tag.set_tooltip_text("Direct official vendor release (user-space)")
                label_box.append(up_tag)
            slot_box.append(label_box)

            get_btn = Gtk.Button(label="Get")
            get_btn.add_css_class("btn-get")
            get_btn.set_can_focus(False)
            get_btn.connect(
                "clicked",
                lambda _b, h=hid, sk=slot_key, aur=is_aur: self._install_harness_slot_async(h, sk, aur_opt_in=aur),
            )

            update_btn = Gtk.Button(label="Update")
            update_btn.add_css_class("btn-update")
            update_btn.set_can_focus(False)
            update_btn.set_visible(False)
            update_btn.connect(
                "clicked",
                lambda _b, h=hid, sk=slot_key, aur=is_aur: self._update_harness_slot_async(h, sk, aur_opt_in=aur),
            )

            open_btn = Gtk.Button(label="Open")
            open_btn.add_css_class("btn-secondary")
            open_btn.add_css_class("btn-open")
            open_btn.set_can_focus(False)
            open_btn.set_visible(False)
            open_btn.connect(
                "clicked",
                lambda _b, h=hid, sk=slot_key: self._launch_harness_slot(h, sk),
            )

            more_btn = self._make_overflow_button(
                details_lines=self._harness_slot_details(harness, slot_key),
                on_uninstall=lambda h=hid, sk=slot_key: self._remove_harness_slot_async(h, sk),
            )
            more_btn.set_visible(False)

            slot_prog = self._make_inline_progress(
                lambda tid=f"{hid}:{slot_key}": self._cancel_download(tid),
                bar_width=64,
            )

            # Place overflow (...) and conditional Update BEFORE Open so Open and Get align flush-right.
            slot_box.append(more_btn)
            slot_box.append(update_btn)
            slot_box.append(open_btn)
            slot_box.append(get_btn)
            slot_box.append(slot_prog["box"])
            slots_bar.append(slot_box)
            slot_child = slot_box.get_parent()
            if slot_child is not None:
                slot_child.set_can_focus(False)

            slot_controls[slot_key] = {
                "box": slot_box,
                "get_btn": get_btn,
                "update_btn": update_btn,
                "open_btn": open_btn,
                "more_btn": more_btn,
                "prog": slot_prog,
                "slot": slot,
                "is_aur": is_aur,
                "is_upstream": is_upstream,
            }

        card.append(slots_bar)
        search_text = " ".join([
            harness["name"],
            harness["provider"],
            summary_text,
            harness["id"],
            *(s.get("command", "") for s in harness["slots"].values()),
            *(s.get("package", "") for s in harness["slots"].values()),
        ]).lower()

        return card, {
            "card": card,
            "slots_bar": slots_bar,
            "harness": harness,
            "slots": slot_controls,
            "installed_flags": installed_flags,
            "any_installed": lambda f=installed_flags: any(f.values()),
            "search_text": search_text,
        }

    def _harness_slot_details(self, harness: dict[str, Any], slot_key: str) -> list[tuple[str, str]]:
        slot = harness["slots"][slot_key]
        lines = [
            ("Name", slot.get("name", harness["name"])),
            ("Provider", harness.get("provider", "")),
        ]
        if slot.get("resolved_package") or slot.get("package"):
            lines.append(("Package", slot.get("resolved_package") or slot["package"]))
        if slot.get("command"):
            lines.append(("Command", slot["command"]))
        if slot.get("installed_version"):
            lines.append(("Version", str(slot["installed_version"])))
        if slot.get("upstream_installer"):
            lines.append(("Source", "Direct upstream release (user-space)"))
        elif slot.get("managed_runtime") == "openclaw":
            lines.append(("Source", "Kanso-managed pinned runtime (user-space)"))
        elif slot.get("update_channel") == "community_aur":
            lines.append(("Source", "Community AUR (opt-in)"))
        elif slot.get("lane") == "user-runtime":
            lines.append(("Source", "User-space runtime"))
        else:
            lines.append(("Source", f"Official ({slot.get('repo', 'kanso')})"))
        return lines

    def _make_app_card(self, item: dict[str, Any]) -> tuple[Gtk.Box, dict[str, Any]]:
        iid = item["id"]
        is_aur = bool(item.get("opt_in_required") or item.get("update_channel") == "community_aur")

        card = Gtk.Box(spacing=14, valign=Gtk.Align.CENTER)
        card.add_css_class("store-card")
        card.append(_make_app_icon(iid, 44))

        text_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        title_row = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
        name_lbl = Gtk.Label(label=item["name"], xalign=0)
        name_lbl.add_css_class("item-title")
        name_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        title_row.append(name_lbl)
        if is_aur:
            aur_tag = Gtk.Label(label="AUR")
            aur_tag.add_css_class("aur-tag")
            aur_tag.set_tooltip_text("Community AUR package (opt-in)")
            title_row.append(aur_tag)
        text_col.append(title_row)

        summary_text = item["summary"]
        sub_lbl = Gtk.Label(label=summary_text, xalign=0, wrap=True)
        sub_lbl.add_css_class("item-summary")
        sub_lbl.set_lines(2)
        sub_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        text_col.append(sub_lbl)
        card.append(text_col)

        actions = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
        get_btn = Gtk.Button(label="Get")
        get_btn.add_css_class("btn-get")
        get_btn.set_can_focus(False)
        get_btn.connect("clicked", lambda _b, it=item: self._install_app_async(it))

        update_btn = Gtk.Button(label="Update")
        update_btn.add_css_class("btn-update")
        update_btn.set_can_focus(False)
        update_btn.set_visible(False)
        update_btn.connect("clicked", lambda _b, it=item: self._update_app_async(it))

        open_btn = Gtk.Button(label="Open")
        open_btn.add_css_class("btn-secondary")
        open_btn.add_css_class("btn-open")
        open_btn.set_can_focus(False)
        open_btn.set_visible(False)
        open_btn.connect("clicked", lambda _b, it=item: self._launch_app(it))

        pkg_name = item.get("resolved_package") or item.get("package", iid)
        more_btn = self._make_overflow_button(
            details_lines=[
                ("Name", item["name"]),
                ("Package", pkg_name),
                ("Source", "Community AUR (opt-in)" if is_aur else f"Official ({item.get('repo', 'extra')})"),
            ],
            on_uninstall=lambda it=item: self._remove_app_async(it),
        )
        more_btn.set_visible(False)

        app_prog = self._make_inline_progress(
            lambda tid=iid: self._cancel_download(tid),
            bar_width=76,
        )

        # Place overflow (...) and conditional Update BEFORE Open so Open and Get align flush-right.
        actions.append(more_btn)
        actions.append(update_btn)
        actions.append(open_btn)
        actions.append(get_btn)
        actions.append(app_prog["box"])
        card.append(actions)

        state = {"installed": False}
        search_text = " ".join([
            item["name"], summary_text, pkg_name, iid,
            item.get("category", ""), item.get("command", ""), item.get("desktop_id", ""),
        ]).lower()
        return card, {
            "card": card,
            "item": item,
            "category": item.get("category", "other"),
            "get_btn": get_btn,
            "update_btn": update_btn,
            "open_btn": open_btn,
            "more_btn": more_btn,
            "prog": app_prog,
            "state": state,
            "is_installed": lambda s=state: s["installed"],
            "search_text": search_text,
        }

    def _make_overflow_button(
        self,
        *,
        details_lines: list[tuple[str, str]],
        on_uninstall: Callable[[], None],
    ) -> Gtk.MenuButton:
        btn = Gtk.MenuButton()
        btn.set_child(self._ui_icon("more", size=15))
        btn.add_css_class("btn-icon-subtle")
        btn.set_can_focus(False)

        pop = Gtk.Popover()
        menu_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        menu_box.set_size_request(160, -1)

        details_btn = Gtk.Button(label="Details")
        details_btn.add_css_class("btn-menu-item")
        details_btn.set_halign(Gtk.Align.FILL)
        details_btn.connect(
            "clicked",
            lambda _b, p=pop, lines=details_lines: (p.popdown(), self._show_details_dialog(lines)),
        )
        menu_box.append(details_btn)

        uninstall_btn = Gtk.Button(label="Uninstall")
        uninstall_btn.add_css_class("btn-danger-item")
        uninstall_btn.set_halign(Gtk.Align.FILL)
        uninstall_btn.connect(
            "clicked",
            lambda _b, p=pop, cb=on_uninstall: (p.popdown(), cb()),
        )
        menu_box.append(uninstall_btn)

        pop.set_child(menu_box)
        btn.set_popover(pop)
        return btn

    def _build_details_dialog(self, lines: list[tuple[str, str]]) -> tuple[Gtk.Window, list[Gtk.Label], Gtk.Button]:
        win = Gtk.Window(transient_for=self, modal=True, title="Details", resizable=False)
        win.set_default_size(340, -1)
        win.add_css_class("kanso-store")

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(20)
        box.set_margin_bottom(20)
        box.set_margin_start(22)
        box.set_margin_end(22)

        value_labels: list[Gtk.Label] = []
        for key, val in lines:
            row = Gtk.Box(spacing=12)
            k_lbl = Gtk.Label(label=key, xalign=0)
            k_lbl.add_css_class("item-summary")
            k_lbl.set_size_request(86, -1)
            v_lbl = Gtk.Label(label=val, xalign=0, selectable=False, hexpand=True)
            v_lbl.set_can_focus(False)
            v_lbl.add_css_class("pkg-name")
            value_labels.append(v_lbl)
            row.append(k_lbl)
            row.append(v_lbl)
            box.append(row)

        close_btn = Gtk.Button(label="Done")
        close_btn.add_css_class("btn-secondary")
        close_btn.set_halign(Gtk.Align.END)
        close_btn.set_margin_top(6)
        close_btn.connect("clicked", lambda _b: win.close())
        box.append(close_btn)

        win.set_child(box)
        win.set_default_widget(close_btn)
        return win, value_labels, close_btn

    def _show_details_dialog(self, lines: list[tuple[str, str]]) -> Gtk.Window:
        win, _labels, close_btn = self._build_details_dialog(lines)
        win.present()
        GLib.idle_add(lambda: (close_btn.grab_focus(), False)[1])
        return win

    # ------------------------------------------------------------------
    # View 2: Models (2 English + 2 Multilingual Whisper + Kokoro-82M + Phonon)
    # ------------------------------------------------------------------
    def _build_models_view(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        page.add_css_class("store-scroll-area")

        self._model_groups: dict[str, dict[str, Any]] = {}
        all_models = self.backend.list_models()
        stt_models = [m for m in all_models if m.get("category") == "speech-stt"]
        tts_models = [m for m in all_models if m.get("category") == "speech-tts"]

        if stt_models:
            stt_section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            heading = Gtk.Label(label="Speech to Text", xalign=0)
            heading.add_css_class("section-heading")
            stt_section.append(heading)

            stt_subgroups_spec = (
                ("English", [m for m in stt_models if m.get("language") == "en"]),
                ("Multilingual", [m for m in stt_models if m.get("language") != "en"]),
            )
            sub_records: list[dict[str, Any]] = []
            all_stt_ids: list[str] = []
            for sub_idx, (sub_title, sub_models) in enumerate(stt_subgroups_spec):
                if not sub_models:
                    continue
                sub_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
                if sub_idx > 0:
                    sub_box.add_css_class("model-sub-spacer")

                sub_lbl = Gtk.Label(label=sub_title, xalign=0)
                sub_lbl.add_css_class("model-subhead")
                sub_box.append(sub_lbl)

                group_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
                group_card.add_css_class("store-group-card")

                sub_ids: list[str] = []
                for idx, item in enumerate(sub_models):
                    sep = Gtk.Box()
                    sep.add_css_class("row-sep")
                    if idx > 0:
                        group_card.append(sep)
                    row, rec = self._make_model_row(item, "model-stt", sep)
                    group_card.append(row)
                    self.model_widgets[item["id"]] = rec
                    sub_ids.append(item["id"])
                    all_stt_ids.append(item["id"])

                sub_box.append(group_card)
                stt_section.append(sub_box)
                sub_records.append({"title": sub_title, "box": sub_box, "ids": sub_ids})

            page.append(stt_section)
            self._model_groups["stt"] = {
                "box": stt_section,
                "ids": all_stt_ids,
                "subgroups": sub_records,
            }

        if tts_models:
            tts_section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            if stt_models:
                tts_section.add_css_class("section-spacer")

            heading = Gtk.Label(label="Text to Speech", xalign=0)
            heading.add_css_class("section-heading")
            tts_section.append(heading)

            group_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            group_card.add_css_class("store-group-card")

            tts_ids: list[str] = []
            for idx, item in enumerate(tts_models):
                sep = Gtk.Box()
                sep.add_css_class("row-sep")
                if idx > 0:
                    group_card.append(sep)
                row, rec = self._make_model_row(item, "model-tts", sep)
                group_card.append(row)
                self.model_widgets[item["id"]] = rec
                tts_ids.append(item["id"])

            tts_section.append(group_card)
            page.append(tts_section)
            self._model_groups["tts"] = {"box": tts_section, "ids": tts_ids}

        return self._wrap_scroll("models", page)

    def _make_model_row(self, item: dict[str, Any], icon_name: str, sep: Gtk.Box) -> tuple[Gtk.Box, dict[str, Any]]:
        mid = item["id"]
        display_name, clean_desc = MODEL_DISPLAY_NAMES.get(mid, (item["name"], item["summary"]))
        size_label = item.get("size_label", "")

        row = Gtk.Box(spacing=14, valign=Gtk.Align.CENTER)
        row.add_css_class("model-row")

        icon = _make_ui_icon(icon_name, size=20)
        icon.add_css_class("model-icon-circle")
        row.append(icon)

        text_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        title_lbl = Gtk.Label(label=display_name, xalign=0)
        title_lbl.add_css_class("item-title")
        title_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        text_col.append(title_lbl)

        subtitle = f"{clean_desc} · {size_label}" if size_label else clean_desc
        sub_lbl = Gtk.Label(label=subtitle, xalign=0, wrap=True)
        sub_lbl.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        sub_lbl.add_css_class("item-summary")
        text_col.append(sub_lbl)
        row.append(text_col)

        # Inline download progress (vector spinner + 0.0 bar + size + % + cancel × icon)
        prog_box = Gtk.Box(spacing=7, valign=Gtk.Align.CENTER)
        prog_box.set_visible(False)
        spinner = _StoreSpinner(size=13, color_fn=lambda: self.palette["primary"])
        spinner.set_valign(Gtk.Align.CENTER)
        progress = Gtk.ProgressBar()
        progress.add_css_class("store-progress")
        progress.set_fraction(0.0)
        progress.set_size_request(88, -1)
        progress.set_valign(Gtk.Align.CENTER)
        size_lbl = Gtk.Label(label="", xalign=1)
        size_lbl.add_css_class("progress-pct")
        size_lbl.set_width_chars(18)
        size_lbl.set_max_width_chars(20)
        pct_lbl = Gtk.Label(label="0%", xalign=1)
        pct_lbl.add_css_class("progress-pct")
        pct_lbl.set_width_chars(4)
        pct_lbl.set_max_width_chars(4)
        cancel_btn = Gtk.Button()
        cancel_btn.set_child(self._ui_icon("cancel", size=13))
        cancel_btn.add_css_class("btn-icon-subtle")
        cancel_btn.set_can_focus(False)
        cancel_btn.set_tooltip_text("Cancel download")
        cancel_btn.connect("clicked", lambda _b, k=mid: self._cancel_download(k))
        prog_box.append(spinner)
        prog_box.append(progress)
        prog_box.append(size_lbl)
        prog_box.append(pct_lbl)
        prog_box.append(cancel_btn)
        row.append(prog_box)

        # Idle actions
        dl_btn = Gtk.Button(label="Get")
        dl_btn.add_css_class("btn-get")
        dl_btn.set_valign(Gtk.Align.CENTER)
        dl_btn.set_can_focus(False)
        dl_btn.connect("clicked", lambda _b, it=item: self._start_model_download(it))

        installed_box = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
        installed_box.set_visible(False)
        installed_pill = Gtk.Label(label="Installed")
        installed_pill.add_css_class("installed-tag")
        del_btn = Gtk.Button()
        del_btn.set_child(self._ui_icon("trash", size=15))
        del_btn.add_css_class("btn-icon-subtle")
        del_btn.set_can_focus(False)
        del_btn.set_tooltip_text(f"Delete {display_name}")
        del_btn.connect("clicked", lambda _b, it=item: self._delete_model_async(it))
        installed_box.append(installed_pill)
        installed_box.append(del_btn)

        row.append(dl_btn)
        row.append(installed_box)

        state = {"installed": False}
        return row, {
            "row": row,
            "sep": sep,
            "item": item,
            "display_name": display_name,
            "sub_lbl": sub_lbl,
            "clean_desc": clean_desc,
            "size_label": size_label,
            "dl_btn": dl_btn,
            "installed_box": installed_box,
            "prog_box": prog_box,
            "spinner": spinner,
            "progress": progress,
            "size_lbl": size_lbl,
            "pct_lbl": pct_lbl,
            "cancel_btn": cancel_btn,
            "del_btn": del_btn,
            "state": state,
            "is_installed": lambda s=state: s["installed"],
            "search_text": f"{display_name} {clean_desc} {item['name']} {mid}".lower(),
        }

    # ------------------------------------------------------------------
    # View 3: Updates (Hero Official Updates + Separate Community AUR)
    # ------------------------------------------------------------------
    def _build_updates_view(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        page.add_css_class("store-scroll-area")

        # Gentle non-blocking restart prompt list (shown only for updated apps still running).
        restart_prompts_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        restart_prompts_box.set_visible(False)
        page.append(restart_prompts_box)
        self._restart_prompts_box = restart_prompts_box
        self._restart_prompts: dict[str, Gtk.Box] = {}

        # Card 1: Official Kanso OS & Arch System Updates
        official_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        official_card.add_css_class("updates-hero-card")

        hero_top = Gtk.Box(spacing=14, valign=Gtk.Align.CENTER)
        hero_icon = _make_brand_icon(20, color=self.palette["fg"])
        hero_icon.add_css_class("updates-hero-icon")
        self._hero_icon = hero_icon
        hero_top.append(hero_icon)

        hero_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, hexpand=True)
        hero_title = Gtk.Label(label="System Updates", xalign=0)
        hero_title.add_css_class("updates-hero-title")
        hero_title.set_ellipsize(Pango.EllipsizeMode.END)
        hero_sub = Gtk.Label(label="Checking for updates…", xalign=0, wrap=True)
        hero_sub.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        hero_sub.add_css_class("updates-sub")
        hero_text.append(hero_title)
        hero_text.append(hero_sub)
        hero_top.append(hero_text)

        refresh_btn = Gtk.Button()
        refresh_btn.set_child(self._ui_icon("refresh", size=15))
        refresh_btn.add_css_class("btn-icon-subtle")
        refresh_btn.set_tooltip_text("Check for updates")
        refresh_btn.set_can_focus(False)
        refresh_btn.connect(
            "clicked",
            lambda _b: (self.check_official_updates_async(), self.check_upstream_updates_async()),
        )

        update_btn = Gtk.Button(label="Update Now")
        update_btn.add_css_class("btn-primary")
        update_btn.set_can_focus(False)
        update_btn.set_sensitive(False)
        update_btn.connect("clicked", lambda _b: self._apply_official_updates_async())

        hero_top.append(refresh_btn)
        hero_top.append(update_btn)
        official_card.append(hero_top)

        official_prog = self._make_inline_progress(
            lambda: self._cancel_download("official_pacman"),
            hexpand_bar=True,
            show_pct_label=True,
            show_status_label=True,
        )
        official_prog["box"].set_margin_top(12)
        official_progress = official_prog["bar"]
        official_card.append(official_prog["box"])

        # Interactive decision handoff banner (hidden until pacman dry-run reports conflicts/replacements)
        official_interactive_box = Gtk.Box(spacing=12, valign=Gtk.Align.CENTER)
        official_interactive_box.add_css_class("interactive-banner")
        official_interactive_box.set_visible(False)
        official_interactive_lbl = Gtk.Label(label="", xalign=0, wrap=True, hexpand=True)
        official_interactive_lbl.add_css_class("interactive-banner-text")
        official_terminal_btn = Gtk.Button(label="Open in Terminal")
        official_terminal_btn.add_css_class("btn-secondary")
        official_terminal_btn.set_can_focus(False)
        official_terminal_btn.connect("clicked", lambda _b: self._open_interactive_terminal("official_pacman"))
        official_interactive_box.append(official_interactive_lbl)
        official_interactive_box.append(official_terminal_btn)
        official_card.append(official_interactive_box)

        # Retired default packages banner (hidden unless unused retired defaults exist)
        retired_defaults_box = Gtk.Box(spacing=10, valign=Gtk.Align.CENTER)
        retired_defaults_box.add_css_class("interactive-banner")
        retired_defaults_box.set_visible(False)
        retired_defaults_lbl = Gtk.Label(label="", xalign=0, wrap=True, hexpand=True)
        retired_defaults_lbl.add_css_class("interactive-banner-text")
        retired_keep_btn = Gtk.Button(label="Keep")
        retired_keep_btn.add_css_class("btn-secondary")
        retired_keep_btn.set_can_focus(False)
        retired_keep_btn.connect("clicked", lambda _b: self._keep_retired_defaults())
        retired_remove_btn = Gtk.Button(label="Remove")
        retired_remove_btn.add_css_class("btn-secondary")
        retired_remove_btn.set_can_focus(False)
        retired_remove_btn.connect("clicked", lambda _b: self._remove_retired_defaults())
        retired_defaults_box.append(retired_defaults_lbl)
        retired_defaults_box.append(retired_keep_btn)
        retired_defaults_box.append(retired_remove_btn)
        official_card.append(retired_defaults_box)

        # Collapsible disclosure for package list (Kanso OS packages always listed FIRST!)
        disclosure_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        disclosure_wrap.set_visible(False)

        hairline = Gtk.Box()
        hairline.add_css_class("card-hairline")
        disclosure_wrap.append(hairline)

        disclosure_btn = Gtk.Button(label="▸ Show packages")
        disclosure_btn.add_css_class("disclosure-btn")
        disclosure_btn.set_halign(Gtk.Align.START)
        disclosure_btn.set_can_focus(False)
        disclosure_wrap.append(disclosure_btn)

        revealer = Gtk.Revealer()
        revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        revealer.set_transition_duration(160)

        pkg_scroll = Gtk.ScrolledWindow()
        pkg_scroll.add_css_class("pkg-list-scroll")
        pkg_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        pkg_scroll.set_max_content_height(240)
        pkg_scroll.set_propagate_natural_height(True)

        official_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        pkg_scroll.set_child(official_list)
        revealer.set_child(pkg_scroll)
        disclosure_wrap.append(revealer)
        official_card.append(disclosure_wrap)

        def _toggle_official_list(_b: Gtk.Button) -> None:
            now = not revealer.get_reveal_child()
            revealer.set_reveal_child(now)
            count = self.updates_widgets.get("official_count", 0)
            disclosure_btn.set_label(f"{'▾ Hide' if now else '▸ Show'} {count} packages")

        disclosure_btn.connect("clicked", _toggle_official_list)
        page.append(official_card)

        # Card 1b: Direct Upstream App Updates (Antigravity, ChatGPT) — hidden when 0 updates!
        upstream_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        upstream_card.add_css_class("aur-card")
        upstream_card.set_visible(False)

        up_top = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        up_title = Gtk.Label(label="App Updates", xalign=0)
        up_title.add_css_class("item-title")
        up_tag = Gtk.Label(label="Upstream")
        up_tag.add_css_class("upstream-tag")
        up_top.append(up_title)
        up_top.append(up_tag)
        upstream_card.append(up_top)

        upstream_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        upstream_card.append(upstream_list)
        page.append(upstream_card)

        # Card 2: Community Packages (AUR) — Strictly separated & always visible above the fold
        aur_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        aur_card.add_css_class("aur-card")

        aur_top = Gtk.Box(spacing=14, valign=Gtk.Align.CENTER)
        aur_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, hexpand=True)
        aur_title_row = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        aur_title = Gtk.Label(label="Community Packages", xalign=0)
        aur_title.add_css_class("item-title")
        aur_title.set_ellipsize(Pango.EllipsizeMode.END)
        aur_tag = Gtk.Label(label="AUR")
        aur_tag.add_css_class("aur-tag")
        aur_title_row.append(aur_title)
        aur_title_row.append(aur_tag)
        aur_text.append(aur_title_row)

        aur_note = Gtk.Label(
            label=f"{COMMUNITY_AUR_HONESTY_BANNER}. Never mixed into official Kanso OS updates.",
            xalign=0,
            wrap=True,
        )
        aur_note.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        aur_note.add_css_class("updates-sub")
        aur_text.append(aur_note)
        aur_top.append(aur_text)

        aur_switch = Gtk.Switch()
        aur_switch.set_active(False)
        aur_switch.set_valign(Gtk.Align.CENTER)
        aur_switch.connect("state-set", self._on_aur_opt_in_toggled)
        aur_top.append(aur_switch)
        aur_card.append(aur_top)

        aur_body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        aur_body.set_visible(False)

        aur_actions = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        aur_status = Gtk.Label(label="Not checked yet.", xalign=0, hexpand=True, wrap=True)
        aur_status.add_css_class("updates-sub")
        check_aur_btn = Gtk.Button(label="Check")
        check_aur_btn.add_css_class("btn-secondary")
        check_aur_btn.set_can_focus(False)
        check_aur_btn.connect("clicked", lambda _b: self.check_community_aur_async())
        apply_aur_btn = Gtk.Button(label="Update AUR")
        apply_aur_btn.add_css_class("btn-get")
        apply_aur_btn.set_can_focus(False)
        apply_aur_btn.set_visible(False)
        apply_aur_btn.connect("clicked", lambda _b: self._apply_community_aur_async())
        aur_terminal_btn = Gtk.Button(label="Open in Terminal")
        aur_terminal_btn.add_css_class("btn-secondary")
        aur_terminal_btn.set_can_focus(False)
        aur_terminal_btn.set_visible(False)
        aur_terminal_btn.connect("clicked", lambda _b: self._open_interactive_terminal("community_aur"))
        aur_actions.append(aur_status)
        aur_actions.append(check_aur_btn)
        aur_actions.append(aur_terminal_btn)
        aur_actions.append(apply_aur_btn)
        aur_body.append(aur_actions)

        aur_prog = self._make_inline_progress(
            lambda: self._cancel_download("community_aur"),
            hexpand_bar=True,
            show_pct_label=True,
            show_status_label=True,
        )
        aur_progress = aur_prog["bar"]
        aur_body.append(aur_prog["box"])

        aur_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        aur_body.append(aur_list)
        aur_card.append(aur_body)
        page.append(aur_card)

        self.updates_widgets = {
            "official_title": hero_title,
            "official_sub": hero_sub,
            "refresh_btn": refresh_btn,
            "apply_official_btn": update_btn,
            "official_progress": official_prog["box"],
            "official_prog": official_prog,
            "official_interactive_box": official_interactive_box,
            "official_interactive_lbl": official_interactive_lbl,
            "official_terminal_btn": official_terminal_btn,
            "retired_defaults_box": retired_defaults_box,
            "retired_defaults_lbl": retired_defaults_lbl,
            "retired_keep_btn": retired_keep_btn,
            "retired_remove_btn": retired_remove_btn,
            "retired_defaults_pkgs": [],
            "official_disclosure_wrap": disclosure_wrap,
            "official_disclosure_btn": disclosure_btn,
            "official_revealer": revealer,
            "official_list": official_list,
            "official_count": 0,
            "upstream_card": upstream_card,
            "upstream_list": upstream_list,
            "upstream_count": 0,
            "aur_switch": aur_switch,
            "aur_body": aur_body,
            "aur_status": aur_status,
            "check_aur_btn": check_aur_btn,
            "apply_aur_btn": apply_aur_btn,
            "aur_terminal_btn": aur_terminal_btn,
            "aur_progress": aur_prog["box"],
            "aur_prog": aur_prog,
            "aur_list": aur_list,
        }
        return self._wrap_scroll("updates", page)

    # ------------------------------------------------------------------
    # State Refresh
    # ------------------------------------------------------------------
    def refresh_all_async(self) -> None:
        self._refresh_catalog_states_async()
        self.check_official_updates_async()
        self.check_upstream_updates_async()

    def _refresh_catalog_states_async(self) -> None:
        def _probe() -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
            pkgs = self.backend.installed_pacman_packages()
            return (
                self.backend.list_harnesses(installed_pkgs=pkgs),
                self.backend.list_apps(installed_pkgs=pkgs),
                self.backend.list_models(),
            )

        def _apply(payload: tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]) -> None:
            self._apply_catalog_states(*payload)

        self._run_async(_probe, _apply, lambda e: self.show_toast(f"Refresh failed: {e}"))

    def _apply_catalog_states(
        self,
        harnesses: list[dict[str, Any]],
        apps: list[dict[str, Any]],
        models: list[dict[str, Any]],
    ) -> None:
        for harness in harnesses:
            rec = self.harness_widgets.get(harness["id"])
            if not rec:
                continue
            for slot_key in ("cli", "desktop"):
                installed = bool(harness["slots"][slot_key]["installed"])
                rec["installed_flags"][slot_key] = installed
                ctrl = rec["slots"][slot_key]
                if not ctrl["prog"]["box"].get_visible():
                    ctrl["get_btn"].set_visible(not installed)
                    ctrl["open_btn"].set_visible(installed)
                    ctrl["more_btn"].set_visible(installed)

        for item in apps:
            rec = self.app_widgets.get(item["id"])
            if not rec:
                continue
            installed = bool(item["installed"])
            rec["state"]["installed"] = installed
            if not rec["prog"]["box"].get_visible():
                rec["get_btn"].set_visible(not installed)
                rec["open_btn"].set_visible(installed)
                rec["more_btn"].set_visible(installed)

        for model in models:
            rec = self.model_widgets.get(model["id"])
            if not rec:
                continue
            installed = bool(model["installed"])
            rec["state"]["installed"] = installed
            if not rec["prog_box"].get_visible():
                rec["dl_btn"].set_visible(not installed)
                rec["installed_box"].set_visible(installed)
            size_txt = model.get("disk_label") or rec["size_label"]
            rec["sub_lbl"].set_text(f"{rec['clean_desc']} · {size_txt}" if size_txt else rec["clean_desc"])

        self._sync_card_update_badges()
        self._apply_filters()

    def _update_updates_tab_badge(self) -> None:
        if self.updates_badge is None:
            return
        total = int(self.updates_widgets.get("official_count", 0)) + int(
            self.updates_widgets.get("upstream_count", 0)
        )
        self.updates_badge.set_text(str(total))
        self.updates_badge.set_visible(total > 0)

    def _sync_card_update_badges(self) -> None:
        """Show per-app Update buttons strictly for installed Upstream apps with a newer version.

        Arch/Kanso pacman and Community AUR packages are updated cleanly in the Updates view
        (avoiding Arch partial upgrades and keeping Apps aligned 1:1 with App Updates).
        """
        for hid, rec in self.harness_widgets.items():
            for slot_key in ("cli", "desktop"):
                ctrl = rec["slots"][slot_key]
                installed = bool(rec["installed_flags"].get(slot_key))
                target_id = f"{hid}:{slot_key}"
                slot = ctrl.get("slot") or {}
                up_info = (
                    self._available_upstream_updates.get(target_id)
                    if (ctrl.get("is_upstream") or slot.get("managed_runtime") == "openclaw")
                    else None
                )
                has_update = installed and (up_info is not None) and (not ctrl["prog"]["box"].get_visible())
                ctrl["update_btn"].set_visible(has_update)
                if up_info is not None:
                    ctrl["update_btn"].set_tooltip_text(
                        f"Update available: {up_info.old_version} → {up_info.new_version}"
                    )
                else:
                    ctrl["update_btn"].set_tooltip_text(None)

        for iid, rec in self.app_widgets.items():
            rec["update_btn"].set_visible(False)
            rec["update_btn"].set_tooltip_text(None)

    # ------------------------------------------------------------------
    # Actions — Agent Harnesses & Curated Apps
    # ------------------------------------------------------------------
    def _set_slot_busy(self, ctrl: dict[str, Any], busy: bool) -> None:
        if busy:
            ctrl["get_btn"].set_visible(False)
            ctrl["update_btn"].set_visible(False)
            ctrl["open_btn"].set_visible(False)
            ctrl["more_btn"].set_visible(False)
            self._start_inline_progress(ctrl["prog"])
        else:
            self._stop_inline_progress(ctrl["prog"], hide=True)

    def _set_app_busy(self, rec: dict[str, Any], busy: bool) -> None:
        if busy:
            rec["get_btn"].set_visible(False)
            rec["update_btn"].set_visible(False)
            rec["open_btn"].set_visible(False)
            rec["more_btn"].set_visible(False)
            self._start_inline_progress(rec["prog"])
        else:
            self._stop_inline_progress(rec["prog"], hide=True)

    def _install_harness_slot_async(self, harness_id: str, slot_key: str, *, aur_opt_in: bool = False) -> None:
        rec = self.harness_widgets[harness_id]
        ctrl = rec["slots"][slot_key]
        slot = ctrl["slot"]
        target_id = f"{harness_id}:{slot_key}"
        if target_id in self._cancel_events:
            return
        cancel_ev = threading.Event()
        self._cancel_events[target_id] = cancel_ev
        self._active_updates[target_id] = {
            "fraction": 0.0,
            "status": "",
            "cancelling": False,
            "name": slot["name"],
        }
        self._set_slot_busy(ctrl, True)
        if ctrl.get("is_upstream"):
            self.show_toast(f"Downloading {slot['name']} from official upstream…", persist=True)
        else:
            self.show_toast(f"Installing {slot['name']}…", persist=True)

        def _on_progress(prog: DownloadProgress) -> None:
            if prog.phase == "downloading" and (prog.total_bytes or prog.downloaded_bytes):
                frac = max(0.0, min(1.0, float(prog.fraction or 0.0)))
                dl_b, tot_b = prog.downloaded_bytes, prog.total_bytes
                def _tick(f: float = frac, d: int = dl_b, t: int | None = tot_b) -> bool:
                    state = self._active_updates.get(target_id)
                    if state is not None:
                        state["fraction"] = f
                        state["downloaded_bytes"] = d
                        state["total_bytes"] = t
                    self._update_inline_progress(
                        ctrl["prog"],
                        fraction=f if t else None,
                        downloaded_bytes=d,
                        total_bytes=t,
                    )
                    self._push_bg_progress_notification(target_id)
                    return False
                GLib.idle_add(_tick)

        def _done(_res: Any) -> None:
            self._cancel_events.pop(target_id, None)
            self._active_updates.pop(target_id, None)
            self._set_slot_busy(ctrl, False)
            self.show_toast(f"Installed {slot['name']}")
            self._finish_bg_notification(target_id, f"Installed {slot['name']}")
            self._refresh_catalog_states_async()
            if ctrl.get("is_upstream"):
                self.check_upstream_updates_async()

        def _err(exc: Exception) -> None:
            self._cancel_events.pop(target_id, None)
            self._active_updates.pop(target_id, None)
            self._set_slot_busy(ctrl, False)
            self._refresh_catalog_states_async()
            if isinstance(exc, DownloadCancelledError):
                self.show_toast(f"Cancelled {slot['name']}")
                self._finish_bg_notification(target_id, f"Cancelled {slot['name']}")
            else:
                self.show_toast(f"Could not install {slot['name']}: {exc}")
                self._finish_bg_notification(target_id, f"Could not install {slot['name']}", str(exc))

        self._run_async(
            lambda: self.backend.install(
                target_id,
                allow_aur=aur_opt_in,
                progress_cb=_on_progress,
                cancel_event=cancel_ev,
            ),
            _done,
            _err,
        )

    def _sync_upstream_row_state(self, target_id: str) -> None:
        row_rec = self._upstream_rows.get(target_id)
        if row_rec is None:
            return
        state = self._active_updates.get(target_id)
        if state is None:
            self._stop_inline_progress(row_rec["prog"], hide=True)
            row_rec["upd_btn"].set_visible(True)
            row_rec["upd_btn"].set_sensitive(True)
            return
        row_rec["upd_btn"].set_visible(False)
        if not row_rec["prog"]["box"].get_visible():
            self._start_inline_progress(row_rec["prog"])
        frac = float(state.get("fraction") or 0.0)
        dl_b = state.get("downloaded_bytes")
        tot_b = state.get("total_bytes")
        if frac > 0.0 or dl_b:
            self._update_inline_progress(
                row_rec["prog"],
                fraction=frac if frac > 0.0 else None,
                downloaded_bytes=dl_b,
                total_bytes=tot_b,
            )
        if state.get("cancelling"):
            self._mark_inline_progress_cancelling(row_rec["prog"])

    def show_restart_prompt(self, target_id: str, name: str) -> None:
        """Show a gentle non-blocking banner offering a graceful SIGTERM restart."""
        if target_id in self._restart_prompts:
            return
        row = Gtk.Box(spacing=10, valign=Gtk.Align.CENTER)
        row.add_css_class("interactive-banner")
        lbl = Gtk.Label(
            label=f"{name} updated — save unsaved work, then restart when ready.",
            xalign=0,
            wrap=True,
            hexpand=True,
        )
        lbl.add_css_class("interactive-banner-text")
        later_btn = Gtk.Button(label="Later")
        later_btn.add_css_class("btn-secondary")
        later_btn.set_can_focus(False)
        later_btn.connect("clicked", lambda _b, tid=target_id: self.dismiss_restart_prompt(tid))

        restart_btn = Gtk.Button(label="Restart")
        restart_btn.add_css_class("btn-update")
        restart_btn.set_can_focus(False)
        restart_btn.connect(
            "clicked",
            lambda _b, tid=target_id, nm=name, rb=restart_btn, lb=later_btn: self._restart_target_async(tid, nm, rb, lb),
        )
        row.append(lbl)
        row.append(later_btn)
        row.append(restart_btn)
        self._restart_prompts[target_id] = row
        self._restart_prompts_box.append(row)
        self._restart_prompts_box.set_visible(True)

    def dismiss_restart_prompt(self, target_id: str) -> None:
        row = self._restart_prompts.pop(target_id, None)
        if row is not None:
            self._restart_prompts_box.remove(row)
        self._restart_prompts_box.set_visible(bool(self._restart_prompts))

    def _restart_target_async(
        self,
        target_id: str,
        name: str,
        restart_btn: Gtk.Button,
        later_btn: Gtk.Button,
    ) -> None:
        restart_btn.set_sensitive(False)
        later_btn.set_sensitive(False)
        restart_btn.set_label("Restarting…")
        self.show_toast(f"Closing {name} gracefully…", persist=True)

        def _done(res: Any) -> None:
            if res.ok:
                self.dismiss_restart_prompt(target_id)
                self.show_toast(res.message)
            else:
                restart_btn.set_sensitive(True)
                later_btn.set_sensitive(True)
                restart_btn.set_label("Restart")
                self.show_toast(res.message)

        def _err(exc: Exception) -> None:
            restart_btn.set_sensitive(True)
            later_btn.set_sensitive(True)
            restart_btn.set_label("Restart")
            self.show_toast(f"Could not restart {name}: {exc}")

        self._run_async(lambda: self.backend.graceful_restart_target(target_id), _done, _err)

    def _handle_post_update_restart(self, target_id: str, name: str, base_message: str) -> None:
        if self.backend.is_target_running(target_id):
            self.show_restart_prompt(target_id, name)
            self.show_toast(f"{name} updated — save work and restart when ready.")
            self._finish_bg_notification(
                target_id,
                f"Updated {name}",
                "Save unsaved work and restart the app to use the new version.",
            )
        else:
            self.show_toast(base_message)
            self._finish_bg_notification(target_id, f"Updated {name}", base_message)

    def _update_harness_slot_async(
        self,
        harness_id: str,
        slot_key: str,
        *,
        aur_opt_in: bool = False,
        extra_btn: Gtk.Button | None = None,
    ) -> None:
        rec = self.harness_widgets[harness_id]
        ctrl = rec["slots"][slot_key]
        slot = ctrl["slot"]
        target_id = f"{harness_id}:{slot_key}"
        if target_id in self._cancel_events:
            return
        cancel_ev = threading.Event()
        self._cancel_events[target_id] = cancel_ev
        self._active_updates[target_id] = {
            "fraction": 0.0,
            "status": "Starting…",
            "cancelling": False,
            "name": slot["name"],
        }
        self._set_slot_busy(ctrl, True)
        self._sync_upstream_row_state(target_id)
        if extra_btn is not None and target_id not in self._upstream_rows:
            extra_btn.set_sensitive(False)
            extra_btn.set_label("Updating…")
        self.show_toast(f"Updating {slot['name']}…", persist=True)

        def _on_progress(prog: DownloadProgress) -> None:
            if prog.phase == "downloading" and (prog.total_bytes or prog.downloaded_bytes):
                frac = max(0.0, min(1.0, float(prog.fraction or 0.0)))
                dl_b, tot_b = prog.downloaded_bytes, prog.total_bytes
                def _tick(f: float = frac, d: int = dl_b, t: int | None = tot_b) -> bool:
                    state = self._active_updates.get(target_id)
                    if state is None:
                        return False
                    state["fraction"] = f
                    state["downloaded_bytes"] = d
                    state["total_bytes"] = t
                    self._update_inline_progress(
                        ctrl["prog"],
                        fraction=f if t else None,
                        downloaded_bytes=d,
                        total_bytes=t,
                    )
                    row_rec = self._upstream_rows.get(target_id)
                    if row_rec is not None:
                        self._update_inline_progress(
                            row_rec["prog"],
                            fraction=f if t else None,
                            downloaded_bytes=d,
                            total_bytes=t,
                        )
                    elif extra_btn is not None and t:
                        extra_btn.set_label(f"{int(round(f * 100))}%")
                    self._push_bg_progress_notification(target_id)
                    return False
                GLib.idle_add(_tick)
            elif prog.phase == "preparing" and prog.filename:
                msg = str(prog.filename)
                def _prep(m: str = msg) -> bool:
                    state = self._active_updates.get(target_id)
                    if state is not None:
                        state["status"] = m
                        row_rec = self._upstream_rows.get(target_id)
                        if row_rec is not None and not state.get("cancelling"):
                            row_rec["prog"]["bar"].set_tooltip_text(m)
                        self._push_bg_progress_notification(target_id)
                    return False
                GLib.idle_add(_prep)

        def _done(res: Any) -> None:
            self._cancel_events.pop(target_id, None)
            self._active_updates.pop(target_id, None)
            self._set_slot_busy(ctrl, False)
            self._sync_upstream_row_state(target_id)
            if extra_btn is not None and target_id not in self._upstream_rows:
                extra_btn.set_sensitive(True)
                extra_btn.set_label("Update")
            self._available_upstream_updates.pop(target_id, None)
            self._handle_post_update_restart(target_id, slot["name"], res.message)
            self._refresh_catalog_states_async()
            if ctrl.get("is_upstream") or slot.get("managed_runtime") == "openclaw":
                self.check_upstream_updates_async()
            else:
                self.check_official_updates_async()

        def _err(exc: Exception) -> None:
            self._cancel_events.pop(target_id, None)
            self._active_updates.pop(target_id, None)
            self._set_slot_busy(ctrl, False)
            self._sync_upstream_row_state(target_id)
            if extra_btn is not None and target_id not in self._upstream_rows:
                extra_btn.set_sensitive(True)
                extra_btn.set_label("Update")
            self._refresh_catalog_states_async()
            if isinstance(exc, DownloadCancelledError):
                self.show_toast(f"Cancelled updating {slot['name']}")
                self._finish_bg_notification(target_id, f"Cancelled updating {slot['name']}")
            else:
                self.show_toast(f"Could not update {slot['name']}: {exc}")
                self._finish_bg_notification(target_id, f"Could not update {slot['name']}", str(exc))

        self._run_async(
            lambda: self.backend.install(
                target_id,
                allow_aur=aur_opt_in,
                progress_cb=_on_progress,
                cancel_event=cancel_ev,
            ),
            _done,
            _err,
        )

    def _remove_harness_slot_async(self, harness_id: str, slot_key: str) -> None:
        rec = self.harness_widgets[harness_id]
        slot = rec["slots"][slot_key]["slot"]
        is_aur = bool(slot.get("is_aur") or slot.get("opt_in_required"))
        target_id = f"{harness_id}:{slot_key}"
        self.show_toast(f"Removing {slot['name']}…", persist=True)

        def _done(_res: Any) -> None:
            self.show_toast(f"Removed {slot['name']}")
            self._refresh_catalog_states_async()

        def _err(exc: Exception) -> None:
            self.show_toast(f"Could not remove {slot['name']}: {exc}")

        self._run_async(lambda: self.backend.remove(target_id, allow_aur=is_aur), _done, _err)

    def _launch_harness_slot(self, harness_id: str, slot_key: str) -> None:
        try:
            self.backend.launch(f"{harness_id}:{slot_key}")
        except Exception as exc:
            self.show_toast(f"Launch failed: {exc}")

    def _install_app_async(self, item: dict[str, Any]) -> None:
        iid = item["id"]
        if iid in self._cancel_events:
            return
        rec = self.app_widgets[iid]
        is_aur = bool(item.get("is_aur") or item.get("opt_in_required") or item.get("update_channel") == "community_aur")
        cancel_ev = threading.Event()
        self._cancel_events[iid] = cancel_ev
        self._set_app_busy(rec, True)
        self.show_toast(f"Installing {item['name']}…", persist=True)

        def _done(_res: Any) -> None:
            self._cancel_events.pop(iid, None)
            self._set_app_busy(rec, False)
            self.show_toast(f"Installed {item['name']}")
            self._refresh_catalog_states_async()

        def _err(exc: Exception) -> None:
            self._cancel_events.pop(iid, None)
            self._set_app_busy(rec, False)
            self._refresh_catalog_states_async()
            if isinstance(exc, DownloadCancelledError):
                self.show_toast(f"Cancelled installing {item['name']}")
            else:
                self.show_toast(f"Install failed: {exc}")

        self._run_async(lambda: self.backend.install(iid, allow_aur=is_aur, cancel_event=cancel_ev), _done, _err)

    def _update_app_async(self, item: dict[str, Any]) -> None:
        iid = item["id"]
        if iid in self._cancel_events:
            return
        rec = self.app_widgets[iid]
        is_aur = bool(item.get("is_aur") or item.get("opt_in_required") or item.get("update_channel") == "community_aur")
        pkg = item.get("resolved_package") or item.get("package", iid)
        cancel_ev = threading.Event()
        self._cancel_events[iid] = cancel_ev
        self._set_app_busy(rec, True)
        self.show_toast(f"Updating {item['name']}…", persist=True)

        def _done(_res: Any) -> None:
            self._cancel_events.pop(iid, None)
            self._set_app_busy(rec, False)
            self._available_pkg_updates.pop(pkg, None)
            self._available_aur_updates.pop(pkg, None)
            self.show_toast(f"Updated {item['name']}")
            self._refresh_catalog_states_async()
            self.check_official_updates_async()
            if is_aur and self._aur_opt_in:
                self.check_community_aur_async()

        def _err(exc: Exception) -> None:
            self._cancel_events.pop(iid, None)
            self._set_app_busy(rec, False)
            self._refresh_catalog_states_async()
            if isinstance(exc, DownloadCancelledError):
                self.show_toast(f"Cancelled updating {item['name']}")
            else:
                self.show_toast(f"Update failed: {exc}")

        self._run_async(lambda: self.backend.install(iid, allow_aur=is_aur, cancel_event=cancel_ev), _done, _err)

    def _remove_app_async(self, item: dict[str, Any]) -> None:
        iid = item["id"]
        is_aur = bool(item.get("is_aur") or item.get("opt_in_required") or item.get("update_channel") == "community_aur")
        self.show_toast(f"Removing {item['name']}…", persist=True)

        def _done(_res: Any) -> None:
            self.show_toast(f"Removed {item['name']}")
            self._refresh_catalog_states_async()

        def _err(exc: Exception) -> None:
            self.show_toast(f"Remove failed: {exc}")

        self._run_async(lambda: self.backend.remove(iid, allow_aur=is_aur), _done, _err)

    def _launch_app(self, item: dict[str, Any]) -> None:
        try:
            self.backend.launch(item["id"])
        except Exception as exc:
            self.show_toast(f"Launch failed: {exc}")

    # ------------------------------------------------------------------
    # Actions — Local AI Models (Streaming Download + Cancel + Delete)
    # ------------------------------------------------------------------
    def _cancel_download(self, item_id: str) -> None:
        ev = self._cancel_events.get(item_id)
        if ev is not None:
            ev.set()
        state = self._active_updates.get(item_id)
        if state is not None:
            state["cancelling"] = True
            self.show_toast(f"Cancelling {state['name']}…", persist=True)
            self._push_bg_progress_notification(item_id, force=True)
        # Immediately disable cancel button and reflect cancelling state on all active views.
        if ":" in item_id:
            hid, _, sk = item_id.partition(":")
            hrec = self.harness_widgets.get(hid)
            if hrec is not None and sk in hrec["slots"]:
                self._mark_inline_progress_cancelling(hrec["slots"][sk]["prog"])
            row_rec = self._upstream_rows.get(item_id) or self._aur_rows.get(item_id)
            if row_rec is not None:
                self._mark_inline_progress_cancelling(row_rec["prog"])
        elif item_id in self.app_widgets:
            self._mark_inline_progress_cancelling(self.app_widgets[item_id]["prog"])
        elif item_id in self.model_widgets:
            mrec = self.model_widgets[item_id]
            mrec["cancel_btn"].set_sensitive(False)
            mrec["cancel_btn"].set_tooltip_text("Cancelling…")
            mrec["pct_lbl"].set_text("…")
        elif item_id == "official_pacman":
            self._mark_inline_progress_cancelling(self.updates_widgets["official_prog"])
        elif item_id == "community_aur":
            self._mark_inline_progress_cancelling(self.updates_widgets["aur_prog"])

    def _start_model_download(self, item: dict[str, Any]) -> None:
        mid = item["id"]
        if mid in self._cancel_events:
            return
        rec = self.model_widgets[mid]
        cancel = threading.Event()
        self._cancel_events[mid] = cancel

        # Reset progress strictly to 0.0 BEFORE revealing prog_box (never call pulse -> zero 100% flash!)
        rec["progress"].set_fraction(0.0)
        rec["size_lbl"].set_text("")
        rec["pct_lbl"].set_text("0%")
        rec["cancel_btn"].set_sensitive(True)
        rec["cancel_btn"].set_tooltip_text("Cancel download")
        rec["dl_btn"].set_visible(False)
        rec["installed_box"].set_visible(False)
        rec["prog_box"].set_visible(True)
        rec["spinner"].start()
        self.show_toast(f"Downloading {rec['display_name']}…")

        def _on_progress(prog: DownloadProgress) -> None:
            def _ui() -> bool:
                if mid not in self._cancel_events:
                    return False
                frac = max(0.0, min(1.0, float(prog.fraction or 0.0)))
                rec["progress"].set_fraction(frac)
                rec["size_lbl"].set_text(format_size_progress(prog.downloaded_bytes, prog.total_bytes))
                if prog.phase == "preparing" and prog.downloaded_bytes == 0:
                    rec["pct_lbl"].set_text("…")
                elif prog.total_bytes and prog.total_bytes > 0:
                    rec["pct_lbl"].set_text(f"{int(round(frac * 100))}%")
                else:
                    rec["pct_lbl"].set_text("")
                return False
            GLib.idle_add(_ui)

        def _done(_res: Any) -> None:
            self._cancel_events.pop(mid, None)
            rec["spinner"].stop()
            rec["progress"].set_fraction(0.0)
            rec["prog_box"].set_visible(False)
            rec["row"].remove_css_class("model-row-highlight")
            self.show_toast(f"{rec['display_name']} ready to use.")
            self._refresh_catalog_states_async()

        def _err(exc: Exception) -> None:
            self._cancel_events.pop(mid, None)
            rec["spinner"].stop()
            rec["progress"].set_fraction(0.0)
            rec["prog_box"].set_visible(False)
            rec["dl_btn"].set_visible(True)
            if isinstance(exc, DownloadCancelledError):
                self.show_toast(f"Cancelled {rec['display_name']} download.")
            elif isinstance(exc, ChecksumMismatchError):
                self.show_toast("Download verification failed. File discarded.")
            else:
                self.show_toast(f"Download failed: {exc}")

        self._run_async(
            lambda: self.backend.install(mid, progress_cb=_on_progress, cancel_event=cancel),
            _done,
            _err,
        )

    def _delete_model_async(self, item: dict[str, Any]) -> None:
        mid = item["id"]
        rec = self.model_widgets[mid]

        def _done(_res: Any) -> None:
            rec["row"].remove_css_class("model-row-highlight")
            self.show_toast(f"Deleted {rec['display_name']}")
            self._refresh_catalog_states_async()

        self._run_async(
            lambda: self.backend.remove(mid),
            _done,
            lambda e: self.show_toast(f"Delete failed: {e}"),
        )

    # ------------------------------------------------------------------
    # Actions — Split Updates View
    # ------------------------------------------------------------------
    @staticmethod
    def _clear_box(box: Gtk.Box) -> None:
        child = box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            box.remove(child)
            child = nxt

    def _on_aur_opt_in_toggled(self, _switch: Gtk.Switch, state: bool) -> bool:
        self._aur_opt_in = bool(state)
        w = self.updates_widgets
        w["aur_body"].set_visible(self._aur_opt_in)
        if self._aur_opt_in:
            self.check_community_aur_async()
        else:
            self._clear_box(w["aur_list"])
            w["apply_aur_btn"].set_visible(False)
            w["aur_terminal_btn"].set_visible(False)
            w["aur_status"].set_text("Disabled.")
        return False

    def _open_interactive_terminal(self, channel: str) -> None:
        try:
            res = self.backend.open_interactive_update_terminal(channel)
            self.show_toast(res.message)
        except Exception as exc:
            self.show_toast(f"Could not open terminal: {exc}")

    def _render_retired_defaults(self, retired: list[dict[str, str]]) -> None:
        w = self.updates_widgets
        pkgs = [str(item.get("package", "")) for item in retired if item.get("package")]
        w["retired_defaults_pkgs"] = pkgs
        if not pkgs:
            w["retired_defaults_box"].set_visible(False)
            return
        names = ", ".join(pkgs)
        w["retired_defaults_lbl"].set_text(
            f"No longer bundled by default: {names}. Keep or remove unused package{'s' if len(pkgs) != 1 else ''}?"
        )
        w["retired_keep_btn"].set_sensitive(True)
        w["retired_remove_btn"].set_sensitive(True)
        w["retired_defaults_box"].set_visible(True)

    def _keep_retired_defaults(self) -> None:
        w = self.updates_widgets
        pkgs = list(w.get("retired_defaults_pkgs") or [])
        if not pkgs:
            return
        self.backend.dismiss_retired_defaults(pkgs)
        w["retired_defaults_pkgs"] = []
        w["retired_defaults_box"].set_visible(False)
        self.show_toast(f"Kept {', '.join(pkgs)}.")

    def _remove_retired_defaults(self) -> None:
        w = self.updates_widgets
        pkgs = list(w.get("retired_defaults_pkgs") or [])
        if not pkgs:
            return
        w["retired_keep_btn"].set_sensitive(False)
        w["retired_remove_btn"].set_sensitive(False)

        def _done(res: Any) -> None:
            w["retired_defaults_pkgs"] = []
            w["retired_defaults_box"].set_visible(False)
            self.show_toast(res.message)

        def _err(exc: Exception) -> None:
            w["retired_keep_btn"].set_sensitive(True)
            w["retired_remove_btn"].set_sensitive(True)
            self.show_toast(f"Could not remove {', '.join(pkgs)}: {exc}")

        self._run_async(lambda: self.backend.remove_retired_packages(pkgs), _done, _err)

    def render_official_updates(self, snap: OfficialUpdatesSnapshot) -> None:
        w = self.updates_widgets
        total = snap.total_count
        w["official_count"] = total
        self._available_pkg_updates = {
            u.package: f"{u.old_version} → {u.new_version}"
            for u in (*snap.kanso_updates, *snap.system_updates)
        }
        self._update_updates_tab_badge()
        self._sync_card_update_badges()

        w["official_interactive_box"].set_visible(False)
        self._render_retired_defaults(list(getattr(snap, "retired_defaults", ()) or ()))
        snap_note = "Automatic Btrfs snapshot" if snap.btrfs_safety.ready else "Official Kanso & Arch repositories"
        if snap.error:
            w["official_title"].set_text("Could not check updates")
            w["official_sub"].set_text(snap.error)
            w["apply_official_btn"].set_sensitive(False)
            w["official_disclosure_wrap"].set_visible(False)
            return

        if total == 0:
            w["official_title"].set_text("Your system is up to date")
            w["official_sub"].set_text(snap_note)
            w["apply_official_btn"].set_sensitive(False)
            w["apply_official_btn"].set_label("Up to Date")
            w["official_disclosure_wrap"].set_visible(False)
            return

        parts: list[str] = []
        if snap.kanso_updates:
            parts.append(f"{len(snap.kanso_updates)} Kanso OS")
        if snap.system_updates:
            parts.append(f"{len(snap.system_updates)} System")
        if snap.total_download_bytes and snap.total_download_bytes > 0:
            parts.append(format_bytes(snap.total_download_bytes))
        w["official_title"].set_text(f"{total} update{'s' if total != 1 else ''} available")
        w["official_sub"].set_text(f"{' · '.join(parts)} · {snap_note}")
        w["apply_official_btn"].set_sensitive(True)
        w["apply_official_btn"].set_label(f"Update ({total})")

        if snap.interactive_check and snap.interactive_check.needs_interactive:
            w["official_interactive_lbl"].set_text(snap.interactive_check.summary)
            w["official_interactive_box"].set_visible(True)

        # Always list Kanso OS packages FIRST with a subtle 'Kanso' tag before Arch packages.
        self._clear_box(w["official_list"])
        for pkg in (*snap.kanso_updates, *snap.system_updates):
            row = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
            row.add_css_class("pkg-row")
            name_lbl = Gtk.Label(label=pkg.package, xalign=0)
            name_lbl.add_css_class("pkg-name")
            row.append(name_lbl)
            if pkg.is_kanso:
                k_tag = Gtk.Label(label="Kanso")
                k_tag.add_css_class("kanso-tag")
                row.append(k_tag)
            spacer = Gtk.Box(hexpand=True)
            row.append(spacer)
            ver_lbl = Gtk.Label(label=f"{pkg.old_version} → {pkg.new_version}", xalign=1)
            ver_lbl.add_css_class("pkg-ver")
            row.append(ver_lbl)
            w["official_list"].append(row)

        revealed = w["official_revealer"].get_reveal_child()
        w["official_disclosure_btn"].set_label(f"{'▾ Hide' if revealed else '▸ Show'} {total} packages")
        w["official_disclosure_wrap"].set_visible(True)

    def _sync_aur_row_state(self, pkg_name: str) -> None:
        tid = f"aur:{pkg_name}"
        row_rec = self._aur_rows.get(tid)
        if row_rec is None:
            return
        state = self._active_updates.get(tid)
        if state is None:
            self._stop_inline_progress(row_rec["prog"], hide=True)
            row_rec["upd_btn"].set_visible(True)
            row_rec["upd_btn"].set_sensitive(True)
            return
        row_rec["upd_btn"].set_visible(False)
        if not row_rec["prog"]["box"].get_visible():
            self._start_inline_progress(row_rec["prog"])
        frac = float(state.get("fraction") or 0.0)
        if frac > 0.0:
            self._update_inline_progress(row_rec["prog"], fraction=frac)
        if state.get("status") and row_rec["prog"].get("size_lbl") is not None:
            row_rec["prog"]["size_lbl"].set_text(str(state["status"])[:20])
        if state.get("cancelling"):
            self._mark_inline_progress_cancelling(row_rec["prog"])

    def _update_single_aur_async(self, pkg_name: str) -> None:
        tid = f"aur:{pkg_name}"
        if tid in self._cancel_events:
            return
        cancel_ev = threading.Event()
        self._cancel_events[tid] = cancel_ev
        self._active_updates[tid] = {
            "fraction": 0.0,
            "status": "Starting…",
            "cancelling": False,
            "name": pkg_name,
        }
        self._sync_aur_row_state(pkg_name)
        self.show_toast(f"Updating {pkg_name}…", persist=True)

        def _on_status(msg: str, frac: float | None) -> None:
            def _tick(m: str = msg, f: float | None = frac) -> bool:
                state = self._active_updates.get(tid)
                if state is None:
                    return False
                if f is not None:
                    state["fraction"] = f
                state["status"] = m
                row_rec = self._aur_rows.get(tid)
                if row_rec is not None:
                    self._update_inline_progress(row_rec["prog"], fraction=f)
                    if row_rec["prog"].get("size_lbl") is not None:
                        row_rec["prog"]["size_lbl"].set_text(m[:20])
                self._push_bg_progress_notification(tid)
                return False
            GLib.idle_add(_tick)

        def _done(res: Any) -> None:
            self._cancel_events.pop(tid, None)
            self._active_updates.pop(tid, None)
            self._sync_aur_row_state(pkg_name)
            self.show_toast(res.message)
            self._finish_bg_notification(tid, f"Updated {pkg_name}", res.message)
            self.check_community_aur_async()

        def _err(exc: Exception) -> None:
            self._cancel_events.pop(tid, None)
            self._active_updates.pop(tid, None)
            self._sync_aur_row_state(pkg_name)
            if isinstance(exc, DownloadCancelledError):
                self.show_toast(f"Cancelled updating {pkg_name}")
                self._finish_bg_notification(tid, f"Cancelled updating {pkg_name}")
            else:
                self.show_toast(f"AUR update failed for {pkg_name}: {exc}")
                self._finish_bg_notification(tid, f"Could not update {pkg_name}", str(exc))

        self._run_async(
            lambda: self.backend.apply_single_aur_package(
                pkg_name,
                opt_in=self._aur_opt_in,
                status_cb=_on_status,
                cancel_event=cancel_ev,
            ),
            _done,
            _err,
        )

    def render_community_aur_updates(self, snap: CommunityAurUpdatesSnapshot) -> None:
        w = self.updates_widgets
        for old_rec in self._aur_rows.values():
            self._stop_inline_progress(old_rec["prog"], hide=True)
            self._aur_ver_sg.remove_widget(old_rec["ver_lbl"])
            self._aur_action_sg.remove_widget(old_rec["action_slot"])
        self._aur_rows.clear()
        self._clear_box(w["aur_list"])
        self._available_aur_updates = {
            u.package: f"{u.old_version} → {u.new_version}" for u in snap.aur_updates
        }
        self._sync_card_update_badges()
        if snap.error:
            w["aur_status"].set_text(snap.error)
            w["apply_aur_btn"].set_visible(False)
            w["aur_terminal_btn"].set_visible(False)
            return
        if not snap.opt_in_enabled:
            w["aur_status"].set_text("Disabled.")
            w["apply_aur_btn"].set_visible(False)
            w["aur_terminal_btn"].set_visible(False)
            return
        if snap.total_count == 0:
            w["aur_status"].set_text("All Community AUR packages are up to date.")
            w["apply_aur_btn"].set_visible(False)
            w["aur_terminal_btn"].set_visible(False)
            return
        w["aur_status"].set_text(
            f"{snap.total_count} Community AUR update{'s' if snap.total_count != 1 else ''} available."
        )
        w["apply_aur_btn"].set_label(f"Update AUR ({snap.total_count})")
        w["apply_aur_btn"].set_visible(True)
        w["apply_aur_btn"].set_sensitive(self._aur_opt_in)
        w["aur_terminal_btn"].set_visible(True)
        for pkg in snap.aur_updates:
            tid = f"aur:{pkg.package}"
            row = Gtk.Box(spacing=12, valign=Gtk.Align.CENTER)
            row.add_css_class("upstream-row")
            name_lbl = Gtk.Label(label=pkg.package, xalign=0, hexpand=True)
            name_lbl.add_css_class("pkg-name")
            name_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            row.append(name_lbl)

            ver_lbl = Gtk.Label(label=f"{pkg.old_version} → {pkg.new_version}", xalign=1)
            ver_lbl.add_css_class("pkg-ver")
            self._aur_ver_sg.add_widget(ver_lbl)
            row.append(ver_lbl)

            action_slot = Gtk.Box(spacing=0, valign=Gtk.Align.CENTER, halign=Gtk.Align.END)
            self._aur_action_sg.add_widget(action_slot)

            upd_btn = Gtk.Button(label="Update")
            upd_btn.add_css_class("btn-update")
            upd_btn.set_can_focus(False)
            upd_btn.set_halign(Gtk.Align.END)
            upd_btn.connect("clicked", lambda _b, p=pkg.package: self._update_single_aur_async(p))

            prog = self._make_inline_progress(
                lambda k=tid: self._cancel_download(k),
                bar_width=88,
                show_size_label=True,
                show_pct_label=True,
                spinner_size=13,
            )
            prog["box"].set_halign(Gtk.Align.END)

            action_slot.append(upd_btn)
            action_slot.append(prog["box"])
            row.append(action_slot)

            self._aur_rows[tid] = {
                "row": row,
                "name_lbl": name_lbl,
                "ver_lbl": ver_lbl,
                "action_slot": action_slot,
                "upd_btn": upd_btn,
                "prog": prog,
            }
            self._sync_aur_row_state(pkg.package)
            w["aur_list"].append(row)

    def render_upstream_updates(self, updates: list[UpstreamUpdateEntry]) -> None:
        w = self.updates_widgets
        self._available_upstream_updates = {u.target_id: u for u in updates}
        w["upstream_count"] = len(updates)
        self._update_updates_tab_badge()
        self._sync_card_update_badges()

        # Stop pulsing timers and detach old widgets from SizeGroups before replacing rows.
        for old_rec in self._upstream_rows.values():
            self._stop_inline_progress(old_rec["prog"], hide=True)
            self._upstream_ver_sg.remove_widget(old_rec["ver_lbl"])
            self._upstream_action_sg.remove_widget(old_rec["action_slot"])
        self._upstream_rows.clear()
        self._clear_box(w["upstream_list"])
        w["upstream_card"].set_visible(len(updates) > 0)
        for u in updates:
            hid, sk = u.target_id.split(":", 1)
            row = Gtk.Box(spacing=12, valign=Gtk.Align.CENTER)
            row.add_css_class("upstream-row")

            icon = _make_app_icon(hid, 24)
            icon.set_valign(Gtk.Align.CENTER)
            row.append(icon)

            name_lbl = Gtk.Label(label=u.name, xalign=0, hexpand=True)
            name_lbl.add_css_class("pkg-name")
            name_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            row.append(name_lbl)

            ver_lbl = Gtk.Label(label=f"{u.old_version} → {u.new_version}", xalign=1)
            ver_lbl.add_css_class("pkg-ver")
            self._upstream_ver_sg.add_widget(ver_lbl)
            row.append(ver_lbl)

            action_slot = Gtk.Box(spacing=0, valign=Gtk.Align.CENTER, halign=Gtk.Align.END)
            self._upstream_action_sg.add_widget(action_slot)

            upd_btn = Gtk.Button(label="Update")
            upd_btn.add_css_class("btn-update")
            upd_btn.set_can_focus(False)
            upd_btn.set_halign(Gtk.Align.END)
            upd_btn.connect(
                "clicked",
                lambda _b, h=hid, s=sk, btn=upd_btn: self._update_harness_slot_async(h, s, extra_btn=btn),
            )

            prog = self._make_inline_progress(
                lambda tid=u.target_id: self._cancel_download(tid),
                bar_width=88,
                show_size_label=True,
                show_pct_label=True,
                spinner_size=13,
            )
            prog["box"].set_halign(Gtk.Align.END)

            action_slot.append(upd_btn)
            action_slot.append(prog["box"])
            row.append(action_slot)

            self._upstream_rows[u.target_id] = {
                "row": row,
                "name_lbl": name_lbl,
                "ver_lbl": ver_lbl,
                "action_slot": action_slot,
                "upd_btn": upd_btn,
                "prog": prog,
            }
            self._sync_upstream_row_state(u.target_id)
            w["upstream_list"].append(row)

    def check_upstream_updates_async(self) -> None:
        self._run_async(
            self.backend.check_upstream_updates,
            self.render_upstream_updates,
            lambda _e: None,
        )

    def check_official_updates_async(self) -> None:
        w = self.updates_widgets
        w["official_progress"].set_visible(False)
        w["refresh_btn"].set_sensitive(False)
        w["official_sub"].set_text("Checking for updates…")

        def _fetch() -> tuple[OfficialUpdatesSnapshot, list[dict[str, str]]]:
            return self.backend.check_official_updates(), self.backend.detect_retired_defaults()

        def _done(result: tuple[OfficialUpdatesSnapshot, list[dict[str, str]]]) -> None:
            snap, retired = result
            w["refresh_btn"].set_sensitive(True)
            self.render_official_updates(snap)
            self._render_retired_defaults(retired)

        def _err(exc: Exception) -> None:
            w["refresh_btn"].set_sensitive(True)
            w["official_sub"].set_text(f"Check failed: {exc}")

        self._run_async(_fetch, _done, _err)

    def _apply_official_updates_async(self) -> None:
        w = self.updates_widgets
        cancel_ev = threading.Event()
        self._cancel_events["official_pacman"] = cancel_ev
        self._start_inline_progress(w["official_prog"], "Preparing system updates…")
        w["apply_official_btn"].set_sensitive(False)
        w["refresh_btn"].set_sensitive(False)

        def _on_status(msg: str, frac: float | None) -> None:
            GLib.idle_add(
                lambda m=msg, f=frac: (
                    self._update_inline_progress(w["official_prog"], fraction=f, status_text=m),
                    False,
                )[1]
            )

        def _done(res: Any) -> None:
            self._cancel_events.pop("official_pacman", None)
            self._stop_inline_progress(w["official_prog"], hide=True)
            w["refresh_btn"].set_sensitive(True)
            if not res.ok and res.details.get("needs_interactive"):
                w["apply_official_btn"].set_sensitive(True)
                w["official_interactive_lbl"].set_text(res.message)
                w["official_interactive_box"].set_visible(True)
                self.show_toast("Interactive decision required — click Open in Terminal.")
                return
            self.show_toast(res.message)
            self.check_official_updates_async()

        def _err(exc: Exception) -> None:
            self._cancel_events.pop("official_pacman", None)
            self._stop_inline_progress(w["official_prog"], hide=True)
            w["refresh_btn"].set_sensitive(True)
            w["apply_official_btn"].set_sensitive(True)
            if isinstance(exc, DownloadCancelledError):
                self.show_toast("System update cancelled.")
            else:
                self.show_toast(f"Update failed: {exc}")

        self._run_async(
            lambda: self.backend.apply_official_updates(
                with_snapshot=True,
                status_cb=_on_status,
                cancel_event=cancel_ev,
            ),
            _done,
            _err,
        )

    def check_community_aur_async(self) -> None:
        w = self.updates_widgets
        w["aur_progress"].set_visible(False)
        w["check_aur_btn"].set_sensitive(False)
        w["aur_status"].set_text("Checking Community AUR…")

        def _done(snap: CommunityAurUpdatesSnapshot) -> None:
            w["check_aur_btn"].set_sensitive(True)
            self.render_community_aur_updates(snap)

        def _err(exc: Exception) -> None:
            w["check_aur_btn"].set_sensitive(True)
            w["aur_status"].set_text(f"Check failed: {exc}")
            w["apply_aur_btn"].set_visible(False)

        self._run_async(lambda: self.backend.check_community_aur_updates(opt_in=self._aur_opt_in), _done, _err)

    def _apply_community_aur_async(self) -> None:
        w = self.updates_widgets
        cancel_ev = threading.Event()
        self._cancel_events["community_aur"] = cancel_ev
        self._start_inline_progress(w["aur_prog"], "Starting Community AUR updates…")
        w["apply_aur_btn"].set_sensitive(False)
        w["check_aur_btn"].set_sensitive(False)

        def _on_status(msg: str, frac: float | None) -> None:
            GLib.idle_add(
                lambda m=msg, f=frac: (
                    self._update_inline_progress(w["aur_prog"], fraction=f, status_text=m),
                    False,
                )[1]
            )

        def _done(res: Any) -> None:
            self._cancel_events.pop("community_aur", None)
            self._stop_inline_progress(w["aur_prog"], hide=True)
            w["check_aur_btn"].set_sensitive(True)
            w["apply_aur_btn"].set_sensitive(self._aur_opt_in)
            if not res.ok and res.details.get("needs_interactive"):
                w["aur_terminal_btn"].set_visible(True)
                self.show_toast("Interactive AUR review required — click Open in Terminal.")
                return
            self.show_toast(res.message)
            self.check_community_aur_async()

        def _err(exc: Exception) -> None:
            self._cancel_events.pop("community_aur", None)
            self._stop_inline_progress(w["aur_prog"], hide=True)
            w["check_aur_btn"].set_sensitive(True)
            w["apply_aur_btn"].set_sensitive(self._aur_opt_in)
            if isinstance(exc, DownloadCancelledError):
                self.show_toast("Community AUR update cancelled.")
            else:
                self.show_toast(f"AUR update failed: {exc}")

        self._run_async(
            lambda: self.backend.apply_community_aur_updates(
                opt_in=self._aur_opt_in,
                status_cb=_on_status,
                cancel_event=cancel_ev,
            ),
            _done,
            _err,
        )


class KansoStoreApp(Gtk.Application):
    """Single-instance GTK4 Application for org.kanso_os.Store with --install & --remove deep-links."""

    def __init__(
        self,
        *,
        initial_view: str = "apps",
        auto_install_id: str | None = None,
        auto_remove_id: str | None = None,
        backend: KansoStoreBackend | None = None,
    ) -> None:
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE,
        )
        self._initial_view = initial_view
        self._auto_install_id = auto_install_id
        self._auto_remove_id = auto_remove_id
        self._backend = backend
        self.window: KansoStoreWindow | None = None

    def do_activate(self) -> None:
        if self.window is None:
            gtk_settings = Gtk.Settings.get_default()
            if gtk_settings is not None:
                gtk_settings.set_property("gtk-hint-font-metrics", True)
            self.window = KansoStoreWindow(
                application=self,
                backend=self._backend,
                initial_view=self._initial_view,
                auto_install_id=self._auto_install_id,
                auto_remove_id=self._auto_remove_id,
            )
            self._auto_install_id = None
            self._auto_remove_id = None
        self.window.resume_from_background()

    def do_command_line(self, command_line: Gio.ApplicationCommandLine) -> int:
        argv = list(command_line.get_arguments())[1:]
        args = parse_args(argv)
        if self.window is None:
            self._initial_view = args.view
            self._auto_install_id = args.install
            self._auto_remove_id = args.remove
            self.activate()
        else:
            if args.install:
                self.window.open_and_install(args.install, view_key=args.view)
            elif args.remove:
                self.window.open_and_remove(args.remove, view_key=args.view)
            else:
                self.window.switch_view(args.view)
                self.window.resume_from_background()
        return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Kanso Store — standalone GTK4 software & local AI model store.")
    parser.add_argument(
        "--view",
        choices=(*VIEW_ORDER, "harnesses"),
        default="apps",
        help="Initial view to display (apps, models, updates).",
    )
    parser.add_argument(
        "--install",
        metavar="ID",
        default=None,
        help="Deep-link: open Store and immediately start installing/downloading this catalog ID.",
    )
    parser.add_argument(
        "--remove",
        metavar="ID",
        default=None,
        help="Deep-link: open Store and immediately start removing this catalog ID.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    app = KansoStoreApp(
        initial_view=args.view,
        auto_install_id=args.install,
        auto_remove_id=args.remove,
    )
    cli_args = ["kanso-store", "--view", args.view]
    if args.install:
        cli_args.extend(["--install", args.install])
    if args.remove:
        cli_args.extend(["--remove", args.remove])
    return int(app.run(cli_args))


if __name__ == "__main__":
    raise SystemExit(main())
