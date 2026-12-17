"""Power-transition direct routing and sleep capability fallbacks without power actions."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "scripts"
sys.path.insert(0, str(SCRIPTS))

from gtk_menu import power_entries


class PowerTransitionTests(unittest.TestCase):
    def test_gtk_power_rows_route_every_power_action_through_wrapper(self):
        entries = {entry.name: entry for entry in power_entries(Path("/tmp/state"), SCRIPTS)}
        expected = {
            "Suspend": "suspend",
            "Hibernate": "hibernate",
            "Reboot": "reboot",
            "Shutdown": "shutdown",
        }
        for name, action in expected.items():
            with self.subTest(name=name):
                self.assertEqual(entries[name].command, (str(SCRIPTS / "power_transition.sh"), action))

    def test_dry_run_lists_direct_power_commands_without_overlay(self):
        expected = {
            "suspend": "systemctl suspend",
            "hibernate": f"{SCRIPTS}/sleep_laptop.sh hibernate",
            "reboot": "systemctl reboot",
            "shutdown": "systemctl poweroff",
        }
        for action, command in expected.items():
            with self.subTest(action=action):
                result = subprocess.run(
                    [str(SCRIPTS / "power_transition.sh"), "--dry-run", action],
                    check=False,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(result.returncode, 0)
                self.assertIn(f"action={action}\n", result.stdout)
                self.assertIn(command, result.stdout)
                self.assertNotIn("transition_overlay", result.stdout)

    def test_unknown_action_is_rejected_before_startup(self):
        result = subprocess.run(
            [str(SCRIPTS / "power_transition.sh"), "--dry-run", "power-cycle"],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("Unknown power action", result.stderr)

    def sleep_stub_environment(self, root: Path, capability: str, systemctl_status: str = "0") -> dict[str, str]:
        fake_bin = root / "bin"
        fake_bin.mkdir()
        log = root / "calls.log"
        busctl = fake_bin / "busctl"
        busctl.write_text(
            "#!/usr/bin/env bash\n"
            "printf 'busctl:%s\\n' \"$*\" >> \"$CALL_LOG\"\n"
            "case \"$*\" in\n"
            "  *CanHibernate*) printf 's \\\"%s\\\"\\n' \"$SLEEP_CAPABILITY\" ;;\n"
            "  *CanSuspendThenHibernate*) printf 's \\\"%s\\\"\\n' \"$SLEEP_CAPABILITY\" ;;\n"
            "  *) exit 3 ;;\n"
            "esac\n",
            encoding="utf-8",
        )
        systemctl = fake_bin / "systemctl"
        systemctl.write_text(
            "#!/usr/bin/env bash\n"
            "printf 'systemctl:%s\\n' \"$*\" >> \"$CALL_LOG\"\n"
            "exit \"$SYSTEMCTL_STATUS\"\n",
            encoding="utf-8",
        )
        notify = fake_bin / "notify-send"
        notify.write_text(
            "#!/usr/bin/env bash\nprintf 'notify:%s\\n' \"$*\" >> \"$CALL_LOG\"\n",
            encoding="utf-8",
        )
        for path in (busctl, systemctl, notify):
            path.chmod(0o755)
        return {
            **os.environ,
            "PATH": f"{fake_bin}:{os.environ['PATH']}",
            "CALL_LOG": str(log),
            "SLEEP_CAPABILITY": capability,
            "SYSTEMCTL_STATUS": systemctl_status,
            "CALL_LOG_PATH": str(log),
        }

    def run_sleep_wrapper(self, root: Path, action: str, capability: str) -> tuple[subprocess.CompletedProcess[str], str]:
        environment = self.sleep_stub_environment(root, capability)
        result = subprocess.run(
            [str(SCRIPTS / "sleep_laptop.sh"), action],
            check=False,
            capture_output=True,
            text=True,
            env=environment,
        )
        return result, Path(environment["CALL_LOG_PATH"]).read_text(encoding="utf-8")

    def test_power_transition_executes_direct_systemctl_commands(self):
        for action, expected in (("suspend", "systemctl:suspend"), ("reboot", "systemctl:reboot"), ("shutdown", "systemctl:poweroff")):
            with self.subTest(action=action), tempfile.TemporaryDirectory() as temporary:
                env = self.sleep_stub_environment(Path(temporary), "yes")
                result = subprocess.run(
                    [str(SCRIPTS / "power_transition.sh"), action],
                    check=False,
                    capture_output=True,
                    text=True,
                    env=env,
                )
                self.assertEqual(result.returncode, 0)
                calls = Path(env["CALL_LOG_PATH"]).read_text(encoding="utf-8")
                self.assertIn(expected, calls)

    def test_hibernate_capability_yes_reaches_systemctl(self):
        with tempfile.TemporaryDirectory() as temporary:
            result, calls = self.run_sleep_wrapper(Path(temporary), "hibernate", "yes")
        self.assertEqual(result.returncode, 0)
        self.assertIn("systemctl:hibernate", calls)
        self.assertNotIn("notify:", calls)

    def test_hibernate_capability_no_keeps_existing_failure_fallback(self):
        with tempfile.TemporaryDirectory() as temporary:
            result, calls = self.run_sleep_wrapper(Path(temporary), "hibernate", "no")
        self.assertEqual(result.returncode, 1)
        self.assertIn("notify:", calls)
        self.assertNotIn("systemctl:", calls)

    def test_default_sleep_fallback_still_uses_suspend(self):
        with tempfile.TemporaryDirectory() as temporary:
            result, calls = self.run_sleep_wrapper(Path(temporary), "suspend-then-hibernate", "no")
        self.assertEqual(result.returncode, 0)
        self.assertIn("systemctl:suspend", calls)
        self.assertNotIn("systemctl:suspend-then-hibernate", calls)


if __name__ == "__main__":
    unittest.main()
