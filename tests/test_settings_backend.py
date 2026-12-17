"""Settings service writes and recovery tested without touching real hardware."""
import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'scripts'))
from settings_backend import Backend, Preferences, SettingsError, nm_fields, charging_controller_process, percentage
from settings_display_guard import guard


class PreferencesTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.repo = Path(self.directory.name)
        (self.repo/'settings').mkdir()
        self.defaults = json.loads((REPO/'settings/defaults.json').read_text())
        (self.repo/'settings/defaults.json').write_text(json.dumps(self.defaults))
        (self.repo/'settings/preferences.json').write_text(json.dumps(self.defaults))
        self.preferences = Preferences(self.repo/'state', self.repo)

    def test_bar_position_persists_and_resets_without_overwriting_other_choices(self):
        backend = Backend(self.preferences.state)
        backend.preferences = self.preferences
        with patch('settings_backend.shutil.which', return_value='/usr/bin/gapplication'), \
             patch('settings_backend.run') as command:
            backend.shell_change(layout='continuous', position='left')
            backend.shell_change(position='right')
            shell = self.preferences.read()['shell']
            self.assertEqual(shell['position'], 'right')
            self.assertEqual(shell['layout'], 'continuous')
            self.assertEqual(command.call_args.args[-1], 'reload-preferences')

            written = self.preferences.path.read_bytes()
            for invalid in ('center', [], None):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    backend.shell_change(position=invalid)
                self.assertEqual(self.preferences.path.read_bytes(), written)

            backend.shell_change(**self.preferences.defaults()['shell'])
            self.assertEqual(self.preferences.read()['shell']['position'], 'top')

    def test_bar_display_changes_keep_other_outputs_and_remember_selection(self):
        backend = Backend(self.preferences.state)
        backend.preferences = self.preferences
        with patch('settings_backend.shutil.which', return_value='/usr/bin/gapplication'), \
             patch('settings_backend.run') as command:
            backend.shell_change(position='left', display_position=('eDP-1', 'right'))
            backend.shell_change(display_position=('HDMI-A-1', 'bottom'))
            backend.shell_change(show_on_all_displays=False, connected_displays=('eDP-1', 'HDMI-A-1'))
            self.assertCountEqual(backend.shell()['visible_displays'], ('eDP-1', 'HDMI-A-1'))
            backend.shell_change(display_visibility=('eDP-1', False))
            backend.shell_change(show_on_all_displays=True)
            backend.shell_change(show_on_all_displays=False, connected_displays=('eDP-1',))
            shell = backend.shell()
            self.assertEqual(shell['visible_displays'], ['HDMI-A-1'])
            self.assertEqual(shell['display_positions'], {'eDP-1': 'right', 'HDMI-A-1': 'bottom'})
            self.assertEqual(shell['position'], 'left')

            written = self.preferences.path.read_bytes()
            command.reset_mock()
            for update in ({'display_position': ('eDP-1', 'center')},
                           {'display_visibility': ('DP-1,HDMI-A-1', True)},
                           {'display_positions': {'HDMI-A-1': []}},
                           {'visible_displays': ['eDP-1', 'eDP-1']}):
                with self.subTest(update=update), self.assertRaises(ValueError):
                    backend.shell_change(**update)
                self.assertEqual(self.preferences.path.read_bytes(), written)
            command.assert_not_called()

            backend.shell_change(**self.preferences.defaults()['shell'])
            self.assertTrue(backend.shell()['show_on_all_displays'])
            self.assertIsNone(backend.shell()['visible_displays'])
            self.assertEqual(backend.shell()['display_positions'], {})

    def test_input_changes_live_and_tracked_configuration(self):
        with patch('settings_backend.run', return_value='ok') as command:
            self.preferences.input_change('input:kb_layout', 'us')
        command.assert_called_once_with('hyprctl', 'eval', 'hl.config({ ["input.kb_layout"] = "us" })')
        self.assertEqual(self.preferences.read()['hyprland']['input:kb_layout'], 'us')
        rendered = (self.repo/'configs/hypr/.config/hypr/kanso-settings.lua').read_text()
        self.assertIn('["input.kb_layout"] = "us"', rendered)
        self.assertNotIn(str(self.repo), rendered)
        self.assertEqual(self.preferences.defaults()['hyprland']['input:kb_layout'], self.defaults['hyprland']['input:kb_layout'])

    def test_failed_live_write_preserves_configuration(self):
        before = (self.repo/'settings/preferences.json').read_bytes()
        with patch('settings_backend.run', side_effect=SettingsError('Rejected')):
            with self.assertRaises(SettingsError):
                self.preferences.input_change('input:kb_layout', 'us')
        self.assertEqual((self.repo/'settings/preferences.json').read_bytes(), before)

    def test_window_rounding_uses_theme_radius_until_changed_and_remembers_it_when_off(self):
        backend = Backend(self.preferences.state)
        backend.preferences = self.preferences
        rendered = self.repo / 'configs/hypr/.config/hypr/kanso-settings.lua'
        self.preferences.initialize()
        self.assertNotIn('decoration.rounding', rendered.read_text())

        with patch('settings_backend.run', side_effect=['{"int":24}', 'ok', 'ok', 'ok']) as command:
            backend.window_decorations_change(rounded=False)
            self.assertEqual(self.preferences.read()['appearance']['window_decorations'], {'rounded': False, 'radius': 24, 'dim_inactive': False})
            self.assertIn('["decoration.rounding"] = 0', rendered.read_text())
            backend.window_decorations_change(rounded=True)
            self.assertEqual(command.call_args.args[-1], 'hl.config({ ["decoration.rounding"] = 24 })')
            backend.window_decorations_change(radius=16)
            self.assertIn('["decoration.rounding"] = 16', rendered.read_text())

        backend.reset_window_decorations()
        self.assertEqual(self.preferences.read()['appearance']['window_decorations'], {'rounded': None, 'radius': None, 'dim_inactive': False})
        self.assertNotIn('decoration.rounding', rendered.read_text())

    def test_window_dimming_is_global_and_keeps_theme_rounding(self):
        backend = Backend(self.preferences.state)
        backend.preferences = self.preferences
        with patch('settings_backend.run', return_value='ok') as command:
            backend.window_dimming_change(True)
        self.assertIn('["decoration.dim_strength"] = 0.5', command.call_args.args[-1])
        self.assertIn('["decoration.dim_inactive"] = true', command.call_args.args[-1])
        rendered = (self.repo / 'configs/hypr/.config/hypr/kanso-settings.lua').read_text()
        self.assertIn('["decoration.dim_inactive"] = true', rendered)
        self.assertNotIn('decoration.rounding', rendered)
        with patch('settings_backend.run', return_value='Rejected'):
            with self.assertRaises(SettingsError):
                backend.window_dimming_change(False)
        self.assertTrue(self.preferences.read()['appearance']['window_decorations']['dim_inactive'])

    def test_rejected_window_rounding_keeps_preferences(self):
        backend = Backend(self.preferences.state)
        backend.preferences = self.preferences
        before = self.preferences.path.read_bytes()
        with patch('settings_backend.run', side_effect=['{"int":24}', 'Rejected']):
            with self.assertRaisesRegex(SettingsError, 'Rejected'):
                backend.window_decorations_change(rounded=False)
        self.assertEqual(self.preferences.path.read_bytes(), before)
        with patch('settings_backend.run', return_value='{"int":24}') as command:
            with self.assertRaisesRegex(SettingsError, 'corner radius'):
                backend.window_decorations_change(radius='18; invalid')
            command.assert_called_once_with('hyprctl', '-j', 'getoption', 'decoration:rounding', timeout=2)
        self.assertEqual(self.preferences.path.read_bytes(), before)

    def test_reset_uses_factory_defaults_and_retains_other_pages(self):
        data = self.preferences.read()
        data['hyprland']['input:kb_layout'] = 'us'
        data['hyprland']['animations:enabled'] = 'false'
        data['monitors'] = {'HDMI-A-1': 'HDMI-A-1,preferred,auto,1'}
        data['switcher'] = {'layout': 'gallery', 'extension': 'preserve'}
        self.preferences.save(data)
        with patch('settings_backend.run', return_value='ok'):
            self.preferences.reset_input()
        self.assertEqual({key: value for key, value in self.preferences.read()['hyprland'].items() if key.startswith('input:')}, {key: value for key, value in self.defaults['hyprland'].items() if key.startswith('input:')})
        self.assertEqual(self.preferences.read()['hyprland']['animations:enabled'], 'false')
        self.assertEqual(self.preferences.read()['monitors'], data['monitors'])
        self.assertEqual(self.preferences.read()['switcher'], {'layout': 'grid', 'extension': 'preserve'})

    def test_window_switcher_layout_updates_without_a_compositor_command(self):
        backend = Backend(self.preferences.state)
        backend.preferences = self.preferences
        with patch('settings_backend.run') as command:
            backend.switcher_layout_change('gallery')
            with self.assertRaisesRegex(SettingsError, 'Grid or Gallery'):
                backend.switcher_layout_change('invalid')
            command.assert_not_called()
        self.assertEqual(self.preferences.read()['switcher'], {'layout': 'gallery'})

    def test_clipboard_settings_validate_persist_and_reset_with_input(self):
        backend = Backend(self.preferences.state)
        backend.preferences = self.preferences
        with patch('clipboard_store.notify_clipboard_picker') as notify:
            saved = backend.clipboard_change(
                persist_history=True,
                max_entries=200,
                filter_secrets=False,
                auto_clear_secrets_s=30,
                clear_on_lock=True,
                excluded_apps='KeePassXC, Ledger, keepassxc',
            )
            notify.assert_called_once_with('reload-settings')
        self.assertTrue(saved['persist_history'])
        self.assertEqual(saved['max_entries'], 200)
        self.assertFalse(saved['filter_secrets'])
        self.assertEqual(saved['auto_clear_secrets_s'], 30)
        self.assertTrue(saved['clear_on_lock'])
        self.assertEqual(saved['excluded_apps'], ['keepassxc', 'ledger'])

        before = self.preferences.path.read_bytes()
        with patch('clipboard_store.notify_clipboard_picker') as notify:
            with self.assertRaises(SettingsError):
                backend.clipboard_change(max_entries=9999)
            with self.assertRaises(SettingsError):
                backend.clipboard_change(excluded_apps='bad\ncontrol\x00char')
            notify.assert_not_called()
        self.assertEqual(self.preferences.path.read_bytes(), before)

        with patch('settings_backend.run', return_value='ok'):
            self.preferences.reset_input()
        self.assertEqual(self.preferences.read()['clipboard'], self.defaults['clipboard'])

    def test_config_injection_is_rejected_before_any_command(self):
        with patch('settings_backend.run') as command:
            with self.assertRaises(SettingsError):
                self.preferences.input_change('input:kb_layout', 'us\nexec = dangerous')
            command.assert_not_called()

    def test_idle_render_keeps_lock_before_sleep_and_portable_paths(self):
        data = self.preferences.read()
        data['idle']['sleep'] = 0
        self.preferences.save(data)
        rendered = (self.repo/'configs/hypr/.config/hypr/hypridle.conf').read_text()
        self.assertIn('before_sleep_cmd = pidof hyprlock', rendered)
        self.assertNotIn('suspend-then-hibernate', rendered)
        self.assertNotIn(str(self.repo), rendered)


