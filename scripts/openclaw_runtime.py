#!/usr/bin/env python3
"""Managed headless OpenClaw Gateway, workspace sync, and live-session handoff."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from openclaw_install import (
    REPO,
    OpenClawError,
    install,
    installation_root,
    installed_entrypoint,
    manifest,
    private_directory,
    remove,
    write_json,
)
import kanso_paths

UNIT = 'kanso-openclaw-gateway.service'
DEFAULT_PORT = 18789
DEFAULT_CONTROL_BASE = '/openclaw'
MANAGED_SKILL_MARKER = '.kanso-managed-skill'
DEFAULT_EXEC_BACKGROUND_MS = 45000
DENIED_OPENCLAW_PLUGINS: tuple[str, ...] = (
    'cua-computer',
    'canvas',
    'device-pair',
    'file-transfer',
    'github',
    'github-copilot',
    'copilot-proxy',
    'opencode-go',
    'alibaba',
    'fal',
    'kie',
    'runway',
    'azure-speech',
    'deepgram',
    'elevenlabs',
    'microsoft',
    'senseaudio',
    'talk-voice',
    'tts-local-cli',
    'omlx',
)
THINKING_LEVELS: tuple[tuple[str, str], ...] = (
    ('', 'Default'),
    ('off', 'Off'),
    ('low', 'Low'),
    ('medium', 'Medium'),
    ('high', 'High'),
    ('xhigh', 'Extra high'),
)
VALID_THINKING_LEVELS = frozenset({
    '',
    'off',
    'minimal',
    'low',
    'medium',
    'high',
    'xhigh',
    'adaptive',
    'max',
    'ultra',
})


def state_root(home: Path | None = None) -> Path:
    return (home or Path.home()) / '.local/state/kanso/openclaw'


def config_path(state_dir: Path | None = None) -> Path:
    return (state_dir or state_root()) / 'openclaw.json'


def token_path(state_dir: Path | None = None) -> Path:
    return (state_dir or state_root()) / 'gateway-token'


def session_path(state_dir: Path | None = None) -> Path:
    return (state_dir or state_root()) / 'companion-session.json'


def workspace_dir(state_dir: Path | None = None) -> Path:
    return (state_dir or state_root()) / 'workspace'


def is_configured(state_dir: Path | None = None) -> bool:
    return config_path(state_dir).is_file()


def ensure_gateway_token(state_dir: Path | None = None) -> str:
    root = state_dir or state_root()
    private_directory(root)
    path = token_path(root)
    if path.is_symlink():
        raise OpenClawError('The OpenClaw gateway token must be a private regular file.')
    if path.is_file():
        value = path.read_text(encoding='utf-8').strip()
        if len(value) >= 32:
            os.chmod(path, 0o600)
            return value
    token = secrets.token_hex(32)
    fd, tmp = tempfile.mkstemp(prefix='.gateway-token-', dir=root)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(token + '\n')
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)
    return token


def read_gateway_token(state_dir: Path | None = None) -> str:
    path = token_path(state_dir)
    if path.is_symlink() or not path.is_file():
        return ''
    return path.read_text(encoding='utf-8').strip()


def _valid_session_key(value: object) -> bool:
    if not isinstance(value, str) or not value.startswith('agent:main:'):
        return False
    tail = value[len('agent:main:'):]
    if not 1 <= len(tail) <= 96:
        return False
    reserved = ('subagent:', 'cron:', 'acp:')
    if any(tail.startswith(prefix) for prefix in reserved):
        return False
    return all(c.isalnum() or c in '-_.' for c in tail)


def get_session_key(state_dir: Path | None = None) -> str:
    root = state_dir or state_root()
    path = session_path(root)
    if path.is_file() and not path.is_symlink():
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
            key = data.get('session_key')
            if _valid_session_key(key):
                return key
        except (OSError, ValueError):
            pass
    return new_session_key(root)


def new_session_key(state_dir: Path | None = None) -> str:
    root = state_dir or state_root()
    private_directory(root)
    key = f'agent:main:co-{uuid.uuid4().hex[:6]}'
    write_json(session_path(root), {'session_key': key, 'created_at': int(time.time())})
    return key


def _write_private_text(path: Path, text: str, mode: int = 0o600) -> None:
    private_directory(path.parent)
    fd, tmp = tempfile.mkstemp(prefix='.' + path.name, dir=path.parent)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(text)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def sync_static_skills(workspace: Path, source: Path | None = None) -> list[str]:
    """Copy curated static agent-skills read-only into workspace/skills without touching user skills."""
    source = source or kanso_paths.agent_skills_dir(repo=REPO)
    skills_root = workspace / 'skills'
    private_directory(skills_root)
    if not source.is_dir():
        return []
    synced: list[str] = []
    wanted: set[str] = set()
    for skill_dir in sorted(source.iterdir()):
        if not skill_dir.is_dir() or skill_dir.is_symlink():
            continue
        skill_md = skill_dir / 'SKILL.md'
        if not skill_md.is_file() or skill_md.is_symlink():
            continue
        name = skill_dir.name
        wanted.add(name)
        target = skills_root / name
        if target.is_symlink():
            continue
        if target.exists() and not (target / MANAGED_SKILL_MARKER).is_file():
            # Respect user-authored skill with the same directory name.
            continue
        with tempfile.TemporaryDirectory(prefix='.skill-sync-', dir=skills_root) as staging:
            staged = Path(staging) / name
            staged.mkdir(mode=0o700)
            for item in sorted(skill_dir.rglob('*')):
                if item.is_symlink():
                    continue
                rel = item.relative_to(skill_dir)
                dest = staged / rel
                if item.is_dir():
                    dest.mkdir(parents=True, exist_ok=True, mode=0o700)
                elif item.is_file():
                    dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    shutil.copyfile(item, dest)
                    dest.chmod(0o444)
            marker = staged / MANAGED_SKILL_MARKER
            marker.write_text('managed-by=kanso-os\n', encoding='utf-8')
            marker.chmod(0o444)
            if target.exists():
                for old in target.rglob('*'):
                    if old.is_file():
                        old.chmod(0o600)
                    elif old.is_dir():
                        old.chmod(0o700)
                shutil.rmtree(target)
            staged.rename(target)
        synced.append(name)
    # Remove retired Zen-managed skills only if they still carry our marker.
    for existing in sorted(skills_root.iterdir()):
        if existing.name.startswith('.') or existing.name in wanted or existing.is_symlink():
            continue
        if existing.is_dir() and (existing / MANAGED_SKILL_MARKER).is_file():
            for old in existing.rglob('*'):
                if old.is_file():
                    old.chmod(0o600)
                elif old.is_dir():
                    old.chmod(0o700)
            shutil.rmtree(existing)
    return synced


def sync_workspace(preferences: dict | None = None, state_dir: Path | None = None, force_soul: bool = False) -> Path:
    """Seed SOUL.md/USER.md/MEMORY.md, update IDENTITY.md from Settings, and sync static skills."""
    from companion import DEFAULTS, validate
    from companion_personality import render_identity, render_soul

    if preferences is None:
        try:
            from settings_backend import Preferences
            preferences = Preferences().read().get('companion', {})
        except Exception:
            preferences = dict(DEFAULTS)
    prefs = validate(preferences)
    root = state_dir or state_root()
    ws = workspace_dir(root)
    private_directory(ws)

    soul_file = ws / 'SOUL.md'
    if force_soul or not soul_file.exists():
        _write_private_text(soul_file, render_soul(prefs['name']))

    _write_private_text(ws / 'IDENTITY.md', render_identity(prefs['name'], prefs['personality']))

    user_file = ws / 'USER.md'
    if not user_file.exists():
        _write_private_text(
            user_file,
            '# User\n\n<!-- Transparent preferences and context learned with your permission. Edit anytime. -->\n',
        )

    memory_file = ws / 'MEMORY.md'
    if not memory_file.exists():
        _write_private_text(
            memory_file,
            '# Memory\n\n<!-- Durable notes remembered by your companion. Edit or clear anytime in Settings → Companion. -->\n',
        )

    sync_static_skills(ws)
    return ws


def _cua_mcp_command(home: Path | None = None) -> Path:
    local = (home or Path.home()) / '.local/bin/desktop-cua'
    if local.is_file() and os.access(local, os.X_OK):
        return local
    if not kanso_paths.is_checkout(REPO):
        packaged = Path('/usr/bin/kanso-cua')
        if packaged.is_file() and os.access(packaged, os.X_OK):
            return packaged
    return local


def _cua_mcp_entry(home: Path | None = None) -> dict | None:
    cli = _cua_mcp_command(home)
    if not cli.is_file() or not os.access(cli, os.X_OK):
        return None
    try:
        import cua_access
        if cua_access.grant():
            return {'command': str(cli), 'args': ['mcp']}
    except Exception:
        pass
    return None


def sync_config(
    preferences: dict | None = None,
    state_dir: Path | None = None,
    home: Path | None = None,
    include_cua: bool | None = None,
) -> dict:
    """Write or update openclaw.json while preserving user models, auth, and channels."""
    root = state_dir or state_root()
    private_directory(root)
    ws = sync_workspace(preferences=preferences, state_dir=root)
    ensure_gateway_token(root)
    path = config_path(root)
    existing: dict = {}
    if path.is_symlink():
        raise OpenClawError('The OpenClaw configuration file must not be a symlink.')
    if path.is_file():
        try:
            parsed = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(parsed, dict):
                existing = parsed
        except (OSError, ValueError):
            existing = {}

    gateway = existing.get('gateway') if isinstance(existing.get('gateway'), dict) else {}
    port = gateway.get('port', DEFAULT_PORT)
    if type(port) is not int or not 1024 <= port <= 65535:
        port = DEFAULT_PORT
    auth = gateway.get('auth') if isinstance(gateway.get('auth'), dict) else {}
    auth['mode'] = 'token'
    control_ui = gateway.get('controlUi') if isinstance(gateway.get('controlUi'), dict) else {}
    control_ui['enabled'] = True
    control_ui.setdefault('basePath', DEFAULT_CONTROL_BASE)
    http_cfg = gateway.get('http') if isinstance(gateway.get('http'), dict) else {}
    endpoints = http_cfg.get('endpoints') if isinstance(http_cfg.get('endpoints'), dict) else {}
    chat_ep = endpoints.get('chatCompletions') if isinstance(endpoints.get('chatCompletions'), dict) else {}
    chat_ep['enabled'] = True
    endpoints['chatCompletions'] = chat_ep
    resp_ep = endpoints.get('responses') if isinstance(endpoints.get('responses'), dict) else {}
    resp_ep['enabled'] = True
    endpoints['responses'] = resp_ep
    http_cfg['endpoints'] = endpoints

    gateway.update(
        mode='local',
        port=port,
        bind='loopback',
        auth=auth,
        controlUi=control_ui,
        http=http_cfg,
    )
    existing['gateway'] = gateway

    agents = existing.get('agents') if isinstance(existing.get('agents'), dict) else {}
    defaults = agents.get('defaults') if isinstance(agents.get('defaults'), dict) else {}
    defaults['workspace'] = str(ws)
    agents['defaults'] = defaults
    existing['agents'] = agents

    # Give slow read-only OS queries (e.g. `find ~`) a 45s synchronous window before backgrounding.
    tools_cfg = existing.get('tools') if isinstance(existing.get('tools'), dict) else {}
    exec_cfg = tools_cfg.get('exec') if isinstance(tools_cfg.get('exec'), dict) else {}
    exec_cfg.setdefault('backgroundMs', DEFAULT_EXEC_BACKGROUND_MS)
    tools_cfg['exec'] = exec_cfg
    existing['tools'] = tools_cfg

    # Trim non-OS / coding / macOS / video / duplicate-speech bundled plugins unless user customized plugins.
    plugins_cfg = existing.get('plugins') if isinstance(existing.get('plugins'), dict) else {}
    if 'deny' not in plugins_cfg and 'allow' not in plugins_cfg:
        plugins_cfg['deny'] = list(DENIED_OPENCLAW_PLUGINS)
    existing['plugins'] = plugins_cfg

    # Clean up unrecognized legacy keys so `openclaw config validate` stays clean.
    if isinstance(existing.get('skills'), dict):
        existing['skills'].pop('allowAutoInstall', None)
        if not existing['skills']:
            existing.pop('skills', None)

    mcp = existing.get('mcp') if isinstance(existing.get('mcp'), dict) else {}
    servers = mcp.get('servers') if isinstance(mcp.get('servers'), dict) else {}
    servers['kanso-os'] = {
        'command': sys.executable,
        'args': [str(kanso_paths.script_path('kanso_desktop_mcp.py', repo=REPO))],
    }
    if include_cua is True:
        cua_entry = {'command': str(_cua_mcp_command(home)), 'args': ['mcp']}
    else:
        cua_entry = None
    if cua_entry is not None:
        servers['desktop-cua'] = cua_entry
    else:
        servers.pop('desktop-cua', None)
    mcp['servers'] = servers
    existing['mcp'] = mcp

    write_json(path, existing, mode=0o600)
    return existing


def read_port(state_dir: Path | None = None) -> int:
    path = config_path(state_dir)
    if path.is_file() and not path.is_symlink():
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
            port = data.get('gateway', {}).get('port')
            if type(port) is int and 1024 <= port <= 65535:
                return port
        except (OSError, ValueError, AttributeError):
            pass
    return DEFAULT_PORT


def runtime_env(state_dir: Path | None = None) -> dict[str, str]:
    root = state_dir or state_root()
    token = ensure_gateway_token(root)
    env = dict(os.environ)
    env.update(
        OPENCLAW_STATE_DIR=str(root),
        OPENCLAW_CONFIG_PATH=str(config_path(root)),
        OPENCLAW_GATEWAY_TOKEN=token,
        OPENCLAW_DISABLE_BONJOUR='1',
    )
    return env


def ensure_user_service(home: Path | None = None, repo: Path | None = None) -> None:
    """Automatically ensure the user-local systemd service and CLI wrapper exist (no manual stow required)."""
    home = home or Path.home()
    repo = repo or REPO
    runtime_script = kanso_paths.script_path('openclaw_runtime.py', repo=repo)
    packaged_cli = Path('/usr/bin/kanso-openclaw')
    packaged_unit = Path('/usr/lib/systemd/user') / UNIT
    use_packaged = (
        not kanso_paths.is_checkout(repo)
        and packaged_cli.is_file()
        and os.access(packaged_cli, os.X_OK)
        and packaged_unit.is_file()
    )

    unit_dir = home / '.config/systemd/user'
    unit_dir.mkdir(parents=True, exist_ok=True)
    unit_path = unit_dir / UNIT
    stow_unit = repo / 'configs/kanso/.config/systemd/user' / UNIT
    if not stow_unit.is_file():
        stow_unit = repo / 'kanso/.config/systemd/user' / UNIT
    if not use_packaged and not unit_path.is_symlink():
        if stow_unit.is_file():
            # Keep stow-managed files as symlinks so `make try` / `desktop_branch.py` can swap branches cleanly.
            can_link = not unit_path.exists()
            if not can_link and unit_path.is_file():
                try:
                    can_link = 'openclaw_runtime.py' in unit_path.read_text(encoding='utf-8')
                except OSError:
                    can_link = False
            if can_link:
                tmp_link = unit_dir / f'.{UNIT}.{os.getpid()}.tmp'
                tmp_link.unlink(missing_ok=True)
                try:
                    tmp_link.symlink_to(stow_unit)
                    os.replace(tmp_link, unit_path)
                finally:
                    tmp_link.unlink(missing_ok=True)
        else:
            unit_text = (
                '[Unit]\n'
                'Description=Kanso OS headless OpenClaw engine for Personal Companion\n\n'
                '[Service]\n'
                'Type=simple\n'
                f'ExecStart=/usr/bin/python {shlex.quote(str(runtime_script))} _serve\n'
                'UMask=0077\n'
                'KillMode=control-group\n'
                'Restart=on-failure\n'
                'RestartSec=3\n'
                'TimeoutStopSec=15\n'
            )
            fd, tmp = tempfile.mkstemp(prefix='.kanso-openclaw-unit-', dir=unit_dir)
            try:
                os.fchmod(fd, 0o644)
                with os.fdopen(fd, 'w', encoding='utf-8') as handle:
                    handle.write(unit_text)
                os.replace(tmp, unit_path)
            finally:
                Path(tmp).unlink(missing_ok=True)

    bin_dir = home / '.local/bin'
    bin_dir.mkdir(parents=True, exist_ok=True)
    cli_path = packaged_cli if use_packaged else (bin_dir / 'kanso-openclaw')
    stow_cli = repo / 'configs/kanso/.local/bin/kanso-openclaw'
    if not stow_cli.is_file():
        stow_cli = repo / 'kanso/.local/bin/kanso-openclaw'
    if not use_packaged and not cli_path.is_symlink():
        if stow_cli.is_file():
            can_link = not cli_path.exists()
            if not can_link and cli_path.is_file():
                try:
                    can_link = 'openclaw_runtime.py' in cli_path.read_text(encoding='utf-8')
                except OSError:
                    can_link = False
            if can_link:
                tmp_link = bin_dir / f'.kanso-openclaw.{os.getpid()}.tmp'
                tmp_link.unlink(missing_ok=True)
                try:
                    tmp_link.symlink_to(stow_cli)
                    os.replace(tmp_link, cli_path)
                finally:
                    tmp_link.unlink(missing_ok=True)
        else:
            cli_text = (
                '#!/usr/bin/env bash\n'
                'set -euo pipefail\n'
                f'exec python {shlex.quote(str(runtime_script))} "$@"\n'
            )
            fd, tmp = tempfile.mkstemp(prefix='.kanso-openclaw-cli-', dir=bin_dir)
            try:
                os.fchmod(fd, 0o755)
                with os.fdopen(fd, 'w', encoding='utf-8') as handle:
                    handle.write(cli_text)
                os.replace(tmp, cli_path)
            finally:
                Path(tmp).unlink(missing_ok=True)

    # Install the official MIT-licensed OpenClaw icon assets from the installed package when present.
    pkg_dir = None
    try:
        pkg_dir = installed_entrypoint(installation_root(home)).parent
    except OpenClawError:
        pkg_dir = None

    hicolor = home / '.local/share/icons/hicolor'
    icons_svg_dir = hicolor / 'scalable/apps'
    icons_png_dir = hicolor / '256x256/apps'
    icons_svg_dir.mkdir(parents=True, exist_ok=True)
    icons_png_dir.mkdir(parents=True, exist_ok=True)

    icon_svg_path = icons_svg_dir / 'openclaw.svg'
    icon_png_path = icons_png_dir / 'openclaw.png'
    official_svg = pkg_dir / 'dist/control-ui/favicon.svg' if pkg_dir else None
    official_png = pkg_dir / 'dist/control-ui/apple-touch-icon.png' if pkg_dir else None

    if not icon_svg_path.is_symlink():
        if official_svg and official_svg.is_file() and not official_svg.is_symlink():
            raw_svg = official_svg.read_text(encoding='utf-8')
            # Strip browser SMIL animation tags so librsvg/GTK renders the static mascot cleanly.
            icon_svg = re.sub(r'<animate(?:Transform)?\b[^>]*/?>', '', raw_svg, flags=re.DOTALL)
        else:
            icon_svg = (
                '<svg viewBox="0 0 120 120" fill="none" xmlns="http://www.w3.org/2000/svg">\n'
                '  <defs><linearGradient id="g" x1="0%" y1="0%" x2="100%" y2="100%">'
                '<stop offset="0%" stop-color="#ff4d4d"/><stop offset="100%" stop-color="#991b1b"/></linearGradient></defs>\n'
                '  <path d="M60 10 C30 10 15 35 15 55 C15 75 30 95 45 100 L45 110 L55 110 L55 100 C55 100 60 102 65 100 L65 110 L75 110 L75 100 C90 95 105 75 105 55 C105 35 90 10 60 10Z" fill="url(#g)"/>\n'
                '  <path d="M20 45 C5 40 0 50 5 60 C10 70 20 65 25 55 C28 48 25 45 20 45Z" fill="url(#g)"/>\n'
                '  <path d="M100 45 C115 40 120 50 115 60 C110 70 100 65 95 55 C92 48 95 45 100 45Z" fill="url(#g)"/>\n'
                '  <path d="M45 15 Q35 5 30 8" stroke="#ff4d4d" stroke-width="3" stroke-linecap="round"/>\n'
                '  <path d="M75 15 Q85 5 90 8" stroke="#ff4d4d" stroke-width="3" stroke-linecap="round"/>\n'
                '  <circle cx="45" cy="35" r="6" fill="#050810"/><circle cx="75" cy="35" r="6" fill="#050810"/>\n'
                '  <circle cx="46" cy="34" r="2.5" fill="#00e5cc"/><circle cx="76" cy="34" r="2.5" fill="#00e5cc"/>\n'
                '</svg>\n'
            )
        fd, tmp = tempfile.mkstemp(prefix='.openclaw-icon-', dir=icons_svg_dir)
        try:
            os.fchmod(fd, 0o644)
            with os.fdopen(fd, 'w', encoding='utf-8') as handle:
                handle.write(icon_svg)
            os.replace(tmp, icon_svg_path)
        finally:
            Path(tmp).unlink(missing_ok=True)

    if official_png and official_png.is_file() and not official_png.is_symlink() and not icon_png_path.is_symlink():
        fd, tmp = tempfile.mkstemp(prefix='.openclaw-png-', dir=icons_png_dir)
        try:
            os.fchmod(fd, 0o644)
            with os.fdopen(fd, 'wb') as handle:
                handle.write(official_png.read_bytes())
            os.replace(tmp, icon_png_path)
        finally:
            Path(tmp).unlink(missing_ok=True)

    # Remove legacy zen-prefixed icon/desktop files so searching "Zen" never matches OpenClaw.
    for legacy in (
        home / '.local/share/applications/dev.zen_dotfiles.OpenClaw.desktop',
        icons_svg_dir / 'dev.zen_dotfiles.OpenClaw.svg',
        icons_png_dir / 'dev.zen_dotfiles.OpenClaw.png',
    ):
        if legacy.is_file() and not legacy.is_symlink():
            legacy.unlink(missing_ok=True)

    if shutil.which('gtk-update-icon-cache'):
        try:
            subprocess.run(['gtk-update-icon-cache', '-q', '-f', '-t', str(hicolor)], capture_output=True, timeout=5, check=False)
        except (OSError, subprocess.SubprocessError):
            pass

    apps_dir = home / '.local/share/applications'
    apps_dir.mkdir(parents=True, exist_ok=True)
    desktop_path = apps_dir / 'openclaw.desktop'
    if not desktop_path.is_symlink():
        desktop_text = (
            '[Desktop Entry]\n'
            'Version=1.0\n'
            'Type=Application\n'
            'Name=OpenClaw\n'
            'GenericName=AI Assistant\n'
            'Comment=Personal AI assistant desktop app\n'
            f'Exec={cli_path} app\n'
            f'Icon={icon_svg_path}\n'
            'StartupWMClass=ai.openclaw.Desktop\n'
            'Terminal=false\n'
            'Categories=Utility;\n'
            'Keywords=openclaw;ai;assistant;companion;agent;dashboard;\n'
        )
        fd, tmp = tempfile.mkstemp(prefix='.openclaw-desktop-', dir=apps_dir)
        try:
            os.fchmod(fd, 0o644)
            with os.fdopen(fd, 'w', encoding='utf-8') as handle:
                handle.write(desktop_text)
            os.replace(tmp, desktop_path)
        finally:
            Path(tmp).unlink(missing_ok=True)
    if shutil.which('update-desktop-database'):
        try:
            subprocess.run(['update-desktop-database', str(apps_dir)], capture_output=True, timeout=5, check=False)
        except (OSError, subprocess.SubprocessError):
            pass


def remove_user_desktop_entry(home: Path | None = None) -> None:
    home = home or Path.home()
    for path in (
        home / '.local/share/applications/openclaw.desktop',
        home / '.local/share/applications/dev.zen_dotfiles.OpenClaw.desktop',
        home / '.local/share/icons/hicolor/scalable/apps/openclaw.svg',
        home / '.local/share/icons/hicolor/256x256/apps/openclaw.png',
        home / '.local/share/icons/hicolor/scalable/apps/dev.zen_dotfiles.OpenClaw.svg',
        home / '.local/share/icons/hicolor/256x256/apps/dev.zen_dotfiles.OpenClaw.png',
    ):
        if path.is_file() and not path.is_symlink():
            path.unlink(missing_ok=True)


def setup_error(home: Path | None = None) -> str:
    return ''


def _systemctl(*args: str, timeout: int = 15) -> str:
    try:
        result = subprocess.run(['systemctl', '--user', *args], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise OpenClawError(f'systemctl could not respond: {error}') from error
    if result.returncode:
        raise OpenClawError(
            (result.stderr.strip() or result.stdout.strip() or 'Could not update the OpenClaw service.')[-800:]
        )
    return result.stdout.strip()


def service_properties() -> dict[str, str]:
    try:
        out = _systemctl('show', UNIT, '--property=LoadState,ActiveState,SubState,MainPID')
    except OpenClawError:
        return {}
    return dict(line.split('=', 1) for line in out.splitlines() if '=' in line)


def probe_gateway(port: int | None = None, token: str | None = None, timeout: float = 1.5) -> bool:
    port = port or read_port()
    token = token if token is not None else read_gateway_token()
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=timeout):
            pass
    except OSError:
        return False
    headers = {'Accept': 'application/json'}
    if token:
        headers['Authorization'] = f'Bearer {token}'
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for endpoint in ('/v1/models', '/health', '/'):
        req = urllib.request.Request(f'http://127.0.0.1:{port}{endpoint}', headers=headers)
        try:
            with opener.open(req, timeout=timeout) as resp:
                if 200 <= resp.status < 500:
                    return True
        except urllib.error.HTTPError as err:
            if 200 <= err.code < 500:
                return True
        except (OSError, urllib.error.URLError):
            continue
    return False


def start_gateway(wait_ready: bool = True) -> dict:
    installed_entrypoint()
    ensure_user_service()
    sync_config()
    _systemctl('daemon-reload')
    _systemctl('restart', UNIT, timeout=20)
    if wait_ready:
        port = read_port()
        token = read_gateway_token()
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            if probe_gateway(port, token, timeout=1.0):
                return status(probe_gateway=True)
            props = service_properties()
            if props.get('ActiveState') == 'failed':
                raise OpenClawError('OpenClaw failed to start. Open the troubleshooting log for details.')
            time.sleep(0.3)
        raise OpenClawError(
            f'OpenClaw did not respond on 127.0.0.1:{port} within 20 seconds. Open the troubleshooting log for details.'
        )
    return status(probe_gateway=True)


def stop_gateway(ignore_missing: bool = False) -> None:
    try:
        _systemctl('stop', UNIT, timeout=20)
    except OpenClawError:
        props = service_properties()
        if ignore_missing or (
            props.get('LoadState') == 'not-found'
            and props.get('ActiveState') == 'inactive'
            and props.get('MainPID', '0') == '0'
        ):
            return
        raise


def gateway_log() -> str:
    try:
        res = subprocess.run(
            ['journalctl', '--user', '-u', UNIT, '-n', '120', '--no-pager'],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return f'Could not read logs: {error}'
    return (res.stdout or res.stderr or 'No OpenClaw Gateway log entries yet.').strip()


def status(probe_gateway_live: bool | None = None, probe_gateway: bool = True) -> dict:
    do_probe = probe_gateway if probe_gateway_live is None else probe_gateway_live
    pin = manifest()
    root = state_root()
    port = read_port(root)
    info = {
        'version': pin['version'],
        'tag': pin['tag'],
        'installed': False,
        'setup_ready': not setup_error(),
        'running': False,
        'reachable': False,
        'port': port,
        'url': f'http://127.0.0.1:{port}',
        'control_ui_url': f'http://127.0.0.1:{port}{DEFAULT_CONTROL_BASE}',
        'workspace': str(workspace_dir(root)),
        'session_key': get_session_key(root) if is_configured(root) else '',
        'cua_connected': False,
        'error': '',
    }
    try:
        installed_entrypoint()
        info['installed'] = True
    except OpenClawError as err:
        if 'not installed' not in str(err).casefold():
            info['error'] = str(err)
    if info['installed']:
        home = Path.home()
        if (
            not (home / '.local/share/applications/openclaw.desktop').is_file()
            or not (home / '.local/share/icons/hicolor/scalable/apps/openclaw.svg').is_file()
            or (home / '.local/share/applications/dev.zen_dotfiles.OpenClaw.desktop').is_file()
        ):
            try:
                ensure_user_service(home=home)
            except Exception:
                pass
    props = service_properties()
    info['running'] = props.get('ActiveState') == 'active'
    if do_probe:
        info['reachable'] = globals()['probe_gateway'](port, read_gateway_token(root), timeout=0.35)
        if info['reachable']:
            info['running'] = True
    return info


def clear_memory(state_dir: Path | None = None) -> None:
    root = state_dir or state_root()
    ws = workspace_dir(root)
    if not ws.is_dir() or ws.is_symlink():
        return
    mem_file = ws / 'MEMORY.md'
    if mem_file.exists() and not mem_file.is_symlink():
        _write_private_text(
            mem_file,
            '# Memory\n\n<!-- Durable notes remembered by your companion. Edit or clear anytime in Settings → Companion. -->\n',
        )
    daily = ws / 'memory'
    if daily.is_dir() and not daily.is_symlink():
        shutil.rmtree(daily)


def reset_persona(preferences: dict | None = None, state_dir: Path | None = None) -> Path:
    return sync_workspace(preferences=preferences, state_dir=state_dir, force_soul=True)


def launch_tui(session_key: str | None = None) -> None:
    installed_entrypoint()
    sync_config()
    key = session_key if _valid_session_key(session_key) else get_session_key()
    terminal = os.environ.get('KANSO_TERMINAL', 'kitty')
    cli = _openclaw_cli()
    cmd = [str(cli), 'tui', '--session', key] if cli is not None else [
        sys.executable,
        str(kanso_paths.script_path('openclaw_runtime.py', repo=REPO)),
        'tui',
        '--session',
        key,
    ]
    from desktop_launch import launch
    launch([terminal, '--', *cmd], cwd=str(workspace_dir()))


def launch_onboard() -> None:
    installed_entrypoint()
    sync_config()
    terminal = os.environ.get('KANSO_TERMINAL', 'kitty')
    cli = _openclaw_cli()
    cmd = [str(cli), 'onboard'] if cli is not None else [
        sys.executable,
        str(kanso_paths.script_path('openclaw_runtime.py', repo=REPO)),
        'onboard',
    ]
    from desktop_launch import launch
    shell_cmd = (
        '"$@"; rc=$?; if [ $rc -ne 0 ]; then '
        'printf "\\nOpenClaw setup exited with status %s. Press Enter to close..." "$rc"; '
        'read -r _; fi'
    )
    launch([terminal, '--', 'bash', '-c', shell_cmd, '_', *cmd], cwd=str(workspace_dir()))


_MODELS_CACHE: dict[str, tuple[float, dict]] = {}
_MODELS_CACHE_TTL = 60.0


def _read_configured_default_model(root: Path) -> str:
    cfg: dict = {}
    cfg_file = config_path(root)
    if cfg_file.is_file() and not cfg_file.is_symlink():
        try:
            parsed = json.loads(cfg_file.read_text(encoding='utf-8'))
            if isinstance(parsed, dict):
                cfg = parsed
        except (OSError, ValueError):
            cfg = {}
    agents_def = cfg.get('agents', {}).get('defaults', {}) if isinstance(cfg.get('agents'), dict) else {}
    raw_model = agents_def.get('model') if isinstance(agents_def, dict) else ''
    if isinstance(raw_model, dict):
        return str(raw_model.get('primary') or '').strip()
    return str(raw_model or '').strip()


def cached_models(state_dir: Path | None = None, home: Path | None = None) -> dict:
    """Return cached OpenClaw models immediately, or a fast <1ms config snapshot if cold."""
    root = state_dir or state_root(home)
    cache_key = str(root)
    now = time.monotonic()
    hit = _MODELS_CACHE.get(cache_key)
    if hit is not None and (now - hit[0]) < _MODELS_CACHE_TTL:
        return {'default': hit[1]['default'], 'models': list(hit[1]['models']), 'stale': False}
    current_default = _read_configured_default_model(root)
    models = [{'key': current_default, 'name': current_default, 'default': True}] if current_default else []
    return {'default': current_default, 'models': models, 'stale': True}


def list_models(state_dir: Path | None = None, home: Path | None = None) -> dict:
    root = state_dir or state_root(home)
    current_default = _read_configured_default_model(root)

    models: list[dict] = []
    try:
        entrypoint = installed_entrypoint(installation_root(home))
        env = runtime_env(root)
        result = subprocess.run(
            ['node', str(entrypoint), 'models', 'list', '--json'],
            env=env,
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            payload = json.loads(result.stdout)
            for item in payload.get('models', []):
                if not isinstance(item, dict):
                    continue
                key = str(item.get('key') or '').strip()
                if not key:
                    continue
                if item.get('available') is False:
                    continue
                name = str(item.get('name') or key).strip()
                tags = item.get('tags') if isinstance(item.get('tags'), list) else []
                is_def = 'default' in tags or key == current_default
                if is_def and not current_default:
                    current_default = key
                models.append({'key': key, 'name': name, 'default': is_def})
    except (OpenClawError, OSError, subprocess.SubprocessError, json.JSONDecodeError, ValueError):
        pass

    if current_default and not any(m['key'] == current_default for m in models):
        models.insert(0, {'key': current_default, 'name': current_default, 'default': True})
    out = {'default': current_default, 'models': models, 'stale': False}
    _MODELS_CACHE[str(root)] = (time.monotonic(), out)
    return out


def set_default_model(model_key: str, state_dir: Path | None = None, home: Path | None = None) -> str:
    key = str(model_key or '').strip()
    if not key or len(key) > 160 or any(c.isspace() or ord(c) < 32 for c in key):
        raise OpenClawError('Choose a valid model identifier.')
    root = state_dir or state_root(home)
    entrypoint = installed_entrypoint(installation_root(home))
    env = runtime_env(root)
    result = subprocess.run(
        ['node', str(entrypoint), 'models', 'set', key],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or 'Could not update the default OpenClaw model.').strip()
        raise OpenClawError(detail[:300])
    _MODELS_CACHE.pop(str(root), None)
    return key


def read_thinking_default(state_dir: Path | None = None, home: Path | None = None) -> str:
    """Read agents.defaults.thinkingDefault from openclaw.json (empty string = model default)."""
    root = state_dir or state_root(home)
    path = config_path(root)
    if path.is_symlink() or not path.is_file():
        return ''
    try:
        parsed = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return ''
    if not isinstance(parsed, dict):
        return ''
    agents = parsed.get('agents')
    defaults = agents.get('defaults') if isinstance(agents, dict) else None
    raw = defaults.get('thinkingDefault') if isinstance(defaults, dict) else ''
    value = str(raw or '').strip().lower()
    return value if value in VALID_THINKING_LEVELS else ''


def set_thinking_default(level: str, state_dir: Path | None = None, home: Path | None = None) -> str:
    """Update agents.defaults.thinkingDefault in openclaw.json; empty string clears to model default."""
    value = str(level or '').strip().lower()
    if value not in VALID_THINKING_LEVELS:
        raise OpenClawError('Choose a valid reasoning level.')
    root = state_dir or state_root(home)
    private_directory(root)
    path = config_path(root)
    if path.is_symlink():
        raise OpenClawError('The OpenClaw configuration file must not be a symlink.')
    existing: dict = {}
    if path.is_file():
        try:
            parsed = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(parsed, dict):
                existing = parsed
        except (OSError, ValueError):
            existing = {}
    agents = existing.get('agents') if isinstance(existing.get('agents'), dict) else {}
    defaults = agents.get('defaults') if isinstance(agents.get('defaults'), dict) else {}
    if value:
        defaults['thinkingDefault'] = value
    else:
        defaults.pop('thinkingDefault', None)
    agents['defaults'] = defaults
    existing['agents'] = agents
    write_json(path, existing, mode=0o600)
    return value


def read_last_assistant_reply(
    session_key: str,
    min_timestamp_ms: int = 0,
    state_dir: Path | None = None,
) -> str:
    """Read the newest committed assistant text reply for a session from OpenClaw's SQLite store."""
    if not _valid_session_key(session_key):
        return ''
    root = state_dir or state_root()
    db_path = root / 'agents/main/agent/openclaw-agent.sqlite'
    if db_path.is_symlink() or not db_path.is_file():
        return ''
    uri = f'file:{urllib.parse.quote(str(db_path))}?mode=ro'
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=1.0)
    except sqlite3.Error:
        return ''
    try:
        cur = conn.cursor()
        row = cur.execute(
            'SELECT current_session_id FROM session_nodes WHERE session_key = ?',
            (session_key,),
        ).fetchone()
        if not row or not row[0]:
            return ''
        session_id = str(row[0])
        rows = cur.execute(
            'SELECT event_json FROM transcript_events '
            "WHERE session_id = ? AND message_role = 'assistant' AND created_at >= ? "
            'ORDER BY seq DESC LIMIT 12',
            (session_id, max(0, int(min_timestamp_ms))),
        ).fetchall()
    except sqlite3.Error:
        return ''
    finally:
        conn.close()

    for (raw_json,) in rows:
        if not raw_json:
            continue
        try:
            event = json.loads(raw_json)
        except ValueError:
            continue
        if not isinstance(event, dict) or event.get('type') != 'message':
            continue
        msg = event.get('message')
        if not isinstance(msg, dict) or msg.get('role') != 'assistant':
            continue
        content = msg.get('content')
        parts: list[str] = []
        if isinstance(content, str):
            text = content.strip()
            if text:
                parts.append(text)
        elif isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get('type') == 'text':
                    text = str(block.get('text') or '').strip()
                    if text:
                        parts.append(text)
        joined = '\n\n'.join(parts).strip()
        if joined:
            return joined
    return ''


