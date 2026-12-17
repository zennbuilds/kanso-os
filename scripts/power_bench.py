#!/usr/bin/env python3
"""Live power/thermal telemetry and reproducible battery drain benchmark tool."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from power_policy import (  # noqa: E402
    detect_ac_online,
    detect_charge_capability,
    detect_form_factor,
    detect_power_tuning_status,
    detect_profile_daemon,
    detect_sleep_modes,
    detect_wakeup_triggers,
    discover_batteries,
    format_duration_minutes,
    get_active_power_profile,
    read_boost_state,
    read_temperatures,
)

BENCH_DIR = Path.home() / '.local/state/kanso/power-bench'


def _cmd_out(argv: list[str], timeout: float = 3.0) -> str:
    try:
        res = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
        return res.stdout.strip() if res.returncode == 0 else ''
    except (OSError, subprocess.SubprocessError):
        return ''


def _read_runtime_json(filename: str) -> dict[str, Any]:
    runtime = Path(os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}'))
    try:
        data = json.loads((runtime / filename).read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _display_summary() -> list[dict[str, Any]]:
    raw = _cmd_out(['hyprctl', 'monitors', '-j'])
    if not raw:
        return []
    try:
        monitors = json.loads(raw)
        if not isinstance(monitors, list):
            return []
        return [
            {
                'name': m.get('name'),
                'resolution': f"{m.get('width')}x{m.get('height')}",
                'refresh_hz': round(float(m.get('refreshRate', 0)), 2),
                'disabled': bool(m.get('disabled')),
            }
            for m in monitors
            if isinstance(m, dict) and not m.get('disabled')
        ]
    except (ValueError, TypeError):
        return []


def collect_status() -> dict[str, Any]:
    batteries = discover_batteries()
    temps = read_temperatures()
    boost = read_boost_state()
    sleep = detect_sleep_modes()
    charge = detect_charge_capability()
    tuning = detect_power_tuning_status()
    wakeups = detect_wakeup_triggers()
    thermal_live = _read_runtime_json('kanso-thermal-state.json')
    power_live = _read_runtime_json('kanso-power-state.json')
    profile = get_active_power_profile() or 'unavailable'
    daemon = detect_profile_daemon()
    return {
        'timestamp': datetime.now(timezone.utc).isoformat(),
        'form_factor': detect_form_factor(),
        'ac_online': detect_ac_online(),
        'power_profile': profile,
        'profile_daemon': daemon,
        'batteries': batteries,
        'charging': charge,
        'temperatures': temps,
        'boost': boost,
        'sleep_modes': sleep,
        'usb_wakeups_enabled': [w['device'] for w in wakeups if w['is_usb'] and w['enabled']],
        'power_tuning': tuning,
        'thermal_guard': thermal_live,
        'power_daemon': power_live,
        'displays': _display_summary(),
    }


def print_status(snap: dict[str, Any]) -> None:
    ac = 'Plugged in (AC)' if snap['ac_online'] is True else ('On battery' if snap['ac_online'] is False else 'Unknown')
    print(f"Kanso OS Power Status ({snap['form_factor'].title()} · {ac})")
    daemon = snap.get('profile_daemon') or {}
    engine = daemon.get('engine', '')
    tuned_prof = daemon.get('tuned_profile', '')
    engine_note = f" ({engine}: {tuned_prof})" if (engine == 'tuned-ppd' and tuned_prof) else (f" ({engine})" if engine and engine != 'unknown' else '')
    print(f"  Power profile   : {snap['power_profile']}{engine_note}")
    for b in snap['batteries']:
        bits = [f"{b['capacity']}% ({b['status']})"]
        if b.get('power_watts') is not None:
            bits.append(f"{b['power_watts']:.2f} W")
        eta = format_duration_minutes(b.get('time_remaining_min'))
        if eta:
            bits.append(f"~{eta}")
        if b.get('health_pct') is not None:
            bits.append(f"health {b['health_pct']}%")
        if b.get('cycle_count') is not None:
            bits.append(f"{b['cycle_count']} cycles")
        print(f"  Battery {b['name']:<7} : " + ' · '.join(bits))
    charge = snap['charging']
    if charge['mode'] == 'start_end':
        print(f"  Charge limit    : {charge['start']}%–{charge['end']}% ({charge['battery']})")
    elif charge['mode'] == 'end_only':
        print(f"  Charge limit    : stop at {charge['end']}% ({charge['battery']}, stop-only)")
    elif charge['mode'] == 'conservation':
        print(f"  Charge limit    : conservation={'on' if charge['conservation_enabled'] else 'off'}")
    temps = snap['temperatures']
    temp_str = f"{temps['cpu_c']}°C ({temps['cpu_sensor']})" if temps['cpu_c'] is not None else 'unavailable'
    if temps.get('gpu_c') is not None:
        temp_str += f" · GPU {temps['gpu_c']}°C"
    tg = snap.get('thermal_guard') or {}
    if tg.get('max_temp_c'):
        temp_str += f" · guard limit {tg['max_temp_c']}°C"
        if tg.get('throttling'):
            temp_str += ' [ACTIVE]'
    print(f"  Thermals        : {temp_str}")
    boost = snap['boost']
    if boost['supported']:
        state = 'on' if boost['enabled'] else 'off'
        perm = 'writable' if boost['writable'] else 'root-only'
        print(f"  CPU boost       : {state} ({boost['kind']}, {perm})")
    sleep = snap['sleep_modes']
    if sleep['available']:
        print(f"  Sleep mode      : active={sleep['active']} · available={','.join(sleep['available'])} · configured={sleep['configured']}")
    if snap['usb_wakeups_enabled']:
        print(f"  USB wakeups     : {', '.join(snap['usb_wakeups_enabled'])}")
    pd = snap.get('power_daemon') or {}
    if pd:
        print(f"  Battery effects : shadows={'reduced (Ultra)' if pd.get('effects_reduced') else 'normal'}")
    if snap['displays']:
        disp = ', '.join(f"{d['name']} {d['resolution']}@{d['refresh_hz']}Hz" for d in snap['displays'])
        print(f"  Displays        : {disp}")
    print(f"  System tuning   : {'active' if snap['power_tuning']['active'] else 'not enabled'}")


def summarize_samples(
    samples: list[dict[str, Any]],
    *,
    label: str,
    duration_sec: float,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not samples:
        raise ValueError('No benchmark samples collected.')
    first, last = samples[0], samples[-1]
    watts = [s['power_watts'] for s in samples if s.get('power_watts') is not None]
    temps = [s['cpu_c'] for s in samples if s.get('cpu_c') is not None]

    start_wh = first.get('energy_now_wh')
    end_wh = last.get('energy_now_wh')
    drained_wh = round(start_wh - end_wh, 3) if (start_wh is not None and end_wh is not None) else None
    avg_w_energy = round(drained_wh / (duration_sec / 3600), 2) if (drained_wh is not None and duration_sec > 0 and drained_wh > 0) else None
    avg_w_instant = round(sum(watts) / len(watts), 2) if watts else None
    # Short runs (<20 min) suffer from coarse EC energy_now quantization (often 0.25 Wh / 1% steps);
    # prefer milliwatt-resolution power_now averages when enough samples exist.
    if avg_w_instant is not None and (duration_sec < 1200 or avg_w_energy is None):
        avg_watts = avg_w_instant
    else:
        avg_watts = avg_w_energy if avg_w_energy is not None else avg_w_instant

    full_wh = first.get('energy_full_wh')
    projected_hours = round(full_wh / avg_watts, 2) if (full_wh and avg_watts and avg_watts > 0.2) else None

    start_pct = first.get('capacity')
    end_pct = last.get('capacity')
    drained_pct = (start_pct - end_pct) if (start_pct is not None and end_pct is not None) else None

    return {
        'label': label,
        'recorded_at': datetime.now(timezone.utc).isoformat(),
        'duration_sec': round(duration_sec, 1),
        'sample_count': len(samples),
        'start_pct': start_pct,
        'end_pct': end_pct,
        'drained_pct': drained_pct,
        'start_wh': start_wh,
        'end_wh': end_wh,
        'drained_wh': drained_wh,
        'avg_watts': avg_watts,
        'avg_watts_energy': avg_w_energy,
        'avg_watts_instant': avg_w_instant,
        'min_watts': round(min(watts), 2) if watts else None,
        'max_watts': round(max(watts), 2) if watts else None,
        'projected_battery_hours': projected_hours,
        'avg_cpu_c': round(sum(temps) / len(temps), 1) if temps else None,
        'max_cpu_c': round(max(temps), 1) if temps else None,
        'meta': meta or {},
    }


def _effective_watts(report: dict[str, Any]) -> float | None:
    dur = float(report.get('duration_sec') or 0)
    instant = report.get('avg_watts_instant')
    if instant is not None and dur < 1200:
        return float(instant)
    val = report.get('avg_watts')
    return float(val) if val is not None else (float(instant) if instant is not None else None)


def _effective_hours(report: dict[str, Any], watts: float | None) -> float | None:
    if watts and watts > 0.2:
        start_wh = report.get('start_wh')
        start_pct = report.get('start_pct')
        if start_wh and start_pct and start_pct > 0:
            est_full = float(start_wh) / (float(start_pct) / 100.0)
            return round(est_full / watts, 2)
    val = report.get('projected_battery_hours')
    return float(val) if val is not None else None


def compare_reports(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    w_before = _effective_watts(before)
    w_after = _effective_watts(after)
    watts_delta = round(w_after - w_before, 2) if (w_before is not None and w_after is not None) else None
    watt_savings_pct = None
    if w_before and w_after is not None and w_before > 0:
        watt_savings_pct = round(((w_before - w_after) / w_before) * 100, 1)
    return {
        'before_label': before.get('label', 'before'),
        'after_label': after.get('label', 'after'),
        'watts_before': w_before,
        'watts_after': w_after,
        'watts_delta': watts_delta,
        'watt_savings_pct': watt_savings_pct,
        'min_watts_before': before.get('min_watts'),
        'min_watts_after': after.get('min_watts'),
        'max_watts_before': before.get('max_watts'),
        'max_watts_after': after.get('max_watts'),
        'drained_pct_before': before.get('drained_pct'),
        'drained_pct_after': after.get('drained_pct'),
        'drained_wh_before': before.get('drained_wh'),
        'drained_wh_after': after.get('drained_wh'),
        'projected_hours_before': _effective_hours(before, w_before),
        'projected_hours_after': _effective_hours(after, w_after),
        'max_cpu_c_before': before.get('max_cpu_c'),
        'max_cpu_c_after': after.get('max_cpu_c'),
        'avg_cpu_c_before': before.get('avg_cpu_c'),
        'avg_cpu_c_after': after.get('avg_cpu_c'),
    }


def _resolve_report(ref: str, bench_dir: Path = BENCH_DIR) -> dict[str, Any]:
    path = Path(ref)
    if not path.is_file():
        candidate = bench_dir / f'{ref}.json'
        if candidate.is_file():
            path = candidate
        else:
            matches = sorted(bench_dir.glob(f'*{ref}*.json'))
            if not matches:
                raise FileNotFoundError(f'Benchmark report not found: {ref}')
            path = matches[-1]
    return json.loads(path.read_text(encoding='utf-8'))


def run_benchmark(
    *,
    duration_sec: float,
    interval_sec: float = 2.0,
    label: str = 'run',
    bench_dir: Path = BENCH_DIR,
) -> dict[str, Any]:
    start_snap = collect_status()
    if not start_snap['batteries']:
        raise RuntimeError('No system battery detected for battery drain benchmarking.')
    if start_snap['ac_online'] is True:
        print('Warning: AC power is currently connected. Unplug for an accurate battery drain test.', file=sys.stderr)

    samples: list[dict[str, Any]] = []
    started = time.monotonic()
    deadline = started + duration_sec
    print(f'Benchmark "{label}" running for {duration_sec:.0f}s (sampling every {interval_sec:.0f}s)...', flush=True)
    while True:
        bats = discover_batteries()
        bat = bats[0] if bats else {}
        temps = read_temperatures()
        samples.append({
            't': round(time.monotonic() - started, 1),
            'capacity': bat.get('capacity'),
            'status': bat.get('status'),
            'power_watts': bat.get('power_watts'),
            'energy_now_wh': bat.get('energy_now_wh'),
            'energy_full_wh': bat.get('energy_full_wh'),
            'cpu_c': temps.get('cpu_c'),
        })
        now = time.monotonic()
        if now >= deadline:
            break
        time.sleep(min(interval_sec, max(0.1, deadline - now)))

    elapsed = max(0.1, time.monotonic() - started)
    report = summarize_samples(
        samples,
        label=label,
        duration_sec=elapsed,
        meta={
            'power_profile': start_snap['power_profile'],
            'displays': start_snap['displays'],
            'effects_reduced': bool((start_snap.get('power_daemon') or {}).get('effects_reduced')),
            'power_tuning_active': bool(start_snap['power_tuning']['active']),
        },
    )
    bench_dir.mkdir(parents=True, exist_ok=True)
    safe_label = ''.join(ch if (ch.isalnum() or ch in '-_') else '_' for ch in label) or 'run'
    out_path = bench_dir / f'{safe_label}.json'
    out_path.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    report['saved_to'] = str(out_path)
    return report


def print_comparison(diff: dict[str, Any]) -> None:
    print(f"Power Benchmark Comparison: {diff['before_label']}  ->  {diff['after_label']}")
    print(f"  Avg power draw  : {diff['watts_before']} W  ->  {diff['watts_after']} W"
          + (f"  ({diff['watt_savings_pct']:+.1f}% savings, {diff['watts_delta']:+.2f} W)" if diff['watt_savings_pct'] is not None else ''))
    if diff.get('min_watts_before') is not None and diff.get('min_watts_after') is not None:
        print(f"  Power range     : {diff['min_watts_before']}–{diff['max_watts_before']} W  ->  "
              f"{diff['min_watts_after']}–{diff['max_watts_after']} W")
    print(f"  EC energy delta : {diff['drained_pct_before']}% ({diff['drained_wh_before']} Wh)  ->  "
          f"{diff['drained_pct_after']}% ({diff['drained_wh_after']} Wh)")
    print(f"  Projected life  : {diff['projected_hours_before']} h  ->  {diff['projected_hours_after']} h")
    print(f"  CPU temp (avg)  : {diff['avg_cpu_c_before']}°C  ->  {diff['avg_cpu_c_after']}°C")
    print(f"  CPU temp (max)  : {diff['max_cpu_c_before']}°C  ->  {diff['max_cpu_c_after']}°C")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)

    p_status = sub.add_parser('status', help='Show live power, battery, thermal, and sleep status.')
    p_status.add_argument('--json', action='store_true')

    p_bench = sub.add_parser('bench', help='Measure battery drain and CPU temperature over a timed window.')
    p_bench.add_argument('--minutes', type=float, default=5.0, help='Duration in minutes (default: 5).')
    p_bench.add_argument('--seconds', type=float, default=None, help='Override duration in seconds.')
    p_bench.add_argument('--interval', type=float, default=2.0, help='Sample interval in seconds.')
    p_bench.add_argument('--label', default='run', help='Label for saving/comparing this run.')
    p_bench.add_argument('--json', action='store_true')

    p_cmp = sub.add_parser('compare', help='Compare two saved benchmark runs (e.g. baseline optimized).')
    p_cmp.add_argument('before')
    p_cmp.add_argument('after')
    p_cmp.add_argument('--json', action='store_true')

    args = parser.parse_args(argv)
    if args.action == 'status':
        snap = collect_status()
        if args.json:
            print(json.dumps(snap, indent=2))
        else:
            print_status(snap)
        return 0
    if args.action == 'bench':
        dur = args.seconds if args.seconds is not None else args.minutes * 60.0
        report = run_benchmark(duration_sec=dur, interval_sec=args.interval, label=args.label)
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            print(f"\nSaved benchmark: {report['saved_to']}")
            print(f"  Drained        : {report['drained_pct']}% ({report['drained_wh']} Wh) over {report['duration_sec']}s")
            print(f"  Average draw   : {report['avg_watts']} W (min {report['min_watts']} W / max {report['max_watts']} W)")
            print(f"  Projected life : {report['projected_battery_hours']} h")
            print(f"  CPU temp       : avg {report['avg_cpu_c']}°C / max {report['max_cpu_c']}°C")
        return 0
    if args.action == 'compare':
        diff = compare_reports(_resolve_report(args.before), _resolve_report(args.after))
        if args.json:
            print(json.dumps(diff, indent=2))
        else:
            print_comparison(diff)
        return 0
    return 2


if __name__ == '__main__':
    raise SystemExit(main())
