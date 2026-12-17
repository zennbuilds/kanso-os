"""Isolated integration tests for Plymouth cleanup and hibernation memory tuning."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SETUP = REPO / "scripts/system/transition_setup.sh"
MEMORY = REPO / "scripts/system/memory_migration.sh"


class TransitionCleanupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="zen-transition-cleanup-test-")
        self.root = Path(self.temp.name) / "root"
        self.root.mkdir()
        self.fakebin = Path(self.temp.name) / "bin"
        self.fakebin.mkdir()
        self._seed_legacy_install()
        self._seed_commands()

    def tearDown(self) -> None:
        self.temp.cleanup()

    def put(self, logical: str, value: str, mode: int = 0o644) -> Path:
        target = self.root / logical.lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(value, encoding="utf-8")
        target.chmod(mode)
        return target

    def executable(self, path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)

    def _seed_legacy_install(self) -> None:
        self.put(
            "/etc/mkinitcpio.conf",
            "MODULES=()\nHOOKS=(base systemd plymouth autodetect microcode modconf kms keyboard sd-vconsole block filesystems fsck)\nFILES=()\n",
        )
        self.put(
            "/etc/default/grub",
            'GRUB_TIMEOUT=1\n'
            'GRUB_CMDLINE_LINUX_DEFAULT="loglevel=3 quiet splash resume=UUID=abc resume_offset=100 i915.enable_psr=0"\n'
            'GRUB_BACKGROUND="/usr/share/plymouth/themes/zen-transition/background-bloom.png"\n',
        )
        self.put("/boot/grub/grub.cfg", "# old grub config\n")
        self.put("/etc/plymouth/plymouthd.conf", "[Daemon]\nTheme=zen-transition\nShowDelay=0\nDeviceTimeout=8\n")
        self.put(
            "/etc/mkinitcpio.d/linux.preset",
            'PRESETS=(\'default\' \'fallback\')\nALL_kver="/boot/vmlinuz-linux"\ndefault_image="/boot/initramfs-linux.img"\nfallback_image="/boot/initramfs-linux-fallback.img"\n',
        )
        self.put(
            "/etc/mkinitcpio.d/linux-lts.preset",
            'PRESETS=(\'default\')\nALL_kver="/boot/vmlinuz-linux-lts"\ndefault_image="/boot/initramfs-linux-lts.img"\n',
        )
        self.put("/boot/initramfs-linux.img", "before-linux-default\n")
        self.put("/boot/initramfs-linux-fallback.img", "before-linux-fallback\n")
        self.put("/boot/initramfs-linux-lts.img", "before-lts-default\n")
        self.put("/usr/share/plymouth/themes/zen-transition/zen-transition.plymouth", "[Plymouth Theme]\n")
        self.put("/usr/local/libexec/zen-transition-sleep", "#!/bin/sh\n", 0o755)
        self.put("/usr/lib/systemd/system-sleep/zen-transition", "#!/bin/sh\n", 0o755)
        self.put("/etc/systemd/system/plymouth-reboot.service.d/90-zen-transition.conf", "[Service]\n")
        self.put("/etc/systemd/system/plymouth-quit.service.d/90-zen-transition.conf", "[Service]\n")
        self.put("/etc/systemd/system/systemd-hibernate.service.d/90-zen-transition.conf", "[Service]\n")
        self.put("/var/lib/dotfiles/transitions/manifest.tsv", "legacy\n", 0o600)
        self.put("/sys/module/zswap/parameters/enabled", "Y\n")
        (self.root / "run/lock").mkdir(parents=True)

    def _seed_commands(self) -> None:
        self.executable(
            self.fakebin / "mkinitcpio",
            """#!/usr/bin/env bash
set -eu
profile=${2:?}
if [[ ${FAIL_SECOND_PRESET:-0} == 1 && $profile == linux-lts ]]; then exit 23; fi
case $profile in
  linux) outputs=(/boot/initramfs-linux.img /boot/initramfs-linux-fallback.img) ;;
  linux-lts) outputs=(/boot/initramfs-linux-lts.img) ;;
  *) exit 24 ;;
esac
for output in "${outputs[@]}"; do
  mkdir -p "${KANSO_TRANSITION_TEST_ROOT}$(dirname "$output")"
  printf 'clean-%s-%s\\n' "$profile" "$(basename "$output")" > "${KANSO_TRANSITION_TEST_ROOT}${output}"
