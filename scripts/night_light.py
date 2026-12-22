#!/usr/bin/env python3
"""Control the session's night light, starting our backend only when requested."""
import argparse
import fcntl
from functools import lru_cache
import os
from pathlib import Path
import shutil
import subprocess
import time

UNIT = 'kanso-night-light.service'
STARTUP_TIMEOUT_S = 3.5


@lru_cache(maxsize=1)
def is_vm():
    """Return True when running inside a virtual machine (`systemd-detect-virt --vm --quiet`)."""
    try:
        result = subprocess.run(
            ['systemd-detect-virt', '--vm', '--quiet'],
            capture_output=True,
            timeout=1,
            check=False,
        )
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def is_supported():
    """Return True when Night Light (`hyprsunset`) is supported on this host."""
    return not is_vm()


def ipc(*args):
    runtime = os.environ.get('XDG_RUNTIME_DIR') or f"/run/user/{os.getuid()}"
    signature = os.environ.get('HYPRLAND_INSTANCE_SIGNATURE')
    if signature:
        socket_path = Path(runtime) / 'hypr' / signature / '.hyprsunset.sock'
        if not socket_path.is_socket():
            return None
    try:
        result = subprocess.run(['hyprctl', 'hyprsunset', *args], capture_output=True,
                                text=True, timeout=.7)
        return result.stdout.strip() if result.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def status():
    if is_vm():
        return {'available': False, 'enabled': False}
    temperature = ipc('temperature')
    if not temperature or not temperature.isdigit():
        return {'available': False, 'enabled': False}
    identity = ipc('identity', 'get')
    return {'available': True,
            'enabled': identity == 'false' if identity in {'true', 'false'} else None}


def temperature():
    from shell_preferences import read
    return str(6500 - 50 * read()['night_strength'])


def apply_strength():
    if is_vm():
        return
    runtime = Path(os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}'))
    with (runtime / 'kanso-night-light.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        current = status()
        # Editing the preference never turns on a disabled night light.
        if current.get('enabled') is True and ipc('temperature', temperature()) != 'ok':
            raise RuntimeError('Night light did not accept the new strength.')


def toggle():
    runtime = Path(os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}'))
    # Serialize rapid requests so each toggle observes the preceding result.
    with (runtime / 'kanso-night-light.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        _toggle()


def _toggle():
    if is_vm():
        raise RuntimeError('Night light is unavailable inside virtual machines.')
    current = status()
    if not current['available']:
        if not shutil.which('hyprsunset'):
            raise RuntimeError('Night light needs hyprsunset. Install the desktop runtime packages.')
        for verb in ('reset-failed', 'start'):
            # reset-failed can report an unloaded inactive unit on first use.
            # start resolves its installed file and remains a checked operation.
            subprocess.run(['systemctl', '--user', verb, UNIT], check=verb == 'start',
                           capture_output=True, text=True, timeout=2)
        deadline = time.monotonic() + STARTUP_TIMEOUT_S
        while time.monotonic() < deadline:
            current = status()
            if current['available']:
                break
            time.sleep(.05)
        if not current['available']:
            raise RuntimeError(
                'Night light could not start. Check kanso-night-light.service in the session journal.'
            )
    if current['enabled'] is None:
        raise RuntimeError('The night-light backend cannot report its state. Update hyprsunset.')
    response = ipc('identity') if current['enabled'] else ipc('temperature', temperature())
    if response != 'ok':
        raise RuntimeError('Night light did not accept the change: ' + (response or 'backend unavailable'))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--toggle', action='store_true')
    group.add_argument('--apply-strength', action='store_true')
    args = parser.parse_args()
    try:
        toggle() if args.toggle else apply_strength()
    except (RuntimeError, subprocess.SubprocessError) as error:
        raise SystemExit(str(error)) from None
