"""Still wallpaper reconciliation without a real Wayland session."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from desktop_wallpaper import FALLBACK, fill_empty_outputs


class DesktopWallpaperTests(unittest.TestCase):
    def test_restores_saved_image_to_each_blank_output_after_login(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            wallpaper = state / 'current-wallpaper'
            wallpaper.touch()
            with patch('desktop_wallpaper.subprocess.run') as run:
                run.return_value.returncode = 0
                fill_empty_outputs([
                    {'name': 'eDP-1', 'displaying': {'color': [0, 0, 0]}},
                    {'name': 'HDMI-A-1', 'displaying': {'color': [0, 0, 0]}},
                ], state)
                run.assert_called_once_with(
                    ['awww', 'img', '--outputs', 'eDP-1,HDMI-A-1', '--transition-type', 'none', str(wallpaper)],
                    capture_output=True, timeout=8,
                )

    def test_only_fills_a_new_output_and_uses_fallback_without_saved_image(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch('desktop_wallpaper.subprocess.run') as run:
                run.return_value.returncode = 0
                fill_empty_outputs([
                    {'name': 'eDP-1', 'displaying': {'image': '/wallpaper/current'}},
                    {'name': 'HDMI-A-1', 'displaying': {'color': [0, 0, 0]}},
                ], Path(directory))
                command, = run.call_args.args
                self.assertEqual(command[3], 'HDMI-A-1')
                self.assertEqual(command[-1], str(FALLBACK))
                self.assertTrue(FALLBACK.is_file())
                run.reset_mock()
                fill_empty_outputs([{'name': 'eDP-1', 'displaying': {'image': '/wallpaper/current'}}], Path(directory))
                run.assert_not_called()
