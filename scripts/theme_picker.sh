#!/usr/bin/env bash

set -Eeuo pipefail

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
REPO_ROOT=$(cd -- "$SCRIPT_DIR/.." && pwd -P)
STATE_DIR="${HOME:?HOME is not set}/.local/state/kanso"
GTK_MENU="$SCRIPT_DIR/gtk_menu.py"
SWITCHER="$SCRIPT_DIR/switch_theme.sh"
SCHEDULER="$SCRIPT_DIR/appearance_scheduler.py"

die() {
    printf 'Theme picker error: %s\n' "$1" >&2
    if command -v notify-send >/dev/null 2>&1; then
        notify-send -u critical 'Theme picker unavailable' "$1"
    fi
    exit 1
}

if command -v gdbus >/dev/null 2>&1; then
    if gdbus call --session \
        --dest org.kanso_os.ThemePicker \
        --object-path /org/kanso_os/ThemePicker \
        --method org.gtk.Application.Activate '{}' >/dev/null 2>&1; then
        exit 0
    fi
fi

command -v python >/dev/null 2>&1 || die 'python is not installed'
[[ -f "$GTK_MENU" ]] || die "GTK menu is missing: $GTK_MENU"
[[ -x "$SWITCHER" ]] || die "theme switcher is not executable: $SWITCHER"
[[ -x "$SCHEDULER" ]] || die "appearance scheduler is not executable: $SCHEDULER"

if [[ -d "$REPO_ROOT/themes/sea_glass" ]]; then
    THEMES_DIR="$REPO_ROOT/themes"
else
    THEMES_DIR="/usr/share/kanso/themes"
fi

exec python "$GTK_MENU" themes \
    --theme "$STATE_DIR/gtk-apps-theme.json" \
    --state-dir "$STATE_DIR" \
    --themes-dir "$THEMES_DIR" \
    --switcher "$SWITCHER" \
    --scheduler "$SCHEDULER"
