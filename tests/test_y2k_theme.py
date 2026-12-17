"""Paired appearance backgrounds and the shared static chrome finish."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import tomllib
import unittest

from PIL import Image, ImageColor
from gtk_menu import load_palette
from settings_schema import CURRENT_SCHEMA
from surface_effects import publish
from theme_engine import validate, catalog

ROOT = Path(__file__).resolve().parents[1]


class Y2KThemeTests(unittest.TestCase):
    def test_both_palettes_render_and_gtk_chrome_parses(self):
        from gi.repository import Gtk
        from shell_material import css
        doc = validate(json.loads((ROOT/'themes/y2k/theme.json').read_text()))
        self.assertEqual(catalog()['y2k']['name'], 'Y2K Max')
        if 'y2k_light' in catalog():
            self.assertEqual(catalog()['y2k_light']['name'], 'Y2K Light')
        if 'y2k_air' in catalog():
            self.assertEqual(catalog()['y2k_air']['name'], 'Y2K Air')
        for mode, p in doc['palettes'].items():
            suffix = '-light' if mode == 'light' else ''
            for renderer, args in [('render_hyprlock.py', [mode]), ('render_hyprshell.py', []),
                                   ('render_qt6ct.py', []), ('render_kdeglobals.py', [mode]), ('render_oh_my_posh.py', [])]:
                result = subprocess.run(['python', str(ROOT/'scripts'/renderer), str(ROOT/f'themes/y2k/palette{suffix}.toml'), *args], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
            for marker in ('y2k', 'y2k_v2'):
                for opaque in (False, True):
                    palette = {**p, 'material':marker, 'theme':'y2k' if marker == 'y2k_v2' else 'y2k_light', 'surface_opacity':1. if opaque else .6}
                    provider = Gtk.CssProvider(); errors = []
                    provider.connect('parsing-error', lambda _, section, error: errors.append(str(error)))
                    from y2k_style import settings_css, menu_css
                    style = css(palette, '.root', '.card', '.card button')
                    if marker == 'y2k_v2':
                        style += settings_css(palette) + menu_css(palette)
                    provider.load_from_string(style)
                    self.assertEqual(errors, [])
                    self.assertNotIn('@keyframes', css(palette, '.root'))

    def test_glass_clock_reload_updates_the_image_and_reuses_the_current_minute(self):
        from login_clock import CLOCK_FONTS, cache_clock
        from render_hyprlock import render

        theme = ROOT / 'themes/y2k'
        mode = 'dark'
        palette = tomllib.loads((theme / 'palette.toml').read_text())['styling']['palette']
        colors = {role: palette[role] for role in ('fg', 'primary', 'surface')}
        with tempfile.TemporaryDirectory(prefix='test glass clock ') as temporary:
            state = Path(temporary)
            wallpaper = state / 'current-wallpaper'
            wallpaper.symlink_to(theme / 'wp.png')
            target = cache_clock(state / 'clock', 'glass', colors, mode, wallpaper, '09:41')
            first = target.read_bytes()
            self.assertTrue(CLOCK_FONTS['glass'].file.endswith('Manrope[wght].ttf'))
            self.assertEqual(target, cache_clock(state / 'clock', 'glass', colors, mode, wallpaper, '09:42'))
            self.assertNotEqual(first, target.read_bytes())
            with Image.open(target) as clock:
                self.assertEqual(clock.mode, 'RGBA')
                self.assertGreater(len(clock.getcolors(clock.width * clock.height)), 100)

            config = render(theme / 'palette.toml', mode, state_dir=state)
            command = next(line.split(' = ', 1)[1] for line in config.splitlines() if 'reload_cmd = ' in line)
            self.assertEqual(Path(subprocess.check_output(command, shell=True, text=True).strip()), target)
            mtime = target.stat().st_mtime_ns
            minute = target.with_suffix('.stamp').read_text().split()[0]
            cached_command = f"date() {{ printf '%s\\n' '{minute}'; }}; {command}"
            self.assertEqual(Path(subprocess.check_output(cached_command, shell=True, text=True).strip()), target)
            self.assertEqual(mtime, target.stat().st_mtime_ns)

    def test_launch_prepares_current_clock_before_starting_hyprlock(self):
        import json
        from unittest.mock import patch
        from render_hyprlock import launch

        theme = ROOT / 'themes/y2k'
        palette = tomllib.loads((theme / 'palette.toml').read_text())['styling']['palette']
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)
            (state / 'gtk-apps-theme.json').write_text(json.dumps({**palette, 'theme': 'y2k'}))
            (state / 'appearance-mode').write_text('dark')
            (state / 'current-wallpaper').symlink_to(theme / 'wp.png')

            def check(command):
                self.assertEqual(command[:2], ['hyprlock', '--config'])
                config = Path(command[2]).read_text()
                self.assertNotIn('# Date', config)
                clock = next(Path(line.split(' = ', 1)[1]) for line in config.splitlines()
                             if line.strip().startswith(f'path = {state / "clock"}/'))
                self.assertTrue(clock.is_file())
                return 0

            with patch('render_hyprlock.subprocess.call', side_effect=check):
                self.assertEqual(launch(state), 0)

            (state / 'gtk-apps-theme.json').unlink()
            with patch('render_hyprlock.subprocess.call', return_value=0) as call:
                self.assertEqual(launch(state), 0)
                call.assert_called_once_with(['hyprlock'])

    def test_settings_y2k_css_contrast_and_surface_backing(self):
        from gi.repository import Gtk
        from y2k_style import settings_css
        # Light mode palette
        light_p = {
            'bg': '#f0f7ff', 'surface': '#e2effa', 'primary': '#0077b6',
            'fg': '#0f2742', 'fg-muted': '#385d82', 'blue': '#2b6cb0',
        }
        light_css = settings_css(light_p)
        self.assertIn('alpha(#f0f7ff, .90)', light_css)
        self.assertIn('text-shadow: none', light_css)
        self.assertIn('-gtk-icon-shadow: none', light_css)
        self.assertIn('alpha(#0f2742, .22)', light_css)
        self.assertIn('padding: 18px 14px', light_css)
        self.assertIn('padding: 8px 32px 28px', light_css)
        self.assertIn('min-width: 0; margin: 0;', light_css)

        # Dark mode palette
        dark_p = {
            'bg': '#0a192c', 'surface': '#132845', 'primary': '#62d6f5',
            'fg': '#ffffff', 'fg-muted': '#b2cee2', 'blue': '#63b3ed',
        }
        dark_css = settings_css(dark_p)
        self.assertIn('alpha(#0a192c, .75)', dark_css)
        self.assertIn('text-shadow: 0 1px 2px alpha(#000000, .45)', dark_css)
        self.assertIn('border-bottom: none', dark_css)
        self.assertIn('background: transparent', dark_css)
        self.assertIn('.card switch:checked slider', dark_css)
        self.assertIn('background-color: #ffffff', dark_css)
        self.assertIn('font-style: normal', light_css)
        self.assertIn('border-radius: 22px', dark_css)
        self.assertIn('inset 0 1px 0 alpha(#fff, 0.22)', dark_css)
        self.assertNotIn('0 8px 32px', dark_css)
        self.assertNotIn('0 8px 32px', light_css)

        for css_text in (light_css, dark_css):
            provider = Gtk.CssProvider()
            errors = []
            provider.connect('parsing-error', lambda _, _s, error: errors.append(str(error)))
            provider.load_from_string(css_text)
            self.assertEqual(errors, [])

    def test_settings_apply_style_parses_all_current_and_future_themes(self):
        import tomllib
        from unittest.mock import Mock
        from gi.repository import Gtk
        from settings_app import Settings

        materials = {'cloud': 'cloud', 'sea_glass': 'sea_glass', 'y2k': 'y2k_v2', 'y2k_light': 'y2k_light', 'y2k_air': 'y2k_air'}
        palettes = []
        for path in sorted((ROOT / 'themes').glob('*/palette*.toml')):
            pal = dict(tomllib.loads(path.read_text())['styling']['palette'])
            theme_id = path.parent.name
            pal['theme'] = theme_id
            if theme_id in materials:
                pal['material'] = materials[theme_id]
            pal['surface_opacity'] = 0.82
            pal['blur_size'] = 7
            palettes.append((f'{theme_id}:{path.stem}', pal))
        palettes.extend([
            ('future_white_light', {'bg': '#ffffff', 'surface': '#ffffff', 'elevated': '#f0f2f6', 'fg': '#18181b', 'fg-muted': '#52525b', 'primary': '#2563eb', 'red': '#dc2626', 'yellow': '#ca8a04', 'green': '#16a34a', 'blue': '#2563eb', 'surface_opacity': 0.85}),
            ('future_amber_light', {'bg': '#fafaf9', 'surface': '#ffffff', 'elevated': '#f2efe9', 'fg': '#1c1917', 'fg-muted': '#57534e', 'primary': '#eab308', 'red': '#dc2626', 'yellow': '#ca8a04', 'green': '#16a34a', 'blue': '#2563eb', 'surface_opacity': 0.85}),
            ('future_pastel_dark', {'bg': '#141720', 'surface': '#1c202c', 'elevated': '#282d3d', 'fg': '#eef2ff', 'fg-muted': '#9ca3af', 'primary': '#a5f3fc', 'red': '#f87171', 'yellow': '#fde047', 'green': '#86efac', 'blue': '#93c5fd', 'surface_opacity': 0.82}),
            ('future_flat_dark_low_alpha', {'bg': '#18181b', 'surface': '#18181b', 'elevated': '#18181b', 'fg': '#f4f4f5', 'fg-muted': '#a1a1aa', 'primary': '#60a5fa', 'red': '#f87171', 'yellow': '#facc15', 'green': '#4ade80', 'blue': '#60a5fa', 'surface_opacity': 0.55}),
            ('sea_glass_low_alpha', {'bg': '#102529', 'surface': '#1b3e40', 'elevated': '#2a5b57', 'fg': '#e0f5e9', 'fg-muted': '#aad0bf', 'primary': '#77dfbf', 'red': '#ff9480', 'yellow': '#edc873', 'green': '#7adea2', 'blue': '#83baf2', 'material': 'sea_glass', 'surface_opacity': 0.55}),
        ])

        for label, pal in palettes:
            with self.subTest(theme=label):
                with tempfile.TemporaryDirectory() as directory:
                    state = Path(directory)
                    (state / 'gtk-apps-theme.json').write_text(json.dumps(pal))
                    app = Mock(spec=Settings)
                    app.backend = Mock(state=state)
                    app.css_provider = None
                    app.search_icons = []
                    captured = []
                    original_provider = Gtk.CssProvider
                    class CheckingProvider(original_provider):
                        def load_from_string(self, text):
                            errs = []
                            self.connect('parsing-error', lambda _, _s, error: errs.append(str(error)))
                            super().load_from_string(text)
                            captured.append((text, errs))
                    from unittest.mock import patch
                    with patch('settings_app.Gtk.CssProvider', CheckingProvider), \
                         patch('settings_app.Gtk.StyleContext.add_provider_for_display'), \
                         patch('settings_app.Gtk.StyleContext.remove_provider_for_display'):
                        Settings.apply_style(app)
                    self.assertEqual(len(captured), 1)
                    self.assertEqual(captured[0][1], [])
                    for token in ('.sidebar-pane', '.nav-group-label', '.page-loading-spinner', '.disclosure-toggle', '.disclosure-chevron', 'undershoot.bottom'):
                        self.assertIn(token, captured[0][0])
                    self.assertNotIn('.header-close-btn', captured[0][0])
                    self.assertIn('.slider-readout { font-size: 14px; font-weight: 500; line-height: 1.45; padding: 3px 0;', captured[0][0])
                    if pal.get('material') == 'sea_glass':
                        self.assertIn('.card button:hover', captured[0][0])
                        self.assertIn('.card button:focus-visible', captured[0][0])
                    elif not pal.get('material'):
                        self.assertIn('.card dropdown > button', captured[0][0])
                        self.assertIn('window, window.csd, window.csd:backdrop {\n    background-color:', captured[0][0])
                        self.assertIn('border-radius: 0;\n    border: none;', captured[0][0])
                        self.assertIn('min-width: 40px;\n    min-height: 20px;\n    padding: 2px;', captured[0][0])
                        self.assertIn('switch > slider, switch slider {', captured[0][0])
                        self.assertIn('transition: background-color 180ms ease', captured[0][0])

    def test_settings_toggle_fade_and_popover_auto_refresh_guards(self):
        from unittest.mock import Mock
        import time
        from gi.repository import Gtk
        from settings_app import Settings

        app = Settings()
        calls = []
        switch = app.toggle(False, lambda active: calls.append(active))
        self.assertFalse(switch.get_state())
        # Returning False from state-set lets GTK's default handler update :checked state immediately with the knob.
        switch.emit('state-set', True)
        self.assertTrue(switch.get_state())
        self.assertEqual(calls, [True])

        # Applications cache signatures compare app IDs instead of Gio wrapper identity.
        def fake_app(app_id):
            obj = Mock()
            obj.get_id.return_value = app_id
            return obj

        snap_a = {'groups': [{'name': 'Browser', 'mime': 'x-scheme-handler/http', 'default': fake_app('a.desktop'), 'apps': [fake_app('a.desktop'), fake_app('b.desktop')]}]}
        snap_b = {'groups': [{'name': 'Browser', 'mime': 'x-scheme-handler/http', 'default': fake_app('a.desktop'), 'apps': [fake_app('a.desktop'), fake_app('b.desktop')]}]}
        self.assertNotEqual(snap_a, snap_b)
        self.assertEqual(Settings._page_data_signature('applications', snap_a), Settings._page_data_signature('applications', snap_b))

        # Open popovers and the post-close grace window suppress auto-refresh.
        app.window = Mock()
        app.window.get_visible.return_value = True
        app.window.get_focus.return_value = None
        app.get_windows = lambda: [app.window]
        app._popover_closed_at = 0.0
        self.assertTrue(app._can_auto_refresh())
        sentinel = object()
        app._open_popovers.add(sentinel)
        self.assertFalse(app._can_auto_refresh())
        app._open_popovers.discard(sentinel)
        app._popover_closed_at = time.monotonic()
        self.assertFalse(app._can_auto_refresh())
        app._popover_closed_at = 0.0
        self.assertTrue(app._can_auto_refresh())

    def test_settings_sidebar_grouping_header_and_no_working_text(self):
        from settings_app import PAGES, PAGE_GROUPS, Settings
        page_keys = [item[0] for item in PAGES]
        self.assertEqual(page_keys[0], 'about')
        self.assertEqual(PAGE_GROUPS[0][1][0], 'about')
        grouped = [key for _, keys in PAGE_GROUPS for key in keys]
        self.assertEqual(set(grouped), set(page_keys))
        self.assertEqual(len(grouped), len(page_keys))
        self.assertEqual(Settings().page, 'about')
        for root_dir in (ROOT / 'scripts', ROOT / 'native/shell/src'):
            for path in root_dir.rglob('*'):
                if not path.is_file() or path.suffix not in {'.py', '.rs', '.sh'}:
                    continue
                text = path.read_text(encoding='utf-8', errors='ignore')
                self.assertNotIn('Working…', text, f'Unexpected "Working…" in {path}')
                self.assertNotIn('Working...', text, f'Unexpected "Working..." in {path}')

    def test_workspace_highlighter_and_active_label_dark_mode(self):
        from y2k_style import shell_css
        settings = {'style': 'glass', 'font': 'theme', 'corner_radius': 12}
        dark_light_palette = {
            'theme': 'y2k_light', 'material': 'y2k_light',
            'bg': '#0a192c', 'surface': '#132845', 'primary': '#62d6f5',
            'fg': '#f4faff', 'fg-muted': '#b2cee2', 'blue': '#63b3ed',
        }
        dark_air_palette = {
            'theme': 'y2k_air', 'material': 'y2k_air',
            'bg': '#0a192c', 'surface': '#132845', 'primary': '#62d6f5',
            'fg': '#ffffff', 'fg-muted': '#b2cee2', 'blue': '#63b3ed',
        }
        light_palette = {
            'theme': 'y2k_light', 'material': 'y2k_light',
            'bg': '#f0f7ff', 'surface': '#e2effa', 'primary': '#0077b6',
            'fg': '#0f2742', 'fg-muted': '#385d82', 'blue': '#2b6cb0',
        }
        max_dark_palette = {
            'theme': 'y2k', 'material': 'y2k',
            'bg': '#06192f', 'surface': '#103a59', 'primary': '#71e9ff',
            'fg': '#f0fcff', 'fg-muted': '#bedce8', 'blue': '#66b4ff',
        }

        # In dark mode, light and air workspace highlighters use midnight sapphire gradient (#183e66, #0c2035) with white active text
        css_light_dark = shell_css(dark_light_palette, settings)
        self.assertIn('#183e66, #0c2035', css_light_dark)
        self.assertIn('.glass-shell.bar-surface .bar-row button.workspace.active label { color: #ffffff', css_light_dark)
        self.assertIn('48%', css_light_dark)
        self.assertIn('50%', css_light_dark)

        css_air_dark = shell_css(dark_air_palette, settings)
        self.assertIn('#183e66, #0c2035', css_air_dark)
        self.assertIn('.glass-shell.bar-surface .bar-row button.workspace.active label { color: #ffffff', css_air_dark)
        self.assertNotIn('48%', css_air_dark)
        self.assertNotIn('50%', css_air_dark)

        # In light mode, y2k_light retains its original cyan/primary linear-gradient and #06192f text with Apple-esque drop shadow and icon shadows
        css_light_day = shell_css(light_palette, settings)
        self.assertIn('color: #06192f;', css_light_day)
        self.assertIn('text-shadow: 0 1px 1.5px alpha(#041b38, .22)', css_light_day)
        self.assertIn('.glass-shell.bar-surface .bar-row image { -gtk-icon-shadow:', css_light_day)
        self.assertNotIn('#183e66', css_light_day)

        # Y2K Max dark mode retains its original aqua capsule and dark text
        css_max = shell_css(max_dark_palette, settings)
        self.assertIn('#a8f8ff, #42b5e6', css_max)
        self.assertIn('color: #133e50;', css_max)

    def test_settings_navigation_uses_the_current_bar_icons(self):
        from unittest.mock import Mock
        from settings_app import PAGES, Settings
        from shell_preferences import DEFAULTS

        app = Mock(spec=Settings)
        app.navigation_icons = {key: Mock() for key, *_ in PAGES}
        app.palette = {'theme': 'y2k_air', 'material': 'y2k_air', 'fg': '#ffffff'}
        Settings.update_navigation_icons(app, DEFAULTS)
        launcher = app.navigation_icons['shell'].set_from_gicon.call_args.args[0]
        self.assertTrue(launcher.to_string().endswith('/y2k_air/emblem.svg'))
        for page, stem in [('notifications', 'notification'), ('network', 'wifi'),
                           ('bluetooth', 'bluetooth'), ('sound', 'speaker')]:
            icon = app.navigation_icons[page].set_from_gicon.call_args.args[0]
            self.assertTrue(icon.to_string().endswith(f'/y2k_air/icons/dark/{stem}.svg'))
        Settings.update_navigation_icons(app, {**DEFAULTS, 'launcher_icon': 'orbit'})
        self.assertEqual(app.navigation_icons['shell'].set_from_gicon.call_args.args[0].to_string(),
                         'kanso-orbit-symbolic')

    def test_opacity_republish_keeps_chrome_and_opaque_ink(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)
            p = json.loads((ROOT/'themes/y2k/theme.json').read_text())['palettes']['dark']
            (state/'gtk-apps-theme.json').write_text(json.dumps({**p, 'material':'y2k'}))
            (state/'hyprshell.css').write_text('/* theme */\n')
            for translucent in (True, False):
                publish({'translucent':translucent, 'transparency':40}, state)
                self.assertIn('linear-gradient(180deg', (state/'hyprshell.css').read_text())
                loaded = load_palette(state/'gtk-apps-theme.json')
                self.assertEqual(loaded['material'], 'y2k')
                self.assertEqual(loaded['fg'], p['fg'])
                self.assertEqual(loaded['surface_opacity'], .6 if translucent else 1.)


class PairedWallpaperTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(); self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name); self.repo = self.root/'repo'; self.home = self.root/'home'; self.home.mkdir()
        shutil.copytree(ROOT/'scripts', self.repo/'scripts', ignore=shutil.ignore_patterns('__pycache__', 'vm'))
        shutil.copytree(ROOT/'themes/y2k', self.repo/'themes/y2k', ignore=shutil.ignore_patterns('wp*.png'))
        self.theme = self.repo/'themes/y2k'
        for name, color in [('wp.png', 'navy'), ('wp-light.png', 'white')]:
            Image.new('RGB', (16, 9), color).save(self.theme/name)
        (self.repo/'settings').mkdir()
        self.pref = self.repo/'settings/preferences.json'
        self.pref.write_text(json.dumps({'schema_version':CURRENT_SCHEMA, 'shell':{'font':'Monospace 12', 'transparency':48}, 'extra':7}))
        self.state = self.home/'.local/state/kanso'
        (self.home/'.config').mkdir(parents=True)
        tools = self.root/'bin'; tools.mkdir()
        for name, body in [('gsettings', 'exit 0'), ('systemctl', 'exit 0'), ('hyprctl', 'exit 0'), ('writer', 'printf "%s" "${@: -1}" > "$2"'), ('reader', 'cat "$2"')]:
            path = tools/name; path.write_text('#!/bin/bash\n'+body+'\n'); path.chmod(0o755)
        self.env = {**os.environ, 'HOME':str(self.home), 'XDG_CONFIG_HOME':str(self.home/'.config'),
                    'XDG_DATA_HOME':str(self.home/'.local/share'), 'PATH':str(tools)+os.pathsep+os.environ['PATH'],
                    'KWRITE_CONFIG_BIN':str(tools/'writer'), 'KREAD_CONFIG_BIN':str(tools/'reader')}

    def switch(self, mode, *args):
        result = subprocess.run(['bash', str(self.repo/'scripts/switch_theme.sh'), '--no-reload', '--mode', mode, *args, 'y2k'], env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def assert_wallpaper(self, name):
        self.assertEqual((self.state/'current-wallpaper').read_bytes(), (self.theme/name).read_bytes())
        self.assertEqual((self.state/'wallpaper-source').read_text().strip(), str(self.theme/name))

    def test_mode_roundtrip_reset_and_personal_video_preservation(self):
        self.switch('dark'); self.assert_wallpaper('wp.png')
        self.switch('light'); self.assert_wallpaper('wp-light.png')
        self.switch('dark'); self.assert_wallpaper('wp.png')
        data = json.loads(self.pref.read_text())
        self.assertEqual(data['extra'], 7)
        self.assertEqual(data['shell']['font'], 'Monospace 12')
        self.assertEqual(data['shell']['transparency'], 48)
        self.assertEqual(load_palette(self.state/'gtk-apps-theme.json')['material'], 'y2k_v2')
        for origin, video in [('/personal/image.png', False), ('/personal/video.mp4', True), ('', False)]:
            custom = b'personal poster bytes'
            (self.state/'current-wallpaper').write_bytes(custom)
            (self.state/'wallpaper-source').write_text(origin+'\n')
            data = json.loads(self.pref.read_text()); data['wallpaper'] = {'enabled':video, 'path':'/personal/video.mp4', 'pause_on_battery':True}; self.pref.write_text(json.dumps(data))
            self.switch('light')
            self.assertEqual((self.state/'current-wallpaper').read_bytes(), custom)
            self.assertEqual(json.loads(self.pref.read_text())['wallpaper']['enabled'], video)
            self.switch('light', '--reset-wallpaper'); self.assert_wallpaper('wp-light.png')
            self.assertFalse(json.loads(self.pref.read_text())['wallpaper']['enabled'])

    def test_theme_switch_recolors_selected_reference_without_the_wallpaper_service(self):
        hypr = Path('configs/hypr/.config/hypr')
        (self.repo / hypr).mkdir(parents=True)
        for name in ('hyprland.lua', 'hyprshell.toml'):
            shutil.copyfile(ROOT / hypr / name, self.repo / hypr / name)
        self.switch('dark')
        reference = self.state / 'shortcut-reference.png'
        (self.state / 'wallpaper-source').write_text(str(reference) + '\n')

        # Record the pixels and transition passed to awww before any service could refresh them.
        tools = self.root / 'bin'
        for name in ('pkill', 'gdbus', 'gapplication'):
            stub = tools / name
            stub.write_text('#!/bin/sh\nexit 0\n')
            stub.chmod(0o755)
        awww = tools / 'awww'
        awww.write_text(
            '#!/bin/sh\n[ "$1" = img ] || exit 0\n'
            'cp "$2" "$HOME/awww-frame.png"\n'
            'printf "%s\\n" "$@" > "$HOME/awww-args"\n'
        )
        awww.chmod(0o755)
        (self.state / 'wallpaper-transition').write_text('wipe-up\n')
        subprocess.run(
            ['bash', str(self.repo / 'scripts/switch_theme.sh'), '--mode', 'light', 'y2k'],
            env={**self.env, 'XDG_CACHE_HOME': str(self.home / '.cache')},
            capture_output=True, text=True, check=True,
        )
        wallpaper = self.state / 'current-wallpaper'
        self.assertEqual((self.state / 'wallpaper-source').read_text().strip(), str(reference))
        self.assertEqual(reference.read_bytes(), wallpaper.read_bytes())
        light = wallpaper.read_bytes()
        self.assertEqual((self.home / 'awww-frame.png').read_bytes(), light)
        self.assertEqual((self.home / 'awww-args').read_text().splitlines()[-4:],
                         ['--transition-type', 'wipe', '--transition-angle', '90'])
        with Image.open(wallpaper) as image:
            bg = load_palette(self.state / 'gtk-apps-theme.json')['bg']
            self.assertEqual(image.getpixel((0, 0)), ImageColor.getrgb(bg))

        self.switch('dark')
        self.assertNotEqual(wallpaper.read_bytes(), light)
        self.assertEqual(reference.read_bytes(), wallpaper.read_bytes())
        self.switch('dark', '--reset-wallpaper')
        self.assert_wallpaper('wp.png')

    def test_repoints_only_managed_legacy_icon_configuration(self):
        legacy = self.state.with_name('zen-dotfiles')
        legacy.mkdir(parents=True)
        config = self.home / '.config'
        (config / 'qt6ct').mkdir()
        paths = {
            config / 'kdeglobals': 'kdeglobals',
            config / 'qt6ct/qt6ct.conf': 'qt6ct.conf',
        }
        for link, name in paths.items():
            (legacy / name).write_text('legacy icon theme')
            link.symlink_to(legacy / name)
        self.switch('dark')
        for link, name in paths.items():
            self.assertEqual(link.readlink(), legacy / name)

        (legacy / '.managed-by-zen-dotfiles').touch()
        self.switch('dark')
        for link, name in paths.items():
            self.assertEqual(link.readlink(), self.state / name)
            self.assertEqual((legacy / name).read_text(), 'legacy icon theme')

    def test_failed_parallel_renderer_preserves_active_theme(self):
        self.switch('dark')
        before = {path.name:path.read_bytes() for path in self.state.iterdir() if path.is_file()}
        (self.repo/'scripts/render_hyprlock.py').write_text('raise SystemExit(19)\n')
        result = subprocess.run(['bash', str(self.repo/'scripts/switch_theme.sh'), '--no-reload', '--mode', 'light', 'y2k'],
                                env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 19, result.stderr)
        self.assertEqual({name:(self.state/name).read_bytes() for name in before}, before)
        self.assertEqual(list(self.state.glob('.theme-transaction.*')), [])

    def test_selecting_identical_personal_copy_records_intent_before_mode_change(self):
        self.switch('light')
        personal = self.home/'personal.png'
        shutil.copyfile(self.theme/'wp-light.png', personal)
        result = subprocess.run(['bash', str(self.repo/'scripts/switch_wallpaper.sh'), str(personal)],
                                env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.state/'wallpaper-source').read_text().strip(), str(personal))
        self.switch('dark')
        self.assertEqual((self.state/'current-wallpaper').read_bytes(), personal.read_bytes())

    def test_explicit_dark_and_jpg_pair_take_precedence_over_fallback(self):
        (self.theme/'wp-light.png').unlink()
        Image.new('RGB', (16, 9), 'silver').save(self.theme/'wp-light.jpg')
        Image.new('RGB', (16, 9), 'indigo').save(self.theme/'wp-dark.jpg')
        self.switch('dark'); self.assert_wallpaper('wp-dark.jpg')
        self.switch('light'); self.assert_wallpaper('wp-light.jpg')
        self.switch('dark'); self.assert_wallpaper('wp-dark.jpg')

    def test_dry_run_chooses_mode_image_without_writes_and_legacy_falls_back(self):
        self.assertIn('wp-light.png', self.switch('light', '--dry-run'))
        self.assertFalse(self.state.exists())
        self.switch('dark')
        (self.theme/'wp-light.png').unlink()
        self.switch('light'); self.assert_wallpaper('wp.png')
