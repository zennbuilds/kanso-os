#!/usr/bin/env bash
# Keep startup output available for diagnosis without painting it over login.
set -Eeuo pipefail
session_state=${XDG_STATE_HOME:-$HOME/.local/state}/kanso
mkdir -p -- "$session_state"
umask 077
[[ ! -L $session_state/hyprland-session.log ]] || exit 1
[[ ! -f $session_state/hyprland-session.log ]] || mv -f -- "$session_state/hyprland-session.log" "$session_state/hyprland-session.previous.log"
if [[ -z ${XDG_RUNTIME_DIR:-} || ! -d $XDG_RUNTIME_DIR || ! -O $XDG_RUNTIME_DIR ]]; then
    printf 'Login session registration failed: XDG_RUNTIME_DIR is missing or not owned by this user. Check greetd PAM session rules.\n' > "$session_state/hyprland-session.log"
    exit 1
fi
exec /usr/bin/start-hyprland > "$session_state/hyprland-session.log" 2>&1
