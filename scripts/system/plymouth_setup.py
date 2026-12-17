#!/usr/bin/env python3
"""Atomic install, status, remove, and rollback helper for Kanso OS Plymouth.

Manages:
  - /usr/share/plymouth/themes/kanso/ (theme descriptor, script, PNG assets)
  - /etc/plymouth/plymouthd.conf (Theme=kanso, ShowDelay=0)
  - /etc/mkinitcpio.conf (plymouth hook placement before encrypt/filesystems)
  - /etc/default/grub (quiet splash in GRUB_CMDLINE_LINUX_DEFAULT)
  - Limine bootloader config (quiet splash in standard Linux entry cmdline)
  - Receipt & pre-install rollback snapshot at /var/lib/kanso/plymouth-setup/receipt.json

Never touches host files when invoked with --test-root PATH.
"""

from __future__ import annotations

import argparse
import base64
import datetime
import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_THEME_SOURCE = REPO_ROOT / "system" / "plymouth" / "kanso"

THEME_NAME = "kanso"
THEME_TARGET_REL = f"usr/share/plymouth/themes/{THEME_NAME}"
PLYMOUTH_CONF_REL = "etc/plymouth/plymouthd.conf"
MKINITCPIO_CONF_REL = "etc/mkinitcpio.conf"
GRUB_DEFAULT_REL = "etc/default/grub"
GRUB_CFG_REL = "boot/grub/grub.cfg"
LIMINE_CANDIDATE_RELS = (
    "boot/limine.conf",
    "boot/limine/limine.conf",
    "efi/limine/limine.conf",
    "boot/EFI/limine/limine.conf",
)
STATE_DIR_REL = "var/lib/kanso/plymouth-setup"
RECEIPT_REL = f"{STATE_DIR_REL}/receipt.json"
LOCK_REL = "run/lock/kanso-plymouth-setup.lock"

REQUIRED_THEME_FILES = (
    "kanso.plymouth",
    "kanso.script",
    "logo.png",
    "progress-track.png",
    "progress-pulse.png",
    "entry.png",
    "bullet.png",
    "lock.png",
)

RECEIPT_SCHEMA = 1


class SetupError(RuntimeError):
    """Raised when configuration or filesystem safety validation fails."""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _relative_path(value: str) -> PurePosixPath:
    path = PurePosixPath(value)
    if path.is_absolute() or not path.parts or any(part in ("", ".", "..") for part in path.parts):
        raise SetupError(f"Unsafe relative path: {value!r}")
    return path


# ---------------------------------------------------------------------------
# Pure, conservative config transforms
# ---------------------------------------------------------------------------


def _parse_mkinitcpio_hooks(text: str) -> tuple[list[str], int, re.Match[str], list[str]]:
    lines = text.splitlines(keepends=True)
    pattern = re.compile(r"^([ \t]*HOOKS[ \t]*=[ \t]*)\(([^()\n]*)\)([ \t]*(?:#.*)?)$")
    matches: list[tuple[int, re.Match[str]]] = []
    for index, line in enumerate(lines):
        body = line.rstrip("\r\n")
        match = pattern.match(body)
        if match:
            matches.append((index, match))
        elif re.match(r"^[ \t]*HOOKS[ \t]*=", body):
            raise SetupError("mkinitcpio.conf HOOKS uses syntax this helper refuses to rewrite")

    if len(matches) != 1:
        raise SetupError(f"Expected one active HOOKS=(...) line in mkinitcpio.conf; found {len(matches)}")

    index, match = matches[0]
    try:
        hooks = shlex.split(match.group(2), comments=False, posix=True)
    except ValueError as exc:
        raise SetupError(f"Cannot parse mkinitcpio HOOKS: {exc}") from exc
    if any(not re.fullmatch(r"[A-Za-z0-9_-]+", hook) for hook in hooks):
        raise SetupError("mkinitcpio HOOKS contains unsupported shell syntax")
    return lines, index, match, hooks


def _format_mkinitcpio_hooks(lines: list[str], index: int, match: re.Match[str], hooks: list[str]) -> str:
    ending = "\r\n" if lines[index].endswith("\r\n") else "\n" if lines[index].endswith("\n") else ""
    lines[index] = f"{match.group(1)}({' '.join(hooks)}){match.group(3)}{ending}"
    return "".join(lines)


def add_plymouth_hook(text: str) -> str:
    """Insert `plymouth` into mkinitcpio HOOKS=(...) before encrypt/filesystems."""
    lines, index, match, hooks = _parse_mkinitcpio_hooks(text)
    if "plymouth" in hooks:
        return text

    before_anchors = ("encrypt", "sd-encrypt", "lvm2", "filesystems")
    before_idx = len(hooks)
    for anchor in before_anchors:
        if anchor in hooks:
            before_idx = min(before_idx, hooks.index(anchor))

    insert_idx = before_idx
    for after_anchor in ("kms", "systemd", "udev", "base"):
        if after_anchor in hooks:
            pos = hooks.index(after_anchor)
            if pos < before_idx:
                insert_idx = pos + 1
                break

    updated = hooks[:insert_idx] + ["plymouth"] + hooks[insert_idx:]
    return _format_mkinitcpio_hooks(lines, index, match, updated)


