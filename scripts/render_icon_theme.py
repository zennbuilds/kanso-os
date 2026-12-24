#!/usr/bin/env python3
"""Deterministic OS-wide SVG icon theme compiler (runtime WhiteSur tinting + Dot overrides/shell)."""
from __future__ import annotations

import argparse
import colorsys
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import tomllib
import xml.etree.ElementTree as ET

import kanso_paths

REPO = kanso_paths.share_root()
SRC_DIR = kanso_paths.dot_icons_src_dir()
STATE = Path(os.environ.get('XDG_STATE_HOME') or (Path.home() / '.local/state')) / 'kanso'
XDG_DATA_HOME = Path(os.environ.get('XDG_DATA_HOME') or (Path.home() / '.local/share'))
SYSTEM_WHITESUR_DIRS = (
    Path('/usr/share/icons/WhiteSur'),
    Path.home() / '.local/share/icons/WhiteSur',
)

HEX_RE = re.compile(r'^#[0-9a-fA-F]{6}$')
# Keep `#` as the leading literal so CPython's fast BMH substring scanner skips base64 payloads;
# url(#id) / href="#id" guards are checked in O(1) inside the match callback.
SVG_HEX_RE = re.compile(r'#([0-9a-fA-F]{6}|[0-9a-fA-F]{3})\b')
TOKEN_RE = re.compile(r'\{\{[A-Z0-9_]+\}\}')

WHITESUR_CATEGORY_SOURCES = (
    ('apps', ('apps/scalable',)),
    ('places', ('places/scalable',)),
    ('categories', ('categories/scalable', 'categories/32')),
    ('mimetypes', ('mimes/scalable', 'mimetypes/scalable')),
    ('devices', ('devices/scalable',)),
)

VALID_MODES = ('match_theme', 'monochrome', 'custom', 'whitesur')
VALID_SHAPES = ('auto', 'circle', 'squircle')
DEFAULTS = {
    'mode': 'match_theme',
    'tint_color': '#7aa8ff',
    'shape': 'auto',
}

CURATED_SWATCHES = (
    ('Cobalt', '#2563eb'),
    ('Royal Purple', '#7c3aed'),
    ('Emerald', '#10b981'),
    ('Crimson', '#e11d48'),
    ('Amber', '#f59e0b'),
    ('Slate', '#64748b'),
    ('Rose', '#ec4899'),
    ('Cyan', '#06b6d4'),
)

PLATE_CIRCLE = (
    '  <circle cx="32" cy="32" r="28" fill="{{PLATE_BG}}" '
    'stroke="{{PLATE_RIM}}" stroke-width="1.4"/>'
)
# Matches BigSur/WhiteSur 56x56 rx=13 plate grid so custom overrides sit flush beside WhiteSur icons.
PLATE_SQUIRCLE = (
    '  <rect x="4" y="4" width="56" height="56" rx="13" ry="13" '
    'fill="{{PLATE_BG}}" stroke="{{PLATE_RIM}}" stroke-width="1.2"/>'
)

SPECTRUM_ROLE_MAP = {
    'iris': 'primary',
    'sky': 'blue',
    'mint': 'green',
    'coral': 'red',
    'butter': 'yellow',
}

# Curated pastel hue anchors (normalized [0, 1]) for dot_spectrum dynamic icon remapping:
# coral, butter, mint, sky, iris.
SPECTRUM_HUE_ANCHORS = (0.0, 0.125, 0.42, 0.58, 0.72)


def validate_icon_style(style: dict | None) -> dict[str, str]:
    raw = style if isinstance(style, dict) else {}
    mode = raw.get('mode', DEFAULTS['mode'])
    tint = raw.get('tint_color', DEFAULTS['tint_color'])
    shape = raw.get('shape', DEFAULTS['shape'])
    if mode not in VALID_MODES:
        raise ValueError(f'Unsupported icon style mode: {mode!r}')
    if not isinstance(tint, str) or not HEX_RE.fullmatch(tint):
        raise ValueError(f'Icon tint color must be #RRGGBB: {tint!r}')
    if shape not in VALID_SHAPES:
        raise ValueError(f'Unsupported icon shape: {shape!r}')
    return {'mode': mode, 'tint_color': tint.lower(), 'shape': shape}


def detect_whitesur_dir() -> Path | None:
    for candidate in SYSTEM_WHITESUR_DIRS:
        if (candidate / 'apps/scalable').is_dir():
            return candidate
    return None


def _hex_to_rgb(hex_color: str) -> tuple[float, float, float]:
    c = hex_color.lstrip('#')
    if len(c) == 3:
        c = ''.join(ch * 2 for ch in c)
    return (int(c[0:2], 16) / 255.0, int(c[2:4], 16) / 255.0, int(c[4:6], 16) / 255.0)


def _hls_hex(h: float, l: float, s: float) -> str:
    r, g, b = colorsys.hls_to_rgb(h % 1.0, max(0.0, min(1.0, l)), max(0.0, min(1.0, s)))
    return f'#{round(r * 255):02x}{round(g * 255):02x}{round(b * 255):02x}'


