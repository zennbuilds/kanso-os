"""Regression tests for the Dot theme family (dot_mono & dot_spectrum) and monochrome replacement."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

import dot_style
from gtk_menu import load_palette, load_themes
from shell_material import picker_shell_css
from shell_preferences import launcher_gicon, validate as validate_shell
from shell_typography import bar_font, css as typography_css, register
from theme_engine import BUILTINS, catalog, normalize_theme_id, theme_directory, validate


class DotThemeTests(unittest.TestCase):
    def test_dot_variants_replace_monochrome_and_validate(self):
        self.assertNotIn('monochrome', BUILTINS)
        self.assertFalse((ROOT / 'themes/monochrome').exists())
        self.assertEqual(BUILTINS['dot_mono'], 'Dot Monochrome')
        self.assertEqual(BUILTINS['dot_spectrum'], 'Dot Spectrum')
        self.assertEqual(normalize_theme_id('monochrome'), 'dot_mono')
        self.assertEqual(theme_directory('monochrome'), ROOT / 'themes/dot_mono')

        cat = catalog()
        self.assertIn('dot_mono', cat)
        self.assertIn('dot_spectrum', cat)
        self.assertNotIn('monochrome', cat)

        for tid in ('dot_mono', 'dot_spectrum'):
            tdir = ROOT / 'themes' / tid
            doc = json.loads((tdir / 'theme.json').read_text(encoding='utf-8'))
            validate(doc)
            self.assertEqual(doc['typography'], {'body': 'Inter', 'display': 'Doto', 'bar': 'Doto Black 15'})
            for hl_file in ('hyprland.lua', 'hyprland-light.lua'):
                hl_txt = (tdir / hl_file).read_text(encoding='utf-8')
                self.assertIn('dotSlide', hl_txt)
                self.assertIn('"windowsIn"', hl_txt)
                self.assertIn('"slide"', hl_txt)
                self.assertIn('PowerMenu', hl_txt)
                self.assertNotIn('popin', hl_txt)
            # Base hyprland.lua must source hyprland-theme.lua after default spring animations and picker rules.
            base_hl = (ROOT / 'configs/hypr/.config/hypr/hyprland.lua').read_text(encoding='utf-8')
            self.assertGreater(
                base_hl.index('hyprland-theme.lua'),
                base_hl.index('kanso-base-431b'),
            )
            for asset in (
                'palette.toml', 'palette-light.toml',
                'hyprland.lua', 'hyprland-light.lua',
                'kittycolors.conf', 'kittycolors-light.conf',
                'emblem.svg',
                'fonts/doto/OFL.txt', 'fonts/inter/OFL.txt',
            ):
                self.assertTrue((tdir / asset).is_file(), f'Missing {tid}/{asset}')
            ttfs = list((tdir / 'fonts').rglob('*.ttf'))
            self.assertGreaterEqual(len(ttfs), 2)
            for wp in ('wp.png', 'wp-light.png'):
                wp_path = tdir / wp
                with Image.open(wp_path) as img:
                    if wp_path.stat().st_size >= 100_000:
                        self.assertEqual(img.size, (3840, 2160), f'{tid}/{wp} must be 4K')
                    else:
                        self.assertGreater(img.size[0], 0)
                        self.assertGreater(img.size[1], 0)
                    self.assertEqual(img.mode, 'RGB')

    def test_dot_typography_and_material_css(self):
        register({'theme': 'dot_mono'})
        register({'theme': 'dot_spectrum'})
        for tid in ('dot_mono', 'dot_spectrum'):
            self.assertEqual(bar_font({'theme': tid}, validate_shell({})), 'Doto Black 15')
            doc = json.loads((ROOT / f'themes/{tid}/theme.json').read_text(encoding='utf-8'))
            for mode in ('dark', 'light'):
                p = {**doc['palettes'][mode], 'theme': tid, 'material': tid, 'surface_opacity': 0.96}
                s_css = dot_style.settings_css(p)
                m_css = picker_shell_css(p, '.picker-root')
                sh_css = dot_style.shell_css(p, validate_shell({}))
                t_css = typography_css(p, picker_title=True)
                self.assertIn('"Doto"', s_css)
                self.assertIn('font-weight: 900;', s_css)
                self.assertIn('font-size: 30px;', s_css)
                self.assertIn('font-weight: 900;', sh_css)
                self.assertIn('font-size: 20px;', sh_css)
                self.assertIn('.bar-row.bar-title label', sh_css)
                self.assertIn('"Doto"', t_css)
                self.assertIn('"Inter"', t_css)
                self.assertIn('box-shadow: none;', s_css)
                self.assertIn('box-shadow: none;', m_css)
                self.assertIn('border-radius: 999px;', sh_css)
                if tid == 'dot_mono':
                    # High-contrast inversion on active workspace pill
                    self.assertIn(f"background-color: {p['fg']};", sh_css)
                else:
                    # Pastel semantic readouts on dot_spectrum
                    self.assertIn(f"background-color: {p['primary']};", sh_css)
                    self.assertIn(f"color: {p['green']};", sh_css)
                    self.assertIn(f"color: {p['blue']};", sh_css)

    def test_dot_palette_and_emblem_resolution(self):
        with tempfile.TemporaryDirectory() as tmp:
            pfile = Path(tmp) / 'palette.json'
            for tid in ('dot_mono', 'dot_spectrum'):
                pfile.write_text(json.dumps({'theme': tid, 'material': tid}))
                loaded = load_palette(pfile)
                self.assertEqual(loaded['theme'], tid)
                self.assertEqual(loaded['material'], tid)
                emblem = launcher_gicon(validate_shell({}), loaded)
                self.assertEqual(emblem.get_file().get_path(), str(ROOT / f'themes/{tid}/emblem.svg'))

    def test_grouped_dot_category_in_theme_picker(self):
        for tid, variant in (('dot_mono', 'Monochrome'), ('dot_spectrum', 'Spectrum')):
            with tempfile.TemporaryDirectory() as tmp:
                state = Path(tmp)
                (state / 'active-theme').write_text(tid)
                (state / 'appearance-mode').write_text('dark')
                entries, _ = load_themes(ROOT / 'themes', state)
                by_name = {e.name: e for e in entries}
                self.assertIn('category_dot', by_name)
                self.assertEqual(by_name['category_dot'].label, f'Dot ({variant})')
                self.assertTrue(by_name['category_dot'].active)
                self.assertIn('dot', by_name['category_dot'].searchable)
                self.assertIn('monochrome', by_name['dot_mono'].searchable)
                self.assertIn('spectrum', by_name['dot_spectrum'].searchable)

    def test_switch_theme_dry_run_supports_dot_and_legacy_monochrome_alias(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {
                **os.environ,
                'HOME': tmp,
                'XDG_CONFIG_HOME': f'{tmp}/.config',
                'XDG_STATE_HOME': f'{tmp}/.local/state',
                'XDG_DATA_HOME': f'{tmp}/.local/share',
            }
            for target, expected in (('dot_mono', 'dot_mono'), ('dot_spectrum', 'dot_spectrum'), ('monochrome', 'dot_mono')):
                for mode in ('dark', 'light'):
                    proc = subprocess.run(
                        [str(ROOT / 'scripts/switch_theme.sh'), '--dry-run', '--no-reload', '--mode', mode, target],
                        capture_output=True,
                        text=True,
                        env=env,
                        check=True,
                    )
                    self.assertIn(f'Dry run: would activate {expected} ({mode} mode)', proc.stdout)
                    self.assertIn('Icon theme:', proc.stdout)
                    if target == 'monochrome':
                        self.assertIn('dot_mono', proc.stderr)

    def test_seven_segment_clock_has_beveled_bars_and_round_colon(self):
        from login_clock import render_clock

        image = render_clock('08:17', 'segments', {'fg': '#ffffff'}, 'dark')
        alpha = image.getchannel('A').point(lambda value: 255 if value >= 128 else 0)
        self.assertEqual(0, alpha.getpixel((100, 122)))  # The zero has no center bar.
        self.assertEqual(255, alpha.getpixel((228, 122)))  # The eight lights all seven.
        self.assertEqual(0, alpha.getpixel((53, 22)))  # The top bar has a cut corner.
        self.assertEqual(255, alpha.getpixel((55, 35)))
        colon = alpha.crop((292, 0, 348, image.height))
        self.assertEqual((16, 76, 40, 168), colon.getbbox())
        self.assertEqual(0, colon.getpixel((16, 76)))
        self.assertEqual(255, colon.getpixel((27, 76)))
        self.assertEqual(255, colon.getpixel((16, 87)))

        for numeral in '0123456789':
            face = render_clock(f'{numeral}{numeral}:{numeral}{numeral}', 'segments', {'fg': '#ffffff'}, 'dark')
            for left in (36, 164, 348, 476):
                with self.subTest(numeral=numeral, left=left):
                    digit = face.getchannel('A').crop((left, 0, left + 128, image.height))
                    _, top, _, bottom = digit.point(lambda value: 255 if value >= 128 else 0).getbbox()
                    self.assertEqual((22, 222), (top, bottom))

    def test_dot_hyprlock_and_hyprshell_renders(self):
        for tid in ('dot_mono', 'dot_spectrum'):
            for mode, fname in (('dark', 'palette.toml'), ('light', 'palette-light.toml')):
                palette_path = ROOT / 'themes' / tid / fname
                lock = subprocess.run(
                    [sys.executable, str(ROOT / 'scripts/render_hyprlock.py'), str(palette_path), mode],
                    capture_output=True,
                    text=True,
                    check=True,
                ).stdout
                self.assertIn(f' segments {mode} ', lock)
                self.assertIn('font_family = Inter', lock)
                self.assertIn('shadow_passes = 0', lock)

                shell_css = subprocess.run(
                    [sys.executable, str(ROOT / 'scripts/render_hyprshell.py'), str(palette_path)],
                    capture_output=True,
                    text=True,
                    check=True,
                ).stdout
                self.assertIn('border-radius: 20px;', shell_css)

    def test_switch_theme_publishes_nvim_kanso_generated_colorscheme(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / 'repo'
            home = root / 'home'
            nvim_dir = home / '.config/nvim'
            (nvim_dir / 'colors').mkdir(parents=True)
            shutil.copytree(ROOT / 'scripts', repo / 'scripts', ignore=shutil.ignore_patterns('__pycache__', 'vm'))
            (repo / 'themes').symlink_to(ROOT / 'themes')
            (repo / 'configs').mkdir()
            (repo / 'configs/nvim').symlink_to(ROOT / 'configs/nvim')
            (repo / 'settings').mkdir()
            shutil.copyfile(ROOT / 'settings/defaults.json', repo / 'settings/defaults.json')
            shutil.copyfile(ROOT / 'settings/defaults.json', repo / 'settings/preferences.json')
            tools = root / 'bin'
            tools.mkdir()
            for name, body in (
                ('gsettings', 'exit 0'),
                ('systemctl', 'exit 0'),
                ('hyprctl', 'exit 0'),
                ('writer', 'printf "%s" "${@: -1}" > "$2"'),
                ('reader', 'cat "$2"'),
            ):
                stub = tools / name
                stub.write_text(f'#!/bin/bash\n{body}\n', encoding='utf-8')
                stub.chmod(0o755)
            env = {
                **os.environ,
                'HOME': str(home),
                'PATH': f'{tools}:{os.environ.get("PATH", "")}',
                'XDG_CONFIG_HOME': str(home / '.config'),
                'XDG_STATE_HOME': str(home / '.local/state'),
                'XDG_DATA_HOME': str(home / '.local/share'),
                'XDG_CACHE_HOME': str(home / '.cache'),
                'KWRITE_CONFIG_BIN': str(tools / 'writer'),
                'KREAD_CONFIG_BIN': str(tools / 'reader'),
            }
            subprocess.run(
                [str(repo / 'scripts/switch_theme.sh'), '--no-reload', '--mode', 'dark', 'dot_mono'],
                capture_output=True,
                text=True,
                env=env,
                check=True,
            )
            link = nvim_dir / 'colors/kanso-generated.lua'
            self.assertTrue(link.is_symlink(), 'switch_theme.sh must publish nvim colors/kanso-generated.lua')
            self.assertEqual(link.resolve(), (ROOT / 'configs/nvim/.config/nvim/colors/kanso-generated.lua').resolve())
            self.assertEqual((home / '.local/state/kanso/nvim-theme').read_text().strip(), 'kanso-generated')


if __name__ == '__main__':
    unittest.main()
