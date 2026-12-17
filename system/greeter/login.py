#!/usr/bin/python3
"""Native greetd login with themed wallpaper backdrop and animated masked input.

--demo never contacts greetd.
"""
from __future__ import annotations

import argparse
import base64
import binascii
import datetime as dt
import io
import json
import math
import os
import pwd
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cairo
import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk, Pango

from auth import Client, sessions, session_request

# Installed greeters have the shared module alongside login.py.
if (Path(__file__).resolve().parents[1] / 'scripts/login_style.py').is_file():
    sys.path.append(str(Path(__file__).resolve().parents[1] / 'scripts'))
from login_clock import render_clock
from login_style import (
    AVATAR_SIZE, CARD_WIDTH, CLOCK_HEIGHT, CLOCK_WIDTH,
    DOT_SIZE, DOT_SPACING, FIELD_HEIGHT, FIELD_WIDTH, FONT_FAMILY, RESTART_ICON, SHUTDOWN_ICON,
    clock_face, screen_style,
)


def rgb(color):
    return tuple(int(color[index:index + 2], 16) / 255 for index in (1, 3, 5))


def rgba_css(color: str, alpha: float) -> str:
    r, g, b = (int(color[index:index + 2], 16) for index in (1, 3, 5))
    return f'rgba({r}, {g}, {b}, {alpha:.2f})'


