#!/usr/bin/env python3
"""Obsidian-style Core Plugins: shipped OS features toggled cleanly on or off."""
from __future__ import annotations

from dataclasses import dataclass
import subprocess


@dataclass(frozen=True)
class CorePluginSpec:
    id: str
    name: str
    page: str
    icon: str
    summary: str
    default: bool


CATALOG: tuple[CorePluginSpec, ...] = (
    CorePluginSpec(
        id='companion',
        name='Personal Companion',
        page='companion',
        icon='face-smile-symbolic',
        summary='Integrated desktop assistant with persistent memory and OS tools.',
        default=False,
    ),
    CorePluginSpec(
        id='speech',
        name='Voice & Speech',
        page='speech',
        icon='microphone-sensitivity-high-symbolic',
        summary='Dictation and spoken voice output across the desktop.',
        default=True,
    ),
)

HIDDEN_PREVIEW_PAGES: frozenset[str] = frozenset({'agent_access'})

DEFAULTS: dict[str, bool] = {spec.id: spec.default for spec in CATALOG}
BY_ID: dict[str, CorePluginSpec] = {spec.id: spec for spec in CATALOG}
PAGE_TO_PLUGIN: dict[str, str] = {spec.page: spec.id for spec in CATALOG}


def validate(value: object) -> dict[str, bool]:
    if not isinstance(value, dict):
        raise ValueError('Invalid core plugin settings.')
    result = dict(DEFAULTS)
    for key, item in value.items():
        if key not in BY_ID:
            continue
        if type(item) is not bool:
            raise ValueError(f'Core plugin {key} must be true or false.')
        result[key] = item
    return result


def read(preferences: dict | None = None) -> dict[str, bool]:
    if preferences is None:
        from settings_backend import Preferences
        preferences = Preferences().read()
    raw = preferences.get('core_plugins')
    if isinstance(raw, dict):
        result = validate(raw)
    else:
        result = dict(DEFAULTS)
        comp = preferences.get('companion')
        if isinstance(comp, dict) and type(comp.get('enabled')) is bool:
            result['companion'] = comp['enabled']
    return result


def hidden_pages(preferences: dict | None = None) -> set[str]:
    """Return Settings page IDs belonging to disabled core plugins or deferred preview features."""
    state = read(preferences)
    return {spec.page for spec in CATALOG if not state.get(spec.id, spec.default)} | set(HIDDEN_PREVIEW_PAGES)


def _status_detail(spec: CorePluginSpec, enabled: bool) -> str:
    if not enabled:
        return 'Off · zero background overhead'
    if spec.id == 'companion':
        try:
            import openclaw_runtime
            st = openclaw_runtime.status(probe_gateway=False)
            if not st['installed']:
                return 'Enabled · install OpenClaw in Companion settings'
            if st['running']:
                return f"Ready · OpenClaw {st['version']} Gateway running"
            return f"Enabled · OpenClaw {st['version']} installed (Gateway stopped)"
        except Exception:
            return 'Enabled · configure in Companion settings'
    if spec.id == 'speech':
        try:
            from speech_to_text import daemon_status
            daemon = daemon_status()
            if daemon.get('running'):
                return 'Active · Speech service warm'
            return 'Enabled · Speech ready on demand'
        except Exception:
            return 'Enabled'
    return 'Enabled'


def list_plugins(preferences: dict | None = None) -> list[dict]:
    state = read(preferences)
    items = []
    for spec in CATALOG:
        enabled = state[spec.id]
        items.append({
            'id': spec.id,
            'name': spec.name,
            'page': spec.page,
            'icon': spec.icon,
            'summary': spec.summary,
            'enabled': enabled,
            'status': _status_detail(spec, enabled),
        })
    return items


def apply_side_effects(plugin_id: str, enabled: bool) -> None:
    """Apply clean runtime teardown or shell refresh when a Core Plugin toggles."""
    if plugin_id not in BY_ID:
        raise ValueError(f'Unknown core plugin: {plugin_id}')
    if plugin_id == 'companion':
        if not enabled:
            try:
                import openclaw_runtime
                openclaw_runtime.stop_gateway(ignore_missing=True)
            except Exception:
                pass
        from shell_preferences import read as read_shell
        if read_shell().get('provider') == 'custom':
            subprocess.run(
                ['gapplication', 'action', 'org.kanso_os.Shell', 'refresh-companion'],
                capture_output=True,
                timeout=8,
            )
    elif plugin_id == 'speech':
        if not enabled:
            subprocess.run(
                ['systemctl', '--user', 'stop', 'kanso-speech.service'],
                capture_output=True,
                timeout=10,
            )
