# Kanso OS — Agent Guide

Kanso OS is a malleable, agent-ready Linux desktop: every surface, theme, shortcut, preference, and system capability is inspectable, structured, and safe for an AI agent to customize on a live system — or extend in the source repository.

Domain skills live in `.agents/skills/`:
- `.agents/skills/kanso-os/SKILL.md` — operating and customizing a live Kanso OS desktop
- `.agents/skills/theme/SKILL.md` — creating or modifying themes with contrast validation
- `.agents/skills/settings-ui/SKILL.md` — implementing Settings controls, defaults, and migrations

---

## 1. Reshaping a Live Kanso OS Desktop

Kanso OS separates **system-owned defaults** (read freely to understand how things work; never edit, because OS updates replace them) from **user-owned layers** (safe to reshape; survive `kanso update` cleanly):

| Layer | Path | Editable? | Purpose |
| :--- | :--- | :--- | :--- |
| System packages | `/usr/share/kanso/`, `/usr/lib/kanso/` | **Read-only** | Reference source, stock themes, scripts, schemas, manifests |
| User preferences | `~/.config/kanso/preferences.json` | **Yes** | Versioned settings schema (auto-backed up to `~/.local/state/kanso/settings-migrations/`) |
| Compositor & keymaps | `~/.config/hypr/` | **Yes** | Window rules, keybindings, gestures, monitors, animations (`kanso-settings.lua` stays synced via Settings) |
| Custom themes | `~/.local/state/kanso/themes/<id>/` | **Yes** | Compiled via `theme_engine.py`; auto-discovered by Theme Picker & `kanso theme` |
| Local plugins | `~/.local/share/kanso/plugins/` | **Yes** | Local user plugins (API 1, managed in Settings → Plugins) |
| App configs | `~/.config/{kitty,nvim,zsh,helix}/` | **Yes** | Terminal, editor, and shell customizations |
| Generated runtime state | `~/.local/state/kanso/` | **Use tools** | Re-rendered by `kanso theme set`, Settings, and `kanso update --migrate` |

### Control plane first
Prefer the unified `kanso` CLI (`--json` supported on read commands) and `kanso-os` MCP tools over scraping dotfiles or poking raw processes:

```bash
kanso status --json                 # OS version, active theme/mode, paths, user services
kanso doctor --json                 # Health audit: themes, GTK icons, preferences, update journal
kanso theme list --json             # Built-in + custom user themes
kanso theme set <id> --mode dark    # Activate a built-in or custom theme atomically
kanso theme toggle                  # Toggle light/dark mode
kanso list --json                   # Curated apps, AI harnesses, local speech models
kanso install <id>                  # Install a curated app/harness/model
kanso update --preflight --json     # Check disk, /boot, battery, lock, and signature trust
kanso update --check --json         # Inspect pending signed Kanso + Arch updates
kanso update --migrate              # Run idempotent post-upgrade user migrations
kanso settings                      # Open Kanso Settings (--shortcuts for keyboard bindings)
```

### Live-system safety & privilege boundaries
- **Ask before interrupting the user's session**: lock, sleep, hibernate, reboot, logout, or restarting `kanso-shell.service` / Hyprland.
- **Privilege escalation**: use `sudo` only in an interactive terminal where the user can enter a password; use `pkexec` (never `NOPASSWD`) when running headlessly or from a graphical/agent context. Never wrap commands (`kanso install`, `kanso update`) that already manage Polkit elevation.
- **Never expose secrets**: never read, print, or commit `~/.config/kanso/speech-secrets.json`, GPG keys, VPN credentials, or rclone tokens.
- **Never wipe user state**: never reset `~/.config/kanso/preferences.json` or run disk/installer commands (`kanso-installer`, `mkfs`, `cryptsetup`) without explicit user confirmation.

---

## 2. Contributing to the Kanso OS Repository

When editing the `kanso-os` source repository itself (local checkout or remote workspace):

