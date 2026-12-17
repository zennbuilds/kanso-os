#!/usr/bin/env python3
"""Personal companion preferences, speech input bridge, and verified desktop app helpers.

Conversation, memory, persona, and multi-turn tool execution live in the local
headless OpenClaw Gateway (`scripts/openclaw_runtime.py` + `scripts/kanso_desktop_mcp.py`).
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path

DEFAULTS = {
    'enabled': False,
    'name': 'Mochi',
    'personality': 'playful',
    'hover': False,
    'memory': True,
    'context': False,
    'show_usage': False,
    'adaptive': True,
    'spoken_replies': False,
    'thinking_orb': 'ribbon',
    'avatar': 'mochi',
}
PERSONALITIES = {'playful': 'Playful', 'calm': 'Calm', 'concise': 'Concise'}
THINKING_ORBS = {'ribbon': 'Ribbon', 'braid': 'Braid', 'wave': 'Wave', 'ring': 'Ring'}
AVATARS = {'mochi': 'Mochi', 'mug': 'Mug', 'bot': 'Bot'}
STATE = Path.home() / '.local/state/kanso/companion'


def validate(value):
    if not isinstance(value, dict):
        raise ValueError('Invalid companion settings.')
    settings = {**DEFAULTS, **value}
    if settings.get('thinking_orb') == 'orbits':
        settings['thinking_orb'] = 'ribbon'
    if settings.get('avatar') == 'neko':
        settings['avatar'] = 'mug'
    name = settings['name']
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 32 or any(ord(c) < 32 for c in name):
        raise ValueError('Choose a companion name of 1–32 characters.')
    if settings['personality'] not in PERSONALITIES:
        raise ValueError('Choose Playful, Calm or Concise.')
    if settings['thinking_orb'] not in THINKING_ORBS:
        raise ValueError('Choose Ribbon, Braid, Wave or Ring.')
    if settings['avatar'] not in AVATARS:
        raise ValueError('Choose Mochi, Mug or Bot.')
    if any(type(settings[key]) is not bool for key in DEFAULTS if key not in {'name', 'personality', 'thinking_orb', 'avatar'}):
        raise ValueError('Choose valid companion switches.')
    return settings


def settings():
    from settings_backend import Preferences
    return validate(Preferences().read().get('companion', {}))


def usage_snapshot(value, now=None):
    """Normalize published snapshots. Unknown/stale values never imply zero use."""
    if not isinstance(value, dict) or type(value.get('protocol')) is not int or value.get('protocol') != 1 or not isinstance(value.get('providers'), list):
        raise ValueError('Usage requires a protocol 1 object with a providers array.')
    now = now or datetime.now(timezone.utc)
    entries = []
    if len(value['providers']) > 20:
        raise ValueError('Show up to 20 usage providers.')
    for item in value['providers']:
        if not isinstance(item, dict) or not isinstance(item.get('name'), str) or not 1 <= len(item['name']) <= 60:
            raise ValueError('Provide a usage provider name.')
        try:
            updated = datetime.fromisoformat(item['updated_at'].replace('Z', '+00:00'))
            if updated.tzinfo is None:
                raise ValueError('Usage times need a timezone.')
        except (KeyError, AttributeError) as error:
            raise ValueError('Provide updated_at as an ISO timestamp with timezone.') from error
        windows = []
        for window in item.get('windows', [])[:8]:
            used = window.get('used_percent')
            if used is not None and (type(used) not in (int, float) or not 0 <= used <= 100):
                raise ValueError('Usage percentages must be 0–100 or null.')
            reset = window.get('resets_at')
            if reset is not None:
                date = datetime.fromisoformat(reset.replace('Z', '+00:00'))
                if date.tzinfo is None:
                    raise ValueError('Reset times need a timezone.')
                reset = date.astimezone().strftime('%a %H:%M')
            label = window.get('label', 'Usage')
            if not isinstance(label, str) or not 1 <= len(label) <= 60:
                raise ValueError('Use a short usage window label.')
            windows.append({'label': label, 'used_percent': used, 'reset': reset})
        entries.append({
            'name': item['name'],
            'windows': windows,
            'stale': abs((now - updated).total_seconds()) > 600,
            'updated_at': updated.astimezone().strftime('%a %H:%M'),
        })
    return entries


def read_usage(state=STATE):
    try:
        value = json.loads((state / 'usage.json').read_text(encoding='utf-8'))
    except FileNotFoundError:
        return []
    return usage_snapshot(value)


def transcribe(stop_event=None, cancel_event=None):
    return native_transcribe(stop_event, cancel_event)


def native_transcribe(stop_event=None, cancel_event=None):
    """Use the existing warm speech daemon without touching clipboard/focus."""
    import subprocess
    import time
    import uuid
    from speech_to_text import send_daemon_command

    identity = uuid.uuid4().hex
    subprocess.run(['systemctl', '--user', 'start', 'kanso-speech.service'], check=True, capture_output=True, timeout=8)
    started = None
    for _ in range(20):
        started = send_daemon_command({'action': 'companion-start', 'request_id': identity})
        if started is not None:
            break
        time.sleep(0.1)
    if not started or not started.get('ok'):
        raise ValueError((started or {}).get('error', 'The Speech service did not start. Check Settings → Speech.'))
    deadline = time.monotonic() + 20
    stopped = False
    try:
        while time.monotonic() < deadline + 60:
            if cancel_event and cancel_event.is_set():
                raise ValueError('Recording cancelled.')
            if not stopped and (time.monotonic() >= deadline or (stop_event and stop_event.is_set())):
                send_daemon_command({'action': 'companion-stop', 'request_id': identity})
                stopped = True
            value = send_daemon_command({'action': 'status'}) or {}
            if value.get('request_id') != identity:
                raise ValueError('The recording was cancelled or the Speech service restarted.')
            if value.get('state') == 'done':
                return value.get('last_text', '')
            if value.get('state') == 'error':
                raise ValueError(value.get('last_error') or 'Speech recognition failed.')
            if value.get('state') == 'idle':
                raise ValueError('No speech detected.')
            time.sleep(0.2)
        raise ValueError('Speech recognition timed out.')
    finally:
        send_daemon_command({'action': 'companion-cancel', 'request_id': identity})


def application_actions(query):
    import gi
    gi.require_version('Gio', '2.0')
    from gi.repository import Gio

    query = query.casefold().strip()
    candidates = []
    for app in Gio.AppInfo.get_all():
        if app.should_show() and app.get_id():
            name = app.get_display_name() or app.get_name() or ''
            if query in {name.casefold(), app.get_id().casefold().removesuffix('.desktop')} or (
                len(query) >= 3 and query in name.casefold()
            ):
                candidates.append({'kind': 'open_app', 'id': app.get_id(), 'label': name})
    return candidates[:8]


def execute_action(action):
    """Only desktop IDs and enabled plugin IDs cross the tool boundary."""
    if action.get('kind') == 'open_app':
        import gi
        gi.require_version('Gio', '2.0')
        from gi.repository import Gio

        identity = action.get('id')
        if not isinstance(identity, str) or '/' in identity or '\0' in identity:
            raise ValueError('Choose an installed application.')
        app = Gio.DesktopAppInfo.new(identity)
        if app is None or not app.should_show():
            raise ValueError('This application is no longer available.')
        from desktop_launch import desktop_file
        desktop_file(app.get_filename())
        return app.get_display_name() or app.get_name() or identity
    if action.get('kind') == 'plugin':
        from desktop_plugins import Registry
        Registry().launch(action.get('plugin'), action.get('id'))
        return action.get('label') or action.get('id')
    raise ValueError('This action is not supported.')
