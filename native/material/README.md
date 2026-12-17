# Native glass for Hyprland

Private, opt-in Hyprland/GTK material. The independently written shader provides
curved edge refraction, diffusion, subtle colour separation, highlights and a
soft shadow. Visual development comes first; measurements guide refinement.
The material name and distribution licence are undecided. [SCOPE.md](SCOPE.md)
records the user's reasonable-confidence scope and public distribution decisions.
Reference fidelity remains under development.

Compositor-owned glass frames replace the configured gradient border on ordinary
tiled and floating windows. The frame and native foreground share Hyprland's
animated geometry, opacity, rounding and focus dimming; the configured border
size and client input/layout remain authoritative. Ordinary frames follow the
effective native surface rounding, including its one-physical-pixel inset;
subsurfaces keep their existing shape instead of covering a larger forced glass
corner. Whole owned panes retain their requested material radius. Opaque
interiors remain native; transparent interiors receive the live glass backdrop. Whole-surface
GTK glass merges into the same outer lens. `hyprctl dispatch glassframes off`
restores ordinary compositor frames; `on` enables them within this explicit
plugin session. Popups, background-effect clients, transformed windows and
unsupported outputs retain their compositor treatment.

Owned GTK windows and layer-shell surfaces can also describe a material
region through `native_material_v1`. Hyprland copies the **live composed scene
before that surface's foreground**, wholly on the GPU. Version 2 adds a rounded
glass lens; version 1's bounded offset remains a diagnostic. It does not sample
a stored wallpaper or return pixels to clients. The GTK foreground retains
layout, focus, input, text and accessibility. The shell preview runs alongside
the active panel; it replaces no bar functions and modifies no desktop preferences.
The desktop additionally contains an opt-in functional glass bar and notification
service in `scripts/glass_shell.py`. These desktop services are separate from
this reusable compositor/client core.

## Build and explicit session opt-in

Requires Linux x86-64, GCC with C++23, Make, pkg-config, binutils, Python 3.11+,
Wayland development headers/scanner/protocols, GTK 4.22+, gtk4-layer-shell, GLES/EGL
and the matching Hyprland development headers/dependencies. Arch's desktop
development manifest lists the packages. Other compatible distributions must
supply equivalent versions; only the documented Arch VM has native evidence.

From this directory:

```sh
python3 control.py build
python3 control.py check
# Explicitly load into the intended graphical session, after VM validation:
python3 control.py enable
~/.cache/native-material-build/material-demo --scene
# Independent background layer for tiled-window and bar validation:
~/.cache/native-material-build/material-demo --scene --background
~/.cache/native-material-build/material-demo
~/.cache/native-material-build/material-demo --shell
python3 control.py status
python3 control.py disable
python3 control.py remove
```

The default preview includes Lensing (0–32), Diffusion (0–12), Highlights
(0–100) and Restore defaults. These are this implementation's values, not Apple
factory settings. A 180 ms appearance reveal runs only when GTK animations are
enabled and reduced motion is not requested, then stops its callback. Increased
interface contrast uses the opaque fallback. `--scene --stripes` exposes high-contrast
refraction; `--diagnostic` and `--identity` select the older diagnostic paths.

`libnative-material-client.so` exports
`native_glass_attach(GtkWindow*, radius, lensing, diffusion, highlights)` for
owned GTK4 windows, using their existing Wayland connection and commits. The app
supplies transparent backgrounds under the `native-glass-live` CSS class;
revocation removes the class and restores the opaque style. Ordinary attachment
keeps its opaque handshake. This client adds no animation/capture loop. Surfaces
above 8192 logical pixels use fallback. At most
16 owned GTK windows attach per application, matching the protocol limit;
additional windows retain their ordinary style. Closing/releasing a window
returns that attachment slot.

