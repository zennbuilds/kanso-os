"""Regression & unit tests for Milestone 3: Kanso OS Offline Btrfs ISO, kmscon TUI Installer & .qcow2 VM Pipeline."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
ISO_DIR = REPO_ROOT / "packaging" / "iso"
SCRIPTS_ISO_DIR = REPO_ROOT / "scripts" / "iso"
INSTALLER_SHARE_DIR = ISO_DIR / "airootfs" / "usr" / "share" / "kanso-iso"

if str(INSTALLER_SHARE_DIR) not in sys.path:
    sys.path.insert(0, str(INSTALLER_SHARE_DIR))
if str(SCRIPTS_ISO_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_ISO_DIR))

from kanso_installer import EXIT_POWEROFF, EXIT_RELOAD_KEYMAP, EXIT_TRY_LIVE  # noqa: E402
from kanso_installer.brand import (  # noqa: E402
    KANSO_BANNER_ASCII,
    KANSO_BANNER_UNICODE,
    PALETTE,
    render_banner,
    render_progress_bar,
)
from kanso_installer.cidata import (  # noqa: E402
    config_from_cidata_dict,
    discover_cidata_entry,
    discover_cidata_source,
    load_cidata_file,
    parse_cidata_text,
    resolve_cidata_keyboard,
)
from kanso_installer.disks import (  # noqa: E402
    BIOS_BOOT_GUID,
    MIN_BIOS_FREE_SPACE_MIB,
    MIN_FULL_DISK_MIB,
    DiskInfo,
    EFI_GUID,
    ExistingPartition,
    FreeRegion,
    boot_media_sources,
    build_partition_plan,
    disk_fingerprint,
    mbr_boot_code_present,
    parent_disk_path,
    parse_lsblk_disks,
    parse_parted_free_mib,
    parse_partition_table,
    partition_path,
    validate_disk_identity,
    validate_target_disk,
)
from kanso_installer.firmware import detect_firmware, normalize_firmware, resolve_firmware  # noqa: E402
from kanso_installer.engine import (  # noqa: E402
    InstallEngine,
    StepProgress,
    build_fstab,
    partition_hardware_packages,
    verify_sha256_manifest,
)
from kanso_installer.limine import (  # noqa: E402
    DetectedBootEntry,
    detect_efi_boot_entries,
    find_limine_bios_stage_file,
    generate_limine_conf,
    parse_limine_scan_output,
    require_bootloader_assets,
)
from kanso_installer.state import (  # noqa: E402
    InstallConfig,
    KEYBOARD_BY_CODE,
    WizardState,
    load_wizard_state,
    save_wizard_state,
    validate_password_pair,
    validate_timezone,
    write_keymap_reload_env,
)
from kanso_installer.tui import (  # noqa: E402
    KansoTUI,
    friendly_install_error,
    render_install_error,
    render_progress_dashboard,
    render_security_screen,
    render_step_rail,
    render_welcome_screen,
    write_install_error_log,
)
import build_vm_image  # noqa: E402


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
        self.assertIn('iso_name="kanso-os"', profile_text)
        self.assertIn('install_dir="kanso"', profile_text)
        self.assertIn("uefi.systemd-boot", profile_text)
        self.assertIn("/usr/local/bin/kanso-installer", profile_text)
        self.assertIn("/usr/local/bin/kanso-try-live", profile_text)

        pacman_text = (ISO_DIR / "pacman.conf").read_text(encoding="utf-8")
        self.assertIn("[kanso]\nSigLevel = Required TrustedOnly", pacman_text)
        self.assertNotIn("TrustAll", pacman_text)
        self.assertIn("fakeroot", (ISO_DIR / "builder/build-root-image.sh").read_text())
        self.assertIn("https://raw.githubusercontent.com/zennbuilds/kanso-os/main/$arch", pacman_text)

        pkgs = [
            line.strip()
            for line in (ISO_DIR / "packages.x86_64").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        for required in ("kmscon", "btrfs-progs", "cryptsetup", "limine", "python", "squashfs-tools", "efibootmgr"):
            self.assertIn(required, pkgs)
        for forbidden in ("base-devel", "rustup", "stow", "uv", "gcc", "cmake", "make"):
            self.assertNotIn(forbidden, pkgs)

    def test_zero_drift_root_image_and_offline_mirror_contracts(self) -> None:
        root_script = (ISO_DIR / "builder" / "build-root-image.sh").read_text(encoding="utf-8")
        self.assertIn("kanso-meta", root_script)
        self.assertIn("compress-force=zstd:15", root_script)
        self.assertIn("@factory", root_script)
        self.assertIn("/etc/machine-id", root_script)
        self.assertIn("/etc/pacman.d/gnupg", root_script)
        self.assertIn("kanso-fallback.efi", root_script)
        self.assertIn("kanso-root.sfs", root_script)
        self.assertIn("kanso-try.sfs", root_script)
        # Ensure Try Kanso Live stages installer binaries & Python modules into TRY_ROOT.
        self.assertIn("kanso-installer", root_script)
        self.assertIn("kanso-hardware-detect", root_script)
        self.assertIn("kanso-limine-snapshots", root_script)
        self.assertIn("usr/share/kanso-iso", root_script)

        # Dry-run offline mirror filters out already-installed packages in root pkglist.
        with tempfile.TemporaryDirectory() as tmp:
            pkglist = Path(tmp) / "kanso-root.pkglist"
            pkglist.write_text("mesa\nintel-ucode\n", encoding="utf-8")
            proc = subprocess.run(
                [
                    "bash",
                    str(ISO_DIR / "builder" / "build-offline-mirror.sh"),
                    "--root-pkglist",
                    str(pkglist),
                    "--dry-run",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("offline.db.tar.gz", proc.stdout)
            self.assertIn("SHA256SUMS", proc.stdout)
            self.assertIn("nvidia-open-dkms", proc.stdout)
            self.assertIn("amd-ucode", proc.stdout)
            delta_line = next(line for line in proc.stdout.splitlines() if "delta_packages:" in line)
            delta_tokens = delta_line.split("delta_packages:", 1)[1].split()
            self.assertNotIn("mesa", delta_tokens)
            self.assertNotIn("intel-ucode", delta_tokens)

    def test_build_iso_dry_run_supports_local_repo_and_r2_url(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # Include spaces in --local-repo path to guard against unquoted word-splitting.
            local_repo = Path(tmp) / "local kanso repo"
            local_repo.mkdir()
            proc = subprocess.run(
                [
                    "bash",
                    str(ISO_DIR / "builder" / "build-iso.sh"),
                    "--local-repo",
                    str(local_repo),
                    "--dry-run",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn(str(local_repo), proc.stdout)
            self.assertIn("kanso-root.sfs", proc.stdout)
            self.assertIn("kanso-try.sfs", proc.stdout)
            self.assertIn("offline.db.tar.gz", proc.stdout)

    def test_zero_zen_or_religious_symbolism_across_owned_files(self) -> None:
        legacy_tokens = (
            "dev.zen_dotfiles",
            "org.zen_desktop",
            "zen-dotfiles",
            "zen-login.png",
            "zen-mark.png",
        )
        religious_tokens = ("enso", "lotus", "buddha", "torii")
        for path in sorted(ISO_DIR.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore").lower()
            for token in legacy_tokens + religious_tokens:
                self.assertNotIn(token, text, f"Forbidden token {token!r} in {path.relative_to(REPO_ROOT)}")

        for path in sorted(SCRIPTS_ISO_DIR.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore").lower()
            for token in religious_tokens:
                self.assertNotIn(token, text, f"Forbidden token {token!r} in {path.relative_to(REPO_ROOT)}")
            if path.name != "build_vm_image.py":
                for token in legacy_tokens:
                    self.assertNotIn(token, text, f"Forbidden token {token!r} in {path.relative_to(REPO_ROOT)}")


class KansoInstallerBrandAndStateTest(unittest.TestCase):
    def test_brand_palette_and_geometric_banner(self) -> None:
        self.assertEqual(PALETTE.bg_canvas, "#080B10")
        self.assertEqual(PALETTE.bg_void, "#000000")
        self.assertEqual(PALETTE.accent, "#62D6F5")
        self.assertEqual(len(KANSO_BANNER_UNICODE), 16)
        self.assertEqual(len(KANSO_BANNER_ASCII), 16)
        self.assertEqual(len(render_banner(color=False)), 16)
        self.assertIn("50%", render_progress_bar(0.5, width=20, color=False))

    def test_exit_75_state_persistence_and_keymap_reload_env(self) -> None:
        self.assertEqual(EXIT_RELOAD_KEYMAP, 75)
        self.assertEqual(EXIT_TRY_LIVE, 76)
        self.assertEqual(EXIT_POWEROFF, 77)

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            state_file = state_dir / "state.json"
            state = WizardState(
                step=1,
                config=InstallConfig(
                    keyboard_code="de",
                    timezone="Europe/Berlin",
                    username="alice",
                    hostname="kanso-book",
                    target_disk="/dev/nvme0n1",
                ),
                keymap_reloaded=True,
            )
            save_wizard_state(state, state_file)
            loaded = load_wizard_state(state_file)
            self.assertEqual(loaded.step, 1)
            self.assertTrue(loaded.keymap_reloaded)
            self.assertEqual(loaded.config.keyboard_code, "de")
            self.assertEqual(loaded.config.keyboard.xkb_layout, "de")
            self.assertEqual(loaded.config.keyboard.vconsole_keymap, "de-latin1")

            env_path = write_keymap_reload_env(KEYBOARD_BY_CODE["de"], state_dir)
            env_text = env_path.read_text(encoding="utf-8")
            self.assertIn("KANSO_XKB_LAYOUT=de", env_text)
            self.assertIn("KANSO_VCONSOLE_KEYMAP=de-latin1", env_text)

    def test_tui_screens_render_cleanly(self) -> None:
        welcome = render_welcome_screen(color=False)
        self.assertIn("Install Kanso OS", welcome)
        self.assertIn("Try Kanso Live", welcome)

        rail = render_step_rail(3, color=False)
        self.assertIn("✓ 1 Locale", rail)
        self.assertIn("[ 3 Disk ]", rail)

        state_off = WizardState(config=InstallConfig(luks_enabled=False))
        sec_off = render_security_screen(state_off, color=False)
        self.assertIn("DISABLED", sec_off)
        self.assertNotIn("2.4GHz", sec_off)

        state_on = WizardState(config=InstallConfig(luks_enabled=True))
        sec_on = render_security_screen(state_on, color=False)
        self.assertIn("ENABLED (LUKS2", sec_on)
        self.assertIn("2.4GHz", sec_on)
        self.assertIn("wired", sec_on.lower())

        dash = render_progress_dashboard(
            StepProgress(index=4, total=8, name=InstallEngine.STAGE_NAMES[3], status="running", detail="Extracting"),
            completed=list(InstallEngine.STAGE_NAMES[:3]),
            elapsed_seconds=12.4,
            color=False,
        )
        self.assertIn("Installing Kanso OS", dash)
        self.assertIn("✓ Verify offline media", dash)
        self.assertIn("Write kanso-root.sfs", dash)


class KansoDiskPartitionPlannerTest(unittest.TestCase):
    def _windows_dual_boot_disk(self) -> DiskInfo:
        lsblk_json = json.dumps(
            {
                "blockdevices": [
                    {
                        "name": "nvme0n1",
                        "path": "/dev/nvme0n1",
                        "type": "disk",
                        "size": 512 * (1024 ** 3),
                        "model": "Samsung 990 Pro",
                        "tran": "nvme",
                        "rm": False,
                        "children": [
                            {
                                "name": "nvme0n1p1",
                                "path": "/dev/nvme0n1p1",
                                "size": 512 * (1024 ** 2),
                                "fstype": "vfat",
                                "parttype": EFI_GUID,
                                "label": "SYSTEM",
                            },
                            {
                                "name": "nvme0n1p2",
                                "path": "/dev/nvme0n1p2",
                                "size": 250 * (1024 ** 3),
                                "fstype": "ntfs",
                                "parttype": "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7",
                                "label": "Windows",
                            },
                        ],
                    }
                ]
            }
        )
        parted_out = "\n".join(
            [
                "BYT;",
                "/dev/nvme0n1:524288MiB:nvme:512:512:gpt:Samsung 990 Pro:;",
                "1:1.00MiB:513MiB:512MiB:fat32:EFI system partition:boot, esp;",
                "2:513MiB:256513MiB:256000MiB:ntfs:Basic data partition:msftdata;",
                "1:256513MiB:524287MiB:267774MiB:free;",
            ]
        )
        disks = parse_lsblk_disks(lsblk_json, {"/dev/nvme0n1": parted_out})
        self.assertEqual(len(disks), 1)
        return disks[0]

    def test_parse_parted_free_space_and_windows_detection(self) -> None:
        disk = self._windows_dual_boot_disk()
        self.assertIn("Windows", disk.detected_oses)
        self.assertIsNotNone(disk.existing_esp)
        self.assertEqual(disk.existing_esp.path, "/dev/nvme0n1p1")
        self.assertIsNotNone(disk.largest_free_region)
        self.assertEqual(disk.largest_free_region.start_mib, 256513)

    def test_full_disk_plan_with_luks2(self) -> None:
        disk = self._windows_dual_boot_disk()
        plan = build_partition_plan(disk, mode="full_disk", luks_enabled=True)
        self.assertTrue(plan.wipe_disk)
        self.assertTrue(plan.esp_partition.format_partition)
        self.assertEqual(plan.esp_partition.path, "/dev/nvme0n1p1")
        self.assertEqual(plan.root_partition.path, "/dev/nvme0n1p2")
        self.assertEqual(plan.root_partition.filesystem, "luks2+btrfs")
        preview = plan.render_preview()
        self.assertIn("Full Disk", preview)
        self.assertIn("LUKS2", preview)
        self.assertIn("2.4GHz", preview)

    def test_free_space_dual_boot_preserves_windows_and_reuses_esp(self) -> None:
        disk = self._windows_dual_boot_disk()
        plan = build_partition_plan(disk, mode="free_space", luks_enabled=False)
        self.assertFalse(plan.wipe_disk)
        self.assertFalse(plan.esp_partition.format_partition, "Shared Windows ESP must NEVER be formatted!")
        self.assertEqual(plan.esp_partition.path, "/dev/nvme0n1p1")
        self.assertEqual(plan.root_partition.path, "/dev/nvme0n1p3")
        self.assertEqual(plan.root_partition.start_mib, 256513)
        self.assertEqual(len(plan.preserved_partitions), 1)
        self.assertEqual(plan.preserved_partitions[0].path, "/dev/nvme0n1p2")
        preview = plan.render_preview()
        self.assertIn("KEEP", preview)
        self.assertIn("REUSE", preview)
        self.assertIn("Windows", preview)

    def test_free_space_without_esp_creates_new_esp_inside_free_region(self) -> None:
        disk = DiskInfo(
            path="/dev/sda",
            model="Crucial MX500",
            size_bytes=200 * (1024 ** 3),
            partitions=(
                ExistingPartition(
                    path="/dev/sda1",
                    number=1,
                    start_mib=1,
                    end_mib=100 * 1024,
                    size_mib=100 * 1024 - 1,
                    fstype="ext4",
                    os_hint="Linux (ext4)",
                ),
            ),
            free_regions=(FreeRegion(start_mib=100 * 1024, end_mib=200 * 1024 - 2),),
        )
        plan = build_partition_plan(disk, mode="free_space", luks_enabled=False)
        self.assertTrue(plan.esp_partition.format_partition)
        self.assertEqual(plan.esp_partition.path, "/dev/sda2")
        self.assertEqual(plan.root_partition.path, "/dev/sda3")
        self.assertEqual(plan.esp_partition.start_mib, 100 * 1024)

    def test_free_space_rejects_overlap_and_too_small_region(self) -> None:
        disk = self._windows_dual_boot_disk()
        with self.assertRaisesRegex(ValueError, "overlaps"):
            build_partition_plan(disk, mode="free_space", free_region=FreeRegion(1000, 30000))
        with self.assertRaisesRegex(ValueError, "20 GiB minimum"):
            build_partition_plan(disk, mode="free_space", free_region=FreeRegion(256513, 256513 + 8192))

    def test_parse_parted_free_mib_direct(self) -> None:
        sample = "\n".join(
            [
                "BYT;",
                "/dev/vda:65536MiB:virtblk:512:512:gpt:Virtio Block Device:;",
                "1:1.00MiB:65535MiB:65534MiB:free;",
            ]
        )
        parts, free = parse_parted_free_mib(sample)
        self.assertEqual(parts, [])
        self.assertEqual(len(free), 1)
        self.assertEqual(free[0].size_mib, 65534)


class KansoBetaHardwareHardeningTest(unittest.TestCase):
    def _disk(self, path="/dev/sda", size_gib=64, **kwargs):
        return DiskInfo(path=path, model=kwargs.pop("model", "Test Drive"), size_bytes=size_gib * 1024**3, **kwargs)

    def test_partition_path_matrix_and_parent_lookup(self) -> None:
        self.assertEqual(partition_path("/dev/sda", 1), "/dev/sda1")
        self.assertEqual(partition_path("/dev/nvme0n1", 2), "/dev/nvme0n1p2")
        self.assertEqual(partition_path("/dev/mmcblk0", 1), "/dev/mmcblk0p1")
        self.assertEqual(partition_path("/dev/vda", 3), "/dev/vda3")
        self.assertEqual(partition_path("/dev/loop0", 1), "/dev/loop0p1")
        with self.assertRaises(ValueError):
            partition_path("", 1)
        self.assertEqual(parent_disk_path("/dev/nvme0n1p1", ("/dev/sda", "/dev/nvme0n1")), "/dev/nvme0n1")
        self.assertEqual(parent_disk_path("/dev/nvme0n1p128", ("/dev/sda", "/dev/nvme0n1")), "/dev/nvme0n1")
        self.assertIsNone(parent_disk_path("/dev/sdz9", ("/dev/sda",)))

    def test_minimum_disk_size_guard_is_human_readable(self) -> None:
        tiny = self._disk(size_gib=8)
        with self.assertRaisesRegex(ValueError, "too small.*20"):
            build_partition_plan(tiny, mode="full_disk")
        # A disk that passes the root minimum but not ESP+root must be refused.
        barely = DiskInfo(path="/dev/sda", model="Small SSD", size_bytes=(MIN_FULL_DISK_MIB - 1) * 1024 * 1024)
        with self.assertRaisesRegex(ValueError, "EFI \\+ .* Btrfs root"):
            build_partition_plan(barely, mode="full_disk")
        exact = DiskInfo(path="/dev/sda", model="Exact SSD", size_bytes=MIN_FULL_DISK_MIB * 1024 * 1024)
        plan = build_partition_plan(exact, mode="full_disk")
        self.assertEqual(plan.root_partition.size_mib, 20 * 1024)

    def test_boot_media_and_mounted_disks_are_refused(self) -> None:
        boot = self._disk(path="/dev/sdb", is_boot_media=True)
        with self.assertRaisesRegex(ValueError, "live USB boot media"):
            validate_target_disk(boot)
        with self.assertRaisesRegex(ValueError, "live USB boot media"):
            build_partition_plan(boot, mode="full_disk")

        mounted = self._disk(
            partitions=(
                ExistingPartition(
                    path="/dev/sda1", number=1, start_mib=1, end_mib=1025, size_mib=1024,
                    fstype="vfat", mountpoint="/run/media/user/USB",
                ),
            )
        )
        with self.assertRaisesRegex(ValueError, "busy.*mounted at /run/media/user/USB"):
            validate_target_disk(mounted)

        mounts = "/dev/sdb1 /run/archiso/bootmnt iso9660 ro 0 0\n/dev/sda2 / ext4 rw 0 0\n"
        self.assertEqual(boot_media_sources(mounts), {"/dev/sdb1"})

        # lsblk iso9660 / bootmnt mountpoints also mark boot media directly.
        lsblk_usb = json.dumps({
            "blockdevices": [{
                "name": "sdb", "path": "/dev/sdb", "type": "disk", "size": 32 * 1024**3,
                "model": "SanDisk USB", "tran": "usb", "rm": True, "fstype": "iso9660",
                "children": [{
                    "name": "sdb1", "path": "/dev/sdb1", "size": 4 * 1024**3,
                    "fstype": "iso9660", "mountpoints": ["/run/archiso/bootmnt"],
                }],
            }]
        })
        parsed_usb = parse_lsblk_disks(lsblk_usb)
        self.assertEqual(len(parsed_usb), 1)
        self.assertTrue(parsed_usb[0].is_boot_media)

    def test_lsblk_mountpoints_and_full_disk_erase_preview(self) -> None:
        payload = json.dumps({
            "blockdevices": [{
                "name": "sda", "path": "/dev/sda", "type": "disk", "size": 128 * 1024**3,
                "model": "Crucial MX500", "tran": "sata", "rm": False,
                "children": [{
                    "name": "sda1", "path": "/dev/sda1", "size": 120 * 1024**3,
                    "fstype": "ext4", "parttype": "", "label": "oldroot",
                    "mountpoints": ["/run/media/user/disk"],
                }],
            }]
        })
        disks = parse_lsblk_disks(payload)
        self.assertEqual(disks[0].partitions[0].mountpoint, "/run/media/user/disk")
        self.assertEqual([p.path for p in disks[0].mounted_partitions], ["/dev/sda1"])

        disk = DiskInfo(
            path="/dev/nvme0n1", model="WD Black", size_bytes=512 * 1024**3,
            partitions=(
                ExistingPartition(path="/dev/nvme0n1p1", number=1, start_mib=1, end_mib=513,
                                  size_mib=512, fstype="vfat", parttype=EFI_GUID, os_hint="EFI System Partition"),
                ExistingPartition(path="/dev/nvme0n1p2", number=2, start_mib=513, end_mib=200000,
                                  size_mib=199487, fstype="ntfs", os_hint="Windows"),
            ),
        )
        preview = build_partition_plan(disk, mode="full_disk").render_preview()
        self.assertIn("WD Black", preview)
        self.assertIn("ERASE", preview)
        self.assertIn("/dev/nvme0n1p2", preview)
        self.assertIn("Windows", preview)

    def test_reuse_esp_must_actually_be_an_esp(self) -> None:
        disk = self._disk(size_gib=200,
            partitions=(
                ExistingPartition(path="/dev/sda1", number=1, start_mib=1, end_mib=100 * 1024,
                                  size_mib=100 * 1024 - 1, fstype="ext4"),
            ),
            free_regions=(FreeRegion(100 * 1024, 130 * 1024),),
        )
        with self.assertRaisesRegex(ValueError, "does not look like an EFI"):
            build_partition_plan(disk, mode="free_space", reuse_esp_path="/dev/sda1")

    def test_input_validation_user_host_tz_password(self) -> None:
        base = dict(password="pw with $ymbols;`echo`", target_disk="/dev/sda")
        for bad_user in ("root", "live", "Root", "1up", "a b", "user;rm"):
            cfg = InstallConfig(username=bad_user, hostname="kanso", **base)
            self.assertTrue(any("Username" in e for e in cfg.validate()), bad_user)
        for bad_host in ("-bad", "bad_host", "bad.", "a" * 64, ""):
            cfg = InstallConfig(username="alice", hostname=bad_host, **base)
            self.assertTrue(any("Hostname" in e for e in cfg.validate()), bad_host)
        self.assertTrue(validate_timezone("UTC"))
        self.assertTrue(validate_timezone("Europe/London"))
        self.assertTrue(validate_timezone("America/Argentina/Buenos_Aires"))
        for bad_tz in ("", "../etc/passwd", "Europe/London;rm -rf", "Europe London", "/etc/localtime"):
            self.assertFalse(validate_timezone(bad_tz), bad_tz)
        # Spaces/quotes/metacharacters in passwords are legitimate input.
        cfg = InstallConfig(username="alice", hostname="kanso-box", **base)
        self.assertEqual([e for e in cfg.validate() if "assword" in e], [])
        cfg_newline = InstallConfig(username="alice", hostname="kanso-box", password="abc\nroot:x", target_disk="/dev/sda")
        self.assertTrue(any("line break" in e for e in cfg_newline.validate()))
        self.assertEqual(validate_password_pair("a b$;c", "a b$;c"), [])
        self.assertTrue(validate_password_pair("abc", "abd"))
        self.assertTrue(validate_password_pair("ab", "ab"))
        # Display name colons (rejected by useradd -c), bad locale, and disk traversal are rejected.
        cfg_colon = InstallConfig(username="alice", hostname="kanso-box", full_name="Alice:Admin", **base)
        self.assertTrue(any("Display name" in e for e in cfg_colon.validate()))
        cfg_locale = InstallConfig(username="alice", hostname="kanso-box", locale="en_US.UTF-8\nFOO=1", **base)
        self.assertTrue(any("locale" in e.lower() for e in cfg_locale.validate()))
        cfg_disk = InstallConfig(username="alice", hostname="kanso-box", password="pw with $ymbols", target_disk="/dev/../etc/passwd")
        self.assertTrue(any("Target disk" in e for e in cfg_disk.validate()))
        with tempfile.TemporaryDirectory() as tmp:
            sf = Path(tmp) / "state.json"
            save_wizard_state(WizardState(step=2, config=cfg), sf)
            self.assertEqual(sf.stat().st_mode & 0o777, 0o600)

    def _hardware_detect(self, tmp: Path, *, cpu: str, pci: str, vendor: str = "Desktop-PC") -> dict:
        cpuinfo = tmp / "cpuinfo"
        cpuinfo.write_text(cpu, encoding="utf-8")
        pcifile = tmp / "lspci.txt"
        pcifile.write_text(pci, encoding="utf-8")
        dmi = tmp / "dmi"
        dmi.mkdir()
        (dmi / "sys_vendor").write_text(vendor + "\n", encoding="utf-8")
        (dmi / "product_name").write_text("Test Machine\n", encoding="utf-8")
        env = {
            **os.environ,
            "KANSO_HARDWARE_CPUINFO": str(cpuinfo),
            "KANSO_HARDWARE_PCI_FILE": str(pcifile),
            "KANSO_HARDWARE_DMI_ROOT": str(dmi),
        }
        proc = subprocess.run(
            ["bash", str(ISO_DIR / "airootfs" / "usr" / "local" / "bin" / "kanso-hardware-detect"), "--json"],
            capture_output=True, text=True, check=True, env=env,
        )
        return json.loads(proc.stdout)

    def test_hardware_detect_matrix_and_offline_mirror_alignment(self) -> None:
        mirror_text = (ISO_DIR / "builder" / "build-offline-mirror.sh").read_text(encoding="utf-8")
        candidates = set()
        in_block = False
        for line in mirror_text.splitlines():
            if "HARDWARE_DELTA_CANDIDATES=(" in line:
                in_block = True
                continue
            if in_block:
                stripped = line.strip()
                if stripped.startswith(")"):
                    break
                if stripped and not stripped.startswith("#"):
                    candidates.add(stripped)
        self.assertIn("nvidia-open-dkms", candidates)
        self.assertIn("mesa", candidates)

        intel = "model name\t: GenuineIntel CPU\n"
        amd = "model name\t: AuthenticAMD CPU\n"
        cases = [
            # Desktop PC, AMD CPU + NVIDIA GPU, Ethernet only (must NOT false-match ATI in "VGA compatible")
            (amd, "01:00.0 VGA compatible controller: NVIDIA Corporation GA106 [GeForce RTX 3060]\n", ["nvidia"]),
            # Laptop Intel iGPU only
            (intel, "00:02.0 VGA compatible controller: Intel Corporation UHD Graphics\n", ["intel"]),
            # Hybrid Optimus Intel + NVIDIA
            (intel, "00:02.0 VGA compatible controller: Intel Corporation Iris Xe\n01:00.0 3D controller: NVIDIA Corporation GA107M\n", ["nvidia", "intel"]),
            # AMD desktop iGPU/discrete
            (amd, "03:00.0 VGA compatible controller: Advanced Micro Devices [AMD/ATI] Navi 24\n", ["amd"]),
            # VM via PCI virtio
            (intel, "00:01.0 VGA compatible controller: Red Hat, Inc. Virtio GPU\n", ["vm"]),
            # VM via DMI only (lspci missing/empty)
            (amd, "", ["vm"]),
            # Unknown/fallback: no PCI display line, no VM hint
            (intel, "00:1f.3 Audio device: Intel Corporation HD Audio\n", ["fallback"]),
        ]
        vendors_seen = []
        for idx, (cpu, pci, expect_vendors) in enumerate(cases):
            with tempfile.TemporaryDirectory() as tmp_s:
                vendor = "QEMU" if idx == 5 else "Desktop-PC"
                result = self._hardware_detect(Path(tmp_s), cpu=cpu, pci=pci, vendor=vendor)
            self.assertEqual(result["gpu_vendors"], expect_vendors, f"case {idx}: {result}")
            vendors_seen.append(expect_vendors[0])
            self.assertLessEqual(set(result["packages"]), candidates, f"case {idx} emits non-mirror packages")
            self.assertTrue(result["packages"], f"case {idx} emitted no packages")
            if "nvidia" in expect_vendors:
                self.assertIn("nvidia-open-dkms", result["packages"])
                self.assertTrue(any("Turing" in w for w in result["warnings"]))
        self.assertEqual(vendors_seen, ["nvidia", "intel", "nvidia", "amd", "vm", "vm", "fallback"])

    def test_hardware_package_partitioning_core_strict_optional_skipped(self) -> None:
        installable, skipped = partition_hardware_packages(
            ["mesa", "thermald", "vpl-gpu-rt"], {"mesa", "intel-ucode"}
        )
        self.assertEqual(installable, ["mesa"])
        self.assertEqual(skipped, ["thermald", "vpl-gpu-rt"])
        with self.assertRaisesRegex(RuntimeError, "missing required hardware"):
            partition_hardware_packages(["mesa"], {"thermald"})
        # Core packages already installed in kanso-root.sfs (omitted from the
        # offline delta mirror by build-offline-mirror.sh) are already satisfied.
        installable, skipped = partition_hardware_packages(
            ["intel-ucode", "mesa", "vulkan-virtio", "spice-vdagent"],
            {"intel-ucode", "vulkan-virtio"},
            already_installed={"mesa"},
        )
        self.assertEqual(installable, ["intel-ucode", "vulkan-virtio"])
        self.assertEqual(skipped, ["spice-vdagent"])
        # Empty availability listing keeps everything (pacman stays strict).
        installable, skipped = partition_hardware_packages(["mesa", "thermald"], set())
        self.assertEqual(installable, ["mesa", "thermald"])
        self.assertEqual(skipped, [])

    def test_engine_cleans_up_mounts_and_luks_on_failure(self) -> None:
        disk = DiskInfo(path="/dev/vda", model="VirtIO", size_bytes=64 * 1024**3)
        plan = build_partition_plan(disk, mode="full_disk", luks_enabled=True)
        cfg = InstallConfig(
            username="kanso",
            password="test-password",
            hostname="kanso-box",
            target_disk="/dev/vda",
            disk_mode="full_disk",
            luks_enabled=True,
            luks_passphrase="very-secure-passphrase",
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            payload = root / "payload"
            payload.mkdir()
            (payload / "kanso-root.sfs").write_bytes(b"sfs")
            target = root / "target"
            (target / "boot").mkdir(parents=True)
            recorded: list[list[str]] = []

            engine = InstallEngine(
                cfg, plan, payload_dir=payload, target_root=target, dry_run=False, detected_hardware_packages=["mesa"]
            )

            def fake_run(argv, *, input_text=None, check=True):
                recorded.append(list(argv))
                if argv[0] == "arch-chroot":
                    raise RuntimeError("simulated stage 4 failure")
                return ""

            engine._run = fake_run  # type: ignore[method-assign]
            with patch("kanso_installer.engine.discover_disks", return_value=[disk]), self.assertRaisesRegex(
                RuntimeError, "simulated stage 4 failure"
            ):
                engine.run()
            self.assertIn(["umount", "-R", str(target)], recorded)
            self.assertIn(["cryptsetup", "close", "cryptroot"], recorded)

    def test_engine_passes_special_character_passwords_via_stdin_not_shell(self) -> None:
        disk = DiskInfo(path="/dev/vda", model="VirtIO", size_bytes=64 * 1024**3)
        plan = build_partition_plan(disk, mode="full_disk", luks_enabled=True)
        cfg = InstallConfig(
            username="kanso", password="p@$$ `id`; $(reboot) 'x'", hostname="kanso-box",
            target_disk="/dev/vda", disk_mode="full_disk", luks_enabled=True,
            luks_passphrase="luks pass $phrase;`x`",
        )
        engine = InstallEngine(cfg, plan, dry_run=True, detected_hardware_packages=["mesa"])
        report = engine.run()
        self.assertTrue(report.ok)
        for cmd in report.commands:
            joined = " ".join(cmd)
            self.assertNotIn("p@$$", joined)
            self.assertNotIn("luks pass", joined)
            # Passwords must never be interpolated into a shell command string.
            self.assertNotIn("bash", cmd[:2])

    def test_friendly_install_error_and_log(self) -> None:
        title, hint = friendly_install_error(RuntimeError("Command ['pacman', '-S', 'x'] failed: target not found"))
        self.assertIn("offline", title.lower())
        self.assertIn("retry", hint.lower())
        rendered = render_install_error(ValueError("/dev/sda is too small"), color=False)
        self.assertIn("disk layout", rendered.lower())
        self.assertNotIn("Traceback", rendered)
        with tempfile.TemporaryDirectory() as tmp:
            log = write_install_error_log(RuntimeError("boom"), [["sgdisk", "--zap-all", "/dev/sda"]], Path(tmp) / "install-error.log")
            text = log.read_text(encoding="utf-8")
            self.assertIn("boom", text)
            self.assertIn("sgdisk", text)

    def test_try_live_dry_run_is_repeatable(self) -> None:
        script = ISO_DIR / "airootfs" / "usr" / "local" / "bin" / "kanso-try-live"
        for _ in range(2):
            proc = subprocess.run(["bash", str(script), "--dry-run"], capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("soft-reboot", proc.stdout)
            self.assertIn("verify_media: false", proc.stdout)
        verify_proc = subprocess.run(
            ["bash", str(script), "--dry-run", "--verify"], capture_output=True, text=True, check=False
        )
        self.assertEqual(verify_proc.returncode, 0, verify_proc.stderr)
        self.assertIn("verify_media: true", verify_proc.stdout)
        with tempfile.TemporaryDirectory() as tmp:
            fake_cmdline = Path(tmp) / "cmdline"
            fake_cmdline.write_text("quiet kanso.verify_live=1 loglevel=3\n", encoding="utf-8")
            env = {**os.environ, "KANSO_PROC_CMDLINE": str(fake_cmdline)}
            cmd_proc = subprocess.run(
                ["bash", str(script), "--dry-run"], capture_output=True, text=True, env=env, check=False
            )
            self.assertEqual(cmd_proc.returncode, 0, cmd_proc.stderr)
            self.assertIn("verify_media: true", cmd_proc.stdout)
            fake_cmdline.write_text("quiet foo.kanso.verify_live=1 loglevel=3\n", encoding="utf-8")
            neg_proc = subprocess.run(
                ["bash", str(script), "--dry-run"], capture_output=True, text=True, env=env, check=False
            )
            self.assertEqual(neg_proc.returncode, 0, neg_proc.stderr)
            self.assertIn("verify_media: false", neg_proc.stdout)
        text = script.read_text(encoding="utf-8")
        self.assertIn("flock -n", text)
        self.assertIn("already starting", text)
        self.assertIn("exec 9>&-", text)
        self.assertIn('idle_cfg["lock"] = 0', text)
        self.assertIn("allow_lock=False", text)
        efi_verify = (ISO_DIR / "efiboot" / "loader" / "entries" / "03-kanso-iso-verify.conf").read_text(encoding="utf-8")
        self.assertIn("kanso.verify_live=1", efi_verify)
        sys_cfg = (ISO_DIR / "syslinux" / "kanso_sys.cfg").read_text(encoding="utf-8")
        self.assertIn("LABEL kanso_verify", sys_cfg)
        self.assertIn("kanso.verify_live=1", sys_cfg)


class KansoInstallerSafetyAuditTest(unittest.TestCase):
    """One fixture per safety pass: wrong disk, stale selection, dual-boot
    overlap, interrupted install, and retry. All fixtures are in-memory
    DiskInfo objects or temp files — no real block device is ever touched."""

    def _windows_disk(self, *, model="Samsung 990 Pro", size_gib=512) -> DiskInfo:
        return DiskInfo(
            path="/dev/nvme0n1",
            model=model,
            size_bytes=size_gib * (1024**3),
            partitions=(
                ExistingPartition(path="/dev/nvme0n1p1", number=1, start_mib=1, end_mib=513,
                                  size_mib=512, fstype="vfat", parttype=EFI_GUID, os_hint="EFI System Partition"),
                ExistingPartition(path="/dev/nvme0n1p2", number=2, start_mib=513, end_mib=256513,
                                  size_mib=256000, fstype="ntfs", os_hint="Windows"),
            ),
            free_regions=(FreeRegion(256513, 524287),),
        )

    def test_wrong_disk_engine_refuses_config_plan_mismatch(self) -> None:
        # Pass 1 — wrong disk: the engine must never zap the planned drive
        # when the config names a different target.
        disk = DiskInfo(path="/dev/vdb", model="Victim Drive", size_bytes=64 * (1024**3))
        plan = build_partition_plan(disk, mode="full_disk")
        cfg = InstallConfig(username="kanso", password="test-password", hostname="kanso-box",
                            target_disk="/dev/vda", disk_mode="full_disk")
        engine = InstallEngine(cfg, plan, dry_run=True)
        with self.assertRaisesRegex(ValueError, "does not match the planned drive"):
            engine.run()
        self.assertEqual(engine.report.commands, [], "no sgdisk/mkfs command may be issued on mismatch")

    def test_stale_selection_fingerprint_bounds_and_tui_step_back(self) -> None:
        # Pass 2 — stale selection: same path, different physical drive.
        original = self._windows_disk()
        fingerprint = disk_fingerprint(original)
        self.assertEqual(fingerprint, disk_fingerprint(self._windows_disk()))
        replaced = self._windows_disk(model="WD Black SN850")
        with self.assertRaisesRegex(ValueError, "no longer matches"):
            validate_disk_identity(replaced, fingerprint)
        validate_disk_identity(original, fingerprint)  # unchanged drive stays valid
        validate_disk_identity(replaced, "")  # legacy/cidata configs without fingerprint
        # Identical twin drives (same model/size/layout) differ only by serial.
        twin_a = self._windows_disk()
        twin_b = DiskInfo(path=twin_a.path, model=twin_a.model, size_bytes=twin_a.size_bytes,
                          partitions=twin_a.partitions, free_regions=twin_a.free_regions, serial="SERIAL-B")
        twin_a = DiskInfo(path=twin_a.path, model=twin_a.model, size_bytes=twin_a.size_bytes,
                          partitions=twin_a.partitions, free_regions=twin_a.free_regions, serial="SERIAL-A")
        self.assertNotEqual(disk_fingerprint(twin_a), disk_fingerprint(twin_b))
        serial_payload = json.dumps({"blockdevices": [{
            "name": "sda", "path": "/dev/sda", "type": "disk", "size": 64 * (1024**3), "serial": "  SERIAL-A  ",
        }]})
        self.assertEqual(parse_lsblk_disks(serial_payload)[0].serial, "SERIAL-A")

        # A free region persisted from a larger drive must not be reused on a smaller one.
        small = self._windows_disk(size_gib=64)
        with self.assertRaisesRegex(ValueError, "outside drive"):
            build_partition_plan(small, mode="free_space", free_region=FreeRegion(256513, 524287))
        with self.assertRaisesRegex(ValueError, "outside drive"):
            build_partition_plan(original, mode="free_space", free_region=FreeRegion(0, 60000))

        # The TUI must send a stale step-5 install back to disk selection.
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "state.json"
            tui = KansoTUI(state_file=state_file, disks_provider=lambda: [replaced])
            tui._clear = lambda: None  # type: ignore[method-assign]
            tui._pause = lambda prompt="": None  # type: ignore[method-assign]
            tui.state = WizardState(
                step=5,
                config=InstallConfig(
                    username="kanso", password="test-password", hostname="kanso-box",
                    target_disk="/dev/nvme0n1", target_disk_fingerprint=fingerprint,
                    disk_mode="free_space", free_space_start_mib=256513, free_space_end_mib=524287,
                    reuse_esp_path="/dev/nvme0n1p1",
                ),
                confirmed_destructive=True,
            )
            save_wizard_state(tui.state, state_file)
            self.assertIsNone(tui._step_install())
            self.assertEqual(tui.state.step, 3)
            self.assertFalse(tui.state.confirmed_destructive)
            self.assertEqual(load_wizard_state(state_file).step, 3)

    def test_corrupt_and_wrong_typed_state_recovers_without_crash(self) -> None:
        # Pass 2 (persisted state) — corruption must restart the wizard, not brick it.
        with tempfile.TemporaryDirectory() as tmp:
            sf = Path(tmp) / "state.json"
            sf.write_text("{corrupt json", encoding="utf-8")
            self.assertEqual(load_wizard_state(sf).step, 0)
            sf.write_text(
                json.dumps({"step": 5, "config": {
                    "disk_mode": "free_space", "free_space_start_mib": "1000",
                    "free_space_end_mib": "90000", "target_disk": "/dev/nvme0n1",
                    "password": "test-password",
                }}),
                encoding="utf-8",
            )
            loaded = load_wizard_state(sf)
            self.assertIsNone(loaded.config.free_space_start_mib)
            self.assertTrue(any("boundaries" in e for e in loaded.config.validate()), loaded.config.validate())
            # Wrong-typed cidata bounds surface as a validation error, not TypeError.
            with self.assertRaisesRegex(ValueError, "integers"):
                config_from_cidata_dict({"disk": {
                    "target": "/dev/vda", "mode": "free_space",
                    "free_space_start_mib": "1000", "free_space_end_mib": "90000",
                }, "password": "test-password"})

    def test_dual_boot_overlap_fractional_and_unknown_offsets(self) -> None:
        # Pass 3 — dual-boot overlap: fractional partition tails and
        # lsblk-fallback placeholder offsets must never look like free space.
        sample = "\n".join([
            "BYT;",
            "/dev/vda:524288MiB:virtblk:512:512:gpt:Virtio Block Device:;",
            "1:1.00MiB:513MiB:512MiB:fat32::boot, esp;",
            "2:513MiB:256513.7MiB:256000.7MiB:ntfs:Windows:;",
        ])
        parts, _regions = parse_parted_free_mib(sample)
        self.assertEqual(parts[1].end_mib, 256514, "partition end must ceil so stale regions cannot overlap its tail")
        disk = DiskInfo(path="/dev/vda", model="VirtIO", size_bytes=512 * (1024**3),
                        partitions=tuple(parts), free_regions=(FreeRegion(256513, 524287),))
        with self.assertRaisesRegex(ValueError, "overlaps"):
            build_partition_plan(disk, mode="free_space", free_region=FreeRegion(256513, 524287))

        payload = json.dumps({"blockdevices": [{
            "name": "nvme0n1", "path": "/dev/nvme0n1", "type": "disk", "size": 512 * (1024**3),
            "model": "Samsung 990 Pro",
            "children": [
                {"name": "nvme0n1p1", "path": "/dev/nvme0n1p1", "size": 512 * (1024**2),
                 "fstype": "vfat", "parttype": EFI_GUID},
                {"name": "nvme0n1p2", "path": "/dev/nvme0n1p2", "size": 250 * (1024**3), "fstype": "ntfs"},
            ],
        }]})
        fallback = parse_lsblk_disks(payload)[0]
        self.assertEqual(fallback.partitions[1].start_mib, 0)
        with self.assertRaisesRegex(ValueError, "exact partition boundaries"):
            build_partition_plan(fallback, mode="free_space", free_region=FreeRegion(256200, 524287))

    def _shared_esp_engine(self, target: Path) -> InstallEngine:
        disk = self._windows_disk()
        plan = build_partition_plan(disk, mode="free_space", reuse_esp_path="/dev/nvme0n1p1")
        cfg = InstallConfig(
            username="kanso", password="test-password", hostname="kanso-box",
            target_disk=disk.path, disk_mode="free_space", firmware="uefi",
            free_space_start_mib=256513, free_space_end_mib=524287,
            reuse_esp_path=plan.esp_partition.path,
        )
        return InstallEngine(cfg, plan, target_root=target, dry_run=True, detected_hardware_packages=["mesa"])

    def test_shared_esp_registration_failure_preserves_foreign_boot_paths(self):
        for existing in (None, "BOOTX64.EFI", "limine.conf"):
            for failed in (False, True):
                with self.subTest(existing=existing, failed=failed), tempfile.TemporaryDirectory() as tmp:
                    target = Path(tmp)
                    fallback = target / "boot/EFI/BOOT"
                    fallback.mkdir(parents=True)
                    if existing:
                        (fallback / existing).write_bytes(b"foreign")
                    engine = self._shared_esp_engine(target)
                    original = engine._run

                    def run(cmd, **kwargs):
                        if failed and cmd[0] == "efibootmgr":
                            raise RuntimeError("firmware registration failed")
                        return original(cmd, **kwargs)

                    with patch.object(engine, "_run", side_effect=run):
                        report = engine.run()
                    copies = [c[-1] for c in report.commands if c[0] == "cp"]
                    self.assertIn(str(target / "boot/EFI/Kanso/BOOTX64.EFI"), copies)
                    self.assertEqual(str(fallback / "BOOTX64.EFI") in copies, existing is None)
                    self.assertEqual(report.ok, not failed or existing is None)
                    self.assertEqual(bool(report.boot_warning), failed)
                    if failed and existing:
                        self.assertIn("Boot setup incomplete", report.boot_warning)
                        self.assertNotIn("installed its fallback", report.boot_warning)
                    self.assertIn(["umount", "-R", tmp], report.commands)
                    self.assertFalse(any(c[:2] == ["sgdisk", "-d"] for c in report.commands))
                    self.assertTrue(any("pacman-key" in c and "kanso" in c for c in report.commands))

    def test_shared_esp_writes_only_owned_limine_configuration(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp)
            engine = self._shared_esp_engine(target)
            boot = target / "boot"
            paths = ("limine/limine.conf", "EFI/limine/limine.conf", "EFI/BOOT/limine.conf",
                     "EFI/BOOT/BOOTX64.EFI", "EFI/Microsoft/Boot/bootmgfw.efi")
            for path in paths:
                (boot / path).parent.mkdir(parents=True, exist_ok=True)
                (boot / path).write_bytes(b"foreign")
            (boot / "EFI/Kanso").mkdir()
            engine.dry_run = False
            with patch.object(engine, "_run") as run:
                self.assertTrue(engine._install_uefi("/dev/test", 1, "owned"))
            self.assertEqual((boot / "EFI/Kanso/limine.conf").read_text(), "owned")
            self.assertTrue(all((boot / path).read_bytes() == b"foreign" for path in paths))
            self.assertFalse(any("EFI/BOOT/" in str(c) for c in run.call_args_list))
            with self.assertRaisesRegex(RuntimeError, "already contains"):
                engine._check_shared_esp()

    def test_shared_esp_refuses_kernel_collisions_and_insufficient_space(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp)
            engine = self._shared_esp_engine(target)
            engine.dry_run = False
            with patch("shutil.disk_usage") as usage:
                usage.return_value.free = 512 * 1024**2
                with self.assertRaisesRegex(RuntimeError, "900 MiB"):
                    engine._check_shared_esp()
            (target / "boot").mkdir()
            (target / "boot/vmlinuz-linux").write_bytes(b"foreign")
            with self.assertRaisesRegex(RuntimeError, "vmlinuz-linux"):
                engine._check_shared_esp()

    def test_interrupted_free_space_install_rolls_back_created_partitions(self) -> None:
        # Pass 4 — interrupted install: failure after sgdisk must remove the
        # partitions this run created (never the reused shared ESP).
        disk = self._windows_disk()
        plan = build_partition_plan(disk, mode="free_space", reuse_esp_path="/dev/nvme0n1p1")
        cfg = InstallConfig(
            username="kanso", password="test-password", hostname="kanso-box",
            target_disk="/dev/nvme0n1", target_disk_fingerprint=disk_fingerprint(disk),
            disk_mode="free_space", free_space_start_mib=256513, free_space_end_mib=524287,
            reuse_esp_path="/dev/nvme0n1p1",
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            payload = root / "payload"
            payload.mkdir()
            (payload / "kanso-root.sfs").write_bytes(b"sfs")
            target = root / "target"
            (target / "boot").mkdir(parents=True)
            recorded: list[list[str]] = []
            engine = InstallEngine(cfg, plan, payload_dir=payload, target_root=target,
                                   dry_run=False, detected_hardware_packages=[])

            def fake_run(argv, *, input_text=None, check=True):
                recorded.append(list(argv))
                if argv[0] == "blockdev":
                    return "4096"
                if argv[:2] == ["sgdisk", "-i"]:
                    guid = next(arg[4:] for cmd in recorded for arg in cmd if arg.startswith("-u3:"))
                    return f"Partition unique GUID: {guid.upper()}"
                if argv[0] == "arch-chroot":
                    raise RuntimeError("simulated interruption during stage 4")
                return ""

            engine._run = fake_run  # type: ignore[method-assign]
            with patch("kanso_installer.engine.discover_disks", return_value=[disk]), self.assertRaisesRegex(
                RuntimeError, "simulated interruption"
            ):
                engine.run()
            self.assertIn(f"-n3:{256513 * 256}:{524287 * 256 - 1}", recorded[1])
            delete = ["sgdisk", "-d", "3", "/dev/nvme0n1"]
            self.assertLess(recorded.index(["umount", "-R", str(target)]), recorded.index(delete))
            self.assertNotIn(["sgdisk", "-d", "1", "/dev/nvme0n1"], recorded,
                             "shared Windows ESP (partition 1) must never be deleted")

    def test_engine_rechecks_disk_after_media_verification_and_rejects_plan_swap(self):
        disk = self._windows_disk()
        cfg = InstallConfig(username="kanso", password="test-password", target_disk=disk.path)
        plan = build_partition_plan(disk, mode="full_disk")
        with tempfile.TemporaryDirectory() as tmp:
            payload = Path(tmp)
            (payload / "kanso-root.sfs").write_bytes(b"sfs")
            engine = InstallEngine(cfg, plan, payload_dir=payload, dry_run=False)
            with patch.object(engine, "_run") as run, patch(
                "kanso_installer.engine.discover_disks", return_value=[self._windows_disk(model="replacement")]
            ), self.assertRaisesRegex(ValueError, "no longer matches"):
                engine.run()
            run.assert_not_called()
        cfg.disk_mode = "free_space"
        cfg.free_space_start_mib, cfg.free_space_end_mib = 256513, 524287
        with self.assertRaisesRegex(ValueError, "confirmed layout"):
            InstallEngine(cfg, plan, dry_run=True).run()

    def test_rollback_requires_ownership_and_successful_cleanup(self):
        disk = DiskInfo(path="/dev/vda", model="Test", size_bytes=64 * 1024**3,
                        free_regions=(FreeRegion(1, 65000),))
        plan = build_partition_plan(disk, mode="free_space")
        cfg = InstallConfig(username="kanso", password="test-password", target_disk=disk.path,
                            disk_mode="free_space", free_space_start_mib=1, free_space_end_mib=65000)
        for failure in ("replacement", "busy", "root creation", "format"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as tmp:
                payload = Path(tmp)
                (payload / "kanso-root.sfs").write_bytes(b"sfs")
                engine = InstallEngine(cfg, plan, payload_dir=payload, target_root=payload / "target", dry_run=False)
                guids = {}
                deleted = []

                def fake_run(argv, **kwargs):
                    if argv[0] == "blockdev":
                        return "512"
                    if argv[:2] == ["sgdisk", "-i"]:
                        guid = guids[argv[2]] if failure != "replacement" else "unexpected"
                        return f"Partition unique GUID: {guid}"
                    if argv[:2] == ["sgdisk", "-d"]:
                        deleted.append(argv[2])
                    for arg in argv:
                        if arg.startswith("-u") and ":" in arg:
                            number, guid = arg[2:].split(":")
                            if failure == "root creation" and number == "2":
                                raise RuntimeError("interrupt")
                            guids[number] = guid
                    if argv[0] == "mkfs.fat" and failure != "busy":
                        raise RuntimeError("interrupt")
                    if argv[0] in ("unsquashfs", "umount"):
                        raise RuntimeError("interrupt")
                    return ""

                with patch.object(engine, "_run", side_effect=fake_run), patch(
                    "kanso_installer.engine.discover_disks", return_value=[disk]
                ), self.assertRaisesRegex(RuntimeError, "interrupt") as caught:
                    engine.run()
                self.assertEqual("Cleanup incomplete" in str(caught.exception), failure in ("replacement", "busy"))
                self.assertEqual(deleted, {"format": ["2", "1"], "root creation": ["1"]}.get(failure, []))

    def test_wizard_requires_fresh_confirmation_for_invalid_saved_state(self):
        self.assertEqual(WizardState.from_dict({"step": 37}).step, 0)
        with tempfile.TemporaryDirectory() as tmp:
            tui = KansoTUI(state_file=Path(tmp) / "state.json", disks_provider=lambda: self.fail("unexpected scan"))
            for confirmed, fingerprint, mode in (("false", "x", "full_disk"), (True, "", "full_disk"), (True, "x", None)):
                tui.state = WizardState.from_dict({"step": 5, "confirmed_destructive": confirmed,
                                                   "config": {"target_disk_fingerprint": fingerprint, "disk_mode": mode}})
                self.assertIsNone(tui._step_install())
                self.assertEqual(tui.state.step, 3)

    def test_retry_after_rollback_replans_same_region(self) -> None:
        # Pass 5 — retry: with the created partition rolled back, replanning
        # the original disk (what rediscovery returns) succeeds identically.
        disk = self._windows_disk()
        for attempt in ("first", "retry"):
            plan = build_partition_plan(disk, mode="free_space", reuse_esp_path="/dev/nvme0n1p1")
            self.assertEqual(plan.root_partition.number, 3, attempt)
            self.assertEqual(plan.root_partition.start_mib, 256513, attempt)
            self.assertFalse(plan.wipe_disk, attempt)
            self.assertEqual([p.path for p in plan.preserved_partitions], ["/dev/nvme0n1p2"], attempt)
        for attempt in ("first", "retry"):
            full = build_partition_plan(disk, mode="full_disk")
            self.assertEqual(full.root_partition.path, "/dev/nvme0n1p2", attempt)


class KansoLimineAndCidataTest(unittest.TestCase):
    def test_limine_scan_and_conf_generation_with_windows_luks_and_snapshots(self) -> None:
        scan_sample = (
            "Scanning EFI partitions...\n"
            "Found: /EFI/Microsoft/Boot/bootmgfw.efi\n"
            "Found: /EFI/limine/BOOTX64.EFI\n"
            "Found: /EFI/fedora/grubx64.efi\n"
        )
        entries = parse_limine_scan_output(scan_sample)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0].title, "Windows Boot Manager")
        self.assertEqual(entries[0].efi_path, "/EFI/Microsoft/Boot/bootmgfw.efi")
        self.assertEqual(entries[1].title, "fedora (EFI)")

        with tempfile.TemporaryDirectory() as tmp:
            esp = Path(tmp)
            win = esp / "EFI" / "Microsoft" / "Boot" / "bootmgfw.efi"
            win.parent.mkdir(parents=True)
            win.write_bytes(b"MZ")
            discovered = detect_efi_boot_entries(esp, run_limine_scan=False)
            self.assertEqual(len(discovered), 1)
            self.assertEqual(discovered[0].title, "Windows Boot Manager")

        conf = generate_limine_conf(
            root_uuid="aaaa-bbbb",
            luks_uuid="1111-2222",
            ucode_image="amd-ucode.img",
            detected_entries=entries,
            snapshots=["2026-12-01_pre-update"],
        )
        self.assertIn("interface_branding: Kanso OS", conf)
        self.assertIn("term_background: 080b10", conf)
        self.assertIn("term_foreground_bright: 62d6f5", conf)
        self.assertIn("rd.luks.name=1111-2222=cryptroot root=/dev/mapper/cryptroot rootflags=subvol=@", conf)
        self.assertIn("module_path: boot():/amd-ucode.img", conf)
        self.assertIn("/Kanso OS (Fallback UKI)", conf)
        self.assertIn("/Windows Boot Manager", conf)
        self.assertIn("/+Kanso OS Snapshots", conf)
        self.assertIn("Factory Baseline (@factory)", conf)
        self.assertIn("rootflags=subvol=@snapshots/2026-12-01_pre-update ro", conf)

    def test_cidata_json_and_yaml_parsing(self) -> None:
        json_text = json.dumps(
            {
                "kanso": {
                    "keyboard": "uk",
                    "timezone": "Europe/London",
                    "hostname": "kanso-lab",
                    "user": {"full_name": "Ada", "username": "ada", "password": "secret-password"},
                    "disk": {"target": "/dev/vda", "mode": "full_disk"},
                    "security": {"luks_enabled": True, "luks_passphrase": "long-passphrase"},
                    "qemu_guest_agent": True,
                    "post_install_action": "poweroff",
                }
            }
        )
        cfg_json = config_from_cidata_dict(parse_cidata_text(json_text))
        self.assertEqual(cfg_json.username, "ada")
        self.assertEqual(cfg_json.keyboard_code, "uk")
        self.assertTrue(cfg_json.luks_enabled)
        self.assertTrue(cfg_json.install_qemu_guest_agent)
        self.assertEqual(cfg_json.post_install_action, "poweroff")

        yaml_text = """
