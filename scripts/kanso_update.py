#!/usr/bin/env python3
"""Transactional, crash-resilient system update orchestrator for Kanso OS.

Coordinates:
  1. Single-instance lock (flock) so CLI, Store, and terminal updates never race.
  2. Pre-flight safety checks: root & /boot free space, battery/AC level,
     pacman DB lock liveness (active process vs stale lock), and signed [kanso]
     repository policy.
  3. Atomic transaction journal (~/.local/state/kanso/update-journal.json)
     recording phase progress, pre-update Btrfs snapshot ID, and recovery info.
  4. Privileged official package upgrade via Polkit (kanso_pkg_helper.py):
     pre-update Btrfs snapshot + Limine snapshot entry, WKD keyring-timer pause,
     keyring-first phased upgrade, systemd-run --scope survival, and post-update
     /boot kernel/initramfs verification with automatic mkinitcpio recovery.
  5. Idempotent post-update user migrations (kanso_migrations.py), reboot
     detection, and clean user-service reload.
"""
from __future__ import annotations

import argparse
import configparser
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import uuid
from typing import Any, Callable, Sequence

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import kanso_migrations  # noqa: E402
import project_metadata  # noqa: E402
from settings_backend import atomic_write  # noqa: E402

MIN_ROOT_FREE_BYTES = 5 * 1024 * 1024 * 1024  # 5 GiB hard minimum on /
WARN_ROOT_FREE_BYTES = 10 * 1024 * 1024 * 1024  # 10 GiB recommended on /
MIN_BOOT_FREE_BYTES = 150 * 1024 * 1024  # 150 MiB minimum on /boot
MIN_BATTERY_PCT = 15

KEYRING_PACKAGES = frozenset({"archlinux-keyring", "kanso-release"})
REBOOT_CRITICAL_PREFIXES = (
    "linux",
    "systemd",
    "glibc",
    "mesa",
    "nvidia",
    "hyprland",
    "intel-ucode",
    "amd-ucode",
    "wayland",
)


@dataclass(frozen=True)
class RetiredDefaultPackage:
    package: str
    since_version: str
    reason: str


# Former default packages dropped from kanso-meta. Offered for optional removal
# (default: Keep) ONLY when pacman confirms they were installed as dependencies
# and nothing else requires them (`pacman -Qtdq`).
RETIRED_DEFAULT_PACKAGES: tuple[RetiredDefaultPackage, ...] = (
    RetiredDefaultPackage(
        package="helix",
        since_version="0.1.1",
        reason="Replaced by Neovim as the default terminal editor",
    ),
)


@dataclass(frozen=True)
class PreflightCheck:
    name: str
    status: str  # "ok" | "warn" | "fail"
    detail: str
    remediation: str = ""


@dataclass
class PreflightReport:
    ok: bool
    checks: list[PreflightCheck] = field(default_factory=list)
    root_free_bytes: int | None = None
    boot_free_bytes: int | None = None
    battery_pct: int | None = None
    on_ac_power: bool | None = None


def _fmt_bytes(num: int) -> str:
    value = float(num)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024.0 or unit == "TiB":
            return f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{num} B"


def _detect_battery(power_supply_root: Path = Path("/sys/class/power_supply")) -> tuple[int | None, bool | None]:
    """Return (lowest_battery_pct, on_ac_power); (None, None) on desktops."""
    if not power_supply_root.is_dir():
        return None, None
    capacities: list[int] = []
    on_ac: bool | None = None
    for entry in sorted(power_supply_root.iterdir()):
        type_file = entry / "type"
        if not type_file.is_file():
            continue
        kind = type_file.read_text(encoding="utf-8", errors="ignore").strip().lower()
        if kind == "mains":
            online = entry / "online"
            if online.is_file():
                on_ac = online.read_text(encoding="utf-8", errors="ignore").strip() == "1"
        elif kind == "battery":
            cap_file = entry / "capacity"
            status_file = entry / "status"
            if cap_file.is_file():
                try:
                    capacities.append(int(cap_file.read_text(encoding="utf-8", errors="ignore").strip()))
                except ValueError:
                    pass
            if status_file.is_file() and on_ac is None:
                st = status_file.read_text(encoding="utf-8", errors="ignore").strip().lower()
                if st in ("charging", "full", "not charging"):
                    on_ac = True
                elif st == "discharging":
                    on_ac = False
    if not capacities:
        return None, on_ac
    return min(capacities), on_ac


