"""Convert the supported legacy theme format to native Hyprland Lua.

Used for installed user-authored themes during the transition to Lua. Invalid
or unknown rules fail explicitly rather than silently changing appearance.
"""
from __future__ import annotations

import json
import re
from pathlib import Path


def lua(value):
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, (float, int)):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return '{ ' + ', '.join(lua(item) for item in value) + ' }'
    if isinstance(value, dict):
        return '{ ' + ', '.join('[' + lua(key) + '] = ' + lua(item) for key, item in value.items()) + ' }'
    raise ValueError('Unsupported theme value')


def scalar(value):
    value = value.strip()
    if value.lower() in {'true', 'false'}:
        return value.lower() == 'true'
    if re.fullmatch(r'-?\d+', value):
        return int(value)
    if re.fullmatch(r'-?(?:\d+\.\d*|\.\d+)', value):
        return float(value)
    return value


def convert(text: str) -> str:
    config, curves, animations, layers = {}, [], [], []
    stack = []
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.split('#', 1)[0].strip()
        if not line:
            continue
        if line == '}':
            if not stack:
                raise ValueError(f'Line {number}: unexpected closing brace')
            stack.pop()
            continue
        if line.endswith('{') and '=' not in line:
            stack.append(line[:-1].strip())
            continue
        if '=' not in line:
            raise ValueError(f'Line {number}: unsupported theme syntax')
        key, value = (part.strip() for part in line.split('=', 1))
        if key == 'layerrule' and not stack:
            rule = {'match': {}}
            for part in value.split(','):
                name, _, val = part.strip().partition(' ')
                if name == 'match:namespace':
                    rule['match']['namespace'] = val.strip()
                elif name in {'blur', 'no_anim', 'dim_around', 'blur_popups', 'xray'}:
                    if val.lower() not in {'on', 'off', 'true', 'false', '1', '0'}:
                        raise ValueError(f'Line {number}: invalid {name} value')
                    rule[name] = val.lower() in {'on', 'true', '1'}
                elif name in {'ignore_alpha', 'animation', 'order', 'above_lock'}:
                    rule[name] = scalar(val)
                else:
                    raise ValueError(f'Line {number}: unsupported layer rule {name}')
            if not rule['match'].get('namespace'):
                raise ValueError(f'Line {number}: missing namespace')
            layers.append(rule)
        elif stack == ['animations'] and key == 'bezier':
            fields = [part.strip() for part in value.split(',')]
            if len(fields) != 5:
                raise ValueError(f'Line {number}: invalid curve')
            curves.append((fields[0], [float(x) for x in fields[1:]]))
        elif stack == ['animations'] and key == 'animation':
            fields = [part.strip() for part in value.split(',')]
            if len(fields) not in (4, 5) or fields[1] not in ('0', '1'):
                raise ValueError(f'Line {number}: invalid animation')
            spec = {'leaf': fields[0], 'enabled': fields[1] == '1', 'speed': float(fields[2]), 'bezier': fields[3]}
            if len(fields) == 5:
                spec['style'] = fields[4]
            animations.append(spec)
        else:
            if not stack and ':' not in key:
                raise ValueError(f'Line {number}: unsupported top-level key {key}')
            parts = stack + key.replace(':', '.').split('.')
            cursor = config
            for part in parts[:-1]:
                cursor = cursor.setdefault(part, {})
            colors = re.findall(r'rgba?\([^)]*\)', value) if key == 'col.active_border' else []
            if len(colors) > 1:
                angle = re.search(r'(-?\d+(?:\.\d+)?)deg', value)
                parsed = {'colors': colors, 'angle': float(angle[1]) if angle else 45.0}
            else:
                parsed = scalar(value)
            cursor[parts[-1]] = parsed
    if stack:
        raise ValueError('Unclosed theme section')
    lines = ['-- Converted from the legacy Hyprland theme.']
    if config:
        lines.append('hl.config(' + lua(config) + ')')
    for name, points in curves:
        lines.append('hl.curve(' + lua(name) + ', ' + lua({'type': 'bezier', 'points': [points[:2], points[2:]]}) + ')')
    for animation in animations:
        lines.append('hl.animation(' + lua(animation) + ')')
    for index, layer in enumerate(layers):
        layer['name'] = f'kanso-theme-{index}'
        lines.append('hl.layer_rule(' + lua(layer) + ')')
    return '\n\n'.join(lines) + '\n'


def convert_file(path: Path) -> str:
    return convert(path.read_text(encoding='utf-8'))