`native_glass_prepare(GtkWindow*, 1)` separately opts an owned client into
transparent preparation under `native-glass-pending`. The application must
provide that style with the same layout metrics as its live and opaque styles.
Supported capabilities and normal interface contrast permit preparation before
mapping. A one-shot 500ms deadline begins when a descriptor is submitted for
commit, rather than when an unmapped window is constructed. Active rendering
confirms `native-glass-live`; rejection, increased contrast, capability removal,
unmap, unrealize or expiry clears preparation and restores fallback. The initial
`awaiting commit` acknowledgement retains preparation under that same deadline.
Call with 0 to cancel preparation without revoking an active material.
Release cancels the deadline before freeing the client. No timer continues in
settled live state. GTK surface layout also updates the descriptor before the
same foreground commit, avoiding the provisional 1x1 lens on first mapping.
Hiding drops the material descriptor while retaining any realized GTK clock;
remapping negotiates a fresh activation rather than retaining stale live state.

Calling `native_glass_foreground(GtkWindow*, 1)` opts into protocol version 3's
ink suggestions after attachment; call it with 0 to disable and clear them.
Ordinary attachment does no contrast reduction/readback work. The client exposes `native-glass-dark-ink` or
`native-glass-light-ink` when the live backdrop suggests that foreground polarity.
An owned application can style labels and symbolic icons under these classes;
other foreground colours remain its choice. A dead band prevents flicker around
the selection threshold. Opaque/high-contrast fallback removes both classes.
Version 2 compositors still provide the material without ink suggestions.

`native_glass_motion(GtkWindow*, 1)` separately opts a whole owned layer-shell
pane into protocol version 4 motion. Native Hyprland geometry opens from 88%
size with a bounded spring, and settled resizes animate from the displayed pose.
Closing starts at the current pose, including an early dismissal, and shrinks
to 92% while the native fade carries the foreground and live material together.
These percentages and spring coefficients are authored presets, not reference
defaults. Pointer hit testing uses the visible box and the client's input
regions; stationary hover updates finish a Wayland pointer frame, and implicit
pointer grabs retain inverse-scaled coordinates outside the pane.

GTK's `gtk-enable-animations=false` requests immediate geometry/reveal and
closing. Changing that property updates the preference for existing owned panes.
Increased contrast retains opaque/native fallback. Clear, mode 0, renderer
retirement or configuration reload restores the leased native animation
configuration. Only weak animation handles are retained; at most 1024 leases
and 128 pose records exist. A scoped spring entry never overwrites user curves
and is removed only while still owned. There is no independent animation timer.
Older servers/libraries retain glass with native motion. Ordinary windows,
partial material regions and incompatible outputs do not acquire this spring.
Popup/touch motion, velocity-continuous reversals and physical display cadence
still require further work and acceptance evidence.

The following Settings/menu integration belongs to the desktop repository; the
standalone core supplies the C client API above. Settings follows the explicitly
enabled renderer when launched through its ordinary shortcut or reactivated.
Without that renderer it retains its ordinary theme; `KANSO_NATIVE_GLASS=0`
explicitly keeps Settings opaque. Menus retain their per-launch
`KANSO_NATIVE_GLASS=1` opt-in. `KANSO_NATIVE_GLASS_BUILD` selects the explicit build directory
(default `~/.cache/native-material-build`). The adapter verifies the client
library against its receipt before loading it. After VM validation and separate
authorization to activate a session, from the desktop repository root:

```sh
KANSO_NATIVE_GLASS=1 python scripts/settings_app.py --page appearance
```

The desktop wrapper is `python scripts/native_material.py COMMAND`. `build`
forces a fresh build and runs headless checks; it refuses to overwrite a loaded
module. Output lives under `$XDG_CACHE_HOME/native-material-build` (or
`~/.cache/native-material-build`), outside source. `--build-dir` accepts a path
containing letters, digits, slash, underscore, dot or hyphen. `make check` in the
core runs descriptor/compiler tests; the standalone repository also runs Python
lifecycle tests. `make all` also compiles the plugin,
demo and native protocol test. Nothing installs packages, writes Hyprland
configuration, registers startup hooks or loads the plugin automatically.

