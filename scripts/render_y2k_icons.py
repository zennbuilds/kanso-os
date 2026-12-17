#!/usr/bin/env python3
"""Rebuild theme-tinted status icons from the shared, unchanged SVG geometry."""
from pathlib import Path
import shutil
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
ICONS = ('speaker', 'speaker-muted', 'notification', 'sun', 'moon', 'bluetooth',
         'wifi', 'ethernet', 'offline', 'bed', 'awake')
NS = 'http://www.w3.org/2000/svg'
ET.register_namespace('', NS)
THEME_COLORS = {
    'y2k': {
        'light': ('#087f96', '#315d9a'),
        'dark': ('#80dcdf', '#91bce8'),
    },
    'y2k_light': {
        'light': ('#087f96', '#315d9a'),
        'dark': ('#80dcdf', '#91bce8'),
    },
    'y2k_air': {
        'light': ('#ffffff', '#ffffff'),
        'dark': ('#ffffff', '#ffffff'),
    },
    'cloud': {
        'light': ('#0d1f47', '#2252d6'),
        'dark': ('#ffffff', '#d6e6ff'),
    },
}


def build(root=ROOT):
    source = root / 'assets/shell/icons'
    for theme_name, modes in THEME_COLORS.items():
        target = root / f'themes/{theme_name}/icons'
        for mode, colors in modes.items():
            folder = target / mode
            folder.mkdir(parents=True, exist_ok=True)
            for name in (*ICONS, 'notifications-disabled'):
                original = 'notification' if name == 'notifications-disabled' else name
                svg = ET.parse(source / f'kanso-{original}-symbolic.svg').getroot()
                for element in svg.iter():
                    for prop in ('fill', 'stroke'):
                        if element.get(prop) and element.get(prop) != 'none':
                            element.set(prop, 'url(#chrome)')
                defs = ET.Element(f'{{{NS}}}defs')
                _, _, width, height = map(float, svg.get('viewBox').split())
                gradient = ET.SubElement(defs, f'{{{NS}}}linearGradient', id='chrome', gradientUnits='userSpaceOnUse', x1='0', y1='0', x2=str(width * .4), y2=str(height))
                for offset, color in zip(('0', '1'), colors):
                    ET.SubElement(gradient, f'{{{NS}}}stop', offset=offset, **{'stop-color': color})
                svg.insert(0, defs)
                if name == 'notifications-disabled':
                    ET.SubElement(svg, f'{{{NS}}}path', d='M3 3L17 17', fill='none', stroke='url(#chrome)', **{'stroke-width':'2', 'stroke-linecap':'round'})
                # Keep the source's own fill/stroke styling intact otherwise.
                ET.indent(svg, space='  ')
                tree = ET.ElementTree(svg)
                path = folder / f'{name}.svg'
                tree.write(path, encoding='unicode')
                path.write_text(path.read_text() + '\n')
        for name in ('fluent-MIT.txt', 'fluent-NOTICE.txt'):
            shutil.copyfile(source / 'licenses' / name, target / name)


if __name__ == '__main__':
    build()
