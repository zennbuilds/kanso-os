#!/usr/bin/env python3
"""Validate and compile portable themes, including wallpaper-derived Flex palettes."""
from __future__ import annotations

import argparse
import colorsys
import fcntl
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

import kanso_paths

ROLES = ('bg', 'surface', 'elevated', 'fg', 'fg-muted', 'primary', 'red', 'yellow', 'green', 'blue')
BUILTINS = {'dot_mono': 'Dot Monochrome', 'dot_spectrum': 'Dot Spectrum', 'catpuccin_mocha': 'Catppuccin Mocha',
            'catppuccin_macchiato': 'Catppuccin Macchiato', 'catppuccin_frappe': 'Catppuccin Frappé',
            'cloud': 'Cloud Real', 'cloud_ink': 'Cloud Ink',
            'y2k': 'Y2K Max', 'y2k_light': 'Y2K Light', 'y2k_air': 'Y2K Air', 'sea_glass': 'Sea Glass', 'liquid_glass': 'Liquid glass (legacy)'}
RETIRED_THEMES = frozenset({'golden', 'ice', 'violet'})
LEGACY_THEME_ALIASES = dict.fromkeys(RETIRED_THEMES | {'monochrome'}, 'dot_mono')
THEME_CATEGORIES = {
    "category_y2k": {
        "title": "Y2K",
        "keys": ("y2k_air", "y2k_light", "y2k"),
        "variants": {"y2k": "Max", "y2k_light": "Light", "y2k_air": "Air"},
        "extra_search": " y2k futurism max light air",
    },
    "category_dot": {
        "title": "Dot",
        "keys": ("dot_mono", "dot_spectrum"),
        "variants": {"dot_mono": "Monochrome", "dot_spectrum": "Spectrum"},
        "extra_search": " dot monochrome spectrum minimal matte",
    },
    "category_cloud": {
        "title": "Cloud",
        "keys": ("cloud", "cloud_ink"),
        "variants": {"cloud": "Real", "cloud_ink": "Ink"},
        "extra_search": " cloud cloudscape real ink xiangyun",
    },
    "category_catppuccin": {
        "title": "Catppuccin",
        "keys": ("catpuccin_mocha", "catppuccin_macchiato", "catppuccin_frappe"),
        "variants": {
            "catpuccin_mocha": "Mocha",
            "catppuccin_macchiato": "Macchiato",
            "catppuccin_frappe": "Frappé",
        },
        "extra_search": " catppuccin cappuccino mocha macchiato frappe latte pastel",
    },
}
CATPPUCCIN_THEMES = THEME_CATEGORIES['category_catppuccin']['keys']
REPO = kanso_paths.share_root()
STATE = Path.home() / '.local/state/kanso'
FLEX_STARTER_DARK = kanso_paths.wallpapers_dir() / 'flex-onboarding-dark.png'
FLEX_STARTER_LIGHT = kanso_paths.wallpapers_dir() / 'flex-onboarding-light.png'


def luminance(color):
    rgb = [int(color[i:i+2], 16) / 255 for i in (1, 3, 5)]
    rgb = [x / 12.92 if x <= .04045 else ((x + .055) / 1.055) ** 2.4 for x in rgb]
    return sum(x * weight for x, weight in zip(rgb, (.2126, .7152, .0722)))


def contrast(a, b):
    values = sorted((luminance(a), luminance(b)))
    return (values[1] + .05) / (values[0] + .05)


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-z][a-z0-9_-]{0,47}', value):
        raise ValueError('Use a theme ID beginning with a letter, followed by lowercase letters, numbers, _ or -.')
    return value