`check`/`enable` verify the build receipt, binary hash, **running** compositor
compiler, exact clean source commit, ABI identity and complete build/runtime dependency
versions. The plugin independently checks compiler, API/dependency ABI hash,
the exact supported commit and GL renderer before hooks. The sole source profile
is Hyprland 0.57.2, commit
`11cbc6c577b84ffb1edf4df3fc5b6128c3ae6947`; native evidence uses GCC
`16.2.1 20260810`. These are rejection guards, not a promise of crash immunity.
Rebuild and revalidate after compositor/compiler/dependency upgrades. Vulkan,
rotated outputs, render rotations and per-window transformers use fallback.
Native scale/translation modifiers are supported; workspace transitions need
broader motion coverage. Physical GPU,
HDR, multi-monitor and other distributions are unverified. Cropped native
recording can omit material passes; full-output capture is the tested route.
Explicitly prepared shell popups now appear with glass on their first full-sized
foreground commit. Elastic shape response and comparative motion remain open.

`disable` first retires rendering and withdraws advertisement while keeping
request handlers alive. Updated GTK clients restore fallback and release their
material/manager resources. The controller waits for those releases and a short
quiet interval before unloading. An unresponsive client leaves the module loaded
with rendering off; close attached glass applications and retry. Older builds
with active clients must be closed before disabling and rebuilding. Use this
controller for removal; forced `hyprctl plugin unload` bypasses the drain and
can disconnect a client with requests in flight.

After draining, `disable` damages affected surfaces, removes queued
custom passes, destroys protocol resources, removes all hooks and releases GPU
resources. The demo keeps its native controls and paints an opaque fallback;
ordinary window borders and shadows return to Hyprland's usual rendering.
An already-open demo negotiates again when the plugin is re-enabled. `remove`
first validates its receipt, disables the module, then deletes only unchanged
receipt-owned build files. Modified artifacts and unrelated files are preserved.
Source removal is ordinary repository cleanup; no desktop uninstall is needed.

## Descriptor and renderer contract

- Version 1, one rectangle per owned `wl_surface`, surface-local logical
  coordinates. The compositor converts through the rendered surface geometry
  and output scale. It clips output at the framebuffer edge and clamps samples
  there. Bounds are 8192 logical pixels per dimension, offset 0–32 logical
  pixels, 16 descriptors per client, 128 globally and 256 queued commits per
  descriptor. Serial numbers strictly increase; start a new descriptor before
  serial exhaustion. This version has no arbitrary shader or colour input.
- Version 2 preserves that contract and adds `set_glass`: radius 0–512 logical
  pixels, no larger than half the shorter side; Lensing 0–32, Diffusion 0–12 and
  Highlights 0–100. All controls latch with the geometry's queued surface state.
  Version 1 clients receive no version 2 events. `glass.hpp` owns the original
  analytic lens and shader. Diffusion prefilters the regional GPU copy into
  bounded mip levels before a weighted sampling kernel, suppressing repeated
  text/pattern ghosts. Samples clamp to completely populated mip texels.
  Sampling/damage expands on all sides for refraction,
  diffusion and shadow. GL blend factors/equations are restored before foreground.
- Version 3 preserves version 1/2 requests and adds a serial-tagged `foreground`
  event and `set_foreground_enabled`. Suggestions are disabled initially.
  A GPU reduction samples the backdrop before that surface's foreground.
  Eight bounded asynchronous slots transfer only a four-byte internal reduction;
  a zero-wait fence poll completes it before selecting ink. Clients receive one
  polarity bit, never desktop pixels or the reduced colour. Sampling is limited
  to whole-pane copies and ten probes per second per stable descriptor. Initial
  and changed geometry bypass the throttle; an overtaken reply requests one
  current-geometry refresh. When a probe is due, partial damage reconstructs the
  whole pane and sampling reach before the reduction. A clipped copy must not
  recolour an entire pane from a tiny damaged shoulder or cached foreground.
  Fresh monitor damage schedules one trailing sample when activity overtakes a
  pending/throttled probe. Our own refreshes and accumulated swapchain history
  do not rearm that work. The completion timer disarms after both queues drain.
  Closing a surface invalidates the queued owner, and unload removes the timer,
  fences and buffers. One polarity applies to a whole surface; highly mixed
  backdrops still need foreground scrims or further local contrast refinement.
- Pointer lighting damages the reflective shoulder only when its clamped light
  direction changes. This also works with a hardware cursor, which otherwise
  need not repaint the material. The event listener is removed on unload;
  there is no lighting timer. `light_damage_events` and `light_damage_regions`
  distinguish this input activity from descriptor commits and ordinary draws.
