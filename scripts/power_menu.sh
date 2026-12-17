#!/usr/bin/env bash

set -Eeuo pipefail

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
STATE_DIR="${HOME:?HOME is not set}/.local/state/kanso"
GTK_MENU="$SCRIPT_DIR/gtk_menu.py"
WARM=false

die() {
    printf 'Power menu error: %s\n' "$1" >&2
    if command -v notify-send >/dev/null 2>&1; then
        notify-send -u critical 'Power menu unavailable' "$1"
    fi
    exit 1
}

if (($#)); then
    [[ "$1" == --warm && $# == 1 ]] || die "unknown argument: $*"
    WARM=true
fi

if [[ "$WARM" == false ]] && command -v gdbus >/dev/null 2>&1; then
    if gdbus call --session \
        --dest org.kanso_os.PowerMenu \
        --object-path /org/kanso_os/PowerMenu \
        --method org.gtk.Application.Activate '{}' >/dev/null 2>&1; then
        exit 0
    fi
fi

command -v python >/dev/null 2>&1 || die 'python is not installed'
[[ -f "$GTK_MENU" ]] || die "GTK menu is missing: $GTK_MENU"

picker_args=(
    power
    --theme "$STATE_DIR/gtk-apps-theme.json"
    --state-dir "$STATE_DIR"
)
[[ "$WARM" == true ]] && picker_args+=(--warm)

exec python "$GTK_MENU" "${picker_args[@]}"
