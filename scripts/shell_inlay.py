"""Wallpaper-tinted glass inlay for Y2K display text and glyphs.

GTK still owns sizing, fonts, accessibility and input. Only the foreground
snapshot changes; updates come from palette/wallpaper changes or pointer events.
"""
from pathlib import Path
import weakref

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('Gsk', '4.0')
gi.require_version('Graphene', '1.0')
from gi.repository import Gdk, Graphene, Gsk, Gtk
from PIL import Image as PILImage, ImageFilter


def point(x, y):
    return Graphene.Point().init(x, y)


def rgba(rgb, alpha=1.):
    color = Gdk.RGBA()
    color.red, color.green, color.blue, color.alpha = *rgb, alpha
    return color


def stops(*colors):
    result = []
    for offset, color in colors:
        stop = Gsk.ColorStop()
        stop.offset, stop.color = offset, color
        result.append(stop)
    return result


def cover_point(image_size, screen_size, position):
    """Map a screen point through wallpaper cover-cropping, including edges."""
    iw, ih = image_size
    sw, sh = screen_size
    scale = max(sw / iw, sh / ih)
    return tuple(max(0, min(limit - 1, round((value + (limit * scale - span) / 2) / scale)))
                 for limit, span, value in zip((iw, ih), (sw, sh), position))


def ink_colors(reflection, light=False, active=False):
    """A readable body plus a pale face; the wallpaper supplies reflected hue."""
    lum = 0.2126 * reflection[0] + 0.7152 * reflection[1] + 0.0722 * reflection[2] if reflection else 0.0
    effective_light = light or (lum > 0.50)
    if active:
        base = ((.035, .16, .24), (.05, .24, .32))
    elif effective_light:
        base = ((.035, .20, .32), (.025, .12, .24))
    else:
        # Night: luminous silver-ice crown with bright electric-cyan body over dark sapphire gel
        base = ((.92, .99, 1.0), (.50, .86, .98))
    amount = .08 if active else .12 if effective_light else .22
    return tuple(tuple((1 - amount) * channel + amount * reflected for channel, reflected in zip(color, reflection))
                 for color in base)