- Pending descriptor state is captured with the exact queued surface state,
  then applied with its buffer, including delayed/fenced/FIFO commits. Explicit
  null-buffer commits take the compositor's immediate path. Capabilities are
  reported separately from active rendering. Invalid requests disconnect the
  requesting client. Out-of-bounds and unsupported mapped surfaces use fallback;
  an unmapped descriptor cannot confirm live rendering.
- The GL pass runs immediately before participating main surfaces. It disables
  the normal blur for that surface; clients already using a background-effect
  protocol are refused. Owned clients must opt into one backend. Popups and
  third-party internal widgets are outside this contract.
- Owned GTK layers and tiled/floating window frames keep native foreground in
  Hyprland's closing snapshot and draw fresh glass against the current scene.
  The native snapshot transform drives lens geometry, rounding and border width;
  native fade applies once. Active opacity, workspace alpha and focus dimming
  remain coherent. Transparent ordinary clients share the live outer lens;
  only the matching fadeout's normal blur is replaced, preserving other blur
  rectangles and dim-around. GTK's last matching foreground descriptor survives
  prior material-object destruction; explicit clear/new buffers invalidate it.
  Two weak caches are bounded to 128 entries each, with at most two lenses per
  closing snapshot. They own no client/texture/animation and clear on retirement
  or unload. Exhausted/unsupported snapshots retain native rendering. An owned
  window starting in increased contrast registers its disabled material before
  painting, so ordinary frame integration also honours the initial opt-out. Turning
  frames off also stops registered closing frame lenses; an already closing
  foreground snapshot has no replacement native border until it disappears.
- The snapshot binds Hyprland's current DRAW framebuffer as READ explicitly.
  Intermediate framebuffer y coordinates follow Hyprland, with presentation's
  final flip left to the compositor. Damage expands for sampling reach even if
  normal blur settings are smaller. Copies cover affected region extents and
  optical reach; GPU storage grows in bounded chunks and is reused. No CPU frame
  readback, screen-capture loop or independent optical animation timer is added.
  The version 3 ink path separately reads the bounded GPU luminance reduction,
  without a synchronous GPU wait or copying frames to the CPU.
  Trailing ink samples observe fresh monitor damage before swapchain history is
  accumulated; our own refreshes do not rearm them. The desktop shell's empty
  reservation-window configure loop was separately fixed, and three live
  capsules now pass a native zero-draw idle sample. See VALIDATION.md for the
  workload and limits; this is not a universal idle or motion claim.
- `materialstatus` separates CPU submission/setup time from asynchronous
  `GL_EXT_disjoint_timer_query` samples. GPU queries are polled only on later
  existing draws, never waited on. Recent p95 covers up to 512 samples;
  disjoint results are discarded. Unsupported counters are reported honestly.
  VirGL timings measure this virtual environment, not a physical GPU power claim.

## Native fixtures

In the opted-in native VM, with ordinary animations and glass frames enabled:

```sh
python3 tests/gtk_closing.py --build-dir ~/.cache/native-material-build --cycles 24
python3 tests/gtk_closing.py --build-dir ~/.cache/native-material-build --surface floating --material translucent
python3 tests/gtk_closing.py --build-dir ~/.cache/native-material-build --surface tiled --material opaque --close-delay-ms 800
```

This receipt-verified GTK fixture opens and destroys its own layers or windows,
checks closing passes and resource/cache release, and leaves other client counts
intact. `--surface tiled|floating` moves/resizes only its own PID/title-matched
window. `--material glass|opaque|translucent` selects explicit material or ordinary
GTK content; `--close-delay-ms` distinguishes early and settled closes.
`--contrast more --expect-native` checks process-local contrast fallback;
`--expect-native` also tests ordinary windows when frames were explicitly disabled.
It does not load the plugin, change configuration, stop services or run inside
the headless gate. Native pixels and interruption/fallback checks remain separate
acceptance evidence. `materialstatus` exposes `closing_snapshots`,
`closing_passes`, `closing_window_passes`, `closing_blur_replacements`,
`closing_cache`, `managers` and `retiring`; pass counts report
queueing, not presentation cadence.

The motion fixture uses the same explicit session and receipt checks:

