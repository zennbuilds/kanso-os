"""On-demand night-light lifecycle and backend reuse."""
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

import night_light
import desktop_session


class DesktopSessionTests(unittest.TestCase):
    def test_suspend_key_lock_is_specific_and_released_at_session_exit(self):
        from gi.repository import Gio

        reader, writer = os.pipe()
        self.addCleanup(os.close, reader)
        reply = Mock()
        reply.unpack.return_value = (0,)
        fds = Mock()
        fds.get.return_value = writer
        bus = Mock()
        bus.call_with_unix_fd_list_sync.return_value = (reply, fds)
        with patch.object(Gio, 'bus_get_sync', return_value=bus):
            with desktop_session.ignore_suspend_key():
                os.fstat(writer)
        call = bus.call_with_unix_fd_list_sync.call_args.args
        self.assertEqual(call[3], 'Inhibit')
        what, _who, _why, mode = call[4].unpack()
        self.assertEqual((what, mode), ('handle-suspend-key', 'block'))
        with self.assertRaises(OSError):
            os.fstat(writer)


class NightLightTests(unittest.TestCase):
    def setUp(self):
        vm_patch = patch.object(night_light, 'is_vm', return_value=False)
        vm_patch.start()
        self.addCleanup(vm_patch.stop)

    def toggle(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'XDG_RUNTIME_DIR': directory}):
            night_light.toggle()

    def test_identity_is_off_even_when_last_temperature_is_warm(self):
        with patch.object(night_light, 'ipc', side_effect=['3500', 'true']):
            self.assertEqual({'available': True, 'enabled': False}, night_light.status())

    def test_backend_identity_reports_the_filter_without_an_arbitrary_temperature_cutoff(self):
        with patch.object(night_light, 'ipc', side_effect=['5500', 'false']):
            self.assertEqual({'available': True, 'enabled': True}, night_light.status())

    def test_responding_external_backend_is_reused_without_starting_another(self):
        with patch.object(night_light, 'status', return_value={'available': True, 'enabled': True}), \
                patch.object(night_light, 'ipc', return_value='ok') as ipc, \
                patch.object(night_light.subprocess, 'run') as run:
            self.toggle()
            ipc.assert_called_once_with('identity')
            run.assert_not_called()

    def test_absent_backend_is_started_on_demand_before_enabling(self):
        with patch.object(night_light, 'status', side_effect=[{'available': False}, {'available': True, 'enabled': False}]), \
                patch.object(night_light.shutil, 'which', return_value='/usr/bin/hyprsunset'), \
                patch.object(night_light.subprocess, 'run') as run, \
                patch.object(night_light, 'ipc', return_value='ok') as ipc:
            self.toggle()
            self.assertEqual([c.args[0] for c in run.call_args_list], [
                ['systemctl', '--user', 'reset-failed', night_light.UNIT],
                ['systemctl', '--user', 'start', night_light.UNIT]])
            ipc.assert_called_once_with('temperature', '3500')

    def test_unloaded_unit_reset_failure_does_not_block_its_first_start(self):
        import subprocess
        results = [subprocess.CompletedProcess([], 1), subprocess.CompletedProcess([], 0)]
        with patch.object(night_light, 'status', side_effect=[{'available': False}, {'available': True, 'enabled': False}]),                 patch.object(night_light.shutil, 'which', return_value='/usr/bin/hyprsunset'),                 patch.object(night_light.subprocess, 'run', side_effect=results) as run,                 patch.object(night_light, 'ipc', return_value='ok'):
            self.toggle()
            self.assertFalse(run.call_args_list[0].kwargs['check'])
            self.assertTrue(run.call_args_list[1].kwargs['check'])

    def test_unknown_backend_state_is_not_overwritten(self):
        with patch.object(night_light, 'status', return_value={'available': True, 'enabled': None}), \
                patch.object(night_light, 'ipc') as ipc:
            with self.assertRaises(RuntimeError):
                self.toggle()
            ipc.assert_not_called()

    def test_inactive_optional_backend_does_not_autostart_on_resume(self):
        import subprocess
        with patch.object(desktop_session, 'systemctl', return_value=subprocess.CompletedProcess([], 0, stdout='inactive')) as run:
            desktop_session.recover()
            self.assertNotIn(('start', night_light.UNIT), [call.args for call in run.call_args_list])

    def test_recover_survives_unit_inspection_error(self):
        import subprocess
        calls = []
        def fake_systemctl(*args):
            calls.append(args)
            if 'show' in args and 'kanso-launcher.service' in args:
                raise subprocess.CalledProcessError(1, 'systemctl')
            return subprocess.CompletedProcess([], 0, stdout='inactive')
        with patch.object(desktop_session, 'systemctl', side_effect=fake_systemctl):
            # Should not raise exception and continue through remaining units
            desktop_session.recover()
            # Verify units after kanso-launcher were still checked
            self.assertTrue(any('kanso-power-menu.service' in call for call in calls))

    def test_absent_socket_skips_subprocess(self):
        with tempfile.TemporaryDirectory() as temp_dir, \
                patch.dict(os.environ, {'XDG_RUNTIME_DIR': temp_dir, 'HYPRLAND_INSTANCE_SIGNATURE': 'inst'}), \
                patch.object(night_light.subprocess, 'run') as run:
            self.assertIsNone(night_light.ipc('temperature'))
            run.assert_not_called()


