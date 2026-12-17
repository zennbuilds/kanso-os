"""Edit tracked shortcut chords while preserving commands and compound actions."""
from __future__ import annotations

import hashlib
import json
import re
import tomllib
from pathlib import Path

import kanso_paths

MODIFIERS = ('SUPER', 'CTRL', 'ALT', 'SHIFT', 'MOD5')
SHORTCUT_HEADING = re.compile(r'\s*-- Shortcuts:\s*(.*?)\s*')


def chord(modifiers, key):
    mods = modifiers.upper().replace('CONTROL', 'CTRL').split()
    return (' '.join(mod for mod in MODIFIERS if mod in mods), key.casefold())


def _legacy_bindings(repo: Path):
    variables, groups = {}, {}
    submap = 'reset'
    lines = (kanso_paths.hypr_dir(repo=repo) / 'hyprland.conf').read_text().splitlines()
    for index, raw in enumerate(lines):
        line = raw.split('#', 1)[0].strip()
        if line.startswith('$') and '=' in line:
            name, value = line.split('=', 1)
            variables[name.strip()] = value.strip()
        if line.startswith('submap ='):
            submap = line.split('=', 1)[1].strip()
        match = re.match(r'(bind[a-z]*)\s*=\s*([^,]*),\s*([^,]*),(.*)', line)
        if not match:
            continue
        kind, modifiers, key, tail = match.groups()
        for variable, value in variables.items():
            modifiers = modifiers.replace(variable, value)
        group = groups.setdefault((submap, *chord(modifiers.strip(), key.strip())), [])
        group.append({'index': index, 'kind': kind, 'tail': tail, 'modifiers': modifiers.strip(), 'key': key.strip(), 'submap': submap})
    result = {}
    for group in groups.values():
        # Identity follows the actions, never a line number or the editable chord.
        # Preserve existing default-action IDs through the runtime path migration.
        # This spelling is used only for identity, never as an executable path.
        actions = '\n'.join(f"{b['submap']}:{b['kind']}:{b['tail']}" for b in group)
        actions = actions.replace('/.local/share/kanso/source/', '/dotfiles/')
        identity = hashlib.sha256(actions.encode()).hexdigest()[:16]
        base = identity
        duplicate = 0
        while identity in result:
            duplicate += 1
            identity = f'{base}-{duplicate}'
        result[identity] = group
    return lines, result


def bindings(repo: Path, *, include_unmanaged=False):
    path = kanso_paths.hypr_dir(repo=repo) / 'hyprland.lua'
    if not path.is_file():
        return _legacy_bindings(repo)
    lines = path.read_text(encoding='utf-8').splitlines()
    grouped = {}
    category = ""
    for index, raw in enumerate(lines):
        if heading := SHORTCUT_HEADING.fullmatch(raw):
            category = heading[1]
            continue
        match = re.fullmatch(r'\s*hl\.bind\(("(?:[^"\\]|\\.)*"),\s*(hl\.dsp\..*?|kanso_focus_workspace\(\d+\)|kanso_welcome_shortcut\(hl\.dsp\..*?, "\w+"\))(?:,\s*(\{.*\}))?\s*\)\s*(?:--\s*(.*))?', raw)
        if not match:
            continue
        keys, action, options, label = match.groups()
        options = options or ""
        practice = re.fullmatch(r'kanso_welcome_shortcut\((hl\.dsp\..*), "\w+"\)', action)
        if practice:
            action = practice[1]
        parts = [part.strip() for part in json.loads(keys).split('+')]
        key, modifiers = parts[-1], ' '.join(parts[:-1]).upper()
        identity = re.search(r'\["description"\]\s*=\s*"(?:kanso|zen):([0-9a-f]+(?:-\d+)?)"', options)
        if not identity and not include_unmanaged:
            continue
        kind = 'bind' + ''.join(letter for flag, letter in (('release', 'r'), ('repeating', 'e'), ('locked', 'l')) if f'["{flag}"] = true' in options)
        binding_id = identity[1] if identity else f'unmanaged-{index}'
        grouped.setdefault(binding_id, []).append({
            'index': index, 'kind': kind, 'tail': action, 'modifiers': modifiers, 'key': key,
            'submap': 'reset', 'category': category, 'label': (label or '').strip(),
        })
    return lines, grouped


def switcher(repo):
    path = kanso_paths.hypr_dir(repo=repo) / 'hyprshell.toml'
    value = tomllib.loads(path.read_text()).get('windows', {}).get('switch', {})
    return value.get('modifier', 'alt').upper(), value.get('key', 'Tab')


def switcher_chords(modifier, key):
    keys = {chord(modifier, key), chord(modifier, 'grave')}
    if modifier.upper() != 'SHIFT':
        keys.add(chord(f'{modifier} SHIFT', key))
    return keys


def replace_chords(repo, changes):
    lines, groups = bindings(repo)
    for identity, (modifiers, key) in changes.items():
        if identity not in groups:
            continue  # Removed actions stay removed when restoring defaults.
        for binding in groups[identity]:
            raw = lines[binding['index']]
            # Preserve dispatcher arguments, inline comments, and indentation.
            if raw.lstrip().startswith('hl.bind('):
                lines[binding['index']] = re.sub(r'^(\s*hl\.bind\()"(?:[^"\\]|\\.)*"', lambda match: match[1] + json.dumps(' + '.join([*modifiers.split(), key])), raw)
            else:
                lines[binding['index']] = re.sub(r'^(\s*bind[a-z]*\s*=\s*)[^,]*,\s*[^,]*,', lambda match: f'{match[1]}{modifiers}, {key},', raw)
    return '\n'.join(lines) + '\n'


def validate_chord(repo, identity, modifiers, key):
    if any(mod not in MODIFIERS for mod in modifiers.split()) or not re.fullmatch(r'(?:[A-Za-z0-9_]+|code:\d+)', key):
        raise ValueError('Use a keyboard key with Super, Ctrl, Alt, or Shift.')
    if key.startswith(('Super_', 'Control_', 'Alt_', 'Shift_', 'Meta_')):
        raise ValueError('Add a key to the modifier, such as Super + S.')
    _, groups = bindings(repo)
    if identity != 'hyprshell-switch' and identity not in groups:
        raise ValueError('This shortcut changed. Refresh and try again.')
    wanted = {chord(modifiers, key)}
    if identity == 'hyprshell-switch':
        if modifiers.lower() not in {'super', 'ctrl', 'alt', 'shift'}:
            raise ValueError('Window switching needs one modifier and a key.')
        if key.casefold() == 'escape':
            raise ValueError('Escape is used to dismiss the window switcher.')
        wanted = switcher_chords(modifiers, key)
    for other, group in groups.items():
        if other != identity and group[0]['submap'] == 'reset' and chord(group[0]['modifiers'], group[0]['key']) in wanted:
            raise ValueError('That shortcut is already used. Choose another combination.')
    if identity != 'hyprshell-switch' and wanted & switcher_chords(*switcher(repo)):
        raise ValueError('That shortcut is used for switching windows.')
    # Entering a submap and escaping it must keep the same chord. Editing the
    # normal entry alone could lock a user in the VM passthrough submap.
    if identity in groups and any(b['tail'].strip().startswith('submap,') for b in groups[identity]):
        raise ValueError('This shortcut controls a keyboard passthrough mode and must be edited with its exit shortcut.')