def _pacman_lock_status(
    lock_path: Path = Path("/var/lib/pacman/db.lck"),
    proc_root: Path = Path("/proc"),
) -> tuple[str, str]:
    """Classify pacman DB lock as 'clear', 'active', or 'stale'."""
    if not lock_path.exists():
        return "clear", "No pacman database lock present."
    if proc_root.is_dir():
        for entry in proc_root.iterdir():
            if not entry.name.isdigit():
                continue
            comm = entry / "comm"
            try:
                name = comm.read_text(encoding="utf-8", errors="ignore").strip()
            except OSError:
                continue
            if name in ("pacman", "pacstrap", "yay", "paru"):
                return "active", f"Another package manager ({name}, PID {entry.name}) is currently running."
    return (
        "stale",
        f"Stale pacman lock found at {lock_path} with no running package manager.",
    )


def _check_pacman_trust(pacman_conf: Path = Path("/etc/pacman.conf")) -> PreflightCheck:
    if not pacman_conf.is_file():
        return PreflightCheck("pacman_trust", "warn", f"{pacman_conf} not found (non-Arch or dev environment).")
    parser = configparser.ConfigParser(allow_no_value=True, interpolation=None)
    try:
        parser.read(pacman_conf, encoding="utf-8")
    except configparser.Error as exc:
        return PreflightCheck("pacman_trust", "fail", f"Cannot parse {pacman_conf}: {exc}")
    if not parser.has_section("kanso"):
        return PreflightCheck(
            "pacman_trust",
            "warn",
            "[kanso] repository is not configured in /etc/pacman.conf.",
            "System updates will only check upstream Arch repositories.",
        )
    sig = parser.get("kanso", "SigLevel", fallback="").strip()
    if "Never" in sig or "TrustAll" in sig:
        return PreflightCheck(
            "pacman_trust",
            "fail",
            f"Unsafe [kanso] SigLevel in {pacman_conf}: {sig!r}.",
            "Restore 'SigLevel = Required TrustedOnly' for [kanso].",
        )
    return PreflightCheck("pacman_trust", "ok", f"[kanso] repository signature policy verified ({sig or 'default'}).")


