# Source map and architecture

**Kanso OS** — an Arch/Hyprland desktop assembled from Stow packages, desktop
services, native GTK controls, and opt-in managed system assets. Existing GTK
applications remain installed; Settings owns direct controls for ordinary
desktop tasks. Services, binaries, runtime paths, and D-Bus/application IDs
use the `kanso-*` and `org.kanso_os.*` namespaces.

## Entry points

| Work | Start here | Verify |
| --- | --- | --- |
| Development workflow | `Makefile`, `docs/DEVELOPMENT.md`, `scripts/desktop_branch.py`, `scripts/run_tests.py`, `scripts/check_install.sh`, `scripts/ci/check.sh` | `make check`; `tests/test_development.py`, `tests/test_desktop_branch.py` |
| Native visual scenarios | `scripts/vm/visual.py`, `scripts/vm/visual_guest.py`, `scripts/vm/agent.py`, `scripts/vm/scenarios/` | `tests/test_vm_visual.py`; guest capture + recorder-free observation; [lab guide](../scripts/vm/README.md#repeatable-visual-scenarios) |
| Settings UI & display guard | `scripts/settings_app.py`, `scripts/settings_display_guard.py`, `scripts/settings_displays.py`, `scripts/gtk_menu.py` | `tests/test_settings_polish.py`, `tests/test_settings_backend.py`; lab widget state + fresh screenshots |
| First-run welcome | `scripts/kanso_welcome.py` (`org.kanso_os.Welcome`), `scripts/welcome_backend.py`, `configs/kanso/.local/bin/kanso-welcome`, `configs/kanso/.config/systemd/user/kanso-welcome.service` | `tests/test_kanso_welcome.py` |
| System / service control | `scripts/settings_backend.py` (`Backend`) | adapter tests plus actual guest service result |
| Agent access / Cua | `scripts/settings_agent_access.py`, `scripts/cua_access.py`, `scripts/cua_install.py`, `packages/cua-driver.json`, `configs/kanso/.config/systemd/user/kanso-cua-driver.service` | `tests/test_cua_access.py`; [lifecycle contract](AGENT_ACCESS.md) |
| Opt-in native glass material | `native/material/` (reusable core), `scripts/native_material.py`, `scripts/native_material_client.py` | `make material-check`, `tests/test_native_material.py`; protocol/optics/shell checks in VM; [contract](../native/material/README.md), [glass spec](GLASS.md) |
| Preferences / defaults / idle | `settings/defaults.json`, `scripts/settings_backend.py` (`Preferences`), `scripts/settings_schema.py` | `tests/test_settings_migrations.py`, backend tests; live guest behavior |
| Editable shortcuts | `scripts/settings_shortcuts.py`, `scripts/shortcuts.py`, `settings/shortcuts-defaults.json` | `tests/test_shortcuts.py` and real guest keyboard input |
| Native screenshots & Live Text | `native/shell/src/ui/screenshot.rs`, `native/shell/src/ui/screenshot_editor.rs`, `native/shell/src/platform/screencopy.rs`, `native/shell/src/platform/live_text.rs`, `native/shell/src/state/screenshot.rs`, `native/shell/src/state/screenshot_ocr.rs`, `packages/tessdata-fast.json`, `scripts/screenshot.sh` (shim), GApplication actions `screenshot*` on `org.kanso_os.Shell` | `make shell-check`, `tests/test_screenshot.py`; frozen-frame capture, annotator exports, and Live Text selection/copy in VM (see validation) |
| Speech to text | `scripts/speech_to_text.py`, `scripts/speech_service.py`, `scripts/speech_to_text.sh`, `scripts/settings_speech.py`, `configs/kanso/.config/systemd/user/kanso-speech.service` | `tests/test_speech_to_text.py` |
| Personal companion (OpenClaw) | `scripts/openclaw_install.py`, `scripts/openclaw_runtime.py`, `scripts/kanso_desktop_mcp.py`, `scripts/companion.py`, `scripts/companion_voice*.py`, `scripts/companion_kokoro*.py`, `scripts/settings_companion.py`, `packages/openclaw.json`, `packages/kokoro.json`, `packages/phonon.json`, `native/shell/src/state/openclaw.rs`, `native/shell/src/ui/companion.rs`, `configs/kanso/.config/systemd/user/kanso-openclaw-gateway.service` | `tests/test_openclaw_companion.py`, `tests/test_desktop_vision.py`, `make shell-check`; [contract](COMPANION.md) |
| Core & local plugins | `scripts/core_plugins.py`, `scripts/desktop_plugins.py`, `scripts/settings_plugins.py` | Core plugin toggles + integrity/trust/lifecycle tests; [API](PLUGINS.md) |
| Portable agent skills | `agent-skills/`, `scripts/agent_skills.py` | `python3 scripts/agent_skills.py validate`; [profiles](AGENT_SKILLS.md) |
| Flex / wallpapers / scheduler | `scripts/theme_engine.py`, `scripts/desktop_wallpaper.py`, `scripts/live_wallpaper.py`, `scripts/wallpaper_picker.py`, `scripts/appearance_scheduler.py` | `tests/test_appearance_scheduler.py`, palette/render tests, guest video/fallback; [guide](THEMES.md) |
| Theme & renderers | `themes/<name>/palette*.toml`, `scripts/switch_theme.sh`, `scripts/render_*.py` (`render_y2k_icons.py`, etc.) | `tests/test_y2k_theme.py`; render both modes, dry-run, inspect affected apps |
| Hyprland config & motion | `configs/hypr/.config/hypr/hyprland.lua`, `scripts/hyprland_lua_config.py`, `scripts/hyprland_theme_migration.py` | `tests/test_hyprland_theme_migration.py`; Lua validation, active window springs, reduced motion |
| Login | `system/greeter/login.py`, `system/greeter/auth.py`, `system/greeter/launch.py`, `scripts/render_greeter_assets.py`, `scripts/system/greeter_setup.py` | `tests/test_login_auth.py`, `tests/test_greeter_setup.py` |
| Power / sleep / thermal / tuning | `system/tuned/`, `scripts/power_policy.py`, `scripts/power_daemon.py`, `scripts/thermal_guard.py`, `scripts/thermal_watch.sh`, `scripts/settings_power.py`, `scripts/power_bench.py`, `scripts/desktop_appearance.py`, `scripts/power_transition.sh`, `scripts/sleep_laptop.sh`, `scripts/hibernate_debug.py`, `scripts/system/sleep_setup.sh`, `scripts/system/power_tuning_setup.sh`, `scripts/system/boot_config.py`, `scripts/system/transition_setup.sh`, `scripts/system/memory_migration.sh`, `configs/kanso/.config/systemd/user/kanso-power.service` | `tests/test_power_overhaul.py`, `tests/test_charge_controller.py`, `tests/test_transition_setup_native.py`, `tests/test_power_transition.py`, `tests/test_startup_options.py`, `tests/test_hibernate_debug.py` |
| Unified `kanso` CLI & Store | `scripts/kanso_cli.py`, `configs/kanso/.local/bin/kanso`, `scripts/kanso_store*.py`, `catalog/kanso-catalog.json` | `tests/test_kanso_cli.py`, `tests/test_kanso_store.py`, `kanso_catalog.py --validate` |
| Packaging, catalog & paths | `packaging/kanso/*/PKGBUILD`, `scripts/packaging/build_repo.py`, `catalog/kanso-catalog.json`, `scripts/kanso_catalog.py`, `scripts/kanso_paths.py`, `scripts/desktop_paths.py`, `packages/{pacman,aur,stow}.txt`, `scripts/kanso_shell_bin.py` | `tests/test_packaging_catalog.py`, `tests/test_desktop_paths.py`, `build_repo.py --validate`, `kanso_catalog.py --validate` |
| ISO installer & live boot | `iso/airootfs/usr/share/kanso-iso/kanso_installer/` (`disks`, `state`, `engine`, `tui`, `limine`, `cidata`, `firmware`), `iso/airootfs/usr/local/bin/{kanso-installer,kanso-try-live,kanso-hardware-detect,kanso-limine-snapshots}`, `iso/builder/{build-iso,build-offline-mirror,build-root-image}.sh`, `iso/packages.x86_64`, `iso/syslinux/` (BIOS live boot) | `tests/test_kanso_iso.py`; offline-mirror package alignment is cross-checked against `kanso-hardware-detect` output for Intel/AMD/NVIDIA/hybrid/VM/unknown profiles; firmware/layout matrix in [INSTALLER.md](INSTALLER.md) |
| Plymouth boot splash | `system/plymouth/kanso/`, `scripts/render_plymouth_assets.py`, `scripts/system/plymouth_setup.py` | `tests/test_kanso_plymouth.py` |
| Window switcher | `native/shell/src/{state/switcher,ui/switcher,platform/switcher_wayland}.rs`, `configs/hypr/.config/hypr/hyprshell.toml`, `kanso-switcher.service` | `make shell-check` |
| Custom shell / session | `native/shell/` (`kanso-shell`), `native/shell/src/state/task_manager.rs`, `native/shell/src/ui/task_manager.rs`, `scripts/kanso_shell_bin.py`, `scripts/shell_session.py`, `scripts/glass_shell_session.py`, `scripts/desktop_session.py`, `scripts/shell_feedback.sh`, shared helpers (`shell_preferences.py`, `shell_status.py`, `shell_media.py`, `shell_motion.py`, `shell_placement.py`, `shell_inlay.py`, `shell_material.py`, `shell_typography.py`, `shell_icons.py`, `sea_glass.py`, `y2k_style.py`, `night_light.py`, `keep_awake.py`), `scripts/settings_shell.py`, `configs/kanso/.config/systemd/user/kanso-*.service` | `make shell-check`, `tests/test_rust_shell.py`, `tests/test_glass_shell.py`, `tests/test_shell_*.py`, `tests/test_sea_glass.py`, `tests/test_task_manager.py`; [motion contract](MOTION.md) |
| Pickers & agent harnesses | `scripts/clipboard_picker.py`, `scripts/clipboard_store.py`, `scripts/agent_harnesses.py`, `scripts/gtk_menu.py`, `scripts/settings_agent_access.py` | `tests/test_clipboard_picker.py`, `tests/test_agent_launcher.py`; memory-only clipboard store, launcher discovery + independent app lifetime |
| Application lifetime | `scripts/desktop_launch.py` | `tests/test_desktop_launch.py`; independent user cgroups before exec/fork across utility restarts |
| Surface effects & battery saver | `scripts/surface_effects.py`, `scripts/sea_glass.py`, `native/shell/src/config/css.rs`, `scripts/battery_saver.py`, `scripts/battery_mode_controller.sh` | `make shell-check`; shared shell/kitty opacity and low-battery profile restoration |
| Ambient idle scene | `scripts/idle_scene.py`, `scripts/scene_visuals.py` | native timer, input dismissal, and independent lock checks |
| Package updates | `scripts/system_updates.py`, `scripts/system_update.sh`, `scripts/settings_updates.py` | isolated database check; interactive update argv/error handling |
| Panel / hardware capabilities | `native/shell/` (`kanso-shell`) | `make shell-check`; empty-device guest and physical device checks |
| Source export / provenance | `scripts/source_snapshot.py`, `scripts/project_metadata.py` | `tests/test_source_snapshot.py`, `tests/test_development.py`; worktree checks and VM deploy |
| Shared VM lab & UI automation | `scripts/vm/agent.py`, `scripts/vm/lab.py`, `scripts/vm/smoke.py`, `scripts/vm/sessions.py`, `scripts/vm/deployment.py`, `scripts/vm/settings_driver.py`, `scripts/vm/ui_selectors.py`, `scripts/vm/README.md` | `tests/test_vm_workflow.py`, `tests/test_vm_sessions.py`; structured lab results + fresh screenshots |
| Version / release practice | `VERSION`, `CHANGELOG.md`, `scripts/project_metadata.py`, `docs/RELEASES.md` | `make release-check`, migration tests, upgrade rehearsal |
| Backup | `scripts/settings_backup.py`, `scripts/backup_snapshots.py`, `scripts/backup_atomic.py`, `scripts/backup_indicator.py`, `scripts/backup_service.py` | `tests/test_backup_service.py`, `tests/test_backup_snapshots.py`, [recovery guide](BACKUP_SECURITY.md) |

Add new helpers beside their existing area; follow real feature boundaries and
do not create a second `Backend`, Settings controller, or VM controller.

## Development execution

- `Makefile` is the shared command entry point; `scripts/run_tests.py` runs
  selected Python tests and rejects skipped tests; `scripts/check_install.sh`
  runs the full headless gate; `scripts/ci/check.sh` provides the isolated Arch
  container.
- `scripts/source_snapshot.py` owns active-source inventory, hashing, and export
  for both container checks (via an independent temporary Git index) and VM
  deployment (via `scripts/vm/deploy_guest.py`). Neither mounts host `.git` or
  requires committing dirty work.
- `scripts/vm/agent.py` owns VM operations, session locking, and structured
  evidence. `ready --deploy` (`make lab-ready`) diffs guest source against the
  checkout, transfers only changed files, activates ordinary changes, and leaves
  pending state if activation fails. Automations must use `--json` and `ui --wait`
  rather than polling or scraping progress logs.
- Test filenames do not always mirror module names; confirm with `rg --files tests`.

## Architectural invariants and boundaries

### Native glass material and compositor core
- `native/material/` is a pinned source copy (`native/material/UPSTREAM.json`) of
  the reusable Hyprland/GTK core. Core changes belong upstream with deliberate
  pins here; the wrapper adds no autostart or tracked preference, while
  desktop-specific shell/Settings code stays in `scripts/`.
- Compositor glass frames replace gradient borders on ordinary windows;
  `damage.hpp` completes affected backdrop sampling rectangles before GPU copies
  with no idle loop. GTK owns foreground content, accessibility, and input,
  falling back to opaque themes when capability is absent or `KANSO_NATIVE_GLASS=0`.
- Settings attaches via receipt-verified `scripts/native_material_client.py`
  and read-only status inspection; menus use per-launch opt-in. The glass shell
  explicitly requests transparent preparation (`prepare=True`, bounded fallback
  deadline), backdrop-aware ink hints (`adaptive_ink=True`), and whole-layer
  native motion (`motion=True`, `layer-motion.hpp` bounded weak leases).
- Cooperative disable drains clients before unloading; `scripts/glass_shell_session.py`
  runs a reversible preview of `kanso-shell`. Settings routes notification controls to
  `org.kanso_os.Shell` over session D-Bus.
- See [native material](../native/material/README.md) and [glass architecture](GLASS.md).

### Custom shell, motion, surface effects, and feedback
- `scripts/shell_motion.py` owns GTK transition durations, live reduced-motion
  binding, and unit-aware springs (workspaces, center width, companion orb,
  popup morph), stopping frame callbacks on settle/unmap. GTK owns content
  crossfades while Hyprland Lua owns window/workspace springs and
  `layer-motion.hpp` owns opt-in whole-layer geometry; never animate the same
  property in both GTK and Hyprland. See [motion contract](MOTION.md).
- `scripts/surface_effects.py` keeps bar opacity, shell/kitty opacity, and
  compositor blur strength independent; `scripts/shell_style.py` scopes them
  so bar and panel backgrounds do not override each other.
- `scripts/shell_inlay.py` renders Y2K V2 wallpaper-tinted foreground via native
  GTK snapshots (still-wallpaper tint + single per-root pointer highlight, no
  frame loop or live window sampling); other themes, Minimal, and reduced-motion
  setups use ordinary foreground.
- Bar hardware popups (`scripts/shell_controls.py`, shared `scripts/bluetooth_pairing.py`)
  run `Backend` work off GTK's main loop and recall to the active/pointer monitor.
  `scripts/shell_status.py` prioritizes playing MPRIS media over window titles
  while keeping the bar's edge reservation independent of center visibility.
- Media keys route via `scripts/shell_feedback.sh` and GApplication IPC to
  `GlassShell`'s serial worker (`scripts/shell_feedback.py`), coalescing adjacent
  equal volume steps while preserving reversals, mute toggles, and volume caps,
  with standalone fallback when the shell is absent.
- `scripts/keep_awake.py` (`kanso-keep-awake.service`) holds only requested
  idle/lid inhibitors and is excluded from automatic target startup.
- See [companion](COMPANION.md) and [themes](THEMES.md).

### Settings, preferences, and state ownership
- GTK controls call `Backend` (`scripts/settings_backend.py`); adapters validate
  inputs, invoke commands with literal `argv` arrays (no shell interpolation),
  keep blocking work off GTK's main loop, and surface service errors and absent
  hardware clearly.
- `Preferences` reads/writes tracked `settings/preferences.json`; `settings/defaults.json`
  defines restore behavior. `scripts/settings_schema.py` runs ordered pure
  migrations, refuses to overwrite newer schemas on read, and requires regression
  tests importing `CURRENT_SCHEMA` plus an upgrade note on changes.
- Hyprland Lua, hypridle, and bindings render from preferences, while some
  theme/notification tools edit tracked files directly; JSON does not own all
  desktop state.

| Kind | Location / ownership |
| --- | --- |
| Shared source and defaults | repository; review in Git |
| Editable desktop preferences and bindings | tracked repository files; preserve during upgrades |
| Generated user theme assets | `~/.local/state/kanso/`; rebuild with existing renderer/theme switcher |
| Credentials, network profiles, location | local service/private state; never export into source |
| Agent grant / Driver files | machine-local state and per-user checksum receipt; never tracked preferences |
| Managed root assets / receipts | installed by `scripts/system/` helpers; refresh/rollback via ownership checks |
| VM state, screenshots, and journals | external lab directory; identify exact source via run manifests |
| Historical configurations | `backups/`; not active desktop implementation |
| Local incident history | `RECOVERY.md`, ignored `.local-state/`; not a product specification |

### Privilege, launch lifetime, and configuration boundaries
- `scripts/system/` is the root privilege boundary (authenticated helper path).
  Source deployment does not publish system assets; boot, login, sleep, and
  root-helper tests run inside the VM, never on the host.
- `scripts/desktop_launch.py` places launched apps, terminals, bar actions,
  agent harnesses, and update terminals in independent user cgroups before
  `exec`/`fork` so launcher/bar restarts never kill running apps.
- Hardware controls follow detected capabilities; display changes require
  independent confirmation/rollback (`scripts/settings_display_guard.py`). When
  Kanshi owns output-management overrides, Settings renders
  `kanshi/.config/kanshi/kanso-settings.conf` and reloads that same manager; Super
  F12 clears the manual profile and resumes automatic docking. Otherwise controls
  apply Lua monitor rules directly. Shortcut edits require conflict detection and
  saved/live consistency.
- Hyprland uses native Lua (`hypr/.config/hypr/hyprland.lua`); keep config,
  theme renderers, shortcut editor, and runtime dispatchers aligned. Theme
  palettes drive GTK menus, login, and system transitions across light and dark
  modes ([themes](THEMES.md)).
- Installation links the checkout at `~/.local/share/kanso/source`;
  scripts resolve their physical root. Relocate only with `scripts/desktop_paths.py move`
  (never plain `mv` while installed) and keep existing state/service IDs stable.
- See [agent access](AGENT_ACCESS.md), [local plugins](PLUGINS.md), and
  [agent skills](AGENT_SKILLS.md).

## Support evidence and VM ownership

- Automated static/fixture target: Arch Linux x86_64, Python 3.11+, declared
  dev dependencies. Native acceptance runs in an Arch KVM guest with a persisted
  virtual hardware profile (the maintainer's laptop is one physical sample, not a
  multi-vendor hardware promise).
- The shared VM has two lifetimes: a checkout-owned testing session (sleeping
  local OS-lock guardian) and serialized individual operations. Switching
  checkouts requires baseline restoration (`--reset`) plus full `--deploy`
  before incremental `make lab-ready` updates.
- See [lab guide](../scripts/vm/README.md), [release practice](RELEASES.md), and
  [roadmap](ROADMAP.md).
