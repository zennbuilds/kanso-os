#!/usr/bin/env bash

# Share one private location source with the automatic appearance scheduler.
# The XDG path and KANSO_* variable names are preferred; the legacy file and
# LATITUDE/LONGITUDE names remain compatible with the existing machine.
LOCATION_ENV="${KANSO_LOCATION_FILE:-${XDG_CONFIG_HOME:-$HOME/.config}/kanso/location.env}"
[[ -f "$LOCATION_ENV" ]] || LOCATION_ENV="$HOME/.location.env"

if [ -f "$LOCATION_ENV" ]; then
    # This is an explicit user-owned env file.
    # shellcheck disable=SC1090
    source "$LOCATION_ENV"
    LOCATION_LATITUDE="${KANSO_LATITUDE:-${LATITUDE:-}}"
    LOCATION_LONGITUDE="${KANSO_LONGITUDE:-${LONGITUDE:-}}"
    if [ -n "$LOCATION_LATITUDE" ] && [ -n "$LOCATION_LONGITUDE" ]; then
        # Dynamically set location in sunsetr
        sunsetr set latitude="$LOCATION_LATITUDE" longitude="$LOCATION_LONGITUDE" >/dev/null 2>&1
    fi
fi

# Run sunsetr
exec sunsetr "$@"
