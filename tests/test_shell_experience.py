import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch, Mock

from settings_schema import CURRENT_SCHEMA, migrate
from settings_backend import Preferences
from shell_preferences import validate
import shell_placement
import desktop_session
import shell_session
import system_updates


class ShellExperienceTests(unittest.TestCase):
    def test_schema_one_preserves_all_existing_choices_and_adds_optional_features(self):
        before = {'schema_version': 1, 'appearance': {'theme': 'cloud', 'loading_style': 'dots'},
                  'idle': {'lock': 600, 'hibernate': 0}, 'shell': {'style': 'solid', 'provider': 'legacy', 'modules': []}, 'unknown': [1]}
        after = migrate(before)
        self.assertEqual(after['schema_version'], CURRENT_SCHEMA)
        self.assertEqual(after['unknown'], before['unknown'])
        self.assertEqual({k: after['appearance'][k] for k in before['appearance']}, before['appearance'])
        self.assertEqual({k: after['shell'][k] for k in before['shell']}, {**before['shell'], 'provider': 'custom'})
        self.assertFalse(after['shell']['keep_awake_lid'])
        self.assertEqual(after['idle']['screensaver'], 300)
        self.assertNotIn('screensaver', before['idle'])
        self.assertEqual(after, migrate(after))

    def test_invalid_module_cannot_launch_or_be_saved(self):
        for value in ({'modules': [{'label': 'Notes', 'command': 'sh unsafe'}]},
                      {'modules': [{'label': 'Bad\nname', 'command': ['true']}]},
                      {'style': 'unknown'}, {'contour': 1}, {'modules': [{}] * 9}):
            with self.assertRaises(ValueError):
                validate(value)
        self.assertEqual(validate({'modules': [{'label': 'Notes', 'command': ['kitty', 'nvim', 'file with spaces']} ]})['modules'][0]['command'][-1], 'file with spaces')

    def test_idle_dismissal_and_resume_recovery_are_rendered_without_touching_timers(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)
            (repo / 'settings').mkdir()
            (repo / 'settings/preferences.json').write_text(json.dumps({'schema_version': 1, 'idle': {'lock': 800, 'screensaver': 120, 'screen': 900}}))
            preferences = Preferences(repo / 'state', repo)
            preferences.initialize()
            config = (repo / 'configs/hypr/.config/hypr/hypridle.conf').read_text()
            self.assertIn('timeout = 120', config)
            self.assertIn('timeout = 800', config)
            self.assertIn('on-resume = pkill', config)
            self.assertIn('desktop_session.py --recover', config)
            self.assertIn('pidof hyprlock', config)
            backup = next((repo / 'state/settings-migrations').glob('schema-1-*.json'))
            self.assertEqual(json.loads(backup.read_text())['schema_version'], 1)

    def test_pointer_monitor_uses_scaled_and_rotated_geometry(self):
        monitor = {'id': 1, 'x': 1000, 'y': 0, 'width': 1920, 'height': 1080, 'transform': 1, 'scale': 2}
        self.assertEqual(shell_placement.pointer_monitor([monitor], {'x': 1300, 'y': 700}), monitor)
        self.assertIsNone(shell_placement.pointer_monitor([monitor], {'x': 1600, 'y': 10}))

    def test_off_workspace_recall_moves_exact_owned_window_without_switching_workspace(self):
        client = {'pid': os.getpid(), 'mapped': True, 'class': 'owned', 'address': '0xabc', 'monitor': 0,
                  'workspace': {'id': 1}, 'floating': True, 'size': [400, 300]}
        monitor = {'id': 1, 'x': 1000, 'y': 0, 'width': 1600, 'height': 1000, 'scale': 1, 'activeWorkspace': {'id': 4}, 'reserved': [0, 68, 0, 0]}
        def call(*args):
            if args[0] == 'clients': return json.dumps([client])
            if args[0] == 'cursorpos': return '{"x":1500,"y":200}'
            if args[0] == 'monitors': return json.dumps([monitor])
            return 'ok'
        with patch.dict(os.environ, {'HYPRLAND_INSTANCE_SIGNATURE': 'test'}), patch.object(shell_placement, 'hypr', side_effect=call) as commands:
            self.assertTrue(shell_placement.recall('owned'))
            self.assertIn(('dispatch', 'hl.dsp.window.move({ ["window"] = "address:0xabc", ["workspace"] = "4", ["follow"] = false })'), [c.args for c in commands.call_args_list])
            self.assertFalse(any('hl.dsp.focus({ ["workspace"]' in str(c.args) for c in commands.call_args_list))

    def test_recall_never_touches_an_unowned_client(self):
        with patch.dict(os.environ, {'HYPRLAND_INSTANCE_SIGNATURE': 'test'}), patch.object(shell_placement, 'hypr', return_value=json.dumps([{'pid': os.getpid() + 1, 'class': 'owned', 'mapped': True}])) as commands:
            self.assertFalse(shell_placement.recall('owned'))
            self.assertEqual(commands.call_count, 1)

    def test_recalled_floating_window_is_resized_to_the_destination_work_area(self):
        client = {'pid': os.getpid(), 'mapped': True, 'class': 'owned', 'address': '0xabc', 'monitor': 0,
                  'workspace': {'id': 1}, 'floating': True, 'size': [1080, 760]}
        monitor = {'id': 1, 'x': 1600, 'y': 0, 'width': 800, 'height': 600, 'scale': 1,
                   'activeWorkspace': {'id': 4}, 'reserved': [0, 68, 0, 0]}
        def call(*args):
            return {'clients': json.dumps([client]), 'cursorpos': '{"x":1800,"y":200}', 'monitors': json.dumps([monitor])}.get(args[0], 'ok')
        with patch.dict(os.environ, {'HYPRLAND_INSTANCE_SIGNATURE': 'test'}), patch.object(shell_placement, 'hypr', side_effect=call) as commands:
            self.assertTrue(shell_placement.recall('owned'))
        self.assertIn(('dispatch', 'hl.dsp.window.resize({ ["window"] = "address:0xabc", ["x"] = 776, ["y"] = 508 })'), [c.args for c in commands.call_args_list])

    def test_resume_recovers_only_failed_owned_units_after_environment_import(self):
        def command(*args):
            return Mock(stdout='failed' if 'kanso-launcher.service' in args else 'active')
        with patch.object(desktop_session, 'systemctl', side_effect=command) as commands:
            desktop_session.recover()
            self.assertEqual(commands.call_args_list[0].args[0], 'import-environment')
            self.assertIn(('reset-failed', 'kanso-launcher.service'), [c.args for c in commands.call_args_list])
            self.assertNotIn(('reset-failed', 'kanso-shell.service'), [c.args for c in commands.call_args_list])

    def test_custom_shell_starts_directly(self):
        with patch('shell_session.resolve_binary', return_value=Path('/usr/local/bin/kanso-shell')), \
             patch('shell_session.os.execv') as launch:
            shell_session.main()
        self.assertEqual(Path(launch.call_args.args[1][0]).name, 'kanso-shell')
        self.assertIn('--reserve-space', launch.call_args.args[1])
        self.assertIn('--notifications', launch.call_args.args[1])

    def test_charge_requests_follow_saved_limits_and_keep_automatic_battery_saver(self):
        script = Path(__file__).resolve().parents[1] / 'scripts/device_mode.sh'
        with tempfile.TemporaryDirectory() as directory:
            power = Path(directory)
            battery = power / 'BAT0'
            battery.mkdir()
            (battery / 'status').write_text('Discharging\n')
            (battery / 'capacity').write_text('47\n')
            override = power / 'battery-mode.override'
            override.write_text('desk\n')
            hyprctl = power / 'hyprctl'
            hyprctl.write_text('#!/bin/sh\nprintf "%s\\n" "$TEST_MONITORS"\n')
            hyprctl.chmod(0o755)
            env = {**os.environ, 'PATH': f'{power}:{os.environ["PATH"]}',
                   'DOTFILES_POWER_SUPPLY_ROOT': str(power),
                   'DOTFILES_BATTERY_MODE_OVERRIDE_FILE': str(override)}
            internal = [{'name': 'eDP-1'}]
            detached = [*internal, {'name': 'HDMI-A-1', 'disabled': True}]
            docked = [*internal, {'name': 'HDMI-A-1'}]
            for smart, limit, capacity, monitors, expected in [
                ('true', '85', 47, internal, 'manual:40:85'),
                ('true', '85', 47, detached, 'manual:40:85'),
                ('true', '85', 47, docked, 'manual:40:50'),
                ('false', '85', 47, docked, 'manual:80:85'),
                ('false', 'bad', 47, internal, 'manual:95:100'),
                ('true', '85', 15, docked, 'emergency'),
                ('false', '85', 15, internal, 'emergency'),
            ]:
                (battery / 'capacity').write_text(f'{capacity}\n')
                result = subprocess.run(['bash', str(script), 'request', smart, limit],
                                        env={**env, 'TEST_MONITORS': json.dumps(monitors)},
                                        check=True, text=True, capture_output=True)
                self.assertEqual(result.stdout.strip(), expected)

    def test_update_check_uses_isolated_checker_and_retains_partial_aur_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)
            def execute(argv, **kwargs):
                if argv[0] == 'checkupdates': return 'linux 1 -> 2'
                if argv[0] == 'yay': raise RuntimeError('network unavailable')
                return 'linux 1'
            with patch('system_updates.shutil.which', return_value='/bin/tool'), patch.object(system_updates, 'execute', side_effect=execute) as commands:
                result = system_updates.check(state)
                self.assertEqual(result['repository'], ['linux 1 -> 2'])
                self.assertIn('network unavailable', result['error'])
                self.assertFalse(any('-Sy' in c.args[0] for c in commands.call_args_list))
                self.assertTrue(result['checked'])

    def test_package_command_errors_are_visible_and_exit_two_means_no_repo_updates(self):
        with patch('system_updates.subprocess.run', return_value=Mock(returncode=2, stdout='', stderr='')):
            self.assertEqual(system_updates.execute(['checkupdates'], allowed=(0, 2)), '')
        with patch('system_updates.subprocess.run', return_value=Mock(returncode=1, stdout='', stderr='database unavailable')):
            with self.assertRaisesRegex(RuntimeError, 'database unavailable'):
                system_updates.execute(['checkupdates'])

    def test_package_overview_works_without_foreign_packages(self):
        with tempfile.TemporaryDirectory() as temporary, patch('system_updates.shutil.which', return_value='/bin/tool'), patch('system_updates.subprocess.run') as command:
            command.side_effect = [Mock(returncode=0, stdout='linux 1\n', stderr=''), Mock(returncode=1, stdout='', stderr='')]
            result = system_updates.status(Path(temporary))
        self.assertEqual(result['installed'], 1)
        self.assertEqual(result['foreign'], 0)

    def test_package_overview_handles_pacman_query_failure(self):
        with tempfile.TemporaryDirectory() as temporary, patch('system_updates.shutil.which', return_value='/bin/pacman'), patch('system_updates.subprocess.run') as command:
            command.side_effect = subprocess.TimeoutExpired(cmd=['pacman'], timeout=15)
            result = system_updates.status(Path(temporary))
        self.assertIsNone(result['installed'])
        self.assertIsNone(result['foreign'])
        self.assertIn('Package overview', result['error'])

    def test_updates_open_the_interactive_full_update_script_in_the_configured_terminal(self):
        with patch.dict(os.environ, {'KANSO_TERMINAL': 'kitty'}), patch('system_updates.shutil.which', return_value='/bin/kitty'), patch('desktop_launch.launch') as process:
            system_updates.launch()
        argv = process.call_args.args[0]
        self.assertEqual(argv[:3], ['kitty', '--', 'bash'])
        self.assertEqual(Path(argv[3]).name, 'system_update.sh')
        with patch('system_updates.shutil.which', return_value=None), patch('desktop_launch.launch') as process:
            with self.assertRaisesRegex(RuntimeError, 'terminal is unavailable'):
                system_updates.launch()
            process.assert_not_called()


if __name__ == '__main__':
    unittest.main()