def _mix_hex(a: str, b: str, t: float) -> str:
    ra, ga, ba = _hex_to_rgb(a)
    rb, gb, bb = _hex_to_rgb(b)
    r = max(0.0, min(1.0, ra + (rb - ra) * t))
    g = max(0.0, min(1.0, ga + (gb - ga) * t))
    bl = max(0.0, min(1.0, ba + (bb - ba) * t))
    return f'#{round(r * 255):02x}{round(g * 255):02x}{round(bl * 255):02x}'


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def _scurve(x: float, k: float = 6.0, mid: float = 0.46) -> float:
    """Normalized sigmoidal contrast stretch that pulls dark plates deeper and brightens glyphs."""
    s0 = 1.0 / (1.0 + math.exp(k * mid))
    s1 = 1.0 / (1.0 + math.exp(-k * (1.0 - mid)))
    sx = 1.0 / (1.0 + math.exp(-k * (x - mid)))
    return _clamp((sx - s0) / (s1 - s0), 0.0, 1.0)


def _snap_spectrum_hue(h: float) -> float:
    def dist(a: float, b: float) -> float:
        d = abs(a - b)
        return min(d, 1.0 - d)
    return min(SPECTRUM_HUE_ANCHORS, key=lambda anchor: dist(h, anchor))


def _tinted_ramp(seed_hex: str, appearance: str) -> dict[str, str]:
    r, g, b = _hex_to_rgb(seed_hex)
    h, _l, s = colorsys.rgb_to_hls(r, g, b)
    achromatic = s < 0.08
    if appearance == 'dark':
        sat_bg = s if achromatic else _clamp(s, 0.35, 0.70)
        sat_rim = s if achromatic else _clamp(s * 0.72, 0.24, 0.46)
        sat_l1 = s if achromatic else _clamp(s * 0.58, 0.20, 0.36)
        sat_l2 = s if achromatic else _clamp(s * 0.50, 0.18, 0.32)
        sat_l3 = s if achromatic else _clamp(s * 0.42, 0.14, 0.26)
        sat_acc = s if achromatic else _clamp(s, 0.55, 0.78)
        return {
            'PLATE_BG': _hls_hex(h, 0.16, sat_bg),
            'PLATE_RIM': _hls_hex(h, 0.42, sat_rim),
            'LAYER_1': _hls_hex(h, 0.34, sat_l1),
            'LAYER_2': _hls_hex(h, 0.56, sat_l2),
            'LAYER_3': _hls_hex(h, 0.84, sat_l3),
            'ACCENT': _hls_hex(h, 0.72, sat_acc),
        }
    sat_bg = s if achromatic else _clamp(s * 0.50, 0.20, 0.32)
    sat_rim = s if achromatic else _clamp(s * 0.62, 0.26, 0.40)
    sat_l1 = s if achromatic else _clamp(s * 0.65, 0.28, 0.44)
    sat_l2 = s if achromatic else _clamp(s * 0.75, 0.36, 0.54)
    sat_l3 = s if achromatic else _clamp(s * 0.82, 0.42, 0.62)
    sat_acc = s if achromatic else _clamp(s, 0.60, 0.80)
    return {
        'PLATE_BG': _hls_hex(h, 0.92, sat_bg),
        'PLATE_RIM': _hls_hex(h, 0.76, sat_rim),
        'LAYER_1': _hls_hex(h, 0.68, sat_l1),
        'LAYER_2': _hls_hex(h, 0.48, sat_l2),
        'LAYER_3': _hls_hex(h, 0.24, sat_l3),
        'ACCENT': _hls_hex(h, 0.44, sat_acc),
    }


def resolve_shape(shape: str, theme_id: str, *, using_whitesur: bool = False) -> str:
    if shape == 'circle':
        return 'circle'
    if shape == 'squircle':
        return 'squircle'
    # WhiteSur icons are authored as BigSur squircles and should not be circle-cropped.
    if using_whitesur:
        return 'squircle'
    return 'circle' if theme_id in {'dot_mono', 'dot_spectrum'} else 'squircle'


