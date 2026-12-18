#!/usr/bin/env bash
# Launch the user's configured default web browser, falling back cleanly.
set -euo pipefail

has_desktop_file() {
    local id="$1"
    local dir
    for dir in "${XDG_DATA_HOME:-$HOME/.local/share}/applications" /usr/local/share/applications /usr/share/applications; do
        [[ -f "${dir}/${id}" ]] && return 0
    done
    return 1
}

desktop_id=""
if command -v xdg-settings >/dev/null 2>&1; then
    desktop_id="$(xdg-settings get default-web-browser 2>/dev/null || true)"
fi
if [[ -z "${desktop_id}" ]] && command -v gio >/dev/null 2>&1; then
    desktop_id="$(gio mime x-scheme-handler/https 2>/dev/null | awk 'NR==1 && /Default application/ {print $NF}' || true)"
fi

if [[ -n "${desktop_id}" ]] && has_desktop_file "${desktop_id}" && command -v gtk-launch >/dev/null 2>&1; then
    exec gtk-launch "${desktop_id}" "$@"
fi

for candidate in firefox zen-browser brave chromium; do
    if command -v "${candidate}" >/dev/null 2>&1; then
        exec "${candidate}" "$@"
    fi
done

printf 'No web browser found. Install one from Kanso Store.\n' >&2
exit 1
