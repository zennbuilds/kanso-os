"""Media selection, useful connection labels, and lossless theme upgrades."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from shell_status import device_description
from shell_media import snapshot, cached_art
from settings_schema import CURRENT_SCHEMA, migrate
from shell_preferences import validate


class SeaGlassTests(unittest.TestCase):
    def test_legacy_choices_survive_new_material_enum(self):
        original={'schema_version':4,'appearance':{'theme':'cloud','mode':'light'},'shell':{'style':'solid','launcher_icon':'spark','contour':False},'unknown':7}
        upgraded=migrate(original)
        self.assertEqual(upgraded['schema_version'],CURRENT_SCHEMA)
        self.assertEqual({k:upgraded['shell'][k] for k in original['shell']},original['shell'])
        self.assertEqual({k:upgraded['appearance'][k] for k in original['appearance']},original['appearance'])
        self.assertEqual(validate({'style':'sea_glass','launcher_icon':'shooting_star'})['style'],'sea_glass')
        self.assertEqual(migrate(upgraded),upgraded)

    def test_network_connection_labels_hide_irrelevant_ethernet_states(self):
        for state in ('unavailable','unmanaged','disconnected'):
            self.assertIsNone(device_description({'type':'ethernet','state':state,'connection':''},True))
        self.assertEqual(device_description({'type':'wifi','state':'connected','connection':'Home'},True),'Home · Connected')
        self.assertEqual(device_description({'type':'wifi','state':'unavailable','connection':''},False),'Wi-Fi is off')
        self.assertIn('NetworkManager',device_description({'type':'wifi','state':'unmanaged','connection':'--'},True))

    def test_playing_player_wins_over_a_paused_first_player(self):
        def call(*args):
            if args==('-l',):return 'paused\nactive'
            if args[-1]=='status':return 'Playing' if args[1]=='active' else 'Paused'
            if args[-1]=='mpris:artUrl':return ''
            return 'Song' if args[-1]=='{{title}}' else 'Artist'
        with patch('shell_media.playerctl',side_effect=call):
            data=snapshot()
        self.assertEqual(data['player'],'active')
        self.assertTrue(data['playing'])
        self.assertEqual(data['title'],'Song')
        self.assertEqual(data['art'],'')

    def test_no_playing_player_does_not_show_a_media_indicator(self):
        with patch('shell_media.playerctl',side_effect=['paused','Paused']):
            self.assertFalse(snapshot()['playing'])
        with patch('shell_media.playerctl',return_value=''):
            self.assertFalse(snapshot()['playing'])

    def test_local_cover_paths_and_untrusted_schemes(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'cover image.png'
            from PIL import Image
            Image.new('RGB',(800,400),'cyan').save(path)
            with patch('shell_media.Path.home',return_value=Path(directory)):
                cover=cached_art(path.as_uri())
                self.assertIsNotNone(cover)
                self.assertNotEqual(cover,path)
                self.assertEqual(Image.open(cover).size,(360,180))
                self.assertEqual(cached_art(path.as_uri()),cover)
            self.assertIsNone(cached_art((path.parent/'absent.png').as_uri()))
        for uri in ('javascript:alert(1)','ftp://example.test/art','https://user:password@example.test/art','file://remote/cover.png'):
            self.assertIsNone(cached_art(uri))

    def test_cached_art_pruning_handles_stat_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'cover.png'
            from PIL import Image
            Image.new('RGB', (100, 100), 'red').save(path)
            cache_dir = Path(directory) / '.cache/kanso/album-art'
            cache_dir.mkdir(parents=True)
            # Create a dummy older file
            (cache_dir / 'old.png').write_text('dummy')
            original_stat = Path.stat
            def selective_stat(self_path):
                if self_path == cache_dir / 'old.png':
                    raise OSError('File deleted concurrently')
                return original_stat(self_path)
            with patch('shell_media.Path.home', return_value=Path(directory)), \
                 patch.object(Path, 'stat', selective_stat):
                cover = cached_art(path.as_uri())
                self.assertIsNotNone(cover)

    def test_paused_open_panel_can_keep_controlling_its_previous_player(self):
        def call(*args):
            if args==('-l',):return 'prior'
            if args[-1]=='status':return 'Paused'
            return ''
        with patch('shell_media.playerctl',side_effect=call):
            data=snapshot(preferred='prior',include_paused=True)
        self.assertEqual(data['player'],'prior')
        self.assertEqual(data['status'],'Paused')
        self.assertFalse(data['playing'])

    def test_sea_glass_picker_shell_uses_frameless_outer_corners(self):
        from shell_material import picker_shell_css
        p = {
            'bg': '#102529', 'surface': '#1b3e40', 'elevated': '#2a5b57',
            'fg': '#e0f5e9', 'fg-muted': '#aad0bf', 'primary': '#77dfbf',
            'red': '#ff9480', 'yellow': '#edc873', 'green': '#7adea2', 'blue': '#83baf2',
            'material': 'sea_glass', 'surface_opacity': 0.85,
        }
        rendered = picker_shell_css(p, '.menu-root', '.mode-indicator', 'button.close-button')
        self.assertIn('.menu-root {', rendered)
        self.assertIn('border-radius: 0;', rendered)
        self.assertIn('border: none;', rendered)
        # Close button and mode indicator keep their pill/circle radii after Sea Glass surface rules.
        self.assertIn('button.close-button', rendered)
        self.assertGreater(rendered.rfind('button.close-button'), rendered.find('.menu-root {'))

    def test_curated_wallpapers_and_prompts_present(self):
        root = Path(__file__).resolve().parents[1]
        curated = root / 'assets/wallpapers'
        self.assertTrue(curated.is_dir())
        images = [p.name for p in curated.iterdir() if p.suffix.lower() in {'.png', '.jpg', '.jpeg', '.webp'}]
        self.assertGreaterEqual(len(images), 10)
        for expected in (
            'dot-prism-monochrome-dark.png',
            'dot-ferrofluid-spectrum-dark.png',
            'y2k-orbital-dark.png',
            'sea-glass-tidal-light.png',
        ):
            self.assertIn(expected, images)
        prompts = (curated / 'WALLPAPER_PROMPTS.txt').read_text(encoding='utf-8')
        for section in ('CATPPUCCIN', 'FLEX', 'Y2K', 'SEA GLASS'):
            self.assertIn(section, prompts)

