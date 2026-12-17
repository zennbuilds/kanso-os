"""Theme-owned GTK finishes; static highlights require no animation or plugin."""


def _luminance(hex_color):
    cleaned = str(hex_color).lstrip('#')
    if len(cleaned) != 6:
        return 0.5
    channels = []
    for i in (0, 2, 4):
        s = int(cleaned[i:i+2], 16) / 255.0
        channels.append(s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def _mix_hex(a, b, t):
    ra, ga, ba = (int(a[i:i+2], 16) for i in (1, 3, 5))
    rb, gb, bb = (int(b[i:i+2], 16) for i in (1, 3, 5))
    return '#{:02x}{:02x}{:02x}'.format(
        max(0, min(255, round(ra + (rb - ra) * t))),
        max(0, min(255, round(ga + (gb - ga) * t))),
        max(0, min(255, round(ba + (bb - ba) * t))),
    )


def chrome_background(p, compact=False):
    """Shared by GTK surfaces and the ordinary-CSS window switcher."""
    value = p.get('surface_opacity', 1.)
    light = sum(int(p['fg'][i:i+2], 16) for i in (1, 3, 5)) < 380
    gloss = .55 if light else .12
    def rgba(hex_color, alpha):
        rgb = ', '.join(str(int(hex_color[i:i+2], 16)) for i in (1, 3, 5))
        return f'rgba({rgb}, {alpha:.3f})'
    if p.get('material') == 'cloud':
        from cloud_style import chrome_background as cloud_background
        return cloud_background(p, compact)
    if p.get('material') in {'y2k_light', 'y2k_air'}:
        # Pure Apple-aesthetic crystalline glass: airy, high light transmission, subtle luminous rim
        if not light:
            if compact:
                # Translucent crystalline bar pill: highly transparent body revealing background/wallpaper with delicate specular rim
                return (f"linear-gradient(180deg, {rgba('#ffffff', .18)}, {rgba('#ffffff', .05)} 22%, {rgba(p['primary'], .03)} 65%, {rgba('#ffffff', .10)} 100%), "
                        f"linear-gradient(125deg, {rgba(p['surface'], .07*value)}, {rgba(p['bg'], .12*value)})")
            return (f"linear-gradient(180deg, {rgba('#ffffff', .14*value)}, {rgba('#ffffff', 0)} 60px), "
                    f"linear-gradient(125deg, {rgba(p['surface'], .28*value)}, {rgba(p['bg'], .38*value)})")
        if compact:
            return (f"linear-gradient(180deg, {rgba('#ffffff', .65)}, {rgba('#ffffff', .20)} 35%, {rgba(p['primary'], .06)} 75%, {rgba('#ffffff', .30)} 100%), "
                    f"linear-gradient(125deg, {rgba(p['bg'], .15*value)}, {rgba(p['surface'], .10*value)})")
        return (f"linear-gradient(180deg, {rgba('#ffffff', .35*value)}, {rgba('#ffffff', 0)} 60px), "
                f"linear-gradient(125deg, {rgba(p['bg'], .30*value)}, {rgba(p['surface'], .24*value)})")
    if p.get('material') == 'y2k_v2':
        spec = max(value, 0.85)
        if not light:
            if compact:
                # Night bar/pill highlight: smooth upper specular sheen with lower cyan bounce (no hard horizon cut)
                return (f"linear-gradient(180deg, {rgba('#ffffff', .40*spec)}, {rgba('#b8f6ff', .16*spec)} 20%, {rgba('#71e9ff', .05*spec)} 42%, {rgba('#71e9ff', 0)} 62%, {rgba(p['primary'], .18*spec)} 88%, {rgba('#c8fbff', .30*spec)} 100%), "
                        f"linear-gradient(115deg, {rgba(p['surface'], .68*value)}, {rgba(p['bg'], .78*value)})")
            # Night reflects light at the upper lip, without a beam crossing
            # the pane. A short falloff keeps the large faces calm and legible.
            return (f"linear-gradient(180deg, {rgba('#ffffff', .14*value)}, {rgba('#8edfff', .035*value)} 16px, {rgba('#8edfff', 0)} 64px), "
                    f"linear-gradient(115deg, {rgba(p['surface'], value)}, {rgba(p['bg'], value)})")
        if compact:
            # Day bar/pill highlight: smooth top specular glaze with gentle aqua bottom bounce (no hard horizon cut)
            return (f"linear-gradient(180deg, {rgba('#ffffff', .88*spec)}, {rgba('#e8fbff', .40*spec)} 22%, {rgba('#c9f4ff', .12*spec)} 42%, {rgba('#dff8ff', 0)} 68%, {rgba(p['primary'], .16*spec)} 92%, {rgba('#dff8ff', .28*spec)} 100%), "
                    f"linear-gradient(115deg, {rgba(p['bg'], .70*value)}, {rgba(p['surface'], .56*value)})")
        # One soft diagonal sunbeam, curved reflection and fine specular lip.
        # Alpha is confined to paint; child text/icons remain fully opaque.
        return (f"linear-gradient(122deg, transparent 32%, {rgba('#ffffff', (.44 if light else .19)*value)} 49%, {rgba('#c9f7ff', .04*value)} 57%, transparent 70%), "
                f"radial-gradient(ellipse at 92% -25%, {rgba('#e6ffff', (.9 if light else .32)*value)}, {rgba('#65cbff', .16*value)} 48%, transparent 70%), "
                f"linear-gradient(180deg, {rgba('#ffffff', (.75 if light else .18)*value)}, transparent 72px, {rgba('#1b9be6', (.08 if light else .14)*value)}), "
                f"linear-gradient(120deg, {rgba(p['surface'], value)}, {rgba(p['bg'], value)})")
    # Small controls get a glossy equator; large panes keep a quiet top sheen.
    # Percentage bands on full windows would cut a distracting line through text.
    sheen = (f"{rgba('#ffffff', .025 * value)} 48%, {rgba(p['primary'], .07 * value)} 49%"
             if compact else f"{rgba('#ffffff', 0)} 96px")
    return (f"linear-gradient(180deg, {rgba('#ffffff', gloss * value)}, {sheen}, {rgba(p['blue'], .09 * value)}), "
            f"linear-gradient(115deg, {rgba(p['surface'], value)}, {rgba(p['bg'], value)})")


def css(p, surfaces, cards='', buttons='', hue='jade', compact=False):
    if p.get('material') in {'dot_mono', 'dot_spectrum'}:
        from dot_style import matte_surface_css
        return matte_surface_css(p, surfaces, cards, buttons, compact)
    if p.get('material') == 'cloud':
        from cloud_style import shell_css
        return shell_css(p, surfaces, compact)
    if p.get('material') in {'y2k_v2', 'y2k_light', 'y2k_air'}:
        return aero_css(p, surfaces, cards, buttons, compact)
    if p.get('material') != 'y2k':
        from sea_glass import css as sea_css
        return sea_css(p, surfaces, cards, buttons, hue)
    result = f'''
{surfaces} {{
    background-color: transparent;
    background-image: {chrome_background(p, compact)};
    border-radius: 20px;
    border: 1px solid alpha({p['primary']}, .48);
    box-shadow: inset 0 1px 0 alpha(#fff, .42), inset 0 -1px 0 alpha({p['blue']}, .28);
    color: {p['fg']};
}}
'''
    if cards:
        result += f'''
{cards} {{
    background-color: alpha({p['surface']}, {p.get('surface_opacity', 1.)});
    background-image: linear-gradient(140deg, alpha({p['blue']}, .06), alpha({p['primary']}, .03));
    border: 1px solid alpha({p['primary']}, .24);
    border-radius: 14px;
    box-shadow: inset 0 1px 0 alpha(#fff, .18);
}}
'''
    if buttons:
        result += f'''
{buttons} {{
    background-color: {p['surface']};
    background-image: {chrome_background({**p, 'surface_opacity': 1.}, compact=True)};
    color: {p['fg']};
    border: 1px solid alpha({p['primary']}, .4);
    border-radius: 12px;
    box-shadow: inset 0 1px 0 alpha(#fff, .35), inset 0 -1px 0 alpha({p['blue']}, .22);
}}
'''
    if buttons:
        hover = ', '.join(selector.strip() + ':hover' for selector in buttons.split(','))
        focus = ', '.join(selector.strip() + ':focus-visible' for selector in buttons.split(','))
        result += f'''
{hover} {{ border-color: {p['primary']}; box-shadow: inset 0 1px 0 alpha(#fff, .5), 0 0 0 1px alpha({p['primary']}, .2); }}
{focus} {{ outline: 2px solid {p['primary']}; outline-offset: 2px; }}
'''
    return result


def aero_css(p, surfaces, cards='', buttons='', compact=False):
    """V2: smooth acrylic planes, chrome lips, restrained interior seams."""
    light = sum(int(p['fg'][i:i+2], 16) for i in (1, 3, 5)) < 380
    if p.get('material') in {'y2k_light', 'y2k_air'}:
        if compact:
            border = f"alpha(#ffffff, .32)" if not light else f"alpha(#ffffff, .70)"
            shadow = (f"inset 0 1px 1px alpha(#ffffff, .80), inset 0 -1px 1px alpha({p['primary']}, .20), 0 3px 8px alpha(#000000, .28), 0 1px 2px alpha(#000000, .18)"
                      if not light else
                      f"inset 0 1px 1px alpha(#ffffff, .95), inset 0 -1px 1px alpha({p['primary']}, .15), 0 3px 8px alpha(#002848, .10), 0 1px 2px alpha(#002848, .06)")
        else:
            border = "alpha(#ffffff, .16)" if not light else f"alpha({p['primary']}, .24)"
            shadow = ("inset 0 1px 0 alpha(#ffffff, .14), 0 4px 16px alpha(#021029, .24)"
                      if not light else
                      "inset 0 1px 0 alpha(#ffffff, .75), 0 3px 12px alpha(#002848, .10)")
    else:
        border = f"alpha({p['primary']}, .20)" if light else f"alpha({p['primary']}, .28)"
        shadow = (f"inset 0 1px 1px alpha(#fff, .94), inset 0 2px 4px alpha(#ffffff, .35), inset 0 -2px 4px alpha({p['primary']}, .34), 0 3px 12px alpha(#002848, .14)"
                  if light else
                  f"inset 0 1px 1px alpha(#fff, .85), inset 0 2px 4px alpha(#aef6ff, .24), inset 0 -2px 4px alpha({p['primary']}, .44), 0 4px 16px alpha(#021029, .36)")
    result = f'''
{surfaces} {{
    background-color: transparent;
    background-image: {chrome_background(p, compact)};
    border: 1px solid {border};
    border-radius: 24px;
    box-shadow: {shadow};
    color: {p['fg']};
}}
'''
    if cards:
        opacity = float(p.get('surface_opacity', 1.))
        card_surface = p['surface']
        if abs(_luminance(card_surface) - _luminance(p['bg'])) < 0.015:
            card_surface = _mix_hex(card_surface, '#ffffff', 0.16 if light else 0.08)
        card_alpha = min(1., max(opacity * (.78 if light else .74), .68 if light else .56))
        result += f'''
{cards} {{
    background-color: alpha({card_surface}, {card_alpha:.3f});
    background-image: linear-gradient(175deg, alpha(#fff, .12), alpha(#fff, 0) 55%);
    border: 1px solid alpha({p['primary']}, .16);
    border-radius: 18px;
    box-shadow: inset 0 1px 0 alpha(#fff, .3);
}}
'''
    if buttons:
        top_lip = '.65' if light else '.24'
        bottom_lip = '.22' if light else '.32'
        hover_lip = 'alpha(#fff, .90)' if light else 'alpha(#fff, .38)'
        result += f'''
{buttons} {{
    background-color: {p['surface']};
    background-image: {chrome_background({**p, 'surface_opacity': 1.}, True)};
    color: {p['fg']}; border: 1px solid alpha({p['primary']}, .32);
    border-radius: 999px;
    box-shadow: inset 0 1px 0 alpha(#fff, {top_lip}), inset 0 -1px 1px alpha(#137ab2, {bottom_lip});
}}
'''
        hover = ', '.join(s.strip() + ':hover' for s in buttons.split(','))
        focus = ', '.join(s.strip() + ':focus-visible' for s in buttons.split(','))
        result += f'''
{hover} {{ border-color: {p['primary']}; box-shadow: inset 0 1px 0 {hover_lip}, 0 0 0 2px alpha({p['primary']}, .12); }}
{focus} {{ outline: 2px solid {p['primary']}; outline-offset: 2px; }}
'''
    return result


def relative_luminance(color: str) -> float:
    """Compute WCAG relative luminance for a #rrggbb color string."""
    channels = [int(color[index : index + 2], 16) / 255 for index in (1, 3, 5)]
    linear = [
        channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4
        for channel in channels
    ]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def mix_hex(color_a: str, color_b: str, weight_b: float) -> str:
    """Linearly blend two #rrggbb colors without deprecated GTK CSS color helpers."""
    t = max(0.0, min(1.0, weight_b))
    channels = [
        round(int(color_a[i : i + 2], 16) * (1.0 - t) + int(color_b[i : i + 2], 16) * t)
        for i in (1, 3, 5)
    ]
    return f"#{channels[0]:02x}{channels[1]:02x}{channels[2]:02x}"


def is_light_palette(p):
    """Return True when the palette represents a light-background appearance."""
    return sum(int(p['fg'][i:i+2], 16) for i in (1, 3, 5)) < 380


def floating_surface_css(p, root_selector, radius=0):
    """Baseline crisp floating glass container CSS for standard (non-Y2K) themes."""
    from theme_engine import CATPPUCCIN_THEMES

    light = is_light_palette(p)
    value = p.get('surface_opacity', 1.)
    background = 'transparent'
    if p.get('theme') in CATPPUCCIN_THEMES:
        grad = 'none'
        background = p['surface']
    elif light:
        bg_alpha = 0.86 if value >= 0.99 else min(0.86, 0.76 * value + 0.12)
        surf_alpha = 0.80 if value >= 0.99 else min(0.80, 0.68 * value + 0.12)
        grad = f"linear-gradient(135deg, alpha({p['bg']}, {bg_alpha:.3f}), alpha({p['surface']}, {surf_alpha:.3f}))"
    else:
        bg_alpha = 0.78 if value >= 0.99 else min(0.78, 0.68 * value + 0.10)
        surf_alpha = 0.72 if value >= 0.99 else min(0.72, 0.62 * value + 0.10)
        grad = f"linear-gradient(135deg, alpha({p['surface']}, {surf_alpha:.3f}), alpha({p['bg']}, {bg_alpha:.3f}))"
    # Let Hyprland own outer corner rounding and borders on standard themes
    # so GTK never draws misaligned double corners.
    return f"""
window {{ background-color: transparent; border-radius: 0; box-shadow: none; }}
{root_selector} {{
    background-color: {background};
    background-image: {grad};
    padding: 22px;
    border-radius: 0;
    border: none;
    box-shadow: none;
}}
"""


def shared_chrome_css(p):
    """Shared search pill, icon buttons, footer hints, tooltips, and scrollbars."""
    light = is_light_palette(p)
    fg_muted = p.get('fg-muted', p['fg'])
    muted_ink = mix_hex(fg_muted, p['fg'], 0.26) if light else mix_hex(fg_muted, p['fg'], 0.18)
    placeholder_ink = mix_hex(fg_muted, p['fg'], 0.22) if light else f"alpha({p['fg']}, 0.72)"
    border_subtle = f"alpha({p['fg']}, 0.18)" if light else "alpha(#ffffff, 0.14)"
    field_bg = f"alpha({p['surface']}, 0.85)" if light else f"alpha({mix_hex(p['surface'], p['elevated'], 0.22)}, 0.76)"
    field_focus_bg = f"alpha({p['elevated']}, 0.94)" if light else f"alpha({p['elevated']}, 0.86)"
    popover_bg = f"alpha({p['bg']}, 0.96)" if light else f"alpha({p['surface']}, 0.96)"
    btn_bg = f"alpha({p['surface']}, 0.84)" if light else f"alpha({mix_hex(p['surface'], p['elevated'], 0.30)}, 0.74)"
    btn_border = f"alpha({p['fg']}, 0.18)" if light else "alpha(#ffffff, 0.15)"
    btn_lip = f"inset 0 1px 0 alpha(#ffffff, {0.52 if light else 0.14})"
    search_inset = f"inset 0 1px 2px alpha(#03295c, {0.05 if light else 0.18})"
    return f"""
.title {{ color: {p['fg']}; }}
.subtitle, .status, .hint {{ color: {muted_ink}; font-size: 12.5px; font-weight: 500; }}
.search-shell {{
    min-height: 34px;
    color: {p['fg']};
    background-color: {field_bg};
    background-image: none;
    border: 1px solid {border_subtle};
    border-radius: 999px;
    padding: 1px 12px;
    box-shadow: {search_inset};
    transition: background-color 140ms ease, border-color 140ms ease;
}}
.search-shell:focus-within {{
    background-color: {field_focus_bg};
    border-color: alpha({p['fg']}, {0.30 if light else 0.28});
    box-shadow: {search_inset}, 0 0 0 1px alpha({p['fg']}, 0.08);
}}
.search-glyph {{
    color: {muted_ink};
    min-width: 16px;
    min-height: 16px;
}}
entry.search-input,
entry.search-input:focus,
entry.search-input:focus-within {{
    color: {p['fg']};
    background: transparent;
    border: 0;
    border-radius: 0;
    padding: 6px 0;
    box-shadow: none;
    outline: none;
    outline-width: 0;
    outline-style: none;
    font-size: 14px;
    font-weight: 500;
}}
entry.search-input > text,
entry.search-input > text:focus,
entry.search-input > text:focus-within {{
    color: {p['fg']};
    background: transparent;
    border: 0;
    box-shadow: none;
    outline: none;
    outline-width: 0;
    outline-style: none;
}}
entry.search-input > text > placeholder, entry.search-input placeholder {{
    color: {placeholder_ink};
    opacity: 1;
}}
button.search-clear {{
    min-width: 24px;
    min-height: 24px;
    padding: 0;
    border-radius: 999px;
    background-color: transparent;
    background-image: none;
    border: 0;
    color: {muted_ink};
    box-shadow: none;
}}
button.search-clear:hover {{
    background-color: alpha({p['fg']}, 0.10);
    background-image: none;
    color: {p['fg']};
}}
button.close-button, button.header-action {{
    min-width: 34px;
    min-height: 34px;
    padding: 0;
    border-radius: 999px;
    background-color: {btn_bg};
    background-image: none;
    border: 1px solid {btn_border};
    color: {p['fg']};
    box-shadow: {btn_lip};
    transition: background-color 140ms ease, border-color 140ms ease, color 140ms ease;
}}
button.header-action:hover, button.header-action:focus-visible {{
    background-color: alpha({p['primary']}, 0.16);
    background-image: none;
    border-color: alpha({p['primary']}, 0.55);
    color: {p['fg']};
    box-shadow: {btn_lip};
}}
button.close-button:hover {{
    background-color: alpha({p['red']}, 0.16);
    background-image: none;
    border-color: alpha({p['red']}, 0.55);
    color: {p['fg']};
    box-shadow: {btn_lip};
}}
button.close-button:focus-visible, button.header-action:focus-visible {{
    outline: 2px solid {p['primary']};
    outline-offset: 2px;
}}
scrollbar,
scrollbar:hover,
scrollbar.overlay-indicator,
scrollbar.overlay-indicator.hovering,
scrollbar.overlay-indicator:hover {{
    background-color: transparent;
    background-image: none;
    border: 0;
    box-shadow: none;
    margin: 0;
    padding: 0;
}}
scrollbar trough,
scrollbar:hover trough,
scrollbar.overlay-indicator trough,
scrollbar.overlay-indicator.hovering trough {{
    background-color: transparent;
    background-image: none;
    border: 0;
    box-shadow: none;
    min-width: 8px;
    padding: 2px 1px;
}}
scrollbar slider,
scrollbar.overlay-indicator slider {{
    min-width: 4px;
    min-height: 36px;
    margin: 0 2px;
    border: 0;
    border-radius: 999px;
    background-color: alpha({p['fg']}, {0.22 if light else 0.24});
    background-image: none;
    box-shadow: none;
    transition: background-color 140ms ease, min-width 140ms ease;
}}
scrollbar:hover slider,
scrollbar.overlay-indicator.hovering slider,
scrollbar slider:hover {{
    min-width: 5px;
    margin: 0 1px;
    background-color: alpha({p['fg']}, {0.42 if light else 0.46});
    background-image: none;
    box-shadow: none;
}}
scrollbar slider:active {{
    min-width: 5px;
    margin: 0 1px;
    background-color: alpha({p['primary']}, 0.80);
}}
tooltip {{
    color: {p['fg']};
    background: {popover_bg};
    border: 1px solid alpha({p['primary']}, 0.45);
    border-radius: 10px;
    padding: 7px 10px;
}}
popover contents {{
    color: {p['fg']};
    background: {popover_bg};
    border: 1px solid alpha({p['primary']}, 0.42);
    border-radius: 14px;
    padding: 0;
    box-shadow: 0 8px 24px alpha(#000000, 0.28);
}}
.modal-scrim {{
    background-color: {'alpha(#0a192c, 0.34)' if light else 'alpha(#030812, 0.56)'};
    border-radius: 0;
}}
.modal-card {{
    background-color: {mix_hex(p['bg'], p['surface'], 0.35) if light else mix_hex(p['bg'], p['surface'], 0.55)};
    border: 1px solid {'alpha(' + p['fg'] + ', 0.22)' if light else 'alpha(#ffffff, 0.20)'};
    border-radius: 18px;
    padding: 20px 22px;
    box-shadow: {'inset 0 1px 0 alpha(#ffffff, 0.90), 0 14px 36px alpha(#061d36, 0.24)' if light else 'inset 0 1px 0 alpha(#ffffff, 0.16), 0 16px 40px alpha(#000000, 0.52)'};
}}
.modal-icon-badge {{
    min-width: 36px;
    min-height: 36px;
    border-radius: 11px;
    background-color: alpha({p['red']}, {0.14 if light else 0.18});
    border: 1px solid alpha({p['red']}, {0.32 if light else 0.36});
    color: {mix_hex(p['red'], p['fg'], 0.40) if light else mix_hex(p['red'], '#ffffff', 0.34)};
}}
.modal-title {{
    color: {p['fg']};
    font-size: 16px;
    font-weight: 700;
}}
.modal-detail {{
    color: {mix_hex(p['fg-muted'], p['fg'], 0.28) if light else mix_hex(p['fg-muted'], p['fg'], 0.24)};
    font-size: 13px;
    font-weight: 500;
    line-height: 1.4;
}}
button.modal-cancel {{
    min-height: 34px;
    padding: 5px 15px;
    border-radius: 10px;
    background-color: alpha({p['surface']}, {0.90 if light else 0.84});
    background-image: none;
    border: 1px solid {btn_border};
    color: {p['fg']};
    font-size: 13px;
    font-weight: 600;
    box-shadow: none;
}}
button.modal-cancel:hover {{
    background-color: {p['elevated']};
    border-color: alpha({p['primary']}, 0.55);
}}
button.modal-danger {{
    min-height: 34px;
    padding: 5px 16px;
    border-radius: 10px;
    background-color: {mix_hex(p['red'], p['fg'], 0.30) if light else mix_hex(p['red'], '#3a0612', 0.24)};
    background-image: none;
    border: 1px solid {mix_hex(p['red'], p['fg'], 0.30) if light else mix_hex(p['red'], '#3a0612', 0.14)};
    color: #ffffff;
    font-size: 13px;
    font-weight: 700;
    box-shadow: inset 0 1px 0 alpha(#ffffff, 0.22);
}}
button.modal-danger label {{
    color: #ffffff;
}}
button.modal-danger:hover {{
    background-color: {mix_hex(p['red'], p['fg'], 0.18) if light else mix_hex(p['red'], '#2a040c', 0.12)};
    border-color: {p['red']};
}}
button.modal-cancel:focus-visible, button.modal-danger:focus-visible {{
    outline: 2px solid {p['primary']};
    outline-offset: 2px;
}}
"""


def picker_shell_css(p, root_selector, cards='', buttons='', radius=24):
    """Authoritative theme surface, chrome, and display-title CSS for shell pickers and menus."""
    from shell_typography import css as typography_css
    from surface_effects import css as surface_css

    material_name = p.get('material')
    result = f"""
window {{ color: {p['fg']}; }}
{root_selector} {{ padding: 22px; }}
window.native-glass-live, window.native-glass-live {root_selector} {{ background: transparent; color: white; }}
window.native-glass-live {{ border: none; outline: none; }}
window.native-glass-live label {{ color: white; text-shadow: 0 1px 3px alpha(#101524, 0.85); }}
button {{ color: {p['fg']}; }}
"""
    result += surface_css(p, root_selector)
    if material_name == 'sea_glass':
        from sea_glass import menu_css as sea_menu_css
        result += sea_menu_css(p, root_selector)
        result += shared_chrome_css(p)
    elif material_name == 'y2k':
        result += shared_chrome_css(p)
        result += css(p, root_selector, cards, buttons)
        result += f"\n{root_selector} {{ padding: 22px; }}\n"
    elif material_name in {'y2k_v2', 'y2k_light', 'y2k_air'}:
        from y2k_style import menu_css
        result += menu_css(p)
        result += shared_chrome_css(p)
    elif material_name in {'dot_mono', 'dot_spectrum'}:
        from dot_style import menu_css
        result += shared_chrome_css(p)
        result += menu_css(p)
    elif material_name == 'cloud':
        from cloud_style import menu_css
        result += menu_css(p)
        result += shared_chrome_css(p)
    else:
        result += floating_surface_css(p, root_selector, radius=radius)
        result += shared_chrome_css(p)
    result += typography_css(p, picker_title=True)
    return result


def make_close_button(on_close, tooltip="Close (Esc)"):
    """Build a standardized circular symbolic close button for shell pickers and menus."""
    import gi
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gtk

    button = Gtk.Button()
    button.add_css_class("close-button")
    button.set_focusable(True)
    button.set_valign(Gtk.Align.CENTER)
    button.set_tooltip_text(tooltip)
    icon = Gtk.Image.new_from_icon_name("window-close-symbolic")
    icon.set_pixel_size(16)
    button.set_child(icon)
    button.connect("clicked", lambda *_: on_close())
    return button


def make_search_field(placeholder, on_changed, *, clear_icon_name="edit-clear-symbolic"):
    """Build a unified pill search bar with symbolic icon, frameless Entry, and clear control."""
    import gi
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gtk

    shell = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    shell.set_hexpand(True)
    shell.set_valign(Gtk.Align.CENTER)
    shell.add_css_class("search-shell")

    icon = Gtk.Image.new_from_icon_name("edit-find-symbolic")
    icon.set_pixel_size(16)
    icon.set_valign(Gtk.Align.CENTER)
    icon.add_css_class("search-glyph")
    shell.append(icon)

    entry = Gtk.Entry()
    entry.set_placeholder_text(placeholder)
    entry.set_hexpand(True)
    entry.set_has_frame(False)
    entry.add_css_class("search-input")

    clear_btn = Gtk.Button()
    clear_btn.add_css_class("search-clear")
    clear_btn.set_focusable(False)
    clear_btn.set_valign(Gtk.Align.CENTER)
    clear_btn.set_visible(False)
    clear_btn.set_tooltip_text("Clear search")
    clear_icon = Gtk.Image.new_from_icon_name(clear_icon_name)
    clear_icon.set_pixel_size(14)
    clear_btn.set_child(clear_icon)
    clear_btn.connect("clicked", lambda *_: (entry.set_text(""), entry.grab_focus()))

    def handle_changed(editable):
        clear_btn.set_visible(bool(editable.get_text()))
        on_changed(editable)

    entry.connect("changed", handle_changed)
    shell.append(entry)
    shell.append(clear_btn)
    return shell, entry


def configure_search_focus(window, search_shell, search_entry):
    """Focus the search entry only when explicitly left-clicked; blur when clicking outside."""
    import gi
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gtk

    window_click = Gtk.GestureClick()
    window_click.set_button(1)
    window_click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)

    def on_window_pressed(_gesture, _n_press, x, y):
        ok, bounds = search_shell.compute_bounds(window)
        inside = (
            ok
            and bounds.get_x() <= x <= bounds.get_x() + bounds.get_width()
            and bounds.get_y() <= y <= bounds.get_y() + bounds.get_height()
        )
        if inside:
            if not search_entry.has_focus():
                search_entry.grab_focus()
        else:
            focus = window.get_focus()
            if focus is not None and (focus is search_entry or focus.is_ancestor(search_entry)):
                window.set_focus(None)

    window_click.connect("pressed", on_window_pressed)
    window.add_controller(window_click)
    return window_click


def forward_type_to_search(window, search_entry, keyval, state):
    """Route unmodified printable characters into an unfocused search entry cleanly."""
    import gi
    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk

    if search_entry is None or window is None:
        return False
    focus = window.get_focus()
    if focus is not None and (focus is search_entry or focus.is_ancestor(search_entry)):
        return False
    blocked = (
        Gdk.ModifierType.CONTROL_MASK
        | Gdk.ModifierType.ALT_MASK
        | Gdk.ModifierType.SUPER_MASK
        | Gdk.ModifierType.META_MASK
    )
    if state & blocked:
        return False
    if keyval == Gdk.KEY_BackSpace and search_entry.get_text():
        text = search_entry.get_text()
        search_entry.set_text(text[:-1])
        search_entry.grab_focus()
        search_entry.set_position(-1)
        return True
    codepoint = Gdk.keyval_to_unicode(keyval)
    if codepoint < 32:
        return False
    ch = chr(codepoint)
    if not ch.isprintable():
        return False
    search_entry.grab_focus()
    pos = len(search_entry.get_text())
    search_entry.insert_text(ch, pos)
    search_entry.set_position(pos + 1)
    return True