class AdapterTests(unittest.TestCase):
    def test_controller_identity_resolves_installed_source_link(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            script = root / 'repo/scripts/battery_mode_controller.sh'
            script.parent.mkdir(parents=True)
            script.touch()
            link = root / 'source'
            link.symlink_to(root / 'repo', target_is_directory=True)
            installed = os.fsencode(link / 'scripts/battery_mode_controller.sh')
            self.assertTrue(charging_controller_process([b'bash', installed], script))
            self.assertFalse(charging_controller_process([b'bash', b'-c', installed], script))
            self.assertFalse(charging_controller_process([b'bash', b'battery_mode_controller.sh'], script))
            self.assertFalse(charging_controller_process([b'python', installed], script))
            self.assertFalse(charging_controller_process([b'bash', os.fsencode(root/'other.sh')], script))

    def test_missing_bluetooth_hardware_does_not_require_a_running_daemon(self):
        with patch('settings_backend.Path.glob', return_value=iter(())):
            self.assertEqual({'adapters': [], 'devices': []}, Backend().bluetooth())

    def test_airplane_mode_marks_missing_virtual_radios_unavailable(self):
        backend = Backend()
        with patch('settings_backend.run', return_value='enabled:enabled:enabled:enabled') as run, \
                patch.object(backend, 'bluetooth', return_value={'adapters': []}), \
                patch('settings_backend.Path.glob', return_value=iter(())):
            # Global NetworkManager radio flags do not establish that a radio
            # device is attached to this host.
            self.assertEqual({'available': False, 'enabled': False, 'radios': []},
                             backend.airplane_state([]))
        with patch.object(backend, 'airplane_state', return_value={'available': False,
                        'enabled': False, 'radios': []}) as state, patch('settings_backend.run') as run:
            with self.assertRaisesRegex(SettingsError, 'no supported wireless radios'):
                backend.airplane_mode(True)
        state.assert_called_once_with()
        run.assert_not_called()

    def test_airplane_mode_reports_nmcli_state_and_reads_back_after_toggle(self):
        backend = Backend()
        device = {'device': 'wlan0', 'type': 'wifi', 'state': 'disconnected', 'connection': ''}
        live = {'available': True, 'enabled': False,
                'radios': [{'name': 'Wi-Fi', 'kind': 'network', 'radio': 'wifi', 'enabled': True}]}
        after = {'available': True, 'enabled': True,
                 'radios': [{'name': 'Wi-Fi', 'kind': 'network', 'radio': 'wifi', 'enabled': False}]}
        with patch('settings_backend.run', return_value='enabled:enabled:missing:enabled') as run, \
                patch.object(backend, 'bluetooth', return_value={'adapters': []}), \
                patch('settings_backend.Path.glob', return_value=iter(())):
            self.assertEqual(live, backend.airplane_state([device]))
        with patch('settings_backend.run', return_value='ok') as run, \
                patch.object(backend, 'airplane_state', side_effect=[live, after]):
            result = backend.airplane_mode(True)
        self.assertEqual({**after, 'changed': True}, result)
        run.assert_called_once_with('nmcli', 'radio', 'wifi', 'off')

    def test_airplane_mode_treats_unknown_network_manager_state_as_unavailable(self):
        backend = Backend()
        device = {'device': 'wlan0', 'type': 'wifi', 'state': 'disconnected', 'connection': ''}
        with patch('settings_backend.run', return_value='missing:enabled:missing:enabled'), \
                patch.object(backend, 'bluetooth', return_value={'adapters': []}), \
                patch('settings_backend.Path.glob', return_value=iter(())):
            self.assertEqual({'available': False, 'enabled': False, 'radios': [],
                              'reason': 'Wi-Fi radio state is unknown.'},
                             backend.airplane_state([device]))

    def test_kernel_radio_blocks_override_stale_network_manager_and_bluez_state(self):
        backend = Backend()
        switches = {'wlan': [(False, True)], 'bluetooth': [(True, False)]}
        with patch.object(backend, '_radio_switches', side_effect=lambda kind: switches.get(kind, [])), \
                patch.object(backend, 'bluetooth') as bluez, \
                patch('settings_backend.run', side_effect=[
                    'lan:ethernet:connected:Wired\nwlan0:wifi:connected:Home',
                    'enabled:enabled:missing:enabled',
                    'uuid:802-11-wireless:Home:',
                ]) as run:
            network = backend.network()
        self.assertTrue(network['airplane']['enabled'])
        self.assertTrue(network['wireless'])
        self.assertFalse(network['enabled'])
        self.assertEqual(network['networks'], [])
        self.assertEqual(run.call_count, 3)
        bluez.assert_not_called()

    def test_airplane_off_releases_a_bluetooth_soft_block_before_powering_the_adapter(self):
        backend = Backend()
        before = {'available': True, 'enabled': True,
                  'radios': [{'name': 'Bluetooth', 'kind': 'bluetooth', 'enabled': False}]}
        after = {'available': True, 'enabled': False,
                 'radios': [{'name': 'Bluetooth', 'kind': 'bluetooth', 'enabled': True}]}
        events = []
        with patch.object(backend, '_radio_switches', return_value=[(True, False)]), \
                patch.object(backend, 'airplane_state', side_effect=[before, after]), \
                patch.object(backend, 'bluetooth', return_value={'adapters': [{'path': '/org/bluez/hci0', 'Powered': False}]}), \
                patch.object(backend, 'bluetooth_power', side_effect=lambda *args: events.append(args)), \
                patch('settings_backend.run', side_effect=lambda *args: events.append(args)):
            self.assertTrue(backend.airplane_mode(False)['changed'])
        self.assertEqual(events, [('rfkill', 'unblock', 'bluetooth'), ('/org/bluez/hci0', True)])

    def test_nmcli_escaped_names_and_addresses(self):
        self.assertEqual(nm_fields(r'*:Home\:Office:80:WPA2:AA\:BB\:CC:wlan0'), ['*', 'Home:Office', '80', 'WPA2', 'AA:BB:CC', 'wlan0'])

    def test_audio_operations_use_literal_arguments(self):
        with patch('settings_backend.run') as command:
            Backend().audio_change('sink', 'volume', 'device with spaces;literal', 150)
        command.assert_called_once_with('pactl', 'set-sink-volume', 'device with spaces;literal', '100%')

    def test_invalid_network_address_does_not_modify_connection(self):
        with patch('settings_backend.run') as command:
            with self.assertRaises(SettingsError):
                Backend().connection_update('uuid', 'manual', 'not an IP', '', '', True)
            command.assert_not_called()

    def test_wifi_password_uses_stdin_and_preserves_literal_arguments(self):
        secret = 'an example password with spaces; $literal'
        for hidden in (False, True):
            for failed in (False, True):
                with self.subTest(hidden=hidden, failed=failed):
                    with patch('settings_backend.run', side_effect=SettingsError('Connection failed') if failed else None) as command:
                        try:
                            Backend().wifi_connect({'bssid': 'AA:BB:CC:DD:EE:FF', 'device': 'wlan0'}, secret, hidden)
                        except SettingsError:
                            self.assertTrue(failed)
                    self.assertNotIn(secret, command.call_args.args)
                    self.assertNotIn('--passwd-file', command.call_args.args)
                    self.assertEqual(command.call_args.args[:4], ('nmcli', '--ask', '--wait', '35'))
                    self.assertEqual(command.call_args.kwargs['input'], secret + '\n')
                    self.assertEqual(command.call_args.args[-2:], ('hidden', 'yes') if hidden else ('ifname', 'wlan0'))

    def test_wifi_rejects_multiline_secrets_before_running_command(self):
        for secret in ('bad\npassword', 'bad\rpassword'):
            with patch('settings_backend.run') as command, self.assertRaises(SettingsError):
                Backend().wifi_connect({'bssid': 'example', 'device': 'wlan0'}, secret)
            command.assert_not_called()

    def test_command_errors_redact_stdin_secrets(self):
        from settings_backend import run
        import subprocess
        secret = 'private password'
        response = subprocess.CompletedProcess([], 1, '', 'Rejected ' + secret)
        with patch('settings_backend.shutil.which', return_value='/usr/bin/nmcli'), patch('settings_backend.subprocess.run', return_value=response) as command:
            with self.assertRaises(SettingsError) as error:
                run('nmcli', '--ask', input=secret + '\n')
        self.assertNotIn(secret, str(error.exception))
        self.assertEqual(command.call_args.kwargs['input'], secret + '\n')

    def test_display_requires_supported_modes_and_confirmation_guard(self):
        monitor = {'name':'HDMI-A-1','availableModes':['1920x1080@60.00Hz']}
        backend = Backend()
        self.assertEqual(backend.display_rule(monitor, monitor['availableModes'][0], '1.25', 'auto', 0), 'HDMI-A-1,1920x1080@60.00,auto,1.25,transform,0')
        with self.assertRaises(SettingsError):
            backend.display_rule(monitor, 'unsupported', '1', 'auto', 0)
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory)/'guard.json'
            originals = ['HDMI-A-1,preferred,auto,1', 'eDP-1,preferred,auto,1']
            for confirmed in (False, True):
                marker.write_text(json.dumps({'original': originals, 'confirmed': confirmed}))
                with patch('settings_display_guard.Backend') as service:
                    guard(marker, delay=0)
                    if confirmed:
                        service().display_apply_many.assert_not_called()
                    else:
                        service().display_apply_many.assert_called_once_with(originals)
                self.assertFalse(marker.exists())

    def test_display_confirmation_saves_the_scale_actually_applied(self):
        backend = Backend()
        monitor = {'name': 'Virtual-1', 'scale': .8, 'description': 'QEMU Monitor', 'width': 1600, 'height': 1000, 'refreshRate': 75}
        with patch('settings_backend.run', return_value=json.dumps([monitor])):
            rules, notes = backend.display_actual_rules({'Virtual-1':'Virtual-1,1600x1000@75,0x0,0.75,transform,0'})
        self.assertEqual('Virtual-1,1600x1000@75,0x0,0.8,transform,0', rules['Virtual-1'])
        self.assertIn('80% scale', notes[0])
        with patch('settings_backend.run', return_value='[]'):
            with self.assertRaises(SettingsError):
                backend.display_actual_rules(rules)

    def test_display_enable_explicitly_clears_disabled_lua_field(self):
        from hyprland_lua_config import monitor_call
        self.assertIn('["disabled"] = false', monitor_call('eDP-1,preferred,auto,1'))
        self.assertIn('["disabled"] = true', monitor_call('eDP-1,disable'))
        with patch('settings_backend.run', return_value='ok') as command:
            Backend().display_apply('eDP-1,preferred,auto,1')
        self.assertIn('["disabled"] = false', command.call_args.args[-1])

    def test_display_waits_for_asynchronous_enable_and_mode_commit(self):
        before = {'name': 'eDP-1', 'width': 1920, 'height': 1080, 'refreshRate': 60, 'scale': 1}
        after = {**before, 'width': 1280, 'height': 720, 'refreshRate': 75}
        rule = {'eDP-1': 'eDP-1,1280x720@75,0x0,1,transform,0'}
        with patch('settings_backend.run', side_effect=[json.dumps([]), json.dumps([before]), json.dumps([after]), json.dumps([after])]) as command, patch('settings_backend.time.sleep'):
            self.assertEqual(Backend().display_wait_for_rules(rule)[0], rule)
        self.assertEqual(command.call_count, 4)
        for wrong in (before, {**after, 'refreshRate': 60}, {**after, 'disabled': True}):
            with self.subTest(wrong=wrong), patch('settings_backend.run', return_value=json.dumps([wrong])):
                with self.assertRaises(SettingsError):
                    Backend().display_wait_for_rules(rule, timeout=0)

    def test_display_disable_is_verified(self):
        with patch('settings_backend.run', return_value=json.dumps([{'name': 'eDP-1'}])):
            with self.assertRaises(SettingsError):
                Backend().display_actual_rules({'eDP-1': 'eDP-1,disable'})
        with patch('settings_backend.run', return_value='[]'):
            self.assertEqual(Backend().display_actual_rules({'eDP-1': 'eDP-1,disable'})[0], {'eDP-1': 'eDP-1,disable'})

    def test_display_failure_notice_survives_page_refresh_after_rollback(self):
        from settings_app import Settings
        from types import SimpleNamespace
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / 'guard.json'
            events = []
            pending = {'original': ['eDP-1,disable'], 'marker': marker}
            app = SimpleNamespace(display_pending=pending, backend=Mock(),
                                  show_page=lambda page: events.clear(),
                                  notice=lambda message, error: events.append((message, error)))
            app.submit = lambda work, success: success(work())
            Settings.revert_display(app, problem='The display could not be enabled.')
            self.assertIsNone(app.display_pending)
            self.assertEqual(events, [('The display could not be enabled. Previous settings restored.', True)])
            app.backend.display_apply_many.assert_called_once_with(pending['original'])
            self.assertTrue(json.loads(marker.read_text())['confirmed'])

    def test_kanshi_manual_layout_updates_the_existing_manager_and_restores(self):
        from settings_displays import PROFILE_PATH
        monitors = [dict(name='eDP-2', disabled=True, availableModes=['1920x1080@60.00Hz']),
                    dict(name='DP-3', width=2560, height=1440, refreshRate=144, x=0, y=0, scale=1)]
        with tempfile.TemporaryDirectory() as directory:
            backend = Backend()
            backend.preferences.repo = Path(directory)
            profile = Path(directory) / PROFILE_PATH
            def command(*args, **kwargs):
                if args[:2] == ('kanshictl', 'status'):
                    return 'Current profile: docked'
                if args[:3] == ('hyprctl', 'monitors', 'all'):
                    return json.dumps(monitors)
                return ''
            with patch('settings_backend.run', side_effect=command) as run:
                backend.display_apply('eDP-2,preferred,auto-down,1')
                self.assertIn('output eDP-2 enable mode preferred position 0,1440', profile.read_text())
                self.assertIn('output DP-3 enable mode 2560x1440@144 position 0,0', profile.read_text())
                self.assertFalse(any(call.args[:2] == ('hyprctl', 'eval') for call in run.call_args_list))
                self.assertIn(unittest.mock.call('kanshictl', 'switch', 'kanso-settings'), run.call_args_list)
                backend.display_apply('eDP-2,disable')
                self.assertIn('output eDP-2 disable', profile.read_text())
            before = profile.read_text()
            def failed(*args, **kwargs):
                if args[:2] == ('kanshictl', 'reload'):
                    raise SettingsError('bad configuration')
                return command(*args, **kwargs)
            with patch('settings_backend.run', side_effect=failed), self.assertRaises(SettingsError):
                backend.display_apply('eDP-2,preferred,auto,1')
            self.assertEqual(profile.read_text(), before)

    def test_kanshi_renderer_preserves_rotation_and_rejects_injection(self):
        from settings_displays import kanshi_profile
        monitors = [dict(name='DP-1', width=1920, height=1080, scale=1.5, transform=1, refreshRate=60),
                    dict(name='eDP-1', disabled=True, availableModes=['1920x1080@60Hz'])]
        content = kanshi_profile(monitors, ['eDP-1,preferred,auto-right,1'])
        self.assertIn('output DP-1 enable mode 1920x1080@60 position 0,0 scale 1.5 transform 90', content)
        self.assertIn('output eDP-1 enable mode preferred position 720,0', content)
        with self.assertRaises(ValueError):
            kanshi_profile([{'name': 'DP-1\nexec bad'}], [])

    def test_display_hotkey_clears_manual_profile_and_preserves_docking_actions(self):
        import subprocess
        from settings_displays import PROFILE_PATH
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            script = repo / 'scripts/monitor_toggle.sh'
            script.parent.mkdir()
            script.write_text((REPO / 'scripts/monitor_toggle.sh').read_text())
            profile = repo / PROFILE_PATH
            profile.parent.mkdir(parents=True)
            binaries = repo / 'bin'
            binaries.mkdir()
            for name, body in {
                'hyprctl': 'case " $* " in *" all "*) printf "%s\\n" "$KANSO_TEST_MONITORS_ALL";; *) printf "%s\\n" "$KANSO_TEST_MONITORS";; esac',
                'kanshictl': 'printf "%s\\n" "$*" >> "$KANSO_TEST_LOG"',
            }.items():
                path = binaries / name
                path.write_text('#!/bin/sh\n' + body + '\n')
                path.chmod(0o755)
            for active, every, expected in [
                ('Monitor eDP-1 (ID 0)', 'Monitor eDP-1 (ID 0)', 'reload'),
                # Internal panel present (in `monitors all`) but inactive (LVDS, not eDP).
                ('Monitor HDMI-A-1 (ID 0)', 'Monitor HDMI-A-1 (ID 0)\nMonitor LVDS-1 (ID 1)', 'switch dual'),
                # Desktop PC with no internal panel: clean no-op, profile untouched.
                ('Monitor DP-1 (ID 0)', 'Monitor DP-1 (ID 0)\n\tdescription: Generic LVDS-1 adapter', ''),
                # Older hyprctl where `monitors all` errors: fall back to active list.
                ('Monitor eDP-1 (ID 0)', 'Invalid command', 'reload'),
            ]:
                profile.write_text('profile kanso-settings { }\n')
                log = repo / 'commands'
                log.unlink(missing_ok=True)
                result = subprocess.run(['bash', str(script)], check=False, capture_output=True, text=True, env={**os.environ,
                    'PATH': str(binaries) + ':' + os.environ['PATH'],
                    'KANSO_TEST_MONITORS': active, 'KANSO_TEST_MONITORS_ALL': every, 'KANSO_TEST_LOG': str(log)})
                self.assertEqual(result.returncode, 0, result.stderr)
                if expected:
                    self.assertNotIn('profile kanso-settings', profile.read_text())
                    self.assertEqual(log.read_text().strip(), expected)
                else:
                    self.assertIn('No built-in laptop display', result.stderr)
                    self.assertEqual(profile.read_text(), 'profile kanso-settings { }\n')
                    self.assertFalse(log.exists())

    def test_hidden_network_and_vpn_import_use_explicit_arguments(self):
        backend = Backend()
        with patch('settings_backend.run') as command:
            backend.wifi_hidden('Hidden ; literal SSID', 'wlan0', '')
        self.assertEqual(command.call_args.args[-2:], ('hidden', 'yes'))
        self.assertIn('Hidden ; literal SSID', command.call_args.args)
        with tempfile.NamedTemporaryFile(suffix='.ovpn') as config:
            with patch('settings_backend.run') as command:
                backend.vpn_import(config.name, 'openvpn')
        command.assert_called_once_with('nmcli', 'connection', 'import', 'type', 'openvpn', 'file', config.name)

    def test_dnd_only_toggles_when_needed_and_checks_the_result(self):
        def command(*args, **kwargs):
            if 'GetState' in args:
                return '{"data": [true, 4500]}'
            self.fail('Already-enabled Do Not Disturb must not toggle off')
        with patch('settings_backend.run', side_effect=command), patch.object(Backend, 'glass_notification_service', return_value=True):
            Backend().dnd_change(True)


    def test_display_guard_handles_missing_or_corrupt_marker_file(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / 'absent_guard.json'
            with patch('settings_display_guard.Backend') as service:
                guard(missing, delay=0)
                service().display_apply_many.assert_not_called()
            corrupt = Path(directory) / 'corrupt_guard.json'
            corrupt.write_text('invalid json {{{')
            with patch('settings_display_guard.Backend') as service:
                guard(corrupt, delay=0)
                service().display_apply_many.assert_not_called()
            self.assertFalse(corrupt.exists())

    def test_charging_inspects_configured_battery_name(self):
        backend = Backend()
        self.assertIsNone(backend.charging([]))
        with tempfile.TemporaryDirectory() as temporary:
            bat1 = Path(temporary) / 'BAT1'
            bat1.mkdir()
            (bat1 / 'charge_control_end_threshold').write_text('80\n')
            (bat1 / 'charge_control_start_threshold').write_text('40\n')
            with patch('settings_backend.Path') as mock_path:
                mock_path.side_effect = lambda p: Path(temporary) if p == '/sys/class/power_supply' else Path(p)
                result = backend.charging([{'name': 'BAT1'}])
                self.assertEqual(result['end'], 80)

    def test_percentage_calculation_handles_malformed_and_missing_payloads(self):
        self.assertEqual(0, percentage({}))
        self.assertEqual(0, percentage(None))
        self.assertEqual(0, percentage({'front-left': {}}))
        self.assertEqual(0, percentage({'front-left': {'value': 'not-an-int'}}))
        self.assertEqual(0, percentage({'front-left': {'value': None}}))
        self.assertEqual(50, percentage({'front-left': {'value': 32768}}))
        self.assertEqual(100, percentage({'front-left': {'value': 65536}, 'front-right': {'value': 65536}}))

    def test_sound_handles_pactl_failures_and_missing_keys(self):
        backend = Backend()
        with patch('settings_backend.run', side_effect=SettingsError('pactl is not installed.')):
            result = backend.sound()
            self.assertEqual({'outputs': [], 'inputs': [], 'apps': []}, result)

        def mock_run(*args, **kwargs):
            if 'sinks' in args:
                return json.dumps([
                    {'name': 'alsa_output.pci', 'description': 'Builtin', 'volume': {'front': {'value': 65536}}, 'mute': False},
                    {'name': 'null_desc.sink', 'description': None, 'volume': {}, 'mute': None, 'ports': None}
                ])
            if 'get-default-sink' in args:
                return 'alsa_output.pci'
            if 'sources' in args:
                return '[]'
            if 'sink-inputs' in args:
                return json.dumps([{'index': 42, 'properties': None, 'volume': {'mono': {'value': 32768}}}])
            return ''
        with patch('settings_backend.run', side_effect=mock_run):
            result = backend.sound()
            self.assertEqual(2, len(result['outputs']))
            self.assertEqual('alsa_output.pci', result['outputs'][0]['id'])
            self.assertTrue(result['outputs'][0]['default'])
            self.assertEqual(100, result['outputs'][0]['volume'])
            self.assertFalse(result['outputs'][0]['mute'])
            # Null description should fall back to device name, ports to empty list
            self.assertEqual('null_desc.sink', result['outputs'][1]['name'])
            self.assertEqual([], result['outputs'][1]['ports'])
            # Sink input with null properties should default to 'Application'
            self.assertEqual(1, len(result['apps']))
            self.assertEqual('Application', result['apps'][0]['name'])
            self.assertEqual(50, result['apps'][0]['volume'])

    def test_audio_change_validates_volume_input(self):
        backend = Backend()
        with self.assertRaises(SettingsError):
            backend.audio_change('sink', 'volume', 'my-sink', 'invalid')
        with self.assertRaises(SettingsError):
            backend.audio_change('sink', 'volume', 'my-sink', None)
        with patch('settings_backend.run') as mock_run:
            backend.audio_change('sink', 'volume', 'my-sink', '75')
            mock_run.assert_called_once_with('pactl', 'set-sink-volume', 'my-sink', '75%')

    def test_sound_normalizes_ports(self):
        backend = Backend()
        def mock_run(*args, **kwargs):
            if 'sinks' in args:
                return json.dumps([{
                    'name': 'sink1',
                    'description': 'Sink 1',
                    'ports': [{'name': 'analog-speaker', 'description': 'Speakers'}, {'name': 'headphones', 'description': None}]
                }])
            if 'get-default-sink' in args:
                return 'sink1'
            if 'sources' in args or 'sink-inputs' in args:
                return '[]'
            return ''
        with patch('settings_backend.run', side_effect=mock_run):
            result = backend.sound()
            ports = result['outputs'][0]['ports']
            self.assertEqual(2, len(ports))
            self.assertEqual('analog-speaker', ports[0]['name'])
            self.assertEqual('Speakers', ports[0]['description'])
            self.assertEqual('headphones', ports[1]['name'])
            self.assertEqual('headphones', ports[1]['description'])


if __name__ == '__main__':
    unittest.main()
