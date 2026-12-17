from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import wallpaper_media as media


class WallpaperMediaTests(unittest.TestCase):
    def test_motion_requires_more_than_one_frame_and_previews_use_the_first_frame_as_poster(self):
        for suffix in ("gif", "webp"):
            with self.subTest(suffix=suffix), tempfile.TemporaryDirectory() as directory:
                static = Path(directory) / f"static.{suffix}"
                motion = Path(directory) / f"motion.{suffix}"
                first = Image.new("RGB", (48, 36), "red")
                second = Image.new("RGB", first.size, "blue")
                first.save(static)
                first.save(motion, save_all=True, append_images=[second], duration=[100, 200], loop=0)
                self.assertEqual(media.media_kind(static), "image")
                self.assertEqual(media.media_kind(motion), "animation")
                poster = media.poster_frame(motion, (32, 18))
                self.assertEqual(poster.size, (32, 18))
                self.assertGreater(poster.getpixel((0, 0))[0], 200)
                frames = media.preview_frames(motion, "animation")
                self.assertEqual(len(frames), 3)
                self.assertNotEqual(frames[0], frames[1])
                self.assertEqual(frames[1], frames[2])

    def test_video_classification_and_missing_decoder_fallback(self):
        video = Path("/tmp/Video Example.MP4")
        self.assertEqual(media.media_kind(video), "video")
        with patch.object(media.subprocess, "run", side_effect=FileNotFoundError) as run:
            self.assertIsNone(media.poster_frame(video, (32, 18)))
            self.assertEqual(media.preview_frames(video, "video"), [])
        for call in run.call_args_list:
            command = call.args[0]
            self.assertIn(str(video), command)
            self.assertIn("file,pipe", command)
            self.assertIn("-an", command)
            self.assertEqual(call.kwargs["timeout"], 4)

    def test_dot_loops_are_separate_from_the_still_defaults(self):
        root = SCRIPTS.parent
        for theme, variant in (("dot_mono", "monochrome"), ("dot_spectrum", "spectrum")):
            for mode, name in (("dark", "wp.png"), ("light", "wp-light.png")):
                with self.subTest(theme=theme, mode=mode):
                    default = root / "themes" / theme / name
                    asset = root / "assets/wallpapers" / f"dot-prism-{variant}-{mode}-live.webp"
                    self.assertEqual(media.media_kind(default), "image")
                    with Image.open(asset) as loop:
                        self.assertEqual(loop.info["loop"], 0)
                        if asset.stat().st_size >= 100_000:
                            self.assertEqual(loop.size, (1920, 1080))
                            self.assertEqual(loop.n_frames, 96)
                            next_idx = 24
                        else:
                            self.assertGreaterEqual(loop.n_frames, 2)
                            next_idx = 1
                        first = loop.tobytes()
                        loop.seek(next_idx)
                        self.assertNotEqual(first, loop.tobytes())
