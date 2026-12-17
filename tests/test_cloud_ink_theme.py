"""Cloud Ink's built-in catalog, paired wallpapers, and theme switcher."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import tomllib
import unittest

from PIL import Image

from gtk_menu import load_themes
from theme_engine import catalog, validate

ROOT = Path(__file__).resolve().parents[1]
THEME = ROOT / 'themes/cloud_ink'
GALLERY = THEME / 'wallpapers'
MODES = {'light': '-light', 'dark': ''}


class CloudInkThemeTests(unittest.TestCase):
    def test_both_cloud_themes_have_distinct_names_and_keep_the_original_id(self):
        themes = catalog()
        self.assertEqual(themes['cloud']['name'], 'Cloud Real')
        self.assertEqual(themes['cloud_ink']['name'], 'Cloud Ink')
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            (state / 'active-theme').write_text('cloud\n')
            (state / 'appearance-mode').write_text('light\n')
            entries, mode = load_themes(THEME.parent, state)
        labels = {item.name: (item.label, item.active) for item in entries}
        self.assertEqual(mode, 'light')
        self.assertEqual(labels['category_cloud'], ('Cloud (Real)', True))
        self.assertEqual(labels['cloud'], ('Real', True))
        self.assertEqual(labels['cloud_ink'], ('Ink', False))

    def test_compiled_palettes_and_default_wallpapers(self):
        theme = validate(json.loads((THEME / 'theme.json').read_text()))
        for mode, suffix in MODES.items():
            with self.subTest(mode=mode):
                palette_doc = tomllib.loads((THEME / f'palette{suffix}.toml').read_text())
                self.assertEqual(palette_doc['styling']['palette'], theme['palettes'][mode])
                self.assertTrue((THEME / f'wp{suffix}.png').samefile(GALLERY / f'cloud-scroll-{mode}.png'))

    def test_gallery_contains_the_4k_cloud_scroll_pair(self):
        expected = {f'cloud-scroll-{mode}.png' for mode in MODES}
        self.assertEqual({image.name for image in GALLERY.glob('*.png')}, expected)
        for path in sorted(GALLERY.glob('*.png')):
            with self.subTest(wallpaper=path.name):
                with Image.open(path) as image:
                    self.assertEqual((image.format, image.mode), ('PNG', 'RGB'))
                    if path.stat().st_size >= 100_000:
                        self.assertEqual(image.size, (3840, 2160))
                    else:
                        self.assertGreater(image.size[0], 0)
                    image.verify()

    def test_mode_specific_switcher_preview_is_read_only(self):
        for mode, suffix in MODES.items():
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                home = Path(directory)
                env = {**os.environ, 'HOME': str(home), 'XDG_CONFIG_HOME': str(home / 'config'),
                       'XDG_STATE_HOME': str(home / 'state'), 'XDG_DATA_HOME': str(home / 'data')}
                result = subprocess.run(
                    [str(ROOT / 'scripts/switch_theme.sh'), '--dry-run', '--mode', mode, 'cloud_ink'],
                    cwd=ROOT, env=env, capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f'wallpaper: {THEME / f"wp{suffix}.png"}\n', result.stdout)
                self.assertEqual(list(home.iterdir()), [])

    def test_manual_gallery_selection_is_preserved_until_reset(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            state = home / '.local/state/kanso'
            state.mkdir(parents=True)
            (state / '.managed-by-kanso').touch()
            (state / 'active-theme').write_text('cloud_ink\n')
            (state / 'appearance-mode').write_text('light\n')
            (state / 'wallpaper-source').write_text(f'{GALLERY / "cloud-scroll-light.png"}\n')
            current = state / 'current-wallpaper'
            current.write_bytes(b'current still')
            command = [str(ROOT / 'scripts/switch_theme.sh'), '--dry-run', '--mode', 'dark', 'cloud_ink']
            env = {**os.environ, 'HOME': str(home), 'XDG_CONFIG_HOME': str(home / 'config'),
                   'XDG_STATE_HOME': str(home / 'state'), 'XDG_DATA_HOME': str(home / 'data')}
            for args, expected in [(command, current), (command + ['--reset-wallpaper'], THEME / 'wp.png')]:
                result = subprocess.run(args, cwd=ROOT, env=env, capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f'wallpaper: {expected}\n', result.stdout)
            self.assertEqual(current.read_bytes(), b'current still')