class Lighting:
    def __init__(self):
        self.palette = {}
        self.image = None
        self.stamp = None
        self.widgets = weakref.WeakSet()

    @property
    def enabled(self):
        if self.palette.get('theme') == 'y2k_air' or self.palette.get('material') == 'y2k_air':
            return False
        return (self.palette.get('theme') in {'y2k', 'y2k_light'} or self.palette.get('material') in {'y2k', 'y2k_v2', 'y2k_light'}) and hasattr(Gtk.Snapshot, 'push_mask')

    def update(self, palette, wallpaper=None):
        changed_palette = self.palette != palette
        was_enabled = self.enabled
        self.palette = dict(palette)
        path = Path(wallpaper) if wallpaper else Path.home()/'.local/state/kanso/current-wallpaper'
        try:
            stat = path.stat()
            stamp = (str(path), stat.st_mtime_ns, stat.st_size)
        except OSError:
            stamp = None
        if not changed_palette and self.stamp == stamp:
            return
        if self.stamp != stamp or was_enabled != self.enabled:
            self.image = None
            if self.enabled and stamp:
                try:
                    with PILImage.open(path) as source:
                        image = source.convert('RGB')
                        image.thumbnail((192, 192))
                        self.image = image.filter(ImageFilter.GaussianBlur(2))
                except (OSError, ValueError):
                    pass
            self.stamp = stamp
        for widget in self.widgets:
            widget.queue_draw()

    def motion(self, root, position):
        return

    def bind(self, widget):
        return

    def paint(self, widget, snapshot, original):
        root = widget.get_root()
        if not self.enabled or root is None or root.has_css_class('shell-minimal'):
            original(snapshot)
            return
        width, height = widget.get_width(), widget.get_height()
        if width < 1 or height < 1:
            return
        ok, origin = widget.compute_point(root, point(0, 0))
        if not ok:
            original(snapshot)
            return
        bar = root.has_css_class('bar-surface')
        light = sum(int(self.palette['fg'][i:i+2], 16) for i in (1, 3, 5)) < 380
        active = False
        is_workspace = False
        ancestor = widget.get_parent()
        while ancestor is not None and ancestor != root:
            if ancestor.has_css_class('workspace'):
                is_workspace = True
                active |= ancestor.has_css_class('active')
            ancestor = ancestor.get_parent()
        reflection = (.36, .69, .83)
        if self.image:
            sw, sh, left, top = getattr(root, '_inlay_screen', (max(1, root.get_width()), max(1, root.get_height()), 0, 0))
            position = (origin.x + width / 2 + left, origin.y + height / 2 + top)
            reflection = tuple(c / 255 for c in self.image.getpixel(cover_point(self.image.size, (sw, sh), position)))
        lum = 0.2126 * reflection[0] + 0.7152 * reflection[1] + 0.0722 * reflection[2]
        effective_light = light or (lum > 0.50)
        face, body = ink_colors(reflection, light, active)

        is_icon = isinstance(widget, Gtk.Image)
        parent = widget.get_parent()
        is_clock = widget.has_css_class('clock-label') or (parent is not None and parent.has_css_class('clock-label'))
        is_display_glyph = bar or is_icon or is_workspace or is_clock

        if not is_display_glyph:
            # Reading typography in large windows: maintain crisp Pango letterforms
            edge = Gsk.Shadow()
            if effective_light:
                edge.color, edge.dx, edge.dy, edge.radius = rgba((1., 1., 1.), .85), 0, 0.8, 0
            else:
                edge.color, edge.dx, edge.dy, edge.radius = rgba((.01, .04, .08), .75), 0, 0.8, 0.5
            snapshot.push_shadow([edge])
            original(snapshot)
            snapshot.pop()
            return

        # Y2K Glassy Typography & Icon Inlay (inspired by "::2020" / "GHÖST" liquid-glass lettering):
        # 1. Tight deep-cobalt glass wall contour around each glyph
        # 2. Razor-sharp top white specular lip
        # 3. Soft ambient cyan halo bloom
        shadow = Gsk.Shadow()
        edge = Gsk.Shadow()
        glow = Gsk.Shadow()
        if effective_light:
            shadow.color, shadow.dx, shadow.dy, shadow.radius = rgba((.02, .22, .45), .42), 0.0, 0.6, 0.9
            edge.color, edge.dx, edge.dy, edge.radius = rgba((1., 1., 1.), .95), 0.0, -0.5, 0.3
            glow.color, glow.dx, glow.dy, glow.radius = rgba((.20, .75, 1.), .28), 0.0, 0.0, 2.6
        else:
            shadow.color, shadow.dx, shadow.dy, shadow.radius = rgba((.01, .14, .36), .92), 0.0, 0.6, 1.0
            edge.color, edge.dx, edge.dy, edge.radius = rgba((1., 1., 1.), .88), 0.0, -0.5, 0.3
            glow.color, glow.dx, glow.dy, glow.radius = rgba((.36, .88, 1.), .42), 0.0, 0.0, 3.0

        snapshot.push_shadow([glow, shadow, edge])
        snapshot.push_mask(Gsk.MaskMode.ALPHA)
        original(snapshot)
        snapshot.pop()

        bounds = Graphene.Rect().init(0, 0, width, height)

        if active:
            if effective_light or (self.palette.get('theme') == 'y2k' and self.palette.get('material') in {'y2k', 'y2k_v2'}):
                # Active workspace digit in light mode (or Y2K Max with bright aqua capsule):
                # deep cobalt-sapphire glass etched into the bright Aqua drop
                snapshot.append_linear_gradient(
                    bounds, point(0, 0), point(0, height),
                    stops(
                        (0.0, rgba((.01, .12, .24), 1.0)),
                        (0.48, rgba((.03, .22, .38), 1.0)),
                        (0.52, rgba((.08, .38, .58), 1.0)),
                        (1.0, rgba((.02, .16, .28), 1.0))
                    )
                )
            else:
                # Active workspace digit in dark mode for light and air:
                # pure crisp white on the darker dark-wallpaper-blue capsule
                snapshot.append_linear_gradient(
                    bounds, point(0, 0), point(0, height),
                    stops(
                        (0.00, rgba((1.00, 1.00, 1.00), 1.0)),
                        (0.48, rgba((1.00, 1.00, 1.00), 1.0)),
                        (0.52, rgba((0.94, 0.98, 1.00), 1.0)),
                        (1.00, rgba((1.00, 1.00, 1.00), 1.0))
                    )
                )
        elif effective_light:
            snapshot.append_linear_gradient(
                bounds, point(0, 0), point(0, height),
                stops(
                    (0.0, rgba((.02, .18, .34), 1.0)),
                    (0.46, rgba((.06, .32, .54), .96)),
                    (0.52, rgba((.01, .12, .24), 1.0)),
                    (1.0, rgba((.08, .38, .62), .98))
                )
            )
        else:
            # Night glassy letterforms: pure ice-white upper dome, crisp 47%/53% sky-cobalt
            # horizontal liquid refraction step, and bright icy bottom rim reflection.
            snapshot.append_linear_gradient(
                bounds, point(0, 0), point(0, height),
                stops(
                    (0.00, rgba((1.00, 1.00, 1.00), 1.0)),
                    (0.46, rgba((0.88, 0.98, 1.00), 0.98)),
                    (0.53, rgba((0.36, 0.80, 1.00), 0.96)),
                    (0.84, rgba((0.72, 0.95, 1.00), 0.98)),
                    (1.00, rgba((0.96, 1.00, 1.00), 1.0))
                )
            )
            if is_icon:
                center = point(width * 0.30, height * 0.25)
                snapshot.append_radial_gradient(
                    bounds, center, width * 0.45, 0, 0, 1,
                    stops(
                        (0.0, rgba((1., 1., 1.), .82)),
                        (0.4, rgba((.90, .98, 1.), .32)),
                        (1.0, rgba((.90, .98, 1.), 0.0))
                    )
                )

        snapshot.pop()
        snapshot.pop()


lighting = Lighting()


class Label(Gtk.Label):
    __gtype_name__ = 'KansoInlayLabel'

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        lighting.bind(self)

    def do_snapshot(self, snapshot):
        lighting.paint(self, snapshot, lambda target: Gtk.Label.do_snapshot(self, target))


class Icon(Gtk.Image):
    __gtype_name__ = 'KansoInlayIcon'

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        lighting.bind(self)

    def do_snapshot(self, snapshot):
        lighting.paint(self, snapshot, lambda target: Gtk.Image.do_snapshot(self, target))
