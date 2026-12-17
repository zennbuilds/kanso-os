"""Capability-aware Power, Battery, Thermal Guard, and Deep Sleep Settings page."""
from __future__ import annotations

import math
import time

import cairo
from gi.repository import GLib, Gtk, Pango

from power_policy import (
    PROFILE_ORDER,
    ULTRA_DISCLAIMER_BODY,
    ULTRA_DISCLAIMER_TITLE,
    ULTRA_POWER_SAVER,
    format_duration_minutes,
)

PROFILE_NAMES = {
    ULTRA_POWER_SAVER: 'Ultra power saver',
    'power-saver': 'Power saver',
    'balanced': 'Balanced',
    'performance': 'Performance',
}
PROFILE_SHORT_NAMES = {
    'power-saver': 'Saver',
    'balanced': 'Balanced',
    'performance': 'Performance',
}
# Matches the bar power profile dot colors in native/shell/src/ui/battery.rs.
PROFILE_DOT_RGB = {
    ULTRA_POWER_SAVER: (0.95, 0.68, 0.28),
    'power-saver': (0.498, 0.820, 0.620),
    'balanced': (0.604, 0.647, 0.694),
    'performance': (0.494, 0.714, 1.000),
}
IDLE_INTERVALS = [0, 60, 180, 300, 600, 900, 1800, 2700, 3600, 7200]
HIBERNATE_DELAYS = [15, 30, 45, 60, 90, 120, 180, 240]


def _rounded_rect(cr, x: float, y: float, w: float, h: float, r: float) -> None:
    r = max(0.0, min(r, w / 2.0, h / 2.0))
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


def _register_popover(app, popover: Gtk.Popover) -> None:
    """Keep Settings live-refresh from tearing down an open popover while the user interacts with it."""
    popover.set_offset(0, 4)

    def _on_map(_widget):
        if hasattr(app, '_open_popovers'):
            app._open_popovers.add(popover)

    def _on_close(_widget):
        if hasattr(app, '_open_popovers'):
            app._open_popovers.discard(popover)
        if hasattr(app, '_popover_closed_at'):
            app._popover_closed_at = time.monotonic()

    popover.connect('map', _on_map)
    popover.connect('unmap', _on_close)
    popover.connect('closed', _on_close)


def _profile_dot(profile: str, size: int = 8) -> Gtk.DrawingArea:
    dot = Gtk.DrawingArea(content_width=size, content_height=size, valign=Gtk.Align.CENTER)
    r, g, b = PROFILE_DOT_RGB.get(profile, (0.60, 0.65, 0.70))

    def _draw(_area, cr, width: int, height: int) -> None:
        radius = min(width, height) / 2.0 - 0.5
        if radius <= 0:
            return
        cr.set_source_rgba(r, g, b, 0.96)
        cr.arc(width / 2.0, height / 2.0, radius, 0.0, 2.0 * math.pi)
        cr.fill()

    dot.set_draw_func(_draw)
    return dot


def _profile_check(active: bool, size: int = 20) -> Gtk.DrawingArea:
    """Bold theme-tinted tick for profile rows; the themed select glyph renders thin at this size.

    The column always occupies ``size`` px so labels stay aligned, and
    ``set_profile_active`` redraws the tick as selection changes.
    """
    check = Gtk.DrawingArea(content_width=size, content_height=size, valign=Gtk.Align.CENTER)
    check.add_css_class('profile-check')
    state = {'active': bool(active)}

    def _draw(_area, cr, width: int, height: int) -> None:
        if not state['active']:
            return
        color = _area.get_color()
        cr.set_source_rgba(color.red, color.green, color.blue, 0.95)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        cr.set_line_width(2.6)
        w, h = float(width), float(height)
        cr.move_to(w * 0.18, h * 0.54)
        cr.line_to(w * 0.42, h * 0.78)
        cr.line_to(w * 0.84, h * 0.28)
        cr.stroke()

    def _set_active(value: bool) -> None:
        state['active'] = bool(value)
        check.queue_draw()

    check.set_profile_active = _set_active  # type: ignore[attr-defined]
    check.set_draw_func(_draw)
    return check


def format_profile_selection(selected: list[str], available: list[str] | None = None) -> str:
    """Concise, scannable label for a multi-profile selection."""
    order = [p for p in PROFILE_ORDER if available is None or p in available] or list(PROFILE_ORDER)
    chosen = [p for p in order if p in selected]
    if not chosen:
        return 'Off'
    if len(chosen) == len(order):
        return 'All profiles'
    if len(chosen) == 1:
        return PROFILE_NAMES[chosen[0]]
    return ', '.join(PROFILE_SHORT_NAMES[p] for p in chosen)


