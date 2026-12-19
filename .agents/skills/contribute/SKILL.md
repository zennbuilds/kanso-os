---
name: contribute
description: Contribute code, fixes, tests, or packaging changes to the kanso-os repository. Load only when developing Kanso OS itself (not for personal desktop tweaks).
---

# Contributing to Kanso OS

## Codebase map

| Area | Paths | Targeted verification |
| :--- | :--- | :--- |
| Custom Shell (Rust + GTK4) | `native/shell/` | `make shell-check`, `make test TEST=test_rust_shell.py` |
| Glass compositor plugin (C++) | `native/material/` | `make material-check`, `make test TEST=test_native_material.py` |
| Settings & schema migrations | `scripts/settings_*.py`, `settings/defaults.json` | `make test TEST=test_settings_*.py`, `make release-check` |
| `kanso` CLI, Store & Updater | `scripts/kanso_*.py`, `scripts/system/kanso_pkg_helper.py`, `packages/kanso-catalog.json` | `make test TEST=test_kanso_cli.py`, `make test TEST=test_kanso_update.py`, `make test TEST=test_kanso_store.py` |
| Themes, wallpapers & pickers | `themes/`, `scripts/theme_*.py`, `scripts/switch_theme.sh`, `scripts/gtk_menu.py`, `packages/wallpapers.json` | `make test TEST=test_theme_picker_category.py`, `make test TEST=test_wallpaper_library.py` |
| Default user configs | `configs/<app>/` (`hypr`, `kanso`, `kitty`, `nvim`, `zsh`, `fastfetch`, `kanshi`) | `make test TEST=test_local_config_overrides.py` |
| Boot, login & power | `system/{greeter,plymouth,tuned}/`, `scripts/power_*.py` | `make test TEST=test_greeter_*.py`, `make test TEST=test_kanso_plymouth.py` |
| Arch packages & ISO builder | `packaging/kanso/*/PKGBUILD`, `packaging/iso/`, `scripts/packaging/` | `make test TEST=test_packaging_catalog.py`, `make test TEST=test_kanso_iso.py` |

## Verification workflow

- Inspect `git status --short` and `git branch --show-current` before editing; work on a focused branch.
- `make test` and `make check` run directly in this checkout with zero VM or 4K wallpaper download required (offline test stubs seed automatically; run `make wallpapers` only when full 4K assets are needed).
- Capture full test output to a log file when iterating (never pipe test output straight into `head`, `tail`, or `grep`):
  ```bash
  make test TEST=test_<area>.py > /tmp/kanso-test.log 2>&1
  ```
- Before opening a PR, run `make release-check` and `make check` (isolated Arch Docker) or `make check-local` (on Arch Linux).
- Distinguish automated check results from runtime/hardware paths that require live desktop or ISO testing.

## Engineering & PR standards

- **One PR per issue**: Open a separate pull request for each bug fix or feature — do not combine multiple unrelated issues into a single PR. Link the issue with `Fixes #<number>`.
- **Fail-first, high-signal tests**: Bug-fix tests must fail without the fix and pass with it. Avoid brittle file-list snapshots or self-stubbing tests. Extend the existing `tests/test_<area>.py` module instead of creating tiny new files.
- **Event-driven over polling**: Long-running shell and daemon code reacts to signals/events rather than timer polling.
- **Linting & portability**: Follow `.editorconfig` and `ruff.toml`. Shell scripts use `#!/usr/bin/env bash` with `set -Eeuo pipefail` and must pass `bash -n` and `shellcheck --severity=error`. Resolve checkout vs packaged paths through `scripts/kanso_paths.py` — never hardcode `/home/<user>` paths.
- **Schema & upgrade hygiene**:
  - Never commit `settings/preferences.json`; defaults live in `settings/defaults.json`.
  - Schema changes require incrementing `CURRENT_SCHEMA` and adding a lossless ordered migration in `scripts/settings_schema.py` (always import `CURRENT_SCHEMA` in tests).
  - User-session upgrade migrations live in `scripts/kanso_migrations.py`.
  - Append one concise bullet under `CHANGELOG.md` → `## [Unreleased]` for user-visible changes or upgrade effects.
- **Release boundaries**: Never tag a release, force-push `main`, edit signed `x86_64/` indexes, or publish binaries/ISOs without explicit maintainer authorization.
