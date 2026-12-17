#!/usr/bin/env bash

set -Eeuo pipefail

ACTION=${1:-status}
BACKUP_DIR=/var/lib/kanso/pre-upower-20260823
UPOWER_CONFIG=/etc/UPower/UPower.conf
APPLY_STARTED=false

require_root() {
    (( EUID == 0 )) || {
        printf 'Run this action with sudo.\n' >&2
        exit 1
    }
}

show_status() {
    grep -E '^(UsePercentageForPolicy|PercentageLow|PercentageCritical|PercentageAction|CriticalPowerAction)=' \
        "$UPOWER_CONFIG"
    busctl call org.freedesktop.login1 /org/freedesktop/login1 \
        org.freedesktop.login1.Manager CanHibernate 2>/dev/null || true
}

set_value() {
    local key=$1 value=$2
    sed -E -i "s|^${key}=.*|${key}=${value}|" "$UPOWER_CONFIG"
    grep -Fxq "${key}=${value}" "$UPOWER_CONFIG"
}

restore_on_error() {
    local exit_status=$?
    [[ "$APPLY_STARTED" == true ]] || return "$exit_status"
    trap - ERR
    cp --archive -- "$BACKUP_DIR/UPower.conf" "$UPOWER_CONFIG"
    systemctl restart upower.service 2>/dev/null || true
    printf 'Apply failed; restored the previous UPower configuration.\n' >&2
    return "$exit_status"
}

trap restore_on_error ERR

case "$ACTION" in
    status)
        show_status
        ;;
    apply)
        require_root
        pacman -Qq upower >/dev/null 2>&1 || {
            printf 'Install upower first.\n' >&2
            exit 1
        }
        capability=$(busctl call org.freedesktop.login1 /org/freedesktop/login1 \
            org.freedesktop.login1.Manager CanHibernate 2>/dev/null || true)
        [[ "$capability" == *'"yes"'* || "$capability" == *'"challenge"'* ]] || {
            printf 'Refusing: logind does not currently report hibernation support.\n' >&2
            exit 1
        }
        for battery in /sys/class/power_supply/BAT*; do
            [[ -r "$battery/status" && -r "$battery/capacity" ]] || continue
            read -r status < "$battery/status" || continue
            read -r capacity < "$battery/capacity" || continue
            if [[ "$status" == Discharging && "$capacity" =~ ^[0-9]+$ ]] && \
                (( capacity <= 8 )); then
                printf 'Connect AC power before changing critical-battery policy.\n' >&2
                exit 1
            fi
        done
        [[ ! -e "$BACKUP_DIR" ]] || {
            printf 'Refusing to overwrite existing backup: %s\n' "$BACKUP_DIR" >&2
            exit 1
        }
        mkdir -p -- "$BACKUP_DIR"
        cp --archive -- "$UPOWER_CONFIG" "$BACKUP_DIR/UPower.conf"
        APPLY_STARTED=true
        set_value UsePercentageForPolicy true
        set_value PercentageLow 15.0
        set_value PercentageCritical 8.0
        set_value PercentageAction 5.0
        set_value CriticalPowerAction Hibernate
        systemctl restart upower.service
        APPLY_STARTED=false
        printf 'Critical-battery hibernation policy applied.\n'
        show_status
        ;;
    rollback)
        require_root
        [[ -f "$BACKUP_DIR/UPower.conf" ]] || {
            printf 'Backup not found: %s/UPower.conf\n' "$BACKUP_DIR" >&2
            exit 1
        }
        cp --archive -- "$BACKUP_DIR/UPower.conf" "$UPOWER_CONFIG"
        systemctl restart upower.service
        printf 'Critical-battery policy rolled back.\n'
        show_status
        ;;
    *)
        printf 'Usage: %s status|apply|rollback\n' "$0" >&2
        exit 2
        ;;
esac