#cloud-config
keyboard: fr
timezone: Europe/Paris
hostname: kanso-yaml
full_name: Jean
username: jean
password: strongpassword
target_disk: /dev/vda
disk_mode: full_disk
luks_enabled: false
qemu_guest_agent: true
poweroff: true
"""
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "user-data"
            p.write_text(yaml_text, encoding="utf-8")
            cfg_yaml = load_cidata_file(Path(tmp))
            self.assertEqual(cfg_yaml.username, "jean")
            self.assertEqual(cfg_yaml.keyboard_code, "fr")
            self.assertEqual(cfg_yaml.timezone, "Europe/Paris")
            self.assertEqual(cfg_yaml.post_install_action, "poweroff")

    def test_cidata_try_live_marker_modes_and_automated_script_dispatch(self) -> None:
        # Empty marker file triggers try_live without a keyboard override and never routes to autoinstall.
        with tempfile.TemporaryDirectory() as tmp:
            cidata_dir = Path(tmp)
            marker = cidata_dir / "kanso-try-live"
            marker.write_text("", encoding="utf-8")
            self.assertEqual(discover_cidata_entry(search_dirs=(cidata_dir,)), ("try_live", marker, None))
            self.assertIsNone(discover_cidata_source(search_dirs=(cidata_dir,)))

        # Marker file with JSON keyboard config and malformed/injection keyboard values.
        with tempfile.TemporaryDirectory() as tmp:
            cidata_dir = Path(tmp)
            marker = cidata_dir / "kanso-try-live"
            marker.write_text(json.dumps({"keyboard": "de"}), encoding="utf-8")
            self.assertEqual(discover_cidata_entry(search_dirs=(cidata_dir,)), ("try_live", marker, "de"))
            marker.write_text(json.dumps({"keyboard": "us; rm -rf /"}), encoding="utf-8")
            self.assertEqual(discover_cidata_entry(search_dirs=(cidata_dir,)), ("try_live", marker, None))
            self.assertEqual(resolve_cidata_keyboard("gb").code, "uk")
            self.assertIsNone(resolve_cidata_keyboard("us; id"))
            # Plain non-JSON marker text still activates try_live cleanly.
            marker.write_text("live\n", encoding="utf-8")
            self.assertEqual(discover_cidata_entry(search_dirs=(cidata_dir,)), ("try_live", marker, None))

        # kanso-install.json with flat or nested mode=try_live/try-live triggers try_live.
        for payload, expected_kb in (
            ({"mode": "try_live"}, None),
            ({"kanso": {"mode": "try-live", "keyboard": "fr"}}, "fr"),
        ):
            with tempfile.TemporaryDirectory() as tmp:
                cidata_dir = Path(tmp)
                cfg_file = cidata_dir / "kanso-install.json"
                cfg_file.write_text(json.dumps(payload), encoding="utf-8")
                self.assertEqual(
                    discover_cidata_entry(search_dirs=(cidata_dir,)),
                    ("try_live", cfg_file, expected_kb),
                )
                self.assertIsNone(discover_cidata_source(search_dirs=(cidata_dir,)))

        # Normal autoinstall and malformed JSON still route to 'install'.
        with tempfile.TemporaryDirectory() as tmp:
            cidata_dir = Path(tmp)
            cfg_file = cidata_dir / "kanso-install.json"
            cfg_file.write_text(json.dumps({"hostname": "kanso-vm"}), encoding="utf-8")
            self.assertEqual(discover_cidata_entry(search_dirs=(cidata_dir,)), ("install", cfg_file, None))
            self.assertEqual(discover_cidata_source(search_dirs=(cidata_dir,)), cfg_file)
            cfg_file.write_text("{broken json", encoding="utf-8")
            self.assertEqual(discover_cidata_entry(search_dirs=(cidata_dir,)), ("install", cfg_file, None))

        # Marker file takes precedence when both marker and install config exist.
        with tempfile.TemporaryDirectory() as tmp:
            cidata_dir = Path(tmp)
            marker = cidata_dir / "kanso-try-live"
            marker.write_text("", encoding="utf-8")
            (cidata_dir / "kanso-install.json").write_text(json.dumps({"hostname": "kanso-vm"}), encoding="utf-8")
            self.assertEqual(discover_cidata_entry(search_dirs=(cidata_dir,)), ("try_live", marker, None))

        # .automated_script.sh dispatches straight to TRY_LIVE_BIN when --discover-cidata-mode prints try_live.
        auto_script = ISO_DIR / "airootfs" / "root" / ".automated_script.sh"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            log_file = root / "calls.log"
            fake_installer = root / "fake-installer"
            fake_installer.write_text(
                "#!/usr/bin/env bash\n"
                f"echo \"installer:$*\" >> {json.dumps(str(log_file))}\n"
                "if [[ \"$1\" == \"--discover-cidata-mode\" ]]; then echo try_live; exit 0; fi\n"
                "exit 99\n",
                encoding="utf-8",
            )
            fake_installer.chmod(0o755)
            fake_try_live = root / "fake-try-live"
            fake_try_live.write_text(
                "#!/usr/bin/env bash\n"
                f"echo \"try-live:$*\" >> {json.dumps(str(log_file))}\n"
                "exit 0\n",
                encoding="utf-8",
            )
            fake_try_live.chmod(0o755)
            env = {
                **os.environ,
                "KANSO_FORCE_LAUNCH": "1",
                "KANSO_STATE_DIR": str(state_dir),
                "KANSO_INSTALLER_BIN": str(fake_installer),
                "KANSO_TRY_LIVE_BIN": str(fake_try_live),
            }
            proc = subprocess.run(["bash", str(auto_script)], env=env, capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            lines = log_file.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 2)
            self.assertTrue(lines[0].startswith("installer:--discover-cidata-mode"))
            self.assertEqual(lines[1], "try-live:--ephemeral")

    def test_try_live_ephemeral_mode_hides_live_install_entry(self) -> None:
        script = ISO_DIR / "airootfs" / "usr" / "local" / "bin" / "kanso-try-live"
        with tempfile.TemporaryDirectory() as tmp:
            empty_cidata = Path(tmp) / "empty-cidata"
            empty_cidata.mkdir()
            marker_cidata = Path(tmp) / "marker-cidata"
            marker_cidata.mkdir()
            (marker_cidata / "kanso-try-live").write_text('{"mode": "try_live"}\n', encoding="utf-8")

            # Normal USB live boot keeps Install Kanso OS visible.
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

            # Explicit --ephemeral flag hides Install Kanso OS.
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

            # CIDATA kanso-try-live marker also triggers ephemeral mode automatically.
            eph_cidata = subprocess.run(
                ["bash", str(script), "--dry-run"],
                env={**os.environ, "KANSO_CIDATA_DIR": str(marker_cidata)},
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(eph_cidata.returncode, 0, eph_cidata.stderr)
            self.assertIn("ephemeral: true", eph_cidata.stdout)
            self.assertIn("hide_live_install: true", eph_cidata.stdout)

            # Env override also triggers ephemeral mode.
            eph_env = subprocess.run(
                ["bash", str(script), "--dry-run"],
                env={**os.environ, "KANSO_CIDATA_DIR": str(empty_cidata), "KANSO_TRY_LIVE_EPHEMERAL": "1"},
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(eph_env.returncode, 0, eph_env.stderr)
            self.assertIn("ephemeral: true", eph_env.stdout)
            self.assertIn("hide_live_install: true", eph_env.stdout)

        script_text = script.read_text(encoding="utf-8")
        self.assertIn("try-live-ephemeral", script_text)
        self.assertIn("org.kanso_os.LiveInstall.desktop", script_text)

    def test_default_theme_is_y2k_air_across_live_installer_and_defaults(self) -> None:
        repo_root = ISO_DIR.parents[1]
        defaults = json.loads((repo_root / "settings" / "defaults.json").read_text(encoding="utf-8"))
        self.assertEqual(defaults["appearance"]["theme"], "y2k_air")
        self.assertEqual(defaults["appearance"]["mode"], "dark")

        greeter = json.loads((repo_root / "system" / "greeter" / "appearance.json").read_text(encoding="utf-8"))
        self.assertEqual(greeter["colors"]["theme"], "y2k_air")
        self.assertEqual(greeter["colors"]["material"], "y2k_air")
        self.assertEqual(greeter["mode"], "dark")

        try_live_text = (ISO_DIR / "airootfs" / "usr" / "local" / "bin" / "kanso-try-live").read_text(encoding="utf-8")
        self.assertIn("themes/y2k_air", try_live_text)
        self.assertIn('theme="y2k_air", mode="dark"', try_live_text)
        self.assertIn("y2k-orbital-dark.png", try_live_text)

        engine_text = (ISO_DIR / "airootfs" / "usr" / "share" / "kanso-iso" / "kanso_installer" / "engine.py").read_text(
            encoding="utf-8"
        )
        self.assertIn('"themes" / "y2k_air"', engine_text)
        self.assertIn('theme="y2k_air", mode="dark"', engine_text)
        self.assertIn("y2k-orbital-dark.png", engine_text)

        pkgbuild_text = (repo_root / "packaging" / "kanso" / "kanso-defaults" / "PKGBUILD").read_text(encoding="utf-8")
        self.assertIn("themes/y2k_air/palette.toml", pkgbuild_text)
        self.assertIn('theme="y2k_air", mode="dark"', pkgbuild_text)
        self.assertIn("y2k-orbital-dark.png", pkgbuild_text)

    def test_engine_dry_run_and_sha256_verification(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            blob = d / "kanso-root.sfs"
            blob.write_bytes(b"kanso-btrfs-root-payload")
            digest = hashlib.sha256(blob.read_bytes()).hexdigest()
            manifest = d / "kanso-root.sfs.sha256"
            manifest.write_text(f"{digest}  kanso-root.sfs\n", encoding="utf-8")
            self.assertEqual(verify_sha256_manifest(manifest), [])

            blob.write_bytes(b"tampered")
            errs = verify_sha256_manifest(manifest)
            self.assertEqual(len(errs), 1)
            self.assertIn("SHA-256 mismatch", errs[0])

        disk = DiskInfo(path="/dev/vda", model="VirtIO", size_bytes=64 * (1024 ** 3))
        plan = build_partition_plan(disk, mode="full_disk", luks_enabled=True)
        cfg = InstallConfig(
            username="kanso",
            password="test-password",
            hostname="kanso-box",
            target_disk="/dev/vda",
            disk_mode="full_disk",
            luks_enabled=True,
            luks_passphrase="very-secure-passphrase",
            install_qemu_guest_agent=True,
        )
        events: list[StepProgress] = []
        engine = InstallEngine(
            cfg,
            plan,
            dry_run=True,
            on_progress=events.append,
            detected_hardware_packages=["amd-ucode", "mesa", "vulkan-radeon"],
            detected_boot_entries=[DetectedBootEntry("Windows Boot Manager", "/EFI/Microsoft/Boot/bootmgfw.efi")],
        )
        report = engine.run()
        self.assertTrue(report.ok)
        self.assertEqual(len(report.steps_completed), 8)
        cmd_strings = [" ".join(cmd) for cmd in report.commands]
        self.assertTrue(any("cryptsetup luksFormat" in c and "--type luks2" in c for c in cmd_strings))
        self.assertTrue(any("btrfstune -f -u" in c for c in cmd_strings))
        self.assertTrue(any("btrfs filesystem resize max" in c for c in cmd_strings))
        self.assertTrue(any("btrfs subvolume snapshot -r" in c and "@factory" in c for c in cmd_strings))
        self.assertTrue(any("pacman --config /var/cache/kanso-offline/pacman.conf" in c for c in cmd_strings))
        self.assertTrue(any("plymouth-set-default-theme kanso" in c for c in cmd_strings))
        self.assertIn("qemu-guest-agent", report.hardware_packages)
        self.assertIn("/dev/mapper/cryptroot", report.fstab)
        self.assertIn("compress=zstd:3", report.fstab)
        self.assertIn("/Windows Boot Manager", report.limine_conf)
        self.assertGreaterEqual(len(events), 16)

        fstab_plain = build_fstab(root_uuid="root-123", esp_uuid="esp-456", luks_enabled=False)
        self.assertIn("UUID=root-123", fstab_plain)
        self.assertIn("subvol=@snapshots", fstab_plain)

    def test_fractional_parted_free_region_avoids_overlap_and_snapshots_keep_ucode(self) -> None:
        sample = (
            "BYT;\n"
            "/dev/vda:65536MiB:virtblk:512:512:gpt:Virtio Block Device:;\n"
            "1:1.00MiB:105MiB:104MiB:fat32::boot, esp;\n"
            "2:104.2MiB:61440.8MiB:61336.6MiB:free;\n"
        )
        existing, regions = parse_parted_free_mib(sample)
        self.assertEqual(len(existing), 1)
        self.assertEqual(len(regions), 1)
        self.assertEqual(regions[0].start_mib, 105)
        self.assertEqual(regions[0].end_mib, 61440)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            conf = root / "limine.conf"
            snaps = root / ".snapshots"
            (snaps / "2026-12-10_01").mkdir(parents=True)
            conf.write_text(
                "timeout: 5\n"
                "/Kanso OS\n"
                "    protocol: linux\n"
                "    path: boot():/vmlinuz-linux\n"
                "    cmdline: rd.luks.name=abc-123=cryptroot root=/dev/mapper/cryptroot rootflags=subvol=@ ro quiet splash\n"
                "    module_path: boot():/amd-ucode.img\n"
                "    module_path: boot():/initramfs-linux.img\n",
                encoding="utf-8",
            )
            proc = subprocess.run(
                ["bash", str(ISO_DIR / "airootfs" / "usr" / "local" / "bin" / "kanso-limine-snapshots"), str(conf), str(snaps)],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(proc.returncode, 0)
            updated = conf.read_text(encoding="utf-8")
            self.assertIn("rd.luks.name=abc-123=cryptroot root=/dev/mapper/cryptroot rootflags=subvol=@factory", updated)
            self.assertIn("rd.luks.name=abc-123=cryptroot root=/dev/mapper/cryptroot rootflags=subvol=@snapshots/2026-12-10_01", updated)
            self.assertIn("module_path: boot():/amd-ucode.img", updated)

    def test_hardware_detect_and_offline_mirror_use_valid_arch_packages(self) -> None:
        hw_text = (ISO_DIR / "airootfs" / "usr" / "local" / "bin" / "kanso-hardware-detect").read_text(encoding="utf-8")
        mirror_text = (ISO_DIR / "builder" / "build-offline-mirror.sh").read_text(encoding="utf-8")
        for text in (hw_text, mirror_text):
            self.assertNotIn("libva-mesa-driver", text)
            self.assertNotIn("linux-firmware-bnx2x", text)
        self.assertIn("linux-firmware-broadcom", mirror_text)

    def test_installer_cli_autoinstall_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "kanso-install.json"
            cfg_file.write_text(
                json.dumps(
                    {
                        "kanso": {
                            "username": "kanso",
                            "password": "kanso-password",
                            "hostname": "kanso-vm",
                            "disk": {"target": "/dev/vda", "mode": "full_disk"},
                            "post_install_action": "poweroff",
                        }
                    }
                ),
                encoding="utf-8",
            )
            proc = subprocess.run(
                [
                    sys.executable,
                    str(ISO_DIR / "airootfs" / "usr" / "local" / "bin" / "kanso-installer"),
                    "--autoinstall",
                    str(cfg_file),
                    "--dry-run",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, EXIT_POWEROFF, proc.stderr)
            self.assertIn("Kanso OS installation complete", proc.stdout)

    def test_installer_cli_unattended_refusal_is_friendly_not_a_traceback(self) -> None:
        # An undersized/absent target disk must produce one clear error line
        # and exit 1 (the boot script then drops to a rescue shell), never a
        # raw traceback on the boot console.
        import contextlib
        import importlib.machinery
        import importlib.util
        import io

        cli_path = ISO_DIR / "airootfs" / "usr" / "local" / "bin" / "kanso-installer"
        loader = importlib.machinery.SourceFileLoader("kanso_installer_cli_refusal_test", str(cli_path))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        assert spec is not None
        cli_mod = importlib.util.module_from_spec(spec)
        loader.exec_module(cli_mod)
        cli_mod.discover_disks = lambda: []
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "kanso-install.json"
            cfg_file.write_text(
                json.dumps(
                    {
                        "kanso": {
                            "username": "kanso",
                            "password": "kanso-password",
                            "hostname": "kanso-vm",
                            "disk": {"target": "/dev/vda", "mode": "full_disk"},
                        }
                    }
                ),
                encoding="utf-8",
            )
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                rc = cli_mod.main(["--autoinstall", str(cfg_file)])
            self.assertEqual(rc, 1)
            self.assertIn("unattended Kanso OS install refused or failed", stderr.getvalue())
            self.assertIn("not found among []", stderr.getvalue())
            self.assertIn("no disk met the minimum size", stderr.getvalue())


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
            compress_cmd = plan["compress_command"]
            self.assertEqual(compress_cmd[:7], ["qemu-img", "convert", "-c", "-O", "qcow2", "-o", "compression_type=zstd"])

            seal_joined = " ".join(plan["seal_commands"][0])
            self.assertIn("/etc/machine-id", seal_joined)
            self.assertIn("/etc/ssh/ssh_host_*", seal_joined)
            self.assertIn("/var/cache/pacman/pkg/*", seal_joined)
            self.assertIn("fstrim", seal_joined)

            quickstart = (out_dir / "QUICKSTART.md").read_text(encoding="utf-8")
            self.assertIn("Linux (QEMU / KVM)", quickstart)
            self.assertIn("Windows (QEMU for Windows", quickstart)
            self.assertIn("macOS (UTM)", quickstart)
            self.assertIn("qemu-system-x86_64", quickstart)

    def test_unified_kanso_iso_cli_entry_points(self) -> None:
        for args in (
            ["validate"],
            ["build-iso", "--dry-run"],
            ["build-vm", "--dry-run"],
        ):
            proc = subprocess.run(
                [sys.executable, str(SCRIPTS_ISO_DIR / "kanso_iso.py"), *args],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"kanso_iso.py {args} failed: {proc.stderr}\n{proc.stdout}")

    def test_vm_spec_cidata_matches_installer_validator(self) -> None:
        spec = build_vm_image.VmBuildSpec(
            iso_path=Path("/tmp/fake.iso"),
            output_dir=Path("/tmp/vm-out"),
            version="0.1.0",
        )
        cfg = config_from_cidata_dict(build_vm_image.build_cidata_payload(spec))
        self.assertEqual(cfg.username, "kanso")
        self.assertEqual(cfg.post_install_action, "poweroff")
        self.assertTrue(cfg.install_qemu_guest_agent)
        self.assertEqual(cfg.firmware, "uefi", "VM pipeline boots OVMF/UEFI and must say so")


class KansoBiosFirmwareInstallTest(unittest.TestCase):
    """Legacy-BIOS support: detection, GPT layouts, explicit blocks, engine.

    Fixtures only — the SeaBIOS boot proof lives in the external validation
    run (docs/validation/2026-12-13-bios-install.md), never claimed from here.
    """

    def _gpt_disk(self, **overrides) -> DiskInfo:
        base = dict(
            path="/dev/sda",
            model="Test GPT Disk",
            size_bytes=128 * (1024**3),
            partitions=(
                ExistingPartition(path="/dev/sda1", number=1, start_mib=1, end_mib=102401,
                                  size_mib=102400, fstype="ext4", os_hint="Linux (ext4)"),
            ),
            free_regions=(FreeRegion(102401, 131070),),
            partition_table="gpt",
            mbr_boot_code_present=False,
        )
        base.update(overrides)
        return DiskInfo(**base)

    # --- firmware detection -------------------------------------------------
    def test_detect_firmware_from_sysfs_shape(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(detect_firmware(root), "bios")
            (root / "efi").mkdir()
            self.assertEqual(detect_firmware(root), "uefi")
        self.assertEqual(detect_firmware(Path("/nonexistent-kanso-sysfs")), "bios")
        self.assertEqual(normalize_firmware("bios"), "bios")
        self.assertEqual(normalize_firmware("UEFI"), "")
        self.assertEqual(normalize_firmware(None), "")
        self.assertEqual(resolve_firmware("bios", "uefi"), "bios", "explicit config wins")
        self.assertEqual(resolve_firmware("", "bios"), "bios")
        self.assertEqual(resolve_firmware("", ""), "")
        self.assertEqual(resolve_firmware("bios", "bios", require_match=True), "bios")
        self.assertEqual(resolve_firmware("", "bios", require_match=True), "bios")
        with self.assertRaisesRegex(ValueError, "configured firmware 'uefi' does not match.*'bios'"):
            resolve_firmware("uefi", "bios", require_match=True)
        with self.assertRaisesRegex(ValueError, "configured firmware 'bios' does not match.*'uefi'"):
            resolve_firmware("bios", "uefi", require_match=True)

    def test_partition_table_and_mbr_boot_code_probes(self) -> None:
        gpt = "BYT;\n/dev/sda:131072MiB:sata:512:512:gpt:Test:;\n1:1.00MiB:2MiB:1MiB::BIOS boot:bios_grub;\n"
        msdos = "BYT;\n/dev/sda:131072MiB:sata:512:512:msdos:Test:;\n"
        self.assertEqual(parse_partition_table(gpt), "gpt")
        self.assertEqual(parse_partition_table(msdos), "msdos")
        self.assertEqual(parse_partition_table(""), "")
        parts, _ = parse_parted_free_mib(gpt)
        self.assertTrue(parts[0].is_bios_boot, "bios_grub flag must map to the EF02 GUID")
        self.assertEqual(parts[0].parttype, BIOS_BOOT_GUID)
        # lsblk+parted plumbing carries the table onto DiskInfo.
        payload = json.dumps({"blockdevices": [{
            "name": "sda", "path": "/dev/sda", "type": "disk", "size": 128 * (1024**3),
            "children": [{"name": "sda1", "path": "/dev/sda1", "size": 1024**2, "parttype": BIOS_BOOT_GUID}],
        }]})
        parsed = parse_lsblk_disks(payload, {"/dev/sda": gpt})
        self.assertEqual(parsed[0].partition_table, "gpt")
        self.assertIsNotNone(parsed[0].existing_bios_boot_partition)
        with tempfile.TemporaryDirectory() as tmp:
            img = Path(tmp) / "disk.img"
            img.write_bytes(b"\x00" * 512)
            self.assertFalse(mbr_boot_code_present(str(img)))
            # Bytes 440-443 hold the optional MBR disk signature (written by
            # Windows/fdisk even with no BIOS bootloader); must not false-positive.
            img.write_bytes(b"\x00" * 440 + b"\x12\x34\x56\x78" + b"\x00" * 68)
            self.assertFalse(mbr_boot_code_present(str(img)))
            img.write_bytes(b"\xeb\x3c\x90" + b"\x00" * 509)
            self.assertTrue(mbr_boot_code_present(str(img)))
            # Empty/truncated read must report None (unverifiable), never False.
            empty = Path(tmp) / "empty.img"
            empty.write_bytes(b"")
            self.assertIsNone(mbr_boot_code_present(str(empty)))
            short = Path(tmp) / "short.img"
            short.write_bytes(b"\x00" * 100)
            self.assertIsNone(mbr_boot_code_present(str(short)))
            self.assertIsNone(mbr_boot_code_present(str(Path(tmp) / "missing")))

    # --- BIOS full-disk layout ----------------------------------------------
    def test_bios_full_disk_layout_and_preview(self) -> None:
        disk = self._gpt_disk(partitions=(), free_regions=())
        plan = build_partition_plan(disk, mode="full_disk", firmware="bios")
        self.assertEqual(plan.firmware, "bios")
        self.assertTrue(plan.wipe_disk)
        self.assertIsNotNone(plan.bios_boot_partition)
        assert plan.bios_boot_partition is not None
        self.assertEqual((plan.bios_boot_partition.number, plan.bios_boot_partition.role), (1, "bios-boot"))
        self.assertEqual(plan.bios_boot_partition.size_mib, 1)
        self.assertFalse(plan.bios_boot_partition.format_partition)
        self.assertEqual((plan.esp_partition.number, plan.esp_partition.role, plan.esp_partition.filesystem),
                         (2, "boot", "fat32"))
        self.assertEqual(plan.esp_partition.path, "/dev/sda2")
        self.assertEqual(plan.esp_partition.mountpoint, "/boot")
        self.assertEqual(plan.root_partition.number, 3)
        self.assertEqual([p.number for p in plan.all_planned], [1, 2, 3])
        preview = plan.render_preview()
        self.assertIn("Legacy BIOS", preview)
        self.assertIn("EF02", preview)
        self.assertIn("FAT32 /boot", preview)
        self.assertNotIn("EFI System Partition (Limine", preview)

    def test_bios_full_disk_on_mbr_warns_table_is_replaced(self) -> None:
        disk = self._gpt_disk(partition_table="msdos", partitions=(), free_regions=())
        plan = build_partition_plan(disk, mode="full_disk", firmware="bios")
        self.assertTrue(any("replaces the MBR" in w for w in plan.warnings), plan.warnings)
        self.assertIn("replaced with GPT", plan.render_preview())
        # 21 GiB passes the generic root minimum but not BIOS boot+root.
        tiny = DiskInfo(path="/dev/sda", model="Tiny", size_bytes=21 * (1024**3))
        with self.assertRaisesRegex(ValueError, "BIOS boot.*FAT32 /boot"):
            build_partition_plan(tiny, mode="full_disk", firmware="bios")

    # --- BIOS GPT free-space layout ------------------------------------------
    def test_bios_free_space_gpt_layout_preserves_partitions(self) -> None:
        disk = self._gpt_disk()
        plan = build_partition_plan(disk, mode="free_space", firmware="bios")
        self.assertEqual(plan.firmware, "bios")
        self.assertFalse(plan.wipe_disk)
        assert plan.bios_boot_partition is not None
        self.assertEqual(plan.bios_boot_partition.number, 2)
        self.assertEqual(plan.bios_boot_partition.start_mib, 102401)
        self.assertEqual(plan.esp_partition.number, 3)
        self.assertEqual(plan.esp_partition.role, "boot")
        self.assertTrue(plan.esp_partition.format_partition)
        self.assertEqual(plan.root_partition.number, 4)
        self.assertEqual(plan.root_partition.start_mib, 102401 + 1 + 1024)
        self.assertEqual(plan.root_partition.end_mib, 131070)
        self.assertEqual([p.path for p in plan.preserved_partitions], ["/dev/sda1"])
        preview = plan.render_preview()
        self.assertIn("KEEP", preview)
        self.assertIn("EF02", preview)
        self.assertIn("Legacy BIOS", preview)

    def test_unsupported_firmware_layout_combos_blocked_before_writes(self) -> None:
        esp_disk = self._gpt_disk(partitions=(
            ExistingPartition(path="/dev/sda1", number=1, start_mib=1, end_mib=513, size_mib=512,
                              fstype="vfat", parttype=EFI_GUID, os_hint="EFI System Partition"),
            ExistingPartition(path="/dev/sda2", number=2, start_mib=513, end_mib=100000, size_mib=99487,
                              fstype="ntfs", os_hint="Windows"),
        ), free_regions=(FreeRegion(100000, 131070),))
        # Default Windows 10/11 GPT installs create a 100 MiB ESP (< MIN_ESP_MIB);
        # BIOS Free Space must still refuse it instead of silently bypassing the ESP gate.
        win_100m_esp_disk = self._gpt_disk(partitions=(
            ExistingPartition(path="/dev/sda1", number=1, start_mib=1, end_mib=101, size_mib=100,
                              fstype="vfat", parttype=EFI_GUID, os_hint="EFI System Partition"),
            ExistingPartition(path="/dev/sda2", number=2, start_mib=101, end_mib=100000, size_mib=99899,
                              fstype="ntfs", os_hint="Windows"),
        ), free_regions=(FreeRegion(100000, 131070),))
        ef02_disk = self._gpt_disk(partitions=(
            ExistingPartition(path="/dev/sda1", number=1, start_mib=1, end_mib=2, size_mib=1,
                              fstype="", parttype=BIOS_BOOT_GUID),
            ExistingPartition(path="/dev/sda2", number=2, start_mib=2, end_mib=100000, size_mib=99998,
                              fstype="ext4"),
        ), free_regions=(FreeRegion(100000, 131070),))
        cases = [
            ("bios on MBR", dict(firmware="bios"), self._gpt_disk(partition_table="msdos"),
             "requires a GPT disk.*shared MBR"),
            ("bios with ESP", dict(firmware="bios"), esp_disk, "Boot the installer via UEFI"),
            ("bios with 100 MiB Windows ESP", dict(firmware="bios"), win_100m_esp_disk, "Boot the installer via UEFI"),
            ("bios with EF02", dict(firmware="bios"), ef02_disk, "already has a BIOS boot partition"),
            ("bios boot code present", dict(firmware="bios"),
             self._gpt_disk(mbr_boot_code_present=True), "already has MBR boot code"),
            ("bios boot code unknown", dict(firmware="bios"),
             self._gpt_disk(mbr_boot_code_present=None), "Could not verify"),
            ("bios reuse ESP request", dict(firmware="bios", reuse_esp_path="/dev/sda1"),
             self._gpt_disk(), "never reuses an EFI System Partition"),
            ("bios free too small", dict(firmware="bios"),
             self._gpt_disk(free_regions=(FreeRegion(102401, 102401 + 10 * 1024),)),
             "too small for a BIOS dual-boot"),
            ("uefi on MBR", dict(firmware="uefi"), self._gpt_disk(partition_table="msdos"),
             "UEFI Free Space.*MBR"),
        ]
        for name, kwargs, disk, pattern in cases:
            with self.subTest(case=name), self.assertRaisesRegex(ValueError, pattern):
                build_partition_plan(disk, mode="free_space", **kwargs)
        # Region smaller than BIOS_BOOT+boot+root is refused even when the
        # generic 20 GiB root minimum would pass with an ESP reuse.
        self.assertEqual(MIN_BIOS_FREE_SPACE_MIB, 1 + 1024 + 20 * 1024)
        with self.assertRaisesRegex(ValueError, "Unsupported firmware"):
            build_partition_plan(self._gpt_disk(), mode="full_disk", firmware="plan9")
        # Legacy fixtures with unknown table still plan UEFI (back-compat),
        # because real discovery always measures the table via parted.
        legacy = DiskInfo(path="/dev/sda", model="Old", size_bytes=128 * (1024**3),
                          partitions=(), free_regions=(FreeRegion(1, 131070),))
        self.assertEqual(build_partition_plan(legacy, mode="free_space").firmware, "uefi")
        # A GUID-tagged but tiny "ESP" must be refused at planning time, not
        # discovered as a mount failure halfway through the install.
        tiny_esp = self._gpt_disk(partitions=(
            ExistingPartition(path="/dev/sda1", number=1, start_mib=512, end_mib=513, size_mib=1,
                              fstype="vfat", parttype=EFI_GUID),
        ), free_regions=(FreeRegion(513, 131070),))
        with self.assertRaisesRegex(ValueError, "only 1 MiB.*at least 260 MiB"):
            build_partition_plan(tiny_esp, mode="free_space", firmware="uefi",
                                 reuse_esp_path="/dev/sda1")

    # --- config / state / cidata ---------------------------------------------
    def test_firmware_config_state_and_cidata(self) -> None:
        cfg = InstallConfig(password="test-password", target_disk="/dev/sda", firmware="plan9")
        self.assertTrue(any("Firmware must be" in e for e in cfg.validate()))
        cfg = InstallConfig(password="test-password", target_disk="/dev/sda", firmware="bios")
        self.assertEqual(cfg.validate(), [])
        parsed = config_from_cidata_dict({
            "firmware": "bios", "password": "test-password",
            "disk": {"target": "/dev/sda", "mode": "full_disk"},
        })
        self.assertEqual(parsed.firmware, "bios")
        parsed_nested = config_from_cidata_dict({
            "password": "test-password",
            "disk": {"target": "/dev/sda", "mode": "full_disk", "firmware": "uefi"},
        })
        self.assertEqual(parsed_nested.firmware, "uefi")
        parsed_null = config_from_cidata_dict({
            "firmware": None, "password": "test-password",
            "disk": {"target": "/dev/sda", "mode": "full_disk"},
        })
        self.assertEqual(parsed_null.firmware, "")
        with self.assertRaisesRegex(ValueError, "Firmware must be"):
            config_from_cidata_dict({
                "firmware": "plan9", "password": "test-password",
                "disk": {"target": "/dev/sda", "mode": "full_disk"},
            })
        # Live unattended install must refuse cidata firmware != booted firmware
        # before discovering/touching disks, while --dry-run allows simulating
        # either firmware regardless of the host's /sys/firmware/efi.
        import importlib.machinery
        import importlib.util
        cli_path = ISO_DIR / "airootfs" / "usr" / "local" / "bin" / "kanso-installer"
        loader = importlib.machinery.SourceFileLoader("kanso_installer_cli_fw_test", str(cli_path))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        assert spec is not None
        cli_mod = importlib.util.module_from_spec(spec)
        loader.exec_module(cli_mod)
        with tempfile.TemporaryDirectory() as tmp:
            cidata_file = Path(tmp) / "kanso-install.json"
            cidata_file.write_text(json.dumps({
                "kanso": {
                    "firmware": "uefi",
                    "user": {"username": "kanso", "password": "test-password"},
                    "disk": {"target": "/dev/vda", "mode": "full_disk"},
                }
            }), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "configured firmware 'uefi' does not match.*'bios'"):
                cli_mod._run_unattended(cidata_file, dry_run=False, firmware_provider=lambda: "bios")
            self.assertEqual(
                cli_mod._run_unattended(cidata_file, dry_run=True, firmware_provider=lambda: "bios"),
                0,
            )
        with tempfile.TemporaryDirectory() as tmp:
            sf = Path(tmp) / "state.json"
            state = WizardState(step=3, config=InstallConfig(
                password="test-password", target_disk="/dev/sda", firmware="bios"))
            save_wizard_state(state, sf)
            self.assertEqual(load_wizard_state(sf).config.firmware, "bios")
            loaded = WizardState.from_dict({"config": {"firmware": "plan9"}})
            self.assertEqual(loaded.config.firmware, "")

    # --- Limine assets & conf --------------------------------------------------
    def test_require_bootloader_assets_offline_gates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            share = Path(tmp)
            with self.assertRaisesRegex(RuntimeError, "missing the Limine UEFI binary"):
                require_bootloader_assets("uefi", share)
            with self.assertRaisesRegex(RuntimeError, "missing the Limine BIOS stage file"):
                require_bootloader_assets("bios", share)
            (share / "BOOTX64.EFI").write_bytes(b"MZ")
            self.assertEqual(require_bootloader_assets("uefi", share).name, "BOOTX64.EFI")
            self.assertIsNone(find_limine_bios_stage_file(share))
            (share / "limine-bios.bin").write_bytes(b"bin")
            self.assertEqual(find_limine_bios_stage_file(share).name, "limine-bios.bin")
            (share / "limine-bios.sys").write_bytes(b"sys")
            self.assertEqual(find_limine_bios_stage_file(share).name, "limine-bios.sys",
                             "current Limine .sys preferred over legacy .bin")
            self.assertEqual(require_bootloader_assets("bios", share).name, "limine-bios.sys")
            with self.assertRaisesRegex(ValueError, "Unsupported firmware"):
                require_bootloader_assets("plan9", share)

    def test_bios_limine_conf_omits_efi_entries_and_uki(self) -> None:
        win = DetectedBootEntry("Windows Boot Manager", "/EFI/Microsoft/Boot/bootmgfw.efi")
        conf = generate_limine_conf(
            root_uuid="root-1", luks_uuid="luks-1", firmware="bios", detected_entries=[win])
        self.assertIn("Boot firmware: BIOS", conf)
        self.assertIn("protocol: linux", conf)
        self.assertIn("rd.luks.name=luks-1=cryptroot", conf)
        self.assertNotIn("Windows Boot Manager", conf)
        self.assertNotIn("Fallback UKI", conf)
        self.assertNotIn("protocol: efi", conf)
        uefi_conf = generate_limine_conf(root_uuid="root-1", firmware="uefi", detected_entries=[win])
        self.assertIn("Windows Boot Manager", uefi_conf)
        self.assertIn("/Kanso OS (Fallback UKI)", uefi_conf)
        with self.assertRaisesRegex(ValueError, "Unsupported firmware"):
            generate_limine_conf(root_uuid="root-1", firmware="plan9")

    def test_snapshot_script_maintains_bios_conf(self) -> None:
        conf_text = generate_limine_conf(root_uuid="root-9", firmware="bios")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            conf = root / "limine.conf"
            conf.write_text(conf_text, encoding="utf-8")
            snaps = root / ".snapshots"
            (snaps / "2026-12-13_01").mkdir(parents=True)
            proc = subprocess.run(
                ["bash", str(ISO_DIR / "airootfs" / "usr" / "local" / "bin" / "kanso-limine-snapshots"),
                 str(conf), str(snaps)],
                capture_output=True, text=True, check=True)
            self.assertEqual(proc.returncode, 0)
            updated = conf.read_text(encoding="utf-8")
            self.assertIn("rootflags=subvol=@factory", updated)
            self.assertIn("rootflags=subvol=@snapshots/2026-12-13_01", updated)
            self.assertNotIn("Fallback UKI", updated)

    # --- engine dry-runs --------------------------------------------------------
    def _dry_engine(self, disk, *, mode, firmware, luks=False, region=None, reuse=None):
        plan = build_partition_plan(
            disk, mode=mode, luks_enabled=luks, free_region=region,
            reuse_esp_path=reuse, firmware=firmware)
        cfg = InstallConfig(
            username="kanso", password="test-password", hostname="kanso-box",
            target_disk=disk.path, disk_mode=mode, firmware=firmware,
            luks_enabled=luks,
            luks_passphrase="very-secure-passphrase" if luks else "",
            free_space_start_mib=region.start_mib if region else None,
            free_space_end_mib=region.end_mib if region else None,
            reuse_esp_path=reuse,
        )
        engine = InstallEngine(cfg, plan, dry_run=True, detected_hardware_packages=["mesa"])
        return engine, engine.run()

    def test_engine_bios_full_disk_dry_run_never_touches_efi(self) -> None:
        disk = DiskInfo(path="/dev/sda", model="BIOS Disk", size_bytes=64 * (1024**3))
        engine, report = self._dry_engine(disk, mode="full_disk", firmware="bios", luks=True)
        self.assertTrue(report.ok)
        self.assertEqual(report.firmware, "bios")
        self.assertEqual(len(report.steps_completed), 8)
        joined = [" ".join(c) for c in report.commands]
        self.assertTrue(any("sgdisk" in c and "-t1:ef02" in c for c in joined), joined)
        self.assertTrue(any("sgdisk" in c and "-t2:8300" in c and "KANSO-BOOT" in c for c in joined))
        self.assertTrue(any(c == "mkfs.fat -F32 -n KANSO-BOOT /dev/sda2" for c in joined), joined)
        self.assertTrue(
            any("install -d -o greeter -g greeter /var/lib/regreet" in c for c in joined),
            "fresh installs must pre-create the greeter state dir or login crashes",
        )
        self.assertTrue(any(c.startswith("limine bios-install /dev/sda 1") for c in joined), joined)
        self.assertTrue(any("cp" in c and "limine-bios.sys" in c and "/boot/limine/" in c for c in joined))
        self.assertFalse(any("efibootmgr" in c for c in joined), "BIOS must never create EFI entries")
        self.assertFalse(any("BOOTX64.EFI" in c for c in joined), "BIOS must never copy EFI binaries")
        self.assertIn("Boot firmware: BIOS", report.limine_conf)
        self.assertNotIn("Fallback UKI", report.limine_conf)
        self.assertIn("/boot                 vfat", report.fstab)
        self.assertIn("/dev/mapper/cryptroot", report.fstab)

    def test_engine_bios_free_space_gpt_dry_run(self) -> None:
        disk = self._gpt_disk()
        region = FreeRegion(102401, 131070)
        engine, report = self._dry_engine(
            disk, mode="free_space", firmware="bios", region=region)
        self.assertTrue(report.ok)
        self.assertEqual(report.firmware, "bios")
        joined = [" ".join(c) for c in report.commands]
        self.assertTrue(any("-n2:" in c and "-t2:ef02" in c and "-u2:" in c for c in joined), joined)
        self.assertTrue(any("-n3:" in c and "-t3:8300" in c for c in joined))
        # dry-run sector size is 512 -> 2048 sectors/MiB exact-end root extent.
        self.assertTrue(any(f"-n4:{(102401 + 1 + 1024) * 2048}:{131070 * 2048 - 1}" in c for c in joined), joined)
        self.assertTrue(any(c.startswith("limine bios-install /dev/sda 2") for c in joined))
        self.assertFalse(any("efibootmgr" in c or "BOOTX64" in c for c in joined))
        self.assertEqual(engine.plan.preserved_partitions[0].path, "/dev/sda1")

    def test_engine_uefi_dry_run_unchanged_and_firmware_mismatch_refused(self) -> None:
        disk = DiskInfo(path="/dev/vda", model="VirtIO", size_bytes=64 * (1024**3))
        engine, report = self._dry_engine(disk, mode="full_disk", firmware="uefi")
        self.assertTrue(report.ok)
        self.assertEqual(report.firmware, "uefi")
        joined = [" ".join(c) for c in report.commands]
        self.assertTrue(any(c.startswith("efibootmgr --create") for c in joined))
        self.assertTrue(any("BOOTX64.EFI" in c for c in joined))
        self.assertTrue(
            any("/EFI/BOOT/BOOTX64.EFI" in c for c in joined),
            "a firmware fallback loader must be installed even when efibootmgr fails",
        )
        self.assertFalse(any("bios-install" in c or "-t1:ef02" in c for c in joined))
        self.assertIn("/Kanso OS (Fallback UKI)", report.limine_conf)
        # Config firmware vs plan firmware mismatch: refused before commands.
        plan = build_partition_plan(disk, mode="full_disk", firmware="uefi")
        cfg = InstallConfig(username="kanso", password="test-password", hostname="kanso-box",
                            target_disk="/dev/vda", firmware="bios")
        bad = InstallEngine(cfg, plan, dry_run=True)
        with self.assertRaisesRegex(ValueError, "firmware .* does not match"):
            bad.run()
        self.assertEqual(bad.report.commands, [], "no sgdisk/mkfs/EFI command may be issued")

    # --- TUI ---------------------------------------------------------------------
    def test_tui_detects_firmware_and_blocks_bios_mbr_dual_boot_at_install(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "state.json"
            tui = KansoTUI(state_file=state_file, firmware_provider=lambda: "bios")
            self.assertEqual(tui._ensure_firmware(), "bios")
            self.assertEqual(tui.state.config.firmware, "bios")
            sticky = KansoTUI(
                state_file=state_file,
                firmware_provider=lambda: self.fail("preset firmware must not be re-detected"),
            )
            sticky.state.config.firmware = "uefi"
            self.assertEqual(sticky._ensure_firmware(), "uefi")

            # BIOS session + MBR disk in Free Space mode: the install step
            # must refuse and return to disk selection (planner gate).
            msdos_disk = self._gpt_disk(partition_table="msdos")
            tui = KansoTUI(state_file=state_file, disks_provider=lambda: [msdos_disk],
                           firmware_provider=lambda: "bios")
            tui._clear = lambda: None  # type: ignore[method-assign]
            tui._pause = lambda prompt="": None  # type: ignore[method-assign]
            tui.state = WizardState(
                step=5,
                config=InstallConfig(
                    username="kanso", password="test-password", hostname="kanso-box",
                    target_disk=msdos_disk.path,
                    target_disk_fingerprint=disk_fingerprint(msdos_disk),
                    disk_mode="free_space", free_space_start_mib=102401,
                    free_space_end_mib=131070, firmware="",
                ),
                confirmed_destructive=True,
            )
            self.assertIsNone(tui._step_install())
            self.assertEqual(tui.state.step, 3)
            self.assertEqual(tui.state.config.firmware, "bios")
            title, _hint = friendly_install_error(ValueError(
                "BIOS Free Space (dual-boot) install requires a GPT disk, "
                "but /dev/sda uses MBR (msdos) partition table."))
            self.assertIn("not supported", title)

    # --- ISO packaging -------------------------------------------------------------
    def test_live_bios_iso_packaging_contracts(self) -> None:
        profile = (ISO_DIR / "profiledef.sh").read_text(encoding="utf-8")
        self.assertIn("'bios.syslinux'", profile)
        self.assertIn("'uefi.systemd-boot'", profile)
        packages = [
            line.strip() for line in (ISO_DIR / "packages.x86_64").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        self.assertIn("syslinux", packages, "mkarchiso bios.syslinux needs the syslinux package files")
        self.assertIn("limine", packages)
        sys_cfg = (ISO_DIR / "syslinux" / "kanso_sys.cfg").read_text(encoding="utf-8")
        # mkarchiso substitutes these tokens per its _make_bootmode_bios.syslinux.
        self.assertIn("archisobasedir=%INSTALL_DIR%", sys_cfg)
        self.assertIn("archisosearchuuid=%ARCHISO_UUID%", sys_cfg)
        self.assertIn("/%INSTALL_DIR%/boot/x86_64/vmlinuz-linux", sys_cfg)
        main_cfg = (ISO_DIR / "syslinux" / "syslinux.cfg").read_text(encoding="utf-8")
        self.assertIn("INCLUDE kanso_sys.cfg", main_cfg)
        self.assertIn("UI menu.c32", main_cfg)  # *.c32 files are copied by mkarchiso
        # Installed root image must carry Limine BIOS assets for offline use.
        proc = subprocess.run(
            ["bash", str(ISO_DIR / "builder" / "build-root-image.sh"), "--dry-run"],
            capture_output=True, text=True, check=True)
        self.assertIn("limine", proc.stdout)


if __name__ == "__main__":
    unittest.main()
