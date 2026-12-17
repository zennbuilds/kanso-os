#!/usr/bin/env bash

set -Eeuo pipefail

STATE_DIR="${HOME:?HOME is not set}/.local/state/kanso"
CONFIG_FILE="${HOME:?HOME is not set}/.config/hypr/hyprshell.toml"
STATIC_CSS="${HOME:?HOME is not set}/.config/hypr/hyprshell.css"
STATE_CSS="$STATE_DIR/hyprshell.css"
ALPHA_BIN="${CARGO_INSTALL_ROOT:-${HOME:?HOME is not set}/.local}/bin/hyprshell"

if [[ ! -x "$ALPHA_BIN" ]] || ! "$ALPHA_BIN" --version 2>/dev/null | grep -Fq 'hyprshell 4.11.0-alpha.1'; then
    printf 'Hyprshell preview alpha is not installed; run: %s/scripts/install_hyprshell_alpha.sh\n' "${HOME:?HOME is not set}/.local/share/kanso/source" >&2
    exit 0
fi

[[ -f "$CONFIG_FILE" ]] || {
    printf 'Hyprshell config is missing: %s\n' "$CONFIG_FILE" >&2
    exit 1
}

if [[ -f "$STATE_CSS" ]]; then
    CSS_FILE=$STATE_CSS
else
    CSS_FILE=$STATIC_CSS
fi

[[ -f "$CSS_FILE" ]] || {
    printf 'Hyprshell stylesheet is missing: %s\n' "$CSS_FILE" >&2
    exit 1
}

export HYPRSHELL_EXPERIMENTAL=1

# A newly installed switcher should not greet users with historical developer
# release notes. Preserve the existing marker so future updates remain visible.
CACHE_DIR="${XDG_CACHE_HOME:-$HOME/.cache}/hyprshell"
if [[ ! -e "$CACHE_DIR/last_version.txt" ]]; then
    mkdir -p -- "$CACHE_DIR"
    (set -o noclobber; printf '4.11.0-alpha.1' >"$CACHE_DIR/last_version.txt") 2>/dev/null || true
fi

# Hyprshell alpha installs a dynamic dim_around=true layerrule for its switch
# namespace. Reassert the dotfiles preference after startup so the wallpaper
# and captured previews keep their normal brightness. The short retry window
# reasserts the Lua layer rule without leaving a watcher
# running in the background.
reassert_layer_rule() {
    command -v hyprctl >/dev/null 2>&1 || return 0
    hyprctl eval \
        'hl.layer_rule({ name = "kanso-hyprshell-switch-dim", dim_around = false, match = { namespace = "^hyprshell_switch$" } })' \
        >/dev/null 2>&1 || true
}

"$ALPHA_BIN" -c "$CONFIG_FILE" -s "$CSS_FILE" run &
HYPRSHELL_PID=$!
RULE_PID=""
if command -v hyprctl >/dev/null 2>&1; then
    (
        for delay in 0.05 0.15 0.35 0.7; do
            sleep "$delay"
            reassert_layer_rule
        done
    ) &
    RULE_PID=$!
fi

if wait "$HYPRSHELL_PID"; then
    STATUS=0
else
    STATUS=$?
fi
if [[ -n "$RULE_PID" ]]; then
    kill "$RULE_PID" >/dev/null 2>&1 || true
    wait "$RULE_PID" >/dev/null 2>&1 || true
fi
exit "$STATUS"
