import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
from desktop_paths import register, relocate, runtime_source


class RelocationCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.root = self.home/'source before'
        self.root.mkdir()
        (self.root/'settings').mkdir()
        (self.root/'settings/preferences.json').write_bytes(b'{"custom": true}\n')
        (self.root/'.ignored-local').write_bytes(b'preserve local files\n')
        (self.home/'.config').mkdir()
        self.link = self.home/'.config/settings'
        self.link.symlink_to('../source before/settings', target_is_directory=True)
        self.absolute = self.home/'.zshrc'
        self.absolute.symlink_to(self.root/'settings/preferences.json')
        self.unrelated = self.home/'.config/unrelated'
        self.unrelated.symlink_to('../unrelated-source')
        (self.root/'internal').symlink_to('settings/preferences.json')
        (self.root/'absolute-internal').symlink_to(self.root/'settings/preferences.json')
        self.destination = self.home/'Desktop source'

    def test_shortcut_default_identity_survives_runtime_path_change(self):
        import json
        from settings_shortcuts import bindings, replace_chords
        repo = Path(__file__).resolve().parents[1]
        _, current = bindings(repo)
        defaults = json.loads((repo/'settings/shortcuts-defaults.json').read_text())
        self.assertEqual(set(defaults)-set(current), {'hyprshell-switch'})
        config = self.root/'hypr/.config/hypr/hyprland.conf'
        config.parent.mkdir(parents=True)
        action = 'bind = SUPER, comma, exec, $HOME/dotfiles/scripts/desktop_menu.sh\n'
        config.write_text(action)
        _, before = bindings(self.root)
        config.write_text(action.replace('/dotfiles/', '/.local/share/kanso/source/'))
        _, after = bindings(self.root)
        self.assertEqual(set(before), set(after))
        identity = next(iter(before))
        changed = replace_chords(self.root, {identity: ('SUPER SHIFT', 'comma')})
        self.assertIn('SUPER SHIFT, comma', changed)
        self.assertIn('/.local/share/kanso/source/scripts/', changed)

    def test_registration_is_idempotent_and_rejects_foreign_or_regular_paths(self):
        register(self.root, self.home)
        register(self.root, self.home)
        source = runtime_source(self.home)
        self.assertEqual(source.resolve(), self.root)
        source.unlink()
        source.write_text('keep')
        with self.assertRaisesRegex(ValueError, 'non-symlink'):
            register(self.root, self.home)
        self.assertEqual(source.read_text(), 'keep')
        source.unlink()
        source.symlink_to(self.home/'another')
        with self.assertRaisesRegex(ValueError, 'another checkout'):
            relocate(self.root, self.destination, self.home)
        self.assertTrue(self.root.is_dir())

    def test_move_preserves_preferences_optional_files_and_relative_links(self):
        register(self.root, self.home)
        result = relocate(self.root, self.destination, self.home)
        self.assertFalse(self.root.exists())
        self.assertEqual(runtime_source(self.home).resolve(), self.destination)
        self.assertEqual(self.link.resolve(), self.destination/'settings')
        self.assertFalse(os.path.isabs(os.readlink(self.link)))
        self.assertEqual(self.absolute.resolve(), self.destination/'settings/preferences.json')
        self.assertEqual((self.destination/'internal').read_bytes(), b'{"custom": true}\n')
        self.assertEqual((self.destination/'absolute-internal').resolve(), self.absolute.resolve())
        self.assertEqual((self.destination/'.ignored-local').read_bytes(), b'preserve local files\n')
        self.assertEqual(os.readlink(self.unrelated), '../unrelated-source')
        self.assertIn('complete', Path(result['receipt']).read_text())
        # Moving a second time uses the same runtime path and leaves no old alias.
        relocate(self.destination, self.root, self.home)
        self.assertEqual(self.absolute.resolve(), self.root/'settings/preferences.json')

    def test_dry_run_has_no_filesystem_effects(self):
        plan = relocate(self.root, self.destination, self.home, dry_run=True)
        self.assertGreater(len(plan['links']), 0)
        self.assertTrue(self.root.exists())
        self.assertFalse(self.destination.exists())
        self.assertFalse((self.home/'.local').exists())
        self.assertEqual(os.readlink(self.link), '../source before/settings')

    def test_conflicts_and_nested_moves_are_rejected_before_changes(self):
        self.destination.mkdir()
        (self.destination/'existing').write_text('keep')
        for target in [self.destination, self.root/'nested', self.home]:
            with self.assertRaises(ValueError):
                relocate(self.root, target, self.home)
        self.assertEqual((self.destination/'existing').read_text(), 'keep')
        self.assertFalse((self.home/'.local').exists())

    def test_git_worktrees_are_refused_before_directory_movement(self):
        git = self.root/'.git'
        git.write_text('gitdir: elsewhere')
        with self.assertRaisesRegex(ValueError, 'worktrees'):
            relocate(self.root, self.destination, self.home)
        git.unlink()
        (git/'worktrees').mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, 'worktrees'):
            relocate(self.root, self.destination, self.home)
        self.assertTrue(self.root.exists())
        self.assertFalse(self.destination.exists())

    def test_failed_link_publication_rolls_back_directory_and_links(self):
        import desktop_paths
        actual = desktop_paths.replace_link
        count = 0
        def fail_once(link, target):
            nonlocal count
            count += 1
            if count == 2:
                raise OSError('injected publication failure')
            actual(link, target)
        register(self.root, self.home)
        with patch.object(desktop_paths, 'replace_link', side_effect=fail_once):
            with self.assertRaisesRegex(OSError, 'injected'):
                relocate(self.root, self.destination, self.home)
        self.assertTrue(self.root.exists())
        self.assertFalse(self.destination.exists())
        self.assertEqual(runtime_source(self.home).resolve(), self.root)
        self.assertEqual(self.link.resolve(), self.root/'settings')
        self.assertEqual(self.absolute.resolve(), self.root/'settings/preferences.json')


if __name__ == '__main__':
    unittest.main()
