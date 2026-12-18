#!/usr/bin/env python3
"""Discover keyboard shortcuts from the tracked desktop configuration."""
from __future__ import annotations

import re
import json
import shlex
import tomllib
from difflib import get_close_matches
from dataclasses import dataclass
from pathlib import Path

import kanso_paths


@dataclass(frozen=True)
class DesktopEntry:
    name: str
    detail: str
    icon: str = "preferences-system-symbolic"
    shortcut: str = ""
    command: tuple[str, ...] = ()
    aliases: str = ""
    binding_id: str = ""
    category: str = ""
    reference_label: str = ""

    @property
    def searchable(self) -> str:
        parts = [
            self.name,
            palette_label(self),
            self.detail,
            self.aliases,
            self.reference_label,
            self.category,
            self.shortcut,
            " ".join(keycap_parts(self.shortcut)),
            "+".join(keycap_parts(self.shortcut)),
        ]
        return " ".join(part for part in parts if part).casefold()


_PALETTE_LABELS = {
    "Desktop controls": "Open Settings",
    "Terminal": "Open terminal",
    "Files": "Open file manager",
    "Browser": "Open browser",
    "Applications": "Open app launcher",
    "Command palette": "Open command palette",
    "Keyboard shortcuts": "Show keyboard shortcuts",
    "Themes": "Open theme picker",
    "Wallpapers": "Pick a wallpaper",
    "Clipboard history": "Open clipboard history",
    "Agent hub": "Open agent hub",
    "Power menu": "Open power menu",
    "Personal companion": "Open personal companion",
    "Dictate (hold)": "Dictate",
    "Dictate (toggle)": "Dictate",
}

_COMMAND_ALIASES = {
    "Terminal": "console shell prompt kitty",
    "Files": "file manager dolphin explorer folders nautilus",
    "Browser": "web browser firefox zen zen-browser internet",
    "Desktop controls": "settings preferences configuration kanso settings",
    "Applications": "app launcher apps applications grid menu launch",
    "Command palette": "command palette commands search actions find run",
    "Keyboard shortcuts": "keyboard shortcuts reference keymap keys bindings",
    "Themes": "theme picker themes appearance switcher styles",
    "Wallpapers": "wallpaper pick choose select background picture image",
    "Clipboard history": "clipboard history copy paste cliphist",
    "Agent hub": "agent hub shell ai agents",
    "Power menu": "power menu shutdown reboot logout suspend session power",
    "Lock screen": "lock screen secure session hyprlock lockscreen",
    "Close window": "close window kill quit exit window",
    "Toggle floating": "floating float window toggle floating",
    "Toggle fullscreen": "fullscreen full screen window",
    "Toggle scratchpad terminal": "scratchpad floating terminal quick terminal",
    "Move focus": "focus direction arrow keyboard focus",
    "Move window": "move window direction drag window",
    "Resize window": "resize window size direction drag resize",
    "Switch workspace": "switch workspace desktop page next previous workspace",
    "Move to workspace": "move window workspace send window workspace move",
    "Switch windows": "switch windows window switcher task switcher alt tab",
    "Screenshot": "screenshot screen grab capture snip shot",
    "Select a region and copy": "screenshot screen grab capture snip region select copy shot",
    "Capture the pointer's display": "screenshot screen grab capture display monitor whole screen shot",
    "Select a region and annotate": "screenshot screen grab capture region annotate draw markup snip shot",
    "Dictate (hold)": "dictate speech voice talk transcription speak microphone stt dictation",
    "Dictate (toggle)": "dictate speech voice talk transcription speak microphone stt dictation",
    "Personal companion": "companion assistant personal companion mochi",
    "Speak to companion": "speak talk voice companion microphone companion",
    "Volume up": "volume up sound audio speaker louder increase volume",
    "Volume down": "volume down sound audio speaker quieter decrease volume",
    "Mute audio": "mute audio sound speaker mute output",
    "Mute microphone": "mute microphone mic mute microphone audio input",
    "Brightness up": "brightness up screen dim brighter display brightness",
    "Brightness down": "brightness down screen dim darker display brightness",
    "Toggle displays": "toggle displays monitor monitors external display",
    "Next track": "next track media music player next song",
    "Previous track": "previous track media music player previous song",
    "Play / pause": "play pause media music player toggle playback",
    "Toggle airplane mode": "airplane mode wireless radios wifi bluetooth airplane",
    "Toggle VM keyboard passthrough": "passthrough vm keyboard submap virtual machine passthrough",
}

