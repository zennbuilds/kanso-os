"""Disk discovery, free-space dual-boot analysis, and partition planning."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import hashlib
import json
import math
from pathlib import Path
import subprocess
from typing import Any

EFI_GUID = "c12a7328-f81f-11d2-ba4b-00a0c93ec93b"
WINDOWS_DATA_GUID = "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7"
BIOS_BOOT_GUID = "21686148-6449-6e6f-744e-656564454649"  # GPT type EF02 (BIOS boot)
MIN_ESP_MIB = 260
DEFAULT_ESP_MIB = 1024
# Limine BIOS/GPT needs a stage-2 ("BIOS boot") partition of at least 32 KiB
# (upstream USAGE.md); 1 MiB keeps the usual 1 MiB alignment grid.
BIOS_BOOT_MIB = 1
MIN_ROOT_MIB = 20 * 1024  # 20 GiB minimum root filesystem
GPT_ALIGN_START_MIB = 1
# Full-disk installs need a fresh ESP + the minimum root, with 1 MiB start
# alignment plus 2 MiB tail reserve (backup GPT). Free-space installs reusing
# an ESP need only root.
MIN_FULL_DISK_MIB = GPT_ALIGN_START_MIB + DEFAULT_ESP_MIB + MIN_ROOT_MIB + 2
# Legacy-BIOS full-disk installs replace the ESP with a 1 MiB EF02 BIOS boot
# partition plus a same-size FAT32 /boot (kernel + initramfs + Limine).
MIN_BIOS_FULL_DISK_MIB = MIN_FULL_DISK_MIB + BIOS_BOOT_MIB
MIN_BIOS_FREE_SPACE_MIB = BIOS_BOOT_MIB + DEFAULT_ESP_MIB + MIN_ROOT_MIB
# MBR bootstrap code occupies bytes 0-439; bytes 440-445 hold the optional
# 32-bit disk signature and reserved bytes, which Windows/fdisk may populate
# even on GPT disks with no BIOS bootloader installed.
MBR_BOOT_CODE_BYTES = 440
BOOT_MEDIA_MOUNTPOINTS = frozenset({"/run/archiso/bootmnt", "/run/kanso-iso/bootmnt"})


@dataclass(frozen=True)
class ExistingPartition:
    path: str
    number: int
    start_mib: int
    end_mib: int
    size_mib: int
    fstype: str = ""
    parttype: str = ""
    label: str = ""
    os_hint: str = ""
    mountpoint: str = ""

    @property
    def is_esp(self) -> bool:
        return (
            self.parttype.lower() == EFI_GUID
            or (self.fstype.lower() in ("vfat", "fat32") and self.size_mib >= MIN_ESP_MIB and self.size_mib <= 4096)
        )

    @property
    def is_bios_boot(self) -> bool:
        return self.parttype.lower() == BIOS_BOOT_GUID


@dataclass(frozen=True)
class FreeRegion:
    start_mib: int
    end_mib: int

    @property
    def size_mib(self) -> int:
        return max(0, self.end_mib - self.start_mib)


@dataclass(frozen=True)
class DiskInfo:
    path: str
    model: str
    size_bytes: int
    transport: str = ""
    removable: bool = False
    partitions: tuple[ExistingPartition, ...] = ()
    free_regions: tuple[FreeRegion, ...] = ()
    is_boot_media: bool = False
    serial: str = ""
    # Partition-table flavour reported by parted ("gpt" | "msdos" | "" when
    # unknown, e.g. in-memory fixtures built before discovery was available).
    partition_table: str = ""
    # Whether the MBR bootstrap code area (bytes 0-439) contains anything.
    # True means installing a BIOS bootloader would overwrite an existing
    # bootloader's code; False means the area is empty; None means unknown
    # (device unreadable or fixture data only). GPT protective MBRs written
    # by UEFI installs normally read False here.
    mbr_boot_code_present: bool | None = None

    @property
    def mounted_partitions(self) -> tuple[ExistingPartition, ...]:
        return tuple(p for p in self.partitions if p.mountpoint)

    @property
    def size_mib(self) -> int:
        return self.size_bytes // (1024 * 1024)

    @property
    def size_gib(self) -> float:
        return self.size_bytes / (1024 ** 3)

    @property
    def existing_esp(self) -> ExistingPartition | None:
        for part in self.partitions:
            if part.is_esp and part.size_mib >= MIN_ESP_MIB:
                return part
        return None

    @property
    def any_esp(self) -> ExistingPartition | None:
        """Any EFI System Partition on the disk, regardless of size (e.g. 100 MiB Windows ESP)."""
        for part in self.partitions:
            if part.is_esp:
                return part
        return None

    @property
    def existing_bios_boot_partition(self) -> ExistingPartition | None:
        for part in self.partitions:
            if part.is_bios_boot:
                return part
        return None

    @property
    def largest_free_region(self) -> FreeRegion | None:
        if not self.free_regions:
            return None
        return max(self.free_regions, key=lambda r: r.size_mib)

    @property
    def detected_oses(self) -> list[str]:
        seen: list[str] = []
        for part in self.partitions:
            if part.os_hint and part.os_hint not in seen:
                seen.append(part.os_hint)
        return seen


@dataclass(frozen=True)
class PlannedPartition:
    role: str  # "esp" | "root" | "luks-root"
    path: str
    number: int
    start_mib: int
    end_mib: int
    filesystem: str  # "fat32" | "btrfs" | "luks2+btrfs"
    format_partition: bool
    mountpoint: str
    note: str = ""

    @property
    def size_mib(self) -> int:
        return max(0, self.end_mib - self.start_mib)


@dataclass(frozen=True)
class PartitionPlan:
    disk: DiskInfo
    mode: str  # "full_disk" | "free_space"
    luks_enabled: bool
    wipe_disk: bool
    # UEFI: the EFI System Partition. BIOS: the FAT32 /boot partition that
    # holds kernel, initramfs and Limine files (role "boot", never EF00).
    esp_partition: PlannedPartition
    root_partition: PlannedPartition
    preserved_partitions: tuple[ExistingPartition, ...] = ()
    warnings: tuple[str, ...] = ()
    firmware: str = "uefi"  # "uefi" | "bios" — firmware that launched the installer
    # BIOS/GPT only: the EF02 stage-2 partition Limine BIOS writes into.
    bios_boot_partition: PlannedPartition | None = None

    @property
    def boot_partition(self) -> PlannedPartition:
        """The partition mounted at /boot (ESP under UEFI, FAT32 under BIOS)."""
        return self.esp_partition

    @property
    def all_planned(self) -> tuple[PlannedPartition, ...]:
        if self.bios_boot_partition is not None:
            return (self.bios_boot_partition, self.esp_partition, self.root_partition)
        return (self.esp_partition, self.root_partition)

    def render_preview(self) -> str:
        firmware_label = "Legacy BIOS (Limine BIOS)" if self.firmware == "bios" else "UEFI (Limine EFI)"
        table_label = {"gpt": "GPT", "msdos": "MBR (msdos)"}.get(self.disk.partition_table, "unknown")
        lines: list[str] = [
            f"Target Drive : {self.disk.path} ({self.disk.model or 'Storage Drive'}, {self.disk.size_gib:.1f} GiB)",
            f"Firmware     : {firmware_label}",
            f"Partition tbl: {table_label}{' — replaced with GPT (full-disk erase)' if self.wipe_disk and self.disk.partition_table not in ('gpt',) else ''}",
            f"Install Mode : {'Full Disk (erases entire drive)' if self.mode == 'full_disk' else 'Free Space (Dual-Boot — preserves existing OS)'}",
            f"Encryption   : {'LUKS2 (Argon2id) + Btrfs zstd:15' if self.luks_enabled else 'Standard Btrfs zstd:15 (no LUKS2)'}",
            "",
            f"{'Partition':<16} {'Action':<10} {'Filesystem':<14} {'Size':>10}  {'Role / Note'}",
            "-" * 74,
        ]
        for part in self.preserved_partitions:
            hint = f"Preserved ({part.os_hint})" if part.os_hint else "Preserved"
            lines.append(
                f"{part.path:<16} {'KEEP':<10} {(part.fstype or 'raw'):<14} {format_mib(part.size_mib):>10}  {hint}"
            )
        if self.mode == "full_disk" and self.disk.partitions:
            lines.append(f"  Existing partitions on {self.disk.path} that Full Disk mode will erase:")
            for part in self.disk.partitions:
                hint = part.os_hint or part.fstype or "unknown contents"
                lines.append(
                    f"{part.path:<16} {'ERASE':<10} {(part.fstype or 'raw'):<14} {format_mib(part.size_mib):>10}  {hint}"
                )
        for planned in self.all_planned:
            if planned.role == "bios-boot":
                action = "CREATE"
            else:
                action = "FORMAT" if planned.format_partition else "REUSE"
            lines.append(
                f"{planned.path:<16} {action:<10} {planned.filesystem:<14} {format_mib(planned.size_mib):>10}  {planned.note or planned.mountpoint}"
            )
        if self.warnings:
            lines.append("")
            for warning in self.warnings:
                lines.append(f"  ! {warning}")
        return "\n".join(lines)


def format_mib(mib: int) -> str:
    if mib >= 1024:
        return f"{mib / 1024:.1f} GiB"
    return f"{mib} MiB"


def partition_path(disk_path: str, number: int) -> str:
    """Return Linux partition device path (handles nvme/mmcblk/loop 'p' suffix)."""
    if not disk_path:
        raise ValueError("Disk path must not be empty.")
    if number < 1:
        raise ValueError(f"Partition number must be positive, got {number!r}.")
    if disk_path[-1].isdigit():
        return f"{disk_path}p{number}"
    return f"{disk_path}{number}"


def parent_disk_path(partition: str, disk_paths: tuple[str, ...]) -> str | None:
    """Return the whole-disk device owning ``partition`` among ``disk_paths``."""
    for disk in disk_paths:
        if not disk or not partition.startswith(disk):
            continue
        suffix = partition[len(disk):]
        if disk[-1].isdigit():
            if len(suffix) >= 2 and suffix[0] == "p" and suffix[1:].isdigit() and int(suffix[1:]) >= 1:
                return disk
        elif suffix.isdigit() and int(suffix) >= 1:
            return disk
    return None


def boot_media_sources(mounts_text: str) -> set[str]:
    """Device sources mounted as the live boot media (archiso bootmnt / ISO9660)."""
    sources: set[str] = set()
    for line in mounts_text.splitlines():
        fields = line.split()
        if len(fields) < 3:
            continue
        source, mountpoint, fstype = fields[0], fields[1], fields[2]
        if mountpoint in BOOT_MEDIA_MOUNTPOINTS or fstype == "iso9660":
            sources.add(source)
    return sources


def disk_fingerprint(disk: DiskInfo) -> str:
    """Stable identity for the drive the user confirmed at disk-selection time.

    Covers path, model, size, transport/removable flags, and every existing
    partition's number/extent/type. A same-path drive swapped in later (USB
    replug, changed partitions after a partial install attempt) produces a
    different fingerprint when the identifying fields differ. Drives without
    serial numbers and otherwise identical metadata cannot be distinguished.
    """
    lines = [
        f"path={disk.path}",
        f"model={disk.model}",
        f"serial={disk.serial}",
        f"size_bytes={disk.size_bytes}",
        f"transport={disk.transport}",
        f"removable={disk.removable}",
        f"partition_table={disk.partition_table}",
        f"mbr_boot_code_present={disk.mbr_boot_code_present}",
    ]
    for part in sorted(disk.partitions, key=lambda p: (p.number, p.path)):
        lines.append(
            "|".join(
                str(value)
                for value in (
                    part.path,
                    part.number,
                    part.start_mib,
                    part.end_mib,
                    part.size_mib,
                    part.fstype,
                    part.parttype,
                    part.label,
                )
            )
        )
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def validate_disk_identity(disk: DiskInfo, expected_fingerprint: str) -> None:
    """Refuse a rediscovered drive that no longer matches the confirmed selection."""
    if not expected_fingerprint:
        return
    if disk_fingerprint(disk) != expected_fingerprint:
        raise ValueError(
            f"Target drive {disk.path} ({disk.model or 'Storage Drive'}) no longer matches the drive "
            "you confirmed earlier — it may have been replaced, replugged, or its partitions changed. "
            "Returning to disk selection so you can confirm the correct drive again."
        )


def validate_target_disk(disk: DiskInfo) -> None:
    """Refuse disks that are unsafe install targets, with a readable reason."""
    label = f"{disk.path} ({disk.model or 'Storage Drive'}, {format_mib(disk.size_mib)})"
    if disk.is_boot_media:
        raise ValueError(
            f"{label} is the live USB boot media. Installing onto it would erase the "
            "installer itself — choose a different internal drive."
        )
    mounted = disk.mounted_partitions
    if mounted:
        details = ", ".join(f"{p.path} mounted at {p.mountpoint}" for p in mounted)
        raise ValueError(
            f"{label} is busy ({details}). Unmount its partitions in a rescue shell, "
            "then choose the drive again."
        )
    if disk.size_mib < MIN_ROOT_MIB:
        raise ValueError(
            f"{label} is too small: Kanso OS needs at least {format_mib(MIN_ROOT_MIB)} "
            "for the Btrfs root filesystem (plus a boot partition in Full Disk mode)."
        )


def infer_os_hint(fstype: str, parttype: str, label: str) -> str:
    fs = fstype.lower()
    pt = parttype.lower()
    lbl = label.lower()
    if pt == EFI_GUID:
        return "EFI System Partition"
    if fs == "ntfs" or "windows" in lbl:
        return "Windows"
    if fs == "btrfs" and "kanso" in lbl:
        return "Kanso OS"
    if fs in ("ext4", "btrfs", "xfs", "f2fs"):
        return f"Linux ({fs})"
    if fs == "crypto_luks":
        return "Encrypted Linux (LUKS)"
    if fs == "apfs":
        return "macOS"
    return ""


def parse_partition_table(parted_output: str) -> str:
    """Return ``"gpt"``/``"msdos"`` from a parted machine-mode disk header line.

    The header is ``/dev/sda:<size>:<model>:<sector>:<sector>:<label>:...``
    where the label field is the partition-table type. Unknown/blank devices
    report ``""`` so callers can distinguish "known MBR" from "not measured".
    """
    for raw_line in parted_output.splitlines():
        line = raw_line.strip().rstrip(";")
        if not line.startswith("/dev/"):
            continue
        fields = line.split(":")
        if len(fields) > 5 and fields[5].lower() in ("gpt", "msdos"):
            return fields[5].lower()
        return ""
    return ""


def mbr_boot_code_present(device_path: str) -> bool | None:
    """True when the MBR bootstrap-code area (bytes 0-439) is non-empty.

    Installing Limine BIOS overwrites this area, so BIOS dual-boot planning
    refuses a disk whose code area is occupied (an existing bootloader).
    Bytes 440-445 (optional MBR disk signature + reserved bytes) are excluded
    so GPT disks initialized with a disk signature do not false-positive.
    Returns None when the device cannot be read or returns fewer than 440
    bytes (caller must treat unknown as unsafe for BIOS dual-boot).
    """
    try:
        with open(device_path, "rb") as handle:
            code = handle.read(MBR_BOOT_CODE_BYTES)
    except OSError:
        return None
    if len(code) < MBR_BOOT_CODE_BYTES:
        return None
    return any(code)


def parse_parted_free_mib(parted_output: str) -> tuple[list[ExistingPartition], list[FreeRegion]]:
    """Parse `parted -s -m <disk> unit MiB print free` output cleanly."""
    partitions: list[ExistingPartition] = []
    free_regions: list[FreeRegion] = []
    disk_path = ""

    for raw_line in parted_output.splitlines():
        line = raw_line.strip().rstrip(";")
        if not line or line == "BYT":
            continue
        fields = line.split(":")
        if fields[0].startswith("/dev/"):
            disk_path = fields[0]
            continue
        if len(fields) < 5:
            continue
        slot, start_s, end_s, size_s, fstype = fields[0], fields[1], fields[2], fields[3], fields[4]
        try:
            raw_start = float(start_s.removesuffix("MiB"))
            raw_end = float(end_s.removesuffix("MiB"))
            raw_size = float(size_s.removesuffix("MiB"))
        except ValueError:
            continue

        if fstype == "free":
            start_mib = math.ceil(raw_start)
            end_mib = math.floor(raw_end)
            size_mib = end_mib - start_mib
            if size_mib >= 16:
                free_regions.append(FreeRegion(start_mib=start_mib, end_mib=end_mib))
        else:
            # Conservative bounds for overlap checks: floor the start and
            # ceil the end so a fractional-MiB partition tail can never be
            # mistaken for free space by a stale integer-MiB region.
            start_mib = math.floor(raw_start)
            end_mib = math.ceil(raw_end)
            size_mib = int(raw_size)
            try:
                num = int(slot)
            except ValueError:
                continue
            label = fields[5] if len(fields) > 5 else ""
            flags = fields[6] if len(fields) > 6 else ""
            lowered_flags = flags.lower()
            if "bios_grub" in lowered_flags:
                parttype = BIOS_BOOT_GUID
            elif "esp" in lowered_flags:
                parttype = EFI_GUID
            else:
                parttype = ""
            path = partition_path(disk_path, num) if disk_path else f"part{num}"
            partitions.append(
                ExistingPartition(
                    path=path,
                    number=num,
                    start_mib=start_mib,
                    end_mib=end_mib,
                    size_mib=size_mib,
                    fstype=fstype,
                    parttype=parttype,
                    label=label,
                    os_hint=infer_os_hint(fstype, parttype, label),
                )
            )
    return partitions, free_regions


def parse_lsblk_disks(
    lsblk_json: str,
    parted_outputs: dict[str, str] | None = None,
) -> list[DiskInfo]:
    """Build DiskInfo objects from `lsblk -J -b -o NAME,PATH,TYPE,SIZE,MODEL,SERIAL,TRAN,RM,FSTYPE,PARTTYPE,LABEL`."""
    payload: dict[str, Any] = json.loads(lsblk_json)
    parted_outputs = parted_outputs or {}
    disks: list[DiskInfo] = []

    for dev in payload.get("blockdevices", []):
        if dev.get("type") != "disk":
            continue
        path = str(dev.get("path") or f"/dev/{dev.get('name', '')}")
        if path.startswith("/dev/loop") or path.startswith("/dev/zram") or path.startswith("/dev/sr"):
            continue
        size_bytes = int(dev.get("size") or 0)
        if size_bytes < MIN_ROOT_MIB * 1024 * 1024:
            continue

        parted_parts: list[ExistingPartition] = []
        free_regions: list[FreeRegion] = []
        if path in parted_outputs:
            parted_parts, free_regions = parse_parted_free_mib(parted_outputs[path])

        parted_by_path = {p.path: p for p in parted_parts}
        disk_fstype = str(dev.get("fstype") or "").lower()
        disk_mps_raw = dev.get("mountpoints") or dev.get("mountpoint") or ""
        disk_mps = (
            [str(m) for m in disk_mps_raw if m]
            if isinstance(disk_mps_raw, list)
            else ([str(disk_mps_raw)] if disk_mps_raw else [])
        )
        is_boot_media = disk_fstype == "iso9660" or any(mp in BOOT_MEDIA_MOUNTPOINTS for mp in disk_mps)
        existing: list[ExistingPartition] = []
        for idx, child in enumerate(dev.get("children") or [], start=1):
            cpath = str(child.get("path") or f"/dev/{child.get('name', '')}")
            csize_mib = int(child.get("size") or 0) // (1024 * 1024)
            cfstype = str(child.get("fstype") or "")
            cparttype = str(child.get("parttype") or "")
            clabel = str(child.get("label") or "")
            mountpoints = child.get("mountpoints") or child.get("mountpoint") or ""
            if isinstance(mountpoints, list):
                child_mps = [str(m) for m in mountpoints if m]
                mountpoint = child_mps[0] if child_mps else ""
            else:
                mountpoint = str(mountpoints)
                child_mps = [mountpoint] if mountpoint else []
            if cfstype.lower() == "iso9660" or any(mp in BOOT_MEDIA_MOUNTPOINTS for mp in child_mps):
                is_boot_media = True
            matched = parted_by_path.get(cpath)
            existing.append(
                ExistingPartition(
                    path=cpath,
                    number=matched.number if matched else idx,
                    start_mib=matched.start_mib if matched else 0,
                    end_mib=matched.end_mib if matched else csize_mib,
                    size_mib=matched.size_mib if matched else csize_mib,
                    fstype=cfstype or (matched.fstype if matched else ""),
                    parttype=cparttype or (matched.parttype if matched else ""),
                    label=clabel or (matched.label if matched else ""),
                    os_hint=infer_os_hint(
                        cfstype or (matched.fstype if matched else ""),
                        cparttype or (matched.parttype if matched else ""),
                        clabel or (matched.label if matched else ""),
                    ),
                    mountpoint=mountpoint,
                )
            )
        # A partial lsblk tree must not hide a partition that parted sees.
        known_paths = {part.path for part in existing}
        existing.extend(part for part in parted_parts if part.path not in known_paths)

        disks.append(
            DiskInfo(
                path=path,
                model=str(dev.get("model") or "").strip(),
                size_bytes=size_bytes,
                transport=str(dev.get("tran") or "").strip(),
                removable=bool(dev.get("rm", False)),
                partitions=tuple(existing),
                free_regions=tuple(free_regions),
                is_boot_media=is_boot_media,
                serial=str(dev.get("serial") or "").strip(),
                partition_table=parse_partition_table(parted_outputs[path]) if path in parted_outputs else "",
            )
        )
    return disks


def discover_disks() -> list[DiskInfo]:
    """Query live Linux block devices and free space using lsblk + parted."""
    columns = "NAME,PATH,TYPE,SIZE,MODEL,SERIAL,TRAN,RM,FSTYPE,PARTTYPE,LABEL,MOUNTPOINTS"
    lsblk = subprocess.run(
        ["lsblk", "-J", "-b", "-o", columns],
        capture_output=True,
        text=True,
        check=False,
    )
    if lsblk.returncode != 0:  # Older util-linux without MOUNTPOINTS.
        lsblk = subprocess.run(
            [
                "lsblk",
                "-J",
                "-b",
                "-o",
                "NAME,PATH,TYPE,SIZE,MODEL,SERIAL,TRAN,RM,FSTYPE,PARTTYPE,LABEL,MOUNTPOINT",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
    preliminary = parse_lsblk_disks(lsblk.stdout)
    parted_map: dict[str, str] = {}
    for disk in preliminary:
        proc = subprocess.run(
            ["parted", "-s", "-m", disk.path, "unit", "MiB", "print", "free"],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout:
            parted_map[disk.path] = proc.stdout
    disks = parse_lsblk_disks(lsblk.stdout, parted_map)
    disks = [
        replace(disk, mbr_boot_code_present=mbr_boot_code_present(disk.path)) for disk in disks
    ]
    try:
        mounts_text = Path("/proc/mounts").read_text(encoding="utf-8", errors="ignore")
    except OSError:
        mounts_text = ""
    boot_sources = boot_media_sources(mounts_text)
    if not boot_sources:
        return disks
    disk_paths = tuple(d.path for d in disks)
    boot_disks: set[str] = set()
    for source in boot_sources:
        candidates = [source]
        if source.startswith("/dev/"):
            try:
                resolved = str(Path(source).resolve())
                if resolved != source:
                    candidates.append(resolved)
            except OSError:
                pass
        for candidate in candidates:
            owner = parent_disk_path(candidate, disk_paths)
            if owner is not None:
                boot_disks.add(owner)
            elif candidate in disk_paths:
                boot_disks.add(candidate)
    return [
        replace(disk, is_boot_media=True) if disk.path in boot_disks else disk
        for disk in disks
    ]


def build_partition_plan(
    disk: DiskInfo,
    *,
    mode: str,
    luks_enabled: bool = False,
    free_region: FreeRegion | None = None,
    reuse_esp_path: str | None = None,
    firmware: str = "uefi",
) -> PartitionPlan:
    """Compute a safe, validated PartitionPlan for Full Disk or Free-Space Dual-Boot.

    ``firmware`` is the firmware that launched the live installer
    (``detect_firmware``). Unsupported firmware/layout/table combinations
    raise ValueError *before* any write is planned, with an actionable
    explanation; the planner never silently converts a partition table or
    overwrites an existing bootloader.
    """
    if mode not in ("full_disk", "free_space"):
        raise ValueError(f"Unsupported disk mode: {mode!r}")
    if firmware not in ("uefi", "bios"):
        raise ValueError(f"Unsupported firmware: {firmware!r}. Expected 'uefi' or 'bios'.")
    validate_target_disk(disk)

    root_fs = "luks2+btrfs" if luks_enabled else "btrfs"
    root_role = "luks-root" if luks_enabled else "root"
    warnings: list[str] = []

    if mode == "full_disk":
        usable_end = disk.size_mib - 2
        if firmware == "bios":
            if disk.size_mib < MIN_BIOS_FULL_DISK_MIB:
                raise ValueError(
                    f"Disk {disk.path} ({disk.model or 'Storage Drive'}, {format_mib(disk.size_mib)}) "
                    f"is too small for a BIOS Full Disk install: at least {format_mib(MIN_BIOS_FULL_DISK_MIB)} is "
                    f"required ({format_mib(BIOS_BOOT_MIB)} BIOS boot + {format_mib(DEFAULT_ESP_MIB)} FAT32 /boot "
                    f"+ {format_mib(MIN_ROOT_MIB)} Btrfs root with room for snapshots). "
                    "Choose a larger drive."
                )
            bios_boot_end = GPT_ALIGN_START_MIB + BIOS_BOOT_MIB
            bios_boot = PlannedPartition(
                role="bios-boot",
                path=partition_path(disk.path, 1),
                number=1,
                start_mib=GPT_ALIGN_START_MIB,
                end_mib=bios_boot_end,
                filesystem="none",
                format_partition=False,
                mountpoint="",
                note="BIOS boot partition (EF02, Limine stage 2)",
            )
            boot_end = bios_boot_end + DEFAULT_ESP_MIB
            esp = PlannedPartition(
                role="boot",
                path=partition_path(disk.path, 2),
                number=2,
                start_mib=bios_boot_end,
                end_mib=boot_end,
                filesystem="fat32",
                format_partition=True,
                mountpoint="/boot",
                note="FAT32 /boot (kernel, initramfs, Limine BIOS files)",
            )
            root = PlannedPartition(
                role=root_role,
                path=partition_path(disk.path, 3),
                number=3,
                start_mib=boot_end,
                end_mib=usable_end,
                filesystem=root_fs,
                format_partition=True,
                mountpoint="/",
                note="Kanso OS Btrfs (@, @home, @snapshots, @factory)",
            )
        else:
            if disk.size_mib < MIN_FULL_DISK_MIB:  # noqa: B007 - usable_end used below
                raise ValueError(
                    f"Disk {disk.path} ({disk.model or 'Storage Drive'}, {format_mib(disk.size_mib)}) "
                    f"is too small for a Full Disk install: at least {format_mib(MIN_FULL_DISK_MIB)} is "
                    f"required ({format_mib(DEFAULT_ESP_MIB)} EFI + {format_mib(MIN_ROOT_MIB)} Btrfs root "
                    "with room for snapshots). Choose a larger drive or use Free Space mode on a bigger disk."
                )
            bios_boot = None
            esp_end = GPT_ALIGN_START_MIB + DEFAULT_ESP_MIB
            esp = PlannedPartition(
                role="esp",
                path=partition_path(disk.path, 1),
                number=1,
                start_mib=GPT_ALIGN_START_MIB,
                end_mib=esp_end,
                filesystem="fat32",
                format_partition=True,
                mountpoint="/boot",
                note="EFI System Partition (Limine + kernels)",
            )
            root = PlannedPartition(
                role=root_role,
                path=partition_path(disk.path, 2),
                number=2,
                start_mib=esp_end,
                end_mib=usable_end,
                filesystem=root_fs,
                format_partition=True,
                mountpoint="/",
                note="Kanso OS Btrfs (@, @home, @snapshots, @factory)",
            )
        if disk.detected_oses:
            warnings.append(
                f"Full Disk mode will erase existing OS data on {disk.path}: {', '.join(disk.detected_oses)}."
            )
        if disk.partition_table == "msdos":
            warnings.append(
                f"Full Disk mode replaces the MBR (msdos) partition table on {disk.path} with GPT."
            )
        if luks_enabled:
            warnings.append(
                "LUKS2 unlock runs before Bluetooth starts: ensure a built-in, wired, or 2.4GHz USB keyboard is available."
            )
        return PartitionPlan(
            disk=disk,
            mode="full_disk",
            luks_enabled=luks_enabled,
            wipe_disk=True,
            esp_partition=esp,
            root_partition=root,
            preserved_partitions=(),
            warnings=tuple(warnings),
            firmware=firmware,
            bios_boot_partition=bios_boot,
        )

    # Free Space (Dual-Boot) mode — strictly non-destructive to all existing partitions.
    region = free_region or disk.largest_free_region
    if region is None:
        raise ValueError(
            f"No unallocated free space detected on {disk.path}. Shrink an existing partition first or use Full Disk mode."
        )

    # The selected region must lie inside this drive and start at/after the
    # first usable GPT sector. A region persisted from a larger drive that
    # formerly occupied this path must never be reused blindly.
    if (
        region.start_mib < GPT_ALIGN_START_MIB
        or region.end_mib > disk.size_mib
        or region.end_mib <= region.start_mib
    ):
        raise ValueError(
            f"Selected free region [{region.start_mib}, {region.end_mib}] MiB is outside drive "
            f"{disk.path} ({format_mib(disk.size_mib)}). The earlier selection is stale — choose the drive again."
        )
    # Partitions discovered without parted data carry placeholder offsets
    # (start 0); overlap arithmetic on them would be fiction. Refuse
    # dual-boot planning until exact boundaries can be determined.
    unknown = [p.path for p in disk.partitions if p.start_mib < GPT_ALIGN_START_MIB or p.end_mib <= p.start_mib]
    if unknown:
        raise ValueError(
            f"Could not determine exact partition boundaries for {', '.join(unknown)} on {disk.path}. "
            "Free-Space mode needs boundaries from parted; restart the installer to rescan the drive."
        )

    # Reject any overlap with existing partitions as an explicit safety guard.
    for existing in disk.partitions:
        if existing.end_mib > region.start_mib and existing.start_mib < region.end_mib:
            raise ValueError(
                f"Selected free region [{region.start_mib}, {region.end_mib}] MiB overlaps existing partition {existing.path}."
            )

    # --- Firmware / partition-table gates (before any write is planned) ---
    if firmware == "bios":
        if disk.partition_table != "gpt":
            table_desc = "MBR (msdos)" if disk.partition_table == "msdos" else "an unknown partition table"
            raise ValueError(
                f"BIOS Free Space (dual-boot) install requires a GPT disk, but {disk.path} uses {table_desc}. "
                "Installing Limine BIOS into a shared MBR would overwrite the existing bootloader, and "
                "converting MBR to GPT would destroy existing partitions, so this combination is refused "
                "before any writes. Use Full Disk BIOS mode (erases the drive and creates GPT), or boot "
                "the installer via UEFI for a UEFI dual-boot install."
            )
        if reuse_esp_path:
            raise ValueError(
                "BIOS mode never reuses an EFI System Partition as /boot. "
                "Clear the shared EFI partition choice, or boot the installer via UEFI."
            )
        if disk.existing_bios_boot_partition is not None:
            raise ValueError(
                f"{disk.path} already has a BIOS boot partition "
                f"({disk.existing_bios_boot_partition.path}, EF02) belonging to an existing BIOS "
                "bootloader setup. Refusing to overwrite it. Use Full Disk BIOS mode (erases the "
                "drive), or boot via UEFI if this drive is also UEFI-bootable."
            )
        if disk.any_esp is not None:
            raise ValueError(
                f"{disk.path} has an EFI System Partition ({disk.any_esp.path}), which means its "
                "existing OS was installed for UEFI. Legacy-BIOS Limine cannot start UEFI boot entries, "
                "so a BIOS dual-boot install here would leave the existing OS unbootable from the BIOS "
                "menu. Boot the installer via UEFI to dual-boot safely, or choose Full Disk BIOS mode "
                "(erases the drive)."
            )
        if disk.mbr_boot_code_present is True:
            raise ValueError(
                f"{disk.path} already has MBR boot code from an existing bootloader. Installing Limine "
                "BIOS would overwrite that bootloader, so this BIOS dual-boot combination is refused "
                "before any writes. Choose Full Disk BIOS mode to erase the drive and replace it "
                "cleanly, or boot via UEFI for a dual-boot install that shares the ESP without "
                "touching MBR boot code."
            )
        if disk.mbr_boot_code_present is None:
            raise ValueError(
                f"Could not verify that the MBR boot-code area of {disk.path} is empty. BIOS dual-boot "
                "installs Limine into that area, so the installer refuses to guess: rescan the drive "
                "(restart the installer), or choose Full Disk BIOS mode / a UEFI boot."
            )
        if region.size_mib < MIN_BIOS_FREE_SPACE_MIB:
            raise ValueError(
                f"Selected free space ({format_mib(region.size_mib)}) is too small for a BIOS dual-boot "
                f"install: at least {format_mib(MIN_BIOS_FREE_SPACE_MIB)} is required "
                f"({format_mib(BIOS_BOOT_MIB)} BIOS boot + {format_mib(DEFAULT_ESP_MIB)} FAT32 /boot "
                f"+ {format_mib(MIN_ROOT_MIB)} Btrfs root)."
            )
        next_num = max((p.number for p in disk.partitions), default=0) + 1
        bios_boot_end = region.start_mib + BIOS_BOOT_MIB
        boot_end = bios_boot_end + DEFAULT_ESP_MIB
        bios_boot = PlannedPartition(
            role="bios-boot",
            path=partition_path(disk.path, next_num),
            number=next_num,
            start_mib=region.start_mib,
            end_mib=bios_boot_end,
            filesystem="none",
            format_partition=False,
            mountpoint="",
            note="BIOS boot partition (EF02, Limine stage 2)",
        )
        boot = PlannedPartition(
            role="boot",
            path=partition_path(disk.path, next_num + 1),
            number=next_num + 1,
            start_mib=bios_boot_end,
            end_mib=boot_end,
            filesystem="fat32",
            format_partition=True,
            mountpoint="/boot",
            note="FAT32 /boot (kernel, initramfs, Limine BIOS files) in free space",
        )
        root = PlannedPartition(
            role=root_role,
            path=partition_path(disk.path, next_num + 2),
            number=next_num + 2,
            start_mib=boot_end,
            end_mib=region.end_mib,
            filesystem=root_fs,
            format_partition=True,
            mountpoint="/",
            note="Kanso OS Btrfs in unallocated space (dual-boot safe)",
        )
        if luks_enabled:
            warnings.append(
                "LUKS2 unlock runs before Bluetooth starts: ensure a built-in, wired, or 2.4GHz USB keyboard is available."
            )
        warnings.append(
            "BIOS (GPT) dual-boot: Limine BIOS is written to the protective MBR and the new EF02 "
            "partition above; all existing partitions are preserved untouched. Existing UEFI boot "
            "entries cannot be started from BIOS Limine."
        )
        return PartitionPlan(
            disk=disk,
            mode="free_space",
            luks_enabled=luks_enabled,
            wipe_disk=False,
            esp_partition=boot,
            root_partition=root,
            preserved_partitions=tuple(disk.partitions),
            warnings=tuple(warnings),
            firmware="bios",
            bios_boot_partition=bios_boot,
        )

    if disk.partition_table == "msdos":
        raise ValueError(
            f"UEFI Free Space (dual-boot) install requires a GPT disk, but {disk.path} uses an MBR "
            "(msdos) partition table. Converting MBR to GPT would destroy the existing partition "
            "layout, so this combination is refused before any writes. Use Full Disk mode (erases "
            "the drive and creates GPT with an EFI System Partition), or boot via legacy BIOS for a "
            "BIOS-mode install plan."
        )

    existing_esp: ExistingPartition | None = None
    if reuse_esp_path:
        for part in disk.partitions:
            if part.path == reuse_esp_path:
                existing_esp = part
                break
        if existing_esp is None:
            raise ValueError(f"Requested EFI System Partition {reuse_esp_path} not found on {disk.path}.")
        if not existing_esp.is_esp:
            raise ValueError(
                f"Requested EFI System Partition {reuse_esp_path} on {disk.path} does not look like an "
                "EFI System Partition (FAT32, 260 MiB–4 GiB). Refusing to reuse it as /boot."
            )
        if existing_esp.size_mib < MIN_ESP_MIB:
            raise ValueError(
                f"Requested EFI System Partition {reuse_esp_path} on {disk.path} is only "
                f"{format_mib(existing_esp.size_mib)}; reusing it as /boot needs at least "
                f"{format_mib(MIN_ESP_MIB)} for the kernel, initramfs images and Limine. "
                "Refusing before any writes — choose a larger ESP."
            )
    else:
        existing_esp = disk.existing_esp

    next_part_num = max((p.number for p in disk.partitions), default=0) + 1
    preserved = list(disk.partitions)

    if existing_esp is not None:
        if region.size_mib < MIN_ROOT_MIB:
            raise ValueError(
                f"Selected free space ({format_mib(region.size_mib)}) is smaller than the 20 GiB minimum."
            )
        # Reusing existing shared EFI partition — NEVER format it!
        esp = PlannedPartition(
            role="esp",
            path=existing_esp.path,
            number=existing_esp.number,
            start_mib=existing_esp.start_mib,
            end_mib=existing_esp.end_mib,
            filesystem=existing_esp.fstype or "fat32",
            format_partition=False,
            mountpoint="/boot",
            note="Shared EFI System Partition (preserved; Limine installed alongside Windows/OS)",
        )
        preserved = [p for p in preserved if p.path != existing_esp.path]
        root = PlannedPartition(
            role=root_role,
            path=partition_path(disk.path, next_part_num),
            number=next_part_num,
            start_mib=region.start_mib,
            end_mib=region.end_mib,
            filesystem=root_fs,
            format_partition=True,
            mountpoint="/",
            note="Kanso OS Btrfs in unallocated space (dual-boot safe)",
        )
    else:
        required_total = DEFAULT_ESP_MIB + MIN_ROOT_MIB
        if region.size_mib < required_total:
            raise ValueError(
                f"No existing EFI partition found; free space ({format_mib(region.size_mib)}) must be at least 21 GiB to create EFI + Kanso root."
            )
        esp_end = region.start_mib + DEFAULT_ESP_MIB
        esp = PlannedPartition(
            role="esp",
            path=partition_path(disk.path, next_part_num),
            number=next_part_num,
            start_mib=region.start_mib,
            end_mib=esp_end,
            filesystem="fat32",
            format_partition=True,
            mountpoint="/boot",
            note="New EFI System Partition inside free space",
        )
        root = PlannedPartition(
            role=root_role,
            path=partition_path(disk.path, next_part_num + 1),
            number=next_part_num + 1,
            start_mib=esp_end,
            end_mib=region.end_mib,
            filesystem=root_fs,
            format_partition=True,
            mountpoint="/",
            note="Kanso OS Btrfs in unallocated space (dual-boot safe)",
        )

    if luks_enabled:
        warnings.append(
            "LUKS2 unlock runs before Bluetooth starts: ensure a built-in, wired, or 2.4GHz USB keyboard is available."
        )

    return PartitionPlan(
        disk=disk,
        mode="free_space",
        luks_enabled=luks_enabled,
        wipe_disk=False,
        esp_partition=esp,
        root_partition=root,
        preserved_partitions=tuple(preserved),
        warnings=tuple(warnings),
        firmware=firmware,
    )
