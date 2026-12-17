import csv
import hashlib
from pathlib import Path
import shutil
import tempfile
import unittest

from PIL import Image

from theme_engine import CATPPUCCIN_THEMES
from wallpaper_library import import_wallpapers, list_wallpapers, load_library


REPO = Path(__file__).resolve().parents[1]
GALLERY = REPO / "assets/wallpapers"


class WallpaperLibraryTests(unittest.TestCase):
    def test_still_quality_inventory_matches_gallery(self):
        with (GALLERY / "quality.csv").open() as stream:
            rows = list(csv.DictReader(stream))
        stills = {p.name: p for p in list_wallpapers(GALLERY) if not p.name.endswith("-live.webp")}
        self.assertCountEqual([row["file"] for row in rows], stills.keys())
        for row in rows:
            path = stills[row["file"]]
            with self.subTest(file=path.name):
                self.assertIn(row["method"], {"native", "ai-upscaled", "resize-only", "unknown"})
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), row["delivery_sha256"])
                if row["method"] == "ai-upscaled":
                    self.assertRegex(row["source_sha256"], r"^[0-9a-f]{64}$")
                if row["method"] in {"native", "ai-upscaled"}:
                    with Image.open(path) as image:
                        self.assertEqual(image.size, (3840, 2160))

    def test_bundled_gallery_matches_the_curated_selection(self):
        pairs = (
            "catppuccin-balcony", "catppuccin-ceramic", "catppuccin-terraces-clear", "catppuccin-terraces-cloudy", "cloudscape", "cloud-ink-scroll",
            "dot-ferrofluid-monochrome", "dot-ferrofluid-spectrum",
            "dot-prism-monochrome", "dot-prism-spectrum", "flex-onboarding",
            "sea-glass-coastal", "sea-glass-platform", "sea-glass-tidal", "y2k-orbital", "y2k-orbital-v2",
        )
        expected = {f"{stem}-{mode}.png" for stem in pairs for mode in ("light", "dark")}
        expected.update(f"cloudscape-halftone-{mode}.png" for mode in ("day", "night"))
        expected.update(f"dot-prism-{variant}-{mode}-live.webp"
                        for variant in ("monochrome", "spectrum") for mode in ("light", "dark"))
        self.assertEqual({path.name for path in list_wallpapers(GALLERY)}, expected)

    def test_dot_defaults_and_live_choices_are_tailored_by_variant(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            for theme, variant in (("dot_mono", "monochrome"), ("dot_spectrum", "spectrum")):
                (state / "active-theme").write_text(theme)
                for mode in ("light", "dark"):
                    (state / "appearance-mode").write_text(mode)
                    with self.subTest(theme=theme, mode=mode):
                        library = load_library(REPO, state, GALLERY, state / "imports")
                        stem = f"dot-prism-{variant}-{mode}"
                        self.assertEqual(library.tailored[0], GALLERY / f"{stem}.png")
                        self.assertEqual(library.default, library.tailored[0])
                        self.assertIn(GALLERY / f"{stem}-live.webp", library.tailored)
                        self.assertIn(GALLERY / "sea-glass-tidal-light.png", library.general)
                        self.assertTrue(set(library.tailored).isdisjoint(library.general))
                        self.assertEqual(len([p for p in library.tailored if p.suffix == ".webp"]), 2)

    def test_sea_glass_defaults_to_platform_and_offers_earlier_stills(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            (state / "active-theme").write_text("sea_glass")
            for mode in ("light", "dark"):
                with self.subTest(mode=mode):
                    (state / "appearance-mode").write_text(mode)
                    library = load_library(REPO, state, GALLERY, state / "imports")
                    self.assertEqual(library.tailored[0], GALLERY / f"sea-glass-platform-{mode}.png")
                    self.assertIn(GALLERY / f"sea-glass-tidal-{mode}.png", library.tailored)
                    self.assertIn(GALLERY / f"sea-glass-coastal-{mode}.png", library.tailored)

    def test_catppuccin_uses_terraces_defaults_and_y2k_keeps_orbital_defaults(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            for theme in (*CATPPUCCIN_THEMES, "y2k_air"):
                (state / "active-theme").write_text(theme)
                for mode in ("light", "dark"):
                    (state / "appearance-mode").write_text(mode)
                    with self.subTest(theme=theme, mode=mode):
                        library = load_library(REPO, state, GALLERY, state / "imports")
                        stem = "catppuccin-terraces-cloudy" if theme in CATPPUCCIN_THEMES else "y2k-orbital"
                        self.assertEqual(library.tailored[0], GALLERY / f"{stem}-{mode}.png")
                        if theme in CATPPUCCIN_THEMES:
                            self.assertIn(GALLERY / f"catppuccin-balcony-{mode}.png", library.tailored)
                            self.assertIn(GALLERY / f"catppuccin-terraces-clear-{mode}.png", library.tailored)
                            self.assertEqual(len(library.tailored), 6)
                            self.assertIn(GALLERY / f"catppuccin-ceramic-{mode}.png", library.general)
                        else:
                            self.assertIn(GALLERY / f"y2k-orbital-v2-{mode}.png", library.tailored)

    def test_theme_collection_uses_the_canonical_copy_once(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            (state / "active-theme").write_text("cloud")
            library = load_library(REPO, state, GALLERY, state / "imports")
            halftone = GALLERY / "cloudscape-halftone-night.png"
            self.assertEqual(library.tailored[0], GALLERY / "cloudscape-dark.png")
            self.assertEqual([p for p in library.tailored if p.name == halftone.name], [halftone])
            self.assertNotIn(halftone, library.general)

    def test_cloud_ink_uses_one_card_for_each_appearance_and_one_active_card(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            (state / "active-theme").write_text("cloud_ink")
            collection = REPO / "themes/cloud_ink/wallpapers"
            for mode, other in (("dark", "light"), ("light", "dark")):
                with self.subTest(mode=mode):
                    (state / "appearance-mode").write_text(mode)
                    (state / "wallpaper-source").write_text(str(collection / f"cloud-scroll-{mode}.png"))
                    library = load_library(REPO, state, collection, state / "imports")
                    expected = GALLERY / f"cloud-ink-scroll-{mode}.png"
                    self.assertEqual(library.tailored, (expected, GALLERY / f"cloud-ink-scroll-{other}.png"))
                    self.assertEqual(library.default, expected)
                    self.assertEqual(library.active, expected)
                    self.assertFalse(any(path.name.startswith("cloud-scroll-") for path in library.general))

                    # The other mode can also be explicitly selected without lighting two badges.
                    (state / "wallpaper-source").write_text(str(collection / f"cloud-scroll-{other}.png"))
                    library = load_library(REPO, state, GALLERY, state / "imports")
                    self.assertEqual(library.active, GALLERY / f"cloud-ink-scroll-{other}.png")
                    self.assertNotEqual(library.active, library.default)

    def test_folder_copies_of_bundled_artwork_do_not_duplicate_cards(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            (state / "active-theme").write_text("dot_mono")
            selected = state / "custom folder"
            selected.mkdir()
            image = GALLERY / "cloudscape-halftone-night.png"
            copy = selected / "Cloud at night.png"
            shutil.copyfile(image, copy)
            (state / "wallpaper-source").write_text(str(copy))
            library = load_library(REPO, state, selected, state / "imports")
            self.assertIn(image, library.general)
            self.assertNotIn(copy, library.general)
            self.assertEqual(library.active, image)

    def test_imports_keep_both_collision_versions_and_use_general(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            (state / "active-theme").write_text("dot_mono")
            downloads = state / "Downloads"
            downloads.mkdir()
            first = downloads / "Scene.MP4"
            first.write_bytes(b"first")
            imported = state / "imports"
            original, = import_wallpapers([first], imported)
            first.write_bytes(b"second")
            collision, = import_wallpapers([first], imported)
            self.assertEqual(import_wallpapers([first], imported), [collision])
            self.assertEqual(collision.name, "Scene (2).MP4")
            self.assertEqual(original.read_bytes(), b"first")
            self.assertEqual(collision.read_bytes(), b"second")
            movie = downloads / "Film.webm"
            movie.touch()
            library = load_library(REPO, state, downloads, imported)
            self.assertEqual(library.directory, downloads)
            self.assertTrue({original, collision, movie} <= set(library.general))
            self.assertTrue(library.tailored)

    def test_empty_saved_folder_falls_back_while_an_explicit_folder_stays_selected(self):
        with tempfile.TemporaryDirectory() as directory:
            empty = Path(directory)
            self.assertEqual(load_library(REPO, empty, empty, empty).directory, GALLERY)
            explicit = load_library(REPO, empty, empty, empty, explicit_directory=True)
            self.assertEqual(explicit.directory, empty)
            self.assertIn(GALLERY / "sea-glass-tidal-light.png", explicit.general)
