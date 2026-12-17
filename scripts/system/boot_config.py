#!/usr/bin/env python3
"""Conservative boot and kernel config transforms for system setup helpers."""

from __future__ import annotations

import argparse
import re
import shlex
import sys
from pathlib import Path


class ConfigError(Exception):
    pass


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc


def remove_plymouth_hooks(text: str) -> str:
    """Remove only the plymouth hook from mkinitcpio HOOKS=(...), preserving all other hooks."""
    lines = text.splitlines(keepends=True)
    matches: list[tuple[int, re.Match[str]]] = []
    pattern = re.compile(r"^([ \t]*HOOKS[ \t]*=[ \t]*)\(([^()\n]*)\)([ \t]*(?:#.*)?)$")
    for index, line in enumerate(lines):
        body = line.rstrip("\r\n")
        match = pattern.match(body)
        if match:
            matches.append((index, match))
        elif re.match(r"^[ \t]*HOOKS[ \t]*=", body):
            raise ConfigError("HOOKS uses syntax this helper will not rewrite safely")

    if len(matches) != 1:
        raise ConfigError(f"expected one simple active HOOKS assignment; found {len(matches)}")

    index, match = matches[0]
    try:
        hooks = shlex.split(match.group(2), comments=False, posix=True)
    except ValueError as exc:
        raise ConfigError(f"cannot parse HOOKS: {exc}") from exc
    if any(not re.fullmatch(r"[A-Za-z0-9_-]+", hook) for hook in hooks):
        raise ConfigError("HOOKS contains shell syntax; refusing to alter it")
    if "plymouth" not in hooks:
        return text

    remaining = [hook for hook in hooks if hook != "plymouth"]
    ending = "\r\n" if lines[index].endswith("\r\n") else "\n" if lines[index].endswith("\n") else ""
    lines[index] = f"{match.group(1)}({' '.join(remaining)}){match.group(3)}{ending}"
    return "".join(lines)


def _match_grub_cmdline(lines: list[str]) -> tuple[int, re.Match[str], list[str]]:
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
            raise ConfigError("GRUB_CMDLINE_LINUX_DEFAULT uses unsupported quoting")

    if len(matches) != 1:
        raise ConfigError(
            "expected one quoted active GRUB_CMDLINE_LINUX_DEFAULT assignment; "
            f"found {len(matches)}"
        )

    index, match = matches[0]
    try:
        args = shlex.split(match.group(3), comments=False, posix=True)
    except ValueError as exc:
        raise ConfigError(f"cannot parse GRUB kernel arguments: {exc}") from exc
    return index, match, args


def _replace_grub_cmdline(lines: list[str], index: int, match: re.Match[str], args: list[str]) -> str:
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


def remove_grub_plymouth(text: str) -> str:
    """Remove Plymouth splash option and zen-transition GRUB background while keeping all other args."""
    lines = text.splitlines(keepends=True)
    index, match, args = _match_grub_cmdline(lines)
    updated_args = [arg for arg in args if arg != "splash"]
    if updated_args != args:
        text = _replace_grub_cmdline(lines, index, match, updated_args)

    # Remove GRUB_BACKGROUND only if it points at the managed zen-transition theme.
    filtered: list[str] = []
    bg_pattern = re.compile(
        r'^[ \t]*GRUB_BACKGROUND[ \t]*=[ \t]*["\']?/usr/share/plymouth/themes/zen-transition/[^"\'\n]+["\']?[ \t]*(?:#.*)?$'
    )
    for line in text.splitlines(keepends=True):
        if bg_pattern.match(line.rstrip("\r\n")):
            continue
        filtered.append(line)
    return "".join(filtered)


def disable_zswap_grub(text: str) -> str:
    """Ensure zswap.enabled=0 is present in GRUB_CMDLINE_LINUX_DEFAULT."""
    lines = text.splitlines(keepends=True)
    index, match, args = _match_grub_cmdline(lines)
    filtered = [arg for arg in args if not arg.startswith("zswap.enabled=")]
    desired = filtered + ["zswap.enabled=0"]
    if desired == args:
        return text
    return _replace_grub_cmdline(lines, index, match, desired)


def restore_zswap_grub(text: str) -> str:
    """Remove zswap.enabled=0 from GRUB_CMDLINE_LINUX_DEFAULT."""
    lines = text.splitlines(keepends=True)
    index, match, args = _match_grub_cmdline(lines)
    filtered = [arg for arg in args if arg != "zswap.enabled=0"]
    if filtered == args:
        return text
    return _replace_grub_cmdline(lines, index, match, filtered)


