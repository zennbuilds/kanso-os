#!/usr/bin/env python3
"""Kanso OS stdio MCP server: safe, verified Arch/Hyprland OS controls for OpenClaw."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import subprocess
import sys

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

SETTINGS_PAGES = (
    'about',
    'updates',
    'applications',
    'backup',
    'network',
    'bluetooth',
    'appearance',
    'shell',
    'notifications',
    'displays',
    'sound',
    'input',
    'power',
    'companion',
    'speech',
    'plugins',
    'agent_access',
)


def _tool(name: str, description: str, properties: dict | None = None, required: tuple[str, ...] = ()) -> dict:
    return {
        'name': name,
        'description': description,
        'inputSchema': {
            'type': 'object',
            'properties': properties or {},
            'required': list(required),
            'additionalProperties': False,
        },
    }


TOOLS: list[dict] = [
    _tool(
        'find_applications',
        'Find installed desktop applications by display name or desktop ID.',
        {'query': {'type': 'string', 'description': 'App name or keyword, e.g. Spotify or Firefox'}},
        ('query',),
    ),
    _tool(
        'open_application',
        'Launch an installed desktop application using a desktop ID returned by find_applications.',
        {'desktop_id': {'type': 'string', 'description': 'Exact .desktop ID such as firefox.desktop'}},
        ('desktop_id',),
    ),
    _tool(
        'open_settings',
        'Open a specific Kanso OS Settings page. Valid pages: ' + ', '.join(SETTINGS_PAGES) + '.',
        {'page': {'type': 'string', 'enum': list(SETTINGS_PAGES)}},
        ('page',),
    ),
    _tool(
        'read_desktop_controls',
        'Read current default audio output volume/mute, microphone mute, screen brightness, Do Not Disturb, theme/mode, animations, and power profile.',
    ),
    _tool(
        'set_output_volume',
        'Set the default audio output volume to an integer percentage from 0 to 100 and verify the change.',
        {'percent': {'type': 'integer', 'minimum': 0, 'maximum': 100}},
        ('percent',),
    ),
    _tool(
        'set_output_mute',
        'Mute or unmute the default audio output and verify the change.',
        {'muted': {'type': 'boolean'}},
        ('muted',),
    ),
    _tool(
        'set_input_mute',
        'Mute or unmute the default microphone (audio input) and verify the change.',
        {'muted': {'type': 'boolean'}},
        ('muted',),
    ),
    _tool(
        'set_brightness',
        'Set supported display brightness to an integer percentage from 5 to 100 and verify the change.',
        {'percent': {'type': 'integer', 'minimum': 5, 'maximum': 100}},
        ('percent',),
    ),
    _tool(
        'set_do_not_disturb',
        'Turn Do Not Disturb on or off and verify the change.',
        {'enabled': {'type': 'boolean'}},
        ('enabled',),
    ),
    _tool(
        'set_theme_mode',
        'Switch the active Kanso OS appearance between light and dark mode.',
        {'mode': {'type': 'string', 'enum': ['light', 'dark']}},
        ('mode',),
    ),
    _tool(
        'set_animations',
        'Enable or disable Kanso OS (Hyprland and GTK) animations and verify the change.',
        {'enabled': {'type': 'boolean'}},
        ('enabled',),
    ),
    _tool(
        'list_plugins',
        'List enabled local desktop plugin actions.',
    ),
    _tool(
        'run_plugin_action',
        'Launch an enabled, integrity-verified local desktop plugin action.',
        {
            'plugin_id': {'type': 'string'},
            'action_id': {'type': 'string'},
        },
        ('plugin_id', 'action_id'),
    ),
    _tool(
        'desktop_state',
        'Read the active Hyprland window class, title, and workspace. Available only when Share active window is enabled in Companion settings.',
    ),
]

TOOL_BY_NAME: dict[str, dict] = {item['name']: item for item in TOOLS}


def _validate_args(name: str, arguments: object) -> dict:
    spec = TOOL_BY_NAME.get(name)
    if spec is None:
        raise ValueError(f'Unknown tool: {name}')
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise ValueError('Tool arguments must be a JSON object.')
    schema = spec['inputSchema']
    props = schema['properties']
    required = set(schema['required'])
    if not required <= set(arguments) or not set(arguments) <= set(props):
        raise ValueError(f'Invalid arguments for {name}.')
    for key, value in arguments.items():
        field = props[key]
        ftype = field['type']
        if ftype == 'string':
            if not isinstance(value, str) or not value or len(value) > 4000 or '\0' in value:
                raise ValueError(f'Invalid string argument: {key}')
        elif ftype == 'integer':
            if type(value) is not int:
                raise ValueError(f'Invalid integer argument: {key}')
            if 'minimum' in field and value < field['minimum']:
                raise ValueError(f'{key} must be at least {field["minimum"]}.')
            if 'maximum' in field and value > field['maximum']:
                raise ValueError(f'{key} must be at most {field["maximum"]}.')
        elif ftype == 'boolean':
            if type(value) is not bool:
                raise ValueError(f'Invalid boolean argument: {key}')
        if 'enum' in field and value not in field['enum']:
            choices = ', '.join(str(item) for item in field['enum'])
            raise ValueError(f'Invalid choice for {key}. Valid choices: {choices}.')
    return arguments


_DESKTOP_ENV_KEYS = (
    'WAYLAND_DISPLAY',
    'HYPRLAND_INSTANCE_SIGNATURE',
    'DISPLAY',
    'XDG_CURRENT_DESKTOP',
    'XDG_SESSION_TYPE',
    'XDG_SESSION_DESKTOP',
    'XDG_CONFIG_HOME',
    'XDG_DATA_HOME',
    'XDG_STATE_HOME',
    'XDG_CACHE_HOME',
    'XDG_DATA_DIRS',
    'PULSE_SERVER',
    'PIPEWIRE_RUNTIME_DIR',
    'QT_QPA_PLATFORM',
    'GDK_BACKEND',
)


def _is_socket(path: Path) -> bool:
    try:
        return stat.S_ISSOCK(path.stat().st_mode)
    except OSError:
        return False


def _hypr_socket_live(runtime_dir: Path, signature: str) -> bool:
    if not signature or '/' in signature or '\0' in signature:
        return False
    return _is_socket(runtime_dir / 'hypr' / signature / '.socket.sock')


def _wayland_socket_live(runtime_dir: Path, display: str) -> bool:
    if not display or '/' in display or '\0' in display:
        return False
    return _is_socket(runtime_dir / display)


def _parse_systemd_env(output: str) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for line in output.splitlines():
        if '=' not in line:
            continue
        key, value = line.split('=', 1)
        if key in _DESKTOP_ENV_KEYS and value and '\0' not in value:
            parsed[key] = value
    return parsed


def hydrate_desktop_env(env: dict[str, str] | None = None) -> dict[str, str]:
    """Restore user desktop session variables stripped by stdio MCP hosts (e.g. MCP SDK default env)."""
    target = os.environ if env is None else env
    if target.get('KANSO_DESKTOP_MCP_NO_ENV_HYDRATE') == '1':
        return dict(target)

    uid = os.getuid()
    runtime_str = target.get('XDG_RUNTIME_DIR', '').strip()
    runtime_dir = Path(runtime_str) if runtime_str else None
    if runtime_dir is None or not runtime_dir.is_dir():
        candidate = Path(f'/run/user/{uid}')
        try:
            st = candidate.lstat()
            if stat.S_ISDIR(st.st_mode) and st.st_uid == uid:
                runtime_dir = candidate
                target['XDG_RUNTIME_DIR'] = str(candidate)
        except OSError:
            runtime_dir = None

    if runtime_dir is not None and not target.get('DBUS_SESSION_BUS_ADDRESS'):
        bus = runtime_dir / 'bus'
        if _is_socket(bus):
            target['DBUS_SESSION_BUS_ADDRESS'] = f'unix:path={bus}'

    hypr_stale = runtime_dir is not None and not _hypr_socket_live(
        runtime_dir,
        target.get('HYPRLAND_INSTANCE_SIGNATURE', ''),
    )
    wayland_stale = runtime_dir is not None and not _wayland_socket_live(
        runtime_dir,
        target.get('WAYLAND_DISPLAY', ''),
    )
    needs_systemd = (
        hypr_stale
        or wayland_stale
        or not target.get('XDG_CURRENT_DESKTOP')
        or not target.get('DISPLAY')
    )

    if needs_systemd and target.get('DBUS_SESSION_BUS_ADDRESS') and target.get('XDG_RUNTIME_DIR'):
        try:
            res = subprocess.run(
                ['systemctl', '--user', 'show-environment'],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
                env=dict(target),
            )
            if res.returncode == 0 and res.stdout:
                imported = _parse_systemd_env(res.stdout)
                for key, value in imported.items():
                    if key == 'HYPRLAND_INSTANCE_SIGNATURE':
                        if hypr_stale and runtime_dir is not None and _hypr_socket_live(runtime_dir, value):
                            target[key] = value
                            hypr_stale = False
                    elif key == 'WAYLAND_DISPLAY':
                        if wayland_stale and runtime_dir is not None and _wayland_socket_live(runtime_dir, value):
                            target[key] = value
                            wayland_stale = False
                    elif not target.get(key):
                        target[key] = value
        except (OSError, subprocess.SubprocessError):
            pass

    if runtime_dir is not None:
        if hypr_stale:
            hypr_root = runtime_dir / 'hypr'
            if hypr_root.is_dir():
                candidates: list[tuple[float, str]] = []
                try:
                    for entry in hypr_root.iterdir():
                        sock = entry / '.socket.sock'
                        if _is_socket(sock):
                            try:
                                candidates.append((sock.stat().st_mtime, entry.name))
                            except OSError:
                                pass
                except OSError:
                    pass
                if candidates:
                    candidates.sort(reverse=True)
                    target['HYPRLAND_INSTANCE_SIGNATURE'] = candidates[0][1]

        if wayland_stale:
            wayland_candidates: list[tuple[int, float, str]] = []
            try:
                for entry in runtime_dir.iterdir():
                    name = entry.name
                    if not name.startswith('wayland-') or name.endswith('.lock'):
                        continue
                    if _is_socket(entry):
                        try:
                            prefer = 1 if name == 'wayland-1' else 0
                            wayland_candidates.append((prefer, entry.stat().st_mtime, name))
                        except OSError:
                            pass
            except OSError:
                pass
            if wayland_candidates:
                wayland_candidates.sort(reverse=True)
                target['WAYLAND_DISPLAY'] = wayland_candidates[0][2]

    return dict(target)


def _backend():
    from settings_backend import Backend
    return Backend()


def _companion_preferences() -> dict:
    from companion import settings as read_companion_settings
    return read_companion_settings()


def call_tool(name: str, arguments: object = None, backend=None, preferences: dict | None = None) -> dict:
    args = _validate_args(name, arguments)
    if backend is None:
        hydrate_desktop_env()

    if name == 'find_applications':
        from companion import application_actions
        raw_apps = application_actions(args['query'])
        filtered = [app for app in raw_apps if app.get('id') != 'org.kanso_os.DesktopMenu.desktop']
        result: dict = {'applications': filtered}
        q_low = args['query'].casefold()
        if len(filtered) < len(raw_apps) or any(
            word in q_low for word in ('setting', 'display', 'monitor', 'sound', 'audio', 'wifi', 'bluetooth', 'appearance', 'theme', 'notification', 'power', 'speech', 'voice')
        ):
            result['hint'] = 'To open a Kanso OS Settings page, call open_settings(page=...) directly.'
        return result

    if name == 'open_application':
        from companion import execute_action
        label = execute_action({'kind': 'open_app', 'id': args['desktop_id']})
        return {'opened': label or args['desktop_id'], 'desktop_id': args['desktop_id']}

    if name == 'open_settings':
        from desktop_launch import launch
        launch([sys.executable, str(SCRIPT_DIR / 'settings_app.py'), '--page', args['page']])
        return {'opened_settings': args['page']}

    if name == 'list_plugins':
        from desktop_plugins import Registry
        return {'actions': Registry().actions()}

    if name == 'run_plugin_action':
        from desktop_plugins import Registry
        Registry().launch(args['plugin_id'], args['action_id'])
        return {'launched': True, 'plugin_id': args['plugin_id'], 'action_id': args['action_id']}

    if name == 'desktop_state':
        result = subprocess.run(
            ['hyprctl', '-j', 'activewindow'],
            capture_output=True,
            text=True,
            check=True,
            timeout=3,
        )
        active = json.loads(result.stdout or '{}')
        return {key: active.get(key) for key in ('class', 'title', 'workspace')}

    backend = backend or _backend()

    if name == 'read_desktop_controls':
        sound = backend.sound()
        output = next((item for item in sound.get('outputs', []) if item.get('default')), None)
        mic = next((item for item in sound.get('inputs', []) if item.get('default')), None)
        brightness = backend.displays().get('brightness')
        dnd = backend.notifications().get('dnd')
        appearance = backend.appearance()
        power_profile = None
        try:
            power_profile = backend.power().get('profile')
        except Exception:
            pass
        return {
            'output': None if output is None else {
                'name': output['name'],
                'volume': output['volume'],
                'muted': output['mute'],
            },
            'input': None if mic is None else {
                'name': mic['name'],
                'volume': mic['volume'],
                'muted': mic['mute'],
            },
            'brightness': brightness,
            'do_not_disturb': dnd,
            'theme': appearance.get('theme'),
            'mode': appearance.get('mode'),
            'animations': appearance.get('animations'),
            'power_profile': power_profile,
        }

    if name == 'set_input_mute':
        sound = backend.sound()
        mic = next((item for item in sound.get('inputs', []) if item.get('default')), None)
        if mic is None:
            raise ValueError('There is no available default microphone.')
        target = mic['id']
        backend.audio_change('source', 'mute', target, args['muted'])
        current = next((item for item in backend.sound().get('inputs', []) if item['id'] == target), None)
        if current is None or current['mute'] != args['muted']:
            raise ValueError('The microphone changed, but the requested mute state could not be verified.')
        return {'input': current['name'], 'volume': current['volume'], 'muted': current['mute']}

    if name in {'set_output_volume', 'set_output_mute'}:
        sound = backend.sound()
        output = next((item for item in sound.get('outputs', []) if item.get('default')), None)
        if output is None:
            raise ValueError('There is no available default audio output.')
        target = output['id']
        if name == 'set_output_volume':
            backend.audio_change('sink', 'volume', target, args['percent'])
            field, expected = 'volume', args['percent']
        else:
            backend.audio_change('sink', 'mute', target, args['muted'])
            field, expected = 'mute', args['muted']
        current = next((item for item in backend.sound().get('outputs', []) if item['id'] == target), None)
        if current is None or current[field] != expected:
            raise ValueError('The audio output changed, but the requested value could not be verified.')
        return {'output': current['name'], 'volume': current['volume'], 'muted': current['mute']}

    if name == 'set_brightness':
        before = backend.displays().get('brightness')
        if before is None:
            raise ValueError('Screen brightness is unavailable on this desktop.')
        backend.brightness_change(args['percent'])
        after = backend.displays().get('brightness')
        if after is None or after != args['percent']:
            raise ValueError('Brightness could not be verified. Check Displays in Settings.')
        return {'brightness': after, 'previous': before}

    if name == 'set_do_not_disturb':
        before = backend.notifications().get('dnd')
        if type(before) is not bool:
            raise ValueError('Do Not Disturb state is unavailable on this desktop.')
        backend.dnd_change(args['enabled'])
        after = backend.notifications().get('dnd')
        if after is not args['enabled']:
            raise ValueError('Do Not Disturb could not be verified. Check Notifications in Settings.')
        return {'do_not_disturb': after, 'previous': before}

    if name == 'set_theme_mode':
        appearance = backend.appearance()
        theme = appearance.get('theme', 'sea_glass')
        backend.theme_change(theme, args['mode'])
        return {'theme': theme, 'mode': args['mode']}

    if name == 'set_animations':
        before = backend.appearance().get('animations')
        backend.animations(args['enabled'])
        after = backend.appearance().get('animations')
        if after is not args['enabled']:
            raise ValueError('Animations state could not be verified.')
        return {'animations': after, 'previous': before}

    raise ValueError(f'Unsupported tool: {name}')


def handle_message(message: dict, backend=None, preferences: dict | None = None) -> dict | None:
    if not isinstance(message, dict):
        return {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32600, 'message': 'Invalid request.'}}
    msg_id = message.get('id')
    method = message.get('method', '')
    params = message.get('params') or {}

    # Notifications have no id and expect no reply.
    if msg_id is None and method.startswith('notifications/'):
        return None

    if method == 'initialize':
        client_version = params.get('protocolVersion') if isinstance(params, dict) else None
        protocol = client_version if isinstance(client_version, str) and client_version else '2024-11-05'
        return {
            'jsonrpc': '2.0',
            'id': msg_id,
            'result': {
                'protocolVersion': protocol,
                'capabilities': {'tools': {'listChanged': False}},
                'serverInfo': {'name': 'kanso-os', 'version': '1.0.0'},
            },
        }

    if method == 'ping':
        return {'jsonrpc': '2.0', 'id': msg_id, 'result': {}}

    if method == 'tools/list':
        return {'jsonrpc': '2.0', 'id': msg_id, 'result': {'tools': TOOLS}}

    if method == 'tools/call':
        if not isinstance(params, dict) or not isinstance(params.get('name'), str):
            return {'jsonrpc': '2.0', 'id': msg_id, 'error': {'code': -32602, 'message': 'Missing tool name.'}}
        try:
            outcome = call_tool(params['name'], params.get('arguments'), backend=backend, preferences=preferences)
            return {
                'jsonrpc': '2.0',
                'id': msg_id,
                'result': {
                    'content': [{'type': 'text', 'text': json.dumps(outcome, ensure_ascii=False)}],
                    'isError': False,
                },
            }
        except Exception as error:
            detail = ' '.join(str(error).split())[:300] or 'Desktop tool failed.'
            return {
                'jsonrpc': '2.0',
                'id': msg_id,
                'result': {
                    'content': [{'type': 'text', 'text': json.dumps({'error': detail}, ensure_ascii=False)}],
                    'isError': True,
                },
            }

    return {
        'jsonrpc': '2.0',
        'id': msg_id,
        'error': {'code': -32601, 'message': f'Method not found: {method}'},
    }


def _read_framed_message(stream) -> tuple[dict | None, bool]:
    """Read either a newline-delimited JSON-RPC message or Content-Length framed message."""
    line = stream.readline()
    if not line:
        return None, False
    stripped = line.strip()
    if not stripped:
        return {}, False
    if stripped.lower().startswith(b'content-length:'):
        length = int(stripped.split(b':', 1)[1].strip())
        while True:
            header = stream.readline()
            if not header or header in (b'\r\n', b'\n'):
                break
        body = stream.read(length)
        return json.loads(body.decode('utf-8')), True
    return json.loads(stripped.decode('utf-8')), False


def _write_message(stream, payload: dict, framed: bool) -> None:
    encoded = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    if framed:
        stream.write(f'Content-Length: {len(encoded)}\r\n\r\n'.encode('ascii') + encoded)
    else:
        stream.write(encoded + b'\n')
    stream.flush()


def serve_stdio() -> int:
    hydrate_desktop_env()
    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer
    while True:
        try:
            message, framed = _read_framed_message(stdin)
        except (ValueError, OSError):
            _write_message(stdout, {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32700, 'message': 'Parse error.'}}, False)
            continue
        if message is None:
            return 0
        if not message:
            continue
        response = handle_message(message)
        if response is not None:
            _write_message(stdout, response, framed)


if __name__ == '__main__':
    raise SystemExit(serve_stdio())
