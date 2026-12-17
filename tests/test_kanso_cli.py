"""Regression tests for the unified `kanso` CLI (status, doctor, version, theme)."""
from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import kanso_cli  # noqa: E402
from settings_schema import CURRENT_SCHEMA  # noqa: E402


class KansoUnifiedCliTests(unittest.TestCase):
    def _run_cli(self, argv: list[str], env: dict[str, str] | None = None) -> tuple[int, str]:
        buf = io.StringIO()
        with patch.dict(os.environ, env or {}, clear=False):
            with redirect_stdout(buf):
                code = kanso_cli.main(argv)
        return code, buf.getvalue()

    def test_version_json_reports_current_schema(self):
        code, out = self._run_cli(["version", "--json"])
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data["schema_version"], CURRENT_SCHEMA)
        self.assertEqual(data["install_mode"], "checkout")
        self.assertTrue(data["version"])

    def test_theme_list_discovers_builtin_and_custom_user_themes(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            custom = state / "kanso" / "themes" / "my_custom_theme"
            custom.mkdir(parents=True)
            (custom / "palette.toml").write_text("[styling.palette]\nfg = '#ffffff'\n", encoding="utf-8")
            (state / "kanso" / "active-theme").write_text("my_custom_theme\n", encoding="utf-8")

            code, out = self._run_cli(["theme", "list", "--json"], env={"XDG_STATE_HOME": str(state)})
            self.assertEqual(code, 0)
            themes = json.loads(out)["themes"]
            by_id = {t["id"]: t for t in themes}
            self.assertIn("sea_glass", by_id)
            self.assertEqual(by_id["sea_glass"]["source"], "builtin")
            self.assertIn("my_custom_theme", by_id)
            self.assertEqual(by_id["my_custom_theme"]["source"], "user")
            self.assertTrue(by_id["my_custom_theme"]["active"])

    def test_status_json_summarizes_active_theme_and_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            kanso_state = state / "kanso"
            kanso_state.mkdir(parents=True)
            (kanso_state / "active-theme").write_text("dot_mono\n", encoding="utf-8")
            (kanso_state / "appearance-mode").write_text("light\n", encoding="utf-8")

            with patch.object(kanso_cli, "_service_states", return_value={"kanso-shell.service": "active"}):
                code, out = self._run_cli(["status", "--json"], env={"XDG_STATE_HOME": str(state)})
            self.assertEqual(code, 0)
            data = json.loads(out)
            self.assertEqual(data["theme"]["active"], "dot_mono")
            self.assertEqual(data["theme"]["mode"], "light")
            self.assertEqual(data["services"]["kanso-shell.service"], "active")

    def test_doctor_flags_missing_gtk_icon_theme_and_missing_active_theme(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "config"
            state = root / "state"
            (cfg / "gtk-4.0").mkdir(parents=True)
            (cfg / "gtk-4.0" / "settings.ini").write_text(
                "[Settings]\ngtk-icon-theme-name=NonExistentPack\n",
                encoding="utf-8",
            )
            (state / "kanso").mkdir(parents=True)
            (state / "kanso" / "active-theme").write_text("ghost_theme\n", encoding="utf-8")

            code, out = self._run_cli(
                ["doctor", "--json"],
                env={"XDG_CONFIG_HOME": str(cfg), "XDG_STATE_HOME": str(state), "XDG_DATA_HOME": str(root / "data")},
            )
            self.assertEqual(code, 1)
            payload = json.loads(out)
            self.assertFalse(payload["ok"])
            by_check = {c["check"]: c for c in payload["checks"]}
            self.assertEqual(by_check["active_theme"]["status"], "fail")
            self.assertEqual(by_check["gtk-4.0_icons"]["status"], "fail")

    def test_doctor_passes_when_theme_and_adwaita_icons_are_valid(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "config"
            state = root / "state"
            data = root / "data"
            for ver in ("gtk-3.0", "gtk-4.0"):
                (cfg / ver).mkdir(parents=True)
                (cfg / ver / "settings.ini").write_text(
                    "[Settings]\ngtk-icon-theme-name=TestIcons\n",
                    encoding="utf-8",
                )
            (data / "icons" / "TestIcons").mkdir(parents=True)
            (data / "icons" / "TestIcons" / "index.theme").write_text("[Icon Theme]\nName=TestIcons\n", encoding="utf-8")
            (state / "kanso").mkdir(parents=True)
            (state / "kanso" / "active-theme").write_text("sea_glass\n", encoding="utf-8")

            code, out = self._run_cli(
                ["doctor", "--json"],
                env={"XDG_CONFIG_HOME": str(cfg), "XDG_STATE_HOME": str(state), "XDG_DATA_HOME": str(data)},
            )
            self.assertEqual(code, 0)
            payload = json.loads(out)
            self.assertTrue(payload["ok"])


if __name__ == "__main__":
    unittest.main()
