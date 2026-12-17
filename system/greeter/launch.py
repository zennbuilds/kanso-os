#!/usr/bin/python3
"""Start ReGreet with available sessions and a useful remembered selection.

ReGreet 0.5 does not honour TryExec. Private XDG overrides hide unavailable
sessions without modifying package files, and disappear when the greeter exits.
This runs as the greeter user; it never changes authentication or logs secrets.
"""
from __future__ import annotations

import configparser
import json
import os
import pwd
import shutil
import subprocess
import tempfile
import tomllib
from pathlib import Path


def sessions(data_dirs: list[Path], overrides: Path) -> set[str]:
    seen, available = set(), set()
    for parent in data_dirs:
        for kind in ('xsessions', 'wayland-sessions'):
            for source in sorted((parent / kind).glob('*.desktop')):
                key = (kind, source.name)
                if key in seen:
                    continue
                entry = configparser.ConfigParser(interpolation=None, strict=False)
                try:
                    entry.read(source, encoding='utf-8')
                    section = entry['Desktop Entry']
                except (OSError, KeyError, configparser.Error):
                    continue
                seen.add(key)
                if any(section.get(flag, '').lower() == 'true' for flag in ('Hidden', 'NoDisplay')):
                    continue
                program = section.get('TryExec', '').strip()
                if program and not shutil.which(program):
                    target = overrides / kind / source.name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text('[Desktop Entry]\nType=Application\nHidden=true\n')
                    continue
                if section.get('Exec') and section.get('Name'):
                    available.add(section['Name'])
    return available


def prepare_selection(cache: Path, available: set[str], users: list[str]) -> None:
    if not available or cache.is_symlink():
        return
    try:
        state = tomllib.loads(cache.read_text()) if cache.exists() else {}
    except (OSError, ValueError):
        return
    last = state.get('last_user')
    if not last and len(users) == 1:
        last = users[0]
    if not last or last not in users:
        return
    choices = state.get('user_to_last_sess', {})
    if not isinstance(choices, dict):
        return
    if choices.get(last) in available:
        return
    choices[last] = 'Hyprland' if 'Hyprland' in available else sorted(available)[0]
    quote = json.dumps
    content = f'last_user = {quote(last)}\n\n[user_to_last_sess]\n'
    content += ''.join(f'{quote(user)} = {quote(session)}\n' for user, session in choices.items())
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix='.selection-', dir=cache.parent)
        try:
            with os.fdopen(descriptor, 'w') as handle:
                handle.write(content)
            os.replace(temporary, cache)
        finally:
            Path(temporary).unlink(missing_ok=True)
    except OSError:
        # The remembered-selection cache is best-effort only. On a fresh
        # install /var/lib/regreet may not exist yet and /var/lib is not
        # writable by the greeter user; failing to persist the selection
        # must never crash the login screen before it appears.
        return


def main() -> int:
    roots = [Path(value) for value in os.environ.get('XDG_DATA_DIRS', '/usr/local/share:/usr/share').split(':') if value]
    with tempfile.TemporaryDirectory(prefix='kanso-greeter-sessions-') as temporary:
        overrides = Path(temporary)
        available = sessions(roots, overrides)
        users = [user.pw_name for user in pwd.getpwall() if 1000 <= user.pw_uid < 65534 and Path(user.pw_shell).name not in ('nologin', 'false')]
        prepare_selection(Path('/var/lib/regreet/state.toml'), available, users)
        env = {**os.environ, 'XDG_DATA_DIRS': ':'.join(map(str, [overrides, *roots]))}
        native = Path('/usr/local/lib/kanso-greeter/login.py')
        if native.is_file():
            status = subprocess.run(['/usr/bin/python3', str(native)], env=env, check=False).returncode
            if status == 0:
                return 0
        regreet = Path('/usr/bin/regreet')
        if regreet.is_file():
            return subprocess.run([str(regreet)], env=env, check=False).returncode
        raise SystemExit('kanso-greeter: login screen exited abnormally and /usr/bin/regreet is not installed.')


if __name__ == '__main__':
    raise SystemExit(main())
