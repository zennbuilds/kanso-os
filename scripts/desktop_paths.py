#!/usr/bin/env python3
"""Register the runtime source, or move a checkout and repair only its own links."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile


def runtime_source(home):
    # Deliberately fixed: Stow configs and systemd units share this user path.
    return home / '.local/share/kanso/source'


def link_target(link):
    return Path(os.path.abspath(link.parent / os.readlink(link)))


def validate_registration(root, home):
    source = runtime_source(home)
    if source.is_symlink():
        if source.resolve() != root.resolve():
            raise ValueError(f'Runtime source already belongs to another checkout: {source}')
    elif source.exists():
        raise ValueError(f'Refusing to replace a non-symlink runtime source: {source}')
    if source.parent.resolve().is_relative_to(root.resolve()):
        raise ValueError('Runtime source must be outside the checkout')
    return source


def replace_link(link, target):
    # Create beside the target so publication is atomic; preserve relative links.
    fd, temporary = tempfile.mkstemp(prefix='.desktop-link-', dir=link.parent)
    os.close(fd)
    Path(temporary).unlink()
    try:
        os.symlink(target, temporary)
        os.replace(temporary, link)
    finally:
        Path(temporary).unlink(missing_ok=True)


def register(root, home, dry_run=False):
    source = validate_registration(root, home)
    if not dry_run:
        source.parent.mkdir(parents=True, exist_ok=True)
        replace_link(source, str(root.resolve()))
    return source


def owned_links(root, home):
    candidates = [p for p in home.iterdir() if p.is_symlink()]
    # No cache, secret store or whole-home crawl. Never follow directory links.
    for base in [home/'.config', home/'.local/bin', home/'.local/share', home/'.local/state', root]:
        if base.is_symlink() or not base.is_dir():
            continue
        for parent, directories, files in os.walk(base, followlinks=False):
            directories[:] = [name for name in directories if name != '.git']
            candidates.extend(Path(parent)/name for name in directories + files
                              if (Path(parent)/name).is_symlink())
    return sorted({p for p in candidates if link_target(p).is_relative_to(root)})


def relocate(root, destination, home, dry_run=False):
    root, home = root.resolve(), home.resolve()
    destination = destination.expanduser().absolute()
    destination = destination.parent.resolve() / destination.name
    source = validate_registration(root, home)
    git_dir = root/'.git'
    if git_dir.is_file() or (git_dir/'worktrees').exists():
        raise ValueError('Git worktrees require Git/app-managed movement; refusing a plain directory move')
    if destination.exists() or destination.is_symlink():
        raise ValueError(f'Destination already exists: {destination}')
    if source.parent.resolve().is_relative_to(destination):
        raise ValueError('Destination must not contain the runtime source link')
    if destination.is_relative_to(root) or root.is_relative_to(destination):
        raise ValueError('Destination must be outside the current checkout')
    if not destination.parent.is_dir() or destination.parent.stat().st_dev != root.stat().st_dev:
        raise ValueError('Move requires an existing parent on the same filesystem')
    changes = []
    for link in owned_links(root, home):
        moved_link = destination / link.relative_to(root) if link.is_relative_to(root) else link
        new_target = destination / link_target(link).relative_to(root)
        old_target = os.readlink(link)
        target = str(new_target) if os.path.isabs(old_target) else os.path.relpath(new_target, moved_link.parent)
        changes.append({'path':str(link), 'after_path':str(moved_link), 'before':old_target, 'after':target})
    plan = {'from':str(root), 'to':str(destination), 'runtime_source':str(source), 'links':changes}
    if dry_run:
        return plan
    receipts = home/'.local/state/kanso/relocations'
    receipts.mkdir(parents=True, exist_ok=True)
    fd, filename = tempfile.mkstemp(prefix=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ-'), suffix='.json', dir=receipts)
    receipt = Path(filename)
    with os.fdopen(fd, 'w') as output:
        json.dump({**plan, 'result':'prepared'}, output, indent=2)
    applied = []
    moved = False
    registered = source.is_symlink()
    try:
        root.rename(destination)
        moved = True
        for change in changes:
            link = Path(change['after_path'])
            if not link.is_symlink() or os.readlink(link) != change['before']:
                raise RuntimeError(f'Link changed during relocation: {link}')
            replace_link(link, change['after'])
            applied.append(change)
        register(destination, home)
        receipt.write_text(json.dumps({**plan, 'result':'complete'}, indent=2)+'\n')
    except BaseException:
        for change in reversed(applied):
            replace_link(Path(change['after_path']), change['before'])
        if moved:
            if not registered:
                source.unlink(missing_ok=True)
            destination.rename(root)
        receipt.write_text(json.dumps({**plan, 'result':'rolled-back'}, indent=2)+'\n')
        raise
    return {**plan, 'receipt':str(receipt)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dry-run', action='store_true')
    sub = parser.add_subparsers(dest='action', required=True)
    sub.add_parser('register', help='Register this checkout without changing preferences')
    move = sub.add_parser('move', help='Move this checkout and repair links; no service or theme reset')
    move.add_argument('destination', type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    if not os.environ.get('HOME'):
        parser.error('HOME is not set')
    home = Path.home()
    try:
        result = register(root, home, args.dry_run) if args.action == 'register' else relocate(root, args.destination, home, args.dry_run)
    except (ValueError, OSError, RuntimeError) as error:
        parser.exit(1, f'{error}\n')
    print(json.dumps(str(result) if isinstance(result, Path) else result, indent=2))


if __name__ == '__main__':
    main()
