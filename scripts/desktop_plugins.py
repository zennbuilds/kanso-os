#!/usr/bin/env python3
"""Local plugin packages: inspect, install, explicitly enable and invoke actions."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile

API_VERSION = 1
ROOT = Path.home() / '.local/share/kanso/plugins'
MAX_BYTES = 32 * 1024 * 1024


def plugin_id(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-z][a-z0-9.-]{1,63}', value) or '..' in value:
        raise ValueError('Use a plugin ID of 2–64 lowercase letters, numbers, dots or hyphens.')
    return value


def manifest(value):
    if not isinstance(value, dict) or type(value.get('schema')) is not int or value.get('schema') != 1:
        raise ValueError('Plugin schema must be 1.')
    plugin_id(value.get('id'))
    for key in ('name', 'description', 'author', 'license', 'version'):
        if not isinstance(value.get(key), str) or not 1 <= len(value[key]) <= 500 or any(ord(c) < 32 for c in value[key]):
            raise ValueError(f'Provide a valid plugin {key}.')
    if not re.fullmatch(r'\d+\.\d+\.\d+(?:-[a-zA-Z0-9.-]+)?', value['version']):
        raise ValueError('Use a semantic plugin version, such as 1.0.0.')
    if type(value.get('desktop_api')) is not int or value.get('desktop_api') != API_VERSION:
        raise ValueError(f'This desktop supports plugin API {API_VERSION}.')
    if value.get('permissions') != ['launch']:
        raise ValueError('API 1 supports only the explicit launch permission.')
    actions = value.get('actions')
    if not isinstance(actions, list) or not 1 <= len(actions) <= 20:
        raise ValueError('Provide 1–20 plugin actions.')
    ids = set()
    for action in actions:
        if not isinstance(action, dict):
            raise ValueError('Each plugin action must be an object.')
        identity = plugin_id(action.get('id'))
        if identity in ids:
            raise ValueError('Plugin action IDs must be unique.')
        ids.add(identity)
        if not isinstance(action.get('name'), str) or not 1 <= len(action['name']) <= 60 or any(ord(c) < 32 for c in action['name']):
            raise ValueError('Use an action name of 1–60 characters.')
        argv = action.get('argv')
        if not isinstance(argv, list) or not 1 <= len(argv) <= 32 or any(not isinstance(v, str) or not v or '\0' in v or len(v) > 4096 for v in argv):
            raise ValueError('Provide each command as an argv array.')
        command = Path(argv[0])
        if command.is_absolute() or ('/' in argv[0] and (command.parts[0] != 'bin' or '..' in command.parts)):
            raise ValueError('Commands must be PATH executables or package-relative bin/ files.')
    return value


def inventory(directory):
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError('Choose a real plugin directory, without symlinks.')
    files, size = {}, 0
    for path in sorted(directory.rglob('*')):
        mode = path.lstat().st_mode
        if stat.S_ISDIR(mode):
            continue
        if not stat.S_ISREG(mode) or mode & (stat.S_ISUID | stat.S_ISGID):
            raise ValueError('Plugins may contain only regular files and directories, without symlinks or special permissions.')
        size += path.stat().st_size
        if size > MAX_BYTES or len(files) >= 256:
            raise ValueError('Plugin packages may contain up to 256 files and 32 MiB.')
        files[path.relative_to(directory).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return files


def inspect(directory):
    directory = Path(directory).expanduser().absolute()
    files = inventory(directory)
    value = manifest(json.loads((directory / 'plugin.json').read_text()))
    for action in value['actions']:
        if '/' in action['argv'][0] and action['argv'][0] not in files:
            raise ValueError('A package action refers to a missing executable.')
    return value, files


class Registry:
    def __init__(self, root=ROOT):
        self.root = Path(root)

    @contextmanager
    def locked(self):
        if self.root.is_symlink():
            raise ValueError('Plugin storage must be a real directory.')
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        with (self.root / '.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def receipt(self, identity):
        plugin_id(identity)
        path = self.root / identity
        if path.is_symlink():
            raise ValueError('Plugin storage was replaced by a symlink.')
        value = json.loads((path / '.receipt.json').read_text())
        if not isinstance(value, dict) or value.get('id') != identity or type(value.get('enabled')) is not bool or not isinstance(value.get('files'), dict):
            raise ValueError('Plugin receipt is invalid.')
        return path, value

    def verified(self, identity):
        path, receipt = self.receipt(identity)
        value, files = inspect(path / 'package')
        if value['id'] != identity or files != receipt['files']:
            raise ValueError('This plugin has changed since installation. Reinstall it before enabling or running actions.')
        return path, receipt, value

    def write_receipt(self, path, value):
        from settings_backend import atomic_write
        atomic_write(path / '.receipt.json', json.dumps(value, indent=2) + '\n')

    def install(self, directory):
        value, files = inspect(directory)
        identity = value['id']
        with self.locked():
            target = self.root / identity
            if target.exists() or target.is_symlink():
                raise ValueError('This plugin is already installed. Disable and remove it before installing another version.')
            with tempfile.TemporaryDirectory(prefix='.install-', dir=self.root) as temporary:
                staged = Path(temporary) / identity
                staged.mkdir()
                shutil.copytree(directory, staged / 'package', symlinks=True)
                copied, copied_files = inspect(staged / 'package')
                if copied != value or copied_files != files:
                    raise ValueError('The package changed while it was being copied.')
                self.write_receipt(staged, {'schema': 1, 'id': identity, 'enabled': False, 'files': files})
                staged.rename(target)
        return value

    def enable(self, identity, enabled, accept_code=False):
        with self.locked():
            if enabled:
                path, receipt, _ = self.verified(identity)
                if not accept_code:
                    raise ValueError('Enabling a plugin allows its commands to run with your user permissions. Review the manifest and explicitly accept this.')
            else:
                path, receipt = self.receipt(identity)
            receipt['enabled'] = bool(enabled)
            self.write_receipt(path, receipt)

    def remove(self, identity):
        with self.locked():
            path, receipt = self.receipt(identity)
            if receipt['enabled']:
                raise ValueError('Disable this plugin before removing it.')
            shutil.rmtree(path)

    def list(self):
        entries = []
        for path in sorted(self.root.glob('*')):
            if path.name.startswith('.'):
                continue
            try:
                _, receipt, value = self.verified(path.name)
                entries.append({**value, 'enabled': receipt['enabled'], 'error': ''})
            except (OSError, ValueError) as error:
                # Damaged packages remain discoverable for disable/removal.
                entries.append({'id': path.name, 'name': path.name, 'enabled': False, 'error': str(error), 'actions': []})
        return entries

    def actions(self):
        actions = []
        for path in sorted(self.root.glob('*')):
            if path.name.startswith('.'):
                continue
            try:
                _, receipt = self.receipt(path.name)
                if not receipt['enabled']:
                    continue
                _, _, value = self.verified(path.name)
                actions.extend({'plugin': value['id'], **action} for action in value['actions'])
            except (OSError, ValueError):
                continue
        return actions

    def launch(self, identity, action_id):
        # Hold the registry lock until the independent app unit has started.
        with self.locked():
            path, receipt, value = self.verified(identity)
            if not receipt['enabled']:
                raise ValueError('This plugin is disabled.')
            action = next((a for a in value['actions'] if a['id'] == action_id), None)
            if not action:
                raise ValueError('This action is not provided by the enabled plugin.')
            argv = action['argv'].copy()
            if '/' in argv[0]:
                argv[0] = str(path / 'package' / argv[0])
            from desktop_launch import launch
            launch(argv, cwd=str(path / 'package'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    commands.add_parser('list')
    for key in ('inspect', 'install', 'enable', 'disable', 'remove', 'run'):
        command = commands.add_parser(key); command.add_argument('target')
        if key == 'enable':
            command.add_argument('--accept-code', action='store_true')
        if key == 'run':
            command.add_argument('command')
    args = parser.parse_args(); registry = Registry()
    try:
        if args.action == 'list':
            print(json.dumps(registry.list(), indent=2))
        elif args.action in {'inspect', 'install'}:
            print(json.dumps(inspect(Path(args.target))[0] if args.action == 'inspect' else registry.install(Path(args.target)), indent=2))
        elif args.action in {'enable', 'disable'}:
            registry.enable(args.target, args.action == 'enable', getattr(args, 'accept_code', False))
        elif args.action == 'remove':
            registry.remove(args.target)
        else:
            registry.launch(args.target, args.command)
    except (ValueError, OSError, RuntimeError) as error:
        parser.exit(1, str(error) + '\n')


if __name__ == '__main__':
    main()
