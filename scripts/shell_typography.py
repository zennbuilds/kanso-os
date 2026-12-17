"""Theme fonts, registered only inside our GTK processes (no host installation)."""
import ctypes
import ctypes.util
import json
from pathlib import Path
import re

import kanso_paths

ROOT = kanso_paths.share_root()
_registered = set()


def typography(p):
    theme = p.get('theme', '')
    if not re.fullmatch(r'[a-z][a-z0-9_-]{0,47}', theme):
        return {}
    from theme_engine import theme_directory, validate
    try:
        document = validate(json.loads((theme_directory(theme) / 'theme.json').read_text()))
        return document.get('typography', {})
    except (ValueError, OSError, KeyError):
        return {}


def register(p):
    """Fontconfig application fonts remain private to this process."""
    theme = p.get('theme', '')
    if theme in _registered or not typography(p):
        return
    from theme_engine import theme_directory
    library = ctypes.CDLL(ctypes.util.find_library('fontconfig'))
    library.FcConfigGetCurrent.restype = ctypes.c_void_p
    library.FcConfigAppFontAddFile.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    config = library.FcConfigGetCurrent()
    for font in sorted((theme_directory(theme) / 'fonts').rglob('*.ttf')):
        library.FcConfigAppFontAddFile(config, bytes(font))
    import gi
    gi.require_version('PangoCairo', '1.0')
    from gi.repository import PangoCairo
    # Pango's generic changed() leaves Fontconfig's family cache intact when
    # a warm process has already measured text. Notify the Fc map itself.
    fontmap = PangoCairo.FontMap.get_default()
    pango_fc = ctypes.CDLL(ctypes.util.find_library('pangoft2-1.0'))
    pango_fc.pango_fc_font_map_config_changed.argtypes = [ctypes.c_void_p]
    pointer = ctypes.pythonapi.PyCapsule_GetPointer
    pointer.argtypes = [ctypes.py_object, ctypes.c_char_p]
    pointer.restype = ctypes.c_void_p
    pango_fc.pango_fc_font_map_config_changed(pointer(fontmap.__gpointer__, None))
    _registered.add(theme)


def bar_font(p, settings):
    return typography(p).get('bar', 'Sans 11') if settings['font'] == 'theme' else settings['font']


def css(p, *, picker_title=False):
    fonts = typography(p)
    display_name = fonts.get('display', 'Adwaita Sans')
    display = json.dumps(display_name)
    display_weight = (
        '400' if display_name == 'Audiowide'
        else ('900' if display_name == 'Doto'
              else ('600' if display_name in {'Fredoka', 'Fraunces'} else '700'))
    )
    body_name = fonts.get('body', 'Adwaita Sans')
    body = json.dumps(body_name)
    is_dot = display_name == 'Doto' or p.get('theme') in {'dot_mono', 'dot_spectrum'}
    # Label headroom (all custom apps): bundled rounded fonts (Nunito,
    # Fredoka, Manrope, Fraunces, ...) have natural line heights of
    # 1.21-1.37em and glyph ink that reaches within ~1px of the Pango
    # layout top at small sizes. Without extra leading, containers that
    # allocate a label even slightly less than its natural height (grids,
    # overlays, buttons, homogeneous rows) slice glyph tops. A 1.3 factor
    # plus 1px vertical padding keeps ink clear of the allocation edges in
    # every app using this shared stylesheet — add new labels freely.
    label_headroom = 'label { line-height: 1.3; padding-top: 1px; padding-bottom: 1px; }\n'
    if is_dot:
        result = f'''
window {{ font-family: {body}, "Adwaita Sans", sans-serif; }}
.row-name, .row-subtitle, .subtitle, .hint, .disclosure-title, .row-title {{ font-family: {body}, "Adwaita Sans", sans-serif; }}
.page-title, .title, .charge-value, .header-title, .section-title, .notification-title {{ font-family: {display}, "Adwaita Sans", sans-serif; font-weight: {display_weight}; }}
.page-title {{ font-style: normal; letter-spacing: 0.5px; }}
.section-title {{ letter-spacing: 0.9px; }}
{label_headroom}'''
    else:
        result = f'''
window {{ font-family: {body}, "Adwaita Sans", sans-serif; }}
.header-title, .section-title, .row-name, .disclosure-title, .row-title {{ font-family: {body}, "Adwaita Sans", sans-serif; }}
.page-title, .title, .charge-value {{ font-family: {display}, "Adwaita Sans", sans-serif; font-weight: {display_weight}; }}
.page-title {{ font-style: normal; }}
{label_headroom}'''
    if picker_title:
        tracking = '0.5px' if is_dot else ('0.15px' if display_name == 'Fredoka' else '-0.3px')
        title_weight = '900' if is_dot else ('600' if display_name in {'Fredoka', 'Fraunces'} else '700')
        # Doto's 1000-upem dot grid snaps cleanly to integer 2.0px rows at 20px (avoiding 22px gap lines).
        title_size = '20px' if is_dot else ('23px' if display_name == 'Fredoka' else '22px')
        result += f'''
.picker-root .title {{
    font-family: {display}, sans-serif;
    font-size: {title_size};
    font-style: normal;
    font-weight: {title_weight};
    letter-spacing: {tracking};
}}
.menu-root .title {{
    font-family: {display}, sans-serif;
    font-size: {title_size};
    font-style: normal;
    font-weight: {title_weight};
    letter-spacing: {tracking};
}}
'''
    return result
