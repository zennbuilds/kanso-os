# Desktop lab report — 2026-10-03

The real installer and desktop were exercised in a disposable Arch KVM guest,
using the current uncommitted checkout. The guest has four cores, 4 GB RAM,
UEFI, one virtual monitor, a wired NAT connection and an emulated audio device.
The base is Arch Boxes 20261001.604814; guest kernel 7.2.8-arch1-2 and greetd
0.10.3. Dependencies and the pinned Hyprshell build were installed normally.

## Completed checks

- Fresh installation and repeat installation; single installed kernel; native
  greeter authentication, rejected passwords and working Hyprland login.
- All ten Settings pages against actual NetworkManager, BlueZ, PipeWire,
  power-profiles-daemon and compositor state. The final integration run passed thirteen
  groups of checks, including keyboard capture/save/restore, pointer speed from
  5% through 200%, volume/mute, notification state, power profiles, light/dark
  appearance and all three loading animation choices. Inactive hibernation
  replaces suspend, and resetting the Power page restores its defaults while
  preserving the keyboard settings.
- Display preview with 50% scale, automatic rollback after 20 seconds, confirmed
  scale changes and restoration. A requested 75% scale on the 1600×1000 monitor
  is rounded by Hyprland to 80%; Settings now reports and saves the actual
  value instead of claiming 75%.
- Desktop hardware adaptation: no battery threshold controls without a system
  battery, no battery panel module or laptop charge indicator, useful CPU usage
  when a temperature sensor is absent, explanatory Bluetooth adapter state and
  protection for the only active display.
- Administrator authentication and publication of the actual login and boot
  appearance, plus live wallpaper updates on an unfamiliar monitor connector.
- Repository validation: 99 regression tests and the complete installer,
  publication, shell, Python and desktop-entry checks passed.

## Issues fixed after reproducing them

1. Fresh Stow directory folding interfered with generated theme/configuration
   paths. Installation now keeps individually managed links with `--no-folding`.
2. Boot integration incorrectly required both Linux and Linux LTS. It now
   discovers the installed presets, rebuilds those images and maintains the
   rollback receipt when another kernel is added later.
3. A fresh Arch machine without Ly could not install the greeter. The helper
   accepts Arch's standard greetd authentication stack, preserves rollback and
   still refuses unrecognized custom authentication rules.
