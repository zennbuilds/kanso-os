#!/usr/bin/env python3
"""Apply a scoped source export inside the disposable guest, pruning owned files."""
import json
import hashlib
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tarfile


def scoped(name, scopes):
    return not scopes or any(name == scope or name.startswith(scope+'/') for scope in scopes)


def safe_path(root, name):
    path = PurePosixPath(name)
    if path.is_absolute() or '..' in path.parts or not path.parts or path.parts[0] == '.git':
        raise ValueError('Unsafe export path: '+name)
    target = root/name
    if not target.parent.resolve().is_relative_to(root.resolve()):
        raise ValueError('Export parent escapes guest checkout: '+name)
    return target


def inspect(root, manifest, registry):
    """Compare real guest bytes, not just the last deployment receipt."""
    changed = []
    stow_changes = []
    preserve = set(manifest.get('preserve', ()))
    for name, expected in manifest['files'].items():
        target = safe_path(root, name)
        if name in preserve:
            continue
        if target.is_symlink():
            actual = {'link': os.readlink(target)}
        elif target.is_file():
            with target.open('rb') as source:
                actual = {'sha256': hashlib.file_digest(source, 'sha256').hexdigest(),
                          'mode': target.stat().st_mode & 0o777}
        else:
            actual = None
        if actual != expected:
            changed.append(name)
            if ('/.config/' in name or '/.local/' in name) and (
                    actual is None or ('link' in actual) != ('link' in expected)):
                stow_changes.append(name)
    previous = json.loads(registry.read_text())['files'] if registry.exists() else {}
    removed = [name for name in previous.keys() - manifest['files'].keys()
               if scoped(name, manifest['scopes']) and
               (safe_path(root, name).exists() or safe_path(root, name).is_symlink())]
    stow_changes += [name for name in removed if '/.config/' in name or '/.local/' in name]
    return {'changed': sorted(changed), 'removed': sorted(removed), 'stow_changes': sorted(stow_changes)}


def apply(root, archive_path, manifest, registry):
    root.mkdir(parents=True, exist_ok=True)
    scopes = manifest['scopes']
    if registry.exists():
        previous = json.loads(registry.read_text())['files']
    elif (root/'.git').is_dir():
        # Migrate the previous lab, which committed its initial source export.
        previous = {os.fsdecode(name): {} for name in subprocess.check_output(
            ['git','-C',str(root),'ls-files','-z']).split(b'\0') if name}
    else:
        previous = {}
    # Validate everything before modifying the guest checkout.
    for name in set(previous) | set(manifest['files']):
        safe_path(root, name)
    with tarfile.open(archive_path, 'r:gz') as archive:
        members = archive.getmembers()
        transferred = manifest.get('transfer', list(manifest['files']))
        if len(transferred) != len(set(transferred)) or not set(transferred) <= manifest['files'].keys():
            raise ValueError('Invalid transfer selection')
        if {m.name for m in members} != set(transferred) or len(members) != len(transferred):
            raise ValueError('Archive does not match its source manifest')
        for item in members:
            target = safe_path(root, item.name)
            if not (item.isfile() or item.issym()):
                raise ValueError('Unsupported archive member')
            expected = manifest['files'][item.name]
            if item.issym():
                if expected != {'link':item.linkname}:
                    raise ValueError('Archive link differs from the manifest')
                allowed_chroot = (
                    item.name.startswith('iso/airootfs/')
                    and '..' not in PurePosixPath(item.linkname).parts
                    and (item.linkname == '/dev/null' or item.linkname.startswith(('/usr/', '/etc/', '/var/')))
                )
                if not allowed_chroot and not (target.parent/item.linkname).resolve().is_relative_to(root.resolve()):
                    raise ValueError('Export link escapes guest checkout')
            else:
                with archive.extractfile(item) as source:
                    digest = hashlib.file_digest(source,'sha256').hexdigest()
                if expected != {'sha256':digest, 'mode':item.mode & 0o777}:
                    raise ValueError('Archive content differs from the manifest')
        if 'transfer' in manifest:
            # A guest edit racing the comparison must not be silently accepted.
            remaining = set(inspect(root, manifest, registry)['changed']) - set(transferred)
            if remaining:
                raise ValueError('Untransferred guest source changed; retry startup: '+', '.join(sorted(remaining)[:5]))
        removed = []
        for name in previous.keys() - manifest['files'].keys():
            if scoped(name, scopes):
                target = safe_path(root, name)
                if target.is_file() or target.is_symlink():
                    target.unlink()
                    removed.append(name)
        for item in members:
            target = safe_path(root, item.name)
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_symlink():
                target.unlink()
            if item.issym():
                target.symlink_to(item.linkname)
            else:
                # In-place writes preserve Stow hard references to ordinary files.
                with archive.extractfile(item) as source, target.open('wb') as output:
                    while block := source.read(1024*1024):
                        output.write(block)
                target.chmod(item.mode & 0o777)
    merged = {k:v for k,v in previous.items() if not scoped(k, scopes)}
    merged.update(manifest['files'])
    registry.parent.mkdir(parents=True, exist_ok=True)
    temporary = registry.with_suffix('.tmp')
    temporary.write_text(json.dumps({'schema':1,'files':merged,'last_export':manifest['sha256'],'last_export_scopes':scopes},indent=2)+'\n')
    temporary.replace(registry)
    return removed


def checkout_root(home):
    source = home/'.local/share/kanso/source'
    if source.is_symlink():
        if not source.is_dir():
            raise ValueError('Guest runtime source is broken; repair relocation before deploying')
        return source.resolve()
    if source.exists():
        raise ValueError('Guest runtime source is not a symlink')
    # Older healthy checkpoints predate source registration.
    return home/'dotfiles' if (home/'dotfiles').is_dir() else home/'desktop'


def main():
    if Path('/etc/hostname').read_text().strip() != 'desktop-lab' or os.getuid() == 0 or os.environ.get('USER') != 'tester':
        raise SystemExit('Deploy helper only runs as tester inside the desktop-lab guest.')
    cache = Path.home()/'.cache/dotfiles-vm'
    root = checkout_root(Path.home())
    if sys.argv[1:] == ['--inspect']:
        print(json.dumps(inspect(root, json.load(sys.stdin), cache/'export-registry.json')))
        return
    removed = apply(root, cache/'source.tar.gz', json.load(sys.stdin), cache/'export-registry.json')
    # Bootstrap older checkpoints before activating the new portable configs.
    # Existing registrations were validated by checkout_root; never take over.
    source = Path.home()/'.local/share/kanso/source'
    if not source.is_symlink():
        source.parent.mkdir(parents=True, exist_ok=True)
        source.symlink_to(root)
    print(json.dumps({'removed':removed}))


if __name__ == '__main__':
    main()
