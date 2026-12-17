#!/usr/bin/env python3
"""Kanso Welcome (org.kanso_os.Welcome) — first-run onboarding for Kanso OS.

Standalone GTK4 app (like Kanso Store), never a Settings page. Five tight
steps change real live desktop state through the shared Backend adapters:
keyboard layout + display scale (guarded preview), live theme/appearance/bar
customisation, an interactive keycap playground over the real bindings, and
honest opt-in power-ups. Finishing, skipping, or closing clears
``~/.local/state/kanso/onboarding-pending`` (except ``--preview``); manual
launches always open.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
try:
    import kanso_paths as _kanso_paths

    REPO_ROOT = _kanso_paths.share_root()
except Exception:
    REPO_ROOT = SCRIPTS_DIR.parent

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

import welcome_backend as wb  # noqa: E402
from theme_preview import palette_strip, wallpaper_thumb  # noqa: E402

APP_ID = "org.kanso_os.Welcome"
APP_TITLE = "Welcome to Kanso OS"
PRACTICE_TARGETS = {
    "launcher": "org.kanso_os.AppLauncher",
    "settings": "org.kanso_os.Settings",
    "terminal": "kitty",
    "shortcuts": "org.kanso_os.CommandPalette",
}
PRACTICE_PRAISE = ("Nice!", "Well done!", "Good job!", "You got it!", "All five done!")
PRACTICE_TITLE = "Feel the keys — Welcome to Kanso OS"
STATE_DIR = Path.home() / ".local" / "state" / "kanso"
PALETTE_PATH = STATE_DIR / "gtk-apps-theme.json"
FALLBACK_DARK = {"bg": "#102529", "surface": "#1b3e40", "elevated": "#2a5b57", "fg": "#e0f5e9",
                 "fg-muted": "#aad0bf", "primary": "#77dfbf", "red": "#ff9480", "yellow": "#edc873",
                 "green": "#7adea2", "blue": "#83baf2"}
FALLBACK_LIGHT = {"bg": "#f0f2e6", "surface": "#ffffff", "elevated": "#e3f0e8", "fg": "#173e37",
                  "fg-muted": "#3d5f54", "primary": "#176f63", "red": "#ad4e45", "yellow": "#9a7423",
                  "green": "#2d8156", "blue": "#2d64b6"}


def load_welcome_palette() -> dict[str, str]:
    from gtk_menu import load_palette

    palette = load_palette(PALETTE_PATH)
    mode = "light" if palette.get("mode") == "light" or _read_mode() == "light" else "dark"
    fallback = FALLBACK_LIGHT if mode == "light" else FALLBACK_DARK
    merged = dict(fallback)
    for key, value in palette.items():
        if isinstance(value, str) and value.startswith("#"):
            merged[key] = value
    merged["mode"] = mode
    return merged


def _read_mode() -> str:
    try:
        value = (STATE_DIR / "appearance-mode").read_text().strip()
        return value if value in {"dark", "light"} else "dark"
    except OSError:
        return "dark"


def _rgba(hex_color: str, alpha: float) -> str:
    h = (hex_color or "#000000").lstrip("#")
    if len(h) < 6:
        return f"rgba(0,0,0,{alpha})"
    try:
        r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        return f"rgba(0,0,0,{alpha})"
    return f"rgba({r},{g},{b},{alpha})"


def _luminance(hex_color: str) -> float:
    h = (hex_color or "#000000").lstrip("#")
    if len(h) < 6:
        return 0.0
    try:
        rgb = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    except ValueError:
        return 0.0
    rgb = [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in rgb]
    return sum(x * w for x, w in zip(rgb, (0.2126, 0.7152, 0.0722)))


def _ink_on(hex_color: str, dark: str = "#ffffff", light: str = "#10231f") -> str:
    return dark if _luminance(hex_color) < 0.35 else light


def build_css(p: dict[str, str]) -> str:
    light = _luminance(p["bg"]) > 0.35
    hair = _rgba("#000000", 0.09) if light else _rgba("#ffffff", 0.09)
    card = _rgba(p["surface"], 0.86 if light else 0.78)
    card_hi = _rgba(p["elevated"], 0.92 if light else 0.60)
    seg = _rgba("#000000", 0.05) if light else _rgba("#ffffff", 0.06)
    on_primary = _ink_on(p["primary"])
    muted = p["fg-muted"]
    return f"""
window.kanso-welcome {{ background-color: {_rgba(p['bg'], 0.97)}; color: {p['fg']}; }}
.welcome-header {{ padding: 10px 18px; border-bottom: 1px solid {hair}; min-height: 44px; }}
.welcome-brand {{ font-size: 14px; font-weight: 700; color: {p['fg']}; }}
button.step-pill {{ background: transparent; border: none; box-shadow: none; border-radius: 999px;
  padding: 5px 12px; min-height: 26px; font-size: 12.5px; font-weight: 600; color: {muted}; }}
button.step-pill:hover {{ color: {p['fg']}; }}
button.step-pill.step-current {{ background-color: {p['primary']}; color: {on_primary}; }}
button.step-pill.step-done {{ color: {p['fg']}; }}
button.step-pill.step-locked, button.step-pill:disabled {{ color: {_rgba(p['fg-muted'], 0.55)}; opacity: 1.0; }}
.step-dot {{ min-width: 8px; min-height: 8px; border-radius: 999px; background-color: {_rgba(p['primary'], 0.35)}; }}
.step-dot.on {{ background-color: {p['primary']}; }}
.welcome-footer {{ padding: 12px 20px; border-top: 1px solid {hair}; min-height: 48px; }}
.welcome-page {{ padding: 14px 40px 12px 40px; }}
.hero-tile {{ background-color: {_rgba(p['surface'], 0.78)}; border: 1px solid {_rgba(p['primary'], 0.28)};
  border-radius: 28px; padding: 26px 30px; }}
.hero-title {{ font-size: 34px; font-weight: 800; letter-spacing: -0.03em; color: {p['fg']}; }}
.hero-tagline {{ font-size: 15.5px; color: {muted}; }}
.version-pill {{ background-color: {_rgba(p['primary'], 0.16)}; color: {p['fg']}; border-radius: 999px;
  padding: 3px 12px; font-size: 12px; font-weight: 700; letter-spacing: 0.02em; }}
window.kanso-welcome label {{ line-height: 1.3; padding-top: 1px; padding-bottom: 1px; }}
.page-title, .page-subtitle, .theme-name, .card-title {{ padding: 2px 0; }}
.page-title {{ font-size: 21px; font-weight: 800; letter-spacing: -0.02em; color: {p['fg']}; }}
.page-subtitle {{ font-size: 13.5px; color: {muted}; }}
.section-label {{ font-size: 12px; font-weight: 700; letter-spacing: 0.06em; color: {muted}; margin-bottom: 6px; }}
.card {{ background-color: {card}; border: 1px solid {hair}; border-radius: 16px; padding: 13px 16px; }}
.card:hover {{ background-color: {card_hi}; }}
.key-card {{ background-color: {card}; border: 1px solid {hair}; border-radius: 14px; padding: 9px 14px; }}
.key-card:hover {{ background-color: {card_hi}; }}
.card-title {{ font-size: 14.5px; font-weight: 700; color: {p['fg']}; }}
.card-detail {{ font-size: 12.5px; color: {muted}; }}
button.primary {{ background-image: none; background-color: {p['primary']}; color: {on_primary}; border: none; border-radius: 12px;
  padding: 8px 20px; font-size: 14.5px; font-weight: 700; box-shadow: none; min-height: 32px; }}
button.primary:disabled {{ background-color: {_rgba(p['fg'], 0.06)}; color: {_rgba(p['fg-muted'], 0.42)}; }}
button.primary:hover:not(:disabled) {{ background-color: {_rgba(p['primary'], 0.88)}; }}
button.accent-soft {{ background-image: none; background-color: {_rgba(p['primary'], 0.16)}; color: {p['fg']};
  border: 1px solid {_rgba(p['primary'], 0.45)}; border-radius: 12px;
  padding: 8px 20px; font-size: 14px; font-weight: 700; box-shadow: none; min-height: 32px; }}
button.accent-soft:hover {{ background-color: {_rgba(p['primary'], 0.24)}; border-color: {p['primary']}; }}
button.ghost {{ background: transparent; border: none; box-shadow: none; color: {muted};
  border-radius: 10px; padding: 7px 12px; font-size: 13px; font-weight: 600; }}
button.ghost:hover {{ color: {p['fg']}; background-color: {seg}; }}
button.soft {{ background-image: none; background-color: {seg}; border: 1px solid {hair}; color: {p['fg']}; border-radius: 10px;
  padding: 6px 14px; font-size: 13px; font-weight: 600; box-shadow: none; }}
button.soft:hover {{ background-color: {_rgba(p['elevated'], 0.7)}; }}
entry.welcome-entry {{ background-color: {_rgba(p['surface'], 0.85)}; color: {p['fg']};
  border: 1px solid {_rgba('#000000', 0.20) if light else _rgba('#ffffff', 0.24)}; border-radius: 12px; padding: 8px 14px; font-size: 14px; min-height: 34px; }}
entry.welcome-entry:focus-within {{ border-color: {p['primary']}; }}
entry.welcome-entry.verified {{ border-color: {p['green']}; }}
button.seg {{ background: transparent; border: none; box-shadow: none; color: {muted}; border-radius: 9px;
  padding: 5px 14px; font-size: 13px; font-weight: 600; min-height: 28px; }}
