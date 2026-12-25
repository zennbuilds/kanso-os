"""Regression tests for the transactional Kanso OS update engine and migrations."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
SYSTEM_SCRIPTS = SCRIPTS / "system"
for p in (str(SCRIPTS), str(SYSTEM_SCRIPTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

import kanso_migrations  # noqa: E402
import kanso_pkg_helper  # noqa: E402
import kanso_update  # noqa: E402
from settings_schema import CURRENT_SCHEMA  # noqa: E402


@dataclass
class _DiskUsage:
    total: int
    used: int
    free: int


class TestUpdatePreflight(unittest.TestCase):
    def _clean_preflight_env(self, tmp: Path) -> dict:
        root_dir = tmp / "root"
        boot_dir = tmp / "boot"
        proc_dir = tmp / "proc"
        ps_dir = tmp / "power_supply"
        for d in (root_dir, boot_dir, proc_dir, ps_dir):
            d.mkdir(parents=True)
        pacman_conf = tmp / "pacman.conf"
        pacman_conf.write_text(
            "[kanso]\nSigLevel = Required TrustedOnly\nServer = https://raw.githubusercontent.com/zennbuilds/kanso-os/main/$arch\n",
            encoding="utf-8",
        )
        return dict(
            root_path=root_dir,
            boot_path=boot_dir,
            lock_path=tmp / "db.lck",
            proc_root=proc_dir,
            power_supply_root=ps_dir,
            pacman_conf=pacman_conf,
            disk_usage=lambda p: _DiskUsage(100 << 30, 20 << 30, 80 << 30),
        )

    def test_preflight_passes_on_healthy_system(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rep = kanso_update.run_preflight(**self._clean_preflight_env(Path(td)))
            self.assertTrue(rep.ok, rep.checks)
            self.assertTrue(all(c.status == "ok" for c in rep.checks))

    def test_preflight_blocks_low_root_or_boot_space(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = self._clean_preflight_env(Path(td))
            env["disk_usage"] = lambda p: _DiskUsage(
                10 << 30,
                9 << 30,
                (1 << 30) if p == env["root_path"] else (50 << 20),
            )
            rep = kanso_update.run_preflight(**env)
            self.assertFalse(rep.ok)
            failed = {c.name for c in rep.checks if c.status == "fail"}
            self.assertIn("disk_root", failed)
            self.assertIn("disk_boot", failed)

    def test_preflight_blocks_low_discharging_battery_unless_overridden(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = self._clean_preflight_env(Path(td))
            bat = env["power_supply_root"] / "BAT0"
            bat.mkdir()
            (bat / "type").write_text("Battery\n", encoding="utf-8")
            (bat / "capacity").write_text("9\n", encoding="utf-8")
            (bat / "status").write_text("Discharging\n", encoding="utf-8")

            blocked = kanso_update.run_preflight(**env)
            self.assertFalse(blocked.ok)
            self.assertEqual(blocked.battery_pct, 9)
            self.assertFalse(blocked.on_ac_power)

            overridden = kanso_update.run_preflight(**env, allow_low_battery=True)
            self.assertTrue(overridden.ok)

    def test_preflight_distinguishes_active_vs_stale_pacman_lock(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = self._clean_preflight_env(Path(td))
            env["lock_path"].write_text("", encoding="utf-8")

            stale = kanso_update.run_preflight(**env)
            self.assertFalse(stale.ok)
            lock_check = next(c for c in stale.checks if c.name == "pacman_lock")
            self.assertIn("Stale pacman lock", lock_check.detail)

            pid_dir = env["proc_root"] / "12345"
            pid_dir.mkdir()
            (pid_dir / "comm").write_text("pacman\n", encoding="utf-8")
            active = kanso_update.run_preflight(**env)
            self.assertFalse(active.ok)
            lock_check2 = next(c for c in active.checks if c.name == "pacman_lock")
            self.assertIn("PID 12345", lock_check2.detail)

    def test_preflight_rejects_weakened_kanso_siglevel(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = self._clean_preflight_env(Path(td))
            env["pacman_conf"].write_text("[kanso]\nSigLevel = Never\n", encoding="utf-8")
            rep = kanso_update.run_preflight(**env)
            self.assertFalse(rep.ok)
            self.assertEqual(next(c for c in rep.checks if c.name == "pacman_trust").status, "fail")


class TestBootVerificationAndHelperSafeguards(unittest.TestCase):
    def test_verify_boot_files_detects_missing_or_truncated_initramfs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            boot = Path(td)
            (boot / "vmlinuz-linux").write_bytes(b"\x00" * (2 * 1024 * 1024))
            ok, issues = kanso_update.verify_boot_files(boot_dir=boot)
            self.assertFalse(ok)
            self.assertTrue(any("Missing initramfs" in i for i in issues))

            (boot / "initramfs-linux.img").write_bytes(b"\x00" * (2 * 1024 * 1024))
            ok2, issues2 = kanso_update.verify_boot_files(boot_dir=boot)
            self.assertTrue(ok2, issues2)

    def test_helper_pauses_wkd_upgrades_keyrings_first_syncs_limine_and_resumes_wkd(self) -> None:
        calls: list[list[str]] = []

        def fake_runner(argv):
            cmd = list(argv)
            calls.append(cmd)
            if cmd[:2] == ["snapper", "--no-dbus"] and "create" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="77\n", stderr="")
            if cmd == ["checkupdates", "--nocolor"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="archlinux-keyring 1-1 -> 2-1\nfirefox 1-1 -> 2-1\n", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        def fake_which(name: str) -> str | None:
            if name in ("snapper", "kanso-limine-snapshots", "systemctl", "checkupdates", "pacman"):
                return f"/usr/bin/{name}"
            return None

        code, res = kanso_pkg_helper.execute_helper(
            ["update-official", "--snapshot"],
            runner=fake_runner,
            which=fake_which,
        )
        self.assertEqual(code, 0, res)
        self.assertTrue(res["snapshot"]["limine_synced"])
        self.assertEqual(res["keyring_updated"], ["archlinux-keyring"])
        self.assertIn(["kanso-limine-snapshots"], calls)
        self.assertIn(["systemctl", "stop", "archlinux-keyring-wkd-sync.timer"], calls)
        self.assertIn(["systemctl", "start", "archlinux-keyring-wkd-sync.timer"], calls)
        self.assertIn(["pacman", "-Sy", "--needed", "--noconfirm", "--", "archlinux-keyring"], calls)
        # Keyring update must precede full -Syu, and WKD timer must resume after -Syu.
        kr_idx = calls.index(["pacman", "-Sy", "--needed", "--noconfirm", "--", "archlinux-keyring"])
        syu_idx = calls.index(["pacman", "-Syu", "--noconfirm"])
        resume_idx = calls.index(["systemctl", "start", "archlinux-keyring-wkd-sync.timer"])
        self.assertLess(kr_idx, syu_idx)
        self.assertLess(syu_idx, resume_idx)

    def test_requires_reboot_detects_kernel_and_core_packages(self) -> None:
        self.assertTrue(kanso_update.requires_reboot(["firefox", "linux-zen"]))
        self.assertTrue(kanso_update.requires_reboot(["systemd"]))
        self.assertFalse(kanso_update.requires_reboot(["firefox", "kitty"], modules_dir=Path("/nonexistent")))


class TestUserMigrationsAndJournal(unittest.TestCase):
    def test_migrations_run_idempotently_and_backup_preferences(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            state = home / ".local/state/kanso"
            prefs = home / ".config/kanso/preferences.json"
            prefs.parent.mkdir(parents=True)
            defaults = json.loads((ROOT / "settings/defaults.json").read_text(encoding="utf-8"))
            old = dict(defaults)
            old["schema_version"] = max(1, CURRENT_SCHEMA - 1)
            prefs.write_text(json.dumps(old), encoding="utf-8")

            first = kanso_migrations.run_migrations(home=home, state_dir=state)
            self.assertTrue(all(r.status != "failed" for r in first), first)
            migrated = json.loads(prefs.read_text(encoding="utf-8"))
            self.assertEqual(migrated["schema_version"], CURRENT_SCHEMA)
            self.assertTrue(list((state / "settings-migrations").glob("schema-*.json")))
            self.assertIn("gtk-icon-theme-name=Adwaita", (home / ".config/gtk-4.0/settings.ini").read_text())

            second = kanso_migrations.run_migrations(home=home, state_dir=state)
            statuses = {r.id: r.status for r in second}
            self.assertEqual(statuses["0002_gtk_adwaita_icon_seed"], "skipped")
            self.assertEqual(statuses["0003_rerender_active_theme"], "skipped")
            self.assertEqual(statuses["0005_rerender_active_theme_0_1_3"], "skipped")

    def test_transactional_update_writes_journal_and_handles_preflight_failure(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            state = home / ".local/state/kanso"
            res = kanso_update.run_transactional_update(
                home=home,
                state_dir=state,
                preflight_fn=lambda **_kw: kanso_update.PreflightReport(
                    ok=False,
                    checks=[kanso_update.PreflightCheck("disk_root", "fail", "Low space")],
                ),
            )
            self.assertFalse(res["ok"])
            self.assertEqual(res["phase"], "preflight")
            saved = kanso_update.read_journal(state)
            self.assertIsNotNone(saved)
            assert saved is not None
            self.assertFalse(saved["ok"])

    def test_hyprland_autoreload_pauses_and_resumes_around_upgrade(self) -> None:
        from unittest.mock import patch

        calls: list[list[str]] = []

        def fake_runner(argv):
            calls.append(list(argv))
            return subprocess.CompletedProcess(list(argv), 0, stdout="", stderr="")

        with patch.dict("os.environ", {"HYPRLAND_INSTANCE_SIGNATURE": "test-sig"}), patch(
            "kanso_update.shutil.which", return_value="/usr/bin/hyprctl"
        ):
            paused = kanso_update._pause_hyprland_autoreload(fake_runner)
            self.assertTrue(paused)
            kanso_update._resume_hyprland_autoreload(fake_runner, paused)
        self.assertEqual(
            calls,
            [
                ["hyprctl", "keyword", "misc:disable_autoreload", "1"],
                ["hyprctl", "keyword", "misc:disable_autoreload", "0"],
            ],
        )


    def test_seed_default_mimeapps_preserves_user_choices_and_fills_missing(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kanso-mime-mig-") as tmp:
            home = Path(tmp)
            state = home / ".local/state/kanso"
            mimeapps = home / ".config/mimeapps.list"
            mimeapps.parent.mkdir(parents=True)
            mimeapps.write_text(
                "[Default Applications]\n"
                "x-scheme-handler/https=zen.desktop\n"
                "\n"
                "[Added Associations]\n"
                "image/png=gimp.desktop;\n",
                encoding="utf-8",
            )
            detail = kanso_migrations._mig_seed_default_mimeapps(home, state, dry_run=False)
            self.assertIn("Added", detail)
            text = mimeapps.read_text(encoding="utf-8")
            self.assertIn("x-scheme-handler/https=zen.desktop", text)
            self.assertNotIn("x-scheme-handler/https=firefox.desktop", text)
            self.assertIn("image/png=org.gnome.Loupe.desktop", text)
            self.assertIn("video/mp4=org.gnome.Showtime.desktop", text)
            self.assertIn("application/pdf=firefox.desktop", text)
            self.assertIn("[Added Associations]\nimage/png=gimp.desktop;", text)
            # Re-running is a no-op once seeded.
            second = kanso_migrations._mig_seed_default_mimeapps(home, state, dry_run=False)
            self.assertIn("already configured", second)

    def test_retired_default_packages_detection_prompt_and_helper_boundary(self) -> None:
        allowlist = kanso_pkg_helper.load_allowlist()
        # Retired defaults are remove-only in Polkit helper: never installable as root.
        self.assertEqual(
            kanso_pkg_helper.validate_packages(["helix"], allowlist, action="remove"),
            ["helix"],
        )
        with self.assertRaises(kanso_pkg_helper.PackageHelperError):
            kanso_pkg_helper.validate_packages(["helix"], allowlist, action="install")

        with tempfile.TemporaryDirectory(prefix="kanso-retired-test-") as tmp:
            state = Path(tmp)

            # Only unrequired dependencies (`pacman -Qtdq`) are offered.
            def fake_orphans(argv):
                self.assertEqual(list(argv), ["pacman", "-Qtdq"])
                return subprocess.CompletedProcess(list(argv), 0, stdout="helix\nlibfoo\n", stderr="")

            found = kanso_update.detect_retired_default_packages(state_dir=state, runner=fake_orphans)
            self.assertEqual([item.package for item in found], ["helix"])

            # Explicitly installed packages (not in -Qtdq) are never flagged.
            def fake_no_orphans(argv):
                return subprocess.CompletedProcess(list(argv), 1, stdout="", stderr="")

            self.assertEqual(
                kanso_update.detect_retired_default_packages(state_dir=state, runner=fake_no_orphans),
                [],
            )

            # Enter (empty string) defaults to Keep and records dismissal so it won't ask again.
            removed: list[list[str]] = []
            outcome = kanso_update._prompt_retired_package_cleanup(
                [{"package": "helix", "reason": "Replaced by Neovim"}],
                state_dir=state,
                input_fn=lambda _prompt: "",
                remove_fn=lambda pkgs: removed.append(list(pkgs)),
            )
            self.assertEqual(outcome, "kept")
            self.assertEqual(removed, [])
            self.assertEqual(
                kanso_update.detect_retired_default_packages(state_dir=state, runner=fake_orphans),
                [],
            )

            # Answering 'y' invokes removal.
            outcome_yes = kanso_update._prompt_retired_package_cleanup(
                [{"package": "helix", "reason": "Replaced by Neovim"}],
                state_dir=state,
                input_fn=lambda _prompt: "y",
                remove_fn=lambda pkgs: removed.append(list(pkgs)),
            )
            self.assertEqual(outcome_yes, "removed")
            self.assertEqual(removed, [["helix"]])


if __name__ == "__main__":
    unittest.main()