def remove_plymouth_hook(text: str) -> str:
    """Remove only the `plymouth` hook from mkinitcpio HOOKS=(...)."""
    lines, index, match, hooks = _parse_mkinitcpio_hooks(text)
    if "plymouth" not in hooks:
        return text
    remaining = [hook for hook in hooks if hook != "plymouth"]
    return _format_mkinitcpio_hooks(lines, index, match, remaining)


def has_plymouth_hook(text: str) -> bool:
    try:
        _, _, _, hooks = _parse_mkinitcpio_hooks(text)
    except SetupError:
        return False
    return "plymouth" in hooks


def _parse_grub_cmdline(text: str) -> tuple[list[str], int, re.Match[str], list[str]]:
    lines = text.splitlines(keepends=True)
    pattern = re.compile(
        r"^([ \t]*GRUB_CMDLINE_LINUX_DEFAULT[ \t]*=[ \t]*)(['\"])(.*?)(\2)([ \t]*(?:#.*)?)$"
    )
    matches: list[tuple[int, re.Match[str]]] = []
    for index, line in enumerate(lines):
        body = line.rstrip("\r\n")
        match = pattern.match(body)
        if match:
            matches.append((index, match))
        elif re.match(r"^[ \t]*GRUB_CMDLINE_LINUX_DEFAULT[ \t]*=", body):
            raise SetupError("GRUB_CMDLINE_LINUX_DEFAULT uses unsupported quoting")

    if len(matches) != 1:
        raise SetupError(
            "Expected one quoted active GRUB_CMDLINE_LINUX_DEFAULT assignment; "
            f"found {len(matches)}"
        )

    index, match = matches[0]
    try:
        args = shlex.split(match.group(3), comments=False, posix=True)
    except ValueError as exc:
        raise SetupError(f"Cannot parse GRUB kernel arguments: {exc}") from exc
    return lines, index, match, args


def _format_grub_cmdline(lines: list[str], index: int, match: re.Match[str], args: list[str]) -> str:
    ending = "\r\n" if lines[index].endswith("\r\n") else "\n" if lines[index].endswith("\n") else ""
    lines[index] = (
        match.group(1)
        + match.group(2)
        + " ".join(args)
        + match.group(4)
        + match.group(5)
        + ending
    )
    return "".join(lines)


def ensure_grub_quiet_splash(text: str) -> str:
    """Ensure `quiet` and `splash` are present in GRUB_CMDLINE_LINUX_DEFAULT."""
    lines, index, match, args = _parse_grub_cmdline(text)
    updated = list(args)
    for token in ("quiet", "splash"):
        if token not in updated:
            updated.append(token)
    if updated == args:
        return text
    return _format_grub_cmdline(lines, index, match, updated)


def remove_grub_splash(text: str) -> str:
    """Remove `splash` from GRUB_CMDLINE_LINUX_DEFAULT while keeping all other args."""
    lines, index, match, args = _parse_grub_cmdline(text)
    updated = [arg for arg in args if arg != "splash"]
    if updated == args:
        return text
    return _format_grub_cmdline(lines, index, match, updated)


def grub_has_quiet_splash(text: str) -> bool:
    try:
        _, _, _, args = _parse_grub_cmdline(text)
    except SetupError:
        return False
    return "quiet" in args and "splash" in args


_LIMINE_HEADING_RE = re.compile(r"^[ \t]*([/:]+)(.+?)[ \t]*$")
_LIMINE_CMDLINE_RE = re.compile(
    r"^([ \t]*(?:cmdline|kernel_cmdline)[ \t]*:[ \t]*)(.*?)([ \t]*)$",
    re.IGNORECASE,
)
_LIMINE_LEGACY_CMDLINE_RE = re.compile(
    r"^([ \t]*KERNEL_CMDLINE[ \t]*=[ \t]*)(.*?)([ \t]*)$"
)


def _is_fallback_entry(heading: str) -> bool:
    lowered = heading.lower()
    return any(word in lowered for word in ("fallback", "recovery", "rescue", "emergency"))


def _transform_limine_cmdlines(text: str, *, add_tokens: bool) -> str:
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    current_heading = ""
    for line in lines:
        ending = "\r\n" if line.endswith("\r\n") else "\n" if line.endswith("\n") else ""
        body = line.rstrip("\r\n")
        stripped = body.strip()
        if not stripped or stripped.startswith("#"):
            out.append(line)
            continue

        heading_match = _LIMINE_HEADING_RE.match(body)
        if heading_match and not body.startswith((" ", "\t")):
            current_heading = heading_match.group(2).strip()
            out.append(line)
            continue

        cmd_match = _LIMINE_CMDLINE_RE.match(body) or _LIMINE_LEGACY_CMDLINE_RE.match(body)
        if cmd_match and not (add_tokens and _is_fallback_entry(current_heading)):
            raw_args = cmd_match.group(2).strip()
            try:
                args = shlex.split(raw_args, comments=False, posix=True) if raw_args else []
            except ValueError as exc:
                raise SetupError(f"Cannot parse Limine cmdline: {exc}") from exc
            if add_tokens:
                updated = list(args)
                for token in ("quiet", "splash"):
                    if token not in updated:
                        updated.append(token)
            else:
                updated = [arg for arg in args if arg != "splash"]
            if updated != args:
                out.append(f"{cmd_match.group(1)}{' '.join(updated)}{cmd_match.group(3)}{ending}")
                continue
        out.append(line)
    return "".join(out)


