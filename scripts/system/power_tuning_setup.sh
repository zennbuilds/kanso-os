#!/usr/bin/env bash
# Kanso OS dynamic TuneD + tuned-ppd migration, custom profiles, and complementary hardware power tuning.
set -Eeuo pipefail

ACTION=${1:-status}
DRY_RUN=0
SCRIPT_DIR=$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
BACKUP_DIR=/var/lib/kanso/power-tuning-backup

UDEV_RULE=/etc/udev/rules.d/85-kanso-power.rules
TMPFILES_CONF=/etc/tmpfiles.d/65-kanso-cpu-boost.conf
SYSCTL_CONF=/etc/sysctl.d/65-kanso-power.conf
MODPROBE_CONF=/etc/modprobe.d/65-kanso-power.conf
NM_WIFI_CONF=/etc/NetworkManager/conf.d/65-kanso-wifi-powersave.conf
FSTRIM_DROPIN=/etc/systemd/system/fstrim.service.d/60-kanso-power.conf
TUNED_PPD_CONF=/etc/tuned/ppd.conf
TUNED_PROFILES_DIR=/etc/tuned/profiles
KANSO_TUNED_PROFILES=(kanso-powersave kanso-balanced kanso-balanced-battery kanso-performance)

TEST_MODE=0
ROOT_PREFIX=
if [[ ${KANSO_POWER_TEST_MODE:-0} == 1 ]]; then
    TEST_MODE=1
    [[ -n ${KANSO_POWER_TEST_ROOT:-} && ${KANSO_POWER_TEST_ROOT} == /* && ${KANSO_POWER_TEST_ROOT} != / ]] || {
        printf 'Test mode requires KANSO_POWER_TEST_ROOT to be an absolute directory.\n' >&2
        exit 2
    }
    ROOT_PREFIX=$(CDPATH='' cd -- "$KANSO_POWER_TEST_ROOT" && pwd -P)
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

tuned_source_root() {
    if [[ -d "$SCRIPT_DIR/../../system/tuned/profiles" ]]; then
        printf '%s\n' "$(CDPATH='' cd -- "$SCRIPT_DIR/../../system/tuned" && pwd)"
        return 0
    fi
    if [[ -d "$SCRIPT_DIR/../../tuned/profiles" ]]; then
        printf '%s\n' "$(CDPATH='' cd -- "$SCRIPT_DIR/../../tuned" && pwd)"
        return 0
    fi
    if [[ -d /usr/share/kanso/tuned ]]; then
        printf '/usr/share/kanso/tuned\n'
        return 0
    fi
    return 1
}

install_atomic() {
    local content=$1 logical=$2 mode=$3 target tmp
    target=$(host_path "$logical")
    mkdir -p -- "$(dirname -- "$target")"
    tmp="$(dirname -- "$target")/.kanso-power.$$.$RANDOM"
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

is_intel_cpu() {
    grep -qi 'GenuineIntel' "$(host_path /proc/cpuinfo)" 2>/dev/null
}

has_nvidia_gpu() {
    if (( TEST_MODE == 1 )); then
        [[ "${KANSO_POWER_TEST_NVIDIA:-0}" == 1 ]]
        return $?
    fi
    command -v lspci >/dev/null 2>&1 && lspci -nn 2>/dev/null | grep -Eqi '(VGA|3D|Display).*NVIDIA'
}

has_intel_wifi() {
    if (( TEST_MODE == 1 )); then
        [[ "${KANSO_POWER_TEST_IWLWIFI:-0}" == 1 ]]
        return $?
    fi
    [[ -d /sys/module/iwlwifi ]] || (command -v lspci >/dev/null 2>&1 && lspci -nn 2>/dev/null | grep -Eqi 'Network controller.*Intel')
}

has_intel_gpu() {
    if (( TEST_MODE == 1 )); then
        [[ "${KANSO_POWER_TEST_I915:-0}" == 1 ]]
        return $?
    fi
    [[ -d /sys/module/i915 ]] || (command -v lspci >/dev/null 2>&1 && lspci -nn 2>/dev/null | grep -Eqi '(VGA|3D|Display).*Intel')
}

tuned_installed() {
    if (( TEST_MODE == 1 )); then
        [[ "${KANSO_POWER_TEST_TUNED:-0}" == 1 || -f "$(host_path "$TUNED_PPD_CONF")" ]]
        return $?
    fi
    [[ -f /usr/lib/systemd/system/tuned-ppd.service ]] || command -v tuned-adm >/dev/null 2>&1
}

install_tuned_profiles() {
    local src_root prof src_file content
    src_root=$(tuned_source_root) || {
        printf 'Kanso TuneD profile templates not found.\n' >&2
        return 1
    }
    backup_once "$TUNED_PPD_CONF" tuned-ppd.conf
    for prof in "${KANSO_TUNED_PROFILES[@]}"; do
        src_file="$src_root/profiles/$prof/tuned.conf"
        [[ -f "$src_file" ]] || continue
        backup_once "$TUNED_PROFILES_DIR/$prof/tuned.conf" "tuned-$prof.conf"
        content=$(cat -- "$src_file")
        install_atomic "$content" "$TUNED_PROFILES_DIR/$prof/tuned.conf" 0644
    done
    if [[ -f "$src_root/ppd.conf" ]]; then
        content=$(cat -- "$src_root/ppd.conf")
        install_atomic "$content" "$TUNED_PPD_CONF" 0644
    fi
}

show_status() {
    printf 'udev_rules: %s\n' "$( [[ -f $(host_path "$UDEV_RULE") ]] && printf 'installed' || printf 'absent' )"
    printf 'sysctl_conf: %s\n' "$( [[ -f $(host_path "$SYSCTL_CONF") ]] && printf 'installed' || printf 'absent' )"
    printf 'modprobe_conf: %s\n' "$( [[ -f $(host_path "$MODPROBE_CONF") ]] && printf 'installed' || printf 'absent' )"
    printf 'wifi_powersave: %s\n' "$( [[ -f $(host_path "$NM_WIFI_CONF") ]] && printf 'installed' || printf 'absent' )"
    printf 'cpu_boost_tmpfiles: %s\n' "$( [[ -f $(host_path "$TMPFILES_CONF") ]] && printf 'installed' || printf 'absent' )"
    printf 'tuned_ppd_conf: %s\n' "$( [[ -f $(host_path "$TUNED_PPD_CONF") ]] && (grep -q 'kanso-powersave' "$(host_path "$TUNED_PPD_CONF")" && printf 'kanso-mapped' || printf 'stock') || printf 'absent' )"
    if (( TEST_MODE == 0 )); then
        printf 'tuned: %s\n' "$(systemctl is-active tuned.service 2>/dev/null || printf 'inactive')"
        printf 'tuned-ppd: %s\n' "$(systemctl is-active tuned-ppd.service 2>/dev/null || printf 'inactive')"
        printf 'power-profiles-daemon: %s\n' "$(systemctl is-active power-profiles-daemon.service 2>/dev/null || printf 'inactive')"
        printf 'thermald: %s\n' "$(systemctl is-active thermald.service 2>/dev/null || printf 'inactive')"
    fi
}

apply() {
    local is_laptop=0 intel_cpu=0 nvidia_gpu=0 intel_wifi=0 intel_gpu=0 use_tuned=0
    has_battery && is_laptop=1
    is_intel_cpu && intel_cpu=1
    has_nvidia_gpu && nvidia_gpu=1
    has_intel_wifi && intel_wifi=1
    has_intel_gpu && intel_gpu=1
    tuned_installed && use_tuned=1

    local udev_content=$'# Managed by Kanso OS: safe hardware runtime power management.\n# Deliberately excludes USB HID devices so mice and keyboards never lag.\nACTION=="add", SUBSYSTEM=="pci", ATTR{power/control}=="on", ATTR{class}!="0x0c03*", TEST=="power/control", ATTR{power/control}="auto"\nACTION=="add", SUBSYSTEM=="scsi_host", KERNEL=="host*", TEST=="link_power_management_policy", ATTR{link_power_management_policy}="med_power_with_dipm"\n'

    local tmpfiles_content=$'# Managed by Kanso OS: allow Thermal Guard (wheel) to pause/resume CPU boost on overheat,\n# and allow the power daemon (wheel) to apply Ultra-only ASPM/panel savings.\nz /sys/devices/system/cpu/cpufreq/boost 0664 root wheel -\nz /sys/devices/system/cpu/intel_pstate/no_turbo 0664 root wheel -\nz /sys/module/pcie_aspm/parameters/policy 0664 root wheel -\nz /sys/class/drm/card*-*/amdgpu/panel_power_savings 0664 root wheel -\n'

    local sysctl_content=$'# Managed by Kanso OS: reduce idle timer wakeups and disk flushes.\nkernel.nmi_watchdog = 0\nvm.dirty_writeback_centisecs = 1500\nvm.stat_interval = 10\n'

    local fstrim_content=$'# Managed by Kanso OS: keep weekly SSD trims from stalling interactive resumes.\n[Service]\nIOSchedulingClass=idle\nCPUSchedulingPolicy=idle\n'
    if (( is_laptop == 1 )); then
        fstrim_content=$'# Managed by Kanso OS: never stall battery/hibernation resumes with SSD trims.\n[Unit]\nConditionACPower=true\n\n[Service]\nIOSchedulingClass=idle\nCPUSchedulingPolicy=idle\n'
    fi

    local modprobe_content=$'# Managed by Kanso OS: audio, wireless, and GPU power management.\noptions snd_hda_intel power_save=1 power_save_controller=Y\n'
    if (( intel_wifi == 1 )); then
        modprobe_content+=$'options iwlwifi power_save=1\noptions iwlmvm power_scheme=3\n'
    fi
    if (( intel_gpu == 1 )); then
        modprobe_content+=$'options i915 enable_fbc=1 enable_psr=1 enable_guc=2\n'
    fi
    if (( nvidia_gpu == 1 )); then
        modprobe_content+=$'options nvidia NVreg_DynamicPowerManagement=0x02 NVreg_PreserveVideoMemoryAllocations=1\n'
    fi

    local nm_content=$'# Managed by Kanso OS: enable Wi-Fi power save without disconnecting.\n[connection]\nwifi.powersave = 3\n'

    if (( DRY_RUN == 1 )); then
        printf 'Planned Kanso power tuning (laptop=%s intel_cpu=%s nvidia=%s intel_wifi=%s tuned=%s):\n' \
            "$is_laptop" "$intel_cpu" "$nvidia_gpu" "$intel_wifi" "$use_tuned"
        printf '  install %s\n' "$UDEV_RULE"
        printf '  install %s\n' "$TMPFILES_CONF"
        if (( use_tuned == 1 )); then
            printf '  install Kanso TuneD profiles + %s\n' "$TUNED_PPD_CONF"
        else
            printf '  install %s\n' "$SYSCTL_CONF"
        fi
        printf '  install %s\n' "$MODPROBE_CONF"
        (( is_laptop == 1 )) && printf '  install %s\n' "$NM_WIFI_CONF"
        (( intel_cpu == 1 )) && printf '  enable thermald.service (if installed)\n'
        (( nvidia_gpu == 1 )) && printf '  enable nvidia-suspend/hibernate/resume services (if installed)\n'
        return 0
    fi

    require_root
    backup_once "$UDEV_RULE" udev.rules
    backup_once "$TMPFILES_CONF" tmpfiles.conf
    backup_once "$SYSCTL_CONF" sysctl.conf
    backup_once "$MODPROBE_CONF" modprobe.conf
    backup_once "$NM_WIFI_CONF" nm-wifi.conf
    backup_once "$FSTRIM_DROPIN" fstrim-power.conf

    install_atomic "$udev_content" "$UDEV_RULE" 0644
    install_atomic "$tmpfiles_content" "$TMPFILES_CONF" 0644
    install_atomic "$modprobe_content" "$MODPROBE_CONF" 0644
    install_atomic "$fstrim_content" "$FSTRIM_DROPIN" 0644
    if (( is_laptop == 1 )); then
        install_atomic "$nm_content" "$NM_WIFI_CONF" 0644
    fi

    if (( use_tuned == 1 )); then
        # TuneD owns dynamic per-profile sysctls (powersave vs balanced vs performance).
        rm -f -- "$(host_path "$SYSCTL_CONF")"
        install_tuned_profiles
    else
        install_atomic "$sysctl_content" "$SYSCTL_CONF" 0644
    fi

    if (( TEST_MODE == 0 )); then
        [[ -f "$SYSCTL_CONF" ]] && sysctl -q -p "$SYSCTL_CONF" 2>/dev/null || true
        systemd-tmpfiles --create "$TMPFILES_CONF" 2>/dev/null || true
        udevadm control --reload-rules 2>/dev/null || true
        udevadm trigger --subsystem-match=pci --subsystem-match=scsi_host 2>/dev/null || true
        if (( is_laptop == 1 )); then
            systemctl reload NetworkManager.service 2>/dev/null || true
        fi
        systemctl daemon-reload 2>/dev/null || true
        if (( use_tuned == 1 )); then
            systemctl disable --now power-profiles-daemon.service 2>/dev/null || true
            systemctl enable --now tuned.service tuned-ppd.service 2>/dev/null || true
            systemctl restart tuned.service tuned-ppd.service 2>/dev/null || true
        fi
        if (( intel_cpu == 1 )) && systemctl list-unit-files thermald.service >/dev/null 2>&1; then
            systemctl enable --now thermald.service 2>/dev/null || true
        fi
        # Keep battery-mode-root synced and upgraded to event-driven wait.
        if [[ -f /etc/systemd/system/battery-mode.service && -x "$SCRIPT_DIR/battery_mode_root.sh" ]]; then
            local bmode_changed=0
            if ! cmp -s "$SCRIPT_DIR/battery_mode_root.sh" /usr/lib/kanso/libexec/battery-mode-root 2>/dev/null; then
                install -d -m 0755 /usr/lib/kanso/libexec
                install -m 0755 "$SCRIPT_DIR/battery_mode_root.sh" /usr/lib/kanso/libexec/battery-mode-root
                bmode_changed=1
            fi
            if ! grep -q 'KANSO_BATTERY_ROOT_EVENT_WAIT=1' /etc/systemd/system/battery-mode.service 2>/dev/null; then
                sed -i '/^Type=simple$/a Environment=KANSO_BATTERY_ROOT_EVENT_WAIT=1' /etc/systemd/system/battery-mode.service
                systemctl daemon-reload 2>/dev/null || true
                bmode_changed=1
            fi
            if (( bmode_changed == 1 )); then
                systemctl restart battery-mode.service 2>/dev/null || true
            fi
        fi
        # Upgrade legacy vm.page-cluster = 0 to 2 if hibernation swapfile drop-in exists.
        if [[ -f /etc/sysctl.d/60-kanso-memory.conf ]] && grep -q '^vm\.page-cluster = 0$' /etc/sysctl.d/60-kanso-memory.conf 2>/dev/null; then
            install_atomic $'# Managed by Kanso: balanced swap readahead for hybrid zram + hibernation swapfile.\nvm.page-cluster = 2\n' /etc/sysctl.d/60-kanso-memory.conf 0644
            sysctl -q -p /etc/sysctl.d/60-kanso-memory.conf 2>/dev/null || true
        fi
        if (( nvidia_gpu == 1 )); then
            for unit in nvidia-suspend.service nvidia-hibernate.service nvidia-resume.service; do
                systemctl list-unit-files "$unit" >/dev/null 2>&1 && systemctl enable "$unit" 2>/dev/null || true
            done
        fi
    fi

    printf 'Kanso system power tuning applied (laptop=%s, intel=%s, nvidia=%s, tuned=%s).\n' \
        "$is_laptop" "$intel_cpu" "$nvidia_gpu" "$use_tuned"
}

migrate_tuned() {
    if (( DRY_RUN == 1 )); then
        printf 'Planned TuneD migration:\n'
        printf '  install packages: tuned tuned-ppd (replaces power-profiles-daemon)\n'
        printf '  install Kanso profiles: %s\n' "${KANSO_TUNED_PROFILES[*]}"
        printf '  configure %s\n' "$TUNED_PPD_CONF"
        printf '  enable tuned.service + tuned-ppd.service\n'
        printf '  apply complementary Kanso hardware tuning\n'
        return 0
    fi

    require_root
    if (( TEST_MODE == 0 )); then
        command -v pacman >/dev/null 2>&1 || { printf 'pacman is required to install tuned-ppd.\n' >&2; exit 1; }
        systemctl stop power-profiles-daemon.service 2>/dev/null || true
        systemctl disable power-profiles-daemon.service 2>/dev/null || true
        # --ask 4 answers pacman's conflict-replacement prompt cleanly when replacing power-profiles-daemon.
        local pkgs=(tuned tuned-ppd inotify-tools)
        is_intel_cpu && pkgs+=(thermald)
        pacman -S --needed --noconfirm --ask 4 "${pkgs[@]}"
    fi

    KANSO_POWER_TEST_TUNED=1 apply
    printf 'Migrated to TuneD + tuned-ppd with Kanso dynamic power profiles.\n'
}

rollback() {
    require_root
    [[ -d "$(host_path "$BACKUP_DIR")" ]] || { printf 'No power-tuning backup exists.\n' >&2; exit 1; }
    restore_one "$UDEV_RULE" udev.rules
    restore_one "$TMPFILES_CONF" tmpfiles.conf
    restore_one "$SYSCTL_CONF" sysctl.conf
    restore_one "$MODPROBE_CONF" modprobe.conf
    restore_one "$NM_WIFI_CONF" nm-wifi.conf
    restore_one "$FSTRIM_DROPIN" fstrim-power.conf
    restore_one "$TUNED_PPD_CONF" tuned-ppd.conf
    for prof in "${KANSO_TUNED_PROFILES[@]}"; do
        restore_one "$TUNED_PROFILES_DIR/$prof/tuned.conf" "tuned-$prof.conf"
        rmdir "$(host_path "$TUNED_PROFILES_DIR/$prof")" 2>/dev/null || true
    done
    if (( TEST_MODE == 0 )); then
        for path in /sys/devices/system/cpu/cpufreq/boost /sys/devices/system/cpu/intel_pstate/no_turbo /sys/module/pcie_aspm/parameters/policy /sys/class/drm/card*-*/amdgpu/panel_power_savings; do
            [[ -e "$path" ]] && chown root:root "$path" && chmod 0644 "$path" 2>/dev/null || true
        done
        udevadm control --reload-rules 2>/dev/null || true
        sysctl --system >/dev/null 2>&1 || true
        if systemctl is-active --quiet tuned.service 2>/dev/null; then
            systemctl restart tuned.service tuned-ppd.service 2>/dev/null || true
        fi
    fi
    printf 'Kanso system power tuning rolled back.\n'
}

shift || true
case "$ACTION" in
    status) show_status ;;
    apply)
        while [[ $# -gt 0 ]]; do
            case "$1" in
                --dry-run) DRY_RUN=1; shift ;;
                *) printf 'Unknown option: %s\n' "$1" >&2; exit 2 ;;
            esac
        done
        apply
        ;;
    migrate-tuned)
        while [[ $# -gt 0 ]]; do
            case "$1" in
                --dry-run) DRY_RUN=1; shift ;;
                *) printf 'Unknown option: %s\n' "$1" >&2; exit 2 ;;
            esac
        done
        migrate_tuned
        ;;
    rollback) rollback ;;
    *)
        printf 'Usage: %s status|apply [--dry-run]|migrate-tuned [--dry-run]|rollback\n' "$0" >&2
        exit 2
        ;;
esac
