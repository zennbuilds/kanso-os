"""Render the theme-specific greeter and Hyprlock clocks."""

from __future__ import annotations

import argparse
import datetime as dt
from dataclasses import dataclass
import hashlib
import io
import json
import tempfile
import zipfile
from pathlib import Path

from login_style import CLOCK_HEIGHT, CLOCK_WIDTH


@dataclass(frozen=True)
class ClockFont:
    file: str
    axes: tuple[int, ...]
    height: int
    advance: int = 62
    native_proportions: bool = False


CLOCK_FONTS = {
    'glass': ClockFont('y2k/fonts/manrope/Manrope[wght].ttf', (600,), 96, 68, native_proportions=True),
    'fraunces_ink': ClockFont('cloud/fonts/fraunces/Fraunces[SOFT,WONK,opsz,wght].ttf', (72, 480, 0, 0), 102, 64),
    'nunito': ClockFont('sea_glass/fonts/nunito/Nunito-Variable.ttf', (800,), 92, 66, native_proportions=True),
}
# Previously published Hyprlock files can still call the clock by its old name.
LEGACY_FACES = dict.fromkeys(('jakarta', 'quicksand', 'solid', 'inter_glass', 'fraunces', 'fredoka'), 'nunito')
CACHE_REVISION = 5

# Upright segments with beveled ends. Opposite sides mirror the same geometry.
_TOP_BAR = ((3, 5), (8, 0), (48, 0), (53, 5), (47, 11), (9, 11))
_UPPER_RIGHT = ((53, 8), (56, 11), (56, 44), (51, 49), (45, 43), (45, 16))
_CENTER_BAR = ((5, 50), (11, 44), (45, 44), (51, 50), (45, 56), (11, 56))
SEGMENTS = {
    'a': _TOP_BAR,
    'b': _UPPER_RIGHT,
    'c': tuple((x, 100 - y) for x, y in _UPPER_RIGHT),
    'd': tuple((x, 100 - y) for x, y in _TOP_BAR),
    'e': tuple((56 - x, 100 - y) for x, y in _UPPER_RIGHT),
    'f': tuple((56 - x, y) for x, y in _UPPER_RIGHT),
    'g': _CENTER_BAR,
}
DIGITS = ('abcdef', 'bc', 'abdeg', 'abcdg', 'bcfg', 'acdfg', 'acdefg', 'abc', 'abcdefg', 'abcdfg')


def _segment_mask(time: str):
    from PIL import Image, ImageDraw

    # Render the round dots and diagonal cuts at extra resolution.
    scale = 4
    mask = Image.new('L', (CLOCK_WIDTH * scale, CLOCK_HEIGHT * scale))
    draw = ImageDraw.Draw(mask)
    digit_advance, colon_advance = 64, 28
    x = (CLOCK_WIDTH - 4 * digit_advance - colon_advance) // 2
    y = (CLOCK_HEIGHT - 100) // 2

    for symbol in time:
        if symbol == ':':
            for top in (27, 61):
                draw.ellipse(
                    ((x + 8) * scale, (y + top) * scale, (x + 20) * scale - 1, (y + top + 12) * scale - 1),
                    fill=255,
                )
            x += colon_advance
            continue

        lit = DIGITS[int(symbol)]
        origin = x + 4
        if symbol == '1':
            # Center the vertical stroke ('bc') within the 56px digit cell.
            origin -= (45 + 56 - 56) // 2
        for segment in lit:
            points = SEGMENTS[segment]
            if segment in 'bf' and 'a' not in lit:
                points = tuple((px, round((py - 8) * 49 / 41)) for px, py in points)
            elif segment in 'ce' and 'd' not in lit:
                points = tuple((px, 100 - round((92 - py) * 49 / 41)) for px, py in points)
            draw.polygon([((origin + px) * scale, (y + py) * scale) for px, py in points], fill=255)
        x += digit_advance

    return mask.resize((2 * CLOCK_WIDTH, 2 * CLOCK_HEIGHT), Image.Resampling.LANCZOS)


def _font_source(face: str) -> str | io.BytesIO:
    relative = CLOCK_FONTS[face].file
    for root in (Path(__file__).resolve().parents[1] / 'themes', Path('/usr/share/kanso/themes')):
        path = root / relative
        if path.is_file():
            return str(path)
    try:
        with zipfile.ZipFile(Path(__file__).with_name('clock-fonts.zip')) as archive:
            return io.BytesIO(archive.read(relative))
    except (OSError, KeyError, zipfile.BadZipFile) as error:
        raise OSError(f'Could not load clock font: {relative}') from error


