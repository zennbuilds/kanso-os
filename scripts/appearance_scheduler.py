#!/usr/bin/env python3
"""Switch the active desktop between light and dark at sunrise and sunset."""

from __future__ import annotations

import argparse
import fcntl
import json
import math
import os
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime, timedelta, timezone, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


POLL_SECONDS = 20
ZENITH = 90.833


def atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def read_enabled(path: Path) -> bool:
    try:
        return path.read_text(encoding="utf-8").strip() == "enabled"
    except OSError:
        return False


def write_enabled(path: Path, enabled: bool) -> None:
    atomic_write(path, "enabled\n" if enabled else "disabled\n")


def parse_location_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return values
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line.removeprefix("export ").strip()
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip("'\"")
    return values


def load_coordinates() -> tuple[float, float, str]:
    values = dict(os.environ)
    candidates: list[Path] = []
    explicit = os.environ.get("KANSO_LOCATION_FILE")
    if explicit:
        candidates.append(Path(explicit).expanduser())
    config_home = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    candidates.extend((config_home / "kanso/location.env", Path.home() / ".location.env"))
    source = "environment"
    for candidate in candidates:
        file_values = parse_location_file(candidate)
        if file_values:
            values = {**file_values, **values}
            source = candidate.name
            break

    latitude_text = values.get("KANSO_LATITUDE") or values.get("LATITUDE")
    longitude_text = values.get("KANSO_LONGITUDE") or values.get("LONGITUDE")
    if latitude_text is None or longitude_text is None:
        raise ValueError(
            "Set KANSO_LATITUDE and KANSO_LONGITUDE in ~/.config/kanso/location.env "
            "or keep the legacy ~/.location.env file."
        )
    try:
        latitude = float(latitude_text)
        longitude = float(longitude_text)
    except ValueError as error:
        raise ValueError("Location coordinates must be decimal numbers.") from error
    if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
        raise ValueError("Location coordinates are outside valid latitude/longitude ranges.")
    return latitude, longitude, source


def solar_event(day: date, latitude: float, longitude: float, sunrise: bool) -> tuple[datetime | None, str | None]:
    day_number = day.timetuple().tm_yday
    longitude_hour = longitude / 15
    approximate = day_number + ((6 if sunrise else 18) - longitude_hour) / 24
    mean_anomaly = 0.9856 * approximate - 3.289
    true_longitude = (
        mean_anomaly
        + 1.916 * math.sin(math.radians(mean_anomaly))
        + 0.020 * math.sin(math.radians(2 * mean_anomaly))
        + 282.634
    ) % 360
    right_ascension = math.degrees(math.atan(0.91764 * math.tan(math.radians(true_longitude)))) % 360
    right_ascension += math.floor(true_longitude / 90) * 90 - math.floor(right_ascension / 90) * 90
    right_ascension /= 15
    sine_declination = 0.39782 * math.sin(math.radians(true_longitude))
    cosine_declination = math.cos(math.asin(sine_declination))
    cosine_hour = (
        math.cos(math.radians(ZENITH))
        - sine_declination * math.sin(math.radians(latitude))
    ) / (cosine_declination * math.cos(math.radians(latitude)))
    if cosine_hour > 1:
        return None, "polar-night"
    if cosine_hour < -1:
        return None, "midnight-sun"
    hour_angle = 360 - math.degrees(math.acos(cosine_hour)) if sunrise else math.degrees(math.acos(cosine_hour))
    local_mean_time = hour_angle / 15 + right_ascension - 0.06571 * approximate - 6.622
    utc_hours = (local_mean_time - longitude_hour) % 24
    midnight = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    return midnight + timedelta(hours=utc_hours), None


def local_timezone() -> tzinfo:
    """Return the system zone with transition rules, rather than today's offset."""
    key = os.environ.get("TZ", "").removeprefix(":")
    if key:
        try:
            return ZoneInfo(key)
        except (ValueError, ZoneInfoNotFoundError):
            pass
    try:
        with Path("/etc/localtime").open("rb") as zone_file:
            return ZoneInfo.from_file(zone_file)
    except (OSError, ValueError):
        return datetime.now().astimezone().tzinfo or timezone.utc


def event_on_local_day(event: datetime | None, day: date, zone: tzinfo) -> datetime | None:
    """Put a UTC solar clock time on the UTC date that gives the requested local date."""
    if event is None:
        return None
    for offset in (-1, 0, 1):
        candidate = event + timedelta(days=offset)
        if candidate.astimezone(zone).date() == day:
            return candidate
    return event