def _dashboard_browser_url(session_key: str | None = None) -> str:
    entrypoint = installed_entrypoint()
    port = read_port()
    key = session_key if (session_key and _valid_session_key(session_key)) else None
    env = runtime_env()
    try:
        result = subprocess.run(
            ['node', str(entrypoint), 'dashboard', '--json', '--no-open'],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            payload = json.loads(result.stdout)
            browser_url = str(payload.get('browserUrl') or payload.get('httpUrl') or payload.get('url') or '').strip()
            if browser_url:
                if not key:
                    return browser_url
                if '#' in browser_url:
                    base, frag = browser_url.split('#', 1)
                    sep = '&' if '?' in base else '?'
                    return f'{base}{sep}session={key}#{frag}'
                sep = '&' if '?' in browser_url else '?'
                return f'{browser_url}{sep}session={key}'
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError, ValueError):
        pass
    if key:
        return f'http://127.0.0.1:{port}{DEFAULT_CONTROL_BASE}/?session={key}'
    return f'http://127.0.0.1:{port}{DEFAULT_CONTROL_BASE}/'


def _openclaw_cli() -> Path | None:
    local = Path.home() / '.local/bin/kanso-openclaw'
    if local.is_file():
        return local
    if not kanso_paths.is_checkout(REPO):
        packaged = Path('/usr/bin/kanso-openclaw')
        if packaged.is_file():
            return packaged
    return None


