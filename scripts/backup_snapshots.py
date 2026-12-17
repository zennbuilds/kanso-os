"""Manual, encrypted Restic backups through the existing cloud connection."""
from __future__ import annotations

import fcntl
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import backup_service as cloud


SCOPE_TAGS = {'home': 'kanso-home', 'system': 'kanso-system', 'selected': 'kanso-selected'}
LEGACY_SCOPE_TAGS = {'home': 'zen-home', 'system': 'zen-system', 'selected': 'zen-selected'}


class BackupError(RuntimeError):
    pass


class RepositoryNotFound(BackupError):
    pass


def private_state() -> Path:
    path = cloud.get_state_dir() / 'snapshots'
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def write_private(path: Path, value: str) -> None:
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as out:
        temporary = Path(out.name)
        try:
            out.write(value)
            out.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def repository(prefs: dict) -> str:
    remote = prefs.get('remote_name', '')
    folder = prefs.get('folder_name') or cloud.default_folder_name()
    if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_. -]*', remote):
        raise BackupError('Connect cloud storage to continue.')
    if len(folder) > 120 or folder in {'.', '..'} or any(char in folder for char in '/\\:\n\r\0'):
        raise BackupError('Choose a cloud folder name of up to 120 characters without slashes or colons.')
    layout = prefs.get('snapshot_directory', 'restic')
    if layout not in {'restic', 'Full backup'}:
        raise BackupError('Choose a supported snapshot location.')
    return f'rclone:{remote}:{folder}/{layout}'


def password_file(prefs: dict) -> Path:
    identifier = hashlib.sha256(repository(prefs).encode()).hexdigest()
    return private_state() / f'{identifier}.password'


def environment(prefs: dict, password: Path, *, monitor_drive: bool = False) -> dict:
    if not shutil.which('restic') or not shutil.which('rclone'):
        raise BackupError('Install Restic and rclone to use encrypted cloud backup.')
    cloud.ensure_rclone_config_encrypted()
    inherited = {key: value for key, value in os.environ.items()
                 if key not in {'RESTIC_PASSWORD', 'RESTIC_PASSWORD_COMMAND', 'RESTIC_REPOSITORY_FILE'}}
    pacing = cloud.drive_pacing(prefs)
    return {
        **inherited,
        **pacing,
        **(cloud.DRIVE_TRANSFER_LOG if monitor_drive and pacing else {}),
        **({'RESTIC_PACK_SIZE': '128', 'RCLONE_DRIVE_CHUNK_SIZE': '64Mi'} if monitor_drive and pacing else {}),
        'RESTIC_REPOSITORY': repository(prefs),
        'RESTIC_PASSWORD_FILE': str(password),
        'RESTIC_CACHE_DIR': str(private_state() / 'cache'),
        'RESTIC_PROGRESS_FPS': '1',
        'RCLONE_CONFIG': str(cloud.get_rclone_config()),
        'RCLONE_PASSWORD_COMMAND': cloud.get_password_command(),
    }


def set_password(prefs: dict, password: str, *, existing: bool = False) -> None:
    if not password or any(char in password for char in '\r\n\0'):
        raise BackupError('Enter a backup password on one line.')
    if not existing and len(password) < 12:
        raise BackupError('Choose a backup password with at least 12 characters.')
    target = password_file(prefs)
    if existing:
        with tempfile.TemporaryDirectory(dir=target.parent) as work:
            candidate = Path(work) / 'password'
            write_private(candidate, password + '\n')
            snapshots(prefs, candidate)
    elif target.exists():
        raise BackupError('A backup password is already saved for this destination.')
    write_private(target, password + '\n')


