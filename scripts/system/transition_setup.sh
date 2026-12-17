#!/usr/bin/env bash
# Inspect or cleanly remove the retired Plymouth and hibernation splash setup.

set -Eeuo pipefail

ACTION=${1:-status}
DRY_RUN=0

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
CONFIG_HELPER=$SCRIPT_DIR/boot_config.py

MKINITCPIO_CONF=/etc/mkinitcpio.conf
GRUB_DEFAULT=/etc/default/grub
GRUB_CONFIG=/boot/grub/grub.cfg
PLYMOUTH_CONF=/etc/plymouth/plymouthd.conf
THEME_TARGET=/usr/share/plymouth/themes/zen-transition
SLEEP_HELPER_TARGET=/usr/local/libexec/zen-transition-sleep
SLEEP_HOOK_TARGET=/usr/lib/systemd/system-sleep/zen-transition
REBOOT_DROPIN_TARGET=/etc/systemd/system/plymouth-reboot.service.d/90-zen-transition.conf
QUIT_DROPIN_TARGET=/etc/systemd/system/plymouth-quit.service.d/90-zen-transition.conf
HIBERNATE_DROPIN_TARGET=/etc/systemd/system/systemd-hibernate.service.d/90-zen-transition.conf
BACKUP_DIR=/var/lib/dotfiles/transitions
LOCK_FILE=/run/lock/zen-transition-setup.lock

MANAGED_REMOVALS=(
    "$THEME_TARGET"
    "$SLEEP_HELPER_TARGET"
    "$SLEEP_HOOK_TARGET"
    "$REBOOT_DROPIN_TARGET"
    "$QUIT_DROPIN_TARGET"
    "$HIBERNATE_DROPIN_TARGET"
)

