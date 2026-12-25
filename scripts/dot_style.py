"""Tactile matte hardware styling for the Dot theme family (dot_mono & dot_spectrum)."""
from __future__ import annotations


def _hex_rgb(color: str) -> tuple[int, int, int]:
    cleaned = str(color).lstrip('#')
    if len(cleaned) != 6:
        return (128, 128, 128)
    try:
        return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))
    except ValueError:
        return (128, 128, 128)


def _is_light(p: dict) -> bool:
    r, g, b = _hex_rgb(p.get('fg', '#ffffff'))
    return (r + g + b) < 380


def is_dot_material(p: dict) -> bool:
    return (
        p.get('material') in {'dot_mono', 'dot_spectrum'}
        or p.get('theme') in {'dot_mono', 'dot_spectrum'}
    )


def is_dot_mono(p: dict) -> bool:
    return p.get('material') == 'dot_mono' or p.get('theme') == 'dot_mono'


def is_dot_spectrum(p: dict) -> bool:
    return p.get('material') == 'dot_spectrum' or p.get('theme') == 'dot_spectrum'


def _matte_alpha(p: dict, *, compact: bool = False) -> float:
    """Keep Dot surfaces crisply matte by default while honoring lower opacity choices."""
    raw = float(p.get('surface_opacity', 1.0))
    raw = max(0.30, min(1.0, raw))
    if raw >= 0.99:
        return 0.98 if compact else 0.97
    # Default 30% transparency slider maps raw=0.70 -> ~0.94 matte smoked film.
    floor = 0.72 if compact else 0.76
    return min(0.98, floor + (raw - 0.30) * ((0.98 - floor) / 0.70))


def matte_surface_css(p: dict, surfaces: str, cards: str = '', buttons: str = '', compact: bool = False) -> str:
    """Shared crisp matte surface CSS for Dot windows, popups, HUD pills, and menus."""
    light = _is_light(p)
    mono = is_dot_mono(p)
    alpha = _matte_alpha(p, compact=compact)
    hairline = "alpha(#111216, .12)" if light else "alpha(#ffffff, .10)"
    card_hairline = "alpha(#111216, .10)" if light else "alpha(#ffffff, .09)"
    surface_bg = p['surface'] if compact else p['bg']
    radius = '999px' if compact else '20px'

    active_bg = p['fg'] if mono else p['primary']
    active_fg = p['bg'] if mono else ('#ffffff' if light else '#0b0c10')

    result = f"""
{surfaces} {{
    background-color: alpha({surface_bg}, {alpha:.3f});
    background-image: none;
    border-radius: {radius};
    border: 1px solid {hairline};
    box-shadow: none;
    color: {p['fg']};
}}
"""
    if cards:
        result += f"""
{cards} {{
    background-color: alpha({p['surface']}, {min(0.99, alpha + 0.01):.3f});
    background-image: none;
    border: 1px solid {card_hairline};
    border-radius: 16px;
    box-shadow: none;
    color: {p['fg']};
}}
"""
    if buttons:
        hover = ', '.join(selector.strip() + ':hover' for selector in buttons.split(','))
        focus = ', '.join(selector.strip() + ':focus-visible' for selector in buttons.split(','))
        result += f"""
{buttons} {{
    background-color: {p['elevated']};
    background-image: none;
    color: {p['fg']};
    border: 1px solid {hairline};
    border-radius: 999px;
    box-shadow: none;
}}
{hover} {{
    background-color: {active_bg};
    color: {active_fg};
    border-color: {active_bg};
}}
{focus} {{
    outline: 2px solid {p['primary']};
    outline-offset: 2px;
}}
"""
    return result


