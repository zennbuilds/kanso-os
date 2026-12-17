"""V2 surface refinements for the existing shell layouts."""
from shell_material import chrome_background


def _hex_rgb(color):
    cleaned = str(color).lstrip('#')
    if len(cleaned) != 6:
        return (128, 128, 128)
    try:
        return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))
    except ValueError:
        return (128, 128, 128)


def _mix_hex(a, b, t):
    ra, ga, ba = _hex_rgb(a)
    rb, gb, bb = _hex_rgb(b)
    r = max(0, min(255, round(ra + (rb - ra) * t)))
    g = max(0, min(255, round(ga + (gb - ga) * t)))
    bl = max(0, min(255, round(ba + (bb - ba) * t)))
    return f'#{r:02x}{g:02x}{bl:02x}'


def _luminance(color):
    channels = []
    for v in _hex_rgb(color):
        s = v / 255.0
        channels.append(s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def _contrast_ratio(a, b):
    la, lb = sorted((_luminance(a), _luminance(b)))
    return (lb + 0.05) / (la + 0.05)


def _contrast_ink(bg_hex, preferred):
    if _contrast_ratio(bg_hex, preferred) >= 4.5:
        return preferred
    return '#ffffff' if _contrast_ratio(bg_hex, '#ffffff') >= _contrast_ratio(bg_hex, '#0a192c') else '#0a192c'


def _ensure_contrast(fg_hex, bg_hex, fallback, minimum=4.6):
    if _contrast_ratio(fg_hex, bg_hex) >= minimum:
        return fg_hex
    for step in range(1, 11):
        candidate = _mix_hex(fg_hex, fallback, step / 10.0)
        if _contrast_ratio(candidate, bg_hex) >= minimum:
            return candidate
    return fallback


def settings_css(p):
    light = _luminance(p.get('bg', '#000000')) > _luminance(p.get('fg', '#ffffff'))
    is_clean_y2k = p.get('material') in {'y2k_light', 'y2k_air'} or p.get('theme') in {'y2k_light', 'y2k_air'}
    title_style = 'normal'
    title_weight = '700' if is_clean_y2k else '400'
    title_size = '27px' if is_clean_y2k else '29px'
    title_tracking = '-0.35px' if is_clean_y2k else '-0.25px'
    on_primary = _contrast_ink(p['primary'], p['bg'])

    c_white_primary = _contrast_ratio('#ffffff', p['primary'])
    checked_thumb_color = '#ffffff'
    checked_thumb_grad = 'linear-gradient(#ffffff, #eef8ff)'
    thumb_min_contrast = 4.5 if light else 3.2
    if c_white_primary >= thumb_min_contrast:
        checked_track_grad = (
            "linear-gradient(180deg, alpha(#000000, 0), alpha(#000000, .09))"
            if light
            else "linear-gradient(180deg, alpha(#ffffff, .12), alpha(#000000, .08))"
        )
        checked_track_top = p['primary']
        checked_track_border = (
            _ensure_contrast(_mix_hex(p['primary'], p['fg'], 0.14), p['surface'], p['fg'], 4.5)
            if light
            else p['primary']
        )
        if light:
            checked_track_border = _ensure_contrast(checked_track_border, '#ffffff', p['fg'], 4.5)
        checked_thumb_border = _ensure_contrast(p['primary'], '#ffffff', p['fg'], 4.5) if light else 'alpha(#03295c, .28)'
        checked_thumb_shadow = f"0 1px 3px alpha(#000000, {'0.24' if light else '0.32'})"
    else:
        anchor = p['fg'] if light else p['bg']
        target_top = 4.5 if light else 3.2
        target_bot = 4.8 if light else 3.6
        mix_strength = max(0.14, min(0.44, (thumb_min_contrast - c_white_primary) / max(1.0, thumb_min_contrast - 1.0) * 0.28 + 0.14))
        track_top = _ensure_contrast(_mix_hex(p['primary'], anchor, mix_strength * 0.65), '#ffffff', anchor, target_top)
        track_bottom = _ensure_contrast(_mix_hex(p['primary'], anchor, mix_strength), '#ffffff', anchor, target_bot)
        checked_track_top = track_top
        checked_track_grad = f"linear-gradient(180deg, {track_top}, {track_bottom})"
        checked_track_border = _mix_hex(track_bottom, anchor, 0.15)
        if light:
            checked_track_border = _ensure_contrast(checked_track_border, '#ffffff', anchor, 4.5)
        checked_thumb_border = _ensure_contrast(track_bottom, '#ffffff', p['fg'], 4.5) if light else 'alpha(#03295c, .38)'
        checked_thumb_shadow = '0 1px 3px alpha(#000000, .42), 0 0 0 1px alpha(#000000, .10)'

    if light:
        slider_ring = (
            p['primary']
            if c_white_primary >= 4.5
            else _ensure_contrast(_mix_hex(p['primary'], p['fg'], 0.35), '#ffffff', p['fg'], 4.5)
        )
    else:
        slider_ring = 'alpha(#000000, .38)'

    section_ink = _ensure_contrast(_mix_hex(p['fg-muted'], p['fg'], 0.48), p['bg'], p['fg'], 5.8)
    muted_nav_ink = _ensure_contrast(p['fg-muted'], p['bg'], p['fg'], 4.6)

    if light:
        elev_stroke = p.get('elevated', _mix_hex(p['surface'], p['fg'], 0.16))
        window_bg = f"alpha({p['bg']}, .90)"
        window_grad = f"linear-gradient(180deg, alpha(#ffffff, .55) 0%, alpha(#ffffff, .18) 20px, alpha(#ffffff, 0) 70px), linear-gradient(135deg, alpha({p['surface']}, .80), alpha({p['bg']}, .75))"
        window_border = f"alpha({p['primary']}, .24)"
        window_shadow = "inset 0 1px 1px alpha(#ffffff, .95)"
        card_bg = f"alpha({p['surface']}, .85)"
        card_grad = "linear-gradient(180deg, alpha(#ffffff, .34), alpha(#ffffff, .05))"
        card_shadow = "inset 0 1px 0 alpha(#fff, 0.55), 0 2px 10px alpha(#021029, .06)"
        text_shadow = "none"
        title_shadow = "none"
        border_color = f"alpha({_mix_hex(elev_stroke, p['primary'], 0.35)}, .52)"
        switch_off_bg = f"alpha({p['fg']}, .28)"
        switch_off_border = f"alpha({p['fg']}, .48)"
        switch_thumb_grad = "linear-gradient(#ffffff, #eef7fc)"
        switch_thumb_border = _ensure_contrast(_mix_hex(p['fg-muted'], p['fg'], 0.45), '#ffffff', p['fg'], 4.6)
        trough_bg = f"alpha({p['fg']}, .22)"
        trough_shadow = f"inset 0 0 0 1px alpha({p['fg']}, .24), inset 0 1px 2px alpha(#000000, .10)"
        slider_thumb_grad = "linear-gradient(#ffffff, #e8f7fd)"
        slider_thumb_shadow = "0 1px 4px alpha(#041b38, .24)"
        sidebar_tint = "alpha(#ffffff, .30)"
        sidebar_divider = f"alpha({p['primary']}, .18)"
    else:
        window_bg = f"alpha({p['bg']}, .75)"
        window_grad = f"linear-gradient(180deg, alpha(#ffffff, .095) 0%, alpha(#70ceff, .035) 24px, transparent 68px), linear-gradient(135deg, alpha({p['surface']}, .70), alpha({p['bg']}, .65))"
        window_border = f"alpha({p['primary']}, .28)"
        window_shadow = f"inset 0 1px 1px alpha(#ffffff, .58), inset 0 -1px 1px alpha({p['primary']}, .16)"
        card_bg = f"alpha({p['surface']}, .68)"
        card_grad = "none"
        card_shadow = "inset 0 1px 0 alpha(#fff, 0.20), 0 2px 12px alpha(#000000, .20)"
        text_shadow = "0 1px 2px alpha(#000000, .45)"
        title_shadow = "0 1px 3px alpha(#000000, .60)"
        border_color = f"alpha({p['primary']}, .24)"
        switch_off_bg = "alpha(#ffffff, .17)"
        switch_off_border = f"alpha({p['primary']}, .35)"
        switch_thumb_grad = "linear-gradient(#ffffff, #d7f3fc)"
        switch_thumb_border = "alpha(#03295c, .32)"
        trough_bg = "alpha(#ffffff, .20)"
        trough_shadow = "inset 0 1px 1px alpha(#000000, .20)"
        slider_thumb_grad = "linear-gradient(#ffffff, #cbeffd)"
        slider_thumb_shadow = "0 1px 4px alpha(#000000, .42), 0 0 0 1px alpha(#ffffff, .12)"
        sidebar_tint = "alpha(#000000, .14)"
        sidebar_divider = f"alpha({p['primary']}, .20)"

    return f'''
window, window.csd, window.csd:backdrop {{
    background-color: {window_bg};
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
headerbar label {{
    color: {p['fg']};
    text-shadow: {title_shadow};
}}
headerbar button:not(.toggle) {{
    background-color: alpha({p['surface']}, {'0.80' if light else '0.50'});
    background-image: {chrome_background({**p, 'surface_opacity': 1.}, True)};
    border: 1px solid alpha({p['primary']}, .25);
    border-radius: 999px;
    box-shadow: inset 0 1px 0 alpha(#fff, {'0.6' if light else '0.2'});
    color: {p['fg']};
    margin: 0 3px;
    min-height: 32px;
    padding: 0 14px;
}}
.settings-content {{
    background: transparent;
    border: none;
    border-top: none;
    box-shadow: none;
    border-radius: 0 0 22px 22px;
    margin: 0;
}}
.sidebar-pane {{
    background-color: {sidebar_tint};
    background-image: none;
    border-color: {sidebar_divider};
    border-width: 0 1px 0 0;
    border-style: solid;
    box-shadow: none;
}}
.sidebar-header, .sidebar-header:backdrop {{
    border-radius: 22px 0 0 0;
    padding: 6px 14px;
    min-height: 42px;
}}
.sidebar {{
    border-radius: 0 0 0 22px;
    padding: 18px 14px;
}}
.settings-main {{ background: transparent; border-radius: 0 0 22px 0; }}
.navigation row {{ border-radius: 999px; border: 1px solid transparent; margin: 2px 0; }}
.navigation row:hover:not(:selected) {{ background: {f"alpha({p['fg']}, .05)" if light else 'alpha(#ffffff, .06)'}; }}
.navigation row:selected {{ background-image: {chrome_background({**p, 'surface_opacity': 1.}, True)}; border: 1px solid alpha({p['primary']}, .35); box-shadow: inset 0 1px 0 alpha(#fff, {'0.65' if light else '0.22'}); }}
.nav-row {{ padding: 7px 12px; }}
.nav-row image {{ color: {muted_nav_ink}; -gtk-icon-shadow: {text_shadow}; }}
.navigation row:selected .nav-row image {{ color: {p['fg']}; -gtk-icon-shadow: {text_shadow}; }}
.page {{ padding: 8px 32px 28px; }}
.page-title {{ font-size: {title_size}; font-style: {title_style}; font-weight: {title_weight}; letter-spacing: {title_tracking}; color: {p['fg']}; text-shadow: {title_shadow}; margin-bottom: 4px; }}
.section-title {{ font-size: 15px; font-weight: 700; letter-spacing: .05px; color: {section_ink}; text-shadow: {text_shadow}; margin: 12px 0 2px 6px; }}
.card {{ background-color: {card_bg}; background-image: {card_grad}; border-radius: 18px; border: 1px solid {border_color}; box-shadow: {card_shadow}; }}
.settings-content scrolledwindow .card label {{ text-shadow: none; }}
.settings-content scrolledwindow .card button, .settings-content scrolledwindow .shortcut {{ transition: none; }}
.setting-row {{ padding: 9px 18px; }}
.settings-content separator {{ background-color: alpha({p['primary']}, .13); }}
.search-shell {{ border-radius: 999px; background: alpha({p['bg']}, {'0.75' if light else '0.50'}); border: 1px solid alpha({p['primary']}, .24); box-shadow: inset 0 1px 3px alpha(#03295c, .12); }}
.search-shell entry {{ color: {p['fg']}; }}
.card entry {{ border-radius: 12px; background-image: none; background-color: alpha({p['bg']}, .65); color: {p['fg']}; }}
.card switch {{ min-width: 40px; min-height: 20px; padding: 2px; border: none; border-radius: 999px; background-color: {switch_off_bg}; background-image: linear-gradient(alpha(#03295c, {'0.10' if light else '0.16'}), alpha(#03295c, 0)); box-shadow: inset 0 0 0 1px {switch_off_border}, inset 0 1px 2px alpha(#03295c, {'0.14' if light else '0.22'}); transition: background-color 180ms ease, background-image 180ms ease, box-shadow 180ms ease; }}
.card switch:checked {{ background-color: {checked_track_top}; background-image: {checked_track_grad}; border: none; box-shadow: inset 0 0 0 1px {checked_track_border}; }}
.card switch > image {{ color: transparent; opacity: 0; min-width: 0; min-height: 0; }}
.card scale trough, .card scale > trough {{ min-height: 6px; padding: 0; border-radius: 999px; background-color: {trough_bg}; background-image: none; border: none; box-shadow: {trough_shadow}; }}
.card scale highlight, .card scale > trough > highlight {{ min-height: 6px; min-width: 0; margin: 0; border-radius: 999px; background-color: {p['primary']}; background-image: none; border: none; }}
.card scale slider, .card scale > trough > slider, .card scale slider:backdrop, .card scale > trough > slider:backdrop {{ min-width: 18px; min-height: 18px; margin: -6px 0; padding: 0; border-radius: 999px; border: {'1px solid ' + slider_ring if light else 'none'}; background-color: #ffffff; background-image: none; box-shadow: {'0 1px 4px alpha(#041b38, .24)' if light else '0 1px 3px alpha(#000000, .38)'}; }}
.card switch > slider, .card switch slider {{ min-width: 20px; min-height: 20px; margin: 0; padding: 0; border-radius: 999px; border: none; background-color: #ffffff; background-image: {switch_thumb_grad}; box-shadow: {'0 1px 3px alpha(#03295c, .26), 0 0 0 1px alpha(#03295c, .10)' if light else '0 1px 2px alpha(#03295c, .28)'}; transition: all 180ms cubic-bezier(0.25, 0.46, 0.45, 0.94); }}
.card switch:checked > slider, .card switch:checked slider {{ margin: 0; padding: 0; border: none; background-color: {checked_thumb_color}; background-image: {checked_thumb_grad}; box-shadow: {'0 1px 3px alpha(#03295c, .26), 0 0 0 1px alpha(#03295c, .12)' if light else '0 1px 2px alpha(#03295c, .26)'}; }}
.segmented {{ border-radius: 999px; padding: 3px; background-color: alpha({p['bg']}, {'0.55' if light else '0.45'}); background-image: none; border: 1px solid alpha({p['primary']}, .26); box-shadow: inset 0 1px 2px alpha(#03295c, .16); }}
.card .segmented button, .segmented button {{ border-radius: 999px; background-color: transparent; background-image: none; border: 1px solid transparent; box-shadow: none; color: {p['fg-muted']}; padding: 6px 14px; }}
.card .segmented button:hover, .segmented button:hover {{ color: {p['fg']}; background-color: alpha({p['primary']}, .10); border-color: transparent; box-shadow: none; }}
.card .segmented button:checked, .segmented button:checked {{ color: {p['fg']}; background-color: alpha({p['primary']}, .28); background-image: linear-gradient(180deg, alpha(#fff, .18), transparent); border: 1px solid alpha({p['primary']}, .45); box-shadow: none; }}
.card button.suggested-action {{ background-color: {p['primary']}; background-image: linear-gradient(alpha(#fff, .26), alpha(#fff, 0)); color: {on_primary}; }}
.card button.suggested-action label {{ color: {on_primary}; text-shadow: none; }}
'''


def menu_css(p):
    light = sum(int(p['fg'][i:i+2], 16) for i in (1, 3, 5)) < 380
    value = p.get('surface_opacity', 1.)
    if light:
        menu_bg = f"alpha({p['bg']}, {min(0.92, .72*value + .30):.3f})"
        menu_border = f"alpha({p['primary']}, .24)"
        menu_shadow = "inset 0 1px 0 alpha(#ffffff, .65)"
    else:
        menu_bg = f"alpha({p['bg']}, {min(0.92, .66*value + .40):.3f})"
        menu_border = "alpha(#ffffff, .15)"
        menu_shadow = "inset 0 1px 0 alpha(#ffffff, .12)"

    return f'''
window {{
    background-color: transparent;
    background-image: none;
    border-radius: 24px;
}}
.menu-root, .picker-root {{
    background-color: {menu_bg};
    background-image: none;
    padding: 22px;
    border-radius: 24px;
    border: 1px solid {menu_border};
    box-shadow: {menu_shadow};
}}
.menu-list row {{ border-radius: 14px; margin: 2px 0; }}
.menu-list row:selected {{ border-radius: 14px; }}
.row-content {{ padding: 9px 12px; }}
.mode-indicator {{ border-radius: 999px; }}
'''


def shell_css(p, settings):
    is_air = p.get('material') == 'y2k_air' or p.get('theme') == 'y2k_air'
    is_light_mat = p.get('material') == 'y2k_light' or p.get('theme') == 'y2k_light'
    light = sum(int(p['fg'][i:i+2], 16) for i in (1, 3, 5)) < 380

    if is_air:
        # Y2K Air: Clean color gradient workspace active pill in both light and dark modes, pure white text/icons
        if light:
            highlight_css = f'''
.glass-shell.bar-surface .workspace-highlight {{
    background-image: linear-gradient(125deg, alpha({p['primary']}, .85), alpha({p['blue']}, .75));
    box-shadow: inset 0 1px 1px alpha(#fff, .80), inset 0 -1px 1px alpha({p['primary']}, .35), 0 2px 8px alpha({p['primary']}, .35);
    color: #ffffff;
}}
.glass-shell.bar-surface .bar-row button.workspace.active label {{ color: #ffffff; text-shadow: none; font-weight: 600; }}
'''
        else:
            highlight_css = f'''
.glass-shell.bar-surface .workspace-highlight {{
    background-image: linear-gradient(135deg, #183e66, #0c2035);
    box-shadow: inset 0 1px 1px alpha(#ffffff, .45), inset 0 -1px 1px alpha({p['primary']}, .25), 0 2px 8px alpha(#020a14, .45);
    border: 1px solid alpha({p['primary']}, .28);
    color: #ffffff;
}}
.glass-shell.bar-surface .bar-row button.workspace.active label {{ color: #ffffff; text-shadow: 0 1px 2px alpha(#000000, .60); font-weight: 600; }}
'''
        result = highlight_css + f'''
.glass-shell.bar-surface button.workspace {{ transition: background-color 160ms ease, box-shadow 160ms ease; }}
.glass-shell.bar-surface .bar-row button:hover {{ background-color: alpha(#ffffff, .12); }}
.glass-shell .notification-card {{ border-radius: 18px; }}
.glass-shell calendar {{ background-color: alpha({p['surface']}, .30); background-image: linear-gradient(alpha(#fff, .12), transparent); color: {p['fg']}; }}
.glass-shell calendar > header, .glass-shell calendar > grid {{ background: transparent; }}
.glass-shell calendar label.day-number:selected {{ background: {p['primary']}; color: #ffffff; box-shadow: inset 0 1px 0 alpha(#fff, .5); }}
.glass-shell entry {{ border: 1px solid alpha({p['primary']}, .26); background-color: alpha({p['bg']}, .35); box-shadow: inset 0 1px 2px alpha(#03295c, .12); }}
.glass-shell.bar-surface .bar-row label {{ color: #ffffff; text-shadow: none; }}
.glass-shell.bar-surface .bar-row button {{ color: #ffffff; -gtk-icon-shadow: none; }}
.glass-shell.bar-surface .bar-row image {{ color: #ffffff; -gtk-icon-shadow: none; }}
.glass-shell.bar-surface .bar-row drawingarea,
.glass-shell.bar-surface .bar-row .battery-readout,
.glass-shell.bar-surface .bar-row .battery-readout drawingarea,
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row button:not(.workspace),
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row drawingarea,
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row .cpu-readout label,
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row .battery-readout label,
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row .clock-label,
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row .clock-label label {{ color: #ffffff; }}
.glass-shell.bar-surface .bar-row button.workspace.urgent label {{ color: {p['primary']}; }}
.glass-shell.bar-surface .bar-row button:focus-visible {{ outline: 2px solid {p['primary']}; outline-offset: 1px; }}
'''
    elif is_light_mat:
        # Y2K Light: Original crystalline Aqua in light mode, dark wallpaper blue in dark mode with white letter
        if light:
            highlight_css = f'''
.glass-shell.bar-surface .workspace-highlight {{
    background-image: linear-gradient(180deg, alpha(#fff, .65), alpha(#fff, .22) 50%, alpha({p['primary']}, .35) 100%), linear-gradient(125deg, alpha({p['primary']}, .75), alpha({p['blue']}, .65));
    box-shadow: inset 0 1px 1px alpha(#fff, .90), inset 0 -1px 1px alpha({p['primary']}, .35), 0 2px 8px alpha({p['primary']}, .35);
    color: #06192f;
}}
.glass-shell.bar-surface .bar-row button.workspace.active label {{ color: #06192f; font-weight: 600; text-shadow: 0 1px 1.5px alpha(#041b38, .22); }}
'''
        else:
            highlight_css = f'''
.glass-shell.bar-surface .workspace-highlight {{
    background-image: linear-gradient(180deg, alpha(#ffffff, .32) 0%, alpha(#ffffff, .06) 48%, alpha(#041326, .35) 50%, alpha(#10365c, .25) 100%), linear-gradient(135deg, #183e66, #0c2035);
    box-shadow: inset 0 1px 1px alpha(#ffffff, .55), inset 0 -1px 1px alpha({p['primary']}, .25), 0 2px 8px alpha(#020a14, .45);
    border: 1px solid alpha({p['primary']}, .28);
    color: #ffffff;
}}
.glass-shell.bar-surface .bar-row button.workspace.active label {{ color: #ffffff; text-shadow: 0 1px 2px alpha(#000000, .60); font-weight: 600; }}
'''
        result = highlight_css + f'''
.glass-shell.bar-surface button.workspace {{ transition: background-color 160ms ease, box-shadow 160ms ease; }}
.glass-shell.bar-surface .bar-row button:hover {{ background-color: alpha(#ffffff, .12); }}
.glass-shell .notification-card {{ border-radius: 18px; }}
.glass-shell calendar {{ background-color: alpha({p['surface']}, .30); background-image: linear-gradient(alpha(#fff, .12), transparent); color: {p['fg']}; }}
.glass-shell calendar > header, .glass-shell calendar > grid {{ background: transparent; }}
.glass-shell calendar label.day-number:selected {{ background: {p['primary']}; color: #ffffff; box-shadow: inset 0 1px 0 alpha(#fff, .5); }}
.glass-shell entry {{ border: 1px solid alpha({p['primary']}, .26); background-color: alpha({p['bg']}, .35); box-shadow: inset 0 1px 2px alpha(#03295c, .12); }}
'''
    else:
        # Y2K Max: Original cobalt/cyan liquid glass styling
        result = f'''
.glass-shell.bar-surface .workspace-highlight {{ background-image: linear-gradient(180deg, alpha(#fff, .82), alpha(#dcffff, .34) 47%, alpha(#07527d, .24) 49%, alpha(#b8faff, .42) 100%), linear-gradient(125deg, #a8f8ff, #42b5e6); box-shadow: inset 0 1px 1px alpha(#fff, .92), inset 0 -1px 2px alpha(#044268, .38), 0 2px 8px alpha({p['primary']}, .42); border-radius: 999px; }}
.glass-shell.bar-surface .bar-row button.workspace.active label {{ color: #133e50; }}
.glass-shell.bar-surface button.workspace {{ transition: background-color 160ms ease, box-shadow 160ms ease; }}
.glass-shell .notification-card {{ border-radius: 18px; }}
.glass-shell calendar {{ background-color: alpha({p['surface']}, .65); background-image: linear-gradient(alpha(#fff, .12), transparent); color: {p['fg']}; }}
.glass-shell calendar > header, .glass-shell calendar > grid {{ background: transparent; }}
.glass-shell calendar label.day-number:selected {{ background: {p['primary']}; color: {p['bg']}; box-shadow: inset 0 1px 0 alpha(#fff, .5); }}
.glass-shell entry {{ border: 1px solid alpha({p['primary']}, .26); background-color: alpha({p['bg']}, .6); box-shadow: inset 0 1px 2px alpha(#03295c, .12); }}
'''
    light = sum(int(p['fg'][i:i+2], 16) for i in (1, 3, 5)) < 380
    if not is_air and settings['style'] != 'minimal':
        shadow = "0 1px 1.5px alpha(#061d36, .20)" if light else "0 1px 2px alpha(#000000, .60)"
        if is_light_mat:
            ink = '#0f2742' if light else '#f4faff'
            focus = p['primary'] if light else '#62d6f5'
        else:
            ink = '#10394e' if light else '#dbfff5'
            focus = p['primary'] if light else '#c5fff3'
        result += f"""
.glass-shell.bar-surface .bar-row label {{ color: {ink}; text-shadow: {shadow}; }}
.glass-shell.bar-surface:not(.native-glass-live) .bar-row drawingarea {{ color: {focus}; }}
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row .cpu-readout label,
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row .battery-readout label,
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row .clock-label,
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row .clock-label label {{ color: {focus}; }}
.glass-shell.bar-surface .bar-row button.workspace.urgent label {{ color: {focus}; }}
.glass-shell.bar-surface .bar-row button:focus-visible {{ outline: 2px solid {focus}; outline-offset: 1px; }}
.glass-shell.bar-surface .bar-row button {{ -gtk-icon-shadow: {shadow}; }}
.glass-shell.bar-surface .bar-row image {{ -gtk-icon-shadow: {shadow}; }}
"""
    if settings['font'] == 'theme':
        if is_air or is_light_mat:
            result += '.glass-shell.bar-surface .bar-row.bar-title label { font-family: "Adwaita Sans"; font-size: 10pt; font-style: normal; font-weight: 600; letter-spacing: 0.2px; }'
            result += '.glass-shell.bar-surface .bar-row .cpu-readout label, .glass-shell.bar-surface .bar-row .battery-readout label, .glass-shell.bar-surface .bar-row .clock-label, .glass-shell.bar-surface .bar-row .clock-label label { font-family: "Adwaita Sans", sans-serif; font-size: 10.5pt; font-style: normal; font-weight: 700; font-variant-numeric: tabular-nums; line-height: 1.3; padding: 2px 0; letter-spacing: 0.2px; }'
        else:
            result += '.glass-shell.bar-surface .bar-row.bar-title label { font-family: "Audiowide"; font-size: 10pt; font-style: italic; font-weight: 400; letter-spacing: 0.4px; }'
            result += '.glass-shell.bar-surface .bar-row .clock-label, .glass-shell.bar-surface .bar-row .clock-label label { font-family: "Audiowide"; font-size: 10.5pt; font-style: italic; font-weight: 400; letter-spacing: 0.5px; line-height: 1.3; padding: 2px 0; }'
            result += '.glass-shell.bar-surface .bar-row .cpu-readout label, .glass-shell.bar-surface .bar-row .battery-readout label { font-family: "Exo 2", sans-serif; font-size: 11pt; font-style: normal; font-weight: 600; font-variant-numeric: tabular-nums; line-height: 1.3; padding: 2px 0; }'
    return result