4. Retained Plymouth on tty1 prevented greetd switching to tty2: Linux refuses
   to leave a terminal in KD_GRAPHICS/VT_AUTO. The greeter now takes over tty1
   directly; managed refresh also updates its service. tty3 remains a recovery
   console. See the [kernel switch condition](https://github.com/torvalds/linux/blob/master/drivers/tty/vt/vt.c)
   and [greetd's terminal activation](https://github.com/kennylevinsen/greetd/blob/master/greetd/src/terminal/mod.rs).
5. The hibernation splash used Plymouth's default terminal, potentially resetting
   the desktop's own tty1. It now requests an unused terminal from the kernel
   and restores the original one after thaw. Failure to acquire one skips the
   optional splash without blocking hibernation. Fresh DRM takeover now has
   enough time to complete within a fixed 12-second outer bound, and the session
   status is sent after the theme loads so it shows “Saving your session.”
   The managed login reserves tty2 for repeated sleep splashes, preventing a
   later animation from competing with a recovery getty.
6. Wallpaper configuration assumed laptop connector names and sent an obsolete
   preload command. It now has a default for any connector and uses the current
   [Hyprpaper wallpaper command](https://wiki.hypr.land/Hypr-Ecosystem/hyprpaper/).
7. Pillow was missing from the installed theme-generator dependencies; the
   package list now includes it.
8. Missing Bluetooth hardware was presented as a failed service; it now has a
   normal unavailable-device state. Shortcut labels also normalize captured
   keys consistently, including Return → Enter.
9. The panel assumed a battery and an Intel-specific CPU temperature sensor.
   Generated runtime configuration now adapts to system batteries and sensors
   while preserving explicit user panel layouts.
10. A fresh desktop showed a persistent developer-version notice from the
    pinned Hyprshell build. Its initial version marker is seeded once; later
    version changes can still show release information.

## Power results and limits

Restart reaches the actual themed greeter and a new working desktop. A separate
native sleep-splash rehearsal produced six different animation frames on an
unused terminal and returned to the original working compositor. Actual
hibernation wrote an image, powered QEMU off and restored the same boot ID and
compositor PID; the kernel journal records both hibernation entry and exit.
However, a restored virtual graphics session stalled in a DRM fence during
rendering/modesetting. Both VirGL and the software virtual GPU were investigated.
A reliable graphical return from hibernation is **not verified**. The lab does
not treat a black screen or a surviving process as a successful desktop resume.
The retained logs distinguish kernel restoration from graphics restoration.
The final accelerated cycle powered off, but did not regain SSH after resume
within two minutes. Its disk state is preserved as `resume-failure` for
diagnosis; the daily desktop was recovered from the working checkpoint.

VirGL supports the normal desktop/app run. Software rendering also exposed
upstream Hyprtoolkit crashes in Hyprpaper/the update helper, so it is not the
recommended daily test profile. Current Hyprland additionally warns that the
tracked `.conf` format will be removed in 0.57; migration is still release work.

This VM has no real Wi-Fi radio, Bluetooth adapter, battery controller, laptop
ACPI firmware or external display. Pairing, roaming, actual charge threshold
writes, laptop hibernation reliability and multi-vendor GPU compatibility need
hardware coverage. Empty-hardware states were tested; physical operations are
not reported as passing.

## Reusing the environment

See [README.md](README.md) for provision, UI, capture, power and checkpoint
commands. Evidence lives privately in `~/.cache/dotfiles-vm`: `smoke-report.json`,
`power-report.json`, `power-observation.json`,
`power-preview-report.json`, kernel/service logs and `captures/`. Failed attempts
retain their evidence instead of being silently accepted. The final working VM checkpoint is `validated`; `installed` retains an earlier
working installation. Checkpoint restore and subsequent login were exercised.
Host system services,
sleep policy and installed GTK applications were not changed by this VM run.

## Reusable agent workflow validation

A subsequent pass turned the lab into a general desktop-development workflow.
The entry point is `agent.py`; [AGENTS.md](../../AGENTS.md) directs future agents
to it. The healthy baseline is now `agent-ready`, with guest debugging tools
(`gdb`, `strace`, `lsof`, `rg`, `jq`). The earlier snapshots and investigation
logs remain intact.

Validated behavior:

- Saved baseline restoration, native login, guest identity/service checks and
  a fresh compositor-rendered screenshot. Reset/boot/login takes about one
  minute on this host; existing-session operations take a few seconds.
- All thirteen real desktop integration groups through the new workflow, plus
  all ten Settings pages with screenshots from guest `grim` rather than a
  potentially stale QMP/VNC console surface.
- Semantic Settings selectors, real virtual mouse input switching Settings
  pages, and automatic unlock of the disposable account without resetting its
  experiment. Keyboard layout is restored after unlocking.
- A competing controller was refused while a UI suite owned the lab.
- An intentionally paused VM made SSH unavailable. Recovery retained diagnostic
  evidence and a separate `failure-*` disk/UEFI checkpoint, restored the healthy
  baseline, and verified a newly rendered desktop without user intervention.
- Nineteen workflow regression tests cover ownership, locking, provenance,
  scoped pruning, unsafe/tampered exports, selector ambiguity, deadlines,
  checkpoint compatibility, unlock cleanup and failed-run evidence. The complete
  repository validation passed with 118 regression tests.

Each operation now retains its own source/profile manifest, result and console
log under `runs/`; checks and collection add service logs, package versions and
screenshots. Missing evidence has an explicit unavailable/not-running result.
The old flat reports describe the initial investigation; new run directories
are the authoritative evidence for subsequent agent work.

A long unattended interval additionally exposed the guest entering suspend.
Normal debugging now holds a guest logind idle inhibitor, while an explicit
`idle native` mode preserves real timer testing. This changes VM runtime policy
only; tracked desktop preferences and host power policy are untouched. Wake
restored SSH but the virtual display did not recover in that attempt, so the
failed evidence was retained and the healthy baseline was restored.

The final idle-guard rehearsal used a harmless three-second callback in the
real Hypridle daemon: debug mode blocked it and releasing the inhibitor allowed
it to fire. A real scoped deployment pruned its deleted fixture file while
preserving an unowned file in the same guest directory. An intentionally missing
UI selector produced a failed run with retained diagnostics and screenshots.