def derive_icon_tokens(
    *,
    mode: str,
    appearance: str,
    theme_id: str,
    palette: dict[str, str],
    tint_color: str = '#7aa8ff',
    spectrum_role: str | None = None,
    is_shell: bool = False,
) -> dict[str, str]:
    """Derive the 6 semantic SVG color tokens deterministically."""
    if appearance not in {'dark', 'light'}:
        raise ValueError(f'Invalid appearance: {appearance!r}')

    if mode == 'monochrome':
        if appearance == 'dark':
            return {
                'PLATE_BG': '#111216',
                'PLATE_RIM': '#424652',
                'LAYER_1': '#6c7080',
                'LAYER_2': '#c4c8d4',
                'LAYER_3': '#fafafc',
                'ACCENT': '#fafafc',
            }
        return {
            'PLATE_BG': '#ffffff',
            'PLATE_RIM': '#bfc4d0',
            'LAYER_1': '#a4a9b8',
            'LAYER_2': '#424654',
            'LAYER_3': '#0b0c10',
            'ACCENT': '#0b0c10',
        }

    if mode == 'custom':
        tokens = _tinted_ramp(tint_color, appearance)
        if is_shell:
            tokens['LAYER_3'] = _mix_hex(palette.get('fg', tokens['LAYER_3']), tokens['LAYER_3'], 0.45)
            tokens['LAYER_2'] = _mix_hex(palette.get('fg-muted', tokens['LAYER_2']), tokens['LAYER_2'], 0.45)
        return tokens

    # match_theme
    if theme_id == 'dot_mono':
        if appearance == 'dark':
            return {
                'PLATE_BG': '#111216',
                'PLATE_RIM': '#424652',
                'LAYER_1': '#6a6e7e',
                'LAYER_2': '#c4c8d4',
                'LAYER_3': '#fafafc',
                'ACCENT': palette.get('red', '#e02424'),
            }
        return {
            'PLATE_BG': '#ffffff',
            'PLATE_RIM': '#bfc4d0',
            'LAYER_1': '#9ea3b2',
            'LAYER_2': '#3e4250',
            'LAYER_3': '#0b0c10',
            'ACCENT': palette.get('red', '#c9181f'),
        }

    if theme_id == 'dot_spectrum':
        role_key = SPECTRUM_ROLE_MAP.get(spectrum_role or 'iris', 'primary')
        role_hex = palette.get(role_key, palette.get('primary', '#b89eff'))
        plate_bg = palette.get('surface', '#161820' if appearance == 'dark' else '#ffffff')
        if is_shell:
            return {
                'PLATE_BG': plate_bg,
                'PLATE_RIM': role_hex,
                'LAYER_1': _mix_hex(plate_bg, role_hex, 0.35),
                'LAYER_2': _mix_hex(palette.get('fg-muted', '#a7abbc'), role_hex, 0.55),
                # Every shell glyph wears its own spectrum hue (the Hyprland border colors), softened toward
                # the muted ink so the bar stays calm instead of mixing white, blue and coral icons.
                'LAYER_3': palette.get('fg', '#f5f6fa')
                if spectrum_role == 'neutral'
                else _mix_hex(role_hex, palette.get('fg-muted', '#a7abbc'), 0.2),
                'ACCENT': palette.get('red', '#ff9494' if appearance == 'dark' else '#c43e52'),
            }
        if appearance == 'dark':
            return {
                'PLATE_BG': _mix_hex(plate_bg, role_hex, 0.14),
                'PLATE_RIM': _mix_hex('#2f3342', role_hex, 0.45),
                'LAYER_1': _mix_hex(plate_bg, role_hex, 0.36),
                'LAYER_2': _mix_hex(plate_bg, role_hex, 0.66),
                'LAYER_3': _mix_hex(role_hex, '#f5f6fa', 0.24),
                'ACCENT': role_hex,
            }
        return {
            'PLATE_BG': _mix_hex('#ffffff', role_hex, 0.10),
            'PLATE_RIM': _mix_hex('#cfd3e0', role_hex, 0.36),
            'LAYER_1': _mix_hex('#ffffff', role_hex, 0.28),
            'LAYER_2': _mix_hex('#ffffff', role_hex, 0.62),
            'LAYER_3': _mix_hex(role_hex, '#14151c', 0.16),
            'ACCENT': role_hex,
        }

    seed = palette.get('primary', '#7aa8ff')
    tokens = _tinted_ramp(seed, appearance)
    if is_shell:
        tokens['LAYER_3'] = palette.get('fg', tokens['LAYER_3'])
        tokens['LAYER_2'] = palette.get('fg-muted', tokens['LAYER_2'])
    return tokens


