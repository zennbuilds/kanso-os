"""Shared, bounded motion policy for the GTK shell and its owned surfaces.

GTK owns fades and page transitions. This module supplies their semantic timing
tokens plus exact springs used for workspace, center width and companion
geometry.
The native compositor remains the owner of whole-layer motion.
"""
from dataclasses import dataclass
import math
import weakref


@dataclass(frozen=True)
class SpringProfile:
    stiffness: float
    damping: float
    value_tolerance: float
    velocity_tolerance: float


# Spring tolerances use the animated property's units: workspace/center width
# and companion position in px, and companion scale as a unitless multiplier.
SPRINGS = {
    'selection': SpringProfile(260., 19., .12, .45),
    'center_width': SpringProfile(260., 19., .12, .45),
    'companion_position': SpringProfile(250., 26., .10, .50),
    'companion_scale': SpringProfile(250., 26., .002, .008),
    'popup_morph': SpringProfile(380., 28., .002, .008),
}

CENTER_WIDTH_MIN = 180
CENTER_WIDTH_MAX = 360


def center_width_target(natural_width, has_content=True):
    """Bound the center region's pixel target; empty/companion-only is zero."""
    if not has_content:
        return 0
    width = float(natural_width)
    if not math.isfinite(width):
        raise ValueError('center width must be finite')
    return max(CENTER_WIDTH_MIN, min(CENTER_WIDTH_MAX, math.ceil(width)))

# Durations are restrained GTK crossfades. Direct selection is driven by input;
# content and page changes get a short read-time transition. Layer surfaces are
# animated by Hyprland's existing opt-in motion owner, not these GTK timings.
TRANSITIONS = {
    'direct': 90,
    'content_change': 145,
    'page_change': 155,
}


def transition_duration(kind, animations=True):
    """Return a named GTK transition duration, or zero for reduced motion."""
    if kind not in TRANSITIONS:
        raise ValueError(f'unknown motion transition: {kind}')
    return TRANSITIONS[kind] if animations else 0


class MotionBinding:
    """Follow live GTK animation preference only while a widget is realized."""

    def __init__(self, widget, callback, settings_getter=None, preference_getter=None):
        self._widget = weakref.ref(widget)
        self._callback = callback
        self._settings_getter = settings_getter
        # The desktop settings panel writes this GSettings key directly. Some
        # Wayland sessions do not run an XSettings bridge to mirror it into
        # Gtk.Settings, so watch both sources and treat either opt-out as off.
        self._preference_getter = (preference_getter or
                                   (_animation_preference if settings_getter is None else None))
        self._settings = None
        self._handler = None
        self._preference = None
        self._preference_handler = None
        self._map_handler = widget.connect('map', self._map)
        self._unmap_handler = widget.connect('unmap', self._unmap)
        if widget.get_mapped():
            self._map(widget)
        else:
            settings = self._settings_getter() if self._settings_getter else None
            preference = self._preference_getter() if self._preference_getter else None
            self._callback(animations_enabled(settings, preference))

    def _notify(self, settings, _pspec):
        self._callback(animations_enabled(settings, self._preference))

    def _preference_changed(self, _settings, _key):
        self._callback(animations_enabled(self._settings, self._preference))

    def _map(self, widget):
        if self._settings is not None:
            return
        if self._settings_getter is None:
            import gi
            gi.require_version('Gtk', '4.0')
            from gi.repository import Gtk
            settings = Gtk.Settings.get_default()
        else:
            settings = self._settings_getter()
        if settings is None:
            self._callback(False)
            return
        self._settings = settings
        self._handler = settings.connect('notify::gtk-enable-animations', self._notify)
        if self._preference_getter is not None:
            self._preference = self._preference_getter()
            if self._preference is not None:
                self._preference_handler = self._preference.connect(
                    'changed::enable-animations', self._preference_changed)
        self._callback(animations_enabled(settings, self._preference))

    def _unmap(self, _widget):
        if self._settings is not None and self._handler is not None:
            self._settings.disconnect(self._handler)
        if self._preference is not None and self._preference_handler is not None:
            self._preference.disconnect(self._preference_handler)
        self._settings, self._handler = None, None
        self._preference, self._preference_handler = None, None

    def close(self):
        self._unmap(None)
        widget = self._widget()
        if widget is not None:
            widget.disconnect(self._map_handler)
            widget.disconnect(self._unmap_handler)


def watch_animations(widget, callback, settings_getter=None, preference_getter=None):
    """Bind a ``callback(enabled)`` to the live GTK reduced-motion setting."""
    return MotionBinding(widget, callback, settings_getter, preference_getter)


def _animation_preference():
    """Read the desktop preference that Settings changes on every session."""
    try:
        from gi.repository import Gio
        return Gio.Settings.new('org.gnome.desktop.interface')
    except (ImportError, RuntimeError):
        return None


