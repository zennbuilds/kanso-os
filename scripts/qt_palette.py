"""Shared selection colors for Qt widgets and KDE application palettes."""
from theme_engine import contrast


def selection_colors(palette, monochrome=False):
    """Keep regular and highlighted text readable over the same opaque accent wash.

    Dolphin's Places delegate can draw either text role as focus changes.
    Use the ordinary view ink for both roles and tint the surface toward
    the accent only as far as that ink can support.
    """
    ink = palette['fg'][:7]
    if monochrome:
        return palette['elevated'][:7], ink

    def channels(color):
        return [int(color[i:i + 2], 16) for i in (1, 3, 5)]

    surface = channels(palette['surface'])
    primary = channels(palette['primary'])
    for strength in (0.32, 0.26, 0.20, 0.14):
        candidate = '#' + ''.join(
            f'{round(base + (accent - base) * strength):02x}'
            for base, accent in zip(surface, primary)
        )
        if contrast(candidate, ink) >= 5.0:
            return candidate, ink
    return palette['surface'][:7], ink
