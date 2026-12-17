"""Installer configuration, validation, and exit-code-75 state persistence."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
import re
from typing import Any

USERNAME_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
HOSTNAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
LOCALE_RE = re.compile(r"^[A-Za-z0-9_@.-]{1,64}$")
DEVICE_PATH_RE = re.compile(r"^/dev/[A-Za-z0-9_./-]+$")
TIMEZONE_RE = re.compile(
    r"^(?:UTC|Etc/[A-Za-z0-9_+-]+|[A-Za-z_][A-Za-z0-9_+-]*(?:/[A-Za-z_][A-Za-z0-9_+-]*)+)$"
)
RESERVED_USERNAMES = frozenset(
    {
        "root",
        "live",
        "daemon",
        "bin",
        "sys",
        "sync",
        "nobody",
        "greeter",
        "kanso-live",
        "installer",
        "systemd-network",
        "systemd-resolve",
    }
)


def validate_timezone(value: str) -> bool:
    """Accept ``UTC`` or an ``Area/City`` zoneinfo name; reject traversal/metachars."""
    return bool(value) and ".." not in value and TIMEZONE_RE.fullmatch(value) is not None


def validate_password_pair(
    password: str,
    confirmation: str,
    *,
    min_length: int = 4,
    label: str = "Password",
) -> list[str]:
    """Validate a typed password plus its confirmation.

    Spaces, quotes, and shell metacharacters are allowed: the engine passes
    secrets to ``chpasswd``/``cryptsetup`` on stdin, never through a shell.
    Only line breaks / NUL are rejected because they would corrupt the
    ``user:password`` line format consumed by ``chpasswd``.
    """
    errors: list[str] = []
    if len(password) < min_length:
        errors.append(f"{label} must be at least {min_length} characters.")
    if password != confirmation:
        errors.append(f"{label}s did not match — type the same {label.lower()} twice.")
    if any(ch in password for ch in ("\n", "\r", "\x00")):
        errors.append(f"{label} must not contain line breaks.")
    return errors


@dataclass(frozen=True)
class KeyboardLayout:
    code: str
    label: str
    xkb_layout: str
    xkb_variant: str
    vconsole_keymap: str


KEYBOARD_LAYOUTS: tuple[KeyboardLayout, ...] = (
    KeyboardLayout("us", "English (US)", "us", "", "us"),
    KeyboardLayout("uk", "English (UK)", "gb", "", "uk"),
    KeyboardLayout("de", "German (DE)", "de", "", "de-latin1"),
    KeyboardLayout("fr", "French (FR)", "fr", "", "fr-latin1"),
    KeyboardLayout("es", "Spanish (ES)", "es", "", "es"),
    KeyboardLayout("it", "Italian (IT)", "it", "", "it"),
    KeyboardLayout("pt", "Portuguese (PT)", "pt", "", "pt-latin1"),
    KeyboardLayout("br", "Portuguese (Brazil)", "br", "", "br-abnt2"),
    KeyboardLayout("nl", "Dutch (NL)", "nl", "", "nl"),
    KeyboardLayout("se", "Swedish (SE)", "se", "", "sv-latin1"),
    KeyboardLayout("no", "Norwegian (NO)", "no", "", "no-latin1"),
    KeyboardLayout("dk", "Danish (DK)", "dk", "", "dk-latin1"),
    KeyboardLayout("pl", "Polish (PL)", "pl", "", "pl"),
    KeyboardLayout("jp", "Japanese (JP)", "jp", "", "jp106"),
    KeyboardLayout("us-colemak", "English (US Colemak)", "us", "colemak", "colemak"),
    KeyboardLayout("us-dvorak", "English (US Dvorak)", "us", "dvorak", "dvorak"),
)

KEYBOARD_BY_CODE: dict[str, KeyboardLayout] = {item.code: item for item in KEYBOARD_LAYOUTS}

COMMON_TIMEZONES: tuple[str, ...] = (
    "UTC",
    "America/New_York",
    "America/Chicago",
    "America/Denver",
    "America/Los_Angeles",
    "America/Toronto",
    "America/Sao_Paulo",
    "Europe/London",
    "Europe/Berlin",
    "Europe/Paris",
    "Europe/Amsterdam",
    "Europe/Madrid",
    "Europe/Rome",
    "Europe/Stockholm",
    "Europe/Warsaw",
    "Europe/Zurich",
    "Asia/Tokyo",
    "Asia/Seoul",
    "Asia/Singapore",
    "Asia/Kolkata",
    "Asia/Dubai",
    "Australia/Sydney",
    "Pacific/Auckland",
)


@dataclass
class InstallConfig:
    keyboard_code: str = "us"
    timezone: str = "UTC"
    locale: str = "en_US.UTF-8"
    full_name: str = ""
    username: str = "kanso"
    password: str = ""
    hostname: str = "kanso"
    target_disk: str = ""
    disk_mode: str = "full_disk"  # "full_disk" | "free_space"
    free_space_start_mib: int | None = None
    free_space_end_mib: int | None = None
    reuse_esp_path: str | None = None
    # Identity (see disks.disk_fingerprint) of the drive confirmed in the
    # wizard. Empty for cidata/autoinstall configs and pre-fingerprint
    # state files, where path matching remains the only check.
    target_disk_fingerprint: str = ""
    # Firmware that launched the live installer: "uefi" | "bios" | "" (unset —
    # detect at runtime via kanso_installer.firmware.detect_firmware). The
    # wizard fills this in before presenting a disk plan; legacy state files
    # and cidata without a firmware key keep "" and are resolved on load.
    firmware: str = ""
    luks_enabled: bool = False
    luks_passphrase: str = ""
    install_qemu_guest_agent: bool = False
    ssh_authorized_keys: list[str] = field(default_factory=list)
    post_install_action: str = "reboot"  # "reboot" | "poweroff" | "none"

    @property
    def keyboard(self) -> KeyboardLayout:
        return KEYBOARD_BY_CODE.get(self.keyboard_code, KEYBOARD_LAYOUTS[0])

    def validate(self, *, require_password: bool = True) -> list[str]:
        errors: list[str] = []
        if self.keyboard_code not in KEYBOARD_BY_CODE:
            errors.append(f"Unsupported keyboard layout: {self.keyboard_code!r}")
        if not validate_timezone(self.timezone):
            errors.append(
                f"Invalid timezone: {self.timezone!r}. Use UTC or an Area/City name such as Europe/London."
            )
        if not LOCALE_RE.fullmatch(self.locale) or ".." in self.locale:
            errors.append(f"Invalid locale: {self.locale!r}.")
        if any(ch in self.full_name for ch in ("\n", "\r", "\x00", ":")):
            errors.append("Display name must not contain colons or line breaks.")
        if not USERNAME_RE.match(self.username):
            errors.append(
                "Username must start with a lowercase letter or underscore and contain only a-z, 0-9, _, - (max 32 chars)."
            )
        elif self.username in RESERVED_USERNAMES:
            errors.append(f"Username {self.username!r} is reserved by the system.")
        if require_password and len(self.password) < 4:
            errors.append("Password must be at least 4 characters (spaces and symbols are allowed).")
        if any(ch in self.password for ch in ("\n", "\r", "\x00")):
            errors.append("Password must not contain line breaks.")
        if not HOSTNAME_RE.match(self.hostname):
            errors.append("Hostname must be lowercase letters, digits, or hyphens (RFC 1123).")
        if (
            not isinstance(self.target_disk, str)
            or not self.target_disk
            or not DEVICE_PATH_RE.fullmatch(self.target_disk)
            or ".." in self.target_disk
        ):
            errors.append(f"Target disk must be a valid block device path under /dev/, got {self.target_disk!r}.")
        if self.reuse_esp_path is not None and (
            not isinstance(self.reuse_esp_path, str)
            or not DEVICE_PATH_RE.fullmatch(self.reuse_esp_path)
            or ".." in self.reuse_esp_path
        ):
            errors.append(
                f"Reuse EFI System Partition path must be a valid block device under /dev/, got {self.reuse_esp_path!r}."
            )
        if not isinstance(self.target_disk_fingerprint, str):
            errors.append("Target disk fingerprint must be a string.")
        if self.firmware not in ("", "uefi", "bios"):
            errors.append(
                f"Firmware must be 'uefi', 'bios', or empty (auto-detect), got {self.firmware!r}."
            )
        if self.disk_mode not in ("full_disk", "free_space"):
            errors.append(f"Disk mode must be 'full_disk' or 'free_space', got {self.disk_mode!r}.")
        if self.disk_mode == "free_space":
            bounds = (self.free_space_start_mib, self.free_space_end_mib)
            if any(value is not None and (isinstance(value, bool) or not isinstance(value, int)) for value in bounds):
                errors.append("Free-space start/end MiB boundaries must be integers.")
            elif self.free_space_start_mib is None or self.free_space_end_mib is None:
                errors.append("Free-space dual-boot mode requires start and end MiB boundaries.")
            elif self.free_space_end_mib - self.free_space_start_mib < 20 * 1024:
                errors.append("Free-space dual-boot requires at least 20 GiB of contiguous unallocated space.")
        if self.luks_enabled and require_password and len(self.luks_passphrase) < 8:
            errors.append("LUKS2 encryption passphrase must be at least 8 characters.")
        if any(ch in self.luks_passphrase for ch in ("\n", "\r", "\x00")):
            errors.append("LUKS2 encryption passphrase must not contain line breaks.")
        if self.post_install_action not in ("reboot", "poweroff", "none"):
            errors.append(f"Invalid post_install_action: {self.post_install_action!r}")
        return errors


def _coerce_opt_int(value: Any) -> int | None:
    """Accept only real ints from persisted JSON; anything else means 'unset'."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


