"""One background-opacity choice for the owned shell and kitty terminal."""
import json
from pathlib import Path

import kanso_paths
from theme_engine import CATPPUCCIN_THEMES

SCROLL_EDGE_CSS = kanso_paths.scroll_edges_css()


def opacity(settings, surface='shell'):
    value = settings.get('bar_transparency', settings.get('transparency', 30)) if surface == 'bar' else settings.get('transparency', 30)
    return 1 - value / 100 if settings.get('translucent', True) else 1.


def shell_opacity(settings, theme):
    return 1. if theme in CATPPUCCIN_THEMES else opacity(settings)


def publish(settings, state):
    from settings_backend import atomic_write
    value = opacity(settings)
    def write_changed(path, text):
        if not path.is_file() or path.read_text() != text:
            atomic_write(path, text)
    write_changed(state / 'kitty-opacity.conf', f'# Managed background only; text stays opaque.\nbackground_opacity {value:.2f}\n')
    path = state / 'gtk-apps-theme.json'
    if path.is_file():
        palette = json.loads(path.read_text())
        value = shell_opacity(settings, palette.get('theme'))
        palette['surface_opacity'] = value
        palette['blur_size'] = settings.get('blur_size', 7)
        write_changed(path, json.dumps(palette) + '\n')
        switcher = state / 'hyprshell.css'
        if switcher.is_file():
            marker = '/* Shared surface effects */'
            original = switcher.read_text().split(marker)[0]
            def rgba(color, alpha):
                channels = [int(color[i:i+2], 16) for i in (1, 3, 5)]
                return 'rgba(' + ','.join(map(str, [*channels, alpha])) + ')'
            background = rgba(palette['surface'], value)
            image = 'none'
            if palette.get('material') == 'sea_glass':
                grain = (kanso_paths.themes_dir() / 'sea_glass/frost.png').as_uri()
                veil = rgba(palette['surface'], min(1.0, value * 0.56))
                veil_bot = rgba(palette['elevated'], min(1.0, value * 0.48))
                image = f'linear-gradient(180deg, {veil}, {veil_bot}), url("{grain}"), linear-gradient(145deg, {background}, {rgba(palette["elevated"], value)})'
                background = 'transparent'
            if palette.get('material') == 'cloud':
                from shell_material import chrome_background
                image = chrome_background(palette)
                background = 'transparent'
            if palette.get('material') in {'y2k', 'y2k_v2', 'y2k_light', 'y2k_air'}:
                from shell_material import chrome_background
                image = chrome_background(palette)
                background = 'transparent'
            elif palette.get('material') in {'dot_mono', 'dot_spectrum'}:
                background = rgba(palette['surface'], max(0.86, value))
                image = 'none'
            write_changed(switcher, original + marker + f'\n.window {{ background-color: {background}; background-image: {image}; }}\n' + backdrop_css({'surface_opacity': value, 'blur_size': settings.get('blur_size', 7)}, '.window'))


def css(palette, surfaces, blur_surfaces=None):
    value = palette.get('surface_opacity', 1.)
    fg = palette.get('fg', '#ffffff')
    light = sum(int(fg[i:i+2], 16) for i in (1, 3, 5)) < 380
    if light and value < 1.:
        # Prevent light-mode translucent surfaces from turning muddy grey over dark wallpapers.
        value = value + (1. - value) * 0.55
    blur_target = surfaces if blur_surfaces is None else blur_surfaces
    blur = backdrop_css(palette, blur_target) if blur_target else ''
    return (f'window {{ background-color: transparent; }}\n'
            f'{surfaces} {{ background-image: none; background-color: alpha({palette["bg"]}, {value:.3f}); }}\n'
            + blur + SCROLL_EDGE_CSS.read_text(encoding='utf-8'))


def backdrop_css(palette, surfaces):
    """GTK 4.24 publishes blur regions; alpha alone now explicitly opts out.

    Keep legacy GTK on compositor rules, and request effects only on the owned
    material backgrounds so foreground widgets and outer margins stay clear.
    """
    import gi
    gi.require_version('Gtk', '4.0')
    from gi.repository import Gtk
    if (Gtk.get_major_version(), Gtk.get_minor_version()) < (4, 24):
        return ''
    size = palette.get('blur_size', 7)
    # GTK extracts a compositor blur region only above its background-blur
    # threshold. The Wayland hint carries no radius: Hyprland owns strength.
    effect = 'blur(20px)' if palette.get('surface_opacity', 1.) < 1 and size > 0 else 'none'
    return f'\n{surfaces} {{ backdrop-filter: {effect}; }}\n'
