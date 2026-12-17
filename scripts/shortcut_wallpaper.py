"""Render the desktop's shortcut reference with its active theme palette."""

from collections import defaultdict
from hashlib import sha256
import json
from math import ceil, floor
from pathlib import Path
import re
import subprocess
from tempfile import NamedTemporaryFile
from xml.etree import ElementTree

from PIL import Image, ImageDraw, ImageFont

import kanso_paths
from settings_shortcuts import SHORTCUT_HEADING
from shortcuts import load_shortcuts
from theme_engine import contrast
from wallpaper_library import state_value

FILENAME = "shortcut-reference.png"
BASE_SIZE = (1920, 1080)
EXTRA = "Extra"
PALETTE = {
    "bg": "#111b25", "surface": "#172632", "elevated": "#29404a",
    "fg": "#eaf1f3", "fg-muted": "#bed0d7", "primary": "#90dfc6",
}
SHORT_NAMES = {
    "Applications": "App launcher", "Desktop controls": "Settings", "Files": "File manager",
    "Toggle scratchpad terminal": "Scratchpad terminal", "Toggle floating": "Float window",
    "Toggle fullscreen": "Fullscreen", "Toggle airplane mode": "Airplane mode",
    "Select a region and copy": "Copy a region", "Capture the pointer's display": "Capture display",
    "Select a region and annotate": "Annotate a region", "Move to workspace": "Send window",
}
KEY_NAMES = {
    "Left": "Left arrow", "Right": "Right arrow", "Up": "Up arrow", "Down": "Down arrow",
    "Audio RaiseVolume": "Vol +",
    "Audio LowerVolume": "Vol −", "Audio Mute": "Mute", "Audio MicMute": "Mic mute",
    "Brightness Up": "Bright +", "Brightness Down": "Bright −", "Audio Next": "Next",
    "Audio Prev": "Prev", "Audio Pause": "Pause", "Audio Play": "Play",
}
ARROWS = ("Left", "Right", "Up", "Down")
WORKSPACES = tuple(str(n) for n in range(1, 11))


def reference_groups(entries):
    groups = {}
    for entry in entries:
        if entry.shortcut:
            groups.setdefault(entry.category or EXTRA, []).append(entry)
    # The window switcher comes from its own config and is the first discovered
    # entry. Place it in the Windows group without moving that group to the front.
    titles = dict.fromkeys(
        entry.category for entry in entries if entry.category and entry.binding_id != "hyprshell-switch"
    )
    ordered = list(dict.fromkeys((*titles, *groups)))
    return [
        (title, reference_rows(groups[title]))
        for title in (*[name for name in ordered if name != EXTRA], EXTRA) if title in groups
    ]


def reference_rows(entries):
    families = defaultdict(list)
    for entry in entries:
        if not entry.reference_label:
            families[entry.name].append(entry)
    condensed = {}
    for name, family in families.items():
        details = {entry.detail: entry for entry in family}
        if name in {"Move focus", "Move window", "Resize window"}:
            values, keys, range_label = ARROWS, ARROWS, "Arrow keys"
        elif name in {"Switch workspace", "Move to workspace"}:
            values, keys, range_label = WORKSPACES, tuple(str(n % 10) for n in range(1, 11)), "1–9, 0"
        else:
            continue
        if not all(value in details for value in values):
            continue
        matches = [details[value] for value in values]
        chords = [entry.shortcut.split(" + ") for entry in matches]
        if [chord[-1] for chord in chords] != list(keys) or any(chord[:-1] != chords[0][:-1] for chord in chords):
            continue  # Show individual chords when any shortcut breaks the pattern.
        condensed.update(dict.fromkeys(matches))
        condensed[matches[0]] = " + ".join((*chords[0][:-1], range_label))
    rows = []
    for entry in entries:
        chord = condensed.get(entry, entry.shortcut)
        if chord is None:
            continue
        label = SHORT_NAMES.get(entry.name, entry.name)
        if entry.name == "Screenshot":
            label = SHORT_NAMES.get(entry.detail, entry.detail)
        elif entry.name in {"Switch workspace", "Move to workspace"} and entry not in condensed:
            label = f"{entry.detail} workspace" if entry.detail in {"Next", "Previous"} else f"{label} {entry.detail}"
        elif entry.name in {"Move focus", "Move window", "Resize window"} and entry.detail in ARROWS and entry not in condensed:
            label = f"{label} {entry.detail.lower()}"
        # Laptop firmware can emit either event from the same physical key.
        if entry.name == "Toggle airplane mode" and chord in {"RFKill", "WLAN"}:
            chord = "Airplane key"
        if chord.endswith(" + Left drag") and label == "Move window":
            label = "Drag window"
        elif chord.endswith(" + Right drag") and label == "Resize window":
            label = "Drag to resize"
        rows.append((entry.reference_label or label, chord))
    grouped = defaultdict(list)
    for label, chord in rows:
        if chord not in grouped[label]:
            grouped[label].append(chord)
    return [(label, " / ".join(chords[start:start + 2]))
            for label, chords in grouped.items() for start in range(0, len(chords), 2)]


