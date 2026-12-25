# Changelog

Notable user-visible changes and upgrade effects for **Kanso OS**.

## [Unreleased]

## [0.1.3] - 2026-12-25

- Move Settings Updates into System → Software (opening Kanso Store Updates), swap the Rename button before the desktop name without ellipsis, and bump release version to 0.1.3.

- Change the default bar order: the battery/power readout now sits at the far left of the right pill (just left of the CPU temperature) and the System Tray sits between notifications and the clock. Existing custom Bar Actions layouts are untouched.
- Fix inconsistent Dot Spectrum shell bar icon colors by giving every status glyph its own softened Hyprland-border hue (iris, sky, mint, butter, coral) instead of mixing white and blue, keep battery glyphs white, and remove the stray speck from the moon icon.
### Added
- Replace the legacy Python TUI/GUI installer with a native Rust workspace (`native/installer/`) sharing a single `kanso-installer-core` engine across the GTK4 GUI (`kanso-installer-gui`) and Ratatui TUI (`kanso-installer`), with industry-standard disk safety hardening, calm two-step install confirmation, and full UEFI/BIOS/Dual-Boot/LUKS2 VM verification.

- Gently prompt users to restart an updated desktop app in Kanso Store when it is still running: detect live processes via exact `/proc/<pid>/exe` matching (including unlinked `.<dir>.backup-*` inodes after atomic swaps), show a non-blocking `Later` / `Restart` banner noting to save unsaved work first, and send only graceful `SIGTERM` (relaunching via `gtk-launch` only once the app exits cleanly, never `SIGKILL`).
- Add a native `org.kde.StatusNotifierWatcher` System Tray (`tray` bar module) in `kanso-shell` with `com.canonical.dbusmenu` right-click popover menus, crisp ARGB pixmap and icon-theme rendering aligned with other bar icons, live `NameOwnerChanged` cleanup, and zero chrome. Placed by default at the left edge of the right bar pill (just left of `cpu`), automatically hidden when no active tray icons exist, and freely movable in Settings → Bar Actions.

- Show live download size progress (`MB / MB`) in Kanso Store App Updates, Models, and background resident notifications, compute total download size (via rootless `pacman -Si`) and add opt-in `--stream` progress output in `kanso_pkg_helper.py` for Official Kanso & Arch updates (single combined progress bar), and give each Community AUR package its own progress bar, status readout, `Update` button, and cancel `×` control.

- Prevent download/update disk bloat in Kanso Store and OpenClaw: automatically prune superseded OpenClaw version directories and receipt entries after a successful update, sweep orphaned crash/SIGKILL artifacts (`.install-*` under non-blocking `install.lock`, stale `.kanso-dl-*.part`, `blobs/*.incomplete`, and upstream `.staging-*`/`.backup-*` dirs older than 1 hour) on Store startup and OpenClaw install lock acquisition, remove Whisper `*.incomplete` files on non-cancel failures, and make `npm`-based CLI harness installs cancellable while removing half-installed fresh runtime directories on failure or cancellation.

- Add Android Play Store–style progress bar (`value` 0–100) and ongoing `resident` notification support to Kanso Shell's `org.freedesktop.Notifications` daemon (flat themed 4px bar, tabular `%`, hidden dismiss `×` button for active resident items, in-place `replaces_id` updates without flickering, and `Clear All` protection), and hand off active Kanso Store downloads to the background with a resident cancellable progress notification when the Store window is closed.

- Fix Kanso Store concurrent app updates, OpenClaw cancellation/progress, stuck spinners, and Updates tab alignment: add `cancel_event` and streaming byte progress to `openclaw_install.py` and `kanso_store_backend.py` (reusing the verified tarball instead of downloading twice), replace `Gtk.Spinner` with a smooth Cairo tick-callback `_StoreSpinner`, add aligned per-row progress bars, tabular percentages, and cancel `×` buttons in the Updates tab (preserved across concurrent re-renders with instant cancelling feedback and duplicate-start guards), and refine Store typography, radii, disabled CTA styling, centered max width, and header alignment.
- Fix Antigravity 2.43+ updates failing in Kanso Store after Google renamed the bundled executable inside `Antigravity-x64/` from `antigravity` to `antigravity-app`, updating installer detection, `Exec=` in `antigravity.desktop`, and `detect_paths` while remaining compatible with older archives.