def _profile_multi_select(app, available: list[str], selected: list[str], on_change) -> Gtk.MenuButton:
    """Fixed-width dropdown-styled multi-select control so the popover never shifts while toggling."""
    order = [p for p in PROFILE_ORDER if p in available] or list(PROFILE_ORDER)
    current = [p for p in order if p in selected]
    picker_width = 214

    btn_content = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER, hexpand=True)
    dots_box = Gtk.Box(spacing=4, valign=Gtk.Align.CENTER)
    summary_label = Gtk.Label(xalign=0, hexpand=True)
    summary_label.set_ellipsize(Pango.EllipsizeMode.END)
    chevron = Gtk.Image.new_from_icon_name('pan-down-symbolic')
    chevron.set_pixel_size(14)
    btn_content.append(dots_box)
    btn_content.append(summary_label)
    btn_content.append(chevron)

    button = Gtk.MenuButton(child=btn_content, valign=Gtk.Align.CENTER)
    button.set_size_request(picker_width, -1)
    button.add_css_class('profile-picker')

    def _sync_summary() -> None:
        while (child := dots_box.get_first_child()) is not None:
            dots_box.remove(child)
        for prof in current:
            dots_box.append(_profile_dot(prof, size=8))
        dots_box.set_visible(bool(current))
        text = format_profile_selection(current, order)
        summary_label.set_label(text)
        if current:
            summary_label.remove_css_class('profile-picker-off')
            button.set_tooltip_text('Active in: ' + ', '.join(PROFILE_NAMES[p] for p in current))
        else:
            summary_label.add_css_class('profile-picker-off')
            button.set_tooltip_text('Disabled in all power profiles')

    menu_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    menu_box.set_size_request(picker_width - 10, -1)
    menu_box.add_css_class('profile-picker-menu')

    checks: dict[str, Gtk.CheckButton] = {}
    ticks: dict[str, Gtk.DrawingArea] = {}
    for prof in order:
        check = Gtk.CheckButton(active=(prof in current))
        row_box = Gtk.Box(spacing=10, valign=Gtk.Align.CENTER, hexpand=True)
        tick = _profile_check(prof in current)
        ticks[prof] = tick
        row_box.append(tick)
        row_box.append(Gtk.Label(label=PROFILE_NAMES[prof], xalign=0, hexpand=True))
        dot = _profile_dot(prof, size=9)
        dot.set_halign(Gtk.Align.END)
        row_box.append(dot)
        check.set_child(row_box)

        def _on_toggled(_btn, _prof=prof) -> None:
            nonlocal current
            current = [p for p in order if checks[p].get_active()]
            ticks[_prof].set_profile_active(checks[_prof].get_active())  # type: ignore[attr-defined]
            _sync_summary()
            on_change(list(current))

        check.connect('toggled', _on_toggled)
        checks[prof] = check
        menu_box.append(check)

    popover = Gtk.Popover()
    popover.set_has_arrow(False)
    popover.set_halign(Gtk.Align.END)
    popover.set_child(menu_box)
    _register_popover(app, popover)
    button.set_popover(popover)
    _sync_summary()
    return button


def _profile_single_select(app, available: list[str], current_profile: str, on_change) -> Gtk.MenuButton:
    """Fixed-width single-profile selector with dot, label, and bold tick rows.

    Mirrors the multi-select above and the bar popup so every profile choice
    reads the same way. ``on_change`` returning ``False`` rejects the choice
    (used while the Ultra disclaimer is pending) and leaves the shown
    selection unchanged.
    """
    # Keep the caller's order (backend puts Ultra first); unlike the
    # efficiency multi-select, this selector must offer Ultra too.
    order = [p for p in available if p in PROFILE_NAMES]
    if not order:
        order = list(PROFILE_ORDER)
    picker_width = 214
    state = {'current': current_profile if current_profile in order else order[0]}

    btn_content = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER, hexpand=True)
    dot_box = Gtk.Box(spacing=4, valign=Gtk.Align.CENTER)
    summary_label = Gtk.Label(xalign=0, hexpand=True)
    summary_label.set_ellipsize(Pango.EllipsizeMode.END)
    chevron = Gtk.Image.new_from_icon_name('pan-down-symbolic')
    chevron.set_pixel_size(14)
    btn_content.append(dot_box)
    btn_content.append(summary_label)
    btn_content.append(chevron)

    button = Gtk.MenuButton(child=btn_content, valign=Gtk.Align.CENTER)
    button.set_size_request(picker_width, -1)
    button.add_css_class('profile-picker')

    menu_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    menu_box.set_size_request(picker_width - 10, -1)
    menu_box.add_css_class('profile-picker-menu')

    popover = Gtk.Popover()
    popover.set_has_arrow(False)
    popover.set_halign(Gtk.Align.END)
    popover.set_child(menu_box)
    _register_popover(app, popover)
    button.set_popover(popover)

    rows: dict[str, tuple[Gtk.Button, Gtk.DrawingArea]] = {}

    def _sync() -> None:
        while (child := dot_box.get_first_child()) is not None:
            dot_box.remove(child)
        dot_box.append(_profile_dot(state['current'], size=8))
        summary_label.set_label(PROFILE_NAMES[state['current']])
        button.set_tooltip_text('Active profile: ' + PROFILE_NAMES[state['current']])
        for prof, (row_btn, tick) in rows.items():
            selected = prof == state['current']
            tick.set_profile_active(selected)  # type: ignore[attr-defined]
            if selected:
                row_btn.add_css_class('selected')
            else:
                row_btn.remove_css_class('selected')
            row_btn.update_property(
                [Gtk.AccessibleProperty.LABEL],
                [PROFILE_NAMES[prof] + (', active' if selected else '')],
            )

    for prof in order:
        row_box = Gtk.Box(spacing=10, valign=Gtk.Align.CENTER, hexpand=True)
        row_box.append(_profile_dot(prof, size=9))
        row_box.append(Gtk.Label(label=PROFILE_NAMES[prof], xalign=0, hexpand=True))
        tick = _profile_check(prof == state['current'])
        row_box.append(tick)
        row_btn = Gtk.Button(child=row_box)
        row_btn.add_css_class('profile-option')
        row_btn.add_css_class('flat')

        def _on_clicked(_btn, _prof=prof) -> None:
            popover.popdown()
            if _prof == state['current']:
                return
            if on_change(_prof) is False:
                return
            state['current'] = _prof
            _sync()

        row_btn.connect('clicked', _on_clicked)
        rows[prof] = (row_btn, tick)
        menu_box.append(row_btn)

    _sync()
    return button


