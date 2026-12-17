#!/usr/bin/env python3
"""Classify wallpapers into cached, human-friendly color families."""

from __future__ import annotations

import argparse
import colorsys
import io
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NoReturn


CACHE_VERSION = 2
FAMILIES = {
    "black": ("Black", "#111111"),
    "gray": ("Gray", "#777777"),
    "white": ("White", "#f4f1e8"),
    "red": ("Red", "#d84a4a"),
    "orange": ("Orange", "#e88937"),
    "yellow": ("Yellow", "#e3c64b"),
    "gold": ("Gold", "#d6b565"),
    "brown": ("Brown", "#8a5a32"),
    "green": ("Green", "#4f9c69"),
    "cyan": ("Cyan", "#45a7ad"),
    "blue": ("Blue", "#4d78c4"),
    "purple": ("Purple", "#8a5bc2"),
    "pink": ("Pink", "#d873a7"),
}
CHROMATIC = set(FAMILIES) - {"black", "gray", "white"}
HISTOGRAM_COLOR = re.compile(r"#([0-9a-fA-F]{6})(?:[0-9a-fA-F]{2})?\b")
HISTOGRAM_COUNT = re.compile(r"^\s*(\d+):")


def fail(message: str) -> "NoReturn":
    raise SystemExit(f"wallpaper_colors.py: {message}")


def color_family(red: int, green: int, blue: int) -> str:
    hue, saturation, value = colorsys.rgb_to_hsv(red / 255, green / 255, blue / 255)
    hue *= 360

    if value < 0.16:
        return "black"
    if saturation < 0.12:
        if value > 0.86:
            return "white"
        return "gray"
    if 18 <= hue < 50 and value < 0.62:
        return "brown"
    if 36 <= hue < 58 and 0.28 <= saturation <= 0.88:
        return "gold"
    if hue < 15 or hue >= 345:
        return "red"
    if hue < 42:
        return "orange"
    if hue < 72:
        return "yellow"
    if hue < 165:
        return "green"
    if hue < 200:
        return "cyan"
    if hue < 255:
        return "blue"
    if hue < 300:
        return "purple"
    if hue < 345:
        return "pink"
    return "red"


def analyze(path: str) -> list[str]:
    source = path
    payload = None
    if Path(path).suffix.lower() in {".gif", ".webp", ".mp4", ".webm", ".mkv", ".mov"}:
        from PIL import Image
        from wallpaper_media import poster_frame

        try:
            frame = poster_frame(path, (96, 96))
        except (OSError, ValueError, Image.DecompressionBombError):
            return []
        if frame is None:
            return []
        with io.BytesIO() as data:
            frame.save(data, format="PNG")
            payload = data.getvalue()
        source = "png:-"
    command = [
        "magick",
        source,
        "-auto-orient",
        "-resize",
        "96x96!",
        "-alpha",
        "off",
        "-colorspace",
        "sRGB",
        "-colors",
        "64",
        "-depth",
        "8",
        "-format",
        "%c",
        "histogram:info:-",
    ]
    try:
        result = subprocess.run(command, input=payload, check=False, capture_output=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode != 0:
        return []

    scores: Counter[str] = Counter()
    for line in result.stdout.decode("utf-8", errors="replace").splitlines():
        count_match = HISTOGRAM_COUNT.search(line)
        color_match = HISTOGRAM_COLOR.search(line)
        if not count_match or not color_match:
            continue
        value = color_match.group(1)
        red, green, blue = (int(value[index : index + 2], 16) for index in (0, 2, 4))
        scores[color_family(red, green, blue)] += int(count_match.group(1))

    total = sum(scores.values())
    if not total:
        return []

    selected = {
        family
        for family in ("black", "gray", "white")
        if scores[family] / total >= 0.13
    }
    chromatic_total = sum(scores[family] for family in CHROMATIC)
    if chromatic_total:
        candidates = sorted(CHROMATIC, key=lambda family: scores[family], reverse=True)
        for family in candidates[:3]:
            total_share = scores[family] / total
            chromatic_share = scores[family] / chromatic_total
            # A small saturated accent can define an otherwise neutral image
            # (for example, a gold sun on an almost-black field). Keep those
            # intentional accents searchable without letting compression noise
            # create unlimited memberships.
            if total_share >= 0.06 or (total_share >= 0.0003 and chromatic_share >= 0.04):
                selected.add(family)

    selected.add(max(scores, key=scores.get))
    return [family for family in FAMILIES if family in selected]


def read_paths() -> list[str]:
    return [item.decode("utf-8") for item in sys.stdin.buffer.read().split(b"\0") if item]


def load_cache(path: Path) -> dict:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"version": CACHE_VERSION, "entries": {}}
    if document.get("version") != CACHE_VERSION or not isinstance(document.get("entries"), dict):
        return {"version": CACHE_VERSION, "entries": {}}
    return document


