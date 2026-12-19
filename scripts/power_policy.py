"""Cross-vendor power capabilities, telemetry, validation, and policy helpers."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import re
from typing import Any

PROFILE_ORDER = ('power-saver', 'balanced', 'performance')
ULTRA_POWER_SAVER = 'ultra-power-saver'
ALL_PROFILES_ORDER = (ULTRA_POWER_SAVER, *PROFILE_ORDER)
ULTRA_DISCLAIMER_TITLE = 'Enable Ultra Power Saver?'
ULTRA_DISCLAIMER_BODY = (
    'This mode deactivates CPU Turbo Boost and reduces visual effects to maximize battery life. '
    'It can cause an unresponsive or laggy experience, especially under load.'
)
IDLE_KEYS = ('screensaver', 'lock', 'screen', 'sleep', 'hibernate')

BATTERY_IDLE_DEFAULTS = {
    'screensaver': 300,
    'lock': 300,
    'screen': 300,
    'sleep': 900,
    'hibernate': 0,
}

POWER_DEFAULTS = {
    'ac_profile': 'balanced',
    'battery_profile': 'power-saver',
    'auto_profile': True,
    'lower_refresh_profiles': ['power-saver'],
    'dim_on_battery': True,
    'battery_idle': deepcopy(BATTERY_IDLE_DEFAULTS),
    'hibernate_delay_min': 45,
}

THERMAL_DEFAULTS = {
    'enabled': True,
    'max_temp_c': 85,
    'step_down_profile': True,
    'disable_boost_on_overheat': True,
    'restore_profile': True,
}

# SMBIOS chassis types representing portable / battery-powered form factors.
LAPTOP_CHASSIS_TYPES = {8, 9, 10, 11, 14, 30, 31, 32}

INTERNAL_OUTPUT_PREFIXES = ('eDP-', 'LVDS-', 'DSI-')

CPU_HWMON_DRIVERS = (
    'coretemp',
    'k10temp',
    'zenpower',
    'zenpower3',
    'zenpower5',
    'thinkpad',
    'dell_smm',
    'asus-ec-sensors',
    'asus_ec_sensors',
    'gigabyte_wmi',
    'nct6775',
    'nct6776',
    'nct6779',
    'nct6791',
    'nct6792',
    'nct6793',
    'nct6795',
    'nct6797',
    'nct6798',
    'nct6799',
)
GPU_HWMON_DRIVERS = ('amdgpu', 'nouveau', 'radeon', 'xe', 'i915')


def validate_power(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError('Invalid power policy settings.')
    result = deepcopy(POWER_DEFAULTS)
    for key, item in value.items():
        if key == 'battery_idle':
            continue
        result[key] = deepcopy(item)
    for legacy_key, list_key in (
        ('lower_refresh_on_battery', 'lower_refresh_profiles'),
    ):
        if legacy_key in value and list_key not in value:
            flag = value[legacy_key]
            if type(flag) is not bool:
                raise ValueError(f'Invalid boolean power setting: {legacy_key}.')
            result[list_key] = ['power-saver'] if flag else []
        result.pop(legacy_key, None)
    # Effects reduction is Ultra-only and no longer a stored preference;
    # drop the retired keys so older saved settings normalize cleanly.
    result.pop('reduce_effects_profiles', None)
    result.pop('reduce_effects_on_battery', None)
    for key in ('ac_profile', 'battery_profile'):
        if result[key] not in PROFILE_ORDER:
            raise ValueError('Choose an available power profile.')
    for key in ('auto_profile', 'dim_on_battery'):
        if type(result[key]) is not bool:
            raise ValueError(f'Invalid boolean power setting: {key}.')
    for list_key in ('lower_refresh_profiles',):
        raw_list = result.get(list_key)
        if not isinstance(raw_list, (list, tuple)):
            raise ValueError(f'Invalid profile selection for {list_key}.')
        if any(not isinstance(item, str) or item not in PROFILE_ORDER for item in raw_list):
            raise ValueError('Choose available power profiles.')
        result[list_key] = [p for p in PROFILE_ORDER if p in raw_list]
    delay = result['hibernate_delay_min']
    if type(delay) is not int or not 5 <= delay <= 720:
        raise ValueError('Choose a hibernation delay from 5 to 720 minutes.')
    battery_idle = value.get('battery_idle')
    if battery_idle is not None:
        if not isinstance(battery_idle, dict):
            raise ValueError('Invalid battery idle timeouts.')
        merged_idle = deepcopy(BATTERY_IDLE_DEFAULTS)
        for key, seconds in battery_idle.items():
            if key not in IDLE_KEYS or type(seconds) is not int or not 0 <= seconds <= 86400:
                raise ValueError('Invalid battery sleep timeout.')
            merged_idle[key] = seconds
        result['battery_idle'] = merged_idle
    return result


def validate_thermal(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError('Invalid thermal guard settings.')
    result = {**deepcopy(THERMAL_DEFAULTS), **deepcopy(value)}
    for key in ('enabled', 'step_down_profile', 'disable_boost_on_overheat', 'restore_profile'):
        if type(result[key]) is not bool:
            raise ValueError(f'Invalid thermal guard option: {key}.')
    temp = result['max_temp_c']
    if type(temp) is not int or not 65 <= temp <= 98:
        raise ValueError('Choose a maximum CPU temperature from 65°C to 98°C.')
    return result


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding='utf-8').strip()
    except OSError:
        return None


def _read_int(path: Path) -> int | None:
    raw = _read_text(path)
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _is_system_battery(path: Path) -> bool:
    if not path.is_dir():
        return False
    if _read_text(path / 'type') != 'Battery':
        return False
    if _read_text(path / 'scope') == 'Device':
        return False
    if _read_text(path / 'present') == '0':
        return False
    return True


def _battery_sort_key(path: Path) -> tuple[int, str]:
    if path.name == 'BAT0':
        return (0, path.name)
    if path.name == 'BAT1':
        return (1, path.name)
    return (2, path.name)


def discover_batteries(power_root: Path = Path('/sys/class/power_supply')) -> list[dict[str, Any]]:
    if not power_root.is_dir():
        return []
    result: list[dict[str, Any]] = []
    for path in sorted(power_root.iterdir(), key=_battery_sort_key):
        if not _is_system_battery(path):
            continue
        capacity = _read_int(path / 'capacity')
        if capacity is None or not 0 <= capacity <= 100:
            continue
        status = _read_text(path / 'status') or 'Unknown'

        # Read energy/power in µWh / µW, falling back to charge (µAh) × voltage (µV).
        voltage_uv = _read_int(path / 'voltage_now')
        power_uw = _read_int(path / 'power_now')
        if power_uw is None and voltage_uv and voltage_uv > 0:
            current_ua = _read_int(path / 'current_now')
            if current_ua is not None:
                power_uw = abs(current_ua) * voltage_uv // 1_000_000
        power_watts = round(abs(power_uw) / 1_000_000, 2) if power_uw is not None and power_uw > 0 else None

        energy_now_uwh = _read_int(path / 'energy_now')
        energy_full_uwh = _read_int(path / 'energy_full')
        energy_design_uwh = _read_int(path / 'energy_full_design')
        if energy_now_uwh is None and voltage_uv and voltage_uv > 0:
            charge_now = _read_int(path / 'charge_now')
            charge_full = _read_int(path / 'charge_full')
            charge_design = _read_int(path / 'charge_full_design')
            v_design = _read_int(path / 'voltage_min_design') or voltage_uv
            if charge_now is not None:
                energy_now_uwh = charge_now * v_design // 1_000_000
            if charge_full is not None:
                energy_full_uwh = charge_full * v_design // 1_000_000
            if charge_design is not None:
                energy_design_uwh = charge_design * v_design // 1_000_000

        energy_now_wh = round(energy_now_uwh / 1_000_000, 2) if energy_now_uwh is not None else None
        energy_full_wh = round(energy_full_uwh / 1_000_000, 2) if energy_full_uwh is not None else None
        energy_design_wh = round(energy_design_uwh / 1_000_000, 2) if energy_design_uwh is not None else None

        health_pct = None
        if energy_full_uwh and energy_design_uwh and energy_design_uwh > 0:
            health_pct = min(100, max(1, round(100 * energy_full_uwh / energy_design_uwh)))

        cycles = _read_int(path / 'cycle_count')
        if cycles is not None and cycles < 0:
            cycles = None

        time_remaining_min = None
        if power_watts and power_watts >= 0.5 and energy_now_wh is not None:
            if status.casefold() == 'discharging':
                time_remaining_min = max(1, round((energy_now_wh / power_watts) * 60))
            elif status.casefold() == 'charging' and energy_full_wh is not None and energy_full_wh > energy_now_wh:
                time_remaining_min = max(1, round(((energy_full_wh - energy_now_wh) / power_watts) * 60))

        result.append({
            'name': path.name,
            'capacity': capacity,
            'status': status,
            'power_watts': power_watts,
            'energy_now_wh': energy_now_wh,
            'energy_full_wh': energy_full_wh,
            'energy_full_design_wh': energy_design_wh,
            'health_pct': health_pct,
            'cycle_count': cycles,
            'time_remaining_min': time_remaining_min,
        })
    return result


def format_duration_minutes(minutes: int | None) -> str:
    if not minutes or minutes <= 0:
        return ''
    hours, mins = divmod(int(minutes), 60)
    if hours and mins:
        return f'{hours}h {mins}m'
    if hours:
        return f'{hours}h'
    return f'{mins}m'


def detect_ac_online(power_root: Path = Path('/sys/class/power_supply')) -> bool | None:
    if not power_root.is_dir():
        return None
    saw_supply = False
    for path in sorted(power_root.iterdir()):
        if not path.is_dir():
            continue
        supply_type = _read_text(path / 'type')
        if not supply_type or supply_type == 'Battery':
            continue
        online = _read_text(path / 'online')
        if online in {'0', '1'}:
            saw_supply = True
            if online == '1':
                return True
    return False if saw_supply else None


def detect_form_factor(
    power_root: Path = Path('/sys/class/power_supply'),
    dmi_root: Path = Path('/sys/class/dmi/id'),
) -> str:
    if discover_batteries(power_root):
        return 'laptop'
    chassis = _read_int(dmi_root / 'chassis_type')
    if chassis in LAPTOP_CHASSIS_TYPES:
        return 'laptop'
    return 'desktop'


def _find_conservation_path(platform_root: Path = Path('/sys/bus/platform/drivers/ideapad_acpi')) -> Path | None:
    if not platform_root.is_dir():
        return None
    for entry in sorted(platform_root.iterdir()):
        candidate = entry / 'conservation_mode'
        if candidate.is_file():
            return candidate
    return None


def detect_charge_capability(
    power_root: Path = Path('/sys/class/power_supply'),
    platform_root: Path = Path('/sys/bus/platform/drivers/ideapad_acpi'),
) -> dict[str, Any]:
    """Detect charge-limit capabilities across ThinkPad, ASUS, Framework, MSI, Acer, Dell, IdeaPad, etc."""
    candidates: list[Path] = []
    if power_root.is_dir():
        candidates = [p for p in sorted(power_root.iterdir(), key=_battery_sort_key) if _is_system_battery(p)]

    def _read_thresh(bat: Path, names: tuple[str, ...]) -> int | None:
        for key in names:
            val = _read_int(bat / key)
            if val is not None and 0 <= val <= 100:
                return val
        return None

    # Pass 1: full start+end threshold battery (ThinkPad, etc.).
    for bat in candidates:
        start = _read_thresh(bat, ('charge_control_start_threshold', 'charge_start_threshold'))
        end = _read_thresh(bat, ('charge_control_end_threshold', 'charge_stop_threshold'))
        if start is not None and end is not None and start <= end:
            return {
                'mode': 'start_end',
                'battery': bat.name,
                'start': start,
                'end': end,
                'conservation_path': None,
                'conservation_enabled': None,
            }

    # Pass 2: end-only threshold battery (ASUS, Framework, MSI, Acer, Dell, Samsung, System76, etc.).
    for bat in candidates:
        end = _read_thresh(bat, ('charge_control_end_threshold', 'charge_stop_threshold'))
        if end is not None:
            return {
                'mode': 'end_only',
                'battery': bat.name,
                'start': None,
                'end': end,
                'conservation_path': None,
                'conservation_enabled': None,
            }

    # Pass 3: binary firmware conservation mode (Lenovo IdeaPad/Legion).
    conservation = _find_conservation_path(platform_root)
    if conservation is not None:
        val = _read_int(conservation)
        return {
            'mode': 'conservation',
            'battery': candidates[0].name if candidates else None,
            'start': None,
            'end': None,
            'conservation_path': str(conservation),
            'conservation_enabled': bool(val == 1) if val is not None else False,
        }

    return {
        'mode': 'none',
        'battery': candidates[0].name if candidates else None,
        'start': None,
        'end': None,
        'conservation_path': None,
        'conservation_enabled': None,
    }


def detect_sleep_modes(
    power_dir: Path = Path('/sys/power'),
    sleep_dropin: Path = Path('/etc/systemd/sleep.conf.d/60-kanso-sleep-mode.conf'),
) -> dict[str, Any]:
    raw = _read_text(power_dir / 'mem_sleep') or ''
    available: list[str] = []
    active = ''
    for token in raw.split():
        if token.startswith('[') and token.endswith(']'):
            name = token[1:-1]
            active = name
            available.append(name)
        else:
            available.append(token)
    configured = 'auto'
    dropin_text = _read_text(sleep_dropin) or ''
    match = re.search(r'^\s*MemorySleepMode\s*=\s*(\S+)', dropin_text, re.MULTILINE)
    if match and match.group(1) in {'s2idle', 'deep'}:
        configured = match.group(1)
    supports_deep = 'deep' in available
    supports_s2idle = 's2idle' in available
    return {
        'available': available,
        'active': active,
        'supports_deep': supports_deep,
        'supports_s2idle': supports_s2idle,
        'can_switch': supports_deep and supports_s2idle,
        'configured': configured,
    }


def detect_wakeup_triggers(wakeup_path: Path = Path('/proc/acpi/wakeup')) -> list[dict[str, Any]]:
    raw = _read_text(wakeup_path)
    if not raw:
        return []
    items: list[dict[str, Any]] = []
    for line in raw.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 3:
            continue
        device = parts[0]
        s_state = parts[1]
        status = parts[2].lstrip('*').lower()
        sysfs = parts[3] if len(parts) > 3 else ''
        is_usb = bool(re.match(r'^(XHC|EHC|UHC|TXHC|USB)', device, re.IGNORECASE))
        items.append({
            'device': device,
            's_state': s_state,
            'enabled': status == 'enabled',
            'sysfs': sysfs,
            'is_usb': is_usb,
        })
    return items


def read_temperatures(hwmon_root: Path = Path('/sys/class/hwmon')) -> dict[str, Any]:
    """Read highest valid CPU temperature across Intel, AMD, ThinkPad, Dell, ASUS, desktop Super-IO, and ACPI."""
    if not hwmon_root.is_dir():
        return {'cpu_c': None, 'cpu_sensor': None, 'gpu_c': None, 'gpu_sensor': None}

    cpu_max = 0
    cpu_sensor = None
    acpi_max = 0
    gpu_max = 0
    gpu_sensor = None

    for hwmon in sorted(hwmon_root.glob('hwmon*')):
        name = _read_text(hwmon / 'name')
        if not name:
            continue
        is_cpu = name in CPU_HWMON_DRIVERS or name.startswith('it87')
        is_acpi = name == 'acpitz'
        is_gpu = name in GPU_HWMON_DRIVERS
        if not (is_cpu or is_acpi or is_gpu):
            continue
        for temp_input in sorted(hwmon.glob('temp*_input')):
            value = _read_int(temp_input)
            if value is None or not 10_000 <= value <= 125_000:
                continue
            if is_cpu and value > cpu_max:
                cpu_max = value
                cpu_sensor = name
            elif is_acpi and value > acpi_max:
                acpi_max = value
            elif is_gpu and value > gpu_max:
                gpu_max = value
                gpu_sensor = name

    if cpu_max == 0 and acpi_max > 0:
        cpu_max = acpi_max
        cpu_sensor = 'acpitz'

    return {
        'cpu_c': round(cpu_max / 1000, 1) if cpu_max > 0 else None,
        'cpu_sensor': cpu_sensor,
        'gpu_c': round(gpu_max / 1000, 1) if gpu_max > 0 else None,
        'gpu_sensor': gpu_sensor,
    }


def read_boost_state(cpu_root: Path = Path('/sys/devices/system/cpu')) -> dict[str, Any]:
    import os

    intel_path = cpu_root / 'intel_pstate' / 'no_turbo'
    if intel_path.is_file():
        val = _read_int(intel_path)
        return {
            'supported': True,
            'kind': 'intel_no_turbo',
            'path': str(intel_path),
            'enabled': (val == 0) if val is not None else None,
            'writable': os.access(intel_path, os.W_OK),
        }
    generic_path = cpu_root / 'cpufreq' / 'boost'
    if generic_path.is_file():
        val = _read_int(generic_path)
        return {
            'supported': True,
            'kind': 'cpufreq_boost',
            'path': str(generic_path),
            'enabled': (val == 1) if val is not None else None,
            'writable': os.access(generic_path, os.W_OK),
        }
    return {
        'supported': False,
        'kind': None,
        'path': None,
        'enabled': None,
        'writable': False,
    }


def set_boost_enabled(enabled: bool, cpu_root: Path = Path('/sys/devices/system/cpu')) -> bool:
    state = read_boost_state(cpu_root)
    if not state['supported'] or not state['path']:
        return False
    target = Path(state['path'])
    raw = ('0' if enabled else '1') if state['kind'] == 'intel_no_turbo' else ('1' if enabled else '0')
    try:
        target.write_text(raw + '\n', encoding='utf-8')
        return True
    except OSError:
        return False


# Aggressive Ultra-only sysfs toggles. Deliberately NOT in the TuneD profiles:
# PCIe ASPM ``powersave`` (not ``powersupersave``, which caused resume stalls)
# and AMD eDP panel power savings 3 (the level upstream tuned's powersave
# profile uses) trade resume/color margins that everyday profiles must not
# spend. Writes are best-effort: the files are root-owned unless the power
# tuning helper's tmpfiles drop-in made them wheel-writable.
ULTRA_ASPM_POLICY = 'powersave'
ULTRA_PANEL_POWER_SAVINGS = '3'


def _parse_aspm_policy(raw: str | None) -> str | None:
    if not raw:
        return None
    for token in raw.split():
        if token.startswith('[') and token.endswith(']'):
            return token[1:-1]
    return None


def apply_ultra_aggressive_sysfs(
    aspm_path: Path = Path('/sys/module/pcie_aspm/parameters/policy'),
    drm_root: Path = Path('/sys/class/drm'),
) -> dict[str, str]:
    """Apply Ultra-only ASPM/panel savings; return {path: previous value} for restore."""
    import os

    saved: dict[str, str] = {}
    targets: list[tuple[Path, str]] = [(aspm_path, ULTRA_ASPM_POLICY)]
    if drm_root.is_dir():
        for connector in sorted(drm_root.glob('card*-*')):
            panel = connector / 'amdgpu' / 'panel_power_savings'
            if panel.is_file():
                targets.append((panel, ULTRA_PANEL_POWER_SAVINGS))
    for path, value in targets:
        if not os.access(path, os.W_OK):
            continue
        previous = _parse_aspm_policy(_read_text(path)) if path == aspm_path else _read_text(path)
        if previous is None or previous == value:
            continue
        try:
            path.write_text(value + '\n', encoding='utf-8')
            saved[str(path)] = previous
        except OSError:
            continue
    return saved


def restore_ultra_aggressive_sysfs(saved: dict[str, str] | None) -> None:
    """Restore values captured by apply_ultra_aggressive_sysfs (best-effort)."""
    for raw_path, previous in (saved or {}).items():
        try:
            Path(raw_path).write_text(previous + '\n', encoding='utf-8')
        except OSError:
            continue


def detect_power_tuning_status(
    etc_root: Path = Path('/etc'),
    cpu_root: Path = Path('/sys/devices/system/cpu'),
) -> dict[str, Any]:
    udev_ok = (etc_root / 'udev/rules.d/85-kanso-power.rules').is_file()
    sysctl_ok = (etc_root / 'sysctl.d/65-kanso-power.conf').is_file()
    modprobe_ok = (etc_root / 'modprobe.d/65-kanso-power.conf').is_file()
    wifi_ok = (etc_root / 'NetworkManager/conf.d/65-kanso-wifi-powersave.conf').is_file()
    tuned_ppd_conf = etc_root / 'tuned/ppd.conf'
    tuned_configured = (
        tuned_ppd_conf.is_file()
        and 'kanso-powersave' in (_read_text(tuned_ppd_conf) or '')
    )
    boost = read_boost_state(cpu_root)
    return {
        'udev_installed': udev_ok,
        'sysctl_installed': sysctl_ok,
        'modprobe_installed': modprobe_ok,
        'wifi_powersave_installed': wifi_ok,
        'tuned_configured': tuned_configured,
        'boost_supported': boost['supported'],
        'boost_writable': boost['writable'],
        'active': (udev_ok and (sysctl_ok or tuned_configured)),
    }


_PPD_BUS_TARGETS = (
    ('org.freedesktop.UPower.PowerProfiles', '/org/freedesktop/UPower/PowerProfiles', 'org.freedesktop.UPower.PowerProfiles'),
    ('net.hadess.PowerProfiles', '/net/hadess/PowerProfiles', 'net.hadess.PowerProfiles'),
)


def read_power_profiles_dbus() -> tuple[str, list[str]] | None:
    """Read active & available profiles directly over D-Bus (works for both tuned-ppd and PPD)."""
    try:
        from gi.repository import Gio, GLib
        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
    except Exception:
        return None
    for name, path, iface in _PPD_BUS_TARGETS:
        try:
            props = bus.call_sync(
                name, path, 'org.freedesktop.DBus.Properties', 'GetAll',
                GLib.Variant('(s)', (iface,)), GLib.VariantType('(a{sv})'),
                Gio.DBusCallFlags.NONE, 1000, None,
            ).unpack()[0]
            active = str(props.get('ActiveProfile') or '')
            available = {str(item.get('Profile')) for item in props.get('Profiles', []) if isinstance(item, dict)}
            profiles = [p for p in PROFILE_ORDER if p in available]
            if active and profiles:
                return active, profiles
        except Exception:
            continue
    return None


def set_power_profile_dbus(profile: str) -> bool:
    """Set ActiveProfile directly over D-Bus (works natively on tuned-ppd even without powerprofilesctl)."""
    if profile not in PROFILE_ORDER:
        return False
    try:
        from gi.repository import Gio, GLib
        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
    except Exception:
        return False
    for name, path, iface in _PPD_BUS_TARGETS:
        try:
            bus.call_sync(
                name, path, 'org.freedesktop.DBus.Properties', 'Set',
                GLib.Variant('(ssv)', (iface, 'ActiveProfile', GLib.Variant('s', profile))),
                None, Gio.DBusCallFlags.NONE, 3000, None,
            )
            return True
        except Exception:
            continue
    return False


def ultra_powersaver_flag_path() -> Path:
    import os
    runtime = Path(os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}'))
    return runtime / 'kanso-ultra-powersaver'


def is_ultra_power_saver_active(flag_path: Path | None = None) -> bool:
    return (flag_path or ultra_powersaver_flag_path()).is_file()


def set_ultra_power_saver_flag(active: bool, flag_path: Path | None = None) -> None:
    path = flag_path or ultra_powersaver_flag_path()
    try:
        if active:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('1\n', encoding='utf-8')
        else:
            path.unlink(missing_ok=True)
    except OSError:
        pass


def get_active_power_profile(flag_path: Path | None = None) -> str | None:
    dbus = read_power_profiles_dbus()
    base: str | None = dbus[0] if dbus is not None else None
    if base is None:
        import subprocess
        try:
            res = subprocess.run(['powerprofilesctl', 'get'], capture_output=True, text=True, timeout=3, check=False)
            base = res.stdout.strip() if res.returncode == 0 and res.stdout.strip() else None
        except (OSError, subprocess.SubprocessError):
            base = None
    if base == 'power-saver' and is_ultra_power_saver_active(flag_path):
        return ULTRA_POWER_SAVER
    if base in {'balanced', 'performance'} and is_ultra_power_saver_active(flag_path):
        set_ultra_power_saver_flag(False, flag_path)
    return base


def set_active_power_profile(profile: str, flag_path: Path | None = None) -> bool:
    if profile == ULTRA_POWER_SAVER:
        ok = set_power_profile_dbus('power-saver')
        if not ok:
            import subprocess
            try:
                res = subprocess.run(['powerprofilesctl', 'set', 'power-saver'], capture_output=True, text=True, timeout=5, check=False)
                ok = res.returncode == 0
            except (OSError, subprocess.SubprocessError):
                ok = False
        if not ok:
            return False
        set_boost_enabled(False)
        set_ultra_power_saver_flag(True, flag_path)
        return True
    if profile not in PROFILE_ORDER:
        return False
    was_ultra = is_ultra_power_saver_active(flag_path)
    set_ultra_power_saver_flag(False, flag_path)
    ok = set_power_profile_dbus(profile)
    if not ok:
        import subprocess
        try:
            res = subprocess.run(['powerprofilesctl', 'set', profile], capture_output=True, text=True, timeout=5, check=False)
            ok = res.returncode == 0
        except (OSError, subprocess.SubprocessError):
            ok = False
    if ok and was_ultra:
        set_boost_enabled(True)
    return ok


def detect_profile_daemon(
    etc_root: Path = Path('/etc'),
    usr_lib_root: Path = Path('/usr/lib'),
) -> dict[str, Any]:
    """Detect whether tuned-ppd or legacy power-profiles-daemon is installed/configured."""
    tuned_profile = _read_text(etc_root / 'tuned/active_profile')
    ppd_conf = _read_text(etc_root / 'tuned/ppd.conf') or ''
    has_tuned_ppd = (usr_lib_root / 'systemd/system/tuned-ppd.service').is_file() or (etc_root / 'tuned/ppd.conf').is_file()
    has_legacy_ppd = (usr_lib_root / 'systemd/system/power-profiles-daemon.service').is_file()
    if has_tuned_ppd and not has_legacy_ppd:
        engine = 'tuned-ppd'
    elif has_tuned_ppd and tuned_profile:
        engine = 'tuned-ppd'
    elif has_legacy_ppd:
        engine = 'power-profiles-daemon'
    else:
        engine = 'unknown'
    return {
        'engine': engine,
        'tuned_installed': has_tuned_ppd,
        'tuned_profile': tuned_profile or '',
        'kanso_profiles_mapped': 'kanso-powersave' in ppd_conf,
    }


def parse_mode_string(mode: str) -> tuple[int, int, float] | None:
    match = re.match(r'^(\d+)x(\d+)@(\d+(?:\.\d+)?)(?:Hz)?$', mode.strip())
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), float(match.group(3))


def select_internal_battery_mode(
    monitors: list[dict[str, Any]],
    target_hz: float = 60.0,
) -> list[dict[str, Any]]:
    """Return lower-refresh mode plans for internal panels currently running above 65 Hz."""
    plans: list[dict[str, Any]] = []
    for mon in monitors:
        name = str(mon.get('name') or '')
        if mon.get('disabled') or not name.startswith(INTERNAL_OUTPUT_PREFIXES):
            continue
        width = mon.get('width')
        height = mon.get('height')
        refresh = mon.get('refreshRate')
        if not isinstance(width, int) or not isinstance(height, int) or not isinstance(refresh, (int, float)):
            continue
        if refresh <= 65.0:
            continue
        candidates: list[tuple[float, float]] = []
        for raw_mode in mon.get('availableModes', []) or []:
            parsed = parse_mode_string(str(raw_mode))
            if not parsed:
                continue
            mw, mh, mhz = parsed
            if mw == width and mh == height and 48.0 <= mhz <= 62.5:
                candidates.append((abs(mhz - target_hz), mhz))
        if not candidates:
            continue
        _, chosen_hz = min(candidates)
        scale = mon.get('scale', 1)
        x = mon.get('x', 0)
        y = mon.get('y', 0)
        transform = mon.get('transform', 0)
        plans.append({
            'name': name,
            'width': width,
            'height': height,
            'original_hz': round(float(refresh), 2),
            'battery_hz': round(chosen_hz, 2),
            'battery_rule': f'{name},{width}x{height}@{chosen_hz:.2f},{x}x{y},{scale},transform,{transform}',
            'restore_rule': f'{name},{width}x{height}@{float(refresh):.2f},{x}x{y},{scale},transform,{transform}',
        })
    return plans


def render_hypridle_config(
    idle: dict[str, int],
    *,
    dim_on_battery: bool = False,
    on_battery: bool = False,
    script_prefix: str = '$HOME/.local/share/kanso/source/scripts/',
    allow_lock: bool = True,
) -> str:
    """Render hypridle.conf with optional smooth pre-sleep dim listener on battery."""
    locker = f'pidof hyprlock || python {script_prefix}render_hyprlock.py --lock'
    general_lines = []
    if allow_lock:
        general_lines.append(f'    lock_cmd = {locker}')
        general_lines.append(f'    before_sleep_cmd = {locker}')
    general_lines.append(f'    after_sleep_cmd = python {script_prefix}desktop_session.py --recover')
    content = 'general {\n' + '\n'.join(general_lines) + '\n}\n'
    if on_battery and dim_on_battery:
        screen_sec = idle.get('screen', 0)
        dim_sec = max(30, screen_sec // 2) if screen_sec >= 60 else 0
        if dim_sec:
            content += (
                f'\nlistener {{\n'
                f'    timeout = {dim_sec}\n'
                f'    on-timeout = brightnessctl -s -c backlight set 20%\n'
                f'    on-resume = brightnessctl -r -c backlight\n'
                f'}}\n'
            )
    for key, action, resume in (
        (
            'screensaver',
            f'python {script_prefix}idle_scene.py',
            '    on-resume = pkill -u $USER -f "^python .*[/]scripts/idle_scene.py$"\n',
        ),
        ('lock', locker, ''),
        (
            'screen',
            'hyprctl dispatch \'hl.dsp.dpms({ action = "disable" })\'',
            '    on-resume = hyprctl dispatch \'hl.dsp.dpms({ action = "enable" })\'\n',
        ),
        ('sleep', f'{script_prefix}sleep_laptop.sh suspend-then-hibernate', ''),
        ('hibernate', f'{script_prefix}power_transition.sh hibernate', ''),
    ):
        if key == 'lock' and not allow_lock:
            continue
        # An ambient scene that starts at/after screen-off would only run hidden
        # behind a dark panel (and race the lock), wasting GPU/CPU for nothing.
        screensaver_hidden = (
            key == 'screensaver'
            and idle.get('screen', 0) > 0
            and idle.get('screensaver', 0) >= idle.get('screen', 0)
        )
        if idle.get(key, 0) and not screensaver_hidden and not (key == 'sleep' and idle.get('hibernate', 0)):
            content += f'\nlistener {{\n    timeout = {idle[key]}\n    on-timeout = {action}\n{resume}}}\n'
    return content
