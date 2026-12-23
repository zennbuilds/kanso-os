#!/usr/bin/env python3
"""Privileged Polkit package helper for Kanso Store (org.kanso_os.store.manage-packages).

Strictly enforces the curated official pacman allowlist defined in
packages/kanso-catalog.json. Never accepts arbitrary package names, pacman
flags, shell expressions, or Community AUR operations as root.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any, Callable, Sequence

REPO_ROOT = Path(__file__).resolve().parents[2]
SYSTEM_CATALOG_PATH = Path("/usr/share/kanso/catalog/kanso-catalog.json")
DEV_CATALOG_PATH = REPO_ROOT / "packages" / "kanso-catalog.json"

OFFICIAL_REPOS = frozenset({"core", "extra", "multilib", "kanso"})
VALID_PKG_RE = re.compile(r"^[a-z0-9][a-z0-9@._+-]{0,127}$")

# Core Kanso OS packages that must never be removed via the Store helper.
PROTECTED_REMOVE_PACKAGES = frozenset(
    {
        "kanso-defaults",
        "kanso-greeter",
        "kanso-material",
        "kanso-meta",
        "kanso-plymouth",
        "kanso-release",
        "kanso-settings",
        "kanso-shell",
        "kanso-themes",
    }
)

# Retired former default packages that users may opt in to removing via
# `kanso update` or Kanso Store (remove-only; never allowed for `install`).
RETIRED_DEFAULT_REMOVE_PACKAGES = frozenset(
    {
        "helix",
    }
)


class PackageHelperError(ValueError):
    """Raised when a privileged package request violates security policy."""


def resolve_catalog_path(catalog_path: Path | None = None) -> Path:
    """Resolve the trusted catalog path.

    When running as root (euid == 0), callers may never supply an untrusted
    catalog path via environment variables or CLI flags.
    """
    if catalog_path is not None:
        if os.geteuid() == 0:
            raise PackageHelperError("Overriding the catalog path is forbidden when running as root.")
        return Path(catalog_path)
    if SYSTEM_CATALOG_PATH.is_file() and not SYSTEM_CATALOG_PATH.is_symlink():
        return SYSTEM_CATALOG_PATH
    if DEV_CATALOG_PATH.is_file():
        return DEV_CATALOG_PATH
    raise PackageHelperError(
        f"Trusted Kanso Store catalog not found at {SYSTEM_CATALOG_PATH} or {DEV_CATALOG_PATH}."
    )


def _is_official_pacman_entry(entry: dict[str, Any]) -> bool:
    return (
        entry.get("lane") == "pacman-curated"
        and entry.get("update_channel") == "official_pacman"
        and entry.get("repo") in OFFICIAL_REPOS
        and entry.get("opt_in_required") is not True
    )


def _collect_entry_packages(entry: dict[str, Any], out: set[str], gpu_map: dict[str, Any] | None = None) -> None:
    if not _is_official_pacman_entry(entry):
        return
    pkg = entry.get("package")
    if isinstance(pkg, str) and VALID_PKG_RE.fullmatch(pkg):
        out.add(pkg)
    raw_gpu = entry.get("gpu_auto_select")
    candidates: dict[str, Any] = {}
    if isinstance(raw_gpu, dict):
        if isinstance(raw_gpu.get("packages"), dict):
            candidates = raw_gpu["packages"]
        else:
            candidates = raw_gpu
    elif raw_gpu is True and isinstance(gpu_map, dict):
        candidates = gpu_map
    for val in candidates.values():
        if isinstance(val, str) and VALID_PKG_RE.fullmatch(val):
            out.add(val)


def load_allowlist(catalog_path: Path | None = None) -> frozenset[str]:
    """Load the strict allowlist of curated official pacman packages."""
    path = resolve_catalog_path(catalog_path)
    try:
        with path.open("r", encoding="utf-8") as handle:
            catalog = json.load(handle)
    except (OSError, ValueError) as exc:
        raise PackageHelperError(f"Failed to load curated package catalog {path}: {exc}") from exc

    if not isinstance(catalog, dict):
        raise PackageHelperError("Curated package catalog root must be a JSON object.")

    allowed: set[str] = set()
    for item in catalog.get("items", []):
        if isinstance(item, dict):
            _collect_entry_packages(item, allowed)

    for harness in catalog.get("agent_harnesses", []):
        if not isinstance(harness, dict):
            continue
        gpu_packages = None
        gpu_cfg = harness.get("gpu_auto_select")
        if isinstance(gpu_cfg, dict) and isinstance(gpu_cfg.get("packages"), dict):
            gpu_packages = gpu_cfg["packages"]
        slots = harness.get("slots")
        if isinstance(slots, dict):
            for slot_key in ("cli", "desktop"):
                slot = slots.get(slot_key)
                if isinstance(slot, dict):
                    _collect_entry_packages(slot, allowed, gpu_map=gpu_packages)

    if not allowed:
        raise PackageHelperError("Curated official package allowlist is empty.")
    return frozenset(allowed)


def validate_packages(
    packages: Sequence[str],
    allowlist: frozenset[str],
    *,
    action: str,
) -> list[str]:
    """Validate requested package names against syntax rules and the curated allowlist."""
    if not packages:
        raise PackageHelperError(f"Action '{action}' requires at least one curated package name.")
    validated: list[str] = []
    seen: set[str] = set()
    for raw in packages:
        if not isinstance(raw, str) or not raw:
            raise PackageHelperError("Package name must be a non-empty string.")
        if raw.startswith("-"):
            raise PackageHelperError(f"Flags are forbidden in package arguments: {raw!r}")
        if not VALID_PKG_RE.fullmatch(raw):
            raise PackageHelperError(f"Invalid package name syntax: {raw!r}")
        allowed_for_action = (
            allowlist | RETIRED_DEFAULT_REMOVE_PACKAGES if action == "remove" else allowlist
        )
        if raw not in allowed_for_action:
            raise PackageHelperError(
                f"Package {raw!r} is not in the curated official Kanso Store allowlist "
                "(arbitrary packages and Community AUR packages are refused as root)."
            )
        if action == "remove" and raw in PROTECTED_REMOVE_PACKAGES:
            raise PackageHelperError(f"Refusing to remove protected Kanso OS system package {raw!r}.")
        if raw not in seen:
            seen.add(raw)
            validated.append(raw)
    return validated


def build_pacman_argv(action: str, packages: Sequence[str] = ()) -> list[str]:
    """Build explicit literal pacman argv arrays with no shell interpolation."""
    if action == "install":
        return ["pacman", "-S", "--needed", "--noconfirm", "--", *packages]
    if action == "remove":
        return ["pacman", "-Rs", "--noconfirm", "--", *packages]
    if action == "update-official":
        if packages:
            raise PackageHelperError("update-official does not accept package arguments.")
        return ["pacman", "-Syu", "--noconfirm"]
    raise PackageHelperError(f"Unsupported privileged package action: {action!r}")


def _default_runner(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(argv),
        text=True,
        capture_output=True,
        check=False,
        env={**os.environ, "LC_ALL": "C"},
    )


def _create_btrfs_pre_snapshot(
    runner: Callable[[Sequence[str]], subprocess.CompletedProcess[str]],
    which: Callable[[str], str | None],
) -> dict[str, Any]:
    """Create a pre-update snapper snapshot and sync Limine boot entries if available."""
    if not which("snapper"):
        return {"created": False, "tool": None, "detail": "snapper not installed"}
    check_cfg = runner(["snapper", "--no-dbus", "-c", "root", "get-config"])
    if check_cfg.returncode != 0:
        return {"created": False, "tool": "snapper", "detail": "snapper root config unavailable"}
    snap = runner(
        [
            "snapper",
            "--no-dbus",
            "-c",
            "root",
            "create",
            "--type",
            "single",
            "--cleanup-algorithm",
            "number",
            "--print-number",
            "--description",
            "Kanso OS pre-update snapshot",
        ]
    )
    if snap.returncode != 0:
        return {
            "created": False,
            "tool": "snapper",
            "detail": (snap.stderr or snap.stdout or "snapshot creation failed").strip(),
        }
    snap_id = snap.stdout.strip()
    limine_synced = False
    if which("kanso-limine-snapshots"):
        sync_proc = runner(["kanso-limine-snapshots"])
        limine_synced = sync_proc.returncode == 0
    return {
        "created": True,
        "tool": "snapper",
        "snapshot_id": snap_id,
        "limine_synced": limine_synced,
        "detail": "Pre-update Btrfs snapshot created",
    }


def _pause_wkd_timer(
    runner: Callable[[Sequence[str]], subprocess.CompletedProcess[str]],
    which: Callable[[str], str | None],
) -> bool:
    """Pause archlinux-keyring-wkd-sync.timer if active so it cannot race pacman."""
    if not which("systemctl"):
        return False
    probe = runner(["systemctl", "is-active", "--quiet", "archlinux-keyring-wkd-sync.timer"])
    if probe.returncode != 0:
        return False
    runner(["systemctl", "stop", "archlinux-keyring-wkd-sync.timer"])
    return True


def _resume_wkd_timer(
    runner: Callable[[Sequence[str]], subprocess.CompletedProcess[str]],
    was_active: bool,
) -> None:
    if was_active:
        runner(["systemctl", "start", "archlinux-keyring-wkd-sync.timer"])


def _verify_and_repair_boot(
    runner: Callable[[Sequence[str]], subprocess.CompletedProcess[str]],
    which: Callable[[str], str | None],
    *,
    boot_dir: Path = Path("/boot"),
) -> dict[str, Any]:
    """Verify kernel and initramfs images after upgrade; rebuild via mkinitcpio if needed."""
    if not boot_dir.is_dir():
        return {"verified": True, "repaired": False, "issues": []}

    def _scan() -> list[str]:
        issues: list[str] = []
        kernels = sorted(boot_dir.glob("vmlinuz-*"))
        if not kernels:
            return []
        for kernel in kernels:
            suffix = kernel.name.removeprefix("vmlinuz-")
            initramfs = boot_dir / f"initramfs-{suffix}.img"
            if not initramfs.is_file() or initramfs.stat().st_size < 1024 * 1024:
                issues.append(f"initramfs-{suffix}.img missing or truncated")
        return issues

    issues = _scan()
    repaired = False
    if issues and which("mkinitcpio"):
        mk = runner(["mkinitcpio", "-P"])
        if mk.returncode == 0:
            repaired = True
            issues = _scan()
    return {"verified": len(issues) == 0, "repaired": repaired, "issues": issues}


def _run_streaming_for_helper(
    argv: Sequence[str],
    stream_cb: Callable[[str], None],
) -> subprocess.CompletedProcess[str]:
    """Run a helper command streaming merged stdout/stderr lines while capturing full output."""
    proc = subprocess.Popen(
        list(argv),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        env={**os.environ, "LC_ALL": "C"},
    )
    lines: list[str] = []
    assert proc.stdout is not None
    for raw in proc.stdout:
        lines.append(raw)
        clean = raw.strip()
        if clean:
            stream_cb(clean)
    rc = proc.wait()
    return subprocess.CompletedProcess(list(argv), rc, stdout="".join(lines), stderr="")


def execute_helper(
    argv: Sequence[str],
    *,
    catalog_path: Path | None = None,
    runner: Callable[[Sequence[str]], subprocess.CompletedProcess[str]] = _default_runner,
    which: Callable[[str], str | None] = shutil.which,
    stream_cb: Callable[[str], None] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Parse and execute a validated privileged package helper request."""
    args = list(argv)
    want_json = False
    if "--json" in args:
        want_json = True
        args = [tok for tok in args if tok != "--json"]
    if "--stream" in args:
        args = [tok for tok in args if tok != "--stream"]

    if not args:
        return 2, {
            "ok": False,
            "error": "Usage: kanso_pkg_helper.py [--json] <install|remove|update-official|allowlist> [args...]",
        }

    command = args[0]
    rest = args[1:]

    try:
        allowlist = load_allowlist(catalog_path)
    except PackageHelperError as exc:
        return 2, {"ok": False, "error": str(exc)}

    if command == "allowlist":
        if rest:
            return 2, {"ok": False, "error": "allowlist takes no additional arguments."}
        return 0, {"ok": True, "action": "allowlist", "packages": sorted(allowlist), "json": want_json}

    if command in ("install", "remove"):
        try:
            validated = validate_packages(rest, allowlist, action=command)
            pacman_argv = build_pacman_argv(command, validated)
        except PackageHelperError as exc:
            return 2, {"ok": False, "action": command, "error": str(exc)}

        proc = runner(pacman_argv)
        ok = proc.returncode == 0
        payload: dict[str, Any] = {
            "ok": ok,
            "action": command,
            "packages": validated,
            "argv": pacman_argv,
            "returncode": proc.returncode,
            "stdout": proc.stdout,
            "stderr": proc.stderr,
        }
        if not ok:
            payload["error"] = (proc.stderr or proc.stdout or f"pacman exited with code {proc.returncode}").strip()
        return (0 if ok else (proc.returncode or 1)), payload

    if command == "update-official":
        with_snapshot = False
        unknown: list[str] = []
        for token in rest:
            if token == "--snapshot":
                with_snapshot = True
            else:
                unknown.append(token)
        if unknown:
            return 2, {
                "ok": False,
                "action": "update-official",
                "error": (
                    f"Unsupported arguments for update-official: {unknown!r}. "
                    "Community AUR flags and arbitrary arguments are forbidden."
                ),
            }

        snapshot_info: dict[str, Any] | None = None
        if with_snapshot:
            snapshot_info = _create_btrfs_pre_snapshot(runner, which)

        wkd_paused = _pause_wkd_timer(runner, which)
        keyring_updated: list[str] = []
        pacman_argv = build_pacman_argv("update-official")
        try:
            # Keyring-first phased upgrade prevents GPG signature failures across long upgrade spans.
            if which("checkupdates"):
                cu = runner(["checkupdates", "--nocolor"])
                if cu.returncode == 0 and cu.stdout:
                    pending_names = {line.split()[0] for line in cu.stdout.splitlines() if line.strip()}
                    keyrings = sorted(pending_names & {"archlinux-keyring", "kanso-release"})
                    if keyrings:
                        kr_proc = runner(["pacman", "-Sy", "--needed", "--noconfirm", "--", *keyrings])
                        if kr_proc.returncode == 0:
                            keyring_updated = keyrings

            exec_argv = (
                ["systemd-run", "--scope", "--quiet", "--unit=kanso-os-update", "--", *pacman_argv]
                if which("systemd-run") and Path("/run/systemd/system").is_dir()
                else pacman_argv
            )
            proc = runner(exec_argv) if not stream_cb else _run_streaming_for_helper(exec_argv, stream_cb)
        finally:
            _resume_wkd_timer(runner, wkd_paused)

        ok = proc.returncode == 0
        boot_health = _verify_and_repair_boot(runner, which) if ok else {"verified": True, "repaired": False, "issues": []}
        if ok and not boot_health["verified"]:
            ok = False
        payload = {
            "ok": ok,
            "action": "update-official",
            "channel": "official_pacman",
            "snapshot": snapshot_info,
            "keyring_updated": keyring_updated,
            "boot_health": boot_health,
            "argv": pacman_argv,
            "returncode": proc.returncode,
            "stdout": proc.stdout,
            "stderr": proc.stderr,
        }
        if not ok:
            if boot_health["issues"]:
                payload["error"] = "Boot verification failed: " + "; ".join(boot_health["issues"])
            else:
                payload["error"] = (proc.stderr or proc.stdout or f"pacman exited with code {proc.returncode}").strip()
        return (0 if ok else (proc.returncode or 1)), payload

    return 2, {
        "ok": False,
        "error": (
            f"Unsupported command {command!r}. Allowed commands: "
            "install, remove, update-official, allowlist (AUR commands are strictly forbidden as root)."
        ),
    }


def main(argv: Sequence[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    want_json = "--json" in raw
    want_stream = "--stream" in raw

    def _emit_line(line: str) -> None:
        print(json.dumps({"event": "line", "line": line}), flush=True)

    code, payload = execute_helper(raw, stream_cb=_emit_line if want_stream else None)
    payload.pop("json", None)
    if want_stream:
        print(json.dumps({"event": "result", "payload": payload}), flush=True)
    elif want_json:
        print(json.dumps(payload, indent=2))
    else:
        if payload.get("ok"):
            if payload.get("action") == "allowlist":
                for pkg in payload.get("packages", []):
                    print(pkg)
            else:
                out = (payload.get("stdout") or "").strip()
                if out:
                    print(out)
        else:
            print(payload.get("error", "Package helper failed."), file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