def _has_webkit_desktop_app() -> bool:
    app_script = kanso_paths.script_path('openclaw_app.py', repo=REPO)
    if not app_script.is_file():
        return False
    try:
        result = subprocess.run(
            [sys.executable, '-c', "import gi; gi.require_version('Gtk', '3.0'); gi.require_version('WebKit2', '4.1'); from gi.repository import WebKit2"],
            capture_output=True,
            timeout=4,
            check=False,
        )
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def open_web_ui(session_key: str | None = None) -> None:
    installed_entrypoint()
    ensure_user_service()
    sync_config()
    if not probe_gateway(read_port(), read_gateway_token()):
        start_gateway(wait_ready=True)
    url = _dashboard_browser_url(session_key)
    from desktop_launch import launch
    for browser in ('chromium', 'google-chrome', 'brave'):
        if shutil.which(browser):
            launch([browser, f'--app={url}'])
            return
    opener = 'xdg-open' if shutil.which('xdg-open') else 'gio'
    argv = ['xdg-open', url] if opener == 'xdg-open' else ['gio', 'open', url]
    launch(argv)


SAFE_READONLY_BINS: tuple[str, ...] = (
    'ls',
    'cat',
    'head',
    'tail',
    'df',
    'du',
    'free',
    'ps',
    'uname',
    'uptime',
    'whoami',
    'id',
    'hostname',
    'pwd',
    'wc',
    'stat',
    'file',
    'date',
    'which',
    'grep',
    'rg',
    'lsblk',
    'lscpu',
    'sensors',
    'upower',
    'tr',
    'cut',
    'uniq',
    'sort',
    'basename',
    'dirname',
    'realpath',
)