def ensure_limine_quiet_splash(text: str) -> str:
    """Ensure `quiet` and `splash` are present in standard Limine Linux entries."""
    return _transform_limine_cmdlines(text, add_tokens=True)


def remove_limine_splash(text: str) -> str:
    """Remove `splash` from Limine Linux cmdline entries."""
    return _transform_limine_cmdlines(text, add_tokens=False)


def limine_has_quiet_splash(text: str) -> bool:
    current_heading = ""
    saw_standard_cmdline = False
    for raw_line in text.splitlines():
        body = raw_line.rstrip("\r\n")
        stripped = body.strip()
        if not stripped or stripped.startswith("#"):
            continue
        heading_match = _LIMINE_HEADING_RE.match(body)
        if heading_match and not body.startswith((" ", "\t")):
            current_heading = heading_match.group(2).strip()
            continue
        cmd_match = _LIMINE_CMDLINE_RE.match(body) or _LIMINE_LEGACY_CMDLINE_RE.match(body)
        if cmd_match and not _is_fallback_entry(current_heading):
            saw_standard_cmdline = True
            try:
                args = shlex.split(cmd_match.group(2).strip(), comments=False, posix=True)
            except ValueError:
                return False
            if "quiet" not in args or "splash" not in args:
                return False
    return saw_standard_cmdline


def configure_plymouthd_conf(text: str | None) -> str:
    """Configure /etc/plymouth/plymouthd.conf with Theme=kanso and ShowDelay=0."""
    if text is None or not text.strip():
        return "[Daemon]\nTheme=kanso\nShowDelay=0\n"

    lines = text.splitlines(keepends=True)
    out: list[str] = []
    section = ""
    saw_daemon = False
    wrote_theme = False
    wrote_delay = False

    def flush_missing_daemon_keys() -> None:
        nonlocal wrote_theme, wrote_delay
        if out and not out[-1].endswith("\n"):
            out[-1] = out[-1] + "\n"
        if not wrote_theme:
            out.append(f"Theme={THEME_NAME}\n")
            wrote_theme = True
        if not wrote_delay:
            out.append("ShowDelay=0\n")
            wrote_delay = True

    for line in lines:
        body = line.rstrip("\r\n")
        ending = "\r\n" if line.endswith("\r\n") else "\n" if line.endswith("\n") else "\n"
        section_match = re.match(r"^[ \t]*\[([^]\r\n]+)\][ \t]*(?:#.*)?$", body)
        if section_match:
            if section == "Daemon":
                flush_missing_daemon_keys()
            section = section_match.group(1).strip()
            if section == "Daemon":
                saw_daemon = True
            out.append(line)
            continue

        if section == "Daemon":
            if re.match(r"^[ \t]*Theme[ \t]*=", body):
                if not wrote_theme:
                    out.append(f"Theme={THEME_NAME}{ending}")
                    wrote_theme = True
                continue
            if re.match(r"^[ \t]*ShowDelay[ \t]*=", body):
                if not wrote_delay:
                    out.append(f"ShowDelay=0{ending}")
                    wrote_delay = True
                continue

        out.append(line)

    if section == "Daemon":
        flush_missing_daemon_keys()
    elif not saw_daemon:
        if out and not out[-1].endswith("\n"):
            out[-1] = out[-1] + "\n"
        if out and out[-1].strip():
            out.append("\n")
        out.append("[Daemon]\n")
        out.append(f"Theme={THEME_NAME}\n")
        out.append("ShowDelay=0\n")

    return "".join(out)


def clear_plymouthd_conf(text: str) -> str:
    """Remove Kanso Theme=kanso setting from plymouthd.conf without disturbing other keys."""
    out: list[str] = []
    section = ""
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        section_match = re.match(r"^[ \t]*\[([^]\r\n]+)\][ \t]*(?:#.*)?$", body)
        if section_match:
            section = section_match.group(1).strip()
            out.append(line)
            continue
        if section == "Daemon" and re.match(
            rf"^[ \t]*Theme[ \t]*=[ \t]*['\"]?{re.escape(THEME_NAME)}['\"]?[ \t]*(?:#.*)?$",
            body,
        ):
            continue
        out.append(line)
    return "".join(out)


def inspect_plymouthd_conf(text: str) -> dict[str, str | None]:
    """Return Daemon Theme and ShowDelay values from plymouthd.conf."""
    section = ""
    theme: str | None = None
    show_delay: str | None = None
    for raw_line in text.splitlines():
        body = raw_line.strip()
        if not body or body.startswith("#"):
            continue
        section_match = re.match(r"^\[([^]]+)\]", body)
        if section_match:
            section = section_match.group(1).strip()
            continue
        if section == "Daemon" and "=" in body:
            key, val = body.split("=", 1)
            key = key.strip()
            val = val.split("#", 1)[0].strip().strip("\"'")
            if key == "Theme":
                theme = val
            elif key == "ShowDelay":
                show_delay = val
    return {"theme": theme, "show_delay": show_delay}


