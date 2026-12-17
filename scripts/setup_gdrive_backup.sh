#!/usr/bin/env bash

set -Eeuo pipefail

STATE_DIR="${XDG_STATE_HOME:-${HOME:?HOME is not set}/.local/state}/kanso-backup"
REMOTE_NAME=gdrive
REMOTE_PATH=KansoLaptop/restic

for dependency in restic rclone; do
    command -v "$dependency" >/dev/null 2>&1 || {
        printf 'Missing %s. Install packages first.\n' "$dependency" >&2
        exit 1
    }
done

if ! rclone listremotes | grep -Fxq "${REMOTE_NAME}:"; then
    printf '%s\n' \
        "Create a Google Drive remote named '${REMOTE_NAME}' first:" \
        '  rclone config' \
        '' \
        'Choose Google Drive and complete browser authorization. In 2026,' \
        'rclone requires your own Google OAuth client ID for reliable access.'
    exit 1
fi

mkdir -p -- "$STATE_DIR"
chmod 700 "$STATE_DIR"

if [[ -e "$STATE_DIR/restic-password" ]]; then
    printf 'Refusing to replace existing password file: %s\n' "$STATE_DIR/restic-password" >&2
    exit 1
fi

read -r -s -p 'Choose a Restic repository password: ' password
printf '\n'
read -r -s -p 'Repeat the password: ' password_again
printf '\n'
[[ -n "$password" && "$password" == "$password_again" ]] || {
    printf 'Passwords are empty or do not match.\n' >&2
    exit 1
}

umask 077
cleanup_secrets_on_error=true
cleanup() {
    if [[ "$cleanup_secrets_on_error" == true ]]; then
        rm -f -- "$STATE_DIR/restic-password" "$STATE_DIR/restic.env"
    fi
}
trap cleanup EXIT
printf '%s\n' "$password" > "$STATE_DIR/restic-password"
printf 'RESTIC_REPOSITORY=%q\nRESTIC_PASSWORD_FILE=%q\n' \
    "rclone:${REMOTE_NAME}:${REMOTE_PATH}" "$STATE_DIR/restic-password" \
    > "$STATE_DIR/restic.env"
unset password password_again

export RESTIC_REPOSITORY="rclone:${REMOTE_NAME}:${REMOTE_PATH}"
export RESTIC_PASSWORD_FILE="$STATE_DIR/restic-password"
if ! restic snapshots >/dev/null 2>&1; then
    restic init
fi
cleanup_secrets_on_error=false

systemctl --user daemon-reload
systemctl --user enable --now kanso-restic-backup.timer kanso-restic-prune.timer
printf '%s\n' \
    'Backup configured.' \
    'Keep the Restic password somewhere outside this laptop; losing it makes the backup unrecoverable.' \
    'Run the first backup manually to watch its output:' \
    '  ~/.local/share/kanso/source/scripts/backup_now.sh backup'
