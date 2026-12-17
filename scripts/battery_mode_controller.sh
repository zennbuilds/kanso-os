#!/usr/bin/env bash

set -u

SCRIPT_DIR=$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=/dev/null
source "$SCRIPT_DIR/device_mode.sh"

INTERVAL=${DOTFILES_BATTERY_MODE_INTERVAL:-15}
BATTERY_PATH=${DOTFILES_BATTERY_PATH:-}
CAP_MODE=none
BATTERY_ROOT_HELPER="$SCRIPT_DIR/system/battery_mode_root.sh"
[[ -f "$BATTERY_ROOT_HELPER" ]] || BATTERY_ROOT_HELPER="/usr/lib/kanso/libexec/battery_mode_root.sh"
if [[ -z "$BATTERY_PATH" && -f "$BATTERY_ROOT_HELPER" ]]; then
    cap=$(bash "$BATTERY_ROOT_HELPER" --detect-capability "$POWER_SUPPLY_ROOT" 2>/dev/null || true)
    CAP_MODE=${cap%%:*}
    if [[ "$CAP_MODE" == start_end || "$CAP_MODE" == end_only ]]; then
        BATTERY_PATH=$POWER_SUPPLY_ROOT/${cap#*:}
    fi
fi
# Discover a system battery of any name (BAT0, BAT1, BATC, BATT, CMB0, ...).
# Desktops with no battery leave this empty and exit cleanly at the capacity check.
if [[ -z "$BATTERY_PATH" ]]; then
    for candidate in BAT0 BAT1 BAT2 BAT3; do
        [[ -d "$POWER_SUPPLY_ROOT/$candidate" ]] && BATTERY_PATH="$POWER_SUPPLY_ROOT/$candidate" && break
    done
fi
if [[ -z "$BATTERY_PATH" ]]; then
    for candidate in "$POWER_SUPPLY_ROOT"/BAT* "$POWER_SUPPLY_ROOT"/BATT*; do
        [[ -d "$candidate" ]] && BATTERY_PATH="$candidate" && break
    done
fi
if [[ -z "$BATTERY_PATH" ]]; then
    for candidate in "$POWER_SUPPLY_ROOT"/*; do
        [[ -d "$candidate" && -r "$candidate/type" ]] || continue
        read -r _type < "$candidate/type" || continue
        [[ "$_type" == Battery ]] || continue
        if [[ -r "$candidate/scope" ]]; then
            read -r _scope < "$candidate/scope" || continue
            [[ "$_scope" != Device ]] || continue
        fi
        if [[ -r "$candidate/present" ]]; then
            read -r _present < "$candidate/present" || continue
            [[ "$_present" != 0 ]] || continue
        fi
        BATTERY_PATH="$candidate"
        break
    done
fi
STATE_FILE=${DOTFILES_BATTERY_MODE_STATE_FILE:-${XDG_RUNTIME_DIR:-/tmp}/battery-mode.state}

runtime_dir=${XDG_RUNTIME_DIR:-/tmp}
exec 9>"$runtime_dir/battery-mode.lock" || exit 1
flock -n 9 || exit 0
sleep_pid=
trap '[[ -n "$sleep_pid" ]] && kill "$sleep_pid" 2>/dev/null || true; exit 0' TERM INT

log_message() {
    logger -t battery-mode -- "$*" 2>/dev/null || true
}

notify() {
    command -v notify-send >/dev/null 2>&1 || return 0
    notify-send \
        --app-name='Battery Power' \
        --icon="${3:-battery-good-symbolic}" \
        --urgency="${4:-normal}" \
        --expire-time=5000 \
        --hint=string:x-canonical-private-synchronous:battery-mode \
        "$1" "$2" >/dev/null 2>&1 8>&- 9>&- || true
}

threshold_value() {
    local preferred fallback value value_path
    [[ -n "$BATTERY_PATH" ]] || return 1
    preferred=$1
    fallback=$2

    for value_path in "$BATTERY_PATH/$preferred" "$BATTERY_PATH/$fallback"; do
        [[ -r "$value_path" ]] || continue
        read -r value < "$value_path" || continue
        [[ "$value" =~ ^[0-9]+$ ]] || continue
        printf '%s\n' "$value"
        return 0
    done

    return 1
}

thresholds_match() {
    local mode=$1 target_start target_stop current_start current_stop

    [[ "$mode" != emergency ]] || return 0
    if [[ "$mode" == conservation:* ]]; then
        return 0
    fi
    IFS=: read -r _ target_start target_stop <<<"$mode"
    current_stop=$(threshold_value charge_control_end_threshold charge_stop_threshold 2>/dev/null || true)
    if [[ "$CAP_MODE" == end_only ]]; then
        [[ "$current_stop" == "$target_stop" ]]
        return $?
    fi
    current_start=$(threshold_value charge_control_start_threshold charge_start_threshold 2>/dev/null || true)
    [[ "$current_start" == "$target_start" && "$current_stop" == "$target_stop" ]]
}

write_mode_state() {
    local state_dir state_tmp existing

    state_dir=$(dirname -- "$STATE_FILE")
    [[ -d "$state_dir" && -w "$state_dir" ]] || return 1
    # Avoid a write/inotify wakeup on every poll when unchanged and hardware
    # thresholds already match; if firmware reset them on resume, rewrite so
    # battery-mode-root wakes immediately instead of tripping thresholds_ready.
    if [[ -r "$STATE_FILE" ]]; then
        read -r existing < "$STATE_FILE" || existing=
        if [[ "$existing" == "$1" ]] && { (( ! ${thresholds_supported:-0} )) || thresholds_match "$1"; }; then
            return 0
        fi
    fi

    state_tmp="$STATE_FILE.$$"
    printf '%s\n' "$1" > "$state_tmp" || return 1
    mv -f -- "$state_tmp" "$STATE_FILE"
}

thresholds_ready() {
    local mode=$1 attempt=0

    [[ "$mode" == emergency ]] && return 0
    # The root service may be waking from boot or observing the first session
    # state file. Allow it several seconds to apply the requested mode before
    # surfacing a real failure notification.
    while (( attempt < 50 )); do
        thresholds_match "$mode" && return 0
        sleep 0.1
        (( attempt++ ))
    done
    return 1
}

dim_internal_display() {
    local backlight found=0

    for backlight in "${DOTFILES_BACKLIGHT_ROOT:-/sys/class/backlight}"/*; do
        [[ -d "$backlight" ]] || continue
        found=1
        break
    done
    (( found )) || return 1
    command -v brightnessctl >/dev/null 2>&1 || return 1

    # This is a one-time transition action, not a brightness lock. The user
    # can freely raise or lower it after emergency mode begins.
    brightnessctl -q -c backlight set 20% >/dev/null 2>&1
}

mode_title() {
    case "$1" in
        manual:*) printf 'Charge limit • %s%%\n' "${1##*:}" ;;
        emergency) printf 'Battery saver\n' ;;
    esac
}

mode_body() {
    case "$1" in
        manual:*) printf 'Charging stops at %s%%. Change the limit in Settings → Power.\n' "${1##*:}" ;;
        emergency) printf 'Battery at %s%%.\n' "${2:-unknown}" ;;
    esac
}

# Low-battery profile/brightness also work on batteries without charge limits.
battery_capacity >/dev/null 2>&1 || exit 0
thresholds_supported=0
threshold_value charge_control_end_threshold charge_stop_threshold >/dev/null 2>&1 && thresholds_supported=1

previous_mode=
previous_ready=
failure_notified_mode=
profile_mode=

if [[ -r "$STATE_FILE" ]]; then
    read -r saved_mode < "$STATE_FILE" || saved_mode=
    case "$saved_mode" in
        manual:*|emergency) previous_mode=$saved_mode ;;
    esac
fi

# The session may run before a preferences file has been initialized.
if [[ -d "$SCRIPT_DIR/../settings" ]]; then
    settings_dir="$SCRIPT_DIR/../settings"
    prefs_path="$settings_dir/preferences.json"
else
    settings_dir="${XDG_CONFIG_HOME:-$HOME/.config}/kanso"
    mkdir -p -- "$settings_dir" 2>/dev/null || settings_dir=$SCRIPT_DIR
    prefs_path="$settings_dir/preferences.json"
    [[ -r "$prefs_path" ]] || prefs_path="/usr/share/kanso/settings/defaults.json"
fi
battery_setup_hint="sudo ~/.local/share/kanso/source/scripts/system/battery_mode_setup.sh apply"
[[ -f "/usr/lib/kanso/libexec/battery_mode_setup.sh" && ! -d "$SCRIPT_DIR/../settings" ]] && \
    battery_setup_hint="sudo /usr/lib/kanso/libexec/battery_mode_setup.sh apply"
exec 8<"$settings_dir" || exit 1

while :; do
    capacity=$(battery_capacity 2>/dev/null || printf 'unknown')
    ready=1

    # Use the same preference-directory lock as Settings so the daemon cannot
    # overwrite a pending charge-limit change while it waits for readback.
    flock -s 8 || break
    mode=$(device_saved_charge_request "$prefs_path")
    if ! write_mode_state "$mode"; then
        ready=0
        log_message "cannot publish mode $mode to $STATE_FILE"
    fi
    flock -u 8
    if (( thresholds_supported && ready )) && ! thresholds_ready "$mode"; then
        ready=0
    fi

    if [[ "$profile_mode" != "$mode" ]]; then
        python "$SCRIPT_DIR/battery_saver.py" "$mode" >/dev/null 2>&1 8>&- 9>&- || log_message 'Battery saver profile could not be reconciled'
        profile_mode=$mode
    fi

    if (( ready )); then
        failure_notified_mode=
    elif [[ "$failure_notified_mode" != "$mode" ]]; then
        notify 'Charge limit not applied' \
            "${mode^} mode needs the battery helper. Run: $battery_setup_hint" \
            'dialog-warning-symbolic' critical
        failure_notified_mode=$mode
    fi

    if [[ "$mode" != "$previous_mode" ]]; then
        if [[ "$mode" == emergency ]]; then
            brightness_note=
            if dim_internal_display; then
                brightness_note=' Display brightness set to 20%; adjust it freely if needed.'
            fi
            notify "$(mode_title "$mode")" "$(mode_body "$mode" "$capacity")$brightness_note" 'battery-empty-symbolic' critical
        elif (( ready && thresholds_supported )); then
            notify "$(mode_title "$mode")" "$(mode_body "$mode" "$capacity")" 'battery-good-symbolic' normal
        elif (( ! ready )); then
            notify "$(mode_title "$mode")" 'The charge limit still needs setup.' \
                'dialog-warning-symbolic' critical
        fi
        previous_mode=$mode
    elif [[ "$previous_ready" == 0 && "$ready" == 1 ]]; then
        notify 'Charge limit restored' "$(mode_title "$mode") is active again." \
            'battery-good-symbolic' normal
    fi
    previous_ready=$ready

    [[ "${DOTFILES_BATTERY_MODE_ONCE:-0}" == 1 ]] && break
    sleep "$INTERVAL" 8>&- 9>&- &
    sleep_pid=$!
    wait "$sleep_pid" 2>/dev/null || true
done