_TOKEN_ALIASES = {"control": "ctrl", "return": "enter", "escape": "esc", "super_l": "super"}


def palette_label(entry: DesktopEntry) -> str:
    """Outcome-first label for the command palette, preserving user names."""
    if entry.reference_label.strip():
        return entry.reference_label.strip()
    if entry.name == "Screenshot":
        return {
            "Capture the pointer's display": "Take a screenshot of this display",
            "Select a region and annotate": "Take a screenshot of a region to annotate",
        }.get(entry.detail, "Take a screenshot of a region")
    if entry.name in {"Move focus", "Move window", "Resize window"}:
        if entry.detail in {"Left", "Right", "Up", "Down"}:
            return f"{entry.name} {entry.detail.lower()}"
        if entry.shortcut.casefold().endswith("drag"):
            return f"{entry.name} by dragging"
    if entry.name == "Switch workspace":
        if entry.detail in {"Next", "Previous"}:
            return f"Switch to {entry.detail.lower()} workspace"
        if entry.detail.isdigit():
            return f"Switch to workspace {entry.detail}"
    if entry.name == "Move to workspace" and entry.detail.isdigit():
        return f"Move window to workspace {entry.detail}"
    return _PALETTE_LABELS.get(entry.name, entry.name)


def palette_hint(entry: DesktopEntry) -> str:
    """Short secondary hint, only when it adds information beyond the label."""
    if entry.reference_label.strip():
        return ""
    if entry.name == "Switch windows":
        return entry.detail.split(";")[0].strip() or "Hold to switch"
    if entry.name == "Dictate (hold)":
        return "Hold to speak"
    if entry.name == "Dictate (toggle)":
        return "Toggle"
    if entry.name == "Toggle VM keyboard passthrough":
        return "Press again to exit"
    return ""


def keycap_parts(shortcut: str) -> tuple[str, ...]:
    """Individual keycap labels for a pretty chord such as ``Super + Enter``."""
    return tuple(part.strip() for part in shortcut.split(" + ") if part.strip())


def _command_aliases(name: str, detail: str) -> str:
    if name == "Screenshot":
        return _COMMAND_ALIASES.get(detail, _COMMAND_ALIASES.get(name, ""))
    return _COMMAND_ALIASES.get(name, "")


def _search_tokens(text: str) -> list[str]:
    return [_TOKEN_ALIASES.get(token, token) for token in re.findall(r"\w+", text.casefold())]


def _word_matches(word: str, entry: DesktopEntry, tokens: list[str]) -> bool:
    if len(word) <= 2:
        return word in tokens
    if word in entry.searchable:
        return True
    return bool(get_close_matches(word, tokens, n=1, cutoff=0.76))


def command_matches(entry: DesktopEntry, query: str) -> bool:
    raw = query.casefold().strip()
    if not raw:
        return True
    words = _search_tokens(raw)
    if not words:
        return raw in entry.shortcut.casefold()
    if "+" in raw:
        return tuple(_search_tokens(entry.shortcut)) == tuple(words)
    tokens = _search_tokens(entry.searchable)
    return all(_word_matches(word, entry, tokens) for word in words)


def command_rank(entry: DesktopEntry, query: str) -> int:
    """Lower is better: exact chord/label/name first, then partial matches."""
    raw = query.casefold().strip()
    if not raw:
        return 5
    words = tuple(_search_tokens(raw))
    if words and tuple(_search_tokens(entry.shortcut)) == words:
        return 0
    label = palette_label(entry).casefold()
    name = entry.name.casefold()
    if label == raw:
        return 1
    if name == raw:
        return 2
    if label.startswith(raw):
        return 3
    if name.startswith(raw):
        return 4
    if raw in label:
        return 5
    if raw in name:
        return 6
    label_tokens = _search_tokens(label)
    if words and all(word in label_tokens for word in words):
        return 7
    if raw in entry.aliases.casefold():
        return 8
    if raw in entry.searchable:
        return 9
    return 10