- Ship the unmodified, commit-pinned official LazyVim starter as the default Neovim config (downloaded and checksummed at package build time) instead of a personal one, keeping only the Kanso colorscheme integration (all desktop themes, including Catppuccin, now use the same generated Neovim colorscheme) and the no-C-compiler treesitter fallback. Removes the right-side explorer, C/C++ format-on-save, clangd extra, zenbones/golden/upstream Catppuccin plugin, and state-dir seeding. Existing `~/.config/nvim` files are untouched; dev checkouts using `stow nvim` now get only the overlay and need the starter underneath.
- Fix Mochi's washed-out grey eye sparkle on light eyes by using clean solid black, and render Mochi in monochrome on Cloud themes (`cloud`, `cloud_ink`): white body with black face in light mode, black body with white face in dark mode.
- Change the default theme for Try Kanso Live boots, fresh installs, `/etc/skel`, and the login greeter from Sea Glass (`sea_glass`) to Y2K Air (`y2k_air`, dark mode) while preserving existing user `preferences.json` choices.
- Hide and gracefully disable Night Light (`hyprsunset`) inside virtual machines via `ConditionVirtualization=!vm` on `kanso-night-light.service` and `systemd-detect-virt --vm --quiet` guards in `scripts/night_light.py`, `scripts/settings_shell.py`, and `kanso-shell`, leaving bare-metal behavior unchanged.
- Hide the `Install Kanso OS` desktop entry and record `/etc/kanso/try-live-ephemeral` when booted into `kanso-try` ephemeral VM mode (`CIDATA` `kanso-try-live` marker / `--ephemeral`), while keeping it visible on normal USB live boots.
- Fix missing or inaccurate AI harness icons in Kanso Store by bundling official `64×64` SVG overrides for `openclaw`, `claude`, `openai`, and `opencode` under `assets/icons/store/`, searching user-local `hicolor` icon directories as a fallback, and adding a subtle trademark notice footer in the Apps view (curated desktop apps continue using WhiteSur).

## [0.1.2] - 2026-12-21

- Skip full SHA-256 media verification by default on Try Kanso Live boots (`kanso-try-live`), while keeping installer verification enabled and adding an opt-in `--verify` flag / `Verify media & Try Live` boot entry (`kanso.verify_live=1`).
- Declutter the App Launcher by stopping unconditional packaging of `ai.openclaw.Desktop.desktop` (still registered dynamically when OpenClaw is enabled), hiding OS-managed utility applets (`blueman-manager`, `nm-connection-editor`, `pavucontrol` / `org.pulseaudio.pavucontrol`, `tuned-gui`) unless overridden by the user, and shipping cohesive `org.kanso_os.Backup` and `org.kanso_os.TaskManager` icons in `kanso-settings`.
- Disable idle and manual `hyprlock` screen locking in the passwordless Live ISO session (`kanso-try-live`, `power_policy.render_hypridle_config`, `power_daemon.py`, `settings_backend.py`, `render_hyprlock.py`, and the power menu in `gtk_menu.py`) without affecting installed systems.
- Improve Night Light reliability by increasing `hyprsunset` startup wait to 3.5s and surfacing a clear error/tooltip (persisted across status refreshes until Night Light succeeds) when `hyprsunset` cannot start or is unsupported on the active display.
- Include `spice-vdagent` in default desktop packages (`packages/pacman.txt`, `kanso-meta`) and start the session agent in Hyprland when `/run/spice-vdagentd/spice-vdagent-sock` is present (udev-activated via `com.redhat.spice.0`, zero overhead on bare metal).
- Auto-launch Try Kanso Live from `.automated_script.sh` when a `CIDATA` volume carries a `kanso-try-live` marker or `{"mode": "try_live"}` config (applying any valid optional keyboard layout) without showing the TUI menu.

## [0.1.1] - 2026-12-18

