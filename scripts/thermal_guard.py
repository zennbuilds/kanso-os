#!/usr/bin/env python3
"""Adaptive, user-configurable CPU thermal guard with profile step-down, boost cap, and auto-restore."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import time
from typing import Any, Callable

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from power_policy import (  # noqa: E402
    THERMAL_DEFAULTS,
    get_active_power_profile,
    read_boost_state,
    read_temperatures,
    set_active_power_profile,
    set_boost_enabled,
    validate_thermal,
)

NOTIFICATION_ID = '9791'
COLD_POLL_SECONDS = 15.0
COOL_POLL_SECONDS = COLD_POLL_SECONDS  # Backwards-compatible alias
MODERATE_POLL_SECONDS = 2.0
WARM_POLL_SECONDS = 1.0
MODERATE_MARGIN_C = 20.0
WARM_MARGIN_C = 8.0
OVERSHOOT_MARGIN_C = 3.0
HYSTERESIS_C = 8.0
SUSTAIN_HOT_SAMPLES = 2
SUSTAIN_BOOST_CAP_SAMPLES = 2
SUSTAIN_COOL_SAMPLES = 4


def default_state_path() -> Path:
    runtime = Path(os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}'))
    return runtime / 'kanso-thermal-state.json'


def load_thermal_config(prefs_path: Path | None = None) -> dict[str, Any]:
    config = dict(THERMAL_DEFAULTS)
    if prefs_path is None:
        import kanso_paths
        prefs_path = kanso_paths.readable_preferences_file()
    try:
        raw = json.loads(prefs_path.read_text(encoding='utf-8'))
        if isinstance(raw, dict) and isinstance(raw.get('thermal'), dict):
            config = validate_thermal(raw['thermal'])
    except (OSError, ValueError):
        pass
    # Preserve backwards compatibility with KANSO_THERMAL_CRITICAL_MILLIC env override.
    env_crit = os.environ.get('KANSO_THERMAL_CRITICAL_MILLIC')
    if env_crit and env_crit.isdigit():
        c = max(65, min(98, int(env_crit) // 1000))
        config['max_temp_c'] = c
    return config


def _get_power_profile() -> str | None:
    return get_active_power_profile()


def _set_power_profile(profile: str) -> bool:
    return set_active_power_profile(profile)


def _notify(urgency: str, title: str, message: str) -> None:
    try:
        subprocess.run(
            [
                'notify-send',
                '-r',
                NOTIFICATION_ID,
                '-u',
                urgency,
                '-i',
                'thermal-symbolic',
                title,
                message,
            ],
            capture_output=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def _write_state_atomic(path: Path, payload: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f'.tmp.{os.getpid()}')
        tmp.write_text(json.dumps(payload, indent=2) + '\n', encoding='utf-8')
        tmp.replace(path)
    except OSError:
        pass


class ThermalGuard:
    """State machine for responsive thermal limiting and automatic recovery."""

    def __init__(
        self,
        *,
        get_profile: Callable[[], str | None] = _get_power_profile,
        set_profile: Callable[[str], bool] = _set_power_profile,
        set_boost: Callable[[bool], bool] = set_boost_enabled,
        read_boost: Callable[[], dict[str, Any]] = read_boost_state,
        notify: Callable[[str, str, str], None] = _notify,
        state_path: Path | None = None,
    ) -> None:
        self.get_profile = get_profile
        self.set_profile = set_profile
        self.set_boost = set_boost
        self.read_boost = read_boost
        self.notify = notify
        self.state_path = state_path or default_state_path()

        self.stage = 0  # 0=normal, 1=profile stepped down, 2=ceiling enforced (power-saver/boost capped)
        self.hot_streak = 0
        self.cool_streak = 0
        self.saved_profile: str | None = None
        self.applied_profile: str | None = None
        self.boost_capped = False
        self.throttle_events = 0
        self._last_published_core: dict[str, Any] | None = None

    def release_controls(self, *, restore_profile: bool = True) -> None:
        if self.boost_capped:
            if self.set_boost(True):
                self.boost_capped = False
        if restore_profile and self.saved_profile and self.applied_profile:
            current = self.get_profile()
            if current == self.applied_profile:
                self.set_profile(self.saved_profile)
        self.saved_profile = None
        self.applied_profile = None
        self.stage = 0
        self.hot_streak = 0
        self.cool_streak = 0

    def step(self, temps: dict[str, Any], config: dict[str, Any]) -> float:
        """Process one temperature reading and return recommended sleep seconds."""
        cpu_c = temps.get('cpu_c')
        sensor = temps.get('cpu_sensor')
        gpu_c = temps.get('gpu_c')
        max_c = float(config['max_temp_c'])
        enabled = bool(config['enabled'])

        if not enabled:
            if self.stage > 0 or self.boost_capped:
                self.release_controls(restore_profile=bool(config['restore_profile']))
            self._publish(cpu_c, sensor, gpu_c, max_c, enabled=False)
            return COOL_POLL_SECONDS

        if cpu_c is None:
            self._publish(None, sensor, gpu_c, max_c, enabled=True)
            return COOL_POLL_SECONDS

        if cpu_c >= max_c:
            self.hot_streak += 1
            self.cool_streak = 0
            # Fast overshoot guard: if CPU jumps >= +3C past target, cap boost immediately instead of waiting.
            if cpu_c >= max_c + OVERSHOOT_MARGIN_C and self.stage < 2:
                self._enter_stage_two(cpu_c, max_c, config)
            elif self.stage == 0 and self.hot_streak >= SUSTAIN_HOT_SAMPLES:
                self._enter_stage_one(cpu_c, max_c, config)
            elif self.stage == 1 and self.hot_streak >= (SUSTAIN_HOT_SAMPLES + SUSTAIN_BOOST_CAP_SAMPLES):
                self._enter_stage_two(cpu_c, max_c, config)
        elif cpu_c <= max_c - HYSTERESIS_C:
            self.hot_streak = 0
            if self.stage > 0 or self.boost_capped:
                self.cool_streak += 1
                if self.cool_streak >= SUSTAIN_COOL_SAMPLES:
                    self._recover(cpu_c, config)
        else:
            # In the hysteresis band: hold steady, decay hot streak slowly.
            self.hot_streak = max(0, self.hot_streak - 1)
            self.cool_streak = 0

        self._publish(cpu_c, sensor, gpu_c, max_c, enabled=True)
        if self.stage > 0 or cpu_c >= max_c - WARM_MARGIN_C:
            return WARM_POLL_SECONDS
        if cpu_c >= max_c - MODERATE_MARGIN_C:
            return MODERATE_POLL_SECONDS
        return COLD_POLL_SECONDS

    def _enter_stage_one(self, cpu_c: float, max_c: float, config: dict[str, Any]) -> None:
        self.stage = 1
        self.throttle_events += 1
        actions: list[str] = []
        if config['step_down_profile']:
            current = self.get_profile()
            if current == 'performance' and self.set_profile('balanced'):
                self.saved_profile = 'performance'
                self.applied_profile = 'balanced'
                actions.append('switched to Balanced')
            elif current == 'balanced':
                # Already in balanced; pause boost first (instant cooling), else step to power-saver.
                if config['disable_boost_on_overheat'] and self._cap_boost():
                    self.stage = 2
                    actions.append('paused CPU boost')
                elif self.set_profile('power-saver'):
                    self.saved_profile = 'balanced'
                    self.applied_profile = 'power-saver'
                    self.stage = 2
                    actions.append('switched to Power Saver')
        elif config['disable_boost_on_overheat'] and self._cap_boost():
            self.stage = 2
            actions.append('paused CPU boost')

        detail = f' ({", ".join(actions)})' if actions else ''
        self.notify(
            'normal',
            'Thermal guard active',
            f'CPU reached {round(cpu_c)}°C (target {round(max_c)}°C){detail}.',
        )

    def _enter_stage_two(self, cpu_c: float, max_c: float, config: dict[str, Any]) -> None:
        self.stage = 2
        self.throttle_events += 1
        actions: list[str] = []
        # Step profile FIRST, then cap boost SECOND so a TuneD profile write never undoes no_turbo=1.
        if config['step_down_profile']:
            current = self.get_profile()
            if current in {'performance', 'balanced'} and self.set_profile('power-saver'):
                if self.saved_profile is None:
                    self.saved_profile = current
                self.applied_profile = 'power-saver'
                actions.append('switched to Power Saver')
        if config['disable_boost_on_overheat'] and self._cap_boost():
            actions.append('paused CPU boost')
        if actions:
            self.notify(
                'critical',
                'Thermal limit enforced',
                f'CPU at {round(cpu_c)}°C (target {round(max_c)}°C): {", ".join(actions)}.',
            )

    def _cap_boost(self) -> bool:
        if self.boost_capped:
            return False
        boost = self.read_boost()
        if boost.get('supported') and boost.get('enabled') is True and boost.get('writable'):
            if self.set_boost(False):
                self.boost_capped = True
                return True
        return False

    def _recover(self, cpu_c: float, config: dict[str, Any]) -> None:
        was_boost = self.boost_capped
        restored_profile = None
        if self.boost_capped:
            if self.set_boost(True):
                self.boost_capped = False
        if config['restore_profile'] and self.saved_profile and self.applied_profile:
            if self.get_profile() == self.applied_profile:
                if self.set_profile(self.saved_profile):
                    restored_profile = self.saved_profile
        self.saved_profile = None
        self.applied_profile = None
        self.stage = 0
        self.cool_streak = 0
        notes: list[str] = []
        if was_boost:
            notes.append('CPU boost resumed')
        if restored_profile:
            notes.append(f'restored {restored_profile}')
        suffix = f' ({", ".join(notes)})' if notes else ''
        self.notify('low', 'CPU temperature normal', f'CPU cooled to {round(cpu_c)}°C{suffix}.')

    def _publish(
        self,
        cpu_c: float | None,
        sensor: str | None,
        gpu_c: float | None,
        max_c: float,
        *,
        enabled: bool,
    ) -> None:
        core = {
            'enabled': enabled,
            'cpu_c': cpu_c,
            'cpu_sensor': sensor,
            'gpu_c': gpu_c,
            'max_temp_c': int(round(max_c)),
            'stage': self.stage,
            'throttling': self.stage > 0,
            'boost_capped': self.boost_capped,
            'saved_profile': self.saved_profile,
            'throttle_events': self.throttle_events,
        }
        # Skip the disk write (and its wakeup) when nothing material changed;
        # Settings reads this state file, and a stale-by-one-poll timestamp is
        # preferable to waking storage every cold poll.
        compare_core = {
            **core,
            'cpu_c': round(cpu_c) if cpu_c is not None else None,
            'gpu_c': round(gpu_c) if gpu_c is not None else None,
        }
        if compare_core == self._last_published_core:
            return
        self._last_published_core = compare_core
        _write_state_atomic(
            self.state_path,
            {**core, 'updated_at': round(time.time(), 1)},
        )


def run_daemon(prefs_path: Path | None = None, once: bool = False) -> int:
    import fcntl

    runtime = Path(os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}'))
    runtime.mkdir(parents=True, exist_ok=True)
    lock_file = (runtime / 'kanso-thermal-guard.lock').open('a')
    try:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return 0

    guard = ThermalGuard()
    stopping = False
    stop_r, stop_w = os.pipe()
    os.set_blocking(stop_r, False)
    os.set_blocking(stop_w, False)

    def _stop(*_args: Any) -> None:
        nonlocal stopping
        stopping = True
        try:
            os.write(stop_w, b'x')
        except OSError:
            pass

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    cached_sig: tuple[Path, int, int] | None = None
    cached_config: dict[str, Any] | None = None
    import kanso_paths as _kanso_paths

    try:
        while not stopping:
            effective_prefs = prefs_path or _kanso_paths.readable_preferences_file()
            try:
                st = effective_prefs.stat()
                sig: tuple[Path, int, int] | None = (effective_prefs, st.st_mtime_ns, st.st_size)
            except OSError:
                sig = None
            if cached_config is None or sig != cached_sig or os.environ.get('KANSO_THERMAL_CRITICAL_MILLIC'):
                cached_config = load_thermal_config(prefs_path)
                cached_sig = sig
            config = cached_config
            temps = read_temperatures()
            delay = guard.step(temps, config)
            if once:
                break
            # Respect explicit legacy env poll override if provided.
            env_poll = os.environ.get('KANSO_THERMAL_POLL_SECONDS')
            if env_poll:
                try:
                    delay = max(0.5, float(env_poll))
                except ValueError:
                    pass
            # Sleep the full poll interval with zero intermediate wakeups;
            # SIGTERM/SIGINT wakes select() immediately via the self-pipe.
            if not stopping:
                try:
                    select.select([stop_r], [], [], delay)
                except InterruptedError:
                    pass
    finally:
        guard.release_controls(restore_profile=True)
        for fd in (stop_r, stop_w):
            try:
                os.close(fd)
            except OSError:
                pass
        lock_file.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--once', action='store_true', help='Run one thermal sampling pass and exit.')
    parser.add_argument('--prefs', type=Path, default=None, help='Path to settings/preferences.json.')
    args = parser.parse_args(argv)
    return run_daemon(prefs_path=args.prefs, once=args.once)


if __name__ == '__main__':
    raise SystemExit(main())