def settings_css(p: dict) -> str:
    """Authoritative Settings CSS for Dot Monochrome and Dot Spectrum."""
    light = _is_light(p)
    mono = is_dot_mono(p)
    win_alpha = _matte_alpha(p, compact=False)
    card_alpha = min(0.99, win_alpha + 0.02)

    hairline = "alpha(#111216, .12)" if light else "alpha(#ffffff, .10)"
    subtle_hairline = "alpha(#111216, .09)" if light else "alpha(#ffffff, .08)"
    dotted_rule = "alpha(#111216, .22)" if light else "alpha(#ffffff, .20)"

    # High-contrast inversion in dot_mono; pastel iris signal in dot_spectrum.
    if mono:
        selected_bg = p['fg']
        selected_fg = '#ffffff' if light else '#0a0a0c'
        accent_fill = p['fg']
        switch_on_bg = p['fg']
        switch_on_thumb = '#ffffff' if light else '#0a0a0c'
        switch_on_thumb_border = f"1.5px solid {p['primary']}"
        slider_thumb_bg = p['bg'] if light else '#ffffff'
        slider_thumb_border = f"2px solid {p['fg']}" if light else f"2px solid {p['bg']}"
    else:
        selected_bg = p['primary']
        selected_fg = '#ffffff' if light else '#0b0c10'
        accent_fill = p['primary']
        switch_on_bg = p['primary']
        switch_on_thumb = '#ffffff' if light else '#0b0c10'
        switch_on_thumb_border = 'none'
        slider_thumb_bg = '#ffffff'
        slider_thumb_border = f"2px solid {p['primary']}"

    switch_off_bg = p['elevated']
    switch_off_thumb = p['fg-muted']
    sidebar_bg = f"alpha({p['surface']}, {min(0.99, win_alpha):.3f})" if light else f"alpha({p['bg']}, {min(0.99, win_alpha):.3f})"
    search_bg = p['surface'] if light else p['elevated']
    btn_hover = "alpha(#111216, .08)" if light else "alpha(#ffffff, .10)"
    row_hover = "alpha(#111216, .05)" if light else "alpha(#ffffff, .06)"

    return f"""
window, window.csd, window.csd:backdrop {{
    background-color: alpha({p['bg']}, {win_alpha:.3f});
    background-image: none;
    border-radius: 20px;
    border: 1px solid {hairline};
    box-shadow: none;
}}
.settings-titlebar, .settings-titlebar:backdrop {{
    background: transparent;
    background-image: none;
    border: none;
    box-shadow: none;
    padding: 0;
    margin: 0;
    border-radius: 20px 20px 0 0;
}}
headerbar, headerbar:backdrop, headerbar.titlebar, headerbar.titlebar:backdrop {{
    background: transparent;
    background-image: none;
    border: none;
    border-bottom: 1px solid {dotted_rule};
    border-radius: 0 20px 0 0;
    box-shadow: none;
    color: {p['fg']};
    margin: 0;
    min-height: 44px;
    padding: 6px 14px;
}}
headerbar label, .header-title {{
    font-family: "Doto", sans-serif;
    font-size: 20px;
    font-weight: 900;
    font-variation-settings: "ROND" 0;
    letter-spacing: 0.4px;
    line-height: 1.3;
    padding-top: 1px;
    padding-bottom: 1px;
    color: {p['fg']};
    text-shadow: none;
}}
headerbar button:not(.toggle) {{
    background-color: {p['elevated']};
    background-image: none;
    border: 1px solid {hairline};
    border-radius: 999px;
    box-shadow: none;
    color: {p['fg']};
    margin: 0 3px;
    min-height: 32px;
    min-width: 32px;
    padding: 0 12px;
}}
headerbar button:not(.toggle):hover {{
    background-color: {selected_bg};
    color: {selected_fg};
    border-color: {selected_bg};
}}
headerbar button:not(.toggle):hover label,
headerbar button:not(.toggle):hover image {{
    color: {selected_fg};
}}
.settings-content {{
    background: transparent;
    border: none;
    box-shadow: none;
    border-radius: 0 0 20px 20px;
    margin: 0;
}}
.sidebar-pane {{
    background-color: {sidebar_bg};
    background-image: none;
    border-color: {hairline};
    border-width: 0 1px 0 0;
    border-style: solid;
    box-shadow: none;
}}
.sidebar-header, .sidebar-header:backdrop {{
    border-radius: 20px 0 0 0;
    padding: 6px 14px;
    min-height: 44px;
}}
.sidebar {{
    border-radius: 0 0 0 20px;
    padding: 16px 0 16px 12px;
}}
.sidebar .search-shell {{ margin-right: 12px; }}
.navigation {{ padding-right: 12px; }}
.settings-main {{ background: transparent; border-radius: 0 0 20px 0; }}
.navigation row {{
    border-radius: 999px;
    border: 1px solid transparent;
    margin: 2px 0;
}}
.navigation row:hover:not(:selected) {{
    background: {row_hover};
}}
.navigation row:selected {{
    background-color: {selected_bg};
    background-image: none;
    border: 1px solid {selected_bg};
    box-shadow: none;
    color: {selected_fg};
}}
.navigation row:selected label,
.navigation row:selected .nav-row label,
.navigation row:selected .nav-row image {{
    color: {selected_fg};
    -gtk-icon-shadow: none;
}}
.nav-row {{ padding: 7px 12px; }}
.nav-row image {{ color: {p['fg-muted']}; -gtk-icon-shadow: none; }}
.page {{ padding: 10px 32px 28px; }}
.page-title {{
    font-family: "Doto", sans-serif;
    font-size: 30px;
    font-style: normal;
    font-weight: 900;
    font-variation-settings: "ROND" 0;
    letter-spacing: 0.5px;
    line-height: 1.3;
    padding-top: 1px;
    padding-bottom: 1px;
    color: {p['fg']};
    text-shadow: none;
    margin-bottom: 6px;
}}
.section-title {{
    font-family: "Doto", sans-serif;
    font-size: 20px;
    font-weight: 900;
    font-variation-settings: "ROND" 0;
    letter-spacing: 0.9px;
    line-height: 1.3;
    text-transform: uppercase;
    color: {p['fg-muted']};
    text-shadow: none;
    padding-top: 1px;
    padding-bottom: 4px;
    border-bottom: 1px solid {dotted_rule};
    margin: 14px 4px 4px 4px;
}}
.card {{
    background-color: alpha({p['surface']}, {card_alpha:.3f});
    background-image: none;
    border-radius: 16px;
    border: 1px solid {hairline};
    box-shadow: none;
}}
.card.system-hero-card {{
    background-image: none;
}}
.settings-content scrolledwindow .card label {{ text-shadow: none; }}
.setting-row {{ padding: 9px 18px; }}
.settings-content separator {{
    background-color: transparent;
    border-top: 1px solid {subtle_hairline};
    min-height: 1px;
}}
.search-shell {{
    border-radius: 999px;
    background-color: {search_bg};
    background-image: none;
    border: 1px solid {hairline};
    box-shadow: none;
}}
.search-shell:focus-within {{
    border-color: {p['primary']};
}}
.search-shell entry {{ color: {p['fg']}; }}
.card entry {{
    border-radius: 999px;
    background-image: none;
    background-color: {p['elevated']};
    border: 1px solid {hairline};
    color: {p['fg']};
    padding: 4px 12px;
}}
.card entry:focus-within {{
    border-color: {p['primary']};
}}
.card button {{
    border-radius: 999px;
    background-color: {p['elevated']};
    background-image: none;
    border: 1px solid {hairline};
    box-shadow: none;
    color: {p['fg']};
}}
.card button:hover {{
    background-color: {btn_hover};
    border-color: {p['fg-muted']};
}}
button.suggested-action, .card button.suggested-action, .dialog-actions button.suggested-action {{
    background-color: {selected_bg};
    background-image: none;
    border-color: {selected_bg};
    color: {selected_fg};
}}
button.suggested-action label, .card button.suggested-action label, .dialog-actions button.suggested-action label {{
    color: {selected_fg};
    text-shadow: none;
}}
.dialog-actions button {{
    background-color: {p['elevated']};
    background-image: none;
    border: 1px solid {hairline};
    border-radius: 999px;
    color: {p['fg']};
    box-shadow: none;
}}
.card button.active-theme-badge {{
    background-color: {selected_bg};
    border-color: {selected_bg};
    color: {selected_fg};
}}
.card button.active-theme-badge label {{
    color: {selected_fg};
}}
.card button.destructive-action {{
    background-color: {p['red']};
    border-color: {p['red']};
    color: #ffffff;
}}
.card switch {{
    min-width: 44px;
    min-height: 24px;
    padding: 2px;
    border: 1px solid {hairline};
    border-radius: 999px;
    background-color: {switch_off_bg};
    background-image: none;
    box-shadow: none;
    transition: background-color 160ms ease, border-color 160ms ease;
}}
.card switch:checked {{
    background-color: {switch_on_bg};
    background-image: none;
    border-color: {switch_on_bg};
    box-shadow: none;
}}
.card switch > image {{ color: transparent; opacity: 0; min-width: 0; min-height: 0; }}
.card switch > slider, .card switch slider {{
    min-width: 18px;
    min-height: 18px;
    margin: 0;
    padding: 0;
    border-radius: 999px;
    border: none;
    background-color: {switch_off_thumb};
    background-image: none;
    box-shadow: none;
    transition: all 160ms cubic-bezier(0.25, 0.46, 0.45, 0.94);
}}
.card switch:checked > slider, .card switch:checked slider {{
    background-color: {switch_on_thumb};
    border: {switch_on_thumb_border};
    box-shadow: none;
}}
.card scale trough, .card scale > trough {{
    min-height: 10px;
    padding: 0;
    border-radius: 999px;
    background-color: {p['elevated']};
    background-image: none;
    border: 1px solid {subtle_hairline};
    box-shadow: none;
}}
.card scale highlight, .card scale > trough > highlight {{
    min-height: 10px;
    min-width: 0;
    margin: 0;
    border-radius: 999px;
    background-color: {accent_fill};
    background-image: none;
    border: none;
}}
.card scale slider, .card scale > trough > slider,
.card scale slider:backdrop, .card scale > trough > slider:backdrop {{
    min-width: 20px;
    min-height: 20px;
    margin: -6px 0;
    padding: 0;
    border-radius: 999px;
    border: {slider_thumb_border};
    background-color: {slider_thumb_bg};
    background-image: none;
    box-shadow: none;
}}
.settings-content .card .segmented, .segmented {{
    border-radius: 999px;
    background-color: {p['elevated']};
    border: 1px solid {hairline};
    padding: 2px;
}}
.settings-content .card .segmented button, .segmented button {{
    border-radius: 999px;
    background-color: transparent;
    background-image: none;
    border: 1px solid transparent;
    color: {p['fg-muted']};
}}
.settings-content .card .segmented button:hover:not(:checked), .segmented button:hover:not(:checked) {{
    color: {p['fg']};
    background-color: {row_hover};
}}
.settings-content .card .segmented button:checked,
.settings-content .card .segmented button.active,
.settings-content .card .segmented button.selected,
.segmented button:checked, .segmented button.active, .segmented button.selected {{
    background-color: {selected_bg};
    background-image: none;
    border-color: {selected_bg};
    color: {selected_fg};
    box-shadow: none;
}}
.settings-content .card .segmented button:checked label,
.settings-content .card .segmented button.active label,
.settings-content .card .segmented button.selected label,
.segmented button:checked label, .segmented button.active label, .segmented button.selected label {{
    color: {selected_fg};
    font-weight: 700;
}}
.icon-tint-swatch {{
    min-width: 28px;
    min-height: 28px;
    padding: 0;
    border-radius: 999px;
}}
.icon-tint-swatch.selected {{
    outline: 2px solid {p['primary']};
    outline-offset: 2px;
}}
"""


