import importlib.util
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('hibernate_debug', Path(__file__).resolve().parents[1] / 'scripts/hibernate_debug.py')
debug = importlib.util.module_from_spec(spec)
spec.loader.exec_module(debug)


class FakeProcess:
    def __init__(self, exit_code=0):
        self.stdout = io.BytesIO()
        self.returncode = exit_code

    def poll(self):
        return self.returncode

    def terminate(self):
        pass

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        pass


class FakeSelector:
    def register(self, *args):
        pass

    def select(self, timeout=None):
        return []

    def close(self):
        pass


class HibernateDebugTests(unittest.TestCase):
    def fixture(self, root):
        directory = root / 'logs'
        directory.mkdir()
        settings = root / 'pm_debug'
        settings.write_text('0\n')
        sysrq = root / 'sysrq'
        sysrq.write_text('16\n')
        kernel = root / 'kmsg'
        kernel.write_text('kernel buffer\n')
        return directory, settings, sysrq, kernel

    def run_worker(self, root, request_exit=0, reload_failure=False):
        directory, settings, sysrq, kernel = self.fixture(root)
        sleep_override = root / 'sleep' / 'debug.conf'
        service_override = root / 'service' / 'debug.conf'
        def fake_run(argv, **kwargs):
            if reload_failure and argv == ['systemctl', 'daemon-reload']:
                raise subprocess.CalledProcessError(1, argv)
            return subprocess.CompletedProcess(argv, 0)
        def fake_popen(argv, **kwargs):
            return FakeProcess(request_exit if argv == ['systemctl', 'hibernate'] else 0)
        with (patch.object(debug, 'require_root'), patch.object(debug, 'snapshot'),
              patch.object(debug, 'task_snapshot'), patch.object(debug, 'report'),
              patch.object(debug, 'SLEEP_OVERRIDE', sleep_override),
              patch.object(debug, 'SERVICE_OVERRIDE', service_override),
              patch.object(debug, 'DEBUG_SETTINGS', {str(settings): '1'}),
              patch.object(debug, 'SYSRQ_PATH', sysrq),
              patch.object(debug, 'LOCK_PATH', str(root / 'lock')),
              patch.object(debug, 'KMSG_PATH', str(kernel)),
              patch.object(debug.selectors, 'DefaultSelector', FakeSelector),
              patch.object(debug.signal, 'signal'), patch.object(debug.time, 'sleep'),
              patch.object(debug.time, 'monotonic', side_effect=[0, 0, 11]),
              patch.object(debug.subprocess, 'run', side_effect=fake_run),
              patch.object(debug.subprocess, 'Popen', side_effect=fake_popen),
              patch.object(debug, 'command', return_value=b'ActiveState=inactive\nSubState=dead\nResult=success\n')):
            if request_exit or reload_failure:
                with self.assertRaises((RuntimeError, subprocess.CalledProcessError)):
                    debug.worker(directory)
            else:
                debug.worker(directory)
        self.assertEqual(settings.read_text(), '0\n')
        self.assertEqual(sysrq.read_text(), '16\n')
        self.assertFalse(sleep_override.exists())
        self.assertFalse(service_override.exists())
        return directory

    def test_success_restores_temporary_settings(self):
        with tempfile.TemporaryDirectory() as temporary:
            logs = self.run_worker(Path(temporary))
            self.assertIn('Hibernate service finished', (logs / 'events.log').read_text())

    def test_failed_hibernate_restores_settings(self):
        with tempfile.TemporaryDirectory() as temporary:
            logs = self.run_worker(Path(temporary), request_exit=1)
            self.assertIn('request failed', (logs / 'events.log').read_text())

    def test_failed_setup_restores_partial_changes(self):
        with tempfile.TemporaryDirectory() as temporary:
            self.run_worker(Path(temporary), reload_failure=True)

    def test_report_uses_recorded_boot_instead_of_previous_boot(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            (directory / 'metadata.json').write_text(json.dumps({'boot_id': '24c14991-9e62-47a3-82a8-370bb3b8280b', 'started_utc': '2026-10-02T12:00:00+00:00'}))
            with patch.object(debug, 'capture') as capture, patch.object(debug, 'power_state', return_value='state'), patch('builtins.print'):
                debug.report(directory)
            journal = capture.call_args_list[0].args[2]
            self.assertEqual(journal[2], '24c149919e6247a382a8370bb3b8280b')
            self.assertIn('2026-10-02T12:00:00+00:00', journal)

    def test_snapshot_does_not_hide_latest_hibernate_attempt(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name, kind in [('01-attempt', 'hibernate'), ('02-snapshot', 'snapshot')]:
                directory = root / name
                directory.mkdir()
                (directory / 'metadata.json').write_text(json.dumps({'kind': kind}))
            with patch.object(debug, 'BASE', root):
                self.assertEqual(debug.latest(), root / '01-attempt')

    def test_launcher_is_a_system_service_and_does_not_hibernate_in_user_slice(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with (patch.object(debug, 'require_root'), patch.object(debug, 'BASE', root),
                  patch.object(debug.subprocess, 'run') as run, patch('builtins.print'),
                  patch.object(debug.sys, 'argv', ['hibernate_debug.py', 'hibernate'])):
                debug.main()
            argv = run.call_args.args[0]
            self.assertEqual(argv[0], 'systemd-run')
            self.assertIn('--property=Slice=system.slice', argv)
            self.assertIn('--setenv=KANSO_HIBERNATE_DEBUG_OWNER=' + str(debug.owner()[0]), argv)
            self.assertIn('worker', argv)


if __name__ == '__main__':
    unittest.main()