def run_preflight(
    *,
    root_path: Path = Path("/"),
    boot_path: Path = Path("/boot"),
    lock_path: Path = Path("/var/lib/pacman/db.lck"),
    proc_root: Path = Path("/proc"),
    power_supply_root: Path = Path("/sys/class/power_supply"),
    pacman_conf: Path = Path("/etc/pacman.conf"),
    allow_low_battery: bool = False,
    disk_usage: Callable[[Path], Any] = shutil.disk_usage,
) -> PreflightReport:
    """Evaluate all safety gates before touching system packages."""
    checks: list[PreflightCheck] = []
    root_free: int | None = None
    boot_free: int | None = None

    # 1. Root filesystem free space
    try:
        root_free = int(disk_usage(root_path).free)
        if root_free < MIN_ROOT_FREE_BYTES:
            checks.append(
                PreflightCheck(
                    "disk_root",
                    "fail",
                    f"Only {_fmt_bytes(root_free)} free on {root_path} (minimum {_fmt_bytes(MIN_ROOT_FREE_BYTES)}).",
                    "Free up disk space (e.g. 'sudo pacman -Sc') before updating.",
                )
            )
        elif root_free < WARN_ROOT_FREE_BYTES:
            checks.append(
                PreflightCheck(
                    "disk_root",
                    "warn",
                    f"{_fmt_bytes(root_free)} free on {root_path} (recommended >= {_fmt_bytes(WARN_ROOT_FREE_BYTES)}).",
                )
            )
        else:
            checks.append(PreflightCheck("disk_root", "ok", f"{_fmt_bytes(root_free)} free on {root_path}."))
    except OSError as exc:
        checks.append(PreflightCheck("disk_root", "fail", f"Cannot inspect {root_path}: {exc}"))

    # 2. /boot free space (prevents truncated initramfs bricks)
    if boot_path.exists():
        try:
            boot_free = int(disk_usage(boot_path).free)
            if boot_free < MIN_BOOT_FREE_BYTES:
                checks.append(
                    PreflightCheck(
                        "disk_boot",
                        "fail",
                        f"Only {_fmt_bytes(boot_free)} free on {boot_path} (minimum {_fmt_bytes(MIN_BOOT_FREE_BYTES)}).",
                        "Free space on /boot before updating kernels or initramfs.",
                    )
                )
            else:
                checks.append(PreflightCheck("disk_boot", "ok", f"{_fmt_bytes(boot_free)} free on {boot_path}."))
        except OSError as exc:
            checks.append(PreflightCheck("disk_boot", "warn", f"Cannot inspect {boot_path}: {exc}"))

    # 3. Battery / AC power guard
    battery_pct, on_ac = _detect_battery(power_supply_root)
    if battery_pct is not None and on_ac is False and battery_pct < MIN_BATTERY_PCT:
        if allow_low_battery:
            checks.append(
                PreflightCheck(
                    "power",
                    "warn",
                    f"Battery is low ({battery_pct}%, discharging), continuing due to --allow-low-battery.",
                )
            )
        else:
            checks.append(
                PreflightCheck(
                    "power",
                    "fail",
                    f"Battery is critically low ({battery_pct}% and discharging).",
                    "Plug in AC power (or pass --allow-low-battery) to avoid interrupting kernel writes.",
                )
            )
    elif battery_pct is not None:
        state_str = "on AC" if on_ac else "on battery"
        checks.append(PreflightCheck("power", "ok", f"Battery {battery_pct}% ({state_str})."))
    else:
        checks.append(PreflightCheck("power", "ok", "Desktop power (no battery)."))

    # 4. Pacman DB lock
    lock_state, lock_detail = _pacman_lock_status(lock_path, proc_root)
    if lock_state == "clear":
        checks.append(PreflightCheck("pacman_lock", "ok", lock_detail))
    elif lock_state == "active":
        checks.append(
            PreflightCheck(
                "pacman_lock",
                "fail",
                lock_detail,
                "Wait for the active package manager operation to finish.",
            )
        )
    else:
        checks.append(
            PreflightCheck(
                "pacman_lock",
                "fail",
                lock_detail,
                f"Verify no pacman process is running, then remove {lock_path} with sudo.",
            )
        )

    # 5. Repository trust policy
    checks.append(_check_pacman_trust(pacman_conf))

    ok = all(c.status != "fail" for c in checks)
    return PreflightReport(
        ok=ok,
        checks=checks,
        root_free_bytes=root_free,
        boot_free_bytes=boot_free,
        battery_pct=battery_pct,
        on_ac_power=on_ac,
    )


def requires_reboot(updated_packages: Sequence[str], *, modules_dir: Path = Path("/usr/lib/modules")) -> bool:
    """Return True if kernel/core packages updated or running kernel modules vanished."""
    for pkg in updated_packages:
        low = pkg.lower()
        if any(low == prefix or low.startswith(prefix + "-") for prefix in REBOOT_CRITICAL_PREFIXES):
            return True
    try:
        release = os.uname().release
        if modules_dir.is_dir() and not (modules_dir / release).is_dir():
            return True
    except (AttributeError, OSError):
        pass
    return False


