"""Resolve Kanso OS runtime paths across dev checkouts and packaged installs."""
from __future__ import annotations

import os
from pathlib import Path

DEFAULT_PACKAGED_SHARE = Path('/usr/share/kanso')
DEFAULT_PACKAGED_LIB = Path('/usr/lib/kanso')
LIVE_SESSION_MARKER = Path('/etc/kanso/live-session')
CHECKOUT_SCRIPT_PREFIX = '$HOME/.local/share/kanso/source/scripts/'
PACKAGED_SCRIPT_PREFIX = '/usr/lib/kanso/scripts/'

_THIS_ROOT = Path(__file__).resolve().parents[1]


def _xdg_config_home(config_home: Path | None = None) -> Path:
    if config_home is not None:
        return Path(config_home)
    raw = os.environ.get('XDG_CONFIG_HOME', '').strip()
    if raw:
        return Path(raw)
    return Path.home() / '.config'


def is_checkout(repo: Path | None = None) -> bool:
    """Return True when operating inside a Kanso git/source checkout rather than packaged /usr paths."""
    candidate = Path(repo) if repo is not None else _THIS_ROOT
    # Packaged data includes settings/defaults.json, just like a checkout.
    # An explicit share_root() must still resolve manifests under manifests/.
    if candidate in (DEFAULT_PACKAGED_LIB, DEFAULT_PACKAGED_SHARE):
        return False
    if os.environ.get('KANSO_PACKAGED') == '1' and repo is None:
        return False
    if (candidate / 'settings/defaults.json').is_file() or (candidate / 'settings/preferences.json').is_file():
        return True
    if (
        (candidate / 'configs/hypr/.config/hypr').is_dir()
        or (candidate / 'hypr/.config/hypr').is_dir()
        or (candidate / 'native/shell/Cargo.toml').is_file()
    ):
        return True
    # Explicit isolated test roots passed by unit tests should behave like checkouts.
    return repo is not None


def share_root(repo: Path | None = None) -> Path:
    return Path(repo) if is_checkout(repo) and repo is not None else (
        _THIS_ROOT if is_checkout(repo) else DEFAULT_PACKAGED_SHARE
    )


def lib_root(repo: Path | None = None) -> Path:
    return Path(repo) if is_checkout(repo) and repo is not None else (
        _THIS_ROOT if is_checkout(repo) else DEFAULT_PACKAGED_LIB
    )


def defaults_file(repo: Path | None = None) -> Path:
    if is_checkout(repo):
        return (Path(repo) if repo is not None else _THIS_ROOT) / 'settings/defaults.json'
    return DEFAULT_PACKAGED_SHARE / 'settings/defaults.json'


def shortcuts_defaults_file(repo: Path | None = None) -> Path:
    if is_checkout(repo):
        return (Path(repo) if repo is not None else _THIS_ROOT) / 'settings/shortcuts-defaults.json'
    return DEFAULT_PACKAGED_SHARE / 'settings/shortcuts-defaults.json'


def preferences_file(repo: Path | None = None, config_home: Path | None = None) -> Path:
    if is_checkout(repo):
        return (Path(repo) if repo is not None else _THIS_ROOT) / 'settings/preferences.json'
    return _xdg_config_home(config_home) / 'kanso/preferences.json'


def readable_preferences_file(repo: Path | None = None, config_home: Path | None = None) -> Path:
    """Return user preferences if present, otherwise read-only defaults."""
    prefs = preferences_file(repo=repo, config_home=config_home)
    if prefs.is_file():
        return prefs
    return defaults_file(repo=repo)


def config_dir(package: str, repo: Path | None = None) -> Path:
    root = Path(repo) if repo is not None else _THIS_ROOT
    modern = root / 'configs' / package
    legacy = root / package
    if modern.is_dir() or not legacy.is_dir():
        return modern
    return legacy


def system_dir(name: str, repo: Path | None = None) -> Path:
    root = Path(repo) if repo is not None else _THIS_ROOT
    modern = root / 'system' / name
    legacy = root / name
    if modern.is_dir() or not legacy.is_dir():
        return modern
    return legacy


def hypr_dir(repo: Path | None = None, config_home: Path | None = None) -> Path:
    if is_checkout(repo):
        return config_dir('hypr', repo=repo) / '.config/hypr'
    return _xdg_config_home(config_home) / 'hypr'