def rank_commands(entries: list[DesktopEntry], query: str) -> list[DesktopEntry]:
    """Matching entries ranked by exactness, preserving load order on ties."""
    ranked = [
        (index, entry)
        for index, entry in enumerate(entries)
        if command_matches(entry, query)
    ]
    ranked.sort(key=lambda item: (command_rank(item[1], query), item[0]))
    return [entry for _, entry in ranked]


def command_unavailable_message(entry: DesktopEntry) -> str:
    """Explain a display-only entry instead of executing anything for it."""
    if entry.name == "Command palette":
        return "You are already using the command palette"
    if entry.name == "Dictate (hold)":
        return f"Hold {entry.shortcut} on the desktop to dictate"
    if entry.name == "Switch windows":
        return f"Hold {entry.shortcut} on the desktop, then release to select a window"
    if entry.shortcut.casefold().endswith("drag"):
        return f"Drag on a window with {entry.shortcut}"
    return f"Use {entry.shortcut} on the desktop"


def pretty_keys(modifiers: str, key: str) -> str:
    names = {"SUPER": "Super", "SHIFT": "Shift", "ALT": "Alt", "CTRL": "Ctrl", "CONTROL": "Ctrl", "MOD5": "AltGr"}
    keys = {"SPACE": "Space", "LEFT": "Left", "RIGHT": "Right", "UP": "Up", "DOWN": "Down", "ESCAPE": "Esc", "COMMA": ",", "RETURN": "Enter", "PRINT": "Print", "SUPER_L": "Super (tap)", "XF86WAKEUP": "Fn", "XF86FN": "Fn", "MOUSE:272": "Left drag", "MOUSE:273": "Right drag", "MOUSE_DOWN": "Scroll down", "MOUSE_UP": "Scroll up"}
    parts = [names.get(part, part.title()) for part in modifiers.split()]
    value = keys.get(key.upper(), key.upper() if len(key) == 1 else key.replace("XF86", "").replace("MonBrightness", "Brightness ").replace("Audio", "Audio "))
    if key.upper() == "SUPER_L":
        return value
    return " + ".join([*parts, value])