class InfoIcon(Gtk.DrawingArea):
    """Crisp, theme-tinted vector info icon (~2x visual size of tiny symbolic glyphs)."""

    def __init__(self, size: int = 24) -> None:
        super().__init__(content_width=size, content_height=size, valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER)
        self.set_draw_func(self._draw)

    def _draw(self, _area, cr, width: int, height: int) -> None:
        color = self.get_color()
        cx = width / 2.0
        cy = height / 2.0
        radius = min(width, height) / 2.0 - 1.5
        if radius <= 2.0:
            return
        cr.set_source_rgba(color.red, color.green, color.blue, color.alpha * 0.92)
        cr.set_line_width(1.8)
        cr.arc(cx, cy, radius, 0.0, 2.0 * math.pi)
        cr.stroke()

        # Dot of the "i"
        cr.arc(cx, cy - radius * 0.43, 1.45, 0.0, 2.0 * math.pi)
        cr.fill()

        # Stem of the "i"
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_line_width(2.0)
        cr.move_to(cx, cy - radius * 0.10)
        cr.line_to(cx, cy + radius * 0.48)
        cr.stroke()


def _info_button(app, title: str, body_markup: str) -> Gtk.Button:
    """Frameless info icon: hover to preview, click to pin open until dismissed."""
    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    content.add_css_class('power-info-popover')
    title_lbl = Gtk.Label(label=title, xalign=0, wrap=True, max_width_chars=36)
    title_lbl.add_css_class('power-info-title')
    body_lbl = Gtk.Label(xalign=0, wrap=True, max_width_chars=38)
    body_lbl.set_markup(body_markup)
    body_lbl.add_css_class('power-info-body')
    content.append(title_lbl)
    content.append(body_lbl)

    button = Gtk.Button(child=InfoIcon(24), valign=Gtk.Align.CENTER)
    button.add_css_class('power-info-btn')
    button.add_css_class('flat')
    button.update_property([Gtk.AccessibleProperty.LABEL], [f'About {title}'])

    popover = Gtk.Popover()
    popover.set_has_arrow(False)
    popover.set_autohide(False)
    popover.set_position(Gtk.PositionType.BOTTOM)
    popover.set_child(content)
    popover.set_parent(button)
    _register_popover(app, popover)

    state: dict[str, object] = {
        'pinned': False,
        'hover_btn': False,
        'hover_pop': False,
        'reopening': False,
        'timer': None,
    }

    def _cancel_timer() -> None:
        timer_id = state['timer']
        if timer_id is not None:
            GLib.source_remove(timer_id)
            state['timer'] = None

    def _schedule_close() -> None:
        _cancel_timer()
        if state['pinned']:
            return

        def _do_close() -> bool:
            state['timer'] = None
            if not state['pinned'] and not state['hover_btn'] and not state['hover_pop']:
                popover.popdown()
            return False

        state['timer'] = GLib.timeout_add(160, _do_close)

    def _on_btn_enter(_ctrl, _x, _y) -> None:
        state['hover_btn'] = True
        _cancel_timer()
        if not state['pinned'] and not popover.get_visible():
            popover.set_autohide(False)
            popover.popup()

    def _on_btn_leave(_ctrl) -> None:
        state['hover_btn'] = False
        _schedule_close()

    def _on_pop_enter(_ctrl, _x, _y) -> None:
        state['hover_pop'] = True
        _cancel_timer()

    def _on_pop_leave(_ctrl) -> None:
        state['hover_pop'] = False
        _schedule_close()

    def _on_clicked(_btn) -> None:
        _cancel_timer()
        if state['pinned']:
            state['pinned'] = False
            button.remove_css_class('pinned')
            popover.set_autohide(False)
            popover.popdown()
            return
        state['pinned'] = True
        button.add_css_class('pinned')
        if popover.get_visible():
            state['reopening'] = True
            popover.popdown()
            popover.set_autohide(True)
            popover.popup()
            state['reopening'] = False
        else:
            popover.set_autohide(True)
            popover.popup()

    def _on_closed(_pop) -> None:
        if state['reopening']:
            return
        _cancel_timer()
        state['pinned'] = False
        state['hover_pop'] = False
        button.remove_css_class('pinned')
        popover.set_autohide(False)

    btn_motion = Gtk.EventControllerMotion()
    btn_motion.connect('enter', _on_btn_enter)
    btn_motion.connect('leave', _on_btn_leave)
    button.add_controller(btn_motion)

    pop_motion = Gtk.EventControllerMotion()
    pop_motion.connect('enter', _on_pop_enter)
    pop_motion.connect('leave', _on_pop_leave)
    popover.add_controller(pop_motion)

    button.connect('clicked', _on_clicked)
    popover.connect('closed', _on_closed)
    button.connect('destroy', lambda _w: (_cancel_timer(), popover.unparent()))
    return button


