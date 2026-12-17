#!/usr/bin/env bash

set -Eeuo pipefail

ACTION=${1:-status}
DRY_RUN=0
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
CONFIG_HELPER=$SCRIPT_DIR/boot_config.py
BACKUP_DIR=/var/lib/kanso/pre-memory-20260823
SWAP_FILE=/swapfile
SWAP_SIZE=18G
FSTAB=/etc/fstab
GRUB_DEFAULT=/etc/default/grub
GRUB_CONFIG=/boot/grub/grub.cfg
ZRAM_CONFIG=/etc/systemd/zram-generator.conf
SYSCTL_DROPIN=/etc/sysctl.d/60-kanso-memory.conf
SLEEP_DROPIN=/etc/systemd/sleep.conf.d/60-kanso-laptop.conf
LOGIND_DROPIN=/etc/systemd/logind.conf.d/60-kanso-laptop.conf
ZSWAP_PARAM=/sys/module/zswap/parameters/enabled
APPLY_STARTED=false
TMP_DIR=

cleanup_tmp() {
    [[ -z ${TMP_DIR:-} ]] || rm -rf -- "$TMP_DIR"
}

TEST_MODE=0
ROOT_PREFIX=
if [[ ${KANSO_MEMORY_TEST_MODE:-0} == 1 ]]; then
    TEST_MODE=1
    [[ -n ${KANSO_MEMORY_TEST_ROOT:-} && ${KANSO_MEMORY_TEST_ROOT} == /* && ${KANSO_MEMORY_TEST_ROOT} != / ]] || {
        printf 'Test mode requires KANSO_MEMORY_TEST_ROOT to name an isolated absolute directory.\n' >&2
        exit 2
    }
    ROOT_PREFIX=$(CDPATH= cd -- "$KANSO_MEMORY_TEST_ROOT" && pwd -P)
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

backup_file() {
    local source=$1 name=$2
    if [[ -e "$source" ]]; then
        cp --archive -- "$source" "$BACKUP_DIR/$name"
    else
        : > "$BACKUP_DIR/$name.absent"
    fi
}

restore_file() {
    local destination=$1 name=$2
    if [[ -e "$BACKUP_DIR/$name.absent" ]]; then
        rm -f -- "$destination"
    elif [[ -e "$BACKUP_DIR/$name" ]]; then
        cp --archive -- "$BACKUP_DIR/$name" "$destination"
    fi
}

rollback_partial_apply() {
    local exit_status=$?
    [[ "$APPLY_STARTED" == true ]] || return "$exit_status"
    trap - ERR
    printf '\nApply failed; restoring the pre-migration files.\n' >&2
    swapoff /dev/zram0 2>/dev/null || true
    systemctl stop systemd-zram-setup@zram0.service 2>/dev/null || true
    swapoff "$SWAP_FILE" 2>/dev/null || true
    restore_file "$FSTAB" fstab
    restore_file "$ZRAM_CONFIG" zram-generator.conf
    restore_file "$SYSCTL_DROPIN" sysctl-dropin.conf
    restore_file "$SLEEP_DROPIN" sleep-dropin.conf
    restore_file "$LOGIND_DROPIN" logind-dropin.conf
    [[ -f "$SWAP_FILE" ]] && rm -f -- "$SWAP_FILE"
    systemctl daemon-reload 2>/dev/null || true
    return "$exit_status"
}

trap rollback_partial_apply ERR

install_file_atomic() {
    local source=$1 logical=$2 mode=$3 target temp
    target=$(host_path "$logical")
    mkdir -p -- "$(dirname -- "$target")"
    temp="$(dirname -- "$target")/.kanso-memory.$$.$RANDOM"
    install -m "$mode" -- "$source" "$temp"
    mv -f -- "$temp" "$target"
}

tune_hibernate() {
    local grub_host stage_grub grub_tmp grub_changed=0 sysctl_changed=0
    local sysctl_content=$'# Managed by Kanso: avoid multi-page swap readahead against zram.\nvm.page-cluster = 0\n'
    TMP_DIR=$(mktemp -d "${TMPDIR:-/tmp}/kanso-memory-tune.XXXXXXXX")
    trap cleanup_tmp EXIT

    grub_host=$(host_path "$GRUB_DEFAULT")
    stage_grub=$TMP_DIR/grub.default.new
    if [[ -f $grub_host && ! -L $grub_host ]]; then
        /usr/bin/python3 "$CONFIG_HELPER" disable-zswap-grub "$grub_host" > "$stage_grub"
        bash -n "$stage_grub"
        if ! cmp -s -- "$stage_grub" "$grub_host"; then
            grub_changed=1
        fi
    fi

    printf '%s' "$sysctl_content" > "$TMP_DIR/sysctl.new"
    if [[ ! -f $(host_path "$SYSCTL_DROPIN") ]] || ! cmp -s -- "$TMP_DIR/sysctl.new" "$(host_path "$SYSCTL_DROPIN")"; then
        sysctl_changed=1
    fi

    if (( DRY_RUN == 1 )); then
        printf 'Planned hibernation speed tuning:\n'
        if (( grub_changed == 1 )); then
            printf '  Update %s (add zswap.enabled=0 to avoid zswap/zram double-compression)\n' "$GRUB_DEFAULT"
            printf '    before: '; grep -E '^GRUB_CMDLINE_LINUX_DEFAULT=' "$grub_host" | head -n 1 || true
            printf '    after:  '; grep -E '^GRUB_CMDLINE_LINUX_DEFAULT=' "$stage_grub" | head -n 1 || true
            printf '  Regenerate %s\n' "$GRUB_CONFIG"
        else
            printf '  GRUB already disables zswap (zswap.enabled=0)\n'
        fi
        if (( sysctl_changed == 1 )); then
            printf '  Install %s (vm.page-cluster = 0)\n' "$SYSCTL_DROPIN"
        else
            printf '  Sysctl %s already configured\n' "$SYSCTL_DROPIN"
        fi
        printf '  Disable zswap immediately at %s if writable\n' "$ZSWAP_PARAM"
        return 0
    fi

    require_root
    if (( grub_changed == 1 )); then
        if (( TEST_MODE == 0 )); then
            command -v grub-mkconfig >/dev/null 2>&1 || { printf 'grub-mkconfig is unavailable.\n' >&2; exit 1; }
            command -v grub-script-check >/dev/null 2>&1 || { printf 'grub-script-check is unavailable.\n' >&2; exit 1; }
        fi
        cp -a -- "$grub_host" "$TMP_DIR/grub.default.orig"
        [[ -f $(host_path "$GRUB_CONFIG") ]] && cp -a -- "$(host_path "$GRUB_CONFIG")" "$TMP_DIR/grub.cfg.orig"
        if ! {
            install_file_atomic "$stage_grub" "$GRUB_DEFAULT" 0644
            grub_tmp=$TMP_DIR/grub.cfg.new
            grub-mkconfig -o "$grub_tmp"
            grub-script-check "$grub_tmp"
            install_file_atomic "$grub_tmp" "$GRUB_CONFIG" 0600
        }; then
            cp -a -- "$TMP_DIR/grub.default.orig" "$grub_host" || true
            [[ -f $TMP_DIR/grub.cfg.orig ]] && cp -a -- "$TMP_DIR/grub.cfg.orig" "$(host_path "$GRUB_CONFIG")" || true
            printf 'Failed updating GRUB for zswap.enabled=0; original GRUB files restored.\n' >&2
            exit 1
        fi
    fi

    if (( sysctl_changed == 1 )); then
        install_file_atomic "$TMP_DIR/sysctl.new" "$SYSCTL_DROPIN" 0644
        if (( TEST_MODE == 0 )) && command -v sysctl >/dev/null 2>&1; then
            sysctl -q -p "$(host_path "$SYSCTL_DROPIN")" || true
        fi
    fi

    if [[ -w $(host_path "$ZSWAP_PARAM") ]]; then
        printf 'N\n' > "$(host_path "$ZSWAP_PARAM")" 2>/dev/null || true
    fi
    printf 'Hibernation memory tuning applied (zswap disabled, vm.page-cluster=0).\n'
}

untune_hibernate() {
    local grub_host stage_grub grub_tmp grub_changed=0
    require_root
    TMP_DIR=$(mktemp -d "${TMPDIR:-/tmp}/kanso-memory-untune.XXXXXXXX")
    trap cleanup_tmp EXIT

    grub_host=$(host_path "$GRUB_DEFAULT")
    stage_grub=$TMP_DIR/grub.default.new
    if [[ -f $grub_host && ! -L $grub_host ]]; then
        /usr/bin/python3 "$CONFIG_HELPER" restore-zswap-grub "$grub_host" > "$stage_grub"
        bash -n "$stage_grub"
        if ! cmp -s -- "$stage_grub" "$grub_host"; then
            grub_changed=1
        fi
    fi

    if (( grub_changed == 1 )); then
        cp -a -- "$grub_host" "$TMP_DIR/grub.default.orig"
        [[ -f $(host_path "$GRUB_CONFIG") ]] && cp -a -- "$(host_path "$GRUB_CONFIG")" "$TMP_DIR/grub.cfg.orig"
        if ! {
            install_file_atomic "$stage_grub" "$GRUB_DEFAULT" 0644
            grub_tmp=$TMP_DIR/grub.cfg.new
            grub-mkconfig -o "$grub_tmp"
            grub-script-check "$grub_tmp"
            install_file_atomic "$grub_tmp" "$GRUB_CONFIG" 0600
        }; then
            cp -a -- "$TMP_DIR/grub.default.orig" "$grub_host" || true
            [[ -f $TMP_DIR/grub.cfg.orig ]] && cp -a -- "$TMP_DIR/grub.cfg.orig" "$(host_path "$GRUB_CONFIG")" || true
            printf 'Failed restoring GRUB; original files kept.\n' >&2
            exit 1
        fi
    fi

    rm -f -- "$(host_path "$SYSCTL_DROPIN")"
    printf 'Hibernation memory tuning removed.\n'
}

show_status() {
    printf '%s\n' '-- swap --'
    swapon --show --output NAME,TYPE,SIZE,USED,PRIO 2>/dev/null || true
    printf '%s\n' '-- zram --'
    zramctl 2>/dev/null || true
    printf '%s\n' '-- zswap & hibernation --'
    if [[ -r $(host_path "$ZSWAP_PARAM") ]]; then
        local zswap_state
        zswap_state=$(cat "$(host_path "$ZSWAP_PARAM")")
        printf 'zswap.enabled=%s\n' "$zswap_state"
        if [[ $zswap_state == Y ]] && [[ -e /dev/zram0 ]]; then
            printf 'note: zswap and zram0 are both active; run `sudo %s tune-hibernate` to disable zswap.\n' "$0"
        fi
    fi
    if [[ -r /sys/power/image_size ]]; then
        printf 'image_size=%s bytes\n' "$(cat /sys/power/image_size)"
    fi
    if [[ -r $(host_path "$SWAP_FILE") ]] && command -v filefrag >/dev/null 2>&1; then
        filefrag "$(host_path "$SWAP_FILE")" 2>/dev/null || true
    fi
    printf '%s\n' '-- logind capability --'
    busctl call org.freedesktop.login1 /org/freedesktop/login1 \
        org.freedesktop.login1.Manager CanHibernate 2>/dev/null || true
    busctl call org.freedesktop.login1 /org/freedesktop/login1 \
        org.freedesktop.login1.Manager CanSuspendThenHibernate 2>/dev/null || true
    printf '%s\n' '-- policy files --'
    for path in "$ZRAM_CONFIG" "$SYSCTL_DROPIN" "$SLEEP_DROPIN" "$LOGIND_DROPIN"; do
        [[ -e $(host_path "$path") ]] && printf '%s\n' "$path"
    done
    if [[ -r $(host_path "$GRUB_DEFAULT") ]]; then
        grep -E '^GRUB_CMDLINE_LINUX_DEFAULT=' "$(host_path "$GRUB_DEFAULT")" | head -n 1 || true
    fi
}

case "$ACTION" in
    status)
        show_status
        ;;
    tune-hibernate)
        shift
        for option in "$@"; do
            case "$option" in
                --dry-run) (( DRY_RUN == 0 )) || { printf 'duplicate --dry-run\n' >&2; exit 2; }; DRY_RUN=1 ;;
                *) printf 'unknown option: %s\n' "$option" >&2; exit 2 ;;
            esac
        done
        tune_hibernate
        ;;
    untune-hibernate)
        untune_hibernate
        ;;
    apply)
        require_root
        pacman -Qq zram-generator >/dev/null 2>&1 || {
            printf 'Install zram-generator first: sudo pacman -S --needed zram-generator\n' >&2
            exit 1
        }
        [[ $(findmnt -no FSTYPE /) == ext4 ]] || {
            printf 'Refusing: this migration was reviewed only for the current ext4 root.\n' >&2
            exit 1
        }
        [[ -d /sys/firmware/efi/efivars ]] || {
            printf 'Refusing: UEFI variables are unavailable; automatic resume cannot be used.\n' >&2
            exit 1
        }
        [[ ! -e "$SWAP_FILE" ]] || {
            printf 'Refusing to replace existing %s.\n' "$SWAP_FILE" >&2
            exit 1
        }
        available_kib=$(df --output=avail / | tail -n 1)
        (( available_kib >= 20 * 1024 * 1024 )) || {
            printf 'Refusing: root needs at least 20 GiB free for the swapfile and safety margin.\n' >&2
            exit 1
        }
        if [[ -e "$BACKUP_DIR" ]]; then
            printf 'Refusing to overwrite existing backup: %s\n' "$BACKUP_DIR" >&2
            exit 1
        fi
        mkdir -p -- "$BACKUP_DIR" "$(dirname "$SLEEP_DROPIN")" "$(dirname "$LOGIND_DROPIN")" "$(dirname "$SYSCTL_DROPIN")"
        backup_file "$FSTAB" fstab
        backup_file "$ZRAM_CONFIG" zram-generator.conf
        backup_file "$SYSCTL_DROPIN" sysctl-dropin.conf
        backup_file "$SLEEP_DROPIN" sleep-dropin.conf
        backup_file "$LOGIND_DROPIN" logind-dropin.conf
        APPLY_STARTED=true

        fallocate -l "$SWAP_SIZE" "$SWAP_FILE"
        chmod 600 "$SWAP_FILE"
        mkswap "$SWAP_FILE"
        printf '\n# kanso hibernation swap\n/swapfile none swap defaults,pri=10 0 0\n' >> "$FSTAB"
        swapon "$SWAP_FILE"

        printf '[zram0]\nzram-size = 4096\ncompression-algorithm = zstd\nswap-priority = 100\n' > "$ZRAM_CONFIG"
        printf '# Managed by Kanso: avoid multi-page swap readahead against zram.\nvm.page-cluster = 0\n' > "$SYSCTL_DROPIN"
        printf '[Sleep]\nHibernateDelaySec=45min\nHibernateOnACPower=yes\n' > "$SLEEP_DROPIN"
        printf '[Login]\nHandleLidSwitch=suspend-then-hibernate\nHandleLidSwitchExternalPower=suspend-then-hibernate\n' > "$LOGIND_DROPIN"

        systemctl daemon-reload
        systemctl start systemd-zram-setup@zram0.service
        tune_hibernate
        APPLY_STARTED=false
        printf '\nMemory migration applied. Reboot before relying on lid-close hibernation.\n'
        show_status
        ;;
    rollback)
        require_root
        [[ -d "$BACKUP_DIR" ]] || {
            printf 'Backup not found: %s\n' "$BACKUP_DIR" >&2
            exit 1
        }
        swapoff /dev/zram0 2>/dev/null || true
        systemctl stop systemd-zram-setup@zram0.service 2>/dev/null || true
        swapoff "$SWAP_FILE" 2>/dev/null || true
        restore_file "$FSTAB" fstab
        restore_file "$ZRAM_CONFIG" zram-generator.conf
        restore_file "$SYSCTL_DROPIN" sysctl-dropin.conf
        restore_file "$SLEEP_DROPIN" sleep-dropin.conf
        restore_file "$LOGIND_DROPIN" logind-dropin.conf
        if [[ -f "$SWAP_FILE" ]]; then
            rm -f -- "$SWAP_FILE"
        fi
        systemctl daemon-reload
        printf 'Memory migration rolled back. Reboot to complete rollback.\n'
        show_status
        ;;
    *)
        printf 'Usage: %s status|tune-hibernate [--dry-run]|untune-hibernate|apply|rollback\n' "$0" >&2
        exit 2
        ;;
esac
