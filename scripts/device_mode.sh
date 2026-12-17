#!/usr/bin/env bash

set -u

POWER_SUPPLY_ROOT=${DOTFILES_POWER_SUPPLY_ROOT:-/sys/class/power_supply}

EMERGENCY_PERCENT=${DOTFILES_EMERGENCY_PERCENT:-15}

charger_connected() {
    local supply type online

    for supply in "$POWER_SUPPLY_ROOT"/*; do
        [[ -d "$supply" ]] || continue
        [[ -r "$supply/type" && -r "$supply/online" ]] || continue

        read -r type < "$supply/type" || continue
        [[ "$type" == Battery ]] && continue
        read -r online < "$supply/online" || continue
        [[ "$online" == 1 ]] && return 0
    done

    return 1
}

battery_capacity() {
    local battery type scope present capacity

    for battery in "$POWER_SUPPLY_ROOT"/*; do
        [[ -d "$battery" && -r "$battery/capacity" ]] || continue
        if [[ -r "$battery/type" ]]; then
            read -r type < "$battery/type" || continue
            [[ "$type" == Battery ]] || continue
        elif [[ "$(basename -- "$battery")" != BAT* ]]; then
            continue
        fi
        if [[ -r "$battery/scope" ]]; then
            read -r scope < "$battery/scope" || continue
            [[ "$scope" != Device ]] || continue
        fi
        if [[ -r "$battery/present" ]]; then
            read -r present < "$battery/present" || continue
            [[ "$present" != 0 ]] || continue
        fi
        read -r capacity < "$battery/capacity" || continue
        [[ "$capacity" =~ ^[0-9]+$ ]] || continue
        printf '%s\n' "$capacity"
        return 0
    done

    return 1
}

battery_emergency() {
    local battery type scope status capacity

    charger_connected && return 1

    for battery in "$POWER_SUPPLY_ROOT"/*; do
        [[ -d "$battery" && -r "$battery/status" && -r "$battery/capacity" ]] || continue
        if [[ -r "$battery/type" ]]; then
            read -r type < "$battery/type" || continue
            [[ "$type" == Battery ]] || continue
        elif [[ "$(basename -- "$battery")" != BAT* ]]; then
            continue
        fi
        if [[ -r "$battery/scope" ]]; then
            read -r scope < "$battery/scope" || continue
            [[ "$scope" != Device ]] || continue
        fi
        read -r status < "$battery/status" || continue
        read -r capacity < "$battery/capacity" || continue
        if [[ "$status" == Discharging && "$capacity" =~ ^[0-9]+$ ]] && \
            (( capacity <= EMERGENCY_PERCENT )); then
            return 0
        fi
    done

    return 1
}

external_monitor_active() {
    local monitors

    command -v hyprctl >/dev/null 2>&1 || return 1
    command -v jq >/dev/null 2>&1 || return 1

    monitors=$(hyprctl monitors -j 2>/dev/null || true)
    [[ -n "$monitors" ]] || return 1
    jq -e 'any(.[]; (.disabled != true) and ((.name // "") | test("^(eDP-|LVDS-|DSI-|HEADLESS|WL-|X11-)") | not))' \
        >/dev/null 2>&1 <<<"$monitors"
}

device_mode_auto() {
    if battery_emergency; then
        printf 'emergency\n'
    elif external_monitor_active; then
        printf 'desk\n'
    else
        printf 'laptop\n'
    fi
}

device_charge_request() {
    local smart=$1 limit=$2
    if battery_emergency; then
        printf 'emergency\n'
        return
    fi
    if [[ "$smart" != false ]]; then
        if external_monitor_active; then
            printf 'manual:40:50\n'
        else
            printf 'manual:40:85\n'
        fi
        return
    fi
    if [[ ! "$limit" =~ ^[1-9][0-9]{1,2}$ ]] || (( limit < 40 || limit > 100 )); then
        limit=100
    fi
    printf 'manual:%s:%s\n' "$(( limit - 5 ))" "$limit"
}

device_saved_charge_request() {
    local preferences=$1 smart=true limit=100
    if [[ -r "$preferences" ]]; then
        read -r smart limit < <(jq -r '[if .charging.smart == false then false else true end, (.charging.limit // 100)] | @tsv' "$preferences" 2>/dev/null || printf 'true\t100\n')
    fi
    device_charge_request "$smart" "$limit"
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    case "${1:-current}" in
        current|auto)
            device_mode_auto
            ;;
        request)
            if (( $# == 3 )); then
                device_charge_request "$2" "$3"
            else
                script_dir=$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
                if [[ -f "$script_dir/../settings/preferences.json" ]]; then
                    pref_file="$script_dir/../settings/preferences.json"
                elif [[ -f "${XDG_CONFIG_HOME:-$HOME/.config}/kanso/preferences.json" ]]; then
                    pref_file="${XDG_CONFIG_HOME:-$HOME/.config}/kanso/preferences.json"
                elif [[ -f "/usr/share/kanso/settings/defaults.json" ]]; then
                    pref_file="/usr/share/kanso/settings/defaults.json"
                else
                    pref_file="$script_dir/../settings/preferences.json"
                fi
                device_saved_charge_request "$pref_file"
            fi
            ;;
        emergency)
            if battery_emergency; then
                printf 'yes\n'
            else
                printf 'no\n'
            fi
            ;;
        charger)
            if charger_connected; then
                printf 'yes\n'
            else
                printf 'no\n'
            fi
            ;;
        capacity)
            battery_capacity || exit 1
            ;;
        *)
            printf 'Usage: %s [current|auto|request [smart limit]|emergency|charger|capacity]\n' "$0" >&2
            exit 2
            ;;
    esac
fi
