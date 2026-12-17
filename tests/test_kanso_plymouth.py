#!/usr/bin/env python3
"""Regression tests for Kanso OS zero-delay Plymouth boot splash."""

from __future__ import annotations

import configparser
import re
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
THEME_DIR = REPO_ROOT / "system" / "plymouth" / "kanso"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import render_plymouth_assets  # noqa: E402


class TestPlymouthAssets(unittest.TestCase):
    def test_committed_assets_dimensions_and_rgba(self) -> None:
        for filename, expected_size in render_plymouth_assets.ASSET_SPECS.items():
            path = THEME_DIR / filename
            self.assertTrue(path.is_file(), f"Missing rendered Plymouth asset: {path}")
            with Image.open(path) as im:
                self.assertEqual(im.format, "PNG", filename)
                self.assertEqual(im.mode, "RGBA", filename)
                self.assertEqual(im.size, expected_size, filename)

    def test_renderer_runs_standalone_without_svg_deps(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kanso-plymouth-render-") as tmp:
            out_dir = Path(tmp)
            written = render_plymouth_assets.render_all(out_dir)
            self.assertEqual(set(written), set(render_plymouth_assets.ASSET_SPECS))
            for name, expected_size in render_plymouth_assets.ASSET_SPECS.items():
                with Image.open(written[name]) as im:
                    self.assertEqual(im.mode, "RGBA")
                    self.assertEqual(im.size, expected_size)

    def test_logo_exact_k_geometry_transparency_and_centering(self) -> None:
        with Image.open(THEME_DIR / "logo.png") as logo:
            w, h = logo.size
            self.assertEqual((w, h), (256, 256))

            # Corners & outer margin must be completely transparent (zero white box).
            for pt in ((0, 0), (255, 0), (0, 255), (255, 255), (12, 128), (244, 128), (128, 12), (128, 244)):
                self.assertEqual(logo.getpixel(pt)[3], 0, f"Expected transparent pixel at {pt}")

            # Map 512x512 coordinates -> 256x256 pixels (divide by 2).
            # 1. Left pillar interior: (122, 120) top and (122, 380) bottom -> Sea Glass gradient.
            top_pillar = logo.getpixel((61, 60))
            bot_pillar = logo.getpixel((61, 190))
            self.assertEqual(top_pillar[3], 255)
            self.assertEqual(bot_pillar[3], 255)
            # Top of pillar (#E6F4F8) is brighter than bottom (#88C4D4).
            self.assertGreater(sum(top_pillar[:3]), sum(bot_pillar[:3]))
            # Sea Glass hue: blue >= green >= red.
            self.assertGreaterEqual(top_pillar[2], top_pillar[0])
            self.assertGreaterEqual(bot_pillar[2], bot_pillar[0])

            # 2. Gap between left pillar (x=172) and upper prism (x=204): x=188 -> px 94.
            self.assertEqual(logo.getpixel((94, 75))[3], 0)
            self.assertEqual(logo.getpixel((94, 150))[3], 0)

            # 3. Upper prism interior: (260, 130) -> px (130, 65).
            upper_px = logo.getpixel((130, 65))
            self.assertEqual(upper_px[3], 255)
            self.assertGreater(upper_px[2], upper_px[0])

            # 4. Diagonal gap between upper prism and lower pane: (260, 270) -> px (130, 135).
            self.assertEqual(logo.getpixel((130, 135))[3], 0)

            # 5. Lower angled pane interior: (340, 350) -> px (170, 175).
            lower_px = logo.getpixel((170, 175))
            self.assertEqual(lower_px[3], 255)
            # Lower pane (#6BB8CC -> #2E748A) is deeper than top of pillar.
            self.assertLess(sum(lower_px[:3]), sum(top_pillar[:3]))

            # 6. Lower-left cutout outside the K: (210, 400) -> px (105, 200).
            self.assertEqual(logo.getpixel((105, 200))[3], 0)

            # Optical centering check from non-transparent bounding box.
            bbox = logo.getbbox()
            self.assertIsNotNone(bbox)
            assert bbox is not None
            cx = (bbox[0] + bbox[2]) / 2.0
            cy = (bbox[1] + bbox[3]) / 2.0
            self.assertLessEqual(abs(cx - 128.0), 1.0, f"Logo X center off: {cx}")
            self.assertLessEqual(abs(cy - 128.0), 1.0, f"Logo Y center off: {cy}")

    def test_entry_is_dark_glass_and_pulse_is_feathered(self) -> None:
        with Image.open(THEME_DIR / "entry.png") as entry:
            center = entry.getpixel((entry.width // 2, entry.height // 2))
            self.assertGreater(center[3], 200)
            self.assertLess(max(center[:3]), 40, "LUKS entry box must be dark, never a white box")
            self.assertEqual(entry.getpixel((0, 0))[3], 0, "Rounded corners must stay transparent")

        with Image.open(THEME_DIR / "progress-pulse.png") as pulse:
            mid = pulse.getpixel((pulse.width // 2, pulse.height // 2))
            edge = pulse.getpixel((0, pulse.height // 2))
            self.assertGreater(mid[3], 200)
            self.assertLess(edge[3], 40)


class TestPlymouthThemeFiles(unittest.TestCase):
    def test_descriptor_ini_valid(self) -> None:
        parser = configparser.ConfigParser()
        parser.read(THEME_DIR / "kanso.plymouth", encoding="utf-8")
        self.assertIn("Plymouth Theme", parser)
        self.assertEqual(parser["Plymouth Theme"]["Name"], "Kanso OS")
        self.assertEqual(parser["Plymouth Theme"]["ModuleName"], "script")
        self.assertIn("script", parser)
        self.assertEqual(parser["script"]["ImageDir"], "/usr/share/plymouth/themes/kanso")
        self.assertEqual(parser["script"]["ScriptFile"], "/usr/share/plymouth/themes/kanso/kanso.script")

    def test_script_hooks_black_bg_zero_delay_and_assets(self) -> None:
        script = (THEME_DIR / "kanso.script").read_text(encoding="utf-8")

        # Pure #000000 background for seamless UEFI -> greetd handoff.
        self.assertIn("Window.SetBackgroundTopColor(0.0, 0.0, 0.0);", script)
        self.assertIn("Window.SetBackgroundBottomColor(0.0, 0.0, 0.0);", script)

        # Required Plymouth callbacks including LUKS password & immediate quit.
        for hook in (
            "Plymouth.SetRefreshFunction",
            "Plymouth.SetDisplayNormalFunction",
            "Plymouth.SetDisplayPasswordFunction",
            "Plymouth.SetDisplayQuestionFunction",
            "Plymouth.SetDisplayMessageFunction",
            "Plymouth.SetHideMessageFunction",
            "Plymouth.SetBootProgressFunction",
            "Plymouth.SetQuitFunction",
        ):
            self.assertIn(hook, script)

        # Shutdown/reboot must omit fake loading bar.
        self.assertIn("Plymouth.GetMode()", script)
        self.assertIn('"shutdown"', script)
        self.assertIn('"reboot"', script)

        # Zero artificial sleep/delay calls or invalid Plymouth Script syntax.
        self.assertNotRegex(script, r"(?i)\b(?:sleep|usleep|nanosleep)\s*\(")
        self.assertNotIn("= []", script)
        self.assertNotIn("= NULL", script)

        # Every referenced Image("...") asset exists in plymouth/kanso/.
        referenced = set(re.findall(r'Image\("([^"]+)"\)', script))
        self.assertTrue(referenced)
        for asset in referenced:
            self.assertTrue((THEME_DIR / asset).is_file(), f"Missing script image asset: {asset}")

    def test_no_zen_or_religious_symbolism(self) -> None:
        forbidden = re.compile(r"\b(zen|enso|buddh\w*|lotus|mandala|yin|yang|karma|chakra|torii)\b", re.IGNORECASE)
        for path in (
            THEME_DIR / "kanso.plymouth",
            THEME_DIR / "kanso.script",
            SCRIPTS_DIR / "render_plymouth_assets.py",
        ):
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(forbidden.search(text), f"Forbidden terminology found in {path}")




if __name__ == "__main__":
    unittest.main()
