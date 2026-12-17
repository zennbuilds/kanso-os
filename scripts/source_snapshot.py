#!/usr/bin/env python3
"""Export exact active Git source bytes for isolated checks and the desktop lab."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import tarfile

from project_metadata import identity

ROOT = Path(__file__).resolve().parents[1]


def git_files(repo, *options):
    result = subprocess.run(['git', '-C', str(repo), 'ls-files', '-z', *options],
                            check=True, capture_output=True)
    return {os.fsdecode(name) for name in result.stdout.split(b'\0') if name}


CHROOT_SYMLINK_PREFIXES = ('packaging/iso/airootfs/',)
CHROOT_SYMLINK_TARGETS = ('/usr/', '/etc/', '/var/')


def _allowed_chroot_symlink(name, link_target):
    if not any(name.startswith(prefix) for prefix in CHROOT_SYMLINK_PREFIXES):
        return False
    if '..' in PurePosixPath(link_target).parts:
        return False
    return link_target == '/dev/null' or any(link_target.startswith(prefix) for prefix in CHROOT_SYMLINK_TARGETS)


def source_path(repo, name):
    relative = PurePosixPath(name)
    if relative.is_absolute() or '..' in relative.parts or not relative.parts or relative.parts[0] == '.git':
        raise ValueError('Unsafe source path: '+name)
    path = repo / name
    if not path.parent.resolve().is_relative_to(repo.resolve()):
        raise ValueError('Source parent escapes checkout: '+name)
    if path.is_symlink() and not path.resolve().is_relative_to(repo.resolve()):
        if not _allowed_chroot_symlink(name, os.readlink(path)):
            raise ValueError('Source link escapes checkout: '+name)
    return path


def manifest(repo=ROOT, paths=()):
    scopes = [Path(p).as_posix().rstrip('/') for p in paths]
    if any(p.startswith('/') or '..' in Path(p).parts or p in {'', '.'} for p in scopes):
        raise ValueError('Source scopes must be repository-relative files or directories.')
    names = git_files(repo, '--cached', '--others', '--exclude-standard')
    tracked = git_files(repo, '--cached')
    files = {}
    for name in sorted(names):
        if scopes and not any(name == scope or name.startswith(scope+'/') for scope in scopes):
            continue
        path = source_path(repo, name)
        if path.is_symlink():
            files[name] = {'link': os.readlink(path)}
        elif path.is_file():
            with path.open('rb') as source:
                files[name] = {'sha256': hashlib.file_digest(source, 'sha256').hexdigest(),
                               'mode': path.stat().st_mode & 0o777}
        elif path.exists():
            raise ValueError('Unsupported source entry (including submodules): '+name)
    digest = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
    info = identity(repo) if (repo/'VERSION').is_file() else dict(version=None, revision=None, dirty=None)
    return {'schema': 1, 'sha256': digest, 'scopes': scopes, 'files': files,
            'tracked': sorted(tracked & files.keys()), **info}


def unchanged(repo, before):
    after = manifest(repo, before['scopes'])
    if after['files'] != before['files'] or after['tracked'] != before['tracked']:
        raise ValueError('Source changed during export; retry after edits finish.')


def verify_copy(root, files):
    for name, expected in files.items():
        path = source_path(root, name)
        if 'link' in expected:
            actual = {'link': os.readlink(path)}
        else:
            with path.open('rb') as source:
                actual = {'sha256': hashlib.file_digest(source, 'sha256').hexdigest(),
                          'mode': path.stat().st_mode & 0o777}
        if actual != expected:
            raise ValueError('Source changed while copying: '+name)


def write_archive(repo, destination, snapshot, names=None):
    names = list(snapshot['files']) if names is None else list(names)
    if not set(names) <= snapshot['files'].keys() or len(names) != len(set(names)):
        raise ValueError('Archive selection must contain unique source manifest paths.')
    with tarfile.open(destination, 'w:gz') as archive:
        for name in names:
            archive.add(source_path(repo, name), arcname=name, recursive=False)
    # Verify actual archived bytes too, not only the source before and after.
    with tarfile.open(destination, 'r:gz') as archive:
        for item in archive:
            expected = snapshot['files'][item.name]
            actual = {'link': item.linkname} if item.issym() else {
                'sha256': hashlib.file_digest(archive.extractfile(item), 'sha256').hexdigest(),
                'mode': item.mode & 0o777}
            if actual != expected:
                raise ValueError('Source changed while archiving: '+item.name)
    unchanged(repo, snapshot)


def create_snapshot(repo, destination):
    repo, destination = repo.resolve(), destination.resolve()
    if destination.is_relative_to(repo) or destination.exists():
        raise ValueError('Snapshot destination must be absent and outside the checkout.')
    snapshot = manifest(repo)
    destination.mkdir(parents=True)
    try:
        for name in snapshot['files']:
            source = source_path(repo, name)
            target = destination/name
            target.parent.mkdir(parents=True, exist_ok=True)
            if source.is_symlink():
                target.symlink_to(os.readlink(source))
            else:
                shutil.copy2(source, target)
        verify_copy(destination, snapshot['files'])
        unchanged(repo, snapshot)
        # A private index supports existing tracked-file checks, with no host
        # Git paths, history, config, hooks or credentials mounted into Docker.
        env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
        env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)
        subprocess.run(['git', 'init', '--quiet', '--template=', str(destination)], check=True, env=env)
        paths = b''.join(os.fsencode(name)+b'\0' for name in snapshot['tracked'])
        subprocess.run(['git', '-C', str(destination), 'update-index', '--add', '-z', '--stdin'],
                       input=paths, check=True, env=env)
        (destination/'.git/desktop-source.json').write_text(json.dumps(snapshot, indent=2)+'\n')
        return snapshot
    except BaseException:
        shutil.rmtree(destination)
        raise


def summary(snapshot):
    return {key: snapshot.get(key) for key in ('version', 'revision', 'dirty', 'sha256')} | {'file_count': len(snapshot['files'])}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(summary(create_snapshot(ROOT, args.destination)), indent=2))
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f'Source snapshot failed: {error}\n')