def load_shortcuts(repo: Path, *, for_reference=False) -> list[DesktopEntry]:
    # Read configured bindings instead of maintaining a second keymap database.
    actions = {
        "killactive": "Close window", "togglefloating": "Toggle floating", "fullscreen": "Toggle fullscreen",
        "movefocus": "Move focus", "movewindow": "Move window", "resizewindow": "Resize window",
        "workspace": "Switch workspace", "movetoworkspace": "Move to workspace",
        "togglespecialworkspace": "Toggle scratchpad", "submap": "Toggle VM keyboard passthrough",
    }
    scripts = {
        "shell_hub.sh": "Agent hub", "app_launcher.sh": "Applications", "desktop_menu.sh": "Desktop controls", "theme_picker.sh": "Themes", "open_browser.sh": "Browser",
        "power_menu.sh": "Power menu", "clipboard_history.sh": "Clipboard history", "switch_wallpaper.sh": "Wallpapers",
        "monitor_toggle.sh": "Toggle displays", "screenshot.sh": "Screenshot", "speech_to_text.sh": "Speech to text",
    }
    from settings_shortcuts import bindings
    source_lines, groups = bindings(repo, include_unmanaged=for_reference)
    metadata = {}
    commands: dict[str, tuple[str, ...]] = {}
    identities = {binding["index"]: identity for identity, group in groups.items() for binding in group}
    if (kanso_paths.hypr_dir(repo=repo) / 'hyprland.lua').is_file():
        # Adapt the owned literal Lua bindings to the existing shortcut labels.
        converted, identities = [], {}
        for identity, group in groups.items():
            dispatchers = []
            for binding in group:
                action = binding['tail']
                numbered_workspace = re.fullmatch(r'kanso_focus_workspace\((\d+)\)', action)
                if numbered_workspace:
                    action = f'hl.dsp.focus({{workspace={numbered_workspace[1]}}})'
                match = re.fullmatch(r'hl\.dsp\.([\w.]+)\((.*)\)', action)
                if not match:
                    continue
                name, arg = match.groups()
                if name not in {"window.drag", "window.resize"} or "mouse:" not in binding["key"].casefold():
                    dispatchers.append(action)
                aliases = {'exec_cmd': 'exec', 'window.close': 'killactive', 'window.float': 'togglefloating',
                           'window.fullscreen': 'fullscreen', 'window.drag': 'movewindow',
                           'window.resize': 'resizewindow', 'workspace.toggle_special': 'togglespecialworkspace'}
                dispatcher = aliases.get(name, name)
                if name in {'exec_cmd', 'workspace.toggle_special'}:
                    try:
                        arg = json.loads(arg)
                    except (ValueError, TypeError):
                        arg = arg.strip('\'"')
                elif name in {'focus', 'window.move'}:
                    direction = re.search(r'direction\s*=\s*"(left|right|up|down)"', arg)
                    workspace = re.search(r'workspace\s*=\s*(?:"([^"]+)"|(\d+))', arg)
                    if direction:
                        arg = {'left':'l', 'right':'r', 'up':'u', 'down':'d'}[direction[1]]
                        dispatcher = 'movefocus' if name == 'focus' else 'movewindow'
                    elif workspace:
                        arg = workspace[1] or workspace[2]
                        dispatcher = 'workspace' if name == 'focus' else 'movetoworkspace'
                elif name == 'window.resize':
                    coords = re.search(r'x\s*=\s*(-?\d+)\s*,\s*y\s*=\s*(-?\d+)', arg)
                    if coords:
                        dx, dy = int(coords[1]), int(coords[2])
                        arg = 'l' if dx < 0 else 'r' if dx > 0 else 'u' if dy < 0 else 'd' if dy > 0 else ''
                    else:
                        arg = ''
                else:
                    arg = ''
                metadata[len(converted)] = binding
                identities[len(converted)] = identity
                converted.append(f"{binding['kind']} = {binding['modifiers']}, {binding['key']}, {dispatcher}, {arg}")
            # Press/release pairs need held input. The scratchpad and the
            # numbered workspace actions remain available as one-shot commands.
            if dispatchers and not (len(group) > 1 and any("r" in b["kind"][4:] for b in group)):
                code = "\n".join(f"hl.dispatch({action})" for action in dispatchers)
                commands[identity] = ("hyprctl", "eval", code)
        source_lines = converted
    variables = {}
    entries = []
    submap = "reset"
    for index, raw in enumerate(source_lines):
        line = raw.split("#", 1)[0].strip()
        if line.startswith("$") and "=" in line:
            key, value = line.split("=", 1)
            variables[key.strip()] = value.strip()
        if line.startswith("submap ="):
            submap = line.split("=", 1)[1].strip()
        if submap != "reset" or not re.match(r"bind[a-z]*\s*=", line):
            continue
        fields = line.split("=", 1)[1].split(",", 3)
        if len(fields) < 3:
            continue
        modifiers, key, dispatcher = (value.strip() for value in fields[:3])
        argument = fields[3].strip() if len(fields) == 4 else ""
        for variable, value in variables.items():
            modifiers = modifiers.replace(variable, value)
            argument = argument.replace(variable, value)
        name = actions.get(dispatcher, dispatcher.title())
        detail = argument
        if dispatcher == "exec":
            name = next((label for script, label in scripts.items() if script in argument), "")
            if not name:
                name = next((label for command, label in (("kitty", "Terminal"), ("dolphin", "Files"), ("zen-browser", "Browser"), ("hyprlock", "Lock screen"), ("wpctl", "Audio"), ("brightnessctl", "Brightness"), ("playerctl", "Media")) if argument.startswith(command)), "Open application")
            feedback_action = None
            feedback_script = next((script for script in ('shell_feedback.py', 'shell_feedback.sh') if script in argument), None)
            if feedback_script:
                action_parts = argument.split(feedback_script, 1)[1].replace('\\', '').replace('"', '').split()
                if len(action_parts) >= 2:
                    feedback_action = tuple(action_parts[:2])
                    name = {('output', 'up'): 'Volume up', ('output', 'down'): 'Volume down',
                            ('output', 'mute'): 'Mute audio', ('microphone', 'mute'): 'Mute microphone',
                            ('brightness', 'up'): 'Brightness up', ('brightness', 'down'): 'Brightness down'}.get(feedback_action, 'Open application')
            if for_reference and name == "Open application":
                try:
                    parts = shlex.split(argument)
                except ValueError:
                    parts = []
                if parts:
                    name = Path(parts[0]).stem.replace("-", " ").replace("_", " ").capitalize()
            if for_reference and "toggle-airplane" in argument:
                name = "Toggle airplane mode"
            if name == "Desktop controls" and "--commands" in argument:
                name = "Command palette"
            elif name == "Desktop controls" and "--shortcuts" in argument:
                name = "Keyboard shortcuts"
            if "render_hyprlock.py --lock" in argument:
                name = "Lock screen"
            if 'org.kanso_os.Shell companion' in argument:
                name = 'Speak to companion' if 'companion-voice' in argument else 'Personal companion'
            detail = {
                "Terminal": "Open Kitty", "Files": "Open Dolphin", "Browser": "Open Zen Browser",
                "Command palette": "Find and run a desktop command",
                "Desktop controls": "Open Kanso Settings", "Applications": "Open the app launcher",
                "Lock screen": "Secure this session", "Audio": "Control sound and microphone",
                "Brightness": "Adjust the internal display", "Media": "Control media playback",
                "Volume up": "Increase output volume", "Volume down": "Decrease output volume",
                "Mute audio": "Toggle output mute", "Mute microphone": "Toggle microphone mute",
                "Brightness up": "Increase screen brightness", "Brightness down": "Decrease screen brightness",
            }.get(name, "Desktop")
            if "kitty --class kitty-scratchpad" in argument or "speech_to_text.sh hold-stop" in argument:
                continue  # The same chord also dispatches the press action.
            if name == "Speech to text":
                if "hold-start" in argument:
                    name, detail = "Dictate (hold)", "Hold to speak; release to paste and copy"
                else:
                    name, detail = "Dictate (toggle)", "Start or stop hands-free speech to text"
            if "org.kanso_os.Shell screenshot" in argument:
                name = "Screenshot"
            if name == "Screenshot":
                if "screenshot-monitor" in argument:
                    detail = "Capture the pointer's display"
                elif "screenshot-annotate" in argument:
                    detail = "Select a region and annotate"
                elif "org.kanso_os.Shell screenshot" in argument:
                    detail = "Select a region and copy"
                else:
                    options = argument.split("screenshot.sh", 1)[-1].strip()
                    detail = {"region copy": "Select a region and copy", "monitor capture": "Capture the pointer's display", "region annotate": "Select a region and annotate"}.get(options, options)
            if name == "Audio":
                name = "Mute microphone" if "SOURCE" in argument else "Mute audio" if "set-mute" in argument else "Volume up" if "5%+" in argument else "Volume down"
            elif name == "Brightness":
                name = "Brightness up" if "10%+" in argument else "Brightness down"
            elif name == "Media":
                name = "Play / pause" if "play-pause" in argument else "Next track" if "next" in argument else "Previous track"
        else:
            directions = {"l": "Left", "r": "Right", "u": "Up", "d": "Down"}
            detail = directions.get(argument, argument)
            if dispatcher == "togglespecialworkspace":
                name, detail = "Toggle scratchpad terminal", "A floating terminal for quick tasks"
            elif dispatcher == "submap":
                detail = "Press again to return desktop control"
            elif dispatcher == "workspace" and argument in {"e+1", "e-1"}:
                detail = "Next" if argument == "e+1" else "Previous"
            elif not detail:
                detail = "Window management"
        identity = identities.get(index, "")
        command = commands.get(identity, ()) if name != "Command palette" else ()
        entries.append(DesktopEntry(name, detail, "input-keyboard-symbolic", pretty_keys(modifiers, key),
                                    command=command, aliases=_command_aliases(name, detail), binding_id=identity, category=metadata.get(index, {}).get("category", ""),
                                    reference_label=metadata.get(index, {}).get("label", "")))
    config = kanso_paths.hypr_dir(repo=repo) / "hyprshell.toml"
    switch = tomllib.loads(config.read_text(encoding="utf-8")).get("windows", {}).get("switch", {})
    if switch:
        modifier = switch.get("modifier", "alt").upper()
        entries.insert(0, DesktopEntry("Switch windows", f"Hold {modifier.title()}; release to select", "input-keyboard-symbolic", pretty_keys(modifier, switch.get("key", "Tab")), aliases=_COMMAND_ALIASES["Switch windows"], binding_id="hyprshell-switch", category="Windows"))
    return entries
