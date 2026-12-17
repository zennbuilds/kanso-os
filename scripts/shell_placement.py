"""Recall owned utility windows to the workspace and monitor under the pointer."""
import json
import os
import re
import subprocess
import time
from hyprland_lua_config import dispatcher


def hypr(*args):
    result = subprocess.run(['hyprctl', *args], capture_output=True, text=True, timeout=1, check=True)
    return result.stdout


def pointer_monitor(monitors, cursor):
    x, y = cursor['x'], cursor['y']
    for monitor in monitors:
        if monitor.get('disabled'):
            continue
        width, height = monitor['width'], monitor['height']
        if monitor.get('transform', 0) % 2:
            width, height = height, width
        scale = monitor.get('scale', 1) or 1
        if monitor['x'] <= x < monitor['x'] + width / scale and monitor['y'] <= y < monitor['y'] + height / scale:
            return monitor
    return next((item for item in monitors if item.get('focused')), None)


def recall(application_id, *, force=False):
    """Return True only when an existing window was brought from elsewhere.

    Exact app identity and process ownership avoid affecting unrelated windows.
    On other compositors, normal Gtk present remains the fallback.
    """
    if not os.environ.get('HYPRLAND_INSTANCE_SIGNATURE'):
        return False
    try:
        clients = json.loads(hypr('clients', '-j'))
        client = next((item for item in clients if item.get('pid') == os.getpid()
                       and item.get('mapped') and (item.get('class') == application_id or force)), None)
        if not client or not re.fullmatch(r'0x[0-9a-fA-F]+', client.get('address', '')):
            return False
        cursor = json.loads(hypr('cursorpos', '-j'))
        monitor = pointer_monitor(json.loads(hypr('monitors', '-j')), cursor)
        if not monitor:
            return False
        workspace = monitor['activeWorkspace']['id']
        elsewhere = client.get('monitor') != monitor['id'] or client.get('workspace', {}).get('id') != workspace
        if not elsewhere and not force:
            return False
        address = 'address:' + client['address']
        selector = {'window': address}
        hypr('dispatch', dispatcher('window.move', {**selector, 'workspace': str(workspace), 'follow': False}))
        if client.get('floating'):
            width, height = client['size']
            mw, mh = monitor['width'], monitor['height']
            if monitor.get('transform', 0) % 2:
                mw, mh = mh, mw
            scale = monitor.get('scale', 1) or 1
            reserved = monitor.get('reserved', [0, 0, 0, 0])
            width = min(width, max(200, round(mw / scale - reserved[0] - reserved[2] - 24)))
            height = min(height, max(200, round(mh / scale - reserved[1] - reserved[3] - 24)))
            if [width, height] != client['size']:
                hypr('dispatch', dispatcher('window.resize', {**selector, 'x': width, 'y': height}))
            x = round(max(monitor['x'] + reserved[0] + 12, min(cursor['x'] - width / 2, monitor['x'] + mw / scale - reserved[2] - width - 12)))
            y = round(max(monitor['y'] + reserved[1] + 12, min(cursor['y'] - height / 2, monitor['y'] + mh / scale - reserved[3] - height - 12)))
            hypr('dispatch', dispatcher('window.move', {**selector, 'x': x, 'y': y}))
        hypr('dispatch', dispatcher('focus', selector))
        return elsewhere
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, StopIteration):
        return False


def focus_owned_window(application_id):
    """Raise an existing utility without moving it to another monitor."""
    try:
        for client in json.loads(hypr('clients', '-j')):
            address = client.get('address', '')
            if (client.get('pid') == os.getpid() and client.get('class') == application_id
                    and client.get('mapped') and re.fullmatch(r'0x[0-9a-fA-F]+', address)):
                hypr('dispatch', dispatcher('focus', {'window': 'address:' + address}))
                hypr('dispatch', dispatcher('window.alter_zorder', {'mode': 'top'}))
                break
    except (OSError, subprocess.SubprocessError, ValueError):
        return


def wait_for_mapped_window(application_id, timeout=10):
    """Wait for a launched practice window before starting its return timer."""
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            if any(client.get('class') == application_id and client.get('mapped')
                   for client in json.loads(hypr('clients', '-j'))):
                return
            time.sleep(.15)
    except (OSError, subprocess.SubprocessError, ValueError):
        return
