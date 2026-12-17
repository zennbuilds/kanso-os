"""Multi-agent worktree preview, transactional runtime preservation, diff-aware activation, and task rollback."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

import desktop_branch  # noqa: E402


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ['git', '-C', str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return res.stdout.strip()


class DesktopBranchWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / 'home'
        self.live_repo = self.home / 'desktop'
        self.live_repo.mkdir(parents=True)

        # Link ~/.local/share/kanso/source -> self.live_repo
        self.source_link = self.home / '.local/share/kanso/source'
        self.source_link.parent.mkdir(parents=True)
        os.symlink(self.live_repo, self.source_link)

        _git(self.live_repo, 'init', '-b', 'main')
        _git(self.live_repo, 'config', 'user.email', 'test@example.com')
        _git(self.live_repo, 'config', 'user.name', 'Test User')

        # Copy all scripts/*.py dynamically so new validator dependencies never break the fixture
        (self.live_repo / 'scripts').mkdir()
        for src in (ROOT / 'scripts').glob('*.py'):
            shutil.copyfile(src, self.live_repo / 'scripts' / src.name)

        (self.live_repo / 'settings').mkdir()
        shutil.copyfile(ROOT / 'settings/defaults.json', self.live_repo / 'settings/defaults.json')
        shutil.copyfile(ROOT / 'settings/defaults.json', self.live_repo / 'settings/preferences.json')
        (self.live_repo / 'hypr/.config/hypr').mkdir(parents=True)
        (self.live_repo / 'hypr/.config/hypr/kanso-settings.conf').write_text('# base\n', encoding='utf-8')
        (self.live_repo / 'plymouth/themes/zen-transition').mkdir(parents=True)
        (self.live_repo / 'plymouth/themes/zen-transition/loading-000.png').write_bytes(b'tracked-base-png')
        (self.live_repo / 'tests').mkdir()
        (self.live_repo / 'tests/test_sample_schema.py').write_text(
            "self.assertEqual(data['schema_version'], 8)\n",
            encoding='utf-8',
        )
        (self.live_repo / 'CHANGELOG.md').write_text(
            '# Development history\n\n## [Unreleased]\n\n- Base item.\n\n## [0.1.0-dev.1] - 2026-10-03\n',
            encoding='utf-8',
        )

        # Set up ~/.config/hypr symlink pointing to live_repo
        hypr_cfg = self.home / '.config/hypr'
        hypr_cfg.mkdir(parents=True)
        os.symlink(
            os.path.relpath(self.live_repo / 'hypr/.config/hypr/kanso-settings.conf', hypr_cfg),
            hypr_cfg / 'kanso-settings.conf',
        )

        _git(self.live_repo, 'add', '.')
        _git(self.live_repo, 'commit', '-m', 'Initial base')

    def test_integrate_and_rollback_preserve_disjoint_code_edits(self):
        work = desktop_branch.create_worktree('preserve-edits', home=self.home)
        task = Path(work['worktree'])
        (task/'feature.txt').write_text('feature\n')
        _git(task, 'add', 'feature.txt'); _git(task, 'commit', '-m', 'Feature')
        local = self.live_repo/'scripts/desktop_paths.py'
        local.write_text(local.read_text() + '\n# user edit\n')
        original = local.read_bytes()
        with patch.object(desktop_branch, 'activate_live_desktop', return_value={'errors': []}):
            desktop_branch.integrate_branch(work['branch'], home=self.home)
            self.assertEqual(local.read_bytes(), original)
            desktop_branch.rollback_integration(home=self.home)
        self.assertEqual(local.read_bytes(), original)
        self.assertFalse((self.live_repo/'feature.txt').exists())

    def test_integrate_refuses_overlapping_code_edits(self):
        work = desktop_branch.create_worktree('overlap-edits', home=self.home)
        task = Path(work['worktree'])
        target = task/'scripts/desktop_paths.py'
        target.write_text(target.read_text() + '\n# task edit\n')
        _git(task, 'add', 'scripts/desktop_paths.py'); _git(task, 'commit', '-m', 'Feature')
        local = self.live_repo/'scripts/desktop_paths.py'
        local.write_text(local.read_text() + '\n# user edit\n')
        original = local.read_bytes()
        with self.assertRaisesRegex(desktop_branch.BranchWorkflowError, 'overlaps'):
            desktop_branch.integrate_branch(work['branch'], home=self.home)
        self.assertEqual(local.read_bytes(), original)

    def test_separates_runtime_generated_files_from_code_changes(self) -> None:
        (self.live_repo / 'hypr/.config/hypr/kanso-settings.conf').write_text('# dirty runtime\n', encoding='utf-8')
        (self.live_repo / 'plymouth/themes/zen-transition/frame-001.png').write_bytes(b'png')
        (self.live_repo / 'scripts/new_feature.py').write_text('VALUE = 1\n', encoding='utf-8')

        code_changes, runtime_changes = desktop_branch.working_tree_changes(self.live_repo)
        self.assertEqual(['scripts/new_feature.py'], code_changes)
        self.assertIn('hypr/.config/hypr/kanso-settings.conf', runtime_changes)
        self.assertTrue(any(p.startswith('plymouth/themes/zen-transition/') for p in runtime_changes))

    def test_diff_aware_activation_skips_docs_only_and_targets_specific_services(self) -> None:
        plan_docs = desktop_branch.affected_services_for_paths({'docs/validation/report.md', 'tests/test_foo.py', 'CHANGELOG.md'})
        self.assertFalse(any(plan_docs.values()))

        plan_shell = desktop_branch.affected_services_for_paths({'native/shell/src/main.rs', 'scripts/companion.py'})
        self.assertTrue(plan_shell['kanso-shell.service'])
        self.assertTrue(plan_shell['kanso-switcher.service'])
        self.assertTrue(plan_shell['settings_app'])
        self.assertFalse(plan_shell['kanso-speech.service'])
        self.assertFalse(plan_shell['kanso-launcher.service'])

        plan_speech = desktop_branch.affected_services_for_paths({'scripts/speech_service.py'})
        self.assertTrue(plan_speech['kanso-speech.service'])
        self.assertFalse(plan_speech['kanso-shell.service'])
        self.assertFalse(plan_speech['kanso-switcher.service'])

    def test_preview_restores_new_hyprland_links_across_preview_switches(self) -> None:
        first = desktop_branch.create_worktree('preview-first', home=self.home)
        second = desktop_branch.create_worktree('preview-second', home=self.home)
        first_path, second_path = Path(first['worktree']), Path(second['worktree'])
        for path, name in ((first_path, 'hyprland.lua'), (second_path, 'other.lua')):
            (path / 'hypr/.config/hypr' / name).write_text('-- preview\n')
            _git(path, 'add', 'hypr/.config/hypr/' + name)
            if path == second_path:
                (path / 'hypr/.config/hypr/hyprland.conf').write_text('# legacy preview\n')
                _git(path, 'add', 'hypr/.config/hypr/hyprland.conf')
            _git(path, 'commit', '-m', 'Add preview config')
        config = self.home / '.config/hypr'
        original = os.readlink(config / 'kanso-settings.conf')
        desktop_branch.try_worktree(first['branch'], home=self.home)
        self.assertTrue((config / 'hyprland.lua').is_symlink())
        desktop_branch.try_worktree(second['branch'], home=self.home)
        self.assertTrue((config / 'other.lua').is_symlink())
        self.assertFalse((config / 'hyprland.lua').exists())
        self.assertTrue((config / 'hyprland.conf').is_symlink())
        desktop_branch.stop_try_worktree(home=self.home)
        self.assertFalse((config / 'hyprland.lua').is_symlink())
        self.assertFalse((config / 'other.lua').is_symlink())
        self.assertFalse((config / 'hyprland.conf').is_symlink())
        self.assertEqual(os.readlink(config / 'kanso-settings.conf'), original)
        self.assertEqual(self.source_link.resolve(), self.live_repo.resolve())

    def test_preview_refuses_to_overwrite_unowned_config_file(self) -> None:
        preview = desktop_branch.create_worktree('preview-config', home=self.home)
        repo = Path(preview['worktree'])
        (repo / 'hypr/.config/hypr/hyprland.lua').write_text('-- preview\n')
        _git(repo, 'add', 'hypr/.config/hypr/hyprland.lua')
        _git(repo, 'commit', '-m', 'Add preview config')
        existing = self.home / '.config/hypr/hyprland.lua'
        existing.write_text('-- personal config\n')
        with self.assertRaises(desktop_branch.BranchWorkflowError):
            desktop_branch.try_worktree(preview['branch'], home=self.home)
        self.assertEqual(existing.read_text(), '-- personal config\n')
        self.assertEqual(self.source_link.resolve(), self.live_repo.resolve())

    def test_preview_temporarily_hides_other_config_language_and_restores_link(self) -> None:
        preview = desktop_branch.create_worktree('legacy-preview', home=self.home)
        repo = Path(preview['worktree'])
        (repo / 'hypr/.config/hypr/hyprland.conf').write_text('# legacy\n')
        _git(repo, 'add', 'hypr/.config/hypr/hyprland.conf')
        _git(repo, 'commit', '-m', 'Add legacy config')
        existing = self.home / '.config/hypr/hyprland.lua'
        existing.symlink_to('/tmp/personal-hyprland.lua')
        desktop_branch.try_worktree(preview['branch'], home=self.home)
        self.assertFalse(existing.is_symlink())
        desktop_branch.stop_try_worktree(home=self.home)
        self.assertEqual(os.readlink(existing), '/tmp/personal-hyprland.lua')

    def test_preview_migrates_personal_chords_and_refuses_unhandled_config_changes(self) -> None:
        from settings_shortcuts import _legacy_bindings
        old = self.live_repo / 'hypr/.config/hypr/hyprland.conf'
        old.write_text('bind = SUPER, F, exec, terminal\n')
        _git(self.live_repo, 'add', 'hypr/.config/hypr/hyprland.conf')
        _git(self.live_repo, 'commit', '-m', 'Legacy configuration')
        identity = next(iter(_legacy_bindings(self.live_repo)[1]))
        preview = desktop_branch.create_worktree('lua-shortcuts', home=self.home)
        target = Path(preview['worktree']) / 'hypr/.config/hypr/hyprland.lua'
        target.write_text(f'hl.bind("SUPER + F", hl.dsp.exec_cmd("terminal"), {{ ["description"] = "kanso:{identity}" }})\n')
        old.write_text('bind = CTRL, G, exec, terminal\n')
        desktop_branch.migrate_legacy_preview_shortcuts(self.live_repo, Path(preview['worktree']))
        self.assertIn('"CTRL + G"', target.read_text())
        self.assertEqual(old.read_text(), 'bind = CTRL, G, exec, terminal\n')
        old.write_text('bind = CTRL, G, exec, terminal\ninput:foo = 1\n')
        with self.assertRaises(desktop_branch.BranchWorkflowError):
            desktop_branch.migrate_legacy_preview_shortcuts(self.live_repo, Path(preview['worktree']))
        self.assertIn('input:foo = 1', old.read_text())

    def test_full_try_preview_and_parallel_integration_preserve_artwork_and_support_task_rollback(self) -> None:
        # 1. Create a task worktree (Agent B) before Agent A commits to live_repo
        wt_info = desktop_branch.create_worktree('speech-feature', home=self.home)
        wt_path = Path(wt_info['worktree'])

        # 2. Agent A commits a change on live_repo including CURRENT_SCHEMA test migration
        (self.live_repo / 'CHANGELOG.md').write_text(
            '# Development history\n\n## [Unreleased]\n\n- Agent A shell improvement.\n\n- Base item.\n\n## [0.1.0-dev.1] - 2026-10-03\n',
            encoding='utf-8',
        )
        (self.live_repo / 'tests/test_sample_schema.py').write_text(
            "self.assertEqual(data['schema_version'], CURRENT_SCHEMA)\n",
            encoding='utf-8',
        )
        defaults_a = json.loads((self.live_repo / 'settings/defaults.json').read_text(encoding='utf-8'))
        defaults_a.setdefault('shell', {})['agent_a_flag'] = True
        (self.live_repo / 'settings/defaults.json').write_text(json.dumps(defaults_a, indent=2) + '\n', encoding='utf-8')
        (self.live_repo / 'scripts/agent_a.py').write_text('AGENT_A = True\n', encoding='utf-8')
        _git(self.live_repo, 'add', '.')
        _git(self.live_repo, 'commit', '-m', 'Agent A commit')
        head_after_a = _git(self.live_repo, 'rev-parse', 'HEAD')

        # 3. User customizes live preferences and generated artwork in live_repo
        user_prefs = json.loads((self.live_repo / 'settings/preferences.json').read_text(encoding='utf-8'))
        user_prefs['appearance']['mode'] = 'dark'
        user_prefs['appearance']['text_scale'] = 1.24
        (self.live_repo / 'settings/preferences.json').write_text(json.dumps(user_prefs, indent=4) + '\n', encoding='utf-8')
        (self.live_repo / 'hypr/.config/hypr/kanso-settings.conf').write_text('# dirty runtime config\n', encoding='utf-8')
        (self.live_repo / 'plymouth/themes/zen-transition/loading-000.png').write_bytes(b'custom-user-artwork-bytes')

        # 4. Agent B commits in its worktree (touching CHANGELOG.md, defaults.json, and literal schema int in test)
        (wt_path / 'CHANGELOG.md').write_text(
            '# Development history\n\n## [Unreleased]\n\n- Agent B speech feature.\n\n- Base item.\n\n## [0.1.0-dev.1] - 2026-10-03\n',
            encoding='utf-8',
        )
        (wt_path / 'tests/test_sample_schema.py').write_text(
            "self.assertEqual(data['schema_version'], 9)\n",
            encoding='utf-8',
        )
        defaults_b = json.loads((wt_path / 'settings/defaults.json').read_text(encoding='utf-8'))
        defaults_b.setdefault('speech', {})['agent_b_flag'] = 'fast'
        (wt_path / 'settings/defaults.json').write_text(json.dumps(defaults_b, indent=2) + '\n', encoding='utf-8')
        (wt_path / 'scripts/agent_b.py').write_text('AGENT_B = True\n', encoding='utf-8')
        _git(wt_path, 'add', 'CHANGELOG.md', 'tests/test_sample_schema.py', 'settings/defaults.json', 'scripts/agent_b.py')
        _git(wt_path, 'commit', '-m', 'Agent B commit')

        # 5. Full desktop preview (`try_worktree`) switches runtime source to wt_path and `stop_try_worktree` restores it
        try_res = desktop_branch.try_worktree(wt_info['branch'], home=self.home)
        self.assertTrue(try_res['ready_to_test'])
        self.assertEqual(wt_path.resolve(), self.source_link.resolve())
        self.assertEqual(
            b'custom-user-artwork-bytes',
            (wt_path / 'plymouth/themes/zen-transition/loading-000.png').read_bytes(),
        )
        # Even while preview is active, active_desktop_repo() still returns the primary live_repo
        self.assertEqual(self.live_repo.resolve(), desktop_branch.active_desktop_repo(self.home))

        stop_res = desktop_branch.stop_try_worktree(home=self.home)
        self.assertEqual(str(self.live_repo.resolve()), stop_res['restored_live_desktop'])
        self.assertEqual(self.live_repo.resolve(), self.source_link.resolve())

        # 6. Integrate Agent B's worktree into live_repo
        receipt1 = desktop_branch.integrate_branch(wt_info['branch'], home=self.home)
        self.assertTrue(receipt1['ready_to_test'])
        self.assertIn('timings_ms', receipt1)
        self.assertTrue((self.live_repo / 'scripts/agent_a.py').is_file())
        self.assertTrue((self.live_repo / 'scripts/agent_b.py').is_file())

        # Artwork and user preferences were transactionally preserved without external backup scripts
        self.assertEqual(
            b'custom-user-artwork-bytes',
            (self.live_repo / 'plymouth/themes/zen-transition/loading-000.png').read_bytes(),
        )
        live_prefs_after = json.loads((self.live_repo / 'settings/preferences.json').read_text(encoding='utf-8'))
        self.assertEqual('dark', live_prefs_after['appearance']['mode'])
        self.assertEqual(1.24, live_prefs_after['appearance']['text_scale'])

        # Schema test conflict was auto-resolved in favor of CURRENT_SCHEMA
        self.assertIn(
            'CURRENT_SCHEMA',
            (self.live_repo / 'tests/test_sample_schema.py').read_text(encoding='utf-8'),
        )

        # 7. Follow-up docs-only commit on Agent B's branch integrates with no unnecessary runtime reset
        (wt_path / 'docs').mkdir(exist_ok=True)
        (wt_path / 'docs/report.md').write_text('# Validation\n', encoding='utf-8')
        _git(wt_path, 'add', 'docs/report.md')
        _git(wt_path, 'commit', '-m', 'Add validation docs')

        receipt2 = desktop_branch.integrate_branch(wt_info['branch'], home=self.home)
        self.assertFalse(receipt2['production_code_changed'])
        self.assertEqual('no production code changed', receipt2['activation'].get('skipped_reason'))
        self.assertEqual(head_after_a, receipt2['task_base_head'])

        # 8. Plain `rollback_integration()` rolls back the entire task (both commits) to head_after_a
        rb = desktop_branch.rollback_integration(home=self.home)
        self.assertEqual(head_after_a[:7], rb['restored_head'])
        self.assertFalse((self.live_repo / 'scripts/agent_b.py').exists())
        self.assertFalse((self.live_repo / 'docs/report.md').exists())
        self.assertEqual(
            b'custom-user-artwork-bytes',
            (self.live_repo / 'plymouth/themes/zen-transition/loading-000.png').read_bytes(),
        )

    def test_activate_live_desktop_relinks_kanso_stow_targets_from_dangling_links(self) -> None:
        (self.live_repo / 'kanso/.config/systemd/user').mkdir(parents=True)
        (self.live_repo / 'kanso/.config/systemd/user/kanso-shell.service').write_text('[Unit]\n', encoding='utf-8')
        (self.live_repo / 'kanso/.config/systemd/user/kanso-backup.timer').write_text('[Timer]\n', encoding='utf-8')
        (self.live_repo / 'kanso/.local/bin').mkdir(parents=True)
        (self.live_repo / 'kanso/.local/bin/kanso').write_text('#!/usr/bin/env bash\n', encoding='utf-8')
        (self.live_repo / 'kanso/.local/share/applications').mkdir(parents=True)
        (self.live_repo / 'kanso/.local/share/applications/org.kanso_os.Store.desktop').write_text('[Desktop Entry]\n', encoding='utf-8')
        (self.live_repo / 'kanso/.local/share/icons/hicolor/scalable/apps').mkdir(parents=True)
        (self.live_repo / 'kanso/.local/share/icons/hicolor/scalable/apps/org.kanso_os.Backup.svg').write_text('<svg/>\n', encoding='utf-8')

        # Seed dangling symlinks pointing at a removed legacy package directory
        for rel in (
            '.config/systemd/user/kanso-shell.service',
            '.config/systemd/user/kanso-backup.timer',
            '.local/bin/kanso',
            '.local/share/applications/org.kanso_os.Store.desktop',
            '.local/share/icons/hicolor/scalable/apps/org.kanso_os.Backup.svg',
        ):
            link = self.home / rel
            link.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(self.live_repo / 'legacy-pkg' / rel, link)

        result = desktop_branch.activate_live_desktop(
            self.live_repo,
            home=self.home,
            changed_files={'kanso/.config/systemd/user/kanso-shell.service', 'kanso/.local/bin/kanso'},
        )
        self.assertEqual([], result['errors'])
        self.assertIn('kanso-shell.service', result['linked_units'])
        self.assertIn('kanso-backup.timer', result['linked_units'])
        self.assertEqual(
            (self.home / '.config/systemd/user/kanso-shell.service').resolve(),
            (self.live_repo / 'kanso/.config/systemd/user/kanso-shell.service').resolve(),
        )
        self.assertEqual(
            (self.home / '.local/bin/kanso').resolve(),
            (self.live_repo / 'kanso/.local/bin/kanso').resolve(),
        )
        self.assertEqual(
            (self.home / '.local/share/applications/org.kanso_os.Store.desktop').resolve(),
            (self.live_repo / 'kanso/.local/share/applications/org.kanso_os.Store.desktop').resolve(),
        )
        self.assertEqual(
            (self.home / '.local/share/icons/hicolor/scalable/apps/org.kanso_os.Backup.svg').resolve(),
            (self.live_repo / 'kanso/.local/share/icons/hicolor/scalable/apps/org.kanso_os.Backup.svg').resolve(),
        )


if __name__ == '__main__':
    unittest.main()