class NightLightVmTests(unittest.TestCase):
    def test_vm_environment_disables_night_light_and_unit_skips_vm(self):
        from pathlib import Path
        import subprocess

        night_light.is_vm.cache_clear()
        self.addCleanup(night_light.is_vm.cache_clear)
        with patch.object(night_light.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)) as run:
            self.assertTrue(night_light.is_vm())
            self.assertFalse(night_light.is_supported())
            run.assert_called_once_with(
                ['systemd-detect-virt', '--vm', '--quiet'],
                capture_output=True,
                timeout=1,
                check=False,
            )
        night_light.is_vm.cache_clear()
        with patch.object(night_light.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1)):
            self.assertFalse(night_light.is_vm())
            self.assertTrue(night_light.is_supported())
        night_light.is_vm.cache_clear()

        with patch.object(night_light, 'is_vm', return_value=True), \
                patch.object(night_light, 'ipc') as ipc, \
                patch.object(night_light.subprocess, 'run') as run:
            self.assertEqual(night_light.status(), {'available': False, 'enabled': False})
            with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'XDG_RUNTIME_DIR': directory}):
                with self.assertRaisesRegex(RuntimeError, 'virtual machines'):
                    night_light.toggle()
                night_light.apply_strength()
            ipc.assert_not_called()
            run.assert_not_called()

        unit = (Path(__file__).resolve().parents[1] / 'configs/kanso/.config/systemd/user/kanso-night-light.service').read_text(encoding='utf-8')
        self.assertIn('ConditionVirtualization=!vm', unit)

class NightStrengthTests(unittest.TestCase):
    def setUp(self):
        vm_patch = patch.object(night_light, 'is_vm', return_value=False)
        vm_patch.start()
        self.addCleanup(vm_patch.stop)

    def test_temperature_mapping_and_saved_strength(self):
        for strength, kelvin in [(0, '6500'), (60, '3500'), (100, '1500')]:
            with patch('shell_preferences.read', return_value={'night_strength': strength}):
                self.assertEqual(night_light.temperature(), kelvin)

    def test_strength_change_does_not_enable_an_inactive_backend(self):
        for state in ({'available': False, 'enabled': False}, {'available': True, 'enabled': False}):
            with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'XDG_RUNTIME_DIR': directory}), patch.object(night_light, 'status', return_value=state), patch.object(night_light, 'ipc') as ipc, patch.object(night_light.subprocess, 'run') as run:
                night_light.apply_strength()
                ipc.assert_not_called(); run.assert_not_called()

    def test_active_strength_updates_and_reports_backend_rejection(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'XDG_RUNTIME_DIR': directory}), patch.object(night_light, 'status', return_value={'available': True, 'enabled': True}), patch.object(night_light, 'temperature', return_value='4500'), patch.object(night_light, 'ipc', return_value='ok') as ipc:
            night_light.apply_strength()
            ipc.assert_called_once_with('temperature', '4500')
            ipc.return_value = None
            with self.assertRaises(RuntimeError):
                night_light.apply_strength()

    def test_startup_timeout_reports_clear_error_without_shader_fallback(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.dict(os.environ, {'XDG_RUNTIME_DIR': directory}), \
                patch.object(night_light, 'status', return_value={'available': False, 'enabled': False}), \
                patch.object(night_light.shutil, 'which', return_value='/usr/bin/hyprsunset'), \
                patch.object(night_light.subprocess, 'run') as run, \
                patch.object(night_light.time, 'monotonic', side_effect=[0.0, 0.1, 4.0]), \
                patch.object(night_light.time, 'sleep'):
            with self.assertRaisesRegex(RuntimeError, 'kanso-night-light.service'):
                night_light.toggle()
            self.assertEqual([c.args[0] for c in run.call_args_list], [
                ['systemctl', '--user', 'reset-failed', night_light.UNIT],
                ['systemctl', '--user', 'start', night_light.UNIT],
            ])
