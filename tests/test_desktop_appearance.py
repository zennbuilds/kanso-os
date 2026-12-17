import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from desktop_appearance import ROOT, palette, contrast


class AppearanceTests(unittest.TestCase):
    def colors(self, background):
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)
            (repo / 'settings').mkdir()
            (repo / 'settings/preferences.json').write_text(json.dumps({'appearance': {'theme': 'dot_mono', 'mode': 'light', 'system_background': background}}))
            target = repo / 'themes/dot_mono/palette-light.toml'
            target.parent.mkdir(parents=True)
            target.write_bytes((ROOT / 'themes/dot_mono/palette-light.toml').read_bytes())
            return palette(repo)

    def test_custom_dark_background_has_readable_text_fields_and_errors(self):
        colors = self.colors('#080b10')
        for key in ('fg', 'primary', 'red'):
            self.assertGreaterEqual(contrast(colors[key], colors['bg']), 4.5)
        self.assertGreaterEqual(contrast(colors['fg'], colors['surface']), 4.5)

    def test_gray_background_uses_the_more_legible_text_color(self):
        colors = self.colors('#808080')
        self.assertGreaterEqual(contrast(colors['fg'], colors['bg']), 4.5)

    def test_use_theme_restores_the_light_palette(self):
        colors = self.colors(None)
        self.assertEqual('#eceef2', colors['bg'])
        self.assertEqual('#111216', colors['fg'])

    def test_invalid_color_cannot_inject_styles(self):
        with self.assertRaises(ValueError):
            self.colors('#000000; background-image: url(bad)')