button.seg:hover {{ color: {p['fg']}; }}
button.seg.seg-active {{ background-color: {p['primary']}; color: {on_primary}; }}
.seg-bar {{ background-color: {seg}; border: 1px solid {hair}; border-radius: 12px; padding: 3px; }}
button.layout-chip {{ background-image: none; background-color: {seg}; border: 1px solid {hair}; color: {p['fg']}; border-radius: 999px;
  padding: 5px 13px; font-size: 12.5px; font-weight: 600; box-shadow: none; }}
button.layout-chip:hover {{ border-color: {_rgba(p['primary'], 0.6)}; }}
button.layout-chip.chip-active {{ background-color: {_rgba(p['primary'], 0.22)}; border-color: {p['primary']}; }}
button.theme-card {{ background-image: none; background-color: {card}; border: 2px solid transparent; border-radius: 16px;
  padding: 7px; box-shadow: none; }}
button.theme-card:hover {{ background-color: {card_hi}; }}
button.theme-card.theme-active {{ border-color: {p['primary']}; }}
.theme-name {{ font-size: 13.5px; font-weight: 700; color: {p['fg']}; }}
.swatch {{ min-width: 22px; min-height: 14px; border-radius: 5px; border: 1px solid {hair}; }}
window.kanso-welcome label.keycap {{ background-color: {_rgba(p['elevated'], 0.95)}; color: {p['fg']}; border: 1px solid {hair};
  border-bottom: 3px solid {_rgba("#000000", 0.28) if light else _rgba("#ffffff", 0.22)};
  border-radius: 9px; padding: 6px 12px; font-size: 13.5px; line-height: 1.55; font-weight: 700; min-height: 22px; min-width: 30px; }}
.keycap-wrap.hit .keycap {{ background-color: {p['primary']}; color: {on_primary}; border-color: {p['primary']}; }}
.keycap-wrap.done .keycap {{ border-color: {_rgba(p['green'], 0.7)}; }}
.tried-check {{ color: {p['green']}; font-weight: 800; font-size: 15px; }}
.offline-chip {{ background-image: none; background-color: {_rgba(p['yellow'], 0.16)}; color: {p['fg']}; border: 1px solid {_rgba(p['yellow'], 0.4)};
  border-radius: 999px; padding: 7px 16px; font-size: 13px; font-weight: 600; box-shadow: none; }}
.guard-banner {{ background-color: {_rgba(p['elevated'], 0.97)}; border: 1px solid {_rgba(p['primary'], 0.5)};
  border-radius: 14px; padding: 10px 16px; }}
.notice-pill {{ background-color: {_rgba(p['elevated'], 0.97)}; border: 1px solid {hair}; border-radius: 999px;
  padding: 6px 16px; font-size: 12.5px; font-weight: 600; color: {p['fg']}; }}
