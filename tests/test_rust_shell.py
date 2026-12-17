"""Native kanso-shell binary hashing, caching, offline builds, and live-desktop integration."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import desktop_branch
import kanso_shell_bin

ROOT = Path(__file__).resolve().parents[1]


class RustShellBinaryTests(unittest.TestCase):
    def _make_fake_crate(self, repo: Path) -> None:
        src = repo / 'native/shell/src'
        src.mkdir(parents=True)
        (repo / 'native/shell/Cargo.toml').write_text('[package]\nname = "kanso-shell"\nversion = "0.1.0"\n')
        (repo / 'native/shell/Cargo.lock').write_text('# lock\n')
        (src / 'main.rs').write_text('fn main() {}\n')
        ignored_target = repo / 'native/shell/target/debug'
        ignored_target.mkdir(parents=True)
        (ignored_target / 'artifact').write_text('ignore me')

    def test_source_hash_tracks_crate_files_and_ignores_target(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary) / 'repo'
            self._make_fake_crate(repo)
            first = kanso_shell_bin.source_hash(repo)
            (repo / 'native/shell/target/debug/artifact').write_text('changed target')
            self.assertEqual(first, kanso_shell_bin.source_hash(repo))
            (repo / 'native/shell/src/main.rs').write_text('fn main() { println!("hi"); }\n')
            self.assertNotEqual(first, kanso_shell_bin.source_hash(repo))

    def test_resolve_binary_uses_matching_stamp_or_cached_copy_before_building(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / 'repo'
            home = root / 'home'
            cache = root / 'cache'
            self._make_fake_crate(repo)
            with patch.dict(os.environ, {'HOME': str(home), 'XDG_CACHE_HOME': str(cache)}):
                digest = kanso_shell_bin.source_hash(repo)
                cached = kanso_shell_bin.cached_binary(repo, home=home, digest=digest)
                cached.parent.mkdir(parents=True)
                cached.write_text('#!/bin/sh\necho cached\n')
                cached.chmod(0o755)

                with patch.object(kanso_shell_bin, 'build_release', side_effect=AssertionError('should use cache')):
                    resolved = kanso_shell_bin.resolve_binary(repo, home=home)
                installed = kanso_shell_bin.installed_binary(home)
                self.assertEqual(resolved, installed)
                self.assertTrue(os.access(installed, os.X_OK))
                self.assertEqual(kanso_shell_bin.stamp_path(installed).read_text().strip(), digest)

                # Matching stamp skips both cache copy and cargo build.
                cached.unlink()
                with patch.object(kanso_shell_bin, 'build_release', side_effect=AssertionError('should reuse stamp')):
                    self.assertEqual(kanso_shell_bin.resolve_binary(repo, home=home), installed)

    def test_build_release_runs_locked_offline_and_installs_atomically(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / 'repo'
            home = root / 'home'
            cache = root / 'cache'
            self._make_fake_crate(repo)
            commands = []

            def fake_run(cmd, env=None, check=False, **kwargs):
                if cmd[0] != 'cargo':
                    return subprocess.CompletedProcess(cmd, 0, stdout='mock', stderr='')
                commands.append((cmd, env))
                out = Path(env['CARGO_TARGET_DIR']) / 'release/kanso-shell'
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text('#!/bin/sh\necho built\n')
                out.chmod(0o755)
                return subprocess.CompletedProcess(cmd, 0)

            with patch.dict(os.environ, {'HOME': str(home), 'XDG_CACHE_HOME': str(cache), 'CARGO_NET_OFFLINE': 'true'}), \
                    patch('kanso_shell_bin.subprocess.run', side_effect=fake_run):
                installed = kanso_shell_bin.build_release(repo, home=home, install=True)

            self.assertEqual(installed, home / '.local/bin/kanso-shell')
            self.assertTrue(os.access(installed, os.X_OK))
            cmd, env = commands[0]
            self.assertEqual(cmd[:5], ['cargo', 'build', '--manifest-path', str(repo / 'native/shell/Cargo.toml'), '--release'])
            self.assertIn('--locked', cmd)
            self.assertIn('--offline', cmd)
            self.assertEqual(env['CARGO_TARGET_DIR'], str(cache / 'desktop-development/shell-release'))

    def test_desktop_branch_rebuilds_only_when_native_shell_changes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / 'repo'
            home = root / 'home'
            self._make_fake_crate(repo)
            with patch('desktop_branch.shutil.which', return_value='/usr/bin/cargo'), \
                    patch('desktop_branch.build_release') as builder:
                desktop_branch.activate_live_desktop(repo, home=home, changed_files={'scripts/shell_session.py'})
                builder.assert_not_called()

                desktop_branch.activate_live_desktop(repo, home=home, changed_files={'native/shell/src/main.rs'})
                builder.assert_called_once_with(repo, home=home, install=True)

    def test_systemd_unit_launches_shell_session(self):
        unit = (ROOT / 'configs/kanso/.config/systemd/user/kanso-shell.service').read_text()
        self.assertIn('ExecStart=python %h/.local/share/kanso/source/scripts/shell_session.py', unit)
        switcher = (ROOT / 'configs/kanso/.config/systemd/user/kanso-switcher.service').read_text()
        self.assertIn('ExecStart=python %h/.local/share/kanso/source/scripts/shell_session.py --switcher', switcher)


if __name__ == '__main__':
    unittest.main()
