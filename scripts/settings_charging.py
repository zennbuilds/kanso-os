"""GTK charging threshold indicator using the shell's shared rail artwork."""

import json
from pathlib import Path

import cairo
from gi.repository import Gtk

import kanso_paths
from shell_motion import watch_animations


RAIL = json.loads(kanso_paths.charging_rail_file().read_text())


class ChargeRange(Gtk.DrawingArea):
    def __init__(self, start, end, charging):
        super().__init__(content_height=RAIL['height'], hexpand=True)
        self.add_css_class('charge-range')
        self._range = start, end
        self._frame = None
        self._origin = None
        self._phase = None
        self._motion = None
        self.set_draw_func(ChargeRange._draw)
        if charging:
            self.connect_after('map', lambda widget: widget._start_motion())
            self.connect('unmap', lambda widget: widget._unmap_motion())

    def _start_motion(self):
        if self._motion is None:
            self._motion = watch_animations(self, self._animations_changed)

    def _unmap_motion(self):
        if self._motion is not None:
            self._motion.close()
            self._motion = None
        self._stop()

    def _animations_changed(self, enabled):
        if not enabled:
            self._stop()
        elif self.get_mapped() and self._frame is None:
            self._frame = self.add_tick_callback(self._tick)

    def _stop(self):
        if self._frame is not None:
            self.remove_tick_callback(self._frame)
            self._frame = None
        self._origin = self._phase = None
        self.queue_draw()

    def _tick(self, _widget, clock):
        now = clock.get_frame_time()
        if self._origin is None:
            self._origin = now
        self._phase = (now - self._origin) % RAIL['period_us'] / RAIL['period_us']
        self.queue_draw()
        return True

    def _draw(self, cr, width, height):
        accent = self.get_color()
        r, g, b = accent.red, accent.green, accent.blue
        luma = r * .2126 + g * .7152 + b * .0722
        gray = .45 + .40 * luma
        divider_ink = .10 if luma >= .54 else .93
        y = height / 2
        left, right = RAIL['inset'], max(RAIL['inset'], width - RAIL['inset'])
        start, end = (left + (right-left) * point / 100 for point in self._range)
        thickness = RAIL['track']

        cr.set_line_width(thickness)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_source_rgba(gray, gray, gray, RAIL['track_alpha'])
        cr.move_to(left, y)
        cr.line_to(right, y)
        cr.stroke()

        cr.save()
        cr.rectangle(start, y - thickness / 2, end - start, thickness)
        cr.clip()
        cr.set_source_rgba(r, g, b, RAIL['band_alpha'])
        cr.paint()
        if self._phase is not None and self._phase > 0 and end > start:
            fill_fraction = RAIL['fill_fraction']
            fraction = min(self._phase / fill_fraction, 1)
            front = start + (end - start) * fraction
            fade = min((1 - self._phase) / (1 - fill_fraction), 1)
            shine = cairo.LinearGradient(start, y, front, y)
            for offset, alpha in RAIL['shine_stops']:
                shine.add_color_stop_rgba(offset, 1, 1, 1, alpha * fade)
            cr.set_source(shine)
            cr.rectangle(start, y - thickness / 2, front - start, thickness)
            cr.fill()
        cr.restore()

        cr.set_line_cap(cairo.LINE_CAP_BUTT)
        cr.set_line_width(RAIL['divider'])
        cr.set_source_rgba(divider_ink, divider_ink, divider_ink, .88)
        for x in (start, end):
            cr.move_to(x, y - RAIL['divider_extent'])
            cr.line_to(x, y + RAIL['divider_extent'])
            cr.stroke()
