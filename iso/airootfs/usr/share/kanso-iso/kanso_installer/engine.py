"""Offline Btrfs + LUKS2 + Limine installation execution engine."""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tomllib
from typing import Callable
from uuid import uuid4

from .disks import (
    EFI_GUID, FreeRegion, PartitionPlan, build_partition_plan, discover_disks,
    disk_fingerprint, validate_disk_identity, validate_target_disk,
)
from .firmware import resolve_firmware
from .limine import (
    DEFAULT_LIMINE_SHARE_DIR,
    DetectedBootEntry,
    build_kernel_cmdline,
    detect_efi_boot_entries,
    find_limine_bios_stage_file,
    generate_limine_conf,
    require_bootloader_assets,
)
from .state import InstallConfig

BTRFS_MOUNT_OPTS = "compress=zstd:3,noatime,ssd,space_cache=v2"
DEFAULT_PAYLOAD_DIR = Path("/opt/kanso-iso")
DEFAULT_TARGET_ROOT = Path("/mnt/kanso-target")

# Packages whose absence from the offline mirror must not silently produce a
# display-less system. Everything else emitted by kanso-hardware-detect is an
# optional delta: skipping it with a warning beats aborting a healthy install.
CORE_HARDWARE_PACKAGES = frozenset(
    {
        "mesa",
        "intel-ucode",
        "amd-ucode",
        "vulkan-intel",
        "vulkan-radeon",
        "vulkan-virtio",
        "dkms",
        "linux-headers",
        "nvidia-open-dkms",
        "nvidia-utils",
    }
)


def partition_hardware_packages(
    requested: list[str],
    available: set[str],
    already_installed: set[str] | None = None,
) -> tuple[list[str], list[str]]:
    """Split requested hardware packages into installable vs skipped.

    ``already_installed`` is the set of packages already present in the extracted
    ``kanso-root.sfs`` image (which ``build-offline-mirror.sh`` deliberately
    omits from the delta mirror, e.g. ``mesa``). Those packages are already
    satisfied and do not need to be in the offline mirror or reinstalled.

    ``available`` is the offline mirror's package set. An empty set means the
    mirror listing was unavailable, so every remaining package is kept (pacman
    stays the strict authority). Missing *core* packages raise; missing optional
    packages are returned as skipped so the caller can warn and continue.
    """
    installed = already_installed or set()
    needed = [pkg for pkg in requested if pkg not in installed]
    if not available:
        return needed, []
    installable = [pkg for pkg in needed if pkg in available]
    skipped = [pkg for pkg in needed if pkg not in available]
    missing_core = [pkg for pkg in skipped if pkg in CORE_HARDWARE_PACKAGES]
    if missing_core:
        raise RuntimeError(
            "Offline mirror is missing required hardware package(s): "
            + ", ".join(missing_core)
            + ". Rebuild the ISO with build-offline-mirror.sh, then retry."
        )
    return installable, skipped


@dataclass(frozen=True)
class StepProgress:
    index: int
    total: int
    name: str
    status: str  # "running" | "done" | "error"
    detail: str = ""

    @property
    def fraction(self) -> float:
        if self.total <= 0:
            return 0.0
        completed = self.index if self.status == "done" else max(0.0, self.index - 0.5)
        return min(1.0, completed / self.total)


@dataclass
class InstallReport:
    ok: bool
    dry_run: bool
    firmware: str = ""
    commands: list[list[str]] = field(default_factory=list)
    steps_completed: list[str] = field(default_factory=list)
    boot_warning: str = ""
    limine_conf: str = ""
    fstab: str = ""
    detected_os_entries: list[DetectedBootEntry] = field(default_factory=list)
    hardware_packages: list[str] = field(default_factory=list)
    skipped_hardware_packages: list[str] = field(default_factory=list)


ProgressCallback = Callable[[StepProgress], None]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_sha256_manifest(manifest_path: Path) -> list[str]:
    """Verify every `sha256  filename` line in a checksum file; return errors if any."""
    errors: list[str] = []
    base = manifest_path.parent
    for raw in manifest_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            errors.append(f"Malformed checksum line in {manifest_path}: {line!r}")
            continue
        expected, rel = parts[0].lower(), parts[1].lstrip("*").strip()
        target = base / rel
        if not target.is_file():
            errors.append(f"Missing artifact referenced by {manifest_path.name}: {rel}")
            continue
        actual = sha256_file(target)
        if actual != expected:
            errors.append(f"SHA-256 mismatch for {rel}: expected {expected}, got {actual}")
    return errors


def build_fstab(
    *,
    root_uuid: str,
    esp_uuid: str,
    luks_enabled: bool,
) -> str:
    root_spec = "/dev/mapper/cryptroot" if luks_enabled else f"UUID={root_uuid}"
    lines = [
        "# Static file system information generated by Kanso OS Installer.",
        f"{root_spec:<38} /                     btrfs {BTRFS_MOUNT_OPTS},subvol=@ 0 0",
        f"{root_spec:<38} /home                 btrfs {BTRFS_MOUNT_OPTS},subvol=@home 0 0",
        f"{root_spec:<38} /var/log              btrfs {BTRFS_MOUNT_OPTS},subvol=@var_log 0 0",
        f"{root_spec:<38} /var/cache/pacman/pkg btrfs {BTRFS_MOUNT_OPTS},subvol=@var_cache_pacman 0 0",
        f"{root_spec:<38} /.snapshots           btrfs {BTRFS_MOUNT_OPTS},subvol=@snapshots 0 0",
        f"UUID={esp_uuid:<33} /boot                 vfat  umask=0077 0 2",
        "",
    ]
    return "\n".join(lines)