```sh
python3 tests/gtk_motion.py --build-dir ~/.cache/native-material-build --trace ~/.cache/glass-motion.json
python3 tests/gtk_motion.py --build-dir ~/.cache/native-material-build --early-close
python3 tests/gtk_motion.py --build-dir ~/.cache/native-material-build --mode reduced
# Click and hold the displayed GTK control while its width changes.
python3 tests/gtk_motion.py --build-dir ~/.cache/native-material-build --interactive
```

It checks native spring opening/resize, stationary inverse-scaled hover,
early closing and lease/resource release. `--interactive` requires a real
press/release; `--mode native|contrast` checks opt-out/fallback. Its process-local
GTK preferences and temporary pointer position do not change saved settings;
the original pointer is restored. Status observation runs below GTK input/paint
priority so recording load cannot starve the event delivery being tested.
`materialstatus` exposes motion counts and each participating pane's current
box, goal, alpha and animation state. These do not prove presentation cadence.

`protocol-test` requires this plugin and commit-timing support in an active test
session. It checks commit latching, two ordered descriptors through a deliberately
delayed commit, unmap capability refusal and resource removal through protocol
versions 1..4 (`glass`, `contrast`, `motion`). Its `invalid`, `invalid-glass`,
`invalid-contrast`, `invalid-motion` and
`duplicate` modes require the offending client to be disconnected while the
compositor and other clients survive. Headless descriptor tests cover bounds,
overflow, serial order and exact compiler rejection.

The independent scene uses original stripes and horizontal markers. Advance it
with its button or SIGUSR1. `--scene --animate` explicitly starts frame-clock
motion; its button toggles motion, and SIGUSR2 stops it and prints actual GDK
presentation intervals when available. Animated stripes travel continuously at
80 logical pixels per second using elapsed GDK frame-clock time, so skipped
frames do not slow the scene. Discrete Advance steps one stripe. Motion honours
GTK's animation and reduced-motion preferences.
`--scene --background` places it behind tiled windows across the full output.
`--scene --background --animate --measure-seconds 12` runs a bounded native
presentation measurement and exits after its own initialized GTK main loop has
collected timing data. Encoded recorder cadence is a separate measurement and
can be much slower than the actual display; never use a forced video frame rate
as presentation evidence.
Presentation intervals are separate from GPU execution and input latency.
Static fixtures have no continuing animation callback. Diagnostic pixels must
match the scene at the requested offset in both surfaces; glass pixels instead
show the bounded optical transformation. Both change with the live scene and
leave foreground content readable. Native captures are evidence fixtures, never
renderer inputs.

Glass arrival varies refraction and highlights with the compositor's continuous
fade state. Edge reflections vary smoothly between dark and light with sampled
scene luminance. Window focus/unresponsive tint also applies to the glass.
The renderer reuses separate small-region and window snapshot allocations so
shell diffusion does not regenerate a full-window pyramid. `damage.hpp` completes
the sampling rectangle of each affected glass lens before drawing, including
holes in sparse damage and transitively overlapping lenses. Copies use that
same complete rectangle, so untouched foreground cannot become backdrop input.
This can increase work for partial damage; it stays bounded to affected lenses
and adds no idle callback. `make check` includes the native region regression
for sparse, overlapping and unrelated damage. Rebuilds atomically
replace the plugin, demo and GTK library files, preserving existing mapped
inodes; a loaded compositor plugin still must be explicitly disabled first.

No Apple assets, fonts, marks, layouts or proprietary code are included.
Dependencies keep their upstream licences: Hyprland BSD-3-Clause, GTK
LGPL-2.1-or-later, gtk4-layer-shell MIT, Wayland MIT. The commit-timing XML
used by the native test is supplied by wayland-protocols and retains its Valve
MIT notice in generated build files. No new distribution licence is selected.

Retirement uses `hyprctl materialretire` when the renderer advertises that
capability, independently of the session configuration language. Older renderers
retain the legacy dispatcher path. If an older loaded renderer cannot retire in
a Lua session, close its attached clients and unload the unused module before
rebuilding, or end that guest/session first. Unknown renderer state preserves
artifacts and refuses lifecycle mutations.
