"""Regression tests for kanso_paths resolution across checkout and packaged modes."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kanso_paths  # noqa: E402


class KansoPathsTest(unittest.TestCase):
    def test_checkout_mode_points_into_repo_tree(self) -> None:
        self.assertTrue(kanso_paths.is_checkout(REPO_ROOT))
        self.assertEqual(kanso_paths.defaults_file(REPO_ROOT), REPO_ROOT / "settings/defaults.json")
        self.assertEqual(kanso_paths.preferences_file(REPO_ROOT), REPO_ROOT / "settings/preferences.json")
        self.assertEqual(kanso_paths.themes_dir(REPO_ROOT), REPO_ROOT / "themes")
        self.assertEqual(kanso_paths.wallpapers_dir(REPO_ROOT), REPO_ROOT / "assets/wallpapers")
        self.assertEqual(kanso_paths.hypr_script_prefix(REPO_ROOT), kanso_paths.CHECKOUT_SCRIPT_PREFIX)

    def test_store_import_and_manifest_validation_in_package_layout(self) -> None:
        # Source tests put scripts/system on sys.path, masking a broken
        # installed import. Start with only the packaged scripts available.
        with tempfile.TemporaryDirectory() as tmp:
            lib = Path(tmp) / "lib"
            share = Path(tmp) / "share"
            for d in (lib / "scripts", lib / "libexec", share / "settings", share / "manifests"):
                d.mkdir(parents=True)
            for script in ("kanso_paths.py", "kanso_catalog.py", "kanso_store_backend.py"):
                shutil.copy(SCRIPTS_DIR / script, lib / "scripts")
            shutil.copy(SCRIPTS_DIR / "system/kanso_pkg_helper.py", lib / "libexec")
            shutil.copy(REPO_ROOT / "settings/defaults.json", share / "settings")
            for manifest in ("kokoro.json", "phonon.json"):
                shutil.copy(REPO_ROOT / "packages" / manifest, share / "manifests")
            check = """
import sys
from pathlib import Path
lib, share, catalog = map(Path, sys.argv[1:])
sys.path.insert(0, str(lib / 'scripts'))
import kanso_paths
kanso_paths.DEFAULT_PACKAGED_LIB = lib
kanso_paths.DEFAULT_PACKAGED_SHARE = share
import kanso_store_backend as store
assert Path(store.kanso_pkg_helper.__file__).parent == lib / 'libexec'
assert not kanso_paths.is_checkout(share)
assert kanso_paths.manifest_file('kokoro.json', repo=share) == share / 'manifests/kokoro.json'
errors = store.kanso_catalog.validate_catalog(store.kanso_catalog.load_catalog(catalog), repo_root=lib)
assert not errors, errors
"""
            subprocess.run([sys.executable, "-I", "-c", check, str(lib), str(share),
                            str(REPO_ROOT / "packages/kanso-catalog.json")], check=True)

    def test_packaged_mode_points_into_system_and_xdg_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "xdg-cfg"
            with patch.dict(os.environ, {"KANSO_PACKAGED": "1", "XDG_CONFIG_HOME": str(cfg)}):
                self.assertFalse(kanso_paths.is_checkout())
                self.assertEqual(kanso_paths.share_root(), kanso_paths.DEFAULT_PACKAGED_SHARE)
                self.assertEqual(kanso_paths.lib_root(), kanso_paths.DEFAULT_PACKAGED_LIB)
                self.assertEqual(kanso_paths.defaults_file(), Path("/usr/share/kanso/settings/defaults.json"))
                self.assertEqual(kanso_paths.preferences_file(), cfg / "kanso/preferences.json")
                self.assertEqual(kanso_paths.readable_preferences_file(), Path("/usr/share/kanso/settings/defaults.json"))
                (cfg / "kanso").mkdir(parents=True)
                (cfg / "kanso/preferences.json").write_text("{}", encoding="utf-8")
                self.assertEqual(kanso_paths.readable_preferences_file(), cfg / "kanso/preferences.json")
                self.assertEqual(kanso_paths.themes_dir(), Path("/usr/share/kanso/themes"))
                self.assertEqual(kanso_paths.script_path("desktop_wallpaper.py"), Path("/usr/lib/kanso/scripts/desktop_wallpaper.py"))
                self.assertEqual(kanso_paths.libexec_path("kanso_pkg_helper.py"), Path("/usr/lib/kanso/libexec/kanso_pkg_helper.py"))
                self.assertEqual(
                    kanso_paths.pkexec_argv("kanso_pkg_helper.py", "--status"),
                    ["pkexec", "/usr/lib/kanso/libexec/kanso_pkg_helper.py", "--status"],
                )
                self.assertEqual(kanso_paths.hypr_script_prefix(), kanso_paths.PACKAGED_SCRIPT_PREFIX)


if __name__ == "__main__":
    unittest.main()
