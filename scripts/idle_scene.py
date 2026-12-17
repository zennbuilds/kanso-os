#!/usr/bin/env python3
"""Show the ambient scenes while the desktop is idle."""
from ctypes import CDLL
CDLL('libgtk4-layer-shell.so')
from datetime import datetime
from pathlib import Path
import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('Graphene', '1.0')
gi.require_version('Gtk4LayerShell', '1.0')
from gi.repository import Gdk, GLib, GLibUnix, Graphene, Gtk, Gtk4LayerShell as Layer
import signal
from desktop_appearance import luminance
from gtk_menu import load_palette, read_state
from scene_visuals import AmbientScene, LogoBounce, aurora_glow_bounds, aurora_glow_images
from settings_backend import DEFAULT_AMBIENT_STYLE, Preferences
from surface_effects import backdrop_css


def image_texture(image):
    return Gdk.MemoryTexture.new(
        image.width, image.height, Gdk.MemoryFormat.R8G8B8A8,
        GLib.Bytes.new(image.tobytes()), image.width * 4,
    )


class AnimatedScene(Gtk.Widget):
    def __init__(self):
        super().__init__(can_target=False, overflow=Gtk.Overflow.HIDDEN)
        self.tick_id = None
        self.start_frame = None
        self.elapsed = None

    def set_motion(self, enabled):
        if enabled and self.tick_id is None:
            self.tick_id = self.add_tick_callback(self.on_frame)
        elif not enabled and self.tick_id is not None:
            self.remove_tick_callback(self.tick_id)
            self.tick_id = self.elapsed = self.start_frame = None
            self.queue_draw()

    def on_frame(self, _widget, clock):
        now = clock.get_frame_time()
        if self.start_frame is None:
            self.start_frame = now
        self.elapsed = (now - self.start_frame) / 1_000_000
        self.queue_draw()
        return GLib.SOURCE_CONTINUE


class AmbientLogo(AnimatedScene):
    def __init__(self, scene, texture):
        super().__init__()
        self.scene = scene
        self.texture = texture
        self.bounce = LogoBounce()

    def do_snapshot(self, snapshot):
        bounds = self.scene.logo_bounds(self.get_width(), self.get_height(), self.elapsed or 0, self.bounce)
        if bounds is not None:
            x, y, size = bounds
            snapshot.append_texture(self.texture, Graphene.Rect().init(x, y, size, size))


class Aurora(AnimatedScene):
    def __init__(self, textures):
        super().__init__()
        self.textures = textures
        self.black = Gdk.RGBA()
        self.black.parse('black')

    def do_snapshot(self, snapshot):
        width, height = self.get_width(), self.get_height()
        snapshot.append_color(self.black, Graphene.Rect().init(0, 0, width, height))
        if self.elapsed is None:
            return
        for index, texture in enumerate(self.textures):
            bounds = aurora_glow_bounds(index, self.elapsed, width, height)
            snapshot.append_texture(texture, Graphene.Rect().init(*bounds))


