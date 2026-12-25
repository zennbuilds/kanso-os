#!/usr/bin/env python3
"""Ordered, idempotent user-session migrations for Kanso OS upgrades.

Each migration is a small, testable Python function tracked by ID in
``~/.local/state/kanso/migrations.json``. Running migrations after an OS
upgrade (or via ``kanso update --migrate``) safely brings older user state,
preferences, and generated configs forward across arbitrary version jumps.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
from typing import Any, Callable

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import kanso_paths  # noqa: E402
from settings_backend import Preferences, atomic_write  # noqa: E402


@dataclass(frozen=True)
class MigrationSpec:
    id: str
    since_version: str
    title: str
    fn: Callable[[Path, Path, bool], str]


@dataclass(frozen=True)
class MigrationResult:
    id: str
    title: str
    status: str  # "applied" | "would_apply" | "skipped" | "failed"
    detail: str


def _migrations_state_file(state_dir: Path) -> Path:
    return state_dir / "migrations.json"


def load_applied_migrations(state_dir: Path) -> dict[str, dict[str, Any]]:
    path = _migrations_state_file(state_dir)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        applied = data.get("applied", {})
        return applied if isinstance(applied, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_applied_migrations(state_dir: Path, applied: dict[str, dict[str, Any]]) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema": 1,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "applied": applied,
    }
    atomic_write(_migrations_state_file(state_dir), json.dumps(payload, indent=2, sort_keys=True) + "\n")


def _mig_settings_schema(home: Path, state_dir: Path, dry_run: bool) -> str:
    """Run ordered settings_schema.migrate() with pre-migration backup."""
    prefs_path = home / ".config/kanso/preferences.json"
    if not prefs_path.is_file():
        return "No user preferences file present (defaults apply)."
    raw = json.loads(prefs_path.read_text(encoding="utf-8"))
    from settings_schema import CURRENT_SCHEMA, migrate

    before_schema = raw.get("schema_version", 0)
    if before_schema == CURRENT_SCHEMA:
        return f"Preferences already at schema {CURRENT_SCHEMA}."
    if dry_run:
        return f"Would migrate preferences from schema {before_schema} -> {CURRENT_SCHEMA}."

    migrated = migrate(raw)
    Preferences.validate(migrated)
    backup_dir = state_dir / "settings-migrations"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_path = backup_dir / f"schema-{before_schema}-{stamp}.json"
    atomic_write(backup_path, json.dumps(raw, indent=2) + "\n")
    atomic_write(prefs_path, json.dumps(migrated, indent=2) + "\n")
    return f"Migrated preferences schema {before_schema} -> {CURRENT_SCHEMA} (backup: {backup_path.name})."


def _mig_gtk_adwaita_icon_seed(home: Path, _state_dir: Path, dry_run: bool) -> str:
    """Ensure GTK3 and GTK4 settings.ini declare a valid icon theme."""
    updated: list[str] = []
    for rel in (".config/gtk-3.0/settings.ini", ".config/gtk-4.0/settings.ini"):
        ini = home / rel
        if ini.is_file():
            text = ini.read_text(encoding="utf-8", errors="ignore")
            if "gtk-icon-theme-name" in text:
                continue
            new_text = text.rstrip() + "\ngtk-icon-theme-name=Adwaita\n"
            if "[Settings]" not in text:
                new_text = "[Settings]\n" + new_text
        else:
            new_text = "[Settings]\ngtk-icon-theme-name=Adwaita\n"
        updated.append(rel)
        if not dry_run:
            ini.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(ini, new_text)

    if not updated:
        return "GTK3/GTK4 icon theme already configured."
    verb = "Would seed" if dry_run else "Seeded"
    return f"{verb} Adwaita icon theme in {', '.join(updated)}."


def _mig_rerender_active_theme(home: Path, state_dir: Path, dry_run: bool) -> str:
    """Re-render active theme assets after upgrade without disturbing user wallpaper."""
    active_file = state_dir / "active-theme"
    if not active_file.is_file():
        return "No active theme recorded; skipped re-render."
    theme = active_file.read_text(encoding="utf-8").strip()
    mode_file = state_dir / "appearance-mode"
    mode = mode_file.read_text(encoding="utf-8").strip() if mode_file.is_file() else "dark"
    if mode not in ("dark", "light"):
        mode = "dark"
    themes_dir = kanso_paths.themes_dir()
    if not ((themes_dir / theme).is_dir() or (state_dir / "themes" / theme).is_dir()):
        return f"Active theme {theme!r} not found; skipped re-render."
    if dry_run:
        return f"Would re-render active theme {theme} ({mode})."
    switch_script = kanso_paths.script_path("switch_theme.sh")
    if not switch_script.is_file():
        return "switch_theme.sh unavailable; skipped re-render."
    proc = subprocess.run(
        ["bash", str(switch_script), "--no-reload", "--mode", mode, theme],
        capture_output=True,
        text=True,
        check=False,
        env={"HOME": str(home), "PATH": "/usr/local/bin:/usr/bin:/bin"},
    )
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "theme re-render failed").strip())
    return f"Re-rendered active theme {theme} ({mode})."


def _default_mimeapps_path() -> Path | None:
    for candidate in (
        kanso_paths.share_root() / "settings/mimeapps-defaults.list",
        SCRIPT_DIR.parent / "settings/mimeapps-defaults.list",
    ):
        if candidate.is_file():
            return candidate
    return None


def _mig_seed_default_mimeapps(home: Path, _state_dir: Path, dry_run: bool) -> str:
    """Seed missing default MIME handlers into ~/.config/mimeapps.list without overwriting user choices."""
    src = _default_mimeapps_path()
    if src is None:
        return "Default mimeapps template unavailable; skipped."

    defaults: list[tuple[str, str]] = []
    in_defaults = False
    for raw in src.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            in_defaults = line == "[Default Applications]"
            continue
        if in_defaults and "=" in line:
            mime, desktop = (part.strip() for part in line.split("=", 1))
            if mime and desktop:
                defaults.append((mime, desktop))

    if not defaults:
        return "Default mimeapps template has no entries."

    target = home / ".config/mimeapps.list"
    existing_lines = target.read_text(encoding="utf-8", errors="ignore").splitlines() if target.is_file() else []
    existing_keys: set[str] = set()
    section_start: int | None = None
    section_end = len(existing_lines)
    in_section = False
    for idx, raw in enumerate(existing_lines):
        stripped = raw.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if in_section:
                section_end = idx
                in_section = False
            if stripped == "[Default Applications]":
                section_start = idx
                in_section = True
            continue
        if in_section and "=" in stripped and not stripped.startswith("#"):
            existing_keys.add(stripped.split("=", 1)[0].strip())

    missing = [(mime, desktop) for mime, desktop in defaults if mime not in existing_keys]
    if not missing:
        return "Default MIME associations already configured."
    if dry_run:
        return f"Would add {len(missing)} default MIME association(s) to ~/.config/mimeapps.list."

    additions = [f"{mime}={desktop}" for mime, desktop in missing]
    if section_start is None:
        out_lines = list(existing_lines)
        if out_lines and out_lines[-1].strip():
            out_lines.append("")
        out_lines.append("[Default Applications]")
        out_lines.extend(additions)
    else:
        insert_at = section_end
        while insert_at > section_start + 1 and not existing_lines[insert_at - 1].strip():
            insert_at -= 1
        out_lines = [*existing_lines[:insert_at], *additions, *existing_lines[insert_at:]]

    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(target, "\n".join(out_lines) + "\n")
    return f"Added {len(missing)} default MIME association(s) to ~/.config/mimeapps.list."


MIGRATIONS: tuple[MigrationSpec, ...] = (
    MigrationSpec(
        id="0001_settings_schema",
        since_version="0.1.1",
        title="Migrate user preferences schema with backup",
        fn=_mig_settings_schema,
    ),
    MigrationSpec(
        id="0002_gtk_adwaita_icon_seed",
        since_version="0.1.1",
        title="Ensure GTK3/GTK4 symbolic icon theme fallback",
        fn=_mig_gtk_adwaita_icon_seed,
    ),
    MigrationSpec(
        id="0003_rerender_active_theme",
        since_version="0.1.1",
        title="Refresh generated theme assets for active theme",
        fn=_mig_rerender_active_theme,
    ),
    MigrationSpec(
        id="0004_seed_default_mimeapps",
        since_version="0.1.1",
        title="Seed default file-type associations in mimeapps.list",
        fn=_mig_seed_default_mimeapps,
    ),
    MigrationSpec(
        id="0005_rerender_active_theme_0_1_3",
        since_version="0.1.3",
        title="Refresh generated theme and fastfetch assets for 0.1.3",
        fn=_mig_rerender_active_theme,
    ),
)


def pending_migrations(
    state_dir: Path | None = None,
    *,
    registry: tuple[MigrationSpec, ...] = MIGRATIONS,
) -> list[MigrationSpec]:
    resolved_state = state_dir or (Path.home() / ".local/state/kanso")
    applied = load_applied_migrations(resolved_state)
    return [m for m in registry if m.id not in applied]


def run_migrations(
    *,
    home: Path | None = None,
    state_dir: Path | None = None,
    dry_run: bool = False,
    always_rerun_ids: frozenset[str] = frozenset({"0001_settings_schema"}),
    registry: tuple[MigrationSpec, ...] = MIGRATIONS,
) -> list[MigrationResult]:
    """Run all pending migrations in order (plus schema check when needed)."""
    resolved_home = Path(home) if home is not None else Path.home()
    resolved_state = Path(state_dir) if state_dir is not None else (resolved_home / ".local/state/kanso")
    applied = load_applied_migrations(resolved_state)
    results: list[MigrationResult] = []

    for spec in registry:
        if spec.id in applied and spec.id not in always_rerun_ids:
            results.append(MigrationResult(spec.id, spec.title, "skipped", "Already applied."))
            continue
        try:
            detail = spec.fn(resolved_home, resolved_state, dry_run)
        except Exception as exc:
            results.append(MigrationResult(spec.id, spec.title, "failed", str(exc)))
            break
        status = "would_apply" if dry_run else "applied"
        results.append(MigrationResult(spec.id, spec.title, status, detail))
        if not dry_run:
            applied[spec.id] = {
                "title": spec.title,
                "since_version": spec.since_version,
                "applied_at": datetime.now(timezone.utc).isoformat(),
                "detail": detail,
            }
            _save_applied_migrations(resolved_state, applied)

    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run or inspect Kanso OS upgrade migrations.")
    parser.add_argument("--dry-run", action="store_true", help="Preview pending migrations without modifying files.")
    parser.add_argument("--json", action="store_true", help="Emit JSON report.")
    args = parser.parse_args(argv)

    results = run_migrations(dry_run=args.dry_run)
    ok = all(r.status != "failed" for r in results)
    if args.json:
        print(json.dumps({"ok": ok, "dry_run": args.dry_run, "results": [asdict(r) for r in results]}, indent=2))
    else:
        for r in results:
            tag = {"applied": "OK", "would_apply": "PLAN", "skipped": "SKIP", "failed": "FAIL"}[r.status]
            print(f"  [{tag:4}] {r.id}: {r.detail}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
