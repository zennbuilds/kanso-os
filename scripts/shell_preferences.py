"""Shared, validated custom-shell configuration."""
from copy import deepcopy
import json
from pathlib import Path

DEFAULTS = {
    'provider': 'custom', 'style': 'sea_glass', 'contour': True, 'modules': [], 'action_layout': None,
    'launcher_icon': 'theme', 'launcher_custom_icon': '', 'keep_awake_lid': False,
    'battery_layout': 'inside', 'layout': 'pills', 'position': 'top', 'corners': 'rounded',
    'show_on_all_displays': True, 'visible_displays': None, 'display_positions': {},
    'shadow': True, 'margins': {'top': 10, 'right': 12, 'bottom': 14, 'left': 12},
    'font': 'theme', 'night_strength': 60,
    'icon_size': 22, 'launcher_icon_size': 28, 'pill_padding': 7, 'pill_padding_h': 14, 'bar_transparency': 30,
    'blur_size': 7, 'outline_width': 2, 'outline_strength': 55, 'translucent': True, 'transparency': 30,
    'status_led': True, 'fine_tune': False, 'notification_duration': 4500,
}
FINE_TUNE_KEYS = (
    'icon_size', 'launcher_icon_size', 'pill_padding', 'pill_padding_h',
    'outline_width', 'outline_strength', 'margins',
)
LAUNCHER_ICONS = {'theme': 'Theme emblem', 'kanso': 'Kanso logo', 'shooting_star': 'Shiny star', 'orbit': 'Orbit', 'spark': 'Spark', 'search': 'Search'}
BATTERY_LAYOUTS = {'beside': 'Icon with percentage beside', 'icon': 'Icon only', 'inside': 'Number inside icon'}
LAYOUTS = {'pills': 'Separate pills', 'continuous': 'One continuous bar'}
POSITIONS = {'top': 'Top', 'left': 'Left', 'bottom': 'Bottom', 'right': 'Right'}
STYLES = {'sea_glass': 'Sea glass', 'glass': 'Translucent (legacy)', 'solid': 'Solid', 'minimal': 'Minimal'}


BAR_ACTIONS = {
    'launcher': ('Applications', 'kanso-logo-symbolic'),
    'workspaces': ('Workspaces', 'view-grid-symbolic'),
    'context': ('Window, media & companion', 'kanso-media-symbolic'),
    'tray': ('System tray', 'application-x-executable-symbolic'),
    'cpu': ('CPU activity', 'utilities-system-monitor-symbolic'),
    'power': ('Power', 'power-profile-balanced-symbolic'),
    'awake': ('Keep awake', 'kanso-bed-symbolic'),
    'night': ('Night light', 'kanso-moon-symbolic'),
    'bluetooth': ('Bluetooth', 'kanso-bluetooth-symbolic'),
    'network': ('Network', 'kanso-wifi-symbolic'),
    'sound': ('Sound', 'kanso-speaker-symbolic'),
    'notifications': ('Notifications', 'kanso-notification-symbolic'),
    'clock': ('Clock & calendar', 'preferences-system-time-symbolic'),
    'charging_mode': ('Laptop status icon', 'computer-symbolic'),
}


def bar_actions(settings):
    layout = settings['action_layout']
    if layout is not None:
        return deepcopy(layout)
    end = ['power', 'cpu', 'awake', 'night', 'bluetooth', 'network', 'sound', 'notifications', 'tray']
    end.extend(['charging_mode', 'clock'] if settings['position'] in {'left', 'right'}
               else ['clock', 'charging_mode'])
    return [['launcher', 'workspaces', *(f'custom:{i}' for i in range(len(settings['modules'])))],
            ['context'], end]


def validate_action_layout(layout, modules):
    if layout is None:
        return
    if not isinstance(layout, list) or len(layout) != 3 or any(not isinstance(region, list) for region in layout):
        raise ValueError('Choose an action list for each of the three bar positions.')
    available = set(BAR_ACTIONS) | {f'custom:{i}' for i in range(len(modules))}
    for region in layout:
        for action in region:
            if not isinstance(action, str) or action not in available:
                raise ValueError('Each bar action can appear once.')
            available.remove(action)


def valid_connector(value):
    return isinstance(value, str) and 0 < len(value) <= 128 and all(
        c.isascii() and (c.isalnum() or c in '-_.') for c in value)


