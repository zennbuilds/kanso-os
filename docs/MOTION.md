# Shared motion contract

`scripts/shell_motion.py` is the small shared policy for the GTK Settings window
and the desktop's owned shell. GTK continues to animate stacks, revealers and
CSS state; the helper gives those transitions shared names and follows both
GTK's `gtk-enable-animations` setting and the desktop's
`org.gnome.desktop.interface enable-animations` preference. The second source
covers Wayland sessions without an XSettings bridge. Either preference can turn
motion off. It also owns the exact spring math used for workspace widths and
the companion orb's pointer-following geometry.

## Presets and limits

| Use | Policy | Owner |
| --- | --- | --- |
| Direct control feedback | 90 ms | GTK CSS transition in owned shell controls |
| Window switcher Grid selection | Initial selection snaps to its final size, then 120 ms scale while cycling | GTK CSS, with fixed card allocations and space for neighboring cards |
| Window switcher Gallery selection | 115 ms ease-out between plate positions | GTK frame clock, with keyed cards and fixed allocations |
| Bar title/media content | 145 ms crossfade | GTK `Stack` and `Revealer` |
| Settings page change | 155 ms crossfade | GTK `Stack` |
| Window entrance/exit and movement | Native spring curves; opening has a visible overshoot, closing returns more slowly with a smaller overshoot | Hyprland Lua animation config |
| Workspace switching | Native underdamped spring on the compositor's slide transition | Hyprland Lua animation config |
| Workspace selection | 260 stiffness, 19 damping; .12 px / .45 px/s settle | GTK frame clock in `Workspaces`, moving one capsule behind the buttons |
| Center title/media width | 260 stiffness, 19 damping; .12 px / .45 px/s settle; 180–360 px with empty at 0 | GTK frame clock in `CenterWidth` |
| Companion position | 250 stiffness, 26 damping; .10 px / .50 px/s settle | GTK frame clock in `Orb` |
| Companion scale | 250 stiffness, 26 damping; .002 / .008 per second settle | GTK frame clock in `Orb` |

Spring input uses seconds, dimensions use the animated property's own units,
and target changes preserve velocity. The exact solution supports under-,
critical and overdamping. Frames separated by more than 500 ms snap to the
current target instead of replaying stale input. Settled springs snap to exact
target values and stop their frame callback. The springs intentionally allow a
small bounded overshoot; they are not used for every surface or control.

## Adding a spring-owned property

Use an existing unit profile, seed from the mapped widget's real frame clock,
retarget without resetting velocity, and remove the tick when unmapping or when
`step` reports settlement. For example, a pixel-sized property can follow the
workspace owner in [shell_workspaces.py](../native/shell/src/ui/workspaces.rs):

```python
class WidthMotion:
    def __init__(self, widget):
        self.widget = widget
        self.spring = Spring.from_profile(30, 'selection')  # px and px/s
        self.tick_id = None
        self.last_frame = None

    def retarget(self, width_px):
        self.spring.retarget(width_px)  # keeps current px/s velocity
        if self.tick_id is None and self.widget.get_mapped():
            self.last_frame = self.widget.get_frame_clock().get_frame_time()
            self.tick_id = self.widget.add_tick_callback(self.frame)

    def frame(self, widget, clock):
        now = clock.get_frame_time()  # monotonic frame-clock microseconds
        moving = self.spring.step(max(0, now - self.last_frame) / 1_000_000)
        self.last_frame = now
        widget.set_size_request(round(self.spring.value), -1)
        if not moving:
            self.tick_id = self.last_frame = None
        return moving  # False removes the callback at exact settlement

    def unmap(self, *_):
        if self.tick_id is not None:
            self.widget.remove_tick_callback(self.tick_id)
            self.tick_id = self.last_frame = None
```

Connect the owner's `unmap` method to the widget's `unmap` signal. On remap,
retarget only if its spring is still moving, using the current frame clock as
the new start. Do not seed with a guessed refresh rate or run work from a
timeout/thread; GTK supplies frame-aligned timestamps.

## Ownership and accessibility

- GTK owns Settings navigation and bar title/media opacity. Hyprland owns window
  geometry and input while its spring curves animate opening, closing and
  movement. The native material plugin separately owns complete layer geometry
  and its matching input transform. Do not animate the same property from GTK
  and Hyprland at once.
- Workspace selection/attention, center content width and companion geometry
  are the custom per-frame GTK spring paths in this scope. Callbacks stop on
  unmap, resume only when mapped and moving, and stop at exact settlement.
  They perform no I/O.
- Gallery moves each window card between its own poses, including the depth,
  angle, and gentle dimming of neighboring cards. A new selection retargets from the current
  frame, and reduced motion or unmapping settles immediately. Preview refreshes
  wait for Gallery motion to settle and leave the card identities intact.
- Workspace labels keep their button hit targets and selected state while one
  non-interactive capsule travels beneath the ordered buttons. The capsule
  follows their animated widths, stays within the workspace strip and retargets
  with its current velocity on rapid switches. It briefly compresses vertically
  around the midpoint of a selection change; the amount grows with the workspace
  jump and tab count, capped at five tabs. Button geometry and hit targets do not
  squash. Layout writes are skipped when rounded pixel geometry is unchanged.
- Attention pulses end when the compositor clears urgency, or immediately when
  reduced motion is enabled. Reduced motion also cancels/snap-settles custom
  springs and sets GTK transition durations to zero. GTK and GSettings
  preference handlers exist only while their widgets are mapped and are
  disconnected on unmap.
- Bar center crossfades preserve the allocated center area. Workspace button
  geometry retains its existing bounded overflow viewport and active item
  reveal. Center title/media width is clamped to its spring-owned allocation;
  the `Stack` crossfades opacity without interpolating its own allocation.
  Empty and companion-only states target zero title width. Focus, hit testing,
  keyboard input, accessibility names and layer reservations remain owned by
  their existing widgets/adapters.
- Existing menus and popups keep their compositor-owned entrance/exit motion;
  their controls use GTK's normal behavior. Window springs are declared after
  the theme Lua so theme-specific easing cannot silently replace the shared
  motion. The Settings-owned global animation switch still disables all
  compositor animations. Third-party application animations and preference
  schema remain unchanged.

This is a coherent desktop policy, not a claim of parity with another platform.
Refresh cadence, presentation latency and physical GPU behavior require native
measurement; unit tests of spring equations cannot establish those results.