def reference_palette(state):
    try:
        colors = json.loads((state / "gtk-apps-theme.json").read_text())
    except (OSError, ValueError):
        colors = {}
    if not isinstance(colors, dict):
        return PALETTE.copy()
    return {
        role: color[:7] if isinstance(color, str) and re.fullmatch(r"#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?", color)
        else fallback
        for role, fallback in PALETTE.items() for color in (colors.get(role),)
    }


def logo_polygons(repo):
    root = kanso_paths.share_root(repo)
    logo = root / ("assets/brand" if kanso_paths.is_checkout(repo) else "brand") / "kanso-logo-symbolic.svg"
    try:
        elements = ElementTree.parse(logo).getroot()
    except (OSError, ElementTree.ParseError):
        return []
    return [[tuple(map(float, pair.split(","))) for pair in polygon.attrib["points"].split()]
            for polygon in elements.findall("{http://www.w3.org/2000/svg}polygon")]


def monitor_geometry(monitor):
    width, height = monitor["width"], monitor["height"]
    if monitor.get("transform", 0) % 2:
        width, height = height, width
    return width, height


def output_size(monitors):
    monitor = next((item for item in monitors if item.get("focused")), None) or next(iter(monitors), None)
    if monitor is None:
        return BASE_SIZE
    width, height = monitor_geometry(monitor)
    factor = min(1.0, 3840 / max(width, height))
    return round(width * factor), round(height * factor)


def safe_bounds(size, monitors):
    """Intersect the portions visible past the reserved edges of every cover crop."""
    width, height = size
    left, top, right, bottom = width * .07, height * .08, width * .93, height * .92
    for monitor in monitors:
        output_width, output_height = monitor_geometry(monitor)
        cover = max(output_width / width, output_height / height)
        crop_width, crop_height = output_width / cover, output_height / cover
        x, y = (width - crop_width) / 2, (height - crop_height) / 2
        scale = (monitor.get("scale") or 1) / cover
        reserved_left, reserved_top, reserved_right, reserved_bottom = monitor.get("reserved", (0, 0, 0, 0))
        left = max(left, x + max(crop_width * .07, (reserved_left + 24) * scale))
        top = max(top, y + max(crop_height * .08, (reserved_top + 24) * scale))
        right = min(right, x + crop_width - max(crop_width * .07, (reserved_right + 24) * scale))
        bottom = min(bottom, y + crop_height - max(crop_height * .08, (reserved_bottom + 24) * scale))
    return left, top, right, bottom


def connected_monitors():
    result = subprocess.run(["hyprctl", "monitors", "-j"], check=True, capture_output=True, timeout=3)
    return [monitor for monitor in json.loads(result.stdout)
            if not monitor.get("disabled") and monitor.get("width", 0) > 0 and monitor.get("height", 0) > 0]


def font_file(pattern):
    try:
        result = subprocess.run(["fc-match", "-f", "%{file}", pattern], check=True,
                                capture_output=True, text=True, timeout=2)
        return result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


PANEL_WIDTH = 410
ROW_HEIGHT = 28
GAP = 15
HEADER = 83


def panel_height(rows):
    return 40 + ROW_HEIGHT * len(rows)