def verify_boot_files(
    *,
    boot_dir: Path = Path("/boot"),
    min_initramfs_bytes: int = 1024 * 1024,
) -> tuple[bool, list[str]]:
    """Verify kernel images and initramfs files in /boot are present and non-truncated."""
    issues: list[str] = []
    if not boot_dir.is_dir():
        return True, []

    kernels = sorted(boot_dir.glob("vmlinuz-*"))
    if not kernels:
        issues.append(f"No kernel image (vmlinuz-*) found in {boot_dir}.")
        return False, issues

    for kernel in kernels:
        suffix = kernel.name.removeprefix("vmlinuz-")
        if kernel.stat().st_size < 1024 * 1024:
            issues.append(f"Kernel image {kernel} appears truncated ({kernel.stat().st_size} bytes).")
        initramfs = boot_dir / f"initramfs-{suffix}.img"
        if not initramfs.is_file():
            issues.append(f"Missing initramfs image: {initramfs}")
        elif initramfs.stat().st_size < min_initramfs_bytes:
            issues.append(f"Initramfs {initramfs} appears truncated ({initramfs.stat().st_size} bytes).")

    for limine_cfg in (boot_dir / "limine.conf", boot_dir / "limine/limine.conf"):
        if limine_cfg.is_file():
            text = limine_cfg.read_text(encoding="utf-8", errors="ignore")
            if not text.strip() or "kernel_path:" not in text:
                issues.append(f"Limine configuration {limine_cfg} is missing kernel_path entries.")
    return len(issues) == 0, issues


def journal_path(state_dir: Path | None = None) -> Path:
    resolved = state_dir or (Path.home() / ".local/state/kanso")
    return resolved / "update-journal.json"


def read_journal(state_dir: Path | None = None) -> dict[str, Any] | None:
    path = journal_path(state_dir)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def write_journal(data: dict[str, Any], state_dir: Path | None = None) -> Path:
    path = journal_path(state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {**data, "updated_at": datetime.now(timezone.utc).isoformat()}
    atomic_write(path, json.dumps(data, indent=2, sort_keys=True) + "\n")
    return path


def _pause_hyprland_autoreload(runner: Callable[[Sequence[str]], Any]) -> bool:
    """Pause Hyprland config autoreload during package upgrades so half-written files don't glitch."""
    if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") or not shutil.which("hyprctl"):
        return False
    res = runner(["hyprctl", "keyword", "misc:disable_autoreload", "1"])
    return getattr(res, "returncode", 1) == 0


def _resume_hyprland_autoreload(runner: Callable[[Sequence[str]], Any], paused: bool) -> None:
    if paused and shutil.which("hyprctl"):
        runner(["hyprctl", "keyword", "misc:disable_autoreload", "0"])


def _reload_user_services(runner: Callable[[Sequence[str]], Any]) -> list[str]:
    restarted: list[str] = []
    if not shutil.which("systemctl"):
        return restarted
    for unit in ("kanso-shell.service",):
        probe = runner(["systemctl", "--user", "is-active", "--quiet", unit])
        if getattr(probe, "returncode", 1) == 0:
            res = runner(["systemctl", "--user", "restart", unit])
            if getattr(res, "returncode", 1) == 0:
                restarted.append(unit)
    return restarted


def retired_packages_state_path(state_dir: Path | None = None) -> Path:
    base = state_dir or (Path.home() / ".local/state/kanso")
    return base / "retired-packages.json"


def load_dismissed_retired_packages(state_dir: Path | None = None) -> set[str]:
    path = retired_packages_state_path(state_dir)
    if not path.is_file():
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        dismissed = data.get("dismissed", [])
        return {str(pkg) for pkg in dismissed if isinstance(pkg, str)}
    except (OSError, ValueError):
        return set()


def dismiss_retired_packages(packages: Sequence[str], state_dir: Path | None = None) -> None:
    path = retired_packages_state_path(state_dir)
    dismissed = load_dismissed_retired_packages(state_dir)
    dismissed.update(str(pkg) for pkg in packages if pkg)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema": 1,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "dismissed": sorted(dismissed),
    }
    atomic_write(path, json.dumps(payload, indent=2) + "\n")


