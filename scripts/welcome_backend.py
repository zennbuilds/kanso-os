#!/usr/bin/env python3
"""Non-GTK logic for kanso-welcome (org.kanso_os.Welcome).

Kept display-free so every rule — the step state machine, the
onboarding-pending marker lifecycle, theme/shortcut discovery, the guarded
display-scale preview, and absent-hardware degradation — is unit-testable
without GTK. The GTK shell in ``kanso_welcome.py`` only renders and forwards
user intent to the helpers here and to the shared ``Backend`` adapters.

Marker rule (exact): finishing, skipping, or closing the window clears
``~/.local/state/kanso/onboarding-pending`` so the user is never nagged on
every login. ``--preview`` preserves the marker. Manually launching
``kanso-welcome`` always opens regardless of marker state.
"""
from __future__ import annotations

import json
import re
import threading
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
try:
    import kanso_paths as _kanso_paths

    REPO_ROOT = _kanso_paths.share_root()
except Exception:
    REPO_ROOT = SCRIPTS_DIR.parent

STEP_COUNT = 5
STEP_TITLES = ("Welcome", "Essentials", "Appearance", "Keys", "Finish")
MARKER_NAME = "onboarding-pending"
SCALE_CHOICES = (1.0, 1.25, 1.5, 1.75, 2.0)
DISPLAY_GUARD_SECONDS = 20

_THEME_PREFERENCE = ("y2k_air", "dot_mono", "dot_spectrum", "cloud_ink", "sea_glass", "catppuccin_mocha")
_POPULAR_LAYOUTS = ("us", "gb", "de", "fr", "es", "it", "pt", "nl", "pl", "uk", "se", "no", "dk", "fi", "ch", "at", "be", "ca")
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def default_marker_path(state_dir: Path | None = None) -> Path:
    return (state_dir or (Path.home() / ".local" / "state" / "kanso")) / MARKER_NAME


def marker_exists(marker_path: Path | None = None) -> bool:
    return (marker_path or default_marker_path()).is_file()


def create_pending_marker(marker_path: Path | None = None) -> Path:
    """Atomically (re)create the pending marker."""
    import os

    path = marker_path or default_marker_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text("pending\n", encoding="utf-8")
    tmp.replace(path)
    return path


def clear_pending_marker(marker_path: Path | None = None) -> bool:
    """Remove the marker, safely ignoring a missing file. Returns True if removed."""
    path = marker_path or default_marker_path()
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False


def complete_onboarding(marker_path: Path | None = None, *, preview: bool = False) -> bool:
    """Finish/skip/close rule: clear the marker unless ``--preview`` is active."""
    if preview:
        return False
    return clear_pending_marker(marker_path)


def full_version(repo: Path = REPO_ROOT) -> str:
    try:
        from project_metadata import version

        return version(repo)
    except Exception:
        try:
            return (repo / "VERSION").read_text().strip()
        except OSError:
            return "0.1.0"


def display_version(repo: Path = REPO_ROOT) -> str:
    """Human pill derived from VERSION, e.g. ``0.1.0-beta.1`` -> ``0.1 Public Beta``.

    Each pre-release stage gets its own accurate label: development and
    alpha builds must never present themselves as a public beta.
    """
    raw = full_version(repo)
    match = re.match(r"(\d+)\.(\d+)\.\d+(?:-(dev|alpha|beta|rc)\.\d+)?", raw)
    if not match:
        return raw
    base = f"{match.group(1)}.{match.group(2)}"
    stage_labels = {
        "dev": "Development",
        "alpha": "Alpha",
        "beta": "Public Beta",
        "rc": "Release Candidate",
    }
    stage = stage_labels.get(match.group(3) or "")
    return f"{base} {stage}" if stage else base


