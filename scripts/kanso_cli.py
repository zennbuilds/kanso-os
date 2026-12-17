#!/usr/bin/env python3
"""Unified Kanso OS CLI (`kanso`) for desktop status, diagnostics, themes, apps, models, and updates."""
from __future__ import annotations

import argparse
import configparser
from dataclasses import asdict
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any, Callable, Sequence

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kanso_paths  # noqa: E402
from kanso_store_backend import (  # noqa: E402
    AurOptInRequiredError,
    COMMUNITY_AUR_HONESTY_BANNER,
    ChecksumMismatchError,
    DownloadCancelledError,
    DownloadProgress,
    KansoStoreBackend,
    StoreError,
    format_bytes,
)

STORE_VIEWS = ("apps", "models", "updates", "harnesses")
LANES = ("pacman-curated", "user-model", "user-runtime")
USER_SERVICES = (
    "kanso-shell.service",
    "kanso-launcher.service",
    "kanso-speech.service",
    "kanso-live-wallpaper.service",
)


def _state_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME", "").strip()
    root = Path(base) if base else Path.home() / ".local/state"
    return root / "kanso"


def _config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME", "").strip()
    return Path(base) if base else Path.home() / ".config"


def _read_trimmed(path: Path, default: str = "") -> str:
    try:
        return path.read_text(encoding="utf-8").strip() or default
    except OSError:
        return default


def _discover_themes(
    themes_dir: Path | None = None,
    state_dir: Path | None = None,
) -> list[dict[str, Any]]:
    import theme_engine

    builtin_root = themes_dir or kanso_paths.themes_dir()
    state = state_dir or _state_dir()
    active = _read_trimmed(state / "active-theme", "sea_glass")
    seen: set[str] = set()
    entries: list[dict[str, Any]] = []

    def _collect(root: Path, source: str) -> None:
        if not root.is_dir():
            return
        for entry in sorted(root.iterdir(), key=lambda p: p.name.casefold()):
            if not entry.is_dir() or entry.name in seen:
                continue
            if not (entry / "palette.toml").is_file():
                continue
            seen.add(entry.name)
            entries.append(
                {
                    "id": entry.name,
                    "name": theme_engine.BUILTINS.get(
                        entry.name, entry.name.replace("_", " ").replace("-", " ").title()
                    ),
                    "source": source,
                    "active": entry.name == active,
                    "has_light": (entry / "palette-light.toml").is_file(),
                    "path": str(entry),
                }
            )

    _collect(builtin_root, "builtin")
    _collect(state / "themes", "user")
    return entries


def _icon_theme_exists(name: str) -> bool:
    if not name:
        return False
    xdg_data = os.environ.get("XDG_DATA_HOME", "").strip()
    data_home = Path(xdg_data) if xdg_data else Path.home() / ".local/share"
    for root in (
        data_home / "icons",
        Path("/usr/share/icons"),
        Path("/usr/local/share/icons"),
    ):
        if (root / name / "index.theme").is_file():
            return True
    return False


def _read_gtk_icon_theme(ini_path: Path) -> str | None:
    if not ini_path.is_file():
        return None
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read(ini_path, encoding="utf-8")
    except (OSError, configparser.Error):
        return None
    if parser.has_section("Settings") and parser.has_option("Settings", "gtk-icon-theme-name"):
        return parser.get("Settings", "gtk-icon-theme-name").strip()
    return None