def kanshi_dir(repo: Path | None = None, config_home: Path | None = None) -> Path:
    if is_checkout(repo):
        return config_dir('kanshi', repo=repo) / '.config/kanshi'
    return _xdg_config_home(config_home) / 'kanshi'


def themes_dir(repo: Path | None = None) -> Path:
    if is_checkout(repo):
        return (Path(repo) if repo is not None else _THIS_ROOT) / 'themes'
    return DEFAULT_PACKAGED_SHARE / 'themes'


def wallpapers_dir(repo: Path | None = None) -> Path:
    if is_checkout(repo):
        gallery = (Path(repo) if repo is not None else _THIS_ROOT) / 'assets/wallpapers'
        return gallery if gallery.is_dir() else gallery.parent
    for candidate in (
        DEFAULT_PACKAGED_SHARE / 'wallpapers',
        DEFAULT_PACKAGED_SHARE / 'assets/wallpapers',
    ):
        if candidate.is_dir():
            return candidate
    return DEFAULT_PACKAGED_SHARE / 'wallpapers'


def shell_icons_dir(repo: Path | None = None) -> Path:
    if is_checkout(repo):
        return (Path(repo) if repo is not None else _THIS_ROOT) / 'assets/shell/icons'
    return DEFAULT_PACKAGED_SHARE / 'shell/icons'


def dot_icons_src_dir(repo: Path | None = None) -> Path:
    if is_checkout(repo):
        return (Path(repo) if repo is not None else _THIS_ROOT) / 'assets/icons/kanso-dot-src'
    return DEFAULT_PACKAGED_SHARE / 'icons/kanso-dot-src'


def charging_rail_file(repo: Path | None = None) -> Path:
    if is_checkout(repo):
        return (Path(repo) if repo is not None else _THIS_ROOT) / 'native/shell/charging-rail.json'
    return DEFAULT_PACKAGED_SHARE / 'shell/charging-rail.json'


def scroll_edges_css(repo: Path | None = None) -> Path:
    if is_checkout(repo):
        return (Path(repo) if repo is not None else _THIS_ROOT) / 'native/shell/src/config/scroll_edges.css'
    return DEFAULT_PACKAGED_SHARE / 'shell/scroll_edges.css'


def manifest_file(name: str, repo: Path | None = None) -> Path:
    if is_checkout(repo):
        return (Path(repo) if repo is not None else _THIS_ROOT) / 'packages' / name
    return DEFAULT_PACKAGED_SHARE / 'manifests' / name


def catalog_file(repo: Path | None = None) -> Path:
    if is_checkout(repo):
        return (Path(repo) if repo is not None else _THIS_ROOT) / 'packages/kanso-catalog.json'
    return DEFAULT_PACKAGED_SHARE / 'catalog/kanso-catalog.json'


def agent_skills_dir(repo: Path | None = None) -> Path:
    if is_checkout(repo):
        root = Path(repo) if repo is not None else _THIS_ROOT
        modern = root / '.agents/skills'
        legacy = root / 'agent-skills'
        return modern if (modern.is_dir() or not legacy.is_dir()) else legacy
    return DEFAULT_PACKAGED_SHARE / 'agent-skills'


def script_path(name: str, repo: Path | None = None) -> Path:
    if is_checkout(repo):
        return (Path(repo) if repo is not None else _THIS_ROOT) / 'scripts' / name
    return DEFAULT_PACKAGED_LIB / 'scripts' / name


def libexec_path(name: str, repo: Path | None = None) -> Path:
    if is_checkout(repo):
        return (Path(repo) if repo is not None else _THIS_ROOT) / 'scripts/system' / name
    return DEFAULT_PACKAGED_LIB / 'libexec' / name


def pkexec_argv(helper_name: str, *args: str, repo: Path | None = None) -> list[str]:
    if is_checkout(repo):
        if helper_name == 'desktop_setup.sh':
            return ['pkexec', '/usr/bin/bash', str(libexec_path(helper_name, repo)), *args]
        return ['pkexec', str(libexec_path(helper_name, repo)), *args]
    return ['pkexec', str(DEFAULT_PACKAGED_LIB / 'libexec' / helper_name), *args]


def is_live_session(marker: Path | None = None) -> bool:
    """Return True inside the ephemeral Kanso OS Live ISO session."""
    return (LIVE_SESSION_MARKER if marker is None else Path(marker)).is_file()


def hypr_script_prefix(repo: Path | None = None) -> str:
    return CHECKOUT_SCRIPT_PREFIX if is_checkout(repo) else PACKAGED_SCRIPT_PREFIX
