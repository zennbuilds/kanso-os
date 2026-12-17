#!/usr/bin/env bash

set -Eeuo pipefail

REPO_ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
ACTION=${1:-backup}
CONFIG_DIR="${XDG_CONFIG_HOME:-${HOME:?HOME is not set}/.config}/kanso-backup"
STATE_DIR="${XDG_STATE_HOME:-${HOME:?HOME is not set}/.local/state}/kanso-backup"
ENV_FILE="$STATE_DIR/restic.env"
EXCLUDES_FILE="$CONFIG_DIR/excludes"

[[ -r "$ENV_FILE" ]] || {
    printf 'Backup is not configured. Run scripts/setup_gdrive_backup.sh first.\n' >&2
    exit 1
}
# shellcheck disable=SC1090
source "$ENV_FILE"
export RESTIC_REPOSITORY RESTIC_PASSWORD_FILE

command -v restic >/dev/null 2>&1 || {
    printf 'restic is not installed.\n' >&2
    exit 1
}
command -v rclone >/dev/null 2>&1 || {
    printf 'rclone is not installed.\n' >&2
    exit 1
}

case "$ACTION" in
    backup)
        sources=("$REPO_ROOT")
        for path in "$HOME/Documents" "$HOME/Pictures" "$HOME/Desktop" "$HOME/codebase"; do
            [[ -e "$path" ]] && sources+=("$path")
        done
        restic backup --exclude-file "$EXCLUDES_FILE" --tag laptop "${sources[@]}"
        ;;
    check)
        restic check --read-data-subset=5%
        ;;
    snapshots)
        restic snapshots --tag laptop
        ;;
    prune)
        restic forget --tag laptop --keep-daily 7 --keep-weekly 4 --keep-monthly 6 --prune
        ;;
    *)
        printf 'Usage: %s backup|check|snapshots|prune\n' "$0" >&2
        exit 2
        ;;
esac
