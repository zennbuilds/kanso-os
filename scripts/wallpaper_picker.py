#!/usr/bin/env python3
"""Theme-aware GTK wallpaper browser with live color filters."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from itertools import cycle
from pathlib import Path
from threading import Event

from PIL import Image

from shortcut_wallpaper import FILENAME as REFERENCE_FILENAME, apply_reference, reference_preview
from theme_engine import normalize_theme_id
from wallpaper_colors import FAMILIES
from wallpaper_library import (
    active_wallpaper_source, default_wallpaper_directory, import_wallpapers, load_library, save_directory, state_value,
)
from wallpaper_media import MEDIA_TYPES, PREVIEW_INTERVAL, PREVIEW_SIZE, VIDEO_TYPES, media_kind, poster_frame, preview_frames

try:
    import cairo
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk, Gio, GLib, Gtk, Pango  # noqa: E402
except (ImportError, ValueError) as err:
    sys.stderr.write(f"GTK 4 Python bindings are not available: {err}\n")
    sys.exit(1)


DEFAULT_THEME = {
    "bg-main": "#11111bf2",
    "bg-input": "#1e1e2ecc",
    "dark-purple": "#cba6f7",
    "accent-glow": "#cba6f720",
    "fg-main": "#cdd6f4",
    "fg-alt": "#a6adc8",
}
def relative_luminance(color: str) -> float:
    channels = [int(color[index : index + 2], 16) / 255 for index in (1, 3, 5)]
    linear = [
        channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4
        for channel in channels
    ]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def load_theme(path: Path) -> dict[str, str]:
    try:
        palette = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return DEFAULT_THEME.copy()
    if not isinstance(palette, dict):
        return DEFAULT_THEME.copy()

    def color(key: str, fallback: str) -> str:
        value = palette.get(key)
        if isinstance(value, str) and len(value) in (7, 9) and value.startswith("#"):
            try:
                int(value[1:], 16)
            except ValueError:
                pass
            else:
                return value[:7]
        return fallback[:7]

    def alpha(value: str, opacity: str) -> str:
        return f"{value[:7]}{opacity}"

    background = color("bg", DEFAULT_THEME["bg-main"])
    surface = color("surface", DEFAULT_THEME["bg-input"])
    primary = color("primary", DEFAULT_THEME["dark-purple"])
    return {
        "bg-main": alpha(background, "f2"),
        "bg-input": alpha(surface, "cc"),
        "dark-purple": primary,
        "accent-glow": alpha(primary, "20"),
        "fg-main": color("fg", DEFAULT_THEME["fg-main"]),
        "fg-alt": color("fg-muted", DEFAULT_THEME["fg-alt"]),
    }


def thumbnail_path(image: str, cache_dir: Path) -> Path:
    stat = Path(image).stat()
    fingerprint = f"{image}\0{stat.st_size}\0{stat.st_mtime_ns}".encode()
    return cache_dir / f"{hashlib.sha256(fingerprint).hexdigest()}.jpg"


def make_thumbnail(image: str, target: Path) -> Path | None:
    try:
        frame = poster_frame(image, (480, 270))
        if frame is None:
            return None
        with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".jpg", delete=False) as handle:
            temporary = Path(handle.name)
            try:
                frame.save(handle, format="JPEG", quality=86)
                handle.close()
                temporary.replace(target)
            finally:
                temporary.unlink(missing_ok=True)
        return target
    except (OSError, ValueError, Image.DecompressionBombError):
        return None


def prepare_previews(images, cache_dir, publish, stopped):
    cache_dir.mkdir(parents=True, exist_ok=True)
    missing = []
    for image in images:
        if stopped.is_set():
            return
        try:
            target = thumbnail_path(image, cache_dir)
        except OSError:
            continue
        if target.is_file():
            publish(image, target, media_kind(image))
        else:
            missing.append((image, target))
    for image, target in missing:
        if stopped.is_set():
            return
        publish(image, make_thumbnail(image, target), media_kind(image))


def classify_images(images, cache_dir):
    payload = b"".join(os.fsencode(image) + b"\0" for image in images)
    try:
        result = subprocess.run(
            [sys.executable, str(Path(__file__).with_name("wallpaper_colors.py")),
             "scan", str(cache_dir.parent / "wallpaper-colors.json")],
            input=payload, capture_output=True, check=True, timeout=30,
        )
        return json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}


class MotionPreview:
    """Keep one small silent preview active, with a dwell before decoding."""

    def __init__(self):
        self.worker = ThreadPoolExecutor(max_workers=1)
        self.future = None
        self.source = 0
        self.target = None

    def start(self, picture, image, kind):
        if self.target and self.target[0] is picture:
            return
        self.stop()
        if not Gtk.Settings.get_default().get_property("gtk-enable-animations"):
            return
        self.target = (picture, picture.get_paintable(), image, kind)
        self.source = GLib.timeout_add(260, self.load)

    def stop(self, picture=None):
        if self.target is None or (picture is not None and self.target[0] is not picture):
            return
        if self.source:
            GLib.source_remove(self.source)
            self.source = 0
        preview, poster, *_ = self.target
        preview.set_paintable(poster)
        self.target = None

    def load(self):
        if self.future is not None:
            return GLib.SOURCE_CONTINUE
        self.source = 0
        target = self.target
        if not target[0].get_mapped():
            self.stop()
            return GLib.SOURCE_REMOVE
        self.future = self.worker.submit(preview_frames, target[2], target[3])
        self.future.add_done_callback(lambda future: GLib.idle_add(self.show, future, target))
        return GLib.SOURCE_REMOVE

    def show(self, future, target):
        self.future = None
        if self.target is not target:
            return GLib.SOURCE_REMOVE
        try:
            frames = future.result()
        except Exception:
            self.stop()
            return GLib.SOURCE_REMOVE
        picture = target[0]
        if len(frames) < 2:
            return GLib.SOURCE_REMOVE
        stream = cycle(frames)
        width, height = PREVIEW_SIZE

        def display():
            frame = Gdk.MemoryTexture.new(width, height, Gdk.MemoryFormat.R8G8B8,
                                          GLib.Bytes.new(next(stream)), width * 3)
            picture.set_paintable(frame)
            return GLib.SOURCE_CONTINUE

        display()
        self.source = GLib.timeout_add(PREVIEW_INTERVAL, display)
        return GLib.SOURCE_REMOVE


def format_wallpaper_title(image: str) -> str:
    stem = Path(image).stem
    clean = re.sub(r"[-_]\d{3,5}x\d{3,5}$", "", stem)
    if re.fullmatch(r"[0-9a-f]{16,}(?:-[0-9a-f]+)?", clean, re.IGNORECASE):
        return f"Artwork · {clean[:6]}"
    generic = re.fullmatch(r"(?:png|jpg|jpeg|img|image|wp|wall)[-_]?(\d{5,})", clean, re.IGNORECASE)
    if generic:
        return f"Artwork · {generic.group(1)[:6]}"
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])|[-_]+", " ", clean).strip()
    words = [word[0].upper() + word[1:] if word and word[0].islower() else word for word in spaced.split()]
    return " ".join(words) or stem


class Aspect16x9Layout(Gtk.LayoutManager):
    """Size a thumbnail container cleanly at 16:9 across 3-4 responsive columns."""

    def do_get_request_mode(self, _widget) -> Gtk.SizeRequestMode:
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_measure(self, _widget, orientation: Gtk.Orientation, for_size: int) -> tuple[int, int, int, int]:
        if orientation == Gtk.Orientation.HORIZONTAL:
            return (188, 244, -1, -1)
        width = for_size if for_size > 0 else 244
        height = max(106, round(width * 9 / 16))
        return (height, height, -1, -1)

    def do_allocate(self, widget, width: int, height: int, baseline: int) -> None:
        child = widget.get_first_child()
        while child is not None:
            if child.should_layout():
                child.allocate(width, height, baseline, None)
            child = child.get_next_sibling()


def make_all_color_dot(light: bool) -> Gtk.DrawingArea:
    """Draw an exact circular rainbow gradient dot with the identical 1.5px outline as monocolor dots."""
    dot = Gtk.DrawingArea()
    dot.set_content_width(15)
    dot.set_content_height(15)
    dot.set_valign(Gtk.Align.CENTER)
    dot.set_halign(Gtk.Align.CENTER)
    dot.add_css_class("color-dot-all")
    outline = (15 / 255.0, 39 / 255.0, 66 / 255.0, 0.42) if light else (1.0, 1.0, 1.0, 0.50)

    def draw(_area, ctx, w: int, h: int) -> None:
        cx, cy = w / 2.0, h / 2.0
        border_w = 1.5
        r_stroke = min(w, h) / 2.0 - border_w / 2.0
        r_fill = r_stroke - border_w / 2.0 + 0.35

        grad = cairo.LinearGradient(cx - r_fill, cy - r_fill, cx + r_fill, cy + r_fill)
        grad.add_color_stop_rgb(0.00, 0.94, 0.27, 0.27)  # vivid red
        grad.add_color_stop_rgb(0.24, 0.98, 0.78, 0.14)  # bright yellow
        grad.add_color_stop_rgb(0.50, 0.16, 0.80, 0.44)  # vivid green
        grad.add_color_stop_rgb(0.76, 0.18, 0.56, 0.96)  # bright blue
        grad.add_color_stop_rgb(1.00, 0.66, 0.33, 0.97)  # rich purple

        ctx.save()
        ctx.arc(cx, cy, r_fill, 0, math.tau)
        ctx.clip()
        ctx.set_source(grad)
        ctx.paint()
        ctx.restore()

        ctx.arc(cx, cy, r_stroke, 0, math.tau)
        ctx.set_source_rgba(*outline)
        ctx.set_line_width(border_w)
        ctx.stroke()

    dot.set_draw_func(draw)
    return dot


def make_folder_icon() -> Gtk.DrawingArea:
    """Draw a clean classic folder outline icon with zero interior dash clutter."""
    icon = Gtk.DrawingArea()
    icon.set_content_width(15)
    icon.set_content_height(15)
    icon.set_valign(Gtk.Align.CENTER)
    icon.set_halign(Gtk.Align.CENTER)
    icon.add_css_class("directory-folder-glyph")

    def draw(area, ctx, w: int, h: int) -> None:
        color = area.get_color()
        ctx.set_source_rgba(color.red, color.green, color.blue, color.alpha)
        ctx.set_line_width(1.45)
        ctx.set_line_join(cairo.LINE_JOIN_ROUND)
        ctx.set_line_cap(cairo.LINE_CAP_ROUND)
        x0, y0 = 1.4, 2.6
        x1, y1 = w - 1.4, h - 2.0
        tab_x = x0 + (x1 - x0) * 0.40
        tab_slope = x0 + (x1 - x0) * 0.52
        body_top = y0 + 2.1
        r = 1.8
        ctx.new_path()
        ctx.move_to(x0 + r, y0)
        ctx.line_to(tab_x, y0)
        ctx.line_to(tab_slope, body_top)
        ctx.line_to(x1 - r, body_top)
        ctx.arc(x1 - r, body_top + r, r, -math.pi / 2, 0)
        ctx.line_to(x1, y1 - r)
        ctx.arc(x1 - r, y1 - r, r, 0, math.pi / 2)
        ctx.line_to(x0 + r, y1)
        ctx.arc(x0 + r, y1 - r, r, math.pi / 2, math.pi)
        ctx.line_to(x0, y0 + r)
        ctx.arc(x0 + r, y0 + r, r, math.pi, 3 * math.pi / 2)
        ctx.close_path()
        ctx.stroke()

    icon.set_draw_func(draw)
    return icon


class WallpaperPicker(Gtk.Application):
    def __init__(self, theme_path, switcher, index_directory, cache_dir, explicit_directory) -> None:
        super().__init__(application_id="org.kanso_os.WallpaperPicker")
        self.theme_path = theme_path
        self.theme = load_theme(theme_path)
        self.switcher = switcher
        import kanso_paths
        self.repo = kanso_paths.share_root()
        self.reference_repo = kanso_paths.lib_root()
        self.index_directory = index_directory
        self.explicit_directory = explicit_directory
        self.cache_dir = cache_dir
        data_home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
        self.imported_directory = data_home / "kanso/wallpapers"
        self.worker = ThreadPoolExecutor(max_workers=1)
        self.classifier = ThreadPoolExecutor(max_workers=1)
        self.file_worker = ThreadPoolExecutor(max_workers=1)
        self.previews_stopped = Event()
        self.pending_classification = None
        self.pending_library = None
        self.pending_apply = None
        self.preview = MotionPreview()
        self.library = None
        self.images = []
        self.classification = {}
        self.active_color = os.environ.get("KANSO_WALLPAPER_FILTER", "all")
        self.query = ""
        self.cards = {}
        self.sections = []
        self.chips = {}
        self.chip_order: list[str] = []
        self.filters_flow = None
        self.status = Gtk.Label()
        self.gallery_stack = None
        self.window = None
        self.search = None
        self.dialog = None
        self.selection_sync = False
        self.css_provider = None
        self.theme_monitor = None
        self.theme_reload_timer = 0
        self.cursor_center_attempts = 0

    def do_activate(self) -> None:
        if self.window is not None:
            if self.window.get_mapped():
                from shell_placement import recall
                if recall(self.get_application_id()):
                    self.window.present()
                    return
                self.dismiss()
            else:
                self.present_window()
            return

        from gtk_menu import load_palette
        from native_material_client import attach
        from shell_material import configure_search_focus, make_search_field
        from shell_motion import attach_smooth_scroll
        palette = load_palette(self.theme_path)
        self.install_css()
        window = Gtk.ApplicationWindow(application=self)
        window.set_title("Wallpapers")
        window.set_default_size(1160, 748)
        window.set_size_request(880, 600)
        window.set_decorated(False)
        window.connect("close-request", self.on_close_request)
        self.window = window
        if palette.get("material") not in {"sea_glass", "cloud", "y2k", "y2k_v2", "y2k_light", "y2k_air", "dot_mono", "dot_spectrum"}:
            attach(window, theme=palette.get("theme"))

        keyboard = Gtk.EventControllerKey()
        keyboard.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keyboard.connect("key-pressed", self.on_key_pressed)
        window.add_controller(keyboard)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        root.add_css_class("picker-root")
        window.set_child(root)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        from shell_inlay import Label
        title = Label(label="Wallpapers", xalign=0)
        title.add_css_class("title")
        title.set_valign(Gtk.Align.CENTER)
        header.append(title)

        search_shell, search = make_search_field("Search wallpapers…", self.on_search_changed)
        header.append(search_shell)
        self.search = search
        configure_search_focus(window, search_shell, search)

        self.theme_label = Gtk.Label(label="Current theme", valign=Gtk.Align.CENTER)
        self.theme_label.add_css_class("theme-label")
        self.theme_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.theme_label.set_max_width_chars(24)
        header.append(self.theme_label)

        directory_button = Gtk.Button()
        dir_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
        dir_icon = make_folder_icon()
        dir_label = Gtk.Label(label=self._format_folder_label(self.index_directory))
        dir_label.set_ellipsize(Pango.EllipsizeMode.END)
        dir_label.set_max_width_chars(14)
        dir_label.add_css_class("directory-label")
        self.directory_label = dir_label
        dir_chevron = Gtk.Image.new_from_icon_name("pan-down-symbolic")
        dir_chevron.set_pixel_size(12)
        dir_chevron.add_css_class("directory-chevron")
        dir_box.append(dir_icon)
        dir_box.append(dir_label)
        dir_box.append(dir_chevron)
        directory_button.set_child(dir_box)
        directory_button.set_tooltip_text(f"Choose wallpaper directory (currently {self.index_directory})")
        directory_button.add_css_class("header-action")
        directory_button.add_css_class("directory-button")
        directory_button.set_valign(Gtk.Align.CENTER)
        directory_button.set_focusable(True)
        directory_button.connect("clicked", self.choose_directory)
        self.directory_button = directory_button
        header.append(directory_button)
        self.import_button = Gtk.Button(icon_name="list-add-symbolic", valign=Gtk.Align.CENTER)
        self.import_button.add_css_class("header-action")
        self.import_button.update_property([Gtk.AccessibleProperty.LABEL], ["Import wallpapers"])
        self.import_button.set_tooltip_text("Import wallpapers from your files")
        self.import_button.connect("clicked", self.choose_import)
        header.append(self.import_button)
        root.append(header)

        filters_flow = Gtk.FlowBox()
        filters_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        filters_flow.set_homogeneous(False)
        filters_flow.set_min_children_per_line(4)
        filters_flow.set_max_children_per_line(20)
        filters_flow.set_row_spacing(8)
        filters_flow.set_column_spacing(8)
        filters_flow.set_halign(Gtk.Align.START)
        filters_flow.add_css_class("filters")
        self.filters_flow = filters_flow
        self.rebuild_chips()
        root.append(filters_flow)

        sections = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
        self.add_section(sections, "Theme tailored")
        self.add_section(sections, "General")

        gallery = Gtk.ScrolledWindow(vexpand=True)
        gallery.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        gallery.set_child(sections)
        gallery.get_vadjustment().connect("value-changed", lambda _adj: self.preview.stop())
        attach_smooth_scroll(gallery)

        empty_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=8,
            halign=Gtk.Align.CENTER,
            valign=Gtk.Align.CENTER,
        )
        empty_box.add_css_class("empty-state")
        empty_icon = Gtk.Image.new_from_icon_name("image-x-generic-symbolic")
        empty_icon.set_pixel_size(36)
        empty_icon.add_css_class("empty-state-icon")
        empty_title = Gtk.Label(label="No matching wallpapers")
        empty_title.add_css_class("empty-state-title")
        empty_detail = Gtk.Label(label="Try another color filter or clear your search")
        empty_detail.add_css_class("empty-state-detail")
        empty_box.append(empty_icon)
        empty_box.append(empty_title)
        empty_box.append(empty_detail)
        self.empty_title = empty_title

        gallery_stack = Gtk.Stack()
        gallery_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        gallery_stack.set_transition_duration(140)
        gallery_stack.set_vexpand(True)
        gallery_stack.set_hexpand(True)
        gallery_stack.add_named(gallery, "gallery")
        gallery_stack.add_named(empty_box, "empty")
        gallery_stack.set_visible_child_name("gallery")
        self.gallery_stack = gallery_stack
        root.append(gallery_stack)

        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.status.set_xalign(0)
        self.status.set_hexpand(True)
        self.status.add_css_class("status")
        footer.append(self.status)
        root.append(footer)

        self.present_window()
        self.watch_theme()
        GLib.idle_add(self.reload_library)

    def rebuild_chips(self) -> None:
        if self.filters_flow is None:
            return
        while (child := self.filters_flow.get_first_child()) is not None:
            self.filters_flow.remove(child)
        self.chips.clear()
        self.chip_order = []
        counts = {
            family: sum(family in self.classification.get(image, []) for image in self.images)
            for family in FAMILIES
        }
        self.add_chip(self.filters_flow, "all", "All", len(self.images))
        for slug, (label, _fill) in FAMILIES.items():
            if counts[slug]:
                self.add_chip(self.filters_flow, slug, label, counts[slug])

    def _format_folder_label(self, directory: Path) -> str:
        folder_name = directory.name or str(directory)
        return folder_name.replace("_", " ").replace("-", " ").title() if folder_name.islower() else folder_name

    def add_section(self, root, title):
        section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        label = Gtk.Label(label=title, xalign=0)
        label.add_css_class("section-heading")
        section.append(label)
        flow = Gtk.FlowBox(
            selection_mode=Gtk.SelectionMode.SINGLE, activate_on_single_click=True, homogeneous=True,
            min_children_per_line=3, max_children_per_line=4, row_spacing=12, column_spacing=12,
            valign=Gtk.Align.START,
        )
        flow.set_filter_func(self.filter_card)
        flow.connect("child-activated", lambda _flow, child: self.choose(child.get_child().image_path))
        flow.connect("selected-children-changed", self.on_selection_changed)
        section.append(flow)
        root.append(section)
        self.sections.append((section, flow))

    def on_selection_changed(self, flow):
        if self.selection_sync or not flow.get_selected_children():
            return
        self.selection_sync = True
        for _, other in self.sections:
            if other is not flow:
                other.unselect_all()
        self.selection_sync = False

    def rebuild_cards(self) -> None:
        self.preview.stop()
        old_cards, self.cards = self.cards, {}
        for (_, flow), images in zip(self.sections, (self.library.tailored, self.library.general), strict=True):
            while (child := flow.get_first_child()) is not None:
                flow.remove(child)
            for image in map(str, images):
                card = self.make_card(image)
                if old := old_cards.get(image):
                    card.picture.set_paintable(old.picture.get_paintable())
                    card.kind = old.kind
                    card.live_badge.set_visible(old.live_badge.get_visible())
                self.cards[image] = card
                flow.append(card)

    def choose_directory(self, _button) -> None:
        if self.dialog is not None:
            return
        dialog = Gtk.FileDialog(title="Choose wallpaper directory")
        directory = default_wallpaper_directory(self.repo)
        dialog.set_initial_folder(Gio.File.new_for_path(str(directory)))
        self.dialog = dialog
        dialog.select_folder(self.window, None, self.on_directory_selected)

    def on_directory_selected(self, dialog, result) -> None:
        self.dialog = None
        try:
            path = dialog.select_folder_finish(result).get_path()
        except GLib.Error:
            return
        if not path:
            self.status.set_text("Choose a local wallpaper directory")
            return
        self.index_directory = Path(path)
        self.explicit_directory = True
        self.reload_library()

    def choose_import(self, _button):
        if self.dialog is not None:
            return
        downloads = Path(GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD)
                         or Path.home() / "Downloads")
        if not downloads.is_dir():
            downloads = Path.home()
        if kdialog := shutil.which("kdialog"):
            command = [kdialog, "--title", "Import wallpapers", "--multiple", "--separate-output",
                       "--getopenfilename", str(downloads) + "/", " ".join(f"*{ext}" for ext in sorted(MEDIA_TYPES))]
            try:
                self.dialog = Gio.Subprocess.new(command, Gio.SubprocessFlags.STDOUT_PIPE)
            except GLib.Error:
                self.choose_gtk_import(downloads)
            else:
                self.dialog.communicate_async(None, None, self.on_kde_import)
            return
        self.choose_gtk_import(downloads)

    def choose_gtk_import(self, downloads):
        dialog = Gtk.FileDialog(title="Import wallpapers")
        file_filter = Gtk.FileFilter()
        file_filter.set_name("Wallpapers")
        for extension in sorted(MEDIA_TYPES):
            file_filter.add_suffix(extension.lstrip("."))
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(file_filter)
        dialog.set_filters(filters)
        dialog.set_initial_folder(Gio.File.new_for_path(str(downloads)))
        self.dialog = dialog
        dialog.open_multiple(self.window, None, self.on_gtk_import)

    def on_kde_import(self, process, result):
        self.dialog = None
        try:
            _, output, _ = process.communicate_finish(result)
        except GLib.Error as error:
            self.status.set_text(f"Could not open Import: {error.message}")
            return
        if process.get_successful():
            self.start_import([Path(os.fsdecode(path)) for path in output.get_data().splitlines()])
        elif not process.get_if_exited() or process.get_exit_status() != 1:
            self.status.set_text("Could not open the KDE file chooser")

    def on_gtk_import(self, dialog, result):
        self.dialog = None
        try:
            files = dialog.open_multiple_finish(result)
        except GLib.Error:
            return
        paths = [file.get_path() for file in files]
        if None in paths:
            self.status.set_text("Choose local wallpaper files")
            return
        self.start_import(list(map(Path, paths)))

    def start_import(self, paths):
        if not paths:
            return
        self.import_button.set_sensitive(False)
        future = self.file_worker.submit(import_wallpapers, paths, self.imported_directory)
        future.add_done_callback(lambda finished: GLib.idle_add(self.finish_import, finished))

    def finish_import(self, future):
        self.import_button.set_sensitive(True)
        try:
            imported = future.result()
            notice = f"Imported {len(imported)} wallpaper{'s' if len(imported) != 1 else ''}"
        except (OSError, ValueError) as error:
            notice = f"Could not import wallpapers: {error}"
        self.reload_library(notice=notice)
        return GLib.SOURCE_REMOVE

    def load_picker_library(self):
        state = self.theme_path.parent
        library = load_library(self.repo, state, self.index_directory, self.imported_directory,
                               self.explicit_directory)
        try:
            preview = reference_preview(self.reference_repo, self.cache_dir, state)
        except (OSError, ValueError):
            return library
        active = preview if library.active == state / REFERENCE_FILENAME else library.active
        return replace(library, active=active, tailored=(preview, *library.tailored))

    def is_reference_preview(self, image):
        path = Path(image)
        return path.name == REFERENCE_FILENAME and path.parent.parent == self.cache_dir / "shortcut-reference"

    def reload_library(self, notice=None):
        self.previews_stopped.set()
        if self.pending_library is not None:
            self.pending_library.cancel()
        future = self.worker.submit(self.load_picker_library)
        self.pending_library = future
        future.add_done_callback(lambda finished: GLib.idle_add(self.finish_library, finished, notice))
        return GLib.SOURCE_REMOVE

    def finish_library(self, future, notice):
        if future is not self.pending_library:
            return GLib.SOURCE_REMOVE
        self.pending_library = None
        try:
            library = future.result()
            if self.explicit_directory:
                save_directory(library.directory, self.theme_path.parent)
        except OSError as error:
            self.status.set_text(f"Could not read the wallpaper folder: {error}")
            return GLib.SOURCE_REMOVE
        self.library = library
        self.images = list(map(str, (*library.tailored, *library.general)))
        self.index_directory = library.directory
        self.directory_label.set_text(self._format_folder_label(self.index_directory))
        self.directory_button.set_tooltip_text(f"Choose wallpaper directory (currently {self.index_directory})")
        self.theme_label.set_text(library.theme_name)
        self.theme_label.set_tooltip_text(f"Current theme: {library.theme_name}")
        self.rebuild_cards()
        self.rebuild_chips()
        self.set_active_color(self.active_color)
        if notice:
            self.status.set_text(notice)

        stopped = self.previews_stopped = Event()
        def publish(image, poster, kind):
            GLib.idle_add(self.show_preview, stopped, image, poster, kind)

        self.worker.submit(prepare_previews, self.images, self.cache_dir, publish, stopped)
        if self.pending_classification is not None:
            self.pending_classification.cancel()
        self.pending_classification = self.classifier.submit(classify_images, self.images, self.cache_dir)
        self.pending_classification.add_done_callback(lambda done: GLib.idle_add(self.finish_colors, done))
        return GLib.SOURCE_REMOVE

    def show_preview(self, stopped, image, poster, kind):
        if not stopped.is_set():
            card = self.cards[image]
            if poster is not None:
                card.picture.set_filename(str(poster))
            card.kind = kind
            card.live_badge.set_visible(kind != "image")
            if kind != "image":
                media = "Video" if kind == "video" else "Animated image"
                card.set_tooltip_text(f"{media} · {Path(image).suffix.lstrip('.').upper()}\n{image}")
        return GLib.SOURCE_REMOVE

    def finish_colors(self, future):
        if future is self.pending_classification:
            self.classification = future.result()
            self.rebuild_chips()
            self.set_active_color(self.active_color if self.active_color in self.chips else "all")
        return GLib.SOURCE_REMOVE

    def watch_theme(self):
        state = Gio.File.new_for_path(str(self.theme_path.parent))
        try:
            self.theme_monitor = state.monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, None)
        except GLib.Error:
            return
        self.theme_monitor.connect("changed", self.on_theme_changed)

    def on_theme_changed(self, _monitor, path, destination, event):
        if event not in (Gio.FileMonitorEvent.CHANGES_DONE_HINT, Gio.FileMonitorEvent.CREATED,
                         Gio.FileMonitorEvent.MOVED_IN, Gio.FileMonitorEvent.RENAMED):
            return
        target = destination if event == Gio.FileMonitorEvent.RENAMED else path
        if target is None or target.get_basename() not in {self.theme_path.name, "wallpaper-source"}:
            return
        if self.theme_reload_timer:
            GLib.source_remove(self.theme_reload_timer)
        self.theme_reload_timer = GLib.timeout_add(100, self.reload_theme)

    def reload_theme(self):
        self.theme_reload_timer = 0
        if self.pending_apply is not None:
            return GLib.SOURCE_REMOVE
        palette = load_theme(self.theme_path)
        palette_changed = palette != self.theme
        if palette_changed:
            self.theme = palette
            self.install_css()
        state = self.theme_path.parent
        theme = normalize_theme_id(state_value(state, "active-theme"))
        mode = state_value(state, "appearance-mode") or ("light" if theme == "sea_glass" else "dark")
        if self.library is None or palette_changed or (theme, mode) != (self.library.theme, self.library.mode):
            return self.reload_library()
        return self.refresh_active_wallpaper()

    def refresh_active_wallpaper(self):
        if self.library is None:
            return GLib.SOURCE_REMOVE
        source = active_wallpaper_source(self.theme_path.parent)
        if source == self.theme_path.parent / REFERENCE_FILENAME:
            source = next((path for path in self.library.tailored if self.is_reference_preview(path)), None)
        if source is not None and str(source) not in self.cards:
            # A selection outside the gallery may be a byte-identical copy.
            return self.reload_library()
        if source != self.library.active:
            if old_card := self.cards.get(str(self.library.active)):
                old_card.remove_css_class("active-wallpaper")
                old_card.active_badge.set_visible(False)
            if new_card := self.cards.get(str(source)):
                new_card.add_css_class("active-wallpaper")
                new_card.active_badge.set_visible(True)
            self.library = replace(self.library, active=source)
        return GLib.SOURCE_REMOVE

    def present_window(self) -> None:
        if self.window is None:
            return
        latest_theme = load_theme(self.theme_path)
        if latest_theme != self.theme:
            self.theme = latest_theme
            self.install_css()
        if self.search is not None:
            self.search.set_text("")
        self.cursor_center_attempts = 0
        self.window.present()
        self.window.set_focus(None)
        GLib.timeout_add(40, self.center_cursor)

    def dismiss(self) -> None:
        self.preview.stop()
        self.previews_stopped.set()
        if self.theme_monitor is not None:
            self.theme_monitor.cancel()
        if self.theme_reload_timer:
            GLib.source_remove(self.theme_reload_timer)
            self.theme_reload_timer = 0
        if isinstance(self.dialog, Gio.Subprocess):
            self.dialog.force_exit()
        self.quit()

    def on_close_request(self, _window: Gtk.ApplicationWindow) -> bool:
        self.dismiss()
        return True

    def center_cursor(self) -> bool:
        self.cursor_center_attempts += 1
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
                left, top = client["at"]
                width, height = client["size"]
                subprocess.run(
                    ["hyprctl", "dispatch", f'hl.dsp.cursor.move({{ x = {int(left + width // 2)}, y = {int(top + height // 2)} }})'],
                    check=False,
                    capture_output=True,
                    timeout=1,
                )
                return GLib.SOURCE_REMOVE
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError, KeyError, TypeError):
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE if self.cursor_center_attempts < 12 else GLib.SOURCE_REMOVE

    def add_chip(self, parent, slug: str, label: str, count: int) -> None:
        from gtk_menu import load_palette
        from shell_material import is_light_palette

        button = Gtk.Button()
        button.add_css_class("filter-chip")
        button.set_focusable(True)
        button.set_tooltip_text(f"All wallpapers ({count})" if slug == "all" else f"{label} ({count})")
        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        if slug == "all":
            light = is_light_palette(load_palette(self.theme_path))
            dot = make_all_color_dot(light)
            content.append(dot)
            name_lbl = Gtk.Label(label=label)
            name_lbl.add_css_class("chip-name")
            content.append(name_lbl)
        else:
            dot = Gtk.Box(valign=Gtk.Align.CENTER)
            dot.add_css_class("color-dot")
            dot.add_css_class(f"dot-{slug}")
            content.append(dot)
        count_lbl = Gtk.Label(label=str(count))
        count_lbl.add_css_class("chip-count")
        content.append(count_lbl)
        button.set_child(content)

        pointer_state = {"clicked": False}
        pointer_click = Gtk.GestureClick()
        pointer_click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        pointer_click.connect("pressed", lambda *_args: pointer_state.__setitem__("clicked", True))
        button.add_controller(pointer_click)

        def on_chip_clicked(_btn) -> None:
            from_pointer = pointer_state["clicked"]
            pointer_state["clicked"] = False
            self.set_active_color(slug)
            if from_pointer and self.window is not None:
                self.window.set_focus(None)

        button.connect("clicked", on_chip_clicked)
        parent.append(button)
        self.chips[slug] = (button, dot)
        self.chip_order.append(slug)

    def make_card(self, image: str):
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card.add_css_class("wallpaper-card")
        card.image_path = image
        card.set_tooltip_text(
            "Rendered from your current shortcuts and display layout" if self.is_reference_preview(image) else image
        )
        card.kind = "image"

        frame = Gtk.Box()
        frame.set_layout_manager(Aspect16x9Layout())
        frame.add_css_class("wallpaper-frame")
        frame.set_overflow(Gtk.Overflow.HIDDEN)
        frame.set_hexpand(True)
        frame.set_vexpand(False)

        picture = card.picture = Gtk.Picture()
        picture.set_content_fit(Gtk.ContentFit.COVER)
        picture.set_can_shrink(True)
        picture.set_hexpand(True)
        picture.set_vexpand(True)
        picture.add_css_class("wallpaper-preview")
        frame.append(picture)

        is_default = Path(image) == self.library.default
        is_active = Path(image) == self.library.active
        overlay = Gtk.Overlay(child=frame)
        badge_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4,
                            halign=Gtk.Align.END, valign=Gtk.Align.START, margin_top=8, margin_end=8)
        badge_row.set_can_target(False)
        if is_active:
            card.add_css_class("active-wallpaper")
        card.active_badge = Gtk.Label(label="Active", visible=is_active)
        card.active_badge.add_css_class("active-badge")
        badge_row.append(card.active_badge)
        card.live_badge = Gtk.Label(label="Live", visible=False)
        card.live_badge.add_css_class("live-badge")
        badge_row.append(card.live_badge)
        overlay.add_overlay(badge_row)
        card.append(overlay)

        hover = Gtk.EventControllerMotion()
        hover.connect("enter", lambda *_args: card.kind != "image" and self.preview.start(picture, image, card.kind))
        hover.connect("leave", lambda *_args: self.preview.stop(picture))
        card.connect("unmap", lambda *_args: self.preview.stop(picture))
        card.add_controller(hover)

        meta = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        label = Gtk.Label(label="Default wallpaper" if is_default else format_wallpaper_title(image), xalign=0)
        label.set_ellipsize(Pango.EllipsizeMode.END)
        label.set_single_line_mode(True)
        label.set_hexpand(True)
        label.add_css_class("wallpaper-title")
        meta.append(label)
        card.append(meta)
        return card

    def set_active_color(self, slug: str) -> None:
        self.active_color = slug
        for chip_slug, (button, dot) in self.chips.items():
            if chip_slug == slug:
                button.add_css_class("active")
                dot.add_css_class("active-dot")
            else:
                button.remove_css_class("active")
                dot.remove_css_class("active-dot")
        self.apply_filter()

    def on_search_changed(self, entry) -> None:
        self.query = entry.get_text().strip().casefold()
        self.apply_filter()

    def visible_children(self, flow=None) -> list[Gtk.FlowBoxChild]:
        if flow is None:
            return [child for _, section_flow in self.sections for child in self.visible_children(section_flow)]
        children = []
        child = flow.get_first_child()
        while child is not None:
            if self.filter_card(child):
                children.append(child)
            child = child.get_next_sibling()
        return children

    def apply_filter(self) -> None:
        for section, flow in self.sections:
            flow.invalidate_filter()
            section.set_visible(bool(self.visible_children(flow)))
        if self.library is None:
            return
        visible = self.visible_children()
        selected = self.selected_child()
        if selected is not None and selected not in visible:
            for _, flow in self.sections:
                flow.unselect_all()
        has_filter = self.active_color != "all" or bool(self.query)
        self.empty_title.set_text("No matching wallpapers" if has_filter else "No wallpapers found")
        self.gallery_stack.set_visible_child_name("gallery" if visible else "empty")
        count = len(visible)
        self.status.set_text(f"{count} wallpaper{'s' if count != 1 else ''}")

    def selected_child(self):
        for _, flow in self.sections:
            if selected := flow.get_selected_children():
                return selected[0]
        return None

    def card_matches(self, image: str) -> bool:
        color_match = self.active_color == "all" or self.active_color in self.classification.get(image, [])
        title = "Default wallpaper" if self.library and Path(image) == self.library.default else format_wallpaper_title(image)
        text_match = not self.query or self.query in Path(image).name.casefold() or self.query in title.casefold()
        return color_match and text_match

    def filter_card(self, child) -> bool:
        return self.card_matches(child.get_child().image_path)

    def choose(self, image: str) -> None:
        if self.pending_apply is not None or self.library is None:
            return
        is_video = Path(image).suffix.lower() in VIDEO_TYPES
        if is_video and not (shutil.which("ffmpeg") and shutil.which("mpvpaper")):
            self.status.set_text("Install ffmpeg and mpvpaper in Settings → Appearance to play video wallpapers")
            return

        command = [str(self.switcher), image]
        if Path(image) == self.library.default:
            command = [str(self.switcher.with_name("switch_theme.sh")), "--reset-wallpaper"]
        self.preview.stop()
        self.status.set_text("Applying wallpaper…")
        if self.is_reference_preview(image):
            self.pending_apply = self.file_worker.submit(
                apply_reference, self.switcher,
            )
        else:
            self.pending_apply = self.file_worker.submit(
                subprocess.run, command, capture_output=True, text=True, errors="replace", timeout=90,
            )
        self.pending_apply.add_done_callback(lambda future: GLib.idle_add(self.finish_apply, future))

    def finish_apply(self, future):
        self.pending_apply = None
        if self.theme_reload_timer:
            GLib.source_remove(self.theme_reload_timer)
        self.reload_theme()
        try:
            result = future.result()
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            self.status.set_text(f"Could not apply wallpaper: {error}")
        else:
            if result.returncode == 0:
                count = len(self.visible_children())
                self.status.set_text(f"{count} wallpaper{'s' if count != 1 else ''}")
            else:
                detail = result.stderr.strip().splitlines()
                self.status.set_text(detail[-1] if detail else "Could not apply wallpaper")
        return GLib.SOURCE_REMOVE

    def on_key_pressed(self, _controller, keyval: int, _keycode: int, state: int) -> bool:
        if keyval == Gdk.KEY_Escape:
            self.dismiss()
            return True
        if (state & Gdk.ModifierType.CONTROL_MASK) and keyval in (Gdk.KEY_f, Gdk.KEY_F):
            if self.search is not None:
                self.search.grab_focus()
            return True
        if state & Gdk.ModifierType.CONTROL_MASK:
            num_keys = (
                Gdk.KEY_0, Gdk.KEY_1, Gdk.KEY_2, Gdk.KEY_3, Gdk.KEY_4,
                Gdk.KEY_5, Gdk.KEY_6, Gdk.KEY_7, Gdk.KEY_8, Gdk.KEY_9,
            )
            if keyval in num_keys:
                idx = num_keys.index(keyval)
                if idx < len(self.chip_order):
                    self.set_active_color(self.chip_order[idx])
                    return True
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            focus = self.window.get_focus() if self.window is not None else None
            if focus is not None:
                focused_btn = focus if isinstance(focus, Gtk.Button) else focus.get_ancestor(Gtk.Button)
                if focused_btn is not None and not focused_btn.has_css_class("filter-chip"):
                    return False
            visible = self.visible_children()
            target = self.selected_child() or (visible[0] if visible else None)
            if target is not None:
                self.choose(target.get_child().image_path)
                return True
        if keyval == Gdk.KEY_Down or ((state & Gdk.ModifierType.CONTROL_MASK) and keyval in (Gdk.KEY_n, Gdk.KEY_N)):
            focus = self.window.get_focus() if self.window is not None else None
            in_search = self.search is not None and self.search.has_focus()
            in_chip = False
            if focus is not None:
                focused_btn = focus if isinstance(focus, Gtk.Button) else focus.get_ancestor(Gtk.Button)
                in_chip = focused_btn is not None and focused_btn.has_css_class("filter-chip")
            if in_search or in_chip or focus is None:
                visible = self.visible_children()
                if visible:
                    visible[0].get_parent().select_child(visible[0])
                    visible[0].grab_focus()
                    return True
        if keyval in (Gdk.KEY_Left, Gdk.KEY_Right, Gdk.KEY_Up, Gdk.KEY_Down):
            focus = self.window.get_focus()
            if isinstance(focus, Gtk.FlowBoxChild):
                if self.move_between_sections(focus, keyval):
                    return True
        from shell_material import forward_type_to_search
        if forward_type_to_search(self.window, self.search, keyval, state):
            return True
        return False

    def move_between_sections(self, child, keyval):
        current = child.get_parent()
        _, first = self.sections[0]
        _, second = self.sections[1]
        siblings = self.visible_children(current)
        if child not in siblings:
            return False
        forwards = current is first and keyval in (Gdk.KEY_Down, Gdk.KEY_Right)
        backwards = current is second and keyval in (Gdk.KEY_Up, Gdk.KEY_Left)
        if not (forwards or backwards):
            return False
        # Horizontal movement crosses at the end of the row. For vertical
        # movement, cross when the nearest card in that direction is absent.
        index = siblings.index(child)
        if keyval == Gdk.KEY_Right and index != len(siblings) - 1:
            return False
        if keyval == Gdk.KEY_Left and index != 0:
            return False
        if keyval in (Gdk.KEY_Up, Gdk.KEY_Down):
            y = child.get_allocation().y
            if any((peer.get_allocation().y - y) * (1 if forwards else -1) > 0 for peer in siblings):
                return False
        other = second if forwards else first
        candidates = self.visible_children(other)
        if not candidates:
            return False
        if keyval in (Gdk.KEY_Up, Gdk.KEY_Down):
            row_y = candidates[0 if forwards else -1].get_allocation().y
            row = (peer for peer in candidates if peer.get_allocation().y == row_y)
            x = child.get_allocation().x
            target = min(row, key=lambda peer: abs(peer.get_allocation().x - x))
        else:
            target = candidates[0 if forwards else -1]
        other.select_child(target)
        target.grab_focus()
        return True

    def install_css(self) -> None:
        from gtk_menu import load_palette
        from shell_material import is_light_palette, mix_hex, picker_shell_css

        p = load_palette(self.theme_path)
        light = is_light_palette(p)
        muted_ink = mix_hex(p['fg-muted'], p['fg'], 0.26) if light else mix_hex(p['fg-muted'], p['fg'], 0.20)
        border_subtle = f"alpha({p['fg']}, 0.20)" if light else "alpha(#ffffff, 0.14)"
        frame_border = f"alpha({p['fg']}, 0.24)" if light else "alpha(#ffffff, 0.24)"
        frame_shadow = "0 1px 3px alpha(#0f2742, 0.10)" if light else "0 0 0 1px alpha(#000000, 0.36), 0 2px 6px alpha(#000000, 0.22)"
        card_bg = f"alpha({p['surface']}, 0.82)" if light else f"alpha({mix_hex(p['surface'], p['elevated'], 0.35)}, 0.64)"
        card_hover_bg = f"alpha({p['elevated']}, {0.90 if light else 0.76})"
        card_sel_bg = f"alpha({p['primary']}, {0.17 if light else 0.15})"
        chip_bg = f"alpha({p['surface']}, {0.84 if light else 0.68})"
        chip_active_bg = f"alpha({p['primary']}, {0.18 if light else 0.20})"
        badge_ink = mix_hex(p['primary'], p['fg'], 0.22) if light else p['primary']

        dynamic_dots = []
        for slug, (_label, fill) in FAMILIES.items():
            lum = relative_luminance(fill)
            if lum > 0.70:
                outline = "alpha(#0f2742, 0.56)"
            elif lum >= 0.35:
                outline = "alpha(#0f2742, 0.42)"
            else:
                outline = "alpha(#ffffff, 0.50)"
            dynamic_dots.append(f".dot-{slug} {{ background: {fill}; border-color: {outline}; }}")

        css = picker_shell_css(p, '.picker-root', '', '', radius=24)
        css += f"""
