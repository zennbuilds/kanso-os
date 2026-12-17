#!/usr/bin/env bash
# Opt-in diagnostic mitigation for compositor/VT deadlocks. The kernel still
# freezes all processes before writing the hibernation image. This changes only
# systemd's earlier cgroup freeze, not lock-screen authentication or lid policy.
set -Eeuo pipefail
ACTION=${1:-status}
CONTENT=$'# Managed by Kanso: reversible hibernation console mitigation.\n[Service]\nEnvironment=SYSTEMD_SLEEP_FREEZE_USER_SESSIONS=false\n'
PATHS=(/etc/systemd/system/systemd-hibernate.service.d/80-kanso-console.conf
       /etc/systemd/system/systemd-suspend-then-hibernate.service.d/80-kanso-console.conf)
check_path() {
    local target=$1 current=/ component
    IFS=/ read -r -a parts <<< "$target"
    for component in "${parts[@]}"; do
        [[ -z $component ]] && continue
        current=${current%/}/$component
        [[ ! -L $current ]] || { printf 'Refusing symbolic link: %s\n' "$current" >&2; return 1; }
    done
    [[ ! -e $target ]] || { [[ -f $target ]] && cmp -s -- "$target" <(printf '%s' "$CONTENT"); } || {
        printf 'Refusing unrelated configuration: %s\n' "$target" >&2; return 1;
    }
}
case "$ACTION" in
    status)
        for target in "${PATHS[@]}"; do
            [[ ! -f $target ]] || cat -- "$target"
        done
        ;;
    apply|rollback)
        (( EUID == 0 )) || { printf 'Administrator authentication is required.\n' >&2; exit 1; }
        for target in "${PATHS[@]}"; do check_path "$target"; done
        if [[ $ACTION == apply ]]; then
            grep -aq SYSTEMD_SLEEP_FREEZE_USER_SESSIONS /usr/lib/systemd/systemd-sleep || {
                printf 'Installed systemd does not support this mitigation.\n' >&2; exit 1;
            }
            for target in "${PATHS[@]}"; do
                install -d -m 0755 -- "$(dirname -- "$target")"
                printf '%s' "$CONTENT" > "$target"
                chmod 0644 -- "$target"
            done
        else
            for target in "${PATHS[@]}"; do rm -f -- "$target"; done
        fi
        systemctl daemon-reload
        printf 'Console mitigation %s complete. Automatic hibernation policy is unchanged.\n' "$ACTION"
        ;;
    *) printf 'Usage: %s status|apply|rollback\n' "$0" >&2; exit 2 ;;
esac