.notice-pill.error {{ color: {p['red']}; border-color: {_rgba(p['red'], 0.5)}; }}
.summary-value {{ font-size: 13px; font-weight: 600; color: {p['fg']}; }}
.practice-status {{ min-width: 24px; color: {muted}; }}
.practice-status.tried-check {{ color: {p['green']}; }}
window.kanso-welcome flowbox, window.kanso-welcome flowboxchild {{ background: transparent; padding: 0; border: none; outline: none; }}
window.kanso-welcome flowboxchild:focus-visible {{ outline: 2px solid {p['primary']}; outline-offset: 2px; }}
window.kanso-welcome scrolledwindow > undershoot {{ background: none; border: none; box-shadow: none; }}
window.kanso-welcome scrolledwindow:focus-visible {{ outline: 2px solid {p['primary']}; outline-offset: -2px; }}
"""


def _resolve_svg_asset(rel_candidates: tuple[str, ...]) -> Path | None:
    for root in (REPO_ROOT, SCRIPTS_DIR.parent, Path("/usr/share/kanso")):
        for rel in rel_candidates:
            candidate = root / rel
            if candidate.is_file():
                return candidate
    return None


def _resolve_brand_svg() -> Path | None:
    return _resolve_svg_asset((
        "assets/brand/kanso-logo-symbolic.svg",
        "brand/kanso-logo-symbolic.svg",
        "assets/shell/icons/kanso-kanso-symbolic.svg",
        "shell/icons/kanso-kanso-symbolic.svg",
    ))


def _tinted_svg_icon(path: Path | None, size: int, color: str, fallback_icon: str) -> Gtk.Image:
    if path is not None and hasattr(Gtk, "Svg"):
        try:
            raw = path.read_text(encoding="utf-8").replace("currentColor", color)
            img = Gtk.Image.new_from_paintable(Gtk.Svg.new_from_bytes(GLib.Bytes.new(raw.encode("utf-8"))))
            img.set_pixel_size(size)
            return img
        except Exception:
            pass
    if path is not None:
        img = Gtk.Image.new_from_file(str(path))
        img.set_pixel_size(size)
        return img
    img = Gtk.Image.new_from_icon_name(fallback_icon)
    img.set_pixel_size(size)
    return img


def _brand_icon(size: int, color: str) -> Gtk.Image:
    return _tinted_svg_icon(_resolve_brand_svg(), size, color, "kanso-kanso-symbolic")


def _shell_svg_icon(name: str, size: int, color: str, fallback_icon: str) -> Gtk.Image:
    path = _resolve_svg_asset((
        f"assets/shell/icons/{name}",
        f"shell/icons/{name}",
    ))
    return _tinted_svg_icon(path, size, color, fallback_icon)


def _replace_box_child(box: Gtk.Box, child: Gtk.Widget) -> None:
    while (existing := box.get_first_child()) is not None:
        box.remove(existing)
    box.append(child)


def _wire_flowbox_activation(flow: Gtk.FlowBox, buttons: list[Gtk.Button]) -> None:
    """Make each FlowBox child the single keyboard stop for its button.

    GtkFlowBoxChild is the focusable unit in a FlowBox; leaving the wrapped
    button focusable too doubles every Tab stop (the wrapper stop showed no
    indicator, Space on it did nothing, and Enter fell through to the
    window's default button). The buttons keep working for pointer clicks;
    keyboard activation now arrives through the wrapper's ``activate``
    signal instead, with the wrapper's visible focus outline around the
    chip/card.
    """
    for index, button in enumerate(buttons):
        child = flow.get_child_at_index(index)
        if child is None:
            continue
        button.set_can_focus(False)
        child.connect("activate", lambda _w, b=button: b.activate())


def _window_overflows(win_w: int, win_h: int, geo_w: int, geo_h: int) -> bool:
    """True when the window no longer fits the (newly scaled) logical screen.

    At a larger scale the logical screen shrinks — e.g. 133.33% on a 1024x768
    display leaves a 768x576 logical area, smaller than this window — which
    would push the guard banner and footer off-screen exactly while the
    user must decide whether to keep the size.
    """
    return win_w > geo_w or win_h > geo_h


def _logical_screen_size(physical_w: float, physical_h: float, scale: float) -> tuple[int, int]:
    """Logical screen size at a scale, from the backend's physical size.

    Computed from the preview itself rather than the Gdk monitor model,
    which can still report the pre-scale geometry when the guard starts.
    """
    if scale and float(scale) > 0:
        return round(float(physical_w) / float(scale)), round(float(physical_h) / float(scale))
    return round(float(physical_w)), round(float(physical_h))


class WelcomeWindow(Gtk.ApplicationWindow):
    def __init__(self, app, *, initial_step: int = 1, preview: bool = False, backend=None):
        super().__init__(application=app, title=APP_TITLE)
        gtk_settings = Gtk.Settings.get_default()
        if gtk_settings is not None:
            gtk_settings.set_property("gtk-hint-font-metrics", True)
        self.add_css_class("kanso-welcome")
        self.set_default_size(860, 620)
        self.set_size_request(720, 400)  # Keep the footer above the fold at 1024×768 with scaling.
        self.preview = preview
        self.backend = backend or self._make_backend()
        self.state = wb.OnboardingState(step=min(max(1, initial_step), 5))
        for s in range(1, initial_step + 1):
            self.state.visited.add(s)
        self.palette = load_welcome_palette()
        self.executor = ThreadPoolExecutor(max_workers=3, thread_name_prefix="kanso-welcome")
        self.theme_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="kanso-welcome-theme")
        self.coordinator = wb.ThemeSwitchCoordinator()
        self.animations = True
        self._finished = False
        self._css_provider: Gtk.CssProvider | None = None
        self._palette_monitor = None
        self._notice_timeout: int | None = None
        self._practice_return_timeout: int | None = None
        self._guard_preview: dict | None = None
        self._guard_deadline = 0.0
        self._guard_tick: int | None = None
        self._guard_maximized = False
        self._current_theme = ""
        self._pending_theme = ""
        self._pending_theme_name = ""
        self._current_mode = _read_mode()
        self._current_auto = False
        self._current_bar_position = "top"
        self._bar_position_busy = False
        self._current_layout = ""
        self._primary_monitor: dict | None = None
        self._monitors: list[dict] = []
        self._network: dict | None = None
        self._powerups_loaded = False
        self._powerups_ready = False
        self._syncing_controls = False
        self._syncing_companion = False
        self._scale_busy = False
        self._mapped_once = False
        self._motion_bindings: list[Any] = []
        self._theme_galleries: dict[str, list[wb.ThemeCard]] = {}
        self._essentials: list = []

        self._apply_css()
        self._build()
        self._watch_palette()
        self.connect("close-request", self._on_close_request)
        self.connect("map", lambda *_: GLib.idle_add(self._on_first_map))
        self._load_initial_async()
        if self.state.step == 5:
            self._load_powerups_async()

    @staticmethod
    def _make_backend():
        from settings_backend import Backend

        return Backend()

    # -- async plumbing ---------------------------------------------------
    def run_async(self, fn: Callable[[], Any], done: Callable[[Any], None] | None = None,
                  error: Callable[[Exception], None] | None = None, executor=None):
        def work():
            try:
                result = fn()
            except Exception as exc:  # noqa: BLE001 - surfaced to the user as a notice
                GLib.idle_add(lambda e=exc: (error(e) if error else self.show_notice(str(e), error=True), False)[1])
            else:
                if done:
                    GLib.idle_add(lambda r=result: (done(r), False)[1])
        (executor or self.executor).submit(work)

    def show_notice(self, text: str, *, error: bool = False) -> None:
        if not text:
            return
        self.notice_label.set_margin_bottom(152 if self._guard_preview else 84)
        self.notice_label.set_text(text)
        self.notice_label.set_visible(True)
        self.notice_label.set_css_classes(["notice-pill", "error"] if error else ["notice-pill"])
        if self._notice_timeout:
            GLib.source_remove(self._notice_timeout)
        self._notice_timeout = GLib.timeout_add_seconds(5, self._hide_notice)

    def _hide_notice(self) -> bool:
        self.notice_label.set_visible(False)
        self._notice_timeout = None
        return GLib.SOURCE_REMOVE

    # -- palette / glass / motion ----------------------------------------
    def _apply_css(self) -> None:
        if self._css_provider is None:
            self._css_provider = Gtk.CssProvider()
            display = Gdk.Display.get_default()
            if display is not None:
                Gtk.StyleContext.add_provider_for_display(display, self._css_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self._css_provider.load_from_string(build_css(self.palette))

    def _watch_palette(self) -> None:
        try:
            monitor = Gio.File.new_for_path(str(PALETTE_PATH.parent)).monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, None)
            monitor.connect("changed", self._on_palette_changed)
            self._palette_monitor = monitor
        except Exception:
            self._palette_monitor = None

    def _on_palette_changed(self, _m, file, other, event) -> None:
        if event not in (Gio.FileMonitorEvent.CHANGES_DONE_HINT, Gio.FileMonitorEvent.CREATED,
                         Gio.FileMonitorEvent.MOVED_IN, Gio.FileMonitorEvent.RENAMED):
            return
        target = other if event == Gio.FileMonitorEvent.RENAMED else file
        if target is None or target.get_basename() != PALETTE_PATH.name:
            return
        new = load_welcome_palette()
        if new == self.palette:
            return
        mode_changed = new.get("mode") in {"dark", "light"} and new.get("mode") != self._current_mode
        self.palette = new
        if mode_changed:
            self._current_mode = new["mode"]
            if not self._current_auto:
                self._set_segment(self._mode_buttons, self._current_mode, silent=True)
            self._populate_themes()
        self._apply_css()
        self._refresh_dynamic()
        self._show_step(self.state.step, animate=False)

    def _refresh_dynamic(self) -> None:
        try:
            _replace_box_child(self.brand_icon, _brand_icon(22, self.palette["fg"]))
            _replace_box_child(self.hero_icon, _brand_icon(64, self.palette["primary"]))
            if self._powerups_ready:
                self._populate_powerups()
        except Exception:
            pass

    def _on_first_map(self) -> bool:
        if self._mapped_once:
            return False
        self._mapped_once = True
        try:
            from native_material_client import attach

            attach(self, radius=28, follow_session=True)
        except Exception:
            pass
        try:
            from shell_motion import watch_animations

            def _set(enabled):
                self.animations = bool(enabled)

            self._motion_bindings.append(watch_animations(self, _set))
        except Exception:
            pass
        self.present()
        return False

    # -- construction ------------------------------------------------------
    def _build(self) -> None:
        hidden = Gtk.Box()
        hidden.set_visible(False)
        self.set_titlebar(hidden)
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        overlay = Gtk.Overlay(child=root)
        self.set_child(overlay)

        handle = Gtk.WindowHandle()
        handle.set_child(self._build_header())
        root.append(handle)

        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        try:
            from shell_motion import bind_transition

            self._motion_bindings.append(bind_transition(self.stack, "page_change"))
        except Exception:
            self.stack.set_transition_duration(155)
        self.stack.set_vexpand(True)
        for builder in (self._build_step1, self._build_step2, self._build_step3, self._build_step4, self._build_step5):
            page, name = builder()
            scroller = Gtk.ScrolledWindow(propagate_natural_width=False, propagate_natural_height=False)
            scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
            scroller.set_child(page)
            try:
                from shell_motion import attach_smooth_scroll

                attach_smooth_scroll(scroller)
            except Exception:
                pass
            self.stack.add_named(scroller, name)
        root.append(self.stack)

        guard = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_UP)
        try:
            from shell_motion import bind_transition

            self._motion_bindings.append(bind_transition(guard, "content_change"))
        except Exception:
            guard.set_transition_duration(145)
        guard.set_reveal_child(False)
        guard.set_child(self._build_guard_banner())
        guard.set_halign(Gtk.Align.CENTER)
        guard.set_valign(Gtk.Align.END)
        guard.set_margin_bottom(84)
        guard.set_margin_start(24)
        guard.set_margin_end(24)
        overlay.add_overlay(guard)
        self.guard_revealer = guard

        self.notice_label = Gtk.Label(
            visible=False, halign=Gtk.Align.CENTER, valign=Gtk.Align.END,
            margin_bottom=84, wrap=True, max_width_chars=60, can_target=False,
        )
        overlay.add_overlay(self.notice_label)

        root.append(self._build_footer())
        self._install_keys()

    def _build_header(self) -> Gtk.Widget:
        bar = Gtk.CenterBox()
        bar.add_css_class("welcome-header")
        left = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        self.brand_icon = Gtk.Box()
        self.brand_icon.append(_brand_icon(22, self.palette["fg"]))
        title = Gtk.Label(label="Kanso OS")
        title.add_css_class("welcome-brand")
        left.append(self.brand_icon)
        left.append(title)
        bar.set_start_widget(left)

        steps = Gtk.Box(spacing=2, valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER)
        self.step_buttons: dict[int, Gtk.Button] = {}
        for number, label in enumerate(wb.STEP_TITLES, start=1):
            btn = Gtk.Button(label=label)
            btn.add_css_class("step-pill")
            btn.set_can_focus(False)
            btn.connect("clicked", lambda _b, n=number: self._goto_step(n))
            steps.append(btn)
            self.step_buttons[number] = btn
        bar.set_center_widget(steps)
        spacer = Gtk.Label(label="")
        spacer.set_size_request(90, 1)
        bar.set_end_widget(spacer)
        return bar

    def _build_footer(self) -> Gtk.Widget:
        bar = Gtk.Box(spacing=10, valign=Gtk.Align.CENTER)
        bar.add_css_class("welcome-footer")
        self.skip_button = Gtk.Button(label="Skip for now")
        self.skip_button.add_css_class("ghost")
        self.skip_button.connect("clicked", lambda _b: self._finish_and_close())
        bar.append(self.skip_button)
        bar.append(Gtk.Box(hexpand=True))
        self.back_button = Gtk.Button(label="Back")
        self.back_button.add_css_class("soft")
        self.back_button.connect("clicked", lambda _b: self._step_back())
        bar.append(self.back_button)
        self.next_button = Gtk.Button(label="Get Started")
        self.next_button.add_css_class("primary")
        self.next_button.connect("clicked", lambda _b: self._step_next())
        bar.append(self.next_button)
        return bar

    def _page(self, title: str, subtitle: str = "") -> tuple[Gtk.Box, Gtk.Box]:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        page.add_css_class("welcome-page")
        heading = Gtk.Label(label=title, xalign=0, wrap=True)
        heading.add_css_class("page-title")
        page.append(heading)
        if subtitle:
            sub = Gtk.Label(label=subtitle, xalign=0, wrap=True)
            sub.add_css_class("page-subtitle")
            page.append(sub)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, vexpand=True)
        page.append(body)
        return page, body

    # -- step 1 --------------------------------------------------------------
    def _build_step1(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, valign=Gtk.Align.CENTER)
        page.add_css_class("welcome-page")
        page.append(Gtk.Box(vexpand=True))
        tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, halign=Gtk.Align.CENTER)
        tile.add_css_class("hero-tile")
        self.hero_icon = Gtk.Box(halign=Gtk.Align.CENTER)
        self.hero_icon.append(_brand_icon(64, self.palette["primary"]))
        tile.append(self.hero_icon)
        title = Gtk.Label(label="Welcome to Kanso OS", halign=Gtk.Align.CENTER)
        title.add_css_class("hero-title")
        tile.append(title)
        pill_row = Gtk.Box(halign=Gtk.Align.CENTER)
        pill = Gtk.Label(label=wb.display_version(REPO_ROOT))
        pill.add_css_class("version-pill")
        pill_row.append(pill)
        tile.append(pill_row)
        tagline = Gtk.Label(label="A calm, fast desktop that gets out of your way.", halign=Gtk.Align.CENTER)
        tagline.add_css_class("hero-tagline")
        tile.append(tagline)
        page.append(tile)

        self.offline_row = Gtk.Box(halign=Gtk.Align.CENTER)
        self.offline_button = Gtk.Button(label="Offline — connect Wi-Fi in the next step")
        self.offline_button.add_css_class("offline-chip")
        self.offline_button.connect("clicked", lambda _b: self._goto_step(2, force=True))
        self.offline_row.append(self.offline_button)
        self.offline_row.set_visible(False)
        page.append(self.offline_row)
        page.append(Gtk.Box(vexpand=True))
        return page, "arrival"

    # -- step 2 --------------------------------------------------------------
    def _build_step2(self):
        page, body = self._page("The essentials", "Keyboard, screen size, and Wi-Fi — set once, then they just work.")
        # Keyboard
        kb_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        kb_card.add_css_class("card")
        self.layout_title = Gtk.Label(label="Keyboard layout")
        self.layout_title.add_css_class("card-title")
        kb_head = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        kb_head.append(self.layout_title)
        kb_head.append(Gtk.Box(hexpand=True))
        self.layout_button = Gtk.Button()
        self.layout_button.add_css_class("soft")
        self.layout_button.set_label("…")
        kb_head.append(self.layout_button)
        kb_card.append(kb_head)
        self.layout_display_label = Gtk.Label(label="", xalign=0, wrap=True)
        self.layout_display_label.add_css_class("card-detail")
        kb_card.append(self.layout_display_label)
        self.layout_chips_box = Gtk.FlowBox()
        self.layout_chips_box.set_selection_mode(Gtk.SelectionMode.NONE)
        self.layout_chips_box.set_row_spacing(6)
        self.layout_chips_box.set_column_spacing(6)
        self.layout_chips_box.set_max_children_per_line(12)
        self.layout_chips_box.set_min_children_per_line(3)
        kb_card.append(self.layout_chips_box)
        self.test_entry = Gtk.Entry()
        self.test_entry.add_css_class("welcome-entry")
        self.test_entry.set_placeholder_text("Type here to verify your layout — try @, z/y, €")
        self.test_entry.connect("changed", self._on_test_changed)
        kb_card.append(self.test_entry)
        self.test_status = Gtk.Label(label="", xalign=0)
        self.test_status.add_css_class("card-detail")
        kb_card.append(self.test_status)
        body.append(kb_card)
        self._build_layout_popover()

        # Display scale
        disp_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        disp_card.add_css_class("card")
        self.display_title = Gtk.Label(label="Display scale", xalign=0)
        self.display_title.add_css_class("card-title")
        disp_card.append(self.display_title)
        self.display_detail = Gtk.Label(label="Detecting display…", xalign=0, wrap=True)
        self.display_detail.add_css_class("card-detail")
        disp_card.append(self.display_detail)
        self.scale_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        disp_card.append(self.scale_box)
        body.append(disp_card)

        # Wi-Fi (revealed only when offline with a Wi-Fi radio)
        self.wifi_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.wifi_card.add_css_class("card")
        self.wifi_card.set_visible(False)
        wifi_title = Gtk.Label(label="Wi-Fi", xalign=0)
        wifi_title.add_css_class("card-title")
        self.wifi_card.append(wifi_title)
        self.wifi_detail = Gtk.Label(label="", xalign=0, wrap=True)
        self.wifi_detail.add_css_class("card-detail")
        self.wifi_card.append(self.wifi_detail)
        self.wifi_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.wifi_card.append(self.wifi_list)
        wifi_pw = Gtk.Box(spacing=8)
        self.wifi_password = Gtk.Entry()
        self.wifi_password.add_css_class("welcome-entry")
        self.wifi_password.set_visibility(False)
        self.wifi_password.set_placeholder_text("Wi-Fi password")
        self.wifi_password.set_hexpand(True)
        self.wifi_password.set_visible(False)
        self.wifi_password.connect("activate", self._on_wifi_connect)
        wifi_pw.append(self.wifi_password)
        self.wifi_connect_button = Gtk.Button(label="Connect")
        self.wifi_connect_button.add_css_class("primary")
        self.wifi_connect_button.set_visible(False)
        self.wifi_connect_button.connect("clicked", self._on_wifi_connect)
        wifi_pw.append(self.wifi_connect_button)
        self.wifi_card.append(wifi_pw)
        self._wifi_selected: dict | None = None
        body.append(self.wifi_card)
        return page, "essentials"

    def _build_layout_popover(self) -> None:
        pop = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_size_request(300, 320)
        search = Gtk.SearchEntry()
        search.set_placeholder_text("Search layouts…")
        box.append(search)
        scroll = Gtk.ScrolledWindow(propagate_natural_height=False)
        scroll.set_min_content_height(240)
        listbox = Gtk.ListBox()
        listbox.add_css_class("navigation-sidebar")
        scroll.set_child(listbox)
        box.append(scroll)
        pop.set_child(box)
        pop.set_parent(self.layout_button)
        self.layout_popover = pop
        self.layout_search = search
        self.layout_listbox = listbox
        self._all_layouts: list[tuple[str, str]] = []
        self.layout_button.connect("clicked", lambda _b: self._populate_layout_list())
        search.connect("search-changed", lambda _e: self._filter_layouts(search.get_text()))
        listbox.connect("row-activated", self._on_layout_row_activated)

    def _build_layout_rows(self) -> None:
        for row in list(self.layout_listbox):
            self.layout_listbox.remove(row)
        for code, name in self._all_layouts:
            row = Gtk.ListBoxRow()
            label = Gtk.Label(label=f"{name}  ·  {code}", xalign=0)
            label.set_margin_start(8)
            label.set_margin_top(5)
            label.set_margin_bottom(5)
            row.set_child(label)
            row._layout_code = code  # type: ignore[attr-defined]
            self.layout_listbox.append(row)

    def _populate_layout_list(self) -> None:
        if self._all_layouts:
            if self.layout_listbox.get_first_child() is None:
                self._build_layout_rows()
            self.layout_popover.popup()
            return

        def load():
            from settings_backend import xkb_layouts

            return xkb_layouts()

        def done(layouts):
            self._all_layouts = layouts
            self._build_layout_rows()
            self.layout_popover.popup()

        self.run_async(load, done, lambda e: self.show_notice(str(e), error=True))

    def _filter_layouts(self, text: str) -> None:
        needle = text.casefold().strip()
        row = self.layout_listbox.get_first_child()
        while row is not None:
            code = getattr(row, "_layout_code", "")
            name = dict(self._all_layouts).get(code, "")
            row.set_visible(not needle or needle in f"{name} {code}".casefold())
            row = row.get_next_sibling()

    def _on_layout_row_activated(self, _box, row) -> None:
        code = getattr(row, "_layout_code", "")
        self.layout_popover.popdown()
        if code:
            self._apply_layout(code)

    def _apply_layout(self, code: str) -> None:
        layouts = dict(self._all_layouts)

        def work():
            wb.apply_keyboard_layout(self.backend, code)
            return code

        def done(applied):
            self._current_layout = applied
            name = layouts.get(applied, applied)
            self.layout_button.set_label(f"{name} · {applied}")
            self.layout_display_label.set_text(f"Current layout: {name} ({applied})")
            self._refresh_layout_chips()
            self.state.set_choice("layout", f"{name} ({applied})")
            self._update_summary()
            self.show_notice(f"Keyboard layout set to {name}.")

        self.run_async(work, done, lambda e: (self.show_notice(str(e), error=True), self._refresh_layout_chips()))

    def _refresh_layout_chips(self) -> None:
        for child in list(self.layout_chips_box):
            self.layout_chips_box.remove(child)
        buttons = []
        for code, name in getattr(self, "_popular_layouts", [])[:7]:
            btn = Gtk.Button(label=name)
            btn.set_halign(Gtk.Align.START)
            btn.add_css_class("layout-chip")
            if code == self._current_layout:
                btn.add_css_class("chip-active")
            btn.connect("clicked", lambda _b, c=code: self._apply_layout(c))
            self.layout_chips_box.append(btn)
            buttons.append(btn)
        _wire_flowbox_activation(self.layout_chips_box, buttons)

    def _on_test_changed(self, entry: Gtk.Entry) -> None:
        text = entry.get_text()
        if text:
            entry.add_css_class("verified")
            code = self._current_layout or "?"
            self.test_status.set_text(f"Layout {code} · typed {len(text)} character{'s' if len(text) != 1 else ''} — if this looks right, you're set.")
        else:
            entry.remove_css_class("verified")
            self.test_status.set_text("")

    def _build_guard_banner(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12, valign=Gtk.Align.CENTER)
        box.add_css_class("guard-banner")
        box.set_margin_start(20)
        box.set_margin_end(20)
        box.set_margin_bottom(10)
        self.guard_label = Gtk.Label(label="", xalign=0, wrap=True)
        self.guard_label.set_hexpand(True)
        box.append(self.guard_label)
        revert = Gtk.Button(label="Revert")
        revert.add_css_class("soft")
        # Hidden until a scale preview needs confirmation: keep the buttons
        # out of the Tab chain while revealed=false so keyboard focus never
        # lands on an invisible control.
        revert.set_can_focus(False)
        revert.connect("clicked", lambda _b: self._guard_revert())
        box.append(revert)
        keep = Gtk.Button(label="Keep this size")
        keep.add_css_class("primary")
        keep.set_can_focus(False)
        keep.connect("clicked", lambda _b: self._guard_confirm())
        box.append(keep)
        self._guard_revert_button = revert
        self._guard_keep_button = keep
        return box

    def _set_guard_buttons_focusable(self, focusable: bool) -> None:
        for button in (self._guard_revert_button, self._guard_keep_button):
            button.set_can_focus(focusable)

    def _fit_window_for_guard(self, physical_w: float, physical_h: float, scale: float) -> None:
        """Fit both the decision banner and the navigation buttons on screen."""
        geo_w, geo_h = _logical_screen_size(physical_w, physical_h, scale)
        # Hyprland can report the floating Welcome window as maximized
        # through GTK even when its actual allocation exceeds the screen.
        if geo_w <= 0 or geo_h <= 0:
            return
        if _window_overflows(self.get_width(), self.get_height(), geo_w, geo_h):
            self._guard_maximized = True
            self.maximize()

    def _finish_guard_window(self, *, keep: bool) -> None:
        # Keep the fitted size when the user keeps the smaller workspace.
        # Only undo a maximize requested by this preview.
        if self._guard_maximized and not keep:
            self.unmaximize()
        self._guard_maximized = False

    def _populate_scales(self) -> None:
        for child in list(self.scale_box):
            self.scale_box.remove(child)
        monitors = [monitor for monitor in self._monitors if not monitor.get("disabled")]
        self.display_detail.set_visible(not monitors)
        if not monitors:
            self.display_detail.set_text("No active display detected.")
            return

        summary = []
        for monitor in monitors:
            name = self.backend.display_name(monitor)
            if len(monitors) > 1 and monitor["name"] not in name:
                name = f"{name} · {monitor['name']}"
            detail = Gtk.Label(
                label=f"{name} · {monitor.get('width', '?')} × {monitor.get('height', '?')}",
                xalign=0, wrap=True, css_classes=["card-detail"],
            )
            self.scale_box.append(detail)
            group = Gtk.Box(halign=Gtk.Align.START, css_classes=["seg-bar"])
            self.scale_box.append(group)
            current = float(monitor.get("scale") or 1)
            summary.append(f"{name} {wb.scale_percent_label(current)}" if len(monitors) > 1
                           else wb.scale_percent_label(current))
            first = None
            for value in wb.scale_options(monitor):
                button = Gtk.ToggleButton(label=wb.scale_percent_label(value), css_classes=["seg"])
                if first is None:
                    first = button
                else:
                    button.set_group(first)
                if abs(value - current) <= 0.005:
                    button.set_active(True)
                    button.add_css_class("seg-active")
                group.append(button)
                button.connect("toggled", self._on_scale_toggled, monitor, value)
        self.state.set_choice("scale", "\n".join(summary))

    def _on_scale_toggled(self, button: Gtk.ToggleButton, monitor: dict, value: float) -> None:
        if not button.get_active() or self._scale_busy:
            return
        for child in button.get_parent():
            child.remove_css_class("seg-active")
        button.add_css_class("seg-active")
        if abs(value - float(monitor.get("scale") or 1)) <= 0.005:
            return
        self._scale_busy = True
        self.scale_box.set_sensitive(False)
        marker = STATE_DIR / "kanso-display-welcome.json"
        backend = self.backend

        def work():
            preview = wb.prepare_display_preview(backend, monitor, value, marker)
            try:
                subprocess.Popen(
                    [sys.executable, str(SCRIPTS_DIR / "settings_display_guard.py"), str(marker)],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            except OSError:
                pass
            try:
                backend.display_apply_many(list(preview["rules"].values()))
                return backend.display_wait_for_rules(preview["rules"]), preview
            except Exception:
                wb.revert_display_preview(backend, preview)
                raise

        def done(result):
            (rules, _notes), preview = result
            preview["rules"] = rules
            preview["scale"] = float(rules[monitor["name"]].split(",")[3])
            self._guard_preview = preview
            self._guard_deadline = time.monotonic() + wb.DISPLAY_GUARD_SECONDS
            if self._notice_timeout:
                GLib.source_remove(self._notice_timeout)
                self._hide_notice()
            self._fit_window_for_guard(
                float(monitor.get("width") or 0), float(monitor.get("height") or 0), preview["scale"])
            self.guard_revealer.set_reveal_child(True)
            self._set_guard_buttons_focusable(True)
            self._guard_keep_button.grab_focus()
            self._guard_tick_label()
            if self._guard_tick:
                GLib.source_remove(self._guard_tick)
            self._guard_tick = GLib.timeout_add_seconds(1, self._guard_tick_label)

        def fail(e: Exception):
            self._scale_busy = False
            self.scale_box.set_sensitive(True)
            self.show_notice(f"That scale was rejected: {e}", error=True)
            self._populate_scales()

        self.run_async(work, done, fail)

    def _guard_tick_label(self) -> bool:
        if self._guard_preview is None:
            return GLib.SOURCE_REMOVE
        remaining = max(0, round(self._guard_deadline - time.monotonic()))
        scale = wb.scale_percent_label(self._guard_preview["scale"])
        self.guard_label.set_text(f"Keep {scale} scale? Reverts in {remaining}s.")
        if remaining == 0:
            self._guard_revert()
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    def _guard_confirm(self) -> None:
        preview, self._guard_preview = self._guard_preview, None
        if self._guard_tick:
            GLib.source_remove(self._guard_tick)
            self._guard_tick = None
        self._set_guard_buttons_focusable(False)
        self._finish_guard_window(keep=True)
        self.guard_revealer.set_reveal_child(False)
        if preview is None:
            self._scale_busy = False
            self.scale_box.set_sensitive(True)
            return

        def done(_r):
            self._scale_busy = False
            self.scale_box.set_sensitive(True)
            self._monitors = [
                {**monitor, "scale": preview["scale"]} if monitor["name"] in preview["rules"] else monitor
                for monitor in self._monitors
            ]
            self._populate_scales()
            self._update_summary()
            self.show_notice("Display scale kept.")

        def fail(e: Exception):
            self._scale_busy = False
            self.scale_box.set_sensitive(True)
            self._populate_scales()
            self.show_notice(f"Could not save display size: {e}", error=True)

        self.run_async(lambda: wb.confirm_display_preview(self.backend, preview), done, fail)

    def _guard_revert(self) -> None:
        preview, self._guard_preview = self._guard_preview, None
        if self._guard_tick:
            GLib.source_remove(self._guard_tick)
            self._guard_tick = None
        self._set_guard_buttons_focusable(False)
        self._finish_guard_window(keep=False)
        self.guard_revealer.set_reveal_child(False)
        if preview is None:
            self._scale_busy = False
            self.scale_box.set_sensitive(True)
            return

        def done(_r):
            self._scale_busy = False
            self.scale_box.set_sensitive(True)
            self._populate_scales()
            self.show_notice("Previous display scale restored.")

        def fail(e: Exception):
            self._scale_busy = False
            self.scale_box.set_sensitive(True)
            self._populate_scales()
            self.show_notice(f"Could not restore display size: {e}", error=True)

        self.run_async(lambda: wb.revert_display_preview(self.backend, preview), done, fail)

    def _populate_wifi(self) -> None:
        visible = wb.wifi_card_visible(self._network)
        self.wifi_card.set_visible(visible)
        self.offline_row.set_visible(bool(self._network is not None and not wb.network_online(self._network)
                                          and any(d.get("type") == "wifi" for d in self._network.get("devices", []))))
        if not visible:
            return
        self.wifi_detail.set_text("You're offline. Pick a network to connect now.")
        for child in list(self.wifi_list):
            self.wifi_list.remove(child)
        networks = (self._network or {}).get("networks", [])[:5]
        if not networks:
            self.wifi_detail.set_text("No Wi-Fi networks found nearby. You can connect later in Settings → Network.")
            return
        for net in networks:
            bars = "▂▄▅"[0] if int(net.get("signal") or 0) < 34 else ("▂▄▅" if int(net.get("signal") or 0) < 67 else "▂▄▆█")
            label = f"{net.get('ssid', '')}   {bars} {net.get('signal', '')}%"
            btn = Gtk.Button(label=label)
            btn.add_css_class("soft")
            btn.set_hexpand(True)
            btn.set_halign(Gtk.Align.START)
            btn.connect("clicked", lambda _b, n=net: self._select_wifi(n))
            self.wifi_list.append(btn)

    def _select_wifi(self, network: dict) -> None:
        self._wifi_selected = network
        secured = bool(network.get("security"))
        self.wifi_password.set_visible(secured)
        self.wifi_connect_button.set_visible(True)
        if secured:
            self.wifi_password.grab_focus()
        else:
            self._on_wifi_connect(None)

    def _on_wifi_connect(self, _b) -> None:
        network = self._wifi_selected
        if not network:
            return
        password = self.wifi_password.get_text() if self.wifi_password.get_visible() else ""
        self.wifi_connect_button.set_sensitive(False)
        self.run_async(
            lambda: self.backend.wifi_connect(network, password),
            lambda _r: (self.wifi_connect_button.set_sensitive(True),
                        self.wifi_password.set_visible(False),
                        self.wifi_connect_button.set_visible(False),
                        self.show_notice(f"Connected to {network.get('ssid', 'Wi-Fi')}."))[3],
            lambda e: (self.wifi_connect_button.set_sensitive(True),
                       self.show_notice(f"Could not connect: {e}", error=True))[1])

    # -- step 3 --------------------------------------------------------------
    def _build_step3(self):
        page, body = self._page("Make it yours", "Changes apply live to the whole desktop — including this window.")
        row = Gtk.Box(spacing=12, valign=Gtk.Align.CENTER)
        themes_label = Gtk.Label(label="THEME", xalign=0)
        themes_label.add_css_class("section-label")
        row.append(themes_label)
        row.append(Gtk.Box(hexpand=True))
        self.theme_spinner = Gtk.Spinner()
        row.append(self.theme_spinner)
        self.theme_status = Gtk.Label(label="")
        self.theme_status.add_css_class("card-detail")
        row.append(self.theme_status)
        body.append(row)

        self.theme_flow = Gtk.FlowBox()
        self.theme_flow.set_max_children_per_line(3)
        self.theme_flow.set_min_children_per_line(2)
        self.theme_flow.set_homogeneous(True)
        self.theme_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self.theme_flow.set_row_spacing(8)
        self.theme_flow.set_column_spacing(10)
        body.append(self.theme_flow)
        self._theme_cards: dict[str, Gtk.Button] = {}

        mode_row = Gtk.Box(spacing=12, valign=Gtk.Align.CENTER)
        mode_label = Gtk.Label(label="APPEARANCE")
        mode_label.add_css_class("section-label")
        mode_row.append(mode_label)
        mode_row.append(Gtk.Box(hexpand=True))
        self.mode_box = Gtk.Box()
        self.mode_box.add_css_class("seg-bar")
        self._mode_buttons: dict[str, Gtk.ToggleButton] = {}
        first = None
        for value, label in (("dark", "Dark"), ("light", "Light"), ("auto", "Auto")):
            btn = Gtk.ToggleButton(label=label)
            btn.add_css_class("seg")
            if first is None:
                first = btn
            else:
                btn.set_group(first)
            btn.connect("toggled", lambda b, v=value: self._on_mode_toggled(b, v))
            self.mode_box.append(btn)
            self._mode_buttons[value] = btn
        mode_row.append(self.mode_box)
        body.append(mode_row)

        pos_row = Gtk.Box(spacing=12, valign=Gtk.Align.CENTER)
        pos_label = Gtk.Label(label="BAR POSITION")
        pos_label.add_css_class("section-label")
        pos_row.append(pos_label)
        pos_row.append(Gtk.Box(hexpand=True))
        self.bar_pos_box = Gtk.Box(sensitive=False)
        self.bar_pos_box.add_css_class("seg-bar")
        self._bar_pos_buttons: dict[str, Gtk.ToggleButton] = {}
        first = None
        for value, label in wb.bar_position_options():
            btn = Gtk.ToggleButton(label=label)
            btn.add_css_class("seg")
            if first is None:
                first = btn
            else:
                btn.set_group(first)
            btn.connect("toggled", lambda b, v=value, lb=label: self._on_bar_position(b, v, lb))
            self.bar_pos_box.append(btn)
            self._bar_pos_buttons[value] = btn
        pos_row.append(self.bar_pos_box)
        body.append(pos_row)
        return page, "appearance"

    def _set_segment(self, buttons: dict[str, Gtk.ToggleButton], value: str, *, silent: bool = False) -> None:
        was_syncing = self._syncing_controls
        if silent:
            self._syncing_controls = True
        try:
            for key, btn in buttons.items():
                if key == value:
                    btn.set_active(True)
                    btn.add_css_class("seg-active")
                else:
                    btn.remove_css_class("seg-active")
        finally:
            self._syncing_controls = was_syncing

    def _populate_themes(self) -> None:
        for child in list(self.theme_flow):
            self.theme_flow.remove(child)
        self._theme_cards = {}
        buttons = []
        mode = "light" if self._current_mode == "light" else "dark"
        cards = self._theme_galleries.get(mode)
        if cards is None:
            cards = wb.theme_gallery(STATE_DIR, REPO_ROOT, mode)
            self._theme_galleries[mode] = cards
        for card in cards:
            btn = Gtk.Button()
            btn.add_css_class("theme-card")
            btn.set_size_request(238, -1)
            btn.update_property([Gtk.AccessibleProperty.LABEL], [card.name])
            if card.theme_id == self._current_theme:
                btn.add_css_class("theme-active")
            inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            inner.append(wallpaper_thumb(
                card.wallpaper, fallback_color=card.palette["surface"], executor=self.executor,
            ))
            inner.append(palette_strip(card.colors))
            name_row = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
            name = Gtk.Label(label=card.name, xalign=0)
            name.add_css_class("theme-name")
            name_row.append(name)
            if card.theme_id == self._current_theme:
                check = Gtk.Label(label="✓")
                check.add_css_class("tried-check")
                name_row.append(check)
            inner.append(name_row)
            btn.set_child(inner)
            btn.connect("clicked", lambda _b, c=card: self._apply_theme(c.theme_id, c.name))
            self.theme_flow.append(btn)
            self._theme_cards[card.theme_id] = btn
            buttons.append(btn)
        _wire_flowbox_activation(self.theme_flow, buttons)

    def _apply_theme(self, theme_id: str, theme_name: str, mode: str | None = None) -> None:
        if theme_id == self._current_theme and not self._pending_theme and mode is None:
            return
        target_mode = mode or ("light" if self._current_mode == "light" else "dark")
        self._pending_theme = theme_id
        self._pending_theme_name = theme_name
        seq = self.coordinator.submit()
        self.theme_spinner.start()
        self.theme_status.set_text("Applying…")
        backend = self.backend

        def work():
            if not self.coordinator.is_latest(seq):
                return None
            backend.theme_change(theme_id, target_mode)
            return (theme_id, theme_name, target_mode)

        def done(result) -> None:
            if result is None or not self.coordinator.is_latest(seq):
                return
            applied_id, applied_name, applied_mode = result
            self._pending_theme = ""
            self._pending_theme_name = ""
            self.theme_spinner.stop()
            self.theme_status.set_text("")
            self._current_theme = applied_id
            self._current_mode = applied_mode
            self._current_auto = False
            self.state.set_choice("theme", applied_name)
            self._update_summary()
            # The live desktop (and this window's palette file) changed; refresh.
            self.palette = load_welcome_palette()
            self.palette["mode"] = applied_mode
            self._apply_css()
            self._refresh_dynamic()
            self._set_segment(self._mode_buttons, applied_mode, silent=True)
            self._populate_themes()

        def fail(e: Exception) -> None:
            if not self.coordinator.is_latest(seq):
                return
            self._pending_theme = ""
            self._pending_theme_name = ""
            self.theme_spinner.stop()
            self.theme_status.set_text("")
            self._set_segment(self._mode_buttons, "auto" if self._current_auto else self._current_mode, silent=True)
            self.show_notice(f"Theme could not be applied: {e}", error=True)

        self.run_async(work, done, fail, executor=self.theme_executor)

    def _on_mode_toggled(self, button: Gtk.ToggleButton, value: str) -> None:
        if not button.get_active():
            return
        self._set_segment(self._mode_buttons, value, silent=True)
        if self._syncing_controls:
            return
        if value == "auto":
            def work():
                self.backend.automatic_appearance(True)
                return True

            def done(_r):
                self._current_auto = True
                self._update_summary()
                self.show_notice("Appearance will follow sunrise and sunset.")

            def fail(e: Exception):
                self._set_segment(self._mode_buttons, "light" if self._current_mode == "light" else "dark", silent=True)
                self.show_notice("Auto needs your location — set it in Settings → Appearance.", error=True)

            self.run_async(work, done, fail)
            return
        self._current_auto = False
        target_theme = self._pending_theme or self._current_theme or "sea_glass"
        target_name = self._pending_theme_name or self._theme_name(target_theme)
        if value == self._current_mode and not self._pending_theme and self._current_theme:
            self._populate_themes()
            return
        self._apply_theme(target_theme, target_name, mode=value)

    def _theme_name(self, theme_id: str) -> str:
        mode = "light" if self._current_mode == "light" else "dark"
        cards = self._theme_galleries.get(mode) or wb.theme_gallery(STATE_DIR, REPO_ROOT, mode)
        for card in cards:
            if card.theme_id == theme_id:
                return card.name
        return theme_id.replace("_", " ").title() if theme_id else "Sea Glass"

    def _on_bar_position(self, button: Gtk.ToggleButton, value: str, label: str) -> None:
        if not button.get_active() or self._syncing_controls or self._bar_position_busy:
            return
        self._set_segment(self._bar_pos_buttons, value, silent=True)
        self._bar_position_busy = True
        self.bar_pos_box.set_sensitive(False)
        connector = (self._primary_monitor or {}).get("name")

        def settle():
            self._bar_position_busy = False
            self.bar_pos_box.set_sensitive(True)

        def done(_result):
            self._current_bar_position = value
            self.state.set_choice("bar", label)
            self._update_summary()
            settle()

        def fail(error):
            self._set_segment(self._bar_pos_buttons, self._current_bar_position, silent=True)
            self.show_notice(f"Bar position could not be applied: {error}", error=True)
            settle()

        self.run_async(lambda: wb.apply_bar_position(self.backend, connector, value), done, fail)

    # -- step 4 --------------------------------------------------------------
    def _build_step4(self):
        page, body = self._page("Feel the keys", "Press each shortcut here to practice it.")
        self.keys_counter = Gtk.Label(label="Loading shortcuts…", xalign=0)
        self.keys_counter.add_css_class("card-detail")
        body.append(self.keys_counter)
        self.keys_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        body.append(self.keys_list)
        self._essential_cards: dict[str, dict[str, Gtk.Widget]] = {}
        self._keys_loaded = False
        return page, "keys"

    def _populate_keys(self, essentials: list[wb.EssentialShortcut] | None = None) -> None:
        for child in list(self.keys_list):
            self.keys_list.remove(child)
        self._essential_cards = {}
        if essentials is None:
            essentials = self._essentials or wb.essential_shortcuts(REPO_ROOT)
        self._essentials = essentials
        keycap_group = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        for item in essentials:
            row = Gtk.Box(spacing=14, valign=Gtk.Align.CENTER)
            row.add_css_class("key-card")
            wrap = Gtk.Box(spacing=6, halign=Gtk.Align.START)
            wrap.add_css_class("keycap-wrap")
            keycap_group.add_widget(wrap)
            for token in self._keycap_tokens(item):
                cap = Gtk.Label(label=token)
                cap.add_css_class("keycap")
                wrap.append(cap)
            row.append(wrap)
            texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
            title = Gtk.Label(label=item.title, xalign=0)
            title.add_css_class("card-title")
            texts.append(title)
            detail = Gtk.Label(label=item.detail, xalign=0, wrap=True)
            detail.add_css_class("card-detail")
            texts.append(detail)
            row.append(texts)
            tried = item.shortcut_id in self.state.tried_keys
            check = Gtk.Label(label="✓" if tried else "—")
            check.add_css_class("practice-status")
            if tried:
                check.add_css_class("tried-check")
                wrap.add_css_class("done")
            row.append(check)
            self.keys_list.append(row)
            self._essential_cards[item.shortcut_id] = {"wrap": wrap, "check": check}
        self._keys_loaded = True
        self._update_keys_counter()

    @staticmethod
    def _keycap_tokens(item: wb.EssentialShortcut) -> list[str]:
        if item.tap_super:
            return ["Super"]
        tokens = [*item.modifiers, item.key]
        return tokens

    def _update_keys_counter(self) -> None:
        total = len(self._essential_cards)
        tried = len(self._essential_cards.keys() & self.state.tried_keys)
        if self._keys_loaded:
            self.keys_counter.set_text(f"{tried} / {total} tried" if total else "No practice shortcuts configured.")
        if self.state.step == 4:
            complete = self._keys_loaded and tried == total
            self.next_button.set_sensitive(complete)
            self.set_title(PRACTICE_TITLE if self._keys_loaded and not complete else APP_TITLE)

    def practice_shortcut(self, shortcut_id: str) -> None:
        if self.state.step != 4 or self._finished:
            return
        card = self._essential_cards.get(shortcut_id)
        if card is None or not self.state.mark_tried(shortcut_id):
            return
        card["check"].set_text("✓")
        card["check"].add_css_class("tried-check")
        card["wrap"].add_css_class("done")
        self._update_keys_counter()

        count = len(self.state.tried_keys)
        target = PRACTICE_TARGETS.get(shortcut_id)
        if target:
            from shell_placement import wait_for_mapped_window

            self.run_async(lambda: wait_for_mapped_window(target),
                           lambda _: self._show_practice_return(shortcut_id, count))
        else:
            self._show_practice_return(shortcut_id, count)

    def _show_practice_return(self, shortcut_id: str, count: int) -> None:
        if self.state.step != 4 or self._finished or count != len(self.state.tried_keys):
            return
        praise = PRACTICE_PRAISE[min(count, len(PRACTICE_PRAISE)) - 1]
        try:
            Gio.Subprocess.new(
                ["notify-send", "--app-name=Welcome to Kanso OS", "--expire-time=2600",
                 praise, "Back to setup in a moment"],
                Gio.SubprocessFlags.NONE,
            )
        except GLib.Error:
            pass
        if self._practice_return_timeout:
            GLib.source_remove(self._practice_return_timeout)
        self._practice_return_timeout = GLib.timeout_add(2600, self._return_from_practice, shortcut_id)

    def _return_from_practice(self, shortcut_id: str) -> bool:
        self._practice_return_timeout = None
        if self.state.step == 4 and not self._finished:
            from shell_placement import focus_owned_window

            def return_focus():
                if shortcut_id in {"launcher", "shortcuts"}:
                    try:
                        subprocess.run(
                            ["gapplication", "action", PRACTICE_TARGETS[shortcut_id], "dismiss"],
                            capture_output=True, timeout=1, check=False,
                        )
                    except (OSError, subprocess.SubprocessError):
                        pass
                focus_owned_window(APP_ID)

            self.present()
            self.run_async(return_focus)
        return GLib.SOURCE_REMOVE

    def _install_keys(self) -> None:
        controller = Gtk.EventControllerKey()
        controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        controller.connect("key-pressed", self._on_global_key)
        self.add_controller(controller)

    def _focus_in_text_entry(self) -> bool:
        focus = self.get_focus()
        while focus is not None:
            if isinstance(focus, (Gtk.Entry, Gtk.Text, Gtk.SearchEntry)):
                return True
            focus = focus.get_parent()
        return False

    def _on_global_key(self, _c, keyval, _keycode, state) -> bool:
        key_name = Gdk.keyval_name(keyval) or ""
        if (state & Gdk.ModifierType.ALT_MASK) and key_name == "Left" and self.state.go_back():
            self._show_step(self.state.step)
            return True
        if (state & Gdk.ModifierType.ALT_MASK) and key_name == "Right" and not self.state.is_last:
            self._step_next()
            return True
        if key_name == "Escape":
            if self.layout_popover.get_visible():
                return False
            if self._guard_preview is not None:
                self._guard_revert()
                return True
            if self._focus_in_text_entry():
                self.set_focus(None)
                return True
            self._finish_and_close()
            return True
        return False

    # -- step 5 --------------------------------------------------------------
    def _build_step5(self):
        page, body = self._page("Power-ups")
        self.powerups_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        body.append(self.powerups_box)
        self._powerup_widgets: dict[str, dict[str, Any]] = {}
        self._populate_powerups(loading=True)

        summary_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        summary_card.add_css_class("card")
        sum_title = Gtk.Label(label="Your setup", xalign=0)
        sum_title.add_css_class("card-title")
        summary_card.append(sum_title)
        self.summary_grid = Gtk.Grid(column_spacing=16, row_spacing=10, column_homogeneous=True)
        summary_card.append(self.summary_grid)
        body.append(summary_card)

        actions = Gtk.Box(spacing=12, valign=Gtk.Align.CENTER)
        self.store_button = Gtk.Button(label="Open Kanso Store")
        self.store_button.add_css_class("accent-soft")
        self.store_button.set_hexpand(True)
        self.store_button.connect("clicked", lambda _b: self._open_store())
        actions.append(self.store_button)
        body.append(actions)
        return page, "finish"

    def _populate_powerups(self, *, loading: bool = False) -> None:
        for child in list(self.powerups_box):
            self.powerups_box.remove(child)
        self._powerup_widgets = {}
        cards_data = [
            wb.companion_card(getattr(self, "_companion_status", {})),
            wb.speech_card(getattr(self, "_speech_status", {})),
        ]
        for card_data in cards_data:
            row = Gtk.Box(spacing=12, valign=Gtk.Align.CENTER)
            row.add_css_class("card")
            if card_data["id"] == "companion":
                icon = _brand_icon(24, self.palette["fg"])
            else:
                icon = _shell_svg_icon("kanso-microphone-symbolic.svg", 24, self.palette["fg"], "audio-input-microphone-symbolic")
            if loading:
                card_data["detail"] = "Checking status…"
            row.append(icon)
            texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
            title = Gtk.Label(label=card_data["title"], xalign=0)
            title.add_css_class("card-title")
            texts.append(title)
            detail = Gtk.Label(label=card_data["detail"], xalign=0, wrap=True)
            detail.add_css_class("card-detail")
            texts.append(detail)
            row.append(texts)
            if card_data["id"] == "companion" and card_data.get("installed"):
                switch = Gtk.Switch()
                switch.set_active(bool(card_data.get("enabled")))
                switch.connect("state-set", self._on_companion_toggled)
                row.append(switch)
                self._powerup_widgets["companion_switch"] = switch
            else:
                btn = Gtk.Button(label="Set up in Settings" if card_data["state"] != "ready" else "Open Settings")
                btn.add_css_class("soft")
                btn.connect("clicked", lambda _b, page=card_data["page"]: self._launch_settings(["--page", page]))
                row.append(btn)
            self.powerups_box.append(row)

    def _on_companion_toggled(self, switch: Gtk.Switch, enabled: bool) -> bool:
        if self._syncing_companion:
            return False

        def done(_r):
            self.show_notice("Companion " + ("on." if enabled else "off."))
            self._companion_status = {"settings": {"enabled": enabled},
                                      "openclaw": {"installed": True}, "core_enabled": enabled}

        def fail(e: Exception):
            self._syncing_companion = True
            try:
                switch.set_active(not enabled)
            finally:
                self._syncing_companion = False
            self.show_notice(str(e), error=True)

        self.run_async(lambda: self.backend.companion_change(enabled=enabled), done, fail)
        return False

    def _update_summary(self) -> None:
        for child in list(self.summary_grid):
            self.summary_grid.remove(child)
        for index, (label, value) in enumerate(self.state.summary()):
            if label == "Theme":
                mode = "Auto" if self._current_auto else self._current_mode.title()
                value = f"{value} · {mode}"
            cell = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            heading = Gtk.Label(label=label, xalign=0)
            heading.add_css_class("card-detail")
            cell.append(heading)
            detail = Gtk.Label(label=value, xalign=0, wrap=True)
            detail.add_css_class("summary-value")
            cell.append(detail)
            self.summary_grid.attach(cell, index % 2, index // 2, 1, 1)

    # -- launching -----------------------------------------------------------
    @staticmethod
    def _launch_sync(argv: list[str]) -> str:
        from desktop_launch import launch

        return launch(argv)

    def _launch(self, argv: list[str]) -> None:
        self.run_async(
            lambda: self._launch_sync(argv),
            error=lambda exc: self.show_notice(f"Could not open: {exc}", error=True),
        )

    def _launch_settings(self, args: list[str]) -> None:
        def work() -> str:
            try:
                return self._launch_sync(["kanso-settings", *args])
            except Exception:
                return self._launch_sync(["bash", str(SCRIPTS_DIR / "desktop_menu.sh"), *args])

        self.run_async(work, error=lambda exc: self.show_notice(f"Could not open Settings: {exc}", error=True))

    @classmethod
    def _launch_store_sync(cls) -> str:
        try:
            return cls._launch_sync(["kanso-store"])
        except Exception:
            local_wrapper = Path.home() / ".local" / "bin" / "kanso-store"
            if local_wrapper.is_file():
                return cls._launch_sync([str(local_wrapper)])
            return cls._launch_sync([sys.executable, str(SCRIPTS_DIR / "kanso_store.py")])

    def _open_store(self) -> None:
        if self._finished:
            return
        self.store_button.set_sensitive(False)

        def fail(exc: Exception) -> None:
            self.store_button.set_sensitive(True)
            self.show_notice(f"Could not open Kanso Store: {exc}", error=True)

        self.run_async(
            self._launch_store_sync,
            lambda _unit: self._finish_and_close(),
            fail,
        )

    # -- navigation ------------------------------------------------------------
    def _goto_step(self, number: int, force: bool = False) -> None:
        if force:
            self.state.visited.add(number)
            self.state.step = number
        elif not self.state.go_to(number):
            return
        self._show_step(self.state.step)

    def _step_next(self) -> None:
        if not self.next_button.get_sensitive():
            return
        if self.state.is_last:
            self._finish_and_close()
            return
        self.state.go_next()
        self._show_step(self.state.step)

    def _step_back(self) -> None:
        if self.state.go_back():
            self._show_step(self.state.step)

    def _show_step(self, number: int, animate: bool = True) -> None:
        self.state.step = number
        prev_duration = self.stack.get_transition_duration()
        if not animate or not self.animations:
            self.stack.set_transition_duration(0)
        self.stack.set_visible_child_name(
            ("arrival", "essentials", "appearance", "keys", "finish")[number - 1])
        if not animate or not self.animations:
            self.stack.set_transition_duration(prev_duration if self.animations else 0)
        for value, btn in self.step_buttons.items():
            btn.remove_css_class("step-current")
            btn.remove_css_class("step-done")
            btn.remove_css_class("step-locked")
            if value == number:
                btn.add_css_class("step-current")
                btn.set_sensitive(True)
            elif value in self.state.visited:
                btn.add_css_class("step-done")
                btn.set_sensitive(True)
            else:
                btn.add_css_class("step-locked")
                btn.set_sensitive(False)
        self.back_button.set_visible(not self.state.is_first)
        self.skip_button.set_visible(not self.state.is_last)
        self.next_button.set_label("Get Started" if number == 1 else "Start Using Kanso OS" if self.state.is_last else "Continue")
        try:
            self.set_default_widget(self.next_button)
        except Exception:
            pass
        if number == 5 and not self._powerups_loaded:
            self._load_powerups_async()
        self.next_button.set_sensitive(True)
        self.set_title(APP_TITLE)
        self._update_keys_counter()
        self._update_summary()

    def _load_powerups_async(self) -> None:
        self._powerups_loaded = True

        def work():
            out: dict[str, Any] = {}
            for key, call in (("companion", self.backend.companion), ("speech", self.backend.speech)):
                try:
                    out[key] = call()
                except Exception:
                    out[key] = {}
            return out

        def done(result):
            self._speech_status = result.get("speech") or {}
            self._companion_status = result.get("companion") or {}
            self._powerups_ready = True
            self._populate_powerups()

        self.run_async(work, done, lambda _e: self._populate_powerups())

    def _load_initial_async(self) -> None:
        backend = self.backend

        def work():
            result: dict[str, Any] = {}
            try:
                result["appearance"] = backend.appearance()
            except Exception:
                result["appearance"] = {}
            try:
                result["shell"] = backend.shell()
            except Exception:
                result["shell"] = {}
            try:
                result["layout"] = backend.preferences.read().get("hyprland", {}).get("input:kb_layout", "")
            except Exception:
                result["layout"] = ""
            try:
                from settings_backend import xkb_layouts

                result["layouts"] = xkb_layouts()
            except Exception:
                result["layouts"] = []
            try:
                result["displays"] = backend.displays()
            except Exception:
                result["displays"] = {"monitors": []}
            try:
                result["network"] = backend.network()
            except Exception:
                result["network"] = None
            try:
                result["galleries"] = {
                    "dark": wb.theme_gallery(STATE_DIR, REPO_ROOT, "dark"),
                    "light": wb.theme_gallery(STATE_DIR, REPO_ROOT, "light"),
                }
            except Exception:
                result["galleries"] = {}
            try:
                result["essentials"] = wb.essential_shortcuts(REPO_ROOT)
            except Exception:
                result["essentials"] = []
            return result

        def done(result):
            self._syncing_controls = True
            try:
                appearance = result.get("appearance") or {}
                self._current_theme = appearance.get("theme") or ""
                self._current_mode = appearance.get("mode") if appearance.get("mode") in {"dark", "light"} else _read_mode()
                self._current_auto = bool(appearance.get("auto"))
                self._current_layout = result.get("layout") or ""
                layouts = result.get("layouts") or []
                self._all_layouts = layouts
                by_code = dict(layouts)
                current_name = by_code.get(self._current_layout, self._current_layout or "English (US)")
                self.layout_button.set_label(f"{current_name} · {self._current_layout or 'us'}")
                self.layout_display_label.set_text(f"Current layout: {current_name} ({self._current_layout or 'us'})")
                self._popular_layouts = wb.popular_layouts(self._current_layout or None, layouts)
                if self._current_layout:
                    self.state.set_choice("layout", f"{current_name} ({self._current_layout})")
                self._refresh_layout_chips()

                monitors = (result.get("displays") or {}).get("monitors", [])
                self._monitors = monitors
                self._primary_monitor = wb.primary_monitor(monitors)
                connector = (self._primary_monitor or {}).get("name")
                position = wb.effective_bar_position(result.get("shell") or {}, connector)
                self._current_bar_position = position
                self._set_segment(self._bar_pos_buttons, position, silent=True)
                self.state.set_choice("bar", dict(wb.bar_position_options())[position])
                self.bar_pos_box.set_sensitive(True)

                self._theme_galleries = result.get("galleries") or {}
                self._set_segment(self._mode_buttons, "auto" if self._current_auto else self._current_mode, silent=True)
                self._populate_themes()
                if self._current_theme:
                    self.state.set_choice("theme", self._theme_name(self._current_theme))

                self._populate_scales()
                self._network = result.get("network")
                self._populate_wifi()
                self._populate_keys(result.get("essentials"))
                self._show_step(self.state.step, animate=False)
                self._update_summary()
            finally:
                self._syncing_controls = False
            if not self._powerups_loaded:
                self._load_powerups_async()

        self.run_async(work, done, lambda e: self.show_notice(f"Some setup details could not load: {e}", error=True))

    # -- finish / close ---------------------------------------------------------
    def _finish_and_close(self) -> None:
        if self._finished:
            return
        self._finished = True
        wb.complete_onboarding(preview=self.preview)
        self.close()

    def _on_close_request(self, *_args) -> bool:
        if not self._finished:
            self._finished = True
            wb.complete_onboarding(preview=self.preview)
        if self._guard_preview is not None:
            preview, self._guard_preview = self._guard_preview, None
            try:
                wb.revert_display_preview(self.backend, preview)
            except Exception:
                pass
        if self._palette_monitor is not None:
            try:
                self._palette_monitor.cancel()
            except Exception:
                pass
        if self._guard_tick:
            GLib.source_remove(self._guard_tick)
            self._guard_tick = None
        if self._notice_timeout:
            GLib.source_remove(self._notice_timeout)
            self._notice_timeout = None
        if self._practice_return_timeout:
            GLib.source_remove(self._practice_return_timeout)
            self._practice_return_timeout = None
        for binding in self._motion_bindings:
            try:
                binding.close()
            except Exception:
                pass
        self._motion_bindings.clear()
        self.executor.shutdown(wait=False)
        self.theme_executor.shutdown(wait=False)
        return False


class WelcomeApp(Gtk.Application):
    def __init__(self, *, initial_step: int = 1, preview: bool = False):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_OPEN)
        self.initial_step = initial_step
        self.preview = preview
        self.window: WelcomeWindow | None = None
        action = Gio.SimpleAction.new("practice-shortcut", GLib.VariantType.new("s"))
        action.connect("activate", self._practice_shortcut)
        self.add_action(action)

    def _practice_shortcut(self, _action, parameter) -> None:
        if self.window is not None:
            self.window.practice_shortcut(parameter.get_string())

    def do_activate(self) -> None:
        if self.window is None:
            self.window = WelcomeWindow(self, initial_step=self.initial_step, preview=self.preview)
        self.window.present()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Kanso Welcome — first-run onboarding for Kanso OS.")
    parser.add_argument("--step", type=int, choices=(1, 2, 3, 4, 5), default=1, help="Open directly on a step (1-5).")
    parser.add_argument("--preview", action="store_true", help="Do not clear the onboarding marker when closing (screenshots/tests).")
    parser.add_argument("--reset-onboarding", action="store_true", help="Recreate the onboarding-pending marker and exit.")
    parser.add_argument("--check", action="store_true", help="Print JSON diagnostics and exit without opening a window.")
    parser.add_argument("--json", action="store_true", help="Accepted with --check (diagnostics are JSON).")
    return parser.parse_args(argv)


def run_check() -> dict:
    gallery = wb.theme_gallery(STATE_DIR, REPO_ROOT, "dark")
    return {
        "app": APP_ID,
        "version": wb.display_version(REPO_ROOT),
        "full_version": wb.full_version(REPO_ROOT),
        "marker": str(wb.default_marker_path()),
        "marker_exists": wb.marker_exists(),
        "themes": [card.theme_id for card in gallery],
        "essentials": [item.shortcut_id for item in wb.essential_shortcuts(REPO_ROOT)],
        "steps": wb.STEP_COUNT,
    }


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.reset_onboarding:
        path = wb.create_pending_marker()
        print(f"Onboarding reset: {path}")
        return 0
    if args.check:
        print(json.dumps(run_check(), indent=2))
        return 0
    import threading as _threading

    _threading.stack_size(256 * 1024)
    app = WelcomeApp(initial_step=args.step, preview=args.preview)
    return int(app.run(["kanso-welcome"]))


if __name__ == "__main__":
    raise SystemExit(main())
