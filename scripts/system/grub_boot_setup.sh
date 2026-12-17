#!/usr/bin/env bash

set -Eeuo pipefail

ACTION=${1:-status}
GRUB_DEFAULT_FILE=/etc/default/grub
GRUB_CONFIG=/boot/grub/grub.cfg
GRUB_MKCONFIG=/usr/bin/grub-mkconfig
BACKUP_DIR=/var/lib/dotfiles/grub
APPLY_STARTED=false

require_root() {
    (( EUID == 0 )) || {
        printf 'Run this action with sudo.\n' >&2
        exit 1
    }
}

config_value() {
    local key=$1
    awk -F= -v key="$key" '$1 == key { print $2; exit }' "$GRUB_DEFAULT_FILE" 2>/dev/null || true
}

show_status() {
    printf 'GRUB defaults: %s\n' "$GRUB_DEFAULT_FILE"
    if [[ -r "$GRUB_DEFAULT_FILE" ]]; then
        printf '  GRUB_DEFAULT=%s\n' "$(config_value GRUB_DEFAULT)"
        printf '  GRUB_TIMEOUT_STYLE=%s\n' "$(config_value GRUB_TIMEOUT_STYLE)"
        printf '  GRUB_TIMEOUT=%s\n' "$(config_value GRUB_TIMEOUT)"
    else
        printf '  missing\n'
    fi
}

set_grub_value() {
    local key=$1 value=$2

    if grep -qE "^${key}=" "$GRUB_DEFAULT_FILE"; then
        sed -E -i "s|^${key}=.*|${key}=${value}|" "$GRUB_DEFAULT_FILE"
    elif grep -qE "^#[[:space:]]*${key}=" "$GRUB_DEFAULT_FILE"; then
        sed -E -i "s|^#[[:space:]]*${key}=.*|${key}=${value}|" "$GRUB_DEFAULT_FILE"
    else
        printf '%s=%s\n' "$key" "$value" >> "$GRUB_DEFAULT_FILE"
    fi
}

backup_default() {
    install -d -m 0750 "$BACKUP_DIR"
    if [[ ! -e "$BACKUP_DIR/grub.absent" && ! -e "$BACKUP_DIR/grub" ]]; then
        if [[ -e "$GRUB_DEFAULT_FILE" ]]; then
            cp --archive -- "$GRUB_DEFAULT_FILE" "$BACKUP_DIR/grub"
        else
            : > "$BACKUP_DIR/grub.absent"
        fi
    fi
}

restore_default() {
    if [[ -e "$BACKUP_DIR/grub.absent" ]]; then
        rm -f -- "$GRUB_DEFAULT_FILE"
    elif [[ -e "$BACKUP_DIR/grub" ]]; then
        install -d -m 0755 "$(dirname -- "$GRUB_DEFAULT_FILE")"
        cp --archive -- "$BACKUP_DIR/grub" "$GRUB_DEFAULT_FILE"
    fi
}

restore_on_error() {
    local exit_status=$?
    [[ "$APPLY_STARTED" == true ]] || return "$exit_status"
    trap - ERR
    restore_default || true
    "$GRUB_MKCONFIG" -o "$GRUB_CONFIG" >/dev/null 2>&1 || true
    printf 'GRUB setup failed; the previous defaults were restored.\n' >&2
    return "$exit_status"
}

trap restore_on_error ERR

case "$ACTION" in
    status)
        show_status
        ;;
    apply)
        require_root
        [[ -r "$GRUB_DEFAULT_FILE" ]] || {
            printf '%s is missing.\n' "$GRUB_DEFAULT_FILE" >&2
            exit 1
        }
        [[ -x "$GRUB_MKCONFIG" ]] || {
            printf '%s is unavailable; this setup expects GRUB.\n' "$GRUB_MKCONFIG" >&2
            exit 1
        }
        [[ -d "$(dirname -- "$GRUB_CONFIG")" ]] || {
            printf 'GRUB configuration directory is missing: %s\n' "$(dirname -- "$GRUB_CONFIG")" >&2
            exit 1
        }
        backup_default
        APPLY_STARTED=true
        set_grub_value GRUB_DEFAULT 0
        set_grub_value GRUB_TIMEOUT_STYLE hidden
        # Keep a short hidden keyboard window: Esc or Shift can still reveal
        # the menu while the normal boot path avoids a visible two-second wait.
        set_grub_value GRUB_TIMEOUT 1
        "$GRUB_MKCONFIG" -o "$GRUB_CONFIG"
        APPLY_STARTED=false
        printf 'GRUB now boots entry 0 with a hidden one-second key window.\n'
        printf 'Press Esc or hold Shift during boot to reveal the menu.\n'
        show_status
        ;;
    rollback)
        require_root
        [[ -e "$BACKUP_DIR/grub" || -e "$BACKUP_DIR/grub.absent" ]] || {
            printf 'Backup not found: %s/grub\n' "$BACKUP_DIR" >&2
            exit 1
        }
        restore_default
        "$GRUB_MKCONFIG" -o "$GRUB_CONFIG"
        printf 'GRUB defaults rolled back.\n'
        show_status
        ;;
    *)
        printf 'Usage: %s status|apply|rollback\n' "$0" >&2
        exit 2
        ;;
esac
