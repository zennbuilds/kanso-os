"""Shortcut persistence, pointer limits, screen safety and battery capability."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'scripts'))
from settings_backend import Backend, Preferences, SettingsError
from settings_shortcuts import replace_chords, validate_chord
from shortcuts import load_shortcuts


class ShortcutEditingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name)
        config = self.repo / 'configs/hypr/.config/hypr'
        config.mkdir(parents=True)
        for name in ('hyprland.lua', 'hyprshell.toml'):
            shutil.copy(REPO / 'configs/hypr/.config/hypr' / name, config / name)
        self.backend = Backend()
        self.backend.preferences.repo = self.repo

    def test_compound_shortcut_keeps_both_actions_and_identity(self):
        entry = next(e for e in load_shortcuts(self.repo) if e.name == 'Toggle scratchpad terminal')
        updated = replace_chords(self.repo, {entry.binding_id: ('SUPER CTRL', 'T')})
        self.assertIn('hl.bind("SUPER + CTRL + T", hl.dsp.workspace.toggle_special("scratchpad")', updated)
        self.assertIn('hl.bind("SUPER + CTRL + T", hl.dsp.exec_cmd("kitty --class kitty-scratchpad")', updated)
        (self.repo / 'configs/hypr/.config/hypr/hyprland.lua').write_text(updated)
        changed = next(e for e in load_shortcuts(self.repo) if e.name == entry.name)
        self.assertEqual(changed.binding_id, entry.binding_id)
        self.assertEqual(changed.shortcut, 'Super + Ctrl + T')

    def test_duplicate_media_actions_have_distinct_stable_ids(self):
        entries = [e for e in load_shortcuts(self.repo) if e.name == 'Play / pause']
        self.assertEqual(len(entries), 2)
        self.assertNotEqual(entries[0].binding_id, entries[1].binding_id)

    def test_conflict_and_config_injection_are_rejected(self):
        entry = next(e for e in load_shortcuts(self.repo) if e.name == 'Themes')
        for mods, key in [('SUPER', 'Q'), ('ALT', 'Tab'), ('SUPER', 'X\nexec=dangerous')]:
            with self.assertRaises(ValueError):
                validate_chord(self.repo, entry.binding_id, mods, key)

    def test_failed_preflight_preserves_tracked_file(self):
        path = self.repo / 'configs/hypr/.config/hypr/hyprland.lua'
        before = path.read_bytes()
        entry = next(e for e in load_shortcuts(self.repo) if e.name == 'Themes')
        with patch('settings_backend.run', side_effect=SettingsError('Invalid key')):
            with self.assertRaises(SettingsError):
                self.backend.shortcut_change(entry.binding_id, 'SUPER', 'T')
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse(list(path.parent.glob('.shortcut-check-*')))

    def test_reload_failure_restores_previous_shortcut(self):
        path = self.repo / 'configs/hypr/.config/hypr/hyprland.lua'
        before = path.read_bytes()
        entry = next(e for e in load_shortcuts(self.repo) if e.name == 'Themes')
        calls = []
        def command(*args):
            calls.append(args)
            return 'error: invalid config' if args == ('hyprctl', 'configerrors') else 'ok'
        with patch('settings_backend.run', side_effect=command):
            with self.assertRaises(SettingsError):
                self.backend.shortcut_change(entry.binding_id, 'SUPER', 'T')
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(calls.count(('hyprctl', 'reload')), 2)


class PointerAndScreenTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name)
        (self.repo / 'settings').mkdir()
        for name in ('defaults.json', 'preferences.json'):
            shutil.copy(REPO / 'settings/defaults.json', self.repo / 'settings' / name)
        self.backend = Backend()
        self.backend.preferences = Preferences(repo=self.repo)

    def test_speed_range_changes_real_curve_and_saves(self):
        with patch('settings_backend.run', return_value='ok') as command:
            self.backend.pointer_change(speed=200, acceleration=False)
        command.assert_called_once_with('hyprctl', 'eval', 'hl.config({ ["input.accel_profile"] = "custom 1 0 4" })')
        self.assertEqual(self.backend.preferences.read()['pointer']['speed'], 200)
        with patch('settings_backend.run', return_value='ok') as command:
            self.backend.pointer_change(speed=5)
        command.assert_called_once_with('hyprctl', 'eval', 'hl.config({ ["input.accel_profile"] = "custom 1 0 0.1" })')
        for value in (0, 201):
            with self.assertRaises(SettingsError):
                self.backend.pointer_change(speed=value)

    def test_rejected_speed_does_not_save(self):
        before = self.backend.preferences.path.read_bytes()
        with patch('settings_backend.run', side_effect=SettingsError('Unsupported')):
            with self.assertRaises(SettingsError):
                self.backend.pointer_change(speed=200)
        self.assertEqual(self.backend.preferences.path.read_bytes(), before)

    def test_virtual_display_cannot_count_as_second_screen(self):
        with patch('settings_backend.run', return_value=json.dumps([{'name':'eDP-1'}, {'name':'HEADLESS-2'}])):
            self.assertEqual([m['name'] for m in self.backend.displays()['monitors']], ['eDP-1'])
        with patch.object(self.backend, 'displays', return_value={'monitors':[{'name':'eDP-1'}]}), patch('settings_backend.run') as command:
            with self.assertRaises(SettingsError):
                self.backend.display_apply('eDP-1,disable')
            command.assert_not_called()
        self.assertEqual(self.backend.display_name({'name':'eDP-1','description':'BOE 0x08D6'}), 'Built-in display')

    def test_smaller_scales_are_validated(self):
        for scale in ('0.5', '0.75'):
            self.assertEqual(self.backend.display_rule({'name':'eDP-1'}, 'preferred', scale, 'auto', 0), f'eDP-1,preferred,auto,{scale},transform,0')

    def test_desktop_has_no_charging_controls(self):
        with patch('settings_backend.run') as command:
            self.assertIsNone(self.backend.charging([]))
            command.assert_not_called()
        # A keyboard/headset battery does not make a desktop a charging laptop.
        with tempfile.TemporaryDirectory() as directory:
            peripheral = Path(directory) / 'hid-keyboard-battery'
            peripheral.mkdir()
            for name, value in {'type': 'Battery', 'scope': 'Device', 'capacity': '50', 'status': 'Discharging'}.items():
                (peripheral / name).write_text(value + '\n')
            with patch.object(self.backend, '_power_profiles_dbus', return_value=None), \
                    patch.object(Path, 'glob', return_value=[peripheral]), \
                    patch('settings_backend.run', side_effect=['balanced', 'balanced:', 's "no"']):
                status = self.backend.power()
            self.assertEqual([], status['batteries'])
            self.assertIsNone(status['charging'])


class BatteryControllerTests(unittest.TestCase):
    def test_charge_detail_and_motion_follow_the_threshold_battery(self):
        with tempfile.TemporaryDirectory() as directory:
            power = Path(directory)
            files = {
                'BAT1/charge_control_start_threshold': '40',
                'BAT1/charge_control_end_threshold': '85',
                'AC/type': 'Mains',
                'AC/online': '1',
            }
            for name, content in files.items():
                path = power / name
                path.parent.mkdir(exist_ok=True)
                path.write_text(content + '\n')
            batteries = [
                {'name': 'BAT0', 'capacity': 20, 'status': 'Charging'},
                {'name': 'BAT1', 'capacity': 47, 'status': 'Not charging'},
            ]
            backend = Backend()
            with patch.object(backend.preferences, 'read', return_value={'charging': {'smart': True, 'limit': 80}}), \
                    patch('settings_backend.run', return_value='laptop'):
                idle = backend.charging(batteries, power)
                self.assertEqual(idle['policy'], 'smart')
                self.assertEqual(idle['options'], [('smart', 'Smart charging'), ('fixed', 'Fixed limit')])
                self.assertFalse(idle['charging'])
                self.assertEqual(idle['detail'], 'Plugged in · waiting to drop below 40%')
                self.assertEqual(idle['compact_detail'], 'Plugged in · waiting')
                batteries[1]['capacity'] = 30
                self.assertEqual(backend.charging(batteries, power)['detail'], 'Plugged in · not charging')
                batteries[1]['status'] = 'Charging'
                self.assertTrue(backend.charging(batteries, power)['charging'])
                batteries[1].update(capacity=85, status='Not charging')
                self.assertEqual(backend.charging(batteries, power)['detail'], 'Plugged in · at charge limit')
                (power / 'AC/online').write_text('0\n')
                self.assertEqual(backend.charging(batteries, power)['detail'], 'Not charging')

    def test_charging_modes_remember_fixed_limit_and_roll_back_on_failed_readback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'settings').mkdir()
            state = root / 'battery-mode.state'
            backend = Backend()
            backend.preferences = Preferences(state=root, repo=root)
            data = Preferences().defaults()
            data['charging'] = {'smart': False, 'limit': 80}
            backend.preferences.save(data)
            state.write_text('manual:75:80\n')
            calls = []

            def readback(_batteries, request):
                calls.append(request)
                self.assertEqual(state.read_text().strip(), request)

            hyprctl = root / 'hyprctl'
            hyprctl.write_text("#!/bin/sh\necho '[{\"name\":\"eDP-1\"}]'\n")
            hyprctl.chmod(0o755)
            env = {'PATH': f'{root}:{os.environ["PATH"]}',
                   'DOTFILES_BATTERY_MODE_STATE_FILE': str(state),
                   'DOTFILES_POWER_SUPPLY_ROOT': str(root / 'empty-power-supply')}
            with patch.dict(os.environ, env), patch('shell_status.batteries', return_value=[]), \
                    patch.object(backend, 'charging', return_value={'supported': True, 'ready': True}):
                with patch.object(backend, '_wait_for_charge_limit', side_effect=readback):
                    backend.charging_mode_change('smart')
                    self.assertEqual(backend.preferences.read()['charging'], {'smart': True, 'limit': 80})
                    backend.charging_mode_change('fixed')
                    self.assertEqual(calls, ['manual:40:85', 'manual:75:80'])
                    for old_mode in ('fast', 'laptop', 'desk', 'emergency'):
                        with self.assertRaises(SettingsError):
                            backend.charging_mode_change(old_mode)
                saved = backend.preferences.path.read_bytes()
                with patch.object(backend, '_wait_for_charge_limit', side_effect=SettingsError('No readback')):
                    with self.assertRaisesRegex(SettingsError, 'No readback'):
                        backend.charging_mode_change('smart')
                self.assertEqual(backend.preferences.path.read_bytes(), saved)
                self.assertEqual(state.read_text(), 'manual:75:80\n')

    def test_limit_readback_waits_for_both_thresholds(self):
        backend = Backend()
        with patch.object(backend, 'charging', side_effect=[{'start': 40, 'end': 85},
                                                           {'start': 80, 'end': 85}]) as read, \
                patch('time.sleep'):
            backend._wait_for_charge_limit([], 'manual:80:85')
        self.assertEqual(read.call_count, 2)

    def test_manual_limit_flows_through_existing_controller(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scripts = root / 'scripts'
            scripts.mkdir()
            (root / 'settings').mkdir()
            (root / 'settings/preferences.json').write_text(json.dumps({'charging':{'smart':False,'limit':80}}))
            battery = root / 'battery'
            battery.mkdir()
            (battery / 'charge_control_start_threshold').write_text('75\n')
            (battery / 'charge_control_end_threshold').write_text('80\n')
            (scripts / 'device_mode.sh').write_text((REPO / 'scripts/device_mode.sh').read_text() + '\nbattery_capacity() { echo 70; }\nbattery_emergency() { return 1; }\n')
            controller = (REPO / 'scripts/battery_mode_controller.sh').read_text().replace('command -v notify-send', 'command -v nonexistent-notify-send')
            shutil.copy(REPO / 'scripts/battery_saver.py', scripts / 'battery_saver.py')
            path = scripts / 'battery_mode_controller.sh'
            path.write_text(controller)
            env = {**os.environ, 'XDG_RUNTIME_DIR':str(root), 'DOTFILES_BATTERY_MODE_ONCE':'1', 'DOTFILES_BATTERY_PATH':str(battery)}
            subprocess.run(['bash', str(path)], env=env, check=True, capture_output=True, timeout=2)
            self.assertEqual((root / 'battery-mode.state').read_text().strip(), 'manual:75:80')


class SettingsCopyAndContrastTests(unittest.TestCase):
    """User-facing copy and dimmed-row legibility guards from the beta UX sweep."""

    @classmethod
    def setUpClass(cls):
        cls.source = (REPO / 'scripts/settings_app.py').read_text(encoding='utf-8')

    def test_location_dialog_has_no_stale_dotfiles_copy(self):
        self.assertNotIn('published with the dotfiles', self.source)
        self.assertIn('not published with Kanso OS', self.source)

    def test_dimmed_rows_stay_legible(self):
        for selector, minimum in (
            ('.setting-row.dimmed-row .row-name', 0.6),
            ('.setting-row.dimmed-row .detail', 0.75),
        ):
            line = next(text for text in self.source.splitlines() if selector in text)
            opacity = float(line.rsplit('opacity:', 1)[1].split(';', 1)[0].strip().strip('}'))
            self.assertGreaterEqual(opacity, minimum, selector)

    def test_about_theme_label_reads_live_state_files(self):
        self.assertIn("_state_text('active-theme')", self.source)
        self.assertIn("_state_text('appearance-mode')", self.source)

    def test_dialog_suggested_action_overrides_default_adwaita_fill(self):
        self.assertIn('.dialog-actions button.suggested-action', self.source)
        block_start = self.source.index('button.suggested-action, .card button.suggested-action')
        block = self.source[block_start:block_start + 260]
        self.assertIn('background-image: none;', block)
        dot_src = (REPO / 'scripts/dot_style.py').read_text(encoding='utf-8')
        self.assertIn('.dialog-actions button.suggested-action', dot_src)

    def test_icon_pack_link_heals_before_icon_theme_lookup(self):
        self.assertLess(
            self.source.index('ensure_existing_pack_link()'),
            self.source.index('Gtk.IconTheme.get_for_display'),
        )
        menu_src = (REPO / 'scripts/gtk_menu.py').read_text(encoding='utf-8')
        css_block = menu_src[menu_src.index('def install_css('):]
        self.assertLess(
            css_block.index('ensure_existing_pack_link()'),
            css_block.index('Gtk.IconTheme.get_for_display'),
        )

    def test_clipboard_clear_button_stays_legible_when_enabled(self):
        clip_src = (REPO / 'scripts/clipboard_picker.py').read_text(encoding='utf-8')
        start = clip_src.index('button.clear-button {{')
        block = clip_src[start:start + 450]
        opacity_line = next(line for line in block.splitlines() if 'opacity:' in line)
        opacity = float(opacity_line.split('opacity:', 1)[1].split(';', 1)[0].strip())
        self.assertGreaterEqual(opacity, 0.7)

    def test_preferences_event_does_not_drop_pending_theme_refresh(self):
        from unittest.mock import Mock
        import settings_app

        callbacks = {}
        next_id = 0

        def fake_timeout(_ms, fn):
            nonlocal next_id
            next_id += 1
            callbacks[next_id] = fn
            return next_id

        fake_self = Mock()
        fake_self._state_refresh_timer = None
        fake_self._pending_theme_refresh = False

        with patch.object(settings_app.GLib, 'timeout_add', side_effect=fake_timeout), \
             patch.object(settings_app.GLib, 'source_remove', side_effect=lambda tid: callbacks.pop(tid, None)):
            settings_app.Settings._schedule_state_refresh(fake_self, theme_file=True)
            settings_app.Settings._schedule_state_refresh(fake_self, theme_file=False)
            self.assertEqual(len(callbacks), 1)
            next(iter(callbacks.values()))()

        fake_self.apply_style.assert_called_once()
        fake_self._auto_refresh_page.assert_called_once_with(force=True)
        self.assertFalse(fake_self._pending_theme_refresh)
