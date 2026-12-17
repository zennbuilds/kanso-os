---
name: kanso-os
description: Operate and customize a live Kanso OS Arch/Hyprland desktop with verified kanso-os MCP tools and the unified kanso CLI.
---

# Kanso OS

Use verified `kanso-os` MCP tools and the unified `kanso` CLI instead of shell guesswork:

## Unified `kanso` CLI (`--json` for structured reads)
- **System overview**: `kanso status --json` (version, active theme/mode, paths, user services)
- **Health audit**: `kanso doctor --json` (validates themes, GTK icon health, preferences schema, configs)
- **Themes**: `kanso theme list --json`, `kanso theme get --json`, `kanso theme set <id> [--mode dark|light]`, `kanso theme toggle`
- **Apps & models**: `kanso list --json`, `kanso install <id>`, `kanso update --check --json`
- **Settings UI**: `kanso settings` (`--shortcuts` for Keyboard & mouse)

## `kanso-os` MCP tools (when connected)
- **Apps**: `find_applications(query)` → `open_application(desktop_id)`.
- **Settings**: `open_settings(page)` — valid: `sound`, `displays`, `appearance`, `shell`, `input`, `speech`, `power`, `notifications`, `applications`, `companion`, `plugins`, `network`, `bluetooth`, `updates`, `about`.
- **Controls**: `read_desktop_controls`, `set_output_volume`, `set_output_mute`, `set_input_mute`, `set_brightness`, `set_do_not_disturb`, `set_theme_mode`, `set_animations`.
- **Active window**: `desktop_state` (call only when relevant).
- **Plugins**: `list_plugins`, `run_plugin_action`.

## Live customization boundaries
- System packages (`/usr/share/kanso`, `/usr/lib/kanso`) are read-only — never edit them.
- User custom themes belong in `~/.local/state/kanso/themes/<theme_id>/` (auto-discovered by Theme Picker and `kanso theme list`).
- User preferences live in `~/.config/kanso/preferences.json`. Never touch secrets (`~/.config/kanso/speech-secrets.json`) or run root/installer/power actions without explicit consent.

Shortcuts: `Super+J` Companion · `Super+Shift+J` Voice · `Super+,` Settings · `Super+S` Themes · `Super+P` Command palette.
