#!/usr/bin/env python3
"""Render optional ASCII prism loops from the original Dot cell artwork."""

from pathlib import Path
import math

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
GALLERY = ROOT / 'assets/wallpapers'
WIDTH, HEIGHT = 1920, 1080
COLS, ROWS = 240, 80
FRAME_COUNT, FRAME_MS = 96, 83
FONT = ROOT / 'themes/dot_mono/fonts/doto/Doto[ROND,wght].ttf'


def orbit(phase):
    # Tilt the orbit across the fixed triangular silhouette.
    return (0.53 + 0.35 * math.cos(phase),
            0.50 + 0.36 * math.sin(phase) - 0.10 * math.cos(phase))


def render_loop(source, output, ink):
    with Image.open(source) as image:
        base = np.asarray(image.convert('RGB').resize((WIDTH, HEIGHT), Image.Resampling.BOX), dtype=np.float32)
    background = base[0, 0].copy()
    glyph_pixels = base - background
    grid_x, grid_y = np.meshgrid((np.arange(COLS) + 0.5) / COLS, (np.arange(ROWS) + 0.5) / ROWS)
    rows = np.arange(HEIGHT) * ROWS // HEIGHT
    columns = np.arange(WIDTH) * COLS // WIDTH
    font = ImageFont.truetype(str(FONT), 28)

    frames = []
    for frame_index in range(FRAME_COUNT):
        phase = math.tau * frame_index / FRAME_COUNT
        head_x, head_y = orbit(phase)
        distance = ((grid_x - head_x) / 0.18) ** 2 + ((grid_y - head_y) / 0.23) ** 2
        # The highlight changes the ink in each glyph cell as the signal passes.
        light = (0.96 + 0.23 * np.exp(-distance))[rows[:, None], columns]
        pixels = np.clip(background + glyph_pixels * light[..., None], 0, 255).astype(np.uint8)
        frame = Image.fromarray(pixels)
        draw = ImageDraw.Draw(frame)
        ink_index, offset = divmod(frame_index * len(ink), FRAME_COUNT)
        accent = ink[ink_index]
        next_ink = ink[(ink_index + 1) % len(ink)]
        blend = offset / FRAME_COUNT
        accent = np.array(accent) * (1 - blend) + np.array(next_ink) * blend
        for trail in range(13, -1, -1):
            x, y = orbit(phase - 0.04 * trail)
            x, y = round(x * WIDTH), round(y * HEIGHT)
            # Keep the signal behind the prism whenever the orbit crosses a face.
            if np.abs(glyph_pixels[y-13:y+14, x-9:x+10]).max() > 18:
                continue
            strength = 0.96 * (1 - trail / 15) ** 2
            color = tuple(int(value) for value in background + (accent - background) * strength)
            glyph = '+' if trail == 0 else ':' if trail < 4 else '.'
            draw.text((x, y), glyph, color, font=font, anchor='mm')
        frames.append(frame)
    frames[0].save(output, save_all=True, append_images=frames[1:], duration=FRAME_MS,
                   loop=0, quality=91, method=4, kmin=12, kmax=24)


def main():
    variants = {
        'monochrome-dark': ((228, 230, 235),),
        'monochrome-light': ((55, 59, 71),),
        'spectrum-dark': ((190, 169, 254), (136, 223, 236), (247, 200, 154)),
        'spectrum-light': ((107, 62, 153), (27, 105, 117), (161, 67, 91)),
    }
    for variant, ink in variants.items():
        name = f'dot-prism-{variant}'
        render_loop(GALLERY / f'{name}.png', GALLERY / f'{name}-live.webp', ink)


if __name__ == '__main__':
    main()
