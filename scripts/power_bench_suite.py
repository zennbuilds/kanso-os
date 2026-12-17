#!/usr/bin/env python3
"""Controlled, reproducible 4-way Kanso OS power benchmark suite & SVG chart generator."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from power_bench import collect_status, summarize_samples  # noqa: E402
from power_policy import (  # noqa: E402
    discover_batteries,
    read_temperatures,
    set_active_power_profile,
)

SUITE_DIR = Path.home() / '.local/state/kanso/power-bench/suite'
# Open Creative Commons 1080p60 YouTube video (Big Buck Bunny 60fps) for reproducible testing.
DEFAULT_YOUTUBE_URL = 'https://www.youtube.com/watch?v=aqz-KE-bpKQ'


def _run(argv: list[str], timeout: float = 10.0, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False, env=env)
    except (OSError, subprocess.SubprocessError):
        return None


def _notify(title: str, body: str, urgency: str = 'normal') -> None:
    _run(['notify-send', '-u', urgency, '-a', 'Kanso Power Bench', title, body], timeout=3.0)


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding='utf-8').strip()
    except OSError:
        return ''


def _top_processes(limit: int = 6) -> list[dict[str, Any]]:
    res = _run(['ps', '-eo', 'pcpu=,comm=', '--sort=-pcpu'], timeout=3.0)
    if not res or res.returncode != 0:
        return []
    out: list[dict[str, Any]] = []
    for line in res.stdout.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2:
            continue
        try:
            pct = float(parts[0])
        except ValueError:
            continue
        if parts[1] == 'ps':
            continue
        out.append({'comm': parts[1], 'cpu_pct': pct})
        if len(out) >= limit:
            break
    return out


def _browser_decode_metrics() -> dict[str, Any]:
    res = _run(['ps', '-eo', 'pcpu=,comm='], timeout=3.0)
    zen_cpu = 0.0
    rdd_cpu = 0.0
    antigravity_cpu = 0.0
    if res and res.returncode == 0:
        for line in res.stdout.splitlines():
            parts = line.strip().split(None, 1)
            if len(parts) != 2:
                continue
            try:
                pct = float(parts[0])
            except ValueError:
                continue
            comm = parts[1]
            if comm in {'zen-bin', 'Isolated Web Co', 'WebExtensions', 'Utility Process'}:
                zen_cpu += pct
            elif comm == 'RDD Process':
                rdd_cpu += pct
            elif 'antigravity' in comm.lower():
                antigravity_cpu += pct
    gpu_mhz = None
    for card in sorted(Path('/sys/class/drm').glob('card*/gt_cur_freq_mhz')):
        raw = _read_text(card)
        if raw.isdigit():
            gpu_mhz = int(raw)
            break
    return {
        'browser_cpu_pct': round(zen_cpu, 1),
        'rdd_cpu_pct': round(rdd_cpu, 1),
        'antigravity_cpu_pct': round(antigravity_cpu, 1),
        'gpu_mhz': gpu_mhz,
    }


def _env_audit() -> dict[str, Any]:
    kernel = _read_text(Path('/proc/version')).split()[2] if _read_text(Path('/proc/version')) else ''
    cpu_model = ''
    for line in _read_text(Path('/proc/cpuinfo')).splitlines():
        if line.lower().startswith('model name'):
            cpu_model = line.split(':', 1)[1].strip()
            break
    brightness = ''
    bres = _run(['brightnessctl', '-m', '-c', 'backlight'], timeout=3.0)
    if bres and bres.returncode == 0:
        fields = bres.stdout.strip().split(',')
        if len(fields) >= 4:
            brightness = fields[3]
    blur_res = _run(['hyprctl', 'getoption', 'decoration:blur:enabled'], timeout=3.0)
    blur_on = bool(blur_res and 'bool: true' in blur_res.stdout)
    return {
        'kernel': kernel,
        'cpu_model': cpu_model,
        'brightness': brightness,
        'pcie_aspm': _read_text(Path('/sys/module/pcie_aspm/parameters/policy')),
        'iwlwifi_power_save': _read_text(Path('/sys/module/iwlwifi/parameters/power_save')),
        'iwlmvm_power_scheme': _read_text(Path('/sys/module/iwlmvm/parameters/power_scheme')),
        'platform_profile': _read_text(Path('/sys/firmware/acpi/platform_profile')),
        'blur_enabled': blur_on,
        'status': collect_status(),
    }


def _find_zen_source_profile() -> Path | None:
    zen_root = Path.home() / '.zen'
    if not zen_root.is_dir():
        return None
    for cand in sorted(zen_root.iterdir()):
        if cand.is_dir() and (cand / 'cookies.sqlite').is_file():
            return cand
    return None


def _prepare_zen_profile(decode_mode: str) -> tuple[Path, dict[str, str]]:
    """Build an isolated temp Zen profile with cookies copied and explicit SW vs VA-API prefs."""
    tmp = Path(tempfile.mkdtemp(prefix=f'kanso-bench-zen-{decode_mode}-'))
    src = _find_zen_source_profile()
    if src is not None:
        for fname in ('cookies.sqlite', 'cookies.sqlite-wal', 'cookies.sqlite-shm'):
            f = src / fname
            if f.is_file():
                try:
                    shutil.copy2(f, tmp / fname)
                except OSError:
                    pass

    vaapi = decode_mode == 'vaapi'
    lines = [
        'user_pref("browser.shell.checkDefaultBrowser", false);',
        'user_pref("browser.startup.homepage_override.mstone", "ignore");',
        'user_pref("zen.welcome-screen.seen", true);',
        'user_pref("media.autoplay.default", 0);',
        'user_pref("media.autoplay.blocking_policy", 0);',
        'user_pref("media.autoplay.allow-extension-background-pages", true);',
    ]
    if decode_mode == 'sw':
        lines += [
            'user_pref("media.hardware-video-decoding.enabled", false);',
            'user_pref("media.hardware-video-decoding.force-enabled", false);',
            'user_pref("media.ffmpeg.vaapi.enabled", false);',
            'user_pref("media.rdd-ffmpeg.enabled", false);',
        ]
    elif vaapi:
        lines += [
            'user_pref("media.hardware-video-decoding.enabled", true);',
            'user_pref("media.hardware-video-decoding.force-enabled", true);',
            'user_pref("media.ffmpeg.vaapi.enabled", true);',
            'user_pref("media.rdd-ffmpeg.enabled", true);',
            'user_pref("media.av1.enabled", true);',
        ]
    (tmp / 'user.js').write_text('\n'.join(lines) + '\n', encoding='utf-8')

    env = dict(os.environ)
    env['MOZ_ENABLE_WAYLAND'] = '1'
    if decode_mode == 'sw':
        env['LIBVA_DRIVER_NAME'] = 'none'
    elif vaapi:
        env['LIBVA_DRIVER_NAME'] = 'iHD'
    else:
        env.pop('LIBVA_DRIVER_NAME', None)
    return tmp, env


def _sample_window(
    *,
    label: str,
    workload: str,
    config_id: str,
    duration_sec: float,
    warmup_sec: float,
    interval_sec: float = 2.0,
    suite_dir: Path = SUITE_DIR,
) -> dict[str, Any]:
    if warmup_sec > 0:
        time.sleep(warmup_sec)

    audit = _env_audit()
    samples: list[dict[str, Any]] = []
    decode_samples: list[dict[str, Any]] = []
    started = time.monotonic()
    deadline = started + duration_sec
    sample_idx = 0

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
        if sample_idx % 5 == 0:
            decode_samples.append(_browser_decode_metrics())
        sample_idx += 1
        now = time.monotonic()
        if now >= deadline:
            break
        time.sleep(min(interval_sec, max(0.1, deadline - now)))

    elapsed = max(0.1, time.monotonic() - started)

    def _avg(key: str) -> float | None:
        vals = [d[key] for d in decode_samples if d.get(key) is not None]
        return round(sum(vals) / len(vals), 1) if vals else None

    report = summarize_samples(
        samples,
        label=label,
        duration_sec=elapsed,
        meta={
            'config_id': config_id,
            'workload': workload,
            'audit': {k: v for k, v in audit.items() if k != 'status'},
            'power_profile': audit['status'].get('power_profile'),
            'profile_daemon': audit['status'].get('profile_daemon'),
            'effects_reduced': bool((audit['status'].get('power_daemon') or {}).get('effects_reduced')),
            'power_tuning_active': bool((audit['status'].get('power_tuning') or {}).get('active')),
            'avg_browser_cpu_pct': _avg('browser_cpu_pct'),
            'avg_rdd_cpu_pct': _avg('rdd_cpu_pct'),
            'avg_antigravity_cpu_pct': _avg('antigravity_cpu_pct'),
            'avg_gpu_mhz': _avg('gpu_mhz'),
            'top_processes_end': _top_processes(),
        },
    )
    suite_dir.mkdir(parents=True, exist_ok=True)
    out_path = suite_dir / f'{label}.json'
    out_path.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    report['saved_to'] = str(out_path)
    return report


def _run_youtube_case(
    *,
    label: str,
    config_id: str,
    decode_mode: str,
    url: str,
    duration_sec: float,
    warmup_sec: float,
    suite_dir: Path,
) -> dict[str, Any]:
    browser = shutil.which('zen-browser') or shutil.which('firefox')
    if not browser:
        raise RuntimeError('Neither zen-browser nor firefox was found in PATH.')
    profile_dir, env = _prepare_zen_profile(decode_mode)
    proc = subprocess.Popen(
        [browser, '--new-instance', '--profile', str(profile_dir), url],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
        start_new_session=True,
    )
    try:
        return _sample_window(
            label=label,
            workload='youtube',
            config_id=config_id,
            duration_sec=duration_sec,
            warmup_sec=warmup_sec,
            suite_dir=suite_dir,
        )
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=6)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        shutil.rmtree(profile_dir, ignore_errors=True)


def _close_background_apps() -> None:
    """Gracefully terminate Antigravity and pre-existing browsers so background CPU is 0%."""
    for name in ('antigravity', 'zen-bin', 'firefox'):
        _run(['pkill', '-TERM', '-x', name], timeout=3.0)
    time.sleep(3.0)
    for name in ('antigravity', 'zen-bin', 'firefox'):
        _run(['pkill', '-KILL', '-x', name], timeout=3.0)
    time.sleep(2.0)


def run_phase(
    *,
    phase: str,
    url: str,
    brightness_pct: int,
    idle_sec: float,
    youtube_sec: float,
    warmup_sec: float,
    countdown_sec: int,
    suite_dir: Path,
    close_apps: bool = False,
    dry_run: bool = False,
) -> list[dict[str, Any]]:
    if phase == 'optimized':
        plan = [
            ('opt_idle', 'kanso_tuned', 'idle', 'none', 'power-saver'),
            ('opt_sw_youtube', 'kanso_tuned_sw', 'youtube', 'sw', 'power-saver'),
            ('opt_vaapi_youtube', 'kanso_tuned_vaapi', 'youtube', 'vaapi', 'power-saver'),
        ]
    elif phase == 'stock':
        plan = [
            ('stock_balanced_idle', 'stock_balanced', 'idle', 'none', 'balanced'),
            ('stock_balanced_youtube', 'stock_balanced', 'youtube', 'stock', 'balanced'),
            ('stock_powersaver_idle', 'stock_powersaver', 'idle', 'none', 'power-saver'),
            ('stock_powersaver_youtube', 'stock_powersaver', 'youtube', 'stock', 'power-saver'),
        ]
    else:
        raise ValueError(f'Unknown phase: {phase}')

    if dry_run:
        print(f'[dry-run] Phase "{phase}" plan (brightness={brightness_pct}%, muted, url={url}):')
        for label, cfg, workload, dec, prof in plan:
            dur = idle_sec if workload == 'idle' else youtube_sec
            print(f'  - {label:<26} config={cfg:<18} workload={workload:<7} decode={dec:<5} profile={prof:<11} dur={dur:.0f}s')
        return []

    bats = discover_batteries()
    if not bats:
        raise RuntimeError('No system battery detected.')

    if countdown_sec > 0:
        msg = (
            f'Starting in {countdown_sec}s — Antigravity & browsers will be closed automatically for 0% background load.'
            if close_apps
            else f'Starting in {countdown_sec}s — close Antigravity & extra windows now for a clean 0 W background.'
        )
        _notify(f'Kanso Power Benchmark ({phase})', msg)
        time.sleep(countdown_sec)

    if close_apps:
        _close_background_apps()

    # Save and lock brightness & mute state for strict cross-run parity.
    prev_brightness = None
    bres = _run(['brightnessctl', '-c', 'backlight', 'get'], timeout=3.0)
    if bres and bres.returncode == 0 and bres.stdout.strip().isdigit():
        prev_brightness = bres.stdout.strip()
    prev_muted = False
    mres = _run(['wpctl', 'get-volume', '@DEFAULT_AUDIO_SINK@'], timeout=3.0)
    if mres and mres.returncode == 0 and '[MUTED]' in mres.stdout:
        prev_muted = True

    results: list[dict[str, Any]] = []
    try:
        _run(['brightnessctl', '-q', '-c', 'backlight', 'set', f'{brightness_pct}%'], timeout=3.0)
        _run(['wpctl', 'set-mute', '@DEFAULT_AUDIO_SINK@', '1'], timeout=3.0)

        for label, cfg, workload, dec, prof in plan:
            set_active_power_profile(prof)
            if workload == 'idle':
                rep = _sample_window(
                    label=label,
                    workload='idle',
                    config_id=cfg,
                    duration_sec=idle_sec,
                    warmup_sec=warmup_sec,
                    suite_dir=suite_dir,
                )
            else:
                rep = _run_youtube_case(
                    label=label,
                    config_id=cfg,
                    decode_mode=dec,
                    url=url,
                    duration_sec=youtube_sec,
                    warmup_sec=max(warmup_sec, 20.0),
                    suite_dir=suite_dir,
                )
            results.append(rep)
    finally:
        if prev_brightness is not None:
            _run(['brightnessctl', '-q', '-c', 'backlight', 'set', prev_brightness], timeout=3.0)
        if not prev_muted:
            _run(['wpctl', 'set-mute', '@DEFAULT_AUDIO_SINK@', '0'], timeout=3.0)

    summary_lines = [f"{r['label']}: {r['avg_watts']} W ({r['avg_cpu_c']}°C)" for r in results]
    _notify(f'Kanso Benchmark Phase "{phase}" Complete', ' · '.join(summary_lines))
    return results


def build_suite_summary(suite_dir: Path = SUITE_DIR) -> dict[str, Any]:
    reports: dict[str, dict[str, Any]] = {}
    if suite_dir.is_dir():
        for path in sorted(suite_dir.glob('*.json')):
            try:
                data = json.loads(path.read_text(encoding='utf-8'))
                if isinstance(data, dict) and data.get('label'):
                    reports[data['label']] = data
            except (OSError, ValueError):
                continue

    def _w(name: str) -> float | None:
        r = reports.get(name)
        if not r:
            return None
        val = r.get('avg_watts_instant') if (r.get('duration_sec', 0) < 1200 and r.get('avg_watts_instant') is not None) else r.get('avg_watts')
        return round(float(val), 2) if val is not None else None

    def _pct_drop(base: float | None, val: float | None) -> float | None:
        if base and val is not None and base > 0:
            return round(((base - val) / base) * 100.0, 1)
        return None

    base_idle = _w('stock_balanced_idle')
    base_yt = _w('stock_balanced_youtube')
    ps_yt = _w('stock_powersaver_youtube')

    rows = []
    order = (
        ('stock_balanced_idle', 'Stock Balanced', 'Idle'),
        ('stock_powersaver_idle', 'Stock Power-Saver', 'Idle'),
        ('opt_idle', 'Kanso OS Tuned', 'Idle'),
        ('stock_balanced_youtube', 'Stock Balanced', 'YouTube (1080p60)'),
        ('stock_powersaver_youtube', 'Stock Power-Saver', 'YouTube (1080p60)'),
        ('opt_sw_youtube', 'Kanso OS Tuned (SW)', 'YouTube (1080p60)'),
        ('opt_vaapi_youtube', 'Kanso OS Tuned + VA-API', 'YouTube (1080p60)'),
    )
    for key, title, workload in order:
        r = reports.get(key)
        if not r:
            continue
        w = _w(key)
        ref = base_idle if workload == 'Idle' else base_yt
        meta = r.get('meta') or {}
        rows.append({
            'key': key,
            'title': title,
            'workload': workload,
            'avg_watts': w,
            'min_watts': r.get('min_watts'),
            'max_watts': r.get('max_watts'),
            'vs_stock_balanced_pct': _pct_drop(ref, w),
            'vs_stock_powersaver_pct': _pct_drop(ps_yt, w) if workload != 'Idle' else None,
            'projected_hours': r.get('projected_battery_hours'),
            'avg_cpu_c': r.get('avg_cpu_c'),
            'max_cpu_c': r.get('max_cpu_c'),
            'avg_browser_cpu_pct': meta.get('avg_browser_cpu_pct'),
            'avg_rdd_cpu_pct': meta.get('avg_rdd_cpu_pct'),
            'avg_antigravity_cpu_pct': meta.get('avg_antigravity_cpu_pct'),
        })

    return {
        'generated_at': datetime.now(timezone.utc).isoformat(),
        'rows': rows,
        'missing': [key for key, _, _ in order if key not in reports],
    }


def render_comparison_svg(summary: dict[str, Any], *, dark: bool = True) -> str:
    """Render a crisp, HN/X-ready horizontal bar chart SVG from real suite results."""
    rows = summary.get('rows', [])
    bg = '#0e1116' if dark else '#f8fafc'
    card = '#161b22' if dark else '#ffffff'
    fg = '#f0f6fc' if dark else '#0f172a'
    muted = '#8b949e' if dark else '#64748b'
    grid = '#262c36' if dark else '#e2e8f0'
    colors = {
        'stock_balanced_idle': '#ef4444',
        'stock_powersaver_idle': '#f59e0b',
        'opt_idle': '#22c55e',
        'stock_balanced_youtube': '#ef4444',
        'stock_powersaver_youtube': '#f59e0b',
        'opt_sw_youtube': '#38bdf8',
        'opt_vaapi_youtube': '#22c55e',
    }
    width = 880
    bar_h = 34
    gap = 14
    header_h = 92
    footer_h = 46
    height = header_h + max(1, len(rows)) * (bar_h + gap) + footer_h
    max_w = max((float(r['avg_watts'] or 0) for r in rows), default=12.0) * 1.18
    left_x = 245
    bar_max_px = 450

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        f'<rect width="100%" height="100%" rx="18" fill="{bg}"/>',
        f'<rect x="16" y="16" width="{width - 32}" height="{height - 32}" rx="14" fill="{card}" stroke="{grid}"/>',
        f'<text x="38" y="50" fill="{fg}" font-family="Inter, system-ui, sans-serif" font-size="21" font-weight="700">Kanso OS Laptop Power Consumption (Lower is Better)</text>',
        f'<text x="38" y="72" fill="{muted}" font-family="Inter, system-ui, sans-serif" font-size="13">Controlled battery benchmark · fixed 50% brightness · muted audio · 2s power_now sampling</text>',
    ]

    for idx, row in enumerate(rows):
        y = header_h + idx * (bar_h + gap)
        w = float(row['avg_watts'] or 0)
        bw = max(4.0, (w / max_w) * bar_max_px) if max_w > 0 else 4.0
        fill = colors.get(row['key'], '#38bdf8')
        label = f"{row['title']}"
        sub = row['workload']
        delta = row.get('vs_stock_balanced_pct')
        val_text = f"{w:.2f} W"
        if delta is not None and delta != 0 and not row['key'].startswith('stock_balanced'):
            val_text += f"  ({-delta:+.1f}%)"
        if row.get('avg_cpu_c') is not None:
            val_text += f" · {row['avg_cpu_c']}°C"

        parts.append(f'<text x="{left_x - 14}" y="{y + 15}" text-anchor="end" fill="{fg}" font-family="Inter, system-ui, sans-serif" font-size="13" font-weight="600">{label}</text>')
        parts.append(f'<text x="{left_x - 14}" y="{y + 30}" text-anchor="end" fill="{muted}" font-family="Inter, system-ui, sans-serif" font-size="11">{sub}</text>')
        parts.append(f'<rect x="{left_x}" y="{y + 4}" width="{bar_max_px}" height="{bar_h - 8}" rx="8" fill="{grid}" opacity="0.45"/>')
        parts.append(f'<rect x="{left_x}" y="{y + 4}" width="{bw:.1f}" height="{bar_h - 8}" rx="8" fill="{fill}"/>')
        parts.append(f'<text x="{left_x + bw + 12:.1f}" y="{y + 22}" fill="{fg}" font-family="JetBrains Mono, monospace" font-size="13" font-weight="600">{val_text}</text>')

    parts.append(f'<text x="38" y="{height - 26}" fill="{muted}" font-family="Inter, system-ui, sans-serif" font-size="11">Generated from raw /sys/class/power_supply/BAT0/power_now telemetry by Kanso OS power_bench_suite.py</text>')
    parts.append('</svg>')
    return '\n'.join(parts) + '\n'


def print_markdown_report(summary: dict[str, Any]) -> None:
    print('| Configuration | Workload | Avg Power | Range | vs Stock Balanced | CPU Avg / Max | Browser / RDD CPU |')
    print('| --- | --- | ---: | ---: | ---: | ---: | ---: |')
    for r in summary['rows']:
        rng = f"{r['min_watts']}–{r['max_watts']} W" if r['min_watts'] is not None else '—'
        vs = f"{-r['vs_stock_balanced_pct']:+.1f}%" if r['vs_stock_balanced_pct'] is not None and not r['key'].startswith('stock_balanced') else 'baseline'
        temps = f"{r['avg_cpu_c']}°C / {r['max_cpu_c']}°C" if r['avg_cpu_c'] is not None else '—'
        bcpu = f"{r['avg_browser_cpu_pct']}% / {r['avg_rdd_cpu_pct']}%" if r['avg_browser_cpu_pct'] is not None else '—'
        print(f"| {r['title']} | {r['workload']} | **{r['avg_watts']:.2f} W** | {rng} | {vs} | {temps} | {bcpu} |")
    if summary['missing']:
        print(f"\nMissing runs: {', '.join(summary['missing'])}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='cmd', required=True)

    p_run = sub.add_parser('run', help='Execute a controlled benchmark phase (optimized or stock).')
    p_run.add_argument('--phase', choices=('optimized', 'stock'), required=True)
    p_run.add_argument('--url', default=DEFAULT_YOUTUBE_URL)
    p_run.add_argument('--brightness', type=int, default=50)
    p_run.add_argument('--idle-sec', type=float, default=180.0)
    p_run.add_argument('--youtube-sec', type=float, default=300.0)
    p_run.add_argument('--warmup-sec', type=float, default=15.0)
    p_run.add_argument('--countdown', type=int, default=15)
    p_run.add_argument('--close-apps', action='store_true', help='Terminate Antigravity and browsers before sampling for zero background load.')
    p_run.add_argument('--suite-dir', type=Path, default=SUITE_DIR)
    p_run.add_argument('--dry-run', action='store_true')

    p_rep = sub.add_parser('report', help='Print Markdown table and render SVG charts from saved suite runs.')
    p_rep.add_argument('--suite-dir', type=Path, default=SUITE_DIR)
    p_rep.add_argument('--json', action='store_true')

    args = parser.parse_args(argv)
    if args.cmd == 'run':
        run_phase(
            phase=args.phase,
            url=args.url,
            brightness_pct=args.brightness,
            idle_sec=args.idle_sec,
            youtube_sec=args.youtube_sec,
            warmup_sec=args.warmup_sec,
            countdown_sec=args.countdown,
            suite_dir=args.suite_dir,
            close_apps=args.close_apps,
            dry_run=args.dry_run,
        )
        return 0
    if args.cmd == 'report':
        summary = build_suite_summary(args.suite_dir)
        args.suite_dir.mkdir(parents=True, exist_ok=True)
        dark_svg = args.suite_dir / 'power-comparison-dark.svg'
        light_svg = args.suite_dir / 'power-comparison-light.svg'
        dark_svg.write_text(render_comparison_svg(summary, dark=True), encoding='utf-8')
        light_svg.write_text(render_comparison_svg(summary, dark=False), encoding='utf-8')
        if args.json:
            print(json.dumps({**summary, 'charts': [str(dark_svg), str(light_svg)]}, indent=2))
        else:
            print_markdown_report(summary)
            print(f'\nCharts written:\n  {dark_svg}\n  {light_svg}')
        return 0
    return 2


if __name__ == '__main__':
    raise SystemExit(main())
