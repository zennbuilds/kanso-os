#!/usr/bin/env bash

set -u

TLP=/usr/bin/tlp
STATE_FILE=
POWER_SUPPLY_ROOT=/sys/class/power_supply
IDEAPAD_DRIVER_ROOT=/sys/bus/platform/drivers/ideapad_acpi

# Battery discovery v1 (extended v2): prefers BAT0/BAT1, then discovers any
# system battery supporting start+end, end-only, or IdeaPad conservation_mode.
is_system_battery() {
    local path=$1 type scope present
    [[ -d "$path" && -r "$path/type" ]] || return 1
    read -r type < "$path/type" || return 1
    [[ "$type" == Battery ]] || return 1
    if [[ -r "$path/present" ]]; then
        read -r present < "$path/present" || return 1
        [[ "$present" != 0 ]] || return 1
    fi
    scope=
    [[ ! -r "$path/scope" ]] || read -r scope < "$path/scope" || return 1
    [[ "$scope" != Device ]] || return 1
    return 0
}

find_conservation_path() {
    local root=${1:-$IDEAPAD_DRIVER_ROOT} entry
    [[ -d "$root" ]] || return 1
    for entry in "$root"/*; do
        [[ -r "$entry/conservation_mode" ]] || continue
        printf '%s\n' "$entry/conservation_mode"
        return 0
    done
    return 1
}

ordered_batteries() {
    local root=$1 name path
    for name in BAT0 BAT1; do
        [[ -d "$root/$name" ]] && printf '%s\n' "$name"
    done
    for path in "$root"/*; do
        [[ -d "$path" ]] || continue
        name=$(basename -- "$path")
        [[ "$name" == BAT0 || "$name" == BAT1 ]] && continue
        printf '%s\n' "$name"
    done
}

select_battery_mode() {
    local root=${1:-$POWER_SUPPLY_ROOT} name path conservation
    local -a batteries=()
    mapfile -t batteries < <(ordered_batteries "$root")
    # Pass 1: full start + end thresholds (ThinkPad, etc.).
    for name in "${batteries[@]}"; do
        [[ -n "$name" ]] || continue
        path=$root/$name
        is_system_battery "$path" || continue
        [[ -r "$path/charge_control_start_threshold" || -r "$path/charge_start_threshold" ]] || continue
        [[ -r "$path/charge_control_end_threshold" || -r "$path/charge_stop_threshold" ]] || continue
        printf 'start_end:%s\n' "$name"
        return 0
    done

    # Pass 2: end-only threshold (ASUS, Framework, MSI, Acer, Dell, Samsung, etc.).
    for name in "${batteries[@]}"; do
        [[ -n "$name" ]] || continue
        path=$root/$name
        is_system_battery "$path" || continue
        [[ -r "$path/charge_control_end_threshold" || -r "$path/charge_stop_threshold" ]] || continue
        printf 'end_only:%s\n' "$name"
        return 0
    done

    # Pass 3: Lenovo IdeaPad / Legion conservation_mode.
    if conservation=$(find_conservation_path); then
        printf 'conservation:%s\n' "$conservation"
        return 0
    fi
    return 1
}

select_battery() {
    local detected
    detected=$(select_battery_mode "${1:-$POWER_SUPPLY_ROOT}") || return 1
    case "$detected" in
        start_end:*|end_only:*) printf '%s\n' "${detected#*:}"; return 0 ;;
        conservation:*) printf 'conservation\n'; return 0 ;;
    esac
    return 1
}

# Read-only discovery is also used by the unprivileged session controller.
if [[ ${1:-} == --detect-battery ]]; then
    (( $# <= 2 )) || exit 2
    select_battery "${2:-$POWER_SUPPLY_ROOT}"
    exit $?
fi
if [[ ${1:-} == --detect-capability ]]; then
    (( $# <= 2 )) || exit 2
    select_battery_mode "${2:-$POWER_SUPPLY_ROOT}"
    exit $?
fi

BATTERY=
CAP_MODE=
CONSERVATION_PATH=
INTERVAL=${DOTFILES_BATTERY_MODE_ROOT_INTERVAL:-2}
START_THRESHOLD=40

log_message() {
    logger -t battery-mode -- "$*" 2>/dev/null || true
}

threshold_path() {
    local preferred=$1 fallback=$2 path
    for path in \
        "$POWER_SUPPLY_ROOT/$BATTERY/$preferred" \
        "$POWER_SUPPLY_ROOT/$BATTERY/$fallback"; do
        [[ -e "$path" ]] || continue
        printf '%s\n' "$path"
        return 0
    done
    return 1
}

threshold_value() {
    local path value
    path=$(threshold_path "$1" "$2") || return 1
    [[ -r "$path" ]] || return 1
    read -r value < "$path" || return 1
    [[ "$value" =~ ^[0-9]+$ ]] || return 1
    printf '%s\n' "$value"
}

write_sysfs_thresholds() {
    local start=$1 stop=$2 start_file stop_file current_stop
    stop_file=$(threshold_path charge_control_end_threshold charge_stop_threshold) || return 1
    if [[ "$CAP_MODE" == end_only ]]; then
        printf '%s\n' "$stop" > "$stop_file"
        return $?
    fi
    start_file=$(threshold_path charge_control_start_threshold charge_start_threshold) || return 1
    current_stop=$(threshold_value charge_control_end_threshold charge_stop_threshold 2>/dev/null || printf '100')
    # Write in safe order so start never momentarily exceeds stop.
    if (( start >= current_stop )); then
        printf '%s\n' "$stop" > "$stop_file" || return 1
        printf '%s\n' "$start" > "$start_file" || return 1
    else
        printf '%s\n' "$start" > "$start_file" || return 1
        printf '%s\n' "$stop" > "$stop_file" || return 1
    fi
}

apply_mode() {
    local mode=$1 stop output start=$START_THRESHOLD

    case "$mode" in
        laptop) stop=85 ;;
        desk) stop=50 ;;
        emergency) return 0 ;;
        conservation:0)
            [[ -n "$CONSERVATION_PATH" && -w "$CONSERVATION_PATH" ]] || return 1
            printf '0\n' > "$CONSERVATION_PATH" && log_message "conservation_mode=0"
            return $?
            ;;
        conservation:1)
            [[ -n "$CONSERVATION_PATH" && -w "$CONSERVATION_PATH" ]] || return 1
            printf '1\n' > "$CONSERVATION_PATH" && log_message "conservation_mode=1"
            return $?
            ;;
        manual:*) IFS=: read -r _ start stop <<<"$mode" ;;
        *) return 1 ;;
    esac

    if [[ "$CAP_MODE" == conservation ]]; then
        [[ -n "$CONSERVATION_PATH" && -w "$CONSERVATION_PATH" ]] || return 1
        local val=1
        (( stop >= 95 )) && val=0
        printf '%s\n' "$val" > "$CONSERVATION_PATH" && log_message "conservation_mode=$val (from $mode)"
        return $?
    fi

    if [[ "$CAP_MODE" == start_end && -x "$TLP" && "$BATTERY" =~ ^BAT[0-9]+$ ]]; then
        if output=$("$TLP" setcharge "$start" "$stop" "$BATTERY" 2>&1); then
            log_message "applied $mode thresholds via tlp: start=$start stop=$stop ($BATTERY)"
            return 0
        fi
        log_message "tlp setcharge failed ($output); trying direct sysfs"
    fi

    if write_sysfs_thresholds "$start" "$stop" 2>/dev/null; then
        log_message "applied $mode thresholds via sysfs: start=$start stop=$stop ($BATTERY/$CAP_MODE)"
        return 0
    fi

    log_message "failed to apply $mode thresholds ($BATTERY/$CAP_MODE)"
    return 1
}

while [[ "$#" -gt 0 ]]; do
    case "$1" in
        --state-file)
            [[ "$#" -ge 2 ]] || { printf '%s requires a path\n' "$1" >&2; exit 2; }
            STATE_FILE=$2
            shift 2
            ;;
        *)
            printf 'Usage: %s --state-file PATH\n' "$0" >&2
            exit 2
            ;;
    esac
done

[[ -n "$STATE_FILE" ]] || { printf 'A state file is required.\n' >&2; exit 2; }
(( EUID == 0 )) || { printf 'This helper must run as root.\n' >&2; exit 1; }

previous_mode=
while :; do
    mode=laptop
    if [[ -r "$STATE_FILE" ]]; then
        requested_mode=
        read -r requested_mode < "$STATE_FILE" || true
        case "$requested_mode" in
            laptop|desk|emergency|conservation:0|conservation:1) mode=$requested_mode ;;
            manual:*)
                if [[ "$requested_mode" =~ ^manual:([0-9]{1,2}):([0-9]{2,3})$ ]] && (( BASH_REMATCH[1] >= 0 && BASH_REMATCH[2] >= 40 && BASH_REMATCH[2] <= 100 && BASH_REMATCH[1] < BASH_REMATCH[2] )); then
                    mode=$requested_mode
                fi
                ;;
        esac
    fi

    detected=$(select_battery_mode) || detected=
    CAP_MODE=${detected%%:*}
    BATTERY=
    CONSERVATION_PATH=
    if [[ "$CAP_MODE" == start_end || "$CAP_MODE" == end_only ]]; then
        BATTERY=${detected#*:}
    elif [[ "$CAP_MODE" == conservation ]]; then
        CONSERVATION_PATH=${detected#*:}
    fi

    if [[ -n "$detected" && "$mode" != emergency ]]; then
        if [[ "$CAP_MODE" == conservation ]]; then
            cur_cons=$(cat "$CONSERVATION_PATH" 2>/dev/null || true)
            target_cons=1
            if [[ "$mode" == conservation:0 ]]; then
                target_cons=0
            elif [[ "$mode" == manual:* ]]; then
                IFS=: read -r _ _ stop <<<"$mode"
                (( stop >= 95 )) && target_cons=0
            fi
            if [[ "$cur_cons" != "$target_cons" ]]; then
                apply_mode "$mode" || true
            fi
        else
            start=$(threshold_value charge_control_start_threshold charge_start_threshold 2>/dev/null || true)
            current_stop=$(threshold_value charge_control_end_threshold charge_stop_threshold 2>/dev/null || true)
            target_start=$START_THRESHOLD
            if [[ "$mode" == manual:* ]]; then
                IFS=: read -r _ target_start stop <<<"$mode"
            elif [[ "$mode" == desk ]]; then
                stop=50
            else
                stop=85
            fi
            if [[ "$CAP_MODE" == end_only ]]; then
                if [[ "$current_stop" != "$stop" ]]; then
                    apply_mode "$mode" || true
                fi
            elif [[ "$start" != "$target_start" || "$current_stop" != "$stop" ]]; then
                apply_mode "$mode" || true
            fi
        fi
    fi

    if [[ "$mode" != "$previous_mode" ]]; then
        log_message "state is $mode (source: $STATE_FILE)"
        previous_mode=$mode
    fi
    if [[ "${KANSO_BATTERY_ROOT_EVENT_WAIT:-0}" == 1 ]] && command -v inotifywait >/dev/null 2>&1 && [[ -d "$(dirname -- "$STATE_FILE")" ]]; then
        inotifywait -qq -t 60 -e close_write,moved_to,create "$(dirname -- "$STATE_FILE")" 2>/dev/null || true
    else
        sleep "$INTERVAL"
    fi
done
