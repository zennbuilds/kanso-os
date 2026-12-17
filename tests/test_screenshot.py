"""Native screenshot shim + hotkey wiring contract.

The capture/annotation engine itself is Rust (`kanso-shell --screenshot`,
unit-tested via `make shell-check`); this module verifies the shell-script
shim that hotkeys and external callers still use, the OCR passthrough kept
for Phase 2, and that the Hyprland bindings / Settings shortcut entries
stay aligned with the native actions.
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "screenshot.sh"
import sys
sys.path.insert(0, str(REPO / "scripts"))


class ScreenshotShimTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.log = self.root / "kanso-shell-argv.log"
        self._stub("kanso-shell", f"""#!/bin/sh
printf '%s\\n' "$@" > '{self.log}'
printf '%s' "${{SCREENSHOT_PAYLOAD:-}}"
""")
        self._stub("notify-send", "#!/bin/sh\nexit 0\n")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _stub(self, name: str, source: str) -> Path:
        path = self.bin / name
        path.write_text(source)
        path.chmod(0o755)
        return path

    def run_shim(self, *args: str, env_extra: dict | None = None) -> subprocess.CompletedProcess[str]:
        env = {
            **os.environ,
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "HOME": str(self.root),
            **(env_extra or {}),
        }
        return subprocess.run(
            ["bash", str(SCRIPT), *args],
            env=env,
            capture_output=True,
            text=True,
            timeout=5,
        )

    def delegated_args(self) -> list[str]:
        if not self.log.exists():
            return []
        return self.log.read_text().splitlines()

    def test_region_copy_delegates_to_native_engine(self) -> None:
        result = self.run_shim("region", "copy")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.delegated_args(), ["--screenshot", "region", "copy"])

    def test_monitor_capture_and_region_annotate_delegate(self) -> None:
        self.assertEqual(self.run_shim("monitor", "capture").returncode, 0)
        self.assertEqual(self.delegated_args(), ["--screenshot", "monitor", "capture"])
        self.assertEqual(self.run_shim("region", "annotate").returncode, 0)
        self.assertEqual(self.delegated_args(), ["--screenshot", "region", "annotate"])

    def test_delay_and_extra_args_pass_through(self) -> None:
        result = self.run_shim("monitor", "capture", "--delay", "3")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.delegated_args(),
            ["--screenshot", "monitor", "capture", "--delay", "3"],
        )

    def test_unknown_mode_or_action_never_delegates(self) -> None:
        for args in [("window", "copy"), ("region", "explode")]:
            self.log.unlink(missing_ok=True)
            result = self.run_shim(*args)
            self.assertNotEqual(result.returncode, 0, args)
            self.assertEqual(self.delegated_args(), [], args)

    def test_missing_native_binary_is_a_clean_error(self) -> None:
        env = {
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "HOME": str(self.root),
        }
        # Remove the kanso-shell stub: the shim must fail with a diagnostic,
        # not silently fall back to external tools.
        (self.bin / "kanso-shell").unlink()
        result = subprocess.run(
            ["bash", str(SCRIPT), "region", "copy"],
            env={**os.environ, **env},
            capture_output=True,
            text=True,
            timeout=5,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("kanso-shell binary is unavailable", result.stderr)

    def test_legacy_ocr_action_is_retired(self) -> None:
        # Phase 2: Live Text is native; the shim no longer has an ocr action
        # and must never delegate to the external tool path.
        self.log.unlink(missing_ok=True)
        result = self.run_shim("region", "ocr", "--mode", "math")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unknown action", result.stderr)
        self.assertEqual(self.delegated_args(), [])


class ScreenshotHotkeyWiringTests(unittest.TestCase):
    def test_hyprland_print_binds_use_native_actions_and_keep_ids(self) -> None:
        lua = (REPO / "configs/hypr/.config/hypr/hyprland.lua").read_text(encoding="utf-8")
        expected = {
            '"PRINT"': ("gapplication action org.kanso_os.Shell screenshot\"", "kanso:7f605c9aa19c0d49"),
            '"SUPER + PRINT"': ("gapplication action org.kanso_os.Shell screenshot-monitor\"", "kanso:ebb4bfdf0f7ffa26"),
            '"SHIFT + PRINT"': ("gapplication action org.kanso_os.Shell screenshot-annotate\"", "kanso:b8cd9fa347b5bc7b"),
        }
        for chord, (command, identity) in expected.items():
            line = next((ln for ln in lua.splitlines() if chord in ln), "")
            self.assertIn(command, line, chord)
            self.assertIn(identity, line, chord)

    def test_legacy_ocr_binds_are_retired(self) -> None:
        lua = (REPO / "configs/hypr/.config/hypr/hyprland.lua").read_text(encoding="utf-8")
        self.assertNotIn("MOD5 + PRINT", lua)
        self.assertNotIn("MOD5 + SHIFT + PRINT", lua)
        self.assertNotIn("ocr_screen", lua)
        shim = (REPO / "scripts/screenshot.sh").read_text(encoding="utf-8")
        self.assertNotIn("ocr_screen", shim)
        self.assertNotIn("codebase/vibe", shim)

    def test_no_legacy_external_tools_on_user_screenshot_path(self) -> None:
        lua = (REPO / "configs/hypr/.config/hypr/hyprland.lua").read_text(encoding="utf-8")
        for chord in ('"PRINT"', '"SUPER + PRINT"', '"SHIFT + PRINT"'):
            line = next((ln for ln in lua.splitlines() if chord in ln), "")
            self.assertNotIn("slurp", line)
            self.assertNotIn("satty", line)
            self.assertNotIn("grim", line)

    def test_shortcut_defaults_keep_print_chords(self) -> None:
        defaults = json.loads((REPO / "settings/shortcuts-defaults.json").read_text())
        self.assertEqual(defaults["7f605c9aa19c0d49"], ["", "PRINT"])
        self.assertEqual(defaults["ebb4bfdf0f7ffa26"], ["SUPER", "PRINT"])
        self.assertEqual(defaults["b8cd9fa347b5bc7b"], ["SHIFT", "PRINT"])
        self.assertNotIn("bb28d43f05537c81", defaults)
        self.assertNotIn("8a7ef06916877c5f", defaults)

    def test_settings_shortcut_labels_describe_native_actions(self) -> None:
        from shortcuts import load_shortcuts

        entries = {entry.shortcut: entry for entry in load_shortcuts(REPO)}
        self.assertEqual(entries["Print"].name, "Screenshot")
        self.assertEqual(entries["Print"].detail, "Select a region and copy")
        self.assertEqual(entries["Super + Print"].detail, "Capture the pointer's display")
        self.assertEqual(entries["Shift + Print"].detail, "Select a region and annotate")
        self.assertNotIn("AltGr + Print", entries)


if __name__ == "__main__":
    unittest.main()