def snapshots(prefs: dict, password: Path | None = None) -> list[dict]:
    secret = password or password_file(prefs)
    if not secret.is_file():
        raise BackupError('Enter the backup password to unlock your snapshots.')
    with (private_state() / 'restic.log').open('ab') as log:
        try:
            result = subprocess.run(['restic', '--json', 'snapshots'], env=environment(prefs, secret),
                                    stdout=subprocess.PIPE, stderr=log, text=True, timeout=90)
        except subprocess.TimeoutExpired as exc:
            raise BackupError('Cloud storage took too long to respond. Try again when online.') from exc
    if result.returncode == 10:
        raise RepositoryNotFound('No backup was found in this cloud folder. Check the folder name.')
    messages = {
        11: 'The backup is busy. Try again when the current operation finishes.',
        12: 'The password did not unlock this backup.',
    }
    if result.returncode:
        raise BackupError(messages.get(result.returncode, 'Could not read snapshots. Check your cloud connection.'))
    return sorted(json.loads(result.stdout) or [], key=lambda item: datetime.fromisoformat(item['time']), reverse=True)


def snapshot_scope(snapshot: dict) -> str:
    tags = snapshot.get('tags') or []
    for mapping in (SCOPE_TAGS, LEGACY_SCOPE_TAGS):
        for scope, tag in mapping.items():
            if tag in tags:
                return scope
    paths = snapshot.get('paths') or []
    if '/' in paths:
        return 'system'
    if len(paths) == 1:
        path = Path(paths[0])
        if path in {Path.home(), Path('/root')} or path.parent == Path('/home'):
            return 'home'
    return 'selected'


def restore(prefs: dict, snapshot: str) -> Path:
    if not re.fullmatch(r'[0-9a-f]{64}', snapshot):
        raise BackupError('Choose an available backup snapshot.')
    parent = Path.home() / 'Restored files'
    parent.mkdir(mode=0o700, exist_ok=True)
    destination = Path(tempfile.mkdtemp(prefix='Backup ', dir=parent))
    with (private_state() / 'restic.log').open('ab') as log:
        result = subprocess.run(['restic', 'restore', snapshot, '--target', str(destination), '--verify'],
                                env=environment(prefs, password_file(prefs)), stdout=log, stderr=log)
    if result.returncode:
        raise BackupError(f'Restore stopped. Any files downloaded so far are in {destination}.')
    return destination