button {{ font-weight: 500; }}
button.directory-button {{
    min-width: 34px;
    min-height: 34px;
    padding: 0 12px;
    border-radius: 999px;
}}
.directory-label {{
    color: {p['fg']};
    font-size: 12.5px;
    font-weight: 600;
}}
.directory-chevron {{
    color: {muted_ink};
}}
.directory-folder-glyph {{
    color: {p['fg']};
}}
.filters {{ padding: 2px 0; }}
.filters flowboxchild {{
    padding: 0;
    margin: 0;
    border-radius: 999px;
}}
button.filter-chip {{
    background-color: {chip_bg};
    background-image: none;
    border: 1px solid {border_subtle};
    border-radius: 999px;
    padding: 5px 10px;
    box-shadow: none;
    transition: background-color 130ms ease, border-color 130ms ease;
}}
button.filter-chip:hover {{
    background-color: {card_hover_bg};
    border-color: alpha({p['primary']}, 0.55);
}}
button.filter-chip:focus-visible {{
    outline: 2px solid {p['primary']};
    outline-offset: 2px;
}}
button.filter-chip.active {{
    background-color: {chip_active_bg};
    border-color: {p['primary']};
    box-shadow: inset 0 1px 0 alpha(#ffffff, {0.38 if light else 0.14});
}}
.chip-name {{ font-size: 12px; font-weight: 600; color: {p['fg']}; }}
.chip-count {{ font-size: 12px; font-weight: 600; font-variant-numeric: tabular-nums; margin-left: 0; color: {muted_ink}; }}
button.filter-chip.active .chip-count {{ color: {p['fg']}; }}
.color-dot {{
    min-width: 12px;
    min-height: 12px;
    border: 1.5px solid;
    border-radius: 999px;
}}
.section-heading {{ color: {p['fg']}; font-size: 15px; font-weight: 700; }}
.theme-label {{
    color: {muted_ink};
    font-size: 12.5px;
    font-weight: 600;
    border: 1px solid {border_subtle};
    border-radius: 999px;
    padding: 6px 11px;
}}
flowboxchild {{
    padding: 0;
    margin: 0;
    background: transparent;
    border: 0;
    outline: none;
    border-radius: 16px;
}}
.wallpaper-card {{
    background-color: {card_bg};
    border: 1px solid {border_subtle};
    border-radius: 16px;
    padding: 8px;
    box-shadow: inset 0 1px 0 alpha(#ffffff, {0.42 if light else 0.08});
    transition: background-color 140ms ease, border-color 140ms ease;
}}
flowboxchild:hover .wallpaper-card {{
    background-color: {card_hover_bg};
    border-color: alpha({p['primary']}, 0.60);
}}
flowboxchild:focus-visible .wallpaper-card {{
    background-color: {card_sel_bg};
    border-color: {p['primary']};
    box-shadow: inset 0 1px 0 alpha(#ffffff, {0.48 if light else 0.14}), 0 0 0 1px alpha({p['primary']}, {0.32 if light else 0.28});
}}
.wallpaper-card.active-wallpaper {{
    border-color: alpha({p['primary']}, 0.72);
}}
.wallpaper-frame {{
    border-radius: 8px;
    background-color: alpha({p['surface']}, {0.45 if light else 0.35});
    border: 1px solid {frame_border};
    box-shadow: {frame_shadow};
}}
.wallpaper-preview {{ border-radius: 7px; background: transparent; }}
.wallpaper-title {{
    color: {p['fg']};
    font-size: 13px;
    font-weight: 600;
    padding: 0 2px;
}}
.empty-state {{
    padding: 32px 16px;
}}
.empty-state-icon {{
    color: {muted_ink};
    opacity: 0.85;
}}
.empty-state-title {{
    color: {p['fg']};
    font-size: 15px;
    font-weight: 600;
}}
.empty-state-detail {{
    color: {muted_ink};
    font-size: 12.5px;
    font-weight: 500;
}}
.active-badge, .live-badge {{
    background-color: alpha({p['bg']}, 0.90);
    border: 1px solid {badge_ink};
    border-radius: 999px;
    padding: 3px 8px;
    color: {badge_ink};
    font-size: 11px;
    font-weight: 700;
}}
.live-badge {{ color: {p['fg']}; border-color: {border_subtle}; }}
{" ".join(dynamic_dots)}
"""
        provider = Gtk.CssProvider()
        provider.load_from_string(css)
        display = Gdk.Display.get_default()
        if self.css_provider is not None:
            Gtk.StyleContext.remove_provider_for_display(display, self.css_provider)
        Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.css_provider = provider


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--theme", type=Path, required=True)
    parser.add_argument("--cache-dir", type=Path, required=True)
    parser.add_argument("--switcher", type=Path, required=True)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--explicit-directory", action="store_true")
    arguments = parser.parse_args()
    application = WallpaperPicker(arguments.theme, arguments.switcher, arguments.directory,
                                  arguments.cache_dir, arguments.explicit_directory)
    return application.run(sys.argv[:1])


if __name__ == "__main__":
    raise SystemExit(main())
