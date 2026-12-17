#!/usr/bin/env bash
set -Eeuo pipefail
SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
PAGE=about
if (($#)); then
    if [[ $# == 1 && "$1" == --commands ]]; then
        if command -v gdbus >/dev/null 2>&1 && gdbus call --session \
            --dest org.kanso_os.CommandPalette \
            --object-path /org/kanso_os/CommandPalette \
            --method org.gtk.Application.Activate '{}' >/dev/null 2>&1; then
            exit 0
        fi
        STATE_DIR="${HOME:?HOME is not set}/.local/state/kanso"
        exec python "$SCRIPT_DIR/gtk_menu.py" commands \
            --theme "$STATE_DIR/gtk-apps-theme.json" --state-dir "$STATE_DIR"
    elif [[ $# == 1 && "$1" == --shortcuts ]]; then
        PAGE=input
    elif [[ $# == 2 && "$1" == --page && "$2" =~ ^(about|updates|applications|backup|network|bluetooth|appearance|shell|notifications|displays|sound|input|power|companion|speech|plugins|agent_access)$ ]]; then
        PAGE=$2
    else
        printf 'Usage: %s [--commands | --shortcuts | --page <page>]\n' "$0" >&2; exit 2
    fi
fi
exec python "$SCRIPT_DIR/settings_app.py" --page "$PAGE"