def _make_svg_recolorer(
    *,
    mode: str,
    appearance: str,
    theme_id: str,
    palette: dict[str, str],
    tint_color: str,
):
    """Build a fast cached color remapper for runtime tinting of installed WhiteSur SVGs."""
    seed = tint_color if mode == 'custom' else palette.get('primary', tint_color)
    tr, tg, tb = _hex_to_rgb(seed)
    th, _, ts = colorsys.rgb_to_hls(tr, tg, tb)
    achromatic_seed = ts < 0.08
    cache: dict[str, str] = {}

    is_mono = mode == 'monochrome' or (mode == 'match_theme' and theme_id == 'dot_mono')
    is_spectrum = mode == 'match_theme' and theme_id == 'dot_spectrum'

    def replace(match: re.Match[str]) -> str:
        start = match.start()
        if start >= 4 and match.string.endswith(('url(', 'href="'), 0, start):
            return match.group(0)
        raw = match.group(1)
        cached = cache.get(raw)
        if cached is not None:
            return cached
        r, g, b = _hex_to_rgb(raw)
        # Preserve near-black shadow/mask stops untouched.
        if r < 0.02 and g < 0.02 and b < 0.02:
            out = '#' + raw
            cache[raw] = out
            return out
        lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
        if is_mono:
            if appearance == 'dark':
                l_out = 0.07 + _scurve(lum, k=6.2, mid=0.46) * 0.91
            else:
                l_out = 0.05 + _scurve(lum, k=6.0, mid=0.52) * 0.92
            out = _hls_hex(0.66 if appearance == 'dark' else 0.62, l_out, 0.02)
        elif is_spectrum:
            h, _l, s = colorsys.rgb_to_hls(r, g, b)
            c = _scurve(lum, k=5.2, mid=0.46)
            if s < 0.12:
                l_out = (0.08 + c * 0.90) if appearance == 'dark' else (0.07 + c * 0.90)
                out = _hls_hex(0.66, l_out, 0.03)
            else:
                sh = _snap_spectrum_hue(h)
                if appearance == 'dark':
                    l_out = 0.18 + c * 0.72
                    s_out = _clamp(s * 0.84, 0.44, 0.78)
                else:
                    l_out = 0.18 + c * 0.70
                    s_out = _clamp(s * 0.80, 0.40, 0.74)
                out = _hls_hex(sh, l_out, s_out)
        else:
            c = _scurve(lum, k=5.4, mid=0.46)
            if appearance == 'dark':
                l_out = 0.09 + c * 0.88
                s_out = ts if achromatic_seed else _clamp(ts * (1.05 - 0.82 * (c ** 1.6)), 0.14, 0.86)
            else:
                l_out = 0.11 + c * 0.85
                s_out = ts if achromatic_seed else _clamp(ts * (1.00 - 0.75 * (c ** 1.6)), 0.14, 0.82)
            out = _hls_hex(th, l_out, s_out)
        cache[raw] = out
        return out

    return replace


def render_svg_template(template: str, tokens: dict[str, str], plate_shape: str | None) -> str:
    text = template
    if plate_shape is not None:
        plate = PLATE_CIRCLE if plate_shape == 'circle' else PLATE_SQUIRCLE
        text = text.replace('  <!--PLATE-->', plate).replace('<!--PLATE-->', plate)
    for key, value in tokens.items():
        text = text.replace('{{' + key + '}}', value)
    leftover = TOKEN_RE.findall(text)
    if leftover:
        raise ValueError(f'Unresolved SVG tokens: {sorted(set(leftover))}')
    return text


def active_icon_theme_name(mode: str, appearance: str, theme_id: str = '') -> str:
    if mode == 'whitesur' or (mode == 'match_theme' and theme_id == 'y2k_air'):
        return 'WhiteSur-dark' if appearance == 'dark' else 'WhiteSur-light'
    return 'kanso-custom'


def should_use_custom_shell_icons(mode: str, theme_id: str) -> bool:
    if mode == 'whitesur':
        return False
    # Custom Dot-aesthetic bar icons belong strictly to the Dot theme family;
    # Sea Glass, Y2K, Catppuccin, and other themes keep their crisp rounded Y2K/Fluent bar icons.
    return theme_id in {'dot_mono', 'dot_spectrum'}


def _ensure_xdg_symlink(compiled_dir: Path, xdg_data_home: Path) -> Path:
    icons_root = xdg_data_home / 'icons'
    icons_root.mkdir(parents=True, exist_ok=True)
    link_path = icons_root / 'kanso-custom'
    if link_path.is_symlink():
        if os.readlink(link_path) != str(compiled_dir):
            link_path.unlink()
            link_path.symlink_to(compiled_dir)
    elif not link_path.exists():
        link_path.symlink_to(compiled_dir)
    return link_path


def ensure_existing_pack_link(
    state_dir: Path = STATE,
    xdg_data_home: Path | None = XDG_DATA_HOME,
) -> bool:
    """Link an already-compiled pack into XDG data when the link was lost.

    Theme switches compile the pack and create this link, but a first boot
    restored from an image (or a pruned ``~/.local/share/icons``) can leave
    ``icon-theme=kanso-custom`` pointing at a pack GTK cannot find, which
    renders missing-image glyphs across Settings. Healing here is a cheap
    no-op when the link is already correct.
    """
    if xdg_data_home is None:
        return False
    target = Path(state_dir) / 'icons' / 'kanso-custom'
    if not (target / 'index.theme').is_file():
        return False
    link = _ensure_xdg_symlink(target, Path(xdg_data_home))
    return link.exists()


