#!/usr/bin/env bash

set -Eeuo pipefail

ACTION=${1:-status}
TLP_CONFIG=/etc/tlp.conf
SERVICE_FILE=/etc/systemd/system/battery-mode.service
ROOT_HELPER=/usr/lib/kanso/libexec/battery-mode-root
LEGACY_SERVICE_FILE=/etc/systemd/system/zen-charge-mode.service
LEGACY_ROOT_HELPER=/usr/local/libexec/zen-charge-mode-root
BACKUP_DIR=/var/lib/kanso/battery-mode
TLP=/usr/bin/tlp
SYSTEMCTL=/usr/bin/systemctl
SETUP_DIR=$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
ROOT_HELPER_SOURCE=$SETUP_DIR/battery_mode_root.sh

APPLY_STARTED=0
SERVICE_WAS_ENABLED=0
LEGACY_SERVICE_WAS_ENABLED=0
TMP_FILE=
OLD_START=
OLD_STOP=
OLD_CONSERVATION=
CAPABILITY=
CAP_MODE=
BATTERY=BAT0
CONSERVATION_PATH=

require_root() {
    if (( EUID != 0 )); then
        printf 'Run this command with sudo.\n' >&2
        exit 1
    fi
}

target_user() {
    local user=${SUDO_USER:-}
    if [[ -z "$user" && "${PKEXEC_UID:-}" =~ ^[0-9]+$ ]]; then
        user=$(getent passwd "$PKEXEC_UID" | cut -d: -f1)
    fi

    if [[ -z "$user" || "$user" == root || ! "$user" =~ ^[a-z_][a-z0-9_-]*$ ]]; then
        printf 'Run it as the desktop user, for example: sudo %s apply\n' "$0" >&2
        exit 1
    fi
    printf '%s\n' "$user"
}

read_sysfs_threshold() {
    local preferred=$1 fallback=$2 path value

    for path in "/sys/class/power_supply/$BATTERY/$preferred" "/sys/class/power_supply/$BATTERY/$fallback"; do
        [[ -r "$path" ]] || continue
        read -r value < "$path" || continue
        [[ "$value" =~ ^[0-9]+$ ]] || continue
        printf '%s\n' "$value"
        return 0
    done

    printf 'unavailable\n'
}

write_sysfs_stop() {
    local stop=$1 path
    for path in "/sys/class/power_supply/$BATTERY/charge_control_end_threshold" "/sys/class/power_supply/$BATTERY/charge_stop_threshold"; do
        [[ -w "$path" ]] || continue
        printf '%s\n' "$stop" > "$path"
        return $?
    done
    return 1
}

write_sysfs_start_stop() {
    local start=$1 stop=$2 start_file= stop_file= current_stop path
    for path in "/sys/class/power_supply/$BATTERY/charge_control_end_threshold" "/sys/class/power_supply/$BATTERY/charge_stop_threshold"; do
        [[ -w "$path" ]] && { stop_file=$path; break; }
    done
    for path in "/sys/class/power_supply/$BATTERY/charge_control_start_threshold" "/sys/class/power_supply/$BATTERY/charge_start_threshold"; do
        [[ -w "$path" ]] && { start_file=$path; break; }
    done
    [[ -n "$start_file" && -n "$stop_file" ]] || return 1
    current_stop=$(read_sysfs_threshold charge_control_end_threshold charge_stop_threshold)
    [[ "$current_stop" =~ ^[0-9]+$ ]] || current_stop=100
    if (( start >= current_stop )); then
        printf '%s\n' "$stop" > "$stop_file" && printf '%s\n' "$start" > "$start_file"
    else
        printf '%s\n' "$start" > "$start_file" && printf '%s\n' "$stop" > "$stop_file"
    fi
}

restore_start_stop() {
    local start=$1 stop=$2
    if [[ -x "$TLP" && "$BATTERY" =~ ^BAT[0-9]+$ ]]; then
        "$TLP" setcharge "$start" "$stop" "$BATTERY" && return 0
    fi
    write_sysfs_start_stop "$start" "$stop"
}

config_value() {
    local key=$1 file=${2:-$TLP_CONFIG}
    awk -F= -v key="$key" '$1 == key { print $2; exit }' "$file" 2>/dev/null || true
}

