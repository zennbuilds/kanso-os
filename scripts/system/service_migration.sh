#!/usr/bin/env bash

set -Eeuo pipefail

ACTION=${1:-status}

require_root() {
    (( EUID == 0 )) || {
        printf 'Run this action with sudo.\n' >&2
        exit 1
    }
}

disable_units() {
    local unit
    # A removed package can leave its service loaded until the next reboot.
    # Stop the complete group as one systemd transaction so socket activation
    # cannot restart a service while its sibling sockets are being stopped.
    systemctl stop "$@" 2>/dev/null || true
    for unit in "$@"; do
        systemctl disable "$unit" 2>/dev/null || true
    done
}

verify_disabled() {
    local unit=$1 enablement
    if systemctl is-active --quiet "$unit"; then
        printf 'Failed to stop %s.\n' "$unit" >&2
        return 1
    fi
    enablement=$(systemctl is-enabled "$unit" 2>/dev/null || true)
    if [[ "$enablement" == enabled || "$enablement" == enabled-runtime ]]; then
        printf 'Failed to disable %s.\n' "$unit" >&2
        return 1
    fi
}

show_status() {
    systemctl is-enabled NetworkManager.service systemd-networkd.service \
        systemd-networkd.socket systemd-networkd-varlink.socket \
        systemd-networkd-varlink-metrics.socket \
        systemd-networkd-resolve-hook.socket thermald.service vpnagentd.service \
        libvirtd.service libvirtd.socket paccache.timer 2>&1 || true
    printf '\n'
    systemctl is-active NetworkManager.service systemd-networkd.service \
        systemd-networkd.socket systemd-networkd-varlink.socket \
        systemd-networkd-varlink-metrics.socket \
        systemd-networkd-resolve-hook.socket thermald.service vpnagentd.service \
        libvirtd.service libvirtd.socket paccache.timer 2>&1 || true
}

case "$ACTION" in
    status)
        show_status
        ;;
    apply)
        require_root
        systemctl is-active --quiet NetworkManager.service || {
            printf 'Refusing to disable networkd while NetworkManager is inactive.\n' >&2
            exit 1
        }
        units=(
            systemd-networkd.socket
            systemd-networkd-varlink.socket
            systemd-networkd-varlink-metrics.socket
            systemd-networkd-resolve-hook.socket
            systemd-networkd-wait-online.service
            systemd-networkd-persistent-storage.service
            systemd-networkd.service
            vpnagentd.service
            libvirtd.service libvirtd-admin.socket libvirtd-ro.socket libvirtd.socket
            virtlockd-admin.socket virtlockd.socket
            virtlogd-admin.socket virtlogd.socket
        )
        if ! grep -qi 'GenuineIntel' /proc/cpuinfo 2>/dev/null; then
            units+=(thermald.service)
        fi
        disable_units "${units[@]}"
        systemctl enable --now paccache.timer
        for unit in "${units[@]}"; do
            verify_disabled "$unit"
        done
        systemctl is-enabled --quiet paccache.timer
        systemctl is-active --quiet paccache.timer
        show_status
        ;;
    rollback)
        require_root
        systemctl disable --now paccache.timer
        systemctl enable --now systemd-networkd.service systemd-networkd.socket
        systemctl enable thermald.service
        systemctl enable --now vpnagentd.service
        systemctl enable --now \
            libvirtd.service libvirtd-admin.socket libvirtd-ro.socket libvirtd.socket \
            virtlockd-admin.socket virtlockd.socket \
            virtlogd-admin.socket virtlogd.socket
        show_status
        ;;
    *)
        printf 'Usage: %s status|apply|rollback\n' "$0" >&2
        exit 2
        ;;
esac
