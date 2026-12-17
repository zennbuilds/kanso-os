#!/usr/bin/env python3
"""Regression tests for Kanso OS zero-delay Plymouth boot splash and setup helper."""

from __future__ import annotations

import configparser
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
SYSTEM_SCRIPTS_DIR = SCRIPTS_DIR / "system"
THEME_DIR = REPO_ROOT / "system" / "plymouth" / "kanso"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
if str(SYSTEM_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SYSTEM_SCRIPTS_DIR))

import plymouth_setup  # noqa: E402
import render_plymouth_assets  # noqa: E402


class TestPlymouthAssets(unittest.TestCase):
    def test_committed_assets_dimensions_and_rgba(self) -> None:
        for filename, expected_size in render_plymouth_assets.ASSET_SPECS.items():
            path = THEME_DIR / filename
            self.assertTrue(path.is_file(), f"Missing rendered Plymouth asset: {path}")
            with Image.open(path) as im:
                self.assertEqual(im.format, "PNG", filename)
                self.assertEqual(im.mode, "RGBA", filename)
                self.assertEqual(im.size, expected_size, filename)

    def test_renderer_runs_standalone_without_svg_deps(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kanso-plymouth-render-") as tmp:
            out_dir = Path(tmp)
            written = render_plymouth_assets.render_all(out_dir)
            self.assertEqual(set(written), set(render_plymouth_assets.ASSET_SPECS))
            for name, expected_size in render_plymouth_assets.ASSET_SPECS.items():
                with Image.open(written[name]) as im:
                    self.assertEqual(im.mode, "RGBA")
                    self.assertEqual(im.size, expected_size)

    def test_logo_exact_k_geometry_transparency_and_centering(self) -> None:
        with Image.open(THEME_DIR / "logo.png") as logo:
            w, h = logo.size
            self.assertEqual((w, h), (256, 256))

            # Corners & outer margin must be completely transparent (zero white box).
            for pt in ((0, 0), (255, 0), (0, 255), (255, 255), (12, 128), (244, 128), (128, 12), (128, 244)):
                self.assertEqual(logo.getpixel(pt)[3], 0, f"Expected transparent pixel at {pt}")

            # Map 512x512 coordinates -> 256x256 pixels (divide by 2).
            # 1. Left pillar interior: (122, 120) top and (122, 380) bottom -> Sea Glass gradient.
            top_pillar = logo.getpixel((61, 60))
            bot_pillar = logo.getpixel((61, 190))
            self.assertEqual(top_pillar[3], 255)
            self.assertEqual(bot_pillar[3], 255)
            # Top of pillar (#E6F4F8) is brighter than bottom (#88C4D4).
            self.assertGreater(sum(top_pillar[:3]), sum(bot_pillar[:3]))
            # Sea Glass hue: blue >= green >= red.
            self.assertGreaterEqual(top_pillar[2], top_pillar[0])
            self.assertGreaterEqual(bot_pillar[2], bot_pillar[0])

            # 2. Gap between left pillar (x=172) and upper prism (x=204): x=188 -> px 94.
            self.assertEqual(logo.getpixel((94, 75))[3], 0)
            self.assertEqual(logo.getpixel((94, 150))[3], 0)

            # 3. Upper prism interior: (260, 130) -> px (130, 65).
            upper_px = logo.getpixel((130, 65))
            self.assertEqual(upper_px[3], 255)
            self.assertGreater(upper_px[2], upper_px[0])

            # 4. Diagonal gap between upper prism and lower pane: (260, 270) -> px (130, 135).
            self.assertEqual(logo.getpixel((130, 135))[3], 0)

            # 5. Lower angled pane interior: (340, 350) -> px (170, 175).
            lower_px = logo.getpixel((170, 175))
            self.assertEqual(lower_px[3], 255)
            # Lower pane (#6BB8CC -> #2E748A) is deeper than top of pillar.
            self.assertLess(sum(lower_px[:3]), sum(top_pillar[:3]))

            # 6. Lower-left cutout outside the K: (210, 400) -> px (105, 200).
            self.assertEqual(logo.getpixel((105, 200))[3], 0)

            # Optical centering check from non-transparent bounding box.
            bbox = logo.getbbox()
            self.assertIsNotNone(bbox)
            assert bbox is not None
            cx = (bbox[0] + bbox[2]) / 2.0
            cy = (bbox[1] + bbox[3]) / 2.0
            self.assertLessEqual(abs(cx - 128.0), 1.0, f"Logo X center off: {cx}")
            self.assertLessEqual(abs(cy - 128.0), 1.0, f"Logo Y center off: {cy}")

    def test_entry_is_dark_glass_and_pulse_is_feathered(self) -> None:
        with Image.open(THEME_DIR / "entry.png") as entry:
            center = entry.getpixel((entry.width // 2, entry.height // 2))
            self.assertGreater(center[3], 200)
            self.assertLess(max(center[:3]), 40, "LUKS entry box must be dark, never a white box")
            self.assertEqual(entry.getpixel((0, 0))[3], 0, "Rounded corners must stay transparent")

        with Image.open(THEME_DIR / "progress-pulse.png") as pulse:
            mid = pulse.getpixel((pulse.width // 2, pulse.height // 2))
            edge = pulse.getpixel((0, pulse.height // 2))
            self.assertGreater(mid[3], 200)
            self.assertLess(edge[3], 40)


class TestPlymouthThemeFiles(unittest.TestCase):
    def test_descriptor_ini_valid(self) -> None:
        parser = configparser.ConfigParser()
        parser.read(THEME_DIR / "kanso.plymouth", encoding="utf-8")
        self.assertIn("Plymouth Theme", parser)
        self.assertEqual(parser["Plymouth Theme"]["Name"], "Kanso OS")
        self.assertEqual(parser["Plymouth Theme"]["ModuleName"], "script")
        self.assertIn("script", parser)
        self.assertEqual(parser["script"]["ImageDir"], "/usr/share/plymouth/themes/kanso")
        self.assertEqual(parser["script"]["ScriptFile"], "/usr/share/plymouth/themes/kanso/kanso.script")

    def test_script_hooks_black_bg_zero_delay_and_assets(self) -> None:
        script = (THEME_DIR / "kanso.script").read_text(encoding="utf-8")

        # Pure #000000 background for seamless UEFI -> greetd handoff.
        self.assertIn("Window.SetBackgroundTopColor(0.0, 0.0, 0.0);", script)
        self.assertIn("Window.SetBackgroundBottomColor(0.0, 0.0, 0.0);", script)

        # Required Plymouth callbacks including LUKS password & immediate quit.
        for hook in (
            "Plymouth.SetRefreshFunction",
            "Plymouth.SetDisplayNormalFunction",
            "Plymouth.SetDisplayPasswordFunction",
            "Plymouth.SetDisplayQuestionFunction",
            "Plymouth.SetDisplayMessageFunction",
            "Plymouth.SetHideMessageFunction",
            "Plymouth.SetBootProgressFunction",
            "Plymouth.SetQuitFunction",
        ):
            self.assertIn(hook, script)

        # Shutdown/reboot must omit fake loading bar.
        self.assertIn("Plymouth.GetMode()", script)
        self.assertIn('"shutdown"', script)
        self.assertIn('"reboot"', script)

        # Zero artificial sleep/delay calls or invalid Plymouth Script syntax.
        self.assertNotRegex(script, r"(?i)\b(?:sleep|usleep|nanosleep)\s*\(")
        self.assertNotIn("= []", script)
        self.assertNotIn("= NULL", script)

        # Every referenced Image("...") asset exists in plymouth/kanso/.
        referenced = set(re.findall(r'Image\("([^"]+)"\)', script))
        self.assertTrue(referenced)
        for asset in referenced:
            self.assertTrue((THEME_DIR / asset).is_file(), f"Missing script image asset: {asset}")

    def test_no_zen_or_religious_symbolism(self) -> None:
        forbidden = re.compile(r"\b(zen|enso|buddh\w*|lotus|mandala|yin|yang|karma|chakra|torii)\b", re.IGNORECASE)
        for path in (
            THEME_DIR / "kanso.plymouth",
            THEME_DIR / "kanso.script",
            SCRIPTS_DIR / "render_plymouth_assets.py",
            SYSTEM_SCRIPTS_DIR / "plymouth_setup.py",
        ):
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(forbidden.search(text), f"Forbidden terminology found in {path}")


class TestBootConfigTransforms(unittest.TestCase):
    def test_mkinitcpio_hook_placement_and_idempotence(self) -> None:
        busybox = (
            "# Arch mkinitcpio\n"
            "HOOKS=(base udev autodetect microcode modconf kms keyboard keymap block encrypt filesystems fsck)\n"
        )
        updated = plymouth_setup.add_plymouth_hook(busybox)
        self.assertIn(
            "HOOKS=(base udev autodetect microcode modconf kms plymouth keyboard keymap block encrypt filesystems fsck)\n",
            updated,
        )
        self.assertEqual(plymouth_setup.add_plymouth_hook(updated), updated)
        self.assertEqual(plymouth_setup.remove_plymouth_hook(updated), busybox)

        systemd_no_kms = "HOOKS=(base systemd autodetect modconf block sd-encrypt filesystems fsck)\n"
        updated_sd = plymouth_setup.add_plymouth_hook(systemd_no_kms)
        self.assertEqual(
            updated_sd,
            "HOOKS=(base systemd plymouth autodetect modconf block sd-encrypt filesystems fsck)\n",
        )
        self.assertEqual(plymouth_setup.remove_plymouth_hook(updated_sd), systemd_no_kms)

    def test_grub_quiet_splash_idempotent(self) -> None:
        grub = 'GRUB_TIMEOUT=2\nGRUB_CMDLINE_LINUX_DEFAULT="loglevel=3 nowatchdog" # keep comment\n'
        updated = plymouth_setup.ensure_grub_quiet_splash(grub)
        self.assertEqual(
            updated,
            'GRUB_TIMEOUT=2\nGRUB_CMDLINE_LINUX_DEFAULT="loglevel=3 nowatchdog quiet splash" # keep comment\n',
        )
        self.assertEqual(plymouth_setup.ensure_grub_quiet_splash(updated), updated)
        removed = plymouth_setup.remove_grub_splash(updated)
        self.assertEqual(
            removed,
            'GRUB_TIMEOUT=2\nGRUB_CMDLINE_LINUX_DEFAULT="loglevel=3 nowatchdog quiet" # keep comment\n',
        )

    def test_limine_quiet_splash_skips_fallback_entries(self) -> None:
        limine = (
            "timeout: 3\n\n"
            "/Kanso OS\n"
            "    protocol: linux\n"
            "    path: boot():/vmlinuz-linux\n"
            "    cmdline: root=UUID=abc rw\n\n"
            "/Kanso OS (fallback)\n"
            "    protocol: linux\n"
            "    path: boot():/vmlinuz-linux\n"
            "    cmdline: root=UUID=abc rw\n"
        )
        updated = plymouth_setup.ensure_limine_quiet_splash(limine)
        self.assertIn("/Kanso OS\n    protocol: linux\n    path: boot():/vmlinuz-linux\n    cmdline: root=UUID=abc rw quiet splash\n", updated)
        self.assertIn("/Kanso OS (fallback)\n    protocol: linux\n    path: boot():/vmlinuz-linux\n    cmdline: root=UUID=abc rw\n", updated)
        self.assertTrue(plymouth_setup.limine_has_quiet_splash(updated))
        self.assertEqual(plymouth_setup.ensure_limine_quiet_splash(updated), updated)
        stripped = plymouth_setup.remove_limine_splash(updated)
        self.assertNotIn("splash", stripped)

    def test_plymouthd_conf_preserves_other_settings(self) -> None:
        fresh = plymouth_setup.configure_plymouthd_conf(None)
        self.assertEqual(plymouth_setup.inspect_plymouthd_conf(fresh), {"theme": "kanso", "show_delay": "0"})

        existing = "[Daemon]\nTheme=spinner\nShowDelay=5\nDeviceTimeout=8\n\n[Other]\nFoo=bar\n"
        updated = plymouth_setup.configure_plymouthd_conf(existing)
        self.assertIn("Theme=kanso\n", updated)
        self.assertIn("ShowDelay=0\n", updated)
        self.assertIn("DeviceTimeout=8\n", updated)
        self.assertIn("[Other]\nFoo=bar\n", updated)
        self.assertNotIn("Theme=spinner", updated)
        self.assertNotIn("ShowDelay=5", updated)


class TestPlymouthSetupIsolated(unittest.TestCase):
    def _seed_root(self, root: Path) -> tuple[str, str, str]:
        mkinit = "HOOKS=(base udev autodetect microcode modconf kms keyboard block encrypt filesystems fsck)\n"
        grub = 'GRUB_DEFAULT=0\nGRUB_CMDLINE_LINUX_DEFAULT="loglevel=3"\n'
        limine = (
            "timeout: 2\n\n"
            "/Kanso OS\n"
            "    protocol: linux\n"
            "    path: boot():/vmlinuz-linux\n"
            "    cmdline: root=UUID=1111 rw\n\n"
            "/Kanso OS (fallback)\n"
            "    protocol: linux\n"
            "    path: boot():/vmlinuz-linux\n"
            "    cmdline: root=UUID=1111 rw\n"
        )
        (root / "etc").mkdir(parents=True, exist_ok=True)
        (root / "etc/default").mkdir(parents=True, exist_ok=True)
        (root / "boot").mkdir(parents=True, exist_ok=True)
        (root / "etc/mkinitcpio.conf").write_text(mkinit, encoding="utf-8")
        (root / "etc/default/grub").write_text(grub, encoding="utf-8")
        (root / "boot/limine.conf").write_text(limine, encoding="utf-8")
        return mkinit, grub, limine

    def _run_cli(
        self,
        *args: str,
        env_extra: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env.pop("KANSO_PLYMOUTH_TEST_MKINITCPIO", None)
        env.pop("KANSO_PLYMOUTH_TEST_GRUB_MKCONFIG", None)
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            [sys.executable, str(SYSTEM_SCRIPTS_DIR / "plymouth_setup.py"), *args],
            text=True,
            capture_output=True,
            env=env,
        )

    def test_refuses_host_root_and_symlink_test_root(self) -> None:
        res_root = self._run_cli("status", "--test-root", "/")
        self.assertNotEqual(res_root.returncode, 0)

        with tempfile.TemporaryDirectory(prefix="kanso-plymouth-sym-") as tmp:
            real_dir = Path(tmp) / "real"
            real_dir.mkdir()
            sym_dir = Path(tmp) / "link"
            sym_dir.symlink_to(real_dir)
            res_sym = self._run_cli("status", "--test-root", str(sym_dir))
            self.assertNotEqual(res_sym.returncode, 0)

    def test_full_isolated_install_idempotence_status_and_rollback(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kanso-plymouth-root-") as tmp:
            root = Path(tmp)
            orig_mkinit, orig_grub, orig_limine = self._seed_root(root)

            # 1. Initial status is not-installed (also verifies flag before subcommand).
            st0 = self._run_cli("--test-root", str(root), "status", "--json")
            self.assertEqual(st0.returncode, 0, st0.stderr)
            data0 = json.loads(st0.stdout)
            self.assertEqual(data0["state"], "not-installed")
            self.assertFalse(data0["theme_installed"])

            # 2. Dry-run writes nothing.
            dry = self._run_cli("install", "--test-root", str(root), "--dry-run")
            self.assertEqual(dry.returncode, 0, dry.stderr)
            self.assertFalse((root / "usr/share/plymouth/themes/kanso").exists())
            self.assertEqual((root / "etc/mkinitcpio.conf").read_text(encoding="utf-8"), orig_mkinit)

            # 3. Install atomically.
            inst = self._run_cli("install", "--test-root", str(root))
            self.assertEqual(inst.returncode, 0, inst.stderr)

            theme_dir = root / "usr/share/plymouth/themes/kanso"
            for fname in plymouth_setup.REQUIRED_THEME_FILES:
                self.assertTrue((theme_dir / fname).is_file(), f"Missing installed {fname}")

            pconf = (root / "etc/plymouth/plymouthd.conf").read_text(encoding="utf-8")
            self.assertEqual(
                plymouth_setup.inspect_plymouthd_conf(pconf),
                {"theme": "kanso", "show_delay": "0"},
            )
            self.assertIn("kms plymouth keyboard", (root / "etc/mkinitcpio.conf").read_text(encoding="utf-8"))
            self.assertIn(
                'GRUB_CMDLINE_LINUX_DEFAULT="loglevel=3 quiet splash"',
                (root / "etc/default/grub").read_text(encoding="utf-8"),
            )
            limine_after = (root / "boot/limine.conf").read_text(encoding="utf-8")
            self.assertTrue(plymouth_setup.limine_has_quiet_splash(limine_after))

            receipt_path = root / plymouth_setup.RECEIPT_REL
            self.assertTrue(receipt_path.is_file())
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
            self.assertEqual(receipt["phase"], "installed")

            # 4. Status reports installed.
            st1 = self._run_cli("status", "--test-root", str(root), "--json")
            self.assertEqual(st1.returncode, 0, st1.stderr)
            data1 = json.loads(st1.stdout)
            self.assertEqual(data1["state"], "installed")
            self.assertTrue(data1["plymouthd_conf"]["configured"])
            self.assertTrue(data1["mkinitcpio"]["plymouth_hook"])
            self.assertTrue(data1["grub"]["quiet_splash"])
            self.assertEqual(data1["limine"], {"/boot/limine.conf": True})

            # 5. Re-running install is completely idempotent and preserves pre-install receipt.
            inst2 = self._run_cli("install", "--test-root", str(root))
            self.assertEqual(inst2.returncode, 0, inst2.stderr)
            self.assertEqual(
                (root / "etc/mkinitcpio.conf").read_text(encoding="utf-8").count("plymouth"),
                1,
            )
            self.assertEqual(
                (root / "etc/default/grub").read_text(encoding="utf-8").count("splash"),
                1,
            )
            receipt2 = json.loads(receipt_path.read_text(encoding="utf-8"))
            self.assertEqual(receipt2["files_before"], receipt["files_before"])

            # 6. Rollback restores exact pre-install bytes and cleans up created files/receipt.
            rb = self._run_cli("rollback", "--test-root", str(root))
            self.assertEqual(rb.returncode, 0, rb.stderr)
            self.assertEqual((root / "etc/mkinitcpio.conf").read_text(encoding="utf-8"), orig_mkinit)
            self.assertEqual((root / "etc/default/grub").read_text(encoding="utf-8"), orig_grub)
            self.assertEqual((root / "boot/limine.conf").read_text(encoding="utf-8"), orig_limine)
            self.assertFalse((root / "etc/plymouth/plymouthd.conf").exists())
            self.assertFalse((root / "usr/share/plymouth/themes/kanso").exists())
            self.assertFalse(receipt_path.exists())

            st2 = self._run_cli("status", "--test-root", str(root), "--json")
            self.assertEqual(json.loads(st2.stdout)["state"], "not-installed")

    def test_automatic_atomic_rollback_on_mkinitcpio_failure(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kanso-plymouth-fail-") as tmp:
            root = Path(tmp) / "root"
            root.mkdir()
            orig_mkinit, orig_grub, orig_limine = self._seed_root(root)

            fake_mkinitcpio = Path(tmp) / "fake-mkinitcpio"
            fake_mkinitcpio.write_text("#!/bin/sh\necho 'simulated initramfs error' >&2\nexit 1\n", encoding="utf-8")
            fake_mkinitcpio.chmod(stat.S_IRWXU)

            res = self._run_cli(
                "install",
                "--test-root",
                str(root),
                env_extra={"KANSO_PLYMOUTH_TEST_MKINITCPIO": str(fake_mkinitcpio)},
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("restored", res.stderr.lower())

            # Everything must be rolled back cleanly to pre-install state.
            self.assertEqual((root / "etc/mkinitcpio.conf").read_text(encoding="utf-8"), orig_mkinit)
            self.assertEqual((root / "etc/default/grub").read_text(encoding="utf-8"), orig_grub)
            self.assertEqual((root / "boot/limine.conf").read_text(encoding="utf-8"), orig_limine)
            self.assertFalse((root / "usr/share/plymouth/themes/kanso").exists())
            self.assertFalse((root / "etc/plymouth/plymouthd.conf").exists())
            self.assertFalse((root / plymouth_setup.RECEIPT_REL).exists())

    def test_remove_works_without_receipt_and_is_noop_when_clean(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kanso-plymouth-rm-") as tmp:
            root = Path(tmp)
            self._seed_root(root)

            # Install then delete the receipt to simulate package-installed files.
            inst = self._run_cli("install", "--test-root", str(root))
            self.assertEqual(inst.returncode, 0, inst.stderr)
            (root / plymouth_setup.RECEIPT_REL).unlink()

            rem = self._run_cli("remove", "--test-root", str(root))
            self.assertEqual(rem.returncode, 0, rem.stderr)
            self.assertFalse((root / "usr/share/plymouth/themes/kanso").exists())
            self.assertNotIn("plymouth", (root / "etc/mkinitcpio.conf").read_text(encoding="utf-8"))
            self.assertNotIn("splash", (root / "etc/default/grub").read_text(encoding="utf-8"))
            self.assertNotIn("splash", (root / "boot/limine.conf").read_text(encoding="utf-8"))
            self.assertNotIn("Theme=kanso", (root / "etc/plymouth/plymouthd.conf").read_text(encoding="utf-8"))

            # Second remove is a clean no-op.
            rem2 = self._run_cli("remove", "--test-root", str(root))
            self.assertEqual(rem2.returncode, 0, rem2.stderr)


if __name__ == "__main__":
    unittest.main()