def status(prefs: dict) -> dict:
    directory = private_state()
    with (directory / 'job.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            active = False
        except BlockingIOError:
            active = True
        record = read_json(directory / 'job.json')
    try:
        ready = password_file(prefs).is_file()
        matches = record.get('repository') == repository(prefs)
    except BackupError:
        ready = matches = False
    wanted_scope = prefs.get('full_scope', 'selected')
    recorded_scope = record.get('scope')
    scope_matches = wanted_scope == recorded_scope if recorded_scope else wanted_scope != 'system'
    if not matches or (not active and not scope_matches):
        record = {'status': 'starting' if active else 'idle'}
    elif not active and record.get('status') in {'starting', 'running', 'pausing'}:
        record['status'] = 'interrupted'
    elif active and record.get('status') in {'starting', 'running'}:
        if read_json(directory / 'pause.json').get('id') == record.get('id'):
            record['status'] = 'pausing'
    return {**record, 'ready': ready, 'active': active}


def pause(prefs: dict) -> None:
    record = status(prefs)
    if record.get('active') and record.get('id') and record['status'] in {'starting', 'running', 'pausing'}:
        write_private(private_state() / 'pause.json', json.dumps({'id': record['id']}))


def filesystem_estimate(source: Path) -> int:
    """Allocated filesystem space. The file scan determines the exact logical size."""
    info = source.stat()
    mount = source
    while mount.parent != mount and mount.parent.stat().st_dev == info.st_dev:
        mount = mount.parent
    # A Home directory sharing the root volume has no useful independent estimate.
    if mount == Path('/') and source != mount:
        return 0
    usage = os.statvfs(source)
    return (usage.f_blocks - usage.f_bfree) * usage.f_frsize


def mountpoints() -> set[Path]:
    """Read kernel mount paths without traversing protected boot directories."""
    def unescape(path: str) -> str:
        return re.sub(r'\\([0-7]{3})', lambda match: chr(int(match[1], 8)), path)

    rows = Path('/proc/self/mountinfo').read_text().splitlines()
    return {Path(unescape(row.split()[4])) for row in rows}


def system_sources() -> list[Path]:
    """Include the root tree, separate Home storage, and the boot volumes."""
    mounts = mountpoints()
    root, home = Path('/'), Path.home()
    sources = [root]
    if Path('/home') in mounts:
        sources.append(Path('/home'))
    if any(path not in sources and home.is_relative_to(path) for path in mounts):
        sources.append(home)
    sources.extend(path for path in map(Path, ('/boot', '/boot/efi', '/efi')) if path in mounts)
    return sources


def scope_estimate(prefs: dict) -> int:
    scope = prefs.get('full_scope')
    if scope == 'home':
        return filesystem_estimate(Path.home())
    if scope != 'system':
        return 0
    volumes = {}
    for path in system_sources():
        try:
            volumes[path.stat().st_dev] = filesystem_estimate(path)
        except OSError:
            # The scan can still read storage that only administrators can access.
            continue
    return sum(volumes.values())


def system_command(args: list[str], env: dict) -> list[str]:
    """Grant Restic temporary read access. rclone runs without capabilities."""
    if os.getuid() == 0:
        raise BackupError('Open Backup as your desktop user to request administrator access.')
    required = ('/usr/bin/pkexec', '/usr/bin/setpriv', '/usr/bin/restic', '/usr/bin/rclone')
    if any(not os.access(tool, os.X_OK) for tool in required):
        raise BackupError('Home + system needs polkit, util-linux, Restic, and rclone.')
    # pkexec sanitizes the environment. These values are paths or session addresses.
    names = ('HOME', 'XDG_STATE_HOME', 'XDG_CONFIG_HOME', 'XDG_RUNTIME_DIR', 'DBUS_SESSION_BUS_ADDRESS',
             'RCLONE_CONFIG', 'RCLONE_PASSWORD_COMMAND', 'RESTIC_PROGRESS_FPS', 'RESTIC_PACK_SIZE',
             'RCLONE_TPSLIMIT', 'RCLONE_TPSLIMIT_BURST', 'RCLONE_DRIVE_PACER_MIN_SLEEP', 'RCLONE_DRIVE_PACER_BURST',
             'RCLONE_LOG_LEVEL', 'RCLONE_USE_JSON_LOG', 'RCLONE_DRIVE_CHUNK_SIZE')
    transport_environment = [f'{name}={env[name]}' for name in names if name in env]
    rclone_args = '--inh-caps=-all --ambient-caps=-all -- /usr/bin/rclone serve restic --stdio --b2-hard-delete'
    return [
        '/usr/bin/pkexec', '--disable-internal-agent', '/usr/bin/setpriv',
        f'--reuid={os.getuid()}', f'--regid={os.getgid()}', '--init-groups',
        '--inh-caps=-all,+dac_read_search', '--ambient-caps=-all,+dac_read_search',
        '--bounding-set=-all,+dac_read_search', '--no-new-privs', '--pdeathsig=TERM',
        '/usr/bin/env', *transport_environment, '/usr/bin/restic', '--json',
        '--repo', env['RESTIC_REPOSITORY'], '--password-file', env['RESTIC_PASSWORD_FILE'],
        '--cache-dir', env['RESTIC_CACHE_DIR'], '-o', 'rclone.program=/usr/bin/setpriv',
        '-o', f'rclone.args={rclone_args}', *args,
    ]


def backup_arguments(prefs: dict) -> list[str]:
    scope = prefs.get('full_scope')
    paths = []
    if scope == 'system':
        paths = [str(path) for path in system_sources()]
    elif scope == 'home':
        paths = [str(Path.home())]
    else:
        for folder in prefs.get('folders', []):
            if folder.get('enabled', True):
                path = cloud.resolve_folder_path(folder)
                if path and path.is_dir() and str(path) not in paths:
                    paths.append(str(path))
                elif path and not folder.get('xdg_key'):
                    raise BackupError(f"Reconnect or deselect {folder['name']} before starting the backup.")
    if not paths:
        raise BackupError('Choose at least one available folder to back up.')
    # Let Restic use its latest snapshot of this host even when the scope grows.
    args = ['backup', '--verbose=2', '--one-file-system', '--group-by', 'host',
            '--tag', 'kanso-os', '--tag', SCOPE_TAGS.get(scope, SCOPE_TAGS['selected'])]
    excludes = [str(cloud.get_state_dir()), str(cloud.get_config_dir()),
                str(Path.home() / '.local/state/kanso-drive-backup')]
    if scope == 'system':
        excludes.extend(['/dev', '/proc', '/run', '/sys'])
    if scope not in {'home', 'system'}:
        # Preserve the filters of existing selected-folder snapshots.
        excludes.extend(pattern.removesuffix('/**') for pattern in cloud.HARD_EXCLUSIONS)
        if prefs.get('smart_exclusions', True):
            excludes.extend(pattern.removesuffix('/**') for pattern in cloud.SMART_EXCLUSIONS)
        excludes.extend(pattern.strip() for pattern in prefs.get('custom_exclusions', []) if pattern.strip())
    for pattern in excludes:
        args.extend(['--exclude', pattern])
    return [*args, '--', *paths]


def previous_drive_setup() -> dict:
    """Read the connection manifest from the earlier manual Drive setup."""
    directory = cloud.get_state_dir().with_name('kanso-drive-backup')
    prefs = read_json(directory / 'connection.json')
    for name in ('connection.json', 'rclone.conf', 'restic-password'):
        path = directory / name
        try:
            attributes = path.stat()
        except OSError:
            return {}
        if not path.is_file() or path.is_symlink() or attributes.st_uid != os.getuid() or attributes.st_mode & 0o077:
            return {}
    if not all(isinstance(prefs.get(key), str) and prefs[key] for key in ('remote_name', 'folder_name')):
        return {}
    try:
        repository(prefs)
    except BackupError:
        return {}
    return {key: prefs[key] for key in ('remote_name', 'folder_name')}


def attach_drive_setup() -> dict:
    prefs = previous_drive_setup()
    if not prefs:
        raise BackupError('The previously configured Drive backup could not be found.')
    directory = cloud.get_state_dir().with_name('kanso-drive-backup')
    with (directory / 'run.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise BackupError('Pause the previous backup before connecting it here.') from exc
        cloud.import_drive_connection(directory / 'rclone.conf', prefs['remote_name'])
        password = (directory / 'restic-password').read_text().removesuffix('\n')
        set_password(prefs, password, existing=True)
    write_private(private_state() / 'job.json', json.dumps({'repository': repository(prefs), 'status': 'paused'}))
    return {**prefs, 'configured': True, 'provider': 'drive', 'provider_type': 'drive',
            'snapshot_directory': 'restic', 'full_scope': 'home',
            'folders': [{'id': 'custom_home', 'name': 'Home folder', 'path': str(Path.home()), 'enabled': True}],
            'smart_exclusions': False}


def _run_command(args: list[str], env: dict, directory: Path, record: dict, save, lock_fd: int, *, system=False) -> int:
    def collect(line: bytes) -> None:
        if b'"verbose_status"' in line and b'"scan_finished"' not in line:
            return
        try:
            item = json.loads(line)
        except ValueError:
            return
        if not isinstance(item, dict):
            return
        if item.get('message_type') == 'status' and record['status'] == 'running':
            done = item.get('bytes_done', 0)
            changes = {'authorization_pending': False, 'bytes_done': done, 'total_bytes': item.get('total_bytes', 0),
                       'files_done': item.get('files_done', 0), 'total_files': item.get('total_files', 0)}
            if done != record.get('bytes_done'):
                changes['last_progress_at'] = time.time()
            save(**changes)
        elif item.get('action') == 'scan_finished':
            save(authorization_pending=False, scan_finished=True, scanned_bytes=item.get('data_size', 0), scanned_files=item.get('total_files', 0))
        elif item.get('message_type') == 'summary':
            save(snapshot=item.get('snapshot_id', ''), uploaded_bytes=item.get('data_added_packed', 0))

    drive = 'RCLONE_DRIVE_PACER_MIN_SLEEP' in env
    options = ['-o', 'rclone.connections=3'] if drive else []
    command = system_command([*options, *args], env) if system else ['restic', '--json', *options, *args]
    # A system backup holds administrator read access for this Restic process only.
    retry = drive and not system and args[0] in {'backup', 'snapshots'}
    transfer = cloud.retry_transfer if retry else cloud.monitor_transfer
    return transfer(command, env, directory / 'restic.log', lock_fd, record, save,
                    lambda: read_json(directory / 'pause.json').get('id') == record['id'], collect)


def run(prefs: dict) -> None:
    directory = private_state()
    with (directory / 'job.lock').open('a') as lock:
        # A status reader can briefly hold a shared lock when Start is clicked.
        deadline = time.monotonic() + 1
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    return
                time.sleep(0.05)
        target = repository(prefs)
        old = read_json(directory / 'job.json')
        scope = prefs.get('full_scope', 'selected')
        record = {'id': uuid4().hex, 'repository': target, 'status': 'starting', 'scope': scope}
        if old.get('repository') == target and old.get('scope', 'selected') == scope:
            record['last_completed'] = old.get('last_completed', '')

        def save(**changes):
            record.update(changes)
            write_private(directory / 'job.json', json.dumps(record))

        save()
        try:
            args = backup_arguments(prefs)
            secret = password_file(prefs)
            if not secret.is_file():
                raise BackupError('Set a backup password before starting.')
            env = environment(prefs, secret, monitor_drive=True)
            local_destination = cloud.local_alias_directory(prefs)
            if local_destination is not None:
                first_path = args.index('--')
                args[first_path:first_path] = ['--exclude', glob.escape(str(local_destination))]
            code = _run_command(['snapshots'], env, directory, record, save, lock.fileno())
            if code == 10 and record['status'] != 'pausing':
                code = _run_command(['init'], env, directory, record, save, lock.fileno())
            if record['status'] != 'pausing':
                if code:
                    if cloud.recently_limited(record):
                        raise BackupError('Cloud storage kept limiting requests. Resume in a few minutes.')
                    raise BackupError('Could not open the backup repository. Check your connection and password.')
                system = scope == 'system'
                save(status='running', estimated_bytes=scope_estimate(prefs), last_progress_at=time.time(),
                     authorization_pending=system)
                code = _run_command(args, env, directory, record, save, lock.fileno(), system=system)
                if record.get('authorization_pending'):
                    save(authorization_pending=False)
            if code == 0 and record.get('snapshot'):
                save(status='complete', last_completed=datetime.now(timezone.utc).isoformat())
            elif code == 3 and record.get('snapshot'):
                save(status='partial', error='Some files could not be read. Review the backup log and try again.')
            elif record['status'] == 'pausing':
                save(status='paused')
            elif scope == 'system' and code in {126, 127}:
                save(status='failed', error='Administrator access could not be granted. Resume to request it again.')
            elif cloud.recently_limited(record):
                save(status='failed', error='The cloud provider kept limiting requests. You can resume later.')
            else:
                save(status='failed', error='The upload stopped. Check your connection, then resume.')
        except (RuntimeError, OSError) as error:
            save(status='failed', authorization_pending=False, error=str(error))
