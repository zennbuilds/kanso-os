#!/usr/bin/env bash

set -Eeuo pipefail

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
STATE_DIR="${HOME:?HOME is not set}/.local/state/kanso"
GTK_PICKER="$SCRIPT_DIR/clipboard_picker.py"
WARM=false

die() {
    local message=$1
    printf 'Clipboard history error: %s\n' "$message" >&2
    if command -v notify-send >/dev/null 2>&1; then
        notify-send -u critical 'Clipboard history unavailable' "$message"
    fi
    exit 1
}

if (($#)); then
    [[ "$1" == "--warm" && $# == 1 ]] || die "unknown argument: $*"
    WARM=true
fi

# A normal hotkey activation wakes the resident clipboard owner when available.
# The single resident process owns the Wayland clipboard watcher in private RAM
# and presents the picker window on demand.
if [[ "$WARM" == false ]] && command -v gdbus >/dev/null 2>&1; then
    if gdbus call --session \
        --dest org.kanso_os.ClipboardPicker \
        --object-path /org/kanso_os/ClipboardPicker \
        --method org.gtk.Application.Activate '{}' >/dev/null 2>&1; then
        exit 0
    fi
fi

for dependency in wl-copy wl-paste python; do
    command -v "$dependency" >/dev/null 2>&1 || die "$dependency is not installed"
done

[[ -f "$GTK_PICKER" ]] || die "GTK clipboard picker is missing: $GTK_PICKER"

# Keep this utility on the native Wayland backend even if an X11-oriented
# environment variable was inherited from another application.
picker_args=(
    --theme "$STATE_DIR/gtk-apps-theme.json"
    --state-dir "$STATE_DIR"
    --resident
)
[[ "$WARM" == true ]] && picker_args+=(--warm)

exec env GDK_BACKEND=wayland python "$GTK_PICKER" "${picker_args[@]}"
