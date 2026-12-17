#!/usr/bin/env bash
# Super+Space opens applications; direct controls live in the bar.
set -eu
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
exec "$SCRIPT_DIR/app_launcher.sh"