def _service_states() -> dict[str, str]:
    if not shutil.which("systemctl"):
        return {}
    states: dict[str, str] = {}
    for unit in USER_SERVICES:
        try:
            proc = subprocess.run(
                ["systemctl", "--user", "is-active", unit],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            states[unit] = (proc.stdout or proc.stderr or "unknown").strip() or "unknown"
        except (OSError, subprocess.TimeoutExpired):
            states[unit] = "unavailable"
    return states


def _cmd_version(args: argparse.Namespace) -> int:
    import project_metadata
    from settings_schema import CURRENT_SCHEMA

    info = project_metadata.identity()
    payload = {
        **info,
        "schema_version": CURRENT_SCHEMA,
        "install_mode": "checkout" if kanso_paths.is_checkout() else "packaged",
    }
    if args.json:
        print(json.dumps(payload, indent=2))
        return 0
    rev = f" ({payload['revision'][:7]}{'-dirty' if payload['dirty'] else ''})" if payload.get("revision") else ""
    print(f"Kanso OS {payload['version']}{rev}")
    print(f"  Install mode:   {payload['install_mode']}")
    print(f"  Settings schema: {payload['schema_version']}")
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    import project_metadata
    from settings_schema import CURRENT_SCHEMA

    state = _state_dir()
    prefs_path = kanso_paths.readable_preferences_file()
    info = project_metadata.identity()
    themes = _discover_themes(state_dir=state)
    payload = {
        "version": info["version"],
        "revision": info["revision"],
        "install_mode": "checkout" if kanso_paths.is_checkout() else "packaged",
        "schema_version": CURRENT_SCHEMA,
        "theme": {
            "active": _read_trimmed(state / "active-theme", "sea_glass"),
            "mode": _read_trimmed(state / "appearance-mode", "dark"),
            "auto_appearance": _read_trimmed(state / "auto-appearance", "disabled"),
            "wallpaper_source": _read_trimmed(state / "wallpaper-source", ""),
            "available_count": len(themes),
            "user_theme_count": sum(1 for t in themes if t["source"] == "user"),
        },
        "paths": {
            "preferences": str(prefs_path),
            "state_dir": str(state),
            "builtin_themes": str(kanso_paths.themes_dir()),
            "user_themes": str(state / "themes"),
        },
        "services": _service_states(),
    }
    if args.json:
        print(json.dumps(payload, indent=2))
        return 0
    print(f"Kanso OS {payload['version']} ({payload['install_mode']}, schema {CURRENT_SCHEMA})")
    print(
        f"  Theme:        {payload['theme']['active']} ({payload['theme']['mode']}, "
        f"auto={payload['theme']['auto_appearance']})"
    )
    print(
        f"  Themes found: {payload['theme']['available_count']} "
        f"({payload['theme']['user_theme_count']} custom)"
    )
    print(f"  Preferences:  {payload['paths']['preferences']}")
    print(f"  State dir:    {payload['paths']['state_dir']}")
    if payload["services"]:
        summary = ", ".join(f"{k.removesuffix('.service')}={v}" for k, v in payload["services"].items())
        print(f"  Services:     {summary}")
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    from settings_backend import Preferences, SettingsError
    from settings_schema import CURRENT_SCHEMA, migrate

    state = _state_dir()
    cfg = _config_dir()
    checks: list[dict[str, str]] = []

    def _add(name: str, status: str, detail: str, fix: str = "") -> None:
        item = {"check": name, "status": status, "detail": detail}
        if fix:
            item["fix"] = fix
        checks.append(item)

    # 1. Built-in themes directory
    themes = _discover_themes(state_dir=state)
    builtin_count = sum(1 for t in themes if t["source"] == "builtin")
    if builtin_count > 0:
        _add("themes", "ok", f"{builtin_count} built-in themes discovered in {kanso_paths.themes_dir()}")
    else:
        _add(
            "themes",
            "fail",
            f"No built-in themes found in {kanso_paths.themes_dir()}",
            "Reinstall kanso-themes or check /usr/share/kanso/themes.",
        )

    # 2. Active theme resolves
    active = _read_trimmed(state / "active-theme", "")
    theme_ids = {t["id"] for t in themes}
    if not active:
        _add("active_theme", "warn", f"No active theme recorded in {state / 'active-theme'}", "Run: kanso theme set sea_glass")
    elif active in theme_ids:
        _add("active_theme", "ok", f"Active theme '{active}' is present")
    else:
        _add(
            "active_theme",
            "fail",
            f"Active theme '{active}' is not installed",
            "Run: kanso theme set sea_glass",
        )

    # 3. Preferences schema validation
    prefs_path = kanso_paths.readable_preferences_file()
    try:
        raw = json.loads(prefs_path.read_text(encoding="utf-8"))
        Preferences.validate(migrate(raw))
        _add("preferences", "ok", f"{prefs_path} validates cleanly (schema {CURRENT_SCHEMA})")
    except (OSError, json.JSONDecodeError, SettingsError, ValueError) as exc:
        _add(
            "preferences",
            "fail",
            f"{prefs_path} failed validation: {exc}",
            "Restore defaults in Settings or inspect ~/.local/state/kanso/settings-migrations/.",
        )

    # 4. GTK icon theme health
    for ver in ("gtk-3.0", "gtk-4.0"):
        ini = cfg / ver / "settings.ini"
        icon_name = _read_gtk_icon_theme(ini)
        if icon_name is None:
            _add(
                f"{ver}_icons",
                "warn",
                f"{ini} does not pin gtk-icon-theme-name",
                "Run: kanso theme set sea_glass (or set gtk-icon-theme-name=Adwaita).",
            )
        elif _icon_theme_exists(icon_name):
            _add(f"{ver}_icons", "ok", f"{ver} icon theme '{icon_name}' is installed")
        else:
            _add(
                f"{ver}_icons",
                "fail",
                f"{ver} points to missing icon theme '{icon_name}' (causes missing glyphs)",
                "Set gtk-icon-theme-name=Adwaita in settings.ini or run: kanso theme set sea_glass",
            )

    # 5. Hyprland config presence
    hypr_cfg = cfg / "hypr" / "hyprland.lua"
    if hypr_cfg.is_file() or (kanso_paths.hypr_dir() / "hyprland.lua").is_file():
        _add("hyprland_config", "ok", "Hyprland Lua configuration found")
    else:
        _add("hyprland_config", "warn", f"Hyprland config not found at {hypr_cfg}")

    # 6. Update journal health (surfaces interrupted or failed OS updates with rollback info)
    import kanso_update

    journal = kanso_update.read_journal(state)
    if journal is not None:
        if journal.get("ok") is True and journal.get("phase") == "done":
            _add("update_journal", "ok", f"Last OS update ({journal.get('transaction_id')}) completed cleanly")
        else:
            snap = journal.get("snapshot")
            snap_hint = (
                f" Rollback snapshot #{snap.get('snapshot_id')} is available in the Limine boot menu."
                if isinstance(snap, dict) and snap.get("created")
                else ""
            )
            _add(
                "update_journal",
                "warn",
                f"Last OS update halted at phase '{journal.get('phase')}': {journal.get('error') or 'interrupted'}.{snap_hint}",
                "Inspect with: kanso update --journal",
            )

    has_fail = any(c["status"] == "fail" for c in checks)
    payload = {"ok": not has_fail, "checks": checks}
    if args.json:
        print(json.dumps(payload, indent=2))
        return 1 if has_fail else 0

    for c in checks:
        tag = {"ok": "PASS", "warn": "WARN", "fail": "FAIL"}[c["status"]]
        print(f"[{tag}] {c['check']}: {c['detail']}")
        if c.get("fix"):
            print(f"       fix: {c['fix']}")
    return 1 if has_fail else 0


def _cmd_theme(args: argparse.Namespace) -> int:
    state = _state_dir()
    action = args.theme_command

    if action == "list":
        themes = _discover_themes(state_dir=state)
        if args.json:
            print(json.dumps({"themes": themes}, indent=2))
            return 0
        for item in themes:
            marker = "*" if item["active"] else " "
            modes = "dark/light" if item["has_light"] else "dark"
            print(f" {marker} {item['id']:<22} {item['name']:<24} [{item['source']}, {modes}]")
        return 0

    if action == "get":
        payload = {
            "theme": _read_trimmed(state / "active-theme", "sea_glass"),
            "mode": _read_trimmed(state / "appearance-mode", "dark"),
            "auto_appearance": _read_trimmed(state / "auto-appearance", "disabled"),
            "wallpaper_source": _read_trimmed(state / "wallpaper-source", ""),
        }
        if args.json:
            print(json.dumps(payload, indent=2))
            return 0
        print(f"{payload['theme']} ({payload['mode']})")
        return 0

    switcher = SCRIPTS_DIR / "switch_theme.sh"
    if not switcher.is_file():
        print(f"Error: theme switcher not found: {switcher}", file=sys.stderr)
        return 1

    argv = [str(switcher)]
    if getattr(args, "dry_run", False):
        argv.append("--dry-run")
    if getattr(args, "no_reload", False):
        argv.append("--no-reload")

    if action == "toggle":
        argv.append("--toggle-mode")
    elif action == "set":
        if args.mode:
            argv.extend(["--mode", args.mode])
        argv.append(args.theme_id)
    else:
        return 2

    proc = subprocess.run(argv, check=False)
    return int(proc.returncode)


def _cmd_settings(args: argparse.Namespace) -> int:
    menu = SCRIPTS_DIR / "desktop_menu.sh"
    argv = [str(menu)]
    if args.shortcuts:
        argv.append("--shortcuts")
    proc = subprocess.run(argv, check=False)
    return int(proc.returncode)


def _default_store_launcher(view: str | None = None) -> int:
    store_script = SCRIPTS_DIR / "kanso_store.py"
    argv = [sys.executable, str(store_script)]
    if view:
        argv.extend(["--view", view])
    proc = subprocess.run(argv, check=False)
    return int(proc.returncode)


def _cmd_list(args: argparse.Namespace, backend: KansoStoreBackend) -> int:
    installed_pkgs = backend.installed_pacman_packages()
    harnesses = backend.list_harnesses(installed_pkgs=installed_pkgs)
    items = backend.list_items(lane=args.lane, installed_pkgs=installed_pkgs)

    if args.json:
        payload: dict[str, Any] = {}
        if args.harnesses or args.lane is None:
            payload["agent_harnesses"] = harnesses
        if not args.harnesses:
            payload["items"] = items
        print(json.dumps(payload, indent=2))
        return 0

    if args.harnesses or args.lane is None:
        print("Agent Harnesses (CLI | Desktop):")
        for h in harnesses:
            cli = h["slots"]["cli"]
            desk = h["slots"]["desktop"]
            cli_state = "installed" if cli["installed"] else "available"
            desk_state = "installed" if desk["installed"] else ("AUR opt-in" if desk["is_aur"] else "available")
            print(
                f"  {h['id']:<12} {h['name']:<18} "
                f"CLI={cli['target_id']} ({cli_state}) | "
                f"Desktop={desk['target_id']} ({desk_state})"
            )
        if not args.harnesses:
            print()

    if not args.harnesses:
        heading = f"Catalog Items ({args.lane})" if args.lane else "Catalog Items"
        print(f"{heading}:")
        for item in items:
            state = "installed" if item["installed"] else ("AUR opt-in" if item["is_aur"] else "available")
            extra_parts: list[str] = [item["lane"]]
            if item.get("disk_label"):
                extra_parts.append(item["disk_label"])
            if item["installed"] and item.get("sha256_verified"):
                extra_parts.append("SHA-256 verified")
            print(f"  {item['id']:<26} {item['name']:<34} [{state}] ({', '.join(extra_parts)})")
    return 0


def _cmd_install(args: argparse.Namespace, backend: KansoStoreBackend) -> int:
    last_pct = -1

    def _progress(prog: DownloadProgress) -> None:
        nonlocal last_pct
        if args.json:
            return
        pct = int(round(prog.fraction * 100)) if prog.total_bytes else -1
        if pct != last_pct:
            last_pct = pct
            if prog.total_bytes:
                print(
                    f"  [{prog.phase}] {prog.filename}: "
                    f"{format_bytes(prog.downloaded_bytes)} / {format_bytes(prog.total_bytes)} ({pct}%)",
                    file=sys.stderr,
                )

    try:
        result = backend.install(args.id, allow_aur=bool(args.aur), progress_cb=_progress)
    except AurOptInRequiredError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc), "aur_opt_in_required": True}, indent=2))
        else:
            print(str(exc), file=sys.stderr)
        return 2
    except (ChecksumMismatchError, DownloadCancelledError, StoreError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(asdict(result), indent=2))
    else:
        print(result.message)
    return 0