def clear_plymouth_theme(text: str) -> str:
    """Remove Theme=zen-transition from plymouthd.conf without disturbing other settings."""
    out: list[str] = []
    section = ""
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        section_match = re.match(r"^[ \t]*\[([^]\r\n]+)\][ \t]*(?:#.*)?$", body)
        if section_match:
            section = section_match.group(1).strip()
        if section == "Daemon" and re.match(r"^[ \t]*Theme[ \t]*=[ \t]*['\"]?zen-transition['\"]?[ \t]*(?:#.*)?$", body):
            continue
        out.append(line)
    return "".join(out)


def preset_outputs(path: Path) -> list[Path]:
    text = read_text(path)
    presets: list[str] | None = None
    output_values: dict[tuple[str, str], str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        presets_match = re.match(r"^PRESETS[ \t]*=[ \t]*\((.*)\)[ \t]*(?:#.*)?$", line)
        if presets_match:
            if presets is not None:
                raise ConfigError(f"{path}: duplicate PRESETS assignment")
            try:
                presets = shlex.split(presets_match.group(1), comments=False, posix=True)
            except ValueError as exc:
                raise ConfigError(f"{path}: invalid PRESETS array: {exc}") from exc
            continue
        output_match = re.match(
            r"^([A-Za-z][A-Za-z0-9_-]*)_(image|uki)[ \t]*=[ \t]*(.+?)[ \t]*(?:#.*)?$",
            line,
        )
        if output_match:
            key = (output_match.group(1), output_match.group(2))
            if key in output_values:
                raise ConfigError(f"{path}: duplicate output assignment for {key[0]}_{key[1]}")
            try:
                values = shlex.split(output_match.group(3), comments=False, posix=True)
            except ValueError as exc:
                raise ConfigError(f"{path}: invalid output assignment: {exc}") from exc
            if len(values) != 1:
                raise ConfigError(f"{path}: expected one static output path")
            value = values[0]
            if not re.fullmatch(r"/[A-Za-z0-9._/-]+", value):
                raise ConfigError(f"{path}: output must be a literal path")
            if any(part in (".", "..") for part in Path(value).parts):
                raise ConfigError(f"{path}: output contains a dot path component")
            output_values[key] = value

    if not presets or any(not re.fullmatch(r"[A-Za-z0-9_-]+", name) for name in presets):
        raise ConfigError(f"{path}: PRESETS must be a static, non-empty array")
    if len(set(presets)) != len(presets):
        raise ConfigError(f"{path}: PRESETS contains duplicate names")

    results: list[Path] = []
    for name in presets:
        matches: list[str] = []
        for suffix in ("image", "uki"):
            value = output_values.get((name, suffix), output_values.get(("ALL", suffix)))
            if value is not None:
                matches.append(value)
        if len(matches) != 1:
            raise ConfigError(f"{path}: preset {name} must have exactly one static image or UKI output")
        output = Path(matches[0])
        if not output.is_absolute() or output.as_posix().startswith("/boot/../") or not output.as_posix().startswith("/boot/"):
            raise ConfigError(f"{path}: output must be under /boot: {output}")
        if ".." in output.parts:
            raise ConfigError(f"{path}: output contains a parent-directory component: {output}")
        results.append(output)
    return results


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "operation",
        choices=(
            "remove-plymouth-hooks",
            "remove-grub-plymouth",
            "clear-plymouth-theme",
            "disable-zswap-grub",
            "restore-zswap-grub",
            "preset-images",
        ),
    )
    parser.add_argument("paths", nargs="+")
    args = parser.parse_args()
    try:
        if args.operation == "preset-images":
            for preset in args.paths:
                for output in preset_outputs(Path(preset)):
                    print(output)
            return 0
        if len(args.paths) != 1:
            raise ConfigError(f"{args.operation} accepts exactly one path")
        text = read_text(Path(args.paths[0]))
        transform = {
            "remove-plymouth-hooks": remove_plymouth_hooks,
            "remove-grub-plymouth": remove_grub_plymouth,
            "clear-plymouth-theme": clear_plymouth_theme,
            "disable-zswap-grub": disable_zswap_grub,
            "restore-zswap-grub": restore_zswap_grub,
        }[args.operation]
        sys.stdout.write(transform(text))
        return 0
    except ConfigError as exc:
        print(f"boot config: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
