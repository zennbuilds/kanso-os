#!/usr/bin/env bash

# Temporary mitigation for a hang while entering hibernation. This leaves the
# original memory migration intact; rollback removes only these two overrides.
set -Eeuo pipefail

ACTION=${1:-status}
SLEEP_DROPIN=/etc/systemd/sleep.conf.d/90-kanso-suspend-only.conf
LOGIND_DROPIN=/etc/systemd/logind.conf.d/90-kanso-suspend-only.conf
SLEEP_CONFIG=$'[Sleep]\nAllowSuspend=yes\nAllowHibernation=no\nAllowSuspendThenHibernate=no\nAllowHybridSleep=no\n'
LOGIND_CONFIG=$'[Login]\nHandleLidSwitch=suspend\nHandleLidSwitchExternalPower=suspend\n'

require_root() {
    (( EUID == 0 )) || { printf 'Run this action with sudo.\n' >&2; exit 1; }
}

check_owned() {
    local path=$1 content=$2
    if [[ -L "$path" ]] || { [[ -e "$path" ]] && ! cmp -s "$path" <(printf '%s' "$content"); }; then
        printf 'Refusing to change an unexpected file: %s\n' "$path" >&2
        exit 1
    fi
}

reload_policy() {
    # logind supports reload on this machine. Restarting it can disrupt sessions.
    systemctl reload systemd-logind.service
}

case "$ACTION" in
    status)
        for path in "$SLEEP_DROPIN" "$LOGIND_DROPIN"; do
            if [[ -f "$path" ]]; then
                printf '%s\n' "$path"
                cat -- "$path"
            else
                printf 'Not installed: %s\n' "$path"
            fi
        done
        ;;
    apply)
        require_root
        check_owned "$SLEEP_DROPIN" "$SLEEP_CONFIG"
        check_owned "$LOGIND_DROPIN" "$LOGIND_CONFIG"
        # On partial failure, remove only files created by this invocation.
        created=()
        trap 'rc=$?; trap - ERR; for path in "${created[@]}"; do rm -f -- "$path"; done; reload_policy || true; exit "$rc"' ERR
        for path in "$SLEEP_DROPIN" "$LOGIND_DROPIN"; do
            [[ -e "$path" ]] && continue
            install -d -m 0755 -- "$(dirname -- "$path")"
            created+=("$path")
            if [[ "$path" == "$SLEEP_DROPIN" ]]; then content=$SLEEP_CONFIG; else content=$LOGIND_CONFIG; fi
            printf '%s' "$content" > "$path"
            chmod 0644 -- "$path"
        done
        reload_policy
        trap - ERR
        printf 'Suspend-only workaround applied. No reboot required.\n'
        printf 'Lid close and idle sleep use suspend; hibernation is disabled.\n'
        printf 'Suspend continues to use battery. Shut down for long storage.\n'
        ;;
    rollback)
        require_root
        check_owned "$SLEEP_DROPIN" "$SLEEP_CONFIG"
        check_owned "$LOGIND_DROPIN" "$LOGIND_CONFIG"
        rm -f -- "$SLEEP_DROPIN" "$LOGIND_DROPIN"
        reload_policy
        printf 'Workaround removed; original hibernation policy restored.\n'
        ;;
    *)
        printf 'Usage: %s status|apply|rollback\n' "$0" >&2
        exit 2
        ;;
esac
