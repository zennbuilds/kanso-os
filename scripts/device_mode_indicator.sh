#!/usr/bin/env bash

set -u

REQUESTED_MODE=${1:-}
SCRIPT_DIR=$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)

# Keep the bar indicator and the threshold controller on one mode definition.
# In particular, emergency requires low battery and no online charger.
# shellcheck source=/dev/null
source "$SCRIPT_DIR/device_mode.sh"

# Charging modes do not apply to desktops or peripheral-device batteries.
system_battery=false
for supply in /sys/class/power_supply/*; do
    [[ -r "$supply/type" ]] || continue
    [[ $(<"$supply/type") == Battery ]] || continue
    [[ -r "$supply/scope" && $(<"$supply/scope") == Device ]] && continue
    system_battery=true
    break
done
[[ $system_battery == true ]] || exit 0

mode=$(device_mode_auto)

case "$REQUESTED_MODE" in
    laptop|desk|emergency) ;;
    ""|current)
        REQUESTED_MODE=$mode
        ;;
    *)
        printf 'Usage: %s laptop|desk|emergency|current\n' "$0" >&2
        exit 2
        ;;
esac

if [[ "$mode" == "$REQUESTED_MODE" ]]; then
    case "$mode" in
        laptop) label='Built-in display only' ;;
        desk) label='External display active' ;;
        emergency) label='Battery saver active' ;;
    esac
    printf '{"mode":"%s","alt":"auto","class":"battery-mode-auto","tooltip":"%s"}\n' "$mode" "$label"
fi
