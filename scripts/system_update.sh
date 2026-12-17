#!/usr/bin/env bash
# Terminal entry point for safe, snapshot-protected Kanso OS updates.
set -Eeuo pipefail
SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
exec python3 "$SCRIPT_DIR/kanso_update.py" apply --interactive "$@"
