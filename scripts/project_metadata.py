#!/usr/bin/env python3
"""Internal version identity and release metadata checks. Never publishes."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess

import kanso_paths

ROOT = kanso_paths.share_root()
VERSION_PATTERN = re.compile(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)(?:-(?:dev|alpha|beta|rc)\.(?:0|[1-9]\d*))?")


def version(repo: Path = ROOT) -> str:
    version_file = Path(repo) / "VERSION"
    if not version_file.is_file() and not kanso_paths.is_checkout(repo):
        version_file = kanso_paths.share_root() / "VERSION"
    if version_file.is_file():
        value = version_file.read_text(encoding="utf-8").strip()
    else:
        value = "0.1.0"
        os_release = Path("/usr/lib/kanso/os-release")
        if not os_release.is_file():
            os_release = Path("/etc/os-release")
        if os_release.is_file():
            for line in os_release.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.startswith(("VERSION_ID=", "IMAGE_VERSION=")):
                    candidate = line.split("=", 1)[1].strip().strip('"')
                    if VERSION_PATTERN.fullmatch(candidate):
                        value = candidate
                        break
    if not VERSION_PATTERN.fullmatch(value):
        raise ValueError("VERSION must use MAJOR.MINOR.PATCH with an optional -dev.N, -alpha.N, -beta.N or -rc.N suffix.")
    return value


def identity(repo: Path = ROOT) -> dict:
    info = {"version": version(repo), "revision": None, "dirty": None}
    try:
        result = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=5)
        if result.returncode == 0:
            info["revision"] = result.stdout.strip()
            status = subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=normal"], capture_output=True, text=True, timeout=5)
            if status.returncode == 0:
                info["dirty"] = bool(status.stdout.strip())
    except (OSError, subprocess.TimeoutExpired):
        pass  # Source archives have a version but may have no Git metadata.
    if info['revision'] is None:
        # Isolated check snapshots carry original provenance beside a private
        # Git index. It is never a fabricated commit of the working tree.
        receipt = repo / '.git/desktop-source.json'
        if receipt.is_file():
            data = json.loads(receipt.read_text())
            if data.get('schema') != 1 or data.get('version') != info['version']:
                raise ValueError('Invalid source snapshot provenance.')
            info.update(revision=data['revision'], dirty=data['dirty'])
    return info


def check(repo: Path = ROOT) -> None:
    current = version(repo)
    notes = (repo / "CHANGELOG.md").read_text()
    headings = re.findall(r"^## \[([^\]]+)\](?: - (\d{4}-\d{2}-\d{2}))?\s*$", notes, re.M)
    if not headings or headings[0][0] != "Unreleased":
        raise ValueError("CHANGELOG.md must start with an Unreleased section.")
    if len({heading for heading, _ in headings}) != len(headings):
        raise ValueError("CHANGELOG.md contains duplicate versions.")
    if not any(heading == current and date for heading, date in headings):
        raise ValueError(f"CHANGELOG.md needs a dated entry for {current}.")
    from settings_schema import CURRENT_SCHEMA, migrate
    defaults = json.loads((repo / "settings/defaults.json").read_text())
    if defaults.get("schema_version") != CURRENT_SCHEMA:
        raise ValueError("Factory defaults must declare the current settings schema.")
    releases_doc = (repo / "docs/RELEASES.md").read_text(encoding="utf-8")
    if f"CURRENT_SCHEMA = {CURRENT_SCHEMA}" not in releases_doc:
        raise ValueError("docs/RELEASES.md must declare the current settings schema.")
    documented = {(int(a), int(b)) for a, b in re.findall(r"\| `(\d+) → (\d+)` \|", releases_doc)}
    missing = [(n, n + 1) for n in range(CURRENT_SCHEMA) if (n, n + 1) not in documented]
    if missing:
        raise ValueError(f"docs/RELEASES.md is missing schema transition rows: {missing}.")
    from settings_backend import Preferences, SettingsError
    try:
        Preferences.validate(migrate(defaults))
        prefs_path = repo / "settings/preferences.json"
        if prefs_path.is_file():
            Preferences.validate(migrate(json.loads(prefs_path.read_text())))
    except SettingsError as error:
        raise ValueError(str(error)) from error


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    try:
        if args.check:
            check()
            print("Version, release notes and settings schema passed. This does not certify a release.")
        else:
            print(json.dumps(identity(), indent=2))
    except (OSError, ValueError) as error:
        parser.exit(1, f"Metadata check failed: {error}\n")
