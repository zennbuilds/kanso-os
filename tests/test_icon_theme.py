"""Regression tests for the universal multi-layer tintable SVG icon system."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

import render_icon_theme as rit
from settings_backend import Backend, Preferences, SettingsError
from shell_icons import gicon
from shell_preferences import launcher_gicon, validate as validate_shell


class IconThemeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mono_doc = json.loads((ROOT / 'themes/dot_mono/theme.json').read_text(encoding='utf-8'))
        cls.spec_doc = json.loads((ROOT / 'themes/dot_spectrum/theme.json').read_text(encoding='utf-8'))

    def test_canonical_sources_and_manifest_are_valid_xml(self):
        src = ROOT / 'assets/icons/kanso-dot-src'
        manifest = json.loads((src / 'manifest.json').read_text(encoding='utf-8'))
        icons = manifest['icons']
        self.assertGreaterEqual(len(icons), 80)
        for rel_key, entry in icons.items():
            svg_path = src / entry['category'] / f"{entry['name']}.svg"
            self.assertTrue(svg_path.is_file(), f'Missing canonical SVG: {svg_path}')
            raw = svg_path.read_text(encoding='utf-8')
            ET.fromstring(raw)
            if entry['category'] != 'shell':
                self.assertIn('<!--PLATE-->', raw, f'Missing <!--PLATE--> marker in {rel_key}')

    def test_refresh_notifies_running_kde_apps_after_removing_the_disk_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / 'icon-cache.kcache'
            cache.touch()

            def emit(command, **_kwargs):
                self.assertFalse(cache.exists())
                self.assertEqual(command, [
                    'gdbus', 'emit', '--session', '--object-path', '/KIconLoader',
                    '--signal', 'org.kde.KIconLoader.iconChanged', 'int32 0',
                ])

            with patch.dict('os.environ', {'XDG_CACHE_HOME': directory}), \
                    patch.object(rit.subprocess, 'run', side_effect=emit) as signal:
                rit.refresh_kde_icons()
                signal.assert_called_once()

    def test_builtin_compile_all_modes_shapes_and_tints_valid_xml(self):
        cases = [
            ('match_theme', 'dark', 'dot_mono', self.mono_doc['palettes']['dark'], '#7aa8ff', 'auto', 'circle'),
            ('match_theme', 'light', 'dot_mono', self.mono_doc['palettes']['light'], '#7aa8ff', 'auto', 'circle'),
            ('match_theme', 'dark', 'dot_spectrum', self.spec_doc['palettes']['dark'], '#7aa8ff', 'auto', 'circle'),
            ('match_theme', 'light', 'dot_spectrum', self.spec_doc['palettes']['light'], '#7aa8ff', 'squircle', 'squircle'),
            ('monochrome', 'dark', 'dot_mono', self.mono_doc['palettes']['dark'], '#7aa8ff', 'circle', 'circle'),
            ('custom', 'dark', 'dot_mono', self.mono_doc['palettes']['dark'], '#7c3aed', 'squircle', 'squircle'),
            ('custom', 'light', 'dot_mono', self.mono_doc['palettes']['light'], '#2563eb', 'squircle', 'squircle'),
        ]
        for mode, appearance, tid, palette, tint, shape, expected_shape in cases:
            with self.subTest(mode=mode, appearance=appearance, tid=tid, tint=tint, shape=shape):
                with tempfile.TemporaryDirectory() as tmp:
                    state = Path(tmp) / 'state'
                    xdg_data = Path(tmp) / 'share'
                    res = rit.compile_icon_theme(
                        mode=mode,
                        appearance=appearance,
                        theme_id=tid,
                        palette=palette,
                        tint_color=tint,
                        shape=shape,
                        state_dir=state,
                        xdg_data_home=xdg_data,
                        base_icon_dir=None,
                        validate_xml=True,
                    )
                    self.assertEqual(res['icon_theme'], 'kanso-custom')
                    self.assertEqual(res['shape'], expected_shape)
                    self.assertEqual(res['source'], 'kanso-dot-src')
                    self.assertGreaterEqual(res['icon_count'], 80)
                    self.assertGreaterEqual(res['alias_count'], 100)
                    self.assertLess(res['elapsed_ms'], 1000.0)

                    out_dir = Path(res['compiled_dir'])
                    index = (out_dir / 'index.theme').read_text(encoding='utf-8')
                    expected_inherit = 'WhiteSur-dark' if appearance == 'dark' else 'WhiteSur-light'
                    self.assertIn(f'Inherits={expected_inherit},Adwaita,hicolor', index)
                    self.assertTrue((xdg_data / 'icons/kanso-custom').is_symlink())
                    self.assertEqual((xdg_data / 'icons/kanso-custom').resolve(), out_dir.resolve())

                    # Verify zero unresolved placeholders and valid XML across compiled SVGs.
                    for svg in out_dir.rglob('*.svg'):
                        if svg.is_symlink():
                            self.assertTrue(svg.resolve().is_file(), f'Broken symlink: {svg}')
                            continue
                        content = svg.read_text(encoding='utf-8')
                        self.assertNotIn('{{', content, f'Unresolved token in {svg}')
                        ET.fromstring(content)

                    # Custom shell icon resolution picks compiled SVGs cleanly.
                    pal = {**palette, 'theme': tid, 'material': tid, 'icon_shell_dir': res['shell_dir']}
                    wifi = gicon('kanso-wifi-symbolic', pal)
                    self.assertEqual(wifi.get_file().get_path(), str(out_dir / 'shell/wifi.svg'))
                    emblem = launcher_gicon(validate_shell({}), pal)
                    self.assertEqual(emblem.get_file().get_path(), str(out_dir / 'shell/dot-emblem.svg'))

    def test_whitesur_runtime_tinting_preserves_squircle_and_applies_custom_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mock_ws = root / 'WhiteSur'
            (mock_ws / 'apps/scalable').mkdir(parents=True)
            (mock_ws / 'places/scalable').mkdir(parents=True)
            # Mock WhiteSur SVGs including ones we override (dolphin / books) and ones we tint (firefox / folder)
            (mock_ws / 'apps/scalable/firefox.svg').write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64">'
                '<rect x="4" y="4" width="56" height="56" rx="13" fill="#ff6611"/>'
                '<circle cx="32" cy="32" r="14" fill="#ffffff"/>'
                '</svg>\n',
                encoding='utf-8',
            )
            (mock_ws / 'apps/scalable/firefox-esr.svg').symlink_to('firefox.svg')
            (mock_ws / 'apps/scalable/system-file-manager.svg').write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64">'
                '<rect x="4" y="4" width="56" height="56" rx="13" fill="#2299ff"/><text>FINDER_OLD</text></svg>\n',
                encoding='utf-8',
            )
            (mock_ws / 'apps/scalable/accessories-dictionary.svg').write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64">'
                '<rect x="4" y="4" width="56" height="56" rx="13" fill="#cc3333"/><text>AA_OLD</text></svg>\n',
                encoding='utf-8',
            )
            (mock_ws / 'places/scalable/default-folder.svg').write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64">'
                '<rect x="6" y="14" width="52" height="38" rx="6" fill="#44aaee"/></svg>\n',
                encoding='utf-8',
            )
            (mock_ws / 'mimes/scalable').mkdir(parents=True)
            (mock_ws / 'mimes/scalable/application-pdf.svg').write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64">'
                '<defs><linearGradient id="abc"><stop offset="0" stop-color="#e11d48"/></linearGradient></defs>'
                '<rect x="8" y="4" width="48" height="56" rx="6" fill="url(#abc)"/>'
                '<use href="#def"/></svg>\n',
                encoding='utf-8',
            )
            (mock_ws / 'devices/scalable').mkdir(parents=True)
            (mock_ws / 'devices/scalable/drive-harddisk.svg').write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64">'
                '<rect x="8" y="10" width="48" height="44" rx="6" fill="#3377f4"/></svg>\n',
                encoding='utf-8',
            )
            (mock_ws / 'categories/32').mkdir(parents=True)
            (mock_ws / 'categories/32/applications-development.svg').write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32">'
                '<rect x="2" y="2" width="28" height="28" rx="6" fill="#3377f4"/></svg>\n',
                encoding='utf-8',
            )

            state = root / 'state'
            res = rit.compile_icon_theme(
                mode='custom',
                appearance='dark',
                theme_id='dot_mono',
                palette=self.mono_doc['palettes']['dark'],
                tint_color='#7c3aed',
                shape='auto',
                state_dir=state,
                xdg_data_home=root / 'share',
                base_icon_dir=mock_ws,
                validate_xml=True,
            )
            self.assertEqual(res['source'], 'whitesur-tinted')
            self.assertEqual(res['shape'], 'squircle')

            out = Path(res['compiled_dir'])
            # WhiteSur Firefox was dynamically tinted (no original orange #ff6611, no circle clipPath)
            ff = (out / 'scalable/apps/firefox.svg').read_text(encoding='utf-8')
            self.assertNotIn('#ff6611', ff)
            self.assertNotIn('clipPath', ff)
            ET.fromstring(ff)
            self.assertTrue((out / 'scalable/apps/firefox-esr.svg').is_symlink())

            # WhiteSur mimes/scalable, devices/scalable, and categories/32 are tinted while preserving url(#id)/href="#id".
            pdf = (out / 'scalable/mimetypes/application-pdf.svg').read_text(encoding='utf-8')
            self.assertNotIn('#e11d48', pdf)
            self.assertIn('url(#abc)', pdf)
            self.assertIn('href="#def"', pdf)
            ET.fromstring(pdf)
            hdd = (out / 'scalable/devices/drive-harddisk.svg').read_text(encoding='utf-8')
            self.assertNotIn('#3377f4', hdd)
            ET.fromstring(hdd)
            dev_cat = (out / 'scalable/categories/applications-development.svg').read_text(encoding='utf-8')
            self.assertNotIn('#3377f4', dev_cat)
            ET.fromstring(dev_cat)
            index_txt = (out / 'index.theme').read_text(encoding='utf-8')
            self.assertIn('scalable/devices', index_txt)
            self.assertIn('FollowsColorScheme=true', index_txt)

            # Custom overrides replaced Finder-face dolphin and Aa-badged books/dictionary cleanly!
            fm = (out / 'scalable/apps/system-file-manager.svg').read_text(encoding='utf-8')
            self.assertNotIn('FINDER_OLD', fm)
            self.assertIn('fm-top-drawer', fm)
            self.assertTrue((out / 'scalable/apps/dolphin.svg').is_symlink())

            books = (out / 'scalable/apps/accessories-dictionary.svg').resolve().read_text(encoding='utf-8')
            self.assertNotIn('AA_OLD', books)
            self.assertIn('bk-page-l', books)

            # OpenClaw icon and StartupWMClass alias are present and valid SVG.
            openclaw = (out / 'scalable/apps/openclaw.svg').read_text(encoding='utf-8')
            ET.fromstring(openclaw)
            self.assertTrue((out / 'scalable/apps/ai.openclaw.Desktop.svg').is_symlink())
            self.assertEqual((out / 'scalable/apps/ai.openclaw.Desktop.svg').resolve(), (out / 'scalable/apps/openclaw.svg').resolve())

    def test_whitesur_mode_returns_classic_theme_without_compiling(self):
        with tempfile.TemporaryDirectory() as tmp:
            res = rit.compile_icon_theme(
                mode='whitesur',
                appearance='dark',
                theme_id='dot_mono',
                palette=self.mono_doc['palettes']['dark'],
                state_dir=Path(tmp) / 'state',
                xdg_data_home=None,
            )
            self.assertEqual(res['icon_theme'], 'WhiteSur-dark')
            self.assertEqual(res['icon_count'], 0)
            self.assertEqual(res['shell_dir'], '')

    def test_ensure_existing_pack_link_heals_missing_xdg_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / 'state'
            pack = state / 'icons' / 'kanso-custom'
            pack.mkdir(parents=True)
            (pack / 'index.theme').write_text('[Icon Theme]\nName=Kanso Custom\n', encoding='utf-8')
            xdg = root / 'data'
            self.assertTrue(rit.ensure_existing_pack_link(state, xdg))
            link = xdg / 'icons' / 'kanso-custom'
            self.assertTrue(link.is_symlink())
            self.assertEqual(link.resolve(), pack.resolve())
            # Idempotent on a second call.
            self.assertTrue(rit.ensure_existing_pack_link(state, xdg))

    def test_ensure_existing_pack_link_noops_without_pack(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertFalse(rit.ensure_existing_pack_link(root / 'state', root / 'data'))
            self.assertFalse((root / 'data' / 'icons' / 'kanso-custom').exists())
            self.assertFalse(rit.ensure_existing_pack_link(root / 'state', None))

    def test_preferences_validation_rejects_invalid_icon_style(self):
        for bad in (
            {'mode': 'neon', 'tint_color': '#7c3aed', 'shape': 'auto'},
            {'mode': 'custom', 'tint_color': 'purple', 'shape': 'auto'},
            {'mode': 'custom', 'tint_color': '#7c3aed', 'shape': 'hexagon'},
            'not-a-dict',
        ):
            with self.subTest(bad=bad), self.assertRaises(SettingsError):
                Preferences.validate({'appearance': {'icon_style': bad}})

    def test_backend_icon_style_change_validates_before_saving(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / 'repo'
            (repo / 'settings').mkdir(parents=True)
            (repo / 'settings/defaults.json').write_bytes((ROOT / 'settings/defaults.json').read_bytes())
            state = root / 'state'
            state.mkdir()
            (state / 'active-theme').write_text('dot_mono')
            (state / 'appearance-mode').write_text('dark')
            backend = Backend(state=state)
            backend.preferences = Preferences(state, repo)
            backend.preferences.initialize()
            before = backend.preferences.read()
            with self.assertRaises(SettingsError):
                backend.icon_style_change(mode='custom', tint_color='not-a-hex')
            self.assertEqual(backend.preferences.read(), before)

    def test_icon_pack_cache_reuses_compiled_pack_on_revisit(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / 'state'
            xdg_data = Path(tmp) / 'share'
            first = rit.compile_icon_theme(
                mode='monochrome',
                appearance='dark',
                theme_id='dot_mono',
                palette=self.mono_doc['palettes']['dark'],
                state_dir=state,
                xdg_data_home=xdg_data,
                base_icon_dir=None,
            )
            self.assertFalse(first['cached'])
            second = rit.compile_icon_theme(
                mode='monochrome',
                appearance='dark',
                theme_id='dot_mono',
                palette=self.mono_doc['palettes']['dark'],
                state_dir=state,
                xdg_data_home=xdg_data,
                base_icon_dir=None,
            )
            self.assertTrue(second['cached'])
            self.assertEqual(second['icon_count'], first['icon_count'])
            self.assertTrue((xdg_data / 'icons/kanso-custom').is_symlink())
            self.assertTrue((Path(second['compiled_dir']) / 'index.theme').is_file())

    def test_whitesur_pkgbuild_pins_commit_and_installs_gpl_license(self):
        pkgbuild = (ROOT / 'packaging/whitesur-icon-theme/PKGBUILD').read_text(encoding='utf-8')
        self.assertIn("license=('GPL-3.0-only')", pkgbuild)
        self.assertIn('/usr/share/licenses/${pkgname}/COPYING', pkgbuild)
        self.assertIn('#commit=', pkgbuild)

    def test_custom_shell_icons_limited_to_dot_and_never_shadow_symbolic_emblems(self):
        self.assertTrue(rit.should_use_custom_shell_icons('match_theme', 'dot_mono'))
        self.assertTrue(rit.should_use_custom_shell_icons('match_theme', 'dot_spectrum'))
        self.assertFalse(rit.should_use_custom_shell_icons('match_theme', 'sea_glass'))
        self.assertFalse(rit.should_use_custom_shell_icons('match_theme', 'y2k'))
        self.assertFalse(rit.should_use_custom_shell_icons('match_theme', 'catppuccin_mocha'))
        self.assertFalse(rit.should_use_custom_shell_icons('custom', 'sea_glass'))
        with tempfile.TemporaryDirectory() as tmp:
            res = rit.compile_icon_theme(
                mode='match_theme',
                appearance='dark',
                theme_id='sea_glass',
                palette=self.mono_doc['palettes']['dark'],
                state_dir=Path(tmp) / 'state',
                xdg_data_home=Path(tmp) / 'share',
                base_icon_dir=None,
            )
            self.assertEqual(res['shell_dir'], '')
            out = Path(res['compiled_dir'])
            self.assertFalse((out / 'scalable/status').exists())
            self.assertNotIn('scalable/status', (out / 'index.theme').read_text(encoding='utf-8'))

    def test_dot_spectrum_shell_icons_use_per_icon_hues_and_moon_has_no_speck(self):
        palette = self.spec_doc['palettes']['dark']
        moon = (ROOT / 'assets/icons/kanso-dot-src/shell/moon.svg').read_text(encoding='utf-8')
        self.assertNotIn('<circle', moon)
        colors = {}
        for role in ('iris', 'sky', 'mint', 'coral', 'butter', 'neutral'):
            tokens = rit.derive_icon_tokens(
                mode='match_theme', appearance='dark', theme_id='dot_spectrum',
                palette=palette, spectrum_role=role, is_shell=True,
            )
            colors[role] = tokens['LAYER_3']
        self.assertEqual(len(set(colors.values())), 6)
        self.assertEqual(colors['neutral'], palette['fg'])
        self.assertNotEqual(colors['iris'], palette['fg'])
        self.assertNotEqual(colors['butter'], palette['fg'])


if __name__ == '__main__':
    unittest.main()
