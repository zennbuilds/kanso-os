"""Environment sampling, preference fallback and readable selected glyphs."""
from pathlib import Path
import tempfile
import unittest

from PIL import Image
from shell_inlay import Lighting, cover_point, ink_colors
from theme_engine import contrast


def hex_color(rgb):
    return '#' + ''.join(f'{round(c*255):02x}' for c in rgb)


class InlayTests(unittest.TestCase):
    def test_wallpaper_cover_crop_maps_center_and_clamps_edges(self):
        self.assertEqual(cover_point((200, 100), (100, 100), (50, 50)), (100, 50))
        self.assertEqual(cover_point((200, 100), (100, 100), (0, 0)), (50, 0))
        self.assertEqual(cover_point((100, 200), (100, 100), (0, 0)), (0, 50))
        self.assertEqual(cover_point((100, 100), (100, 100), (-50, 500)), (0, 99))

    def test_changed_wallpaper_refreshes_light_map_and_missing_image_falls_back(self):
        light = Lighting()
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary)/'wallpaper.png'
            Image.new('RGB', (320, 180), 'blue').save(path)
            light.update({'theme':'y2k'}, path)
            self.assertEqual(light.image.getpixel((0, 0)), (0, 0, 255))
            Image.new('RGB', (320, 180), 'red').save(path)
            light.update({'theme':'y2k'}, path)
            self.assertEqual(light.image.getpixel((0, 0)), (255, 0, 0))
            light.update({'theme':'monochrome'}, path)
            self.assertFalse(light.enabled)
            self.assertIsNone(light.image)
            light.update({'theme':'y2k'}, path)
            self.assertEqual(light.image.getpixel((0, 0)), (255, 0, 0))
            path.unlink()
            light.update({'theme':'y2k'}, path)
            self.assertIsNone(light.image)
            light.update({'theme':'monochrome'}, path)
            self.assertFalse(light.enabled)

    def test_other_themes_unrooted_widgets_and_minimal_use_original_snapshot(self):
        class Root:
            def has_css_class(self, name):
                return name == 'shell-minimal'
        class Widget:
            root = Root()
            def get_root(self):
                return self.root
        widget = Widget()
        light = Lighting()
        calls = []
        for palette, root in (({'theme':'monochrome'}, Root()), ({'theme':'y2k'}, None),
                              ({'theme':'y2k'}, Root())):
            light.palette, widget.root = palette, root
            light.paint(widget, 'original', calls.append)
        self.assertEqual(calls, ['original'] * 3)

    def test_reflection_changes_tint_without_losing_selected_number_contrast(self):
        blue = ink_colors((.2, .5, 1.))
        warm = ink_colors((1., .4, .2))
        self.assertNotEqual(blue, warm)
        for reflection in ((0., 0., 0.), (1., 1., 1.), (.2, .5, 1.)):
            for color in ink_colors(reflection, light=True):
                self.assertGreaterEqual(contrast(hex_color(color), '#c1e6fb'), 4.5)
            for color in ink_colors(reflection, active=True):
                self.assertGreaterEqual(contrast(hex_color(color), '#5bc5df'), 4.5)
            for color in ink_colors(reflection):
                self.assertTrue(all(0 <= channel <= 1 for channel in color))
