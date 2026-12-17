"""Theme identity follows appearance while personal choices survive upgrades."""
import json
from pathlib import Path
import tempfile
import unittest

import gi
gi.require_version("PangoCairo", "1.0")
from gi.repository import PangoCairo
from gtk_menu import load_palette, load_themes
from settings_backend import Preferences
from settings_schema import CURRENT_SCHEMA, migrate
from shell_preferences import launcher_gicon, validate
from shell_typography import bar_font, css, register
from theme_engine import validate as validate_theme

ROOT = Path(__file__).resolve().parents[1]


class ThemeTypographyTests(unittest.TestCase):
    def test_stock_identity_migrates_once_and_personal_choices_keep_exact_backup(self):
        stock = migrate({'schema_version': 10, 'shell': {'font': 'Sans 11', 'launcher_icon': 'shooting_star'}})
        self.assertEqual(stock['shell']['font'], 'theme')
        self.assertEqual(stock['shell']['launcher_icon'], 'theme')
        self.assertEqual(stock['schema_version'], CURRENT_SCHEMA)
        self.assertEqual(migrate(stock), stock)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); repo = root/'repo'; (repo/'settings').mkdir(parents=True)
            original = json.dumps({'schema_version': 10, 'shell': {'font': 'Monospace Bold 12', 'launcher_icon': 'spark', 'launcher_custom_icon': '/tmp/personal.svg'}, 'unknown': [4]}, indent=4).encode()
            (repo/'settings/preferences.json').write_bytes(original)
            prefs = Preferences(root/'state', repo); prefs.initialize()
            self.assertEqual(next((root/'state/settings-migrations').glob('schema-10-*')).read_bytes(), original)
            data = prefs.read()
            self.assertEqual(data['shell']['font'], 'Monospace Bold 12')
            self.assertEqual(data['shell']['launcher_icon'], 'spark')
            self.assertEqual(data['shell']['launcher_custom_icon'], '/tmp/personal.svg')
            self.assertEqual(data['unknown'], [4])

    def test_theme_configs_valid(self):
        for theme_id in ('y2k', 'y2k_light', 'dot_mono', 'dot_spectrum', 'sea_glass'):
            data = json.loads((ROOT/f'themes/{theme_id}/theme.json').read_text())
            self.assertIn('typography', data)
            validate_theme(data)


    def test_bundled_faces_load_and_theme_switch_has_readable_fallback(self):
        # A launcher may already have measured Sans before a theme switch.
        PangoCairo.FontMap.get_default().list_families()
        register({'theme': 'y2k'})
        register({'theme': 'dot_mono'})
        register({'theme': 'sea_glass'})
        families = {family.get_name() for family in PangoCairo.FontMap.get_default().list_families()}
        self.assertTrue({'Audiowide', 'Exo 2', 'Doto', 'Inter', 'Fredoka', 'Nunito'} <= families)
        self.assertEqual(bar_font({'theme': 'y2k'}, validate({})), 'Audiowide Italic 10')
        self.assertEqual(bar_font({'theme': 'y2k_light'}, validate({})), 'Adwaita Sans Semi-Bold 10')
        self.assertEqual(bar_font({'theme': 'dot_mono'}, validate({})), 'Doto Black 15')
        self.assertEqual(bar_font({'theme': 'dot_spectrum'}, validate({})), 'Doto Black 15')
        self.assertEqual(bar_font({'theme': 'sea_glass'}, validate({})), 'Fredoka Semi-Bold 11')
        self.assertEqual(bar_font({'theme': 'catppuccin_mocha'}, validate({})), 'Sans 11')
        self.assertEqual(bar_font({'theme': 'y2k'}, validate({'font': 'Monospace 12'})), 'Monospace 12')
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary)/'palette.json'
            path.write_text(json.dumps({'theme': 'y2k', 'material': 'y2k_v2'}))
            self.assertEqual(load_palette(path)['theme'], 'y2k')
            path.write_text(json.dumps({'theme': '../private'}))
            self.assertNotIn('theme', load_palette(path))

    def test_shared_label_headroom_prevents_glyph_top_clipping(self):
        # Every custom app inherits this rule via shell_typography.css();
        # bundled rounded fonts reach within ~1px of the layout top at small
        # sizes, so labels need leading + padding headroom everywhere.
        for theme in ('sea_glass', 'y2k', 'dot_mono', 'cloud'):
            with self.subTest(theme=theme):
                generated = css({'theme': theme})
                self.assertIn('label { line-height: 1.3; padding-top: 1px; padding-bottom: 1px; }', generated)
                self.assertNotIn('line-height: 1.05;', generated)
                self.assertNotIn('line-height: 1.0;', generated)

    def test_picker_titles_use_display_face_or_adwaita_sans(self):
        for theme, face in (('y2k', 'Audiowide'), ('y2k_air', 'Adwaita Sans'), ('dot_mono', 'Doto'), ('dot_spectrum', 'Doto'), ('sea_glass', 'Fredoka'), ('catppuccin_mocha', 'Adwaita Sans')):
            with self.subTest(theme=theme):
                title_rules = css({'theme': theme}, picker_title=True).split('.picker-root .title {')[1]
                self.assertIn(f'font-family: "{face}", sans-serif;', title_rules)
                self.assertNotIn('.picker-root .title', css({'theme': theme}))

    def test_theme_emblem_and_explicit_personal_icon_precedence(self):
        settings = validate({})
        icon = launcher_gicon(settings, {'theme': 'y2k'})
        self.assertEqual(icon.get_file().get_path(), str(ROOT/'themes/y2k/emblem.svg'))
        dot_icon = launcher_gicon(settings, {'theme': 'dot_mono'})
        self.assertEqual(dot_icon.get_file().get_path(), str(ROOT/'themes/dot_mono/emblem.svg'))
        self.assertEqual(launcher_gicon(settings, {'theme': 'catppuccin_mocha'}).get_names()[0], 'kanso-logo-symbolic')
        self.assertEqual(launcher_gicon(validate({'launcher_icon': 'kanso'}), {'theme': 'y2k'}).get_names()[0], 'kanso-logo-symbolic')
        self.assertEqual(launcher_gicon(validate({'launcher_icon': 'orbit'}), {'theme': 'y2k'}).get_names()[0], 'kanso-orbit-symbolic')
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary)/'personal.svg'; path.write_text('<svg/>')
            self.assertEqual(launcher_gicon(validate({'launcher_custom_icon': str(path)}), {'theme':'y2k'}).get_file().get_path(), str(path))

    def test_typography_metadata_rejects_css_and_invalid_sizes(self):
        document = json.loads((ROOT/'themes/y2k/theme.json').read_text())
        for bad in ({'body': 'Exo 2'}, {'body': 'a"; color:red;', 'display':'Audiowide', 'bar':'Exo 2 11'}, {'body':'Exo 2', 'display':'Audiowide', 'bar':'Exo 2 90'}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_theme({**document, 'typography': bad})

    def test_load_themes_deduplicates_overlapping_directories(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / 'state'
            (state / 'themes').mkdir(parents=True)
            # Recreate an existing builtin theme directory in state
            dup = state / 'themes' / 'dot_mono'
            dup.mkdir()
            (dup / 'palette.toml').write_text('[styling.palette]\nbg="#000000"\nsurface="#111111"\nfg="#ffffff"\nfg-muted="#888888"\nprimary="#ff0000"\n')
            entries, _ = load_themes(ROOT / 'themes', state)
            names = [e.name for e in entries if not e.toggle_mode]
            self.assertEqual(len(names), len(set(names)))
