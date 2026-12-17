"""Boot firmware detection: UEFI (``/sys/firmware/efi``) vs legacy BIOS.

On Linux the running firmware is observable at runtime: UEFI-booted kernels
expose ``/sys/firmware/efi``; BIOS-booted kernels do not. The installer must
know which firmware launched the live session *before* presenting a disk
plan, because a BIOS session cannot create EFI boot entries (and an EFI
session has no reason to write a legacy MBR bootloader).
"""
from __future__ import annotations

from pathlib import Path

FIRMWARE_UEFI = "uefi"
FIRMWARE_BIOS = "bios"
SUPPORTED_FIRMWARES = (FIRMWARE_UEFI, FIRMWARE_BIOS)
# Config values that mean "not decided yet" (legacy state files, cidata
# written before firmware support). Detection fills these in.
UNSET_FIRMWARE = ""

DEFAULT_SYS_FIRMWARE = Path("/sys/firmware")


def detect_firmware(sys_firmware_root: Path = DEFAULT_SYS_FIRMWARE) -> str:
    """Return ``"uefi"`` when the kernel was booted via UEFI, else ``"bios"``.

    ``sys_firmware_root`` is injectable for tests. A missing sysfs tree is
    treated as legacy BIOS, matching Linux semantics: only a UEFI-booted
    kernel creates the ``efi`` sysfs directory.
    """
    try:
        if (sys_firmware_root / "efi").is_dir():
            return FIRMWARE_UEFI
    except OSError:
        pass
    return FIRMWARE_BIOS


def normalize_firmware(value: object) -> str:
    """Coerce a persisted/configured value to ``""``, ``"uefi"``, or ``"bios"``.

    Anything unrecognised (including wrong types from corrupt state files)
    becomes ``""`` (unset) so detection can fill it in, rather than crashing
    the wizard.
    """
    if isinstance(value, str) and value in SUPPORTED_FIRMWARES:
        return value
    return UNSET_FIRMWARE


def resolve_firmware(configured: str, detected: str, *, require_match: bool = False) -> str:
    """Prefer an explicit configured firmware; fall back to the detected one.

    When ``require_match`` is True (live unattended installs), an explicit
    ``configured`` firmware that disagrees with the booting ``detected``
    firmware raises ``ValueError`` before any disk operation is planned.
    """
    if configured in SUPPORTED_FIRMWARES:
        if require_match and detected in SUPPORTED_FIRMWARES and configured != detected:
            raise ValueError(
                f"Refusing unattended install: configured firmware {configured!r} does not match "
                f"the booting firmware {detected!r}. Boot the installer via {configured.upper()} "
                "or omit/update the 'firmware' key in cidata."
            )
        return configured
    if detected in SUPPORTED_FIRMWARES:
        return detected
    return ""
