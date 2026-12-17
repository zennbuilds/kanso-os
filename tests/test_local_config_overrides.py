"""Regression tests for per-machine local config overrides and clean repo state."""

from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]


class LocalConfigOverridesTests(unittest.TestCase):
    def test_hyprland_sources_optional_local_override_and_matches_picker_sizes(self):
        text = (ROOT / "configs/hypr/.config/hypr/hyprland.lua").read_text(encoding="utf-8")
        self.assertIn('["size"] = { 940, 636 }', text)
        self.assertIn('["size"] = { 456, 480 }', text)
        self.assertIn('/.config/hypr/hyprland-local.lua', text)
        self.assertIn('dofile(local_hypr)', text)

    def test_zshrc_sources_optional_local_override_and_has_valid_syntax(self):
        zshrc = ROOT / "configs/zsh/.zshrc"
        text = zshrc.read_text(encoding="utf-8")
        self.assertIn('"$HOME/.zshrc.local"', text)
        if shutil.which("zsh"):
            proc = subprocess.run(["zsh", "-n", str(zshrc)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_nvim_keeps_mutable_state_in_stdpath_state_and_loads_local_options(self):
        lazy_text = (ROOT / "configs/nvim/.config/nvim/lua/config/lazy.lua").read_text(encoding="utf-8")
        self.assertIn('vim.fn.stdpath("state")', lazy_text)
        self.assertIn('vim.g.lazyvim_json', lazy_text)
        self.assertIn('lockfile = lazy_lockfile', lazy_text)

        options_text = (ROOT / "configs/nvim/.config/nvim/lua/config/options.lua").read_text(encoding="utf-8")
        self.assertIn('/lua/config/local.lua', options_text)
        self.assertIn('dofile(local_options)', options_text)

    def test_gitignore_excludes_local_state_and_build_outputs(self):
        gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("settings/preferences.json", gitignore)
        self.assertIn("dist/", gitignore)


if __name__ == "__main__":
    unittest.main()