class BatteryCapsule(Gtk.DrawingArea):
    """Compact theme-tinted battery capsule that never competes with the Charging rail below."""

    def __init__(self, capacity: int, charging: bool) -> None:
        super().__init__(content_width=40, content_height=22, valign=Gtk.Align.CENTER)
        self._fraction = max(0.0, min(1.0, capacity / 100.0))
        self._charging = charging
        self.add_css_class('battery-glyph')
        if not charging:
            if capacity <= 10:
                self.add_css_class('battery-critical')
            elif capacity <= 20:
                self.add_css_class('battery-low')
        self.set_draw_func(self._draw)

    def _draw(self, _area, cr, width: int, height: int) -> None:
        color = self.get_color()
        r, g, b = color.red, color.green, color.blue
        body_w = width - 5.0
        body_h = height - 4.0
        x, y = 1.0, 2.0

        # Subtle outline + terminal nib
        cr.set_source_rgba(r, g, b, 0.35)
        cr.set_line_width(1.6)
        _rounded_rect(cr, x, y, body_w, body_h, 5.0)
        cr.stroke()

        _rounded_rect(cr, x + body_w + 1.4, y + body_h * 0.28, 2.4, body_h * 0.44, 1.2)
        cr.fill()

        # Inner capacity fill
        inset = 3.0
        max_fill = max(0.0, body_w - inset * 2)
        fill_w = max(3.0 if self._fraction > 0 else 0.0, max_fill * self._fraction)
        if fill_w > 0:
            cr.set_source_rgba(r, g, b, 0.92)
            _rounded_rect(cr, x + inset, y + inset, fill_w, body_h - inset * 2, 2.6)
            cr.fill()


def _battery_estimate_text(item: dict, telemetry: dict | None) -> str:
    if not telemetry:
        return ''
    eta = format_duration_minutes(telemetry.get('time_remaining_min'))
    if not eta:
        return ''
    if str(item.get('status', '')).casefold() == 'discharging':
        return f'Estimated {eta} remaining'
    if str(item.get('status', '')).casefold() == 'charging':
        return f'Estimated {eta} to full'
    return ''


def _battery_status_display(item: dict, charging: dict | None) -> tuple[str, str]:
    """Return a concise, non-truncating status value plus a full tooltip explanation."""
    if charging and charging.get('battery') == item.get('name') and charging.get('detail'):
        full = str(charging['detail'])
        low = full.casefold()
        start = charging.get('start')
        if 'waiting to drop below' in low and start is not None:
            return f'Paused until {start}%', full
        if 'at charge limit' in low:
            return 'At charge limit', full
        if 'conservation mode' in low:
            return 'Conservation mode', full
        if 'not charging' in low:
            return 'Not charging', full
        return full, full
    raw = str(item.get('status') or '')
    return raw, raw


def _battery_status_value(item: dict, charging: dict | None) -> str:
    return _battery_status_display(item, charging)[0]


def _battery_specs(item: dict, telemetry: dict | None, charging: dict | None) -> list[tuple[str, str, str]]:
    specs: list[tuple[str, str, str]] = []
    status_val, status_tip = _battery_status_display(item, charging)
    if status_val:
        specs.append(('Status', status_val, status_tip))
    if telemetry:
        if telemetry.get('power_watts') is not None:
            watts = f"{telemetry['power_watts']:.1f} W"
            specs.append(('Power draw', watts, watts))
        if telemetry.get('health_pct') is not None:
            health = f"{telemetry['health_pct']}%"
            specs.append(('Health', health, health))
        if telemetry.get('energy_full_wh') is not None and telemetry.get('energy_full_design_wh') is not None:
            cap = f"{telemetry['energy_full_wh']:.1f} / {telemetry['energy_full_design_wh']:.1f} Wh"
            specs.append(('Capacity', cap, cap))
        if telemetry.get('cycle_count') is not None:
            cycles = str(telemetry['cycle_count'])
            specs.append(('Cycles', cycles, cycles))
    return specs


def _build_battery_card(app, box: Gtk.Box, item: dict, telemetry: dict | None, charging: dict | None) -> None:
    card = app.section(box, 'Battery')
    split = Gtk.Box(spacing=22)
    split.add_css_class('battery-summary')

    # Left: compact battery glyph + large percentage + solo remaining-time estimate
    left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, hexpand=True, valign=Gtk.Align.CENTER)
    headline = Gtk.Box(spacing=12, valign=Gtk.Align.CENTER)
    is_charging = str(item.get('status', '')).casefold() == 'charging'
    headline.append(BatteryCapsule(int(item.get('capacity', 0)), is_charging))
    pct_label = Gtk.Label(label=f"{item['capacity']}%", xalign=0, css_classes=['battery-percent'])
    headline.append(pct_label)
    left.append(headline)

    estimate_text = _battery_estimate_text(item, telemetry)
    if estimate_text:
        status_label = Gtk.Label(label=estimate_text, xalign=0, wrap=True, css_classes=['battery-status'])
        left.append(status_label)
    split.append(left)

    # Right: fixed-width aligned key-value grid so the vertical separator never shifts
    specs = _battery_specs(item, telemetry, charging)
    if specs:
        grid = Gtk.Grid(column_spacing=16, row_spacing=5, valign=Gtk.Align.CENTER, hexpand=False)
        grid.set_size_request(276, -1)
        grid.add_css_class('battery-specs')
        for row_idx, (key, val, tip) in enumerate(specs):
            k_lbl = Gtk.Label(label=key, xalign=0, css_classes=['battery-spec-key'])
            v_lbl = Gtk.Label(label=val, xalign=1, hexpand=True, css_classes=['battery-spec-val'])
            v_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            v_lbl.set_max_width_chars(28)
            v_lbl.set_tooltip_text(tip)
            grid.attach(k_lbl, 0, row_idx, 1, 1)
            grid.attach(v_lbl, 1, row_idx, 1, 1)
        split.append(grid)

    card.append(split)


