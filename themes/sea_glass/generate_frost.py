#!/usr/bin/env python3
"""Rebuild the original deterministic low-alpha grain component."""
from pathlib import Path
import random
from PIL import Image

random.seed(8246)
texture = Image.new('RGBA', (256, 256))
pixels = texture.load()
for y in range(256):
    for x in range(256):
        value = random.randrange(100)
        pixels[x, y] = ((255, 255, 255, random.randrange(6, 22)) if value < 45
                        else (14, 50, 42, random.randrange(2, 13)) if value > 72
                        else (0, 0, 0, 0))
texture.save(Path(__file__).with_name('frost.png'))
