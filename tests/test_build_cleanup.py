"""Project-owned build cleanup: dry-run safety, retention, and in-use protection."""
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import build_cleanup
import kanso_shell_bin


def make_repo_copy(path: Path) -> None:
    (path / 'scripts').mkdir(parents=True)
    (path / 'VERSION').write_text('0.1.0-dev.1\n')
    (path / 'Makefile').write_text('all:\n\t@true\n')
    (path / 'scripts/source_snapshot.py').write_text('# snapshot marker\n')


class BuildCleanupTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self._tmpdir.name)
        self.home = self.root / 'home'
        self.cache = self.home / '.cache'
        self.repo = self.root / 'repo'
        make_repo_copy(self.repo)
        crate_src = self.repo / 'native/shell/src'
        crate_src.mkdir(parents=True)
        (self.repo / 'native/shell/Cargo.toml').write_text('[package]\nname = "kanso-shell"\n')
        (crate_src / 'main.rs').write_text('fn main() {}\n')
        self._patches = [
            patch.object(kanso_shell_bin, '_command_signature', return_value='test-toolchain'),
            patch.object(build_cleanup, 'process_in_use_paths', return_value=set()),
            patch.object(build_cleanup, 'docker_mount_sources', return_value=[]),
            patch.object(build_cleanup, 'docker_container_running', return_value=False),
            patch.object(build_cleanup, 'registered_worktrees', return_value=[]),
        ]
        for patcher in self._patches:
            patcher.start()
        self.current_digest = kanso_shell_bin.source_hash(self.repo)
        (self.cache / 'desktop-development/kanso-shell-bin').mkdir(parents=True)
        self.tmp_dir = self.root / 'tmp'
        self.tmp_dir.mkdir()

    def tearDown(self):
        for patcher in self._patches:
            patcher.stop()
        self._tmpdir.cleanup()

    def _shell_bin(self, digest: str, mtime: float) -> Path:
        entry = self.cache / 'desktop-development/kanso-shell-bin' / digest / 'kanso-shell'
        entry.parent.mkdir(parents=True)
        entry.write_bytes(b'\x7fELF fake binary\n' * 16)
        os.utime(entry.parent, (mtime, mtime))
        return entry.parent

    def _args(self, *extra: str) -> list[str]:
        return ['--repo', str(self.repo), '--home', str(self.home),
                '--cache-home', str(self.cache), '--tmp-dir', str(self.tmp_dir), *extra]

    def _populate(self):
        now = time.time()
        self._shell_bin(self.current_digest, now)
        self.stale_old = self._shell_bin('a' * 64, now - 3000)
        self.stale_mid = self._shell_bin('b' * 64, now - 2000)
        self.stale_new = self._shell_bin('c' * 64, now - 1000)
        # Leaked check snapshots and staging trees in the temp dir.
        leaked = self.tmp_dir / 'tmp.LeakedXX' / 'source'
        make_repo_copy(leaked)
        (leaked / 'payload').write_text('x' * 32)
        checked = self.tmp_dir / 'kanso-demo-check.AbC123'
        make_repo_copy(checked / 'source')
        (checked / 'snapshot.json').write_text('{}\n')
        (checked / 'container').write_text('0123456789abcdef' * 4 + '\n')
        baseline = self.tmp_dir / 'kanso-demo-baseline.XyZ987'
        make_repo_copy(baseline)
        staged = self.tmp_dir / 'tmp.StageYY'
        (staged / 'usr/share/kanso').mkdir(parents=True)
        (staged / 'usr/lib/kanso').mkdir(parents=True)
        (staged / 'usr/share/kanso/payload').write_text('x' * 32)
        unrelated = self.tmp_dir / 'tmp.OtherZZ' / 'source'
        unrelated.mkdir(parents=True)
        (unrelated / 'notes.txt').write_text('not a Kanso snapshot\n')
        # Legacy dotfiles-development copies; sibling evidence logs stay.
        legacy = self.cache / 'dotfiles-development/20260101-demo'
        make_repo_copy(legacy / 'checkout')
        make_repo_copy(legacy / 'check-source')
        # Legacy copies predate source_snapshot.py and must still match.
        (legacy / 'check-source/scripts/source_snapshot.py').unlink()
        (legacy / 'check.log').write_text('evidence log\n')
        # kanso-build staging vs the local repo that must never be touched.
        (self.cache / 'kanso-build/tmp').mkdir(parents=True)
        (self.cache / 'kanso-build/tmp/stale').write_text('x' * 32)
        (self.cache / 'kanso-build/iso-out').mkdir(parents=True)
        (self.cache / 'kanso-build/repo/x86_64').mkdir(parents=True)
        (self.cache / 'kanso-build/repo/x86_64/pkg.tar.zst').write_text('repo\n')
        # Repo staging vs final ISO output.
        (self.repo / 'dist/iso-stage').mkdir(parents=True)
        (self.repo / 'dist/iso-stage/root.sfs').write_text('stage\n')
        (self.repo / 'dist/iso').mkdir(parents=True)
        (self.repo / 'dist/iso/kanso-os.iso').write_text('final\n')
        (self.repo / '.ui-review-cache/run-01').mkdir(parents=True)
        (self.repo / '.ui-review-cache/run-01/shot.png').write_text('png\n')

    def test_dry_run_removes_nothing_and_apply_keeps_protected_trees(self):
        self._populate()
        manifest = self.root / 'manifest.json'
        self.assertEqual(build_cleanup.main(self._args('--manifest', str(manifest))), 0)
        for kept in (self.stale_old, self.tmp_dir / 'tmp.LeakedXX', self.repo / 'dist/iso-stage'):
            self.assertTrue(kept.exists(), f'dry-run removed {kept}')
        recorded = json.loads(manifest.read_text())
        self.assertFalse(recorded['apply'])
        self.assertGreater(recorded['total_bytes'], 0)
        actions = {row['path']: row['action'] for row in recorded['candidates']}
        self.assertTrue(all(action == 'would-remove' for action in actions.values()))
        retained_paths = {row['path'] for row in recorded['retained']}
        self.assertIn(str(self.cache / 'kanso-build/repo'), retained_paths)
        self.assertIn(str(self.repo / 'dist/iso'), retained_paths)

        self.assertEqual(build_cleanup.main(
            self._args('--apply', '--keep-shell-bins', '1', '--manifest', str(manifest))), 0)
        # Current digest and the newest stale shell binary are retained.
        self.assertTrue((self.stale_new / 'kanso-shell').is_file())
        self.assertTrue((self.cache / 'desktop-development/kanso-shell-bin'
                         / self.current_digest / 'kanso-shell').is_file())
        for removed in (self.stale_old, self.stale_mid, self.tmp_dir / 'tmp.LeakedXX',
                        self.tmp_dir / 'kanso-demo-check.AbC123',
                        self.tmp_dir / 'kanso-demo-baseline.XyZ987',
                        self.tmp_dir / 'tmp.StageYY',
                        self.cache / 'dotfiles-development/20260101-demo/checkout',
                        self.cache / 'dotfiles-development/20260101-demo/check-source',
                        self.cache / 'kanso-build/tmp/stale',
                        self.repo / 'dist/iso-stage', self.repo / '.ui-review-cache'):
            self.assertFalse(removed.exists(), f'apply kept {removed}')
        for kept in (self.tmp_dir / 'tmp.OtherZZ/source/notes.txt',
                     self.cache / 'dotfiles-development/20260101-demo/check.log',
                     self.cache / 'kanso-build/repo/x86_64/pkg.tar.zst',
                     self.repo / 'dist/iso/kanso-os.iso'):
            self.assertTrue(kept.is_file(), f'apply removed protected {kept}')
        recorded = json.loads(manifest.read_text())
        self.assertTrue(recorded['apply'])
        removed = [row for row in recorded['candidates'] if row['action'] == 'removed']
        self.assertTrue(removed and all(row['bytes'] > 0 for row in removed))

    def test_in_use_candidate_is_skipped(self):
        self._populate()
        with patch.object(build_cleanup, 'process_in_use_paths',
                          return_value={self.stale_old.resolve()}):
            self.assertEqual(build_cleanup.main(self._args('--apply', '--keep-shell-bins', '0')), 0)
        self.assertTrue((self.stale_old / 'kanso-shell').is_file())
        self.assertFalse(self.stale_mid.exists())

    def test_running_recorded_container_protects_snapshot(self):
        self._populate()
        with patch.object(build_cleanup, 'docker_container_running', return_value=True):
            reason = build_cleanup.in_use_reason(
                self.tmp_dir / 'kanso-demo-check.AbC123', set(), [])
        self.assertIn('container is still running', reason)

    def test_symlinked_and_out_of_root_candidates_are_rejected(self):
        self._populate()
        target = self.tmp_dir / 'tmp.LeakedXX'
        link = self.tmp_dir / 'tmp.LinkXX'
        link.symlink_to(target, target_is_directory=True)
        self.assertEqual(build_cleanup.main(self._args('--apply', '--keep-shell-bins', '0')), 0)
        self.assertTrue(link.is_symlink())
        outside = self.root / 'outside.txt'
        outside.write_text('outside\n')
        reason = build_cleanup.validate_candidate(
            build_cleanup.Candidate(outside, 'test', 'fixture'), [self.cache])
        self.assertIn('escapes', reason)

    def test_shell_bin_without_repo_hash_keeps_only_newest(self):
        now = time.time()
        older = self._shell_bin('d' * 64, now - 500)
        newer = self._shell_bin('e' * 64, now - 100)
        no_repo = self.root / 'no-repo'
        no_repo.mkdir()
        candidates = build_cleanup.shell_bin_candidates(
            self.cache, no_repo, self.home, keep=0)
        self.assertEqual([candidate.path for candidate in candidates], [older])
        self.assertFalse(newer in [candidate.path for candidate in candidates])

    def test_installed_shell_digest_is_kept_when_repo_hash_differs(self):
        now = time.time()
        installed_digest = 'f' * 64
        installed_dir = self._shell_bin(installed_digest, now - 4000)
        older_stale = self._shell_bin('a' * 64, now - 5000)
        stamp = kanso_shell_bin.stamp_path(kanso_shell_bin.installed_binary(self.home))
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(f'{installed_digest}\n', encoding='utf-8')
        candidates = build_cleanup.shell_bin_candidates(
            self.cache, self.repo, self.home, keep=0)
        self.assertEqual([candidate.path for candidate in candidates], [older_stale])
        self.assertNotIn(installed_dir, [candidate.path for candidate in candidates])

    def test_linked_and_registered_worktrees_in_tmp_are_protected(self):
        linked_wt = self.tmp_dir / 'kanso-feature-wt'
        make_repo_copy(linked_wt)
        (linked_wt / '.git').write_text('gitdir: /repo/.git/worktrees/kanso-feature-wt\n')
        registered_wt = self.tmp_dir / 'kanso-registered'
        make_repo_copy(registered_wt)
        with patch.object(build_cleanup, 'registered_worktrees',
                          return_value=[registered_wt.resolve()]):
            self.assertEqual(build_cleanup.main(self._args('--apply', '--keep-shell-bins', '0')), 0)
        self.assertTrue((linked_wt / 'Makefile').is_file())
        self.assertTrue((registered_wt / 'Makefile').is_file())

    def test_failed_removal_not_counted_in_reclaimed_total(self):
        self._populate()
        manifest = self.root / 'manifest-fail.json'
        with patch.object(build_cleanup.shutil, 'rmtree', side_effect=PermissionError('denied')):
            rc = build_cleanup.main(
                self._args('--apply', '--keep-shell-bins', '0', '--manifest', str(manifest)))
        self.assertEqual(rc, 1)
        recorded = json.loads(manifest.read_text())
        removed_bytes = sum(row['bytes'] for row in recorded['candidates'] if row['action'] == 'removed')
        failed_bytes = sum(row['bytes'] for row in recorded['candidates'] if row['action'] == 'failed')
        self.assertGreater(failed_bytes, 0)
        self.assertEqual(recorded['total_bytes'], removed_bytes)


if __name__ == '__main__':
    unittest.main()
