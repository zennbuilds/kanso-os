"""One validated palette for desktop transitions, login and Plymouth assets."""
from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

import kanso_paths

ROOT = kanso_paths.share_root()
HEX = re.compile(r'#[0-9a-fA-F]{6}')


def palette(repo: Path = ROOT, runtime: Path | None = None) -> dict[str, str]:
    preferences = json.loads(kanso_paths.readable_preferences_file(repo=repo).read_text())
    appearance = preferences.get('appearance', {})
    theme, mode = appearance.get('theme', 'dot_mono'), appearance.get('mode', 'dark')
    if mode not in {'light', 'dark'}:
        raise ValueError('Invalid desktop theme')
    filename = 'palette-light.toml' if mode == 'light' else 'palette.toml'
    from theme_engine import theme_directory, normalize_theme_id, STATE
    theme = normalize_theme_id(theme)
    state = runtime.parent if runtime is not None else STATE
    if runtime is not None and runtime.is_file():
        colors = json.loads(runtime.read_text())
    else:
        colors = tomllib.loads((theme_directory(theme, state=state, repo=repo) / filename).read_text())['styling']['palette']
    if not all(HEX.fullmatch(colors[key]) for key in ('bg', 'surface', 'elevated', 'fg', 'fg-muted', 'primary')):
        raise ValueError('Invalid desktop palette')
    background = appearance.get('system_background')
    if background is not None:
        if not isinstance(background, str) or not HEX.fullmatch(background):
            raise ValueError('Invalid login and startup background color')
        colors['bg'] = background
        # Custom background needs readable text even when the desktop is light.
        if luminance(background) < 0.179:
            colors.update(fg='#f3f3f3', **{'fg-muted': '#b5b5b5'})
        else:
            colors.update(fg='#171717', **{'fg-muted': '#555555'})
        colors['surface'] = mix(background, colors['fg'], .055)
        colors['elevated'] = mix(background, colors['fg'], .13)
        if contrast(colors['primary'], background) < 4.5:
            colors['primary'] = colors['fg']
        if contrast(colors['red'], background) < 4.5:
            colors['red'] = colors['fg']
    return colors


def rgb(color: str) -> tuple[float, float, float]:
    return tuple(int(color[index:index+2], 16) / 255 for index in (1, 3, 5))


def mix(first: str, second: str, amount: float) -> str:
    channels = [round((a * (1 - amount) + b * amount) * 255) for a, b in zip(rgb(first), rgb(second))]
    return '#' + ''.join(f'{channel:02x}' for channel in channels)


def luminance(color: str) -> float:
    channels = [value / 12.92 if value <= .04045 else ((value + .055) / 1.055) ** 2.4 for value in rgb(color)]
    return sum(value * weight for value, weight in zip(channels, (.2126, .7152, .0722)))


def contrast(first: str, second: str) -> float:
    bright, dark = sorted((luminance(first), luminance(second)), reverse=True)
    return (bright + .05) / (dark + .05)
