"""Packaging and native CLI tests for the Rust GTK4 Task Manager."""

import configparser
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _resolve_test_kanso_shell_bin() -> Path | None:
    env_bin = os.environ.get('KANSO_SHELL_BIN')
    if env_bin and os.access(env_bin, os.X_OK):
        return Path(env_bin)

    sys.path.insert(0, str(REPO / 'scripts'))
    import kanso_shell_bin

    cached = kanso_shell_bin.cached_binary(REPO)
    if cached.is_file() and os.access(cached, os.X_OK):
        return cached

    found = shutil.which('kanso-shell')
    if found:
        return Path(found)

    xdg_cache = Path(os.environ.get('XDG_CACHE_HOME') or (Path.home() / '.cache'))
    target_dbg = xdg_cache / 'desktop-development/shell-check/target/debug/kanso-shell'
    if target_dbg.is_file() and os.access(target_dbg, os.X_OK):
        return target_dbg

    return None


class TaskManagerNativeTests(unittest.TestCase):
    def test_launcher_scripts_and_desktop_entry(self) -> None:
        script_sh = REPO / 'scripts/task_manager.sh'
        wrapper = REPO / 'configs/kanso/.local/bin/kanso-task-manager'
        desktop = REPO / 'configs/kanso/.local/share/applications/org.kanso_os.TaskManager.desktop'

        self.assertFalse((REPO / 'scripts/task_manager.py').exists())
        self.assertTrue(script_sh.is_file() and os.access(script_sh, os.X_OK))
        self.assertTrue(wrapper.is_file() and os.access(wrapper, os.X_OK))
        self.assertTrue(desktop.is_file())

        cp = configparser.ConfigParser(interpolation=None)
        cp.read(desktop, encoding='utf-8')
        entry = cp['Desktop Entry']
        self.assertEqual(entry['Exec'], 'kanso-task-manager')
        self.assertEqual(entry['StartupWMClass'], 'org.kanso_os.TaskManager')
        self.assertEqual(entry['Icon'], 'org.kanso_os.TaskManager')
        self.assertTrue((REPO / 'configs/kanso/.local/share/icons/hicolor/scalable/apps/org.kanso_os.TaskManager.svg').is_file())
        self.assertTrue((REPO / 'configs/kanso/.local/share/icons/hicolor/scalable/apps/org.kanso_os.Backup.svg').is_file())

    def test_native_dump_json_via_task_manager_sh(self) -> None:
        bin_path = _resolve_test_kanso_shell_bin()
        if bin_path is None:
            build = subprocess.run(
                [sys.executable, str(REPO / 'scripts/kanso_shell_bin.py'), '--build', '--no-install'],
                cwd=REPO,
                capture_output=True,
                text=True,
                timeout=300,
                check=False,
            )
            self.assertEqual(
                build.returncode,
                0,
                msg=f'Failed to build native kanso-shell binary:\n{build.stdout}\n{build.stderr}',
            )
            bin_path = _resolve_test_kanso_shell_bin()

        self.assertIsNotNone(bin_path, 'No executable kanso-shell binary available')
        assert bin_path is not None

        env = os.environ.copy()
        env['KANSO_SHELL_BIN'] = str(bin_path)
        res = subprocess.run(
            [str(REPO / 'scripts/task_manager.sh'), '--dump-json'],
            capture_output=True,
            text=True,
            env=env,
            timeout=15,
            check=True,
        )
        payload = json.loads(res.stdout)
        for key in ('cpu', 'memory', 'disk', 'network', 'process_count', 'top_processes'):
            self.assertIn(key, payload)
        self.assertGreaterEqual(payload['process_count'], 1)
        self.assertGreaterEqual(payload['cpu']['core_count'], 1)
        self.assertGreater(payload['memory']['total_gib'], 0.0)
        self.assertTrue(payload['top_processes'])
        for field in ('pid', 'name', 'state_label', 'is_app', 'cpu_percent', 'memory_mib', 'threads'):
            self.assertIn(field, payload['top_processes'][0])
