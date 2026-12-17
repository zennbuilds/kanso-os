"""Render manual display previews through the active Kanshi output manager."""
import re

PROFILE = 'kanso-settings'
PROFILE_PATH = 'configs/kanshi/.config/kanshi/kanso-settings.conf'


def kanshi_profile(monitors, rules):
    """Describe the whole connected layout, preserving untouched outputs."""
    states = {}
    for monitor in monitors:
        name = monitor['name']
        if not re.fullmatch(r'[\w.-]+', name):
            raise ValueError('Invalid display connector.')
        states[name] = {
            'enabled': not monitor.get('disabled', False),
            'mode': f"{monitor.get('width', 0)}x{monitor.get('height', 0)}@{monitor.get('refreshRate', 60):g}",
            'position': (monitor.get('x', 0), monitor.get('y', 0)),
            'scale': monitor.get('scale', 1) or 1,
            'transform': monitor.get('transform', 0),
            'preferred': (monitor.get('availableModes') or [''])[0],
        }
    for rule in rules:
        fields = rule.split(',')
        name = fields[0]
        if name not in states:
            raise ValueError('The display is no longer connected.')
        state = states[name]
        state['enabled'] = fields[1] != 'disable'
        if state['enabled']:
            state.update(mode=fields[1], scale=float(fields[3]),
                         transform=int(fields[5]) if len(fields) == 6 else 0)

    def size(state):
        mode = state['preferred'] if state['mode'] == 'preferred' else state['mode']
        match = re.match(r'(\d+)x(\d+)', mode)
        if not match:
            raise ValueError('The display did not report a usable mode.')
        width, height = int(match[1]), int(match[2])
        if state['transform'] % 2:
            width, height = height, width
        return round(width/state['scale']), round(height/state['scale'])

    for rule in rules:
        fields = rule.split(',')
        name, state = fields[0], states[fields[0]]
        if not state['enabled']:
            continue
        position = fields[2]
        explicit = re.fullmatch(r'(-?\d+)x(-?\d+)', position)
        others = [other for key, other in states.items() if key != name and other['enabled']]
        if explicit:
            state['position'] = tuple(map(int, explicit.groups()))
        elif others:
            left = min(other['position'][0] for other in others)
            top = min(other['position'][1] for other in others)
            right = max(other['position'][0] + size(other)[0] for other in others)
            bottom = max(other['position'][1] + size(other)[1] for other in others)
            width, height = size(state)
            state['position'] = {'auto-left': (left-width, top), 'auto-up': (left, top-height),
                                 'auto-down': (left, bottom)}.get(position, (right, top))
        else:
            state['position'] = (0, 0)

    lines = ['# Managed by Settings; Super F12 returns to automatic profiles.', f'profile {PROFILE} {{']
    for name, state in states.items():
        line = f'    output {name} '
        if state['enabled']:
            x, y = state['position']
            rotation = ('normal', '90', '180', '270', 'flipped', 'flipped-90', 'flipped-180', 'flipped-270')[state['transform']]
            line += f"enable mode {state['mode']} position {x},{y} scale {state['scale']:g} transform {rotation}"
        else:
            line += 'disable'
        lines.append(line)
    return '\n'.join([*lines, '}', ''])
