#!/usr/bin/env python3
"""Cohesive branch/worktree lifecycle, full desktop preview, transactional integration, and rollback."""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

SCRIPT_DIR = Path(__file__).resolve().parent
REPO = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))

from desktop_paths import replace_link, runtime_source  # noqa: E402
from kanso_shell_bin import build_release  # noqa: E402

# Files that the running desktop or theme/transition generators mutate in place.
# Dirty state in these files is normal runtime state, not uncommitted code edits.
RUNTIME_GENERATED_PREFIXES = (
    'settings/preferences.json',
    'configs/hypr/.config/hypr/kanso-settings.conf',
    'configs/hypr/.config/hypr/kanso-settings.lua',
    'configs/kanshi/.config/kanshi/kanso-settings.conf',
    'configs/hypr/.config/hypr/hypridle.conf',
    'system/greeter/appearance.json',
    'system/greeter/regreet.css',
    'system/greeter/kanso-login.png',
    'system/greeter/kanso-mark.png',
    'hypr/.config/hypr/kanso-settings.conf',
    'hypr/.config/hypr/kanso-settings.lua',
    'kanshi/.config/kanshi/kanso-settings.conf',
    'hypr/.config/hypr/hypridle.conf',
    'greeter/appearance.json',
    'greeter/regreet.css',
    'greeter/kanso-login.png',
    'greeter/kanso-mark.png',
    'plymouth/themes/zen-transition/',
    'transitions/assets/zen-transition/',
    'transitions/preview.html',
)

ARTWORK_RUNTIME_PREFIXES = (
    'system/greeter/',
    'greeter/',
    'plymouth/themes/zen-transition/',
    'transitions/',
)

NON_PRODUCTION_PREFIXES = (
    'tests/',
    'docs/',
    '.github/',
    'AGENTS.md',
    'CHANGELOG.md',
    'CODE_OF_CONDUCT.md',
    'CONTRIBUTING.md',
    'DEVELOPMENT.md',
    'README.md',
    'ROADMAP.md',
    'SECURITY.md',
)


def _repo_subpath(repo: Path, modern: str, legacy: str) -> Path:
    modern_path = repo / modern
    if modern_path.exists():
        return modern_path
    return repo / legacy


class BranchWorkflowError(RuntimeError):
    pass


def _ms(since: float) -> int:
    return round((time.monotonic() - since) * 1000)


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ['git', '-C', str(repo), *args],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise BranchWorkflowError(detail or f"git {' '.join(args)} failed in {repo}")
    return result


def is_runtime_generated(rel_path: str) -> bool:
    if '__pycache__/' in rel_path or rel_path.endswith(('.pyc', '.pyo')):
        return True
    return any(
        rel_path == prefix or (prefix.endswith('/') and rel_path.startswith(prefix))
        for prefix in RUNTIME_GENERATED_PREFIXES
    )


def is_artwork_runtime(rel_path: str) -> bool:
    return any(rel_path.startswith(prefix) for prefix in ARTWORK_RUNTIME_PREFIXES)


def is_production_path(rel_path: str) -> bool:
    return not any(
        rel_path == prefix or (prefix.endswith('/') and rel_path.startswith(prefix))
        for prefix in NON_PRODUCTION_PREFIXES
    )


def working_tree_changes(repo: Path) -> tuple[list[str], list[str]]:
    """Return (code_changes, runtime_generated_changes) for a checkout."""
    status = git(repo, 'status', '--porcelain', '--untracked-files=all', check=False)
    code_changes: list[str] = []
    runtime_changes: list[str] = []
    for line in status.stdout.splitlines():
        if len(line) < 4:
            continue
        path = line[3:].strip()
        if ' -> ' in path:
            path = path.split(' -> ', 1)[1].strip()
        path = path.strip('"')
        if '__pycache__/' in path or path.endswith(('.pyc', '.pyo')):
            continue
        if is_runtime_generated(path):
            runtime_changes.append(path)
        else:
            code_changes.append(path)
    return code_changes, runtime_changes


def clean_runtime_changes(repo: Path, runtime_paths: list[str]) -> None:
    if not runtime_paths:
        return
    git(repo, 'checkout', '--', *runtime_paths, check=False)
    for rel in runtime_paths:
        target = repo / rel
        if target.is_file() or target.is_symlink():
            if git(repo, 'ls-files', '--error-unmatch', rel, check=False).returncode != 0:
                target.unlink(missing_ok=True)


