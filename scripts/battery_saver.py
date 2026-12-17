"""Own only the temporary power profile selected by low-battery mode."""
import json
import os
from pathlib import Path
import subprocess


def profile(*args):
    import shutil
    if shutil.which('powerprofilesctl'):
        result = subprocess.run(['powerprofilesctl', *args], capture_output=True, text=True, timeout=3)
        if result.returncode == 0:
            return result.stdout.strip()
        if args and args[0] in {'get', 'set'}:
            # Fall through to D-Bus if CLI failed (e.g., tuned-ppd transition).
            pass
        else:
            raise RuntimeError((result.stderr or 'Power profiles are unavailable.').strip())
    from power_policy import read_power_profiles_dbus, set_power_profile_dbus
    if args == ('get',):
        dbus = read_power_profiles_dbus()
        if dbus is not None:
            return dbus[0]
        raise RuntimeError('Power profiles are unavailable.')
    if len(args) == 2 and args[0] == 'set':
        if set_power_profile_dbus(args[1]):
            return ''
        raise RuntimeError('Power profiles are unavailable.')
    raise RuntimeError('Power profiles are unavailable.')


def sync(mode, state=None):
    state = state or Path(os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}')) / 'kanso-battery-saver.json'
    if mode == 'emergency':
        if state.exists():
            return  # Do not repeatedly override a later user profile choice.
        previous = profile('get')
        if previous != 'power-saver':
            profile('set', 'power-saver')
        from settings_backend import atomic_write
        atomic_write(state, json.dumps({'previous': previous}) + '\n')
        return
    if not state.exists():
        return
    try:
        previous = json.loads(state.read_text()).get('previous')
    except (OSError, ValueError, AttributeError):
        previous = None
    if previous in {'balanced', 'performance'} and profile('get') == 'power-saver':
        profile('set', previous)
    state.unlink(missing_ok=True)


if __name__ == '__main__':
    import sys
    try:
        sync(sys.argv[1])
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
