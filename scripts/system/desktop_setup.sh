#!/usr/bin/env bash
# Publish already-rendered appearance to the managed login greeter.
set -Eeuo pipefail
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
[[ ${1:-} == refresh ]] || { printf 'Usage: %s refresh [--appearance-dir DIR] [--repair-power]\n' "$0" >&2; exit 2; }
shift
repair_power=false
appearance_args=()
while (($#)); do
    case "$1" in
        --appearance-dir)
            (($# >= 2)) || { printf '%s needs a directory.\n' "$1" >&2; exit 2; }
            appearance_args=(--appearance-dir "$2")
            shift
            ;;
        --repair-power) repair_power=true ;;
        *) printf 'Unknown refresh option: %s\n' "$1" >&2; exit 2 ;;
    esac
    shift
done
(( EUID == 0 )) || { printf 'Administrator authentication is required.\n' >&2; exit 1; }
python3 "$SCRIPT_DIR/greeter_setup.py" refresh "${appearance_args[@]}"
if [[ $repair_power == true ]]; then
    bash "$SCRIPT_DIR/hibernate_console_setup.sh" apply
    # Any system battery name (BAT0, BAT1, BATC, ...) may expose charge
    # thresholds; ignore peripheral batteries (scope=Device) and skip cleanly
    # on desktops with no battery.
    for supply in /sys/class/power_supply/*; do
        [[ -d "$supply" ]] || continue
        if [[ -r "$supply/scope" && "$(cat "$supply/scope" 2>/dev/null)" == "Device" ]]; then
            continue
        fi
        if [[ -e "$supply/charge_control_end_threshold" || -e "$supply/charge_stop_threshold" ]]; then
            bash "$SCRIPT_DIR/battery_mode_setup.sh" apply
            break
        fi
    done
fi
printf 'Login screen appearance updated.\n'