def menu_css(p: dict) -> str:
    """Authoritative picker & launcher CSS for Dot Monochrome and Dot Spectrum."""
    light = _is_light(p)
    mono = is_dot_mono(p)
    alpha = _matte_alpha(p, compact=False)
    hairline = "alpha(#111216, .12)" if light else "alpha(#ffffff, .10)"
    dotted_rule = "alpha(#111216, .18)" if light else "alpha(#ffffff, .16)"
    selected_bg = p['fg'] if mono else p['primary']
    selected_fg = ('#ffffff' if light else '#0a0a0c') if mono else ('#ffffff' if light else '#0b0c10')

    return f"""
window {{
    background-color: transparent;
    background-image: none;
    border-radius: 20px;
}}
.menu-root, .picker-root {{
    background-color: alpha({p['bg']}, {alpha:.3f});
    background-image: none;
    padding: 22px;
    border-radius: 20px;
    border: 1px solid {hairline};
    box-shadow: none;
}}
.menu-root .title, .picker-root .title {{
    font-family: "Doto", sans-serif;
    font-size: 20px;
    font-weight: 900;
    letter-spacing: 0.5px;
}}
.search-shell {{
    border-radius: 999px;
    background-color: {p['surface'] if light else p['elevated']};
    background-image: none;
    border: 1px solid {hairline};
    box-shadow: none;
}}
.search-shell:focus-within {{
    border-color: {p['primary']};
}}
.close-button,
.header-action {{
    border-radius: 999px;
    background-color: {p['elevated']};
    border: 1px solid {hairline};
}}
.menu-root .menu-list row, .menu-list row {{
    border-radius: 14px;
    margin: 2px 0;
    border-bottom: 1px solid transparent;
}}
.menu-root .menu-list row:selected,
.menu-root .menu-list row:selected:hover,
.menu-list row:selected {{
    border-radius: 14px;
    background-color: {selected_bg};
    background-image: none;
    border: 1px solid {selected_bg};
    box-shadow: none;
    color: {selected_fg};
}}
.menu-root .menu-list row:selected label,
.menu-root .menu-list row:selected:hover label,
.menu-root .menu-list row:selected .category-arrow,
.menu-root .menu-list row:selected .category-badge,
.menu-list row:selected label {{
    color: {selected_fg};
}}
.menu-root .menu-list row:selected .row-subtitle,
.menu-root .menu-list row:selected:hover .row-subtitle,
.menu-list row:selected .row-subtitle {{
    color: alpha({selected_fg}, .78);
}}
.row-content {{ padding: 9px 12px; }}
.mode-indicator {{
    border-radius: 999px;
    border: 1px solid {hairline};
    background-color: {p['elevated']};
}}
.section-divider {{
    border-top: 1px solid {dotted_rule};
}}
"""