def validate(value):
    if not isinstance(value, dict):
        raise ValueError('Invalid bar settings.')
    settings = {**deepcopy(DEFAULTS), **value}
    if 'pill_padding_h' not in value and type(settings.get('pill_padding')) is int:
        settings['pill_padding_h'] = min(32, max(4, settings['pill_padding'] * 2))
    if settings['provider'] != 'custom' or settings['style'] not in STYLES or type(settings['contour']) is not bool:
        raise ValueError('Choose an available bar appearance.')
    if settings['launcher_icon'] not in LAUNCHER_ICONS or type(settings['keep_awake_lid']) is not bool:
        raise ValueError('Choose an available launcher icon and lid behavior.')
    custom = settings['launcher_custom_icon']
    if not isinstance(custom, str) or len(custom) > 2048 or '\0' in custom or (custom and (not Path(custom).expanduser().is_absolute() or Path(custom).suffix.lower() not in {'.svg', '.png'})):
        raise ValueError('Choose an absolute SVG or PNG icon path.')
    if settings['battery_layout'] not in BATTERY_LAYOUTS or settings['layout'] not in LAYOUTS or settings['corners'] not in {'rounded', 'square'} or type(settings['shadow']) is not bool:
        raise ValueError('Choose an available battery layout and bar shape.')
    if not isinstance(settings['position'], str) or settings['position'] not in POSITIONS:
        raise ValueError('Choose Top, Left, Bottom, or Right for the bar.')
    visible = settings['visible_displays']
    display_positions = settings['display_positions']
    if (type(settings['show_on_all_displays']) is not bool
            or (visible is not None and (not isinstance(visible, list)
                                         or not all(map(valid_connector, visible))
                                         or len(visible) != len(set(visible))))):
        raise ValueError('Choose valid displays for the bar.')
    if not isinstance(display_positions, dict) or any(
        not valid_connector(name) or not isinstance(position, str) or position not in POSITIONS
        for name, position in display_positions.items()
    ):
        raise ValueError('Choose a valid bar position for each display.')
    margins = settings['margins']
    if not isinstance(margins, dict) or set(margins) != {'top', 'right', 'bottom', 'left'} or any(type(v) is not int or not 0 <= v <= 100 for v in margins.values()):
        raise ValueError('Bar margins must be between 0 and 100 pixels.')
    font = settings['font']
    if not isinstance(font, str) or not font.strip() or len(font) > 160 or any(ord(c) < 32 for c in font):
        raise ValueError('Choose a valid bar font.')
    import gi
    gi.require_version('Pango', '1.0')
    from gi.repository import Pango
    description = Pango.FontDescription.from_string(font)
    if font != 'theme' and (not description.get_family() or not 8 <= description.get_size() / Pango.SCALE <= 20):
        raise ValueError('Choose a bar font between 8 and 20 points.')
    if type(settings['night_strength']) is not int or not 0 <= settings['night_strength'] <= 100:
        raise ValueError('Night light strength must be between 0 and 100.')
    if type(settings['outline_width']) is not int or not 1 <= settings['outline_width'] <= 4 or type(settings['outline_strength']) is not int or not 10 <= settings['outline_strength'] <= 100:
        raise ValueError('Outline width must be 1–4 pixels and contrast 10–100%.')
    if type(settings['translucent']) is not bool or type(settings['transparency']) is not int or not 0 <= settings['transparency'] <= 70:
        raise ValueError('Transparency must be between 0 and 70%.')
    if type(settings['bar_transparency']) is not int or not 0 <= settings['bar_transparency'] <= 70:
        raise ValueError('Bar transparency must be between 0 and 70%.')
    if any(type(settings[key]) is not int or not low <= settings[key] <= high for key, low, high in [('icon_size', 16, 32), ('launcher_icon_size', 20, 40), ('pill_padding', 2, 16), ('pill_padding_h', 4, 32)]):
        raise ValueError('Choose status icons between 16 and 32 pixels, a launcher icon between 20 and 40 pixels, vertical pill padding between 2 and 16 pixels, and horizontal pill padding between 4 and 32 pixels.')
    if type(settings['blur_size']) is not int or not 0 <= settings['blur_size'] <= 20:
        raise ValueError('Background blur must be between 0 and 20.')
    if type(settings['status_led']) is not bool:
        raise ValueError('Status LED setting must be true or false.')
    if 'fine_tune' not in value:
        settings['fine_tune'] = any(settings[key] != DEFAULTS[key] for key in FINE_TUNE_KEYS)
    if type(settings['fine_tune']) is not bool:
        raise ValueError('Fine-tune setting must be true or false.')
    if type(settings['notification_duration']) is not int or not 1000 <= settings['notification_duration'] <= 30000:
        raise ValueError('Choose a notification duration between 1 and 30 seconds.')
    modules = settings['modules']
    if not isinstance(modules, list) or len(modules) > 8:
        raise ValueError('Add up to eight custom bar actions.')
    for module in modules:
        if not isinstance(module, dict) or not isinstance(module.get('label'), str) or not 1 <= len(module['label']) <= 24 or any(ord(c) < 32 for c in module['label']):
            raise ValueError('Use a bar action name of 1–24 characters.')
        argv = module.get('command')
        if not isinstance(argv, list) or not argv or len(argv) > 32 or any(not isinstance(arg, str) or not arg or '\0' in arg or len(arg) > 2048 for arg in argv):
            raise ValueError('Enter a command for the bar action.')
    validate_action_layout(settings['action_layout'], modules)
    return settings


