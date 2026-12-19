"""Unattended NoCloud cidata (JSON & YAML) configuration loader for KVM & VM builds."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
from typing import Any

from .state import KEYBOARD_BY_CODE, KEYBOARD_LAYOUTS, InstallConfig, KeyboardLayout

CIDATA_FILENAMES: tuple[str, ...] = (
    "kanso-install.json",
    "kanso-install.yaml",
    "kanso-install.yml",
    "user-data",
)
TRY_LIVE_MARKERS: tuple[str, ...] = ("kanso-try-live",)
TRY_LIVE_MODES: frozenset[str] = frozenset({"try_live", "try-live"})


def _parse_yaml_scalar(raw: str) -> Any:
    value = raw.strip()
    if not value:
        return ""
    if (value.startswith('"') and value.endswith('"')) or (value.startswith("'") and value.endswith("'")):
        return value[1:-1]
    lower = value.lower()
    if lower in ("true", "yes"):
        return True
    if lower in ("false", "no"):
        return False
    if lower in ("null", "none", "~"):
        return None
    if value.startswith("[") and value.endswith("]"):
        inner = value[1:-1].strip()
        if not inner:
            return []
        return [_parse_yaml_scalar(item) for item in inner.split(",")]
    try:
        return int(value)
    except ValueError:
        return value


def _parse_simple_yaml(text: str) -> dict[str, Any]:
    """Dependency-free YAML parser for NoCloud cidata documents (supports 1-level nesting & lists)."""
    try:
        import yaml  # type: ignore[import-not-found]

        loaded = yaml.safe_load(text)
        if isinstance(loaded, dict):
            return loaded
    except Exception:
        pass

    root: dict[str, Any] = {}
    current_section: str | None = None
    current_list_target: list[Any] | None = None

    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#") or stripped == "---" or stripped == "...":
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))

        if stripped.startswith("- "):
            item = _parse_yaml_scalar(stripped[2:])
            if current_list_target is not None:
                current_list_target.append(item)
            continue

        if ":" not in stripped:
            continue
        key, rest = stripped.split(":", 1)
        key = key.strip()
        rest = rest.strip()

        if indent == 0:
            current_list_target = None
            if rest == "":
                # Could be a nested mapping or a list; peek lazily by storing dict first.
                root[key] = {}
                current_section = key
            else:
                root[key] = _parse_yaml_scalar(rest)
                current_section = None
        else:
            if current_section is None:
                continue
            container = root.get(current_section)
            if not isinstance(container, dict):
                container = {}
                root[current_section] = container
            if rest == "":
                container[key] = []
                current_list_target = container[key]
            else:
                container[key] = _parse_yaml_scalar(rest)
                current_list_target = None

    # Handle top-level lists written under `key:\n  - item`.
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#") or stripped == "---":
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        if indent == 0 and stripped.endswith(":"):
            key = stripped[:-1].strip()
            if isinstance(root.get(key), dict) and not root[key]:
                items: list[Any] = []
                collecting = False
                for scan in text.splitlines():
                    s = scan.strip()
                    if not s or s.startswith("#"):
                        continue
                    s_indent = len(scan) - len(scan.lstrip(" "))
                    if s_indent == 0:
                        if s == f"{key}:":
                            collecting = True
                            continue
                        if collecting:
                            break
                    elif collecting and s.startswith("- "):
                        items.append(_parse_yaml_scalar(s[2:]))
                if items:
                    root[key] = items
    return root


def parse_cidata_text(text: str) -> dict[str, Any]:
    """Parse NoCloud cidata text in either JSON or YAML format."""
    stripped = text.lstrip()
    if stripped.startswith("{"):
        parsed = json.loads(stripped)
        if not isinstance(parsed, dict):
            raise ValueError("cidata JSON payload must be a JSON object.")
        return parsed
    parsed = _parse_simple_yaml(text)
    if not isinstance(parsed, dict) or not parsed:
        raise ValueError("cidata payload could not be parsed as a valid JSON or YAML mapping.")
    return parsed


def config_from_cidata_dict(payload: dict[str, Any]) -> InstallConfig:
    """Convert a parsed NoCloud cidata mapping (flat or nested under `kanso:`) into InstallConfig."""
    data: dict[str, Any] = payload.get("kanso", payload) if isinstance(payload.get("kanso"), dict) else payload
    user_block = data.get("user", {}) if isinstance(data.get("user"), dict) else {}
    disk_block = data.get("disk", {}) if isinstance(data.get("disk"), dict) else {}
    sec_block = data.get("security", {}) if isinstance(data.get("security"), dict) else {}

    ssh_keys = data.get("ssh_authorized_keys") or user_block.get("ssh_authorized_keys") or []
    if isinstance(ssh_keys, str):
        ssh_keys = [ssh_keys]

    raw_firmware = data.get("firmware")
    if raw_firmware is None:
        raw_firmware = disk_block.get("firmware")

    config = InstallConfig(
        keyboard_code=str(data.get("keyboard", data.get("keyboard_code", "us"))),
        timezone=str(data.get("timezone", "UTC")),
        locale=str(data.get("locale", "en_US.UTF-8")),
        full_name=str(user_block.get("full_name", data.get("full_name", "Kanso User"))),
        username=str(user_block.get("username", data.get("username", "kanso"))),
        password=str(user_block.get("password", data.get("password", ""))),
        hostname=str(data.get("hostname", "kanso")),
        target_disk=str(disk_block.get("target", data.get("target_disk", "/dev/vda"))),
        disk_mode=str(disk_block.get("mode", data.get("disk_mode", "full_disk"))),
        free_space_start_mib=disk_block.get("free_space_start_mib", data.get("free_space_start_mib")),
        free_space_end_mib=disk_block.get("free_space_end_mib", data.get("free_space_end_mib")),
        reuse_esp_path=disk_block.get("reuse_esp_path", data.get("reuse_esp_path")),
        firmware="" if raw_firmware is None else str(raw_firmware),
        luks_enabled=bool(sec_block.get("luks_enabled", data.get("luks_enabled", False))),
        luks_passphrase=str(sec_block.get("luks_passphrase", data.get("luks_passphrase", ""))),
        install_qemu_guest_agent=bool(data.get("qemu_guest_agent", data.get("install_qemu_guest_agent", False))),
        ssh_authorized_keys=[str(k) for k in ssh_keys if str(k).strip()],
        post_install_action=str(data.get("post_install_action", "poweroff" if data.get("poweroff") else "reboot")),
    )
    errors = config.validate(require_password=True)
    if errors:
        raise ValueError("Invalid cidata configuration:\n  - " + "\n  - ".join(errors))
    return config


def load_cidata_file(path: Path) -> InstallConfig:
    if path.is_dir():
        for name in CIDATA_FILENAMES:
            candidate = path / name
            if candidate.is_file():
                return config_from_cidata_dict(parse_cidata_text(candidate.read_text(encoding="utf-8")))
        raise FileNotFoundError(f"No cidata configuration file found inside directory: {path}")
    return config_from_cidata_dict(parse_cidata_text(path.read_text(encoding="utf-8")))


def resolve_cidata_keyboard(raw: Any) -> KeyboardLayout | None:
    """Resolve an optional cidata keyboard value against known safe installer layouts."""
    if not isinstance(raw, str):
        return None
    code = raw.strip().lower()
    if not code:
        return None
    if code in KEYBOARD_BY_CODE:
        return KEYBOARD_BY_CODE[code]
    for layout in KEYBOARD_LAYOUTS:
        if layout.xkb_layout == code and not layout.xkb_variant:
            return layout
    return None


def _extract_try_live_keyboard(data: dict[str, Any]) -> str | None:
    raw = data.get("keyboard", data.get("keyboard_code", data.get("xkb_layout")))
    layout = resolve_cidata_keyboard(raw)
    return layout.code if layout is not None else None


def _parse_try_live_marker(path: Path) -> tuple[str, Path, str | None]:
    text = ""
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return ("try_live", path, None)
    if not text:
        return ("try_live", path, None)
    try:
        payload = parse_cidata_text(text)
    except (ValueError, json.JSONDecodeError):
        return ("try_live", path, None)
    data = payload.get("kanso", payload) if isinstance(payload.get("kanso"), dict) else payload
    return ("try_live", path, _extract_try_live_keyboard(data))


def _find_cidata_entry_in_dir(directory: Path) -> tuple[str, Path, str | None] | None:
    if not directory.is_dir():
        return None
    for marker in TRY_LIVE_MARKERS:
        candidate = directory / marker
        if candidate.is_file():
            return _parse_try_live_marker(candidate)
    for name in CIDATA_FILENAMES:
        candidate = directory / name
        if candidate.is_file():
            try:
                payload = parse_cidata_text(candidate.read_text(encoding="utf-8"))
            except (OSError, ValueError, json.JSONDecodeError):
                return ("install", candidate, None)
            data = payload.get("kanso", payload) if isinstance(payload.get("kanso"), dict) else payload
            mode = str(data.get("mode", "")).strip().lower()
            if mode in TRY_LIVE_MODES:
                return ("try_live", candidate, _extract_try_live_keyboard(data))
            return ("install", candidate, None)
    return None


def discover_cidata_entry(
    *,
    search_dirs: tuple[Path, ...] = (Path("/run/kanso-cidata"), Path("/mnt/cidata")),
) -> tuple[str, Path, str | None] | None:
    """Locate a cidata directive (`try_live` or `install`) in mounted dirs or a CIDATA volume."""
    for directory in search_dirs:
        found = _find_cidata_entry_in_dir(directory)
        if found is not None:
            return found

    for label in ("cidata", "CIDATA"):
        dev = Path(f"/dev/disk/by-label/{label}")
        if dev.exists():
            mount_dir = Path("/run/kanso-cidata")
            mount_dir.mkdir(parents=True, exist_ok=True)
            proc = subprocess.run(
                ["mount", "-o", "ro", str(dev), str(mount_dir)],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode == 0:
                found = _find_cidata_entry_in_dir(mount_dir)
                if found is not None:
                    return found
    return None


def discover_cidata_source(
    *,
    search_dirs: tuple[Path, ...] = (Path("/run/kanso-cidata"), Path("/mnt/cidata")),
) -> Path | None:
    """Locate an unattended cidata autoinstall config in mounted directories or a CIDATA volume."""
    entry = discover_cidata_entry(search_dirs=search_dirs)
    if entry is not None and entry[0] == "install":
        return entry[1]
    return None
