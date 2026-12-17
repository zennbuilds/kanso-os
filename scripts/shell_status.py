"""Hardware state shared by the bar and its direct controls."""
from pathlib import Path
from settings_backend import nm_fields


def batteries(root=Path('/sys/class/power_supply')):
    result = []
    for path in root.glob('*'):
        try:
            if (path / 'type').read_text().strip() != 'Battery':
                continue
            if (path / 'scope').exists() and (path / 'scope').read_text().strip() == 'Device':
                continue
            if (path / 'present').exists() and (path / 'present').read_text().strip() == '0':
                continue
            capacity = int((path / 'capacity').read_text())
            if not 0 <= capacity <= 100:
                continue
            result.append({'name': path.name, 'capacity': capacity,
                           'status': (path / 'status').read_text().strip()})
        except (OSError, ValueError):
            continue
    return result


def battery_icon(items):
    if not items:
        return 'kanso-battery-0-symbolic'
    capacity = min(item['capacity'] for item in items)
    level = min(4, (capacity + 12) // 25)
    charging = any(item['status'] == 'Charging' for item in items)
    return f'kanso-charge-{level}-symbolic' if charging else f'kanso-battery-{level}-symbolic'


def battery_state(items):
    if not items:
        return {'capacity': 0, 'fraction': 0.0, 'charging': False, 'tone': 'normal'}
    capacity = min(item['capacity'] for item in items)
    return {'capacity': capacity, 'fraction': capacity / 100,
            'charging': any(item['status'] == 'Charging' for item in items),
            'tone': 'critical' if capacity < 10 else 'low' if capacity < 20 else 'normal'}


def workspace_ids(workspaces, selected):
    # Occupied workspaces on every output remain reachable. Empty historical
    # workspaces and special (negative) workspaces do not create ghost buttons.
    return sorted({item['id'] for item in workspaces if item['id'] > 0 and item.get('windows', 0) > 0} | ({selected} if selected > 0 else set()))


def network_state(raw):
    devices = [dict(zip(('device', 'type', 'state', 'connection'), nm_fields(line)))
               for line in raw.splitlines() if len(nm_fields(line)) == 4]
    connected = [d for d in devices if d['state'] == 'connected' and d['type'] in {'ethernet', 'wifi'}]
    device = next((d for d in connected if d['type'] == 'ethernet'), next(iter(connected), None))
    if not device:
        return 'kanso-offline-symbolic', 'Not connected'
    return ('kanso-ethernet-symbolic' if device['type'] == 'ethernet' else 'kanso-wifi-symbolic'), device['connection']


def device_description(device, enabled):
    connection = device.get('connection', '').strip()
    state = device.get('state', '')
    if state == 'connected':
        return (connection if connection not in {'', '--'} else 'Connected') + ' · Connected'
    if device.get('type') == 'wifi':
        if not enabled:
            return 'Wi-Fi is off'
        return {'unavailable': 'Wi-Fi is unavailable', 'unmanaged': 'Wi-Fi adapter is not controlled by NetworkManager',
                'disconnected': 'Wi-Fi is not connected', 'connecting': 'Connecting to Wi-Fi…'}.get(state, 'Wi-Fi · ' + state)
    # Disconnected/unmanaged virtual Ethernet adapters are not useful noise in
    # a Wi-Fi chooser. A disconnected real LAN can stay available via profiles.
    return None


def center_content(active, monitor, media):
    """Playing media wins; paused media yields to a real window on this output."""
    if media.get('playing'):
        return 'media', ' · '.join(v for v in (media.get('artist'), media.get('title')) if v) or 'Now playing'
    workspace = monitor.get('activeWorkspace', {}).get('id')
    if active.get('monitor') == monitor.get('id') and active.get('workspace', {}).get('id') == workspace and active.get('title'):
        return 'title', active['title']
    return '', ''
