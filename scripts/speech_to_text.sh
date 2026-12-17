#!/usr/bin/env bash
# Trigger or inspect the desktop speech-to-text service from keybindings or CLI.

set -Eeuo pipefail

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
SOCKET_PATH="$RUNTIME_DIR/kanso-speech.sock"
ACTION="${1:-toggle}"

case "$ACTION" in
    hold-start|hold-stop|toggle|cancel|reload|status) ;;
    --help|-h)
        printf 'Usage: %s [hold-start|hold-stop|toggle|cancel|reload|status]\n' "$0"
        exit 0
        ;;
    *)
        printf 'speech_to_text.sh: unknown action: %s\n' "$ACTION" >&2
        exit 2
        ;;
esac

ensure_daemon() {
    [[ -S "$SOCKET_PATH" ]] && return 0
    if [[ "$ACTION" == "hold-stop" || "$ACTION" == "cancel" || "$ACTION" == "reload" ]]; then
        return 0
    fi
    if command -v systemctl >/dev/null 2>&1 && systemctl --user cat kanso-speech.service >/dev/null 2>&1; then
        systemctl --user start kanso-speech.service >/dev/null 2>&1 || true
    fi
    if [[ ! -S "$SOCKET_PATH" ]]; then
        nohup python "$SCRIPT_DIR/speech_service.py" >/dev/null 2>&1 &
    fi
    local i
    for ((i = 0; i < 40; i++)); do
        [[ -S "$SOCKET_PATH" ]] && return 0
        sleep 0.05
    done
    return 1
}

ensure_daemon || {
    if command -v notify-send >/dev/null 2>&1; then
        notify-send -u critical 'Speech to text unavailable' 'Could not start the speech-to-text service.'
    fi
    exit 1
}

python - "$SCRIPT_DIR" "$ACTION" <<'PY'
import json
import sys

sys.path.insert(0, sys.argv[1])
from speech_to_text import send_daemon_command

action = sys.argv[2]
reply = send_daemon_command({"action": action}, timeout=3.0)
if action == "status":
    print(json.dumps(reply or {"ok": False, "running": False}))
PY
