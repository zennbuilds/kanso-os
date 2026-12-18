#!/usr/bin/env bash
# Publish already-rendered theme appearance assets to the login greeter.
set -Eeuo pipefail
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
[[ $# -eq 2 && $1 == --appearance-dir && -n $2 ]] || {
    printf 'Usage: %s --appearance-dir DIR\n' "$0" >&2
    exit 2
}
(( EUID == 0 )) || {
    printf 'Administrator authentication is required.\n' >&2
    exit 1
}
exec python3 "$SCRIPT_DIR/greeter_setup.py" refresh --appearance-dir "$2"
