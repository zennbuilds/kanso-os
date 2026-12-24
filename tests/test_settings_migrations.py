"""Upgrade real preference files without changing user choices or host state."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from settings_backend import Preferences, SettingsError
from settings_schema import CURRENT_SCHEMA, DEFAULT_AMBIENT_STYLE, migrate
from shell_preferences import bar_actions, validate


BAR_DISPLAY_DEFAULTS = {
    'show_on_all_displays': True, 'visible_displays': None, 'display_positions': {},
}


class MigrationTests(unittest.TestCase):
    def test_window_decorations_migration_preserves_existing_theme_and_overrides(self):
        original = {'schema_version': 23, 'appearance': {'theme': 'cloud', 'mode': 'dark'}}
        upgraded = migrate(original)
        self.assertEqual(upgraded['schema_version'], CURRENT_SCHEMA)
        self.assertEqual(upgraded['appearance']['theme'], 'cloud')
        self.assertEqual(upgraded['appearance']['window_decorations'], {'rounded': None, 'radius': None, 'dim_inactive': False})
        original['appearance']['window_decorations'] = {'rounded': False, 'radius': 22, 'dim_inactive': True, 'extension': True}
        self.assertEqual(migrate(original)['appearance'], original['appearance'])
        self.assertEqual(migrate(upgraded), upgraded)

    def test_clipboard_migration_fills_defaults_and_preserves_custom_choices(self):
        from clipboard_store import CLIPBOARD_DEFAULTS
        original = {'schema_version': 29, 'clipboard': {'max_entries': 50, 'extension': 'keep'}}
        upgraded = migrate(original)
        self.assertEqual(upgraded['schema_version'], CURRENT_SCHEMA)
        self.assertEqual(upgraded['clipboard']['max_entries'], 50)
        self.assertEqual(upgraded['clipboard']['extension'], 'keep')
        self.assertEqual(upgraded['clipboard']['persist_history'], CLIPBOARD_DEFAULTS['persist_history'])
        self.assertEqual(upgraded['clipboard']['filter_secrets'], CLIPBOARD_DEFAULTS['filter_secrets'])
        self.assertEqual(upgraded['clipboard']['clear_on_lock'], CLIPBOARD_DEFAULTS['clear_on_lock'])
        self.assertEqual(upgraded['clipboard']['auto_clear_secrets_s'], CLIPBOARD_DEFAULTS['auto_clear_secrets_s'])
        self.assertEqual(migrate(upgraded), upgraded)

    def test_switcher_defaults_to_grid_and_keeps_explicit_gallery_choice(self):
        original = {'schema_version': 12, 'switcher': {'extension': 'preserve'}}
        migrated = migrate(original)
        self.assertEqual(migrated['schema_version'], CURRENT_SCHEMA)
        self.assertEqual(migrated['switcher'], {'layout': 'grid', 'extension': 'preserve'})
        original['switcher']['layout'] = 'gallery'
        self.assertEqual(migrate(original)['switcher'], {'layout': 'gallery', 'extension': 'preserve'})

    def test_bar_position_defaults_to_top_and_preserves_explicit_edges(self):
        original = {'schema_version': 13, 'shell': {'layout': 'continuous', 'extension': ['keep']}}
        migrated = migrate(original)
        self.assertEqual(migrated['schema_version'], CURRENT_SCHEMA)
        self.assertEqual(migrated['shell'], {**original['shell'], **BAR_DISPLAY_DEFAULTS, 'position': 'top', 'action_layout': None})
        self.assertEqual(migrate(migrated), migrated)
        for position in ('left', 'bottom', 'right'):
            with self.subTest(position=position):
                original['shell']['position'] = position
                self.assertEqual(migrate(original)['shell'], {**original['shell'], **BAR_DISPLAY_DEFAULTS, 'action_layout': None})

    def test_bar_displays_keep_legacy_edge_and_explicit_overrides(self):
        original = {'schema_version': 24, 'shell': {
            'position': 'bottom', 'show_on_all_displays': False, 'visible_displays': ['eDP-1'],
            'display_positions': {'HDMI-A-1': 'right'}, 'extension': ['keep'],
        }}
        migrated = migrate(original)
        self.assertEqual(migrated['schema_version'], CURRENT_SCHEMA)
        self.assertEqual(migrated['shell'], original['shell'])
        self.assertEqual(migrate(migrated), migrated)

    def test_bar_and_window_settings_migrate_from_both_schema_histories(self):
        for version in (23, 24):
            decorations = {'dim_inactive': True}
            if version == 24:
                decorations.update(rounded=False, radius=12)
            with self.subTest(version=version):
                upgraded = migrate({
                    'schema_version': version,
                    'appearance': {'window_decorations': decorations},
                    'shell': {'display_positions': {'eDP-1': 'left'}},
                })
                self.assertEqual(upgraded['schema_version'], CURRENT_SCHEMA)
                self.assertEqual(upgraded['appearance']['window_decorations'],
                                 {'rounded': None, 'radius': None, **decorations})
                self.assertEqual(upgraded['shell'],
                                 {**BAR_DISPLAY_DEFAULTS, 'display_positions': {'eDP-1': 'left'}})

    def test_ambient_style_upgrade_preserves_saved_timers(self):
        existing = {'schema_version': 26, 'idle': {'lock': 600, 'screensaver': 0}}
        upgraded = migrate(existing)
        self.assertEqual(upgraded['schema_version'], CURRENT_SCHEMA)
        self.assertEqual(upgraded['ambient_style'], DEFAULT_AMBIENT_STYLE)
        self.assertEqual(upgraded['idle'], existing['idle'])
        for style in ('aurora', 'clock-dvd'):
            existing['ambient_style'] = style
            self.assertEqual(migrate(existing)['ambient_style'], style)

    def test_legacy_shell_provider_migrates_to_custom_and_preserves_choices(self):
        original = {
            'schema_version': 27,
            'shell': {'provider': 'legacy', 'style': 'solid', 'contour': False},
            'extension': {'keep': True},
        }
        upgraded = migrate(original)
        self.assertEqual(upgraded['schema_version'], CURRENT_SCHEMA)
        self.assertEqual(upgraded['shell']['provider'], 'custom')
        self.assertEqual(upgraded['shell']['style'], 'solid')
        self.assertFalse(upgraded['shell']['contour'])
        self.assertEqual(upgraded['extension'], {'keep': True})
        self.assertEqual(validate(upgraded['shell'])['notification_duration'], 4500)
        self.assertEqual(migrate(upgraded), upgraded)

    def test_action_layout_preserves_commands_and_supports_empty_positions(self):
        module = {'label': 'Notes', 'command': ['kitty', 'nvim']}
        original = {'schema_version': 14,
                    'shell': {'modules': [module], 'extension': 'keep'}}
        upgraded = migrate(original)
        self.assertEqual(CURRENT_SCHEMA, upgraded['schema_version'])
        self.assertEqual([module], upgraded['shell']['modules'])
        self.assertEqual('keep', upgraded['shell']['extension'])
        self.assertEqual(['launcher', 'workspaces', 'custom:0'], bar_actions(validate(upgraded['shell']))[0])

        end = bar_actions(validate({**upgraded['shell'], 'action_layout': None}))[2]
        self.assertEqual(['power', 'cpu'], end[:2])
        self.assertEqual(['notifications', 'tray', 'clock', 'charging_mode'], end[-4:])

        layout = [[], ['custom:0', 'power'], []]
        upgraded['shell']['action_layout'] = layout
        self.assertEqual(layout, bar_actions(validate(migrate(upgraded)['shell'])))
        for invalid in ([['power'], ['power'], []], [['custom:1'], [], []], [[]], [[{}], [], []]):
            with self.subTest(layout=invalid), self.assertRaises(ValueError):
                validate({**upgraded['shell'], 'action_layout': invalid})

    def test_icon_style_defaults_and_preserves_custom_choices(self):
        original = {
            'schema_version': 15,
            'appearance': {'theme': 'dot_mono', 'mode': 'dark', 'custom_ext': True},
        }
        migrated = migrate(original)
        self.assertEqual(migrated['schema_version'], CURRENT_SCHEMA)
        self.assertEqual(migrated['appearance']['theme'], 'dot_mono')
        self.assertTrue(migrated['appearance']['custom_ext'])
        self.assertEqual(
            migrated['appearance']['icon_style'],
            {'mode': 'match_theme', 'tint_color': '#7aa8ff', 'shape': 'auto'},
        )
        self.assertEqual(migrate(migrated), migrated)

        custom = {
            'schema_version': 15,
            'appearance': {
                'theme': 'dot_spectrum',
                'icon_style': {'mode': 'custom', 'tint_color': '#7c3aed', 'shape': 'squircle'},
            },
        }
        self.assertEqual(
            migrate(custom)['appearance']['icon_style'],
            {'mode': 'custom', 'tint_color': '#7c3aed', 'shape': 'squircle'},
        )

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repo = Path(temporary.name) / 'repo'
        (self.repo / 'settings').mkdir(parents=True)
        self.preferences = Preferences(Path(temporary.name) / 'state', self.repo)
        self.legacy = {'hyprland': {'input:kb_layout': 'us'},
                       'idle': {'lock': 240, 'sleep': 0},
                       'charging': {'smart': False, 'limit': 90},
                       'appearance': {'theme': 'golden', 'mode': 'light'},
                       'extension': {'keep': [1, 2, 3]}}
        self.original = (json.dumps(self.legacy, indent=4) + '\n').encode()
        self.preferences.path.write_bytes(self.original)

    def test_read_is_lossless_idempotent_and_does_not_write(self):
        before = deepcopy(self.legacy)
        upgraded = self.preferences.read()
        self.assertEqual(CURRENT_SCHEMA, upgraded['schema_version'])
        self.assertEqual(0, upgraded['idle']['hibernate'])
        for key in ('hyprland', 'charging', 'extension'):
            self.assertEqual(self.legacy[key], upgraded[key])
        self.assertEqual('dot_mono', upgraded['appearance']['theme'])
        self.assertEqual(self.legacy['appearance']['mode'], upgraded['appearance']['mode'])
        self.assertEqual(
            {'mode': 'match_theme', 'tint_color': '#7aa8ff', 'shape': 'auto'},
            upgraded['appearance']['icon_style'],
        )
        self.assertEqual(upgraded, migrate(upgraded))
        self.assertEqual(before, self.legacy)
        self.assertEqual(self.original, self.preferences.path.read_bytes())
        self.assertFalse(self.preferences.state.exists())

    def test_initialize_backs_up_exact_bytes_and_retains_backup(self):
        self.preferences.initialize()
        backups = list((self.preferences.state / 'settings-migrations').glob('*.json'))
        self.assertEqual(1, len(backups))
        self.assertEqual(self.original, backups[0].read_bytes())
        self.assertEqual(0o600, backups[0].stat().st_mode & 0o777)
        self.assertEqual(CURRENT_SCHEMA, json.loads(self.preferences.path.read_text())['schema_version'])
        data = self.preferences.read()
        data['charging']['limit'] = 80
        self.preferences.save(data)
        self.preferences.initialize()
        self.assertEqual(backups, list(backups[0].parent.glob('*.json')))
        self.assertEqual(self.original, backups[0].read_bytes())
        self.assertIn('["input.kb_layout"] = "us"', (self.repo / 'configs/hypr/.config/hypr/kanso-settings.lua').read_text())

    def test_first_save_preserves_legacy_backup(self):
        data = self.preferences.read()
        data['appearance']['loading_style'] = 'dots'
        self.preferences.save(data)
        backup = next((self.preferences.state / 'settings-migrations').glob('*.json'))
        self.assertEqual(self.original, backup.read_bytes())
        self.assertEqual('dots', self.preferences.read()['appearance']['loading_style'])

    def test_newer_schema_cannot_be_read_or_overwritten(self):
        self.preferences.path.write_text(json.dumps({'schema_version': CURRENT_SCHEMA + 1, **self.legacy}))
        before = self.preferences.path.read_bytes()
        with self.assertRaisesRegex(SettingsError, 'newer'):
            self.preferences.initialize()
        with self.assertRaisesRegex(SettingsError, 'newer'):
            self.preferences.save(self.legacy)
        self.assertEqual(before, self.preferences.path.read_bytes())
        self.assertFalse((self.repo / 'hypr').exists())
        self.assertFalse(self.preferences.state.exists())

    def test_invalid_legacy_fails_without_writing_or_rendering(self):
        for bad in ({'schema_version': True}, {'idle': []}, {'charging': 'bad'}, ['bad']):
            self.preferences.path.write_text(json.dumps(bad))
            before = self.preferences.path.read_bytes()
            with self.assertRaises(SettingsError):
                self.preferences.initialize()
            self.assertEqual(before, self.preferences.path.read_bytes())
            self.assertFalse((self.repo / 'hypr').exists())

    def test_failed_backup_aborts_before_preferences_or_render_changes(self):
        with patch('settings_backend.os.open', side_effect=PermissionError('read only backup')):
            with self.assertRaises(PermissionError):
                self.preferences.initialize()
        self.assertEqual(self.original, self.preferences.path.read_bytes())
        self.assertFalse((self.repo / 'hypr').exists())

    def test_corrupt_json_cannot_be_replaced_by_a_save(self):
        self.preferences.path.write_text('{broken')
        with self.assertRaises(SettingsError):
            self.preferences.save(self.legacy)
        self.assertEqual('{broken', self.preferences.path.read_text())

    def test_damaged_previous_backup_blocks_a_repeated_migration(self):
        self.preferences.initialize()
        backup = next((self.preferences.state / 'settings-migrations').glob('*.json'))
        backup.write_text('damaged')
        self.preferences.path.write_bytes(self.original)
        with self.assertRaisesRegex(SettingsError, 'backup'):
            self.preferences.initialize()
        self.assertEqual(self.original, self.preferences.path.read_bytes())


if __name__ == '__main__':
    unittest.main()

class BarSchemaBackupTests(unittest.TestCase):
    def test_retired_themes_fall_back_in_saved_preferences(self):
        for retired in ('golden', 'ice', 'violet'):
            with self.subTest(theme=retired):
                appearance = {'theme': retired, 'mode': 'light', 'wallpaper': '/custom.png'}
                upgraded = migrate({'schema_version': 16, 'appearance': appearance})
                self.assertEqual(upgraded['schema_version'], CURRENT_SCHEMA)
                self.assertEqual({key: upgraded['appearance'][key] for key in appearance},
                                 {**appearance, 'theme': 'dot_mono'})

    def test_schema_seventeen_adds_core_plugins_and_companion_defaults(self):
        upgraded = migrate({
            'schema_version': 17,
            'companion': {'enabled': True, 'thinking_orb': 'orbits', 'avatar': 'neko'},
        })
        self.assertEqual(upgraded['schema_version'], CURRENT_SCHEMA)
        self.assertEqual(upgraded['companion']['thinking_orb'], 'ribbon')
        self.assertEqual(upgraded['companion']['avatar'], 'mochi')
        self.assertFalse(upgraded['companion']['spoken_replies'])
        self.assertTrue(upgraded['core_plugins']['companion'])
        self.assertTrue(upgraded['core_plugins']['speech'])
        self.assertNotIn('agent_access', upgraded['core_plugins'])

    def test_schema_three_exact_backup_keeps_bar_and_unrelated_choices(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); repo = root / 'repo'; (repo / 'settings').mkdir(parents=True)
            path = repo / 'settings/preferences.json'
            original = json.dumps({'schema_version': 3, 'shell': {'style': 'minimal', 'contour': False, 'keep_awake_lid': True}, 'appearance': {'theme': 'ice'}, 'extension': {'keep': 1}}, indent=4).encode()
            path.write_bytes(original)
            preferences = Preferences(root / 'state', repo)
            preferences.initialize()
            backup = next((root / 'state/settings-migrations').glob('schema-3-*.json'))
            self.assertEqual(backup.read_bytes(), original)
            data = preferences.read()
            self.assertEqual(data['shell']['style'], 'minimal')
            self.assertFalse(data['shell']['contour'])
            self.assertTrue(data['shell']['keep_awake_lid'])
            self.assertEqual(data['shell']['battery_layout'], 'inside')
            self.assertEqual(data['extension'], {'keep': 1})
            self.assertEqual(data['appearance']['theme'], 'dot_mono')

class BlurSchemaBackupTests(unittest.TestCase):
    def test_schema_seven_exact_backup_preserves_saved_battery_and_surface_choices(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); repo = root / 'repo'
            (repo / 'settings').mkdir(parents=True)
            previous = {'schema_version': 7, 'shell': {'battery_layout': 'beside', 'translucent': False, 'bar_transparency': 47}, 'extension': ['keep']}
            original = (json.dumps(previous, indent=4) + '\n').encode()
            path = repo / 'settings/preferences.json'; path.write_bytes(original)
            preferences = Preferences(root / 'state', repo); preferences.initialize()
            self.assertEqual(next((root / 'state/settings-migrations').glob('schema-7-*')).read_bytes(), original)
            data = preferences.read()
            self.assertEqual(data['shell'], {**previous['shell'], **BAR_DISPLAY_DEFAULTS, 'blur_size': 7, 'status_led': True, 'position': 'top', 'action_layout': None})
            self.assertEqual(data['extension'], previous['extension'])
            self.assertEqual(data['schema_version'], CURRENT_SCHEMA)
            preferences.initialize()
            self.assertEqual(preferences.read(), data)

    def test_blur_zero_preserves_transparency_and_strength_is_published(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); repo = root / 'repo'
            (repo / 'settings').mkdir(parents=True)
            state = root / 'state'; state.mkdir()
            (state / 'gtk-apps-theme.json').write_text(json.dumps({'surface':'#102030','elevated':'#203040'}))
            preferences = Preferences(state, repo)
            for strength in (0, 3, 20):
                preferences.save({'schema_version': CURRENT_SCHEMA, 'shell': {'translucent':True, 'transparency':35, 'blur_size':strength}})
                rendered = (repo / 'configs/hypr/.config/hypr/kanso-settings.lua').read_text()
                self.assertIn('["decoration.blur.enabled"] = ' + str(strength > 0).lower(), rendered)
                if strength:
                    self.assertIn('["decoration.blur.size"] = ' + str(strength), rendered)
                self.assertEqual(json.loads((state / 'gtk-apps-theme.json').read_text())['blur_size'], strength)
                self.assertIn('background_opacity 0.65', (state / 'kitty-opacity.conf').read_text())

    def test_schema_eight_migrates_speech_without_altering_existing_choices(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); repo = root / 'repo'; (repo / 'settings').mkdir(parents=True)
            path = repo / 'settings/preferences.json'
            original = json.dumps({
                'schema_version': 8,
                'shell': {'style': 'sea_glass', 'contour': True, 'blur_size': 7},
                'appearance': {'theme': 'golden', 'mode': 'dark', 'transition_style': 'pixelate'},
                'speech': {'local_model': 'base.en', 'custom_choice': 'keep'},
                'unknown': {'nested': 42},
            }, indent=4).encode()
            path.write_bytes(original)
            preferences = Preferences(root / 'state', repo)
            preferences.initialize()
            backup = next((root / 'state/settings-migrations').glob('schema-8-*.json'))
            self.assertEqual(backup.read_bytes(), original)
            data = preferences.read()
            self.assertEqual(data['schema_version'], CURRENT_SCHEMA)
            self.assertEqual(data['speech']['local_model'], 'base.en')
            self.assertEqual(data['speech']['custom_choice'], 'keep')
            self.assertEqual(data['speech']['mode'], 'local')
            self.assertEqual(data['speech']['language'], 'en')
            self.assertTrue(data['speech']['technical_mode'])
            self.assertTrue(data['speech']['auto_paste'])
            self.assertEqual(data['unknown'], {'nested': 42})

    def test_schema_fifteen_migrates_companion_thinking_orb_without_losing_preferences(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); repo = root / 'repo'; (repo / 'settings').mkdir(parents=True)
            path = repo / 'settings/preferences.json'
            original = json.dumps({
                'schema_version': 15,
                'companion': {'enabled': True, 'name': 'Mochi', 'personality': 'calm', 'spoken_replies': True},
                'core_plugins': {'companion': True, 'agent_access': False, 'speech': True},
                'unknown': {'keep': 'yes'},
            }, indent=4).encode()
            path.write_bytes(original)
            preferences = Preferences(root / 'state', repo)
            preferences.initialize()
            backup = next((root / 'state/settings-migrations').glob('schema-15-*.json'))
            self.assertEqual(backup.read_bytes(), original)
            data = preferences.read()
            self.assertEqual(data['schema_version'], CURRENT_SCHEMA)
            self.assertEqual(data['companion']['thinking_orb'], 'ribbon')
            self.assertEqual(data['companion']['avatar'], 'mochi')
            self.assertEqual(data['companion']['personality'], 'calm')
            self.assertTrue(data['companion']['spoken_replies'])
            self.assertEqual(data['unknown'], {'keep': 'yes'})

    def test_schema_sixteen_migrates_retired_orbits_and_defaults_avatar(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); repo = root / 'repo'; (repo / 'settings').mkdir(parents=True)
            path = repo / 'settings/preferences.json'
            original = json.dumps({
                'schema_version': 16,
                'companion': {'enabled': True, 'name': 'Mochi', 'personality': 'playful', 'thinking_orb': 'orbits'},
            }, indent=4).encode()
            path.write_bytes(original)
            preferences = Preferences(root / 'state', repo)
            preferences.initialize()
            data = preferences.read()
            self.assertEqual(data['schema_version'], CURRENT_SCHEMA)
            self.assertEqual(data['companion']['thinking_orb'], 'ribbon')
            self.assertEqual(data['companion']['avatar'], 'mochi')

    def test_schema_eighteen_migrates_legacy_distro_names_and_preserves_custom(self):
        for legacy in ('', 'zen', 'Zen Desktop', 'Oria OS'):
            with self.subTest(legacy=legacy), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary); repo = root / 'repo'; (repo / 'settings').mkdir(parents=True)
                path = repo / 'settings/preferences.json'
                original = json.dumps({
                    'schema_version': 18,
                    'appearance': {'theme': 'sea_glass', 'mode': 'dark', 'distro_name': legacy},
                }, indent=4).encode()
                path.write_bytes(original)
                preferences = Preferences(root / 'state', repo)
                preferences.initialize()
                data = preferences.read()
                self.assertEqual(data['schema_version'], CURRENT_SCHEMA)
                self.assertEqual(data['appearance']['distro_name'], 'Kanso OS')
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); repo = root / 'repo'; (repo / 'settings').mkdir(parents=True)
            path = repo / 'settings/preferences.json'
            path.write_text(json.dumps({
                'schema_version': 18,
                'appearance': {'theme': 'sea_glass', 'mode': 'dark', 'distro_name': 'My Workstation'},
            }))
            preferences = Preferences(root / 'state', repo)
            preferences.initialize()
            self.assertEqual(preferences.read()['appearance']['distro_name'], 'My Workstation')
