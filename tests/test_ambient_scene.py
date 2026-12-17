"""Rendering and boundary checks for the ambient screen."""
from pathlib import Path
import sys
import tempfile
import unittest

import cairo
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from login_clock import CLOCK_FONTS, render_clock
from login_style import clock_face
from scene_visuals import AmbientScene, LogoBounce, blurred_wallpaper
from theme_engine import catalog


class AmbientSceneTests(unittest.TestCase):
    def test_logo_reflects_from_walls_and_all_clock_edges(self):
        clock = (80, 80, 140, 130)
        wall = LogoBounce(x=185, y=30, travel=(190, 190))
        x, y = wall.position(200, 200, 10, .1, clock)
        self.assertAlmostEqual(x, 185.6)
        self.assertAlmostEqual(y, 36.9)
        self.assertEqual(wall.vx, -94)

        # Each trajectory crosses the boundary within one frame. The unused
        # part of the frame carries the logo away from the point of contact.
        impacts = (
            (65, 85, 94, 69, 65.6, 91.9, -94, 69),
            (145, 90, -94, 69, 144.4, 96.9, 94, 69),
            (95, 65, 94, 69, 104.4, 68.1, 94, -69),
            (95, 135, 94, -69, 104.4, 131.9, 94, 69),
            (60.6, 63.1, 94, 69, 60.6, 63.1, -94, -69),
        )
        for x, y, vx, vy, expected_x, expected_y, expected_vx, expected_vy in impacts:
            bounce = LogoBounce(x, y, vx, vy, (190, 190))
            elapsed = .2 if (x, y) == (60.6, 63.1) else .1
            with self.subTest(x=x, y=y):
                new_x, new_y = bounce.position(200, 200, 10, elapsed, clock)
                self.assertAlmostEqual(new_x, expected_x)
                self.assertAlmostEqual(new_y, expected_y)
                self.assertEqual((bounce.vx, bounce.vy), (expected_vx, expected_vy))

    def test_bounce_stays_clear_and_resets_when_motion_is_disabled(self):
        size = 60
        left, top, right, bottom = clock = (200, 250, 600, 350)
        endpoints = []
        for hz in (60, 120, 144):
            with self.subTest(hz=hz):
                bounce = LogoBounce()
                start = bounce.position(800, 600, size, 0, clock)
                for frame in range(1, hz * 20 + 1):
                    x, y = bounce.position(800, 600, size, frame / hz, clock)
                    self.assertTrue(0 <= x <= 740 and 0 <= y <= 540)
                    self.assertTrue(x + size <= left + 1e-8 or x >= right - 1e-8 or
                                    y + size <= top + 1e-8 or y >= bottom - 1e-8)
                endpoints.append((x, y))
                self.assertEqual(bounce.position(800, 600, size, 0, clock), start)
        for x, y in endpoints[1:]:
            self.assertAlmostEqual(x, endpoints[0][0])
            self.assertAlmostEqual(y, endpoints[0][1])

    def test_wallpaper_blur_and_theme_clock_leave_corners_clear(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'current-wallpaper'
            wallpaper = Image.new('RGB', (540, 540), '#000000')
            ImageDraw.Draw(wallpaper).rectangle((270, 0, 539, 539), fill='#ffffff')
            wallpaper.save(path, format='PNG')
            blurred = blurred_wallpaper(path)
            self.assertEqual(blurred.getpixel((40, 270)), (0, 0, 0))
            self.assertEqual(blurred.getpixel((520, 270)), (255, 255, 255))
            self.assertTrue(0 < blurred.getpixel((269, 270))[0] < 255)

            colors = {'theme': 'dot_mono', 'fg': '#ffffff', 'bg': '#000000', 'primary': '#d53444'}
            scene = AmbientScene(path, colors, 'dark')
            self.assertEqual(scene.face, 'segments')
            self.assertTrue(scene.refresh_clock('09:41'))
            original = scene.clock_surface
            self.assertFalse(scene.refresh_clock('09:41'))
            self.assertIs(scene.clock_surface, original)
            self.assertTrue(scene.refresh_clock('09:42'))
            self.assertIsNot(scene.clock_surface, original)
            surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 800, 600)
            scene.paint_clock(cairo.Context(surface), 800, 600)
            self.assertFalse(any(surface.get_data()[:surface.get_stride()]))
            self.assertTrue(any(surface.get_data()))

    def test_available_themes_use_their_clock_faces(self):
        expected = {
            'dot_mono': 'segments', 'dot_spectrum': 'segments',
            'cloud': 'nunito', 'cloud_ink': 'fraunces_ink',
            'catppuccin_mocha': 'nunito', 'catppuccin_macchiato': 'nunito', 'catppuccin_frappe': 'nunito',
            'sea_glass': 'nunito',
            'y2k': 'glass', 'y2k_air': 'glass', 'y2k_light': 'glass',
        }
        with tempfile.TemporaryDirectory() as state:
            self.assertEqual({theme: clock_face(theme) for theme in catalog(state=Path(state))}, expected)
        self.assertEqual(clock_face('flex'), 'nunito')
        self.assertEqual(clock_face('custom_theme'), 'nunito')
        self.assertTrue(CLOCK_FONTS['nunito'].native_proportions)
        colors = {'fg': '#ffffff', 'surface': '#182033', 'primary': '#79b6fa'}
        for face in CLOCK_FONTS:
            with self.subTest(face=face):
                self.assertIsNotNone(render_clock('09:41', face, colors, 'dark').getbbox())
