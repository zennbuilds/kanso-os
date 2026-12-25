"""Regression & integration tests for the Kanso OS Offline Btrfs ISO, Rust Installer & .qcow2 VM Pipeline.

Pure unit tests for the installer engine, disk planner, safety invariants,
Limine generator, cidata parser, error classification, JSON-RPC protocol, and
Ratatui TUI screens live directly in Rust under `native/installer/` and run via
`make installer-check`.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
ISO_DIR = REPO_ROOT / "packaging" / "iso"
SCRIPTS_ISO_DIR = REPO_ROOT / "scripts" / "iso"
RUST_INSTALLER_DIR = REPO_ROOT / "native" / "installer"


def _resolve_installer_cli_bin() -> Path:
    """Locate a prebuilt Rust `kanso-installer` binary (or build debug if missing)."""
    candidates = [
        Path.home() / ".cache" / "desktop-development" / "installer-check" / "target" / "debug" / "kanso-installer",
        RUST_INSTALLER_DIR / "target" / "debug" / "kanso-installer",
        RUST_INSTALLER_DIR / "target" / "release" / "kanso-installer",
    ]
    for path in candidates:
        if path.is_file() and os.access(path, os.X_OK):
            return path
    # The checkout may be mounted read-only (isolated CI), so build into a writable cache dir.
    target_dir = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "desktop-development" / "installer-check" / "target"
    subprocess.run(
        [
            "cargo",
            "build",
            "--manifest-path",
            str(RUST_INSTALLER_DIR / "Cargo.toml"),
            "-p",
            "kanso-installer-cli",
            "--locked",
            "--target-dir",
            str(target_dir),
        ],
        check=True,
    )
    return target_dir / "debug" / "kanso-installer"


class KansoIsoProfileAndScriptsTest(unittest.TestCase):
    def test_all_iso_shell_scripts_pass_bash_syntax_check(self) -> None:
        scripts = sorted(
            p
            for p in ISO_DIR.rglob("*")
            if p.is_file()
            and (
                p.suffix == ".sh"
                or p.name in ("kanso-try-live", "kanso-hardware-detect", "kanso-limine-snapshots")
            )
        )
        self.assertGreaterEqual(len(scripts), 7, "Expected all ISO builder and live shell scripts.")
        for script in scripts:
            proc = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True, check=False)
            self.assertEqual(
                proc.returncode,
                0,
                f"bash -n failed for {script.relative_to(REPO_ROOT)}: {proc.stderr}",
            )

    def test_profile_pacman_and_packages_hygiene(self) -> None:
        profile_text = (ISO_DIR / "profiledef.sh").read_text(encoding="utf-8")
        self.assertIn("uefi.systemd-boot", profile_text)
        self.assertIn("bios.syslinux", profile_text)
        self.assertIn("/usr/local/bin/kanso-installer", profile_text)
        self.assertIn("/usr/local/bin/kanso-try-live", profile_text)
        self.assertIn("/usr/local/bin/kanso-hardware-detect", profile_text)
        self.assertIn("/usr/local/bin/kanso-limine-snapshots", profile_text)

        packages = [
            line.strip()
            for line in (ISO_DIR / "packages.x86_64").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        for forbidden in ("base-devel", "rustup", "stow", "uv", "gcc", "cmake", "make"):
            self.assertNotIn(forbidden, packages)
        for required in ("kmscon", "btrfs-progs", "cryptsetup", "limine", "efibootmgr", "squashfs-tools", "polkit", "sudo"):
            self.assertIn(required, packages)

    def test_native_gui_installer_has_no_tui_or_python_remnants(self) -> None:
        # Legacy Python installer package and wrapper must be completely gone.
        self.assertFalse(
            (ISO_DIR / "airootfs" / "usr" / "share" / "kanso-iso").exists(),
            "Legacy Python kanso-iso module must be removed.",
        )
        self.assertFalse(
            (ISO_DIR / "airootfs" / "usr" / "local" / "bin" / "kanso-installer").exists(),
            "Legacy Python kanso-installer wrapper must be removed.",
        )

        # Rust installer workspace must exist with all 3 crates.
        for rel in (
            "Cargo.toml",
            "Cargo.lock",
            "crates/kanso-installer-core/Cargo.toml",
            "crates/kanso-installer-cli/Cargo.toml",
            "crates/kanso-installer-gui/Cargo.toml",
        ):
            self.assertTrue((RUST_INSTALLER_DIR / rel).is_file(), f"Missing native/installer/{rel}")

        # LiveInstall.desktop must launch the native GTK4 GUI directly (zero kitty/TUI).
        build_root = (ISO_DIR / "builder" / "build-root-image.sh").read_text(encoding="utf-8")
        self.assertIn("Exec=/usr/local/bin/kanso-installer-gui", build_root)
        self.assertIn("Terminal=false", build_root)
        self.assertIn("StartupWMClass=org.kanso_os.Installer", build_root)
        self.assertNotIn("kitty --title", build_root)
        self.assertNotIn("kanso-iso", build_root)

        # build-iso.sh must compile & stage both Rust binaries.
        build_iso = (ISO_DIR / "builder" / "build-iso.sh").read_text(encoding="utf-8")
        self.assertIn("native/installer/Cargo.toml", build_iso)
        self.assertIn("--installer-bin-dir", build_iso)
        self.assertIn("kanso-installer-gui", build_iso)

    def test_zero_drift_root_image_and_offline_mirror_contracts(self) -> None:
        build_root = (ISO_DIR / "builder" / "build-root-image.sh").read_text(encoding="utf-8")
        build_mirror = (ISO_DIR / "builder" / "build-offline-mirror.sh").read_text(encoding="utf-8")
        self.assertIn("kanso-meta", build_root)
        self.assertIn("kanso-root.sfs", build_root)
        self.assertIn("kanso-try.sfs", build_root)
        self.assertIn("@factory", build_root)
        self.assertIn("kanso-fallback.efi", build_root)
        self.assertIn("SHA256SUMS", build_mirror)
        self.assertIn("kanso-root.pkglist", build_mirror)

        root_script = (ISO_DIR / "airootfs" / "root" / ".automated_script.sh").read_text(encoding="utf-8")
        self.assertIn("kanso-installer", root_script)
        self.assertIn("EXIT_RELOAD_KEYMAP=75", root_script)
        self.assertIn("EXIT_TRY_LIVE=76", root_script)
        self.assertIn("EXIT_POWEROFF=77", root_script)

        # Ensure live-desktop installer runtime deps are staged ONLY into kanso-try.sfs
        # (after kanso-root.sfs is packed), never into BASE_PACKAGES on installed systems.
        base_block = build_root.split("BASE_PACKAGES=(", 1)[1].split(")", 1)[0]
        try_block = build_root.split("mksquashfs \"${MNT_TOP}/@\" \"${OUTPUT_DIR}/kanso-root.sfs\"", 1)[1]
        for pkg in ("arch-install-scripts", "gptfdisk", "parted", "pciutils", "squashfs-tools"):
            self.assertNotIn(pkg, base_block, f"{pkg} must not be installed in kanso-root.sfs")
            self.assertIn(pkg, try_block, f"{pkg} must be staged into kanso-try.sfs")

        # Ensure overlayfs upperdir/workdir live on tmpfs, not Docker's overlay2 /tmp.
        self.assertIn('TRY_ROOT="${TRY_STAGE}/upper"', build_root)
        self.assertIn('TRY_WORK="${TRY_STAGE}/work"', build_root)
        self.assertIn('mount -t tmpfs', try_block)
        self.assertIn('umount "${TRY_STAGE}"', build_root)
        self.assertIn("pacman --config /dev/null -Qq", build_root)

        # Ensure live ISO builder does not leak [kanso] into live airootfs pacman.conf.
        build_iso = (ISO_DIR / "builder" / "build-iso.sh").read_text(encoding="utf-8")
        self.assertIn('skip=($0=="[kanso]")', build_iso)

    def test_build_iso_dry_run_supports_local_repo_and_r2_url(self) -> None:
        script = ISO_DIR / "builder" / "build-iso.sh"
        with tempfile.TemporaryDirectory() as tmp:
            fake_repo = Path(tmp) / "repo"
            fake_repo.mkdir()
            proc = subprocess.run(
                ["bash", str(script), "--local-repo", str(fake_repo), "--dry-run"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("kanso-root.sfs", proc.stdout)
            self.assertIn("offline-mirror", proc.stdout)

    def test_zero_zen_or_religious_symbolism_across_owned_files(self) -> None:
        forbidden = (
            "dev.zen_dotfiles",
            "org.zen_desktop",
            "zen-dotfiles",
            "zen-login.png",
            "zen-mark.png",
        )
        for root in (ISO_DIR, RUST_INSTALLER_DIR / "crates"):
            for path in sorted(root.rglob("*")):
                if not path.is_file():
                    continue
                try:
                    text = path.read_text(encoding="utf-8")
                except UnicodeDecodeError:
                    continue
                for token in forbidden:
                    self.assertNotIn(token, text, f"{token} found in {path.relative_to(REPO_ROOT)}")

    def test_default_theme_is_y2k_air_across_defaults_and_greeter(self) -> None:
        defaults = json.loads((REPO_ROOT / "settings" / "defaults.json").read_text(encoding="utf-8"))
        self.assertEqual(defaults["appearance"]["theme"], "y2k_air")
        self.assertEqual(defaults["appearance"]["mode"], "dark")

        greeter = json.loads((REPO_ROOT / "system" / "greeter" / "appearance.json").read_text(encoding="utf-8"))
        self.assertEqual(greeter["colors"]["theme"], "y2k_air")
        self.assertEqual(greeter["colors"]["material"], "y2k_air")
        self.assertEqual(greeter["mode"], "dark")

        try_live = (ISO_DIR / "airootfs" / "usr" / "local" / "bin" / "kanso-try-live").read_text(encoding="utf-8")
        self.assertNotIn("if not gtk_json.is_file()", try_live)
        self.assertIn('palette["theme"] = "y2k_air"', try_live)
        self.assertIn('palette["material"] = "y2k_air"', try_live)
        engine_rs = (RUST_INSTALLER_DIR / "crates" / "kanso-installer-core" / "src" / "engine.rs").read_text(encoding="utf-8")
        self.assertNotIn("if !gtk_json.is_file()", engine_rs)

    def test_try_live_dry_run_is_repeatable_and_ephemeral_hides_install_entry(self) -> None:
        script = ISO_DIR / "airootfs" / "usr" / "local" / "bin" / "kanso-try-live"
        with tempfile.TemporaryDirectory() as tmp:
            empty_cidata = Path(tmp) / "empty-cidata"
            empty_cidata.mkdir()
            marker_cidata = Path(tmp) / "marker-cidata"
            marker_cidata.mkdir()
            (marker_cidata / "kanso-try-live").write_text('{"mode": "try_live"}\n', encoding="utf-8")

            usb = subprocess.run(
                ["bash", str(script), "--dry-run"],
                env={**os.environ, "KANSO_CIDATA_DIR": str(empty_cidata)},
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(usb.returncode, 0, usb.stderr)
            self.assertIn("ephemeral: false", usb.stdout)
            self.assertIn("hide_live_install: false", usb.stdout)

            eph_flag = subprocess.run(
                ["bash", str(script), "--dry-run", "--ephemeral"],
                env={**os.environ, "KANSO_CIDATA_DIR": str(empty_cidata)},
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(eph_flag.returncode, 0, eph_flag.stderr)
            self.assertIn("ephemeral: true", eph_flag.stdout)
            self.assertIn("hide_live_install: true", eph_flag.stdout)

            eph_cidata = subprocess.run(
                ["bash", str(script), "--dry-run"],
                env={**os.environ, "KANSO_CIDATA_DIR": str(marker_cidata)},
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(eph_cidata.returncode, 0, eph_cidata.stderr)
            self.assertIn("ephemeral: true", eph_cidata.stdout)

    def test_hardware_detect_matrix_and_offline_mirror_alignment(self) -> None:
        hw_script = ISO_DIR / "airootfs" / "usr" / "local" / "bin" / "kanso-hardware-detect"
        mirror_text = (ISO_DIR / "builder" / "build-offline-mirror.sh").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            cpu = Path(tmp) / "cpuinfo"
            pci = Path(tmp) / "pci.txt"
            cpu.write_text("vendor_id\t: GenuineIntel\n", encoding="utf-8")
            pci.write_text(
                "00:02.0 VGA compatible controller [0300]: Intel Corporation Device [8086:a780]\n"
                "00:1f.3 Multimedia audio controller [0403]: Intel Corporation Device [8086:51ca]\n",
                encoding="utf-8",
            )
            proc = subprocess.run(
                ["bash", str(hw_script), "--json"],
                env={
                    **os.environ,
                    "KANSO_HARDWARE_CPUINFO": str(cpu),
                    "KANSO_HARDWARE_PCI_FILE": str(pci),
                },
                capture_output=True,
                text=True,
                check=True,
            )
            data = json.loads(proc.stdout)
            self.assertEqual(data["cpu_vendor"], "intel")
            self.assertIn("intel", data["gpu_vendors"])
            for pkg in data["packages"]:
                self.assertIn(pkg, mirror_text, f"{pkg} missing from build-offline-mirror.sh")

    def test_snapshot_script_maintains_bios_and_ucode_entries(self) -> None:
        script = ISO_DIR / "airootfs" / "usr" / "local" / "bin" / "kanso-limine-snapshots"
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "limine.conf"
            snaps = Path(tmp) / ".snapshots"
            (snaps / "2026-12-01").mkdir(parents=True)
            conf.write_text(
                "/Kanso OS\n"
                "    protocol: linux\n"
                "    path: boot():/vmlinuz-linux\n"
                "    cmdline: root=UUID=abcd rootflags=subvol=@ rw quiet splash\n"
                "    module_path: boot():/amd-ucode.img\n"
                "    module_path: boot():/initramfs-linux.img\n",
                encoding="utf-8",
            )
            subprocess.run(["bash", str(script), str(conf), str(snaps)], check=True)
            updated = conf.read_text(encoding="utf-8")
            self.assertIn("Factory Baseline (@factory)", updated)
            self.assertIn("Snapshot 2026-12-01", updated)
            self.assertIn("module_path: boot():/amd-ucode.img", updated)


class KansoRustInstallerCliIntegrationTest(unittest.TestCase):
    def test_cli_binary_has_zero_gtk4_linkage(self) -> None:
        bin_path = _resolve_installer_cli_bin()
        proc = subprocess.run(["ldd", str(bin_path)], capture_output=True, text=True, check=True)
        for forbidden in ("libgtk-4", "libgdk", "libwayland", "libcairo", "libpango"):
            self.assertNotIn(forbidden, proc.stdout)

    def test_cli_autoinstall_dry_run_and_friendly_refusal(self) -> None:
        bin_path = _resolve_installer_cli_bin()
        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / "kanso-install.json"
            good.write_text(
                json.dumps(
                    {
                        "kanso": {
                            "keyboard": "us",
                            "timezone": "UTC",
                            "hostname": "kanso-vm",
                            "user": {"full_name": "Kanso", "username": "kanso", "password": "secret"},
                            "disk": {"target": "/dev/vda", "mode": "full_disk"},
                            "post_install_action": "poweroff",
                        }
                    }
                ),
                encoding="utf-8",
            )
            ok_proc = subprocess.run(
                [str(bin_path), "--autoinstall", str(good), "--dry-run"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(ok_proc.returncode, 77, ok_proc.stderr)
            self.assertIn("[8/8] (done)", ok_proc.stdout)

            bad = Path(tmp) / "bad.json"
            bad.write_text('{"kanso": {"username": "root", "password": "x"}}\n', encoding="utf-8")
            bad_proc = subprocess.run(
                [str(bin_path), "--autoinstall", str(bad), "--dry-run"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(bad_proc.returncode, 1)
            self.assertIn("unattended Kanso OS install refused or failed", bad_proc.stderr)
            self.assertNotIn("Traceback", bad_proc.stderr)

    def test_rpc_dry_run_round_trip(self) -> None:
        bin_path = _resolve_installer_cli_bin()
        requests = "\n".join(
            [
                json.dumps({"method": "preflight"}),
                json.dumps({"method": "discover_disks"}),
            ]
        ) + "\n"
        proc = subprocess.run(
            [str(bin_path), "--rpc", "--dry-run"],
            input=requests,
            capture_output=True,
            text=True,
            check=True,
        )
        lines = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        self.assertEqual(lines[0]["type"], "preflight")
        self.assertTrue(lines[0]["summary"]["dry_run"])
        self.assertEqual(lines[1]["type"], "disks")
        self.assertGreaterEqual(len(lines[1]["disks"]), 3)


class KansoVmImagePipelineTest(unittest.TestCase):
    def test_build_vm_image_validate_and_dry_run(self) -> None:
        val_proc = subprocess.run(
            [sys.executable, str(SCRIPTS_ISO_DIR / "build_vm_image.py"), "--validate", "--json"],
            capture_output=True,
            text=True,
            check=True,
        )
        val_data = json.loads(val_proc.stdout)
        self.assertTrue(val_data["ok"], val_data)
        self.assertEqual(val_data["errors"], [])

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "vm-out"
            dry_proc = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_ISO_DIR / "build_vm_image.py"),
                    "--dry-run",
                    "--write-quickstart",
                    "--output-dir",
                    str(out_dir),
                    "--json",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            payload = json.loads(dry_proc.stdout)
            plan = payload["plan"]
            self.assertEqual(
                plan["compress_command"][:7],
                ["qemu-img", "convert", "-c", "-O", "qcow2", "-o", "compression_type=zstd"],
            )
            quickstart = (out_dir / "QUICKSTART.md").read_text(encoding="utf-8")
            self.assertIn("Linux (QEMU / KVM)", quickstart)
            self.assertIn("Windows (QEMU for Windows", quickstart)
            self.assertIn("macOS (UTM)", quickstart)

    def test_live_bios_iso_packaging_contracts(self) -> None:
        profile_text = (ISO_DIR / "profiledef.sh").read_text(encoding="utf-8")
        self.assertIn("bios.syslinux", profile_text)
        self.assertTrue((ISO_DIR / "syslinux" / "syslinux.cfg").is_file())
        self.assertTrue((ISO_DIR / "syslinux" / "kanso_sys.cfg").is_file())
        packages = (ISO_DIR / "packages.x86_64").read_text(encoding="utf-8")
        self.assertIn("limine", packages)
        self.assertIn("syslinux", packages)


if __name__ == "__main__":
    unittest.main()