@dataclass
class OnboardingState:
    """Step state machine. Stepper clicks may only revisit visited steps."""

    step: int = 1
    visited: set[int] = field(default_factory=lambda: {1})
    tried_keys: set[str] = field(default_factory=set)
    choices: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.step = min(max(1, int(self.step)), STEP_COUNT)
        self.visited = {s for s in self.visited if 1 <= s <= STEP_COUNT} | {self.step}

    @property
    def is_first(self) -> bool:
        return self.step == 1

    @property
    def is_last(self) -> bool:
        return self.step == STEP_COUNT

    def go_next(self) -> bool:
        if self.is_last:
            return False
        self.step += 1
        self.visited.add(self.step)
        return True

    def go_back(self) -> bool:
        if self.is_first:
            return False
        self.step -= 1
        self.visited.add(self.step)
        return True

    def go_to(self, step: int) -> bool:
        """Clickable stepper: only steps already visited may be revisited."""
        if step not in self.visited or not (1 <= step <= STEP_COUNT):
            return False
        self.step = step
        return True

    def set_choice(self, key: str, value: str) -> None:
        self.choices[key] = value

    def mark_tried(self, shortcut_id: str) -> bool:
        before = shortcut_id in self.tried_keys
        self.tried_keys.add(shortcut_id)
        return not before

    def summary(self) -> list[tuple[str, str]]:
        order = (("layout", "Keyboard"), ("scale", "Display scale"), ("theme", "Theme"), ("bar", "Bar position"))
        return [(label, self.choices[key]) for key, label in order if self.choices.get(key)]


def _palette_from_toml(path: Path) -> dict[str, str] | None:
    try:
        with path.open("rb") as handle:
            palette = tomllib.load(handle)["styling"]["palette"]
    except (OSError, KeyError, TypeError, tomllib.TOMLDecodeError):
        return None
    keys = ("bg", "surface", "elevated", "fg", "fg-muted", "primary", "red", "yellow", "green", "blue")
    result = {}
    for key in keys:
        value = palette.get(key) if isinstance(palette, dict) else None
        if not (isinstance(value, str) and _HEX.fullmatch(value[:7])):
            return None
        result[key] = value[:7]
    return result


@dataclass(frozen=True)
class ThemeCard:
    theme_id: str
    name: str
    colors: tuple[str, ...]  # bg, surface, elevated, fg, primary (swatch strip)
    palette: dict[str, str]
    wallpaper: Path | None


def theme_gallery(state_dir: Path | None = None, repo: Path = REPO_ROOT, mode: str = "dark") -> list[ThemeCard]:
    """Curated flagship themes loaded live through ``theme_engine.catalog``."""
    try:
        from theme_engine import catalog as engine_catalog, normalize_theme_id, theme_wallpaper

        entries = engine_catalog(state_dir or (Path.home() / ".local" / "state" / "kanso"), repo)
    except Exception:
        return []
    seen: set[str] = set()
    ordered_ids: list[str] = []
    for theme_id in _THEME_PREFERENCE:
        normalized = normalize_theme_id(theme_id)
        if normalized in entries and normalized not in seen:
            seen.add(normalized)
            ordered_ids.append(normalized)
    if len(ordered_ids) < 3:  # fall back to whatever the catalog actually offers
        for theme_id in entries:
            if theme_id not in seen:
                seen.add(theme_id)
                ordered_ids.append(theme_id)
    cards: list[ThemeCard] = []
    for theme_id in ordered_ids[:6]:
        info = entries[theme_id]
        theme_dir: Path = info["path"]
        names = ("palette-light.toml", "palette.toml") if mode == "light" else ("palette.toml", "palette-light.toml")
        palette = None
        for name in names:
            palette = _palette_from_toml(theme_dir / name)
            if palette is not None:
                break
        if palette is None:
            continue
        cards.append(ThemeCard(
            theme_id=theme_id,
            name=info.get("name") or theme_id.replace("_", " ").title(),
            colors=(palette["bg"], palette["surface"], palette["elevated"], palette["fg"], palette["primary"]),
            palette=palette,
            wallpaper=theme_wallpaper(theme_dir, mode),
        ))
    return cards


def popular_layouts(current: str | None = None, layouts: list[tuple[str, str]] | None = None) -> list[tuple[str, str]]:
    if layouts is None:
        try:
            from settings_backend import xkb_layouts

            layouts = xkb_layouts()
        except Exception:
            layouts = []
    by_code = dict(layouts)
    picked: list[tuple[str, str]] = []
    seen: set[str] = set()
    for code in ([current] if current else []) + list(_POPULAR_LAYOUTS):
        if code and code in by_code and code not in seen:
            seen.add(code)
            picked.append((code, by_code[code]))
    return picked