def _build_charging_section(app, box: Gtk.Box, charging: dict | None) -> None:
    if not charging:
        return
    if not charging.get('supported'):
        app.row(
            app.section(box, 'Charging'),
            'Charge limits unavailable',
            'This battery does not report adjustable charging thresholds.',
        )
        return

    mode = charging.get('mode', 'start_end')
    card = app.section(box, 'Charging')

    if mode == 'conservation':
        if not charging['ready']:
            app.row(
                card,
                'Battery conservation',
                'Enable the battery helper once to control firmware conservation mode (~60–80%).',
                app.button('Enable…', lambda: app.change(app.backend.charging_setup)),
            )
            return
        app.row(
            card,
            'Battery conservation',
            'Caps charging around 60–80% in firmware to reduce long-term wear.',
            app.toggle(
                bool(charging.get('conservation_enabled')),
                lambda active: app.change(lambda: app.backend.conservation_mode_change(active)),
            ),
        )
        return

    from settings_charging import ChargeRange

    start_val = charging['start'] if charging.get('start') is not None else 0
    end_val = charging['end'] if charging.get('end') is not None else 100
    summary = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    summary.add_css_class('charge-summary')
    heading = Gtk.Box(spacing=12)
    icon = Gtk.Image.new_from_icon_name('battery-good-symbolic')
    icon.set_pixel_size(32)
    heading.append(icon)
    heading.append(Gtk.Label(label='Charging limit', xalign=0, hexpand=True, css_classes=['row-name']))
    heading.append(Gtk.Label(label=f'{end_val}%', css_classes=['charge-value']))
    summary.append(heading)
    summary.append(ChargeRange(start_val, end_val, charging['charging']))

    legend = Gtk.Box(spacing=12)
    if mode == 'start_end' and charging.get('start') is not None:
        legend.append(Gtk.Label(label=f"Start below {charging['start']}%", xalign=0, hexpand=True, css_classes=['detail']))
    else:
        legend.append(Gtk.Label(label='Stop-only hardware threshold', xalign=0, hexpand=True, css_classes=['detail']))
    legend.append(Gtk.Label(label=f'Stop at {end_val}%', xalign=1, css_classes=['detail']))
    summary.append(legend)
    card.append(summary)

    if not charging['ready']:
        app.row(
            card,
            'Charge controls',
            'Enable the battery helper once to adjust charging limits.',
            app.button('Enable…', lambda: app.change(app.backend.charging_setup)),
        )
        return

    modes, labels = zip(*charging['options'])
    policy = charging['policy']
    detail = '85% on the go · 50% with an external display connected.' if policy == 'smart' else ''
    app.row(
        card,
        'Charging mode',
        detail,
        app.dropdown(
            labels,
            modes.index(policy),
            lambda index: app.change(lambda: app.backend.charging_mode_change(modes[index])),
        ),
    )
    if policy == 'fixed':
        limit_detail = (
            'Charging starts 5 percentage points below the selected limit.'
            if mode == 'start_end'
            else 'Charging stops once the battery reaches the selected limit.'
        )
        app.row(
            card,
            'Charge up to',
            limit_detail,
            app.slider(
                charging['limit'],
                lambda value: app.change(lambda: app.backend.charging_change(limit=value)),
                40,
                100,
            ),
        )
    if charging.get('emergency'):
        app.row(card, 'Battery saver active', 'Automatic charge limit changes resume when you plug in.')


def _confirm_ultra_power_saver(app, on_confirm, on_cancel) -> None:
    """Show a themed disclaimer modal before enabling Ultra Power Saver."""
    parent = getattr(app, 'window', None)
    dialog = Gtk.Dialog(title=ULTRA_DISCLAIMER_TITLE, transient_for=parent, modal=True)
    dialog.add_css_class('backup-dialog')
    dialog.set_default_size(440, -1)
    dialog.add_button('Cancel', Gtk.ResponseType.CANCEL)
    accept_btn = dialog.add_button('Enable', Gtk.ResponseType.ACCEPT)
    accept_btn.add_css_class('suggested-action')
    actions = accept_btn.get_parent()
    if actions is not None:
        actions.add_css_class('dialog-actions')
        if isinstance(actions, Gtk.Box):
            actions.set_spacing(8)
    content = dialog.get_content_area()
    content.set_spacing(10)
    content.set_margin_start(24)
    content.set_margin_end(24)
    content.set_margin_top(18)
    content.set_margin_bottom(22)
    body = Gtk.Label(label=ULTRA_DISCLAIMER_BODY, wrap=True, xalign=0, max_width_chars=46)
    content.append(body)
    handled = {'done': False}

    def _on_response(_dlg, result) -> None:
        if handled['done']:
            return
        handled['done'] = True
        dialog.destroy()
        if result == Gtk.ResponseType.ACCEPT:
            on_confirm()
        else:
            on_cancel()

    dialog.connect('response', _on_response)
    dialog.present()


