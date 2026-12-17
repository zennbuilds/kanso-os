#!/usr/bin/env bash
# Native screenshot entry point.
#
# Region/monitor capture, clipboard copy, atomic saving, delayed capture and
# annotation all live in the native `kanso-shell --screenshot` implementation
# (warm GApplication actions on the running shell, standalone fallback).
# This shim only resolves the kanso-shell binary and delegates. Live Text
# (Phase 2) runs natively inside kanso-shell --screenshot, so no external
# OCR tool is involved anymore.

set -Eeuo pipefail

MODE=${1:-region}
ACTION=${2:-capture}

die() {
    printf 'Screenshot error: %s\n' "$1" >&2
    command -v notify-send >/dev/null 2>&1 && notify-send -u critical 'Screenshot failed' "$1" || true
    exit 1
}

case "$MODE" in
    region|monitor) ;;
    *) die "unknown mode: $MODE (expected region or monitor)" ;;
esac

resolve_kanso_shell() {
    if command -v kanso-shell >/dev/null 2>&1; then
        command -v kanso-shell
    elif [[ -x "$HOME/.local/bin/kanso-shell" ]]; then
        printf '%s\n' "$HOME/.local/bin/kanso-shell"
    else
        return 1
    fi
}

SHELL_BIN=$(resolve_kanso_shell) || die 'kanso-shell binary is unavailable (native screenshot engine missing)'

case "$ACTION" in
    copy|capture|annotate)
        exec "$SHELL_BIN" --screenshot "$MODE" "$ACTION" "${@:3}"
        ;;
    *)
        die "unknown action: $ACTION (expected copy, capture or annotate)"
        ;;
esac