class Ambient(Gtk.Application):
    def __init__(self):
        super().__init__(application_id='org.kanso_os.Ambient')
        self.clocks = []
        self.animations = []
        self.style = Preferences().read().get('ambient_style', DEFAULT_AMBIENT_STYLE)
        self.clock_source = None
        self.settings_handler = None
        state = Path.home() / '.local/state/kanso'
        colors = load_palette(state / 'gtk-apps-theme.json')
        fallback_mode = 'light' if luminance(colors['bg']) >= .179 else 'dark'
        mode = read_state(state / 'appearance-mode', fallback_mode)
        self.live_desktop = self.style == DEFAULT_AMBIENT_STYLE
        self.scene = None if self.style == 'aurora' else AmbientScene(
            state / 'current-wallpaper', colors, mode,
            backdrop=not self.live_desktop, logo=self.style == 'clock-dvd',
        )

    def do_activate(self):
        if self.get_windows():
            return
        display = Gdk.Display.get_default()
        if not display or not Layer.is_supported():
            self.quit()
            return
        monitors = display.get_monitors()
        if not monitors or monitors.get_n_items() == 0:
            self.quit()
            return
        # GPU textures are shared by all outputs and reused for every frame.
        logo_texture = image_texture(self.scene.logo_image) if self.style == 'clock-dvd' else None
        aurora_textures = tuple(map(image_texture, aurora_glow_images())) if self.style == 'aurora' else ()
        if self.live_desktop:
            css = Gtk.CssProvider()
            css.load_from_string('window.ambient-live { background: rgba(0, 0, 0, .15); }'
                                 + backdrop_css({'surface_opacity': .15}, 'window.ambient-live'))
            Gtk.StyleContext.add_provider_for_display(display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        # Session-lock surfaces stay above this ordinary shell layer.
        # Hypridle's on-resume terminates this app on any user activity.
        for i in range(monitors.get_n_items()):
            window = Gtk.ApplicationWindow(application=self, decorated=False)
            Layer.init_for_window(window)
            if self.live_desktop:
                window.add_css_class('ambient-live')
            Layer.set_namespace(window, 'kanso-ambient-desktop' if self.live_desktop else 'kanso-ambient')
            Layer.set_layer(window, Layer.Layer.OVERLAY)
            Layer.set_exclusive_zone(window, -1)
            Layer.set_monitor(window, monitors.get_item(i))
            window.set_cursor_from_name('none')
            for edge in (Layer.Edge.TOP, Layer.Edge.BOTTOM, Layer.Edge.LEFT, Layer.Edge.RIGHT):
                Layer.set_anchor(window, edge, True)
            Layer.set_keyboard_mode(window, Layer.KeyboardMode.ON_DEMAND)
            if self.style == 'aurora':
                aurora = Aurora(aurora_textures)
                self.animations.append(aurora)
                window.set_child(aurora)
            else:
                overlay = Gtk.Overlay()
                if not self.live_desktop:
                    backdrop = Gtk.DrawingArea()
                    backdrop.set_draw_func(lambda _, context, w, h: self.scene.paint_wallpaper(context, w, h))
                    overlay.set_child(backdrop)
                if logo_texture is not None:
                    logo = AmbientLogo(self.scene, logo_texture)
                    overlay.add_overlay(logo)
                    self.animations.append(logo)
                clock = Gtk.DrawingArea()
                clock.set_draw_func(lambda _, context, w, h: self.scene.paint_clock(context, w, h))
                self.clocks.append(clock)
                if self.live_desktop:
                    window.set_child(clock)
                else:
                    overlay.add_overlay(clock)
                    window.set_child(overlay)
            keys = Gtk.EventControllerKey()
            keys.connect('key-pressed', lambda *_: (self.quit(), True)[1])
            window.add_controller(keys)
            click = Gtk.GestureClick()
            click.connect('pressed', lambda *_: self.quit())
            window.add_controller(click)
            window.present()
        if self.clocks:
            self.refresh_clock()
            self.clock_source = GLib.timeout_add_seconds(1, self.refresh_clock)
        settings = Gtk.Settings.get_default()
        self.settings_handler = settings.connect('notify::gtk-enable-animations', self.update_motion)
        self.update_motion(settings)
        for sig in (signal.SIGTERM, signal.SIGINT):
            GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, sig, self.quit)

    def refresh_clock(self):
        if self.scene.refresh_clock(datetime.now().strftime('%H:%M')):
            for clock in self.clocks:
                clock.queue_draw()
        return GLib.SOURCE_CONTINUE

    def update_motion(self, settings, *_):
        enabled = settings.get_property('gtk-enable-animations')
        for animation in self.animations:
            animation.set_motion(enabled)

    def do_shutdown(self):
        if self.clock_source is not None:
            GLib.source_remove(self.clock_source)
        for animation in self.animations:
            animation.set_motion(False)
        if self.settings_handler is not None:
            Gtk.Settings.get_default().disconnect(self.settings_handler)
        Gtk.Application.do_shutdown(self)


if __name__ == '__main__':
    Ambient().run([])
