# Versioning and release practice

The [public repository](https://github.com/zennbuilds/kanso-os) is the single source of truth
for Kanso OS source code, Issues, pull requests, and signed `[kanso]` update metadata.
Publishing signed packages, release tags, or an ISO remains an explicit maintainer decision.

## Signed updates for installed systems

Kanso Store uses `checkupdates` (with `fakeroot`) and an authenticated
`pacman -Syu` transaction. The new installer populates Arch and Kanso keys
locally. A key distributed by the update server alone cannot bootstrap trust.
Use an independently verified installation image.

- The public key and owner trust record live in `iso/builder/kanso.asc`
  and `iso/builder/kanso-trusted`. The current fingerprint is
  `A4B54970B24D68A2B7895CD03280DE06A0D8983D`. The key expires 2028-12-12.
  Plan a signed keyring transition well before expiration.
- The signing key lives outside the checkout. Back up the passphrase-protected
  private key and revocation certificate to secure offline storage. Keep
  the passphrase separate. Never include a secret key, signing home or
  revocation certificate in packages, public exports or build contexts.
- Bump the relevant Arch package version or release number. Build in a
  **new empty output directory** with the appropriate builder image, the
  dedicated `GNUPGHOME` and `--gpg-key` set to the full fingerprint.
  Select only reviewed packages. Exclude private material, debug packages
  and uncleared assets. Verify signatures on the exact packages and
  databases that will be served. Test from an earlier installed version.
- After authorization, stage package archives and their detached signatures
  as GitHub release assets. [GitHub's latest release endpoint](https://docs.github.com/en/rest/releases/releases#get-the-latest-release)
  excludes drafts and prereleases. Verify every filename resolves through
  `releases/latest/download`, including unchanged packages in the database.
  Keep previous versions available through the transition.
- Commit the matching regular files `kanso.db`, `kanso.db.sig`,
  `kanso.files` and `kanso.files.sig` together under `x86_64/` on the
  public repository's main branch. Check anonymous access and signature
  verification after caches refresh. The [pacman configuration](../iso/pacman.conf)
  uses [CacheServer](https://man.archlinux.org/man/pacman.conf.5.en) for
  package downloads and the raw repository for databases. An empty signed
  index allows Arch checks before the first Kanso update.
- Use an explicit export list for public files. Omit development history,
  agent instructions, internal reports, lab tools, personal preferences,
  unreviewed assets and signing material. Separately provide all required
  notices, license texts and rebuildable sources for distributed binaries.
  See [licensing](../LICENSING.md).

## Version identity and release check

- `VERSION` is the single desktop version source (`MAJOR.MINOR.PATCH` with optional `-dev.N`, `-alpha.N`, `-beta.N`, or `-rc.N` suffix). `make version` reports `VERSION`, Git revision, and dirty state (source archives may omit Git metadata).
- Record notable behavior changes, fixes, upgrade effects, and known limits under `CHANGELOG.md` → `## [Unreleased]` in the same task. At an internal milestone, move those notes into a dated `## [X.Y.Z-...] - YYYY-MM-DD` entry and update `VERSION` together. Never tag a dirty checkout or auto-publish.
- `make release-check` (`scripts/project_metadata.py --check`) validates `VERSION` syntax, `CHANGELOG.md` headings (`Unreleased`, no duplicates, dated entry matching `VERSION`), and `migrate()` + `Preferences.validate()` on `settings/defaults.json` and `settings/preferences.json`. Passing it is an early metadata gate, not release certification.

## Tracked settings and Hyprland Lua transition

- User choices live in tracked configuration. Updates must preserve local diffs and apply reviewed migrations — never reset preferences with `git reset --hard`, overwrite them from defaults, or discard shortcut/theme edits. There is no general product updater yet.
- **Hyprland Lua transition**: requires Hyprland 0.56 and a new graphical session; reloading a running legacy session does not switch its config language. Preview (`make try`) transfers supported edited shortcut chords into the Lua worktree and refuses other customized legacy edits for manual review while retaining the legacy file in the original checkout. Normal integration refuses a dirty tracked legacy config until explicitly reconciled. Locally authored legacy theme fragments convert to generated Lua theme without altering originals; unowned Hyprland config files are never removed or replaced.

## Schema migration contract (`CURRENT_SCHEMA = 30`)

- `scripts/settings_schema.py` declares `CURRENT_SCHEMA = 30`, matching `settings/defaults.json`. Saved preferences migrate on read. Legacy files without `schema_version` are schema `0`.
- `migrate(value)` upgrades a deep copy purely in memory without commands or filesystem writes. Before the first save or initialization writes new preferences, the exact original bytes are backed up to:
  ```text
  ~/.local/state/kanso/settings-migrations/schema-<N>-<content-hash>.json
  ```
  Backups are private, content-addressed, and never overwritten. Invalid settings or a future schema (`> CURRENT_SCHEMA`) are refused before writing preferences or rendering configuration. This migrates preferences only; it is not a transactional rollback of packages, boot assets, or the repository.

### Schema transition summary

| Transition | Contract and added/migrated fields |
| :--- | :--- |
| `0 → 1` | Adds `idle.hibernate: 0` when `idle` exists; preserves all existing choices and unknown fields. |
| `1 → 2` | Adds default `shell` (`shell_preferences.DEFAULTS`) and `idle.screensaver: 300`; native Kanso shell is default. |
| `2 → 3` | Adds `shell.launcher_icon`, `shell.launcher_custom_icon`, and `shell.keep_awake_lid` from `shell_preferences.DEFAULTS`. |
| `3 → 4` | Adds `shell.battery_layout`, `layout`, `corners`, `shadow`, `margins`, `font`, and `night_strength` from `shell_preferences.DEFAULTS`. |
| `4 → 5` | Extends material/launcher enums (`sea_glass`, `shooting_star`) while retaining legacy `glass` choices. |
| `5 → 6` | Adds `shell.outline_width` (`2`), `outline_strength` (`55`), `translucent` (enabled for `sea_glass`/`glass`), and `transparency` (`30`). |
| `6 → 7` | Splits `shell.bar_transparency` (copied from `transparency`), adds `icon_size` (`22`) and `launcher_icon_size` (`28`). |
| `7 → 8` | Adds `shell.blur_size` (`7`). |
| `8 → 9` | Adds `speech` object from `speech_to_text.DEFAULTS`. API keys stay private at `~/.config/kanso/speech-secrets.json` (`0600`); runtime/models live under `~/.local/share/kanso/speech/`. |
| `9 → 10` | Adds `companion` (`companion.DEFAULTS`) and `wallpaper` (`live_wallpaper.DEFAULTS`), both disabled by default. |
| `10 → 11` | Maps stock `shell.font == "Sans 11"` and stock `shell.launcher_icon == "shooting_star"` (when no custom icon is set) to `"theme"`, preserving custom choices. |
| `11 → 12` | Adds `shell.status_led: true`. |
| `12 → 13` | Adds `switcher.layout: "grid"`. Gallery is available in Keyboard & mouse settings. |
| `13 → 14` | Adds `shell.position: "top"` for movable bar edges (`top`, `bottom`, `left`, `right`). |
| `14 → 15` | Adds `shell.action_layout: null` for custom bar action ordering. |
| `15 → 16` | Adds `appearance.icon_style` (`mode: "match_theme"`, `tint_color: "#7aa8ff"`, `shape: "auto"`) for live OS-wide icon tinting. |
| `16 → 17` | Maps the retired Golden, Ice, and Violet theme selections to Dot Monochrome while keeping the saved appearance mode. |
| `17 → 18` | Seeds `companion.spoken_replies`, updates default companion orb/avatar (`ribbon`/`mochi`), and ensures `core_plugins` defaults are populated. |
| `18 → 19` | Reconciles Backup defaults (`engine`, `snapshot_directory`, `full_scope`) and ensures `shell.position` defaults to `"top"`. |
| `19 → 20` | Sets the default `appearance.distro_name` to `"Kanso OS"`, migrating blank or legacy placeholder names (`""`, `"zen"`, `"Zen Desktop"`, `"Oria OS"`) while preserving custom user-chosen names. |
| `20 → 21` | Adds `power` (`power_policy.POWER_DEFAULTS`; `ac_profile` is seeded from a legacy top-level `power_profile` of `power-saver`/`balanced`/`performance` when present) and `thermal` (`power_policy.THERMAL_DEFAULTS`). |
| `21 → 22` | Converts the legacy booleans `power.reduce_effects_on_battery` and `power.lower_refresh_on_battery` into profile lists `reduce_effects_profiles` / `lower_refresh_profiles` (`["power-saver"]` when the boolean was true, default true, otherwise `[]`) and removes the legacy keys. |
| `22 → 23` | Adds `appearance.window_decorations` with `rounded: null` and `radius: null` (follow the theme unless customized). |
| `23 → 24` | Adds `appearance.window_decorations.dim_inactive: false`; also seeds `rounded`/`radius` for files that reached schema 23 through the parallel per-display bar branch, which reused the same number. |
| `24 → 25` | Adds per-display bar placement: `shell.show_on_all_displays: true`, `shell.visible_displays: null`, and `shell.display_positions: {}`. |
| `25 → 26` | Adds the top-level `ambient_style` preference (seeded `"clock-dvd"`). |
| `26 → 27` | Seeds `ambient_style: "desktop-clock"` when the saved file has no `ambient_style` at all; a style saved by a schema-26 file is preserved. |
| `27 → 28` | Migrates any retired non-`"custom"` `shell.provider` preference to `"custom"` (`shell.notification_duration`, default `4500` ms, is part of `shell_preferences.DEFAULTS`). |
| `28 → 29` | Retires `power.reduce_effects_profiles`: reducing blur/shadows showed no measurable wattage gain on the reference laptop, so visual effects are only reduced in Ultra Power Saver and no stored choice is needed. |
| `29 → 30` | Adds the `clipboard` object from `clipboard_store.CLIPBOARD_DEFAULTS` (memory-first clipboard service: history is not persisted by default, pinned clips and secret filtering are opt-in). |

### Adding a future schema step
1. Increment `CURRENT_SCHEMA` in `scripts/settings_schema.py`, add one explicit lossless migration step, and update `settings/defaults.json`.
2. Document any intentional transform in `CHANGELOG.md` → `## [Unreleased]` and the summary table above.
3. Add regression tests importing `settings_schema.CURRENT_SCHEMA` (never hardcode integers) covering: choice and unknown-field preservation, idempotence, future-schema refusal, invalid-input refusal, and backup retention.
4. Downgrades are unsupported unless rehearsed in the VM with the matching prior source and its content-addressed preference backup.

## Services, launches, and privileged assets

- **User units and sessions**: after integrating new or updated user units (`kanso-shell`, `kanso-launcher`, `kanso-speech`, `kanso-live-wallpaper`, `kanso-keep-awake`, `kanso-night-light`, `kanso-welcome`), reinstall Stow/user links and log out and back in so the session supervisor owns its processes. App launches run in independent transient user scopes (`Type=exec`, `ExitType=cgroup`); never switch units to `KillMode=process`.
- **Root-owned login/boot assets**: greeter, Plymouth, and transition assets require an explicit administrator refresh (`desktop_setup.sh refresh`) and retain rollback receipts. After kernel rebuilds outside the receipt, `desktop_setup.sh refresh --accept-rebuilt-images` accepts only validated preset images matching the managed theme (rejecting edited configs/helpers) and archives prior installs under `/var/lib/dotfiles/transitions/package-rebuilds`.
- **System packages and machine-local state**: package checks use `pacman-contrib`, while system updates remain explicit interactive `pacman`/`yay` transactions. Machine-local state (speech secrets/venv/models, companion notes/bridge/usage imports, installed plugin receipts, onboarding-pending marker) lives outside tracked preferences and is not erased by preference restore. See [companion](COMPANION.md), [themes](THEMES.md), [plugins](PLUGINS.md), and [portable skills](AGENT_SKILLS.md).

## Internal milestone gate

1. Review the complete source diff and `CHANGELOG.md` → `## [Unreleased]`; resolve doc drift.
2. Run `make check` from a clean separate checkout and retain its output, source identity, and tool/package versions (skipped required checks fail).
3. Deploy that source into the VM lab, verify service/configuration results, and record fresh screenshots and run paths.
4. Rehearse a fresh install, repeat install, and upgrade from the prior milestone with edited preferences/bindings, absent-hardware behavior, and helper rollback paths.
5. Record physical-hardware coverage separately; block any support claim that lacks evidence.
6. Write a dated validation record under `docs/validation/` with pass/fail/not-run states and known limits, then update `VERSION` and `CHANGELOG.md` together.

Hosted CI runs headless checks only; native acceptance, upgrade rehearsal, uninstall ownership, and wider release work live in [ROADMAP.md](ROADMAP.md).