def validate(document):
    if not isinstance(document, dict) or type(document.get('schema')) is not int or document.get('schema') != 1:
        raise ValueError('Theme schema must be 1.')
    identifier(document.get('id'))
    if not isinstance(document.get('name'), str) or not 1 <= len(document['name']) <= 60 or any(ord(c) < 32 for c in document['name']):
        raise ValueError('Use a theme name of 1–60 characters.')
    provenance = document.get('source')
    if not isinstance(provenance, dict) or any(not isinstance(provenance.get(key), str) or not provenance[key].strip() for key in ('author', 'license', 'wallpaper')):
        raise ValueError('Record the author, license and wallpaper provenance in source.')
    typography = document.get('typography')
    if typography is not None:
        if not isinstance(typography, dict) or set(typography) != {'body', 'display', 'bar'} or any(
                not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9 ,.-]{0,79}', value)
                for value in typography.values()):
            raise ValueError('Typography needs plain body, display and bar font names.')
        import gi
        gi.require_version('Pango', '1.0')
        from gi.repository import Pango
        description = Pango.FontDescription.from_string(typography['bar'])
        if not description.get_family() or not 8 <= description.get_size() / Pango.SCALE <= 20:
            raise ValueError('Use a bar font between 8 and 20 points.')
    palettes = document.get('palettes')
    if not isinstance(palettes, dict) or set(palettes) != {'light', 'dark'}:
        raise ValueError('Provide both light and dark palettes.')
    for mode, palette in palettes.items():
        if not isinstance(palette, dict) or set(palette) != set(ROLES):
            raise ValueError(f'{mode}: provide exactly these palette roles: {", ".join(ROLES)}.')
        if any(not isinstance(c, str) or not re.fullmatch(r'#[0-9a-fA-F]{6}', c) for c in palette.values()):
            raise ValueError(f'{mode}: colors must be opaque #RRGGBB values.')
        for background in ('bg', 'surface', 'elevated'):
            for foreground in ('fg', 'fg-muted'):
                if contrast(palette[background], palette[foreground]) < 4.5:
                    raise ValueError(f'{mode}: {foreground} needs 4.5:1 contrast against {background}.')
        if contrast(palette['primary'], palette['bg']) < 3:
            raise ValueError(f'{mode}: primary needs 3:1 contrast against bg.')
    return document


def color(hue, saturation, lightness):
    return '#' + ''.join(f'{round(c*255):02x}' for c in colorsys.hls_to_rgb(hue, lightness, saturation))


def seed_palettes(seed):
    if not re.fullmatch(r'#[0-9a-fA-F]{6}', seed):
        raise ValueError('Choose a #RRGGBB accent.')
    hue, _, saturation = colorsys.rgb_to_hls(*(int(seed[i:i+2], 16)/255 for i in (1, 3, 5)))
    palettes = {}
    for mode in ('dark', 'light'):
        dark = mode == 'dark'
        colors = [color(hue, min(saturation, .15), x) for x in ((.065, .105, .15) if dark else (.98, .95, .90))]
        palettes[mode] = dict(zip(ROLES, colors + [color(hue, .09, .94 if dark else .09),
            color(hue, .08, .69 if dark else .32), color(hue, max(.38, min(saturation, .7)), .75 if dark else .32),
            '#ffb4ab' if dark else '#a12731', '#e5c571' if dark else '#775900',
            '#a6d6b0' if dark else '#236339', '#b2ccff' if dark else '#295ba1']))
    return palettes


def wallpaper_seed(wallpaper):
    from PIL import Image, ImageOps
    with Image.open(wallpaper) as image:
        image = ImageOps.exif_transpose(image).convert('RGB')
        image.thumbnail((160, 160))
        quantized = image.quantize(colors=12).convert('RGB')
        colors = quantized.getcolors(256) or []
    def score(item):
        count, rgb = item
        _, saturation, value = colorsys.rgb_to_hsv(*(c/255 for c in rgb))
        return count * (.15 + saturation) * (.25 + min(value, 1-value))
    if not colors:
        raise ValueError('Could not extract colors from this image.')
    return '#' + ''.join(f'{c:02x}' for c in max(colors, key=score)[1])


def matugen_palettes(wallpaper, accent=None):
    # An empty private config plus dry-run prevents a user's templates/hooks from
    # running. Ask for the pre-v4 JSON layout so one role mapper handles v2–v4.
    with tempfile.TemporaryDirectory(prefix='kanso-matugen-') as temporary:
        config = Path(temporary) / 'config.toml'
        config.write_text('[config]\n[templates]\n')
        version = subprocess.run(['matugen', '--version'], capture_output=True, text=True, check=True, timeout=5).stdout
        source = ['color', 'hex', accent] if accent else ['image', str(wallpaper)]
        args = ['matugen', *source, '--config', str(config), '--dry-run', '--json', 'hex']
        major = re.search(r'matugen (\d+)\.', version)
        if major and int(major[1]) >= 4:
            args += ['--old-json-output', '--source-color-index', '0']
        result = subprocess.run(args, capture_output=True, text=True, check=True, timeout=30)
        schemes = json.loads(result.stdout)['colors']
    palettes = {}
    mapping = {'bg': 'background', 'surface': 'surface_container_low', 'elevated': 'surface_container',
               'fg': 'on_surface', 'fg-muted': 'on_surface_variant', 'primary': 'primary',
               'red': 'error', 'yellow': 'tertiary', 'green': 'secondary', 'blue': 'primary'}
    for mode in ('light', 'dark'):
        scheme = schemes[mode] if mode in schemes else {role: values[mode] for role, values in schemes.items()}
        palette = {}
        for key, role in mapping.items():
            fallback = scheme.get('surface', scheme['background']) if key in {'surface', 'elevated'} else scheme['primary']
            palette[key] = scheme.get(role, fallback)
        palettes[mode] = palette
    return palettes


