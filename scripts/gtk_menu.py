#!/usr/bin/env python3
"""Fast theme-aware GTK menus for applications, themes, and power actions."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from login_style import RESTART_ICON, SHUTDOWN_ICON
from shortcuts import (
    DesktopEntry,
    command_matches,
    command_rank,
    command_unavailable_message,
    keycap_parts,
    load_shortcuts,
    palette_hint,
    palette_label,
)
from theme_engine import BUILTINS, CATPPUCCIN_THEMES, RETIRED_THEMES, THEME_CATEGORIES, normalize_theme_id, theme_wallpaper

try:
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk, Gio, GLib, Gtk, Pango  # noqa: E402
except (ImportError, ValueError) as err:
    sys.stderr.write(f"GTK 4 Python bindings are not available: {err}\n")
    sys.exit(1)


from theme_preview import palette_strip, wallpaper_thumb  # noqa: E402

DEFAULT_PALETTE = {
    "bg": "#11111b",
    "surface": "#1e1e2e",
    "elevated": "#313244",
    "fg": "#cdd6f4",
    "fg-muted": "#a6adc8",
    "primary": "#cba6f7",
    "blue": "#89b4fa",
    "red": "#f38ba8",
}
HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?$")
SAFE_THEME = re.compile(r"^[A-Za-z0-9_-]+$")


SUGGESTED_COMMANDS = ("Terminal", "Applications", "Desktop controls", "Themes", "Clipboard history", "Wallpapers")
PERSISTENT_MENUS = {"applications", "power", "commands"}
THEME_PREVIEW_WIDTH = 320


@dataclass(frozen=True)
class ApplicationEntry:
    app: Gio.AppInfo | None
    app_id: str
    name: str
    detail: str
    searchable: str
    terminal: bool
    commandline: str
    harness: str = ""
    plugin: tuple[str, str] | None = None


@dataclass(frozen=True)
class ThemeEntry:
    name: str
    label: str
    colors: tuple[str, ...]
    active: bool
    toggle_mode: bool = False
    is_category: bool = False
    parent_category: str | None = None
    detail: str = ""
    wallpaper: Path | None = None

    @property
    def searchable(self) -> str:
        cat = THEME_CATEGORIES.get(self.name if self.is_category else (self.parent_category or ""))
        extra = cat["extra_search"] if cat else ""
        return f"{self.name} {self.label}{extra}".casefold()


@dataclass(frozen=True)
class PowerEntry:
    name: str
    detail: str
    icon: str
    command: tuple[str, ...]
    danger: bool = False
    shortcut: str = ""

    @property
    def searchable(self) -> str:
        return f"{self.name} {self.detail}".casefold()


def load_palette(path: Path) -> dict[str, str]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return DEFAULT_PALETTE.copy()
    if not isinstance(document, dict):
        return DEFAULT_PALETTE.copy()
    palette = DEFAULT_PALETTE.copy()
    for key in palette:
        value = document.get(key)
        if isinstance(value, str) and HEX_COLOR.fullmatch(value):
            palette[key] = value[:7]
    if document.get('material') in {'sea_glass', 'cloud', 'y2k', 'y2k_v2', 'y2k_light', 'y2k_air', 'dot_mono', 'dot_spectrum'}:
        palette['material'] = document['material']
    blur = document.get('blur_size', 7)
    if type(blur) is int and 0 <= blur <= 20:
        palette['blur_size'] = blur
    value = document.get('surface_opacity', 1.)
    if type(value) in (int, float) and .3 <= value <= 1:
        palette['surface_opacity'] = value
    theme = document.get("theme", "")
    if isinstance(theme, str) and re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", theme):
        palette["theme"] = theme
        if theme in CATPPUCCIN_THEMES:
            palette["surface_opacity"] = 1.
    icon_shell_dir = document.get("icon_shell_dir")
    if isinstance(icon_shell_dir, str) and icon_shell_dir.startswith("/"):
        palette["icon_shell_dir"] = icon_shell_dir
    from shell_typography import register
    register(palette)
    from shell_inlay import lighting
    lighting.update(palette)
    return palette


def read_state(path: Path, fallback: str) -> str:
    try:
        if path.is_symlink() or not path.is_file():
            return fallback
        return path.read_text(encoding="utf-8").splitlines()[0].strip()
    except (OSError, IndexError):
        return fallback


def load_launch_history(path: Path) -> dict[str, int]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(document, dict):
        return {}
    return {
        app_id: timestamp
        for app_id, timestamp in document.items()
        if isinstance(app_id, str) and isinstance(timestamp, int) and timestamp >= 0
    }


def _application_dirs_stamp() -> tuple[tuple[str, int], ...]:
    dirs: list[Path] = [
        Path.home() / ".local/share/applications",
        Path.home() / ".local/share/kanso/plugins",
    ]
    data_home = os.environ.get("XDG_DATA_HOME", "").strip()
    if data_home:
        dirs.append(Path(data_home) / "applications")
    for base in os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share").split(":"):
        if base.strip():
            dirs.append(Path(base.strip()) / "applications")
    stamp: list[tuple[str, int]] = []
    seen: set[str] = set()
    for d in dirs:
        key = str(d)
        if key in seen:
            continue
        seen.add(key)
        try:
            st = d.stat()
            stamp.append((key, st.st_mtime_ns))
        except OSError:
            stamp.append((key, 0))
    return tuple(stamp)


# Transitive Arch/Qt/OpenJDK plumbing and CLI-only entries that clutter a GUI app launcher.
HIDDEN_LAUNCHER_APP_IDS: frozenset[str] = frozenset({
    "assistant.desktop",
    "avahi-discover.desktop",
    "blueman-manager.desktop",
    "bssh.desktop",
    "bvnc.desktop",
    "cmake-gui.desktop",
    "designer.desktop",
    "htop.desktop",
    "kvantummanager.desktop",
    "linguist.desktop",
    "lstopo.desktop",
    "nm-connection-editor.desktop",
    "org.gnupg.pinentry-qt.desktop",
    "org.pulseaudio.pavucontrol.desktop",
    "pavucontrol.desktop",
    "qdbusviewer.desktop",
    "qt6ct.desktop",
    "qv4l2.desktop",
    "qvidcap.desktop",
    "r.desktop",
    "tuned-gui.desktop",
    "uxterm.desktop",
    "vim.desktop",
    "xgps.desktop",
    "xgpsspeed.desktop",
    "xterm.desktop",
})

HIDDEN_LAUNCHER_APP_PREFIXES: tuple[str, ...] = (
    "java-",
    "jconsole-",
    "jshell-",
)


def _is_hidden_launcher_app(app_id: str, user_overrides_dir: Path) -> bool:
    """Return True when a desktop entry is known launcher clutter without a user override."""
    if not app_id:
        return True
    # Respect an explicit user override file in ~/.local/share/applications/.
    if (user_overrides_dir / app_id).exists():
        return False
    lowered = app_id.casefold()
    if lowered in HIDDEN_LAUNCHER_APP_IDS:
        return True
    return any(lowered.startswith(prefix) for prefix in HIDDEN_LAUNCHER_APP_PREFIXES)


def load_applications() -> list[ApplicationEntry]:
    entries: list[ApplicationEntry] = []
    seen: set[str] = set()
    apps = Gio.AppInfo.get_all()
    # A branch preview can add applications before its desktop entries are stowed.
    installed = {app.get_id() for app in apps}
    import kanso_paths
    overrides = Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local/share') / 'applications'
    packaged = kanso_paths.config_dir('kanso') / '.local/share/applications'
    for path in packaged.glob('org.kanso_os.*.desktop'):
        if path.name in installed or (overrides / path.name).exists():
            continue
        try:
            app = Gio.DesktopAppInfo.new_from_filename(str(path))
        except (TypeError, GLib.Error):
            continue
        if app is not None:
            apps.append(app)
    for app in apps:
        try:
            app_id = app.get_id() or ""
            name = app.get_display_name() or app.get_name() or ""
            if not name or not app.should_show() or app_id in seen or _is_hidden_launcher_app(app_id, overrides):
                continue
            seen.add(app_id)
            detail = app.get_description() or ""
            try:
                terminal = bool(app.get_boolean("Terminal"))
            except (AttributeError, TypeError):
                terminal = False
            entries.append(
                ApplicationEntry(
                    app=app,
                    app_id=app_id,
                    name=name,
                    detail=detail,
                    searchable=f"{name}\n{detail}\n{app_id}".casefold(),
                    terminal=terminal,
                    commandline=app.get_commandline() or app.get_executable() or "",
                )
            )
        except (AttributeError, GLib.Error):
            continue
    from desktop_plugins import Registry
    for action in Registry().actions():
        entries.append(ApplicationEntry(app=None, app_id='kanso-plugin:' + action['plugin'] + ':' + action['id'],
            name=action['name'], detail='Plugin · ' + action['plugin'], searchable=(action['name'] + ' plugin ' + action['plugin']).casefold(),
            terminal=False, commandline='', plugin=(action['plugin'], action['id'])))
    return sorted(entries, key=lambda entry: entry.name.casefold())


def load_themes(themes_dir: Path, state_dir: Path) -> tuple[list[ThemeEntry], str]:
    mode = read_state(state_dir / "appearance-mode", "dark")
    if mode not in {"dark", "light"}:
        mode = "dark"
    active = normalize_theme_id(read_state(state_dir / "active-theme", ""))
    entries: list[ThemeEntry] = []
    ungrouped: list[ThemeEntry] = []
    palette_keys = ("bg", "surface", "elevated", "fg", "primary")
    try:
        directories = sorted(themes_dir.iterdir(), key=lambda path: path.name.casefold())
    except OSError:
        directories = []
    directories += sorted((state_dir / 'themes').glob('*'))
    seen: set[str] = set()
    categorized_keys = {key: cat_id for cat_id, meta in THEME_CATEGORIES.items() for key in meta["keys"]}
    grouped_entries: dict[str, dict[str, ThemeEntry]] = {cat_id: {} for cat_id in THEME_CATEGORIES}
    for directory in directories:
        if directory.name in RETIRED_THEMES:
            continue
        if not directory.is_dir() or not SAFE_THEME.fullmatch(directory.name) or directory.name in seen:
            continue
        seen.add(directory.name)
        palette_path = directory / ("palette-light.toml" if mode == "light" else "palette.toml")
        try:
            with palette_path.open("rb") as handle:
                palette = tomllib.load(handle)["styling"]["palette"]
            colors = tuple(palette[key][:7] for key in palette_keys)
        except (OSError, KeyError, TypeError, tomllib.TOMLDecodeError):
            continue
        if not all(HEX_COLOR.fullmatch(color) for color in colors):
            continue
        label = BUILTINS.get(directory.name) or directory.name.replace("_", " ").title()
        entry = ThemeEntry(
            name=directory.name,
            label=label,
            colors=colors,
            active=directory.name == active,
            wallpaper=theme_wallpaper(directory, mode),
        )
        if directory.name in categorized_keys:
            grouped_entries[categorized_keys[directory.name]][directory.name] = entry
        else:
            ungrouped.append(entry)

    for cat_id, meta in THEME_CATEGORIES.items():
        cat_entries = grouped_entries[cat_id]
        if not cat_entries:
            continue
        keys = meta["keys"]
        variants = meta["variants"]
        title = meta["title"]
        default_sub = next(cat_entries[k] for k in keys if k in cat_entries)
        active_variant = variants.get(active)
        cat_label = f"{title} ({active_variant})" if active_variant else title
        entries.append(
            ThemeEntry(
                name=cat_id,
                label=cat_label,
                colors=default_sub.colors,
                wallpaper=default_sub.wallpaper,
                active=active in keys,
                is_category=True,
                detail="",
            )
        )
        for key in keys:
            if key in cat_entries:
                sub = cat_entries[key]
                entries.append(
                    ThemeEntry(
                        name=sub.name,
                        label=variants.get(key, sub.label),
                        colors=sub.colors,
                        active=sub.active,
                        parent_category=cat_id,
                        detail="",
                        wallpaper=sub.wallpaper,
                    )
                )
    return entries + ungrouped, mode


def power_entries(state_dir: Path, script_dir: Path) -> list[PowerEntry]:
    import kanso_paths
    entries: list[PowerEntry] = []
    if not kanso_paths.is_live_session():
        entries.append(
            PowerEntry(
                "Lock",
                "Secure this session",
                "system-lock-screen-symbolic",
                ("hyprlock", "--config", str(state_dir / "hyprlock.conf")),
                False,
                "L",
            )
        )
    entries.extend([
        PowerEntry(
            "Suspend",
            "Sleep until you return",
            "weather-clear-night-symbolic",
            (str(script_dir / "power_transition.sh"), "suspend"),
            False,
            "S",
        ),
        PowerEntry(
            "Hibernate",
            "Save the session to disk",
            "drive-harddisk-symbolic",
            (str(script_dir / "power_transition.sh"), "hibernate"),
            False,
            "H",
        ),
        PowerEntry(
            "Logout",
            "End the Hyprland session",
            "system-log-out-symbolic",
            ("hyprctl", "dispatch", "hl.dsp.exit()"),
            True,
            "O",
        ),
        PowerEntry(
            "Reboot",
            "Restart this computer",
            RESTART_ICON,
            (str(script_dir / "power_transition.sh"), "reboot"),
            True,
            "R",
        ),
        PowerEntry(
            "Shutdown",
            "Power off this computer",
            SHUTDOWN_ICON,
            (str(script_dir / "power_transition.sh"), "shutdown"),
            True,
            "P",
        ),
    ])
    return entries


class KansoMenu(Gtk.Application):
    def __init__(self, arguments: argparse.Namespace) -> None:
        ids = {
            "applications": "org.kanso_os.AppLauncher",
            "themes": "org.kanso_os.ThemePicker",
            "commands": "org.kanso_os.CommandPalette",
            "power": "org.kanso_os.PowerMenu",
        }
        super().__init__(application_id=ids[arguments.menu])
        self.arguments = arguments
        self.palette = load_palette(arguments.theme)
        self.mode = ""
        self.auto_enabled = read_state(arguments.state_dir / "auto-appearance", "disabled") == "enabled"
        self.app_history_path = arguments.state_dir / "app-launch-history.json"
        self.app_history = load_launch_history(self.app_history_path)
        try:
            _parsed, terminal_argv = GLib.shell_parse_argv(arguments.terminal)
        except GLib.Error:
            terminal_argv = []
        self.terminal_argv = list(terminal_argv) or ["kitty"]
        # Entry discovery happens only in the process that owns the GTK
        # application. Remote hotkey clients therefore never rescan desktop
        # files before activating the already-warm launcher.
        self.entries: list[Any] = []
        self.rows: dict[Gtk.ListBoxRow, Any] = {}
        self.expanded_categories: dict[str, bool] = {}
        self.query = ""
        self.theme_preview_worker = (
            ThreadPoolExecutor(max_workers=2, thread_name_prefix="theme-preview")
            if arguments.menu == "themes" else None
        )
        self.listbox = Gtk.ListBox()
        self.scroller: Gtk.ScrolledWindow | None = None
        self.empty_state: Gtk.Label | None = None
        self._command_executing = False
        self._motion_bindings: list = []
        self.status = Gtk.Label()
        self.window: Gtk.ApplicationWindow | None = None
        self.search: Gtk.Entry | None = None
        self.search_icons: list[Gtk.DrawingArea] = []
        self.css_provider: Gtk.CssProvider | None = None
        self.cursor_attempts = 0
        self.warm_consumed = False
        self.held = False
        self._suppress_scroll = False
        self._apps_stamp: tuple[tuple[str, int], ...] = ()
        self.armed_power_row: Gtk.ListBoxRow | None = None
        self.pending_power_entry: PowerEntry | None = None
        self.power_confirm_scrim: Gtk.Box | None = None
        self.power_confirm_icon: Gtk.Image | None = None
        self.power_confirm_title: Gtk.Label | None = None
        self.power_confirm_detail: Gtk.Label | None = None
        self.power_confirm_action: Gtk.Button | None = None
        self.power_confirm_cancel: Gtk.Button | None = None
        self.hint_label: Gtk.Label | None = None
        self.mode_button: Gtk.Button | None = None
        self.mode_segments: dict[str, Gtk.Widget] = {}
        self.auto_button: Gtk.ToggleButton | None = None
        self._theme_worker_lock = threading.Lock()
        self._theme_worker_running = False
        self._pending_theme_request: tuple[list[str], bool, int] | None = None
        self._theme_request_id = 0

        if arguments.menu in {"applications", "commands"}:
            dismiss = Gio.SimpleAction.new("dismiss", None)
            dismiss.connect("activate", lambda *_: self.dismiss())
            self.add_action(dismiss)

    def do_activate(self) -> None:
        if self.window is not None:
            if self.window.get_mapped():
                from shell_placement import recall
                if recall(self.get_application_id()):
                    self.present_window()
                    return
                self.dismiss(from_remote=True)
            else:
                self.present_window()
            return

        if self.arguments.menu == "applications":
            self._apps_stamp = _application_dirs_stamp()
            self.entries = load_applications()
        elif self.arguments.menu == "themes":
            self.entries, self.mode = load_themes(self.arguments.themes_dir, self.arguments.state_dir)
            self.active_theme = normalize_theme_id(read_state(self.arguments.state_dir / "active-theme", ""))
        elif self.arguments.menu == "commands":
            import kanso_paths

            self.entries = load_shortcuts(kanso_paths.share_root())
        else:
            self.entries = power_entries(self.arguments.state_dir, Path(__file__).resolve().parent)

        gtk_settings = Gtk.Settings.get_default()
        if gtk_settings is not None:
            gtk_settings.set_property("gtk-hint-font-metrics", True)
            gtk_settings.set_property("gtk-error-bell", False)

        self.install_css()
        dimensions = {
            "applications": (760, 620),
            "themes": (800, 700),
            "commands": (620, 560),
            "power": (456, 480),
        }
        title, subtitle, placeholder = {
            "applications": ("Applications", "", "Search applications and agents…"),
            "themes": ("Themes", "", "Search themes…"),
            "commands": ("Command Palette", "", "Search commands"),
            "power": ("Power", "", ""),
        }[self.arguments.menu]

        window = Gtk.ApplicationWindow(application=self)
        window.set_title(title)
        window.set_default_size(*dimensions[self.arguments.menu])
        min_w, min_h = (424, 476) if self.arguments.menu == "power" else (400, 420)
        window.set_size_request(min_w, min_h)
        window.set_decorated(False)
        window.set_resizable(self.arguments.menu != "power")
        window.connect("close-request", self.on_close_request)
        self.window = window
        from native_material_client import attach
        if self.palette.get('material') not in {'sea_glass', 'cloud', 'y2k', 'y2k_v2', 'y2k_light', 'y2k_air', 'dot_mono', 'dot_spectrum'}:
            attach(window, theme=self.palette.get("theme"))

        keyboard = Gtk.EventControllerKey()
        keyboard.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keyboard.connect("key-pressed", self.on_key_pressed)
        window.add_controller(keyboard)

        overlay = Gtk.Overlay()
        overlay.set_hexpand(True)
        overlay.set_vexpand(True)
        window.set_child(overlay)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        root.add_css_class("menu-root")
        root.add_css_class(f"{self.arguments.menu}-menu")
        overlay.set_child(root)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        header.set_vexpand(False)
        if self.arguments.menu == "commands":
            from shell_motion import bind_reduced_motion_class

            self._motion_bindings.append(bind_reduced_motion_class(window))
        if self.arguments.menu not in {"applications", "commands"}:
            heading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            heading.set_valign(Gtk.Align.CENTER)
            from shell_inlay import Label
            title_label = Label(label=title, xalign=0)
            title_label.add_css_class("title")
            heading.append(title_label)
            if subtitle:
                subtitle_label = Gtk.Label(label=subtitle, xalign=0)
                subtitle_label.add_css_class("subtitle")
                heading.append(subtitle_label)
            heading.set_hexpand(self.arguments.menu == "power")
            header.append(heading)

        search = None
        if self.arguments.menu != "power":
            from shell_material import configure_search_focus
            search_shell, search = self.make_search_field(placeholder)
            header.append(search_shell)
            self.search = search
            if self.arguments.menu == "commands" and hasattr(search, "set_accessible_label"):
                search.set_accessible_label(placeholder)
            configure_search_focus(window, search_shell, search)

        if self.arguments.menu == "themes":
            header.append(self.make_auto_toggle())
            header.append(self.make_mode_indicator())
        elif self.arguments.menu == "power":
            from shell_material import make_close_button
            header.append(make_close_button(self.dismiss))
        root.append(header)

        self.listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.listbox.set_activate_on_single_click(True)
        self.listbox.set_filter_func(self.filter_row)
        if self.arguments.menu == "applications":
            self.listbox.set_sort_func(self.compare_application_rows)
        elif self.arguments.menu == "commands":
            self.listbox.set_sort_func(self.compare_command_rows)
        elif self.arguments.menu == "power":
            self.listbox.set_header_func(self.power_header_func)
        if self.arguments.menu == "commands":
            self.listbox.set_header_func(self.command_header_func)
        self.listbox.connect("row-activated", self.activate_row)
        self.listbox.add_css_class("menu-list")
        for entry in self.entries:
            row = self.make_row(entry)
            self.rows[row] = entry
            self.listbox.append(row)
        if self.arguments.menu == "themes":
            self.sync_theme_row_indicators()

        empty = Gtk.Label(label="Nothing matches that search.", xalign=0)
        empty.add_css_class("empty-state")
        self.empty_state = empty
        self.listbox.set_placeholder(empty)
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(
            Gtk.PolicyType.NEVER,
            Gtk.PolicyType.NEVER if self.arguments.menu == "power" else Gtk.PolicyType.AUTOMATIC,
        )
        scroller.set_overlay_scrolling(False)
        scroller.set_vexpand(True)
        v_adj = scroller.get_vadjustment()
        if v_adj is not None:
            v_adj.connect("value-changed", self.on_vadjustment_changed)
        scroller.set_child(self.listbox)
        from shell_motion import attach_smooth_scroll
        attach_smooth_scroll(scroller)
        root.append(scroller)
        self.scroller = scroller

        if self.arguments.menu == "commands":
            # No footer row: suggested commands, a gap, then the rest share
            # one list. This status line stays hidden until a display-only
            # action needs to explain itself, so it costs no row height.
            self.status.set_xalign(0)
            self.status.set_hexpand(True)
            self.status.set_ellipsize(Pango.EllipsizeMode.END)
            self.status.set_single_line_mode(True)
            self.status.add_css_class("status")
            self.status.set_visible(False)
            root.insert_child_after(self.status, header)
        elif self.arguments.menu != "power":
            footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            self.status.set_xalign(0)
            self.status.set_hexpand(True)
            self.status.add_css_class("status")
            if self.arguments.menu == "themes":
                self.theme_progress = Gtk.Spinner(visible=False, valign=Gtk.Align.CENTER)
                footer.append(self.theme_progress)
            footer.append(self.status)
            if self.arguments.menu == "applications":
                hint = Gtk.Label(label="Enter to launch · Esc to close", xalign=1)
                hint.add_css_class("hint")
                self.hint_label = hint
                footer.append(hint)
            root.append(footer)
        else:
            self.build_power_confirmation_modal(overlay)

        visible = self.visible_rows()
        if visible:
            self.listbox.select_row(visible[0])
        self.refresh_status()
        if self.arguments.menu in PERSISTENT_MENUS:
            self.hold()
            self.held = True
            if self.arguments.warm and not self.warm_consumed:
                self.warm_consumed = True
                return
        self.warm_consumed = True
        self.present_window()

    def power_header_func(self, row: Gtk.ListBoxRow, before: Gtk.ListBoxRow | None) -> None:
        if before is None:
            row.set_header(None)
            return
        entry = self.rows.get(row)
        prev = self.rows.get(before)
        if isinstance(entry, PowerEntry) and isinstance(prev, PowerEntry) and entry.danger and not prev.danger:
            group = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            group.add_css_class("power-group-header")
            divider = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
            divider.add_css_class("power-divider")
            label = Gtk.Label(label="SESSION EXIT", xalign=0)
            label.add_css_class("power-section-label")
            group.append(divider)
            group.append(label)
            row.set_header(group)
        else:
            row.set_header(None)

    def command_header_func(self, row: Gtk.ListBoxRow, before: Gtk.ListBoxRow | None) -> None:
        """Half-row gap between the suggested commands and the rest."""
        if before is None or getattr(self, "query", ""):
            row.set_header(None)
            return
        entry = self.rows.get(row)
        previous = self.rows.get(before)
        if (
            isinstance(entry, DesktopEntry)
            and isinstance(previous, DesktopEntry)
            and entry.name not in SUGGESTED_COMMANDS
            and previous.name in SUGGESTED_COMMANDS
        ):
            gap = Gtk.Box()
            gap.set_size_request(-1, 19)
            gap.add_css_class("command-gap")
            row.set_header(gap)
        else:
            row.set_header(None)

    def build_power_confirmation_modal(self, overlay: Gtk.Overlay) -> None:
        scrim = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        scrim.add_css_class("modal-scrim")
        scrim.set_hexpand(True)
        scrim.set_vexpand(True)
        scrim.set_halign(Gtk.Align.FILL)
        scrim.set_valign(Gtk.Align.FILL)
        scrim.set_visible(False)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        card.add_css_class("modal-card")
        card.set_halign(Gtk.Align.CENTER)
        card.set_valign(Gtk.Align.CENTER)
        card.set_size_request(340, -1)

        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        icon_badge = Gtk.Box(valign=Gtk.Align.START, halign=Gtk.Align.CENTER)
        icon_badge.add_css_class("modal-icon-badge")
        modal_icon = Gtk.Image.new_from_icon_name("system-shutdown-symbolic")
        modal_icon.set_pixel_size(18)
        modal_icon.set_halign(Gtk.Align.CENTER)
        modal_icon.set_valign(Gtk.Align.CENTER)
        modal_icon.set_hexpand(True)
        modal_icon.set_vexpand(True)
        icon_badge.append(modal_icon)
        head.append(icon_badge)

        text_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        text_col.set_hexpand(True)
        title = Gtk.Label(label="", xalign=0)
        title.add_css_class("modal-title")
        detail = Gtk.Label(label="", xalign=0)
        detail.set_wrap(True)
        detail.set_max_width_chars(32)
        detail.add_css_class("modal-detail")
        text_col.append(title)
        text_col.append(detail)
        head.append(text_col)
        card.append(head)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        actions.set_halign(Gtk.Align.END)
        actions.set_margin_top(4)
        cancel = Gtk.Button(label="Cancel")
        cancel.add_css_class("modal-cancel")
        cancel.connect("clicked", lambda *_: self.close_power_confirmation())
        confirm = Gtk.Button(label="Confirm")
        confirm.add_css_class("modal-danger")
        confirm.connect("clicked", lambda *_: self.confirm_pending_power())
        actions.append(cancel)
        actions.append(confirm)
        card.append(actions)

        holder = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        holder.set_hexpand(True)
        holder.set_vexpand(True)
        holder.set_halign(Gtk.Align.CENTER)
        holder.set_valign(Gtk.Align.CENTER)
        holder.append(card)
        scrim.append(holder)
        overlay.add_overlay(scrim)

        scrim_click = Gtk.GestureClick()
        scrim_click.set_button(1)
        scrim_click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)

        def on_scrim_pressed(_gesture, _n_press, x: float, y: float) -> None:
            ok, bounds = card.compute_bounds(scrim)
            if ok and not (
                bounds.get_x() <= x <= bounds.get_x() + bounds.get_width()
                and bounds.get_y() <= y <= bounds.get_y() + bounds.get_height()
            ):
                self.close_power_confirmation()

        scrim_click.connect("pressed", on_scrim_pressed)
        scrim.add_controller(scrim_click)

        self.power_confirm_scrim = scrim
        self.power_confirm_icon = modal_icon
        self.power_confirm_title = title
        self.power_confirm_detail = detail
        self.power_confirm_action = confirm
        self.power_confirm_cancel = cancel

    def open_power_confirmation(self, entry: PowerEntry) -> None:
        self.pending_power_entry = entry
        if self.power_confirm_icon is not None:
            self.power_confirm_icon.set_from_icon_name(entry.icon)
        titles = {
            "Logout": "Log out of session?",
            "Reboot": "Reboot computer?",
            "Shutdown": "Shut down computer?",
        }
        if self.power_confirm_title is not None:
            self.power_confirm_title.set_text(titles.get(entry.name, f"{entry.name}?"))
        if self.power_confirm_detail is not None:
            self.power_confirm_detail.set_text(f"{entry.detail}. Unsaved work may be lost.")
        if self.power_confirm_action is not None:
            self.power_confirm_action.set_label(entry.name)
        if self.power_confirm_scrim is not None:
            self.power_confirm_scrim.set_visible(True)
        if self.power_confirm_action is not None:
            self.power_confirm_action.grab_focus()

    def close_power_confirmation(self) -> None:
        self.pending_power_entry = None
        if self.power_confirm_scrim is not None:
            self.power_confirm_scrim.set_visible(False)
        if self.window is not None:
            self.window.set_focus(None)

    def confirm_pending_power(self) -> None:
        entry = self.pending_power_entry
        self.close_power_confirmation()
        if entry is None:
            return
        self.execute_power_entry(entry)

    def execute_power_entry(self, entry: PowerEntry) -> None:
        try:
            from desktop_launch import launch
            launch(list(entry.command))
            self.dismiss()
        except RuntimeError as error:
            self.status.set_text(f"Could not run action: {error}")
        except OSError as error:
            self.status.set_text(f"Could not run action: {error.strerror}")

    def disarm_power_row(self) -> None:
        self.close_power_confirmation()
        self.armed_power_row = None

    @staticmethod
    def _resolve_store_fallback_icon(app: Any, icon: Any) -> Path | None:
        """Fall back to bundled official Kanso Store SVGs when the active theme lacks an app icon."""
        candidates: list[str] = []
        if isinstance(icon, Gio.ThemedIcon):
            candidates.extend(n for n in (icon.get_names() or ()) if n)
        elif isinstance(icon, Gio.FileIcon):
            gfile = icon.get_file()
            if gfile is not None and gfile.get_path():
                candidates.append(Path(gfile.get_path()).stem)
        if app is not None and app.get_id():
            candidates.append(app.get_id().removesuffix(".desktop"))
        if not candidates:
            return None

        # Check exact stems first, then reverse-map through kanso_store.SYSTEM_ICON_NAMES.
        expanded = list(dict.fromkeys(candidates))
        try:
            import kanso_store  # noqa: PLC0415

            reverse_map: dict[str, str] = {}
            for store_id, names in kanso_store.SYSTEM_ICON_NAMES.items():
                for name in names:
                    reverse_map.setdefault(name.lower(), store_id)
            for name in list(expanded):
                mapped = reverse_map.get(name.lower())
                if mapped and mapped not in expanded:
                    expanded.append(mapped)
        except Exception:
            pass

        roots = (Path(__file__).resolve().parent.parent / "assets" / "icons" / "store", Path("/usr/share/kanso/icons/store"))
        for root in roots:
            if not root.is_dir():
                continue
            for stem in expanded:
                candidate = root / f"{stem}.svg"
                if candidate.is_file():
                    return candidate
        return None

    def make_row(self, entry: Any) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.set_activatable(True)
        pointer = Gtk.EventControllerMotion()

        def on_pointer_enter(*_args) -> None:
            if self.arguments.menu == "power" and getattr(self, "pending_power_entry", None) is not None:
                return
            self.listbox.select_row(row)

        pointer.connect("enter", on_pointer_enter)
        row.add_controller(pointer)
        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        content.add_css_class("row-content")

        if isinstance(entry, ApplicationEntry):
            icon = entry.app.get_icon() if entry.app is not None else Gio.ThemedIcon.new("utilities-terminal-symbolic")
            display = Gdk.Display.get_default()
            icon_theme = Gtk.IconTheme.get_for_display(display) if display is not None else None
            # When a .desktop entry points to a raw file path (e.g. ~/.local/share/icons/hicolor/.../openclaw.svg),
            # prefer a themed icon from the active icon pack (such as WhiteSur / kanso-custom) if one matches.
            if isinstance(icon, Gio.FileIcon) and icon_theme is not None:
                candidates = []
                gfile = icon.get_file()
                if gfile is not None and gfile.get_path():
                    candidates.append(Path(gfile.get_path()).stem)
                if entry.app is not None and entry.app.get_id():
                    candidates.append(entry.app.get_id().removesuffix(".desktop"))
                for name in candidates:
                    if name and icon_theme.has_icon(name):
                        icon = Gio.ThemedIcon.new(name)
                        break
            # Fallback: when the active icon theme has no icon for this app, use the
            # bundled official Kanso Store SVG if one exists.
            has_themed_match = False
            if isinstance(icon, Gio.ThemedIcon) and icon_theme is not None:
                has_themed_match = any(icon_theme.has_icon(n) for n in (icon.get_names() or ()))
            elif isinstance(icon, Gio.FileIcon):
                gfile = icon.get_file()
                has_themed_match = bool(gfile is not None and gfile.query_exists(None))
            if not has_themed_match:
                fallback_svg = self._resolve_store_fallback_icon(entry.app, icon)
                if fallback_svg is not None:
                    icon = Gio.FileIcon.new(Gio.File.new_for_path(str(fallback_svg)))
            image = Gtk.Image.new_from_gicon(icon) if icon is not None else Gtk.Image.new_from_icon_name("application-x-executable-symbolic")
            image.set_pixel_size(34)
            image.add_css_class("app-icon")
            content.append(image)
            labels = self.make_labels(entry.name, entry.detail)
            content.append(labels)
        elif isinstance(entry, ThemeEntry):
            if entry.parent_category:
                row.add_css_class("sub-theme-row")
                content.set_margin_start(82)
            elif entry.is_category:
                row.add_css_class("category-row")
                content.set_margin_start(28)
                badge = Gtk.Box(valign=Gtk.Align.CENTER)
                badge.add_css_class("category-badge")
                arrow = Gtk.Image(pixel_size=14)
                arrow.add_css_class("category-arrow")
                badge.append(arrow)
                row._category_arrow = arrow
                content.append(badge)
            else:
                content.set_margin_start(66)
            marker = Gtk.Label(label="●", visible=False, valign=Gtk.Align.CENTER)
            marker.add_css_class("active-marker")
            row._active_marker = marker
            labels = self.make_labels(entry.label, entry.detail, active_marker=marker)
            labels.set_valign(Gtk.Align.CENTER)
            if entry.is_category:
                row._category_title = labels._title_label
            content.append(labels)
            if entry.toggle_mode:
                toggle = Gtk.Image.new_from_icon_name("weather-clear-night-symbolic" if self.mode == "light" else "weather-clear-symbolic")
                toggle.add_css_class("theme-toggle-icon")
                content.append(toggle)
                row.add_css_class("mode-toggle")
            else:
                preview = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5, hexpand=False)
                preview.set_valign(Gtk.Align.CENTER)
                preview.set_size_request(THEME_PREVIEW_WIDTH, -1)
                row._theme_preview = preview
                self.update_theme_preview(preview, entry)
                if entry.is_category:
                    row._family_wallpaper = preview.get_first_child()
                content.append(preview)
        elif isinstance(entry, DesktopEntry):
            label_text = palette_label(entry)
            hint_text = palette_hint(entry)
            text_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            text_box.set_hexpand(True)
            text_box.set_valign(Gtk.Align.CENTER)
            title_label = Gtk.Label(label=label_text, xalign=0, valign=Gtk.Align.CENTER)
            title_label.set_ellipsize(Pango.EllipsizeMode.END)
            title_label.set_single_line_mode(True)
            title_label.set_hexpand(True)
            title_label.add_css_class("row-title")
            title_label.add_css_class("command-title")
            text_box.append(title_label)
            if hint_text:
                hint_label = Gtk.Label(label=hint_text, xalign=0, valign=Gtk.Align.CENTER)
                hint_label.set_ellipsize(Pango.EllipsizeMode.END)
                hint_label.set_single_line_mode(True)
                hint_label.add_css_class("command-hint")
                text_box.append(hint_label)
            content.append(text_box)
            keycaps = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            keycaps.set_halign(Gtk.Align.END)
            keycaps.set_valign(Gtk.Align.CENTER)
            keycaps.set_hexpand(False)
            for part in keycap_parts(entry.shortcut):
                keycap = Gtk.Label(label=part, valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER)
                keycap.add_css_class("keycap-badge")
                keycap.add_css_class("command-keycap")
                keycaps.append(keycap)
            content.append(keycaps)
            row.add_css_class("command-row")
            if hasattr(row, "set_accessible_label"):
                accessible = f"{label_text}, {entry.shortcut}" if entry.shortcut else label_text
                if hint_text:
                    accessible += f", {hint_text}"
                row.set_accessible_label(accessible)
        else:
            badge = Gtk.Box(valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER)
            badge.set_size_request(34, 34)
            badge.set_hexpand(False)
            badge.set_vexpand(False)
            badge.add_css_class("power-icon-badge")
            image = Gtk.Image.new_from_icon_name(entry.icon)
            image.set_pixel_size(18)
            image.set_halign(Gtk.Align.CENTER)
            image.set_valign(Gtk.Align.CENTER)
            image.set_hexpand(True)
            image.set_vexpand(True)
            image.add_css_class("power-icon")
            badge.append(image)
            content.append(badge)
            labels = self.make_labels(entry.name, entry.detail)
            row._orig_detail = entry.detail
            row._detail_label = getattr(labels, "_detail_label", None)
            content.append(labels)
            if entry.shortcut:
                trailing = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                trailing.set_halign(Gtk.Align.END)
                trailing.set_valign(Gtk.Align.CENTER)
                keycap = Gtk.Label(label=entry.shortcut, valign=Gtk.Align.CENTER)
                keycap.add_css_class("keycap-badge")
                trailing.append(keycap)
                content.append(trailing)
            if entry.danger:
                row.add_css_class("danger-row")
        row.set_child(content)
        return row

    @staticmethod
    def make_labels(title: str, detail: str, active_marker: Gtk.Label | None = None) -> Gtk.Box:
        labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        labels.set_hexpand(True)
        title_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        name = Gtk.Label(label=title, xalign=0)
        name.set_ellipsize(Pango.EllipsizeMode.END)
        name.set_single_line_mode(True)
        name.add_css_class("row-title")
        labels._title_label = name
        title_box.append(name)
        if active_marker is not None:
            title_box.append(active_marker)
        labels.append(title_box)
        if detail:
            description = Gtk.Label(label=detail, xalign=0)
            description.set_ellipsize(Pango.EllipsizeMode.END)
            description.set_single_line_mode(True)
            description.add_css_class("row-detail")
            labels._detail_label = description
            labels.append(description)
        return labels

    def make_mode_indicator(self) -> Gtk.Button:
        button = Gtk.Button()
        button.set_focusable(True)
        button.set_hexpand(False)
        button.set_vexpand(False)
        button.set_halign(Gtk.Align.END)
        button.set_valign(Gtk.Align.CENTER)
        button.add_css_class("mode-indicator")
        button.add_css_class("mode-toggle-button")
        next_mode = "dark" if self.mode == "light" else "light"
        button.set_tooltip_text(f"Switch to {next_mode} mode")
        track = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=3)
        track.set_homogeneous(True)
        track.set_hexpand(False)
        track.set_vexpand(False)
        track.set_halign(Gtk.Align.CENTER)
        track.set_valign(Gtk.Align.CENTER)
        track.add_css_class("mode-switch-track")
        self.mode_segments = {}
        for seg_mode, icon_name in (("light", "kanso-sun-symbolic"), ("dark", "kanso-moon-symbolic")):
            seg = Gtk.CenterBox()
            seg.set_hexpand(False)
            seg.set_vexpand(False)
            seg.set_halign(Gtk.Align.CENTER)
            seg.set_valign(Gtk.Align.CENTER)
            seg.set_size_request(44, 32)
            seg.add_css_class("mode-segment")
            if self.mode == seg_mode:
                seg.add_css_class("active")
            icon = Gtk.Image.new_from_icon_name(icon_name)
            icon.set_pixel_size(18)
            icon.set_halign(Gtk.Align.CENTER)
            icon.set_valign(Gtk.Align.CENTER)
            icon.set_hexpand(False)
            icon.set_vexpand(False)
            seg.set_center_widget(icon)
            self.mode_segments[seg_mode] = seg
            track.append(seg)
        button.set_child(track)
        button.connect("clicked", self.on_mode_clicked)
        self.mode_button = button
        return button

    def sync_mode_indicator(self) -> None:
        next_mode = "dark" if self.mode == "light" else "light"
        if self.mode_button is not None:
            self.mode_button.set_tooltip_text(f"Switch to {next_mode} mode")
        for seg_mode, seg in self.mode_segments.items():
            if self.mode == seg_mode:
                seg.add_css_class("active")
            else:
                seg.remove_css_class("active")

    def sync_theme_row_indicators(self) -> None:
        active = getattr(self, "active_theme", "")
        visible_active_parent = next(
            (
                entry.parent_category
                for row, entry in self.rows.items()
                if isinstance(entry, ThemeEntry)
                and entry.parent_category
                and entry.name == active
                and self.filter_row(row)
            ),
            None,
        )
        for row, entry in self.rows.items():
            if not isinstance(entry, ThemeEntry):
                continue
            if entry.is_category:
                family = THEME_CATEGORIES[entry.name]
                expanded = self.expanded_categories.get(entry.name, False)
                variant = family["variants"].get(active)
                show_active = bool(variant) and not expanded and visible_active_parent != entry.name
                title = family["title"]
                row._category_title.set_text(f"{title} ({variant})" if show_active else title)
                row._category_arrow.set_from_icon_name("go-down-symbolic" if expanded else "go-next-symbolic")
                wallpaper = getattr(row, "_family_wallpaper", None)
                if wallpaper is not None:
                    wallpaper.set_visible(not expanded)
            else:
                show_active = entry.name == active and (
                    not entry.parent_category or visible_active_parent == entry.parent_category
                )
            row._active_marker.set_visible(show_active)
            if show_active:
                row.add_css_class("active-theme")
            else:
                row.remove_css_class("active-theme")

    def run_theme_switch(self, command: list[str], target_theme: str | None = None, disable_auto: bool = False, toggling_mode: bool = False) -> None:
        self._theme_request_id += 1
        request_id = self._theme_request_id
        if target_theme:
            label = BUILTINS.get(target_theme, target_theme.replace("_", " ").title())
            self.status.set_text(f"Applying {label}")
        elif toggling_mode:
            self.status.set_text("Applying appearance")
        self.theme_progress.set_visible(True)
        self.theme_progress.start()
        if toggling_mode:
            self.mode = "dark" if self.mode == "light" else "light"
            self.sync_mode_indicator()
        if disable_auto and self.auto_enabled:
            self.auto_enabled = False
            if self.auto_button is not None:
                self._reverting_auto = True
                self.auto_button.set_active(False)
                self._reverting_auto = False
                dot = getattr(self.auto_button, "_auto_dot", None)
                label = getattr(self.auto_button, "_auto_label", None)
                if dot is not None:
                    dot.set_text("○")
                if label is not None:
                    label.set_text("Auto off")
                self.auto_button.set_tooltip_text("Enable automatic light mode by day and dark mode by night")

        with self._theme_worker_lock:
            self._pending_theme_request = (list(command), bool(disable_auto), request_id)
            if self._theme_worker_running:
                return
            self._theme_worker_running = True

        def worker() -> None:
            while True:
                with self._theme_worker_lock:
                    request = self._pending_theme_request
                    self._pending_theme_request = None
                    if request is None:
                        self._theme_worker_running = False
                        return
                cmd, should_disable_auto, request_id = request
                error_msg = ""
                rc = 0
                try:
                    if should_disable_auto and self.arguments.scheduler is not None:
                        subprocess.run(
                            [str(self.arguments.scheduler), "--disable"],
                            check=False,
                            capture_output=True,
                            timeout=5,
                        )
                    result = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=60)
                    rc = result.returncode
                    if rc != 0:
                        error_msg = (result.stderr or result.stdout or "").strip().splitlines()[-1] if (result.stderr or result.stdout or "").strip() else f"exit code {rc}"
                except subprocess.TimeoutExpired:
                    rc = 1
                    error_msg = "theme switch timed out"
                except (OSError, subprocess.SubprocessError) as exc:
                    rc = 1
                    error_msg = getattr(exc, "strerror", None) or str(exc)
                GLib.idle_add(self.refresh_live_theme_state, rc, error_msg, request_id)

        threading.Thread(target=worker, daemon=True).start()

    def refresh_live_theme_state(self, returncode: int = 0, error_text: str = "", request_id: int | None = None) -> bool:
        if self.window is None or (request_id is not None and request_id != self._theme_request_id):
            return GLib.SOURCE_REMOVE
        self.theme_progress.stop()
        self.theme_progress.set_visible(False)
        self.palette = load_palette(self.arguments.theme)
        self.install_css()
        fresh_entries, fresh_mode = load_themes(self.arguments.themes_dir, self.arguments.state_dir)
        self.active_theme = normalize_theme_id(read_state(self.arguments.state_dir / "active-theme", ""))
        self.mode = fresh_mode
        by_name = {entry.name: entry for entry in fresh_entries}
        for row, entry in list(self.rows.items()):
            if not isinstance(entry, ThemeEntry):
                continue
            updated = by_name.get(entry.name)
            if updated is not None:
                self.rows[row] = updated
                preview = getattr(row, "_theme_preview", None)
                if preview is not None and (updated.colors, updated.wallpaper) != (entry.colors, entry.wallpaper):
                    self.update_theme_preview(preview, updated)
                    if updated.is_category:
                        row._family_wallpaper = preview.get_first_child()
        self.sync_theme_row_indicators()
        self.sync_mode_indicator()
        if returncode != 0 and error_text:
            self.status.set_text(f"Could not apply theme: {error_text}")
        else:
            self.refresh_status()
        return GLib.SOURCE_REMOVE

    def on_mode_clicked(self, _button: Gtk.Button) -> None:
        if self.arguments.switcher is None:
            return
        self.run_theme_switch(
            [str(self.arguments.switcher), "--toggle-mode"],
            disable_auto=self.auto_enabled,
            toggling_mode=True,
        )
        if self.window is not None:
            self.window.set_focus(None)

    def make_search_field(self, placeholder: str) -> tuple[Gtk.Box, Gtk.Entry]:
        from shell_material import make_search_field
        return make_search_field(placeholder, self.on_search_changed)

    def make_auto_toggle(self) -> Gtk.ToggleButton:
        phase = ""
        next_event = ""
        try:
            auto_status = json.loads(
                (self.arguments.state_dir / "auto-appearance-status.json").read_text(encoding="utf-8")
            )
            if isinstance(auto_status, dict):
                phase = str(auto_status.get("phase", ""))
                next_event = str(auto_status.get("next_event") or "")
        except (OSError, json.JSONDecodeError):
            pass

        button = Gtk.ToggleButton()
        button.set_focusable(True)
        button.set_hexpand(False)
        button.set_vexpand(False)
        button.set_valign(Gtk.Align.CENTER)
        button.set_active(self.auto_enabled)
        button.add_css_class("auto-toggle")
        if self.auto_enabled:
            state_label = f"Auto · {phase.title()}" if phase in {"day", "night"} else "Auto on"
            tooltip = "Automatic appearance is active"
            if next_event:
                tooltip += f" · next change {next_event}"
        else:
            state_label = "Auto off"
            tooltip = "Enable automatic light mode by day and dark mode by night"
        button.set_tooltip_text(tooltip)
        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
        dot = Gtk.Label(label="●" if self.auto_enabled else "○")
        dot.add_css_class("auto-state-dot")
        label = Gtk.Label(label=state_label)
        label.add_css_class("auto-label")
        content.append(dot)
        content.append(label)
        button.set_child(content)
        button._auto_dot = dot
        button._auto_label = label
        button.connect("toggled", self.on_auto_toggled)
        self.auto_button = button
        return button

    def on_auto_toggled(self, button: Gtk.ToggleButton) -> None:
        if getattr(self, "_reverting_auto", False):
            return
        enabled = button.get_active()
        self.auto_enabled = enabled
        if self.arguments.scheduler is None:
            self._reverting_auto = True
            button.set_active(False)
            self._reverting_auto = False
            self.auto_enabled = False
            self.status.set_text("Automatic appearance utility is unavailable")
            return
        command = [str(self.arguments.scheduler), "--enable" if enabled else "--disable"]
        try:
            subprocess.Popen(command, start_new_session=True)
            dot = getattr(button, "_auto_dot", None)
            label = getattr(button, "_auto_label", None)
            if dot is not None:
                dot.set_text("●" if enabled else "○")
            if label is not None:
                label.set_text("Auto on" if enabled else "Auto off")
            button.set_tooltip_text(
                "Automatic appearance is active"
                if enabled
                else "Enable automatic light mode by day and dark mode by night"
            )
            if self.window is not None:
                self.window.set_focus(None)
        except OSError as error:
            self._reverting_auto = True
            button.set_active(not enabled)
            self._reverting_auto = False
            self.auto_enabled = not enabled
            self.status.set_text(f"Could not change automatic appearance: {error.strerror}")

    def update_theme_preview(self, box: Gtk.Box, entry: ThemeEntry) -> None:
        while (child := box.get_first_child()) is not None:
            box.remove(child)
        box.append(wallpaper_thumb(
            entry.wallpaper, fallback_color=entry.colors[1], executor=self.theme_preview_worker,
            width=THEME_PREVIEW_WIDTH, height=27 if entry.parent_category else 48,
        ))
        if not entry.parent_category:
            box.append(palette_strip(entry.colors))

    def on_vadjustment_changed(self, adj: Gtk.Adjustment) -> None:
        if getattr(self, "_suppress_scroll", False) and adj.get_value() != adj.get_lower():
            adj.set_value(adj.get_lower())

    def _unsuppress_scroll(self) -> bool:
        self._suppress_scroll = False
        return GLib.SOURCE_REMOVE

    def position_cursor(self) -> bool:
        self.cursor_attempts += 1
        if self.window is None:
            self._suppress_scroll = False
            return GLib.SOURCE_REMOVE
        self.reset_scroll()
        visible = self.visible_rows()
        if not visible:
            self._suppress_scroll = False
            return GLib.SOURCE_REMOVE
        if visible:
            self.listbox.select_row(visible[0])
        try:
            result = subprocess.run(
                ["hyprctl", "clients", "-j"],
                capture_output=True,
                text=True,
                check=False,
                timeout=1,
            )
            clients = json.loads(result.stdout) if result.returncode == 0 else []
            client = next((item for item in clients if item.get("pid") == os.getpid()), None)
            if client:
                target = visible[0]
                success, bounds = target.compute_bounds(self.window)
                if not success or bounds.get_width() <= 0 or bounds.get_height() <= 0:
                    return GLib.SOURCE_CONTINUE
                if self.scroller is not None:
                    s_success, s_bounds = self.scroller.compute_bounds(self.window)
                    if s_success and bounds.get_y() < s_bounds.get_y() - 2:
                        return GLib.SOURCE_CONTINUE
                left, top = client["at"]
                x = left + round(bounds.get_x() + bounds.get_width() / 2)
                y = top + round(bounds.get_y() + bounds.get_height() / 2)
                subprocess.run(
                    ["hyprctl", "dispatch", f'hl.dsp.cursor.move({{ x = {int(x)}, y = {int(y)} }})'],
                    check=False,
                    capture_output=True,
                    timeout=1,
                )
                self._suppress_scroll = False
                return GLib.SOURCE_REMOVE
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError, KeyError, TypeError):
            self._suppress_scroll = False
            return GLib.SOURCE_REMOVE
        if self.cursor_attempts >= 12:
            self._suppress_scroll = False
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    def reset_scroll(self) -> bool:
        if self.scroller is None:
            return GLib.SOURCE_REMOVE
        existing_anim = getattr(self, "_scroll_anim_id", None)
        if existing_anim is not None:
            GLib.source_remove(existing_anim)
            self._scroll_anim_id = None
        smooth = getattr(self.scroller, "_kanso_smooth_scroller", None)
        if smooth is not None and hasattr(smooth, "reset"):
            smooth.reset()
        self.scroller.set_kinetic_scrolling(False)
        for controller in self.scroller.observe_controllers():
            if hasattr(controller, "reset"):
                controller.reset()
        self.scroller.set_kinetic_scrolling(True)
        adj = self.scroller.get_vadjustment()
        if adj is not None:
            adj.set_value(adj.get_lower())
        hadj = self.scroller.get_hadjustment()
        if hadj is not None:
            hadj.set_value(hadj.get_lower())
        return GLib.SOURCE_REMOVE

    def _refresh_applications_if_changed(self) -> None:
        if self.arguments.menu != "applications":
            return
        stamp = _application_dirs_stamp()
        if stamp == self._apps_stamp:
            return
        self._apps_stamp = stamp
        self.entries = load_applications()
        self.rows.clear()
        child = self.listbox.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.listbox.remove(child)
            child = nxt
        for entry in self.entries:
            row = self.make_row(entry)
            self.rows[row] = entry
            self.listbox.append(row)
        self.listbox.invalidate_filter()
        self.listbox.invalidate_sort()
        self.refresh_status()

    def present_window(self) -> None:
        if self.window is None:
            return
        self._suppress_scroll = True
        if self.arguments.menu in PERSISTENT_MENUS:
            latest_palette = load_palette(self.arguments.theme)
            if latest_palette != self.palette:
                self.palette = latest_palette
                self.install_css()
        if self.arguments.menu == "power":
            self.disarm_power_row()
        if self.arguments.menu == "applications":
            self._refresh_applications_if_changed()
        elif self.arguments.menu == "commands":
            self._command_executing = False
            self.refresh_commands()
        if self.arguments.menu in {"applications", "commands"} and self.search is not None:
            self.search.set_text("")
        self.reset_scroll()
        visible = self.visible_rows()
        if visible:
            self.listbox.select_row(visible[0])
        self.cursor_attempts = 0
        self.window.present()
        if self.arguments.menu == "commands":
            self.search.grab_focus()
        else:
            self.window.set_focus(None)
            GLib.timeout_add(40, self.position_cursor)
        GLib.idle_add(self.reset_scroll)
        GLib.timeout_add(150, self._unsuppress_scroll)

    def dismiss(self, from_remote: bool = False) -> None:
        self._suppress_scroll = True
        self.reset_scroll()
        if self.arguments.menu == "power":
            self.disarm_power_row()
        if self.arguments.menu in PERSISTENT_MENUS and self.window is not None:
            self.window.set_visible(False)
            return
        if from_remote and self.window is not None:
            # Keep the owner alive just long enough for the remote activation
            # client to finish, so it cannot promote itself into a replacement.
            self.window.set_visible(False)
            GLib.timeout_add(500, self.finish_remote_dismiss)
            return
        self.quit()

    def finish_remote_dismiss(self) -> bool:
        self.quit()
        return GLib.SOURCE_REMOVE

    def on_close_request(self, _window: Gtk.ApplicationWindow) -> bool:
        if self.arguments.menu in PERSISTENT_MENUS:
            self.dismiss()
            return True
        return False

    def filter_row(self, row: Gtk.ListBoxRow) -> bool:
        entry = self.rows[row]
        if isinstance(entry, DesktopEntry):
            # The opening view always lists every command: suggested first,
            # then the rest below the gap (see command_header_func).
            return command_matches(entry, self.query) if self.query else True
        if isinstance(entry, ThemeEntry) and entry.parent_category:
            if not self.query.strip():
                return self.expanded_categories.get(entry.parent_category, False)
        return all(word in entry.searchable for word in self.query.split())

    def toggle_category(self, category_name: str) -> None:
        expanded = not self.expanded_categories.get(category_name, False)
        self.expanded_categories[category_name] = expanded
        self.sync_theme_row_indicators()
        self.listbox.invalidate_filter()
        self.refresh_status()
        if expanded:
            variants = [row for row, entry in self.rows.items()
                        if entry.parent_category == category_name and self.filter_row(row)]
            if variants:
                first = variants[0]
                self.listbox.select_row(first)
                first.grab_focus()
            self.ensure_category_visible(category_name)

    def ensure_category_visible(self, category_name: str) -> None:
        if self.scroller is None:
            return

        def do_scroll() -> bool:
            adj = self.scroller.get_vadjustment()
            if adj is None:
                return GLib.SOURCE_REMOVE
            cat_row = None
            last_sub_row = None
            for row, entry in self.rows.items():
                if isinstance(entry, ThemeEntry):
                    if entry.name == category_name:
                        cat_row = row
                    elif entry.parent_category == category_name and self.filter_row(row):
                        last_sub_row = row
            if cat_row is None:
                return GLib.SOURCE_REMOVE
            target = last_sub_row or cat_row

            success, bounds = target.compute_bounds(self.listbox)
            if success:
                page_size = adj.get_page_size()
                target_bottom = bounds.get_y() + bounds.get_height() + 16
                current_scroll = adj.get_value()

                cat_success, cat_bounds = cat_row.compute_bounds(self.listbox)
                cat_top = max(0, cat_bounds.get_y() - 10) if cat_success else 0

                if target_bottom > current_scroll + page_size:
                    needed = target_bottom - page_size
                    if cat_success and (target_bottom - cat_top) <= page_size:
                        needed = max(needed, cat_top)
                    final_val = min(adj.get_upper() - page_size, max(0, needed))
                    start_val = current_scroll
                    if abs(final_val - start_val) < 1.0:
                        return GLib.SOURCE_REMOVE

                    existing_anim = getattr(self, "_scroll_anim_id", None)
                    if existing_anim is not None:
                        GLib.source_remove(existing_anim)
                        self._scroll_anim_id = None

                    start_time = time.monotonic()
                    duration = 0.22

                    def animate_step() -> bool:
                        now = time.monotonic()
                        t = min(1.0, (now - start_time) / duration)
                        ease = 1.0 - (1.0 - t) ** 3
                        adj.set_value(start_val + (final_val - start_val) * ease)
                        if t >= 1.0:
                            self._scroll_anim_id = None
                            return GLib.SOURCE_REMOVE
                        return GLib.SOURCE_CONTINUE

                    self._scroll_anim_id = GLib.timeout_add(16, animate_step)
            return GLib.SOURCE_REMOVE

        GLib.timeout_add(50, do_scroll)

    def refresh_commands(self) -> None:
        import kanso_paths

        current = load_shortcuts(kanso_paths.share_root())
        if self.entries == current:
            return
        while (child := self.listbox.get_first_child()) is not None:
            self.listbox.remove(child)
        self.rows.clear()
        self.entries = current
        for entry in self.entries:
            row = self.make_row(entry)
            self.rows[row] = entry
            self.listbox.append(row)

    def command_order(self, row: Gtk.ListBoxRow) -> tuple[int, int, str]:
        entry = self.rows[row]
        if not self.query:
            rank = SUGGESTED_COMMANDS.index(entry.name) if entry.name in SUGGESTED_COMMANDS else len(SUGGESTED_COMMANDS)
        else:
            rank = command_rank(entry, self.query)
        index = 0
        entries = getattr(self, "entries", [])
        if isinstance(entries, list):
            try:
                index = entries.index(entry)
            except ValueError:
                index = 0
        return rank, index, palette_label(entry).casefold()

    def compare_command_rows(self, left: Gtk.ListBoxRow, right: Gtk.ListBoxRow) -> int:
        first, second = self.command_order(left), self.command_order(right)
        return (first > second) - (first < second)

    def compare_application_rows(self, left: Gtk.ListBoxRow, right: Gtk.ListBoxRow) -> int:
        left_entry = self.rows.get(left)
        right_entry = self.rows.get(right)
        if not isinstance(left_entry, ApplicationEntry) or not isinstance(right_entry, ApplicationEntry):
            return 0
        left_time = self.app_history.get(left_entry.app_id, 0)
        right_time = self.app_history.get(right_entry.app_id, 0)
        if left_time != right_time:
            return -1 if left_time > right_time else 1
        left_name = left_entry.name.casefold()
        right_name = right_entry.name.casefold()
        return (left_name > right_name) - (left_name < right_name)

    def record_application_launch(self, entry: ApplicationEntry) -> None:
        self.app_history[entry.app_id] = time.time_ns()
        self.app_history_path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{self.app_history_path.name}.", dir=self.app_history_path.parent
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(self.app_history, handle, separators=(",", ":"), sort_keys=True)
                handle.write("\n")
            os.replace(temporary_name, self.app_history_path)
        except OSError:
            try:
                os.close(descriptor)
            except OSError:
                pass
            try:
                os.unlink(temporary_name)
            except FileNotFoundError:
                pass
        self.listbox.invalidate_sort()

    def terminal_launch_command(self, entry: ApplicationEntry) -> list[str]:
        try:
            _parsed, command = GLib.shell_parse_argv(entry.commandline)
        except GLib.Error:
            command = []
        expanded: list[str] = []
        for argument in command:
            if argument in {"%f", "%F", "%u", "%U", "%i"}:
                continue
            if argument == "%c":
                expanded.append(entry.name)
                continue
            if argument == "%k":
                filename = getattr(entry.app, "get_filename", lambda: "")() or ""
                if filename:
                    expanded.append(filename)
                continue
            value = argument.replace("%%", "%")
            for field_code in ("%f", "%F", "%u", "%U", "%i", "%c", "%k"):
                value = value.replace(field_code, "")
            if value:
                expanded.append(value)
        if not expanded:
            executable = entry.app.get_executable() or ""
            if executable:
                expanded.append(executable)
        return [*self.terminal_argv, *expanded]

    def visible_rows(self) -> list[Gtk.ListBoxRow]:
        rows = [row for row in self.rows if self.filter_row(row)]
        if self.arguments.menu == "applications":
            rows.sort(
                key=lambda row: (
                    -self.app_history.get(self.rows[row].app_id, 0),
                    self.rows[row].name.casefold(),
                )
            )
        elif self.arguments.menu == "commands":
            rows.sort(key=self.command_order)
        return rows

    def on_search_changed(self, search: Gtk.Entry) -> None:
        self.query = search.get_text().strip().casefold()
        if self.arguments.menu == "themes":
            self.sync_theme_row_indicators()
        elif self.arguments.menu == "commands":
            self.listbox.invalidate_sort()
        self.listbox.invalidate_filter()
        self.reset_scroll()
        visible = self.visible_rows()
        self.listbox.select_row(visible[0] if visible else None)
        if self.arguments.menu == "commands" and getattr(self, "empty_state", None) is not None:
            if self.query and not visible:
                self.empty_state.set_text(
                    f'No commands match “{self.query}”. Try “terminal” or “wallpaper”.'
                )
            else:
                self.empty_state.set_text("Nothing matches that search.")
        self.refresh_status()

    def refresh_status(self) -> None:
        if self.arguments.menu == "commands":
            self.status.set_text("")
            self.status.set_visible(False)
            return
        if self.arguments.menu == "themes" and self.theme_progress.get_spinning():
            return
        count = len(self.visible_rows())
        nouns = {"applications": "application", "themes": "choice", "power": "action"}
        noun = nouns[self.arguments.menu]
        self.status.set_text(f"{count} {noun}{'' if count == 1 else 's'}")

    def move_selection(self, direction: int, wrap: bool = False) -> None:
        visible = self.visible_rows()
        if not visible:
            return
        current = self.listbox.get_selected_row()
        try:
            index = visible.index(current)
        except ValueError:
            index = -1 if direction > 0 else 0
        target = (index + direction) % len(visible) if wrap else max(0, min(len(visible) - 1, index + direction))
        row = visible[target]
        self.listbox.select_row(row)
        if self.arguments.menu == "commands":
            # Keep typing in the search field; selection follows the arrows
            # without moving keyboard focus to the row.
            self._ensure_command_row_visible(row)
        else:
            row.grab_focus()

    def _ensure_command_row_visible(self, row: Gtk.ListBoxRow) -> None:
        if getattr(self, "scroller", None) is None:
            return
        try:
            adjustment = self.scroller.get_vadjustment()
            if adjustment is None:
                return
            success, bounds = row.compute_bounds(self.listbox)
            if not success:
                return
            margin = 4.0
            top = bounds.get_y()
            bottom = top + bounds.get_height()
            value = adjustment.get_value()
            page_size = adjustment.get_page_size()
            if top < value + margin:
                adjustment.set_value(max(adjustment.get_lower(), top - margin))
            elif bottom > value + page_size - margin:
                adjustment.set_value(min(adjustment.get_upper() - page_size, bottom - page_size + margin))
        except (TypeError, ValueError, AttributeError):
            return

    def activate_row(self, _listbox: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if row is None:
            return
        entry = self.rows[row]
        if isinstance(entry, ApplicationEntry):
            try:
                if entry.plugin:
                    from desktop_plugins import Registry
                    Registry().launch(*entry.plugin)
                    self.record_application_launch(entry)
                    self.dismiss()
                    return
                if entry.harness:
                    from agent_harnesses import launch
                    launch(entry.harness)
                    self.record_application_launch(entry)
                    self.dismiss()
                    return
                if entry.terminal:
                    command = self.terminal_launch_command(entry)
                    if len(command) <= len(self.terminal_argv):
                        self.status.set_text("Could not launch: application command is empty")
                        return
                    from desktop_launch import launch
                    launch(command)
                    self.record_application_launch(entry)
                    self.dismiss()
                    return
                from desktop_launch import desktop_file
                desktop_file(entry.app.get_filename())
                self.record_application_launch(entry)
                self.dismiss()
                return
            except (RuntimeError, ValueError) as error:
                self.status.set_text(f"Could not launch: {error}")
            except GLib.Error as error:
                self.status.set_text(f"Could not launch: {error.message}")
            except OSError as error:
                self.status.set_text(f"Could not launch terminal: {error.strerror}")
        elif isinstance(entry, DesktopEntry):
            if not entry.command:
                self.status.set_text(command_unavailable_message(entry))
                self.status.set_visible(True)
                if self.arguments.menu == "commands" and self.search is not None:
                    self.search.grab_focus()
                return
            if getattr(self, "_command_executing", False) is True:
                return
            self._command_executing = True
            # Give Hyprland time to restore focus before commands that act on
            # the previously active window (close, float, move, etc.).
            self.window.set_visible(False)

            def execute():
                try:
                    result = subprocess.run(entry.command, capture_output=True, text=True, timeout=3)
                    error = (result.stderr or result.stdout).strip()
                    if result.returncode or error != "ok":
                        raise RuntimeError(error or "Hyprland rejected the command.")
                except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                    GLib.idle_add(self.command_error, str(exc))
                else:
                    GLib.idle_add(self.dismiss)

            def after_dismiss():
                threading.Thread(target=execute, daemon=True).start()
                return GLib.SOURCE_REMOVE

            GLib.timeout_add(100, after_dismiss)
        elif isinstance(entry, ThemeEntry):
            if entry.is_category:
                self.toggle_category(entry.name)
                return
            command = [str(self.arguments.switcher), "--toggle-mode"] if entry.toggle_mode else [str(self.arguments.switcher), entry.name]
            self.run_theme_switch(
                command,
                target_theme=None if entry.toggle_mode else entry.name,
                disable_auto=bool(entry.toggle_mode and self.auto_enabled),
                toggling_mode=bool(entry.toggle_mode),
            )
        else:
            if getattr(entry, "danger", False):
                self.open_power_confirmation(entry)
                return
            self.execute_power_entry(entry)

    def command_error(self, message: str) -> bool:
        self._command_executing = False
        self.window.present()
        self.status.set_text(f"Could not run command: {message}")
        self.status.set_visible(True)
        return GLib.SOURCE_REMOVE

    def on_key_pressed(self, _controller, keyval: int, _keycode: int, state: int) -> bool:
        if keyval == Gdk.KEY_Escape:
            if self.arguments.menu == "power" and getattr(self, "pending_power_entry", None) is not None:
                self.close_power_confirmation()
                return True
            self.dismiss()
            return True
        if self.arguments.menu == "power" and getattr(self, "pending_power_entry", None) is not None:
            if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
                focus = self.window.get_focus() if self.window is not None else None
                if focus is not None and isinstance(focus, Gtk.Button):
                    return False
                self.confirm_pending_power()
                return True
            return False
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            focus = self.window.get_focus() if self.window is not None else None
            if focus is not None and (isinstance(focus, Gtk.Button) or focus.get_ancestor(Gtk.Button) is not None):
                return False
            self.activate_row(self.listbox, self.listbox.get_selected_row())
            return True
        if keyval == Gdk.KEY_Down or ((state & Gdk.ModifierType.CONTROL_MASK) and keyval in (Gdk.KEY_n, Gdk.KEY_N)):
            self.move_selection(1)
            return True
        if keyval == Gdk.KEY_Up or ((state & Gdk.ModifierType.CONTROL_MASK) and keyval in (Gdk.KEY_p, Gdk.KEY_P)):
            self.move_selection(-1)
            return True
        if self.arguments.menu == "power" and not (
            state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK | Gdk.ModifierType.SUPER_MASK | Gdk.ModifierType.META_MASK)
        ):
            key_name = (Gdk.keyval_name(keyval) or "").upper()
            shortcut_map = {"E": "O"}
            target_key = shortcut_map.get(key_name, key_name)
            for row, entry in self.rows.items():
                if isinstance(entry, PowerEntry) and entry.shortcut == target_key:
                    self.listbox.select_row(row)
                    row.grab_focus()
                    self.activate_row(self.listbox, row)
                    return True
        if self.arguments.menu != "power":
            from shell_material import forward_type_to_search
            if forward_type_to_search(self.window, self.search, keyval, state):
                return True
        return False

    def install_css(self) -> None:
        p = self.palette
        from dot_style import is_dot_mono
        from shell_material import is_light_palette, mix_hex, picker_shell_css, relative_luminance
        light = is_light_palette(p)
        muted_ink = mix_hex(p['fg-muted'], p['fg'], 0.26) if light else mix_hex(p['fg-muted'], p['fg'], 0.20)
        border_subtle = f"alpha({p['fg']}, 0.18)" if light else "alpha(#ffffff, 0.14)"
        accent_ink = mix_hex(p['primary'], p['fg'], 0.22) if light else p['primary']
        category_ink = p['fg-muted'] if is_dot_mono(p) else p['primary']
        cat_arrow_ink = mix_hex(category_ink, p['fg'], 0.52) if light else category_ink
        danger_ink = mix_hex(p['red'], p['fg'], 0.44) if light else mix_hex(p['red'], "#ffffff", 0.34)
        danger_cue_ink = mix_hex(danger_ink, muted_ink, 0.38)
        danger_solid_bg = danger_ink if light else p['red']
        danger_solid_fg = "#ffffff" if relative_luminance(danger_solid_bg) < 0.40 else "#1a0b10"
        keycap_bg = "alpha(#ffffff, 0.68)" if light else f"alpha({p['elevated']}, 0.68)"
        keycap_border = f"alpha({p['fg']}, 0.24)" if light else "alpha(#ffffff, 0.18)"
        keycap_ink = mix_hex(p['fg-muted'], p['fg'], 0.45) if light else mix_hex(p['fg-muted'], p['fg'], 0.30)
        keycap_shadow = f"inset 0 -1px 0 alpha({p['fg']}, 0.10)" if light else "inset 0 -1px 0 alpha(#000000, 0.22)"

        css = picker_shell_css(p, '.menu-root', '.mode-indicator', 'button.close-button', radius=24)
        css += f"""