def _clock_mask(time: str, face: str):
    from PIL import Image, ImageDraw, ImageFont

    scale = 2
    mask = Image.new('L', (CLOCK_WIDTH * scale, CLOCK_HEIGHT * scale))
    preset = CLOCK_FONTS[face]
    font = ImageFont.truetype(_font_source(face), 200)
    font.set_variation_by_axes(list(preset.axes))
    advances = [preset.advance * scale] * 5
    advances[2] = 32 * scale
    x = (mask.width - sum(advances)) // 2

    boxes = {digit: font.getbbox(digit, anchor='ls') for digit in '0123456789:'}
    top = min(boxes[digit][1] for digit in '0123456789')
    bottom = max(boxes[digit][3] for digit in '0123456789')
    height_scale = preset.height * scale / (bottom - top)
    widest = max(box[2] - box[0] for box in boxes.values())
    width_scale = min(height_scale, (preset.advance - 6) * scale / widest)
    if preset.native_proportions:
        height_scale = width_scale
    baseline = (mask.height - (bottom + top) * height_scale) / 2

    for symbol, advance in zip(time, advances, strict=True):
        left, upper, right, lower = boxes[symbol]
        glyph = Image.new('L', (right - left, lower - upper))
        ImageDraw.Draw(glyph).text((-left, -upper), symbol, font=font, anchor='ls', fill=255)
        width = round(glyph.width * width_scale)
        height = round(glyph.height * height_scale)
        y = (mask.height - height) // 2 if symbol == ':' else round(baseline + upper * height_scale)
        glyph = glyph.resize((width, height), Image.Resampling.LANCZOS)
        mask.paste(glyph, (x + (advance - width) // 2, y))
        x += advance

    return mask


def _glass(mask, colors: dict[str, str], light: bool, wallpaper: Path | None):
    from PIL import Image, ImageChops, ImageColor, ImageFilter, ImageOps

    surface = ImageColor.getrgb(colors['surface'])
    accent = ImageColor.getrgb(colors['primary'])
    ink = ImageColor.getrgb(colors['fg'])
    try:
        if wallpaper is None:
            raise OSError
        with Image.open(wallpaper) as source:
            source.thumbnail((720, 480), Image.Resampling.BILINEAR)
            sample = source.convert('RGB')
        sample = ImageOps.fit(sample, mask.size, Image.Resampling.BICUBIC)
        # Refract a still wallpaper sample through the strokes. Compression/shear
        # makes highlights bend across the letterforms.
        sample = sample.transform(
            mask.size, Image.Transform.AFFINE,
            (0.82, -0.15, mask.width * 0.13, 0.08, 0.80, 5),
            Image.Resampling.BICUBIC, fillcolor=surface,
        ).filter(ImageFilter.GaussianBlur(2.5))
    except (OSError, ValueError):
        sample = Image.new('RGB', mask.size, surface)

    tint = Image.blend(Image.new('RGB', mask.size, ink), Image.new('RGB', mask.size, accent), .40)
    fill = Image.blend(tint, sample, .28 if light else .38)
    # A brighter crown and lower reflection, with a quiet band between them.
    sheen = Image.linear_gradient('L').resize(mask.size)
    sheen = sheen.point(lambda value: round(158 * (1 - value / 255) ** 7 + 76 * (value / 255) ** 5))
    frost = tuple(round((channel + 3 * white) / 4) for channel, white in zip(accent, (244, 251, 255)))
    reflection = Image.new('RGB', mask.size, frost)
    fill = Image.composite(reflection, fill, sheen)
    fill = fill.convert('RGBA')
    fill.putalpha(mask.point(lambda value: round(value * .90)))

    # Light-facing bevels on both edges remain readable on busy wallpaper.
    inset = mask.filter(ImageFilter.MinFilter(7))
    rim = ImageChops.subtract(mask, inset)
    for dx, dy, opacity, edge_color in ((2, 3, .92, frost), (-2, -3, .72, accent)):
        edge = ImageChops.multiply(rim, ImageChops.subtract(mask, ImageChops.offset(mask, dx, dy)))
        stroke = Image.new('RGBA', mask.size, edge_color)
        stroke.putalpha(edge.point(lambda value: round(value * opacity)))
        fill.alpha_composite(stroke)
    return fill


def render_clock(time: str, face: str, colors: dict[str, str], mode: str, wallpaper: Path | None = None):
    from PIL import Image

    mask = _segment_mask(time) if face == 'segments' else _clock_mask(time, face)
    if face == 'glass':
        return _glass(mask, colors, mode == 'light', wallpaper)
    result = Image.new('RGBA', mask.size, colors['fg'])
    result.putalpha(mask.point(lambda value: round(value * (.99 if face == 'segments' else .94))))
    return result


def cache_path(directory: Path, face: str, colors: dict[str, str], mode: str) -> Path:
    key = hashlib.sha256(json.dumps((CACHE_REVISION, face, colors, mode), sort_keys=True).encode()).hexdigest()[:16]
    return directory / f'{key}.png'


def cache_clock(directory: Path, face: str, colors: dict[str, str], mode: str, wallpaper: Path, time: str) -> Path:
    # Each appearance owns one atomic image and marker.
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = cache_path(directory, face, colors, mode)
    try:
        wallpaper_revision = wallpaper.stat().st_mtime_ns if face == 'glass' else 0
    except OSError:
        wallpaper_revision = 0
    marker = f'{time} {wallpaper_revision}\n'
    stamp = target.with_suffix('.stamp')
    try:
        if stamp.read_text() == marker and target.is_file():
            return target
    except OSError:
        pass

    image = render_clock(time, face, colors, mode, wallpaper)
    for asset, payload in ((target, image), (stamp, marker)):
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as handle:
            staged = Path(handle.name)
            try:
                if isinstance(payload, str):
                    handle.write(payload.encode())
                else:
                    payload.save(handle, format='PNG')
                handle.close()
                staged.replace(asset)
            finally:
                staged.unlink(missing_ok=True)
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('face', choices=('segments', *CLOCK_FONTS, *LEGACY_FACES))
    parser.add_argument('mode', choices=('light', 'dark'))
    parser.add_argument('fg')
    parser.add_argument('primary')
    parser.add_argument('surface')
    parser.add_argument('wallpaper', type=Path)
    args = parser.parse_args()
    colors = {role: '#' + getattr(args, role) for role in ('fg', 'primary', 'surface')}
    now = dt.datetime.now().strftime('%H:%M')
    face = LEGACY_FACES.get(args.face, args.face)
    print(cache_clock(args.directory, face, colors, args.mode, args.wallpaper, now))


if __name__ == '__main__':
    main()