def ensure_cautious_exec_policy(state_dir: Path | None = None, home: Path | None = None) -> bool:
    """Seed OpenClaw's native cautious exec policy (allowlist + ask on miss) once on setup.

    Install-time only — never call from serve()/startup paths (see serve()).
    """
    root = state_dir or state_root(home)
    marker = root / '.exec-policy-seeded'
    if marker.is_file():
        return False
    try:
        entrypoint = installed_entrypoint(installation_root(home))
    except OpenClawError:
        return False
    env = runtime_env(root)
    res = subprocess.run(
        ['node', str(entrypoint), 'exec-policy', 'preset', 'cautious'],
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    if res.returncode != 0:
        return False
    seen: set[str] = set()
    targets: list[str] = []
    for name in SAFE_READONLY_BINS:
        resolved = shutil.which(name)
        if not resolved:
            continue
        real = str(Path(resolved).resolve())
        if real in seen:
            continue
        seen.add(real)
        targets.append(real)
    # Each `openclaw approvals allowlist add` is a full cold Node CLI start
    # (~1-3s). Run them concurrently — sequentially this took ~2 minutes and
    # must never sit on any startup path (see serve()).
    from concurrent.futures import ThreadPoolExecutor

    def _allowlist_add(real: str) -> None:
        subprocess.run(
            ['node', str(entrypoint), 'approvals', 'allowlist', 'add', '--agent', 'main', real],
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

    with ThreadPoolExecutor(max_workers=8, thread_name_prefix='openclaw-allowlist') as pool:
        list(pool.map(_allowlist_add, targets))
    _write_private_text(marker, 'cautious-v1\n')
    return True


def resolve_exec_approval(
    approval_id: str,
    decision: str,
    state_dir: Path | None = None,
    home: Path | None = None,
) -> bool:
    """Resolve a pending OpenClaw exec approval (`allow-once`, `allow-always`, or `deny`)."""
    aid = str(approval_id or '').strip()
    dec = str(decision or '').strip().lower()
    if not aid or len(aid) > 128 or any(c.isspace() or ord(c) < 32 for c in aid):
        raise OpenClawError('Invalid approval ID.')
    if dec not in {'allow-once', 'allow-always', 'deny'}:
        raise OpenClawError('Invalid approval decision.')
    root = state_dir or state_root(home)
    entrypoint = installed_entrypoint(installation_root(home))
    env = runtime_env(root)
    res = subprocess.run(
        ['node', str(entrypoint), 'approvals', 'resolve', aid, dec],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    return res.returncode == 0


def label_session(
    session_key: str,
    label: str,
    state_dir: Path | None = None,
    home: Path | None = None,
) -> bool:
    """Set a human-readable label on an OpenClaw session via Gateway `sessions.patch`."""
    if not _valid_session_key(session_key):
        return False
    clean = ' '.join(str(label or '').split())[:64].strip()
    if not clean:
        return False
    root = state_dir or state_root(home)
    try:
        entrypoint = installed_entrypoint(installation_root(home))
    except OpenClawError:
        return False
    env = runtime_env(root)
    params = json.dumps({'key': session_key, 'label': clean}, ensure_ascii=False)
    res = subprocess.run(
        ['node', str(entrypoint), 'gateway', 'call', 'sessions.patch', '--params', params],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    return res.returncode == 0


def open_control_ui(session_key: str | None = None, show_sidebar: bool = False) -> None:
    installed_entrypoint()
    ensure_user_service()
    sync_config()
    if _has_webkit_desktop_app():
        cmd = [sys.executable, str(kanso_paths.script_path('openclaw_app.py', repo=REPO))]
        if session_key and _valid_session_key(session_key):
            cmd += ['--session', session_key]
        elif show_sidebar:
            cmd += ['--sidebar']
        from desktop_launch import launch
        launch(cmd, cwd=str(workspace_dir()))
        return
    open_web_ui(session_key)


def open_workspace() -> None:
    ws = sync_workspace()
    from desktop_launch import launch
    for fm in ('dolphin', 'nautilus', 'thunar', 'nemo', 'pcmanfm'):
        exe = shutil.which(fm)
        if exe:
            launch([exe, str(ws)])
            return
    launch(['xdg-open', str(ws)])


def serve() -> int:
    entrypoint = installed_entrypoint()
    sync_config()
    # NOTE: exec-policy seeding (ensure_cautious_exec_policy) deliberately does
    # NOT run here. It spawns dozens of cold Node CLI processes (~2 minutes
    # sequentially) and previously blocked every first gateway start for
    # minutes before Node even launched. Seeding now happens during install
    # (Settings/Store/CLI), off the startup path; until it runs, OpenClaw's
    # default policy simply asks instead of auto-allowing.
    port = read_port()
    env = runtime_env()
    os.execvpe('node', ['node', str(entrypoint), 'gateway', '--port', str(port), '--bind', 'loopback'], env)
    return 0


def run_cli(arguments: list[str]) -> int:
    entrypoint = installed_entrypoint()
    sync_config()
    env = runtime_env()
    return subprocess.call(['node', str(entrypoint), *arguments], env=env)


def main(arguments: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if arguments is None else list(arguments)
    try:
        if not arguments or arguments == ['--help']:
            print('Usage: kanso-openclaw status|install|remove|start|stop|restart|sync|app|ui|web|launch-ui|launch-tui|launch-onboard|_serve|<openclaw args>')
            return 0
        cmd = arguments[0]
        if cmd == 'status':
            print(json.dumps(status(), indent=2))
        elif cmd == 'install':
            result = install()
            ensure_user_service()
            sync_config()
            try:
                ensure_cautious_exec_policy()
            except Exception:
                pass
            print(json.dumps(result, indent=2))
        elif cmd == 'remove':
            stop_gateway(ignore_missing=True)
            remove_user_desktop_entry()
            print(json.dumps(remove(), indent=2))
        elif cmd == 'start' or cmd == 'restart':
            print(json.dumps(start_gateway(), indent=2))
        elif cmd == 'stop':
            stop_gateway(ignore_missing=True)
            print('OpenClaw Gateway stopped.')
        elif cmd == 'sync':
            sync_config()
            print(json.dumps({'ok': True, 'config': str(config_path()), 'workspace': str(workspace_dir())}, indent=2))
        elif cmd == 'app':
            key = arguments[1] if len(arguments) > 1 and not arguments[1].startswith('-') else None
            if len(arguments) > 2 and arguments[1] == '--session':
                key = arguments[2]
            if _has_webkit_desktop_app():
                argv = [sys.executable, str(kanso_paths.script_path('openclaw_app.py', repo=REPO))]
                if key and _valid_session_key(key):
                    argv += ['--session', key]
                os.execv(sys.executable, argv)
            open_web_ui(key)
        elif cmd in ('ui', 'gui', 'open', 'launch-ui'):
            show_sidebar = '--sidebar' in arguments[1:]
            key = arguments[1] if len(arguments) > 1 and not arguments[1].startswith('-') else None
            if len(arguments) > 2 and arguments[1] == '--session':
                key = arguments[2]
            open_control_ui(key, show_sidebar=show_sidebar)
        elif cmd == 'web':
            key = arguments[1] if len(arguments) > 1 and not arguments[1].startswith('-') else None
            if len(arguments) > 2 and arguments[1] == '--session':
                key = arguments[2]
            open_web_ui(key)
        elif cmd == 'launch-tui':
            key = arguments[1] if len(arguments) > 1 else None
            launch_tui(key)
        elif cmd == 'launch-onboard':
            launch_onboard()
        elif cmd == '_serve':
            return serve()
        elif cmd == '_last-reply':
            key = arguments[1] if len(arguments) > 1 else ''
            min_ts = int(arguments[2]) if len(arguments) > 2 and arguments[2].isdigit() else 0
            reply = read_last_assistant_reply(key, min_timestamp_ms=min_ts)
            if reply:
                sys.stdout.write(reply)
            return 0
        elif cmd == '_resolve-approval':
            if len(arguments) < 3:
                return 1
            return 0 if resolve_exec_approval(arguments[1], arguments[2]) else 1
        elif cmd == '_label-session':
            if len(arguments) < 3:
                return 1
            return 0 if label_session(arguments[1], ' '.join(arguments[2:])) else 1
        else:
            return run_cli(arguments)
        return 0
    except (OpenClawError, OSError, ValueError) as error:
        print(f'kanso-openclaw: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
