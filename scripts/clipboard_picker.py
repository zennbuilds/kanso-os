#!/usr/bin/env python3
"""Memory-only theme-aware clipboard history with built-in watcher, pins, and secret filtering."""

from __future__ import annotations

import argparse
import io
import json
import math
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

try:
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk, Gio, GLib, Gtk, Pango  # noqa: E402
except (ImportError, ValueError) as err:
    sys.stderr.write(f"GTK 4 Python bindings are not available: {err}\n")
    sys.exit(1)

from clipboard_store import (
    CLIPBOARD_DEFAULTS,
    MAX_SINGLE_ITEM_BYTES,
    ClipboardItem,
    ClipboardStore,
    active_hyprland_window,
    choose_preferred_mime,
    default_history_path,
    default_pins_path,
    default_state_dir,
    detect_mime,
    detect_secret_text,
    format_size,
    harden_process_memory,
    is_sensitive_mime_list,
    match_excluded_window,
    normalize_clipboard_settings,
    parse_color_hex,
    payload_digest,
)

DEFAULT_THEME = {
    "bg": "#11111b",
    "surface": "#1e1e2e",
    "elevated": "#313244",
    "fg": "#cdd6f4",
    "fg-muted": "#a6adc8",
    "primary": "#cba6f7",
    "blue": "#89b4fa",
    "red": "#f38ba8",
    "bg-main": "#11111bf2",
    "bg-input": "#1e1e2ecc",
    "dark-purple": "#cba6f7",
    "accent-glow": "#cba6f720",
    "fg-main": "#cdd6f4",
    "fg-alt": "#a6adc8",
}
INITIAL_PAGE_SIZE = 25
OLDER_PAGE_SIZE = 50
TYPE_FILTER_OPTIONS = [
    ("all", "All Types"),
    ("pinned", "Pinned"),
    ("text", "Text"),
    ("links", "Links"),
    ("images", "Images"),
    ("colors", "Colors"),
]

# Re-export for helpers and tests.
ClipboardEntry = ClipboardItem


def format_rgb_summary(hex_color: str) -> str:
    r = int(hex_color[1:3], 16)
    g = int(hex_color[3:5], 16)
    b = int(hex_color[5:7], 16)
    if len(hex_color) == 9:
        a = int(hex_color[7:9], 16) / 255
        return f"rgba({r}, {g}, {b}, {a:.2f})"
    return f"rgb({r}, {g}, {b})"


def entry_list_label(entry: ClipboardItem) -> str:
    if entry.mime.startswith("image/"):
        if entry.image_dims:
            return f"Image ({entry.image_dims[0]}×{entry.image_dims[1]})"
        return entry.type_label
    return entry.preview


def entry_category(entry: ClipboardItem) -> str:
    if entry.mime.startswith("image/"):
        return "images"
    if parse_color_hex(entry.full_text) is not None:
        return "colors"
    if entry.type_label == "Link":
        return "links"
    return "text"


def entry_display_kind(entry: ClipboardItem) -> str:
    if entry.mime.startswith("image/"):
        return f"{entry.mime.split(';', 1)[0].removeprefix('image/').upper()} Image"
    if parse_color_hex(entry.full_text) is not None:
        return "Color"
    if entry.type_label == "Link":
        return "Web Link"
    return "Plain Text"


def load_theme(path: Path) -> dict[str, str]:
    from gtk_menu import load_palette

    palette = load_palette(path)
    palette["bg-main"] = palette["bg"] + "ff"
    palette["bg-input"] = palette["surface"] + "cc"
    palette["dark-purple"] = palette["primary"]
    palette["accent-glow"] = palette["primary"] + "20"
    palette["fg-main"] = palette["fg"]
    palette["fg-alt"] = palette["fg-muted"]
    return palette


def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def load_clipboard_preferences(repo: Path | None = None) -> dict[str, object]:
    try:
        from settings_backend import Preferences

        prefs = Preferences(repo or repo_root())
        return normalize_clipboard_settings(prefs.read().get("clipboard"))
    except Exception:
        return dict(CLIPBOARD_DEFAULTS)


def texture_from_bytes(payload: bytes) -> Gdk.Texture | None:
    """Decode an image directly from RAM into a Gdk.Texture (never touching disk)."""
    if not payload:
        return None
    try:
        return Gdk.Texture.new_from_bytes(GLib.Bytes.new(payload))
    except GLib.Error:
        pass
    try:
        from PIL import Image

        with Image.open(io.BytesIO(payload)) as img:
            converted = img.convert("RGBA") if img.mode not in ("RGB", "RGBA") else img
            buffer = io.BytesIO()
            converted.save(buffer, format="PNG")
            return Gdk.Texture.new_from_bytes(GLib.Bytes.new(buffer.getvalue()))
    except Exception:
        return None


