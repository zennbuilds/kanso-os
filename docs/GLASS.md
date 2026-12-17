# Glass windows and shell

Glass is the neutral working material name. Development uses independently
written optics and motion, with the official public design demonstration as a
visual reference. Naming/style concerns do not block the authorized work.
Development, host activation, integration and publication retain the repository's
ordinary private workflow.

The goal is a coherent glass theme in Hyprland's tiled windows and borders and
our native custom shell (`kanso-shell`). The existing
separate gradient frame around glass surfaces must disappear through native
compositor integration. The reusable core must carry that integration for other
Hyprland users. Universal Linux compositor support is outside the scope.

Visual fidelity and motion quality are core requirements. The acceptance target
is motion as smooth as, or smoother than, the reference: light, geometry and
surroundings must react together through opening, closing, focus, tiled resize,
workspace transitions, dragging and shell interactions. A passing build or an
attractive still image cannot establish that result.

## Implementation and acceptance

| Requirement | Implementation/evidence needed | Current state |
| --- | --- | --- |
| One glass silhouette in tiled windows | Native glass replaces the gradient border; glass geometry and foreground share the animated compositor box; native captures during tiling | Implemented; tiled Settings/terminal captured; motion review in progress |
| Ordinary application windows participate | Compositor-owned refractive frames without modifying app code or input; transparent surfaces receive live backdrop material | Tiled terminal uses live material and a glass frame; wider application coverage remains open |
| Native foreground remains usable | Sharp labels, keyboard/mouse actions, resize and popup behavior; fallback on capability revocation | Prior owned-window evidence; deeper integration needs new verification |
| Native glass shell (`kanso-shell`) | Functional bar and controls; workspace/title/media/status, notification ownership and device-mode actions; native interaction and restart tests | Functional default bar and notification ownership implemented; VM handoff and Settings DND passed; broader control/device coverage remains open |
| Partial redraw and launcher stability | Fresh backdrop samples, independent bar contrast and real launcher transitions with native captures | Regional reconstruction and common capsule treatment validated in the VM; intermittent host disappearance still needs verification after integration |
| Reference-like optics | Curved lens, diffusion, adaptive contrast/shadows, dynamic light, thickness and colour response over varied live content | Native lenses and backdrop-aware shell ink exist; local contrast, shape response and optical refinement remain open |
| Reference-level motion | Native rapid frame capture and presentation timings; shape/light synchronization, continuity, interruption/reversal, no idle animation loop | Native spring opening/resize, early close and coherent mouse input have evidence; earlier VM timing target failed; comparative cadence, cropped capture, reversals and shape refinement remain open |
| Reusable Hyprland core | Independent build, lifecycle/compatibility checks and source pin updated with each milestone | Frame integration and optical refinements checkpointed in the private companion; desktop source pin refreshed |
| Safe adoption and recovery | Explicit session opt-in, pinned compiler/ABI/dependencies, readable fallback, unload/reload/removal tests; no host activation during development | Cooperative retirement now drains clients before unload; native stopped-client refusal/retry and GTK reload passed; forced direct unload remains outside that safe path |

[Apple's public motion/design reference](https://developer.apple.com/videos/play/wwdc2025/219/)
demonstrates geometry-dependent lensing, optical materialization, responsive
flexing, moving highlights and environmental adaptation. We use those observable
behaviors to guide independent implementation. Recorded video cadence and native
presentation cadence are separate measurements; a VM counter alone cannot prove
comparative smoothness on physical hardware.

The owned GTK window and layer-shell protocol, GLES material and Hyprland hooks
live in [the reusable core](../native/material/README.md). Desktop-specific
Settings, menus, backend and shell services stay in this repository. Evidence is
stored in the reusable VM's run directories; reports in `docs/validation/`
identify the actual code and coverage. The
render stability report records
independent pane contrast, real SUPER cycles, cropped capture and the unresolved
host reproduction limit.

## Explicit shell session

With the native component built and explicitly enabled in a validated session:

```sh
# Preview beside the active bar; owns no notification name or reservation.
python scripts/glass_shell_session.py
# Reserve bar space and own notifications for this run.
python scripts/glass_shell_session.py --reserve
```

`KANSO_NATIVE_GLASS_BUILD` selects the same receipt-verified native build directory.
Missing material capability produces an opaque, usable bar. No command edits
startup, preferences or services. Notification history is private session memory and is lost on exit.
The notification server refuses to take an already-owned name. Its controls are
also used by Settings while it is active; the saved `shell.notification_duration`
preference remains authoritative. Calendar/history panels toggle on repeated clicks
and close with Escape; expired history items can be dismissed individually.
Multi-monitor hotplug logic is implemented but
has not been exercised on physical displays.

Settings launched through its existing shortcut follows the explicitly enabled
renderer without a per-launch environment flag. Reactivating an existing
Settings window also tries attachment, so a window opened before activation
can join the current session. Missing/retiring material capability or a failed
receipt check retains the ordinary theme. `KANSO_NATIVE_GLASS=0` explicitly opts
Settings out; other owned GTK menus still use `KANSO_NATIVE_GLASS=1`. Settings
does not load or enable the compositor plugin itself.

All three bar groups share the same translucent outer pill treatment, with
independent light/dark ink adaptation. The right-side status group retains one
common pill around its controls.
Individual controls are transparent at rest, with hover and active feedback.

Version 3 provides an explicit backdrop-aware ink opt-in. The shell styles its labels
and symbolic icons under the native client's `native-glass-dark-ink` and
`native-glass-light-ink` classes; fallback clears both. One suggestion covers
each surface, so a highly mixed backdrop still needs local contrast refinement.
Ordinary Settings/menu attachments do not request ink hints or incur their
reduction work; the Python adapter's `adaptive_ink=True` selects that extension.
See the adaptive ink validation.

The shell separately requests `prepare=True`. The native client supplies
`native-glass-pending` only after compatible capability negotiation, with a
bounded fallback deadline once it submits a descriptor for commit. Transparent
preparation, live glass and opaque fallback share layout metrics. The initial
inactive `awaiting commit` acknowledgement retains that preparation; actual
rejection or removal clears it. GTK surface layout updates the lens descriptor
before the first foreground commit. The materialization report
records consecutive native opening frames and preparation lifecycle checks.

The shell also requests `motion=True`, independently of preparation and ink.
Protocol version 4 opens whole owned layers with a native spring, animates
settled resize from the current pose, and preserves that pose through an early
close. Pointer coordinates follow the visible pane and its native input regions,
including completed stationary hover updates and implicit grabs. GTK's disabled
animations request immediate reveal/closing. Clear, preference removal, renderer
retirement and config reload restore leased native animation configuration;
older clients/servers retain ordinary native motion. The companion core supplies
the same optional C API and a native `tests/gtk_motion.py` fixture. Ordinary
window motion, partial panes, popups and touch retain their existing paths.
The layer motion report records
consecutive native frames, a real held-button resize, rapid closes, preference
changes, config reload, renderer restart and zero settled idle activity.
Reference-level smoothness and velocity-continuous reversals remain open.
