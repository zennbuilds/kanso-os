"""greetd IPC and session discovery; no authentication policy lives in the UI."""
from __future__ import annotations

import configparser
import json
import os
import re
import shlex
import shutil
import socket
import struct
from pathlib import Path


class Client:
    def __init__(self, path: str):
        self.path = path
        self.socket = None

    def close(self):
        if self.socket:
            try:
                self.socket.close()
            except OSError:
                pass
            self.socket = None

    def exchange(self, request: dict) -> dict:
        try:
            if self.socket is None:
                self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.socket.settimeout(120)
                self.socket.connect(self.path)
            payload = json.dumps(request, ensure_ascii=False).encode()
            self.socket.sendall(struct.pack('@I', len(payload)) + payload)
            def read(size):
                result = bytearray()
                while len(result) < size:
                    part = self.socket.recv(size-len(result))
                    if not part:
                        raise ConnectionError('The login service disconnected.')
                    result.extend(part)
                return result
            size = struct.unpack('@I', read(4))[0]
            if size > 1024*1024:
                raise ValueError('Invalid login service response.')
            response = json.loads(read(size))
            if not isinstance(response, dict) or response.get('type') not in {'success', 'error', 'auth_message'}:
                raise ValueError('Invalid login service response.')
            return response
        except Exception:
            self.close()
            raise


def sessions(roots: list[Path]) -> list[dict]:
    result, seen = [], set()
    for root in roots:
        for kind in ('wayland-sessions', 'xsessions'):
            for path in sorted((root/kind).glob('*.desktop')):
                key = (kind, path.name)
                if key in seen:
                    continue
                seen.add(key)
                config = configparser.ConfigParser(interpolation=None, strict=False)
                try:
                    config.read(path, encoding='utf-8')
                    entry = config['Desktop Entry']
                    if any(entry.get(flag, '').lower() == 'true' for flag in ('Hidden', 'NoDisplay')):
                        continue
                    executable = entry.get('TryExec')
                    if executable and not shutil.which(executable):
                        continue
                    command = shlex.split(entry['Exec'])
                    # Session launchers accept no file/URL arguments.
                    command = [part for part in command if not re.fullmatch(r'%[fFuUdDnNickvm]', part)]
                    command = [part.replace('%%', '%') for part in command]
                    if not command or not shutil.which(command[0]):
                        continue
                    result.append({'name': entry['Name'], 'cmd': command,
                                   'type': 'wayland' if kind == 'wayland-sessions' else 'x11',
                                   'desktop': entry.get('DesktopNames', entry['Name']).replace(';', ':').strip(':')})
                except (OSError, KeyError, ValueError, configparser.Error):
                    continue
    return sorted(
        result,
        key=lambda entry: (
            0 if entry.get('cmd') and 'kanso-start-hyprland' in entry['cmd'][0] else 1,
            entry['name'] != 'Hyprland',
            entry['name'].casefold(),
        ),
    )


def session_request(entry: dict) -> dict:
    return {'type': 'start_session', 'cmd': entry['cmd'], 'env': [
        'XDG_SESSION_TYPE='+entry['type'], 'XDG_CURRENT_DESKTOP='+entry['desktop'],
        'XDG_SESSION_DESKTOP='+entry['desktop'], 'DESKTOP_SESSION='+entry['name']]}