class Login(Gtk.Application):
    def __init__(self, demo=False):
        super().__init__(application_id='org.kanso_os.Login', flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.demo = demo
        self.client = None if demo or not os.environ.get('GREETD_SOCK') else Client(os.environ['GREETD_SOCK'])
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix='login')
        self.busy = False
        self.stage = 'create'
        self.generation = 0
        self.dots = []  # Only character counts/timestamps, never password contents.
        self.tick_id = None
        self.clock_id = None
        self.clock_minute = None
        self.auto_secret = False
        self.confirmed = False
        self.switch_user = None
        self.background_surface = None
        self.cache = Path.home() / '.cache/dotfiles-login/selection.json'
        try:
            self.remembered = json.loads(self.cache.read_text())
        except (OSError, ValueError):
            self.remembered = {}
        metadata = (
            Path(__file__).with_name('appearance.json')
            if demo or not Path('/etc/greetd/appearance.json').is_file()
            else Path('/etc/greetd/appearance.json')
        )
        if not metadata.is_file() and not demo:
            metadata = Path('/usr/share/kanso/greeter/appearance.json')
        self.appearance = json.loads(metadata.read_text())
        self.colors = self.appearance['colors']
        self.mode = self.appearance.get('mode', 'dark')
        theme = self.colors.get('theme', '')
        self.style = screen_style(theme, self.mode)
        self.clock_face = clock_face(theme)
        self.avatar_surface = None
        self.background_path = self._resolve_background_path()
        self.background_surface = self._load_background(self.background_path)
        self.mark_path = self._resolve_mark_path()
        roots = [Path(value) for value in os.environ.get('XDG_DATA_DIRS', '/usr/local/share:/usr/share').split(':') if value]
        self.sessions = sessions(roots)
        self.users = [
            user for user in pwd.getpwall()
            if 1000 <= user.pw_uid < 65534 and Path(user.pw_shell).name not in ('nologin', 'false')
        ]

    def _resolve_background_path(self) -> Path:
        if not self.demo:
            installed = Path('/usr/share/backgrounds/kanso-login.png')
            if installed.is_file():
                return installed
        return Path(__file__).with_name('kanso-login.png')

    def _resolve_mark_path(self) -> Path | None:
        if not self.demo:
            installed = Path('/usr/share/backgrounds/kanso-mark.png')
            if installed.is_file():
                return installed
        local = Path(__file__).with_name('kanso-mark.png')
        return local if local.is_file() else None

    @staticmethod
    def _load_background(path: Path):
        if not path.is_file():
            return None
        try:
            return cairo.ImageSurface.create_from_png(str(path))
        except (OSError, cairo.Error):
            return None

    def do_activate(self):
        self.window = Gtk.ApplicationWindow(application=self, title='Sign in', decorated=False)
        self.window.set_default_size(1280, 720)
        if not self.demo:
            self.window.fullscreen()
        p = self.colors
        light = self.mode == 'light'
        style = self.style
        card_bg = rgba_css(p['surface'], style.card_alpha / 255)
        card_border = rgba_css(p[style.border_role], style.border_alpha / 255)
        card_shadow = rgba_css(p['bg'], style.shadow_alpha / 255)
        entry_bg = rgba_css(p['elevated'], style.field_alpha / 255)
        entry_border = p['fg' if p.get('theme') == 'dot_mono' else 'primary']
        corner_bg = rgba_css(p['surface'], 0.76 if light else 0.68)
        css = Gtk.CssProvider()
        css.load_from_string(f'''
@define-color accent_bg_color {p['primary']};
@define-color accent_fg_color {p['bg']};
@define-color accent_color {p['primary']};
window {{ background: {p['bg']}; color: {p['fg']}; font-family: "{FONT_FAMILY}", sans-serif; }}
.login-card {{ background: {card_bg}; border: 1px solid {card_border}; border-radius: {style.card_radius}px; padding: 14px 24px; box-shadow: 0 10px 24px {card_shadow}; }}
.login-card.compact {{ padding-top: 10px; padding-bottom: 10px; }}
.clock-fallback {{ color: {p['fg']}; font-size: 68pt; font-weight: 800; }}
.compact .clock-fallback {{ font-size: 51pt; }}
.brand-name {{ color: {p['fg']}; font-size: 22px; font-weight: 700; }}
.account {{ font-size: 18px; font-weight: 600; margin: 0 0 4px; }}
.avatar {{ color: {p['primary']}; }}
entry {{ background: {entry_bg}; color: {p['fg']}; border: 2px solid {card_border}; border-radius: {style.field_radius}px; min-height: {FIELD_HEIGHT - 4}px; padding: 0 16px; box-shadow: none; font-size: 16px; }}
entry:focus-within {{ border-color: {entry_border}; outline: none; }}
entry image.right {{ color: {entry_border}; padding-left: 10px; }}
entry > text {{ outline: none; box-shadow: none; background: transparent; }}
entry.secret-input > text {{ color: transparent; caret-color: transparent; }}
entry.secret-input selection {{ color: transparent; background: transparent; }}
.placeholder, .caption {{ color: {p['fg-muted']}; font-size: 14px; }}
button {{ color: {p['fg']}; background: {rgba_css(p['elevated'], 0.80)}; border: 1px solid {rgba_css(p['primary'], 0.22)}; border-radius: 12px; min-height: 40px; padding: 7px 18px; box-shadow: none; }}
button:hover {{ background: {p['elevated']}; }}
button.flat {{ background: transparent; border-color: transparent; }}
.power-bar button {{ min-width: 40px; min-height: 40px; padding: 0; }}
tooltip {{ background: {p['surface']}; color: {p['fg']}; border: 1px solid {p['elevated']}; border-radius: 10px; box-shadow: none; }}
tooltip label {{ color: {p['fg']}; text-shadow: none; padding: 5px 8px; }}
.corner-panel {{ background: {corner_bg}; border: 1px solid {rgba_css(p['primary'], 0.25)}; border-radius: 16px; }}
.brand-panel {{ padding: 4px 14px 4px 8px; }}
.power-bar {{ padding: 4px 6px; }}
.error {{ color: {p['red']}; }}
popover contents {{ color: {p['fg']}; background: {p['surface']}; }}
.dialog-actions {{ padding: 0 24px 20px; }}
''')
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        outer = Gtk.Overlay()
        background = Gtk.DrawingArea(hexpand=True, vexpand=True)
        background.set_draw_func(self.draw_background)
        outer.set_child(background)
        form = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        form.set_size_request(CARD_WIDTH, -1)
        form.add_css_class('login-card')
        self.clock_surface = None
        self.clock_time = Gtk.DrawingArea(content_width=CLOCK_WIDTH, content_height=CLOCK_HEIGHT)
        self.clock_time.set_draw_func(self.draw_clock)
        self.clock_fallback = Gtk.Label(css_classes=['clock-fallback'], visible=False)
        clock = Gtk.Overlay(halign=Gtk.Align.CENTER)
        clock.set_child(self.clock_time)
        clock.add_overlay(self.clock_fallback)
        self.update_clock()
        self.clock_id = GLib.timeout_add_seconds(1, self.update_clock)
        form.append(clock)
        avatar = Gtk.Overlay(halign=Gtk.Align.CENTER)
        self.avatar = Gtk.DrawingArea(content_width=AVATAR_SIZE, content_height=AVATAR_SIZE)
        self.avatar.set_draw_func(self.draw_avatar)
        avatar.set_child(self.avatar)
        self.avatar_placeholder = Gtk.Image.new_from_icon_name('avatar-default-symbolic')
        self.avatar_placeholder.set_pixel_size(64)
        self.avatar_placeholder.set_halign(Gtk.Align.CENTER)
        self.avatar_placeholder.set_valign(Gtk.Align.CENTER)
        self.avatar_placeholder.add_css_class('avatar')
        avatar.add_overlay(self.avatar_placeholder)
        form.append(avatar)
        self.account = Gtk.Label(css_classes=['account'])
        form.append(self.account)
        self.user_choices = Gtk.DropDown.new_from_strings([user.pw_gecos.split(',')[0] or user.pw_name for user in self.users] + ['Other user…'])
        preferred = self.remembered.get('user')
        self.user_choices.set_selected(next((index for index, user in enumerate(self.users) if user.pw_name == preferred), 0))
        self.user_choices.set_visible(len(self.users) != 1)
        form.append(self.user_choices)
        self.username = Gtk.Entry(placeholder_text='Username')
        self.username.set_visible(self.user_choices.get_selected() >= len(self.users))
        self.entry_action(self.username, 'Continue', self.begin)
        self.username.set_halign(Gtk.Align.CENTER)
        self.username.set_size_request(FIELD_WIDTH, -1)
        self.username.set_width_chars(1)
        form.append(self.username)
        self.field = Gtk.Overlay(halign=Gtk.Align.CENTER)
        self.field.set_size_request(FIELD_WIDTH, -1)
        self.entry = Gtk.Entry(visibility=False, invisible_char=ord('●'))
        self.entry.set_width_chars(1)
        self.entry.add_css_class('secret-input')
        self.entry.update_property([Gtk.AccessibleProperty.LABEL], ['Password'])
        self.entry_action(self.entry, 'Sign in', self.submit_answer)
        self.entry.connect('changed', self.mask_changed)
        self.field.set_child(self.entry)
        self.mask = Gtk.DrawingArea(hexpand=True, vexpand=True, can_target=False)
        self.mask.set_draw_func(self.draw_mask)
        self.field.add_overlay(self.mask)
        self.placeholder = Gtk.Label(label='Password', halign=Gtk.Align.CENTER, can_target=False, css_classes=['placeholder'])
        self.field.add_overlay(self.placeholder)
        form.append(self.field)
        self.caps = Gtk.Label(label='Caps Lock is on', visible=False, css_classes=['caption'])
        keys = Gtk.EventControllerKey()
        keys.connect('key-pressed', lambda _, key, code, state: (self.caps.set_visible(bool(state & Gdk.ModifierType.LOCK_MASK)), False)[1])
        self.entry.add_controller(keys)
        form.append(self.caps)
        self.message = Gtk.Label(wrap=True, max_width_chars=44, visible=False, css_classes=['caption'])
        self.message.connect('notify::label', lambda label, _: label.set_visible(bool(label.get_text())))
        form.append(self.message)
        footer = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
        if len(self.users) == 1:
            switch = Gtk.Button(label='Switch user', css_classes=['flat'])
            self.switch_user = switch
            switch.connect('clicked', lambda *_: self.user_choices.set_selected(1 if self.user_choices.get_selected() == 0 else 0))
            footer.append(switch)
        self.session = Gtk.DropDown.new_from_strings([entry['name'] for entry in self.sessions] or ['No desktop is installed'])
        remembered_session = self.remembered.get('session')
        self.session.set_selected(next((index for index, entry in enumerate(self.sessions) if entry['name'] == remembered_session), 0))
        self.session.update_property([Gtk.AccessibleProperty.LABEL], ['Desktop session'])
        footer.append(self.session)
        form.append(footer)

        def adapt_card(_, _width, height):
            compact = height < 700
            if compact == form.has_css_class('compact'):
                return
            if compact:
                form.add_css_class('compact')
            else:
                form.remove_css_class('compact')
            form.set_spacing(6 if compact else 8)
            self.clock_time.set_content_width(CLOCK_WIDTH * 3 // 4 if compact else CLOCK_WIDTH)
            self.clock_time.set_content_height(CLOCK_HEIGHT * 3 // 4 if compact else CLOCK_HEIGHT)
            avatar_size = 128 if compact else AVATAR_SIZE
            self.avatar.set_content_width(avatar_size)
            self.avatar.set_content_height(avatar_size)
            self.avatar_placeholder.set_pixel_size(48 if compact else 64)

        background.connect('resize', adapt_card)
        # Keep the card clear of both corner panels on short displays.
        scroll = Gtk.ScrolledWindow(
            halign=Gtk.Align.CENTER, hscrollbar_policy=Gtk.PolicyType.NEVER,
            propagate_natural_width=True, margin_top=82, margin_bottom=82,
        )
        scroll.set_child(form)
        outer.add_overlay(scroll)
        brand = Gtk.Box(
            spacing=6, halign=Gtk.Align.START, valign=Gtk.Align.START, can_target=False,
            margin_start=28, margin_top=24, css_classes=['corner-panel', 'brand-panel'],
        )
        if self.mark_path is not None:
            try:
                mark = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(self.mark_path), 42, 42, True)
                brand.append(Gtk.Picture(paintable=Gdk.Texture.new_for_pixbuf(mark), can_shrink=False))
            except GLib.Error:
                pass
        name = self.appearance.get('name', '')
        if name:
            brand.append(Gtk.Label(
                label=name, css_classes=['brand-name'], ellipsize=Pango.EllipsizeMode.END, max_width_chars=28,
            ))
        if brand.get_first_child() is not None:
            outer.add_overlay(brand)
        power = Gtk.Box(spacing=4, halign=Gtk.Align.END, valign=Gtk.Align.END, margin_end=28, margin_bottom=24)
        power.add_css_class('corner-panel')
        power.add_css_class('power-bar')
        for label, action, icon in (
            ('Restart', 'reboot', RESTART_ICON),
            ('Shut down', 'poweroff', SHUTDOWN_ICON),
        ):
            button = Gtk.Button(icon_name=icon, tooltip_text=label, css_classes=['flat'])
            button.update_property([Gtk.AccessibleProperty.LABEL], [label])
            button.connect('clicked', lambda _, a=action, text=label: self.power_dialog(a, text))
            power.append(button)
        outer.add_overlay(power)
        self.window.set_child(outer)
        self.username.connect('changed', self.username_changed)
        self.user_choices.connect('notify::selected', lambda *_: self.begin())
        self.window.present()
        self.begin()

    @staticmethod
    def entry_action(entry, label, action):
        icon = Gtk.EntryIconPosition.SECONDARY
        entry.set_icon_from_icon_name(icon, 'go-next-symbolic')
        entry.set_icon_tooltip_text(icon, label)
        entry.set_icon_activatable(icon, True)
        entry.connect('activate', lambda *_: action())
        entry.connect('icon-release', lambda _, position: action() if position == icon else None)

    def update_clock(self) -> bool:
        now = dt.datetime.now()
        minute = now.strftime('%H:%M')
        if minute != self.clock_minute:
            self.clock_minute = minute
            try:
                clock = render_clock(minute, self.clock_face, self.colors, self.mode, self.background_path)
                with io.BytesIO() as data:
                    clock.save(data, format='PNG')
                    data.seek(0)
                    self.clock_surface = cairo.ImageSurface.create_from_png(data)
                self.clock_fallback.set_visible(False)
            except (OSError, ValueError, cairo.Error):
                self.clock_surface = None
                self.clock_fallback.set_text(minute)
                self.clock_fallback.set_visible(True)
            self.clock_time.update_property([Gtk.AccessibleProperty.LABEL], [minute])
            self.clock_time.queue_draw()
        return GLib.SOURCE_CONTINUE

    def draw_clock(self, _, context, width, height):
        if self.clock_surface is not None:
            image = self.clock_surface
            context.scale(width / image.get_width(), height / image.get_height())
            context.set_source_surface(image)
            context.paint()

    def draw_background(self, _, context, width, height):
        if self.background_surface is not None:
            src_w = self.background_surface.get_width()
            src_h = self.background_surface.get_height()
            if src_w > 0 and src_h > 0:
                scale = max(width / src_w, height / src_h)
                draw_w = src_w * scale
                draw_h = src_h * scale
                context.save()
                context.translate((width - draw_w) / 2, (height - draw_h) / 2)
                context.scale(scale, scale)
                context.set_source_surface(self.background_surface, 0, 0)
                context.paint()
                context.restore()
                return
        context.set_source_rgb(*rgb(self.colors['bg']))
        context.paint()

    def update_avatar(self, uid: int | None):
        profile = self.appearance.get('profile')
        self.avatar_surface = None
        if uid is not None and isinstance(profile, dict) and profile.get('uid') == uid:
            try:
                payload = base64.b64decode(profile['png'], validate=True)
                self.avatar_surface = cairo.ImageSurface.create_from_png(io.BytesIO(payload))
            except (KeyError, TypeError, binascii.Error, OSError, cairo.Error):
                pass
        self.avatar_placeholder.set_visible(self.avatar_surface is None)
        self.avatar.queue_draw()

    def draw_avatar(self, _, context, width, height):
        diameter = min(width, height)
        context.translate((width - diameter) / 2, (height - diameter) / 2)
        context.arc(diameter / 2, diameter / 2, diameter / 2 - 1, 0, math.tau)
        context.save()
        context.clip()
        context.set_source_rgb(*rgb(self.colors['elevated']))
        context.paint()
        if self.avatar_surface is not None:
            image = self.avatar_surface
            scale = diameter / min(image.get_width(), image.get_height())
            context.translate((diameter - image.get_width() * scale) / 2, (diameter - image.get_height() * scale) / 2)
            context.scale(scale, scale)
            context.set_source_surface(image)
            context.paint()
        context.restore()
        context.set_source_rgba(*rgb(self.colors[self.style.border_role]), self.style.border_alpha / 255)
        context.set_line_width(2)
        context.stroke()

    def mask_changed(self, *_):
        count = self.entry.get_buffer().get_length()
        self.dots = self.dots[:count]
        self.dots.extend([time.monotonic()] * (count - len(self.dots)))
        self.placeholder.set_visible(count == 0)
        self.mask.queue_draw()
        if self.tick_id is None and self.dots:
            self.tick_id = self.mask.add_tick_callback(self.animate_mask)

    def animate_mask(self, *_):
        self.mask.queue_draw()
        if not self.dots or time.monotonic() - self.dots[-1] >= .20:
            self.tick_id = None
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    def draw_mask(self, _, context, width, height):
        if self.entry.get_visibility():
            return
        now = time.monotonic()
        diameter = FIELD_HEIGHT * DOT_SIZE
        step = diameter * (1 + DOT_SPACING)
        capacity = max(1, int((width - 86 - diameter) / step) + 1)
        visible = self.dots[-capacity:]
        start = (width - step * (len(visible) - 1)) / 2
        for index, started in enumerate(visible):
            progress = min(1, (now - started) / .18)
            eased = 1 - (1 - progress) ** 3
            context.set_source_rgba(*rgb(self.colors['fg']), eased)
            context.arc(start + index * step, height / 2, diameter / 2 * (.55 + .45 * eased), 0, math.tau)
            context.fill()

    def user(self):
        selected = self.user_choices.get_selected()
        return self.users[selected].pw_name if selected < len(self.users) else self.username.get_text().strip()

    def username_changed(self, *_):
        if self.busy:
            return
        self.stage = 'create'
        self.entry.set_text('')
        self.field.set_visible(False)

    def request(self, payload, callback):
        if not self.client:
            self.message.set_text('The login service is unavailable.')
            return
        self.busy = True
        self.user_choices.set_sensitive(False)
        self.username.set_sensitive(False)
        self.session.set_sensitive(False)
        if self.switch_user:
            self.switch_user.set_sensitive(False)
        self.entry.set_sensitive(False)
        generation = self.generation
        future = self.worker.submit(self.client.exchange, payload)

        def done():
            if generation != self.generation:
                return GLib.SOURCE_REMOVE
            self.busy = False
            self.user_choices.set_sensitive(True)
            self.username.set_sensitive(True)
            self.session.set_sensitive(True)
            if self.switch_user:
                self.switch_user.set_sensitive(True)
            self.entry.set_sensitive(True)
            try:
                callback(future.result())
            except Exception:
                # Exception reprs could include IPC payloads. Never log them.
                self.message.set_text('The login service is unavailable. Please try again.')
                self.stage = 'create'
                self.client.close()
                self.entry.set_text('')
            return GLib.SOURCE_REMOVE

        future.add_done_callback(lambda _: GLib.idle_add(done))

    def begin(self):
        if self.busy:
            return
        selected = self.user_choices.get_selected()
        self.username.set_visible(selected >= len(self.users))
        self.field.set_visible(selected < len(self.users))
        self.entry.set_editable(True)
        self.placeholder.set_text('Password')
        self.entry.update_property([Gtk.AccessibleProperty.LABEL], ['Password'])
        self.account.set_text(
            self.users[selected].pw_gecos.split(',')[0] or self.users[selected].pw_name
            if selected < len(self.users)
            else 'Sign in'
        )
        self.update_avatar(self.users[selected].pw_uid if selected < len(self.users) else None)
        self.entry.set_text('')
        self.caps.set_visible(False)
        self.message.set_text('')
        self.message.remove_css_class('error')
        self.stage = 'create'
        self.confirmed = False
        self.generation += 1
        if self.demo:
            self.stage = 'answer'
            self.entry.grab_focus()
            return
        if not self.user():
            self.username.grab_focus()
            return

        def created(_):
            self.request({'type': 'create_session', 'username': self.user()}, self.auth_response)

        self.request({'type': 'cancel_session'}, created)

    def auth_response(self, response):
        kind = response['type']
        if kind == 'success':
            self.stage = 'authenticated'
            if self.confirmed:
                self.start_session()
            else:
                self.field.set_visible(True)
                self.entry.set_editable(False)
                self.placeholder.set_text('Ready to sign in')
                self.entry.update_property([Gtk.AccessibleProperty.LABEL], ['Ready to sign in'])
                self.entry.grab_focus()
        elif kind == 'auth_message':
            challenge = response['auth_message_type']
            prompt = response['auth_message'][:500]
            if challenge in ('info', 'error'):
                self.message.set_text(prompt)
                self.request({'type': 'post_auth_message_response', 'response': None}, self.auth_response)
            elif challenge in ('secret', 'visible'):
                self.stage = 'answer'
                self.field.set_visible(True)
                self.entry.set_editable(True)
                self.entry.set_text('')
                secret = challenge == 'secret'
                self.entry.set_visibility(not secret)
                if secret:
                    self.entry.add_css_class('secret-input')
                else:
                    self.entry.remove_css_class('secret-input')
                self.placeholder.set_text(prompt.rstrip(': ') or 'Password')
                self.entry.update_property([Gtk.AccessibleProperty.LABEL], [prompt or 'Password'])
                self.entry.grab_focus()
            else:
                self.message.set_text('Unsupported authentication prompt. Choose another user or try again.')
                self.stage = 'create'
        else:
            self.entry.set_text('')
            self.message.set_text(
                'Sign-in failed. Check your credentials and try again.'
                if response.get('error_type') == 'auth_error'
                else response.get('description', 'Could not sign in.')[:500]
            )
            self.message.add_css_class('error')
            self.stage = 'create'
            # A failed PAM conversation must be cancelled before another attempt.
            self.request({'type': 'cancel_session'}, lambda _: self.retry_prompt())

    def retry_prompt(self):
        self.request({'type': 'create_session', 'username': self.user()}, self.auth_response)

    def submit_answer(self):
        if self.busy:
            return
        if self.demo:
            self.entry.set_text('')
            self.message.set_text('Preview only — no login was attempted.')
        elif self.stage == 'answer':
            self.confirmed = True
            response = self.entry.get_text()
            self.entry.set_text('')
            self.request({'type': 'post_auth_message_response', 'response': response}, self.auth_response)
        elif self.stage == 'create':
            self.begin()
        elif self.stage == 'authenticated':
            self.start_session()

    def start_session(self):
        if not self.sessions:
            self.message.set_text('Install a desktop session before signing in.')
            return
        selected = self.session.get_selected()
        entry = self.sessions[selected if selected < len(self.sessions) else 0]
        self.message.set_text('Signing in…')

        def started(response):
            if response['type'] != 'success':
                self.auth_response(response)
                return
            try:
                self.cache.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                temporary = self.cache.with_suffix('.tmp')
                temporary.write_text(json.dumps({'user': self.user(), 'session': entry['name']}))
                temporary.chmod(0o600)
                temporary.replace(self.cache)
            except OSError:
                pass  # Remembering a selection must never prevent a valid login.
            self.entry.set_text('')
            self.client.close()
            self.quit()  # greetd starts the session only after the greeter exits.

        self.request(session_request(entry), started)

    def power_dialog(self, action, label):
        dialog = Gtk.Dialog(title=label + '?', transient_for=self.window, modal=True)
        dialog.add_button('Cancel', Gtk.ResponseType.CANCEL)
        accept = dialog.add_button(label, Gtk.ResponseType.ACCEPT)
        accept.get_parent().add_css_class('dialog-actions')
        if isinstance(accept.get_parent(), Gtk.Box):
            accept.get_parent().set_spacing(8)
        content = dialog.get_content_area()
        content.set_margin_top(24)
        content.set_margin_bottom(24)
        content.set_margin_start(24)
        content.set_margin_end(24)
        content.append(Gtk.Label(label='The computer will ' + ('restart.' if action == 'reboot' else 'shut down.')))

        def respond(_, response):
            dialog.destroy()
            if response == Gtk.ResponseType.ACCEPT:
                if self.demo:
                    self.message.set_text('Preview only — no power action was requested.')
                else:
                    subprocess.Popen(['systemctl', action], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        dialog.connect('response', respond)
        dialog.present()

    def do_shutdown(self):
        if self.clock_id is not None:
            GLib.source_remove(self.clock_id)
            self.clock_id = None
        if self.client:
            self.client.close()
        self.worker.shutdown(wait=False, cancel_futures=True)
        Gtk.Application.do_shutdown(self)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--demo', action='store_true')
    args = parser.parse_args()
    raise SystemExit(Login(args.demo).run([]))