def write_cache(path: Path, document: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(document, handle, separators=(",", ":"))
            handle.write("\n")
        os.replace(temporary_name, path)
    finally:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass


def scan(cache_path: Path) -> None:
    paths = read_paths()
    cache = load_cache(cache_path)
    entries = cache["entries"]
    result: dict[str, list[str]] = {}
    stale: list[tuple[str, int, int]] = []

    for path in paths:
        try:
            stat = Path(path).stat()
        except OSError:
            continue
        cached = entries.get(path)
        if (
            isinstance(cached, dict)
            and cached.get("size") == stat.st_size
            and cached.get("mtime_ns") == stat.st_mtime_ns
            and isinstance(cached.get("colors"), list)
        ):
            result[path] = cached["colors"]
        else:
            stale.append((path, stat.st_size, stat.st_mtime_ns))

    with ThreadPoolExecutor(max_workers=min(4, max(1, len(stale)))) as executor:
        classified = executor.map(lambda item: analyze(item[0]), stale)
        for (path, size, mtime_ns), colors in zip(stale, classified, strict=True):
            result[path] = colors
            entries[path] = {"size": size, "mtime_ns": mtime_ns, "colors": colors}

    live_paths = set(paths)
    cache["entries"] = {path: value for path, value in entries.items() if path in live_paths}
    write_cache(cache_path, cache)
    json.dump(result, sys.stdout, ensure_ascii=False)
    print()


def read_classification(path: Path) -> dict[str, list[str]]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        fail(f"cannot read classification: {error}")
    if not isinstance(document, dict):
        fail("classification must be a JSON object")
    return document


def choices(path: Path) -> None:
    classification = read_classification(path)
    counts = Counter(family for colors in classification.values() for family in colors)
    print(f"all\tAll\t#888888\t{len(classification)}")
    for slug, (label, fill) in FAMILIES.items():
        if counts[slug]:
            print(f"{slug}\t{label}\t{fill}\t{counts[slug]}")


def filter_paths(path: Path, selected: str) -> None:
    classification = read_classification(path)
    if selected != "all" and selected not in FAMILIES:
        fail(f"unknown color family: {selected}")
    for image, colors in classification.items():
        if selected == "all" or selected in colors:
            sys.stdout.buffer.write(image.encode("utf-8") + b"\0")


def relative_luminance(color: str) -> float:
    channels = [int(color[index : index + 2], 16) / 255 for index in (1, 3, 5)]
    linear = [channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4 for channel in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def write_swatches(output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    all_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="48" height="48" viewBox="0 0 48 48">
<defs><linearGradient id="all" x1="0" y1="1" x2="1" y2="0"><stop offset="0" stop-color="#4d78c4"/><stop offset=".33" stop-color="#8a5bc2"/><stop offset=".66" stop-color="#d84a4a"/><stop offset="1" stop-color="#e3c64b"/></linearGradient></defs>
<circle cx="24" cy="24" r="15" fill="url(#all)" stroke="#f4f1e8" stroke-width="4"/>
</svg>\n"""
    (output_dir / "all.svg").write_text(all_svg, encoding="utf-8")
    for slug, (_, fill) in FAMILIES.items():
        outline = "#f4f1e8" if relative_luminance(fill) < 0.35 else "#15120d"
        svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="48" height="48" viewBox="0 0 48 48">
<circle cx="24" cy="24" r="15" fill="{fill}" stroke="{outline}" stroke-width="4"/>
</svg>\n"""
        (output_dir / f"{slug}.svg").write_text(svg, encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    scan_parser = subparsers.add_parser("scan")
    scan_parser.add_argument("cache", type=Path)
    choices_parser = subparsers.add_parser("choices")
    choices_parser.add_argument("classification", type=Path)
    filter_parser = subparsers.add_parser("filter")
    filter_parser.add_argument("color")
    filter_parser.add_argument("classification", type=Path)
    swatches_parser = subparsers.add_parser("swatches")
    swatches_parser.add_argument("output_dir", type=Path)
    arguments = parser.parse_args()

    if arguments.command == "scan":
        scan(arguments.cache)
    elif arguments.command == "choices":
        choices(arguments.classification)
    elif arguments.command == "filter":
        filter_paths(arguments.classification, arguments.color)
    else:
        write_swatches(arguments.output_dir)


if __name__ == "__main__":
    main()
