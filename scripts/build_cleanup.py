#!/usr/bin/env python3
"""Remove regenerable Kanso build intermediates, or list them with --dry-run (default).

Project-owned cleanup for the caches and staging trees this repository itself
creates: stale ``kanso-shell-bin`` digests, leaked ``make check`` source
snapshots and repo copies under the system temp dir, legacy
``dotfiles-development`` check copies, ``kanso-build`` staging leftovers, and
the repository ``dist/iso-stage`` / ``.ui-review-cache`` trees.

Safety rules (enforced for every candidate):
- The resolved path must stay inside an explicitly allowed root (the user
  cache dir, the temp dir, or the repository checkout being cleaned).
- Symlinked candidates and paths owned by another user are skipped.
- Anything a live process is using (cwd, executable, or open file under
  ``/proc``), anything bind-mounted into a running Docker container, and a
  ``kanso-*-check`` snapshot whose recorded container is still running are
  protected.
- The VM lab tree (``dotfiles-vm``: golden images, slots, locks, and run
  evidence), Git worktrees, the local package repository
  (``kanso-build/repo``), final ISOs (``dist/iso``), and Cargo target caches
  are never candidates; the first two groups are only reported. Cargo caches
  become candidates only with the explicit ``--include-cargo-check`` /
  ``--include-shell-release`` opt-ins.

Nothing is removed without ``--apply``. ``--manifest PATH`` writes a JSON
record of every candidate, its reason, size, and outcome.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))

import kanso_shell_bin  # noqa: E402

CONTAINER_ID_RE = re.compile(r'\b[0-9a-f]{12,64}\b')


def is_repo_copy(path: Path, *, require_snapshot: bool = True) -> bool:
    """True when *path* looks like a Kanso source snapshot/copy of this repo.

    Legacy check copies predate ``scripts/source_snapshot.py``; those match on
    VERSION + Makefile + scripts/ alone (see ``require_snapshot=False``).
    """
    if not ((path / 'VERSION').is_file() and (path / 'Makefile').is_file()):
        return False
    if require_snapshot:
        return (path / 'scripts/source_snapshot.py').is_file()
    return (path / 'scripts').is_dir()


def path_disk_bytes(path: Path) -> int:
    """Allocated bytes under *path*, counting each hard-linked inode once."""
    total = 0
    seen: set[tuple[int, int]] = set()
    for current, _dirs, files in os.walk(path):
        for name in files:
            try:
                stat = os.lstat(Path(current) / name)
            except OSError:
                continue
            if stat.st_nlink > 1:
                inode_key = (stat.st_dev, stat.st_ino)
                if inode_key in seen:
                    continue
                seen.add(inode_key)
            total += getattr(stat, 'st_blocks', 0) * 512
    return total


def _is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def process_in_use_paths(proc_root: Path = Path('/proc')) -> set[Path]:
    """Resolved cwd/exe/open-file targets of local processes (best effort)."""
    targets: set[Path] = set()
    if not proc_root.is_dir():
        return targets
    for pid_dir in proc_root.iterdir():
        if not pid_dir.name.isdigit():
            continue
        for link in ('cwd', 'exe'):
            try:
                targets.add((pid_dir / link).resolve())
            except OSError:
                continue
        fd_dir = pid_dir / 'fd'
        try:
            fds = list(fd_dir.iterdir())
        except OSError:
            continue
        for fd in fds:
            try:
                target = os.readlink(fd)
            except OSError:
                continue
            if target.endswith(' (deleted)'):
                target = target[: -len(' (deleted)')]
            try:
                targets.add(Path(target).resolve())
            except OSError:
                continue
    return targets


def docker_mount_sources() -> list[Path]:
    """Host bind-mount sources of running containers (empty when Docker is absent)."""
    sources: list[Path] = []
    try:
        ids = subprocess.run(['docker', 'ps', '-q'], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return sources
    if ids.returncode != 0:
        return sources
    for container_id in ids.stdout.split():
        try:
            mounts = subprocess.run(
                ['docker', 'inspect', '--format',
                 '{{range .Mounts}}{{if eq .Type "bind"}}{{.Source}}{{"\\n"}}{{end}}{{end}}',
                 container_id],
                capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if mounts.returncode == 0:
            sources.extend(Path(line) for line in mounts.stdout.splitlines() if line)
    return sources


def docker_container_running(container_id: str) -> bool | None:
    """True/False when Docker knows the container, else None (unknown/absent)."""
    try:
        result = subprocess.run(
            ['docker', 'inspect', '--format', '{{.State.Running}}', container_id],
            capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip() == 'true'


class Candidate:
    def __init__(self, path: Path, category: str, reason: str):
        self.path = path
        self.category = category
        self.reason = reason
        self.bytes = path_disk_bytes(path) if path.is_dir() and not path.is_symlink() else (
            getattr(path.lstat(), 'st_blocks', 0) * 512 if path.exists() else 0)
        self.action = 'would-remove'
        self.detail = ''

    def record(self) -> dict:
        return {'path': str(self.path), 'category': self.category, 'reason': self.reason,
                'bytes': self.bytes, 'action': self.action, 'detail': self.detail}


def registered_worktrees(repo: Path) -> list[Path]:
    """Return resolved paths of registered Git worktrees for *repo*."""
    try:
        result = subprocess.run(
            ['git', '-C', str(repo), 'worktree', 'list', '--porcelain'],
            capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if result.returncode != 0:
        return []
    worktrees: list[Path] = []
    for line in result.stdout.splitlines():
        if line.startswith('worktree '):
            wt = Path(line[len('worktree '):].strip())
            try:
                worktrees.append(wt.resolve())
            except OSError:
                worktrees.append(wt)
    return worktrees


def in_use_reason(path: Path, in_use: set[Path], mount_sources: list[Path],
                  worktrees: list[Path] | None = None) -> str | None:
    resolved = path.resolve()
    for wt in worktrees or ():
        if resolved == wt or _is_relative_to(wt, resolved):
            return f'protected: registered Git worktree ({wt})'
    for target in in_use:
        # A process using a parent directory (e.g. cwd=/ or cwd=$HOME) does not
        # block deleting a child subtree; only use inside the candidate does.
        if resolved == target or _is_relative_to(target, resolved):
            return f'protected: in use by a running process ({target})'
    for source in mount_sources:
        if _is_relative_to(resolved, source) or _is_relative_to(source, resolved):
            return f'protected: mounted by a running container ({source})'
    marker = path / 'container'
    if marker.is_file():
        match = CONTAINER_ID_RE.search(marker.read_text(errors='ignore'))
        if match and docker_container_running(match.group(0)):
            return 'protected: recorded check container is still running'
    return None


def _installed_shell_digest(home: Path) -> str | None:
    stamp = kanso_shell_bin.stamp_path(kanso_shell_bin.installed_binary(home))
    try:
        digest = stamp.read_text(encoding='utf-8').strip()
    except OSError:
        return None
    return digest or None


def shell_bin_candidates(cache_base: Path, repo: Path, home: Path, keep: int) -> list[Candidate]:
    """Stale kanso-shell-bin digests except the current/installed hashes (plus newest *keep*)."""
    root = cache_base / 'desktop-development' / 'kanso-shell-bin'
    if not root.is_dir():
        return []
    keep_current: set[str] = set()
    if (repo / 'native/shell/Cargo.toml').is_file():
        try:
            keep_current.add(kanso_shell_bin.source_hash(repo))
        except OSError:
            pass
    installed = _installed_shell_digest(home)
    if installed:
        keep_current.add(installed)
    entries = [entry for entry in root.iterdir() if entry.is_dir() and not entry.is_symlink()]
    if not keep_current:
        # Without a repo or installed hash we cannot tell current from stale; keep the newest only.
        entries.sort(key=lambda entry: entry.stat().st_mtime, reverse=True)
        keep_current = {entries[0].name} if entries else set()
    stale = [entry for entry in entries if entry.name not in keep_current]
    stale.sort(key=lambda entry: entry.stat().st_mtime, reverse=True)
    candidates = []
    for entry in stale[keep:]:
        candidates.append(Candidate(entry, 'shell-bin',
                                     'stale kanso-shell binary cache for an old source hash; '
                                     'current digest is rebuilt from the Cargo target cache'))
    return candidates


def tmp_candidates(tmp_dir: Path) -> list[Candidate]:
    """Leaked Kanso check snapshots/staging trees directly under the temp dir."""
    candidates: list[Candidate] = []
    if not tmp_dir.is_dir():
        return candidates
    for entry in sorted(tmp_dir.iterdir()):
        if not entry.is_dir() or entry.is_symlink():
            continue
        # Linked Git worktrees store a `.git` file pointing back to the main repo; never remove them.
        if (entry / '.git').is_file():
            continue
        source = entry / 'source'
        if is_repo_copy(source) and not (source / '.git').is_file():
            candidates.append(Candidate(entry, 'tmp-snapshot',
                                        'leaked make-check source snapshot (scripts/ci/check.sh mktemp dir)'))
        elif entry.name.startswith('kanso-') and is_repo_copy(entry):
            candidates.append(Candidate(entry, 'tmp-snapshot',
                                        'abandoned Kanso repo copy in the temp dir (baseline/comparison copy)'))
        elif (entry.name.startswith('tmp.') and (entry / 'usr/share/kanso').is_dir()
              and (entry / 'usr/lib/kanso').is_dir()):
            candidates.append(Candidate(entry, 'tmp-snapshot',
                                        'abandoned Kanso package staging tree (usr/share/kanso payload copy)'))
    return candidates


def legacy_snapshot_candidates(cache_base: Path) -> list[Candidate]:
    """Old dotfiles-development check-source/checkout copies (parent evidence logs kept)."""
    root = cache_base / 'dotfiles-development'
    candidates: list[Candidate] = []
    if not root.is_dir():
        return candidates
    for parent in sorted(root.iterdir()):
        if not parent.is_dir() or parent.is_symlink():
            continue
        for name in ('checkout', 'check-source'):
            candidate = parent / name
            if candidate.is_dir() and not candidate.is_symlink() and is_repo_copy(
                    candidate, require_snapshot=False):
                candidates.append(Candidate(candidate, 'legacy-check-copy',
                                            'legacy dotfiles-development source copy; '
                                            'regenerable snapshot, neighbouring evidence logs are kept'))
    return candidates


def kanso_build_staging_candidates(cache_base: Path) -> list[Candidate]:
    """Contents of kanso-build staging dirs. The local repo itself is never touched."""
    root = cache_base / 'kanso-build'
    candidates: list[Candidate] = []
    for name in ('tmp', 'iso-out'):
        staging = root / name
        if staging.is_dir() and not staging.is_symlink():
            for entry in sorted(staging.iterdir()):
                if not entry.is_symlink():
                    candidates.append(Candidate(entry, 'kanso-build-staging',
                                                f'stale build staging under kanso-build/{name}'))
    return candidates


def repo_candidates(repo: Path) -> list[Candidate]:
    candidates: list[Candidate] = []
    for name, reason in (
            ('dist/iso-stage', 'ISO staging tree (root image + offline mirror); '
                               'final ISO output in dist/iso is kept'),
            ('.ui-review-cache', 'git-excluded UI review screenshot cache; regenerable')):
        candidate = repo / name
        if candidate.is_dir() and not candidate.is_symlink():
            candidates.append(Candidate(candidate, 'repo-staging', reason))
    return candidates


def cargo_cache_candidates(cache_base: Path, include_shell_check: bool,
                           include_shell_release: bool) -> list[Candidate]:
    candidates: list[Candidate] = []
    base = cache_base / 'desktop-development'
    if include_shell_check and (base / 'shell-check/target').is_dir():
        candidates.append(Candidate(base / 'shell-check/target', 'cargo-cache',
                                    'Cargo test target cache (opt-in); next shell-check rebuilds it'))
    if include_shell_release and (base / 'shell-release').is_dir():
        candidates.append(Candidate(base / 'shell-release', 'cargo-cache',
                                    'Cargo release target cache (opt-in); next shell-build rebuilds it'))
    return candidates


def retained_report(cache_base: Path, repo: Path) -> list[dict]:
    """Sizes of caches this tool reports on but never removes by default."""
    base = cache_base / 'desktop-development'
    rows = [
        ('local package repo (kanso-build/repo)', cache_base / 'kanso-build' / 'repo',
         'input for --local-repo ISO builds; regenerate with the packaging build'),
        ('Cargo release cache (shell-release)', base / 'shell-release',
         'shared release target; opt in with --include-shell-release'),
        ('Cargo test cache (shell-check)', base / 'shell-check',
         'opt in with --include-cargo-check'),
        ('VM lab (dotfiles-vm: golden, slots, runs)', cache_base / 'dotfiles-vm',
         'excluded by policy: golden/backing chains, slots, locks, and run evidence'),
        ('final ISO output (dist/iso)', repo / 'dist' / 'iso',
         'excluded by policy: release candidates are kept'),
    ]
    retained = []
    for label, path, note in rows:
        if path.exists():
            size = path_disk_bytes(path) if path.is_dir() else 0
            retained.append({'item': label, 'path': str(path), 'bytes': size, 'note': note})
    return retained


def validate_candidate(candidate: Candidate, allowed_roots: list[Path]) -> str | None:
    """Return a skip reason when the candidate fails a safety check."""
    path = candidate.path
    if path.is_symlink():
        return 'skipped: candidate itself is a symlink'
    try:
        stat = path.lstat()
    except OSError:
        return 'skipped: path vanished'
    if hasattr(os, 'geteuid') and stat.st_uid != os.geteuid():
        return 'skipped: owned by another user'
    if not any(_is_relative_to(path, root) for root in allowed_roots):
        return 'skipped: resolved path escapes the allowed roots'
    return None


def collect(args: argparse.Namespace) -> tuple[list[Candidate], list[dict], list[Path]]:
    home = Path(args.home).expanduser()
    cache_base = Path(args.cache_home).expanduser() if args.cache_home else (
        Path(os.environ['XDG_CACHE_HOME']) if os.environ.get('XDG_CACHE_HOME') else home / '.cache')
    repo = Path(args.repo).expanduser().resolve()
    tmp_dir = Path(args.tmp_dir).expanduser()
    allowed_roots = [cache_base, tmp_dir, repo]
    candidates: list[Candidate] = []
    candidates += shell_bin_candidates(cache_base, repo, home, args.keep_shell_bins)
    candidates += tmp_candidates(tmp_dir)
    candidates += legacy_snapshot_candidates(cache_base)
    candidates += kanso_build_staging_candidates(cache_base)
    if is_repo_copy(repo):
        candidates += repo_candidates(repo)
    candidates += cargo_cache_candidates(cache_base, args.include_cargo_check, args.include_shell_release)
    # De-duplicate while preserving order (nested matches keep the shallowest path).
    unique: list[Candidate] = []
    for candidate in sorted(candidates, key=lambda item: len(str(item.path))):
        resolved = candidate.path.resolve()
        if any(resolved == kept.path.resolve() or _is_relative_to(resolved, kept.path)
               for kept in unique):
            continue
        skip = validate_candidate(candidate, allowed_roots)
        if skip:
            candidate.action = 'skipped'
            candidate.detail = skip
        unique.append(candidate)
    retained = retained_report(cache_base, repo)
    return unique, retained, allowed_roots


def human_bytes(size: int) -> str:
    value = float(size)
    for unit in ('B', 'KiB', 'MiB', 'GiB'):
        if value < 1024 or unit == 'GiB':
            return f'{value:.1f} {unit}' if unit != 'B' else f'{size} B'
        value /= 1024
    return f'{size} B'


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true',
                        help='actually remove candidates (default is a dry-run listing)')
    parser.add_argument('--repo', type=Path, default=Path(__file__).resolve().parents[1],
                        help='repository checkout whose dist/iso-stage and current shell hash apply')
    parser.add_argument('--home', type=Path, default=Path(os.environ.get('HOME', Path.home())),
                        help='user home used to locate the cache dir')
    parser.add_argument('--cache-home', type=Path, default=None,
                        help='override XDG_CACHE_HOME / ~/.cache location (testing)')
    parser.add_argument('--tmp-dir', type=Path, default=Path(os.environ.get('TMPDIR', '/tmp')),
                        help='temp dir scanned for leaked Kanso snapshots')
    parser.add_argument('--keep-shell-bins', type=int, default=2,
                        help='newest stale kanso-shell-bin caches to keep besides the current digest (default 2)')
    parser.add_argument('--include-cargo-check', action='store_true',
                        help='also remove the Cargo test target cache (shell-check/target)')
    parser.add_argument('--include-shell-release', action='store_true',
                        help='also remove the Cargo release target cache (shell-release)')
    parser.add_argument('--manifest', type=Path, default=None,
                        help='write a JSON cleanup manifest to this path')
    args = parser.parse_args(argv)
    if args.keep_shell_bins < 0:
        parser.error('--keep-shell-bins must be >= 0')

    candidates, retained, allowed_roots = collect(args)
    in_use = process_in_use_paths()
    mount_sources = docker_mount_sources()
    worktrees = registered_worktrees(Path(args.repo).expanduser().resolve())
    failures = 0
    for candidate in candidates:
        if candidate.action != 'would-remove':
            continue
        reason = validate_candidate(candidate, allowed_roots) or in_use_reason(
            candidate.path, in_use, mount_sources, worktrees)
        if reason:
            candidate.action = 'skipped'
            candidate.detail = reason
            continue
        if args.apply:
            try:
                if candidate.path.is_dir() and not candidate.path.is_symlink():
                    shutil.rmtree(candidate.path)
                else:
                    candidate.path.unlink()
                candidate.action = 'removed'
            except OSError as error:
                candidate.action = 'failed'
                candidate.detail = str(error)
                failures += 1

    counted_actions = {'removed'} if args.apply else {'would-remove'}
    reclaimable = sum(candidate.bytes for candidate in candidates if candidate.action in counted_actions)
    for candidate in candidates:
        print(f'{candidate.action:14} {human_bytes(candidate.bytes):>10}  {candidate.path}')
        print(f'{"":14} {"":10}  [{candidate.category}] {candidate.reason}'
              + (f' — {candidate.detail}' if candidate.detail else ''))
    skipped_count = sum(1 for c in candidates if c.action == 'skipped')
    failed_suffix = f'; {failures} failed' if failures else ''
    print(f'Total {"reclaimed" if args.apply else "reclaimable (dry-run)"}: {human_bytes(reclaimable)} '
          f'across {sum(1 for c in candidates if c.action in counted_actions)} candidate(s); '
          f'{skipped_count} skipped{failed_suffix}.')
    if retained:
        print('Reported but kept:')
        for row in retained:
            print(f'  {human_bytes(row["bytes"]):>10}  {row["path"]} — {row["note"]}')
    if args.manifest:
        args.manifest.parent.mkdir(parents=True, exist_ok=True)
        payload = {'generated_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                   'apply': args.apply,
                   'candidates': [candidate.record() for candidate in candidates],
                   'retained': retained,
                   'total_bytes': reclaimable}
        args.manifest.write_text(json.dumps(payload, indent=2) + '\n', encoding='utf-8')
        print(f'Manifest written to {args.manifest}')
    if not args.apply:
        print('Dry-run only: re-run with --apply to remove the candidates above.')
    return 1 if failures else 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
