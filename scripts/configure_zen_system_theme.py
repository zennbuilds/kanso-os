#!/usr/bin/env python3
"""Make Zen website and browser chrome follow the system color scheme."""

from __future__ import annotations

import configparser
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import NoReturn


def fail(message: str) -> "NoReturn":
    raise SystemExit(f"configure_zen_system_theme.py: {message}")


for process_name in ("zen", "zen-bin", "zen-browser", "zen-alpha"):
    running = subprocess.run(
        ["pgrep", "-x", process_name],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if running.returncode == 0:
        fail("close Zen Browser before changing profile startup preferences")

zen_root = Path.home() / ".zen"
profiles_ini = zen_root / "profiles.ini"
if not profiles_ini.is_file():
    fail(f"profile registry not found: {profiles_ini}")

parser = configparser.ConfigParser()
parser.read(profiles_ini, encoding="utf-8")
profiles: list[Path] = []

# Per-install defaults override ProfileN's Default=1. Zen currently keeps both
# in profiles.ini, and selecting only ProfileN can silently target an unused
# profile instead of the one the running installation opens.
for section in parser.sections():
    if not section.startswith("Install") or not parser.has_option(section, "Default"):
        continue
    configured = Path(parser.get(section, "Default"))
    profiles.append(zen_root / configured)

if not profiles:
    for section in parser.sections():
        if not section.startswith("Profile") or parser.get(section, "Default", fallback="0") != "1":
            continue
        configured = Path(parser.get(section, "Path"))
        profiles.append(
            (zen_root / configured)
            if parser.getboolean(section, "IsRelative", fallback=True)
            else configured
        )

profiles = list(dict.fromkeys(profiles))

if not profiles:
    fail("no default Zen profile was found")

preferences = {
    "layout.css.prefers-color-scheme.content-override": "2",
    "zen.view.window.scheme": "2",
    "zen.theme.use-system-colors": "true",
    # Keep Zen's native light-dark() variables in control of the browser
    # chrome instead of exposing the compositor/background through it.
    "zen.widget.linux.transparency": "false",
    "browser.tabs.allow_transparent_browser": "false",
    "widget.use-xdg-desktop-portal.settings": "1",
    "browser.theme.toolbar-theme": "2",
    "browser.theme.content-theme": "2",
    "extensions.activeThemeID": '"default-theme@mozilla.org"',
}

# Transparent Zen is an optional third-party mod. Its sidebar rule explicitly
# sets #sidebar-box to transparent, which can leave a dark/low-contrast layer
# in light mode even when Zen's native system-theme prefs are correct. Only
# touch this preference when the profile already contains the mod setting;
# clean Zen profiles remain untouched.
optional_preferences = {
    "mod.sameerasw.zen_transparent_sidebar_enabled": "false",
}


def has_preference(profile: Path, name: str) -> bool:
    pattern = re.compile(rf'\buser_pref\("{re.escape(name)}"\s*,')
    for filename in (profile / "prefs.js", profile / "user.js"):
        if filename.is_file() and pattern.search(
            filename.read_text(encoding="utf-8")
        ):
            return True
    return False

for profile in profiles:
    if not profile.is_dir():
        fail(f"default profile directory does not exist: {profile}")
    profile_preferences = dict(preferences)
    for name, value in optional_preferences.items():
        if has_preference(profile, name):
            profile_preferences[name] = value
    user_js = profile / "user.js"
    backup = profile / "user.js.pre-zen-dotfiles"
    original = user_js.read_text(encoding="utf-8") if user_js.exists() else ""
    if user_js.exists() and not backup.exists():
        shutil.copy2(user_js, backup)
    updated = original
    for name, value in profile_preferences.items():
        preference = f'user_pref("{name}", {value});'
        pattern = re.compile(
            rf'^\s*user_pref\("{re.escape(name)}".*$', re.MULTILINE
        )
        if pattern.search(updated):
            updated = pattern.sub(preference, updated)
        else:
            updated = updated.rstrip() + "\n" + preference + "\n"
    user_js.write_text(updated, encoding="utf-8")
    print(f"Updated {user_js}")
    if "mod.sameerasw.zen_transparent_sidebar_enabled" in profile_preferences:
        print("Disabled Transparent Zen sidebar transparency for system-theme sync.")

print("Zen website and browser appearance are configured for Automatic/System.")
print("Zen native browser/content backplates are enabled for reliable light-mode contrast.")
print("The settings take effect on the next Zen launch.")
print("Zen currently has an upstream Linux issue where light browser chrome may still remain dark.")
