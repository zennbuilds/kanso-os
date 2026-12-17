"""Wallpaper, clock and bouncing mark for the ambient screen."""
from __future__ import annotations

from dataclasses import dataclass
import io
from math import cos, inf, isclose, sin
from pathlib import Path

import cairo
from PIL import Image, ImageFilter, ImageOps

from desktop_appearance import luminance, rgb
from login_clock import render_clock
from login_style import CLOCK_HEIGHT, CLOCK_WIDTH, clock_face
from render_greeter_assets import brand_mark


AURORA_COLORS = ((10, 128, 102), (43, 61, 153), (140, 36, 79))


def aurora_glow_images(size=128):
    """Build small reusable textures so the renderer can composite each moving glow."""
    alpha = Image.new('L', (size, size))
    center = (size - 1) / 2
    for y in range(size):
        for x in range(size):
            radius = (((x - center) ** 2 + (y - center) ** 2) ** .5) / center
            strength = .65 - .33 * radius / .45 if radius < .45 else max(0, .32 * (1 - radius) / .55)
            alpha.putpixel((x, y), round(255 * strength))
    for color in AURORA_COLORS:
        glow = Image.new('RGBA', alpha.size, color)
        glow.putalpha(alpha)
        yield glow


def aurora_glow_bounds(index, elapsed, width, height):
    phase = elapsed * (.10 + .017 * index) + index * 2.4
    x = .5 + .42 * sin(phase)
    y = .5 + .44 * cos(phase * .73 + index)
    radius = .32 + .15 * (1 + sin(phase * 1.3)) / 2
    return (x - radius) * width, (y - radius) * height, radius * 2 * width, radius * 2 * height


def _clock_collision(x, y, vx, vy, bounds):
    if bounds is None:
        return inf, False, False
    left, top, right, bottom = bounds
    enter_x, exit_x = sorted(((left - x) / vx, (right - x) / vx))
    enter_y, exit_y = sorted(((top - y) / vy, (bottom - y) / vy))
    entry = max(enter_x, enter_y)
    if entry < -1e-8 or entry >= min(exit_x, exit_y):
        return inf, False, False
    return max(0, entry), isclose(entry, enter_x, abs_tol=1e-8), isclose(entry, enter_y, abs_tol=1e-8)


@dataclass
class LogoBounce:
    """Track one output's motion and reflect the logo at continuous contact."""
    x: float = 0
    y: float = 0
    vx: float = 94
    vy: float = 69
    travel: tuple[float, float] | None = None
    time: float = 0

    def position(self, width, height, size, elapsed, clock_bounds):
        travel = (width - size, height - size)
        if travel != self.travel or elapsed < self.time:
            self.travel = travel
            self.time = elapsed
            self.x, self.y = travel[0] * .12, travel[1] * .16
            self.vx, self.vy = 94, 69
        # A long compositor pause should not launch the logo across the scene.
        remaining = min(.25, elapsed - self.time)
        self.time = elapsed

        # Expanding the clock rectangle lets the logo's top-left corner serve
        # as the collision point while its whole image stays clear.
        obstacle = None
        if clock_bounds is not None:
            left, top, right, bottom = clock_bounds
            left -= size
            top -= size
            obstacle = (left, top, right, bottom)
            if left < self.x < right and top < self.y < bottom:
                # The minute changed and widened the clock around the logo.
                options = (
                    (self.x - left, left, self.y, -abs(self.vx), self.vy),
                    (right - self.x, right, self.y, abs(self.vx), self.vy),
                    (self.y - top, self.x, top, self.vx, -abs(self.vy)),
                    (bottom - self.y, self.x, bottom, self.vx, abs(self.vy)),
                )
                _, self.x, self.y, self.vx, self.vy = min(options, key=lambda option: option[0])

        max_x, max_y = travel
        while remaining > 1e-8:
            wall_x = ((max_x if self.vx > 0 else 0) - self.x) / self.vx
            wall_y = ((max_y if self.vy > 0 else 0) - self.y) / self.vy
            clock, hit_clock_x, hit_clock_y = _clock_collision(self.x, self.y, self.vx, self.vy, obstacle)
            duration = min(remaining, wall_x, wall_y, clock)
            self.x = min(max_x, max(0, self.x + self.vx * duration))
            self.y = min(max_y, max(0, self.y + self.vy * duration))
            remaining -= duration
            hit_clock = duration == clock
            if duration == wall_x or (hit_clock and hit_clock_x):
                self.vx = -self.vx
            if duration == wall_y or (hit_clock and hit_clock_y):
                self.vy = -self.vy
        return self.x, self.y


