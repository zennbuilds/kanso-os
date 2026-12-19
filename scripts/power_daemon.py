#!/usr/bin/env python3
"""Event-driven AC/Battery power automation daemon for Kanso OS (zero idle polling)."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from typing import Any, Callable

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from hyprland_lua_config import config_call, monitor_call  # noqa: E402
import kanso_paths  # noqa: E402
from power_policy import (  # noqa: E402
    POWER_DEFAULTS,
    ULTRA_POWER_SAVER,
    apply_ultra_aggressive_sysfs,
    detect_ac_online,
    discover_batteries,
    get_active_power_profile,
    is_ultra_power_saver_active,
    render_hypridle_config,
    restore_ultra_aggressive_sysfs,
    select_internal_battery_mode,
    set_active_power_profile,
    set_boost_enabled,
    set_ultra_power_saver_flag,
    ultra_powersaver_flag_path,
    validate_power,
)


def default_state_path() -> Path:
    runtime = Path(os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}'))
    return runtime / 'kanso-power-state.json'


def _write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f'.tmp.{os.getpid()}')
        tmp.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
        tmp.replace(path)
    except OSError:
        pass


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _run_cmd(argv: list[str], timeout: float = 5.0) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return None


def _read_monitors() -> list[dict[str, Any]]:
    res = _run_cmd(['hyprctl', 'monitors', '-j'], timeout=3.0)
    if not res or res.returncode != 0 or not res.stdout.strip():
        return []
    try:
        parsed = json.loads(res.stdout)
        return parsed if isinstance(parsed, list) else []
    except ValueError:
        return []


def _hyprctl_eval(expressions: list[str]) -> bool:
    if not expressions:
        return True
    ok = True
    for expr in expressions:
        res = _run_cmd(['hyprctl', 'eval', expr], timeout=3.0)
        if not res or res.returncode != 0 or res.stdout.strip() != 'ok':
            ok = False
    return ok


def _hypr_option_is_enabled(option: str) -> bool | None:
    res = _run_cmd(['hyprctl', 'getoption', option], timeout=2.0)
    if not res or res.returncode != 0:
        return None
    if 'bool: true' in res.stdout:
        return True
    if 'bool: false' in res.stdout:
        return False
    return None


def _get_profile() -> str | None:
    return get_active_power_profile()


def _set_profile(profile: str) -> bool:
    return set_active_power_profile(profile)


def _emergency_saver_active() -> bool:
    runtime = Path(os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}'))
    return (runtime / 'kanso-battery-saver.json').exists()


class PowerAutomator:
    """Applies AC/Battery profile switching and profile-based compositor/refresh optimizations."""

    def __init__(
        self,
        *,
        repo: Path | None = None,
        state_path: Path | None = None,
        run_batch: Callable[[list[str]], bool] = _hyprctl_eval,
        read_monitors: Callable[[], list[dict[str, Any]]] = _read_monitors,
        get_profile: Callable[[], str | None] = _get_profile,
        set_profile: Callable[[str], bool] = _set_profile,
        emergency_active: Callable[[], bool] = _emergency_saver_active,
        reload_hypridle: Callable[[Path], None] | None = None,
        shadow_is_enabled: Callable[[], bool | None] = lambda: _hypr_option_is_enabled('decoration:shadow:enabled'),
        ultra_active: Callable[[], bool] = is_ultra_power_saver_active,
        ultra_sysfs_apply: Callable[[], dict[str, str]] = apply_ultra_aggressive_sysfs,
        ultra_sysfs_restore: Callable[[dict[str, str]], None] = restore_ultra_aggressive_sysfs,
        set_boost: Callable[[bool], bool] = set_boost_enabled,
        has_battery: bool = True,
    ) -> None:
        self.repo = repo if repo is not None else kanso_paths.share_root()
        self.state_path = state_path or default_state_path()
        self.run_batch = run_batch
        self.read_monitors = read_monitors
        self.get_profile = get_profile
        self.set_profile = set_profile
        self.emergency_active = emergency_active
        self.reload_hypridle = reload_hypridle or self._default_reload_hypridle
        self.shadow_is_enabled = shadow_is_enabled
        self.ultra_active = ultra_active
        self.ultra_sysfs_apply = ultra_sysfs_apply
        self.ultra_sysfs_restore = ultra_sysfs_restore
        self.set_boost = set_boost
        self.has_battery = has_battery

        saved = _read_json(self.state_path)
        self.last_on_battery: bool | None = saved.get('on_battery')
        self.effects_reduced: bool = bool(saved.get('effects_reduced', False))
        self.saved_monitor_rules: dict[str, str] = dict(saved.get('saved_monitor_rules') or {})
        self.last_profile_applied: str | None = saved.get('last_profile_applied')
        # None = not attempted this session; a dict (possibly empty when no
        # sysfs file was writable) = Ultra toggles already applied.
        saved_sysfs = saved.get('ultra_sysfs_saved')
        self.ultra_sysfs_saved: dict[str, str] | None = (
            dict(saved_sysfs) if isinstance(saved_sysfs, dict) else None
        )

    def _default_reload_hypridle(self, config_path: Path) -> None:
        import shutil
        uid = str(os.getuid())
        running = _run_cmd(['pgrep', '-u', uid, '-x', 'hypridle'], timeout=2.0)
        if running and running.returncode == 0:
            _run_cmd(['pkill', '-u', uid, '-x', 'hypridle'], timeout=2.0)
            cmd = ['hypridle', '--config', str(config_path)]
            if shutil.which('systemd-run'):
                cmd = ['systemd-run', '--user', '--scope', '--quiet', '--', *cmd]
            subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )

    def load_preferences(self) -> dict[str, Any]:
        prefs_path = kanso_paths.preferences_file(repo=self.repo)
        defaults_path = kanso_paths.defaults_file(repo=self.repo)
        raw = _read_json(prefs_path) or _read_json(defaults_path)
        power = validate_power(raw.get('power', {})) if isinstance(raw.get('power'), dict) else dict(POWER_DEFAULTS)
        shell = raw.get('shell') if isinstance(raw.get('shell'), dict) else {}
        idle = raw.get('idle') if isinstance(raw.get('idle'), dict) else {'lock': 600, 'screen': 600, 'sleep': 1800, 'hibernate': 0, 'screensaver': 300}
        return {'power': power, 'shell': shell, 'idle': idle}

    def reconcile(
        self,
        on_battery: bool,
        *,
        force_profile: bool = False,
        active_profile: str | None = None,
        profile_changed: bool = False,
    ) -> dict[str, Any]:
        """Reconcile AC/Battery profile switching, profile-based visual/refresh tweaks, and hypridle."""
        prefs = self.load_preferences()
        power = prefs['power']
        shell = prefs['shell']
        transitioned = self.last_on_battery is None or (self.last_on_battery != on_battery)
        current_profile = active_profile

        # 1. Auto power profile (laptops only: switch on AC<->Battery transitions or explicit preference change).
        if self.has_battery and power['auto_profile'] and (transitioned or force_profile) and not self.emergency_active():
            target_profile = power['battery_profile'] if on_battery else power['ac_profile']
            if target_profile != self.last_profile_applied or transitioned:
                if self.set_profile(target_profile):
                    self.last_profile_applied = target_profile
                    current_profile = target_profile

        if not current_profile:
            current_profile = self.get_profile() or self.last_profile_applied

        is_ultra = current_profile == ULTRA_POWER_SAVER or (
            current_profile == 'power-saver' and self.ultra_active()
        )
        if is_ultra:
            current_profile = ULTRA_POWER_SAVER
            self.set_boost(False)
            if self.ultra_sysfs_saved is None:
                self.ultra_sysfs_saved = self.ultra_sysfs_apply()
            elif profile_changed:
                # TuneD writes default ASPM/panel settings when switching to
                # kanso-powersave; re-apply Ultra sysfs while keeping the
                # original baseline captured on Ultra entry.
                for path, prev in self.ultra_sysfs_apply().items():
                    self.ultra_sysfs_saved.setdefault(path, prev)
        else:
            if self.ultra_sysfs_saved is not None:
                if self.ultra_sysfs_saved:
                    self.ultra_sysfs_restore(self.ultra_sysfs_saved)
                self.ultra_sysfs_saved = None
            if current_profile in {'balanced', 'performance'} and self.ultra_active():
                set_ultra_power_saver_flag(False)

        # 2. Window-shadow reduction (Ultra-only). Blur is deliberately never
        # disabled: measured to save no measurable wattage, and without it
        # translucent surfaces leave text illegible over busy wallpapers.
        # The restore branch below still resets blur to the shell preference
        # once, migrating state left by daemons that used to turn it off.
        want_reduced = bool(is_ultra)
        live_shadow_on = self.shadow_is_enabled() is True if want_reduced and self.effects_reduced else False
        if want_reduced and (not self.effects_reduced or live_shadow_on):
            cmds = [
                config_call({
                    'decoration:shadow:enabled': 'false',
                }),
            ]
            if self.run_batch(cmds):
                self.effects_reduced = True
        elif not want_reduced and self.effects_reduced:
            blur_enabled = bool(shell.get('translucent', True)) and int(shell.get('blur_size', 7)) > 0
            blur_size = max(1, int(shell.get('blur_size', 7))) if blur_enabled else 0
            shadow_enabled = bool(shell.get('shadow', True))
            opts: dict[str, Any] = {
                'decoration:blur:enabled': 'true' if blur_enabled else 'false',
                'decoration:shadow:enabled': 'true' if shadow_enabled else 'false',
            }
            if blur_enabled:
                opts['decoration:blur:size'] = str(blur_size)
            if self.run_batch([config_call(opts)]):
                self.effects_reduced = False

        # 3. Internal panel refresh rate drop to 60 Hz (always forced in Ultra Power Saver, otherwise profile-driven).
        want_lower_hz = bool(
            is_ultra or (current_profile and current_profile in power['lower_refresh_profiles'])
        )
        if want_lower_hz:
            if not self.saved_monitor_rules:
                monitors = self.read_monitors()
                plans = select_internal_battery_mode(monitors)
                if plans:
                    cmds = [monitor_call(plan['battery_rule']) for plan in plans]
                    if self.run_batch(cmds):
                        self.saved_monitor_rules = {plan['name']: plan['restore_rule'] for plan in plans}
        elif self.saved_monitor_rules:
            cmds = [monitor_call(rule) for rule in self.saved_monitor_rules.values()]
            if self.run_batch(cmds):
                self.saved_monitor_rules = {}

        # 4. AC vs. Battery hypridle timers + optional pre-sleep dim on battery (laptops only).
        if self.has_battery:
            idle_cfg = power['battery_idle'] if (on_battery or is_ultra) else prefs['idle']
            rendered = render_hypridle_config(
                idle_cfg,
                dim_on_battery=bool(power['dim_on_battery'] or is_ultra),
                on_battery=(on_battery or is_ultra),
                script_prefix=kanso_paths.hypr_script_prefix(repo=self.repo),
                allow_lock=not kanso_paths.is_live_session(),
            )
            hypridle_path = kanso_paths.hypr_dir(repo=self.repo) / 'hypridle.conf'
            if hypridle_path.parent.is_dir():
                existing = hypridle_path.read_text(encoding='utf-8') if hypridle_path.is_file() else ''
                if existing != rendered:
                    tmp = hypridle_path.with_suffix(f'.tmp.{os.getpid()}')
                    tmp.write_text(rendered, encoding='utf-8')
                    os.chmod(tmp, 0o644)
                    tmp.replace(hypridle_path)
                    self.reload_hypridle(hypridle_path)

        self.last_on_battery = on_battery
        snapshot = {
            'on_battery': on_battery,
            'form_factor': 'laptop' if self.has_battery else 'desktop',
            'active_profile': current_profile,
            'effects_reduced': self.effects_reduced,
            'saved_monitor_rules': self.saved_monitor_rules,
            'last_profile_applied': self.last_profile_applied,
            'ultra_sysfs_saved': self.ultra_sysfs_saved,
            'updated_at': round(time.time(), 1),
        }
        _write_json_atomic(self.state_path, snapshot)
        return snapshot

    def restore_all(self) -> None:
        changed = False
        if self.ultra_sysfs_saved is not None:
            if self.ultra_sysfs_saved:
                self.ultra_sysfs_restore(self.ultra_sysfs_saved)
            self.ultra_sysfs_saved = None
            changed = True
        if self.effects_reduced or self.saved_monitor_rules:
            # Force restore by passing an empty active profile.
            prefs = self.load_preferences()
            shell = prefs['shell']
            if self.effects_reduced:
                blur_enabled = bool(shell.get('translucent', True)) and int(shell.get('blur_size', 7)) > 0
                blur_size = max(1, int(shell.get('blur_size', 7))) if blur_enabled else 0
                shadow_enabled = bool(shell.get('shadow', True))
                opts: dict[str, Any] = {
                    'decoration:blur:enabled': 'true' if blur_enabled else 'false',
                    'decoration:shadow:enabled': 'true' if shadow_enabled else 'false',
                }
                if blur_enabled:
                    opts['decoration:blur:size'] = str(blur_size)
                if self.run_batch([config_call(opts)]):
                    self.effects_reduced = False
                    changed = True
            if self.saved_monitor_rules:
                cmds = [monitor_call(rule) for rule in self.saved_monitor_rules.values()]
                if self.run_batch(cmds):
                    self.saved_monitor_rules = {}
                    changed = True
        if changed and self.state_path.exists():
            saved = _read_json(self.state_path)
            saved.update({
                'effects_reduced': self.effects_reduced,
                'saved_monitor_rules': self.saved_monitor_rules,
                'ultra_sysfs_saved': self.ultra_sysfs_saved,
                'updated_at': round(time.time(), 1),
            })
            _write_json_atomic(self.state_path, saved)


def _current_on_battery_sysfs() -> bool:
    batteries = discover_batteries()
    if not batteries:
        return False
    ac = detect_ac_online()
    if ac is not None:
        return not ac
    return any(str(b.get('status', '')).casefold() == 'discharging' for b in batteries)


def run_daemon(repo: Path | None = None, once: bool = False) -> int:
    runtime = Path(os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}'))
    runtime.mkdir(parents=True, exist_ok=True)
    lock_file = (runtime / 'kanso-power-daemon.lock').open('a')
    try:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return 0

    has_battery = bool(discover_batteries())
    automator = PowerAutomator(repo=repo, has_battery=has_battery)
    automator.reconcile(_current_on_battery_sysfs() if has_battery else False)
    if once:
        lock_file.close()
        return 0

    # Event-driven GLib MainLoop subscribing to UPower, PowerProfiles, preferences.json, and Hyprland.
    from gi.repository import Gio, GLib
    try:
        from gi.repository import GLibUnix
        _add_unix_signal = GLibUnix.signal_add
    except (ImportError, AttributeError):
        _add_unix_signal = GLib.unix_signal_add

    loop = GLib.MainLoop()

    def _quit(*_args: Any) -> bool:
        automator.restore_all()
        loop.quit()
        return False

    _add_unix_signal(GLib.PRIORITY_DEFAULT, signal.SIGTERM, _quit)
    _add_unix_signal(GLib.PRIORITY_DEFAULT, signal.SIGINT, _quit)

    bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)

    if has_battery:
        def _on_upower_changed(_conn, _sender, _path, _iface, _signal, params) -> None:
            try:
                iface_name, changed, _invalidated = params.unpack()
                if iface_name == 'org.freedesktop.UPower' and 'OnBattery' in changed:
                    automator.reconcile(bool(changed['OnBattery']))
            except Exception:
                automator.reconcile(_current_on_battery_sysfs())

        bus.signal_subscribe(
            'org.freedesktop.UPower',
            'org.freedesktop.DBus.Properties',
            'PropertiesChanged',
            '/org/freedesktop/UPower',
            None,
            Gio.DBusSignalFlags.NONE,
            _on_upower_changed,
        )

    def _on_profile_changed(_conn, _sender, _path, _iface, _signal, params) -> None:
        try:
            _iface_name, changed, _invalidated = params.unpack()
            if 'ActiveProfile' in changed:
                new_profile = str(changed['ActiveProfile'])
                automator.reconcile(
                    _current_on_battery_sysfs() if has_battery else False,
                    active_profile=new_profile,
                    profile_changed=True,
                )
        except Exception:
            automator.reconcile(_current_on_battery_sysfs() if has_battery else False)

    for bus_name, obj_path in (
        ('org.freedesktop.UPower.PowerProfiles', '/org/freedesktop/UPower/PowerProfiles'),
        ('net.hadess.PowerProfiles', '/net/hadess/PowerProfiles'),
    ):
        bus.signal_subscribe(
            bus_name,
            'org.freedesktop.DBus.Properties',
            'PropertiesChanged',
            obj_path,
            None,
            Gio.DBusSignalFlags.NONE,
            _on_profile_changed,
        )

    # Watch preferences.json so Settings toggles apply immediately with zero polling!
    prefs_path = kanso_paths.preferences_file(repo=automator.repo)
    prefs_path.parent.mkdir(parents=True, exist_ok=True)
    prefs_file = Gio.File.new_for_path(str(prefs_path))
    monitor = prefs_file.monitor_file(Gio.FileMonitorFlags.NONE, None)
    pending_source: list[int | None] = [None]

    def _debounced_prefs_reconcile() -> bool:
        pending_source[0] = None
        automator.reconcile(_current_on_battery_sysfs() if has_battery else False, force_profile=True)
        return False

    def _on_prefs_changed(_mon, _file, _other, event_type) -> None:
        if event_type in (
            Gio.FileMonitorEvent.CHANGED,
            Gio.FileMonitorEvent.CHANGES_DONE_HINT,
            Gio.FileMonitorEvent.CREATED,
            Gio.FileMonitorEvent.MOVED_IN,
        ):
            if pending_source[0] is not None:
                GLib.source_remove(pending_source[0])
            pending_source[0] = GLib.timeout_add(150, _debounced_prefs_reconcile)

    monitor.connect('changed', _on_prefs_changed)

    # Watch the Ultra Power Saver runtime flag so toggling Ultra mode reconciles immediately.
    ultra_file = Gio.File.new_for_path(str(ultra_powersaver_flag_path()))
    ultra_monitor = ultra_file.monitor_file(Gio.FileMonitorFlags.NONE, None)

    def _on_ultra_changed(_mon, _file, _other, event_type) -> None:
        if event_type in (
            Gio.FileMonitorEvent.CREATED,
            Gio.FileMonitorEvent.CHANGED,
            Gio.FileMonitorEvent.CHANGES_DONE_HINT,
            Gio.FileMonitorEvent.DELETED,
            Gio.FileMonitorEvent.MOVED_IN,
            Gio.FileMonitorEvent.MOVED_OUT,
        ):
            automator.reconcile(_current_on_battery_sysfs() if has_battery else False)

    ultra_monitor.connect('changed', _on_ultra_changed)

    # Also watch Hyprland's event socket so `hyprctl reload` / theme switches never leave Ultra shadows re-enabled.
    hypr_sock = None
    sig = os.environ.get('HYPRLAND_INSTANCE_SIGNATURE', '')
    if sig:
        import socket
        sock_path = runtime / 'hypr' / sig / '.socket2.sock'
        if sock_path.exists():
            try:
                hypr_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                hypr_sock.connect(str(sock_path))
                hypr_sock.setblocking(False)
                hypr_buf = ['']

                def _on_hypr_event(_fd, _cond) -> bool:
                    try:
                        chunk = hypr_sock.recv(4096)
                    except BlockingIOError:
                        return True
                    except OSError:
                        return False
                    if not chunk:
                        return False
                    hypr_buf[0] += chunk.decode('utf-8', errors='ignore')
                    while '\n' in hypr_buf[0]:
                        line, hypr_buf[0] = hypr_buf[0].split('\n', 1)
                        if line.startswith('configreloaded>>'):
                            automator.reconcile(_current_on_battery_sysfs() if has_battery else False)
                    return True

                GLib.io_add_watch(hypr_sock.fileno(), GLib.IO_IN, _on_hypr_event)
            except OSError:
                if hypr_sock is not None:
                    hypr_sock.close()
                    hypr_sock = None

    try:
        loop.run()
    finally:
        if hypr_sock is not None:
            hypr_sock.close()
        lock_file.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--once', action='store_true', help='Reconcile power policy once and exit.')
    parser.add_argument('--repo', type=Path, default=None, help='Override Kanso source repository root.')
    args = parser.parse_args(argv)
    return run_daemon(repo=args.repo, once=args.once)


if __name__ == '__main__':
    raise SystemExit(main())
