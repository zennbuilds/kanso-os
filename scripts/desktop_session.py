#!/usr/bin/env python3
"""Own supervised desktop services for exactly one Hyprland connection."""
import argparse
from contextlib import nullcontext
import fcntl
import os
from pathlib import Path
import socket
import signal
import subprocess
import sys

UNITS = (
    'kanso-shell.service', 'kanso-launcher.service', 'kanso-power-menu.service',
    'kanso-switcher.service', 'kanso-wallpaper.service',
)
ENVIRONMENT = ('WAYLAND_DISPLAY', 'DISPLAY', 'HYPRLAND_INSTANCE_SIGNATURE', 'XDG_CURRENT_DESKTOP', 'XDG_SESSION_TYPE', 'KANSO_TERMINAL', 'PATH', 'DBUS_SESSION_BUS_ADDRESS')


def systemctl(*args):
    return subprocess.run(['systemctl', '--user', *args], capture_output=True, text=True, timeout=12, check=True)


def recover():
    # Refresh the manager before starting anything: a restored D-Bus manager
    # must never send our GTK clients to a stale Wayland socket.
    systemctl('import-environment', *(key for key in ENVIRONMENT if key in os.environ))
    systemctl('start', 'kanso-desktop-session.target')
    for unit in (*UNITS, 'kanso-night-light.service', 'kanso-speech.service', 'kanso-power.service'):
        try:
            state = systemctl('show', unit, '--property=ActiveState', '--value').stdout.strip()
            if state == 'failed' or (state == 'inactive' and unit in UNITS):
                systemctl('reset-failed', unit)
                systemctl('start', unit)
        except (subprocess.SubprocessError, OSError):
            continue


def ignore_suspend_key():
    """Hold a logind lock for the ambiguous hardware suspend key until logout."""
    from gi.repository import Gio, GLib

    try:
        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        reply, fds = bus.call_with_unix_fd_list_sync(
            'org.freedesktop.login1', '/org/freedesktop/login1',
            'org.freedesktop.login1.Manager', 'Inhibit',
            GLib.Variant('(ssss)', ('handle-suspend-key', 'Kanso OS',
                                   'Ignore the hardware suspend key during the desktop session', 'block')),
            GLib.VariantType.new('(h)'), Gio.DBusCallFlags.NONE, 3000, None, None,
        )
        return os.fdopen(fds.get(reply.unpack()[0]), 'wb')
    except (GLib.Error, OSError) as error:
        print(f'Could not inhibit the suspend key: {error}', file=sys.stderr)
        return nullcontext()


def runtime_directory():
    return Path(os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}'))


def events_socket_path():
    return runtime_directory() / 'hypr' / os.environ['HYPRLAND_INSTANCE_SIGNATURE'] / '.socket2.sock'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--recover', action='store_true')
    args = parser.parse_args()
    if args.recover:
        subprocess.run(['hyprctl', 'dispatch', 'hl.dsp.dpms({ action = "enable" })'], check=False, timeout=3)
        recover()
        return
    if not os.environ.get('HYPRLAND_INSTANCE_SIGNATURE'):
        return
    with (runtime_directory() / 'kanso-desktop-session.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        with socket.socket(socket.AF_UNIX) as connection:
            connection.connect(str(events_socket_path()))
            def disconnect(*_):
                try:
                    connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                signal.signal(sig, disconnect)
            with ignore_suspend_key():
                try:
                    systemctl('stop', 'kanso-desktop-session.target')
                    systemctl('daemon-reload')
                    recover()
                    while connection.recv(4096):
                        pass
                finally:
                    systemctl('stop', 'kanso-desktop-session.target')


if __name__ == '__main__':
    main()
