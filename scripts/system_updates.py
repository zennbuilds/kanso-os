"""Arch package overview and explicit full-system update entry point."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess


def execute(argv, timeout=120, allowed=(0,), empty_is_current=False):
    result = subprocess.run(argv, text=True, capture_output=True, timeout=timeout, env={**os.environ, 'LC_ALL': 'C'})
    # yay -Qua mirrors pacman's quiet query: no matches is exit 1 with no
    # output. Do not hide network/database diagnostics or other failures.
    if empty_is_current and result.returncode == 1 and not result.stdout.strip() and not result.stderr.strip():
        return ''
    if result.returncode not in allowed:
        raise RuntimeError((result.stderr or result.stdout or f'{argv[0]} exited with code {result.returncode}.').strip()[-1500:])
    return result.stdout.strip()


def status(state):
    counts = {'installed': None, 'foreign': None}
    errors = []
    if shutil.which('pacman'):
        for key, query in [('installed', '-Q'), ('foreign', '-Qm')]:
            try:
                # -Qm returns 1 with empty output when there are no matches.
                counts[key] = len(execute(['pacman', query], timeout=15,
                                         empty_is_current=query == '-Qm').splitlines())
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
                errors.append(f'Package overview ({query}): {error}')
    else:
        errors.append('Package overview: pacman is unavailable.')
    try:
        cached = json.loads((state / 'updates.json').read_text())
    except (OSError, ValueError):
        cached = {'checked': None, 'repository': [], 'aur': [], 'error': ''}
    return {**cached, **counts,
            'error': '\n'.join(filter(None, [cached.get('error', ''), *errors])),
            'available': bool(shutil.which('checkupdates')), 'yay': bool(shutil.which('yay'))}


def check(state):
    # checkupdates uses a separate sync database; never run pacman -Sy.
    if not shutil.which('checkupdates'):
        raise RuntimeError('Install pacman-contrib to check repository updates.')
    import fcntl
    from settings_backend import atomic_write
    state.mkdir(parents=True, exist_ok=True)
    with (state / 'updates.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError('An update check is already running.') from error
        repo = execute(['checkupdates', '--nocolor'], allowed=(0, 2)).splitlines()
        aur, error = [], ''
        if shutil.which('yay'):
            try:
                aur = execute(['yay', '-Qua', '--color', 'never'], allowed=(0,), empty_is_current=True).splitlines()
            except (RuntimeError, subprocess.TimeoutExpired) as failure:
                error = 'AUR check: ' + str(failure)
        cached = {'checked': datetime.now(timezone.utc).isoformat(), 'repository': repo, 'aur': aur, 'error': error}
        atomic_write(state / 'updates.json', json.dumps(cached, indent=2) + '\n')
    return status(state)


def launch():
    import kanso_paths
    from settings_backend import REPO
    terminal = os.environ.get('KANSO_TERMINAL', 'kitty')
    if not shutil.which(terminal):
        raise RuntimeError('The configured terminal is unavailable.')
    from desktop_launch import launch as launch_app
    launch_app([terminal, '--', 'bash', str(kanso_paths.script_path('system_update.sh', repo=REPO))])
