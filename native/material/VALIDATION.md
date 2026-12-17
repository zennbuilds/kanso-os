# Native optical validation, 2026-10-05

## Backdrop reconstruction and native frame corners, 2026-10-07

Plugin 0.5.1 rebuilds the complete bounded sampling rectangle before each
intersecting glass lens copies its backdrop. Sparse damage cannot leave holes
containing old foreground; overlapping lenses propagate damage independently of
queue order. Unrelated regions remain untouched. The native region regression
covers these invariants. This trades more work on partial damage for complete
samples, without a new timer or unconditional monitor redraw.

Ordinary frames follow native surface rounding, including its one-physical-pixel
inset. The former 24px minimum affected only the main surface, so opaque browser
subsurfaces could cover the lens corners. Their native geometry now agrees with
the outer frame. Whole owned panes retain their declared radius with the same
native inset compensation. No user rounding, border or preference is rewritten.

The exact supported Hyprland/ABI/compiler profile is unchanged. Final plugin and
client compilation plus both C++ regressions pass in
`20261007T125758Z-exec-53d4a95d`; the VM loads version 0.5.1 in
`20261007T125849Z-exec-b660058c`. All nine protocol modes pass in
`20261007T130829Z-exec-fc2ee357`.

Seven independently changing left/centre/right bright and dark background
patterns pass in `20261007T125909Z-exec-04a4da5b`. All three panes retain live
material, settle ink independently and report zero contrast failures. The same
matrix also passed with 0.5.0; this is regression coverage, not proof of a prior
ink-classifier defect. Old/new native captures are retained in
`20261007T130015Z-glass-independent-captures-d5d45dd0`.

The desktop's real launcher is toggled through QMP SUPER input in
`20261007T130105Z-glass-super-stability-61da4f4c` (20 cycles) and on the reported
gray wallpaper in `20261007T130245Z-glass-gray-super-stability-2f048cdb` (20).
Each readback confirms alternating actual launcher visibility and three live
panes. The final desktop capsule style passes a further 20 cycles and the same
seven background patterns in `20261007T130639Z-glass-capsule-final-ccee59e2`.
The desktop owns the common translucent capsule treatment; it is not core code.

`20261007T131228Z-glass-super-burst-cecbd95a` records native 1600x80 cropped
video while sending 40 actual SUPER presses at minimum 140ms intervals. All 507
decoded frames retain a distinguishable centre pill body; minimum measured
body/background difference is 33.94 byte levels. Sampled contact frames retain
the native highlight and title changes. The clip spans 8.051s; median encoded
interval is 14ms. These recorder timestamps do not establish reference parity
or native presentation latency. This exercises one previously open cropped
recording path; wider transformed-output/capture coverage remains open.

Settled replacement shell plus the ordinary browser incurs zero render passes,
material/frame draws, descriptors, ink work or motion pointer/grab updates over
three seconds in `20261007T131424Z-exec-e4b0791a`.

Final ordinary-browser floating/tiled geometry and an animated independent
background are recorded in `20261007T131606Z-glass-browser-frame-final-d8d51972`.
Native captures show the configured small corner radius without the earlier
forced-corner overpaint. Nine ordinary opaque/translucent closes and four glass
layer closes pass in `20261007T131646Z-exec-d7e2b203`, followed by spring
opening/resize, early close, reduced motion and increased-contrast fallback.
The spring case delivers 69 GTK motion events and 70 native hits. Every case
returns closing caches, active clients and motion leases to zero.

The animated scene comparison uses the same browser, three final-style capsules
and six-second elapsed-time background in `20261007T131936Z-exec-8d8e5333`
(0.5.0) and `20261007T132126Z-exec-c7e982b5` (0.5.1). GPU query means per
material draw are 2.005ms and 1.696ms; copied pixels per draw are about 460k and
451k. These single VM runs do not establish a speedup or hardware latency.
Actual GTK presentation medians are 92.279ms and 76.954ms, p95 107.215ms and
104.061ms. Both still miss the 75Hz/reference target. The first operation stops
after its old-renderer sample because the fixture tries to unload that custom
build through the default path. The module stays inert; the second operation
uses its actual path, enables 0.5.1 and completes the new measurement. The
failure and readbacks are retained; no controller bypass is used.

Supported disable, original wallpaper/bindings, prior panel restoration and desktop
health pass in `20261007T132443Z-exec-d1bc3bf6`: no loaded plugin, config errors
or failed user units. Standalone compilation, descriptor/damage regressions and
nine controller tests pass with the final core source.