# ---------------------------------------------------------------------------
# Stateful atomic root helper
# ---------------------------------------------------------------------------


class PlymouthSetup:
    def __init__(
        self,
        root: Path = Path("/"),
        *,
        testing: bool = False,
        source_dir: Path = DEFAULT_THEME_SOURCE,
    ) -> None:
        if testing:
            if not root.exists() or root.is_symlink() or not root.is_dir():
                raise SetupError("--test-root must name an existing, non-symlink directory")
            resolved = root.resolve()
            if resolved == Path("/"):
                raise SetupError("Refusing to use / as --test-root")
            self.root = resolved
        else:
            self.root = root.resolve()
        self.testing = testing
        self.source_dir = source_dir.resolve()

    def path(self, relative: str) -> Path:
        return self.root / _relative_path(relative)

    def _check_ancestors(self, target: Path, *, include_leaf: bool = False) -> None:
        try:
            rel = target.relative_to(self.root)
        except ValueError as exc:
            raise SetupError(f"Target escapes selected root: {target}") from exc
        parts = rel.parts if include_leaf else rel.parts[:-1]
        current = self.root
        for part in parts:
            current = current / part
            try:
                mode = current.lstat().st_mode
            except FileNotFoundError:
                break
            if stat.S_ISLNK(mode):
                raise SetupError(f"Refusing path through symbolic link: {current}")
            if not stat.S_ISDIR(mode) and current != target:
                raise SetupError(f"Expected directory in path: {current}")

    def _regular_or_absent(self, relative: str) -> Path:
        target = self.path(relative)
        self._check_ancestors(target)
        try:
            mode = target.lstat().st_mode
        except FileNotFoundError:
            return target
        if stat.S_ISLNK(mode) or not stat.S_ISREG(mode):
            raise SetupError(f"Refusing non-regular managed path: /{relative}")
        return target

    def _ensure_parent_dirs(self, relative: str) -> None:
        target = self.path(relative)
        self._check_ancestors(target)
        rel_parent = _relative_path(relative).parent
        current = self.root
        for part in rel_parent.parts:
            current = current / part
            if current.is_symlink():
                raise SetupError(f"Refusing symbolic-link parent directory: {current}")
            if not current.exists():
                current.mkdir(mode=0o755)
            elif not current.is_dir():
                raise SetupError(f"Parent path is not a directory: {current}")

    def _atomic_write(self, relative: str, payload: bytes, mode: int = 0o644) -> None:
        target = self._regular_or_absent(relative)
        self._ensure_parent_dirs(relative)
        fd, tmp_name = tempfile.mkstemp(prefix=".kanso-plymouth.", dir=str(target.parent))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp_path, mode)
            os.replace(tmp_path, target)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

    def _require_root(self) -> None:
        if not self.testing and os.geteuid() != 0:
            raise SetupError("Run install, remove, and rollback with sudo (or pass --test-root for isolated testing)")

    def _acquire_lock(self) -> int:
        lock_path = self._regular_or_absent(LOCK_REL)
        self._ensure_parent_dirs(LOCK_REL)
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            os.close(fd)
            raise SetupError("Another Kanso Plymouth setup operation is already running") from exc
        return fd

    def _load_theme_sources(self) -> dict[str, bytes]:
        if not self.source_dir.is_dir() or self.source_dir.is_symlink():
            raise SetupError(f"Theme source directory is missing or invalid: {self.source_dir}")
        sources: dict[str, bytes] = {}
        for filename in REQUIRED_THEME_FILES:
            src = self.source_dir / filename
            if src.is_symlink() or not src.is_file():
                raise SetupError(f"Required theme asset is missing or unsafe: {src}")
            data = src.read_bytes()
            if filename.endswith(".png") and not data.startswith(b"\x89PNG\r\n\x1a\n"):
                raise SetupError(f"Invalid PNG header in source asset: {src}")
            sources[f"{THEME_TARGET_REL}/{filename}"] = data

        descriptor = sources[f"{THEME_TARGET_REL}/kanso.plymouth"].decode("utf-8")
        if f"ImageDir=/{THEME_TARGET_REL}" not in descriptor:
            raise SetupError("kanso.plymouth ImageDir must point to /usr/share/plymouth/themes/kanso")
        if f"ScriptFile=/{THEME_TARGET_REL}/kanso.script" not in descriptor:
            raise SetupError("kanso.plymouth ScriptFile must point to /usr/share/plymouth/themes/kanso/kanso.script")
        return sources

    def _discover_limine_configs(self) -> list[str]:
        found: list[str] = []
        for rel in LIMINE_CANDIDATE_RELS:
            candidate = self.path(rel)
            if candidate.exists() or candidate.is_symlink():
                self._regular_or_absent(rel)
                found.append(rel)
        return found

    def _read_receipt(self) -> dict[str, Any] | None:
        receipt_path = self._regular_or_absent(RECEIPT_REL)
        if not receipt_path.exists():
            return None
        try:
            data = json.loads(receipt_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise SetupError(f"Corrupt Plymouth setup receipt: {exc}") from exc
        if not isinstance(data, dict) or data.get("schema_version") != RECEIPT_SCHEMA:
            raise SetupError("Unsupported Plymouth setup receipt schema")
        return data

    def _write_receipt(self, receipt: dict[str, Any]) -> None:
        payload = (json.dumps(receipt, indent=2, sort_keys=True) + "\n").encode("utf-8")
        self._atomic_write(RECEIPT_REL, payload, mode=0o600)

    def _snapshot_file(self, relative: str) -> dict[str, Any]:
        target = self._regular_or_absent(relative)
        if not target.exists():
            return {"exists": False}
        st = target.lstat()
        raw = target.read_bytes()
        return {
            "exists": True,
            "mode": stat.S_IMODE(st.st_mode),
            "sha256": _sha256(raw),
            "data_b64": base64.b64encode(raw).decode("ascii"),
        }

    def _parent_existence(self, relatives: Iterable[str]) -> dict[str, bool]:
        parents: dict[str, bool] = {}
        for rel in relatives:
            cur = _relative_path(rel).parent
            while cur.parts:
                key = cur.as_posix()
                if key not in parents:
                    parents[key] = self.path(key).exists()
                cur = cur.parent
        return parents

    def _restore_snapshot(self, receipt: dict[str, Any]) -> None:
        files_before: dict[str, dict[str, Any]] = receipt.get("files_before", {})
        for rel, snap in files_before.items():
            target = self._regular_or_absent(rel)
            if snap.get("exists"):
                raw = base64.b64decode(snap["data_b64"].encode("ascii"))
                self._atomic_write(rel, raw, mode=int(snap.get("mode", 0o644)))
            else:
                target.unlink(missing_ok=True)

        # Clean up empty directories that did not exist prior to install (deepest first).
        parents_before: dict[str, bool] = receipt.get("parents_before", {})
        for parent_rel in sorted(parents_before, key=lambda p: len(PurePosixPath(p).parts), reverse=True):
            if parents_before[parent_rel]:
                continue
            directory = self.path(parent_rel)
            try:
                if directory.is_dir() and not directory.is_symlink():
                    directory.rmdir()
            except OSError:
                pass

    def _run_mkinitcpio(self) -> None:
        if self.testing:
            override = os.environ.get("KANSO_PLYMOUTH_TEST_MKINITCPIO")
            if not override:
                return
            subprocess.run([override, "-P"], check=True)
            return

        mkinitcpio_bin = shutil.which("mkinitcpio")
        if not mkinitcpio_bin:
            raise SetupError("mkinitcpio is not installed")
        subprocess.run([mkinitcpio_bin, "-P"], check=True)

    def _run_grub_mkconfig(self) -> None:
        if self.testing:
            override = os.environ.get("KANSO_PLYMOUTH_TEST_GRUB_MKCONFIG")
            if not override:
                return
            grub_cfg = self._regular_or_absent(GRUB_CFG_REL)
            self._ensure_parent_dirs(GRUB_CFG_REL)
            subprocess.run([override, "-o", str(grub_cfg)], check=True)
            return

        grub_mkconfig = shutil.which("grub-mkconfig")
        grub_check = shutil.which("grub-script-check")
        if not grub_mkconfig or not grub_check:
            raise SetupError("grub-mkconfig and grub-script-check are required to regenerate GRUB config")
        with tempfile.TemporaryDirectory(prefix="kanso-grub-") as tmp_dir:
            staged = Path(tmp_dir) / "grub.cfg"
            subprocess.run([grub_mkconfig, "-o", str(staged)], check=True)
            subprocess.run([grub_check, str(staged)], check=True)
            self._atomic_write(GRUB_CFG_REL, staged.read_bytes(), mode=0o600)

    def _remove_receipt_dir(self) -> None:
        receipt_path = self._regular_or_absent(RECEIPT_REL)
        receipt_path.unlink(missing_ok=True)
        state_dir = self.path(STATE_DIR_REL)
        try:
            if state_dir.is_dir() and not state_dir.is_symlink():
                state_dir.rmdir()
        except OSError:
            pass

    def status_data(self) -> dict[str, Any]:
        theme_present = all(self.path(f"{THEME_TARGET_REL}/{f}").is_file() for f in REQUIRED_THEME_FILES)
        plymouth_path = self.path(PLYMOUTH_CONF_REL)
        plymouth_info: dict[str, str | None] = {"theme": None, "show_delay": None}
        if plymouth_path.is_file() and not plymouth_path.is_symlink():
            plymouth_info = inspect_plymouthd_conf(plymouth_path.read_text(encoding="utf-8"))
        plymouth_ok = plymouth_info["theme"] == THEME_NAME and plymouth_info["show_delay"] == "0"

        mkinit_path = self.path(MKINITCPIO_CONF_REL)
        mkinit_exists = mkinit_path.is_file() and not mkinit_path.is_symlink()
        mkinit_ok = has_plymouth_hook(mkinit_path.read_text(encoding="utf-8")) if mkinit_exists else None

        grub_path = self.path(GRUB_DEFAULT_REL)
        grub_exists = grub_path.is_file() and not grub_path.is_symlink()
        grub_ok = grub_has_quiet_splash(grub_path.read_text(encoding="utf-8")) if grub_exists else None

        limine_paths = self._discover_limine_configs()
        limine_status: dict[str, bool] = {}
        for rel in limine_paths:
            limine_status[f"/{rel}"] = limine_has_quiet_splash(self.path(rel).read_text(encoding="utf-8"))

        receipt = self._read_receipt()
        receipt_phase = receipt.get("phase") if receipt else None

        checks = [theme_present, plymouth_ok]
        if mkinit_ok is not None:
            checks.append(mkinit_ok)
        if grub_ok is not None:
            checks.append(grub_ok)
        if limine_status:
            checks.extend(limine_status.values())

        if all(checks):
            state = "installed"
        elif any(checks) or receipt_phase is not None:
            state = "partial"
        else:
            state = "not-installed"

        return {
            "state": state,
            "root": str(self.root),
            "theme": THEME_NAME,
            "theme_installed": theme_present,
            "plymouthd_conf": {
                "path": f"/{PLYMOUTH_CONF_REL}",
                "theme": plymouth_info["theme"],
                "show_delay": plymouth_info["show_delay"],
                "configured": plymouth_ok,
            },
            "mkinitcpio": {
                "present": mkinit_exists,
                "plymouth_hook": mkinit_ok,
            },
            "grub": {
                "present": grub_exists,
                "quiet_splash": grub_ok,
            },
            "limine": limine_status,
            "receipt": {
                "present": receipt is not None,
                "phase": receipt_phase,
            },
        }

    def status(self, *, as_json: bool = False) -> int:
        data = self.status_data()
        if as_json:
            print(json.dumps(data, indent=2, sort_keys=True))
            return 0
        print("Kanso OS Plymouth boot splash status")
        print(f"  State: {data['state']}")
        print(f"  Theme files (/{THEME_TARGET_REL}): {'installed' if data['theme_installed'] else 'missing'}")
        pconf = data["plymouthd_conf"]
        print(f"  plymouthd.conf: Theme={pconf['theme'] or 'unset'}, ShowDelay={pconf['show_delay'] or 'unset'}")
        if data["mkinitcpio"]["present"]:
            print(f"  mkinitcpio plymouth hook: {'enabled' if data['mkinitcpio']['plymouth_hook'] else 'not enabled'}")
        else:
            print("  mkinitcpio.conf: not present")
        if data["grub"]["present"]:
            print(f"  GRUB quiet splash: {'enabled' if data['grub']['quiet_splash'] else 'not enabled'}")
        if data["limine"]:
            for lpath, ok in data["limine"].items():
                print(f"  Limine ({lpath}) quiet splash: {'enabled' if ok else 'not enabled'}")
        if data["receipt"]["present"]:
            print(f"  Receipt: present (phase={data['receipt']['phase']})")
        else:
            print("  Receipt: none")
        return 0

    def install(self, *, dry_run: bool = False) -> int:
        if not dry_run:
            self._require_root()
        sources = self._load_theme_sources()

        # Stage all config transforms before mutating any file.
        planned_writes: dict[str, bytes] = dict(sources)
        mkinit_changed = False
        grub_changed = False

        plymouth_path = self._regular_or_absent(PLYMOUTH_CONF_REL)
        old_plymouth = plymouth_path.read_text(encoding="utf-8") if plymouth_path.exists() else None
        new_plymouth = configure_plymouthd_conf(old_plymouth)
        planned_writes[PLYMOUTH_CONF_REL] = new_plymouth.encode("utf-8")

        mkinit_path = self._regular_or_absent(MKINITCPIO_CONF_REL)
        if mkinit_path.exists():
            old_mkinit = mkinit_path.read_text(encoding="utf-8")
            new_mkinit = add_plymouth_hook(old_mkinit)
            if new_mkinit != old_mkinit:
                mkinit_changed = True
                planned_writes[MKINITCPIO_CONF_REL] = new_mkinit.encode("utf-8")

        grub_path = self._regular_or_absent(GRUB_DEFAULT_REL)
        if grub_path.exists():
            old_grub = grub_path.read_text(encoding="utf-8")
            new_grub = ensure_grub_quiet_splash(old_grub)
            if new_grub != old_grub:
                grub_changed = True
                planned_writes[GRUB_DEFAULT_REL] = new_grub.encode("utf-8")

        limine_rels = self._discover_limine_configs()
        for rel in limine_rels:
            old_limine = self.path(rel).read_text(encoding="utf-8")
            new_limine = ensure_limine_quiet_splash(old_limine)
            if new_limine != old_limine:
                planned_writes[rel] = new_limine.encode("utf-8")

        if dry_run:
            print("Dry run: no files were modified.")
            print(f"  Install {len(sources)} theme files into /{THEME_TARGET_REL}")
            print(f"  Configure /{PLYMOUTH_CONF_REL} (Theme={THEME_NAME}, ShowDelay=0)")
            if mkinit_changed:
                print(f"  Update /{MKINITCPIO_CONF_REL} (add plymouth hook) and rebuild initramfs")
            if grub_changed:
                print(f"  Update /{GRUB_DEFAULT_REL} (add quiet splash) and regenerate /{GRUB_CFG_REL}")
            for rel in limine_rels:
                if rel in planned_writes:
                    print(f"  Update /{rel} (add quiet splash)")
            return 0

        lock_fd = self._acquire_lock()
        try:
            existing_receipt = self._read_receipt()
            if existing_receipt is not None and existing_receipt.get("phase") != "installed":
                raise SetupError("An interrupted Plymouth setup receipt exists; run rollback before retrying")

            # Check if anything actually needs writing on disk (idempotent fast path).
            changed_writes: dict[str, bytes] = {}
            for rel, payload in planned_writes.items():
                target = self._regular_or_absent(rel)
                if not target.exists() or target.read_bytes() != payload:
                    changed_writes[rel] = payload

            if existing_receipt is not None and not changed_writes:
                print("Kanso OS Plymouth boot splash is already installed and up to date.")
                return 0

            # Preserve original pre-install snapshots when refreshing an existing installation.
            if existing_receipt is not None:
                files_before = dict(existing_receipt["files_before"])
                parents_before = dict(existing_receipt["parents_before"])
                for rel in planned_writes:
                    if rel not in files_before:
                        files_before[rel] = self._snapshot_file(rel)
                for parent, existed in self._parent_existence(planned_writes).items():
                    parents_before.setdefault(parent, existed)
            else:
                files_before = {rel: self._snapshot_file(rel) for rel in planned_writes}
                parents_before = self._parent_existence(planned_writes)

            receipt: dict[str, Any] = {
                "schema_version": RECEIPT_SCHEMA,
                "phase": "preparing",
                "theme": THEME_NAME,
                "installed_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                "files_before": files_before,
                "parents_before": parents_before,
                "managed_digests": {rel: _sha256(data) for rel, data in planned_writes.items()},
            }
            self._write_receipt(receipt)

            theme_updated = any(rel.startswith(f"{THEME_TARGET_REL}/") for rel in changed_writes)
            try:
                for rel, payload in changed_writes.items():
                    self._atomic_write(rel, payload, mode=0o644)

                if mkinit_changed or (theme_updated and mkinit_path.exists()):
                    self._run_mkinitcpio()
                if grub_changed:
                    self._run_grub_mkconfig()

                receipt["phase"] = "installed"
                self._write_receipt(receipt)
                print(f"Installed Kanso OS zero-delay Plymouth boot splash (Theme={THEME_NAME}, ShowDelay=0).")
                return 0
            except Exception as exc:
                try:
                    self._restore_snapshot(receipt)
                    if existing_receipt is not None:
                        self._write_receipt(existing_receipt)
                    else:
                        self._remove_receipt_dir()
                except Exception as recovery_exc:
                    raise SetupError(
                        f"Install failed ({exc}); rollback also encountered an error ({recovery_exc})"
                    ) from exc
                raise SetupError(f"Install failed and previous state was restored: {exc}") from exc
        finally:
            os.close(lock_fd)

    def rollback(self, *, dry_run: bool = False) -> int:
        if not dry_run:
            self._require_root()
        receipt = self._read_receipt()
        if receipt is None:
            raise SetupError("No Kanso Plymouth setup receipt found to roll back")

        if dry_run:
            print("Dry run: would restore pre-install state from receipt:")
            for rel, snap in sorted(receipt.get("files_before", {}).items()):
                action = "restore" if snap.get("exists") else "remove"
                print(f"  {action} /{rel}")
            return 0

        lock_fd = self._acquire_lock()
        try:
            receipt = self._read_receipt()
            if receipt is None:
                raise SetupError("No Kanso Plymouth setup receipt found to roll back")

            mkinit_before = (
                self.path(MKINITCPIO_CONF_REL).read_bytes()
                if self.path(MKINITCPIO_CONF_REL).is_file()
                else None
            )
            grub_before = (
                self.path(GRUB_DEFAULT_REL).read_bytes()
                if self.path(GRUB_DEFAULT_REL).is_file()
                else None
            )

            self._restore_snapshot(receipt)

            mkinit_after = (
                self.path(MKINITCPIO_CONF_REL).read_bytes()
                if self.path(MKINITCPIO_CONF_REL).is_file()
                else None
            )
            grub_after = (
                self.path(GRUB_DEFAULT_REL).read_bytes()
                if self.path(GRUB_DEFAULT_REL).is_file()
                else None
            )

            if mkinit_before != mkinit_after and mkinit_after is not None:
                self._run_mkinitcpio()
            if grub_before != grub_after and grub_after is not None:
                self._run_grub_mkconfig()

            self._remove_receipt_dir()
            print("Rolled back Kanso OS Plymouth boot splash and restored pre-install configuration.")
            return 0
        finally:
            os.close(lock_fd)

    def remove(self, *, dry_run: bool = False) -> int:
        if not dry_run:
            self._require_root()

        receipt = self._read_receipt()
        if receipt is not None:
            return self.rollback(dry_run=dry_run)

        # Receiptless cleanup (e.g., package-installed or partial state).
        removals: list[str] = []
        for filename in REQUIRED_THEME_FILES:
            rel = f"{THEME_TARGET_REL}/{filename}"
            if self._regular_or_absent(rel).exists():
                removals.append(rel)

        writes: dict[str, bytes] = {}
        mkinit_changed = False
        grub_changed = False

        plymouth_path = self._regular_or_absent(PLYMOUTH_CONF_REL)
        if plymouth_path.exists():
            old_p = plymouth_path.read_text(encoding="utf-8")
            new_p = clear_plymouthd_conf(old_p)
            if new_p != old_p:
                writes[PLYMOUTH_CONF_REL] = new_p.encode("utf-8")

        mkinit_path = self._regular_or_absent(MKINITCPIO_CONF_REL)
        if mkinit_path.exists():
            old_m = mkinit_path.read_text(encoding="utf-8")
            new_m = remove_plymouth_hook(old_m)
            if new_m != old_m:
                mkinit_changed = True
                writes[MKINITCPIO_CONF_REL] = new_m.encode("utf-8")

        grub_path = self._regular_or_absent(GRUB_DEFAULT_REL)
        if grub_path.exists():
            old_g = grub_path.read_text(encoding="utf-8")
            new_g = remove_grub_splash(old_g)
            if new_g != old_g:
                grub_changed = True
                writes[GRUB_DEFAULT_REL] = new_g.encode("utf-8")

        for rel in self._discover_limine_configs():
            old_l = self.path(rel).read_text(encoding="utf-8")
            new_l = remove_limine_splash(old_l)
            if new_l != old_l:
                writes[rel] = new_l.encode("utf-8")

        if not removals and not writes:
            print("Kanso OS Plymouth boot splash is not installed; nothing to remove.")
            return 0

        if dry_run:
            print("Dry run: would remove Kanso Plymouth integration:")
            for rel in removals:
                print(f"  remove /{rel}")
            for rel in writes:
                print(f"  update /{rel}")
            return 0

        lock_fd = self._acquire_lock()
        try:
            for rel in removals:
                self._regular_or_absent(rel).unlink(missing_ok=True)
            theme_dir = self.path(THEME_TARGET_REL)
            try:
                if theme_dir.is_dir() and not theme_dir.is_symlink():
                    theme_dir.rmdir()
            except OSError:
                pass

            for rel, payload in writes.items():
                self._atomic_write(rel, payload, mode=0o644)

            if mkinit_changed:
                self._run_mkinitcpio()
            if grub_changed:
                self._run_grub_mkconfig()

            print("Removed Kanso OS Plymouth boot splash integration.")
            return 0
        finally:
            os.close(lock_fd)


def make_parser() -> argparse.ArgumentParser:
    def add_common_flags(target: argparse.ArgumentParser, *, suppress_defaults: bool) -> None:
        default_root = argparse.SUPPRESS if suppress_defaults else None
        default_source = argparse.SUPPRESS if suppress_defaults else DEFAULT_THEME_SOURCE
        default_bool = argparse.SUPPRESS if suppress_defaults else False
        target.add_argument(
            "--test-root",
            type=Path,
            default=default_root,
            help="Operate inside an isolated test root directory (never touches host /).",
        )
        target.add_argument(
            "--source-dir",
            type=Path,
            default=default_source,
            help=argparse.SUPPRESS,
        )
        target.add_argument(
            "--dry-run",
            action="store_true",
            default=default_bool,
            help="Preview planned changes without writing files.",
        )
        target.add_argument(
            "--json",
            action="store_true",
            default=default_bool,
            help="Output machine-readable JSON (for status).",
        )

    parser = argparse.ArgumentParser(
        description="Install, inspect, remove, or roll back the zero-delay Kanso OS Plymouth boot splash.",
    )
    add_common_flags(parser, suppress_defaults=False)

    sub_common = argparse.ArgumentParser(add_help=False)
    add_common_flags(sub_common, suppress_defaults=True)

    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("status", parents=[sub_common], help="Inspect current Kanso Plymouth integration status")
    sub.add_parser("install", parents=[sub_common], help="Atomically install Kanso Plymouth theme & boot integration")
    sub.add_parser("remove", parents=[sub_common], help="Cleanly remove Kanso Plymouth theme & boot integration")
    sub.add_parser("rollback", parents=[sub_common], help="Restore exact pre-install state from receipt")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = make_parser()
    args = parser.parse_args(argv)
    testing = args.test_root is not None
    root = args.test_root if testing else Path("/")
    setup = PlymouthSetup(root, testing=testing, source_dir=args.source_dir)

    if args.action == "status":
        return setup.status(as_json=args.json)
    if args.action == "install":
        return setup.install(dry_run=args.dry_run)
    if args.action == "remove":
        return setup.remove(dry_run=args.dry_run)
    return setup.rollback(dry_run=args.dry_run)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SetupError as exc:
        print(f"plymouth setup: {exc}", file=sys.stderr)
        raise SystemExit(1)
