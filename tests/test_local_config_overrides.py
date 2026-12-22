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
        self.assertIn('/run/spice-vdagentd/spice-vdagent-sock', text)
        self.assertIn('exec spice-vdagent', text)

    def test_zshrc_sources_optional_local_override_and_has_valid_syntax(self):
        zshrc = ROOT / "configs/zsh/.zshrc"
        text = zshrc.read_text(encoding="utf-8")
        self.assertIn('"$HOME/.zshrc.local"', text)
        if shutil.which("zsh"):
            proc = subprocess.run(["zsh", "-n", str(zshrc)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_nvim_ships_stock_lazyvim_starter_pinned_with_only_kanso_overlay(self):
        overlay = sorted(
            str(p.relative_to(ROOT / "configs/nvim/.config/nvim"))
            for p in (ROOT / "configs/nvim/.config/nvim").rglob("*")
            if p.is_file()
        )
        self.assertEqual(
            overlay,
            ["colors/kanso-generated.lua", "lua/plugins/kanso-theme.lua", "lua/plugins/treesitter.lua"],
        )
        pkgbuild = (ROOT / "packaging/kanso/kanso-defaults/PKGBUILD").read_text(encoding="utf-8")
        self.assertRegex(pkgbuild, r"_lazyvim_starter_rev=[0-9a-f]{40}\n")
        self.assertIn("https://github.com/LazyVim/starter/archive/${_lazyvim_starter_rev}.tar.gz", pkgbuild)
        self.assertRegex(pkgbuild, r"sha256sums=\('[0-9a-f]{64}'\)")

    def test_nvim_treesitter_skips_auto_install_without_c_compiler(self):
        plugin = ROOT / "configs/nvim/.config/nvim/lua/plugins/treesitter.lua"
        self.assertTrue(plugin.is_file())
        nvim = shutil.which("nvim")
        self.assertIsNotNone(nvim, "nvim is required to validate Neovim plugin specs (install packages/dev-arch.txt)")
        probe = (
            f"local spec = dofile({plugin.as_posix()!r}); "
            "if #spec == 0 then io.write('enabled') else "
            "local opts = { ensure_installed = { 'lua', 'markdown' } }; "
            "spec[1].opts(spec[1], opts); "
            "io.write('count=' .. #opts.ensure_installed .. ',build=' .. type(spec[1].build)) end"
        )
        no_cc = subprocess.run(
            [nvim, "--headless", "-u", "NONE", "-c", f"lua {probe}", "-c", "qa!"],
            env={"PATH": "", "HOME": "/tmp"},
            capture_output=True,
            text=True,
        )
        self.assertEqual(no_cc.returncode, 0, no_cc.stderr)
        self.assertEqual(no_cc.stdout, "count=0,build=function")

        with_cc = subprocess.run(
            [nvim, "--headless", "-u", "NONE", "-c", f"lua {probe}", "-c", "qa!"],
            env={"PATH": "", "HOME": "/tmp", "CC": "cc"},
            capture_output=True,
            text=True,
        )
        self.assertEqual(with_cc.returncode, 0, with_cc.stderr)
        self.assertEqual(with_cc.stdout, "enabled")

    def test_gitignore_excludes_local_state_and_build_outputs(self):
        gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("settings/preferences.json", gitignore)
        self.assertIn("dist/", gitignore)


if __name__ == "__main__":
    unittest.main()
