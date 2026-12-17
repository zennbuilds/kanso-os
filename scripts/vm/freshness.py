"""Classify VM baseline drift and plan incremental, disk-safe baseline refreshes."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / 'scripts'))

PACKAGE_FILES = ('packages/pacman.txt', 'packages/aur.txt')
STOW_MANIFEST = 'packages/stow.txt'
PROVISION_FILE = 'scripts/vm/provision.sh'
RUST_SHELL_PREFIX = 'native/shell/'
SYSTEM_ASSET_PREFIXES = (
    'system/',
    'greeter/',
    'plymouth/',
    'transitions/',
    'scripts/system/',
)

DEFAULT_MAX_ARCH_AGE_DAYS = 14
DEFAULT_STALE_ARCH_AGE_DAYS = 28
DEFAULT_MAX_COMMITS_BEHIND = 25
MIN_COPY_HEADROOM_GB = 2.0


def _is_runtime_generated(rel_path: str) -> bool:
    try:
        from desktop_branch import is_runtime_generated
        return is_runtime_generated(rel_path)
    except Exception:
        return False


def _relevant_for_fingerprint(rel_path: str) -> bool:
    return (
        rel_path in PACKAGE_FILES
        or rel_path == STOW_MANIFEST
        or rel_path == PROVISION_FILE
        or _is_stow_path(rel_path)
        or _is_rust_shell_path(rel_path)
        or _is_system_asset_path(rel_path)
    )


def _repo_files(repo: Path) -> tuple[dict[str, dict], str | None, str | None]:
    """Return (relevant_files_map, version, revision) for a checkout or plain directory."""
    repo = Path(repo).resolve()
    revision = None
    if (repo / '.git').exists():
        listed = subprocess.run(
            ['git', '-C', str(repo), 'ls-files', '-z', '--cached', '--others', '--exclude-standard'],
            check=True,
            capture_output=True,
            timeout=30,
        )
        names = sorted(os.fsdecode(n) for n in listed.stdout.split(b'\0') if n)
        rev = subprocess.run(
            ['git', '-C', str(repo), 'rev-parse', 'HEAD'],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if rev.returncode == 0:
            revision = rev.stdout.strip()
    else:
        names = []
        for root, dirs, filenames in os.walk(repo):
            dirs[:] = sorted(d for d in dirs if d not in {'.git', '__pycache__', 'target'})
            for filename in sorted(filenames):
                names.append((Path(root) / filename).relative_to(repo).as_posix())
        names.sort()

    files: dict[str, dict] = {}
    for rel in names:
        if not _relevant_for_fingerprint(rel):
            continue
        full = repo / rel
        if full.is_symlink():
            files[rel] = {'link': os.readlink(full)}
        elif full.is_file():
            with full.open('rb') as handle:
                files[rel] = {
                    'sha256': hashlib.file_digest(handle, 'sha256').hexdigest(),
                    'mode': full.stat().st_mode & 0o777,
                }
    version_file = repo / 'VERSION'
    version = version_file.read_text().strip() if version_file.is_file() else None
    return files, version, revision


def _hash_payload(payload) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()
    return hashlib.sha256(encoded).hexdigest()


def _is_stow_path(rel_path: str) -> bool:
    return '/.config/' in rel_path or '/.local/' in rel_path


def _is_rust_shell_path(rel_path: str) -> bool:
    return rel_path.startswith(RUST_SHELL_PREFIX) and not rel_path.startswith('native/shell/target/')


def _is_system_asset_path(rel_path: str) -> bool:
    return any(rel_path.startswith(prefix) for prefix in SYSTEM_ASSET_PREFIXES) and not _is_runtime_generated(rel_path)


def baseline_impact_for_paths(paths) -> list[str]:
    """Classify which VM baseline areas are affected by a set of repo-relative paths."""
    areas: set[str] = set()
    for raw in paths:
        rel = Path(raw).as_posix().lstrip('./')
        if rel in PACKAGE_FILES:
            areas.add('packages')
        if rel == STOW_MANIFEST or _is_stow_path(rel):
            areas.add('stow_layout')
        if _is_rust_shell_path(rel):
            areas.add('rust_shell')
        if _is_system_asset_path(rel):
            areas.add('system_assets')
        if rel == PROVISION_FILE:
            areas.add('provision')
    order = ('packages', 'stow_layout', 'rust_shell', 'system_assets', 'provision')
    return [area for area in order if area in areas]


def compute_fingerprint(repo: Path = REPO) -> dict:
    """Compute a deterministic fingerprint of inputs that live source deploy cannot update alone."""
    files, version, revision = _repo_files(repo)

    packages_map = {name: files[name] for name in PACKAGE_FILES if name in files}
    # Track stow package list + structural Stow paths (file vs link), not ordinary file content edits.
    stow_entries = {
        name: ('link' if 'link' in meta else 'file')
        for name, meta in files.items()
        if _is_stow_path(name)
    }
    stow_payload = {
        'manifest': files.get(STOW_MANIFEST),
        'entries': stow_entries,
    }
    rust_map = {name: meta for name, meta in files.items() if _is_rust_shell_path(name)}
    system_map = {name: meta for name, meta in files.items() if _is_system_asset_path(name)}
    provision_meta = files.get(PROVISION_FILE)

    return {
        'schema': 1,
        'version': version,
        'revision': revision,
        'packages': _hash_payload(packages_map),
        'stow_layout': _hash_payload(stow_payload),
        'rust_shell': _hash_payload(rust_map),
        'system_assets': _hash_payload(system_map),
        'provision': _hash_payload(provision_meta),
    }


def _commits_behind(repo: Path, baseline_revision: str | None) -> int | None:
    if not baseline_revision or not (Path(repo) / '.git').exists():
        return None
    try:
        result = subprocess.run(
            ['git', '-C', str(repo), 'rev-list', '--count', f'{baseline_revision}..HEAD'],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if result.returncode != 0:
            return None
        return int(result.stdout.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def assess_freshness(
    repo: Path,
    metadata: dict | None,
    *,
    now: float | None = None,
    max_arch_age_days: int = DEFAULT_MAX_ARCH_AGE_DAYS,
    stale_arch_age_days: int = DEFAULT_STALE_ARCH_AGE_DAYS,
    max_commits_behind: int = DEFAULT_MAX_COMMITS_BEHIND,
) -> dict:
    """Compare the current checkout against a golden/checkpoint baseline metadata record."""
    now = time.time() if now is None else float(now)
    current = compute_fingerprint(repo)
    if not metadata:
        return {
            'status': 'missing',
            'drifted_areas': ['packages', 'stow_layout', 'rust_shell', 'system_assets'],
            'reasons': ['No healthy baseline metadata is registered.'],
            'refresh_plan': ['deploy', 'packages', 'stow_layout', 'rust_shell', 'system_assets', 'fstrim', 'reboot'],
            'recommended_command': 'python3 scripts/vm/agent.py baseline refresh',
            'current_fingerprint': current,
            'baseline_fingerprint': None,
            'arch_age_days': None,
            'commits_behind': None,
            'version_changed': False,
        }

    recorded = metadata.get('baseline_fingerprint')
    arch_ts = metadata.get('arch_updated_at') or metadata.get('time')
    arch_age_days = round(max(0.0, (now - float(arch_ts)) / 86400.0), 1) if arch_ts else None

    if not recorded or recorded.get('schema') != 1:
        reasons = ['Baseline predates freshness tracking; run one incremental refresh to record fingerprints.']
        if arch_age_days is not None and arch_age_days >= max_arch_age_days:
            reasons.append(f'Guest Arch packages are {arch_age_days:g} days old (threshold {max_arch_age_days}d).')
        plan = ['deploy', 'packages', 'stow_layout', 'rust_shell', 'system_assets', 'fstrim', 'reboot']
        if arch_age_days is not None and arch_age_days >= stale_arch_age_days:
            plan.insert(1, 'sysupgrade')
        return {
            'status': 'needs-refresh',
            'legacy_metadata': True,
            'drifted_areas': ['packages', 'stow_layout', 'rust_shell', 'system_assets'],
            'reasons': reasons,
            'refresh_plan': plan,
            'recommended_command': 'python3 scripts/vm/agent.py baseline refresh' + (' --sysupgrade' if 'sysupgrade' in plan else ''),
            'current_fingerprint': current,
            'baseline_fingerprint': None,
            'arch_age_days': arch_age_days,
            'commits_behind': None,
            'version_changed': False,
        }

    area_labels = {
        'packages': 'Runtime package list (packages/pacman.txt or packages/aur.txt) changed',
        'stow_layout': 'Stow package layout or config symlink paths changed',
        'rust_shell': 'Native kanso-shell Rust source changed (rebuild required)',
        'system_assets': 'Managed system/greeter/Plymouth/transition assets changed',
        'provision': 'VM provisioning script (scripts/vm/provision.sh) changed',
    }
    drifted = [
        area
        for area in ('packages', 'stow_layout', 'rust_shell', 'system_assets', 'provision')
        if recorded.get(area) != current.get(area)
    ]
    reasons = [area_labels[area] for area in drifted]

    version_changed = bool(current.get('version') and recorded.get('version') and current['version'] != recorded['version'])
    if version_changed:
        reasons.append(f"Desktop VERSION changed ({recorded['version']} -> {current['version']}).")

    commits_behind = _commits_behind(repo, recorded.get('revision'))
    if commits_behind is not None and commits_behind >= max_commits_behind:
        reasons.append(f'Baseline is {commits_behind} commits behind HEAD (threshold {max_commits_behind}).')

    sysupgrade_due = arch_age_days is not None and arch_age_days >= stale_arch_age_days
    arch_aging = arch_age_days is not None and arch_age_days >= max_arch_age_days
    if sysupgrade_due:
        reasons.append(f'Guest Arch packages are {arch_age_days:g} days old (stale >= {stale_arch_age_days}d; run --sysupgrade).')
    elif arch_aging:
        reasons.append(f'Guest Arch packages are {arch_age_days:g} days old (aging >= {max_arch_age_days}d).')

    plan: list[str] = []
    if drifted or version_changed or sysupgrade_due or arch_aging or (commits_behind is not None and commits_behind >= max_commits_behind):
        plan.append('deploy')
        if sysupgrade_due:
            plan.append('sysupgrade')
        for area in ('packages', 'stow_layout', 'rust_shell', 'system_assets'):
            if area in drifted or 'provision' in drifted:
                plan.append(area)
        plan.append('fstrim')
        if any(step in plan for step in ('sysupgrade', 'packages', 'system_assets')):
            plan.append('reboot')

    if drifted or version_changed or sysupgrade_due:
        status = 'needs-refresh'
    elif arch_aging or (commits_behind is not None and commits_behind >= max_commits_behind):
        status = 'aging'
    else:
        status = 'fresh'

    recommended = None
    if status != 'fresh':
        recommended = 'python3 scripts/vm/agent.py baseline refresh' + (' --sysupgrade' if (sysupgrade_due or arch_aging) else '')

    return {
        'status': status,
        'legacy_metadata': False,
        'drifted_areas': drifted,
        'reasons': reasons,
        'refresh_plan': plan,
        'recommended_command': recommended,
        'current_fingerprint': current,
        'baseline_fingerprint': recorded,
        'arch_age_days': arch_age_days,
        'commits_behind': commits_behind,
        'version_changed': version_changed,
    }


def plan_promotion_strategy(
    free_disk_gb: float,
    golden_size_gb: float,
    *,
    in_place: bool | None = None,
    keep_previous: bool = False,
    min_headroom_gb: float = MIN_COPY_HEADROOM_GB,
) -> dict:
    """Choose between disk-safe offline qemu-img commit vs standalone flattened golden copy."""
    required_for_copy = round(golden_size_gb + min_headroom_gb, 2)
    enough_for_copy = free_disk_gb >= required_for_copy

    if keep_previous:
        if not enough_for_copy:
            raise RuntimeError(
                f'Not enough free disk for --keep-previous ({free_disk_gb:.1f} GB free; '
                f'need >= {required_for_copy:.1f} GB to flatten a {golden_size_gb:.1f} GB golden image). '
                'Free disk space or omit --keep-previous to commit in-place.'
            )
        return {
            'strategy': 'copy-flatten',
            'keep_previous': True,
            'free_disk_gb': round(free_disk_gb, 2),
            'required_copy_gb': required_for_copy,
        }

    if in_place is True:
        return {
            'strategy': 'commit-inplace',
            'keep_previous': False,
            'free_disk_gb': round(free_disk_gb, 2),
            'required_copy_gb': required_for_copy,
        }

    if in_place is False:
        if not enough_for_copy:
            raise RuntimeError(
                f'Not enough free disk for flattened golden copy ({free_disk_gb:.1f} GB free; '
                f'need >= {required_for_copy:.1f} GB). Use --in-place to commit into the existing golden image.'
            )
        return {
            'strategy': 'copy-flatten',
            'keep_previous': False,
            'free_disk_gb': round(free_disk_gb, 2),
            'required_copy_gb': required_for_copy,
        }

    return {
        'strategy': 'copy-flatten' if enough_for_copy else 'commit-inplace',
        'keep_previous': False,
        'free_disk_gb': round(free_disk_gb, 2),
        'required_copy_gb': required_for_copy,
    }


def guest_refresh_commands(steps: list[str]) -> list[tuple[str, str, int]]:
    """Return ordered (step_name, guest_shell_command, timeout_seconds) for incremental refresh."""
    commands: list[tuple[str, str, int]] = []
    if 'sysupgrade' in steps:
        commands.append((
            'sysupgrade',
            'sudo pacman -Syu --noconfirm',
            900,
        ))
    if 'packages' in steps:
        commands.append((
            'packages',
            'cd -P "$HOME/.local/share/kanso/source" && '
            'mapfile -t pkgs < <(sed "/^[[:space:]]*#/d; /^[[:space:]]*$/d" packages/pacman.txt) && '
            'sudo pacman -S --needed --noconfirm "${pkgs[@]}" wf-recorder',
            600,
        ))
        commands.append((
            'aur_packages',
            'cd -P "$HOME/.local/share/kanso/source" && '
            'mapfile -t aur < <(sed "/^[[:space:]]*#/d; /^[[:space:]]*$/d" packages/aur.txt) && '
            'if ((${#aur[@]} > 0)); then yay -S --needed --noconfirm "${aur[@]}"; fi',
            600,
        ))
    if 'stow_layout' in steps:
        commands.append((
            'stow_layout',
            'cd -P "$HOME/.local/share/kanso/source" && '
            'python -c "import os, pathlib; home = pathlib.Path.home(); '
            'src = str((home / \'.local/share/kanso/source\').resolve()); '
            '[p.unlink() for d in (home/\'.config/systemd/user\', home/\'.local/bin\', home/\'.local/share/applications\', home/\'.local/share/icons\') '
            'if d.exists() for p in d.rglob(\'*\') if p.is_symlink() and not p.exists() and (src in os.readlink(p) or \'kanso/source\' in os.readlink(p))]" && '
            'mapfile -t stow_pkgs < <(sed "/^[[:space:]]*#/d; /^[[:space:]]*$/d" packages/stow.txt) && '
            'python scripts/desktop_paths.py register && '
            'python -c \'import sys; from pathlib import Path; root=Path.cwd().resolve(); home=Path.home()\n'
            'for pkg in sys.argv[1:]:\n'
            ' pdir=root/"configs"/pkg if (root/"configs"/pkg).is_dir() else root/pkg\n'
            ' for f in pdir.rglob("*"):\n'
            '  if f.is_file() or f.is_symlink():\n'
            '   rel=f.relative_to(pdir)\n'
            '   cur=home\n'
            '   for part in rel.parts[:-1]:\n'
            '    cur=cur/part\n'
            '    if cur.is_symlink():\n'
            '     try:\n'
            '      if cur.resolve().is_relative_to(root): cur.unlink()\n'
            '     except OSError: pass\n'
            '   dst=home/rel\n'
            '   if dst.is_symlink():\n'
            '    try:\n'
            '     if dst.resolve().is_relative_to(root): dst.unlink()\n'
            '    except OSError: pass\n'
            '\' "${stow_pkgs[@]}" && '
            'stow_dir="$PWD/configs"; [[ -d "$stow_dir" ]] || stow_dir="$PWD"; stow --restow -d "$stow_dir" -t "$HOME" "${stow_pkgs[@]}"',
            120,
        ))
    if 'rust_shell' in steps:
        commands.append((
            'rust_shell',
            'cd -P "$HOME/.local/share/kanso/source" && '
            'if command -v rustup >/dev/null && ! rustup show active-toolchain >/dev/null 2>&1; then rustup default stable; fi && '
            'python scripts/kanso_shell_bin.py --home "$HOME" --build',
            900,
        ))
    if 'system_assets' in steps:
        commands.append((
            'greeter_refresh',
            'cd -P "$HOME/.local/share/kanso/source" && '
            'if sudo test -f /var/lib/kanso-greeter-setup/state.json; then '
            'sudo bash scripts/system/greeter_setup.sh refresh; '
            'else sudo bash scripts/system/greeter_setup.sh apply --skip-packages; fi',
            300,
        ))
        commands.append((
            'transition_refresh',
            'cd -P "$HOME/.local/share/kanso/source" && '
            'if sudo test -f /var/lib/kanso-transition-setup/state.json; then '
            'sudo bash scripts/system/transition_setup.sh refresh; fi',
            300,
        ))
    if 'fstrim' in steps:
        commands.append((
            'fstrim',
            'sudo fstrim -v / || true',
            120,
        ))
    return commands
