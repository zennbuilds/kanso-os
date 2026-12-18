"""Device interpretation, lid ownership and lossless bar preference upgrades."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import shutil
import unittest
from unittest.mock import patch

from shell_status import batteries, battery_icon, battery_state, network_state
from keep_awake import LidDisplay
import keep_awake
from settings_schema import CURRENT_SCHEMA, migrate
from shell_preferences import validate, activate_theme


class ShellControlsTests(unittest.TestCase):
    def test_system_battery_charging_and_peripheral_filter(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            def device(name, **values):
                path = root / name; path.mkdir()
                for key, value in values.items():
                    (path / key).write_text(str(value))
            device('BAT0', type='Battery', scope='System', capacity=62, status='Charging')
            device('mouse', type='Battery', scope='Device', capacity=4, status='Discharging')
            device('BAT1', type='Battery', capacity=200, status='Unknown')
            actual = batteries(root)
            self.assertEqual(actual, [{'name': 'BAT0', 'capacity': 62, 'status': 'Charging'}])
            self.assertEqual(battery_icon(actual), 'kanso-charge-2-symbolic')
            actual[0]['status'] = 'Discharging'
            self.assertEqual(battery_icon(actual), 'kanso-battery-2-symbolic')
            self.assertEqual(battery_icon([]), 'kanso-battery-0-symbolic')
            self.assertEqual(battery_state([]), {'capacity': 0, 'fraction': 0.0, 'charging': False, 'tone': 'normal'})

    def test_wifi_ethernet_priority_and_escaped_names(self):
        self.assertEqual(network_state('wlan0:wifi:connected:Home\\:wifi\nlo:loopback:connected:lo'), ('kanso-wifi-symbolic', 'Home:wifi'))
        self.assertEqual(network_state('wlan0:wifi:connected:Home\nenp0s1:ethernet:connected:LAN'), ('kanso-ethernet-symbolic', 'LAN'))
        self.assertEqual(network_state('lo:loopback:connected:lo'), ('kanso-offline-symbolic', 'Not connected'))

    def test_lid_blanks_only_enabled_builtin_and_restores_only_owned_outputs(self):
        monitor = LidDisplay()
        outputs = [{'name': 'eDP-1', 'dpmsStatus': True}, {'name': 'LVDS-1', 'dpmsStatus': False}, {'name': 'DP-1', 'dpmsStatus': True}]
        calls = []
        dispatch = lambda state, name: calls.append((state, name))
        monitor.update(True, outputs, dispatch)
        monitor.update(True, outputs, dispatch)
        self.assertEqual(calls, [('off', 'eDP-1')])
        monitor.update(False, outputs, dispatch)
        self.assertEqual(calls, [('off', 'eDP-1'), ('on', 'eDP-1')])
        monitor.update(False, outputs, dispatch)
        self.assertEqual(len(calls), 2)

    def test_disconnected_blank_output_is_not_restored(self):
        display = LidDisplay(); calls = []
        display.update(True, [{'name': 'eDP-1'}], lambda *args: calls.append(args))
        display.update(False, [], lambda *args: calls.append(args))
        self.assertEqual(calls, [('off', 'eDP-1')])
        self.assertFalse(display.off)

    def test_keep_awake_checks_actual_inhibitor_before_reporting_success(self):
        inhibitor = ['idle:handle-lid-switch', keep_awake.WHO, 'work', 'block', os.getuid(), 42]
        with tempfile.TemporaryDirectory() as runtime, patch.dict(os.environ, {'XDG_RUNTIME_DIR': runtime}), patch.object(keep_awake, 'status', return_value=False), patch.object(keep_awake, 'run', return_value=subprocess.CompletedProcess([], 0, stdout=json.dumps({'data': [[inhibitor]]}))) as run:
            keep_awake.toggle()
        self.assertTrue(any(call.args[0] == 'busctl' for call in run.call_args_list))
        self.assertIn(('systemctl', '--user', 'start', keep_awake.UNIT), [call.args for call in run.call_args_list])

    def test_keep_awake_status_dbus_and_fallback(self):
        from types import SimpleNamespace
        with patch('gi.repository.Gio.bus_get_sync') as bus_get:
            bus = bus_get.return_value
            bus.call_sync.side_effect = [
                SimpleNamespace(unpack=lambda: ('/unit/kanso_keep_awake',)),
                SimpleNamespace(unpack=lambda: ('active',)),
            ]
            self.assertTrue(keep_awake.status())
            bus.call_sync.side_effect = Exception('dbus offline')
            with patch.object(keep_awake, 'run', return_value=subprocess.CompletedProcess([], 0, stdout='inactive')):
                self.assertFalse(keep_awake.status())

    def test_schema_two_preserves_existing_and_unknown_choices(self):
        original = {'schema_version': 2, 'shell': {'style': 'minimal', 'provider': 'legacy', 'contour': False, 'modules': [{'label': 'Task', 'command': ['true']}], 'custom': {'x': 3}}, 'appearance': {'theme': 'cloud'}, 'unknown': 4}
        upgraded = migrate(original)
        for key, value in original['shell'].items():
            expected = 'custom' if key == 'provider' else value
            self.assertEqual(upgraded['shell'][key], expected)
        self.assertEqual(upgraded['schema_version'], CURRENT_SCHEMA)
        self.assertEqual(upgraded, migrate(upgraded))
        self.assertEqual({k: upgraded['appearance'][k] for k in original['appearance']}, original['appearance'])
        self.assertFalse(upgraded['shell']['keep_awake_lid'])
        self.assertNotIn('launcher_icon', original['shell'])
        self.assertEqual(validate(upgraded['shell'])['launcher_icon'], 'theme')

    def test_theme_treatment_changes_only_when_theme_selection_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / 'repo'
            (repo / 'settings').mkdir(parents=True)
            path = repo / 'settings/preferences.json'
            path.write_text(json.dumps({'schema_version': 2, 'appearance': {'theme': 'monochrome', 'auto': True}, 'shell': {'style': 'glass', 'contour': False}}))
            with patch('settings_backend.REPO', repo), patch('settings_backend.STATE', root / 'state'):
                self.assertTrue(activate_theme('cloud', 'dark'))
                self.assertFalse(activate_theme('cloud_ink', 'dark'))
                self.assertTrue(activate_theme('sea_glass', 'light'))
                self.assertFalse(activate_theme('sea_glass', 'dark'))
                data = json.loads(path.read_text())
                self.assertEqual(data['shell']['style'], 'sea_glass')
                self.assertFalse(data['shell']['contour'])
                self.assertTrue(data['appearance']['auto'])
                self.assertEqual(data['appearance']['mode'], 'dark')
                backups = list((root / 'state/settings-migrations').glob('schema-2-*'))
                self.assertEqual(len(backups), 1)

    def test_theme_switch_refuses_future_preferences_before_runtime_publication(self):
        source = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory) / 'repo'
            home = Path(directory) / 'home'
            home.mkdir(); (repo / 'scripts').mkdir(parents=True); (repo / 'settings').mkdir()
            for name in ('switch_theme.sh', 'kanso_paths.py', 'shell_preferences.py', 'settings_schema.py', 'settings_backend.py', 'hyprland_lua_config.py'):
                shutil.copyfile(source / 'scripts' / name, repo / 'scripts' / name)
            preference = repo / 'settings/preferences.json'
            original = json.dumps({'schema_version': CURRENT_SCHEMA + 1}).encode()
            preference.write_bytes(original)
            result = subprocess.run(['bash', str(repo / 'scripts/switch_theme.sh'), '--mode', 'dark', 'cloud'],
                                    capture_output=True, text=True, env={**os.environ, 'HOME': str(home)})
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('newer desktop version', result.stderr)
            self.assertEqual(preference.read_bytes(), original)
            self.assertFalse((home / '.local/state/kanso').exists())

    def test_switch_theme_prefers_live_shell_refresh_and_closes_reassert_pipes(self):
        source = Path(__file__).resolve().parents[1]
        text = (source / 'scripts/switch_theme.sh').read_text(encoding='utf-8')
        self.assertIn(') </dev/null >/dev/null 2>&1 &', text)
        self.assertIn('awww-daemon </dev/null >/dev/null 2>&1 &', text)
        self.assertIn('with preferences.transaction():', text)
        self.assertIn(
            'if command -v gapplication >/dev/null 2>&1 && gapplication action org.kanso_os.Shell refresh-theme >/dev/null 2>&1; then',
            text,
        )
        self.assertIn('sync_greeter_appearance', text)

    def test_invalid_icon_or_lid_setting_is_refused(self):
        for settings in [{'launcher_icon': '../unsafe'}, {'keep_awake_lid': 'yes'}, {'launcher_custom_icon': 'relative.svg'}, {'launcher_custom_icon': '/tmp/icon.sh'}]:
            with self.assertRaises(ValueError):
                validate(settings)

class BarRefinementTests(unittest.TestCase):
    def test_empty_current_and_occupied_high_workspaces_across_outputs(self):
        from shell_status import workspace_ids
        workspaces = [{'id': 1, 'windows': 0}, {'id': 2, 'windows': 0},
                      {'id': 7, 'windows': 1, 'monitor': 'DP-1'},
                      {'id': -99, 'windows': 2}, {'id': 11, 'windows': 3}]
        self.assertEqual(workspace_ids([], 1), [1])
        self.assertEqual(workspace_ids([], 3), [3])
        self.assertEqual(workspace_ids(workspaces, 3), [3, 7, 11])
        self.assertEqual(workspace_ids(workspaces, 7), [7, 11])
        self.assertEqual(workspace_ids([{'id': i, 'windows': 1} for i in range(1, 12)], 1), list(range(1, 12)))

    def test_charge_fraction_and_strict_warning_boundaries(self):
        from shell_status import battery_state
        for capacity, tone in [(0, 'critical'), (9, 'critical'), (10, 'low'), (19, 'low'), (20, 'normal'), (37, 'normal'), (100, 'normal')]:
            state = battery_state([{'capacity': capacity, 'status': 'Discharging'}])
            self.assertEqual(state['fraction'], capacity / 100)
            self.assertEqual(state['tone'], tone)
            self.assertFalse(state['charging'])
        self.assertTrue(battery_state([{'capacity': 58, 'status': 'Charging'}])['charging'])

    def test_schema_three_migrates_new_controls_without_changing_old_or_unknown(self):
        original = {'schema_version': 3, 'shell': {'style': 'solid', 'contour': False, 'font': 'Monospace 12', 'extra': 7}, 'other': [4]}
        upgraded = migrate(original)
        self.assertEqual(upgraded['schema_version'], CURRENT_SCHEMA)
        self.assertEqual(upgraded['shell']['font'], 'Monospace 12')
        for k, v in original['shell'].items():
            self.assertEqual(upgraded['shell'][k], v)
        self.assertEqual(upgraded['other'], [4])
        self.assertEqual(migrate(upgraded), upgraded)
        self.assertNotIn('margins', original['shell'])
        self.assertEqual(validate(upgraded['shell'])['margins']['top'], 10)

    def test_invalid_geometry_font_and_indicator_preferences_are_refused(self):
        for values in [{'font': 'Sans 80'}, {'font': 'Sans'}, {'font': 'Sans 11\n'}, {'shadow': 1}, {'layout': 'unknown'}, {'battery_layout': 'percent'}, {'corners': 'triangle'}, {'margins': {'top': 2}}, {'night_strength': 101}, {'night_strength': True}]:
            with self.subTest(values=values), self.assertRaises(ValueError):
                validate(values)
        self.assertEqual(validate({'font': 'Monospace Bold 12', 'layout': 'continuous', 'corners': 'square'})['font'], 'Monospace Bold 12')