The intermittent host disappearance was not reproduced conclusively in the old
VM renderer. A passing new sequence does not establish that every host cause is
resolved. Host validation after integration, reference fidelity, motion reversal,
partial panes, physical GPUs, HDR and multiple displays remain open. Rebuild the
plugin/client together and restart owned apps and the bar after integration.
Wire protocol remains 4; no preference migration, autostart, host activation or
publication is included. The larger glass goal remains active.

## Owned layer spring motion and input, 2026-10-07

Plugin 0.5.0 adds protocol version 4's separate motion capability/preference.
Whole owned glass layers can request a bounded native spring. Opening starts at
88% size; settled resize starts at the previous displayed pose; closing starts
at the current pose and targets 92%. Native foreground, alpha, render clock and
fadeout lifetime remain authoritative. Authored presets are independent of the
public visual reference. Ordinary windows, partial panes and incompatible
outputs retain native motion.

Visible-geometry hit testing preserves native ordering, input regions and
above-lock policy. Stationary-pointer updates complete a Wayland pointer frame.
Implicit grabs receive inverse-scaled coordinates, including outside the pane.
Weak animation leases are bounded to 1024; pose records to 128. They restore
native configuration on clear, mode removal, retirement or configuration reload.
Only the exact owned spring entry is removed; existing user curves are retained.
GTK's disabled-animation preference requests immediate reveal/closing and
updates existing panes. No product animation/polling timer is introduced.

The final native matrix, `20261007T095502Z-exec-a8b57413`, passes spring
opening/resize/closing, partly visible early dismissal, reduced motion, native
motion and increased-contrast fallback. Recorded spring motion delivers 38 GTK
motion callbacks and 47 native hit tests; the opening reaches 502.652 logical
pixels from 440 toward a 500-pixel goal, and resize reaches 625.290 toward 620.
All cases return clients, closing cache and motion leases to zero. Version
1/2/3/4 commit ordering and five malformed-client modes pass: nine protocol
modes total.

`20261007T095554Z-motion-press-2f45608c` uses actual QMP input: one button
press held for 650ms across a width-only resize. GTK completes exactly one click,
receives 30 pressed motion events and the compositor records 30 grab corrections.
Final leases are zero. `20261007T095758Z-exec-fe1a5500` passes 24 rapid early
calendar closes (cache peak two), existing-pane reduced motion, mode 0 restoring
only its pane, mode 1 rearming without reopening, configuration reload during
closing, increased-contrast fallback, supported retirement and re-enable.

`20261007T095629Z-exec-174acffd` observes the actual replacement shell over
a static backdrop: zero material passes/draws, frame draws, descriptor/client
commits, ink probes/replies/failures or motion pointer/grab updates over three
settled seconds. Three live panes retain six open leases and native goals.
The wrapper restores the prior panel. `20261007T095927Z-exec-f6fc7f4f` passes nine
ordinary tiled/floating closes and six native-motion layers with blur enabled,
including opaque/translucent/explicit glass and contrast/frame fallbacks.
Final supported disable and health pass in `20261007T100034Z-exec-4d23719f`:
plugin list empty, panel running, no config errors or failed user units.

Full-output native video is retained in
`20261007T095845Z-exec-2224e43c/captures/glass-layer-motion-verified.mp4`.
It has 331 decoded frames, last PTS 12.911322s. Opening indices 49..73 and
resize indices 80..104 are inspected consecutively. The detail clip uses
indices 48..139, 1.957411..5.184933s, cropped only after capture; all 92 intervals
are preserved within 1.1 microseconds, with a checksum/timestamp receipt.
The recording's median interval is 40.761ms and p95 is 53.900ms. These recorder
timestamps do not establish native presentation cadence or reference parity.

Failures are retained. `20261006T200127Z-exec-edcccb06` aborts when a
unique-owned native animation variable's weak pointer is incorrectly locked.
The implementation now borrows a checked weak handle on the compositor thread;
subsequent matrices, repeated closes, reload and removal pass. The watchdog's
safe-mode restart failed desktop health; a clean normal-session restart retained
the disk and restored the unchanged VM profile. Missing pointer-frame boundaries
and an overly strict late-dispatch amplitude assertion were corrected before
the final runs.

