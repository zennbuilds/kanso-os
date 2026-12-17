"""Typed serialization of the desktop's Hyprland Lua settings."""
from __future__ import annotations

import json
import re


def lua(value):
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        # Lua accepts decimal escapes for control characters; JSON uses \u00xx.
        result = json.dumps(value, ensure_ascii=False)
        return re.sub(r'\\u00([0-9a-f]{2})', lambda m: '\\' + f'{int(m[1], 16):03}', result)
    if isinstance(value, (list, tuple)):
        return '{ ' + ', '.join(lua(item) for item in value) + ' }'
    if isinstance(value, dict):
        return '{ ' + ', '.join('[' + lua(key) + '] = ' + lua(item) for key, item in value.items()) + ' }'
    raise ValueError('Unsupported Hyprland value')


def config_call(options):
    fields = {}
    for key, value in options.items():
        name = key.replace(':', '.').replace('-', '_')
        value = str(value)
        if value in ('true', 'false'):
            value = value == 'true'
        elif key not in {'input:kb_layout', 'input:accel_profile'}:
            value = float(value) if '.' in value else int(value)
        fields[name] = value
    return 'hl.config(' + lua(fields) + ')'


def monitor_call(rule):
    fields = [part.strip() for part in rule.split(',')]
    if len(fields) == 2 and fields[1] == 'disable':
        value = {'output': fields[0], 'disabled': True}
    elif len(fields) in (4, 6) and (len(fields) == 4 or fields[4] == 'transform'):
        value = dict(zip(('output', 'mode', 'position', 'scale'), fields[:4]))
        # Lua monitor updates retain omitted fields, including disabled=true.
        value['disabled'] = False
        if value['scale'] != 'auto':
            value['scale'] = float(value['scale'])
        if len(fields) == 6:
            value['transform'] = int(fields[5])
    else:
        raise ValueError('Unsupported saved display rule')
    return 'hl.monitor(' + lua(value) + ')'


def dispatcher(name, args=None):
    if not re.fullmatch(r'[a-z_]+(?:\.[a-z_]+)*', name):
        raise ValueError('Unsupported Hyprland dispatcher')
    return 'hl.dsp.' + name + '(' + ('' if args is None else lua(args)) + ')'