def flex_document(wallpaper, engine='builtin', accent=None):
    wallpaper = Path(wallpaper).expanduser().resolve(strict=True)
    if engine not in {'builtin', 'matugen'}:
        raise ValueError('Choose built-in extraction or Matugen.')
    if accent and not re.fullmatch(r'#[0-9a-fA-F]{6}', accent):
        raise ValueError('Choose a #RRGGBB accent.')
    starter = wallpaper in (FLEX_STARTER_DARK, FLEX_STARTER_LIGHT)
    if starter:
        wallpaper = FLEX_STARTER_DARK
    palettes = seed_palettes(accent or wallpaper_seed(wallpaper)) if engine == 'builtin' else matugen_palettes(wallpaper, accent)
    document = {'schema': 1, 'id': 'flex', 'name': 'Flex', 'source': {'author': 'Local palette generator',
                'license': 'User-supplied wallpaper; retain original rights', 'wallpaper': str(wallpaper), 'engine': engine}, 'palettes': palettes}
    if starter:
        document['source'].update(starter=True, license='Bundled Flex starter artwork; release license undecided')
    return validate(document)


def compile_theme(document, wallpaper, destination):
    """Write a new directory only. Callers publish after all validation succeeds."""
    validate(document)
    from PIL import Image, ImageOps
    wallpaper = Path(wallpaper).expanduser().resolve(strict=True)
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=False)
    try:
        if document['id'] == 'flex' and document['source'].get('starter') is True:
            if wallpaper not in (FLEX_STARTER_DARK, FLEX_STARTER_LIGHT):
                raise ValueError('Choose a bundled Flex starter wallpaper.')
            shutil.copyfile(FLEX_STARTER_DARK, destination / 'wp.png')
            shutil.copyfile(FLEX_STARTER_LIGHT, destination / 'wp-light.png')
        else:
            with Image.open(wallpaper) as image:
                ImageOps.exif_transpose(image).convert('RGB').save(destination / 'wp.png')
        (destination / 'theme.json').write_text(json.dumps(document, indent=2) + '\n')
        for mode, p in document['palettes'].items():
            suffix = '-light' if mode == 'light' else ''
            (destination / f'palette{suffix}.toml').write_text('[styling.palette]\n' + ''.join(f'{role} = "{p[role]}"\n' for role in ROLES))
            (destination / f'hyprland{suffix}.lua').write_text(
                '-- Generated from theme.json\n'
                'hl.config({ general = { col = {\n'
                f'    active_border = "rgb({p["primary"][1:]})",\n'
                f'    inactive_border = "rgb({p["elevated"][1:]})",\n'
                '} } })\n')
            terminal = ['foreground ' + p['fg'], 'background ' + p['bg'], 'selection_foreground ' + p['bg'],
                        'selection_background ' + p['fg'], 'cursor ' + p['primary'], 'url_color ' + p['primary']]
            ansi = [p[key] for key in ('surface', 'red', 'green', 'yellow', 'blue', 'primary', 'blue', 'fg')]
            terminal += [f'color{i} {value}' for i, value in enumerate(ansi + ansi)]
            (destination / f'kittycolors{suffix}.conf').write_text('\n'.join(terminal) + '\n')
            (destination / f'rofi_theme{suffix}.rasi').write_text('* {\n' + ''.join(f'    {key}: {p[role]};\n' for key, role in
                [('bg-main', 'bg'), ('bg-input', 'surface'), ('fg-main', 'fg'), ('fg-alt', 'fg-muted'), ('dark-purple', 'primary'), ('light-purple', 'blue'), ('deep-purple', 'primary'), ('accent-glow', 'elevated')]) + '}\n')
    except Exception:
        shutil.rmtree(destination)
        raise
    return destination