def _build_power_mode_section(app, box: Gtk.Box, data: dict, is_laptop: bool) -> None:
    card = app.section(box, 'Power mode')
    profiles = data['profiles']
    std_profiles = [p for p in profiles if p in PROFILE_ORDER]
    policy = data.get('power_policy', {})
    daemon = data.get('profile_daemon') or {}
    engine = daemon.get('engine', '')
    kanso_mapped = bool(daemon.get('kanso_profiles_mapped'))
    if profiles and data['current'] in profiles:
        detail = ''
        if data['current'] == ULTRA_POWER_SAVER:
            detail = 'Turbo Boost paused · visual effects reduced'
        elif engine == 'tuned-ppd' and kanso_mapped:
            detail = 'Optimized Kanso power schemes active'
        elif engine == 'tuned-ppd':
            detail = 'Dynamic power schemes active'
        def _on_profile_chosen(chosen: str) -> bool:
            if chosen == ULTRA_POWER_SAVER and data['current'] != ULTRA_POWER_SAVER:
                _confirm_ultra_power_saver(
                    app,
                    lambda: app.change(lambda: app.backend.power_profile(ULTRA_POWER_SAVER), refresh=True),
                    lambda: None,
                )
                return False
            was_ultra = data['current'] == ULTRA_POWER_SAVER
            app.change(lambda: app.backend.power_profile(chosen), refresh=was_ultra)
            return True

        app.row(
            card,
            'Power profile',
            detail,
            _profile_single_select(app, profiles, data['current'], _on_profile_chosen),
        )
    else:
        app.row(card, 'Power profiles unavailable', 'The power profile service did not report an active profile.')

    if engine != 'tuned-ppd' or not kanso_mapped:
        app.row(
            card,
            'Optimized Kanso power schemes',
            'Enable Kanso dynamic power schemes for better battery life and responsiveness.',
            app.button('Enable…', lambda: app.change(app.backend.tuned_migrate)),
        )

    if is_laptop and std_profiles:
        auto_enabled = bool(policy.get('auto_profile', True))
        app.row(
            card,
            'Automatic AC / battery profile',
            'Switch power profiles automatically when plugging in or unplugging.',
            app.toggle(
                auto_enabled,
                lambda active: app.change(lambda: app.backend.power_policy_change(auto_profile=active)),
            ),
        )
        if auto_enabled:
            bat_prof = policy.get('battery_profile', 'power-saver')
            ac_prof = policy.get('ac_profile', 'balanced')
            if bat_prof not in std_profiles:
                bat_prof = std_profiles[0]
            if ac_prof not in std_profiles:
                ac_prof = std_profiles[min(1, len(std_profiles) - 1)]

            def _battery_chosen(prof: str) -> bool:
                app.change(
                    lambda: app.backend.power_policy_change(battery_profile=prof),
                    refresh=False,
                )
                return True

            def _ac_chosen(prof: str) -> bool:
                app.change(
                    lambda: app.backend.power_policy_change(ac_profile=prof),
                    refresh=False,
                )
                return True

            # Indented under the toggle so these rows read as belonging to
            # "Automatic AC / battery profile".
            card.append(Gtk.Separator())
            group = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            group.add_css_class('power-auto-group')
            card.append(group)
            app.row(
                group,
                'On battery',
                '',
                _profile_single_select(app, std_profiles, bat_prof, _battery_chosen),
            )
            app.row(
                group,
                'Plugged in',
                '',
                _profile_single_select(app, std_profiles, ac_prof, _ac_chosen),
            )
        else:
            hint = Gtk.Label(
                label='Turn this on to choose separate profiles for battery and plugged in.',
                xalign=0,
                wrap=True,
            )
            hint.add_css_class('detail')
            hint.add_css_class('power-auto-hint')
            card.append(hint)


def _build_efficiency_section(app, box: Gtk.Box, data: dict, is_laptop: bool) -> None:
    policy = data.get('power_policy', {})
    profiles = data.get('profiles') or list(PROFILE_ORDER)

    if not is_laptop:
        return
    card = app.section(box, 'Efficiency')
    app.row(
        card,
        'Lower built-in display to 60 Hz',
        'Switches high-refresh built-in panels to 60 Hz in the selected profiles.',
        _profile_multi_select(
            app,
            profiles,
            list(policy.get('lower_refresh_profiles', ['power-saver'])),
            lambda selected: app.change(
                lambda: app.backend.power_policy_change(lower_refresh_profiles=selected),
                refresh=False,
            ),
        ),
    )
    app.row(
        card,
        'Dim screen before turning off',
        'Dims the built-in display halfway to the battery screen-off timeout.',
        app.toggle(
            bool(policy.get('dim_on_battery', True)),
            lambda active: app.change(
                lambda: app.backend.power_policy_change(dim_on_battery=active),
                refresh=False,
            ),
        ),
    )