def _cmd_remove(args: argparse.Namespace, backend: KansoStoreBackend) -> int:
    try:
        result = backend.remove(args.id, allow_aur=bool(args.aur))
    except AurOptInRequiredError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc), "aur_opt_in_required": True}, indent=2))
        else:
            print(str(exc), file=sys.stderr)
        return 2
    except StoreError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(asdict(result), indent=2))
    else:
        print(result.message)
    return 0


def _cmd_update(args: argparse.Namespace, backend: KansoStoreBackend) -> int:
    if args.aur:
        # Strictly separated opt-in Community AUR channel — never mixed with official pacman!
        if args.check:
            snap = backend.check_community_aur_updates(opt_in=True)
            if args.json:
                print(json.dumps(asdict(snap), indent=2))
            else:
                print(f"Notice: {COMMUNITY_AUR_HONESTY_BANNER}")
                if snap.error:
                    print(f"Error: {snap.error}", file=sys.stderr)
                    return 1
                print(f"Community AUR updates available: {snap.total_count}")
                for u in snap.aur_updates:
                    print(f"  [aur] {u.package}: {u.old_version} -> {u.new_version}")
            return 1 if snap.error else 0

        try:
            res = backend.apply_community_aur_updates(opt_in=True)
        except (AurOptInRequiredError, StoreError) as exc:
            if args.json:
                print(json.dumps({"ok": False, "channel": "community_aur", "error": str(exc)}, indent=2))
            else:
                print(f"Error: {exc}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps({"notice": COMMUNITY_AUR_HONESTY_BANNER, **asdict(res)}, indent=2))
        else:
            print(f"Notice: {COMMUNITY_AUR_HONESTY_BANNER}")
            print(res.message)
        return 0 if res.ok else 3

    # Default: Official Kanso OS & Arch pacman updates ONLY.
    if getattr(args, "preflight", False):
        import kanso_update

        return kanso_update.main(
            ["preflight"]
            + (["--allow-low-battery"] if getattr(args, "allow_low_battery", False) else [])
            + (["--json"] if args.json else [])
        )

    if getattr(args, "migrate", False):
        import kanso_migrations

        return kanso_migrations.main(
            (["--dry-run"] if getattr(args, "dry_run", False) else [])
            + (["--json"] if args.json else [])
        )

    if getattr(args, "journal", False):
        import kanso_update

        return kanso_update.main(["journal"] + (["--json"] if args.json else []))

    if getattr(args, "dry_run", False):
        import kanso_update

        result = kanso_update.run_transactional_update(
            with_snapshot=not args.no_snapshot,
            allow_low_battery=getattr(args, "allow_low_battery", False),
            dry_run=True,
            backend=backend,
        )
        if args.json:
            print(json.dumps(result, indent=2))
        elif result.get("ok"):
            print(f"Dry-run OK: {len(result.get('updated_packages', []))} package(s) pending.")
        else:
            print(f"Error: {result.get('error')}", file=sys.stderr)
        return 0 if result.get("ok") else 1

    if args.check:
        snap = backend.check_official_updates()
        if args.json:
            print(json.dumps(asdict(snap), indent=2))
        else:
            print(f"Official Kanso OS & Arch Updates (pacman) — {snap.btrfs_safety.label}")
            if snap.error:
                print(f"Error: {snap.error}", file=sys.stderr)
                return 1
            print(f"  Kanso OS packages: {len(snap.kanso_updates)}")
            print(f"  Arch System packages: {len(snap.system_updates)}")
            for u in (*snap.kanso_updates, *snap.system_updates):
                tag = "kanso" if u.is_kanso else "arch"
                print(f"  [{tag}] {u.package}: {u.old_version} -> {u.new_version}")
        return 1 if snap.error else 0

    try:
        res = backend.apply_official_updates(with_snapshot=not args.no_snapshot)
    except StoreError as exc:
        if args.json:
            print(json.dumps({"ok": False, "channel": "official_pacman", "error": str(exc)}, indent=2))
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(asdict(res), indent=2))
    else:
        print(res.message)
    return 0 if res.ok else 3


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kanso",
        description="Unified Kanso OS CLI for desktop status, diagnostics, themes, apps, models, and updates.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", help="Show Kanso OS version, active theme, paths, and service state.")
    p_status.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_doctor = sub.add_parser("doctor", help="Audit themes, GTK icon health, preferences schema, and config integrity.")
    p_doctor.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_version = sub.add_parser("version", help="Print Kanso OS version, install mode, and settings schema version.")
    p_version.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_theme = sub.add_parser("theme", help="List, inspect, switch, or toggle light/dark desktop themes.")
    theme_sub = p_theme.add_subparsers(dest="theme_command", required=True)
    p_theme_list = theme_sub.add_parser("list", help="List built-in and custom user themes.")
    p_theme_list.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_theme_get = theme_sub.add_parser("get", help="Show the active theme and appearance mode.")
    p_theme_get.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_theme_set = theme_sub.add_parser("set", help="Activate a built-in or custom user theme.")
    p_theme_set.add_argument("theme_id", help="Theme identifier (e.g., sea_glass, dot_mono, y2k_air).")
    p_theme_set.add_argument("--mode", choices=("dark", "light"), default=None, help="Appearance mode.")
    p_theme_set.add_argument("--dry-run", action="store_true", help="Validate theme switch without mutating state.")
    p_theme_set.add_argument("--no-reload", action="store_true", help="Skip live compositor/service reload.")
    p_theme_toggle = theme_sub.add_parser("toggle", help="Toggle dark/light appearance mode.")
    p_theme_toggle.add_argument("--no-reload", action="store_true", help="Skip live compositor/service reload.")

    p_settings = sub.add_parser("settings", help="Open Kanso Settings.")
    p_settings.add_argument("--shortcuts", action="store_true", help="Open directly to Keyboard & mouse shortcuts.")

    p_list = sub.add_parser("list", help="List curated apps, agent harnesses, models, and runtimes.")
    p_list.add_argument("--lane", choices=LANES, default=None, help="Filter catalog items by lane.")
    p_list.add_argument("--harnesses", action="store_true", help="Show only Agent Harnesses (CLI | Desktop).")
    p_list.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_install = sub.add_parser("install", help="Install a curated app, harness slot, local AI model, or runtime.")
    p_install.add_argument("id", help="Catalog item ID or harness slot (e.g., firefox, antigravity:cli, whisper-base-en).")
    p_install.add_argument("--aur", action="store_true", help="Explicitly opt in to installing a Community AUR package.")
    p_install.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_remove = sub.add_parser("remove", help="Remove an installed app, harness slot, local AI model, or runtime.")
    p_remove.add_argument("id", help="Catalog item ID or harness slot.")
    p_remove.add_argument("--aur", action="store_true", help="Explicitly opt in to removing a Community AUR package.")
    p_remove.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_update = sub.add_parser("update", help="Update Official Kanso OS & Arch packages (or opt-in Community AUR with --aur).")
    p_update.add_argument(
        "--aur",
        action="store_true",
        help="Explicitly update Community AUR packages separately (never mixed with official pacman updates).",
    )
    p_update.add_argument("--check", action="store_true", help="Check available updates without installing.")
    p_update.add_argument("--no-snapshot", action="store_true", help="Skip pre-update Btrfs snapshot creation.")
    p_update.add_argument("--preflight", action="store_true", help="Run pre-update safety checks without changing packages.")
    p_update.add_argument("--migrate", action="store_true", help="Run pending Kanso OS user-session migrations.")
    p_update.add_argument("--journal", action="store_true", help="Show the latest update transaction journal.")
    p_update.add_argument("--dry-run", action="store_true", help="Preview update plan and pending migrations.")
    p_update.add_argument("--allow-low-battery", action="store_true", help="Allow updating while discharging below 15%%.")
    p_update.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_store = sub.add_parser("store", help="Launch the standalone Kanso Store GTK4 application.")
    p_store.add_argument("--view", choices=STORE_VIEWS, default=None, help="Open Kanso Store on a specific view.")

    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    backend: KansoStoreBackend | None = None,
    store_launcher: Callable[[str | None], int] = _default_store_launcher,
) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.command == "version":
        return _cmd_version(args)
    if args.command == "status":
        return _cmd_status(args)
    if args.command == "doctor":
        return _cmd_doctor(args)
    if args.command == "theme":
        return _cmd_theme(args)
    if args.command == "settings":
        return _cmd_settings(args)
    if args.command == "store":
        return store_launcher(args.view)

    store_backend = backend or KansoStoreBackend()
    if args.command == "list":
        return _cmd_list(args, store_backend)
    if args.command == "install":
        return _cmd_install(args, store_backend)
    if args.command == "remove":
        return _cmd_remove(args, store_backend)
    if args.command == "update":
        return _cmd_update(args, store_backend)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
