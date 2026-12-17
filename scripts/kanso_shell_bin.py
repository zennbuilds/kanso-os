#!/usr/bin/env python3
"""Locate, cache, build, and atomically install the native kanso-shell binary."""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys

import kanso_paths

ROOT = kanso_paths.share_root()
IGNORED_DIR_NAMES = frozenset({'target', '.git', '__pycache__'})


def _resolved_home(home: Path | None = None) -> Path:
    if home is not None:
        return Path(home)
    env_home = os.environ.get('HOME')
    return Path(env_home) if env_home else Path.home()


def _cache_base(home: Path | None = None) -> Path:
    xdg_cache = os.environ.get('XDG_CACHE_HOME')
    root = Path(xdg_cache) if xdg_cache else _resolved_home(home) / '.cache'
    return root / 'desktop-development'


def installed_binary(home: Path | None = None) -> Path:
    """Return the user install location for kanso-shell."""
    return _resolved_home(home) / '.local/bin/kanso-shell'


def stamp_path(binary_path: Path) -> Path:
    """Return the companion source-hash stamp file for an installed binary."""
    return binary_path.with_name(f'{binary_path.name}.sha256')


def _command_signature(argv: list[str]) -> str:
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=5)
        if result.returncode == 0:
            return result.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return 'unavailable'


def source_files(repo: Path = ROOT) -> list[Path]:
    """List native/shell source files relevant to reproducible release builds."""
    crate_root = Path(repo) / 'native/shell'
    if not crate_root.is_dir():
        return []
    files: list[Path] = []
    for current, dirnames, filenames in os.walk(crate_root):
        dirnames[:] = sorted(name for name in dirnames if name not in IGNORED_DIR_NAMES)
        current_path = Path(current)
        for name in sorted(filenames):
            if name.endswith(('.pyc', '.pyo')):
                continue
            files.append(current_path / name)
    return sorted(files, key=lambda path: path.relative_to(crate_root).as_posix())


def source_hash(repo: Path = ROOT) -> str:
    """Compute a SHA-256 fingerprint across native/shell sources and toolchain."""
    crate_root = Path(repo) / 'native/shell'
    digest = hashlib.sha256()
    for path in source_files(repo):
        rel = path.relative_to(crate_root).as_posix().encode('utf-8')
        digest.update(rel)
        digest.update(b'\0')
        digest.update(path.read_bytes())
        digest.update(b'\0')
    digest.update(_command_signature(['rustc', '--version']).encode('utf-8'))
    digest.update(b'\0')
    digest.update(
        _command_signature(['pkg-config', '--modversion', 'gtk4', 'gtk4-layer-shell-0']).encode('utf-8')
    )
    return digest.hexdigest()


def cached_binary(repo: Path = ROOT, *, home: Path | None = None, digest: str | None = None) -> Path:
    """Return the cached binary path for the current native/shell fingerprint."""
    resolved_digest = digest or source_hash(repo)
    return _cache_base(home) / 'kanso-shell-bin' / resolved_digest / 'kanso-shell'


def _cargo_target_dir(home: Path | None = None) -> Path:
    override = os.environ.get('KANSO_SHELL_CARGO_TARGET_DIR')
    if override:
        return Path(override)
    return _cache_base(home) / 'shell-release'


def is_offline() -> bool:
    """Return True when Cargo builds should use --offline."""
    flag = os.environ.get('CARGO_NET_OFFLINE', '').strip().lower()
    return flag in {'1', 'true', 'yes', 'on'} or Path('/opt/kanso-shell-vendor').is_dir()


def _atomic_copy_executable(src: Path, dst: Path, digest: str | None = None) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f'.{dst.name}.tmp.{os.getpid()}')
    shutil.copyfile(src, tmp)
    tmp.chmod(0o755)
    os.replace(tmp, dst)
    if digest is not None:
        stamp = stamp_path(dst)
        stamp_tmp = stamp.with_name(f'.{stamp.name}.tmp.{os.getpid()}')
        stamp_tmp.write_text(f'{digest}\n', encoding='utf-8')
        os.replace(stamp_tmp, stamp)