def animations_enabled(settings=None, preference=None):
    """Return the effective GTK and desktop animation preference."""
    use_desktop_preference = settings is None
    if settings is None:
        import gi
        gi.require_version('Gtk', '4.0')
        from gi.repository import Gtk
        settings = Gtk.Settings.get_default()
    if use_desktop_preference and preference is None:
        preference = _animation_preference()
    gtk_enabled = bool(settings and settings.get_property('gtk-enable-animations'))
    desktop_enabled = (True if preference is None else
                       bool(preference.get_boolean('enable-animations')))
    return gtk_enabled and desktop_enabled


def bind_transition(widget, kind, settings_getter=None, preference_getter=None):
    """Apply one shared GTK duration and update it with reduced motion."""
    target = weakref.ref(widget)
    def update(enabled):
        current = target()
        if current is not None:
            current.set_transition_duration(transition_duration(kind, enabled))
    return watch_animations(widget, update, settings_getter, preference_getter)


def bind_reduced_motion_class(widget, class_name='reduced-motion', settings_getter=None,
                              preference_getter=None):
    """Mirror GTK's live animation preference as an owned-widget CSS class."""
    target = weakref.ref(widget)
    def update(enabled):
        current = target()
        if current is not None:
            (current.remove_css_class if enabled else current.add_css_class)(class_name)
    return watch_animations(widget, update, settings_getter, preference_getter)


class Spring:
    """Exact damped spring with velocity-preserving target retargeting.

    ``step`` solves the closed-form response for under-, critical- and
    overdamped systems, so results are independent of refresh rate. A frame gap
    over half a second snaps to the target rather than replaying stale motion.
    """

    def __init__(self, value, stiffness=260., damping=19., *,
                 value_tolerance=.12, velocity_tolerance=.45):
        values = (value, stiffness, damping, value_tolerance, velocity_tolerance)
        if not all(math.isfinite(float(item)) for item in values):
            raise ValueError('spring values must be finite')
        if not 0 < stiffness <= 10_000 or not 0 < damping <= 200:
            raise ValueError('spring stiffness must be in (0, 10000] and damping in (0, 200]')
        if value_tolerance <= 0 or velocity_tolerance <= 0:
            raise ValueError('spring tolerances must be positive')
        self.value = self.target = float(value)
        self.velocity = 0.
        self.stiffness, self.damping = float(stiffness), float(damping)
        self.value_tolerance = float(value_tolerance)
        self.velocity_tolerance = float(velocity_tolerance)

    @classmethod
    def from_profile(cls, value, name):
        profile = SPRINGS[name]
        return cls(value, profile.stiffness, profile.damping,
                   value_tolerance=profile.value_tolerance,
                   velocity_tolerance=profile.velocity_tolerance)

    def retarget(self, target):
        if not math.isfinite(float(target)):
            raise ValueError('spring target must be finite')
        self.target = float(target)

    def snap(self, target):
        if not math.isfinite(float(target)):
            raise ValueError('spring target must be finite')
        self.value = self.target = float(target)
        self.velocity = 0.

    def step(self, seconds):
        seconds = float(seconds)
        if not math.isfinite(seconds):
            raise ValueError('spring step must be finite')
        if seconds <= 0:
            return self._moving()
        if seconds > .5:
            self.snap(self.target)
            return False

        alpha = self.damping / 2
        stiffness = self.stiffness
        offset = self.value - self.target
        velocity = self.velocity
        discriminant = alpha * alpha - stiffness
        if discriminant < -1e-9:  # underdamped
            frequency = math.sqrt(-discriminant)
            phase = frequency * seconds
            decay = math.exp(-alpha * seconds)
            coefficient = (velocity + alpha * offset) / frequency
            position = offset * math.cos(phase) + coefficient * math.sin(phase)
            speed = -offset * frequency * math.sin(phase) + coefficient * frequency * math.cos(phase)
            offset = decay * position
            velocity = decay * (speed - alpha * position)
        elif discriminant <= 1e-9:  # critically damped
            decay = math.exp(-alpha * seconds)
            coefficient = velocity + alpha * offset
            position = offset + coefficient * seconds
            speed = coefficient - alpha * position
            offset, velocity = decay * position, decay * speed
        else:  # overdamped; roots are real and negative
            root = math.sqrt(discriminant)
            fast, slow = -alpha - root, -alpha + root
            fast_weight = (velocity - slow * offset) / (fast - slow)
            slow_weight = offset - fast_weight
            fast_term = fast_weight * math.exp(fast * seconds)
            slow_term = slow_weight * math.exp(slow * seconds)
            offset = fast_term + slow_term
            velocity = fast * fast_term + slow * slow_term

        self.value = self.target + offset
        self.velocity = velocity
        if not math.isfinite(self.value) or not math.isfinite(self.velocity):
            self.snap(self.target)
            return False
        if not self._moving():
            self.snap(self.target)
            return False
        return True

    def _moving(self):
        return (abs(self.value - self.target) >= self.value_tolerance or
                abs(self.velocity) >= self.velocity_tolerance)

    @property
    def moving(self):
        return self._moving()