def apply_keyboard_layout(backend, code: str) -> str:
    """Apply via Preferences; roll back to the previous layout on failure."""
    prefs = backend.preferences
    try:
        previous = prefs.read().get("hyprland", {}).get("input:kb_layout", "") or ""
    except Exception:
        previous = ""
    try:
        prefs.input_change("input:kb_layout", code)
    except Exception:
        if previous and previous != code:
            try:
                prefs.input_change("input:kb_layout", previous)
            except Exception:
                pass
        raise
    return previous


def format_scale(value: float) -> str:
    return f"{float(value):g}"


def scale_percent_label(value: float) -> str:
    return f"{float(value) * 100:g}%"


def scale_options(monitor: dict | None) -> list[float]:
    """Sensible scale choices for a monitor, always including its live scale."""
    options = list(SCALE_CHOICES)
    if monitor:
        width = int(monitor.get("width") or 0)
        if width and width < 1280:
            options = [s for s in options if s <= 1.5]
        elif width and width < 1600:
            options = [s for s in options if s <= 1.75]
        current = monitor.get("scale")
        if current:
            try:
                current_f = float(current)
            except (TypeError, ValueError):
                current_f = None
            if current_f and all(abs(current_f - s) > 0.005 for s in options):
                options = sorted([*options, round(current_f, 2)])
    return options


def primary_monitor(monitors: list[dict]) -> dict | None:
    for monitor in monitors:
        if not monitor.get("disabled"):
            return monitor
    return monitors[0] if monitors else None


