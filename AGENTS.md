# Kanso OS

Direct operational guide for AI agents working on a Kanso OS desktop or checkout.

`/usr/share/kanso/` and `/usr/lib/kanso/` are root-owned pacman package files — read them for reference, never edit them with `sudo`/`pkexec` (updates overwrite them).

## Live desktop customization

- If the user asks for changes to their system, write them under the following user-owned paths:
  - `~/.config/kanso/preferences.json` — desktop settings (versioned schema; auto-backed up to `~/.local/state/kanso/settings-migrations/`)
  - `~/.config/hypr/` — window rules, rounding, gaps, keybindings, gestures, monitors, animations (`kanso-settings.lua` stays synced via Settings)
  - `~/.local/state/kanso/themes/<id>/` — custom themes (compiled with `theme_engine.py`, auto-discovered by Theme Picker)
  - `~/.local/share/kanso/plugins/` — local user plugins (API 1)
  - `~/.config/{kitty,nvim,zsh,helix}/` — app-level overrides
  - `~/.local/state/kanso/` — generated runtime state; use `kanso theme set`, Settings, or `kanso update --migrate` instead of hand-editing generated files
- **Prefer structured commands over scraping dotfiles**:
  - `kanso status --json`, `kanso doctor --json`
  - `kanso theme list --json`, `kanso theme set <id> [--mode dark|light]`, `kanso theme toggle`
  - `kanso list --json`, `kanso install <id>`, `kanso settings`
  - `kanso update --preflight --json`, `kanso update --check --json`, `kanso update --migrate`
- **Safety**:
  - Ask before locking, sleeping, rebooting, logging out, or restarting `kanso-shell.service` / Hyprland.
  - Use `sudo` only in an interactive terminal; use `pkexec` when headless. Never wrap commands that already handle Polkit elevation (`kanso install`, `kanso update`).
  - Never read or expose secrets (`~/.config/kanso/speech-secrets.json`, GPG keys, VPN credentials, rclone tokens) or run disk/installer commands (`kanso-installer`, `mkfs`, `cryptsetup`) without explicit user confirmation.

## Skills (load only when relevant)

- [`.agents/skills/kanso-os/SKILL.md`](.agents/skills/kanso-os/SKILL.md) — controlling the live desktop via `kanso-os` MCP tools and `kanso` CLI
- [`.agents/skills/theme/SKILL.md`](.agents/skills/theme/SKILL.md) — creating or editing themes and validating contrast
- [`.agents/skills/settings-ui/SKILL.md`](.agents/skills/settings-ui/SKILL.md) — changing Settings UI, defaults, or schema migrations
- [`.agents/skills/contribute/SKILL.md`](.agents/skills/contribute/SKILL.md) — **developing or contributing to the `kanso-os` repository** (codebase map, `make test`/`make check`, PR & test standards, release boundaries)
