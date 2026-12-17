"""Unit and regression tests for the Backup service engine, security hardening and migrations."""
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'scripts'))

from backup_service import (
    DEFAULTS,
    HARD_EXCLUSIONS,
    PROVIDERS,
    SMART_EXCLUSIONS,
    BackupRunner,
    check_source_safety,
    drive_folder_url,
    drive_pacing,
    format_bytes,
    format_duration,
    generate_filter_file,
    generate_recovery_kit_text,
    get_config_password,
    get_key_file,
    get_remote_user,
    import_existing_remote,
    redact_secrets,
    reload_paths,
    resolve_folder_path,
    resolve_xdg_user_dir,
    setup_crypt_remote,
    signed_in_drive_remotes,
    validate,
)
from settings_backend import Backend, Preferences
from settings_schema import CURRENT_SCHEMA, migrate


class BackupServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

        # Real home for guard checking (snapshot pre-existing state so configured hosts pass)
        self.real_home = Path(os.environ.get("REAL_HOME", Path.home())).resolve()
        self._host_guard_paths = (
            self.real_home / ".config/kanso-backup/rclone.conf",
            self.real_home / ".config/kanso-backup/filter_rules.txt",
            self.real_home / ".local/state/kanso-backup",
            self.real_home / ".config/systemd/user/kanso-backup.timer.d",
        )
        self._host_guard_snapshot = {
            p: (p.exists(), p.stat().st_mtime_ns if p.exists() else None)
            for p in self._host_guard_paths
        }
        self._host_keyring_initial = None
        if shutil.which("secret-tool"):
            try:
                res = subprocess.run(
                    ["secret-tool", "lookup", "service", "kanso-backup", "user", "default"],
                    capture_output=True,
                    text=True,
                    timeout=2,
                )
                self._host_keyring_initial = res.stdout.strip() if res.returncode == 0 else None
            except Exception:
                pass

        # Hermetic isolation: fake HOME and XDG directories
        self.fake_home = self.root / "home"
        self.fake_home.mkdir(parents=True)
        self.fake_config = self.fake_home / ".config"
        self.fake_config.mkdir(parents=True)
        self.fake_state = self.fake_home / ".local/state"
        self.fake_state.mkdir(parents=True)
        self.fake_data = self.fake_home / ".local/share"
        self.fake_data.mkdir(parents=True)
        self.fake_cache = self.fake_home / ".cache"
        self.fake_cache.mkdir(parents=True)

        env_patch = patch.dict(os.environ, {
            "HOME": str(self.fake_home),
            "XDG_CONFIG_HOME": str(self.fake_config),
            "XDG_STATE_HOME": str(self.fake_state),
            "XDG_DATA_HOME": str(self.fake_data),
            "XDG_CACHE_HOME": str(self.fake_cache),
        })
        env_patch.start()
        self.addCleanup(env_patch.stop)

        home_patch = patch("pathlib.Path.home", return_value=self.fake_home)
        home_patch.start()
        self.addCleanup(home_patch.stop)

        reload_paths()
        self.addCleanup(reload_paths)

        # Hermetic mocks for secret-tool, systemctl, rclone
        self.systemctl_calls = []
        self.keyring_store = {}
        self.rclone_calls = []

        self.orig_run = subprocess.run
        orig_run = subprocess.run
        def hermetic_subprocess_run(cmd, *args, **kwargs):
            first = cmd[0] if isinstance(cmd, (list, tuple)) and cmd else (str(cmd).split()[0] if isinstance(cmd, str) else "")
            if first == "systemctl":
                self.systemctl_calls.append(list(cmd) if isinstance(cmd, (list, tuple)) else str(cmd).split())
                mock = MagicMock()
                mock.returncode = 0
                mock.stdout = ""
                mock.stderr = ""
                return mock
            elif first == "secret-tool":
                mock = MagicMock()
                mock.returncode = 0
                mock.stderr = ""
                cmd_list = list(cmd) if isinstance(cmd, (list, tuple)) else str(cmd).split()
                subaction = cmd_list[1] if len(cmd_list) > 1 else ""
                svc = "kanso-backup"
                usr = "default"
                for i in range(len(cmd_list) - 1):
                    if cmd_list[i] == "service":
                        svc = cmd_list[i + 1]
                    elif cmd_list[i] == "user":
                        usr = cmd_list[i + 1]
                key = (svc, usr)
                if subaction == "store":
                    val = kwargs.get("input", "")
                    self.keyring_store[key] = val.strip()
                    mock.stdout = ""
                    mock.returncode = 0
                    return mock
                elif subaction == "lookup":
                    val = self.keyring_store.get(key)
                    if val:
                        mock.stdout = val + "\n"
                        mock.returncode = 0
                    else:
                        mock.stdout = ""
                        mock.returncode = 1
                    return mock
                elif subaction == "clear":
                    self.keyring_store.pop(key, None)
                    mock.stdout = ""
                    mock.returncode = 0
                    return mock
                return mock
            elif first == "rclone":
                self.rclone_calls.append(list(cmd) if isinstance(cmd, (list, tuple)) else str(cmd).split())
                mock = MagicMock()
                mock.returncode = 0
                mock.stdout = ""
                mock.stderr = ""
                return mock
            return orig_run(cmd, *args, **kwargs)

        subproc_patch = patch("subprocess.run", side_effect=hermetic_subprocess_run)
        subproc_patch.start()
        self.addCleanup(subproc_patch.stop)

    def tearDown(self):
        # Test-suite guard: verify real host was never touched or modified
        for p in self._host_guard_paths:
            after = (p.exists(), p.stat().st_mtime_ns if p.exists() else None)
            self.assertEqual(after, self._host_guard_snapshot[p], f"Test modified host path: {p}")
        if shutil.which("secret-tool"):
            try:
                res = self.orig_run(
                    ["secret-tool", "lookup", "service", "kanso-backup", "user", "default"],
                    capture_output=True,
                    text=True,
                    timeout=2,
                )
                after_keyring = res.stdout.strip() if res.returncode == 0 else None
                self.assertEqual(after_keyring, self._host_keyring_initial, "Test modified real host keyring!")
            except Exception:
                pass

    def test_validation_accepts_valid_preferences_and_rejects_bad_input(self):
        valid_copy = copy.deepcopy(DEFAULTS)
        validate(valid_copy)

        # Invalid types
        with self.assertRaises(ValueError):
            validate("not a dict")
        with self.assertRaises(ValueError):
            validate({**valid_copy, "schedule": "monthly"})
        with self.assertRaises(ValueError):
            validate({**valid_copy, "retention_days": -5})
        with self.assertRaises(ValueError):
            validate({**valid_copy, "smart_exclusions": "yes"})
        with self.assertRaises(ValueError):
            validate({**valid_copy, "folders": "not-a-list"})
        with self.assertRaises(ValueError):
            validate({**valid_copy, "folders": [{"id": ""}]})

    def test_redact_secrets_cleans_oauth_tokens_and_passwords(self):
        sample = (
            "Connected with token ya29.a0AfH6SMDIu1234567890abcdef and "
            "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.xyz. "
            "Connecting to https://user:supersecretpass@example.com/dav "
            "with password=SecretPassword123 and client_secret=GOCSPX-abc123xyz"
        )
        cleaned = redact_secrets(sample)
        self.assertNotIn("ya29.a0AfH6SMDIu1234567890abcdef", cleaned)
        self.assertNotIn("supersecretpass", cleaned)
        self.assertNotIn("SecretPassword123", cleaned)
        self.assertNotIn("GOCSPX-abc123xyz", cleaned)
        self.assertIn("[REDACTED_TOKEN]", cleaned)
        self.assertIn("[REDACTED_PASSWORD]", cleaned)

    def test_filter_rules_generation_includes_hard_exclusions_and_smart_rules(self):
        target = self.root / 'config' / 'filter_rules.txt'
        filter_file = generate_filter_file(smart_exclusions=True, custom_exclusions=['*.custom'], target_file=target)
        content = filter_file.read_text()

        # Hard security exclusions must be present
        for hard in HARD_EXCLUSIONS:
            self.assertIn(f"- {hard}", content)
        # Smart rules must be present
        for smart in SMART_EXCLUSIONS[:5]:
            self.assertIn(f"- {smart}", content)
        # Custom exclusion
        self.assertIn("- *.custom", content)
        self.assertIn("+ **", content)

    def test_format_helpers(self):
        self.assertEqual(format_bytes(0), "0 B")
        self.assertEqual(format_bytes(1024), "1.0 KB")
        self.assertEqual(format_bytes(1024 * 1024 * 5), "5.0 MB")
        self.assertEqual(format_duration(30), "30s")
        self.assertEqual(format_duration(95), "1m 35s")
        self.assertEqual(format_duration(3700), "1h 1m")

    def test_safety_check_detects_empty_local_when_remote_has_files(self):
        empty_local = self.root / 'empty_dir'
        empty_local.mkdir()

        # Mock run_rclone returning file listing
        mock_res = MagicMock()
        mock_res.returncode = 0
        mock_res.stdout = "important_document.pdf\n"

        with patch('backup_service.run_rclone', return_value=mock_res):
            safe, reason = check_source_safety(empty_local, "backup-remote:Documents")
            self.assertFalse(safe)
            self.assertIn("prevent accidental data loss", reason)

        # When local folder has files, safety check passes without calling remote
        (empty_local / 'file.txt').write_text("hello")
        safe, _ = check_source_safety(empty_local, "backup-remote:Documents")
        self.assertTrue(safe)

    def test_recovery_kit_contains_necessary_instructions_and_key(self):
        key = "1234-5678-90ab-cdef"
        text = generate_recovery_kit_text("My Laptop", key, "Google Drive")
        self.assertIn("My Laptop", text)
        self.assertIn("Google Drive", text)
        self.assertIn(key, text)
        self.assertIn("HOW TO RESTORE ON A NEW COMPUTER", text)

    def test_migration_adds_backup_defaults(self):
        schema_12_prefs = {
            "schema_version": 12,
            "appearance": {"theme": "sea_glass", "mode": "light"},
            "shell": {"style": "sea_glass", "status_led": True},
        }
        upgraded = migrate(schema_12_prefs)
        self.assertEqual(upgraded["schema_version"], CURRENT_SCHEMA)
        self.assertIn("backup", upgraded)
        backup = upgraded["backup"]
        self.assertFalse(backup["configured"])
        self.assertEqual(backup["engine"], "restic")
        self.assertEqual(backup["retention_days"], 90)
        self.assertEqual(backup["schedule"], "daily")
        self.assertTrue(backup["smart_exclusions"])
        self.assertTrue(backup["only_on_ac"])
        self.assertEqual(len(backup["folders"]), len(DEFAULTS["folders"]))

    def test_existing_configured_backup_keeps_sync_and_schedule(self):
        old = {'schema_version': 18,
               'backup': {'configured': True, 'schedule': 'hourly', 'remote_name': 'existing'}}
        upgraded = migrate(old)
        self.assertEqual(upgraded['schema_version'], CURRENT_SCHEMA)
        self.assertEqual(upgraded['backup']['engine'], 'sync')
        for key, value in old['backup'].items():
            self.assertEqual(upgraded['backup'][key], value)

    def test_settings_backend_backup_integration(self):
        repo_dir = self.root / 'repo'
        (repo_dir / 'settings').mkdir(parents=True)
        defaults = json.loads((REPO / 'settings/defaults.json').read_text())
        (repo_dir / 'settings/defaults.json').write_text(json.dumps(defaults))
        (repo_dir / 'settings/preferences.json').write_text(json.dumps(defaults))

        state_dir = self.root / 'state'
        backend = Backend(state=state_dir)
        backend.preferences = Preferences(state_dir, repo_dir)

        data = backend.read('backup')
        self.assertIn('preferences', data)
        self.assertIn('folders', data)
        self.assertIn('providers', data)
        self.assertFalse(data['configured'])

        # Change settings
        backend.backup_change(folder_name="Test Laptop", schedule="hourly")
        updated = backend.read('backup')
        self.assertEqual(updated['folder_name'], "Test Laptop")
        self.assertEqual(updated['schedule'], "hourly")


    def test_setup_crypt_remote_obscures_via_stdin_and_reuses_existing_key(self):
        # 1. Test that obscure is called with "-" (stdin) and never exposes recovery key in argv
        obs_calls = []
        def fake_subprocess_run(cmd, *args, **kwargs):
            if cmd[0] == "rclone" and len(cmd) > 1 and cmd[1] == "obscure":
                obs_calls.append((cmd, kwargs.get("input")))
                mock = MagicMock()
                mock.stdout = "obscured_token\n"
                mock.returncode = 0
                return mock
            mock = MagicMock()
            mock.returncode = 0
            mock.stdout = "{}"
            return mock

        with patch("backup_service.subprocess.run", side_effect=fake_subprocess_run), \
             patch("backup_service.run_rclone", return_value=MagicMock(returncode=0)), \
             patch("backup_service.list_remotes", return_value=[]):
            remote_name, key = setup_crypt_remote("backup-drive", "My Computer", passphrase="MySecretPassphrase")
            self.assertEqual(remote_name, "backup-drive-crypt")
            self.assertEqual(key, "MySecretPassphrase")
            self.assertTrue(len(obs_calls) > 0)
            cmd_used, input_used = obs_calls[0]
            self.assertEqual(cmd_used, ["rclone", "obscure", "-"])
            self.assertNotIn("MySecretPassphrase", cmd_used)
            self.assertIn("MySecretPassphrase", input_used)

        # 2. Test that existing crypt remote preserves existing key instead of overwriting
        with patch("backup_service.list_remotes", return_value=["backup-drive-crypt"]), \
             patch("backup_service.get_existing_crypt_recovery_key", return_value="ExistingKey123"), \
             patch("backup_service.run_rclone") as mock_rclone:
            remote_name, key = setup_crypt_remote("backup-drive", "My Computer", passphrase=None)
            self.assertEqual(key, "ExistingKey123")
            # Must NOT call rclone config create to overwrite
            mock_rclone.assert_not_called()

    def test_backup_connect_provider_preserves_least_privilege_scope_with_custom_options(self):
        repo_dir = self.root / 'repo'
        (repo_dir / 'settings').mkdir(parents=True)
        defaults = json.loads((REPO / 'settings/defaults.json').read_text())
        (repo_dir / 'settings/defaults.json').write_text(json.dumps(defaults))
        (repo_dir / 'settings/preferences.json').write_text(json.dumps(defaults))

        state_dir = self.root / 'state'
        backend = Backend(state=state_dir)
        backend.preferences = Preferences(state_dir, repo_dir)

        rclone_calls = []
        def fake_run_rclone(args, timeout=None):
            rclone_calls.append(args)
            mock = MagicMock()
            mock.returncode = 0
            mock.stdout = ""
            return mock

        with patch("backup_service.run_rclone", side_effect=fake_run_rclone), \
             patch("backup_service.get_remote_user", return_value="user@example.com"):
            backend.backup_connect_provider("drive", options={"client_id": "custom-id", "client_secret": "custom-secret"})
            self.assertTrue(len(rclone_calls) > 0)
            called_args = rclone_calls[0]
            # drive.file scope MUST be preserved even when client_id is provided
            self.assertIn("scope=drive.file", called_args)
            self.assertIn("client_id=custom-id", called_args)
            self.assertIn("client_secret=custom-secret", called_args)

    def test_backup_cancel_stops_active_runner(self):
        repo_dir = self.root / 'repo'
        (repo_dir / 'settings').mkdir(parents=True)
        defaults = json.loads((REPO / 'settings/defaults.json').read_text())
        (repo_dir / 'settings/defaults.json').write_text(json.dumps(defaults))
        (repo_dir / 'settings/preferences.json').write_text(json.dumps(defaults))

        state_dir = self.root / 'state'
        backend = Backend(state=state_dir)
        backend.preferences = Preferences(state_dir, repo_dir)

        mock_runner = MagicMock()
        backend._active_backup_runner = mock_runner
        backend.backup_cancel()
        mock_runner.cancel.assert_called_once()

    def test_quota_preflight_warns_when_size_exceeds_free_quota(self):
        prefs = copy.deepcopy(DEFAULTS)
        prefs["remote_name"] = "test-remote"
        runner = BackupRunner(prefs)

        records = []
        runner._record_state = lambda data: records.append(data)

        with patch("backup_service.calculate_folder_size", return_value=(1024 * 1024 * 500, "500 MB")), \
             patch("backup_service.get_remote_quota", return_value={"free": 1024 * 1024 * 100, "free_str": "100 MB", "total_str": "1 GB", "used_str": "900 MB"}), \
             patch("backup_service.is_on_ac_power", return_value=True), \
             patch("backup_service.check_source_safety", return_value=(True, "OK")), \
             patch("backup_service.subprocess.Popen") as mock_popen:
            mock_proc = MagicMock()
            mock_proc.poll.return_value = 0
            mock_proc.returncode = 0
            mock_proc.stdout = []
            mock_popen.return_value = mock_proc

            runner.cancel_requested = True  # Stop after quota check
            runner._execute(scheduled=False, progress_callback=None, log_callback=None)

            warnings = [r.get("warning") for r in records if "warning" in r]
            self.assertTrue(any("exceeds available cloud storage" in w for w in warnings if w))

    def test_kanso_backup_service_wants_network_online(self):
        svc_path = REPO / 'configs/kanso/.config/systemd/user/kanso-backup.service'
        content = svc_path.read_text()
        self.assertIn("Wants=network-online.target", content)
        self.assertIn("After=network-online.target", content)

    def test_schedule_uses_systemd_drop_in_and_never_rewrites_repo(self):
        # Fake home directory setup
        fake_home = self.root / 'home'
        fake_user_systemd = fake_home / '.config/systemd/user'
        fake_user_systemd.mkdir(parents=True)

        # Stow target in repo
        fake_repo_timer = self.root / 'repo_kanso-backup.timer'
        fake_repo_timer.write_text("[Unit]\nDescription=Base\n\n[Timer]\nPersistent=true\nOnCalendar=daily\n")
        initial_repo_content = fake_repo_timer.read_text()

        # Symlink like Stow creates
        symlink_timer = fake_user_systemd / 'kanso-backup.timer'
        symlink_timer.symlink_to(fake_repo_timer)

        repo_dir = self.root / 'repo'
        (repo_dir / 'settings').mkdir(parents=True)
        defaults = json.loads((REPO / 'settings/defaults.json').read_text())
        (repo_dir / 'settings/defaults.json').write_text(json.dumps(defaults))
        (repo_dir / 'settings/preferences.json').write_text(json.dumps(defaults))

        state_dir = self.root / 'state'
        backend = Backend(state=state_dir)
        backend.preferences = Preferences(state_dir, repo_dir)

        systemctl_cmds = []
        def fake_subproc(cmd, *args, **kwargs):
            if cmd and cmd[0] == 'systemctl':
                systemctl_cmds.append(cmd)
            mock = MagicMock()
            mock.returncode = 0
            return mock

        with patch("pathlib.Path.home", return_value=fake_home), \
             patch("subprocess.run", side_effect=fake_subproc):
            # Change schedule to hourly
            backend.backup_change(configured=True, schedule="hourly", engine="sync")

            # Check drop-in file created
            drop_in = fake_user_systemd / 'kanso-backup.timer.d/schedule.conf'
            self.assertTrue(drop_in.is_file())
            content = drop_in.read_text()
            self.assertIn("OnCalendar=", content)
            self.assertIn("OnCalendar=hourly", content)

            # CRITICAL: Verify tracked repo file is NEVER modified
            self.assertEqual(fake_repo_timer.read_text(), initial_repo_content)

            # Verify systemctl reload and enable was invoked
            self.assertTrue(any(c == ['systemctl', '--user', 'daemon-reload'] for c in systemctl_cmds))
            self.assertTrue(any(c == ['systemctl', '--user', 'enable', '--now', 'kanso-backup.timer'] for c in systemctl_cmds))

    def test_timer_lifecycle_on_setup_finish_and_disconnect(self):
        fake_home = self.root / 'home_lifecycle'
        fake_user_systemd = fake_home / '.config/systemd/user'
        fake_user_systemd.mkdir(parents=True)

        repo_dir = self.root / 'repo_lifecycle'
        (repo_dir / 'settings').mkdir(parents=True)
        defaults = json.loads((REPO / 'settings/defaults.json').read_text())
        (repo_dir / 'settings/defaults.json').write_text(json.dumps(defaults))
        (repo_dir / 'settings/preferences.json').write_text(json.dumps(defaults))

        state_dir = self.root / 'state_lifecycle'
        backend = Backend(state=state_dir)
        backend.preferences = Preferences(state_dir, repo_dir)

        systemctl_cmds = []
        def fake_subproc(cmd, *args, **kwargs):
            if cmd and cmd[0] == 'systemctl':
                systemctl_cmds.append(cmd)
            mock = MagicMock()
            mock.returncode = 0
            return mock

        with patch("pathlib.Path.home", return_value=fake_home), \
             patch.dict(os.environ, {"XDG_CONFIG_HOME": str(fake_home / ".config")}), \
             patch("subprocess.run", side_effect=fake_subproc), \
             patch("backup_service.run_rclone", return_value=MagicMock(returncode=0)), \
             patch("backup_service.get_remote_user", return_value="user@example.com"):

            # 1. Setup finishes with default "daily" schedule
            backend.backup_change(configured=True, provider='drive', remote_name='backup-drive', engine='sync')

            drop_in = fake_user_systemd / 'kanso-backup.timer.d/schedule.conf'
            self.assertTrue(drop_in.is_file())
            self.assertIn("OnCalendar=daily", drop_in.read_text())
            self.assertTrue(any(c == ['systemctl', '--user', 'enable', '--now', 'kanso-backup.timer'] for c in systemctl_cmds))

            # 2. Schedule changed to 'off'
            systemctl_cmds.clear()
            backend.backup_change(schedule='off')
            self.assertFalse(drop_in.is_file())
            self.assertTrue(any(c == ['systemctl', '--user', 'stop', 'kanso-backup.timer'] for c in systemctl_cmds))
            self.assertTrue(any(c == ['systemctl', '--user', 'disable', 'kanso-backup.timer'] for c in systemctl_cmds))

            # 3. Disconnect
            backend.backup_change(configured=True, schedule='daily')
            self.assertTrue(drop_in.is_file())
            systemctl_cmds.clear()
            backend.backup_disconnect()
            self.assertFalse(drop_in.is_file())
            self.assertTrue(any(c == ['systemctl', '--user', 'stop', 'kanso-backup.timer'] for c in systemctl_cmds))
            self.assertTrue(any(c == ['systemctl', '--user', 'disable', 'kanso-backup.timer'] for c in systemctl_cmds))

    def test_localized_xdg_user_dirs_resolution(self):
        fake_home = self.root / 'home_de'
        fake_home.mkdir(parents=True)
        config_dir = fake_home / '.config'
        config_dir.mkdir(parents=True)

        user_dirs_content = (
            'XDG_DESKTOP_DIR="$HOME/Schreibtisch"\n'
            'XDG_DOWNLOAD_DIR="$HOME/Downloads"\n'
            'XDG_TEMPLATES_DIR="$HOME/Vorlagen"\n'
            'XDG_PUBLICSHARE_DIR="$HOME/Öffentlich"\n'
            'XDG_DOCUMENTS_DIR="$HOME/Dokumente"\n'
            'XDG_MUSIC_DIR="$HOME/Musik"\n'
            'XDG_PICTURES_DIR="$HOME/Bilder"\n'
            'XDG_VIDEOS_DIR="$HOME/Videos"\n'
        )
        (config_dir / 'user-dirs.dirs').write_text(user_dirs_content)

        with patch("pathlib.Path.home", return_value=fake_home), \
             patch.dict(os.environ, {"XDG_CONFIG_HOME": str(config_dir)}):

            doc_path = resolve_xdg_user_dir("DOCUMENTS")
            self.assertEqual(doc_path, fake_home / "Dokumente")

            pic_path = resolve_xdg_user_dir("PICTURES")
            self.assertEqual(pic_path, fake_home / "Bilder")

            desk_path = resolve_xdg_user_dir("DESKTOP")
            self.assertEqual(desk_path, fake_home / "Schreibtisch")

            # Folder resolution helper
            folder_doc = {"id": "documents", "name": "Documents", "xdg_key": "DOCUMENTS", "cloud_name": "Documents"}
            resolved = resolve_folder_path(folder_doc)
            self.assertEqual(resolved, fake_home / "Dokumente")
            self.assertEqual(folder_doc["cloud_name"], "Documents")

    def test_defaults_store_xdg_key_not_literal_path_and_backend_cleans_paths(self):
        defaults = json.loads((REPO / 'settings/defaults.json').read_text())
        backup_folders = defaults["backup"]["folders"]

        for f in backup_folders:
            if f["id"] in {"documents", "pictures", "desktop", "music", "videos", "downloads"}:
                self.assertIn("xdg_key", f)
                self.assertNotIn("path", f)
                self.assertIn("cloud_name", f)

        # When backend saves changes, it strips path from folders with xdg_key
        repo_dir = self.root / 'repo_xdg'
        (repo_dir / 'settings').mkdir(parents=True)
        (repo_dir / 'settings/defaults.json').write_text(json.dumps(defaults))
        (repo_dir / 'settings/preferences.json').write_text(json.dumps(defaults))

        state_dir = self.root / 'state_xdg'
        backend = Backend(state=state_dir)
        backend.preferences = Preferences(state_dir, repo_dir)

        # Injected runtime data including 'path' and 'exists'
        test_folders = [
            {"id": "documents", "name": "Documents", "xdg_key": "DOCUMENTS", "path": "/fake/path", "exists": True, "size_bytes": 100},
        ]
        backend.backup_change(folders=test_folders)

        saved = json.loads((repo_dir / 'settings/preferences.json').read_text())
        saved_f = saved["backup"]["folders"][0]
        self.assertNotIn("path", saved_f)
        self.assertNotIn("exists", saved_f)
        self.assertNotIn("size_bytes", saved_f)
        self.assertEqual(saved_f["xdg_key"], "DOCUMENTS")

    def test_missing_folders_marked_and_skipped_in_runner(self):
        fake_home = self.root / 'home_missing'
        fake_home.mkdir(parents=True)
        config_dir = fake_home / '.config'
        config_dir.mkdir(parents=True)

        # Only create Dokumente, not Musik
        (fake_home / 'Dokumente').mkdir()
        (fake_home / 'Dokumente/file.txt').write_text("content")

        user_dirs_content = (
            'XDG_DOCUMENTS_DIR="$HOME/Dokumente"\n'
            'XDG_MUSIC_DIR="$HOME/Musik"\n'
        )
        (config_dir / 'user-dirs.dirs').write_text(user_dirs_content)

        repo_dir = self.root / 'repo_missing'
        (repo_dir / 'settings').mkdir(parents=True)
        defaults = json.loads((REPO / 'settings/defaults.json').read_text())
        (repo_dir / 'settings/defaults.json').write_text(json.dumps(defaults))
        (repo_dir / 'settings/preferences.json').write_text(json.dumps(defaults))

        state_dir = self.root / 'state_missing'
        backend = Backend(state=state_dir)
        backend.preferences = Preferences(state_dir, repo_dir)

        with patch("pathlib.Path.home", return_value=fake_home), \
             patch.dict(os.environ, {"XDG_CONFIG_HOME": str(config_dir)}):

            data = backend.read('backup')
            doc_item = next(x for x in data['folders'] if x['id'] == 'documents')
            music_item = next(x for x in data['folders'] if x['id'] == 'music')

            self.assertTrue(doc_item['exists'])
            self.assertEqual(doc_item['resolved_path'], str(fake_home / 'Dokumente'))
            self.assertFalse(music_item['exists'])

    def test_alias_provider_named_external_drive_or_folder(self):
        self.assertEqual(PROVIDERS["alias"]["name"], "External drive or folder")
        self.assertIn("external disk", PROVIDERS["alias"]["description"].lower())

    def test_no_branding_in_security_keyring_warning(self):
        settings_backup_py = (REPO / 'scripts/settings_backup.py').read_text()
        # Find keyring notice
        self.assertNotIn("kanso-backup/config.key", settings_backup_py)
        self.assertIn("protected by restricted file permissions (0600) in a private file in your home folder", settings_backup_py)


    def test_disabled_xdg_directory_pointing_to_home_returns_none_and_never_syncs_home(self):
        fake_home = self.root / 'home_disabled'
        fake_home.mkdir(parents=True)
        config_dir = fake_home / '.config'
        config_dir.mkdir(parents=True)

        # In XDG, pointing a folder to $HOME or leaving it empty disables that folder
        user_dirs_content = (
            'XDG_DOCUMENTS_DIR="$HOME/Dokumente"\n'
            'XDG_MUSIC_DIR="$HOME"\n'
            'XDG_VIDEOS_DIR=""\n'
        )
        (config_dir / 'user-dirs.dirs').write_text(user_dirs_content)

        with patch("pathlib.Path.home", return_value=fake_home), \
             patch.dict(os.environ, {"XDG_CONFIG_HOME": str(config_dir)}):

            # Documents should resolve to ~/Dokumente
            self.assertEqual(resolve_xdg_user_dir("DOCUMENTS"), fake_home / "Dokumente")

            # MUSIC points to $HOME, which disables it -> MUST return None, NOT Path.home()
            self.assertIsNone(resolve_xdg_user_dir("MUSIC"))
            self.assertIsNone(resolve_folder_path({"id": "music", "xdg_key": "MUSIC"}))

            # VIDEOS is empty -> MUST return None
            self.assertIsNone(resolve_xdg_user_dir("VIDEOS"))

    def test_cloud_subfolder_names_stable_across_locales(self):
        fake_home = self.root / 'home_stable_cloud'
        fake_home.mkdir(parents=True)
        (fake_home / 'Dokumente').mkdir()
        (fake_home / 'Dokumente/report.txt').write_text("German report")
        (fake_home / 'Bilder').mkdir()
        (fake_home / 'Bilder/photo.png').write_text("German photo")

        config_dir = fake_home / '.config'
        config_dir.mkdir(parents=True)
        user_dirs_content = (
            'XDG_DOCUMENTS_DIR="$HOME/Dokumente"\n'
            'XDG_PICTURES_DIR="$HOME/Bilder"\n'
        )
        (config_dir / 'user-dirs.dirs').write_text(user_dirs_content)

        prefs = {
            "remote_name": "backup-drive",
            "folder_name": "My Laptop",
            "encryption_enabled": False,
            "folders": [
                {"id": "documents", "name": "Documents", "xdg_key": "DOCUMENTS", "cloud_name": "Documents", "enabled": True, "encrypt": False},
                {"id": "pictures", "name": "Pictures", "xdg_key": "PICTURES", "cloud_name": "Pictures", "enabled": True, "encrypt": True},
            ],
            "smart_exclusions": True,
            "custom_exclusions": [],
            "archive_history": False,
            "only_on_ac": False,
        }

        runner = BackupRunner(prefs)
        sync_targets = []

        def fake_popen(cmd, *args, **kwargs):
            if "sync" in cmd:
                # Capture source and target arguments
                idx = cmd.index("sync")
                src = cmd[idx + 1]
                dest = cmd[idx + 2]
                sync_targets.append((src, dest))
            mock_proc = MagicMock()
            mock_proc.poll.return_value = 0
            mock_proc.returncode = 0
            mock_proc.stdout = []
            return mock_proc

        with patch("pathlib.Path.home", return_value=fake_home), \
             patch.dict(os.environ, {"XDG_CONFIG_HOME": str(config_dir)}), \
             patch("backup_service.get_password_command", return_value="echo pass"), \
             patch("backup_service.check_source_safety", return_value=(True, "OK")), \
             patch("backup_service.get_remote_quota", return_value=None), \
             patch("backup_service.setup_crypt_remote", return_value=("backup-drive-crypt", "key123")), \
             patch("backup_service.subprocess.Popen", side_effect=fake_popen):

            success, _ = runner._execute(scheduled=False, progress_callback=None, log_callback=None)
            self.assertTrue(success)
            self.assertEqual(len(sync_targets), 2)

            # Unencrypted documents syncs local '~/Dokumente' to cloud 'backup-drive:My Laptop/Documents'
            src_doc, dest_doc = sync_targets[0]
            self.assertEqual(src_doc, str(fake_home / 'Dokumente'))
            self.assertEqual(dest_doc, "backup-drive:My Laptop/Documents")

            # Encrypted pictures syncs local '~/Bilder' to crypt 'backup-drive-crypt:Pictures'
            src_pic, dest_pic = sync_targets[1]
            self.assertEqual(src_pic, str(fake_home / 'Bilder'))
            self.assertEqual(dest_pic, "backup-drive-crypt:Pictures")

    def test_existing_rclone_remote_discovery_and_import(self):
        fake_home = self.root / 'home_existing'
        fake_home.mkdir(parents=True)
        user_rclone_dir = fake_home / '.config/rclone'
        user_rclone_dir.mkdir(parents=True)
        user_conf = user_rclone_dir / 'rclone.conf'
        user_conf.write_text("[nas-backup]\ntype = sftp\nhost = nas.local\nuser = tester\n")

        dedicated_dir = fake_home / '.config/kanso-backup'
        dedicated_dir.mkdir(parents=True)
        dedicated_conf = dedicated_dir / 'rclone.conf'
        dedicated_conf.write_text("")

        with patch("pathlib.Path.home", return_value=fake_home), \
             patch.dict(os.environ, {"XDG_CONFIG_HOME": str(fake_home / ".config")}), \
             patch("backup_service.get_config_dir", return_value=dedicated_dir), \
             patch("backup_service.get_rclone_config", return_value=dedicated_conf), \
             patch("backup_service.CONFIG_DIR", dedicated_dir), \
             patch("backup_service.RCLONE_CONFIG", dedicated_conf):

            # In user config: nas-backup exists
            def fake_user_run(cmd, *args, **kwargs):
                mock = MagicMock()
                mock.returncode = 0
                if "listremotes" in cmd:
                    mock.stdout = "nas-backup:\n"
                elif "show" in cmd and "nas-backup" in cmd:
                    mock.stdout = "[nas-backup]\ntype = sftp\nhost = nas.local\nuser = tester\n"
                else:
                    mock.stdout = ""
                return mock

            # In dedicated config: initially empty, encryption commands return success
            def fake_dedicated_run(args, *other_args, **kwargs):
                mock = MagicMock()
                mock.returncode = 0
                mock.stdout = ""
                if "show" in args and "nas-backup" in args:
                    # Initially not found in dedicated config
                    mock.returncode = 1
                    mock.stdout = ""
                return mock

            with patch("shutil.which", return_value="/usr/bin/rclone"), \
                 patch("subprocess.run", side_effect=fake_user_run), \
                 patch("backup_service.run_rclone", side_effect=fake_dedicated_run):

                # Test import_existing_remote
                imported = import_existing_remote("nas-backup")
                self.assertTrue(imported)
                self.assertIn("[nas-backup]", dedicated_conf.read_text())
                self.assertIn("type = sftp", dedicated_conf.read_text())

    def test_config_key_not_written_when_keyring_active(self):
        # Keyring is mocked and responds successfully
        key = get_config_password()
        self.assertTrue(bool(key))
        # Stored in keyring
        self.assertEqual(self.keyring_store.get(("kanso-backup", "default")), key)
        # Fallback key file MUST NOT be created
        self.assertFalse(get_key_file().exists())

    def test_config_key_migrates_to_keyring_when_keyring_becomes_available(self):
        # Simulate an existing fallback key file
        key_file = get_key_file()
        key_file.parent.mkdir(parents=True, exist_ok=True)
        key_file.write_text("pre-existing-secret-key-12345\n")

        # Keyring is available
        retrieved = get_config_password()
        self.assertEqual(retrieved, "pre-existing-secret-key-12345")
        # Key was migrated to keyring
        self.assertEqual(self.keyring_store.get(("kanso-backup", "default")), "pre-existing-secret-key-12345")
        # Key file was removed
        self.assertFalse(key_file.exists())

    def test_get_remote_user_queries_userinfo_and_about_and_never_returns_remote_name(self):
        # 1. userinfo returns email
        mock_userinfo = MagicMock()
        mock_userinfo.returncode = 0
        mock_userinfo.stdout = json.dumps({"email": "alice@gmail.com"})

        with patch("backup_service.run_rclone", return_value=mock_userinfo):
            self.assertEqual(get_remote_user("gdrive"), "alice@gmail.com")

        # 2. userinfo fails, about returns user
        mock_fail = MagicMock(returncode=1, stdout="", stderr="error")
        mock_about = MagicMock(returncode=0, stdout=json.dumps({"user": "bob_storage"}))

        def fake_run(args, *a, **kw):
            if "userinfo" in args:
                return mock_fail
            if "about" in args:
                return mock_about
            return mock_fail

        with patch("backup_service.run_rclone", side_effect=fake_run):
            self.assertEqual(get_remote_user("dropbox"), "bob_storage")

        # 3. Provider exposes nothing: must return empty string, NEVER remote_name
        mock_empty_about = MagicMock(returncode=0, stdout=json.dumps({"total": 1000, "used": 500}))
        with patch("backup_service.run_rclone", return_value=mock_empty_about):
            self.assertEqual(get_remote_user("gdrive"), "")

    def test_destination_status_shows_email_or_connected_never_remote_name(self):
        settings_backup_py = (REPO / 'scripts/settings_backup.py').read_text()
        # Verify fallback to remote_name is removed
        self.assertNotIn("data.get('account_email') or remote_name", settings_backup_py)
        self.assertIn("f\"Connected as {account_str}\" if account_str else \"Connected\"", settings_backup_py)

    def test_folder_subtitles_show_encryption_state_for_all_folders(self):
        settings_backup_py = (REPO / 'scripts/settings_backup.py').read_text()
        self.assertIn('status_txt = "Encrypted" if f_enc else "Browsable online"', settings_backup_py)
        self.assertIn('detail = f"{f_path} · {f_size} · {status_txt}"', settings_backup_py)

    def test_lock_toggle_uses_neutral_open_lock_and_accessible_label(self):
        settings_backup_py = (REPO / 'scripts/settings_backup.py').read_text()
        # Ensure red crossed-out lock is removed
        self.assertNotIn("channel-insecure-symbolic", settings_backup_py)
        # Neutral open lock and closed lock
        self.assertIn("changes-prevent-symbolic' if f_enc else 'changes-allow-symbolic", settings_backup_py)
        # Accessible label
        self.assertIn("lock_btn.update_property([Gtk.AccessibleProperty.LABEL], ['Encrypt this folder'])", settings_backup_py)

    def test_safe_sign_in_sheet_plain_language_points_and_credentials_expander(self):
        source = (REPO / 'scripts/settings_backup.py').read_text()
        sheet = source.split('def _show_oauth_safe_sheet', 1)[1].split('def _show_form_connect_dialog', 1)[0]
        self.assertIn('app.dialog(', sheet)
        self.assertIn('allow rclone to connect', sheet)
        self.assertIn('access to files created through this connection', sheet)
        self.assertIn('encrypts the authorization', sheet)
        self.assertIn("app.advanced(panel, 'Use your own OAuth credentials')", sheet)

    def test_saved_drive_remotes_require_a_token_and_do_not_contact_google(self):
        from backup_service import get_rclone_config
        config = get_rclone_config()
        config.parent.mkdir(parents=True, exist_ok=True)
        config.touch()
        contents = '[saved]\ntype = drive\ntoken = XXX\n[unfinished]\ntype = drive\n[nas]\ntype = sftp\n'
        with patch('backup_service.run_rclone', return_value=MagicMock(returncode=0, stdout=contents)) as run:
            self.assertEqual(signed_in_drive_remotes(), ['saved'])
            run.assert_called_once_with(['config', 'redacted', '--ask-password=false'], timeout=5)

    def test_drive_folder_uses_private_id_and_paces_transfers(self):
        target = 'gdrive:My Laptop/Atomic backups'
        response = MagicMock(returncode=0, stderr='', stdout=json.dumps([
            {'Name': 'restic', 'IsDir': True, 'ID': 'restic_old'},
            {'Name': 'Atomic backups', 'IsDir': True, 'ID': 'abc_123'},
        ]))
        with patch('backup_service.run_rclone', return_value=response) as run:
            self.assertEqual(drive_folder_url(target), 'https://drive.google.com/drive/folders/abc_123')
            args = run.call_args.args[0]
            self.assertEqual(args[:2], ['lsjson', '--dirs-only'])
            self.assertEqual(args[-2:], ['--', 'gdrive:My Laptop'])
            self.assertIn('--ask-password=false', args)
            self.assertEqual(drive_folder_url('gdrive:My Laptop/restic'),
                             'https://drive.google.com/drive/folders/restic_old')
            with self.assertRaisesRegex(RuntimeError, 'first upload'):
                drive_folder_url('gdrive:My Laptop/Full backup')
        self.assertEqual(drive_pacing({'provider_type': 'drive'})['RCLONE_TPSLIMIT'], '4')
        self.assertEqual(drive_pacing({'provider_type': 'dropbox'}), {})

    def test_drive_timeout_has_a_retry_message_without_command_details(self):
        error = subprocess.TimeoutExpired(['rclone', '--config', '/private/config'], 22)
        with patch('backup_service.run_rclone', side_effect=error) as run, patch('backup_service.time.sleep'):
            with self.assertRaisesRegex(RuntimeError, '^Google Drive took too long to respond'):
                drive_folder_url('gdrive:My Laptop/Atomic backups')
            self.assertEqual(run.call_count, 4)

    def test_drive_folder_retries_quota_and_opens_after_recovery(self):
        refusal = MagicMock(returncode=1, stderr='googleapi: Error 403: rateLimitExceeded')
        success = MagicMock(returncode=0, stdout=json.dumps([
            {'Name': 'Atomic backups', 'IsDir': True, 'ID': 'atomic_id'},
        ]))
        notice = MagicMock()
        with patch('backup_service.run_rclone', side_effect=[refusal, refusal, success]), \
                patch('backup_service.random.uniform', return_value=0), patch('backup_service.time.sleep') as wait:
            self.assertEqual(drive_folder_url('gdrive:Laptop/Atomic backups', notice),
                             'https://drive.google.com/drive/folders/atomic_id')
        self.assertEqual([call.args[0] for call in wait.call_args_list], [2, 5])
        self.assertEqual(notice.call_count, 2)
        notice.assert_called_with('quota')

    def test_drive_folder_cache_reuses_only_the_requested_backup_location(self):
        backend = Backend(state=self.fake_state)
        prefs = {'backup': {'remote_name': 'gdrive', 'folder_name': 'Laptop', 'snapshot_directory': 'restic'}}
        with patch.object(backend.preferences, 'read', return_value=prefs), \
                patch('backup_service.drive_folder_url', side_effect=lambda path, _: path) as resolve:
            self.assertEqual(backend.backup_drive_folder_url('atomic'), 'gdrive:Laptop/Atomic backups')
            self.assertEqual(backend.backup_drive_folder_url('atomic'), 'gdrive:Laptop/Atomic backups')
            self.assertEqual(resolve.call_count, 1)
            self.assertEqual(backend.backup_drive_folder_url('full'), 'gdrive:Laptop/restic')
            prefs['backup']['folder_name'] = 'New Laptop'
            self.assertEqual(backend.backup_drive_folder_url('atomic'), 'gdrive:New Laptop/Atomic backups')
            self.assertEqual(resolve.call_count, 3)

    def test_transfer_quota_backoff_can_resume_or_pause(self):
        import backup_service as cloud

        for pause_at in (0, 1):
            elapsed = [0]
            state = {'status': 'running'}
            changes = []

            def save(**fields):
                state.update(fields)
                changes.append(fields)

            def monitor(*_):
                if not state['rate_limited_at'] and not elapsed[0]:
                    save(rate_limited_at=1000)
                    return 1
                return 0

            def wait(seconds):
                elapsed[0] += seconds

            with patch.object(cloud, 'monitor_transfer', side_effect=monitor) as run, \
                    patch.object(cloud.random, 'uniform', return_value=0), \
                    patch.object(cloud.time, 'time', side_effect=lambda: 1000 + elapsed[0]), \
                    patch.object(cloud.time, 'monotonic', side_effect=lambda: elapsed[0]), \
                    patch.object(cloud.time, 'sleep', side_effect=wait):
                code = cloud.retry_transfer([], {}, self.root / 'transport.log', 0, state, save,
                                            lambda: bool(pause_at and elapsed[0] >= pause_at))
            self.assertIn({'retry_at': 1010}, changes)
            self.assertEqual(state['retry_at'], 0)
            self.assertEqual(run.call_count, 1 if pause_at else 2)
            self.assertEqual(code, 1 if pause_at else 0)
            self.assertEqual(state['status'], 'pausing' if pause_at else 'running')

    def test_transfer_reports_quota_retries_and_omits_debug_noise(self):
        from backup_service import monitor_transfer, recently_limited
        log = self.root / 'transport.log'
        diagnostics = (
            'rclone: {"level":"debug","msg":"pacer: low level retry (userRateLimitExceeded)"}\n'
            '{"level":"debug","msg":"extra provider diagnostics"}\n'
            '{"level":"error","msg":"upload stopped"}\n'
        )
        status = {'status': 'running'}
        command = [sys.executable, '-c', f'import sys; sys.stderr.write({diagnostics!r})']
        with (self.root / 'job.lock').open('w') as lock:
            self.assertEqual(monitor_transfer(command, os.environ, log, lock.fileno(), status,
                                              status.update, lambda: False), 0)
        self.assertTrue(recently_limited(status))
        self.assertEqual(log.read_text(), '{"level":"error","msg":"upload stopped"}\n')

    def test_get_remote_user_case_insensitive_remote_name_filtering(self):
        # Even if provider returns case-variant like "Gdrive" or "GDRIVE", reject it
        mock_variant = MagicMock(returncode=0, stdout=json.dumps({"user": "Gdrive"}))
        with patch("backup_service.run_rclone", return_value=mock_variant):
            self.assertEqual(get_remote_user("gdrive"), "")

    def test_generate_filter_file_respects_dynamic_config_dir(self):
        # Verify generate_filter_file writes into fake_config and not real home
        out_file = generate_filter_file(smart_exclusions=True, custom_exclusions=["*.custom"])
        self.assertEqual(out_file, self.fake_config / "kanso-backup/filter_rules.txt")
        self.assertTrue(out_file.exists())
        self.assertFalse((self.real_home / ".config/kanso-backup/filter_rules.txt").exists())

    def test_step3_setup_flow_includes_add_folder_and_delete_custom_folders(self):
        settings_backup_py = Path(__file__).parent.parent / "scripts/settings_backup.py"
        content = settings_backup_py.read_text()
        # Step 3 must have Add folder... button
        self.assertIn("step3 = app.section(box, 'Step 3: Folders to back up')", content)
        # Find step3 section and ensure Add folder... is added there
        step3_part = content.split("step3 = app.section(box, 'Step 3: Folders to back up')")[1].split("def _build_configured_page")[0]
        self.assertIn("Add folder…", step3_part)
        self.assertIn("_prompt_add_folder", step3_part)
        # Custom folders can be removed
        self.assertIn("is_custom = f_id.startswith('custom_')", step3_part)
        self.assertIn("del_btn = Gtk.Button.new_from_icon_name('edit-delete-symbolic')", step3_part)

    def test_keyring_store_distinguishes_services(self):
        # Store main config key
        p1 = get_config_password()
        self.assertTrue(bool(p1))
        self.assertIn(("kanso-backup", "default"), self.keyring_store)

        # Mock recovery key store
        subprocess.run(
            ["secret-tool", "store", "--label=Backup Recovery Key", "service", "kanso-backup-recovery", "user", "my-crypt"],
            input="recovery-pass-xyz\n",
        )
        self.assertEqual(self.keyring_store.get(("kanso-backup-recovery", "my-crypt")), "recovery-pass-xyz")
        # Ensure main key was not overwritten
        self.assertEqual(self.keyring_store.get(("kanso-backup", "default")), p1)


if __name__ == '__main__':
    unittest.main()