def has_custom_tuning(value):
    settings = validate(value)
    return any(settings[key] != DEFAULTS[key] for key in FINE_TUNE_KEYS)


def effective(value):
    """Return active bar settings: stock proportions in Curated mode, custom sliders in Fine-tune mode."""
    settings = validate(value)
    if settings['fine_tune']:
        return settings
    return {**settings, **{key: deepcopy(DEFAULTS[key]) for key in FINE_TUNE_KEYS}}


def read(repo=None):
    import kanso_paths
    data = json.loads(kanso_paths.readable_preferences_file(repo=repo).read_text())
    return effective(data.get('shell', {}))


def activate_theme(theme, mode):
    """Theme picker and Settings use the same persisted bar treatment."""
    from settings_backend import Preferences, STATE, REPO
    preferences = Preferences(STATE, REPO)
    with preferences.transaction():
        data = preferences.read()
        appearance = data.setdefault('appearance', {})
        previous_style = validate(data.get('shell', {}))['style']
        changed = appearance.get('theme') != theme
        if changed:
            if theme == 'sea_glass':
                data.setdefault('shell', {})['shadow'] = True
            data.setdefault('shell', {})['style'] = 'sea_glass' if theme == 'sea_glass' else 'solid'
        appearance.update(theme=theme, mode=mode)
        preferences.save(data)
        return previous_style != validate(data.get('shell', {}))['style']


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--theme', required=True)
    parser.add_argument('--mode', required=True, choices=('dark', 'light'))
    args = parser.parse_args()
    from theme_engine import theme_directory
    theme_directory(args.theme)
    print('changed' if activate_theme(args.theme, args.mode) else 'same')


def launcher_gicon(settings, palette=None):
    """The bar and Settings navigation share built-in and personal artwork."""
    import gi
    gi.require_version('Gio', '2.0')
    from gi.repository import Gio
    custom = Path(settings['launcher_custom_icon']).expanduser()
    if settings['launcher_custom_icon'] and custom.is_file():
        return Gio.FileIcon.new(Gio.File.new_for_path(str(custom)))
    icon = settings['launcher_icon']
    if icon == 'theme':
        import kanso_paths
        themes_root = kanso_paths.themes_dir()
        theme_name = (palette or {}).get('theme')
        material = (palette or {}).get('material')
        if theme_name in {'dot_mono', 'dot_spectrum'} or material in {'dot_mono', 'dot_spectrum'}:
            shell_dir = (palette or {}).get('icon_shell_dir')
            if isinstance(shell_dir, str) and shell_dir:
                compiled = Path(shell_dir) / 'dot-emblem.svg'
                if compiled.is_file():
                    return Gio.FileIcon.new(Gio.File.new_for_path(str(compiled)))
            for candidate in (theme_name, material, 'dot_mono'):
                if candidate in {'dot_mono', 'dot_spectrum'}:
                    path = themes_root / f'{candidate}/emblem.svg'
                    if path.is_file():
                        return Gio.FileIcon.new(Gio.File.new_for_path(str(path)))
        from shell_icons import asset_candidates
        from shell_material import is_light_palette
        light = is_light_palette({'fg': '#ffffff', **(palette or {})})
        emblems = ('emblem-light.svg', 'emblem.svg') if light else ('emblem.svg',)
        for candidate in asset_candidates(palette or {}):
            directory = themes_root / candidate
            for emblem in emblems:
                path = directory / emblem
                if path.is_file():
                    return Gio.FileIcon.new(Gio.File.new_for_path(str(path)))
        icon = 'kanso'
    themed = 'kanso-logo-symbolic' if icon == 'kanso' else 'kanso-' + icon.replace('_', '-') + '-symbolic'
    return Gio.ThemedIcon.new(themed)