def detect_retired_default_packages(
    *,
    state_dir: Path | None = None,
    runner: Callable[[Sequence[str]], subprocess.CompletedProcess[str]] | None = None,
    which: Callable[[str], str | None] = shutil.which,
    include_dismissed: bool = False,
    registry: Sequence[RetiredDefaultPackage] = RETIRED_DEFAULT_PACKAGES,
) -> list[RetiredDefaultPackage]:
    """Return retired default packages that are installed as unrequired dependencies."""
    if not registry:
        return []
    if runner is None and not which("pacman"):
        return []
    exec_cmd = runner or (
        lambda argv: subprocess.run(
            list(argv),
            text=True,
            capture_output=True,
            check=False,
            env={**os.environ, "LC_ALL": "C"},
        )
    )
    try:
        proc = exec_cmd(["pacman", "-Qtdq"])
    except (OSError, subprocess.SubprocessError):
        return []
    # pacman -Qtdq exits 1 with empty stdout when no orphans exist.
    if proc.returncode not in (0, 1):
        return []
    orphans = {line.strip() for line in proc.stdout.splitlines() if line.strip()}
    if not orphans:
        return []
    dismissed = set() if include_dismissed else load_dismissed_retired_packages(state_dir)
    return [item for item in registry if item.package in orphans and item.package not in dismissed]


def remove_retired_default_packages(
    packages: Sequence[str],
    *,
    store_backend: Any | None = None,
    registry: Sequence[RetiredDefaultPackage] = RETIRED_DEFAULT_PACKAGES,
) -> Any:
    allowed = {item.package for item in registry}
    targets = [pkg for pkg in packages if pkg in allowed]
    if not targets:
        raise ValueError("No valid retired default packages specified.")
    if store_backend is None:
        from kanso_store_backend import StoreBackend

        store_backend = StoreBackend()
    return store_backend.remove_retired_packages(targets)


def _prompt_retired_package_cleanup(
    retired: Sequence[dict[str, Any]],
    *,
    state_dir: Path | None = None,
    input_fn: Callable[[str], str] = input,
    remove_fn: Callable[[Sequence[str]], Any] = remove_retired_default_packages,
) -> str:
    """Interactively offer to remove retired default packages; Enter defaults to No."""
    if not retired:
        return "none"
    pkgs = [str(item["package"]) for item in retired if item.get("package")]
    if not pkgs:
        return "none"
    print("\nNo longer bundled by default:")
    for item in retired:
        pkg = item.get("package", "")
        reason = item.get("reason", "")
        print(f"  - {pkg}: {reason}" if reason else f"  - {pkg}")
    try:
        answer = input_fn("Remove these unused packages? [y/N]: ").strip().lower()
    except EOFError:
        answer = ""
    if answer in ("y", "yes"):
        try:
            remove_fn(pkgs)
            print(f"Removed {', '.join(pkgs)}.")
            return "removed"
        except Exception as exc:
            print(f"Could not remove {', '.join(pkgs)}: {exc}", file=sys.stderr)
            return "failed"
    dismiss_retired_packages(pkgs, state_dir=state_dir)
    print(f"Kept {', '.join(pkgs)} (won't ask again).")
    return "kept"