def blurred_wallpaper(path: Path) -> Image.Image:
    with Image.open(path) as source:
        image = ImageOps.exif_transpose(source).convert('RGB')
    image.thumbnail((2560, 1440), Image.Resampling.LANCZOS)
    return image.filter(ImageFilter.GaussianBlur(radius=min(image.size) / 110))


def image_surface(image: Image.Image) -> cairo.ImageSurface:
    with io.BytesIO() as data:
        image.save(data, format='PNG', compress_level=1)
        data.seek(0)
        return cairo.ImageSurface.create_from_png(data)


def paint_surface(context, surface, x, y, scale):
    context.save()
    context.translate(x, y)
    context.scale(scale, scale)
    context.set_source_surface(surface)
    context.paint()
    context.restore()


class AmbientScene:
    def __init__(self, wallpaper: Path, colors: dict[str, str], mode: str, *, backdrop=True, logo=True):
        self.wallpaper_path = wallpaper
        self.colors = colors
        self.mode = mode
        self.face = clock_face(colors.get('theme', ''))
        self.minute = None
        self.clock_surface = None
        self.clock_ink = None
        self.wallpaper_surface = None
        if backdrop:
            try:
                self.wallpaper_surface = image_surface(blurred_wallpaper(wallpaper))
            except (OSError, ValueError, cairo.Error):
                pass
        self.logo_image = None
        if logo:
            mark = brand_mark(colors)
            self.logo_image = mark.crop(mark.getbbox())

    def refresh_clock(self, minute: str) -> bool:
        if minute == self.minute:
            return False
        self.minute = minute
        try:
            clock = render_clock(minute, self.face, self.colors, self.mode, self.wallpaper_path)
            # Contrast follows the glyph contours so the wallpaper stays visible.
            halo = clock.getchannel('A').filter(ImageFilter.MaxFilter(9)).filter(ImageFilter.GaussianBlur(8))
            shade = '#000000' if luminance(self.colors['fg']) > .25 else '#ffffff'
            backdrop = Image.new('RGBA', clock.size, shade)
            backdrop.putalpha(halo.point(lambda value: round(value * .84)))
            backdrop.alpha_composite(clock)
            self.clock_surface = image_surface(backdrop)
            self.clock_ink = clock.getbbox()
        except (OSError, ValueError, cairo.Error):
            self.clock_surface = None
            self.clock_ink = None
        return True

    def paint_wallpaper(self, context, width, height):
        context.set_source_rgb(*rgb(self.colors['bg']))
        context.paint()
        if self.wallpaper_surface is None:
            return
        surface = self.wallpaper_surface
        w, h = surface.get_width(), surface.get_height()
        scale = max(width / w, height / h)
        paint_surface(context, surface, (width - w * scale) / 2, (height - h * scale) / 2, scale)

    @staticmethod
    def clock_frame(width, height):
        scale = min(1.55, width * .88 / CLOCK_WIDTH, height * .32 / CLOCK_HEIGHT)
        return (width - CLOCK_WIDTH * scale) / 2, (height - CLOCK_HEIGHT * scale) / 2, scale

    def paint_clock(self, context, width, height):
        if self.minute is None:
            return
        x, y, scale = self.clock_frame(width, height)
        if self.clock_surface is not None:
            paint_surface(context, self.clock_surface, x, y, scale / 2)
            return
        context.set_source_rgb(*rgb(self.colors['fg']))
        context.select_font_face('sans-serif', cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        context.set_font_size(100 * scale)
        extents = context.text_extents(self.minute)
        context.move_to((width - extents.width) / 2 - extents.x_bearing, (height - extents.height) / 2 - extents.y_bearing)
        context.show_text(self.minute)

    def logo_bounds(self, width, height, elapsed, bounce):
        clock_x, clock_y, scale = self.clock_frame(width, height)
        # Leave space for the mark to pass on every side of the clock.
        size = min(96, min(width, height) * .10, clock_x - 5, clock_y - 5)
        if size <= 0:
            return

        bounds = None
        if self.minute is not None:
            left, top, right, bottom = self.clock_ink or (0, 0, CLOCK_WIDTH * 2, CLOCK_HEIGHT * 2)
            bounds = (
                clock_x + left * scale / 2 - 3,
                clock_y + top * scale / 2 - 3,
                clock_x + right * scale / 2 + 3,
                clock_y + bottom * scale / 2 + 3,
            )
        x, y = bounce.position(width, height, size, elapsed, bounds)
        return x, y, size
