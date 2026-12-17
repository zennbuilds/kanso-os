"""Display sizes and snapping use compositor logical coordinates."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from settings_display_layout import logical_size, overlaps, snap_position


class DisplayLayoutTests(unittest.TestCase):
    def test_sizes_respect_scale_and_rotation(self):
        self.assertEqual(logical_size({'width': 3840, 'height': 2160, 'scale': 2}), (1920, 1080))
        self.assertEqual(logical_size({'width': 1920, 'height': 1080, 'transform': 1}), (1080, 1920))

    def test_edge_snap_preserves_deliberate_offsets(self):
        left = (0, 0, 1920, 1080)
        self.assertEqual(snap_position((1910, 246, 1280, 720), [left], 25), (1920, 246))
        self.assertEqual(snap_position((1910, -8, 1280, 720), [left], 25), (1920, 0))
        self.assertEqual(snap_position((-670, 1068, 1280, 720), [left], 25), (-670, 1080))
        self.assertFalse(overlaps(left, (1920, 246, 1280, 720)))
        self.assertTrue(overlaps(left, (1919, 246, 1280, 720)))