class InstallEngine:
    """Executes the 8-stage offline Kanso OS Btrfs installation cleanly."""

    STAGE_NAMES: tuple[str, ...] = (
        "Verify offline media & SHA-256 checksums",
        "Apply disk partition layout",
        "Format storage & configure encryption",
        "Write kanso-root.sfs & Btrfs subvolumes (@ + @factory)",
        "Configure system identity, user & fstab",
        "Install offline hardware-delta packages",
        "Install Limine bootloader & scan dual-boot systems",
        "Finalize & unmount target filesystems",
    )

    def __init__(
        self,
        config: InstallConfig,
        plan: PartitionPlan,
        *,
        payload_dir: Path = DEFAULT_PAYLOAD_DIR,
        target_root: Path = DEFAULT_TARGET_ROOT,
        dry_run: bool = False,
        on_progress: ProgressCallback | None = None,
        detected_hardware_packages: list[str] | None = None,
        detected_boot_entries: list[DetectedBootEntry] | None = None,
    ) -> None:
        self.config = config
        self.plan = plan
        self.payload_dir = payload_dir
        self.target_root = target_root
        self.dry_run = dry_run
        self.on_progress = on_progress
        self._preset_hw_packages = detected_hardware_packages
        self._preset_boot_entries = detected_boot_entries
        self._firmware = plan.firmware
        self.report = InstallReport(ok=False, dry_run=dry_run)

    def _emit(self, idx: int, status: str, detail: str = "") -> None:
        name = self.STAGE_NAMES[idx - 1]
        if status == "done":
            self.report.steps_completed.append(name)
        if self.on_progress is not None:
            self.on_progress(
                StepProgress(
                    index=idx,
                    total=len(self.STAGE_NAMES),
                    name=name,
                    status=status,
                    detail=detail,
                )
            )

    def _run(
        self,
        argv: list[str],
        *,
        input_text: str | None = None,
        check: bool = True,
    ) -> str:
        self.report.commands.append(list(argv))
        if self.dry_run:
            return ""
        proc = subprocess.run(
            argv,
            input=input_text,
            capture_output=True,
            text=True,
            check=False,
        )
        if check and proc.returncode != 0:
            details = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(
                f"Command {argv!r} failed (exit {proc.returncode})" + (f":\n{details}" if details else "")
            )
        return proc.stdout.strip()

    def _blkid_uuid(self, device: str, fallback: str) -> str:
        if self.dry_run:
            self.report.commands.append(["blkid", "-s", "UUID", "-o", "value", device])
            return fallback
        out = self._run(["blkid", "-s", "UUID", "-o", "value", device])
        return out or fallback

    def _detect_hardware_packages(self) -> list[str]:
        if self._preset_hw_packages is not None:
            pkgs = list(self._preset_hw_packages)
        elif self.dry_run:
            pkgs = ["intel-ucode", "mesa", "vulkan-virtio"]
        else:
            proc = subprocess.run(
                ["/usr/local/bin/kanso-hardware-detect"],
                capture_output=True,
                text=True,
                check=False,
            )
            pkgs = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
        if self.config.install_qemu_guest_agent and "qemu-guest-agent" not in pkgs:
            pkgs.append("qemu-guest-agent")
        return pkgs

    def run(self) -> InstallReport:
        errors = self.config.validate(require_password=True)
        if errors:
            raise ValueError("Cannot start installation:\n  - " + "\n  - ".join(errors))
        if self.config.target_disk and self.config.target_disk != self.plan.disk.path:
            raise ValueError(
                f"Refusing to install: configured target drive {self.config.target_disk} does not match "
                f"the planned drive {self.plan.disk.path}. Re-run disk selection so the confirmed drive is used."
            )
        validate_disk_identity(self.plan.disk, self.config.target_disk_fingerprint)
        # Firmware is decided before any plan is presented (TUI/cidata/CLI
        # detection) and persisted in the config. A legacy config without a
        # firmware value inherits the plan's firmware (UEFI for plans built
        # before BIOS support). A mismatch between the two is refused here,
        # before a single command runs: writing EFI entries under BIOS (or a
        # BIOS MBR under UEFI) would silently produce an unbootable system.
        effective_firmware = resolve_firmware(self.config.firmware, self.plan.firmware)
        if not effective_firmware:
            raise ValueError("Cannot determine boot firmware. Re-run disk selection so the firmware is detected.")
        if self.config.firmware and self.config.firmware != self.plan.firmware:
            raise ValueError(
                f"Refusing to install: configured firmware {self.config.firmware!r} does not match "
                f"the planned firmware {self.plan.firmware!r}. Re-run disk selection so the "
                "confirmed firmware and layout are used."
            )
        self._firmware = effective_firmware
        self.report.firmware = effective_firmware
        region = None
        if self.config.disk_mode == "free_space":
            region = FreeRegion(self.config.free_space_start_mib, self.config.free_space_end_mib)
        expected = build_partition_plan(
            self.plan.disk, mode=self.config.disk_mode, luks_enabled=self.config.luks_enabled,
            free_region=region, reuse_esp_path=self.config.reuse_esp_path,
            firmware=effective_firmware,
        )
        if self.plan != expected:
            raise ValueError("The partition plan differs from the confirmed layout. Select the drive again.")

        disk = self.plan.disk.path
        esp = self.plan.esp_partition
        root_part = self.plan.root_partition
        btrfs_dev = "/dev/mapper/cryptroot" if self.plan.luks_enabled else root_part.path
        top_mnt = self.target_root.parent / "kanso-btrfs-top"

        try:
            return self._run_stages(
                disk=disk,
                esp=esp,
                root_part=root_part,
                btrfs_dev=btrfs_dev,
                top_mnt=top_mnt,
            )
        except BaseException as exc:
            if not self.dry_run:
                self._cleanup_after_failure(top_mnt)
                if self._created_partitions or self._luks_opened or self._target_mounted or self._top_mounted:
                    raise RuntimeError(
                        "Cleanup incomplete. Review partitions and mounted volumes before retrying. "
                        f"Installation error: {exc}"
                    ) from exc
            raise

    def _cleanup_after_failure(self, top_mnt: Path) -> None:
        # Never delete partitions after a busy unmount or a failed LUKS close.
        # Preserve the original installation error if cleanup itself fails.
        try:
            if self._top_mounted:
                self._run(["umount", "-R", str(top_mnt)])
                self._top_mounted = False
            if self._target_mounted:
                self._run(["umount", "-R", str(self.target_root)])
                self._target_mounted = False
            if self._luks_opened:
                self._run(["cryptsetup", "close", "cryptroot"])
                self._luks_opened = False
            if self.plan.wipe_disk or not self._created_partitions:
                return
            # A device path and partition number can be recycled. Check the
            # unique GPT IDs assigned by this run before deleting anything.
            disk = self.plan.disk.path
            for number, guid in self._created_partitions.items():
                info = self._run(["sgdisk", "-i", str(number), disk])
                if not re.search(rf"^Partition unique GUID:\s*{guid}\s*$", info, re.I | re.M):
                    return
            for number in reversed(self._created_partitions):
                self._run(["sgdisk", "-d", str(number), disk])
            self._created_partitions.clear()
            self._run(["partprobe", disk])
            self._run(["udevadm", "settle"])
        except (RuntimeError, OSError):
            return

    def _check_shared_esp(self) -> None:
        # The kernel and mkinitcpio presets use fixed names. Stop before the
        # first write to this ESP if they would collide with another system.
        boot = self.target_root / "boot"
        for name in ("EFI/Kanso", "vmlinuz-linux", "initramfs-linux.img",
                     "initramfs-linux-fallback.img", "kanso-fallback.efi",
                     "intel-ucode.img", "amd-ucode.img"):
            if (boot / name).exists():
                raise RuntimeError(
                    f"The shared EFI partition already contains {name}. "
                    "Kanso will not overwrite existing boot files. Use a separate EFI partition."
                )
        if not self.dry_run and shutil.disk_usage(boot).free < 900 * 1024**2:
            raise RuntimeError(
                "The shared EFI partition needs at least 900 MiB free for Kanso boot files. "
                "Use a separate EFI partition or make room before retrying."
            )

    def _install_uefi(self, disk: str, partition: int, config: str) -> bool:
        """Return whether firmware has an entry or a Kanso-owned fallback."""
        efi = self.target_root / "boot" / "EFI"
        source = self.target_root / "usr/share/limine/BOOTX64.EFI"
        fallback = efi / "BOOT"
        can_install_fallback = not any(
            (fallback / name).exists() for name in ("BOOTX64.EFI", "limine.conf")
        )
        # Limine looks beside its executable first. Never edit another
        # loader's configuration or the shared /limine directory.
        destinations = [efi / "Kanso"]
        if can_install_fallback:
            destinations.append(fallback)
        for directory in destinations:
            self._run(["mkdir", "-p", str(directory)])
            self._run(["cp", str(source), str(directory / "BOOTX64.EFI")])
            if not self.dry_run:
                (directory / "limine.conf").write_text(config, encoding="utf-8")
        try:
            self._run([
                "efibootmgr", "--create", "--disk", disk, "--part", str(partition),
                "--label", "Kanso OS", "--loader", r"\EFI\Kanso\BOOTX64.EFI", "--unicode",
            ])
        except (RuntimeError, OSError):
            if can_install_fallback:
                self.report.boot_warning = (
                    "Firmware registration failed. Kanso installed its fallback at EFI/BOOT/BOOTX64.EFI. "
                    "If needed, select EFI/Kanso/BOOTX64.EFI in your firmware."
                )
                return True
            self.report.boot_warning = (
                "Boot setup incomplete. Firmware registration failed and existing fallback files were preserved. "
                "Your installation is intact. Use the firmware boot menu to add or start "
                "EFI/Kanso/BOOTX64.EFI on the EFI partition. Do not reinstall."
            )
            return False
        return True

    def _run_stages(
        self,
        *,
        disk: str,
        esp,
        root_part,
        btrfs_dev: str,
        top_mnt: Path,
    ) -> InstallReport:
        self._luks_opened = False
        self._top_mounted = False
        self._target_mounted = False
        self._created_partitions: dict[int, str] = {}

        # Stage 1: Verify offline media & SHA-256 checksums.
        self._emit(1, "running", "Checking kanso-root.sfs and offline mirror manifests")
        root_sfs = self.payload_dir / "kanso-root.sfs"
        root_sha = self.payload_dir / "kanso-root.sfs.sha256"
        mirror_dir = self.payload_dir / "offline-mirror"
        mirror_sha = mirror_dir / "SHA256SUMS"
        if not self.dry_run:
            if not root_sfs.is_file():
                raise FileNotFoundError(f"Missing root image: {root_sfs}")
            if root_sha.is_file():
                errs = verify_sha256_manifest(root_sha)
                if errs:
                    raise RuntimeError("; ".join(errs))
            if mirror_sha.is_file():
                errs = verify_sha256_manifest(mirror_sha)
                if errs:
                    raise RuntimeError("; ".join(errs))
            # Fail before any disk write when the live media lacks the
            # bootloader assets for the detected firmware (BIOS stage file
            # + `limine` binary, or UEFI binary). Only enforced when the live
            # Limine share directory exists; running from a source checkout
            # without the packaged share falls through to the stage-7 target
            # checks.
            if DEFAULT_LIMINE_SHARE_DIR.is_dir():
                require_bootloader_assets(self._firmware, DEFAULT_LIMINE_SHARE_DIR)
                if self._firmware == "bios" and shutil.which("limine") is None:
                    raise RuntimeError(
                        "Offline media is missing the 'limine' executable required for "
                        "BIOS installation (limine bios-install). Rebuild the ISO with "
                        "the 'limine' package in iso/packages.x86_64, then retry."
                    )
        self._emit(1, "done", "Offline media verified")

        # Stage 2: Apply disk partition layout.
        self._emit(2, "running", f"Applying {self.plan.mode} layout to {disk}")
        if not self.dry_run:
            # Verifying the payload can take minutes. Recheck even unattended
            # plans just before writing, including new mounts and boot media.
            current = next((d for d in discover_disks() if d.path == disk), None)
            if current is None:
                raise ValueError("The target drive disappeared. Select the drive again.")
            validate_target_disk(current)
            validate_disk_identity(current, disk_fingerprint(self.plan.disk))
        if self.plan.wipe_disk:
            self._run(["sgdisk", "--zap-all", disk])
            if self._firmware == "bios":
                bios_boot = self.plan.bios_boot_partition
                assert bios_boot is not None  # planner guarantees EF02 for BIOS full-disk
                self._run(["sgdisk", f"-n{bios_boot.number}:0:+{bios_boot.size_mib}M", f"-t{bios_boot.number}:ef02", f"-c{bios_boot.number}:KANSO-BIOS-BOOT", disk])
                self._run(["sgdisk", f"-n{esp.number}:0:+{esp.size_mib}M", f"-t{esp.number}:8300", f"-c{esp.number}:KANSO-BOOT", disk])
                self._run(["sgdisk", f"-n{root_part.number}:0:0", f"-t{root_part.number}:8300", f"-c{root_part.number}:KANSO-ROOT", disk])
            else:
                self._run(["sgdisk", f"-n1:0:+{esp.size_mib}M", "-t1:ef00", "-c1:KANSO-ESP", disk])
                self._run(["sgdisk", "-n2:0:0", "-t2:8300", "-c2:KANSO-ROOT", disk])
        else:
            sector_bytes = 512 if self.dry_run else int(self._run(["blockdev", "--getss", disk]))
            if sector_bytes not in (512, 4096):
                raise ValueError("Unsupported logical sector size for Free Space mode.")
            sectors_per_mib = (1024 * 1024) // sector_bytes

            def _create(planned, type_code: str, label: str, *, exact_end: bool) -> None:
                guid = str(uuid4())
                start_sec = planned.start_mib * sectors_per_mib
                if exact_end:
                    end_spec = f"{planned.end_mib * sectors_per_mib - 1}"
                else:
                    end_spec = f"+{planned.size_mib}M"
                self._run(
                    [
                        "sgdisk",
                        f"-n{planned.number}:{start_sec}:{end_spec}",
                        f"-t{planned.number}:{type_code}",
                        f"-u{planned.number}:{guid}",
                        f"-c{planned.number}:{label}",
                        disk,
                    ]
                )
                self._created_partitions[planned.number] = guid

            if self.plan.bios_boot_partition is not None:
                _create(self.plan.bios_boot_partition, "ef02", "KANSO-BIOS-BOOT", exact_end=False)
            if esp.format_partition:
                _create(esp, "ef00" if esp.role == "esp" else "8300", "KANSO-ESP" if esp.role == "esp" else "KANSO-BOOT", exact_end=False)
            _create(root_part, "8300", "KANSO-ROOT", exact_end=True)
        self._run(["partprobe", disk])
        self._run(["udevadm", "settle"])
        self._emit(2, "done", f"Partitioned {disk} cleanly")

        # Stage 3: Format storage & configure optional LUKS2 encryption.
        self._emit(3, "running", "Formatting partitions" + (" with LUKS2" if self.plan.luks_enabled else ""))
        if esp.format_partition:
            boot_label = "KANSO-BOOT" if esp.role == "boot" else "KANSO-ESP"
            self._run(["mkfs.fat", "-F32", "-n", boot_label, esp.path])

        luks_uuid: str | None = None
        if self.plan.luks_enabled:
            self._run(
                [
                    "cryptsetup",
                    "luksFormat",
                    "--batch-mode",
                    "--type",
                    "luks2",
                    "--pbkdf",
                    "argon2id",
                    "--cipher",
                    "aes-xts-plain64",
                    "--key-size",
                    "512",
                    "--label",
                    "KANSO-LUKS",
                    root_part.path,
                    "-",
                ],
                input_text=self.config.luks_passphrase,
            )
            self._run(
                ["cryptsetup", "open", root_part.path, "cryptroot", "--key-file", "-"],
                input_text=self.config.luks_passphrase,
            )
            self._luks_opened = True
            luks_uuid = self._blkid_uuid(root_part.path, "11111111-2222-3333-4444-555555555555")

        self._run(["mkfs.btrfs", "-f", "-L", "KANSO", btrfs_dev])
        # Assign fresh unique Btrfs filesystem UUID (fsid) & maximize filesystem geometry.
        self._run(["btrfstune", "-f", "-u", btrfs_dev])
        root_uuid = self._blkid_uuid(btrfs_dev, "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
        esp_uuid = self._blkid_uuid(esp.path, "ABCD-1234")
        self._emit(3, "done", f"Btrfs ready (UUID {root_uuid[:8]}...)")

        # Stage 4: Write kanso-root.sfs & create Btrfs subvolumes + @factory read-only snapshot.
        self._emit(4, "running", "Extracting kanso-root.sfs into compressed Btrfs @ subvolume")
        self._run(["mkdir", "-p", str(top_mnt), str(self.target_root)])
        self._run(["mount", "-o", BTRFS_MOUNT_OPTS, btrfs_dev, str(top_mnt)])
        self._top_mounted = True
        self._run(["btrfs", "filesystem", "resize", "max", str(top_mnt)])
        for subvol in ("@", "@home", "@var_log", "@var_cache_pacman", "@snapshots"):
            self._run(["btrfs", "subvolume", "create", str(top_mnt / subvol)])
        self._run(["unsquashfs", "-f", "-d", str(top_mnt / "@"), str(root_sfs)])
        self._run(
            [
                "chmod",
                "0755",
                str(top_mnt / "@"),
                str(top_mnt / "@" / "etc"),
                str(top_mnt / "@" / "etc" / "greetd"),
                str(top_mnt / "@" / "etc" / "plymouth"),
                str(top_mnt / "@" / "etc" / "skel"),
                str(top_mnt / "@" / "usr"),
                str(top_mnt / "@" / "usr" / "lib"),
                str(top_mnt / "@" / "usr" / "share"),
            ]
        )
        for rel_file in (
            "etc/passwd",
            "etc/group",
            "etc/nsswitch.conf",
            "etc/os-release",
            "etc/ld.so.cache",
            "etc/greetd/config.toml",
            "etc/plymouth/plymouthd.conf",
        ):
            p = top_mnt / "@" / rel_file
            if self.dry_run or p.is_file():
                self._run(["chmod", "0644", str(p)], check=False)
        # Create immutable factory baseline snapshot right after clean extraction.
        self._run(["btrfs", "subvolume", "snapshot", "-r", str(top_mnt / "@"), str(top_mnt / "@factory")])
        self._run(["umount", str(top_mnt)])
        self._top_mounted = False

        # Mount installed target subvolumes + ESP for configuration.
        self._run(["mount", "-o", f"{BTRFS_MOUNT_OPTS},subvol=@", btrfs_dev, str(self.target_root)])
        self._target_mounted = True
        for sub_mount, subvol in (
            ("home", "@home"),
            ("var/log", "@var_log"),
            ("var/cache/pacman/pkg", "@var_cache_pacman"),
            (".snapshots", "@snapshots"),
        ):
            target_dir = self.target_root / sub_mount
            self._run(["mkdir", "-p", str(target_dir)])
            self._run(["mount", "-o", f"{BTRFS_MOUNT_OPTS},subvol={subvol}", btrfs_dev, str(target_dir)])
        self._run(["mkdir", "-p", str(self.target_root / "boot")])
        self._run(["mount", esp.path, str(self.target_root / "boot")])
        if self._firmware == "uefi" and not esp.format_partition:
            self._check_shared_esp()
        # Populate the freshly mounted FAT32 ESP with the packaged Linux kernel so
        # mkinitcpio -P and Limine always find /boot/vmlinuz-linux.
        self._run(
            [
                "arch-chroot",
                str(self.target_root),
                "bash",
                "-c",
                'for k in /usr/lib/modules/*/vmlinuz; do [ -f "$k" ] && cp -f "$k" /boot/vmlinuz-linux && break; done',
            ]
        )
        self._emit(4, "done", "Extracted kanso-root.sfs and created @factory snapshot")

        # Stage 5: System identity, user account, locale, keymap, fstab.
        self._emit(5, "running", f"Creating user '{self.config.username}' and system config")
        fstab_text = build_fstab(root_uuid=root_uuid, esp_uuid=esp_uuid, luks_enabled=self.plan.luks_enabled)
        self.report.fstab = fstab_text

        kb = self.config.keyboard
        if not self.dry_run:
            (self.target_root / "etc" / "fstab").write_text(fstab_text, encoding="utf-8")
            (self.target_root / "etc" / "hostname").write_text(f"{self.config.hostname}\n", encoding="utf-8")
            (self.target_root / "etc" / "hosts").write_text(
                f"127.0.0.1 localhost\n::1       localhost\n127.0.1.1 {self.config.hostname}.localdomain {self.config.hostname}\n",
                encoding="utf-8",
            )
            (self.target_root / "etc" / "vconsole.conf").write_text(
                f"KEYMAP={kb.vconsole_keymap}\nXKBLAYOUT={kb.xkb_layout}\n"
                + (f"XKBVARIANT={kb.xkb_variant}\n" if kb.xkb_variant else ""),
                encoding="utf-8",
            )
            (self.target_root / "etc" / "locale.conf").write_text(f"LANG={self.config.locale}\n", encoding="utf-8")
            locale_gen = self.target_root / "etc" / "locale.gen"
            if locale_gen.is_file():
                lg_text = locale_gen.read_text(encoding="utf-8", errors="ignore")
                target_line = f"{self.config.locale} UTF-8"
                if f"#{target_line}" in lg_text:
                    locale_gen.write_text(lg_text.replace(f"#{target_line}", target_line, 1), encoding="utf-8")
                elif target_line not in lg_text:
                    locale_gen.write_text(lg_text.rstrip() + f"\n{target_line}\n", encoding="utf-8")
            sudoers_wheel = self.target_root / "etc" / "sudoers.d" / "10-kanso-wheel"
            sudoers_wheel.parent.mkdir(parents=True, exist_ok=True)
            sudoers_wheel.write_text("%wheel ALL=(ALL:ALL) ALL\n", encoding="utf-8")
            sudoers_wheel.chmod(0o440)

        self._run(
            ["arch-chroot", str(self.target_root), "ln", "-sf", f"/usr/share/zoneinfo/{self.config.timezone}", "/etc/localtime"]
        )
        self._run(["arch-chroot", str(self.target_root), "hwclock", "--systohc"])
        self._run(["arch-chroot", str(self.target_root), "locale-gen"])
        self._run(
            [
                "arch-chroot",
                str(self.target_root),
                "useradd",
                "-m",
                "-G",
                "wheel,video,audio,input,network",
                "-s",
                "/usr/bin/zsh",
                "-c",
                self.config.full_name or self.config.username,
                self.config.username,
            ]
        )
        self._run(
            ["arch-chroot", str(self.target_root), "chpasswd"],
            input_text=f"{self.config.username}:{self.config.password}\n",
        )
        # Pre-seed default Sea Glass dark theme state, wallpaper, GTK palette, and user preferences.
        if not self.dry_run:
            user_home = self.target_root / "home" / self.config.username
            user_state = user_home / ".local" / "state" / "kanso"
            theme_src = self.target_root / "usr" / "share" / "kanso" / "themes" / "sea_glass"
            user_state.mkdir(parents=True, exist_ok=True)
            (user_state / ".managed-by-kanso").write_text("This directory is managed by kanso.\n", encoding="utf-8")
            (user_state / "active-theme").write_text("sea_glass\n", encoding="utf-8")
            (user_state / "appearance-mode").write_text("dark\n", encoding="utf-8")
            (user_state / "wallpaper-source").write_text(
                "/usr/share/kanso/themes/sea_glass/wp-dark.png\n", encoding="utf-8"
            )
            # First login greets the new user with kanso-welcome (see kanso-welcome.service).
            (user_state / "onboarding-pending").write_text("pending\n", encoding="utf-8")
            for src_name, dst_name in (
                ("hyprland.lua", "hyprland-theme.lua"),
                ("kittycolors.conf", "kitty-theme.conf"),
                ("rofi_theme.rasi", "rofi-theme.rasi"),
            ):
                src_file = theme_src / src_name
                if src_file.is_file():
                    (user_state / dst_name).write_bytes(src_file.read_bytes())
            wp_candidates = (
                theme_src / "wp-dark.png",
                self.target_root / "usr" / "share" / "kanso" / "wallpapers" / "sea-glass-platform-dark.png",
                theme_src / "wp.png",
            )
            for wp_src in wp_candidates:
                if wp_src.is_file():
                    shutil.copyfile(wp_src, user_state / "current-wallpaper")
                    break
            gtk_json = user_state / "gtk-apps-theme.json"
            if not gtk_json.is_file() and (theme_src / "palette.toml").is_file():
                palette = dict(
                    tomllib.loads((theme_src / "palette.toml").read_text(encoding="utf-8"))["styling"]["palette"]
                )
                palette["surface_opacity"] = 0.7
                palette["theme"] = "sea_glass"
                palette["material"] = "sea_glass"
                gtk_json.write_text(json.dumps(palette) + "\n", encoding="utf-8")
            for empty_lua in ("hyprland-settings.lua", "hyprland-motion.lua"):
                (user_state / empty_lua).touch()

            user_prefs = user_home / ".config" / "kanso" / "preferences.json"
            user_prefs.parent.mkdir(parents=True, exist_ok=True)
            defaults_path = self.target_root / "usr" / "share" / "kanso" / "settings" / "defaults.json"
            if user_prefs.is_file():
                prefs_data = json.loads(user_prefs.read_text(encoding="utf-8"))
            elif defaults_path.is_file():
                prefs_data = json.loads(defaults_path.read_text(encoding="utf-8"))
            else:
                prefs_data = {"hyprland": {}, "appearance": {}, "shell": {}}
            prefs_data.setdefault("hyprland", {})["input:kb_layout"] = kb.xkb_layout
            prefs_data.setdefault("appearance", {}).update(theme="sea_glass", mode="dark")
            prefs_data.setdefault("shell", {})["style"] = "sea_glass"
            user_prefs.write_text(json.dumps(prefs_data, indent=2) + "\n", encoding="utf-8")
            user_prefs.chmod(0o644)

            settings_lua = user_home / ".config" / "hypr" / "kanso-settings.lua"
            if settings_lua.is_file():
                lua_text = settings_lua.read_text(encoding="utf-8")
                lua_updated = re.sub(
                    r'\["input\.kb_layout"\]\s*=\s*"[^"]*"',
                    lambda _m: f'["input.kb_layout"] = {json.dumps(kb.xkb_layout)}',
                    lua_text,
                )
                settings_lua.write_text(lua_updated, encoding="utf-8")

            self._run(
                [
                    "arch-chroot",
                    str(self.target_root),
                    "chown",
                    "-R",
                    f"{self.config.username}:{self.config.username}",
                    f"/home/{self.config.username}",
                ],
                check=False,
            )
        if self.config.ssh_authorized_keys and not self.dry_run:
            ssh_dir = self.target_root / "home" / self.config.username / ".ssh"
            ssh_dir.mkdir(parents=True, exist_ok=True)
            auth_keys = ssh_dir / "authorized_keys"
            auth_keys.write_text("\n".join(self.config.ssh_authorized_keys) + "\n", encoding="utf-8")
            auth_keys.chmod(0o600)
            self._run(
                [
                    "arch-chroot",
                    str(self.target_root),
                    "chown",
                    "-R",
                    f"{self.config.username}:{self.config.username}",
                    f"/home/{self.config.username}/.ssh",
                ]
            )
        self._run(["arch-chroot", str(self.target_root), "pacman-key", "--init"])
        self._run(["arch-chroot", str(self.target_root), "pacman-key", "--populate", "archlinux", "kanso"])
        # The greeter persists its remembered selection under
        # /var/lib/regreet as the greeter user. Nothing in the root image
        # creates that directory (no greetd-regreet tmpfiles), and /var/lib
        # is root-owned, so a fresh install would crash the login screen
        # with PermissionError before it appears. Create it owned by greeter.
        self._run(
            ["arch-chroot", str(self.target_root), "install", "-d", "-o", "greeter", "-g", "greeter", "/var/lib/regreet"]
        )
        self._emit(5, "done", f"Configured {self.config.hostname} ({self.config.username})")

        # Stage 6: Install hardware-delta packages completely offline.
        # Use /var/cache/kanso-offline (NOT /tmp, which arch-chroot masks with a fresh tmpfs!).
        hw_packages = self._detect_hardware_packages()
        self.report.hardware_packages = hw_packages
        self._emit(6, "running", f"Installing {len(hw_packages)} hardware-delta packages offline")
        installed_hw_packages: list[str] = []
        if hw_packages:
            offline_dir = self.target_root / "var" / "cache" / "kanso-offline"
            offline_conf = offline_dir / "pacman.conf"
            target_mirror = offline_dir / "mirror"
            self._run(["mkdir", "-p", str(target_mirror)])
            self._run(["mount", "--bind", "-o", "ro", str(mirror_dir), str(target_mirror)])
            try:
                if not self.dry_run:
                    offline_conf.write_text(
                        "[options]\n"
                        "Architecture = x86_64\n"
                        "DisableSandbox\n"
                        "SigLevel = Optional TrustAll\n"
                        "LocalFileSigLevel = Optional\n\n"
                        "[offline]\n"
                        "Server = file:///var/cache/kanso-offline/mirror\n",
                        encoding="utf-8",
                    )
                self._run(
                    [
                        "arch-chroot",
                        str(self.target_root),
                        "pacman",
                        "--config",
                        "/var/cache/kanso-offline/pacman.conf",
                        "-Sy",
                        "--noconfirm",
                    ]
                )
                installable = list(hw_packages)
                already_installed_hw: list[str] = []
                if not self.dry_run:
                    installed_out = self._run(
                        [
                            "arch-chroot",
                            str(self.target_root),
                            "pacman",
                            "-Qq",
                        ],
                        check=False,
                    )
                    installed_set = {line.strip() for line in installed_out.splitlines() if line.strip()}
                    already_installed_hw = [pkg for pkg in hw_packages if pkg in installed_set]
                    avail_out = self._run(
                        [
                            "arch-chroot",
                            str(self.target_root),
                            "pacman",
                            "--config",
                            "/var/cache/kanso-offline/pacman.conf",
                            "-Slq",
                            "offline",
                        ],
                        check=False,
                    )
                    avail_set = {line.strip() for line in avail_out.splitlines() if line.strip()}
                    installable, skipped = partition_hardware_packages(
                        hw_packages, avail_set, already_installed=installed_set
                    )
                    self.report.skipped_hardware_packages = skipped
                if installable:
                    self._run(
                        [
                            "arch-chroot",
                            str(self.target_root),
                            "pacman",
                            "--config",
                            "/var/cache/kanso-offline/pacman.conf",
                            "-S",
                            "--noconfirm",
                            "--needed",
                            *installable,
                        ]
                    )
                installed_hw_packages = list(dict.fromkeys([*already_installed_hw, *installable]))
            finally:
                self._run(["umount", str(target_mirror)], check=False)
                self._run(["rm", "-rf", str(offline_dir)], check=False)
            if self.config.install_qemu_guest_agent and "qemu-guest-agent" in installed_hw_packages:
                self._run(["arch-chroot", str(self.target_root), "systemctl", "enable", "qemu-guest-agent.service"])
        skipped_note = (
            f" (skipped optional packages not in offline mirror: {', '.join(self.report.skipped_hardware_packages)})"
            if self.report.skipped_hardware_packages
            else ""
        )
        self._emit(6, "done", f"Offline hardware drivers installed{skipped_note}")

        # Stage 7: Configure Kanso Plymouth splash, real root cmdline, rebuild initramfs & install Limine.
        self._emit(7, "running", "Installing Limine bootloader & scanning existing systems")
        target_cmdline = build_kernel_cmdline(root_uuid=root_uuid, subvol="@", luks_uuid=luks_uuid)
        if not self.dry_run:
            cmdline_file = self.target_root / "etc" / "kernel" / "cmdline"
            cmdline_file.parent.mkdir(parents=True, exist_ok=True)
            cmdline_file.write_text(f"{target_cmdline}\n", encoding="utf-8")
            cmdline_file.chmod(0o644)
            plymouth_conf = self.target_root / "etc" / "plymouth" / "plymouthd.conf"
            plymouth_conf.parent.mkdir(parents=True, exist_ok=True)
            plymouth_conf.write_text("[Daemon]\nTheme=kanso\nShowDelay=0\n", encoding="utf-8")
            plymouth_conf.chmod(0o644)
        self._run(["arch-chroot", str(self.target_root), "plymouth-set-default-theme", "kanso"], check=False)
        self._run(["arch-chroot", str(self.target_root), "mkinitcpio", "-P"])

        if self._firmware == "bios":
            # EFI chainload entries and the EFI fallback UKI cannot run
            # under legacy BIOS; a BIOS install boots Kanso (and its
            # snapshots) only. Existing partitions are preserved untouched.
            detected_entries = []
        elif self._preset_boot_entries is not None:
            detected_entries = list(self._preset_boot_entries)
        elif self.dry_run:
            detected_entries = []
        else:
            detected_entries = detect_efi_boot_entries(self.target_root / "boot", run_limine_scan=True)
        self.report.detected_os_entries = detected_entries

        ucode_image: str | None = None
        if "intel-ucode" in hw_packages and (self.dry_run or (self.target_root / "boot" / "intel-ucode.img").is_file()):
            ucode_image = "intel-ucode.img"
        elif "amd-ucode" in hw_packages and (self.dry_run or (self.target_root / "boot" / "amd-ucode.img").is_file()):
            ucode_image = "amd-ucode.img"

        limine_conf = generate_limine_conf(
            root_uuid=root_uuid,
            luks_uuid=luks_uuid,
            ucode_image=ucode_image,
            detected_entries=detected_entries,
            firmware=self._firmware,
        )
        self.report.limine_conf = limine_conf

        boot_ready = True
        if self._firmware == "bios":
            # Limine BIOS: stage file + limine.conf live in the FAT32 /boot
            # partition's limine/ directory (partition path /limine/...,
            # one of the config locations upstream scans), and
            # ``limine bios-install`` writes stage 1 to the protective MBR
            # and stage 2 into the EF02 BIOS boot partition. No EFI files,
            # no efibootmgr: those steps are UEFI-only and must not run here.
            target_share = self.target_root / "usr" / "share" / "limine"
            if self.dry_run:
                stage_src = target_share / "limine-bios.sys"
            else:
                # Prefer the live media's share dir first so limine-bios.sys
                # always matches the live `limine bios-install` binary (even
                # if an ISO was rebuilt with --skip-root-image across a Limine
                # upgrade); fall back to the target root's share dir.
                stage = find_limine_bios_stage_file(DEFAULT_LIMINE_SHARE_DIR) or find_limine_bios_stage_file(
                    target_share
                )
                if stage is None:
                    raise RuntimeError(
                        "Offline media is missing the Limine BIOS stage file "
                        f"(expected limine-bios.sys in {DEFAULT_LIMINE_SHARE_DIR} or {target_share}). "
                        "Rebuild the ISO with the 'limine' package in the live media and root image, then retry."
                    )
                stage_src = stage
            self._run(["mkdir", "-p", str(self.target_root / "boot" / "limine")])
            self._run(["cp", str(stage_src), str(self.target_root / "boot" / "limine" / stage_src.name)])
            if not self.dry_run:
                limine_dir = self.target_root / "boot" / "limine"
                limine_dir.mkdir(parents=True, exist_ok=True)
                (limine_dir / "limine.conf").write_text(limine_conf, encoding="utf-8")
            bios_boot = self.plan.bios_boot_partition
            if bios_boot is not None:
                self._run(["limine", "bios-install", disk, str(bios_boot.number)])
            else:
                self._run(["limine", "bios-install", disk])
        else:
            boot_ready = self._install_uefi(disk, esp.number, limine_conf)
        self._emit(7, "done" if boot_ready else "error", self.report.boot_warning or
                   f"Limine installed ({len(detected_entries)} other OS entry detected)")

        # Stage 8: Clean unmount & sync.
        self._emit(8, "running", "Syncing disks and unmounting target")
        self._run(["sync"])
        try:
            self._run(["umount", "-R", str(self.target_root)])
        except RuntimeError:
            self._run(["umount", "-Rl", str(self.target_root)], check=False)
        self._target_mounted = False
        if self.plan.luks_enabled:
            self._run(["cryptsetup", "close", "cryptroot"])
            self._luks_opened = False
        # Firmware repair must not enter the exception rollback path and
        # delete an already configured system on a shared disk.
        self.report.ok = boot_ready
        self._emit(8, "done" if boot_ready else "error",
                   self.report.boot_warning or "Kanso OS installation complete")
        return self.report
