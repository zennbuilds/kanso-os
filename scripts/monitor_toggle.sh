#!/usr/bin/env bash
set -Eeuo pipefail
# Toggle the laptop's built-in panel on/off via Kanshi docking profiles.
# The internal panel is detected dynamically (eDP-*, LVDS-*, DSI-*); on a
# desktop PC with no internal panel this is a clean no-op with a helpful
# message instead of applying a laptop-only profile.

if ! command -v kanshictl >/dev/null 2>&1; then
  printf 'kanshictl is not installed.\n' >&2
  exit 1
fi

if ! command -v hyprctl >/dev/null 2>&1; then
  printf 'hyprctl is not installed.\n' >&2
  exit 1
fi

# Prefer the full monitor list so a currently-disabled internal panel is
# still recognised; fall back to the active list on older hyprctl versions.
monitors_all=$(hyprctl monitors all 2>/dev/null || true)
monitors_active=$(hyprctl monitors 2>/dev/null || true)
if ! grep -E -q '(^Monitor |"name":)' <<<"$monitors_all"; then
  monitors_all=$monitors_active
fi

internal_re='(eDP|LVDS|DSI)-[0-9]+'
internal_line_re="(^Monitor ${internal_re}([[:space:]]|\$)|\"name\":[[:space:]]*\"${internal_re}\")"

internal_active=0
if grep -E -q "${internal_line_re}" <<<"$monitors_active"; then
  internal_active=1
fi

internal_known=0
if grep -E -q "${internal_line_re}" <<<"$monitors_all"; then
  internal_known=1
fi

if (( ! internal_known )); then
  printf 'No built-in laptop display detected — this shortcut only toggles a laptop panel, so nothing was changed.\n' >&2
  exit 0
fi

# Explicit hotkey actions leave the manual Settings layout and resume docking.
source_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
if [[ -f "$source_root/configs/kanshi/.config/kanshi/kanso-settings.conf" || -d "$source_root/configs/kanshi/.config/kanshi" ]]; then
  kanshi_settings="$source_root/configs/kanshi/.config/kanshi/kanso-settings.conf"
elif [[ -f "$source_root/kanshi/.config/kanshi/kanso-settings.conf" || -d "$source_root/kanshi/.config/kanshi" ]]; then
  kanshi_settings="$source_root/kanshi/.config/kanshi/kanso-settings.conf"
else
  kanshi_settings="${XDG_CONFIG_HOME:-$HOME/.config}/kanshi/kanso-settings.conf"
  mkdir -p -- "$(dirname -- "$kanshi_settings")"
fi
printf '# Managed by Settings; automatic profiles resumed.\n' > "$kanshi_settings"

if (( internal_active )); then
  # Laptop panel is on -> return to default (external only)
  kanshictl reload
else
  # Laptop panel is off (but present) -> switch to dual stacked
  kanshictl switch dual
fi