def shell_css(p: dict, settings: dict) -> str:
    """Dot bar, notification, and popup CSS (Python parity helper alongside Rust css.rs)."""
    light = _is_light(p)
    mono = is_dot_mono(p)
    bar_alpha = _matte_alpha(p, compact=True)
    hairline = "alpha(#111216, .12)" if light else "alpha(#ffffff, .10)"
    ws_bg = p['fg'] if mono else p['primary']
    ws_fg = ('#ffffff' if light else '#0a0a0c') if mono else ('#ffffff' if light else '#0b0c10')
    urgent_color = p['red']
    bar_hover = "alpha(#111216, .08)" if light else "alpha(#ffffff, .10)"

    result = f"""
.glass-shell.bar-surface .bar-row {{
    background-color: alpha({p['surface']}, {bar_alpha:.3f});
    background-image: none;
    border: 1px solid {hairline};
    border-radius: 999px;
    box-shadow: none;
}}
.glass-shell.bar-surface .workspace-highlight {{
    background-color: {ws_bg};
    background-image: none;
    border: none;
    border-radius: 999px;
    box-shadow: none;
    color: {ws_fg};
}}
.glass-shell.bar-surface .bar-row button.workspace.active label {{
    color: {ws_fg};
    text-shadow: none;
    font-weight: 700;
}}
.glass-shell.bar-surface .bar-row button.workspace.urgent label {{
    color: {urgent_color};
}}
.glass-shell.bar-surface .bar-row label {{
    color: {p['fg']};
    text-shadow: none;
}}
.glass-shell.bar-surface .bar-row button {{
    color: {p['fg']};
    border-radius: 999px;
    -gtk-icon-shadow: none;
}}
.glass-shell.bar-surface .bar-row button:hover {{
    background-color: {bar_hover};
}}
.glass-shell .notification-card {{
    background-color: alpha({p['surface']}, {bar_alpha:.3f});
    background-image: none;
    border: 1px solid {hairline};
    border-radius: 16px;
    box-shadow: none;
}}
.glass-shell .notification-title {{
    font-family: "Doto", sans-serif;
    font-size: 20px;
    font-weight: 900;
    letter-spacing: 0.4px;
}}
"""
    if not mono:
        # Pastel semantic telemetry readouts for dot_spectrum.
        result += f"""
.glass-shell.bar-surface .bar-row .battery-readout label {{ color: {p['green']}; }}
.glass-shell.bar-surface .bar-row .cpu-readout label {{ color: {p['blue']}; }}
.glass-shell.bar-surface .bar-row .clock-label,
.glass-shell.bar-surface .bar-row .clock-label label {{ color: {p['fg']}; }}
"""
    else:
        result += f"""
.glass-shell.bar-surface .bar-row .cpu-readout label,
.glass-shell.bar-surface .bar-row .battery-readout label,
.glass-shell.bar-surface .bar-row .clock-label,
.glass-shell.bar-surface .bar-row .clock-label label {{ color: {p['fg']}; }}
"""
    if settings.get('font', 'theme') == 'theme':
        result += """
.glass-shell.bar-surface .bar-row.bar-title label,
.glass-shell.bar-surface .bar-row button.workspace label,
.glass-shell.bar-surface .bar-row .cpu-readout label,
.glass-shell.bar-surface .bar-row .battery-readout label,
.glass-shell.bar-surface .bar-row .clock-label,
.glass-shell.bar-surface .bar-row .clock-label label {
    font-family: "Doto", sans-serif;
    font-size: 20px;
    font-weight: 900;
    font-variation-settings: "ROND" 0;
    font-style: normal;
    line-height: 1.3;
    padding: 1px 0;
    letter-spacing: 0.4px;
    font-variant-numeric: tabular-nums;
}
"""
    return result