TEST_MODE=0
ROOT_PREFIX=
if [[ ${KANSO_TRANSITION_TEST_MODE:-0} == 1 ]]; then
    TEST_MODE=1
    [[ -n ${KANSO_TRANSITION_TEST_ROOT:-} && ${KANSO_TRANSITION_TEST_ROOT} == /* && ${KANSO_TRANSITION_TEST_ROOT} != / ]] || {
        printf 'Test mode requires KANSO_TRANSITION_TEST_ROOT to name an isolated absolute directory.\n' >&2
        exit 2
    }
    [[ -d $KANSO_TRANSITION_TEST_ROOT && ! -L $KANSO_TRANSITION_TEST_ROOT ]] || {
        printf 'The isolated test root must already exist and cannot be a symlink.\n' >&2
        exit 2
    }
    ROOT_PREFIX=$(CDPATH= cd -- "$KANSO_TRANSITION_TEST_ROOT" && pwd -P)
    [[ $ROOT_PREFIX != / ]] || { printf 'Refusing to use / as the test root.\n' >&2; exit 2; }
    if [[ -n ${KANSO_TRANSITION_TEST_SOURCE_ROOT:-} ]]; then
        CONFIG_HELPER=$KANSO_TRANSITION_TEST_SOURCE_ROOT/scripts/system/boot_config.py
    fi
fi

host_path() {
    if [[ -n $ROOT_PREFIX ]]; then printf '%s%s\n' "$ROOT_PREFIX" "$1"; else printf '%s\n' "$1"; fi
}

fail() {
    printf 'transition cleanup: %s\n' "$*" >&2
    return 1
}

require_root() {
    (( EUID == 0 || TEST_MODE == 1 )) || {
        printf 'Run this action with sudo.\n' >&2
        exit 1
    }
}

safe_ancestors() {
    local logical=$1 allow_missing=${2:-1} component current= prefix= index host
    local -a components
    [[ $logical == /* && $logical != *$'\n'* && $logical != *$'\t'* && $logical != *//* ]] || {
        fail "non-canonical target path: $logical"; return 1;
    }
    IFS=/ read -r -a components <<< "$logical"
    local last=$((${#components[@]} - 1))
    [[ -n $ROOT_PREFIX ]] && prefix=$ROOT_PREFIX
    for index in "${!components[@]}"; do
        component=${components[$index]}
        [[ -z $component ]] && continue
        [[ $component != . && $component != .. ]] || { fail "unsafe path component in $logical"; return 1; }
        current+="/$component"
        host="$prefix$current"
        if [[ -L $host ]]; then fail "refusing symbolic-link path component: $host"; return 1; fi
        if (( index != last )); then
            if [[ -e $host && ! -d $host ]]; then fail "path parent is not a directory: $host"; return 1; fi
            if [[ ! -e $host && $allow_missing == 0 ]]; then fail "path parent is missing: $host"; return 1; fi
        fi
    done
    return 0
}

regular_or_absent() {
    local path=$1 label=${2:-file}
    local logical=${path#"$ROOT_PREFIX"}
    [[ -n $ROOT_PREFIX ]] || logical=$path
    safe_ancestors "$logical" || return 1
    if [[ -L $path ]]; then fail "refusing symbolic-link $label: $path"; return 1; fi
    if [[ -e $path && ! -f $path && ! -d $path ]]; then fail "unsupported $label type: $path"; return 1; fi
    return 0
}

ensure_parent() {
    local logical=$1 parent current component
    local -a components
    parent=$(dirname -- "$logical")
    current=
    IFS=/ read -r -a components <<< "$parent"
    for component in "${components[@]}"; do
        [[ -z $component ]] && continue
        current+="/$component"
        if [[ -L $(host_path "$current") ]]; then fail "refusing symbolic-link parent: $(host_path "$current")"; return 1; fi
        if [[ ! -d $(host_path "$current") ]]; then
            [[ ! -e $(host_path "$current") ]] || { fail "path parent is not a directory: $(host_path "$current")"; return 1; }
            mkdir -- "$(host_path "$current")"
        fi
    done
}

acquire_lock() {
    local lock_host
    lock_host=$(host_path "$LOCK_FILE")
    regular_or_absent "$lock_host" 'operation lock' || return 1
    ensure_parent "$LOCK_FILE"
    exec 9>> "$lock_host"
    flock -n 9 || { fail 'another transition setup operation is active'; return 1; }
}

daemon_reload() {
    (( TEST_MODE == 1 )) && return 0
    systemctl daemon-reload
}

install_file_atomic() {
    local source=$1 logical=$2 mode=$3 target temp
    target=$(host_path "$logical")
    ensure_parent "$logical"
    temp="$(dirname -- "$target")/.zen-transition.$$.$RANDOM"
    install -m "$mode" -- "$source" "$temp"
    mv -f -- "$temp" "$target"
}

declare -a KERNEL_PRESETS=()
declare -a IMAGE_TARGETS=()
TMP_DIR=
REMOVE_ACTIVE=0
REMOVE_COMMITTED=0
declare -a SAVED_LOGICALS=()
declare -a SAVED_KEYS=()
declare -a SAVED_KINDS=()

cleanup_tmp() {
    [[ -z $TMP_DIR ]] || rm -rf -- "$TMP_DIR"
}

new_temp_dir() {
    TMP_DIR=$(mktemp -d "${TMPDIR:-/tmp}/zen-transition-remove.XXXXXXXX")
    trap cleanup_tmp EXIT
}

discover_presets() {
    local path name
    KERNEL_PRESETS=()
    for path in "$(host_path /etc/mkinitcpio.d/linux.preset)" "$(host_path /etc/mkinitcpio.d)"/*.preset; do
        [[ -e $path || -L $path ]] || continue
        name=$(basename -- "$path" .preset)
        [[ $name =~ ^[A-Za-z0-9_-]+$ ]] || { fail "unsafe kernel preset name: $name"; return 1; }
        [[ " ${KERNEL_PRESETS[*]} " != *" $name "* ]] || continue
        [[ -f $path && ! -L $path ]] || { fail "kernel preset is missing or unsafe: $path"; return 1; }
        regular_or_absent "$path" "kernel preset $name"
        KERNEL_PRESETS+=("$name")
    done
    IMAGE_TARGETS=()
    if (( ${#KERNEL_PRESETS[@]} > 0 )); then
        local -a preset_paths=()
        for name in "${KERNEL_PRESETS[@]}"; do
            preset_paths+=("$(host_path "/etc/mkinitcpio.d/$name.preset")")
        done
        mapfile -t IMAGE_TARGETS < <(/usr/bin/python3 "$CONFIG_HELPER" preset-images "${preset_paths[@]}")
        for path in "${IMAGE_TARGETS[@]}"; do
            regular_or_absent "$(host_path "$path")" "$path"
        done
    fi
}

status() {
    local path any=0
    printf 'Legacy Plymouth / loading-screen integration status\n'
    printf '  mkinitcpio HOOKS: '
    if [[ -r $(host_path "$MKINITCPIO_CONF") ]]; then
        grep -E '^[[:space:]]*HOOKS=' "$(host_path "$MKINITCPIO_CONF")" | head -n 1 || true
        grep -Eq '^[[:space:]]*HOOKS=.*\bplymouth\b' "$(host_path "$MKINITCPIO_CONF")" && any=1
    else
        printf 'unavailable\n'
    fi
    printf '  GRUB kernel arguments: '
    if [[ -r $(host_path "$GRUB_DEFAULT") ]]; then
        grep -E '^GRUB_CMDLINE_LINUX_DEFAULT=' "$(host_path "$GRUB_DEFAULT")" | head -n 1 || true
        grep -Eq '^GRUB_CMDLINE_LINUX_DEFAULT=.*\bsplash\b' "$(host_path "$GRUB_DEFAULT")" && any=1
        if grep -Eq '^GRUB_BACKGROUND=.*zen-transition' "$(host_path "$GRUB_DEFAULT")"; then
            printf '  GRUB background: zen-transition (legacy)\n'
            any=1
        fi
    else
        printf 'unavailable\n'
    fi
    if [[ -r $(host_path "$PLYMOUTH_CONF") ]] && grep -Eq '^[[:space:]]*Theme[[:space:]]*=[[:space:]]*zen-transition' "$(host_path "$PLYMOUTH_CONF")"; then
        printf '  Plymouth config: Theme=zen-transition (legacy)\n'
        any=1
    fi
    for path in "${MANAGED_REMOVALS[@]}"; do
        if [[ -e $(host_path "$path") || -L $(host_path "$path") ]]; then
            printf '  Legacy asset present: %s\n' "$path"
            any=1
        fi
    done
    if [[ -d $(host_path "$BACKUP_DIR") ]]; then
        printf '  Legacy backup directory: %s\n' "$BACKUP_DIR"
        any=1
    fi
    if (( any == 0 )); then
        printf '  State: clean (no Zen Plymouth or sleep-splash integration installed)\n'
    else
        printf '  Cleanup: run `sudo %s remove` to strip legacy Plymouth/sleep-splash hooks.\n' "$0"
    fi
}

save_for_recovery() {
    local key=$1 logical=$2 target
    target=$(host_path "$logical")
    regular_or_absent "$target" "$logical"
    SAVED_KEYS+=("$key")
    SAVED_LOGICALS+=("$logical")
    if [[ -e $target ]]; then
        SAVED_KINDS+=(present)
        cp -a -- "$target" "$TMP_DIR/backup/$key"
    else
        SAVED_KINDS+=(absent)
    fi
}

remove_error() {
    local rc=$? index logical key target
    trap - ERR INT TERM
    if (( REMOVE_ACTIVE == 1 && REMOVE_COMMITTED == 0 )); then
        for index in "${!SAVED_LOGICALS[@]}"; do
            logical=${SAVED_LOGICALS[$index]}
            key=${SAVED_KEYS[$index]}
            target=$(host_path "$logical")
            if [[ ${SAVED_KINDS[$index]} == present ]]; then
                rm -rf -- "$target"
                ensure_parent "$logical" || true
                cp -a -- "$TMP_DIR/backup/$key" "$target" || true
            else
                rm -rf -- "$target" || true
            fi
        done
        daemon_reload >/dev/null 2>&1 || true
        printf 'Transition cleanup failed; modified files and initramfs images were restored.\n' >&2
    fi
    cleanup_tmp
    exit "$rc"
}

files_equal() {
    if command -v cmp >/dev/null 2>&1; then
        cmp -s -- "$1" "$2"
    else
        /usr/bin/python3 -c 'import sys; from pathlib import Path; sys.exit(0 if Path(sys.argv[1]).read_bytes() == Path(sys.argv[2]).read_bytes() else 1)' "$1" "$2"
    fi
}

remove_integration() {
    local path mkinit_changed=0 grub_changed=0 plymouth_changed=0 units_changed=0 anything=0
    local stage_hooks stage_grub stage_plymouth grub_tmp
    new_temp_dir
    mkdir -m 0700 -- "$TMP_DIR/backup"

    stage_hooks=$TMP_DIR/mkinitcpio.conf.new
    stage_grub=$TMP_DIR/grub.default.new
    stage_plymouth=$TMP_DIR/plymouthd.conf.new

    if [[ -f $(host_path "$MKINITCPIO_CONF") ]]; then
        regular_or_absent "$(host_path "$MKINITCPIO_CONF")" "$MKINITCPIO_CONF"
        /usr/bin/python3 "$CONFIG_HELPER" remove-plymouth-hooks "$(host_path "$MKINITCPIO_CONF")" > "$stage_hooks"
        bash -n "$stage_hooks"
        if ! files_equal "$stage_hooks" "$(host_path "$MKINITCPIO_CONF")"; then
            mkinit_changed=1
            anything=1
        fi
    fi

    if [[ -f $(host_path "$GRUB_DEFAULT") ]]; then
        regular_or_absent "$(host_path "$GRUB_DEFAULT")" "$GRUB_DEFAULT"
        /usr/bin/python3 "$CONFIG_HELPER" remove-grub-plymouth "$(host_path "$GRUB_DEFAULT")" > "$stage_grub"
        bash -n "$stage_grub"
        if ! files_equal "$stage_grub" "$(host_path "$GRUB_DEFAULT")"; then
            grub_changed=1
            anything=1
        fi
    fi

    if [[ -f $(host_path "$PLYMOUTH_CONF") ]]; then
        regular_or_absent "$(host_path "$PLYMOUTH_CONF")" "$PLYMOUTH_CONF"
        /usr/bin/python3 "$CONFIG_HELPER" clear-plymouth-theme "$(host_path "$PLYMOUTH_CONF")" > "$stage_plymouth"
        if ! files_equal "$stage_plymouth" "$(host_path "$PLYMOUTH_CONF")"; then
            plymouth_changed=1
            anything=1
        fi
    fi

    local -a present_removals=()
    for path in "${MANAGED_REMOVALS[@]}"; do
        regular_or_absent "$(host_path "$path")" "$path"
        if [[ -e $(host_path "$path") ]]; then
            present_removals+=("$path")
            anything=1
            [[ $path == /etc/systemd/system/* ]] && units_changed=1
        fi
    done
    local has_backup_dir=0
    if [[ -d $(host_path "$BACKUP_DIR") && ! -L $(host_path "$BACKUP_DIR") ]]; then
        has_backup_dir=1
        anything=1
    fi

    if (( mkinit_changed == 1 )); then
        discover_presets
        (( ${#KERNEL_PRESETS[@]} > 0 )) || { fail 'no installed mkinitcpio kernel presets were found'; return 1; }
    fi

    if (( DRY_RUN == 1 )); then
        if (( anything == 0 )); then
            printf 'Nothing to remove; no Zen Plymouth or sleep-splash integration is present.\n'
            return 0
        fi
        printf 'Planned transition cleanup:\n'
        if (( mkinit_changed == 1 )); then
            printf '  Update %s (remove plymouth hook)\n' "$MKINITCPIO_CONF"
            printf '    before: '; grep -E '^[[:space:]]*HOOKS=' "$(host_path "$MKINITCPIO_CONF")" | head -n 1 || true
            printf '    after:  '; grep -E '^[[:space:]]*HOOKS=' "$stage_hooks" | head -n 1 || true
            printf '  Rebuild initramfs presets: %s\n' "${KERNEL_PRESETS[*]}"
        fi
        if (( grub_changed == 1 )); then
            printf '  Update %s (remove splash and zen-transition background)\n' "$GRUB_DEFAULT"
            printf '    before: '; grep -E '^GRUB_CMDLINE_LINUX_DEFAULT=' "$(host_path "$GRUB_DEFAULT")" | head -n 1 || true
            printf '    after:  '; grep -E '^GRUB_CMDLINE_LINUX_DEFAULT=' "$stage_grub" | head -n 1 || true
            printf '  Regenerate %s\n' "$GRUB_CONFIG"
        fi
        if (( plymouth_changed == 1 )); then
            printf '  Update %s (clear Theme=zen-transition)\n' "$PLYMOUTH_CONF"
        fi
        for path in "${present_removals[@]}"; do
            printf '  Remove %s\n' "$path"
        done
        if (( has_backup_dir == 1 )); then
            printf '  Remove legacy backup directory %s\n' "$BACKUP_DIR"
        fi
        return 0
    fi

    require_root
    acquire_lock
    if (( anything == 0 )); then
        printf 'Nothing to remove; no Zen Plymouth or sleep-splash integration is present.\n'
        return 0
    fi

    if (( TEST_MODE == 0 )); then
        if (( mkinit_changed == 1 )); then
            command -v mkinitcpio >/dev/null 2>&1 || { fail 'mkinitcpio is unavailable'; return 1; }
        fi
        if (( grub_changed == 1 )); then
            command -v grub-mkconfig >/dev/null 2>&1 || { fail 'grub-mkconfig is unavailable'; return 1; }
            command -v grub-script-check >/dev/null 2>&1 || { fail 'grub-script-check is unavailable'; return 1; }
        fi
    fi

    REMOVE_ACTIVE=1
    trap remove_error ERR INT TERM

    local index=0
    if (( mkinit_changed == 1 )); then
        save_for_recovery mkinitcpio-conf "$MKINITCPIO_CONF"
        for path in "${IMAGE_TARGETS[@]}"; do
            ((index += 1))
            save_for_recovery "image-$index" "$path"
        done
    fi
    if (( grub_changed == 1 )); then
        save_for_recovery grub-default "$GRUB_DEFAULT"
        save_for_recovery grub-config "$GRUB_CONFIG"
    fi
    if (( plymouth_changed == 1 )); then
        save_for_recovery plymouth-conf "$PLYMOUTH_CONF"
    fi
    for path in "${present_removals[@]}"; do
        ((index += 1))
        save_for_recovery "removed-$index" "$path"
    done

    for path in "${present_removals[@]}"; do
        rm -rf -- "$(host_path "$path")"
        if [[ $path == /etc/systemd/system/*.d/* ]]; then
            rmdir -- "$(dirname -- "$(host_path "$path")")" 2>/dev/null || true
        fi
    done

    if (( plymouth_changed == 1 )); then
        install_file_atomic "$stage_plymouth" "$PLYMOUTH_CONF" 0644
    fi
    if (( grub_changed == 1 )); then
        install_file_atomic "$stage_grub" "$GRUB_DEFAULT" 0644
        grub_tmp=$TMP_DIR/grub.cfg.new
        grub-mkconfig -o "$grub_tmp"
        grub-script-check "$grub_tmp"
        install_file_atomic "$grub_tmp" "$GRUB_CONFIG" 0600
    fi
    if (( mkinit_changed == 1 )); then
        install_file_atomic "$stage_hooks" "$MKINITCPIO_CONF" 0644
        local preset
        for preset in "${KERNEL_PRESETS[@]}"; do
            mkinitcpio -p "$preset"
        done
        for path in "${IMAGE_TARGETS[@]}"; do
            [[ -s $(host_path "$path") && ! -L $(host_path "$path") ]] || {
                fail "mkinitcpio did not produce a non-empty image: $path"
                return 1
            }
        done
    fi
    if (( units_changed == 1 )); then
        daemon_reload
    fi
    if (( has_backup_dir == 1 )); then
        safe_ancestors "$BACKUP_DIR" 0
        rm -rf -- "$(host_path "$BACKUP_DIR")"
    fi

    REMOVE_COMMITTED=1
    REMOVE_ACTIVE=0
    trap cleanup_tmp EXIT
    printf 'Removed legacy Plymouth and hibernation splash integration. Reboot to boot without Plymouth.\n'
}

case "$ACTION" in
    status)
        [[ $# == 0 || $# == 1 ]] || { printf 'status accepts no options\n' >&2; exit 2; }
        status
        ;;
    remove|rollback)
        shift
        for option in "$@"; do
            case "$option" in
                --dry-run) (( DRY_RUN == 0 )) || { printf 'duplicate --dry-run\n' >&2; exit 2; }; DRY_RUN=1 ;;
                *) printf 'unknown option: %s\n' "$option" >&2; exit 2 ;;
            esac
        done
        remove_integration
        ;;
    dry-run)
        [[ $# == 1 ]] || { printf 'dry-run accepts no options\n' >&2; exit 2; }
        DRY_RUN=1
        remove_integration
        ;;
    *)
        printf 'Usage: %s status|dry-run|remove [--dry-run]|rollback [--dry-run]\n' "$0" >&2
        exit 2
        ;;
esac
