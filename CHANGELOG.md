# Development history

This is the development record for **Kanso OS**. Record notable behavior changes
and upgrade effects here when finishing a task (append-only; agents do not need
to pre-read Unreleased before starting unrelated work). See
[release practice](docs/RELEASES.md).

## [Unreleased]

- Reorganize the open-source repository layout (`configs/`, `system/`, `docs/`, `assets/media/`), add `.editorconfig`, `.github/dependabot.yml`, and a public `AGENTS.md` for live-system customization and cloud workspaces, and expand the unified `kanso` CLI with `status`, `doctor`, `version`, `theme`, and `settings` subcommands (`--json` supported).

- Fix missing themes and symbolic icons in the packaged live ISO and fresh installs: resolve packaged themes from `/usr/share/kanso/themes` instead of `/usr/lib/kanso/themes` in `theme_picker.sh` and `switch_theme.sh`, explicitly include `adwaita-icon-theme` and `adwaita-icon-theme-legacy` in `kanso-meta`, seed `Adwaita` in GTK3/GTK4 `settings.ini` for `/etc/skel` and `kanso-try-live`, and fall back to `Adwaita` in `gtk_menu.py` when standard symbolic icons are unavailable.

- Play the launch film in view, show Voice typing first and clarify the beta installation advice.

- Add the launch film and a resumable beta ISO download on Cloudflare Pages.

- Link the launch site to public GitHub Issues and clarify BIOS and shared EFI support.

- Preserve existing EFI boot files on shared partitions and report firmware repair needs before reboot. New installs use signed Kanso updates in Store, include the update checker dependency and bundled license notices, and link to public GitHub Issues. The packaged Store can now find its helper and model manifests. Earlier private images need the new key and repository configuration.

- Give the desktop companion softer cartoon eyes while retaining its animated expressions.

- Update the launch site with beta installation guidance and a Mochi example that previews Night Light and opens Zen on workspace 1.
- Add a standalone Kanso OS website with site-wide desktop themes, interactive Mochi and desktop previews, compatibility and install guidance, and configurable ISO and GitHub links.

