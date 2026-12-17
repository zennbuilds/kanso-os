---
name: kanso-os
description: Operate a live Kanso OS desktop via kanso-os MCP tools and the kanso CLI.
---

# Kanso OS

Use verified `kanso-os` MCP tools and the `kanso` CLI instead of scraping dotfiles:

## `kanso` CLI (`--json` supported on read commands)
- `kanso status --json` — OS version, active theme/mode, config paths, user services
- `kanso doctor --json` — validate themes, GTK icon theme, preferences schema, and Hyprland config
- `kanso theme list --json` / `kanso theme get --json` / `kanso theme set <id> [--mode dark|light]` / `kanso theme toggle`
- `kanso list --json` / `kanso install <id>` / `kanso update --check --json`
- `kanso settings` (`--shortcuts` for keyboard bindings)

## `kanso-os` MCP tools (when connected)
- **Apps**: `find_applications(query)` → `open_application(desktop_id)`
- **Settings**: `open_settings(page)` — valid pages: `about`, `updates`, `applications`, `backup`, `network`, `bluetooth`, `appearance`, `shell`, `notifications`, `displays`, `sound`, `input`, `power`, `companion`, `speech`, `plugins`, `agent_access`
- **Controls**: `read_desktop_controls`, `set_output_volume`, `set_output_mute`, `set_input_mute`, `set_brightness`, `set_do_not_disturb`, `set_theme_mode`, `set_animations`
- **Active window**: `desktop_state`
- **Plugins**: `list_plugins`, `run_plugin_action`

## Boundaries
- `/usr/share/kanso` and `/usr/lib/kanso` are package-owned (read-only).
- Custom user themes live in `~/.local/state/kanso/themes/<id>/`; user preferences live in `~/.config/kanso/preferences.json`.
- Never touch secrets (`~/.config/kanso/speech-secrets.json`) or run installer, power, or `pkexec` actions without explicit user confirmation.