def backup_runtime_state(repo: Path, backup_dir: Path, runtime_paths: list[str] | None = None) -> dict:
    """Transactionally archive all modified/untracked runtime-generated files."""
    if runtime_paths is None:
        _, runtime_paths = working_tree_changes(repo)
    files_root = backup_dir / 'runtime.before'
    files_root.mkdir(parents=True, exist_ok=True)
    saved: list[str] = []
    deleted: list[str] = []
    for rel in sorted(set(runtime_paths)):
        src = repo / rel
        dst = files_root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_symlink():
            dst.unlink(missing_ok=True)
            dst.symlink_to(os.readlink(src))
            saved.append(rel)
        elif src.is_file():
            shutil.copy2(src, dst)
            saved.append(rel)
        else:
            deleted.append(rel)

    prefs_src = repo / 'settings/preferences.json'
    if prefs_src.is_file():
        (backup_dir / 'preferences.before.json').write_bytes(prefs_src.read_bytes())

    manifest = {'saved': saved, 'deleted': deleted}
    (backup_dir / 'runtime-manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    return manifest


def restore_preserved_artwork(repo: Path, backup_dir: Path, changed_in_branch: set[str]) -> int:
    """Restore backed-up artwork/greeter/transition runtime files not replaced by the branch."""
    manifest_path = backup_dir / 'runtime-manifest.json'
    if not manifest_path.is_file():
        return 0
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    files_root = backup_dir / 'runtime.before'
    restored = 0
    for rel in manifest.get('saved', []):
        if not is_artwork_runtime(rel) or rel in changed_in_branch:
            continue
        src = files_root / rel
        dst = repo / rel
        if not src.exists() and not src.is_symlink():
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_symlink():
            dst.unlink(missing_ok=True)
            dst.symlink_to(os.readlink(src))
        else:
            shutil.copy2(src, dst)
        restored += 1
    return restored


def restore_all_runtime_state(repo: Path, backup_dir: Path) -> int:
    """Restore the complete runtime-generated file snapshot from backup_dir."""
    manifest_path = backup_dir / 'runtime-manifest.json'
    if not manifest_path.is_file():
        return 0
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    files_root = backup_dir / 'runtime.before'
    restored = 0
    for rel in manifest.get('saved', []):
        if rel == 'settings/preferences.json':
            continue
        src = files_root / rel
        dst = repo / rel
        if not src.exists() and not src.is_symlink():
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_symlink():
            dst.unlink(missing_ok=True)
            dst.symlink_to(os.readlink(src))
        else:
            shutil.copy2(src, dst)
        restored += 1
    for rel in manifest.get('deleted', []):
        (repo / rel).unlink(missing_ok=True)
    return restored


def try_session_path(home: Path) -> Path:
    return home / '.local/state/kanso/try-session.json'


def active_desktop_repo(home: Path | None = None) -> Path:
    user_home = home or Path.home()
    session_file = try_session_path(user_home)
    if session_file.is_file():
        try:
            info = json.loads(session_file.read_text(encoding='utf-8'))
            primary = Path(info['primary_repo'])
            if primary.is_dir():
                return primary.resolve()
        except (OSError, KeyError, ValueError):
            pass
    source = runtime_source(user_home)
    if source.is_symlink() and source.resolve().is_dir():
        resolved = source.resolve()
        worktrees = list_worktrees(resolved)
        if worktrees:
            primary_wt = Path(worktrees[0]['path']).resolve()
            if primary_wt.is_dir():
                return primary_wt
        return resolved
    return REPO


def list_worktrees(repo: Path) -> list[dict]:
    raw = git(repo, 'worktree', 'list', '--porcelain', check=False).stdout
    entries: list[dict] = []
    current: dict = {}
    for line in raw.splitlines():
        if not line.strip():
            if current:
                entries.append(current)
                current = {}
            continue
        key, _, value = line.partition(' ')
        if key == 'worktree':
            current['path'] = value.strip()
        elif key == 'HEAD':
            current['head'] = value.strip()
        elif key == 'branch':
            current['branch'] = value.strip().removeprefix('refs/heads/')
        elif key == 'detached':
            current['branch'] = '(detached)'
    if current:
        entries.append(current)
    return entries


def ahead_behind(repo: Path, base_ref: str, target_ref: str) -> tuple[int, int]:
    res = git(repo, 'rev-list', '--left-right', '--count', f'{base_ref}...{target_ref}', check=False)
    if res.returncode != 0 or not res.stdout.strip():
        return 0, 0
    parts = res.stdout.strip().split()
    if len(parts) != 2:
        return 0, 0
    return int(parts[1]), int(parts[0])


def touched_areas(repo: Path, base_ref: str, target_ref: str) -> list[str]:
    diff = git(repo, 'diff', '--name-only', f'{base_ref}...{target_ref}', check=False).stdout.splitlines()
    areas: set[str] = set()
    for path in diff:
        if path.startswith('scripts/speech') or path.startswith('scripts/settings_speech'):
            areas.add('speech')
        elif path.startswith(('scripts/companion', 'scripts/openclaw_', 'scripts/kanso_desktop_mcp', 'scripts/core_plugins', 'scripts/agent_')):
            areas.add('companion')
        elif path.startswith('scripts/settings') or path.startswith('settings/'):
            areas.add('settings')
        elif path.startswith(('scripts/shell', 'scripts/sea_glass', 'native/shell')):
            areas.add('shell')
        elif path.startswith('hypr/'):
            areas.add('hyprland')
        elif path.startswith('kanso/.config/systemd/user/'):
            areas.add('systemd')
        elif path.startswith('packages/'):
            areas.add('packages')
        elif path.startswith('tests/'):
            areas.add('tests')
    return sorted(areas)


def status_report(home: Path | None = None) -> dict:
    user_home = home or Path.home()
    live_repo = active_desktop_repo(user_home)
    live_head = git(live_repo, 'rev-parse', '--short', 'HEAD').stdout.strip()
    live_branch = git(live_repo, 'branch', '--show-current').stdout.strip() or '(detached)'
    live_code, live_runtime = working_tree_changes(live_repo)

    source_link = runtime_source(user_home)
    active_source = str(source_link.resolve()) if source_link.is_symlink() and source_link.exists() else str(live_repo)
    preview_session = None
    if try_session_path(user_home).is_file():
        try:
            preview_session = json.loads(try_session_path(user_home).read_text(encoding='utf-8'))
        except (OSError, ValueError):
            preview_session = None

    worktrees = []
    for wt in list_worktrees(live_repo):
        wt_path = Path(wt['path'])
        if not wt_path.is_dir():
            continue
        code_dirty, runtime_dirty = working_tree_changes(wt_path)
        ref = wt.get('head', 'HEAD')
        ahead, behind = ahead_behind(live_repo, live_head, ref)
        is_live = wt_path.resolve() == live_repo.resolve()
        worktrees.append({
            'path': str(wt_path),
            'branch': wt.get('branch', '(detached)'),
            'head': ref[:7],
            'is_live_desktop': is_live,
            'is_active_runtime_source': str(wt_path.resolve()) == active_source,
            'ahead_of_live': ahead,
            'behind_live': behind,
            'code_changes': len(code_dirty),
            'runtime_changes': len(runtime_dirty),
            'areas': [] if is_live else touched_areas(live_repo, live_head, ref),
        })

    return {
        'live_desktop': {
            'path': str(live_repo),
            'branch': live_branch,
            'head': live_head,
            'active_runtime_source': active_source,
            'preview_active': preview_session is not None,
            'code_changes': live_code,
            'runtime_changes_count': len(live_runtime),
        },
        'worktrees': worktrees,
    }


def deep_merge_dicts(base: dict, incoming: dict) -> dict:
    result = deepcopy(base)
    for key, value in incoming.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = deep_merge_dicts(result[key], value)
        else:
            result[key] = deepcopy(value)
    return result


def extract_unreleased_bullets(changelog_text: str) -> tuple[str, str, str]:
    """Return (header_up_to_unreleased, unreleased_body, rest_from_first_version)."""
    match = re.search(r'^## \[Unreleased\]\s*$', changelog_text, re.M)
    if not match:
        return '', changelog_text, ''
    start = match.end()
    next_heading = re.search(r'^## \[[^\]]+\]', changelog_text[start:], re.M)
    if next_heading:
        end = start + next_heading.start()
        return changelog_text[:start], changelog_text[start:end], changelog_text[end:]
    return changelog_text[:start], changelog_text[start:], ''


def resolve_schema_test_conflict_text(conflict_text: str) -> str | None:
    """Resolve conflicts in tests/test_*.py where one side uses CURRENT_SCHEMA and the other uses a literal int."""
    pattern = re.compile(r'^<<<<<<< [^\n]*\n(.*?)^=======\n(.*?)^>>>>>>> [^\n]*\n', re.M | re.S)
    matches = list(pattern.finditer(conflict_text))
    if not matches:
        return None

    def _choose(match: re.Match[str]) -> str:
        side_a, side_b = match.group(1), match.group(2)
        if 'CURRENT_SCHEMA' in side_a and 'CURRENT_SCHEMA' not in side_b:
            return side_a
        if 'CURRENT_SCHEMA' in side_b and 'CURRENT_SCHEMA' not in side_a:
            return side_b
        if side_a.strip() == side_b.strip():
            return side_a
        raise ValueError('Non-schema test conflict')

    try:
        return pattern.sub(_choose, conflict_text)
    except ValueError:
        return None


def auto_resolve_known_conflicts(worktree: Path, base_commit: str, target_commit: str, source_commit: str) -> list[str]:
    """Resolve additive conflicts in CHANGELOG.md, defaults.json, preferences.json, shortcuts-defaults.json, and schema test assertions."""
    unmerged = git(worktree, 'diff', '--name-only', '--diff-filter=U', check=False).stdout.splitlines()
    resolved: list[str] = []

    for rel_path in unmerged:
        if rel_path == 'CHANGELOG.md':
            ours = git(worktree, 'show', f'{target_commit}:CHANGELOG.md').stdout
            theirs = git(worktree, 'show', f'{source_commit}:CHANGELOG.md').stdout
            base = git(worktree, 'show', f'{base_commit}:CHANGELOG.md').stdout
            header, ours_body, footer = extract_unreleased_bullets(ours)
            _, theirs_body, _ = extract_unreleased_bullets(theirs)
            _, base_body, _ = extract_unreleased_bullets(base)
            base_blocks = {b.strip() for b in re.split(r'\n\s*\n', base_body.strip()) if b.strip()}
            ours_blocks = [b.strip() for b in re.split(r'\n\s*\n', ours_body.strip()) if b.strip()]
            theirs_blocks = [b.strip() for b in re.split(r'\n\s*\n', theirs_body.strip()) if b.strip()]
            new_theirs = [b for b in theirs_blocks if b not in base_blocks and b not in set(ours_blocks)]
            combined_blocks = new_theirs + ours_blocks
            merged_text = header + '\n\n' + '\n\n'.join(combined_blocks) + '\n\n' + footer.lstrip()
            (worktree / rel_path).write_text(merged_text, encoding='utf-8')
            git(worktree, 'add', rel_path)
            resolved.append(rel_path)

        elif rel_path in ('settings/defaults.json', 'settings/preferences.json', 'settings/shortcuts-defaults.json'):
            ours_json = json.loads(git(worktree, 'show', f'{target_commit}:{rel_path}').stdout)
            theirs_json = json.loads(git(worktree, 'show', f'{source_commit}:{rel_path}').stdout)
            merged = deep_merge_dicts(ours_json, theirs_json)
            if 'schema_version' in ours_json and 'schema_version' in theirs_json:
                merged['schema_version'] = max(int(ours_json['schema_version']), int(theirs_json['schema_version']))
            (worktree / rel_path).write_text(json.dumps(merged, indent=2) + '\n', encoding='utf-8')
            git(worktree, 'add', rel_path)
            resolved.append(rel_path)

        elif rel_path.startswith('tests/test_') and rel_path.endswith('.py'):
            raw_conflict = (worktree / rel_path).read_text(encoding='utf-8')
            resolved_test = resolve_schema_test_conflict_text(raw_conflict)
            if resolved_test is not None:
                (worktree / rel_path).write_text(resolved_test, encoding='utf-8')
                git(worktree, 'add', rel_path)
                resolved.append(rel_path)

    still_unmerged = git(worktree, 'diff', '--name-only', '--diff-filter=U', check=False).stdout.splitlines()
    if still_unmerged:
        raise BranchWorkflowError(
            f"Automatic conflict resolution could not resolve: {', '.join(still_unmerged)}. "
            f"Rebase the task branch in its worktree first."
        )
    return resolved


def create_worktree(name: str, home: Path | None = None) -> dict:
    slug = re.sub(r'[^a-zA-Z0-9._-]+', '-', name.strip()).strip('-').lower()
    if not slug:
        raise BranchWorkflowError('Provide a descriptive task name (e.g. my-feature).')
    live_repo = active_desktop_repo(home)
    base_dir = (home or Path.home()) / '.cache/desktop-development/worktrees'
    base_dir.mkdir(parents=True, exist_ok=True)
    wt_path = base_dir / slug
    branch = slug if slug.startswith(('task/', 'feat/', 'fix/')) else f'task/{slug}'

    if wt_path.exists():
        raise BranchWorkflowError(f'Worktree path already exists: {wt_path}')

    head_sha = git(live_repo, 'rev-parse', 'HEAD').stdout.strip()
    git(live_repo, 'worktree', 'add', '-b', branch, str(wt_path), head_sha)

    live_prefs = live_repo / 'settings/preferences.json'
    if live_prefs.is_file():
        shutil.copyfile(live_prefs, wt_path / 'settings/preferences.json')

    return {
        'worktree': str(wt_path),
        'branch': branch,
        'base_head': head_sha[:7],
    }


def resolve_source_worktree_and_branch(target_repo: Path, spec: str | None) -> tuple[Path | None, str]:
    worktrees = list_worktrees(target_repo)
    if not spec:
        cwd = Path.cwd().resolve()
        for wt in worktrees:
            wt_path = Path(wt['path']).resolve()
            if cwd == wt_path or cwd.is_relative_to(wt_path):
                if wt_path == target_repo.resolve():
                    raise BranchWorkflowError(
                        'Already in the live desktop checkout. Specify a branch or run from a task worktree.'
                    )
                return wt_path, wt['branch']
        raise BranchWorkflowError('Specify --branch <branch-or-worktree-path> or run from inside a task worktree.')

    candidate_path = Path(spec).expanduser()
    if candidate_path.is_dir():
        resolved = candidate_path.resolve()
        for wt in worktrees:
            if Path(wt['path']).resolve() == resolved:
                return resolved, wt['branch']
    for wt in worktrees:
        if wt.get('branch') == spec or Path(wt['path']).name == spec or wt.get('branch') == f'task/{spec}':
            return Path(wt['path']).resolve(), wt['branch']
    verify = git(target_repo, 'rev-parse', '--verify', spec, check=False)
    if verify.returncode == 0:
        return None, spec
    raise BranchWorkflowError(f'Unknown branch or worktree: {spec}')


def sync_user_preferences_to(source_prefs_bytes: bytes, target_repo: Path, allow_downgrade: bool = False) -> None:
    prefs_path = target_repo / 'settings/preferences.json'
    prefs_path.write_bytes(source_prefs_bytes)
    init_cmd = [sys.executable, str(target_repo / 'scripts/settings_backend.py'), '--init']
    res = subprocess.run(init_cmd, capture_output=True, text=True, timeout=30)
    if res.returncode != 0 and allow_downgrade and 'newer desktop version' in (res.stderr + res.stdout):
        schema_text = (target_repo / 'scripts/settings_schema.py').read_text(encoding='utf-8')
        match = re.search(r'^CURRENT_SCHEMA\s*=\s*(\d+)', schema_text, re.M)
        if match:
            data = json.loads(source_prefs_bytes.decode('utf-8'))
            data['schema_version'] = int(match.group(1))
            prefs_path.write_text(json.dumps(data, indent=4) + '\n', encoding='utf-8')
            res = subprocess.run(init_cmd, capture_output=True, text=True, timeout=30)
    if res.returncode != 0:
        detail = (res.stderr or res.stdout).strip()
        raise BranchWorkflowError(detail or 'settings_backend.py --init failed')


def affected_services_for_paths(changed_files: set[str] | None) -> dict[str, bool]:
    """Determine which desktop services and configs are affected by changed_files (None = all)."""
    if changed_files is None:
        return {
            'systemd_units': True,
            'kanso-shell.service': True,
            'kanso-switcher.service': True,
            'kanso-launcher.service': True,
            'kanso-speech.service': True,
            'kanso-wallpaper.service': True,
            'kanso-live-wallpaper.service': True,
            'kanso-power.service': True,
            'settings_app': True,
            'hyprland': True,
        }
    prod_files = {p for p in changed_files if is_production_path(p)}
    if not prod_files:
        return {
            'systemd_units': False,
            'kanso_links': False,
            'kanso-shell.service': False,
            'kanso-switcher.service': False,
            'kanso-launcher.service': False,
            'kanso-speech.service': False,
            'kanso-wallpaper.service': False,
            'kanso-live-wallpaper.service': False,
            'kanso-power.service': False,
            'settings_app': False,
            'hyprland': False,
        }

    def _matches(prefixes: tuple[str, ...]) -> bool:
        return any(p == pref or p.startswith(pref) for p in prod_files for pref in prefixes)

    return {
        'systemd_units': _matches(('kanso/.config/systemd/user/',)),
        'kanso_links': _matches(('kanso/',)),
        'kanso-shell.service': _matches((
            'native/shell/',
            'scripts/kanso_shell_bin.py',
            'scripts/glass_shell_session',
            'scripts/shell_',
            'scripts/sea_glass',
            'scripts/companion',
            'scripts/agent_bridge',
            'scripts/agent_skills',
            'scripts/desktop_plugins',
            'scripts/surface_effects',
            'scripts/night_light',
            'scripts/keep_awake',
            'scripts/theme_engine',
            'themes/',
            'assets/shell/',
            'kanso/.config/systemd/user/kanso-shell.service',
        )),
        'kanso-switcher.service': _matches((
            'native/shell/',
            'scripts/kanso_shell_bin.py',
            'scripts/shell_session.py',
            'scripts/start_hyprshell.sh',
            'kanso/.config/systemd/user/kanso-switcher.service',
        )),
        'kanso-launcher.service': _matches((
            'scripts/gtk_menu.py',
            'scripts/app_launcher.sh',
            'scripts/power_menu.sh',
            'scripts/desktop_launch.py',
            'scripts/agent_harnesses.py',
            'scripts/shell_material.py',
            'scripts/shell_motion.py',
            'scripts/shell_typography.py',
            'scripts/y2k_style.py',
            'kanso/.config/systemd/user/kanso-launcher.service',
        )),
        'clipboard_picker': _matches((
            'scripts/clipboard_picker.py',
            'scripts/clipboard_store.py',
            'scripts/clipboard_history.sh',
            'scripts/shell_material.py',
            'scripts/shell_motion.py',
            'scripts/shell_typography.py',
            'scripts/y2k_style.py',
        )),
        'kanso-speech.service': _matches((
            'scripts/speech_',
            'scripts/settings_speech.py',
            'kanso/.config/systemd/user/kanso-speech.service',
        )),
        'kanso-wallpaper.service': _matches((
            'scripts/desktop_wallpaper.py',
            'scripts/shortcut_wallpaper.py',
            'scripts/desktop_session.py',
            'kanso/.config/systemd/user/kanso-wallpaper.service',
        )),
        'kanso-live-wallpaper.service': _matches((
            'scripts/live_wallpaper.py',
            'kanso/.config/systemd/user/kanso-live-wallpaper.service',
        )),
        'kanso-power.service': _matches((
            'scripts/power_daemon.py',
            'scripts/power_policy.py',
            'scripts/thermal_guard.py',
            'scripts/thermal_watch.sh',
            'kanso/.config/systemd/user/kanso-power.service',
        )),
        'settings_app': _matches((
            'scripts/settings',
            'scripts/power_policy.py',
            'scripts/companion',
            'scripts/speech_',
            'scripts/theme_engine',
            'scripts/desktop_plugins',
            'scripts/agent_',
            'scripts/live_wallpaper.py',
            'settings/',
        )),
        'hyprland': _matches((
            'hypr/',
            'themes/',
            'scripts/shortcuts.py',
            'scripts/settings_backend.py',
            'scripts/settings_schema.py',
            'settings/',
        )),
    }


def _unit_is_active(unit: str) -> bool:
    res = subprocess.run(
        ['systemctl', '--user', 'is-active', '--quiet', unit],
        capture_output=True,
        text=True,
        timeout=5,
    )
    return res.returncode == 0


def _seed_kanso_state_from_legacy(user_home: Path, live_repo: Path) -> None:
    """Non-destructively seed missing files in ~/.local/state/kanso from legacy ~/.local/state/zen-dotfiles.

    Preserves ~/.local/state/zen-dotfiles untouched so rollback / `make try-stop` stays lossless.
    """
    kanso_state = user_home / '.local/state/kanso'
    legacy_state = user_home / '.local/state/zen-dotfiles'
    kanso_state.mkdir(parents=True, exist_ok=True)
    skip_names = {
        'development-activation',
        'try-session.json',
        'try-backups',
        'integrations',
        '.managed-by-zen-dotfiles',
    }
    if legacy_state.is_dir():
        for entry in sorted(legacy_state.iterdir()):
            name = entry.name
            if name in skip_names or name.endswith('.lock'):
                continue
            dest = kanso_state / name
            if dest.exists() or dest.is_symlink():
                continue
            try:
                if entry.is_dir() and not entry.is_symlink():
                    shutil.copytree(entry, dest, symlinks=True)
                elif entry.is_file() and not entry.is_symlink():
                    shutil.copy2(entry, dest)
            except OSError:
                continue

    marker = kanso_state / '.managed-by-kanso'
    if not marker.exists() and not marker.is_symlink():
        marker.write_text('managed by kanso\n', encoding='utf-8')

    # Ensure hyprland-theme.lua exists so `hyprctl reload` never fails on fresh/legacy state.
    dest_lua = kanso_state / 'hyprland-theme.lua'
    if not dest_lua.is_file():
        theme_file = kanso_state / 'active-theme'
        mode_file = kanso_state / 'appearance-mode'
        active_theme = theme_file.read_text(encoding='utf-8').strip() if theme_file.is_file() else 'sea-glass'
        active_mode = mode_file.read_text(encoding='utf-8').strip() if mode_file.is_file() else 'dark'
        candidates = [
            live_repo / 'themes' / active_theme / ('hyprland-light.lua' if active_mode == 'light' else 'hyprland.lua'),
            live_repo / 'themes' / 'sea-glass' / 'hyprland.lua',
        ]
        for src_lua in candidates:
            if src_lua.is_file():
                dest_lua.write_text(src_lua.read_text(encoding='utf-8'), encoding='utf-8')
                break


def activate_live_desktop(
    live_repo: Path,
    home: Path | None = None,
    changed_files: set[str] | None = None,
) -> dict:
    """Link units, restart affected active services, reload Hyprland, and verify runtime health."""
    user_home = home or Path.home()
    _seed_kanso_state_from_legacy(user_home, live_repo)
    plan = affected_services_for_paths(changed_files)
    language_changed = bool(changed_files and {'hypr/.config/hypr/hyprland.lua', 'hypr/.config/hypr/hyprland.conf'} <= changed_files)
    if not any(plan.values()):
        return {
            'skipped_reason': 'no production code changed',
            'linked_units': [],
            'restarted_services': [],
            'service_health': {},
            'hyprland_reloaded': False,
            'hyprland_config_ok': True,
            'hyprland_new_session_required': False,
            'errors': [],
        }

    systemd_src = live_repo / 'kanso/.config/systemd/user'
    systemd_dst = user_home / '.config/systemd/user'
    linked_units: list[str] = []
    errors: list[str] = []

    if systemd_src.is_dir():
        systemd_dst.mkdir(parents=True, exist_ok=True)
        for unit in sorted(systemd_src.glob('kanso-*')):
            if not unit.is_file():
                continue
            dest_link = systemd_dst / unit.name
            rel_target = os.path.relpath(unit, systemd_dst)
            if dest_link.is_symlink() or not dest_link.exists():
                if not dest_link.is_symlink() or os.readlink(dest_link) != rel_target:
                    replace_link(dest_link, rel_target)
                    linked_units.append(unit.name)

    for src_rel, dst_rel in (
        ('kanso/.local/bin', '.local/bin'),
        ('kanso/.local/share/applications', '.local/share/applications'),
        ('kanso/.local/share/icons', '.local/share/icons'),
    ):
        src_root = live_repo / src_rel
        dst_root = user_home / dst_rel
        if not src_root.is_dir():
            continue
        for src_file in sorted(src_root.rglob('*')):
            if not src_file.is_file():
                continue
            dest_link = dst_root / src_file.relative_to(src_root)
            if dest_link.exists() and not dest_link.is_symlink():
                continue
            dest_link.parent.mkdir(parents=True, exist_ok=True)
            rel_target = os.path.relpath(src_file, dest_link.parent)
            if not dest_link.is_symlink() or os.readlink(dest_link) != rel_target:
                replace_link(dest_link, rel_target)

    has_systemctl = shutil.which('systemctl') is not None and user_home == Path.home()
    restarted_services: list[str] = []
    service_health: dict[str, str] = {}

    shell_sources_changed = changed_files is None or any(
        p == 'native/shell' or p.startswith('native/shell/') for p in changed_files
    )
    if (
        (plan.get('kanso-shell.service') or plan.get('kanso-switcher.service'))
        and shell_sources_changed
        and (live_repo / 'native/shell/Cargo.toml').is_file()
        and shutil.which('cargo')
    ):
        try:
            build_release(live_repo, home=user_home, install=True)
        except (OSError, subprocess.SubprocessError) as error:
            errors.append(f'kanso-shell build failed: {error}')

    if has_systemctl:
        if linked_units or plan['systemd_units']:
            reload_res = subprocess.run(
                ['systemctl', '--user', 'daemon-reload'],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if reload_res.returncode != 0:
                errors.append(f"systemctl daemon-reload failed: {(reload_res.stderr or reload_res.stdout).strip()}")

        for unit in ('kanso-shell.service', 'kanso-switcher.service', 'kanso-launcher.service', 'kanso-speech.service', 'kanso-wallpaper.service', 'kanso-live-wallpaper.service', 'kanso-power.service'):
            if not plan.get(unit):
                continue
            unit_file = systemd_src / unit
            if not unit_file.is_file():
                continue
            was_active = _unit_is_active(unit)
            was_failed = (not was_active) and (
                subprocess.run(
                    ['systemctl', '--user', 'is-failed', '--quiet', unit],
                    capture_output=True,
                    timeout=5,
                    check=False,
                ).returncode
                == 0
            )
            legacy_unit = unit.replace('kanso-', 'zen-', 1)
            legacy_active = (not was_active) and _unit_is_active(legacy_unit)
            if legacy_active:
                subprocess.run(['systemctl', '--user', 'stop', legacy_unit], capture_output=True, text=True, timeout=10, check=False)
            should_start = (
                was_active
                or was_failed
                or legacy_active
                or (unit in ('kanso-shell.service', 'kanso-launcher.service', 'kanso-speech.service', 'kanso-wallpaper.service', 'kanso-power.service') and bool(os.environ.get('WAYLAND_DISPLAY')))
            )
            if not should_start:
                service_health[unit] = 'inactive (not running)'
                continue
            if was_failed:
                subprocess.run(['systemctl', '--user', 'reset-failed', unit], capture_output=True, text=True, timeout=5, check=False)
            action = 'restart' if was_active else 'start'
            res = subprocess.run(
                ['systemctl', '--user', action, unit],
                capture_output=True,
                text=True,
                timeout=15,
            )
            if res.returncode != 0:
                errors.append(f"systemctl {action} {unit} failed: {(res.stderr or res.stdout).strip()}")
                service_health[unit] = 'failed'
            else:
                restarted_services.append(unit)
                is_up = _unit_is_active(unit)
                service_health[unit] = 'active' if is_up else 'inactive-after-restart'
                if not is_up:
                    errors.append(f"{unit} is not active after {action}")

    if user_home == Path.home() and changed_files and {
        'scripts/device_mode.sh', 'scripts/battery_mode_controller.sh',
    } & changed_files:
        # The session controller sources its policy once at startup. Refresh it
        # on preview, integration and rollback so it reads the active checkout.
        try:
            subprocess.run(
                ['python3', '-c', 'from shell_status import batteries; from settings_backend import Backend; '
                 'batteries() and Backend().restart_charging_controller()'],
                cwd=live_repo / 'scripts', capture_output=True, text=True, timeout=15, check=True,
            )
        except subprocess.CalledProcessError as error:
            errors.append(f'Charging controller restart failed: {error.stderr.strip()}')
        except (OSError, subprocess.TimeoutExpired) as error:
            errors.append(f'Charging controller restart failed: {error}')

    if plan.get('settings_app') and user_home == Path.home():
        subprocess.run(['pkill', '-f', 'scripts/settings_app.py'], check=False, timeout=5)
    if plan.get('kanso-launcher.service') and user_home == Path.home():
        subprocess.run(['pkill', '-f', 'scripts/gtk_menu.py power'], check=False, timeout=5)
    if plan.get('clipboard_picker') and user_home == Path.home():
        subprocess.run(['pkill', '-f', 'scripts/clipboard_picker.py'], check=False, timeout=5)
        warm_script = live_repo / 'scripts/clipboard_history.sh'
        if os.environ.get('WAYLAND_DISPLAY') and warm_script.is_file():
            try:
                subprocess.Popen(
                    [str(warm_script), '--warm'],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            except OSError:
                pass

    hypr_reloaded = False
    hypr_config_ok = True
    if plan.get('hyprland') and not language_changed and shutil.which('hyprctl') and user_home == Path.home():
        theme_file = user_home / '.local/state/kanso/active-theme'
        mode_file = user_home / '.local/state/kanso/appearance-mode'
        if theme_file.is_file():
            active_theme = theme_file.read_text().strip()
            active_mode = mode_file.read_text().strip() if mode_file.is_file() else 'dark'
            src_lua = live_repo / 'themes' / active_theme / ('hyprland-light.lua' if active_mode == 'light' else 'hyprland.lua')
            if src_lua.is_file():
                dest_lua = user_home / '.local/state/kanso/hyprland-theme.lua'
                dest_lua.write_text(src_lua.read_text(encoding='utf-8'), encoding='utf-8')
        res = subprocess.run(['hyprctl', 'reload'], capture_output=True, text=True, timeout=5)
        hypr_reloaded = res.returncode == 0
        if not hypr_reloaded:
            errors.append(f"hyprctl reload failed: {(res.stderr or res.stdout).strip()}")
        err_res = subprocess.run(['hyprctl', 'configerrors'], capture_output=True, text=True, timeout=5)
        err_text = (err_res.stdout or '').strip()
        if err_text:
            hypr_config_ok = False
            errors.append(f"hyprctl configerrors: {err_text}")

    return {
        'linked_units': linked_units,
        'restarted_services': restarted_services,
        'service_health': service_health,
        'hyprland_reloaded': hypr_reloaded,
        'hyprland_config_ok': hypr_config_ok if not language_changed else None,
        'hyprland_new_session_required': language_changed,
        'errors': errors,
    }


def _repoint_runtime_links(target_repo: Path, user_home: Path) -> tuple[dict[str, str], list[str]]:
    """Point ~/.local/share/kanso/source, ~/.config/hypr/*, and ~/.config/systemd/user/kanso-*.service at target_repo."""
    previous_links: dict[str, str] = {}
    created_links: list[str] = []
    source_link = runtime_source(user_home)
    source_link.parent.mkdir(parents=True, exist_ok=True)
    links = [(source_link, str(target_repo.resolve()))]

    hypr_dst = user_home / '.config/hypr'
    hypr_src = _repo_subpath(target_repo, 'configs/hypr/.config/hypr', 'hypr/.config/hypr')
    inactive_config = None
    if hypr_dst.is_dir() and hypr_src.is_dir():
        for active, inactive in (('hyprland.lua', 'hyprland.conf'), ('hyprland.conf', 'hyprland.lua')):
            if (hypr_src / active).is_file() and not (hypr_src / inactive).exists():
                inactive_config = hypr_dst / inactive
                break
        for conf in sorted(hypr_src.glob('*')):
            link = hypr_dst / conf.name
            links.append((link, os.path.relpath(conf, hypr_dst)))

    systemd_dst = user_home / '.config/systemd/user'
    systemd_src = _repo_subpath(target_repo, 'configs/kanso/.config/systemd/user', 'kanso/.config/systemd/user')
    if systemd_src.is_dir():
        systemd_dst.mkdir(parents=True, exist_ok=True)
        for unit in sorted(systemd_src.glob('kanso-*')):
            if unit.is_file():
                link = systemd_dst / unit.name
                links.append((link, os.path.relpath(unit, systemd_dst)))

    bin_dst = user_home / '.local/bin'
    bin_src = _repo_subpath(target_repo, 'configs/kanso/.local/bin', 'kanso/.local/bin')
    if bin_src.is_dir():
        bin_dst.mkdir(parents=True, exist_ok=True)
        for wrapper in sorted(bin_src.iterdir()):
            if wrapper.is_file():
                link = bin_dst / wrapper.name
                links.append((link, os.path.relpath(wrapper, bin_dst)))

    fastfetch_dst = user_home / '.config/fastfetch'
    fastfetch_src = _repo_subpath(target_repo, 'configs/fastfetch/.config/fastfetch', 'fastfetch/.config/fastfetch')
    if fastfetch_src.is_dir():
        fastfetch_dst.mkdir(parents=True, exist_ok=True)
        for ff_file in sorted(fastfetch_src.iterdir()):
            if ff_file.is_file():
                link = fastfetch_dst / ff_file.name
                links.append((link, os.path.relpath(ff_file, fastfetch_dst)))

    apps_src = _repo_subpath(target_repo, 'configs/kanso/.local/share/applications', 'kanso/.local/share/applications')
    if apps_src.is_dir():
        apps_dst = user_home / '.local/share/applications'
        apps_dst.mkdir(parents=True, exist_ok=True)
        for desktop_file in sorted(apps_src.glob('org.kanso_os.*.desktop')):
            if desktop_file.is_file():
                links.append((apps_dst / desktop_file.name, os.path.relpath(desktop_file, apps_dst)))

    icons_src = _repo_subpath(target_repo, 'configs/kanso/.local/share/icons', 'kanso/.local/share/icons')
    if icons_src.is_dir():
        icons_dst = user_home / '.local/share/icons'
        for icon_file in sorted(icons_src.rglob('*')):
            if icon_file.is_file():
                dest_icon = icons_dst / icon_file.relative_to(icons_src)
                dest_icon.parent.mkdir(parents=True, exist_ok=True)
                links.append((dest_icon, os.path.relpath(icon_file, dest_icon.parent)))

    kanso_logo_src = target_repo / 'assets/brand/kanso-logo.svg'
    if kanso_logo_src.is_file():
        icon_dst = user_home / '.local/share/icons/hicolor/scalable/apps'
        icon_dst.mkdir(parents=True, exist_ok=True)
        icon_link = icon_dst / 'kanso.svg'
        links.append((icon_link, os.path.relpath(kanso_logo_src, icon_dst)))
        stale_cache = user_home / '.local/share/icons/hicolor/icon-theme.cache'
        if stale_cache.is_file() and not stale_cache.is_symlink():
            stale_cache.unlink(missing_ok=True)

    for link, _ in links:
        if link.is_symlink():
            previous_links[str(link)] = os.readlink(link)
        elif link.exists():
            raise BranchWorkflowError(f'Refusing to replace non-symlink: {link}')
        else:
            created_links.append(str(link))
    if inactive_config is not None:
        if inactive_config.is_symlink():
            previous_links[str(inactive_config)] = os.readlink(inactive_config)
        elif inactive_config.exists():
            raise BranchWorkflowError(f'Refusing to hide non-symlink: {inactive_config}')
    for link, target in links:
        replace_link(link, target)
    if inactive_config is not None and inactive_config.is_symlink():
        inactive_config.unlink()

    return previous_links, created_links


def migrate_legacy_preview_shortcuts(primary_repo: Path, target_repo: Path) -> None:
    """Carry user-edited legacy chords into a Lua preview without changing the original."""
    old = primary_repo / 'hypr/.config/hypr/hyprland.conf'
    new = target_repo / 'hypr/.config/hypr/hyprland.lua'
    if not old.is_file() or not new.is_file() or (primary_repo / 'hypr/.config/hypr/hyprland.lua').exists():
        return
    baseline = git(primary_repo, 'show', 'HEAD:hypr/.config/hypr/hyprland.conf').stdout

    def without_chords(text: str) -> list[str]:
        result = []
        for raw in text.splitlines():
            match = re.match(r'^\s*(bind[a-z]*)\s*=\s*[^,]*,\s*[^,]*,(.*)', raw)
            result.append(f'{match[1]}:{match[2].strip()}' if match else raw)
        return result

    if without_chords(old.read_text()) != without_chords(baseline):
        raise BranchWorkflowError('Your legacy Hyprland config has custom changes beyond shortcuts; migrate those before previewing Lua. The original file is untouched.')
    from settings_shortcuts import _legacy_bindings, bindings, replace_chords
    legacy = _legacy_bindings(primary_repo)[1]
    current = bindings(target_repo)[1]
    if set(legacy) != set(current):
        raise BranchWorkflowError('Some customized legacy shortcut actions cannot be migrated automatically; the original file is untouched.')
    changes = {identity: (group[0]['modifiers'], group[0]['key']) for identity, group in legacy.items()}
    new.write_text(replace_chords(target_repo, changes), encoding='utf-8')


def stop_try_worktree(home: Path | None = None) -> dict:
    """Restore the primary desktop checkout after a `make try` preview session."""
    t0 = time.monotonic()
    user_home = home or Path.home()
    session_file = try_session_path(user_home)
    if not session_file.is_file():
        raise BranchWorkflowError('No active worktree preview session to stop.')

    session = json.loads(session_file.read_text(encoding='utf-8'))
    primary_repo = Path(session['primary_repo']).resolve()
    wt_path = Path(session['worktree']).resolve()
    backup_dir = Path(session['backup_dir'])

    # Restore saved symlinks and remove any newly-linked preview units
    saved_links: dict[str, str] = session.get('previous_links', {})
    for link_str, old_target in saved_links.items():
        link_path = Path(link_str)
        if link_path.parent.is_dir():
            replace_link(link_path, old_target)

    for link_str in session.get('created_links', []):
        link = Path(link_str)
        if link.is_symlink():
            link.unlink()

    if backup_dir.is_dir():
        before_prefs = backup_dir / 'preferences.before.json'
        if before_prefs.is_file():
            sync_user_preferences_to(before_prefs.read_bytes(), primary_repo, allow_downgrade=True)
        restore_all_runtime_state(primary_repo, backup_dir)

    session_file.unlink(missing_ok=True)
    changed = set(
        git(primary_repo, 'diff', '--name-only', f"HEAD...{session['branch']}", check=False).stdout.splitlines()
    ) or None
    activation = activate_live_desktop(primary_repo, user_home, changed_files=changed)
    return {
        'stopped_preview_worktree': str(wt_path),
        'restored_live_desktop': str(primary_repo),
        'activation': activation,
        'timings_ms': {'total': _ms(t0)},
    }


def try_worktree(
    spec: str | None = None,
    page: str | None = None,
    stop: bool = False,
    home: Path | None = None,
) -> dict:
    """Preview a complete worktree on the live desktop (reversible with `make try-stop`)."""
    if stop:
        return stop_try_worktree(home=home)

    t0 = time.monotonic()
    user_home = home or Path.home()
    primary_repo = active_desktop_repo(user_home)
    wt_path, branch = resolve_source_worktree_and_branch(primary_repo, spec)
    if wt_path is None:
        raise BranchWorkflowError('`try` requires a checked-out worktree path or branch with a worktree.')

    t_prep = time.monotonic()
    session_file = try_session_path(user_home)
    session_file.parent.mkdir(parents=True, exist_ok=True)

    # Only snapshot primary_repo on the first `try` before links are repointed
    if not session_file.is_file():
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
        backup_dir = user_home / '.local/state/kanso/try-backups' / f'{stamp}-{wt_path.name}'
        backup_runtime_state(primary_repo, backup_dir)
    else:
        existing_session = json.loads(session_file.read_text(encoding='utf-8'))
        backup_dir = Path(existing_session['backup_dir'])

    prep_ms = _ms(t_prep)
    t_sync = time.monotonic()

    migrate_legacy_preview_shortcuts(primary_repo, wt_path)
    live_prefs = (primary_repo / 'settings/preferences.json').read_bytes()
    sync_user_preferences_to(live_prefs, wt_path)
    changed_in_wt = set(
        git(primary_repo, 'diff', '--name-only', f'HEAD...{branch}', check=False).stdout.splitlines()
    )
    restored_artwork = restore_preserved_artwork(wt_path, backup_dir, changed_in_wt)

    # Track every introduced link, including Hyprland files, across preview switches.
    previous_links, created_links = _repoint_runtime_links(wt_path, user_home)

    if not session_file.is_file():
        session_data = {
            'primary_repo': str(primary_repo),
            'worktree': str(wt_path),
            'branch': branch,
            'backup_dir': str(backup_dir),
            'previous_links': previous_links,
            'created_links': created_links,
        }
        session_file.write_text(json.dumps(session_data, indent=2) + '\n', encoding='utf-8')
    else:
        session_data = existing_session
        original = session_data.setdefault('previous_links', {})
        created = set(session_data.setdefault('created_links', []))
        for link, target in previous_links.items():
            if link not in created:
                original.setdefault(link, target)
        created.update(link for link in created_links if link not in original)
        session_data.update(worktree=str(wt_path), branch=branch, created_links=sorted(created))
        session_file.write_text(json.dumps(session_data, indent=2) + '\n', encoding='utf-8')

    sync_ms = _ms(t_sync)
    t_act = time.monotonic()
    activation = activate_live_desktop(wt_path, user_home, changed_files=changed_in_wt or None)
    act_ms = _ms(t_act)

    launched = None
    if page and user_home == Path.home():
        subprocess.run(['pkill', '-f', 'scripts/settings_app.py'], check=False, timeout=5)
        subprocess.Popen(
            [sys.executable, str(wt_path / 'scripts/settings_app.py'), '--page', page],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        launched = f'settings_app.py --page {page}'

    return {
        'worktree': str(wt_path),
        'branch': branch,
        'ready_to_test': len(activation['errors']) == 0 and not activation['hyprland_new_session_required'],
        'preferences_synced': True,
        'preserved_artwork_files': restored_artwork,
        'runtime_source_switched': str(runtime_source(user_home)),
        'stop_command': 'make try-stop',
        'launched': launched,
        'activation': activation,
        'timings_ms': {
            'prepare_and_backup': prep_ms,
            'preferences_and_links': sync_ms,
            'service_activation': act_ms,
            'total': _ms(t0),
        },
    }


def _vm_baseline_impact(changed_files: set[str] | list[str]) -> list[str]:
    """Classify whether integrated files require refreshing the VM golden baseline."""
    if not changed_files:
        return []
    vm_dir = str(SCRIPT_DIR / 'vm')
    if vm_dir not in sys.path:
        sys.path.insert(0, vm_dir)
    try:
        from freshness import baseline_impact_for_paths
        return baseline_impact_for_paths(changed_files)
    except Exception:
        return []


def _find_previous_task_receipt(receipts_root: Path, branch: str, current_head: str) -> tuple[str | None, str | None]:
    """If the most recent receipt was for the same branch and ended at current_head, chain to its task_base."""
    if not receipts_root.is_dir():
        return None, None
    candidates = sorted([d for d in receipts_root.iterdir() if (d / 'receipt.json').is_file()], reverse=True)
    if not candidates:
        return None, None
    try:
        latest = json.loads((candidates[0] / 'receipt.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None, None
    if latest.get('branch') == branch and latest.get('integrated_head') == current_head:
        return (
            latest.get('task_base_head') or latest.get('previous_head'),
            latest.get('task_base_receipt') or candidates[0].name,
        )
    return None, None


def integrate_branch(spec: str | None = None, home: Path | None = None) -> dict:
    t0 = time.monotonic()
    user_home = home or Path.home()

    # If a `make try` preview session was active, cleanly restore the primary repo links first
    if try_session_path(user_home).is_file():
        stop_try_worktree(home=user_home)

    live_repo = active_desktop_repo(user_home)
    wt_path, branch = resolve_source_worktree_and_branch(live_repo, spec)

    t_prep = time.monotonic()
    live_code_changes, live_runtime_changes = working_tree_changes(live_repo)

    if wt_path is not None:
        wt_code_changes, _ = working_tree_changes(wt_path)
        if wt_code_changes:
            raise BranchWorkflowError(
                f"Task worktree ({wt_path}) has uncommitted code changes: {', '.join(wt_code_changes[:8])}. "
                f"Commit your task in the worktree first."
            )

    prev_head = git(live_repo, 'rev-parse', 'HEAD').stdout.strip()
    source_head = git(live_repo, 'rev-parse', branch).stdout.strip()
    live_prefs_bytes = (live_repo / 'settings/preferences.json').read_bytes()

    receipts_root = user_home / '.local/state/kanso/integrations'
    receipts_root.mkdir(parents=True, exist_ok=True)
    task_base_head, task_base_receipt = _find_previous_task_receipt(receipts_root, branch, prev_head)

    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
    slug = re.sub(r'[^a-zA-Z0-9._-]+', '-', branch)
    receipt_dir = receipts_root / f'{stamp}-{slug}'
    receipt_dir.mkdir(parents=True, exist_ok=True)

    # Transactionally archive all modified/untracked runtime-generated files, not just preferences.json
    runtime_manifest = backup_runtime_state(live_repo, receipt_dir, live_runtime_changes)
    prep_ms = _ms(t_prep)

    t_git = time.monotonic()
    is_descendant = git(live_repo, 'merge-base', '--is-ancestor', prev_head, source_head, check=False).returncode == 0
    auto_resolved: list[str] = []

    if not is_descendant:
        base_commit = git(live_repo, 'merge-base', prev_head, source_head).stdout.strip()
        if wt_path is not None:
            _, wt_runtime = working_tree_changes(wt_path)
            clean_runtime_changes(wt_path, wt_runtime)
            rebase_res = git(wt_path, 'rebase', prev_head, check=False)
            if rebase_res.returncode != 0:
                git(wt_path, 'rebase', '--abort', check=False)
                merge_res = git(wt_path, 'merge', '--no-edit', prev_head, check=False)
                if merge_res.returncode != 0:
                    auto_resolved = auto_resolve_known_conflicts(wt_path, base_commit, prev_head, source_head)
                    git(wt_path, 'commit', '--no-edit')
            source_head = git(wt_path, 'rev-parse', 'HEAD').stdout.strip()
        else:
            with tempfile.TemporaryDirectory(prefix='kanso-integrate-') as tmp_dir:
                tmp_wt = Path(tmp_dir) / 'wt'
                git(live_repo, 'worktree', 'add', '--detach', str(tmp_wt), source_head)
                try:
                    merge_res = git(tmp_wt, 'merge', '--no-edit', prev_head, check=False)
                    if merge_res.returncode != 0:
                        auto_resolved = auto_resolve_known_conflicts(tmp_wt, base_commit, prev_head, source_head)
                        git(tmp_wt, 'commit', '--no-edit')
                    source_head = git(tmp_wt, 'rev-parse', 'HEAD').stdout.strip()
                    git(live_repo, 'branch', '-f', branch, source_head)
                finally:
                    git(live_repo, 'worktree', 'remove', '--force', str(tmp_wt), check=False)

    changed_files = set(git(live_repo, 'diff', '--name-only', prev_head, source_head, check=False).stdout.splitlines())
    production_code_changed = any(is_production_path(p) for p in changed_files)
    overlap = [path for path in live_code_changes if any(
        path == changed or path.startswith(changed + '/') or changed.startswith(path + '/') for changed in changed_files)]
    if overlap:
        raise BranchWorkflowError('Integration overlaps uncommitted code changes: ' + ', '.join(overlap[:8]))

    # Only reset runtime files if Git needs to update them or production code changed
    conflicting_runtime = [p for p in live_runtime_changes if p in changed_files] if not production_code_changed else live_runtime_changes
    clean_runtime_changes(live_repo, conflicting_runtime)

    try:
        git(live_repo, 'merge', '--ff-only', source_head)
    except BaseException:
        (live_repo / 'settings/preferences.json').write_bytes(live_prefs_bytes)
        restore_all_runtime_state(live_repo, receipt_dir)
        raise
    git_ms = _ms(t_git)

    t_runtime = time.monotonic()
    restored_artwork = 0
    if production_code_changed:
        sync_user_preferences_to(live_prefs_bytes, live_repo)
        restored_artwork = restore_preserved_artwork(live_repo, receipt_dir, changed_files)
    elif conflicting_runtime:
        (live_repo / 'settings/preferences.json').write_bytes(live_prefs_bytes)
        restored_artwork = restore_preserved_artwork(live_repo, receipt_dir, set())
    runtime_ms = _ms(t_runtime)

    t_act = time.monotonic()
    activation = activate_live_desktop(live_repo, user_home, changed_files=changed_files)
    act_ms = _ms(t_act)

    vm_impact = _vm_baseline_impact(changed_files)
    receipt_data = {
        'timestamp': stamp,
        'branch': branch,
        'previous_head': prev_head,
        'integrated_head': source_head,
        'task_base_head': task_base_head or prev_head,
        'task_base_receipt': task_base_receipt or receipt_dir.name,
        'changed_files_count': len(changed_files),
        'production_code_changed': production_code_changed,
        'auto_resolved_files': auto_resolved,
        'backed_up_runtime_files': len(runtime_manifest.get('saved', [])),
        'preserved_artwork_files': restored_artwork,
        'ready_to_test': len(activation.get('errors', [])) == 0,
        'vm_baseline_refresh_needed': bool(vm_impact),
        'vm_baseline_impact': vm_impact,
        'validation': 'not_run (desktop is live immediately; run `make test` or `make check` separately when certifying)',
        'activation': activation,
        'timings_ms': {
            'prepare_and_backup': prep_ms,
            'git_reconcile': git_ms,
            'preferences_and_runtime': runtime_ms,
            'service_activation': act_ms,
            'total': _ms(t0),
        },
        'receipt_dir': str(receipt_dir),
    }
    if vm_impact:
        receipt_data['vm_baseline_hint'] = 'Run `make lab-refresh` to incrementally update the VM golden baseline.'
    (receipt_dir / 'receipt.json').write_text(json.dumps(receipt_data, indent=2) + '\n', encoding='utf-8')
    if activation.get('errors'):
        raise BranchWorkflowError(
            f"Integrated {source_head[:7]}, but service activation reported errors: {'; '.join(activation['errors'])}"
        )
    return receipt_data


def rollback_integration(receipt_id: str | None = None, step_only: bool = False, home: Path | None = None) -> dict:
    t0 = time.monotonic()
    user_home = home or Path.home()
    if try_session_path(user_home).is_file():
        stop_try_worktree(home=user_home)

    live_repo = active_desktop_repo(user_home)
    receipts_root = user_home / '.local/state/kanso/integrations'
    if not receipts_root.is_dir():
        raise BranchWorkflowError('No integration receipts found to roll back.')

    candidates = sorted([d for d in receipts_root.iterdir() if (d / 'receipt.json').is_file()], reverse=True)
    if not candidates:
        raise BranchWorkflowError('No integration receipts found to roll back.')

    chosen = candidates[0]
    if receipt_id:
        matches = [d for d in candidates if d.name == receipt_id or receipt_id in d.name]
        if not matches:
            raise BranchWorkflowError(f'No integration receipt matching: {receipt_id}')
        chosen = matches[0]
    elif not step_only:
        # Default to rolling back the complete task branch if follow-up commits were integrated
        latest_info = json.loads((chosen / 'receipt.json').read_text(encoding='utf-8'))
        base_receipt_name = latest_info.get('task_base_receipt')
        if base_receipt_name and (receipts_root / base_receipt_name / 'receipt.json').is_file():
            chosen = receipts_root / base_receipt_name

    info = json.loads((chosen / 'receipt.json').read_text(encoding='utf-8'))
    prev_head = info['previous_head']
    current_head = git(live_repo, 'rev-parse', 'HEAD').stdout.strip()
    before_prefs = (chosen / 'preferences.before.json').read_bytes()

    live_code_changes, live_runtime_changes = working_tree_changes(live_repo)
    changed_files = set(git(live_repo, 'diff', '--name-only', prev_head, current_head, check=False).stdout.splitlines())
    overlap = [path for path in live_code_changes if any(
        path == changed or path.startswith(changed + '/') or changed.startswith(path + '/') for changed in changed_files)]
    if overlap:
        raise BranchWorkflowError('Rollback overlaps uncommitted code changes: ' + ', '.join(overlap[:8]))
    clean_runtime_changes(live_repo, live_runtime_changes)
    # Git refuses overlap and preserves edits to paths outside this integration.
    git(live_repo, 'reset', '--keep', prev_head)
    sync_user_preferences_to(before_prefs, live_repo, allow_downgrade=True)
    restored_runtime = restore_all_runtime_state(live_repo, chosen)
    activation = activate_live_desktop(live_repo, user_home, changed_files=changed_files or None)
    return {
        'rolled_back_from': current_head[:7],
        'restored_head': prev_head[:7],
        'receipt': str(chosen),
        'restored_runtime_files': restored_runtime,
        'activation': activation,
        'timings_ms': {'total': _ms(t0)},
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command')

    sub.add_parser('status', help='Show live desktop branch, active worktrees, and integration readiness')

    wt_parser = sub.add_parser('worktree', help='Create an isolated task worktree from the live desktop HEAD')
    wt_parser.add_argument('name', help='Short task name (e.g. speech-to-text)')

    try_parser = sub.add_parser('try', help='Preview a worktree across the full desktop (reversible with --stop)')
    try_parser.add_argument('--branch', '-b', default=None, help='Worktree name, branch, or path')
    try_parser.add_argument('--page', '-p', default=None, help='Settings page to open from the worktree')
    try_parser.add_argument('--stop', action='store_true', help='Stop the active worktree preview and restore the primary checkout')

    int_parser = sub.add_parser('integrate', help='Rebase/merge a task branch into the live desktop and activate it')
    int_parser.add_argument('branch', nargs='?', default=None, help='Branch name or worktree path (defaults to current worktree)')

    rb_parser = sub.add_parser('rollback', help='Roll back the live desktop to the pre-task integration receipt')
    rb_parser.add_argument('receipt', nargs='?', default=None, help='Optional receipt ID')
    rb_parser.add_argument('--step', action='store_true', help='Roll back only the single latest integration commit instead of the whole task')

    args = parser.parse_args()
    try:
        if args.command in (None, 'status'):
            print(json.dumps(status_report(), indent=2))
        elif args.command == 'worktree':
            print(json.dumps(create_worktree(args.name), indent=2))
        elif args.command == 'try':
            print(json.dumps(try_worktree(args.branch, args.page, stop=args.stop), indent=2))
        elif args.command == 'integrate':
            print(json.dumps(integrate_branch(args.branch), indent=2))
        elif args.command == 'rollback':
            print(json.dumps(rollback_integration(args.receipt, step_only=args.step), indent=2))
        return 0
    except BranchWorkflowError as error:
        print(f'desktop_branch: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
