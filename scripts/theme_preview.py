"""Wallpaper crops and palette swatches shared by GTK theme pickers."""

from concurrent.futures import ThreadPoolExecutor
from math import pi
from pathlib import Path
from typing import Any

from gi.repository import Gdk, GLib, Gtk

_THUMB_CACHE: dict[tuple[str, int], Any] = {}


def _load_scaled_pixbuf(path: Path, width: int = 448, height: int = 252) -> Any:
    """Load and downscale a wallpaper thumbnail off the GTK main thread."""
    try:
        key = (str(path), path.stat().st_mtime_ns)
    except OSError:
        return None
    cached = _THUMB_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        from gi.repository import GdkPixbuf

        pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), width, height, True)
    except Exception:
        return None
    _THUMB_CACHE[key] = pixbuf
    return pixbuf


def _draw_swatch(cr, width: float, height: float, color: str, *, light: bool = False) -> None:
    rgba = Gdk.RGBA()
    rgba.parse(color)
    cr.set_source_rgba(rgba.red, rgba.green, rgba.blue, 1.0)
    radius = min(5.0, height / 2 - 0.5)
    x = y = 0.5
    w, h = width - 1.0, height - 1.0
    cr.new_path()
    cr.arc(x + w - radius, y + radius, radius, -1.5708, 0)
    cr.arc(x + w - radius, y + h - radius, radius, 0, 1.5708)
    cr.arc(x + radius, y + h - radius, radius, 1.5708, 3.1416)
    cr.arc(x + radius, y + radius, radius, 3.1416, 4.7124)
    cr.close_path()
    cr.fill_preserve()
    if light:
        cr.set_source_rgba(0.0, 0.0, 0.0, 0.16)
    else:
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.18)
    cr.set_line_width(1.0)
    cr.stroke()


def wallpaper_thumb(
    path: Path | None,
    *,
    fallback_color: str,
    executor: ThreadPoolExecutor | None = None,
    width: int = 224,
    height: int = 38,
) -> Gtk.DrawingArea:
    """Fixed-natural-size cover-cropped wallpaper strip loaded off the main thread."""
    area = Gtk.DrawingArea()
    area.set_size_request(width, height)
    area.set_hexpand(True)
    holder: dict[str, Any] = {"pixbuf": None}

    if path is not None:
        try:
            cache_key = (str(path), path.stat().st_mtime_ns)
            holder["pixbuf"] = _THUMB_CACHE.get(cache_key)
        except OSError:
            pass

    if holder["pixbuf"] is None and path is not None:
        def _decode() -> None:
            pix = _load_scaled_pixbuf(path)
            if pix is not None:
                def _apply() -> bool:
                    holder["pixbuf"] = pix
                    area.queue_draw()
                    return False

                GLib.idle_add(_apply)

        try:
            if executor is not None:
                executor.submit(_decode)
            else:
                _decode()
        except RuntimeError:
            pass

    def draw(_area, cr, w, h):
        cr.new_path()
        r = min(8.0, w / 2, h / 2)
        cr.arc(r, r, r, pi, 1.5 * pi)
        cr.arc(w - r, r, r, 1.5 * pi, 2 * pi)
        cr.arc(w - r, h - r, r, 0, pi / 2)
        cr.arc(r, h - r, r, pi / 2, pi)
        cr.close_path()
        cr.clip()
        pixbuf = holder["pixbuf"]
        if pixbuf is None:
            rgba = Gdk.RGBA()
            if rgba.parse(fallback_color):
                cr.set_source_rgba(rgba.red, rgba.green, rgba.blue, 1.0)
            else:
                cr.set_source_rgb(0.2, 0.3, 0.3)
            cr.paint()
            return
        pw, ph = pixbuf.get_width(), pixbuf.get_height()
        scale = max(w / pw, h / ph)
        cr.translate((w - pw * scale) / 2, (h - ph * scale) / 2)
        cr.scale(scale, scale)
        Gdk.cairo_set_source_pixbuf(cr, pixbuf, 0, 0)
        cr.paint()

    area.set_draw_func(draw)
    return area


def palette_strip(colors: tuple[str, ...]) -> Gtk.Box:
    box = Gtk.Box(spacing=5)
    surface = Gdk.RGBA()
    surface.parse(colors[1])
    light = surface.red * 0.2126 + surface.green * 0.7152 + surface.blue * 0.0722 > 0.62
    for color in colors:
        swatch = Gtk.DrawingArea()
        swatch.set_size_request(24, 12)
        swatch.set_draw_func(lambda _area, cr, w, h, c=color: _draw_swatch(cr, w, h, c, light=light))
        box.append(swatch)
    return box