def _build_thermal_section(app, box: Gtk.Box, data: dict) -> None:
    thermal = data.get('thermal', {})
    temps = data.get('temperatures', {})
    live = data.get('thermal_live', {})
    boost = data.get('boost', {})

    card = app.section(box, 'Thermal guard')

    cpu_c = temps.get('cpu_c') if temps.get('cpu_c') is not None else live.get('cpu_c')
    gpu_c = temps.get('gpu_c') if temps.get('gpu_c') is not None else live.get('gpu_c')
    status_bits: list[str] = []
    if cpu_c is not None:
        status_bits.append(f'CPU {round(cpu_c)}°C')
    if gpu_c is not None:
        status_bits.append(f'GPU {round(gpu_c)}°C')
    if live.get('throttling'):
        status_bits.append('Limiting heat' + (' · turbo boost paused' if live.get('boost_capped') else ''))

    enabled = bool(thermal.get('enabled', True))
    app.row(
        card,
        'Thermal guard',
        ' · '.join(status_bits) if status_bits else 'Monitors CPU temperature and limits heat automatically.',
        app.toggle(
            enabled,
            lambda active: app.change(lambda: app.backend.thermal_change(enabled=active)),
        ),
    )

    if enabled:
        app.row(
            card,
            'Max CPU temperature',
            'Soft target where Kanso steps down power and turbo boost. Brief spikes a few degrees above are normal during sudden bursts.',
            app.slider(
                int(thermal.get('max_temp_c', 85)),
                lambda value: app.change(lambda: app.backend.thermal_change(max_temp_c=int(value)), refresh=False),
                65,
                98,
                '°C',
            ),
        )
        app.row(
            card,
            'Step down power profile',
            'Steps Performance → Balanced → Power saver when hot, then restores after cooling.',
            app.toggle(
                bool(thermal.get('step_down_profile', True)),
                lambda active: app.change(
                    lambda: app.backend.thermal_change(step_down_profile=active),
                    refresh=False,
                ),
            ),
        )
        boost_detail = (
            'Temporarily disables CPU turbo boost above the limit to enforce your target temperature.'
            if boost.get('writable')
            else (
                'Requires CPU turbo boost write permission to pause boost automatically.'
                if boost.get('supported')
                else 'This CPU does not expose a software turbo boost switch.'
            )
        )
        boost_toggle = app.toggle(
            bool(thermal.get('disable_boost_on_overheat', True)),
            lambda active: app.change(
                lambda: app.backend.thermal_change(disable_boost_on_overheat=active),
                refresh=False,
            ),
        )
        if not boost.get('supported'):
            boost_toggle.set_sensitive(False)
        app.row(card, 'Pause turbo boost above limit', boost_detail, boost_toggle)


def _sleep_mode_label(mode: str) -> str:
    if mode == 's2idle':
        return 'Modern Standby (s2idle)'
    if mode == 'deep':
        return 'Deep sleep (S3)'
    return mode


def _sleep_mode_info_copy(sleep_modes: dict, positive_color: str = '#6ee09c') -> tuple[str, str]:
    active = sleep_modes.get('active', '')
    color = GLib.markup_escape_text(positive_color)

    def _hi(text: str) -> str:
        return f'<b><i><span foreground="{color}">{GLib.markup_escape_text(text)}</span></i></b>'

    if sleep_modes.get('can_switch'):
        active_text = GLib.markup_escape_text(_sleep_mode_label(active))
        active_line = f'Currently active: {active_text}.\n\n' if active else ''
        return (
            'Sleep modes',
            active_line
            + 'Modern Standby (s2idle) wakes almost instantly like a phone, but uses slightly more battery while suspended.\n\n'
            + 'Deep sleep (S3) powers down more hardware for lower overnight drain with a slightly slower wake. '
            + f"{_hi('Try Deep sleep for long standby, or choose Hibernate for zero battery drain.')}",
        )
    if active == 's2idle':
        return (
            'Modern Standby (s2idle)',
            'This laptop firmware supports Modern Standby (s2idle) only, not legacy S3 deep sleep.\n\n'
            'It wakes almost instantly for short breaks, while keeping components in a low-power idle state. '
            f"For overnight or travel, {_hi('choose Hibernate')} so your session saves to disk and uses zero battery.",
        )
    if active == 'deep':
        return (
            'Deep sleep (S3)',
            'This device uses hardware Deep sleep (S3), powering down most components while keeping RAM alive '
            'for very low overnight battery drain and a slightly slower wake. '
            f"{_hi('Choose Hibernate')} for zero battery drain over long stretches.",
        )
    safe_active = GLib.markup_escape_text(active)
    return (
        'Sleep mode',
        f'Your firmware reports "{safe_active}" as the active sleep mode.',
    )