def _write_guard_state(marker_path: Path, originals: list[str], *, confirmed: bool) -> Path:
    import os

    marker_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = marker_path.with_name(f".{marker_path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"original": originals, "confirmed": confirmed}), encoding="utf-8")
    tmp.replace(marker_path)
    return marker_path


def write_guard_marker(marker_path: Path, originals: list[str]) -> Path:
    return _write_guard_state(marker_path, originals, confirmed=False)


def prepare_display_preview(backend, monitor: dict, scale: float, marker_path: Path) -> dict:
    """Compute rules + arm the settings_display_guard revert timer."""
    fmt = format_scale(scale)
    resolution = f"{monitor.get('width', '')}x{monitor.get('height', '')}"
    rate = float(monitor.get("refreshRate") or 0)
    mode = "preferred"
    for candidate in monitor.get("availableModes", []):
        match = re.fullmatch(rf"{resolution}@(\d+(?:\.\d+)?)Hz", candidate)
        if match and abs(float(match[1]) - rate) < 0.02:
            mode = candidate
            break
    rule = backend.display_rule(monitor, mode, fmt, f"{monitor.get('x', 0)}x{monitor.get('y', 0)}", int(monitor.get("transform") or 0))
    current_fmt = format_scale(float(monitor.get("scale") or 1))
    original = (
        f"{monitor['name']},{monitor.get('width', '')}x{monitor.get('height', '')}@{monitor.get('refreshRate', '')},"
        f"{monitor.get('x', 0)}x{monitor.get('y', 0)},{current_fmt},transform,{int(monitor.get('transform') or 0)}"
    )
    write_guard_marker(marker_path, [original])
    return {"rules": {monitor["name"]: rule}, "originals": [original], "marker": marker_path, "scale": float(scale)}


def confirm_display_preview(backend, preview: dict) -> None:
    backend.display_save_many(preview["rules"])
    _write_guard_state(preview["marker"], preview["originals"], confirmed=True)


def revert_display_preview(backend, preview: dict) -> None:
    backend.display_apply_many(preview["originals"])
    marker: Path = preview["marker"]
    if marker.is_file():
        _write_guard_state(marker, preview["originals"], confirmed=True)


def network_online(network: dict | None) -> bool:
    if not network:
        return False
    return any(d.get("state") == "connected" for d in network.get("devices", []))


def wifi_card_visible(network: dict | None) -> bool:
    """Compact Wi-Fi card only when offline *and* a Wi-Fi device exists."""
    if not network or network_online(network):
        return False
    if network.get("wireless"):
        return True
    return any(d.get("type") == "wifi" for d in network.get("devices", []))


@dataclass(frozen=True)
class EssentialShortcut:
    shortcut_id: str
    title: str
    detail: str
    chord: str
    modifiers: tuple[str, ...]
    key: str
    tap_super: bool = False


def chord_parts(chord: str) -> tuple[tuple[str, ...], str, bool]:
    """Split a pretty chord into (modifiers, final key, is-tap-super)."""
    if chord.strip() == "Super (tap)":
        return ((), "Super_L", True)
    parts = [p.strip() for p in chord.split("+") if p.strip()]
    if not parts:
        return ((), "", False)
    return (tuple(parts[:-1]), parts[-1], False)


_ESSENTIAL_MATCHES = (
    ("launcher", "Applications", "App launcher", "Open everything"),
    ("settings", "Desktop controls", "Settings", "Open Settings"),
    ("terminal", "Terminal", "Terminal", "Open a terminal"),
    ("switcher", "Switch windows", "Window switcher", None),  # keep live detail
    ("shortcuts", "Command palette", "Command palette", "Find and run a desktop command"),
)


def essential_shortcuts(repo: Path = REPO_ROOT, entries=None) -> list[EssentialShortcut]:
    """The everyday chords, read live from ``shortcuts.load_shortcuts``."""
    if entries is None:
        try:
            from shortcuts import load_shortcuts

            entries = load_shortcuts(repo)
        except Exception:
            return []
    by_name: dict[str, object] = {}
    for entry in entries:
        by_name.setdefault(getattr(entry, "name", ""), entry)
    result: list[EssentialShortcut] = []
    for shortcut_id, source_name, title, detail in _ESSENTIAL_MATCHES:
        entry = by_name.get(source_name)
        if entry is None:
            continue  # binding removed/customised away — degrade silently
        chord = getattr(entry, "shortcut", "") or ""
        if not chord:
            continue
        modifiers, key, tap = chord_parts(chord)
        result.append(EssentialShortcut(
            shortcut_id=shortcut_id,
            title=title,
            detail=detail or getattr(entry, "detail", "") or "",
            chord=chord,
            modifiers=modifiers,
            key=key,
            tap_super=tap,
        ))
    return result


def bar_position_options() -> list[tuple[str, str]]:
    try:
        from shell_preferences import POSITIONS

        return [(key, POSITIONS[key]) for key in ("top", "bottom", "left", "right") if key in POSITIONS]
    except Exception:
        return [("top", "Top"), ("bottom", "Bottom"), ("left", "Left"), ("right", "Right")]


def effective_bar_position(shell: dict, connector: str | None) -> str:
    edge = shell.get("display_positions", {}).get(connector, shell.get("position", "top"))
    return edge if edge in dict(bar_position_options()) else "top"


def apply_bar_position(backend, connector: str | None, edge: str) -> None:
    from shell_preferences import valid_connector

    if connector and valid_connector(connector):
        backend.shell_change(display_position=(connector, edge))
    else:
        backend.shell_change(position=edge)


def speech_card(status: dict | None) -> dict:
    status = status or {}
    ready = bool(status.get("ready"))
    selected = next((m for m in status.get("models", []) if m.get("selected")), None)
    if ready:
        text = "Ready — hold your dictation key to speak"
    elif selected and selected.get("installed"):
        text = "Model installed"
    elif status.get("runtime_installed"):
        text = "Download a model in Settings to start dictating"
    else:
        text = "Set up speech once, then dictate anywhere"
    return {"id": "speech", "title": "Voice Dictation", "detail": text,
            "state": "ready" if ready else "setup", "page": "speech"}


def companion_card(status: dict | None) -> dict:
    status = status or {}
    settings = status.get("settings") or {}
    openclaw = status.get("openclaw") or {}
    enabled = bool(settings.get("enabled") or status.get("core_enabled"))
    installed = bool(openclaw.get("installed"))
    if enabled and installed:
        text = "On — your personal companion is ready"
        state = "ready"
    elif installed:
        text = "Installed — turn it on when you're ready"
        state = "off"
    elif enabled:
        text = "Enabled in Settings"
        state = "ready"
    else:
        text = "Set up later in Settings"
        state = "setup"
    return {"id": "companion", "title": "Personal Companion", "detail": text,
            "state": state, "page": "companion", "installed": installed, "enabled": enabled}


class ThemeSwitchCoordinator:
    """Latest-selection-wins serialization for rapid theme clicks (thread-safe)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seq = 0

    def submit(self) -> int:
        with self._lock:
            self._seq += 1
            return self._seq

    def is_latest(self, seq: int) -> bool:
        with self._lock:
            return seq == self._seq

    @property
    def latest(self) -> int:
        with self._lock:
            return self._seq