def arrange(groups, width, height):
    # Break very large sections (such as an older keymap with only Extra) across cards.
    panels = [(title if start == 0 else f"{title} · continued", rows[start:start + 18])
              for title, rows in groups for start in range(0, len(rows), 18)]
    best = None
    for count in range(1, min(3, len(panels)) + 1):
        content_width = count * PANEL_WIDTH + (count - 1) * GAP
        bands = [panels[i:i + count] for i in range(0, len(panels), count)]
        band_heights = [max(panel_height(rows) for _, rows in band) for band in bands]
        content_height = HEADER + sum(band_heights) + (len(bands) - 1) * GAP
        unit = min(width / content_width, height / content_height)
        if best is None or unit > best[0]:
            best = (unit, content_width, content_height, list(zip(bands, band_heights)))
    return best


def render(entries, size, monitors=(), *, palette=PALETTE, logo=(), preview_titles=()):
    groups = ([(title, [None] * 7) for title in preview_titles]
              if preview_titles else reference_groups(entries))
    if not groups:
        raise ValueError("No desktop shortcuts were found.")
    left, top, right, bottom = safe_bounds(size, monitors)
    left, top, right, bottom = ceil(left), ceil(top), floor(right) - 1, floor(bottom) - 1
    unit, content_width, content_height, bands = arrange(groups, right - left, bottom - top)
    if unit <= 0:
        raise ValueError("The active displays do not share enough clear space for the shortcut reference.")

    regular, bold = (font_file(pattern) for pattern in ("sans-serif", "sans-serif:weight=bold"))
    fonts = {}

    def text_font(file, size):
        px = max(1, round(size * unit))
        if (file, px) not in fonts:
            try:
                fonts[file, px] = ImageFont.truetype(file, px)
            except OSError:
                fonts[file, px] = ImageFont.load_default(size=px)
        return fonts[file, px]

    bg, panel, key_bg = (palette[role] for role in ("bg", "surface", "elevated"))
    fg, muted, accent = (palette[role] for role in ("fg", "fg-muted", "primary"))
    best_ink = max(("#000000", "#ffffff"), key=lambda ink: contrast(ink, panel))
    if contrast(fg, panel) < 4.5:
        fg = best_ink
    if contrast(muted, panel) < 4.5:
        muted = fg
    head = accent if contrast(accent, panel) >= 4.5 else fg
    key_ink = fg if contrast(fg, key_bg) >= 4.5 else max(
        ("#000000", "#ffffff"), key=lambda ink: contrast(ink, key_bg)
    )
    title_ink = palette["fg"] if contrast(palette["fg"], bg) >= 4.5 else max(
        ("#000000", "#ffffff"), key=lambda ink: contrast(ink, bg)
    )

    image = Image.new("RGB", size, bg)
    draw = ImageDraw.Draw(image)
    x0 = (left + right - content_width * unit) / 2
    y0 = (top + bottom - content_height * unit) / 2
    draw.text((x0, y0 + 26 * unit), "Shortcut reference", font=text_font(bold, 41),
              fill=title_ink, anchor="lm")
    wordmark = "KANSO OS"
    wordmark_font = text_font(bold, 15)
    edge = x0 + content_width * unit
    draw.text((edge, y0 + 26 * unit), wordmark, font=wordmark_font,
              fill=title_ink, anchor="rm")
    logo_x = edge - draw.textlength(wordmark, font=wordmark_font) - 42 * unit
    for polygon in logo:
        draw.polygon([(logo_x + x * 2 * unit, y0 + (10 + y * 2) * unit) for x, y in polygon],
                     fill=accent if contrast(accent, bg) >= 3 else title_ink)

    y = y0 + HEADER * unit
    for band, band_height in bands:
        bottom = y + band_height * unit
        for column, (title, rows) in enumerate(band):
            x = x0 + column * (PANEL_WIDTH + GAP) * unit
            edge = x + PANEL_WIDTH * unit
            draw.rounded_rectangle((x, y, edge, bottom), radius=13 * unit, fill=panel)
            heading_font = text_font(bold, 18)
            heading_width = draw.textlength(title, font=heading_font)
            if heading_width > (PANEL_WIDTH - 30) * unit:
                heading_font = text_font(bold, 18 * (PANEL_WIDTH - 30) * unit / heading_width)
            draw.text((x + 15 * unit, y + 20 * unit), title, font=heading_font, fill=head, anchor="lm")
            for index, row in enumerate(rows):
                if row is None:
                    continue
                label, chord = row
                cy = y + (45 + index * ROW_HEIGHT) * unit
                label_font = text_font(regular, 15)
                label_limit = 176 * unit
                if draw.textlength(label, font=label_font) > label_limit:
                    while label and draw.textlength(label + "…", font=label_font) > label_limit:
                        label = label[:-1]
                    label = label.rstrip() + "…"
                draw.text((x + 15 * unit, cy), label, font=label_font, fill=muted, anchor="lm")
                chords = [alternative.split(" + ") for alternative in chord.split(" / ")]
                keys = [KEY_NAMES.get(key, key) for alternative in chords for key in alternative]
                boundaries = {sum(len(alternative) for alternative in chords[i:]) - 1
                              for i in range(1, len(chords))}
                key_font = text_font(bold, 12)
                pad, separator = 10 * unit, 17 * unit
                available = edge - x - label_limit - 42 * unit
                widths = [draw.textlength(key, font=key_font) for key in keys]
                measured = sum(widths) + len(keys) * pad + (len(keys) - 1) * separator
                scale = min(1.0, available / measured)
                if scale < 1:
                    pad *= scale
                    separator *= scale
                    key_font = text_font(bold, 12 * scale)
                    widths = [draw.textlength(key, font=key_font) for key in keys]
                key_edge = edge - 15 * unit
                for index, (key, width) in enumerate(zip(reversed(keys), reversed(widths))):
                    start = key_edge - width - pad
                    draw.rounded_rectangle((start, cy - 10 * unit, key_edge, cy + 10 * unit),
                                           radius=4.5 * unit, fill=key_bg)
                    draw.text(((start + key_edge) / 2, cy), key, font=key_font, fill=key_ink, anchor="mm")
                    if index < len(keys) - 1:
                        symbol = "/" if index in boundaries else "+"
                        draw.text((start - separator / 2, cy), symbol, font=text_font(bold, 12),
                                  fill=head, anchor="mm")
                    key_edge = start - separator
        y = bottom + GAP * unit
    return image


