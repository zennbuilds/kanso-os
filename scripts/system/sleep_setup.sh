#!/usr/bin/env bash
# Universal deep sleep (s2idle/deep), Btrfs+Limine & ext4+GRUB hibernation, and wakeup hygiene setup.
set -Eeuo pipefail

ACTION=${1:-status}
DRY_RUN=0
DELAY_MIN=45
BACKUP_DIR=/var/lib/kanso/sleep-setup-backup

SLEEP_MODE_DROPIN=/etc/systemd/sleep.conf.d/60-kanso-sleep-mode.conf
HIBERNATE_DROPIN=/etc/systemd/sleep.conf.d/60-kanso-hibernate.conf
LID_DROPIN=/etc/systemd/logind.conf.d/60-kanso-lid.conf
SYSCTL_DROPIN=/etc/sysctl.d/60-kanso-memory.conf
WAKEUP_SERVICE=/etc/systemd/system/kanso-wakeup-hygiene.service
LIMINE_CMDLINE=/etc/kernel/cmdline
LIMINE_CONF=/boot/limine.conf
GRUB_DEFAULT=/etc/default/grub
GRUB_CONFIG=/boot/grub/grub.cfg
FSTAB=/etc/fstab
MEM_SLEEP=/sys/power/mem_sleep

TEST_MODE=0
ROOT_PREFIX=
if [[ ${KANSO_SLEEP_TEST_MODE:-0} == 1 ]]; then
    TEST_MODE=1
    [[ -n ${KANSO_SLEEP_TEST_ROOT:-} && ${KANSO_SLEEP_TEST_ROOT} == /* && ${KANSO_SLEEP_TEST_ROOT} != / ]] || {
        printf 'Test mode requires KANSO_SLEEP_TEST_ROOT to be an absolute directory.\n' >&2
        exit 2
    }
    ROOT_PREFIX=$(CDPATH='' cd -- "$KANSO_SLEEP_TEST_ROOT" && pwd -P)
fi

host_path() {
    if [[ -n $ROOT_PREFIX ]]; then printf '%s%s\n' "$ROOT_PREFIX" "$1"; else printf '%s\n' "$1"; fi
}

require_root() {
    (( EUID == 0 || TEST_MODE == 1 )) || {
        printf 'Run this action with sudo.\n' >&2
        exit 1
    }
}

install_atomic() {
    local content=$1 logical=$2 mode=$3 target tmp
    target=$(host_path "$logical")
    mkdir -p -- "$(dirname -- "$target")"
    tmp="$(dirname -- "$target")/.kanso-sleep.$$.$RANDOM"
    printf '%s' "$content" > "$tmp"
    chmod "$mode" -- "$tmp"
    mv -f -- "$tmp" "$target"
}

backup_once() {
    local logical=$1 name=$2 src dst
    src=$(host_path "$logical")
    dst=$(host_path "$BACKUP_DIR")/$name
    mkdir -p -- "$(host_path "$BACKUP_DIR")"
    [[ -e "$dst" || -e "$dst.absent" ]] && return 0
    if [[ -e "$src" ]]; then
        cp --archive -- "$src" "$dst"
    else
        : > "$dst.absent"
    fi
}

restore_one() {
    local logical=$1 name=$2 dst src
    dst=$(host_path "$logical")
    src=$(host_path "$BACKUP_DIR")/$name
    if [[ -e "$src.absent" ]]; then
        rm -f -- "$dst"
    elif [[ -e "$src" ]]; then
        mkdir -p -- "$(dirname -- "$dst")"
        cp --archive -- "$src" "$dst"
    fi
}

has_battery() {
    local supply type scope
    for supply in "$(host_path /sys/class/power_supply)"/*; do
        [[ -d "$supply" && -r "$supply/type" ]] || continue
        read -r type < "$supply/type" || continue
        [[ "$type" == Battery ]] || continue
        if [[ -r "$supply/scope" ]]; then
            read -r scope < "$supply/scope" || continue
            [[ "$scope" != Device ]] || continue
        fi
        return 0
    done
    return 1
}

ram_gib() {
    local mem_kib
    mem_kib=$(awk '/^MemTotal:/ { print $2; exit }' "$(host_path /proc/meminfo)" 2>/dev/null || printf '8388608')
    printf '%s\n' "$(( (mem_kib + 1048575) / 1048576 ))"
}

swap_target_gib() {
    local ram
    ram=$(ram_gib)
    if (( ram <= 4 )); then
        printf '%s\n' "$(( ram + 2 ))"
    else
        printf '%s\n' "$(( ram + 2 ))"
    fi
}

reload_logind() {
    (( TEST_MODE == 1 )) && return 0
    systemctl daemon-reload 2>/dev/null || true
    systemctl reload systemd-logind.service 2>/dev/null || true
}

show_status() {
    printf 'mem_sleep: %s\n' "$(cat "$(host_path "$MEM_SLEEP")" 2>/dev/null || printf 'unavailable')"
    printf 'sleep_mode_dropin: %s\n' "$( [[ -f $(host_path "$SLEEP_MODE_DROPIN") ]] && grep -E '^MemorySleepMode=' "$(host_path "$SLEEP_MODE_DROPIN")" || printf 'auto' )"
    printf 'hibernate_dropin: %s\n' "$( [[ -f $(host_path "$HIBERNATE_DROPIN") ]] && printf 'installed' || printf 'absent' )"
    printf 'lid_dropin: %s\n' "$( [[ -f $(host_path "$LID_DROPIN") ]] && printf 'installed' || printf 'absent' )"
    printf 'wakeup_service: %s\n' "$( [[ -f $(host_path "$WAKEUP_SERVICE") ]] && printf 'installed' || printf 'absent' )"
    if (( TEST_MODE == 0 )) && command -v busctl >/dev/null 2>&1; then
        printf 'CanHibernate: %s\n' "$(busctl call org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager CanHibernate 2>/dev/null || printf 'unknown')"
        printf 'CanSuspendThenHibernate: %s\n' "$(busctl call org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager CanSuspendThenHibernate 2>/dev/null || printf 'unknown')"
    fi
}

set_sleep_mode() {
    local mode=${1:-}
    [[ "$mode" == auto || "$mode" == s2idle || "$mode" == deep ]] || {
        printf 'Usage: %s set-sleep-mode auto|s2idle|deep\n' "$0" >&2
        exit 2
    }
    require_root

    local available
    available=$(cat "$(host_path "$MEM_SLEEP")" 2>/dev/null || true)
    if [[ "$mode" != auto ]]; then
        if [[ " $available " != *" $mode "* && " $available " != *" [$mode] "* ]]; then
            printf 'This device firmware does not advertise "%s" sleep mode (available: %s).\n' "$mode" "${available:-none}" >&2
            exit 1
        fi
    fi

    backup_once "$SLEEP_MODE_DROPIN" sleep-mode.conf
    if [[ "$mode" == auto ]]; then
        rm -f -- "$(host_path "$SLEEP_MODE_DROPIN")"
    else
        install_atomic $'[Sleep]\nAllowSuspend=yes\nSuspendState=mem\nMemorySleepMode='"$mode"$'\n' "$SLEEP_MODE_DROPIN" 0644
        if [[ -w "$(host_path "$MEM_SLEEP")" ]]; then
            printf '%s\n' "$mode" > "$(host_path "$MEM_SLEEP")" 2>/dev/null || true
        fi
    fi
    reload_logind
    printf 'Sleep mode set to %s.\n' "$mode"
}

set_hibernate_delay() {
    local minutes=${1:-}
    if ! [[ "$minutes" =~ ^[0-9]+$ ]] || (( minutes < 5 || minutes > 720 )); then
        printf 'Choose a hibernation delay from 5 to 720 minutes.\n' >&2
        exit 2
    fi
    require_root
    backup_once "$HIBERNATE_DROPIN" hibernate.conf
    install_atomic $'[Sleep]\nAllowSuspend=yes\nAllowHibernation=yes\nAllowSuspendThenHibernate=yes\nHibernateMode=shutdown\nHibernateDelaySec='"${minutes}"$'min\nHibernateOnACPower=no\n' "$HIBERNATE_DROPIN" 0644
    reload_logind
    printf 'Hibernate delay set to %s minutes.\n' "$minutes"
}

update_cmdline_file() {
    local file=$1 uuid=$2 offset=$3
    python3 - "$file" "$uuid" "$offset" <<'PY'
import re, sys
from pathlib import Path

path = Path(sys.argv[1])
uuid, offset = sys.argv[2], sys.argv[3]
text = path.read_text(encoding='utf-8')
tokens = [t for t in text.strip().split() if not t.startswith(('resume=', 'resume_offset=', 'zswap.enabled='))]
tokens.extend([f'resume=UUID={uuid}', f'resume_offset={offset}', 'zswap.enabled=0'])
path.write_text(' '.join(tokens) + '\n', encoding='utf-8')
PY
}

update_limine_conf() {
    local file=$1 uuid=$2 offset=$3
    python3 - "$file" "$uuid" "$offset" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
uuid, offset = sys.argv[2], sys.argv[3]
lines = []
for line in path.read_text(encoding='utf-8').splitlines():
    stripped = line.lstrip()
    if stripped.startswith('cmdline:'):
        prefix = line[:len(line) - len(stripped)]
        body = stripped[len('cmdline:'):].strip()
        tokens = [t for t in body.split() if not t.startswith(('resume=', 'resume_offset=', 'zswap.enabled='))]
        tokens.extend([f'resume=UUID={uuid}', f'resume_offset={offset}', 'zswap.enabled=0'])
        lines.append(f'{prefix}cmdline: ' + ' '.join(tokens))
    else:
        lines.append(line)
path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
PY
}

enable_hibernate() {
    local fstype bootloader swap_path swap_gib uuid offset
    swap_gib=$(swap_target_gib)
    if (( TEST_MODE == 1 )); then
        fstype=${KANSO_SLEEP_TEST_FSTYPE:-btrfs}
        uuid=${KANSO_SLEEP_TEST_UUID:-11111111-2222-3333-4444-555555555555}
        offset=${KANSO_SLEEP_TEST_OFFSET:-123456}
    else
        fstype=$(findmnt -no FSTYPE /)
        uuid=$(findmnt -no UUID /)
        offset=
    fi

    if [[ -f "$(host_path "$LIMINE_CONF")" || -f "$(host_path "$LIMINE_CMDLINE")" ]]; then
        bootloader=limine
    elif [[ -f "$(host_path "$GRUB_DEFAULT")" ]]; then
        bootloader=grub
    else
        bootloader=unknown
    fi

    if [[ "$fstype" == btrfs ]]; then
        swap_path=/swap/swapfile
    elif [[ "$fstype" == ext4 ]]; then
        swap_path=/swapfile
    else
        printf 'Unsupported root filesystem for automatic hibernation setup: %s\n' "$fstype" >&2
        exit 1
    fi

    if (( DRY_RUN == 1 )); then
        printf 'Planned hibernation setup:\n'
        printf '  filesystem: %s\n' "$fstype"
        printf '  bootloader: %s\n' "$bootloader"
        printf '  swapfile: %s (%s GiB)\n' "$swap_path" "$swap_gib"
        printf '  hibernate_delay: %smin\n' "$DELAY_MIN"
        if has_battery; then
            printf '  lid_policy: suspend-then-hibernate (battery) / suspend (AC)\n'
        else
            printf '  lid_policy: skipped (desktop)\n'
        fi
        return 0
    fi

    require_root
    if (( TEST_MODE == 0 )); then
        local avail_kib needed_kib
        avail_kib=$(df --output=avail / | tail -n 1)
        needed_kib=$(( (swap_gib + 2) * 1024 * 1024 ))
        if [[ ! -f "$swap_path" ]] && (( avail_kib < needed_kib )); then
            printf 'Not enough free space on / for a %s GiB hibernation swapfile.\n' "$swap_gib" >&2
            exit 1
        fi
    fi

    backup_once "$FSTAB" fstab
    backup_once "$HIBERNATE_DROPIN" hibernate.conf
    backup_once "$LID_DROPIN" lid.conf
    backup_once "$SYSCTL_DROPIN" sysctl-memory.conf
    [[ -f "$(host_path "$LIMINE_CMDLINE")" ]] && backup_once "$LIMINE_CMDLINE" kernel-cmdline
    [[ -f "$(host_path "$LIMINE_CONF")" ]] && backup_once "$LIMINE_CONF" limine.conf
    [[ -f "$(host_path "$GRUB_DEFAULT")" ]] && backup_once "$GRUB_DEFAULT" grub.default

    if (( TEST_MODE == 0 )); then
        if [[ "$fstype" == btrfs ]]; then
            if [[ ! -d /swap ]]; then
                btrfs subvolume create /swap >/dev/null 2>&1 || mkdir -p /swap
                chattr +C /swap 2>/dev/null || true
            fi
            if [[ ! -f "$swap_path" ]]; then
                btrfs filesystem mkswapfile --size "${swap_gib}g" --uuid clear "$swap_path"
            fi
            offset=$(btrfs inspect-internal map-swapfile -r "$swap_path")
        else
            if [[ ! -f "$swap_path" ]]; then
                fallocate -l "${swap_gib}G" "$swap_path"
                chmod 600 "$swap_path"
                mkswap "$swap_path" >/dev/null
            fi
            offset=$(filefrag -v "$swap_path" | awk '$1 == "0:" { sub(/\.\./, "", $4); print $4; exit }')
        fi
        swapon --priority 10 "$swap_path" 2>/dev/null || true
    fi

    local fstab_host
    fstab_host=$(host_path "$FSTAB")
    if [[ ! -f "$fstab_host" ]] || ! grep -Fq "$swap_path " "$fstab_host"; then
        mkdir -p -- "$(dirname -- "$fstab_host")"
        printf '\n# kanso hibernation swap\n%s none swap defaults,pri=10 0 0\n' "$swap_path" >> "$fstab_host"
    fi

    if [[ "$bootloader" == limine ]]; then
        [[ -f "$(host_path "$LIMINE_CMDLINE")" ]] && update_cmdline_file "$(host_path "$LIMINE_CMDLINE")" "$uuid" "$offset"
        [[ -f "$(host_path "$LIMINE_CONF")" ]] && update_limine_conf "$(host_path "$LIMINE_CONF")" "$uuid" "$offset"
    elif [[ "$bootloader" == grub && -f "$(host_path "$GRUB_DEFAULT")" ]]; then
        python3 - "$(host_path "$GRUB_DEFAULT")" "$uuid" "$offset" <<'PY'
import re, sys
from pathlib import Path

path = Path(sys.argv[1])
uuid, offset = sys.argv[2], sys.argv[3]
lines = []
for line in path.read_text(encoding='utf-8').splitlines():
    m = re.match(r'^(GRUB_CMDLINE_LINUX_DEFAULT=)(["\'])(.*)\2$', line)
    if m:
        tokens = [t for t in m.group(3).split() if not t.startswith(('resume=', 'resume_offset=', 'zswap.enabled='))]
        tokens.extend([f'resume=UUID={uuid}', f'resume_offset={offset}', 'zswap.enabled=0'])
        lines.append(f'{m.group(1)}{m.group(2)}{" ".join(tokens)}{m.group(2)}')
    else:
        lines.append(line)
path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
PY
        if (( TEST_MODE == 0 )) && command -v grub-mkconfig >/dev/null 2>&1; then
            grub-mkconfig -o "$GRUB_CONFIG" >/dev/null
        fi
    fi

    install_atomic $'# Managed by Kanso: balanced swap readahead for hybrid zram + hibernation swapfile.\nvm.page-cluster = 2\n' "$SYSCTL_DROPIN" 0644
    install_atomic $'[Sleep]\nAllowSuspend=yes\nAllowHibernation=yes\nAllowSuspendThenHibernate=yes\nHibernateMode=shutdown\nHibernateDelaySec='"${DELAY_MIN}"$'min\nHibernateOnACPower=no\n' "$HIBERNATE_DROPIN" 0644
    if has_battery; then
        install_atomic $'[Login]\nHandleLidSwitch=suspend-then-hibernate\nHandleLidSwitchExternalPower=suspend\n' "$LID_DROPIN" 0644
    fi

    if (( TEST_MODE == 0 )) && [[ -w /sys/module/zswap/parameters/enabled ]]; then
        printf 'N\n' > /sys/module/zswap/parameters/enabled 2>/dev/null || true
    fi
    reload_logind
    printf 'Hibernation configured (%s / %s, %s GiB swapfile, offset %s). Reboot once to activate kernel resume.\n' \
        "$fstype" "$bootloader" "$swap_gib" "$offset"
}

disable_hibernate() {
    require_root
    backup_once "$HIBERNATE_DROPIN" hibernate.conf
    install_atomic $'[Sleep]\nAllowSuspend=yes\nAllowHibernation=no\nAllowSuspendThenHibernate=no\nAllowHybridSleep=no\n' "$HIBERNATE_DROPIN" 0644
    if has_battery; then
        backup_once "$LID_DROPIN" lid.conf
        install_atomic $'[Login]\nHandleLidSwitch=suspend\nHandleLidSwitchExternalPower=suspend\n' "$LID_DROPIN" 0644
    fi
    reload_logind
    printf 'Hibernation disabled; sleep now uses suspend.\n'
}

disable_usb_wakeup() {
    require_root
    backup_once "$WAKEUP_SERVICE" kanso-wakeup-hygiene.service
    local unit=$'[Unit]\nDescription=Kanso ACPI USB wakeup hygiene (prevents accidental USB wakeups)\nAfter=multi-user.target\n\n[Service]\nType=oneshot\nExecStart=/bin/bash -c \'while read -r dev _s state _rest; do case "$dev" in XHC*|EHC*|UHC*|TXHC*) case "$state" in *enabled*) echo "$dev" > /proc/acpi/wakeup || true ;; esac ;; esac; done < /proc/acpi/wakeup\'\nRemainAfterExit=yes\n\n[Install]\nWantedBy=multi-user.target\n'
    install_atomic "$unit" "$WAKEUP_SERVICE" 0644
    if (( TEST_MODE == 0 )); then
        systemctl daemon-reload
        systemctl enable kanso-wakeup-hygiene.service
        systemctl restart kanso-wakeup-hygiene.service
    fi
    printf 'Spurious USB ACPI wakeup hygiene enabled.\n'
}

rollback() {
    require_root
    [[ -d "$(host_path "$BACKUP_DIR")" ]] || { printf 'No sleep-setup backup exists.\n' >&2; exit 1; }
    if (( TEST_MODE == 0 )); then
        systemctl disable --now kanso-wakeup-hygiene.service 2>/dev/null || true
    fi
    restore_one "$SLEEP_MODE_DROPIN" sleep-mode.conf
    restore_one "$HIBERNATE_DROPIN" hibernate.conf
    restore_one "$LID_DROPIN" lid.conf
    restore_one "$SYSCTL_DROPIN" sysctl-memory.conf
    restore_one "$WAKEUP_SERVICE" kanso-wakeup-hygiene.service
    restore_one "$FSTAB" fstab
    restore_one "$LIMINE_CMDLINE" kernel-cmdline
    restore_one "$LIMINE_CONF" limine.conf
    restore_one "$GRUB_DEFAULT" grub.default
    reload_logind
    printf 'Sleep and hibernation configuration rolled back.\n'
}

shift || true
case "$ACTION" in
    status) show_status ;;
    set-sleep-mode) set_sleep_mode "${1:-}" ;;
    set-hibernate-delay) set_hibernate_delay "${1:-}" ;;
    enable-hibernate)
        while [[ $# -gt 0 ]]; do
            case "$1" in
                --dry-run) DRY_RUN=1; shift ;;
                --delay) DELAY_MIN=${2:-45}; shift 2 ;;
                *) printf 'Unknown option: %s\n' "$1" >&2; exit 2 ;;
            esac
        done
        enable_hibernate
        ;;
    disable-hibernate) disable_hibernate ;;
    disable-usb-wakeup) disable_usb_wakeup ;;
    rollback) rollback ;;
    *)
        printf 'Usage: %s status|set-sleep-mode <auto|s2idle|deep>|set-hibernate-delay <min>|enable-hibernate [--dry-run] [--delay N]|disable-hibernate|disable-usb-wakeup|rollback\n' "$0" >&2
        exit 2
        ;;
esac
