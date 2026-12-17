"""Charge identity and rollback with private sysfs/TLP/systemd fixtures."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from settings_backend import Backend

ROOT = Path(__file__).resolve().parents[1]


class ChargeControllerTests(unittest.TestCase):
    def test_bat1_setup_writer_and_rollback_use_the_same_battery(self):
        for name in ('BAT0', 'BAT1'):
            with self.subTest(battery=name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                supplies = root/'sys/class/power_supply'
                battery = supplies/name; battery.mkdir(parents=True)
                for key, value in {'type':'Battery', 'scope':'System', 'capacity':'80', 'status':'Charging',
                                   'charge_control_start_threshold':'30', 'charge_control_end_threshold':'90'}.items():
                    (battery/key).write_text(value+'\n')
                # An unsupported first battery must not mask a capable BAT1.
                if name == 'BAT1':
                    (supplies/'BAT0').mkdir(); (supplies/'BAT0/type').write_text('Battery\n')
                (root/'etc/systemd/system').mkdir(parents=True)
                config = root/'etc/tlp.conf'; config.write_text('# original\n')
                scripts = root/'scripts'; scripts.mkdir()
                tools = root/'bin'; tools.mkdir()
                tlp = tools/'tlp'
                tlp.write_text('#!/bin/bash\nset -e\nprintf "%s\\n" "$*" >> "$TEST_TLP_LOG"\npath="$TEST_SUPPLIES/$4"\nprintf "%s\\n" "$2" > "$path/charge_control_start_threshold"\nprintf "%s\\n" "$3" > "$path/charge_control_end_threshold"\nif [[ ${TEST_FAIL_APPLY:-} == yes && "$2" == 40 && "$3" == 85 ]]; then exit 1; fi\n')
                manager = tools/'systemctl'; manager.write_text('#!/bin/bash\n[[ "$1" != is-enabled ]]\n')
                identity = tools/'id'; identity.write_text('#!/bin/sh\necho 1000\n')
                for tool in tools.iterdir(): tool.chmod(0o755)
                replacements = {'/sys/':str(root/'sys')+'/', '/etc/':str(root/'etc')+'/',
                                '/var/lib/':str(root/'var/lib')+'/', '/usr/lib/kanso/libexec':str(root/'libexec'),
                                '/usr/bin/tlp':str(tlp), '/usr/bin/systemctl':str(manager),
                                '(( EUID == 0 ))':'true', '(( EUID != 0 ))':'false'}
                for script in ('battery_mode_root.sh', 'battery_mode_setup.sh'):
                    source = (ROOT/'scripts/system'/script).read_text()
                    for old, new in replacements.items(): source = source.replace(old, new)
                    if script == 'battery_mode_root.sh': source = source.replace('sleep "$INTERVAL"', 'break')
                    target = scripts/script; target.write_text(source); target.chmod(0o755)
                env = {**os.environ, 'PATH':str(tools)+':'+os.environ['PATH'], 'SUDO_USER':'tester',
                       'TEST_TLP_LOG':str(root/'tlp.log'), 'TEST_SUPPLIES':str(supplies)}
                def setup(action):
                    result = subprocess.run(['bash', str(scripts/'battery_mode_setup.sh'), action], env=env, capture_output=True, text=True, timeout=10)
                    self.assertEqual(result.returncode, 0, result.stderr)
                failed = subprocess.run(['bash', str(scripts/'battery_mode_setup.sh'), 'apply'],
                                        env={**env, 'TEST_FAIL_APPLY':'yes'}, capture_output=True, text=True, timeout=10)
                self.assertNotEqual(failed.returncode, 0)
                self.assertEqual(config.read_text(), '# original\n')
                self.assertEqual((battery/'charge_control_end_threshold').read_text().strip(), '90')
                setup('apply')
                self.assertEqual((battery/'charge_control_end_threshold').read_text().strip(), '85')
                self.assertIn('START_CHARGE_THRESH_'+name+'=40', config.read_text())
                state = root/'state'; state.write_text('manual:45:50\n')
                subprocess.run(['bash', str(root/'libexec/battery-mode-root'), '--state-file', str(state)], env=env, check=True, capture_output=True, timeout=10)
                self.assertEqual((battery/'charge_control_end_threshold').read_text().strip(), '50')
                with patch('settings_backend.Path') as path, patch('settings_backend.run', return_value='active'):
                    path.side_effect = lambda value: supplies if value == '/sys/class/power_supply' else root/'libexec/battery-mode-root' if value == '/usr/lib/kanso/libexec/battery-mode-root' else Path(value)
                    status = Backend().charging([{'name':n.name} for n in reversed(list(supplies.iterdir()))])
                self.assertEqual(status['battery'], name)
                self.assertEqual(status['end'], 50)
                self.assertTrue(status['ready'])
                setup('rollback')
                self.assertEqual(config.read_text(), '# original\n')
                self.assertEqual((battery/'charge_control_start_threshold').read_text().strip(), '30')
                self.assertEqual((battery/'charge_control_end_threshold').read_text().strip(), '90')
                self.assertTrue(all(line.endswith(' '+name) for line in (root/'tlp.log').read_text().splitlines()))

    def test_rollback_restores_batc_thresholds_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            supplies = root/'sys/class/power_supply'
            battery = supplies/'BATC'; battery.mkdir(parents=True)
            for key, value in {'type':'Battery','scope':'System','capacity':'80','status':'Charging',
                               'charge_control_start_threshold':'85','charge_control_end_threshold':'85'}.items():
                (battery/key).write_text(value+'\n')
            (root/'etc/systemd/system').mkdir(parents=True)
            (root/'etc/tlp.conf').write_text('# applied\n')
            scripts = root/'scripts'; scripts.mkdir()
            tools = root/'bin'; tools.mkdir()
            tlp = tools/'tlp'
            tlp.write_text('#!/bin/bash\nprintf "%s\\n" "$*" >> "$TEST_TLP_LOG"\npath="$TEST_SUPPLIES/$4"\nprintf "%s\\n" "$2" > "$path/charge_control_start_threshold"\nprintf "%s\\n" "$3" > "$path/charge_control_end_threshold"\n')
            manager = tools/'systemctl'; manager.write_text('#!/bin/bash\n[[ "$1" != is-enabled ]]\n')
            identity = tools/'id'; identity.write_text('#!/bin/sh\necho 1000\n')
            for tool in tools.iterdir(): tool.chmod(0o755)
            replacements = {'/sys/':str(root/'sys')+'/', '/etc/':str(root/'etc')+'/',
                            '/var/lib/':str(root/'var/lib')+'/', '/usr/lib/kanso/libexec':str(root/'libexec'),
                            '/usr/bin/tlp':str(tlp), '/usr/bin/systemctl':str(manager),
                            '(( EUID == 0 ))':'true', '(( EUID != 0 ))':'false'}
            source = (ROOT/'scripts/system/battery_mode_setup.sh').read_text()
            for old, new in replacements.items(): source = source.replace(old, new)
            target = scripts/'battery_mode_setup.sh'; target.write_text(source); target.chmod(0o755)
            backup = root/'var/lib/kanso/battery-mode'; backup.mkdir(parents=True)
            (backup/'thresholds-BATC').write_text('30 90\n')
            env = {**os.environ, 'PATH':str(tools)+':'+os.environ['PATH'], 'SUDO_USER':'tester',
                   'TEST_TLP_LOG':str(root/'tlp.log'), 'TEST_SUPPLIES':str(supplies)}
            result = subprocess.run(['bash', str(target), 'rollback'], env=env, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((battery/'charge_control_start_threshold').read_text().strip(), '30')
            self.assertEqual((battery/'charge_control_end_threshold').read_text().strip(), '90')
            # Real TLP only accepts numeric BAT[0-9]+; non-numeric BATC restores directly via sysfs.
            self.assertFalse((root/'tlp.log').exists())

    def test_old_helper_does_not_report_bat1_ready(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); battery = root/'BAT1'; battery.mkdir()
            for key in ('charge_control_start_threshold', 'charge_control_end_threshold'):
                (battery/key).write_text('40\n')
            helper = root/'old-helper'; helper.write_text('manual:* BAT0\n')
            with patch('settings_backend.Path') as path, patch('settings_backend.run', return_value='active'):
                path.side_effect = lambda value: root if value == '/sys/class/power_supply' else helper if value == '/usr/lib/kanso/libexec/battery-mode-root' else Path(value)
                status = Backend().charging([{'name':'BAT1'}])
            self.assertTrue(status['supported'])
            self.assertFalse(status['ready'])
