#!/usr/bin/env python3
"""Session-owned idle/lid inhibition; independent of panel/theme restarts."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import time

UNIT = 'kanso-keep-awake.service'
WHO = 'Kanso keep awake'


def run(*args, check=True, timeout=5):
    return subprocess.run(args, capture_output=True, text=True, check=check, timeout=timeout)


def status():
    try:
        from gi.repository import Gio, GLib
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        reply = bus.call_sync(
            'org.freedesktop.systemd1',
            '/org/freedesktop/systemd1',
            'org.freedesktop.systemd1.Manager',
            'GetUnit',
            GLib.Variant('(s)', (UNIT,)),
            None, Gio.DBusCallFlags.NONE, 500, None,
        )
        unit_path = reply.unpack()[0]
        prop = bus.call_sync(
            'org.freedesktop.systemd1',
            unit_path,
            'org.freedesktop.DBus.Properties',
            'Get',
            GLib.Variant('(ss)', ('org.freedesktop.systemd1.Unit', 'ActiveState')),
            None, Gio.DBusCallFlags.NONE, 500, None,
        )
        return prop.unpack()[0] == 'active'
    except Exception:
        result = run('systemctl', '--user', 'is-active', UNIT, check=False)
        return result.stdout.strip() == 'active'


def toggle():
    runtime = Path(os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}'))
    with (runtime / 'kanso-keep-awake.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        change()


def change():
    if status():
        run('systemctl', '--user', 'stop', UNIT)
        return
    run('systemctl', '--user', 'reset-failed', UNIT, check=False)
    run('systemctl', '--user', 'start', UNIT)
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        raw = run('busctl', '--json=short', 'call', 'org.freedesktop.login1',
                  '/org/freedesktop/login1', 'org.freedesktop.login1.Manager', 'ListInhibitors')
        entries = json.loads(raw.stdout)['data'][0]
        if any(item[1] == WHO and item[4] == os.getuid() and 'idle' in item[0].split(':') for item in entries):
            return
        time.sleep(.1)
    run('systemctl', '--user', 'stop', UNIT)
    raise RuntimeError('Keep awake could not acquire its inhibitor. Check the desktop service log.')


class LidDisplay:
    """Only restore built-in outputs this helper actually switched off."""
    def __init__(self):
        self.off = set()

    def update(self, closed, monitors, dispatch):
        if closed:
            for monitor in monitors:
                name = monitor['name']
                if name.startswith(('eDP-', 'LVDS-', 'DSI-')) and monitor.get('dpmsStatus', True) and name not in self.off:
                    if dispatch('off', name) is not False:
                        self.off.add(name)
        else:
            present = {m['name'] for m in monitors}
            for name in list(self.off):
                if name not in present or dispatch('on', name) is not False:
                    self.off.discard(name)


def watch_lid(enabled):
    import signal
    from gi.repository import Gio, GLib
    stopping = False
    def stop(*_):
        nonlocal stopping
        stopping = True
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
    display = LidDisplay()
    def monitors():
        try:
            return json.loads(run('hyprctl', 'monitors', '-j').stdout)
        except (OSError, ValueError, subprocess.SubprocessError):
            return None
    def dispatch(state, name):
        from hyprland_lua_config import dispatcher
        try:
            run('hyprctl', 'dispatch', dispatcher('dpms', {'action': 'enable' if state == 'on' else 'disable', 'monitor': name}))
            return True
        except (OSError, subprocess.SubprocessError):
            return False
    try:
        while not stopping:
            if enabled:
                try:
                    closed = bus.call_sync('org.freedesktop.login1', '/org/freedesktop/login1',
                        'org.freedesktop.DBus.Properties', 'Get',
                        GLib.Variant('(ss)', ('org.freedesktop.login1.Manager', 'LidClosed')),
                        None, Gio.DBusCallFlags.NONE, 3000, None).unpack()[0]
                except GLib.Error:
                    closed = None
                if closed is not None and (closed or display.off):
                    outputs = monitors()
                    if outputs is not None:
                        display.update(closed, outputs, dispatch)
            time.sleep(.5)
    finally:
        if display.off:
            outputs = monitors()
            if outputs is not None:
                display.update(False, outputs, dispatch)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hold', action='store_true')
    parser.add_argument('--watch-lid', choices=('yes', 'no'))
    args = parser.parse_args()
    if args.hold:
        from shell_preferences import read
        lid = read()['keep_awake_lid']
        what = 'idle:handle-lid-switch' if lid else 'idle'
        os.execvp('systemd-inhibit', ['systemd-inhibit', '--what=' + what, '--mode=block',
            '--who=' + WHO, '--why=Keep background work running', sys.executable,
            str(Path(__file__).resolve()), '--watch-lid', 'yes' if lid else 'no'])
    elif args.watch_lid:
        watch_lid(args.watch_lid == 'yes')
    else:
        toggle()


if __name__ == '__main__':
    main()