def run_transactional_update(
    *,
    home: Path | None = None,
    state_dir: Path | None = None,
    with_snapshot: bool = True,
    allow_low_battery: bool = False,
    dry_run: bool = False,
    backend: Any | None = None,
    preflight_fn: Callable[..., PreflightReport] = run_preflight,
    migrations_fn: Callable[..., list[kanso_migrations.MigrationResult]] = kanso_migrations.run_migrations,
    runner: Callable[[Sequence[str]], Any] | None = None,
) -> dict[str, Any]:
    """Execute the full transactional Kanso OS update workflow."""
    resolved_home = Path(home) if home is not None else Path.home()
    resolved_state = Path(state_dir) if state_dir is not None else (resolved_home / ".local/state/kanso")
    resolved_state.mkdir(parents=True, exist_ok=True)
    exec_cmd = runner or (
        lambda argv: subprocess.run(list(argv), capture_output=True, text=True, check=False)
    )

    lock_file = resolved_state / "update.lock"
    with lock_file.open("a+", encoding="utf-8") as lock_handle:
        try:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {
                "ok": False,
                "phase": "lock",
                "error": "Another Kanso OS update is already in progress.",
            }

        from_ver = project_metadata.version()
        tx_id = uuid.uuid4().hex[:12]
        journal: dict[str, Any] = {
            "schema": 1,
            "transaction_id": tx_id,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "from_version": from_ver,
            "phase": "preflight",
            "ok": None,
            "dry_run": dry_run,
            "snapshot": None,
            "updated_packages": [],
            "migrations": [],
            "reboot_required": False,
            "restarted_services": [],
            "error": "",
        }
        if not dry_run:
            write_journal(journal, resolved_state)

        # 1. Pre-flight safety checks
        pre = preflight_fn(allow_low_battery=allow_low_battery)
        journal["preflight"] = asdict(pre)
        if not pre.ok:
            reasons = "; ".join(c.detail for c in pre.checks if c.status == "fail")
            journal["ok"] = False
            journal["error"] = f"Pre-flight safety check failed: {reasons}"
            if not dry_run:
                write_journal(journal, resolved_state)
            return journal

        # 2. Check pending official updates
        if backend is None:
            from kanso_store_backend import KansoStoreBackend

            backend = KansoStoreBackend(home=resolved_home)

        snap = backend.check_official_updates()
        if snap.error:
            journal["ok"] = False
            journal["phase"] = "check"
            journal["error"] = snap.error
            if not dry_run:
                write_journal(journal, resolved_state)
            return journal

        pending = [u.package for u in (*snap.kanso_updates, *snap.system_updates)]
        journal["updated_packages"] = pending

        if dry_run:
            mig_plan = migrations_fn(home=resolved_home, state_dir=resolved_state, dry_run=True)
            retired = detect_retired_default_packages(state_dir=resolved_state, runner=exec_cmd)
            journal["phase"] = "dry_run"
            journal["ok"] = True
            journal["migrations"] = [asdict(m) for m in mig_plan]
            journal["retired_default_packages"] = [asdict(r) for r in retired]
            journal["reboot_required"] = requires_reboot(pending)
            journal["btrfs_safety"] = asdict(snap.btrfs_safety)
            return journal

        # 3. Apply privileged official package upgrade (snapshot + keyring-first + boot verify)
        if pending:
            journal["phase"] = "packages"
            write_journal(journal, resolved_state)
            hypr_paused = _pause_hyprland_autoreload(exec_cmd)
            try:
                res = backend.apply_official_updates(with_snapshot=with_snapshot)
            finally:
                _resume_hyprland_autoreload(exec_cmd, hypr_paused)
            journal["snapshot"] = res.details.get("snapshot") if isinstance(res.details, dict) else None
            if not res.ok:
                journal["ok"] = False
                journal["error"] = res.message or "Official system update failed."
                write_journal(journal, resolved_state)
                return journal

        # 4. Run idempotent user-space migrations
        journal["phase"] = "migrations"
        write_journal(journal, resolved_state)
        mig_results = migrations_fn(home=resolved_home, state_dir=resolved_state, dry_run=False)
        journal["migrations"] = [asdict(m) for m in mig_results]
        failed_migs = [m for m in mig_results if m.status == "failed"]
        if failed_migs:
            journal["ok"] = False
            journal["error"] = "; ".join(f"{m.id}: {m.detail}" for m in failed_migs)
            write_journal(journal, resolved_state)
            return journal

        # 5. Reboot determination & live service reload
        journal["phase"] = "finalize"
        reboot = requires_reboot(pending)
        journal["reboot_required"] = reboot
        if pending and not reboot:
            journal["restarted_services"] = _reload_user_services(exec_cmd)

        journal["phase"] = "done"
        journal["ok"] = True
        journal["to_version"] = project_metadata.version()
        retired = detect_retired_default_packages(state_dir=resolved_state, runner=exec_cmd)
        journal["retired_default_packages"] = [asdict(r) for r in retired]
        write_journal(journal, resolved_state)
        return journal


