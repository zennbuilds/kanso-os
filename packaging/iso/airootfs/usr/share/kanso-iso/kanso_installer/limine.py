"""Limine bootloader configuration, Btrfs snapshot menus, and dual-boot detection."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import subprocess

# Stage-2 file Limine BIOS loads from the boot partition. Limine >= 9 ships
# ``limine-bios.sys`` (Arch ``limine`` 12.11.3-1); older releases shipped
# ``limine-bios.bin``. ``limine bios-install`` needs this file plus
# ``limine.conf`` present on a boot partition (upstream USAGE.md).
LIMINE_BIOS_STAGE_CANDIDATES = ("limine-bios.sys", "limine-bios.bin")
LIMINE_EFI_BINARY = "BOOTX64.EFI"
DEFAULT_LIMINE_SHARE_DIR = Path("/usr/share/limine")


def find_limine_bios_stage_file(share_dir: Path = DEFAULT_LIMINE_SHARE_DIR) -> Path | None:
    """Return the Limine BIOS stage-2 file shipped in ``share_dir``, if any."""
    for name in LIMINE_BIOS_STAGE_CANDIDATES:
        candidate = share_dir / name
        if candidate.is_file():
            return candidate
    return None


def require_bootloader_assets(firmware: str, share_dir: Path = DEFAULT_LIMINE_SHARE_DIR) -> Path:
    """Verify the offline Limine assets for ``firmware`` exist in ``share_dir``.

    Raises RuntimeError with a rebuild-ISO remedy when they do not. Used
    before any disk writes so a media build without the BIOS stage file
    fails fast instead of producing an unbootable BIOS install.
    """
    if firmware == "bios":
        stage = find_limine_bios_stage_file(share_dir)
        if stage is None:
            raise RuntimeError(
                "Offline media is missing the Limine BIOS stage file "
                f"({share_dir}/limine-bios.sys). Rebuild the ISO (the 'limine' package "
                "in packaging/iso/packages.x86_64 and the root image), then retry."
            )
        return stage
    if firmware == "uefi":
        efi_binary = share_dir / LIMINE_EFI_BINARY
        if not efi_binary.is_file():
            raise RuntimeError(
                "Offline media is missing the Limine UEFI binary "
                f"({efi_binary}). Rebuild the ISO (the 'limine' package "
                "in packaging/iso/packages.x86_64 and the root image), then retry."
            )
        return efi_binary
    raise ValueError(f"Unsupported firmware: {firmware!r}. Expected 'uefi' or 'bios'.")


@dataclass(frozen=True)
class DetectedBootEntry:
    title: str
    efi_path: str
    protocol: str = "efi"


def parse_limine_scan_output(scan_output: str) -> list[DetectedBootEntry]:
    """Parse `limine-scan` output (or EFI discovery output) for Windows / other OSes."""
    entries: list[DetectedBootEntry] = []
    seen_paths: set[str] = set()

    for raw in scan_output.splitlines():
        line = raw.strip()
        if not line:
            continue
        # Match Windows Boot Manager paths in any case/separator format.
        win_match = re.search(r"([/\\]?EFI[/\\]Microsoft[/\\]Boot[/\\]bootmgfw\.efi)", line, re.IGNORECASE)
        if win_match:
            efi_rel = "/" + win_match.group(1).replace("\\", "/").lstrip("/")
            if efi_rel.lower() not in seen_paths:
                seen_paths.add(efi_rel.lower())
                entries.append(DetectedBootEntry(title="Windows Boot Manager", efi_path=efi_rel))
            continue

        # Generic limine-scan `path: boot():/EFI/...` lines for other OSes (skip Limine/Kanso itself).
        efi_match = re.search(r"(/EFI/[A-Za-z0-9._/-]+\.efi)", line, re.IGNORECASE)
        if efi_match:
            efi_rel = efi_match.group(1)
            lower = efi_rel.lower()
            if any(skip in lower for skip in ("limine", "kanso", "bootx64.efi")):
                continue
            if lower not in seen_paths:
                seen_paths.add(lower)
                vendor = efi_rel.split("/")[2] if len(efi_rel.split("/")) > 2 else "Other OS"
                entries.append(DetectedBootEntry(title=f"{vendor} (EFI)", efi_path=efi_rel))
    return entries


def detect_efi_boot_entries(esp_mount: Path, *, run_limine_scan: bool = True) -> list[DetectedBootEntry]:
    """Auto-detect Windows and other EFI bootloaders via limine-scan + ESP inspection."""
    detected: list[DetectedBootEntry] = []
    seen: set[str] = set()

    if run_limine_scan:
        try:
            proc = subprocess.run(
                ["limine-scan"],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout:
                for entry in parse_limine_scan_output(proc.stdout):
                    if entry.efi_path.lower() not in seen:
                        seen.add(entry.efi_path.lower())
                        detected.append(entry)
        except FileNotFoundError:
            pass

    win_efi = esp_mount / "EFI" / "Microsoft" / "Boot" / "bootmgfw.efi"
    if win_efi.is_file():
        key = "/efi/microsoft/boot/bootmgfw.efi"
        if key not in seen:
            seen.add(key)
            detected.append(
                DetectedBootEntry(
                    title="Windows Boot Manager",
                    efi_path="/EFI/Microsoft/Boot/bootmgfw.efi",
                )
            )
    return detected


def build_kernel_cmdline(
    *,
    root_uuid: str,
    subvol: str = "@",
    luks_uuid: str | None = None,
    readonly: bool = False,
    extra_params: tuple[str, ...] = (),
) -> str:
    tokens: list[str] = []
    if luks_uuid:
        tokens.append(f"rd.luks.name={luks_uuid}=cryptroot")
        tokens.append("root=/dev/mapper/cryptroot")
    else:
        tokens.append(f"root=UUID={root_uuid}")
    tokens.append(f"rootflags=subvol={subvol}")
    tokens.append("ro" if readonly else "rw")
    tokens.extend(["quiet", "splash", "loglevel=3", "rd.udev.log_level=3"])
    tokens.extend(extra_params)
    return " ".join(tokens)


def generate_limine_conf(
    *,
    root_uuid: str,
    luks_uuid: str | None = None,
    ucode_image: str | None = None,
    detected_entries: list[DetectedBootEntry] | None = None,
    snapshots: list[str] | None = None,
    include_fallback_uki: bool | None = None,
    timeout: int = 4,
    firmware: str = "uefi",
) -> str:
    """Generate a Sea Glass-styled limine.conf with dual-boot & Btrfs snapshot entries.

    BIOS note (upstream Limine): EFI chainload entries and the EFI fallback
    UKI cannot run under legacy BIOS, so a BIOS configuration contains only
    ``linux`` protocol entries (Kanso + Btrfs snapshots). Callers may pass
    detected entries anyway; they are filtered out for BIOS.
    """
    if firmware not in ("uefi", "bios"):
        raise ValueError(f"Unsupported firmware: {firmware!r}. Expected 'uefi' or 'bios'.")
    if firmware == "bios":
        detected_entries = [e for e in (detected_entries or []) if e.protocol != "efi"]
        effective_uki = False
    else:
        detected_entries = detected_entries or []
        effective_uki = True if include_fallback_uki is None else include_fallback_uki
    snapshots = snapshots or []

    primary_cmdline = build_kernel_cmdline(root_uuid=root_uuid, subvol="@", luks_uuid=luks_uuid)
    factory_cmdline = build_kernel_cmdline(
        root_uuid=root_uuid,
        subvol="@factory",
        luks_uuid=luks_uuid,
        readonly=True,
    )

    firmware_note = (
        "# Boot firmware: BIOS (Limine BIOS, linux protocol entries only)"
        if firmware == "bios"
        else "# Boot firmware: UEFI (Limine EFI)"
    )
    lines: list[str] = [
        "# Kanso OS Limine Bootloader Configuration",
        firmware_note,
        f"timeout: {timeout}",
        "default_entry: 1",
        "quiet: no",
        "interface_branding: Kanso OS",
        "interface_branding_colour: 6",
        "term_background: 080b10",
        "term_foreground: e6f4f8",
        "term_palette: 000000;f56275;4cd98b;f5b962;62a8f5;b888f5;62d6f5;e6f4f8",
        "term_palette_bright: 30404e;ff8294;74e8a8;ffd082;88c4ff;d2acff;9ce6f8;ffffff",
        "term_background_bright: 111822",
        "term_foreground_bright: 62d6f5",
        "",
        "/Kanso OS",
        "    protocol: linux",
        "    path: boot():/vmlinuz-linux",
        f"    cmdline: {primary_cmdline}",
    ]
    if ucode_image:
        lines.append(f"    module_path: boot():/{ucode_image.lstrip('/')}")
    lines.append("    module_path: boot():/initramfs-linux.img")

    if effective_uki:
        lines.extend(
            [
                "",
                "/Kanso OS (Fallback UKI)",
                "    protocol: efi",
                "    path: boot():/kanso-fallback.efi",
            ]
        )

    for entry in detected_entries:
        lines.extend(
            [
                "",
                f"/{entry.title}",
                f"    protocol: {entry.protocol}",
                f"    path: boot():{entry.efi_path}",
            ]
        )

    lines.extend(
        [
            "",
            "# --- KANSO-SNAPSHOTS-START ---",
            "/+Kanso OS Snapshots",
            "    //Factory Baseline (@factory)",
            "    protocol: linux",
            "    path: boot():/vmlinuz-linux",
            f"    cmdline: {factory_cmdline}",
        ]
    )
    if ucode_image:
        lines.append(f"    module_path: boot():/{ucode_image.lstrip('/')}")
    lines.append("    module_path: boot():/initramfs-linux.img")

    for snap in snapshots:
        snap_cmdline = build_kernel_cmdline(
            root_uuid=root_uuid,
            subvol=f"@snapshots/{snap}",
            luks_uuid=luks_uuid,
            readonly=True,
        )
        lines.extend(
            [
                f"    //Snapshot {snap}",
                "    protocol: linux",
                "    path: boot():/vmlinuz-linux",
                f"    cmdline: {snap_cmdline}",
            ]
        )
        if ucode_image:
            lines.append(f"    module_path: boot():/{ucode_image.lstrip('/')}")
        lines.append("    module_path: boot():/initramfs-linux.img")

    lines.append("# --- KANSO-SNAPSHOTS-END ---")
    lines.append("")
    return "\n".join(lines)
