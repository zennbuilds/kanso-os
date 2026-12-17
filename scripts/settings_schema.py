"""Ordered, lossless preference migrations; no filesystem or system commands."""
from __future__ import annotations

from copy import deepcopy

CURRENT_SCHEMA = 30
DEFAULT_AMBIENT_STYLE = "desktop-clock"


def migrate(value: dict) -> dict:
    if not isinstance(value, dict):
        raise ValueError("Your saved settings must be an object. They have been left untouched.")
    data = deepcopy(value)
    schema = data.get("schema_version", 0)
    if type(schema) is not int or schema < 0:
        raise ValueError("Your saved settings have an invalid schema version. They have been left untouched.")
    if schema > CURRENT_SCHEMA:
        raise ValueError("These settings were saved by a newer desktop version. Update the desktop before changing them.")
    for key in ("hyprland", "monitors", "idle", "appearance", "charging", "pointer", "shell", "speech", "companion", "wallpaper", "switcher", "clipboard", "core_plugins", "backup", "power", "thermal"):
        if key in data and not isinstance(data[key], dict):
            raise ValueError(f"Your saved {key} settings are invalid. They have been left untouched.")
    if schema == 0:
        # Earlier desktops omitted the direct hibernate timer. Preserve every
        # existing choice and unknown field; only add missing schema defaults.
        if "idle" in data:
            data["idle"].setdefault("hibernate", 0)
        data["schema_version"] = 1
    if schema <= 1:
        from shell_preferences import DEFAULTS
        data.setdefault("shell", deepcopy(DEFAULTS))
        data.setdefault("idle", {}).setdefault("screensaver", 300)
        data["schema_version"] = 2
    if schema <= 2:
        from shell_preferences import DEFAULTS
        shell = data.setdefault('shell', {})
        for key in ('launcher_icon', 'launcher_custom_icon', 'keep_awake_lid'):
            shell.setdefault(key, DEFAULTS[key])
        data['schema_version'] = 3
    if schema <= 3:
        from shell_preferences import DEFAULTS
        shell = data.setdefault('shell', {})
        for key in ('battery_layout', 'layout', 'corners', 'shadow', 'margins', 'font', 'night_strength'):
            shell.setdefault(key, deepcopy(DEFAULTS[key]))
        data['schema_version'] = 4
    if schema <= 4:
        # The new material/launcher choices extend the supported enums.
        # Retain every existing choice; this only establishes version ownership.
        data['schema_version'] = 5
    if schema <= 5:
        shell = data.setdefault('shell', {})
        shell.setdefault('outline_width', 2)
        shell.setdefault('outline_strength', 55)
        shell.setdefault('translucent', shell.get('style', 'sea_glass') in {'sea_glass', 'glass'})
        shell.setdefault('transparency', 30)
        data['schema_version'] = 6
    if schema <= 6:
        shell = data.setdefault('shell', {})
        shell.setdefault('bar_transparency', shell.get('transparency', 30))
        shell.setdefault('icon_size', 22)
        shell.setdefault('launcher_icon_size', 28)
        data['schema_version'] = 7
    if schema <= 7:
        data.setdefault('shell', {}).setdefault('blur_size', 7)
        data['schema_version'] = 8
    if schema <= 8:
        from speech_to_text import DEFAULTS as SPEECH_DEFAULTS
        speech = data.setdefault('speech', {})
        for key, default in SPEECH_DEFAULTS.items():
            speech.setdefault(key, deepcopy(default))
        data['schema_version'] = 9
    if schema <= 9:
        from companion import DEFAULTS as COMPANION
        from live_wallpaper import DEFAULTS as WALLPAPER
        data.setdefault('companion', deepcopy(COMPANION))
        data.setdefault('wallpaper', deepcopy(WALLPAPER))
        data['schema_version'] = 10
    if schema <= 10:
        shell = data.setdefault('shell', {})
        # Follow theme defaults only for the previous stock choices. Retain
        # personal font families, explicit alternate symbols and custom files.
        if shell.get('font') == 'Sans 11':
            shell['font'] = 'theme'
        if shell.get('launcher_icon') == 'shooting_star' and not shell.get('launcher_custom_icon'):
            shell['launcher_icon'] = 'theme'
        data['schema_version'] = 11
    if schema <= 11:
        shell = data.setdefault('shell', {})
        shell.setdefault('status_led', True)
        data['schema_version'] = 12
    if schema <= 12:
        data.setdefault('switcher', {}).setdefault('layout', 'grid')
        data['schema_version'] = 13
    if schema <= 13:
        data.setdefault('shell', {}).setdefault('position', 'top')
        data['schema_version'] = 14
    if schema <= 14:
        data.setdefault('shell', {}).setdefault('action_layout', None)
        data['schema_version'] = 15
    if schema <= 15:
        from render_icon_theme import DEFAULTS as ICON_DEFAULTS
        appearance = data.setdefault('appearance', {})
        icon_style = appearance.get('icon_style')
        if not isinstance(icon_style, dict):
            icon_style = {}
            appearance['icon_style'] = icon_style
        for key, default in ICON_DEFAULTS.items():
            icon_style.setdefault(key, default)
        data['schema_version'] = 16
    if schema <= 16:
        from theme_engine import RETIRED_THEMES, normalize_theme_id
        appearance = data.get('appearance', {})
        theme = appearance.get('theme')
        if isinstance(theme, str) and theme in RETIRED_THEMES:
            appearance['theme'] = normalize_theme_id(theme)
        data['schema_version'] = 17
    if schema <= 17:
        from core_plugins import DEFAULTS as CORE_PLUGINS
        comp = data.setdefault('companion', {})
        comp.setdefault('spoken_replies', False)
        if not comp.get('thinking_orb') or comp.get('thinking_orb') == 'orbits':
            comp['thinking_orb'] = 'ribbon'
        if not comp.get('avatar') or comp.get('avatar') == 'neko':
            comp['avatar'] = 'mochi'
        plugins = data.setdefault('core_plugins', {})
        plugins.setdefault('companion', bool(comp.get('enabled', CORE_PLUGINS['companion'])))
        for key, default in CORE_PLUGINS.items():
            plugins.setdefault(key, default)
        data['schema_version'] = 18
    if schema <= 18:
        # The Backup preview and desktop used different migrations for schemas 15–17.
        from backup_service import DEFAULTS as BACKUP_DEFAULTS
        data.setdefault('shell', {}).setdefault('position', 'top')
        backup = data.setdefault('backup', {})
        backup.setdefault('engine', 'sync' if backup.get('configured') else 'restic')
        legacy = backup['engine'] == 'restic' and backup.get('configured', False)
        backup.setdefault('snapshot_directory', 'restic' if legacy else 'Full backup')
        backup.setdefault('full_scope', 'selected' if legacy else 'home')
        for key, default in BACKUP_DEFAULTS.items():
            backup.setdefault(key, deepcopy(default))
        data['schema_version'] = 19
    if schema <= 19:
        appearance = data.get('appearance')
        if isinstance(appearance, dict) and 'distro_name' in appearance:
            current_name = appearance['distro_name']
            if not isinstance(current_name, str) or current_name.strip().lower() in {'', 'zen', 'zen desktop', 'oria os'}:
                appearance['distro_name'] = 'Kanso OS'
        data['schema_version'] = 20
    if schema <= 20:
        from power_policy import POWER_DEFAULTS, THERMAL_DEFAULTS
        power = data.setdefault('power', {})
        existing_profile = data.get('power_profile')
        if existing_profile in {'power-saver', 'balanced', 'performance'}:
            power.setdefault('ac_profile', existing_profile)
        for key, default in POWER_DEFAULTS.items():
            power.setdefault(key, deepcopy(default))
        thermal = data.setdefault('thermal', {})
        for key, default in THERMAL_DEFAULTS.items():
            thermal.setdefault(key, deepcopy(default))
        data['schema_version'] = 21
    if schema <= 21:
        power = data.setdefault('power', {})
        for legacy_key, list_key in (
            ('reduce_effects_on_battery', 'reduce_effects_profiles'),
            ('lower_refresh_on_battery', 'lower_refresh_profiles'),
        ):
            if list_key not in power:
                legacy_val = power.get(legacy_key, True)
                power[list_key] = ['power-saver'] if legacy_val else []
            power.pop(legacy_key, None)
        data['schema_version'] = 22
    if schema <= 22:
        decorations = data.setdefault('appearance', {}).setdefault('window_decorations', {})
        if not isinstance(decorations, dict):
            raise ValueError('Your saved window decorations are invalid. They have been left untouched.')
        decorations.setdefault('rounded', None)
        decorations.setdefault('radius', None)
        data['schema_version'] = 23
    if schema <= 23:
        decorations = data.setdefault('appearance', {}).setdefault('window_decorations', {})
        if not isinstance(decorations, dict):
            raise ValueError('Your saved window effects are invalid. They have been left untouched.')
        # Schema 23 was also used by the per-display bar branch.
        decorations.setdefault('rounded', None)
        decorations.setdefault('radius', None)
        decorations.setdefault('dim_inactive', False)
        data['schema_version'] = 24
    if schema <= 24:
        shell = data.setdefault('shell', {})
        shell.setdefault('show_on_all_displays', True)
        shell.setdefault('visible_displays', None)
        shell.setdefault('display_positions', {})
        data['schema_version'] = 25
    if schema <= 25:
        data.setdefault('ambient_style', 'clock-dvd')
        data['schema_version'] = 26
    if schema <= 26:
        if 'ambient_style' not in value:
            data['ambient_style'] = DEFAULT_AMBIENT_STYLE
        data['schema_version'] = 27
    if schema <= 27:
        shell = data.get('shell')
        if isinstance(shell, dict) and 'provider' in shell and shell['provider'] != 'custom':
            shell['provider'] = 'custom'
        data['schema_version'] = 28
    if schema <= 28:
        # Reducing blur/shadows showed no measurable wattage gain on the
        # reference laptop, so the preference is retired: effects are only
        # reduced in Ultra Power Saver, which needs no stored choice.
        power = data.get('power')
        if isinstance(power, dict):
            power.pop('reduce_effects_profiles', None)
        data['schema_version'] = 29
    if schema <= 29:
        from clipboard_store import CLIPBOARD_DEFAULTS
        clipboard = data.setdefault('clipboard', {})
        for key, default in CLIPBOARD_DEFAULTS.items():
            clipboard.setdefault(key, deepcopy(default))
        data['schema_version'] = 30
    return data
