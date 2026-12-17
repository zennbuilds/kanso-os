#!/usr/bin/env bash

set -u

ACTION=${1:-suspend-then-hibernate}

can_sleep() {
    local method=$1 response
    response=$(busctl call org.freedesktop.login1 /org/freedesktop/login1 \
        org.freedesktop.login1.Manager "$method" 2>/dev/null) || return 1
    [[ "$response" == *'"yes"'* || "$response" == *'"challenge"'* ]]
}

case "$ACTION" in
    suspend-then-hibernate)
        if can_sleep CanSuspendThenHibernate; then
            exec systemctl suspend-then-hibernate
        fi
        command -v notify-send >/dev/null 2>&1 && \
            notify-send 'Suspend-then-hibernate unavailable' 'Using suspend instead.'
        exec systemctl suspend
        ;;
    hibernate)
        if can_sleep CanHibernate; then
            exec systemctl hibernate
        fi
        command -v notify-send >/dev/null 2>&1 && \
            notify-send -u critical 'Hibernation unavailable' 'Check the system sleep policy and hibernation setup.'
        exit 1
        ;;
    *)
        printf 'Usage: %s suspend-then-hibernate|hibernate\n' "$0" >&2
        exit 2
        ;;
esac