def _stamp_matches(binary_path: Path, digest: str) -> bool:
    if not (binary_path.is_file() and os.access(binary_path, os.X_OK)):
        return False
    stamp = stamp_path(binary_path)
    try:
        return stamp.read_text(encoding='utf-8').strip() == digest
    except OSError:
        return False


def build_release(
    repo: Path = ROOT,
    *,
    home: Path | None = None,
    install: bool = True,
    force: bool = False,
) -> Path:
    """Build native/shell in release mode into cache and optionally install into ~/.local/bin."""
    repo = Path(repo)
    manifest = repo / 'native/shell/Cargo.toml'
    if not manifest.is_file():
        raise FileNotFoundError(f'Missing Cargo manifest: {manifest}')
    digest = source_hash(repo)
    cached = cached_binary(repo, home=home, digest=digest)
    if force or not (cached.is_file() and os.access(cached, os.X_OK)):
        target_dir = _cargo_target_dir(home)
        target_dir.mkdir(parents=True, exist_ok=True)
        command = ['cargo', 'build', '--manifest-path', str(manifest), '--release']
        if (repo / 'native/shell/Cargo.lock').is_file():
            command.append('--locked')
        if is_offline():
            command.append('--offline')
        env = dict(os.environ)
        env['CARGO_TARGET_DIR'] = str(target_dir)
        subprocess.run(command, env=env, check=True)
        built = target_dir / 'release/kanso-shell'
        if not built.is_file():
            raise FileNotFoundError(f'Cargo release build did not produce {built}')
        _atomic_copy_executable(built, cached)
    if not install:
        return cached
    dest = installed_binary(home)
    if force or not _stamp_matches(dest, digest):
        _atomic_copy_executable(cached, dest, digest=digest)
    return dest


def resolve_binary(
    repo: Path = ROOT,
    *,
    home: Path | None = None,
    build: bool = True,
    allow_path: bool = True,
) -> Path:
    """Return an up-to-date kanso-shell binary, restoring from cache or building if needed."""
    repo = Path(repo)
    dest = installed_binary(home)
    manifest = repo / 'native/shell/Cargo.toml'
    if manifest.is_file():
        digest = source_hash(repo)
        if _stamp_matches(dest, digest):
            return dest
        cached = cached_binary(repo, home=home, digest=digest)
        if cached.is_file() and os.access(cached, os.X_OK):
            try:
                _atomic_copy_executable(cached, dest, digest=digest)
                return dest
            except OSError:
                return cached
        if build and shutil.which('cargo'):
            return build_release(repo, home=home, install=True)
    if allow_path:
        if dest.is_file() and os.access(dest, os.X_OK):
            return dest
        on_path = shutil.which('kanso-shell')
        if on_path:
            return Path(on_path)
    raise FileNotFoundError('kanso-shell binary is unavailable and Cargo could not build native/shell.')


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, default=ROOT)
    parser.add_argument('--home', type=Path, default=None)
    parser.add_argument('--hash', action='store_true', help='Print the native/shell source hash and exit.')
    parser.add_argument('--build', action='store_true', help='Ensure the release binary is built.')
    parser.add_argument('--force', action='store_true', help='Rebuild even if cached.')
    parser.add_argument('--no-install', action='store_true', help='Build/resolve without updating ~/.local/bin.')
    parser.add_argument('--no-build', action='store_true', help='Resolve only from prebuilt locations.')
    parser.add_argument('--print', dest='print_path', action='store_true', help='Print the resolved binary path.')
    args = parser.parse_args(argv)

    if args.hash:
        print(source_hash(args.repo))
        return 0
    if args.build:
        path = build_release(args.repo, home=args.home, install=not args.no_install, force=args.force)
    else:
        path = resolve_binary(args.repo, home=args.home, build=not args.no_build)
    print(path)
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