done
""",
        )
        self.executable(
            self.fakebin / "grub-mkconfig",
            "#!/usr/bin/env bash\nwhile (($#)); do if [[ $1 == -o ]]; then shift; printf 'set default=0\\n' > \"$1\"; exit 0; fi; shift; done\nexit 1\n",
        )
        self.executable(self.fakebin / "grub-script-check", "#!/bin/sh\nexit 0\n")

    def run_setup(self, *args: str, **extra: str) -> subprocess.CompletedProcess[str]:
        env = {
            **os.environ,
            "KANSO_TRANSITION_TEST_MODE": "1",
            "KANSO_TRANSITION_TEST_ROOT": str(self.root),
            "KANSO_TRANSITION_TEST_SOURCE_ROOT": str(REPO),
            "PATH": f"{self.fakebin}:{os.environ['PATH']}",
            **extra,
        }
        return subprocess.run(
            ["bash", str(SETUP), *args],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            timeout=15,
            check=False,
        )

    def run_memory(self, *args: str, **extra: str) -> subprocess.CompletedProcess[str]:
        env = {
            **os.environ,
            "KANSO_MEMORY_TEST_MODE": "1",
            "KANSO_MEMORY_TEST_ROOT": str(self.root),
            "PATH": f"{self.fakebin}:{os.environ['PATH']}",
            **extra,
        }
        return subprocess.run(
            ["bash", str(MEMORY), *args],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            timeout=15,
            check=False,
        )

    def test_status_and_dry_run_report_legacy_assets_without_mutating(self) -> None:
        status = self.run_setup("status")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertIn("zen-transition", status.stdout)
        self.assertIn("transition_setup.sh remove", status.stdout)

        before_hooks = (self.root / "etc/mkinitcpio.conf").read_text()
        before_grub = (self.root / "etc/default/grub").read_text()
        dry = self.run_setup("remove", "--dry-run")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("remove plymouth hook", dry.stdout)
        self.assertIn("90-zen-transition.conf", dry.stdout)
        self.assertEqual((self.root / "etc/mkinitcpio.conf").read_text(), before_hooks)
        self.assertEqual((self.root / "etc/default/grub").read_text(), before_grub)

    def test_remove_strips_plymouth_and_sleep_hooks_and_preserves_hardware_args(self) -> None:
        result = self.run_setup("remove")
        self.assertEqual(result.returncode, 0, result.stderr)

        hooks = (self.root / "etc/mkinitcpio.conf").read_text()
        self.assertNotIn("plymouth", hooks)
        self.assertIn("HOOKS=(base systemd autodetect", hooks)

        grub = (self.root / "etc/default/grub").read_text()
        self.assertNotIn("splash", grub)
        self.assertNotIn("GRUB_BACKGROUND", grub)
        self.assertIn("resume=UUID=abc resume_offset=100 i915.enable_psr=0", grub)
        self.assertEqual((self.root / "boot/grub/grub.cfg").read_text(), "set default=0\n")

        plymouth_conf = (self.root / "etc/plymouth/plymouthd.conf").read_text()
        self.assertNotIn("zen-transition", plymouth_conf)
        self.assertIn("DeviceTimeout=8", plymouth_conf)

        for removed in (
            "usr/share/plymouth/themes/zen-transition",
            "usr/local/libexec/zen-transition-sleep",
            "usr/lib/systemd/system-sleep/zen-transition",
            "etc/systemd/system/plymouth-reboot.service.d/90-zen-transition.conf",
            "etc/systemd/system/plymouth-quit.service.d/90-zen-transition.conf",
            "etc/systemd/system/systemd-hibernate.service.d/90-zen-transition.conf",
            "var/lib/dotfiles/transitions",
        ):
            self.assertFalse((self.root / removed).exists(), f"Expected {removed} to be removed")

        self.assertEqual((self.root / "boot/initramfs-linux.img").read_text(), "clean-linux-initramfs-linux.img\n")
        self.assertEqual((self.root / "boot/initramfs-linux-lts.img").read_text(), "clean-linux-lts-initramfs-linux-lts.img\n")

        # Repeat run is cleanly idempotent.
        second = self.run_setup("remove")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("Nothing to remove", second.stdout)
        status = self.run_setup("status")
        self.assertIn("State: clean", status.stdout)

    def test_failed_initramfs_rebuild_restores_all_modified_files(self) -> None:
        before_hooks = (self.root / "etc/mkinitcpio.conf").read_text()
        before_grub = (self.root / "etc/default/grub").read_text()
        before_img = (self.root / "boot/initramfs-linux.img").read_text()
        failed = self.run_setup("remove", FAIL_SECOND_PRESET="1")
        self.assertNotEqual(failed.returncode, 0)
        self.assertEqual((self.root / "etc/mkinitcpio.conf").read_text(), before_hooks)
        self.assertEqual((self.root / "etc/default/grub").read_text(), before_grub)
        self.assertEqual((self.root / "boot/initramfs-linux.img").read_text(), before_img)
        self.assertTrue((self.root / "usr/local/libexec/zen-transition-sleep").is_file())
        self.assertTrue((self.root / "etc/systemd/system/systemd-hibernate.service.d/90-zen-transition.conf").is_file())

    def test_memory_tune_hibernate_disables_zswap_and_reverts_cleanly(self) -> None:
        dry = self.run_memory("tune-hibernate", "--dry-run")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("zswap.enabled=0", dry.stdout)
        self.assertEqual((self.root / "sys/module/zswap/parameters/enabled").read_text().strip(), "Y")

        applied = self.run_memory("tune-hibernate")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        grub = (self.root / "etc/default/grub").read_text()
        self.assertIn("zswap.enabled=0", grub)
        self.assertIn("resume=UUID=abc resume_offset=100 i915.enable_psr=0", grub)
        self.assertEqual((self.root / "sys/module/zswap/parameters/enabled").read_text().strip(), "N")
        self.assertIn("vm.page-cluster = 0", (self.root / "etc/sysctl.d/60-kanso-memory.conf").read_text())

        reverted = self.run_memory("untune-hibernate")
        self.assertEqual(reverted.returncode, 0, reverted.stderr)
        self.assertNotIn("zswap.enabled=0", (self.root / "etc/default/grub").read_text())
        self.assertFalse((self.root / "etc/sysctl.d/60-kanso-memory.conf").exists())


if __name__ == "__main__":
    unittest.main()