def read_clipboard_types() -> list[str]:
    try:
        result = subprocess.run(
            ["wl-paste", "--list-types"],
            capture_output=True,
            text=True,
            check=False,
            timeout=2,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if result.returncode != 0:
        return []
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def read_clipboard_payload(mime: str) -> bytes:
    try:
        proc = subprocess.Popen(
            ["wl-paste", "--no-newline", "--type", mime],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        return b""
    chunks: list[bytes] = []
    total = 0
    try:
        assert proc.stdout is not None
        while True:
            chunk = proc.stdout.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_SINGLE_ITEM_BYTES:
                proc.kill()
                proc.wait(timeout=2)
                return b""
            chunks.append(chunk)
        proc.wait(timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        proc.kill()
        try:
            proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            pass
        return b""
    return b"".join(chunks) if proc.returncode == 0 else b""


def clear_live_clipboard() -> bool:
    try:
        result = subprocess.run(
            ["wl-copy", "--clear"],
            check=False,
            capture_output=True,
            timeout=3,
        )
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def notify_secret_skipped(auto_clear_s: int) -> None:
    body = (
        f"Skipped from history and will clear from clipboard in {auto_clear_s}s."
        if auto_clear_s > 0
        else "Skipped from clipboard history."
    )
    try:
        subprocess.Popen(
            [
                "notify-send",
                "-a",
                "Kanso Clipboard",
                "-i",
                "dialog-password-symbolic",
                "-h",
                "boolean:transient:true",
                "-t",
                "3200",
                "Sensitive item protected",
                body,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        pass


class ClipboardWatcher:
    """In-process Wayland clipboard listener backed by a private wl-paste --watch pipe."""

    def __init__(self, store: ClipboardStore, on_change) -> None:
        self.store = store
        self.on_change = on_change
        self.paused = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._generation = 0
        self._secret_timer: threading.Timer | None = None
        self._secret_pending = False
        self._self_copy_digest: str | None = None
        self._self_copy_until: float = 0.0

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="kanso-clipboard-watch", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._cancel_secret_timer()
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    proc.kill()
                except OSError:
                    pass

    def mark_self_copy(self, digest: str) -> None:
        with self._lock:
            self._self_copy_digest = digest
            self._self_copy_until = time.monotonic() + 2.0

    def clear_pending_secret_now(self) -> None:
        with self._lock:
            pending = self._secret_pending
            timer = self._secret_timer
            self._secret_timer = None
            self._secret_pending = False
        if timer is not None:
            timer.cancel()
        if pending:
            clear_live_clipboard()

    def _cancel_secret_timer(self) -> None:
        with self._lock:
            timer = self._secret_timer
            self._secret_timer = None
            self._secret_pending = False
        if timer is not None:
            timer.cancel()

    def _schedule_secret_clear(self, generation: int, delay_s: int) -> None:
        self._cancel_secret_timer()
        if delay_s <= 0:
            return

        def fire() -> None:
            with self._lock:
                should_clear = self._secret_pending and self._generation == generation
                self._secret_timer = None
                self._secret_pending = False
            if should_clear:
                clear_live_clipboard()

        timer = threading.Timer(delay_s, fire)
        timer.daemon = True
        with self._lock:
            self._secret_timer = timer
            self._secret_pending = True
        timer.start()

    def _run(self) -> None:
        command = ["wl-paste", "--watch", "sh", "-c", 'printf "%s\\n" "${CLIPBOARD_STATE:-data}"']
        while not self._stop.is_set():
            try:
                proc = subprocess.Popen(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    bufsize=1,
                )
            except OSError:
                self._stop.wait(2.0)
                continue
            with self._lock:
                self._proc = proc
            try:
                assert proc.stdout is not None
                for raw_line in proc.stdout:
                    if self._stop.is_set():
                        break
                    self.handle_event(raw_line.strip().casefold() or "data")
            except OSError:
                pass
            finally:
                with self._lock:
                    if self._proc is proc:
                        self._proc = None
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
            if not self._stop.is_set():
                self._stop.wait(1.5)

    def handle_event(self, state: str) -> None:
        with self._lock:
            self._generation += 1
            generation = self._generation
        if state in ("nil", "clear"):
            self._cancel_secret_timer()
            return
        if self.paused:
            return

        settings = self.store.settings
        filter_secrets = bool(settings.get("filter_secrets", True))
        auto_clear_s = int(settings.get("auto_clear_secrets_s", 0))

        if state == "sensitive":
            if filter_secrets:
                self._schedule_secret_clear(generation, auto_clear_s)
                notify_secret_skipped(auto_clear_s)
                return

        if filter_secrets:
            excluded = match_excluded_window(
                active_hyprland_window(),
                settings.get("excluded_apps", ()),
                check_private_titles=True,
            )
            if excluded is not None:
                self._schedule_secret_clear(generation, auto_clear_s)
                return

        mime_types = read_clipboard_types()
        if filter_secrets and is_sensitive_mime_list(mime_types):
            self._schedule_secret_clear(generation, auto_clear_s)
            notify_secret_skipped(auto_clear_s)
            return

        chosen_mime = choose_preferred_mime(mime_types)
        if not chosen_mime:
            return

        payload = read_clipboard_payload(chosen_mime)
        if not payload:
            return

        resolved_mime = detect_mime(payload, chosen_mime)
        if resolved_mime == "text/plain" and chosen_mime.startswith("text/plain"):
            resolved_mime = chosen_mime
        digest = payload_digest(payload, resolved_mime)

        with self._lock:
            is_self_copy = (
                self._self_copy_digest == digest and time.monotonic() <= self._self_copy_until
            )
            if is_self_copy:
                self._self_copy_digest = None
                self._self_copy_until = 0.0

        if not is_self_copy and filter_secrets and not resolved_mime.startswith("image/"):
            decoded_text = payload.decode("utf-8", errors="replace")
            if detect_secret_text(decoded_text) is not None:
                self._schedule_secret_clear(generation, auto_clear_s)
                notify_secret_skipped(auto_clear_s)
                return

        self._cancel_secret_timer()
        added = self.store.add_entry(payload, resolved_mime)
        if added is not None and self.on_change is not None:
            self.on_change()


def make_pin_icon(size: int = 16, *, filled: bool = False) -> Gtk.DrawingArea:
    """Render a crisp 45-degree pushpin icon that follows GTK foreground color."""
    area = Gtk.DrawingArea()
    area.set_content_width(size)
    area.set_content_height(size)
    area.set_valign(Gtk.Align.CENTER)
    area.set_halign(Gtk.Align.CENTER)
    area.set_hexpand(False)
    area.set_vexpand(False)
    area._pin_filled = filled

    def draw(widget, ctx, w: int, h: int) -> None:
        rgba = widget.get_color()
        scale = min(w, h) / 16.0
        ctx.save()
        ctx.translate(w / 2.0, h / 2.0)
        ctx.scale(scale, scale)
        ctx.rotate(math.pi / 4.0)
        ctx.translate(-8.0, -8.0)

        ctx.set_source_rgba(rgba.red, rgba.green, rgba.blue, rgba.alpha)
        ctx.set_line_width(1.65)
        ctx.set_line_cap(1)  # CAIRO_LINE_CAP_ROUND
        ctx.set_line_join(1)  # CAIRO_LINE_JOIN_ROUND

        # Pushpin body: top cap -> tapered shaft -> flared collar
        ctx.move_to(5.0, 2.3)
        ctx.line_to(11.0, 2.3)
        ctx.line_to(10.0, 3.8)
        ctx.line_to(10.4, 7.7)
        ctx.line_to(12.3, 9.6)
        ctx.line_to(3.7, 9.6)
        ctx.line_to(5.6, 7.7)
        ctx.line_to(6.0, 3.8)
        ctx.close_path()
        if getattr(widget, "_pin_filled", False):
            ctx.fill_preserve()
        ctx.stroke()

        # Needle
        ctx.move_to(8.0, 9.6)
        ctx.line_to(8.0, 14.5)
        ctx.stroke()
        ctx.restore()

    area.set_draw_func(draw)
    return area


class SquareThumbLayout(Gtk.LayoutManager):
    """Constrain leading image thumbnails to a uniform square footprint."""

    def __init__(self, size: int = 20) -> None:
        super().__init__()
        self.size = size

    def do_get_request_mode(self, _widget) -> Gtk.SizeRequestMode:
        return Gtk.SizeRequestMode.CONSTANT_SIZE

    def do_measure(self, _widget, _orientation: Gtk.Orientation, _for_size: int) -> tuple[int, int, int, int]:
        return (self.size, self.size, -1, -1)

    def do_allocate(self, widget, width: int, height: int, baseline: int) -> None:
        child = widget.get_first_child()
        while child is not None:
            if child.should_layout():
                child.allocate(width, height, baseline, None)
            child = child.get_next_sibling()


class ClipboardPicker(Gtk.Application):
    def __init__(
        self,
        theme: dict[str, str],
        warm: bool,
        *,
        resident: bool = True,
        theme_path: Path | None = None,
        state_dir: Path | None = None,
        store: ClipboardStore | None = None,
        enable_watcher: bool = True,
    ) -> None:
        super().__init__(application_id="org.kanso_os.ClipboardPicker")
        self.state_dir = state_dir or default_state_dir()
        settings = load_clipboard_preferences()
        self.store = store or ClipboardStore(
            pins_path=default_pins_path(self.state_dir),
            history_path=default_history_path(self.state_dir),
            settings=settings,
        )
        self.enable_watcher = enable_watcher
        self.watcher = ClipboardWatcher(
            self.store,
            on_change=lambda: GLib.idle_add(self._on_store_changed),
        )
        self.textures: dict[str, Gdk.Texture] = {}
        self.history: list[ClipboardItem] | None = None
        merged = {**DEFAULT_THEME, **theme}
        self.theme = merged
        self.palette = merged
        self.theme_path = theme_path
        self.warm = warm
        self.resident = resident or warm
        self.rows: dict[Gtk.ListBoxRow, ClipboardItem] = {}
        self.query = ""
        self.active_type = "all"
        self.css_provider = None
        self.listbox = None
        self.empty_placeholder = None
        self.status = None
        self.total_status = None
        self.status_sep = None
        self.type_dropdown = None
        self.pause_button = None
        self.settings_button = None
        self.inspector_preview = None
        self.inspector_meta_list = None
        self.pin_button = None
        self.pin_button_icon = None
        self.pin_button_label = None
        self.delete_button = None
        self.copy_button = None
        self.cursor_position_attempts = 0
        self.cursor_position_source = None
        self.window = None
        self.search = None
        self.clear_popover = None
        self.notice_banner = None
        self.notice_label = None
        self._notice_timeout_source = None
        self._login_bus = None
        self._login_sub_ids: list[int] = []
        self._register_actions()

    def _register_actions(self) -> None:
        reload_action = Gio.SimpleAction.new("reload-settings", None)
        reload_action.connect("activate", lambda *_: self.reload_settings())
        self.add_action(reload_action)

        lock_action = Gio.SimpleAction.new("screen-locked", None)
        lock_action.connect("activate", lambda *_: self.handle_screen_locked())
        self.add_action(lock_action)

    def _connect_logind_lock(self) -> None:
        if self._login_bus is not None:
            return
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        except GLib.Error:
            return
        self._login_bus = bus

        def on_lock(*_args) -> None:
            GLib.idle_add(self.handle_screen_locked)

        def on_props_changed(_conn, _sender, _path, _iface, _signal, params) -> None:
            try:
                iface, changed, _invalidated = params.unpack()
                if iface == "org.freedesktop.login1.Session" and changed.get("LockedHint") is True:
                    GLib.idle_add(self.handle_screen_locked)
            except Exception:
                pass

        self._login_sub_ids.append(
            bus.signal_subscribe(
                "org.freedesktop.login1",
                "org.freedesktop.login1.Session",
                "Lock",
                None,
                None,
                Gio.DBusSignalFlags.NONE,
                on_lock,
            )
        )
        self._login_sub_ids.append(
            bus.signal_subscribe(
                "org.freedesktop.login1",
                "org.freedesktop.DBus.Properties",
                "PropertiesChanged",
                None,
                "org.freedesktop.login1.Session",
                Gio.DBusSignalFlags.NONE,
                on_props_changed,
            )
        )

    def do_shutdown(self) -> None:
        self.watcher.stop()
        if self._login_bus is not None:
            for sub_id in self._login_sub_ids:
                try:
                    self._login_bus.signal_unsubscribe(sub_id)
                except Exception:
                    pass
            self._login_sub_ids.clear()
        Gtk.Application.do_shutdown(self)

    def reload_settings(self) -> None:
        latest = load_clipboard_preferences()
        self.store.update_settings(latest)
        self._prune_textures()
        if self.window is not None and self.window.get_mapped():
            self.load_entries_from_store()

    def handle_screen_locked(self) -> bool:
        self.watcher.clear_pending_secret_now()
        if self.store.settings.get("clear_on_lock", False):
            self.store.clear_unpinned()
            self._prune_textures()
            if self.window is not None and self.window.get_mapped():
                self.load_entries_from_store()
        return GLib.SOURCE_REMOVE

    def _on_store_changed(self) -> bool:
        self._prune_textures()
        if self.window is not None and self.window.get_mapped():
            self.load_entries_from_store()
        return GLib.SOURCE_REMOVE

    def _prune_textures(self) -> None:
        active = {item.digest for item in self.store.entries() if item.mime.startswith("image/")}
        for digest in list(self.textures):
            if digest not in active:
                self.textures.pop(digest, None)

    def get_texture(self, entry: ClipboardItem) -> Gdk.Texture | None:
        if not entry.mime.startswith("image/"):
            return None
        cached = self.textures.get(entry.digest)
        if cached is not None:
            return cached
        texture = texture_from_bytes(entry.payload)
        if texture is not None:
            self.textures[entry.digest] = texture
        return texture

    def do_activate(self) -> None:
        if self.window is not None:
            if self.window.get_mapped():
                self.dismiss()
                return
            self.present_window()
            return

        if self.enable_watcher:
            self.watcher.start()
            self._connect_logind_lock()

        from shell_material import configure_search_focus, make_close_button, make_search_field
        from shell_motion import attach_smooth_scroll
        from shell_typography import register

        register(self.palette)
        self.install_css()
        self.listbox = Gtk.ListBox()
        self.empty_placeholder = Gtk.Label(xalign=0)
        window = Gtk.ApplicationWindow(application=self)
        window.set_title("Clipboard")
        window.set_default_size(940, 636)
        window.set_size_request(860, 540)
        window.set_resizable(True)
        window.set_decorated(False)
        window.connect("close-request", self.on_close_request)
        self.window = window
        from native_material_client import attach

        if self.palette.get("material") not in {
            "sea_glass",
            "cloud",
            "y2k",
            "y2k_v2",
            "y2k_light",
            "y2k_air",
            "dot_mono",
            "dot_spectrum",
        }:
            attach(window, theme=self.palette.get("theme"))

        keyboard = Gtk.EventControllerKey()
        keyboard.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keyboard.connect("key-pressed", self.on_key_pressed)
        window.add_controller(keyboard)

        overlay = Gtk.Overlay()
        overlay.set_hexpand(True)
        overlay.set_vexpand(True)
        window.set_child(overlay)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        root.add_css_class("picker-root")
        root.set_hexpand(True)
        root.set_vexpand(True)
        overlay.set_child(root)
        self.overlay = overlay

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        from shell_inlay import Label

        title = Label(label="Clipboard", xalign=0)
        title.add_css_class("title")
        title.set_margin_end(4)
        header.append(title)

        search_shell, search = make_search_field("Search clipboard…", self.on_search_changed)
        self.search = search
        header.append(search_shell)
        configure_search_focus(window, search_shell, search)

        type_filter = Gtk.DropDown.new_from_strings([label for _slug, label in TYPE_FILTER_OPTIONS])
        type_filter.add_css_class("type-filter")
        type_filter.set_focusable(True)
        type_filter.set_valign(Gtk.Align.CENTER)
        type_filter.set_tooltip_text("Filter by content type (Ctrl+T)")
        type_filter.connect("notify::selected", self.on_type_filter_changed)
        self.type_dropdown = type_filter
        header.append(type_filter)

        pause_btn = Gtk.ToggleButton()
        pause_btn.add_css_class("header-action")
        pause_btn.add_css_class("pause-toggle-button")
        pause_btn.set_focusable(True)
        pause_btn.set_valign(Gtk.Align.CENTER)
        self.pause_icon = Gtk.Image.new_from_icon_name("media-playback-pause-symbolic")
        self.pause_icon.set_pixel_size(15)
        pause_btn.set_child(self.pause_icon)
        pause_btn.set_tooltip_text("Pause clipboard recording (Private mode)")
        pause_btn.connect("toggled", self.on_pause_toggled)
        self.pause_button = pause_btn
        header.append(pause_btn)

        settings_btn = Gtk.Button()
        settings_btn.add_css_class("header-action")
        settings_btn.set_focusable(True)
        settings_btn.set_valign(Gtk.Align.CENTER)
        settings_icon = Gtk.Image.new_from_icon_name("emblem-system-symbolic")
        settings_icon.set_pixel_size(15)
        settings_btn.set_child(settings_icon)
        settings_btn.set_tooltip_text("Clipboard settings (System Settings → Keyboard & mouse)")
        settings_btn.connect("clicked", lambda *_: self.open_in_system_settings())
        self.settings_button = settings_btn
        header.append(settings_btn)

        close = make_close_button(self.dismiss)
        header.append(close)
        root.append(header)

        self.listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.listbox.set_activate_on_single_click(True)
        self.listbox.add_css_class("clipboard-list")
        self.listbox.set_filter_func(self.filter_row)
        self.listbox.connect("row-activated", lambda _box, row: self.copy_row(row))
        self.listbox.connect("row-selected", self.on_row_selected)
        self.empty_placeholder.set_halign(Gtk.Align.FILL)
        self.empty_placeholder.set_valign(Gtk.Align.START)
        self.empty_placeholder.add_css_class("empty-state")
        self.listbox.set_placeholder(self.empty_placeholder)

        history = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        history.append(self.listbox)

        older_content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.older_label = Gtk.Label(label="Show older entries")
        older_content.append(self.older_label)
        older_content.append(Gtk.Image.new_from_icon_name("go-down-symbolic"))
        self.older_button = Gtk.Button(child=older_content, halign=Gtk.Align.CENTER, visible=False)
        self.older_button.add_css_class("older-button")
        self.older_button.connect("clicked", self.append_older_page)
        history.append(self.older_button)

        viewport = Gtk.Viewport(scroll_to_focus=False)
        viewport.set_child(history)
        gallery = Gtk.ScrolledWindow()
        gallery.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        gallery.set_overlay_scrolling(False)
        gallery.set_vexpand(True)
        gallery.set_hexpand(False)
        gallery.set_size_request(388, -1)
        gallery.add_css_class("clipboard-pane-list")
        gallery.set_child(viewport)
        self.gallery = gallery
        self._list_scroller = attach_smooth_scroll(gallery)
        self._pending_inspector_source = None

        split = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        split.add_css_class("clipboard-split")
        split.set_vexpand(True)
        split.set_hexpand(True)
        split.append(gallery)

        divider = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
        divider.add_css_class("split-divider")
        split.append(divider)

        inspector = self.build_inspector()
        split.append(inspector)
        root.append(split)

        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        footer.add_css_class("clipboard-footer")
        footer_left = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        footer_left.set_valign(Gtk.Align.CENTER)
        self.status = Gtk.Label(xalign=0)
        self.status.add_css_class("status")
        self.total_status = Gtk.Label(xalign=0)
        self.total_status.add_css_class("status")
        self.total_status.add_css_class("status-total")
        count_stack = Gtk.Stack(halign=Gtk.Align.START, valign=Gtk.Align.CENTER)
        count_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        count_stack.set_transition_duration(120)
        count_stack.add_named(self.status, "shown")
        count_stack.add_named(self.total_status, "total")
        count_stack.set_visible_child(self.status)
        count_hover = Gtk.EventControllerMotion()
        count_hover.connect("enter", lambda *_args: count_stack.set_visible_child(self.total_status))
        count_hover.connect("leave", lambda *_args: count_stack.set_visible_child(self.status))
        count_stack.add_controller(count_hover)
        self.status_sep = None
        footer_left.append(count_stack)

        self.clear_button = self.make_clear_button()
        footer_left.append(self.clear_button)
        footer.append(footer_left)

        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        footer.append(spacer)

        footer.append(self.build_action_bar())
        self.notice_banner = self.build_notice_banner()
        root.append(self.notice_banner)
        self.update_inspector(None)
        root.append(footer)

        if self.resident:
            self.hold()
        if self.warm:
            return
        self.present_window()

    def on_pause_toggled(self, button: Gtk.ToggleButton) -> None:
        paused = button.get_active()
        self.watcher.paused = paused
        if paused:
            button.add_css_class("is-paused")
            self.pause_icon.set_from_icon_name("media-playback-start-symbolic")
            button.set_tooltip_text("Resume clipboard recording")
        else:
            button.remove_css_class("is-paused")
            self.pause_icon.set_from_icon_name("media-playback-pause-symbolic")
            button.set_tooltip_text("Pause clipboard recording (Private mode)")

    def build_notice_banner(self) -> Gtk.Box:
        banner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        banner.add_css_class("clipboard-notice")
        banner.set_visible(False)
        icon = Gtk.Image.new_from_icon_name("dialog-warning-symbolic")
        icon.set_pixel_size(15)
        icon.add_css_class("clipboard-notice-icon")
        label = Gtk.Label(label="", xalign=0)
        label.set_wrap(True)
        label.set_hexpand(True)
        label.add_css_class("clipboard-notice-text")
        banner.append(icon)
        banner.append(label)
        self.notice_label = label
        return banner

    def show_notice(self, message: str) -> None:
        if getattr(self, "_notice_timeout_source", None) is not None:
            GLib.source_remove(self._notice_timeout_source)
            self._notice_timeout_source = None
        if getattr(self, "notice_label", None) is not None and getattr(self, "notice_banner", None) is not None:
            self.notice_label.set_text(message)
            self.notice_banner.set_visible(True)

            def hide_notice() -> bool:
                self._notice_timeout_source = None
                if self.notice_banner is not None:
                    self.notice_banner.set_visible(False)
                return GLib.SOURCE_REMOVE

            self._notice_timeout_source = GLib.timeout_add_seconds(5, hide_notice)
        elif getattr(self, "status", None) is not None:
            self.status.set_text(message)

    def clear_notice(self) -> None:
        if getattr(self, "_notice_timeout_source", None) is not None:
            GLib.source_remove(self._notice_timeout_source)
            self._notice_timeout_source = None
        if getattr(self, "notice_banner", None) is not None:
            self.notice_banner.set_visible(False)

    def build_action_bar(self) -> Gtk.Box:
        action_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        action_bar.set_halign(Gtk.Align.END)
        action_bar.set_valign(Gtk.Align.CENTER)

        pin_content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        pin_icon = make_pin_icon(16, filled=False)
        pin_icon.add_css_class("pin-glyph")
        self.pin_button_icon = pin_icon
        pin_label = Gtk.Label(label="Pin")
        self.pin_button_label = pin_label
        pin_content.append(pin_icon)
        pin_content.append(pin_label)
        pin_btn = Gtk.Button(child=pin_content)
        pin_btn.add_css_class("pin-action-button")
        pin_btn.set_focusable(True)
        pin_btn.set_sensitive(False)
        pin_btn.set_valign(Gtk.Align.CENTER)
        pin_btn.set_tooltip_text("Pin entry to keep it across reboots (Alt+P)")
        pin_btn.connect("clicked", lambda *_: self.toggle_pin_row(self.listbox.get_selected_row()))
        self.pin_button = pin_btn
        action_bar.append(pin_btn)

        del_content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        del_icon = Gtk.Image.new_from_icon_name("user-trash-symbolic")
        del_icon.set_pixel_size(14)
        del_label = Gtk.Label(label="Delete Entry")
        del_key = Gtk.Label(label="Del")
        del_key.add_css_class("keycap-badge")
        del_content.append(del_icon)
        del_content.append(del_label)
        del_content.append(del_key)
        del_btn = Gtk.Button(child=del_content)
        del_btn.add_css_class("delete-action-button")
        del_btn.set_focusable(True)
        del_btn.set_sensitive(False)
        del_btn.set_valign(Gtk.Align.CENTER)
        del_btn.set_tooltip_text("Delete selected entry (Del)")
        del_btn.connect("clicked", lambda *_: self.delete_row(self.listbox.get_selected_row()))
        self.delete_button = del_btn
        action_bar.append(del_btn)

        copy_content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        copy_icon = Gtk.Image.new_from_icon_name("edit-copy-symbolic")
        copy_icon.set_pixel_size(14)
        copy_label = Gtk.Label(label="Copy to Clipboard")
        copy_key = Gtk.Label(label="↵")
        copy_key.add_css_class("keycap-badge")
        copy_content.append(copy_icon)
        copy_content.append(copy_label)
        copy_content.append(copy_key)
        copy_btn = Gtk.Button(child=copy_content)
        copy_btn.add_css_class("copy-action-button")
        copy_btn.set_focusable(True)
        copy_btn.set_sensitive(False)
        copy_btn.set_valign(Gtk.Align.CENTER)
        copy_btn.connect("clicked", lambda *_: self.copy_row(self.listbox.get_selected_row()))
        self.copy_button = copy_btn
        action_bar.append(copy_btn)
        return action_bar

    def build_inspector(self) -> Gtk.Box:
        inspector = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        inspector.add_css_class("clipboard-inspector")
        inspector.set_hexpand(True)
        inspector.set_vexpand(True)

        preview_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        preview_box.add_css_class("inspector-preview-box")
        preview_box.set_vexpand(True)
        preview_box.set_hexpand(True)
        self.inspector_preview = preview_box
        inspector.append(preview_box)

        meta_sep = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        meta_sep.add_css_class("inspector-divider")
        inspector.append(meta_sep)

        meta_section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        meta_section.add_css_class("inspector-meta")
        meta_heading = Gtk.Label(label="Information", xalign=0)
        meta_heading.add_css_class("inspector-section-title")
        meta_section.append(meta_heading)

        meta_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.inspector_meta_list = meta_list
        meta_section.append(meta_list)
        inspector.append(meta_section)

        return inspector

    def on_row_selected(self, _listbox, row) -> None:
        entry = self.rows.get(row) if row is not None else None
        scroller = getattr(self, "_list_scroller", None)
        pending = getattr(self, "_pending_inspector_source", None)
        if pending is not None:
            GLib.source_remove(pending)
            self._pending_inspector_source = None
        if scroller is not None and scroller.scrolling:
            def deferred() -> bool:
                self._pending_inspector_source = None
                current = self.listbox.get_selected_row() if self.listbox is not None else None
                self.update_inspector(self.rows.get(current) if current is not None else None)
                return GLib.SOURCE_REMOVE

            self._pending_inspector_source = GLib.timeout_add(35, deferred)
            return
        self.update_inspector(entry)

    def update_inspector(self, entry: ClipboardItem | None) -> None:
        if self.inspector_preview is None or self.inspector_meta_list is None:
            return
        while (child := self.inspector_preview.get_first_child()) is not None:
            self.inspector_preview.remove(child)
        while (child := self.inspector_meta_list.get_first_child()) is not None:
            self.inspector_meta_list.remove(child)
        self.inspector_preview.remove_css_class("preview-has-image")

        has_entry = entry is not None
        if self.copy_button is not None:
            self.copy_button.set_sensitive(has_entry)
        if getattr(self, "delete_button", None) is not None:
            self.delete_button.set_sensitive(has_entry)
        if getattr(self, "pin_button", None) is not None:
            self.pin_button.set_sensitive(has_entry)
            is_pinned = bool(has_entry and entry.pinned)
            if is_pinned:
                self.pin_button.add_css_class("is-pinned")
                if self.pin_button_label is not None:
                    self.pin_button_label.set_text("Unpin")
            else:
                self.pin_button.remove_css_class("is-pinned")
                if self.pin_button_label is not None:
                    self.pin_button_label.set_text("Pin")
            if getattr(self, "pin_button_icon", None) is not None:
                self.pin_button_icon._pin_filled = is_pinned
                self.pin_button_icon.queue_draw()

        if entry is None:
            empty_box = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=8,
                valign=Gtk.Align.CENTER,
                halign=Gtk.Align.CENTER,
            )
            empty_box.set_vexpand(True)
            icon = Gtk.Image.new_from_icon_name("edit-paste-symbolic")
            icon.set_pixel_size(32)
            icon.add_css_class("inspector-empty-icon")
            msg = Gtk.Label(label="Select an entry to inspect")
            msg.add_css_class("inspector-empty-text")
            empty_box.append(icon)
            empty_box.append(msg)
            self.inspector_preview.append(empty_box)
            return

        color_hex = parse_color_hex(entry.full_text)
        if color_hex is not None:
            color_box = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=10,
                valign=Gtk.Align.CENTER,
                halign=Gtk.Align.CENTER,
            )
            color_box.set_vexpand(True)
            swatch = Gtk.DrawingArea()
            swatch.set_content_width(84)
            swatch.set_content_height(84)
            swatch.set_halign(Gtk.Align.CENTER)
            rgba = Gdk.RGBA()
            rgba.parse(color_hex[:7])
            lum = 0.2126 * rgba.red + 0.7152 * rgba.green + 0.0722 * rgba.blue

            def draw_large_swatch(_area, ctx, w: int, h: int) -> None:
                cx, cy = w / 2, h / 2
                radius = min(w, h) / 2 - 4
                ctx.arc(cx, cy, radius, 0, 6.2832)
                ctx.set_source_rgba(rgba.red, rgba.green, rgba.blue, 1.0)
                ctx.fill_preserve()
                if lum > 0.65:
                    ctx.set_source_rgba(0.05, 0.08, 0.14, 0.28)
                else:
                    ctx.set_source_rgba(1.0, 1.0, 1.0, 0.28)
                ctx.set_line_width(2.0)
                ctx.stroke()

            swatch.set_draw_func(draw_large_swatch)
            hex_label = Gtk.Label(label=color_hex)
            hex_label.add_css_class("inspector-color-hex")
            rgb_label = Gtk.Label(label=format_rgb_summary(color_hex))
            rgb_label.add_css_class("inspector-color-rgb")
            color_box.append(swatch)
            color_box.append(hex_label)
            color_box.append(rgb_label)
            self.inspector_preview.append(color_box)
        elif entry.mime.startswith("image/"):
            texture = self.get_texture(entry)
            if texture is not None:
                self.inspector_preview.add_css_class("preview-has-image")
                frame = Gtk.Box(valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER)
                frame.add_css_class("inspector-image-frame")
                frame.set_overflow(Gtk.Overflow.HIDDEN)
                frame.set_vexpand(True)
                frame.set_hexpand(True)
                picture = Gtk.Picture.new_for_paintable(texture)
                picture.set_content_fit(Gtk.ContentFit.CONTAIN)
                picture.set_can_shrink(True)
                picture.set_hexpand(True)
                picture.set_vexpand(True)
                picture.add_css_class("inspector-image")
                frame.append(picture)
                self.inspector_preview.append(frame)
            else:
                missing_box = Gtk.Box(
                    orientation=Gtk.Orientation.VERTICAL,
                    spacing=8,
                    valign=Gtk.Align.CENTER,
                    halign=Gtk.Align.CENTER,
                )
                missing_box.set_vexpand(True)
                icon = Gtk.Image.new_from_icon_name("image-missing-symbolic")
                icon.set_pixel_size(36)
                icon.add_css_class("inspector-empty-icon")
                msg = Gtk.Label(label="Image preview unavailable")
                msg.add_css_class("inspector-empty-text")
                missing_box.append(icon)
                missing_box.append(msg)
                self.inspector_preview.append(missing_box)
        else:
            scroller = Gtk.ScrolledWindow()
            scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            scroller.set_vexpand(True)
            scroller.set_hexpand(True)
            from shell_motion import attach_smooth_scroll

            attach_smooth_scroll(scroller)
            is_short = len(entry.full_text) <= 280 and entry.full_text.count("\n") <= 6
            is_mono = entry.type_label == "Link" or (
                "\n" not in entry.full_text
                and ("/" in entry.full_text or "--" in entry.full_text or "=" in entry.full_text)
            )
            text_box = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=10,
                valign=Gtk.Align.CENTER if is_short else Gtk.Align.START,
            )
            text_box.set_vexpand(is_short)
            text_box.add_css_class("inspector-text-wrap")
            if entry.type_label == "Link":
                parsed = urlsplit(entry.full_text.strip())
                if parsed.netloc:
                    host_chip = Gtk.Box(
                        orientation=Gtk.Orientation.HORIZONTAL,
                        spacing=6,
                        halign=Gtk.Align.START,
                    )
                    host_chip.add_css_class("inspector-host-chip")
                    link_icon = Gtk.Image.new_from_icon_name("insert-link-symbolic")
                    link_icon.set_pixel_size(14)
                    host_chip.append(link_icon)
                    host_chip.append(Gtk.Label(label=parsed.netloc))
                    text_box.append(host_chip)
            text_label = Gtk.Label(label=entry.full_text, xalign=0, yalign=0)
            text_label.set_wrap(True)
            text_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            text_label.set_selectable(True)
            text_label.add_css_class("inspector-text")
            if is_mono:
                text_label.add_css_class("inspector-mono")
            elif is_short and len(entry.full_text) <= 160:
                text_label.add_css_class("inspector-text-compact")
            text_box.append(text_label)
            scroller.set_child(text_box)
            self.inspector_preview.append(scroller)

        storage_label = (
            "Pinned (saved)"
            if entry.pinned
            else ("Saved on disk" if self.store.persist_history else "Memory only")
        )
        rows_meta: list[tuple[str, str]] = [
            ("Content type", entry_display_kind(entry)),
            ("Storage", storage_label),
        ]
        if entry.mime.startswith("image/"):
            if entry.image_dims:
                rows_meta.append(("Resolution", f"{entry.image_dims[0]}×{entry.image_dims[1]}"))
            rows_meta.append(("Size", format_size(entry.size_bytes)))
            rows_meta.append(("Format", entry.mime.split(";", 1)[0]))
        elif color_hex is not None:
            rows_meta.append(("Value", format_rgb_summary(color_hex)))
            rows_meta.append(("Format", "Hex color"))
        elif entry.type_label == "Link":
            parsed = urlsplit(entry.full_text.strip())
            if parsed.netloc:
                rows_meta.append(("Host", parsed.netloc))
            rows_meta.append(("Length", f"{len(entry.full_text)} chars"))
        else:
            line_count = entry.full_text.count("\n") + 1
            word_count = len(entry.full_text.split())
            rows_meta.append(
                (
                    "Length",
                    f"{len(entry.full_text)} chars · {word_count} word{'' if word_count == 1 else 's'} · {line_count} line{'' if line_count == 1 else 's'}",
                )
            )
            rows_meta.append(("Format", entry.mime.split(";", 1)[0]))

        for index, (key_label, val_label) in enumerate(rows_meta):
            if index > 0:
                row_sep = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
                row_sep.add_css_class("inspector-meta-sep")
                self.inspector_meta_list.append(row_sep)
            meta_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            meta_row.add_css_class("inspector-meta-row")
            key = Gtk.Label(label=key_label, xalign=0)
            key.set_hexpand(True)
            key.add_css_class("inspector-meta-key")
            val = Gtk.Label(label=val_label, xalign=1)
            val.set_ellipsize(Pango.EllipsizeMode.END)
            val.set_single_line_mode(True)
            val.add_css_class("inspector-meta-value")
            meta_row.append(key)
            meta_row.append(val)
            self.inspector_meta_list.append(meta_row)

    def load_entries_from_store(self, *, select_id: str | None = None, reposition_cursor: bool = False) -> None:
        if select_id is None and self.listbox is not None:
            current = self.listbox.get_selected_row()
            if current in self.rows:
                select_id = self.rows[current].item_id
        for row in list(self.rows):
            self.listbox.remove(row)
        self.rows.clear()
        self.history = self.store.entries()
        page_size = max(INITIAL_PAGE_SIZE, len(self.history) if self.query or self.active_type != "all" else INITIAL_PAGE_SIZE)
        for entry in self.history[:page_size]:
            row = self.make_row(entry)
            self.rows[row] = entry
            self.listbox.append(row)
        self.older_label.set_text("Show older entries")
        self.older_button.set_visible(len(self.rows) < len(self.history))

        visible = self.visible_rows()
        chosen = None
        if select_id is not None:
            chosen = next((row for row in visible if self.rows[row].item_id == select_id), None)
        if chosen is None and visible:
            chosen = visible[0]
        self.listbox.select_row(chosen)
        self.update_inspector(self.rows.get(chosen) if chosen is not None else None)
        self.refresh_status(visible_count=len(visible))
        if reposition_cursor:
            self.cursor_position_attempts = 0
            self.cursor_position_source = GLib.timeout_add(40, self.position_cursor_on_first_entry)

    def append_older_page(self, *_args) -> None:
        if self.history is None:
            return
        offset = len(self.rows)
        next_batch = self.history[offset:offset + OLDER_PAGE_SIZE]
        first_new_row = None
        for entry in next_batch:
            row = self.make_row(entry)
            self.rows[row] = entry
            self.listbox.append(row)
            if first_new_row is None and self.filter_row(row):
                first_new_row = row

        has_older = len(self.rows) < len(self.history)
        if self.older_button.has_focus():
            if first_new_row is not None:
                first_new_row.add_tick_callback(self.focus_loaded_row)
            elif not has_older:
                self.search.grab_focus()
        self.older_button.set_visible(has_older)
        visible = self.visible_rows()
        if visible and self.listbox.get_selected_row() is None:
            self.listbox.select_row(visible[0])
        self.update_inspector(self.rows.get(self.listbox.get_selected_row()))
        self.refresh_status(visible_count=len(visible))

    def focus_loaded_row(self, row, _clock) -> bool:
        if not row.get_mapped():
            return GLib.SOURCE_REMOVE
        if not row.get_height():
            return GLib.SOURCE_CONTINUE
        self.listbox.select_row(row)
        row.grab_focus()
        return GLib.SOURCE_REMOVE

    def reset_view(self) -> None:
        for row in list(self.rows):
            self.listbox.remove(row)
        self.rows.clear()
        self.history = None
        self.active_type = "all"
        if self.type_dropdown is not None:
            self.type_dropdown.set_selected(0)
        self.older_button.set_visible(False)
        self.update_inspector(None)
        self.refresh_status()

    def present_window(self) -> None:
        if self.window is None:
            return
        if self.theme_path is not None:
            latest = load_theme(self.theme_path)
            if latest != self.palette:
                self.palette = latest
                self.theme = latest
                self.install_css()
        self.search.set_text("")
        self.query = ""
        self.active_type = "all"
        if self.type_dropdown is not None:
            self.type_dropdown.set_selected(0)
        self.window.present()
        self.window.set_focus(None)
        self.load_entries_from_store(reposition_cursor=True)

    def dismiss(self) -> None:
        self.clear_notice()
        if self.clear_popover is not None and self.clear_popover.get_visible():
            self.clear_popover.popdown()
        if self.resident and self.window is not None:
            self.window.set_visible(False)
            if self.cursor_position_source is not None:
                GLib.source_remove(self.cursor_position_source)
                self.cursor_position_source = None
            self.reset_view()
        else:
            self.quit()

    def on_close_request(self, _window) -> bool:
        if self.resident:
            self.dismiss()
        else:
            self.quit()
        return True

    def position_cursor_on_first_entry(self) -> bool:
        self.cursor_position_attempts += 1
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
            visible = self.visible_rows()
            target = visible[0] if visible else self.empty_placeholder
            if client and self.window is not None:
                success, bounds = target.compute_bounds(self.window)
                if not success or bounds.get_width() <= 0 or bounds.get_height() <= 0:
                    return self.retry_cursor_position()
                left, top = client["at"]
                cursor_x = left + round(bounds.get_x() + bounds.get_width() / 2)
                cursor_y = top + round(bounds.get_y() + bounds.get_height() / 2)
                subprocess.run(
                    [
                        "hyprctl",
                        "dispatch",
                        f"hl.dsp.cursor.move({{ x = {int(cursor_x)}, y = {int(cursor_y)} }})",
                    ],
                    check=False,
                    capture_output=True,
                    timeout=1,
                )
                self.cursor_position_source = None
                return GLib.SOURCE_REMOVE
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError, KeyError, TypeError):
            self.cursor_position_attempts = 12
        return self.retry_cursor_position()

    def retry_cursor_position(self) -> bool:
        if self.cursor_position_attempts < 12:
            return GLib.SOURCE_CONTINUE
        self.cursor_position_source = None
        return GLib.SOURCE_REMOVE

    def make_entry_leading(self, entry: ClipboardItem) -> Gtk.Widget:
        box = Gtk.Box(valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER)
        box.set_size_request(24, 24)
        box.set_hexpand(False)
        box.add_css_class("entry-leading")
        color_hex = parse_color_hex(entry.full_text)
        if color_hex is not None:
            swatch = Gtk.DrawingArea()
            swatch.set_content_width(16)
            swatch.set_content_height(16)
            swatch.set_valign(Gtk.Align.CENTER)
            swatch.set_halign(Gtk.Align.CENTER)
            rgba = Gdk.RGBA()
            rgba.parse(color_hex[:7])
            lum = 0.2126 * rgba.red + 0.7152 * rgba.green + 0.0722 * rgba.blue

            def draw_dot(_area, ctx, w: int, h: int) -> None:
                ctx.arc(w / 2, h / 2, min(w, h) / 2 - 1.0, 0, 6.2832)
                ctx.set_source_rgba(rgba.red, rgba.green, rgba.blue, 1.0)
                ctx.fill_preserve()
                if lum > 0.65:
                    ctx.set_source_rgba(0.05, 0.08, 0.14, 0.35)
                else:
                    ctx.set_source_rgba(1.0, 1.0, 1.0, 0.35)
                ctx.set_line_width(1.2)
                ctx.stroke()

            swatch.set_draw_func(draw_dot)
            box.append(swatch)
            return box
        if entry.mime.startswith("image/"):
            texture = self.get_texture(entry)
            if texture is not None:
                thumb_frame = Gtk.Box(valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER)
                thumb_frame.set_layout_manager(SquareThumbLayout(22))
                thumb_frame.add_css_class("entry-thumb-frame")
                thumb_frame.set_overflow(Gtk.Overflow.HIDDEN)
                picture = Gtk.Picture.new_for_paintable(texture)
                picture.set_content_fit(Gtk.ContentFit.COVER)
                picture.set_can_shrink(True)
                thumb_frame.append(picture)
                box.append(thumb_frame)
                return box
            icon = Gtk.Image.new_from_icon_name("image-x-generic-symbolic")
            icon.set_pixel_size(16)
            icon.add_css_class("entry-icon")
            box.append(icon)
            return box
        icon_name = "insert-link-symbolic" if entry.type_label == "Link" else "text-x-generic-symbolic"
        icon = Gtk.Image.new_from_icon_name(icon_name)
        icon.set_pixel_size(16)
        icon.add_css_class("entry-icon")
        box.append(icon)
        return box

    def make_row(self, entry: ClipboardItem):
        row = Gtk.ListBoxRow()
        row.set_activatable(True)
        pointer = Gtk.EventControllerMotion()
        pointer.connect("enter", lambda controller, *_args: self.listbox.select_row(controller.get_widget()))
        row.add_controller(pointer)
        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        content.add_css_class("entry-content")

        content.append(self.make_entry_leading(entry))

        is_image = entry.mime.startswith("image/")
        label_text = entry_list_label(entry)
        text = Gtk.Label(label=label_text, xalign=0, yalign=0.5)
        text.set_ellipsize(Pango.EllipsizeMode.END)
        text.set_single_line_mode(True)
        text.set_valign(Gtk.Align.FILL)
        text.set_hexpand(True)
        text.add_css_class("text-preview")
        if is_image and self.get_texture(entry) is None:
            text.add_css_class("empty-preview")
        content.append(text)

        if entry.pinned:
            pin_badge = make_pin_icon(15, filled=True)
            pin_badge.add_css_class("entry-pin-icon")
            content.append(pin_badge)

        row.set_child(content)
        return row

    def make_clear_button(self):
        clear_button = Gtk.Button(label="Clear all")
        clear_button.add_css_class("clear-button")
        clear_button.set_focusable(True)
        clear_button.set_valign(Gtk.Align.CENTER)
        clear_button.set_tooltip_text("Clear unpinned clipboard history")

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
        card.set_size_request(360, -1)

        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        icon_badge = Gtk.Box(valign=Gtk.Align.START, halign=Gtk.Align.CENTER)
        icon_badge.add_css_class("modal-icon-badge")
        warn_icon = Gtk.Image.new_from_icon_name("user-trash-symbolic")
        warn_icon.set_pixel_size(18)
        warn_icon.set_halign(Gtk.Align.CENTER)
        warn_icon.set_valign(Gtk.Align.CENTER)
        warn_icon.set_hexpand(True)
        warn_icon.set_vexpand(True)
        icon_badge.append(warn_icon)
        head.append(icon_badge)

        text_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        text_col.set_hexpand(True)
        title = Gtk.Label(label="Clear clipboard history?", xalign=0)
        title.add_css_class("modal-title")
        detail = Gtk.Label(
            label="This removes all unpinned history entries. Pinned items are kept.",
            xalign=0,
        )
        detail.set_wrap(True)
        detail.set_max_width_chars(34)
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
        confirm = Gtk.Button(label="Clear all")
        confirm.add_css_class("modal-danger")
        confirm.connect("clicked", self.clear_history)
        actions.append(cancel)
        actions.append(confirm)
        card.append(actions)

        center_holder = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        center_holder.set_hexpand(True)
        center_holder.set_vexpand(True)
        center_holder.set_halign(Gtk.Align.CENTER)
        center_holder.set_valign(Gtk.Align.CENTER)
        center_holder.append(card)
        scrim.append(center_holder)
        self.overlay.add_overlay(scrim)

        class _ClearModal:
            def popup(self_modal) -> None:
                scrim.set_visible(True)
                cancel.grab_focus()

            def popdown(self_modal) -> None:
                scrim.set_visible(False)
                if self.window is not None:
                    self.window.set_focus(None)

            def get_visible(self_modal) -> bool:
                return scrim.get_visible()

        modal = _ClearModal()
        cancel.connect("clicked", lambda *_: modal.popdown())

        scrim_click = Gtk.GestureClick()
        scrim_click.set_button(1)
        scrim_click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)

        def on_scrim_pressed(_gesture, _n_press, x: float, y: float) -> None:
            ok, bounds = card.compute_bounds(scrim)
            if ok and not (
                bounds.get_x() <= x <= bounds.get_x() + bounds.get_width()
                and bounds.get_y() <= y <= bounds.get_y() + bounds.get_height()
            ):
                modal.popdown()

        scrim_click.connect("pressed", on_scrim_pressed)
        scrim.add_controller(scrim_click)

        clear_button.connect("clicked", lambda *_: modal.popup())
        self.clear_popover = modal
        self.clear_confirm_button = confirm
        return clear_button

    def open_in_system_settings(self) -> None:
        script = Path(__file__).resolve().with_name("settings_app.py")
        try:
            subprocess.Popen(
                [sys.executable, str(script), "--page", "input", "--section", "clipboard"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            pass
        self.dismiss()

    def clear_history(self, _button) -> None:
        self.store.clear_unpinned()
        self._prune_textures()
        if self.clear_popover is not None:
            self.clear_popover.popdown()
        total, pinned = self.store.counts()
        if pinned > 0 and self.window is not None and self.window.get_mapped():
            self.load_entries_from_store()
            return
        if self.resident:
            self.dismiss()
        else:
            self.quit()

    def toggle_pin_row(self, row) -> None:
        if row is None or row not in self.rows:
            return
        entry = self.rows[row]
        try:
            updated = self.store.toggle_pin(entry.item_id)
        except (OSError, ValueError) as err:
            self.show_notice(str(err))
            return
        self.clear_notice()
        if updated is not None:
            self.load_entries_from_store(select_id=updated.item_id)

    def filter_row(self, row) -> bool:
        entry = self.rows[row]
        active = getattr(self, "active_type", "all")
        if active == "pinned":
            if not entry.pinned:
                return False
        elif active != "all" and entry_category(entry) != active:
            return False
        return not self.query or self.query in entry.searchable

    def on_type_filter_changed(self, dropdown, _param) -> None:
        index = dropdown.get_selected()
        if 0 <= index < len(TYPE_FILTER_OPTIONS):
            self.active_type = TYPE_FILTER_OPTIONS[index][0]
        else:
            self.active_type = "all"
        if self.history is not None and len(self.rows) < len(self.history) and self.active_type != "all":
            self.load_entries_from_store()
            return
        self.listbox.invalidate_filter()
        visible = self.visible_rows()
        selected = visible[0] if visible else None
        self.listbox.select_row(selected)
        self.update_inspector(self.rows.get(selected) if selected is not None else None)
        self.refresh_status(visible_count=len(visible))
        if self.window is not None and self.window.get_mapped():
            self.window.set_focus(None)

    def on_search_changed(self, entry) -> None:
        self.query = entry.get_text().strip().casefold()
        if self.query and self.history is not None and len(self.rows) < len(self.history):
            for item in self.history[len(self.rows):]:
                row = self.make_row(item)
                self.rows[row] = item
                self.listbox.append(row)
            self.older_button.set_visible(False)
        self.listbox.invalidate_filter()
        visible = self.visible_rows()
        selected = visible[0] if visible else None
        self.listbox.select_row(selected)
        self.update_inspector(self.rows.get(selected) if selected is not None else None)
        self.refresh_status(visible_count=len(visible))

    def refresh_status(self, visible_count: int | None = None) -> None:
        if visible_count is None:
            visible_count = len(self.visible_rows())
        sep = getattr(self, "status_sep", None)
        if self.history is None:
            self.status.set_text("")
            self.total_status.set_text("")
            if sep is not None:
                sep.set_visible(False)
            return
        total = len(self.history)
        pinned = sum(1 for item in self.history if item.pinned)
        unpinned = total - pinned
        self.status.set_text(f"{visible_count} entr{'y' if visible_count == 1 else 'ies'} shown")
        pin_suffix = f" · {pinned} pinned" if pinned else ""
        self.total_status.set_text(f"{total} entr{'y' if total == 1 else 'ies'} total{pin_suffix}")
        if sep is not None:
            sep.set_visible(True)
        if getattr(self, "clear_button", None) is not None:
            self.clear_button.set_sensitive(unpinned > 0)
        has_filter = bool(self.query) or getattr(self, "active_type", "all") != "all"
        if has_filter:
            self.empty_placeholder.set_text("No matching entries")
        elif getattr(self, "watcher", None) is not None and self.watcher.paused:
            self.empty_placeholder.set_text("Clipboard recording is paused")
        else:
            self.empty_placeholder.set_text("Clipboard history is empty")

    def visible_rows(self):
        return [row for row in self.rows if self.filter_row(row)]

    def ensure_widget_visible(self, widget) -> None:
        gallery = getattr(self, "gallery", None)
        if gallery is None or widget is None:
            return
        vadj = gallery.get_vadjustment()
        if vadj is None:
            return
        viewport = gallery.get_child()
        content = viewport.get_child() if viewport is not None else None
        if content is None:
            return
        ok, bounds = widget.compute_bounds(content)
        if not ok or bounds.get_height() <= 0:
            return
        top = bounds.get_y()
        bottom = top + bounds.get_height()
        val = vadj.get_value()
        page = vadj.get_page_size()
        if top < val + 4:
            vadj.set_value(max(vadj.get_lower(), top - 4))
        elif bottom > val + page - 4:
            max_val = max(vadj.get_lower(), vadj.get_upper() - page)
            vadj.set_value(min(max_val, bottom - page + 4))

    def move_selection(self, direction: int, wrap: bool = False) -> None:
        visible = self.visible_rows()
        current = self.listbox.get_selected_row()
        if self.older_button.get_visible():
            visible.append(self.older_button)
            if self.older_button.has_focus():
                current = self.older_button
        if not visible:
            return
        try:
            index = visible.index(current)
        except ValueError:
            index = -1 if direction > 0 else 0
        target = (
            (index + direction) % len(visible)
            if wrap
            else max(0, min(len(visible) - 1, index + direction))
        )
        chosen = visible[target]
        if chosen != self.older_button:
            self.listbox.select_row(chosen)
        self.ensure_widget_visible(chosen)
        chosen.grab_focus()

    def delete_row(self, row) -> None:
        if row is None or row not in self.rows:
            return
        entry = self.rows[row]
        try:
            deleted = self.store.delete(entry.item_id)
        except OSError:
            self.status.set_text("Could not delete this entry")
            return
        if not deleted:
            self.status.set_text("Could not delete this entry")
            return

        self._prune_textures()
        visible_before = self.visible_rows()
        next_row = None
        if row in visible_before:
            index = visible_before.index(row)
            if index + 1 < len(visible_before):
                next_row = visible_before[index + 1]
            elif index - 1 >= 0:
                next_row = visible_before[index - 1]
        elif visible_before:
            next_row = visible_before[0]

        self.rows.pop(row, None)
        self.listbox.remove(row)
        if self.history is not None:
            self.history = [item for item in self.history if item.item_id != entry.item_id]
            if getattr(self, "older_button", None) is not None:
                self.older_button.set_visible(len(self.rows) < len(self.history))

        self.listbox.select_row(next_row)
        self.update_inspector(self.rows.get(next_row) if next_row is not None else None)
        self.refresh_status()

    def copy_row(self, row) -> None:
        if row is None or row not in self.rows:
            return
        entry = self.rows[row]
        if not entry.payload:
            self.status.set_text("Could not copy this entry")
            return
        command = ["wl-copy"]
        if entry.mime:
            command.extend(["--type", entry.mime])
        self.watcher.mark_self_copy(entry.digest)
        try:
            result = subprocess.run(command, input=entry.payload, check=False, timeout=15)
        except (OSError, subprocess.TimeoutExpired):
            self.status.set_text("Could not copy this entry")
            return
        if result.returncode == 0:
            if self.resident:
                self.dismiss()
            else:
                self.quit()
        else:
            self.status.set_text("Could not copy this entry")

    def on_key_pressed(self, _controller, keyval: int, _keycode: int, state: int) -> bool:
        if keyval == Gdk.KEY_Escape:
            if self.clear_popover is not None and self.clear_popover.get_visible():
                self.clear_popover.popdown()
                return True
            focus = self.window.get_focus() if self.window is not None else None
            if focus is not None and self.type_dropdown is not None and focus.is_ancestor(self.type_dropdown):
                return False
            self.dismiss()
            return True
        if self.clear_popover is not None and self.clear_popover.get_visible():
            if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
                focus = self.window.get_focus() if self.window is not None else None
                if focus is not None and isinstance(focus, Gtk.Button):
                    return False
                self.clear_history(None)
                return True
            return False
        if (state & Gdk.ModifierType.CONTROL_MASK) and keyval in (Gdk.KEY_f, Gdk.KEY_F):
            if self.search is not None:
                self.search.grab_focus()
                return True
        if (state & Gdk.ModifierType.CONTROL_MASK) and keyval in (Gdk.KEY_t, Gdk.KEY_T):
            if self.type_dropdown is not None:
                self.type_dropdown.activate()
                return True
        if (state & Gdk.ModifierType.ALT_MASK) and keyval in (Gdk.KEY_p, Gdk.KEY_P):
            self.toggle_pin_row(self.listbox.get_selected_row())
            return True
        if (state & Gdk.ModifierType.CONTROL_MASK) and keyval in (Gdk.KEY_n, Gdk.KEY_N):
            self.move_selection(1)
            return True
        if (state & Gdk.ModifierType.CONTROL_MASK) and keyval in (Gdk.KEY_p, Gdk.KEY_P):
            self.move_selection(-1)
            return True
        focus = self.window.get_focus() if self.window is not None else None
        if focus is not None and self.type_dropdown is not None and focus.is_ancestor(self.type_dropdown):
            if keyval in (Gdk.KEY_Up, Gdk.KEY_Down, Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_space):
                return False
        if keyval == Gdk.KEY_Delete and not (
            state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK | Gdk.ModifierType.SUPER_MASK)
        ):
            if focus is not None and self.search is not None and (focus is self.search or focus.is_ancestor(self.search)):
                if bool(self.search.get_selection_bounds()) or self.search.get_position() < len(self.search.get_text()):
                    return False
            self.delete_row(self.listbox.get_selected_row())
            return True
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            if focus is not None and (
                isinstance(focus, Gtk.Button)
                or focus.get_ancestor(Gtk.Button) is not None
                or focus.get_ancestor(Gtk.Popover) is not None
            ):
                return False
            self.copy_row(self.listbox.get_selected_row())
            return True
        if keyval == Gdk.KEY_Down:
            self.move_selection(1)
            return True
        if keyval == Gdk.KEY_Up:
            self.move_selection(-1)
            return True
        from shell_material import forward_type_to_search

        if forward_type_to_search(self.window, self.search, keyval, state):
            return True
        return False

    def install_css(self) -> None:
        p = self.palette
        from shell_material import is_light_palette, mix_hex, picker_shell_css, relative_luminance

        light = is_light_palette(p)
        muted_ink = mix_hex(p["fg-muted"], p["fg"], 0.26) if light else mix_hex(p["fg-muted"], p["fg"], 0.20)
        section_ink = mix_hex(p["fg"], p["fg-muted"], 0.25) if not light else p["fg"]
        status_ink = mix_hex(p["fg"], p["fg-muted"], 0.24) if not light else p["fg"]
        border_subtle = f"alpha({p['fg']}, 0.18)" if light else "alpha(#ffffff, 0.14)"
        preview_border = f"alpha({p['fg']}, 0.22)" if light else "alpha(#ffffff, 0.14)"
        meta_sep_color = f"alpha({p['fg']}, 0.10)" if light else "alpha(#ffffff, 0.09)"
        accent_ink = mix_hex(p["primary"], p["fg"], 0.24) if light else p["primary"]
        row_sel_bg = f"alpha({p['primary']}, 0.17)"
        row_sel_border = f"alpha({p['primary']}, 0.46)" if light else f"alpha({p['primary']}, 0.36)"
        btn_fg = "#0b1220" if relative_luminance(p["primary"]) > 0.35 else "#ffffff"
        danger_ink = mix_hex(p["red"], p["fg"], 0.44) if light else mix_hex(p["red"], "#ffffff", 0.34)
        danger_btn_fg = "#ffffff" if relative_luminance(p["red"]) < 0.40 else "#1a0b10"
        preview_card_bg = (
            f"alpha({p['surface']}, 0.72)"
            if light
            else f"alpha({mix_hex(p['surface'], p['elevated'], 0.25)}, 0.42)"
        )

        css = picker_shell_css(p, ".picker-root", "button.older-button", "button.close-button", radius=24)
        css += f"""
dropdown.type-filter > button {{
    min-height: 34px;
    background-color: alpha({p['surface']}, {0.85 if light else 0.76});
    background-image: none;
    border: 1px solid {border_subtle};
    border-radius: 999px;
    padding: 0 14px;
    color: {p['fg']};
    font-size: 13px;
    font-weight: 600;
    box-shadow: none;
    transition: background-color 140ms ease, border-color 140ms ease;
}}
dropdown.type-filter > button:hover,
dropdown.type-filter > button:checked {{
    background-color: alpha({p['elevated']}, {0.94 if light else 0.88});
    background-image: none;
    border-color: alpha({p['primary']}, 0.65);
}}
dropdown.type-filter > button:focus-visible {{
    border-color: {p['primary']};
    outline: none;
    box-shadow: 0 0 0 1px alpha({p['primary']}, 0.25);
}}
dropdown.type-filter popover listview {{
    background-color: transparent;
    padding: 4px;
}}
dropdown.type-filter popover listview row {{
    border-radius: 9px;
    padding: 6px 10px;
    color: {p['fg']};
}}
dropdown.type-filter popover listview row:selected {{
    background-color: alpha({p['primary']}, 0.18);
}}
button.header-action.pause-toggle-button:checked,
button.header-action.pause-toggle-button.is-paused {{
    background-color: alpha({p['red']}, {0.16 if light else 0.20});
    background-image: none;
    border-color: alpha({p['red']}, {0.52 if light else 0.56});
    color: {danger_ink};
}}
button.header-action.pause-toggle-button:checked image,
button.header-action.pause-toggle-button.is-paused image {{
    color: {danger_ink};
}}
.clipboard-pane-list {{ padding-right: 6px; }}
.clipboard-list {{ background: transparent; padding: 2px 6px 6px 0; }}
.empty-state {{ color: {muted_ink}; font-size: 14px; padding: 16px 10px; }}
.clipboard-list row {{
    color: {p['fg']};
    background: transparent;
    border: 1px solid transparent;
    border-radius: 10px;
    margin: 2px 0;
    outline: none;
    box-shadow: none;
    transition: background-color 120ms ease, border-color 120ms ease;
}}
.clipboard-list row:hover {{
    background-color: alpha({p['surface']}, {0.50 if light else 0.40});
    border-color: {border_subtle};
}}
.clipboard-list row:selected, .clipboard-list row:selected:hover {{
    background-color: {row_sel_bg};
    border-color: {row_sel_border};
    box-shadow: inset 0 1px 0 alpha(#ffffff, {0.42 if light else 0.12});
}}
.clipboard-list row:focus-visible {{
    outline: 2px solid alpha({p['primary']}, 0.85);
    outline-offset: -2px;
}}
.entry-content {{ padding: 7px 10px; }}
.entry-leading {{ min-width: 24px; min-height: 24px; }}
.entry-icon {{ color: {muted_ink}; }}
.entry-pin-icon {{ color: {accent_ink}; opacity: 0.9; }}
.clipboard-list row:selected .entry-icon {{ color: {accent_ink}; }}
.entry-thumb-frame {{ border-radius: 5px; border: 1px solid alpha({p['fg']}, 0.24); }}
.text-preview {{ font-size: 13.5px; font-weight: 500; line-height: 1.6; padding: 2px 0; }}
.empty-preview {{ color: {muted_ink}; }}
separator.split-divider {{
    min-width: 1px;
    background-color: {border_subtle};
    margin: 2px 0;
}}
.clipboard-inspector {{
    padding: 2px 0 2px 18px;
}}
.inspector-preview-box {{
    background-color: {preview_card_bg};
    border: 1px solid {preview_border};
    border-radius: 14px;
    padding: 16px 18px;
    box-shadow: inset 0 1px 0 alpha(#ffffff, {0.42 if light else 0.08});
}}
.inspector-preview-box.preview-has-image {{
    padding: 10px;
}}
.inspector-text-wrap {{ padding: 4px 2px; }}
.inspector-text {{
    color: {p['fg']};
    font-size: 14px;
    font-weight: 400;
    line-height: 1.48;
}}
.inspector-text.inspector-text-compact {{
    font-size: 15px;
}}
.inspector-mono {{
    font-family: monospace;
    font-size: 14px;
    line-height: 1.48;
}}
.inspector-host-chip {{
    background-color: alpha({p['primary']}, {0.12 if light else 0.14});
    border: 1px solid alpha({p['primary']}, 0.34);
    border-radius: 999px;
    padding: 3px 10px;
    color: {accent_ink};
    font-size: 12px;
    font-weight: 600;
}}
.inspector-image-frame {{
    border-radius: 10px;
    border: 1px solid alpha({p['fg']}, 0.16);
}}
.inspector-image {{ background: transparent; }}
.inspector-color-hex {{
    color: {p['fg']};
    font-family: monospace;
    font-size: 18px;
    font-weight: 700;
}}
.inspector-color-rgb {{
    color: {muted_ink};
    font-size: 12.5px;
    font-weight: 500;
}}
.inspector-empty-icon {{ color: {muted_ink}; opacity: 0.85; }}
.inspector-empty-text {{ color: {muted_ink}; font-size: 13.5px; font-weight: 500; }}
separator.inspector-divider {{
    min-height: 1px;
    background-color: {border_subtle};
}}
.inspector-section-title {{
    color: {section_ink};
    font-size: 12.5px;
    font-weight: 600;
    letter-spacing: 0.15px;
    margin-bottom: 2px;
}}
.inspector-meta-row {{ padding: 6px 0; }}
separator.inspector-meta-sep {{
    min-height: 1px;
    background-color: {meta_sep_color};
}}
.inspector-meta-key {{
    color: {muted_ink};
    font-size: 12.5px;
    font-weight: 500;
}}
.inspector-meta-value {{
    color: {p['fg']};
    font-size: 12.5px;
    font-weight: 600;
}}
button.pin-action-button {{
    min-height: 36px;
    background-color: alpha({p['surface']}, {0.82 if light else 0.72});
    background-image: none;
    border: 1px solid {border_subtle};
    border-radius: 10px;
    padding: 6px 14px;
    color: {p['fg']};
    font-size: 13px;
    font-weight: 600;
    box-shadow: inset 0 1px 0 alpha(#ffffff, {0.35 if light else 0.08});
    transition: background-color 130ms ease, border-color 130ms ease, color 130ms ease;
}}
button.pin-action-button:hover {{
    background-color: alpha({p['elevated']}, {0.94 if light else 0.88});
    border-color: alpha({p['primary']}, 0.55);
}}
button.pin-action-button.is-pinned {{
    background-color: alpha({p['primary']}, {0.15 if light else 0.19});
    border-color: alpha({p['primary']}, {0.50 if light else 0.54});
    color: {accent_ink};
}}
button.pin-action-button.is-pinned label,
button.pin-action-button.is-pinned .pin-glyph {{
    color: {accent_ink};
}}
button.pin-action-button:focus-visible {{
    outline: 2px solid {p['primary']};
    outline-offset: 2px;
}}
button.pin-action-button:disabled {{
    opacity: 0.45;
}}
button.delete-action-button {{
    min-height: 36px;
    background-color: alpha({p['red']}, {0.12 if light else 0.14});
    background-image: none;
    border: 1px solid alpha({p['red']}, {0.38 if light else 0.42});
    border-radius: 10px;
    padding: 6px 14px;
    color: {danger_ink};
    font-size: 13px;
    font-weight: 600;
    box-shadow: inset 0 1px 0 alpha(#ffffff, {0.35 if light else 0.10});
    transition: background-color 130ms ease, border-color 130ms ease, color 130ms ease;
}}
button.delete-action-button label, button.delete-action-button image {{
    color: {danger_ink};
}}
button.delete-action-button .keycap-badge {{
    min-width: 22px;
    min-height: 20px;
    background-color: alpha({p['red']}, {0.15 if light else 0.18});
    border: 1px solid alpha({p['red']}, {0.30 if light else 0.34});
    border-radius: 7px;
    padding: 1px 6px;
    font-size: 11px;
    font-weight: 700;
    color: {danger_ink};
}}
button.delete-action-button:hover {{
    background-color: {p['red']};
    background-image: none;
    border-color: {p['red']};
    color: {danger_btn_fg};
}}
button.delete-action-button:hover label, button.delete-action-button:hover image {{
    color: {danger_btn_fg};
}}
button.delete-action-button:hover .keycap-badge {{
    background-color: alpha({danger_btn_fg}, 0.18);
    border-color: alpha({danger_btn_fg}, 0.28);
    color: {danger_btn_fg};
}}
button.delete-action-button:focus-visible {{
    outline: 2px solid {p['red']};
    outline-offset: 2px;
}}
button.delete-action-button:disabled {{
    opacity: 0.45;
}}
button.copy-action-button {{
    min-height: 36px;
    background-color: alpha({p['primary']}, {0.17 if light else 0.22});
    background-image: none;
    border: 1px solid alpha({p['primary']}, {0.72 if light else 0.78});
    border-radius: 10px;
    padding: 6px 14px;
    color: {p['fg']};
    font-size: 13px;
    font-weight: 600;
    box-shadow: inset 0 1px 0 alpha(#ffffff, {0.42 if light else 0.14});
    transition: background-color 130ms ease, border-color 130ms ease;
}}
button.copy-action-button label, button.copy-action-button image {{
    color: {p['fg']};
}}
button.copy-action-button:hover {{
    background-color: {p['primary']};
    background-image: none;
    border-color: {p['primary']};
    color: {btn_fg};
}}
button.copy-action-button:hover label, button.copy-action-button:hover image {{
    color: {btn_fg};
}}
button.copy-action-button:focus-visible {{
    outline: 2px solid {p['primary']};
    outline-offset: 2px;
}}
button.copy-action-button:disabled {{
    opacity: 0.45;
}}
button.copy-action-button .keycap-badge {{
    min-width: 22px;
    min-height: 20px;
    background-color: alpha({p['fg']}, 0.15);
    border: 1px solid alpha({p['fg']}, {0.24 if light else 0.18});
    border-radius: 7px;
    padding: 1px 6px;
    font-size: 11.5px;
    font-weight: 700;
}}
button.copy-action-button:hover .keycap-badge {{
    background-color: alpha({btn_fg}, 0.16);
    border-color: alpha({btn_fg}, 0.26);
    color: {btn_fg};
}}
button.older-button {{
    background-color: alpha({p['surface']}, 0.80);
    background-image: none;
    border: 1px solid {border_subtle};
    border-radius: 10px;
    margin: 8px 0 2px;
    padding: 6px 12px;
    font-size: 13px;
    font-weight: 600;
}}
button.older-button:hover {{
    background-color: {p['elevated']};
    background-image: none;
    border-color: alpha({p['primary']}, 0.55);
}}
button.older-button:focus-visible {{
    outline: 2px solid {p['primary']};
    outline-offset: 2px;
}}
.status {{ color: {status_ink}; font-size: 12.5px; font-weight: 600; }}
.status-total {{ color: {muted_ink}; font-weight: 500; }}
button.clear-button {{
    min-height: 26px;
    padding: 2px 9px;
    border-radius: 8px;
    background-color: transparent;
    background-image: none;
    border: 1px solid transparent;
    color: {muted_ink};
    opacity: 0.78;
    font-size: 12px;
    font-weight: 500;
    box-shadow: none;
    transition: opacity 150ms ease, background-color 140ms ease, border-color 140ms ease, color 140ms ease;
}}
button.clear-button label {{ color: {muted_ink}; }}
button.clear-button:hover,
button.clear-button:focus-visible {{
    opacity: 1.0;
    background-color: alpha({p['red']}, {0.12 if light else 0.14});
    background-image: none;
    border-color: alpha({p['red']}, {0.34 if light else 0.38});
    color: {danger_ink};
}}
button.clear-button:hover label,
button.clear-button:focus-visible label {{ color: {danger_ink}; }}
button.clear-button:disabled {{
    opacity: 0.28;
}}
button.clear-button:focus-visible {{
    outline: 2px solid {p['red']};
    outline-offset: 2px;
}}
.clipboard-notice {{
    background-color: alpha({p['red']}, {0.12 if light else 0.16});
    border: 1px solid alpha({p['red']}, {0.36 if light else 0.42});
    border-radius: 10px;
    padding: 8px 12px;
}}
.clipboard-notice-icon,
.clipboard-notice-text {{
    color: {danger_ink};
    font-size: 12.5px;
    font-weight: 600;
}}
"""
        provider = Gtk.CssProvider()
        provider.load_from_string(css)
        display = Gdk.Display.get_default()
        if self.css_provider is not None:
            Gtk.StyleContext.remove_provider_for_display(display, self.css_provider)
        Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.css_provider = provider


def main() -> int:
    harden_process_memory()
    parser = argparse.ArgumentParser()
    parser.add_argument("--theme", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path, default=None)
    parser.add_argument("--warm", action="store_true")
    parser.add_argument("--resident", action="store_true")
    arguments = parser.parse_args()
    return ClipboardPicker(
        load_theme(arguments.theme),
        arguments.warm,
        resident=arguments.resident or arguments.warm,
        theme_path=arguments.theme,
        state_dir=arguments.state_dir,
    ).run(sys.argv[:1])


if __name__ == "__main__":
    raise SystemExit(main())
