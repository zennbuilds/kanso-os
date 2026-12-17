"""Release identity and required test gates fail on incomplete evidence."""
from contextlib import redirect_stdout, redirect_stderr
import io
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import project_metadata
import run_tests


class MetadataTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repo = Path(temporary.name)
        (self.repo / 'settings').mkdir()
        for name in ('defaults.json', 'preferences.json'):
            shutil.copyfile(ROOT / 'settings/defaults.json', self.repo / 'settings' / name)
        (self.repo / 'VERSION').write_text('0.1.0-dev.1\n')
        (self.repo / 'CHANGELOG.md').write_text('## [Unreleased]\n\n## [0.1.0-dev.1] - 2026-10-03\n')
        (self.repo / 'docs').mkdir(exist_ok=True)
        shutil.copyfile(ROOT / 'docs/RELEASES.md', self.repo / 'docs/RELEASES.md')

    def test_source_archive_has_version_without_claiming_a_commit(self):
        info = project_metadata.identity(self.repo)
        self.assertEqual('0.1.0-dev.1', info['version'])
        self.assertIsNone(info['revision'])
        self.assertIsNone(info['dirty'])
        project_metadata.check(self.repo)

    def test_missing_or_duplicate_milestone_fails(self):
        for notes in ('## [Unreleased]\n', '## [Unreleased]\n## [0.1.0-dev.1]\n',
                      '## [Unreleased]\n## [0.1.0-dev.1] - 2026-10-03\n## [0.1.0-dev.1] - 2026-10-04\n'):
            (self.repo / 'CHANGELOG.md').write_text(notes)
            with self.assertRaises(ValueError):
                project_metadata.check(self.repo)

    def test_future_preferences_or_stale_factory_schema_fails(self):
        for name in ('preferences.json', 'defaults.json'):
            path = self.repo / 'settings' / name
            original = path.read_text()
            data = json.loads(original)
            data['schema_version'] = 900
            path.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                project_metadata.check(self.repo)
            path.write_text(original)

    def test_release_docs_must_document_every_schema_transition(self):
        from settings_schema import CURRENT_SCHEMA

        path = self.repo / 'docs/RELEASES.md'
        original = path.read_text()
        path.write_text(original.replace(f'`{CURRENT_SCHEMA - 1} → {CURRENT_SCHEMA}`', 'documented elsewhere'))
        with self.assertRaises(ValueError):
            project_metadata.check(self.repo)
        path.write_text(original)

    def test_readme_theme_list_matches_builtin_themes(self):
        from theme_engine import BUILTINS, RETIRED_THEMES

        readme = (ROOT / 'README.md').read_text(encoding='utf-8')
        for theme_id in BUILTINS:
            if theme_id == 'liquid_glass':
                continue  # legacy, deliberately not offered in the picker
            self.assertIn(f'`{theme_id}`', readme)
        for theme_id in RETIRED_THEMES:
            self.assertNotIn(f'- `{theme_id}`', readme)

    def test_version_rejects_ambiguous_or_malformed_values(self):
        for value in ('latest', '1.0', '01.0.0', '0.1.0-dev.01', '0.1.0\n0.2.0'):
            (self.repo / 'VERSION').write_text(value)
            with self.assertRaises(ValueError):
                project_metadata.version(self.repo)


class RequiredTests(unittest.TestCase):
    def invoke(self, case):
        suite = unittest.TestSuite([case])
        with patch.object(unittest.defaultTestLoader, 'discover', return_value=suite), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return run_tests.run()

    def test_skipped_test_is_a_failed_gate(self):
        class Skipped(unittest.TestCase):
            def runTest(self):
                self.skipTest('missing dependency')
        self.assertEqual(1, self.invoke(Skipped()))

    def test_passed_and_failed_tests_have_correct_exit_status(self):
        class Pass(unittest.TestCase):
            def runTest(self):
                self.assertTrue(True)
        class Fail(unittest.TestCase):
            def runTest(self):
                self.fail('real failure')
        self.assertEqual(0, self.invoke(Pass()))
        self.assertEqual(1, self.invoke(Fail()))

    def test_empty_selection_fails(self):
        with patch.object(unittest.defaultTestLoader, 'discover', return_value=unittest.TestSuite()), redirect_stderr(io.StringIO()):
            self.assertEqual(1, run_tests.run('missing*.py'))

    def test_check_dockerfile_vendors_without_copying_rust_sources(self):
        dockerfile = (ROOT / 'scripts/ci/Dockerfile').read_text(encoding='utf-8')
        self.assertIn('native/shell/Cargo.toml', dockerfile)
        self.assertIn('native/shell/Cargo.lock', dockerfile)
        self.assertNotIn('native/shell/src', dockerfile)


if __name__ == '__main__':
    unittest.main()
