#!/usr/bin/env python3
"""Keep the saved still wallpaper available on every output in this session."""
import json
from pathlib import Path
import socket
import subprocess
import time

from desktop_session import events_socket_path
import kanso_paths
from shortcut_wallpaper import apply_reference, connected_monitors, reference_is_active

STATE = Path.home() / '.local/state/kanso'
FALLBACK = kanso_paths.wallpapers_dir() / 'sea-glass-tidal-dark.png'
if not FALLBACK.is_file():
    theme_fallback = kanso_paths.themes_dir() / 'sea_glass/wp.png'
    if theme_fallback.is_file():
        FALLBACK = theme_fallback
OUTPUT_EVENTS = (b'monitoradded', b'monitorremoved', b'configreloaded')


def query():
    try:
        result = subprocess.run(['awww', 'query', '--json'], check=True, capture_output=True, timeout=3)
        return json.loads(result.stdout).get('', [])
    except (subprocess.SubprocessError, ValueError):
        return None


def fill_empty_outputs(outputs, state=STATE):
    names = [output['name'] for output in outputs if not output.get('displaying', {}).get('image')]
    if not names:
        return
    saved = state / 'current-wallpaper'
    wallpaper = saved if saved.is_file() else FALLBACK
    result = subprocess.run(
        ['awww', 'img', '--outputs', ','.join(names), '--transition-type', 'none', str(wallpaper)],
        capture_output=True, timeout=8,
    )
    if result.returncode:
        # The output may have disappeared while its image was being prepared.
        # Let the next reconciliation query the updated output list.
        print(result.stderr.decode(errors='replace').strip(), flush=True)



def reconcile_reference(previous, state=STATE):
    if not reference_is_active(state):
        return None
    repo = kanso_paths.lib_root()
    hypr = kanso_paths.hypr_dir(repo=repo)
    inputs = (hypr / "hyprland.lua", hypr / "hyprshell.toml", state / "gtk-apps-theme.json")
    monitors = connected_monitors()
    geometry = sorted(
        (m["name"], m["width"], m["height"], m.get("transform"), m.get("scale"), tuple(m.get("reserved", ())))
        for m in monitors
    )
    stamp = ([path.stat().st_mtime_ns if path.is_file() else None for path in inputs], geometry)
    if monitors and stamp != previous:
        result = apply_reference(kanso_paths.script_path("switch_wallpaper.sh"), refresh=True)
        if result.returncode:
            print(result.stderr.strip(), flush=True)
            return previous
        return stamp
    return previous

def run():
    with socket.socket(socket.AF_UNIX) as events:
        events.connect(str(events_socket_path()))
        # Theme and wallpaper switches can already have started the daemon.
        # Use the same namespace and preserve images that are currently showing.
        daemon = None if query() is not None else subprocess.Popen(['awww-daemon', '--no-cache'])
        next_check = 0.0
        quick_until = time.monotonic() + 5
        pending = b''
        reference_stamp = None
        try:
            while True:
                now = time.monotonic()
                if now >= next_check:
                    if daemon is not None and daemon.poll() is not None:
                        raise RuntimeError(f'Wallpaper daemon exited with status {daemon.returncode}.')
                    outputs = query()
                    if outputs is None and daemon is None:
                        daemon = subprocess.Popen(['awww-daemon', '--no-cache'])
                        quick_until = now + 5
                    elif outputs:
                        try:
                            reference_stamp = reconcile_reference(reference_stamp)
                        except (OSError, ValueError, subprocess.SubprocessError) as error:
                            print(error, flush=True)
                        try:
                            fill_empty_outputs(outputs)
                        except subprocess.TimeoutExpired as error:
                            print(error, flush=True)
                    next_check = time.monotonic() + (0.25 if now < quick_until else 10)

                events.settimeout(max(0.01, next_check - time.monotonic()))
                try:
                    chunk = events.recv(4096)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                *lines, pending = (pending + chunk).split(b'\n')
                if any(line.startswith(OUTPUT_EVENTS) for line in lines):
                    now = time.monotonic()
                    next_check = min(next_check, now + 0.15)
                    quick_until = now + 5
        finally:
            if daemon is not None and daemon.poll() is None:
                daemon.terminate()
                daemon.wait(timeout=3)


if __name__ == '__main__':
    run()