.menu-list {{ background: transparent; }}
.applications-menu .menu-list, .themes-menu .menu-list, .commands-menu .menu-list {{ padding-right: 6px; }}
.command-gap {{ min-height: 19px; }}
.row-content {{ padding: 9px 12px; }}
.menu-root label {{ line-height: 1.3; padding-top: 1px; padding-bottom: 1px; }}
.row-title {{ padding: 1px 0; color: {p['fg']}; font-weight: 600; font-size: 14.5px; }}
.row-detail {{ color: {muted_ink}; font-size: 12px; }}
.app-icon {{ min-width: 38px; min-height: 38px; }}
.active-marker {{ color: {accent_ink}; font-size: 10px; }}
.theme-toggle-icon {{ color: {accent_ink}; min-width: 20px; }}
.active-theme .menu-root label {{ line-height: 1.3; padding-top: 1px; padding-bottom: 1px; }}
.row-title {{ padding: 1px 0; color: {accent_ink}; }}
.themes-menu .search-shell {{
    min-height: 38px;
    padding: 1px 14px;
}}
button.mode-indicator {{
    color: {muted_ink};
    background-color: alpha({p['surface']}, {0.86 if light else 0.78});
    background-image: none;
    border: 1px solid {border_subtle};
    border-radius: 999px;
    padding: 3px;
    min-width: 0;
    min-height: 0;
    box-shadow: none;
    outline: none;
    transition: background-color 150ms ease, border-color 150ms ease;
}}
button.mode-indicator:hover {{
    background-color: alpha({p['elevated']}, {0.92 if light else 0.88});
    background-image: none;
    border-color: alpha({p['primary']}, 0.65);
}}
button.mode-indicator:active {{
    background-color: alpha({p['primary']}, 0.22);
    background-image: none;
}}
.mode-segment {{
    min-width: 44px;
    min-height: 32px;
    padding: 0;
    margin: 0;
    border: 1px solid transparent;
    border-radius: 999px;
    color: {muted_ink};
    transition: background-color 150ms ease, color 150ms ease, border-color 150ms ease;
}}
.mode-segment.active {{
    background-color: alpha({p['primary']}, {0.22 if light else 0.26});
    border-color: alpha({p['primary']}, {0.55 if light else 0.62});
    color: {accent_ink if light else p['fg']};
    box-shadow: inset 0 1px 0 alpha(#ffffff, {0.45 if light else 0.16});
}}
button.mode-indicator:hover .mode-segment:not(.active) {{
    color: {p['fg']};
}}
button.mode-indicator:focus-visible, button.auto-toggle:focus-visible {{ outline: 2px solid {p['primary']}; outline-offset: 2px; }}
button.auto-toggle {{ color: {muted_ink}; background-color: {p['surface']}; background-image: none; border: 1px solid {border_subtle}; border-radius: 999px; padding: 0 15px; min-height: 40px; box-shadow: none; outline: none; }}
button.auto-toggle:hover {{ color: {p['fg']}; background-color: {p['elevated']}; background-image: none; }}
button.auto-toggle:checked {{ color: {p['bg']}; background-color: {p['primary']}; background-image: none; border-color: {p['primary']}; box-shadow: none; }}
button.auto-toggle:checked .auto-label, button.auto-toggle:checked .auto-state-dot {{ color: {p['bg']}; }}
.auto-state-dot {{ color: {muted_ink}; font-size: 13px; }}
.auto-label {{ font-weight: 700; font-size: 13px; }}
.swatches {{ margin-left: 12px; }}
.category-badge {{
    background-color: alpha({category_ink}, {0.12 if light else 0.16});
    border: 1px solid alpha({category_ink}, {0.35 if light else 0.40});
    border-radius: 999px;
    padding: 2px 4px;
}}
.menu-list row:hover .category-badge, .menu-list row:selected .category-badge {{
    background-color: alpha({category_ink}, 0.22);
    border-color: alpha({category_ink}, 0.65);
}}
.category-arrow {{ color: {cat_arrow_ink}; min-width: 12px; min-height: 12px; }}
.menu-list row:hover .category-arrow, .menu-list row:selected .category-arrow {{ color: {p['fg']}; }}
.category-row .row-title {{ font-weight: 700; }}
.sub-theme-row {{ background: transparent; }}
.empty-state {{ color: {muted_ink}; font-size: 15px; padding: 14px 12px; }}
.menu-list row {{
    color: {p['fg']};
    background-color: transparent;
    background-image: none;
    border: 1px solid transparent;
    border-radius: 14px;
    margin: 2px 0;
    box-shadow: none;
    outline: none;
    transition: background-color 120ms ease, border-color 120ms ease;
}}
.menu-list row:hover {{
    background-color: transparent;
    border-color: transparent;
}}
.menu-list row:selected, .menu-list row:selected:hover {{
    background-color: alpha({p['primary']}, {0.16 if light else 0.14});
    background-image: none;
    border-color: {p['primary']};
    box-shadow: inset 0 1px 0 alpha(#ffffff, {0.42 if light else 0.14});
}}
.menu-list row:focus-visible {{
    outline: 2px solid alpha({p['primary']}, 0.85);
    outline-offset: -2px;
}}
.power-menu {{
    padding: 16px 20px;
}}
.power-menu .menu-list row {{
    margin: 2px 0;
}}
.power-menu .row-content {{
    padding: 8px 12px;
}}
.power-menu .menu-list row:focus-visible {{
    outline: 2px solid {p['primary']};
    outline-offset: -2px;
    box-shadow: inset 0 1px 0 alpha(#ffffff, {0.48 if light else 0.18}), 0 0 0 2px alpha({p['primary']}, 0.20);
}}
.power-group-header {{
    margin: 5px 4px 2px;
}}
separator.power-divider {{
    min-height: 1px;
    background-color: {border_subtle};
    margin-bottom: 1px;
}}
.power-section-label {{
    color: {muted_ink};
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.7px;
}}
.power-icon-badge {{
    min-width: 34px;
    min-height: 34px;
    border-radius: 10px;
    background-color: alpha({p['primary']}, 0.14);
    border: 1px solid alpha({p['primary']}, {0.28 if light else 0.24});
}}
.power-icon {{
    color: {accent_ink};
    min-width: 18px;
    min-height: 18px;
}}
.danger-row .power-icon-badge {{
    background-color: alpha({p['red']}, {0.13 if light else 0.14});
    border-color: alpha({p['red']}, {0.28 if light else 0.26});
}}
.danger-row .power-icon {{
    color: {danger_ink};
}}
.danger-row:selected, .danger-row:selected:hover {{
    border-color: {p['red']};
    background-color: alpha({p['red']}, {0.14 if light else 0.13});
    box-shadow: inset 0 1px 0 alpha(#ffffff, {0.35 if light else 0.10});
}}
.power-menu .danger-row:focus-visible {{
    outline: 2px solid {danger_ink if light else p['red']};
    outline-offset: -2px;
    box-shadow: inset 0 1px 0 alpha(#ffffff, {0.40 if light else 0.14}), 0 0 0 2px alpha({p['red']}, 0.22);
}}
.danger-row.armed-danger, .danger-row.armed-danger:selected {{
    border-color: {p['red']};
    background-color: alpha({p['red']}, {0.22 if light else 0.24});
}}
.danger-row.armed-danger .row-detail {{
    color: {danger_ink};
    font-weight: 600;
}}
.power-confirm-badge {{
    padding: 2px 9px;
    border-radius: 999px;
    background-color: transparent;
    border: 1px solid transparent;
    color: {danger_cue_ink};
    font-size: 11px;
    font-weight: 600;
}}
.danger-row:hover .power-confirm-badge {{
    color: {danger_ink};
}}
.danger-row:selected .power-confirm-badge {{
    background-color: alpha({p['red']}, {0.14 if light else 0.16});
    border-color: alpha({p['red']}, {0.36 if light else 0.40});
    color: {danger_ink};
}}
.danger-row.armed-danger .power-confirm-badge,
.danger-row.armed-danger:selected .power-confirm-badge {{
    border-color: {danger_solid_bg};
    background-color: {danger_solid_bg};
    color: {danger_solid_fg};
    font-weight: 700;
}}
.keycap-badge {{
    min-width: 24px;
    min-height: 22px;
    padding: 1px 7px;
    border-radius: 7px;
    background-color: {keycap_bg};
    border: 1px solid {keycap_border};
    color: {keycap_ink};
    font-size: 11.5px;
    font-weight: 700;
    box-shadow: {keycap_shadow};
}}
.menu-list row:selected .keycap-badge {{
    border-color: alpha({p['primary']}, 0.55);
    color: {p['fg']};
    background-color: alpha({p['primary']}, 0.16);
}}
.power-menu .menu-list row:focus-visible .keycap-badge {{
    border-color: {p['primary']};
    color: {p['fg']};
    box-shadow: 0 0 0 1px alpha({p['primary']}, 0.35);
}}
.danger-row:selected .keycap-badge {{
    border-color: alpha({p['red']}, 0.55);
    color: {danger_ink};
    background-color: alpha({p['red']}, 0.16);
}}
.power-menu .danger-row:focus-visible .keycap-badge {{
    border-color: {danger_ink if light else p['red']};
    color: {danger_ink};
    box-shadow: 0 0 0 1px alpha({p['red']}, 0.35);
}}
.danger-row.armed-danger .keycap-badge,
.danger-row.armed-danger:selected .keycap-badge {{
    border-color: {danger_solid_bg};
    background-color: {danger_solid_bg};
    color: {danger_solid_fg};
}}
.commands-menu .row-content {{ padding: 7px 10px; }}
.commands-menu .menu-list row {{ border-radius: 10px; margin: 1px 0; }}
.command-title {{ color: {p['fg']}; font-size: 14px; }}
.command-hint {{ color: {muted_ink}; font-size: 12px; font-weight: 500; }}
.menu-list row:selected .command-hint {{ color: {p['fg']}; }}
.command-keycap {{ font-weight: 700; }}
.reduced-motion .menu-list row, .reduced-motion button {{ transition: none; }}
"""
        provider = Gtk.CssProvider()
        provider.load_from_string(css)
        display = Gdk.Display.get_default()
        if display is not None:
            try:
                from render_icon_theme import ensure_existing_pack_link
                ensure_existing_pack_link()
            except (ImportError, OSError):
                pass
            import kanso_paths
            icon_theme = Gtk.IconTheme.get_for_display(display)
            if not icon_theme.has_icon("system-shutdown-symbolic"):
                settings = Gtk.Settings.get_default()
                if settings is not None:
                    settings.set_property("gtk-icon-theme-name", "Adwaita")
            share_root = kanso_paths.share_root()
            for icons_dir in (
                str(kanso_paths.shell_icons_dir()),
                str(kanso_paths.config_dir('kanso') / '.local/share/icons'),
            ):
                if icons_dir not in (icon_theme.get_search_path() or []):
                    icon_theme.add_search_path(icons_dir)
        if self.css_provider is not None:
            Gtk.StyleContext.remove_provider_for_display(display, self.css_provider)
        Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.css_provider = provider
        for icon in self.search_icons:
            icon.queue_draw()


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("menu", choices=("applications", "themes", "power", "commands"))
    parser.add_argument("--theme", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--themes-dir", type=Path)
    parser.add_argument("--switcher", type=Path)
    parser.add_argument("--scheduler", type=Path)
    parser.add_argument("--terminal", default="kitty")
    parser.add_argument("--warm", action="store_true")
    arguments = parser.parse_args()
    if arguments.warm and arguments.menu not in PERSISTENT_MENUS:
        parser.error("--warm is only available for persistent menus")
    if arguments.menu == "themes" and (arguments.themes_dir is None or arguments.switcher is None):
        parser.error("themes requires --themes-dir and --switcher")
    return arguments


def main() -> int:
    arguments = parse_arguments()
    return KansoMenu(arguments).run(sys.argv[:1])


if __name__ == "__main__":
    raise SystemExit(main())