- Fix stale dash-shaped glyph top-row fragments left behind when bar labels (notably workspace numbers in Adwaita-font themes like Y2K Air and Cloud Ink) move or relayout on workspace switches, startup configure, or theme/font reloads: GTK 4's unified GPU renderer (`vulkan` and `gl`/`ngl`, upstream GNOME/gtk#8340) computes `GskTextNode` bounds from unhinted glyph extents while rasterizing hinted glyphs with device-rounded baselines, allowing glyph top rows to paint outside the node's damage rect. `InlayLabel` (used by workspace numbers and bar readouts, and now the default `Workspaces` label factory) now converts `GskTextNode` leaves into integer-padded `GskCairoNode`s while preserving GPU `GskShadowNode`/`GskOpacityNode`/`GskTransformNode`/`GskMaskNode` wrappers and per-widget render-node caching, so every painted glyph pixel stays inside its damage bounds on every frame in both Vulkan and GL without settle flashes or renderer pins; workspace labels also drop the generic 1px vertical padding so they fit inside the `GtkFixed` strip without invalid CSS `overflow`. No preference migration.
- Fix the local `[kanso]` repository build (`scripts/packaging/build_repo.py`) end-to-end, which real beta builds depend on: add a `--network` passthrough for container builds (Docker bridge DNS does not resolve public mirrors on some LANs; `--network=host` is the documented fallback) and the matching `--network` option to `iso/builder/build-iso.sh`, switch the container invocation from `makepkg --syncdeps` to `--nodeps` with an explanatory comment (sudo-based dependency installation can never work under the container's `no-new-privileges` + unprivileged builder user, and `kanso-meta` depends on sibling `kanso-*` packages no public repository can resolve — the builder image must provide the toolchain libraries instead), and fix the clean-source export silently dropping `native/material/Makefile` (the `Makefile` ignore pattern matched basenames at every depth, breaking `kanso-material`). Regression tests cover the network passthrough and the nested-Makefile export. Beta documentation (`docs/BETA.md`), a GitHub bug-report template, a Secure Boot warning in `docs/INSTALLER.md`, and the redistribution inventory (`docs/validation/2026-12-13-beta1-redistribution-inventory.md`) are part of the same candidate preparation; no preference schema change.

- Prepare the 0.1.0-beta.1 public-beta candidate: `VERSION` is now `0.1.0-beta.1` (Arch package `pkgver` stays `0.1.0`, as hyphens are not allowed there; the beta stage lives in `VERSION`, the shipped `/usr/share/kanso/VERSION`, the ISO filename, and `VERSION_ID` in `os-release`). Fix the Welcome version pill so development and alpha builds no longer present themselves as "Public Beta" (each stage now has its own accurate label). Correct the schema documentation in `docs/RELEASES.md` from 19 to the actual `CURRENT_SCHEMA = 30`, reconstructing the missing 20→30 transition rows from the migration code, and extend `make release-check` to fail if `docs/RELEASES.md` does not declare the current schema or document every transition. Correct the README theme list to the themes that actually ship (retired Golden/Ice/Violet and legacy Monochrome now migrate to Dot Monochrome) with a regression test tying the list to `theme_engine.BUILTINS`. No preference schema change; saved preferences are untouched.

## [0.1.0-beta.1] - 2026-12-13

First public-beta release candidate of Kanso OS, prepared from the
development tree for invited public testing. This entry records the state
of the candidate source; it is not a Git tag and nothing has been
published yet. The dated validation report
(docs/validation/2026-12-13-beta1-validation.md) records what was actually
built and exercised, and the remaining known limits.

- Legacy-BIOS installation is now end-to-end supported by the offline ISO installer in addition to UEFI: the wizard and unattended cidata detect the booting firmware (`/sys/firmware/efi`) before presenting a disk plan, BIOS Full Disk installs create GPT with an EF02 BIOS boot partition plus FAT32 `/boot` and install Limine BIOS (`limine bios-install`), and BIOS Free Space dual-boot is supported on GPT disks with no existing ESP/EF02/MBR boot code — all other firmware/layout/table combinations (BIOS Free Space on MBR, with any UEFI ESP including 100 MiB Windows ESPs, with an existing BIOS boot setup, or with existing MBR boot code; UEFI Free Space on MBR; and live unattended cidata whose explicit `firmware` disagrees with the booting firmware) are refused before any write with an actionable explanation instead of silently converting a partition table or overwriting a bootloader. UEFI installs are unchanged (ESP + `BOOTX64.EFI` + `efibootmgr`; no EFI steps run under BIOS, no BIOS steps under UEFI), LUKS2 and snapshot maintenance (`kanso-limine-snapshots`) work on both paths, and the compatibility matrix in `docs/INSTALLER.md` records exactly which combinations are supported. The same real-install testing also fixed fresh installs crashing at the login screen (`/var/lib/regreet` was never created for the greeter user; the installer now creates it and the greeter treats its selection cache as best-effort), refused reused ESPs below the 260 MiB planner minimum before writes, and a 512 MiB reused ESP is documented as too small for Kanso's `/boot` contents (use ≥ 1 GiB).

- Restore isolated `make check` end-to-end: stop `scripts/ci/Dockerfile` from copying `native/shell/src/` before `cargo vendor` so Rust edits no longer invalidate the vendor cache or hit `crates.io`, build `dotfiles-dev-checks` from a minimal context with input-hash label caching and `--network=host` (keeping the check container itself `--network=none --read-only`), build `--bin kanso-shell` in `make shell-check` so `test_task_manager.py` reuses the debug binary instead of compiling a fresh release build in `/tmp`, fix all seven container-only Python test failures (isolated repo + `kwriteconfig6`/`kreadconfig6` stubs in `test_dot_theme.py`, mocked greeter binary check in `test_greeter_sessions.py`, mocked `container_state` and device `stat()` in `test_vm_pool.py`, optional GTK3/WebKit2 import in `scripts/openclaw_app.py`, Python byte-comparison fallback when `cmp` is absent in `scripts/system/transition_setup.sh`, and child-process isolation for `PR_SET_DUMPABLE=0` in `test_clipboard_picker.py` so it no longer locks `/proc/<pid>/environ` for `test_vm_workflow.py`), clean hardcoded `/home/<user>` paths and exempt live per-machine `settings/preferences.json` from the portability scan (keeping `settings/defaults.json` checked), and port `native/material` (`plugin.cpp`, `layer-motion.hpp`, `control.py`, tests) to Hyprland 0.57.2 (`IPC::Socket1::SCommand`, `Render::CRenderContext`, refactored `CWindow` presentation/effects accessors, and 0.57.2 profile guards). No preference migration.

- Show the suggested commands first in the command palette, a half-row gap, then the rest of the commands in the same list — removing the “Show all commands” button and footer row so more rows fit on open.

- Remove the “Enter to run · Esc to close” footer hint from the command palette.

- Make the Super+P command palette scan like the website shortcuts panel: a full-width “Search commands” field over single-line outcome labels (“Open terminal”, “Pick a wallpaper”, “Take a screenshot of a region”) with individual aligned keycaps and hints only for hold/toggle gestures; search now matches verbs, familiar aliases, app names (such as Dolphin) and exact chords (such as `Super+E`) with exact matches ranked first, arrow keys keep focus in search, pointer hover selects, display-only entries explain their desktop shortcut instead of running, and an executable action dispatches only once. Settings names and binding IDs are unchanged, so remapped shortcuts and user-defined names appear live in the palette.

- Add project-owned build-storage cleanup (`make cleanup`, dry-run by default): `scripts/build_cleanup.py` lists regenerable Kanso intermediates — stale `kanso-shell-bin` digests (current hash always kept), leaked `make check`/baseline temp snapshots, legacy check copies, `kanso-build` staging, and `dist/iso-stage` — with allocated sizes and reasons, removes them only with `APPLY=1`, validates resolved paths, protects anything in use by a process or running container, and never touches the VM lab, worktrees, final ISOs, or the local package repo. The ISO builder gains a `--min-free-gib` preflight (default 20 GiB on container storage and stage/output filesystems) and INT/TERM cleanup traps (also in the root-image, offline-mirror, and CI check scripts) so interrupted builds release their staging trees and refuse to start when a build would exhaust the disk.

- Fix glyph tops being sliced in custom apps (e.g. System activity gauges, process rows, inset buttons): the shared Python (`scripts/shell_typography.py`) and Rust shell (`native/shell/src/config/typography.rs`) label styles now carry 1.3 line-height plus 1px vertical padding headroom, the shell's tight 1.05 gauge/process label rules are raised to match, and the Store/menu/Welcome styles follow the same rule — new labels inherit the headroom instead of depending on per-widget fixes.

- Companion/OpenClaw polish: `Settings → Companion` shows a greyed-out **Starting…** button (Stop stays available) while the Gateway boots instead of an enabled Start; its download button now opens Kanso Store on the new last **AI & Agents** entry, **OpenClaw**, whose CLI/Desktop slots install and uninstall the one Kanso-managed runtime (pinned installer + receipt, workspace preserved). Store updates between OS releases are integrity-verified (npm sha512 → recorded SHA-256 user pin, deleted again on removal), first gateway starts no longer wait minutes for exec-policy seeding (now install-time only, run concurrently), and removing OpenClaw also cleans the pre-rebrand duplicate runtime under `~/.local/share/zen-desktop/`.

- Replace `cliphist` and its unencrypted on-disk database/thumbnail cache with a memory-first, non-dumpable (`PR_SET_DUMPABLE=0`) resident Kanso clipboard service inside `scripts/clipboard_picker.py` + `scripts/clipboard_store.py` (schema `29 → 30`): by default unpinned text and image history never touches disk and clears on logout/reboot, with an opt-in **Keep history after reboot** toggle (default off) and optional **Clear history on screen lock** (default off) in **Settings → Keyboard & mouse → Clipboard**; explicitly pinned clips persist privately in `~/.local/state/kanso/clipboard-pins.json` (`0600`) while blocking detected secrets from being pinned with an inline explanation; sensitive copies (`x-kde-passwordManagerHint` / `CLIPBOARD_STATE=sensitive`, excluded password-manager/wallet apps, private browser windows, and detected private keys, API tokens, JWTs, or BIP-39 seed phrases) are skipped from history with opt-in active-clipboard auto-clearing (default off); add Pause/Private mode, Pin/Unpin (`Alt+P`), and a Settings button in `Super+C` that jumps straight to **Settings → Keyboard & mouse → Clipboard**; remove `cliphist` from `packages/pacman.txt`, `packaging/kanso/kanso-meta/PKGBUILD`, and `hyprland.lua` (retiring `scripts/clipboard_watch.sh`).

- Remove the small lag/hiccup when switching from a window to an empty workspace with the companion orb showing in the top bar: the center text slot now hands its spacing to the orb back gradually as its width spring closes, so the pill settles directly on the orb alone instead of holding a residual text-slot stub and dropping it in one frame.

- Redesign the native screenshot utility UX, security, and packaging: standardize `kanso-screenshot` / card / countdown Hyprland layer rules (`no_anim = true`), replace the overlay text legend with aesthetic interactive keycap buttons, keep drag/window selections resizable (8 handles + interior move) with a floating `✓` / `↺` confirm-reset bar, enlarge the preview card ~30% with unclipped shadows and clean icon-only actions (removing `Reveal` and duplicate `Aa`, and revealing a 4th Open Folder button in the user's default file manager once saved), and use explicit `"Saved to <path>"` / `"Copied to clipboard"` wording. Rebuild the viewer/annotator into an intentional two-row icon layout with larger 24 px top-bar icons sized to fit half-screen width with zero scrollbar, independent multi-editor windows (re-triggering `Print` while editing opens a fresh capture without discarding open editors), mathematically circular active swatch rings, a contextual bottom bar with a live colored brush-size slider, adaptive canvas backdrop, Copy Path action, iOS-style default-on Live Text when text is detected, Photoshop-style 8-handle Crop affecting only the base screenshot while preserving annotations, persistent rectangular/elliptical dotted marquee selection with animated marching ants (honoring reduced motion) + `Del`-only area erase or annotation deletion (removing `BackSpace`), 0-bit-leakage irreversible `Mosaic`/`Frosted`/`Solid` redaction (immune to Depix/Unredacter), an `"Unsaved changes will be lost"` close guard on `Super+Q` and `Esc` when dirty, and `tesseract-data-eng` beside `tesseract` in package manifests so unattended installs never default to Afrikaans.

- Replace the external screenshot toolchain (`slurp`/`satty`/`grim` glue in `scripts/screenshot.sh`) with a native Kanso OS screenshot utility and **Live Text** OCR in `kanso-shell`: instant frozen-frame capture via `zwlr_screencopy` (grim fallback before the overlay maps), spring-gliding window snap, cursor loupe, keyboard-first selection, 3/5/10s delayed capture with a click-through countdown HUD, a floating post-capture preview card, and a built-in vector annotator (arrow/rect/ellipse/line/smooth pen/highlighter/inline text/pixelate-blur redaction/numbered steps/crop, undo/redo, zoom/pan) with theme palette and native-glass support. Background OCR (system `tesseract` with Rust preprocessing — dark-mode polarity inversion, small-capture upscaling, padding — and hash-pinned `tessdata_fast` eng+deu data downloaded on first use to `~/.local/state/kanso/ocr/tessdata/`, falling back to system tessdata) runs off the main thread on editor open: Select mode supports I-beam hover, column-aware drag/double/triple-click selection, `Ctrl+C` text copy (`text/plain;charset=utf-8`), `Ctrl+Shift+C` copy-all, and `X` / quiet `Aa` toggle (also on the preview card via `T`), with redacted/cropped text masked and highlights excluded from exported PNGs. `Print` / `Super+Print` / `Shift+Print` keep their chords and Settings identities (GApplication actions on the running shell, `kanso-shell --screenshot` standalone fallback); legacy `MOD5+Print` / `MOD5+Shift+Print` bindings, external `ocr_screen.sh` passthrough, and `slurp`/`satty` are retired (`grim` stays for the VM lab harness; `tesseract` joins runtime packages).

- Stop highlighting the first wallpaper card automatically and show a distinct focus outline for keyboard navigation.

- Recolor the selected Shortcut Reference with the incoming theme before the wallpaper transition.

- The installer rechecks the selected drive before writing, rejects unsafe free-space boundaries and attempts to remove only partitions it can identify as its own after a failed Free Space install. It warns if cleanup is incomplete.

- Welcome gives each keyboard layout and theme one visible Tab stop. On small screens, the scale preview keeps confirmation and navigation visible, including after choosing Keep.

- Battery/power refinement (schema `28 → 29`): retire the "Reduce visual effects" preference and Settings row — disabling blur/shadows measured no wattage gain on the reference laptop (idle and workspace-switch A/B runs were inside background noise), so blur is now never disabled (translucent text stayed illegible without it) and only window shadows are reduced, in Ultra Power Saver alone, while Power saver keeps visuals and still drops the internal panel to 60 Hz. Ultra alone gains aggressive PCIe ASPM (`powersave`, never `powersupersave`) and AMD eDP panel power savings, applied best-effort via wheel-writable sysfs, re-applied across TuneD profile transitions, and cleanly restored on exit and rollback. Also replace the thermal guard's 0.5 s sleep loop with a zero-wakeup `select()` self-pipe at 15 s cold polling (caching `preferences.json` by mtime and skipping unchanged-state writes), stop the battery controller rewriting unchanged state while hardware thresholds match, skip hypridle ambient scenes that would start at/after screen-off, and raise khugepaged scan sleep to 60 s in the balanced/performance TuneD profiles.

- Group Shortcut Reference by the Hyprland keymap, refresh it automatically, and give it themed keycaps, branding, and a cached picker preview.

- Let the command palette show the full list and add a Shortcut Reference wallpaper that uses your saved bindings and leaves room around the bar.
- Show each expanded theme variant's wallpaper and animate theme application. Give Welcome per-display scale controls, overlay confirmations, and real shortcut practice that returns to setup. Move the warm command palette to Super+P and fix a window switcher startup crash on applications without an executable.

- Refine Welcome typography, theme previews, live per-display bar positioning, shortcut practice, and the finish summary. Add the command palette and consolidate the Store catalog around Proton VPN and Okular for PDF and EPUB.
- Stranger-proof the 0.1 ISO installer: refuse the live USB boot drive and mounted/busy disks as targets, show existing partitions a Full Disk install will erase, enforce a human-readable minimum disk size, validate usernames (`live`/`root` reserved), timezones, and passwords (spaces/symbols allowed via stdin, line breaks rejected), and replace raw install tracebacks with a friendly error screen, an on-screen log inspector, and a safe return to disk selection. `kanso-hardware-detect` gains DMI/`systemd-detect-virt` VM fallback, a generic Mesa fallback for unknown GPUs, and an NVIDIA-open (Turing+) warning; every emitted package remains cross-checked against the offline mirror, with optional missing deltas skipped with a warning and core drivers kept strict. `kanso-try-live` is now single-instance with mount rollback.
- Generalize laptop-only hardware assumptions: `monitor_toggle.sh` detects internal panels dynamically (`eDP-*`/`LVDS-*`/`DSI-*`) and no-ops cleanly on desktops; `desktop_setup.sh` and the battery controller discover any battery name (`BAT1`, `BATC`, `BATT`, ...) instead of assuming `BAT0`; battery rollback restores thresholds for any backed-up battery name; desktop/VM machines without a battery, backlight, or keyboard LED degrade quietly in Settings power, the thermal guard's sensor readers, and the native shell.
- **Kanso Store curated catalog refresh (`catalog/kanso-catalog.json`, `scripts/kanso_store.py`):** expand the day-1 curated apps from 7 to 42 across Browsers, Development, Creative, Productivity, Communication, Media, Gaming, and Utilities — every package, repository, `.desktop` ID, and command verified live against Arch/AUR metadata, with hand-authored 48×48 fallback icons and system icon names for all 35 additions so no card ever shows a generic gear before install. Card summaries now come directly from the catalog (no stale hardcoded copy), search covers name/id/package/command/category, and the category bar is a single horizontally scrollable pill row. Steam (`multilib`) install failures now explain that the `[multilib]` repository must be enabled. Existing apps, AI harnesses, and speech models are unchanged.
- Add `kanso-welcome` (`org.kanso_os.Welcome`), a standalone first-run onboarding app launched on first login while `~/.local/state/kanso/onboarding-pending` exists (seeded by the ISO installer): keyboard layout with a test field, guarded display scale, conditional Wi-Fi, live theme/appearance/bar customization, an interactive keycap playground over the real bindings, and honest opt-in power-ups. Finishing, skipping, or closing clears the marker; `--preview` preserves it and manual launches always open.
- Remove all remaining Wayle integration, configuration, and runtime rendering: rename the `wayle/` Stow package to `kanso/`, rename theme palette files from `wayle*.toml` to `palette*.toml` without Wayle provider metadata, remove `scripts/render_wayle_runtime.py` and Wayle shell provider options, and migrate `shell.provider` (schema `27 → 28`) and `shell.notification_duration` into Kanso preferences.
- **RAM-gated CoW VM pool and incremental baseline refresh (`scripts/vm/pool.py`, `scripts/vm/freshness.py`):** add `agent.py pool init|status|gc|configure` to freeze a read-only golden baseline (`golden/<name>.qcow2`, mounted `/golden:ro`) and spawn thin qcow2 CoW overlay slots (~2.5 GiB RAM with `virtio-balloon,free-page-reporting=on` and `discard=unmap`) whenever host `MemAvailable` keeps ≥ 3.5 GiB headroom, with FIFO `session claim --wait` queuing, automatic idle-session yielding (opt-out via `--pin`), immediate ephemeral slot reaping on `session release`, fast live checkout switching (`ready --deploy --switch`) for clean user-space changes, and `agent.py baseline status|refresh` (`make lab-pool`, `make lab-refresh`) with disk-safe offline `qemu-img commit` vs flattened golden promotion plus `make integrate` baseline-impact hints.
- Make packaged Kanso OS installations (`/usr/lib/kanso/`, `/usr/share/kanso/`, `~/.config/kanso/`) self-contained alongside git checkouts: add `kanso_paths` and Rust packaged fallbacks, install `VERSION`, Wayle fallback config, and `scroll_edges.css`, normalize `0755`/`0644` permissions across packages and ISO root/try images, ensure `dbus` + `greeter` sysusers + zero-delay Plymouth in `initramfs-linux.img`/`kanso-fallback.efi`, seed clean Sea Glass dark `/etc/skel`, live, and target defaults, and harden offline installer mirroring, partitioning, snapshot stanzas, and error recovery.
- Show the bar docking preview and reserve space at the edges on right-button press. Match the preview to the bar’s corner radius.

- Show a Bring up action on hovered notifications with a visible source window, animate Aurora at the display’s frame rate, and default Ambient to a clock over the blurred live desktop.

- Move Ambient style to Appearance and let notification text open the sending app from toasts and notification history.

- Leave one empty tab’s worth of space between display workspace groups, and let Y2K Air’s Neovim background follow terminal transparency.

- Reuse empty numbered workspaces on the focused display, add a draggable display arrangement, and improve Settings search.
- Compact Now Playing, identify its application by icon, separate activity from media updates, chart RAM and swap, and remove distracting bar tooltips.
- Handle the airplane key through the desktop radio controls and show the result on screen. Default lock and ambient timers to five minutes and add Aurora, Clock, and Clock + DVD effect ambient styles.

- Find Ambient screen by searching for it or for Screensaver, clear Settings search with an X, and remove hover tooltips from the bar’s center pill. Set the default lock and ambient timers to five minutes.

- Offer Aurora, Clock, and Clock + DVD effect when the Ambient screen timer is enabled.

- Arrange displays visually, with exact positioning, edge snapping, and the existing preview rollback.
- Show RAM and optional swap history and separate CPU and RAM process columns in System Activity. Keep media updates in Now Playing, and show the source app icon in its compact popout.

- Reuse empty numbered workspaces on the focused display when switching with Super and a number.

- Add **Ultra Power Saver** (`ultra-power-saver`) across the bar Power popout (`native/shell`), **Settings → Power**, and `power_daemon.py` with a confirmation disclaimer warning that CPU Turbo Boost is deactivated and visual effects/refresh rate are reduced (amber profile indicator, passwordless boost pause/restore via `wheel` tmpfiles); make everyday `kanso-powersave` and `kanso-balanced-battery` snappy like PPD (`boost=1`, `pcie_aspm=default`, removing deprecated `vm.laptop_mode`); prevent weekly `fstrim.service` from stalling battery/hibernation resumes (`ConditionACPower=true` + idle I/O priority in `power_tuning_setup.sh`); raise hibernation swap readahead (`vm.page-cluster = 2`); and fix `battery_mode_root.sh` broken-pipe journal spam.

- Tighten Thermal Guard response (`scripts/thermal_guard.py`) with 3-tier adaptive polling (`5s` cold / `2s` moderate / `1s` warm), immediate overshoot enforcement when CPU exceeds the target by `≥ 3 °C` (applying profile step-down before pausing turbo boost so TuneD cannot overwrite `no_turbo=1`), and clarify in **Settings → Power** that Max CPU temperature is a soft target where brief spikes a few degrees above are normal during sudden bursts.

- Load the current clock image when Hyprlock opens and remove the date from the lock screen and greeter.

- Fix desktop and cursor lag under load in `kanso-performance` and audit all Kanso TuneD profiles: remove server `include=throughput-performance` (`min_perf_pct=100`, `vm.dirty_ratio=40`, `readahead=>4096`) and `force_latency=cstate.id:1|10` (which blocked C6/C8/C10, caused idle heat and PROCHOT storms, and starved integrated GPUs); switch `kanso-performance` to standalone `governor=schedutil|powersave` with `EPP=performance`, `platform_profile=performance`, and Intel `hwp_dynamic_boost=1` (also enabled in AC `kanso-balanced`, disabled on battery); set `transparent_hugepages=madvise`, `kernel.sched_autogroup_enabled=1`, RAM-size-independent `vm.dirty_bytes=256 MiB` / `vm.dirty_background_bytes=64 MiB`, `vm.watermark_boost_factor=0`, and `vm.compaction_proactiveness=0` (in Performance & battery profiles) to prevent compaction/kswapd/writeback hitches; make `kanso-powersave` standalone (eliminating upstream `powersave/script.sh` Wi-Fi/USB interference and `panel_power_savings=3` AMD color washout); and calm Thermal Guard's sustain/recovery thresholds to avoid rapid profile ping-ponging under bursty loads.

- Deduplicate wallpaper cards and active badges. Add the Catppuccin Terraces Clear, Terraces Cloudy and Balcony pairs and make Terraces Cloudy and Sea Glass Platform the theme defaults.
- Keep the wallpaper picker open while applying a selection and make Grow the default wallpaper transition.
- Move Desktop theme above Mode in Appearance, add rounding and optional inactive-window dimming under Window Effects, and remove the Login screen section.
- Add Catppuccin bar shadows and soften the smaller focused-window shadows.

- Update Kanso Store colors when the active desktop theme changes, including Catppuccin light-mode surfaces.

- Use Manrope SemiBold for Y2K clocks and Nunito ExtraBold for Cloud Real and Sea Glass, and animate the ambient logo on each output’s frame clock.

- Retire Sea Glass Sunlit and the Catppuccin Ambient wallpapers, migrate legacy KDE and Qt icon settings and refresh running KDE apps after icon updates, and halve the range and opacity of the Cloud Real window glow.

- Show and focus the first variant when opening a theme family. Include the Ceramic defaults for Catppuccin, the optional Orbital V2 and Coastal wallpapers, and the Flex starter pair in the gallery.

- Offer the near-overhead Tidal stills as Sea Glass's light and dark defaults.

- Open the Wallpapers picker before loading previews, group the current theme's default and matching artwork under **Theme tailored**, and add a **+** button to import local wallpapers from Downloads. The folder chooser opens in the bundled gallery. Dot Monochrome and Dot Spectrum have optional light and dark live loops alongside their still defaults.

- Use the same Nunito ExtraBold clock for Catppuccin and Flex. The ambient logo now bounces off the clock as well as the screen edges, with a slightly softer wallpaper behind it.

- Shape Dot’s clock like an upright beveled seven-segment display with round dots, and use Nunito ExtraBold for Flex and imported themes.

- Tune clock lettering for each theme. The ambient screen now shows the shared clock, softly blurred wallpaper, and a bouncing Kanso logo.

- Move the greeter branding to the upper-left corner.

- Give Y2K a tall glass clock on login and lock screens. Compact the greeter with an inline sign-in arrow and give restart a distinct icon.

- Align the greeter and Hyprlock with a large Inter clock, round profile pictures, and matching password dots. The greeter adds power icons and tooltips, and its published theme and profile picture survive greeter upgrades.

- Polish the bar Power popout and **Settings → Power** (schema 21 → 22): align `"Power profile"` and `"Est. … remaining"` on one single line without clipping the bottom charging thresholds; replace battery-only effect/60 Hz toggles with themed power-profile multi-select pickers (`reduce_effects_profiles`, `lower_refresh_profiles`, defaulting to `["power-saver"]` and watched live via D-Bus `ActiveProfile` in `scripts/power_daemon.py`, ordering checkbox · name · profile circle); shorten long charging wait statuses (`Paused until 40%` with full tooltip) so the Battery card never truncates; replace raw `TuneD` wording with `Optimized Kanso power schemes`, remove the inert System power tuning row, move the Sleep mode readout to the right with a frameless hover-to-preview / click-to-pin `i` icon and arrowless popover highlighting **choose Hibernate**, align `Hibernate after suspend` wording, clarify and fix `kanso-wakeup-hygiene.service` (`Block USB sleep wakeups`) so `XHCI`/`TXHC` triggers are reliably disabled, and remove raw sensor names and unrelated boost-paused noise from Thermal guard.

- Overhaul Kanso OS power, thermal, sleep, and battery management across desktops and multi-vendor laptops (schema 20 → 21): migrate the default power profile engine to **TuneD + `tuned-ppd`** with custom dynamic Kanso profiles (`tuned/profiles/kanso-{powersave,balanced,balanced-battery,performance}`, `tuned/ppd.conf`) and native D-Bus profile writes across Kanso Shell (`native/shell`), Settings, and power daemons; add event-driven AC/Battery automation (`scripts/power_daemon.py`, `kanso-power.service`) for automatic power profiles, battery blur/shadow reduction (preserved across Hyprland reloads), 60 Hz internal panel downclocking, and split battery/AC idle timers with pre-sleep dimming; upgrade Thermal Guard (`scripts/thermal_guard.py`) with adaptive 1.5s/8s sampling, user-configurable max CPU temperature (65–98°C), profile step-down, optional CPU turbo boost capping, and automatic recovery across cross-vendor hwmon sensors; extend charge-limit controls to end-only batteries and IdeaPad `conservation_mode` with event-driven root wakeups and clean lock teardown; add universal Btrfs+Limine / ext4+GRUB hibernation with `HibernateMode=shutdown` (preventing lid-close wakeups from ACPI S4), `s2idle`/`deep` sleep selection, and USB wakeup hygiene (`scripts/system/sleep_setup.sh`), safe TuneD/PPD system power tuning (`scripts/system/power_tuning_setup.sh`, Intel `thermald` in `kanso-hardware-detect`), capability-aware Settings → Power UI with a redesigned Battery card & matching remaining-time estimate in the bar power popout (`scripts/settings_power.py`, `native/shell`), and `kanso power status|bench|compare` (`scripts/power_bench.py`, `scripts/power_bench_suite.py`).

- Polish **Kanso Store** (borderless typographic header surviving true fullscreen, concentric geometry, aligned `Open`/`Get` actions, unified `Get` button and `English`/`Multilingual` segments for synced Whisper/Kokoro/Phonon models, direct upstream user-space installers & live version checks for Antigravity 2.0 Desktop and ChatGPT Desktop, cancelable streaming progress + 3-line log tail for System/AUR updates with `pkexec`, official app icons & desktop launch IDs), **Voice & Speech Settings** (bundled `Voice & Speech`/`Plugins` sidebar icons, connected header edge, equal-width `Engine`/`Language` toggles, unified `Low latency`/`High quality` STT & TTS selectors synced to Kanso Store, label-free `Local`/`Cloud / API` Voice Output toggle with unified endpoint+model input & live voice polling), **System Settings** hero card (`Kanso OS`, 2.2× flush-aligned geometric K logo), and **Fastfetch** (ASCII Kanso K logo + `Kanso OS` output without colored dots).

- Add Milestone 3 (Kanso OS offline Btrfs ISO installer with `kmscon` TUI, Full-Disk / Free-Space Dual-Boot, optional LUKS2, Limine + `@factory` snapshots, **Try Kanso Live** `tmpfs` overlay, and `.qcow2` VM image pipeline under `iso/` & `scripts/iso/`) and Milestone 4 (standalone GTK4 **Kanso Store** `org.kanso_os.Store` with side-by-side CLI/Desktop Agent Harnesses, 3-lane catalog backend, strict Polkit allowlist helper `/usr/lib/kanso/libexec/kanso_pkg_helper.py`, split Official `pacman` vs opt-in Community AUR updates, and `kanso` CLI), wired into `kanso-settings` Polkit policy, rules, and `PKGBUILD`.

- Integrate Kanso OS foundation milestones: merge the zero-delay geometric Kanso Plymouth boot splash (`plymouth/kanso/`, `scripts/system/plymouth_setup.py`) and native Arch `[kanso]` PKGBUILD suite + Kanso Store catalog (`packaging/kanso/`, `scripts/packaging/build_repo.py`, `catalog/kanso-catalog.json`, `scripts/kanso_catalog.py`), retire legacy `install.sh`, and update `scripts/check_install.sh`, `scripts/vm/provision.sh`, `scripts/cua_access.py`, and docs to validate and reference Kanso OS packages and ISO.

- Complete the deep internal `zen-*` → `kanso-*` and `org.kanso_os.*` rename across systemd user units, Stow bin wrappers (`kanso-settings`, `kanso-task-manager`, `kanso-openclaw`), native Rust shell crate/binary (`kanso-shell`), runtime/state/config paths (`~/.local/share/kanso`, `~/.local/state/kanso`, `~/.config/kanso`, `~/.local/state/kanso-backup`, `kanso-settings.lua`, `kanso-settings.conf`, `kanso-login.png`, `kanso-mark.png`, `kanso-*-symbolic.svg`, `kanso-dot-src`, `kanso-custom`), `KANSO_*` environment variables, Python/Rust helpers (`kanso_shell_bin.py`, `kanso_desktop_mcp.py`, `agent-skills/kanso-os`), and replace deprecated `gemini` CLI with `agy` (`Antigravity CLI`) in `scripts/agent_harnesses.py`.

- Show Full backup versions by date, scope, and device in Recover. Use the
  latest snapshot of this computer when expanding from Home to Home + system,
  and reduce Drive requests with 128 MiB Restic pack targets.

- Retry Drive folder links and short quota failures automatically. Upload
  larger chunks and encrypted packs to Drive to reduce request counts. Remove
  the decorative cloud from the Cloud Ink sidebar header.

- Open Drive backup folders through their parent listing with readable timeout
  and quota errors. Show request pacing and active retries in Backup, and keep
  the bar font selector in readable Settings typography.

- Switch default wallpaper rendering from `hyprpaper` to `awww` with smooth directional wipe and fade transitions plus native animated GIF/WebP support; keep `mpvpaper` only for real video files (`.mp4`, `.webm`, `.mkv`, `.mov`) with an install prompt in Settings instead of a red error banner, a notice when switching to `mpvpaper`, and `Pause video on battery` shown only while a video wallpaper is active.

- Rebrand user-facing OS and product strings to **Kanso OS** (schema v20 migrates blank/legacy placeholder `appearance.distro_name` values to `"Kanso OS"` while preserving custom names), add pure-geometric Kanso SVG/ASCII brand assets under `assets/brand/`, wire the theme-tinted Kanso mark into the login greeter and default top-bar launcher icon (`kanso` / `zen-kanso-symbolic`), and replace the third-party `fastfetch` config with an original Kanso OS config rendering `kanso-logo.svg` via Kitty graphics.

- Use muted grayscale chevron badges in the Dot Monochrome theme picker.

- Avoid extra compositor decorations around unnamed XWayland menus with transparent shadow margins.

- Simplify bar tooltips for battery, keep awake, and notifications, and remove launcher and workspace hover labels.

- Smooth the Cloud Real light workspace highlight and give the Themes picker one active dot beside the selected family or variant, with leading chevrons.
- Replace the duplicate theme list in Appearance with the current theme and a button that opens the shared Themes picker. Move Flex creation to Background.

- Give Backup a Settings-style sidebar, recognize saved Google Drive sign-ins,
  and open the exact Atomic or Full folder in Drive. Atomic sync skips completed
  items until local files change. Add a themed Backup launcher icon and show
  previewed apps before installation.

- Add Home + system to Full backup. Read protected Linux and boot files with
  administrator approval, keep their original paths in the encrypted snapshot,
  and identify system snapshots in Recover. Existing scope choices carry over.

- Give Backup its own window with separate Full, Atomic, Cloud storage and
  Recover pages. Browse common providers first and expand the rest. Name a
  cloud folder with an optional date, and upload browser-visible copies next to
  encrypted snapshots. Separate scan progress from file processing and show
  cloud retries. Closing Backup during a transfer shows a notification.

- Add Backup to the app launcher and Settings. Set up a cloud connection, choose
  folders and start, pause or resume encrypted snapshots across reboots. Unlock
  and restore snapshots using a recovery password. Schema 15 adds Backup preferences
  and preserves the schedule on older folder-sync setups. An existing local
  Google Drive backup can be connected from the app.

- Complete the transition to the custom desktop bar (`zen-shell`) by removing the Panel provider switcher from Settings, removing `wayle-bin` from `packages/aur.txt`, and launching `zen-shell` directly in `scripts/shell_session.py`; fix right-click bar docking outline layout when the middle pill is hidden (e.g., on an empty workspace); exclude unconfigured XKB `custom` layouts from Keyboard settings to prevent persistent Hyprland runtime errors; disable GTK/freedesktop event and bell sounds (`event-sounds`, `input-feedback-sounds`, `audible-bell`) in `scripts/switch_theme.sh`; filter virtual, bridge, P2P, and unmanaged devices out of Settings → Network; expand Settings → Default apps with Markdown (`.md`, merging text editors), File manager, Archives, and related media MIME types; and add repeating `Super + Ctrl + Arrow` default hotkeys for resizing windows.

- Keep everyday personal shell, Hyprland, and Neovim state out of the tracked dotfiles checkout: source optional `~/.zshrc.local`, `~/.config/hypr/hyprland-local.lua`, and `~/.config/nvim/lua/config/local.lua` overrides; store mutable Neovim `lazy-lock.json` and `lazyvim.json` under `~/.local/state/nvim/` (auto-seeded from repository defaults); align Hyprland's Clipboard (`940×636`) and PowerMenu (`456×480`) window rules with their GTK defaults; and ignore local `docs/plans/` notes.

- Rebuild Personal Companion as an opt-in Core Plugin backed by a pinned local headless OpenClaw Gateway (`v2026.11.6`, Option A SHA-256 verified install into `~/.local/share/zen-desktop/openclaw/` with official Arch `nodejs`/`npm`, no AUR):
  - Add Obsidian-style **Core plugins** (`scripts/core_plugins.py`, `scripts/settings_plugins.py`, dynamic Settings sidebar, schema v15 migration) for *Personal Companion* and *Voice & Speech* (omitting *Agent Access (Cua)* from the preview until concrete GUI-automation use cases are ready), keeping Companion off and zero-overhead by default, with row-stable toggle controls, concentric circular GTK4 switches, clean `.segmented` pills, animated loading spinners, one-click OpenClaw provisioning, Default model selector (`openclaw models list/set`), standalone GTK/WebKit2 `OpenClaw` desktop app (`ai.openclaw.Desktop` / `openclaw.desktop`) with minimal titlebar chrome and SMIL-stripped official OpenClaw lobster icon (`scripts/openclaw_app.py` + launcher hot-reload), fixed Kokoro-82M partial-reinstall staging (`scripts/companion_kokoro.py`), silky 60fps low-latency speech HUD (`scripts/speech_service.py`), and overhauled **Voice & Speech** split into *Voice Input* (2-column English/Multilingual local model grid hidden in Cloud/API mode, Custom vocabulary) and *Voice Output* (Local Kokoro-82M/Phonon, Groq, OpenAI, Google AI).
  - Replace the DIY companion regex interpreter, RAM-only history, and 45s subprocess bridge with a pure-Rust loopback HTTP/1.1 SSE streaming client in `zen-shell` (`native/shell/src/state/openclaw.rs`, `native/shell/src/ui/companion.rs`) supporting a wider centered popout without an `X` close button, background non-cancelling execution when closing the popout, clean prompt forwarding (without per-prompt active-window injection; `desktop_state` is queried on demand), live markdown streaming, Copy/Retry/Speak utilities, expressive mouth-sync orb phases, calm critically-damped wide-screen eye tracking, dual stop-to-edit / stop-and-send voice recording without layout resize, minimalist sliders/up-arrow/official OpenClaw icons, and deterministic `/` client commands (`/openclaw`, `/ui`, `/new`, `/stop`, `/help`, `/tui`).
  - Add `scripts/zen_desktop_mcp.py` (stdio MCP exposing verified Zen OS controls including `set_input_mute`, `set_animations`, `open_settings` routing hints in `find_applications`, and on-demand `desktop_state`), lean `agent-skills/zen-desktop-os/SKILL.md` (read-only static skill sync), `tools.exec.backgroundMs: 45000` to prevent premature backgrounding on slow read-only searches, `plugins.deny` trimming 20 non-OS/coding/macOS/video/duplicate-speech OpenClaw bundled plugins, and pinned Kokoro-82M / Phonon / cloud TTS voice output (`scripts/companion_voice*.py`, `scripts/companion_kokoro*.py`, `scripts/settings_voice_output.py`).
  - Port four MIT-licensed 3D dotted thought-orbs (`Ribbon`, `Braid`, `Wave`, `Ring`) from `Jakubantalik/thinking-orbs` to Rust (`native/shell/src/ui/thinking_orbs.rs`) and Python (`scripts/thinking_orbs.py`) with a live 4-card **Thinking orb** selector and 3-card **Avatar** selector (`Mochi`, `Mug`, `Bot` with lively eye catchlights/pupils and light-mode white visor on `Bot` via `scripts/companion_avatars.py`) under `Settings → Companion` (schema v17 migration); load Companion Settings immediately without blocking on Node model discovery (`openclaw_runtime.cached_models()` + background dropdown hydration); add a **Reasoning** (`agents.defaults.thinkingDefault`) selector under `Settings → Companion` (`Default`, `Off`, `Low`, `Medium`, `High`, `Extra high`, automatically clamped per model by OpenClaw); keep the Companion input editable while the agent is reasoning or streaming with automatic follow-up queuing on Enter; recover final replies cleanly from OpenClaw's SQLite transcript when `/v1/chat/completions` hits `REPLACEMENT_ERROR` mid-turn; hydrate stripped Wayland/Hyprland/D-Bus desktop session variables dynamically inside `scripts/zen_desktop_mcp.py` and add verified `set_input_mute` (microphone mute); seed OpenClaw's native cautious exec-approval policy (`allowlist` + `ask: on-miss` with strictly read-only inspection binaries) and render live in-chat **"Allow this command?"** cards with ✓/✕ controls inside Companion; fix nested Markdown formatting (`**...\`code\`...**`, `*(...**bold**...)*`), clickable default-browser `<a href>` links, breathable answer spacing, and TTS stripping of fenced code blocks and raw URLs; remove single-backtick/URL copy chips, switch fenced code-block copy buttons to the minimalist copy icon, add a hover-fade copy icon beside user messages and remove the focus outline on selectable labels; double the chat thinking orb (`84×84`) with monospace terminal-styled quips; fix `Super+J` fallback centering, speaking mouth sync when opening the popup mid-speech, `/new` input focus, `co-` chat naming with programmatic 3-word first-reply labeling, and `--sidebar` OpenClaw app handoff when no chat is active; enlarge the Companion popup (~30% bigger at `620px`) and unstretched popup avatar (`100px`, uniform scaling), replace the overlay flight with clean instant teleporting, remove the bar hover tooltip and hover zoom while expanding mouse tracking and body lean toward the cursor, add smooth continuous `Thinking ↔ Normal ↔ Pleased` face morphing, and fix instant message + thinking orb appearance with guarded post-layout auto-scroll (`vadj.connect_changed`); declutter the `Voice Input` status header, rename `Groq (Ultra-fast LPU)` to `Groq`, visually group engine-dependent settings inside `.engine-group`, auto-select an installed local STT model when one is present, and fix integer-pixel vertical metrics for local model size labels.

- Group Real and Ink under Cloud and order the theme families Y2K, Dot, Cloud, and Catppuccin. Retire Golden, Ice, and Violet and migrate saved selections to Dot Monochrome.
- Keep Catppuccin shell surfaces opaque and give each Catppuccin flavor distinct swatches in both modes. Keep workspace highlights crisp and use black bar ink and icons for Y2K Air in light mode.
- Show the current launcher icon in the Settings sidebar on open and recover the Super+W wallpaper picker when its saved folder contains no images.

- Give Cloudscape's bar glow room to fade, smooth the notification and picker backgrounds, and add day and night halftone wallpapers to the Assets gallery.

- Replace the legacy `monochrome` theme with the new **`Dot`** theme family (`dot_mono` Monochrome and `dot_spectrum` Spectrum), grouped under a collapsible **`Dot`** row in Settings → Appearance and the quick Themes picker: matte obsidian/mineral-paper surfaces, bundled SIL OFL `Doto` + `Inter` typography, 4K monochrome and pastel-spectrum ASCII wallpapers, inverted monochrome active pills with sparing signal-red accents (`dot_mono`), multi-pastel semantic bar readouts/borders/companion orb (`dot_spectrum`), and a `monochrome` → `dot_mono` compatibility alias in `scripts/switch_theme.sh` and `scripts/theme_engine.py`.
- Add live OS-wide dynamic icon tinting (**Settings → Appearance → Icons**, schema `15 → 16` adding `appearance.icon_style` defaults): `scripts/render_icon_theme.py` compiles `zen-custom` atomically into `~/.local/state/zen-dotfiles/icons/zen-custom/` (runtime-tinting installed WhiteSur SVGs in native squircle geometry with original BigSur-proportioned overrides for file manager/Dolphin and Books, plus 28 custom shell bar glyphs and a 90-icon zero-dependency fallback pack in `assets/icons/zen-dot-src/`) across `Match theme`, `Monochrome`, `Custom tint` (`#RRGGBB` + 8 curated swatches), and classic `WhiteSur` modes.
- Add prebuilt `whitesur-icon-theme` Arch packaging (`packaging/whitesur-icon-theme/PKGBUILD`, pinned release with GPL-3.0 `COPYING` installed) and LRU icon-pack caching in `scripts/render_icon_theme.py`; add missing **Catppuccin** variants (`catppuccin_macchiato`, `catppuccin_frappe`) grouped alongside `catpuccin_mocha` with native Neovim flavor switching; polish **Sea Glass** corners, frosted grain veil, true stadium-pill bar contours (`999px` + `padding-box`), unified frosted bar ink with white active workspace text, bundled SIL OFL `Fredoka` + `Nunito` typography, and restored Y2K/Fluent bar icons (restricting Dot bar icons to `dot_mono`/`dot_spectrum` and removing `scalable/status` symbolic emblem shadowing); and add a curated original wallpapers gallery (`assets/wallpapers/` with polished Dot Prism & Ferrofluid sets, Y2K, Sea Glass, Cloud, Catppuccin ambient originals, and `WALLPAPER_PROMPTS.txt`) set as the default `Super + W` directory.

- Offer Smart charging and Fixed limit on supported laptops. A white gradient fills the highlighted range from left to right while the battery charges. The desktop bar uses the active power profile’s colored dot.
- Refresh the bar’s power profile colors even when the Power popup closes before a profile change finishes.
- Manage saved charging modes and session overrides in one place, explain why a plugged-in battery is waiting, and show a matching charge-limit bar with a subtle electrical animation in Settings and the Power popup.
- Resume the saved fixed limit immediately when clearing a session charging override and verify both thresholds when applying a charging change.

- Give Cloud Ink darker window outlines, a vermilion cloud launcher emblem, and a Wallpaper picker shortcut for the original Cloud Scroll day and night pair.

- Add Cloud Ink with original 4K xiangyun day and night wallpapers and inked window outlines. Rename the original Cloud theme to Cloudscape.

- Remove Plymouth and GTK loading/transition overlays so sleep, hibernate, reboot, and shutdown execute directly without VT-switching flicker or frozen hibernation frames; replace the Plymouth installer with safe cleanup (`scripts/system/transition_setup.sh remove`), add hibernation memory tuning (`scripts/system/memory_migration.sh tune-hibernate` to disable `zswap` alongside `zram` and set `vm.page-cluster = 0`), and render the `greetd` login screen with the active theme's blurred wallpaper and palette (`scripts/render_greeter_assets.py`, `greeter/login.py`).
- Show airplane mode changes in the shell feedback popup, synchronize the Network popup, Settings, and bar icon with live radio state, and show keyboard backlight changes reported by Linux.
- Show the connection name beside Disconnect in the Network popup.
- Ignore hardware suspend-key events while the desktop session is running to prevent accidental sleep from laptop Fn shortcuts.

- Refine Cloud with the clean wallpapers, translucent Settings surfaces, themed controls, brighter shell and window rims, and Cloud syntax colors in Neovim. Simplify switcher badges, connection rows and the calendar across themes, and keep Dolphin selection text readable as focus changes.

- Add Cloud, a day and night theme with matching 4K cloudscapes, frosted shell and Settings surfaces, bundled typography, and theme-specific icons.

- Show the initial Alt+Tab Grid selection at its final size. Soften the zoom during cycling and make Gallery cycling faster by refreshing previews after the cards settle.

- Open the switcher on the first Alt+Tab press, with its renderer and appearance prepared ahead of time. Paint the cards before refreshing live previews.

- Separate Power profile and Charging mode with a thin divider and use matching profile colors in the popout and battery icon.
- Choose a reasoning setting in Companion for Ollama models that report adjustable options.

- Arrange built-in and custom bar actions in Settings, with live layout changes and no empty pills. Existing custom commands retain their places until edited.
- Use Power on battery and desktop systems, with live profile status, battery warnings, and a charging-range display where supported. Bar popouts refresh automatically and use quieter controls, a simpler calendar, and separated notification cards.

- Keep the workspace pill width steady when switching among the same workspaces, including the last button.

- Redesign and polish the custom shell's Clipboard Picker, Wallpaper Selector, Power Menu, Themes Switcher, and App Launcher (`scripts/clipboard_picker.py`, `scripts/wallpaper_picker.py`, `scripts/gtk_menu.py`, `scripts/shell_material.py`, `scripts/shell_motion.py`, `scripts/shell_typography.py`, `scripts/y2k_style.py`, `scripts/desktop_branch.py`): add a split-pane Clipboard inspector with type filter, live color/image/text previews, `Delete Entry [Del]` (also triggered via the `Delete` key via `cliphist delete`), hover-to-reveal total entry count, dedicated scrollbar gutter, and an in-window `Clear all` confirmation modal; upgrade Wallpaper Selector to a 4-column 16:9 card grid with compact single-row `[swatch + count]` color chips, a circular multi-hue `All` dot matching the monocolor outline, a classic folder icon, and in-place directory switching with loading spinner; group Power Menu into session actions and `SESSION EXIT` backed by an in-window confirmation modal, eliminate hover/keyboard ghost selection residue, and trim excess bottom height; upgrade Themes Switcher with an aligned OS-bar sun/moon day/night toggle, in-place `Auto` toggling, and flush Hyprland-owned window corners on standard themes (including Violet); add Chromium-style frame-synced smooth wheel scrolling and click/type-only search focus across shell menus; and retire warm Power Menu and Clipboard processes on branch activation.

- Polish Zen Settings navigation, header, controls, and loading states
  (`scripts/settings_app.py`, `scripts/y2k_style.py`,
  `scripts/settings_agent_access.py`, `native/shell/src/ui/controls.rs`,
  `scripts/vm/smoke.py`): group the sidebar into `General`, `Connectivity`,
  `Personalization`, `Hardware`, and `AI & extensions` with `System` first and
  selected on open; remove the top-right Refresh button (adding automatic file,
  focus, and live-state refreshing), remove the header close (`×`) button, and
  clarify `Restore page defaults` as page-scoped; replace all `"Working…"` text
  indicators in Settings and shell control popups with crisp vector spinning-arc
  animations localized to the loading page, button, row, or dialog; align
  non-material theme corners (including Catppuccin Mocha) flush with Hyprland's
  rounding; make toggle switches mathematically concentric (`44×24` track,
  `20×20` circle, zero left sliver/border halo); add vertical padding,
  line-height, and `gtk-hint-font-metrics` so scaled slider values (`34%`,
  `124%`) and bar degree symbols (`°`) render cleanly without top-row clipping
  or repaint flicker; update toggle `state-set` handling and CSS transitions so
  track color fades smoothly in sync with the knob; stabilize `Default apps`
  and other `GtkDropDown` popovers against micro-drag dismissal and spurious
  auto-refreshes; and match `zen-shell` bar CPU temperature, beside-battery `%`,
  and clock readouts (`native/shell/src/ui/bar.rs`, `native/shell/src/config/css.rs`,
  `native/shell/src/main.rs`) to the inside-battery bold `Adwaita Sans`
  typography and theme accent color.

- Overhaul Zen Settings visual architecture and cross-theme styling across Y2K,
  Sea Glass, and all current and future palette themes (`scripts/settings_app.py`,
  `scripts/y2k_style.py`, `scripts/sea_glass.py`, `scripts/shell_material.py`,
  `scripts/shell_typography.py`, `scripts/surface_effects.py`, `scripts/gtk_menu.py`):
  unify the split-pane sidebar/headerbar frame with 22px rounded outer corners,
  derive light/dark surface elevation, borders, switch/slider tracks and thumbs,
  bordered theme swatches, and contrast-verified foreground tokens parametrically
  from theme palettes, refine Sea Glass frost texture and Y2K surface/button
  finishes, and use consistent monochrome symbolic icons across navigation,
  disclosures, and the System hero card.

- Give Clipboard selection a separate left marker and a rounded outline
  around the text or thumbnail. Use Exo 2 for search and the entry count.
- Remove GTK scroll-edge shadows from the desktop's custom shell apps.

- Place Clipboard's older-entry control at the end of the scrollable list,
  swap the shown count for the total on hover, and align entry types on the
  right. Use each theme's display font for the Clipboard and Wallpapers titles,
  with Y2K Air's Adwaita Sans as the fallback.

- Redesign the Zen Settings `System` hero card (`scripts/settings_app.py`): move profile picture controls into two rounded-square icon buttons below the avatar (custom bold cartoon pencil for choosing a photo and circular arrows for resetting it), place the OS name, version, and geometric OS emblem at the top-right and compact `Copy specs` at the bottom-right of the hero card, and keep `Arch Linux` under `Software → Operating system`
- Remove the `Welcome` page and global headerbar `Curated | Fine-tune` switch in Zen Settings (`scripts/settings_app.py`, `scripts/settings_shell.py`, `scripts/settings_speech.py`, `scripts/settings_companion.py`, `scripts/desktop_menu.sh`, `scripts/settings_backend.py`, `scripts/render_hyprlock.py`, `scripts/switch_theme.sh`): default Settings to `System` first with a clickable profile picture avatar (`Reset photo` when set, edit badge, and large `176px` rounded-square avatar in Hyprlock), hardware tiles, storage bar, right-aligned software specs with inline `Rename…` beside `Desktop name`, unclipped value labels, and flush rounded hero card styling; align `Desktop theme` swatches; clarify `Login & boot background` and `Apply to boot & login`; load all XKB keyboard layouts with search filtering in `Keyboard & mouse`; keep loading animation selectors as unclipped rounded squares; make switch knobs and slider thumbs circular (`border-radius: 999px`); clear the inner entry fill on `Find a shortcut`; replace raw GTK expanders with styled `DisclosureSection` drawers; dim disabled setting row titles; and make `.segmented` active pills taller and flush inside their rounded border

- Open Clipboard with the newest 25 entries and load older entries in batches
  of 50. Hover over the shown count for the history total. Close the wallpaper
  picker process when its window is dismissed and reuse previews from disk.

- Match Alt+Tab workspace badges and their hover close controls to the
  active workspace pill in the bar.
- Gently dim off-center Gallery cards and add a clickable position strip that
  follows workspace order.
- Move the same window cards through the Alt+Tab Gallery as selection changes.
  Make workspace numbers bolder and the badge more compact.
- Add a close button to hovered Alt+Tab cards, simplify the workspace number,
  and enlarge Gallery with a brief settle for its front card.
- Make Alt+Tab workspace badges easier to read and add a brief Grid selection
  zoom that snaps immediately with reduced motion.
- Keep Alt+Tab cards in workspace order and add a stacked Gallery layout in
  Keyboard & mouse settings. Schema 13 defaults to Grid. Fix wider cards with
  long window titles and commit reliably when the switcher modifier is released.
- Port Alt+Tab to the resident Rust shell. Quick taps switch to the previous
  window, while holding the shortcut opens a theme-aware grid with live previews.
  Existing shortcut edits carry over and fresh installs use the shell binary.

- Remove the `Welcome` page and global headerbar `Curated | Fine-tune` switch in Zen Settings (`scripts/settings_app.py`, `scripts/settings_shell.py`, `scripts/settings_speech.py`, `scripts/settings_companion.py`, `scripts/desktop_menu.sh`, `scripts/settings_backend.py`, `scripts/render_hyprlock.py`, `scripts/switch_theme.sh`): default Settings to `System` first with a clickable profile picture avatar (`Reset photo` when set, edit badge, and large `176px` rounded-square avatar in Hyprlock), hardware tiles, storage bar, right-aligned software specs with inline `Rename…` beside `Desktop name`, unclipped value labels, and flush rounded hero card styling; align `Desktop theme` swatches; clarify `Login & boot background` and `Apply to boot & login`; load all XKB keyboard layouts with search filtering in `Keyboard & mouse`; keep loading animation selectors as unclipped rounded squares; make switch knobs and slider thumbs circular (`border-radius: 999px`); clear the inner entry fill on `Find a shortcut`; replace raw GTK expanders with styled `DisclosureSection` drawers; dim disabled setting row titles; and make `.segmented` active pills taller and flush inside their rounded border

- Polish Zen Settings → Bar (`scripts/settings_shell.py`, `scripts/settings_app.py`): center single-line row labels vertically with their controls, add `:disabled` widget styling, widen slider readout widths so `px` units do not shift tracks, group Fine-tune typography/opacity controls into the `Fine-tune` section, improve empty/limit/disabled copy, add custom launcher icon `Clear`, label `Add bar action` dialog inputs, and wrap long path/command details cleanly

- Fix the Rust shell center bar pill (`zen-shell`) so empty workspaces/idle desktops switch the center stack to empty without trailing `...` ellipsis, smoothly swoosh closed to zero (critically damped without post-disappearance bounce) instead of leaving a residual pill, clear stale frame-clock seeds on `CenterWidth`/`CompanionOrb`/`Workspaces`/`Feedback` springs so idle transitions animate reliably, and read Companion preferences from `settings/preferences.json` while refreshing center pill state on reload
- Fix menu-to-menu switching races (`bind_bar_click` release deduplication, backdrop positioned below the full top bar, immediate switch teardown, and `PopupMorph` frame-clock wakeups), suppress sibling bar hover highlights while a popout is open, and implement the native Rust GTK4 Windows 11-style GUI Task Manager (`dev.zen_dotfiles.TaskManager` via `zen-shell --task-manager`) with axis-labeled Performance graphs, memory composition bar, dual Disk/Network throughput series, process categorization/copy inspector, user Services, and Startup apps
- Replace anchored bar popup neck bridges with detached floating cards, fix
  compositor edge-blur artifacts, and redesign the System Activity popout
  (`native/shell/src/config/css.rs`, `native/shell/src/ui/popup_morph.rs`,
  `native/shell/src/ui/popup.rs`, `native/shell/src/state/controls.rs`,
  `native/shell/src/ui/controls.rs`, `native/shell/src/main.rs`): scope GTK 4.24
  `backdrop-filter: blur(20px)` to the rounded `.popup-card` (with
  `backdrop-filter: none` on `.popup-morph`) and keep outset shadows below
  Hyprland's `ignore_alpha` threshold so no blur halo leaks past card edges;
  animate cards from the clicked bar anchor with a clean `COLLAR_HEIGHT` air
  gap, subtle top-rim anchor radial glow, unified child scaling, and
  `.popup-open` active bar button highlighting; and upgrade `glass-cpu` into a
  live-updating visual dashboard with three 240° Cairo arc gauges (CPU %,
  Thermal °C, RAM % with GiB), a smooth Catmull-Rom activity sparkline + load
  badge, and top active processes with usage bars.

- Fix new Wi-Fi connections in the bar and Settings using private password input.
- Make manual display layouts cooperate with Kanshi (Super F12 resumes automatic
  profiles), explicitly re-enable disabled outputs, verify applied modes before
  confirmation, select the closest live refresh rate, and keep rollback errors visible.

- Connect anchored bar popups to the bar with a unified rounded-fillet
  silhouette (`native/shell/src/ui/popup_morph.rs`,
  `native/shell/src/platform/layer.rs`): keep the bridge anchored flush at
  `y = 0` with `FILLET_KAPPA` concave shoulders, continuous `solid`/`glass`/
  `sea_glass`/`minimal` fills, and an open-top stroke aligned against the bar
  edge (`(bar_bottom - 1).max(0)` across `pills`, `continuous`, and `preview`
  layouts).

- Fix live shell performance, responsiveness, and popup interactions: eliminate
  the `CenterWidth`/`GtkStack` 180px relayout warning storm, bound urgent
  workspace pulse animations, fix `feedback.rs` `RefCell` re-entrant map panic,
  switch Night Light (`ipc_on` single-chunk `.hyprsunset.sock` read + native
  toggle) and Keep Awake (`systemd1` D-Bus toggle) off Python/CLI polling with
  instant bar updates, restore click-outside dismissal on `.popup-backdrop`
  across monitors, sequence menu-to-menu `PopupMorph` transitions with warm
  `Sound`/`Network` caching (`ControlsPanel` cold-open deferral), and group
  Settings shortcut lists cleanly to stop Keyboard & Mouse scroll CPU spikes.

- Replace the Python GTK4 glass shell runtime with a native Rust `zen-shell`
  binary (`native/shell/`, Cargo edition 2024 using `gtk4`, `gtk4-layer-shell`,
  `gio`/`glib`, `cairo-rs`/`pangocairo`), preserving theme/preference live
  reload, CSS styles, popup morphing, native `MaterialClient` slot tracking,
  inlaid battery drawing, MPRIS/Hyprland/notification D-Bus integration, and
  async controls/companion execution without blocking the GTK main loop; retire
  the 12 shell-only Python modules while retaining shared helpers used by
  Settings and menus; wire `zen-shell` build/caching (`scripts/zen_shell_bin.py`),
  session wrappers, `install.sh`, `scripts/desktop_branch.py`, offline Cargo
  vendoring in `scripts/ci/Dockerfile`, `make shell-build`/`make shell-check`,
  and migrated Rust + Python regression tests (`tests/test_rust_shell.py`).

- Rework agent instructions and progressive-disclosure skills: streamline
  `AGENTS.md`, `DEVELOPMENT.md`, `docs/RELEASES.md` (updated to
  `CURRENT_SCHEMA = 12`), and `docs/ARCHITECTURE.md` into concise routing and
  reference guides; add `agent-skills/desktop-vm/SKILL.md` and
  `agent-skills/desktop-settings-ui/SKILL.md` alongside a top TL;DR in
  `scripts/vm/README.md`, grouped `Makefile` help, and deduplicated
  `CHANGELOG.md` `Unreleased` notes. Development docs/skills only; no desktop
  runtime changes or preference migration.

- Morph bar popouts organically out of the clicked bar pill (`scripts/shell_popup_morph.py`)
  using a frame-clock underdamped spring (`popup_morph`) with volume-conserving
  squash-and-stretch, dynamic geometric expansion from an anchor seed capsule,
  exact color and opacity matching with the bar pill across all shell styles, a
  genuinely morphing multi-layer GPU outset shadow that blooms and drops in
  lockstep with the popout, an outline contour that dynamically morphs with the
  expanding boundary, GPU-clipped origin-based content unfold avoiding layout
  recalculations on frame ticks, and strictly symmetric smooth pinch-off
  extrusion eliminating angled shoulder artifacts, neck kinks, and runtime
  transform crashes. Enforce a single open bar popout at a time across status
  controls, calendar, notifications, media, and companion, dismiss open popouts
  when clicking outside via a transparent click-catcher layer surface, and bind
  capture-phase click gestures on bar buttons while skipping redundant 5-second
  icon/tooltip resets so stationary second clicks reliably toggle popouts closed.

- Place media-key feedback at the bottom of the active display. Keep its rounded
  background and uniform contour inside the same fade, without a second themed
  window material obscuring corners or remaining after dismissal. Remove cold GI
  imports from media-key helpers, skip compositor queries on single-display
  setups, and release the hardware-action lock before delivering UI feedback;
  reject stale readbacks from delayed senders. First presentation shows the
  resulting level immediately, while subsequent changes retain spring motion.
  Media keys now send native IPC to an on-demand serial worker in the running
  shell, avoiding Python startup on every press. Bar scrolling uses that worker
  directly; repeated equal volume steps combine without losing their total
  change or reordering reversals and mute toggles. If the shell is unavailable,
  the independent Python helper still
  performs the action. Reload Hyprland and restart the shell after source
  integration; key identities, customized chords and preferences are preserved.

- Reset application launcher scroll position to the top whenever the launcher is
  presented or dismissed, and clamp cursor targeting to visible rows within the
  viewport so opening the launcher never moves the cursor to an out-of-bounds item.

- Promote `Curated` / `Fine-tune` to a single global pill toggle in the
  top-left Settings headerbar to progressively disclose advanced and
  pixel-tuning controls across `Appearance`, `Bar`, `Keyboard & mouse`,
  `Speech`, `Notifications`, and `Companion`, while splitting bar pill padding
  into independent `Vertical pill padding` (`2–16 px`) and `Horizontal pill
  padding` (`4–32 px`) sliders (preserving saved `Fine-tune` slider values when
  in `Curated` mode).
- Preserve Settings scroll position on same-page refreshes and eliminate
  user-visible busy-loading across Settings and the top bar: keep Settings
  controls and navigation interactive during background saves, cache page data
  with stale-while-revalidate and precomputed theme palettes/wallpaper
  thumbnails, batch Hyprland `getoption` queries over the IPC socket, query
  power profiles directly via D-Bus (`org.freedesktop.UPower.PowerProfiles`)
  and pre-warm bar popup caches (`battery`, `sound`, `network`) on shell
  startup with spring `popin` layer animations (`zenLayerOpen` /
  `zenLayerClose`), reload bar preferences live in-process via the
  `reload-preferences` action on `dev.zen_dotfiles.GlassShell` instead of
  restarting `zen-shell.service` on every slider/toggle change, and delay popup
  `Working…` indicators until slow operations exceed `450 ms`.

- Vertically center workspace buttons and the moving highlight capsule within
  the bar pill row, and prevent tall fallback-font glyphs in window or media
  titles from permanently expanding the bar height across the session.

- Show brief native feedback from the existing shell for output volume and mute,
  microphone mute, screen brightness, and supported airplane mode. Existing
  actions, volume steps, brightness steps, repeat behavior and customized key
  chords are preserved; one noninteractive surface shows the actual resulting
  state and reports unavailable hardware. No preference migration or package
  is required. `python scripts/shell_feedback.py --demo` previews the production
  renderer without changing hardware.

- Add bounded native visual scenarios to the existing VM agent: short recordings,
  keyframes, contact sheets, source identity, cleanup and recorder-free CPU
  observations. Capture validity is separate from visual-quality judgment.
  Development tooling only; no preference migration or host activation.

- Add `make lab-ready` / `agent.py ready --deploy` to compare the real guest
  source with the current checkout, sync when different, activate ordinary
  desktop changes and verify health. Transfer only changed files; preserve
  rendered outputs/guest choices until their host input changes. Unchanged starts skip transfer and service
  restarts; no background watcher or per-start snapshot is added. Failed
  activation remains pending. Installation/system changes still require their
  documented explicit steps. No desktop preference migration or host activation.
- Bound lab retention to current evidence, the current healthy baseline and a
  useful previous rollback; retire obsolete diagnostics deliberately with a
  compact inventory. The shared lab retained `current-desktop-20261108` and
  `portable-source` and reclaimed 9.69 GiB by deleting 13 obsolete snapshots.
  See [storage and startup validation](docs/validation/2026-11-08-vm-storage-startup.md).

- Restore the workspace-switch border shine for Y2K Air, matching the other Y2K themes. No preference migration is required.

- Refine Y2K Air workspace selector with a clean continuous color gradient in
  both light and dark modes while preserving Y2K Light's specular liquid-glass
  gradient. Eliminate headerbar and sidebar seam boundaries in Settings for a
  continuous window backdrop. Accept y2k_air in install.sh theme validation.

- Set dictation to hold Super + Space, with Super + Shift + Space to toggle.
  Super alone still opens applications; the Agent hub loses its shortcut. Existing
  customized shortcuts need to be changed in Settings. Reload Hyprland and restart
  the speech service to use the updated bindings and hints. No schema migration.

- Enable three-finger horizontal touchpad swipes to switch workspaces. Reload
  Hyprland after updating the configuration; no preference migration or
  hardware-specific installer changes are needed.

- Reduce shell/launcher polling overhead with direct Hyprland/systemd reads,
  fewer cold-launch probes and combined media metadata, and parallelize staged
  theme rendering. Keep existing visuals and CLI fallbacks; use the native lock
  clock. Correct lid retries, clipboard text/image detection, audio connectors,
  wallpaper fallback, package-error reporting and renderer lifecycle guards.
- Close companion database connections and harden login, child cleanup, display
  confirmation, unavailable hardware/runtime state and session recovery. Charge
  setup, writing and rollback now select the same supported BAT0/BAT1 controller.
  Restart owned user utilities after source integration; preferences/schema are
  unchanged. Refresh charge controls explicitly through Settings to install the
  updated privileged helper. Greeter changes require their separate managed
  refresh; no root assets are published by source integration.
- Preserve unrelated local code edits during integration and rollback, while
  refusing changes that overlap the task. Validation, audit claim corrections
  and deferred miscellaneous findings are recorded in the [audit report](docs/validation/2026-10-28-performance-audit.md).

- Stop the shell continuously refreshing after a bar action, which could keep a
  CPU core busy and repeatedly invoke power profile commands. Restart the shell
  to load the fix; no preference migration is needed. Follow up with a native
  desktop check of idle CPU and bar actions after activation; the shared VM was
  occupied during this urgent fix.

- Finalize Y2K themes: ship Y2K Max (`y2k`) and Y2K Light (`y2k_light`) with
  translucent acrylic glass styling, dynamic wallpaper inlay contrast, and
  calibrated drop shadows. Deprecate and remove legacy `y2k_v1`.

- Move one shared workspace-selection capsule between buttons with the existing
  spring instead of fading each button's fill independently. Labels, button
  sizing and urgency remain owned by their existing widgets; reduced motion
  snaps the capsule directly to the selected workspace. No preference migration
  or new dependency is required.

- Add a brief vertical compression to the moving workspace capsule. It scales
  with the workspace jump and number of available tabs, capped at five, while
  leaving button hit targets unchanged. Cache rounded GTK geometry writes so
  settled pixels do not repeatedly queue layout during motion. No preference
  migration or new dependency is required.

- Let the workspace pill grow to fit its workspace buttons. The previous
  120/240 px cap and automatic horizontal scrolling are removed, so typical
  multi-workspace sets remain visible in the left bar group. No preference
  migration or new dependency is required; restart the owned shell to load the
  change.

- Animate bar title/media width changes with the shared selection-style spring.
  The center region stays within 180–360 px for visible content and settles at
  zero for empty or companion-only states; rapid retargets preserve velocity.
  GTK continues the content crossfade without competing allocation
  interpolation. Reduced motion snaps width immediately, and unmap/remap stops
  and reseeds the frame clock. No preference migration or new dependency is
  required.

- Add animated Y2K light reflection ray to Hyprland window borders:
  - Active windows feature a 2px multi-stop specular light reflection ray
    gradient (`rgba(1456a8cc)` → `rgba(71e9ffff)` → `rgba(ffffffff)` →
    `rgba(71e9ffff)` → `rgba(1456a8cc)` with lower cyan bounce light), matching
    the Y2K bar capsule light reflection language.
  - Native Hyprland `borderangle` animation smoothly glides the specular reflection
    ray around the active window perimeter at 65 deciseconds per rotation with
    unfocused windows resting on deep sapphire/cobalt glass.
  - Hyprland `border` color transition animates active/inactive focus changes via
    `easeOutQuint`.

- Keep the bar's center content allocated until its outer fade finishes, so
  hiding a title or media label does not collapse it into a narrow pill. The
  hide can reverse cleanly if content returns during the fade, and reduced
  motion still removes the transition. Workspace selection text and fill now
  change together to keep labels legible during reversals. No preference
  migration or new dependency is required; regression coverage checks delayed
  hiding and immediate restoration when content returns.

- Introduce a shared motion policy for Settings page navigation, bar
  title/media changes, workspace feedback and the companion orb. Exact springs
  now support all damping regimes, velocity-preserving retargets, unit-specific
  settlement and safe long-frame stalls. GTK and the desktop's
  `enable-animations` preference changes are followed live, including sessions
  without an XSettings bridge; hidden/settled custom ticks stop. No preference
  migration or new dependency is required; restart Settings and the owned shell
  to load the change. Native layer motion remains compositor-owned. See [the motion
  contract](docs/MOTION.md); physical refresh/presentation performance remains
  subject to native VM and hardware validation.

- Restore spring motion for Hyprland windows in the Lua configuration. The
  migration to Lua had left the motion preview's window curves out of the
  loaded configuration, so windows kept the theme's easing animations. Shared
  open, close and movement springs now load after theme rules with a visible
  opening overshoot and a slower, smaller closing return. Reduced motion remains
  controlled by the existing global animation setting. Workspace switching now
  uses its own underdamped spring on the compositor's slide transition; its
  initial sweep is slightly quicker, with the total transition shortened to
  350 ms. Damping is reduced slightly so the slide overshoots farther and has a
  more visible inward return.

- Convert Hyprland configuration, theme fragments and runtime controls to Lua.
  Locally authored legacy theme fragments are converted without changing the
  originals. Preview upgrades carry supported customized shortcut chords;
  unsupported legacy config edits are refused rather than discarded. A new
  Hyprland session is required when changing configuration languages.
- Track newly created Hyprland links across preview switches, and remove them
  on preview stop. Refuse to replace unowned regular configuration files.
- Run GTK widget checks on a virtual display in the isolated development
  container. This adds development-only Xvfb and xauth dependencies.

- Complete Y2K Futurism V2 (`y2k` / `y2k_v2`) bar capsule finish, typography, emblem,
  and workspace transition wave, plus configurable bar pill inward padding:
  - Bar capsules & active workspace drop: Apply a split-horizon glossy 3D gel
    sheen (47%/49% horizon equator) and lower cyan bounce across all bar pills
    without Sea Glass grain override.
  - Workspace transition wave (`BarSwoosh`): Animate a directional, $C^1$-continuous
    border-ring wave (`E(0) = E(1) = 0`, `E'(0) = E'(1) = 0`) strictly on the
    outer capsule border (`pill.compute_bounds(pill)`) with zero endpoint jump.
  - Launcher emblem (`themes/y2k/emblem.svg`): Contrast a deep electric-cobalt
    tilted planetary orbit (`#0d63d6` → `#07347a`) with dark sapphire occlusion
    against an ice-white 4-point pulsar star.
  - Split-horizon glassy bar typography: Render Y2K V2 bar labels in `Audiowide
    Italic` with an internal 46%/53% split-horizon glass fill, deep-cobalt
    contour, upper white lip, and soft cyan halo.
  - Configurable pill inward padding (`pill_padding`): Increase default bar pill
    breathing room from `4px 8px` to `7px 14px` and add a **Pill padding**
    slider (`2–16 px`) under **Settings → Bar**.

- Reconstruct Y2K V2 glass materials with convincing optical depth, replacing the
  rejected finish of opaque teal icons over shaded plastic:
  - Day bar pills: Visibly translucent, airy pale acrylic with subtle upper sheen
    and 1px borders, transmitting the desktop background.
  - Night bar pills: Clear deep-blue glass with restrained upper rim reflection,
    suppressing heavy 2px cartoon cyan contours and broad diagonal light leaks.
  - Status icons & display glyphs: Perceptible optical depth via stacked specular
    shoulder, contact shadow, directional transmission gradient, and anchored
    upper-left specular glints, removing dynamic cursor-following spotlight.
  - Reading typography: Audiowide and Exo 2 text kept crisp and distinct from 3D
    glyphs with 100% Pango clarity; active workspace numerals achieve >4.5:1
    contrast over cyan accent capsules.
  - Compositor integration: Handled GTK 4.24 `ext_background_effect_v1` surfaces
    with empty blur regions in native material passes so glass remains active.
  No preference migration, schema change or host activation. See
  [glass material validation](docs/validation/2026-10-24-y2k-glass-material.md).

- Give Y2K V2 bar text/status glyphs and display headings a polished inlay:
  wallpaper-tinted ink, a fine lit edge, contact shadow and localized pointer
  highlight. Day bar pills use pale translucent acrylic with dark blue ink;
  night retains its deeper glass and short upper reflection. Native GTK controls,
  personal fonts/artwork and fitted battery numerals retain their behavior.
  Reduced motion disables the pointer highlight; other themes, Minimal and
  older GTK use their ordinary foreground. No new dependency, preference
  migration or host activation. See
  [inlay validation](docs/validation/2026-10-24-y2k-inlay.md).

- Soften Y2K V2 status icons into continuous, subtle cyan/blue blends, removing
  the narrow middle highlight. Replace night’s diagonal light leak with a short
  upper-edge reflection; daylight’s finish, fonts, emblem and wallpapers remain
  unchanged. No preference migration or host activation. See
  [soft reflection validation](docs/validation/2026-10-24-y2k-soft-reflections.md).

- Polish Y2K V2’s top bar with Audiowide workspace numbers, center content and
  CPU/clock readouts, while retaining simple battery numerals and personal font
  overrides. Add directional sunbeam reflections and mode-specific chrome
  gradients on the existing status-icon silhouettes, including muted and DND
  states. Replace the figurative launcher emblem with two spare swept ribbons.
  Wallpapers, V1, preferences schema and host activation remain unchanged.
  See [sunlit polish validation](docs/validation/2026-10-23-y2k-sunlit-polish.md).

- Refine Y2K Futurism as V2 with flowing cyan acrylic, curved reflections, fine
  chrome rims, smoother controls and the original Slipstream launcher SVG.
  Preserve the initial design as selectable **Y2K Futurism V1** (`y2k_v1`);
  both designs retain byte-identical day/night wallpapers.
- Themes may supply body/display/bar typography. V2 bundles unmodified Audiowide
  and Exo 2 under SIL OFL 1.1, including notices; fonts register privately in
  owned GTK processes. Bar settings offer theme typography or a personal font,
  and theme emblems or explicit symbols/custom artwork. Schema 11 upgrades the
  former stock Sans 11/star choices to theme defaults; personal alternatives and
  unknown preferences survive, with an exact pre-migration backup. Existing
  `y2k` selections become V2; select `y2k_v1` to retain the earlier appearance.
  Other themes retain Sans/star defaults. No host activation or VM architecture
  changes. See [V2 validation](docs/validation/2026-10-23-y2k-futurism-v2.md).

- Add Y2K Futurism with coordinated day/night palettes and original generated
  chrome-orbit wallpapers (1672×941 tool output; no living beings). Static chrome
  highlights, glossy controls and cyan/violet edges cover owned shell surfaces
  and the existing app renderers, without new dependencies or a compositor plugin.
- Theme-owned `wp-light` / `wp-dark` PNG/JPG images now follow appearance changes,
  including automatic mode changes. Personal stills/videos remain selected;
  `--reset-wallpaper` restores the current mode's theme image. Existing themes
  without a pair keep their behavior. Selecting a personal copy of the currently
  displayed image now records that choice even when its pixels are identical.
  The initial addition required no schema migration; V2 adds theme identity
  defaults as described above. Select Y2K after integration. Managed login/boot assets still require
  explicit refresh. See [theme guide](docs/THEMES.md) and
  [native validation](docs/validation/2026-10-23-y2k-futurism.md).

- Decouple unrelated preference tests from literal `schema_version` integers by
  asserting `settings_schema.CURRENT_SCHEMA`, and add `scripts/desktop_branch.py`
  (`make branches`, `make try`, `make try-stop`, `make integrate`, `make rollback`)
  so task worktrees from multiple agent harnesses can be previewed across the
  full desktop (switching `~/.local/share/zen-desktop/source` and user links
  reversibly), integrated while transactionally preserving all runtime-generated
  files (including greeter, Plymouth and transition artwork), auto-resolved
  across `CHANGELOG.md`, `defaults.json` and `CURRENT_SCHEMA` test assertions,
  activated with diff-aware service restarts (`zen-shell`, `zen-launcher`,
  `zen-speech`, `zen-live-wallpaper`) and health checks (`systemctl is-active`,
  `hyprctl configerrors`) plus per-phase `timings_ms`, or rolled back at the
  task level in one command. Reuse unchanged `native/material` build artifacts
  in `make material-check` and `make check`.

- Add Flex wallpaper-derived light/dark palettes, optional isolated Matugen
  generation, strict contrast/provenance validation and reusable theme compilation.
  Local themes join both pickers and the existing desktop app renderers, including
  a generated Neovim palette. Built-in sources remain available.
- Add optional silent video wallpaper playback with still posters for lock/login,
  a session-owned player and pause/resume on battery/AC. Installer flags expose
  Matugen and mpvpaper/ffmpeg without adding them to the normal package set.
- Add the optional Mochi companion beside title/media: pointer-following spring
  motion, hover reveal, editable Super+J / Super+Shift+J shortcuts, typing,
  request-owned push-to-talk through the existing Speech service, inspectable
  local notes and explicit tone adaptation. Connect Ollama or a JSON command
  bridge for open-ended conversation; TTS is outside this change.
- Add optional active-window context and versioned usage/reset snapshots/bridges.
  Context stays off by default; unavailable and stale usage is labelled. No
  automatic account authentication, continuous observation or wake-word listener.
- Add a portable skill exporter for ten coding-agent tools and one strict theme
  authoring skill. Add local plugin inspection/install/trust/enable/disable/remove
  and launcher/companion actions; no marketplace or bundled plugins.
- Add first-login setup guidance for new installations and a reusable Welcome
  page. Schema 9 → 10 preserves Speech, existing preferences and unknown fields,
  backs up original bytes and leaves companion/video disabled. Reinstall user
  links, reload Hyprland and restart the owned shell after integration; no root
  assets or host activation are part of this development change. See the
  [validation record](docs/validation/2026-10-22-desktop-vision.md).

- Add local (`faster-whisper`) and cloud API (Groq, OpenAI, custom OpenAI-compatible)
  speech-to-text with a floating non-focus-stealing Sea Glass dictation HUD
  (`zen-speech.service`, `scripts/speech_service.py`) and a native `Settings → Speech`
  page (`scripts/settings_speech.py`, `scripts/speech_to_text.py`). Select
  `small.en` (`Systran/faster-whisper-small.en`, int8, 4 P-core threads) as the
  default model for hybrid AVX-VNNI CPUs (including Battery Saver mode), provide
  Low/Mid/High hardware model tiers with one-click download/remove in `~/.local/share/zen-desktop/speech`,
  and condition recognition for agentic/vibe-coding technical vocabulary. Bind
  `Fn` (`XF86WakeUp` press/release) for push-to-talk and `Super + Fn` for toggle
  dictation; releasing/detoggling copies the transcript to the Wayland clipboard
  and pastes into the active terminal (`Ctrl+Shift+V`) or GUI window (`Ctrl+V`).
  Store API keys privately (`0600`) outside tracked preferences. Migrate schema
  8 → 9 losslessly with exact backups. Reinstall user links for `zen-speech.service`
  and reload Hyprland; `uv` and `wtype` are added to `packages/pacman.txt`.

- Simplify Settings around clear labels and grouped controls, removing repetitive
  page/row descriptions while retaining permission, safety and hardware status.
  Theme dropdown popovers and use inline battery display choices. Default new
  installations/restores to a number inside the battery, with softer slate ink;
  preserve existing display choices on upgrade.
- Add configurable background blur (0–20) in Appearance, including an unblurred
  translucent option. Schema 7 → 8 preserves old fields and exact backups.
- Keep workspace buttons stable and animate active width with a damped spring,
  an accent gradient/glow and subtle attention pulses. Compact viewport sizing
  follows actual buttons, with no stale empty-workspace gap or idle frame loop.
  Use one persistent bar layer so hiding the empty center retains reserved space.
- Prioritize playing media in the center, with artwork and anchored controls;
  paused media yields to the current window title. Empty workspaces leave the
  center clear. Title/media transitions crossfade and popup layer fades remain
  compositor-owned. See [native verification](docs/validation/2026-10-22-settings-and-shell-motion.md).

- Explicitly request background blur on GTK 4.24 material surfaces. Its new
  Wayland background-effect protocol otherwise opts transparent surfaces out of
  compositor blur. Keep the older GTK compositor fallback, independent bar/shell
  opacity and opaque foreground; disabling translucency removes the request.

- Separate bar transparency from the other shell windows and terminal, retaining
  one shared transparency toggle. Add status/launcher icon sizing and use the
  selected launcher artwork in Settings’ Bar navigation entry. Increase default
  icon sizes to 22/28 pixels. Schema 6 → 7 preserves the previous opacity in both
  controls, existing custom icons and fonts, and an exact migration backup.

- Give shell icons heavier, rounded silhouettes: filled Fluent sound, moon,
  bell, star, network display and coffee icons, plus broad original Wi-Fi,
  Bluetooth and sun artwork. Retain upstream MIT and NOTICE files with pinned
  provenance; add no icon runtime dependency.
  Keep existing launcher selections compatible under the displayed Shiny star
  name. Remove the protruding battery charging bolt; charging strengthens the
  housing edge. Fit bold proportional UI numerals inside the battery independently
  of the bar font, retaining the continuous fill and warning colors.

- Make installed local agent harnesses searchable in the application launcher
  by name or “agent”, with explicit terminal-agent labels and the same independent
  application lifetime as other launch paths. No installation or account setup.

- Reserve the shared desktop VM for a whole checkout-owned testing session,
  including gaps between commands. Retain OS-lock exclusion for older tools,
  explicit idle handoff/stale recovery and read-only diagnostics. Require a
  clean baseline/full publication when switching features, track merged source
  provenance and refuse UI tests after incomplete deployment. Claim/release
  once per testing session; no per-feature VMs or background polling.

- Refine the themed shooting-star glyph with a softer star and a single curved
  trail. Flatten shared Settings header/body and sidebar/content seams while
  keeping the outside Sea Glass window corners rounded. No preference changes.

- Add theme-colored outline thickness/contrast controls and a shared shell/kitty
  translucency toggle with adjustable transparency in Appearance. Sea Glass
  defaults to a blurred, translucent background; disabling it restores opaque
  backgrounds while keeping text and icons clear. Preserve prior choices through
  schema 5 → 6 and retain exact migration backups.
- Make battery layouts discoverable through Settings search and reveal matching
  controls. Show % beside the battery, a bare number inside, or no number; keep
  the icon geometry unchanged. Refine theme-colored rounded shell glyphs and
  subtly emphasize connected network/Bluetooth devices in direct panels.
- Reconcile workspace viewport sizing after the first mapped frame and disable
  scrolling while its buttons fit. Keep overflow scrolling for larger lists.
- Rename the displayed Emergency mode to Battery saver, retaining its internal
  compatibility name. Select power-saver as well as dimming on entry; restore
  the previous profile only while it is still owned by this automatic action.
  Low-battery behavior also works without charge-threshold hardware support.
- Treat yay's quiet exit-1/no-output query as no AUR updates, while preserving
  real diagnostics and unexpected exit codes. Fresh checks replace stale errors.

- Start desktop applications, terminal entries, bar actions, agent harnesses and
  update terminals in independent user units before they can fork. Restarting
  the launcher or bar must not terminate those applications or their helpers.
  Retain desktop-file activation through GIO and normal service-group cleanup.
  Existing sessions need their legacy app processes adopted before restarting
  old launchers; a new POSIX session alone does not provide that isolation.

- Introduce Sea Glass as the active material direction: frosted grain, curved
  highlights, colored transmitted light and soft inner edges across the bar,
  direct panels, Settings and owned menus. Add original wallpaper, light/dark
  palettes and ordinary Hyprland rounded borders, shadows and blur. Archive
  Liquid glass from theme pickers while retaining its assets for recovery.
- Add an original shaded shooting-star default launcher, sleeping-person and
  coffee-cup Keep awake states, a simple notification bell and lighter battery
  terminal. Preserve existing icon choices on migration.
- Show direct battery state immediately from a warm cache, refresh without a
  loading caption, and allow pointer switching between open panels. Describe
  usable network state and omit irrelevant unmanaged virtual Ethernet devices.
- Show the music indicator only for a playing MPRIS player; open its panel below
  the trigger with optional cached cover art and controls for that player. Keep
  an open paused player's controls usable. Bound cover downloads outside GTK.
- Derive occupied workspaces from actual mapped clients, size the workspace
  viewport when items change, and periodically reconcile missed compositor
  events. Schema 4 → 5 extends theme/material/icon enums without changing saved
  user choices. Update source and restart the owned shell; no root assets needed.

- Add continuously filled rounded battery artwork, yellow below 20% and red
  below 10%, with charging state and three equal-size icon layouts: number beside,
  icon only, or number over the fill. Numbers omit the percent sign. Use a soft
  sleeping-bag glyph for Keep awake. Show occupied workspaces plus the current
  workspace, including 7+ immediately and across outputs; scroll overflowing
  workspace controls instead of hiding them.
- Add Bar controls for separate pills or one continuous bar, rounded/square
  corners, outlines, optional drop shadow, all four margins and an installed
  font. Configure night-light warmth there; apply changes to an enabled filter
  without enabling an inactive one. Upgrade preferences 3 → 4 losslessly with
  exact recovery backups. Restart only the owned shell; no root refresh needed.

- Replace custom-bar Settings shortcuts with direct sound, network, Bluetooth,
  battery/power and CPU panels. Remove the left desktop hub and gear/display
  shortcuts; Super+Space opens applications. Add original configurable launcher
  glyphs and optional SVG/PNG icons, explicit battery/charging state, matching
  Bluetooth/LAN/Wi-Fi/bed glyphs and a 15% larger device-mode indicator.
- Apply every desktop palette to the custom shell's controls, active workspaces,
  capsule borders and readable tooltips. Add Liquid glass to both theme pickers
  with original wallpaper, translucent highlights and ordinary compositor blur;
  the experimental renderer remains optional. Theme changes select the matching
  bar treatment and never start Wayle while the custom provider is selected.
  Refresh palette-only changes live; use English UTF-8 command output so media
  metadata and international device names remain available and readable.
- Keep awake now uses an independent session-owned inhibitor that survives bar
  and theme restarts. An optional Bar setting inhibits lid-close suspend and
  blanks only the built-in display while active; reopening restores only outputs
  this helper blanked. Inactive Keep awake stays inactive across login/resume.
- Migrate schema 2 → 3 losslessly, adding launcher icon choices and an opt-in
  lid override. Preserve prior settings, unknown fields and exact migration
  backups. Reinstall user links for `zen-keep-awake.service`; root assets and
  the current host power state do not need changes for this bar update.

- Keep the agent/desktop hub within the pointer monitor's height, including
  eight personal actions and monitor recall. Expose CPU, Keep awake and Night
  light there when space is limited in the bar. Explicit hub opening gives it
  keyboard focus; permanent bars and automatic notifications remain unfocused.

- Read identified CPU package/die sensors in the custom bar; ignore unrelated
  firmware/device zones and invalid sentinel values. Fall back to CPU usage when
  no CPU sensor is available. Start a session-owned night-light backend only on
  request, reuse a responding external backend, and use identity mode to restore
  normal color. No default color change or Wayle runtime is required.

- Repair copied Ly PAM session registration in managed greetd installations:
  remove only duplicate optional greeter-class/logind registration, retain
  authentication and keyring rules, and preserve original recovery snapshots.
  Reject a compositor launch with missing user runtime state before spawning
  crashing processes. Initialize Plymouth restart/resume/sleep labels from mode.
  Check actual tty2 ownership before reusing the spare for a hibernation splash;
  an occupied pre-upgrade greeter terminal must remain untouched. Retain the
  complete final boot frame rather than erasing its activity and label on quit.

- Recognize installed source symlinks when refreshing the charge controller.
  Add explicit `refresh --accept-rebuilt-images` recovery for reviewed kernel
  package rebuilds: preserve current images and keep configuration receipt checks.
  Archive the prior installation; refuse rollback to stale original kernel images.

- Supervise the custom shell, warm launcher, power menu and window switcher for
  one Hyprland session. Import the live display environment and recover failed
  services after resume. Stop owned services when the compositor disconnects.
  Keep Wayle selectable for development, with no Wayle executable required by
  the custom bar. Reinstall user links and log out/in after integration.
- Add a native Bar page with Liquid glass, Solid and Minimal, capsule outlines,
  restore defaults and up to eight personal application/script actions. Preserve
  existing bar controls; add volume scrolling, direct Bar settings and a small
  agent/desktop hub on Super+Space. Theme fallback works without a native plugin.
- Recall already-open utility windows from another workspace or monitor to the
  pointer's current display without switching workspaces. Bring Settings forward;
  launcher/power/wallpaper shortcuts retain their visible-on-current-screen toggle.
- Remove the artificial 4.7-second hibernation lead-in. Introduce an original
  orbital activity style, shared login/transition backdrop and ambient idle scene.
  Locking remains independent; scene input returns to the desktop. Refresh
  managed root assets for boot/login changes; historical greeter receipts remain
  reversible. Status explains the old tty2/Plymouth tty1 handoff mismatch.
- Give Agent access readable permission/capability states, visible failures and
  connection instructions, and detected local harness launch actions. Raw input
  remains unavailable with the existing Cua compatibility contract.
- Honor manually selected Laptop/Desk/Emergency charging modes ahead of smart
  detection and fixed charge limits; expose selection and priority in Power.
- Add a package overview with explicit isolated repository/AUR checks and a
  reviewable terminal full-system update. Require pacman-contrib for checks; do
  not perform a partial pacman database refresh or an unattended AUR installation.
- Migrate preferences from schema 1 to 2 losslessly, preserving exact local
  recovery backups and existing choices. Add the missing five-minute ambient
  timer and custom-shell defaults; source updates preserve tracked local edits.
  Native checks, boot evidence and the unresolved real hibernation result are
  recorded in the [boot/shell report](docs/validation/2026-10-13-boot-shell-experience.md).

- Keep the native material session recoverable after transient GL errors. Failed
  passes now retain the live shell surface, request bounded damage for a retry
  and reset their consecutive-failure counter instead of globally revoking all
  glass after eight frames. The renderer remains observable through its failure
  counters; protocol, preferences and startup are unchanged.

- Restore a clear material hierarchy for the glass Settings window: the outer
  lens remains live, while the header, sidebar, content pane, cards, search and
  controls use high-opacity surfaces so wallpaper does not show through every
  control. Settings opts into adaptive ink and transparent preparation on both
  first launch and shortcut reactivation, with a light/dark surface treatment.
  Guard pointer-driven damage against empty framebuffer copies and recover from
  transient material GL errors instead of revoking every surface after one bad
  frame; expose renderer-failure counters through `materialstatus`. Protocol,
  preferences, startup and Wayle integration remain unchanged.

- Reconstruct complete live backdrop samples for affected glass lenses, including
  sparse damage and overlapping panes, before GPU copies. Ordinary window frames
  now follow native surface rounding instead of forcing larger corners that
  browser subsurfaces could cover. Give all three bar groups the same translucent
  outer capsule treatment; the right group retains one shared pill. Rebuild the
  optional native plugin/client to 0.5.1 and restart Settings and the bar after
  integration. Protocol remains 4; no preference migration, startup change or
  host activation is included. Native SUPER sequences, independent contrast,
  cropped recording and remaining host uncertainty are recorded in the
  [render stability report](docs/validation/2026-10-07-glass-render-stability.md).

- Let Settings launched through its existing shortcut follow an explicitly
  enabled glass renderer, including reactivation of an already-open window.
  Missing or retiring renderers retain the ordinary theme, and
  `ZEN_NATIVE_GLASS=0` explicitly keeps Settings opaque. The receipt-verified
  client and existing opaque fallback remain authoritative. Add one contrast
  backing to the outer pill around the glass bar's right-side group, with
  light/dark ink treatments. Update Python source and reopen Settings and the bar;
  no native rebuild, preference
  migration, shortcut edit or startup change is required.
  Native session/theme and contrast evidence is recorded in the
  [session/readability report](docs/validation/2026-10-07-glass-session-readability.md).

- Add explicit native spring motion to whole owned glass-shell layers, with
  pointer coordinates at the visible geometry, completed stationary hover
  updates and corrected implicit pointer grabs. Settled resize starts at the
  displayed pose; early closing retains that pose and live backdrop. Protocol
  version 4 and the optional `native_glass_motion` API retain older client/server
  compatibility. GTK reduced motion uses immediate reveal/closing. Native
  animation configuration is leased through bounded weak handles and restored
  on clear, revocation or reload. Rebuild the optional plugin and client together;
  the shell explicitly opts in, while ordinary window motion remains native.
  No preference migration, startup or host activation change. Reference-level
  smoothness, reversals and wider device/input coverage remain active work.
  Native motion/input, recording, reduced motion, idle and lifecycle evidence
  is recorded in the [layer motion report](docs/validation/2026-10-07-glass-layer-motion.md).

- Keep tiled and floating window glass live through native closing instead of
  baking the material into the foreground snapshot. The native transform scales
  the one outer lens, rounding and border; closing fade is applied once while
  active opacity and focus tint are retained. Replace only the matching closing
  blur pass. Extend the reusable native fixture for ordinary opaque/translucent
  windows, explicit glass, early closes and contrast/frame fallback. Register
  initially high-contrast GTK fallback so the compositor also restores its native
  frame on first map. Rebuild the optional plugin and GTK client together;
  protocol/client API and preference schema are unchanged.
  No startup or host activation change. Elastic motion and reference-level
  smoothness remain active work.

- Keep owned GTK layer glass live while Hyprland closes its foreground snapshot:
  native transform and fade drive both parts, with bounded weak metadata and
  invalidation on clear/new foreground. Add a reusable native closing fixture.
  Retire material clients before the supported disable command unloads the
  renderer; an unresponsive client preserves an inert module for retry. Rebuild
  the optional plugin and GTK library together. No preference/schema migration,
  startup change or host activation. The later window closing change extends
  this treatment to ordinary frames; elastic motion remains active work.

- Open owned glass-shell surfaces with transparent preparation instead of
  painting an opaque rectangle before activation. GTK layout updates the lens
  descriptor alongside the first foreground buffer; calendar layout stays
  identical across preparation, live material and fallback. Explicit preparation
  has a bounded deadline and clears on rejection, increased contrast, unmap or
  renderer removal. Ordinary Settings/menu attachment retains its opaque
  handshake. Rebuild the optional native client to use the extension; older
  libraries still attach through the existing API. No preference migration,
  startup or host activation change. Native opening frames and lifecycle checks
  are recorded in the [materialization report](docs/validation/2026-10-06-glass-materialization.md).

- The opt-in glass shell chooses light or dark labels and symbolic icons from
  its live backdrop, preventing white controls from disappearing on bright
  scenes. A stable threshold avoids flicker. Native protocol version 3 adds
  serial-tagged ink suggestions while retaining version 1/2 compatibility;
  older compositors retain the material without those suggestions. Rebuild the
  explicitly selected native component to use this extension. Opaque and high
  contrast fallback clear the adaptive styling. No startup, preference schema
  or host-system activation changes.
  The native shell calendar now sits within the same lightly tinted material
  while retaining its ordinary opaque fallback and GTK controls. The diagnostic
  scene uses elapsed frame-clock time for continuous movement, so dropped
  frames do not change its speed.
- Preserve the glass replacement bar's 68-pixel reservation on its visible centre
  capsule instead of an empty GTK window. This removes a configure/commit loop
  that kept a static desktop redrawing. Bounded trailing ink samples observe
  fresh scene damage and drain after activity stops. No host activation or
  tracked preference changes.

- Add a functional opt-in glass bar with workspace switching, active title,
  media, CPU/battery, idle inhibition, night light, Settings service controls,
  calendar, device-mode actions and session-local notification history/popups.
  An explicit session wrapper restores the previous Wayle panel on exit or
  launch failure. Settings uses the active notification owner. Ordinary startup
  and tracked preferences remain unchanged; no schema migration or host activation.
  Prefilter glass diffusion to suppress repeated fine-pattern ghosts and follow
  Hyprland's native focus dimming with the material as well as foreground.
  Adapt reflective edge contrast to the live scene and materialize optics with
  native fades. Pointer light redraws the reflective shoulder when input changes
  its direction, including with a hardware cursor; it adds no optical idle timer.
  Keep colour dispersion within the diffusion footprint over fine patterns.
  Bound GTK attachments with readable excess-window fallback and reclaim slots
  on release; drop closed shell popup references explicitly.

- Develop compositor-owned glass window frames that follow animated Hyprland
  geometry and replace the separate gradient border without changing its
  configured size or the client's input/layout. Whole-surface glass shares the
  same outer lens; ordinary application interiors remain native. Add an explicit
  session frame toggle and material/frame counters. Rebuild the optional native
  component; no tracked preference migration or host activation. The broader
  [glass window/shell goal](docs/GLASS.md), including the Wayle replacement and
  reference-level motion, remains active pending implementation and evidence.

- Add an opt-in live glass material with rounded edge refraction, diffusion,
  subtle colour separation, highlights and shadow before native foreground.
  Version 2 of the private material protocol adds bounded optical controls;
  version 1 diagnostics still work. The native preview includes a shell surface
  and live controls with Restore defaults and a reduced-motion-aware reveal.
- Let owned Settings and menu windows explicitly opt into the material through
  a receipt-verified GTK client library. Ordinary launches retain their theme;
  renderer removal restores the existing opaque treatment. Rebuild the optional
  component to use the new protocol/library; GTK 4.22+ supplies contrast and
  reduced-motion preferences. Increased contrast uses an opaque fallback.
  No preference migration, installer
  autoload, Wayle replacement or host activation. See the
  [optical validation](docs/validation/2026-10-05-native-glass-optics.md).

- Add a private, explicitly enabled native Hyprland material diagnostic for an
  owned GTK window and layer-shell surface. Its regional GPU pass samples the
  live composed scene before GTK foreground; the neutral horizontal offset
  proves the compositor/client boundary without implementing reproduction-specific
  appearance. Wayle and desktop preferences remain unchanged.
- Guard loading by exact Hyprland source, clean headers, compiler, dependency
  versions, ABI and renderer; keep opaque client fallback and receipt-owned
  disable/removal. Extract the reusable core into a separate private repository
  and retain a pinned source copy here. Add native compilation to strict checks.
  Development dependencies expand; runtime installation and autostart do not.
  Rebuild/revalidate after compositor or compiler upgrades; no preference migration.
  See [the native proof and limits](docs/validation/2026-10-05-native-material.md).

- Make Agent access revocation succeed when its service is absent and inactive.
  Show desktop setup guidance and prevent installation/enablement until the
  launcher and user unit are installed. Existing service failures remain visible;
  rerun the desktop installer after a source-only upgrade. No preference migration.
  See [the fresh-setup validation](docs/validation/2026-10-04-cua-first-install.md).

- Add native Agent access settings for a pinned MIT Cua Driver 0.33.3, with
  installation, live status, additive CLI/MCP connection instructions, logs,
  explicit enablement and revocation/removal. All managed clients share one
  private graphical-session service; existing clients terminate when revoked.
- Keep consent machine-local and separate from tracked preferences. Installation
  leaves access off; a local grant resumes at the next real Hyprland login.
  Reinstall Stow links and reopen Settings on upgrade; no schema migration.
- Verify native GTK/Qt accessibility and capture through the genuine Driver.
  Raw Hyprland input remains unavailable: the experimental plugin's exact
  compositor/compiler contract does not match the lab. No plugin is activated.
  See [agent setup](docs/AGENT_ACCESS.md) and
  [validation](docs/validation/2026-10-04-cua-driver.md).

- Enforce VM desktop command deadlines inside the guest before disconnecting
  SSH, stop ordinary child processes, and retain partial timeout output.
  No desktop preference, schema, package or VM profile change is required.
- Clear the clipboard picker's generated image previews after `cliphist wipe`
  succeeds. If preview cleanup fails, keep the picker open and report that
  history was cleared but cached previews remain. Unrelated cache files and
  directories are preserved; no preference migration is needed.
- Save captures and annotations under collision-safe timestamped names, including
  when multiple screenshot commands run at once. Failed or cancelled captures
  leave no visible empty screenshot. Existing screenshots, colliding directories
  and preferences are preserved; no migration or package change is needed.

- Run isolated checks directly from dirty Git worktrees. Checks and VM deployment
  share one verified source exporter; checks use a private index and retain the
  original revision/dirty state without host Git history or configuration.
- Add structured VM results with compact provenance and retained failure output,
  bounded UI settling and semantic scrolling for offscreen controls.
- Document the actual test/automation entry points and a standard Git fallback
  when an app cannot locate the checkout. No additional harness runtime is needed.
- Correct automatic appearance scheduling when sunrise or sunset falls on the
  different UTC date, and retain local timezone transition rules for solar events.
  Existing preferences and schema are unchanged; the fix applies on next scheduler run.

Validation and trace limits for these three fixes and the guest deadline follow-up
are recorded in [the three-agent experiment report](docs/validation/2026-10-04-three-fixes.md).

Upgrade effects: development checks now also require host Python 3.11+. Existing
human VM commands remain available; automation can opt into `agent.py --json`
and `ui --wait`. Desktop preferences and the VM hardware profile are unchanged.
See [the workflow validation report](docs/validation/2026-10-04-agent-workflow.md).

- Install from any checkout location through one stable user runtime source link.
  Startup commands, shortcuts, idle actions and backup units no longer require
  `~/dotfiles`. Existing shortcut default identities remain valid. Backup
  captures the physical source, not just a symlink.
- Add an ownership-aware checkout move with dry-run, link repair, local recovery
  receipts and rollback. Preserve preferences, themes and ignored local files.
- Let the reusable lab deploy and exercise Settings after guest source relocation.

Upgrade: register the existing checkout before reloading updated configs. Move
an installed checkout with `scripts/desktop_paths.py move`, then reload user
unit definitions and Hyprland and reopen source-based apps. Product naming and
existing state/app/service identifiers are unchanged.

- Add shared development commands, an isolated Arch check environment and a
  hosted CI workflow with no publishing or deployment steps.
- Checkpoint the accumulated desktop/lab source locally and verify the complete
  check path from a clean separate clone; no source was pushed.
- Require development dependencies and reject skipped regression tests in the
  strict check path. Check Python, shell and workflow correctness.
- Add a source map and a harness-independent development guide; distinguish
  product requirements from local machine investigations.
- Introduce settings schema 1. Reads migrate legacy preferences in memory;
  first save/initialization preserves the original bytes in a local backup.
  Newer unsupported schemas are refused before writing configuration.
- Show the desktop version in Settings and include it in VM source evidence.

Upgrade effects: existing tracked preferences retain their choices and unknown
fields. Schema 1 adds a missing direct idle-hibernate default of `0` (disabled).
No host packages, services or power policy are changed by these development tools.

Validation: the exact commands, outcomes and evidence for this work are recorded
in [the development foundation report](docs/validation/2026-10-04-foundation.md).

- Dock the custom bar on any screen edge from the Position control in Bar
  settings or by right-dragging its outline, which snaps as it approaches an
  edge and stays snapped through small pointer movements. Side bars stack workspace numbers
  above a sideways title and bottom controls. Schema 14 keeps existing bars at
  the top by default.

- Give Clipboard history previews more vertical room so tall characters and accents stay visible in the list.

- Zoom Task Manager with the sidebar controls, Ctrl + plus or minus, or Ctrl + mouse wheel. A narrower sidebar replaces its live telemetry card, leaving more room for process names and charts.

- Align Task Manager service and startup status badges, keep Performance units readable, and show committed virtual memory separately from Linux’s commit limit.

- Restore the saved wallpaper and reconcile desktop bars as displays come online at login. In Bar settings, choose which displays show a bar and set an edge for each one. Right-click dragging moves the bar on that display. Existing bar positions become the default for displays without a saved position.

- Show workspaces for the display each bar is on when several bars are visible. A single bar across multiple displays shows all active displays’ workspaces in separate groups, with its own display first, a thin divider between groups, and the focused workspace highlighted across displays.

- Heal a missing `kanso-custom` icon-theme link at GTK startup so Settings and picker icons never render as missing-image glyphs after a first boot that skipped the link; raise dimmed Settings row contrast, remove stale "dotfiles" wording from the sunrise/sunset location dialog, theme modal dialog buttons and entries with the active palette, make the Clipboard picker's "Clear all" action clearly legible when enabled, and show the live theme/mode state on the System page.
- Show a calm "No Bluetooth adapter is available" empty state in the bar Bluetooth panel instead of raw D-Bus errors (and keep feedback text from pushing the panel off-screen) when BlueZ has no bus owner; theme Sound popup volume sliders and section headers, refine Notification Center Do Not Disturb toggle contrast, give System Activity gauges and RAM axis labels clean spacing, and make Task Manager follow live light/dark theme switches while open.
- Add repeatable VM visual scenarios for the app launcher/power menu overlays, notification toasts with shell OSD feedback, and live light-to-dark theme switching, cover all 17 Settings pages in `check pages`, and include `wf-recorder` in VM guest provisioning/refresh.
- Polish Settings → Power profile selection: the On battery / Plugged in rows are now indented under "Automatic AC / battery profile" (and a hint replaces them while it is off); Settings search now also reveals a matching row on the current page even when the page title/aliases miss, the Power page answers to "awake"/"lid", and the search clear (×) button gets the shared transparent round styling instead of the generic dark button chrome; single- and multi-profile selectors and the bar popup use a bold drawn selected tick instead of the thin themed glyph; Ultra Power Saver is no longer offered as a choice in the bar popup (it stays visible there while active, and Settings keeps the disclaimer-gated enable path); move "Keep awake with the lid closed" from Shell → Indicators to Power → Sleep & hibernation (laptops only, still off by default, same `shell.keep_awake_lid` preference).
- Refresh 26 AI-generated wallpapers and matching theme defaults from their original masters at 3840 × 2160. Track native, AI-upscaled and resize-only stills in the gallery inventory.


## [0.1.0-dev.1] - 2026-10-03

Internal version baseline for the existing working desktop, not a published
release or Git tag. Earlier commits were unversioned.

- Native Settings with direct network, Bluetooth, sound, display, appearance,
  input, power, notification and application controls.
- Editable shortcuts, tracked preferences, shared restore defaults and timed
  display confirmation with independent recovery.
- Shared appearance for login and system transitions; configurable loading
  styles and display name.
- Hardware-aware charging controls and absent-hardware states.
- Reusable Arch/KVM desktop lab with source provenance, semantic GTK selectors,
  real input, captures, per-operation evidence, ownership and recovery.

Known limits: hardware coverage is incomplete, dependencies use live Arch/AUR
repositories, and reliable graphical hibernation resume in the VM is unverified.
The prior lab pass recorded 118 regression tests and 13 groups of native desktop
checks; this is evidence for those scenarios, not universal hardware support.