def _index_theme_text(appearance: str) -> str:
    fallback = 'WhiteSur-dark' if appearance == 'dark' else 'WhiteSur-light'
    return (
        '[Icon Theme]\n'
        'Name=Kanso Custom\n'
        'Comment=Dynamically tinted OS icon pack\n'
        f'Inherits={fallback},Adwaita,hicolor\n'
        'FollowsColorScheme=true\n'
        'KDE-Extensions=.svg\n'
        'Directories=scalable/apps,scalable/categories,scalable/places,scalable/mimetypes,scalable/devices\n\n'
        '[scalable/apps]\nSize=64\nMinSize=16\nMaxSize=512\nContext=Applications\nType=Scalable\n\n'
        '[scalable/categories]\nSize=64\nMinSize=16\nMaxSize=512\nContext=Categories\nType=Scalable\n\n'
        '[scalable/places]\nSize=64\nMinSize=16\nMaxSize=512\nContext=Places\nType=Scalable\n\n'
        '[scalable/mimetypes]\nSize=64\nMinSize=16\nMaxSize=512\nContext=MimeTypes\nType=Scalable\n\n'
        '[scalable/devices]\nSize=64\nMinSize=16\nMaxSize=512\nContext=Devices\nType=Scalable\n'
    )


def _compile_whitesur_base(
    whitesur_dir: Path,
    staged: Path,
    recolorer,
) -> tuple[int, int]:
    """Tint locally installed WhiteSur SVGs at runtime without vendoring any WhiteSur files."""
    icon_count = 0
    alias_count = 0
    for category, rel_candidates in WHITESUR_CATEGORY_SOURCES:
        src_cat = next((whitesur_dir / rel for rel in rel_candidates if (whitesur_dir / rel).is_dir()), None)
        if src_cat is None:
            continue
        dst_cat = staged / 'scalable' / category
        dst_cat.mkdir(parents=True, exist_ok=True)
        for entry in os.scandir(src_cat):
            if entry.is_symlink():
                target = os.readlink(entry.path)
                # Preserve sibling symlinks directly; resolve cross-directory relative symlinks cleanly.
                if '/' not in target:
                    os.symlink(target, dst_cat / entry.name)
                    alias_count += 1
                else:
                    resolved = Path(entry.path).resolve()
                    if resolved.is_file() and resolved.suffix == '.svg':
                        text = resolved.read_text(encoding='utf-8', errors='ignore')
                        (dst_cat / entry.name).write_text(SVG_HEX_RE.sub(recolorer, text), encoding='utf-8')
                        icon_count += 1
            elif entry.name.endswith('.svg') and entry.is_file():
                with open(entry.path, 'r', encoding='utf-8', errors='ignore') as handle:
                    text = handle.read()
                with open(dst_cat / entry.name, 'w', encoding='utf-8') as handle:
                    handle.write(SVG_HEX_RE.sub(recolorer, text))
                icon_count += 1
    return icon_count, alias_count


MAX_CACHED_PACKS = 8
CACHE_SCHEMA_VERSION = 'v4'


def _dir_fingerprint(path: Path) -> str:
    try:
        st = path.stat()
        return f'{st.st_mtime_ns}:{st.st_size}'
    except OSError:
        return 'missing'


def _compute_cache_key(
    *,
    style: dict[str, str],
    appearance: str,
    theme_id: str,
    palette: dict[str, str],
    plate_shape: str,
    src_dir: Path,
    resolved_base: Path | None,
    xdg_data_home: Path | None,
) -> str:
    h = hashlib.sha256()
    payload = {
        'v': CACHE_SCHEMA_VERSION,
        'mode': style['mode'],
        'appearance': appearance,
        'theme_id': theme_id,
        'tint_color': style['tint_color'],
        'shape': plate_shape,
        'palette': sorted((str(k), str(v)) for k, v in palette.items()),
        'src': _dir_fingerprint(src_dir / 'manifest.json'),
        'base': str(resolved_base) if resolved_base else None,
        'base_fp': (
            [
                _dir_fingerprint(resolved_base / 'index.theme'),
                *[_dir_fingerprint(resolved_base / rel) for _, rels in WHITESUR_CATEGORY_SOURCES for rel in rels],
            ]
            if resolved_base
            else []
        ),
        'hicolor_fp': (
            _dir_fingerprint(Path(xdg_data_home) / 'icons/hicolor/scalable/apps')
            if xdg_data_home is not None
            else 'none'
        ),
    }
    h.update(json.dumps(payload, sort_keys=True).encode('utf-8'))
    return h.hexdigest()[:20]


def _atomic_point_symlink(link_path: Path, relative_target: str) -> None:
    tmp_link = link_path.parent / f'.{link_path.name}.{os.getpid()}.tmp'
    if tmp_link.is_symlink() or tmp_link.exists():
        tmp_link.unlink()
    tmp_link.symlink_to(relative_target)
    if link_path.exists() and not link_path.is_symlink():
        old_dir = link_path.parent / f'.{link_path.name}.old.{os.getpid()}'
        link_path.rename(old_dir)
        os.replace(tmp_link, link_path)
        shutil.rmtree(old_dir, ignore_errors=True)
    else:
        os.replace(tmp_link, link_path)


