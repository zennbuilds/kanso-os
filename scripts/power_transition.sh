#!/usr/bin/env bash

set -Eeuo pipefail

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
ACTION=
MODE=run

if (($#)) && [[ "$1" == --dry-run ]]; then
    MODE=dry-run
    shift
fi
if (($#)); then
    ACTION=$1
    shift
fi

if [[ -z "$ACTION" || $# -gt 0 ]]; then
    printf 'Usage: %s [--dry-run] suspend|hibernate|reboot|shutdown\n' "$0" >&2
    exit 2
fi

case "$ACTION" in
    suspend)
        COMMAND=(systemctl suspend)
        ;;
    hibernate)
        COMMAND=("$SCRIPT_DIR/sleep_laptop.sh" hibernate)
        ;;
    reboot)
        COMMAND=(systemctl reboot)
        ;;
    shutdown)
        COMMAND=(systemctl poweroff)
        ;;
    *)
        printf 'Unknown power action: %s\n' "$ACTION" >&2
        exit 2
        ;;
esac

if [[ "$MODE" == dry-run ]]; then
    printf 'action=%s\ncommand=' "$ACTION"
    printf '%q ' "${COMMAND[@]}"
    printf '\n'
    exit 0
fi

exec "${COMMAND[@]}"
