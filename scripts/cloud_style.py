"""Cloudscape's gradients and controls for owned GTK surfaces and pickers."""

from shell_material import is_light_palette, mix_hex, relative_luminance


def _rgb(color):
    cleaned = str(color).lstrip('#')
    if len(cleaned) != 6:
        return (128, 128, 128)
    try:
        return tuple(int(cleaned[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        return (128, 128, 128)


def _luminance(color):
    return relative_luminance(str(color))


def _contrast_ratio(a, b):
    la, lb = sorted((_luminance(a), _luminance(b)))
    return (lb + 0.05) / (la + 0.05)


def _contrast_ink(bg, preferred):
    if _contrast_ratio(bg, preferred) >= 4.5:
        return preferred
    return '#ffffff' if _contrast_ratio(bg, '#ffffff') >= _contrast_ratio(bg, '#0b1224') else '#0b1224'


def _ensure_contrast(fg, bg, fallback, minimum=4.6):
    if _contrast_ratio(fg, bg) >= minimum:
        return fg
    for step in range(1, 11):
        candidate = mix_hex(fg, fallback, step / 10.0)
        if _contrast_ratio(candidate, bg) >= minimum:
            return candidate
    return fallback


def chrome_background(p, compact=False):
    """Atmospheric cloud glass, shared by GTK chrome and the ordinary-CSS switcher."""
    value = float(p.get('surface_opacity', 1.))
    light = is_light_palette(p)
    bg, surface = p['bg'], p['surface']

    def rgba(color, alpha):
        r, g, b = _rgb(color)
        return f'rgba({r}, {g}, {b}, {max(0., min(1., alpha)):.3f})'

    if light:
        if compact:
            return (
                f"linear-gradient(180deg, {rgba('#ffffff', .56 * value)}, "
                f"{rgba('#e7f0ff', .34 * value)} 46%, {rgba('#d6e5ff', .28 * value)} 100%), "
                f"linear-gradient(125deg, {rgba('#ffffff', .20 * value)}, {rgba(bg, .26 * value)})"
            )
        return (
            f"linear-gradient(180deg, {rgba('#ffffff', .38 * value)}, transparent 64px), "
            f"linear-gradient(135deg, {rgba(surface, .80 * value + .12)}, {rgba(bg, .72 * value + .12)})"
        )
    if compact:
        return (
            f"linear-gradient(180deg, {rgba('#1d2c4f', .46 * value)}, "
            f"{rgba('#131e38', .42 * value)} 42%, {rgba('#0b1224', .52 * value)} 100%), "
            f"linear-gradient(125deg, {rgba('#1d2c4f', .22 * value)}, {rgba('#040816', .30 * value)})"
        )
    return (
        f"linear-gradient(180deg, {rgba('#cfe0ff', .10 * value)}, transparent 68px), "
        f"linear-gradient(135deg, {rgba(surface, .80 * value + .12)}, {rgba(bg, .78 * value + .10)})"
    )


def shell_css(p, selector, compact=False):
    light = is_light_palette(p)
    rim = 'alpha(#ffffff, .72)' if light else 'alpha(#9cc0ff, .24)'
    shadow = 'alpha(#ffffff, .82)' if light else 'alpha(#cfe0ff, .30)'
    return f'''
{selector} {{
    background-color: alpha({p['surface']}, {'0.78' if light else '0.70'});
    background-image: {chrome_background(p, compact)};
    border: 1px solid {rim};
    border-radius: 22px;
    box-shadow: inset 0 1px 2px {shadow};
    color: {p['fg']};
}}
'''


def settings_css(p):
    light = is_light_palette(p)
    opacity = float(p.get('surface_opacity', 1.0))
    window_opacity = (0.52 if light else 0.60) + (0.48 if light else 0.40) * opacity
    control_fill = mix_hex(p['surface'], p['elevated'], 0.64)
    control_hover = mix_hex(control_fill, p['primary'], 0.12)
    control_lip = 'alpha(#ffffff, .65)' if light else 'alpha(#cfddfa, .16)'
    control_border = f"alpha({p['primary']}, {'.23' if light else '.30'})"
    on_primary = _contrast_ink(p['primary'], p['bg'])
    section_ink = _ensure_contrast(mix_hex(p['fg-muted'], p['fg'], 0.46), p['bg'], p['fg'], 5.6)
    muted_nav_ink = _ensure_contrast(p['fg-muted'], p['bg'], p['fg'], 4.7)

    if light:
        window_grad = (
            "linear-gradient(180deg, alpha(#ffffff, .58) 0%, alpha(#ffffff, .16) 22px, "
            "alpha(#ffffff, 0) 76px), linear-gradient(140deg, alpha(#eaf3ff, .47), alpha(#f4f8ff, .06))"
        )
        window_border = "alpha(#2252d6, .18)"
        window_shadow = "inset 0 1px 1px alpha(#ffffff, .96), 0 22px 60px alpha(#163b96, .15)"
        sidebar_layers = "linear-gradient(180deg, alpha(#ffffff, .32), alpha(#d6e5ff, .16))"
        nav_selected = (
            "linear-gradient(120deg, alpha(#ffffff, .74), alpha(#d6e5ff, .48))"
        )
        nav_shadow = (
            "inset 2px 0 0 alpha(#2252d6, .70), inset 0 1px 0 alpha(#ffffff, .92), "
            "0 2px 8px alpha(#163b96, .08)"
        )
        card_bg = "alpha(#e7f0ff, .82)"
        card_grad = "linear-gradient(180deg, alpha(#ffffff, .42), alpha(#ffffff, .06))"
        card_border = "alpha(#2252d6, .14)"
        card_shadow = "inset 0 1px 0 alpha(#ffffff, .78), 0 8px 22px alpha(#163b96, .06)"
        switch_off_bg = "alpha(#0d1f47, .20)"
        switch_off_border = "alpha(#0d1f47, .38)"
        switch_track = p['primary']
        switch_track_grad = f"linear-gradient(180deg, {p['primary']}, {mix_hex(p['primary'], p['fg'], 0.12)})"
        switch_track_border = _ensure_contrast(mix_hex(p['primary'], p['fg'], 0.18), '#ffffff', p['fg'], 4.5)
        switch_thumb_ring = _ensure_contrast(p['primary'], '#ffffff', p['fg'], 4.5)
        trough_bg = "alpha(#0d1f47, .18)"
        trough_shadow = "inset 0 0 0 1px alpha(#0d1f47, .22), inset 0 1px 2px alpha(#163b96, .12)"
        slider_ring = _ensure_contrast(p['primary'], '#ffffff', p['fg'], 4.5)
        slider_shadow = "0 1px 4px alpha(#163b96, .26)"
        search_bg = "alpha(#ffffff, .58)"
        search_border = "alpha(#2252d6, .22)"
        entry_bg = "alpha(#ffffff, .64)"
        text_shadow = "none"
    else:
        window_grad = (
            "linear-gradient(180deg, alpha(#cfe0ff, .10) 0%, alpha(#cfe0ff, .02) 26px, "
            "transparent 78px), linear-gradient(140deg, alpha(#162340, .42), alpha(#0b1224, .06))"
        )
        window_border = "alpha(#7aa8ff, .26)"
        window_shadow = "inset 0 1px 1px alpha(#cfe0ff, .26), 0 24px 64px alpha(#040816, .56)"
        sidebar_layers = "linear-gradient(180deg, alpha(#1d2c4f, .38), alpha(#0b1224, .24))"
        nav_selected = "linear-gradient(120deg, alpha(#2b4680, .58), alpha(#1d2c4f, .38))"
        nav_shadow = (
            "inset 2px 0 0 alpha(#7aa8ff, .78), inset 0 1px 0 alpha(#cfe0ff, .18), "
            "0 2px 10px alpha(#040816, .24)"
        )
        card_bg = "alpha(#131e38, .74)"
        card_grad = "linear-gradient(180deg, alpha(#cfe0ff, .09), alpha(#cfe0ff, 0))"
        card_border = "alpha(#7aa8ff, .20)"
        card_shadow = "inset 0 1px 0 alpha(#cfe0ff, .16), 0 8px 24px alpha(#040816, .28)"
        switch_off_bg = "alpha(#ffffff, .16)"
        switch_off_border = "alpha(#7aa8ff, .36)"
        switch_track = _ensure_contrast(p['primary'], '#f2f7ff', p['bg'], 3.2)
        switch_track_grad = f"linear-gradient(180deg, {switch_track}, {mix_hex(switch_track, '#2f5fb8', 0.28)})"
        switch_track_border = "alpha(#cfe0ff, .44)"
        switch_thumb_ring = "alpha(#0b1224, .42)"
        trough_bg = "alpha(#ffffff, .18)"
        trough_shadow = "inset 0 1px 1px alpha(#040816, .24)"
        slider_ring = "alpha(#0b1224, .40)"
        slider_shadow = "0 1px 4px alpha(#040816, .44), 0 0 0 1px alpha(#cfe0ff, .14)"
        search_bg = "alpha(#0b1224, .46)"
        search_border = "alpha(#7aa8ff, .24)"
        entry_bg = "alpha(#0b1224, .44)"
        text_shadow = "0 1px 2px alpha(#040816, .38)"

    return f'''
window, window.csd, window.csd:backdrop {{
    background-color: alpha({p['bg']}, {window_opacity:.3f});
    background-image: {window_grad};
    border-radius: 22px;
    border: 1px solid {window_border};
    box-shadow: {window_shadow};
}}
.settings-titlebar, .settings-titlebar:backdrop {{
    background: transparent;
    background-image: none;
    border: none;
    box-shadow: none;
    padding: 0;
    margin: 0;
    border-radius: 22px 22px 0 0;
}}
headerbar, headerbar:backdrop, headerbar.titlebar, headerbar.titlebar:backdrop {{
    background: transparent;
    background-image: none;
    border: none;
    border-bottom: none;
    border-radius: 0 22px 0 0;
    box-shadow: none;
    color: {p['fg']};
    margin: 0;
    min-height: 42px;
    padding: 6px 14px;
}}
headerbar label {{ color: {p['fg']}; text-shadow: {text_shadow}; }}
headerbar button:not(.toggle) {{
    background-color: alpha({p['surface']}, {'0.76' if light else '0.52'});
    background-image: {chrome_background({**p, 'surface_opacity': 1.}, True)};
    border: 1px solid alpha({p['primary']}, .24);
    border-radius: 999px;
    box-shadow: inset 0 1px 0 alpha(#fff, {'0.72' if light else '0.18'});
    color: {p['fg']};
    margin: 0 3px;
    min-height: 32px;
    padding: 0 14px;
}}
.settings-content {{ background: transparent; border: none; border-top: none; box-shadow: none; border-radius: 0 0 22px 22px; margin: 0; }}
.sidebar-pane {{
    background-color: transparent;
    background-image: {sidebar_layers};
    border-color: alpha({p['primary']}, {'0.16' if light else '0.22'});
    border-width: 0 1px 0 0;
    border-style: solid;
    box-shadow: none;
}}
.sidebar-header, .sidebar-header:backdrop {{ border-radius: 22px 0 0 0; padding: 6px 14px; min-height: 42px; }}
.sidebar {{ border-radius: 0 0 0 22px; padding: 18px 14px; }}
.settings-main {{ background: transparent; border-radius: 0 0 22px 0; }}
.navigation row {{ border-radius: 999px; border: 1px solid transparent; margin: 2px 0; }}
.navigation row:hover:not(:selected) {{ background: {'alpha(#2252d6, .07)' if light else 'alpha(#9cc0ff, .09)'}; }}
.navigation row:selected {{
    background-image: {nav_selected};
    border: 1px solid alpha({p['primary']}, {'0.34' if light else '0.42'});
    box-shadow: {nav_shadow};
}}
.nav-row {{ padding: 7px 12px; }}
.nav-row image {{ color: {muted_nav_ink}; -gtk-icon-shadow: none; }}
.navigation row:selected .nav-row image {{ color: {p['fg']}; -gtk-icon-shadow: none; }}
.page {{ padding: 8px 32px 28px; }}
.page-title {{
    font-size: 30px;
    font-style: normal;
    font-weight: 600;
    letter-spacing: -0.4px;
    color: {p['fg']};
    text-shadow: {text_shadow};
    margin-bottom: 4px;
}}
.section-title {{ font-size: 15px; font-weight: 700; letter-spacing: .05px; color: {section_ink}; text-shadow: {text_shadow}; margin: 12px 0 2px 6px; }}
.card {{
    background-color: {card_bg};
    background-image: {card_grad};
    border-radius: 18px;
    border: 1px solid {card_border};
    box-shadow: {card_shadow};
}}
.settings-content scrolledwindow .card label {{ text-shadow: none; }}
.settings-content scrolledwindow .card button, .settings-content scrolledwindow .shortcut {{ transition: none; }}
.setting-row {{ padding: 9px 18px; }}
.settings-content separator {{ background-color: alpha({p['primary']}, .14); }}
.search-shell {{
    border-radius: 999px;
    background-color: {search_bg};
    background-image: none;
    border: 1px solid {search_border};
    box-shadow: inset 0 1px 3px alpha(#163b96, .10);
}}
.search-shell entry {{ color: {p['fg']}; }}
.card entry {{ border-radius: 12px; background-image: none; background-color: {entry_bg}; border: 1px solid alpha({p['primary']}, .20); color: {p['fg']}; }}
.card switch {{
    min-width: 40px;
    min-height: 20px;
    padding: 2px;
    border: none;
    border-radius: 999px;
    background-color: {switch_off_bg};
    background-image: linear-gradient(alpha(#0b1224, {'0.06' if light else '0.16'}), alpha(#0b1224, 0));
    box-shadow: inset 0 0 0 1px {switch_off_border}, inset 0 1px 2px alpha(#040816, {'0.10' if light else '0.24'});
    transition: background-color 180ms ease, background-image 180ms ease, box-shadow 180ms ease;
}}
.card switch:checked {{
    background-color: {switch_track};
    background-image: {switch_track_grad};
    border: none;
    box-shadow: inset 0 0 0 1px {switch_track_border};
}}
.card switch > image {{ color: transparent; opacity: 0; min-width: 0; min-height: 0; }}
.card switch > slider, .card switch slider {{
    min-width: 20px;
    min-height: 20px;
    margin: 0;
    padding: 0;
    border-radius: 999px;
    border: none;
    background-color: #ffffff;
    background-image: linear-gradient(#ffffff, #f2f7ff);
    box-shadow: 0 1px 3px alpha(#040816, .26), 0 0 0 1px {switch_thumb_ring};
    transition: all 180ms cubic-bezier(0.25, 0.46, 0.45, 0.94);
}}
.card scale trough, .card scale > trough {{
    min-height: 6px;
    padding: 0;
    border-radius: 999px;
    background-color: {trough_bg};
    background-image: none;
    border: none;
    box-shadow: {trough_shadow};
}}
.card scale highlight, .card scale > trough > highlight {{
    min-height: 6px;
    min-width: 0;
    margin: 0;
    border-radius: 999px;
    background-color: {p['primary']};
    background-image: none;
    border: none;
}}
.card scale slider, .card scale > trough > slider, .card scale slider:backdrop, .card scale > trough > slider:backdrop {{
    min-width: 18px;
    min-height: 18px;
    margin: -6px 0;
    padding: 0;
    border-radius: 999px;
    border: 1px solid {slider_ring};
    background-color: #ffffff;
    background-image: linear-gradient(#ffffff, #f2f7ff);
    box-shadow: {slider_shadow};
}}
.segmented {{ border-radius: 999px; }}
.segmented button {{ border-radius: 999px; }}
.card button:not(.flat):not(.disclosure-toggle):not(.animation-choice):not(.shortcut):not(.avatar-button):not(.avatar-action-btn):not(.suggested-action):not(.destructive-action),
.card dropdown > button,
.card fontbutton > button {{
    background-color: {control_fill};
    background-image: linear-gradient(180deg, alpha(#ffffff, {'0.33' if light else '0.08'}), transparent);
    border: 1px solid {control_border};
    border-radius: 12px;
    padding: 5px 10px;
    box-shadow: inset 0 1px 0 {control_lip};
    color: {p['fg']};
}}
.card button:not(.flat):not(.disclosure-toggle):not(.animation-choice):not(.shortcut):not(.avatar-button):not(.avatar-action-btn):not(.suggested-action):not(.destructive-action):hover,
.card dropdown > button:checked,
.card fontbutton > button:hover {{
    background-color: {control_hover};
    border-color: alpha({p['primary']}, .48);
}}
.card dropdown > button arrow {{ color: {p['fg-muted']}; }}
.card button.suggested-action {{ background-color: {p['primary']}; background-image: linear-gradient(alpha(#fff, .24), alpha(#fff, 0)); color: {on_primary}; }}
.card button.suggested-action label {{ color: {on_primary}; text-shadow: none; }}
'''


def menu_css(p):
    light = is_light_palette(p)
    if light:
        gradient = "linear-gradient(145deg, alpha(#eaf3ff, .94), alpha(#f4f8ff, .86))"
        border = "alpha(#2252d6, .20)"
        shadow = "inset 0 1px 0 alpha(#ffffff, .82), 0 18px 48px alpha(#163b96, .16)"
        selected = "linear-gradient(120deg, alpha(#ffffff, .72), alpha(#d6e5ff, .56))"
        selected_border = "alpha(#2252d6, .28)"
    else:
        gradient = "linear-gradient(145deg, alpha(#162340, .94), alpha(#0b1224, .90))"
        border = "alpha(#7aa8ff, .26)"
        shadow = "inset 0 1px 0 alpha(#cfe0ff, .22), 0 20px 52px alpha(#040816, .58)"
        selected = "linear-gradient(120deg, alpha(#2b4680, .62), alpha(#1d2c4f, .46))"
        selected_border = "alpha(#7aa8ff, .38)"
    return f'''
window {{
    background-color: transparent;
    background-image: none;
    border-radius: 24px;
}}
.menu-root, .picker-root {{
    background-color: alpha({p['bg']}, {'0.90' if light else '0.86'});
    background-image: {gradient};
    padding: 22px;
    border-radius: 24px;
    border: 1px solid {border};
    box-shadow: {shadow};
}}
.menu-list row {{ border-radius: 14px; margin: 2px 0; }}
.menu-list row:selected,
.menu-root row:selected,
.picker-root row:selected {{
    background-image: {selected};
    border-radius: 14px;
    border: 1px solid {selected_border};
    box-shadow: inset 0 1px 0 alpha(#ffffff, {'0.70' if light else '0.14'});
}}
.row-content {{ padding: 9px 12px; }}
.mode-indicator {{ border-radius: 999px; }}
'''
