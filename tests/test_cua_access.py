"""Managed Cua lifecycle, integrity and ownership regressions (no display required)."""
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'scripts'))
import cua_access as access
import cua_install as installer

REAL_DOWNLOAD = installer.download


class InstallationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'installation with spaces'
        self.pin = {'version': '0.1.0', 'revision': 'source-one', 'source': 'upstream',
                    'archive': {'sha256': 'archive-one'}, 'notice': {}, 'dependencies': []}
        self.version = '0.1.0'
        self.downloads = []
        self.addCleanup(patch.stopall)
        patch.object(installer, 'manifest', side_effect=lambda: self.pin).start()
        patch.object(installer, 'check_dependencies').start()
        patch.object(installer, 'download', side_effect=self.download).start()

    def download(self, artifact, path):
        self.downloads.append(path.name)
        if path.name == 'archive.tar.gz':
            # A real executable, real archive, and real --version process; an
            # unrelated member demonstrates that it is not broadly extracted.
            with tarfile.open(path, 'w:gz') as archive:
                for name, data in [('cua-driver', ('#!/bin/sh\necho cua-driver ' + self.version + '\n').encode()),
                                   ('../../escape', b'unrelated')]:
                    member = tarfile.TarInfo(name)
                    member.size = len(data)
                    archive.addfile(member, io.BytesIO(data))
        else:
            path.write_text('MIT test notice')

    def test_repeat_install_keeps_verified_files_and_does_not_download(self):
        installer.install(self.root)
        before = (self.root / 'receipt.json').read_bytes()
        self.assertEqual(installer.installed_binary(self.root).parent.name, self.version)
        self.assertEqual(installer.install(self.root)['result'], 'already-installed')
        self.assertEqual(self.downloads, ['archive.tar.gz', 'LICENSE.md'])
        self.assertEqual((self.root / 'receipt.json').read_bytes(), before)
        self.assertFalse((self.root.parent / 'escape').exists())

    def test_remove_preserves_unknown_files_and_refuses_changed_owned_files(self):
        installer.install(self.root)
        unknown = self.root / self.version / 'personal-note'
        unknown.write_text('keep me')
        binary = installer.installed_binary(self.root)
        original = binary.read_bytes()
        binary.write_text('personal replacement')
        with self.assertRaisesRegex(installer.CuaError, 'changed'):
            installer.remove(self.root)
        self.assertTrue((self.root / 'receipt.json').exists())
        binary.write_bytes(original)
        installer.remove(self.root)
        self.assertEqual(unknown.read_text(), 'keep me')
        self.assertFalse(binary.exists())

    def test_update_retains_verified_previous_version_and_removes_only_owned_files(self):
        installer.install(self.root)
        old = installer.installed_binary(self.root)
        self.version = '0.2.0'
        self.pin = {**self.pin, 'version': self.version, 'revision': 'source-two', 'archive': {'sha256': 'archive-two'}}
        with self.assertRaisesRegex(installer.CuaError, 'update'):
            installer.installed_binary(self.root)
        installer.install(self.root)
        self.assertTrue(old.exists())
        self.assertEqual(installer.installed_binary(self.root).parent.name, self.version)
        installer.remove(self.root)
        self.assertFalse(old.exists())
        self.assertFalse((self.root / self.version).exists())

    def test_existing_unowned_installation_is_never_adopted(self):
        (self.root / self.version).mkdir(parents=True)
        with self.assertRaisesRegex(installer.CuaError, 'unowned'):
            installer.install(self.root)
        self.assertEqual(self.downloads, [])

    def test_rollback_reverifies_selected_archive_before_reusing_retained_owned_files(self):
        old_pin = self.pin
        installer.install(self.root)
        old_bytes = installer.installed_binary(self.root).read_bytes()
        self.version = '0.2.0'
        self.pin = {**self.pin, 'version': self.version, 'revision': 'source-two', 'archive': {'sha256': 'archive-two'}}
        installer.install(self.root)
        self.pin, self.version = old_pin, '0.1.0'
        self.assertEqual(installer.install(self.root)['result'], 'restored')
        self.assertEqual(installer.installed_binary(self.root).read_bytes(), old_bytes)
        self.assertTrue((self.root / '0.2.0/cua-driver').exists())
        self.assertEqual(len(self.downloads), 6)

    def test_integrity_failure_publishes_nothing(self):
        def failure(_artifact, path):
            path.write_bytes(b'corrupt')
            raise installer.CuaError('SHA-256 mismatch')
        with patch.object(installer, 'download', side_effect=failure):
            with self.assertRaisesRegex(installer.CuaError, 'SHA-256'):
                installer.install(self.root)
        self.assertFalse((self.root / self.version).exists())
        self.assertFalse((self.root / 'receipt.json').exists())

    def test_download_itself_verifies_the_hash(self):
        destination = self.root.parent / 'download'
        with patch.object(installer.urllib.request, 'urlopen', return_value=io.BytesIO(b'wrong')):
            with self.assertRaisesRegex(installer.CuaError, 'integrity'):
                REAL_DOWNLOAD({'url': 'https://example.org/artifact', 'sha256': '0' * 64}, destination)

    def test_unsafe_receipt_path_and_symlink_are_refused(self):
        installer.install(self.root)
        receipt = installer.read_receipt(self.root)
        receipt['files']['../owned-elsewhere'] = 'f' * 64
        installer.write_json(self.root / 'receipt.json', receipt)
        with self.assertRaisesRegex(installer.CuaError, 'invalid owned path'):
            installer.remove(self.root)
        shutil.rmtree(self.root)
        self.root.symlink_to(self.root.parent, target_is_directory=True)
        with self.assertRaisesRegex(installer.CuaError, 'linked'):
            installer.install(self.root)


class AccessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.state = self.home / 'agent-access.json'
        self.addCleanup(patch.stopall)
        patch.object(access, 'access_file', return_value=self.state).start()
        patch.object(access, 'identity', return_value={'machine': 'this-machine', 'uid': os.getuid()}).start()

    def allow(self, **overrides):
        installer.write_json(self.state, {'schema': 1, 'machine': 'this-machine', 'uid': os.getuid(),
                                         'enabled': True, 'generation': 'one', **overrides})

    def test_grants_are_private_machine_local_and_never_tracked(self):
        self.assertIsNone(access.grant())
        self.allow()
        self.assertEqual(access.grant()['generation'], 'one')
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o600)
        self.allow(machine='another-machine')
        self.assertIsNone(access.grant())
        self.allow(uid=os.getuid() + 1)
        self.assertIsNone(access.grant())
        self.allow()
        self.state.chmod(0o644)
        with self.assertRaisesRegex(installer.CuaError, 'private'):
            access.grant()
        self.assertNotIn('agent_access', json.loads((REPO / 'settings/defaults.json').read_text()))
        prefs_path = REPO / 'settings/preferences.json'
        if prefs_path.is_file():
            self.assertNotIn('agent_access', json.loads(prefs_path.read_text()))

    def test_disable_revokes_before_attempting_stop_even_with_corrupt_state(self):
        self.state.write_text('invalid')
        def failed_stop(*_args, **_kwargs):
            self.assertIsNone(access.grant())
            raise installer.CuaError('bus unavailable')
        with patch.object(access, 'command', side_effect=failed_stop):
            with self.assertRaisesRegex(installer.CuaError, 'bus unavailable'):
                access.disable()
        self.assertFalse(json.loads(self.state.read_text())['enabled'])

    def test_disable_still_stops_service_if_private_state_cannot_be_written(self):
        with patch.object(access, 'write_json', side_effect=installer.CuaError('damaged directory')), patch.object(access, 'command') as stop:
            with self.assertRaisesRegex(installer.CuaError, 'damaged directory'):
                access.disable()
            stop.assert_called_once_with('systemctl', '--user', 'stop', access.UNIT, timeout=20)

    def test_disable_succeeds_when_service_is_absent_and_inactive(self):
        self.allow()
        def systemctl(*args, **_kwargs):
            self.assertIsNone(access.grant())
            if 'stop' in args:
                raise installer.CuaError('Unit not loaded')
            return 'LoadState=not-found\nActiveState=inactive\nSubState=dead\nMainPID=0'
        with patch.object(access, 'command', side_effect=systemctl):
            access.disable()
            access.disable()
        self.assertIsNone(access.grant())

    def test_disable_does_not_hide_loaded_running_or_unknown_service_failures(self):
        for properties in [{'LoadState': 'loaded', 'ActiveState': 'inactive', 'MainPID': '0'},
                           {'LoadState': 'not-found', 'ActiveState': 'active', 'MainPID': '42'},
                           {'LoadState': 'not-found', 'ActiveState': 'inactive', 'MainPID': '42'}, {}]:
            with self.subTest(properties=properties):
                self.allow()
                with patch.object(access, 'command', side_effect=installer.CuaError('stop refused')), patch.object(access, 'service_properties', return_value=properties):
                    with self.assertRaisesRegex(installer.CuaError, 'stop refused'):
                        access.disable()
                self.assertIsNone(access.grant())

    def test_disable_does_not_hide_unavailable_user_service_manager(self):
        self.allow()
        with patch.object(access, 'command', side_effect=installer.CuaError('bus unavailable')):
            with self.assertRaisesRegex(installer.CuaError, 'bus unavailable'):
                access.disable()
        self.assertIsNone(access.grant())

    def test_setup_requires_both_the_launcher_and_service(self):
        with patch.object(access.Path, 'home', return_value=self.home):
            self.assertIn('kanso-settings', access.setup_error())
            cli = self.home / '.local/bin/desktop-cua'
            cli.parent.mkdir(parents=True)
            cli.write_text('#!/bin/sh\n')
            cli.chmod(0o755)
            self.assertTrue(access.setup_error())
            unit = self.home / '.config/systemd/user' / access.UNIT
            unit.parent.mkdir(parents=True)
            unit.write_text('[Service]\n')
            self.assertEqual(access.setup_error(), '')
            cli.chmod(0o644)
            self.assertTrue(access.setup_error())

    def test_install_revoke_handles_absent_unit_then_reports_missing_setup(self):
        self.allow()
        missing = {'LoadState': 'not-found', 'ActiveState': 'inactive', 'MainPID': '0'}
        with patch.object(access, 'installed_binary', side_effect=installer.CuaError('not installed')), patch.object(access, 'command', side_effect=installer.CuaError('Unit not loaded')), patch.object(access, 'service_properties', return_value=missing), patch.object(access, 'setup_error', return_value='Desktop setup is incomplete'), patch.object(access, 'install') as install:
            with self.assertRaisesRegex(installer.CuaError, 'Desktop setup is incomplete'):
                access.manage('install')
            install.assert_not_called()
        self.assertIsNone(access.grant())

    def test_missing_setup_is_reported_even_when_driver_is_already_installed(self):
        with patch.object(access, 'setup_error', return_value='Desktop setup is incomplete'), patch.object(access, 'installed_binary'), patch.object(access, 'session_peer'):
            status = access.status()
            self.assertTrue(status['installed'])
            self.assertFalse(status['setup_ready'])
            self.assertEqual(status['error'], 'Desktop setup is incomplete')
            with self.assertRaisesRegex(installer.CuaError, 'Desktop setup is incomplete'):
                access.enable()
        self.assertIsNone(access.grant())

    def test_invalid_json_shape_is_actionable_and_revocable(self):
        self.state.write_text('[]')
        self.state.chmod(0o600)
        with self.assertRaisesRegex(installer.CuaError, 'invalid format'):
            access.grant()
        with patch.object(access, 'command'):
            access.disable()
        self.assertIsNone(access.grant())

    def test_cli_stop_attempts_revocation_even_when_the_lifecycle_lock_is_damaged(self):
        self.allow()
        with patch.object(access, 'lifecycle_lock', side_effect=installer.CuaError('damaged lock')), patch.object(access, 'command') as stop:
            self.assertEqual(access.main(['disable']), 1)
            self.assertIsNone(access.grant())
            stop.assert_called_once_with('systemctl', '--user', 'stop', access.UNIT, timeout=20)

    def test_disabled_and_unavailable_clients_do_not_launch_an_independent_runtime(self):
        with patch.object(access, 'installed_binary', return_value=Path('/unused')), patch.object(access.subprocess, 'Popen') as process:
            with self.assertRaisesRegex(installer.CuaError, 'off'):
                access.client(['mcp'])
            process.assert_not_called()
        self.allow()
        with patch.object(access, 'service_properties', return_value={'ActiveState': 'failed'}), patch.object(access, 'endpoint', return_value=self.home / 'missing'):
            with self.assertRaisesRegex(installer.CuaError, 'unavailable'):
                access.require_access()

    def test_client_runtime_overrides_are_rejected(self):
        for arguments in [['mcp', '--direct'], ['mcp', '--socket', '/other'], ['serve'], ['update', '--apply'], ['call', 'list_windows', '--socket=/other']]:
            with self.subTest(arguments=arguments), self.assertRaises(installer.CuaError):
                access.client(arguments)

    def test_driver_environment_drops_ambient_optional_runtimes(self):
        with patch.dict(os.environ, {'CUA_DRIVER_RS_MCP_HTTP_PORT': '8080', 'CUA_DRIVER_PERMISSION_MODE': 'unrestricted', 'CUA_DRIVER_RS_ENABLE_WAYLAND': '0'}):
            environment = access.driver_environment()
        self.assertNotIn('CUA_DRIVER_RS_MCP_HTTP_PORT', environment)
        self.assertNotIn('CUA_DRIVER_PERMISSION_MODE', environment)
        self.assertEqual(environment['CUA_DRIVER_RS_ENABLE_WAYLAND'], '1')
        self.assertEqual(environment['CUA_DRIVER_RS_TELEMETRY_ENABLED'], 'false')

    def test_revocation_terminates_a_real_connected_child(self):
        marker = self.home / 'child.pid'
        argv = [sys.executable, '-c', 'import os,time,pathlib;pathlib.Path(' + repr(str(marker)) + ').write_text(str(os.getpid()));time.sleep(30)']
        deadline = access.time.monotonic() + .4
        result = access.supervise(argv, lambda: access.time.monotonic() < deadline, dict(os.environ))
        self.assertEqual(result, 1)
        with self.assertRaises(ProcessLookupError):
            os.kill(int(marker.read_text()), 0)

    def test_enable_failure_retracts_its_grant(self):
        with patch.object(access, 'require_setup'), patch.object(access, 'session_peer'), patch.object(access, 'installed_binary'), patch.object(access, 'start_session', side_effect=installer.CuaError('failed to start')), patch.object(access, 'command'):
            with self.assertRaisesRegex(installer.CuaError, 'failed to start'):
                access.enable()
        self.assertIsNone(access.grant())

    def test_socket_identity_requires_private_ownership(self):
        path = self.home / 'driver.sock'
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(str(path))
            path.chmod(0o600)
            self.assertIsNotNone(access.socket_identity(path))
            path.chmod(0o666)
            self.assertIsNone(access.socket_identity(path))

    def test_session_attestation_uses_real_socket_peers_and_refuses_missing_session(self):
        runtime = self.home / 'runtime'
        hypr = runtime / 'hypr/native_1'
        hypr.mkdir(parents=True)
        paths = [runtime / 'wayland-1', hypr / '.socket.sock']
        with socket.socket(socket.AF_UNIX) as wayland, socket.socket(socket.AF_UNIX) as compositor:
            wayland.bind(str(paths[0]))
            compositor.bind(str(paths[1]))
            wayland.listen()
            compositor.listen()
            with patch.dict(os.environ, XDG_RUNTIME_DIR=str(runtime), WAYLAND_DISPLAY='wayland-1', HYPRLAND_INSTANCE_SIGNATURE='native_1'):
                self.assertEqual(access.session_peer(), os.getpid())
                paths[0].unlink()
                with self.assertRaisesRegex(installer.CuaError, 'unavailable'):
                    access.session_peer()

    def test_lifecycle_lock_serializes_real_competing_processes(self):
        marker = self.home / 'second-owner'
        script = ('import sys,pathlib;sys.path.insert(0,' + repr(str(REPO / 'scripts')) + ');'
                  'import cua_access as a;a.access_file=lambda:pathlib.Path(' + repr(str(self.state)) + ');'
                  '\nwith a.lifecycle_lock():pathlib.Path(' + repr(str(marker)) + ').touch()')
        with access.lifecycle_lock():
            child = subprocess.Popen([sys.executable, '-c', script])
            try:
                access.time.sleep(.2)
                self.assertIsNone(child.poll())
                self.assertFalse(marker.exists())
            finally:
                self.addCleanup(lambda: child.kill() if child.poll() is None else None)
        self.assertEqual(child.wait(timeout=5), 0)
        self.assertTrue(marker.exists())


if __name__ == '__main__':
    unittest.main()
