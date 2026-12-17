"""The Y2K finish retains icon meaning, dynamic states and other-theme fallbacks."""
from pathlib import Path
import unittest
import xml.etree.ElementTree as ET

from shell_icons import gicon
from render_y2k_icons import ICONS, NS

ROOT = Path(__file__).resolve().parents[1]


class ThemeIconTests(unittest.TestCase):
    def test_modes_and_muted_dnd_variants_use_distinct_colored_files(self):
        for mode, fg in (('light', '#10394e'), ('dark', '#f0fcff')):
            palette = {'theme': 'y2k', 'fg': fg}
            for name in ('speaker', 'speaker-muted', 'notification'):
                icon = gicon(f'kanso-{name}-symbolic', palette)
                self.assertEqual(icon.get_file().get_path(), str(ROOT/f'themes/y2k/icons/{mode}/{name}.svg'))
            icon = gicon('notifications-disabled-symbolic', palette)
            self.assertEqual(Path(icon.get_file().get_path()).name, 'notifications-disabled.svg')
            self.assertEqual(gicon('computer-symbolic', palette).get_names()[0], 'computer-symbolic')

    def test_y2k_air_icons_resolve_to_air_assets(self):
        for mode, fg in (('light', '#10394e'), ('dark', '#f0fcff')):
            palette = {'theme': 'y2k_air', 'fg': fg}
            for name in ('speaker', 'speaker-muted', 'notification'):
                icon = gicon(f'kanso-{name}-symbolic', palette)
                self.assertEqual(icon.get_file().get_path(), str(ROOT/f'themes/y2k_air/icons/{mode}/{name}.svg'))

    def test_unrelated_themes_keep_symbolic_artwork(self):
        for theme in ('sea_glass', 'monochrome', ''):
            self.assertEqual(gicon('kanso-speaker-muted-symbolic', {'theme':theme}).get_names()[0], 'kanso-speaker-muted-symbolic')

    def test_gradient_finish_does_not_change_shared_geometry(self):
        shapes = {f'{{{NS}}}{name}' for name in ('path', 'circle', 'rect', 'ellipse', 'polygon', 'polyline')}
        def geometry(path):
            svg = ET.parse(path).getroot()
            return svg.get('viewBox'), [(e.tag, {k:v for k,v in e.attrib.items() if k not in ('fill', 'stroke')}) for e in svg.iter() if e.tag in shapes]
        for mode in ('light', 'dark'):
            for name in ICONS:
                self.assertEqual(geometry(ROOT/f'assets/shell/icons/kanso-{name}-symbolic.svg'),
                                 geometry(ROOT/f'themes/y2k/icons/{mode}/{name}.svg'))