def _print_preflight(report: PreflightReport) -> None:
    for c in report.checks:
        tag = {"ok": "OK", "warn": "WARN", "fail": "FAIL"}[c.status]
        print(f"  [{tag:4}] {c.name}: {c.detail}")
        if c.remediation:
            print(f"         -> {c.remediation}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Transactional Kanso OS update engine.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_pre = sub.add_parser("preflight", help="Run pre-update safety checks without changing packages.")
    p_pre.add_argument("--allow-low-battery", action="store_true")
    p_pre.add_argument("--json", action="store_true")

    p_apply = sub.add_parser("apply", help="Run a safe, snapshot-protected transactional OS update.")
    p_apply.add_argument("--no-snapshot", action="store_true")
    p_apply.add_argument("--allow-low-battery", action="store_true")
    p_apply.add_argument("--dry-run", action="store_true")
    p_apply.add_argument("--interactive", action="store_true", help="Pause for Enter at exit (terminal mode).")
    p_apply.add_argument("--json", action="store_true")

    p_mig = sub.add_parser("migrate", help="Run pending Kanso OS user migrations.")
    p_mig.add_argument("--dry-run", action="store_true")
    p_mig.add_argument("--json", action="store_true")

    p_status = sub.add_parser("journal", help="Inspect the latest update transaction journal.")
    p_status.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)

    if args.command == "preflight":
        rep = run_preflight(allow_low_battery=args.allow_low_battery)
        if args.json:
            print(json.dumps(asdict(rep), indent=2))
        else:
            print("Kanso OS Update Pre-flight")
            _print_preflight(rep)
        return 0 if rep.ok else 1

    if args.command == "migrate":
        return kanso_migrations.main(
            (["--dry-run"] if args.dry_run else []) + (["--json"] if args.json else [])
        )

    if args.command == "journal":
        data = read_journal()
        if args.json:
            print(json.dumps(data or {"present": False}, indent=2))
        elif not data:
            print("No update transaction recorded yet.")
        else:
            print(f"Transaction {data.get('transaction_id')} — phase={data.get('phase')} ok={data.get('ok')}")
            print(f"  Version: {data.get('from_version')} -> {data.get('to_version', '?')}")
            snap = data.get("snapshot")
            if isinstance(snap, dict) and snap.get("created"):
                print(f"  Rollback snapshot: #{snap.get('snapshot_id')} ({snap.get('tool')})")
            if data.get("error"):
                print(f"  Error: {data['error']}")
        return 0

    if args.command == "apply":
        result = run_transactional_update(
            with_snapshot=not args.no_snapshot,
            allow_low_battery=args.allow_low_battery,
            dry_run=args.dry_run,
        )
        if args.json:
            print(json.dumps(result, indent=2))
        else:
            if result.get("ok"):
                pkgs = result.get("updated_packages", [])
                if args.dry_run:
                    print(f"Dry-run OK: {len(pkgs)} package(s) pending.")
                elif pkgs:
                    print(f"Update complete ({len(pkgs)} package(s) updated).")
                else:
                    print("System is already up to date.")
                snap = result.get("snapshot")
                if isinstance(snap, dict) and snap.get("created"):
                    print(f"Rollback snapshot saved: #{snap.get('snapshot_id')} (selectable in Limine boot menu).")
                if result.get("reboot_required"):
                    print("Reboot recommended to activate updated kernel/system components.")
                retired = result.get("retired_default_packages") or []
                if retired and not args.dry_run and sys.stdin.isatty():
                    _prompt_retired_package_cleanup(retired)
            else:
                print(f"Update halted during '{result.get('phase')}': {result.get('error')}", file=sys.stderr)
                snap = result.get("snapshot")
                if isinstance(snap, dict) and snap.get("created"):
                    print(
                        f"Your system is protected by pre-update snapshot #{snap.get('snapshot_id')}. "
                        "Select it in the Limine boot menu to roll back cleanly.",
                        file=sys.stderr,
                    )
        if args.interactive and not args.json:
            try:
                input("\nPress Enter to close… ")
            except EOFError:
                pass
        return 0 if result.get("ok") else 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
