#!/usr/bin/env python3
"""Install only the pinned Cua Driver CLI; never run upstream provisioning."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.error
import urllib.request

import kanso_paths

REPO = kanso_paths.share_root()


class CuaError(RuntimeError):
    pass


def manifest():
    return json.loads(kanso_paths.manifest_file('cua-driver.json', repo=REPO).read_text())


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def private_directory(path):
    if path.resolve().is_relative_to(REPO):
        raise CuaError('Private Cua artifacts must be outside the desktop source checkout. Repair the local directory links first.')
    if path.is_symlink():
        raise CuaError(f'Refusing a linked private directory: {path}')
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.stat().st_uid != os.getuid():
        raise CuaError(f'This directory belongs to another user: {path}')
    path.chmod(0o700)


def write_json(path, value):
    private_directory(path.parent)
    fd, temporary = tempfile.mkstemp(prefix='.' + path.name, dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as output:
            json.dump(value, output, indent=2)
            output.write('\n')
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def installation_root(home=None):
    return (home or Path.home()) / '.local/share/kanso/cua-driver'


@contextmanager
def install_lock(root):
    private_directory(root)
    with (root / 'install.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def read_receipt(root):
    path = root / 'receipt.json'
    if path.is_symlink():
        raise CuaError('The Driver receipt must be an ordinary private file.')
    try:
        receipt = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise CuaError('The Driver receipt is unreadable. Preserve it before repairing the installation.') from error
    if not isinstance(receipt, dict) or receipt.get('schema') != 1 or not isinstance(receipt.get('files'), dict):
        raise CuaError('The Driver receipt has an unsupported format.')
    for name, checksum in receipt['files'].items():
        path = Path(name)
        if path.is_absolute() or len(path.parts) != 2 or not re.fullmatch(r'\d+\.\d+\.\d+', path.parts[0]) or path.parts[1] not in {'cua-driver', 'LICENSE.md'}:
            raise CuaError('The Driver receipt contains an invalid owned path.')
        if not isinstance(checksum, str) or len(checksum) != 64:
            raise CuaError('The Driver receipt contains an invalid checksum.')
    current = receipt.get('version', '')
    if any(current + '/' + name not in receipt['files'] for name in ('cua-driver', 'LICENSE.md')):
        raise CuaError('The Driver receipt is incomplete.')
    return receipt


def verify_owned(root, receipt):
    for name, checksum in receipt['files'].items():
        path = root / name
        if path.parent.is_symlink() or path.is_symlink() or not path.is_file() or digest(path) != checksum:
            raise CuaError(f'Driver file is missing or changed: {path}. Preserve local changes before reinstalling or removing it.')
        if path.name == 'cua-driver' and not os.access(path, os.X_OK):
            raise CuaError(f'The installed Driver is not executable: {path}')


def installed_binary(root=None):
    root = root or installation_root()
    receipt = read_receipt(root)
    if receipt is None:
        raise CuaError('Cua Driver is not installed. Install it from Settings → Agent access.')
    pin = manifest()
    if receipt.get('version') != pin['version'] or receipt.get('revision') != pin['revision'] or receipt.get('archive_sha256') != pin['archive']['sha256']:
        raise CuaError('Cua Driver needs an update to the version selected by this desktop. Install it from Settings → Agent access, then enable access again.')
    verify_owned(root, receipt)
    return root / receipt['version'] / 'cua-driver'


def check_dependencies(pin):
    if platform.system() != 'Linux' or platform.machine() != 'x86_64' or not Path('/etc/arch-release').is_file():
        raise CuaError('This Driver package supports x86_64 Arch Linux. Other platforms need a separately verified artifact.')
    if not shutil.which('pacman'):
        raise CuaError('pacman is required to verify the Driver dependencies.')
    missing = [name for name in pin['dependencies'] if subprocess.run(['pacman', '-Q', name], capture_output=True, timeout=10).returncode]
    if missing:
        raise CuaError('Install the missing Arch packages, then retry: sudo pacman -S --needed ' + ' '.join(missing))


def download(artifact, target):
    request = urllib.request.Request(artifact['url'], headers={'User-Agent': 'kanso-cua-installer'})
    try:
        with urllib.request.urlopen(request, timeout=45) as source, target.open('wb') as output:
            total = 0
            while chunk := source.read(1024 * 1024):
                total += len(chunk)
                if total > 100_000_000:
                    raise CuaError('The Driver download is larger than the expected release artifact.')
                output.write(chunk)
    except (OSError, urllib.error.URLError) as error:
        raise CuaError(f"Could not download {artifact['url']}. Check the network and retry. {error}") from error
    if digest(target) != artifact['sha256']:
        raise CuaError('The Driver download failed its SHA-256 integrity check. Nothing was installed. Retry; do not bypass verification.')


def install(root=None):
    root = root or installation_root()
    pin = manifest()
    check_dependencies(pin)
    with install_lock(root):
        receipt = read_receipt(root)
        if receipt:
            verify_owned(root, receipt)
            if receipt.get('version') == pin['version'] and receipt.get('revision') == pin['revision'] and receipt.get('archive_sha256') == pin['archive']['sha256']:
                return {'version': pin['version'], 'result': 'already-installed'}
        destination = root / pin['version']
        reuse = bool(receipt and all(pin['version'] + '/' + name in receipt['files'] for name in ('cua-driver', 'LICENSE.md')))
        if destination.exists() or destination.is_symlink():
            if not reuse:
                raise CuaError(f'Refusing to adopt or overwrite an unowned Driver directory: {destination}')
        # Staging is private and beside the installed files, for atomic publication.
        with tempfile.TemporaryDirectory(prefix='.install-', dir=root) as temporary:
            stage = Path(temporary)
            archive = stage / 'archive.tar.gz'
            download(pin['archive'], archive)
            payload = stage / 'payload'
            payload.mkdir(mode=0o700)
            # The archive includes unused SDK bindings and a GNOME helper. Install
            # only the genuine CLI; do not run scripts or extract arbitrary paths.
            with tarfile.open(archive) as bundle:
                entries = [m for m in bundle.getmembers() if m.name == 'cua-driver']
                if len(entries) != 1 or not entries[0].isfile() or entries[0].size > 200_000_000:
                    raise CuaError('The pinned archive has an unexpected Driver executable.')
                with bundle.extractfile(entries[0]) as source, (payload / 'cua-driver').open('wb') as output:
                    shutil.copyfileobj(source, output)
            (payload / 'cua-driver').chmod(0o755)
            download(pin['notice'], payload / 'LICENSE.md')
            try:
                version = subprocess.run([str(payload / 'cua-driver'), '--version'], capture_output=True, text=True, timeout=15,
                                         env={**os.environ, 'CUA_DRIVER_RS_TELEMETRY_ENABLED': 'false'})
            except OSError as error:
                raise CuaError(f'The Driver could not run. Check its Linux libraries: {error}') from error
            if version.returncode or version.stdout.strip() != 'cua-driver ' + pin['version']:
                raise CuaError('The downloaded executable did not report the selected Driver version.')
            files = dict(receipt['files']) if receipt else {}
            if reuse and any(digest(payload / name) != files[pin['version'] + '/' + name] for name in ('cua-driver', 'LICENSE.md')):
                raise CuaError('The selected release differs from the retained owned version. Preserve the receipt and files before choosing a different version; they were not overwritten.')
            files.update({pin['version'] + '/' + name: digest(payload / name) for name in ('cua-driver', 'LICENSE.md')})
            if not reuse:
                payload.rename(destination)
            write_json(root / 'receipt.json', {'schema': 1, 'version': pin['version'], 'revision': pin['revision'],
                                              'source': pin['source'], 'archive_sha256': pin['archive']['sha256'], 'files': files})
        # Keep previous verified versions available for deliberate recovery. Never
        # prune downloaded state by guessing ownership from a directory name.
        return {'version': pin['version'], 'result': 'restored' if reuse else 'installed'}


def remove(root=None):
    root = root or installation_root()
    with install_lock(root):
        receipt = read_receipt(root)
        if not receipt:
            return {'result': 'not-installed'}
        verify_owned(root, receipt)
        for name in receipt['files']:
            (root / name).unlink()
        for version in {Path(name).parts[0] for name in receipt['files']}:
            directory = root / version
            if not any(directory.iterdir()):
                directory.rmdir()
        (root / 'receipt.json').unlink()
        return {'result': 'removed', 'version': receipt['version']}