Recorded input failures `20261006T202601Z-exec-efc910c6` and
`20261006T203007Z-exec-f7b1b0fa` are traced further in
`20261007T095029Z-exec-ea72364b` and
`20261007T095244Z-exec-8ef2d5ef`: correct Wayland events reach GTK, but the
fixture's synchronous 16ms status timer starves its event flush under load,
including stock GTK without an attachment. GTK 4.22.5 schedules that flush at
a lower priority than a default GLib timer
([pinned upstream source](https://github.com/GNOME/gtk/blob/4.22.5/gdk/gdkframeclockidle.c#L314)).
The fixture now observes at `GLib.PRIORITY_LOW`; unchanged motion assertions
pass with recording in `20261007T095342Z-exec-d8a947a0` and the final matrix.
Its phase clock also starts at actual native mapping, avoiding an unrelated
GTK startup delay consuming the settle deadline. No renderer workaround or
weakened input assertion was needed for the polling defect.

Rebuild plugin and GTK client together. Older protocol/client APIs retain their
ordinary paths; the new C API is optional for older desktop libraries. No tracked
preference, schema, startup, host activation or publication changes. Native
75Hz/reference smoothness remains unverified, with earlier VM timing still
failing. Velocity-continuous reversals, anisotropic corner fidelity, partial
panes, popup/touch input, workspace/focus comparisons, local contrast, cropped
native recording, physical GPUs, HDR and multiple displays remain active work.
This milestone does not complete the larger glass goal.

## Live ordinary-window closing, 2026-10-06

Plugin 0.4.2 extends live closing to ordinary tiled/floating window frames and
explicit GTK window material. Snapshot metadata carries up to two lenses per
native foreground texture. The native transform scales geometry, rounding and
rim; closing fade applies once while active opacity/workspace effects and focus
tint remain. Only a registered fadeout's matching transparent pre-blur rectangle
is removed. Clear/new foreground invalidates the descriptor bridge. Weak caches
remain bounded to 128 entries each, with native fallback when exhausted or
unsupported. No optical animation/capture timer is added.

The first matrix (`20261006T190939Z-exec-dae1d5ad`) passes 24 ordinary window
closes: tiled/floating, opaque/translucent/explicit glass and 100/800ms closes,
plus 12 owned layers. Native blur was off in that baseline. The final renderer
and GTK client are built in `20261006T191726Z-exec-3a410197`.
`20261006T191853Z-exec-1ba471c3` passes 28 ordinary window closes and 12 layers
with native blur on: three recorded settled cases, twelve early cases, three
initial increased-contrast fallbacks, three ordinary frame-disabled fallbacks,
three explicit-glass closes with frames off and four active-opacity 0.65 cases.
The 22 glass window closes queue 34..44 passes each; six fallbacks queue none.
Layers queue 5..7 passes. Every fixture returns its closing cache and material
client count to baseline. All seven protocol modes pass in the same operation.

The first extended run (`20261006T191356Z-exec-640ffb16`) stopped at an incorrect
preparation assertion: that API reports capability rather than pending styling.
The corrected regression (`20261006T191624Z-exec-be07b5f9`) then exposes a real
initial-contrast defect: no material object was registered, so window frames
mistook the opaque owned fallback for an ordinary client. The GTK client now
registers its disabled material before that first paint. The final native run
passes three initial-MORE closes with no glass snapshot/pass. Both failures are
retained. Existing clear/remap and cooperative removal contracts remain intact.

The final full-output native video is retained under
`20261006T192039Z-exec-c8ba2391/captures/glass-window-closing-verified.mp4`:
297 decoded frames, last timestamp 14.511678 seconds. Consecutive indices
64..104 are inspected in `window-closing-contact.png`; the detail clip uses
indices 56..106 (3.336478..5.638556 seconds), cropped only after full-output
capture. All 51 source timestamps are preserved within one microsecond, with a
separate receipt. Glass/foreground shrink and fade together while the stripes
continue at elapsed-time motion. Closing is temporarily slowed to 900ms with
80% popin for inspection, then keywords are restored. Recorder cadence does
not establish presentation or reference smoothness. Native cropped recording
remains an unresolved path.

`20261006T192022Z-exec-ee92e78e` observes a real replacement shell over a static
backdrop: zero render passes, draws, frame draws, descriptor/client commits or
ink probes/replies/failures across three seconds, closing cache zero. Its wrapper
restores the prior panel. `20261006T192128Z-exec-00c4f470` repeats 24 rapid early calendar
closes (cache peak two), increased-contrast fallback, supported disable during
close and re-enable with three live surfaces. Final supported disable and guest
health pass in `20261006T192304Z-exec-4c7a5070`: no loaded plugin, panel running,
no config errors or failed units.

Rebuild the plugin and GTK client together. Wire protocol remains 3; no tracked
preferences, startup, schema, host activation or publication changes. Turning
frames off during an already closing frame stops its lens; the foreground-only
snapshot has no replacement native border until it disappears. Anisotropic
closing/resize, partial owned panes, workspace interruptions, physical GPUs,
HDR/multiple displays, elastic response/coherent input, local contrast and
reference-level smoothness still need acceptance evidence. This milestone does
not complete the larger glass goal.

## Live layer closing and cooperative retirement, 2026-10-06

Owned GTK layer closing now retains only native foreground in Hyprland's
snapshot and follows its native transform/fade with a fresh live material pass.
The last matching foreground descriptor survives GTK's prior material-object
destruction through a weak cache; explicit clear/new foreground invalidates it.
Two weak caches are bounded to 128 entries each and own no client, texture or
animation. Closing creates no optical timer or foreground reduction. The native
texture applies fade once, including a close during opening.

Four calendar closes over continuous 80-pixel/second stripes pass in
`20261006T181731Z-exec-dd126d28`. Each produced one foreground-only snapshot
and live closing passes. Full-output native video is retained in
`20261006T181822Z-exec-0916d4fd/captures/`. The final index-selected frames
below establish the consecutive-frame result.
The recording has 246 frames over 11.473244 seconds; these are recorder
timestamps, not presentation cadence or comparative smoothness.

Twenty-four early closes with slower native opening/closing timing, increased
contrast fallback, and unload/reload during a close pass in
`20261006T183344Z-exec-ab621763`. Cache peak is one; opaque contrast closing
creates no glass snapshot; reload restores three live capsules. The fixture's
temporary animation keywords are restored through a guest config reload.

The first forced-unload test disconnected GTK (`20261006T182406Z-exec-b4f8687d`).
Wayland tracing (`20261006T182805Z-exec-a6f9a479`) identifies `invalid object 82`:
GTK's queued material destroy arrived after forced unload deleted that resource.
Both failures remain. The supported controller now invokes `glassretire`,
revokes capabilities, withdraws global advertisement and drains surface/manager
destruction before unloading. A client that does not release its resources
leaves rendering off and the module loaded for retry. Direct forced
`hyprctl plugin unload` bypasses this lifecycle.

`20261006T183812Z-exec-3fb4e622` passes a stopped-client native check: disable
declines after 3.293 seconds while preserving the inert module; the resumed
client survives, releases resources, permits retry/unload and negotiates live
glass after re-enable. The reusable `tests/gtk_closing.py` passes 24 native
cycles with 6..8 closing passes per cycle, no remaining cache or material
clients. All seven native protocol modes pass in the same run. Nine standalone
lifecycle tests and fourteen desktop lifecycle/adapter tests pass, including
drain ordering, unresponsive-manager refusal, rejected retirement and active
legacy-client protection.

The final native renderer repeats four moving-backdrop closes in
`20261006T183958Z-exec-7dbe685e`. Its full-output video is preserved in
`20261006T184122Z-exec-4c635c15/captures/glass-closing-final.mp4`:
180 frames over 12.336122 seconds, with consecutive frames 24..57
(1.651778..3.759744 seconds) in `closing-final-contact.png`. The detail clip
crops the recorded output afterward and preserves its variable frame timing.
The controlled static-backdrop shell check (`20261006T184202Z-exec-b6315980`)
records zero render passes, draws, frame draws, descriptor commits, applied
client commits and ink probes/replies/failures over three seconds, with no
remaining closing cache. Its wrapper restores the prior panel on exit.

Rebuild the optional plugin and GTK library together; protocol version remains
3. No host activation, startup or tracked preferences change. This layer-only
checkpoint is extended by the ordinary-window closing milestone above. Native physical
springs exist in the pinned compositor, but have not been wired into the glass
client contract: layer hit testing still uses goal geometry, so a visual spring
alone would not establish coherent input. Elastic response, reversal, local
contrast and comparative motion remain active work.

## Prepared GTK materialization, 2026-10-06

Owned clients can explicitly request `native_glass_prepare`. Supported capability
and normal interface contrast permit `native-glass-pending` before mapping. A
one-shot 500ms deadline starts when the first descriptor is submitted for commit;
an unmapped, not-yet-described window does not expire merely because it was
constructed. Rejection, removal, unmap and expiry restore readable fallback.
The initial inactive `awaiting commit` acknowledgement retains that bounded
preparation. Active rendering replaces it with `native-glass-live`. GTK surface
layout updates the descriptor before the same foreground buffer commit, avoiding
the first provisional 1x1 lens. Hiding drops the descriptor and remapping obtains
a fresh activation; any realized GTK clock remains connected until unrealize.
Ordinary attachment retains its opaque handshake and creates no preparation
deadline. The Python desktop adapter tolerates an older library without this
optional export.

Native wire evidence (`20261006T153544Z-exec-087ebdd6`) shows the full 360x308
calendar descriptor replacing the provisional descriptor before its first
buffer commit. The actual GTK preparation class survives the initial inactive
acknowledgement and changes directly to live state. Full-output recording of
real pointer opening and Escape closure (`20261006T153805Z-exec-b018488c`,
`captures/glass-prepared-final-opening.mp4`) contains 220 decoded frames over
9.958267 seconds. Consecutive original frames 70..97 (3.029978..4.350056 seconds)
show glass appearing directly without the observed opaque startup flash.
The 43.545ms median / 68.922ms p95 spacing measures the recorder, not presentation
timing or comparative smoothness.

The desktop calendar also fixes padding and child borders across live,
preparation and fallback styles. The first attempt oscillated by one pixel and
repeatedly rejected its descriptor (`20261006T152852Z-exec-6befda8a`). The next
recording retained a startup flash because the inactive acknowledgement cleared
preparation (`20261006T153141Z-exec-20876e0a`). Both failed paths are retained.
GTK phase/wire tracing (`20261006T153340Z-exec-03da2bab`) identified the provisional
descriptor and class removal before the first accepted full-sized lens.

Native preparation lifecycle evidence (`20261006T154043Z-exec-553e19e3`) verifies
unmapped preparation past 500ms, increased-contrast refusal, deadline fallback on
an actually committed window in inactive workspace 9, explicit preparation after
an existing descriptor, closure during its armed deadline, and the 16-window
limit with reclaimed slots. Its first attempt assumed a 280x120 default size;
Hyprland tiled it to 1572x904. That failed fixture assertion is retained in
`20261006T153945Z-exec-b920afe9`; the corrected check uses actual surface dimensions.
Twenty-four native calendar cycles (`20261006T154135Z-exec-e3b84ae8`) passed with
three pending-reduction closures, no remaining preparation and recycled capacity.
Unload/reload (`20261006T154400Z-exec-2612bdd9`) clears all material, preparation
and ink classes on four actual shell windows and a separate unmapped prepared
window, then restores four live surfaces and permits fresh unmapped preparation.
The final map/unmap client repeats the deadline/closure/capacity check in
`20261006T154833Z-exec-ed0fdb61`. Twelve native hide/remap cycles pass in
`20261006T154659Z-exec-a0d89fcd`; eleven hides retain a realized GTK surface.
Each hide clears preparation/live classes and each remap obtains a fresh live
activation, rather than depending on an unrealize signal.
With the final client and three actual live shell capsules, the controlled
three-second static-backdrop check (`20261006T155002Z-exec-1d3e5545`) records zero
render passes, material draws, descriptor commits, applied client commits, ink
probes, replies or failures. Preparation adds no settled-state timer work.

This addresses the observed startup flash, not the complete motion goal. Elastic
shape response, local contrast, reference-level motion, cropped recording and
physical GPU/HDR/multi-monitor acceptance remain open. The reusable renderer
was not changed by this client preparation extension.

## Adaptive foreground extension, 2026-10-06

Protocol version 3 retains the version 1/2 contract and adds a serial-tagged
light/dark ink suggestion for owned glass. The compositor reduces the live
backdrop on the GPU and reads four bytes through a bounded asynchronous buffer;
clients receive only a polarity bit. Hysteresis avoids repeated changes around
the threshold. Ink suggestions require a separate client opt-in; ordinary
attachments incur no reduction work. Probes reconstruct the complete backdrop
on partial damage before sampling, avoiding old foreground in the GPU copy.
Geometry changes receive a new reply even when polarity is the
same; stale results trigger one current-geometry retry. Fresh monitor damage
schedules a trailing sample when it overtakes pending or throttled work. Our
own refreshes and accumulated swapchain damage do not rearm that work. Partial
shoulder copies must not select the ink for a whole pane. The completion timer
is removed on unload and disarms after pending and trailing work drains.

The standalone build passes all native targets, descriptor/compiler and ink
threshold/noise assertions, and five Python lifecycle tests. Native protocol
1/2/3 and invalid-client rejection pass in `20261006T133333Z-exec-b8b46e03`.
Live unload/re-enable passed in `20261006T132654Z-exec-0e9bbd2f`: the actual GTK
shell clears adaptive classes and becomes opaque, then negotiates three live
capsules again. Bright background pixels use dark labels/symbolic icons
(`20261006T132939Z-capture-22220071`), and dark pixels use light ink
(`20261006T133014Z-exec-181545c3`, `20261006T133137Z-capture-abcc1632`).

The first bright-background check failed because an initial serial-tagged
suggestion could be overtaken by GTK's startup resize; two capsules adopted it,
one ignored its stale serial (`20261006T132356Z-exec-9f6d1566`). The renderer
now reports each current descriptor and retries when geometry overtakes a
pending result. Twenty-four native calendar cycles passed in
`20261006T133504Z-exec-b1036a37`, with pending reductions observed just before
closure on eight cycles; attachments recycled and no stderr was recorded.
These changes are independently authored; no reference assets or implementation
enter the source.

One ink polarity covers each whole surface, so mixed backgrounds and local
contrast still need refinement. Ordinary app content retains its own styling.
The static-shell configure/commit loop is resolved in the desktop integration:
its visible centre capsule reserves the same 68 pixels, replacing an empty
GTK reservation window. `20261006T140231Z-exec-418765b8` recorded that empty
window committing 240 times in four seconds. The final native renderer with
three live ink-adapting capsules recorded zero compositor passes, material
draws, descriptor commits, probes, replies and failures in three seconds
(`20261006T143908Z-exec-cba4b3c2`). The first trailing-refresh attempts incorrectly
rearmed themselves from old swapchain damage; their failed checks are retained
in `20261006T143054Z-exec-ff0a6881` and `20261006T143336Z-exec-30743632`.
New `render_passes` and per-region applied `client_commits` distinguish those
paths; neither an empty surface list nor this bounded workload proves universal
idle or comparative motion quality. Eight rapid backdrop bursts (three toggles
25ms apart) settled all three actual GTK ink classes on the final polarity, then
recorded zero work in a two-second idle sample
(`20261006T144002Z-exec-e449843d`). The final renderer also passed 24 native
calendar cycles, with three closures observed while reduction was pending and
attachment capacity recycled (`20261006T144056Z-exec-ff6a12b6`).

The corrected scene now moves stripes continuously from GDK frame-clock time
at 80 logical pixels per second, preserving speed across dropped frames. In
`20261006T144843Z-exec-c7e86fcd`, an eight-second foreground pair measured
53.498/67.349ms median/p95 with glass (149 intervals), versus 24.148/31.823ms
without it (310). A background-layer pair measured 39.741/61.705ms (188) and
26.349/33.793ms (286). No recorder or host compilation ran during measurement.
Both glass cases recorded zero contrast failures. This remains below the
75Hz cadence and does not establish comparative reference-level smoothness.
Earlier per-tick stepping fixtures also changed velocity with frame rate and
are not controlled motion-fidelity comparisons. Cropped native recording omitted
some material passes (`20261006T145547Z-exec-715e8f5a`); full-output recording
retains the bar and calendar (`20261006T150119Z-exec-1bb87ba1`), with 163 decoded
frames over 7.647289 seconds. Its 42.967ms median / 76.989ms p95 capture spacing
is recorder cadence, not display timing. The native opening frames also reveal
an opaque startup flash before material activation. The preparation extension
above fixes that observed flash; cropped recording remains open.

## Compositor frame and shell extension

The current development extension replaces the separate Hyprland gradient
border with a glass frame on normal tiled and floating windows. The actual
animated texture geometry supplies the frame, rounded foreground, fade and
focus dimming. Ordinary transparent clients receive a live material; opaque
interiors remain native. Tiled Settings and a real Kitty terminal were captured
with a coherent outer frame over an independent background layer. Explicit
frame switching and unload retain the ordinary compositor fallback.

Diffusion now prefilters regional GPU snapshots before a nine-tap weighted
kernel. Chromatic shoulder samples use that same diffusion footprint: sharp
red/blue samples had produced coloured ghosts on the fine monochrome wallpaper.
The shoulder can evaluate three kernels; earlier timing pairs below precede
that correction and do not measure its cost. Small and large regions have
separate reusable allocations. Refraction
and highlights follow native fade continuously; edge contrast responds to live
scene luminance. These changes supersede the earlier 25-tap optical shader.
Both version 1/2 protocol fixtures passed during the frame extension. Version 3
above adds foreground adaptation. A bounded native presentation measurement is now available
through `material-demo --scene --background --animate --measure-seconds 12`.

The desktop-specific functional shell temporarily took over the legacy notification
name in the VM. Its three native glass capsules, Settings DND routing and
workspace switching through actual virtual pointer input were exercised. These
services are outside this reusable core. Wider control/device coverage remains
open.

A 12-second native motion recording captured focus, tiling, workspace changes,
floating movement and resize. Its 127 decoded frames covered 11.201 seconds,
with median capture spacing 85.278 ms and p95 139.433 ms. This recorder path
cannot establish reference-level smoothness. One negative resize invocation
was rejected by Hyprctl's flag parser; the retained timeline records that failure.
The visual review shows the frame follows its native foreground. Pointer lighting
now redraws its reflective shoulder on actual input (including the hardware
cursor path) without a timer. Native input advanced its damage counters; optical
shape flexing and comparative smoothness remain unfinished.
Native presentation must be measured separately from capture and encoding.
The new bounded gradient-scene measurement reported 80.312 ms median / 106.941 ms
p95 with glass, and 69.387 / 88.665 ms with the renderer disabled in a sequential
12-second foreground pair. A background-layer run reported 293.280 / 332.616 ms.
The scene itself performs large Cairo radial-gradient paints; these are not
controlled comparisons with the earlier, simpler stripe fixture. They establish
that the current recorded/test paths are slow, rather than proving comparative
smoothness or identifying the compositor pass as the sole cause. A simpler scene
and pass-level counters are needed to separate the costs.

The simpler 10-second foreground stripe pair first reported 26.910 / 40.204 ms
median/p95 with glass and 23.673 / 27.828 ms without it. After uniform caching and
moving a freshly launched Settings instance to a static page, a later pair
reported 324 intervals at 26.921 / 40.729 ms with glass and 391 at
26.679 / 27.707 ms without it. That enabled run submitted 2,085 material draws,
1,145,644,890 copied pixels and 1,337,501 microseconds of CPU submission; these
are pass counters, not total frame time. Changed window layouts/backgrounds and
the virtual GPU prevent attributing the difference solely to uniform caching.
Neither run meets the 75 Hz output cadence or proves reference-level motion.

Unlike the earlier isolated owned-window idle result, the deeper desktop session
continued drawing while no input or descriptor change occurred. Removing its
static background fixture reduced but did not stop that work (555 then 470 draws
over three seconds). The investigation and fixed static-shell workload are recorded in the adaptive
foreground section above. These earlier timing pairs used the reservation loop
and are superseded for that workload. Native VFR and damage tracking were
enabled, with render/debug overlays off. An absent optical timer alone is not
proof of an idle renderer.
No physical GPU, HDR, multi-monitor or other distribution support is certified.

The GTK client now bounds attachments before requesting another descriptor.
A native one-process fixture negotiated 16 windows, left a mapped seventeenth
in ordinary fallback without losing the GTK connection, preserved attachment
idempotence, and reclaimed capacity after releasing the windows. Evidence:
`20261005T225107Z-exec-8cf50a7f`. An earlier crowded-tiling assertion incorrectly
required all windows' optical descriptors to be active immediately; several
were resizing/out of bounds or awaiting commit. That failed fixture is retained
as `20261005T224813Z-exec-6e7198eb`. The corrected check establishes the limit and
connection/release behavior, not convergence or visual quality of 17 tiny tiles.

## Earlier owned-window optical extension

Protocol version 2 and the independently authored lens now render live rounded
refraction, 25-tap diffusion, subtle colour separation, procedural highlights
and shadow before native GTK foreground. Native sliders and Restore defaults
were operated with virtual keyboard input. The default window and layer-shell
material were visually inspected over original gradients and high-contrast
stripes. Every sampled material pixel changed with an independent scene update:
6,720/6,720 in the window and 7,800/7,800 in the shell. This is live-update
evidence, not a pixel-fidelity comparison with Apple.

The reusable GTK client was exercised through the actual desktop launcher class
with its existing discovery, widgets and layout, in a separate NON_UNIQUE test
instance. Initial glass, increased-contrast opaque fallback, restoration of
normal contrast, renderer unload and renderer reload all passed. No tracked
preference was changed. Settings also used the client on its native window, with active-region assertions
and a readable foreground over the live scene.
The new renderer retains the native version 1 commit-latching diagnostic; both
version 1 and version 2 protocol fixtures passed, and an out-of-range lensing
request disconnected only its test client. Compositor configuration errors were
empty. The standalone build passes all native compilation/descriptor checks
and five Python lifecycle tests.

After the visual material existed, asynchronous GPU counters over mixed resize,
reveal and launcher lifecycle activity recorded 799 samples, mean 845.607 µs
per optical draw, recent p95 1,443.750 µs, no disjoint samples. CPU submission
averaged 630.851 µs across 802 draws; one-time setup was 2,541.554 µs. These
are pass observations on VirGL, not a controlled full-frame comparison or a
physical GPU budget. A six-second static observation added zero optical draws
and zero descriptor commits. The material introduces no continuing idle timer
or CPU capture/readback. Performance refinement follows visual acceptance.

Optical evidence is retained under `~/.cache/dotfiles-vm/runs/`: final build
`20261005T153927Z-exec-a7c491ac`, native version 2/invalid tests
`20261005T154110Z-exec-dbcaf6a6`, version 1 and GTK lifecycle assertions
`20261005T154325Z-exec-e1938086`, live-scene captures
`20261005T152321Z-capture-ef4fcc14` and `20261005T152928Z-capture-4f9a973a`,
Settings `20261005T154457Z-capture-f9cebc29`,
launcher `20261005T154111Z-capture-b9334a1b`, opaque fallback
`20261005T154246Z-capture-d4eb28cc`, reloaded launcher
`20261005T154326Z-capture-c99503e6`, idle/counters
`20261005T154147Z-exec-a6009363`. The local comparison JSON lives at
`~/.cache/native-glass-optics/live-scene-comparison.json`. The standalone build
log is `~/.cache/native-glass-optics/companion-check.log`. 125% state/capture/restoration are `20261005T154644Z-exec-49d5c10e`,
`20261005T154645Z-capture-978aedc6`, `20261005T154645Z-exec-f1faf822`.
Receipt-owned plugin/client removal preserved an unrelated file in
`20261005T154720Z-exec-252b0355`; final collection and clean VM stop are
`20261005T154721Z-collect-432a6eb3`, `20261005T154724Z-stop-74c71ca7`.
These local artifacts are not inputs to the renderer or part of distribution.

The optical pass was inspected at 100% and 125% on the same single Arch/VirGL
output. Settings and shell descriptors remained active at 125%; the original
scale was restored through the compositor configuration.
Earlier diagnostic scaling results are historical and do not validate new optics
at every scale. Increased contrast was tested on the GTK client; the demo
reduced-motion/animation branches were inspected but not exercised through a
changed native preference. Physical GPU, HDR/multi-monitor, power/thermals,
complete input latency, prolonged stability and exact Apple fidelity remain
unmeasured. Existing Hyprland window decorations are preserved. This is an
aesthetic prototype with a pinned compatibility contract, not broad release
certification. See SCOPE.md for the revised implementation and distribution scope.

## Earlier version 1 diagnostic proof

One existing Arch/VirGL VM exercised the compositor and both native GTK probes:
Hyprland 0.56.2-4, upstream commit efb50993780079460b0cbed1363e2166a2de1d9f,
GCC 16.2.1 20260810, GTK 4.22.5, gtk4-layer-shell 1.3.0, one output at
1600×1000/75 Hz. No physical GPU or other distribution is certified.

The live-scene comparison matched 440/440 window pixels and 505/505 shell pixels
at the requested x+24 offset. All 945 changed with an independent scene update
and still matched. Native text and controls stayed readable. Both descriptors
worked at 100%, 125%, 150% (1920×1200) and 200%; rotation revoked capability and
made the probes opaque. Native keyboard activated the GTK Close button and
descriptor count fell from two to one. Hot reload renegotiated already-open
clients; receipt-owned removal preserved an unrelated cache file. The VM was
returned to its original display configuration and shut down cleanly.

The native protocol fixture passed pending-state commit latching, deliberately
delayed commit ordering, unmapped fallback, descriptor removal and invalid/
duplicate-client rejection. The standalone build compiled every target, passed
the descriptor/compiler assertions and five Python lifecycle tests. Modified
binary/source/compiler/ABI/dependency rejection and safe removal are covered
headlessly. Failure cleanup code is present; every allocation failure, fence/FIFO
stress, long-duration stability and every possible compositor crash path are
not tested.

A visible approximately 12-second pair at 75 Hz measured actual GDK presentation
intervals. Disabled: 928 total intervals, recent median 13.339 ms, p95 14.659 ms,
12 missed refreshes. Enabled: 901 intervals, recent median 13.289 ms, p95
15.051 ms, 39 missed refreshes. Each percentile covers the last 512 intervals.
The enabled diagnostic GPU pass averaged 153.982 µs per draw, recent p95
188.385 µs, using 1,872 asynchronous samples. CPU submission averaged 128.7 µs
per draw; one-time shader setup was 547 µs. These counters cover the custom pass,
not the complete frame. More missed refreshes occurred in the enabled run;
one virtual pair does not prove performance equivalence or a finished material
budget. At rest, four draws occurred over ten seconds from existing desktop
damage, with no descriptor commits or independent rendering callback.

Evidence is retained in the owner's existing lab under
`~/.cache/dotfiles-vm/runs/`: final build `20261005T142237Z-exec-b4ec8d43`,
protocol `20261005T142546Z-exec-cb62e711`, pixels
`20261005T142900Z-capture-a45a0b82` and `20261005T142921Z-capture-5ab4b567`,
visible baseline `20261005T142923Z-exec-ea1be6c0`, enabled
`20261005T143009Z-exec-1f2e25cb`, GTK input `20261005T143042Z-exec-b5a0ab82`,
removal `20261005T143115Z-exec-0fa5f124`, cleanup
`20261005T143117Z-collect-5fe84a05`, stop `20261005T143121Z-stop-8a62c025`.
These paths are local evidence, not distributed renderer inputs.

This proves a diagnostic boundary. Full appearance/fidelity, physical power,
HDR/multi-monitor, complete input-to-display latency and broad compatibility
remain outside the evidence. See SCOPE.md for the revised implementation scope and unresolved
distribution decisions.