class SmoothScroller:
    """Chromium-style frame-synced critically damped wheel scroll interpolation.

    Passes native high-precision touchpad finger tracking through untouched
    while smoothing mouse-wheel scrolling (both discrete WHEEL and Wayland
    high-res mouse SURFACE deltas) with velocity-preserving retargeting and
    zero idle callbacks after settle or unmap.
    """

    def __init__(self, scrolled_window, *, step_px=115.0, stiffness=115.0, damping=21.45):
        import gi
        gi.require_version('Gtk', '4.0')
        gi.require_version('Gdk', '4.0')
        from gi.repository import Gdk, GLib, Gtk

        self._Gdk = Gdk
        self._GLib = GLib
        self._widget = weakref.ref(scrolled_window)
        self._step_px = float(step_px)
        self._spring = Spring(0.0, stiffness=stiffness, damping=damping,
                              value_tolerance=0.25, velocity_tolerance=1.2)
        self._tick_id = None
        self._last_time_us = None
        self._enabled = True
        self._internal_set = False
        self._motion_binding = watch_animations(scrolled_window, self._on_motion_changed)

        controller = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL)
        controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        controller.connect('scroll', self._on_scroll)
        scrolled_window.add_controller(controller)
        self._controller = controller
        scrolled_window.connect('unmap', lambda *_: self.reset())

    @property
    def scrolling(self):
        return self._tick_id is not None

    def _on_motion_changed(self, enabled):
        self._enabled = bool(enabled)
        if not self._enabled:
            self.reset()

    def _clamp(self, adj, value):
        lower = adj.get_lower()
        upper = max(lower, adj.get_upper() - adj.get_page_size())
        return max(lower, min(upper, value))

    def _is_touchpad(self, controller):
        device = controller.get_current_event_device() if hasattr(controller, 'get_current_event_device') else None
        if device is None:
            return False
        try:
            return device.get_source() == self._Gdk.InputSource.TOUCHPAD
        except Exception:
            return False

    def _on_scroll(self, controller, _dx, dy):
        widget = self._widget()
        if widget is None or not dy:
            return False
        is_surface = hasattr(controller, 'get_unit') and controller.get_unit() == self._Gdk.ScrollUnit.SURFACE
        if is_surface and self._is_touchpad(controller):
            self.reset()
            return False
        adj = widget.get_vadjustment()
        if adj is None:
            return False
        lower = adj.get_lower()
        max_val = max(lower, adj.get_upper() - adj.get_page_size())
        if max_val <= lower + 0.5:
            return False
        delta = dy if is_surface else dy * self._step_px
        current = adj.get_value()
        if not self._enabled:
            adj.set_value(self._clamp(adj, current + delta))
            return True

        if self._tick_id is None or abs(current - self._spring.value) > 2.5:
            self._spring.snap(current)
        next_target = self._clamp(adj, self._spring.target + delta)
        if abs(next_target - current) < 0.25 and not self._spring.moving:
            return False
        self._spring.retarget(next_target)
        if self._tick_id is None:
            self._last_time_us = None
            self._tick_id = widget.add_tick_callback(self._tick)
        return True

    def _tick(self, widget, frame_clock):
        adj = widget.get_vadjustment()
        if adj is None or not widget.get_mapped():
            self._tick_id = None
            self._last_time_us = None
            return self._GLib.SOURCE_REMOVE
        now_us = frame_clock.get_frame_time()
        if self._last_time_us is None:
            dt = 1.0 / 60.0
        else:
            dt = max(1.0 / 240.0, min(0.05, (now_us - self._last_time_us) / 1_000_000.0))
        self._last_time_us = now_us

        # Clamp target dynamically in case content height changed mid-scroll.
        clamped_target = self._clamp(adj, self._spring.target)
        if clamped_target != self._spring.target:
            self._spring.retarget(clamped_target)
        still_moving = self._spring.step(dt)
        next_val = self._clamp(adj, self._spring.value)
        self._internal_set = True
        try:
            adj.set_value(next_val)
        finally:
            self._internal_set = False
        if not still_moving:
            self._tick_id = None
            self._last_time_us = None
            return self._GLib.SOURCE_REMOVE
        return self._GLib.SOURCE_CONTINUE

    def reset(self):
        widget = self._widget()
        if widget is not None and self._tick_id is not None:
            widget.remove_tick_callback(self._tick_id)
        self._tick_id = None
        self._last_time_us = None
        if widget is not None:
            adj = widget.get_vadjustment()
            if adj is not None:
                self._spring.snap(adj.get_value())


def attach_smooth_scroll(scrolled_window, *, step_px=100.0):
    """Attach Chromium-style smooth mouse-wheel scrolling to a Gtk.ScrolledWindow."""
    scroller = SmoothScroller(scrolled_window, step_px=step_px)
    scrolled_window._kanso_smooth_scroller = scroller
    return scroller
