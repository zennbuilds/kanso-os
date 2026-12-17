#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)

resolve_bin() {
    if [[ -n "${KANSO_SHELL_BIN:-}" && -x "${KANSO_SHELL_BIN}" ]]; then
        printf '%s\n' "$KANSO_SHELL_BIN"
        return 0
    fi
    local cached=""
    if command -v python3 >/dev/null 2>&1; then
        cached=$(python3 "$SCRIPT_DIR/kanso_shell_bin.py" --print 2>/dev/null || true)
    elif command -v python >/dev/null 2>&1; then
        cached=$(python "$SCRIPT_DIR/kanso_shell_bin.py" --print 2>/dev/null || true)
    fi
    if [[ -n "$cached" && -x "$cached" ]]; then
        printf '%s\n' "$cached"
        return 0
    fi
    if command -v kanso-shell >/dev/null 2>&1; then
        command -v kanso-shell
        return 0
    fi
    if [[ -x "${HOME:-}/.local/bin/kanso-shell" ]]; then
        printf '%s\n' "${HOME:-}/.local/bin/kanso-shell"
        return 0
    fi
    return 1
}

bin=$(resolve_bin) || {
    printf 'task_manager.sh: native kanso-shell binary not found\n' >&2
    exit 1
}

case "${1:-}" in
    --dump-json|--task-manager-dump-json)
        exec "$bin" --task-manager-dump-json
        ;;
    ""|--task-manager)
        exec "$bin" --task-manager
        ;;
    -h|--help)
        exec "$bin" --help
        ;;
    *)
        printf 'Usage: %s [--dump-json]\n' "$0" >&2
        exit 2
        ;;
esac