def write_reference(target, entries, size, monitors=(), **style):
    target.parent.mkdir(parents=True, exist_ok=True)
    image = render(entries, size, monitors, **style)
    with NamedTemporaryFile(dir=target.parent, suffix=".png", delete=False) as handle:
        temporary = Path(handle.name)
    try:
        image.save(temporary)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def reference_preview(repo, cache_dir, state):
    hypr = (kanso_paths.hypr_dir(repo=repo) if kanso_paths.is_checkout(repo)
            else Path("/etc/skel/.config/hypr"))
    try:
        lines = (hypr / "hyprland.lua").read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = ()
    titles = tuple(dict.fromkeys(
        heading[1] for line in lines if (heading := SHORTCUT_HEADING.fullmatch(line)) and heading[1]
    )) or (EXTRA,)
    palette = reference_palette(state)
    identity = sha256(repr((titles, palette, 3)).encode()).hexdigest()[:16]
    target = cache_dir / "shortcut-reference" / identity / FILENAME
    if not target.is_file():
        write_reference(target, (), (960, 540), palette=palette,
                        logo=logo_polygons(repo), preview_titles=titles)
    return target


def write_active_reference(repo, palette_state, target):
    try:
        monitors = connected_monitors()
    except (OSError, ValueError, subprocess.SubprocessError):
        monitors = []
    write_reference(target, load_shortcuts(repo, for_reference=True), output_size(monitors), monitors,
                    palette=reference_palette(palette_state), logo=logo_polygons(repo))


def apply_reference(switcher, *, refresh=False):
    option = "--refresh-reference" if refresh else "--shortcut-reference"
    return subprocess.run([str(switcher), option], capture_output=True, text=True, errors="replace", timeout=90)


def reference_is_active(state):
    return state_value(state, "wallpaper-source") == str(state / FILENAME)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("palette_state", type=Path)
    parser.add_argument("target", type=Path)
    args = parser.parse_args()
    write_active_reference(kanso_paths.lib_root(), args.palette_state, args.target)