def calculate(
    latitude: float,
    longitude: float,
    source: str,
    enabled: bool,
    now: datetime | None = None,
) -> dict[str, object]:
    now_utc = now.astimezone(timezone.utc) if now is not None else datetime.now(timezone.utc)
    local_zone = local_timezone()
    local_day = now_utc.astimezone(local_zone).date()
    sunrise, polar = solar_event(local_day, latitude, longitude, True)
    sunset, _ = solar_event(local_day, latitude, longitude, False)
    sunrise = event_on_local_day(sunrise, local_day, local_zone)
    sunset = event_on_local_day(sunset, local_day, local_zone)

    if sunrise is None or sunset is None:
        light = polar == "midnight-sun"
        phase = "polar-day" if light else "polar-night"
        next_event = None
    elif sunrise <= now_utc < sunset:
        light = True
        phase = "day"
        next_event = sunset
    elif now_utc < sunrise:
        light = False
        phase = "night"
        next_event = sunrise
    else:
        light = False
        phase = "night"
        next_event, _ = solar_event(local_day + timedelta(days=1), latitude, longitude, True)
        next_event = event_on_local_day(next_event, local_day + timedelta(days=1), local_zone)

    def local_iso(value: datetime | None) -> str | None:
        return value.astimezone(local_zone).isoformat(timespec="minutes") if value else None

    return {
        "enabled": enabled,
        "phase": phase,
        "desired_mode": "light" if light else "dark",
        "sunrise": local_iso(sunrise),
        "sunset": local_iso(sunset),
        "next_event": local_iso(next_event),
        "location_source": source,
        "checked_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }


def current_mode(state_dir: Path) -> str:
    try:
        mode = (state_dir / "appearance-mode").read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return mode if mode in {"dark", "light"} else ""


def write_status(path: Path, status: dict[str, object]) -> None:
    atomic_write(path, json.dumps(status, separators=(",", ":")) + "\n")


def sync_once(state_dir: Path, switcher: Path, apply: bool) -> tuple[dict[str, object], bool]:
    enabled_file = state_dir / "auto-appearance"
    status_file = state_dir / "auto-appearance-status.json"
    enabled = read_enabled(enabled_file)
    try:
        latitude, longitude, source = load_coordinates()
        status = calculate(latitude, longitude, source, enabled)
    except ValueError as error:
        status = {
            "enabled": enabled,
            "phase": "unavailable",
            "desired_mode": None,
            "error": str(error),
            "checked_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        write_status(status_file, status)
        return status, False

    changed = False
    desired = str(status["desired_mode"])
    if apply and enabled and current_mode(state_dir) != desired:
        try:
            result = subprocess.run(
                [str(switcher), "--mode", desired],
                capture_output=True,
                text=True,
                check=False,
                timeout=120,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            status["error"] = f"Theme switch failed: {error}"
        else:
            if result.returncode == 0:
                changed = True
                status["applied_mode"] = desired
            else:
                detail = result.stderr.strip().splitlines()
                status["error"] = detail[-1] if detail else "Theme switch failed."
    write_status(status_file, status)
    return status, changed


def run_daemon(state_dir: Path, switcher: Path) -> int:
    state_dir.mkdir(parents=True, exist_ok=True)
    lock_path = state_dir / "auto-appearance-daemon.lock"
    with lock_path.open("a", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        while True:
            sync_once(state_dir, switcher, apply=True)
            time.sleep(POLL_SECONDS)


def main() -> int:
    parser = argparse.ArgumentParser()
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--daemon", action="store_true")
    actions.add_argument("--sync", action="store_true")
    actions.add_argument("--calculate", action="store_true")
    actions.add_argument("--status", action="store_true")
    actions.add_argument("--enable", action="store_true")
    actions.add_argument("--disable", action="store_true")
    actions.add_argument("--toggle", action="store_true")
    parser.add_argument("--state-dir", type=Path, default=Path.home() / ".local/state/kanso")
    parser.add_argument("--switcher", type=Path, default=Path(__file__).resolve().parent / "switch_theme.sh")
    arguments = parser.parse_args()
    enabled_file = arguments.state_dir / "auto-appearance"

    if arguments.daemon:
        return run_daemon(arguments.state_dir, arguments.switcher)
    if arguments.enable or arguments.disable or arguments.toggle:
        enabled = arguments.enable or (arguments.toggle and not read_enabled(enabled_file))
        write_enabled(enabled_file, enabled)
        status, _ = sync_once(arguments.state_dir, arguments.switcher, apply=enabled)
        print(json.dumps(status, separators=(",", ":")))
        return 0
    if arguments.status:
        try:
            print((arguments.state_dir / "auto-appearance-status.json").read_text(encoding="utf-8").strip())
            return 0
        except OSError:
            pass
    status, _ = sync_once(arguments.state_dir, arguments.switcher, apply=arguments.sync)
    print(json.dumps(status, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