def _build_sleep_section(app, box: Gtk.Box, data: dict, is_laptop: bool) -> None:
    sleep_modes = data.get('sleep_modes', {})
    can_hibernate = bool(data.get('can_hibernate'))
    policy = data.get('power_policy', {})
    usb_wakeups = int(data.get('usb_wakeup_enabled', 0))
    positive_color = getattr(app, 'power_positive_ink', '#6ee09c')

    card = app.section(box, 'Sleep & hibernation')

    if sleep_modes.get('can_switch'):
        mode_keys = ['auto', 's2idle', 'deep']
        mode_labels = ['System default', 'Modern Standby (s2idle)', 'Deep sleep (S3)']
        configured = sleep_modes.get('configured', 'auto')
        controls = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        controls.append(
            app.dropdown(
                mode_labels,
                mode_keys.index(configured) if configured in mode_keys else 0,
                lambda index: app.change(lambda: app.backend.sleep_mode_change(mode_keys[index])),
            )
        )
        info_title, info_body = _sleep_mode_info_copy(sleep_modes, positive_color)
        controls.append(_info_button(app, info_title, info_body))
        app.row(card, 'Sleep mode', '', controls)
    elif sleep_modes.get('active'):
        active_now = sleep_modes['active']
        right = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        right.append(Gtk.Label(label=_sleep_mode_label(active_now), xalign=1, css_classes=['power-row-value']))
        info_title, info_body = _sleep_mode_info_copy(sleep_modes, positive_color)
        right.append(_info_button(app, info_title, info_body))
        app.row(card, 'Sleep mode', '', right)

    if can_hibernate:
        delay = int(policy.get('hibernate_delay_min', 45))
        delays = sorted(set(HIBERNATE_DELAYS + [delay]))
        delay_labels = [f'{m} minutes' for m in delays]
        if is_laptop:
            app.row(
                card,
                'Hibernate after suspend',
                'Saves RAM to disk and powers off after spending this long suspended.',
                app.dropdown(
                    delay_labels,
                    delays.index(delay),
                    lambda index: app.change(
                        lambda: app.backend.hibernate_delay_change(delays[index]),
                        refresh=False,
                    ),
                ),
            )
        app.row(
            card,
            'Hibernation',
            'Ready · saves your session to disk for zero battery drain.',
            app.button('Disable…', lambda: app.change(lambda: app.backend.hibernate_setup(False))),
        )
    else:
        app.row(
            card,
            'Hibernation',
            'Creates a swapfile sized to RAM and configures Btrfs/Limine or ext4/GRUB resume.',
            app.button(
                'Set up…',
                lambda: app.change(
                    lambda: app.backend.hibernate_setup(True, int(policy.get('hibernate_delay_min', 45)))
                ),
            ),
        )

    if is_laptop and usb_wakeups > 0:
        app.row(
            card,
            'Block USB sleep wakeups',
            'Stops USB ports and wireless dongles from waking your laptop while asleep, which prevents accidental wakeups. Power button and lid still wake it.',
            app.button('Enable…', lambda: app.change(app.backend.usb_wakeup_hygiene)),
        )

    if is_laptop:
        app.row(
            card,
            'Keep awake with the lid closed',
            'While Keep awake is on in the bar, closing the lid keeps downloads and agents running and turns off the built-in display. External displays stay on.',
            app.toggle(
                bool(data.get('keep_awake_lid', False)),
                lambda active: app.change(
                    lambda: app.backend.shell_change(keep_awake_lid=active),
                    refresh=False,
                ),
            ),
            aliases='lid closed shut suspend keep awake downloads agents background work',
        )


def _build_idle_rows(app, card, idle_values: dict, can_hibernate: bool, delay_min: int, on_change) -> None:
    sleep_label = 'Suspend, then hibernate' if can_hibernate else 'Suspend'
    sleep_detail = (
        f'Hibernates after {delay_min} minutes suspended. Selecting this replaces direct hibernation.'
        if can_hibernate
        else 'Suspends the device after inactivity.'
    )
    for key, label in (
        ('screensaver', 'Ambient screen'),
        ('lock', 'Lock screen'),
        ('screen', 'Turn off displays'),
        ('sleep', sleep_label),
        ('hibernate', 'Hibernate directly'),
    ):
        current = idle_values.get(key, 0)
        options = sorted(set(IDLE_INTERVALS + [current]))
        labels = ['Never' if value == 0 else f'{value // 60} minute' + ('' if value == 60 else 's') for value in options]
        detail = {
            'sleep': sleep_detail,
            'hibernate': 'Save the session and power off. Selecting this replaces suspend.',
            'screensaver': 'Dismissed when you return. The lock screen follows its own timer.',
        }.get(key, '')
        control = app.dropdown(
            labels,
            options.index(current),
            lambda index, k=key, values=options: on_change(k, values[index]),
        )
        if key == 'hibernate' and not can_hibernate:
            control.set_sensitive(False)
            detail = 'Set up hibernation above to use direct hibernation.'
        aliases = 'screensaver screen saver idle timeout timer' if key == 'screensaver' else ''
        app.row(card, label, detail, control, aliases=aliases)


def build_power(app, box: Gtk.Box, data: dict) -> None:
    is_laptop = bool(data.get('batteries'))
    charging = data.get('charging')
    telemetry_by_name = {item['name']: item for item in data.get('battery_telemetry', [])}

    if data['batteries']:
        for item in data['batteries']:
            telemetry = telemetry_by_name.get(item['name'])
            _build_battery_card(app, box, item, telemetry, charging)

    _build_charging_section(app, box, charging)
    _build_power_mode_section(app, box, data, is_laptop)
    _build_efficiency_section(app, box, data, is_laptop)
    _build_thermal_section(app, box, data)
    _build_sleep_section(app, box, data, is_laptop)

    can_hibernate = bool(data.get('can_hibernate', False))
    policy = data.get('power_policy', {})
    delay_min = int(policy.get('hibernate_delay_min', 45))

    if is_laptop:
        bat_idle_card = app.section(box, 'When inactive (On battery)')
        _build_idle_rows(
            app,
            bat_idle_card,
            policy.get('battery_idle', {}),
            can_hibernate,
            delay_min,
            lambda k, v: app.change(lambda: app.backend.battery_idle_change(k, v), refresh=(k in {'sleep', 'hibernate', 'screensaver'})),
        )
        ac_idle_card = app.section(box, 'When inactive (Plugged in)')
        _build_idle_rows(
            app,
            ac_idle_card,
            data['idle'],
            can_hibernate,
            delay_min,
            lambda k, v: app.change(lambda: app.backend.preferences.idle_change(k, v), refresh=(k in {'sleep', 'hibernate', 'screensaver'})),
        )
    else:
        idle_card = app.section(box, 'When inactive')
        _build_idle_rows(
            app,
            idle_card,
            data['idle'],
            can_hibernate,
            delay_min,
            lambda k, v: app.change(lambda: app.backend.preferences.idle_change(k, v), refresh=(k in {'sleep', 'hibernate', 'screensaver'})),
        )
