"""Checks export worktree bytes without depending on the host Git database."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import tarfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]/'scripts'
sys.path.insert(0, str(SCRIPTS))
import source_snapshot as source
from project_metadata import identity


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.repo = self.home/'main'
        self.repo.mkdir()
        self.git('init', '-q')
        (self.repo/'VERSION').write_text('0.1.0-dev.1\n')
        (self.repo/'.gitignore').write_text('secret\nignored-tracked\n')
        (self.repo/'code').write_text('committed')
        (self.repo/'deleted').write_text('old')
        self.git('add', '.')
        self.git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@localhost', 'commit', '-qm', 'initial')

    def git(self, *args, repo=None):
        return subprocess.check_output(['git', '-C', str(repo or self.repo), *args], stderr=subprocess.PIPE)

    def test_private_index_does_not_inherit_git_overrides(self):
        index = self.repo/'.git/index'
        before = index.read_bytes()
        snapshot = self.home/'snapshot'
        with patch.dict(os.environ, {'GIT_INDEX_FILE': str(index)}):
            source.create_snapshot(self.repo, snapshot)
        self.assertTrue((snapshot/'.git/index').is_file())
        self.assertEqual(index.read_bytes(), before)
        self.assertEqual(self.git('ls-files', repo=snapshot), self.git('ls-files'))

    def test_dirty_worktree_snapshot_has_independent_index_and_original_provenance(self):
        tree = self.home/'task with spaces'
        self.git('worktree', 'add', '--detach', str(tree), 'HEAD')
        (tree/'code').write_text('uncommitted')
        (tree/'code').chmod(0o755)
        (tree/'deleted').unlink()
        (tree/'new\nfile').write_text('unstaged')
        (tree/'secret').write_text('private')
        (tree/'alias').symlink_to('code')
        before = self.git('status', '--porcelain', '-z', repo=tree)
        target = self.home/'check source'
        snapshot = source.create_snapshot(tree, target)
        self.assertEqual(self.git('status', '--porcelain', '-z', repo=tree), before)
        self.assertTrue(snapshot['dirty'])
        self.assertEqual(snapshot['revision'], self.git('rev-parse', 'HEAD').decode().strip())
        self.assertEqual((target/'code').read_text(), 'uncommitted')
        self.assertEqual((target/'code').stat().st_mode & 0o777, 0o755)
        self.assertEqual((target/'alias').read_text(), 'uncommitted')
        self.assertFalse((target/'deleted').exists())
        self.assertFalse((target/'secret').exists())
        self.assertEqual(self.git('ls-files', '-z', repo=target).split(b'\0')[:-1], [b'.gitignore', b'VERSION', b'code'])
        self.assertIn(b'new\nfile', self.git('ls-files', '--others', '--exclude-standard', '-z', repo=target))
        # Removing the original parent cannot invalidate the exported index.
        self.repo.rename(self.home/'parent unavailable')
        self.assertIn(b'code', self.git('ls-files', '-z', repo=target))
        self.assertEqual(identity(target), {key:snapshot[key] for key in ('version','revision','dirty')})
        self.assertFalse((target/'.git/hooks').exists())
        self.assertNotIn('remote', (target/'.git/config').read_text())

    def test_clean_export_preserves_clean_identity_and_tracks_ignored_tracked_files(self):
        (self.repo/'ignored-tracked').write_text('tracked despite ignore')
        self.git('add', '-f', 'ignored-tracked')
        self.git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@localhost', 'commit', '-qm', 'tracked ignore')
        snapshot = source.create_snapshot(self.repo, self.home/'snapshot')
        self.assertFalse(snapshot['dirty'])
        self.assertIn('ignored-tracked', snapshot['tracked'])
        self.assertEqual(source.manifest(self.home/'snapshot')['sha256'], snapshot['sha256'])

    def test_invalid_destination_does_not_overwrite_or_create_recursive_copy(self):
        existing = self.home/'keep'
        existing.mkdir()
        (existing/'file').write_text('keep')
        for path in [existing, self.repo/'nested']:
            with self.assertRaises(ValueError):
                source.create_snapshot(self.repo, path)
        self.assertEqual((existing/'file').read_text(), 'keep')
        self.assertFalse((self.repo/'nested').exists())

    def test_source_symlink_escape_is_refused(self):
        outside = self.home/'outside'
        outside.write_text('private')
        (self.repo/'escape').symlink_to(outside)
        with self.assertRaisesRegex(ValueError, 'escapes'):
            source.create_snapshot(self.repo, self.home/'snapshot')
        self.assertFalse((self.home/'snapshot').exists())

    def test_archiso_chroot_symlinks_are_preserved_without_allowing_home_escapes(self):
        airootfs = self.repo/'packaging/iso/airootfs/etc'
        airootfs.mkdir(parents=True)
        (airootfs/'localtime').symlink_to('/usr/share/zoneinfo/UTC')
        (airootfs/'masked.service').symlink_to('/dev/null')
        target = self.home/'snapshot'
        snap = source.create_snapshot(self.repo, target)
        self.assertEqual(snap['files']['packaging/iso/airootfs/etc/localtime'], {'link': '/usr/share/zoneinfo/UTC'})
        self.assertEqual(os.readlink(target/'packaging/iso/airootfs/etc/localtime'), '/usr/share/zoneinfo/UTC')
        (airootfs/'bad').symlink_to(str(Path('/home') / 'secret'))
        with self.assertRaisesRegex(ValueError, 'escapes'):
            source.manifest(self.repo)

    def test_concurrent_edit_is_rejected_and_partial_snapshot_removed(self):
        original = source.shutil.copy2
        def edit_after_copy(path, target):
            result = original(path, target)
            if path.name == 'code':
                path.write_text('changed during copy')
            return result
        with patch.object(source.shutil, 'copy2', side_effect=edit_after_copy):
            with self.assertRaisesRegex(ValueError, 'changed during export'):
                source.create_snapshot(self.repo, self.home/'snapshot')
        self.assertFalse((self.home/'snapshot').exists())

    def test_archive_verifies_bytes_against_declared_fingerprint(self):
        snapshot = source.manifest(self.repo)
        source.write_archive(self.repo, self.home/'source.tar.gz', snapshot)
        (self.repo/'code').write_text('changed')
        with self.assertRaisesRegex(ValueError, 'changed while archiving'):
            source.write_archive(self.repo, self.home/'bad.tar.gz', snapshot)

    def test_selected_archive_still_checks_full_source_for_concurrent_edits(self):
        snapshot = source.manifest(self.repo)
        archive=self.home/'selected.tar.gz'
        source.write_archive(self.repo, archive, snapshot, ['code'])
        with tarfile.open(archive) as exported:
            self.assertEqual(exported.getnames(), ['code'])
        (self.repo/'VERSION').write_text('0.2.0-dev.1\n')
        with self.assertRaisesRegex(ValueError,'changed during export'):
            source.write_archive(self.repo, archive, snapshot, ['code'])
        with self.assertRaisesRegex(ValueError,'unique source manifest'):
            source.write_archive(self.repo, archive, snapshot, ['code','code'])

    def test_snapshot_provenance_refuses_stale_version(self):
        target = self.home/'snapshot'
        source.create_snapshot(self.repo, target)
        (target/'VERSION').write_text('0.2.0-dev.1\n')
        with self.assertRaisesRegex(ValueError, 'provenance'):
            identity(target)


if __name__ == '__main__':
    unittest.main()
