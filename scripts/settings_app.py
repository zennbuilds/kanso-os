#!/usr/bin/env python3
"""Kanso OS Settings: native controls for the Hyprland desktop."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
from gi.repository import Gdk, Gio, GLib, Gtk, Pango

from settings_backend import AMBIENT_STYLES, Backend, REPO, SettingsError, atomic_write, xkb_layouts
import kanso_paths
from gtk_menu import load_palette
from shell_motion import bind_transition, transition_duration
from bluetooth_pairing import BluetoothAgent

def _hex_rgb(color: str) -> tuple[int, int, int]:
    cleaned = str(color).lstrip('#')
    if len(cleaned) != 6:
        return (128, 128, 128)
    try:
        return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))
    except ValueError:
        return (128, 128, 128)


def _mix_hex(a: str, b: str, t: float) -> str:
    ra, ga, ba = _hex_rgb(a)
    rb, gb, bb = _hex_rgb(b)
    r = max(0, min(255, round(ra + (rb - ra) * t)))
    g = max(0, min(255, round(ga + (gb - ga) * t)))
    bl = max(0, min(255, round(ba + (bb - ba) * t)))
    return f'#{r:02x}{g:02x}{bl:02x}'


def _luminance(color: str) -> float:
    channels = []
    for v in _hex_rgb(color):
        s = v / 255.0
        channels.append(s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def _contrast_ratio(a: str, b: str) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)))
    return (lb + 0.05) / (la + 0.05)


def _is_light_palette(palette: dict) -> bool:
    return _luminance(palette.get('bg', '#000000')) > _luminance(palette.get('fg', '#ffffff'))


def _contrast_ink(bg_hex: str, preferred: str) -> str:
    if _contrast_ratio(bg_hex, preferred) >= 4.5:
        return preferred
    return '#ffffff' if _contrast_ratio(bg_hex, '#ffffff') >= _contrast_ratio(bg_hex, '#0b111c') else '#0b111c'


def _ensure_contrast(fg_hex: str, bg_hex: str, fallback: str, minimum: float = 4.5) -> str:
    if _contrast_ratio(fg_hex, bg_hex) >= minimum:
        return fg_hex
    for step in range(1, 11):
        candidate = _mix_hex(fg_hex, fallback, step / 10.0)
        if _contrast_ratio(candidate, bg_hex) >= minimum:
            return candidate
    return fallback


from settings_search import matches as search_matches, tokens as search_tokens


PAGES = [
    ('about', 'System', 'computer-symbolic', 'about storage memory processor kernel version distro name desktop name hostname updates upgrade pacman yay'),
    ('applications', 'Default apps', 'application-x-executable-symbolic', 'browser email pdf video music files markdown md text editor archives'),
    ('backup', 'Backup', 'emblem-synchronizing-symbolic', 'backup cloud google drive restore files encryption snapshot resume'),
    ('network', 'Network', 'kanso-wifi-symbolic', 'wifi internet ethernet vpn connections password dns ip address hidden airplane flight radio'),
    ('bluetooth', 'Bluetooth', 'kanso-bluetooth-symbolic', 'wireless pair headphones devices'),
    ('appearance', 'Appearance', 'applications-graphics-symbolic', 'theme wallpaper background dark light colors animation loading startup boot login shell bar transparency transparent translucent opaque opacity blur terminal advanced ambient style aurora clock dvd'),
    ('shell', 'Bar', 'view-grid-symbolic', 'panel shell pill layout contour outline border stroke thickness contrast custom actions modules battery icon percentage percent number font spacing margin night strength icon size transparency opacity blur padding vertical horizontal proportions advanced'),
    ('notifications', 'Notifications', 'kanso-notification-symbolic', 'alerts popups do not disturb duration advanced'),
    ('displays', 'Displays', 'video-display-symbolic', 'monitor resolution scale rotation brightness arrange position layout screen alignment'),
    ('sound', 'Sound', 'kanso-speaker-symbolic', 'volume microphone speakers input output audio mute headphones'),
    ('input', 'Keyboard & mouse', 'input-keyboard-symbolic', 'touchpad typing pointer shortcuts layout scrolling repeat delay speed advanced clipboard history secrets privacy'),
    ('power', 'Power', 'system-shutdown-symbolic', 'battery charging threshold sleep suspend hibernate lock energy performance ambient screen screensaver screen saver idle timeout timer awake keep lid downloads'),
    ('companion', 'Companion', 'face-smile-symbolic', 'personal ai assistant agent mochi openclaw gateway gui soul memory voice kokoro phonon tts personality name reasoning thinking orb avatar'),
    ('speech', 'Voice & Speech', 'kanso-microphone-symbolic', 'voice dictation stt tts speech to text output kokoro phonon whisper local api openai groq elevenlabs google microphone hotkey fn transcribe vibe coding vocabulary endpoint model advanced'),
    ('plugins', 'Plugins', 'kanso-plugins-symbolic', 'core plugins extensions companion agent access cua speech community install enable disable package plugin actions'),
    ('agent_access', 'Agent access', 'preferences-system-privacy-symbolic', 'cua ai agents automation mcp accessibility permissions'),
]

PAGE_GROUPS = (
    ('General', ('about', 'applications', 'backup')),
    ('Connectivity', ('network', 'bluetooth')),
    ('Personalization', ('appearance', 'shell', 'notifications')),
    ('Hardware', ('displays', 'sound', 'input', 'power')),
    ('AI & extensions', ('companion', 'speech', 'plugins', 'agent_access')),
)

LIVE_REFRESH_PAGES = {'network', 'bluetooth', 'sound', 'displays', 'power', 'notifications', 'speech'}

BACKUP_SECTIONS = (
    ('cloud', 'Cloud storage', 'network-server-symbolic', ''),
    ('atomic', 'Atomic backups', 'folder-symbolic', ''),
    ('full', 'Full backup', 'drive-harddisk-symbolic', ''),
    ('recover', 'Recover', 'document-revert-symbolic', ''),
)


class LoadingSpinner(Gtk.DrawingArea):
    """Crisp vector spinning arc indicator, independent of icon themes."""

    def __init__(self, size=16, color_fn=None, spinning=True):
        super().__init__()
        self._size = int(size)
        self._color_fn = color_fn
        self._spinning = False
        self._tick_id = None
        self._start_time = time.monotonic()
        self.set_content_width(self._size)
        self.set_content_height(self._size)
        self.set_halign(Gtk.Align.CENTER)
        self.set_valign(Gtk.Align.CENTER)
        self.set_draw_func(self._draw)
        self.connect('map', self._on_map)
        self.connect('unmap', self._on_unmap)
        if spinning:
            self.start()

    def start(self):
        self._spinning = True
        self._start_time = time.monotonic()
        self._ensure_tick()
        self.queue_draw()

    def stop(self):
        self._spinning = False
        self._remove_tick()
        self.queue_draw()

    def _animations_enabled(self):
        settings = Gtk.Settings.get_default()
        return True if settings is None else bool(settings.get_property('gtk-enable-animations'))

    def _ensure_tick(self):
        if self._spinning and self.get_mapped() and self._tick_id is None and self._animations_enabled():
            self._tick_id = self.add_tick_callback(self._tick)

    def _remove_tick(self):
        if self._tick_id is not None:
            self.remove_tick_callback(self._tick_id)
            self._tick_id = None

    def _on_map(self, *_):
        self._ensure_tick()

    def _on_unmap(self, *_):
        self._remove_tick()

    def _tick(self, _widget, _clock):
        if not self._spinning or not self.get_mapped() or not self._animations_enabled():
            self._tick_id = None
            return False
        self.queue_draw()
        return True

    def _draw(self, _area, ctx, width, height):
        import math
        import cairo
        from desktop_appearance import rgb
        hex_color = self._color_fn() if callable(self._color_fn) else '#cba6f7'
        r, g, b = rgb(hex_color)
        cx, cy = width / 2.0, height / 2.0
        stroke = max(1.8, min(width, height) * 0.13)
        radius = min(width, height) / 2.0 - stroke / 2.0 - 0.5
        if radius <= 1.0:
            return
        ctx.set_line_width(stroke)
        ctx.set_line_cap(cairo.LINE_CAP_ROUND)
        ctx.set_source_rgba(r, g, b, 0.22)
        ctx.arc(cx, cy, radius, 0, 2 * math.pi)
        ctx.stroke()
        elapsed = (time.monotonic() - self._start_time) if (self._spinning and self._animations_enabled()) else 0.0
        angle = (elapsed * 5.2) % (2 * math.pi) - math.pi / 2.0
        ctx.set_source_rgba(r, g, b, 0.96)
        ctx.arc(cx, cy, radius, angle, angle + math.pi * 1.15)
        ctx.stroke()


class DisclosureSection(Gtk.Box):
    """Styled collapsible section header + smoothly revealed child list."""

    def __init__(self, title, meta='', expanded=False, standalone=False, tail=False):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class('disclosure-section')
        if standalone:
            self.add_css_class('disclosure-standalone')
        elif tail:
            self.add_css_class('disclosure-tail')
        self.add_css_class('disclosure-expanded' if expanded else 'disclosure-collapsed')
        self.toggle = Gtk.Button()
        self.toggle.set_focus_on_click(False)
        self.toggle.add_css_class('disclosure-toggle')
        header = Gtk.Box(spacing=16)
        title_label = Gtk.Label(
            label=title,
            xalign=0,
            wrap=True,
            wrap_mode=Pango.WrapMode.WORD_CHAR,
            hexpand=True,
            valign=Gtk.Align.CENTER,
        )
        title_label.add_css_class('disclosure-title')
        header.append(title_label)
        if meta:
            meta_label = Gtk.Label(label=meta, xalign=1, valign=Gtk.Align.CENTER)
            meta_label.set_margin_start(10)
            meta_label.add_css_class('disclosure-meta')
            header.append(meta_label)
        self._arrow = Gtk.Image.new_from_icon_name('go-down-symbolic' if expanded else 'go-next-symbolic')
        self._arrow.set_pixel_size(16)
        self._arrow.set_valign(Gtk.Align.CENTER)
        self._arrow.add_css_class('disclosure-chevron')
        header.append(self._arrow)
        self.toggle.set_child(header)
        self.toggle.connect('clicked', lambda *_: self.set_expanded(not self.get_expanded()))

        self.revealer = Gtk.Revealer(
            transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN,
            transition_duration=transition_duration('content_change'),
            reveal_child=expanded,
        )
        self._motion = bind_transition(self.revealer, 'content_change')
        wrapper = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        wrapper.add_css_class('disclosure-body')
        wrapper.append(Gtk.Separator())
        self.content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        wrapper.append(self.content)
        self.revealer.set_child(wrapper)

        self.append(self.toggle)
        self.append(self.revealer)

    def get_expanded(self):
        return self.revealer.get_reveal_child()

    def set_expanded(self, expanded):
        state = bool(expanded)
        self.revealer.set_reveal_child(state)
        self._arrow.set_from_icon_name('go-down-symbolic' if state else 'go-next-symbolic')
        if state:
            self.remove_css_class('disclosure-collapsed')
            self.add_css_class('disclosure-expanded')
        else:
            self.remove_css_class('disclosure-expanded')
            self.add_css_class('disclosure-collapsed')

    def get_child(self):
        return self.content


class Settings(Gtk.Application):
    def __init__(self, page='about', backend=None, *, backup_only=False):
        app_id = 'org.kanso_os.Backup' if backup_only else 'org.kanso_os.Settings'
        super().__init__(application_id=app_id, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.backup_only = backup_only
        self.backend = backend or Backend()
        self.page = page
        self.executor = ThreadPoolExecutor(max_workers=3, thread_name_prefix='settings')
        self.window = None
        self.generation = 0
        self.busy = 0
        self.debounces = {}
        self.agent = None
        self.display_pending = None
        self.scan_adapter = None
        self.scan_timer = None
        self.css_provider = None
        self.page_rows = {}
        self.group_header_rows = []
        self.page_cache = {}
        self._wallpaper_cache = (None, None)
        self.bar_preferences_monitor = None
        self.bar_outputs_signal = None
        self._state_monitors = []
        self._state_refresh_timer = None
        self._pending_theme_refresh = False
        self._live_refresh_timer = None
        self._auto_refreshing = False
        self._last_refresh_at = 0.0
        self._page_loading_timer = None
        self._widget_loading_counts = {}
        self._open_popovers = set()
        self._popover_closed_at = 0.0
        self.search_entry = None
        self._initial_focus_cleared = False
        self.pending_section = ''

    def do_command_line(self, command_line):
        arguments = command_line.get_arguments()[1:]
        page = self.page
        section = ''
        if '--page' in arguments:
            position = arguments.index('--page') + 1
            if position < len(arguments) and arguments[position] in [item[0] for item in PAGES]:
                page = arguments[position]
        if '--section' in arguments:
            position = arguments.index('--section') + 1
            if position < len(arguments):
                section = arguments[position].strip().casefold()
        if section:
            self.pending_section = section
        if self.window is None:
            self.page = page
        self.activate()
        def navigate():
            if self.busy:
                return GLib.SOURCE_CONTINUE
            if self.page != page:
                self.show_page(page)
            elif self.pending_section:
                self.reveal_section(self.pages.get_visible_child())
            return GLib.SOURCE_REMOVE
        GLib.timeout_add(50, navigate)
        return 0

    def do_activate(self):
        from native_material_client import attach
        palette = load_palette(self.backend.state / 'gtk-apps-theme.json')
        if self.window:
            # A shortcut may reactivate Settings opened before the renderer.
            if palette.get('material') not in {'sea_glass', 'cloud', 'y2k', 'y2k_v2', 'y2k_light', 'y2k_air', 'dot_mono', 'dot_spectrum'}:
                attach(self.window, adaptive_ink=True, prepare=True, follow_session=True, theme=palette.get("theme"))
            from shell_placement import recall
            recall(self.get_application_id())
            self.window.present()
            self._auto_refresh_page(force=True)
            return
        gtk_settings = Gtk.Settings.get_default()
        if gtk_settings is not None:
            gtk_settings.set_property('gtk-hint-font-metrics', True)
            gtk_settings.set_property('gtk-error-bell', False)
        window = Gtk.ApplicationWindow(application=self, title='Backup' if self.backup_only else 'Settings')
        if self.backup_only:
            Gtk.Window.set_default_icon_name('org.kanso_os.Backup')
        window.set_default_size(*((900, 665) if self.backup_only else (1080, 760)))
        window.set_size_request(700 if self.backup_only else 780, 440)
        window.set_overflow(Gtk.Overflow.HIDDEN)
        window.connect('close-request', self.on_close)
        self.window = window
        if palette.get('material') not in {'sea_glass', 'cloud', 'y2k', 'y2k_v2', 'y2k_light', 'y2k_air', 'dot_mono', 'dot_spectrum'}:
            attach(window, adaptive_ink=True, prepare=True, follow_session=True, theme=palette.get("theme"))
        self.apply_style()
        sidebar_group = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)

        titlebar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        titlebar.add_css_class('settings-titlebar')
        titlebar.set_overflow(Gtk.Overflow.HIDDEN)

        sidebar_header = Gtk.WindowHandle()
        sidebar_header.add_css_class('sidebar-header')
        sidebar_header.add_css_class('sidebar-pane')
        sidebar_header.set_size_request(238, -1)
        sidebar_header.set_hexpand(False)
        sidebar_header.set_overflow(Gtk.Overflow.HIDDEN)
        sidebar_header_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        title_label = Gtk.Label(label='Backup' if self.backup_only else 'Settings')
        title_label.add_css_class('header-title')
        sidebar_header_box.append(title_label)
        sidebar_header.set_child(sidebar_header_box)
        sidebar_group.add_widget(sidebar_header)
        titlebar.append(sidebar_header)

        header = Gtk.HeaderBar()
        header.set_hexpand(True)
        header.set_title_widget(Gtk.Box())
        header.set_show_title_buttons(self.backup_only)
        titlebar.append(header)
        window.set_titlebar(titlebar)
        self.reset_button = self.header_button('edit-undo-symbolic', 'Restore page defaults')
        self.reset_button.set_tooltip_text('Restore defaults for this page only')
        self.reset_button.connect('clicked', self.reset_page)
        header.pack_end(self.reset_button)

        layout = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        layout.add_css_class('settings-content')
        layout.set_overflow(Gtk.Overflow.HIDDEN)
        window.set_child(layout)
        sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        sidebar.add_css_class('sidebar')
        sidebar.add_css_class('sidebar-pane')
        sidebar.set_size_request(238, -1)
        sidebar.set_hexpand(False)
        sidebar.set_overflow(Gtk.Overflow.HIDDEN)
        sidebar_group.add_widget(sidebar)
        if not self.backup_only:
            shell, search = self.search_field('Search')
            self.search_entry = search
            search.connect('changed', self.search_pages)
            sidebar.append(shell)
        self.navigation = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.navigation.add_css_class('navigation')
        self.navigation.set_activate_on_single_click(True)
        self.navigation.connect('row-activated', self.activate_navigation)
        try:
            from render_icon_theme import ensure_existing_pack_link
            ensure_existing_pack_link()
        except (ImportError, OSError):
            pass
        Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(str(kanso_paths.shell_icons_dir(repo=REPO)))
        self.navigation_icons = {}
        self.companion_navigation_icon = None
        pages_by_key = {item[0]: item for item in PAGES}
        grouped_keys = set()
        for group_index, (group_name, group_keys) in enumerate(() if self.backup_only else PAGE_GROUPS):
            header_row = Gtk.ListBoxRow()
            header_row.set_selectable(False)
            header_row.set_activatable(False)
            header_row.add_css_class('nav-group-row')
            if group_index == 0:
                header_row.add_css_class('nav-group-first')
            group_label = Gtk.Label(label=group_name.upper(), xalign=0)
            group_label.add_css_class('nav-group-label')
            header_row.set_child(group_label)
            self.navigation.append(header_row)
            member_rows = []
            for key in group_keys:
                if key not in pages_by_key:
                    continue
                grouped_keys.add(key)
                _, label, icon, _aliases = pages_by_key[key]
                row = Gtk.ListBoxRow()
                content = Gtk.Box(spacing=12)
                content.add_css_class('nav-row')
                if key == 'companion':
                    image = self._make_companion_nav_icon()
                    self.companion_navigation_icon = image
                else:
                    image = Gtk.Image.new_from_icon_name(icon)
                    image.set_pixel_size(16)
                self.navigation_icons[key] = image
                content.append(image)
                content.append(Gtk.Label(label=label, xalign=0))
                row.set_child(content)
                self.navigation.append(row)
                self.page_rows[row] = key
                member_rows.append(row)
            self.group_header_rows.append((header_row, member_rows))
        for key, label, icon, _aliases in BACKUP_SECTIONS if self.backup_only else PAGES:
            if key in grouped_keys:
                continue
            row = Gtk.ListBoxRow()
            content = Gtk.Box(spacing=12)
            content.add_css_class('nav-row')
            if key == 'companion':
                image = self._make_companion_nav_icon()
                self.companion_navigation_icon = image
            else:
                image = Gtk.Image.new_from_icon_name(icon)
                image.set_pixel_size(16)
            self.navigation_icons[key] = image
            content.append(image)
            content.append(Gtk.Label(label=label, xalign=0))
            row.set_child(content)
            self.navigation.append(row)
            self.page_rows[row] = key
        self.update_navigation_icons()
        navigation_scroll = Gtk.ScrolledWindow(vexpand=True)
        navigation_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        navigation_scroll.set_overflow(Gtk.Overflow.HIDDEN)
        navigation_scroll.set_child(self.navigation)
        sidebar.append(navigation_scroll)
        layout.append(sidebar)
        main = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        main.add_css_class('settings-main')
        main.set_hexpand(True)
        main.set_overflow(Gtk.Overflow.HIDDEN)
        self._message_timer = None
        self._message_fade_timer = None
        self._message_hovered = False
        self.message = Gtk.Label(xalign=0.5, wrap=True, halign=Gtk.Align.CENTER, valign=Gtk.Align.START)
        self.message.set_margin_top(12)
        self.message.set_margin_start(24)
        self.message.set_margin_end(24)
        self.message.set_max_width_chars(64)
        self.message.add_css_class('message')
        self.message.set_visible(False)
        msg_motion = Gtk.EventControllerMotion()
        msg_motion.connect('enter', self._on_notice_enter)
        msg_motion.connect('leave', self._on_notice_leave)
        self.message.add_controller(msg_motion)
        self.scroller = Gtk.ScrolledWindow(hexpand=True, vexpand=True)
        self.scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scroller.set_overflow(Gtk.Overflow.HIDDEN)
        self.pages = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE,
                               transition_duration=transition_duration('page_change'),
                               hhomogeneous=False, vhomogeneous=False)
        self.pages_motion = bind_transition(self.pages, 'page_change')
        self.pages.set_hexpand(True)
        self.pages.set_vexpand(True)
        self.scroller.set_child(self.pages)
        main_overlay = Gtk.Overlay(hexpand=True, vexpand=True)
        main_overlay.set_child(self.scroller)
        main_overlay.add_overlay(self.message)
        main_overlay.set_measure_overlay(self.message, False)
        main.append(main_overlay)
        layout.append(main)
        self.sync_core_plugin_navigation()

        def _on_window_active(*_):
            if window.is_active():
                if not getattr(self, '_initial_activation_done', False):
                    self._initial_activation_done = True
                    if self.search_entry is not None and self.search_entry.has_focus() and not self.search_entry.get_text():
                        window.set_focus(None)
                else:
                    self._auto_refresh_page()

        window.connect('notify::is-active', _on_window_active)
        key_ctrl = Gtk.EventControllerKey()
        key_ctrl.connect('key-pressed', lambda _c, keyval, _code, state: (
            (self.search_entry.grab_focus(), True)[1]
            if not self.backup_only and (state & Gdk.ModifierType.CONTROL_MASK) and keyval in (Gdk.KEY_f, Gdk.KEY_F)
            else False
        ))
        window.add_controller(key_ctrl)
        self._start_state_monitors()
        self.show_page(self.page)
        # Present after the first page is assembled, with its final CSS and geometry.
        GLib.timeout_add(250, self.present_window)

    def activate_navigation(self, _navigation, row):
        key = self.page_rows.get(row)
        if self.backup_only:
            stack = getattr(self, 'backup_stack', None)
            if stack is not None and key is not None:
                stack.set_visible_child_name(key)
        elif key is not None:
            self.show_page(key)

    def _hidden_core_pages(self) -> set[str]:
        try:
            from core_plugins import hidden_pages
            return hidden_pages(self.backend.preferences.read())
        except Exception:
            return set()

    def sync_core_plugin_navigation(self):
        hidden = self._hidden_core_pages()
        words = getattr(self, 'search_words', [])
        for row, key in self.page_rows.items():
            if words:
                page = next(item for item in PAGES if item[0] == key)
                match = all(word in (' '.join(page)).casefold() for word in words)
                row.set_visible(match and (key not in hidden or key == self.page))
            else:
                row.set_visible(key not in hidden or key == self.page)
        for header_row, member_rows in getattr(self, 'group_header_rows', ()):
            header_row.set_visible(any(member.get_visible() for member in member_rows))

    def _make_companion_nav_icon(self):
        import math
        import cairo

        area = Gtk.DrawingArea(content_width=20, content_height=20)
        area.set_valign(Gtk.Align.CENTER)
        area.set_halign(Gtk.Align.CENTER)

        def draw(_, cr, width, height):
            p = getattr(self, 'palette', None) or load_palette(self.backend.state / 'gtk-apps-theme.json')
            primary = p.get('primary', '#7ea6e0')
            r = int(primary[1:3], 16) / 255.0
            g = int(primary[3:5], 16) / 255.0
            b = int(primary[5:7], 16) / 255.0
            is_air = p.get('material') == 'y2k_air'
            lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
            ink = (0.0, 0.0, 0.0) if is_air else ((0.06, 0.09, 0.13) if lum > 0.4 else (1.0, 1.0, 1.0))

            cr.save()
            cr.translate(width / 2.0, height / 2.0)
            s = min(width, height) / 36.0
            cr.scale(s, s)
            cr.move_to(-14.0, 4.0)
            cr.curve_to(-18.0, -7.0, -9.0, -15.0, 0.0, -14.0)
            cr.curve_to(12.0, -17.0, 19.0, -3.0, 14.0, 7.0)
            cr.curve_to(9.0, 16.0, 4.0, 10.0, 0.0, 12.0)
            cr.curve_to(-7.0, 16.0, -14.0, 12.0, -14.0, 4.0)
            if is_air:
                cr.set_source_rgba(1.0, 1.0, 1.0, 1.0)
                cr.fill_preserve()
                cr.set_source_rgba(1.0, 1.0, 1.0, 0.25)
                cr.set_line_width(1.1)
                cr.stroke()
            else:
                grad = cairo.LinearGradient(-12.0, -14.0, 15.0, 16.0)
                grad.add_color_stop_rgba(0.0, min(1.0, r + 0.2), min(1.0, g + 0.2), min(1.0, b + 0.2), 0.98)
                grad.add_color_stop_rgba(1.0, r, g, b, 0.9)
                cr.set_source(grad)
                cr.fill_preserve()
                cr.set_source_rgba(1.0, 1.0, 1.0, 0.35)
                cr.set_line_width(1.0)
                cr.stroke()
            cr.set_source_rgb(*ink)
            for ex in (-4.2, 5.0):
                cr.arc(ex, -1.0, 2.0, 0.0, math.tau)
                cr.fill()
            cr.set_line_width(1.5)
            cr.set_line_cap(cairo.LINE_CAP_ROUND)
            cr.arc(0.8, 3.0, 2.5, 0.25, math.pi - 0.25)
            cr.stroke()
            cr.restore()

        area.set_draw_func(draw)
        return area

    def present_window(self):
        if not self.window.get_visible():
            self.window.present()
            if not self._initial_focus_cleared:
                self._initial_focus_cleared = True
                if self.search_entry is not None and not self.search_entry.get_text():
                    self.window.set_focus(None)
        return GLib.SOURCE_REMOVE

    def header_button(self, icon, label):
        button = Gtk.Button()
        button.set_valign(Gtk.Align.CENTER)
        content = Gtk.Box(spacing=7, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        image = Gtk.Image.new_from_icon_name(icon)
        image.set_pixel_size(16)
        image.set_valign(Gtk.Align.CENTER)
        text = Gtk.Label(label=label, valign=Gtk.Align.CENTER)
        content.append(image)
        content.append(text)
        button.set_child(content)
        return button

    def search_field(self, placeholder):
        # Use exactly the same drawn search glyph as the existing theme picker.
        from shell_material import make_search_field
        self.palette = load_palette(self.backend.state / 'gtk-apps-theme.json')
        self.search_icons = getattr(self, 'search_icons', [])
        self.on_search_changed = lambda *_: None
        shell, entry = make_search_field(placeholder, self.on_search_changed, clear_icon_name="window-close-symbolic")
        entry.set_width_chars(14)
        entry.set_max_width_chars(20)
        return shell, entry

    def apply_style(self):
        p = load_palette(self.backend.state / 'gtk-apps-theme.json')
        self.palette = p
        self.update_navigation_icons()

        light = _is_light_palette(p)
        material_name = p.get('material', '')
        is_y2k = material_name in {'y2k', 'y2k_v2', 'y2k_light', 'y2k_air'}
        has_y2k_settings = material_name in {'y2k_v2', 'y2k_light', 'y2k_air'}
        is_cloud = material_name == 'cloud'
        is_dot = material_name in {'dot_mono', 'dot_spectrum'}
        has_custom_controls = has_y2k_settings or is_cloud or is_dot
        is_sea_glass = material_name == 'sea_glass'
        is_pill_theme = is_y2k or is_sea_glass or is_cloud or is_dot
        win_r = '20px' if is_dot else ('22px' if (is_y2k or is_cloud) else '0')
        opacity = float(p.get('surface_opacity', 1.0))
        eff_light_opacity = opacity + (1.0 - opacity) * 0.68 if opacity < 1.0 else 1.0
        on_primary = _contrast_ink(p['primary'], p['bg'])

        c_white_primary = _contrast_ratio('#ffffff', p['primary'])
        checked_switch_thumb = '#ffffff'
        if light:
            slider_thumb_ring = (
                p['primary']
                if c_white_primary >= 4.5
                else _ensure_contrast(_mix_hex(p['primary'], p['fg'], 0.35), '#ffffff', p['fg'], 4.5)
            )
            slider_thumb_shadow = '0 1px 4px alpha(#000000, .24)'
        else:
            slider_thumb_ring = 'alpha(#000000, .38)'
            slider_thumb_shadow = '0 1px 4px alpha(#000000, .42), 0 0 0 1px alpha(#ffffff, .12)'

        # Derive parametric canvas & card reference colors for contrast checks across current & future themes
        if is_sea_glass:
            elev = p.get('elevated', p['surface'])
            win_canvas = p['bg'] if light else _mix_hex(p['surface'], elev, 0.25)
            card_fill = p['surface'] if light else _mix_hex(p['surface'], elev, 0.35)
            sidebar_ref = _mix_hex(p['bg'], '#ffffff', 0.24) if light else _mix_hex(win_canvas, '#000000', 0.14)
            sidebar_fade_ref = _mix_hex('#b5dfcf', '#ffffff', 0.20) if light else sidebar_ref
            search_bg_ref = (
                _mix_hex(p['bg'], '#ffffff', 0.45)
                if light
                else _mix_hex(sidebar_ref, p['bg'], 0.44)
            )
        elif is_y2k or is_cloud:
            win_canvas = p['bg']
            card_fill = p['surface']
            search_bg_ref = (
                _mix_hex(p['bg'], '#ffffff', 0.45)
                if light
                else _mix_hex(p['bg'], p['surface'], 0.28)
            )
            sidebar_ref = _mix_hex(p['bg'], '#ffffff', 0.28) if light else _mix_hex(p['bg'], '#000000', 0.14)
            sidebar_fade_ref = sidebar_ref
        elif light:
            surf = p.get('surface', p['bg'])
            elev = p.get('elevated', surf)
            if _luminance(surf) > _luminance(p['bg']) + 0.02:
                win_canvas = _mix_hex(p['bg'], '#ffffff', 0.08)
                card_fill = _mix_hex(surf, '#ffffff', 0.45)
            else:
                win_canvas = _mix_hex(p['bg'], surf, 0.55)
                card_fill = _mix_hex(p['bg'], '#ffffff', 0.85)
            if _luminance(card_fill) - _luminance(win_canvas) < 0.055:
                anchor = elev if _luminance(elev) < _luminance(win_canvas) - 0.03 else _mix_hex(win_canvas, p['fg'], 0.08)
                win_canvas = _mix_hex(win_canvas, anchor, 0.72)
                if _luminance(card_fill) - _luminance(win_canvas) < 0.055:
                    win_canvas = _mix_hex(win_canvas, p['fg'], 0.045)
            search_bg_ref = '#ffffff'
            sidebar_ref = _mix_hex(win_canvas, '#ffffff', 0.14)
            sidebar_fade_ref = sidebar_ref
        else:
            win_canvas = _mix_hex(p['bg'], p['surface'], 0.08)
            card_fill = _mix_hex(p['surface'], p['elevated'], 0.08)
            if _luminance(card_fill) - _luminance(win_canvas) < 0.014:
                card_fill = _mix_hex(card_fill, p.get('elevated', '#ffffff'), 0.30)
            if abs(_luminance(card_fill) - _luminance(win_canvas)) < 0.014:
                card_fill = _mix_hex(card_fill, '#ffffff', 0.06)
            search_bg_ref = p['surface']
            sidebar_ref = _mix_hex(win_canvas, p['surface'], 0.48)
            sidebar_fade_ref = _mix_hex(win_canvas, sidebar_ref, 0.72)

        thumb_min_contrast = 4.5 if light else 3.2
        if c_white_primary >= thumb_min_contrast:
            checked_track_top = p['primary']
            checked_track_grad = (
                "linear-gradient(180deg, alpha(#000000, 0), alpha(#000000, .10))"
                if light
                else "linear-gradient(180deg, alpha(#ffffff, .14), alpha(#000000, .08))"
            )
            if light:
                checked_track_border = _ensure_contrast(_mix_hex(p['primary'], p['fg'], 0.14), '#ffffff', p['fg'], 4.5)
                checked_track_border = _ensure_contrast(checked_track_border, card_fill, p['fg'], 3.0)
            else:
                checked_track_border = (
                    p['primary']
                    if _contrast_ratio(card_fill, p['primary']) >= 2.2
                    else f"alpha({p['fg']}, .45)"
                )
            checked_thumb_border = (
                _ensure_contrast(p['primary'], '#ffffff', p['fg'], 4.5)
                if light
                else 'alpha(#000000, .28)'
            )
            checked_thumb_shadow = f"0 1px 3px alpha(#000000, {'0.24' if light else '0.32'})"
        else:
            track_anchor = p['fg'] if light else p['bg']
            target_top = 4.5 if light else 3.2
            target_bot = 4.8 if light else 3.6
            mix_strength = max(0.14, min(0.44, (thumb_min_contrast - c_white_primary) / max(1.0, thumb_min_contrast - 1.0) * 0.28 + 0.14))
            track_top = _ensure_contrast(_mix_hex(p['primary'], track_anchor, mix_strength * 0.65), '#ffffff', track_anchor, target_top)
            track_bottom = _ensure_contrast(_mix_hex(p['primary'], track_anchor, mix_strength), '#ffffff', track_anchor, target_bot)
            checked_track_top = track_top
            checked_track_grad = f"linear-gradient(180deg, {track_top}, {track_bottom})"
            checked_track_border = _mix_hex(track_bottom, track_anchor, 0.15)
            if light:
                checked_track_border = _ensure_contrast(checked_track_border, '#ffffff', track_anchor, 4.5)
                checked_track_border = _ensure_contrast(checked_track_border, card_fill, track_anchor, 3.0)
            checked_thumb_border = (
                _ensure_contrast(track_bottom, '#ffffff', p['fg'], 4.5)
                if light
                else 'alpha(#000000, .38)'
            )
            checked_thumb_shadow = '0 1px 3px alpha(#000000, .42), 0 0 0 1px alpha(#000000, .10)'

        scale_highlight_color = (
            p['primary']
            if _contrast_ratio(card_fill, p['primary']) >= 2.2
            else _mix_hex(p['primary'], p['fg'] if light else '#ffffff', 0.30)
        )

        muted_canvas_ink = _ensure_contrast(p['fg-muted'], win_canvas, p['fg'], 4.6)
        muted_sidebar_ink = _ensure_contrast(p['fg-muted'], sidebar_ref, p['fg'], 4.8)
        section_title_ink = _ensure_contrast(_mix_hex(p['fg-muted'], p['fg'], 0.48), win_canvas, p['fg'], 5.8)
        muted_card_ink = _ensure_contrast(p['fg-muted'], card_fill, p['fg'], 4.8)
        chevron_ink = _ensure_contrast(_mix_hex(p['fg-muted'], p['fg'], 0.35), card_fill, p['fg'], 5.2)
        placeholder_ink = _ensure_contrast(_mix_hex(p['fg-muted'], p['fg'], 0.22), search_bg_ref, p['fg'], 5.2)
        self.search_icon_ink = placeholder_ink
        for icon in getattr(self, 'search_icons', []):
            icon.queue_draw()
        if getattr(self, 'companion_navigation_icon', None) is not None:
            self.companion_navigation_icon.queue_draw()
        selected_nav_ref = _mix_hex(sidebar_ref, p['primary'], 0.16 if light else 0.20)
        nav_selected_icon = p['fg'] if is_y2k else _ensure_contrast(p['primary'], selected_nav_ref, p['fg'], 3.5)
        accent_icon_ink = _ensure_contrast(p['primary'], card_fill, p['fg'], 3.5)
        active_badge_bg_ref = _mix_hex(card_fill, p['primary'], 0.20)
        active_badge_ink = _ensure_contrast(p['primary'], active_badge_bg_ref, p['fg'], 4.6)

        hairline = f"alpha({p['fg']}, .08)" if light else 'alpha(#ffffff, .09)'
        if is_sea_glass:
            sidebar_divider = 'alpha(#ffffff, .44)' if light else 'alpha(#ffffff, .16)'
            sidebar_bg_css = 'alpha(#ffffff, .24)' if light else 'alpha(#000000, .14)'
            sidebar_grad_css = 'none'
        elif is_y2k:
            sidebar_divider = f"alpha({p['primary']}, .18)" if light else f"alpha({p['primary']}, .20)"
            sidebar_bg_css = 'alpha(#ffffff, .28)' if light else 'alpha(#000000, .14)'
            sidebar_grad_css = 'none'
        elif light:
            sidebar_divider = f"alpha({p['fg']}, .11)"
            sidebar_bg_css = 'alpha(#ffffff, .14)'
            sidebar_grad_css = 'none'
        else:
            sidebar_divider = 'alpha(#ffffff, .12)'
            sidebar_bg_css = f"alpha({sidebar_ref}, {min(0.84, opacity * 0.78):.3f})"
            sidebar_grad_css = 'none'

        ctrl_radius = '999px' if is_pill_theme else '10px'
        seg_outer_r = '999px' if is_pill_theme else '12px'
        seg_inner_r = '999px' if is_pill_theme else '9px'
        avatar_act_r = '999px' if is_pill_theme else '10px'
        entry_r = '12px' if is_pill_theme else '10px'

        if light:
            ctrl_bg_ref = _mix_hex(card_fill, p['surface'], 0.72)
            if _luminance(card_fill) - _luminance(ctrl_bg_ref) < 0.035:
                elev = p.get('elevated', p['surface'])
                if _luminance(card_fill) - _luminance(elev) >= 0.04:
                    ctrl_bg_ref = _mix_hex(card_fill, elev, 0.72)
                else:
                    ctrl_bg_ref = _mix_hex(card_fill, p['fg'], 0.055)
            ctrl_hover_ref = _mix_hex(ctrl_bg_ref, '#ffffff', 0.62)
            ctrl_bg_css = f"alpha({ctrl_bg_ref}, .96)"
            ctrl_hover_css = f"alpha({ctrl_hover_ref}, .98)"
            ctrl_border_css = f"alpha({p['fg']}, .17)"
            ctrl_shadow_css = '0 1px 2px alpha(#000000, .05), inset 0 1px 0 alpha(#ffffff, .82)'
            hdr_btn_bg = 'alpha(#ffffff, .84)'
            hdr_btn_hover = '#ffffff'
            hdr_btn_border = f"alpha({p['fg']}, .14)"
            hdr_btn_shadow = '0 1px 2px alpha(#000000, .06), inset 0 1px 0 alpha(#ffffff, .92)'
            entry_bg = f"alpha({_mix_hex(card_fill, ctrl_bg_ref, 0.70)}, .96)"
            popover_bg = _mix_hex(p['bg'], '#ffffff', 0.86)
            popover_border = f"alpha({p['fg']}, .12)"
            popover_shadow = '0 8px 24px alpha(#000000, .14)'
            shortcut_bg = f"alpha({ctrl_bg_ref}, .92)"
            shortcut_border = f"alpha({p['fg']}, .17)"
            shortcut_shadow = 'inset 0 -1px 0 alpha(#000000, .10)'
            anim_bg = 'alpha(#ffffff, .72)'
            anim_border = f"alpha({p['fg']}, .12)"
            disclosure_body_bg = f"alpha({p['fg']}, .025)"
            seg_track_bg = f"alpha({p['fg']}, .08)"
            seg_track_border = f"alpha({p['fg']}, .12)"
            seg_active_bg = 'alpha(#ffffff, .94)'
            seg_active_grad = 'none'
            seg_active_border = f"alpha({p['fg']}, .15)"
            seg_active_shadow = '0 1px 3px alpha(#000000, .10)'
            seg_active_ink = p['fg']
            seg_hover_bg = f"alpha({p['fg']}, .05)"
            hero_grad = f"linear-gradient(135deg, alpha({p['primary']}, .10), alpha({p['blue']}, .05) 60%, alpha(#ffffff, .25))"
            switch_off_bg = f"alpha({p['fg']}, .28)"
            switch_off_border = f"alpha({p['fg']}, .48)"
            switch_slider_border = _ensure_contrast(_mix_hex(p['fg-muted'], p['fg'], 0.42), '#ffffff', p['fg'], 4.6)
            trough_bg = f"alpha({p['fg']}, .26)"
            trough_shadow = f"inset 0 0 0 1px alpha({p['fg']}, .22), inset 0 1px 2px alpha(#000000, .10)"
            scroll_thumb = f"alpha({p['fg-muted']}, .28)"
            scroll_thumb_hover = f"alpha({p['fg-muted']}, .50)"
            avatar_btn_shadow = '0 3px 10px alpha(#041b38, .10)'
            avatar_btn_hover_shadow = f"0 0 0 2px alpha({p['primary']}, .55), 0 4px 12px alpha(#041b38, .14)"
        else:
            ctrl_bg_css = f"alpha({p['elevated']}, .76)"
            ctrl_hover_css = f"alpha({p['elevated']}, .96)"
            ctrl_border_css = 'alpha(#ffffff, .14)'
            ctrl_shadow_css = 'inset 0 1px 0 alpha(#ffffff, .09)'
            hdr_btn_bg = f"alpha({p['elevated']}, .74)"
            hdr_btn_hover = f"alpha({p['elevated']}, .94)"
            hdr_btn_border = 'alpha(#ffffff, .16)'
            hdr_btn_shadow = 'inset 0 1px 0 alpha(#ffffff, .11), 0 1px 2px alpha(#000000, .20)'
            entry_bg = f"alpha({p['bg']}, .58)"
            popover_bg = _mix_hex(p['surface'], p['elevated'], 0.14)
            popover_border = 'alpha(#ffffff, .14)'
            popover_shadow = '0 8px 24px alpha(#000000, .42)'
            shortcut_bg = f"alpha({p['elevated']}, .85)"
            shortcut_border = f"alpha({p['primary']}, .24)"
            shortcut_shadow = 'inset 0 -1px 0 alpha(#000000, .20)'
            anim_bg = f"alpha({p['bg']}, .32)"
            anim_border = f"alpha({p['primary']}, .22)"
            disclosure_body_bg = 'alpha(#000000, .16)'
            seg_track_bg = 'alpha(#000000, .24)'
            seg_track_border = 'alpha(#ffffff, .10)'
            seg_active_ref = _mix_hex(_mix_hex(p['surface'], p.get('elevated', p['surface']), 0.65), p['primary'], 0.24)
            seg_active_bg = f"alpha({seg_active_ref}, .94)"
            seg_active_grad = 'linear-gradient(180deg, alpha(#ffffff, .12), alpha(#ffffff, 0))'
            seg_active_border = f"alpha({p['primary']}, .56)"
            seg_active_shadow = 'inset 0 1px 0 alpha(#ffffff, .18), 0 1px 3px alpha(#000000, .28)'
            seg_active_ink = _ensure_contrast(p['fg'], seg_active_ref, '#ffffff', 4.6)
            seg_hover_bg = 'alpha(#ffffff, .06)'
            hero_grad = f"linear-gradient(135deg, alpha({p['primary']}, .14), alpha({p['blue']}, .06) 60%, alpha(#ffffff, .04))"
            switch_off_bg = 'alpha(#ffffff, .17)'
            switch_off_border = 'alpha(#ffffff, .28)'
            switch_slider_border = 'alpha(#000000, .30)'
            trough_bg = 'alpha(#ffffff, .20)'
            trough_shadow = 'inset 0 1px 1px alpha(#000000, .22)'
            scroll_thumb = 'alpha(#ffffff, .20)'
            scroll_thumb_hover = 'alpha(#ffffff, .38)'
            avatar_btn_shadow = '0 4px 14px alpha(#000000, .24)'
            avatar_btn_hover_shadow = f"0 0 0 2px alpha({p['primary']}, .55), 0 4px 16px alpha(#000000, .30)"

        positive_base = p.get('green') or ('#15803d' if light else '#6ee09c')
        self.power_positive_ink = _ensure_contrast(positive_base, popover_bg, p['fg'], 5.2)

        if is_sea_glass:
            btn_rim = .72 if light else .16
            btn_top = .72 if light else .10
            btn_inset = .72 if light else .12
            sea_btn_bg = f"alpha({p['surface']}, .9)"
            sea_btn_grad = f"linear-gradient(165deg, alpha(#fff, {btn_top}), alpha({p['primary']}, .14))"
            sea_btn_border = f"alpha(#fff, {btn_rim})"
            sea_btn_shadow = f"inset 0 1px 0 alpha(#fff, {btn_inset}), inset 0 -1px 0 alpha({p['primary']}, .18)"
            avatar_btn_bg, avatar_btn_grad, avatar_btn_border, avatar_btn_rest_shadow = (
                sea_btn_bg, sea_btn_grad, sea_btn_border, sea_btn_shadow
            )
            avatar_btn_disabled_bg = f"alpha({p['surface']}, .62)" if light else f"alpha({p['surface']}, .48)"
            avatar_btn_disabled_grad = f"linear-gradient(165deg, alpha(#fff, {'.16' if light else '.06'}), alpha({p['primary']}, .08))"
            avatar_btn_disabled_border = 'alpha(#ffffff, .42)' if light else 'alpha(#ffffff, .14)'
            avatar_btn_dis_shadow = f"inset 0 1px 0 alpha(#ffffff, {'.24' if light else '.08'})"
            base_dis_ref = _mix_hex(card_fill, p['surface'], 0.5)
            avatar_disabled_bg_ref = _mix_hex(base_dis_ref, '#ffffff', 0.16) if light else base_dis_ref
        elif is_y2k:
            from shell_material import chrome_background
            y2k_btn_grad = chrome_background({**p, 'surface_opacity': 1.}, True)
            avatar_btn_bg = f"alpha({p['surface']}, .84)" if light else f"alpha({p['surface']}, .72)"
            avatar_btn_grad = y2k_btn_grad
            avatar_btn_border = f"alpha({p['primary']}, .32)"
            avatar_btn_disabled_bg = f"alpha({p['surface']}, .62)" if light else f"alpha({p['surface']}, .48)"
            avatar_btn_disabled_grad = f"linear-gradient(180deg, alpha(#ffffff, {'.16' if light else '.07'}), alpha(#ffffff, 0))"
            avatar_btn_disabled_border = f"alpha({p['primary']}, .22)"
            avatar_btn_rest_shadow = f"inset 0 1px 0 alpha(#fff, {'.65' if light else '.24'}), inset 0 -1px 1px alpha(#137ab2, {'.22' if light else '.32'})"
            avatar_btn_dis_shadow = f"inset 0 1px 0 alpha(#ffffff, {'.24' if light else '.08'})"
            base_dis_ref = _mix_hex(card_fill, p['surface'], 0.5)
            avatar_disabled_bg_ref = _mix_hex(base_dis_ref, '#ffffff', 0.16) if light else base_dis_ref
        else:
            avatar_btn_bg = ctrl_bg_css
            avatar_btn_grad = 'none'
            avatar_btn_border = ctrl_border_css
            avatar_btn_disabled_bg = f"alpha({ctrl_bg_ref}, .62)" if light else f"alpha({p['elevated']}, .44)"
            avatar_btn_disabled_grad = 'none'
            avatar_btn_disabled_border = f"alpha({p['fg']}, .13)" if light else 'alpha(#ffffff, .12)'
            avatar_btn_rest_shadow = ctrl_shadow_css
            avatar_btn_dis_shadow = 'none'
            avatar_disabled_bg_ref = ctrl_bg_ref if light else _mix_hex(card_fill, p['elevated'], 0.44)
        avatar_disabled_ink = _ensure_contrast(_mix_hex(p['fg-muted'], p['fg'], 0.18), avatar_disabled_bg_ref, p['fg'], 4.6)

        css = f'''
@define-color accent_bg_color {p['primary']};
@define-color accent_fg_color {on_primary};
@define-color accent_color {p['primary']};
window, window.csd, window.csd:backdrop {{ margin: 0; padding: 0; border-radius: {win_r}; box-shadow: none; }}
window > decoration {{ margin: 0; padding: 0; border: none; box-shadow: none; }}
window {{ --accent-bg-color: {p['primary']}; --accent-fg-color: {on_primary}; --accent-color: {p['primary']}; }}
window, headerbar, headerbar:backdrop {{ background: transparent; color: {p['fg']}; }}
window.native-glass-live, window.native-glass-live headerbar {{ background: transparent; color: white; }}
window.native-glass-live {{ border: none; outline: none; border-radius: 24px; }}
window.native-glass-live .settings-content {{ background: alpha(#101524, 0.96); border-radius: 0 0 24px 24px; }}
window.native-glass-live headerbar {{ background: alpha(#101524, 0.94); border-bottom: none; }}
window.native-glass-live .sidebar, window.native-glass-live .sidebar-header {{ background: alpha(#101524, 0.97); border-right-color: alpha(#fff, 0.14); }}
window.native-glass-live .settings-main {{ background: alpha(#101524, 0.93); }}
window.native-glass-live label {{ color: white; text-shadow: 0 1px 3px alpha(#101524, 0.85); }}
window.native-glass-live .card {{ background: alpha(#101524, 0.94); border-color: alpha(#fff, 0.20); }}
window.native-glass-live button, window.native-glass-live entry, window.native-glass-live dropdown {{ background: alpha(#101524, 0.97); color: white; border-color: alpha(#fff, 0.20); }}
window.native-glass-live .search-shell {{ background: alpha(#101524, 0.98); border-color: alpha(#fff, 0.22); }}
window.native-glass-dark-ink, window.native-glass-dark-ink headerbar {{ color: #17202d; }}
window.native-glass-dark-ink .settings-content {{ background: alpha(#fff, 0.96); }}
window.native-glass-dark-ink headerbar {{ background: alpha(#fff, 0.94); border-bottom: none; }}
window.native-glass-dark-ink .sidebar, window.native-glass-dark-ink .sidebar-header {{ background: alpha(#fff, 0.97); border-right-color: alpha(#101524, 0.14); }}
window.native-glass-dark-ink .settings-main {{ background: alpha(#fff, 0.93); }}
window.native-glass-dark-ink label {{ color: #17202d; text-shadow: 0 1px 2px alpha(#fff, 0.55); }}
window.native-glass-dark-ink .card {{ background: alpha(#fff, 0.94); border-color: alpha(#101524, 0.20); }}
window.native-glass-dark-ink button, window.native-glass-dark-ink entry, window.native-glass-dark-ink dropdown {{ background: alpha(#fff, 0.97); color: #17202d; border-color: alpha(#101524, 0.20); }}
window.native-glass-dark-ink .search-shell {{ background: alpha(#fff, 0.98); border-color: alpha(#101524, 0.22); }}
.settings-titlebar, .settings-titlebar:backdrop {{ background: transparent; background-image: none; border: none; box-shadow: none; padding: 0; margin: 0; border-radius: {win_r} {win_r} 0 0; }}
headerbar, headerbar:backdrop, headerbar.titlebar, headerbar.titlebar:backdrop {{ padding: 6px 14px; min-height: 42px; background: transparent; background-image: none; border: none; border-bottom: none; box-shadow: none; border-radius: 0 {win_r} 0 0; }}
.header-title, .sidebar-header .header-title {{ font-size: 14.5px; font-weight: 700; letter-spacing: 0.1px; color: {p['fg']}; filter: none; }}
.settings-content {{ background: transparent; border: none; border-top: none; box-shadow: none; border-radius: 0 0 {win_r} {win_r}; }}
.sidebar-pane {{ background-color: {sidebar_bg_css}; background-image: {sidebar_grad_css}; border-width: 0 1px 0 0; border-style: solid; border-color: {sidebar_divider}; box-shadow: none; }}
.sidebar-header, .sidebar-header:backdrop {{ border-radius: {win_r} 0 0 0; padding: 6px 14px; min-height: 42px; }}
.sidebar {{ padding: 18px 0 18px 14px; border-radius: 0 0 0 {win_r}; }}
.sidebar .search-shell {{ margin-right: 14px; }}
.settings-main {{ background: transparent; border-radius: 0 0 {win_r} 0; }}
.navigation {{ background: transparent; padding-right: 14px; }}
.navigation row {{ border-radius: 12px; border: 1px solid transparent; margin: 2px 0; }}
.navigation row:hover:not(:selected) {{ background: {f"alpha({p['fg']}, .05)" if light else 'alpha(#ffffff, .05)'}; }}
.navigation row:selected {{ background: {f"alpha({p['primary']}, .16)" if light else f"alpha({p['primary']}, .20)"}; border-color: alpha({p['primary']}, .28); color: {p['fg']}; }}
.nav-row {{ padding: 7px 12px; }}
.nav-row image {{ color: {muted_sidebar_ink}; }}
.nav-row label {{ color: {p['fg']}; }}
.navigation row:selected .nav-row image {{ color: {nav_selected_icon}; }}
.navigation row:selected .nav-row label {{ font-weight: 600; color: {p['fg']}; }}
.page {{ padding: 8px 32px 28px; }}
.page-title {{ font-size: 27px; font-style: normal; font-weight: 700; letter-spacing: -0.35px; color: {p['fg']}; margin-bottom: 4px; }}
.page-subtitle, .detail {{ color: {muted_card_ink}; font-size: 13px; line-height: 1.42; }}
.agent-page .detail {{ color: {p['fg']}; font-size: 14px; }}
.agent-status {{ background: alpha({p['primary']}, .12); border-radius: 12px; }}
.card > .agent-status:not(:last-child),
.agent-status.connected-header {{ border-bottom-left-radius: 0; border-bottom-right-radius: 0; }}
.agent-status .row-name {{ font-size: 18px; font-weight: 750; }}
.connection-code {{ color: {p['fg']}; background: alpha({p['elevated']}, .55); font-family: monospace; padding: 16px; border-radius: 8px; }}
.section-title {{ font-size: 15px; font-weight: 700; letter-spacing: 0.05px; color: {section_title_ink}; margin: 12px 0 2px 6px; }}
.setting-row {{ padding: 9px 18px; min-height: 28px; }}
popover contents {{ background: {popover_bg}; color: {p['fg']}; border: 1px solid {popover_border}; border-radius: 12px; padding: 5px; box-shadow: {popover_shadow}; }}
popover listview, popover scrolledwindow {{ background: transparent; color: {p['fg']}; }}
popover row, popover modelbutton {{ color: {p['fg']}; padding: 8px 10px; border-radius: 8px; }}
popover row:selected, popover row:hover, popover modelbutton:hover {{ background: alpha({p['primary']}, .20); color: {p['fg']}; }}
popover label {{ color: {p['fg']}; }}
.setting-row.connected {{ background: alpha({p['primary']}, .10); border-left: 3px solid alpha({p['primary']}, .70); }}
.setting-row.paired {{ background: alpha({p['primary']}, .05); }}
.search-shell {{ border-radius: 999px; padding: 3px 12px; }}
.search-shell:focus-within {{ border-color: alpha({p['primary']}, .65); box-shadow: 0 0 0 2px alpha({p['primary']}, .14); }}
entry.search-input, entry.search-input > text, entry.search-input:focus-within, entry.search-input > text:focus {{ background: transparent; border: none; box-shadow: none; outline-style: none; outline-width: 0; padding: 4px 0; color: {p['fg']}; }}
.row-name {{ font-size: 14px; font-weight: 600; line-height: 1.3; color: {p['fg']}; }}
button, entry, dropdown {{ color: {p['fg']}; }}
button:disabled, entry:disabled, dropdown:disabled, scale:disabled, switch:disabled {{ opacity: 0.45; }}
.settings-content scrolledwindow .card button, .settings-content scrolledwindow .shortcut {{ transition: none; }}
.settings-content scrolledwindow .card label {{ text-shadow: none; }}
.message {{
    padding: 10px 18px;
    border-radius: 14px;
    background-color: alpha({p['elevated']}, .88);
    border: 1px solid alpha({p['primary']}, .28);
    box-shadow: 0 8px 24px alpha(#000000, {'0.14' if light else '0.32'});
    color: {p['fg']};
}}
.message.error {{
    background-color: alpha({p['red']}, .22);
    border-color: alpha({p['red']}, .48);
}}
.empty-title {{ font-size: 19px; font-weight: 700; margin-top: 30px; }}
.theme-swatch {{ min-width: 32px; min-height: 28px; border-radius: 6px; }}
.bar-action-editor headerbar {{ background: {popover_bg}; border-bottom: 1px solid {popover_border}; }}
.bar-action-editor headerbar label {{ color: {p['fg']}; font-weight: 700; }}
.bar-action-editor button {{
    background: alpha({p['fg']}, .075); background-image: none;
    color: {p['fg']}; border: 1px solid alpha({p['fg']}, .17);
    border-radius: 9px; box-shadow: none;
}}
.bar-action-editor button:hover {{ background: alpha({p['primary']}, .15); }}
.bar-action-editor button.suggested-action {{
    background: {p['primary']}; color: {on_primary}; border-color: transparent;
}}
.bar-action-editor button.suggested-action label {{ color: {on_primary}; }}
.bar-action-editor button.suggested-action:hover {{ background: shade({p['primary']}, 1.10); }}
.bar-action-editor entry {{
    background: {p['surface']}; color: {p['fg']}; border-color: alpha({p['fg']}, .17);
}}
.bar-action-list {{ background: transparent; color: {p['fg']}; }}
.bar-action-list > row {{ background: alpha({p['elevated']}, .44); border-radius: 10px; margin-bottom: 5px; padding: 3px 8px; }}
.bar-action-list > row label, .bar-action-list > row image {{ color: {p['fg']}; }}
.bar-action-list > row .bar-action-grip, .bar-action-list > row label.dim-label {{ color: {p['fg-muted']}; }}
.bar-action-list > row.dnd-drop, .bar-action-editor button.bar-action-area.dnd-drop {{ box-shadow: inset 0 0 0 2px {p['primary']}; }}
.bar-action-list button.flat, .bar-action-list menubutton > button {{
    background: transparent; border-color: transparent; box-shadow: none;
    min-width: 24px; min-height: 24px; padding: 4px 6px;
}}
.bar-action-list button.flat:hover, .bar-action-list menubutton > button:hover {{
    background: alpha({p['primary']}, .15);
}}
.bar-action-editor button.bar-action-area:checked {{
    background: alpha({p['primary']}, .26); border-color: alpha({p['primary']}, .60);
    box-shadow: none; font-weight: 700;
}}
.bar-action-editor .error {{ color: {p['red']}; }}
.dialog-actions {{ padding: 0 24px 20px; }}
.dialog-actions button,
.backup-dialog .dialog-actions button {{
    background-color: alpha({p['fg']}, .09); background-image: none; color: {p['fg']};
    border: 1px solid alpha({p['fg']}, .23);
    border-radius: 999px; padding: 5px 16px; box-shadow: none;
}}
.dialog-actions button:hover,
.backup-dialog .dialog-actions button:hover {{ background-color: alpha({p['fg']}, .16); background-image: none; }}
.dialog-actions button.suggested-action,
.backup-dialog .dialog-actions button.suggested-action {{
    background-color: {p['primary']}; background-image: none; color: {on_primary}; border-color: transparent;
}}
.dialog-actions button.suggested-action:hover,
.backup-dialog .dialog-actions button.suggested-action:hover {{ background-color: shade({p['primary']}, 1.10); background-image: none; }}
.dialog-actions button.suggested-action label,
.backup-dialog .dialog-actions button.suggested-action label {{ color: {on_primary}; text-shadow: none; }}
window.dialog entry, dialog entry {{
    background-color: {p['surface']}; background-image: none; color: {p['fg']};
    border: 1px solid alpha({p['fg']}, .20); border-radius: 10px; box-shadow: none;
}}
window.dialog entry:focus-within, dialog entry:focus-within {{
    border-color: {p['primary']}; outline: 2px solid alpha({p['primary']}, .28);
}}
.animation-options {{ padding: 14px 18px 16px; }}
.charge-summary {{ padding: 20px 22px; }}
.charge-range {{ color: {p['primary']}; }}
.charge-value {{ font-size: 36px; font-weight: 700; }}
.battery-summary {{ padding: 18px 22px; }}
.battery-percent {{ font-size: 34px; font-weight: 700; letter-spacing: -0.6px; color: {p['fg']}; font-feature-settings: "tnum"; }}
.battery-status {{ font-size: 13px; color: {muted_card_ink}; }}
.battery-glyph {{ color: {p['primary']}; }}
.battery-glyph.battery-low {{ color: {p.get('yellow', p['primary'])}; }}
.battery-glyph.battery-critical {{ color: {p.get('red', p['primary'])}; }}
.battery-specs {{ border-left: 1px solid alpha({p['fg']}, .12); padding-left: 20px; min-width: 276px; }}
.battery-spec-key {{ font-size: 12px; color: {muted_card_ink}; }}
.battery-spec-val {{ font-size: 13px; font-weight: 600; color: {p['fg']}; font-feature-settings: "tnum"; }}
.power-row-value {{ font-size: 13px; font-weight: 500; color: {p['fg']}; }}
'''
        if self.css_provider:
            Gtk.StyleContext.remove_provider_for_display(Gdk.Display.get_default(), self.css_provider)
        from surface_effects import css as surface_css
        css += surface_css(p, '.settings-content, headerbar', blur_surfaces='window, window.csd')

        if is_cloud:
            from cloud_style import settings_css
            css += settings_css(p)
        elif is_sea_glass or is_y2k:
            if is_sea_glass:
                from sea_glass import css as sea_css
                css += sea_css(
                    p,
                    'window, window.csd, window.csd:backdrop',
                    '.card',
                    'headerbar button:not(.toggle), .card button',
                    outer_radius='0',
                    outer_border=False,
                )
            else:
                from shell_material import css as material
                css += material(p, 'window, window.csd, window.csd:backdrop', '.card', 'headerbar button:not(.toggle), .card button')
            sea_search_css = '' if is_y2k else f'''
.search-shell {{
    background-color: {'alpha(#ffffff, .68)' if light else f"alpha({p['bg']}, .44)"};
    border: 1px solid {f"alpha({p['fg']}, .16)" if light else 'alpha(#ffffff, .20)'};
    box-shadow: inset 0 1px 2px alpha(#000000, {'0.06' if light else '0.18'});
}}
'''
            sea_card_css = ''
            sea_button_css = '' if is_y2k else f'''
.card button:not(.disclosure-toggle):not(.animation-choice):not(.shortcut):not(.avatar-button):not(.avatar-action-btn):not(.power-info-btn),
.card dropdown > button {{
    border-radius: {ctrl_radius};
}}
'''
            material_entry_border = f"alpha({p['primary']}, .24)" if is_y2k else ('alpha(#ffffff, .52)' if light else 'alpha(#ffffff, .16)')
            material_entry_css = f'''
.card entry, entry:not(.search-input) {{
    border-radius: {entry_r};
    background-image: none;
    background-color: alpha({p['bg']}, {'0.72' if light else '0.58'});
    border: 1px solid {material_entry_border};
    color: {p['fg']};
}}
'''
            y2k_window_fix = '' if not is_y2k else f'''
window, window.csd, window.csd:backdrop {{
    border-radius: 22px;
    box-shadow: {"inset 0 1px 1px alpha(#ffffff, .92)" if light else f"inset 0 1px 1px alpha(#ffffff, .58), inset 0 -1px 1px alpha({p['primary']}, .16)"};
}}
'''
            corner_r = '22px' if is_y2k else '0'
            css += f'''
headerbar, headerbar:backdrop, headerbar.titlebar, headerbar.titlebar:backdrop {{ background: transparent; background-image: none; border: none; border-bottom: none; border-radius: 0 {corner_r} 0 0; box-shadow: none; }}
.settings-content {{ background: transparent; background-image: none; border: none; border-top: none; border-radius: 0 0 {corner_r} {corner_r}; box-shadow: none; }}
.sidebar-pane {{ border-radius: {corner_r} 0 0 {corner_r}; }}
.sidebar-header, .sidebar-header:backdrop {{ border-radius: {corner_r} 0 0 0; }}
.sidebar {{ border-radius: 0 0 0 {corner_r}; }}
.settings-main {{ background: transparent; border-radius: 0 0 {corner_r} 0; }}
{y2k_window_fix}
{sea_search_css}
{sea_card_css}
{sea_button_css}
{material_entry_css}
'''
        else:
            # Standard and future/Flex themes: unified translucent window canvas + elevated cards & crisp controls
            if light:
                win_bg_css = f"alpha({win_canvas}, {eff_light_opacity:.3f})"
                win_grad_css = f"linear-gradient(180deg, alpha(#ffffff, {0.26 * eff_light_opacity:.3f}) 0%, alpha(#ffffff, 0) 96px)"
                win_border_css = f"alpha({p['fg']}, .13)"
                win_shadow_css = 'inset 0 1px 0 alpha(#ffffff, .90)'
                card_bg_css = f"alpha({card_fill}, .96)"
                card_grad_css = 'linear-gradient(180deg, alpha(#ffffff, .34), alpha(#ffffff, 0) 48px)'
                elev = p.get('elevated', _mix_hex(win_canvas, p['fg'], 0.14))
                card_border_css = f"alpha({_mix_hex(elev, p['fg'], 0.28)}, .62)"
                card_shadow_css = '0 1px 3px alpha(#000000, .06), 0 4px 12px alpha(#000000, .04), inset 0 1px 0 alpha(#ffffff, .94)'
                search_bg = 'alpha(#ffffff, .88)'
                search_border = f"alpha({p['fg']}, .15)"
            else:
                win_bg_css = f"alpha({win_canvas}, {opacity:.3f})"
                win_grad_css = f"linear-gradient(180deg, alpha(#ffffff, {0.095 * opacity:.3f}) 0%, alpha(#ffffff, {0.025 * opacity:.3f}) 28px, alpha(#ffffff, 0) 96px)"
                win_border_css = 'alpha(#ffffff, .12)'
                win_shadow_css = 'inset 0 1px 0 alpha(#ffffff, .12)'
                card_bg_css = f"alpha({card_fill}, {max(0.76, min(0.92, opacity + 0.04)):.3f})"
                card_grad_css = 'linear-gradient(180deg, alpha(#ffffff, .065), alpha(#ffffff, 0) 52%)'
                card_border_css = 'alpha(#ffffff, .13)'
                card_shadow_css = 'inset 0 1px 0 alpha(#ffffff, .11), 0 2px 12px alpha(#000000, .24)'
                search_bg = f"alpha({p['surface']}, .78)"
                search_border = 'alpha(#ffffff, .13)'

            css += f'''
window, window.csd, window.csd:backdrop {{
    background-color: {win_bg_css};
    background-image: {win_grad_css};
    border-radius: 0;
    border: none;
    box-shadow: {win_shadow_css};
}}
headerbar, headerbar:backdrop, headerbar.titlebar, headerbar.titlebar:backdrop {{
    background: transparent;
    background-image: none;
    border: none;
    border-bottom: none;
    border-radius: 0;
    box-shadow: none;
}}
.settings-content {{
    background: transparent;
    background-image: none;
    border: none;
    border-top: none;
    border-radius: 0;
    box-shadow: none;
}}
.sidebar {{
    border-radius: 0;
}}
.settings-main {{ background: transparent; border-radius: 0; }}
.card {{
    background-color: {card_bg_css};
    background-image: {card_grad_css};
    border: 1px solid {card_border_css};
    border-radius: 16px;
    box-shadow: {card_shadow_css};
}}
headerbar button:not(.toggle) {{
    background-color: {hdr_btn_bg};
    background-image: none;
    border: 1px solid {hdr_btn_border};
    border-radius: {ctrl_radius};
    box-shadow: {hdr_btn_shadow};
    color: {p['fg']};
}}
headerbar button:not(.toggle):hover {{
    background-color: {hdr_btn_hover};
    border-color: alpha({p['primary']}, .45);
}}
button, .card dropdown > button {{
    background-color: {ctrl_bg_css};
    background-image: none;
    border: 1px solid {ctrl_border_css};
    border-radius: {ctrl_radius};
    box-shadow: {ctrl_shadow_css};
    color: {p['fg']};
    padding: 7px 13px;
}}
button:hover, .card dropdown > button:hover {{
    background-color: {ctrl_hover_css};
    border-color: alpha({p['primary']}, .45);
}}
.search-shell {{
    background-color: {search_bg};
    border: 1px solid {search_border};
}}
entry, searchentry {{
    background-color: {entry_bg};
    border: 1px solid {ctrl_border_css};
    border-radius: {entry_r};
}}
.icon-tint-swatch {{
    min-width: 28px;
    min-height: 28px;
    padding: 2px;
    border-radius: 999px;
    background: transparent;
    border: 1px solid transparent;
}}
.icon-tint-swatch.selected {{
    outline: 2px solid {p['primary']};
    outline-offset: 2px;
}}
'''

        if material_name in {"y2k_v2", "y2k_light", "y2k_air"}:
            from y2k_style import settings_css
            css += settings_css(p)
        elif is_dot:
            from dot_style import settings_css as dot_settings_css
            css += dot_settings_css(p)
        from shell_typography import css as typography_css
        css += typography_css(p)

        card_outer_r = {'cloud': '18px', 'y2k': '13px', 'dot_mono': '16px', 'dot_spectrum': '16px'}.get(
            material_name, '17px' if has_custom_controls else '15px'
        )
        switch_css = '' if has_custom_controls else f'''
switch {{
    min-width: 40px;
    min-height: 20px;
    padding: 2px;
    border-radius: 999px;
    background-color: {switch_off_bg};
    background-image: none;
    border: none;
    box-shadow: inset 0 0 0 1px {switch_off_border}, inset 0 1px 2px alpha(#000000, {'0.08' if light else '0.22'});
    transition: background-color 180ms ease, background-image 180ms ease, box-shadow 180ms ease;
}}
switch:checked {{
    background-color: {checked_track_top};
    background-image: {checked_track_grad};
    border: none;
    box-shadow: inset 0 0 0 1px {checked_track_border};
}}
switch > image {{
    color: transparent;
    opacity: 0;
    min-width: 0;
    min-height: 0;
}}
switch > slider, switch slider {{
    min-width: 20px;
    min-height: 20px;
    margin: 0;
    padding: 0;
    border-radius: 999px;
    background-color: #ffffff;
    background-image: none;
    border: none;
    box-shadow: {'0 1px 3px alpha(#000000, .28), 0 0 0 1px alpha(#000000, .10)' if light else '0 1px 2px alpha(#000000, .26)'};
    transition: all 180ms cubic-bezier(0.25, 0.46, 0.45, 0.94);
}}
switch:checked > slider, switch:checked slider {{
    margin: 0;
    padding: 0;
    border: none;
    background-color: {checked_switch_thumb};
    box-shadow: {'0 1px 3px alpha(#000000, .28), 0 0 0 1px alpha(#000000, .12)' if light else '0 1px 2px alpha(#000000, .24)'};
}}
scale trough, scale > trough {{
    min-height: 6px;
    padding: 0;
    border-radius: 999px;
    background-color: {trough_bg};
    background-image: none;
    border: none;
    box-shadow: {trough_shadow};
}}
scale highlight, scale > trough > highlight {{
    min-height: 6px;
    min-width: 0;
    margin: 0;
    border-radius: 999px;
    background-color: {scale_highlight_color};
    background-image: none;
    border: none;
}}
scale slider, scale > trough > slider, scale slider:backdrop, scale > trough > slider:backdrop,
.card scale slider, .card scale > trough > slider, .card scale slider:backdrop, .card scale > trough > slider:backdrop {{
    min-width: 18px;
    min-height: 18px;
    margin: -6px 0;
    padding: 0;
    border-radius: 999px;
    background-color: #ffffff;
    background-image: none;
    border: {'1px solid ' + slider_thumb_ring if light else 'none'};
    box-shadow: {'0 1px 4px alpha(#000000, .24)' if light else '0 1px 3px alpha(#000000, .38)'};
}}
scale slider:hover, scale > trough > slider:hover,
.card scale slider:hover, .card scale > trough > slider:hover {{
    box-shadow: 0 0 0 4px alpha({p['primary']}, .18), 0 1px 4px alpha(#000000, .34);
}}
'''
        css += f'''
.settings-titlebar, .settings-titlebar:backdrop {{
    background: transparent;
    background-image: none;
    border: none;
    box-shadow: none;
    padding: 0;
    margin: 0;
    border-radius: {win_r} {win_r} 0 0;
}}
.sidebar-pane {{
    background-color: {sidebar_bg_css};
    background-image: {sidebar_grad_css};
    border-width: 0 1px 0 0;
    border-style: solid;
    border-color: {sidebar_divider};
    box-shadow: none;
}}
.sidebar-header, .sidebar-header:backdrop {{
    border-radius: {win_r} 0 0 0;
    padding: 6px 14px;
    min-height: 42px;
}}
.sidebar {{
    border-radius: 0 0 0 {win_r};
    padding: 12px 14px 0;
}}
.navigation {{
    padding-bottom: 14px;
}}
.navigation row {{
    padding: 0;
    min-height: 0;
    margin: 1px 0;
}}
.navigation row.nav-group-row,
.navigation row.nav-group-row:hover {{
    background: transparent;
    background-image: none;
    border: none;
    margin: 9px 0 2px;
    padding: 0;
}}
.navigation row.nav-group-row.nav-group-first {{
    margin-top: 2px;
}}
.nav-group-label {{
    font-size: 10.5px;
    font-weight: 700;
    letter-spacing: 0.75px;
    color: {muted_sidebar_ink};
    opacity: 0.78;
    padding: 2px 12px;
}}
.nav-row {{
    padding: 4.5px 12px;
}}
.nav-row image {{
    color: {muted_sidebar_ink};
}}
.page-title {{
    margin-bottom: 4px;
}}
.section-title {{
    font-size: 15px;
    font-weight: 700;
    letter-spacing: 0.05px;
    color: {section_title_ink};
    margin: 12px 0 2px 6px;
}}
.setting-row {{
    padding: 9px 18px;
}}
headerbar, headerbar:backdrop, headerbar.titlebar, headerbar.titlebar:backdrop {{
    padding: 6px 14px;
    min-height: 42px;
    border-radius: 0 {win_r} 0 0;
}}
.settings-content {{
    border-radius: 0 0 {win_r} {win_r};
}}
.settings-main {{
    border-radius: 0 0 {win_r} 0;
}}
window.fullscreen, window.fullscreen .settings-titlebar, window.fullscreen .sidebar-header,
window.fullscreen headerbar, window.fullscreen .settings-content, window.fullscreen .sidebar, window.fullscreen .settings-main {{
    border-radius: 0;
}}
.settings-main scrolledwindow > undershoot.bottom,
.settings-main scrolledwindow > undershoot.top,
.sidebar scrolledwindow > undershoot.bottom,
.sidebar scrolledwindow > undershoot.top {{
    background-color: transparent;
    background-image: none;
    border: none;
    box-shadow: none;
}}
headerbar button:not(.toggle) {{
    margin: 0 3px;
    min-height: 32px;
    padding: 0 14px;
    border-radius: {ctrl_radius};
}}
.page-loading-box {{
    padding: 72px 0;
}}
.page-loading-spinner {{
    min-width: 28px;
    min-height: 28px;
    color: {p['primary']};
}}
.row-loading-spinner {{
    min-width: 16px;
    min-height: 16px;
    color: {p['primary']};
}}
.btn-loading-spinner {{
    min-width: 14px;
    min-height: 14px;
    color: currentColor;
}}
button.is-loading:disabled {{
    opacity: 0.85;
}}
button:focus-visible, switch:focus-visible, entry:focus-visible, .navigation row:focus-visible {{
    outline: 2px solid alpha({p['primary']}, .85);
    outline-offset: 2px;
}}
.card dropdown {{
    background: transparent;
    background-image: none;
    border: none;
    box-shadow: none;
    padding: 0;
}}
button.suggested-action, .card button.suggested-action {{
    background-color: {p['primary']};
    background-image: none;
    border-color: {p['primary']};
    color: {on_primary};
}}
button.suggested-action:hover, .card button.suggested-action:hover {{
    background-color: shade({p['primary']}, 1.08);
    background-image: none;
}}
button.suggested-action label, .card button.suggested-action label {{
    color: {on_primary};
    text-shadow: none;
}}
.card separator, .settings-content separator {{
    background-color: {hairline};
    min-height: 1px;
}}
scrollbar trough {{ background: transparent; }}
scrollbar slider {{
    min-width: 6px;
    min-height: 36px;
    border-radius: 999px;
    background-color: {scroll_thumb};
}}
scrollbar slider:hover {{ background-color: {scroll_thumb_hover}; }}
.card .segmented {{
    background-color: {seg_track_bg};
    background-image: none;
    border: 1px solid {seg_track_border};
    border-radius: {seg_outer_r};
    padding: 3px;
    box-shadow: none;
}}
.card .segmented button {{
    background: transparent;
    background-image: none;
    border: 1px solid transparent;
    box-shadow: none;
    border-radius: {seg_inner_r};
    padding: 6px 14px;
    min-height: 26px;
    color: {muted_card_ink};
}}
.card .segmented button:hover:not(:checked) {{
    color: {p['fg']};
    background-color: {seg_hover_bg};
}}
.card .segmented button:checked {{
    background-color: {seg_active_bg};
    background-image: {seg_active_grad};
    border-color: {seg_active_border};
    box-shadow: {seg_active_shadow};
    color: {seg_active_ink};
    font-weight: 600;
}}
{switch_css}
.card button.animation-choice {{
    border-radius: 14px;
    padding: 14px 12px 12px;
    background-image: none;
    background-color: {anim_bg};
    border: 1px solid {anim_border};
    box-shadow: inset 0 1px 0 alpha(#ffffff, {'0.65' if light else '0.10'});
}}
.card button.animation-choice:hover {{
    background-color: alpha({p['primary']}, .10);
    border-color: alpha({p['primary']}, .45);
}}
.card button.animation-choice.selected {{
    background-color: alpha({p['primary']}, .16);
    background-image: linear-gradient(165deg, alpha(#fff, .10), alpha(#fff, 0) 60%);
    border-color: {p['primary']};
    box-shadow: 0 0 0 1px alpha({p['primary']}, .32), inset 0 1px 0 alpha(#fff, .22);
}}
.card button.animation-choice.selected label {{ font-weight: 600; color: {p['fg']}; }}
.card button.disclosure-toggle {{
    background: transparent;
    background-image: none;
    border: none;
    border-radius: 0;
    box-shadow: none;
    outline: none;
    padding: 12px 18px;
    min-height: 28px;
}}
.disclosure-standalone.disclosure-collapsed button.disclosure-toggle {{ border-radius: {card_outer_r}; }}
.disclosure-standalone.disclosure-expanded button.disclosure-toggle {{ border-radius: {card_outer_r} {card_outer_r} 0 0; }}
.disclosure-tail.disclosure-collapsed button.disclosure-toggle {{ border-radius: 0 0 {card_outer_r} {card_outer_r}; }}
.disclosure-standalone.disclosure-expanded .disclosure-body,
.disclosure-tail.disclosure-expanded .disclosure-body {{ border-radius: 0 0 {card_outer_r} {card_outer_r}; }}
.card > .setting-row:first-child {{ border-top-left-radius: {card_outer_r}; border-top-right-radius: {card_outer_r}; }}
.card > .setting-row:last-child,
.disclosure-standalone.disclosure-expanded .disclosure-body .setting-row:last-child,
.disclosure-tail.disclosure-expanded .disclosure-body .setting-row:last-child {{ border-bottom-left-radius: {card_outer_r}; border-bottom-right-radius: {card_outer_r}; }}
.card button.disclosure-toggle:hover {{
    background-color: alpha({p['primary']}, .07);
    border: none;
    box-shadow: none;
}}
.card button.disclosure-toggle:focus-visible {{
    background-color: alpha({p['primary']}, .11);
    outline: 2px solid alpha({p['primary']}, .65);
    outline-offset: -2px;
}}
.disclosure-title {{ font-size: 14px; font-weight: 600; line-height: 1.3; color: {p['fg']}; }}
.disclosure-meta {{ font-size: 12px; font-weight: 500; line-height: 1.35; color: {muted_card_ink}; margin-left: 10px; margin-right: 6px; }}
.disclosure-chevron {{ color: {chevron_ink}; min-width: 16px; min-height: 16px; }}
.card button.disclosure-toggle:hover .disclosure-chevron,
.disclosure-expanded .disclosure-chevron {{ color: {p['fg']}; }}
.disclosure-body {{ background-color: {disclosure_body_bg}; }}
.disclosure-body .setting-row {{ padding: 9px 18px; }}
.card button.shortcut, .shortcut {{
    border-radius: 8px;
    background-image: none;
    background-color: {shortcut_bg};
    border: 1px solid {shortcut_border};
    box-shadow: {shortcut_shadow};
    color: {p['fg']};
    padding: 5px 10px;
    font-size: 12px;
    font-weight: 600;
}}
.card button.shortcut:hover {{
    background-color: alpha({p['primary']}, .16);
    border-color: alpha({p['primary']}, .50);
}}
.setting-row:disabled .row-name, .setting-row.dimmed-row .row-name {{ opacity: 0.62; }}
.setting-row:disabled .detail, .setting-row.dimmed-row .detail {{ opacity: 0.8; }}
.setting-row.dimmed-row scale + label {{ opacity: 0.62; }}
switch, switch > slider, switch slider, scale slider, scale > trough > slider {{ border-radius: 999px; }}
switch > slider, switch slider {{ min-width: 20px; min-height: 20px; margin: 0; padding: 0; }}
scale slider, scale > trough > slider {{ min-width: 18px; min-height: 18px; padding: 0; }}
.card entry.search-input,
.card entry.search-input > text,
entry.search-input,
entry.search-input > text,
entry.search-input:focus-within,
entry.search-input > text:focus {{
    background: transparent;
    background-image: none;
    background-color: transparent;
    border: none;
    box-shadow: none;
    outline: none;
    outline-style: none;
    outline-width: 0;
    padding: 4px 0;
    color: {p['fg']};
}}
entry.search-input > text > placeholder,
entry > text > placeholder {{
    color: {placeholder_ink};
    opacity: 1;
}}
.card.system-hero-card {{
    background-image: none;
}}
.system-hero {{
    padding: 20px 24px;
    border-radius: {card_outer_r};
    background-image: {hero_grad};
}}
.card button.avatar-button {{
    padding: 0;
    border-radius: 22px;
    border: none;
    background: transparent;
    background-image: none;
    box-shadow: {avatar_btn_shadow};
}}
.card button.avatar-button:hover {{
    border: none;
    box-shadow: {avatar_btn_hover_shadow};
}}
.card button.avatar-button:focus-visible {{
    outline: 2px solid {p['primary']};
    outline-offset: 2px;
}}
.avatar-placeholder-icon {{ color: {muted_card_ink}; opacity: 0.78; }}
.card button.avatar-action-btn {{
    padding: 0;
    min-width: 44px;
    min-height: 32px;
    border-radius: {avatar_act_r};
    color: {p['fg']};
    background-image: {avatar_btn_grad};
    background-color: {avatar_btn_bg};
    border: 1px solid {avatar_btn_border};
    box-shadow: {avatar_btn_rest_shadow};
}}
.card button.avatar-action-btn:hover {{
    background-color: alpha({p['primary']}, .16);
    border-color: alpha({p['primary']}, .55);
}}
.card button.avatar-action-btn:disabled {{
    opacity: 1;
    background-image: {avatar_btn_disabled_grad};
    background-color: {avatar_btn_disabled_bg};
    border: 1px solid {avatar_btn_disabled_border};
    box-shadow: {avatar_btn_dis_shadow};
}}
.card button.avatar-action-btn:disabled image,
.card button.avatar-action-btn:disabled image:disabled {{
    opacity: 0.72;
    filter: none;
    color: {avatar_disabled_ink};
}}
.card button.compact-btn {{
    padding: 4px 12px;
    min-height: 0;
    font-size: 13px;
}}
.system-hero-title {{ font-size: 20px; font-weight: 600; letter-spacing: -0.2px; color: {p['fg']}; }}
.system-hero-sub {{ font-size: 13px; color: {muted_card_ink}; }}
.system-os-name {{ font-size: 20px; font-weight: 600; letter-spacing: -0.2px; color: {p['fg']}; }}
.system-os-version {{ font-size: 13px; color: {muted_card_ink}; }}
.spec-tile {{ padding: 14px 18px; }}
.spec-tile-label {{ font-size: 11px; font-weight: 700; color: {muted_card_ink}; letter-spacing: .65px; }}
.spec-tile-value {{ font-size: 14px; font-weight: 650; color: {p['fg']}; padding: 2px 0; }}
.spec-tile-icon {{ color: {accent_icon_ink}; }}
.kv-value {{ font-size: 14px; font-weight: 500; line-height: 1.45; padding: 3px 0; color: {p['fg']}; }}
.slider-readout {{ font-size: 14px; font-weight: 500; line-height: 1.45; padding: 3px 0; color: {p['fg']}; }}
.slider-readout, .kv-value, .system-os-version, .charge-value, .disclosure-meta {{ font-feature-settings: "tnum"; }}
.engine-group-wrap {{ padding: 12px 14px; }}
.engine-group {{
    border-radius: 14px;
    background-color: alpha({p['bg']}, .20);
    border: 1px solid alpha({p['primary']}, .18);
}}
.model-grid-wrap {{ padding: 14px 16px; }}
.model-col-title {{ font-size: 12px; font-weight: 700; color: {muted_card_ink}; letter-spacing: .3px; }}
.model-col-sub {{ font-size: 12px; color: alpha({p['fg-muted']}, .75); }}
.model-tile {{
    padding: 13px 14px;
    border-radius: 12px;
    background-color: alpha({p['bg']}, .28);
    border: 1px solid alpha({p['primary']}, .16);
}}
.model-tile-active {{
    background-color: alpha({p['primary']}, .14);
    border-color: alpha({p['primary']}, .55);
}}
.model-tile-title {{ font-size: 14px; font-weight: 650; line-height: 1.4; color: {p['fg']}; padding: 3px 0; }}
.model-tile-meta {{ font-size: 14px; font-weight: 500; line-height: 1.4; color: {muted_card_ink}; padding: 3px 0; }}
.model-col-sep {{ background: alpha({p['primary']}, .20); min-width: 1px; margin: 2px 4px; }}
window.test-dictation-dialog {{
    background: {p['bg']};
    color: {p['fg']};
}}
.test-dictation-scroll {{
    border-radius: 12px;
    background: alpha({p['surface']}, .92);
    border: 1px solid alpha({p['primary']}, .32);
}}
.test-dictation-view, .test-dictation-view text {{
    background: transparent;
    background-color: transparent;
    color: {p['fg']};
    caret-color: {p['primary']};
    font-size: 14px;
}}
.model-active-pill {{
    padding: 3px 10px;
    border-radius: 999px;
    background-color: alpha({p['primary']}, .22);
    color: {active_badge_ink};
    font-size: 12px;
    font-weight: 700;
}}
.card button.model-icon-btn {{
    padding: 4px 8px;
    min-width: 30px;
    min-height: 28px;
    border-radius: 999px;
    background-image: none;
    background-color: alpha({p['surface']}, .55);
    border: 1px solid alpha({p['fg-muted']}, .22);
}}
.card button.model-icon-btn:hover {{
    background-color: alpha({p['red']}, .18);
    border-color: alpha({p['red']}, .55);
}}
.card button.power-info-btn,
.card button.power-info-btn:hover,
.card button.power-info-btn:active,
.card button.power-info-btn:checked {{
    min-width: 28px;
    min-height: 28px;
    padding: 2px;
    border-radius: 999px;
    background: transparent;
    background-image: none;
    border: none;
    box-shadow: none;
    color: {muted_card_ink};
}}
.card button.power-info-btn:hover,
.card button.power-info-btn.pinned {{
    color: {p['fg']};
}}
.power-info-popover {{ padding: 10px 12px; }}
.power-info-title {{ font-size: 13px; font-weight: 650; color: {p['fg']}; }}
.power-info-body {{ font-size: 12.5px; color: {muted_card_ink}; }}
.card menubutton.profile-picker > button {{
    padding: 6px 12px;
    min-height: 34px;
}}
.profile-picker-off {{ color: {muted_card_ink}; }}
.profile-picker-menu {{ padding: 4px; }}
.profile-picker-menu checkbutton {{
    padding: 6px 8px;
    border-radius: 8px;
    color: {p['fg']};
}}
.profile-picker-menu checkbutton:hover {{
    background: alpha({p['primary']}, .14);
}}
/* Rows draw their own bold tick (_profile_check); hide the thin themed indicator. */
.profile-picker-menu checkbutton > check {{
    min-width: 0;
    min-height: 0;
    margin: 0;
    padding: 0;
    border: none;
    background: none;
    background-image: none;
    box-shadow: none;
    color: transparent;
    opacity: 0;
}}
.profile-picker-menu button.profile-option {{
    padding: 6px 8px;
    border-radius: 8px;
    color: {p['fg']};
    background: transparent;
    background-image: none;
    border: none;
    box-shadow: none;
}}
.profile-picker-menu button.profile-option:hover {{
    background: alpha({p['primary']}, .14);
}}
.profile-picker-menu button.profile-option.selected {{
    background: alpha({p['primary']}, .16);
}}
.power-auto-group {{
    margin-left: 26px;
    padding-left: 14px;
}}
.power-auto-hint {{ margin: 2px 18px 10px 44px; }}
.search-shell button.search-clear {{
    min-width: 24px;
    min-height: 24px;
    padding: 0;
    border-radius: 999px;
    background: transparent;
    background-image: none;
    border: none;
    box-shadow: none;
    color: alpha({p['fg']}, .60);
}}
.search-shell button.search-clear:hover {{
    background: alpha({p['fg']}, .10);
    background-image: none;
    color: {p['fg']};
}}
'''
        provider = Gtk.CssProvider()
        provider.load_from_string(css)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.css_provider = provider

    def search_pages(self, search):
        words = search_tokens(search.get_text())
        self.search_words = words
        hidden = self._hidden_core_pages()
        pages = {key: f'{title} {aliases}' for key, title, _, aliases in PAGES
                 if key not in hidden or key == self.page}
        matches = [key for key, text in pages.items() if search_matches(words, text)]
        if words and not matches:
            matches = [key for key, text in pages.items() if search_matches(words, text, fuzzy=True)]
        for row, key in self.page_rows.items():
            row.set_visible(key in matches)
        for header_row, member_rows in getattr(self, 'group_header_rows', ()):
            header_row.set_visible(any(member.get_visible() for member in member_rows))
        if words and len(matches) == 1 and matches[0] != self.page:
            self.show_page(matches[0])
        elif words in (['ambient'], ['ambient', 'screen']) and 'power' in matches and self.page != 'power':
            self.show_page('power')
        elif words and getattr(self, 'page_available', False):
            # Reveal a matching row on the current page even when the page
            # itself did not match, so row text is always findable in place.
            box = self.pages.get_visible_child()
            if self.page in matches or (
                box is not None and self._find_search_match(box, words)[0] is not None
            ):
                self.reveal_search(box)

    def make_spinner(self, size=16, tone='primary', spinning=True):
        def color():
            palette = getattr(self, 'palette', None) or {}
            if tone == 'fg':
                return palette.get('fg', '#cdd6f4')
            return palette.get('primary', '#cba6f7')
        return LoadingSpinner(size=size, color_fn=color, spinning=spinning)

    def _find_setting_row(self, widget):
        current = widget
        while current is not None:
            if hasattr(current, 'has_css_class') and current.has_css_class('setting-row'):
                return current
            current = current.get_parent()
        return None

    def _set_source_loading(self, widget, active):
        if widget is None or not isinstance(widget, Gtk.Widget):
            return
        if active:
            if widget.get_parent() is None:
                return
            if isinstance(widget, Gtk.Button):
                if getattr(widget, '_loading_active', False):
                    return
                widget._loading_active = True
                widget._loading_prev_sensitive = widget.get_sensitive()
                widget.add_css_class('is-loading')
                widget.set_sensitive(False)
                child = widget.get_child()
                spinner = self.make_spinner(size=14, tone='fg', spinning=True)
                spinner.add_css_class('btn-loading-spinner')
                if isinstance(child, Gtk.Box):
                    first = child.get_first_child()
                    if isinstance(first, Gtk.Image):
                        first.set_visible(False)
                        child.prepend(spinner)
                        widget._loading_state = ('swap_image', child, first, spinner)
                    else:
                        child.prepend(spinner)
                        widget._loading_state = ('prepend_box', child, spinner)
                else:
                    label_text = widget.get_label()
                    if label_text:
                        box = Gtk.Box(spacing=7, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
                        box.append(spinner)
                        box.append(Gtk.Label(label=label_text, valign=Gtk.Align.CENTER))
                        widget.set_child(box)
                        widget._loading_state = ('replace_label', label_text, spinner)
                    else:
                        widget._loading_state = ('replace_child', child, spinner)
                        widget.set_child(spinner)
            else:
                row = self._find_setting_row(widget)
                if row is None or getattr(row, '_row_spinner', None) is not None:
                    return
                spinner = self.make_spinner(size=16, tone='primary', spinning=True)
                spinner.add_css_class('row-loading-spinner')
                last = row.get_last_child()
                if last is not None:
                    row.insert_child_after(spinner, last.get_prev_sibling())
                else:
                    row.append(spinner)
                row._row_spinner = spinner
        else:
            if isinstance(widget, Gtk.Button):
                if not getattr(widget, '_loading_active', False):
                    return
                widget._loading_active = False
                state = getattr(widget, '_loading_state', None)
                widget._loading_state = None
                if state:
                    kind = state[0]
                    if kind == 'swap_image':
                        _, box, image, spinner = state
                        spinner.stop()
                        if spinner.get_parent() is box:
                            box.remove(spinner)
                        image.set_visible(True)
                    elif kind == 'prepend_box':
                        _, box, spinner = state
                        spinner.stop()
                        if spinner.get_parent() is box:
                            box.remove(spinner)
                    elif kind == 'replace_label':
                        _, label_text, spinner = state
                        spinner.stop()
                        widget.set_label(label_text)
                    elif kind == 'replace_child':
                        _, old_child, spinner = state
                        spinner.stop()
                        widget.set_child(old_child)
                widget.remove_css_class('is-loading')
                if getattr(widget, '_loading_prev_sensitive', True):
                    widget.set_sensitive(True)
            else:
                row = self._find_setting_row(widget)
                spinner = getattr(row, '_row_spinner', None) if row is not None else None
                if spinner is not None:
                    spinner.stop()
                    if spinner.get_parent() is row:
                        row.remove(spinner)
                    row._row_spinner = None

    def submit(self, function, success=None, error=None, busy=True, source=None):
        if busy and source is None:
            source = getattr(self, '_trigger_widget', None)
        delay_timer = [None]
        if busy:
            self.busy += 1
            if source is not None:
                self._widget_loading_counts[source] = self._widget_loading_counts.get(source, 0) + 1
                delay_ms = 120 if isinstance(source, Gtk.Button) else 160
                def show_spinner(target=source):
                    delay_timer[0] = None
                    if self._widget_loading_counts.get(target, 0) > 0:
                        self._set_source_loading(target, True)
                    return GLib.SOURCE_REMOVE
                delay_timer[0] = GLib.timeout_add(delay_ms, show_spinner)
        future = self.executor.submit(function)
        def finished():
            if delay_timer[0] is not None:
                GLib.source_remove(delay_timer[0])
                delay_timer[0] = None
            if busy:
                self.busy = max(0, self.busy - 1)
                if source is not None:
                    remaining = self._widget_loading_counts.get(source, 1) - 1
                    if remaining <= 0:
                        self._widget_loading_counts.pop(source, None)
                        self._set_source_loading(source, False)
                    else:
                        self._widget_loading_counts[source] = remaining
            try:
                result = future.result()
            except Exception as problem:
                if error:
                    error(problem)
                else:
                    self.notice(str(problem), error=True)
            else:
                if success:
                    success(result)
            return GLib.SOURCE_REMOVE
        future.add_done_callback(lambda _: GLib.idle_add(finished))

    def _cancel_notice_timers(self):
        for attr in ('_message_timer', '_message_fade_timer'):
            timer = getattr(self, attr, None)
            if timer is not None:
                GLib.source_remove(timer)
                setattr(self, attr, None)

    def _hide_notice(self):
        self._cancel_notice_timers()
        self._message_hovered = False
        self.message.set_opacity(1.0)
        self.message.set_visible(False)

    def _schedule_notice_fade(self):
        if self._message_timer is not None:
            GLib.source_remove(self._message_timer)
        self._message_timer = GLib.timeout_add(3000, self._start_notice_fade)

    def _start_notice_fade(self):
        self._message_timer = None
        if self._message_hovered or not self.message.get_visible():
            return GLib.SOURCE_REMOVE
        settings = Gtk.Settings.get_default()
        animations_on = True if settings is None else bool(settings.get_property('gtk-enable-animations'))
        if not animations_on:
            self._hide_notice()
            return GLib.SOURCE_REMOVE
        steps = 20
        step = [0]

        def tick():
            if self._message_hovered or not self.message.get_visible():
                self._message_fade_timer = None
                return GLib.SOURCE_REMOVE
            step[0] += 1
            remaining = max(0.0, 1.0 - (step[0] / steps))
            self.message.set_opacity(remaining)
            if remaining <= 0.0:
                self._message_fade_timer = None
                self.message.set_visible(False)
                self.message.set_opacity(1.0)
                return GLib.SOURCE_REMOVE
            return GLib.SOURCE_CONTINUE

        self._message_fade_timer = GLib.timeout_add(20, tick)
        return GLib.SOURCE_REMOVE

    def _on_notice_enter(self, *_):
        self._message_hovered = True
        self._cancel_notice_timers()
        self.message.set_opacity(1.0)

    def _on_notice_leave(self, *_):
        self._message_hovered = False
        if self.message.get_visible():
            self._schedule_notice_fade()

    def notice(self, text, error=False):
        self._cancel_notice_timers()
        self.message.set_text(text[:600])
        self.message.set_opacity(1.0)
        self.message.set_visible(True)
        if error:
            self.message.add_css_class('error')
        else:
            self.message.remove_css_class('error')
        if not self._message_hovered:
            self._schedule_notice_fade()

    def _cancel_page_loading(self):
        if self._page_loading_timer is not None:
            GLib.source_remove(self._page_loading_timer)
            self._page_loading_timer = None

    def _show_page_loading(self, page, generation):
        self._page_loading_timer = None
        if generation != self.generation or self.page != page or getattr(self, 'page_available', False):
            return GLib.SOURCE_REMOVE
        box = self.new_page(page)
        loader = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, vexpand=True)
        loader.add_css_class('page-loading-box')
        spinner = self.make_spinner(size=30, tone='primary', spinning=True)
        spinner.add_css_class('page-loading-spinner')
        loader.append(spinner)
        box.append(loader)
        self.reveal_page(box, preserve_scroll=False, saved_scroll=0.0)
        return GLib.SOURCE_REMOVE

    def _schedule_state_refresh(self, theme_file=False):
        self._pending_theme_refresh = getattr(self, '_pending_theme_refresh', False) or bool(theme_file)
        if self._state_refresh_timer is not None:
            GLib.source_remove(self._state_refresh_timer)
        def handle():
            self._state_refresh_timer = None
            refresh_theme = self._pending_theme_refresh
            self._pending_theme_refresh = False
            if refresh_theme:
                self.apply_style()
            self._auto_refresh_page(force=True)
            return GLib.SOURCE_REMOVE
        self._state_refresh_timer = GLib.timeout_add(250, handle)

    def _start_state_monitors(self):
        self._stop_state_monitors()
        watched = [
            (self.backend.preferences.path, False),
            (self.backend.state / 'gtk-apps-theme.json', True),
        ]
        by_dir = {}
        for path, is_theme in watched:
            by_dir.setdefault(path.parent, {})[path.name] = is_theme
        relevant_events = (
            Gio.FileMonitorEvent.CHANGED,
            Gio.FileMonitorEvent.CHANGES_DONE_HINT,
            Gio.FileMonitorEvent.CREATED,
            Gio.FileMonitorEvent.MOVED_IN,
            Gio.FileMonitorEvent.RENAMED,
        )
        for directory, targets in by_dir.items():
            try:
                gfile = Gio.File.new_for_path(str(directory))
                monitor = gfile.monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, None)
            except Exception:
                continue
            def on_changed(_mon, file, other, event, names=targets):
                if event not in relevant_events:
                    return
                target = other if event == Gio.FileMonitorEvent.RENAMED else file
                if target is None:
                    return
                is_theme = names.get(target.get_basename())
                if is_theme is None:
                    return
                self._schedule_state_refresh(theme_file=is_theme)
            monitor.connect('changed', on_changed)
            self._state_monitors.append(monitor)

    def _stop_state_monitors(self):
        if self._state_refresh_timer is not None:
            GLib.source_remove(self._state_refresh_timer)
            self._state_refresh_timer = None
        self._pending_theme_refresh = False
        for monitor in self._state_monitors:
            monitor.cancel()
        self._state_monitors.clear()

    def _stop_live_refresh(self):
        if self._live_refresh_timer is not None:
            GLib.source_remove(self._live_refresh_timer)
            self._live_refresh_timer = None

    def _schedule_live_refresh(self, page):
        self._stop_live_refresh()
        if page in LIVE_REFRESH_PAGES:
            self._live_refresh_timer = GLib.timeout_add_seconds(4, self._live_refresh_tick)

    def _live_refresh_tick(self):
        if self.page not in LIVE_REFRESH_PAGES or self.window is None:
            self._live_refresh_timer = None
            return GLib.SOURCE_REMOVE
        if self.window.get_visible() and (self.page in {'network', 'power'} or self.window.is_active()):
            self._auto_refresh_page()
        return GLib.SOURCE_CONTINUE

    @staticmethod
    def _page_data_signature(page, data):
        if page == 'applications' and isinstance(data, dict) and 'groups' in data:
            return tuple(
                (
                    group.get('name'),
                    group.get('mime'),
                    group['default'].get_id() if group.get('default') is not None else None,
                    tuple(app.get_id() for app in group.get('apps', ())),
                )
                for group in data['groups']
            )
        return data

    def _can_auto_refresh(self):
        if self.window is None or not self.window.get_visible():
            return False
        if self.busy or self.debounces or self.display_pending or self._auto_refreshing:
            return False
        if self.page == 'displays' and getattr(self, 'display_layout_editing', False):
            return False
        if getattr(self, '_open_popovers', None):
            return False
        if (time.monotonic() - getattr(self, '_popover_closed_at', 0.0)) < 0.6:
            return False
        if any(w is not self.window and w.get_visible() for w in self.get_windows()):
            return False
        focused = self.window.get_focus()
        if isinstance(focused, (Gtk.Entry, Gtk.PasswordEntry, Gtk.Text)) and focused is not self.search_entry:
            return False
        return True

    def _auto_refresh_page(self, force=False):
        if not self._can_auto_refresh():
            return
        now = time.monotonic()
        if not force and (now - self._last_refresh_at) < 2.0:
            return
        page = self.page
        generation = self.generation
        self._auto_refreshing = True
        self._last_refresh_at = now
        def loaded(data):
            self._auto_refreshing = False
            if generation != self.generation or self.page != page:
                return
            if not self._can_auto_refresh():
                return
            cached = self.page_cache.get(page)
            if (
                cached is not None
                and self._page_data_signature(page, cached) == self._page_data_signature(page, data)
                and getattr(self, 'page_available', False)
            ):
                return
            self.page_cache[page] = data
            box = self.new_page(page)
            try:
                getattr(self, 'build_' + page)(box, data)
                self.page_available = True
            except Exception:
                return
            self.reveal_page(box, preserve_scroll=True, saved_scroll=self.scroller.get_vadjustment().get_value())
        def failed(_problem):
            self._auto_refreshing = False
        self.submit(lambda: self.backend.read(page), loaded, failed, busy=False)

    def show_page(self, page, preserve_scroll=None, busy=None):
        if self.display_pending:
            return
        same_page = page == self.page and self.pages.get_visible_child() is not None
        if preserve_scroll is None:
            preserve_scroll = same_page
        saved_scroll = self.scroller.get_vadjustment().get_value() if preserve_scroll else 0.0
        if self.page == 'bluetooth' and page != 'bluetooth' and self.scan_adapter:
            adapter = self.scan_adapter
            self.scan_adapter = None
            self.submit(lambda: self.backend.bluez_call(adapter, 'org.bluez.Adapter1', 'StopDiscovery'), busy=False)
        self._stop_bar_display_watch()
        self._cancel_page_loading()
        self.page = page
        self.sync_core_plugin_navigation()
        self.generation += 1
        generation = self.generation
        self._last_refresh_at = time.monotonic()
        self._hide_notice()
        page_title = next(item[1] for item in PAGES if item[0] == page)
        self.reset_button.set_visible(page in {'appearance', 'input', 'displays', 'power', 'notifications', 'shell', 'speech'})
        self.reset_button.set_tooltip_text(f'Restore defaults for {page_title} only')
        for row, key in self.page_rows.items():
            if key == page:
                self.navigation.select_row(row)
        cached_data = self.page_cache.get(page) if not same_page and page != 'applications' else None
        if cached_data is not None:
            cached_box = self.new_page(page)
            try:
                getattr(self, 'build_' + page)(cached_box, cached_data)
                self.page_available = True
                self.reveal_page(cached_box, preserve_scroll=False, saved_scroll=0.0)
            except Exception:
                cached_data = None
                self.page_available = False
        else:
            self.page_available = False
            if not same_page:
                self._page_loading_timer = GLib.timeout_add(150, lambda p=page, g=generation: self._show_page_loading(p, g))
        self._schedule_live_refresh(page)
        def loaded(data):
            if generation != self.generation:
                return
            self._cancel_page_loading()
            self.page_cache[page] = data
            if cached_data is not None and self._page_data_signature(page, data) == self._page_data_signature(page, cached_data) and self.page_available:
                return
            box = self.new_page(page)
            try:
                getattr(self, 'build_' + page)(box, data)
                self.page_available = True
            except Exception as problem:
                self.unavailable(box, page, problem)
                self.notice('This page could not load its controls.', error=True)
            self.reveal_page(box, preserve_scroll=preserve_scroll or cached_data is not None, saved_scroll=saved_scroll)
        def failed(problem):
            if generation != self.generation:
                return
            self._cancel_page_loading()
            self.page_cache.pop(page, None)
            box = self.new_page(page)
            self.unavailable(box, page, problem)
            self.reveal_page(box, preserve_scroll=preserve_scroll, saved_scroll=saved_scroll)
        is_busy = (not same_page and cached_data is None) if busy is None else bool(busy)
        self.submit(lambda: self.backend.read(page), loaded, failed, busy=is_busy)

    def new_page(self, page):
        title = next(item[1] for item in PAGES if item[0] == page)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.add_css_class('page')
        box.set_hexpand(True)
        title_label = Gtk.Label(label=title, xalign=0)
        title_label.add_css_class('page-title')
        if not self.backup_only:
            box.append(title_label)
        return box

    def reveal_page(self, box, preserve_scroll=False, saved_scroll=0.0):
        previous = self.pages.get_visible_child()
        if preserve_scroll and previous is not None:
            current_scroll = self.scroller.get_vadjustment().get_value()
            target_scroll = current_scroll if current_scroll > 0 else saved_scroll
            old_transition = self.pages.get_transition_type()
            self.pages.set_transition_type(Gtk.StackTransitionType.NONE)
            self.pages.add_child(box)
            self.pages.set_visible_child(box)
            if previous is not box:
                self.pages.remove(previous)
            self.pages.set_transition_type(old_transition)
            vadj = self.scroller.get_vadjustment()
            vadj.set_value(target_scroll)
            if target_scroll > 0:
                ticks = [0]
                def restore_scroll(widget, clock):
                    ticks[0] += 1
                    if self.pages.get_visible_child() is not box:
                        return False
                    max_scroll = max(0.0, vadj.get_upper() - vadj.get_page_size())
                    if max_scroll >= target_scroll or ticks[0] >= 6:
                        vadj.set_value(min(target_scroll, max_scroll) if max_scroll > 0 else target_scroll)
                        return False
                    vadj.set_value(target_scroll)
                    return True
                box.add_tick_callback(restore_scroll)
        else:
            self.pages.add_child(box)
            self.pages.set_visible_child(box)
            self.scroller.get_vadjustment().set_value(0)
            if previous and previous is not box:
                GLib.timeout_add(200, lambda: (self.pages.remove(previous) if previous.get_parent() is self.pages else None, GLib.SOURCE_REMOVE)[1])
        self.present_window()
        self.reveal_search(box)
        self.reveal_section(box)

    @staticmethod
    def _find_search_match(parent, words, expanders=(), *, fuzzy=False):
        if isinstance(parent, DisclosureSection):
            return Settings._find_search_match(parent.content, words, (*expanders, parent), fuzzy=fuzzy)
        if isinstance(parent, Gtk.Expander):
            child_widget = parent.get_child()
            if child_widget is not None:
                return Settings._find_search_match(child_widget, words, (*expanders, parent), fuzzy=fuzzy)
            return None, ()
        if hasattr(parent, '_search_text') and search_matches(words, parent._search_text, fuzzy=fuzzy):
            return parent, expanders
        child = parent.get_first_child()
        while child:
            match, chain = Settings._find_search_match(child, words, expanders, fuzzy=fuzzy)
            if match is not None:
                return match, chain
            child = child.get_next_sibling()
        return None, ()

    def reveal_search(self, box):
        words = getattr(self, 'search_words', [])
        if not words or box is None:
            return
        attempts = [0]
        def scroll_to_match(widget, clock):
            attempts[0] += 1
            if words != self.search_words or self.pages.get_visible_child() is not box:
                return False
            match, expanders = self._find_search_match(box, words)
            if match is None:
                match, expanders = self._find_search_match(box, words, fuzzy=True)
            opened = False
            for expander in expanders:
                if not expander.get_expanded():
                    expander.set_expanded(True)
                    opened = True
            revealing = any(
                isinstance(exp, DisclosureSection) and not exp.revealer.get_child_revealed()
                for exp in expanders
            )
            if match and match.get_height() and not opened and not revealing:
                valid, bounds = match.compute_bounds(box)
                if valid:
                    self.scroller.get_vadjustment().set_value(max(0, bounds.get_y() - 16))
                    return False
            return attempts[0] < 24
        box.add_tick_callback(scroll_to_match)

    def reveal_section(self, box):
        target = getattr(self, 'pending_section', '')
        if not target or box is None:
            return
        attempts = [0]
        def scroll_to_section(widget, clock):
            attempts[0] += 1
            if self.pages.get_visible_child() is not box:
                return False
            child = box.get_first_child()
            match = None
            while child is not None:
                if isinstance(child, Gtk.Label) and child.has_css_class('section-title'):
                    if child.get_text().strip().casefold() == target:
                        match = child
                        break
                child = child.get_next_sibling()
            if match is not None and match.get_height():
                valid, bounds = match.compute_bounds(box)
                if valid:
                    self.scroller.get_vadjustment().set_value(max(0, bounds.get_y() - 12))
                    self.pending_section = ''
                    return False
            if attempts[0] >= 24:
                self.pending_section = ''
                return False
            return True
        box.add_tick_callback(scroll_to_section)

    def unavailable(self, box, page, problem):
        title = Gtk.Label(label='This service is unavailable', xalign=0)
        title.add_css_class('empty-title')
        box.append(title)
        tips = {'network': 'Make sure NetworkManager is running.', 'bluetooth': 'Make sure Bluetooth is available and the Bluetooth service is running.',
                'sound': 'Make sure your audio service is running.', 'displays': 'Display settings need an active Hyprland session.',
                'input': 'Keyboard and pointer settings need an active Hyprland session.', 'power': 'Make sure the power profile service is running.',
                'notifications': 'Make sure the desktop panel is running.'}
        box.append(Gtk.Label(label=tips.get(page, 'Try again in a moment.'), xalign=0, wrap=True))
        details = Gtk.Expander(label='Technical details')
        details.set_child(Gtk.Label(label=str(problem)[:600], wrap=True, xalign=0, selectable=True))
        box.append(details)
        retry = Gtk.Button(label='Try again', halign=Gtk.Align.START)
        retry.connect('clicked', lambda *_: self.show_page(page))
        box.append(retry)

    def section(self, box, title):
        if title:
            label = Gtk.Label(label=title, xalign=0)
            label.add_css_class('section-title')
            box.append(label)
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        card.add_css_class('card')
        card.set_overflow(Gtk.Overflow.HIDDEN)
        box.append(card)
        return card

    def advanced(self, container, title='More options', expanded=False, standalone=True, meta=''):
        """Return a styled collapsible container without nested card borders or corner clipping."""
        target = self.section(container, None) if standalone else container
        if not standalone and target.get_first_child():
            target.append(Gtk.Separator())
        disclosure = DisclosureSection(title, meta=meta, expanded=expanded, standalone=standalone, tail=not standalone)
        target.append(disclosure)
        return disclosure.content

    def _stop_bar_display_watch(self):
        if self.bar_preferences_monitor is not None:
            self.bar_preferences_monitor.cancel()
            self.bar_preferences_monitor = None
        if self.bar_outputs_signal is not None:
            model, signal = self.bar_outputs_signal
            model.disconnect(signal)
            self.bar_outputs_signal = None

    def watch_bar_displays(self, model, on_outputs, on_preferences):
        self._stop_bar_display_watch()
        if model is not None:
            self.bar_outputs_signal = (model, model.connect('items-changed', on_outputs))
        file = Gio.File.new_for_path(str(self.backend.preferences.path))
        monitor = file.monitor_file(Gio.FileMonitorFlags.NONE, None)
        self.bar_preferences_monitor = monitor
        revision = 0

        def changed(*_):
            nonlocal revision
            revision += 1
            current = revision

            def update(data):
                if self.bar_preferences_monitor == monitor and current == revision:
                    self.page_cache.pop('shell', None)
                    on_preferences(data)

            self.submit(self.backend.shell, update, lambda _: None, busy=False)

        monitor.connect('changed', changed)

    def build_shell(self, box, data):
        self.update_navigation_icons(data)
        from settings_shell import build
        build(self, box, data)

    def open_store_updates(self):
        store_bin = shutil.which('kanso-store')
        store_script = Path(__file__).with_name('kanso_store.py')
        if store_bin:
            cmd = [store_bin, '--view', 'updates']
        elif store_script.is_file():
            cmd = [sys.executable, str(store_script), '--view', 'updates']
        else:
            self.notice('Kanso Store is not installed.', error=True)
            return
        try:
            subprocess.Popen(cmd, start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as error:
            self.notice(f'Could not open Kanso Store: {error}', error=True)

    def build_companion(self, box, data):
        from settings_companion import build
        build(self, box, data)

    def build_plugins(self, box, data):
        from settings_plugins import build
        build(self, box, data)

    def build_agent_access(self, box, data):
        from settings_agent_access import build
        build(self, box, data)

    def build_speech(self, box, data):
        from settings_speech import build
        build(self, box, data)

    def build_backup(self, box, data):
        if self.backup_only:
            from settings_backup import build
            build(self, box, data)
            return
        self.row(self.section(box, None), 'Backup', 'Manage cloud backups and recover files in the Backup app.',
                 self.button('Open Backup', lambda: subprocess.Popen(
                     [sys.executable, str(kanso_paths.script_path('settings_app.py', repo=REPO)), '--page', 'backup'],
                     start_new_session=True)))

    def row(self, card, title, detail='', control=None, aliases='', *, separator=True):
        row = Gtk.Box(spacing=18)
        row._search_text = (title + ' ' + detail + ' ' + aliases).casefold()
        row.add_css_class('setting-row')
        labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True)
        labels.set_valign(Gtk.Align.CENTER)
        name = Gtk.Label(label=title, xalign=0, wrap=True)
        name.add_css_class('row-name')
        labels.append(name)
        if detail:
            subtitle = Gtk.Label(label=detail, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
            subtitle.add_css_class('detail')
            labels.append(subtitle)
        row.append(labels)
        if control:
            control.update_property([Gtk.AccessibleProperty.LABEL], [title])
            control.set_valign(Gtk.Align.CENTER)
            row.append(control)
            if isinstance(control, Gtk.DropDown) and isinstance(card, Gtk.Widget):
                group = getattr(card, '_dropdown_group', None)
                if group is None:
                    group = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
                    card._dropdown_group = group
                group.add_widget(control)
            if isinstance(control, (Gtk.FontButton, Gtk.DropDown, Gtk.Switch, Gtk.Scale)) or getattr(control, '_is_value_control', False):
                def sync_dimmed(*_):
                    if control.get_sensitive():
                        row.remove_css_class('dimmed-row')
                    else:
                        row.add_css_class('dimmed-row')
                sync_dimmed()
                control.connect('notify::sensitive', sync_dimmed)
        if separator and card.get_first_child():
            card.append(Gtk.Separator())
        card.append(row)
        return row

    def _invoke_with_source(self, widget, callback, *args):
        previous = getattr(self, '_trigger_widget', None)
        self._trigger_widget = widget
        try:
            return callback(*args)
        finally:
            self._trigger_widget = previous

    def segmented(self, labels, selected, callback, homogeneous=False):
        group = Gtk.Box(css_classes=['segmented'], homogeneous=homogeneous, spacing=4)
        group._is_value_control = True
        buttons = []
        for index, label in enumerate(labels):
            button = Gtk.ToggleButton(label=label, hexpand=homogeneous)
            if buttons:
                button.set_group(buttons[0])
            button.set_active(index == selected)
            def toggled(widget, value=index):
                if widget.get_active():
                    self._invoke_with_source(group, callback, value)
            button.connect('toggled', toggled)
            button.connect('clicked', lambda widget: widget.set_active(True) if not widget.get_active() else None)
            buttons.append(button)
            group.append(button)
        return group

    def button(self, label, callback, suggested=False):
        button = Gtk.Button(label=label)
        if suggested:
            button.add_css_class('suggested-action')
        button.connect('clicked', lambda widget: self._invoke_with_source(widget, callback))
        return button

    def loading_button(self, label, busy_label, action, suggested=False, refresh=True, callback=None):
        """Action button that switches to an inline animated spinner while its background work runs."""
        button = Gtk.Button(label=label)
        if suggested:
            button.add_css_class('suggested-action')

        def clicked(_widget):
            box = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
            spinner = self.make_spinner(size=14, tone='fg', spinning=True)
            spinner.add_css_class('btn-loading-spinner')
            box.append(spinner)
            box.append(Gtk.Label(label=busy_label))
            button.set_child(box)
            button.add_css_class('is-loading')
            button.set_sensitive(False)

            def done(result):
                if callback:
                    callback(result)
                elif refresh:
                    self.show_page(self.page, preserve_scroll=True, busy=False)
                else:
                    spinner.stop()
                    button.remove_css_class('is-loading')
                    button.set_label(label)
                    button.set_sensitive(True)

            def failed(problem):
                spinner.stop()
                button.remove_css_class('is-loading')
                button.set_label(label)
                button.set_sensitive(True)
                self.notice(str(problem), error=True)

            self.change(action, refresh=False, callback=done, on_error=failed, busy=False)

        button.connect('clicked', clicked)
        return button

    def change(self, function, refresh=True, callback=None, on_error=None, busy=True, source=None):
        self._hide_notice()
        page = self.page
        def success(result):
            self.page_cache.pop(page, None)
            if callback:
                callback(result)
            elif refresh and self.page == page:
                self.show_page(page, preserve_scroll=True)
        def failure(problem):
            self.page_cache.pop(page, None)
            if on_error:
                on_error(problem)
                return
            self.notice(str(problem), error=True)
            if self.page == page:
                # Restore controls from real service state after failed writes.
                message = str(problem)
                self.show_page(page, preserve_scroll=True)
                self.notice(message, error=True)
        self.submit(function, success, failure, busy=busy, source=source)

    def toggle(self, value, callback):
        switch = Gtk.Switch(
            active=bool(value),
            valign=Gtk.Align.CENTER,
            halign=Gtk.Align.CENTER,
            vexpand=False,
            hexpand=False,
        )
        switch.connect('state-set', lambda widget, active: (self._invoke_with_source(widget, callback, active), False)[1])
        return switch

    def _attach_dropdown_popover_guards(self, dropdown):
        popover = None
        child = dropdown.get_first_child()
        while child is not None:
            if isinstance(child, Gtk.Popover):
                popover = child
                break
            child = child.get_next_sibling()
        if popover is None:
            return
        popover.set_offset(0, 4)
        opened_at = [0.0]
        saw_press = [False]

        def on_map(_pop):
            opened_at[0] = time.monotonic()
            saw_press[0] = False
            if hasattr(self, '_open_popovers'):
                self._open_popovers.add(popover)

        def on_close(*_):
            if hasattr(self, '_open_popovers'):
                self._open_popovers.discard(popover)
            self._popover_closed_at = time.monotonic()

        popover.connect('map', on_map)
        popover.connect('unmap', on_close)
        popover.connect('closed', on_close)

        click_guard = Gtk.GestureClick()
        click_guard.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        click_guard.connect('pressed', lambda *_: saw_press.__setitem__(0, True))

        def on_release(gesture, *_):
            if not saw_press[0] and (time.monotonic() - opened_at[0]) < 0.22:
                gesture.set_state(Gtk.EventSequenceState.CLAIMED)

        click_guard.connect('released', on_release)
        popover.add_controller(click_guard)

    def dropdown(self, labels, index, callback, enable_search=False, min_width=None):
        dropdown = Gtk.DropDown.new_from_strings(labels)
        dropdown.set_selected(max(0, index))
        if min_width is None:
            longest = max((len(str(item)) for item in labels), default=6)
            min_width = max(124, min(192, 68 + longest * 7))
        dropdown.set_size_request(min_width, -1)
        if enable_search:
            dropdown.set_enable_search(True)
            dropdown.set_expression(Gtk.PropertyExpression.new(Gtk.StringObject, None, 'string'))
            dropdown.set_search_match_mode(Gtk.StringFilterMatchMode.SUBSTRING)
        self._attach_dropdown_popover_guards(dropdown)
        dropdown._selection_handler = dropdown.connect('notify::selected', lambda widget, _: self._invoke_with_source(widget, callback, widget.get_selected()))
        return dropdown

    def slider(self, value, callback, minimum=0, maximum=100, suffix='%'):
        box = Gtk.Box(spacing=12, valign=Gtk.Align.CENTER)
        box.set_overflow(Gtk.Overflow.VISIBLE)
        box._is_value_control = True
        scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, minimum, maximum, 1)
        scale.set_size_request(190, -1)
        scale.set_valign(Gtk.Align.CENTER)
        scale.set_draw_value(False)
        scale.set_value(value)
        readout_chars = max(5, len(f'{maximum:g}{suffix}'))
        label = Gtk.Label(
            label=f'{value:g}{suffix}',
            width_chars=readout_chars,
            xalign=1,
            valign=Gtk.Align.CENTER,
            margin_top=1,
            margin_bottom=1,
        )
        label.add_css_class('slider-readout')
        box.append(scale)
        box.append(label)
        def changed(widget):
            new = round(widget.get_value())
            label.set_text(f'{new}{suffix}')
            previous = self.debounces.pop(widget, None)
            if previous:
                GLib.source_remove(previous)
            def apply():
                self.debounces.pop(widget, None)
                self._invoke_with_source(box, callback, new)
                return GLib.SOURCE_REMOVE
            self.debounces[widget] = GLib.timeout_add(350, apply)
        scale.connect('value-changed', changed)
        return box

    def dialog(self, title, accept, fields, callback, description='', *, titlebar=None):
        dialog = Gtk.Dialog(title=title, transient_for=self.window, modal=True)
        if self.backup_only:
            dialog.add_css_class('backup-dialog')
        dialog.set_default_size(450, -1)
        if titlebar is not None:
            dialog.set_titlebar(titlebar)
        dialog.add_button('Cancel', Gtk.ResponseType.CANCEL)
        button = dialog.add_button(accept, Gtk.ResponseType.ACCEPT)
        button.add_css_class('suggested-action')
        # Gtk.Dialog's action box is outside its content area.
        actions = button.get_parent()
        actions.add_css_class('dialog-actions')
        if isinstance(actions, Gtk.Box):
            actions.set_spacing(8)
        content = dialog.get_content_area()
        content.set_spacing(12)
        content.set_margin_start(24)
        content.set_margin_end(24)
        content.set_margin_top(18)
        content.set_margin_bottom(24)
        if description:
            content.append(Gtk.Label(label=description, wrap=True, xalign=0))
        for field in fields:
            content.append(field)
        def response(_, result):
            if result == Gtk.ResponseType.ACCEPT:
                callback(dialog)
            else:
                dialog.destroy()
        dialog.connect('response', response)
        dialog.present()
        return dialog

    def build_appearance(self, box, data):
        self.appearance_data = data
        modes = self.section(box, None)
        from theme_engine import THEME_CATEGORIES, catalog

        theme = data['theme']
        theme_name = next((
            f"{family['title']} ({family['variants'][theme]})"
            for family in THEME_CATEGORIES.values() if theme in family['variants']
        ), None)
        if theme_name is None:
            theme_name = catalog(self.backend.state).get(theme, {}).get('name', theme.replace('_', ' ').title())

        def show_themes():
            from desktop_launch import launch
            self.submit(lambda: launch([str(kanso_paths.script_path('theme_picker.sh', repo=REPO))]), busy=False)

        self.row(modes, 'Desktop theme', theme_name, self.button('Show themes', show_themes),
                 aliases='desktop theme appearance themes switcher')
        mode = self.dropdown(['Light', 'Dark'], 0 if data['mode'] == 'light' else 1,
                             lambda index: self.change(lambda: self.backend.theme_change(data['theme'], ['light', 'dark'][index]), callback=self.appearance_changed))
        self.row(modes, 'Mode', '', mode, aliases='appearance dark light theme')
        self.row(modes, 'Automatic appearance', '', self.toggle(data['auto'], lambda value: self.change(lambda: self.backend.automatic_appearance(value), refresh=False)))
        self.row(modes, 'Sunrise & sunset location', '', self.button('Set location…', self.location_dialog))
        self.row(modes, 'Animations', '', self.toggle(data['animations'], lambda active: self.change(lambda: self.backend.animations(active), refresh=False)))
        self.row(modes, 'Text size', '', self.slider(round(data['text_scale']*100), lambda value: self.change(lambda: self.backend.text_scale(value), refresh=False), 100, 150))
        from settings_backend import WINDOW_RADIUS_MAX
        decorations = self.section(box, 'Window Effects')
        rounding = data['window_decorations']
        radius = self.slider(rounding['radius'], lambda value: self.change(
            lambda: self.backend.window_decorations_change(radius=value), refresh=False,
        ), minimum=1, maximum=WINDOW_RADIUS_MAX, suffix=' px')
        radius.set_sensitive(rounding['rounded'])

        def set_rounding(enabled):
            radius.set_sensitive(enabled)
            self.change(lambda: self.backend.window_decorations_change(rounded=enabled), refresh=False)

        self.row(decorations, 'Rounded corners', '', self.toggle(rounding['rounded'], set_rounding))
        self.row(decorations, 'Corner radius', '', radius, aliases='roundness window corners')
        self.row(decorations, 'Dim inactive windows', '', self.toggle(
            rounding.get('dim_inactive', False),
            lambda enabled: self.change(lambda: self.backend.window_dimming_change(enabled), refresh=False),
        ))
        effects = self.section(box, 'Surface effects')
        shell = self.backend.shell()
        strength = self.slider(shell['transparency'], lambda value: self.change(lambda: self.backend.shell_change(transparency=value), refresh=False, callback=lambda _: self.apply_style()), minimum=0, maximum=70, suffix='%')
        strength.set_sensitive(shell['translucent'])
        blur = self.slider(shell['blur_size'], lambda value: self.change(lambda: self.backend.shell_change(blur_size=value), refresh=False, callback=lambda _: self.apply_style()), minimum=0, maximum=20, suffix='')
        blur.set_sensitive(shell['translucent'])
        self.row(effects, 'Translucent backgrounds', '', self.toggle(
            shell['translucent'],
            lambda value: (
                strength.set_sensitive(value),
                blur.set_sensitive(value),
                self.change(lambda: self.backend.shell_change(translucent=value), refresh=False, callback=lambda _: self.apply_style()),
            ),
        ))
        effects_advanced = self.advanced(effects, 'Transparency & blur levels', standalone=False)
        self.row(effects_advanced, 'Shell & terminal transparency', '', strength, aliases='opacity transparent translucent shell terminal bar')
        self.row(effects_advanced, 'Background blur', '', blur, aliases='blur strength radius softness transparent')
        # Icons section — OS-wide dynamic icon tinting (Match Theme / Monochrome / Custom Tint / WhiteSur)
        from render_icon_theme import CURATED_SWATCHES, DEFAULTS as ICON_DEFAULTS
        icon_style = dict(ICON_DEFAULTS)
        if isinstance(data.get('icon_style'), dict):
            icon_style.update(data['icon_style'])
        icons_section = self.section(box, 'Icons')
        icon_mode_keys = ('match_theme', 'monochrome', 'custom', 'whitesur')
        icon_mode_labels = ['Match theme', 'Monochrome', 'Custom tint', 'WhiteSur']
        shape_keys = ('auto', 'squircle', 'circle')
        shape_labels = ['Auto', 'Squircle', 'Circle']

        tint_row_holder = []
        shape_adv_holder = []
        swatch_buttons = {}
        hex_entry = Gtk.Entry(text=icon_style['tint_color'], max_length=7, width_chars=9)
        hex_entry.set_valign(Gtk.Align.CENTER)
        hex_entry.update_property([Gtk.AccessibleProperty.LABEL], ['Custom icon tint hex color'])

        def sync_swatch_selection(selected_hex):
            norm = str(selected_hex).lower()
            for hex_val, btn in swatch_buttons.items():
                if hex_val == norm:
                    btn.add_css_class('selected')
                else:
                    btn.remove_css_class('selected')

        def on_icon_applied(_result=None):
            self.apply_style()

        def apply_icon_update(**changes):
            icon_style.update(changes)
            data['icon_style'] = dict(icon_style)
            is_custom = icon_style['mode'] == 'custom'
            is_whitesur = icon_style['mode'] == 'whitesur'
            for w in tint_row_holder:
                w.set_visible(is_custom)
            for w in shape_adv_holder:
                w.set_visible(not is_whitesur)
            if 'tint_color' in changes:
                if hex_entry.get_text().lower() != icon_style['tint_color']:
                    hex_entry.set_text(icon_style['tint_color'])
                sync_swatch_selection(icon_style['tint_color'])
            self.change(lambda: self.backend.icon_style_change(**changes), refresh=False, callback=on_icon_applied)

        mode_seg = self.segmented(
            icon_mode_labels,
            icon_mode_keys.index(icon_style['mode']) if icon_style['mode'] in icon_mode_keys else 0,
            lambda idx: apply_icon_update(mode=icon_mode_keys[idx]),
        )
        self.row(icons_section, 'Icon style', '', mode_seg, aliases='icons tint color monochrome whitesur pack')

        tint_controls = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        swatches_box = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
        for swatch_name, hex_val in CURATED_SWATCHES:
            sbtn = Gtk.Button()
            sbtn.add_css_class('icon-tint-swatch')
            sbtn.set_tooltip_text(f'{swatch_name} ({hex_val})')
            sbtn.update_property([Gtk.AccessibleProperty.LABEL], [f'{swatch_name} icon tint'])
            dot = Gtk.DrawingArea(content_width=22, content_height=22)
            rgba = Gdk.RGBA()
            rgba.parse(hex_val)
            def draw_tint(_, ctx, w, h, c=rgba):
                ctx.set_source_rgba(c.red, c.green, c.blue, 1.0)
                ctx.arc(w / 2, h / 2, min(w, h) / 2 - 1.5, 0, 6.284)
                ctx.fill_preserve()
                ctx.set_source_rgba(1.0, 1.0, 1.0, 0.30)
                ctx.set_line_width(1.1)
                ctx.stroke()
            dot.set_draw_func(draw_tint)
            sbtn.set_child(dot)
            sbtn.connect('clicked', lambda _, hv=hex_val: apply_icon_update(mode='custom', tint_color=hv))
            swatch_buttons[hex_val.lower()] = sbtn
            swatches_box.append(sbtn)
        sync_swatch_selection(icon_style['tint_color'])
        tint_controls.append(swatches_box)

        def commit_hex_entry(*_):
            candidate = hex_entry.get_text().strip()
            if not candidate.startswith('#'):
                candidate = '#' + candidate
            if re.fullmatch(r'#[0-9a-fA-F]{6}', candidate):
                apply_icon_update(mode='custom', tint_color=candidate.lower())

        hex_entry.connect('activate', commit_hex_entry)
        tint_controls.append(hex_entry)

        def pick_custom_tint():
            dialog = Gtk.ColorDialog(title='Custom icon tint', with_alpha=False)
            color = Gdk.RGBA()
            color.parse(icon_style['tint_color'])
            def selected(chooser, result):
                try:
                    rgba = chooser.choose_rgba_finish(result)
                except GLib.Error:
                    return
                picked = '#' + ''.join(f'{round(ch * 255):02x}' for ch in (rgba.red, rgba.green, rgba.blue))
                apply_icon_update(mode='custom', tint_color=picked)
            dialog.choose_rgba(self.window, color, None, selected)

        tint_controls.append(self.button('Pick…', pick_custom_tint))
        tint_row = self.row(icons_section, 'Tint color', '', tint_controls, aliases='icon tint custom hex color swatch')
        tint_sep = tint_row.get_prev_sibling()
        if isinstance(tint_sep, Gtk.Separator):
            tint_row_holder.append(tint_sep)
        tint_row_holder.append(tint_row)
        for w in tint_row_holder:
            w.set_visible(icon_style['mode'] == 'custom')

        icons_advanced = self.advanced(icons_section, 'Icon shape', standalone=False)
        shape_seg = self.segmented(
            shape_labels,
            shape_keys.index(icon_style['shape']) if icon_style['shape'] in shape_keys else 0,
            lambda idx: apply_icon_update(shape=shape_keys[idx]),
        )
        self.row(icons_advanced, 'Plate shape', '', shape_seg, aliases='icon shape circle squircle plate')
        adv_container = icons_advanced.get_parent()
        if adv_container is not None:
            adv_sep = adv_container.get_prev_sibling()
            if isinstance(adv_sep, Gtk.Separator):
                shape_adv_holder.append(adv_sep)
            shape_adv_holder.append(adv_container)
        for w in shape_adv_holder:
            w.set_visible(icon_style['mode'] != 'whitesur')
        wallpaper = self.section(box, 'Background')
        from live_wallpaper import validate as wallpaper_settings
        video = wallpaper_settings(self.backend.preferences.read().get('wallpaper', {}))
        source_file = self.backend.state / 'wallpaper-source'
        wallpaper_source = source_file.read_text().strip() if source_file.is_file() else ''
        theme_dirs = (
            str((kanso_paths.themes_dir(repo=REPO) / data['theme']).resolve()),
            str((self.backend.state / 'themes' / data['theme']).resolve()),
        )
        is_custom_wallpaper = bool(video['enabled']) or (
            bool(wallpaper_source)
            and not any(wallpaper_source.startswith(td + '/') for td in theme_dirs)
        )
        wallpaper_controls = Gtk.Box(spacing=8)
        if is_custom_wallpaper:
            from settings_backend import run as run_cmd
            reset_btn = self.button(
                'Reset',
                lambda: self.change(
                    lambda: run_cmd(str(kanso_paths.script_path('switch_theme.sh', repo=REPO)), '--reset-wallpaper', data['theme'], '--mode', data['mode'], timeout=45),
                    callback=self.appearance_changed,
                ),
            )
            reset_btn.set_tooltip_text('Reset wallpaper to theme default')
            wallpaper_controls.append(reset_btn)
        wallpaper_controls.append(self.button('Choose…', self.choose_wallpaper))
        live_status = (data.get('live_wallpaper') or '').strip()
        if video['enabled']:
            wallpaper_detail = Path(video['path']).name + (f' · {live_status}' if live_status and live_status != 'Off' else '')
        else:
            wallpaper_detail = 'Images, animated GIFs, WebP, or standard videos.'
        self.row(wallpaper, 'Wallpaper', wallpaper_detail, wallpaper_controls, aliases='wallpaper background image gif video live')
        transitions = [
            ('grow', 'Grow'),
            ('wipe-left', 'Wipe left'),
            ('wipe-right', 'Wipe right'),
            ('wipe-up', 'Wipe up'),
            ('wipe-down', 'Wipe down'),
            ('fade', 'Fade'),
            ('outer', 'Outer'),
            ('wave', 'Wave'),
            ('none', 'None'),
            ('random', 'Random'),
        ]
        transition_file = self.backend.state / 'wallpaper-transition'
        current_transition = transition_file.read_text().strip() if transition_file.is_file() else 'grow'
        transition_index = next((i for i, (key, _) in enumerate(transitions) if key == current_transition), 0)
        def set_transition(index):
            key = transitions[index][0]
            def save():
                self.backend.state.mkdir(parents=True, exist_ok=True)
                transition_file.write_text(key + '\n')
            self.change(save, refresh=False)
        self.row(wallpaper, 'Wallpaper transition', 'Animation used by awww when switching wallpapers.',
                 self.dropdown([label for _, label in transitions], transition_index, set_transition),
                 aliases='wallpaper transition animation awww wipe fade grow wave')
        if data.get('ambient_enabled'):
            styles = list(AMBIENT_STYLES)
            self.row(wallpaper, 'Ambient style', control=self.dropdown(
                list(AMBIENT_STYLES.values()), styles.index(data['ambient_style']),
                lambda index: self.change(lambda: self.backend.record('ambient_style', styles[index]), refresh=False),
            ), aliases='screen saver screensaver clock dvd aurora desktop blur')
        from theme_engine import FLEX_STARTER_DARK
        flex_controls = Gtk.Box(spacing=8)
        flex_controls.append(self.button('Use starter', lambda: self.change(
            lambda: self.backend.flex_theme(FLEX_STARTER_DARK), callback=self.appearance_changed,
        )))
        flex_controls.append(self.button('Create from image…', self.create_flex))
        self.row(wallpaper, 'Flex theme', 'Generate light and dark palettes from your wallpaper.', flex_controls)
        if video['enabled']:
            def battery_pause(value):
                def apply():
                    self.backend.record('wallpaper', {**video, 'pause_on_battery': value})
                    if video['enabled']:
                        from settings_backend import run
                        run('systemctl', '--user', 'restart', 'kanso-live-wallpaper.service')
                self.change(apply, refresh=False)
            self.row(wallpaper, 'Pause video on battery', 'The still image also remains available on lock and login screens.', self.toggle(video['pause_on_battery'], battery_pause))
        try:
            target = self.backend.state / 'current-wallpaper'
            if target.is_file():
                stat = target.stat()
                cache_key = (str(target.resolve()), stat.st_mtime_ns, stat.st_size)
                if self._wallpaper_cache[0] == cache_key and self._wallpaper_cache[1] is not None:
                    picture = Gtk.Picture.new_for_paintable(self._wallpaper_cache[1])
                else:
                    from gi.repository import GdkPixbuf
                    pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(target), 720, 360, True)
                    texture = Gdk.Texture.new_for_pixbuf(pixbuf)
                    self._wallpaper_cache = (cache_key, texture)
                    picture = Gtk.Picture.new_for_paintable(texture)
                picture.set_content_fit(Gtk.ContentFit.COVER)
                picture.set_size_request(-1, 180)
                picture.set_can_shrink(True)
                wallpaper.append(picture)
        except Exception:
            pass

    def change_distro_name(self):
        current = self.backend.preferences.read().get('appearance', {}).get('distro_name', '')
        entry = Gtk.Entry(text=current, max_length=40)
        def save(dialog):
            name = entry.get_text().strip()
            dialog.destroy()
            self.page_cache.pop('appearance', None)
            self.change(lambda: self.backend.startup_options(distro_name=name))
        self.dialog('Desktop name', 'Save', [entry], save, 'Shown in System and on the login screen. Leave blank to use the default name.')

    def update_navigation_icons(self, shell=None):
        if getattr(self, 'backup_only', False) or not getattr(self, 'navigation_icons', None):
            return
        from shell_icons import gicon
        from shell_preferences import DEFAULTS, launcher_gicon

        if shell is not None:
            self._bar_icon_preferences = shell
        elif not hasattr(self, '_bar_icon_preferences'):
            try:
                self._bar_icon_preferences = self.backend.shell()
            except (SettingsError, ValueError):
                self._bar_icon_preferences = DEFAULTS
        launcher = self.navigation_icons.get('shell')
        if launcher is not None:
            launcher.set_from_gicon(launcher_gicon(self._bar_icon_preferences, self.palette))
        for key, _label, name, _aliases in PAGES:
            if key in {'network', 'bluetooth', 'notifications', 'sound'}:
                self.navigation_icons[key].set_from_gicon(gicon(name, self.palette))

    def appearance_changed(self, _):
        self.apply_style()
        self.show_page('appearance', preserve_scroll=True)

    def _dialog_status_row(self):
        box = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        spinner = self.make_spinner(size=16, tone='primary', spinning=False)
        spinner.set_visible(False)
        spinner.add_css_class('row-loading-spinner')
        label = Gtk.Label(wrap=True, xalign=0, hexpand=True)
        box.append(spinner)
        box.append(label)
        def set_busy(busy, text=''):
            spinner.set_visible(busy)
            if busy:
                spinner.start()
            else:
                spinner.stop()
            if text is not None:
                label.set_text(text)
        return box, label, set_busy

    def location_dialog(self):
        latitude = Gtk.Entry(placeholder_text='Latitude (−90 to 90)')
        longitude = Gtk.Entry(placeholder_text='Longitude (−180 to 180)')
        status_row, feedback, set_busy = self._dialog_status_row()
        try:
            from appearance_scheduler import load_coordinates
            lat, lon, _ = load_coordinates()
            latitude.set_text(str(lat))
            longitude.set_text(str(lon))
        except ValueError:
            pass
        def save(dialog):
            lat, lon = latitude.get_text(), longitude.get_text()
            dialog.set_sensitive(False)
            set_busy(True, 'Saving location…')
            self.submit(lambda: self.backend.location(lat, lon), lambda _: dialog.destroy(),
                        lambda problem: (dialog.set_sensitive(True), set_busy(False, str(problem))), busy=False)
        self.dialog('Sunrise & sunset location', 'Save', [latitude, longitude, status_row], save,
                    'Enter coordinates for your area. They stay in your private local configuration and are not published with Kanso OS.')

    def create_flex(self):
        picker = Gtk.FileChooserNative(title='Choose a Flex wallpaper', transient_for=self.window, action=Gtk.FileChooserAction.OPEN)
        images = Gtk.FileFilter(); images.set_name('Images')
        for mime in ('image/jpeg', 'image/png', 'image/webp'):
            images.add_mime_type(mime)
        picker.add_filter(images)
        def selected(_, response):
            if response == Gtk.ResponseType.ACCEPT and picker.get_file():
                path = picker.get_file().get_path()
                engine = self.dropdown(['Built-in color extraction', 'Matugen (optional)'], 0, lambda _: None)
                accent = Gtk.Entry(placeholder_text='Optional accent override: #RRGGBB')
                preview = Gtk.Box(spacing=8)
                status_row, feedback, set_busy = self._dialog_status_row()
                def prepare():
                    from theme_engine import flex_document
                    selected_engine = ['builtin', 'matugen'][engine.get_selected()]
                    selected_accent = accent.get_text().strip() or None
                    set_busy(True, 'Generating palette preview…')
                    self.submit(lambda: flex_document(path, selected_engine, selected_accent), show, lambda error: set_busy(False, str(error)), source=preview_btn)
                def show(document):
                    set_busy(False, 'Both palettes passed contrast checks.')
                    while preview.get_first_child():
                        preview.remove(preview.get_first_child())
                    for mode in ('light', 'dark'):
                        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
                        column.append(Gtk.Label(label=mode.title()))
                        colors = Gtk.Box(spacing=4)
                        for role in ('bg', 'surface', 'primary', 'fg'):
                            area = Gtk.DrawingArea(content_width=32, content_height=32)
                            rgba = Gdk.RGBA(); rgba.parse(document['palettes'][mode][role])
                            def draw(_, cr, w, h, color=rgba):
                                cr.set_source_rgba(color.red, color.green, color.blue, 1); cr.rectangle(0, 0, w, h); cr.fill()
                            area.set_draw_func(draw); colors.append(area)
                        column.append(colors); preview.append(column)
                preview_btn = self.button('Preview palette', prepare)
                fields = [engine, accent, preview_btn, preview, status_row]
                def apply(dialog):
                    dialog.set_sensitive(False)
                    set_busy(True, 'Applying Flex theme…')
                    selected_engine = ['builtin', 'matugen'][engine.get_selected()]
                    selected_accent = accent.get_text().strip() or None
                    self.submit(lambda: self.backend.flex_theme(path, selected_engine, selected_accent),
                                lambda _: (dialog.destroy(), self.appearance_changed(None), self.show_page('appearance')),
                                lambda error: (dialog.set_sensitive(True), set_busy(False, str(error))), busy=False)
                self.dialog('Create Flex theme', 'Apply', fields, apply, 'Preview both palettes before applying. Flex follows your next wallpaper selection. Matugen must be installed separately.')
            picker.destroy()
        picker.connect('response', selected); picker.show()

    def install_live_wallpaper_support(self):
        helper = shutil.which('yay') or shutil.which('paru')
        terminal = shutil.which('kitty') or shutil.which('foot') or shutil.which('alacritty')
        def start(dialog):
            dialog.destroy()
            if not helper:
                self.notice('Install ffmpeg and mpvpaper with your AUR helper (for example: yay -S --needed ffmpeg mpvpaper).')
                return
            if not terminal:
                self.notice(f'Run in a terminal: {Path(helper).name} -S --needed ffmpeg mpvpaper')
                return
            subprocess.Popen([terminal, '-e', 'bash', '-lc', f'{Path(helper).name} -S --needed ffmpeg mpvpaper; echo; read -n 1 -s -r -p "Press any key to close..."'])
            self.notice('Opened terminal to install ffmpeg and mpvpaper. Refresh Settings once finished.')
        self.dialog(
            'Install live wallpaper support',
            'Install',
            [],
            start,
            'Installs ffmpeg and mpvpaper so local video files (.mp4, .webm, .mkv, .mov) can play as wallpapers. Real videos switch from awww to mpvpaper while active; animated GIFs and WebP already work with awww.',
        )

    def choose_wallpaper(self):
        chooser = Gtk.FileChooserNative(title='Choose wallpaper', transient_for=self.window,
                                       action=Gtk.FileChooserAction.OPEN, accept_label='Apply', cancel_label='Cancel')
        media = Gtk.FileFilter()
        media.set_name('Images, GIFs & Videos')
        for mime in ('image/jpeg', 'image/png', 'image/webp', 'image/gif', 'video/mp4', 'video/webm', 'video/x-matroska', 'video/quicktime'):
            media.add_mime_type(mime)
        chooser.add_filter(media)
        def selected(_, response):
            if response == Gtk.ResponseType.ACCEPT and chooser.get_file():
                from settings_backend import run
                filename = chooser.get_file().get_path()
                is_video = Path(filename).suffix.lower() in {'.mp4', '.webm', '.mkv', '.mov'}
                if is_video and not (shutil.which('mpvpaper') and shutil.which('ffmpeg')):
                    chooser.destroy()
                    self.install_live_wallpaper_support()
                    return
                def done(_=None):
                    self.appearance_changed()
                    if is_video:
                        self.notice('Video wallpaper active (switched from awww to mpvpaper).')
                self.change(lambda: run(str(kanso_paths.script_path('switch_wallpaper.sh', repo=REPO)), filename, timeout=45), callback=done)
            chooser.destroy()
        chooser.connect('response', selected)
        chooser.show()

    def build_sound(self, box, data):
        for key, title, kind in (('outputs', 'Output', 'sink'), ('inputs', 'Input', 'source')):
            card = self.section(box, title)
            devices = data.get(key, [])
            if not devices:
                self.row(card, 'No device available', 'Connect an audio device; it will appear here automatically.')
                continue
            selected = next((i for i, item in enumerate(devices) if item.get('default')), 0)
            device = devices[selected]
            self.row(card, 'Device', control=self.dropdown([item.get('name') or 'Audio device' for item in devices], selected,
                       lambda i, k=kind, items=devices: self.change(lambda: self.backend.audio_change(k, 'default', items[i]['id'], None))))
            self.row(card, 'Volume' if kind == 'sink' else 'Microphone level', control=self.slider(min(100, device.get('volume', 0)),
                       lambda value, k=kind, target=device.get('id', ''): self.change(lambda: self.backend.audio_change(k, 'volume', target, value), refresh=False)))
            self.row(card, 'Mute' if kind == 'sink' else 'Mute microphone', control=self.toggle(device.get('mute', False),
                       lambda value, k=kind, target=device.get('id', ''): self.change(lambda: self.backend.audio_change(k, 'mute', target, value), refresh=False)))
            ports = device.get('ports') or []
            if isinstance(ports, dict):
                ports = [{'name': name, **(details if isinstance(details, dict) else {})} for name, details in ports.items()]
            elif isinstance(ports, list):
                ports = [p if isinstance(p, dict) else {'name': str(p), 'description': str(p)} for p in ports if p is not None]
            else:
                ports = []
            if len(ports) > 1:
                index = next((i for i, port in enumerate(ports) if port.get('name') == device.get('port')), 0)
                labels = [str(port.get('description') or port.get('name') or 'Port') for port in ports]
                self.row(card, 'Connector', control=self.dropdown(labels, index,
                           lambda i, k=kind, target=device.get('id', ''), items=ports: self.change(lambda: self.backend.audio_change(k, 'port', target, items[i].get('name', '')), refresh=False)))
        apps = self.section(box, 'Application volume')
        if not data.get('apps'):
            self.row(apps, 'No apps are playing sound')
        for app in data.get('apps', []):
            self.row(apps, app.get('name') or 'Application', control=self.slider(min(100, app.get('volume', 0)), lambda value, target=app.get('id', ''): self.change(lambda: self.backend.audio_change('sink-input', 'volume', target, value), refresh=False)))

    def build_network(self, box, data):
        airplane = data['airplane']
        airplane_on = airplane['enabled']
        if airplane['available']:
            def set_airplane(enabled):
                def apply():
                    state = self.backend.airplane_mode(enabled)
                    if not state['changed']:
                        raise SettingsError('Some wireless radios did not change.')
                self.change(apply)

            wireless = self.section(box, 'Wireless')
            self.row(wireless, 'Airplane mode', control=self.toggle(airplane_on, set_airplane))
        elif airplane.get('reason'):
            self.row(self.section(box, 'Wireless'), 'Airplane mode unavailable', airplane['reason'])

        card = self.section(box, 'Connections')
        visible_devices = 0
        for device in data['devices']:
            dev_type = device['type']
            dev_state = device['state']
            if (
                dev_type in {'loopback', 'tun', 'tap', 'bridge', 'wifi-p2p', 'dummy', 'veth'}
                or dev_state == 'unmanaged'
                or (dev_state.startswith('connected (externally)') and dev_type not in {'wifi', 'ethernet', 'gsm', 'cdma'})
                or (airplane_on and dev_type in {'wifi', 'wifi-p2p', 'gsm', 'cdma'})
            ):
                continue
            visible_devices += 1
            active = dev_state == 'connected'
            controls = self.button('Disconnect', lambda name=device['device']: self.change(lambda: self.backend.network_disconnect(name))) if active else None
            self.row(card, device['connection'] if active else {'wifi': 'Wi-Fi', 'ethernet': 'Ethernet'}.get(dev_type, device['device']), dev_state.replace('-', ' ').capitalize(), controls)
        if not visible_devices:
            self.row(card, 'No active connections')
        if data['wireless']:
            wifi = self.section(box, 'Wi-Fi')
            if airplane_on:
                self.row(wifi, 'Wi-Fi is off in airplane mode')
            else:
                self.row(wifi, 'Wi-Fi', control=self.toggle(data['enabled'], lambda value: self.change(lambda: self.backend.wifi_enabled(value))))
            if data['enabled'] and not airplane_on and any(device['type'] == 'wifi' for device in data['devices']):
                self.row(wifi, 'Nearby networks', control=self.button('Scan', lambda: self.change(self.backend.wifi_scan)))
                for network in data['networks']:
                    detail = f"{network['signal']}% signal · " + ('Secured' if network['security'] else 'Open network')
                    row = self.row(wifi, network['ssid'], detail,
                                   Gtk.Label(label='Connected') if network['active'] else self.button('Connect', lambda n=network: self.connect_wifi(n)))
                    if network['active']:
                        row.add_css_class('connected')
                if not data['networks']:
                    self.row(wifi, 'No networks found', 'Choose Scan to search for nearby networks.')
                self.row(wifi, 'Hidden network', 'Join a network that does not broadcast its name.', self.button('Join…', lambda: self.hidden_wifi(data)))
        saved = self.section(box, 'Saved networks & VPN')
        self.row(saved, 'Add VPN', 'Import a configuration from your VPN provider.', self.button('Import…', self.import_vpn))
        for profile in data['profiles']:
            if profile['type'] in {'loopback', 'bridge'}:
                continue
            actions = Gtk.Box(spacing=8)
            actions.append(self.button('Details…', lambda p=profile: self.connection_dialog(p)))
            if not profile['device'] and not (airplane_on and profile['type'] in {'802-11-wireless', 'gsm', 'cdma'}):
                actions.append(self.button('Connect', lambda p=profile: self.change(lambda: self.backend.connection_activate(p['uuid']))))
            self.row(saved, profile['name'], 'VPN' if profile['type'] == 'vpn' else 'Saved connection', actions)
        if not data['profiles']:
            self.row(saved, 'No saved connections')

    def hidden_wifi(self, data):
        ssid = Gtk.Entry(placeholder_text='Network name')
        password = Gtk.PasswordEntry(show_peek_icon=True, placeholder_text='Password (leave blank for an open network)')
        status_row, feedback, set_busy = self._dialog_status_row()
        device = next(item['device'] for item in data['devices'] if item['type'] == 'wifi')
        def connect(dialog):
            name, secret = ssid.get_text(), password.get_text()
            dialog.set_sensitive(False)
            set_busy(True, 'Connecting…')
            self.submit(lambda: self.backend.wifi_hidden(name, device, secret),
                        lambda _: (dialog.destroy(), self.show_page('network')),
                        lambda problem: (dialog.set_sensitive(True), set_busy(False, str(problem))), busy=False)
        self.dialog('Join hidden network', 'Connect', [ssid, password, status_row], connect)

    def import_vpn(self):
        chooser = Gtk.FileChooserNative(title='Import VPN configuration', transient_for=self.window,
                                       action=Gtk.FileChooserAction.OPEN, accept_label='Import', cancel_label='Cancel')
        file_filter = Gtk.FileFilter()
        file_filter.set_name('OpenVPN (.ovpn) or WireGuard (.conf)')
        file_filter.add_pattern('*.ovpn')
        file_filter.add_pattern('*.conf')
        chooser.add_filter(file_filter)
        def selected(_, response):
            if response == Gtk.ResponseType.ACCEPT and chooser.get_file():
                filename = chooser.get_file().get_path()
                kind = 'openvpn' if filename.lower().endswith('.ovpn') else 'wireguard'
                self.change(lambda: self.backend.vpn_import(filename, kind))
            chooser.destroy()
        chooser.connect('response', selected)
        chooser.show()

    def connect_wifi(self, network):
        if not network['security']:
            self.change(lambda: self.backend.wifi_connect(network))
            return
        password = Gtk.PasswordEntry(show_peek_icon=True, placeholder_text='Network password')
        status_row, feedback, set_busy = self._dialog_status_row()
        def connect(dialog):
            secret = password.get_text()
            dialog.set_sensitive(False)
            set_busy(True, 'Connecting…')
            def connected(_):
                dialog.destroy()
                self.show_page('network')
            def failed(problem):
                dialog.set_sensitive(True)
                set_busy(False, str(problem))
            self.submit(lambda: self.backend.wifi_connect(network, secret), connected, failed, busy=False)
        self.dialog('Connect to ' + network['ssid'], 'Connect', [password, status_row], connect,
                    'Enter the Wi-Fi password. It is saved by NetworkManager for future connections.')
        password.grab_focus()

    def connection_dialog(self, profile):
        def loaded(data):
            method = self.dropdown(['Automatic (DHCP)', 'Manual'], 1 if data['ipv4.method'] == 'manual' else 0, lambda _: None)
            address = Gtk.Entry(text=data['ipv4.addresses'], placeholder_text='IP address / prefix, e.g. 192.168.1.10/24')
            gateway = Gtk.Entry(text=data['ipv4.gateway'], placeholder_text='Gateway')
            dns = Gtk.Entry(text=data['ipv4.dns'], placeholder_text='DNS servers, separated by commas')
            auto = Gtk.CheckButton(label='Connect automatically', active=data['connection.autoconnect'] == 'yes')
            status_row, feedback, set_busy = self._dialog_status_row()
            def saved(dialog):
                selected_method = 'manual' if method.get_selected() else 'auto'
                selected_address, selected_gateway, selected_dns = address.get_text(), gateway.get_text(), dns.get_text()
                selected_auto = auto.get_active()
                dialog.set_sensitive(False)
                set_busy(True, 'Saving connection…')
                self.submit(lambda: self.backend.connection_update(profile['uuid'], selected_method, selected_address, selected_gateway, selected_dns, selected_auto),
                            lambda _: (dialog.destroy(), self.notice('Connection settings saved. Reconnect to apply them.')),
                            lambda problem: (dialog.set_sensitive(True), set_busy(False, str(problem))), busy=False)
            self.dialog(profile['name'], 'Save', [method, address, gateway, dns, auto, status_row], saved,
                        'IPv4 addressing and DNS. Changes apply the next time this connection starts.')
        self.submit(lambda: self.backend.connection_details(profile['uuid']), loaded)

    def build_bluetooth(self, box, data):
        if not data['adapters']:
            self.row(self.section(box, 'Bluetooth'), 'No Bluetooth adapter found', 'Connect a Bluetooth adapter to use this page.')
            return
        adapter = data['adapters'][0]
        card = self.section(box, 'Bluetooth')
        self.row(card, 'Bluetooth', control=self.toggle(adapter.get('Powered'), lambda value: self.change(lambda: self.backend.bluetooth_power(adapter['path'], value))))
        if not adapter.get('Powered'):
            self.row(card, 'Bluetooth is off', 'Turn it on to connect devices.')
            return
        scan_controls = Gtk.Box(spacing=10, valign=Gtk.Align.CENTER)
        if self.scan_adapter:
            scan_spinner = self.make_spinner(size=16, tone='primary', spinning=True)
            scan_spinner.add_css_class('row-loading-spinner')
            scan_controls.append(scan_spinner)
        scan_controls.append(self.button('Stop searching' if self.scan_adapter else 'Search', lambda: self.bluetooth_scan(adapter)))
        self.row(card, 'Nearby devices', 'Make your device discoverable to find it here.', scan_controls)
        devices = self.section(box, 'Devices')
        for device in data['devices']:
            actions = Gtk.Box(spacing=8)
            connected = device.get('Connected', False)
            paired = device.get('Paired', False)
            actions.append(self.button('Disconnect' if connected else 'Connect' if paired else 'Pair', lambda d=device, op='Disconnect' if connected else 'Connect' if paired else 'Pair': self.bluetooth_action(d, op)))
            if paired:
                forget = Gtk.Button(label='Forget…')
                forget.set_tooltip_text('Forget device')
                forget.connect('clicked', lambda _, d=device: self.forget_bluetooth(d))
                actions.append(forget)
            row = self.row(devices, device.get('Alias', device.get('Address', 'Bluetooth device')), 'Connected' if connected else 'Paired · ready to reconnect' if paired else 'Available', actions)
            if connected or paired:
                row.add_css_class('connected' if connected else 'paired')
        if not data['devices']:
            self.row(devices, 'No devices found', 'Choose Search, then put your device in pairing mode.')

    def bluetooth_scan(self, adapter):
        method = 'StopDiscovery' if self.scan_adapter else 'StartDiscovery'
        self.scan_adapter = adapter['path'] if method == 'StartDiscovery' else None
        self.change(lambda: self.backend.bluez_call(adapter['path'], 'org.bluez.Adapter1', method))
        if method == 'StartDiscovery' and self.scan_timer is None:
            self.scan_timer = GLib.timeout_add_seconds(4, self.refresh_scan)

    def refresh_scan(self):
        if not self.scan_adapter:
            self.scan_timer = None
            return GLib.SOURCE_REMOVE
        if self.page == 'bluetooth' and not self.busy:
            self.show_page('bluetooth')
        return GLib.SOURCE_CONTINUE

    def bluetooth_action(self, device, operation):
        self.pairing_device = device.get('Alias', 'Bluetooth device')
        if operation == 'Pair' and self.agent is None:
            try:
                self.agent = BluetoothAgent(self)
            except Exception as problem:
                self.notice(str(problem), error=True)
                return
        self.change(lambda: self.backend.bluetooth_device(device['path'], operation))

    def forget_bluetooth(self, device):
        self.dialog('Forget ' + device.get('Alias', 'device') + '?', 'Forget', [],
                    lambda dialog: (dialog.destroy(), self.change(lambda: self.backend.bluetooth_device(device['path'], 'Remove'))),
                    'You will need to pair this device again to use it.')

    def build_displays(self, box, data):
        self.display_data = data
        self.display_layout_editing = False
        active_monitors = [monitor for monitor in data['monitors'] if not monitor.get('disabled')]
        if active_monitors:
            from settings_display_layout import build_layout
            build_layout(self, box, active_monitors)
        built_in = next((monitor for monitor in active_monitors
                         if monitor['name'].startswith(('eDP-', 'LVDS-', 'DSI-'))), None)
        for monitor in data['monitors']:
            if monitor.get('disabled'):
                card = self.section(box, self.backend.display_name(monitor))
                self.row(card, 'Display is off', control=self.button('Enable', lambda m=monitor: self.preview_display({m['name']: f"{m['name']},preferred,auto,1"}, [f"{m['name']},disable"])))
                continue
            if monitor is built_in and data['brightness'] is not None:
                brightness = self.section(box, 'Brightness')
                self.row(brightness, 'Built-in display', control=self.slider(
                    max(5, data['brightness']),
                    lambda value: self.change(lambda: self.backend.brightness_change(value), refresh=False),
                    minimum=5,
                ))
            card = self.section(box, self.backend.display_name(monitor))
            choices = monitor.get('availableModes', [])
            current = f"{monitor['width']} × {monitor['height']} · {monitor['refreshRate']:g} Hz"
            modes = ['Preferred', *choices]
            matching = [(i + 1, abs(float(mode.split('@')[1].rstrip('Hz')) - monitor['refreshRate']))
                        for i, mode in enumerate(choices) if mode.startswith(f"{monitor['width']}x{monitor['height']}@")]
            selected = min(matching, key=lambda item: item[1], default=(0, 0))[0]
            mode = self.dropdown([value.replace('x', ' × ').replace('@', ' · ').replace('Hz', ' Hz') for value in modes], selected, lambda _: None)
            scales = ['50%', '75%', '100%', '125%', '150%', '175%', '200%']
            numbers = ['0.5', '0.75', '1', '1.25', '1.5', '1.75', '2']
            if all(abs(float(number)-monitor['scale']) > .005 for number in numbers):
                scales.append(f"{monitor['scale']*100:g}%")
                numbers.append(f"{monitor['scale']:g}")
            scale = self.dropdown(scales, min(range(len(numbers)), key=lambda i: abs(float(numbers[i]) - monitor['scale'])), lambda _: None)
            rotations = ['Landscape', 'Portrait right', 'Landscape flipped', 'Portrait left']
            rotation = self.dropdown(rotations, monitor.get('transform', 0) if monitor.get('transform', 0) < 4 else 0, lambda _: None)
            self.row(card, 'Resolution & refresh rate', current, mode)
            self.row(card, 'Scale', '', scale)
            self.row(card, 'Orientation', control=rotation)
            def apply(m=monitor, md=mode, sc=scale, rt=rotation, choices=choices, numbers=numbers):
                rule = self.backend.display_rule(m, 'preferred' if md.get_selected() == 0 else choices[md.get_selected()-1], numbers[sc.get_selected()], f"{m['x']}x{m['y']}", rt.get_selected())
                original = f"{m['name']},{m['width']}x{m['height']}@{m['refreshRate']},{m['x']}x{m['y']},{m['scale']},transform,{m.get('transform',0)}"
                self.preview_display({m['name']: rule}, [original])
            self.row(card, 'Apply display settings', 'Changes revert automatically unless you keep them.', self.button('Apply', apply, True))
            if len(active_monitors) > 1:
                original = f"{monitor['name']},{monitor['width']}x{monitor['height']}@{monitor['refreshRate']},{monitor['x']}x{monitor['y']},{monitor['scale']},transform,{monitor.get('transform',0)}"
                self.row(card, 'Turn off this display', 'Your other display stays on.', self.button('Turn off…', lambda m=monitor, before=original: self.turn_off_display(m, before)))

            else:
                self.row(card, 'Keep this display on', 'This is your only active screen.')

    def turn_off_display(self, monitor, original):
        def confirmed(dialog):
            dialog.destroy()
            def checked():
                physical = [m for m in self.backend.displays()['monitors'] if not m.get('disabled') and m['name'] != monitor['name']]
                if not physical:
                    raise SettingsError('Connect another display before turning this one off.')
            self.submit(checked, lambda _: self.preview_display({monitor['name']: f"{monitor['name']},disable"}, [original]))
        self.dialog('Turn off ' + self.backend.display_name(monitor) + '?', 'Turn off', [], confirmed, 'Windows move to your other screen. The display turns back on after 20 seconds unless you keep the change.')

    def preview_display(self, rules, originals):
        fd, marker = tempfile.mkstemp(prefix='kanso-display-', suffix='.json')
        os.close(fd)
        atomic_write(Path(marker), json.dumps({'original': originals, 'confirmed': False}))
        subprocess.Popen([sys.executable, str(kanso_paths.script_path('settings_display_guard.py', repo=REPO)), marker], start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.display_pending = {'rules': rules, 'original': originals, 'marker': Path(marker), 'deadline': time.monotonic()+20}
        def failed(problem):
            self.revert_display(problem=str(problem))
        def apply():
            self.backend.display_apply_many(rules.values())
            return self.backend.display_wait_for_rules(rules)
        def applied(result):
            if self.display_pending:
                self.display_pending['rules'], notes = result
                self.confirm_display(notes)
        self.change(apply, callback=applied, on_error=failed)

    def confirm_display(self, notes=()):
        label = Gtk.Label(wrap=True, xalign=0)
        def keep(dialog):
            pending = self.display_pending
            if not pending or time.monotonic() >= pending['deadline'] or not pending['marker'].exists():
                dialog.destroy()
                self.revert_display()
                return
            try:
                atomic_write(pending['marker'], json.dumps({'original': pending['original'], 'confirmed': True}))
                self.backend.display_save_many(pending['rules'])
                self.display_pending = None
                dialog.destroy()
                self.show_page('displays')
            except Exception as problem:
                self.revert_display(dialog, problem=str(problem))
        dialog = self.dialog('Keep these display settings?', 'Keep changes', [label], keep, '\n'.join(notes))
        dialog.connect('response', lambda _, response: self.revert_display(dialog) if response != Gtk.ResponseType.ACCEPT else None)
        def tick():
            if not self.display_pending:
                return GLib.SOURCE_REMOVE
            remaining = max(0, round(self.display_pending['deadline']-time.monotonic()))
            label.set_text(f'The previous settings will be restored in {remaining} seconds.')
            if remaining == 0:
                self.revert_display(dialog)
                return GLib.SOURCE_REMOVE
            return GLib.SOURCE_CONTINUE
        tick()
        GLib.timeout_add_seconds(1, tick)

    def revert_display(self, dialog=None, close=False, problem=None):
        pending = self.display_pending
        self.display_pending = None
        if dialog:
            dialog.destroy()
        if pending:
            def restored(_):
                atomic_write(pending['marker'], json.dumps({'original': pending['original'], 'confirmed': True}))
                if close:
                    self.window.close()
                else:
                    self.show_page('displays')
                    if problem:
                        self.notice(problem + ' Previous settings restored.', error=True)
            self.submit(lambda: self.backend.display_apply_many(pending['original']), restored)

    def build_input(self, box, data):
        values = data['values']
        keyboard = self.section(box, 'Keyboard')
        layouts = xkb_layouts()
        current = values['input:kb_layout']
        if current not in [value for value, _ in layouts]:
            layouts.append((current, current))
        self.row(keyboard, 'Layout', control=self.dropdown([label for _, label in layouts], next(i for i, (value, _) in enumerate(layouts) if value == current),
                 lambda i: self.change(lambda: self.backend.preferences.input_change('input:kb_layout', layouts[i][0]), refresh=False), enable_search=True))
        switcher_layouts = ('grid', 'gallery')
        current_switcher = data.get('switcher_layout', 'grid')
        self.row(keyboard, 'Window switcher layout', control=self.dropdown(
            ['Grid', 'Gallery'], switcher_layouts.index(current_switcher) if current_switcher in switcher_layouts else 0,
            lambda i: self.change(lambda: self.backend.switcher_layout_change(switcher_layouts[i]), refresh=False)))
        keyboard_advanced = self.advanced(keyboard, 'Key repeat timing', standalone=False)
        self.row(keyboard_advanced, 'Repeat delay', 'Time before a held key starts repeating.', self.slider(values['input:repeat_delay'], lambda value: self.change(lambda: self.backend.preferences.input_change('input:repeat_delay', str(value)), refresh=False), 100, 1000, ' ms'))
        self.row(keyboard_advanced, 'Repeat speed', 'Characters per second while a key is held.', self.slider(values['input:repeat_rate'], lambda value: self.change(lambda: self.backend.preferences.input_change('input:repeat_rate', str(value)), refresh=False), 5, 80, ' /s'))
        from clipboard_store import AUTO_CLEAR_CHOICES, HISTORY_LIMIT_CHOICES, normalize_clipboard_settings
        clip = normalize_clipboard_settings(data.get('clipboard'))
        clipboard = self.section(box, 'Clipboard')
        self.row(
            clipboard,
            'Keep history after reboot',
            'Off (safer): kept in memory only, cleared on reboot except pins. On: saved to disk, where local apps or AI agents could read it.',
            self.toggle(
                clip['persist_history'],
                lambda active: self.change(
                    lambda: self.backend.clipboard_change(persist_history=active), refresh=False
                ),
            ),
        )
        limit_choices = list(HISTORY_LIMIT_CHOICES)
        if clip['max_entries'] not in limit_choices:
            limit_choices = sorted({*limit_choices, clip['max_entries']})
        self.row(
            clipboard,
            'History limit',
            'Maximum number of unpinned entries kept in history.',
            self.dropdown(
                [f'{count} entries' for count in limit_choices],
                limit_choices.index(clip['max_entries']),
                lambda i, choices=limit_choices: self.change(
                    lambda: self.backend.clipboard_change(max_entries=choices[i]), refresh=False
                ),
            ),
        )
        self.row(
            clipboard,
            'Ignore passwords and keys',
            'Skip password managers, private windows, and detected keys or seed phrases.',
            self.toggle(
                clip['filter_secrets'],
                lambda active: self.change(
                    lambda: self.backend.clipboard_change(filter_secrets=active), refresh=False
                ),
            ),
        )
        clear_choices = list(AUTO_CLEAR_CHOICES)
        if clip['auto_clear_secrets_s'] not in clear_choices:
            clear_choices = sorted({*clear_choices, clip['auto_clear_secrets_s']})
        clear_labels = [
            'Off' if sec == 0 else ('2 minutes' if sec == 120 else f'{sec} seconds')
            for sec in clear_choices
        ]
        self.row(
            clipboard,
            'Clear copied secrets',
            'Remove a detected secret from the active clipboard automatically.',
            self.dropdown(
                clear_labels,
                clear_choices.index(clip['auto_clear_secrets_s']),
                lambda i, choices=clear_choices: self.change(
                    lambda: self.backend.clipboard_change(auto_clear_secrets_s=choices[i]), refresh=False
                ),
            ),
        )
        self.row(
            clipboard,
            'Clear history on screen lock',
            'Remove unpinned entries when the screen locks. Pinned clips are kept.',
            self.toggle(
                clip['clear_on_lock'],
                lambda active: self.change(
                    lambda: self.backend.clipboard_change(clear_on_lock=active), refresh=False
                ),
            ),
        )
        clip_apps = self.advanced(clipboard, 'Excluded apps', standalone=False)
        apps_entry = Gtk.Entry(text=', '.join(clip['excluded_apps']))
        apps_entry.set_hexpand(True)
        apps_entry.set_placeholder_text('keepassxc, bitwarden, ledger, ...')
        apps_save = self.button(
            'Save',
            lambda: self.change(
                lambda: self.backend.clipboard_change(excluded_apps=apps_entry.get_text()), refresh=False
            ),
        )
        apps_entry.connect(
            'activate',
            lambda _w: self.change(
                lambda: self.backend.clipboard_change(excluded_apps=apps_entry.get_text()), refresh=False
            ),
        )
        apps_box = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        apps_box.set_size_request(280, -1)
        apps_box.append(apps_entry)
        apps_box.append(apps_save)
        self.row(
            clip_apps,
            'Ignored app classes',
            'Comma-separated window classes whose copies are never recorded.',
            apps_box,
        )
        pointer = self.section(box, 'Mouse & touchpad')
        self.row(pointer, 'Left-handed mouse', '', self.toggle(values['input:left_handed'], lambda active: self.change(lambda: self.backend.preferences.input_change('input:left_handed', 'true' if active else 'false'), refresh=False)))
        self.row(pointer, 'Pointer speed', '', self.slider(data['pointer']['speed'], lambda value: self.change(lambda: self.backend.pointer_change(speed=value), refresh=False), 5, 200))
        self.row(pointer, 'Pointer acceleration', 'Move farther when you move the mouse faster.', self.toggle(data['pointer']['acceleration'], lambda active: self.change(lambda: self.backend.pointer_change(acceleration=active), refresh=False)))
        for key, label, detail in (('natural_scroll', 'Natural scrolling', 'Move content in the same direction as your fingers.'), ('tap-to-click', 'Tap to click', 'Tap the touchpad instead of pressing it.'), ('disable_while_typing', 'Disable touchpad while typing', 'Avoid accidental pointer movement.')):
            option = 'input:touchpad:' + key
            self.row(pointer, label, detail, self.toggle(values[option], lambda active, k=option: self.change(lambda: self.backend.preferences.input_change(k, 'true' if active else 'false'), refresh=False)))
        shortcuts = self.section(box, 'Keyboard shortcuts')
        shell, search = self.search_field('Find a shortcut')
        shell.set_margin_start(18)
        shell.set_margin_end(18)
        shell.set_margin_top(14)
        shell.set_margin_bottom(8)
        shortcuts.append(shell)
        grouped = {}
        for entry in data['shortcuts']:
            grouped.setdefault(self._shortcut_category(entry), []).append(entry)
        category_order = (
            'Applications',
            'Windows',
            'Workspaces',
            'Media & audio',
            'Screenshots & display',
            'System',
        )
        groups = []
        for category in (*category_order, *(name for name in grouped if name not in category_order)):
            items = grouped.get(category)
            if not items:
                continue
            sep = Gtk.Separator()
            shortcuts.append(sep)
            disclosure = DisclosureSection(category, meta=f'{len(items)}', expanded=False)
            category_rows = []
            for entry in items:
                badge = self.button(entry.shortcut, lambda item=entry: self.edit_shortcut(item)) if entry.binding_id and not any(token in entry.shortcut for token in ('drag', 'Scroll')) else Gtk.Label(label=entry.shortcut)
                badge.add_css_class('shortcut')
                row = self.row(disclosure.content, entry.name, entry.detail, badge)
                category_rows.append((row, entry))
            shortcuts.append(disclosure)
            groups.append((sep, disclosure, category_rows))
        if groups:
            groups[-1][1].add_css_class('disclosure-tail')
        def filter_shortcuts(widget):
            words = widget.get_text().casefold().split()
            visible_disclosures = []
            for sep, disclosure, category_rows in groups:
                disclosure.remove_css_class('disclosure-tail')
                if not words:
                    for row, _ in category_rows:
                        row.set_visible(True)
                    sep.set_visible(True)
                    disclosure.set_visible(True)
                    disclosure.set_expanded(False)
                    visible_disclosures.append(disclosure)
                else:
                    any_match = False
                    for row, entry in category_rows:
                        matched = all(word in entry.searchable for word in words)
                        row.set_visible(matched)
                        any_match = any_match or matched
                    sep.set_visible(any_match)
                    disclosure.set_visible(any_match)
                    disclosure.set_expanded(any_match)
                    if any_match:
                        visible_disclosures.append(disclosure)
            if visible_disclosures:
                visible_disclosures[-1].add_css_class('disclosure-tail')
        search.connect('changed', filter_shortcuts)

    @staticmethod
    def _shortcut_category(entry):
        text = f'{entry.name} {entry.detail} {entry.binding_id}'.casefold()
        if 'workspace' in text:
            return 'Workspaces'
        if any(k in text for k in ('window', 'floating', 'fullscreen', 'focus', 'scratchpad', 'switch windows')):
            return 'Windows'
        if any(k in text for k in ('volume', 'mute', 'media', 'play', 'track', 'audio', 'microphone')):
            return 'Media & audio'
        if any(k in text for k in ('screenshot', 'brightness', 'display', 'wallpaper', 'theme')):
            return 'Screenshots & display'
        if any(k in text for k in ('terminal', 'files', 'browser', 'application', 'agent hub', 'companion', 'dictate', 'clipboard')):
            return 'Applications'
        return 'System'

    def edit_shortcut(self, entry):
        from shortcuts import pretty_keys
        from settings_shortcuts import validate_chord
        chosen = []
        altgr = [False]
        label = Gtk.Label(label=entry.shortcut, margin_top=12, margin_bottom=12)
        label.add_css_class('page-title')
        problem = Gtk.Label(wrap=True, xalign=0)
        problem.add_css_class('detail')
        def save(dialog):
            dialog.destroy()
            if chosen:
                self.change(lambda: self.backend.shortcut_change(entry.binding_id, *chosen))
        dialog = self.dialog('Change ' + entry.name.lower(), 'Save shortcut', [label, problem], save, 'Press the new combination. Esc cancels.')
        accept = dialog.get_widget_for_response(Gtk.ResponseType.ACCEPT)
        accept.set_sensitive(False)
        defaults = json.loads(kanso_paths.shortcuts_defaults_file(repo=REPO).read_text())
        if entry.binding_id in defaults:
            default = defaults[entry.binding_id]
            restore = self.button('Use default · ' + pretty_keys(*default), lambda: (dialog.destroy(), self.change(lambda: self.backend.shortcut_change(entry.binding_id, *default))))
            dialog.get_content_area().append(restore)
        controller = Gtk.EventControllerKey()
        controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        def pressed(_, keyval, code, state):
            key = Gdk.keyval_name(keyval)
            if key == 'Escape' and not state & (Gdk.ModifierType.SUPER_MASK | Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK):
                dialog.destroy()
                return True
            if key == 'ISO_Level3_Shift':
                altgr[0] = True
                return True
            if not key or key.startswith(('Super_', 'Control_', 'Alt_', 'Shift_', 'Meta_', 'ISO_')):
                return True
            mods = ' '.join(name for mask, name in ((Gdk.ModifierType.SUPER_MASK, 'SUPER'), (Gdk.ModifierType.CONTROL_MASK, 'CTRL'), (Gdk.ModifierType.ALT_MASK, 'ALT'), (Gdk.ModifierType.SHIFT_MASK, 'SHIFT')) if state & mask)
            if altgr[0]:
                mods += ' MOD5'
                mods = mods.strip()
            try:
                validate_chord(REPO, entry.binding_id, mods, key)
            except ValueError as error:
                chosen.clear()
                problem.set_text(str(error))
                accept.set_sensitive(False)
            else:
                chosen[:] = [mods, key]
                problem.set_text('Ready to save')
                accept.set_sensitive(True)
            label.set_text(pretty_keys(mods, key))
            return True
        controller.connect('key-pressed', pressed)
        controller.connect('key-released', lambda _, key, *_rest: altgr.__setitem__(0, False) if Gdk.keyval_name(key) == 'ISO_Level3_Shift' else None)
        dialog.add_controller(controller)
        surface = dialog.get_surface()
        if isinstance(surface, Gdk.Toplevel):
            surface.inhibit_system_shortcuts(None)
            dialog.connect('unmap', lambda *_: surface.restore_system_shortcuts())

    def build_power(self, box, data):
        from settings_power import build_power
        build_power(self, box, data)

    def build_notifications(self, box, data):
        card = self.section(box, 'Notifications')
        self.row(card, 'Do Not Disturb', 'Keep notifications in history without showing popups.', self.toggle(data['dnd'], lambda active: self.change(lambda: self.backend.dnd_change(active), refresh=False)))
        if data['duration'] is not None:
            self.row(card, 'Popup duration', '', self.slider(data['duration']/1000, lambda value: self.change(lambda: self.backend.notification_duration(value*1000), refresh=False), 1, 30, ' s'))

    def build_applications(self, box, data):
        card = self.section(box, 'Default applications')
        for group in data['groups']:
            apps = list(group['apps'])
            default = group['default']
            if default and default.get_id() not in [app.get_id() for app in apps]:
                apps.insert(0, default)
            if not apps:
                self.row(card, group['name'], 'No compatible application is installed.')
                continue
            index = next((i for i, app in enumerate(apps) if default and app.get_id() == default.get_id()), 0)
            self.row(card, group['name'], control=self.dropdown([app.get_display_name() for app in apps], index, lambda i, items=apps, mime=group['mime']: self.change(lambda: self.backend.default_application(items[i], mime), refresh=False)))

    def choose_profile_picture(self):
        picker = Gtk.FileChooserNative(title='Choose profile picture', transient_for=self.window, action=Gtk.FileChooserAction.OPEN)
        images = Gtk.FileFilter()
        images.set_name('Images')
        for mime in ('image/png', 'image/jpeg', 'image/webp'):
            images.add_mime_type(mime)
        picker.add_filter(images)
        def selected(_, response):
            if response == Gtk.ResponseType.ACCEPT and picker.get_file():
                path = picker.get_file().get_path()
                if path:
                    self.change(lambda: self.backend.set_profile_picture(path), callback=lambda _: (self.show_page('about'), self.notice('Profile picture updated.')))
            picker.destroy()
        picker.connect('response', selected)
        picker.show()

    def build_about(self, box, data):
        import math
        import cairo
        from gi.repository import GdkPixbuf
        from desktop_appearance import rgb
        from theme_engine import catalog

        prefs = self.backend.preferences.read()
        appearance = prefs.get('appearance', {})
        desktop_name = appearance.get('distro_name') or 'Kanso OS'
        def _state_text(name):
            try:
                return (self.backend.state / name).read_text().strip()
            except OSError:
                return ''
        theme_key = _state_text('active-theme') or appearance.get('theme') or self.palette.get('theme', '')
        mode_name = 'Light' if (_state_text('appearance-mode') or appearance.get('mode')) == 'light' else 'Dark'
        try:
            themes = catalog(self.backend.state)
            theme_name = themes.get(theme_key, {}).get('name') or theme_key.replace('_', ' ').title() or 'Desktop theme'
        except Exception:
            theme_name = theme_key.replace('_', ' ').title() or 'Desktop theme'

        avatar_path = data.get('profile_picture') or ''
        avatar_pixbuf = None
        if avatar_path and Path(avatar_path).is_file():
            try:
                avatar_pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(avatar_path, 96, 96, False)
            except Exception:
                avatar_pixbuf = None

        # Hero summary card
        hero_card = self.section(box, None)
        hero_card.add_css_class('system-hero-card')
        hero = Gtk.Box(spacing=22)
        hero.add_css_class('system-hero')

        avatar_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, valign=Gtk.Align.CENTER)
        avatar_btn = Gtk.Button(valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER)
        avatar_btn.add_css_class('avatar-button')
        avatar_btn.set_focus_on_click(False)
        avatar_btn.set_tooltip_text('Choose profile picture')
        avatar_btn.update_property([Gtk.AccessibleProperty.LABEL], ['Choose profile picture'])
        avatar_btn.connect('clicked', lambda *_: self.choose_profile_picture())

        avatar_overlay = Gtk.Overlay()
        avatar_area = Gtk.DrawingArea(content_width=96, content_height=96)

        def draw_avatar(_, ctx, width, height):
            primary = rgb(self.palette['primary'])
            accent = rgb(self.palette.get('blue', self.palette['primary']))
            surface = rgb(self.palette['surface'])
            radius = 22.0
            ctx.save()
            ctx.new_sub_path()
            ctx.arc(width - radius, radius, radius, -math.pi / 2, 0)
            ctx.arc(width - radius, height - radius, radius, 0, math.pi / 2)
            ctx.arc(radius, height - radius, radius, math.pi / 2, math.pi)
            ctx.arc(radius, radius, radius, math.pi, 3 * math.pi / 2)
            ctx.close_path()
            ctx.clip()
            if avatar_pixbuf is not None:
                Gdk.cairo_set_source_pixbuf(ctx, avatar_pixbuf, 0, 0)
                ctx.paint()
            else:
                grad = cairo.LinearGradient(0, 0, width, height)
                grad.add_color_stop_rgba(0, *primary, 0.24)
                grad.add_color_stop_rgba(0.65, *accent, 0.14)
                grad.add_color_stop_rgba(1, *surface, 0.50)
                ctx.set_source(grad)
                ctx.paint()
            ctx.restore()
            ctx.new_sub_path()
            ctx.arc(width - radius, radius, radius - 0.75, -math.pi / 2, 0)
            ctx.arc(width - radius, height - radius, radius - 0.75, 0, math.pi / 2)
            ctx.arc(radius, height - radius, radius - 0.75, math.pi / 2, math.pi)
            ctx.arc(radius, radius, radius - 0.75, math.pi, 3 * math.pi / 2)
            ctx.close_path()
            ctx.set_source_rgba(*primary, 0.45)
            ctx.set_line_width(1.5)
            ctx.stroke()

        avatar_area.set_draw_func(draw_avatar)
        avatar_overlay.set_child(avatar_area)
        if avatar_pixbuf is None:
            placeholder = Gtk.Image.new_from_icon_name('avatar-default-symbolic')
            placeholder.set_pixel_size(40)
            placeholder.add_css_class('avatar-placeholder-icon')
            placeholder.set_halign(Gtk.Align.CENTER)
            placeholder.set_valign(Gtk.Align.CENTER)
            avatar_overlay.add_overlay(placeholder)
        avatar_btn.set_child(avatar_overlay)
        avatar_col.append(avatar_btn)

        # Two rounded-square symbolic action buttons beneath the avatar: edit + reset
        avatar_actions = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER, homogeneous=True)
        edit_btn = Gtk.Button()
        edit_btn.add_css_class('avatar-action-btn')
        edit_btn.set_focus_on_click(False)
        edit_btn.set_tooltip_text('Choose profile picture')
        edit_btn.update_property([Gtk.AccessibleProperty.LABEL], ['Edit profile picture'])
        edit_icon = Gtk.Image.new_from_icon_name('document-edit-symbolic')
        edit_icon.set_pixel_size(15)
        edit_btn.set_child(edit_icon)
        edit_btn.connect('clicked', lambda *_: self.choose_profile_picture())
        avatar_actions.append(edit_btn)

        reset_avatar_btn = Gtk.Button()
        reset_avatar_btn.add_css_class('avatar-action-btn')
        reset_avatar_btn.set_focus_on_click(False)
        reset_avatar_btn.set_tooltip_text('Reset profile picture')
        reset_avatar_btn.update_property([Gtk.AccessibleProperty.LABEL], ['Reset profile picture'])
        reset_avatar_btn.set_sensitive(avatar_pixbuf is not None)
        reset_icon = Gtk.Image.new_from_icon_name('edit-undo-symbolic')
        reset_icon.set_pixel_size(15)
        reset_avatar_btn.set_child(reset_icon)
        reset_avatar_btn.connect(
            'clicked',
            lambda *_: self.change(
                self.backend.clear_profile_picture,
                refresh=False,
                callback=lambda _: (self.show_page('about'), self.notice('Profile picture removed.')),
            ),
        )
        avatar_actions.append(reset_avatar_btn)
        avatar_col.append(avatar_actions)
        hero.append(avatar_col)

        hero_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True, valign=Gtk.Align.START)
        hero_title = Gtk.Label(label=data['hostname'], xalign=0, wrap=True, css_classes=['system-hero-title'])
        hero_desktop = Gtk.Label(label=desktop_name, xalign=0, wrap=True, css_classes=['system-hero-sub'])
        hero_theme = Gtk.Label(
            label=f"{theme_name} ({mode_name})",
            xalign=0,
            wrap=True,
            css_classes=['system-hero-sub'],
        )
        def copy_specs():
            summary = '\n'.join([
                f"Desktop: {desktop_name} (v{data['desktop_version']})",
                f"Host: {data['hostname']}",
                f"OS: Kanso OS ({data['kernel']})",
                f"CPU: {data['cpu']}",
                f"Memory: {data['memory']}",
                f"Storage: {data['storage']}",
            ])
            display = Gdk.Display.get_default()
            if display:
                display.get_clipboard().set(summary)
                self.notice('System summary copied to clipboard.')

        copy_btn = self.button('Copy specs', copy_specs)
        copy_btn.add_css_class('compact-btn')
        copy_btn.set_halign(Gtk.Align.END)
        copy_btn.set_valign(Gtk.Align.END)
        copy_btn.set_vexpand(True)
        hero_text.append(hero_title)
        hero_text.append(hero_desktop)
        hero_text.append(hero_theme)
        hero.append(hero_text)

        # Right side: Kanso OS name + version + 2.2x geometric Kanso K logo aligned flush to top
        right_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, halign=Gtk.Align.END, valign=Gtk.Align.FILL)
        os_block = Gtk.Box(spacing=16, halign=Gtk.Align.END, valign=Gtk.Align.START)
        os_labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, valign=Gtk.Align.START)
        os_labels.append(Gtk.Label(label='Kanso OS', xalign=1, halign=Gtk.Align.END, css_classes=['system-os-name']))
        os_labels.append(Gtk.Label(label=f"v{data['desktop_version']}", xalign=1, halign=Gtk.Align.END, css_classes=['system-os-version']))
        os_block.append(os_labels)

        os_logo = Gtk.DrawingArea(content_width=76, content_height=76, valign=Gtk.Align.START, margin_top=3)

        def draw_os_logo(_, ctx, width, height):
            # Pure geometric Kanso K mark cropped tightly to its 368x368 bounds (72..440)
            # so its top edge aligns flush with the Kanso OS cap-height.
            ink = rgb(self.palette['fg'])
            primary = rgb(self.palette['primary'])
            scale = min(width, height) / 368.0
            ox = (width - 368.0 * scale) / 2.0
            oy = (height - 368.0 * scale) / 2.0

            def poly(points, color, alpha=1.0):
                ctx.set_source_rgba(*color, alpha)
                for idx, (px, py) in enumerate(points):
                    x, y = ox + (px - 72.0) * scale, oy + (py - 72.0) * scale
                    if idx == 0:
                        ctx.move_to(x, y)
                    else:
                        ctx.line_to(x, y)
                ctx.close_path()
                ctx.fill()

            # Left pillar
            poly(((72, 72), (172, 72), (172, 440), (72, 440)), ink, 0.96)
            # Upper prism
            poly(((204, 72), (440, 72), (204, 308)), primary, 0.96)
            # Lower angled pane (left edge points onto upper prism bottom pin (204, 308))
            poly(((310, 244), (440, 374), (440, 440), (336, 440), (225, 329)), ink, 0.88)

        os_logo.set_draw_func(draw_os_logo)
        os_block.append(os_logo)
        right_col.append(os_block)
        right_col.append(copy_btn)
        hero.append(right_col)
        hero_card.append(hero)

        # Hardware overview tiles + visual storage card
        hw_heading = Gtk.Label(label='Hardware', xalign=0, css_classes=['section-title'])
        box.append(hw_heading)
        display = Gdk.Display.get_default()
        icon_theme = Gtk.IconTheme.get_for_display(display) if display else None
        memory_icon = 'media-memory-symbolic' if (icon_theme and icon_theme.has_icon('media-memory-symbolic')) else 'media-flash-symbolic'
        tiles = Gtk.Box(spacing=12, homogeneous=True)
        for icon_name, label, value in (
            ('computer-symbolic', 'DEVICE', data['hostname']),
            ('applications-system-symbolic', 'PROCESSOR', data['cpu']),
            (memory_icon, 'MEMORY', data['memory']),
        ):
            tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            tile.add_css_class('card')
            tile.add_css_class('spec-tile')
            top = Gtk.Box(spacing=7)
            icon = Gtk.Image.new_from_icon_name(icon_name)
            icon.set_pixel_size(14)
            icon.add_css_class('spec-tile-icon')
            top.append(icon)
            top.append(Gtk.Label(label=label, xalign=0, css_classes=['spec-tile-label']))
            tile.append(top)
            val = Gtk.Label(label=value, xalign=0, yalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, selectable=True)
            val.add_css_class('spec-tile-value')
            tile.append(val)
            tiles.append(tile)
        box.append(tiles)

        storage_card = self.section(box, None)
        storage_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        storage_box.add_css_class('spec-tile')
        storage_header = Gtk.Box(spacing=10)
        storage_header.append(Gtk.Image(icon_name='user-home-symbolic', pixel_size=15, css_classes=['spec-tile-icon']))
        storage_header.append(Gtk.Label(label='Home storage', xalign=0, hexpand=True, css_classes=['row-name']))
        storage_lbl = Gtk.Label(label=data['storage'], xalign=1, valign=Gtk.Align.CENTER, margin_top=1, margin_bottom=1, css_classes=['kv-value'], selectable=True)
        storage_header.append(storage_lbl)
        storage_box.append(storage_header)

        fraction = data.get('storage_used_fraction')
        if fraction is None:
            try:
                parts = [float(token) for token in data['storage'].replace('GB', ' ').split() if token.replace('.', '', 1).isdigit()]
                fraction = max(0.0, min(1.0, (parts[1] - parts[0]) / parts[1])) if len(parts) >= 2 and parts[1] > 0 else 0.0
            except Exception:
                fraction = 0.0
        fraction = max(0.0, min(1.0, float(fraction)))
        storage_bar = Gtk.DrawingArea(content_height=10, hexpand=True)

        def draw_storage(_, ctx, width, height):
            r = 3.5
            left, right, cy = r + 0.5, width - r - 0.5, height / 2
            span = max(1.0, right - left)
            is_light = _is_light_palette(self.palette)
            ctx.new_sub_path()
            ctx.arc(right, cy, r, -math.pi / 2, math.pi / 2)
            ctx.arc(left, cy, r, math.pi / 2, 3 * math.pi / 2)
            ctx.close_path()
            ctx.set_source_rgba(*rgb(self.palette['fg']), 0.25 if is_light else 0.19)
            ctx.fill_preserve()
            ctx.set_source_rgba(*rgb(self.palette['fg']), 0.22 if is_light else 0.15)
            ctx.set_line_width(1.0)
            ctx.stroke()
            if fraction > 0.01:
                ctx.set_line_cap(cairo.LINE_CAP_ROUND)
                ctx.set_line_width(7.0)
                ctx.set_source_rgba(*rgb(self.palette['primary']), 0.94)
                ctx.move_to(left, cy)
                ctx.line_to(left + span * fraction, cy)
                ctx.stroke()

        storage_bar.set_draw_func(draw_storage)
        storage_box.append(storage_bar)
        storage_card.append(storage_box)

        # Compact right-aligned Software table
        system = self.section(box, 'Software')
        updates_btn = self.button('Open Store', self.open_store_updates)
        updates_btn.add_css_class('compact-btn')
        updates_btn.set_valign(Gtk.Align.CENTER)
        self.row(system, 'Updates', '', control=updates_btn, aliases='updates upgrade pacman yay store')
        version_label = Gtk.Label(label=data['desktop_version'], xalign=1, halign=Gtk.Align.END, margin_top=1, margin_bottom=1, selectable=True)
        version_label.add_css_class('kv-value')
        self.row(system, 'Desktop version', control=version_label)
        name_value = Gtk.Label(label=desktop_name, xalign=1, halign=Gtk.Align.END, margin_top=1, margin_bottom=1, selectable=True)
        name_value.add_css_class('kv-value')
        rename_btn = self.button('Rename', self.change_distro_name)
        rename_btn.add_css_class('compact-btn')
        rename_btn.set_valign(Gtk.Align.CENTER)
        name_controls = Gtk.Box(spacing=10, halign=Gtk.Align.END, valign=Gtk.Align.CENTER)
        name_controls.append(rename_btn)
        name_controls.append(name_value)
        self.row(system, 'Desktop name', '', control=name_controls, aliases='distro name hostname desktop')
        for label, value in (
            ('Operating system', 'Kanso OS'),
            ('Kernel', data['kernel']),
        ):
            val_label = Gtk.Label(label=value, xalign=1, halign=Gtk.Align.END, margin_top=1, margin_bottom=1, selectable=True)
            val_label.add_css_class('kv-value')
            self.row(system, label, control=val_label)

    def reset_page(self, _):
        if not getattr(self, 'page_available', False):
            self.notice('This page needs its service to be available before defaults can be restored.', error=True)
            return
        page = self.page
        page_title = next(item[1] for item in PAGES if item[0] == page)
        defaults = self.backend.preferences.defaults()
        def reset(dialog):
            dialog.destroy()
            if page == 'input':
                self.change(self.backend.reset_keyboard, source=self.reset_button)
            elif page == 'appearance':
                value = defaults['appearance']
                def restore():
                    self.backend.startup_options(distro_name=value.get('distro_name', ''))
                    self.backend.reset_window_decorations()
                    self.backend.theme_change(value['theme'], value['mode'])
                    self.backend.animations(defaults['hyprland']['animations:enabled'] == 'true')
                    self.backend.text_scale(round(defaults.get('text_scale', 1.0)*100))
                    self.backend.record('ambient_style', defaults['ambient_style'])
                self.change(restore, callback=self.appearance_changed, source=self.reset_button)
            elif page == 'companion':
                self.change(lambda: self.backend.companion_change(**defaults['companion']), source=self.reset_button)
            elif page == 'shell':
                self.change(lambda: self.backend.shell_change(**defaults['shell']), source=self.reset_button)
            elif page == 'speech':
                self.change(lambda: self.backend.speech_change(**defaults['speech']), source=self.reset_button)
            elif page == 'power':
                def restore():
                    charging = self.backend.power(include_hibernate=False)['charging']
                    if charging and charging['supported'] and charging['ready'] and charging.get('mode') != 'conservation':
                        self.backend.charging_change(**defaults['charging'])
                    self.backend.power_profile(defaults['power_profile'])
                    self.backend.power_policy_change(**defaults['power'])
                    self.backend.thermal_change(**defaults['thermal'])
                    for key, value in defaults['idle'].items():
                        self.backend.preferences.idle_change(key, value)
                self.change(restore, source=self.reset_button)
            elif page == 'notifications':
                def restore():
                    self.backend.dnd_change(False)
                    self.backend.notification_duration(4500)
                self.change(restore, source=self.reset_button)
            elif page == 'displays':
                monitors = [monitor for monitor in self.display_data['monitors'] if not monitor.get('disabled')]
                rules = {monitor['name']: self.backend.display_rule(monitor, 'preferred', '1', 'auto', 0) for monitor in monitors}
                originals = [f"{m['name']},{m['width']}x{m['height']}@{m['refreshRate']},{m['x']}x{m['y']},{m['scale']},transform,{m.get('transform',0)}" for m in monitors]
                self.preview_display(rules, originals)
        self.dialog(
            f'Restore {page_title} defaults?',
            'Restore',
            [],
            reset,
            f'Only settings on the {page_title} page will return to their desktop defaults. Other pages will keep their current settings.',
        )

    def on_close(self, _):
        if self.backup_only and self.backend.backup_transfer_active():
            subprocess.Popen([sys.executable, str(kanso_paths.script_path('backup_indicator.py', repo=REPO)), '--notification'],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        for source in self.debounces.values():
            GLib.source_remove(source)
        self.debounces.clear()
        if self.display_pending:
            self.revert_display(close=True)
            return True
        if self.scan_adapter:
            adapter = self.scan_adapter
            self.scan_adapter = None
            self.submit(lambda: self.backend.bluez_call(adapter, 'org.bluez.Adapter1', 'StopDiscovery'), busy=False)
        if self.agent:
            self.agent.close()
        self._stop_bar_display_watch()
        self._stop_state_monitors()
        self._stop_live_refresh()
        self._cancel_page_loading()
        self.generation += 1
        self.executor.shutdown(wait=False)
        return False



def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--page', choices=[item[0] for item in PAGES], default='about')
    parser.add_argument('--section', default='')
    arguments = parser.parse_args()
    app = Settings(arguments.page, backup_only=arguments.page == 'backup')
    app.pending_section = arguments.section.strip().casefold()
    return app.run(sys.argv)


if __name__ == '__main__':
    raise SystemExit(main())