def _prune_icon_cache(cache_root: Path, keep_name: str, limit: int = MAX_CACHED_PACKS) -> None:
    if not cache_root.is_dir():
        return
    entries: list[tuple[int, Path]] = []
    for child in cache_root.iterdir():
        if child.name == keep_name or child.name.startswith('.') or not child.is_dir():
            continue
        try:
            entries.append((child.stat().st_mtime_ns, child))
        except OSError:
            continue
    entries.sort(key=lambda item: item[0], reverse=True)
    for _, stale in entries[max(0, limit - 1):]:
        shutil.rmtree(stale, ignore_errors=True)


def refresh_kde_icons() -> None:
    """Drop stale pixmaps and notify KDE apps after publishing the active icon pack."""
    cache_dir = Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache')
    try:
        (cache_dir / 'icon-cache.kcache').unlink(missing_ok=True)
    except OSError:
        pass

    # KIconLoader::emitChange(KIconLoader::Desktop) refreshes in-process caches.
    try:
        subprocess.run(
            ['gdbus', 'emit', '--session', '--object-path', '/KIconLoader',
             '--signal', 'org.kde.KIconLoader.iconChanged', 'int32 0'],
            check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


def compile_icon_theme(
    *,
    mode: str,
    appearance: str,
    theme_id: str,
    palette: dict[str, str],
    tint_color: str = '#7aa8ff',
    shape: str = 'auto',
    state_dir: Path = STATE,
    xdg_data_home: Path | None = XDG_DATA_HOME,
    src_dir: Path = SRC_DIR,
    base_icon_dir: Path | None | str = 'auto',
    validate_xml: bool = False,
    update_cache: bool = False,
) -> dict[str, object]:
    """Compile the OS icon theme atomically into <state_dir>/icons/kanso-custom.

    When WhiteSur is installed locally and shape != 'circle', dynamically tints
    all installed WhiteSur SVGs in their native BigSur squircle geometry and
    overlays our original override SVGs (e.g. file manager, books) + custom
    shell bar glyphs. When WhiteSur is absent or shape == 'circle', compiles
    directly from our self-contained canonical SVG set in assets/icons/kanso-dot-src/.
    Compiled packs are LRU-cached under <state_dir>/icons/cache/ so revisiting
    a recent theme/tint flips the active symlink instantaneously.
    """
    t0 = time.perf_counter()
    style = validate_icon_style({'mode': mode, 'tint_color': tint_color, 'shape': shape})
    if appearance not in {'dark', 'light'}:
        raise ValueError(f'Invalid appearance: {appearance!r}')

    if style['mode'] == 'whitesur':
        return {
            'icon_theme': active_icon_theme_name('whitesur', appearance),
            'shell_dir': '',
            'shape': resolve_shape(style['shape'], theme_id, using_whitesur=True),
            'source': 'whitesur',
            'icon_count': 0,
            'alias_count': 0,
            'cached': False,
            'elapsed_ms': round((time.perf_counter() - t0) * 1000.0, 2),
        }

    if base_icon_dir == 'auto':
        resolved_base = detect_whitesur_dir() if style['shape'] != 'circle' else None
    elif base_icon_dir is None:
        resolved_base = None
    else:
        candidate = Path(base_icon_dir)
        resolved_base = candidate if (candidate / 'apps/scalable').is_dir() else None

    using_whitesur = resolved_base is not None
    plate_shape = resolve_shape(style['shape'], theme_id, using_whitesur=using_whitesur)

    icons_state_root = Path(state_dir) / 'icons'
    cache_root = icons_state_root / 'cache'
    cache_root.mkdir(parents=True, exist_ok=True)
    target = icons_state_root / 'kanso-custom'

    cache_key = _compute_cache_key(
        style=style,
        appearance=appearance,
        theme_id=theme_id,
        palette=palette,
        plate_shape=plate_shape,
        src_dir=src_dir,
        resolved_base=resolved_base,
        xdg_data_home=xdg_data_home,
    )
    cached_pack = cache_root / cache_key
    cached_meta_path = cached_pack / 'build-meta.json'
    if not validate_xml and cached_pack.is_dir() and (cached_pack / 'index.theme').is_file() and cached_meta_path.is_file():
        try:
            meta = json.loads(cached_meta_path.read_text(encoding='utf-8'))
            _atomic_point_symlink(target, f'cache/{cache_key}')
            os.utime(cached_pack, None)
            if xdg_data_home is not None:
                _ensure_xdg_symlink(target, Path(xdg_data_home))
                os.utime(Path(xdg_data_home) / 'icons', None)
            if update_cache and not (cached_pack / 'icon-theme.cache').is_file():
                for tool in ('gtk4-update-icon-cache', 'gtk-update-icon-cache'):
                    if shutil.which(tool):
                        subprocess.run(
                            [tool, '--force', '--quiet', str(cached_pack)],
                            check=False,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        )
                        break
            shell_dir = str(target / 'shell') if should_use_custom_shell_icons(style['mode'], theme_id) else ''
            return {
                'icon_theme': 'kanso-custom',
                'compiled_dir': str(target),
                'shell_dir': shell_dir,
                'shape': plate_shape,
                'source': str(meta.get('source', 'whitesur-tinted' if using_whitesur else 'kanso-dot-src')),
                'icon_count': int(meta.get('icon_count', 0)),
                'alias_count': int(meta.get('alias_count', 0)),
                'cached': True,
                'elapsed_ms': round((time.perf_counter() - t0) * 1000.0, 2),
            }
        except (OSError, ValueError, json.JSONDecodeError):
            shutil.rmtree(cached_pack, ignore_errors=True)

    manifest = json.loads((src_dir / 'manifest.json').read_text(encoding='utf-8'))
    icons_meta: dict[str, dict] = manifest['icons']

    staged_parent = Path(tempfile.mkdtemp(prefix='.kanso-icons-', dir=cache_root))
    staged = staged_parent / cache_key

    icon_count = 0
    alias_count = 0
    try:
        for sub in ('scalable/apps', 'scalable/categories', 'scalable/places', 'scalable/mimetypes', 'scalable/devices', 'shell'):
            (staged / sub).mkdir(parents=True, exist_ok=True)

        (staged / 'index.theme').write_text(_index_theme_text(appearance), encoding='utf-8')

        if using_whitesur and resolved_base is not None:
            recolorer = _make_svg_recolorer(
                mode=style['mode'],
                appearance=appearance,
                theme_id=theme_id,
                palette=palette,
                tint_color=style['tint_color'],
            )
            ws_icons, ws_aliases = _compile_whitesur_base(resolved_base, staged, recolorer)
            icon_count += ws_icons
            alias_count += ws_aliases
            # Also dynamically tint user-installed SVGs in hicolor/scalable/apps when missing from WhiteSur.
            if xdg_data_home is not None:
                user_hicolor_apps = Path(xdg_data_home) / 'icons/hicolor/scalable/apps'
                if user_hicolor_apps.is_dir():
                    dst_apps = staged / 'scalable/apps'
                    for entry in os.scandir(user_hicolor_apps):
                        if not entry.name.endswith('.svg'):
                            continue
                        dst = dst_apps / entry.name
                        if dst.exists() or dst.is_symlink():
                            continue
                        resolved = Path(entry.path).resolve()
                        if resolved.is_file():
                            text = resolved.read_text(encoding='utf-8', errors='ignore')
                            fg_hex = palette.get('fg') or ('#fafafc' if appearance == 'dark' else '#111216')
                            text = text.replace('currentColor', fg_hex)
                            dst.write_text(SVG_HEX_RE.sub(recolorer, text), encoding='utf-8')
                            icon_count += 1

        for _rel_key, entry in icons_meta.items():
            category = entry['category']
            name = entry['name']
            is_shell = category == 'shell'
            is_override = bool(entry.get('override_whitesur', False))

            # When WhiteSur is active, emit all shell bar icons + explicit custom overrides
            # (and fill any missing app/category/place icons not present in WhiteSur).
            if using_whitesur and not is_shell and not is_override:
                existing = staged / 'scalable' / category / f'{name}.svg'
                if existing.exists() or existing.is_symlink():
                    continue

            role = entry.get('spectrum_role')
            if is_shell and entry.get('name', '').startswith(('battery', 'charge')):
                role = 'neutral'  # battery glyphs stay white like the clock
            src_svg = src_dir / category / f'{name}.svg'
            template = src_svg.read_text(encoding='utf-8')

            tokens = derive_icon_tokens(
                mode=style['mode'],
                appearance=appearance,
                theme_id=theme_id,
                palette=palette,
                tint_color=style['tint_color'],
                spectrum_role=role,
                is_shell=is_shell,
            )
            rendered = render_svg_template(template, tokens, None if is_shell else plate_shape)
            if validate_xml:
                ET.fromstring(rendered)

            if is_shell:
                # Keep custom Dot shell SVGs strictly under shell/ (loaded as direct FileIcon
                # only for Dot themes) so GTK4's -symbolic recolorer never shadows or distorts
                # assets/shell/icons/kanso-*-symbolic.svg emblems across themes.
                (staged / 'shell' / f'{name}.svg').write_text(rendered, encoding='utf-8')
            else:
                out_dir = staged / 'scalable' / category
                out_file = out_dir / f'{name}.svg'
                if out_file.is_symlink() or out_file.exists():
                    out_file.unlink()
                out_file.write_text(rendered, encoding='utf-8')
                for alias in entry.get('aliases', []):
                    if not isinstance(alias, str) or '/' in alias or '..' in alias or not alias:
                        continue
                    alias_path = out_dir / f'{alias}.svg'
                    if is_override and (alias_path.is_symlink() or alias_path.exists()):
                        alias_path.unlink()
                    if not alias_path.exists() and not alias_path.is_symlink():
                        alias_path.symlink_to(f'{name}.svg')
                        alias_count += 1
            icon_count += 1

        meta_doc = {
            'mode': style['mode'],
            'appearance': appearance,
            'theme_id': theme_id,
            'tint_color': style['tint_color'],
            'shape': plate_shape,
            'source': 'whitesur-tinted' if using_whitesur else 'kanso-dot-src',
            'icon_count': icon_count,
            'alias_count': alias_count,
            'cache_key': cache_key,
            'compiled_at': int(time.time()),
        }
        (staged / 'build-meta.json').write_text(json.dumps(meta_doc, indent=2) + '\n', encoding='utf-8')

        if update_cache:
            for tool in ('gtk4-update-icon-cache', 'gtk-update-icon-cache'):
                if shutil.which(tool):
                    subprocess.run(
                        [tool, '--force', '--quiet', str(staged)],
                        check=False,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    break

        if cached_pack.exists():
            stale = staged_parent / 'replaced'
            cached_pack.rename(stale)
        staged.rename(cached_pack)
        _atomic_point_symlink(target, f'cache/{cache_key}')
        _prune_icon_cache(cache_root, keep_name=cache_key)
    finally:
        shutil.rmtree(staged_parent, ignore_errors=True)

    os.utime(cached_pack, None)
    if xdg_data_home is not None:
        _ensure_xdg_symlink(target, Path(xdg_data_home))
        os.utime(Path(xdg_data_home) / 'icons', None)

    shell_dir = str(target / 'shell') if should_use_custom_shell_icons(style['mode'], theme_id) else ''
    return {
        'icon_theme': 'kanso-custom',
        'compiled_dir': str(target),
        'shell_dir': shell_dir,
        'shape': plate_shape,
        'source': 'whitesur-tinted' if using_whitesur else 'kanso-dot-src',
        'icon_count': icon_count,
        'alias_count': alias_count,
        'cached': False,
        'elapsed_ms': round((time.perf_counter() - t0) * 1000.0, 2),
    }


def _load_palette_from_toml(palette_path: Path) -> dict[str, str]:
    with palette_path.open('rb') as handle:
        doc = tomllib.load(handle)
    palette = doc.get('styling', {}).get('palette', {})
    if not isinstance(palette, dict):
        raise ValueError(f'Missing palette in {palette_path}')
    return {k: str(v)[:7] for k, v in palette.items()}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--theme', required=True, help='Active theme ID')
    parser.add_argument('--mode', required=True, choices=('dark', 'light'), help='Appearance mode')
    parser.add_argument('--palette-toml', type=Path, help='Theme palette TOML file')
    parser.add_argument('--palette-json', help='Inline JSON palette dict')
    parser.add_argument('--icon-mode', choices=VALID_MODES, help='Icon style mode')
    parser.add_argument('--tint-color', help='Custom #RRGGBB tint color')
    parser.add_argument('--shape', choices=VALID_SHAPES, help='Icon container plate shape')
    parser.add_argument('--state-dir', type=Path, default=STATE)
    parser.add_argument('--xdg-data-home', type=Path, default=XDG_DATA_HOME)
    parser.add_argument('--no-xdg-link', action='store_true')
    parser.add_argument('--builtin-only', action='store_true', help='Skip system WhiteSur base and compile canonical SVGs only')
    parser.add_argument('--validate-xml', action='store_true')
    parser.add_argument('--update-cache', action='store_true')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)

    if args.palette_json:
        palette = json.loads(args.palette_json)
    elif args.palette_toml:
        palette = _load_palette_from_toml(args.palette_toml)
    else:
        from theme_engine import theme_directory
        tdir = theme_directory(args.theme, state=args.state_dir)
        toml_file = tdir / ('palette-light.toml' if args.mode == 'light' else 'palette.toml')
        palette = _load_palette_from_toml(toml_file)

    icon_style = dict(DEFAULTS)
    if args.icon_mode is None or args.tint_color is None or args.shape is None:
        try:
            from settings_backend import Preferences
            prefs_style = Preferences(args.state_dir, REPO).read().get('appearance', {}).get('icon_style', {})
            if isinstance(prefs_style, dict):
                icon_style.update(prefs_style)
        except Exception:
            pass
    if args.icon_mode is not None:
        icon_style['mode'] = args.icon_mode
    if args.tint_color is not None:
        icon_style['tint_color'] = args.tint_color
    if args.shape is not None:
        icon_style['shape'] = args.shape

    result = compile_icon_theme(
        mode=icon_style['mode'],
        appearance=args.mode,
        theme_id=args.theme,
        palette=palette,
        tint_color=icon_style['tint_color'],
        shape=icon_style['shape'],
        state_dir=args.state_dir,
        xdg_data_home=None if args.no_xdg_link else args.xdg_data_home,
        base_icon_dir=None if args.builtin_only else 'auto',
        validate_xml=args.validate_xml,
        update_cache=args.update_cache,
    )
    if args.json:
        print(json.dumps(result))
    else:
        print(result['icon_theme'])
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
