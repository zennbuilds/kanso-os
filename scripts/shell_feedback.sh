#!/bin/sh
# Native IPC avoids process startup for each key. Fall back to the native
# kanso-shell standalone feedback mode when the daemon is unavailable.
resolve_bin() {
    if command -v kanso-shell >/dev/null 2>&1; then
        command -v kanso-shell
        return 0
    fi
    if [ -x "${HOME:-}/.local/bin/kanso-shell" ]; then
        printf '%s\n' "${HOME:-}/.local/bin/kanso-shell"
        return 0
    fi
    python "${0%/*}/kanso_shell_bin.py" --print
}

run_bin() {
    bin=$(resolve_bin) || exit 1
    exec "$bin" "$@"
}

case "${1-}" in
    --demo)
        [ "$#" -eq 1 ] || { printf 'Usage: %s --demo\n' "$0" >&2; exit 2; }
        run_bin --feedback-demo
        ;;
    -h|--help)
        run_bin --help
        ;;
esac

case "${1-}:${2-}" in
    output:up|output:down|output:mute|microphone:mute|brightness:up|brightness:down) ;;
    *) printf 'Usage: %s <output|microphone|brightness> <up|down|mute> [--limit] | --demo\n' "$0" >&2; exit 2 ;;
esac
limit=false
case "${3-}" in
    '') [ "$#" -eq 2 ] || { printf 'Usage: %s <output|microphone|brightness> <up|down|mute> [--limit]\n' "$0" >&2; exit 2; } ;;
    --limit)
        case "$1:$2:$#" in output:up:3|output:down:3) limit=true ;;
            *) printf 'Invalid --limit usage for %s %s\n' "$1" "$2" >&2; exit 2 ;;
        esac ;;
    *) printf 'Unknown argument: %s\n' "$3" >&2; exit 2 ;;
esac
# All interpolated values are checked above. The argument is a GVariant string.
payload="{\"device\":\"$1\",\"action\":\"$2\",\"limit\":$limit}"
gapplication action org.kanso_os.Shell feedback-command "'$payload'" 2>/dev/null && exit 0
run_bin --feedback-command "$payload"
