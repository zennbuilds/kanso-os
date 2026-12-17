"""Cloud's built-in palette, private assets, and renderer entry points."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import tomllib
import unittest

from PIL import Image
from gtk_menu import load_palette
from gi.repository import Gio, Gtk
from cloud_style import settings_css
from render_hyprlock import render as render_lock
from shell_icons import gicon
from shell_material import css as material_css, picker_shell_css
from shell_preferences import launcher_gicon
from shell_typography import bar_font, register
from theme_engine import catalog, contrast, validate

ROOT = Path(__file__).resolve().parents[1]
THEME = ROOT / 'themes/cloud'
DOCUMENT = json.loads((THEME / 'theme.json').read_text())
MODES = {'light': '-light', 'dark': ''}


def palette(mode):
    return {**DOCUMENT['palettes'][mode], 'theme': 'cloud', 'material': 'cloud', 'surface_opacity': 0.7}


class CloudThemeTests(unittest.TestCase):
    def test_builtin_palettes_and_terminal_ink(self):
        self.assertEqual(catalog()['cloud']['name'], 'Cloud Real')
        validate(DOCUMENT)
        for mode, suffix in MODES.items():
            with self.subTest(mode=mode):
                colors = DOCUMENT['palettes'][mode]
                palette_doc = tomllib.loads((THEME / f'palette{suffix}.toml').read_text())
                self.assertEqual(palette_doc['styling']['palette'], colors)
                kitty = dict(line.split() for line in (THEME / f'kittycolors{suffix}.conf').read_text().splitlines())
                self.assertEqual(kitty['foreground'], colors['fg'])
                for index in range(1, 16):
                    self.assertGreaterEqual(contrast(kitty[f'color{index}'], colors['bg']), 4.5)
                wp_path = THEME / f'wp{suffix}.png'
                with Image.open(wp_path) as image:
                    if wp_path.stat().st_size >= 100_000:
                        self.assertEqual(image.size, (3840, 2160))
                    else:
                        self.assertGreater(image.size[0], 0)
                    image.verify()

    def test_smooth_materials_parse_for_both_modes(self):
        for mode in MODES:
            with self.subTest(mode=mode):
                colors = palette(mode)
                with tempfile.TemporaryDirectory() as directory:
                    path = Path(directory) / 'gtk-apps-theme.json'
                    path.write_text(json.dumps(colors))
                    self.assertEqual(load_palette(path)['material'], 'cloud')
                settings = settings_css(colors)
                picker = picker_shell_css(colors, '.picker-root')
                self.assertNotIn('weave-', picker + settings)
                self.assertIn('.card dropdown > button', settings)
                self.assertIn('.card fontbutton > button', settings)
                self.assertIn('font-family: "Fraunces"', picker)
                self.assertIn('.card switch:checked', settings)
                self.assertIn('.card scale highlight', settings)
                shell = material_css(colors, '.speech-pill', compact=True)
                self.assertIn('.speech-pill', shell)
                provider = Gtk.CssProvider()
                errors = []
                provider.connect('parsing-error', lambda _provider, _section, error: errors.append(str(error)))
                provider.load_from_string(settings + picker + shell)
                self.assertEqual(errors, [])

    def test_icon_resolution_and_custom_launcher_precedence(self):
        for mode in MODES:
            with self.subTest(mode=mode):
                colors = palette(mode)
                icon = gicon('kanso-wifi-symbolic', colors)
                self.assertIsInstance(icon, Gio.FileIcon)
                self.assertEqual(icon.get_file().get_path(), str(THEME / f'icons/{mode}/wifi.svg'))
                self.assertIsInstance(gicon('kanso-unknown-symbolic', colors), Gio.ThemedIcon)
                emblem = launcher_gicon({'launcher_icon': 'theme', 'launcher_custom_icon': ''}, colors)
                self.assertEqual(emblem.get_file().get_path(), str(THEME / 'emblem.svg'))
                personal = THEME / f'icons/{mode}/wifi.svg'
                custom = launcher_gicon({'launcher_icon': 'theme', 'launcher_custom_icon': str(personal)}, colors)
                self.assertEqual(custom.get_file().get_path(), str(personal))

    def test_private_font_registration_and_shared_lock_clock(self):
        from gi.repository import PangoCairo
        colors = palette('light')
        register(colors)
        font_map = PangoCairo.FontMap.get_default()
        self.assertTrue({'Fraunces', 'Plus Jakarta Sans'} <= {f.get_name() for f in font_map.list_families()})
        self.assertEqual(bar_font(colors, {'font': 'theme'}), 'Plus Jakarta Sans Semi-Bold 10')
        for mode, suffix in MODES.items():
            with self.subTest(mode=mode):
                palette_path = THEME / f'palette{suffix}.toml'
                lock = render_lock(palette_path, mode)
                self.assertIn('font_family = Inter\n', lock)
                self.assertIn(f' nunito {mode} ', lock)
                self.assertIn('rounding = 30', lock)

    def test_switcher_dry_runs_choose_mode_wallpaper_without_writes(self):
        for mode, suffix in MODES.items():
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                home = Path(directory)
                env = {**os.environ, 'HOME': str(home), 'XDG_CONFIG_HOME': str(home / 'config'),
                       'XDG_STATE_HOME': str(home / 'state'), 'XDG_DATA_HOME': str(home / 'data')}
                run = subprocess.run(
                    [str(ROOT / 'scripts/switch_theme.sh'), '--dry-run', '--mode', mode, 'cloud'],
                    cwd=ROOT, env=env, capture_output=True, text=True, timeout=30, check=True,
                )
                self.assertIn(f'wallpaper: {THEME / f"wp{suffix}.png"}\n', run.stdout)
                self.assertEqual(list(home.iterdir()), [])