status() {
    CAPABILITY=$(bash "$ROOT_HELPER_SOURCE" --detect-capability 2>/dev/null || printf 'none:')
    CAP_MODE=${CAPABILITY%%:*}
    if [[ "$CAP_MODE" == start_end || "$CAP_MODE" == end_only ]]; then
        BATTERY=${CAPABILITY#*:}
    elif [[ "$CAP_MODE" == conservation ]]; then
        CONSERVATION_PATH=${CAPABILITY#*:}
    fi
    printf 'Charge capability: %s (%s)\n' "${CAP_MODE:-none}" "${BATTERY:-${CONSERVATION_PATH:-none}}"
    printf 'TLP config: %s\n' "$TLP_CONFIG"
    if [[ -r "$TLP_CONFIG" && ( "$CAP_MODE" == start_end || "$CAP_MODE" == end_only ) ]]; then
        printf '  START_CHARGE_THRESH_%s=%s\n' "$BATTERY" "$(config_value "START_CHARGE_THRESH_$BATTERY")"
        printf '  STOP_CHARGE_THRESH_%s=%s\n' "$BATTERY" "$(config_value "STOP_CHARGE_THRESH_$BATTERY")"
        printf '  RESTORE_THRESHOLDS_ON_BAT=%s\n' "$(config_value RESTORE_THRESHOLDS_ON_BAT)"
    else
        printf '  not used\n'
    fi
    if [[ "$CAP_MODE" == conservation && -r "$CONSERVATION_PATH" ]]; then
        printf 'Live conservation_mode: %s\n' "$(cat "$CONSERVATION_PATH")"
    else
        printf 'Live %s thresholds: start=%s stop=%s\n' "$BATTERY" \
            "$(read_sysfs_threshold charge_control_start_threshold charge_start_threshold)" \
            "$(read_sysfs_threshold charge_control_end_threshold charge_stop_threshold)"
    fi

    if "$SYSTEMCTL" is-enabled --quiet tuned-ppd.service; then
        printf 'power profile daemon: tuned-ppd (enabled)\n'
    elif "$SYSTEMCTL" is-enabled --quiet power-profiles-daemon.service; then
        printf 'power profile daemon: power-profiles-daemon (enabled)\n'
    else
        printf 'power profile daemon: not enabled\n'
    fi
    if "$SYSTEMCTL" is-enabled --quiet tlp.service; then
        printf 'tlp.service: enabled (disable it before applying this setup)\n'
    else
        printf 'tlp.service: disabled\n'
    fi
    if [[ -e "$SERVICE_FILE" ]]; then
        printf 'battery-mode.service: installed\n'
        if "$SYSTEMCTL" is-enabled --quiet battery-mode.service; then
            printf 'battery-mode.service: enabled\n'
        else
            printf 'battery-mode.service: not enabled\n'
        fi
    else
        printf 'battery-mode.service: not installed\n'
    fi
    if [[ -e "$LEGACY_SERVICE_FILE" ]]; then
        printf 'legacy zen-charge-mode.service: present (migration pending)\n'
    else
        printf 'legacy zen-charge-mode.service: absent\n'
    fi
}

set_tlp_value() {
    local key=$1 value=$2

    if grep -qE "^${key}=" "$TLP_CONFIG"; then
        sed -E -i "s|^${key}=.*|${key}=${value}|" "$TLP_CONFIG"
    else
        printf '%s=%s\n' "$key" "$value" >> "$TLP_CONFIG"
    fi
}

backup_file() {
    local source=$1 destination=$2

    [[ -e "$destination" || -e "$destination.absent" ]] && return 0
    if [[ -e "$source" ]]; then
        cp --archive -- "$source" "$destination"
    else
        : > "$destination.absent"
    fi
}

restore_file() {
    local destination=$1 source=$2

    if [[ -e "$source.absent" ]]; then
        rm -f -- "$destination"
    elif [[ -e "$source" ]]; then
        install -d -m 0755 "$(dirname -- "$destination")"
        cp --archive -- "$source" "$destination"
    fi
}

backup_legacy_state() {
    if [[ ! -e "$BACKUP_DIR/zen-charge-mode.service.enabled" &&
        ! -e "$BACKUP_DIR/zen-charge-mode.service.disabled" ]]; then
        if "$SYSTEMCTL" is-enabled --quiet zen-charge-mode.service; then
            LEGACY_SERVICE_WAS_ENABLED=1
            : > "$BACKUP_DIR/zen-charge-mode.service.enabled"
        else
            : > "$BACKUP_DIR/zen-charge-mode.service.disabled"
        fi
    elif [[ -e "$BACKUP_DIR/zen-charge-mode.service.enabled" ]]; then
        LEGACY_SERVICE_WAS_ENABLED=1
    fi
    backup_file "$LEGACY_SERVICE_FILE" "$BACKUP_DIR/zen-charge-mode.service"
    backup_file "$LEGACY_ROOT_HELPER" "$BACKUP_DIR/zen-charge-mode-root"
}

restore_legacy_state() {
    restore_file "$LEGACY_SERVICE_FILE" "$BACKUP_DIR/zen-charge-mode.service"
    restore_file "$LEGACY_ROOT_HELPER" "$BACKUP_DIR/zen-charge-mode-root"
    if [[ -e "$BACKUP_DIR/zen-charge-mode.service.enabled" ]]; then
        "$SYSTEMCTL" enable --now zen-charge-mode.service >/dev/null 2>&1 || true
    else
        "$SYSTEMCTL" disable --now zen-charge-mode.service >/dev/null 2>&1 || true
    fi
}

remove_legacy_service() {
    "$SYSTEMCTL" disable --now zen-charge-mode.service >/dev/null 2>&1 || true
    if "$SYSTEMCTL" is-enabled --quiet zen-charge-mode.service; then
        printf 'Could not disable the legacy zen-charge-mode.service.\n' >&2
        return 1
    fi
    rm -f -- "$LEGACY_SERVICE_FILE" "$LEGACY_ROOT_HELPER"
}

restore_backup() {
    restore_file "$TLP_CONFIG" "$BACKUP_DIR/tlp.conf"

    if [[ -e "$BACKUP_DIR/battery-mode.service" ]]; then
        install -m 0644 "$BACKUP_DIR/battery-mode.service" "$SERVICE_FILE"
    else
        rm -f -- "$SERVICE_FILE"
    fi

    if [[ -e "$BACKUP_DIR/battery-mode-root" ]]; then
        install -m 0755 "$BACKUP_DIR/battery-mode-root" "$ROOT_HELPER"
    else
        rm -f -- "$ROOT_HELPER"
    fi
    restore_legacy_state
}

apply_error() {
    local status=$?
    trap - ERR EXIT

    if (( APPLY_STARTED == 1 )); then
        [[ -z "$TMP_FILE" ]] || rm -f -- "$TMP_FILE"
        "$SYSTEMCTL" disable --now battery-mode.service >/dev/null 2>&1 || true
        restore_backup || true
        "$SYSTEMCTL" daemon-reload >/dev/null 2>&1 || true
        if (( SERVICE_WAS_ENABLED == 1 )); then
            "$SYSTEMCTL" enable --now battery-mode.service
            "$SYSTEMCTL" restart battery-mode.service >/dev/null 2>&1 || true
        fi
        if (( LEGACY_SERVICE_WAS_ENABLED == 1 )); then
            "$SYSTEMCTL" enable --now zen-charge-mode.service >/dev/null 2>&1 || true
        fi
        if [[ "$CAP_MODE" == start_end && "$OLD_START" =~ ^[0-9]+$ && "$OLD_STOP" =~ ^[0-9]+$ ]]; then
            restore_start_stop "$OLD_START" "$OLD_STOP" >/dev/null 2>&1 || true
        elif [[ "$CAP_MODE" == end_only && "$OLD_STOP" =~ ^[0-9]+$ ]]; then
            write_sysfs_stop "$OLD_STOP" >/dev/null 2>&1 || true
        elif [[ "$CAP_MODE" == conservation && -n "$OLD_CONSERVATION" && -w "$CONSERVATION_PATH" ]]; then
            printf '%s\n' "$OLD_CONSERVATION" > "$CONSERVATION_PATH" 2>/dev/null || true
        fi
        printf 'Battery-mode setup failed; previous configuration, helper, service, and live thresholds were restored.\n' >&2
    fi
    exit "$status"
}

apply() {
    local user=$1 user_uid use_tlp=0

    [[ -x "$SYSTEMCTL" ]] || { printf 'systemctl is not available.\n' >&2; exit 1; }
    [[ -x "$ROOT_HELPER_SOURCE" ]] || { printf '%s is missing or not executable.\n' "$ROOT_HELPER_SOURCE" >&2; exit 1; }

    if "$SYSTEMCTL" is-enabled --quiet tlp.service; then
        printf 'Refusing to apply while tlp.service is enabled. Disable it first:\n' >&2
        printf '  sudo systemctl disable --now tlp.service\n' >&2
        exit 1
    fi
    if "$SYSTEMCTL" is-enabled --quiet battery-mode.service; then
        SERVICE_WAS_ENABLED=1
    fi
    if "$SYSTEMCTL" is-enabled --quiet zen-charge-mode.service; then
        LEGACY_SERVICE_WAS_ENABLED=1
    fi

    user_uid=$(id -u "$user")
    [[ "$user_uid" =~ ^[0-9]+$ ]] || { printf 'Could not resolve UID for %s.\n' "$user" >&2; exit 1; }

    CAPABILITY=$(bash "$ROOT_HELPER_SOURCE" --detect-capability) || {
        printf 'No supported battery charge controller is available.\n' >&2
        exit 1
    }
    CAP_MODE=${CAPABILITY%%:*}
    if [[ "$CAP_MODE" == start_end || "$CAP_MODE" == end_only ]]; then
        BATTERY=${CAPABILITY#*:}
    elif [[ "$CAP_MODE" == conservation ]]; then
        CONSERVATION_PATH=${CAPABILITY#*:}
    fi

    if [[ "$CAP_MODE" == start_end ]]; then
        OLD_START=$(read_sysfs_threshold charge_control_start_threshold charge_start_threshold)
        OLD_STOP=$(read_sysfs_threshold charge_control_end_threshold charge_stop_threshold)
        [[ "$OLD_START" =~ ^[0-9]+$ && "$OLD_STOP" =~ ^[0-9]+$ ]] || {
            printf 'Cannot preserve the current charge thresholds; setup was not changed.\n' >&2
            exit 1
        }
        if [[ -x "$TLP" && -f "$TLP_CONFIG" && "$BATTERY" =~ ^BAT[0-9]+$ ]]; then
            use_tlp=1
        fi
    elif [[ "$CAP_MODE" == end_only ]]; then
        OLD_STOP=$(read_sysfs_threshold charge_control_end_threshold charge_stop_threshold)
        [[ "$OLD_STOP" =~ ^[0-9]+$ ]] || {
            printf 'Cannot preserve the current charge stop threshold; setup was not changed.\n' >&2
            exit 1
        }
    elif [[ "$CAP_MODE" == conservation ]]; then
        OLD_CONSERVATION=$(cat "$CONSERVATION_PATH" 2>/dev/null || printf '0')
    fi

    install -d -m 0750 "$BACKUP_DIR"
    backup_file "$TLP_CONFIG" "$BACKUP_DIR/tlp.conf"
    backup_file "$SERVICE_FILE" "$BACKUP_DIR/battery-mode.service"
    backup_file "$ROOT_HELPER" "$BACKUP_DIR/battery-mode-root"
    backup_legacy_state

    APPLY_STARTED=1
    trap apply_error ERR

    if [[ "$CAP_MODE" == start_end && ! -e "$BACKUP_DIR/thresholds-$BATTERY" ]]; then
        printf '%s %s\n' "$OLD_START" "$OLD_STOP" > "$BACKUP_DIR/thresholds-$BATTERY"
    elif [[ "$CAP_MODE" == end_only && ! -e "$BACKUP_DIR/threshold-end-$BATTERY" ]]; then
        printf '%s\n' "$OLD_STOP" > "$BACKUP_DIR/threshold-end-$BATTERY"
    elif [[ "$CAP_MODE" == conservation && ! -e "$BACKUP_DIR/conservation-mode" ]]; then
        printf '%s\n' "$OLD_CONSERVATION" > "$BACKUP_DIR/conservation-mode"
    fi

    if (( use_tlp == 1 )); then
        set_tlp_value "START_CHARGE_THRESH_$BATTERY" 40
        set_tlp_value "STOP_CHARGE_THRESH_$BATTERY" 85
        set_tlp_value RESTORE_THRESHOLDS_ON_BAT 1
    fi

    install -d -m 0755 /usr/lib/kanso/libexec
    install -m 0755 "$ROOT_HELPER_SOURCE" "$ROOT_HELPER"
    remove_legacy_service

    TMP_FILE=$(mktemp /tmp/battery-mode.service.XXXXXX)
    trap 'rm -f -- "$TMP_FILE"' EXIT
    cat > "$TMP_FILE" <<EOF
[Unit]
Description=Battery charge threshold controller
After=local-fs.target

[Service]
Type=simple
Environment=KANSO_BATTERY_ROOT_EVENT_WAIT=1
ExecStart=/usr/lib/kanso/libexec/battery-mode-root --state-file /run/user/$user_uid/battery-mode.state
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
EOF
    chmod 0644 "$TMP_FILE"
    install -m 0644 "$TMP_FILE" "$SERVICE_FILE"
    rm -f -- "$TMP_FILE"
    TMP_FILE=
    trap - EXIT

    if (( use_tlp == 1 )); then
        "$TLP" setcharge 40 85 "$BATTERY"
        if [[ "$(read_sysfs_threshold charge_control_start_threshold charge_start_threshold)" != 40 || \
            "$(read_sysfs_threshold charge_control_end_threshold charge_stop_threshold)" != 85 ]]; then
            printf 'TLP did not report the requested 40/85 thresholds after applying them.\n' >&2
            return 1
        fi
    elif [[ "$CAP_MODE" == start_end ]]; then
        printf '85\n' > "/sys/class/power_supply/$BATTERY/charge_control_end_threshold" 2>/dev/null || \
            printf '85\n' > "/sys/class/power_supply/$BATTERY/charge_stop_threshold"
        printf '40\n' > "/sys/class/power_supply/$BATTERY/charge_control_start_threshold" 2>/dev/null || \
            printf '40\n' > "/sys/class/power_supply/$BATTERY/charge_start_threshold"
    elif [[ "$CAP_MODE" == end_only ]]; then
        write_sysfs_stop 85
        if [[ "$(read_sysfs_threshold charge_control_end_threshold charge_stop_threshold)" != 85 ]]; then
            printf 'Battery did not report the requested 85%% charge limit.\n' >&2
            return 1
        fi
    elif [[ "$CAP_MODE" == conservation ]]; then
        printf '1\n' > "$CONSERVATION_PATH"
    fi

    "$SYSTEMCTL" daemon-reload
    "$SYSTEMCTL" enable --now battery-mode.service
    "$SYSTEMCTL" restart battery-mode.service

    trap - ERR
    APPLY_STARTED=0
    printf 'Applied Kanso battery charge control (%s).\n' "$CAPABILITY"
    printf 'Installed and started event-driven battery-mode.service.\n'
    printf 'Power profile daemon remains enabled; tlp.service remains disabled.\n'
}

rollback() {
    local old_start old_stop old_cons

    [[ -d "$BACKUP_DIR" ]] || { printf 'No battery-mode backup exists.\n' >&2; exit 1; }
    "$SYSTEMCTL" disable --now battery-mode.service >/dev/null 2>&1 || true
    restore_backup
    "$SYSTEMCTL" daemon-reload

    # Restore every battery that has a thresholds backup (BAT0, BAT1, BATC,
    # ...), plus the legacy BAT0/BAT1 TLP-config names for older backups.
    rollback_batteries=(BAT0 BAT1)
    for backup in "$BACKUP_DIR"/thresholds-*; do
        [[ -r "$backup" ]] || continue
        name=${backup##*thresholds-}
        [[ "$name" == BAT0 || "$name" == BAT1 ]] && continue
        rollback_batteries+=("$name")
    done
    for BATTERY in "${rollback_batteries[@]}"; do
        old_start=
        old_stop=
        if [[ -f "$BACKUP_DIR/tlp.conf" ]]; then
            old_start=$(config_value "START_CHARGE_THRESH_$BATTERY" "$BACKUP_DIR/tlp.conf")
            old_stop=$(config_value "STOP_CHARGE_THRESH_$BATTERY" "$BACKUP_DIR/tlp.conf")
        fi
        if [[ -r "$BACKUP_DIR/thresholds-$BATTERY" ]]; then
            read -r old_start old_stop < "$BACKUP_DIR/thresholds-$BATTERY" || true
        fi
        if [[ "$old_start" =~ ^[0-9]+$ && "$old_stop" =~ ^[0-9]+$ ]]; then
            restore_start_stop "$old_start" "$old_stop" || true
        fi
    done

    for end_backup in "$BACKUP_DIR"/threshold-end-*; do
        [[ -r "$end_backup" ]] || continue
        BATTERY=${end_backup##*threshold-end-}
        read -r old_stop < "$end_backup" || continue
        [[ "$old_stop" =~ ^[0-9]+$ ]] && write_sysfs_stop "$old_stop" || true
    done

    if [[ -r "$BACKUP_DIR/conservation-mode" ]]; then
        read -r old_cons < "$BACKUP_DIR/conservation-mode" || true
        CONSERVATION_PATH=$(bash "$ROOT_HELPER_SOURCE" --detect-capability 2>/dev/null | sed -n 's/^conservation://p')
        if [[ -n "$CONSERVATION_PATH" && -w "$CONSERVATION_PATH" && "$old_cons" =~ ^[01]$ ]]; then
            printf '%s\n' "$old_cons" > "$CONSERVATION_PATH" || true
        fi
    fi

    printf 'Restored previous battery-mode service and charge threshold state.\n'
}

require_root
case "$ACTION" in
    status) status ;;
    apply) apply "$(target_user)" ;;
    rollback) rollback ;;
    *) printf 'Usage: %s status|apply|rollback\n' "$0" >&2; exit 2 ;;
esac
