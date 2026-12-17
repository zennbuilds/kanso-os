"""Browser-visible copies of explicitly selected files and folders."""
from __future__ import annotations

import fcntl
import glob
import hashlib
import json
import os
import stat
import time
from pathlib import Path
from uuid import uuid4

import backup_service as cloud
from backup_snapshots import BackupError, read_json, repository, write_private


def directory() -> Path:
    state = cloud.get_state_dir() / 'atomic'
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    return state


def destination(prefs: dict) -> str:
    parent, _ = repository(prefs).removeprefix('rclone:').rsplit('/', 1)
    return f'{parent}/Atomic backups'


def sources(prefs: dict) -> list[Path]:
    protected = excluded_paths()
    selected = []
    names = set()
    for item in prefs.get('atomic_paths', []):
        path = Path(item)
        if not path.is_absolute() or path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise BackupError(f'{path.name or "Selected item"} is unavailable. Remove it or reconnect its drive.')
        resolved = path.resolve()
        if any(resolved.is_relative_to(secret) for secret in protected):
            raise BackupError('Backup connection files must stay on this computer.')
        if not path.name or path.name.casefold() in names:
            raise BackupError('Choose items with different names so they have distinct places in cloud storage.')
        names.add(path.name.casefold())
        selected.append(resolved)
    return selected


def excluded_paths() -> list[Path]:
    return [path.resolve() for path in
            (cloud.get_config_dir(), cloud.get_state_dir(), Path.home() / '.local/state/kanso-drive-backup')]


def source_signature(source: Path, excluded: list[Path]) -> str:
    """Track local changes without hashing every file or contacting the provider."""
    digest = hashlib.sha256()
    paths = [source]
    while paths:
        path = paths.pop()
        if path in excluded:
            continue
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            paths.extend(sorted(path.iterdir(), reverse=True))
            entry = (str(path), 'directory')
        elif stat.S_ISREG(info.st_mode):
            entry = (str(path), info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        else:
            continue
        digest.update(json.dumps(entry).encode())
    return digest.hexdigest()


def copy_receipts(target: str) -> Path:
    remote, path = target.split(':', 1)
    key = hashlib.sha256(path.encode()).hexdigest()
    return directory() / f'{remote_key(remote)}-{key}.json'


def remote_key(remote: str) -> str:
    return hashlib.sha256(remote.encode()).hexdigest()


def reset_copy_receipts(remote: str) -> None:
    for path in directory().glob(f'{remote_key(remote)}-*.json'):
        path.unlink(missing_ok=True)


def synced(prefs: dict) -> bool:
    try:
        selected = sources(prefs)
        if not selected:
            return False
        recorded = read_json(copy_receipts(destination(prefs)))
        copies = recorded.get('copies', {})
        excluded = excluded_paths()
        if recorded.get('local_destination'):
            excluded.append(Path(recorded['local_destination']))
        return all(source.name.casefold() in copies
                   and copies[source.name.casefold()] == source_signature(source, excluded) for source in selected)
    except (OSError, BackupError):
        return False


def status(prefs: dict) -> dict:
    root = directory()
    with (root / 'job.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            active = False
        except BlockingIOError:
            active = True
        record = read_json(root / 'job.json')
    try:
        matches = record.get('destination') == destination(prefs)
    except BackupError:
        matches = False
    if not matches:
        record = {'status': 'starting' if active else 'idle'}
    elif not active and record.get('status') == 'running':
        record['status'] = 'interrupted'
    elif active and read_json(root / 'pause.json').get('id') == record.get('id'):
        record['status'] = 'pausing'
    return {**record, 'active': active}


def pause(prefs: dict) -> None:
    record = status(prefs)
    if record['active'] and record.get('id'):
        write_private(directory() / 'pause.json', json.dumps({'id': record['id']}))


def run(prefs: dict) -> None:
    root = directory()
    with (root / 'job.lock').open('a') as lock:
        deadline = time.monotonic() + 1
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    return
                time.sleep(0.05)
        target = destination(prefs)
        record = {'id': uuid4().hex, 'destination': target, 'status': 'running', 'done': 0}

        def save(**changes):
            record.update(changes)
            write_private(root / 'job.json', json.dumps(record))

        def pause_requested():
            return read_json(root / 'pause.json').get('id') == record['id']

        save()
        try:
            selected = sources(prefs)
            if not selected:
                raise BackupError('Choose files or folders to upload.')
            save(total=len(selected))
            cloud.ensure_rclone_config_encrypted()
            pacing = cloud.drive_pacing(prefs)
            env = {**os.environ, **pacing, 'RCLONE_PASSWORD_COMMAND': cloud.get_password_command()}
            transfer = cloud.retry_transfer if pacing else cloud.monitor_transfer
            if pacing:
                env.update(cloud.DRIVE_TRANSFER_LOG)
            excluded = excluded_paths()
            local_destination = cloud.local_alias_directory(prefs)
            if local_destination is not None:
                excluded.append(local_destination)
            receipts = copy_receipts(target)
            copies = read_json(receipts).get('copies', {})
            for index, source in enumerate(selected, 1):
                if pause_requested():
                    save(status='paused')
                    return
                save(item=source.name, rate_limited_at=0)
                folder = source.is_dir()
                args = ['rclone', '--config', str(cloud.get_rclone_config()), 'copy' if folder else 'copyto']
                if any(source.is_relative_to(path) for path in excluded):
                    raise BackupError('Choose files and folders outside the backup destination.')
                if folder:
                    args.append('--create-empty-src-dirs')
                    for path in excluded:
                        if path.is_relative_to(source):
                            args.extend(['--exclude', '/' + glob.escape(path.relative_to(source).as_posix()) + '/**'])
                name = source.name.casefold()
                signature = source_signature(source, excluded)
                if pause_requested():
                    save(status='paused')
                    return
                if copies.get(name) == signature:
                    save(done=index)
                    continue
                args.extend(['--', str(source), f'{target}/{source.name}'])
                code = transfer(args, env, root / 'rclone.log', lock.fileno(), record, save, pause_requested)
                if record['status'] == 'pausing':
                    save(status='paused')
                    return
                if code:
                    if cloud.recently_limited(record):
                        raise BackupError('Cloud storage kept limiting requests. Resume in a few minutes.')
                    raise BackupError(f'Cloud storage could not copy {source.name}. Check the connection and try again.')
                copies[name] = signature
                write_private(receipts, json.dumps({'copies': copies,
                                                   'local_destination': str(local_destination or '')}))
                save(done=index)
            save(status='complete', item='')
        except (OSError, RuntimeError) as exc:
            save(status='failed', error=str(exc))