def install_theme(document, wallpaper, state=STATE):
    """Publish a compiled local theme with rollback. Built-in source stays intact."""
    validate(document)
    if document['id'] in BUILTINS or document['id'] in LEGACY_THEME_ALIASES:
        raise ValueError('Choose an ID different from a built-in theme.')
    state = Path(state)
    if state.is_symlink():
        raise ValueError('Theme state must be a real directory.')
    state.mkdir(parents=True, exist_ok=True)
    marker = state / '.managed-by-kanso'
    if marker.is_symlink() or (marker.exists() and not marker.is_file()):
        raise ValueError('Theme state has an invalid ownership marker.')
    if not marker.exists():
        if any(state.iterdir()):
            raise ValueError('Refusing an unmarked, nonempty theme state directory.')
        marker.write_text('This directory is managed by kanso.\n')
    root = state / 'themes'
    if root.is_symlink():
        raise ValueError('Local theme storage must be a real directory.')
    root.mkdir(parents=True, exist_ok=True)
    with (root / '.compile.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with tempfile.TemporaryDirectory(prefix='.compile-', dir=root) as temporary:
            staged = compile_theme(document, wallpaper, Path(temporary) / 'theme')
            target = root / document['id']
            previous = Path(temporary) / 'previous'
            if target.is_symlink() or (target.exists() and not target.is_dir()):
                raise ValueError('The theme destination must be a real directory.')
            if target.exists():
                # Generated directories are replaceable only while all contents are
                # recognized compiler outputs; retain unrelated user files.
                installed = list(target.iterdir())
                manifest = target / 'theme.json'
                if manifest not in installed or any(path.is_symlink() or not path.is_file() for path in installed):
                    raise ValueError('The installed theme contains additional or missing files. Preserve them before replacing it.')
                existing = validate(json.loads(manifest.read_text()))
                if existing['id'] != document['id']:
                    raise ValueError('The installed theme has a different identity.')
                expected = {path.name for path in staged.iterdir()}
                if existing['id'] == 'flex':
                    expected.discard('wp-light.png')
                    if existing['source'].get('starter') is True:
                        expected.add('wp-light.png')
                if {path.name for path in installed} != expected:
                    raise ValueError('The installed theme contains additional or missing files. Preserve them before replacing it.')
                target.rename(previous)
            try:
                staged.rename(target)
            except OSError:
                if previous.exists():
                    previous.rename(target)
                raise
    return target


def normalize_theme_id(name):
    return LEGACY_THEME_ALIASES.get(name, name)


def theme_directory(name, state=STATE, repo=REPO):
    identifier(name)
    name = normalize_theme_id(name)
    path = kanso_paths.themes_dir(repo=repo) / name if name in BUILTINS else state / 'themes' / name
    if not path.is_dir():
        raise ValueError('Create Flex from a wallpaper first.' if name == 'flex' else 'This theme is not installed.')
    if name not in BUILTINS:
        validate(json.loads((path / 'theme.json').read_text()))
    return path


def theme_wallpaper(directory: Path, mode: str) -> Path | None:
    for stem in (f"wp-{mode}", "wp"):
        for suffix in (".png", ".jpg"):
            candidate = directory / (stem + suffix)
            if candidate.is_file():
                return candidate
    return None


def catalog(state=STATE, repo=REPO):
    themes_root = kanso_paths.themes_dir(repo=repo)
    result = {key: {'name': value, 'path': themes_root / key} for key, value in BUILTINS.items() if key != 'liquid_glass'}
    for path in sorted((state / 'themes').glob('*/theme.json')):
        try:
            document = validate(json.loads(path.read_text()))
            if document['id'] != path.parent.name or document['id'] in BUILTINS or document['id'] in LEGACY_THEME_ALIASES:
                continue
            result[document['id']] = {'name': document['name'], 'path': path.parent}
        except (ValueError, OSError):
            continue
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    locate = commands.add_parser('locate'); locate.add_argument('theme')
    check = commands.add_parser('validate'); check.add_argument('document', type=Path)
    build = commands.add_parser('compile'); build.add_argument('document', type=Path); build.add_argument('wallpaper', type=Path); build.add_argument('destination', type=Path)
    install = commands.add_parser('install'); install.add_argument('document', type=Path); install.add_argument('wallpaper', type=Path)
    flex = commands.add_parser('flex'); flex.add_argument('wallpaper', type=Path); flex.add_argument('--engine', choices=('builtin', 'matugen'), default='builtin'); flex.add_argument('--accent')
    args = parser.parse_args()
    try:
        if args.action == 'locate':
            print(theme_directory(args.theme))
        elif args.action == 'flex':
            print(install_theme(flex_document(args.wallpaper, args.engine, args.accent), args.wallpaper))
        else:
            document = validate(json.loads(args.document.read_text()))
            if args.action == 'compile':
                print(compile_theme(document, args.wallpaper, args.destination))
            elif args.action == 'install':
                print(install_theme(document, args.wallpaper))
            else:
                print('Both palettes and provenance are valid.')
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as error:
        parser.exit(1, str(error) + '\n')


if __name__ == '__main__':
    main()
