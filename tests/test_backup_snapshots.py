"""Regression coverage for explicit encrypted backup and recoverable pauses."""
import fcntl
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import backup_atomic
import backup_snapshots as backup


class BackupSnapshotTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / 'source'
        self.source.mkdir()
        self.prefs = {'remote_name': 'test', 'folder_name': 'Laptop',
                      'folders': [{'name': 'Files', 'id': 'custom_files', 'path': str(self.source)}]}
        paths = patch.dict(os.environ, {'HOME': str(self.root), 'XDG_STATE_HOME': str(self.root / 'state'),
                                        'XDG_CONFIG_HOME': str(self.root / 'config')})
        paths.start()
        self.addCleanup(paths.stop)

    def test_password_setup_only_saves_a_private_local_file(self):
        with patch.object(backup, 'environment') as environment:
            backup.set_password(self.prefs, 'sample backup passphrase')
        environment.assert_not_called()
        self.assertEqual(backup.password_file(self.prefs).stat().st_mode & 0o777, 0o600)
        self.assertTrue(backup.status(self.prefs)['ready'])
        self.assertFalse(backup.status(self.prefs)['active'])
        self.assertFalse(backup.status({**self.prefs, 'folder_name': 'Other'})['ready'])

    def test_dead_worker_is_interrupted_and_requires_a_manual_resume(self):
        directory = backup.private_state()
        backup.write_private(directory / 'job.json', json.dumps({'status': 'running', 'id': 'old',
                             'repository': backup.repository(self.prefs), 'bytes_done': 4096}))
        status = backup.status(self.prefs)
        self.assertEqual(status['status'], 'interrupted')
        self.assertEqual(status['bytes_done'], 4096)
        self.assertFalse(status['active'])
        backup.pause(self.prefs)
        self.assertFalse((directory / 'pause.json').exists())

    def test_home_completion_does_not_count_as_system_completion(self):
        prefs = {**self.prefs, 'full_scope': 'home'}
        backup.set_password(prefs, 'sample backup passphrase')
        record = {'status': 'complete', 'repository': backup.repository(prefs), 'bytes_done': 4096}
        for scope in ({}, {'scope': 'home'}):
            backup.write_private(backup.private_state() / 'job.json', json.dumps({**record, **scope}))
            self.assertEqual(backup.status(prefs)['status'], 'complete')
            system = backup.status({**prefs, 'full_scope': 'system'})
            self.assertEqual(system['status'], 'idle')
            self.assertTrue(system['ready'])
            self.assertNotIn('bytes_done', system)

    def test_import_adopts_an_existing_backup_in_the_paused_state(self):
        directory = backup.cloud.get_state_dir().with_name('kanso-drive-backup')
        directory.mkdir(parents=True, mode=0o700)
        backup.write_private(directory / 'connection.json', json.dumps({
            'remote_name': 'test-drive', 'folder_name': 'Laptop',
        }))
        backup.write_private(directory / 'rclone.conf', 'test-only configuration')
        backup.write_private(directory / 'restic-password', 'sample backup passphrase\n')
        with patch.object(backup.cloud, 'import_drive_connection') as imported,              patch.object(backup, 'snapshots', return_value=[{'time': '2026-11-22T10:00:00Z'}]) as opened:
            prefs = backup.attach_drive_setup()
        imported.assert_called_once_with(directory / 'rclone.conf', 'test-drive')
        opened.assert_called_once()
        self.assertTrue(prefs['configured'])
        self.assertEqual(prefs['folders'][0]['path'], str(self.root))
        state = backup.status(prefs)
        self.assertEqual(state['status'], 'paused')
        self.assertTrue(state['ready'])
        self.assertFalse(state['active'])
        (directory / 'restic-password').chmod(0o644)
        self.assertEqual(backup.previous_drive_setup(), {})

    def test_named_parent_has_browsable_and_encrypted_destinations(self):
        prefs = {**self.prefs, 'snapshot_directory': 'Full backup', 'full_scope': 'home'}
        self.assertEqual(backup.repository(prefs), 'rclone:test:Laptop/Full backup')
        self.assertEqual(backup_atomic.destination(prefs), 'test:Laptop/Atomic backups')
        args = backup.backup_arguments(prefs)
        self.assertEqual(args[args.index('--') + 1:], [str(self.root)])
        self.assertIn('kanso-home', args)
        self.assertEqual(args[args.index('--group-by') + 1], 'host')
        self.assertNotIn('.cache', args)
        self.assertIn(str(backup.cloud.get_state_dir()), args)

    def test_atomic_selection_refuses_destination_name_collisions(self):
        first = self.source / 'Notes.txt'
        second = self.root / 'notes.txt'
        first.touch()
        second.touch()
        self.assertEqual(backup_atomic.sources({**self.prefs, 'atomic_paths': [str(first)]}), [first])
        with self.assertRaisesRegex(backup.BackupError, 'different names'):
            backup_atomic.sources({**self.prefs, 'atomic_paths': [str(first), str(second)]})

    def test_atomic_sync_skips_completed_items_and_detects_nested_edits(self):
        first = self.root / 'Notes.txt'
        first.write_text('notes')
        nested = self.source / 'Video.txt'
        nested.write_text('first version')
        prefs = {**self.prefs, 'atomic_paths': [str(first), str(self.source)]}
        self.assertFalse(backup_atomic.synced(prefs))
        with patch.object(backup_atomic.cloud, 'ensure_rclone_config_encrypted'), \
                patch.object(backup_atomic.cloud, 'get_password_command', return_value='test-only'), \
                patch.object(backup_atomic.cloud, 'monitor_transfer', return_value=0) as copy:
            backup_atomic.run(prefs)
            self.assertTrue(backup_atomic.synced(prefs))
            self.assertEqual(copy.call_count, 2)
            backup_atomic.run(prefs)
            self.assertEqual(copy.call_count, 2)
            nested.write_text('second version')
            self.assertFalse(backup_atomic.synced(prefs))
            backup_atomic.run(prefs)
            self.assertTrue(backup_atomic.synced(prefs))
            self.assertEqual(copy.call_count, 3)
            self.assertEqual(copy.call_args.args[0][-2], str(self.source))
            self.assertIn('copy', copy.call_args.args[0])
        backup_atomic.reset_copy_receipts(prefs['remote_name'])
        self.assertFalse(backup_atomic.synced(prefs))

    def test_system_scope_selects_root_home_and_boot_volumes(self):
        mounts = {Path('/'), self.root, Path('/boot'), Path('/boot/efi'), Path('/mnt/extra')}
        with patch.object(backup, 'mountpoints', return_value=mounts):
            args = backup.backup_arguments({**self.prefs, 'full_scope': 'system'})
        self.assertEqual(args[args.index('--') + 1:], ['/', str(self.root), '/boot', '/boot/efi'])
        self.assertIn('--one-file-system', args)
        self.assertEqual(args[args.index('--group-by') + 1], 'host')
        for entry in ('kanso-system', '/dev', '/proc', '/run', '/sys'):
            self.assertIn(entry, args)
        self.assertNotIn('/mnt/extra', args)
        self.assertNotIn('.cache', args)

        with patch.object(backup.Path, 'home', return_value=Path('/home') / 'tester'), \
                patch.object(backup, 'mountpoints', return_value=mounts | {Path('/home')}):
            self.assertEqual(backup.system_sources(), [Path('/'), Path('/home'), Path('/boot'), Path('/boot/efi')])

    def test_system_command_retains_read_only_capability_for_restic_alone(self):
        env = {'RESTIC_REPOSITORY': 'rclone:test:Laptop/Full backup',
               'RESTIC_PASSWORD_FILE': '/tmp/test-password-file', 'RESTIC_CACHE_DIR': '/tmp/test-cache',
               'RESTIC_PASSWORD': 'must-not-be-forwarded', 'RCLONE_CONFIG': '/tmp/test-config'}
        env.update({'RESTIC_PACK_SIZE': '128', 'RCLONE_DRIVE_CHUNK_SIZE': '64Mi'})
        with patch.object(backup.os, 'getuid', return_value=1000),              patch.object(backup.os, 'getgid', return_value=1001), patch.object(backup.os, 'access', return_value=True):
            command = backup.system_command(['backup', '--', '/'], env)
        self.assertEqual(command[:3], ['/usr/bin/pkexec', '--disable-internal-agent', '/usr/bin/setpriv'])
        self.assertIn('--reuid=1000', command)
        self.assertIn('--regid=1001', command)
        self.assertIn('--bounding-set=-all,+dac_read_search', command)
        self.assertIn('--no-new-privs', command)
        self.assertIn('RESTIC_PACK_SIZE=128', command)
        self.assertIn('RCLONE_DRIVE_CHUNK_SIZE=64Mi', command)
        self.assertIn('rclone.args=--inh-caps=-all --ambient-caps=-all -- /usr/bin/rclone serve restic --stdio --b2-hard-delete', command)
        self.assertNotIn('must-not-be-forwarded', ' '.join(command))
        self.assertEqual(command[-3:], ['backup', '--', '/'])

    def test_snapshot_history_identifies_current_and_legacy_scopes(self):
        other_home = str(Path('/home') / 'other')
        examples = [
            ({'tags': ['kanso-home'], 'paths': ['/other/path']}, 'home'),
            ({'tags': ['kanso-system'], 'paths': []}, 'system'),
            ({'tags': ['kanso-selected'], 'paths': [other_home]}, 'selected'),
            ({'tags': ['zen-home'], 'paths': ['/other/path']}, 'home'),
            ({'tags': ['zen-system'], 'paths': []}, 'system'),
            ({'tags': ['zen-selected'], 'paths': [other_home]}, 'selected'),
            ({'paths': [other_home]}, 'home'),
            ({'tags': None, 'paths': ['/', '/efi']}, 'system'),
            ({'paths': [f'{other_home}/Documents']}, 'selected'),
        ]
        for snapshot, scope in examples:
            with self.subTest(snapshot=snapshot):
                self.assertEqual(backup.snapshot_scope(snapshot), scope)

    def test_pause_interrupts_restic_and_resume_runs_again(self):
        command = self.root / 'restic'
        command.write_text('''#!/usr/bin/env python3
import json, os, signal, sys, time
from pathlib import Path
marker = Path(os.environ['TEST_BACKUP_MARKER'])
if sys.argv[2] == 'snapshots':
    print('[]', flush=True)
    sys.exit(0)
if marker.exists():
    print(json.dumps({'message_type': 'summary', 'snapshot_id': 'sample-id'}), flush=True)
    sys.exit(0)
def pause(*_):
    marker.touch()
    sys.exit(1)
signal.signal(signal.SIGINT, pause)
print(json.dumps({'message_type': 'verbose_status', 'action': 'scan_finished', 'data_size': 100, 'total_files': 2}), flush=True)
print(json.dumps({'message_type': 'status', 'total_bytes': 100, 'bytes_done': 50}), flush=True)
while True:
    time.sleep(0.1)
''')
        command.chmod(0o700)
        backup.set_password(self.prefs, 'sample backup passphrase')
        env = {**os.environ, 'PATH': str(self.root) + ':' + os.environ['PATH'],
               'TEST_BACKUP_MARKER': str(self.root / 'uploaded')}
        with patch.object(backup, 'environment', return_value=env):
            worker = threading.Thread(target=backup.run, args=(self.prefs,), daemon=True)
            with (backup.private_state() / 'job.lock').open('a') as reader:
                fcntl.flock(reader, fcntl.LOCK_SH)
                worker.start()
                time.sleep(0.1)
            deadline = time.monotonic() + 5
            try:
                while backup.status(self.prefs).get('bytes_done') != 50 and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertEqual(backup.status(self.prefs).get('bytes_done'), 50,
                                 backup.status(self.prefs))
                self.assertTrue(backup.status(self.prefs)['scan_finished'])
                self.assertEqual(backup.status(self.prefs)['scanned_bytes'], 100)
            finally:
                backup.pause(self.prefs)
                worker.join(timeout=5)
            self.assertFalse(worker.is_alive())
            self.assertEqual(backup.status(self.prefs)['status'], 'paused')
            backup.run(self.prefs)
        self.assertEqual(backup.status(self.prefs)['status'], 'complete')
        self.assertEqual(backup.status(self.prefs)['snapshot'], 'sample-id')