@dataclass
class WizardState:
    """Serialized wizard state preserved across exit-code-75 kmscon keyboard reloads."""

    step: int = 0
    config: InstallConfig = field(default_factory=InstallConfig)
    confirmed_destructive: bool = False
    keymap_reloaded: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "step": self.step,
            "config": asdict(self.config),
            "confirmed_destructive": self.confirmed_destructive,
            "keymap_reloaded": self.keymap_reloaded,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> WizardState:
        cfg_data = payload.get("config", {})
        if not isinstance(cfg_data, dict):
            cfg_data = {}
        config = InstallConfig(
            keyboard_code=str(cfg_data.get("keyboard_code", "us")),
            timezone=str(cfg_data.get("timezone", "UTC")),
            locale=str(cfg_data.get("locale", "en_US.UTF-8")),
            full_name=str(cfg_data.get("full_name", "")),
            username=str(cfg_data.get("username", "kanso")),
            password=str(cfg_data.get("password", "")),
            hostname=str(cfg_data.get("hostname", "kanso")),
            target_disk=str(cfg_data.get("target_disk", "")),
            disk_mode=str(cfg_data.get("disk_mode", "full_disk")),
            free_space_start_mib=_coerce_opt_int(cfg_data.get("free_space_start_mib")),
            free_space_end_mib=_coerce_opt_int(cfg_data.get("free_space_end_mib")),
            reuse_esp_path=cfg_data.get("reuse_esp_path") if isinstance(cfg_data.get("reuse_esp_path"), str) else None,
            target_disk_fingerprint=(
                cfg_data.get("target_disk_fingerprint")
                if isinstance(cfg_data.get("target_disk_fingerprint"), str)
                else ""
            ),
            firmware=(
                cfg_data.get("firmware")
                if cfg_data.get("firmware") in ("uefi", "bios")
                else ""
            ),
            luks_enabled=bool(cfg_data.get("luks_enabled", False)),
            luks_passphrase=str(cfg_data.get("luks_passphrase", "")),
            install_qemu_guest_agent=bool(cfg_data.get("install_qemu_guest_agent", False)),
            ssh_authorized_keys=(
                [str(k) for k in cfg_data.get("ssh_authorized_keys")]
                if isinstance(cfg_data.get("ssh_authorized_keys"), list)
                else []
            ),
            post_install_action=str(cfg_data.get("post_install_action", "reboot")),
        )
        raw_step = payload.get("step", 0)
        return cls(
            step=raw_step if type(raw_step) is int and 0 <= raw_step <= 5 else 0,
            config=config,
            confirmed_destructive=(
                payload.get("confirmed_destructive") is True
                and cfg_data.get("disk_mode") in ("free_space", "full_disk")
            ),
            keymap_reloaded=bool(payload.get("keymap_reloaded", False)),
        )


def save_wizard_state(state: WizardState, state_file: Path) -> None:
    state_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_file.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(state.to_dict(), indent=2) + "\n")
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    os.chmod(tmp, 0o600)
    tmp.replace(state_file)


def load_wizard_state(state_file: Path) -> WizardState:
    if not state_file.is_file():
        return WizardState()
    try:
        raw = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        # A truncated/corrupt state file (e.g. power loss during a previous
        # run) must never brick the installer: restart the wizard fresh and
        # let the user re-enter the details.
        return WizardState()
    if not isinstance(raw, dict):
        return WizardState()
    return WizardState.from_dict(raw)


def write_keymap_reload_env(layout: KeyboardLayout, state_dir: Path) -> Path:
    """Write keymap.env read by /root/.automated_script.sh after exit code 75."""
    state_dir.mkdir(parents=True, exist_ok=True)
    env_file = state_dir / "keymap.env"
    env_file.write_text(
        f"KANSO_XKB_LAYOUT={layout.xkb_layout}\n"
        f"KANSO_XKB_VARIANT={layout.xkb_variant}\n"
        f"KANSO_VCONSOLE_KEYMAP={layout.vconsole_keymap}\n",
        encoding="utf-8",
    )
    return env_file
