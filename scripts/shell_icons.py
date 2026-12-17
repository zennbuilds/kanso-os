"""Theme-owned colored SVGs; existing symbolic icons remain the fallback."""
from pathlib import Path
import re
import gi
gi.require_version('Gio', '2.0')
from gi.repository import Gio

import kanso_paths

ROOT = kanso_paths.share_root()
Y2K_ASSETS = {'y2k', 'y2k_light', 'y2k_air', 'y2k_v2'}


def asset_candidates(palette):
    """Ordered theme IDs that may own icon or launcher artwork."""
    theme_id = palette.get('theme')
    material = palette.get('material')
    candidates = []
    for value in (theme_id, material):
        if isinstance(value, str) and re.fullmatch(r'[a-z][a-z0-9_-]{0,47}', value) and value not in candidates:
            candidates.append(value)
    if Y2K_ASSETS.intersection(candidates) and 'y2k' not in candidates:
        candidates.append('y2k')
    return candidates


def gicon(name, palette):
    theme_id = palette.get('theme')
    material = palette.get('material')
    if re.fullmatch(r'[a-z0-9-]+', name):
        filename = name.removeprefix('kanso-').removesuffix('-symbolic') + '.svg'
        shell_dir = palette.get('icon_shell_dir')
        if isinstance(shell_dir, str) and shell_dir:
            custom_asset = Path(shell_dir) / filename
            if custom_asset.is_file():
                return Gio.FileIcon.new(Gio.File.new_for_path(str(custom_asset)))
        if theme_id or material:
            fg = palette.get('fg', '#ffffff')
            mode = 'light' if isinstance(fg, str) and re.fullmatch(r'#[0-9a-fA-F]{6}', fg) and sum(
                int(fg[i:i + 2], 16) for i in (1, 3, 5)
            ) < 380 else 'dark'
            for tid in asset_candidates(palette):
                asset = kanso_paths.themes_dir() / f'{tid}/icons' / mode / filename
                if asset.is_file():
                    return Gio.FileIcon.new(Gio.File.new_for_path(str(asset)))
    return Gio.ThemedIcon.new(name)
