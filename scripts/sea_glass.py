"""Frost, transmitted light and soft edges shared by our GTK shell surfaces."""
from pathlib import Path


def _mix_hex(a, b, t):
    ra, ga, ba = (int(a[i:i+2], 16) for i in (1, 3, 5))
    rb, gb, bb = (int(b[i:i+2], 16) for i in (1, 3, 5))
    return '#{:02x}{:02x}{:02x}'.format(
        max(0, min(255, round(ra + (rb - ra) * t))),
        max(0, min(255, round(ga + (gb - ga) * t))),
        max(0, min(255, round(ba + (bb - ba) * t))),
    )


def _luminance(hex_color):
    cleaned = str(hex_color).lstrip('#')
    if len(cleaned) != 6:
        return 0.5
    channels = []
    for i in (0, 2, 4):
        s = int(cleaned[i:i+2], 16) / 255.0
        channels.append(s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def _surface_layers(p, hue='jade'):
    import kanso_paths
    grain = (kanso_paths.themes_dir() / 'sea_glass/frost.png').as_uri()
    # The palette's foreground distinguishes the two deliberate material recipes.
    light = sum(int(p['fg'][i:i+2], 16) for i in (1, 3, 5)) < 380
    top, middle, bottom = ('#e7f0d3', '#b5dfcf', '#92d1cb') if light else ('#284847', '#19383c', '#122c34')
    if hue != 'jade':
        recipes = {
            'aqua': ('#dff4ee', '#a2dce0', '#74c5cd'),
            'clear': ('#f5f3de', '#d4e9d7', '#b5d9cc'),
            'amber': ('#f8edcd', '#ecd59b', '#ddb970'),
            'cobalt': ('#e5ecf7', '#b7cced', '#8daddc'),
        }
        dark_recipes = {
            'aqua': ('#234d56', '#173c46', '#122c36'),
            'clear': ('#2d4542', '#1f3533', '#16282a'),
            'amber': ('#5d4e39', '#443b2a', '#2f2d22'),
            'cobalt': ('#2e4462', '#233757', '#172740'),
        }
        top, middle, bottom = (recipes if light else dark_recipes)[hue]
    rim = .62 if light else .18
    opacity = float(p.get('surface_opacity', 1.))
    veil_top = .54 if light else .64
    veil_bottom = .44 if light else .56
    bg_image = f'''linear-gradient(180deg, alpha({top}, {veil_top * opacity:.3f}), alpha({bottom}, {veil_bottom * opacity:.3f})),
        url("{grain}"),
        radial-gradient(ellipse at 16% 0%, alpha(#fff, {rim * .38 * opacity:.3f}), alpha(#fff, 0) 64%),
        radial-gradient(ellipse at 0% 100%, alpha(#31d4d6, {.10 * opacity:.3f}), alpha(#31d4d6, 0) 64%),
        radial-gradient(ellipse at 100% 100%, alpha(#edcf76, {.08 * opacity:.3f}), alpha(#edcf76, 0) 58%),
        linear-gradient(145deg, alpha({top}, {opacity:.3f}), alpha({middle}, {opacity:.3f}) 46%, alpha({bottom}, {opacity:.3f}))'''
    return light, rim, opacity, bg_image


def css(p, surfaces, cards='', buttons='', hue='jade', outer_radius='20px', outer_border=True):
    light, rim, opacity, bg_image = _surface_layers(p, hue=hue)
    border_decl = f'border: 1px solid alpha(#fff, {rim});' if outer_border else 'border: none;'
    shadow_decl = (
        f"box-shadow: inset 0 1px 0 alpha(#fff, {rim}), inset 0 -2px 3px alpha({p['primary']}, .18);"
        if outer_border
        else f"box-shadow: inset 0 1px 0 alpha(#fff, {rim * .85:.3f});"
    )
    result = f'''
{surfaces} {{
    background-color: transparent;
    background-image: {bg_image};
    background-size: 100% 100%, 256px 256px, 100% 100%, 100% 100%, 100% 100%, 100% 100%;
    background-repeat: no-repeat, repeat, no-repeat, no-repeat, no-repeat, no-repeat;
    border-radius: {outer_radius};
    {border_decl}
    {shadow_decl}
    color: {p['fg']};
}}
'''
    if cards:
        elev = p.get('elevated', p['surface'])
        bg = p.get('bg', p['surface'])
        if light:
            card_top = bg
            card_bot = p['surface']
            if abs(_luminance(card_top) - _luminance(card_bot)) < 0.025:
                card_top = _mix_hex(card_top, '#ffffff', 0.28)
            card_top_a = min(1, max(opacity * .86, .76))
            card_bot_a = min(1, max(opacity * .80, .72))
            card_border = f"alpha({_mix_hex(elev, p['fg'], .22)}, .46)"
            card_inset = "inset 0 1px 0 alpha(#fff, .78)"
            card_grad = f"linear-gradient(155deg, alpha({card_top}, {card_top_a:.3f}), alpha({card_bot}, {card_bot_a:.3f}))"
            card_shadow = f"{card_inset}, 0 3px 10px alpha(#153c38, .08)"
        else:
            card_top = _mix_hex(p['surface'], elev, .40)
            card_bot = _mix_hex(p['surface'], bg, .12)
            if abs(_luminance(card_top) - _luminance(p['surface'])) < 0.015:
                card_top = _mix_hex(card_top, '#ffffff', 0.09)
            card_top_a = min(1, max(opacity * .88, .74))
            card_bot_a = min(1, max(opacity * .84, .70))
            card_border = "alpha(#fff, .16)"
            card_grad = (
                f"linear-gradient(180deg, alpha(#fff, .065), alpha(#fff, 0) 44px), "
                f"linear-gradient(155deg, alpha({card_top}, {card_top_a:.3f}), alpha({card_bot}, {card_bot_a:.3f}))"
            )
            card_shadow = "inset 0 1px 0 alpha(#fff, .15), 0 4px 12px alpha(#041816, .18)"
        result += f'''
{cards} {{
    background-color: transparent;
    background-image: {card_grad};
    border-radius: 16px; border: 1px solid {card_border};
    box-shadow: {card_shadow};
}}
'''
    if buttons:
        btn_rim = .58 if light else .15
        btn_top = .62 if light else .09
        btn_inset = .68 if light else .12
        hover_top = '.82' if light else '.15'
        hover_inset = '.86' if light else '.18'
        hover_border = p['primary'] if light else 'alpha(#fff, .28)'
        hover = ', '.join(s.strip() + ':hover' for s in buttons.split(','))
        focus = ', '.join(s.strip() + ':focus-visible' for s in buttons.split(','))
        result += f'''
{buttons} {{
    background-image: linear-gradient(165deg, alpha(#fff, {btn_top}), alpha({p['primary']}, .12));
    background-color: alpha({p['surface']}, .88);
    color: {p['fg']}; border-radius: 12px;
    border: 1px solid alpha(#fff, {btn_rim});
    box-shadow: inset 0 1px 0 alpha(#fff, {btn_inset}), inset 0 -1px 0 alpha({p['primary']}, .16);
}}
{hover} {{
    border-color: {hover_border};
    background-image: linear-gradient(165deg, alpha(#fff, {hover_top}), alpha({p['primary']}, .18));
    box-shadow: inset 0 1px 0 alpha(#fff, {hover_inset}), 0 0 0 1px alpha({p['primary']}, .18);
}}
{focus} {{
    outline: 2px solid {p['primary']};
    outline-offset: 2px;
}}
'''
    return result


def menu_css(p, root_selector='.menu-root'):
    """Clean frameless Sea Glass surface CSS for Hyprland-rounded floating pickers."""
    light, rim, _opacity, bg_image = _surface_layers(p, hue='jade')
    row_hover = f"alpha({p['fg']}, .06)" if light else 'alpha(#ffffff, .07)'
    row_sel = f"alpha({p['primary']}, .18)" if light else f"alpha({p['primary']}, .20)"
    row_sel_border = f"alpha({p['primary']}, .38)" if light else f"alpha({p['primary']}, .42)"
    # Let Hyprland own the outer superellipse rounding and border so GTK never
    # paints circular double corners that get clipped at the window frame.
    return f'''
window {{
    background-color: transparent;
    background-image: none;
    border: none;
    border-radius: 0;
    box-shadow: none;
}}
{root_selector} {{
    background-color: transparent;
    background-image: {bg_image};
    background-size: 100% 100%, 256px 256px, 100% 100%, 100% 100%, 100% 100%, 100% 100%;
    background-repeat: no-repeat, repeat, no-repeat, no-repeat, no-repeat, no-repeat;
    padding: 22px;
    border: none;
    border-radius: 0;
    box-shadow: inset 0 1px 0 alpha(#fff, {rim * .85:.3f});
    color: {p['fg']};
}}
.menu-list row {{
    border-radius: 14px;
    border: 1px solid transparent;
    margin: 2px 0;
}}
.menu-list row:hover:not(:selected) {{
    background-color: {row_hover};
}}
.menu-list row:selected {{
    border-radius: 14px;
    background-color: {row_sel};
    border-color: {row_sel_border};
}}
.row-content {{ padding: 9px 12px; }}
.mode-indicator {{ border-radius: 999px; }}
'''