### Codebase map

| Area | Paths | Targeted test |
| :--- | :--- | :--- |
| Custom Shell (Rust + GTK4) | `native/shell/` | `make shell-check`, `make test TEST=test_rust_shell.py` |
| Glass compositor plugin (C++) | `native/material/` | `make material-check`, `make test TEST=test_native_material.py` |
| Settings & schema migrations | `scripts/settings_*.py`, `settings/defaults.json` | `make test TEST=test_settings_*.py`, `make release-check` |
| `kanso` CLI, Store & Updater | `scripts/kanso_*.py`, `scripts/system/kanso_pkg_helper.py`, `packages/kanso-catalog.json` | `make test TEST=test_kanso_cli.py`, `make test TEST=test_kanso_update.py`, `make test TEST=test_kanso_store.py` |
| Themes, wallpapers & pickers | `themes/`, `scripts/theme_*.py`, `scripts/switch_theme.sh`, `scripts/gtk_menu.py`, `packages/wallpapers.json` | `make test TEST=test_theme_picker_category.py`, `make test TEST=test_wallpaper_library.py` |
| Default user configs | `configs/<app>/` (`hypr`, `kanso`, `kitty`, `nvim`, `zsh`, `helix`, `fastfetch`, `kanshi`) | `make test TEST=test_local_config_overrides.py` |
| Boot, login & power | `system/{greeter,plymouth,tuned}/`, `scripts/power_*.py` | `make test TEST=test_greeter_*.py`, `make test TEST=test_kanso_plymouth.py` |
| Arch packages & ISO builder | `packaging/kanso/*/PKGBUILD`, `packaging/iso/`, `scripts/packaging/` | `make test TEST=test_packaging_catalog.py`, `make test TEST=test_kanso_iso.py` |

### Verification workflow
- Work on a focused branch; inspect `git status --short` and `git branch --show-current` before editing.
- `make test` and `make check` run right in this repository (no VM or fetched 4K wallpapers required — offline test stubs seed automatically; run `make wallpapers` only when you need the full 4K files).
- Run targeted tests while iterating and capture full output to a log file (do not pipe test runs directly into `head`/`tail`/`grep`):
  ```bash
  make test TEST=test_<area>.py > /tmp/kanso-test.log 2>&1
  ```
- Before opening a PR, run `make release-check` and `make check` (isolated Arch Docker) or `make check-local` (on Arch Linux).
- Report clearly what was verified automatically vs what requires testing on a live desktop or ISO boot.

### Engineering & PR standards
- **Fail-first, high-signal tests**: Bug-fix tests must fail without the fix and pass with it. Avoid brittle file-list snapshots or self-stubbing tests. Extend the existing `tests/test_<area>.py` module rather than spawning tiny new files.
- **Event-driven over polling**: Long-running shell and daemon code reacts to signals/events rather than polling on timers.
- **Linting & portability**: Follow `.editorconfig` and `ruff.toml`. Shell scripts use `#!/usr/bin/env bash` with `set -Eeuo pipefail` and must pass `bash -n` and `shellcheck --severity=error`. Resolve checkout vs packaged paths through `scripts/kanso_paths.py` — never hardcode `/home/<user>` paths.
- **Schema & upgrade hygiene**:
  - Never commit `settings/preferences.json`; defaults live in `settings/defaults.json`.
  - Schema changes require incrementing `CURRENT_SCHEMA` and adding a lossless ordered migration in `scripts/settings_schema.py` (always import `CURRENT_SCHEMA` in tests).
  - User-session upgrade migrations live in `scripts/kanso_migrations.py`.
  - Append one concise bullet under `CHANGELOG.md` → `## [Unreleased]` for user-visible changes or upgrade effects.
- **Release boundaries**: Never tag a release, force-push `main`, edit signed `x86_64/` indexes, or publish binaries/ISOs without explicit maintainer authorization.