- Declutter the Kanso App Launcher by removing synthetic terminal CLI agent entries (`* · agent`) and filtering noisy transitive Arch/Qt/OpenJDK/CLI utilities (`qv4l2`, `qvidcap`, `qt6ct`, `kvantummanager`, `lstopo`, `avahi`/`bssh`/`bvnc`, `htop`, `vim`, `r`, OpenJDK console/shell tools) unless explicitly overridden by the user.
- Ship `firefox` as a removable default browser (and PDF viewer) in the ISO/installed image, wire `Super+B` (`scripts/open_browser.sh`) to follow the active default browser setting, add default `mimeapps.list` associations (`firefox`, `dolphin`, `loupe`, `showtime`, `ark`, `neovim`) with an upgrade migration, remove redundant `helix` from default packages, and retry `pacstrap` on transient Arch mirror stalls during ISO builds.
- Ship original MIT-licensed monochrome `kanso-cursor` Hyprcursor theme (34 shapes, animated calm-glide `wait`/`progress`) in `kanso-themes` and set it as the default `HYPRCURSOR_THEME` (replacing the unshipped AUR `rose-pine-hyprcursor` reference).
- Fix login greeter staying stuck on Sea Glass by syncing rendered greeter assets in the background on theme and light/dark mode switches via a narrow `greeter_appearance_sync.sh` helper and `org.kanso_os.settings.greeter-appearance` Polkit action for active local `wheel` sessions.
- Fix Neovim showing a missing C compiler error on first launch by disabling `nvim-treesitter` `ensure_installed` auto-compilation and build hooks when no `CC`/`cc` compiler is installed.
- Fix theme switching leaving Settings or the desktop shell stuck after repeated switches: keep `apply_style()` sticky across concurrent `gtk-apps-theme.json` and `preferences.json` directory-monitor events in Settings, apply theme and bar-material changes live via `org.kanso_os.Shell refresh-theme` before falling back to service restart, close inherited pipes/lock fds in `switch_theme.sh`, serialize `PY_VIDEO` preference saves, and add a timeout/error guard in the theme picker worker.
- Offer opt-in cleanup for retired default packages (starting with `helix`) when pacman confirms they are unused dependencies: `kanso update` prompts interactively (`[y/N]`, Enter keeps and remembers the choice) and Kanso Store shows an inline `Keep` / `Remove` banner in the Updates tab.

## [0.1.0-beta.2] - 2026-12-17

- Fix clipboard secret filter missing armored PGP private keys (`-----BEGIN PGP PRIVATE KEY BLOCK-----`), PuTTY `.ppk` private keys, hyphenated PEM headers, and multi-line `age-keygen` output, and scrub newly detected secrets when reloading persisted clipboard history.
- Add transactional Kanso OS update engine (`scripts/kanso_update.py`, `scripts/kanso_migrations.py`, enhanced `kanso_pkg_helper.py`, `system_update.sh`, `kanso update` flags) with pre-flight disk/boot/battery/pacman-lock/signature checks, atomic update journaling, Limine-synced Btrfs pre-update snapshots, WKD keyring-timer pausing, keyring-first phased upgrades, `systemd-run --scope` isolation, automatic `/boot` initramfs verification/repair, and idempotent post-update migrations.
- Move 4K wallpapers and live loops out of Git into `zennbuilds/kanso-wallpapers` (`packages/wallpapers.json`, `scripts/fetch_wallpapers.py`, `make wallpapers`), unify battery helper paths under `/usr/lib/kanso/libexec/` and `/var/lib/kanso/`, and deduplicate shared theme fonts via symlinks.
- Fix missing themes and symbolic icons in the live ISO and fresh installs: resolve packaged themes from `/usr/share/kanso/themes` in `theme_picker.sh` and `switch_theme.sh`, include `adwaita-icon-theme` and `adwaita-icon-theme-legacy` in `kanso-meta`, seed `Adwaita` in GTK3/GTK4 `settings.ini`, and fall back to `Adwaita` in `gtk_menu.py` when standard symbolic icons are unavailable.
- Expand the unified `kanso` CLI with `status`, `doctor`, `version`, `theme`, and `settings` subcommands (`--json` supported).
- Reorganize the public repository layout (`configs/`, `system/`, `packages/kanso-catalog.json`, `packaging/iso/`, `.agents/skills/`), rename `catpuccin_mocha` → `catppuccin_mocha`, remove Rofi, legacy `liquid_glass`, dead/personal scripts, and hand-drawn Store fallback SVGs in favor of official/system icons.

## [0.1.0-beta.1] - 2026-12-13

- Initial public beta of **Kanso OS** (Arch Linux + Hyprland desktop):
  - Native Rust + GTK4 shell (`kanso-shell`), integrated Settings (`kanso-settings`), Kanso Store (`kanso-store`), Welcome onboarding, and unified theme compiler.
  - Signed `[kanso]` Arch package suite (`packaging/kanso/`) and live/installable x86_64 ISO with UEFI and legacy BIOS support.
